"""
Small College Street set: 2 sheets (S2.11-MR, S2.12-MR), two "4T" callouts on S2.12-MR.
(The main College fixture is the 3-sheet pair in fixtures/markupcheck/college/ - its tests
come after the PM fills in pm_says in college/truth.csv.)

Files (real DCI drawings - kept on DCI machines, not on GitHub):
    fixtures/markupcheck/college_small/college_markups.pdf
    fixtures/markupcheck/college_small/college_final.pdf
The whole file is SKIPPED unless the college_small folder exists.

How to run (from the project folder):
    .venv\\Scripts\\python -m pytest tests/test_college_small.py -v
"""

import pymupdf
import pytest

from helpers.markupcheck.check import run_check
from helpers.markupcheck.inventory import FIXTURES, read_sheet_number
from shared.settings import load_config

SMALL = FIXTURES / "college_small"
if not SMALL.is_dir():
    pytest.skip("fixtures/markupcheck/college_small/ isn't there", allow_module_level=True)

MARKUPS = SMALL / "college_markups.pdf"
FINAL = SMALL / "college_final.pdf"
SETTINGS = load_config()["markupcheck"]
EXPECTED_SHEETS = ["S2.11-MR", "S2.12-MR"]


def sheets_of(path):
    with pymupdf.open(path) as doc:
        return [read_sheet_number(page, SETTINGS) for page in doc]


def test_final_set_sheet_numbers():
    """The suffix (-MR) is part of the sheet number, and 'LEVEL B1' in the title is not."""
    assert sheets_of(FINAL) == EXPECTED_SHEETS


def test_markup_set_sheet_numbers():
    assert sheets_of(MARKUPS) == EXPECTED_SHEETS


@pytest.fixture(scope="module")
def run():
    return run_check(MARKUPS, FINAL, SETTINGS, progress=lambda message: None)


def test_sheets_pair_with_no_problems(run):
    assert [sheet for sheet, _ in run.sheets] == EXPECTED_SHEETS
    assert run.sheet_problems == []


def test_s212_two_markups_both_not_found(run):
    on_s212 = [i for i in run.items if i.sheet == "S2.12-MR"]
    assert len(on_s212) == 2, [f"#{i.id} {i.types} '{i.text}'" for i in on_s212]
    assert [run.results[i.id].status for i in on_s212] == ["NOT FOUND", "NOT FOUND"]
