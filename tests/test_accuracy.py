"""
Accuracy test: run the full Markup Check on the 5R sample and compare with truth.csv.

Every item is scored as one of:
    CORRECT     our status matches truth
    REVIEW      we said NEEDS REVIEW: the PM looks. Not counted as wrong.
    FALSE DONE  we said DONE, truth says CHECK (or IGNORE). The worst error: must be 0.
    FALSE MISS  we said NOT FOUND / PARTIAL, truth says DONE
    OTHER       anything else (e.g. an IGNORE row we didn't ignore)

truth.csv expected_status can be DONE, CHECK, IGNORE or REVIEW
(REVIEW = the PM must look; our NEEDS REVIEW is CORRECT for it).

Pass rule:
    - FALSE DONE = 0
    - CORRECT + REVIEW >= 95% of the DONE rows
    - REVIEW <= 5 items (not counting rows truth.csv expects as REVIEW)
    - FLAGs = exactly the 3 CHECK rows
    - IGNORE rows come out IGNORED

Prints (and saves to debug/accuracy_report.txt) the tables, the flags, the REVIEW list,
and the items the one-word-one-markup rule changed.

How to run (from the project folder, with the .venv active):
    python -m pytest tests/test_accuracy.py -s      (-s shows the printed report)
"""

from collections import Counter

import pytest

from helpers.markupcheck.check import check_markups
from helpers.markupcheck.inventory import FIXTURES
from helpers.markupcheck.truth import load_truth, match_to_truth
from shared.settings import PROJECT_FOLDER

OUR_STATUSES = ["DONE", "PARTIAL", "NOT FOUND", "NEEDS REVIEW", "IGNORED"]
SCORES = ["CORRECT", "REVIEW", "FALSE DONE", "FALSE MISS", "OTHER"]
TOLERANCES = ["detail", "30", "80", "150", "shape"]
# What counts as "right" for each expected_status in truth.csv
RIGHT = {"DONE": {"DONE"}, "CHECK": {"NOT FOUND", "PARTIAL"}, "IGNORE": {"IGNORED"},
         "REVIEW": {"NEEDS REVIEW"}}
EXPECTED = ["DONE", "CHECK", "REVIEW", "IGNORE"]
DONE_TARGET = 0.95
MAX_REVIEW = 5


def score(expected, ours):
    """Sort one item into CORRECT / REVIEW / FALSE DONE / FALSE MISS / OTHER."""
    if ours in RIGHT[expected]:
        return "CORRECT"
    if ours == "NEEDS REVIEW":
        return "REVIEW"
    if ours == "DONE" and expected in ("CHECK", "IGNORE"):
        return "FALSE DONE"
    if expected == "DONE" and ours in ("NOT FOUND", "PARTIAL"):
        return "FALSE MISS"
    return "OTHER"


@pytest.fixture(scope="module")
def run():
    """Run the whole check ONCE and pair every item with its truth row.
    Returns a list of (item, truth row, result, score), sorted by sheet and truth id."""
    items, results, sheet_notes = check_markups(
        FIXTURES / "5R_markups.pdf", FIXTURES / "5R_final.pdf", progress=lambda msg: None)
    pairs, left_items, left_rows = match_to_truth(items, load_truth(FIXTURES / "truth.csv"))
    assert not left_items and not left_rows, "items and truth rows didn't pair up - run test_markups first"
    rows = [(item, row, results[item.id], score(row["expected_status"], results[item.id].status))
            for item, row in pairs]
    rows.sort(key=lambda r: (r[0].sheet, int(r[1]["markup_id"])))
    return rows, sheet_notes


def build_report(rows, sheet_notes):
    """Write the whole report as text."""
    out, w = [], 13
    sheets = sorted({r[0].sheet for r in rows})
    tid = lambda item_id: next(r[1]["markup_id"] for r in rows if r[0].id == item_id)

    out.append("=" * 100)
    out.append("MARKUP CHECK ACCURACY  (5R sample vs truth.csv)")
    out.append("=" * 100)
    for note in sheet_notes:
        out.append(f"NOTE: {note}")

    # 1. Scores per sheet
    out.append("\nSCORES")
    out.append(f"  {'sheet':<8}" + "".join(f"{s:>{w}}" for s in SCORES))
    for sheet in sheets + ["ALL"]:
        counts = Counter(r[3] for r in rows if sheet == "ALL" or r[0].sheet == sheet)
        out.append(f"  {sheet:<8}" + "".join(f"{counts[s]:>{w}}" for s in SCORES))
    done_rows = [r for r in rows if r[1]["expected_status"] == "DONE"]
    ok = sum(r[3] in ("CORRECT", "REVIEW") for r in done_rows)
    out.append(f"  DONE rows found or sent to review: {ok}/{len(done_rows)} = {ok / len(done_rows):.1%}"
               f"  (target {DONE_TARGET:.0%})")

    # 2. Expected vs ours
    for sheet in sheets + ["ALL"]:
        mine = [r for r in rows if sheet == "ALL" or r[0].sheet == sheet]
        out.append(f"\n{sheet}  ({len(mine)} items)")
        out.append(f"  {'expected':<10}" + "".join(f"{s:>{w + 1}}" for s in OUR_STATUSES))
        for expected in EXPECTED:
            group = [r for r in mine if r[1]["expected_status"] == expected]
            if group:
                counts = Counter(r[2].status for r in group)
                out.append(f"  {expected:<10}" + "".join(f"{counts[s]:>{w + 1}}" for s in OUR_STATUSES))

    # 3. Where the match was found
    out.append("\nWHERE THE MATCH WAS FOUND  (items we called DONE or PARTIAL)")
    out.append(f"  {'sheet':<8}" + "".join(f"{t:>10}" for t in TOLERANCES) + f"{'matched wide':>16}")
    for sheet in sheets + ["ALL"]:
        found = [r[2] for r in rows if (sheet == "ALL" or r[0].sheet == sheet)
                 and r[2].status in ("DONE", "PARTIAL")]
        counts = Counter(res.tolerance for res in found)
        wide = sum("matched wide - confirm" in res.notes for res in found)
        out.append(f"  {sheet:<8}" + "".join(f"{counts[t]:>10}" for t in TOLERANCES) + f"{wide:>16}")
    methods = Counter(r[2].method for r in rows if r[2].method != "-")
    out.append("  methods used: " + ", ".join(f"{m}: {n}" for m, n in sorted(methods.items())))

    # 4. Flags
    flags = [r for r in rows if r[2].flag]
    out.append(f"\nFLAGS ({len(flags)})")
    for item, row, res, sc in flags:
        out.append(f"  {item.sheet} #{row['markup_id']} '{row['markup_text']}': {res.status} "
                   f"(truth: {row['expected_status']}) - {res.reason}")

    # 5. REVIEW list
    review = [r for r in rows if r[2].status == "NEEDS REVIEW"]
    out.append(f"\nNEEDS REVIEW ({len(review)})")
    for item, row, res, sc in review:
        out.append(f"  {item.sheet} #{row['markup_id']} {row['markup_types']} '{row['markup_text']}' "
                   f"(truth: {row['expected_status']}) [{res.method}, tol {res.tolerance}]")
        out.append(f"      reason: {res.reason}")

    # 5b. Redesigned areas
    redesigned = [r for r in rows if "area redesigned - check intent, not just tags" in r[2].notes]
    out.append(f"\nAREA REDESIGNED ({len(redesigned)})  (over the share in config.json changed within 150 pt)")
    for item, row, res, sc in redesigned:
        out.append(f"  {item.sheet} #{row['markup_id']} {row['markup_types']} '{row['markup_text']}': "
                   f"{res.changed_share:.0%} changed, ours {res.status} (truth: {row['expected_status']})")

    # 6. Wrong ones
    wrong = [r for r in rows if r[3] in ("FALSE DONE", "FALSE MISS", "OTHER")]
    out.append(f"\nWRONG ({len(wrong)})")
    for item, row, res, sc in wrong:
        out.append(f"  {sc}: {item.sheet} #{row['markup_id']} {row['markup_types']} '{row['markup_text']}': "
                   f"expected {row['expected_status']}, ours {res.status} [{res.method}, tol {res.tolerance}]")
        out.append(f"      reason: {res.reason}")
        for note in res.notes:
            out.append(f"      note: {note}")

    # 7. What the one-word-one-markup rule changed (vs the old "count went up" rule)
    changed = [r for r in rows if r[2].count_status and r[2].count_status != r[2].status]
    out.append(f"\nCHANGED BY ONE-WORD-ONE-MARKUP ({len(changed)})")
    for item, row, res, sc in changed:
        out.append(f"  {item.sheet} #{row['markup_id']} '{row['markup_text']}': {res.count_status} -> "
                   f"{res.status} (truth: {row['expected_status']}) - {res.reason}")
    return "\n".join(out)


def test_print_report(run):
    """Print the report and save it to debug/accuracy_report.txt (always passes)."""
    rows, sheet_notes = run
    report = build_report(rows, sheet_notes)
    print("\n" + report)
    folder = PROJECT_FOLDER / "debug"
    folder.mkdir(exist_ok=True)
    (folder / "accuracy_report.txt").write_text(report, encoding="utf-8")


def test_no_false_done(run):
    rows, _ = run
    bad = [f"{r[0].sheet} #{r[1]['markup_id']}" for r in rows if r[3] == "FALSE DONE"]
    assert not bad, f"FALSE DONE: {bad}"


def test_done_rows_correct_or_review_95_percent(run):
    rows, _ = run
    done_rows = [r for r in rows if r[1]["expected_status"] == "DONE"]
    ok = sum(r[3] in ("CORRECT", "REVIEW") for r in done_rows)
    assert ok / len(done_rows) >= DONE_TARGET, f"only {ok}/{len(done_rows)}"


def test_review_at_most_5(run):
    """At most 5 NEEDS REVIEW items, not counting rows truth.csv already expects as REVIEW."""
    rows, _ = run
    review = [f"{r[0].sheet} #{r[1]['markup_id']}" for r in rows
              if r[2].status == "NEEDS REVIEW" and r[1]["expected_status"] != "REVIEW"]
    assert len(review) <= MAX_REVIEW, f"{len(review)} items need review: {review}"


def test_flags_are_exactly_the_check_rows(run):
    rows, _ = run
    flagged = {r[1]["markup_id"] for r in rows if r[2].flag}
    check_rows = {r[1]["markup_id"] for r in rows if r[1]["expected_status"] == "CHECK"}
    assert flagged == check_rows, f"flagged {sorted(flagged)}, CHECK rows {sorted(check_rows)}"


def test_ignore_rows_ignored(run):
    rows, _ = run
    bad = [f"#{r[1]['markup_id']}: {r[2].status}" for r in rows
           if r[1]["expected_status"] == "IGNORE" and r[2].status != "IGNORED"]
    assert not bad, bad
