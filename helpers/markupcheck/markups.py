"""
Markup Check - Stage 2: read the markups

Turns the raw Bluebeam annotations into a clean list of MARKUP ITEMS, one per change:

    - Groups (callout + leader + linework) become ONE item. Its box covers every part.
    - "Set to ..." notes are NOT markups. They're the status history. We follow each
      one back to its markup and keep the LATEST status (by date) and the HIGHEST one reached.
    - Colour: callout TEXT colour (from /DA) for FreeText, line colour (/C) for the rest.
      RED = ADD/CHANGE, GREEN = DELETE, anything else = INFO (not checked) - EXCEPT a
      callout / text box with words in another colour: checked as ADD/CHANGE, with a note.
    - No-status markups are only skipped when OTHER markups in the same set have a status.
      If nobody in the set used statuses, every markup gets checked.

How to run it (from the project folder, with the .venv active):
    python -m helpers.markupcheck.markups          # prints a summary per sheet
"""

import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pymupdf

from helpers.markupcheck.inventory import FIXTURES, annotation_color, read_sheet_number
from shared.settings import load_config

INTENT = {"RED": "ADD/CHANGE", "GREEN": "DELETE"}   # any other colour -> "INFO" (but see below)
NONSTANDARD_NOTE = "non-standard colour - assumed ADD"   # text callout that isn't red or green


@dataclass
class MarkupItem:
    """One markup = one change the PM asked for."""
    sheet: str                 # e.g. "S2.07"
    page: int                  # page number in the PDF (1 = first page)
    id: int                    # our running number, 1, 2, 3 ... across the whole PDF
    colour: str                # RED, GREEN, OTHER or NONE
    intent: str                # ADD/CHANGE, DELETE or INFO
    types: str                 # what it's made of, e.g. "Callout+PolyLine"
    text: str                  # callout / text box words, e.g. "3T / 3B"
    author: str                # who drew it in Bluebeam
    bluebeam_status: str       # latest status by date ("" = no status set)
    highest_status: str        # highest status ever reached
    bbox: tuple                # (x0, y0, x1, y1) in PDF points, covers every group member
    member_xrefs: list         # the PDF ids of every annotation in this item
    status_history: list = field(default_factory=list)  # [(date text, status), ...] oldest first
    parts: list = field(default_factory=list)   # each member: {"type", "subject", "bbox", "points"}
    notes: list = field(default_factory=list)   # e.g. "status went back"
    # True = "no Bluebeam status" means skip it (the set uses statuses, this one has none).
    # False = nobody in this set used statuses, so check it anyway.
    status_required: bool = True


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def parse_pdf_date(text):
    """Turn a PDF date like "D:20261105195222-08'00'" into a Python datetime.
    Returns None if it's missing or unreadable."""
    m = re.match(r"D:(\d{14})(?:([+\-Z])(\d{2})?'?(\d{2})?)?", text or "")
    if not m:
        return None
    moment = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    sign, hours, minutes = m.group(2), m.group(3), m.group(4)
    if sign in ("+", "-"):
        offset = timedelta(hours=int(hours or 0), minutes=int(minutes or 0))
        moment = moment.replace(tzinfo=timezone(offset if sign == "+" else -offset))
    else:  # "Z" or nothing written: treat it as UTC
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def get_key(doc, xref, key):
    """Read one raw value from an annotation, e.g. get_key(doc, 123, "IRT") -> "456 0 R".
    Returns "" if the key isn't there."""
    kind, value = doc.xref_get_key(xref, key)
    return "" if kind == "null" else value


def xref_of(reference):
    """"456 0 R" -> 456 (the annotation it points to). "" -> None."""
    m = re.match(r"(\d+)\s+\d+\s+R", reference)
    return int(m.group(1)) if m else None


def join_boxes(rects):
    """One box that covers all the given boxes."""
    box = pymupdf.Rect(rects[0])
    for r in rects[1:]:
        box |= r          # "|" on two boxes = the box around both
    return box


def is_status_note(doc, annot):
    """Bluebeam status replies are small 'Text' notes with a /State or 'Set to ...' subject."""
    if annot.type[1] != "Text":
        return False
    return bool(get_key(doc, annot.xref, "State")) or \
        (annot.info.get("subject") or "").startswith("Set to")


# ---------------------------------------------------------------------------
# Reading one page
# ---------------------------------------------------------------------------

def read_page(doc, page, settings, next_id):
    """Build the markup items for one page. Returns (items, next free id)."""
    sheet = read_sheet_number(page, settings)
    order = settings["status_order"]
    rank = {name: i for i, name in enumerate(order)}

    # Step 1: sort every annotation into "markup part" or "status note"
    parts = {}     # xref -> annotation (real markup pieces)
    statuses = {}  # xref -> annotation (status notes)
    for annot in page.annots():
        (statuses if is_status_note(doc, annot) else parts)[annot.xref] = annot

    # Step 2: find each part's group "root" (the parent at the top of its group).
    # A group child has /RT /Group and /IRT pointing at its parent.
    def root_of(xref):
        seen = set()
        while xref not in seen:
            seen.add(xref)
            if get_key(doc, xref, "RT") != "/Group":
                break
            parent = xref_of(get_key(doc, xref, "IRT"))
            if parent not in parts:
                break
            xref = parent
        return xref

    groups = {}  # root xref -> [member xrefs], in the order they appear on the page
    for xref in parts:
        groups.setdefault(root_of(xref), []).append(xref)

    # Step 3: hang each status note on its markup.
    # A note's /IRT points at a markup part, or at an earlier note (a chain) -> climb it.
    history = {}  # root xref -> [(date, status), ...]
    for xref, note in statuses.items():
        target, seen = xref_of(get_key(doc, xref, "IRT")), set()
        while target in statuses and target not in seen:
            seen.add(target)
            target = xref_of(get_key(doc, target, "IRT"))
        if target not in parts:
            continue  # points at nothing we know - ignore it
        state = get_key(doc, xref, "State") or \
            (note.info.get("subject") or "").removeprefix("Set to ").strip()
        when = parse_pdf_date(get_key(doc, xref, "M") or get_key(doc, xref, "CreationDate"))
        history.setdefault(root_of(target), []).append((when, state))

    # Step 4: turn each group into one MarkupItem
    items = []
    tolerance = settings["color_tolerance"]
    for root, members in groups.items():
        annots = [parts[x] for x in members]

        # Colour: callout text colour wins if there is one, else the most common colour
        colours = [annotation_color(doc, a, tolerance) for a in annots]
        callout_colours = [c for a, c in zip(annots, colours) if a.type[1] == "FreeText"]
        colour = Counter(callout_colours or colours).most_common(1)[0][0]

        # Types = the Bluebeam subjects ("Callout", "Arrow", "Snapshot" ...), A-Z, no repeats
        types = "+".join(sorted({a.info.get("subject") or a.type[1] for a in annots}))
        # Text = the words in every callout / text box, top-to-bottom then left-to-right
        texted = sorted((a for a in annots if (a.info.get("content") or "").strip()),
                        key=lambda a: (round(a.rect.y0), a.rect.x0))
        text = " / ".join(" ".join(a.info["content"].split()) for a in texted)

        # Status: latest by date, and the highest step ever reached
        latest = highest = ""
        notes = []
        events = history.get(root, [])
        if events:
            # sort by date (notes with no date go first); ties -> the higher step counts as later
            far_past = datetime.min.replace(tzinfo=timezone.utc)
            events.sort(key=lambda e: (e[0] or far_past, rank.get(e[1], -1)))
            latest = events[-1][1]
            highest = max((s for _, s in events), key=lambda s: rank.get(s, -1))
            if rank.get(latest, -1) < rank.get(highest, -1):
                notes.append(f"status went back: reached '{highest}', now '{latest}'")
            unknown = {s for _, s in events if s not in rank}
            if unknown:
                notes.append(f"unknown status: {', '.join(sorted(unknown))}")

        # Intent: red = add/change, green = delete. Other colours are info only, EXCEPT a
        # callout / text box with words in it: someone wrote a change in the wrong colour,
        # so check it as an add (lines and shapes in other colours stay info).
        intent = INTENT.get(colour)
        if intent is None:
            has_words = any(a.type[1] == "FreeText" and (a.info.get("content") or "").strip()
                            for a in annots)
            intent = "ADD/CHANGE" if has_words else "INFO"
            if has_words:
                notes.append(NONSTANDARD_NOTE)

        box = join_boxes([a.rect for a in annots])
        items.append(MarkupItem(
            sheet=sheet, page=page.number + 1, id=next_id, colour=colour,
            intent=intent, types=types, text=text,
            author=parts[root].info.get("title", ""),
            bluebeam_status=latest, highest_status=highest,
            bbox=(box.x0, box.y0, box.x1, box.y1), member_xrefs=members,
            status_history=[(when.isoformat() if when else "", s) for when, s in events],
            parts=[{"type": a.type[1], "subject": a.info.get("subject") or a.type[1],
                    "bbox": (a.rect.x0, a.rect.y0, a.rect.x1, a.rect.y1),
                    # corner points of lines / polylines / polygons (page coordinates)
                    "points": [(float(x), float(y)) for x, y in (a.vertices or [])]
                    if a.type[1] in ("Line", "PolyLine", "Polygon") else []}
                   for a in annots],
            notes=notes))
        next_id += 1
    return items, next_id


def read_markups(pdf_path, settings=None):
    """Read every markup item in a Bluebeam PDF, one page at a time."""
    settings = settings or load_config()["markupcheck"]
    items, next_id = [], 1
    with pymupdf.open(pdf_path) as doc:
        for page in doc:
            page_items, next_id = read_page(doc, page, settings, next_id)
            items += page_items
    # The no-status rule only makes sense if this set uses statuses at all
    if not any(i.bluebeam_status for i in items):
        for i in items:
            i.status_required = False
    return items


# ---------------------------------------------------------------------------
# Run from the terminal: quick summary
# ---------------------------------------------------------------------------

def main():
    sys.stdout.reconfigure(errors="replace")
    pdf = FIXTURES / "5R_markups.pdf"
    items = read_markups(pdf)
    print(f"{pdf.name}: {len(items)} markup items\n")
    for sheet in dict.fromkeys(i.sheet for i in items):
        mine = [i for i in items if i.sheet == sheet]
        print(f"{sheet}: {len(mine)} items")
        print(f"  colour : {dict(Counter(i.colour for i in mine))}")
        print(f"  status : {dict(Counter(i.bluebeam_status or '(none)' for i in mine))}")
        print(f"  groups : {sum(len(i.member_xrefs) > 1 for i in mine)} items made of 2+ parts")
    flagged = [i for i in items if i.notes]
    print(f"\nItems with notes: {len(flagged)}")
    for i in flagged:
        print(f"  #{i.id} {i.sheet}: {'; '.join(i.notes)}")


if __name__ == "__main__":
    main()
