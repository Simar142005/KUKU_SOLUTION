#!/usr/bin/env python3
"""Kuku Promo Finder - web app. Standard library only: nothing to install.

    python server.py            local use: opens http://localhost:8501 in your browser
    (Render / any host)         reads PORT and the settings in .env / environment variables, see .env.example

Everything stays on the machine running this server, except the script text sent to Gemini when the AI engine is used.
"""
from __future__ import annotations
import argparse, base64, hmac, importlib.util, io, json, os, re, secrets, shutil, sys, threading, time, traceback, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from promo_finder.envfile import load_dotenv                                    # noqa: E402
load_dotenv(ROOT / ".env")                                                      # must run before the settings below are read
from promo_finder.parse import load_pack                                        # noqa: E402
from promo_finder.llm import (LLM, LLMError, FatalLLMError, list_gemini_models, recommend_model,   # noqa: E402
                              DEFAULT_GEMINI_MODEL)
from promo_finder.pipeline import run                                          # noqa: E402
from promo_finder.html_report import build_html                                 # noqa: E402


# ------------------------------------------------------------------------------------------------ settings
def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name, "").strip().lower()
    return default if v == "" else v in ("1", "true", "yes", "on")


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


DEPLOYED = _bool("DEPLOYED", bool(os.environ.get("RENDER")))          # Render sets RENDER=true automatically
HOST = os.environ.get("HOST", "").strip() or ("0.0.0.0" if DEPLOYED else "127.0.0.1")
PORT = int(_num("PORT", 8501))
APP_USER = os.environ.get("APP_USER", "").strip() or "kuku"
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")                     # empty = no login page (fine on your own computer)
ALLOW_USER_KEYS = _bool("ALLOW_USER_KEYS", True)                      # may visitors paste their own Gemini key?
ALLOW_FOLDER_PATH = _bool("ALLOW_FOLDER_PATH", not DEPLOYED)          # may visitors type a folder path on the server?
MAX_UPLOAD = int(_num("MAX_UPLOAD_MB", 50 if DEPLOYED else 300) * 1024 * 1024)
CLEANUP_HOURS = _num("CLEANUP_HOURS", 6 if DEPLOYED else 0)           # delete runs/uploads older than this (0 = never)
MAX_CONCURRENT_RUNS = int(_num("MAX_CONCURRENT_RUNS", 2 if DEPLOYED else 1))
OPEN_BROWSER = _bool("OPEN_BROWSER", not DEPLOYED)
RUNS = Path(os.environ.get("RUNS_DIR", "").strip() or ROOT / "runs")
LOG = ROOT / "app_log.txt"
INDEX = ROOT / "web" / "index.html"

LOCK = threading.Lock()
JOBS: dict[str, dict] = {}
SESSIONS: dict[str, dict] = {}
RUN_ID = r"\d{8}-\d{6}(?:-[0-9a-f]{4})?"
SID = r"[0-9a-f]{32}"
CLEAN_FILES = {"promos.csv": "text/csv; charset=utf-8", "PROMOS_RANKED.md": "text/plain; charset=utf-8",
               "QUALITY_REPORT.md": "text/plain; charset=utf-8", "promos.json": "application/json; charset=utf-8"}


def server_key_usable() -> str:
    """The key from the environment/.env. On a public deployment it is only handed out behind a password,
    otherwise any stranger could spend your Gemini quota."""
    k = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    return k if k and (not DEPLOYED or APP_PASSWORD) else ""


def log_error(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except OSError:
        print(msg, file=sys.stderr)                                    # read-only disk: still visible in Render logs


# ------------------------------------------------------------------------------------------------ sessions
def new_session() -> dict:
    s = {"id": secrets.token_hex(16), "pack": None, "kind": None, "last": time.time()}
    with LOCK:
        SESSIONS[s["id"]] = s
    return s


def owner_dir(sess: dict) -> Path:
    """Where this visitor's uploads and runs live. On a deployment every visitor gets a private folder."""
    return RUNS / sess["id"] if DEPLOYED else RUNS


def owner_key(sess: dict) -> str:
    return sess["id"] if DEPLOYED else "local"


# ------------------------------------------------------------------------------------------------ packs
MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES = 500, 8 * 1024 * 1024, 200 * 1024 * 1024


def safe_extract(data: bytes, dest: Path) -> int:
    n = total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for m in zf.infolist():
            name = m.filename.replace("\\", "/")
            base = name.rsplit("/", 1)[-1]
            if m.is_dir() or "__MACOSX" in name or base.startswith("._") or not base.lower().endswith(".txt"):
                continue
            total += m.file_size
            n += 1
            if m.file_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES or n > MAX_FILES:      # zip-bomb guard
                raise ValueError("That zip is much larger than a screenplay pack should be.")
            (dest / base).write_bytes(zf.read(m))          # flatten + block path traversal
    return n


def scan_pack(path: Path, kind: str | None) -> dict:
    eps = load_pack(str(path))
    return {"folder": path.name if kind == "upload" else str(path),
            "count": len(eps), "minutes": round(sum(e.duration for e in eps) / 60, 1),
            "beats": sum(len(e.beats) for e in eps), "shots": sum(len(e.shots) for e in eps),
            "episodes": [{"num": e.num, "duration": round(e.duration, 1)} for e in eps],
            "warnings": [f"Episode {e.num}: {'; '.join(e.warnings)}" for e in eps if e.warnings]}


def snapshot_pack(src: str, dest: Path) -> str:
    """Copy the .txt scripts into the run's own folder so the Episode view keeps working even after a new upload."""
    s = Path(src)
    for f in sorted(s.rglob("*.txt")):
        t = dest / f.relative_to(s)
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, t)
    return str(dest)


_EP_CACHE: dict = {}


def episodes_of(path: str) -> dict:
    p = Path(path)
    sig = tuple((f.name, f.stat().st_size) for f in sorted(p.rglob("*.txt"))) if p.exists() else ()
    key = (path, sig)
    if key not in _EP_CACHE:
        if len(_EP_CACHE) > 8:
            _EP_CACHE.clear()
        _EP_CACHE[key] = {e.num: e for e in load_pack(path)} if sig else {}
    return _EP_CACHE[key]


# ------------------------------------------------------------------------------------------------ jobs
def running_jobs(owner: str | None = None) -> int:
    return sum(1 for j in JOBS.values() if j["state"] == "running" and (owner is None or j["owner"] == owner))


def start_job(sess: dict, body: dict) -> str:
    pack = sess.get("pack")
    if not pack or not Path(pack).is_dir():
        raise ValueError("Please add your scripts first (step 1).")
    mode = body.get("mode", "gemini")
    typed = (body.get("key") or "").strip() if ALLOW_USER_KEYS else ""
    key = typed or server_key_usable()
    if mode == "gemini" and not key:
        raise ValueError("Please paste your Gemini API key (step 2), or choose the quick scan without AI."
                         if ALLOW_USER_KEYS else "This site has no Gemini key configured. Use the quick scan without AI.")
    owner = owner_key(sess)
    with LOCK:
        if running_jobs(owner):
            raise ValueError("A run is already in progress. Please wait for it to finish.")
        if running_jobs() >= MAX_CONCURRENT_RUNS:
            raise ValueError("The server is busy with other runs right now. Please try again in a few minutes.")
        run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        odir = owner_dir(sess)
        (odir / run_id).mkdir(parents=True, exist_ok=True)
        JOBS[run_id] = {"state": "running", "done": 0, "total": 1, "phase": "Starting…", "log": [], "error": "",
                        "started": time.time(), "owner": owner}
    threading.Thread(target=_worker, args=(run_id, odir, pack, mode, key, body), daemon=True).start()
    return run_id


def _worker(run_id: str, odir: Path, pack: str, mode: str, key: str, body: dict) -> None:
    job = JOBS[run_id]
    rdir = odir / run_id
    out = rdir / "output"
    try:
        out.mkdir(parents=True, exist_ok=True)
        pack = snapshot_pack(pack, rdir / "scripts")
        eps = load_pack(pack)
        nums = [e.num for e in eps]
        only = nums[:3] if body.get("quick") else None
        job["total"] = len(only or nums)
        top_n = max(3, min(30, int(body.get("top_n") or 10)))
        llm = None
        if mode == "gemini":
            llm = LLM("gemini", (body.get("model") or "").strip() or DEFAULT_GEMINI_MODEL, api_key=key,
                      rpm=max(1, min(120, float(body.get("rpm") or 10))), cache_dir=out / "llm_raw")
            job["phase"] = "Checking your Gemini key…"
        else:
            job["phase"] = "Scanning episodes…"

        def cb(msg: str) -> None:
            job["log"].append(msg)
            if re.match(r"ep \d+:", msg):
                job["done"] += 1
                job["phase"] = f"Judging episode {job['done']} of {job['total']}…" if llm else f"Scanning episode {job['done']} of {job['total']}…"
            elif msg.startswith("Checking model"):
                job["phase"] = "Gemini key works. Reading episodes…"
            elif msg.startswith("Ranking"):
                job["phase"] = "Ranking the best promos across the whole show…"

        run(pack, str(out), llm, top_n=top_n, only_eps=only, progress=cb)
        job["phase"] = "Writing the report…"
        (rdir / "meta.json").write_text(json.dumps({
            "pack": pack, "mode": "gemini" if llm else "rules", "model": llm.model if llm else "", "top_n": top_n,
            "quick": bool(body.get("quick")), "created": run_id, "episodes_run": job["total"],
            "seconds": round(time.time() - job["started"], 1)}, ensure_ascii=False), encoding="utf-8")
        job["state"] = "done"
        job["phase"] = "Done"
    except FatalLLMError as e:
        job.update(state="error", error=str(e), kind="config")
    except Exception as e:                                               # never crash the server; explain instead
        log_error(traceback.format_exc())
        job.update(state="error", kind="bug", error=f"Something unexpected went wrong: {e}. Details were saved to the app log.")


def valid_run(sess: dict, rid: str) -> Path:
    if not re.fullmatch(RUN_ID, rid or ""):
        raise ValueError("Unknown run.")
    d = owner_dir(sess) / rid
    if not (d / "output" / "promos.json").exists():
        raise ValueError("That run has no results.")
    return d


def read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def ensure_report(d: Path) -> None:
    """Older runs (made before the report existed) get it generated on demand from promos.json."""
    out = d / "output"
    rows, summ = read_json(out / "promos.json"), read_json(out / "run_summary.json")
    meta = read_json(d / "meta.json") if (d / "meta.json").exists() else {}
    if not (out / "PROMO_REPORT.html").exists():
        (out / "PROMO_REPORT.html").write_text(build_html(rows, summ, meta.get("top_n", 10)), encoding="utf-8")


def clean_zip(d: Path, rid: str) -> bytes:
    """Only what a person wants: the rated report, the spreadsheet, the quality notes. No raw model files."""
    ensure_report(d)
    out = d / "output"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("PROMO_REPORT.html", "promos.csv", "QUALITY_REPORT.md"):
            if (out / name).exists():
                z.write(out / name, name)
    return buf.getvalue()


def audit_zip(d: Path) -> bytes:
    out = d / "output"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(out.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(out).as_posix())
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------ cleanup
def _newest(p: Path) -> float:
    t = p.stat().st_mtime
    for f in p.rglob("*"):
        try:
            t = max(t, f.stat().st_mtime)
        except OSError:
            pass
    return t


def cleanup_once(now: float | None = None) -> int:
    if CLEANUP_HOURS <= 0 or not RUNS.exists():
        return 0
    now = now or time.time()
    limit = CLEANUP_HOURS * 3600
    removed = 0
    busy = {j["owner"] for j in JOBS.values() if j["state"] == "running"}
    for d in list(RUNS.iterdir()):
        if not d.is_dir():
            continue
        if DEPLOYED and re.fullmatch(SID, d.name):
            if d.name in busy or now - SESSIONS.get(d.name, {}).get("last", 0) < limit or now - _newest(d) < limit:
                continue
            shutil.rmtree(d, ignore_errors=True)
            SESSIONS.pop(d.name, None)
            removed += 1
        elif not DEPLOYED and (re.fullmatch(RUN_ID, d.name) or d.name == "_upload"):
            if "local" in busy or now - _newest(d) < limit:
                continue
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    for sid in [k for k, s in SESSIONS.items() if now - s["last"] > limit and k not in busy]:
        SESSIONS.pop(sid, None)
    for rid in [k for k, j in JOBS.items() if j["state"] != "running" and now - j["started"] > limit]:
        JOBS.pop(rid, None)
    return removed


def _janitor() -> None:
    while True:
        time.sleep(600)
        try:
            cleanup_once()
        except Exception:
            log_error(traceback.format_exc())


# ------------------------------------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "KukuPromo/1.1"
    _cookie = None
    sess: dict = None

    def log_message(self, *a):                                           # quiet console
        pass

    def end_headers(self):                                               # one place for cookie + security headers
        if self._cookie:
            secure = "; Secure" if (self.headers.get("X-Forwarded-Proto", "") == "https") else ""
            self.send_header("Set-Cookie", f"kuku_sid={self._cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800{secure}")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    # ---- helpers
    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_bytes(self, data: bytes, ctype: str, filename: str | None = None, extra: dict | None = None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_UPLOAD:
            raise ValueError(f"That file is too large (limit {MAX_UPLOAD // (1024 * 1024)} MB).")
        return self.rfile.read(n) if n else b""

    def json_body(self) -> dict:
        raw = self.body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def authorised(self) -> bool:
        if not APP_PASSWORD:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(h[6:]).decode("utf-8").partition(":")
            except Exception:
                return False
            return hmac.compare_digest(user.encode(), APP_USER.encode()) & hmac.compare_digest(pw.encode(), APP_PASSWORD.encode())
        return False

    def attach_session(self):
        sid = ""
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "kuku_sid":
                sid = v
        s = SESSIONS.get(sid) if re.fullmatch(SID, sid) else None
        if s is None:
            s = new_session()
            self._cookie = s["id"]
        s["last"] = time.time()
        self.sess = s

    def handle_any(self, method: str):
        try:
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/healthz":                                     # Render's health check: no login, no session
                return self.send_json({"ok": True})
            if not self.authorised():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Kuku Promo Finder", charset="UTF-8"')
                self.send_header("Content-Length", "0")
                return self.end_headers()
            self.attach_session()
            if method in ("GET", "HEAD") and u.path in ("/", "/index.html"):
                return self.send_bytes(INDEX.read_bytes(), "text/html; charset=utf-8")
            if not u.path.startswith("/api/"):
                return self.send_json({"error": "Not found"}, 404)
            fn = getattr(self, "api_" + u.path[5:].replace("/", "_"), None)
            if fn is None:
                return self.send_json({"error": "Not found"}, 404)
            return fn(q)
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        except FatalLLMError as e:
            return self.send_json({"error": str(e)}, 400)
        except LLMError as e:
            return self.send_json({"error": f"Could not reach Gemini: {e}"}, 502)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            log_error(traceback.format_exc())
            return self.send_json({"error": f"Something unexpected went wrong: {e}. Details were saved to the app log."}, 500)

    def do_GET(self):
        self.handle_any("GET")

    def do_HEAD(self):
        self.handle_any("HEAD")

    def do_POST(self):
        self.handle_any("POST")

    # ---- API
    def api_info(self, q):
        runs = []
        odir = owner_dir(self.sess)
        if odir.exists():
            for d in sorted(odir.glob("*"), reverse=True):
                if re.fullmatch(RUN_ID, d.name) and (d / "output" / "promos.json").exists():
                    meta = read_json(d / "meta.json") if (d / "meta.json").exists() else {}
                    runs.append({"id": d.name, "mode": meta.get("mode", ""), "model": meta.get("model", ""),
                                 "quick": meta.get("quick", False)})
        s = self.sess
        pack = scan_pack(Path(s["pack"]), s["kind"]) if s.get("pack") and Path(s["pack"]).is_dir() else None
        return self.send_json({"python": sys.version.split()[0], "has_env_key": bool(server_key_usable()),
                               "default_model": DEFAULT_GEMINI_MODEL, "runs": runs[:15], "pack": pack,
                               "deployed": DEPLOYED, "allow_folder": ALLOW_FOLDER_PATH, "allow_user_keys": ALLOW_USER_KEYS,
                               "max_upload_mb": MAX_UPLOAD // (1024 * 1024), "cleanup_hours": CLEANUP_HOURS})

    def api_upload(self, q):
        s = self.sess
        name = os.path.basename((q.get("name") or "file").replace("\\", "/"))
        data = self.body()
        dest = owner_dir(s) / "_upload"
        if q.get("reset") == "1" or s.get("kind") != "upload":
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        if name.lower().endswith(".zip"):
            try:
                safe_extract(data, dest)
            except zipfile.BadZipFile:
                raise ValueError("That file doesn't look like a valid .zip.")
        elif name.lower().endswith(".txt"):
            if len(data) > MAX_FILE_BYTES:
                raise ValueError("That text file is much larger than a screenplay should be.")
            (dest / name).write_bytes(data)
        else:
            raise ValueError("Please upload a .zip or .txt file.")
        s.update(pack=str(dest), kind="upload")
        info = scan_pack(dest, "upload")
        if info["count"] == 0:
            raise ValueError("No readable screenplay (.txt) files were found in what you uploaded.")
        return self.send_json(info)

    def api_pack(self, q):
        if not ALLOW_FOLDER_PATH:
            raise ValueError("Typing a folder path is turned off on this site. Please upload your scripts as a .zip instead.")
        body = self.json_body()
        p = Path(str(body.get("path", "")).strip().strip('"').strip("'")).expanduser()
        if not p.is_dir():
            raise ValueError("That folder doesn't exist on this computer. Check the path.")
        info = scan_pack(p, "folder")
        if info["count"] == 0:
            raise ValueError("No screenplay .txt files were found in that folder.")
        self.sess.update(pack=str(p), kind="folder")
        return self.send_json(info)

    def api_models(self, q):
        typed = (self.json_body().get("key") or "").strip() if ALLOW_USER_KEYS else ""
        key = typed or server_key_usable()
        if not key:
            raise ValueError("Paste your Gemini API key first.")
        models = list_gemini_models(key)
        if not models:
            raise ValueError("The key works but no Gemini models are available to it.")
        ids = [m["id"] for m in models]
        return self.send_json({"models": models, "recommended": recommend_model(ids, DEFAULT_GEMINI_MODEL)})

    def api_run(self, q):
        return self.send_json({"run": start_job(self.sess, self.json_body())})

    def _job(self, rid):
        job = JOBS.get(rid or "")
        if not job or job["owner"] != owner_key(self.sess):
            raise ValueError("Unknown run.")
        return job

    def api_status(self, q):
        job = self._job(q.get("run", ""))
        return self.send_json({**{k: job[k] for k in ("state", "done", "total", "phase", "error")}, "kind": job.get("kind", ""),
                               "log": job["log"][-8:], "elapsed": round(time.time() - job["started"])})

    def api_results(self, q):
        d = valid_run(self.sess, q.get("run", ""))
        out = d / "output"
        meta = read_json(d / "meta.json") if (d / "meta.json").exists() else {}
        summary = read_json(out / "run_summary.json")
        rows = read_json(out / "promos.json")
        eps = episodes_of(meta["pack"]) if meta.get("pack") else {}
        durations = {n: round(e.duration, 1) for n, e in eps.items()}
        return self.send_json({"run": d.name, "meta": meta, "summary": summary, "promos": rows, "durations": durations,
                               "script_available": bool(eps),
                               "quality_md": (out / "QUALITY_REPORT.md").read_text(encoding="utf-8")})

    def api_episode(self, q):
        d = valid_run(self.sess, q.get("run", ""))
        meta = read_json(d / "meta.json") if (d / "meta.json").exists() else {}
        eps = episodes_of(meta.get("pack", "")) if meta.get("pack") else {}
        try:
            ep = eps.get(int(q.get("ep", 0)))
        except ValueError:
            ep = None
        if not ep:
            raise ValueError("The script files for this run are no longer available.")
        return self.send_json({"num": ep.num, "duration": ep.duration, "logline": ep.logline,
                               "beats": [{"kind": b.kind, "start": b.start, "end": b.end, "speaker": b.speaker.upper(),
                                          "tone": b.tone, "text": b.text} for b in ep.beats]})

    def api_eval(self, q):
        d = valid_run(self.sess, q.get("run", ""))
        spec = importlib.util.spec_from_file_location("evaluate", ROOT / "eval" / "evaluate.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        gold = read_json(ROOT / "eval" / "gold_labels.json")
        rows = read_json(d / "output" / "promos.json")
        need = {int(k) for k in gold["episodes"]}
        if not need <= {r["episode"] for r in rows}:
            raise ValueError("This run doesn't cover all 10 reference episodes (5, 9, 14, 17, 21, 24, 28, 31, 34, 36). Run all episodes first.")
        return self.send_json(mod.evaluate(rows, gold))

    def api_download(self, q):
        """file=report (rated HTML, default view) | csv | zip (clean bundle, default) | audit (everything, for checking) | old names"""
        d = valid_run(self.sess, q.get("run", ""))
        out = d / "output"
        f = q.get("file", "zip")
        if f == "report":
            ensure_report(d)
            html_bytes = (out / "PROMO_REPORT.html").read_bytes()
            csp = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"}
            if q.get("inline") == "1":                                   # open in a new tab to read on screen
                return self.send_bytes(html_bytes, "text/html; charset=utf-8", None, csp)
            return self.send_bytes(html_bytes, "text/html; charset=utf-8", f"promo_report_{d.name}.html", csp)
        if f == "csv":
            f = "promos.csv"
        if f in CLEAN_FILES:
            return self.send_bytes((out / f).read_bytes(), CLEAN_FILES[f], f)
        if f == "audit":
            return self.send_bytes(audit_zip(d), "application/zip", f"promo_audit_files_{d.name}.zip")
        return self.send_bytes(clean_zip(d, d.name), "application/zip", f"promo_results_{d.name}.zip")

    def api_forget(self, q):
        """'Delete my data': remove this visitor's uploads, scripts snapshots and results from the server."""
        s = self.sess
        if running_jobs(owner_key(s)):
            raise ValueError("A run is still in progress. Wait for it to finish, then delete.")
        odir = owner_dir(s)
        if DEPLOYED:
            shutil.rmtree(odir, ignore_errors=True)
        else:
            for d in list(odir.glob("*")) if odir.exists() else []:
                if re.fullmatch(RUN_ID, d.name) or d.name == "_upload":
                    shutil.rmtree(d, ignore_errors=True)
        for rid in [k for k, j in JOBS.items() if j["owner"] == owner_key(s)]:
            JOBS.pop(rid, None)
        s.update(pack=None, kind=None)
        return self.send_json({"ok": True})


def make_server(port: int = 8501, host: str = "127.0.0.1", scan: bool = True):
    """Local use: if the port is taken, try the next ones. Hosted: the platform gives ONE port, so use exactly that."""
    last = None
    for p in ([port] if (port == 0 or not scan) else range(port, port + 30)):
        try:
            return ThreadingHTTPServer((host, p), Handler)
        except OSError as e:
            last = e
    raise SystemExit(f"Could not open port {port} ({last}). Close other programs using ports {port}-{port + 29} and try again.")


def main():
    for _s in (sys.stdout, sys.stderr):
        try: _s.reconfigure(encoding="utf-8", errors="replace")      # old Windows consoles can't print every character
        except Exception: pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    if sys.version_info < (3, 8):
        raise SystemExit("Python 3.8 or newer is needed. Download it from https://www.python.org/downloads/")
    RUNS.mkdir(parents=True, exist_ok=True)
    srv = make_server(a.port, HOST, scan=not DEPLOYED)
    port = srv.server_address[1]
    if CLEANUP_HOURS > 0:
        threading.Thread(target=_janitor, daemon=True).start()
    if DEPLOYED:
        print(f"Kuku Promo Finder listening on {HOST}:{port} (hosted mode)", flush=True)
        print(f"  password: {'ON' if APP_PASSWORD else 'OFF'} | visitors may paste their own key: {ALLOW_USER_KEYS} | "
              f"server Gemini key offered to visitors: {bool(server_key_usable())} | auto-delete after {CLEANUP_HOURS:g} h", flush=True)
        if os.environ.get("GEMINI_API_KEY") and not APP_PASSWORD:
            print("  NOTE: GEMINI_API_KEY is set but APP_PASSWORD is not, so the server key is NOT shared with visitors.", flush=True)
    else:
        url = f"http://localhost:{port}"
        print("=" * 62)
        print("  Kuku Promo Finder is running.")
        print(f"  Open this address in your browser:  {url}")
        print("  (It opens automatically. Press Ctrl+C or close this window to stop.)")
        print("=" * 62)
        if OPEN_BROWSER and not a.no_browser:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
