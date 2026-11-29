"""Layout repair for OCR'd pages and borderless tables.

recover_lines   OCR detectors miss lines (low contrast, a line squeezed against the next one).
                Find horizontal bands of ink that no OCR box covers and read just those strips.
ocr_tables      Rebuild tables from OCR boxes on scans: group boxes into rows by height, keep runs
                of rows whose cells line up in the same columns, emit markdown.
pdf_tables      Digital PDFs (pdfplumber pages): ruled tables from their lines, borderless ones by aligning
                text segments with the same row/column logic as ocr_tables. Cheap checks gate both.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import numpy as np

_WORDISH = re.compile(r"[A-Za-z0-9]+|[^A-Za-z0-9]+")


def respace(text: str, min_run: int = 12) -> str:
    """OCR models often drop the spaces between words ("Thedepositwillbereturned"), which breaks
    keyword search and confuses embeddings. Re-split long letter runs with English word frequencies.
    Codes (digits mixed with capitals, no lowercase: GSTIN29ABCDE1234F1Z5) are left untouched."""
    import wordninja
    out = []
    for seg in _WORDISH.findall(text):
        code = any(c.isdigit() for c in seg) and not any(c.islower() for c in seg)
        if len(seg) >= min_run and seg.isalnum() and not code:
            seg = " ".join(wordninja.split(seg))
        out.append(seg)
    joined = "".join(out)
    return re.sub(r"(?<=[a-z])(?=[A-Z][a-z])|(?<=[,.;:])(?=[A-Za-z])", " ", joined) if joined != text else text


def markdown_table(rows: list[list[str]]) -> str:
    """Rows as a markdown table, the first row as the header, short rows padded."""
    width = max(len(r) for r in rows)
    rows = [[(c or "").replace("|", "/").replace("\n", " ").strip() for c in r] + [""] * (width - len(r)) for r in rows]
    head, *body = rows
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * width] + ["| " + " | ".join(r) + " |" for r in body])


def _y_range(box: list[list[int]]) -> tuple[float, float]:
    ys = [p[1] for p in box]
    return min(ys), max(ys)


def recover_lines(image: Any, lines: list[dict[str, Any]], read: Callable[..., list[dict[str, Any]]],
                  min_band_px: int = 10) -> list[dict[str, Any]]:
    """Return OCR lines for ink bands the first pass missed (empty if it missed nothing).
    Only meaningful on light pages (scans, page renders); dark photos are ink everywhere."""
    gray = np.asarray(image.convert("L"), dtype=np.uint8)
    if gray.mean() < 170:
        return []
    h, w = gray.shape
    ink = gray < min(150, int(gray.mean()) - 50)
    rows = ink.sum(axis=1) > max(3, w * 0.004)
    covered = np.zeros(h, dtype=bool)
    for line in lines:
        y0, y1 = _y_range(line["box"])
        covered[max(0, int(y0) - 2):min(h, int(y1) + 3)] = True
    found: list[dict[str, Any]] = []
    y = 0
    while y < h:
        if not rows[y]:
            y += 1
            continue
        start = y
        while y < h and rows[y]:
            y += 1
        band = slice(start, y)
        if y - start >= min_band_px and covered[band].mean() < 0.3:      # ink with (almost) no OCR box on it
            top, bottom = max(0, start - 6), min(h, y + 6)
            strip = image.crop((0, top, w, bottom))
            for line in read(strip, offset=(0, top)):
                found.append({**line, "recovered": True})
    return found


def ocr_tables(lines: list[dict[str, Any]], min_rows: int = 3) -> list[list[list[str]]]:
    """Tables hidden in OCR output: runs of >= min_rows rows that split into the same columns."""
    if len(lines) < min_rows * 2:
        return []
    items = []
    for line in lines:
        xs = [p[0] for p in line["box"]]
        y0, y1 = _y_range(line["box"])
        items.append({"text": line["text"], "x0": min(xs), "x1": max(xs), "yc": (y0 + y1) / 2, "h": y1 - y0})
    med_h = float(np.median([i["h"] for i in items])) or 10.0
    items.sort(key=lambda i: i["yc"])
    rows: list[list[dict[str, Any]]] = []
    for it in items:                                   # same row if vertical centres are within half a line
        if rows and abs(rows[-1][0]["yc"] - it["yc"]) < med_h * 0.5:
            rows[-1].append(it)
        else:
            rows.append([it])
    rows = [sorted(r, key=lambda i: i["x0"]) for r in rows]

    tables: list[list[list[str]]] = []
    run: list[list[dict[str, Any]]] = []
    def flush() -> None:
        if len(run) >= min_rows:
            tables.append([[c["text"] for c in r] for r in run])
    for r in rows:
        if len(r) >= 2 and (not run or _same_columns(run[0], r, med_h)):
            run.append(r)
        else:
            flush()
            run = [r] if len(r) >= 2 else []
    flush()
    return tables


def _same_columns(a: list[dict[str, Any]], b: list[dict[str, Any]], tol: float) -> bool:
    if len(a) != len(b):
        return False
    return all(abs(x["x0"] - y["x0"]) < tol * 3 or abs(x["x1"] - y["x1"]) < tol * 3 for x, y in zip(a, b))


def horizontal_rules(page: Any, min_width: float = 60.0) -> int:
    """Long horizontal lines on the page (tables from Word, Excel and LaTeX draw them)."""
    n = sum(1 for ln in page.lines if abs(ln["top"] - ln["bottom"]) < 1 and ln["x1"] - ln["x0"] >= min_width)
    n += sum(1 for r in page.rects if r["bottom"] - r["top"] < 2 and r["x1"] - r["x0"] >= min_width)   # thin filled bars
    return n


def pdf_tables(page: Any) -> list[list[list[str]]]:
    """Tables on a digital PDF page, ruled or borderless. Only pages that can hold a table are searched:
    3+ horizontal rules, or rows that split into 3+ columns."""
    ruled = horizontal_rules(page) >= 3
    if not (ruled or looks_tabular(page)):
        return []
    found: list[list[list[str]]] = []
    if ruled:
        try:
            found = [[[(c or "").strip() for c in r] for r in t.extract()] for t in page.find_tables()]
        except Exception:  # detection is best effort; the text still gets indexed
            found = []
    if not found:
        found = ocr_tables(text_segments(page))
    out = []
    for rows in found:
        rows = [r for r in rows if any(r)]
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            out.append(rows)
    return out


def text_segments(page: Any, gap_pt: float = 9.0) -> list[dict[str, Any]]:
    """Words joined into runs on each line, split where the gap is wider than a space or two: in a
    borderless table each run is one cell. Shaped like OCR lines, so ocr_tables can rebuild the rows."""
    lines: dict[int, list[dict[str, Any]]] = {}
    for w in page.extract_words(keep_blank_chars=False, use_text_flow=False):
        lines.setdefault(round(w["bottom"] / 3), []).append(w)
    segments = []
    for words in lines.values():
        words.sort(key=lambda w: w["x0"])
        run = [words[0]]
        for w in words[1:] + [None]:
            if w is not None and w["x0"] - run[-1]["x1"] <= gap_pt:
                run.append(w)
                continue
            x0, x1 = run[0]["x0"], run[-1]["x1"]
            top, bottom = min(r["top"] for r in run), max(r["bottom"] for r in run)
            segments.append({"text": " ".join(r["text"] for r in run),
                             "box": [[x0, top], [x1, top], [x1, bottom], [x0, bottom]]})
            if w is not None:
                run = [w]
    return segments


def looks_tabular(page: Any, min_rows: int = 3, gap_pt: float = 15.0) -> bool:
    """Cheap check before the alignment search: at least `min_rows` text rows that split into 3+ columns
    (two wide gaps). Two-column page layouts have one gap per row, so they don't count."""
    rows: dict[int, list[tuple[float, float]]] = {}
    for w in page.extract_words():
        rows.setdefault(round(w["bottom"] / 3), []).append((w["x0"], w["x1"]))
    gappy = 0
    for spans in rows.values():
        spans.sort()
        if sum(1 for a, b in zip(spans, spans[1:]) if b[0] - a[1] > gap_pt) >= 2:
            gappy += 1
    return gappy >= min_rows
