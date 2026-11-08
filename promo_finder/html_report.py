"""Self-contained, printable HTML report with ratings. Built only from promos.json rows + run summary,
so it can be regenerated at any time (also for older runs). No scripts, no external files."""
from __future__ import annotations
import html, time

_CSS = """
:root{--ink:#1c1b22;--mut:#6b6a76;--line:#e6e4ee;--bg:#f7f6fb;--acc:#5b3df5;--good:#12805c;--mid:#b7791f;--low:#c0392b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:34px 0 12px}
.sub{color:var(--mut);margin:0 0 14px}
.legend{background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px 16px;color:var(--mut);font-size:13.5px}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:14px 0;page-break-inside:avoid}
.top{display:flex;gap:14px;align-items:center;flex-wrap:wrap}
.rank{font-weight:700;font-size:13px;color:#fff;background:var(--acc);border-radius:999px;padding:3px 10px}
.when{font-size:18px;font-weight:650}.dur{color:var(--mut)}
.score{margin-left:auto;text-align:center;border-radius:12px;padding:6px 14px;font-weight:700;font-size:22px;line-height:1.1}
.score small{display:block;font-size:11px;font-weight:600;opacity:.8}
.s-good{background:#e4f6ee;color:var(--good)}.s-mid{background:#fdf2dc;color:var(--mid)}.s-low{background:#fbe5e2;color:var(--low)}
.bars{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:12px 0}
.bar b{font-size:12px;color:var(--mut);font-weight:600;display:flex;justify-content:space-between}
.bar i{display:block;height:7px;border-radius:5px;background:#ece9f7;margin-top:3px;overflow:hidden}
.bar i u{display:block;height:100%;background:var(--acc);text-decoration:none}
dl{margin:8px 0 0}dt{font-weight:650;margin-top:8px;font-size:13px;color:var(--mut);text-transform:uppercase;letter-spacing:.03em}
dd{margin:2px 0 0}.q{font-style:italic;color:#3b3a46;border-left:3px solid var(--line);padding-left:10px}
.warn{margin-top:10px;background:#fff6e5;border:1px solid #f1d9a6;border-radius:8px;padding:6px 10px;font-size:13px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13.5px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{background:#f0eefa;font-size:12px;text-transform:uppercase;letter-spacing:.03em;color:var(--mut)}
tr:last-child td{border-bottom:0}.num{text-align:right;white-space:nowrap}
.foot{margin-top:36px;color:var(--mut);font-size:12.5px;border-top:1px solid var(--line);padding-top:12px}
@media(max-width:640px){.bars{grid-template-columns:repeat(2,1fr)}.score{margin-left:0}}
@media print{body{background:#fff}.wrap{padding:0}.card{border-color:#ccc}}
"""


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


def _mmss(t: float) -> str:
    m, s = divmod(float(t), 60)
    return f"{int(m):02d}:{s:05.2f}"


def _segments(r: dict) -> str:
    return " &rarr; ".join(f"Ep&nbsp;{_e(s['episode'])}&nbsp;&nbsp;{_mmss(s['start'])}&ndash;{_mmss(s['end'])}" for s in r["segments"])


def _cls(v: float) -> str:
    return "s-good" if v >= 7.5 else "s-mid" if v >= 6 else "s-low"


def sub_scores(r: dict) -> tuple[dict, str]:
    """(hook, cliffhanger, standalone, intensity) 0-10, and where they came from."""
    sc = r.get("scores") or {}
    if sc:
        return {"Hook": sc.get("hook"), "Cliffhanger": sc.get("cliffhanger"), "Standalone": sc.get("standalone"),
                "Intensity": sc.get("intensity")}, "AI"
    rs = r.get("rule_scores") or {}
    return {"Hook": rs.get("hook"), "Cliffhanger": rs.get("cliff"), "Standalone": rs.get("standalone"),
            "Intensity": rs.get("intensity")}, "Rules"


def _card(r: dict) -> str:
    sub, src = sub_scores(r)
    bars = "".join(
        f'<div class="bar"><b><span>{_e(k)}</span><span>{"" if v is None else f"{float(v):.1f}"}</span></b>'
        f'<i><u style="width:{0 if v is None else max(0, min(100, float(v) * 10)):.0f}%"></u></i></div>' for k, v in sub.items())
    comp = float(r.get("composite") or 0)
    rows = [("Hook (first 3 seconds)", r.get("hook")), ("Cliffhanger (ending)", r.get("cliffhanger")),
            ("Why it works", r.get("why_it_works")), ("Why it ranks here", r.get("why_ranked_here"))]
    dl = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows if v)
    if r.get("hook_line_verbatim"):
        dl += f'<dt>Opening line (from the script)</dt><dd class="q">{_e(r["hook_line_verbatim"])}</dd>'
    if r.get("end_line_verbatim"):
        dl += f'<dt>Last line (from the script)</dt><dd class="q">{_e(r["end_line_verbatim"])}</dd>'
    warn = f'<div class="warn"><b>Please review:</b> {_e("; ".join(r["flags"]))}</div>' if r.get("flags") else ""
    spoil = r.get("spoiler_risk") or "none"
    return (f'<div class="card"><div class="top"><span class="rank">#{_e(r["rank"])}</span>'
            f'<span class="when">{_segments(r)}</span><span class="dur">{float(r["duration_s"]):.0f} seconds</span>'
            f'<div class="score {_cls(comp)}">{comp:.1f}<small>out of 10</small></div></div>'
            f'<div class="bars">{bars}</div><div class="dur" style="font-size:12.5px">Sub-scores by: {src} &middot; '
            f'spoiler risk: {_e(spoil)}</div><dl>{dl}</dl>{warn}</div>')


def build_html(rows: list[dict], summary: dict, top_n: int = 10, title: str = "Promo shortlist") -> str:
    mode = summary.get("mode", "")
    n_eps = summary.get("episodes", len({r["episode"] for r in rows}))
    top = [r for r in rows if r.get("post_first")] or rows[:top_n]
    top_html = "".join(_card(r) for r in top)
    trs = []
    for r in rows:
        comp = float(r.get("composite") or 0)
        trs.append(f'<tr><td class="num">{_e(r["rank"])}</td><td class="num">{_e(r["episode"])}</td>'
                   f'<td>{_segments(r)}</td><td class="num">{float(r["duration_s"]):.0f}s</td>'
                   f'<td class="num"><b>{comp:.1f}</b></td><td>{_e(r.get("hook", ""))}</td>'
                   f'<td>{_e(r.get("cliffhanger", ""))}</td><td>{_e("; ".join(r.get("flags") or []))}</td></tr>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_e(title)}</title>'
            f'<style>{_CSS}</style></head><body><div class="wrap">'
            f'<h1>{_e(title)} &mdash; {len(rows)} promos from {_e(n_eps)} episodes</h1>'
            f'<p class="sub">Made {time.strftime("%d %b %Y, %H:%M")} &middot; engine: {_e(mode)}</p>'
            f'<div class="legend"><b>How to read this.</b> Each promo is a 20&ndash;60 second clip. Times are '
            f'minutes:seconds inside the episode. The <b>rating (0&ndash;10)</b> blends how strong the opening hook, the '
            f'cliffhanger ending and the stand-alone clarity are, plus how intense the moment is; clips that would '
            f'spoil the story are marked down. Anything under &ldquo;Please review&rdquo; needs a human look before posting.</div>'
            f'<h2>Post these first (top {len(top)})</h2>{top_html}'
            f'<h2>Every promo found, best first</h2><table><thead><tr><th>#</th><th>Ep</th><th>Clip</th><th>Length</th>'
            f'<th>Rating</th><th>Hook</th><th>Cliffhanger</th><th>Review</th></tr></thead><tbody>{"".join(trs)}</tbody></table>'
            f'<div class="foot">This report quotes short lines from the screenplay. The scripts are confidential, so share this '
            f'file only privately (not on a public page).</div></div></body></html>')
