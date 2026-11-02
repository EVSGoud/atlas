"""Search page for the library demo, backed by atlas.library (SQLite + FTS5 + sqlite-vec).

    python examples/library_demo/build.py        # first time (incremental afterwards)
    python examples/library_demo/serve.py        # http://127.0.0.1:8765, watches the folder for changes
"""
from __future__ import annotations

import io
import logging
import pathlib
import sys
import webbrowser
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "src"), str(HERE)]

import uvicorn  # noqa: E402
from build import CONFIG  # noqa: E402
from fastapi import FastAPI, HTTPException, Query  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, Response  # noqa: E402

from atlas.library import Library, LibraryConfig  # noqa: E402

log = logging.getLogger("library-demo")
STOP = {"the", "and", "for", "how", "much", "what", "where", "when", "which", "with", "from", "that",
        "this", "are", "was", "has", "have", "you", "your", "our", "about", "all", "any", "can", "did"}
lib = Library(LibraryConfig(**CONFIG))
app = FastAPI(title="Atlas library demo")
changes: list[str] = []


def label(path: str) -> str:
    p = pathlib.Path(path)
    root = lib.indexer.root_of(p)
    return p.relative_to(root).as_posix() if root else p.name


def terms(q: str) -> list[str]:
    return [t for t in q.lower().replace('"', " ").split() if len(t) > 2 and t not in STOP]


def png(img: Any) -> Response:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")


def highlight(img: Any, lines: list[dict[str, Any]], q: str, scale: float = 1.0) -> Any:
    from PIL import Image, ImageDraw
    ts = terms(q)
    img = img.convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for line in lines:
        if any(t in line["text"].lower().replace(" ", "") for t in ts):      # OCR often drops spaces
            draw.polygon([(x * scale, y * scale) for x, y in line["box"]], fill=(255, 214, 0, 110),
                         outline=(230, 120, 0, 255), width=3)
    return Image.alpha_composite(img, overlay)


@app.on_event("startup")
def start_watching() -> None:
    def note(r: Any) -> None:
        changes.append(r.summary())
        log.warning("library changed: %s", r.summary())
    lib.watch(initial_scan=True, on_change=note, rescan_s=600)


@app.on_event("shutdown")
def stop() -> None:
    lib.close()


@app.get("/", response_class=HTMLResponse)
def page() -> str:
    return (HERE / "index.html").read_text(encoding="utf-8")


@app.get("/api/search")
def search(q: str = Query(min_length=1, max_length=300), rerank: bool = True) -> dict[str, Any]:
    out = lib.search(q, k=8, rerank=rerank)
    for r in out["results"]:
        r["label"] = label(r["path"])
    return out


@app.get("/api/files")
def files() -> dict[str, Any]:
    rows = [{"id": f.id, "label": label(f.path), "kind": f.kind, "route": f.route, "notes": f.notes,
             "status": f.status, "error": f.error, "seconds": f.seconds} for f in lib.store.files()]
    return {"stats": lib.stats(), "files": rows, "changes": changes[-10:]}


@app.get("/preview/{atom_id}")
def preview(atom_id: int, q: str = "") -> Response:
    from PIL import Image
    a = lib.store.atom(atom_id)
    if a is None:
        raise HTTPException(404)
    if a["kind"] in ("figure", "frame"):                                 # stored with the atom
        blob = lib.store.blob(atom_id)
        if not blob:
            raise HTTPException(404)
        return Response(blob, media_type="image/png" if blob[:4] == b"\x89PNG" else "image/jpeg")
    path = pathlib.Path(a["path"])
    if not path.is_file():
        raise HTTPException(404, "file moved or deleted; the watcher will catch up")
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        import pypdfium2 as pdfium
        index = (a["page"] or 1) - 1
        doc = pdfium.PdfDocument(str(path))
        try:
            if a["locator"].get("ocr"):                                  # scanned page: OCR boxes
                dpi = a["locator"].get("dpi", 150)
                return png(highlight(doc[index].render(scale=dpi / 72).to_pil(), a["locator"]["ocr"], q))
            img = doc[index].render(scale=100 / 72).to_pil()
        finally:
            doc.close()
        with pdfplumber.open(str(path)) as pl:                           # text layer: word highlights
            words = [{"text": w["text"], "box": [[w["x0"], w["top"]], [w["x1"], w["top"]], [w["x1"], w["bottom"]],
                                                 [w["x0"], w["bottom"]]]} for w in pl.pages[index].extract_words()]
        return png(highlight(img, words, q, scale=100 / 72))
    if a["kind"] == "ocr":
        from PIL import ImageOps
        with Image.open(path) as raw:
            return png(highlight(ImageOps.exif_transpose(raw), a["locator"]["ocr"], q))
    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}:
        return FileResponse(path)
    raise HTTPException(404)                          # text, office, audio: the page shows the snippet or a player


@app.get("/file/{file_id}")
def original(file_id: int) -> Response:
    f = lib.store.file_by_id(file_id)
    if f is None or not pathlib.Path(f.path).is_file():
        raise HTTPException(404)
    return FileResponse(f.path)


if __name__ == "__main__":
    if "--no-browser" not in sys.argv:
        webbrowser.open("http://127.0.0.1:8765")
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
