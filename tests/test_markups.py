"""
Tests for helpers/markupcheck/markups.py, checked against fixtures/markupcheck/truth.csv.

How to run (from the project folder, with the .venv active):
    python -m pytest tests -v
"""

from collections import Counter

import pytest

from helpers.markupcheck.inventory import FIXTURES
from helpers.markupcheck.markups import read_markups
from helpers.markupcheck.truth import load_truth, match_to_truth


# ---------------------------------------------------------------------------
# Shared setup: read the PDF and truth.csv ONCE for all tests
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def items():
    return read_markups(FIXTURES / "5R_markups.pdf")


@pytest.fixture(scope="module")
def truth():
    return load_truth(FIXTURES / "truth.csv")


@pytest.fixture(scope="module")
def matched(items, truth):
    """(pairs, items left over, truth rows left over) - see helpers/markupcheck/truth.py"""
    return match_to_truth(items, truth)


# ---------------------------------------------------------------------------
# The tests
# ---------------------------------------------------------------------------

def test_item_counts(items):
    """194 items: S2.07 = 122, S2.10 = 68, S5.21 = 4."""
    counts = Counter(i.sheet for i in items)
    assert len(items) == 194
    assert counts == {"S2.07": 122, "S2.10": 68, "S5.21": 4}


def test_every_item_matches_a_truth_row(matched):
    """Every item pairs with exactly one truth row (same sheet, overlapping box)."""
    pairs, left_items, left_rows = matched
    problems = [f"our #{i.id} {i.sheet} {i.types} '{i.text}' {tuple(round(v) for v in i.bbox)}: no truth row"
                for i in left_items]
    problems += [f"truth #{r['markup_id']} {r['sheet']} {r['markup_types']} '{r['markup_text']}': no item"
                 for r in left_rows]
    assert not problems, "\n" + "\n".join(problems)
    assert len(pairs) == 194


def test_colour_matches(matched):
    """Our colour (RED / GREEN / OTHER) matches truth.csv's colour column."""
    pairs, _, _ = matched
    wrong = [f"{r['sheet']} truth #{r['markup_id']}: truth {r['color']}, ours {i.colour}"
             for i, r in pairs if i.colour.lower() != r["color"].lower()]
    assert not wrong, "\n" + "\n".join(wrong)


def test_status_matches(matched):
    """Our latest Bluebeam status matches truth.csv's bluebeam_status column."""
    pairs, _, _ = matched
    wrong = [f"{r['sheet']} truth #{r['markup_id']}: truth '{r['bluebeam_status']}', "
             f"ours '{i.bluebeam_status}'"
             for i, r in pairs if i.bluebeam_status != r["bluebeam_status"]]
    assert not wrong, "\n" + "\n".join(wrong)


def test_ten_items_have_no_status_and_they_are_the_ignore_rows(matched):
    """10 items have no status, and those 10 are exactly the IGNORE rows."""
    pairs, _, _ = matched
    no_status = {r["markup_id"] for i, r in pairs if not i.bluebeam_status}
    ignore_rows = {r["markup_id"] for _, r in pairs if r["expected_status"] == "IGNORE"}
    assert len(no_status) == 10
    assert no_status == ignore_rows


def test_status_history_in_this_sample(items):
    """In the 5R sample: 38 items had a status set more than once,
    and for every item the latest status is also the highest (nothing went back)."""
    repeated = [i for i in items
                if max(Counter(s for _, s in i.status_history).values(), default=0) > 1]
    assert len(repeated) == 38
    went_back = [f"#{i.id} {i.sheet}: {i.notes}" for i in items
                 if i.bluebeam_status != i.highest_status]
    assert not went_back, "\n" + "\n".join(went_back)
