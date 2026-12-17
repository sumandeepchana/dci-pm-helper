"""
DCI branding: colours and fonts, in ONE place, for every output (PDF, Excel, web page).
"""

from pathlib import Path

# ---- DCI colours (hex, no '#') ----
DCI_RED = "C8102E"        # headers, buttons, NOT FOUND
CHARCOAL = "2D2D2D"       # body text (never pure black)
STEEL_GRAY = "606060"     # secondary text
LIGHT_GRAY = "F3F3F3"     # panels, alternating rows
WHITE = "FFFFFF"

# ---- Status colours: (strong colour for clouds/text, light fill for Excel cells) ----
STATUS_COLOURS = {
    "DONE":         ("1E8E3E", "E3F2E6"),   # green
    "NOT FOUND":    (DCI_RED,  "F8DDE1"),   # DCI red
    "PARTIAL":      ("E87722", "FCE8D6"),   # orange
    "NEEDS REVIEW": ("E87722", "FCE8D6"),   # orange
    "IGNORED":      (STEEL_GRAY, LIGHT_GRAY),
    "UNMARKED":     ("2A6F97", "DCEAF2"),   # steel blue (not Microsoft blue)
}

# ---- Fonts, in order of preference ----
FONT_ORDER = ["Aptos", "Segoe UI", "Montserrat", "Calibri"]
_FONT_FILES = {   # (regular file, bold file), for embedding in PDFs
    "Aptos": ["aptos.ttf", "aptos-bold.ttf"],
    "Segoe UI": ["segoeui.ttf", "segoeuib.ttf"],
    "Montserrat": ["Montserrat-Regular.ttf", "Montserrat-Bold.ttf"],
    "Calibri": ["calibri.ttf", "calibrib.ttf"],
}
# Windows font folders first (Aptos / Segoe UI on a DCI laptop), then shared/fonts, which holds
# Montserrat (free, SIL Open Font License) so the server on Render has a brand font too.
_FONT_FOLDERS = [Path(r"C:\Windows\Fonts"), Path.home() / "AppData/Local/Microsoft/Windows/Fonts",
                 Path(__file__).parent / "fonts"]


def rgb(hex_colour):
    """"C8102E" -> (0.78, 0.06, 0.18): the 0-1 numbers PDFs use."""
    return tuple(int(hex_colour[i:i + 2], 16) / 255 for i in (0, 2, 4))


def find_font_files():
    """The first brand font we can find on this computer: (font name, regular file, bold file).
    PDFs need the actual font file to embed it. If none is found: (None, None, None) and
    PDFs fall back to Helvetica. The bold file may be None (then bold looks regular)."""
    for name in FONT_ORDER:
        regular_name, bold_name = _FONT_FILES[name]
        for folder in _FONT_FOLDERS:
            if (folder / regular_name).exists():
                bold = folder / bold_name
                return name, folder / regular_name, bold if bold.exists() else None
    return None, None, None
