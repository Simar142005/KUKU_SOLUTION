"""Offline tests on a SYNTHETIC episode (no confidential content). Run:  python tests/smoke_test.py"""
import os, sys, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from promo_finder.parse import parse_episode, load_pack, fmt, ts
from promo_finder.candidates import enumerate_windows, MIN_LEN, MAX_LEN
from promo_finder import pipeline as P, llm as L


def make_episode(upper=False, n=40):
    H = (lambda s: s.upper()) if upper else (lambda s: s)
    out = ["EPISODE NUMBER: Episode 7", "EPISODE LOGLINE: A test.", "CONTINUITY NOTES: none", "", "--- SCRIPT START ---", "",
           "SCENE 01", f"{H('Scene heading')}: INT. HALL – DAY", f"{H('Scene start')}: 00:00.00", f"{H('Scene end')}: 02:00.00", "",
           f"{H('Actions and dialogue')}:", ""]
    t = 0.0
    for k in range(n):
        out += ["**CAMERA:**", f"Start: ({fmt(t)}) | End: ({fmt(t+3)})", "Close-up.", ""]
        if k == 5:
            out += ["**SOUND FX:**", f"Start: ({fmt(t)}) | End: ({fmt(t+2)})", "A low sting.", ""]
        out += [f"**HERO (Furious):**", f"Start: ({fmt(t+0.2)}) | End: ({fmt(t+2.8)})", f'"How dare you, line {k}?"', ""]
        t += 3
    out += ["--- SCRIPT END ---"]
    return "\n".join(out)


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: check.failed += 1
check.failed = 0

tmp = tempfile.mkdtemp()
for name, up in (("episode-007-a.txt", False), ("episode-008-b.txt", True)):
    open(os.path.join(tmp, name), "w", encoding="utf-8").write(make_episode(up).replace("Episode 7", "Episode 7" if not up else "Episode 8"))
eps = load_pack(tmp)
check(len(eps) == 2, "loads both files (lower- and UPPER-case field names)")
check(all(len(e.beats) >= 40 and len(e.shots) == 40 for e in eps), "parses beats and shots")
check(ts("01:05.50") == 65.5 and fmt(65.5) == "01:05.50", "timestamp round-trip")
ep = eps[0]
ix, wins = enumerate_windows(ep)
check(len(wins) > 0 and all(MIN_LEN <= w.dur <= MAX_LEN for w in wins), "every candidate window is 20-60 s")
check(all(ep.beats[ix.idx[w.first_id]].kind != "sfx" for w in wins), "no window opens on a sound effect")

# over-long pick is trimmed to fit; sfx opener is shifted
last = ep.beats[-1].id
p = P.build_promo(ep, ix, "t", (ep.beats[10].id, ep.beats[ix.idx[ep.beats[10].id] + 22].id), None, "llm")
check(p is not None and p.duration <= MAX_LEN and "auto_trimmed_end_to_fit_60s" in p.notes, "over-long LLM pick auto-trimmed to <=60 s")
sfx = next(b for b in ep.beats if b.kind == "sfx")
p = P.build_promo(ep, ix, "t", (sfx.id, ep.beats[ix.idx[sfx.id] + 14].id), None, "llm")
check(p is not None and "opened_on_sfx_shifted" in p.notes, "SFX opener shifted to a real beat")
check(P.build_promo(ep, ix, "t", ("E999", "E1000"), None, "llm") is None, "unknown beat ids rejected")
check(P.build_promo(ep, ix, "t", (ep.beats[2].id, ep.beats[5].id), None, "llm") is None, "too-short pick (<20 s) rejected")

class Fake:
    provider, model, usage = "fake", "fake", L.Usage()
    def __init__(s, resp): s.resp = resp
    def complete_json(s, *a, **k):
        if isinstance(s.resp, Exception): raise s.resp
        return s.resp
for name, resp, want in [("garbage JSON", L.LLMError("bad"), "heuristic-fallback"),
                         ("promos not a list", {"promos": "x"}, "heuristic-fallback"),
                         ("empty list is respected", {"promos": []}, None)]:
    got = P.llm_promos(ep, ix, wins, Fake(resp), "", [])
    check((got[0].source == want) if want else got == [], f"LLM output case: {name}")
try:
    P.llm_promos(ep, ix, wins, Fake(L.FatalLLMError("bad key")), "", []); check(False, "fatal error propagates")
except L.FatalLLMError:
    check(True, "fatal (config) error stops the run instead of silently falling back")

out = tempfile.mkdtemp()
s = P.run(tmp, out, None, top_n=3)
check(os.path.exists(os.path.join(out, "PROMOS_RANKED.md")) and s["promos"] > 0, "end-to-end rules run writes outputs")
rows = json.load(open(os.path.join(out, "promos.json"), encoding="utf-8"))
check(all(20 <= r["duration_s"] <= 60 for r in rows), "all output promos obey 20-60 s")
s = P.run(tmp, out, L.LLM("mock", rpm=0), top_n=3)
check(s["promos"] > 0, "end-to-end mock-model run works")
print("\n%s" % ("ALL TESTS PASSED" if not check.failed else f"{check.failed} FAILED"))
sys.exit(1 if check.failed else 0)
