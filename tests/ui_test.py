"""Optional browser test (needs: pip install playwright && playwright install chromium). Fake Gemini, no internet.
Run:  python tests/ui_test.py  [path/to/scripts.zip]"""
import io, os, sys, tempfile, threading, zipfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE, ".."))
import fake_gemini
_, fake_url = fake_gemini.start()
os.environ["GEMINI_BASE_URL"] = fake_url; os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
import server, smoke_test_helpers as H
from playwright.sync_api import sync_playwright

fails = 0
def check(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += (not c)

zpath = sys.argv[1] if len(sys.argv) > 1 else os.path.join(tempfile.mkdtemp(), "pack.zip")
if len(sys.argv) <= 1:
    with zipfile.ZipFile(zpath, "w") as z:
        for i in range(1, 4): z.writestr(f"show/episode-00{i}.txt", H.make_episode(i % 2 == 0, 30).replace("Episode 7", f"Episode {i}"))

def serve(deployed):
    server.RUNS = type(server.RUNS)(tempfile.mkdtemp())
    server.DEPLOYED = deployed; server.ALLOW_FOLDER_PATH = not deployed; server.APP_PASSWORD = "pw" if deployed else ""
    server.CLEANUP_HOURS = 6 if deployed else 0
    srv = server.make_server(0); threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"

with sync_playwright() as p:
    b = p.chromium.launch()
    for deployed in (False, True):
        tag = "hosted" if deployed else "local"
        url = serve(deployed)
        ctx = b.new_context(accept_downloads=True, viewport={"width": 1200, "height": 1000},
                            http_credentials={"username": "kuku", "password": "pw"} if deployed else None)
        pg = ctx.new_page(); errs = []
        pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("console", lambda m: m.type == "error" and errs.append(m.text))
        pg.goto(url)
        pg.wait_for_selector("#drop")
        check(pg.is_hidden("#folderWrap") == deployed, f"{tag}: folder option {'hidden' if deployed else 'shown'}")
        pg.set_input_files("#file", zpath)
        pg.wait_for_selector("text=episodes", timeout=15000)
        pg.fill("#key", "good")
        pg.get_by_text("More options").click(); pg.check("#quick"); pg.fill("#rpm", "600")
        pg.click("#runBtn")
        pg.wait_for_selector("#results:not([hidden])", timeout=90000)
        check(pg.locator("#t_best .promo, #t_best .card").count() > 0, f"{tag}: promo cards shown")
        pg.click("button[data-t=dl]")
        pg.wait_for_selector("#t_dl a")
        with pg.expect_download() as d: pg.click("text=Download the rated report")
        path = d.value.path(); html = open(path, encoding="utf-8").read()
        check(d.value.suggested_filename.endswith(".html") and "out of 10" in html, f"{tag}: rated report downloads ({d.value.suggested_filename})")
        with pg.expect_download() as d: pg.click("text=Report + spreadsheet")
        names = sorted(zipfile.ZipFile(d.value.path()).namelist())
        check(names == ["PROMO_REPORT.html", "QUALITY_REPORT.md", "promos.csv"], f"{tag}: zip holds only the 3 useful files")
        pg.screenshot(path=f"/tmp/ui_{tag}_dl.png")
        if deployed:
            check("Delete my data" in pg.inner_text("#foot"), "hosted: delete-my-data link in footer")
            pg.once("dialog", lambda dlg: dlg.accept()); pg.click("#forget"); pg.wait_for_selector("#drop")
            pg.wait_for_timeout(500)
            check(pg.locator("#earlierBox").is_hidden(), "hosted: after delete, nothing remains")
        check(not errs, f"{tag}: no browser errors {errs[:2]}")
        ctx.close()
    b.close()
print("\nALL UI TESTS PASSED" if not fails else f"{fails} FAILED"); sys.exit(1 if fails else 0)
