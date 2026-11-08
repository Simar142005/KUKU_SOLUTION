"""Score a promo run against the hand-labelled reference windows.

    python eval/evaluate.py output/promos.json eval/gold_labels.json

hit  (strict)  : pick and gold window overlap with IoU >= 0.40
hit  (lenient) : overlap covers >= 60% of the SHORTER of the two (same moment, different trim)
Reports: episode hit-rate (does the tool find *a* good moment in the episode?), recall of 'strong' windows,
precision (share of picks that land on a labelled moment) and prints every miss so failures can be read.
"""
import json, sys

def iou(a, b):
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    return inter / ((a[1]-a[0]) + (b[1]-b[0]) - inter) if inter else 0.0

def cover(a, b):
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    return inter / min(a[1]-a[0], b[1]-b[0])

def evaluate(promos, gold):
    by_ep = {}
    for p in promos:
        seg = p["segments"][-1]                       # the main (payoff) segment
        by_ep.setdefault(p["episode"], []).append((seg["start"], seg["end"], p))
    eps = {int(k): v for k, v in gold["episodes"].items()}
    res = dict(episodes=len(eps), ep_hit_strict=0, ep_hit_len=0, strong=0, strong_hit_strict=0, strong_hit_len=0,
               picks=0, picks_hit_len=0, misses=[])
    for e, gw in eps.items():
        picks = by_ep.get(e, [])
        res["picks"] += len(picks)
        any_s = any_l = False
        for p in picks:
            if any(cover((p[0], p[1]), g["w"]) >= 0.6 for g in gw): res["picks_hit_len"] += 1
        for g in gw:
            hs = any(iou((s, t), g["w"]) >= 0.40 for s, t, _ in picks)
            hl = any(cover((s, t), g["w"]) >= 0.60 for s, t, _ in picks)
            any_s |= hs; any_l |= hl
            if g["s"] == "strong":
                res["strong"] += 1; res["strong_hit_strict"] += hs; res["strong_hit_len"] += hl
            if not hl:
                res["misses"].append(f"ep{e} missed [{g['w'][0]:.0f}-{g['w'][1]:.0f}s] ({g['s']}): {g['note']}")
        res["ep_hit_strict"] += any_s; res["ep_hit_len"] += any_l
        if not picks: res["misses"].append(f"ep{e}: tool returned NO promo")
    return res

if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        try: _s.reconfigure(encoding="utf-8", errors="replace")      # old Windows consoles can't print every character
        except Exception: pass
    promos = json.load(open(sys.argv[1], encoding="utf-8")); gold = json.load(open(sys.argv[2], encoding="utf-8"))
    r = evaluate(promos, gold)
    n = r["episodes"]
    print(f"Episodes with a labelled moment found  (strict IoU>=.4): {r['ep_hit_strict']}/{n}   (lenient): {r['ep_hit_len']}/{n}")
    print(f"'Strong' reference windows recovered   (strict): {r['strong_hit_strict']}/{r['strong']}   (lenient): {r['strong_hit_len']}/{r['strong']}")
    print(f"Picks that land on a labelled moment   (lenient): {r['picks_hit_len']}/{r['picks']}")
    print("\nMisses:"); [print(" -", m) for m in r["misses"]]
