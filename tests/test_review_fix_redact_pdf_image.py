"""A value on a scanned page is never called "verified gone" (review, 2026-12-20).

A SEARCHABLE scan — a page picture with an invisible word layer over it, what
most scanners and OCR tools produce — has a text layer, so it passes the
no-text-layer guard. The in-place redactor then took the words out of the
layer and drew a black box, the check after writing read only text (it skips
pictures), and the tool said the value was "verified gone from the output (not
merely covered)" while the picture still showed it to anyone who opened the
file.

Now a page whose value is drawn in an INVISIBLE word layer over a picture is
refused in words and nothing is written. Visible text over a picture (a
background, a logo) is a digital page and is still redacted in place.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pikepdf")
pytest.importorskip("pdfplumber")
pytest.importorskip("fpdf")
pytest.importorskip("PIL")

from iron_jarvis.documents import pdf_redact  # noqa: E402
from iron_jarvis.documents.readers import extract_text  # noqa: E402
from iron_jarvis.documents.redact import redact_file  # noqa: E402

SSN = "123-45-6789"
LINES = [f"Taxpayer SSN {SSN}"] + [
    f"Line {i} of the scanned page with ordinary words in it." for i in range(40)
]


def _picture(path: Path, size: tuple[int, int], lines: list[str]) -> Path:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((40, 40 + i * 20), line, fill="black")
    img.save(path)
    return path


def _searchable_scan(tmp_path: Path, *, strips: int = 1) -> Path:
    """A picture of the page, with the words laid over it as an invisible
    layer — the shape a scanner's "searchable PDF" has. ``strips`` > 1 stores
    the picture as that many horizontal bands, as some scanners do, so no
    single picture covers half the page."""
    from fpdf import FPDF
    from fpdf.enums import TextMode
    from PIL import Image

    png = _picture(tmp_path / "page.png", (620, 877), LINES)
    pdf = FPDF(unit="pt", format=(595, 842))
    pdf.add_page()
    if strips == 1:
        pdf.image(str(png), x=0, y=0, w=595, h=842)
    else:
        full = Image.open(png)
        band_px, band_pt = 877 // strips, 842 / strips
        for i in range(strips):
            band = tmp_path / f"band{i}.png"
            full.crop((0, i * band_px, 620, (i + 1) * band_px)).save(band)
            pdf.image(str(band), x=0, y=i * band_pt, w=595, h=band_pt)
    pdf.set_font("Helvetica", size=10)
    pdf.text_mode = TextMode.INVISIBLE
    for i, line in enumerate(LINES):
        pdf.text(40, 52 + i * 18, line)
    out = tmp_path / "scan.pdf"
    pdf.output(str(out))
    return out


def _digital_with_picture(tmp_path: Path, *, background: bool) -> Path:
    """Ordinary VISIBLE text, plus a picture: a page-sized background (a slide
    export, a statement's security pattern) or a small logo."""
    from fpdf import FPDF

    pdf = FPDF(unit="pt", format=(595, 842))
    pdf.add_page()
    if background:
        png = _picture(tmp_path / "bg.png", (300, 420), ["PATTERN"] * 15)
        pdf.image(str(png), x=0, y=0, w=595, h=842)
    else:
        png = _picture(tmp_path / "logo.png", (80, 80), ["LOGO"])
        pdf.image(str(png), x=480, y=700, w=60, h=60)
    pdf.set_font("Helvetica", size=12)
    pdf.text(50, 70, f"Taxpayer SSN {SSN}")
    for i in range(10):
        pdf.text(50, 120 + i * 16, f"Ordinary line {i} of a typed return page.")
    out = tmp_path / "digital.pdf"
    pdf.output(str(out))
    return out


def test_searchable_scan_is_refused_not_called_verified_gone(tmp_path):
    src = _searchable_scan(tmp_path)
    assert SSN in extract_text(src, use_ocr_cache=False)  # it HAS a text layer
    dst = tmp_path / "scan.redacted.pdf"
    before = src.read_bytes()

    with pytest.raises(ValueError) as info:
        redact_file(src, dst, style="black", only_terms=[SSN])
    message = str(info.value)
    assert "picture" in message and "page 1" in message
    assert "verified gone" not in message
    assert not dst.exists()  # nothing that looks redacted is left behind
    assert src.read_bytes() == before


def test_redact_pdf_raises_value_on_picture_before_writing(tmp_path):
    src = _searchable_scan(tmp_path)
    dst = tmp_path / "o.pdf"
    with pytest.raises(pdf_redact.ValueOnPicture) as info:
        pdf_redact.redact_pdf(src, dst, values=[SSN])
    assert info.value.pages == [1]
    assert not dst.exists()


def test_redact_pdf_without_boxes_still_refuses_a_scan(tmp_path):
    """Drawing no boxes does not make the picture any less visible."""
    src = _searchable_scan(tmp_path)
    with pytest.raises(pdf_redact.ValueOnPicture):
        pdf_redact.redact_pdf(src, tmp_path / "o.pdf", values=[SSN], draw_boxes=False)


def test_scan_stored_as_strips_is_refused(tmp_path):
    """No single strip covers half the page; the invisible word layer over
    them is what marks the page as a scan."""
    src = _searchable_scan(tmp_path, strips=4)
    dst = tmp_path / "o.pdf"
    with pytest.raises(ValueError, match="picture"):
        redact_file(src, dst, style="black", only_terms=[SSN])
    assert not dst.exists()


def test_visible_text_over_a_full_page_background_is_redacted_in_place(tmp_path):
    """No over-refusal: a digital page drawn over a background picture keeps
    working as before — removed, verified, layout kept."""
    src = _digital_with_picture(tmp_path, background=True)
    dst = tmp_path / "o.pdf"
    counts, note = redact_file(src, dst, style="black", only_terms=[SSN])
    assert counts == {"ssn": 1}
    assert "redacted in place" in note
    assert SSN not in extract_text(dst)


def test_small_picture_away_from_the_value_is_still_redacted_in_place(tmp_path):
    src = _digital_with_picture(tmp_path, background=False)
    dst = tmp_path / "o.pdf"
    counts, note = redact_file(src, dst, style="black", only_terms=[SSN])
    assert counts == {"ssn": 1}
    assert "redacted in place" in note
    assert SSN not in extract_text(dst)
