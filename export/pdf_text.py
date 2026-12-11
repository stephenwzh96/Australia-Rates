"""Type for the PDF exports: one sans family, and text made safe to print."""

from __future__ import annotations

import functools
import os
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# Arial ships with Windows and covers the curly quotes, dashes, arrows and
# comparison signs the agents' text carries. Helvetica, the fallback, is
# WinAnsi only: an arrow there would print as a box, so it is spelled out.
_ARIAL = {"RbaSans": "arial.ttf", "RbaSans-Bold": "arialbd.ttf",
          "RbaSans-Italic": "ariali.ttf", "RbaSans-BoldItalic": "arialbi.ttf"}
_HELVETICA = {"RbaSans": "Helvetica", "RbaSans-Bold": "Helvetica-Bold",
              "RbaSans-Italic": "Helvetica-Oblique", "RbaSans-BoldItalic": "Helvetica-BoldOblique"}


@functools.cache
def has_arial() -> bool:
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if not all((fonts / f).is_file() for f in _ARIAL.values()):
        return False
    for name, f in _ARIAL.items():
        pdfmetrics.registerFont(TTFont(name, str(fonts / f)))
    pdfmetrics.registerFontFamily("RbaSans", normal="RbaSans", bold="RbaSans-Bold",
                                  italic="RbaSans-Italic", boldItalic="RbaSans-BoldItalic")
    return True


def font(name: str) -> str:
    return name if has_arial() else _HELVETICA[name]


def x(text) -> str:
    """Text made safe for a Paragraph's mini-markup."""
    s = escape(str(text or ""))
    return s if has_arial() else s.replace("→", "->")


def href(url: str) -> str:
    """A URL made safe for an <a href="..."> attribute."""
    return escape(url, {'"': "&quot;"})
