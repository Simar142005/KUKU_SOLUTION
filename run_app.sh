#!/usr/bin/env bash
# Mac / Linux:  bash run_app.sh      (nothing to install except Python 3.8+)
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then PY=python3; elif command -v python >/dev/null 2>&1; then PY=python; else
  echo "Python was not found. Install Python 3 from https://www.python.org/downloads/ and run this again."; exit 1; fi
"$PY" -c "import sys; sys.exit(0 if sys.version_info>=(3,8) else 1)" || { echo "Your Python is too old. Please install Python 3.8 or newer."; exit 1; }
exec "$PY" server.py
