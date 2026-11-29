"""Turn one file into atoms (no database here).

Images go through the router first: metadata -> zero-shot labels from the image embedding ->
text-area detector. Every image gets an image-space vector whatever the router decides; the
route only chooses the extras (OCR, captions). PDFs are parsed from their text layer and only
pages without one are OCR'd (with a recovery pass for missed lines and table rebuilding).
Office files are parsed structurally; audio is transcribed; video becomes keyframes + transcript.
"""
from __future__ import annotations

import io
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from atlas.library import layout, media, office
from atlas.library.config import AUDIO_EXT, IMAGE_EXT, OFFICE_EXT, PDF_EXT, TEXT_EXT, VIDEO_EXT, LibraryConfig
from atlas.library.models import ModelHub

log = logging.getLogger("atlas.library")

ROUTER_PROMPTS = {
    "photo": ["a photo of a person", "a photo of an animal", "a landscape photo", "a photo of food",
              "a photo of a city street", "a photo of a room", "a photo of a car", "a photo of a celebration"],
    "screenshot": ["a screenshot of a computer screen", "a screenshot of a phone app", "a settings window"],
    "document": ["a photo of a paper document", "a scanned page of text", "a shop receipt", "a printed letter"],
    "chart": ["a bar chart", "a line graph", "a chart with axes", "a diagram"],
}
TAGS = ("dog cat bird horse animal pet person people child crowd family beach sea ocean sand sky clouds sunset "
        "mountain snow lake river forest tree flower garden park city street night neon lights building house "
        "car vintage-car red-car bus train road bicycle food plate curry rice bread cake birthday candles "
        "dessert coffee tea drink kitchen restaurant table sofa bed room office meeting presentation projector "
        "screen laptop computer phone whiteboard document receipt paper text book chart graph diagram map "
        "sign logo water rain winter summer celebration party festival indoor outdoor").split()
CAPTIONED = {"photo", "photo_with_text", "chart"}      # documents and screenshots are read by OCR instead


@dataclass
class Draft:
    kind: str                         # chunk | table | ocr | caption | tags | photo | figure | frame | transcript
    text: str = ""
    page: int | None = None
    locator: dict[str, Any] = field(default_factory=dict)
    image: Any = None                 # PIL image to embed into the image space
    image_vec: np.ndarray | None = None   # already embedded (photos are embedded once, for the router)
    blob: bytes | None = None         # JPEG/PNG kept for previews (figures, video frames)


@dataclass
class Extracted:
    kind: str                         # pdf | image | text | docx | pptx | xlsx | audio | video
    route: dict[str, Any]
    notes: list[str]
    drafts: list[Draft]


def _jpeg(img: Any, max_side: int = 960) -> bytes:
    img = img.copy()
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class Extractor:
    def __init__(self, cfg: LibraryConfig, hub: ModelHub) -> None:
        self.cfg, self.hub = cfg, hub
        self._router: tuple[np.ndarray, list[str]] | None = None
        self._tags: np.ndarray | None = None

    def extract(self, path: Path, label: str) -> Extracted:
        """Turn one file into atoms, by its kind: PDF, image, text, Word, PowerPoint, Excel, audio or video."""
        ext = path.suffix.lower()
        if ext in PDF_EXT:
            return self.pdf(path, label)
        if ext in IMAGE_EXT:
            return self.image(path, label)
        if ext in TEXT_EXT:
            return self.text(path, label)
        if ext in OFFICE_EXT:
            return {".docx": self.docx, ".pptx": self.pptx, ".xlsx": self.xlsx}[ext](path, label)
        if ext in AUDIO_EXT:
            return self.audio(path, label)
        if ext in VIDEO_EXT:
            return self.video(path, label)
        raise ValueError(f"unsupported file type {ext}")

    @property
    def caption_figures(self) -> bool:
        """Figures inside documents are captioned only on a GPU (on CPU it would dominate indexing)."""
        return self.cfg.captions and self.hub.device == "cuda"

    def _figure(self, label: str, img: Any, page: int | None, where: str) -> list[Draft]:
        drafts = [Draft("figure", page=page, image=img, blob=_jpeg(img))]
        if self.caption_figures:
            drafts.append(Draft("caption", f"{label} › {where} figure: {self.hub.caption(img, fast=True)}", page=page))
        return drafts

    def _ocr_document(self, label: str, img: Any, page: int | None, prefix: str,
                      locator: dict[str, Any]) -> tuple[list[Draft], int, int]:
        """OCR a document image with the recovery pass, plus any tables rebuilt from the boxes."""
        lines = self.hub.read_text(img)
        recovered = layout.recover_lines(img, lines, self.hub.read_text)
        lines = sorted(lines + recovered, key=lambda line: (min(p[1] for p in line["box"]), min(p[0] for p in line["box"])))
        drafts = []
        body = "\n".join(line["text"] for line in lines)
        if body.strip():
            drafts.append(Draft("ocr", f"{label} › {prefix}:\n{body}", page=page, locator={**locator, "ocr": lines}))
        tables = layout.ocr_tables(lines)
        for rows in tables:
            drafts.append(Draft("table", f"{label} › {prefix} › table:\n{layout.markdown_table(rows)}", page=page))
        return drafts, len(recovered), len(tables)

    # ================================================================ text
    def text(self, path: Path, label: str) -> Extracted:
        """A plain text file, in chunks."""
        body = path.read_text(encoding="utf-8", errors="replace")
        drafts = [Draft("chunk", f"{label} › {c}") for c in chunk(body, self.cfg.chunk_chars)]
        return Extracted("text", {"class": "text"}, [f"{len(drafts)} chunks, read directly"], drafts)

    # ================================================================ images
    def image(self, path: Path, label: str) -> Extracted:
        """An image: sorted into photo, document, screenshot or chart, then captioned or read by OCR, with tags and
        camera details."""
        from PIL import Image, ImageOps
        with Image.open(path) as raw:
            img = ImageOps.exif_transpose(raw).convert("RGB")
            exif = exif_info(raw)
        vec = self.hub.embed_images([img])[0]
        route = self.route(path, img, vec, exif)
        drafts = [Draft("photo", image_vec=vec), Draft("tags", f"{label} › image tags: {', '.join(self.tags(vec))}")]
        notes = []
        if self.cfg.captions and route["class"] in CAPTIONED:
            cap = self.hub.caption(img)
            drafts.append(Draft("caption", f"{label} › photo: {cap}"))
            notes.append(f"caption: {cap}")
        if route["class"] == "photo":
            notes.append("OCR skipped (photo without much text)")
        elif route["class"] in ("scan", "document_photo", "screenshot"):
            ocr, recovered, tables = self._ocr_document(label, img, None, "text in image", {})
            drafts += ocr
            notes.append(f"OCR read {len(ocr[0].locator['ocr']) if ocr else 0} lines"
                         + (f" ({recovered} recovered by the second pass)" if recovered else "")
                         + (f", rebuilt {tables} tables" if tables else ""))
        else:
            lines = self.hub.read_text(img)
            if lines:
                drafts.append(Draft("ocr", f"{label} › text in image:\n" + "\n".join(x["text"] for x in lines),
                                    locator={"ocr": lines}))
            notes.append(f"OCR read {len(lines)} lines")
        return Extracted("image", route, notes, drafts)

    def route(self, path: Path, img: Any, vec: np.ndarray, exif: dict[str, str]) -> dict[str, Any]:
        """Decide what kind of image this is from its metadata, its file name, zero-shot labels and how much text it
        has: the kind, and the signals behind it."""
        signals = []                                                            # ① metadata
        if exif.get("make"):
            signals.append(f"camera metadata: {exif['make']} {exif.get('model', '')}".strip())
        named_screenshot = bool(re.search(r"screen ?shot|screen_?cap", path.name, re.I))
        if named_screenshot:
            signals.append("file name says screenshot")
        prompt_vecs, labels = self.router_prompts()                            # ② zero-shot labels
        votes: dict[str, float] = {}
        for label, p in zip(labels, self.hub.match_prob(prompt_vecs @ vec)):
            votes[label] = max(votes.get(label, 0.0), float(p))
        total = sum(votes.values()) or 1.0
        votes = {k: round(v / total, 3) for k, v in sorted(votes.items(), key=lambda kv: -kv[1])}
        ratio, boxes = self.hub.text_boxes(img)                                 # ③ text detector
        signals.append(f"text covers {ratio:.1%} of the image ({boxes} text boxes)")

        top = next(iter(votes))
        if named_screenshot or (top == "screenshot" and not exif.get("make")):
            cls = "screenshot"
        elif top == "chart" and ratio < 0.25 and not exif.get("make"):    # a camera shot is a photo of something
            cls = "chart"
        elif (ratio > 0.08 and boxes >= 3) or top == "document":           # one big "box" is a shape, not text
            cls = "document_photo" if exif.get("make") else "scan"
        else:
            cls = "photo_with_text" if boxes >= 3 and ratio > 0.01 else "photo"
        return {"class": cls, "labels": votes, "text_ratio": round(ratio, 4), "text_boxes": boxes,
                "signals": signals, "exif": exif}

    def router_prompts(self) -> tuple[np.ndarray, list[str]]:
        """The image-text vectors for the kinds of image, made once."""
        if self._router is None:
            prompts = [p for ps in ROUTER_PROMPTS.values() for p in ps]
            self._router = (self.hub.embed_image_queries(prompts), [c for c, ps in ROUTER_PROMPTS.items() for _ in ps])
        return self._router

    def tags(self, vec: np.ndarray, k: int = 6) -> list[str]:
        """The labels that best describe an image, from its vector."""
        if self._tags is None:
            self._tags = self.hub.embed_image_queries([f"a photo of {t.replace('-', ' ')}" for t in TAGS])
        return [TAGS[i].replace("-", " ") for i in np.argsort(-(self._tags @ vec))[:k]]

    # ================================================================ PDFs
    def pdf(self, path: Path, label: str) -> Extracted:
        """pypdfium2 reads the text layer, renders scanned pages for OCR and hands over embedded figures;
        pdfplumber (word positions, ruling lines) looks for tables on pages that can hold one."""
        import pdfplumber
        import pypdfium2 as pdfium
        drafts: list[Draft] = []
        ocr_pages = tables = figures = recovered = 0
        doc, plumber = pdfium.PdfDocument(str(path)), None
        try:
            pages = len(doc)
            for i in range(pages):
                page, no = doc[i], i + 1
                text = page.get_textpage().get_text_bounded().replace("\r\n", "\n")
                if len(text.strip()) < 30:                          # no text layer: OCR this page only
                    img = page.render(scale=self.cfg.scan_dpi / 72).to_pil().convert("RGB")
                    ocr, rec, tabs = self._ocr_document(label, img, no, f"page {no} (scanned)", {"dpi": self.cfg.scan_dpi})
                    drafts += ocr
                    ocr_pages, recovered, tables = ocr_pages + 1, recovered + rec, tables + tabs
                    continue
                plumber = plumber or pdfplumber.open(str(path))
                for rows in layout.pdf_tables(plumber.pages[i]):                  # ruled or borderless
                    drafts.append(Draft("table", f"{label} › page {no} › table:\n{layout.markdown_table(rows)}", page=no))
                    tables += 1
                for c in chunk(text, self.cfg.chunk_chars):
                    drafts.append(Draft("chunk", f"{label} › page {no}:\n{c}", page=no))
                for img in _pdf_images(page):
                    if figures >= self.cfg.max_pdf_figures:
                        break
                    drafts += self._figure(label, img, no, f"page {no}")
                    figures += 1
        finally:
            if plumber is not None:
                plumber.close()
            doc.close()
        cls = "scanned pdf" if ocr_pages == pages else "digital pdf"
        notes = [f"{pages - ocr_pages} of {pages} pages parsed from the text layer"
                 + (f", {ocr_pages} OCR'd at {self.cfg.scan_dpi} dpi" if ocr_pages else "")
                 + (f" ({recovered} lines recovered by the second pass)" if recovered else ""),
                 f"{tables} tables → markdown, {figures} figures → image space"
                 + (" (captioned)" if figures and self.caption_figures else "")]
        return Extracted("pdf", {"class": cls, "pages": pages}, notes, drafts)

    # ================================================================ Office
    def docx(self, path: Path, label: str) -> Extracted:
        """A Word document: sections under their heading path, tables, and pictures."""
        d = office.docx(path)
        drafts: list[Draft] = []
        meta = " · ".join(f"{k}: {v}" for k, v in d["meta"].items())
        for heading, body in d["sections"]:
            where = f"{label} › {heading}" if heading else label
            for c in chunk(body, self.cfg.chunk_chars):
                drafts.append(Draft("chunk", f"{where}:\n{c}"))
        if meta and drafts:
            drafts[0].text += f"\n({meta})"
        for heading, md in d["tables"]:
            drafts.append(Draft("table", f"{label}{' › ' + heading if heading else ''} › table:\n{md}"))
        for img in d["images"][: self.cfg.max_pdf_figures]:
            drafts += self._figure(label, img, None, "embedded")
        notes = [f"{len(d['sections'])} sections, {len(d['tables'])} tables, {len(d['images'])} pictures"]
        return Extracted("docx", {"class": "word document"}, notes, drafts)

    def pptx(self, path: Path, label: str) -> Extracted:
        """A PowerPoint deck: each slide with its speaker notes, and pictures."""
        d = office.pptx(path)
        drafts: list[Draft] = []
        pictures = 0
        for s in d["slides"]:
            body = "\n".join(x for x in (s["title"], s["text"]) if x)
            if s["notes"]:
                body += f"\n[speaker notes] {s['notes']}"
            if body.strip():
                drafts.append(Draft("chunk", f"{label} › slide {s['no']}:\n{body}", page=s["no"]))
            for md in s["tables"]:
                drafts.append(Draft("table", f"{label} › slide {s['no']} › table:\n{md}", page=s["no"]))
            for img in s["images"]:
                if pictures < self.cfg.max_pdf_figures:
                    drafts += self._figure(label, img, s["no"], f"slide {s['no']}")
                    pictures += 1
        notes = [f"{len(d['slides'])} slides, {pictures} pictures, "
                 f"{sum(1 for s in d['slides'] if s['notes'])} with speaker notes"]
        return Extracted("pptx", {"class": "presentation", "pages": len(d["slides"])}, notes, drafts)

    def xlsx(self, path: Path, label: str) -> Extracted:
        """An Excel workbook: each sheet as markdown tables, the header row repeated in every block."""
        d = office.xlsx(path, self.cfg.max_sheet_rows, self.cfg.sheet_rows_per_atom)
        drafts: list[Draft] = []
        for sh in d["sheets"]:
            for first_row, md in sh["blocks"]:
                last = min(first_row + self.cfg.sheet_rows_per_atom - 1, sh["rows"] + 1)
                drafts.append(Draft("table", f"{label} › sheet {sh['name']} (rows {first_row}-{last}):\n{md}",
                                    locator={"sheet": sh["name"], "rows": [first_row, last]}))
        notes = [", ".join(f"{s['name']}: {s['rows']} rows" + (" (truncated)" if s["truncated"] else "")
                           for s in d["sheets"]) or "empty workbook"]
        return Extracted("xlsx", {"class": "spreadsheet", "sheets": len(d["sheets"])}, notes, drafts)

    # ================================================================ audio / video
    def _transcript(self, path: Path, label: str) -> tuple[list[Draft], int]:
        segs = self.hub.transcribe(media.load_audio(path))
        drafts = [Draft("transcript", f"{label} › {media.clock(w['start'])}–{media.clock(w['end'])}: {w['text']}",
                        locator={"start": round(w["start"], 2), "end": round(w["end"], 2)})
                  for w in media.windows(segs, self.cfg.transcript_window_s)]
        return drafts, len(segs)

    def _meta(self, label: str, info: dict[str, Any], kind: str) -> Draft:
        tags = {k: v for k, v in info["tags"].items() if k in ("title", "artist", "album", "comment", "creation_time")}
        bits = [f"{kind}, {media.clock(info['duration'])} long"] + [f"{k}: {v}" for k, v in tags.items()]
        return Draft("tags", f"{label} › {', '.join(bits)}")

    def audio(self, path: Path, label: str) -> Extracted:
        """An audio file: a time-stamped transcript (Whisper), in windows."""
        info = media.probe(path)
        drafts, segs = self._transcript(path, label)
        drafts.insert(0, self._meta(label, info, "audio"))
        notes = [f"{media.clock(info['duration'])} long; Whisper: {segs} segments → {len(drafts) - 1} transcript windows"
                 if segs else f"{media.clock(info['duration'])} long; no speech found"]
        return Extracted("audio", {"class": "audio", "duration": info["duration"], "speech": bool(segs)}, notes, drafts)

    def video(self, path: Path, label: str) -> Extracted:
        """A video: a keyframe per shot (captioned and OCR'd) and a time-stamped transcript, so results jump to the moment."""
        info = media.probe(path)
        frames = media.keyframes(path, threshold=self.cfg.video_scene_threshold, max_gap_s=self.cfg.video_max_gap_s,
                                 max_frames=self.cfg.video_max_frames)
        drafts: list[Draft] = [self._meta(label, info, "video")]
        ocr_frames = 0
        for t, img in frames:
            at = media.clock(t)
            drafts.append(Draft("frame", image=img, blob=_jpeg(img), locator={"t": round(t, 2)}))
            if self.cfg.captions:
                drafts.append(Draft("caption", f"{label} › at {at}: {self.hub.caption(img)}", locator={"t": round(t, 2)}))
            ratio, boxes = self.hub.text_boxes(img)
            if boxes >= 3 and ratio > 0.02:                            # slides, titles, signs on screen
                lines = self.hub.read_text(img)
                if lines:
                    drafts.append(Draft("ocr", f"{label} › on screen at {at}:\n" + "\n".join(x["text"] for x in lines),
                                        locator={"t": round(t, 2), "ocr": lines}))
                    ocr_frames += 1
        speech: list[Draft] = []
        segs = 0
        if info["has_audio"]:
            speech, segs = self._transcript(path, label)
            drafts += speech
        notes = [f"{media.clock(info['duration'])} long; {len(frames)} keyframes (shot changes)"
                 + (" with captions" if self.cfg.captions else "") + (f", text on screen in {ocr_frames}" if ocr_frames else ""),
                 f"Whisper: {segs} segments → {len(speech)} transcript windows" if segs else "no speech found"]
        return Extracted("video", {"class": "video", "duration": info["duration"], "keyframes": len(frames),
                                   "speech": bool(segs)}, notes, drafts)


def _pdf_images(page: Any) -> Iterator[Any]:
    """Embedded pictures big enough to be figures (not icons or rules), as RGB PIL images."""
    import pypdfium2.raw as pdfium_c
    for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=3):
        try:
            w, h = obj.get_px_size()
            if w < 200 or h < 150:
                continue
            yield obj.get_bitmap(render=True).to_pil().convert("RGB")     # rendered: colour spaces and masks applied
        except Exception as e:  # an unusual image: skip the figure, keep the page
            log.debug("skipped a PDF figure: %s", e)


def exif_info(img: Any) -> dict[str, str]:
    """An image's camera make, model and date taken, from its EXIF data."""
    ex = img.getexif()
    return {k: str(ex.get(t)).strip("\x00 ") for k, t in (("make", 0x010F), ("model", 0x0110), ("taken", 0x0132))
            if ex.get(t)}


def chunk(text: str, size: int) -> list[str]:
    """Split by paragraphs into ~size-character chunks; very long paragraphs get a small overlap."""
    paras, out, cur = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()], [], ""
    for p in paras:
        if cur and len(cur) + len(p) > size:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
        while len(cur) > size * 1.5:
            out.append(cur[:size])
            cur = cur[size - 100:]
    if cur:
        out.append(cur)
    return out
