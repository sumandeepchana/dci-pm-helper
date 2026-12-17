"""
Markup Check - Stage 3a debug: see the regions on each sheet

For every sheet it:
    - pairs the markup set and final set by sheet number and measures the alignment
    - finds the detail boxes and gives every markup item its check region
    - saves debug/<sheet>_regions.png:
        clean original, faded       (the drawing before the markups)
        markups outlined            red / green / purple (other colour), with the item id
        detail boxes                thick blue (used) or thin light blue (too big, not used)
        30 pt and 150 pt regions    thin orange (only for items NOT using a detail box)
    - prints a summary

How to run it (from the project folder, with the .venv active):
    python -m helpers.markupcheck.debug_regions
"""

import sys
from collections import Counter

import cv2
import numpy as np
import pymupdf

from helpers.markupcheck.inventory import FIXTURES
from helpers.markupcheck.markups import read_markups
from helpers.markupcheck.pages import (measure_alignment, open_clean_original,
                                       pair_sheets, render_gray)
from helpers.markupcheck.regions import find_detail_boxes_both, region_for_item
from shared.settings import PROJECT_FOLDER, load_config

DEBUG_FOLDER = PROJECT_FOLDER / "debug"

# Colours for OpenCV are (blue, green, red)
BLUE, LIGHT_BLUE, ORANGE = (200, 80, 0), (235, 190, 150), (0, 140, 255)
MARKUP_COLOURS = {"RED": (0, 0, 220), "GREEN": (0, 160, 0)}
OTHER_COLOUR = (160, 0, 160)


def draw_box(img, box, z, colour, thickness):
    """Draw a rectangle given in PDF points onto the picture."""
    x0, y0, x1, y1 = (int(round(v * z)) for v in box)
    cv2.rectangle(img, (x0, y0), (x1, y1), colour, thickness)


def label(img, text, box, z, colour, scale=0.5):
    """Write a small label just above a box."""
    x, y = int(box[0] * z), max(12, int(box[1] * z) - 4)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, colour, 1, cv2.LINE_AA)


def save_debug_png(sheet, clean_page, items, details, regions, settings):
    """Draw one sheet's picture and save it to debug/."""
    dpi = settings["debug_dpi"]
    z = dpi / 72
    gray = render_gray(clean_page, dpi)
    faded = (gray * 0.35 + 255 * 0.65).astype(np.uint8)       # light gray drawing
    img = cv2.cvtColor(faded, cv2.COLOR_GRAY2BGR)

    for d in details:
        if d.used:
            draw_box(img, d.rect, z, BLUE, 3)
            label(img, f"DETAIL {d.number}", d.rect, z, BLUE, 0.7)
        else:
            draw_box(img, d.rect, z, LIGHT_BLUE, 1)
            label(img, f"detail {d.number}: too big, not used", d.rect, z, LIGHT_BLUE, 0.6)

    for item in items:
        region = regions[item.id]
        if not region.uses_detail:
            for tol in (30, 150):
                if tol in region.fallback:
                    draw_box(img, region.fallback[tol], z, ORANGE, 1)
        colour = MARKUP_COLOURS.get(item.colour, OTHER_COLOUR)
        draw_box(img, item.bbox, z, colour, 2)
        label(img, f"#{item.id}", item.bbox, z, colour, 0.4)

    DEBUG_FOLDER.mkdir(exist_ok=True)
    out = DEBUG_FOLDER / f"{sheet}_regions.png"
    cv2.imwrite(str(out), img)
    return out


def main():
    sys.stdout.reconfigure(errors="replace")
    settings = load_config()["markupcheck"]
    markup_pdf, final_pdf = FIXTURES / "5R_markups.pdf", FIXTURES / "5R_final.pdf"

    items = read_markups(markup_pdf, settings)
    original = open_clean_original(markup_pdf)
    final = pymupdf.open(final_pdf)
    with_annots = pymupdf.open(markup_pdf)   # only used for the text-leak check

    pairing = pair_sheets(original, final, settings)
    for problem in pairing.problems:
        print(f"PROBLEM: {problem}")
    for sheet in pairing.missing_in_final:
        print(f"WARNING: sheet {sheet} is in the markup set but not in the final set")
    for sheet in pairing.missing_in_original:
        print(f"NOTE: sheet {sheet} is in the final set but not in the markup set")

    print(f"{'Sheet':<7}{'Offset dx, dy (pt)':<22}{'Confidence':<12}{'Detail boxes':<22}"
          f"{'Items: detail / fallback':<26}{'Text leak check'}")
    totals = Counter()
    for sheet, o_index, f_index in pairing.pairs:          # one sheet at a time
        clean_page, final_page = original[o_index], final[f_index]

        align = measure_alignment(clean_page, final_page, settings)
        details = find_detail_boxes_both(clean_page, final_page, settings)
        sheet_items = [i for i in items if i.sheet == sheet]
        regions = {i.id: region_for_item(i, details, clean_page.rect, settings) for i in sheet_items}

        used = sum(d.used for d in details)
        n_detail = sum(r.uses_detail for r in regions.values())
        n_fallback = len(regions) - n_detail
        totals.update(detail=n_detail, fallback=n_fallback)

        # Text leak check: the markup set's text includes the callouts, the clean copy shouldn't
        words_marked = len(with_annots[o_index].get_text("words"))
        words_clean = len(clean_page.get_text("words"))

        print(f"{sheet:<7}{f'{align.dx:+.2f}, {align.dy:+.2f}':<22}{align.confidence:<12}"
              f"{f'{used} used, {len(details) - used} too big':<22}"
              f"{f'{n_detail} / {n_fallback}':<26}"
              f"{words_marked - words_clean} callout words removed")
        if align.warning:
            print(f"   WARNING: {align.warning}")
        for d in details:
            status = "used" if d.used else d.reason
            print(f"   detail {d.number:<3} {d.sheet_fraction:6.1%}  on {d.source:<9} {status:<40} {d.title[:40]}")
        for r in regions.values():
            for note in r.notes:
                print(f"   item #{r.item_id}: {note}")

        out = save_debug_png(sheet, clean_page, sheet_items, details, regions, settings)
        print(f"   picture: {out}")

    print(f"\nAll sheets: {totals['detail']} items use a detail box, "
          f"{totals['fallback']} use the fallback (30/80/150 pt)")


if __name__ == "__main__":
    main()
