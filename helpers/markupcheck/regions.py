"""
Markup Check - Stage 3a: check regions

Every markup item gets a CHECK REGION: the part of the sheet where we'll look for the change.

    1. DETAIL BOX: if the markup sits inside a detail (e.g. "7 TYPICAL BEAM AND GIRDER
       INTERSECTION"), the region is the whole detail. Revit may move the text anywhere
       inside the detail, and that still counts.
    2. FALLBACK: otherwise, the markup's own box grown by 30, 80 and 150 pt.
       We keep all three. Stage 3b tries them in order.

How we find a detail on the sheet (Revit sheets have no box drawn around details):
    - The detail NUMBER sits in a bubble and is printed big (e.g. "7").
    - A thick TITLE LINE runs from the bubble to the right, about as wide as the detail.
    - "SCALE: ..." is written just under that line.
    - The detail drawing is ABOVE its title line, up to the next title row above it.
    - We shrink that area to the ink that's actually there.
    - Big areas (over 15% of the sheet, see config.json) are plan views, not details.
"""

import re
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from helpers.markupcheck.pages import render_gray

INK_DPI = 18  # low resolution is enough to find where the ink is (4 pt per pixel)


@dataclass
class DetailBox:
    number: str          # the number in the bubble, e.g. "7"
    title: str           # e.g. "TYPICAL BEAM AND GIRDER INTERSECTION"
    rect: tuple          # (x0, y0, x1, y1) in pt
    sheet_fraction: float  # share of the sheet it covers (0-1)
    used: bool           # True = small enough to be a detail region
    reason: str = ""     # why it's not used, if not
    source: str = ""     # found on the "final", the "original", or "both"


@dataclass
class ItemRegion:
    item_id: int
    detail_number: str = ""                       # "" = no detail box used
    detail_rect: tuple = None                     # the detail box, if used
    fallback: dict = field(default_factory=dict)  # {30: rect, 80: rect, 150: rect}
    notes: list = field(default_factory=list)     # e.g. "spans 2 details"

    @property
    def uses_detail(self):
        return self.detail_rect is not None


# ---------------------------------------------------------------------------
# Finding detail titles
# ---------------------------------------------------------------------------

def horizontal_title_lines(page, settings):
    """Every thick, long, horizontal line on the page: (x0, x1, y)."""
    min_length = settings["detail_title_line_min_length"]
    min_width = settings["detail_title_line_min_width"]
    lines = []
    for drawing in page.get_drawings():
        if (drawing.get("width") or 0) < min_width:
            continue
        for item in drawing["items"]:
            if item[0] != "l":          # "l" = a straight line from item[1] to item[2]
                continue
            a, b = item[1], item[2]
            if abs(a.y - b.y) < 0.5 and abs(a.x - b.x) >= min_length:
                lines.append((min(a.x, b.x), max(a.x, b.x), a.y))
    return lines


def find_detail_titles(page, settings):
    """Find each detail's bubble number, title line, title text and where its title row ends.

    A word counts as a detail number only if ALL of these are true:
      - it's a number (like 7 or 12), printed big
      - nothing is written right before it (so "LEVEL 11" in the sheet title doesn't count)
      - a thick title line starts just to its right
      - "SCALE" is written just under that line
    Column grid bubbles (6, 7, 8 ...) fail the title-line and SCALE tests."""
    words = page.get_text("words")   # (x0, y0, x1, y1, text, ...)
    lines = horizontal_title_lines(page, settings)
    min_height = settings["detail_bubble_min_height"]
    titles = []

    for w in words:
        x0, y0, x1, y1, text = w[:5]
        height = y1 - y0
        if not re.fullmatch(r"\d{1,3}[A-Z]?", text) or height < min_height:
            continue
        # nothing written just before it on the same line
        if any(o is not w and o[2] <= x0 and x0 - o[2] < 30 and o[1] < y1 and o[3] > y0
               for o in words):
            continue
        # a title line starting just right of the bubble, at about the same height
        middle = (y0 + y1) / 2
        near = [ln for ln in lines
                if x1 - 5 <= ln[0] <= x1 + 40 and abs(ln[2] - middle) <= height]
        if not near:
            continue
        line = max(near, key=lambda ln: ln[1] - ln[0])   # the longest one
        # "SCALE" just under the line
        scale = [o for o in words if o[4].upper().startswith("SCALE")
                 and 0 <= o[1] - line[2] <= 40 and line[0] - 10 <= o[0] <= line[1]]
        if not scale:
            continue
        # title words: above the line, between its two ends
        title_words = sorted((o for o in words if line[0] <= o[0] <= line[1]
                              and y0 - 15 <= o[1] and o[3] <= line[2] + 2), key=lambda o: o[0])
        titles.append({
            "number": text,
            "title": " ".join(o[4] for o in title_words),
            "x0": x0, "x1": line[1],                       # left = bubble, right = end of line
            "top": y0,                                     # top of the title row
            "bottom": max(y1, max(o[3] for o in scale)),   # bottom of the title row
        })
    return titles


def ink_mask(page, settings):
    """Low-res picture of where the ink is (1 = ink), with the sheet border
    and title block frame (very long lines) removed."""
    gray = render_gray(page, INK_DPI)
    ink = (gray < settings["ink_threshold"]).astype(np.uint8)
    h, w = ink.shape
    frac = settings["long_line_fraction"]
    long_h = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, int(w * frac)), np.uint8))
    long_v = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((int(h * frac), 1), np.uint8))
    return ink & (1 - (long_h | long_v))


def find_detail_boxes(page, settings):
    """Find every detail box on a page. Returns a list of DetailBox (used or not)."""
    titles = find_detail_titles(page, settings)
    if not titles:
        return []
    mask = ink_mask(page, settings)
    z = INK_DPI / 72                 # pt -> pixels in the mask
    pad = settings["detail_padding_pt"]
    page_area = page.rect.width * page.rect.height
    boxes = []

    for t in titles:
        # The detail is above its title row. Its top is the bottom of the nearest
        # title row above it that overlaps it left-to-right (or the top of the sheet).
        # (+ pad, so this box starts just below the other title row's padded box)
        above = [o["bottom"] + pad for o in titles if o is not t and o["bottom"] < t["top"]
                 and o["x0"] < t["x1"] and o["x1"] > t["x0"]]
        cell = (t["x0"] - pad, max(above, default=0), t["x1"] + pad, t["bottom"] + pad)

        # Shrink the area to the ink inside it
        cx0, cy0 = max(0, int(cell[0] * z)), max(0, int(cell[1] * z))
        cx1, cy1 = int(cell[2] * z) + 1, int(cell[3] * z) + 1
        ys, xs = np.nonzero(mask[cy0:cy1, cx0:cx1])
        if len(xs):
            rect = (max(cell[0], (cx0 + xs.min()) / z - pad), max(cell[1], (cy0 + ys.min()) / z - pad),
                    min(cell[2], (cx0 + xs.max() + 1) / z + pad), min(cell[3], (cy0 + ys.max() + 1) / z + pad))
        else:
            rect = cell

        fraction = (rect[2] - rect[0]) * (rect[3] - rect[1]) / page_area
        too_big = fraction >= settings["detail_max_sheet_fraction"]
        boxes.append(DetailBox(
            number=t["number"], title=t["title"], rect=tuple(round(v, 1) for v in rect),
            sheet_fraction=round(fraction, 4), used=not too_big,
            reason=f"too big ({fraction:.0%} of the sheet) - treated as a plan" if too_big else ""))
    return boxes


def find_detail_boxes_both(original_page, final_page, settings):
    """Find detail boxes on BOTH the clean original and the final, and combine them.

    Why both: a markup can ask for a whole NEW detail (a red Snapshot), which only exists
    in the final. And a green markup can delete a detail, which only exists in the original.
    When a detail is on both sheets, the final's box is kept (that's where we look for changes)."""
    final_boxes = find_detail_boxes(final_page, settings)
    original_boxes = find_detail_boxes(original_page, settings)
    for box in final_boxes:
        box.source = "final"
    combined = list(final_boxes)
    for box in original_boxes:
        twin = [f for f in final_boxes if f.number == box.number and overlap_area(f.rect, box.rect) > 0]
        if twin:
            twin[0].source = "both"
        else:
            box.source = "original"
            combined.append(box)
    return combined


# ---------------------------------------------------------------------------
# Giving each markup item its region
# ---------------------------------------------------------------------------

def overlap_area(a, b):
    """Area (pt²) where two boxes overlap. 0 if they don't."""
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def share_inside(item_box, detail_box):
    """What share (0-1) of the item's box is inside the detail box.
    A thin line has almost no area, so every box is treated as at least 1 pt thick."""
    x0, y0, x1, y1 = item_box
    if x1 - x0 < 1:
        x0, x1 = x0 - 0.5, x0 + 0.5
    if y1 - y0 < 1:
        y0, y1 = y0 - 0.5, y0 + 0.5
    box = (x0, y0, x1, y1)
    return overlap_area(box, detail_box) / ((x1 - x0) * (y1 - y0))


def grow(box, amount, page_rect):
    """The box grown by `amount` pt on every side, kept inside the page."""
    return (max(page_rect.x0, box[0] - amount), max(page_rect.y0, box[1] - amount),
            min(page_rect.x1, box[2] + amount), min(page_rect.y1, box[3] + amount))


def region_for_item(item, detail_boxes, page_rect, settings):
    """Work out one item's check region."""
    region = ItemRegion(item_id=item.id)
    # always keep the three fallback regions (Stage 3b may need them)
    region.fallback = {t: grow(item.bbox, t, page_rect) for t in settings["region_tolerances_pt"]}

    # How much of the item sits in each (usable) detail box
    shares = [(share_inside(item.bbox, d.rect), d) for d in detail_boxes if d.used]
    touching = [(s, d) for s, d in shares if s >= settings["detail_touch_share"]]

    if len(touching) >= 2:
        # Clearly in two details at once: we can't pick one, so use the fallback
        region.notes.append("spans 2 details: " + ", ".join(d.number for _, d in touching))
    elif touching and touching[0][0] >= settings["detail_inside_share"]:
        region.detail_number, region.detail_rect = touching[0][1].number, touching[0][1].rect
    return region
