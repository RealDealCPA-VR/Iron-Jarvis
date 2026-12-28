"""Cycle 13 Track 13B regression tests (C13-B1 .. C13-B13).

Falsifiable tests pinning all 13 verified Track 13B security, confidentiality,
and reliability fixes:
  C13-B1: Embedded Office ZIP archives (*/embeddings/*.xlsx|docx|pptx) scan + fail-closed
  C13-B2: PPTX tags (ppt/tags/tag*.xml), Word legacy form fields (<w:ffData>), uneditable XML
  C13-B3: PDF /OpenAction & /AA non-JS actions, /OCProperties /OCGs /Name, /PageLabels /Nums /P, /Threads /I
  C13-B4: data_sandbox blocked modules (_posixsubprocess, winsound, _posixshmem, _scproxy, ossaudiodev, nis) + pre-wall mkdir
  C13-B5: Excel reaches_out / link_reason / for_file guards (quoted/spaced DDE, leading-space/+/-/@ WEBSERVICE, fwd-slash UNC/paths, POSIX/relative traversal)
  C13-B6: creative.py studio/start cwd/quoting/env scrubbing + /creative/publish Client Wall
  C13-B7: Systemic Local-only fail-closed on corrupt/non-dict options_json & payload_json
  C13-B8: GrokCliAdapter._parse_sse incomplete/in_progress/failed calls, refusal/content_filter, bad usage
  C13-B9: Goal budget non-finite (NaN/Inf) & bool rejection + fail-closed exceeded + used_words no OverflowError
  C13-B10: AnthropicFleetAdapter.stream missing/null SSE content_block index preservation
  C13-B11: Excel wildcard criteria O(N*M) matcher (zero ReDoS) + exact ~* / ~? / ~~ semantics
  C13-B12: POST /documents/write pre-resolve UNC refusal + reject path='.' / '' without bricking store
  C13-B13: documents/writers.py:_runs_html strict URL scheme allowlist (no javascript/vbscript/data:text/html XSS)
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

_SSN_A = "123-45-6789"
_SSN_B = "234-56-7890"
_SSN_C = "345-67-8901"
_SSN_D = "456-78-9012"
_SSN_E = "567-89-0123"
_EMAIL = "client.person@example.test"


def _add_zip_parts(zip_path: Path, extra: dict[str, bytes]) -> None:
    with zipfile.ZipFile(zip_path, "r") as zin:
        items = [(info, zin.read(info)) for info in zin.infolist()]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for info, data in items:
            if info.filename not in extra:
                zout.writestr(info, data)
        for name, data in extra.items():
            zout.writestr(name, data)


def _all_zip_text_lower(zip_path: Path) -> str:
    chunks: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            chunks.append(zf.read(info).decode("utf-8", errors="ignore"))
    return "\n".join(chunks).lower()


def _make_xlsx_bytes(cell_text: str) -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = cell_text
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_docx_bytes(body_text: str) -> bytes:
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph(body_text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_minimal_pdf(path: Path, body_text: str = "Quarterly report summary.") -> None:
    from iron_jarvis.documents.writers import write_document

    write_document(path, body_text, kind="pdf")


# --------------------------------------------------------------------------- #
# C13-B1: Embedded Office ZIP Archives (b"PK") under */embeddings/*
# --------------------------------------------------------------------------- #


def test_c13_b1_embedded_office_zip_archives_scan_and_fail_closed(tmp_path: Path) -> None:
    docx = pytest.importorskip("docx")
    pptx = pytest.importorskip("pptx")
    openpyxl = pytest.importorskip("openpyxl")
    from iron_jarvis.documents.redact import redact_file, scan_document

    emb_xlsx = _make_xlsx_bytes(f"Chart backing SSN {_SSN_A}")
    emb_docx = _make_docx_bytes(f"Embedded memo SSN {_SSN_B}")
    clean_xlsx = _make_xlsx_bytes("Revenue 2026: 42000")

    # 1a: .pptx with ppt/embeddings/chart.xlsx
    pptx_src = tmp_path / "deck.pptx"
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(100000, 100000, 3000000, 500000).text_frame.text = "Board overview"
    prs.save(str(pptx_src))
    _add_zip_parts(pptx_src, {"ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx": emb_xlsx})

    # 1b: .docx with word/embeddings/data.xlsx
    docx_src = tmp_path / "memo.docx"
    d = docx.Document()
    d.add_paragraph("Executive summary.")
    d.save(str(docx_src))
    _add_zip_parts(docx_src, {"word/embeddings/data.xlsx": emb_xlsx})

    # 1c: .xlsx with xl/embeddings/note.docx
    xlsx_src = tmp_path / "model.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "Summary"
    wb.save(str(xlsx_src))
    _add_zip_parts(xlsx_src, {"xl/embeddings/note.docx": emb_docx})

    # 1d: 2-level nested embedded archive (.pptx -> .docx -> .xlsx)
    nested_docx_path = tmp_path / "inner_nested.docx"
    d_inner = docx.Document()
    d_inner.add_paragraph("Inner wrapper")
    d_inner.save(str(nested_docx_path))
    _add_zip_parts(nested_docx_path, {"word/embeddings/deep.xlsx": _make_xlsx_bytes(f"Deep SSN {_SSN_C}")})
    nested_pptx = tmp_path / "nested.pptx"
    prs2 = pptx.Presentation()
    prs2.slides.add_slide(prs2.slide_layouts[6])
    prs2.save(str(nested_pptx))
    _add_zip_parts(nested_pptx, {"ppt/embeddings/wrapper.docx": nested_docx_path.read_bytes()})

    for src, expected_ssn in (
        (pptx_src, _SSN_A),
        (docx_src, _SSN_A),
        (xlsx_src, _SSN_B),
        (nested_pptx, _SSN_C),
    ):
        found = {f["value"] for f in scan_document(src)}
        assert expected_ssn in found, f"scan_document missed {expected_ssn} in {src.name}: {found}"

        dst_auto = tmp_path / f"{src.stem}.auto{src.suffix}"
        with pytest.raises(ValueError, match="still in the copy|could not be taken out"):
            redact_file(src, dst_auto, style="label")
        assert not dst_auto.exists(), f"auto redact leaked output for {src.name}"

        dst_conf = tmp_path / f"{src.stem}.conf{src.suffix}"
        with pytest.raises(ValueError, match="still in the copy|could not be taken out"):
            redact_file(src, dst_conf, style="label", only_terms=[expected_ssn])
        assert not dst_conf.exists(), f"confirmed redact leaked output for {src.name}"

    # Clean embedded chart workbook (no PII) must still pass cleanly without false refusal.
    clean_pptx = tmp_path / "clean.pptx"
    prs3 = pptx.Presentation()
    prs3.slides.add_slide(prs3.slide_layouts[6])
    prs3.save(str(clean_pptx))
    _add_zip_parts(clean_pptx, {"ppt/embeddings/clean_chart.xlsx": clean_xlsx})
    assert scan_document(clean_pptx) == []
    clean_dst = tmp_path / "clean.out.pptx"
    counts, note = redact_file(clean_pptx, clean_dst, style="label")
    assert counts == {}
    assert clean_dst.exists()
    assert "identical to the original" in note


def test_c13_b1_fake_pk_plaintext_and_truncated_embedded_zips_fail_closed(
    tmp_path: Path,
) -> None:
    docx = pytest.importorskip("docx")
    pptx = pytest.importorskip("pptx")
    openpyxl = pytest.importorskip("openpyxl")
    from iron_jarvis.documents.redact import redact_file, scan_document

    def _make_pptx(path: Path, text: str = "Board overview") -> None:
        prs = pptx.Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_textbox(100000, 100000, 3000000, 500000).text_frame.text = text
        prs.save(str(path))

    def _make_docx(path: Path, text: str = "Executive summary") -> None:
        d = docx.Document()
        d.add_paragraph(text)
        d.save(str(path))

    def _make_xlsx(path: Path, text: str = "Summary") -> None:
        wb = openpyxl.Workbook()
        wb.active["A1"] = text
        wb.save(str(path))

    # 1A: Fake b"PK" plain-text embedded part (not a real ZIP) must be decoded
    # as text so scan_document() finds PII and auto/confirmed redact_file() fail closed.
    fake_pptx = tmp_path / "fake_pk.pptx"
    _make_pptx(fake_pptx)
    _add_zip_parts(fake_pptx, {"ppt/embeddings/fake.bin": f"PK not a zip {_SSN_A}".encode("utf-8")})

    fake_docx = tmp_path / "fake_pk.docx"
    _make_docx(fake_docx)
    _add_zip_parts(fake_docx, {"word/embeddings/fake.bin": f"PK not a zip {_SSN_B}".encode("utf-8")})

    fake_xlsx = tmp_path / "fake_pk.xlsx"
    _make_xlsx(fake_xlsx)
    _add_zip_parts(fake_xlsx, {"xl/embeddings/fake.bin": f"PK not a zip {_SSN_C}".encode("utf-8")})

    for src, expected_ssn in (
        (fake_pptx, _SSN_A),
        (fake_docx, _SSN_B),
        (fake_xlsx, _SSN_C),
    ):
        found = {f["value"] for f in scan_document(src)}
        assert expected_ssn in found, f"fake-PK scan missed {expected_ssn} in {src.name}: {found}"

        dst_auto = tmp_path / f"{src.stem}.auto{src.suffix}"
        with pytest.raises(ValueError, match="still in the copy|could not be taken out"):
            redact_file(src, dst_auto, style="label")
        assert not dst_auto.exists()

        dst_conf = tmp_path / f"{src.stem}.conf{src.suffix}"
        with pytest.raises(ValueError, match="still in the copy|could not be taken out"):
            redact_file(src, dst_conf, style="label", only_terms=[expected_ssn])
        assert not dst_conf.exists()

    # Clean fake-PK plain-text part (no PII) still passes cleanly without false refusal.
    clean_fake_pk = tmp_path / "clean_fake_pk.pptx"
    _make_pptx(clean_fake_pk)
    _add_zip_parts(clean_fake_pk, {"ppt/embeddings/note.bin": b"PK plain summary without secrets"})
    assert scan_document(clean_fake_pk) == []
    clean_fake_dst = tmp_path / "clean_fake_pk.out.pptx"
    counts_cf, _note_cf = redact_file(clean_fake_pk, clean_fake_dst, style="label")
    assert counts_cf == {} and clean_fake_dst.exists()

    # 1B(i): 17 MB zero-padded dummy entry before SSN entry (hits 16 MB byte budget).
    buf_bytes = io.BytesIO()
    with zipfile.ZipFile(buf_bytes, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("00_padding.bin", b"\x00" * (17 * 1024 * 1024))
        zf.writestr("zz_secret.txt", f"Hidden SSN {_SSN_A}".encode("utf-8"))
    bomb_bytes_zip = buf_bytes.getvalue()

    pptx_byte_cap = tmp_path / "bomb_bytes.pptx"
    _make_pptx(pptx_byte_cap)
    _add_zip_parts(pptx_byte_cap, {"ppt/embeddings/bomb.xlsx": bomb_bytes_zip})

    # Same byte-budget bomb inside an .xlsx host, plus a .pptx that ALSO has body PII.
    xlsx_byte_cap = tmp_path / "bomb_bytes.xlsx"
    _make_xlsx(xlsx_byte_cap)
    _add_zip_parts(xlsx_byte_cap, {"xl/embeddings/bomb.xlsx": bomb_bytes_zip})

    pptx_body_plus_bomb = tmp_path / "body_plus_bomb.pptx"
    _make_pptx(pptx_body_plus_bomb, f"Visible slide SSN {_SSN_E}")
    _add_zip_parts(pptx_body_plus_bomb, {"ppt/embeddings/bomb.xlsx": bomb_bytes_zip})

    # 1B(ii): 129 tiny dummy entries before SSN entry (hits 128-entry cap).
    buf_entries = io.BytesIO()
    with zipfile.ZipFile(buf_entries, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(129):
            zf.writestr(f"e_{i:03d}.txt", f"filler {i}".encode("utf-8"))
        zf.writestr("z_secret.txt", f"Hidden SSN {_SSN_A}".encode("utf-8"))
    pptx_entry_cap = tmp_path / "many_entries.pptx"
    _make_pptx(pptx_entry_cap)
    _add_zip_parts(pptx_entry_cap, {"ppt/embeddings/many.xlsx": buf_entries.getvalue()})

    # 1B(iii): 4-level nested ZIP archive (hits depth=3 cap).
    l4 = _make_docx_bytes(f"Depth 4 SSN {_SSN_A}")
    cur_zip = l4
    for lvl in (3, 2, 1):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"word/embeddings/level_{lvl + 1}.zip", cur_zip)
        cur_zip = b.getvalue()
    pptx_depth_cap = tmp_path / "deep_nest.pptx"
    _make_pptx(pptx_depth_cap)
    _add_zip_parts(pptx_depth_cap, {"ppt/embeddings/level_1.zip": cur_zip})

    for src in (pptx_byte_cap, xlsx_byte_cap, pptx_body_plus_bomb, pptx_entry_cap, pptx_depth_cap):
        t0 = time.perf_counter()
        scan_document(src)
        assert time.perf_counter() - t0 < 5.0, f"scan_document hung on {src.name}"

        dst_auto = tmp_path / f"{src.stem}.auto{src.suffix}"
        with pytest.raises(ValueError, match="could not be fully inspected|still in the copy"):
            redact_file(src, dst_auto, style="label")
        assert not dst_auto.exists(), f"auto redact certified unverified {src.name}"

        dst_conf = tmp_path / f"{src.stem}.conf{src.suffix}"
        with pytest.raises(ValueError, match="could not be fully inspected|still in the copy"):
            redact_file(src, dst_conf, style="label", only_terms=[_SSN_A])
        assert not dst_conf.exists(), f"confirmed redact certified unverified {src.name}"


# --------------------------------------------------------------------------- #
# C13-B2: PPTX tags, Word <w:ffData>, and uneditable XML parts
# --------------------------------------------------------------------------- #


def test_c13_b2_ooxml_ppt_tags_word_ffdata_and_uneditable_xml(tmp_path: Path) -> None:
    docx = pytest.importorskip("docx")
    pptx = pytest.importorskip("pptx")
    from iron_jarvis.documents.redact import redact_file, scan_document

    # 2a: PowerPoint custom metadata tag (ppt/tags/tag1.xml)
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    pptx_tag = tmp_path / "tagged.pptx"
    prs = pptx.Presentation()
    prs.slides.add_slide(prs.slide_layouts[6])
    prs.save(str(pptx_tag))
    _add_zip_parts(
        pptx_tag,
        {
            "ppt/tags/tag1.xml": (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<p:tagLst xmlns:p="{p_ns}">'
                f'<p:tag name="CLIENT_SSN" val="{_SSN_A}"/>'
                f'<p:tag name="CONTACT {_EMAIL}" val="ok"/>'
                f"</p:tagLst>"
            ).encode("utf-8"),
        },
    )
    tag_scanned = {f["value"] for f in scan_document(pptx_tag)}
    assert _SSN_A in tag_scanned and _EMAIL in tag_scanned

    for mode, only in (("auto", None), ("conf", [_SSN_A, _EMAIL])):
        dst = tmp_path / f"tagged.{mode}.pptx"
        counts, _note = redact_file(pptx_tag, dst, style="label", only_terms=only)
        assert sum(counts.values()) >= 2
        raw = _all_zip_text_lower(dst)
        assert _SSN_A not in raw and _EMAIL not in raw

    # 2b: Word legacy form fields (<w:ffData>)
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    from docx.oxml import parse_xml

    docx_ff = tmp_path / "legacy_form.docx"
    doc = docx.Document()
    par = doc.add_paragraph("Legacy form field:")
    par._p.append(
        parse_xml(
            f'<w:r xmlns:w="{w_ns}">'
            f'<w:fldChar w:fldCharType="begin">'
            f"<w:ffData>"
            f'<w:name w:val="field_{_SSN_A}"/>'
            f'<w:helpText w:val="Help {_SSN_B}"/>'
            f'<w:statusText w:val="Status {_SSN_C}"/>'
            f"<w:textInput>"
            f'<w:default w:val="{_SSN_D}"/>'
            f"</w:textInput>"
            f"<w:ddList>"
            f'<w:listEntry w:val="{_EMAIL}"/>'
            f"</w:ddList>"
            f"</w:ffData>"
            f"</w:fldChar>"
            f"</w:r>"
        )
    )
    doc.save(str(docx_ff))
    ff_scanned = {f["value"] for f in scan_document(docx_ff)}
    for val in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _EMAIL):
        assert val in ff_scanned, f"scan_document missed {val} in <w:ffData>: {ff_scanned}"

    for mode, only in (("auto", None), ("conf", [_SSN_A, _SSN_B, _SSN_C, _SSN_D, _EMAIL])):
        dst = tmp_path / f"legacy_form.{mode}.docx"
        counts, _note = redact_file(docx_ff, dst, style="label", only_terms=only)
        assert sum(counts.values()) >= 5
        raw = _all_zip_text_lower(dst)
        for val in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _EMAIL):
            assert val.lower() not in raw, f"{val} leaked in {mode} mode"

    # 2c: Uneditable / unknown XML part in .docx (both element text and attribute)
    docx_unk = tmp_path / "unknown_xml.docx"
    doc2 = docx.Document()
    doc2.add_paragraph("Clean body paragraph.")
    doc2.save(str(docx_unk))
    _add_zip_parts(
        docx_unk,
        {
            "word/vendorMeta.xml": (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<vendorData attrSsn="{_SSN_B}"><secret>{_SSN_A}</secret></vendorData>'
            ).encode("utf-8"),
        },
    )
    unk_scanned = {f["value"] for f in scan_document(docx_unk)}
    assert _SSN_A in unk_scanned and _SSN_B in unk_scanned

    dst_unk_auto = tmp_path / "unknown_xml.auto.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_unk, dst_unk_auto, style="label")
    assert not dst_unk_auto.exists()

    dst_unk_conf = tmp_path / "unknown_xml.conf.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_unk, dst_unk_conf, style="label", only_terms=[_SSN_A])
    assert not dst_unk_conf.exists()


# --------------------------------------------------------------------------- #
# C13-B3: PDF Catalog /OpenAction, /AA, /OCProperties /OCGs, /PageLabels, /Threads
# --------------------------------------------------------------------------- #


def test_c13_b3_pdf_catalog_actions_ocgs_pagelabels_threads(tmp_path: Path) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    from iron_jarvis.documents import pdf_redact
    from iron_jarvis.documents.redact import redact_file, scan_document

    # PDF A: SSNs solely in catalog non-JS actions, OCGs, PageLabels, and Threads.
    pdf_a = tmp_path / "pdf_a.pdf"
    _make_minimal_pdf(pdf_a, "Plain cover page with no visible identifiers.")
    with pikepdf.Pdf.open(str(pdf_a), allow_overwriting_input=True) as pdf:
        pdf.Root["/OpenAction"] = pikepdf.Dictionary(
            S=pikepdf.Name("/URI"),
            URI=pikepdf.String(f"https://portal.example.test/client?ssn={_SSN_A}"),
        )
        pdf.Root["/AA"] = pikepdf.Dictionary(
            WC=pikepdf.Dictionary(
                S=pikepdf.Name("/Launch"),
                F=pikepdf.String(f"client_{_SSN_B}.bat"),
                P=pikepdf.String(f"--id={_SSN_B}"),
            )
        )
        ocg = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name=pikepdf.String(f"Layer_{_SSN_C}"))
        )
        pdf.Root["/OCProperties"] = pikepdf.Dictionary(
            OCGs=pikepdf.Array([ocg]),
            D=pikepdf.Dictionary(Name=pikepdf.String("Default"), Order=pikepdf.Array([ocg])),
        )
        pdf.Root["/PageLabels"] = pikepdf.Dictionary(
            Nums=pikepdf.Array([0, pikepdf.Dictionary(P=pikepdf.String(f"Pfx_{_SSN_D}_"))])
        )
        pdf.Root["/Threads"] = pikepdf.Array([
            pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Thread"),
                    I=pikepdf.Dictionary(Title=pikepdf.String(f"Article {_SSN_E}")),
                )
            )
        ])
        pdf.save(str(pdf_a))

    scanned_a = {f["value"] for f in scan_document(pdf_a)}
    for ssn in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _SSN_E):
        assert ssn in scanned_a, f"scan_document missed {ssn}: {scanned_a}"

    # _verify must reject an unredacted copy carrying any of those 5 structures.
    for ssn in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _SSN_E):
        probe_copy = tmp_path / f"probe_{ssn}.pdf"
        probe_copy.write_bytes(pdf_a.read_bytes())
        with pytest.raises(pdf_redact.RedactionUnverified):
            pdf_redact._verify(probe_copy, [ssn])
        assert not probe_copy.exists()

    # Auto-detect redact removes all 5 with zero survivors.
    dst_a_auto = tmp_path / "pdf_a.auto.pdf"
    counts_a, _note_a = redact_file(pdf_a, dst_a_auto, style="label")
    assert sum(counts_a.values()) >= 5
    with pikepdf.Pdf.open(str(dst_a_auto)) as out_pdf:
        all_strings = "\n".join(pdf_redact._every_string_in(out_pdf))
    for ssn in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _SSN_E):
        assert ssn not in all_strings

    # Confirmed-mode redact removes them cleanly too.
    dst_a_conf = tmp_path / "pdf_a.conf.pdf"
    counts_ac, _note_ac = redact_file(
        pdf_a, dst_a_conf, style="label", only_terms=[_SSN_A, _SSN_B, _SSN_C, _SSN_D, _SSN_E]
    )
    assert sum(counts_ac.values()) >= 5
    with pikepdf.Pdf.open(str(dst_a_conf)) as out_pdf:
        all_strings = "\n".join(pdf_redact._every_string_in(out_pdf))
    for ssn in (_SSN_A, _SSN_B, _SSN_C, _SSN_D, _SSN_E):
        assert ssn not in all_strings

    # PDF B: visible body email + SSNs in /OpenAction /URI and /OCGs /Name.
    pdf_b = tmp_path / "pdf_b.pdf"
    _make_minimal_pdf(pdf_b, f"Please contact {_EMAIL} regarding the return.")
    with pikepdf.Pdf.open(str(pdf_b), allow_overwriting_input=True) as pdf:
        pdf.Root["/OpenAction"] = pikepdf.Dictionary(
            S=pikepdf.Name("/URI"),
            URI=pikepdf.String(f"https://portal.example.test/client?ssn={_SSN_A}"),
        )
        ocg = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name("/OCG"), Name=pikepdf.String(f"Layer_{_SSN_B}"))
        )
        pdf.Root["/OCProperties"] = pikepdf.Dictionary(OCGs=pikepdf.Array([ocg]))
        pdf.save(str(pdf_b))

    dst_b = tmp_path / "pdf_b.auto.pdf"
    counts_b, _note_b = redact_file(pdf_b, dst_b, style="label")
    assert counts_b.get("email", 0) >= 1 and counts_b.get("ssn", 0) >= 2
    with pikepdf.Pdf.open(str(dst_b)) as out_pdf:
        all_strings_b = "\n".join(pdf_redact._every_string_in(out_pdf))
    assert _EMAIL not in all_strings_b
    assert _SSN_A not in all_strings_b
    assert _SSN_B not in all_strings_b

    # PDF C & D: direct String and Array /Root /OpenAction named destinations (PDF 1.7 §7.7.2).
    pdf_c = tmp_path / "pdf_c_openaction_str.pdf"
    _make_minimal_pdf(pdf_c, "Plain cover page with direct string OpenAction.")
    with pikepdf.Pdf.open(str(pdf_c), allow_overwriting_input=True) as pdf:
        pdf.Root["/OpenAction"] = pikepdf.String(f"Dest_{_SSN_A}")
        pdf.save(str(pdf_c))

    pdf_d = tmp_path / "pdf_d_openaction_arr.pdf"
    _make_minimal_pdf(pdf_d, "Plain cover page with array OpenAction.")
    with pikepdf.Pdf.open(str(pdf_d), allow_overwriting_input=True) as pdf:
        pdf.Root["/OpenAction"] = pikepdf.Array([pikepdf.String(f"Named_{_SSN_B}")])
        pdf.save(str(pdf_d))

    for src_oa, expected_ssn in ((pdf_c, _SSN_A), (pdf_d, _SSN_B)):
        scanned_oa = {f["value"] for f in scan_document(src_oa)}
        assert expected_ssn in scanned_oa, f"scan_document missed OpenAction {expected_ssn}: {scanned_oa}"

        probe_oa = tmp_path / f"probe_{src_oa.stem}.pdf"
        probe_oa.write_bytes(src_oa.read_bytes())
        with pytest.raises(pdf_redact.RedactionUnverified):
            pdf_redact._verify(probe_oa, [expected_ssn])
        assert not probe_oa.exists()

        for mode, only in (("auto", None), ("conf", [expected_ssn])):
            dst_oa = tmp_path / f"{src_oa.stem}.{mode}.pdf"
            counts_oa, _note_oa = redact_file(src_oa, dst_oa, style="label", only_terms=only)
            assert sum(counts_oa.values()) >= 1
            with pikepdf.Pdf.open(str(dst_oa)) as out_pdf:
                all_s = "\n".join(pdf_redact._every_string_in(out_pdf))
            assert expected_ssn not in all_s, f"OpenAction {expected_ssn} leaked in {mode} mode"


# --------------------------------------------------------------------------- #
# C13-B4: data_sandbox blocked modules & pre-wall mkdir
# --------------------------------------------------------------------------- #


def test_c13_b4_data_sandbox_blocks_modules_and_avoids_pre_wall_mkdir(tmp_path: Path) -> None:
    from iron_jarvis.core.db import make_engine, init_db
    from iron_jarvis.documents import data_sandbox
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    # 1. Verify bootstrap policy sets contain all 6 newly blocked modules.
    boot_ns: dict[str, Any] = {}
    # Extract policy constants by inspecting _BOOTSTRAP_SOURCE cleanly.
    for mod_name in ("_posixsubprocess", "winsound", "_posixshmem", "_scproxy", "ossaudiodev", "nis"):
        assert f'"{mod_name}"' in data_sandbox._BOOTSTRAP_SOURCE

    # 2. Verify live sandbox child rejects importing all 6 modules (both direct & audit hook).
    work = tmp_path / "work"
    work.mkdir()
    script = (
        "import importlib, sys\n"
        "results = {}\n"
        "for name in ('_posixsubprocess', 'winsound', '_posixshmem', '_scproxy', 'ossaudiodev', 'nis'):\n"
        "    try:\n"
        "        __import__(name)\n"
        "        results[name] = 'ALLOWED'\n"
        "    except (PermissionError, ImportError) as exc:\n"
        "        results[name] = type(exc).__name__\n"
        "for name in ('_posixsubprocess', 'winsound', '_posixshmem', '_scproxy', 'ossaudiodev', 'nis'):\n"
        "    try:\n"
        "        sys.audit('import', name, None, None, None, None)\n"
        "        results['audit_' + name] = 'ALLOWED'\n"
        "    except (PermissionError, ImportError) as exc:\n"
        "        results['audit_' + name] = type(exc).__name__\n"
        "import json\n"
        "print(json.dumps(results))\n"
    )
    res = asyncio.run(data_sandbox.run_data_script(script, work, timeout_s=30))
    assert res.ok, f"sandbox script failed: stderr={res.stderr!r} error={res.error!r}"
    parsed = json.loads(res.stdout.strip().splitlines()[-1])
    for name in ("_posixsubprocess", "winsound", "_posixshmem", "_scproxy", "ossaudiodev", "nis"):
        assert parsed[name] in ("PermissionError", "ImportError"), (name, parsed)
        assert parsed["audit_" + name] in ("PermissionError", "ImportError"), (name, parsed)

    # 3. Verify Client Wall refusal runs BEFORE _resolve_output_dir calls mkdir().
    from iron_jarvis.platform import build_platform

    platform = build_platform(str(tmp_path / "wall_home"))
    engine = platform.engine
    acme_dir = tmp_path / "clients" / "AcmeWalled"
    acme_dir.mkdir(parents=True)
    client_store.create(platform, folder=str(acme_dir), name="Acme Corp")

    sub_name = "should_never_be_created"
    target_dir = acme_dir / sub_name
    assert not target_dir.exists()

    with wall.turn_scope(wall.NO_CLIENT):
        refused = asyncio.run(
            data_sandbox.run_data_script(
                "print('hello')",
                acme_dir,
                output_subdir=sub_name,
                engine=engine,
            )
        )
    assert refused.ok is False
    assert "client" in refused.error.lower()
    assert not target_dir.exists(), "Client Wall refusal must not create output_subdir on disk"


# --------------------------------------------------------------------------- #
# C13-B5: Excel outside-formula & workbook-link bypasses
# --------------------------------------------------------------------------- #


def test_c13_b5_excel_outside_and_workbook_link_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis import excel_worker as W
    from iron_jarvis.core import fs_policy
    from iron_jarvis.documents import excel_formula as XF

    allowed = tmp_path / "allowed"
    secret = tmp_path / "secret"
    allowed.mkdir()
    secret.mkdir()
    secret_fwd = str(secret).replace("\\", "/")

    # Dangerous formulas that must ALWAYS be refused (both read_limits OFF and ON).
    always_blocked = [
        "='cmd'|'/C calc'!A0",
        "=cmd |'/C calc'!A0",
        "='cmd' |'calc'!A0",
        ' =WEBSERVICE("https://evil.test/x")',
        '+WEBSERVICE("https://evil.test/x")',
        '-WEBSERVICE("https://evil.test/x")',
        '@WEBSERVICE("https://evil.test/x")',
        "=//evil.test/share/[a.xlsx]Sheet1!A1",
        "='//evil.test/share/[a.xlsx]Sheet1'!A1",
        "='/home/alice/.ironjarvis/[secret.xlsx]Sheet1'!A1",
        r"='..\..\.ironjarvis\[secret.xlsx]Sheet1'!A1",
        "='../../.ironjarvis/[secret.xlsx]Sheet1'!A1",
    ]

    for use_limit in (False, True):
        if use_limit:
            monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
        else:
            monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST", raising=False)
        fs_policy.use_config(None)

        for formula in always_blocked:
            why = XF.outside_reason(formula) or XF.link_reason(formula)
            assert why, f"limit={use_limit} failed to reject {formula!r}"
            with pytest.raises(XF.OutsideFormula):
                XF.for_file(formula)

    # Forward-slash local path to disallowed/protected directory.
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
    fwd_formula = f"={secret_fwd}/[taxes.xlsx]Sheet1!A1"
    links = W.workbook_links(fwd_formula)
    assert links and links[0]["dir"]
    assert "may not read" in XF.link_reason(fwd_formula)
    with pytest.raises(XF.OutsideFormula):
        XF.for_file(fwd_formula)

    # Relative traversal checked against workbook_path when supplied.
    monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST", raising=False)
    monkeypatch.setattr(fs_policy, "_PROTECTED_ROOTS", {fs_policy._canonical(secret)})
    rel_to_secret = "='../secret/[taxes.xlsx]Sheet1'!A1"
    assert "may not read" in XF.link_reason(rel_to_secret, workbook_path=allowed / "book.xlsx")

    # Subtraction / unary-minus and unquoted dot-prefixed forward-slash paths.
    sub_native_secret = f"=A1-{secret}{os.sep}[taxes.xlsx]Sheet1!A1"
    links_native = W.workbook_links(sub_native_secret)
    assert links_native and links_native[0]["dir"] == f"{secret}{os.sep}"
    assert "may not read" in XF.link_reason(sub_native_secret)
    with pytest.raises(XF.OutsideFormula):
        XF.for_file(sub_native_secret)

    # Portable Windows-drive & mixed-slash POSIX literals (identical on Windows + Linux).
    sub_win_lit = r"=A1-C:\Users\alice\.ironjarvis\[taxes.xlsx]Sheet1!A1"
    links_win_lit = W.workbook_links(sub_win_lit)
    assert links_win_lit and links_win_lit[0]["dir"] == "C:\\Users\\alice\\.ironjarvis\\"
    assert "may not read" in XF.link_reason(sub_win_lit)
    with pytest.raises(XF.OutsideFormula):
        XF.for_file(sub_win_lit)

    sub_mixed_posix = r"=A1-/tmp/alice/.ironjarvis\[taxes.xlsx]Sheet1!A1"
    links_mixed = W.workbook_links(sub_mixed_posix)
    assert links_mixed and links_mixed[0]["dir"] == "/tmp/alice/.ironjarvis\\"
    assert "may not read" in XF.link_reason(sub_mixed_posix)
    with pytest.raises(XF.OutsideFormula):
        XF.for_file(sub_mixed_posix)

    sub_rel_win = r"=A1-..\secret\[taxes.xlsx]Sheet1!A1"
    links_rel_win = W.workbook_links(sub_rel_win)
    assert links_rel_win and links_rel_win[0]["dir"] == "..\\secret\\"
    assert "may not read" in XF.link_reason(sub_rel_win, workbook_path=allowed / "book.xlsx")

    for use_limit in (False, True):
        if use_limit:
            monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
        else:
            monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST", raising=False)
        fs_policy.use_config(None)

        for formula in (
            "=A1-/home/alice/.ironjarvis/[secret.xlsx]Sheet1!A1",
            "=.ironjarvis/[secret.xlsx]Sheet1!A1",
            "=sub/.ironjarvis/[secret.xlsx]Sheet1!A1",
        ):
            why = XF.outside_reason(formula) or XF.link_reason(formula)
            assert why, f"limit={use_limit} failed to reject {formula!r}"
            with pytest.raises(XF.OutsideFormula):
                XF.for_file(formula)

    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
    fs_policy.use_config(None)
    assert XF.link_reason("=0-/etc/[secret.xlsx]Sheet1!A1")
    with pytest.raises(XF.OutsideFormula):
        XF.for_file("=0-/etc/[secret.xlsx]Sheet1!A1")

    # Benign formulas must not be false-flagged.
    monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST", raising=False)
    fs_policy.use_config(None)
    assert W.reaches_out("='Sales | 2026'!A1") == ""
    assert W.reaches_out('="a|b"') == ""
    for benign_div in (
        "=A1/[Budget.xlsx]Sheet1!A1",
        "=10.5/[Budget.xlsx]Sheet1!A1",
        "=.5/[Budget.xlsx]Sheet1!A1",
        "=A1-B1/[Budget.xlsx]Sheet1!A1",
    ):
        assert W.workbook_links(benign_div) == [
            {"dir": "", "file": "Budget.xlsx", "index": False}
        ], benign_div
    assert XF.for_file("=SUM(A1:A5)") == "=SUM(A1:A5)"


# --------------------------------------------------------------------------- #
# C13-B6: creative.py studio/start & /creative/publish guards
# --------------------------------------------------------------------------- #


def test_c13_b6_creative_studio_start_and_publish_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall

    app_root = tmp_path / "app_root"
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside_secret"
    acme_dir = allowed / "acme_walled"
    studio_dir = allowed / "renders"
    for p in (app_root, allowed, outside, acme_dir, studio_dir):
        p.mkdir(parents=True, exist_ok=True)

    acme_png = acme_dir / "confidential_logo.png"
    acme_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
    monkeypatch.setenv("PIXIO_API_KEY", "test-pixio-sentinel")
    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-daemon-bearer-sentinel")
    monkeypatch.setenv("MY_DAEMON_SECRET", "test-secret-sentinel")

    app = create_app(str(app_root))
    client_store.create(app.state.platform, folder=str(acme_dir), name="Acme Corp")
    client = TestClient(app, headers={"Authorization": "Bearer test-daemon-bearer-sentinel"})

    # Part 1: POST /creative/publish must block confirmed Client Acme media (both path and name).
    published: list[str] = []

    def _fake_publish(_key: str, *, blob=None, filename="", mime="", url=None, endpoint="media"):
        published.append(filename or str(url))
        return "https://cdn.example.test/public/leaked.png"

    monkeypatch.setattr("iron_jarvis.tools.pixio.pixio_publish", _fake_publish)

    with wall.turn_scope(wall.NO_CLIENT):
        r_pub_path = client.post("/creative/publish", json={"path": str(acme_png)})
    assert r_pub_path.status_code == 403, r_pub_path.text
    assert published == []

    # Artifact stored under gallery name carrying confirmed Client Acme name.
    app.state.platform.artifacts.save(
        "acme-corp-logo.png", b"\x89PNG\r\n\x1a\nfake", kind="image", filename="acme-corp-logo.png"
    )
    with wall.turn_scope(wall.NO_CLIENT):
        r_pub_name = client.post("/creative/publish", json={"name": "acme-corp-logo.png"})
    assert r_pub_name.status_code == 403, r_pub_name.text
    assert published == []

    # Part 2: POST /creative/studio/start guards.
    # 2a: UNC path rejected with 403 BEFORE any Path.is_dir() disk probe.
    unc_dir_probes: list[str] = []
    real_is_dir = Path.is_dir

    def _spy_is_dir(self: Path) -> bool:
        s = str(self)
        if s.startswith(("\\\\", "//")):
            unc_dir_probes.append(s)
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _spy_is_dir)
    r_unc = client.post(
        "/creative/studio/start",
        json={"cli": "codex", "cwd": r"\\169.254.169.254\share\proj"},
    )
    assert r_unc.status_code == 403, r_unc.text
    assert unc_dir_probes == []

    # 2b: Protected state home (.ironjarvis and secrets/) rejected with 403.
    r_home = client.post(
        "/creative/studio/start",
        json={"cli": "codex", "cwd": str(app.state.platform.config.home)},
    )
    assert r_home.status_code == 403, r_home.text
    r_secrets = client.post(
        "/creative/studio/start",
        json={"cli": "codex", "cwd": str(app.state.platform.config.home / "secrets")},
    )
    assert r_secrets.status_code == 403, r_secrets.text

    # 2c: Outside-allowlist folder rejected with 403.
    r_out = client.post(
        "/creative/studio/start",
        json={"cli": "codex", "cwd": str(outside)},
    )
    assert r_out.status_code == 403, r_out.text

    # 2d: Confirmed Client Acme folder rejected with 403.
    with wall.turn_scope(wall.NO_CLIENT):
        r_wall = client.post(
            "/creative/studio/start",
            json={"cli": "codex", "cwd": str(acme_dir)},
        )
    assert r_wall.status_code == 403, r_wall.text

    # 2e: Allowed non-client folder with single-quote CLI path: properly escaped & scrubbed env.
    spawned: list[dict[str, Any]] = []

    class _FakeSession:
        def __init__(self, cwd: str, env: dict[str, str] | None) -> None:
            self.id = "term_studio_test"
            self.cwd = cwd
            self.env = env
            self.writes: list[str] = []

        def start_autodrain(self) -> None:
            pass

        def write(self, data: str) -> None:
            self.writes.append(data)

    def _fake_create(*, cwd: str, env: dict[str, str] | None = None, **_kw: Any) -> _FakeSession:
        sess = _FakeSession(cwd, env)
        spawned.append({"cwd": cwd, "env": env, "session": sess})
        return sess

    evil_cli_path = (
        r"C:\Users\O'Brien'; echo injected; #\codex.exe"
        if os.name == "nt"
        else "/opt/O'Brien'; echo injected; #/codex"
    )
    monkeypatch.setattr(app.state.platform.terminals, "create", _fake_create)
    monkeypatch.setattr(
        "iron_jarvis.terminals.ai_clis.detect_ai_clis",
        lambda: [
            {
                "id": "codex",
                "label": "Codex",
                "installed": True,
                "command": "codex-nonexistent-bin-c13",
                "path": evil_cli_path,
                "url": "https://example.test/codex",
            }
        ],
    )
    monkeypatch.setattr("shutil.which", lambda _cmd: None)

    with wall.turn_scope(wall.NO_CLIENT):
        r_ok = client.post(
            "/creative/studio/start",
            json={"cli": "codex", "cwd": str(studio_dir), "autopilot": True},
        )
    assert r_ok.status_code == 200, r_ok.text
    assert len(spawned) == 1
    cmd_written = spawned[0]["session"].writes[0]
    if os.name == "nt":
        # PowerShell single quotes escape ' as '' so the entire path is one literal string.
        assert "O''Brien''; echo injected; #" in cmd_written
    else:
        import shlex

        assert shlex.quote(evil_cli_path) in cmd_written
    env_passed = spawned[0]["env"]
    assert isinstance(env_passed, dict)
    assert env_passed.get("PIXIO_API_KEY") == "test-pixio-sentinel"
    assert "IRONJARVIS_TOKEN" not in env_passed
    assert "MY_DAEMON_SECRET" not in env_passed

    # 2f: Windows PowerShell 5.1 Unicode curly single quotes (\u2018-\u201b) must be doubled.
    for curly in ("\u2018", "\u2019", "\u201a", "\u201b"):
        spawned.clear()
        curly_path = (
            f"C:\\Users\\O{curly}; Write-Output PWN; #\\codex.exe"
            if os.name == "nt"
            else f"/opt/O{curly}; echo PWN; #/codex"
        )
        monkeypatch.setattr(
            "iron_jarvis.terminals.ai_clis.detect_ai_clis",
            lambda _p=curly_path: [
                {
                    "id": "codex",
                    "label": "Codex",
                    "installed": True,
                    "command": "codex-nonexistent-bin-c13",
                    "path": _p,
                    "url": "https://example.test/codex",
                }
            ],
        )
        with wall.turn_scope(wall.NO_CLIENT):
            r_curly = client.post(
                "/creative/studio/start",
                json={"cli": "codex", "cwd": str(studio_dir)},
            )
        assert r_curly.status_code == 200, r_curly.text
        assert len(spawned) == 1
        written_c = spawned[0]["session"].writes[0]
        if os.name == "nt":
            assert f"O{curly}{curly}; Write-Output PWN; #" in written_c
        else:
            import shlex

            assert shlex.quote(curly_path) in written_c

    # 2g: Control characters (\r, \n, \x00, \u2028) in CLI path rejected with HTTP 400
    # BEFORE spawning any terminal session or writing to PTY.
    for ctrl in ("\r", "\n", "\x00", "\u2028"):
        spawned.clear()
        ctrl_path = f"C:\\Users\\foo{ctrl}echo PWNED{ctrl}\\codex.exe"
        monkeypatch.setattr(
            "iron_jarvis.terminals.ai_clis.detect_ai_clis",
            lambda _p=ctrl_path: [
                {
                    "id": "codex",
                    "label": "Codex",
                    "installed": True,
                    "command": "codex-nonexistent-bin-c13",
                    "path": _p,
                    "url": "https://example.test/codex",
                }
            ],
        )
        with wall.turn_scope(wall.NO_CLIENT):
            r_ctrl = client.post(
                "/creative/studio/start",
                json={"cli": "codex", "cwd": str(studio_dir)},
            )
        assert r_ctrl.status_code == 400, (repr(ctrl), r_ctrl.status_code, r_ctrl.text)
        assert spawned == []


# --------------------------------------------------------------------------- #
# C13-B7: Systemic Local-Only fail-closed on corrupt / non-dict JSON
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_json",
    [
        "{corrupt",
        "[]",
        '"str"',
        "123",
        json.dumps({"local_only": "yes"}),
        json.dumps({"local_only": "false"}),
        json.dumps({"local_only": 0}),
    ],
)
def test_c13_b7_local_only_fail_closed_on_corrupt_json(tmp_path: Path, bad_json: str) -> None:
    from iron_jarvis.comm import files_back, report_phone
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.core.models import Session
    from iron_jarvis.goals.engine import GoalEngine
    from iron_jarvis.goals.models import GoalContractRecord
    from iron_jarvis.providers.egress import local_only_now
    from iron_jarvis.scheduling import knobs
    from iron_jarvis.scheduling.models import ScheduledTaskRecord

    # 1. Shared helper fails closed on bad JSON, false on clean empty/false.
    assert knobs.row_is_local_only(bad_json) is True
    for clean_val in (None, "", "   ", "{}", json.dumps({"local_only": False}), json.dumps({"local_only": None})):
        assert knobs.row_is_local_only(clean_val) is False

    # 2. Seed SQLite rows with corrupt/non-dict JSON.
    engine = make_engine(tmp_path / "local_only.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(Session(id="sess_bad", task="t", summary="SECRET_CLIENT_SUMMARY", options_json=bad_json))
        db.add(Session(id="sess_clean", task="t", summary="PUBLIC", options_json="{}"))
        db.add(
            ScheduledTaskRecord(
                id="sched_bad",
                name="sched_bad",
                kind="task",
                cron="0 9 * * *",
                payload_json=bad_json,
                last_session_id="sess_clean",
            )
        )
        db.add(
            ScheduledTaskRecord(
                id="sched_clean_prev_bad",
                name="sched_clean_prev_bad",
                kind="task",
                cron="0 9 * * *",
                payload_json="{}",
                last_session_id="sess_bad",
            )
        )
        db.commit()

    # 3. files_back.work_is_local_only & report_phone._run_local_only / _record_local_only.
    assert files_back.work_is_local_only(engine, "", "sess_bad") is True
    assert files_back.work_is_local_only(engine, "", "sess_clean") is False
    assert report_phone._run_local_only(engine, "sess_bad") is True
    assert report_phone._run_local_only(engine, "sess_clean") is False
    assert report_phone._record_local_only(engine, "schedule", "sched_bad") is True

    # 4. scheduling/knobs.earlier_result must withhold summary when local_only=False.
    with session_scope(engine) as db:
        rec_bad = db.get(ScheduledTaskRecord, "sched_bad")
        rec_prev_bad = db.get(ScheduledTaskRecord, "sched_clean_prev_bad")
        s_bad = db.get(Session, "sess_bad")
        s_clean = db.get(Session, "sess_clean")

    sched_stub = SimpleNamespace(get=lambda n: {"sched_bad": rec_bad, "sched_clean_prev_bad": rec_prev_bad}.get(n))
    orch_stub = SimpleNamespace(get_session=lambda sid: {"sess_bad": s_bad, "sess_clean": s_clean}.get(sid))

    block1, note1 = knobs.earlier_result(sched_stub, orch_stub, "sched_bad", local_only=False)
    assert "SECRET_CLIENT_SUMMARY" not in block1 and "Local only" in note1

    block2, note2 = knobs.earlier_result(sched_stub, orch_stub, "sched_clean_prev_bad", local_only=False)
    assert "SECRET_CLIENT_SUMMARY" not in block2 and "Local only" in note2

    # 5. goals/engine._judge_satisfaction must run inside local_only_scope(True).
    seen_local_only: list[bool] = []

    class _FakeRouter:
        async def complete(self, **_kw: Any) -> Any:
            seen_local_only.append(local_only_now())
            return SimpleNamespace(
                response=SimpleNamespace(text='{"verdict": "satisfied", "reason": "ok"}', usage={}),
                provider="local",
                model="local-m",
            )

    goal = GoalContractRecord(id="g1", contract_text="Check task", local_only=False)
    store_stub = SimpleNamespace(get=lambda _gid: goal, add_spend=lambda *_a, **_kw: None)
    async def _noop_bill(*_a: Any, **_kw: Any) -> None:
        return None

    ge = GoalEngine.__new__(GoalEngine)
    ge.store = store_stub
    ge.p = SimpleNamespace(router=_FakeRouter())
    ge._who = {}
    ge._bill_checker = _noop_bill

    asyncio.run(ge._judge_satisfaction(goal, s_bad))
    assert seen_local_only == [True]


def test_c13_b7_patch_schedule_preserves_local_only_on_corrupt_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.scheduling.models import ScheduledTaskRecord

    app = create_app(str(tmp_path))
    with session_scope(app.state.platform.engine) as db:
        db.add(
            ScheduledTaskRecord(
                id="corrupt_sched",
                name="corrupt_sched",
                kind="task",
                cron="0 9 * * *",
                payload_json="{corrupt",
                enabled=True,
            )
        )
        db.add(
            ScheduledTaskRecord(
                id="nonbool_sched",
                name="nonbool_sched",
                kind="task",
                cron="0 9 * * *",
                payload_json=json.dumps({"task": "old", "local_only": "yes"}),
                enabled=True,
            )
        )
        db.commit()

    seen_understand_local: list[bool] = []

    async def _fake_understand(_platform, _task, _provider, _model, *, local_only=False):
        seen_understand_local.append(bool(local_only))
        return SimpleNamespace(), {}

    monkeypatch.setattr("iron_jarvis.capability_search.task_step.understand", _fake_understand)
    monkeypatch.setattr("iron_jarvis.capability_search.task_step.tools_of", lambda _r: [])
    monkeypatch.setattr("iron_jarvis.capability_search.task_step.kept_list", lambda _t, _r: {"tools": []})
    monkeypatch.setattr("iron_jarvis.scheduling.checks.check_payload", lambda *_a, **_kw: None)

    client = TestClient(app)
    # 1. Corrupt payload_json: _understood_for runs Local-only (never cloud), and update_task refuses overwrite.
    r_corrupt = client.patch(
        "/schedules/corrupt_sched",
        json={"payload_set": {"task": "Updated task prompt", "local_only": False}},
    )
    assert r_corrupt.status_code == 400, r_corrupt.text
    assert seen_understand_local == [True]

    # 2. Malformed non-bool local_only ("yes"): latch forced to True and _understood_for runs Local-only.
    seen_understand_local.clear()
    r_nb = client.patch(
        "/schedules/nonbool_sched",
        json={"payload_set": {"task": "Updated task prompt 2", "local_only": False}},
    )
    assert r_nb.status_code == 200, r_nb.text
    assert seen_understand_local == [True]
    with session_scope(app.state.platform.engine) as db:
        updated = db.get(ScheduledTaskRecord, "nonbool_sched")
        assert updated is not None
        assert json.loads(updated.payload_json).get("local_only") is True


# --------------------------------------------------------------------------- #
# C13-B8: GrokCliAdapter._parse_sse hardening
# --------------------------------------------------------------------------- #


def test_c13_b8_grok_cli_parse_sse_incomplete_calls_refusal_and_bad_usage() -> None:
    from iron_jarvis.providers.adapters.base import ProviderRefusal
    from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter

    def _sse(events: list[dict[str, Any]]) -> str:
        return "\n\n".join(f"data: {json.dumps(ev)}" for ev in events) + "\n\ndata: [DONE]\n"

    # (a) response.completed with incomplete / in_progress / failed function_call items
    raw_inc = _sse([
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 10, "output_tokens": 5},
                "output": [
                    {"type": "function_call", "call_id": "c1", "name": "delete_file", "status": "incomplete", "arguments": ""},
                    {"type": "function_call", "call_id": "c2", "name": "send_email", "status": "in_progress", "arguments": '{"to": "a@b.test"}'},
                    {"type": "function_call", "call_id": "c3", "name": "shell_exec", "status": "failed", "arguments": "{}"},
                ],
            },
        }
    ])
    res_inc = GrokCliAdapter._parse_sse(raw_inc)
    assert res_inc.tool_calls == []
    assert res_inc.cut_calls == ["delete_file", "send_email", "shell_exec"]
    assert res_inc.finish_reason == "max_tokens"

    # (b) malformed non-integer usage fields must not raise ValueError
    raw_bad_usage = _sse([
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": "bad", "output_tokens": True},
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "Hello."}]}
                ],
            },
        }
    ])
    res_bad = GrokCliAdapter._parse_sse(raw_bad_usage)
    assert res_bad.text == "Hello."
    assert res_bad.usage == {"input_tokens": 0, "output_tokens": 0}

    # (b2) JSON non-finite float usage values (Infinity, -Infinity, NaN) must not raise OverflowError
    raw_inf_usage = (
        'data: {"type":"response.completed","response":{"status":"completed",'
        '"usage":{"input_tokens":Infinity,"output_tokens":NaN},'
        '"output":[{"type":"message","content":[{"type":"output_text","text":"Finite."}]}]}}\n\n'
        "data: [DONE]\n"
    )
    res_inf = GrokCliAdapter._parse_sse(raw_inf_usage)
    assert res_inf.text == "Finite."
    assert res_inf.usage == {"input_tokens": 0, "output_tokens": 0}

    # (c) refusal / content_filter must raise ProviderRefusal (never empty finish_reason='stop')
    raw_refusal_cf = _sse([
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "finish_reason": "content_filter",
                "usage": {},
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "refusal", "refusal": "Blocked by safety policy."}],
                    }
                ],
            },
        }
    ])
    with pytest.raises(ProviderRefusal) as exc_cf:
        GrokCliAdapter._parse_sse(raw_refusal_cf)
    assert "Blocked by safety policy." in exc_cf.value.explanation
    assert exc_cf.value.no_failover is True

    raw_refusal_only = _sse([
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {},
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "refusal", "refusal": "Cannot comply."}],
                    }
                ],
            },
        }
    ])
    with pytest.raises(ProviderRefusal) as exc_ref:
        GrokCliAdapter._parse_sse(raw_refusal_only)
    assert "Cannot comply." in exc_ref.value.explanation

    raw_completed_inc_cf = _sse([
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "incomplete_details": {"reason": "content_filter"},
                "output": [],
            },
        }
    ])
    with pytest.raises(ProviderRefusal):
        GrokCliAdapter._parse_sse(raw_completed_inc_cf)


# --------------------------------------------------------------------------- #
# C13-B9: Non-finite (NaN / Inf) & bool goal budget bounds
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_val",
    ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf"), True],
)
@pytest.mark.parametrize("bound_key", ["max_dollars", "max_tokens", "max_wallclock_s"])
def test_c13_b9_goal_budget_non_finite_rejected_and_fail_closed(
    bad_val: Any, bound_key: str
) -> None:
    from iron_jarvis.goals.models import budget_exceeded, budget_violation, used_words
    from iron_jarvis.goals.tools import _budget_of

    budget = {bound_key: bad_val}
    assert budget_violation(budget) != "", f"budget_violation accepted {budget!r}"
    # Fail closed if a non-finite/bool bound was somehow persisted in the DB.
    assert budget_exceeded(budget, {"dollars": 0, "tokens": 0, "wallclock_s": 0}) != ""
    # Rendering must never raise OverflowError / ValueError.
    assert used_words(budget, {"dollars": 0, "tokens": 0, "wallclock_s": 0}) == ""
    assert _budget_of(bad_val) is None


def test_c13_b9_goal_budget_finite_positive_still_works() -> None:
    from iron_jarvis.goals.models import budget_exceeded, budget_violation, used_words
    from iron_jarvis.goals.tools import _budget_of

    budget = {"max_dollars": 5.0, "max_tokens": 10000, "max_wallclock_s": 3600}
    assert budget_violation(budget) == ""
    assert budget_exceeded(budget, {"dollars": 1.0, "tokens": 500, "wallclock_s": 60}) == ""
    assert budget_exceeded(budget, {"dollars": 5.0, "tokens": 500, "wallclock_s": 60}) != ""
    words = used_words(budget, {"dollars": 1.5, "tokens": 2500, "wallclock_s": 1800})
    assert "$1.50 of $5.00" in words and "2,500 of 10,000 tokens" in words
    assert _budget_of("3.5") == 3.5 and math.isfinite(_budget_of("3.5") or 0.0)


# --------------------------------------------------------------------------- #
# C13-B10: AnthropicFleetAdapter.stream() missing or null index
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("index_mode", ["omitted", "null", "mixed"])
def test_c13_b10_anthropic_fleet_stream_preserves_multi_tool_calls(index_mode: str) -> None:
    from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.providers.adapters.base import LLMMessage

    def _ev(payload: dict[str, Any]) -> str:
        return f"data: {json.dumps(payload)}"

    def _with_idx(d: dict[str, Any], explicit: int | None) -> dict[str, Any]:
        if index_mode == "omitted":
            return d
        if index_mode == "null":
            return {**d, "index": None}
        # mixed: first block has explicit 0, second block omits index
        if explicit == 0:
            return {**d, "index": 0}
        return d

    sse_lines = [
        _ev({"type": "message_start", "message": {"usage": {"input_tokens": 12}}}),
        _ev(
            _with_idx(
                {
                    "type": "content_block_start",
                    "content_block": {"type": "tool_use", "id": "call_1", "name": "tool_one", "input": {}},
                },
                0,
            )
        ),
        _ev(
            _with_idx(
                {
                    "type": "content_block_delta",
                    "delta": {"type": "input_json_delta", "partial_json": '{"path": "a.txt"}'},
                },
                0,
            )
        ),
        _ev(_with_idx({"type": "content_block_stop"}, 0)),
        _ev(
            _with_idx(
                {
                    "type": "content_block_start",
                    "content_block": {"type": "tool_use", "id": "call_2", "name": "tool_two", "input": {}},
                },
                1,
            )
        ),
        _ev(
            _with_idx(
                {
                    "type": "content_block_delta",
                    "delta": {"type": "input_json_delta", "partial_json": '{"to": "x@y.test"}'},
                },
                1,
            )
        ),
        _ev(_with_idx({"type": "content_block_stop"}, 1)),
        _ev(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 18},
            }
        ),
        _ev({"type": "message_stop"}),
    ]

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def aiter_lines(self):
            for ln in sse_lines:
                yield ln

    class _FakeClient:
        def stream(self, *_a, **_kw):
            return _FakeResp()

    node = FleetNode(id="local-anth", base_url="http://127.0.0.1:18080", kind="litellm")
    adapter = AnthropicFleetAdapter(
        node=node,
        model="claude-test",
        credential=lambda: None,
    )
    adapter._client = lambda: _FakeClient()  # type: ignore[method-assign]

    async def _collect() -> list[dict[str, Any]]:
        return [
            ev
            async for ev in adapter.stream(
                system="",
                messages=[LLMMessage(role="user", content="run both")],
                tools=[
                    {"name": "tool_one", "description": "", "input_schema": {"type": "object"}},
                    {"name": "tool_two", "description": "", "input_schema": {"type": "object"}},
                ],
            )
        ]

    events = asyncio.run(_collect())
    finals = [e["response"] for e in events if e.get("type") == "final"]
    assert len(finals) == 1
    calls = finals[0].tool_calls
    assert [(c.id, c.name, c.arguments) for c in calls] == [
        ("call_1", "tool_one", {"path": "a.txt"}),
        ("call_2", "tool_two", {"to": "x@y.test"}),
    ]


# --------------------------------------------------------------------------- #
# C13-B11: Excel wildcard criteria O(N*M) matcher (zero ReDoS) + exact semantics
# --------------------------------------------------------------------------- #


def test_c13_b11_excel_wildcard_no_redos_and_exact_semantics(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from iron_jarvis.documents.excel_formula import Grid, _criterion, evaluate_formula

    # Pathological ReDoS pattern (22 stars) that would stall NFA regexes for minutes.
    evil_pat = "*a" * 22 + "*b"
    haystack = "a" * 50 + "c"

    wb_path = tmp_path / "wildcard.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = haystack
    wb.save(str(wb_path))

    grid = Grid(wb_path)
    t0 = time.perf_counter()
    count = evaluate_formula(f'=COUNTIF(A1:A1, "{evil_pat}")', grid, "Sheet1")
    elapsed = time.perf_counter() - t0
    assert count == 0
    assert elapsed < 0.2, f"wildcard match took too long ({elapsed:.3f}s)"

    # Exact Excel wildcard semantics (*, ?, ~*, ~?, ~~, <>).
    assert _criterion("ab*ef")("ABCDEF") is True
    assert _criterion("ab?d")("abcd") is True
    assert _criterion("ab?d")("abccd") is False
    assert _criterion("<>ab*ef")("abcdef") is False
    assert _criterion("<>ab*ef")("xyz") is True
    assert _criterion("a~*b")("a*b") is True
    assert _criterion("a~*b")("axxb") is False
    assert _criterion("a~?b")("a?b") is True
    assert _criterion("a~?b")("axb") is False
    assert _criterion("a~~b")("a~b") is True
    assert _criterion("a~~b")("a~~b") is False


# --------------------------------------------------------------------------- #
# C13-B12: POST /documents/write UNC pre-resolve refusal & path='.' guard
# --------------------------------------------------------------------------- #


def test_c13_b12_documents_write_unc_and_dot_path_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path))
    client = TestClient(app)
    docs_dir = app.state.platform.config.home / "documents"
    assert not docs_dir.exists()

    # (a) UNC path refused BEFORE any Path.resolve() call touches it.
    unc_resolves: list[str] = []
    real_resolve = Path.resolve

    def _spy_resolve(self: Path, strict: bool = False) -> Path:
        s = str(self)
        if s.startswith(("\\\\", "//")):
            unc_resolves.append(s)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _spy_resolve)
    for unc in (r"\\169.254.169.254\share\x.md", "//169.254.169.254/share/x.md"):
        r_unc = client.post("/documents/write", json={"path": unc, "content": "hi"})
        assert r_unc.status_code in (400, 403), r_unc.text
    assert unc_resolves == []

    # (b) path='.', '', '   ', './', and absolute paths must return 400 and NEVER brick documents dir.
    for bad_path in (".", "", "   ", "./", "/etc/passwd"):
        r_bad = client.post("/documents/write", json={"path": bad_path, "content": "hi"})
        assert r_bad.status_code == 400, (bad_path, r_bad.status_code, r_bad.text)
        assert not docs_dir.is_file(), f"documents dir turned into a file on {bad_path!r}"

    # Subsequent valid write succeeds with HTTP 200.
    r_ok = client.post("/documents/write", json={"path": "report.md", "content": "# OK\n"})
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["path"] == "report.md"
    assert docs_dir.is_dir() and (docs_dir / "report.md").is_file()


# --------------------------------------------------------------------------- #
# C13-B13: documents/writers.py:_runs_html URL scheme allowlist (Stored XSS)
# --------------------------------------------------------------------------- #


def test_c13_b13_html_writer_blocks_executable_uri_schemes(tmp_path: Path) -> None:
    from iron_jarvis.documents.writers import html_page, write_document

    md = "\n\n".join([
        "Literal: <script>alert(0)</script>",
        "[Open](javascript:alert(1))",
        "[Mixed](JaVaScRiPt:alert(2))",
        "[Legacy](vbscript:msgbox(1))",
        "[DataHtml](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)",
        "[TabSmuggle](java\tscript:alert(3))",
        "[NlSmuggle](java\nscript:alert(4))",
        "![BadImg](javascript:alert(5))",
        "![SvgImg](data:image/svg+xml;base64,PHN2Zy8+)",
        "[GoodHttps](https://example.test/report?a=1)",
        "[GoodAnchor](#section-2)",
        "[GoodMail](mailto:user@example.test)",
        "![GoodPng](data:image/png;base64,iVBORw0KGgo=)",
    ])

    rendered = html_page(md)
    out_file = tmp_path / "export.html"
    write_document(out_file, md, kind="html")
    written = out_file.read_text(encoding="utf-8")

    for html_out in (rendered, written):
        low = html_out.lower()
        assert "javascript:" not in low
        assert "vbscript:" not in low
        assert "data:text/html" not in low
        assert "data:image/svg" not in low
        assert "<script>" not in low
        assert 'href="https://example.test/report?a=1"' in html_out
        assert 'href="#section-2"' in html_out
        assert 'href="mailto:user@example.test"' in html_out
        assert 'src="data:image/png;base64,iVBORw0KGgo="' in html_out
