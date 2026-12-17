"""
Markup Check - Stage 3b: the check

For every markup item, decide: was the change picked up in the final set?

    A. TEXT (red items with callout text, e.g. "2T", "3T / 3B", "(4) ADDL BANDED TENDONS")
       ONE NEW WORD = ONE MARKUP. We collect every NEW word in the final (a word that wasn't
       at that spot in the original), then hand them out to the markups that need them,
       closest pair first. Each new word can be used only once, so one new "2B" can't
       count for three markups. "3T / 3B" needs one 3T AND one 3B of its own.
         every word gets its own new tag          -> DONE
         a word has no new tag anywhere nearby    -> PARTIAL (some found) or NOT FOUND (none)
         the only problem: the nearest new tag was taken by another markup -> NEEDS REVIEW
    B. DELETE (green)
       - Green Lines / PolyLines: judge the line's own ink first. 60%+ of the ink along the
         traced path gone = DONE. Words near the line are extra evidence only.
       - Other green shapes: words under the shape in the original must be gone in the final.
         No words under it -> 60%+ of the original ink under the shape must be gone.
    C. PIXEL DIFF (red linework, stamps, snapshots)
       Compare pictures of the region at 150 dpi: new ink -> DONE.
       A red Snapshot inside a detail box (a whole new detail): a big share of that detail must be new.

Regions are tried in order: detail box (if any), then 30, 80, 150 pt.
A match only at 150 pt is still DONE, but gets the note "matched wide - confirm".

Statuses: DONE, PARTIAL, NOT FOUND, NEEDS REVIEW, IGNORED.
FLAG: Bluebeam says "Engineering Backchecks Completed" but we say NOT FOUND or PARTIAL.

How to run it (from the project folder, with the .venv active):
    python -m helpers.markupcheck.check
"""

import re
import sys
from collections import Counter
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from helpers.markupcheck.inventory import FIXTURES
from helpers.markupcheck.markups import NONSTANDARD_NOTE, read_markups
from helpers.markupcheck.pages import (measure_alignment, open_clean_original,
                                       pair_sheets, render_gray)
from helpers.markupcheck.regions import find_detail_boxes_both, region_for_item
from helpers.markupcheck.unmarked import find_unmarked
from shared.settings import load_config

FLAG_WHEN = "Engineering Backchecks Completed"
WIDEST = 150   # a match only at this tolerance gets "matched wide - confirm"
REDESIGN_NOTE = "area redesigned - check intent, not just tags"

# Why a markup was IGNORED (the web page counts these, so a run never shows silent zeros)
IGNORED_NO_STATUS = "no Bluebeam status (reference only)"
IGNORED_SHEET = "sheet not matched in the final set"
NO_STATUS_IN_SET_NOTE = "No markup in this set has a Bluebeam status, so every markup was checked."


def ignore_reason(result):
    """Group an IGNORED result's reason into 'no status', 'colour' or 'sheet not matched'."""
    if result.reason == IGNORED_NO_STATUS:
        return "no status"
    if result.reason == IGNORED_SHEET:
        return "sheet not matched"
    return "colour"


@dataclass
class CheckResult:
    item_id: int
    sheet: str
    status: str            # DONE, PARTIAL, NOT FOUND, NEEDS REVIEW, IGNORED
    method: str            # "A text", "B delete", "B line ink", "C pixels", "-" (not checked)
    tolerance: str         # "detail", "30", "80", "150", "shape" or "-"
    reason: str            # short plain-English explanation
    notes: list = field(default_factory=list)
    flag: bool = False     # Bluebeam says fully back-checked, but we can't find it
    count_status: str = "" # method A only: what the older "count went up" rule would say
    changed_share: float = 0.0  # share of the ink in the 150 pt region that changed


# ---------------------------------------------------------------------------
# Geometry helpers (all in pt)
# ---------------------------------------------------------------------------

def point_to_segment(p, a, b):
    """Shortest distance from point p to the straight line piece a-b."""
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0 if length2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / length2))
    cx, cy = ax + t * dx, ay + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


def segments_cross(a, b, c, d):
    """True if line piece a-b crosses line piece c-d."""
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (side(a, b, c) * side(a, b, d) <= 0) and (side(c, d, a) * side(c, d, b) <= 0)


def box_to_segment(box, a, b):
    """Shortest distance from a box (a word) to the line piece a-b. 0 if they touch."""
    x0, y0, x1, y1 = box
    inside = lambda p: x0 <= p[0] <= x1 and y0 <= p[1] <= y1
    if inside(a) or inside(b):
        return 0.0
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    edges = list(zip(corners, corners[1:] + corners[:1]))
    if any(segments_cross(a, b, c, d) for c, d in edges):
        return 0.0
    near = [point_to_segment(c, a, b) for c in corners]
    near += [point_to_segment(p, c, d) for p in (a, b) for c, d in edges]
    return min(near)


def near_path(box, points, reach):
    """True if a box comes within `reach` pt of the path through `points`."""
    return any(box_to_segment(box, a, b) <= reach for a, b in zip(points, points[1:]))


def point_to_box(p, box):
    """Distance from a point to a box (0 if the point is inside it)."""
    dx = max(box[0] - p[0], 0, p[0] - box[2])
    dy = max(box[1] - p[1], 0, p[1] - box[3])
    return (dx * dx + dy * dy) ** 0.5


def inside(p, box):
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


# ---------------------------------------------------------------------------
# Evidence from one sheet: the words and the ink changes
# ---------------------------------------------------------------------------

def tokens_of(text):
    """Normalise text into words: UPPERCASE, letters and numbers only.
    "(4) ADDL banded-tendons" -> ["4", "ADDL", "BANDED", "TENDONS"]"""
    return re.findall(r"[A-Z0-9]+", text.upper())


class SheetEvidence:
    """Everything we need to check one sheet, worked out ONCE per sheet:
        - the words on the clean original and on the final (centre point, tokens, box)
        - the NEW words in the final
        - pictures of NEW ink and REMOVED ink at 150 dpi
    Freed as soon as the sheet is done (these sheets are huge)."""

    def __init__(self, original_page, final_page, settings):
        self.settings = settings
        raw = {"original": original_page.get_text("words"), "final": final_page.get_text("words")}
        self.words = {k: self._words(v) for k, v in raw.items()}
        self.lines = {"original": self._lines(original_page), "final": self._lines(final_page)}
        self.new_tokens = self._find_new_tokens()

        dpi = settings["check_dpi"]
        self.z = dpi / 72                                   # pt -> pixels
        threshold = settings["ink_threshold"]
        ink_o = render_gray(original_page, dpi) < threshold
        ink_f = render_gray(final_page, dpi) < threshold

        # Grow each picture's ink a little, so ink that barely moved isn't "new" or "removed"
        k = 2 * settings["pixel_slack_px"] + 1
        kernel = np.ones((k, k), np.uint8)
        grown_o = cv2.dilate(ink_o.astype(np.uint8), kernel).astype(bool)
        grown_f = cv2.dilate(ink_f.astype(np.uint8), kernel).astype(bool)

        self.new_ink = self._drop_specks(ink_f & ~grown_o)       # in final, not in original
        del grown_o
        # Removed ink before dropping specks: used under a green shape, where we already know
        # exactly where to look (a small deleted tick split by a line that stays is still a delete)
        self.removed_raw = ink_o & ~grown_f
        self.removed_ink = self._drop_specks(self.removed_raw)   # in original, not in final
        del grown_f
        self.original_ink = ink_o
        self.final_ink = ink_f

    @staticmethod
    def _words(raw_words):
        """[(centre x, centre y, [tokens], box)] for every word on the page."""
        out = []
        for x0, y0, x1, y1, text, *_ in raw_words:
            tokens = tokens_of(text)
            if tokens:
                out.append(((x0 + x1) / 2, (y0 + y1) / 2, tokens, (x0, y0, x1, y1)))
        return out

    @staticmethod
    def _lines(page):
        """Whole text lines: [(text, box, direction)].
        direction = PyMuPDF's "dir" (cos, sin) of the line: (1, 0) = normal left-to-right,
        (0, -1) = rotated, reading bottom-to-top. Used to put rotated text in reading order."""
        out = []
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                text = "".join(span["text"] for span in line["spans"]).strip()
                if text:
                    out.append((text, tuple(line["bbox"]), tuple(round(v, 2) for v in line["dir"])))
        return out

    def lines_in(self, which, box):
        """The text lines whose centre is inside a box, in reading order.

        Reading order depends on the text direction. For each line we measure, in the text's
        OWN frame: how far "down the page" it is (across the text) and how far along it starts.
        Normal text: top to bottom, then left to right. Text rotated to read bottom-to-top:
        its "next line" is to the right, so left to right, then bottom to top."""
        found = []
        for text, b, (dx, dy) in self.lines[which]:
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            if not inside((cx, cy), box):
                continue
            across = cx * -dy + cy * dx      # position along the "next line" direction
            along = b[0] * dx + b[1] * dy if dx >= 0 and dy >= 0 else cx * dx + cy * dy
            horizontal = abs(dx) >= abs(dy)
            found.append(((not horizontal, (dx, dy), round(across / 5), along), text))
        found.sort(key=lambda f: f[0])
        return [t for _, t in found]

    def _find_new_tokens(self):
        """Every NEW token in the final: one that wasn't at (almost) the same spot in the
        original. Returns [(token, (x, y))]. A word like "3T/3B" gives two tokens."""
        same = self.settings["new_word_same_place_pt"]
        old_spots = {}
        for cx, cy, tokens, _ in self.words["original"]:
            for t in tokens:
                old_spots.setdefault(t, []).append((cx, cy))
        new = []
        for cx, cy, tokens, _ in self.words["final"]:
            for t in tokens:
                if not any(abs(cx - ox) <= same and abs(cy - oy) <= same
                           for ox, oy in old_spots.get(t, [])):
                    new.append((t, (cx, cy)))
        return new

    def _drop_specks(self, mask):
        """Keep only patches of ink at least min_blob_px pixels big."""
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        keep = stats[:, cv2.CC_STAT_AREA] >= self.settings["min_blob_px"]
        keep[0] = False                          # label 0 = the background
        return keep[labels]

    def count_tokens(self, which, box):
        """How many times each word appears inside a box, on "original" or "final"."""
        counts = Counter()
        for cx, cy, tokens, _ in self.words[which]:
            if inside((cx, cy), box):
                counts.update(tokens)
        return counts

    def pixels(self, mask, box):
        """How many 'on' pixels a mask has inside a box (box in pt)."""
        z = self.z
        x0, y0 = max(0, int(box[0] * z)), max(0, int(box[1] * z))
        x1, y1 = int(box[2] * z) + 1, int(box[3] * z) + 1
        return int(mask[y0:y1, x0:x1].sum())


# ---------------------------------------------------------------------------
# Regions
# ---------------------------------------------------------------------------

TOL_ORDER = ["detail", "30", "80", "150"]


def regions_in_order(region):
    """[(label, box)]: detail box first (if any), then the fallback sizes, smallest first."""
    order = [("detail", region.detail_rect)] if region.uses_detail else []
    order += [(str(tol), box) for tol, box in sorted(region.fallback.items())]
    return order


def first_region_containing(point, region):
    """The first region (in the order we try them) that contains the point, or None."""
    for label, box in regions_in_order(region):
        if inside(point, box):
            return label
    return None


# ---------------------------------------------------------------------------
# Method A: one new word = one markup
# ---------------------------------------------------------------------------

def method_a_count(item, region, ev):
    """The older rule, kept for comparison only: every callout word's COUNT must go up."""
    need = Counter(tokens_of(item.text))
    best_up = 0
    for label, box in regions_in_order(region):
        orig, final = ev.count_tokens("original", box), ev.count_tokens("final", box)
        up = sum(1 for t in need if final[t] - orig[t] >= need[t])
        if up == len(need):
            return "DONE"
        best_up = max(best_up, up)
    return "PARTIAL" if best_up else "NOT FOUND"


def assign_new_words(text_items, regions, ev):
    """Hand out the NEW words in the final to the markups that need them.

    Step by step:
      1. Each markup needs one new token per word in its callout ("3T / 3B" -> 3T and 3B).
      2. List every possible pair (markup needs X, a new X sits inside one of its regions),
         with the distance from the token to the markup's box.
      3. Go through the pairs closest first. A pair is used if that need is still open
         AND that token is still free. Each token is used once.
    Returns {item id: (status, tolerance, reason, notes)}."""
    # 1. the needs: (item id, token, copy number)
    needs = []
    for item in text_items:
        for token, n in Counter(tokens_of(item.text)).items():
            needs += [(item.id, token, k) for k in range(n)]

    # 2. every possible pair
    by_id = {item.id: item for item in text_items}
    pairs = []
    for need_no, (item_id, token, _) in enumerate(needs):
        region = regions[item_id]
        for tok_no, (t, spot) in enumerate(ev.new_tokens):
            if t != token:
                continue
            label = first_region_containing(spot, region)
            if label:
                pairs.append((point_to_box(spot, by_id[item_id].bbox), item_id, need_no, tok_no, label))
    pairs.sort()

    # 3. closest first, each need filled once, each token used once
    filled = {}         # need number -> (token number, region label)
    token_owner = {}    # token number -> item id
    for dist, item_id, need_no, tok_no, label in pairs:
        if need_no not in filled and tok_no not in token_owner:
            filled[need_no] = (tok_no, label)
            token_owner[tok_no] = item_id

    # What each open need COULD have had: tokens in range that someone else took
    could_have = {}     # need number -> [item ids that took its candidate tokens]
    for dist, item_id, need_no, tok_no, label in pairs:
        if need_no not in filled and token_owner.get(tok_no) not in (None, item_id):
            could_have.setdefault(need_no, []).append(token_owner[tok_no])

    # 4. decide each markup's status
    out = {}
    for item in text_items:
        mine = [(n, tok) for n, (iid, tok, _) in enumerate(needs) if iid == item.id]
        got = [tok for n, tok in mine if n in filled]
        taken = {tok: could_have[n] for n, tok in mine if n not in filled and n in could_have}
        missing = [tok for n, tok in mine if n not in filled and n not in could_have]
        labels = [filled[n][1] for n, _ in mine if n in filled]
        tol = max(labels, key=TOL_ORDER.index) if labels else "-"
        notes = []
        taken_note = "; ".join(f"nearest new {tok} already used by "
                               + ", ".join(f"#{o}" for o in dict.fromkeys(owners))
                               for tok, owners in taken.items())

        if not missing and not taken:
            out[item.id] = ("DONE", tol, f"own new tag found for: {' '.join(got)}", notes)
        elif missing:
            # A word with no new tag anywhere nearby is a definite miss
            if taken_note:
                notes.append(taken_note)
            if got:
                out[item.id] = ("PARTIAL", tol, f"found: {' '.join(got)}; no new tag for: "
                                f"{' '.join(missing)}", notes)
            else:
                out[item.id] = ("NOT FOUND", "-", f"no new tag for {' '.join(missing)}, "
                                f"even at {WIDEST} pt", notes)
        else:
            # Every word had a new tag nearby, but another markup took it
            found = f" (own tag found for: {' '.join(got)})" if got else ""
            out[item.id] = ("NEEDS REVIEW", tol if got else "-", taken_note + found, notes)
    return out


# ---------------------------------------------------------------------------
# Methods B and C
# ---------------------------------------------------------------------------

def method_c(item, region, ev):
    """Pixel diff for red items: new ink in the region."""
    s = ev.settings
    if "Snapshot" in item.types and region.uses_detail:
        # A whole new detail pasted in as a Snapshot: judge the whole detail box
        new_px = ev.pixels(ev.new_ink, region.detail_rect)
        share = new_px / max(1, ev.pixels(ev.final_ink, region.detail_rect))
        if share >= s["snapshot_new_ink_share"]:
            return "DONE", "detail", f"new detail: {share:.0%} of the detail's ink is new"
        if new_px >= s["min_ink_change_px"]:
            return "NEEDS REVIEW", "detail", f"only {share:.0%} of the detail's ink is new (expected a whole new detail)"
        return "NOT FOUND", "detail", f"no new detail drawn ({share:.0%} of the ink is new)"

    most = (0, "-")
    for label, box in regions_in_order(region):
        px = ev.pixels(ev.new_ink, box)
        if px >= s["min_ink_change_px"]:
            return "DONE", label, f"{px} px of new ink"
        if px > most[0]:
            most = (px, label)
    if most[0] > 0:
        return "NEEDS REVIEW", most[1], f"only a tiny change: {most[0]} px of new ink (need {s['min_ink_change_px']})"
    return "NOT FOUND", "-", f"no new ink, even at {WIDEST} pt"


def is_line(part):
    """Lines and PolyLines are judged by their path, not their bounding box."""
    return part["type"] in ("Line", "PolyLine") and len(part["points"]) >= 2


def shape_parts(item):
    """The parts of a markup that mark the drawing (everything except callout text)."""
    return [p for p in item.parts if p["type"] != "FreeText"] or \
        [{"type": "Shape", "bbox": item.bbox, "points": []}]


def method_b_words(item, ev):
    """Delete: the words under the green shape(s) must be gone in the final.
      - Lines / PolyLines: words within delete_line_reach_pt of the line itself
      - other shapes: words whose centre is inside the shape's box
    Returns None if there are no words under the shape."""
    s = ev.settings
    pad, reach = s["delete_word_pad_pt"], s["delete_line_reach_pt"]
    parts = shape_parts(item)
    paths = [p["points"] for p in parts if is_line(p)]
    boxes = [(b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad)
             for b in (p["bbox"] for p in parts if not is_line(p))]

    def count(which):
        total = Counter()
        for cx, cy, tokens, word_box in ev.words[which]:
            in_box = any(inside((cx, cy), b) for b in boxes)
            if in_box or any(near_path(word_box, pts, reach) for pts in paths):
                total.update(tokens)
        return total

    under = count("original")
    if not under:
        return None
    final = count("final")
    gone = [t for t in under if final[t] < under[t]]
    detail = ", ".join(f"{t} {under[t]}->{final[t]}" for t in under)
    if len(gone) == len(under):
        return "DONE", "shape", f"deleted: {detail}"
    if gone:
        return "PARTIAL", "shape", f"some words still there: {detail}"
    return "NOT FOUND", "shape", f"words still there: {detail}"


def method_ink_gone(item, ev, what="under the shape"):
    """What share (0-1) of the original ink under the green shape is gone in the final?
    Under = inside a polygon / box, or along a line within delete_line_ink_band_pt
    (a narrower band than the word reach, so a parallel bar next to the line doesn't count)."""
    s = ev.settings
    z, reach = ev.z, s["delete_line_ink_band_pt"]
    parts = shape_parts(item)

    # Work in a small crop around the shape, not the whole sheet
    x0 = max(0, int((item.bbox[0] - reach) * z)); y0 = max(0, int((item.bbox[1] - reach) * z))
    x1 = int((item.bbox[2] + reach) * z) + 2;     y1 = int((item.bbox[3] + reach) * z) + 2
    under = np.zeros((y1 - y0, x1 - x0), np.uint8)      # 1 = "under the shape"
    to_px = lambda pts: np.array([[(x * z) - x0, (y * z) - y0] for x, y in pts], np.int32)
    for p in parts:
        if is_line(p):
            cv2.polylines(under, [to_px(p["points"])], False, 1, max(1, int(2 * reach * z)))
        elif p["type"] == "Polygon" and len(p["points"]) >= 3:
            cv2.fillPoly(under, [to_px(p["points"])], 1)
        else:
            b = p["bbox"]
            cv2.rectangle(under, tuple(to_px([b[:2]])[0]), tuple(to_px([b[2:]])[0]), 1, -1)
    under = under.astype(bool)

    def px(mask):
        crop = mask[y0:y1, x0:x1]
        return int((crop & under[:crop.shape[0], :crop.shape[1]]).sum())

    original_px, gone_px = px(ev.original_ink), px(ev.removed_raw)
    if original_px == 0:
        return "NEEDS REVIEW", "shape", f"no ink {what} to delete"
    share = gone_px / original_px
    detail = f"{share:.0%} of the ink {what} is gone ({gone_px} of {original_px} px)"
    if share >= s["delete_ink_gone_share"]:
        return "DONE", "shape", detail
    if gone_px > 0:
        return "NEEDS REVIEW", "shape", f"only {detail}"
    return "NOT FOUND", "shape", f"none of the ink {what} is gone"


# ---------------------------------------------------------------------------
# Checking one item (everything except method A's word hand-out)
# ---------------------------------------------------------------------------

def skipped_for_no_status(item):
    """No Bluebeam status AND the rest of the set uses statuses -> reference only."""
    return not item.bluebeam_status and item.status_required


def needs_text_check(item):
    return (not skipped_for_no_status(item) and item.intent == "ADD/CHANGE"
            and bool(tokens_of(item.text)))


def check_item(item, region, ev):
    """Run method B or C (or mark IGNORED). Returns (status, method, tolerance, reason, notes)."""
    if skipped_for_no_status(item):
        return "IGNORED", "-", "-", IGNORED_NO_STATUS, []
    if item.intent == "INFO":
        return "IGNORED", "-", "-", f"{item.colour.lower()} colour (info only)", []

    if item.intent == "ADD/CHANGE":     # red, or a text callout in a non-standard colour
        return (*_with_method("C pixels", method_c(item, region, ev)), [])

    # DELETE (green)
    parts = shape_parts(item)
    if all(is_line(p) for p in parts):
        # Lines: the line's own ink decides; nearby words are extra evidence only
        status, tol, reason = method_ink_gone(item, ev, what="along the line")
        words = method_b_words(item, ev)
        notes = [f"words near the line: {words[2]}"] if words else []
        return status, "B line ink", tol, reason, notes
    words = method_b_words(item, ev)
    if words:
        return (*_with_method("B delete", words), [])
    status, tol, reason = method_ink_gone(item, ev)
    return status, "C pixels", tol, "no words under the shape; " + reason, []


def _with_method(method, result):
    status, tol, reason = result
    return status, method, tol, reason


def finish(item, region, status, method, tol, reason, notes, alignment_warning):
    """Apply the low-confidence rules and the FLAG, and build the CheckResult."""
    notes = list(region.notes) + list(notes)
    if NONSTANDARD_NOTE in item.notes:
        notes.insert(0, NONSTANDARD_NOTE)
    if tol == str(WIDEST) and status in ("DONE", "PARTIAL", "NEEDS REVIEW"):
        notes.append("matched wide - confirm")
    if any(n.startswith("spans 2 details") for n in region.notes) and status in ("DONE", "PARTIAL"):
        status = "NEEDS REVIEW"
    if alignment_warning and status in ("DONE", "PARTIAL"):
        status = "NEEDS REVIEW"
        notes.append(alignment_warning)
    result = CheckResult(item.id, item.sheet, status, method, tol, reason, notes)
    result.flag = item.bluebeam_status == FLAG_WHEN and status in ("NOT FOUND", "PARTIAL")
    return result


def check_sheet(sheet_items, orig_page, final_page, settings, alignment_warning="", sheet=""):
    """Check every item on one sheet. Returns ({item id: CheckResult}, UnmarkedResult)."""
    details = find_detail_boxes_both(orig_page, final_page, settings)
    ev = SheetEvidence(orig_page, final_page, settings)
    regions = {i.id: region_for_item(i, details, orig_page.rect, settings) for i in sheet_items}
    results = {}

    # Methods B / C / IGNORED: one item at a time
    text_items = []
    for item in sheet_items:
        if needs_text_check(item):
            text_items.append(item)
            continue
        status, method, tol, reason, notes = check_item(item, regions[item.id], ev)
        results[item.id] = finish(item, regions[item.id], status, method, tol, reason, notes,
                                  alignment_warning)

    # Method A: all text markups on the sheet together (one new word = one markup)
    for item_id, (status, tol, reason, notes) in assign_new_words(text_items, regions, ev).items():
        item = next(i for i in text_items if i.id == item_id)
        region = regions[item_id]
        if any(p["type"] != "FreeText" for p in item.parts):
            # Linework in the group is extra evidence only
            _, ctol, creason = method_c(item, region, ev)
            notes = notes + [f"linework: {creason}" + (f" at {ctol} pt" if ctol.isdigit() else "")]
        res = finish(item, region, status, "A text", tol, reason, notes, alignment_warning)
        res.count_status = method_a_count(item, region, ev)
        results[item_id] = res

    # Redesigned area: lots of the ink around the item changed (notes only, no status change)
    for item in sheet_items:
        res = results[item.id]
        if res.status == "IGNORED":
            continue
        if "Snapshot" in item.types and regions[item.id].uses_detail:
            continue   # a whole new detail: of course the area changed
        res.changed_share = changed_share(regions[item.id].fallback[WIDEST], ev)
        if res.changed_share > settings["redesign_changed_share"]:
            res.notes.append(REDESIGN_NOTE)

    # Changes in the final that no markup asked for
    unmarked = find_unmarked(sheet, final_page, ev, regions, settings)

    del ev   # free the big pictures
    return results, unmarked


def changed_share(box, ev):
    """Share of the ink in a box that changed: (new + removed) / (all ink in either set).
    'All ink in either set' = the original's ink plus the ink that's only in the final."""
    new, removed = ev.pixels(ev.new_ink, box), ev.pixels(ev.removed_ink, box)
    total = ev.pixels(ev.original_ink, box) + new
    return (new + removed) / total if total else 0.0


# ---------------------------------------------------------------------------
# The whole job
# ---------------------------------------------------------------------------

@dataclass
class CheckRun:
    """Everything one Markup Check run found."""
    items: list                                   # MarkupItems
    results: dict                                 # {item id: CheckResult}
    sheet_notes: list                             # warnings about sheets (includes sheet_problems)
    unmarked: dict = field(default_factory=dict)  # {sheet: UnmarkedResult}
    sheet_problems: list = field(default_factory=list)  # sheet numbers missing / twice / not matched
    sheets: list = field(default_factory=list)    # [(sheet, page index in the FINAL set)]


def run_check(markup_pdf, final_pdf, settings=None, progress=print):
    """Check every markup item and find unmarked changes. Returns a CheckRun."""
    settings = settings or load_config()["markupcheck"]
    progress("Reading markups...")
    items = read_markups(markup_pdf, settings)
    run = CheckRun(items=items, results={}, sheet_notes=[])

    original = open_clean_original(markup_pdf)
    final = pymupdf.open(final_pdf)
    try:
        pairing = pair_sheets(original, final, settings)
        run.sheet_problems = pairing.problems + [f"sheet {s} is in the markup set but not in the final set"
                                                 for s in pairing.missing_in_final]
        run.sheet_notes += run.sheet_problems
        if items and not any(i.status_required for i in items):
            run.sheet_notes.append(NO_STATUS_IN_SET_NOTE)

        # Items on sheets that aren't in the final (or with no sheet number) can't be checked
        paired = {sheet for sheet, _, _ in pairing.pairs}
        for item in items:
            if item.sheet not in paired:
                run.results[item.id] = CheckResult(item.id, item.sheet, "IGNORED", "-", "-",
                                                   IGNORED_SHEET)

        for n, (sheet, o_index, f_index) in enumerate(pairing.pairs, start=1):
            progress(f"Checking sheet {n} of {len(pairing.pairs)} ({sheet})...")
            orig_page, final_page = original[o_index], final[f_index]
            align = measure_alignment(orig_page, final_page, settings)
            if align.warning:
                run.sheet_notes.append(f"{sheet}: {align.warning}")
            sheet_items = [i for i in items if i.sheet == sheet]
            results, unmarked = check_sheet(sheet_items, orig_page, final_page, settings,
                                            align.warning, sheet)
            run.results.update(results)
            run.unmarked[sheet] = unmarked
            run.sheets.append((sheet, f_index))
    finally:
        original.close()
        final.close()
    return run


def check_markups(markup_pdf, final_pdf, settings=None, progress=print):
    """Short form used by the tests: returns (items, {item id: CheckResult}, [sheet notes])."""
    run = run_check(markup_pdf, final_pdf, settings, progress)
    return run.items, run.results, run.sheet_notes


def main():
    sys.stdout.reconfigure(errors="replace")
    items, results, sheet_notes = check_markups(FIXTURES / "5R_markups.pdf", FIXTURES / "5R_final.pdf")
    for note in sheet_notes:
        print(f"NOTE: {note}")
    for sheet in dict.fromkeys(i.sheet for i in items):
        counts = Counter(results[i.id].status for i in items if i.sheet == sheet)
        flags = sum(results[i.id].flag for i in items if i.sheet == sheet)
        print(f"{sheet}: {dict(counts)}  flags: {flags}")


if __name__ == "__main__":
    main()
