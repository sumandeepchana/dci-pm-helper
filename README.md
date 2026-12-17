# DCI PM Helper

One web page with DCI helpers. Right now: **Markup Check** - drop in a Bluebeam markup set
and the new Revit PDF, get a back-check PDF and an Excel report.
*Ask the Library* and *RFI Reply* show as "Coming soon" (they stay off online, because
company RFIs stay on DCI machines).

Internal DCI beta. Files are deleted after download (or 30 minutes after the check finishes).

---

## Run it on your laptop

You need the `.venv` folder set up once (see "First-time setup" below).

```powershell
cd C:\Users\ssingh\Projects\DCI-PM-Helper
$env:APP_PASSWORD = "pick-any-password"
$env:SESSION_SECRET = "any-long-random-text-at-least-16-characters"
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000 and sign in with the password you picked. Press **Ctrl+C** in the
terminal to stop it.

The app **refuses to start** if `APP_PASSWORD` or `SESSION_SECRET` is missing. That's on purpose.

### First-time setup

```powershell
cd C:\Users\ssingh\Projects\DCI-PM-Helper
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

### Run the tests

The tests need the two 5R sample PDFs in `fixtures\markupcheck\` (`5R_markups.pdf`,
`5R_final.pdf`). They are **not** on GitHub (they're real DCI drawings), so keep your own copies.

```powershell
.venv\Scripts\python -m pytest -q
```

---

## Put it online (Render)

Render runs it as a normal Python app (no Docker). Everything Render needs is in
`render.yaml`: Python 3.12, the 2 GB "Standard" plan, `HELPERS=markupcheck`, and the health check.

1. **Make a PRIVATE GitHub repo.** On github.com: **+** (top right) > **New repository**.
   Name it `dci-pm-helper`, choose **Private**, and leave "Add a README" unticked. Click
   **Create repository**.
2. **Push the code.** GitHub shows a URL like `https://github.com/YOUR-NAME/dci-pm-helper.git`.
   In PowerShell:
   ```powershell
   cd C:\Users\ssingh\Projects\DCI-PM-Helper
   git remote add origin https://github.com/YOUR-NAME/dci-pm-helper.git
   git push -u origin main
   ```
   A browser window may ask you to sign in to GitHub the first time.
3. **Connect it on Render.** On render.com, sign in, then **New +** > **Blueprint**. Connect
   your GitHub account, give Render access to **only** the `dci-pm-helper` repo, and pick it.
4. **Check the plan.** Render reads `render.yaml` and shows one web service, `dci-pm-helper`, on
   the **Standard** plan (2 GB RAM). Keep at least 2 GB: each check uses about 0.35 GB, and up
   to 3 run at once.
5. **Set the password.** Render asks for `APP_PASSWORD`. Type a long password (at least 12
   characters, not used anywhere else). This is the one password the team signs in with.
   `SESSION_SECRET` is made up by Render automatically, so you don't need to type anything.
6. **Deploy.** Click **Apply**. The first build takes about 3-5 minutes. Wait until the
   service shows **Live**.
7. **Open the link** at the top of the service page (like `https://dci-pm-helper.onrender.com`),
   sign in, and run the 5R files once to check it.

**Updating later:** after a change, run `git add -A`, `git commit -m "what changed"`, then
`git push`. Render rebuilds by itself.

**Changing the password:** Render > your service > **Environment** > edit `APP_PASSWORD` >
**Save**. The service restarts, and everyone has to sign in again with the new password.

---

## How it keeps files safe

- One shared password (`APP_PASSWORD`). Sign-ins last 8 hours, in a signed cookie
  (`SESSION_SECRET`). After 10 wrong tries from one address, it locks for 15 minutes.
- Each check gets its own temp folder. It's deleted right after both files are downloaded,
  or 30 minutes after the check finished. Restarting the app clears everything.
- Logs show job numbers, sizes and timings only: never file names or contents.
- At most 3 checks run at once. Others wait in line ("You're #1 in line").
- PDFs only, 150 MB max each.

All these limits are in `config.json` (section `"web"`), each with a note.

---

## Files

| File | What it is |
|---|---|
| `app/main.py` | The web app: sign-in, upload checks, job line, downloads |
| `app/static/` | The web page and the sign-in page |
| `helpers/markupcheck/` | Markup Check itself (no AI, no internet) |
| `shared/` | Settings, DCI branding, the PDF/Excel writers, the bundled Montserrat font (free, SIL Open Font License) |
| `config.json` | Every setting and threshold, each with a note |
| `render.yaml` | How Render builds and runs the app |
| `requirements.txt` | Packages for the server (pinned versions) |
| `requirements-dev.txt` | Extra packages for your laptop (tests, library helpers) |
| `Dockerfile`, `.dockerignore` | **UNTESTED.** Kept for a possible move to Azure later. Render doesn't use them. |
