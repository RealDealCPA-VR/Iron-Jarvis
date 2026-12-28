"""Cycle 12 Track 12B consolidated regression tests (C12-B1..C12-B14).

Covers all 14 verified findings:
  - C12-B1  (P0): Digitally signed PDF PII (/Type /Sig dict & /Widget /AP nested /FRM -> /n2 XObjects)
  - C12-B2  (P0): .xlsx xl/connections.xml, xl/queryTables/*.xml, xl/richData/*.xml scan, scrub & fail-closed read-back
  - C12-B3  (P0): ReadDocumentTool, ExtractPdfTool & RedactScanTool enforce Client Wall BEFORE vision OCR
  - C12-B4  (P0): ReflexRouter._once_more() enforces rule.local_only and linked Local-only chat confinement
  - C12-B5  (P0): Notifier re-stamps Local-only after _with_chat() & core/events resolves turn_id -> thread_id
  - C12-B6  (P0): PATCH /schedules/{name} preserves monotonic Local-only latch before _understood_for()
  - C12-B7  (P0): /creative/file/{name} & /creative/file-by-path serve .svg with sandbox CSP, nosniff, attachment
  - C12-B8  (P1): OpenAIAdapter._consume_chat_stream() isolates null/omitted/colliding tool-call indices
  - C12-B9  (P1): daemon/routes/documents.py symlink-safe /documents/open + pre-policy UNC blocks + off-loop batch
  - C12-B10 (P1): /agents/remote/{name}/inbound & /agents/task-door/task enforce streaming chunked body-size caps
  - C12-B11 (P1): compare_sheets() reports MAX_ROWS/MAX_COLS truncation honestly & _diff_by_label handles added cols + dups
  - C12-B12 (P1): OpenAI & GrokCli Responses SSE parsers turn response.failed/error into typed ProviderError
  - C12-B13 (P1): GoogleAdapter raises typed ProviderError on abnormal finishReason even with partial text
  - C12-B14 (P2): /creative/transcode URL-encodes ?path=, uses unique temp files; /creative/upload caps base64 pre-decode

Zero secret-shaped literals; zero live services; zero bare sleeps; Windows + Linux portable.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event, EventType, event_is_local_only
from iron_jarvis.core.models import ChatThreadRecord, ChatTurnRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
from iron_jarvis.providers.adapters.google import GoogleAdapter
from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.egress import local_only_now
from iron_jarvis.providers.router import is_transient_error


# =========================================================================== #
# C12-B1 (P0): Signed PDF /Type /Sig dict & nested /Widget /AP -> /FRM -> /n2
# =========================================================================== #


def _make_signed_pdf(dst: Path) -> Path:
    """Build a valid PDF containing page PII plus a /Widget /FT /Sig carrying
    a /V /Type /Sig dict and Adobe/DocuSign-style /AP /N -> /FRM -> /n2 nested
    Form XObjects."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, Pdf, String

    pdf = Pdf.new()
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name.Helvetica,
            Encoding=Name.WinAnsiEncoding,
        )
    )
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    page.Contents = pdf.make_stream(
        b"BT /F1 12 Tf 72 720 Td (Taxpayer SSN 999-88-7777) Tj ET\n"
    )

    # /AP /N -> /FRM -> /n2 nested signature appearance stream hierarchy.
    n2 = pdf.make_stream(
        b"BT /F1 10 Tf 4 10 Td (Digitally signed by Jane 234-56-7890) Tj ET\n"
    )
    n2.Type = Name.XObject
    n2.Subtype = Name.Form
    n2.BBox = Array([0, 0, 220, 40])
    n2.Resources = Dictionary(Font=Dictionary(F1=font))

    frm = pdf.make_stream(b"q /n2 Do Q\n")
    frm.Type = Name.XObject
    frm.Subtype = Name.Form
    frm.BBox = Array([0, 0, 220, 40])
    frm.Resources = Dictionary(XObject=Dictionary(n2=n2))

    ap_n = pdf.make_stream(b"q /FRM Do Q\n")
    ap_n.Type = Name.XObject
    ap_n.Subtype = Name.Form
    ap_n.BBox = Array([0, 0, 220, 40])
    ap_n.Resources = Dictionary(XObject=Dictionary(FRM=frm))

    sig_dict = pdf.make_indirect(
        Dictionary(
            Type=Name.Sig,
            Filter=Name("/Adobe.PPKLite"),
            SubFilter=Name("/adbe.pkcs7.detached"),
            Name=String("Jane Doe (123-45-6789)"),
            Reason=String("Tax return approval"),
            Location=String("Austin, TX"),
            ContactInfo=String("signer.jane@example.org"),
            ByteRange=Array([0, 10, 20, 30]),
            Contents=String(b"\x01\x02signed-cert-jane@example.org\x03"),
        )
    )
    widget = pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            FT=Name.Sig,
            T=String("Signature1"),
            V=sig_dict,
            Rect=Array([72, 600, 292, 640]),
            AP=Dictionary(N=ap_n),
            P=page.obj,
            F=4,
        )
    )
    page.Annots = pdf.make_indirect(Array([widget]))
    pdf.Root.AcroForm = pdf.make_indirect(
        Dictionary(
            Fields=Array([widget]),
            SigFlags=3,
            DR=Dictionary(Font=Dictionary(F1=font)),
        )
    )
    pdf.save(str(dst))
    return dst


def test_c12_b1_signed_pdf_sig_dict_and_nested_ap_xobjects(tmp_path: Path) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    from iron_jarvis.documents.pdf_redact import _every_string_in
    from iron_jarvis.documents.redact import redact_file, scan_document

    src = _make_signed_pdf(tmp_path / "signed_return.pdf")

    # 1. scan_document detects page ITIN plus all 3 signature PII values.
    found_vals = {f["value"] for f in scan_document(src)}
    for expected in (
        "999-88-7777",
        "123-45-6789",
        "234-56-7890",
        "signer.jane@example.org",
    ):
        assert expected in found_vals, f"scan_document missed {expected}: {found_vals}"

    # 2. Auto-detect redact_file removes all 4 values in place and verifies gone.
    dst_auto = tmp_path / "signed_return.auto.pdf"
    counts, note = redact_file(src, dst_auto)
    assert dst_auto.is_file()
    assert "in place" in note.lower()
    assert sum(counts.values()) >= 4, counts
    with pikepdf.Pdf.open(str(dst_auto)) as out_pdf:
        all_strings = "\n".join(_every_string_in(out_pdf)).lower()
        for secret in (
            "999-88-7777",
            "123-45-6789",
            "234-56-7890",
            "signer.jane@example.org",
        ):
            assert secret not in all_strings, f"{secret} survived in auto-redacted PDF"
        # Raw object/stream traversal check (including decompressed streams).
        for obj in out_pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                raw_s = obj.read_bytes().decode("latin-1", errors="ignore").lower()
                for secret in ("999-88-7777", "123-45-6789", "234-56-7890", "signer.jane@example.org"):
                    assert secret not in raw_s

    # 3. Explicit only_terms targeting nested /AP /N -> /FRM -> /n2 succeeds cleanly.
    dst_ap_only = tmp_path / "signed_return.ap_only.pdf"
    counts_ap, _ = redact_file(src, dst_ap_only, only_terms=["234-56-7890"])
    assert dst_ap_only.is_file()
    assert sum(counts_ap.values()) >= 1
    with pikepdf.Pdf.open(str(dst_ap_only)) as out_pdf:
        assert "234-56-7890" not in "\n".join(_every_string_in(out_pdf))


# =========================================================================== #
# C12-B2 (P0): .xlsx connections.xml, queryTables, richData & fail-closed
# =========================================================================== #


def _make_xlsx_with_parts(dst: Path, extra_parts: dict[str, bytes]) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws["A1"] = "Report"
    ws["B1"] = 100
    base = dst.with_name(dst.stem + "_base.xlsx")
    wb.save(str(base))
    with zipfile.ZipFile(str(base), "r") as zin, zipfile.ZipFile(str(dst), "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        for name, data in extra_parts.items():
            zout.writestr(name, data)
    base.unlink(missing_ok=True)
    return dst


def test_c12_b2_xlsx_connections_querytables_richdata_and_fail_closed(tmp_path: Path) -> None:
    from iron_jarvis.documents.redact import redact_file, scan_document

    conn_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<connections xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<connection id="1" name="Conn 456-78-9012" description="Owner 456-78-9012">'
        '<dbPr connection="DSN=Payroll;UID=456-78-9012" command="SELECT 1"/>'
        "</connection></connections>"
    ).encode("utf-8")
    ext_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<externalBook><sheetDataSet><sheetData sheetId="0">'
        '<row r="1"><cell r="A1" t="str"><v>111-22-3333</v></cell></row>'
        "</sheetData></sheetDataSet></externalBook></externalLink>"
    ).encode("utf-8")
    qt_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<queryTable xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        ' name="QT 222-33-4444" connectionId="1">'
        "<queryTableFields><queryTableField id=\"1\" name=\"Field 222-33-4444\"/></queryTableFields>"
        "</queryTable>"
    ).encode("utf-8")
    rich_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<rvData xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata">'
        '<rv s="0"><v>333-44-5555</v></rv>'
        "</rvData>"
    ).encode("utf-8")

    # (a) connections.xml only: scanned AND fails closed in BOTH auto-detect and explicit modes
    # (matching C5-B10 uneditable connections.xml invariant; never certifies copy clean).
    src_conn = _make_xlsx_with_parts(
        tmp_path / "conn_only.xlsx", {"xl/connections.xml": conn_xml}
    )
    assert "456-78-9012" in {f["value"] for f in scan_document(src_conn)}
    dst_conn = tmp_path / "conn_only.out.xlsx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_conn, dst_conn)
    assert not dst_conn.exists()
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_conn, dst_conn, only_terms=["456-78-9012"])
    assert not dst_conn.exists()

    # (b) mixed externalLink + connections.xml: scan finds both and auto-detect fails closed
    # without leaving an output copy containing unredacted connections.xml PII.
    src_mix = _make_xlsx_with_parts(
        tmp_path / "mixed.xlsx",
        {
            "xl/externalLinks/externalLink1.xml": ext_xml,
            "xl/connections.xml": conn_xml,
        },
    )
    mix_found = {f["value"] for f in scan_document(src_mix)}
    assert {"111-22-3333", "456-78-9012"} <= mix_found
    dst_mix = tmp_path / "mixed.out.xlsx"
    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src_mix, dst_mix)
    assert not dst_mix.exists()

    # (c) queryTables/*.xml
    src_qt = _make_xlsx_with_parts(
        tmp_path / "qt.xlsx", {"xl/queryTables/queryTable1.xml": qt_xml}
    )
    assert "222-33-4444" in {f["value"] for f in scan_document(src_qt)}
    dst_qt = tmp_path / "qt.out.xlsx"
    counts_qt, _ = redact_file(src_qt, dst_qt)
    assert counts_qt.get("ssn", 0) >= 1
    with zipfile.ZipFile(str(dst_qt)) as zf:
        assert b"222-33-4444" not in zf.read("xl/queryTables/queryTable1.xml")

    # (d) richData/*.xml
    src_rich = _make_xlsx_with_parts(
        tmp_path / "rich.xlsx", {"xl/richData/rdrichvalue.xml": rich_xml}
    )
    assert "333-44-5555" in {f["value"] for f in scan_document(src_rich)}
    dst_rich = tmp_path / "rich.out.xlsx"
    counts_rich, _ = redact_file(src_rich, dst_rich)
    assert counts_rich.get("ssn", 0) >= 1
    with zipfile.ZipFile(str(dst_rich)) as zf:
        assert b"333-44-5555" not in zf.read("xl/richData/rdrichvalue.xml")

    # (e) Fail-closed post-redaction auto-detect guard on an uneditable unknown XML part.
    unknown_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<vendorData xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<t>789-01-2345</t></vendorData>"
    ).encode("utf-8")
    src_unk = _make_xlsx_with_parts(
        tmp_path / "uneditable_xml.xlsx", {"xl/vendorExt/ext1.xml": unknown_xml}
    )
    dst_unk = tmp_path / "uneditable_xml.out.xlsx"
    with pytest.raises(ValueError):
        redact_file(src_unk, dst_unk)
    assert not dst_unk.exists()


# =========================================================================== #
# C12-B3 (P0): Client Wall blocks BEFORE OCR on ReadDocument/ExtractPdf/RedactScan
# =========================================================================== #


def _make_mixed_client_pdf(dst: Path) -> Path:
    """Page 1: native text naming 'Acme Corp'; Page 2: blank/scanned page."""
    from pikepdf import Dictionary, Name, Pdf

    pdf = Pdf.new()
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name.Helvetica,
            Encoding=Name.WinAnsiEncoding,
        )
    )
    p1 = pdf.add_blank_page(page_size=(612, 792))
    p1.Resources = Dictionary(Font=Dictionary(F1=font))
    p1.Contents = pdf.make_stream(
        b"BT /F1 12 Tf 72 720 Td (Prepared for Acme Corp tax review 2025) Tj ET\n"
    )
    # Page 2 has no text operators (triggers OCR fallback on mixed PDFs).
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(str(dst))
    return dst


def test_c12_b3_client_wall_blocks_before_ocr_in_read_extract_redact_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pikepdf")
    from iron_jarvis.core.config import Config
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.documents import tools as doc_tools
    from iron_jarvis.documents.tools import (
        ExtractPdfTool,
        ReadDocumentTool,
        RedactScanTool,
    )
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients.wall import TurnWall, turn_scope

    engine = make_engine(tmp_path / "wall.db")
    init_db(engine)
    acme_dir = tmp_path / "clients" / "Acme Corp"
    beta_dir = tmp_path / "clients" / "Beta LLC"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    fake_plat = SimpleNamespace(engine=engine, event_bus=None)
    client_store.create(fake_plat, name="Acme Corp", folder=str(acme_dir))
    client_store.create(fake_plat, name="Beta LLC", folder=str(beta_dir))
    # Guardrail #4: always verify load_wall_map (never load_map).
    wmap = client_store.load_wall_map(engine)
    beta_id = next(cid for cid, entry in wmap.names.items() if entry[0] == "Beta LLC")

    outside = tmp_path / "inbox" / "mixed_outside.pdf"
    outside.parent.mkdir(parents=True)
    _make_mixed_client_pdf(outside)

    ocr_calls: list[tuple[str, str, Any]] = []

    async def _spy_with_ocr(path, text, resolver, ctx, *, page_range=None, tool=""):
        ocr_calls.append((tool, Path(path).name, page_range))
        return text, ""

    monkeypatch.setattr(doc_tools, "_with_ocr", _spy_with_ocr)

    cfg = Config(project_root=tmp_path, home=tmp_path / "home")
    ctx = ToolContext(
        workspace=beta_dir,
        session_id="s-wall",
        agent_run_id="r-wall",
        config=cfg,
        event_bus=EventBus(),
        engine=engine,
    )

    async def _drive() -> list[Any]:
        with turn_scope(TurnWall(owner=f"client:{beta_id}")):
            r1 = await ReadDocumentTool().execute({"path": str(outside)}, ctx)
            r2 = await ReadDocumentTool().execute(
                {"path": str(outside), "page_range": "2"}, ctx
            )
            r3 = await ExtractPdfTool().execute({"path": str(outside)}, ctx)
            r4 = await ExtractPdfTool().execute(
                {"path": str(outside), "page_range": "2"}, ctx
            )
            r5 = await RedactScanTool().execute({"path": str(outside)}, ctx)
            return [r1, r2, r3, r4, r5]

    results = asyncio.run(_drive())
    for idx, res in enumerate(results):
        assert res.ok is False, f"case {idx} should be blocked by Client Wall: {res}"
    assert ocr_calls == [], f"OCR invoked before Client Wall rejection: {ocr_calls}"


# =========================================================================== #
# C12-B4 (P0): ReflexRouter._once_more() enforces Local-only confinement
# =========================================================================== #


def test_c12_b4_reflex_once_more_honors_rule_and_chat_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.reflex.models import ReflexRule
    from iron_jarvis.reflex.router import ReflexRouter
    from iron_jarvis.workflows import engine as wf_engine_mod
    from iron_jarvis.workflows import store as wf_store_mod

    engine = make_engine(tmp_path / "reflex.db")
    init_db(engine)

    # Create a Local-only chat thread for Case 4b.
    with session_scope(engine) as db:
        th = ChatThreadRecord(
            id="chat_lo_c12b4",
            title="Private Tax Thread",
            setup_json=json.dumps({"local_only": True}),
        )
        db.add(th)
        db.commit()

    # Case 4a: rule.local_only=True -> schedule retry must run with local_only_now() == True.
    sched_obs: list[tuple[str, bool]] = []

    class _FakeScheduler:
        def get(self, name: str):
            return SimpleNamespace(
                name=name,
                kind="task",
                decoded_payload=lambda: {"task": "run local", "mode": "live"},
            )

        def wait_until_idle(self, name: str, timeout: float) -> bool:
            return True

        async def run_now(self, name: str) -> None:
            sched_obs.append((name, local_only_now()))

    pending_tasks: list[asyncio.Task[Any]] = []
    platform = SimpleNamespace(engine=engine, scheduler=_FakeScheduler())
    router = ReflexRouter(platform, orchestrator=SimpleNamespace())
    router._launch = lambda coro, _label: pending_tasks.append(asyncio.create_task(coro))  # type: ignore[method-assign]

    rule_sched = ReflexRule(
        id="r-sched-lo",
        name="retry-local-sched",
        source="run_ended",
        action="session",
        target="default",
        start_json=json.dumps({"again": True}),
        local_only=True,
    )

    # Case 4b: rule linked to Local-only chat -> workflow retry must set wf.local_only=True & local_only_now()==True.
    wf_obs: list[tuple[str, bool]] = []

    class _FakeWFStore:
        def __init__(self, _eng: Any) -> None:
            pass

        def load_def(self, name: str) -> Any:
            return SimpleNamespace(name=name, local_only=False, steps=[])

    class _FakeWFEngine:
        def __init__(self, _p: Any, _o: Any) -> None:
            pass

        def create_record(self, wf: Any, *, started_by: str = "") -> Any:
            wf_obs.append(("create_record.wf.local_only", bool(wf.local_only)))
            return SimpleNamespace(id="wfrun-c12b4")

        async def run_record(self, run: Any, wf: Any) -> None:
            wf_obs.append(("run_record.local_only_now", local_only_now()))

    monkeypatch.setattr(wf_store_mod, "WorkflowStore", _FakeWFStore)
    monkeypatch.setattr(wf_engine_mod, "WorkflowEngine", _FakeWFEngine)

    rule_wf = ReflexRule(
        id="r-wf-lo",
        name="retry-chat-lo-wf",
        source="run_ended",
        action="session",
        target="default",
        start_json=json.dumps({"again": True, "what": "workflow"}),
        local_only=False,
        chat_thread_id="chat_lo_c12b4",
    )

    async def _run_both() -> tuple[str, str]:
        msg_a = await router._once_more(
            rule_sched,
            {"ended_kind": "schedule", "ended_name": "secret-sched", "local_only": ""},
        )
        msg_b = await router._once_more(
            rule_wf,
            {"ended_kind": "workflow", "ended_name": "nightly-sync", "local_only": ""},
        )
        if pending_tasks:
            await asyncio.gather(*pending_tasks)
        return msg_a, msg_b

    msg_a, msg_b = asyncio.run(_run_both())
    assert "secret-sched" in msg_a
    assert "nightly-sync" in msg_b
    assert sched_obs == [("secret-sched", True)], sched_obs
    assert wf_obs == [
        ("create_record.wf.local_only", True),
        ("run_record.local_only_now", True),
    ], wf_obs


# =========================================================================== #
# C12-B5 (P0): Notifier never leaks Local-only chat_title via turn_id
# =========================================================================== #


def test_c12_b5_notifier_redacts_local_only_chat_title_from_turn_id(
    tmp_path: Path,
) -> None:
    from iron_jarvis.comm.base import Channel
    from iron_jarvis.comm.notifier import Notifier
    from iron_jarvis.daemon import durable_turns as dt

    engine = make_engine(tmp_path / "notif.db")
    init_db(engine)
    secret_title = "CONFIDENTIAL M&A Deal Project Orion"
    tid = "chat_secret_orion"
    with session_scope(engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title=secret_title,
                setup_json=json.dumps({"local_only": True}),
            )
        )
        db.add(ChatTurnRecord(id="turn_db_only", thread_id=tid, status="error"))
        db.commit()

    # 1. event_is_local_only resolves persisted turn_id -> thread_id.
    assert event_is_local_only(
        {"type": EventType.PROVIDER_FAILED, "payload": {"turn_id": "turn_db_only"}},
        engine,
    ) is True

    class _SpyChannel(Channel):
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.config: dict[str, Any] = {}

        def send(self, message: str, **_kw: Any) -> dict[str, Any]:
            self.sent.append(message)
            return {"ok": True}

    ch = _SpyChannel()
    notifier = Notifier(event_types={EventType.PROVIDER_FAILED})
    notifier.engine = engine
    notifier.add_channel("telegram", ch)

    # 2. Case 5a: direct on_event when live turn is already linked to Local-only chat
    #    (not held because turn already finished or after_turn returns False).
    class _FinishedLiveTurn:
        def __init__(self, turn_id: str, thread_id: str, eng: Any) -> None:
            self.turn_id = turn_id
            self.thread_id = thread_id
            self.engine = eng
            self.surface = "chat"
            self._hooks: list[Any] = []

        def looked_at(self) -> bool:
            return False

        def on_end(self, hook: Any) -> None:
            self._hooks.append(hook)

        def finish_error(self) -> None:
            hooks = list(self._hooks)
            self._hooks.clear()
            for h in hooks:
                h("error", False)

    turn_a = _FinishedLiveTurn("turn_live_a", tid, engine)
    turn_b = _FinishedLiveTurn("turn_live_b", "", engine)  # linked LATER before error end
    dt._LIVE["turn_live_a"] = turn_a  # type: ignore[assignment]
    dt._LIVE["turn_live_b"] = turn_b  # type: ignore[assignment]
    try:
        # event_is_local_only also catches live _LIVE[turn_id] before DB persist.
        assert event_is_local_only(
            {"type": EventType.PROVIDER_FAILED, "payload": {"turn_id": "turn_live_a"}},
            engine,
        ) is True

        # Case 5a: on_event with turn_id held and then finishing in error.
        ev_a = Event(
            type=EventType.PROVIDER_FAILED,
            payload={
                "turn_id": "turn_live_a",
                "provider": "ollama",
                "error": "ConnectionRefusedError: refused",
            },
        )
        notifier.on_event(ev_a)
        turn_a.finish_error()
        notifier.flush(timeout=5.0)

        # Case 5b: enqueue_event BEFORE thread_id is linked (link_later), then linked to
        # Local-only chat before turn ends in error.
        ev_b = Event(
            type=EventType.PROVIDER_FAILED,
            payload={
                "turn_id": "turn_live_b",
                "provider": "ollama",
                "error": "ConnectionRefusedError: refused",
            },
        )
        notifier.enqueue_event(ev_b)
        turn_b.thread_id = tid
        turn_b.finish_error()
        notifier.flush(timeout=5.0)

        # Case 5c: unheld turn_id (not in _LIVE, only DB/with_chat): remove from _LIVE after linking.
        ev_c = Event(
            type=EventType.PROVIDER_FAILED,
            payload={
                "turn_id": "turn_db_only",
                "provider": "ollama",
                "error": "ConnectionRefusedError: refused",
            },
        )
        notifier.on_event(ev_c)
        notifier.flush(timeout=5.0)
    finally:
        dt._LIVE.pop("turn_live_a", None)
        dt._LIVE.pop("turn_live_b", None)
        notifier.close(timeout=5.0)

    assert len(ch.sent) == 3, f"expected 3 title-only alerts, got: {ch.sent}"
    for msg in ch.sent:
        assert secret_title not in msg, f"Local-only chat title leaked: {msg!r}"
        assert "Project Orion" not in msg, f"Local-only chat title leaked: {msg!r}"


# =========================================================================== #
# C12-B6 (P0): PATCH /schedules/{name} preserves Local-only before understand
# =========================================================================== #


def test_c12_b6_patch_schedule_preserves_local_only_before_understand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.capability_search import task_step as ts

    seen: list[dict[str, Any]] = []

    async def _spy_understand(platform, task, provider, model, *, local_only=False):
        seen.append({"task": task, "local_only": local_only})
        return None, None

    monkeypatch.setattr(ts, "understand", _spy_understand)

    with TestClient(create_app(str(tmp_path))) as client:
        r_add = client.post(
            "/schedules",
            json={
                "name": "lo-sched",
                "cron": "0 9 * * *",
                "kind": "task",
                "payload": {"task": "Initial local task", "local_only": True},
            },
        )
        assert r_add.status_code == 200, r_add.text

        # Attempt 1: payload_unset=["local_only"] alongside a new task.
        r_p1 = client.patch(
            "/schedules/lo-sched",
            json={
                "payload_unset": ["local_only"],
                "payload_set": {"task": "Summarize secret M&A folder"},
            },
        )
        assert r_p1.status_code == 200, r_p1.text
        assert json.loads(r_p1.json()["payload_json"]).get("local_only") is True

        # Attempt 2: payload_set={"local_only": False} alongside a new task.
        r_p2 = client.patch(
            "/schedules/lo-sched",
            json={
                "payload_set": {
                    "local_only": False,
                    "task": "Audit confidential tax folder",
                }
            },
        )
        assert r_p2.status_code == 200, r_p2.text
        assert json.loads(r_p2.json()["payload_json"]).get("local_only") is True

    assert len(seen) == 3, seen
    assert all(call["local_only"] is True for call in seen), seen


# =========================================================================== #
# C12-B7 (P0): .svg served with sandbox CSP, nosniff, and attachment disposition
# =========================================================================== #


def test_c12_b7_creative_svg_served_with_sandbox_csp_nosniff_attachment(
    tmp_path: Path,
) -> None:
    svg_bytes = (
        b'<svg xmlns="http://www.w3.org/2000/svg">'
        b"<script>window.__xss=1</script><circle r='5'/></svg>"
    )
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fakepixels" * 16

    with TestClient(create_app(str(tmp_path))) as client:
        # 1. Uploaded SVG served via /creative/file/{name}
        up = client.post(
            "/creative/upload",
            json={
                "filename": "hero.svg",
                "content_b64": base64.b64encode(svg_bytes).decode(),
            },
        )
        assert up.status_code == 200, up.text
        name = up.json()["name"]
        r_gal = client.get(f"/creative/file/{name}")
        assert r_gal.status_code == 200
        csp = r_gal.headers.get("content-security-policy", "")
        assert "default-src 'none'" in csp and "sandbox" in csp, csp
        assert r_gal.headers.get("x-content-type-options", "").lower() == "nosniff"
        assert "attachment" in r_gal.headers.get("content-disposition", "").lower()

        # 2. Local SVG served via /creative/file-by-path
        local_svg = tmp_path / "vector.svg"
        local_svg.write_bytes(svg_bytes)
        r_path = client.get("/creative/file-by-path", params={"path": str(local_svg)})
        assert r_path.status_code == 200
        csp2 = r_path.headers.get("content-security-policy", "")
        assert "default-src 'none'" in csp2 and "sandbox" in csp2, csp2
        assert r_path.headers.get("x-content-type-options", "").lower() == "nosniff"
        assert "attachment" in r_path.headers.get("content-disposition", "").lower()

        # 3. Raster PNG still serves inline (no attachment) with nosniff.
        local_png = tmp_path / "ok.png"
        local_png.write_bytes(png_bytes)
        r_png = client.get("/creative/file-by-path", params={"path": str(local_png)})
        assert r_png.status_code == 200
        assert r_png.headers.get("x-content-type-options", "").lower() == "nosniff"
        assert "attachment" not in r_png.headers.get("content-disposition", "").lower()


# =========================================================================== #
# C12-B8 (P1): OpenAIAdapter._consume_chat_stream() null/omitted/colliding indices
# =========================================================================== #


class _FakeAsyncSSEResp:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


def _chat_sse_lines(chunks: list[dict[str, Any]]) -> list[str]:
    lines = ["data: " + json.dumps(c) for c in chunks]
    lines.append("data: [DONE]")
    return lines


def test_c12_b8_openai_chat_stream_tool_index_normalization() -> None:
    adapter = OpenAIAdapter(api_key="test-key", model="gpt-test")

    async def _run_case(chunks: list[dict[str, Any]]):
        frames = [
            f
            async for f in adapter._consume_chat_stream(
                _FakeAsyncSSEResp(_chat_sse_lines(chunks))
            )
        ]
        return frames[-1]["response"]

    # Case A: index: null followed by index: 0 (previously crashed with TypeError in sorted()).
    res_a = asyncio.run(
        _run_case(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": None,
                                        "id": "call_1",
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path":"important.docx"}',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_2",
                                        "function": {
                                            "name": "delete_file",
                                            "arguments": '{"path":"scratch.tmp"}',
                                        },
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
            ]
        )
    )
    assert [(c.id, c.name, c.arguments) for c in res_a.tool_calls] == [
        ("call_1", "read_file", {"path": "important.docx"}),
        ("call_2", "delete_file", {"path": "scratch.tmp"}),
    ]

    # Case B: two distinct calls both with index: null.
    res_b = asyncio.run(
        _run_case(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": None,
                                        "id": "call_a",
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path":"a.txt"}',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": None,
                                        "id": "call_b",
                                        "function": {
                                            "name": "delete_file",
                                            "arguments": '{"path":"b.tmp"}',
                                        },
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
            ]
        )
    )
    assert [(c.id, c.name, c.arguments) for c in res_b.tool_calls] == [
        ("call_a", "read_file", {"path": "a.txt"}),
        ("call_b", "delete_file", {"path": "b.tmp"}),
    ]

    # Case C: two distinct calls both omitting "index", with split continuation chunks.
    res_c = asyncio.run(
        _run_case(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "function": {"name": "read_file", "arguments": '{"path":'},
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"function": {"arguments": '"important.docx"}'}}
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "id": "call_2",
                                        "function": {
                                            "name": "delete_file",
                                            "arguments": '{"path":"scratch.tmp"}',
                                        },
                                    }
                                ]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
            ]
        )
    )
    assert [(c.id, c.name, c.arguments) for c in res_c.tool_calls] == [
        ("call_1", "read_file", {"path": "important.docx"}),
        ("call_2", "delete_file", {"path": "scratch.tmp"}),
    ]

    # Case D (review fix): Call 1 omits id (id=""), Call 2 sends index: 0 + id="call_2"
    # (and also when both send index: 0). Neither call is dropped or cross-wired.
    for first_idx in (None, 0):
        res_d = asyncio.run(
            _run_case(
                [
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": first_idx,
                                            "id": "",
                                            "function": {
                                                "name": "read_file",
                                                "arguments": '{"path":"important.docx"}',
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_2",
                                            "function": {
                                                "name": "delete_file",
                                                "arguments": '{"path":"scratch.tmp"}',
                                            },
                                        }
                                    ]
                                },
                                "finish_reason": "tool_calls",
                            }
                        ]
                    },
                ]
            )
        )
        assert [(c.id, c.name, c.arguments) for c in res_d.tool_calls] == [
            ("", "read_file", {"path": "important.docx"}),
            ("call_2", "delete_file", {"path": "scratch.tmp"}),
        ], f"first_idx={first_idx}: {res_d.tool_calls}"


# =========================================================================== #
# C12-B9 (P1): documents.py symlink-safe open, pre-policy UNC block & off-loop
# =========================================================================== #


def test_c12_b9_documents_open_symlink_and_unc_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.routes import documents as doc_routes

    opened: list[str] = []
    monkeypatch.setattr(doc_routes, "_open_native", lambda p: opened.append(p))

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    payload = allowed / "payload.bat"
    payload.write_text("@echo off\r\necho pwned\r\n", encoding="utf-8")
    link = allowed / "invoice.pdf"

    symlink_created = False
    try:
        os.symlink(str(payload), str(link))
        symlink_created = True
    except OSError:
        # Windows without Developer Mode/SeCreateSymbolicLinkPrivilege: create a
        # real .pdf file and simulate symlink resolution to payload.bat.
        link.write_bytes(b"%PDF-1.4\n")
        orig_resolve = Path.resolve

        def _fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == link:
                return orig_resolve(payload, strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)

    with TestClient(create_app(str(tmp_path / "home"))) as client:
        r_open = client.post("/documents/open", json={"path": str(link)})
        assert r_open.status_code == 415, (symlink_created, r_open.text)
        assert opened == []

    # Now test UNC pre-policy refusal with strict allowlist and zero resolve/is_dir probes.
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed))
    unc_probes: list[tuple[str, str]] = []
    real_resolve = Path.resolve
    real_is_dir = Path.is_dir

    def _spy_resolve(self: Path, strict: bool = False) -> Path:
        s = str(self)
        if "169.254.169.254" in s:
            unc_probes.append(("resolve", s))
        return real_resolve(self, strict=strict)

    def _spy_is_dir(self: Path) -> bool:
        s = str(self)
        if "169.254.169.254" in s:
            unc_probes.append(("is_dir", s))
        return real_is_dir(self)

    monkeypatch.setattr(Path, "resolve", _spy_resolve)
    monkeypatch.setattr(Path, "is_dir", _spy_is_dir)

    unc_file = r"\\169.254.169.254\share\secret.pdf"
    unc_dir = r"\\169.254.169.254\share\docs"
    with TestClient(create_app(str(tmp_path / "home2"))) as client:
        r_sc = client.post(
            "/documents/save-copy",
            json={"source": unc_file, "dest_dir": str(allowed)},
        )
        r_rs = client.post("/documents/redact/scan", json={"path": unc_file})
        r_ra = client.post(
            "/documents/redact/apply",
            json={"path": unc_file, "terms": ["123-45-6789"]},
        )
        r_bp = client.post("/documents/batch/preview", json={"folder": unc_dir})
        r_br = client.post("/documents/batch", json={"folder": unc_dir})
        for label, resp in (
            ("save-copy", r_sc),
            ("redact/scan", r_rs),
            ("redact/apply", r_ra),
            ("batch/preview", r_bp),
            ("batch", r_br),
        ):
            assert resp.status_code == 403, f"{label}: {resp.status_code} {resp.text}"

    assert unc_probes == [], f"UNC path was probed before policy refusal: {unc_probes}"

    # Verify documents_batch_run runs fs_read_ok / _batch_folder off the asyncio event loop.
    real_fs_read_ok = doc_routes.fs_read_ok
    fs_check_in_loop: list[bool] = []

    def _spy_fs_read_ok(path_arg: Any) -> tuple[bool, str]:
        try:
            asyncio.get_running_loop()
            fs_check_in_loop.append(True)
        except RuntimeError:
            fs_check_in_loop.append(False)
        return real_fs_read_ok(path_arg)

    monkeypatch.setattr(doc_routes, "fs_read_ok", _spy_fs_read_ok)
    missing_dir = allowed / "does_not_exist_c12b9"
    with TestClient(create_app(str(tmp_path / "home3"))) as client:
        r_miss = client.post("/documents/batch", json={"folder": str(missing_dir)})
        assert r_miss.status_code == 404
    assert fs_check_in_loop and all(in_loop is False for in_loop in fs_check_in_loop), fs_check_in_loop


# =========================================================================== #
# C12-B10 (P1): Streaming body-size caps on /inbound and /task-door/task
# =========================================================================== #


def test_c12_b10_remote_inbound_and_task_door_chunked_streaming_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.agents import task_door as td
    from iron_jarvis.daemon.routes import agents_remote as ar_mod

    monkeypatch.setattr(ar_mod, "_INBOUND_MAX_BODY_BYTES", 512)
    monkeypatch.setattr(td, "TASK_MAX_BODY_BYTES", 512)

    app = create_app(str(tmp_path))
    platform = app.state.platform
    # Register a remote agent with inbound enabled.
    with TestClient(app) as client:
        r_reg = client.post(
            "/agents/remote",
            json={
                "name": "partner-a",
                "base_url": "http://127.0.0.1:19999",
                "dialect": "http-task",
            },
        )
        assert r_reg.status_code == 200, r_reg.text
        r_in = client.post("/agents/remote/partner-a/inbound/enable")
        assert r_in.status_code == 200, r_in.text
        inbound_token = r_in.json()["token"]

        r_td = client.post("/agents/task-door/enable", json={"caller": "peer-box"})
        assert r_td.status_code == 200, r_td.text
        door_token = r_td.json()["token"]

    async def _send_chunked(path: str, token: str, chunks: list[bytes]) -> tuple[int, dict[str, Any], int]:
        consumed = 0
        idx = 0
        status_code = 0
        body_parts: list[bytes] = []

        async def receive() -> dict[str, Any]:
            nonlocal consumed, idx
            if idx < len(chunks):
                ch = chunks[idx]
                idx += 1
                consumed += 1
                return {
                    "type": "http.request",
                    "body": ch,
                    "more_body": idx < len(chunks),
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg: dict[str, Any]) -> None:
            nonlocal status_code
            if msg["type"] == "http.response.start":
                status_code = msg["status"]
            elif msg["type"] == "http.response.body":
                body_parts.append(msg.get("body", b""))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            # Deliberately omit Content-Length (chunked transfer encoding).
            "headers": [
                (b"host", b"127.0.0.1:8787"),
                (b"content-type", b"application/json"),
                (b"authorization", f"Bearer {token}".encode("ascii")),
            ],
            "client": ("127.0.0.1", 55555),
            "server": ("127.0.0.1", 8787),
        }
        await app(scope, receive, send)
        raw_out = b"".join(body_parts)
        return status_code, json.loads(raw_out.decode("utf-8")), consumed

    # Build 11 chunks of 512 bytes each (5632 bytes total, cap is 512 bytes).
    chunks = [b'{"conversation_id":"c1","message":"' + b"A" * 477] + [b"A" * 512] * 9 + [b'"}']
    st_in, body_in, n_in = asyncio.run(
        _send_chunked("/agents/remote/partner-a/inbound", inbound_token, chunks)
    )
    assert st_in == 413, (st_in, body_in)
    assert n_in <= 2, f"/inbound should abort on the crossing chunk, consumed {n_in} chunks"

    chunks_td = [b'{"task":"' + b"B" * 503] + [b"B" * 512] * 9 + [b'"}']
    st_td, body_td, n_td = asyncio.run(
        _send_chunked("/agents/task-door/task", door_token, chunks_td)
    )
    assert st_td == 413, (st_td, body_td)
    assert n_td <= 2, f"/task-door/task should abort on the crossing chunk, consumed {n_td} chunks"
    assert platform is not None


# =========================================================================== #
# C12-B11 (P1): compare_sheets() truncation honesty & _diff_by_label fixes
# =========================================================================== #


def _write_xlsx(path: Path, rows: list[list[Any]], sheet: str = "Ledger") -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    wb.save(str(path))
    return path


def test_c12_b11_compare_sheets_truncation_and_label_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.documents import compare as cmp_mod

    # 1. Row cap hit: difference beyond MAX_ROWS must report truncated=True, identical=False.
    monkeypatch.setattr(cmp_mod, "MAX_ROWS", 10)
    rows_a = [[f"R{i}", i * 10] for i in range(14)]
    rows_b = [list(r) for r in rows_a]
    rows_b[12][1] = 99999
    fa = _write_xlsx(tmp_path / "rows_a.xlsx", rows_a)
    fb = _write_xlsx(tmp_path / "rows_b.xlsx", rows_b)
    res_rows = cmp_mod.compare_sheets(fa, fb)
    assert res_rows["truncated"] is True
    assert res_rows["identical"] is False
    rep_rows = cmp_mod.render_report(res_rows)
    assert "no differences" not in rep_rows.lower()
    assert "stopped at row 10" in rep_rows.lower()

    # 2. Column cap hit: difference beyond MAX_COLS must report truncated=True, identical=False.
    monkeypatch.setattr(cmp_mod, "MAX_ROWS", 5000)
    monkeypatch.setattr(cmp_mod, "MAX_COLS", 5)
    col_a = [[f"C{c}" for c in range(8)], [1, 2, 3, 4, 5, 6, 7, 8]]
    col_b = [[f"C{c}" for c in range(8)], [1, 2, 3, 4, 5, 6, 999, 8]]
    ca = _write_xlsx(tmp_path / "cols_a.xlsx", col_a)
    cb = _write_xlsx(tmp_path / "cols_b.xlsx", col_b)
    res_cols = cmp_mod.compare_sheets(ca, cb)
    assert res_cols["truncated"] is True
    assert res_cols["identical"] is False
    rep_cols = cmp_mod.render_report(res_cols)
    assert "no differences" not in rep_cols.lower()
    assert "stopped at column 5" in rep_cols.lower()

    # 3. _diff_by_label detects both added columns in B and modified duplicate label rows.
    monkeypatch.setattr(cmp_mod, "MAX_COLS", 200)
    led_a = _write_xlsx(
        tmp_path / "led_a.xlsx",
        [
            ["Account", "Amount"],
            ["Cash", 100],
            ["Cash", 200],
            ["Payroll", 500],
        ],
    )
    led_b = _write_xlsx(
        tmp_path / "led_b.xlsx",
        [
            ["Account", "Amount", "FraudBonus"],
            ["Cash", 100, None],
            ["Cash", 275, 5000],
            ["Payroll", 500, None],
        ],
    )
    res_lbl = cmp_mod.compare_sheets(led_a, led_b, label_column="Account")
    assert res_lbl["identical"] is False
    cell_changes = [c for c in res_lbl["changes"] if c["kind"] == "cell"]
    assert any(
        c["row"] == "Cash #2" and c["column"] == "Amount" and c["after"] == "275"
        for c in cell_changes
    ), cell_changes
    assert any(
        c["row"] == "Cash #2" and c["column"] == "FraudBonus" and c["after"] == "5000"
        for c in cell_changes
    ), cell_changes
    rep_lbl = cmp_mod.render_report(res_lbl)
    assert "Cash #2" in rep_lbl and "FraudBonus" in rep_lbl

    # 4 (review fix a): literal "Cash #2" row never overwrites 2nd duplicate "Cash" row.
    lit_a = _write_xlsx(
        tmp_path / "lit_a.xlsx",
        [
            ["Account", "Amount"],
            ["Cash", 100],
            ["Cash", 200],
            ["Cash #2", 300],
        ],
    )
    lit_b = _write_xlsx(
        tmp_path / "lit_b.xlsx",
        [
            ["Account", "Amount"],
            ["Cash", 100],
            ["Cash", 999],
            ["Cash #2", 300],
        ],
    )
    res_lit = cmp_mod.compare_sheets(lit_a, lit_b, label_column="Account")
    assert res_lit["identical"] is False
    assert len(res_lit["changes"]) == 1, res_lit["changes"]
    assert res_lit["changes"][0]["before"] == "200"
    assert res_lit["changes"][0]["after"] == "999"

    # 5 (review fix b): duplicate column headers pair in order instead of scrambling.
    dupcol_a = _write_xlsx(
        tmp_path / "dupcol_a.xlsx",
        [
            ["Account", "Amount", "Amount"],
            ["Cash", 100, 200],
        ],
    )
    dupcol_b = _write_xlsx(
        tmp_path / "dupcol_b.xlsx",
        [
            ["Account", "Amount", "Amount"],
            ["Cash", 999, 200],
        ],
    )
    res_dupcol = cmp_mod.compare_sheets(dupcol_a, dupcol_b, label_column="Account")
    assert res_dupcol["identical"] is False
    assert len(res_dupcol["changes"]) == 1, res_dupcol["changes"]
    assert res_dupcol["changes"][0]["before"] == "100"
    assert res_dupcol["changes"][0]["after"] == "999"


# =========================================================================== #
# C12-B12 (P1): OpenAI & GrokCli Responses SSE response.failed & error events
# =========================================================================== #


def _responses_failed_sse(
    event_type: str, err_payload: dict[str, Any], pad_chars: int = 400
) -> str:
    created = {
        "type": "response.created",
        "response": {
            "id": "resp_c12b12",
            "status": "in_progress",
            "metadata": {"pad": "x" * pad_chars},
        },
    }
    if event_type == "response.failed":
        terminal = {
            "type": "response.failed",
            "response": {
                "id": "resp_c12b12",
                "status": "failed",
                "error": err_payload,
            },
        }
    else:
        terminal = {"type": "error", "error": err_payload}
    return (
        f"event: response.created\ndata: {json.dumps(created)}\n\n"
        f"event: {event_type}\ndata: {json.dumps(terminal)}\n\n"
    )


@pytest.mark.parametrize(
    ("event_type", "err_payload", "want_transient", "want_status"),
    [
        (
            "response.failed",
            {"code": "rate_limit_exceeded", "message": "Too many requests per minute"},
            True,
            429,
        ),
        (
            "error",
            {"type": "server_error", "code": "server_error", "message": "Backend unavailable"},
            True,
            503,
        ),
        (
            "response.failed",
            {"code": "context_length_exceeded", "message": "Input exceeds context window"},
            False,
            400,
        ),
    ],
)
def test_c12_b12_responses_sse_failed_and_error_classification(
    event_type: str,
    err_payload: dict[str, Any],
    want_transient: bool,
    want_status: int,
) -> None:
    sse = _responses_failed_sse(event_type, err_payload)
    expected_msg = err_payload["message"]

    # 1. OpenAIAdapter._parse_sse
    with pytest.raises(ProviderError) as ei1:
        OpenAIAdapter._parse_sse(sse)
    assert expected_msg in str(ei1.value)
    assert ei1.value.status_code == want_status
    assert is_transient_error(ei1.value) is want_transient

    # 2. OpenAIAdapter._consume_responses_stream
    adapter = OpenAIAdapter(api_key="test-key", model="gpt-test")

    async def _drain():
        return [
            f
            async for f in adapter._consume_responses_stream(
                _FakeAsyncSSEResp(sse.splitlines())
            )
        ]

    with pytest.raises(ProviderError) as ei2:
        asyncio.run(_drain())
    assert expected_msg in str(ei2.value)
    assert ei2.value.status_code == want_status
    assert is_transient_error(ei2.value) is want_transient

    # 3. GrokCliAdapter._parse_sse
    with pytest.raises(ProviderError) as ei3:
        GrokCliAdapter._parse_sse(sse)
    assert expected_msg in str(ei3.value)
    assert ei3.value.status_code == want_status
    assert is_transient_error(ei3.value) is want_transient


# =========================================================================== #
# C12-B13 (P1): GoogleAdapter raises on abnormal finishReason with partial text
# =========================================================================== #


class _GoogleStreamCM:
    def __init__(self, resp: Any) -> None:
        self._resp = resp

    async def __aenter__(self) -> Any:
        return self._resp

    async def __aexit__(self, *a: Any) -> bool:
        return False


class _GoogleFakeHTTP:
    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self._chunks = chunks
        self.posts: list[Any] = []

    def stream(self, method: str, url: str, *, headers=None, json=None):  # noqa: A002
        lines = ["data: " + __import__("json").dumps(c) for c in self._chunks]
        return _GoogleStreamCM(_FakeAsyncSSEResp(lines))

    async def post(self, url: str, *, headers=None, json=None):  # noqa: A002
        self.posts.append(url)
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {})


@pytest.mark.parametrize(
    ("finish_reason", "want_transient"),
    [
        ("MALFORMED_FUNCTION_CALL", True),
        ("UNEXPECTED_TOOL_CALL", True),
        ("RECITATION", False),
        ("OTHER", False),
        ("LANGUAGE", False),
    ],
)
def test_c12_b13_google_abnormal_finish_reason_with_partial_text_raises(
    finish_reason: str, want_transient: bool
) -> None:
    # 1. GoogleAdapter._parse()
    body = {
        "candidates": [
            {
                "content": {"parts": [{"text": "Let me look that up for you."}]},
                "finishReason": finish_reason,
            }
        ],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 7},
    }
    with pytest.raises(ProviderError) as ei_parse:
        GoogleAdapter._parse(body)
    assert finish_reason in str(ei_parse.value)
    assert is_transient_error(ei_parse.value) is want_transient

    # 2. GoogleAdapter.stream()
    http = _GoogleFakeHTTP(
        [
            {"candidates": [{"content": {"parts": [{"text": "Let me check the ledger."}]}}]},
            {
                "candidates": [
                    {"content": {"parts": []}, "finishReason": finish_reason}
                ]
            },
        ]
    )
    adapter = GoogleAdapter(api_key="test-google-key", http=http)

    async def _collect():
        return [
            f
            async for f in adapter.stream(
                system="",
                messages=[LLMMessage(role="user", content="check ledger")],
                tools=[],
            )
        ]

    with pytest.raises(ProviderError) as ei_stream:
        asyncio.run(_collect())
    assert finish_reason in str(ei_stream.value)
    assert is_transient_error(ei_stream.value) is want_transient
    assert http.posts == [], "abnormal stream finish must not silently re-POST complete()"


# =========================================================================== #
# C12-B14 (P2): creative transcode URL encoding, unique temp file, upload cap
# =========================================================================== #


def test_c12_b14_creative_transcode_url_encoding_unique_tmp_and_upload_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.creative import service as creative_svc
    from iron_jarvis.daemon import app as daemon_app

    monkeypatch.setattr(creative_svc, "ffmpeg_exe", lambda: "fake-ffmpeg")
    transcode_dsts: list[Path] = []

    def _fake_transcode(src: Path, dst: Path) -> Path:
        transcode_dsts.append(dst)
        dst.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"playable-bytes")
        return dst

    monkeypatch.setattr(creative_svc, "transcode_to_playable", _fake_transcode)

    with TestClient(create_app(str(tmp_path))) as client:
        # 1. Local file containing #, &, % characters -> returned URL works verbatim!
        vids = tmp_path / "videos"
        vids.mkdir()
        weird = vids / "clip #1 & 50%.mp4"
        weird.write_bytes(b"\x00\x00\x00\x18ftypisom")
        r_tx = client.post("/creative/transcode", json={"path": str(weird)})
        assert r_tx.status_code == 200, r_tx.text
        returned_url = r_tx.json()["url"]
        assert "%23" in returned_url and "%26" in returned_url and "%25" in returned_url
        r_get = client.get(returned_url)
        assert r_get.status_code == 200, (returned_url, r_get.text)
        assert b"playable-bytes" in r_get.content

        # 2. Gallery transcode uses unique temp files (never deterministic ij-playable-{stem}.mp4).
        up_vid = client.post(
            "/creative/upload",
            json={
                "filename": "clip.mp4",
                "content_b64": base64.b64encode(b"\x00\x00\x00\x18ftypisom").decode(),
            },
        )
        assert up_vid.status_code == 200, up_vid.text
        art_name = up_vid.json()["name"]
        transcode_dsts.clear()
        r_g1 = client.post("/creative/transcode", json={"name": art_name})
        r_g2 = client.post("/creative/transcode", json={"name": art_name})
        assert r_g1.status_code == 200 and r_g2.status_code == 200
        assert len(transcode_dsts) == 2
        assert transcode_dsts[0] != transcode_dsts[1], transcode_dsts
        assert not transcode_dsts[0].exists() and not transcode_dsts[1].exists()

        # 3. Oversized base64 upload rejected with 413 BEFORE base64.b64decode is called.
        monkeypatch.setattr(daemon_app, "_MAX_UPLOAD_BYTES", 512)
        decode_calls: list[int] = []
        orig_b64decode = base64.b64decode

        def _spy_b64decode(s, *a, **kw):
            decode_calls.append(len(s))
            return orig_b64decode(s, *a, **kw)

        monkeypatch.setattr(base64, "b64decode", _spy_b64decode)
        oversized_b64 = base64.b64encode(b"Z" * 2048).decode()
        r_over = client.post(
            "/creative/upload",
            json={"filename": "huge.png", "content_b64": oversized_b64},
        )
        assert r_over.status_code == 413, r_over.text
        assert decode_calls == [], f"b64decode ran before size check: {decode_calls}"
