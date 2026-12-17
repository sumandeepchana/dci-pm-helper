"""
Markup Check - Stage 3a: pages

Three jobs:
    1. CLEAN ORIGINAL: a copy of the markup set with every annotation removed.
       Why: page.get_text() on the markup set also returns the callout text, which would
       make the "original" look like it already had the change. The clean copy is the
       drawing exactly as it was BEFORE the PM marked it up.
    2. PAIR PAGES by sheet number (never by page order).
    3. ALIGNMENT: check each pair lines up, and warn if the final is shifted.

Nothing is saved to disk. The clean copy lives only in memory.
"""

from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from helpers.markupcheck.inventory import read_sheet_number


# ---------------------------------------------------------------------------
# 1. Clean original
# ---------------------------------------------------------------------------

def open_clean_original(markup_pdf):
    """Open the markup set and strip every annotation from every page (in memory only).

    Setting a page's /Annots list to null detaches all its annotations at once,
    so the page's own drawing and text are all that's left."""
    doc = pymupdf.open(markup_pdf)
    for page in doc:
        doc.xref_set_key(page.xref, "Annots", "null")
    return doc


def render_gray(page, dpi):
    """Draw a page as a grayscale picture (a numpy array, 0 = black, 255 = white).
    annots=False = never draw annotations, even if any are left."""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, annots=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()


# ---------------------------------------------------------------------------
# 2. Pair pages by sheet number
# ---------------------------------------------------------------------------

@dataclass
class SheetPairing:
    """Which page in each PDF holds which sheet."""
    pairs: list = field(default_factory=list)              # [(sheet, original page index, final page index)]
    missing_in_final: list = field(default_factory=list)   # sheets only in the markup set
    missing_in_original: list = field(default_factory=list)  # sheets only in the final set
    problems: list = field(default_factory=list)           # unreadable / repeated sheet numbers


def sheet_numbers(doc, settings):
    """{sheet number: page index} for a whole PDF, plus a list of problems."""
    found, problems = {}, []
    for page in doc:
        sheet = read_sheet_number(page, settings)
        if not sheet:
            problems.append(f"page {page.number + 1}: no sheet number found in the title block")
        elif sheet in found:
            problems.append(f"sheet {sheet} appears twice (pages {found[sheet] + 1} and {page.number + 1})")
        else:
            found[sheet] = page.number
    return found, problems


def pair_sheets(original, final, settings):
    """Match pages of the two PDFs by sheet number."""
    orig_sheets, orig_problems = sheet_numbers(original, settings)
    final_sheets, final_problems = sheet_numbers(final, settings)
    result = SheetPairing(problems=[f"markup set {p}" for p in orig_problems] +
                                   [f"final set {p}" for p in final_problems])
    for sheet, o_index in orig_sheets.items():
        if sheet in final_sheets:
            result.pairs.append((sheet, o_index, final_sheets[sheet]))
        else:
            result.missing_in_final.append(sheet)
    result.missing_in_original = [s for s in final_sheets if s not in orig_sheets]
    return result


# ---------------------------------------------------------------------------
# 3. Alignment
# ---------------------------------------------------------------------------

@dataclass
class Alignment:
    dx: float          # how far the final is shifted right (pt) compared with the original
    dy: float          # how far the final is shifted down (pt)
    confidence: float  # 0-1: how sure the measurement is (higher = clearer match)
    size_match: bool   # same page size?
    warning: str       # "" if all good


def measure_alignment(orig_page, final_page, settings):
    """Compare low-res pictures of the two pages and measure how far apart they are.

    How: "phase correlation" slides one picture over the other and finds the shift
    where they match best. It still works when some linework changed, because most
    of the sheet (grids, title block, notes) is the same."""
    dpi = settings["alignment_dpi"]
    size_match = (abs(orig_page.rect.width - final_page.rect.width) < 1 and
                  abs(orig_page.rect.height - final_page.rect.height) < 1)
    if not size_match:
        return Alignment(0, 0, 0, False,
                         f"different sheet sizes: {orig_page.rect.width:.0f}x{orig_page.rect.height:.0f}"
                         f" vs {final_page.rect.width:.0f}x{final_page.rect.height:.0f} pt")

    a = render_gray(orig_page, dpi).astype(np.float32)
    b = render_gray(final_page, dpi).astype(np.float32)
    # invert so ink = bright (the method looks for matching bright patterns)
    (shift_x, shift_y), confidence = cv2.phaseCorrelate(255 - a, 255 - b)
    points_per_pixel = 72 / dpi
    dx, dy = shift_x * points_per_pixel, shift_y * points_per_pixel

    warning = ""
    limit = settings["alignment_warn_pt"]
    if max(abs(dx), abs(dy)) > limit:
        warning = f"final set is shifted {dx:+.1f}, {dy:+.1f} pt (more than {limit} pt)"
    return Alignment(round(dx, 2), round(dy, 2), round(confidence, 3), True, warning)
