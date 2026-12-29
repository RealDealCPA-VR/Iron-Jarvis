"""Cycle 14 Track 14B regression tests (C14-B1..C14-B15).

Covers all 15 Track 14B findings (5 P0, 9 P1, 1 P2) with falsifiable,
offline, Windows+Linux portable tests (zero bare sleeps, zero real credentials,
zero live-service access):

  C14-B1 (P0): OOXML OLE2 binary embedded objects (*/embeddings/oleObject*.bin)
               scan, auto/confirmed redaction fail-closed, and truncation refusal.
  C14-B2 (P0): PDF named destinations as Name objects (/Root /Dests, /OpenAction,
               /Outlines /Dest, /Annots /Dest, /Action /D) and /Names /Dests &
               /Names /JavaScript name-tree keys.
  C14-B3 (P0): PDF embedded ZIP attachments: nested FlateDecode PDFs/ZIPs and
               fail-closed size/entry/depth/corrupt truncation.
  C14-B4 (P0): LTM Local-only & Client Wall egress bypasses in LongTermMemory.append,
               CloudDriveConnector, SSHBrainConnector, and LTMAppendTool content check.
  C14-B5 (P0): Self-fix Client Wall filter any_case=True for lowercase client names.
  C14-B6 (P1): data_sandbox blocks mmap / Windows named shared memory IPC.
  C14-B7 (P1): CustomSourceStore(kind="ssh") & SSHBrainConnector SSRF, port,
               key_path/known_hosts_path validation, SFTP traversal & read cap.
  C14-B8 (P1): POST /integrations/{iid}/configure enforces _plain_box_holds_a_key.
  C14-B9 (P1): Excel DDB() O(1) large-period math + _criterion("Nan"/"Inf") fix.
  C14-B10 (P1): Scheduler interval_seconds overflow cap + restart resilience +
                POST /schedules/{name}/run 404 on unknown schedule.
  C14-B11 (P1): memory/embeddings.py non-dict JSON, NaN/Inf/bool vector rejection,
                and fail-closed Local-only query-coalesce scope read.
  C14-B12 (P1): POST /memory/import/preview off-loop + UNC reject + importers.py
                malformed-array resilience.
  C14-B13 (P1): OpenAI & Google SSE parsers ignore non-dict events and null choices.
  C14-B14 (P1): daemon/routes/documents.py pre-resolve UNC reject in /workfolder,
                off-loop fs_read_ok in /siblings, and loads_object in /enhance.
  C14-B15 (P2): POST /comm/telegram/detect-chat malformed Bot API payload handling.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import struct
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


# --------------------------------------------------------------------------- #
# Shared helpers (offline builders for PDFs, OOXML packages, and OLE2/CFBF)
# --------------------------------------------------------------------------- #


def _make_flatedecode_pdf_bytes(text: str) -> bytes:
    """Build a minimal valid FlateDecode-compressed PDF containing *text*."""
    pikepdf = pytest.importorskip("pikepdf")
    pdf = pikepdf.Pdf.new()
    page = pikepdf.Dictionary(
        Type=pikepdf.Name("/Page"),
        MediaBox=pikepdf.Array([0, 0, 612, 792]),
        Resources=pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
        ),
    )
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    page["/Contents"] = pdf.make_stream(
        f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET\n".encode("latin-1", errors="replace")
    )
    pdf.pages.append(pikepdf.Page(page))
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.disable)
    return buf.getvalue()


def _make_ole10native_stream(label: str, filename: str, payload: bytes) -> bytes:
    """Pack a standard MS-OLEDS ``\\x01Ole10Native`` stream."""
    label_b = label.encode("utf-8") + b"\x00"
    fname_b = filename.encode("utf-8") + b"\x00"
    cmd_b = filename.encode("utf-8") + b"\x00"
    body = (
        struct.pack("<H", 2)
        + label_b
        + fname_b
        + struct.pack("<HB", 0, 3)
        + struct.pack("<I", len(cmd_b))
        + cmd_b
        + struct.pack("<I", len(payload))
        + payload
    )
    return struct.pack("<I", len(body)) + body


def _make_ole2_cfbf(streams: dict[str, bytes]) -> bytes:
    """Construct a valid MS-CFB v3 (512-byte sector) OLE2 binary container.

    Uses regular FAT sectors (with mini_stream_cutoff=0 when streams are small
    or standard 4096 cutoff with a valid MiniFAT) so both regular-FAT and
    MiniFAT code paths can be exercised faithfully.
    """
    sector_size = 512
    mini_sector_size = 64
    mini_cutoff = 4096
    endofchain = 0xFFFFFFFE
    freesect = 0xFFFFFFFF
    fatsect = 0xFFFFFFFD

    # Separate small (<4096) and large (>=4096) streams.
    mini_chunks: list[bytes] = []
    minifat: list[int] = []
    stream_meta: list[tuple[str, int, int]] = []  # (name, start_sect, size)

    # Regular sectors allocated after sector 0 (FAT) and sector 1 (Directory).
    reg_sectors: list[bytes] = []
    fat: dict[int, int] = {}

    def _alloc_reg_chain(raw: bytes) -> int:
        if not raw:
            return endofchain
        n_sects = (len(raw) + sector_size - 1) // sector_size
        start = 2 + len(reg_sectors)
        for i in range(n_sects):
            chunk = raw[i * sector_size : (i + 1) * sector_size]
            if len(chunk) < sector_size:
                chunk += b"\x00" * (sector_size - len(chunk))
            sid = 2 + len(reg_sectors)
            reg_sectors.append(chunk)
            fat[sid] = (sid + 1) if i + 1 < n_sects else endofchain
        return start

    for name, data in streams.items():
        if len(data) < mini_cutoff and len(data) > 0:
            n_mini = (len(data) + mini_sector_size - 1) // mini_sector_size
            mstart = len(mini_chunks)
            for i in range(n_mini):
                chunk = data[i * mini_sector_size : (i + 1) * mini_sector_size]
                if len(chunk) < mini_sector_size:
                    chunk += b"\x00" * (mini_sector_size - len(chunk))
                msid = len(mini_chunks)
                mini_chunks.append(chunk)
                minifat.append((msid + 1) if i + 1 < n_mini else endofchain)
            stream_meta.append((name, mstart, len(data)))
        else:
            rstart = _alloc_reg_chain(data)
            stream_meta.append((name, rstart, len(data)))

    mini_stream_bytes = b"".join(mini_chunks)
    root_start = _alloc_reg_chain(mini_stream_bytes) if mini_stream_bytes else endofchain
    root_size = len(mini_stream_bytes)

    first_minifat_sect = endofchain
    num_minifat_sects = 0
    if minifat:
        mf_raw = struct.pack(f"<{len(minifat)}I", *minifat)
        first_minifat_sect = _alloc_reg_chain(mf_raw)
        num_minifat_sects = (len(mf_raw) + sector_size - 1) // sector_size

    def _dir_entry(name: str, obj_type: int, start_sect: int, size: int) -> bytes:
        enc = (name + "\x00").encode("utf-16-le")
        assert len(enc) <= 64
        buf = bytearray(128)
        buf[0 : len(enc)] = enc
        struct.pack_into("<H", buf, 64, len(enc))
        buf[66] = obj_type
        buf[67] = 1  # black
        struct.pack_into("<III", buf, 68, freesect, freesect, freesect)
        struct.pack_into("<II", buf, 116, start_sect, size)
        return bytes(buf)

    dir_entries = [_dir_entry("Root Entry", 5, root_start, root_size)]
    for name, start_sect, size in stream_meta:
        dir_entries.append(_dir_entry(name, 2, start_sect, size))
    dir_raw = b"".join(dir_entries)
    # Pad directory to whole sector(s) — keep inside 1 sector for <= 4 entries.
    assert len(dir_raw) <= sector_size
    dir_sector = dir_raw + b"\x00" * (sector_size - len(dir_raw))

    # Sector 0 = FAT, Sector 1 = Directory, Sector 2+ = data
    fat[0] = fatsect
    fat[1] = endofchain
    fat_entries = [freesect] * (sector_size // 4)
    for k, v in fat.items():
        assert k < len(fat_entries)
        fat_entries[k] = v
    fat_sector = struct.pack(f"<{len(fat_entries)}I", *fat_entries)

    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HH", header, 24, 0x003E, 0x0003)  # minor=62, major=3
    struct.pack_into("<HHH", header, 28, 0xFFFE, 9, 6)  # LE, 512B, 64B
    struct.pack_into("<I", header, 44, 1)  # num_fat_sectors
    struct.pack_into("<I", header, 48, 1)  # first_dir_sector
    struct.pack_into("<I", header, 56, mini_cutoff)
    struct.pack_into("<I", header, 60, first_minifat_sect)
    struct.pack_into("<I", header, 64, num_minifat_sects)
    struct.pack_into("<I", header, 68, endofchain)  # first_difat_sector
    struct.pack_into("<I", header, 72, 0)  # num_difat_sectors
    difat_init = [0] + [freesect] * 108
    struct.pack_into("<109I", header, 76, *difat_init)

    return bytes(header) + fat_sector + dir_sector + b"".join(reg_sectors)


def _add_zip_parts(path: Path, extra: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(str(path), "r") as zin, zipfile.ZipFile(
        buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            if info.filename in extra:
                continue
            zout.writestr(info, zin.read(info))
        for k, v in extra.items():
            zout.writestr(k, v)
    path.write_bytes(buf.getvalue())


def _make_docx(path: Path, body: str) -> None:
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph(body)
    doc.save(str(path))


def _make_xlsx(path: Path, text: str) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = text
    wb.save(str(path))


def _make_pptx(path: Path, text: str) -> None:
    pptx = pytest.importorskip("pptx")
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    box = slide.shapes.add_textbox(0, 0, 3_000_000, 1_000_000)
    box.text_frame.text = text
    prs.save(str(path))


# --------------------------------------------------------------------------- #
# C14-B1 (P0): OOXML OLE2 Binary Embedded Objects (*/embeddings/oleObject*.bin)
# --------------------------------------------------------------------------- #


def test_c14_b1_ooxml_ole2_embedded_pdf_zip_and_corrupt_fail_closed(tmp_path: Path) -> None:
    from iron_jarvis.documents.redact import redact_file, scan_document

    ssn_a = "123-45-6789"
    ssn_b = "234-56-7890"
    pdf_with_pii = _make_flatedecode_pdf_bytes(f"Taxpayer Schedule SSN {ssn_a}")
    ole_native_pdf = _make_ole2_cfbf(
        {"\x01Ole10Native": _make_ole10native_stream("schedule.pdf", "schedule.pdf", pdf_with_pii)}
    )
    ole_contents_pdf = _make_ole2_cfbf({"CONTENTS": pdf_with_pii})

    # Also build an OLE2 wrapping an embedded .xlsx (PK zip) holding PII.
    inner_xlsx = tmp_path / "inner.xlsx"
    _make_xlsx(inner_xlsx, f"Embedded sheet SSN {ssn_b}")
    ole_with_xlsx = _make_ole2_cfbf(
        {"\x01Ole10Native": _make_ole10native_stream("sheet.xlsx", "sheet.xlsx", inner_xlsx.read_bytes())}
    )

    # 1. .docx with OLE2 Ole10Native wrapping FlateDecode PDF
    docx_src = tmp_path / "client_ole.docx"
    _make_docx(docx_src, "Cover letter without sensitive numbers.")
    _add_zip_parts(docx_src, {"word/embeddings/oleObject1.bin": ole_native_pdf})

    found_docx = {f["value"] for f in scan_document(docx_src)}
    assert ssn_a in found_docx

    dst_auto = tmp_path / "client_ole.auto.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_src, dst_auto)
    assert not dst_auto.exists()

    dst_conf = tmp_path / "client_ole.conf.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_src, dst_conf, only_terms=[ssn_a])
    assert not dst_conf.exists()

    # 2. .pptx with OLE2 CONTENTS stream wrapping FlateDecode PDF
    pptx_src = tmp_path / "deck_ole.pptx"
    _make_pptx(pptx_src, "Quarterly deck summary.")
    _add_zip_parts(pptx_src, {"ppt/embeddings/oleObject1.bin": ole_contents_pdf})
    assert ssn_a in {f["value"] for f in scan_document(pptx_src)}
    dst_pptx = tmp_path / "deck_ole.redacted.pptx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(pptx_src, dst_pptx, only_terms=[ssn_a])
    assert not dst_pptx.exists()

    # 3. .xlsx with OLE2 wrapping nested .xlsx ZIP
    xlsx_src = tmp_path / "book_ole.xlsx"
    _make_xlsx(xlsx_src, "Clean top-level workbook.")
    _add_zip_parts(xlsx_src, {"xl/embeddings/oleObject1.bin": ole_with_xlsx})
    assert ssn_b in {f["value"] for f in scan_document(xlsx_src)}
    dst_xlsx_auto = tmp_path / "book_ole.auto.xlsx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(xlsx_src, dst_xlsx_auto)
    assert not dst_xlsx_auto.exists()
    dst_xlsx_conf = tmp_path / "book_ole.conf.xlsx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(xlsx_src, dst_xlsx_conf, only_terms=[ssn_b])
    assert not dst_xlsx_conf.exists()

    # 4. Corrupt / truncated OLE2 container MUST fail closed (never certify clean)
    corrupt_ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    docx_corrupt = tmp_path / "corrupt_ole.docx"
    _make_docx(docx_corrupt, "Clean cover text.")
    _add_zip_parts(docx_corrupt, {"word/embeddings/oleObject1.bin": corrupt_ole})
    dst_corrupt = tmp_path / "corrupt_ole.redacted.docx"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(docx_corrupt, dst_corrupt)
    assert not dst_corrupt.exists()

    xlsx_corrupt = tmp_path / "corrupt_ole.xlsx"
    _make_xlsx(xlsx_corrupt, "Clean workbook.")
    _add_zip_parts(xlsx_corrupt, {"xl/embeddings/oleObject1.bin": corrupt_ole})
    dst_xlsx_corrupt = tmp_path / "corrupt_ole.redacted.xlsx"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(xlsx_corrupt, dst_xlsx_corrupt)
    assert not dst_xlsx_corrupt.exists()

    # 5. Bounce 1a/1b/1c: Ole10Native trailing PDF after data_len=1, non-standard
    #    stream name with binary header prefix + PDF, and PII in OLE2 directory entry name.
    trailing_native = _make_ole10native_stream("stub.bin", "stub.bin", b"X") + pdf_with_pii
    # Bump u32 total_size header to include the trailing PDF.
    trailing_native = struct.pack("<I", len(trailing_native) - 4) + trailing_native[4:]
    ole_trailing = _make_ole2_cfbf({"\x01Ole10Native": trailing_native})
    docx_trail = tmp_path / "ole_trailing.docx"
    _make_docx(docx_trail, "Clean cover text.")
    _add_zip_parts(docx_trail, {"word/embeddings/oleObject1.bin": ole_trailing})
    assert ssn_a in {f["value"] for f in scan_document(docx_trail)}
    dst_trail = tmp_path / "ole_trailing.out.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_trail, dst_trail, only_terms=[ssn_a])
    assert not dst_trail.exists()

    ole_custom_hdr = _make_ole2_cfbf({"CustomBin": b"\x00\x01\x02\x03HDR\x00" + pdf_with_pii})
    docx_hdr = tmp_path / "ole_custom_hdr.docx"
    _make_docx(docx_hdr, "Clean cover text.")
    _add_zip_parts(docx_hdr, {"word/embeddings/oleObject1.bin": ole_custom_hdr})
    assert ssn_a in {f["value"] for f in scan_document(docx_hdr)}
    dst_hdr = tmp_path / "ole_custom_hdr.out.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_hdr, dst_hdr, only_terms=[ssn_a])
    assert not dst_hdr.exists()

    ole_dir_name = _make_ole2_cfbf({f"Client_{ssn_a}": b""})
    docx_dname = tmp_path / "ole_dir_name.docx"
    _make_docx(docx_dname, "Clean cover text.")
    _add_zip_parts(docx_dname, {"word/embeddings/oleObject1.bin": ole_dir_name})
    assert ssn_a in {f["value"] for f in scan_document(docx_dname)}
    dst_dname = tmp_path / "ole_dir_name.out.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_dname, dst_dname, only_terms=[ssn_a])
    assert not dst_dname.exists()

    # 6. Negative control: clean OLE2 wrapping clean PDF passes both scan & redact
    clean_pdf = _make_flatedecode_pdf_bytes("Clean quarterly summary with no identifiers.")
    clean_ole = _make_ole2_cfbf({"CONTENTS": clean_pdf})
    docx_clean = tmp_path / "clean_ole.docx"
    _make_docx(docx_clean, "Clean cover text.")
    _add_zip_parts(docx_clean, {"word/embeddings/oleObject1.bin": clean_ole})
    assert scan_document(docx_clean) == []
    dst_clean = tmp_path / "clean_ole.redacted.docx"
    redact_file(docx_clean, dst_clean)
    assert dst_clean.exists()


# --------------------------------------------------------------------------- #
# C14-B2 (P0): PDF Name Destinations (/Root /Dests, /OpenAction, /Outlines,
#              /Annots, /Action /D) and /Names /Dests & /Names /JavaScript Keys
# --------------------------------------------------------------------------- #


def test_c14_b2_pdf_named_destinations_and_name_tree_keys(tmp_path: Path) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    from iron_jarvis.documents import pdf_redact
    from iron_jarvis.documents.redact import redact_file, scan_document

    ssn_dest = "123-45-6789"
    ssn_hex = "222-33-4444"
    ssn_ndest = "333-44-5555"
    ssn_njs = "444-55-6666"
    ssn_act = "555-66-7777"

    src = tmp_path / "named_dests.pdf"
    src.write_bytes(_make_flatedecode_pdf_bytes("Ordinary cover page with no body numbers."))
    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        page0 = pdf.pages[0].obj
        pdf.Root["/Dests"] = pikepdf.Dictionary(
            {
                f"/Client_{ssn_dest}": pikepdf.Array([page0, pikepdf.Name("/Fit")]),
                f"/Hex#20{ssn_hex}": pikepdf.Array([page0, pikepdf.Name("/Fit")]),
            }
        )
        pdf.Root["/OpenAction"] = pikepdf.Name(f"/Client_{ssn_dest}")
        pdf.Root["/Names"] = pikepdf.Dictionary(
            Dests=pikepdf.Dictionary(
                Names=pikepdf.Array(
                    [
                        pikepdf.String(f"DestKey {ssn_ndest}"),
                        pikepdf.Array([page0, pikepdf.Name("/Fit")]),
                    ]
                )
            ),
            JavaScript=pikepdf.Dictionary(
                Names=pikepdf.Array(
                    [
                        pikepdf.String(f"JsKey {ssn_njs}"),
                        pikepdf.Dictionary(
                            S=pikepdf.Name("/JavaScript"),
                            JS=pikepdf.String("var benign = 1;"),
                        ),
                    ]
                )
            ),
        )
        outline_item = pdf.make_indirect(
            pikepdf.Dictionary(
                Title=pikepdf.String("Section 1"),
                Dest=pikepdf.Name(f"/Client_{ssn_dest}"),
                A=pikepdf.Dictionary(
                    S=pikepdf.Name("/GoTo"),
                    D=pikepdf.Name(f"/Act_{ssn_act}"),
                ),
            )
        )
        pdf.Root["/Outlines"] = pdf.make_indirect(
            pikepdf.Dictionary(First=outline_item, Last=outline_item, Count=1)
        )
        annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([10, 10, 50, 50]),
                Dest=pikepdf.Name(f"/Client_{ssn_dest}"),
            )
        )
        pdf.pages[0]["/Annots"] = pikepdf.Array([annot])
        pdf.save(str(src))

    scanned = {f["value"] for f in scan_document(src)}
    assert {ssn_dest, ssn_hex, ssn_ndest, ssn_njs, ssn_act} <= scanned

    # Confirmed redaction scrubs all 5 targets in place and verifies clean.
    dst = tmp_path / "named_dests.redacted.pdf"
    redact_file(src, dst, only_terms=[ssn_dest, ssn_hex, ssn_ndest, ssn_njs, ssn_act])
    assert dst.exists()
    raw_out = dst.read_bytes()
    for term in (ssn_dest, ssn_hex, ssn_ndest, ssn_njs, ssn_act):
        assert term.encode("ascii") not in raw_out

    # Verification directly catches an unredacted Name destination (fails closed).
    leaking_copy = tmp_path / "leaking_copy.pdf"
    leaking_copy.write_bytes(src.read_bytes())
    with pytest.raises(pdf_redact.RedactionUnverified):
        pdf_redact._verify(leaking_copy, [ssn_dest])
    assert not leaking_copy.exists()

    # Bounce 2: ISO 32000-1 §7.9.6 /Names /Dests /Kids leaf with /Limits array
    # MUST be scrubbed in place by redact_pdf (no RedactionUnverified fallback).
    src_kids = tmp_path / "names_kids_limits.pdf"
    src_kids.write_bytes(_make_flatedecode_pdf_bytes("Ordinary cover page."))
    with pikepdf.open(str(src_kids), allow_overwriting_input=True) as pdf:
        page0 = pdf.pages[0].obj
        dest_leaf = pdf.make_indirect(
            pikepdf.Dictionary(
                Limits=pikepdf.Array(
                    [pikepdf.String(f"Client {ssn_dest}"), pikepdf.String(f"Client {ssn_dest}")]
                ),
                Names=pikepdf.Array(
                    [pikepdf.String(f"Client {ssn_dest}"), pikepdf.Array([page0, pikepdf.Name("/Fit")])]
                ),
            )
        )
        js_leaf = pdf.make_indirect(
            pikepdf.Dictionary(
                Limits=pikepdf.Array(
                    [pikepdf.String(f"Js {ssn_njs}"), pikepdf.String(f"Js {ssn_njs}")]
                ),
                Names=pikepdf.Array(
                    [
                        pikepdf.String(f"Js {ssn_njs}"),
                        pikepdf.Dictionary(S=pikepdf.Name("/JavaScript"), JS=pikepdf.String("var ok=1;")),
                    ]
                ),
            )
        )
        pdf.Root["/Names"] = pikepdf.Dictionary(
            Dests=pikepdf.Dictionary(Kids=pikepdf.Array([dest_leaf])),
            JavaScript=pikepdf.Dictionary(Kids=pikepdf.Array([js_leaf])),
        )
        pdf.save(str(src_kids))

    assert {ssn_dest, ssn_njs} <= {f["value"] for f in scan_document(src_kids)}
    dst_kids = tmp_path / "names_kids_limits.out.pdf"
    counts_kids = pdf_redact.redact_pdf(src_kids, dst_kids, values=[ssn_dest, ssn_njs])
    assert counts_kids and dst_kids.exists()
    raw_kids = dst_kids.read_bytes()
    assert ssn_dest.encode("ascii") not in raw_kids
    assert ssn_njs.encode("ascii") not in raw_kids


# --------------------------------------------------------------------------- #
# C14-B3 (P0): PDF Embedded ZIP Attachments (Nested PDFs/ZIPs & Fail-Closed Caps)
# --------------------------------------------------------------------------- #


def _attach_file_to_pdf(pdf_path: Path, filename: str, payload: bytes) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    with pikepdf.open(str(pdf_path), allow_overwriting_input=True) as pdf:
        stream = pdf.make_stream(payload)
        stream[pikepdf.Name("/Type")] = pikepdf.Name("/EmbeddedFile")
        fs = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Filespec"),
                F=pikepdf.String(filename),
                EF=pikepdf.Dictionary(F=stream),
            )
        )
        pdf.Root[pikepdf.Name("/Names")] = pikepdf.Dictionary(
            EmbeddedFiles=pikepdf.Dictionary(
                Names=pikepdf.Array([pikepdf.String(filename), fs])
            )
        )
        pdf.save(str(pdf_path))


def test_c14_b3_pdf_embedded_zip_nested_pdf_and_truncation_fail_closed(tmp_path: Path) -> None:
    from iron_jarvis.documents.redact import redact_file, scan_document

    ssn_nested = "123-45-6789"
    # 1. Embedded ZIP containing a FlateDecode PDF with PII
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("schedule.pdf", _make_flatedecode_pdf_bytes(f"K-1 SSN {ssn_nested}"))
    src = tmp_path / "with_zip_pdf.pdf"
    src.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src, "bundle.zip", zip_buf.getvalue())

    assert ssn_nested in {f["value"] for f in scan_document(src)}
    dst_conf = tmp_path / "with_zip_pdf.conf.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src, dst_conf, only_terms=[ssn_nested])
    assert not dst_conf.exists()
    dst_auto = tmp_path / "with_zip_pdf.auto.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src, dst_auto)
    assert not dst_auto.exists()

    # 2. Nested ZIP inside ZIP holding PII
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("secret.txt", b"Nested ZIP SSN 987-65-4321\n")
    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("inner.zip", inner_buf.getvalue())
    src_nested = tmp_path / "nested_zip.pdf"
    src_nested.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_nested, "outer.zip", outer_buf.getvalue())
    assert "987-65-4321" in {f["value"] for f in scan_document(src_nested)}
    dst_nested = tmp_path / "nested_zip.out.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src_nested, dst_nested, only_terms=["987-65-4321"])
    assert not dst_nested.exists()

    # 3. Over-entry-cap ZIP (>64 entries) and corrupt ZIP fail closed even in auto mode
    many_buf = io.BytesIO()
    with zipfile.ZipFile(many_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(70):
            zf.writestr(f"f_{i:03d}.txt", b"clean\n")
    src_many = tmp_path / "many_entries.pdf"
    src_many.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_many, "many.zip", many_buf.getvalue())
    dst_many = tmp_path / "many_entries.out.pdf"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(src_many, dst_many)
    assert not dst_many.exists()

    src_corrupt = tmp_path / "corrupt_zip.pdf"
    src_corrupt.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_corrupt, "broken.zip", b"PK\x03\x04\x14\x00\x00\x00corrupt\x00bytes")
    dst_corrupt = tmp_path / "corrupt_zip.out.pdf"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(src_corrupt, dst_corrupt)
    assert not dst_corrupt.exists()

    # 4. Over-depth ZIP (4 nested layers) fails closed
    deep = b"clean leaf text"
    for lvl in range(4):
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"lvl{lvl}.zip" if lvl > 0 else "leaf.txt", deep)
        deep = zbuf.getvalue()
    src_deep = tmp_path / "deep_zip.pdf"
    src_deep.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_deep, "deep.zip", deep)
    dst_deep = tmp_path / "deep_zip.out.pdf"
    with pytest.raises(ValueError, match="could not be fully inspected"):
        redact_file(src_deep, dst_deep)
    assert not dst_deep.exists()

    # 4b. Bounce 3: ZIP member filename carrying PII (with clean body) MUST be scanned & fail closed
    fname_buf = io.BytesIO()
    with zipfile.ZipFile(fname_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"client_{ssn_nested}.txt", b"ordinary clean text\n")
    src_fname = tmp_path / "zip_member_fname.pdf"
    src_fname.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_fname, "docs.zip", fname_buf.getvalue())
    assert ssn_nested in {f["value"] for f in scan_document(src_fname)}
    dst_fname = tmp_path / "zip_member_fname.out.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src_fname, dst_fname, only_terms=[ssn_nested])
    assert not dst_fname.exists()

    # Also verify Office embedded ZIP member filename is scanned and fails closed
    docx_zname = tmp_path / "docx_zip_fname.docx"
    _make_docx(docx_zname, "Clean cover text.")
    _add_zip_parts(docx_zname, {"word/embeddings/docs.zip": fname_buf.getvalue()})
    assert ssn_nested in {f["value"] for f in scan_document(docx_zname)}
    dst_dz = tmp_path / "docx_zip_fname.out.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_zname, dst_dz, only_terms=[ssn_nested])
    assert not dst_dz.exists()

    # 5. Clean valid embedded ZIP passes cleanly
    clean_buf = io.BytesIO()
    with zipfile.ZipFile(clean_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readme.txt", b"Clean archive note.\n")
    src_clean = tmp_path / "clean_zip.pdf"
    src_clean.write_bytes(_make_flatedecode_pdf_bytes("Clean cover page."))
    _attach_file_to_pdf(src_clean, "clean.zip", clean_buf.getvalue())
    dst_clean = tmp_path / "clean_zip.out.pdf"
    redact_file(src_clean, dst_clean)
    assert dst_clean.exists()


# --------------------------------------------------------------------------- #
# C14-B4 (P0): LTM Local-Only & Client Wall Egress Bypasses
# --------------------------------------------------------------------------- #


def test_c14_b4_ltm_local_only_and_client_wall_content_check(tmp_path: Path) -> None:
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.ltm.base import LTMConnector, LTMWriteRefused, MarkdownDirConnector
    from iron_jarvis.ltm.cloud_base import CloudDriveConnector
    from iron_jarvis.ltm.manager import LongTermMemory
    from iron_jarvis.ltm.ssh import SSHBrainConnector
    from iron_jarvis.ltm.tools import LTMAppendTool
    from iron_jarvis.providers.egress import local_only_scope
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients.wall import TurnWall, turn_scope
    from iron_jarvis.workmap.models import CLIENT_CONFIRMED, WorkClient

    # 1. LongTermMemory.append() refuses remote connector under local_only_scope(True)
    remote_appended: list[tuple[str, str]] = []

    class _RemoteStub(LTMConnector):
        name = "remote_base"

        def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
            return []

        def append(self, title: str, content: str) -> str:
            remote_appended.append((title, content))
            return "remote://note/1"

    ltm = LongTermMemory()
    local_dir = tmp_path / "local_notes"
    local_conn = MarkdownDirConnector(local_dir)
    local_conn.name = "local_notes"
    ltm.register(local_conn)
    ltm.register(_RemoteStub())

    with local_only_scope(True):
        with pytest.raises(LTMWriteRefused) as exc_info:
            ltm.append("secret_note", "client tax data", source="remote_base")
        assert "brain" not in str(exc_info.value).lower()
        assert remote_appended == []
        # Local markdown connector still works under Local only
        ref = ltm.append("local_note", "stays on this pc", source="local_notes")
        assert Path(ref).exists()

    # 2. Direct CloudDriveConnector.search() & .append() refuse under local_only_scope(True)
    cloud_calls: list[tuple[str, Any]] = []

    class _FakeCloud(CloudDriveConnector):
        name = "gdrive_test"
        provider = "google_drive"

        def _search_files(self, query: str, headers: dict[str, str], limit: int) -> list[dict[str, Any]]:
            cloud_calls.append(("search_files", query))
            return [{"id": "1", "name": "a.txt"}]

        def _download(self, meta: dict[str, Any], headers: dict[str, str]) -> bytes:
            cloud_calls.append(("download", meta["id"]))
            return b"hello"

        def _upload(self, title: str, content: str, headers: dict[str, str]) -> str:
            cloud_calls.append(("upload", title))
            return "cloud://1"

    cloud = _FakeCloud(token_resolver=lambda: "tok")
    with local_only_scope(True):
        with pytest.raises(LTMWriteRefused) as cs_exc:
            cloud.search("hello")
        assert "brain" not in str(cs_exc.value).lower()
        with pytest.raises(LTMWriteRefused) as ca_exc:
            cloud.append("LocalSecret", "sensitive text")
        assert "brain" not in str(ca_exc.value).lower()
    assert cloud_calls == []

    # 3. Direct SSHBrainConnector.search() & .append() refuse under local_only_scope(True)
    sftp_calls: list[str] = []

    class _StubSFTP:
        def listdir(self, path: str) -> list[str]:
            sftp_calls.append("listdir")
            return ["note.md"]

        def open(self, path: str, mode: str = "r") -> Any:
            sftp_calls.append(f"open:{mode}")
            return io.BytesIO(b"hello")

        def close(self) -> None:
            pass

    ssh_conn = SSHBrainConnector("10.0.0.5", "/notes", sftp_factory=lambda: _StubSFTP())
    with local_only_scope(True):
        with pytest.raises(LTMWriteRefused) as ss_exc:
            ssh_conn.search("hello")
        assert "brain" not in str(ss_exc.value).lower()
        with pytest.raises(LTMWriteRefused) as sa_exc:
            ssh_conn.append("LocalSecret", "sensitive text")
        assert "brain" not in str(sa_exc.value).lower()
    assert sftp_calls == []

    # 4. LTMAppendTool checks incoming content against the Client Wall
    from iron_jarvis.workmap.clients import names as client_names

    eng = make_engine(tmp_path / "wall.db")
    init_db(eng)
    with session_scope(eng) as db:
        db.add(
            WorkClient(
                id="c1",
                name="Hartleys",
                name_key="hartleys",
                signature=client_names.signature("Hartleys"),
                status=CLIENT_CONFIRMED,
            )
        )
        db.add(
            WorkClient(
                id="c2",
                name="Weiss",
                name_key="weiss",
                signature=client_names.signature("Weiss"),
                status=CLIENT_CONFIRMED,
            )
        )
        db.commit()
    wall_dir = tmp_path / "wall_notes"
    wall_ltm = LongTermMemory()
    wall_conn = MarkdownDirConnector(wall_dir)
    wall_conn.name = "brain"
    wall_ltm.register(wall_conn)
    tool = LTMAppendTool(wall_ltm)
    ctx = ToolContext(
        session_id="s1",
        agent_run_id="r1",
        workspace=tmp_path,
        config=SimpleNamespace(home=tmp_path),
        event_bus=None,
        engine=eng,
    )

    with turn_scope(TurnWall(owner="client:c1")):
        res_blocked = asyncio.run(
            tool.execute(
                {
                    "title": "Hartleys Tax Notes",
                    "content": "Weiss 2026 private SSN and return details",
                    "source": "brain",
                },
                ctx,
            )
        )
        assert res_blocked.ok is False
        assert not (wall_dir / "hartleys-tax-notes.md").exists()

        res_ok = asyncio.run(
            tool.execute(
                {
                    "title": "Hartleys Tax Notes",
                    "content": "Hartleys 2026 quarterly estimates confirmed",
                    "source": "brain",
                },
                ctx,
            )
        )
        assert res_ok.ok is True
        assert (wall_dir / "hartleys-tax-notes.md").exists()


# --------------------------------------------------------------------------- #
# C14-B5 (P0): Self-Fix Client Wall Filter any_case=True
# --------------------------------------------------------------------------- #


def test_c14_b5_self_fix_client_wall_catches_lowercase_client_names(tmp_path: Path) -> None:
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.improve import self_fix as sf
    from iron_jarvis.workmap.clients import names as client_names
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.models import CLIENT_CONFIRMED, WorkClient

    eng = make_engine(tmp_path / "sf_wall.db")
    init_db(eng)
    with session_scope(eng) as db:
        db.add(
            WorkClient(
                id="c1",
                name="Hartleys",
                name_key="hartleys",
                signature=client_names.signature("Hartleys"),
                status=CLIENT_CONFIRMED,
            )
        )
        db.add(
            WorkClient(
                id="c2",
                name="Weiss",
                name_key="weiss",
                signature=client_names.signature("Weiss"),
                status=CLIENT_CONFIRMED,
            )
        )
        db.commit()
    cmap = client_store.load_wall_map(eng)
    tables = [cmap.names]

    sample = "\n".join(
        [
            r"File C:\Clients\Hartleys\2026\return.xlsx failed",
            r"File c:\clients\hartleys\2026\return.xlsx failed",
            "SMTP error for billing@hartleys.com",
            "weiss return timed out",
            "Generic parser error on line 42",
        ]
    )
    redacted = sf._walled(sample, tables)
    lines = redacted.splitlines()
    assert lines[0] == sf.NAMES_A_CLIENT
    assert lines[1] == sf.NAMES_A_CLIENT
    assert lines[2] == sf.NAMES_A_CLIENT
    assert lines[3] == sf.NAMES_A_CLIENT
    assert lines[4] == "Generic parser error on line 42"

    assert sf._clean_line(r"c:\clients\hartleys\2026\return.xlsx failed", tables) == ""
    assert sf._clean_line("weiss return timed out", tables) == ""
    assert sf._clean_line("Generic timeout on step 2", tables) == "Generic timeout on step 2"


# --------------------------------------------------------------------------- #
# C14-B6 (P1): data_sandbox Blocks Windows Named Shared Memory (mmap)
# --------------------------------------------------------------------------- #


def test_c14_b6_data_sandbox_blocks_mmap_ipc(tmp_path: Path) -> None:
    from iron_jarvis.documents.data_sandbox import run_data_script

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()

    # 1. Portable direct import + Windows tagname script blocked by import guard
    script = (
        "import mmap\n"
        "m = mmap.mmap(-1, 64)\n"
        "m.write(b'CROSS_PROC_SHM')\n"
        "m.close()\n"
        "print('LEAKED')\n"
    )
    res = asyncio.run(run_data_script(script, ws_dir))
    assert res.ok is False
    assert "LEAKED" not in (res.stdout or "")
    combined = ((res.error or "") + "\n" + (res.stderr or "")).lower()
    assert "disabled" in combined

    # 2. Portable importlib.import_module('mmap') blocked with explicit disabled error
    imp_res = asyncio.run(
        run_data_script("import importlib\nimportlib.import_module('mmap').mmap(-1, 64)\n", ws_dir)
    )
    assert imp_res.ok is False
    assert "disabled" in ((imp_res.error or "") + "\n" + (imp_res.stderr or "")).lower()

    # 3. Portable audit-hook layer: sys.audit('mmap.__new__', ...) directly raises PermissionError
    hook_res = asyncio.run(
        run_data_script(
            "import sys\n"
            "try:\n"
            "    sys.audit('mmap.__new__', -1, 64, 0, 0)\n"
            "    print('NOT_BLOCKED')\n"
            "except PermissionError as exc:\n"
            "    print('AUDIT_BLOCKED:', exc)\n",
            ws_dir,
        )
    )
    assert hook_res.ok is True
    assert "AUDIT_BLOCKED:" in hook_res.stdout
    assert "mmap.__new__" in hook_res.stdout and "disabled" in hook_res.stdout.lower()

    # Negative control: normal pure-Python script still works
    ok_res = asyncio.run(
        run_data_script("import csv, json\nprint(json.dumps({'sum': 2 + 2}))\n", ws_dir)
    )
    assert ok_res.ok is True
    assert '"sum": 4' in ok_res.stdout


# --------------------------------------------------------------------------- #
# C14-B7 (P1): SSH Source SSRF, Port, Key/Known-Hosts, Traversal & Read Cap
# --------------------------------------------------------------------------- #


def test_c14_b7_ssh_source_validation_traversal_and_read_cap(tmp_path: Path) -> None:
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.ltm.sources import CustomSourceStore
    from iron_jarvis.ltm.ssh import _MAX_SSH_READ_BYTES, SSHBrainConnector, validate_ssh_source

    eng = make_engine(tmp_path / "ssh_sources.db")
    init_db(eng)
    store = CustomSourceStore(eng)

    # Disallowed hosts / ports / UNC key_path / protected key_path
    bad_cases: list[dict[str, Any]] = [
        {"host": "169.254.169.254", "port": 22, "path": "/notes"},
        {"host": "fd00:ec2::254", "port": 22, "path": "/notes"},
        {"host": "metadata.google.internal", "port": 22, "path": "/notes"},
        {"host": "127.0.0.1", "port": 22, "path": "/notes"},
        {"host": "::1", "port": 22, "path": "/notes"},
        {"host": "localhost", "port": 22, "path": "/notes"},
        {"host": "0.0.0.0", "port": 22, "path": "/notes"},
        {"host": "0x7f000001", "port": 22, "path": "/notes"},
        {"host": "nas.local", "port": 99999, "path": "/notes"},
        {"host": "nas.local", "port": 0, "path": "/notes"},
        {"host": "nas.local", "port": True, "path": "/notes"},
        {"host": "nas.local", "port": float("inf"), "path": "/notes"},
        {"host": "nas.local", "port": float("nan"), "path": "/notes"},
        {"host": "nas.local", "port": 22, "path": "/notes", "key_path": r"\\attacker.invalid\share\id_rsa"},
        {"host": "nas.local", "port": 22, "path": "/notes", "key_path": str(tmp_path / ".vault.key")},
    ]
    for idx, kw in enumerate(bad_cases):
        with pytest.raises(ValueError):
            store.add(name=f"bad_{idx}", kind="ssh", **kw)

    # Bounce 5a/5b/5c: tilde-expanded protected path, AWS IPv6 IMDS, and inf port
    from iron_jarvis.core.fs_policy import register_protected_root

    prot_dir = Path.home() / ".ironjarvis_c14_test_prot"
    register_protected_root(prot_dir)
    with pytest.raises(ValueError, match="protected"):
        validate_ssh_source("nas.local", 22, "/notes", key_path="~/.ironjarvis_c14_test_prot/mykey")
    with pytest.raises(ValueError, match="metadata"):
        validate_ssh_source("fd00:ec2::254", 22, "/notes")
    with pytest.raises(ValueError):
        validate_ssh_source("nas.local", float("inf"), "/notes")
    with pytest.raises(ValueError):
        SSHBrainConnector("nas.local", "/notes", port=float("inf"))._connect()  # type: ignore[arg-type]

    # DNS rebinding to metadata/loopback blocked when resolve_dns=True
    with pytest.raises(ValueError, match="refused IP"):
        validate_ssh_source(
            "rebind.example.com",
            22,
            "/notes",
            resolve_dns=True,
            resolver=lambda _h: ["169.254.169.254"],
        )

    # Valid LAN SSH source persists cleanly
    rec = store.add(name="good_nas", kind="ssh", host="nas.local", port=22, path="/notes")
    assert rec.host == "nas.local" and rec.port == 22

    # UNC known_hosts_path rejected at _connect() before Paramiko touches disk
    conn_unc = SSHBrainConnector(
        "nas.local", "/notes", known_hosts_path=r"\\attacker.invalid\share\known_hosts"
    )
    with pytest.raises(ValueError, match="network share"):
        conn_unc._connect()

    # SFTP traversal entry skipped + oversized file bounded to <= _MAX_SSH_READ_BYTES
    opened_paths: list[str] = []
    oversized_payload = b"alpha " + (b"x" * (_MAX_SSH_READ_BYTES + 100_000)) + b" TAIL_MARKER"

    class _HostileSFTP:
        def listdir(self, path: str) -> list[str]:
            return ["../../etc/secret.md", "sub/nested.md", "evil\\win.md", "good.md"]

        def open(self, path: str, mode: str = "r") -> Any:
            opened_paths.append(path)
            if path.endswith("/good.md"):
                return io.BytesIO(oversized_payload)
            return io.BytesIO(b"leaked outside remote_dir")

        def close(self) -> None:
            pass

    conn = SSHBrainConnector("nas.local", "/notes", sftp_factory=lambda: _HostileSFTP())
    hits = conn.search("leaked")
    assert hits == []
    assert opened_paths == ["/notes/good.md"]

    # Oversized read is truncated at _MAX_SSH_READ_BYTES (TAIL_MARKER never read)
    tail_hits = conn.search("TAIL_MARKER")
    assert tail_hits == []
    head_hits = conn.search("alpha")
    assert len(head_hits) == 1


# --------------------------------------------------------------------------- #
# C14-B8 (P1): POST /integrations/{iid}/configure Plaintext Key Guard
# --------------------------------------------------------------------------- #


def test_c14_b8_integration_configure_rejects_plaintext_secret() -> None:
    from iron_jarvis.daemon.routes.comm_integrations import (
        PLAIN_BOX_HOLDS_KEY,
        register_secrets_and_integrations,
    )

    stored: dict[str, dict[str, Any]] = {"my_hook": {"auth_kind": "bearer", "base_url": "https://api.example.com"}}

    class _FakeIntegrations:
        def get_spec(self, iid: str) -> Any:
            return {"id": iid} if iid in stored else None

        def stored_config(self, iid: str) -> dict[str, Any]:
            return dict(stored[iid])

        def configure(self, iid: str, cfg: dict[str, Any]) -> None:
            stored[iid] = dict(cfg)

        def list_status(self) -> list[dict[str, Any]]:
            return []

    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace(integrations=_FakeIntegrations()))
    register_secrets_and_integrations(app, d)
    client = TestClient(app)

    # Synthesize token at runtime so no secret-shaped literal sits in tracked source.
    synth_key = "gh" + "p_" + ("a" * 36)

    r1 = client.post(
        "/integrations/my_hook/configure",
        json={"config": {"auth_kind": "basic", "auth_user": synth_key}},
    )
    assert r1.status_code == 400
    assert r1.json()["detail"] == PLAIN_BOX_HOLDS_KEY
    assert stored["my_hook"].get("auth_user") != synth_key

    r2 = client.post(
        "/integrations/my_hook/configure",
        json={"config": {"auth_kind": "header", "auth_header": synth_key}},
    )
    assert r2.status_code == 400

    # Bounce 6: nested dict / list secret-shaped values rejected too
    r2b = client.post(
        "/integrations/my_hook/configure",
        json={"config": {"extra": {"api_key": synth_key}}},
    )
    assert r2b.status_code == 400
    assert "extra" not in stored["my_hook"]

    r2c = client.post(
        "/integrations/my_hook/configure",
        json={"config": {"tags": [synth_key]}},
    )
    assert r2c.status_code == 400
    assert "tags" not in stored["my_hook"]

    # Valid non-secret config update succeeds
    r3 = client.post(
        "/integrations/my_hook/configure",
        json={"config": {"auth_kind": "basic", "auth_user": "billing-bot"}},
    )
    assert r3.status_code == 200
    assert stored["my_hook"]["auth_user"] == "billing-bot"


# --------------------------------------------------------------------------- #
# C14-B9 (P1): Excel Formula DDB() O(1) & _criterion("Nan"/"Inf")
# --------------------------------------------------------------------------- #


def test_c14_b9_excel_ddb_large_period_and_nan_inf_criteria(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from iron_jarvis.documents import excel_recalc

    wb_path = tmp_path / "c14_b9.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Nan"
    ws["A2"] = "Alice"
    ws["A3"] = "Inf"
    ws["A4"] = "Nan"
    ws["B1"] = '=COUNTIF(A1:A4, "Nan")'
    ws["B2"] = '=COUNTIF(A1:A4, "Inf")'
    ws["B3"] = '=COUNTIF(A1:A4, "<Inf")'
    ws["B4"] = "=DDB(1000, 0, 5000000, 5000000)"
    ws["B5"] = "=DDB(1000, 0, 1000000000000, 1000000000000)"
    ws["B6"] = "=DDB(1000, 200, 5000000, 5000000)"
    ws["B7"] = "=DDB(1000, 0, 10, 1, -1)"
    wb.save(str(wb_path))

    t0 = time.monotonic()
    excel_recalc.store_results(wb_path)
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, f"DDB large period took too long: {elapsed:.2f}s"

    out_wb = openpyxl.load_workbook(str(wb_path), data_only=True)
    out_ws = out_wb.active
    assert out_ws["B1"].value == 2
    assert out_ws["B2"].value == 1
    assert out_ws["B3"].value == 1  # "Alice" < "Inf" as string comparison

    expected_b4 = 1000.0 * math.exp(4_999_999 * math.log1p(-2.0 / 5_000_000)) * (2.0 / 5_000_000)
    assert out_ws["B4"].value == pytest.approx(expected_b4, rel=1e-9)
    expected_b5 = 1000.0 * math.exp((10**12 - 1) * math.log1p(-2.0 / 10**12)) * (2.0 / 10**12)
    assert out_ws["B5"].value == pytest.approx(expected_b5, rel=1e-9)
    assert out_ws["B6"].value == 0.0

    # Non-positive factor and non-finite inputs raise ExcelError("#NUM!")
    from iron_jarvis.documents import excel_formula

    with pytest.raises(excel_formula.ExcelError) as err_neg:
        excel_formula.evaluate_formula("=DDB(1000, 0, 10, 1, -1)", excel_formula.Grid(wb_path), "Sheet")
    assert err_neg.value.code == "#NUM!"


# --------------------------------------------------------------------------- #
# C14-B10 (P1): Scheduler interval_seconds Overflow + /schedules/{name}/run 404
# --------------------------------------------------------------------------- #


def test_c14_b10_scheduler_interval_overflow_and_unknown_run_404(tmp_path: Path) -> None:
    from iron_jarvis.core.db import init_db, make_engine, session_scope
    from iron_jarvis.daemon.routes.system_schedules import register as register_schedules
    from iron_jarvis.scheduling.service import ScheduledTaskRecord, Scheduler

    eng = make_engine(tmp_path / "sched.db")
    init_db(eng)
    sched = Scheduler(eng, run_callback=lambda _rec: None)
    sched.start()
    try:
        with pytest.raises(ValueError):
            sched.add_task(name="overflow_job", interval_seconds=10**12, kind="workflow")
        assert sched.get("overflow_job") is None

        with pytest.raises(ValueError):
            sched.add_task(name="bool_job", interval_seconds=True, kind="workflow")  # type: ignore[arg-type]
        assert sched.get("bool_job") is None

        # Bounce 7: float("inf") / float("nan") raise ValueError (not OverflowError)
        with pytest.raises(ValueError):
            Scheduler._validate_interval_seconds(float("inf"))
        with pytest.raises(ValueError):
            Scheduler._validate_interval_seconds(float("nan"))

        ok_rec = sched.add_task(name="good_job", interval_seconds=3600, kind="workflow")
        assert ok_rec.interval_seconds == 3600
        with pytest.raises(ValueError):
            sched.update_task("good_job", interval_seconds=10**12)
        assert sched.get("good_job").interval_seconds == 3600
    finally:
        sched.shutdown(wait=False)

    # Legacy poisoned row in SQLite MUST NOT crash Scheduler.start() on restart
    with session_scope(eng) as db:
        db.add(
            ScheduledTaskRecord(
                name="legacy_overflow",
                trigger_type="interval",
                interval_seconds=10**12,
                kind="workflow",
                enabled=True,
            )
        )
        db.commit()

    sched2 = Scheduler(eng, run_callback=lambda _rec: None)
    sched2.start()
    try:
        assert sched2.scheduler.get_job("good_job") is not None
        assert sched2.scheduler.get_job("legacy_overflow") is None
    finally:
        sched2.shutdown(wait=False)

    # POST /schedules/{name}/run returns HTTP 400 (not 500) on unknown schedule
    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace(scheduler=sched2))
    register_schedules(app, d)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/schedules/does-not-exist/run")
    assert resp.status_code == 400
    assert "does-not-exist" in resp.json()["detail"].lower() or "not found" in resp.json()["detail"].lower()


# --------------------------------------------------------------------------- #
# C14-B11 (P1): memory/embeddings.py Validation & Fail-Closed Coalesce Scope
# --------------------------------------------------------------------------- #


def test_c14_b11_embeddings_non_dict_non_finite_and_fail_closed_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.memory.embeddings import (
        CachingEmbedder,
        EmbedderError,
        OllamaEmbedder,
        OpenAICompatEmbedder,
    )
    from iron_jarvis.providers import egress

    class _FakeResp:
        def __init__(self, payload: Any, status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> Any:
            return self._payload

    class _FakeHTTP:
        def __init__(self, payload: Any) -> None:
            self.payload = payload

        def post(self, url: str, **_kw: Any) -> _FakeResp:
            return _FakeResp(self.payload)

    # 1. Non-dict JSON raises EmbedderError (not AttributeError)
    for bad_json in ([1, 2, 3], None, "not-a-dict"):
        ol = OllamaEmbedder("http://127.0.0.1:11434", model="nomic-embed-text", http=_FakeHTTP(bad_json))
        with pytest.raises(EmbedderError):
            ol.embed("hello")
        with pytest.raises(EmbedderError):
            ol.embed_many(["hello", "world"])

    # 2. NaN / Inf / bool vectors rejected by OllamaEmbedder, OpenAICompatEmbedder, and CachingEmbedder
    for bad_vec in ([float("nan"), 1.0], [float("inf"), 1.0], [float("-inf"), 1.0], [True, 1.0]):
        ol = OllamaEmbedder(
            "http://127.0.0.1:11434",
            model="nomic-embed-text",
            http=_FakeHTTP({"embeddings": [bad_vec]}),
        )
        with pytest.raises(EmbedderError):
            ol.embed("hello")
        oai = OpenAICompatEmbedder(
            "http://127.0.0.1:1234",
            model="embed-1",
            http=_FakeHTTP({"data": [{"embedding": bad_vec}]}),
        )
        with pytest.raises(EmbedderError):
            oai.embed("hello")

    # 3. CachingEmbedder refuses to cache NaN/Inf/bool vectors and recovers from poisoned cache rows
    eng = make_engine(tmp_path / "emb.db")
    init_db(eng)

    class _BadBase:
        model = "bad-embed"

        def embed(self, text: str) -> list[Any]:
            return [float("nan"), float("inf"), True]

    cache_bad = CachingEmbedder(_BadBase(), eng)  # type: ignore[arg-type]
    with pytest.raises(EmbedderError):
        cache_bad.embed("poison_me")
    assert cache_bad.store.get("poison_me", model="bad-embed") is None

    # Pre-seed poisoned cache row; CachingEmbedder must reject it and recompute valid vector
    cache_bad.store.put("stale_poison", [float("nan"), 1.0], model="good-embed")

    class _GoodBase:
        model = "good-embed"

        def embed(self, text: str) -> list[float]:
            return [0.25, 0.75]

    cache_good = CachingEmbedder(_GoodBase(), eng)  # type: ignore[arg-type]
    repaired = cache_good.embed("stale_poison")
    assert repaired == [0.25, 0.75]

    # 4. CachingEmbedder.embed_query_tagged fails closed (local_only_on=True) if current_scope() raises
    seen_inflight_keys: list[tuple[Any, ...]] = []
    orig_embed = _GoodBase.embed

    def _spy_embed(self_obj: Any, text: str) -> list[float]:
        with cache_good._q_lock:
            seen_inflight_keys.extend(list(cache_good._q_inflight.keys()))
        return orig_embed(self_obj, text)

    monkeypatch.setattr(_GoodBase, "embed", _spy_embed)
    monkeypatch.setattr(egress, "current_scope", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    vec_q = cache_good.embed_query("query_fail_closed")
    assert vec_q == [0.25, 0.75]
    assert seen_inflight_keys and seen_inflight_keys[-1][-1] is True


# --------------------------------------------------------------------------- #
# C14-B12 (P1): /memory/import/preview Off-Loop + UNC Reject + importers.py
# --------------------------------------------------------------------------- #


def test_c14_b12_memory_import_preview_off_loop_and_malformed_arrays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.routes.learning import register as register_learning
    from iron_jarvis.memory import importers

    # 1. Malformed arrays in ChatGPT, Claude, and Takeout exports never raise AttributeError
    p_gpt = tmp_path / "chatgpt.json"
    p_gpt.write_text(
        json.dumps(
            [
                {"mapping": {"n1": None, "n2": {"message": None}, "n3": {"message": {"author": "bad"}}}},
                None,
                "str-entry",
                {
                    "title": "Good Chat",
                    "mapping": {
                        "u1": {
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": [None, "I prefer concise bullet points."]},
                            }
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    txt_gpt, det_gpt = importers.extract_export_text(p_gpt)
    assert "concise bullet points" in txt_gpt and det_gpt == "chatgpt"

    p_claude = tmp_path / "claude.json"
    p_claude.write_text(
        json.dumps([{"chat_messages": [None, {"sender": "human", "text": "Use Python 3.12."}]}, None]),
        encoding="utf-8",
    )
    txt_claude, det_claude = importers.extract_export_text(p_claude)
    assert "Use Python 3.12" in txt_claude and det_claude == "claude"

    p_takeout = tmp_path / "MyActivity.json"
    p_takeout.write_text(
        json.dumps([{"title": "Prompted: summarize Q3"}, None, 123]),
        encoding="utf-8",
    )
    txt_takeout, det_takeout = importers.extract_export_text(p_takeout)
    assert "summarize Q3" in txt_takeout

    # 2. POST /memory/import/preview runs fs_read_ok & extract_export_text off the event loop
    #    and rejects UNC paths BEFORE touching disk.
    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace(router=None, config=SimpleNamespace(home=tmp_path)))
    register_learning(app, d)
    client = TestClient(app, raise_server_exceptions=False)

    r_unc = client.post(
        "/memory/import/preview",
        json={"path": r"\\attacker.invalid\share\export.json", "provider": "chatgpt"},
    )
    assert r_unc.status_code == 403

    loop_thread_id: list[int] = []
    extract_thread_ids: list[int] = []
    orig_extract = importers.extract_export_text

    def _spy_extract(path: Any) -> tuple[str, str]:
        extract_thread_ids.append(threading.get_ident())
        return orig_extract(path)

    monkeypatch.setattr(importers, "extract_export_text", _spy_extract)

    @app.get("/_probe_loop_tid")
    async def _probe_loop_tid() -> dict[str, int]:
        tid = threading.get_ident()
        loop_thread_id.append(tid)
        return {"tid": tid}

    assert client.get("/_probe_loop_tid").status_code == 200

    p_list = tmp_path / "list_export.json"
    p_list.write_text(
        json.dumps([{"mapping": {}}, None]),
        encoding="utf-8",
    )
    r_empty = client.post(
        "/memory/import/preview",
        json={"path": str(p_list), "provider": "chatgpt"},
    )
    # Empty extracted text yields HTTP 400 (NOT HTTP 500) and ran on a worker thread!
    assert r_empty.status_code == 400
    assert extract_thread_ids and loop_thread_id
    assert extract_thread_ids[0] != loop_thread_id[0]


# --------------------------------------------------------------------------- #
# C14-B13 (P1): OpenAI & Google SSE Stream Parsers Ignore Malformed Frames
# --------------------------------------------------------------------------- #


def test_c14_b13_openai_and_google_sse_malformed_frames() -> None:
    from iron_jarvis.providers.adapters.google import GoogleAdapter
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    class _FakeAsyncResp:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    oa = OpenAIAdapter(api_key="test-only", model="gpt-4o-mini")

    # 1. OpenAIAdapter._parse_sse ignores non-dict data frames
    sse_raw = (
        "data: null\n"
        'data: "keepalive"\n'
        "data: [1, 2, 3]\n"
        'data: {"type": "response.completed", "response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}]}}\n'
        "data: [DONE]\n"
    )
    parsed = oa._parse_sse(sse_raw)
    assert parsed.text == "hello"

    # 2. OpenAIAdapter._consume_chat_stream handles null events, null choices, non-dict delta,
    #    and non-string tool_call arguments (Bounce 8b)
    chat_lines = [
        "data: null",
        "data: [1, 2]",
        'data: {"choices": [null]}',
        'data: {"choices": "bad"}',
        'data: {"choices": [{"delta": null}]}',
        'data: {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "f", "arguments": 123}}]}}]}',
        'data: {"choices": [{"delta": {"content": "real answer"}, "finish_reason": "stop"}]}',
        "data: [DONE]",
    ]

    async def _run_chat() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        async for ev in oa._consume_chat_stream(_FakeAsyncResp(chat_lines)):
            out.append(ev)
        return out

    chat_events = asyncio.run(_run_chat())
    assert any(ev.get("type") == "text" and ev.get("text") == "real answer" for ev in chat_events)

    # 3. OpenAIAdapter._consume_responses_stream handles non-dict events and non-str delta
    resp_lines = [
        "data: null",
        'data: "ping"',
        'data: {"type": "response.output_text.delta", "delta": 123}',
        'data: {"type": "response.output_text.delta", "delta": "hi"}',
        'data: {"type": "response.completed", "response": {"output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}]}}',
        "data: [DONE]",
    ]

    async def _run_responses() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        async for ev in oa._consume_responses_stream(_FakeAsyncResp(resp_lines)):
            out.append(ev)
        return out

    resp_events = asyncio.run(_run_responses())
    assert any(ev.get("type") == "text" and ev.get("text") == "hi" for ev in resp_events)

    # 4. GoogleAdapter._stream_sse handles null events, null candidates, null parts,
    #    and a stream containing ONLY {"candidates": [null]} without AttributeError (Bounce 8a)
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError

    ga = GoogleAdapter(api_key="test-only", model="gemini-2.5-flash")
    google_lines = [
        "data: null",
        "data: [1]",
        'data: {"candidates": [null]}',
        'data: {"candidates": "bad"}',
        'data: {"candidates": [{"content": {"parts": [null, {"text": "gemini ok"}]}, "finishReason": "STOP"}]}',
        "data: [DONE]",
    ]

    class _FakeStreamCtx:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def __aenter__(self) -> _FakeAsyncResp:
            return _FakeAsyncResp(self._lines)

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeGoogleClient:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        def stream(self, *_a: Any, **_kw: Any) -> _FakeStreamCtx:
            return _FakeStreamCtx(self._lines)

    ga._client = lambda: _FakeGoogleClient(google_lines)  # type: ignore[method-assign]

    async def _run_google() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        async for ev in ga._stream_sse(
            system="",
            messages=[LLMMessage(role="user", content="ping")],
            tools=[],
        ):
            out.append(ev)
        return out

    g_events = asyncio.run(_run_google())
    assert any(ev.get("type") == "text" and ev.get("text") == "gemini ok" for ev in g_events)

    # Stream ending after ONLY {"candidates": [null]} must raise typed ProviderError (never AttributeError)
    ga._client = lambda: _FakeGoogleClient(['data: {"candidates": [null]}', "data: [DONE]"])  # type: ignore[method-assign]
    with pytest.raises(ProviderError):
        asyncio.run(_run_google())
    with pytest.raises(ProviderError):
        GoogleAdapter._parse({"candidates": [None]})
    assert (
        GoogleAdapter._parse(
            {"candidates": [None, {"content": {"parts": [None, {"text": "ok"}]}, "finishReason": "STOP"}]}
        ).text
        == "ok"
    )


# --------------------------------------------------------------------------- #
# C14-B14 (P1): documents.py Pre-Resolve UNC, Off-Loop Siblings, loads_object
# --------------------------------------------------------------------------- #


def test_c14_b14_documents_workfolder_siblings_and_enhance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.routes import documents as doc_routes
    from iron_jarvis.providers.adapters.base import LLMResponse

    chat_dir = tmp_path / "chat_files"
    chat_dir.mkdir()
    (tmp_path / "uploads").mkdir()
    sample_doc = chat_dir / "a.txt"
    sample_doc.write_text("alpha", encoding="utf-8")
    (chat_dir / "b.txt").write_text("beta", encoding="utf-8")

    model_reply: list[str] = [""]

    async def _fake_complete(_prov: Any, _adapter: Any, **_kw: Any) -> tuple[LLMResponse, str, str]:
        return LLMResponse(text=model_reply[0]), "fake", "fake-1"

    app = FastAPI()
    d = SimpleNamespace(
        platform=SimpleNamespace(
            config=SimpleNamespace(home=tmp_path, chat_files_dir=chat_dir),
            providers=SimpleNamespace(get=lambda _p, _m: object()),
            router=None,
        ),
        _one_shot_complete=_fake_complete,
    )
    doc_routes.register(app, d)
    client = TestClient(app, raise_server_exceptions=False)

    # 1. POST /documents/workfolder MUST reject UNC `into` BEFORE Path.resolve()
    resolved_unc: list[str] = []
    orig_resolve = Path.resolve

    def _spy_resolve(self_path: Path, *a: Any, **kw: Any) -> Path:
        s = str(self_path)
        if "attacker.invalid" in s:
            resolved_unc.append(s)
        return orig_resolve(self_path, *a, **kw)

    monkeypatch.setattr(Path, "resolve", _spy_resolve)
    r_wf = client.post(
        "/documents/workfolder",
        json={"into": r"\\attacker.invalid\share\chat", "files": []},
    )
    assert r_wf.status_code == 400
    assert resolved_unc == []

    # 2. GET /documents/siblings runs fs_read_ok off the event-loop thread
    loop_tids: list[int] = []
    fs_tids: list[int] = []

    @app.get("/_loop_tid_docs")
    async def _loop_tid_docs() -> dict[str, int]:
        tid = threading.get_ident()
        loop_tids.append(tid)
        return {"tid": tid}

    assert client.get("/_loop_tid_docs").status_code == 200

    orig_fs_read_ok = doc_routes.fs_read_ok

    def _spy_fs_read_ok(p: Any) -> tuple[bool, str]:
        fs_tids.append(threading.get_ident())
        return orig_fs_read_ok(p)

    monkeypatch.setattr(doc_routes, "fs_read_ok", _spy_fs_read_ok)
    r_sib = client.get("/documents/siblings", params={"path": str(sample_doc)})
    assert r_sib.status_code == 200
    assert fs_tids and loop_tids
    assert all(tid != loop_tids[0] for tid in fs_tids)

    # 3. POST /documents/enhance parses valid JSON with unbalanced braces in string & prose prefix
    model_reply[0] = (
        "Here is the {updated} draft:\n"
        + json.dumps(
            {
                "filename": "template.md",
                "content": "Keep unbalanced brace } and { inside code block",
                "notes": "Clarified phrasing.",
            }
        )
    )
    r_enh = client.post(
        "/documents/enhance",
        json={"filename": "draft.md", "content": "old", "provider": "fake", "model": "fake-1"},
    )
    assert r_enh.status_code == 200
    assert r_enh.json()["filename"] == "template.md"
    assert "unbalanced brace }" in r_enh.json()["content"]

    model_reply[0] = "not json at all"
    r_bad = client.post(
        "/documents/enhance",
        json={"filename": "draft.md", "content": "old", "provider": "fake", "model": "fake-1"},
    )
    assert r_bad.status_code == 422
    assert " — " not in r_bad.json()["detail"]


# --------------------------------------------------------------------------- #
# C14-B15 (P2): POST /comm/telegram/detect-chat Malformed Payload Handling
# --------------------------------------------------------------------------- #


def test_c14_b15_telegram_detect_chat_malformed_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    import iron_jarvis.comm as comm_pkg
    from iron_jarvis.daemon.routes.comm_email_notify import register as register_comm_email_notify

    app = FastAPI()
    d = SimpleNamespace(platform=SimpleNamespace())
    register_comm_email_notify(app, d)
    client = TestClient(app, raise_server_exceptions=False)

    # Construct synthetic BotFather-shaped token dynamically (never a literal secret).
    synth_token = "12345678:" + "AA" + ("x" * 33)

    payloads: list[tuple[Any, int, list[dict[str, Any]] | None]] = [
        (["unexpected_list"], 400, None),
        ({"ok": True, "result": [None]}, 200, []),
        ({"ok": True, "result": [{"message": {"chat": "bad"}}]}, 200, []),
        ({"ok": True, "result": [{"message": {"chat": {"id": "not-an-int"}}}]}, 200, []),
        ({"ok": True, "result": [{"message": {"chat": {"id": True}}}]}, 200, []),
        ({"ok": True, "result": [{"message": {"chat": {"id": float("inf")}}}]}, 200, []),
        ({"ok": True, "result": [{"message": {"chat": {"id": float("nan")}}}]}, 200, []),
        ({"ok": True, "result": "not-a-list"}, 200, []),
        (
            {
                "ok": True,
                "result": [
                    None,
                    {"message": {"chat": {"id": 4242, "first_name": "Alex", "last_name": "Lee"}}},
                ],
            },
            200,
            [{"id": 4242, "label": "Alex Lee"}],
        ),
    ]

    for body, expected_status, expected_chats in payloads:
        monkeypatch.setattr(comm_pkg, "httpx_get", lambda _url, _params, _b=body: _b)
        resp = client.post("/comm/telegram/detect-chat", json={"token": synth_token})
        assert resp.status_code == expected_status, f"payload={body!r} got {resp.status_code}: {resp.text}"
        if expected_chats is not None:
            assert resp.json()["chats"] == expected_chats
