"""
DCI PM Helper - the web app (FastAPI).

What it does:
    - asks for the shared password first (one password for everyone, from APP_PASSWORD)
    - serves the one web page (app/static/index.html)
    - tells the page which helpers are switched on (HELPERS environment variable)
    - Markup Check: takes the two PDFs, checks them in the background (up to 3 at a time,
      the rest wait in line), reports progress, and hands back the Back-check PDF and Excel report

Files: every job gets its own temp folder. It's deleted after both downloads, or 30 minutes
after the job finished (config.json "web"), whichever comes first. Nothing is kept on disk.
Logs never contain file names or file contents.

Settings that come from the environment (never put these in code or in a file):
    APP_PASSWORD     the shared password            (required - the app won't start without it)
    SESSION_SECRET   a long random string that signs the sign-in cookie   (required)
    HELPERS          helpers to switch on, e.g. "markupcheck"   (default: config.json "helpers")

How to run it on your laptop (from the project folder):
    $env:APP_PASSWORD = "pick-a-password"
    $env:SESSION_SECRET = "any-long-random-text-at-least-16-characters"
    .venv\\Scripts\\python -m uvicorn app.main:app --port 8000
Then open http://localhost:8000
"""

import hashlib
import hmac
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pymupdf
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.middleware.sessions import SessionMiddleware

from helpers.markupcheck.pages import pair_sheets, sheet_numbers
from helpers.markupcheck.run import run_job
from shared.outputs import found_line, summarize
from shared.settings import load_config

CONFIG = load_config()
WEB = CONFIG["web"]
MAX_BYTES = WEB["max_upload_mb"] * 1024 * 1024
JOB_TTL_SECONDS = WEB["job_ttl_minutes"] * 60
SESSION_SECONDS = WEB["session_hours"] * 3600
MAX_PARALLEL = WEB["max_parallel_jobs"]
JOBS_FOLDER = Path(tempfile.gettempdir()) / "dci-pm-helper-jobs"   # every job's temp folder lives here
STATIC = Path(__file__).parent / "static"

log = logging.getLogger("dci")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------------------------------------------------------------------
# Password and cookie secret: refuse to start without them
# ---------------------------------------------------------------------------

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
if not APP_PASSWORD:
    raise RuntimeError("APP_PASSWORD is not set. The app won't start without a password. "
                       "Set the APP_PASSWORD environment variable and start it again.")
if len(SESSION_SECRET) < 16:
    raise RuntimeError("SESSION_SECRET is missing or shorter than 16 characters. "
                       "Set it to a long random string and start it again.")
# A fingerprint of the password goes into each sign-in cookie, so changing APP_PASSWORD
# signs everyone out. (Only a hash, never the password itself.)
PASSWORD_FINGERPRINT = hashlib.sha256(("dci-pm-helper:" + APP_PASSWORD).encode()).hexdigest()[:16]
ON_RENDER = bool(os.environ.get("RENDER"))      # Render sets RENDER=true; there the site is https only

# Every helper the app knows about. "ready" = built and usable.
HELPER_INFO = {
    "markupcheck": {"name": "Markup Check", "ready": True,
                    "blurb": "Check a Bluebeam markup set against the new Revit PDF."},
    "ask_library": {"name": "Ask the Library", "ready": False,
                    "blurb": "Ask a question and get an answer from past DCI work."},
    "rfi_reply":   {"name": "RFI Reply", "ready": False,
                    "blurb": "Draft a reply to a new RFI, with similar past RFIs."},
}

jobs = {}                          # job id -> job details (in memory only)
jobs_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Start-up and the clean-up timer
# ---------------------------------------------------------------------------

def cleanup_loop():
    """Every minute: delete finished jobs older than the time limit."""
    while True:
        time.sleep(60)
        now = time.time()
        with jobs_lock:
            old = [jid for jid, j in jobs.items()
                   if (j["finished"] and now - j["finished"] > JOB_TTL_SECONDS)
                   or now - j["created"] > 6 * 3600]          # safety net: nothing lives past 6 hours
        for jid in old:
            delete_job(jid)
            log.info("job %s expired and was deleted", jid[:8])


@asynccontextmanager
async def lifespan(app):
    # Leftovers from a crash or restart: nothing should be kept, so clear them out
    shutil.rmtree(JOBS_FOLDER, ignore_errors=True)
    JOBS_FOLDER.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=cleanup_loop, daemon=True).start()
    log.info("DCI PM Helper started. Helpers on: %s. Up to %d checks at a time.",
             ", ".join(enabled_helper_ids()) or "none", MAX_PARALLEL)
    yield


# No automatic /docs pages: nothing about the app is shown before signing in
app = FastAPI(title="DCI PM Helper", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class QuietPolling(logging.Filter):
    """Keep the server log readable: don't log the page's once-a-second progress checks."""
    def filter(self, record):
        return "/api/markupcheck/jobs/" not in record.getMessage() or "/download/" in record.getMessage()


logging.getLogger("uvicorn.access").addFilter(QuietPolling())


# ---------------------------------------------------------------------------
# Signing in
# ---------------------------------------------------------------------------

OPEN_PATHS = {"/login", "/health", "/favicon.ico"}   # the only pages that work without signing in
failed_logins = {}            # address -> times of recent wrong passwords
failed_lock = threading.Lock()


def signed_in(request):
    """True if this browser has a valid, unexpired sign-in cookie for the current password."""
    s = request.session
    return (s.get("ok") is True and s.get("pw") == PASSWORD_FINGERPRINT
            and time.time() - s.get("at", 0) < SESSION_SECONDS)


@app.middleware("http")
async def require_password(request: Request, call_next):
    """Runs before every request: sends anyone not signed in to the password page,
    and refuses uploads that are obviously too big before any of it is saved."""
    path = request.url.path
    if path not in OPEN_PATHS and not signed_in(request):
        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"error": "Please sign in again."})
        return RedirectResponse("/login" + ("?e=expired" if request.session.get("ok") else ""), 303)

    if path == "/api/markupcheck/jobs" and request.method == "POST":
        size = request.headers.get("content-length")
        if size is None:
            return JSONResponse(status_code=411, content={"error": "The upload didn't say how big it is. Please try again."})
        if int(size) > 2 * MAX_BYTES + 1024 * 1024:
            return JSONResponse(status_code=413, content={
                "error": f"The files are too big. Each PDF can be at most {WEB['max_upload_mb']} MB."})

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


# The signed cookie. Added AFTER require_password so it runs first (it fills in request.session).
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, session_cookie="dci_session",
                   max_age=SESSION_SECONDS, same_site="lax", https_only=ON_RENDER)


def caller_address(request):
    """Who is trying to sign in (on Render the real address is in X-Forwarded-For)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "unknown")


def locked_out(address):
    """Too many wrong passwords recently, from this address or from everyone together."""
    window = WEB["login_lockout_minutes"] * 60
    now = time.time()
    with failed_lock:
        for key in list(failed_logins):
            failed_logins[key] = [t for t in failed_logins[key] if now - t < window]
            if not failed_logins[key]:
                del failed_logins[key]
        total = sum(len(v) for v in failed_logins.values())
        return len(failed_logins.get(address, [])) >= WEB["login_max_tries"] \
            or total >= 10 * WEB["login_max_tries"]


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/login")
def login(request: Request, password: str = Form("")):
    address = caller_address(request)
    if locked_out(address):
        return RedirectResponse("/login?e=locked", 303)
    if hmac.compare_digest(password.encode(), APP_PASSWORD.encode()):
        request.session.clear()
        request.session.update({"ok": True, "at": time.time(), "pw": PASSWORD_FINGERPRINT})
        return RedirectResponse("/", 303)
    with failed_lock:
        failed_logins.setdefault(address, []).append(time.time())
    log.info("wrong password attempt")
    time.sleep(1)                   # slows down anyone guessing
    return RedirectResponse("/login?e=wrong", 303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/health")
def health():
    """Render calls this every few seconds to check the app is alive."""
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Helpers list
# ---------------------------------------------------------------------------

def enabled_helper_ids():
    """The helpers switched on: the HELPERS environment variable if set, else config.json."""
    names = os.environ.get("HELPERS")
    names = [n.strip() for n in names.split(",")] if names else CONFIG.get("helpers", ["markupcheck"])
    return [n for n in names if n in HELPER_INFO]


@app.get("/api/helpers")
def list_helpers():
    """Every helper, in a fixed order. 'enabled' = switched on AND built; the rest show as Coming soon."""
    on = enabled_helper_ids()
    return {"helpers": [{"id": hid, "name": h["name"], "blurb": h["blurb"],
                         "enabled": hid in on and h["ready"]} for hid, h in HELPER_INFO.items()],
            "max_upload_mb": WEB["max_upload_mb"], "job_ttl_minutes": WEB["job_ttl_minutes"]}


# ---------------------------------------------------------------------------
# Checking the uploads (plain-English errors)
# ---------------------------------------------------------------------------

class UploadProblem(Exception):
    """A problem with the files that the PM can fix. The message is shown on the page."""


def save_upload(upload, label, target):
    """Save one uploaded file to the job folder, checking type and size on the way."""
    if not (upload.filename or "").lower().endswith(".pdf"):
        raise UploadProblem(f"The {label} must be a PDF. \"{upload.filename}\" isn't a .pdf file.")
    size = 0
    with open(target, "wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise UploadProblem(f"The {label} is bigger than {WEB['max_upload_mb']} MB. "
                                    "Try printing only the sheets you marked up.")
            out.write(chunk)
    with open(target, "rb") as f:
        if b"%PDF" not in f.read(1024):
            raise UploadProblem(f"The {label} (\"{upload.filename}\") isn't a real PDF, even though "
                                "its name ends in .pdf.")
    return size


def count_markups(doc):
    """How many real markups (not pop-up notes) a PDF has."""
    return sum(1 for page in doc for a in page.annots() if a.type[1] != "Popup")


def check_files(markup_path, final_path, markup_name, final_name):
    """Quick checks before the long job starts, so the PM hears about problems right away."""
    settings = CONFIG["markupcheck"]
    docs = {}
    try:
        for label, path, name in (("Markup Set", markup_path, markup_name), ("Final Set", final_path, final_name)):
            try:
                doc = pymupdf.open(path)
            except Exception:
                raise UploadProblem(f"We couldn't open the {label} (\"{name}\"). The file may be damaged.")
            docs[label] = doc
            if doc.needs_pass:
                raise UploadProblem(f"The {label} (\"{name}\") is password protected. "
                                    "Save a copy without a password and try again.")
        if count_markups(docs["Markup Set"]) == 0:
            if count_markups(docs["Final Set"]) > 0:
                raise UploadProblem("The Markup Set has no markups, but the Final Set does. "
                                    "Are the two files swapped?")
            raise UploadProblem("No markups found in the Markup Set. Are the markups flattened? "
                                "In Bluebeam, save the markup set with live markups (don't flatten) "
                                "and try again.")
        if not pair_sheets(docs["Markup Set"], docs["Final Set"], settings).pairs:
            a = ", ".join(sheet_numbers(docs["Markup Set"], settings)[0]) or "none"
            b = ", ".join(sheet_numbers(docs["Final Set"], settings)[0]) or "none"
            raise UploadProblem(f"No matching sheet numbers. Markup Set sheets: {a}. "
                                f"Final Set sheets: {b}. Are these the same sheets?")
    finally:
        for doc in docs.values():
            doc.close()


def clean_name(name, fallback, longest):
    """A name that's safe to use as a file name: no folder parts, no characters Windows won't allow."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", Path(name or "").name).strip(" .")
    return name[:longest] or fallback


# ---------------------------------------------------------------------------
# The line: at most MAX_PARALLEL checks run at once, the rest wait their turn
# ---------------------------------------------------------------------------

slots = threading.Condition()
waiting = []          # job ids waiting, first in line first
running = 0


def wait_for_slot(job_id):
    """Block until it's this job's turn. Returns False if the job was deleted while waiting."""
    global running
    with slots:
        waiting.append(job_id)
        while running >= MAX_PARALLEL or waiting[0] != job_id:
            slots.wait(timeout=5)
            if job_id not in jobs:
                waiting.remove(job_id)
                slots.notify_all()
                return False
        waiting.pop(0)
        running += 1
        slots.notify_all()
    return True


def free_slot():
    global running
    with slots:
        running -= 1
        slots.notify_all()


def place_in_line(job_id):
    """1 = next to start. None = not waiting."""
    with slots:
        return waiting.index(job_id) + 1 if job_id in waiting else None


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

def percent_for(message):
    """Turn a progress message into a rough % for the progress bar."""
    m = re.search(r"sheet (\d+) of (\d+)", message)
    if m:
        n, total = int(m.group(1)), int(m.group(2))
        return 10 + int(75 * (n - 1) / total)
    if message.startswith("Reading"):
        return 5
    if "PDF" in message:
        return 85
    if "Excel" in message:
        return 95
    return None


def update(job_id, **changes):
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(changes)


def run_in_background(job_id):
    """The long part: runs in its own thread, once there's a free slot."""
    job = jobs[job_id]
    if not wait_for_slot(job_id):
        return
    started = time.time()
    update(job_id, status="running", message="Reading markups...", percent=2)
    log.info("job %s started", job_id[:8])

    def progress(message):
        pct = percent_for(message)
        # "Checking sheet 2 of 3 (S2.10)..." -> "Checking sheet 2 of 3..."
        update(job_id, message=re.sub(r" \(.*?\)\.\.\.$", "...", message),
               **({"percent": pct} if pct is not None else {}))

    try:
        run, pdf_path, xlsx_path = run_job(job["markup_path"], job["final_path"], job["project"],
                                           job["folder"] / "output", progress,
                                           markup_name=job["names"][0], final_name=job["names"][1])
        summary = summarize(run)
        counts = {}
        for s in summary["sheets"]:
            for k, v in s["counts"].items():
                counts[k] = counts.get(k, 0) + v
        update(job_id, status="done", message="Done", percent=100, finished=time.time(),
               files={"pdf": pdf_path, "xlsx": xlsx_path},
               result={
                   "tiles": {"done": counts.get("DONE", 0),
                             "not_found": counts.get("NOT FOUND", 0),
                             "review_partial": counts.get("NEEDS REVIEW", 0) + counts.get("PARTIAL", 0),
                             "flags": len(summary["flags"])},
                   "flags": [f"{i.sheet} #{i.id} '{i.text or i.types}': Bluebeam says "
                             f"{i.bluebeam_status}, MarkupCheck says {r.status}. {r.reason}"
                             for i, r in summary["flags"]],
                   "headlines": summary["headlines"],
                   "sheets": [{"sheet": s["sheet"], "pct_done": round(s["pct_done"] * 100),
                               "unmarked": s["unmarked"]} for s in summary["sheets"]],
                   # always shown, so a run can never show silent zeros
                   "found": summary["found"],
                   "found_line": found_line(summary["found"]),
                   "sheet_problems": run.sheet_problems,
                   "notes": [n for n in run.sheet_notes if n not in run.sheet_problems],
               })
        log.info("job %s finished in %.0f s", job_id[:8], time.time() - started)
    except Exception as err:
        # Log the kind of error and where in OUR code it happened, never the file names or contents
        log.error("job %s failed: %s", job_id[:8], type(err).__name__, exc_info=True)
        update(job_id, status="error", finished=time.time(),
               message="Something went wrong while checking these files. "
                       "Please send both PDFs to Sumandeep so we can fix it.")
    finally:
        free_slot()
        # The uploads aren't needed any more, only the outputs
        for key in ("markup_path", "final_path"):
            Path(job[key]).unlink(missing_ok=True)


def delete_job(job_id):
    """Forget a job and delete its temp folder."""
    with jobs_lock:
        job = jobs.pop(job_id, None)
    if job:
        shutil.rmtree(job["folder"], ignore_errors=True)


@app.post("/api/markupcheck/jobs")
def create_job(markup_set: UploadFile = File(...), final_set: UploadFile = File(...),
               project: str = Form("")):
    """Receive the two PDFs, check them quickly, then put the job in line."""
    job_id = uuid.uuid4().hex
    folder = Path(tempfile.mkdtemp(prefix=f"{job_id[:8]}_", dir=JOBS_FOLDER))
    # Saved under plain names, so the PM's file names never appear in paths or logs.
    # The real names are only printed inside their own reports.
    markup_path, final_path = folder / "markup.pdf", folder / "final.pdf"
    try:
        size = save_upload(markup_set, "Markup Set", markup_path)
        size += save_upload(final_set, "Final Set", final_path)
        check_files(markup_path, final_path, markup_set.filename, final_set.filename)
    except UploadProblem as problem:
        shutil.rmtree(folder, ignore_errors=True)
        log.info("upload refused (%s)", type(problem).__name__)
        return JSONResponse(status_code=400, content={"error": str(problem)})
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise

    with jobs_lock:
        jobs[job_id] = {"status": "queued", "message": "Starting...", "percent": 0,
                        "created": time.time(), "finished": None, "folder": folder,
                        "project": clean_name(project, "Project", 60),
                        "names": (clean_name(markup_set.filename, "markup set.pdf", 150),
                                  clean_name(final_set.filename, "final set.pdf", 150)),
                        "markup_path": markup_path, "final_path": final_path,
                        "files": {}, "downloaded": set(), "result": None}
    log.info("job %s received (%.1f MB)", job_id[:8], size / 1048576)
    threading.Thread(target=run_in_background, args=(job_id,), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/markupcheck/jobs/{job_id}")
def job_status(job_id: str):
    """The page asks this every second or so for progress."""
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "This check has expired. Files are deleted after "
                                     f"{WEB['job_ttl_minutes']} minutes. Please run it again.")
        answer = {"status": job["status"], "message": job["message"], "percent": job["percent"],
                  "result": job["result"], "project": job["project"], "place": None,
                  "downloaded": sorted(job["downloaded"])}
    if answer["status"] == "queued":
        place = place_in_line(job_id)
        if place:
            answer["place"] = place
            answer["message"] = (f"All {MAX_PARALLEL} checking slots are busy. "
                                 f"You're #{place} in line - it'll start by itself.")
    return answer


@app.get("/api/markupcheck/jobs/{job_id}/download/{kind}")
def download(job_id: str, kind: str):
    """Send the PDF or the Excel file. After both have been sent, delete the job's folder."""
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or job["status"] != "done" or kind not in job["files"]:
            raise HTTPException(404, "This file isn't available (it may have expired). Please run the check again.")
        path = job["files"][kind]
        job["downloaded"].add(kind)
        both = job["downloaded"] >= {"pdf", "xlsx"}
    media = "application/pdf" if kind == "pdf" else \
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    # delete AFTER the file has been sent, never before
    cleanup = BackgroundTask(delete_job, job_id) if both else None
    return FileResponse(path, media_type=media, filename=Path(path).name, background=cleanup)


# ---------------------------------------------------------------------------
# The web page
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
