"""Build a mixed sample folder for the library demo: public photos (Wikimedia Commons),
research PDFs with tables and charts (arXiv), plus generated files that exercise every
router path: a screenshot, a receipt photo, a scanned PDF with no text layer, a chart,
and plain notes.

    python examples/library_demo/make_sample.py [folder]     # default ~/atlas-library-demo/files
"""
from __future__ import annotations

import json
import pathlib
import random
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))     # backend/: examples.library_demo.pdfs
UA ={"User-Agent": "atlas-library-demo/0.1 (local test; contact: none)"}
PHOTO_QUERIES = {
    "dog_beach": "dog running on beach",
    "birthday_cake": "birthday cake candles",
    "snowy_mountain_lake": "snowy mountain lake reflection",
    "city_street_night": "city street at night neon",
    "cat_on_sofa": "cat sleeping on sofa",
    "red_vintage_car": "red vintage car",
    "indian_thali": "thali indian food plate",
    "whiteboard_meeting": "whiteboard with diagrams meeting room",
    "street_sign": "street name sign",
}
PDFS = {
    "mind_the_gap_modality_gap.pdf": "https://arxiv.org/pdf/2203.02053",
    "ocr_hinders_rag.pdf": "https://arxiv.org/pdf/2412.02592",
}


def get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read()


def commons_photo(query: str) -> tuple[str, str] | None:
    api = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query,
        "gsrnamespace": 6, "gsrlimit": 5, "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": 1024})
    pages = json.loads(get(api)).get("query", {}).get("pages", {})
    for p in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        info = (p.get("imageinfo") or [{}])[0]
        if info.get("thumburl") and p.get("title", "").lower().endswith((".jpg", ".jpeg", ".png")):
            return info["thumburl"], info.get("descriptionurl", "")
    return None


def make_screenshot(path: pathlib.Path) -> None:
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1366, 768), "#f3f3f3")
    d = ImageDraw.Draw(img)
    f = lambda s: ImageFont.truetype("arial.ttf", s)  # noqa: E731
    d.rectangle([0, 0, 1366, 40], fill="#202020")
    d.text((16, 10), "Settings", fill="white", font=f(18))
    d.rectangle([0, 40, 300, 768], fill="#e9e9e9")
    for i, item in enumerate(["Home", "System", "Bluetooth & devices", "Network & internet", "Personalisation"]):
        d.text((24, 70 + i * 44), item, fill="#1a1a1a" if i != 3 else "#0067c0", font=f(20))
    d.text((340, 70), "Network & internet  ›  Wi-Fi  ›  HomeNet-5G", fill="#1a1a1a", font=f(30))
    rows = [("SSID", "HomeNet-5G"), ("Security type", "WPA3-Personal"),
            ("Network password", "mango-Rocket-7731"), ("Band", "5 GHz"), ("IPv4 address", "192.168.1.42")]
    for i, (k, v) in enumerate(rows):
        y = 150 + i * 70
        d.rectangle([340, y, 1320, y + 56], fill="white", outline="#dddddd")
        d.text((360, y + 16), k, fill="#555555", font=f(20))
        d.text((760, y + 16), v, fill="#1a1a1a", font=f(22))
    img.save(path)


def make_receipt_photo(path: pathlib.Path) -> None:
    """A phone photo OF a document: camera EXIF, slight rotation, a wooden table behind it."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    f = lambda s: ImageFont.truetype("consola.ttf", s)  # noqa: E731
    paper = Image.new("RGB", (520, 900), "#fbfaf5")
    d = ImageDraw.Draw(paper)
    lines = ["   CHAI POINT CAFE", "  12 MG Road, Bengaluru", "  GSTIN 29ABCDE1234F1Z5", "-" * 30,
             "Masala chai x2      120.00", "Samosa x3           135.00", "Paneer wrap x1      189.00",
             "Filter coffee x1     70.00", "-" * 30, "Subtotal            514.00", "GST 5%               25.70",
             "TOTAL  INR          539.70", "-" * 30, "Paid by UPI  ref 4471-2289", "  14-Sep-2026  18:42",
             "   Thank you! Visit again"]
    for i, line in enumerate(lines):
        d.text((24, 30 + i * 52), line, fill="#222222", font=f(26))
    table = Image.new("RGB", (1200, 1600), "#7a5230")
    td = ImageDraw.Draw(table)
    rng = random.Random(7)
    for _ in range(90):                                       # wood grain
        y = rng.randint(0, 1600)
        td.line([(0, y), (1200, y + rng.randint(-40, 40))], fill="#6b4627", width=rng.randint(2, 6))
    table.paste(paper.rotate(4, expand=True, fillcolor="#7a5230"), (330, 300))
    table = table.filter(ImageFilter.GaussianBlur(0.8))
    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0132] = "Google", "Pixel 8", "2026:09:14 18:45:10"   # Make, Model, DateTime
    table.save(path, quality=88, exif=exif)


def make_scanned_pdf(path: pathlib.Path) -> None:
    """A scan: the page is only an image, so there is no text layer to parse."""
    from PIL import ImageFilter

    from examples.library_demo import pdfs
    text = ("RESIDENTIAL LEASE AGREEMENT\n\n"
            "This agreement is made on 1 March 2026 between Mr. R. Sharma (Landlord) and\n"
            "the Tenant for the flat at 4B, Lake View Apartments, Indiranagar, Bengaluru.\n\n"
            "1. Rent. The monthly rent is INR 32,000, payable before the 5th of each month.\n\n"
            "2. Security deposit. The Tenant pays a refundable security deposit of INR 1,50,000.\n"
            "The deposit will be returned within 30 days of vacating, minus any damages.\n\n"
            "3. Notice period. Either party may end this lease with two months written notice.\n\n"
            "4. Maintenance. Society maintenance charges of INR 2,500 per month are paid by the Tenant.\n\n"
            "Signed: ____________ (Landlord)          ____________ (Tenant)")
    pdfs.scan_pdf(path, [(60, 90, text, 11)], dpi=150, lineheight=1.6,          # tilted a little and blurred
                  touch=lambda img: img.convert("L").rotate(0.8, fillcolor=255).filter(ImageFilter.GaussianBlur(0.6)))


def make_chart(path: pathlib.Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep"]
    spend = [18200, 16900, 24800, 17300, 15800, 21900, 19400, 17100, 22600]
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=120)
    ax.bar(months, spend, color="#3b6fb6")
    ax.set_title("Household spending 2026 (INR)")
    ax.set_ylabel("INR")
    fig.tight_layout()
    fig.savefig(path)


def speak(text: str, out: pathlib.Path) -> bool:
    """Real speech from the Windows speech synthesizer."""
    import subprocess
    ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.Rate = -1; $s.SetOutputToWaveFile('{out}'); $s.Speak('{text}'); $s.Dispose()")
    return sys.platform == "win32" and subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                                      capture_output=True, timeout=120).returncode == 0


def make_extras(root: pathlib.Path) -> None:
    """Word, PowerPoint, Excel, a borderless-table PDF, a voice note and a short narrated video."""
    import subprocess

    import docx
    import openpyxl
    from pptx import Presentation
    from pptx.util import Inches

    from examples.library_demo import pdfs
    (root / "Media").mkdir(exist_ok=True)

    d = docx.Document()
    d.add_heading("Home appliances", level=1)
    d.add_heading("Washing machine", level=2)
    d.add_paragraph("Bought from Croma, Indiranagar on 3 March 2026. The warranty lasts five years from the "
                    "purchase date; keep the invoice. The service centre number is 1800-266-1234.")
    t = d.add_table(rows=3, cols=3)
    for i, row in enumerate([("Service", "Interval", "Charge"), ("Drum cleaning", "6 months", "INR 900"),
                             ("Annual maintenance", "12 months", "INR 2,400")]):
        for j, cell in enumerate(row):
            t.cell(i, j).text = cell
    d.save(root / "Documents" / "appliance warranty.docx")

    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Hiring plan 2027"
    s1.placeholders[1].text = "Hire 12 engineers and 3 designers\nBudget: INR 2.4 crore"
    s1.notes_slide.notes_text_frame.text = "We will open a new office in Hyderabad by June."
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "Team offsite"
    if (root / "Pictures" / "IMG_1003.jpg").exists():
        s2.shapes.add_picture(str(root / "Pictures" / "IMG_1003.jpg"), Inches(1), Inches(1.5), width=Inches(6))
    prs.save(root / "Documents" / "hiring plan.pptx")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "2026"
    ws.append(["Month", "Groceries", "Electricity", "Rent", "Eating out"])
    for m, g, e, o in zip(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep"],
                          [8200, 7900, 9600, 8100, 8800, 9100, 8700, 8300, 9900],
                          [1800, 1700, 2100, 2600, 3100, 2900, 2400, 2200, 2000],
                          [3200, 2800, 4100, 2500, 2900, 3600, 3000, 2700, 4400]):
        ws.append([m, g, e, 32000, o])
    wb.save(root / "Documents" / "household expenses.xlsx")

    rows = [("Vegetable", "Price (INR)", "Unit"), ("Tomato", "40", "per kg"), ("Onion", "35", "per kg"),
            ("Potato", "28", "per kg"), ("Coriander", "10", "per bunch")]
    pdfs.text_pdf(root / "Documents" / "market prices.pdf", [              # a table with no ruling lines
        (60, 80, "Vegetable market prices, week 38", 16),
        *[(60 + j * 160, 130 + i * 24, cell, 12) for i, row in enumerate(rows) for j, cell in enumerate(row)]])

    speak("Voice note. Remember to book the dentist appointment for Thursday at four in the afternoon, "
          "and pick up the passport photos.", root / "Media" / "voice note 2026-09-20.wav")
    tmp = root.parent / "media_src"
    tmp.mkdir(exist_ok=True)
    shots = [root / "Pictures" / n for n in ("IMG_1001.jpg", "IMG_1003.jpg") if (root / "Pictures" / n).exists()]
    if len(shots) == 2 and speak("Our weekend trip. First the dog loved the beach. Then we drove up to the snowy "
                                 "mountains by the lake.", tmp / "narration.wav"):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", "6", "-i", str(shots[0]), "-loop", "1",  # noqa: S603, S607
                        "-t", "6", "-i", str(shots[1]), "-i", str(tmp / "narration.wav"), "-filter_complex",
                        "[0:v]scale=1280:960,setsar=1[a];[1:v]scale=1280:960,setsar=1[b];[a][b]concat=n=2:v=1:a=0[v]",
                        "-map", "[v]", "-map", "2:a", "-af", "apad", "-t", "12", "-r", "25", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(root / "Media" / "weekend trip.mp4")], check=True)
    print("extras  docx, pptx, xlsx, borderless-table pdf, voice note, video")


def main() -> None:
    root = pathlib.Path(next((a for a in sys.argv[1:] if not a.startswith("--")), None)
                        or pathlib.Path.home() / "atlas-library-demo" / "files")
    for sub in ("Pictures", "Documents", "Screenshots", "Notes"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    if "--extras-only" in sys.argv:
        make_extras(root)
        return
    credits = []
    for i, (name, q) in enumerate(PHOTO_QUERIES.items(), 1001):
        try:
            hit = commons_photo(q)
            if hit:                          # camera-style names, so search can't cheat on the file name
                (root / "Pictures" / f"IMG_{i}.jpg").write_bytes(get(hit[0]))
                credits.append(f"IMG_{i}.jpg = {name}  {hit[1]}")
                print("photo  ", name)
        except Exception as e:  # keep going; a missing photo just makes the demo smaller
            print("skip   ", name, e)
    for name, url in PDFS.items():
        (root / "Documents" / name).write_bytes(get(url))
        print("pdf    ", name)
    make_screenshot(root / "Screenshots" / "Screenshot 2026-09-02 wifi settings.png")
    make_receipt_photo(root / "Pictures" / "IMG_20260914_184510.jpg")
    make_scanned_pdf(root / "Documents" / "lease_agreement_scan.pdf")
    make_chart(root / "Documents" / "spending_chart.png")
    (root / "Notes" / "startup idea.md").write_text(
        "# Startup idea\n\nAn app that lets farmers in Karnataka check mandi crop prices by voice in Kannada, "
        "with alerts when tomato prices jump. Revenue: small fee from traders. Talk to Ravi about the pilot.\n")
    (root / "Notes" / "todo.txt").write_text(
        "- renew passport before December\n- pay electricity bill (BESCOM)\n- book dentist appointment\n"
        "- call landlord about the deposit refund\n")
    (root.parent / "CREDITS.txt").write_text("Photos from Wikimedia Commons (see each page for license):\n"
                                      + "\n".join(credits) + "\n\nPDFs from arXiv.org.\n")
    make_extras(root)
    print(f"\nSample folder ready: {root}")


if __name__ == "__main__":
    main()
