"""
Markup Check - Stage 1: inventory

A quick "what's in these PDFs?" report. For each PDF in fixtures/markupcheck it prints:
    - each page's size (points and inches)
    - the sheet number, read from the title block in the bottom-right corner
    - how many annotations (markups) the page has, counted by type, colour and subject

Nothing is changed or saved. It only reads.

How to run it (from the project folder, with the .venv active):
    python -m helpers.markupcheck.inventory
"""

import re
import sys
from collections import Counter

import pymupdf

from shared.settings import PROJECT_FOLDER, load_config

FIXTURES = PROJECT_FOLDER / "fixtures" / "markupcheck"
POINTS_PER_INCH = 72  # PDF sizes are in "points": 72 points = 1 inch


# ---------------------------------------------------------------------------
# Sheet number
# ---------------------------------------------------------------------------

def read_sheet_number(page, settings):
    """Find the sheet number (e.g. "S2.07") in the title block, bottom-right corner.

    Step by step:
      1. Draw a box over the bottom-right corner (size comes from config.json).
      2. Get only the words inside that box. We never search the whole page,
         because the notes mention lots of other sheets (like "S1.03").
      3. Keep the words that look like a sheet number (S2.07, S3.21A, S2.11-MR ...),
         but never one right after "LEVEL" ("LEVEL B1" in the sheet title isn't a sheet number).
      4. The sheet number is printed BIG, so pick the tallest one.
    """
    box_cfg = settings["title_block_box"]
    page_box = page.rect
    corner = pymupdf.Rect(page_box.x1 - page_box.width * box_cfg["right_fraction"],
                          page_box.y1 - page_box.height * box_cfg["bottom_fraction"],
                          page_box.x1, page_box.y1)

    pattern = re.compile(settings["sheet_number_pattern"])
    not_after = {w.upper() for w in settings.get("sheet_number_not_after", [])}
    # each word = (x0, y0, x1, y1, text, block no, line no, word no).
    # Height = y1 - y0 = how big the text is.
    words = page.get_text("words", clip=corner)
    by_position = {(w[5], w[6], w[7]): w[4] for w in words}

    def word_before(w):
        """The word just before this one on the same line ("" if it's the first)."""
        return by_position.get((w[5], w[6], w[7] - 1), "").upper().rstrip(":")

    matches = [w for w in words if pattern.fullmatch(w[4]) and word_before(w) not in not_after]
    if not matches:
        return ""
    tallest = max(matches, key=lambda w: w[3] - w[1])
    return tallest[4]


# ---------------------------------------------------------------------------
# Annotation colour
# ---------------------------------------------------------------------------

def text_color_from_da(doc, annot):
    """FreeText callouts keep their TEXT colour in the /DA string, e.g. "1 0 0 rg /Helv 12 Tf".
    (Their /C colour is just the white border, so we can't use that.)
    Returns (r, g, b) as numbers 0-1, or None if there's no colour in /DA."""
    kind, da = doc.xref_get_key(annot.xref, "DA")
    if kind == "null":
        return None
    # "r g b rg" = a colour; "x g" = a shade of gray. Use the LAST one in the string.
    rgb = re.findall(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg", da)
    if rgb:
        return tuple(float(n) for n in rgb[-1])
    gray = re.findall(r"([\d.]+)\s+g\b", da)
    if gray:
        g = float(gray[-1])
        return (g, g, g)
    return None


def annotation_color(doc, annot, tolerance):
    """Work out the markup's colour and sort it into RED, GREEN, OTHER or NONE.

    - FreeText (callouts, text boxes): text colour from /DA
    - everything else: the stroke (line) colour /C
    """
    if annot.type[1] == "FreeText":
        rgb = text_color_from_da(doc, annot)
    else:
        rgb = annot.colors.get("stroke")
        rgb = tuple(rgb) if rgb else None

    if not rgb or len(rgb) != 3:
        return "NONE"

    def close_to(target):
        return all(abs(a - b) <= tolerance for a, b in zip(rgb, target))

    if close_to((1, 0, 0)):
        return "RED"
    if close_to((0, 1, 0)):
        return "GREEN"
    return "OTHER"


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

def print_counter(title, counter):
    """Print a Counter as an indented list, biggest first."""
    print(f"    {title}:")
    for name, n in counter.most_common():
        print(f"      {n:>5}  {name}")


def inventory_pdf(pdf_path, settings):
    """Print the inventory for one PDF. Returns the list of sheet numbers found."""
    print("=" * 70)
    print(f"{pdf_path.name}")
    print("=" * 70)
    sheets = []

    with pymupdf.open(pdf_path) as doc:
        print(f"  Pages: {len(doc)}\n")
        # One page at a time (these sheets are huge)
        for page in doc:
            width_in = page.rect.width / POINTS_PER_INCH
            height_in = page.rect.height / POINTS_PER_INCH
            sheet = read_sheet_number(page, settings)
            sheets.append(sheet)

            by_type, by_color, by_subject = Counter(), Counter(), Counter()
            group_children = 0     # parts of a Bluebeam group (/RT /Group)
            for annot in page.annots():
                by_type[annot.type[1]] += 1
                by_color[annotation_color(doc, annot, settings["color_tolerance"])] += 1
                by_subject[annot.info.get("subject") or "(no subject)"] += 1
                kind, rt = doc.xref_get_key(annot.xref, "RT")
                if rt == "/Group":
                    group_children += 1

            total = sum(by_type.values())
            print(f"  Page {page.number + 1}:  sheet {sheet or '??? (not found)'}")
            print(f"    Size: {page.rect.width:.0f} x {page.rect.height:.0f} pt"
                  f"  =  {width_in:.0f}\" x {height_in:.0f}\""
                  f"{'  (rotated ' + str(page.rotation) + ')' if page.rotation else ''}")
            print(f"    Annotations: {total}"
                  + (f"  ({group_children} are parts of a group)" if total else ""))
            if total:
                print_counter("By type", by_type)
                print_counter("By colour", by_color)
                print_counter("By subject", by_subject)
            print()
    return sheets


def main():
    sys.stdout.reconfigure(errors="replace")  # don't crash on odd characters
    settings = load_config()["markupcheck"]

    pdfs = sorted(FIXTURES.glob("*.pdf"))
    if not pdfs:
        sys.exit(f"No PDFs found in {FIXTURES}")

    found = {pdf.name: inventory_pdf(pdf, settings) for pdf in pdfs}

    # Short summary: do both files have the same sheets?
    print("=" * 70)
    print("SHEETS FOUND")
    for name, sheets in found.items():
        print(f"  {name:<20} {', '.join(s or '???' for s in sheets)}")
    all_sets = [set(s) for s in found.values()]
    same = all(s == all_sets[0] for s in all_sets)
    print(f"  Same sheets in every file: {'YES' if same else 'NO - check the list above'}")


if __name__ == "__main__":
    main()
