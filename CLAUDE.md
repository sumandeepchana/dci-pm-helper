# DCI PM Helper - Project Rules for Claude Code

## What this is
**DCI PM Helper** is an internal app for DCI structural PMs. The PM picks a helper, drops in
a file or asks a question, and gets a clean output in DCI format. PMs never see the engine:
input → button → output.

Helpers in this build:
| # | Helper | Input | Output | Uses Claude API? |
|---|---|---|---|---|
| 1 | **Markup Check** | Bluebeam markup PDF + final Revit PDF | Back-check PDF + Excel report | No (deterministic) |
| 2 | **Ask the Library** | Typed question | Answer with sources [file, p. X] | Yes |
| 3 | **RFI Reply** | New RFI PDF | Draft reply + similar past DCI RFIs with sources | Yes |

More helpers come later (email reply, meeting minutes). Each helper is a separate module, so adding one doesn't touch the others.

## Owner
Sumandeep Singh, BIM Coordinator, DCI Engineers. Beginner coder.
- Comment every function in plain English, step by step.
- After each task: 3–5 short bullets on what changed and exactly what to type to test it.
- Starting from an empty folder.

## Platform (one app, three ways to run it)
- **Browser-based app**: FastAPI backend plus a plain HTML/CSS/JS front end (no React, no build step).
- **Stage 1, local**: runs on Sumandeep's laptop at `http://localhost:8000`. It reads the
  OneDrive-synced SharePoint library folder directly, and the API key stays on his machine.
- **Stage 2, Render beta**: deploy with `HELPERS=markupcheck` only. The library helpers stay
  OFF on Render, because company RFIs don't go to an outside server.
- **Stage 3, Azure** (early 2027): all helpers on, SharePoint read through Microsoft Graph, DCI sign-in.
- Rules that keep the move painless: one Dockerfile, settings from environment variables plus
  `config.json`, no Render-only features, and no user files kept on the server (one temp folder
  per job, deleted after download or after 30 min).

## Folder layout
```
DCI-PM-Helper/
  CLAUDE.md
  config.json            # library path, model, tolerances, enabled helpers
  app/                   # FastAPI + static web page
    main.py
    static/index.html
  helpers/
    markupcheck/         # helper 1: deterministic engine
    library/             # helpers 2 and 3: indexer, search, Claude calls
  recipes/               # plain-text instructions per Claude helper (editable)
  shared/                # branding, Excel/PDF/docx output, logging
  fixtures/markupcheck/  # 5R sample + truth.csv
  tests/
```

## Stack
- Python 3.12+, FastAPI, uvicorn
- PyMuPDF (`import pymupdf`) to read PDFs, annotations and text, render pages and draw clouds
- numpy + opencv-python-headless for the pixel diff
- SQLite FTS5 for library search (built into Python)
- anthropic SDK. Key from `ANTHROPIC_API_KEY`, model name in config.json, never hard-coded
- openpyxl (Excel), python-docx (Save as .docx), pytest, Docker

## Branding (web page and every output)
- DCI Red #C8102E headers and buttons with white text; Dark Charcoal #2D2D2D body text (not black);
  Steel Gray #606060; Light Gray #F3F3F3 panels and alternating rows
- Fonts: Aptos → Segoe UI → Montserrat → Calibri. No Microsoft blue.
- Clean, minimal, executive. Plain words on screen. Never use the word "stakeholder".
- Page layout: left sidebar = helper list; middle = drop zone / question box; right = result + downloads.

---

## HELPER 1: Markup Check (deterministic, no API)

### Input and output
- Markup set (Bluebeam PDF, live annotations) + final set (fresh Revit PDF export)
- Back-check PDF: the final set with clouds: green = DONE, red = NOT FOUND,
  orange = PARTIAL / NEEDS REVIEW, blue dashed = UNMARKED CHANGE; label "#id STATUS";
  cover page with counts per sheet
- Excel: Summary (counts, % done per sheet, flags) | Markups (sheet, id, colour, intent, text,
  author, Bluebeam status, our status, method, tolerance, notes) | Unmarked Changes

### Facts from the real 5R sample (design for these)
- 5th Ave & Redwood St (DCI 2024076), 3 sheets: S2.07, S2.10, S5.21, 48"x36" (3456 x 2592 pt)
- Both sets line up 1:1. Still check alignment and warn if a sheet is offset.
- The sheet number is in the title block, bottom-right. Don't regex the whole page (the notes
  are full of other sheet references). Pair pages by sheet number, never by page order.
- 194 markup items: S2.07 = 122, S2.10 = 68, S5.21 = 4

### How the Bluebeam markups are built
- Types: FreeText "Callout" (instruction text), Line, Arrow, PolyLine, Polygon, Ellipse,
  Rectangle, Stamp "ANCHOR END", Stamp "Snapshot" (a whole new detail pasted in), Text Box.
- Colour: FreeText → the TEXT colour in `/DA` (e.g. `1 0 0 rg`), because its `/C` is the white border.
  Everything else → `/C`. Red = ADD/CHANGE, green = DELETE, anything else = INFO (not checked).
- Groups: children have `/IRT` → parent with `/RT /Group`. One group = one markup item.
- Status: "Text" notes with subject "Set to ..." are status history, NOT markups. They chain,
  so climb `/IRT` to the real markup. The model is:
  Ready to Draft → Drafting Completed → Drafting Backchecks Completed → Engineering Backchecks Completed
- No status set → IGNORED (listed, not checked).

### CRITICAL gotcha
`page.get_text()` on the markup set also returns the callout text. Build the ORIGINAL from a copy
with the annotations removed (`doc.xref_set_key(page.xref, "Annots", "null")`), and render it with `annots=False`.

### Check region
- Inside a detail box → the whole detail.
- Otherwise → the group's joined bbox expanded by 30, then 80, then 150 pt (≈ 2"). Record which one matched.

### Three checks
- **A. Text count (red callouts):** normalise the tokens ("2T", "8B", "(6) ADDL BANDED TENDONS").
  DONE if every token's count in the region went UP from original to final. Some tokens up →
  PARTIAL. "Found nearby" isn't enough, because "2T" and "2B" are everywhere.
  Text may move or rotate. Sample result: 108 of 112 found.
- **B. Delete (green):** words under the shape in the original, gone in the final → DONE.
  No words under it → use C and expect ink removed.
- **C. Pixel diff (linework, stamps, snapshots):** 150 dpi grayscale, threshold, diff, drop specks.
  Red: new ink → DONE. Green: ink removed → DONE.

### Statuses
DONE · PARTIAL · NOT FOUND · NEEDS REVIEW · IGNORED · UNMARKED CHANGE (separate list, leave out
the title block and revision block). Add a **FLAG** where Bluebeam says "Engineering Backchecks
Completed" but we say NOT FOUND or PARTIAL. The sample has 3 of these on S2.10.

### Testing
- `fixtures/markupcheck/truth.csv`: expected_status DONE (181), CHECK (3), IGNORE (10).
  Match rows by sheet + overlapping bbox.
- Target: 95%+ of DONE rows found. The CHECK rows come out NOT FOUND or PARTIAL. Print every mismatch.

### Memory
Process ONE page at a time and free it before the next (big sheets).

---

## HELPERS 2 and 3: Library (Claude API)

### Where files live
- The library stays on **SharePoint**, synced with OneDrive. The path goes in config.json
  (`library_path`). Each sub-folder name = project name.
- Search index = one SQLite FTS5 file `library.db`, saved next to the app (NOT in SharePoint).
- **Never send whole PDFs to Claude.** Extract the text locally, search locally, and send only
  the top 5–8 pieces plus the PM's text.

### Indexer
- Walk the folder for PDFs. Extract text page by page into ~1,200-character pieces with file, project and page.
- Auto-tag the RFI number, date and project (simple patterns first).
- Flag scanned PDFs ("needs OCR"). Skip them and list them.
- "Update library" re-reads only new or changed files (by modified date).
- Report: files, pages, tags found, scanned files skipped.
- RFI question and answer may be on different pages or in separate PDFs. Keep them linked by RFI number.

### How a question works
1. Search the library for the best 5–8 pieces (bm25).
2. Send Claude: the recipe instructions + labelled pieces + the question / RFI text.
3. Answer ONLY from what it's given. Cite every source as `[file, p. X]`. Say plainly when there's no good match.
4. Show the answer, then the sources, plus **Copy** and **Save as .docx**.
5. Estimate tokens first. Warn above ~20,000.
6. Log to `usage_log.csv`: date, helper, tokens in/out, estimated cost.

### Recipes (`recipes/*.txt`, editable without code)
- `ask_library.txt`: short, direct answer, then sources.
- `rfi_reply.txt`: professional DCI tone. Draft reply → what it's based on → open questions for
  the engineer of record. Never invent sizes, loads or details that aren't in the sources.

---

## Workflow rules
- Build in the stages in Part B. Stop after each stage so I can test with real DCI files.
- Run the tests after every engine change. Stop and ask if accuracy drops.
- Don't tune thresholds to pass one item. Tell me if a rule should change instead.
- Markup Check stays deterministic in this build. Claude for markups is a later phase.

## Decisions so far
- ALL thresholds and tolerances (Markup Check and library) go in `config.json`. There is no `config.py`.
- The library folder setting is `library_path` in config.json.
- `helpers/library/indexer.py` was copied from the earlier PM Helper build. Leave it alone until Stage 6.
- RFI question/answer linking waits for Stage 6, after the RFI number pattern is tuned on real files.
