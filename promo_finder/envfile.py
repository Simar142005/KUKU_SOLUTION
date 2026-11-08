"""Minimal .env loader (no python-dotenv needed). Real environment variables always win over the file."""
from __future__ import annotations
import os
from pathlib import Path


def load_dotenv(path) -> int:
    p = Path(path)
    if not p.is_file():
        return 0
    n = 0
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        else:
            v = v.split(" #", 1)[0].strip()          # inline comment on unquoted values
        if k and v != "" and k not in os.environ:    # blank values are treated as 'not set'
            os.environ[k] = v
            n += 1
    return n
