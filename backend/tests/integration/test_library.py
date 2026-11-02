"""The library end to end with the real models (bge, SigLIP 2, Florence-2, cross-encoder,
RapidOCR) on generated files: routing, storage, retrieval, incremental updates, the watcher
and the Atlas tool. Slow on CPU (models load once per module); run with: pytest -m models
"""
import shutil
import time
from pathlib import Path

import pytest

pytest.importorskip("sqlite_vec")
pytest.importorskip("transformers")

from atlas.library import Library, LibraryConfig  # noqa: E402
from atlas.library.store import ModelMismatch  # noqa: E402
from examples.library_demo import pdfs  # noqa: E402

pytestmark = pytest.mark.models


# ---------------------------------------------------------------------- fixture files
def font(size):
    from PIL import ImageFont
    for name in ("arial.ttf", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def make_files(root: Path) -> None:
    from PIL import Image, ImageDraw, ImageFilter
    for sub in ("notes", "docs", "images"):
        (root / sub).mkdir(parents=True)
    (root / "notes" / "rent.md").write_text(
        "# Flat\n\nRent of INR 28,000 is paid on the 5th of every month by bank transfer to Mr. Rao.\n")

    rows = [("Region", "Units", "Revenue"), ("South", "1200", "4.8 crore"), ("North", "650", "2.1 crore"),
            ("West", "900", "3.3 crore")]
    x0, y0, cw, rh = 60, 160, 150, 28                       # a digital PDF with a ruled table, like a Word export
    cells = [(x0 + j * cw + 8, y0 + i * rh + 19, cell, 11) for i, row in enumerate(rows) for j, cell in enumerate(row)]
    rules = [((x0, y0 + i * rh), (x0 + 3 * cw, y0 + i * rh)) for i in range(len(rows) + 1)]
    rules += [((x0 + j * cw, y0), (x0 + j * cw, y0 + len(rows) * rh)) for j in range(4)]
    pdfs.text_pdf(root / "docs" / "solar_report.pdf", [
        (60, 80, "Quarterly solar report", 20),
        (60, 120, "Rooftop solar panel sales grew forty percent this quarter, led by the southern region.", 11),
        *cells], rules)

    pdfs.scan_pdf(root / "docs" / "agreement_scan.pdf", [      # a scan: the page is only a picture
        (60, 120, "RENTAL AGREEMENT\n\nSecurity deposit: INR 75,000 refundable\nNotice period: two months", 16)],
        lineheight=1.8)

    receipt = Image.new("RGB", (900, 1200), "#7a5230")      # a phone photo OF a receipt
    paper = Image.new("RGB", (520, 820), "#fbfaf5")
    d = ImageDraw.Draw(paper)
    for i, line in enumerate(["BLUE TOKAI COFFEE", "Indiranagar, Bengaluru", "-" * 22, "Cold brew x2   360.00",
                              "Croissant x1    90.00", "-" * 22, "TOTAL INR      450.00", "Paid by card"]):
        d.text((30, 40 + i * 90), line, fill="#222222", font=font(34))
    receipt.paste(paper.rotate(3, expand=True, fillcolor="#7a5230"), (180, 170))
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "Google", "Pixel 8"
    receipt.filter(ImageFilter.GaussianBlur(0.6)).save(root / "images" / "IMG_0042.jpg", quality=90, exif=exif)

    shot = Image.new("RGB", (1366, 768), "#f3f3f3")         # a settings screenshot
    d = ImageDraw.Draw(shot)
    d.rectangle([0, 0, 1366, 40], fill="#202020")
    d.text((20, 70), "Network & internet  >  Wi-Fi  >  HomeNet", fill="#111111", font=font(32))
    for i, (k, v) in enumerate([("SSID", "HomeNet"), ("Wi-Fi password", "tiger-Lotus-42"), ("Band", "5 GHz")]):
        d.rectangle([60, 160 + i * 90, 1300, 230 + i * 90], fill="white", outline="#cccccc")
        d.text((80, 178 + i * 90), k, fill="#555555", font=font(28))
        d.text((700, 178 + i * 90), v, fill="#111111", font=font(30))
    shot.save(root / "images" / "Screenshot 2026-01-02 101500.png")

    def phone_photo(img, name):                              # sensor noise + camera metadata, like a real shot
        import numpy as np
        arr = np.asarray(img.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.int16)
        arr = arr + np.random.default_rng(1).integers(-18, 18, arr.shape)
        out = Image.fromarray(arr.clip(0, 255).astype("uint8"))
        ex = Image.Exif()
        ex[0x010F], ex[0x0110] = "samsung", "Galaxy S24"
        out.save(root / "images" / name, quality=90, exif=ex)

    ball = Image.new("RGB", (800, 600))                      # red ball on grass
    d = ImageDraw.Draw(ball)
    for y in range(600):
        d.line([(0, y), (800, y)], fill=(40 + y // 12, 110 + y // 8, 40))
    for i in range(4000):                                    # blades of grass
        x, y = (i * 7919) % 800, (i * 104729) % 600
        d.line([(x, y), (x + (i % 5) - 2, y - 6 - i % 9)], fill=(30 + i % 40, 120 + i % 70, 30), width=1)
    d.ellipse([300, 360, 500, 400], fill=(25, 60, 25))      # shadow
    for r in range(100, 0, -2):
        d.ellipse([400 - r - 10 + r // 3, 270 - r + r // 3, 400 + r - 10, 270 + r], fill=(min(255, 140 + (100 - r)), 18, 18))
    phone_photo(ball, "IMG_0101.jpg")

    sunset = Image.new("RGB", (800, 600))                    # sunset over the sea
    d = ImageDraw.Draw(sunset)
    for y in range(330):
        d.line([(0, y), (800, y)], fill=(255, 120 + y // 4, 60 + y // 6))
    d.ellipse([330, 230, 470, 370], fill=(255, 220, 120))
    for y in range(330, 600):
        d.line([(0, y), (800, y)], fill=(20, 60 + (y - 330) // 6, 120 + (y - 330) // 5))
    for i in range(300):                                     # glitter on the waves
        x, y = 300 + (i * 37) % 200, 335 + (i * 53) % 260
        d.line([(x, y), (x + 12, y)], fill=(255, 200, 120), width=2)
    phone_photo(sunset, "IMG_0202.jpg")
    make_office_and_tables(root, sunset, ball)
    make_media(root, ball)


def mountains():
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (800, 600))
    d = ImageDraw.Draw(img)
    for y in range(600):
        d.line([(0, y), (800, y)], fill=(90 + y // 8, 150 + y // 10, 230))
    for x0, h in ((-100, 380), (180, 460), (470, 400)):
        d.polygon([(x0, 600), (x0 + 330, 600 - h), (x0 + 660, 600)], fill=(95, 100, 115))
        d.polygon([(x0 + 250, 600 - h + 90), (x0 + 330, 600 - h), (x0 + 410, 600 - h + 90)], fill=(250, 250, 255))
    return img


def make_office_and_tables(root: Path, sunset, ball) -> None:
    import io as _io

    import docx
    import openpyxl
    from pptx import Presentation
    from pptx.util import Inches

    def png(img):
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return buf

    d = docx.Document()                                      # Word: heading path, table, picture
    d.core_properties.title = "Home appliances"
    d.add_heading("Appliances", level=1)
    d.add_heading("Washing machine", level=2)
    d.add_paragraph("The washing machine warranty lasts five years from the purchase date. Keep the invoice.")
    t = d.add_table(rows=3, cols=3)
    for i, row in enumerate([("Service", "Interval", "Charge"), ("Drum cleaning", "6 months", "INR 900"),
                             ("Annual maintenance", "12 months", "INR 2,400")]):
        for j, cell in enumerate(row):
            t.cell(i, j).text = cell
    d.add_picture(png(sunset), width=Inches(3))
    d.save(root / "docs" / "appliance_warranty.docx")

    prs = Presentation()                                     # PowerPoint: slides, speaker notes, picture
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Hiring plan 2027"
    s1.placeholders[1].text = "Hire 12 engineers and 3 designers"
    s1.notes_slide.notes_text_frame.text = "We will open a new office in Hyderabad by June."
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "Team offsite"
    s2.shapes.add_picture(png(ball), Inches(1), Inches(1.5), width=Inches(5))
    prs.save(root / "docs" / "hiring_plan.pptx")

    wb = openpyxl.Workbook()                                 # Excel: header row + data
    ws = wb.active
    ws.title = "2026"
    ws.append(["Month", "Groceries", "Electricity", "Rent"])
    for m, g in zip(["Jan", "Feb", "Mar", "Apr", "May", "Jun"], [8200, 7900, 9600, 8100, 8800, 9100]):
        ws.append([m, g, 1800, 28000])
    wb.save(root / "docs" / "household_expenses.xlsx")

    pdfs.text_pdf(root / "docs" / "market_prices.pdf", [       # digital PDF, table WITHOUT ruling lines
        (60, 80, "Vegetable market prices this week", 16),
        *[(60 + j * 160, 130 + i * 24, cell, 12) for i, row in enumerate([
            ("Vegetable", "Price", "Unit"), ("Tomato", "40", "per kg"), ("Onion", "35", "per kg"),
            ("Potato", "28", "per kg"), ("Coriander", "10", "per bunch")]) for j, cell in enumerate(row)]])

    pdfs.scan_pdf(root / "docs" / "medicine_schedule_scan.pdf", [   # scanned table: only a picture of the page
        (60, 80, "MEDICINE SCHEDULE", 16),
        *[(60 + j * 170, 140 + i * 34, cell, 14) for i, row in enumerate([
            ("Medicine", "Dose", "Time"), ("Metformin", "500 mg", "Morning"), ("Vitamin D", "1000 IU", "Afternoon"),
            ("Atorvastatin", "10 mg", "Night")]) for j, cell in enumerate(row)]])


def speak(text: str, out: Path) -> bool:
    """Real speech audio from the Windows speech synthesizer (no recording needed)."""
    import subprocess
    import sys
    if sys.platform != "win32":
        return False
    ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.Rate = -1; $s.SetOutputToWaveFile('{out}'); $s.Speak('{text}'); $s.Dispose()")
    return subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=120).returncode == 0


def make_media(root: Path, ball) -> None:
    import subprocess
    (root / "media").mkdir()
    if not speak("Remember to book the dentist appointment for Thursday at four in the afternoon.",
                 root / "media" / "voice_note.wav"):
        return
    tmp = root.parent / "media_src"
    tmp.mkdir()
    ball.save(tmp / "a.jpg", quality=92)
    mountains().save(tmp / "b.jpg", quality=92)
    speak("This is our holiday trip to Goa in December. Next we drive up to the snowy mountains.", tmp / "speech.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", "5", "-i", str(tmp / "a.jpg"),
                    "-loop", "1", "-t", "5", "-i", str(tmp / "b.jpg"), "-i", str(tmp / "speech.wav"),
                    "-filter_complex", "[0:v]setsar=1[a];[1:v]setsar=1[b];[a][b]concat=n=2:v=1:a=0[v]",
                    "-map", "[v]", "-map", "2:a", "-af", "apad", "-t", "10", "-r", "25", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(root / "media" / "family_trip.mp4")], check=True)


HAS_MEDIA = __import__("sys").platform == "win32" and __import__("shutil").which("ffmpeg") is not None
N_FILES = 14 if HAS_MEDIA else 12


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("library")
    root = base / "files"
    make_files(root)
    cfg = LibraryConfig(db_path=base / "library.db", roots=[root], debounce_s=0.5)
    lib = Library(cfg)
    report = lib.index()
    yield lib, root, report
    lib.close()


def top(lib, query):
    return Path(lib.search(query, k=3)["results"][0]["path"]).name


def route_of(lib, name):
    return next(f for f in lib.store.files() if Path(f.path).name == name).route["class"]


# ---------------------------------------------------------------------- tests
def test_everything_indexed_and_routed(world):
    lib, root, report = world
    assert len(report.added) == N_FILES and not report.failed, report.failed
    assert route_of(lib, "appliance_warranty.docx") == "word document"
    assert route_of(lib, "hiring_plan.pptx") == "presentation"
    assert route_of(lib, "household_expenses.xlsx") == "spreadsheet"
    if HAS_MEDIA:
        assert route_of(lib, "voice_note.wav") == "audio" and route_of(lib, "family_trip.mp4") == "video"
    assert route_of(lib, "IMG_0042.jpg") == "document_photo"             # camera metadata + dense text
    assert route_of(lib, "Screenshot 2026-01-02 101500.png") == "screenshot"
    assert route_of(lib, "agreement_scan.pdf") == "scanned pdf"          # no text layer -> OCR
    assert route_of(lib, "solar_report.pdf") == "digital pdf"
    assert route_of(lib, "IMG_0101.jpg") in ("photo", "photo_with_text")


def test_database_is_consistent(world):
    lib, *_ = world
    st = lib.stats()
    db = lib.store.db
    text_atoms = db.execute("SELECT count(*) FROM atoms WHERE text != ''").fetchone()[0]
    image_atoms = db.execute("SELECT count(*) FROM atoms WHERE has_image_vec = 1").fetchone()[0]
    assert st["fts_rows"] == st["text_vectors"] == text_atoms > 0
    assert st["image_vectors"] == image_atoms >= 4                         # every image file has one
    kinds = {r[0] for r in db.execute("SELECT DISTINCT kind FROM atoms")}
    assert {"chunk", "table", "ocr", "photo", "tags", "caption", "figure"} <= kinds
    if HAS_MEDIA:
        assert {"transcript", "frame"} <= kinds
    table = db.execute("SELECT text FROM atoms WHERE kind = 'table' AND text LIKE '%South%'").fetchone()[0]
    assert "| South |" in table                                           # ruled table -> markdown


def table_text(lib, name):
    return [r[0] for r in lib.store.db.execute(
        "SELECT a.text FROM atoms a JOIN files f ON f.id = a.file_id WHERE a.kind = 'table' AND f.path LIKE ?",
        (f"%{name}",))]


def test_borderless_and_scanned_tables_are_rebuilt(world):
    lib, *_ = world
    market = table_text(lib, "market_prices.pdf")                         # no ruling lines: text alignment
    assert market and any("Tomato" in t and "per kg" in t and t.count("\n") >= 4 for t in market), market
    meds = table_text(lib, "medicine_schedule_scan.pdf")                   # scanned: rebuilt from OCR boxes
    assert meds and any("Metformin" in t and "Morning" in t and t.count("\n") >= 4 for t in meds), meds
    word = table_text(lib, "appliance_warranty.docx")
    assert any("Annual maintenance" in t and "INR 2,400" in t for t in word)
    sheet = table_text(lib, "household_expenses.xlsx")
    assert any("| Month | Groceries | Electricity | Rent |" in t and "| Mar | 9600 |" in t for t in sheet)


def test_ocr_recovery_pass_reads_a_missed_line(world):
    """Real OCR on a rendered page; one detected line is dropped as a detector miss would, and the
    recovery pass must find the uncovered ink band and read it back."""
    from atlas.library.layout import recover_lines
    lib, *_ = world
    img = pdfs.render([(60, 100 + i * 40, line, 14) for i, line in enumerate([
        "The deposit is INR 75,000.", "It is returned within 30 days of vacating.",
        "Either party may give two months notice."])], dpi=200)
    lines = lib.hub.read_text(img)
    missed = [x for x in lines if "returned" in x["text"]]
    assert missed, [x["text"] for x in lines]
    kept = [x for x in lines if x not in missed]
    recovered = recover_lines(img, kept, lib.hub.read_text)
    assert any("returned within 30 days" in x["text"].replace("  ", " ") for x in recovered), recovered
    assert not recover_lines(img, lines, lib.hub.read_text)                # nothing missing -> nothing extra


@pytest.mark.skipif(not HAS_MEDIA, reason="needs Windows speech synthesis and ffmpeg")
def test_audio_and_video_point_to_the_moment(world):
    lib, *_ = world
    voice = lib.search("dentist appointment on Thursday")["results"][0]
    assert Path(voice["path"]).name == "voice_note.wav" and voice["best"]["kind"] == "transcript"
    assert voice["best"]["locator"]["start"] < 2
    trip = lib.search("holiday trip to Goa")["results"][0]
    assert Path(trip["path"]).name == "family_trip.mp4" and "transcript" == trip["best"]["kind"]
    snow = next(r for r in lib.search("snowy mountains", k=5)["results"] if r["path"].endswith("family_trip.mp4"))
    frames = [a for a in (snow["best"], snow["visual"]) if a]
    assert any(a.get("locator", {}).get("t", 0) >= 4 for a in frames), frames    # the second shot, not the first


@pytest.mark.parametrize(("query", "expected"), [
    ("how much is the security deposit", "agreement_scan.pdf"),
    ("wifi password", "Screenshot 2026-01-02 101500.png"),
    ("tiger-Lotus-42", "Screenshot 2026-01-02 101500.png"),
    ("coffee receipt total", "IMG_0042.jpg"),
    ("revenue by region table", "solar_report.pdf"),
    ("when is the rent paid", "rent.md"),
    ("a red ball on green grass", "IMG_0101.jpg"),
    ("sunset over the sea", "IMG_0202.jpg"),
    ("how long is the washing machine warranty", "appliance_warranty.docx"),
    ("new office in Hyderabad", "hiring_plan.pptx"),                      # only in the speaker notes
    ("groceries spending in March", "household_expenses.xlsx"),
    ("price of tomatoes per kg", "market_prices.pdf"),
    ("when do I take Metformin", "medicine_schedule_scan.pdf"),
])
def test_search_finds_files_by_content(world, query, expected):
    lib, *_ = world
    assert top(lib, query) == expected


def test_results_explain_themselves(world):
    lib, *_ = world
    r = lib.search("security deposit")["results"][0]
    assert r["best"]["kind"] == "ocr" and r["best"]["page"] == 1
    assert r["best"]["locator"]["ocr"] and "keyword" in r["via"] and r["rerank"] is not None
    photo = lib.search("a red ball on green grass")["results"][0]
    assert "image" in photo["via"] and photo["visual"]["kind"] == "photo"


def test_incremental_updates(world):
    lib, root, _ = world
    again = lib.index()
    assert again.unchanged == N_FILES and not (again.added or again.updated or again.renamed or again.removed)

    note = root / "notes" / "rent.md"
    note.write_text("# Flat\n\nThe plumber Suresh fixes leaking taps; call him on weekends.\n")
    shutil.move(root / "images" / "IMG_0042.jpg", root / "images" / "cafe_receipt.jpg")
    (root / "images" / "Screenshot 2026-01-02 101500.png").unlink()
    r = lib.index()
    assert [Path(p).name for p in r.updated] == ["rent.md"]
    assert [(Path(a).name, Path(b).name) for a, b in r.renamed] == [("IMG_0042.jpg", "cafe_receipt.jpg")]
    assert [Path(p).name for p in r.removed] == ["Screenshot 2026-01-02 101500.png"]
    assert top(lib, "who fixes leaking taps") == "rent.md"
    assert top(lib, "coffee receipt total") == "cafe_receipt.jpg"            # found at its new path
    assert all("Screenshot" not in x["path"] for x in lib.search("tiger-Lotus-42")["results"])
    st = lib.stats()
    assert st["fts_rows"] == st["text_vectors"]                                # no orphans left behind


def test_watcher_indexes_new_files(world):
    lib, root, _ = world
    lib.watch(initial_scan=False)
    try:
        (root / "notes" / "passport.md").write_text("Passport renewal appointment at the Koramangala office in March.\n")
        deadline = time.time() + 60
        while time.time() < deadline and top(lib, "passport renewal appointment") != "passport.md":
            time.sleep(1)
        assert top(lib, "passport renewal appointment") == "passport.md"
    finally:
        lib.watcher.stop()
        lib.watcher = None


async def test_atlas_tool_returns_paths(world):
    from atlas.infra.adapters.native import NativeRegistry
    from atlas.plugins.library import register_tools
    lib, *_ = world
    reg = NativeRegistry()
    register_tools(reg, type("Lazy", (), {"get": lambda self: lib})())
    out = await reg.functions["library__search"]("security deposit", limit=2)
    assert Path(out["results"][0]["path"]).name == "agreement_scan.pdf" and Path(out["results"][0]["path"]).is_file()


def test_reopening_with_another_embedder_is_refused(world):
    lib, root, _ = world
    with pytest.raises(ModelMismatch):
        Library(LibraryConfig(db_path=lib.cfg.db_path, roots=[root], text_model="BAAI/bge-base-en-v1.5"))
