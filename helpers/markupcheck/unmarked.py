"""
Markup Check - Stage 4: unmarked changes

Finds changes in the final set that NO markup asked for:
    1. Take every patch of new or removed ink (from the pixel diff).
    2. Throw away anything inside an item's 150 pt region (or its detail box): those are
       explained by a markup.
    3. Throw away the sheet border, the title block and the revision block (they change on
       every issue). We find the drawing area from the sheet's long border lines.
    4. Merge patches closer than 50 pt into one area, drop small areas.
    5. For each area: the text LINES added and removed, and its type:
         ADDED (only new ink/text)  REMOVED (only removed)  CHANGED (both)
    6. MOVED: if one area's added text matches another area's removed text (80%+ of the
       words, within 300 pt), the text just moved. The two become one MOVED item.
    7. Keep the 25 largest for clouds; the rest are counted as "+N more areas".
"""

from collections import Counter
from dataclasses import dataclass, field

import cv2
import numpy as np

MERGE_DPI = 18   # low resolution is enough to group patches into areas (4 pt per pixel)


@dataclass
class UnmarkedArea:
    sheet: str
    id: str                 # e.g. "S2.10-U3"
    bbox: tuple             # (x0, y0, x1, y1) in pt
    ink_px: int             # how much ink changed (pixels at check_dpi) = its size
    new_px: int = 0         # ...of which added
    removed_px: int = 0     # ...of which removed
    type: str = ""          # ADDED, REMOVED, CHANGED or MOVED
    lines_added: list = field(default_factory=list)     # text lines, reading order
    lines_removed: list = field(default_factory=list)
    words_added: str = ""   # raw word counts, e.g. "2T, 3B x2" (kept for checking)
    words_removed: str = ""
    clouded: bool = True    # False = beyond the cap, listed only

    @property
    def size_in(self):
        """Width x height in inches."""
        return (self.bbox[2] - self.bbox[0]) / 72, (self.bbox[3] - self.bbox[1]) / 72


@dataclass
class UnmarkedResult:
    sheet: str
    areas: list = field(default_factory=list)   # all areas, largest first
    drawing_area: tuple = None                  # where we looked
    found_frame: bool = False                   # True = border lines found, False = config fallback
    found_before_moved: int = 0                 # how many areas before MOVED pairs were merged

    @property
    def clouded(self):
        return [a for a in self.areas if a.clouded]

    @property
    def more(self):
        return len(self.areas) - len(self.clouded)


# ---------------------------------------------------------------------------
# Where to look
# ---------------------------------------------------------------------------

def find_drawing_area(page, settings):
    """The part of the sheet inside the border and left of the title block.

    The sheet border and the title block's left edge are the sheet's long straight lines:
      - border = the innermost long lines near each edge
      - title block = the right-most long vertical line inside the border
    Returns (box, found). If the lines aren't there, uses the config fallback box."""
    W, H = page.rect.width, page.rect.height
    verticals, horizontals = [], []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] != "l":
                continue
            a, b = item[1], item[2]
            if abs(a.x - b.x) < 0.5 and abs(a.y - b.y) > 0.5 * H:
                verticals.append(a.x)
            elif abs(a.y - b.y) < 0.5 and abs(a.x - b.x) > 0.5 * W:
                horizontals.append(a.y)

    # ignore lines along the very edge of the page
    inner_v = [x for x in verticals if 0.01 * W < x < 0.99 * W]
    inner_h = [y for y in horizontals if 0.01 * H < y < 0.99 * H]
    margin = settings["unmarked_frame_margin_pt"]
    left_side = [x for x in inner_v if x < 0.2 * W]
    right_side = sorted(x for x in inner_v if x > 0.8 * W)
    top_side = [y for y in inner_h if y < 0.2 * H]
    bottom_side = [y for y in inner_h if y > 0.8 * H]
    if left_side and len(right_side) >= 2 and top_side and bottom_side:
        title_block_x = right_side[-2]      # the border is the last line; the title block edge is before it
        box = (max(left_side) + margin, max(top_side) + margin,
               title_block_x - margin, min(bottom_side) - margin)
        return box, True

    f = settings["unmarked_fallback_area"]
    return (f["left"] * W, f["top"] * H, f["right"] * W, f["bottom"] * H), False


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def describe_words(counter):
    """Counter({"2T": 1, "3B": 2}) -> "2T, 3B x2"."""
    return ", ".join(t if n == 1 else f"{t} x{n}" for t, n in sorted(counter.items()))


def tokens(text):
    """Same normalising as the check: UPPERCASE letters and numbers only."""
    from helpers.markupcheck.check import tokens_of
    return tokens_of(text)


def line_changes(original_lines, final_lines):
    """Which lines were added and which removed? A line that appears in both (same words)
    is unchanged. Returns (added, removed), each in reading order."""
    key = lambda line: " ".join(tokens(line))
    old = Counter(key(l) for l in original_lines if key(l))
    new = Counter(key(l) for l in final_lines if key(l))
    added, removed = [], []
    spare_old, spare_new = old - new, new - old      # lines left over on each side
    for line in final_lines:
        if spare_new[key(line)] > 0:
            spare_new[key(line)] -= 1
            added.append(line)
    for line in original_lines:
        if spare_old[key(line)] > 0:
            spare_old[key(line)] -= 1
            removed.append(line)
    return added, removed


def shorten(line, max_chars):
    """Cut a line to max_chars characters, then '...'."""
    line = " ".join(line.split())
    return line if len(line) <= max_chars else line[:max_chars].rstrip() + "..."


def word_bag(lines):
    """All the words in some lines, counted."""
    bag = Counter()
    for line in lines:
        bag.update(tokens(line))
    return bag


def text_match(a_lines, b_lines):
    """Share (0-1) of words two sets of lines have in common: shared / the bigger set."""
    a, b = word_bag(a_lines), word_bag(b_lines)
    bigger = max(sum(a.values()), sum(b.values()))
    return sum((a & b).values()) / bigger if bigger else 0.0


def gap_between(a, b):
    """Edge-to-edge distance between two boxes (0 if they touch or overlap)."""
    dx = max(0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0, max(a[1], b[1]) - min(a[3], b[3]))
    return (dx * dx + dy * dy) ** 0.5


def area_type(area, settings):
    """ADDED / REMOVED / CHANGED, from the text lines and the ink."""
    share = settings["unmarked_type_min_share"]
    has_new = bool(area.lines_added) or area.new_px >= share * area.ink_px
    has_removed = bool(area.lines_removed) or area.removed_px >= share * area.ink_px
    if has_new and has_removed:
        return "CHANGED"
    return "ADDED" if has_new else "REMOVED"


# ---------------------------------------------------------------------------
# Moved text
# ---------------------------------------------------------------------------

def merge_moved(areas, settings):
    """Pair areas where one's ADDED text matches another's REMOVED text (the text moved).
    Best matches are paired first; each area is used once. Each pair becomes one MOVED area."""
    need, reach = settings["moved_text_match_share"], settings["moved_max_distance_pt"]
    pairs = []
    for i, a in enumerate(areas):
        if not a.lines_added:
            continue
        for j, b in enumerate(areas):
            if i == j or not b.lines_removed:
                continue
            if gap_between(a.bbox, b.bbox) > reach:
                continue
            score = text_match(a.lines_added, b.lines_removed)
            if score >= need:
                pairs.append((score, i, j))
    pairs.sort(reverse=True)

    used, merged = set(), []
    for score, i, j in pairs:
        if i in used or j in used:
            continue
        used |= {i, j}
        a, b = areas[i], areas[j]     # a = where the text went, b = where it came from
        box = (min(a.bbox[0], b.bbox[0]), min(a.bbox[1], b.bbox[1]),
               max(a.bbox[2], b.bbox[2]), max(a.bbox[3], b.bbox[3]))
        merged.append(UnmarkedArea(
            sheet=a.sheet, id="", bbox=box, ink_px=a.ink_px + b.ink_px,
            new_px=a.new_px + b.new_px, removed_px=a.removed_px + b.removed_px, type="MOVED",
            lines_added=a.lines_added + b.lines_added, lines_removed=a.lines_removed + b.lines_removed,
            words_added=", ".join(w for w in (a.words_added, b.words_added) if w),
            words_removed=", ".join(w for w in (a.words_removed, b.words_removed) if w)))
    return [a for k, a in enumerate(areas) if k not in used] + merged


# ---------------------------------------------------------------------------
# The main job
# ---------------------------------------------------------------------------

def find_unmarked(sheet, final_page, ev, regions, settings):
    """Find the unmarked-change areas on one sheet.
    ev = the sheet's SheetEvidence (pixel diff + words + lines); regions = {item id: ItemRegion}."""
    z = ev.z
    changed = ev.new_ink | ev.removed_ink      # every patch of changed ink, specks already dropped
    h, w = changed.shape

    # Only look inside the drawing area
    area, found = find_drawing_area(final_page, settings)
    keep = np.zeros_like(changed)
    ax0, ay0, ax1, ay1 = (int(v * z) for v in area)
    keep[max(0, ay0):min(h, ay1), max(0, ax0):min(w, ax1)] = True

    # ...and outside every item's 150 pt region / detail box
    for region in regions.values():
        boxes = [region.fallback[max(region.fallback)]]
        if region.uses_detail:
            boxes.append(region.detail_rect)
        for b in boxes:
            x0, y0, x1, y1 = (int(v * z) for v in b)
            keep[max(0, y0):y1 + 1, max(0, x0):x1 + 1] = False
    unexplained = changed & keep
    del keep, changed

    # Merge nearby patches: shrink to a small picture, grow each patch by half the gap, group
    small = cv2.resize(unexplained.astype(np.uint8) * 255,
                       (int(w * MERGE_DPI / settings["check_dpi"]) + 1,
                        int(h * MERGE_DPI / settings["check_dpi"]) + 1),
                       interpolation=cv2.INTER_AREA) > 0
    grow_px = max(1, int(round(settings["unmarked_merge_gap_pt"] / 2 * MERGE_DPI / 72)))
    grown = cv2.dilate(small.astype(np.uint8), np.ones((2 * grow_px + 1, 2 * grow_px + 1), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(grown, connectivity=8)

    areas = []
    scale = 72 / MERGE_DPI
    max_chars = settings["unmarked_line_max_chars"]
    for label in range(1, n):
        x, y, bw, bh = stats[label][:4]
        # the group's box in pt (taking the growth back off), then tighten to the real ink
        rough = ((x + grow_px) * scale, (y + grow_px) * scale,
                 (x + bw - grow_px) * scale, (y + bh - grow_px) * scale)
        px0, py0 = max(0, int((rough[0] - 4) * z)), max(0, int((rough[1] - 4) * z))
        px1, py1 = min(w, int((rough[2] + 4) * z) + 1), min(h, int((rough[3] + 4) * z) + 1)
        ys, xs = np.nonzero(unexplained[py0:py1, px0:px1])
        if len(xs) < settings["unmarked_min_ink_px"]:
            continue
        bbox = tuple(round(float(v), 1) for v in
                     ((px0 + xs.min()) / z, (py0 + ys.min()) / z,
                      (px0 + xs.max() + 1) / z, (py0 + ys.max() + 1) / z))
        new_px, removed_px = ev.pixels(ev.new_ink, bbox), ev.pixels(ev.removed_ink, bbox)
        # text lookups use the box grown a little, so a line sitting on the edge still counts
        text_box = (bbox[0] - 3, bbox[1] - 3, bbox[2] + 3, bbox[3] + 3)
        orig_words, final_words = ev.count_tokens("original", text_box), ev.count_tokens("final", text_box)
        added, removed = line_changes(ev.lines_in("original", text_box), ev.lines_in("final", text_box))
        a = UnmarkedArea(sheet=sheet, id="", bbox=bbox, ink_px=int(len(xs)),
                         new_px=new_px, removed_px=removed_px,
                         lines_added=[shorten(l, max_chars) for l in added],
                         lines_removed=[shorten(l, max_chars) for l in removed],
                         words_added=describe_words(final_words - orig_words),
                         words_removed=describe_words(orig_words - final_words))
        a.type = area_type(a, settings)
        areas.append(a)

    before_moved = len(areas)
    areas = merge_moved(areas, settings)

    # Largest first; number them; cloud only the first N
    areas.sort(key=lambda a: a.ink_px, reverse=True)
    for i, a in enumerate(areas, start=1):
        a.id = f"{sheet}-U{i}"
        a.clouded = i <= settings["unmarked_max_clouds"]
    return UnmarkedResult(sheet=sheet, areas=areas, drawing_area=area, found_frame=found,
                          found_before_moved=before_moved)
