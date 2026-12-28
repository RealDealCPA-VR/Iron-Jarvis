"""Regression pins for rotated scanned PDFs, sideways local OCR orientation
fallback, TIFF scan support, and TurnLoopGuard document read deduplication.

Reproduces the failure chain observed when a text-only model (DeepSeek) was
handed a folder of tax documents containing a rotated scanned 1099-S PDF:
  1. `_harvest_pdf_scan_images` ignored PDF `/Rotate` (90/180/270) and dropped
     all but the largest strip on multi-strip scanned PDFs.
  2. `local_ocr_many` only tried 0°, so sideways/upside-down scans failed
     Windows OCR and had no vision fallback on a text-only model.
  3. `.tif` / `.tiff` were absent from `_IMAGE_SUFFIXES`, so scanner TIFFs
     (including multi-page TIFFs) were rejected as unreadable.
  4. `TurnLoopGuard` did not deduplicate identical `read_document` /
     `extract_pdf` / `list_folder` calls across rounds.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from iron_jarvis.daemon.chat_turn import TurnLoopGuard
from iron_jarvis.documents import local_ocr, ocr as ocr_mod
from iron_jarvis.documents.attachment_rag import ocr_pages_spent
from iron_jarvis.documents.ocr import (
    OCR_MARK,
    _harvest_pdf_scan_images,
    ocr_document,
    ocr_image,
    ocr_pdf,
)
from iron_jarvis.documents.readers import (
    SUPPORTED_READ,
    _IMAGE_SUFFIXES,
    extract_text,
)
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult


def _marker_image(size: tuple[int, int] = (400, 600)) -> Image.Image:
    """Asymmetric portrait image with a bright red square in the TOP-LEFT corner
    so any 90°/180°/270° rotation moves that red square to a distinct quadrant."""
    im = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([10, 10, 110, 110], fill=(220, 20, 20))
    return im


def _red_quadrant(blob: bytes) -> str:
    """Return 'TL', 'TR', 'BL', or 'BR' for where the red marker sits."""
    with Image.open(io.BytesIO(blob)) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        samples = {
            "TL": rgb.getpixel((int(w * 0.12), int(h * 0.10))),
            "TR": rgb.getpixel((int(w * 0.88), int(h * 0.10))),
            "BL": rgb.getpixel((int(w * 0.12), int(h * 0.90))),
            "BR": rgb.getpixel((int(w * 0.88), int(h * 0.90))),
        }
        return max(samples, key=lambda k: samples[k][0] - samples[k][1])


def _make_rotated_scanned_pdf(path: Path, *, pdf_rotate: int) -> None:
    """Create a scanned PDF whose embedded image is pre-rotated counter to
    `pdf_rotate` so that displaying the page with `/Rotate pdf_rotate` restores
    the red square back to TOP-LEFT (TL)."""
    from fpdf import FPDF
    from pypdf import PdfReader, PdfWriter

    upright = _marker_image((400, 600))
    # Pre-rotate CCW by pdf_rotate so clockwise /Rotate puts it upright.
    pre_ops = {
        90: Image.Transpose.ROTATE_90,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_270,
    }
    raw_im = upright.transpose(pre_ops[pdf_rotate]) if pdf_rotate in pre_ops else upright
    raw_png = path.parent / f"{path.stem}_raw_{pdf_rotate}.png"
    raw_im.save(raw_png, format="PNG")

    # Size the PDF page to match the raw image's aspect ratio before /Rotate.
    w_mm = raw_im.width * 0.25
    h_mm = raw_im.height * 0.25
    raw_pdf = path.parent / f"{path.stem}_unrot_{pdf_rotate}.pdf"
    pdf = FPDF(unit="mm", format=(w_mm, h_mm))
    pdf.add_page()
    pdf.image(str(raw_png), x=0, y=0, w=w_mm, h=h_mm)
    pdf.output(str(raw_pdf))

    reader = PdfReader(str(raw_pdf))
    writer = PdfWriter()
    page = reader.pages[0]
    if pdf_rotate:
        page.rotate(pdf_rotate)
    writer.add_page(page)
    with open(path, "wb") as f:
        writer.write(f)


# ------------------------------------------------------- PDF /Rotate + strips --


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_harvest_pdf_scan_images_honors_pdf_rotate(tmp_path, angle):
    """A scanned PDF with `/Rotate` 90/180/270 must harvest upright."""
    pdf = tmp_path / f"scan_rot_{angle}.pdf"
    _make_rotated_scanned_pdf(pdf, pdf_rotate=angle)

    blobs, total, numbers = _harvest_pdf_scan_images(pdf, encode_jpeg=False)
    assert total == 1 and numbers == [1] and len(blobs) == 1
    assert _red_quadrant(blobs[0]) == "TL", f"expected upright TL for /Rotate {angle}"


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_harvest_pdf_scan_images_pillow_fallback_honors_pdf_rotate(tmp_path, monkeypatch, angle):
    """Even if pdfium is unavailable, the Pillow fallback honors `/Rotate`."""
    pdf = tmp_path / f"scan_rot_fb_{angle}.pdf"
    _make_rotated_scanned_pdf(pdf, pdf_rotate=angle)
    monkeypatch.setattr(ocr_mod, "_render_pdf_page_png", lambda *_a, **_k: None)

    blobs, total, numbers = _harvest_pdf_scan_images(pdf, encode_jpeg=False)
    assert total == 1 and numbers == [1] and len(blobs) == 1
    assert _red_quadrant(blobs[0]) == "TL", f"Pillow fallback must honor /Rotate {angle}"


def test_harvest_pdf_scan_images_composites_multi_strip_pdf(tmp_path):
    """A scanner PDF sliced into top + bottom strips must render the whole page,
    not discard one strip by picking only the single largest XObject."""
    from fpdf import FPDF

    top = Image.new("RGB", (400, 300), (255, 255, 255))
    ImageDraw.Draw(top).rectangle([10, 10, 100, 100], fill=(220, 20, 20))  # red in top strip
    bottom = Image.new("RGB", (400, 300), (255, 255, 255))
    ImageDraw.Draw(bottom).rectangle([280, 180, 380, 280], fill=(20, 20, 220))  # blue in bottom strip
    p_top = tmp_path / "strip1.png"
    p_bot = tmp_path / "strip2.png"
    top.save(p_top)
    bottom.save(p_bot)

    pdf = tmp_path / "striped.pdf"
    doc = FPDF(unit="mm", format=(100, 150))
    doc.add_page()
    doc.image(str(p_top), x=0, y=0, w=100, h=75)
    doc.image(str(p_bot), x=0, y=75, w=100, h=75)
    doc.output(str(pdf))

    blobs, total, numbers = _harvest_pdf_scan_images(pdf, encode_jpeg=False)
    assert total == 1 and numbers == [1] and len(blobs) == 1
    with Image.open(io.BytesIO(blobs[0])) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        tl = rgb.getpixel((int(w * 0.12), int(h * 0.08)))
        br = rgb.getpixel((int(w * 0.85), int(h * 0.90)))
    assert tl[0] > 180 and tl[1] < 80, f"top strip missing from rendered page: {tl}"
    assert br[2] > 180 and br[0] < 80, f"bottom strip missing from rendered page: {br}"


# -------------------------------------------- local_ocr orientation fallback --


def _png_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.parametrize(
    "pre_rotate",
    [
        Image.Transpose.ROTATE_90,   # needs 90° CW to become upright
        Image.Transpose.ROTATE_180,  # needs 180° to become upright
        Image.Transpose.ROTATE_270,  # needs 270° CW to become upright
    ],
)
def test_local_ocr_many_recovers_rotated_scans_via_orientation_fallback(monkeypatch, pre_rotate):
    """When upright 0° returns empty or low-confidence text, `local_ocr_many`
    retries 90°/180°/270° in ONE batched worker call and recovers the text."""
    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)

    sideways = _png_bytes(_marker_image((400, 600)).transpose(pre_rotate))
    calls: list[int] = []

    def fake_recognize_many(pngs, *, deadline_s=local_ocr.PAGE_DEADLINE_S):
        calls.append(len(pngs))
        out: list[str] = []
        for png in pngs:
            # Simulates Windows OCR: only reads text when the red marker is upright (TL).
            if _red_quadrant(png) == "TL":
                out.append("Form 1099-S 2026 Proceeds from Real Estate Transactions 425,000.00")
            else:
                out.append("")
        return out

    monkeypatch.setattr(local_ocr, "recognize_many", fake_recognize_many)

    results = local_ocr.local_ocr_many([sideways])
    assert len(results) == 1 and results[0] is not None
    assert results[0].confident is True
    assert "1099-S" in results[0].text and "425,000.00" in results[0].text
    # Pass 1 = 1 upright page, Pass 2 = 3 rotated candidates in ONE batch.
    assert calls == [1, 3]


def test_local_ocr_many_skips_rotation_when_upright_is_confident(monkeypatch):
    """Upright pages incur zero extra OCR work."""
    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)

    upright = _png_bytes(_marker_image((400, 600)))
    calls: list[int] = []

    def fake_recognize_many(pngs, *, deadline_s=local_ocr.PAGE_DEADLINE_S):
        calls.append(len(pngs))
        return ["Form W-2 2026 Wages tips and other compensation 92,500.00" for _ in pngs]

    monkeypatch.setattr(local_ocr, "recognize_many", fake_recognize_many)

    results = local_ocr.local_ocr_many([upright])
    assert results[0] is not None and results[0].confident is True
    assert calls == [1], "confident upright pages must never trigger rotation retries"


def test_local_ocr_many_does_not_retry_rotations_after_worker_timeout(monkeypatch):
    """A worker timeout (`None`) must not multiply into 3 more timed-out calls."""
    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)

    blob = _png_bytes(_marker_image((400, 600)))
    calls: list[int] = []

    def fake_recognize_many(pngs, *, deadline_s=local_ocr.PAGE_DEADLINE_S):
        calls.append(len(pngs))
        return [None for _ in pngs]

    monkeypatch.setattr(local_ocr, "recognize_many", fake_recognize_many)

    results = local_ocr.local_ocr_many([blob])
    assert results == [None]
    assert calls == [1]


real_win_ocr = pytest.mark.skipif(
    not local_ocr.languages(), reason="Windows OCR is not available on this machine"
)


@real_win_ocr
async def test_real_windows_ocr_reads_sideways_1099s_pdf_without_vision(tmp_path, monkeypatch):
    """End-to-end on real Windows OCR: a sideways 90° scanned 1099-S PDF with
    `/Rotate 0` is transcribed locally with zero vision calls."""
    from fpdf import FPDF

    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)

    im = Image.new("RGB", (1200, 400), "white")
    try:
        font = ImageFont.truetype("arial.ttf", 48)
    except Exception:
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(im)
    draw.text((40, 60), "FORM 1099-S REAL ESTATE 2026", fill="black", font=font)
    draw.text((40, 160), "GROSS PROCEEDS 485000.00", fill="black", font=font)

    # Rotate 90° CCW so the scan is sideways in the PDF with /Rotate 0.
    sideways_png = tmp_path / "sideways_1099s.png"
    im.transpose(Image.Transpose.ROTATE_90).save(sideways_png, format="PNG")

    pdf = tmp_path / "1099S.pdf"
    doc = FPDF()
    doc.add_page()
    doc.image(str(sideways_png), x=20, y=20, w=80)
    doc.output(str(pdf))

    class _NoVisionRouter:
        calls = 0

        async def complete(self, **kw):
            self.calls += 1
            return RouteResult(LLMResponse(text=""), "deepseek", "deepseek-chat")

    router = _NoVisionRouter()
    text, note = await ocr_pdf(pdf, router)
    assert router.calls == 0, "sideways 1099-S should recover locally without vision calls"
    assert "1099" in text and "485000" in text
    assert OCR_MARK in note


# -------------------------------------------- TIFF support & no-thrashing note --


def test_tiff_suffixes_supported_in_readers(tmp_path):
    assert ".tif" in _IMAGE_SUFFIXES and ".tiff" in _IMAGE_SUFFIXES
    assert ".tif" in SUPPORTED_READ and ".tiff" in SUPPORTED_READ
    tif = tmp_path / "scan.tif"
    _marker_image((120, 80)).save(tif, format="TIFF")
    described = extract_text(tif, use_ocr_cache=False)
    assert "[image TIFF 120x80" in described


async def test_multipage_tiff_ocr_reads_all_frames(tmp_path, monkeypatch):
    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)

    p1 = _marker_image((200, 200))
    p2 = Image.new("RGB", (200, 200), (240, 245, 250))
    tif = tmp_path / "1099S_multipage.tif"
    p1.save(tif, format="TIFF", save_all=True, append_images=[p2])

    monkeypatch.setattr(
        local_ocr,
        "local_ocr_many",
        lambda blobs, *, deadline_s=local_ocr.PAGE_DEADLINE_S: [
            local_ocr.OcrResult(
                text=f"TIFF page {i + 1} Form 1099-S amount 12,345.00",
                confident=True,
                number_heavy=True,
                seconds=0.05,
            )
            for i in range(len(blobs))
        ],
    )

    class _UnusedRouter:
        calls = 0

        async def complete(self, **kw):
            self.calls += 1
            return RouteResult(LLMResponse(text=""), "anthropic", "vision")

    router = _UnusedRouter()
    text, note = await ocr_document(tif, router, home=tmp_path / "home")
    assert router.calls == 0
    assert "[page 1]" in text and "TIFF page 1" in text
    assert "[page 2]" in text and "TIFF page 2" in text
    assert "2 of 2 page(s) transcribed" in note


async def test_no_vision_empty_note_preserves_budget_and_discourages_scratch_rotation(tmp_path):
    pdf = tmp_path / "blank_scan.pdf"
    _make_rotated_scanned_pdf(pdf, pdf_rotate=0)
    img = tmp_path / "blank.png"
    _marker_image((100, 100)).save(img)

    class _BlankRouter:
        async def complete(self, **kw):
            return RouteResult(LLMResponse(text=""), "deepseek", "deepseek-chat")

    t_pdf, note_pdf = await ocr_pdf(pdf, _BlankRouter())
    assert t_pdf == ""
    assert "returned no transcription" in note_pdf
    assert "do not create rotated" in note_pdf.lower()
    assert ocr_pages_spent(note_pdf, t_pdf, 5) == 5

    t_img, note_img = await ocr_image(img, _BlankRouter())
    assert t_img == ""
    assert "returned no transcription" in note_img
    assert "do not create rotated" in note_img.lower()


# ----------------------------------------------- TurnLoopGuard document dedup --


async def test_turn_loop_guard_dedups_read_document_and_invalidates_on_edit(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "client_docs"
    outside.mkdir()
    doc = outside / "1099S.pdf"
    doc.write_bytes(b"%PDF-1.4 v1")

    guard = TurnLoopGuard(workspace=ws, enable_read_dedup=True)

    # First read in round 0 is never deduped.
    assert guard.dedup_read("read_document", {"path": str(doc)}, round_index=0) is None
    await guard.observe("read_document", {"path": str(doc)}, ok=True, round_index=0)

    # Identical read_document in round 1 returns the compact 1-line pointer.
    ptr = guard.dedup_read("read_document", {"path": str(doc)}, round_index=1)
    assert ptr is not None and "already read in round 1" in ptr

    # Identical list_folder in round 1 also dedups.
    await guard.observe("list_folder", {"path": str(outside)}, ok=True, round_index=0)
    fptr = guard.dedup_read("list_folder", {"path": str(outside)}, round_index=1)
    assert fptr is not None and "already read in round 1" in fptr

    # Modifying the external file on disk invalidates the cached read_document stat stamp.
    doc.write_bytes(b"%PDF-1.4 v2 with more bytes so size changes")
    assert guard.dedup_read("read_document", {"path": str(doc)}, round_index=2) is None

    # UNC paths never crash or block when computing stat stamps.
    assert guard._path_stat_stamp("read_document", {"path": r"\\fileserver\tax\1099S.pdf"}) is None
