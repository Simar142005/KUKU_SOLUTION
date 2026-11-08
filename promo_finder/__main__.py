import argparse, sys, os
from pathlib import Path
from .envfile import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent / ".env")      # before .llm reads GEMINI_MODEL
from .llm import LLM, LLMError, FatalLLMError
from .pipeline import run


def main(argv=None):
    for _s in (sys.stdout, sys.stderr):
        try: _s.reconfigure(encoding="utf-8", errors="replace")      # old Windows consoles can't print every character
        except Exception: pass
    ap = argparse.ArgumentParser(prog="promo_finder", description="Find 20-60 s promo clips in microdrama screenplays.")
    ap.add_argument("pack", help="folder (or unzipped pack) containing the episode .txt screenplays")
    ap.add_argument("-o", "--out", default="output", help="output folder")
    ap.add_argument("--provider", default=os.environ.get("PROMO_PROVIDER", "none"),
                    help="gemini | openai (any OpenAI-compatible URL) | none (rules only) | mock (offline test)")
    ap.add_argument("--model", default=os.environ.get("PROMO_MODEL"))
    ap.add_argument("--base-url", default=os.environ.get("PROMO_BASE_URL"))
    ap.add_argument("--rpm", type=float, default=10, help="max requests/minute (free tiers are ~10)")
    ap.add_argument("--top", type=int, default=10, help="size of the 'post these first' list")
    ap.add_argument("--episodes", help="comma list to run a subset, e.g. 1,2,3")
    a = ap.parse_args(argv)
    out = Path(a.out)
    llm = None
    if a.provider.lower() not in ("none", "heuristic"):
        try:
            llm = LLM(a.provider.lower(), a.model, base_url=a.base_url, rpm=a.rpm, cache_dir=out / "llm_raw")
        except LLMError as e:
            sys.exit(f"ERROR: {e}")
    eps = [int(x) for x in a.episodes.split(",")] if a.episodes else None
    try:
        s = run(a.pack, str(out), llm, top_n=a.top, only_eps=eps)
    except FatalLLMError as e:
        sys.exit(f"\nSTOPPED: {e}")
    print(f"\nDone: {s['promos']} promos from {s['episodes']} episodes ({s['mode']}). See {out}/PROMOS_RANKED.md")


if __name__ == "__main__":
    main()
