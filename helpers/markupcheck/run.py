"""
Markup Check - the whole job in one call: check the markups, then write both outputs.
The web app (Stage 5) will call run_job(); you can also run it from the terminal.

How to run it on the 5R sample (from the project folder, with the .venv active):
    python -m helpers.markupcheck.run
Files go to output/:  "5R MarkupCheck.pdf" and "5R MarkupCheck.xlsx"
"""

import sys
from pathlib import Path

from helpers.markupcheck.check import run_check
from helpers.markupcheck.inventory import FIXTURES
from shared.outputs import write_backcheck_pdf, write_excel
from shared.settings import PROJECT_FOLDER, load_config


def run_job(markup_pdf, final_pdf, project, out_folder, progress=print,
            markup_name=None, final_name=None):
    """Check the markups and save the Back-check PDF and the Excel report.
    markup_name / final_name: the file names to print in the reports (the web app saves
    uploads under plain names, so it passes the PM's real names here). Default: the files' own names.
    Returns (run, pdf path, excel path)."""
    markup_pdf, final_pdf, out_folder = Path(markup_pdf), Path(final_pdf), Path(out_folder)
    markup_name = markup_name or markup_pdf.name
    final_name = final_name or final_pdf.name
    settings = load_config()["markupcheck"]
    run = run_check(markup_pdf, final_pdf, settings, progress)

    out_folder.mkdir(parents=True, exist_ok=True)
    progress("Writing report (PDF)...")
    pdf_path = write_backcheck_pdf(run, final_pdf, out_folder / f"{project} MarkupCheck.pdf",
                                   project, markup_name, settings, final_name)
    progress("Writing report (Excel)...")
    xlsx_path = write_excel(run, out_folder / f"{project} MarkupCheck.xlsx",
                            project, markup_name, final_name)
    return run, pdf_path, xlsx_path


def main():
    sys.stdout.reconfigure(errors="replace")
    run, pdf_path, xlsx_path = run_job(FIXTURES / "5R_markups.pdf", FIXTURES / "5R_final.pdf",
                                       "5R", PROJECT_FOLDER / "output")
    print("\nUnmarked changes per sheet:")
    for sheet, u in run.unmarked.items():
        print(f"  {sheet}: {len(u.areas)} found, {len(u.clouded)} clouded"
              + (f", +{u.more} more areas" if u.more else ""))
    print(f"\nSaved:\n  {pdf_path}\n  {xlsx_path}")


if __name__ == "__main__":
    main()
