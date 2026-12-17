"""
Outputs: the Back-check PDF and the Excel report, in DCI branding.

    Back-check PDF  = the final set with a cloud on every markup:
                        green = DONE, red = NOT FOUND, orange = PARTIAL / NEEDS REVIEW,
                        blue dashed = UNMARKED change; FLAGs get a thicker red cloud.
                      Clouds are real PDF markups, so the PM can hide, move or reply to them in Bluebeam.
                      Page 1 = a cover page with the counts, the flags and the redesign headlines.
    Excel report    = Summary tab, Markups tab, Unmarked Changes tab.
"""

from collections import Counter
from datetime import date
from html import escape
from pathlib import Path

import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from helpers.markupcheck.check import ignore_reason
from helpers.markupcheck.markups import NONSTANDARD_NOTE
from shared.branding import (CHARCOAL, DCI_RED, LIGHT_GRAY, STATUS_COLOURS, STEEL_GRAY, WHITE,
                             FONT_ORDER, find_font_files, rgb)

REDESIGN_PREFIX = "area redesigned"   # the start of the note Markup Check adds
COUNT_COLUMNS = ["DONE", "PARTIAL", "NOT FOUND", "NEEDS REVIEW", "IGNORED"]


# ---------------------------------------------------------------------------
# Summary numbers (shared by the PDF cover and the Excel Summary tab)
# ---------------------------------------------------------------------------

def summarize(run):
    """Work out the numbers the PM sees first.
    Returns {"sheets": [per-sheet dicts], "flags": [(item, result)], "headlines": [text]}."""
    sheets, flags, headlines = [], [], []
    for sheet, _ in run.sheets:
        items = [i for i in run.items if i.sheet == sheet]
        results = [run.results[i.id] for i in items]
        counts = Counter(r.status for r in results)
        checked = len(results) - counts["IGNORED"]
        unmarked = run.unmarked.get(sheet)
        sheets.append({
            "sheet": sheet,
            "counts": counts,
            "checked": checked,
            "pct_done": counts["DONE"] / checked if checked else 0,
            "flags": sum(r.flag for r in results),
            "unmarked": len(unmarked.areas) if unmarked else 0,
            "unmarked_clouded": len(unmarked.clouded) if unmarked else 0,
            "unmarked_more": unmarked.more if unmarked else 0,
        })
        flags += [(i, run.results[i.id]) for i in items if run.results[i.id].flag]
        redesigned = sum(any(n.startswith(REDESIGN_PREFIX) for n in r.notes) for r in results)
        if redesigned:
            headlines.append(f"{sheet}: area around {redesigned} markup{'s' if redesigned != 1 else ''} "
                             f"redesigned - check intent")
    return {"sheets": sheets, "flags": flags, "headlines": headlines, "found": count_found(run)}


def count_found(run):
    """Every markup in the set, on ANY sheet: how many were checked, how many ignored and why.
    Shown on every run, so a run can never show silent zeros."""
    results = [run.results[i.id] for i in run.items if i.id in run.results]
    ignored = [r for r in results if r.status == "IGNORED"]
    reasons = Counter(ignore_reason(r) for r in ignored)
    return {"total": len(run.items), "checked": len(results) - len(ignored), "ignored": len(ignored),
            "reasons": {k: reasons[k] for k in ("no status", "colour", "sheet not matched") if reasons[k]},
            "assumed_add": sum(NONSTANDARD_NOTE in i.notes for i in run.items)}


def found_line(found):
    """'Markups found: 7 (checked 2, ignored 5: 5 sheet not matched)'"""
    line = f"Markups found: {found['total']} (checked {found['checked']}, ignored {found['ignored']}"
    if found["reasons"]:
        line += ": " + ", ".join(f"{n} {why}" for why, n in found["reasons"].items())
    line += ")"
    if found["assumed_add"]:
        line += f". {found['assumed_add']} text markup(s) in a non-standard colour were checked as ADD."
    return line


# ---------------------------------------------------------------------------
# Back-check PDF
# ---------------------------------------------------------------------------

LABEL_H = 11                       # label height (pt) at 8 pt text
label_width = lambda text: 8 + 4.6 * len(text)   # rough width of 8 pt Helvetica text


def _place_label(page, placed, x, bottom, width):
    """Find a spot for a label whose bottom-left corner would be at (x, bottom).
    If it would overlap a label already placed, nudge it up until it's clear.
    `placed` = the label boxes already on this page (updated here)."""
    rect = pymupdf.Rect(x, bottom - LABEL_H, x + width, bottom)
    for _ in range(200):
        if rect.y0 < page.rect.y0:                 # ran off the top: start below the anchor instead
            rect = pymupdf.Rect(x, bottom + 2, x + width, bottom + 2 + LABEL_H)
        if not any(rect.intersects(p) for p in placed):
            break
        rect.y0 -= LABEL_H + 1
        rect.y1 -= LABEL_H + 1
    placed.append(rect)
    return rect


def _label(page, rect, text, colour, layer):
    """A small text label (a FreeText markup) on a layer.
    (A FreeText's 'content' IS its visible text, so the longer details go on the cloud instead.)"""
    note = page.add_freetext_annot(rect, text, fontsize=8, fontname="helv", text_color=rgb(colour))
    note.set_info(title="MarkupCheck", subject="label")
    note.set_oc(layer)
    note.update()


def _cloud(page, placed, box, colour, width, label, layer, dashed=False, subject="", popup=""):
    """One cloud (or dashed box) plus its label above it, both on a layer."""
    rect = pymupdf.Rect(box) & page.rect
    if rect.is_empty:
        return
    annot = page.add_rect_annot(rect)
    if dashed:
        annot.set_border(width=width, dashes=[6, 4])
    else:
        annot.set_border(width=width, clouds=1)
    annot.set_colors(stroke=rgb(colour))
    annot.set_info(title="MarkupCheck", subject=subject or label, content=popup or label)
    annot.set_oc(layer)
    annot.update()
    spot = _place_label(page, placed, rect.x0, rect.y0 - 2, label_width(label))
    _label(page, spot, label, colour, layer)


def _done_tick(page, placed, bbox, item_id, colour, layer):
    """DONE: no cloud, just a small green check mark and "#id" at the markup's top-right corner."""
    text = f"#{item_id}"
    tick_w = 9
    spot = _place_label(page, placed, bbox[2] + 1, bbox[1] - 1, tick_w + label_width(text))
    x, y = spot.x0, spot.y0
    tick = page.add_ink_annot([[(x + 1, y + 6), (x + 3.5, y + 9), (x + 8, y + 2)]])
    tick.set_colors(stroke=rgb(colour))
    tick.set_border(width=1.6)
    tick.set_info(title="MarkupCheck", subject="DONE", content=f"#{item_id} DONE")
    tick.set_oc(layer)
    tick.update()
    _label(page, pymupdf.Rect(x + tick_w, y, spot.x1, spot.y1), text, colour, layer)


def _cover_html(run, summary, project, markup_name, final_name):
    """The cover page as simple HTML (PyMuPDF lays it out)."""
    td = lambda v, cls="": f'<td class="{cls}">{escape(str(v))}</td>'
    rows = []
    for s in summary["sheets"]:
        c = s["counts"]
        unmarked = f"{s['unmarked']}" + (f" ({s['unmarked_more']} not clouded)" if s["unmarked_more"] else "")
        rows.append("<tr>" + td(s["sheet"], "left") + "".join(td(c[k]) for k in COUNT_COLUMNS)
                    + td(unmarked) + td(f"{s['pct_done']:.0%}") + td(s["flags"], "flag" if s["flags"] else "")
                    + "</tr>")
    total = Counter()
    for s in summary["sheets"]:
        total.update(s["counts"])
    checked = sum(s["checked"] for s in summary["sheets"])
    rows.append('<tr class="total">' + td("All sheets", "left") + "".join(td(total[k]) for k in COUNT_COLUMNS)
                + td(sum(s["unmarked"] for s in summary["sheets"]))
                + td(f"{total['DONE'] / checked:.0%}" if checked else "-")
                + td(len(summary["flags"])) + "</tr>")

    flags = "".join(f"<li><b>{escape(i.sheet)} #{i.id}</b> '{escape(i.text or i.types)}' - Bluebeam: "
                    f"{escape(i.bluebeam_status)}; MarkupCheck: <b>{escape(r.status)}</b>. {escape(r.reason)}</li>"
                    for i, r in summary["flags"]) or "<li>None</li>"
    headlines = "".join(f"<li>{escape(h)}</li>" for h in summary["headlines"]) or "<li>None</li>"
    problems = "".join(f"<li>{escape(n)}</li>" for n in run.sheet_problems)
    notes = "".join(f"<li>{escape(n)}</li>" for n in run.sheet_notes if n not in run.sheet_problems)
    legend = " &nbsp; &nbsp; &nbsp; ".join(f'<span class="key" style="color:#{STATUS_COLOURS[k][0]}">&#9632; {label}</span>'
                     for k, label in [("DONE", "Done: green check mark, no cloud"),
                                      ("NOT FOUND", "Not found (thick cloud = flag)"),
                                      ("PARTIAL", "Partial / needs review"),
                                      ("UNMARKED", "Unmarked change (dashed; cloud = moved text)")])
    return f"""
    <div class="bar">MarkupCheck &nbsp;|&nbsp; Back-check report</div>
    <p class="meta"><b>Project:</b> {escape(project)} &nbsp;&nbsp; <b>Date:</b> {date.today():%B %d, %Y}<br>
       <b>Markup set:</b> {escape(markup_name)} &nbsp;&nbsp; <b>Final set:</b> {escape(final_name)}</p>
    {f'<h2>Sheet number problems</h2><ul class="problems">{problems}</ul>' if problems else ''}
    <p class="meta"><b>{escape(found_line(summary["found"]))}</b></p>
    <table>
      <tr><th class="left">Sheet</th><th>Done</th><th>Partial</th><th>Not found</th><th>Needs review</th>
          <th>Ignored</th><th>Unmarked areas</th><th>% done</th><th>Flags</th></tr>
      {''.join(rows)}
    </table>
    <h2>Flags: Bluebeam says back-checked, but the change wasn't found</h2><ul>{flags}</ul>
    <h2>Redesigned areas</h2><ul>{headlines}</ul>
    {f'<h2>Sheet notes</h2><ul>{notes}</ul>' if notes else ''}
    <p class="legend">{legend}</p>
    <p class="small">Layers (Bluebeam: Layers panel): Done, Exceptions, Unmarked - switch them on and off.
       % done = Done / markups checked (Ignored markups are not checked). The PM makes the final call.</p>
    """


def _cover_css(font_name):
    family = f'"{font_name}", ' if font_name else ""
    return f"""
    * {{ font-family: {family}sans-serif; color: #{CHARCOAL}; }}
    body {{ font-size: 12px; }}
    .bar {{ background-color: #{DCI_RED}; color: #{WHITE}; font-size: 26px; font-weight: bold; padding: 14px 18px; }}
    .meta {{ font-size: 13px; color: #{STEEL_GRAY}; margin: 12px 0 14px 0; }}
    table {{ border-collapse: collapse; width: 100%; }}
    th {{ background-color: #{DCI_RED}; color: #{WHITE}; padding: 6px 8px; text-align: center; font-size: 12px; }}
    td {{ padding: 5px 8px; text-align: center; border-bottom: 1px solid #DDDDDD; font-size: 12px; }}
    tr:nth-child(even) td {{ background-color: #{LIGHT_GRAY}; }}
    .left {{ text-align: left; }}
    .total td {{ font-weight: bold; border-top: 2px solid #{CHARCOAL}; }}
    .flag {{ color: #{DCI_RED}; font-weight: bold; }}
    h2 {{ font-size: 15px; color: #{DCI_RED}; margin: 18px 0 4px 0; }}
    li {{ font-size: 12px; margin-bottom: 3px; }}
    .legend {{ margin-top: 16px; font-size: 12px; }}
    .key {{ margin-right: 22px; font-weight: bold; }}
    .small {{ font-size: 10px; color: #{STEEL_GRAY}; }}
    .problems li {{ color: #{DCI_RED}; font-weight: bold; }}
    """


def write_backcheck_pdf(run, final_pdf, out_path, project, markup_name, settings, final_name=None):
    """Save the Back-check PDF: the final set + clouds + a cover page.
    final_name: the Final Set's name to print on the cover (default: the file's own name)."""
    final_name = final_name or Path(final_pdf).name
    pad = settings["cloud_pad_pt"]
    by_sheet = {}
    for item in run.items:
        by_sheet.setdefault(item.sheet, []).append(item)
    summary = summarize(run)

    doc = pymupdf.open(final_pdf)
    # Three PDF layers the PM can switch on and off (in Bluebeam: the Layers panel)
    layer_done = doc.add_ocg("Done", on=True)
    layer_exceptions = doc.add_ocg("Exceptions", on=True)
    layer_unmarked = doc.add_ocg("Unmarked", on=True)

    for sheet, f_index in run.sheets:
        page = doc[f_index]
        placed = []   # label boxes on this page, so labels don't sit on top of each other
        items = sorted(by_sheet.get(sheet, []), key=lambda i: (i.bbox[1], i.bbox[0]))
        # Exceptions first (they matter most, so they get the best label spots), then DONE ticks
        for item in sorted(items, key=lambda i: run.results[i.id].status == "DONE"):
            res = run.results[item.id]
            if res.status == "IGNORED":
                continue
            colour = STATUS_COLOURS[res.status][0]
            if res.status == "DONE":
                _done_tick(page, placed, item.bbox, item.id, colour, layer_done)
                continue
            box = (item.bbox[0] - pad, item.bbox[1] - pad, item.bbox[2] + pad, item.bbox[3] + pad)
            label = f"#{item.id} {res.status}" + (" - FLAG" if res.flag else "")
            popup = f"{label}: {res.reason}" + (f" ({'; '.join(res.notes)})" if res.notes else "")
            _cloud(page, placed, box, colour, 4 if res.flag else 1.5, label, layer_exceptions,
                   subject=res.status, popup=popup)

        unmarked = run.unmarked.get(sheet)
        for area in (unmarked.clouded if unmarked else []):
            colour = STATUS_COLOURS["UNMARKED"][0]
            box = (area.bbox[0] - pad, area.bbox[1] - pad, area.bbox[2] + pad, area.bbox[3] + pad)
            short_id = area.id.split("-")[-1]
            first = (area.lines_added or area.lines_removed or [""])[0]
            sign = "+" if area.lines_added else "-"
            label = f"{short_id} {area.type}" + (f": {sign} {first}" if first else "")
            popup = "\n".join([f"{area.id} {area.type} (not marked up)"]
                              + [f"+ {l}" for l in area.lines_added]
                              + [f"- {l}" for l in area.lines_removed])
            _cloud(page, placed, box, colour, 1.5, label, layer_unmarked,
                   dashed=area.type != "MOVED", subject="UNMARKED", popup=popup)

    # Cover page first: 17" x 11" landscape, readable on screen and when printed
    cover = doc.new_page(pno=0, width=17 * 72, height=11 * 72)
    font_name, regular, bold = find_font_files()
    archive = pymupdf.Archive(str(regular.parent)) if regular else None
    css = _cover_css(font_name)
    if regular:
        faces = f'@font-face {{ font-family: "{font_name}"; src: url("{regular.name}"); }}\n'
        if bold:
            faces += (f'@font-face {{ font-family: "{font_name}"; font-weight: bold; '
                      f'src: url("{bold.name}"); }}\n')
        css = faces + css
    cover.insert_htmlbox(cover.rect + (40, 36, -40, -36),
                         _cover_html(run, summary, project, markup_name, final_name),
                         css=css, archive=archive)
    doc.set_metadata({"title": f"{project} MarkupCheck", "author": "DCI PM Helper - MarkupCheck"})
    doc.save(out_path, garbage=3, deflate=True)
    doc.close()
    return out_path


# ---------------------------------------------------------------------------
# Excel report
# ---------------------------------------------------------------------------

FONT = FONT_ORDER[0]    # Excel falls back by itself if Aptos isn't installed
THIN = Side(style="thin", color="D9D9D9")


def _header(ws, row, headers):
    """DCI red header row with white bold text."""
    for col, text in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col, value=text)
        cell.font = Font(name=FONT, bold=True, color=WHITE)
        cell.fill = PatternFill("solid", fgColor=DCI_RED)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=THIN)


def _body_row(ws, row, values, stripe, status_col=None, status=None):
    """One data row: dark gray text, light gray on every other row, status cell coloured."""
    for col, value in enumerate(values, start=1):
        cell = ws.cell(row=row, column=col, value=value)
        cell.font = Font(name=FONT, color=CHARCOAL)
        cell.alignment = Alignment(vertical="top", wrap_text=isinstance(value, str) and len(value) > 40)
        cell.border = Border(bottom=THIN)
        if stripe:
            cell.fill = PatternFill("solid", fgColor=LIGHT_GRAY)
    if status_col and status in STATUS_COLOURS:
        strong, light = STATUS_COLOURS[status]
        cell = ws.cell(row=row, column=status_col)
        cell.fill = PatternFill("solid", fgColor=light)
        cell.font = Font(name=FONT, bold=True, color=strong)


def _table_sheet(ws, headers, rows, widths, status_col=None, status_of=None, flag_col=None):
    """A full tab: header, rows, frozen header, autofilter, column widths."""
    _header(ws, 1, headers)
    for n, values in enumerate(rows, start=2):
        _body_row(ws, n, values, stripe=(n % 2 == 1), status_col=status_col,
                  status=status_of(values) if status_of else None)
        if flag_col and values[flag_col - 1]:
            ws.cell(row=n, column=flag_col).font = Font(name=FONT, bold=True, color=DCI_RED)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(2, len(rows) + 1)}"
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 30


def write_excel(run, out_path, project, markup_name, final_name):
    """Save the Excel report: Summary, Markups, Unmarked Changes."""
    summary = summarize(run)
    wb = Workbook()

    # ---- Summary tab ----
    ws = wb.active
    ws.title = "Summary"
    ws.sheet_view.showGridLines = False
    ws["A1"] = "MarkupCheck  |  Back-check report"
    ws["A1"].font = Font(name=FONT, bold=True, size=18, color=WHITE)
    for col in range(1, 10):
        ws.cell(row=1, column=col).fill = PatternFill("solid", fgColor=DCI_RED)
    ws.row_dimensions[1].height = 34
    meta = [("Project", project), ("Date", f"{date.today():%B %d, %Y}"),
            ("Markup set", markup_name), ("Final set", final_name),
            ("Markups", found_line(summary["found"]).removeprefix("Markups found: "))]
    for n, (k, v) in enumerate(meta, start=2):
        ws.cell(row=n, column=1, value=k).font = Font(name=FONT, bold=True, color=STEEL_GRAY)
        ws.cell(row=n, column=2, value=v).font = Font(name=FONT, color=CHARCOAL)

    row = len(meta) + 3
    ws.cell(row=row, column=1, value=f"FLAGS ({len(summary['flags'])}): Bluebeam says back-checked, "
                                     f"but the change wasn't found").font = Font(name=FONT, bold=True, size=12, color=DCI_RED)
    row += 1
    for item, res in summary["flags"] or [(None, None)]:
        text = (f"{item.sheet} #{item.id} '{item.text or item.types}' - Bluebeam: {item.bluebeam_status}; "
                f"MarkupCheck: {res.status}. {res.reason}") if item else "None"
        ws.cell(row=row, column=1, value=text).font = Font(name=FONT, color=CHARCOAL)
        row += 1

    row += 1
    headers = ["Sheet", "Done", "Partial", "Not found", "Needs review", "Ignored",
               "Unmarked areas", "% done", "Flags"]
    for col, text in enumerate(headers, start=1):
        cell = ws.cell(row=row, column=col, value=text)
        cell.font = Font(name=FONT, bold=True, color=WHITE)
        cell.fill = PatternFill("solid", fgColor=DCI_RED)
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    table_header = row
    total = Counter()
    for n, s in enumerate(summary["sheets"]):
        row += 1
        c = s["counts"]
        total.update(c)
        _body_row(ws, row, [s["sheet"], *[c[k] for k in COUNT_COLUMNS], s["unmarked"],
                            s["pct_done"], s["flags"]], stripe=(n % 2 == 1))
        ws.cell(row=row, column=8).number_format = "0%"
        if s["flags"]:
            ws.cell(row=row, column=9).font = Font(name=FONT, bold=True, color=DCI_RED)
    row += 1
    checked = sum(s["checked"] for s in summary["sheets"])
    _body_row(ws, row, ["All sheets", *[total[k] for k in COUNT_COLUMNS],
                        sum(s["unmarked"] for s in summary["sheets"]),
                        total["DONE"] / checked if checked else 0, len(summary["flags"])], stripe=False)
    ws.cell(row=row, column=8).number_format = "0%"
    for col in range(1, 10):
        ws.cell(row=row, column=col).font = Font(name=FONT, bold=True, color=CHARCOAL)
        ws.cell(row=row, column=col).border = Border(top=Side(style="medium", color=CHARCOAL))
    for col in range(2, 10):
        for r in range(table_header + 1, row + 1):
            ws.cell(row=r, column=col).alignment = Alignment(horizontal="center")

    row += 2
    ws.cell(row=row, column=1, value="REDESIGNED AREAS").font = Font(name=FONT, bold=True, size=12, color=DCI_RED)
    for h in summary["headlines"] or ["None"]:
        row += 1
        ws.cell(row=row, column=1, value=h).font = Font(name=FONT, color=CHARCOAL)
    capped = [s for s in summary["sheets"] if s["unmarked_more"]]
    if capped:
        row += 2
        ws.cell(row=row, column=1, value="UNMARKED CHANGES NOT CLOUDED").font = Font(name=FONT, bold=True, size=12, color=DCI_RED)
        for s in capped:
            row += 1
            ws.cell(row=row, column=1, value=f"{s['sheet']}: {s['unmarked_clouded']} clouded, "
                                             f"+{s['unmarked_more']} more areas (see Unmarked Changes tab)")
    if run.sheet_notes:
        row += 2
        ws.cell(row=row, column=1, value="SHEET NOTES").font = Font(name=FONT, bold=True, size=12, color=DCI_RED)
        for note in run.sheet_notes:
            row += 1
            ws.cell(row=row, column=1, value=note).font = Font(name=FONT, color=CHARCOAL)
    row += 2
    ws.cell(row=row, column=1, value="% done = Done / markups checked (Ignored markups are not checked). "
                                     "The PM makes the final call.").font = Font(name=FONT, italic=True, size=9, color=STEEL_GRAY)
    for col, width in enumerate([16, 10, 10, 11, 13, 10, 15, 10, 9], start=1):
        ws.column_dimensions[get_column_letter(col)].width = width

    # ---- Markups tab ----
    headers = ["Sheet", "ID", "Page", "Colour", "Intent", "Types", "Markup text", "Author",
               "Bluebeam status", "Highest status", "Our status", "Flag", "Method", "Tolerance",
               "Reason", "Notes", "Area changed", "Status history", "x0", "y0", "x1", "y1"]
    rows = []
    for item in sorted(run.items, key=lambda i: (i.sheet, i.id)):
        r = run.results[item.id]
        history = "; ".join(f"{d[:16].replace('T', ' ')} {s}" for d, s in item.status_history)
        rows.append([item.sheet, item.id, item.page, item.colour, item.intent, item.types, item.text,
                     item.author, item.bluebeam_status, item.highest_status, r.status,
                     "FLAG" if r.flag else "", r.method, r.tolerance, r.reason, "; ".join(r.notes),
                     round(r.changed_share, 2) if r.status != "IGNORED" else "", history,
                     *[round(v, 1) for v in item.bbox]])
    ws = wb.create_sheet("Markups")
    _table_sheet(ws, headers, rows,
                 [8, 6, 6, 9, 12, 16, 22, 12, 30, 30, 15, 7, 11, 10, 50, 50, 8, 50, 8, 8, 8, 8],
                 status_col=11, status_of=lambda v: v[10], flag_col=12)
    for n in range(2, len(rows) + 2):
        ws.cell(row=n, column=17).number_format = "0%"

    # ---- Unmarked Changes tab ----
    headers = ["Sheet", "Area", "Type", "Clouded", "Width (in)", "Height (in)", "Changed ink (px)",
               "Text added", "Text removed", "x0", "y0", "x1", "y1",
               "Words added (raw)", "Words removed (raw)"]
    rows = []
    for sheet, _ in run.sheets:
        for a in (run.unmarked[sheet].areas if sheet in run.unmarked else []):
            w, h = a.size_in
            rows.append([a.sheet, a.id, a.type, "Yes" if a.clouded else "No (over the cap)",
                         round(w, 1), round(h, 1), a.ink_px,
                         "\n".join(a.lines_added), "\n".join(a.lines_removed), *a.bbox,
                         a.words_added, a.words_removed])
    ws = wb.create_sheet("Unmarked Changes")
    _table_sheet(ws, headers, rows, [8, 12, 11, 16, 10, 10, 14, 70, 70, 8, 8, 8, 8, 40, 40],
                 status_col=3, status_of=lambda v: "UNMARKED")
    for n in range(2, len(rows) + 2):               # multi-line text cells
        for col in (8, 9):
            ws.cell(row=n, column=col).alignment = Alignment(vertical="top", wrap_text=True)
    for col in (14, 15):                            # raw word counts: kept, but hidden
        ws.column_dimensions[get_column_letter(col)].hidden = True

    wb.save(out_path)
    return out_path
