"""Synthetic screenplay generator shared by tests (no confidential content)."""
from promo_finder.parse import fmt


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


