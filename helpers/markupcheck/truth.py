"""
Markup Check - tools for comparing our results with a truth.csv answer key.
Used by the tests (and later by anyone testing a new sample project).
"""

import csv

# Two boxes count as "the same markup" if they overlap at least this much
# (shared area / combined area: 1.0 = identical, 0 = not touching).
MIN_OVERLAP = 0.5


def load_truth(csv_path):
    """Read truth.csv into a list of dictionaries, with each row's box as numbers."""
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        row["bbox"] = tuple(float(row[k]) for k in ("x0", "y0", "x1", "y1"))
    return rows


def overlap(a, b):
    """How much two boxes overlap: shared area / total area covered (0 to 1)."""
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    shared = ix * iy
    area = lambda r: max(0, r[2] - r[0]) * max(0, r[3] - r[1])
    total = area(a) + area(b) - shared
    return shared / total if total else 0


def match_to_truth(items, truth):
    """Pair each item with one truth row: same sheet, boxes overlapping.
    The best overlaps are paired first, and each row is used only once.
    Returns (pairs [(item, row)], items left over, truth rows left over)."""
    candidates = []
    for i, item in enumerate(items):
        for t, row in enumerate(truth):
            if row["sheet"] == item.sheet:
                score = overlap(item.bbox, row["bbox"])
                if score >= MIN_OVERLAP:
                    candidates.append((score, i, t))
    candidates.sort(reverse=True)

    pairs, used_items, used_rows = [], set(), set()
    for score, i, t in candidates:
        if i not in used_items and t not in used_rows:
            pairs.append((items[i], truth[t]))
            used_items.add(i)
            used_rows.add(t)
    left_items = [it for i, it in enumerate(items) if i not in used_items]
    left_rows = [row for t, row in enumerate(truth) if t not in used_rows]
    return pairs, left_items, left_rows
