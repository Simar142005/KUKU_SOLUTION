"""End-to-end tests of the web app's server + Gemini client against a FAKE Gemini. No internet or key needed.
Run:  python tests/test_server.py"""
import io, json, os, sys, tempfile, threading, time, urllib.request, urllib.error, zipfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import fake_gemini
fake_srv, fake_url = fake_gemini.start()
os.environ["GEMINI_BASE_URL"] = fake_url
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
import server, smoke_test_helpers as H                          # noqa: E402

fails = 0
def check(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails += 1

server.RUNS = type(server.RUNS)(tempfile.mkdtemp())             # isolated runs folder
srv = server.make_server(0)
base = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()

JAR = {}                                                         # default browser (cookie jar)
def call(path, data=None, method=None, raw=None, jar=None, headers=None, text=False):
    jar = JAR if jar is None else jar
    body = raw if raw is not None else (json.dumps(data).encode("utf-8") if data is not None else (b"" if method == "POST" else None))
    h = {"Content-Type": "application/json"}
    if jar.get("sid"): h["Cookie"] = "kuku_sid=" + jar["sid"]
    h.update(headers or {})
    req = urllib.request.Request(base + path, data=body, method=method or ("POST" if body is not None else "GET"), headers=h)
    def parse(resp):
        for c in resp.headers.get_all("Set-Cookie") or []:
            if c.startswith("kuku_sid="): jar["sid"] = c.split("=", 1)[1].split(";", 1)[0]; jar["cookie_hdr"] = c
        raw_out = resp.read(); ct = resp.headers.get("Content-Type", "")
        if "json" in ct and not text: return json.loads(raw_out.decode("utf-8"))
        return raw_out
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, parse(r)
    except urllib.error.HTTPError as e:
        return e.code, parse(e)

def wait(run, t=60):
    for _ in range(t * 5):
        s = call("/api/status?run=" + run)[1]
        if s["state"] != "running": return s
        time.sleep(0.2)
    raise SystemExit("job timed out")

# ---- pages & basic API
st, html = call("/"); check(st == 200 and b"Kuku Promo Finder" in html, "serves the web page")
st, info = call("/api/info"); check(st == 200 and info["default_model"] == "gemini-3.5-flash-lite", "info + default model")
check(call("/api/nope")[0] == 404, "unknown API path -> 404")
check(call("/api/run", {"mode": "rules"})[0] == 400, "run without scripts -> friendly 400")

# ---- upload a zip with Windows-style paths, macOS junk and a non-txt file
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("My Show\\episode-001-a.txt", H.make_episode(False, 30).replace("Episode 7", "Episode 1"))
    z.writestr("My Show/episode-002-b.txt", H.make_episode(True, 30).replace("Episode 7", "Episode 2"))
    z.writestr("__MACOSX/My Show/._episode-001-a.txt", b"\x00\x05junk")
    z.writestr("My Show/readme.pdf", b"%PDF")
st, pack = call("/api/upload?name=pack.zip&reset=1", raw=buf.getvalue(), method="POST")
check(st == 200 and pack["count"] == 2, f"zip upload -> 2 episodes (got {pack.get('count')})")
check(call("/api/upload?name=x.exe&reset=1", raw=b"abc", method="POST")[0] == 400, "wrong file type rejected")
check(call("/api/upload?name=x.zip&reset=1", raw=b"not a zip", method="POST")[0] == 400, "corrupt zip rejected")
st, pack = call("/api/upload?name=pack.zip&reset=1", raw=buf.getvalue(), method="POST")   # re-select a good pack
check(call("/api/pack", {"path": "/definitely/not/here"})[0] == 400, "bad folder path -> friendly error")

# ---- rules run
st, r = call("/api/run", {"mode": "rules", "top_n": 3}); run1 = r["run"]
s = wait(run1); check(s["state"] == "done", "rules run finishes")
st, res = call("/api/results?run=" + run1)
check(st == 200 and len(res["promos"]) > 0 and res["meta"]["mode"] == "rules", "results returned")
check(all(20 <= p["duration_s"] <= 60 for p in res["promos"]), "all promos 20-60 s")
st, ep = call(f"/api/episode?run={run1}&ep=1"); check(st == 200 and len(ep["beats"]) > 10, "episode transcript endpoint")
st, z = call(f"/api/download?run={run1}")
names = sorted(zipfile.ZipFile(io.BytesIO(z)).namelist()) if st == 200 else []
check(names == ["PROMO_REPORT.html", "QUALITY_REPORT.md", "promos.csv"], f"download zip holds only the 3 useful files (got {names})")
st, rep = call(f"/api/download?run={run1}&file=report"); check(st == 200 and b"out of 10" in rep and b"<script" not in rep, "rated HTML report downloads, has ratings, no scripts")
with urllib.request.urlopen(urllib.request.Request(base + f"/api/download?run={run1}&file=report&inline=1", headers={"Cookie": "kuku_sid=" + JAR["sid"]})) as r_:
    check(r_.status == 200 and r_.headers.get("Content-Disposition") is None and "default-src 'none'" in r_.headers.get("Content-Security-Policy", ""), "report opens inline in a tab, locked down by CSP")
with urllib.request.urlopen(urllib.request.Request(base + f"/api/download?run={run1}&file=report", headers={"Cookie": "kuku_sid=" + JAR["sid"]})) as r_:
    check("attachment" in r_.headers.get("Content-Disposition", ""), "report downloads as a file")
st, au = call(f"/api/download?run={run1}&file=audit"); check(st == 200 and "promos.json" in zipfile.ZipFile(io.BytesIO(au)).namelist(), "audit zip keeps everything for checking")
st, c = call(f"/api/download?run={run1}&file=promos.csv"); check(st == 200 and c.startswith(b"\xef\xbb\xbf"), "csv has UTF-8 BOM for Excel")
check(call("/api/results?run=../../etc")[0] == 400, "path traversal blocked")
st, z2 = call("/api/download?run=" + run1 + "&file=../server.py")
check(st == 200 and sorted(zipfile.ZipFile(io.BytesIO(z2)).namelist()) == ["PROMO_REPORT.html", "QUALITY_REPORT.md", "promos.csv"], "download whitelist (odd names just give the clean zip)")
check(call("/api/status?run=nope")[0] == 400 and call("/healthz")[0] == 200, "health check answers")

# ---- Gemini flows against the fake
st, m = call("/api/models", {"key": "good"})
check(st == 200 and m["recommended"] == "gemini-3.1-flash-lite" and "text-embedding-004" not in [x["id"] for x in m["models"]],
      f"key check lists usable models, recommends newest Flash-Lite ({m.get('recommended')})")
st, m = call("/api/models", {"key": "bad"}); check(st == 400 and "key" in m["error"].lower(), "bad key -> clear message")
st, m = call("/api/models", {"key": ""}); check(st == 400, "empty key -> message")

st, r = call("/api/run", {"mode": "gemini", "key": "good", "model": "gemini-3.5-flash-lite", "rpm": 600, "top_n": 3})
s = wait(r["run"]); check(s["state"] == "done", f"Gemini run finishes (state={s['state']} {s.get('error')})")
st, res = call("/api/results?run=" + r["run"])
check(res["meta"]["model"] == "gemini-3.1-flash-lite" and "not available" in res["summary"]["model_note"], "missing model auto-switched, user told")
check(all(p["source"] == "llm" for p in res["promos"]) and fake_gemini.SEEN["calls"] > 0, "promos came through the Gemini client")
body = fake_gemini.SEEN["last_body"]; check("temperature" not in json.dumps(body), "no deprecated sampling params sent to Gemini")

st, r = call("/api/run", {"mode": "gemini", "key": "bad", "rpm": 600}); s = wait(r["run"])
check(s["state"] == "error" and "key" in s["error"].lower(), "bad key during run -> stops with clear message")
st, r = call("/api/run", {"mode": "gemini", "key": "daily", "rpm": 600}); s = wait(r["run"])
check(s["state"] == "error" and "quota" in s["error"].lower(), "daily quota -> stops with clear message")
st, r = call("/api/run", {"mode": "gemini", "key": "rate", "model": "gemini-3.1-flash-lite", "rpm": 600}); s = wait(r["run"], 90)
check(s["state"] == "done", f"429 rate limit is retried then succeeds (state={s['state']})")
check(call("/api/run", {"mode": "gemini", "key": ""})[0] == 400 or os.environ.get("GEMINI_API_KEY"), "AI mode without key -> friendly 400")

# ---- earlier runs list
st, info = call("/api/info"); check(len(info["runs"]) >= 2, "earlier runs are listed")

# =================================================================================== hosted mode (Render)
server.DEPLOYED = True; server.ALLOW_FOLDER_PATH = False; server.CLEANUP_HOURS = 6; server.APP_PASSWORD = "s3cret"; server.APP_USER = "kuku"
import base64
AUTH = {"Authorization": "Basic " + base64.b64encode(b"kuku:s3cret").decode()}
A, B = {}, {}                                                    # two different visitors
check(call("/healthz", jar={})[0] == 200, "hosted: /healthz works without login")
check(call("/", jar={})[0] == 401, "hosted: page needs the password")
check(call("/api/info", jar={}, headers={"Authorization": "Basic " + base64.b64encode(b"kuku:wrong").decode()})[0] == 401, "hosted: wrong password rejected")
st, info = call("/api/info", jar=A, headers=AUTH)
check(st == 200 and info["deployed"] and not info["allow_folder"] and info["runs"] == [], "hosted: info flags + clean slate")
check("HttpOnly" in A["cookie_hdr"] and "SameSite=Lax" in A["cookie_hdr"], "hosted: session cookie is HttpOnly")
check(call("/api/pack", {"path": "/etc"}, jar=A, headers=AUTH)[0] == 400, "hosted: server folder paths are refused")
st, p = call("/api/upload?name=pack.zip&reset=1", raw=buf.getvalue(), method="POST", jar=A, headers=AUTH)
check(st == 200 and p["count"] == 2, "hosted: visitor A uploads scripts")
st, r = call("/api/run", {"mode": "rules", "top_n": 3}, jar=A, headers=AUTH); ridA = r["run"]
for _ in range(100):
    if call("/api/status?run=" + ridA, jar=A, headers=AUTH)[1]["state"] != "running": break
    time.sleep(0.2)
check(call("/api/results?run=" + ridA, jar=A, headers=AUTH)[0] == 200, "hosted: visitor A gets own results")
check(call("/api/info", jar=B, headers=AUTH)[1]["runs"] == [] and call("/api/info", jar=B, headers=AUTH)[1]["pack"] is None, "hosted: visitor B sees nothing of A")
check(call("/api/results?run=" + ridA, jar=B, headers=AUTH)[0] == 400, "hosted: B cannot read A's results")
check(call("/api/status?run=" + ridA, jar=B, headers=AUTH)[0] == 400, "hosted: B cannot read A's job status")
check(call("/api/download?run=" + ridA, jar=B, headers=AUTH)[0] == 400, "hosted: B cannot download A's files")
check(call("/api/run", {"mode": "rules"}, jar=B, headers=AUTH)[0] == 400, "hosted: B has no scripts of their own to run")
os.environ.pop("GEMINI_API_KEY", None); os.environ["GEMINI_API_KEY"] = "good"
server.APP_PASSWORD = ""                                          # key must NOT be shared if no password
check(server.server_key_usable() == "", "hosted: server key is never shared without a password")
server.APP_PASSWORD = "s3cret"
check(server.server_key_usable() == "good", "hosted: server key is shared once a password is set")
server.ALLOW_USER_KEYS = False
st, r = call("/api/run", {"mode": "gemini", "key": "bad", "rpm": 600, "quick": True}, jar=A, headers=AUTH)
for _ in range(150):
    s = call("/api/status?run=" + r["run"], jar=A, headers=AUTH)[1]
    if s["state"] != "running": break
    time.sleep(0.2)
check(s["state"] == "done", "hosted: typed keys are ignored when ALLOW_USER_KEYS is off (server key used)")
server.ALLOW_USER_KEYS = True; os.environ.pop("GEMINI_API_KEY", None)
# cleanup + forget
d = server.RUNS / A["sid"]; check(d.is_dir(), "hosted: each visitor gets a private folder")
check(server.cleanup_once() == 0 and d.is_dir(), "cleanup keeps fresh data")
check(server.cleanup_once(time.time() + 7 * 3600) >= 1 and not d.exists(), "cleanup deletes data older than CLEANUP_HOURS")
st, _ = call("/api/info", jar=B, headers=AUTH)
call("/api/upload?name=pack.zip&reset=1", raw=buf.getvalue(), method="POST", jar=B, headers=AUTH)
check(call("/api/forget", method="POST", jar=B, headers=AUTH)[0] == 200 and not (server.RUNS / B["sid"]).exists(), "hosted: 'delete my data' wipes the visitor's folder")
check(call("/api/info", jar=B, headers=AUTH)[1]["pack"] is None, "hosted: ... and forgets the selected scripts")
server.MAX_UPLOAD = 1024
check(call("/api/upload?name=a.txt", raw=b"y" * 5000, method="POST", jar=B, headers=AUTH)[0] == 400, "hosted: oversize upload refused")
print("\n" + ("ALL SERVER TESTS PASSED" if not fails else f"{fails} FAILED")); sys.exit(1 if fails else 0)
