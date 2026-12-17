"""
DCI PM Helper - Library indexer (Stage 1)

What this file does, in plain words:
    1. Opens config.json to find your library folder (the synced SharePoint folder).
    2. Looks through that folder and its sub-folders for PDFs.
       Each top-level sub-folder name is treated as the PROJECT name.
    3. Pulls the text out of every PDF, page by page, ON YOUR LAPTOP (nothing is uploaded).
    4. Cuts the text into ~1,200-character "pieces" and saves them in library.db,
       a single search file that sits next to this app.
    5. Prints (and saves) a summary report.

"Update library" is the normal mode: it only re-reads PDFs that are new or that
changed since last time, so it is fast after the first run.

How to run it (in the VS Code terminal, from this folder):
    python indexer.py              # update the library (new / changed files only)
    python indexer.py --rebuild    # throw the library away and read everything again
"""

import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pymupdf  # reads PDFs locally - free, and nothing leaves your laptop


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def app_folder():
    """The folder the app lives in. library.db, config.json and reports go here.
    (When we package it as an .exe in stage 5, this points next to the .exe.)

    This file is <project>/helpers/library/indexer.py, so the project folder
    (where config.json lives) is two levels up."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parents[2]


def load_config():
    """Read config.json. The library path lives ONLY there, never in the code."""
    config_path = app_folder() / "config.json"
    if not config_path.exists():
        sys.exit(f"Can't find config.json. It should be here: {config_path}")
    # "utf-8-sig" = also accept files saved by Notepad, which adds a hidden marker at the start
    with open(config_path, encoding="utf-8-sig") as f:
        try:
            config = json.load(f)
        except json.JSONDecodeError as err:
            sys.exit(f"config.json has a typo (line {err.lineno}): {err.msg}\n"
                     "Tip: folder paths need double backslashes, like C:\\\\Users\\\\...")

    library = Path(config.get("library_path", ""))
    if not library.is_dir():
        sys.exit(f"The library folder in config.json doesn't exist:\n  {library}\n"
                 "Open config.json and fix \"library_path\".")
    return config


# ---------------------------------------------------------------------------
# The database (library.db)
# ---------------------------------------------------------------------------

def open_library(db_path):
    """Open library.db, creating the tables the first time.

    files  = one row per PDF: where it is, when it changed, what tags we found.
    pieces = the searchable text pieces. FTS5 is SQLite's built-in search engine.
             'porter' means a search for "beam" also finds "beams".
             UNINDEXED columns are stored with the piece but not searched.
    meta   = small notes to ourselves, like which library folder was indexed.
    """
    db = sqlite3.connect(db_path)
    db.execute("""create table if not exists files(
                    path     text primary key,   -- path inside the library folder
                    name     text,               -- file name only
                    project  text,               -- top-level sub-folder name
                    modified real,               -- file's 'date modified' (seconds)
                    size     integer,            -- file size in bytes
                    pages    integer,
                    chars    integer,            -- how much text we found
                    rfi      text,               -- RFI number, if we spotted one
                    date     text,               -- first date we spotted
                    status   text,               -- 'ok', 'scanned' or 'error'
                    note     text)""")           # e.g. the error message
    db.execute("""create virtual table if not exists pieces using fts5(
                    text,
                    path UNINDEXED, name UNINDEXED, project UNINDEXED, page UNINDEXED,
                    tokenize = 'porter unicode61')""")
    db.execute("create table if not exists meta(key text primary key, value text)")
    return db


def get_meta(db, key):
    row = db.execute("select value from meta where key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(db, key, value):
    db.execute("insert or replace into meta values(?, ?)", (key, value))


def forget_file(db, path):
    """Remove a file and all its pieces from the library."""
    db.execute("delete from pieces where path = ?", (path,))
    db.execute("delete from files where path = ?", (path,))


# ---------------------------------------------------------------------------
# Reading PDFs
# ---------------------------------------------------------------------------

MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"


def guess_tags(file_name, text):
    """Spot an RFI number and a date using simple patterns.
    We only look at the file name and the first part of the text (the header area)."""
    head = text[:3000]

    # "RFI 012", "RFI #12", "RFI-12", "RFI No. 12" ...
    rfi = re.search(r"RFI[\s#_\-]*(?:No\.?\s*)?(\d{1,4})", file_name + " " + head, re.I)

    # "3/14/2025", "2025-03-14", "March 14, 2025", "Mar 14 2025"
    date = re.search(r"\b(\d{1,2}/\d{1,2}/\d{2,4}"
                     r"|\d{4}-\d{2}-\d{2}"
                     rf"|{MONTHS}\s+\d{{1,2}},?\s+\d{{4}})\b", head, re.I)

    return (rfi.group(1).lstrip("0") or "0") if rfi else "", date.group(1) if date else ""


def cut_into_pieces(text, size):
    """Cut a page's text into pieces of about `size` characters.
    We try to cut at a space or line break so words aren't chopped in half."""
    pieces = []
    start = 0
    while start < len(text):
        end = start + size
        if end < len(text):
            # look back for a good place to cut (but not too far back)
            cut = max(text.rfind("\n", start + size // 2, end),
                      text.rfind(" ", start + size // 2, end))
            if cut > start:
                end = cut
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        start = end
    return pieces


def read_pdf(db, pdf, rel_path, project, config):
    """Read one PDF and store it. Returns a small dict of what we found."""
    stat = pdf.stat()
    result = {"pages": 0, "pieces": 0, "status": "ok", "note": "", "rfi": "", "date": ""}

    try:
        with pymupdf.open(pdf) as doc:
            if doc.needs_pass:
                raise ValueError("password protected")
            page_texts = [page.get_text() for page in doc]
    except Exception as err:  # broken file, locked by OneDrive, password, ...
        if isinstance(err, pymupdf.FileDataError):
            note = "file is damaged or isn't a real PDF"
        elif isinstance(err, PermissionError):
            note = "file is open or locked - close it and update again"
        else:
            note = str(err)[:200]
        result["status"], result["note"] = "error", note
        db.execute("insert into files values(?,?,?,?,?,?,?,?,?,?,?)",
                   (rel_path, pdf.name, project, stat.st_mtime, stat.st_size,
                    0, 0, "", "", "error", result["note"]))
        return result

    all_text = "".join(page_texts)
    result["pages"] = len(page_texts)
    result["rfi"], result["date"] = guess_tags(pdf.name, all_text)

    # Almost no text per page = it's a scanned image. Skip it for now (needs OCR later).
    if len(all_text.strip()) < config.get("min_text_per_page", 50) * max(1, len(page_texts)):
        result["status"] = "scanned"
    else:
        size = config.get("piece_size", 1200)
        for page_number, text in enumerate(page_texts, start=1):
            for piece in cut_into_pieces(text, size):
                db.execute("insert into pieces values(?,?,?,?,?)",
                           (piece, rel_path, pdf.name, project, page_number))
                result["pieces"] += 1

    db.execute("insert into files values(?,?,?,?,?,?,?,?,?,?,?)",
               (rel_path, pdf.name, project, stat.st_mtime, stat.st_size,
                result["pages"], len(all_text), result["rfi"], result["date"],
                result["status"], ""))
    return result


# ---------------------------------------------------------------------------
# Update library  (the main job)
# ---------------------------------------------------------------------------

def update_library(rebuild=False, show=print):
    """Bring library.db up to date with the library folder.

    rebuild=False -> only read new or changed PDFs (the "Update library" button)
    rebuild=True  -> start from scratch
    show          -> where progress messages go (the window will use this in stage 4)

    Returns the summary report as text.
    """
    config = load_config()
    library = Path(config["library_path"])
    db_path = app_folder() / config.get("database_file", "library.db")

    # Step 1: list the PDFs BEFORE touching library.db.
    # (Skip "~$" files: those are temporary Office/OneDrive files.)
    show(f"Checking {library} ...\n")
    pdf_list = [p for p in sorted(library.rglob("*.pdf")) if not p.name.startswith("~$")]

    # Step 2: empty-folder warning. No PDFs usually means a wrong path or OneDrive
    # hasn't synced yet. Stop here and leave the existing library.db exactly as it is,
    # so a bad setting never wipes a good library.
    if not pdf_list:
        message = (f"WARNING: no PDFs found in the library folder:\n  {library}\n"
                   "Check \"library_path\" in config.json and that OneDrive has synced.\n"
                   "Your existing library was NOT changed.")
        show(message)
        return message

    # Step 3: keep the existing library. Instead of deleting the old library.db
    # (for --rebuild, or when config.json points at a different folder), rename it
    # to library_previous.db, so it can be put back by hand if needed.
    db = open_library(db_path)
    old_folder = get_meta(db, "library_path")
    if rebuild or old_folder not in (None, str(library)):
        db.close()
        backup = db_path.with_name(db_path.stem + "_previous" + db_path.suffix)
        db_path.replace(backup)   # replace() overwrites an older backup if there is one
        reason = "Rebuilding" if rebuild else "The library folder changed in config.json"
        show(f"{reason} - starting a fresh library. Old one kept as {backup.name}\n")
        db = open_library(db_path)
    set_meta(db, "library_path", str(library))

    # What we already know about: {path: (modified, size)}
    known = {row[0]: (row[1], row[2])
             for row in db.execute("select path, modified, size from files")}

    counts = {"new": 0, "changed": 0, "unchanged": 0, "removed": 0,
              "pages": 0, "pieces": 0}
    run_problems = []  # errors from this run
    seen = set()

    for pdf in pdf_list:
        rel = pdf.relative_to(library)
        rel_path = str(rel)
        seen.add(rel_path)
        # The top-level sub-folder is the project. PDFs sitting loose in the
        # library folder itself get "(no project)".
        project = rel.parts[0] if len(rel.parts) > 1 else "(no project)"

        try:
            stat = pdf.stat()
        except OSError as err:
            run_problems.append(f"{rel_path}: {err}")
            continue

        if rel_path in known:
            old_modified, old_size = known[rel_path]
            if abs(old_modified - stat.st_mtime) < 1 and old_size == stat.st_size:
                counts["unchanged"] += 1
                continue                      # nothing to do - skip it
            forget_file(db, rel_path)         # changed: drop the old copy first
            counts["changed"] += 1
            label = "updated"
        else:
            counts["new"] += 1
            label = "new    "

        r = read_pdf(db, pdf, rel_path, project, config)
        db.commit()  # save after every file, so stopping halfway loses nothing
        counts["pages"] += r["pages"]
        counts["pieces"] += r["pieces"]

        extra = {"scanned": "  -> SCANNED, needs OCR (skipped)",
                 "error": f"  -> COULD NOT READ: {r['note']}"}.get(r["status"], "")
        plural = "" if r["pages"] == 1 else "s"
        show(f"  {label} {rel_path}  ({r['pages']} page{plural}){extra}")

    # Files that were in the library but are gone from the folder now
    for rel_path in set(known) - seen:
        forget_file(db, rel_path)
        counts["removed"] += 1
        show(f"  removed {rel_path}")
    db.commit()

    report = build_report(db, library, db_path, counts, run_problems)
    db.close()

    # Save a copy of the report next to the app
    (app_folder() / "index_report.txt").write_text(report, encoding="utf-8")
    show("\n" + report)
    return report


def build_report(db, library, db_path, counts, run_problems):
    """Write the summary report: what happened this run + what's in the library."""
    one = lambda sql: db.execute(sql).fetchone()[0]
    total_files = one("select count(*) from files")
    with_rfi = one("select count(*) from files where rfi != ''")
    with_date = one("select count(*) from files where date != ''")
    lines = [
        "=" * 60,
        f"LIBRARY REPORT  -  {datetime.now():%Y-%m-%d %H:%M}",
        "=" * 60,
        f"Library folder : {library}",
        f"Search file    : {db_path}",
        "",
        "This run:",
        f"  New files read      : {counts['new']}",
        f"  Changed files read  : {counts['changed']}",
        f"  Unchanged (skipped) : {counts['unchanged']}",
        f"  Removed from folder : {counts['removed']}",
        f"  Pages read          : {counts['pages']}",
        f"  Text pieces saved   : {counts['pieces']}",
        "",
        "Whole library:",
        f"  Files     : {total_files}",
        f"  Pages     : {one('select coalesce(sum(pages), 0) from files')}",
        f"  Pieces    : {one('select count(*) from pieces')}",
        f"  RFI # found on : {with_rfi} files",
        f"  Date found on  : {with_date} files",
        "",
        "By project:",
    ]
    for project, n, pages in db.execute(
            "select project, count(*), sum(pages) from files group by project order by project"):
        lines.append(f"  {project:<35} {n:>3} files  {pages or 0:>5} pages")

    lines += ["", "Tags found per file (RFI # | date):"]
    for path, rfi, date, status in db.execute(
            "select path, rfi, date, status from files order by path"):
        flag = "" if status == "ok" else f"   [{status.upper()}]"
        lines.append(f"  {path}\n      RFI #: {rfi or '-'}  |  date: {date or '-'}{flag}")

    scanned = [r[0] for r in db.execute(
        "select path from files where status = 'scanned' order by path")]
    lines += ["", f"Scanned PDFs skipped - need OCR ({len(scanned)}):"]
    lines += [f"  {p}" for p in scanned] or ["  none"]

    # read errors are saved in the files table; run_problems = files we couldn't even open
    errors = [f"{p}: {n}" for p, n in db.execute(
        "select path, note from files where status = 'error' order by path")]
    errors += run_problems
    lines += ["", f"Files that couldn't be read ({len(errors)}):"]
    lines += [f"  {e}" for e in errors] or ["  none"]
    lines.append("=" * 60)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Run from the terminal
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # Don't crash on unusual characters in file names when printing
    sys.stdout.reconfigure(errors="replace")
    update_library(rebuild="--rebuild" in sys.argv)
