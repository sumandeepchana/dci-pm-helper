"""
The reading rules, tested on small made-up PDFs (no real drawings needed):
    - sheet numbers with suffixes, the largest one wins, never "LEVEL ..."
    - no-status markups are checked when nobody in the set used statuses
    - a text callout in a non-standard colour is checked as ADD; a shape in that colour isn't

How to run (from the project folder):
    .venv\\Scripts\\python -m pytest tests/test_rules.py -v
"""

import pymupdf

from helpers.markupcheck.inventory import read_sheet_number
from helpers.markupcheck.markups import NONSTANDARD_NOTE, read_markups
from shared.settings import load_config

SETTINGS = load_config()["markupcheck"]
W, H = 3456, 2592          # a 48 x 36 in sheet, in points


def title_block_page(doc, big=None, small=()):
    """A blank sheet with text in the bottom-right corner: one big sheet number, some small lines."""
    page = doc.new_page(width=W, height=H)
    if big:
        page.insert_text((W - 300, H - 60), big, fontsize=36)
    for n, text in enumerate(small):
        page.insert_text((W - 450, H - 200 + 14 * n), text, fontsize=10)
    return page


def test_sheet_number_suffixes_and_largest_wins():
    doc = pymupdf.open()
    for number in ("S2.11-MR", "S2.01-PT", "S3.21A", "S2.07"):
        page = title_block_page(doc, big=number, small=["SEE S1.01", "LEVEL B1"])
        assert read_sheet_number(page, SETTINGS) == number


def test_level_text_is_never_a_sheet_number():
    doc = pymupdf.open()
    page = title_block_page(doc, small=["STRUCTURAL - LEVEL B1", "LEVEL S2"])
    assert read_sheet_number(page, SETTINGS) == ""


def make_markup_pdf(tmp_path, with_status):
    """One sheet with: a red callout, a BLUE callout with words, a BLUE rectangle."""
    doc = pymupdf.open()
    page = title_block_page(doc, big="S2.11-MR")
    red = page.add_freetext_annot(pymupdf.Rect(100, 100, 200, 130), "3T", text_color=(1, 0, 0))
    page.add_freetext_annot(pymupdf.Rect(100, 200, 200, 230), "ADD CC5", text_color=(0, 0, 1))
    box = page.add_rect_annot(pymupdf.Rect(100, 300, 200, 360))
    box.set_colors(stroke=(0, 0, 1))
    box.update()
    if with_status:     # a Bluebeam-style status note on the red callout only
        note = page.add_text_annot((210, 100), "Set to Engineering Backchecks Completed")
        note.set_info(subject="Set to Engineering Backchecks Completed")
        note.update()
        doc.xref_set_key(note.xref, "IRT", f"{red.xref} 0 R")
        doc.xref_set_key(note.xref, "State", "(Engineering Backchecks Completed)")
    path = tmp_path / f"markups_{with_status}.pdf"
    doc.save(path)
    return path


def test_no_statuses_anywhere_means_check_them_all(tmp_path):
    items = read_markups(make_markup_pdf(tmp_path, with_status=False), SETTINGS)
    assert len(items) == 3
    assert all(not i.bluebeam_status for i in items)
    assert all(i.status_required is False for i in items)


def test_some_statuses_means_no_status_ones_are_skipped(tmp_path):
    items = read_markups(make_markup_pdf(tmp_path, with_status=True), SETTINGS)
    assert sum(bool(i.bluebeam_status) for i in items) == 1
    assert all(i.status_required for i in items)


def test_non_standard_colour_text_is_assumed_add_but_shapes_are_info(tmp_path):
    items = read_markups(make_markup_pdf(tmp_path, with_status=False), SETTINGS)
    by_text = {i.text or i.types: i for i in items}
    assert by_text["3T"].intent == "ADD/CHANGE" and NONSTANDARD_NOTE not in by_text["3T"].notes
    assert by_text["ADD CC5"].colour == "OTHER"
    assert by_text["ADD CC5"].intent == "ADD/CHANGE" and NONSTANDARD_NOTE in by_text["ADD CC5"].notes
    shape = next(i for i in items if not i.text)
    assert shape.colour == "OTHER" and shape.intent == "INFO"
