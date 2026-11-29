"""Word, PowerPoint and Excel (the OOXML formats: .docx, .pptx, .xlsx).

Word        paragraphs grouped under their heading path ("Report › Costs › Labour"), tables as
            markdown, embedded pictures as figures.
PowerPoint  one unit per slide: title, body text, tables, speaker notes; pictures as figures.
Excel       each sheet as markdown tables of N rows with the header row repeated, so every
            chunk still says what its columns mean.
"""
from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from atlas.library.layout import markdown_table


def _picture(blob: bytes) -> Any:
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(blob)).convert("RGB")
    except Exception:  # EMF/WMF and other formats Pillow can't open
        return None
    return img if img.width >= 150 and img.height >= 100 else None


def docx(path: Path) -> dict[str, Any]:
    """A Word document's metadata, sections (under their heading path), tables and pictures."""
    import docx as python_docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    doc = python_docx.Document(str(path))
    sections: list[tuple[str, list[str]]] = [("", [])]
    tables: list[tuple[str, str]] = []
    heads: list[str] = []
    for el in doc.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, doc)
            text = p.text.strip()
            style = (p.style.name if p.style is not None else "") or ""
            if style.lower().startswith(("heading", "title")) and text:
                level = 0 if style.lower().startswith("title") else int("".join(ch for ch in style if ch.isdigit()) or 1)
                heads = heads[:level] + [text]
                sections.append((" › ".join(heads), []))
            elif text:
                sections[-1][1].append(text)
        elif tag == "tbl":
            rows = [[c.text for c in r.cells] for r in Table(el, doc).rows]
            if len(rows) >= 2:
                tables.append((" › ".join(heads), markdown_table(rows)))
    images = [img for rel in doc.part.related_parts.values()
              if getattr(rel, "content_type", "").startswith("image/") and (img := _picture(rel.blob)) is not None]
    props = doc.core_properties
    return {"sections": [(h, "\n\n".join(ps)) for h, ps in sections if ps], "tables": tables, "images": images,
            "meta": {k: v for k, v in (("title", props.title), ("author", props.author)) if v}}


def pptx(path: Path) -> dict[str, Any]:
    """A PowerPoint deck's slides, each with its text, tables, speaker notes and pictures."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    prs = Presentation(str(path))
    slides = []

    def shapes(group: Any) -> Iterator[Any]:
        for s in group:
            if s.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shapes(s.shapes)
            else:
                yield s

    for no, slide in enumerate(prs.slides, 1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        texts, tables, images = [], [], []
        for s in shapes(slide.shapes):
            if s.has_text_frame and s.text_frame.text.strip() and s.text_frame.text.strip() != title:
                texts.append(s.text_frame.text.strip())
            if getattr(s, "has_table", False) and s.has_table:
                tables.append(markdown_table([[c.text for c in r.cells] for r in s.table.rows]))
            if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
                img = _picture(s.image.blob)
                if img is not None:
                    images.append(img)
        notes = slide.notes_slide.notes_text_frame.text.strip() if slide.has_notes_slide else ""
        slides.append({"no": no, "title": title, "text": "\n".join(texts), "tables": tables, "notes": notes,
                       "images": images})
    return {"slides": slides}


def xlsx(path: Path, max_rows: int, rows_per_atom: int) -> dict[str, Any]:
    """An Excel workbook's sheets, as blocks of rows (up to `max_rows` per sheet)."""
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    sheets = []
    try:
        for ws in wb.worksheets:
            rows: list[list[str]] = []
            truncated = False
            for r in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v) for v in r]
                if any(c.strip() for c in cells):
                    rows.append(cells)
                if len(rows) > max_rows:
                    truncated = True
                    break
            if not rows:
                continue
            width = max(len(r) for r in rows)
            while width > 1 and all(len(r) < width or not r[width - 1].strip() for r in rows):
                width -= 1                               # trailing empty columns
            rows = [r[:width] for r in rows]
            header, body = rows[0], rows[1:]
            blocks = [(i + 2, markdown_table([header] + body[i:i + rows_per_atom]))
                      for i in range(0, max(len(body), 1), rows_per_atom)]
            sheets.append({"name": ws.title, "rows": len(body), "blocks": blocks, "truncated": truncated})
    finally:
        wb.close()
    return {"sheets": sheets}
