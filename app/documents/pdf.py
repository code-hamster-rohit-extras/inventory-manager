"""Building blocks for the PDFs."""
from __future__ import annotations

import html
import io
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.fonts import addMapping
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate, Table, TableStyle

from ..clock import stamp
from ..domain.values import clean_text

INK, MUTED = colors.HexColor("#0f172a"), colors.HexColor("#475569")
TEAL, RED, SLATE = colors.HexColor("#0f766e"), colors.HexColor("#991b1b"), colors.HexColor("#334155")
LINE, SHADE, HIGHLIGHT = colors.HexColor("#cbd5e1"), colors.HexColor("#f8fafc"), colors.HexColor("#ecfdf5")

# The built-in PDF fonts only have Western letters. Anything else, such as a name in Hindi, needs this one.
_FONTS = Path(__file__).parent / "fonts"
_WIDE_FONT = "Hind"
_CELL_LIMIT = 400  # a table cell has to fit on one page
_MARGIN = 11 * mm

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=8, leading=10.5, textColor=INK, splitLongWords=1)


def style(size: float = 8, **options: Any) -> ParagraphStyle:
    return ParagraphStyle("custom", parent=BODY, fontSize=size, leading=options.pop("leading", size * 1.3), **options)


CELL = style(7.4)
NUMBER = style(7.4, alignment=2)
HEAD = style(7.4, fontName="Helvetica-Bold", textColor=colors.white)
HEAD_NUMBER = ParagraphStyle("head-number", parent=HEAD, alignment=2)
SECTION = style(9.5, fontName="Helvetica-Bold", spaceBefore=8, spaceAfter=4, keepWithNext=1)


@lru_cache(maxsize=1)
def _load_wide_font() -> str:
    for name, file in ((_WIDE_FONT, "Hind-Regular.ttf"), (f"{_WIDE_FONT}-Bold", "Hind-Bold.ttf")):
        pdfmetrics.registerFont(TTFont(name, str(_FONTS / file)))
    for bold in (0, 1):
        for italic in (0, 1):
            addMapping(_WIDE_FONT, bold, italic, f"{_WIDE_FONT}-Bold" if bold else _WIDE_FONT)
    return _WIDE_FONT


def escape(value: Any, limit: int = _CELL_LIMIT) -> str:
    """Text from the user, ready to be put between tags."""
    text = clean_text(value)
    text = f"{text[:limit]}..." if len(text) > limit else text
    return html.escape(text, quote=False).replace("\n", "<br/>")


def day_text(value: Any) -> str:
    """31-12-2026 from an ISO date; anything else as it is."""
    match = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", str(value or "-"))
    return "-".join(reversed(match.groups())) if match else escape(value or "-", 40)


def expiry_text(canonical: Any, printed: Any = "") -> str:
    """12/2030, the way it is printed on a pack."""
    match = re.fullmatch(r"(\d{4})-(\d\d)", str(canonical or ""))
    return f"{match[2]}/{match[1]}" if match else escape(canonical or printed or "-", 40)


def paragraph(markup: str, look: ParagraphStyle = BODY) -> Paragraph:
    """``markup`` may contain tags; run user input through ``escape`` first."""
    try:
        markup.encode("cp1252")
    except UnicodeEncodeError:
        bold = "bold" in look.fontName.lower()
        font = _load_wide_font()
        look = ParagraphStyle("wide", parent=look, fontName=f"{font}-Bold" if bold else font, shaping=1)
    return Paragraph(markup, look)


def table(
    head: list[str], rows: list[list[Any]], widths: list[float], numbers: tuple[int, ...] = (), color: Any = TEAL,
    extra: tuple[Any, ...] = (),
) -> Table:
    """A table whose header repeats on every page. Cells are markup; ``numbers`` are right-aligned columns."""
    def cells(row: list[Any], look: ParagraphStyle, number_look: ParagraphStyle) -> list[Any]:
        return [
            cell if isinstance(cell, Flowable) else paragraph(str(cell), number_look if column in numbers else look)
            for column, cell in enumerate(row)
        ]

    grid = Table(
        [cells(head, HEAD, HEAD_NUMBER), *(cells(row, CELL, NUMBER) for row in rows)],
        colWidths=[width * mm for width in widths], repeatRows=1,
    )
    grid.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), color),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.35, LINE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SHADE]),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
        *extra,
    ]))
    return grid


def build(elements: list[Any], title: str, page_size: tuple[float, float], watermark: str = "") -> bytes:
    """The finished file, with title, time and page number at the foot of every page."""
    printed = stamp()

    def decorate(canvas: Any, doc: Any) -> None:
        width, height = page_size
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(_MARGIN, 7 * mm, title)
        canvas.drawRightString(width - _MARGIN, 7 * mm, f"Printed {printed}  |  Page {doc.page}")
        if watermark:
            canvas.setFont("Helvetica-Bold", 110)
            canvas.setFillColor(RED, alpha=0.10)
            canvas.translate(width / 2, height / 2)
            canvas.rotate(50)
            canvas.drawCentredString(0, -35, watermark)
        canvas.restoreState()

    buffer, side = io.BytesIO(), _MARGIN - 6  # ReportLab adds 6 points of its own
    SimpleDocTemplate(
        buffer, pagesize=page_size, leftMargin=side, rightMargin=side, topMargin=12 * mm, bottomMargin=14 * mm, title=title,
    ).build(elements, onFirstPage=decorate, onLaterPages=decorate)
    return buffer.getvalue()
