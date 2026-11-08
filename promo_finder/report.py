from __future__ import annotations
import csv, json, statistics as st
from pathlib import Path
from .parse import fmt, Episode


def seg_str(p) -> str:
    return "  →  ".join(f"Ep {s['episode']} {fmt(s['start'])}–{fmt(s['end'])}" for s in p.segments)


def _preview(ep: Episode, p) -> tuple[list[str], list[str]]:
    s0, e1 = p.segments[-1]["start"], p.segments[-1]["end"]
    first = [b for b in ep.beats if s0 - 0.05 <= b.start < s0 + 3.0 and b.kind != "sfx"]
    last = [b for b in ep.beats if b.end <= e1 + 0.05 and b.end > e1 - 6.0 and b.kind != "sfx"][-3:]
    f = lambda b: (f'{b.speaker.upper()}: "{b.text}"' if b.kind == "dialogue" else f"[action] {b.text}")[:170]
    return [f(b) for b in first], [f(b) for b in last]


CSV_HEADER = ["Rank", "Post first", "Episode", "Clip (episode, start-end)", "Length (s)", "Rating (0-10)", "Hook", "Cliffhanger",
              "Why it works", "Hook score", "Cliffhanger score", "Standalone score", "Intensity score", "Spoiler risk",
              "Opening line (script)", "Last line (script)", "Picked by", "Needs review"]


def write_csv(path: Path, rows: list[dict]) -> None:
    """Friendly columns for Excel/Sheets. utf-8-sig so Excel on Windows shows accents/quotes correctly."""
    from .html_report import sub_scores
    f1 = lambda v: "" if v is None else f"{float(v):.1f}"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for r in rows:
            sub, _ = sub_scores(r)
            w.writerow([r["rank"], "YES" if r["post_first"] else "", r["episode"], r["segments_text"].replace("\u2013", "-"),
                        r["duration_s"], f1(r["composite"]), r["hook"], r["cliffhanger"], r["why_it_works"],
                        f1(sub["Hook"]), f1(sub["Cliffhanger"]), f1(sub["Standalone"]), f1(sub["Intensity"]),
                        r["spoiler_risk"], r["hook_line_verbatim"], r["end_line_verbatim"],
                        "AI" if r["source"] == "llm" else "Rules", "; ".join(r["flags"])])


def write_all(out: Path, eps: list[Episode], ranked, top_n: int, llm, log: list, stats: dict, elapsed: float) -> dict:
    epmap = {e.num: e for e in eps}
    mode = f"{llm.provider}:{llm.model}" if llm else "rules-only (no AI model)"

    # ---------------- machine-readable ------------------------------------------------------------------------
    rows = []
    for p in ranked:
        rows.append({"rank": p.rank, "id": p.id, "episode": p.ep, "segments": p.segments,
                     "segments_text": seg_str(p), "duration_s": round(p.duration, 1), "hook": p.hook,
                     "cliffhanger": p.cliffhanger, "why_it_works": p.why, "why_ranked_here": p.why_first,
                     "hook_line_verbatim": p.hook_line, "end_line_verbatim": p.end_line, "scores": p.scores,
                     "rule_scores": p.heur, "spoiler_risk": p.spoiler_risk, "composite": p.composite,
                     "source": p.source, "checks": p.checks, "flags": p.flags,
                     "post_first": p.rank <= top_n})
    (out / "promos.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    write_csv(out / "promos.csv", rows)
    from .html_report import build_html
    (out / "PROMO_REPORT.html").write_text(build_html(rows, {"mode": mode, "episodes": len(eps)}, top_n), encoding="utf-8")

    # ---------------- human-readable ranked list --------------------------------------------------------------
    md = [f"# Promo shortlist — {len(ranked)} promos across {len(eps)} episodes",
          f"_Mode: **{mode}**. Timestamps are mm:ss.xx inside each episode and already snapped to shot cuts._\n",
          f"## Post these first (top {min(top_n, len(ranked))})\n"]
    for p in ranked[:top_n]:
        fl, ll = _preview(epmap[p.ep], p)
        md += [f"### #{p.rank} · {seg_str(p)} · {p.duration:.0f}s · score {p.composite:.1f}/10",
               f"- **Hook:** {p.hook}", f"- **Cliffhanger:** {p.cliffhanger}", f"- **Why it works:** {p.why}"]
        if p.why_first: md.append(f"- **Why it ranks here:** {p.why_first}")
        md.append(f"- **First 3 s (verbatim):** " + " / ".join(fl))
        md.append(f"- **Last lines (verbatim):** " + " / ".join(ll))
        if p.flags: md.append(f"- ⚠️ **Review:** {', '.join(p.flags)}")
        md.append("")
    md += ["## Everything found (ranked)\n", "| # | Episode | Segment(s) | s | Score | Hook | Cliffhanger | Flags |", "|---|---|---|---|---|---|---|---|"]
    for p in ranked:
        md.append(f"| {p.rank} | {p.ep} | {seg_str(p).replace('|', '/')} | {p.duration:.0f} | {p.composite:.1f} | "
                  f"{p.hook[:80].replace('|', '/')} | {p.cliffhanger[:80].replace('|', '/')} | {', '.join(p.flags)} |")
    (out / "PROMOS_RANKED.md").write_text("\n".join(md), encoding="utf-8")

    # ---------------- quality report --------------------------------------------------------------------------
    n = max(len(ranked), 1)
    chk_names = list(ranked[0].checks) if ranked else []
    pass_rate = {c: sum(1 for p in ranked if p.checks.get(c)) for c in chk_names}
    durs = [p.duration for p in ranked] or [0]
    by_src = {s: sum(1 for p in ranked if p.source == s) for s in ("llm", "heuristic", "heuristic-fallback")}
    ep_with = {p.ep for p in ranked}
    none_eps = [e.num for e in eps if e.num not in ep_with]
    speakers = lambda p: len({b.speaker for b in epmap[p.ep].beats if b.kind == "dialogue"
                              and b.start >= p.segments[-1]["start"] - .05 and b.end <= p.segments[-1]["end"] + .05})
    act_open = sum(1 for p in ranked if p.hook_line.startswith("[action]"))
    ep_end = sum(1 for p in ranked if p.heur.get("at_episode_end"))
    many_spk = sum(1 for p in ranked if speakers(p) >= 4)
    late = sum(1 for p in ranked if p.ep > 35)
    flagged = [p for p in ranked if p.flags]
    u = llm.usage if llm else None
    q = [f"# Quality report", f"- Mode: **{mode}**", f"- Episodes parsed: {len(eps)} · total runtime {sum(e.duration for e in eps)/60:.1f} min · "
         f"{sum(len(e.beats) for e in eps)} beats · {sum(len(e.shots) for e in eps)} camera shots · {stats['windows']} legal 20–60 s windows scored by code",
         f"- Promos found: **{len(ranked)}** (llm {by_src['llm']}, rules {by_src['heuristic']}, rules-fallback {by_src['heuristic-fallback']}) · "
         f"episodes with ≥1 promo: {len(ep_with)}/{len(eps)}" + (f" · none in: {none_eps}" if none_eps else ""),
         f"- Wall-clock: {elapsed:.0f}s\n", "## 1. Hard-rule checks (run by code on every promo, whoever picked it)", "| check | pass | % |", "|---|---|---|"]
    for c, v in pass_rate.items():
        q.append(f"| {c} | {v}/{len(ranked)} | {100*v/n:.0f}% |")
    q += [f"\nDuration: min {min(durs):.1f}s · median {st.median(durs):.1f}s · max {max(durs):.1f}s\n",
          "## 2. Patterns where the picker is likely weak (auto-measured; read with the samples)",
          f"- Opens on an *action* line rather than speech: {act_open}/{len(ranked)} ({100*act_open/n:.0f}%) — visual hooks depend on the video, which we cannot see.",
          f"- Ends exactly at the episode's last second: {ep_end}/{len(ranked)} ({100*ep_end/n:.0f}%) — episode endings are authored cliffhangers, so rules over-favour them; some are cheaper to pick than they are good.",
          f"- Clip has ≥4 speakers (hard for strangers to follow): {many_spk}/{len(ranked)}",
          f"- From episodes 36–50 (heavy backstory dependence): {late}/{len(ranked)} ({100*late/n:.0f}%)",
          f"- Flagged for human review: {len(flagged)}/{len(ranked)}\n"]
    if flagged:
        q += ["| id | segment | flags |", "|---|---|---|"] + [f"| {p.id} | {seg_str(p)} | {', '.join(p.flags)} |" for p in flagged[:60]]
    q += ["\n## 3. Run log (rejections, fallbacks, failures)"] + ([f"- {m}" for m in log] or ["- clean run: nothing rejected, no fallbacks"])
    if u:
        per_ep = (u.tokens_in + u.tokens_out) / max(len(eps), 1)
        q += ["\n## 4. Model usage", f"- API calls {u.calls} (cache hits {u.cached}, failures {u.failures})",
              f"- Tokens in {u.tokens_in:,} / out {u.tokens_out:,} → ≈{per_ep:,.0f} tokens per episode",
              f"- Extrapolation: a 100-episode show ≈ {per_ep*100/1e6:.2f} M tokens in total; "
              "multiply by your model's per-token price (free tier: $0)."]
    pw = [f"ep{e.num}: " + "; ".join(e.warnings) for e in eps if e.warnings]
    q += ["\n## 5. Input warnings"] + ([f"- {w}" for w in pw] or ["- none: all episodes parsed cleanly"])
    (out / "QUALITY_REPORT.md").write_text("\n".join(q), encoding="utf-8")

    insights = {"promos": len(ranked), "opens_on_action": act_open, "ends_at_episode_end": ep_end, "many_speakers": many_spk,
                "late_episodes": late, "flagged": len(flagged), "episodes_without_promo": none_eps,
                "dur_min": round(min(durs), 1), "dur_median": round(st.median(durs), 1), "dur_max": round(max(durs), 1),
                "check_pass": pass_rate, "by_source": by_src}
    summary = {"mode": mode, "model": (llm.model if llm else ""), "model_note": (getattr(llm, "model_note", "") if llm else ""),
               "insights": insights, "episodes": len(eps), "promos": len(ranked), "post_first": min(top_n, len(ranked)),
               "check_pass": {c: f"{v}/{len(ranked)}" for c, v in pass_rate.items()}, "flagged": len(flagged),
               "log": log, "elapsed_s": round(elapsed, 1),
               "usage": (u.__dict__ if u else None)}
    (out / "run_summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    return summary
