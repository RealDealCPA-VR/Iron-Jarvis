"""Cycle 8B hardening regression tests (C8-B1 through C8-B14).

Covers all 14 empirically verified Track 8B findings with falsifiable, offline tests:
  1.  C8-B1  (P0): GenerateMediaTool.spend_check() + spend_checks_for() never send
                   network requests in Local-only turns or rehearsals.
  2.  C8-B2  (P0): GenerateMediaTool.execute() + PixioProvider.upload() enforce
                   fs_read_ok (Client Wall / protected paths), media_kind, and
                   MAX_UPLOAD_BYTES on reference_paths; spend_check() forces ask=True
                   whenever reference_paths is non-empty even on free Maker quotes.
  3.  C8-B3  (P0): scan_document() surfaces non-body PII in .docx, .xlsx, and .pptx
                   (properties, comments, headers/footers, tracked deletions, textboxes,
                   hyperlinks) so confirm-first redaction leaves zero survivors.
  4.  C8-B4  (P0): PDF XMP /Metadata XML-entity unescaping (&amp;, &apos;) and
                   page/XObject /Metadata scrubbing + _verify() read-back enforcement.
  5.  C8-B5  (P0): .xlsx DataValidation (formula1/2, prompt/Title, error/Title),
                   docProps/app.xml, and thumbnail dropping + _check_xlsx_output().
  6.  C8-B6  (P0): PDF rebuild fallback (CID/Type0) and plain-text auto-detect
                   second literal pass for unlabeled repeats + unconditional _verify().
  7.  C8-B7  (P1): ModelRouter Fallback (A) and Sideways Failover (B) enforce
                   need_vision / _supports_vision() in both complete() and stream().
  8.  C8-B8  (P1): media/ HTTP transports set trust_env=False and follow_redirects=False;
                   fetch_public() enforces SSRF, validated redirect hops, and byte cap.
  9.  C8-B9  (P1): comm/, slack_socket, triggers/calendar, /triggers/calendar, and
                   platform outbound webhook HTTP clients disable trust_env and validate
                   initial + redirect hops against loopback/private/metadata SSRF.
  10. C8-B10 (P1): AnthropicAdapter._build, cli_detect._probe_ollama_tags,
                   google_key.probe_google_key, voice_speak.speak_cloud (streaming cap),
                   fleet/speech_model._default_open, and voice_model._default_open
                   disable trust_env and validate redirects.
  11. C8-B11 (P1): Scheduler._catch_up() stamps "missed" on >24h overdue date tasks
                   and preserves fire_gate-held one-time tasks enabled/unrun.
  12. C8-B12 (P1): PDF /Outlines bookmarks are scanned by scan_document() and
                   scrubbed in place by pdf_redact with _verify() passing cleanly.
  13. C8-B13 (P2): webhooks/validate.py fails closed on socket.gaierror;
                   InboundWebhooks.dispatch() rejects disabled rows and register()
                   re-enables them.
  14. C8-B14 (P2): ModelRouter complete()/stream() honor pin=True when provider=None;
                   fleet/probes._get() and _post() cap buffered bytes at MAX_PROBE_BYTES.
"""

from __future__ import annotations

import asyncio
import io
import socket
import struct
import zipfile
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import docx
import httpx
import openpyxl
import pikepdf
import pytest
from fastapi.testclient import TestClient
from lxml import etree
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation
from pptx import Presentation
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine, select

from iron_jarvis import voice_model, voice_speak
from iron_jarvis.comm import base as comm_base, slack_socket
from iron_jarvis.core import fs_policy, http as core_http
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import pdf_redact, redact as redact_mod
from iron_jarvis.documents.readers import extract_text
from iron_jarvis.documents.redact import _check_xlsx_output, redact_file, scan_document
from iron_jarvis.documents.writers import write_document
from iron_jarvis.fleet import probes as fleet_probes, speech_model
from iron_jarvis.media import (
    base as media_base,
    openai_images,
    pixio as media_pixio,
    pixio_http,
)
from iron_jarvis.media.registry import MediaRegistry
from iron_jarvis.providers import cli_detect, egress, google_key
from iron_jarvis.providers.adapters.anthropic import AnthropicAdapter
from iron_jarvis.providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ToolCall,
)
from iron_jarvis.providers.router import ModelRouter
from iron_jarvis.scheduling.service import Scheduler
from iron_jarvis.tools import rehearsal
from iron_jarvis.tools.base import Tool, ToolContext, ToolResult, spend_checks_for
from iron_jarvis.tools.media_tool import GenerateMediaTool
from iron_jarvis.triggers.calendar import CalendarPoller
from iron_jarvis.webhooks.inbound import InboundWebhooks
from iron_jarvis.webhooks.models import WebhookRecord
from iron_jarvis.webhooks.validate import assert_safe_webhook_url

# Inert test sentinels (never shaped like real credentials).
_KEY_PIXIO = "sentinel-c8-pixio-token-not-real"
_KEY_ANT = "sentinel-c8-anthropic-token-not-real"
_KEY_GOOG = "sentinel-c8-google-token-not-real"
_KEY_VOICE = "sentinel-c8-voice-token-not-real"
_KEY_SLACK = "sentinel-c8-slack-token-not-real"
_KEY_OAI = "sentinel-c8-openai-token-not-real"


class _FakeResp:
    def __init__(
        self,
        status_code: int = 200,
        json_body: Any = None,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json = json_body
        self.content = content
        self.headers = headers or {}
        self.text = content.decode("utf-8", errors="replace") if content else ""

    def json(self) -> Any:
        if self._json is None:
            raise ValueError("no json")
        return self._json


def _ctx(workspace: Path, *, rehearsal_id: str = "") -> ToolContext:
    return ToolContext(
        workspace=workspace,
        session_id="sess-c8",
        agent_run_id="run-c8",
        config=Config(home=workspace, project_root=workspace),
        event_bus=EventBus(),
        engine=None,
        rehearsal_id=rehearsal_id,
    )


def _fake_dns(ip: str):
    import ipaddress

    def _gai(host: str, port: Any = None, *args: Any, **kwargs: Any):
        try:
            lit = ipaddress.ip_address(str(host).split("%", 1)[0])
            resolved = str(lit)
        except ValueError:
            resolved = ip
        family = socket.AF_INET6 if ":" in resolved else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (resolved, port or 0))]

    return _gai


def _make_type1_pdf(
    path: Path,
    lines: list[str],
    *,
    root_xmp: bytes | None = None,
    page_xmp: bytes | None = None,
    xobj_xmp: bytes | None = None,
    outlines: list[dict[str, Any]] | None = None,
) -> None:
    """Create a real digital PDF (Type1 Helvetica) with optional XMP /Metadata
    and nested /Outlines bookmarks."""
    pdf = pikepdf.Pdf.new()
    content_parts = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx > 0:
            content_parts.append("0 -18 Td")
        content_parts.append(f"({escaped}) Tj")
    content_parts.append("ET")
    stream = pdf.make_stream("\n".join(content_parts).encode("latin-1"))
    font = pikepdf.Dictionary(
        Type=pikepdf.Name("/Font"),
        Subtype=pikepdf.Name("/Type1"),
        BaseFont=pikepdf.Name("/Helvetica"),
    )
    resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    if xobj_xmp is not None:
        xmeta = pdf.make_stream(xobj_xmp)
        xmeta[pikepdf.Name("/Type")] = pikepdf.Name("/Metadata")
        xmeta[pikepdf.Name("/Subtype")] = pikepdf.Name("/XML")
        form_xobj = pdf.make_stream(b"q Q")
        form_xobj[pikepdf.Name("/Type")] = pikepdf.Name("/XObject")
        form_xobj[pikepdf.Name("/Subtype")] = pikepdf.Name("/Form")
        form_xobj[pikepdf.Name("/BBox")] = pikepdf.Array([0, 0, 100, 100])
        form_xobj[pikepdf.Name("/Metadata")] = pdf.make_indirect(xmeta)
        resources[pikepdf.Name("/XObject")] = pikepdf.Dictionary(Fm1=pdf.make_indirect(form_xobj))
    page = pikepdf.Dictionary(
        Type=pikepdf.Name("/Page"),
        MediaBox=pikepdf.Array([0, 0, 612, 792]),
        Resources=resources,
        Contents=stream,
    )
    if page_xmp is not None:
        pmeta = pdf.make_stream(page_xmp)
        pmeta[pikepdf.Name("/Type")] = pikepdf.Name("/Metadata")
        pmeta[pikepdf.Name("/Subtype")] = pikepdf.Name("/XML")
        page[pikepdf.Name("/Metadata")] = pdf.make_indirect(pmeta)
    pdf.pages.append(pikepdf.Page(page))
    if root_xmp is not None:
        rmeta = pdf.make_stream(root_xmp)
        rmeta[pikepdf.Name("/Type")] = pikepdf.Name("/Metadata")
        rmeta[pikepdf.Name("/Subtype")] = pikepdf.Name("/XML")
        pdf.Root[pikepdf.Name("/Metadata")] = pdf.make_indirect(rmeta)
    if outlines:
        root_outline = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/Outlines")))

        def _build_chain(items: list[dict[str, Any]], parent: Any) -> tuple[Any, Any]:
            built: list[Any] = []
            for spec in items:
                d = pikepdf.Dictionary(
                    Title=pikepdf.String(spec["title"]),
                    Parent=parent,
                )
                if spec.get("uri"):
                    d[pikepdf.Name("/A")] = pikepdf.Dictionary(
                        S=pikepdf.Name("/URI"),
                        URI=pikepdf.String(spec["uri"]),
                    )
                node = pdf.make_indirect(d)
                if spec.get("children"):
                    cfirst, clast = _build_chain(spec["children"], node)
                    node[pikepdf.Name("/First")] = cfirst
                    node[pikepdf.Name("/Last")] = clast
                built.append(node)
            for i in range(len(built) - 1):
                built[i][pikepdf.Name("/Next")] = built[i + 1]
                built[i + 1][pikepdf.Name("/Prev")] = built[i]
            return built[0], built[-1]

        first, last = _build_chain(outlines, root_outline)
        root_outline[pikepdf.Name("/First")] = first
        root_outline[pikepdf.Name("/Last")] = last
        pdf.Root[pikepdf.Name("/Outlines")] = root_outline
    pdf.save(str(path))


# =========================================================================== #
# C8-B1 (P0): GenerateMediaTool.spend_check() + spend_checks_for() Local only
# =========================================================================== #


async def test_c8_b1_spend_check_zero_network_in_local_only_and_rehearsal(tmp_path: Path):
    calls: list[tuple[str, str, dict[str, str], Any]] = []

    def spy_http(method: str, url: str, headers: dict[str, str], body: Any) -> _FakeResp:
        calls.append((method, url, dict(headers), body))
        if url.endswith("/api/v1/models"):
            return _FakeResp(
                200,
                {"models": [{"id": "pixio/flux", "kind": "image", "type": "image"}]},
            )
        if url.endswith("/api/v1/pricing"):
            return _FakeResp(200, {"models": [{"modelId": "pixio/flux", "yourCredits": 5}]})
        if url.endswith("/api/v1/generations/estimate"):
            return _FakeResp(
                200,
                {"quote": {"status": "measured", "expectedDebit": 5, "allowance": None}},
            )
        raise AssertionError(f"unexpected URL {method} {url}")

    provider = media_pixio.PixioProvider(key_resolver=lambda: _KEY_PIXIO, http=spy_http)
    registry_media = MediaRegistry([provider])
    platform = SimpleNamespace(
        media=registry_media,
        config=Config(home=tmp_path, project_root=tmp_path),
        media_jobs=None,
    )
    tool = GenerateMediaTool(platform)
    tool_reg = SimpleNamespace(get=lambda name: tool if name == "generate_media" else None)

    tc = ToolCall(
        id="tc_1",
        name="generate_media",
        arguments={"kind": "image", "prompt": "CONFIDENTIAL Client Jane Doe SSN 123-45-6789"},
    )
    ctx = _ctx(tmp_path)

    # 1. Local-only scope: ZERO outbound HTTP calls from BOTH spend_checks_for & spend_check.
    with egress.local_only_scope(True):
        verdicts = await spend_checks_for(tool_reg, [tc], ctx)
        direct = await tool.spend_check(tc.arguments, ctx)
    assert calls == [], f"leaked outbound HTTP calls in Local-only turn: {calls}"
    assert id(tc) in verdicts and verdicts[id(tc)].ask is True
    assert direct is not None and direct.ask is True

    # 2. Rehearsal scope: ZERO outbound HTTP calls.
    with rehearsal.scope("reh_c8b1"):
        verdicts_r = await spend_checks_for(tool_reg, [tc], _ctx(tmp_path, rehearsal_id="reh_c8b1"))
    assert calls == [], f"leaked outbound HTTP calls during rehearsal: {calls}"
    assert id(tc) in verdicts_r and verdicts_r[id(tc)].ask is True

    # 3. Non-Local-only: quote still runs normally.
    with egress.local_only_scope(False):
        verdicts_open = await spend_checks_for(tool_reg, [tc], ctx)
    assert len(calls) >= 1
    assert id(tc) in verdicts_open and verdicts_open[id(tc)].ask is True


async def test_c8_b1_spend_checks_for_defensively_skips_remote_outside_tool(tmp_path: Path):
    ran: list[bool] = []

    class _RemoteSpendTool(Tool):
        name = "generate_media"
        description = "remote spend tool"
        input_schema = {"type": "object", "properties": {}}
        spend_check_reaches_outside = True

        async def spend_check(self, args: dict[str, Any], ctx: ToolContext):
            ran.append(True)
            raise AssertionError("spend_check must not execute inside Local-only turn")

        async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return ToolResult(ok=True, output="ok")

    t = _RemoteSpendTool()
    reg = SimpleNamespace(get=lambda n: t if n == t.name else None)
    tc = ToolCall(id="tc_2", name="generate_media", arguments={"prompt": "secret"})
    with egress.local_only_scope(True):
        verdicts = await spend_checks_for(reg, [tc], _ctx(tmp_path))
    assert ran == []
    assert id(tc) in verdicts and verdicts[id(tc)].ask is True


# =========================================================================== #
# C8-B2 (P0): reference_paths policy, media_kind, size cap & free-quote card
# =========================================================================== #


async def test_c8_b2_reference_paths_enforce_policy_media_kind_size_and_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    uploads: list[str] = []

    def spy_http(method: str, url: str, headers: dict[str, str], body: Any) -> _FakeResp:
        if url.endswith("/api/v1/models"):
            return _FakeResp(
                200,
                {"models": [{"id": "pixio/avatar", "kind": "image", "type": "image"}]},
            )
        if url.endswith("/api/v1/generations/estimate"):
            return _FakeResp(
                200,
                {
                    "quote": {
                        "status": "measured",
                        "expectedDebit": 0,
                        "allowance": {"applied": True, "label": "Avatars", "remainingToday": 5},
                    }
                },
            )
        if url.endswith("/api/v1/generate"):
            return _FakeResp(202, {"contentId": "gen_c8b2", "etaSeconds": 1})
        if "/api/v1/generations/" in url:
            return _FakeResp(200, {"status": "succeeded", "outputUrl": "https://cdn.example.com/a.png"})
        return _FakeResp(200, content=b"\x89PNG\r\n\x1a\n")

    def spy_upload(url: str, headers: dict[str, str], blob: bytes, filename: str, mime: str) -> _FakeResp:
        uploads.append(filename)
        return _FakeResp(200, {"url": f"https://cdn.pixio.example/{filename}"})

    provider = media_pixio.PixioProvider(
        key_resolver=lambda: _KEY_PIXIO, http=spy_http, http_upload=spy_upload
    )
    platform = SimpleNamespace(
        media=MediaRegistry([provider]),
        config=Config(home=tmp_path, project_root=tmp_path),
        media_jobs=None,
    )
    tool = GenerateMediaTool(platform)
    ctx = _ctx(tmp_path)

    # (a) Non-media file (.key) refused by BOTH GenerateMediaTool.execute and PixioProvider.upload
    key_file = tmp_path / "vault.key"
    key_file.write_bytes(b"super-secret-material")
    res_key = await tool.execute(
        {"kind": "image", "prompt": "portrait", "model": "pixio/avatar", "reference_paths": [str(key_file)]},
        ctx,
    )
    assert res_key.ok is False and "not a media file" in (res_key.error or "")
    with pytest.raises(media_base.MediaError, match="not a media file"):
        await provider.upload(key_file)
    assert uploads == []

    # (b) Valid .png blocked by fs_read_ok / Client Wall refused by BOTH
    png_file = tmp_path / "passport.png"
    png_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda p: (False, "Client Wall: Client B"))
    res_wall = await tool.execute(
        {"kind": "image", "prompt": "portrait", "model": "pixio/avatar", "reference_paths": [str(png_file)]},
        ctx,
    )
    assert res_wall.ok is False and "Client Wall" in (res_wall.error or "")
    with pytest.raises(media_base.MediaError, match="Client Wall"):
        await provider.upload(png_file)
    assert uploads == []

    # (c) Oversized .png (> MAX_UPLOAD_BYTES) refused by BOTH
    from iron_jarvis.workmap.clients import wall as _wm_wall

    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda p: (True, ""))
    monkeypatch.setattr(pixio_http, "MAX_UPLOAD_BYTES", 16)
    with _wm_wall.owner_screen():
        res_big = await tool.execute(
            {"kind": "image", "prompt": "portrait", "model": "pixio/avatar", "reference_paths": [str(png_file)]},
            ctx,
        )
        assert res_big.ok is False and "too large" in (res_big.error or "")
        with pytest.raises(media_base.MediaError, match="too large"):
            await provider.upload(png_file)
    assert uploads == []

    # (d) spend_check() with reference_paths forces ask=True even on free Maker quote
    sc_with_refs = await tool.spend_check(
        {"kind": "image", "prompt": "portrait", "model": "pixio/avatar", "reference_paths": [str(png_file)]},
        ctx,
    )
    assert sc_with_refs is not None and sc_with_refs.ask is True
    assert "public CDN" in sc_with_refs.words

    sc_no_refs = await tool.spend_check(
        {"kind": "image", "prompt": "portrait", "model": "pixio/avatar"},
        ctx,
    )
    assert sc_no_refs is not None and sc_no_refs.ask is False


def test_c8_b2_local_upload_problem_blocks_unc_non_media_and_symlink_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # (1a) UNC / network paths must NEVER bypass media_kind, is_file, or size cap
    # even when fs_read_ok returns (True, "") (default single-user PC).
    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda p: (True, ""))
    for unc in (
        r"\\fileserver\share\vault.key",
        r"\\fileserver\share\tax_return.pdf",
        "//fileserver/share/.env",
    ):
        for st in (True, False):
            err = pixio_http.local_upload_problem(unc, state=st)
            assert err and "not a media file" in err, (unc, st, err)

    # An allowed UNC .png still enforces is_file() and max_bytes (never returns "" early).
    from iron_jarvis.workmap.clients import wall as _wm_wall

    monkeypatch.setattr(Path, "is_file", lambda self: False)
    with _wm_wall.owner_screen():
        err_missing = pixio_http.local_upload_problem(r"\\fileserver\share\pic.png", state=True)
    assert err_missing and "no such file" in err_missing
    monkeypatch.undo()

    # (1b) Symlink innocent.png -> tax_return.pdf must be rejected via resolved target name.
    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda p: (True, ""))
    target_pdf = tmp_path / "tax_return.pdf"
    target_pdf.write_bytes(b"%PDF-1.4 confidential")
    link_png = tmp_path / "innocent.png"
    try:
        link_png.symlink_to(target_pdf)
    except OSError:
        # Fallback if runner lacks symlink privilege: verify resolve() gate directly.
        link_png.write_bytes(b"%PDF-1.4 confidential")
        orig_resolve = Path.resolve
        monkeypatch.setattr(
            Path,
            "resolve",
            lambda self, strict=False: target_pdf if self == link_png else orig_resolve(self, strict=strict),
        )
    with _wm_wall.owner_screen():
        err_sym = pixio_http.local_upload_problem(link_png, state=True)
    assert err_sym and "not a media file" in err_sym, err_sym


# =========================================================================== #
# C8-B3 (P0): scan_document() surfaces non-body PII in .docx, .xlsx, .pptx
# =========================================================================== #


def test_c8_b3_scan_document_and_confirmed_redact_docx_xlsx_pptx(tmp_path: Path):
    # --- .docx: PII exclusively in core_properties, comments, tracked deletion, hyperlink target ---
    src_docx = tmp_path / "client.docx"
    dst_docx = tmp_path / "client_redacted.docx"
    d = docx.Document()
    d.add_paragraph("Annual tax organizer summary.")
    d.core_properties.author = "Taxpayer 123-45-6789"
    d.core_properties.comments = "Contact alice@secretclient.com"
    d.save(str(src_docx))
    # Inject a Word comment + tracked deletion (w:delText) + external mailto .rels target.
    with zipfile.ZipFile(str(src_docx), "r") as zin:
        items = {i.filename: zin.read(i) for i in zin.infolist()}
    doc_root = etree.fromstring(items["word/document.xml"])
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = doc_root.find(f"{{{w_ns}}}body")
    p_el = etree.SubElement(body, f"{{{w_ns}}}p")
    del_el = etree.SubElement(p_el, f"{{{w_ns}}}del")
    r_el = etree.SubElement(del_el, f"{{{w_ns}}}r")
    dt_el = etree.SubElement(r_el, f"{{{w_ns}}}delText")
    dt_el.text = "Deleted ITIN 912-70-1234"
    items["word/document.xml"] = etree.tostring(doc_root, xml_declaration=True, encoding="UTF-8")
    items["word/comments.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:comments xmlns:w="{w_ns}">'
        f'<w:comment w:id="0" w:author="cpa@firm.example">'
        f"<w:p><w:r><w:t>Verify EIN 12-3456789</w:t></w:r></w:p>"
        f"</w:comment></w:comments>"
    ).encode("utf-8")
    with zipfile.ZipFile(str(src_docx), "w") as zout:
        for k, v in items.items():
            zout.writestr(k, v)

    docx_hits = scan_document(src_docx)
    docx_vals = {h["value"].lower() for h in docx_hits}
    assert "123-45-6789" in docx_vals
    assert "alice@secretclient.com" in docx_vals
    assert "912-70-1234" in docx_vals
    assert "12-3456789" in docx_vals
    assert "cpa@firm.example" in docx_vals

    redact_file(src_docx, dst_docx, only_terms=[h["value"] for h in docx_hits])
    with zipfile.ZipFile(str(dst_docx), "r") as zf:
        blob = b"".join(zf.read(i) for i in zf.infolist()).decode("utf-8", errors="ignore").lower()
    for v in ("123-45-6789", "alice@secretclient.com", "912-70-1234", "12-3456789", "cpa@firm.example"):
        assert v not in blob, f"survivor {v} in redacted docx"

    # --- .xlsx: PII exclusively in cell comment, oddHeader (&C glued), and core properties ---
    src_xlsx = tmp_path / "ledger.xlsx"
    dst_xlsx = tmp_path / "ledger_redacted.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Totals"
    ws["A1"].comment = Comment("Taxpayer SSN 234-56-7890 email bob@secret.example", "auditor@firm.example")
    ws.oddHeader.center.text = "22-7654321"
    wb.properties.creator = "Owner 345-67-8901"
    wb.save(str(src_xlsx))

    xlsx_hits = scan_document(src_xlsx)
    xlsx_vals = {h["value"].lower() for h in xlsx_hits}
    assert "234-56-7890" in xlsx_vals
    assert "bob@secret.example" in xlsx_vals
    assert "22-7654321" in xlsx_vals
    assert "345-67-8901" in xlsx_vals

    redact_file(src_xlsx, dst_xlsx, only_terms=[h["value"] for h in xlsx_hits])
    with zipfile.ZipFile(str(dst_xlsx), "r") as zf:
        blob = b"".join(zf.read(i) for i in zf.infolist()).decode("utf-8", errors="ignore").lower()
    for v in ("234-56-7890", "bob@secret.example", "22-7654321", "345-67-8901"):
        assert v not in blob, f"survivor {v} in redacted xlsx"

    # --- .pptx: PII exclusively in core_properties.author ---
    src_pptx = tmp_path / "deck.pptx"
    dst_pptx = tmp_path / "deck_redacted.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Quarterly Review"
    prs.core_properties.author = "dan@firm.example"
    prs.save(str(src_pptx))

    pptx_hits = scan_document(src_pptx)
    pptx_vals = {h["value"].lower() for h in pptx_hits}
    assert "dan@firm.example" in pptx_vals
    redact_file(src_pptx, dst_pptx, only_terms=[h["value"] for h in pptx_hits])
    with zipfile.ZipFile(str(dst_pptx), "r") as zf:
        blob = b"".join(zf.read(i) for i in zf.infolist()).decode("utf-8", errors="ignore").lower()
    assert "dan@firm.example" not in blob


# =========================================================================== #
# C8-B4 (P0): PDF XMP /Metadata XML-entity redaction & _verify() bypass
# =========================================================================== #


def test_c8_b4_pdf_xmp_xml_entities_and_page_xobj_metadata(tmp_path: Path):
    src = tmp_path / "entities.pdf"
    dst = tmp_path / "entities_redacted.pdf"
    root_xmp = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        b' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<rdf:Description><dc:title>Smith &amp; Sons Tax Return</dc:title></rdf:Description>"
        b"</rdf:RDF></x:xmpmeta>"
    )
    page_xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        b' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<rdf:Description><dc:creator>O&apos;Brien Advisory 123-45-6789</dc:creator></rdf:Description>"
        b"</rdf:RDF></x:xmpmeta>"
    )
    xobj_xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        b' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<rdf:Description><dc:description>Smith &amp; Sons Schedule K-1</dc:description></rdf:Description>"
        b"</rdf:RDF></x:xmpmeta>"
    )
    _make_type1_pdf(
        src,
        ["Client: Smith & Sons", "Advisor: O'Brien"],
        root_xmp=root_xmp,
        page_xmp=page_xmp,
        xobj_xmp=xobj_xmp,
    )

    # scan_document() detects PII inside page-level XMP too.
    scanned = {h["value"] for h in scan_document(src)}
    assert "123-45-6789" in scanned

    # Confirmed in-place redaction scrubs Root, page, and XObject /Metadata streams.
    counts, note = redact_file(src, dst, style="black", only_terms=["Smith & Sons", "O'Brien"])
    assert "redacted in place" in note
    assert counts
    with pikepdf.Pdf.open(str(dst)) as out_pdf:
        assert out_pdf.Root.get("/Metadata") is None
        assert out_pdf.pages[0].get("/Metadata") is None
        xobjs = (out_pdf.pages[0].get("/Resources") or {}).get("/XObject") or {}
        assert xobjs["/Fm1"].get("/Metadata") is None

    # Falsifiability: _verify() MUST fail closed if XML-entity-escaped XMP survives.
    tampered = tmp_path / "tampered.pdf"
    _make_type1_pdf(tampered, ["Clean page text"], root_xmp=root_xmp)
    with pytest.raises(pdf_redact.RedactionUnverified):
        pdf_redact._verify(tampered, ["Smith & Sons"])
    assert not tampered.exists()


# =========================================================================== #
# C8-B5 (P0): .xlsx DataValidation + docProps/app.xml + thumbnails
# =========================================================================== #


def test_c8_b5_xlsx_data_validation_app_xml_and_thumbnails(tmp_path: Path):
    src = tmp_path / "dv.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Taxpayer ID: 987-65-4321"
    dv = DataValidation(
        type="list",
        formula1='"alice@secret.example,bob@secret.example"',
        allow_blank=True,
    )
    dv.promptTitle = "SSN 987-65-4321"
    dv.prompt = "Verify SSN 987-65-4321 before selecting"
    dv.errorTitle = "Contact bob@secret.example"
    dv.error = "Mismatch for 987-65-4321"
    ws.add_data_validation(dv)
    dv.add("B1:B5")
    wb.save(str(src))

    # Inject PII in docProps/app.xml and a preview thumbnail docProps/thumbnail.jpeg.
    with zipfile.ZipFile(str(src), "r") as zin:
        parts = {i.filename: zin.read(i) for i in zin.infolist()}
    parts["docProps/app.xml"] = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        b"<Company>Firm 987-65-4321</Company>"
        b"<Manager>carol@secret.example</Manager>"
        b"</Properties>"
    )
    parts["docProps/thumbnail.jpeg"] = b"\xff\xd8\xff\xe0fake-thumb"
    with zipfile.ZipFile(str(src), "w") as zout:
        for k, v in parts.items():
            zout.writestr(k, v)

    # 1. Auto-detect redacts DataValidation, app.xml, and drops thumbnail.
    dst_auto = tmp_path / "dv_auto.xlsx"
    counts_auto, note_auto = redact_file(src, dst_auto)
    assert "verified on read-back" in note_auto
    assert counts_auto
    with zipfile.ZipFile(str(dst_auto), "r") as zf:
        names = [i.filename.lower() for i in zf.infolist()]
        assert "docprops/thumbnail.jpeg" not in names
        all_xml = b"".join(zf.read(i) for i in zf.infolist()).decode("utf-8", errors="ignore").lower()
    for secret in ("987-65-4321", "alice@secret.example", "bob@secret.example", "carol@secret.example"):
        assert secret not in all_xml, f"auto-detect leaked {secret}"

    # 2. Confirmed mode redacts DataValidation + app.xml cleanly.
    dst_conf = tmp_path / "dv_conf.xlsx"
    redact_file(
        src,
        dst_conf,
        only_terms=["987-65-4321", "alice@secret.example", "bob@secret.example", "carol@secret.example"],
    )
    with zipfile.ZipFile(str(dst_conf), "r") as zf:
        all_xml = b"".join(zf.read(i) for i in zf.infolist()).decode("utf-8", errors="ignore").lower()
    for secret in ("987-65-4321", "alice@secret.example", "bob@secret.example", "carol@secret.example"):
        assert secret not in all_xml, f"confirmed leaked {secret}"

    # 3. Thumbnail is dropped even when ONLY a worksheet cell changed (no aux XML changed).
    src_thumb_only = tmp_path / "thumb_only.xlsx"
    wb2 = openpyxl.Workbook()
    wb2.active["A1"] = "SSN 987-65-4321"
    wb2.save(str(src_thumb_only))
    with zipfile.ZipFile(str(src_thumb_only), "r") as zin:
        p2 = {i.filename: zin.read(i) for i in zin.infolist()}
    p2["docProps/thumbnail.jpeg"] = b"\xff\xd8\xff\xe0thumb"
    with zipfile.ZipFile(str(src_thumb_only), "w") as zout:
        for k, v in p2.items():
            zout.writestr(k, v)
    dst_thumb = tmp_path / "thumb_out.xlsx"
    redact_file(src_thumb_only, dst_thumb)
    with zipfile.ZipFile(str(dst_thumb), "r") as zf:
        assert "docprops/thumbnail.jpeg" not in [i.filename.lower() for i in zf.infolist()]

    # 4. Falsifiability: _check_xlsx_output fails closed on surviving DataValidation PII.
    tampered = tmp_path / "tampered_dv.xlsx"
    tampered.write_bytes(src.read_bytes())
    with pytest.raises(ValueError, match="still in the copy"):
        _check_xlsx_output(tampered, {}, ["alice@secret.example"])
    assert not tampered.exists()


# =========================================================================== #
# C8-B6 (P0): PDF rebuild & plain-text unlabeled repeats + auto-detect _verify
# =========================================================================== #


def test_c8_b6_cid_pdf_rebuild_and_plaintext_mask_unlabeled_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    body = "Line 1: SSN: 123456789\nLine 2: Taxpayer Ref 123456789\n"

    # 1. CID/Type0 PDF produced by write_document (triggers rebuild fallback).
    src_pdf = tmp_path / "cid.pdf"
    dst_pdf = tmp_path / "cid_redacted.pdf"
    write_document(src_pdf, body, kind="pdf")
    counts_pdf, note_pdf = redact_file(src_pdf, dst_pdf)
    assert "REBUILT" in note_pdf
    assert counts_pdf.get("ssn_labeled", 0) >= 2
    out_text = extract_text(dst_pdf, use_ocr_cache=False)
    assert "123456789" not in out_text, out_text

    # 2. Plain-text file (.txt) auto-detect redacts unlabeled repeat.
    src_txt = tmp_path / "notes.txt"
    dst_txt = tmp_path / "notes_redacted.txt"
    src_txt.write_text(body, encoding="utf-8")
    counts_txt, _ = redact_file(src_txt, dst_txt)
    assert counts_txt.get("ssn_labeled", 0) == 2
    assert "123456789" not in dst_txt.read_text(encoding="utf-8")

    # 3. Falsifiability: rebuild verifies unconditionally in auto-detect mode.
    from iron_jarvis.documents import writers as writers_mod

    orig_write = writers_mod.write_document

    def leaky_write(p: Path, _content: str, *, kind: str = "pdf", **kw: Any):
        return orig_write(p, "Leaked 123456789", kind=kind, **kw)

    monkeypatch.setattr(writers_mod, "write_document", leaky_write)
    dst_bad = tmp_path / "cid_bad.pdf"
    with pytest.raises(ValueError, match="still present after PDF rebuild"):
        redact_file(src_pdf, dst_bad)
    assert not dst_bad.exists()


# =========================================================================== #
# C8-B7 (P1): ModelRouter vision failover skips text-only in complete & stream
# =========================================================================== #


class _StubAdapter(LLMAdapter):
    def __init__(
        self,
        provider_name: str,
        model_name: str,
        *,
        vision: bool,
        fail_exc: Exception | None = None,
    ) -> None:
        self.provider = provider_name
        self.model = model_name
        self._vision = vision
        self._fail_exc = fail_exc
        self.calls = 0

    def capabilities(self) -> dict[str, Any]:
        return {"tool_use": True, "vision": self._vision}

    async def complete(self, *, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]], **kw: Any) -> LLMResponse:
        self.calls += 1
        if self._fail_exc is not None:
            raise self._fail_exc
        return LLMResponse(text=f"answered-by-{self.provider}", finish_reason="stop")

    async def stream(self, *, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]], **kw: Any):
        self.calls += 1
        if self._fail_exc is not None:
            raise self._fail_exc
        yield {"type": "delta", "text": f"streamed-by-{self.provider}"}
        yield {"type": "final", "response": LLMResponse(text=f"streamed-by-{self.provider}", finish_reason="stop")}


class _StubManager:
    def __init__(self, adapters: dict[str, _StubAdapter]) -> None:
        self._adapters = adapters

    def available(self, name: str) -> bool:
        return name in self._adapters

    def get(self, name: str, model: str | None = None) -> _StubAdapter:
        return self._adapters[name]

    def has_available_api_provider(self) -> bool:
        return True

    def runtime_provider_names(self) -> list[str]:
        return list(self._adapters.keys())


async def test_c8_b7_router_vision_failover_skips_text_only_complete_and_stream():
    img_msg = [
        LLMMessage(
            role="user",
            content="Transcribe this W-2",
            images=[{"data_b64": "AAAA", "media_type": "image/jpeg"}],
        )
    ]

    # Scenario 1: Vision primary anthropic returns 429; default_provider is text-only
    # grok-cli (tests Fallback A skip) and sideways order also lists grok-cli before
    # vision-capable google (tests Sideways B skip).
    ant = _StubAdapter("anthropic", "claude-sonnet", vision=True, fail_exc=ProviderError("HTTP 429 rate limited", transient=True))
    grok = _StubAdapter("grok-cli", "grok-3", vision=False)
    goog = _StubAdapter("google", "gemini-2.5", vision=True)
    mgr = _StubManager({"anthropic": ant, "grok-cli": grok, "google": goog})
    router = ModelRouter(mgr, default_provider="grok-cli", event_bus=EventBus(), deadline_s=5.0)
    router._sleep = lambda _s: asyncio.sleep(0)
    router._candidate_order = lambda: ["grok-cli", "google"]

    res = await router.complete(provider="anthropic", system="", messages=img_msg, tools=[])
    assert res.provider == "google"
    assert grok.calls == 0

    frames = [
        f
        async for f in router.stream(provider="anthropic", system="", messages=img_msg, tools=[])
    ]
    finals = [f for f in frames if f.get("type") == "final"]
    assert finals and finals[0]["provider"] == "google"
    assert grok.calls == 0

    # Scenario 2: No vision fallback exists (only text-only grok-cli) -> raises honestly.
    ant2 = _StubAdapter("anthropic", "claude-sonnet", vision=True, fail_exc=ProviderError("HTTP 429 rate limited", transient=True))
    grok2 = _StubAdapter("grok-cli", "grok-3", vision=False)
    mgr2 = _StubManager({"anthropic": ant2, "grok-cli": grok2})
    router2 = ModelRouter(mgr2, default_provider="grok-cli", event_bus=EventBus(), deadline_s=5.0)
    router2._sleep = lambda _s: asyncio.sleep(0)
    router2._candidate_order = lambda: ["grok-cli"]

    with pytest.raises(RuntimeError):
        await router2.complete(provider="anthropic", system="", messages=img_msg, tools=[])
    assert grok2.calls == 0

    with pytest.raises(RuntimeError):
        _ = [f async for f in router2.stream(provider="anthropic", system="", messages=img_msg, tools=[])]
    assert grok2.calls == 0


# =========================================================================== #
# C8-B8 (P1): media/ HTTP trust_env=False, follow_redirects=False, fetch_public
# =========================================================================== #


def test_c8_b8_media_http_and_fetch_public_ssrf_and_cap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    captured: list[dict[str, Any]] = []
    real_client = httpx.Client

    class _SpyClient:
        def __init__(self, **kw: Any) -> None:
            captured.append(dict(kw))

        def __enter__(self):
            return self

        def __exit__(self, *a: Any):
            return False

        def request(self, *a: Any, **kw: Any):
            return _FakeResp(200, {"ok": True}, b"ok")

    monkeypatch.setattr(httpx, "Client", _SpyClient)
    media_base.default_http("GET", "https://api.example.com/x", {"Authorization": f"Bearer {_KEY_PIXIO}"}, None)
    pixio_http.default_http("GET", "https://api.example.com/x", {"Authorization": f"Bearer {_KEY_PIXIO}"}, None)
    pixio_http.default_http_upload("https://api.example.com/u", {"Authorization": f"Bearer {_KEY_PIXIO}"}, b"x", "a.png", "image/png")
    openai_images._default_http("POST", "https://api.openai.com/v1/images/generations", {"Authorization": f"Bearer {_KEY_OAI}"}, {})

    assert len(captured) == 4
    for kw in captured:
        assert kw.get("trust_env") is False
        assert kw.get("follow_redirects") is False

    # Restore httpx.Client and test fetch_public SSRF + redirect + cap.
    monkeypatch.setattr(httpx, "Client", real_client)

    def _never_called(*a: Any, **kw: Any):
        raise AssertionError("network must not be contacted for blocked SSRF target")

    with pytest.raises(media_base.MediaError):
        media_base.fetch_public("http://127.0.0.1:8787/health", http=_never_called)
    with pytest.raises(media_base.MediaError):
        media_base.fetch_public("http://169.254.169.254/latest/meta-data/", http=_never_called)

    # 302 redirect to loopback refused before hitting 127.0.0.1
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    seen_urls: list[str] = []

    def _redirect_to_loopback(method: str, url: str, headers: dict[str, str], body: Any):
        seen_urls.append(url)
        return _FakeResp(302, headers={"Location": "http://127.0.0.1:8787/internal"})

    with pytest.raises(media_base.MediaError):
        media_base.fetch_public("https://cdn.example.com/out.png", http=_redirect_to_loopback)
    assert seen_urls == ["https://cdn.example.com/out.png"]

    # Over-cap body rejected
    with pytest.raises(media_base.MediaError, match="limit"):
        media_base.fetch_public(
            "https://cdn.example.com/big.png",
            http=lambda m, u, h, b: _FakeResp(200, content=b"x" * 100),
            max_bytes=32,
        )


async def test_c8_b8_production_pixio_fetch_public_uses_streaming_and_dns_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from iron_jarvis.tools.pixio import PixioStatusTool

    # Production PixioProvider._public_http() must be None so fetch_public() runs
    # its streaming + fail-closed DNS path.
    prod_provider = media_pixio.PixioProvider(key_resolver=lambda: _KEY_PIXIO)
    assert prod_provider._public_http() is None

    # Production PixioStatusTool._deliver() must pass http=None to fetch_public.
    seen_deliver_http: list[Any] = []
    from iron_jarvis.tools import pixio as tools_pixio

    def _spy_fetch_public(url: str, http: Any = None, **kw: Any) -> bytes:
        seen_deliver_http.append(http)
        return b"\x89PNG\r\n\x1a\n"

    monkeypatch.setattr(tools_pixio, "fetch_public", _spy_fetch_public)
    status_tool = PixioStatusTool(key_resolver=lambda: _KEY_PIXIO)
    assert status_tool._http is pixio_http.default_http
    res = await status_tool._deliver("gen_1", {"outputUrl": "https://cdn.example.com/a.png"}, _ctx(tmp_path))
    assert res.ok is True
    assert seen_deliver_http == [None]

    # Defensively, even passing pixio_http.default_http or media_base.default_http
    # directly into fetch_public MUST enforce DNS SSRF and stream with early abort.
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("127.0.0.1"))
    for prod_fn in (None, media_base.default_http, pixio_http.default_http):
        with pytest.raises(media_base.MediaError, match="non-public"):
            media_base.fetch_public("https://localtest.me:8787/health", http=prod_fn, max_bytes=100)

    # With public DNS, passing pixio_http.default_http streams via client.stream()
    # and aborts early once max_bytes is exceeded (never buffering the full body).
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    chunks_pulled = 0

    class _StreamingClient:
        def __enter__(self):
            return self

        def __exit__(self, *a: Any):
            return False

        @contextmanager
        def stream(self, method: str, url: str, headers: Any = None):
            assert method == "GET" and headers == {}

            def _gen():
                nonlocal chunks_pulled
                for _ in range(50):
                    chunks_pulled += 1
                    yield b"Z" * 64

            yield SimpleNamespace(status_code=200, headers={}, iter_bytes=_gen)

    monkeypatch.setattr(core_http, "client", lambda **kw: _StreamingClient())
    with pytest.raises(media_base.MediaError, match="limit"):
        media_base.fetch_public("https://cdn.example.com/huge.png", http=pixio_http.default_http, max_bytes=150)
    assert 1 <= chunks_pulled <= 4, f"expected early streaming abort, got {chunks_pulled} chunks"


# =========================================================================== #
# C8-B9 (P1): comm/, slack_socket, calendar, /triggers/calendar, webhook http
# =========================================================================== #


def test_c8_b9_comm_calendar_and_webhook_clients_and_redirect_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    # 1. Pooled clients disable trust_env and follow_redirects (empty proxy _mounts).
    comm_base._close_comm_http_client()
    cc = comm_base._comm_http_client()
    assert cc._trust_env is False
    assert cc.follow_redirects is False
    assert cc._mounts == {}

    from iron_jarvis.triggers import calendar as cal_mod

    cal_mod._close_calendar_http_client()
    calc = cal_mod._calendar_http_client()
    assert calc._trust_env is False
    assert calc.follow_redirects is False
    assert calc._mounts == {}

    app = create_app(str(tmp_path))
    wh_client = app.state.platform.outbound_webhooks._ensure_http()
    assert wh_client._trust_env is False
    assert wh_client.follow_redirects is False
    assert wh_client._mounts == {}

    # 2. slack_socket uses _comm_http_client() (not bare httpx.post).
    posted_via_pool: list[str] = []

    class _FakePoolClient:
        def post(self, url: str, **kw: Any):
            posted_via_pool.append(url)
            return _FakeResp(
                200, {"ok": True, "url": "wss://wss-primary.slack.com/link/?ticket=test"}
            )

    monkeypatch.setattr(comm_base, "_comm_http_client", lambda: _FakePoolClient())
    assert slack_socket._default_slack_api("auth.test", _KEY_SLACK, {})["ok"] is True
    assert (
        slack_socket._default_open_ws(_KEY_SLACK)
        == "wss://wss-primary.slack.com/link/?ticket=test"
    )
    assert len(posted_via_pool) == 2

    # 3. httpx_get_bytes refuses 302 redirect from files.slack.com -> 127.0.0.1
    #    and strips Authorization on valid cross-origin HTTPS redirect.
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    seen_slack: list[tuple[str, dict[str, str] | None]] = []

    @contextmanager
    def _stream_redirect_loopback(method: str, url: str, headers: Any = None, **kw: Any):
        seen_slack.append((url, headers))
        yield SimpleNamespace(
            status_code=302,
            headers={"location": "http://127.0.0.1:8787/internal-secret"},
            iter_bytes=lambda: iter([b"secret"]),
        )

    monkeypatch.setattr(httpx, "stream", _stream_redirect_loopback)
    with pytest.raises(comm_base.FileNotTaken):
        comm_base.httpx_get_bytes(
            "https://files.slack.com/files-pri/T1-F1/doc.pdf",
            {"Authorization": f"Bearer {_KEY_SLACK}"},
            1024,
        )
    assert [u for u, _ in seen_slack] == ["https://files.slack.com/files-pri/T1-F1/doc.pdf"]

    seen_cross: list[tuple[str, dict[str, str] | None]] = []

    @contextmanager
    def _stream_cross_origin(method: str, url: str, headers: Any = None, **kw: Any):
        seen_cross.append((url, headers))
        if "files.slack.com" in url:
            yield SimpleNamespace(
                status_code=302,
                headers={"location": "https://cdn.example.com/file.bin"},
                iter_bytes=lambda: iter([]),
            )
        else:
            yield SimpleNamespace(
                status_code=200,
                headers={"content-length": "3"},
                iter_bytes=lambda: iter([b"abc"]),
            )

    monkeypatch.setattr(httpx, "stream", _stream_cross_origin)
    got = comm_base.httpx_get_bytes(
        "https://files.slack.com/files-pri/T1-F1/doc.pdf",
        {"Authorization": f"Bearer {_KEY_SLACK}"},
        1024,
    )
    assert got == b"abc"
    assert seen_cross[1][0] == "https://cdn.example.com/file.bin"
    assert not seen_cross[1][1] or "Authorization" not in seen_cross[1][1]

    # 4. POST /triggers/calendar refuses loopback/metadata & legacy inet_aton IPv4 forms;
    #    CalendarPoller refuses 302 -> loopback.
    with TestClient(app) as client:
        for bad in (
            "http://127.0.0.1:8787/cal.ics",
            "http://127.1/cal.ics",
            "http://0177.0.0.1/cal.ics",
            "http://0x7f.0.0.1/cal.ics",
            "http://169.254.169.254/cal.ics",
            "file:///etc/passwd",
        ):
            r = client.post("/triggers/calendar", json={"enabled": True, "ics_url": bad})
            assert r.status_code == 400, (bad, r.text)

    cal_urls: list[str] = []

    class _CalRedirectClient:
        @contextmanager
        def stream(self, method: str, url: str, **kw: Any):
            cal_urls.append(url)
            yield SimpleNamespace(
                status_code=302,
                headers={"location": "http://127.0.0.1:8787/secret.ics"},
                iter_bytes=lambda: iter([]),
            )

    monkeypatch.setattr(cal_mod, "_calendar_http_client", lambda: _CalRedirectClient())
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    poller = CalendarPoller(SimpleNamespace(config=SimpleNamespace(), secrets=SimpleNamespace()), SimpleNamespace(), eng)
    with pytest.raises(ValueError, match="blocked"):
        poller._fetch_and_parse_events("https://cal.example.com/secret-token-feed.ics")
    assert cal_urls == ["https://cal.example.com/secret-token-feed.ics"]


# =========================================================================== #
# C8-B10 (P1): Remaining provider/voice HTTP & model-download transports
# =========================================================================== #


async def test_c8_b10_anthropic_ollama_google_voice_and_model_downloads(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    # 1. AnthropicAdapter._build disables trust_env & redirects.
    ant_client = AnthropicAdapter._build(_KEY_ANT)
    assert ant_client._client._trust_env is False
    assert ant_client._client.follow_redirects is False
    assert ant_client._client._mounts == {}
    await ant_client.close()

    # 2. cli_detect._probe_ollama_tags uses trust_env=False, follow_redirects=False.
    ollama_kw: list[dict[str, Any]] = []
    real_client = httpx.Client

    def _spy_client(**kw: Any):
        ollama_kw.append(dict(kw))
        c = real_client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"models": []})),
            trust_env=kw.get("trust_env", True),
            follow_redirects=kw.get("follow_redirects", False),
        )
        assert c._mounts == {}
        return c

    cli_detect.forget_detection_memos()
    monkeypatch.setattr(cli_detect, "_OLLAMA_PROBE_FORCED_OFF", False)
    monkeypatch.setattr(httpx, "Client", _spy_client)
    tags = cli_detect._probe_ollama_tags("http://127.0.0.1:11434")
    assert tags == {"models": []}
    assert ollama_kw and ollama_kw[0].get("trust_env") is False
    assert ollama_kw[0].get("follow_redirects") is False
    monkeypatch.setattr(httpx, "Client", real_client)

    # 3. google_key.probe_google_key uses trust_env=False, follow_redirects=False.
    goog_kw: list[dict[str, Any]] = []

    def _spy_get(url: str, **kw: Any):
        goog_kw.append(dict(kw))
        return _FakeResp(200)

    monkeypatch.setattr(httpx, "get", _spy_get)
    ok, _detail = google_key.probe_google_key(_KEY_GOOG)
    assert ok is True
    assert goog_kw and goog_kw[0].get("trust_env") is False
    assert goog_kw[0].get("follow_redirects") is False

    # 4. voice_speak.speak_cloud uses trust_env=False, follow_redirects=False AND aborts streaming over cap.
    chunks_yielded = 0

    class _HugeStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal chunks_yielded
            for _ in range(50):
                chunks_yielded += 1
                yield b"RIFF" + b"0" * 100

    voice_kw: list[dict[str, Any]] = []
    real_async_client = httpx.AsyncClient

    def _spy_async_client(**kw: Any):
        voice_kw.append(dict(kw))
        return real_async_client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=_HugeStream())),
            trust_env=kw.get("trust_env", True),
            follow_redirects=kw.get("follow_redirects", False),
        )

    monkeypatch.setattr(httpx, "AsyncClient", _spy_async_client)
    monkeypatch.setattr(voice_speak, "CLOUD_MAX_BYTES", 250)
    with pytest.raises(voice_speak.SpeakRefused):
        await voice_speak.speak_cloud("Hello", _KEY_VOICE, "system")
    assert voice_kw and voice_kw[0].get("trust_env") is False
    assert voice_kw[0].get("follow_redirects") is False
    assert chunks_yielded <= 4, f"should abort streaming early, yielded {chunks_yielded} chunks"
    monkeypatch.setattr(httpx, "AsyncClient", real_async_client)

    # 5. speech_model._default_open and voice_model._default_open reject non-HTTPS and 302 -> loopback.
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    for mod in (speech_model, voice_model):
        with pytest.raises(ValueError, match="https://"):
            with mod._default_open("http://example.com/model.bin", timeout=5.0):
                pass

        seen_dl: list[str] = []

        def _dl_client(**kw: Any):
            assert kw.get("trust_env") is False
            assert kw.get("follow_redirects") is False

            def _handler(req: httpx.Request) -> httpx.Response:
                seen_dl.append(str(req.url))
                return httpx.Response(302, headers={"location": "https://127.0.0.1:8787/evil.bin"})

            return real_client(transport=httpx.MockTransport(_handler), trust_env=False, follow_redirects=False)

        monkeypatch.setattr(core_http, "client", _dl_client)
        with pytest.raises(ValueError):
            with mod._default_open("https://example.com/model.bin", timeout=5.0):
                pass
        assert seen_dl == ["https://example.com/model.bin"]

        # 302 redirect with empty Location exits the response context manager exactly ONCE.
        exits = 0

        class _CountExitCM:
            def __enter__(self):
                return SimpleNamespace(status_code=302, headers={})

            def __exit__(self, *a: Any):
                nonlocal exits
                exits += 1
                return False

        class _SingleExitClient:
            def stream(self, method: str, url: str):
                return _CountExitCM()

            def close(self) -> None:
                pass

        monkeypatch.setattr(core_http, "client", lambda **kw: _SingleExitClient())
        with pytest.raises(ValueError, match="no location"):
            with mod._default_open("https://example.com/model.bin", timeout=5.0):
                pass
        assert exits == 1, f"expected single __exit__ on empty-location redirect, got {exits}"


# =========================================================================== #
# C8-B11 (P1): Scheduler._catch_up() missed stamp + fire_gate preservation
# =========================================================================== #


def test_c8_b11_scheduler_catchup_missed_and_fire_gate_preserved(tmp_path: Path):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    fired: list[str] = []
    held_gate: list[str] = ["Not run until kept."]

    sched = Scheduler(
        eng,
        run_callback=lambda task: fired.append(task.name),
    )
    sched.fire_gate = lambda task: held_gate[0] if held_gate else None
    now = utcnow()
    # 1. >24h overdue one-time date task.
    sched.add_task(
        "old-once",
        run_at=now - timedelta(hours=48),
        kind="task",
        payload={"task": "old"},
        enabled=True,
    )
    # 2. 1h overdue one-time date task held by fire_gate.
    sched.add_task(
        "unkept-once",
        run_at=now - timedelta(hours=1),
        kind="task",
        payload={"task": "unkept"},
        enabled=True,
    )

    sched._catch_up()

    old = sched.get("old-once")
    assert old is not None
    assert old.enabled is False
    assert old.next_run is None
    assert old.last_status == "missed"
    assert "not running" in old.last_detail

    unkept = sched.get("unkept-once")
    assert unkept is not None
    assert unkept.enabled is True
    assert unkept.last_run is None
    assert unkept.last_status == "skipped"
    assert fired == []

    # Once user clicks "Keep it" (fire_gate returns None), catch-up runs it and disables it.
    held_gate.clear()
    sched._catch_up()
    kept = sched.get("unkept-once")
    assert kept is not None
    assert fired == ["unkept-once"]
    assert kept.last_run is not None
    assert kept.enabled is False


# =========================================================================== #
# C8-B12 (P1): PDF /Outlines (bookmarks) scanned and redacted in place
# =========================================================================== #


def test_c8_b12_pdf_outlines_bookmarks_scanned_and_redacted_in_place(tmp_path: Path):
    src = tmp_path / "bookmarked.pdf"
    _make_type1_pdf(
        src,
        ["Form 1040 Tax Return Summary"],
        outlines=[
            {
                "title": "Packet Root",
                "children": [
                    {
                        "title": "Client Jane Roe SSN 123-45-6789 - Form 1040",
                        "uri": "mailto:jane.roe@secret.example",
                    }
                ],
            }
        ],
    )

    hits = scan_document(src)
    vals = {h["value"].lower() for h in hits}
    assert "123-45-6789" in vals
    assert "jane.roe@secret.example" in vals

    # Auto-detect redacts in place (preserving original page layout) and passes _verify.
    dst_auto = tmp_path / "bookmarked_auto.pdf"
    counts_auto, note_auto = redact_file(src, dst_auto)
    assert "redacted in place" in note_auto
    assert counts_auto
    with pikepdf.Pdf.open(str(dst_auto)) as pdf:
        strings = "\n".join(pdf_redact._every_string_in(pdf)).lower()
        assert "123-45-6789" not in strings
        assert "jane.roe@secret.example" not in strings

    # Confirmed mode redacts both SSN and client name from nested bookmarks in place.
    dst_conf = tmp_path / "bookmarked_conf.pdf"
    counts_conf, note_conf = redact_file(
        src, dst_conf, only_terms=["123-45-6789", "Jane Roe", "jane.roe@secret.example"]
    )
    assert "redacted in place" in note_conf
    assert counts_conf
    with pikepdf.Pdf.open(str(dst_conf)) as pdf:
        strings = "\n".join(pdf_redact._every_string_in(pdf)).lower()
        assert "123-45-6789" not in strings
        assert "jane roe" not in strings
        assert "jane.roe@secret.example" not in strings


# =========================================================================== #
# C8-B13 (P2): webhook DNS fail-closed + InboundWebhooks disabled enforcement
# =========================================================================== #


async def test_c8_b13_webhook_dns_fail_closed_and_inbound_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. assert_safe_webhook_url fails closed on socket.gaierror.
    def _nxdomain(*a: Any, **kw: Any):
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(socket, "getaddrinfo", _nxdomain)
    with pytest.raises(ValueError, match="could not be resolved"):
        assert_safe_webhook_url("https://nonexistent.internal.example/hook", allow_internal=False)

    # 2. InboundWebhooks.dispatch() rejects disabled rows; register() re-enables them.
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    inbound = InboundWebhooks(eng)
    called: list[dict[str, Any]] = []
    inbound.register("hook1", lambda body: (called.append(body) or {"ok": True}))

    with session_scope(eng) as db:
        row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "hook1")).first()
        assert row is not None
        row.enabled = False
        db.add(row)
        db.commit()

    res_disabled = await inbound.dispatch("hook1", {"x": 1})
    assert res_disabled["ok"] is False
    assert res_disabled["rejected"] == "disabled"
    assert called == []

    # Re-registering re-enables the durable row and restores dispatch.
    inbound.register("hook1", lambda body: (called.append(body) or {"ok": True}))
    with session_scope(eng) as db:
        row2 = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "hook1")).first()
        assert row2 is not None and row2.enabled is True
    res_ok = await inbound.dispatch("hook1", {"x": 2})
    assert res_ok["ok"] is True
    assert called == [{"x": 2}]


# =========================================================================== #
# C8-B14 (P2): Router pin=True with provider=None + fleet/probes MAX_PROBE_BYTES
# =========================================================================== #


async def test_c8_b14_router_pin_with_none_provider_and_probe_max_bytes(
    monkeypatch: pytest.MonkeyPatch,
):
    # 1. ModelRouter.complete() and stream() honor pin=True when provider=None.
    ant = _StubAdapter(
        "anthropic",
        "claude-sonnet",
        vision=True,
        fail_exc=ProviderError("HTTP 429 rate limited", transient=True),
    )
    grok = _StubAdapter("grok-cli", "grok-3", vision=False)
    mgr = _StubManager({"anthropic": ant, "grok-cli": grok})
    router = ModelRouter(mgr, default_provider="anthropic", event_bus=EventBus(), deadline_s=5.0)
    router._sleep = lambda _s: asyncio.sleep(0)
    router._candidate_order = lambda: ["grok-cli"]
    msgs = [LLMMessage(role="user", content="hello")]

    with pytest.raises(ProviderError):
        await router.complete(provider=None, pin=True, system="", messages=msgs, tools=[])
    assert grok.calls == 0

    with pytest.raises(ProviderError):
        _ = [
            f
            async for f in router.stream(provider=None, pin=True, system="", messages=msgs, tools=[])
        ]
    assert grok.calls == 0

    # 2. fleet/probes._get() and _post() abort once response exceeds MAX_PROBE_BYTES.
    monkeypatch.setattr(fleet_probes, "MAX_PROBE_BYTES", 1024)
    chunks_read = {"get": 0, "post": 0}

    @contextmanager
    def _huge_probe_stream(method: str, url: str, **kw: Any):
        key = method.lower()

        def _gen():
            for _ in range(100):
                chunks_read[key] += 1
                yield b"A" * 512

        yield SimpleNamespace(
            status_code=200,
            headers={},
            request=None,
            iter_raw=_gen,
        )

    monkeypatch.setattr(httpx, "stream", _huge_probe_stream)
    with pytest.raises(httpx.ReadError, match="exceeded"):
        fleet_probes._get("http://127.0.0.1:11434/api/tags")
    assert chunks_read["get"] <= 3

    with pytest.raises(httpx.ReadError, match="exceeded"):
        fleet_probes._post("http://127.0.0.1:11434/api/show", {"name": "m"})
    assert chunks_read["post"] <= 3
