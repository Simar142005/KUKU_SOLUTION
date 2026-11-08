"""Stage A (pure code, no AI): enumerate every legal clip window and score it with transparent rules.

Why code first: (1) constraints (20-60 s, cut on shot boundaries) are deterministic - never trust an LLM with
arithmetic; (2) it shrinks the LLM's job from 'read 100 minutes' to 'judge ~4 shortlisted windows per episode';
(3) it is the zero-cost fallback when no API key / quota is available.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from .parse import Episode, Beat, fmt

MIN_LEN, MAX_LEN = 20.0, 60.0

# ---- small, readable lexicons (deliberately simple; the LLM stage is where nuance lives) -------------------------
SHOCK_WORDS = r"betray|slap|dead|die[sd]?\b|kill|murder|poison|arrest|guards?|execut|hang|marr(?:y|ied|iage)|wife|husband|" \
              r"pregnan|secret|lie[sd]?\b|liar|truth|traitor|how dare|never|who are you|get out|blood|scream|forgive|" \
              r"hate|mercy|beg|kneel|witch|duke|duchess|prison|dungeon|burn|fire|alive|ring|crest|proof|confess|" \
              r"you will pay|regret|enough|mine\b|vow|swear|curse|ruin|destroy|dare|ashes|traitor|thief|stole"
TONE_WORDS = r"furious|shock|cold|menac|venom|gasp|scream|trembl|desperate|stunned|defiant|fierce|icy|seeth|savage|" \
             r"horrif|smug|gloat|plead|sob|roar|thunder|ominous|triumph|panic|disbelie|cruel|chilling|lethal|broken|" \
             r"hysteric|incredul|breathless|explosive|dangerous|contempt|trembling"
ACTION_WORDS = r"slap|strikes?\b|struck|grab|throw|hurl|draws?\b|sword|dagger|knife|burst|collaps|shove|drag|punch|stab|" \
               r"explo|rips?\b|tears?\b|faint|kneel|kick|blood|flames|smash|shatter|seiz|slam|lunge|flings?|spit|" \
               r"gasp|reveal|unveil|chains?|noose|whip|crop\b|shackle|bleed|wound|pours|spills"
ARRIVAL_WORDS = r"burst|enter|arriv|appear|steps? out|doors? (?:fly|swing|crash|open)|walks in|stands? in the doorway|" \
                r"emerges?|unseen|watching|witness|overhear|eyes? widen|freez|stunned|stares?|turns? to see|recogni[sz]e"
SFX_CLIFF = r"cliffhanger|sting|ominous|gasp|cut to black|silence|boom|thud|gong|crash|stab|abrupt|swell|hangs|drone"
CALM_END = r"smiles? warmly|embrace[sd]?|laugh|peace|relief|goodnight|gentle|tender|snuggl|hearth|warmth|content|safe now|sleep"


@dataclass
class Window:
    ep: int
    start: float
    end: float
    first_id: str
    last_id: str
    heur: dict = field(default_factory=dict)   # sub-scores 0-10 and 'total'
    segments: list[tuple[float, float]] = field(default_factory=list)  # for stitched promos (episode-local)

    @property
    def dur(self) -> float:
        return self.end - self.start


def _hits(pattern: str, text: str) -> int:
    return len(re.findall(pattern, text, re.I))


def beat_punch(b: Beat) -> float:
    """0-10 'how scroll-stopping is this single beat' (used for the 3-second hook test)."""
    t = b.text
    s = 0.0
    if b.kind == "dialogue":
        s += min(4.0, 1.3 * _hits(SHOCK_WORDS, t))
        s += min(2.5, 1.0 * _hits(TONE_WORDS, b.tone))
        s += 1.2 if "?" in t else 0
        s += 1.0 if "!" in t else 0
        nw = len(t.split())
        s += 1.0 if nw <= 9 else (0 if nw <= 16 else -1.0)        # short punchy lines stop thumbs; monologues don't
    elif b.kind == "action":
        s += min(5.0, 1.8 * _hits(ACTION_WORDS, t))
        s += min(2.0, 1.0 * _hits(TONE_WORDS, t))
    else:  # sfx alone is not a hook
        s += 1.0 if re.search(SFX_CLIFF, t, re.I) else 0
    return max(0.0, min(10.0, s))


class EpisodeIndex:
    def __init__(self, ep: Episode):
        self.ep = ep
        self.beats = ep.beats
        self.shots = ep.shots
        self.punch = [beat_punch(b) for b in ep.beats]
        self.idx = {b.id: i for i, b in enumerate(ep.beats)}
        self.scene_ends = sorted({round(s[3], 2) for s in ep.scenes})

    # ---- snapping to shot boundaries: natural cut points for an editor -------------------------------------
    def snap_start(self, t: float) -> float:
        best = None
        for sh in self.shots:
            if sh.start <= t + 0.05:
                best = sh
            else:
                break
        if best is not None and 0 <= t - best.start <= 1.0:
            return best.start
        return t

    def snap_end(self, t: float) -> float:
        for sh in self.shots:
            if sh.start < t - 0.05 <= sh.end + 0.05:
                if 0 <= sh.end - t <= 1.5:
                    return sh.end
                break
        return t

    def span(self, first_id: str, last_id: str) -> tuple[float, float]:
        a, b = self.beats[self.idx[first_id]], self.beats[self.idx[last_id]]
        return self.snap_start(a.start), self.snap_end(b.end)

    # ---- scoring ------------------------------------------------------------------------------------------
    def score_window(self, i: int, j: int, start: float, end: float) -> dict:
        ep, B = self.ep, self.beats
        win = B[i:j + 1]
        dur = end - start
        # HOOK: strongest beat starting in the first 3 s (+ small bonus for an immediate first beat)
        first3 = [k for k in range(i, j + 1) if B[k].start < start + 3.0]
        hook = max(self.punch[k] for k in first3) if first3 else 0.0
        if B[i].start - start <= 1.0: hook += 0.5
        # CLIFFHANGER: last ~5 s
        tail = [b for b in win if b.end > end - 5.0]
        tail_txt = " ".join(b.text for b in tail)
        last = win[-1]
        cl = 0.0
        if last.kind == "dialogue":
            if last.text.rstrip().endswith("?"): cl += 3.0
            if last.text.rstrip().endswith(("...", "—", "-")): cl += 2.0
            cl += min(2.5, 1.0 * _hits(SHOCK_WORDS, last.text))
        cl += min(3.0, 1.5 * _hits(ARRIVAL_WORDS, tail_txt))
        cl += min(2.0, 1.0 * sum(1 for b in tail if b.kind == "sfx" and re.search(SFX_CLIFF, b.text, re.I)))
        cl += min(2.0, 1.0 * _hits(TONE_WORDS, " ".join(b.tone + " " + b.text for b in tail)))
        at_ep_end = end >= ep.duration - 1.0
        if at_ep_end: cl += 2.5                                    # episodes are authored to end on a cliffhanger
        elif any(abs(end - se) <= 0.3 for se in self.scene_ends): cl -= 0.5   # ends exactly on a scene close = more 'closed'
        else: cl += 0.8                                            # cut mid-scene = unresolved
        cl -= min(3.0, 1.5 * _hits(CALM_END, tail_txt))
        # STANDALONE proxy: few speakers, talk-heavy, not buried deep in the series
        speakers = {b.speaker for b in win if b.kind == "dialogue"}
        talk = sum(b.end - b.start for b in win if b.kind == "dialogue") / max(dur, 1)
        st = 5.0
        st += 1.5 if 2 <= len(speakers) <= 3 else (0.5 if len(speakers) == 1 else -1.5 if len(speakers) >= 5 else 0)
        st += 1.5 if talk >= 0.35 else -1.0
        st += 1.5 * (1 - (ep.num - 1) / 49)                         # earlier episodes need less backstory
        # INTENSITY: density of strong beats across the window
        inten = min(10.0, 1.4 * sum(self.punch[i:j + 1]) / max(dur / 10, 1))
        # LENGTH preference: 28-52 s is the sweet spot; short clips rarely land a full beat, 60 is the hard cap
        lp = 0.0 if 28 <= dur <= 52 else -1.0
        hook, cl, st, inten = (max(0.0, min(10.0, x)) for x in (hook, cl, st, inten))
        total = 0.34 * hook + 0.34 * cl + 0.14 * st + 0.18 * inten + lp
        return dict(hook=round(hook, 2), cliff=round(cl, 2), standalone=round(st, 2),
                    intensity=round(inten, 2), total=round(total, 3), at_episode_end=bool(at_ep_end))


def enumerate_windows(ep: Episode) -> tuple[EpisodeIndex, list[Window]]:
    ix = EpisodeIndex(ep)
    B = ix.beats
    out: list[Window] = []
    for i, b in enumerate(B):
        if b.kind == "sfx":                      # never open on a sound effect
            continue
        s = ix.snap_start(b.start)
        for j in range(i, len(B)):
            e = ix.snap_end(B[j].end)
            d = e - s
            if d > MAX_LEN:
                break
            if d >= MIN_LEN:
                w = Window(ep.num, s, e, B[i].id, B[j].id)
                w.heur = ix.score_window(i, j, s, e)
                w.segments = [(s, e)]
                out.append(w)
    return ix, out


def pick_nonoverlapping(wins: list[Window], k: int, max_overlap: float = 0.25) -> list[Window]:
    chosen: list[Window] = []
    for w in sorted(wins, key=lambda x: -x.heur["total"]):
        ok = True
        for c in chosen:
            inter = max(0.0, min(w.end, c.end) - max(w.start, c.start))
            if inter / min(w.dur, c.dur) > max_overlap:
                ok = False
                break
        if ok:
            chosen.append(w)
        if len(chosen) >= k:
            break
    return chosen
