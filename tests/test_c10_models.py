"""Cycle 10 Track 10B regression tests (C10-B1 .. C10-B15).

Covers:
- C10-B1  (P0): .docx/.pptx customXml attrs, XML comments, ZIP comments, embedded FlateDecode PDFs
- C10-B2  (P0): PDF XFA XML attrs, XML entities, and /JavaScript /JS streams
- C10-B3  (P0): /creative/publish & /creative/file-by-path & /creative/thumb symlink + UNC guard
- C10-B4  (P0): /documents/save-copy & /documents/redact/apply allowlist + protected filename + off-loop
- C10-B5  (P1): /comm/slack/events/{name} 1 MB streaming cap, rate limit, NaN ts, malformed JSON
- C10-B6  (P1): GET /documents/read honors ocr_enabled, ocr_max_pages, cache, and off-loop fs_read_ok
- C10-B7  (P1): POST /triggers/calendar arms on fresh setup; DELETE / CredentialStore re-arms calendar
- C10-B8  (P1): triggers/calendar.py ignores RFC 5545 STATUS:CANCELLED (standalone + recurring override)
- C10-B9  (P1): OllamaAdapter 404 model-not-found does not poison _NO_NATIVE_CHAT_ENDPOINTS; cut tool calls
- C10-B10 (P1): ModelRouter._enforce_capabilities_local never swaps Local-only vision to blind models
- C10-B11 (P1): AnthropicFleetAdapter.stream() never executes truncated tool call when stop_reason omitted
- C10-B12 (P1): fleet/probes.py MAX_PROBE_BYTES blocks gzip/deflate decompression bombs
- C10-B13 (P1): peers/model_relay.py clean_body() blocks nested multimodal SSRF URL/URI shapes
- C10-B14 (P1): Pixio generation_id validation/encoding & /comm/telegram/detect-chat token validation
- C10-B15 (P2): voice.transcribe_clip pre-limit base64 check/off-loop + safe lxml parser in readers/block_edit
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import io
import json
import os
import threading
import time
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_flatedecode_pdf_bytes(text: str) -> bytes:
    """Build a minimal valid PDF whose page content stream is FlateDecode-compressed."""
    import pikepdf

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
    raw_ops = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET\n".encode("latin-1")
    page["/Contents"] = pdf.make_stream(raw_ops)
    pdf.pages.append(pikepdf.Page(page))
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True, stream_decode_level=pikepdf.StreamDecodeLevel.none)
    data = buf.getvalue()
    # Ensure the page text is genuinely compressed on disk (not raw plaintext).
    assert text.encode("latin-1") not in data
    return data


def _zip_add_or_replace(
    src: Path,
    dst: Path,
    *,
    extra_parts: dict[str, bytes] | None = None,
    archive_comment: bytes = b"",
    member_comments: dict[str, bytes] | None = None,
    xml_inject_comment: dict[str, bytes] | None = None,
) -> Path:
    extra_parts = extra_parts or {}
    member_comments = member_comments or {}
    xml_inject_comment = xml_inject_comment or {}
    with zipfile.ZipFile(str(src), "r") as zin, zipfile.ZipFile(str(dst), "w") as zout:
        zout.comment = archive_comment
        seen: set[str] = set()
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename in extra_parts:
                data = extra_parts[info.filename]
            if info.filename in xml_inject_comment:
                data = data.replace(b"?>", b"?>" + xml_inject_comment[info.filename], 1)
            copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            copy.compress_type = info.compress_type
            copy.comment = member_comments.get(info.filename, info.comment)
            zout.writestr(copy, data)
            seen.add(info.filename)
        for name, data in extra_parts.items():
            if name in seen:
                continue
            copy = zipfile.ZipInfo(name)
            copy.compress_type = zipfile.ZIP_DEFLATED
            copy.comment = member_comments.get(name, b"")
            zout.writestr(copy, data)
    return dst


# ---------------------------------------------------------------------------
# C10-B1 (P0): .docx/.pptx customXml attrs, XML comments, ZIP comments, embedded PDFs
# ---------------------------------------------------------------------------


def test_c10_b1_docx_and_pptx_customxml_comments_zip_comments_and_embedded_pdf(tmp_path: Path):
    docx = pytest.importorskip("docx")
    pptx = pytest.importorskip("pptx")
    from iron_jarvis.documents.redact import redact_file, scan_document

    # 1. Build .docx with customXml attrs, XML comments (inside + sibling), and ZIP comments.
    base_docx = tmp_path / "base.docx"
    d = docx.Document()
    d.add_paragraph("Body SSN: 111-22-3333")
    d.save(str(base_docx))

    custom_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<TaxPacket xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        b'<Client ssn="222-33-4444" taxpayer="Alice Vance"/>'
        b"<SplitSsn>714-22-<!-- x -->3333</SplitSsn>"
        b"<!-- Internal review note for SSN 333-44-5555 -->"
        b"</TaxPacket>"
    )
    crafted_docx = _zip_add_or_replace(
        base_docx,
        tmp_path / "crafted.docx",
        extra_parts={"customXml/item1.xml": custom_xml},
        archive_comment=b"Archive client SSN 444-55-6666",
        member_comments={"word/document.xml": b"Member note SSN 555-66-7777"},
        xml_inject_comment={"word/document.xml": b"<!-- Sibling comment 712-34-5678 -->"},
    )

    found_vals = {f["value"] for f in scan_document(crafted_docx, extra_terms=["Alice Vance"])}
    for expected in (
        "111-22-3333",
        "222-33-4444",
        "333-44-5555",
        "444-55-6666",
        "555-66-7777",
        "712-34-5678",
        "714-22-3333",
        "Alice Vance",
    ):
        assert expected in found_vals, f"scan_document missed {expected} in .docx: {found_vals}"

    redacted_docx = tmp_path / "crafted.redacted.docx"
    counts, _note = redact_file(
        crafted_docx,
        redacted_docx,
        only_terms=[
            "111-22-3333",
            "222-33-4444",
            "333-44-5555",
            "444-55-6666",
            "555-66-7777",
            "712-34-5678",
            "714-22-3333",
            "Alice Vance",
        ],
    )
    assert sum(counts.values()) >= 8
    assert redacted_docx.is_file()
    with zipfile.ZipFile(str(redacted_docx), "r") as zf:
        assert b"444-55-6666" not in zf.comment
        for info in zf.infolist():
            assert b"555-66-7777" not in info.comment
            raw = zf.read(info)
            for secret in (
                b"111-22-3333",
                b"222-33-4444",
                b"333-44-5555",
                b"712-34-5678",
                b"714-22-",
                b"Alice Vance",
            ):
                assert secret not in raw

    # 2. Build .pptx with customXml attr, XML comment, and ZIP comment.
    base_pptx = tmp_path / "base.pptx"
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    tb = slide.shapes.add_textbox(pptx.util.Inches(1), pptx.util.Inches(1), pptx.util.Inches(5), pptx.util.Inches(1))
    tb.text = "Slide SSN: 111-22-3333"
    prs.save(str(base_pptx))

    crafted_pptx = _zip_add_or_replace(
        base_pptx,
        tmp_path / "crafted.pptx",
        extra_parts={"customXml/item1.xml": custom_xml},
        archive_comment=b"Deck archive SSN 444-55-6666",
        member_comments={"ppt/slides/slide1.xml": b"Slide member SSN 555-66-7777"},
    )
    pptx_vals = {f["value"] for f in scan_document(crafted_pptx, extra_terms=["Alice Vance"])}
    assert {"111-22-3333", "222-33-4444", "333-44-5555", "444-55-6666", "555-66-7777", "Alice Vance"} <= pptx_vals

    redacted_pptx = tmp_path / "crafted.redacted.pptx"
    redact_file(
        crafted_pptx,
        redacted_pptx,
        only_terms=["111-22-3333", "222-33-4444", "333-44-5555", "444-55-6666", "555-66-7777", "Alice Vance"],
    )
    with zipfile.ZipFile(str(redacted_pptx), "r") as zf:
        assert b"444-55-6666" not in zf.comment
        for info in zf.infolist():
            assert b"555-66-7777" not in info.comment
            raw = zf.read(info)
            assert b"222-33-4444" not in raw
            assert b"Alice Vance" not in raw
            assert b"333-44-5555" not in raw

    # 3. Embedded FlateDecode PDF inside .docx and .pptx MUST be detected AND fail closed.
    emb_pdf = _make_flatedecode_pdf_bytes("Embedded Tax SSN 777-88-9999")
    docx_emb = _zip_add_or_replace(
        base_docx,
        tmp_path / "with_emb_pdf.docx",
        extra_parts={"word/embeddings/schedule.pdf": emb_pdf},
    )
    assert "777-88-9999" in {f["value"] for f in scan_document(docx_emb)}
    out_emb = tmp_path / "with_emb_pdf.redacted.docx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(docx_emb, out_emb, only_terms=["111-22-3333", "777-88-9999"])
    assert not out_emb.exists()

    pptx_emb = _zip_add_or_replace(
        base_pptx,
        tmp_path / "with_emb_pdf.pptx",
        extra_parts={"ppt/embeddings/schedule.pdf": emb_pdf},
    )
    assert "777-88-9999" in {f["value"] for f in scan_document(pptx_emb)}
    out_pptx_emb = tmp_path / "with_emb_pdf.redacted.pptx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(pptx_emb, out_pptx_emb, only_terms=["111-22-3333", "777-88-9999"])
    assert not out_pptx_emb.exists()


# ---------------------------------------------------------------------------
# C10-B2 (P0): PDF XFA XML attributes, XML entities, and /JavaScript /JS streams
# ---------------------------------------------------------------------------


def test_c10_b2_pdf_xfa_attrs_entities_and_js_streams(tmp_path: Path):
    pikepdf = pytest.importorskip("pikepdf")
    from iron_jarvis.documents import pdf_redact
    from iron_jarvis.documents.redact import redact_file, scan_document

    src = tmp_path / "xfa_and_js.pdf"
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
    page["/Contents"] = pdf.make_stream(b"BT /F1 12 Tf 72 720 Td (Visible SSN 999-88-7777) Tj ET\n")
    # Page-level /AA /O inline /JavaScript action with /JS stream (pikepdf.Page unwrap test).
    page["/AA"] = pikepdf.Dictionary(
        O=pikepdf.Dictionary(
            S=pikepdf.Name("/JavaScript"),
            JS=pdf.make_stream(b'var ssn = "734-55-4444"; var alt = "666-55-4444";'),
        )
    )
    pdf.pages.append(pikepdf.Page(page))

    xfa_xml = (
        b'<xfa:datasets xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/">'
        b"<xfa:data><form>"
        b'<Taxpayer ssn="111-22-3333"/>'
        b"<AltSsn>&#49;23-45-6789</AltSsn>"
        b"<SplitSsn>714-22-<!-- x -->3333</SplitSsn>"
        b"<Firm>Smith &amp; Sons LLP</Firm>"
        b"</form></xfa:data></xfa:datasets>"
    )
    pdf.Root["/AcroForm"] = pdf.make_indirect(
        pikepdf.Dictionary(
            Fields=pikepdf.Array([]),
            XFA=pdf.make_stream(xfa_xml),
        )
    )
    js_stream = pdf.make_stream(b'app.alert("Client SSN 555-66-7777");')
    pdf.Root["/OpenAction"] = pikepdf.Dictionary(
        S=pikepdf.Name("/JavaScript"),
        JS=js_stream,
    )
    # Also test UTF-16-BOM /JS stream under /Names/JavaScript
    named_js_stream = pdf.make_stream(
        b"\xfe\xff" + 'var id = "712-34-5678";'.encode("utf-16-be")
    )
    pdf.Root["/Names"] = pikepdf.Dictionary(
        JavaScript=pikepdf.Dictionary(
            Names=pikepdf.Array([
                pikepdf.String("init"),
                pikepdf.Dictionary(S=pikepdf.Name("/JavaScript"), JS=named_js_stream),
            ])
        )
    )
    pdf.save(str(src))

    all_hidden = (
        "111-22-3333",
        "123-45-6789",
        "714-22-3333",
        "Smith & Sons LLP",
        "555-66-7777",
        "712-34-5678",
        "734-55-4444",
        "666-55-4444",
    )

    # 1. scan_document() MUST discover XFA attr, entities, comment-split XFA, and all /JS streams.
    found = {
        f["value"]
        for f in scan_document(src, extra_terms=["Smith & Sons LLP", "666-55-4444"])
    }
    for target in ("999-88-7777", *all_hidden):
        assert target in found, f"scan_document missed {target}: {found}"

    # 2. pdf_redact.redact_pdf() MUST refuse in-place (UnsupportedPdf) with no output left.
    for idx, target in enumerate(all_hidden):
        out = tmp_path / f"inplace_{idx}.pdf"
        with pytest.raises(pdf_redact.UnsupportedPdf):
            pdf_redact.redact_pdf(src, out, values=[target])
        assert not out.exists()

    # 3. _verify() MUST fail closed on a PDF that still carries XFA attr/entity/split or /JS stream PII.
    for idx, target in enumerate(all_hidden):
        copy_pdf = tmp_path / f"verify_{idx}.pdf"
        copy_pdf.write_bytes(src.read_bytes())
        with pytest.raises(pdf_redact.RedactionUnverified):
            pdf_redact._verify(copy_pdf, [target])
        assert not copy_pdf.exists()

    # 4. redact_file() MUST never certify in-place "verified gone" over surviving XFA/JS targets.
    out_full = tmp_path / "full.redacted.pdf"
    _counts, note = redact_file(
        src,
        out_full,
        only_terms=["999-88-7777", *all_hidden],
    )
    assert "verified gone" not in note
    with pikepdf.Pdf.open(str(out_full)) as check_pdf:
        joined = "\n".join(pdf_redact._every_string_in(check_pdf))
        for target in ("999-88-7777", *all_hidden):
            assert target.lower() not in joined.lower()


# ---------------------------------------------------------------------------
# C10-B3 (P0): /creative/publish & /creative/file-by-path symlink + UNC guard
# ---------------------------------------------------------------------------


def test_c10_b3_creative_publish_and_file_by_path_block_symlinks_and_unc(
    tmp_path: Path, monkeypatch
):
    from iron_jarvis.tools import pixio as pixio_tools

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    monkeypatch.setenv("PIXIO_API_KEY", "test-pixio-key-local")

    uploads: list[tuple[Any, ...]] = []

    def fake_publish(key, **kw):
        uploads.append((key, kw))
        return "https://cdn.example.com/public/ok.png"

    monkeypatch.setattr(pixio_tools, "pixio_publish", fake_publish)

    secret_pdf = tmp_path / "client_tax_return.pdf"
    secret_pdf.write_bytes(b"%PDF-1.4\nCLIENT SSN 123-45-6789 CONFIDENTIAL\n")
    link_png = tmp_path / "innocent_cover.png"
    try:
        os.symlink(secret_pdf, link_png)
    except OSError:
        pytest.skip("os.symlink not permitted in this environment")

    # Symlink to non-media file MUST be refused (415) on publish, ingest, file-by-path, and thumb.
    r_pub = client.post("/creative/publish", json={"path": str(link_png)})
    assert r_pub.status_code == 415, r_pub.text
    assert uploads == []

    r_ingest = client.post("/creative/ingest", json={"path": str(link_png)})
    assert r_ingest.status_code == 415, r_ingest.text

    r_file = client.get("/creative/file-by-path", params={"path": str(link_png)})
    assert r_file.status_code == 415, r_file.text

    r_thumb = client.get("/creative/thumb", params={"path": str(link_png)})
    assert r_thumb.status_code == 415, r_thumb.text

    # GET /creative/studio-media MUST omit symlinks pointing to non-media files.
    r_studio = client.get("/creative/studio-media", params={"path": str(tmp_path)})
    assert r_studio.status_code == 200, r_studio.text
    assert all(f["name"] != "innocent_cover.png" for f in r_studio.json()["files"])

    # UNC path MUST be blocked BEFORE Path.is_file() / Path.is_dir() is ever called.
    unc = r"\\evil.invalid\share\cover.png"
    unc_dir = r"\\evil.invalid\share"
    is_file_calls: list[str] = []
    is_dir_calls: list[str] = []
    real_is_file = Path.is_file
    real_is_dir = Path.is_dir

    def spy_is_file(self: Path) -> bool:
        s = str(self)
        if "evil.invalid" in s:
            is_file_calls.append(s)
        return real_is_file(self)

    def spy_is_dir(self: Path) -> bool:
        s = str(self)
        if "evil.invalid" in s:
            is_dir_calls.append(s)
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_file", spy_is_file)
    monkeypatch.setattr(Path, "is_dir", spy_is_dir)
    r_unc_pub = client.post("/creative/publish", json={"path": unc})
    assert r_unc_pub.status_code == 403, r_unc_pub.text
    r_unc_ingest = client.post("/creative/ingest", json={"path": unc})
    assert r_unc_ingest.status_code == 403, r_unc_ingest.text
    r_unc_file = client.get("/creative/file-by-path", params={"path": unc})
    assert r_unc_file.status_code == 403, r_unc_file.text
    r_unc_studio = client.get("/creative/studio-media", params={"path": unc_dir})
    assert r_unc_studio.status_code == 403, r_unc_studio.text
    assert is_file_calls == []
    assert is_dir_calls == []

    # Legitimate real PNG still publishes and ingests cleanly.
    real_png = tmp_path / "ok.png"
    real_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    r_ok = client.post("/creative/publish", json={"path": str(real_png)})
    assert r_ok.status_code == 200, r_ok.text
    assert len(uploads) == 1
    r_ing_ok = client.post("/creative/ingest", json={"path": str(real_png)})
    assert r_ing_ok.status_code == 200, r_ing_ok.text


# ---------------------------------------------------------------------------
# C10-B4 (P0): /documents/save-copy & /documents/redact/apply allowlist & protected names
# ---------------------------------------------------------------------------


def test_c10_b4_documents_save_copy_and_redact_apply_enforce_allowlist_and_protected_names(
    tmp_path: Path, monkeypatch
):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    src = allowed / "client.txt"
    src.write_text("Client SSN: 123-45-6789\n", encoding="utf-8")

    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
    client = TestClient(create_app(str(tmp_path / "home")))

    # 1. /documents/save-copy outside allowlist -> 403.
    r1 = client.post(
        "/documents/save-copy",
        json={"source": str(src), "dest_dir": str(outside), "name": "leak.txt"},
    )
    assert r1.status_code == 403, r1.text
    assert not (outside / "leak.txt").exists()

    # 2. /documents/save-copy with protected filename inside allowed dir -> 403.
    for bad_name in (".secrets.key", ".vault.key"):
        r2 = client.post(
            "/documents/save-copy",
            json={"source": str(src), "dest_dir": str(allowed), "name": bad_name},
        )
        assert r2.status_code == 403, r2.text
        assert not (allowed / bad_name).exists()

    # 3. /documents/redact/apply outside allowlist -> 403.
    r3 = client.post(
        "/documents/redact/apply",
        json={
            "path": str(src),
            "terms": ["123-45-6789"],
            "output_path": str(outside / "redacted.txt"),
        },
    )
    assert r3.status_code == 403, r3.text
    assert not (outside / "redacted.txt").exists()

    # 4. /documents/redact/apply to protected filename inside allowed dir -> 403.
    r4 = client.post(
        "/documents/redact/apply",
        json={
            "path": str(src),
            "terms": ["123-45-6789"],
            "output_path": str(allowed / ".secrets.key"),
        },
    )
    assert r4.status_code == 403, r4.text
    assert not (allowed / ".secrets.key").exists()

    # 5. UNC destinations refused with 403.
    r_unc1 = client.post(
        "/documents/save-copy",
        json={"source": str(src), "dest_dir": r"\\evil.invalid\share", "name": "a.txt"},
    )
    assert r_unc1.status_code == 403, r_unc1.text
    r_unc2 = client.post(
        "/documents/redact/apply",
        json={
            "path": str(src),
            "terms": ["123-45-6789"],
            "output_path": r"\\evil.invalid\share\out.txt",
        },
    )
    assert r_unc2.status_code == 403, r_unc2.text

    # 6. Allowed destination succeeds.
    r_ok = client.post(
        "/documents/redact/apply",
        json={
            "path": str(src),
            "terms": ["123-45-6789"],
            "output_path": str(allowed / "client.redacted.txt"),
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert (allowed / "client.redacted.txt").is_file()


# ---------------------------------------------------------------------------
# C10-B5 (P1): /comm/slack/events/{name} cap, rate limit, NaN ts, malformed JSON
# ---------------------------------------------------------------------------


def test_c10_b5_slack_events_streaming_cap_nan_ts_and_malformed_json(
    tmp_path: Path, monkeypatch
):
    from iron_jarvis.daemon.routes import comm as comm_routes

    signing = "c10-b5-test-signing-key-value"
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    add_r = client.post(
        "/comm/channels",
        json={
            "type": "slack",
            "name": "team",
            "config": {
                "token": "xoxb-test",
                "channel": "#general",
                "signing_secret": signing,
            },
        },
    )
    assert add_r.status_code == 200, add_r.text

    def sign(body: bytes, ts: str) -> dict[str, str]:
        sig = "v0=" + hmac.new(signing.encode(), f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
        return {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig}

    # 1. Unknown channel returns 404 before body read.
    r_ghost = client.post("/comm/slack/events/ghost", content=b"{}")
    assert r_ghost.status_code == 404

    # 2. >1 MB body rejected with 413 (both via Content-Length and streaming).
    oversized = b"x" * (comm_routes.SLACK_EVENTS_MAX_BODY_BYTES + 1024)
    now_ts = str(int(time.time()))
    r_big = client.post(
        "/comm/slack/events/team",
        content=oversized,
        headers=sign(oversized, now_ts),
    )
    assert r_big.status_code == 413

    # Also test chunked streaming cap (no Content-Length header) with a shrunk limit.
    monkeypatch.setattr(comm_routes, "SLACK_EVENTS_MAX_BODY_BYTES", 64)
    small_over = b'{"type":"url_verification","challenge":"' + (b"a" * 80) + b'"}'

    def _chunked_gen():
        yield small_over[:40]
        yield small_over[40:]

    r_big2 = client.post(
        "/comm/slack/events/team",
        content=_chunked_gen(),
        headers=sign(small_over, now_ts),
    )
    assert r_big2.status_code == 413
    monkeypatch.setattr(comm_routes, "SLACK_EVENTS_MAX_BODY_BYTES", 1024 * 1024)

    # 3. NaN / inf / -inf timestamps rejected with 403 even with valid HMAC!
    challenge_body = b'{"type":"url_verification","challenge":"replay-accepted"}'
    for bad_ts in ("NaN", "nan", "inf", "-inf", "Infinity"):
        r_nan = client.post(
            "/comm/slack/events/team",
            content=challenge_body,
            headers=sign(challenge_body, bad_ts),
        )
        assert r_nan.status_code == 403, f"ts={bad_ts!r} returned {r_nan.status_code}: {r_nan.text}"

    # 4. Signed malformed JSON and non-dict JSON return 400 (not 500).
    for raw_bad in (b"{not valid json", b"[1, 2, 3]"):
        r_mal = client.post(
            "/comm/slack/events/team",
            content=raw_bad,
            headers=sign(raw_bad, now_ts),
        )
        assert r_mal.status_code == 400, f"raw={raw_bad!r} returned {r_mal.status_code}"

    # 5. Validly signed url_verification still succeeds.
    r_ok = client.post(
        "/comm/slack/events/team",
        content=challenge_body,
        headers=sign(challenge_body, now_ts),
    )
    assert r_ok.status_code == 200 and r_ok.json()["challenge"] == "replay-accepted"

    # 6. Rate limiting rejects excess requests with 429.
    monkeypatch.setattr(comm_routes, "SLACK_EVENTS_RATE_LIMIT_PER_IP", 2)
    app2 = create_app(str(tmp_path / "home_rl"))
    c2 = TestClient(app2)
    assert c2.post("/comm/slack/events/ghost", content=b"{}").status_code == 404
    assert c2.post("/comm/slack/events/ghost", content=b"{}").status_code == 404
    assert c2.post("/comm/slack/events/ghost", content=b"{}").status_code == 429


# ---------------------------------------------------------------------------
# C10-B6 (P1): GET /documents/read honors ocr_enabled, ocr_max_pages, cache
# ---------------------------------------------------------------------------


def test_c10_b6_documents_read_honors_ocr_settings_and_cache(tmp_path: Path, monkeypatch):
    from fpdf import FPDF
    from PIL import Image

    from iron_jarvis.documents import ocr as _ocr
    from iron_jarvis.providers.adapters.base import LLMResponse
    from iron_jarvis.providers.router import RouteResult

    _ocr._CACHE_ROOTS.clear()
    # Disable local OS OCR so the test deterministically exercises the vision router path.
    monkeypatch.setattr(_ocr, "_try_local_ocr", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr(_ocr, "_local_ocr_page", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr(_ocr, "_local_ocr_available", lambda: False, raising=False)

    # Create a 2-page scanned PDF (image-only pages).
    img_path = tmp_path / "scan_page.png"
    Image.new("RGB", (400, 400), (245, 245, 245)).save(img_path)
    pdf_path = tmp_path / "scanned_two_pages.pdf"
    pdf = FPDF()
    for _ in range(2):
        pdf.add_page()
        pdf.image(str(img_path), x=10, y=10, w=180)
    pdf.output(str(pdf_path))

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    vision_calls = 0

    async def fake_complete(*, system, messages, tools, task_class=None, **kw):
        nonlocal vision_calls
        vision_calls += 1
        return RouteResult(
            LLMResponse(text=f"TRANSCRIBED-PAGE-{vision_calls}"), "openai", "gpt-4o"
        )

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    client = TestClient(app)

    # 1. ocr_enabled=False -> 0 vision calls.
    platform.config.ocr_enabled = False
    platform.config.ocr_max_pages = 1
    r_off = client.get("/documents/read", params={"path": str(pdf_path)})
    assert r_off.status_code == 200, r_off.text
    assert vision_calls == 0

    # 2. ocr_enabled=True, ocr_max_pages=1 -> 1 call on first read, 0 extra on second (cached).
    platform.config.ocr_enabled = True
    platform.config.ocr_max_pages = 1
    r1 = client.get("/documents/read", params={"path": str(pdf_path)})
    assert r1.status_code == 200, r1.text
    assert "TRANSCRIBED-PAGE-1" in r1.json()["text"]
    assert vision_calls == 1

    r2 = client.get("/documents/read", params={"path": str(pdf_path)})
    assert r2.status_code == 200, r2.text
    assert "TRANSCRIBED-PAGE-1" in r2.json()["text"]
    assert vision_calls == 1  # served from OCR cache!
    _ocr._CACHE_ROOTS.clear()


# ---------------------------------------------------------------------------
# C10-B7 (P1): POST /triggers/calendar arms on fresh setup & DELETE disarms
# ---------------------------------------------------------------------------


def test_c10_b7_calendar_trigger_fresh_setup_arms_and_delete_disarms(tmp_path: Path):
    app = create_app(str(tmp_path / "home"))
    observations: list[dict[str, bool]] = []

    with TestClient(app) as client:
        d = app.state.d
        orig_arm = d._live_rearm["calendar"]

        def spy_arm() -> None:
            cal_flag = bool(d.platform.config.calendar_trigger_enabled)
            has_sec = bool(d.platform.secrets.get("calendar_ics_url"))
            observations.append({
                "cal_enabled_flag": cal_flag,
                "has_ics_secret": has_sec,
                "poller_enabled": bool(cal_flag and has_sec),
            })
            orig_arm()

        d._live_rearm["calendar"] = spy_arm

        # 1. Fresh setup: enabled=True + ics_url in one POST.
        r = client.post(
            "/triggers/calendar",
            json={
                "enabled": True,
                "ics_url": "https://calendar.example.com/private/basic.ics",
                "lead_minutes": 10,
            },
        )
        assert r.status_code == 200, r.text
        cal_body = r.json()["triggers"]["calendar"]
        assert cal_body["enabled"] is True and cal_body["has_url"] is True
        # Flush the loop via a lightweight GET so call_soon_threadsafe callbacks have executed.
        assert client.get("/triggers").status_code == 200
        assert observations, "expected _arm_calendar to be invoked during fresh setup"
        assert observations[-1] == {
            "cal_enabled_flag": True,
            "has_ics_secret": True,
            "poller_enabled": True,
        }

        # 2. DELETE /triggers/calendar/url MUST re-arm and observe poller_enabled=False.
        before_del = len(observations)
        r_del = client.delete("/triggers/calendar/url")
        assert r_del.status_code == 200, r_del.text
        assert r_del.json()["removed"] is True
        assert client.get("/triggers").status_code == 200
        assert len(observations) > before_del
        assert observations[-1]["has_ics_secret"] is False
        assert observations[-1]["poller_enabled"] is False

        # 3. Storing calendar_ics_url directly via CredentialStore (chat card path) re-arms too.
        from iron_jarvis.daemon.routes.settings import credential_store

        before_card = len(observations)
        credential_store(d).store(
            "calendar_ics_url",
            "https://calendar.example.com/private/card.ics",
            actor="chat",
        )
        assert client.get("/triggers").status_code == 200
        assert len(observations) > before_card
        assert observations[-1]["has_ics_secret"] is True
        assert observations[-1]["poller_enabled"] is True


# ---------------------------------------------------------------------------
# C10-B8 (P1): triggers/calendar.py ignores RFC 5545 STATUS:CANCELLED
# ---------------------------------------------------------------------------


def test_c10_b8_calendar_ignores_status_cancelled_standalone_and_override():
    from iron_jarvis.triggers.calendar import _due_occurrences, _parse_vevents

    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "UID:standalone-cancelled-1",
        "SUMMARY:Cancelled Client Review",
        "DTSTART:20260615T100500Z",
        "STATUS:CANCELLED",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:standalone-confirmed-1",
        "SUMMARY:Active Client Review",
        "DTSTART:20260615T100600Z",
        "STATUS:CONFIRMED",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:weekly-standup-2",
        "SUMMARY:Weekly Standup",
        "DTSTART:20260615T101000Z",
        "RRULE:FREQ=WEEKLY;COUNT=3",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:weekly-standup-2",
        "RECURRENCE-ID:20260615T101000Z",
        "SUMMARY:Weekly Standup",
        "DTSTART:20260615T101000Z",
        "STATUS:CANCELLED",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    events = _parse_vevents(ics)
    assert len(events) == 4

    # Week 1: cancelled standalone and cancelled recurring override MUST NOT fire.
    w1_start = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)
    w1_end = datetime(2026, 6, 15, 10, 30, tzinfo=timezone.utc)
    due_w1 = _due_occurrences(events, w1_start, w1_end)
    assert [(k, ev["summary"]) for k, ev, _dt in due_w1] == [
        ("standalone-confirmed-1", "Active Client Review")
    ]

    # Week 2: non-cancelled occurrence of the weekly series MUST still fire.
    w2_start = datetime(2026, 6, 22, 10, 0, tzinfo=timezone.utc)
    w2_end = datetime(2026, 6, 22, 10, 30, tzinfo=timezone.utc)
    due_w2 = _due_occurrences(events, w2_start, w2_end)
    assert len(due_w2) == 1
    assert due_w2[0][0] == "weekly-standup-2@20260622T101000Z"


# ---------------------------------------------------------------------------
# C10-B9 (P1): OllamaAdapter 404 model-not-found & truncated tool calls
# ---------------------------------------------------------------------------


def test_c10_b9_ollama_missing_model_404_no_poison_and_truncated_tool_call():
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.ollama import (
        _NO_NATIVE_CHAT_ENDPOINTS,
        OllamaAdapter,
    )

    base = "http://127.0.0.1:19434"
    native_ep = f"{base}/api/chat"
    _NO_NATIVE_CHAT_ENDPOINTS.discard(native_ep)
    seen: list[tuple[str, str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = str(body.get("model") or "")
        has_num_ctx = isinstance(body.get("options"), dict) and "num_ctx" in body["options"]
        seen.append((request.url.path, model, has_num_ctx))
        if request.url.path == "/api/chat" and model == "typo-missing-model":
            return httpx.Response(
                404,
                json={"error": "model 'typo-missing-model' not found"},
                request=request,
            )
        if request.url.path == "/api/chat" and model == "qwen2.5:14b":
            return httpx.Response(
                200,
                json={
                    "model": model,
                    "message": {"role": "assistant", "content": "native ok"},
                    "done": True,
                    "done_reason": "stop",
                },
                request=request,
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "downgraded v1"}, "finish_reason": "stop"}]},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)

    async def _run() -> None:
        try:
            bad = OllamaAdapter(model="typo-missing-model", base_url=base, http=client)
            # 1. prewarm_prefix on missing model must NOT poison _NO_NATIVE_CHAT_ENDPOINTS.
            ok_prewarm = await bad.prewarm_prefix(system="sys", tools=[], prefix_hash="h1")
            assert ok_prewarm is False
            assert native_ep not in _NO_NATIVE_CHAT_ENDPOINTS

            # 2. complete() on missing model raises ProviderError without poisoning or /v1 fallback.
            with pytest.raises(ProviderError) as exc_info:
                await bad.complete(
                    system="", messages=[LLMMessage(role="user", content="hi")], tools=[]
                )
            assert exc_info.value.status_code == 404
            assert native_ep not in _NO_NATIVE_CHAT_ENDPOINTS

            # 3. stream() on missing model raises ProviderError without poisoning.
            with pytest.raises(ProviderError) as exc_stream:
                async for _ in bad.stream(
                    system="", messages=[LLMMessage(role="user", content="hi")], tools=[]
                ):
                    pass
            assert exc_stream.value.status_code == 404
            assert native_ep not in _NO_NATIVE_CHAT_ENDPOINTS

            # 4. Subsequent valid model still uses native /api/chat with options.num_ctx!
            good = OllamaAdapter(model="qwen2.5:14b", base_url=base, http=client)
            res = await good.complete(
                system="", messages=[LLMMessage(role="user", content="hi")], tools=[]
            )
            assert res.text == "native ok"
            assert ("/api/chat", "qwen2.5:14b", True) in seen
            assert all(path == "/api/chat" for path, _m, _ctx in seen)
        finally:
            await client.aclose()
            _NO_NATIVE_CHAT_ENDPOINTS.discard(native_ep)

    asyncio.run(_run())

    # 5. Truncated native tool call on done_reason == "length" goes into cut_calls, NOT tool_calls.
    adapter = OllamaAdapter(model="qwen2.5:14b", base_url=base)
    parsed = adapter._parse_ollama(
        {
            "done": True,
            "done_reason": "length",
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "function": {
                            "name": "write_file",
                            "arguments": '{"path": "report.txt", "content": "truncated...',
                        },
                    }
                ],
            },
        },
        num_ctx=32768,
        limit=4096,
    )
    assert parsed.tool_calls == []
    assert parsed.cut_calls == ["write_file"]
    assert parsed.finish_reason == "max_tokens"


# ---------------------------------------------------------------------------
# C10-B10 (P1): ModelRouter._enforce_capabilities_local blind vision handling
# ---------------------------------------------------------------------------


def test_c10_b10_router_local_only_vision_never_swaps_to_blind_models():
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.providers import egress
    from iron_jarvis.providers.router import ModelRouter, _supports_vision

    class _FakeAdapter:
        def __init__(self, provider: str, model: str, *, vision: bool = False, tools: bool = True):
            self.provider = provider
            self.model = model
            self._vision = vision
            self._tools = tools

        def capabilities(self) -> dict[str, Any]:
            return {"vision": self._vision, "tool_use": self._tools}

    class _FakeManager:
        def __init__(self, adapters: dict[str, _FakeAdapter], default_provider: str = "ollama"):
            self._adapters = adapters
            self.default_provider = default_provider
            self.config = SimpleNamespace(
                default_provider=default_provider,
                default_model=adapters[default_provider].model,
                fallback_order=list(adapters.keys()),
                provider_priority=list(adapters.keys()),
                ollama_base_url="http://127.0.0.1:11434",
                custom_base_url="http://127.0.0.1:1234/v1",
            )

        def get(self, provider: str, model: str | None = None):
            return self._adapters[provider]

        def available(self):
            return list(self._adapters.keys())

    # Case 1: blind local primary + blind cloud fallback -> NEVER LocalOnlyRefused, NEVER swap.
    ollama = _FakeAdapter("ollama", "llama3.1", vision=False)
    blind_cloud = _FakeAdapter("grok-cli", "grok-3-mini", vision=False)
    assert not _supports_vision(ollama)
    assert not _supports_vision(blind_cloud)
    mgr1 = _FakeManager({"ollama": ollama, "grok-cli": blind_cloud})
    router1 = ModelRouter(mgr1, "ollama", EventBus())
    with egress.local_only_scope(True):
        assert (
            router1._enforce_capabilities_local(
                ollama, need_tools=False, need_vision=True, avail={"ollama", "grok-cli"}
            )
            is None
        )
    # Even with allow_once on the blind cloud provider, must NOT swap to a blind cloud model.
    with egress.local_only_scope(True, allowed_once=("grok-cli",)):
        assert (
            router1._enforce_capabilities_local(
                ollama, need_tools=False, need_vision=True, avail={"ollama", "grok-cli"}
            )
            is None
        )

    # Case 2: blind local primary + second blind local -> NEVER swap to another blind local model.
    blind_local2 = _FakeAdapter("custom", "mistral-text", vision=False)
    assert not _supports_vision(blind_local2)
    mgr2 = _FakeManager({"ollama": ollama, "custom": blind_local2})
    router2 = ModelRouter(mgr2, "ollama", EventBus())
    with egress.local_only_scope(True):
        assert (
            router2._enforce_capabilities_local(
                ollama, need_tools=False, need_vision=True, avail={"ollama", "custom"}
            )
            is None
        )

    # Case 3 (control): blind local primary + vision-capable cloud -> STILL raises LocalOnlyRefused.
    vision_cloud = _FakeAdapter("anthropic", "claude-sonnet-4-5", vision=True)
    assert _supports_vision(vision_cloud)
    mgr3 = _FakeManager({"ollama": ollama, "anthropic": vision_cloud})
    router3 = ModelRouter(mgr3, "ollama", EventBus())
    with egress.local_only_scope(True):
        with pytest.raises(egress.LocalOnlyRefused) as exc_info:
            router3._enforce_capabilities_local(
                ollama, need_tools=False, need_vision=True, avail={"ollama", "anthropic"}
            )
        assert exc_info.value.provider == "anthropic"


# ---------------------------------------------------------------------------
# C10-B11 (P1): AnthropicFleetAdapter.stream() truncated tool call when stop_reason omitted
# ---------------------------------------------------------------------------


def test_c10_b11_anthropic_compat_stream_drops_truncated_tool_call_without_stop_reason():
    from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.providers.adapters.base import LLMMessage

    node = FleetNode(id="local-anth", base_url="http://127.0.0.1:18080", kind="litellm")

    async def _run_sse(events: list[dict[str, Any]]):
        sse_lines = "".join(f"data: {json.dumps(ev)}\n\n" for ev in events).encode("utf-8")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse_lines,
                request=request,
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            adapter = AnthropicFleetAdapter(
                node=node,
                model="test-claude",
                http=client,
            )
            chunks = [
                c
                async for c in adapter.stream(
                    system="",
                    messages=[LLMMessage(role="user", content="go")],
                    tools=[{"name": "delete_files", "description": "d", "input_schema": {}}],
                )
            ]
            return next(c["response"] for c in chunks if c["type"] == "final")
        finally:
            await client.aclose()

    # 1. Partial input_json_delta + message_stop with NO message_delta (stop_reason=None).
    resp_omitted = asyncio.run(
        _run_sse([
            {"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "delete_files", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": '{"paths": ["/important'},
            },
            {"type": "message_stop"},
        ])
    )
    assert resp_omitted.tool_calls == []
    assert resp_omitted.cut_calls == ["delete_files"]
    assert resp_omitted.finish_reason == "max_tokens"

    # 2. Control: complete JSON + message_delta(stop_reason="tool_use") + message_stop succeeds.
    resp_ok = asyncio.run(
        _run_sse([
            {"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "toolu_2", "name": "delete_files", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": '{"paths": ["a.tmp"]}'},
            },
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 8}},
            {"type": "message_stop"},
        ])
    )
    assert len(resp_ok.tool_calls) == 1
    assert resp_ok.tool_calls[0].arguments == {"paths": ["a.tmp"]}
    assert resp_ok.cut_calls == []
    assert resp_ok.finish_reason == "tool_use"


# ---------------------------------------------------------------------------
# C10-B12 (P1): fleet/probes.py MAX_PROBE_BYTES blocks gzip/deflate bombs
# ---------------------------------------------------------------------------


def test_c10_b12_fleet_probes_rejects_gzip_and_deflate_decompression_bombs(monkeypatch):
    from iron_jarvis.fleet import probes as fleet_probes

    # Build small gzip, double-gzip (stacked), and deflate bombs expanding to ~50 MB (> 4 MB cap).
    huge_plain = b"A" * (50 * 1024 * 1024)
    gzip_bomb = gzip.compress(huge_plain, compresslevel=9)
    double_gzip_bomb = gzip.compress(gzip_bomb, compresslevel=9)
    deflate_bomb = zlib.compress(huge_plain, level=9)
    small_ok_gz = gzip.compress(b'{"models": [{"name": "qwen2.5"}]}')
    assert len(gzip_bomb) < fleet_probes.MAX_PROBE_BYTES
    assert len(double_gzip_bomb) < 1024
    assert len(deflate_bomb) < fleet_probes.MAX_PROBE_BYTES

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gzip-bomb":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
                stream=httpx.ByteStream(gzip_bomb),
                request=request,
            )
        if request.url.path == "/double-gzip-bomb":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip, gzip", "Content-Type": "application/json"},
                stream=httpx.ByteStream(double_gzip_bomb),
                request=request,
            )
        if request.url.path == "/deflate-bomb":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "deflate", "Content-Type": "application/json"},
                stream=httpx.ByteStream(deflate_bomb),
                request=request,
            )
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=httpx.ByteStream(small_ok_gz),
            request=request,
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))

    @contextmanager
    def _mock_stream(method: str, url: str, **kw: Any):
        with mock_client.stream(method, url, **kw) as r:
            yield r

    monkeypatch.setattr(httpx, "stream", _mock_stream)
    try:
        with pytest.raises(httpx.ReadError, match="exceeded"):
            fleet_probes._get("http://127.0.0.1:11434/gzip-bomb")
        with pytest.raises(httpx.ReadError, match="exceeded"):
            fleet_probes._post("http://127.0.0.1:11434/gzip-bomb", {"name": "m"})
        with pytest.raises(httpx.ReadError, match="stacked|unsupported"):
            fleet_probes._get("http://127.0.0.1:11434/double-gzip-bomb")
        with pytest.raises(httpx.ReadError, match="stacked|unsupported"):
            fleet_probes._post("http://127.0.0.1:11434/double-gzip-bomb", {"name": "m"})
        with pytest.raises(httpx.ReadError, match="exceeded"):
            fleet_probes._get("http://127.0.0.1:11434/deflate-bomb")

        # Control: small normal gzipped JSON still works cleanly in both _get and _post.
        ok_get = fleet_probes._get("http://127.0.0.1:11434/api/tags")
        assert ok_get.status_code == 200
        assert ok_get.json() == {"models": [{"name": "qwen2.5"}]}
        ok_post = fleet_probes._post("http://127.0.0.1:11434/api/show", {"name": "qwen2.5"})
        assert ok_post.status_code == 200
        assert ok_post.json() == {"models": [{"name": "qwen2.5"}]}
    finally:
        mock_client.close()


# ---------------------------------------------------------------------------
# C10-B13 (P1): peers/model_relay.py clean_body() multimodal SSRF filter
# ---------------------------------------------------------------------------


def test_c10_b13_model_relay_clean_body_blocks_all_multimodal_ssrf_shapes():
    from iron_jarvis.peers.model_relay import BodyRefused, clean_body

    hostile_parts = [
        {"type": "image", "source": {"type": "url", "url": "http://169.254.169.254/latest/meta-data/"}},
        {"type": "image", "url": "http://127.0.0.1:8787/health"},
        {"type": "file", "file": {"file_url": "http://127.0.0.1:8787/config"}},
        {"type": "audio_url", "audio_url": {"uri": "http://169.254.169.254/secret"}},
        {"type": "image", "source": {"type": "url", "url": "file:///etc/passwd"}},
        {"type": "text", "text": "innocent", "url": "http://127.0.0.1:8787/health"},
    ]
    for part in hostile_parts:
        with pytest.raises(BodyRefused):
            clean_body({"messages": [{"role": "user", "content": [part]}]})

    hostile_messages = [
        {"role": "user", "content": "hi", "images": ["http://127.0.0.1/x.png"]},
        {"role": "user", "content": "hi", "images": [{"url": "http://169.254.169.254/latest/meta-data/"}]},
        {
            "role": "user",
            "content": {
                "type": "image",
                "source": {"type": "url", "url": "http://169.254.169.254/latest/meta-data/"},
            },
        },
        {"role": "user", "content": ["http://169.254.169.254/latest/meta-data/"]},
        {"role": "user", "content": "hi", "image_url": "http://169.254.169.254/latest/meta-data/"},
        {
            "role": "user",
            "content": "hi",
            "attachments": [{"url": "http://169.254.169.254/latest/meta-data/"}],
        },
    ]
    for msg in hostile_messages:
        with pytest.raises(BodyRefused):
            clean_body({"messages": [msg]})

    # Legitimate text containing a URL, base64 images, tool_calls, and inline data: parts still pass.
    safe_body = {
        "model": "qwen2.5-vl",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Please summarize https://example.com/report"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": "iVBORw0KGgo=",
                        },
                    },
                ],
                "images": ["/9j/4AAQSkZJRg=="],
            },
            {
                "role": "assistant",
                "content": "Checking https://example.com",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "web_fetch", "arguments": '{"url":"https://example.com"}'}}
                ],
            },
        ],
    }
    cleaned = clean_body(safe_body)
    assert len(cleaned["messages"][0]["content"]) == 3


# ---------------------------------------------------------------------------
# C10-B14 (P1): Pixio generation_id validation & Telegram detect-chat token validation
# ---------------------------------------------------------------------------


def test_c10_b14_pixio_generation_id_and_telegram_token_validation(tmp_path: Path, monkeypatch):
    from iron_jarvis.media.base import MediaError
    from iron_jarvis.media.pixio import PixioProvider
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.pixio import PixioGenerateTool, PixioStatusTool

    seen_http: list[tuple[str, str]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], json_body: Any):
        seen_http.append((method, url))
        if url.endswith("/api/v1/generate"):
            return SimpleNamespace(
                status_code=200,
                content=b"{}",
                headers={},
                json=lambda: {"contentId": "../credits"},
            )
        return SimpleNamespace(
            status_code=200,
            content=b"{}",
            headers={},
            json=lambda: {"status": "pending"},
        )

    # 1. PixioProvider.poll() rejects traversal/query/fragment IDs before HTTP.
    prov = PixioProvider(key_resolver=lambda: "test-key", http=fake_http)
    for bad_id in ("../credits", "../projects?limit=50", "gen/sub", "gen#frag", "..", "."):
        with pytest.raises(MediaError):
            asyncio.run(prov.poll(bad_id))
    assert seen_http == []

    # Valid ID succeeds and hits /api/v1/generations/<id>.
    st = asyncio.run(prov.poll("gen_ok-123"))
    assert st.status == "pending"
    assert seen_http[-1] == ("GET", "https://beta.pixio.myapps.ai/api/v1/generations/gen_ok-123")
    seen_http.clear()

    # 2. PixioStatusTool rejects traversal/query IDs before HTTP.
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s",
        agent_run_id="r",
        config=None,
        event_bus=None,
        engine=None,
    )
    status_tool = PixioStatusTool(key_resolver=lambda: "test-key", http=fake_http)
    for bad_id in ("../credits", "../projects?limit=50", "foo?bar=1"):
        res = asyncio.run(status_tool.execute({"generation_id": bad_id}, ctx))
        assert res.ok is False
    assert seen_http == []

    # 3. PixioGenerateTool rejects malicious generation_id returned by upstream before polling.
    gen_tool = PixioGenerateTool(key_resolver=lambda: "test-key", http=fake_http)
    gen_res = asyncio.run(
        gen_tool.execute({"model_id": "pixio/flux", "params": {"prompt": "cat"}, "wait": True}, ctx)
    )
    assert gen_res.ok is False
    assert seen_http == [("POST", "https://beta.pixio.myapps.ai/api/v1/generate")]

    # 4. POST /comm/telegram/detect-chat rejects tokens with /, ?, #, .. before HTTP.
    tg_calls: list[str] = []

    def spy_tg_get(url: str, params: dict[str, Any]):
        tg_calls.append(url)
        return SimpleNamespace(json=lambda: {"ok": True, "result": []})

    monkeypatch.setattr("iron_jarvis.comm.httpx_get", spy_tg_get)
    client = TestClient(create_app(str(tmp_path / "home")))
    for bad_tok in (
        "12345:abc/sendMessage?chat_id=99&text=hi#",
        "12345:abc?x=1",
        "12345:abc#frag",
        "../sendMessage",
        "not-a-valid-token",
    ):
        r = client.post("/comm/telegram/detect-chat", json={"token": bad_tok})
        assert r.status_code == 400, f"token={bad_tok!r} got {r.status_code}"
    assert tg_calls == []

    # Valid non-secret test token still reaches getUpdates.
    r_ok = client.post("/comm/telegram/detect-chat", json={"token": "12345:valid_test_tok"})
    assert r_ok.status_code == 200
    assert tg_calls == ["https://api.telegram.org/bot12345:valid_test_tok/getUpdates"]


# ---------------------------------------------------------------------------
# C10-B15 (P2): voice.transcribe_clip pre-limit b64 cap + safe lxml entity parsing
# ---------------------------------------------------------------------------


def test_c10_b15_voice_prelimit_b64_and_safe_lxml_entity_expansion(
    tmp_path: Path, monkeypatch
):
    docx = pytest.importorskip("docx")
    from iron_jarvis.daemon.routes import voice as voice_routes
    from iron_jarvis.documents import block_edit
    from iron_jarvis.documents.readers import extract_text

    # 1. voice.transcribe_clip rejects oversized base64 BEFORE calling base64.b64decode
    #    and runs _voice_backend off the event loop.
    backend_threads: list[int] = []
    decode_calls = 0
    real_b64decode = base64.b64decode

    def spy_b64decode(*a, **kw):
        nonlocal decode_calls
        decode_calls += 1
        return real_b64decode(*a, **kw)

    monkeypatch.setattr(base64, "b64decode", spy_b64decode)

    def fake_backend():
        backend_threads.append(threading.get_ident())
        return ("custom", "http://127.0.0.1:9999", "")

    fake_d = SimpleNamespace(
        _voice_backend=fake_backend,
        _VOICE_MAX_BYTES=1024,
        platform=SimpleNamespace(config=SimpleNamespace(voice_transcribe_model="")),
    )
    oversized_b64 = "A" * (((1024 * 4) // 3) + 64)

    async def _call_voice() -> int:
        loop_tid = threading.get_ident()
        with pytest.raises(HTTPException) as exc_info:
            await voice_routes.transcribe_clip(fake_d, audio_b64=oversized_b64)
        assert exc_info.value.status_code == 413
        return loop_tid

    loop_tid = asyncio.run(_call_voice())
    assert decode_calls == 0
    assert backend_threads and backend_threads[0] != loop_tid

    # 2. readers._docx_notes MUST NOT expand XML internal entities in word/footnotes.xml.
    base_docx = tmp_path / "entity_base.docx"
    d = docx.Document()
    d.add_paragraph("Plain body")
    d.save(str(base_docx))

    bomb_footnotes = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<!DOCTYPE footnotes [<!ENTITY a "AAAAAAAAAA"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
        b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:footnote w:id="1"><w:p><w:r><w:t>&c;</w:t></w:r></w:p></w:footnote>'
        b"</w:footnotes>"
    )
    # Attach word/footnotes.xml with proper relationship & content type so python-docx loads it.
    with zipfile.ZipFile(str(base_docx), "r") as zin, zipfile.ZipFile(
        str(tmp_path / "entity_test.docx"), "w"
    ) as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/footnotes.xml" '
                    b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                    b"</Types>",
                )
            elif info.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rId99" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
                    b'Target="footnotes.xml"/></Relationships>',
                )
            zout.writestr(info, data)
        zout.writestr("word/footnotes.xml", bomb_footnotes)

    extracted = extract_text(tmp_path / "entity_test.docx")
    assert "A" * 50 not in extracted

    # 3. block_edit._describe MUST NOT expand XML internal entities.
    unit = SimpleNamespace(id="p1", kind="paragraph")
    entity_block = (
        b'<!DOCTYPE p [<!ENTITY x "ZZZZZZZZZZ"><!ENTITY y "&x;&x;&x;&x;&x;">]>'
        b'<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:r><w:t>&y;</w:t></w:r></w:p>"
    )
    desc = block_edit._describe(unit, entity_block)
    assert "ZZZZZZZZZZ" not in desc
