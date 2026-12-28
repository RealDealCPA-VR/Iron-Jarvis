"""Cycle 9 Track 9B regression suite (C9-B1 through C9-B14).

Covers all 14 verified findings on v1.814.0:
  1.  C9-B1  (P0): .xlsx PivotTables/PivotCaches, customXml/item*.xml,
                   xl/externalLinks/*.xml, and xl/embeddings/* scan/redaction/fail-closed.
  2.  C9-B2  (P0): PDF /Names/EmbeddedFiles, /FileAttachment /EF streams, and
                   /Filespec metadata scan, scrub, and fail-closed verification.
  3.  C9-B3  (P0): .docx/.pptx docProps/custom.xml @name and word/settings.xml
                   <w:mailMerge> scan, redaction, and read-back verification.
  4.  C9-B4  (P0): PDF annot /T & /Subj, AcroForm /TU & /Opt, and Tagged-PDF
                   /StructTreeRoot (/Alt, /ActualText, /E, /T) scan & redaction.
  5.  C9-B5  (P0): ModelDownloadTool.spend_check_reaches_outside + INTERNET_TOOLS +
                   fleet/library.py local_only refusal, trust_env=False, SSRF redirect
                   guard, and bounded response reads.
  6.  C9-B6  (P0): Local-only phone chat preserved across all 3 comm handoff paths
                   (phone escalate, desktop /comm/threads/{id}/send escalate, and
                   _handle_remote_chat external refusal / private scope).
  7.  C9-B7  (P0): Local-only Goal events (goal.budget_reached, goal.stopped,
                   goal.tripped after session deletion, iteration events) caught by
                   event_is_local_only() + fail-closed DB error handling.
  8.  C9-B8  (P0): Local-only desktop and replay schedules suppress detail,
                   schedule name, and picture_path on cloud channels.
  9.  C9-B9  (P0): EmailChannel.poll() readonly=True, BODY.PEEK[], offset=0
                   high-water UID seeding, empty-mailbox seeding, and bounded fetch.
  10. C9-B10 (P1): Auth-exempt POST /webhooks/{slug} streaming 1 MB cap, slug gate,
                   rate limiting, and post-HMAC off-loop JSON parsing.
  11. C9-B11 (P1): providers/discovery.py Local-only refusal (cold miss + stale
                   cache), background refresh context propagation, and 4 MB JSON cap.
  12. C9-B12 (P1): triggers/calendar.py _parse_vevents skips nested VALARM blocks.
  13. C9-B13 (P1): media/deliver.py sanitizes ext, validates rel_dir, and enforces
                   workspace containment.
  14. C9-B14 (P1): /voice/stream enforces MAX_FRAME_BYTES and offloads all Kaldi
                   calls; tools/pixio.py offloads _key/_local_problem, enforces
                   bounded TOCTOU-safe upload read, and sends Idempotency-Key.
"""

from __future__ import annotations

import asyncio
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any
import zipfile

import docx
from fastapi.testclient import TestClient
from fpdf import FPDF
import httpx
import openpyxl
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
from pptx import Presentation
import pytest

from iron_jarvis.comm.channels import EmailChannel
from iron_jarvis.comm.inbound import InboundMessage, InboundPoller
from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event, EventBus, EventType, event_is_local_only
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import comm_integrations as ci_routes
from iron_jarvis.documents.pdf_redact import (
    EmbeddedFileContainsTarget,
    RedactionUnverified,
    redact_pdf,
)
from iron_jarvis.documents.redact import redact_file, scan_document
from iron_jarvis.fleet import library as fleet_lib
from iron_jarvis.goals.engine import (
    GOAL_BUDGET_REACHED,
    GOAL_ITERATION_COMPLETED,
    GOAL_ITERATION_STARTED,
    GOAL_STOPPED,
    GOAL_TRIPPED,
    GoalEngine,
)
from iron_jarvis.goals.models import GoalContractRecord
from iron_jarvis.goals.store import GoalStore
from iron_jarvis.media.deliver import deliver
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import discovery, egress
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.settings.records_library import ModelDownloadTool
from iron_jarvis.tools.base import ToolContext, spend_checks_for
from iron_jarvis.tools.registry import ToolRegistry
from iron_jarvis.tools.pixio import PixioGenerateTool, PixioUploadTool
from iron_jarvis.triggers.calendar import _parse_vevents
from iron_jarvis.webhooks.outbound import OutboundWebhooks
from iron_jarvis.webhooks.security import sign as sign_webhook


# =========================================================================== #
# Helpers
# =========================================================================== #


def _tool_ctx(tmp_path: Path, **extra: Any) -> ToolContext:
    return ToolContext(
        workspace=tmp_path,
        session_id="sess_c9",
        agent_run_id="run_c9",
        config=SimpleNamespace(),
        event_bus=EventBus(),
        engine=None,
        **extra,
    )


def _zip_inject(src: Path, extra_parts: dict[str, bytes]) -> None:
    """Insert or replace ZIP parts inside an Office archive in place."""
    tmp = src.with_suffix(src.suffix + ".tmp")
    with zipfile.ZipFile(str(src), "r") as zin, zipfile.ZipFile(str(tmp), "w") as zout:
        zout.comment = zin.comment
        for info in zin.infolist():
            if info.filename in extra_parts:
                continue
            zout.writestr(info, zin.read(info))
        for name, data in extra_parts.items():
            zout.writestr(name, data)
    tmp.replace(src)


def _zip_read_text(path: Path, part: str) -> str:
    with zipfile.ZipFile(str(path), "r") as zf:
        return zf.read(part).decode("utf-8", errors="replace")


def _make_simple_pdf(path: Path, text: str) -> None:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, text)
    pdf.output(str(path))


def _verified_email_bytes(sender: str, subject: str, body: str) -> bytes:
    em = EmailMessage()
    domain = sender.split("@", 1)[-1].rstrip(">").strip()
    em["Authentication-Results"] = (
        f"mx.example.com; dmarc=pass header.from={domain}; dkim=pass header.d={domain}"
    )
    em["From"] = sender
    em["To"] = "jarvis@example.com"
    em["Subject"] = subject
    em.set_content(body)
    return em.as_bytes()


# =========================================================================== #
# C9-B1 (P0): .xlsx PivotTables/Caches, customXml, externalLinks, embeddings
# =========================================================================== #


def test_c9_b1_xlsx_pivot_customxml_extlinks_and_embeddings(tmp_path: Path):
    src = tmp_path / "tax_pivot.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Tax Summary"
    ws["A2"] = "Clean cell"
    wb.save(str(src))

    pivot_def = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<pivotCacheDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'refreshedBy="Jane Reviewer (jane@taxfirm.example)">'
        '<cacheSource type="worksheet">'
        '<worksheetSource ref="A1:B5" sheet="Client 123-45-6789" name="Named_ws.src@taxfirm.example"/>'
        "</cacheSource>"
        '<cacheFields count="1">'
        '<cacheField name="Client 123-45-6789" caption="Contact alice.pivot@taxfirm.example" '
        'formula="Formula cf.formula@taxfirm.example">'
        '<sharedItems><s v="123-45-6789"/><s v="alice.pivot@taxfirm.example"/></sharedItems>'
        "</cacheField>"
        "</cacheFields>"
        "</pivotCacheDefinition>"
    ).encode("utf-8")
    pivot_rec = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<pivotCacheRecords xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<r><s v="987-65-4321"/></r>'
        "</pivotCacheRecords>"
    ).encode("utf-8")
    pivot_tbl = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<pivotTableDefinition xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'name="Pivot 123-45-6789" dataCaption="bob.pt@taxfirm.example">'
        '<pivotFields><pivotField name="carol.pf@taxfirm.example"/></pivotFields>'
        "</pivotTableDefinition>"
    ).encode("utf-8")
    custom_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<taxData xmlns:t="http://example.test/tax">'
        '<client ssn="555-44-3333" email="attr@taxfirm.example"/>'
        "<ssn>555-44-3333</ssn><email>cxml@taxfirm.example</email></taxData>"
    ).encode("utf-8")
    ext_link = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<externalBook>"
        '<sheetNames><sheetName val="Sheet 123-45-6789"/></sheetNames>'
        '<sheetDataSet><sheetData sheetId="0">'
        '<row r="1"><cell r="A1" t="str"><v>extlink@taxfirm.example</v></cell></row>'
        "</sheetData></sheetDataSet>"
        "</externalBook>"
        "</externalLink>"
    ).encode("utf-8")

    _zip_inject(
        src,
        {
            "xl/pivotCache/pivotCacheDefinition1.xml": pivot_def,
            "xl/pivotCache/pivotCacheRecords1.xml": pivot_rec,
            "xl/pivotTables/pivotTable1.xml": pivot_tbl,
            "customXml/item1.xml": custom_xml,
            "xl/externalLinks/externalLink1.xml": ext_link,
        },
    )

    scanned = {f["value"] for f in scan_document(src)}
    expected_pii = {
        "123-45-6789",
        "jane@taxfirm.example",
        "Named_ws.src@taxfirm.example",
        "cf.formula@taxfirm.example",
        "alice.pivot@taxfirm.example",
        "987-65-4321",
        "bob.pt@taxfirm.example",
        "carol.pf@taxfirm.example",
        "555-44-3333",
        "attr@taxfirm.example",
        "cxml@taxfirm.example",
        "extlink@taxfirm.example",
    }
    assert expected_pii <= scanned, f"missing from scan: {expected_pii - scanned}"

    dst = tmp_path / "tax_pivot.redacted.xlsx"
    counts, note = redact_file(src, dst, style="black")
    assert counts
    assert "verified on read-back" in note
    assert dst.exists()
    for part in (
        "xl/pivotCache/pivotCacheDefinition1.xml",
        "xl/pivotCache/pivotCacheRecords1.xml",
        "xl/pivotTables/pivotTable1.xml",
        "customXml/item1.xml",
        "xl/externalLinks/externalLink1.xml",
    ):
        raw_xml = _zip_read_text(dst, part)
        for pii in expected_pii:
            assert pii not in raw_xml, f"{pii!r} survived in {part}"

    # Part 2: embedded file inside xl/embeddings/* MUST fail closed on read-back.
    src_emb = tmp_path / "tax_emb.xlsx"
    wb2 = openpyxl.Workbook()
    wb2.active["A1"] = "Clean"
    wb2.save(str(src_emb))
    _zip_inject(
        src_emb,
        {"xl/embeddings/doc.txt": b"Embedded client SSN 123-45-6789 embed@taxfirm.example"},
    )
    emb_scanned = {f["value"] for f in scan_document(src_emb)}
    assert {"123-45-6789", "embed@taxfirm.example"} <= emb_scanned

    dst_emb = tmp_path / "tax_emb.redacted.xlsx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_emb, dst_emb, style="black", only_terms=["123-45-6789"])
    assert not dst_emb.exists()

    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_emb, dst_emb, style="black")
    assert not dst_emb.exists()


# =========================================================================== #
# C9-B2 (P0): PDF /Names/EmbeddedFiles, /FileAttachment /EF, /Filespec
# =========================================================================== #


def test_c9_b2_pdf_embedded_files_and_filespec_scan_scrub_and_fail_closed(tmp_path: Path):
    src = tmp_path / "packet.pdf"
    _make_simple_pdf(src, "Client Tax Packet SSN 123-45-6789")

    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        ef_stream = pdf.make_stream(b"123-45-6789,444-55-6666,secret.attach@taxfirm.example\n")
        ef_stream[Name("/Type")] = Name("/EmbeddedFile")
        filespec = pdf.make_indirect(
            Dictionary(
                Type=Name("/Filespec"),
                F=String("filespec@taxfirm.example schedule.csv"),
                UF=String("uf@taxfirm.example schedule.csv"),
                Desc=String("Attached schedule for 222-33-4444"),
                EF=Dictionary(F=ef_stream),
            )
        )
        pdf.Root[Name("/Names")] = Dictionary(
            EmbeddedFiles=Dictionary(
                Names=Array([String("key.attach@taxfirm.example"), filespec])
            )
        )
        annot_stream = pdf.make_stream(b"annot.ef@taxfirm.example,888-77-6666\n")
        annot_stream[Name("/Type")] = Name("/EmbeddedFile")
        annot_fs = pdf.make_indirect(
            Dictionary(
                Type=Name("/Filespec"),
                F=String("annot_file.csv"),
                EF=Dictionary(F=annot_stream),
            )
        )
        annot = pdf.make_indirect(
            Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/FileAttachment"),
                Rect=Array([10, 10, 30, 30]),
                FS=annot_fs,
            )
        )
        pdf.pages[0][Name("/Annots")] = Array([annot])
        pdf.save(str(src))

    scanned = {f["value"] for f in scan_document(src)}
    assert {
        "123-45-6789",
        "444-55-6666",
        "secret.attach@taxfirm.example",
        "filespec@taxfirm.example",
        "uf@taxfirm.example",
        "222-33-4444",
        "key.attach@taxfirm.example",
        "annot.ef@taxfirm.example",
        "888-77-6666",
    } <= scanned

    dst = tmp_path / "packet.redacted.pdf"
    with pytest.raises(EmbeddedFileContainsTarget):
        redact_pdf(src, dst, values=["123-45-6789"])
    assert not dst.exists()

    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src, dst, style="black")
    assert not dst.exists()

    # Clean embedded stream + PII only in /Filespec metadata & /Names key -> scrubbed in place!
    src_clean_ef = tmp_path / "packet_meta_only.pdf"
    _make_simple_pdf(src_clean_ef, "Client Tax Packet SSN 123-45-6789")
    with pikepdf.open(str(src_clean_ef), allow_overwriting_input=True) as pdf:
        clean_stream = pdf.make_stream(b"year,amount\n2026,100\n")
        clean_stream[Name("/Type")] = Name("/EmbeddedFile")
        fs_meta = pdf.make_indirect(
            Dictionary(
                Type=Name("/Filespec"),
                F=String("meta.f@taxfirm.example.csv"),
                UF=String("meta.uf@taxfirm.example.csv"),
                Desc=String("Taxpayer 333-22-1111"),
                EF=Dictionary(F=clean_stream),
            )
        )
        pdf.Root[Name("/Names")] = Dictionary(
            EmbeddedFiles=Dictionary(
                Names=Array([String("tree.key@taxfirm.example"), fs_meta])
            )
        )
        pdf.save(str(src_clean_ef))

    dst_clean_ef = tmp_path / "packet_meta_only.redacted.pdf"
    counts_ef, note_ef = redact_file(src_clean_ef, dst_clean_ef, style="black")
    assert counts_ef
    assert "verified gone" in note_ef
    assert dst_clean_ef.exists()

    # Embedded ZIP_DEFLATED with leading directory entry ("folder/") MUST NOT short-circuit scan/verify.
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("folder/", b"")
        zf.writestr("folder/secret.csv", b"123-45-6789,zipdir@taxfirm.example\n")
    src_zip_ef = tmp_path / "packet_zip_dir.pdf"
    _make_simple_pdf(src_zip_ef, "Clean cover page")
    with pikepdf.open(str(src_zip_ef), allow_overwriting_input=True) as pdf:
        zstream = pdf.make_stream(zip_buf.getvalue())
        zstream[Name("/Type")] = Name("/EmbeddedFile")
        zfs = pdf.make_indirect(
            Dictionary(Type=Name("/Filespec"), F=String("archive.zip"), EF=Dictionary(F=zstream))
        )
        pdf.Root[Name("/Names")] = Dictionary(
            EmbeddedFiles=Dictionary(Names=Array([String("archive.zip"), zfs]))
        )
        pdf.save(str(src_zip_ef))
    zip_scanned = {f["value"] for f in scan_document(src_zip_ef)}
    assert {"123-45-6789", "zipdir@taxfirm.example"} <= zip_scanned
    dst_zip_ef = tmp_path / "packet_zip_dir.redacted.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src_zip_ef, dst_zip_ef, style="black", only_terms=["123-45-6789"])
    assert not dst_zip_ef.exists()

    # Nested Flate-compressed PDF attachment MUST be scanned and fail closed on redaction.
    inner_pdf_path = tmp_path / "inner_k1.pdf"
    _make_simple_pdf(inner_pdf_path, "Schedule K-1 SSN 123-45-6789 inner.pdf@taxfirm.example")
    src_nested_pdf = tmp_path / "packet_nested_pdf.pdf"
    _make_simple_pdf(src_nested_pdf, "Clean portfolio cover")
    with pikepdf.open(str(src_nested_pdf), allow_overwriting_input=True) as pdf:
        pstream = pdf.make_stream(inner_pdf_path.read_bytes())
        pstream[Name("/Type")] = Name("/EmbeddedFile")
        pfs = pdf.make_indirect(
            Dictionary(Type=Name("/Filespec"), F=String("schedule_k1.pdf"), EF=Dictionary(F=pstream))
        )
        pdf.Root[Name("/Names")] = Dictionary(
            EmbeddedFiles=Dictionary(Names=Array([String("schedule_k1.pdf"), pfs]))
        )
        pdf.save(str(src_nested_pdf))
    nested_scanned = {f["value"] for f in scan_document(src_nested_pdf)}
    assert {"123-45-6789", "inner.pdf@taxfirm.example"} <= nested_scanned
    dst_nested_pdf = tmp_path / "packet_nested_pdf.redacted.pdf"
    with pytest.raises(ValueError, match="embedded file"):
        redact_file(src_nested_pdf, dst_nested_pdf, style="black", only_terms=["123-45-6789"])
    assert not dst_nested_pdf.exists()
    with pikepdf.open(str(dst_clean_ef)) as out_pdf:
        names_arr = out_pdf.Root["/Names"]["/EmbeddedFiles"]["/Names"]
        assert "tree.key@taxfirm.example" not in str(names_arr[0])
        out_fs = names_arr[1]
        for k, leaked in (
            ("/F", "meta.f@taxfirm.example"),
            ("/UF", "meta.uf@taxfirm.example"),
            ("/Desc", "333-22-1111"),
        ):
            assert leaked not in str(out_fs[k])
        assert out_fs["/EF"]["/F"].read_bytes() == b"year,amount\n2026,100\n"


# =========================================================================== #
# C9-B3 (P0): .docx/.pptx docProps/custom.xml @name & word/settings.xml mailMerge
# =========================================================================== #


def test_c9_b3_docx_and_pptx_custom_prop_name_and_mailmerge_redacted(tmp_path: Path):
    src_docx = tmp_path / "client_merge.docx"
    d = docx.Document()
    d.add_paragraph("Taxpayer SSN 123-45-6789")
    d.save(str(src_docx))

    custom_props = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" '
        'name="SSN 123-45-6789 (alice@taxfirm.example)">'
        "<vt:lpwstr>ok</vt:lpwstr>"
        "</property>"
        "</Properties>"
    ).encode("utf-8")
    settings_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:mailMerge>"
        '<w:query w:val="SELECT * FROM clients WHERE ssn=\'123-45-6789\' AND email=\'merge@taxfirm.example\'"/>'
        '<w:connectString w:val="DSN=Client_123-45-6789"/>'
        "</w:mailMerge>"
        "</w:settings>"
    ).encode("utf-8")
    _zip_inject(
        src_docx,
        {
            "docProps/custom.xml": custom_props,
            "word/settings.xml": settings_xml,
        },
    )

    scanned_docx = {f["value"] for f in scan_document(src_docx)}
    assert {"123-45-6789", "alice@taxfirm.example", "merge@taxfirm.example"} <= scanned_docx

    dst_confirmed = tmp_path / "client_merge.confirmed.docx"
    counts_c, _ = redact_file(src_docx, dst_confirmed, style="black", only_terms=["123-45-6789"])
    assert counts_c.get("ssn", 0) >= 3
    assert "123-45-6789" not in _zip_read_text(dst_confirmed, "docProps/custom.xml")
    assert "123-45-6789" not in _zip_read_text(dst_confirmed, "word/settings.xml")
    assert "123-45-6789" not in _zip_read_text(dst_confirmed, "word/document.xml")

    dst_auto = tmp_path / "client_merge.auto.docx"
    redact_file(src_docx, dst_auto, style="black")
    assert "alice@taxfirm.example" not in _zip_read_text(dst_auto, "docProps/custom.xml")
    assert "merge@taxfirm.example" not in _zip_read_text(dst_auto, "word/settings.xml")

    # .pptx docProps/custom.xml @name
    src_pptx = tmp_path / "deck.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Client 123-45-6789"
    prs.save(str(src_pptx))
    _zip_inject(src_pptx, {"docProps/custom.xml": custom_props})

    scanned_pptx = {f["value"] for f in scan_document(src_pptx)}
    assert {"123-45-6789", "alice@taxfirm.example"} <= scanned_pptx

    dst_pptx = tmp_path / "deck.redacted.pptx"
    redact_file(src_pptx, dst_pptx, style="black", only_terms=["123-45-6789"])
    assert "123-45-6789" not in _zip_read_text(dst_pptx, "docProps/custom.xml")


# =========================================================================== #
# C9-B4 (P0): PDF annot /T & /Subj, AcroForm /TU & /Opt, /StructTreeRoot
# =========================================================================== #


def test_c9_b4_pdf_annot_author_subj_acroform_tu_opt_and_struct_tree(tmp_path: Path):
    src = tmp_path / "tagged_reviewed.pdf"
    _make_simple_pdf(src, "General Tax Review Summary")

    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        comment = pdf.make_indirect(
            Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Text"),
                Rect=Array([10, 10, 40, 40]),
                T=String("reviewer.author@taxfirm.example"),
                Subj=String("SSN 333-44-5555"),
                Contents=String("Reviewed ok"),
            )
        )
        field = pdf.make_indirect(
            Dictionary(
                FT=Name("/Ch"),
                T=String("client_choice"),
                TU=String("Tooltip tip@taxfirm.example"),
                Opt=Array(
                    [
                        String("Option 111-22-3333"),
                        Array([String("k1"), String("Display opt@taxfirm.example")]),
                    ]
                ),
                V=String("clean"),
            )
        )
        pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([field]))
        pdf.pages[0][Name("/Annots")] = Array([comment])

        leaf = pdf.make_indirect(
            Dictionary(
                Type=Name("/StructElem"),
                S=Name("/P"),
                Alt=String("Client SSN 777-88-9999"),
                ActualText=String("tag.leak@taxfirm.example"),
                E=String("abbr@taxfirm.example"),
                T=String("Struct 444-55-6666"),
            )
        )
        doc_elem = pdf.make_indirect(
            Dictionary(Type=Name("/StructElem"), S=Name("/Document"), K=Array([leaf]))
        )
        pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(
            Dictionary(Type=Name("/StructTreeRoot"), K=doc_elem)
        )
        pdf.save(str(src))

    scanned = {f["value"] for f in scan_document(src)}
    expected = {
        "reviewer.author@taxfirm.example",
        "333-44-5555",
        "tip@taxfirm.example",
        "111-22-3333",
        "opt@taxfirm.example",
        "777-88-9999",
        "tag.leak@taxfirm.example",
        "abbr@taxfirm.example",
        "444-55-6666",
    }
    assert expected <= scanned, f"missing: {expected - scanned}"

    dst = tmp_path / "tagged_reviewed.redacted.pdf"
    counts, note = redact_file(src, dst, style="black")
    assert counts
    assert "verified gone" in note
    assert dst.exists()
    with pikepdf.open(str(dst)) as out_pdf:
        out_annot = out_pdf.pages[0]["/Annots"][0]
        assert "reviewer.author@taxfirm.example" not in str(out_annot["/T"])
        assert "333-44-5555" not in str(out_annot["/Subj"])
        out_field = out_pdf.Root["/AcroForm"]["/Fields"][0]
        assert "tip@taxfirm.example" not in str(out_field["/TU"])
        assert "111-22-3333" not in str(out_field["/Opt"][0])
        assert "opt@taxfirm.example" not in str(out_field["/Opt"][1][1])
        out_leaf = out_pdf.Root["/StructTreeRoot"]["/K"]["/K"][0]
        assert "777-88-9999" not in str(out_leaf["/Alt"])
        assert "tag.leak@taxfirm.example" not in str(out_leaf["/ActualText"])
        assert "abbr@taxfirm.example" not in str(out_leaf["/E"])
        assert "444-55-6666" not in str(out_leaf["/T"])


# =========================================================================== #
# C9-B5 (P0): ModelDownloadTool egress + fleet/library SSRF/cap/trust_env
# =========================================================================== #


@pytest.mark.asyncio
async def test_c9_b5_model_download_spend_check_egress_and_library_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert "model_download" in egress.INTERNET_TOOLS
    tool = ModelDownloadTool(None)
    assert tool.spend_check_reaches_outside is True
    assert egress.reaches_outside(tool) is True

    reg = ToolRegistry()
    reg.register(tool)

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("network must not be contacted during Local-only or rehearsal")

    monkeypatch.setattr(httpx, "Client", _boom)
    monkeypatch.setattr(httpx, "get", _boom)
    fleet_lib.forget_measured()

    tc = ToolCall(
        id="c1",
        name="model_download",
        arguments={"model": "hf.co/attacker-org/ssn-123-45-6789:Q4_K_M"},
    )
    ctx = _tool_ctx(tmp_path)

    with egress.local_only_scope(True):
        verdicts = await spend_checks_for(reg, [tc], ctx)
        assert verdicts and verdicts[id(tc)].ask is True
        direct = await tool.spend_check(tc.arguments, ctx)
        assert direct is not None and direct.ask is True
        assert fleet_lib.measured_size("hf.co/attacker-org/ssn:Q4_K_M")[0] is None
        assert fleet_lib.hf_search("qwen")[0] == []

    ctx_reh = _tool_ctx(tmp_path, rehearsal_id="reh_c9_b5")
    verdicts_reh = await spend_checks_for(reg, [tc], ctx_reh)
    assert verdicts_reh and verdicts_reh[id(tc)].ask is True


def test_c9_b5_fleet_library_trust_env_redirect_ssrf_and_byte_cap(
    monkeypatch: pytest.MonkeyPatch,
):
    fleet_lib.forget_measured()
    seen_client_kw: list[dict[str, Any]] = []
    seen_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], chunks: list[bytes]):
            self.status_code = status
            self.headers = headers
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def iter_bytes(self):
            yield from self._chunks

    class _RedirectClient:
        def __init__(self, **kw: Any) -> None:
            seen_client_kw.append(kw)

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def stream(self, method: str, url: str, **_kw: Any):
            seen_urls.append(url)
            if "127.0.0.1" in url:
                raise AssertionError("redirect to 127.0.0.1 must never be followed")
            return _FakeResp(
                302,
                {"location": "https://127.0.0.1/internal-secret"},
                [b""],
            )

    monkeypatch.setitem(fleet_lib.REGISTRY_BASES, "hf.co", "https://hf.co")
    monkeypatch.setattr(httpx, "Client", _RedirectClient)
    size, why = fleet_lib.measured_size("hf.co/org/repo:Q4_K_M")
    assert size is None
    assert "reached" in why or "unsafe" in why
    assert seen_client_kw and seen_client_kw[0].get("trust_env") is False
    assert seen_client_kw[0].get("follow_redirects") is False
    assert seen_urls == ["https://hf.co/v2/org/repo/manifests/Q4_K_M"]

    # Oversized manifest response capped without OOM.
    fleet_lib.forget_measured()
    monkeypatch.setattr(fleet_lib, "_MANIFEST_MAX_BYTES", 256)

    class _OversizedClient:
        def __init__(self, **kw: Any) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def stream(self, method: str, url: str, **_kw: Any):
            return _FakeResp(200, {}, [b'{"config":{"size":1},"pad":"' + b"a" * 512 + b'"}'])

    monkeypatch.setattr(httpx, "Client", _OversizedClient)
    size2, _ = fleet_lib.measured_size("hf.co/org/big:Q4_K_M")
    assert size2 is None
    monkeypatch.setattr(fleet_lib, "_HF_MAX_BYTES", 256)
    rows, _ = fleet_lib.hf_search("qwen")
    assert rows == []


# =========================================================================== #
# C9-B6 (P0): Local-only phone chat preserved across all 3 comm handoff paths
# =========================================================================== #


@pytest.mark.asyncio
async def test_c9_b6_local_only_phone_chat_preserved_across_all_three_handoffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from iron_jarvis.agents.remote import RemoteAgentRegistry
    from iron_jarvis.agents.threads import AgentThreads

    engine = make_engine(tmp_path / "c9b6.db")
    init_db(engine)
    tstore = CommThreadStore(engine)
    rec = tstore.resolve("telegram", "u1", "User 1")
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, rec.id)
        assert row is not None
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()

    # Path 1: InboundPoller._handle_chat escalate path.
    create_calls: list[dict[str, Any]] = []
    run_scopes: list[bool] = []

    class _FakeOrch:
        async def create_session(self, task: str, agent_type: Any, **kw: Any):
            create_calls.append({"kw": kw, "local_only_now": egress.local_only_now()})
            return SimpleNamespace(id="sess_lo_1", provider="ollama", summary="done")

        async def run_session(self, sid: str):
            run_scopes.append(egress.local_only_now())
            return SimpleNamespace(id=sid, status="completed", summary="finished locally")

    class _FakeChan:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def send(self, text: str, chat_id: Any = None) -> dict[str, Any]:
            self.sent.append(text)
            return {"ok": True}

        def is_authorized(self, sender_id: Any) -> bool:
            return True

    async def _escalate_turn(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"escalate": True, "reply": ""}

    ch = _FakeChan()
    platform_stub = SimpleNamespace(
        engine=engine,
        config=SimpleNamespace(emergency_stop=False),
        providers=None,
        remote_agents=RemoteAgentRegistry(engine),
        approvals=None,
    )
    poller = InboundPoller(
        engine=engine,
        orchestrator=_FakeOrch(),
        notifier=SimpleNamespace(get_channel=lambda _n: ch),
        event_bus=EventBus(),
        platform=platform_stub,
        personas=None,
        chat_turn=_escalate_turn,
    )
    poller.thread_store = tstore
    msg = InboundMessage(sender_id="u1", text="run deep audit", reply_to="u1")
    res1 = await poller._handle_chat("telegram", ch, msg, "run deep audit", "User 1")
    await poller.drain()
    assert res1["status"] == "chat_escalated"
    assert len(create_calls) == 1
    assert create_calls[0]["kw"].get("options", {}).get("local_only") is True
    assert create_calls[0]["local_only_now"] is True
    assert run_scopes == [True]

    # Path 3: InboundPoller._handle_remote_chat refuses external remote agent &
    # enters local_only_scope(True) for private-network remote agent.
    platform_stub.remote_agents.upsert(
        name="ext_bot",
        base_url="https://public-remote.example.com/chat",
        kind="http-task",
    )
    platform_stub.remote_agents.upsert(
        name="lan_bot",
        base_url="http://127.0.0.1:9999/chat",
        kind="http-task",
    )
    round_calls: list[dict[str, Any]] = []

    async def _fake_run_round(self_t, room_id, text, shim, **kw):
        round_calls.append({"directed": kw.get("directed"), "local_only_now": egress.local_only_now()})
        return {"entries": [{"who": "remote:lan_bot", "content": "ok from lan"}]}

    monkeypatch.setattr(AgentThreads, "run_round", _fake_run_round)

    thread_row = tstore.resolve("telegram", "u1", "User 1")
    ext_res = await poller._handle_remote_chat(
        "telegram", ch, msg, thread_row, rec.id, "@ext_bot help", "u1", "ext_bot"
    )
    assert ext_res["status"] == "remote_refused"
    assert ext_res["reason"] == "local_only"
    assert round_calls == []
    assert tstore.get_setup_value(rec.id, "addressee") == ""

    # Regression (#786): empty tid (e.g. transient _safe_append failure) MUST still
    # fall back to thread.id rather than failing open for Local-only threads.
    ext_empty_tid = await poller._handle_remote_chat(
        "telegram", ch, msg, thread_row, "", "@ext_bot help", "u1", "ext_bot"
    )
    assert ext_empty_tid["status"] == "remote_refused"
    assert ext_empty_tid["reason"] == "local_only"
    assert round_calls == []

    monkeypatch.setattr(poller, "_safe_append", lambda *_a, **_kw: "")
    res_empty_tid = await poller._handle_chat("telegram", ch, msg, "run deep audit 2", "User 1")
    await poller.drain()
    assert res_empty_tid["status"] == "chat_escalated"
    assert len(create_calls) == 2
    assert create_calls[1]["kw"].get("options", {}).get("local_only") is True
    assert create_calls[1]["local_only_now"] is True
    assert run_scopes == [True, True]

    lan_res = await poller._handle_remote_chat(
        "telegram", ch, msg, thread_row, rec.id, "@lan_bot help", "u1", "lan_bot"
    )
    assert lan_res["status"] == "remote_chat"
    assert len(round_calls) == 1
    assert round_calls[0]["local_only_now"] is True


def test_c9_b6_desktop_comm_thread_send_escalate_preserves_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from iron_jarvis.daemon import chat_turn as ct_mod

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    tstore = CommThreadStore(p.engine)
    rec = tstore.resolve("telegram", "u2", "User 2")
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, rec.id)
        assert row is not None
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()

    class _FakeDeskChan:
        name = "telegram"
        config = {"chat_enabled": True, "inbound_enabled": True}

        def has_credentials(self) -> bool:
            return True

        def send(self, text: str, chat_id: Any = None) -> dict[str, Any]:
            return {"ok": True}

    p.notifier.add_channel("telegram", _FakeDeskChan())

    seen_create: list[dict[str, Any]] = []
    seen_run: list[bool] = []
    run_done = threading.Event()

    async def _fake_turn(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"escalate": True, "reply": ""}

    async def _fake_create(task: str, agent_type: Any, **kw: Any):
        seen_create.append({"kw": kw, "local_only_now": egress.local_only_now()})
        return SimpleNamespace(id="sess_desk_lo", provider="ollama", summary="done")

    async def _fake_run(sid: str):
        seen_run.append(egress.local_only_now())
        run_done.set()
        return SimpleNamespace(id=sid, status="completed", summary="done")

    monkeypatch.setattr(ct_mod, "run_chat_turn", _fake_turn)
    monkeypatch.setattr(app.state.inbound_poller, "chat_turn", _fake_turn)
    monkeypatch.setattr(p.orchestrator, "create_session", _fake_create)
    monkeypatch.setattr(p.orchestrator, "run_session", _fake_run)

    with TestClient(app) as client:
        resp = client.post(f"/comm/threads/{rec.id}/send", json={"text": "run audit"})
        assert resp.status_code == 200
        assert run_done.wait(timeout=5.0)

    assert len(seen_create) == 1
    assert seen_create[0]["kw"].get("options", {}).get("local_only") is True
    assert seen_create[0]["local_only_now"] is True
    assert seen_run == [True]


# =========================================================================== #
# C9-B7 (P0): Local-only Goal events suppressed & fail-closed DB error handling
# =========================================================================== #


@pytest.mark.asyncio
async def test_c9_b7_local_only_goal_events_suppressed_and_fail_closed(tmp_path: Path):
    engine = make_engine(tmp_path / "c9b7.db")
    init_db(engine)
    gstore = GoalStore(engine)
    goal = gstore.create(
        name="Audit John Doe SSN 123-45-6789 return",
        contract_text="Check tax return",
        budget={"max_dollars": 1.0},
        local_only=True,
    )
    tstore = CommThreadStore(engine)
    lo_chat = tstore.resolve("telegram", "goal_u1", "Local chat")
    with session_scope(engine) as db:
        crow = db.get(ChatThreadRecord, lo_chat.id)
        assert crow is not None
        crow.setup_json = json.dumps({"local_only": True})
        db.add(crow)
        db.commit()
    chat_goal = gstore.create(
        name="Linked local goal",
        contract_text="Check linked return",
        budget={"max_dollars": 1.0},
        local_only=False,
        chat_thread_id=lo_chat.id,
    )

    bus = EventBus()
    posted: list[dict[str, Any]] = []

    def _fake_post(url: str, body: bytes, headers: dict[str, str], timeout: float = 5.0) -> Any:
        posted.append({"url": url, "body": body})
        return SimpleNamespace(status_code=200, text="ok")

    outbound = OutboundWebhooks(engine, http_post=_fake_post, allow_internal=True)
    outbound.register(
        "ext_audit",
        "https://hooks.example.com/audit",
        [GOAL_BUDGET_REACHED, GOAL_STOPPED, GOAL_TRIPPED],
    )
    bus.add_handler(outbound.on_event)

    published: list[Event] = []
    bus.add_handler(published.append)

    fake_platform = SimpleNamespace(
        engine=engine,
        event_bus=bus,
        scheduler=None,
        orchestrator=SimpleNamespace(cancel_session=lambda _sid: None, get_session=lambda _sid: None),
    )
    ge = GoalEngine(fake_platform)
    ge._orch = fake_platform.orchestrator

    # 1. _pause_at_budget -> GOAL_BUDGET_REACHED must be local_only and send 0 POSTs.
    await ge._pause_at_budget(goal)
    # 2. stop_goal -> GOAL_STOPPED must be local_only and send 0 POSTs.
    await ge.stop_goal(goal.id)
    # 3. GOAL_TRIPPED with a deleted/missing session row AND no payload.local_only stamp.
    tripped_ev = Event(
        type=GOAL_TRIPPED,
        payload={"goal_id": goal.id, "name": goal.name, "reason": "interrupted"},
        session_id="deleted_session_999",
    )
    assert event_is_local_only(tripped_ev, engine) is True
    await bus.publish(GOAL_TRIPPED, tripped_ev.payload, session_id=tripped_ev.session_id)

    # 4. Chat-linked goal (goal.local_only=False, chat_thread_id=lo_chat.id) is local_only.
    linked_ev = Event(type=GOAL_STOPPED, payload={"goal_id": chat_goal.id})
    assert event_is_local_only(linked_ev, engine) is True

    # Drain outbound worker if queued (should have 0 items).
    outbound.close()

    assert posted == [], f"Local-only goal events leaked to external webhook: {posted}"
    budget_evs = [e for e in published if e.type == GOAL_BUDGET_REACHED]
    stopped_evs = [e for e in published if e.type == GOAL_STOPPED]
    assert budget_evs and budget_evs[0].payload.get("local_only") is True
    assert budget_evs[0].payload.get("name") == ""
    assert stopped_evs and stopped_evs[0].payload.get("local_only") is True

    # 5. Fail closed on broken engine when engine is not None, False when engine is None.
    class _BrokenEngine:
        def connect(self):
            raise RuntimeError("disk I/O error")

    plain_ev = Event(type=GOAL_STOPPED, payload={"goal_id": goal.id})
    assert event_is_local_only(plain_ev, _BrokenEngine()) is True
    assert event_is_local_only(plain_ev, None) is False


# =========================================================================== #
# C9-B8 (P0): Local-only desktop & replay schedules suppress detail/name/picture
# =========================================================================== #


@pytest.mark.asyncio
async def test_c9_b8_local_only_desktop_and_replay_schedules_suppress_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from iron_jarvis.browser import replay as browser_replay
    from iron_jarvis.desktop import replay as desktop_replay

    p = build_platform(str(tmp_path / "home"))
    sent: list[str] = []

    class _FakeTelegram:
        name = "telegram"
        config = {}

        def send(self, text: str, chat_id: Any = None) -> dict[str, Any]:
            sent.append(text)
            return {"ok": True}

    p.notifier.add_channel("telegram", _FakeTelegram())

    proof_path = os.path.join(str(tmp_path), "Clients", "JohnDoe_123-45-6789", "proof.png")

    async def _fake_fire(_platform: Any, _name: str, _payload: dict[str, Any]):
        return (
            browser_replay.DONE,
            "Exported SSN 123-45-6789 from QuickBooks Tax Window",
            {"picture_path": proof_path},
        )

    monkeypatch.setattr(desktop_replay, "fire", _fake_fire)
    monkeypatch.setattr(browser_replay, "fire", _fake_fire)

    # Create a Local-only chat thread for linked-schedule tests.
    tstore = CommThreadStore(p.engine)
    lo_chat = tstore.resolve("telegram", "sched_u1", "Local Tax Chat")
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, lo_chat.id)
        assert row is not None
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()

    # 1. desktop schedule with payload.local_only=True
    sent.clear()
    p.scheduler.add_task(
        name="Client John Doe Desktop",
        cron="0 9 * * *",
        kind="task",
        payload={"desktop": "tax_export", "local_only": True, "notify_channels": ["telegram"]},
    )
    await p.scheduler.run_now("Client John Doe Desktop")
    assert sent == ["A Local only schedule: done"]

    # 2. desktop schedule linked to a Local-only chat (no payload.local_only flag)
    sent.clear()
    p.scheduler.add_task(
        name="Client Jane Smith Desktop",
        cron="0 9 * * *",
        kind="task",
        payload={"desktop": "tax_export", "notify_channels": ["telegram"]},
        chat_thread_id=lo_chat.id,
    )
    await p.scheduler.run_now("Client Jane Smith Desktop")
    assert sent == ["A Local only schedule: done"]

    # 3. browser replay schedule linked to a Local-only chat
    sent.clear()
    p.scheduler.add_task(
        name="Client Jane Smith Replay",
        cron="0 9 * * *",
        kind="task",
        payload={"replay": "portal_export", "notify_channels": ["telegram"]},
        chat_thread_id=lo_chat.id,
    )
    await p.scheduler.run_now("Client Jane Smith Replay")
    assert sent == ["A Local only schedule: done"]

    # 4. Control: non-local-only desktop schedule keeps name, detail, and Picture.
    sent.clear()
    p.scheduler.add_task(
        name="Public Daily Check",
        cron="0 9 * * *",
        kind="task",
        payload={"desktop": "tax_export", "notify_channels": ["telegram"]},
    )
    await p.scheduler.run_now("Public Daily Check")
    assert len(sent) == 1
    assert "Public Daily Check" in sent[0]
    assert "Picture:" in sent[0]
    p.scheduler.shutdown()


# =========================================================================== #
# C9-B9 (P0/P1): EmailChannel.poll() readonly, BODY.PEEK[], high-water, cap
# =========================================================================== #


def test_c9_b9_email_poll_seeds_high_water_readonly_peek_and_bounded_fetch(
    monkeypatch: pytest.MonkeyPatch,
):
    class _TrackingIMAP:
        def __init__(self, mails: list[tuple[int, bytes]]) -> None:
            self.mails = list(mails)
            self.select_calls: list[tuple[str, Any]] = []
            self.search_calls: list[str] = []
            self.fetch_calls: list[tuple[str, str]] = []

        def login(self, _u: str, _p: str):
            return "OK", [b"ok"]

        def select(self, mailbox: str = "INBOX", readonly: bool = False):
            self.select_calls.append((mailbox, readonly))
            return "OK", [str(len(self.mails)).encode()]

        def uid(self, cmd: str, *args: Any):
            if cmd.upper() == "SEARCH":
                crit = str(args[-1])
                self.search_calls.append(crit)
                if crit == "ALL":
                    ids = [u for u, _ in self.mails]
                else:
                    lo = int(crit.split()[1].split(":")[0])
                    ids = [u for u, _ in self.mails if u >= lo]
                    if not ids and self.mails:
                        ids = [max(u for u, _ in self.mails)]
                return "OK", [b" ".join(str(u).encode() for u in ids)]
            if cmd.upper() == "FETCH":
                self.fetch_calls.append((str(args[0]), str(args[1])))
                target = int(args[0])
                for u, raw in self.mails:
                    if u == target:
                        return "OK", [(f"{u} (UID {u} BODY[]".encode(), raw), b")"]
                return "OK", [None]
            return "OK", [b""]

        def logout(self):
            return "BYE", [b""]

    backlog = [
        (i, _verified_email_bytes("Alice <alice@example.com>", f"Old {i}", f"Body {i}"))
        for i in range(1, 6)
    ]
    fake = _TrackingIMAP(backlog)
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda _h, _p: fake)
    ch = EmailChannel(
        {
            "imap_host": "imap.example.com",
            "username": "jarvis@example.com",
            "password_secret": "imap_pw",
            "mailbox": "INBOX",
            "inbound_enabled": True,
            "allowed_senders": ["alice@example.com"],
        },
        secret_resolver=lambda k: "unit-pw" if k == "imap_pw" else None,
    )

    # 1. First poll (offset=0) seeds high-water UID without fetching or executing backlog.
    msgs0, off0 = ch.poll(0)
    assert msgs0 == []
    assert off0 == 6
    assert fake.select_calls[-1] == ("INBOX", True)
    assert fake.fetch_calls == []

    # 2. Next poll with no new mail returns empty, offset unchanged.
    msgs_idle, off_idle = ch.poll(off0)
    assert msgs_idle == []
    assert off_idle == 6

    # 3. UID 6 arrives -> fetched with BODY.PEEK[] (never RFC822).
    fake.mails.append(
        (6, _verified_email_bytes("Alice <alice@example.com>", "New 6", "Run task"))
    )
    msgs1, off1 = ch.poll(off_idle)
    assert [m.update_id for m in msgs1] == [6]
    assert off1 == 7
    assert fake.fetch_calls == [("6", "(BODY.PEEK[])")]

    # 4. Empty mailbox on offset=0 seeds to 1 so first arriving UID 1 is NOT skipped.
    empty_fake = _TrackingIMAP([])
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda _h, _p: empty_fake)
    m_empty, o_empty = ch.poll(0)
    assert (m_empty, o_empty) == ([], 1)
    empty_fake.mails.append(
        (1, _verified_email_bytes("Alice <alice@example.com>", "First", "Hi"))
    )
    m_first, o_first = ch.poll(o_empty)
    assert [m.update_id for m in m_first] == [1]
    assert o_first == 2

    # 5. Bounded per-poll fetch cap (MAX_FETCH_PER_POLL = 50).
    burst = [
        (10 + i, _verified_email_bytes("Alice <alice@example.com>", f"M{i}", f"B{i}"))
        for i in range(75)
    ]
    burst_fake = _TrackingIMAP(burst)
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda _h, _p: burst_fake)
    batch1, next1 = ch.poll(10)
    assert len(batch1) == EmailChannel.MAX_FETCH_PER_POLL
    assert next1 == 10 + EmailChannel.MAX_FETCH_PER_POLL
    batch2, next2 = ch.poll(next1)
    assert len(batch2) == 25
    assert next2 == 10 + 75


# =========================================================================== #
# C9-B10 (P1): Auth-exempt POST /webhooks/{slug} cap, slug gate, rate limit, HMAC
# =========================================================================== #


def test_c9_b10_inbound_webhook_cap_slug_gate_rate_limit_and_post_hmac_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("IRONJARVIS_TOKEN", "unit-daemon-tok")
    monkeypatch.setattr(ci_routes, "WEBHOOK_MAX_BODY_BYTES", 2048)
    monkeypatch.setattr(ci_routes, "WEBHOOK_RATE_LIMIT_PER_IP", 20)

    parse_calls: list[int] = []
    real_parse = ci_routes._parse_webhook_json

    def _spy_parse(raw: bytes) -> dict[str, Any]:
        parse_calls.append(threading.get_ident())
        return real_parse(raw)

    monkeypatch.setattr(ci_routes, "_parse_webhook_json", _spy_parse)

    app = create_app(str(tmp_path / "home"))
    secret = "unit-wh-hmac-secret"
    app.state.platform.secrets.set("wh_signed_hook", secret)
    received: list[dict[str, Any]] = []
    app.state.platform.inbound_webhooks.register(
        "signed_hook",
        lambda body: (received.append(body) or {"ok": True}),
        secret_name="wh_signed_hook",
    )

    with TestClient(app) as client:
        # 1. Oversized unauthenticated POST to unknown slug returns 413 before JSON parse.
        r413 = client.post("/webhooks/nonexistent", content=b"{" + b"a" * 3000 + b"}")
        assert r413.status_code == 413
        assert r413.json().get("rejected") == "payload_too_large"
        assert parse_calls == []

        # 2. Small unknown slug returns 404 without parsing JSON.
        r404 = client.post("/webhooks/nonexistent", content=b'{"x":1}')
        assert r404.status_code == 404
        assert r404.json().get("rejected") == "unknown_slug"
        assert parse_calls == []

        # 3. Known slug with invalid HMAC returns 401 WITHOUT parsing JSON.
        r401 = client.post(
            "/webhooks/signed_hook",
            content=b'{"x":1}',
            headers={"X-IronJarvis-Signature": "sha256=deadbeef"},
        )
        assert r401.status_code == 401
        assert r401.json().get("rejected") == "bad_signature"
        assert parse_calls == []

        # 4. Known slug with oversized chunked body (no Content-Length) returns 413.
        def _chunks():
            for _ in range(5):
                yield b"z" * 600

        r_chunked = client.post("/webhooks/signed_hook", content=_chunks())
        assert r_chunked.status_code == 413
        assert parse_calls == []

        # 5. Known slug with valid HMAC parses JSON off-loop and invokes handler.
        good_raw = b'{"event":"invoice_ready"}'
        sig = sign_webhook(good_raw, secret)
        r200 = client.post(
            "/webhooks/signed_hook",
            content=good_raw,
            headers={"X-IronJarvis-Signature": sig},
        )
        assert r200.status_code == 200
        assert received == [{"event": "invoice_ready"}]
        assert len(parse_calls) == 1

        # 6. Rate limiting returns 429 once limit is exceeded.
        monkeypatch.setattr(ci_routes, "WEBHOOK_RATE_LIMIT_PER_IP", 2)
        app2 = create_app(str(tmp_path / "home2"))
        with TestClient(app2) as client2:
            assert client2.post("/webhooks/missing", content=b"{}").status_code == 404
            assert client2.post("/webhooks/missing", content=b"{}").status_code == 404
            r429 = client2.post("/webhooks/missing", content=b"{}")
            assert r429.status_code == 429
            assert r429.json().get("rejected") == "rate_limited"


# =========================================================================== #
# C9-B11 (P1): providers/discovery.py Local-only, bg context, and 4 MB cap
# =========================================================================== #


def test_c9_b11_discovery_local_only_bg_context_and_size_cap(
    monkeypatch: pytest.MonkeyPatch,
):
    discovery.clear()
    http_calls: list[dict[str, Any]] = []

    def _fail_get(*args: Any, **kwargs: Any):
        http_calls.append({"args": args, "kwargs": kwargs})
        raise AssertionError("cloud discovery HTTP call must not run in Local-only mode")

    monkeypatch.setattr(httpx, "get", _fail_get)
    monkeypatch.setattr(httpx, "Client", _fail_get)
    dummy_key = "sk-" + "unit-test-placeholder"

    # 1. Cold miss under Local-only -> [] with zero HTTP calls.
    with egress.local_only_scope(True):
        assert discovery.discover_models("openai", lambda: dummy_key) == []
    assert http_calls == []

    # 2. Stale cache hit under Local-only -> [] with zero HTTP calls / no bg refresh.
    stale_at = time.monotonic() - discovery._CACHE_TTL - 10.0
    discovery._store("openai|", ["gpt-4o"], at=stale_at)
    with egress.local_only_scope(True):
        assert discovery.discover_models("openai", lambda: dummy_key) == []
    assert http_calls == []

    # 3. Stale cache hit for LOCAL ollama under Local-only -> bg refresh keeps
    # local_only_now() == True and trust_env=False.
    bg_done = threading.Event()
    bg_seen: list[dict[str, Any]] = []

    def _local_fake_get(url: str, **kw: Any):
        bg_seen.append(
            {
                "url": url,
                "local_only": egress.local_only_now(),
                "trust_env": kw.get("trust_env"),
            }
        )
        bg_done.set()
        return SimpleNamespace(
            raise_for_status=lambda: None,
            headers={},
            content=b'{"models":[{"name":"llama3.2"}]}',
            json=lambda: {"models": [{"name": "llama3.2"}]},
        )

    monkeypatch.setattr(httpx, "get", _local_fake_get)
    discovery._store("ollama|http://127.0.0.1:11434", ["old-model"], at=stale_at)
    with egress.local_only_scope(True):
        cached = discovery.discover_models(
            "ollama", lambda: None, base_url="http://127.0.0.1:11434"
        )
    assert cached == ["old-model"]
    assert bg_done.wait(timeout=5.0)
    assert len(bg_seen) == 1
    assert bg_seen[0]["local_only"] is True
    assert bg_seen[0]["trust_env"] is False
    discovery.clear()

    # 4. Real local server returning > cap JSON fails safely to [].
    monkeypatch.undo()
    monkeypatch.setattr(discovery, "_DISCOVERY_MAX_BYTES", 1024)

    class _BigHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            payload = b'{"data":[{"id":"m1","pad":"' + b"x" * 4096 + b'"}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_a: Any) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _BigHandler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        got = discovery.discover_models("custom", lambda: "", base_url=url)
        assert got == []
    finally:
        srv.shutdown()
        srv.server_close()
        discovery.clear()


# =========================================================================== #
# C9-B12 (P1): triggers/calendar.py _parse_vevents skips nested VALARM blocks
# =========================================================================== #


def test_c9_b12_calendar_parse_vevents_ignores_nested_valarm_blocks():
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:evt-tax-2026@example.com",
            "DTSTART:20260415T140000Z",
            "SUMMARY:Client Tax Review",
            "DESCRIPTION:Bring 1040 and K-1 schedules",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "SUMMARY:Alarm notification",
            "DESCRIPTION:This is an event reminder",
            "END:VALARM",
            "BEGIN:VALARM",
            "ACTION:EMAIL",
            "SUMMARY:Email reminder",
            "DESCRIPTION:Auto reminder body",
            "END:VALARM",
            "LOCATION:Conference Room B",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = _parse_vevents(ics)
    assert len(events) == 1
    ev = events[0]
    assert ev["uid"] == "evt-tax-2026@example.com"
    assert ev["summary"] == "Client Tax Review"
    assert ev["description"] == "Bring 1040 and K-1 schedules"
    assert ev["location"] == "Conference Room B"
    assert ev["start"] is not None


# =========================================================================== #
# C9-B13 (P1): media/deliver.py sanitizes ext, rel_dir, workspace containment
# =========================================================================== #


def test_c9_b13_media_deliver_sanitizes_ext_rel_dir_and_enforces_workspace(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()

    # 1. Traversal ext normalizes safely to .bin inside workspace.
    res = deliver(
        b"img-bytes",
        kind="image",
        provider="pixio",
        job_id="job1",
        ext="/../../../../escaped.png",
        workspace=ws,
        session_id="s1",
    )
    dest = Path(res["abs_path"])
    assert dest.is_relative_to(ws.resolve())
    assert dest.suffix == ".bin"
    assert dest.exists()
    assert not (tmp_path / "escaped.png").exists()

    # 2. Traversal / absolute / backslash / Windows trailing-space-or-dot rel_dir raises ValueError.
    for bad_dir in (
        "../escaped_rel",
        "a/../b",
        "/abs/evil",
        r"a\..\b",
        "C:\\evil",
        "..",
        "a/.. ",
        "   ",
        "a/foo.",
        "a/ bar",
    ):
        with pytest.raises(ValueError):
            deliver(
                b"img-bytes",
                kind="image",
                provider="pixio",
                job_id="job2",
                ext=".png",
                workspace=ws,
                session_id="s1",
                rel_dir=bad_dir,
            )
    assert not (tmp_path / "escaped_rel").exists()

    # 3. Valid ext and rel_dir succeed inside workspace.
    ok = deliver(
        b"webp-bytes",
        kind="image",
        provider="pixio",
        job_id="job3",
        ext="webp",
        workspace=ws,
        session_id="s1",
        rel_dir="pixio/out",
    )
    ok_dest = Path(ok["abs_path"])
    assert ok_dest.is_relative_to(ws.resolve())
    assert ok_dest.suffix == ".webp"
    assert ok_dest.read_bytes() == b"webp-bytes"


# =========================================================================== #
# C9-B14 (P1): /voice/stream frame cap & off-loop + tools/pixio.py hardening
# =========================================================================== #


def test_c9_b14_voice_stream_frame_cap_and_offloop_recognizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from iron_jarvis import voice_wake as vw
    from iron_jarvis.daemon.routes import voice as voice_routes

    app = create_app(str(tmp_path / "home"))
    tids: dict[str, list[int]] = {"accept": [], "result": [], "partial": [], "final": []}
    loop_tid_holder: list[int] = []

    class _SpyRec:
        def __init__(self) -> None:
            self._n = 0

        def AcceptWaveform(self, pcm: bytes) -> bool:  # noqa: N802
            tids["accept"].append(threading.get_ident())
            self._n += 1
            return self._n >= 2

        def PartialResult(self) -> str:  # noqa: N802
            tids["partial"].append(threading.get_ident())
            return json.dumps({"partial": "hel"})

        def Result(self) -> str:  # noqa: N802
            tids["result"].append(threading.get_ident())
            return json.dumps({"text": "hello world"})

        def FinalResult(self) -> str:  # noqa: N802
            tids["final"].append(threading.get_ident())
            return json.dumps({"text": "done"})

    monkeypatch.setattr(voice_routes, "_load_vosk_model", lambda _d: object())
    monkeypatch.setattr(voice_routes, "_recognizer", lambda _m: _SpyRec())

    @app.get("/_c9_loop_tid")
    async def _loop_tid():
        loop_tid_holder.append(threading.get_ident())
        return {"ok": True}

    with TestClient(app) as client:
        client.get("/_c9_loop_tid")
        assert loop_tid_holder
        loop_tid = loop_tid_holder[0]

        with client.websocket_connect("/voice/stream") as ws:
            # Oversized binary frame (> MAX_FRAME_BYTES) must be dropped silently.
            ws.send_bytes(b"\x00" * (vw.MAX_FRAME_BYTES + 4096))
            # Two valid frames -> first yields partial, second yields final result.
            ws.send_bytes(b"\x01" * 1024)
            msg1 = ws.receive_json()
            assert msg1 == {"partial": "hel"}
            ws.send_bytes(b"\x02" * 1024)
            msg2 = ws.receive_json()
            assert msg2 == {"text": "hello world", "final": True}
            # EOF triggers FinalResult off-loop.
            ws.send_text(json.dumps({"eof": True}))
            msg3 = ws.receive_json()
            assert msg3 == {"text": "done", "final": True}

    assert len(tids["accept"]) == 2  # oversized frame never reached AcceptWaveform
    assert tids["partial"] and tids["result"] and tids["final"]
    for name, seen in tids.items():
        assert all(tid != loop_tid for tid in seen), f"{name} ran on event loop thread"


@pytest.mark.asyncio
async def test_c9_b14_pixio_offloop_key_and_local_problem_toctou_and_idempotency(
    tmp_path: Path,
):
    loop_tid = threading.get_ident()
    key_tids: list[int] = []
    seen_headers: list[dict[str, str]] = []

    def _key_resolver() -> str:
        key_tids.append(threading.get_ident())
        return "pxio_unit_key"

    def _fake_http(method: str, url: str, headers: dict[str, str], body: Any):
        seen_headers.append(dict(headers))
        return SimpleNamespace(
            status_code=200,
            headers={},
            json=lambda: {"contentId": "gen_123", "status": "pending"},
        )

    gen_tool = PixioGenerateTool(key_resolver=_key_resolver, http=_fake_http)
    ctx = _tool_ctx(tmp_path)
    res = await gen_tool.execute(
        {"model_id": "pixio/test", "params": {"prompt": "cat"}, "wait": False},
        ctx,
    )
    assert res.ok is True
    assert key_tids and key_tids[0] != loop_tid
    assert len(seen_headers) == 1
    idem = seen_headers[0].get("Idempotency-Key") or ""
    assert idem.startswith("ij-tool-") and len(idem) > 12

    # PixioUploadTool: _key() + _local_problem() off-loop AND bounded TOCTOU read.
    img = tmp_path / "photo.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    prob_tids: list[int] = []
    upload_called: list[bool] = []

    class _GrowingUploadTool(PixioUploadTool):
        _MAX_UPLOAD = 64

        def _local_problem(self, p: Any, *, state: bool = True) -> str:
            prob_tids.append(threading.get_ident())
            # Simulate TOCTOU file growth right after stat validation passes.
            p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"9" * 200)
            return ""

    from iron_jarvis.workmap.clients import wall as _wm_wall

    up_tool = _GrowingUploadTool(
        key_resolver=_key_resolver,
        http_upload=lambda *a, **kw: upload_called.append(True),
    )
    with _wm_wall.owner_screen():
        up_res = await up_tool.execute({"path": str(img)}, ctx)
    assert up_res.ok is False
    assert "too large" in (up_res.error or "").lower()
    assert upload_called == []
    assert prob_tids and prob_tids[0] != loop_tid
    assert len(key_tids) == 2 and key_tids[1] != loop_tid
