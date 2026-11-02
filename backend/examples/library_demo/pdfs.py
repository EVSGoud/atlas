"""Make sample PDFs for the demo and the tests: digital pages (a text layer, optional ruling lines) and
scans (a page that is only a picture). reportlab writes them, pypdfium2 renders them; both permissive.

Coordinates are in points from the top-left of an A4 page, y downwards; (x, y) is the text baseline.
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any

A4 = (595.0, 842.0)
Text = tuple[float, float, str, float]                  # x, y, text, font size ("\n" starts a new line)
Line = tuple[tuple[float, float], tuple[float, float]]


def text_pdf(path: Path | io.BytesIO, texts: list[Text], lines: list[Line] = (), lineheight: float = 1.2) -> None:
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(path if isinstance(path, io.BytesIO) else str(path), pagesize=A4)
    h = A4[1]
    for x, y, text, size in texts:
        c.setFont("Helvetica", size)
        for i, row in enumerate(text.split("\n")):
            c.drawString(x, h - (y + i * size * lineheight), row)
    for (x0, y0), (x1, y1) in lines:
        c.line(x0, h - y0, x1, h - y1)
    c.showPage()
    c.save()


def render(texts: list[Text], lines: list[Line] = (), dpi: int = 150, lineheight: float = 1.2) -> Any:
    """The page as a picture (PIL image), as a scanner would see it."""
    import pypdfium2 as pdfium
    buf = io.BytesIO()
    text_pdf(buf, texts, lines, lineheight)
    pdf = pdfium.PdfDocument(buf.getvalue())
    try:
        return pdf[0].render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        pdf.close()


def image_pdf(path: Path, image: Any) -> None:
    """A scanned page: one image covering A4, no text layer."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=A4)
    c.drawImage(ImageReader(image), 0, 0, width=A4[0], height=A4[1])
    c.showPage()
    c.save()


def scan_pdf(path: Path, texts: list[Text], dpi: int = 150, lineheight: float = 1.2, touch: Any = None) -> None:
    """Render text to a picture (optionally adjust it, e.g. blur or tilt) and save that as a scan."""
    img = render(texts, dpi=dpi, lineheight=lineheight)
    image_pdf(path, touch(img) if touch else img)
