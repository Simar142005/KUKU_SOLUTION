from __future__ import annotations
import json, re, time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .parse import Episode, load_pack, fmt
from .candidates import (enumerate_windows, pick_nonoverlapping, EpisodeIndex, Window, MIN_LEN, MAX_LEN,
                         CALM_END, _hits)
from .llm import LLM, LLMError, FatalLLMError
from .prompts import SYSTEM_JUDGE, JUDGE_SCHEMA, SYSTEM_RANK, RANK_SCHEMA

HEUR_MAX = 8.6          # theoretical max of Window.heur['total'] -> used to rescale to 0-10
SHORTLIST_K = 4         # rule-based candidates shown to the LLM per episode
HEUR_FLOOR = 4.5        # no-LLM mode: minimum heuristic total to be called a promo


@dataclass
class Promo:
    id: str
    ep: int
    segments: list[dict]            # [{"episode":3,"start":11.1,"end":43.3}, ...] in playback order
    hook: str = ""
    cliffhanger: str = ""
    why: str = ""
    scores: dict = field(default_factory=dict)      # hook/cliffhanger/standalone/intensity (0-10)
    spoiler_risk: str = "none"
    heur: dict = field(default_factory=dict)
    source: str = "heuristic"       # llm | heuristic | heuristic-fallback
    checks: dict = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # set while building (e.g. auto-trim); merged into flags by run_checks
    composite: float = 0.0
    rank: int = 0
    why_first: str = ""
    hook_line: str = ""             # verbatim first beat (from the script, not from the model)
    end_line: str = ""              # verbatim last beat

    @property
    def duration(self) -> float:
        return sum(s["end"] - s["start"] for s in self.segments)


# ------------------------------------------------------------------------------------------------------------------
def transcript(ep: Episode) -> str:
    out, cur = [], None
    scene_info = {s[0]: s for s in ep.scenes}
    for b in ep.beats:
        if b.scene != cur:
            cur = b.scene
            si = scene_info.get(cur)
            if si: out.append(f"--- SCENE {si[0]}: {si[1]} ({fmt(si[2])}-{fmt(si[3])}) ---")
        tag = f"{b.id} [{fmt(b.start)}-{fmt(b.end)}] "
        if b.kind == "dialogue":
            t = f"({b.tone}) " if b.tone else ""
            out.append(f'{tag}{b.speaker.upper()} {t}: "{b.text}"')
        elif b.kind == "action":
            out.append(f"{tag}ACTION: {b.text}")
        else:
            out.append(f"{tag}SFX: {b.text}")
    return "\n".join(out)


def synopsis(eps: list[Episode]) -> str:
    return "\n".join(f"Ep {e.num}: {e.logline[:200]}" for e in eps)      # trimmed: fewer tokens per call


def judge_prompt(ep: Episode, cands: list[Window], syn: str) -> str:
    lines = []
    for k, w in enumerate(cands, 1):
        lines.append(f"CANDIDATE c{k}: start_beat={w.first_id} end_beat={w.last_id} time={fmt(w.start)}-{fmt(w.end)} "
                     f"({w.dur:.0f}s) rule_scores=hook {w.heur['hook']}/cliff {w.heur['cliff']}/standalone {w.heur['standalone']}")
    return (f"STAGE=JUDGE\nSERIES SYNOPSIS (context only - never pick clips from other episodes):\n{syn}\n\n"
            f"CURRENT EPISODE: {ep.num} (duration {fmt(ep.duration)})\nLogline: {ep.logline}\nContinuity: {ep.continuity}\n\n"
            f"TRANSCRIPT (beat id [start-end] speaker (tone): line). Camera shots are omitted.\n{transcript(ep)}\n\n"
            f"CODE-FOUND CANDIDATES (rule-based, often imperfect: accept, adjust the beats, or replace with your own):\n"
            + "\n".join(lines) + "\n\n" + JUDGE_SCHEMA)


# ------------------------------------------------------------------------------------------------------------------
def _clean(s: str, n=140) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def build_promo(ep: Episode, ix: EpisodeIndex, pid: str, main: tuple[str, str], ctx: tuple[str, str] | None,
                source: str) -> Promo | None:
    """Turn beat ids into validated, shot-snapped timestamps. Returns None if the clip breaks a hard rule."""
    for bid in [*main, *(ctx or ())]:
        if bid not in ix.idx: return None
    i, j = ix.idx[main[0]], ix.idx[main[1]]
    notes: list[str] = []
    if j < i: return None
    while ix.beats[i].kind == "sfx" and i < j:          # never open on a bare sound effect: slide to the next real beat
        i += 1; notes.append("opened_on_sfx_shifted")
    if ix.beats[i].kind == "sfx": return None
    main = (ix.beats[i].id, ix.beats[j].id)
    s, e = ix.span(*main)
    if e - s > MAX_LEN and not ctx:                      # models are bad at arithmetic: trim up to 6 trailing beats to fit
        jj = j
        for _ in range(6):
            if jj - 1 <= i: break
            jj -= 1
            s2, e2 = ix.span(ix.beats[i].id, ix.beats[jj].id)
            if e2 - s2 <= MAX_LEN:
                main, s, e, j = (ix.beats[i].id, ix.beats[jj].id), s2, e2, jj
                notes.append("auto_trimmed_end_to_fit_60s")
                break
    segs = [(s, e)]
    if ctx:
        ci, cj = ix.idx[ctx[0]], ix.idx[ctx[1]]
        cs, ce = ix.span(*ctx)
        if cj < ci or ce > s + 0.05 or ce - cs > 12.5:
            ctx = None                                 # invalid lead-in -> drop it rather than fail the promo
        else:
            segs = [(cs, ce), (s, e)]
    total = sum(b - a for a, b in segs)
    if not (MIN_LEN <= total <= MAX_LEN):
        if ctx and MIN_LEN <= (e - s) <= MAX_LEN:      # lead-in pushed us over 60 s: keep the clean clip
            segs, total = [(s, e)], e - s
        else:
            return None
    p = Promo(id=pid, ep=ep.num, segments=[{"episode": ep.num, "start": round(a, 2), "end": round(b, 2)} for a, b in segs],
              source=source, notes=notes)
    p.heur = ix.score_window(i, j, s, e)
    first, last = ix.beats[i], ix.beats[j]
    p.hook_line = _clean(f"{first.speaker.upper() + ': ' if first.kind == 'dialogue' else '[action] '}{first.text}")
    p.end_line = _clean(f"{last.speaker.upper() + ': ' if last.kind == 'dialogue' else '[' + last.kind + '] '}{last.text}")
    return p


def run_checks(ep: Episode, ix: EpisodeIndex, p: Promo) -> None:
    """Deterministic QA on every promo, whoever produced it."""
    starts = {round(sh.start, 2) for sh in ix.shots}
    ends = {round(sh.end, 2) for sh in ix.shots}
    segs = p.segments
    first_seg, last_seg = segs[0], segs[-1]
    first_beat = next((b for b in ix.beats if b.start >= first_seg["start"] - 0.05), None)
    tail_txt = " ".join(b.text for b in ix.beats if last_seg["end"] - 5 < b.end <= last_seg["end"] + 0.05)
    c = {
        "length_20_60": MIN_LEN <= p.duration <= MAX_LEN,
        "inside_episode": all(0 <= s["start"] < s["end"] <= ep.duration + 0.5 for s in segs),
        "segments_in_order": all(a["end"] <= b["start"] + 0.05 for a, b in zip(segs, segs[1:])),
        "starts_on_shot_cut": round(first_seg["start"], 2) in starts,
        "ends_on_shot_cut": round(last_seg["end"], 2) in ends,
        "hook_within_3s": bool(first_beat and first_beat.kind != "sfx" and first_beat.start - first_seg["start"] <= 3.0),
        "ends_unresolved": _hits(CALM_END, tail_txt) == 0,
    }
    p.checks = c
    p.flags = [k for k, v in c.items() if not v and k not in ("starts_on_shot_cut", "ends_on_shot_cut")] + list(p.notes)
    if p.heur and p.scores:
        gap = abs(_composite_llm(p.scores) - p.heur["total"] / HEUR_MAX * 10)
        if gap >= 3.5: p.flags.append(f"model_vs_rules_disagree({gap:.1f})")
    if p.spoiler_risk == "high": p.flags.append("spoiler_risk_high")


def _composite_llm(sc: dict) -> float:
    g = lambda k: float(sc.get(k, 0) or 0)
    return 0.30 * g("hook") + 0.30 * g("cliffhanger") + 0.20 * g("standalone") + 0.20 * g("intensity")


def _composite(p: Promo) -> float:
    h = p.heur.get("total", 0) / HEUR_MAX * 10
    if p.source == "llm" and p.scores:
        c = 0.85 * _composite_llm(p.scores) + 0.15 * h
        if p.spoiler_risk == "high": c -= 1.0
        elif p.spoiler_risk == "low": c -= 0.2
        return round(c, 3)
    return round(h, 3)


def heuristic_promos(ep: Episode, ix: EpisodeIndex, wins: list[Window], n=2, source="heuristic") -> list[Promo]:
    out = []
    for w in pick_nonoverlapping(wins, n):
        if w.heur["total"] < HEUR_FLOOR: continue
        p = build_promo(ep, ix, f"ep{ep.num:02d}_{len(out)+1}", (w.first_id, w.last_id), None, source)
        if not p: continue
        p.hook = f"Opens on: {p.hook_line}"
        p.cliffhanger = f"Cuts on: {p.end_line}"
        p.why = (f"[auto] rule score hook {w.heur['hook']}, cliffhanger {w.heur['cliff']}, "
                 f"standalone {w.heur['standalone']}, intensity {w.heur['intensity']}")
        out.append(p)
    return out


def llm_promos(ep: Episode, ix: EpisodeIndex, wins: list[Window], llm: LLM, syn: str, log: list) -> list[Promo]:
    cands = pick_nonoverlapping(wins, SHORTLIST_K)
    try:
        data = llm.complete_json(SYSTEM_JUDGE, judge_prompt(ep, cands, syn), tag=f"judge_ep{ep.num:02d}")
        items = data.get("promos", [])
        if not isinstance(items, list): raise LLMError("'promos' is not a list")
    except FatalLLMError:
        raise
    except (LLMError, AttributeError) as e:
        log.append(f"ep{ep.num}: LLM failed ({e}); fell back to rules")
        return heuristic_promos(ep, ix, wins, 2, source="heuristic-fallback")
    out: list[Promo] = []
    for it in items[:2]:
        try:
            main = (str(it["start_beat"]).strip(), str(it["end_beat"]).strip())
            ctx = None
            if it.get("context_start_beat") and it.get("context_end_beat"):
                ctx = (str(it["context_start_beat"]).strip(), str(it["context_end_beat"]).strip())
            p = build_promo(ep, ix, f"ep{ep.num:02d}_{len(out)+1}", main, ctx, "llm")
        except (KeyError, TypeError):
            p = None
        if not p:
            log.append(f"ep{ep.num}: rejected an LLM promo (bad ids or outside 20-60 s): {it.get('start_beat')}-{it.get('end_beat')}")
            continue
        if any(min(p.segments[-1]["end"], q.segments[-1]["end"]) - max(p.segments[-1]["start"], q.segments[-1]["start"]) > 5 for q in out):
            log.append(f"ep{ep.num}: dropped overlapping duplicate")
            continue
        p.hook, p.cliffhanger, p.why = _clean(it.get("hook", ""), 220), _clean(it.get("cliffhanger", ""), 220), _clean(it.get("why", ""), 260)
        p.scores = {k: float(it.get("scores", {}).get(k, 0) or 0) for k in ("hook", "cliffhanger", "standalone", "intensity")}
        p.spoiler_risk = it.get("spoiler_risk", "none") if it.get("spoiler_risk") in ("none", "low", "high") else "none"
        out.append(p)
    if not out and items:                                  # every LLM pick was invalid -> do not return nothing
        log.append(f"ep{ep.num}: all LLM picks invalid; fell back to rules")
        return heuristic_promos(ep, ix, wins, 1, source="heuristic-fallback")
    return out


# ------------------------------------------------------------------------------------------------------------------
def rank_promos(promos: list[Promo], llm: LLM | None, top_n: int, log: list) -> list[Promo]:
    for p in promos: p.composite = _composite(p)
    ordered = sorted(promos, key=lambda p: -p.composite)
    shortlist = ordered[: max(top_n * 3, 30)]
    llm_order: dict[str, str] = {}
    if llm and shortlist:
        cards = "\n".join(
            f"CARD id={p.id} | ep {p.ep} | {p.duration:.0f}s | hook: {p.hook} | cliffhanger: {p.cliffhanger} | why: {p.why} | "
            f"scores h{p.scores.get('hook')}/c{p.scores.get('cliffhanger')}/s{p.scores.get('standalone')}/i{p.scores.get('intensity')} | "
            f"spoiler_risk={p.spoiler_risk}" for p in shortlist)
        try:
            data = llm.complete_json(SYSTEM_RANK, f"STAGE=RANK\nN={top_n}\n{cards}\n\n{RANK_SCHEMA}", tag="rank")
            for it in data.get("ranking", []):
                pid = str(it.get("id", "")).strip()
                if pid in {p.id for p in shortlist} and pid not in llm_order:
                    llm_order[pid] = _clean(it.get("why_first", ""), 240)
        except FatalLLMError:
            raise
        except (LLMError, AttributeError) as e:
            log.append(f"global ranking: LLM failed ({e}); used composite score")
    # final order: LLM's picks first (in its order), then the rest by composite. Cap 1 per episode in the post-first list.
    by_id = {p.id: p for p in shortlist}
    head = [by_id[i] for i in llm_order] if llm_order else []
    pool = head + [p for p in ordered if p not in head]
    final, seen_ep = [], set()
    for p in pool:
        if len(final) < top_n and p.ep in seen_ep: continue
        final.append(p); seen_ep.add(p.ep)
    # anything skipped by the per-episode cap goes after the post-first list, by composite
    rest = [p for p in ordered if p not in final]
    final += rest
    for k, p in enumerate(final, 1):
        p.rank = k
        p.why_first = llm_order.get(p.id, "")
    return final


def run(pack_dir: str, out_dir: str, llm: LLM | None = None, top_n: int = 10, only_eps: list[int] | None = None,
        progress=print) -> dict:
    t0 = time.time()
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    eps = load_pack(pack_dir)
    if not eps: raise SystemExit(f"No screenplay .txt files found under {pack_dir}")
    syn = synopsis(eps)
    if llm:
        progress(f"Checking model access: {llm.ping()} ... ok" + (f"  ({llm.model_note})" if llm.model_note else ""))
    log: list[str] = []
    promos: list[Promo] = []
    stats = {"episodes": len(eps), "windows": 0}
    for ep in eps:
        if only_eps and ep.num not in only_eps: continue
        ix, wins = enumerate_windows(ep)
        stats["windows"] += len(wins)
        if not wins:
            log.append(f"ep{ep.num}: no legal 20-60 s window (episode too short?)"); continue
        ps = llm_promos(ep, ix, wins, llm, syn, log) if llm else heuristic_promos(ep, ix, wins, 2)
        for p in ps: run_checks(ep, ix, p)
        promos += ps
        progress(f"ep {ep.num:02d}: {len(ps)} promo(s)  [{', '.join(fmt(p.segments[-1]['start']) + '-' + fmt(p.segments[-1]['end']) for p in ps)}]")
    progress("Ranking the best promos across the whole show ...")
    ranked = rank_promos(promos, llm, top_n, log)
    from .report import write_all
    summary = write_all(out, eps, ranked, top_n, llm, log, stats, time.time() - t0)
    return summary
