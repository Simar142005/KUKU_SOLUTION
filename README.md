# Kuku Promo Finder

Reads a microdrama screenplay pack and finds the best **20–60 second promo clips**: episode, start/end timestamps,
the hook, the cliffhanger, why it works — and a ranked "post these first" list.

## Run it (nothing to install except Python)

1. Install **Python 3.8 or newer** from https://www.python.org/downloads/ — on Windows tick **"Add python.exe to PATH"**.
2. Unzip this folder.
3. **Windows:** double-click **`run_app.bat`**   ·   **Mac/Linux:** run `bash run_app.sh`
   Your browser opens the app at **http://localhost:8501** (if it doesn't, type that address yourself).
4. In the page:
   1. **Add your scripts** — drop the .zip (or choose a folder).
   2. **Gemini AI** — paste a free key from https://aistudio.google.com/apikey and press *Check key*
      (or pick *Quick scan* for a no-AI run that needs no key).
   3. **Find promos.**
5. Read the results: **Best promos** · **All promos** · **Episode view** · **Can I trust this?** · **Download**.

Tip: tick *More options → Only the first 3 episodes* for a quick first test.

**Model:** default `gemini-3.5-flash-lite` (cheapest tier, high free limits). *Check key* lists every model your key can use;
if the chosen one isn't available the app switches to the closest Flash-Lite and tells you.

**If something goes wrong:** read the message in the page (they say what to do); the black window shows errors too;
`app_log.txt` next to the app records unexpected ones.

## What you download
The **Download** tab gives you only the useful things:
- **Rated report (.html)** – every promo with its rating out of 10, times, hook, cliffhanger, why it works. Open in any browser or print.
- **Spreadsheet (.csv)** – the same, with the four sub-scores, for Excel / Google Sheets.
- **.zip** – report + spreadsheet + quality notes. (A separate "raw data" link holds Gemini's original answers; only needed to check the work.)

## Where things are saved
On your own computer everything stays in the `runs/` folder (uploaded scripts, results, raw Gemini answers). Delete it to erase.
With Gemini, the script text is sent to Google (free-tier inputs may be used to improve Google products).

## Settings (`.env`)
Copy `.env.example` to `.env` (a starter `.env` is included). Everything is optional; the file is git-ignored so keys never reach GitHub.
`GEMINI_API_KEY` there means you can leave the key box empty in the page. All options are documented inside `.env.example`:
`GEMINI_API_KEY, GEMINI_MODEL, APP_PASSWORD, APP_USER, ALLOW_USER_KEYS, ALLOW_FOLDER_PATH, MAX_UPLOAD_MB, CLEANUP_HOURS,
MAX_CONCURRENT_RUNS, RUNS_DIR, OPEN_BROWSER, PORT, HOST, DEPLOYED`.

## Put it on GitHub, then deploy on Render (free)

### 1. Push the code to GitHub
The scripts are confidential, so **use a Private repository**, and never add the scripts (`.gitignore` already blocks `*.zip`, `scripts/`, `pack/`, `.env`, `runs/`).
```bash
cd kuku_promo
git init
git add .
git status            # check: .env must NOT be listed (only .env.example)
git commit -m "Kuku Promo Finder"
git branch -M main
git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
git push -u origin main
```
(`eval/gold_labels.json` has short plot notes about the show. That is another reason for a private repo; delete the file if the repo must be public.)

### 2. Create the service on Render
**Easiest:** Render dashboard → **New +** → **Blueprint** → connect your GitHub → pick the repo. It reads `render.yaml`; when it asks, enter
`APP_PASSWORD` (choose a strong one) and optionally `GEMINI_API_KEY`. Click **Apply**.

**By hand:** New + → **Web Service** → pick the repo → Runtime **Python 3** · Build Command `pip install -r requirements.txt` ·
Start Command `python server.py` · Instance type **Free** · Advanced → Health Check Path `/healthz` · Environment: add `APP_PASSWORD` (and optionally `GEMINI_API_KEY`).

After the deploy turns green, open the `https://….onrender.com` address. The browser asks for the user name (`kuku` unless you set `APP_USER`) and your `APP_PASSWORD`.

### What to expect on the free plan
- It **falls asleep after ~15 minutes without visits** and takes about a minute to wake. Keep the tab open during a run (the page polling keeps it awake).
- The disk is **wiped on every restart/redeploy**: finished runs vanish, so **download your report** right after a run.
- 512 MB RAM and a small CPU: a full 50-episode AI run still works (it mostly waits for Gemini) but takes a few minutes.
- The site is public: anyone with the link can *reach* the login box, so set a strong `APP_PASSWORD`. With no `APP_PASSWORD`, the server's Gemini key is **never** shown to visitors.
- Hosted-mode safety already built in: every visitor gets a private folder; uploads are checked; typing server folder paths is disabled;
  data is auto-deleted after `CLEANUP_HOURS` (default 6) and visitors have a **Delete my data now** link.

## How it works
1. **Parse (code)** – episodes → beats (dialogue/action/sound with timestamps) and camera shots.
2. **Candidates (code)** – every 20–60 s window that starts on a real beat, cut on camera shots, scored by transparent rules.
3. **Judge (Gemini)** – per episode, the model sees the episode, a short series synopsis and 4 rule-found candidates; it accepts,
   re-cuts or replaces them (0–2 promos), scores hook / cliffhanger / easy-to-follow / intensity, rates spoiler risk,
   and may add a ≤12 s context lead-in (a 2-piece promo).
4. **Verify (code)** – every answer is re-checked (real lines, 20–60 s, order, opens on a real beat, doesn't end calm); over-long
   picks are trimmed; anything invalid falls back to the rules and is logged. Disagreements between Gemini and the rules are flagged.
5. **Rank (Gemini + code)** – one call orders the best across the show; code keeps one per episode in the top list.

## Command line, tests, Colab
```bash
python -m promo_finder PATH/TO/SCRIPTS -o output --provider gemini     # key in env GEMINI_API_KEY ; or --provider none
python eval/evaluate.py output/promos.json eval/gold_labels.json       # compare with 10 hand-labelled episodes
python tests/smoke_test.py && python tests/test_server.py              # offline tests (a fake Gemini is used; no key needed)
python tests/ui_test.py                                                # optional browser test (pip install playwright; playwright install chromium)
```
`kuku_promo_finder.ipynb` runs the same pipeline on Google Colab if you prefer.

## Limits (honest)
- Works from the **script, not the video**: it can't judge acting, music, or whether a visual hook really lands.
- Rule scores are keyword-based and English-only; the Gemini stage reads meaning but only the plumbing was tested offline here.
- No cross-episode stitching (only an in-episode context lead-in).
- Reference labels in `eval/gold_labels.json` were made by an AI from the script text, not by a Kuku editor.
