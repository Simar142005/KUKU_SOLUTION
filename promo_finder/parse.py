"""Parse Kuku-style screenplay .txt files into episodes -> beats (what is said/done) + shots (camera cuts).

Format (case varies between files, e.g. 'Scene heading' vs 'SCENE HEADING'):
    EPISODE NUMBER / EPISODE LOGLINE / CONTINUITY NOTES
    SCENE 01 / Scene heading / Scene start / Scene end
    **CAMERA:** | **ACTION:** | **SOUND FX:** | **SPEAKER (tone):**
    Start: (mm:ss.xx) | End: (mm:ss.xx)
    text...
Everything is parsed defensively; oddities are collected in Episode.warnings instead of crashing.
"""
from __future__ import annotations
import re, glob, os
from dataclasses import dataclass, field

TS = r"(\d+):(\d{2})(?:\.(\d+))?"
TS_RE = re.compile(TS)


def ts(s: str) -> float:
    m = TS_RE.search(s)
    if not m:
        raise ValueError(f"bad timestamp: {s!r}")
    mins, secs, frac = m.groups()
    return int(mins) * 60 + int(secs) + (float("0." + frac) if frac else 0.0)


def fmt(t: float) -> str:
    t = max(0.0, t)
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:05.2f}"


@dataclass
class Beat:                      # something an audience hears or sees happen
    id: str                      # e.g. "E07"
    kind: str                    # dialogue | action | sfx
    start: float
    end: float
    text: str
    speaker: str = ""            # dialogue only
    tone: str = ""               # dialogue only, e.g. "Cold, Commanding"
    scene: int = 0


@dataclass
class Shot:                      # a camera cut: natural edit points
    start: float
    end: float
    text: str


@dataclass
class Episode:
    num: int
    logline: str
    continuity: str
    duration: float
    beats: list[Beat] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    scenes: list[tuple[int, str, float, float]] = field(default_factory=list)  # (no, heading, start, end)
    warnings: list[str] = field(default_factory=list)
    path: str = ""

    def beat(self, bid: str) -> Beat | None:
        return next((b for b in self.beats if b.id == bid), None)


_HEAD = re.compile(r"^\*\*(.+?)\*\*\s*$")
_STARTEND = re.compile(r"^Start:\s*\(\s*" + TS + r"\s*\)\s*(?:\|\s*End:\s*\(\s*" + TS + r"\s*\))?", re.I)


def _split_label(label: str):
    label = label.strip().rstrip(":").strip()
    name = re.split(r"\s*\(", label, 1)[0].strip()
    tags = re.findall(r"\(([^)]*)\)", label)
    tags = [t for t in tags if t.strip().upper() not in ("O.S.", "V.O.", "O.C.", "CONT'D")]
    return name, ", ".join(tags)


def parse_episode(path: str) -> Episode:
    raw = open(path, encoding="utf-8-sig", errors="replace").read()   # utf-8-sig: tolerate a BOM from Windows editors
    lines = raw.splitlines()
    warns: list[str] = []

    def field_(name):
        m = re.search(rf"^{name}:\s*(.*)$", raw, re.I | re.M)
        return m.group(1).strip() if m else ""

    mnum = re.search(r"(\d+)", field_("EPISODE NUMBER"))
    if mnum:
        num = int(mnum.group(1))
    else:
        mf = re.search(r"episode-(\d+)", os.path.basename(path))
        num = int(mf.group(1)) if mf else 0
        warns.append("episode number missing in header; taken from filename")

    ep = Episode(num=num, logline=field_("EPISODE LOGLINE"), continuity=field_("CONTINUITY NOTES"),
                 duration=0.0, path=path)
    scene_no, scene_idx = 0, -1
    i, n = 0, len(lines)
    raw_events = []
    while i < n:
        line = lines[i].strip()
        ms = re.match(r"^SCENE\s+(\d+)\s*$", line, re.I)
        if ms:
            scene_no = int(ms.group(1))
            head, s0, s1 = "", None, None
            j = i + 1
            while j < n and j < i + 8:
                l2 = lines[j].strip()
                if re.match(r"^scene heading:", l2, re.I): head = l2.split(":", 1)[1].strip()
                elif re.match(r"^scene start:", l2, re.I): s0 = ts(l2.split(":", 1)[1])
                elif re.match(r"^scene end:", l2, re.I): s1 = ts(l2.split(":", 1)[1])
                j += 1
            if s0 is not None and s1 is not None:
                ep.scenes.append((scene_no, head, s0, s1))
            else:
                warns.append(f"scene {scene_no}: missing start/end")
            i += 1
            continue
        mh = _HEAD.match(line)
        if mh and i + 1 < n:
            nxt = lines[i + 1].strip()
            mt = _STARTEND.match(nxt)
            if mt:
                g = mt.groups()
                s = int(g[0]) * 60 + int(g[1]) + (float("0." + g[2]) if g[2] else 0.0)
                if g[3] is not None:
                    e = int(g[3]) * 60 + int(g[4]) + (float("0." + g[5]) if g[5] else 0.0)
                else:
                    e = s + 1.0
                    warns.append(f"{mh.group(1)} at {fmt(s)} has no End; assumed +1s")
                if e < s:
                    warns.append(f"end<start at {fmt(s)}; swapped")
                    s, e = e, s
                body = []
                k = i + 2
                while k < n and lines[k].strip() and not _HEAD.match(lines[k].strip()) \
                        and not lines[k].strip().startswith("--- SCRIPT END"):
                    body.append(lines[k].strip())
                    k += 1
                raw_events.append((mh.group(1), s, e, " ".join(body), scene_no))
                i = k
                continue
        i += 1

    raw_events.sort(key=lambda x: (x[1], x[2]))
    bn = 0
    for label, s, e, text, sc in raw_events:
        name, tags = _split_label(label)
        up = name.upper()
        if up == "CAMERA":
            ep.shots.append(Shot(s, e, text))
            continue
        bn += 1
        bid = f"E{bn:02d}"
        if up == "ACTION":
            ep.beats.append(Beat(bid, "action", s, e, text, scene=sc))
        elif up in ("SOUND FX", "SOUND", "SFX", "MUSIC", "SOUND EFFECT", "SOUND EFFECTS"):
            ep.beats.append(Beat(bid, "sfx", s, e, text, scene=sc))
        else:
            ep.beats.append(Beat(bid, "dialogue", s, e, text.strip().strip('"').strip(), name.title(), tags, sc))

    ends = [e for *_, e in raw_events] + [sc[3] for sc in ep.scenes]
    ep.duration = max(ends) if ends else 0.0
    if not ep.beats: warns.append("no beats parsed")
    if not ep.shots: warns.append("no camera shots parsed")
    for a, b in zip(ep.scenes, ep.scenes[1:]):
        if abs(a[3] - b[2]) > 0.6:
            warns.append(f"scene {a[0]}->{b[0]} gap/overlap {b[2]-a[3]:+.1f}s")
    ep.warnings = warns
    return ep


def load_pack(folder: str) -> list[Episode]:
    """Load every episode-*.txt under folder (recursive), ordered by episode number."""
    files = sorted(glob.glob(os.path.join(folder, "**", "*.txt"), recursive=True))
    eps = [parse_episode(f) for f in files]
    eps = [e for e in eps if e.beats]
    eps.sort(key=lambda e: e.num)
    return eps
