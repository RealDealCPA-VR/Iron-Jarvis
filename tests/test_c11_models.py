"""Cycle 11 Track 11B consolidated security & reliability tests (C11-B1..C11-B12).

Covers all 12 verified findings:
  - C11-B1  (P0): .xlsx Slicers / SlicerCaches / Timelines / TimelineCaches scan, scrub & read-back
  - C11-B2  (P0): Reflex & EventBus Local-only event redaction/suppression + chat-linked workflow/remote confinement
  - C11-B3  (P0): batch_documents post-OCR & cached-record Client Wall enforcement
  - C11-B4  (P1): agents/task_door SSRF / loopback self-injection / metadata / query / DNS-rebinding defense
  - C11-B5  (P1): Slack/Discord webhook_url SSRF & HTTPS enforcement across routes, credentials, channels & httpx_post
  - C11-B6  (P1): OpenAI Responses backend cut function_call guard on response.incomplete (max_output_tokens)
  - C11-B7  (P1): Reflex project_id re-target clears limits_json, rehearsed_at & revokes standing grants
  - C11-B8  (P1): Reflex watches_downloads covers globs, subfolders & match fallback for D-05.2 trust="low"
  - C11-B9  (P1): comm/phone_send blocks UNC & disallowed paths before any Path.is_file/Path.stat call
  - C11-B10 (P1): daemon/routes/chat _derive_thread_documents blocks UNC & checks fs policy before Path.is_file
  - C11-B11 (P1): sentinels/watcher rejects .. traversal / drive prefixes / NUL and blocks symlink/junction escapes
  - C11-B12 (P1): agents/hand_over_code post-patch filter/diff/merge neutralization & safe _CLONE_CONFIG

Zero secret-shaped literals; zero live services; zero bare sleeps; Windows + Linux CI safe.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import types
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import hand_over_code as HC
from iron_jarvis.agents import task_door as td
from iron_jarvis.comm.base import httpx_post, validate_channel_webhook_url
from iron_jarvis.comm.channels import DiscordChannel, SlackChannel
from iron_jarvis.comm.phone_send import PhoneSendTool, card_words, phone_card
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import make_engine, init_db, session_scope
from iron_jarvis.core.events import Event, EventBus, EventType, event_is_local_only
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes.chat import _derive_thread_documents
from iron_jarvis.daemon.routes.comm import _channel_config_problem
from iron_jarvis.documents.redact import _check_xlsx_output, redact_file, scan_document
from iron_jarvis.documents.tools import BatchDocumentsTool
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.egress import local_only_now
from iron_jarvis.reflex.models import ReflexRule
from iron_jarvis.reflex.router import (
    ReflexRouter,
    local_only_hand_off_words,
    watches_downloads,
)
from iron_jarvis.reflex.store import ReflexStore, on_limits_dropped
from iron_jarvis.sentinels.watcher import default_scanner, validate_watch_spec
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.webhooks.outbound import OutboundWebhooks


# =========================================================================== #
# C11-B1 (P0): .xlsx Slicers / SlicerCaches / Timelines / TimelineCaches PII
# =========================================================================== #


def _make_slicer_timeline_xlsx(
    dst: Path, *, include_custom_prop: bool = False
) -> Path:
    """Create a valid .xlsx workbook containing PII inside Slicer, SlicerCache,
    Timeline, and TimelineCache XML parts (with clean worksheet cells)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws["A1"] = "Quarter"
    ws["B1"] = 42000
    base = dst.with_name(dst.stem + "_base.xlsx")
    wb.save(str(base))

    slicer_cache_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<slicerCacheDefinition xmlns="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"'
        ' name="Slicer_123-45-6789" sourceName="Client_jane.doe@example.com">'
        "<data><tabular><items>"
        '<i n="123-45-6789" s="1"/>'
        '<i n="jane.doe@example.com" s="0"/>'
        "</items></tabular></data>"
        "</slicerCacheDefinition>"
    ).encode("utf-8")
    slicer_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<slicers xmlns="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
        '<slicer name="Slicer_123-45-6789" cache="Slicer_123-45-6789" caption="SSN 123-45-6789"/>'
        "</slicers>"
    ).encode("utf-8")
    timeline_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<timelines xmlns="http://schemas.microsoft.com/office/spreadsheetml/2010/11/main">'
        '<timeline name="Timeline_123-45-6789" cache="TC_123-45-6789" caption="123-45-6789"/>'
        "</timelines>"
    ).encode("utf-8")
    timeline_cache_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<timelineCacheDefinition xmlns="http://schemas.microsoft.com/office/spreadsheetml/2010/11/main"'
        ' name="TC_jane.doe@example.com" sourceName="jane.doe@example.com"/>'
    ).encode("utf-8")
    custom_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"'
        ' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="TaxId">'
        "<vt:lpwstr>123-45-6789</vt:lpwstr></property>"
        "</Properties>"
    ).encode("utf-8")

    with zipfile.ZipFile(str(base), "r") as zin, zipfile.ZipFile(str(dst), "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("xl/slicerCaches/slicerCache1.xml", slicer_cache_xml)
        zout.writestr("xl/slicers/slicer1.xml", slicer_xml)
        zout.writestr("xl/timelines/timeline1.xml", timeline_xml)
        zout.writestr("xl/timelineCaches/timelineCache1.xml", timeline_cache_xml)
        if include_custom_prop:
            zout.writestr("docProps/custom.xml", custom_xml)
    base.unlink(missing_ok=True)
    return dst


def test_c11_b1_xlsx_slicers_and_timelines_scan_redact_and_readback(tmp_path: Path) -> None:
    src_only_aux = _make_slicer_timeline_xlsx(tmp_path / "only_slicers.xlsx", include_custom_prop=False)
    src_with_custom = _make_slicer_timeline_xlsx(tmp_path / "with_custom.xlsx", include_custom_prop=True)

    # 1. scan_document finds PII even when ONLY slicers/timelines carry it.
    findings = scan_document(src_only_aux)
    found_vals = {f["value"] if isinstance(f, dict) else f.value for f in findings}
    assert "123-45-6789" in found_vals
    assert "jane.doe@example.com" in found_vals

    # 2. Auto redaction scrubs ALL four slicer/timeline parts (no raw leaks).
    dst_auto = tmp_path / "out_auto.xlsx"
    counts_auto, _note = redact_file(src_with_custom, dst_auto)
    assert counts_auto.get("ssn", 0) >= 1
    assert counts_auto.get("email", 0) >= 1
    assert dst_auto.is_file()
    with zipfile.ZipFile(str(dst_auto)) as zf:
        for part in (
            "xl/slicerCaches/slicerCache1.xml",
            "xl/slicers/slicer1.xml",
            "xl/timelines/timeline1.xml",
            "xl/timelineCaches/timelineCache1.xml",
            "docProps/custom.xml",
        ):
            raw = zf.read(part).decode("utf-8")
            assert "123-45-6789" not in raw, f"SSN leaked in {part}"
            assert "jane.doe@example.com" not in raw, f"email leaked in {part}"

    # 3. Confirmed-term redaction scrubs ALL four parts even when worksheet cells have no hits.
    dst_conf = tmp_path / "out_conf.xlsx"
    counts_conf, _note2 = redact_file(
        src_only_aux, dst_conf, only_terms=["123-45-6789", "jane.doe@example.com"]
    )
    assert sum(counts_conf.values()) >= 4
    with zipfile.ZipFile(str(dst_conf)) as zf:
        for part in (
            "xl/slicerCaches/slicerCache1.xml",
            "xl/slicers/slicer1.xml",
            "xl/timelines/timeline1.xml",
            "xl/timelineCaches/timelineCache1.xml",
        ):
            raw = zf.read(part).decode("utf-8")
            assert "123-45-6789" not in raw, f"SSN leaked in {part}"
            assert "jane.doe@example.com" not in raw, f"email leaked in {part}"

    # 4. Read-back verification fails closed and deletes dst when a value survives in slicer/timeline XML.
    leaked_copy = tmp_path / "still_leaked.xlsx"
    leaked_copy.write_bytes(src_only_aux.read_bytes())
    with pytest.raises(ValueError) as exc_info:
        _check_xlsx_output(
            leaked_copy,
            {"123-45-6789": ("ssn", "[SSN]"), "jane.doe@example.com": ("email", "[EMAIL]")},
            ["123-45-6789", "jane.doe@example.com"],
        )
    assert not leaked_copy.exists()
    msg = str(exc_info.value).lower()
    assert "slicer" in msg or "timeline" in msg


# =========================================================================== #
# C11-B2 (P0) & C11-B8 (P1): Reflex & EventBus Local-Only + Downloads Trust
# =========================================================================== #


def _add_chat_thread(engine: Any, tid: str, *, local_only: bool) -> None:
    with session_scope(engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="Deal Room",
                messages_json="[]",
                setup_json=json.dumps({"local_only": local_only}),
            )
        )
        db.commit()


def test_c11_b2_reflex_local_only_events_webhooks_workflow_and_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine(str(tmp_path / "ij.db"))
    init_db(engine)
    store = ReflexStore(engine)
    bus = EventBus()

    _add_chat_thread(engine, "thr_local", local_only=True)
    _add_chat_thread(engine, "thr_public", local_only=False)

    # Rule A: explicitly local_only=True
    rule_local = store.add(
        name="Secret Client Merger Alert",
        source="file",
        match="C:/vault/merger.pdf",
        action="workflow",
        target="summarize_deal",
        local_only=True,
    )
    # Rule B: local_only=False on row, linked to Local-only chat thread
    rule_chat_wf = store.add(
        name="Chat Linked Workflow",
        source="file",
        match="C:/vault/chat_deal.pdf",
        action="workflow",
        target="summarize_deal",
        chat_thread_id="thr_local",
        local_only=False,
    )
    # Rule C: local_only=False on row, linked to Local-only chat thread, remote_agent action
    rule_chat_remote = store.add(
        name="Chat Linked Remote",
        source="webhook",
        match="deal-hook",
        action="remote_agent",
        target="peer_box",
        chat_thread_id="thr_local",
        local_only=False,
    )
    # Rule D: ordinary rule linked to non-local chat
    rule_public = store.add(
        name="Public Rule",
        source="webhook",
        match="pub-hook",
        action="remote_agent",
        target="peer_box",
        chat_thread_id="thr_public",
        local_only=False,
    )

    # 1. event_is_local_only resolves rule_id (local_only=True AND linked Local-only chat),
    #    handles minimal fake engine without reflexrule table, and fails closed on DB error.
    assert event_is_local_only(
        Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_local.id}), engine
    ) is True
    assert event_is_local_only(
        Event(type=EventType.REFLEX_PAUSED, payload={"rule_id": rule_chat_wf.id}), engine
    ) is True
    assert event_is_local_only(
        Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_public.id}), engine
    ) is False
    assert event_is_local_only(
        Event(type=EventType.REFLEX_FIRED, payload={"rule_id": "reflex_missing"}), engine
    ) is False

    # Minimal SQLite engine with no reflexrule table returns False cleanly.
    bare_engine = make_engine(str(tmp_path / "bare.db"))
    assert event_is_local_only(
        Event(type=EventType.REFLEX_FIRED, payload={"rule_id": "reflex_any"}), bare_engine
    ) is False

    # Broken engine fails closed (True).
    class _BrokenEngine:
        pass

    assert event_is_local_only(
        Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_public.id}), _BrokenEngine()
    ) is True

    # 2. _publish (REFLEX_FIRED) & _announce_pause (REFLEX_PAUSED) stamp local_only=True,
    #    redact rule/match/detail/reason, and OutboundWebhooks suppresses delivery off-box.
    seen_events: list[Event] = []
    bus.add_handler(seen_events.append)

    delivered: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "iron_jarvis.webhooks.outbound.assert_safe_webhook_url", lambda *a, **k: None
    )
    webhooks = OutboundWebhooks(
        engine=engine,
        http_post=lambda url, body, headers: delivered.append({"url": url, "body": body}) or types.SimpleNamespace(status_code=200),
    )
    webhooks.register(
        "audit-hook",
        "https://hooks.example.test/c11-b2",
        [EventType.REFLEX_FIRED, EventType.REFLEX_PAUSED, EventType.REFLEX_FAILED],
    )
    bus.add_handler(webhooks.on_event)

    platform = types.SimpleNamespace(
        engine=engine,
        event_bus=bus,
        config=Config(project_root=str(tmp_path), home=str(tmp_path)),
    )
    router = ReflexRouter(platform, orchestrator=types.SimpleNamespace())

    async def _exercise_events() -> None:
        await router._publish(
            rule_local,
            {"ok": False, "error": "Sensitive error mentioning Acme merger.pdf"},
        )
        await router._announce_pause(
            rule_local, "Paused after failure on Acme merger.pdf"
        )
        await router._publish(
            rule_chat_wf,
            {"ok": False, "error": "Secret chat-linked error"},
        )
        # Control: non-local rule publishes its metadata normally.
        await router._publish(rule_public, {"ok": True, "kind": "remote_agent"})

    asyncio.run(_exercise_events())
    webhooks.close(timeout=2.0)

    local_evts = [
        e for e in seen_events if e.payload.get("rule_id") in (rule_local.id, rule_chat_wf.id)
    ]
    assert len(local_evts) == 3
    for ev in local_evts:
        assert ev.payload.get("local_only") is True
        assert ev.payload.get("rule") == ""
        assert "Secret Client Merger" not in json.dumps(ev.payload)
        assert "Acme" not in json.dumps(ev.payload)
        assert "merger.pdf" not in json.dumps(ev.payload)
        assert "chat_deal.pdf" not in json.dumps(ev.payload)
        assert ev.payload.get("detail", "") == ""
        assert ev.payload.get("reason", "") == ""

    # Only the non-local rule reached the outbound webhook.
    assert len(delivered) == 1
    assert delivered[0]["body"]["payload"]["rule_id"] == rule_public.id

    # 3. Chat-linked Local-only workflow rule runs with wf.local_only=True,
    #    WorkflowRunRecord.local_only=True, and local_only_now()=True inside execution.
    from iron_jarvis.workflows import engine as wf_engine_mod
    from iron_jarvis.workflows.store import WorkflowStore

    wf_store = WorkflowStore(engine)
    wf_store.save(
        "summarize_deal",
        [{"name": "s1", "kind": "tool", "tool": "echo", "args": {}}],
        local_only=False,
    )
    observed: list[dict[str, Any]] = []

    async def _fake_run_record(self_eng: Any, run: Any, wf: Any, outputs: Any = None) -> None:
        observed.append(
            {
                "wf_local_only": bool(wf.local_only),
                "run_local_only": bool(run.local_only),
                "scope_local_only": local_only_now(),
            }
        )

    monkeypatch.setattr(wf_engine_mod.WorkflowEngine, "run_record", _fake_run_record)
    launched: list[Any] = []
    router.spawn_bg = lambda _sid, coro: launched.append(coro)

    async def _run_wf_and_remote() -> dict[str, Any]:
        res = await router._run_workflow(rule_chat_wf, {"text": "new file"})
        for c in launched:
            await c
        rem_res = await router._run_remote(rule_chat_remote, {})
        return {"wf": res, "rem": rem_res}

    out = asyncio.run(_run_wf_and_remote())
    assert out["wf"]["ok"] is True
    assert observed == [{"wf_local_only": True, "run_local_only": True, "scope_local_only": True}]

    # 4. Chat-linked Local-only (or unreadable-DB) remote_agent rule is refused everywhere.
    assert local_only_hand_off_words(rule_chat_remote, {}, engine=engine) != ""
    assert local_only_hand_off_words(rule_chat_remote, {}, engine=_BrokenEngine()) != ""
    assert local_only_hand_off_words(rule_chat_remote, {}, engine=None) != ""
    assert local_only_hand_off_words(rule_public, {}, engine=engine) == ""
    assert out["rem"]["ok"] is False
    assert "Local only" in out["rem"]["error"]


def test_c11_b8_watches_downloads_covers_globs_subfolders_and_match_fallback() -> None:
    def _file_rule(path: str = "", match: str = "", source: str = "file") -> ReflexRule:
        start = json.dumps({"path": path}) if path else ""
        return ReflexRule(name="dl", source=source, match=match, start_json=start)

    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads")) is True
    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads\*.pdf")) is True
    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads\**\*.pdf")) is True
    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads\invoices")) is True
    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads\invoices\*.docx")) is True
    assert watches_downloads(_file_rule("/home/owner/downloads/tax/q4")) is True
    assert watches_downloads(_file_rule(path="", match=r"C:\Users\owner\Downloads\*.csv")) is True

    # Controls: unrelated folders & non-file rules remain False.
    assert watches_downloads(_file_rule(r"C:\Users\owner\Documents\invoices")) is False
    assert watches_downloads(_file_rule(r"C:\Users\owner\Documents\my_downloads_backup")) is False
    assert watches_downloads(_file_rule(r"C:\Users\owner\Downloads", source="webhook")) is False

    # End-to-end _signal_trust applies trust="low" for a Downloads subfolder file rule.
    router = ReflexRouter(
        types.SimpleNamespace(config=types.SimpleNamespace(comm_trust="low"), engine=None),
        orchestrator=types.SimpleNamespace(),
    )
    trust = router._signal_trust(
        _file_rule(r"C:\Users\owner\Downloads\invoices\*.pdf"), attended=False
    )
    assert trust.get("trust") == "low"


# =========================================================================== #
# C11-B3 (P0): batch_documents Client Wall Post-OCR & Cached-Record Gate
# =========================================================================== #


def test_c11_b3_batch_documents_client_wall_blocks_post_ocr_and_cached_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    from iron_jarvis.documents import batch as batch_mod
    from iron_jarvis.documents import ocr as ocr_mod
    from iron_jarvis.documents import tools as doc_tools_mod
    from iron_jarvis.workmap.clients import TurnWall
    from iron_jarvis.workmap.clients.store import ClientMap

    shared_dir = tmp_path / "shared_inbox"
    shared_dir.mkdir()
    ws = tmp_path / "beta_ws"
    ws.mkdir()

    # 1. Raster PNG whose filename does NOT mention Acme, but whose pixels OCR to Acme Corp.
    png_path = shared_dir / "scan_001.png"
    Image.new("RGB", (40, 40), color=(255, 255, 255)).save(str(png_path))

    # 2. Scanned PDF (blank page with zero text layer) whose OCR returns Acme Corp.
    from pypdf import PdfWriter

    pdf_path = shared_dir / "scan_002.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with pdf_path.open("wb") as fh:
        writer.write(fh)

    # 3. Clean Beta document in the same shared folder.
    beta_doc = shared_dir / "beta_notes.txt"
    beta_doc.write_text("Beta Holdings quarterly summary: cash balance $120,000.", encoding="utf-8")

    # Configure Client Wall for Client Beta (Acme Corp is another client).
    cmap = ClientMap(
        names={
            "acme": ("Acme Corp", "acme", ("acme corp",)),
            "beta": ("Beta Holdings", "beta", ("beta holdings",)),
        }
    )
    turn = TurnWall(owner="client:beta")

    monkeypatch.setattr(
        doc_tools_mod, "_wall_context", lambda _ctx: (True, turn, cmap, "")
    )
    monkeypatch.setattr(ocr_mod, "ocr_settings", lambda _cfg: (True, 10))

    async def _fake_ocr(path: Path, text: str, router: Any, *, config: Any = None) -> tuple[str, str]:
        if path.name in ("scan_001.png", "scan_002.pdf"):
            return (
                "CONFIDENTIAL: Acme Corp Q4 Revenue $9,500,000",
                f"{ocr_mod.OCR_MARK} test-vision",
            )
        return text, ""

    monkeypatch.setattr(ocr_mod, "ocr_if_unreadable", _fake_ocr)

    llm_prompts: list[tuple[str, str]] = []

    async def _fake_one_shot(
        router: Any, system: str, user: str, task: str, *, llm: Any = None
    ) -> str:
        llm_prompts.append((task, user))
        if task == "extract":
            return json.dumps(
                {
                    "summary": "Beta quarterly cash summary.",
                    "facts": ["Beta Holdings cash balance $120,000."],
                    "entities": {"people": [], "orgs": ["Beta Holdings"], "dates": [], "amounts": ["$120,000"]},
                    "figures": [{"label": "Cash balance", "value": "$120,000"}],
                }
            )
        return json.dumps(
            {
                "title": "Beta Summary",
                "subtitle": "Q4",
                "sections": [{"heading": "Overview", "paragraphs": ["Beta Holdings cash balance $120,000."], "bullets": []}],
                "tables": [],
            }
        )

    monkeypatch.setattr(batch_mod, "_one_shot", _fake_one_shot)

    ctx = ToolContext(
        workspace=ws,
        session_id="s_beta",
        agent_run_id="r_beta",
        config=Config(project_root=str(tmp_path), home=str(tmp_path / "home")),
        event_bus=EventBus(),
        engine=None,
    )
    tool = BatchDocumentsTool(router_resolver=lambda: types.SimpleNamespace(manager=None))

    res = asyncio.run(
        tool.execute({"folder": str(shared_dir), "output": "docx", "recursive": False}, ctx)
    )
    assert res.ok is True, res.error
    assert res.data["processed"] == 1
    assert res.data["cached"] == 0
    assert res.data["failed"] == []
    # Zero Acme Corp content ever reached extract/synthesize LLMs or output metadata.
    assert all("Acme" not in prompt for _t, prompt in llm_prompts)
    assert "Acme" not in (res.output or "")
    ext_dir = Path(res.data["extraction_dir"])
    persisted = sorted(p.name for p in ext_dir.glob("*.json"))
    assert len(persisted) == 1 and "beta_notes" in persisted[0]
    assert not any("scan_001" in n or "scan_002" in n for n in persisted)

    # 4. Pre-seeded cached extraction JSON containing Client A must ALSO be blocked on reuse.
    sha_png = batch_mod._sha256_file(png_path)
    poison_cache = ext_dir / f"{batch_mod.slug_for(png_path)}.json"
    poison_cache.write_text(
        json.dumps(
            {
                "source": str(png_path),
                "name": png_path.name,
                "mtime": png_path.stat().st_mtime,
                "size": png_path.stat().st_size,
                "sha256": sha_png,
                "extracted_at": datetime.now(timezone.utc).isoformat(),
                "extraction": {
                    "summary": "Acme Corp Q4 revenue $9,500,000",
                    "facts": ["Acme Corp confidential filing"],
                    "entities": {"people": [], "orgs": ["Acme Corp"], "dates": [], "amounts": []},
                    "figures": [],
                },
            }
        ),
        encoding="utf-8",
    )
    llm_prompts.clear()
    res2 = asyncio.run(
        tool.execute({"folder": str(shared_dir), "output": "docx", "recursive": False}, ctx)
    )
    assert res2.ok is True, res2.error
    assert res2.data["cached"] == 1  # only beta_notes.txt reused
    assert res2.data["processed"] == 0
    assert all("Acme" not in prompt for _t, prompt in llm_prompts)


# =========================================================================== #
# C11-B4 (P1): agents/task_door.py SSRF, Loopback, Metadata & DNS Rebinding
# =========================================================================== #


def test_c11_b4_task_door_blocks_loopback_metadata_query_and_dns_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. valid_reply_to rejects loopback, 0.0.0.0/8, 6to4/teredo, shorthand/octal/hex IPv4,
    #    metadata, link-local, query/fragment, userinfo, traversal.
    bad_urls = (
        "http://127.0.0.1:8787/agents/remote/victim/inbound",
        "https://127.0.0.1/agents/remote/victim/inbound",
        "http://[::1]:8787/agents/remote/v6loop/inbound",
        "http://[::ffff:127.0.0.1]:8787/agents/remote/mapped/inbound",
        "http://[2002:7f00:0001::]:8787/agents/remote/sixtofour/inbound",
        "http://[2002:a9fe:a9fe::]:8787/agents/remote/sixtofourmeta/inbound",
        "http://localhost:8787/agents/remote/victim/inbound",
        "http://sub.localhost:8787/agents/remote/victim/inbound",
        "http://0.0.0.0:8787/agents/remote/unspec/inbound",
        "http://0.0.0.1:8787/agents/remote/thisnet/inbound",
        "http://127.1:8787/agents/remote/short/inbound",
        "http://0177.0.0.1:8787/agents/remote/octal/inbound",
        "http://0x7f.0.0.1:8787/agents/remote/hexpart/inbound",
        "http://169.254.43518:8787/agents/remote/metashort/inbound",
        "http://2130706433:8787/agents/remote/dec/inbound",
        "http://0x7f000001:8787/agents/remote/hex/inbound",
        "http://169.254.169.254/agents/remote/meta/inbound",
        "http://[fe80::1]:8787/agents/remote/ll/inbound",
        "http://metadata.google.internal/agents/remote/gcp/inbound",
        "http://100.64.0.5:8787/agents/remote/desk/inbound?x=1",
        "http://100.64.0.5:8787/agents/remote/desk/inbound#frag",
        "http://user:pw@100.64.0.5:8787/agents/remote/desk/inbound",
        "http://100.64.0.5:8787/agents/remote/../admin/inbound",
        "http://100.64.0.5:8787/agents/remote/a%2fb/inbound",
    )
    for bad in bad_urls:
        assert td.valid_reply_to(bad) is False, f"expected valid_reply_to to reject {bad}"

    # 1b. Production httpx.AsyncClient MUST NOT be falsely flagged as test-patched
    #     (guards against dead production DNS-rebinding checks on httpx 0.28+).
    assert td._httpx_async_client_patched() is False

    # 2. Paired Tailscale peers (100.64.0.0/10, *.ts.net) and LAN peers remain allowed.
    for good in (
        "http://100.64.0.5:8787/agents/remote/desk/inbound",
        "https://desk.tail123.ts.net/agents/remote/desk/inbound",
        "http://10.0.0.1:8787/agents/remote/desk/inbound",
    ):
        assert td.valid_reply_to(good) is True, f"expected valid_reply_to to accept {good}"

    # 3. _paired_reply_to refuses unsafe stored DOOR_HAND specs.
    paired, target, why = td._paired_reply_to(
        None,
        {
            "door": td.DOOR_HAND,
            "to": "http://127.0.0.1:8787/agents/remote/victim/inbound",
            "caller": "peer",
            "conversation_id": "c1",
        },
    )
    assert paired is False and target == "" and why != ""

    # 4. _bounded_post blocks loopback, metadata, query strings, and TOCTOU DNS rebinding
    #    with ZERO outbound HTTP calls.
    posted: list[str] = []

    class _SpyClient:
        def __init__(self, **kw: Any) -> None:
            pass

        async def post(self, url: str, **kw: Any) -> Any:
            posted.append(url)
            return types.SimpleNamespace(status_code=200, text="ok")

        async def __aenter__(self) -> "_SpyClient":
            return self

        async def __aexit__(self, *a: Any) -> bool:
            return False

    monkeypatch.setattr(httpx, "AsyncClient", _SpyClient)

    for target_bad in (
        "http://127.0.0.1:8787/agents/remote/victim/inbound",
        "http://169.254.169.254/agents/remote/meta/inbound",
        "http://100.64.0.5:8787/agents/remote/desk/inbound?leak=1",
    ):
        st, _txt, exc, _to = asyncio.run(td._bounded_post(target_bad, {"ok": True}, "test-tok"))
        assert st == 0 and isinstance(exc, ValueError)
    assert posted == []

    # DNS rebinding: hostname resolves to loopback 127.0.0.1 or metadata 169.254.169.254.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 8787))
        ],
    )
    assert td.valid_reply_to("http://rebind.example.test:8787/agents/remote/desk/inbound") is False
    st, _txt, exc, _to = asyncio.run(
        td._bounded_post("http://rebind.example.test:8787/agents/remote/desk/inbound", {"ok": True}, "test-tok")
    )
    assert st == 0 and isinstance(exc, ValueError)
    assert posted == []


# =========================================================================== #
# C11-B5 (P1): Slack/Discord webhook_url SSRF & HTTPS Enforcement
# =========================================================================== #


def test_c11_b5_comm_channels_routes_credentials_and_httpx_post_block_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unsafe_urls = (
        "http://127.0.0.1:8787/internal/admin",
        "https://127.0.0.1:8787/internal/admin",
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]:8787/hook",
        "https://[fe80::1]/hook",
        "https://192.168.1.50/hook",
        "https://10.0.0.5/hook",
        "https://localhost/hook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "http://hooks.slack.com/services/T0/B0/unit-downgrade",
        "https://user:pass@hooks.slack.com/services/T0/B0/unit-userinfo",
        "https://2130706433/hook",
        "https://127.1/hook",
        "https://0177.0.0.1/hook",
        "https://0x7f.0.0.1/hook",
        "https://169.254.43518/hook",
        "https://10.1/hook",
        "https://192.168.1/hook",
        "https://0.0.0.1/hook",
        "https://[2002:7f00:0001::]/hook",
    )

    # 1. _channel_config_problem and validate_channel_webhook_url reject all unsafe URLs.
    for bad in unsafe_urls:
        assert validate_channel_webhook_url("slack", bad) is not None, bad
        assert _channel_config_problem("slack", {"webhook_url": bad}) is not None, bad
        assert _channel_config_problem("discord", {"webhook_url": bad}) is not None, bad

    # 2. SlackChannel.send and DiscordChannel.send block unsafe URLs with zero outbound POSTs.
    posted: list[tuple[str, dict[str, Any]]] = []

    def _spy_post(url: str, payload: dict[str, Any], headers: Any = None) -> Any:
        posted.append((url, payload))
        return types.SimpleNamespace(status_code=200, text="ok")

    for bad in unsafe_urls:
        r_slk = SlackChannel({"webhook_url": bad}, http_post=_spy_post).send("alert")
        r_dsc = DiscordChannel({"webhook_url": bad}, http_post=_spy_post).send("alert")
        assert r_slk["ok"] is False, bad
        assert r_dsc["ok"] is False, bad
    assert posted == []

    # 3. POST /comm/channels rejects unsafe URLs with 400 and stores nothing in vault/config.
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    for idx, bad in enumerate(unsafe_urls[:6]):
        r1 = client.post(
            "/comm/channels",
            json={"name": f"badslk{idx}", "type": "slack", "config": {"webhook_url": bad}},
        )
        assert r1.status_code == 400, (bad, r1.status_code, r1.text)
        r2 = client.post(
            "/comm/channels",
            json={"name": f"baddsc{idx}", "type": "discord", "config": {"webhook_url": bad}},
        )
        assert r2.status_code == 400, (bad, r2.status_code, r2.text)
    assert ((app.state.platform.config.comm or {}).get("channels") or {}) == {}

    # 4. settings/credentials._store_webhook (POST /config/secret) blocks SSRF URLs.
    from iron_jarvis.settings import records

    records.apply_channel(app.state.platform, "team", {"type": "discord"})
    for bad in (
        "https://127.0.0.1:8787/internal",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/hook",
        "http://discord.com/api/webhooks/1/unit-http",
    ):
        r_sec = client.post("/config/secret", json={"name": "channel.team", "value": bad})
        assert r_sec.status_code == 400, (bad, r_sec.text)

    # 5. httpx_post defense-in-depth rejects unsafe URLs & DNS rebinding before network I/O.
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not POST")))
    for bad in ("http://127.0.0.1:8787/x", "https://169.254.169.254/latest/meta-data/"):
        with pytest.raises(ValueError):
            httpx_post(bad, {"text": "m"})

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port or 443))
        ],
    )
    r_rebind = SlackChannel(
        {"webhook_url": "https://rebind.example.test/services/unit-hook"},
        http_post=_spy_post,
    ).send("alert")
    assert r_rebind["ok"] is False
    assert posted == []
    with pytest.raises(ValueError):
        httpx_post("https://rebind.example.test/services/unit-hook", {"text": "m"})


# =========================================================================== #
# C11-B6 (P1): OpenAI Responses Backend Cut function_call Guard
# =========================================================================== #


def test_c11_b6_openai_responses_incomplete_drops_cut_function_calls() -> None:
    incomplete_event = {
        "type": "response.incomplete",
        "response": {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_cut_1",
                    "name": "write_file",
                    "status": "incomplete",
                    "arguments": '{"path": "report.txt", "content": "truncated',
                }
            ],
            "usage": {"input_tokens": 100, "output_tokens": 512},
        },
    }
    raw_sse = f"data: {json.dumps(incomplete_event)}\n\ndata: [DONE]\n"

    # 1. _parse_sse: cut function_call never executes; finish_reason stays max_tokens.
    parsed = OpenAIAdapter._parse_sse(raw_sse)
    assert parsed.tool_calls == []
    assert parsed.cut_calls == ["write_file"]
    assert parsed.finish_reason == "max_tokens"

    # 2. Even without status="incomplete", max_output_tokens + incomplete JSON args is cut.
    incomplete_no_status = {
        "type": "response.incomplete",
        "response": {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_cut_2",
                    "name": "edit_file",
                    "arguments": '{"path": "a.py", "target": "unterminated',
                }
            ],
            "usage": {"input_tokens": 50, "output_tokens": 256},
        },
    }
    parsed2 = OpenAIAdapter._parse_sse(f"data: {json.dumps(incomplete_no_status)}\n\n")
    assert parsed2.tool_calls == []
    assert parsed2.cut_calls == ["edit_file"]
    assert parsed2.finish_reason == "max_tokens"

    # 3. _consume_responses_stream enforces the exact same cut-call guard.
    class _FakeResp:
        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    adapter = OpenAIAdapter(api_key="unit-placeholder", model="gpt-5.5")

    async def _collect() -> LLMResponse:
        final = None
        async for ev in adapter._consume_responses_stream(_FakeResp(raw_sse.splitlines())):
            if ev.get("type") == "final":
                final = ev["response"]
        assert final is not None
        return final

    streamed = asyncio.run(_collect())
    assert streamed.tool_calls == []
    assert streamed.cut_calls == ["write_file"]
    assert streamed.finish_reason == "max_tokens"

    # 4. Mixed output: 1 complete function_call + 1 truncated function_call on
    #    response.incomplete (max_output_tokens) MUST keep finish_reason="max_tokens"
    #    so reply_budget.cut_off_round triggers recovery instead of silently dropping the cut call.
    from iron_jarvis.providers.reply_budget import cut_off_round

    mixed_event = {
        "type": "response.incomplete",
        "response": {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_good_1",
                    "name": "read_file",
                    "status": "completed",
                    "arguments": '{"path": "notes.txt"}',
                },
                {
                    "type": "function_call",
                    "call_id": "call_cut_3",
                    "name": "write_file",
                    "status": "incomplete",
                    "arguments": '{"path": "out.txt", "content": "partial',
                },
            ],
            "usage": {"input_tokens": 80, "output_tokens": 512},
        },
    }
    mixed = OpenAIAdapter._parse_sse(f"data: {json.dumps(mixed_event)}\n\n")
    assert mixed.finish_reason == "max_tokens"
    assert mixed.cut_calls == ["write_file"]
    assert [tc.name for tc in mixed.tool_calls] == ["read_file"]
    assert cut_off_round(mixed, has_tools=True) == ["write_file"]

    # 5. Control: complete response with valid function_call still executes normally.
    completed_event = {
        "type": "response.completed",
        "response": {
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_ok_1",
                    "name": "read_file",
                    "status": "completed",
                    "arguments": '{"path": "notes.txt"}',
                }
            ],
            "usage": {"input_tokens": 20, "output_tokens": 15},
        },
    }
    ok_resp = OpenAIAdapter._parse_sse(f"data: {json.dumps(completed_event)}\n\n")
    assert ok_resp.finish_reason == "tool_use"
    assert ok_resp.cut_calls == []
    assert len(ok_resp.tool_calls) == 1
    assert ok_resp.tool_calls[0].name == "read_file"
    assert ok_resp.tool_calls[0].arguments == {"path": "notes.txt"}


# =========================================================================== #
# C11-B7 (P1): Reflex project_id Re-Target Invalidates Limits, Rehearsal & Grants
# =========================================================================== #


def test_c11_b7_reflex_project_change_invalidates_limits_rehearsal_and_grants(
    tmp_path: Path,
) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    revoked: list[tuple[str, list[str]]] = []
    # Wrap existing limits-dropped hook to record revocations.
    store = platform.reflex
    on_limits_dropped(platform.engine, lambda rid, grants: revoked.append((rid, list(grants))))

    rule = store.add(
        name="Client A Watch",
        source="webhook",
        match="client-a",
        action="session",
        project_id="proj_client_a",
    )

    def _seed_kept_state(rid: str, grant_ids: list[str]) -> None:
        with session_scope(platform.engine) as db:
            row = db.get(ReflexRule, rid)
            assert row is not None
            row.limits_json = json.dumps({"folders": ["/a"], "grants": grant_ids, "asks": []})
            row.rehearsed_at = datetime.now(timezone.utc)
            db.add(row)
            db.commit()

    # 1. Direct ReflexStore.set_project() clears limits_json, rehearsed_at & fires hook.
    _seed_kept_state(rule.id, ["grant_a1", "grant_a2"])
    updated = store.set_project(rule.id, "proj_client_b")
    assert updated is not None
    assert updated.project_id == "proj_client_b"
    assert updated.limits_json == ""
    assert updated.rehearsed_at is None
    assert revoked == [(rule.id, ["grant_a1", "grant_a2"])]

    # 2. Control: PATCH with unchanged project_id (or rename only) keeps limits & rehearsed_at.
    revoked.clear()
    _seed_kept_state(rule.id, ["grant_b1"])
    r_same = client.patch(
        f"/reflex/rules/{rule.id}", json={"project_id": "proj_client_b", "name": "Renamed"}
    )
    assert r_same.status_code == 200, r_same.text
    row_same = store.get(rule.id)
    assert row_same is not None and row_same.limits_json != "" and row_same.rehearsed_at is not None
    assert revoked == []

    # 3. PATCH /reflex/rules/{id} with a NEW project_id clears limits, resets rehearsed_at & revokes grants.
    r_move = client.patch(f"/reflex/rules/{rule.id}", json={"project_id": "proj_client_c"})
    assert r_move.status_code == 200, r_move.text
    row_moved = store.get(rule.id)
    assert row_moved is not None
    assert row_moved.project_id == "proj_client_c"
    assert row_moved.limits_json == ""
    assert row_moved.rehearsed_at is None
    assert revoked == [(rule.id, ["grant_b1"])]


# =========================================================================== #
# C11-B9 (P1): comm/phone_send.py Blocks UNC Paths Before is_file / stat
# =========================================================================== #


def test_c11_b9_phone_send_never_stats_unc_or_disallowed_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stat_calls: list[tuple[str, str]] = []
    orig_is_file = Path.is_file
    orig_stat = Path.stat

    def _spy_is_file(self: Path) -> bool:
        s = str(self)
        if s.startswith(("\\\\", "//", "\\??\\")):
            stat_calls.append(("is_file", s))
            return True
        return orig_is_file(self)

    def _spy_stat(self: Path, *a: Any, **kw: Any) -> Any:
        s = str(self)
        if s.startswith(("\\\\", "//", "\\??\\")):
            stat_calls.append(("stat", s))
            raise AssertionError(f"Path.stat must never run on UNC path {s}")
        return orig_stat(self, *a, **kw)

    monkeypatch.setattr(Path, "is_file", _spy_is_file)
    monkeypatch.setattr(Path, "stat", _spy_stat)

    platform = types.SimpleNamespace(engine=None, notifier=None)
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s1",
        agent_run_id="r1",
        config=Config(project_root=str(tmp_path), home=str(tmp_path)),
        event_bus=EventBus(),
        engine=None,
    )
    tool = PhoneSendTool(platform)

    unc_paths = (
        r"\\attacker.example\share\secret.pdf",
        "//attacker.example/share/secret.pdf",
        r"\??\UNC\attacker.example\share\secret.pdf",
        r"\\?\UNC\attacker.example\share\secret.pdf",
    )
    for unc in unc_paths:
        words = card_words(platform, {"path": unc}, ctx)
        assert "Send " in words
        sc = asyncio.run(tool.spend_check({"path": unc}, ctx))
        assert sc is not None and sc.ask is True
        res = asyncio.run(tool.execute({"path": unc}, ctx))
        assert res.ok is False and "denied" in (res.error or "").lower()
        who = types.SimpleNamespace(channel="tg", sender_id="1", thread_id="", store=None, local_only=False)
        card = phone_card(platform, who, Path(unc))
        assert card.ok is False

    assert stat_calls == [], f"UNC paths were statted before fs_read_ok: {stat_calls}"


# =========================================================================== #
# C11-B10 (P1): daemon/routes/chat.py _derive_thread_documents UNC & Order
# =========================================================================== #


def test_c11_b10_derive_thread_documents_blocks_unc_and_checks_policy_before_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, str]] = []
    orig_is_file = Path.is_file

    def _spy_is_file(self: Path) -> bool:
        s = str(self)
        events.append(("is_file", s))
        if s.startswith(("\\\\", "//", "\\??\\")):
            raise AssertionError(f"Path.is_file called on UNC path: {s}")
        return orig_is_file(self)

    import iron_jarvis.core.fs_policy as fp_mod

    orig_fs_read_ok = fp_mod.fs_read_ok

    def _spy_fs_read_ok(path: Any) -> tuple[bool, str]:
        events.append(("fs_read_ok", str(path)))
        return orig_fs_read_ok(path)

    monkeypatch.setattr(Path, "is_file", _spy_is_file)
    monkeypatch.setattr(fp_mod, "fs_read_ok", _spy_fs_read_ok)

    # Create one allowed local file and one simulated protected path.
    good_pdf = tmp_path / "allowed_report.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    secret_txt = tmp_path / "blocked_secret.txt"
    secret_txt.write_text("secret", encoding="utf-8")

    monkeypatch.setattr(
        fp_mod,
        "is_protected_path",
        lambda p: Path(str(p)).name == "blocked_secret.txt",
    )

    msgs = [
        {
            "role": "assistant",
            "toolsUsed": ["write_document"],
            "content": (
                r"Saved \\attacker.example\share\report.pdf and "
                r"`\\attacker.example\share\tick.docx` and "
                r"**\\?\UNC\attacker.example\share\bold.xlsx** and "
                r"\??\UNC\attacker.example\share\nt.pdf and "
                f"`{secret_txt}` and `{good_pdf}`."
            ),
        }
    ]
    derived = _derive_thread_documents(msgs, {"workspace_dir": r"\\attacker.example\share"})
    assert derived == [str(good_pdf)]

    # Zero is_file calls on UNC paths or on the protected file.
    is_file_paths = [p for kind, p in events if kind == "is_file"]
    assert not any("attacker.example" in p for p in is_file_paths)
    assert not any("blocked_secret.txt" in p for p in is_file_paths)

    # For allowed_report.pdf, fs_read_ok ran strictly BEFORE Path.is_file.
    good_events = [kind for kind, p in events if p == str(good_pdf)]
    assert good_events.index("fs_read_ok") < good_events.index("is_file")


# =========================================================================== #
# C11-B11 (P1): sentinels/watcher.py Traversal, Junction & Symlink Confinement
# =========================================================================== #


def test_c11_b11_sentinel_watcher_blocks_traversal_junctions_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_a = tmp_path / "client_a_inbox"
    client_b = tmp_path / "client_b_secret"
    client_a.mkdir()
    client_b.mkdir()

    in_scope = client_a / "client_a_ok.pdf"
    in_scope.write_text("ok", encoding="utf-8")
    out_of_scope = client_b / "client_b_tax.pdf"
    out_of_scope.write_text("secret", encoding="utf-8")

    # 1. validate_watch_spec rejects .. segments, drive prefixes, leading slashes, and NUL bytes.
    for bad_pat in (
        "../client_b_secret/*.pdf",
        "..\\client_b_secret\\*.pdf",
        "sub/../../client_b_secret/*.pdf",
        "C:*.pdf",
        "\\client_b_secret\\*.pdf",
        "/client_b_secret/*.pdf",
        "bad\x00.pdf",
    ):
        with pytest.raises(ValueError):
            validate_watch_spec(str(client_a), bad_pat)

    with pytest.raises(ValueError):
        validate_watch_spec(f"{client_a}/../client_b_secret/*.pdf")

    # Leading slash / backslash patterns also raise in default_scanner across Windows and Linux.
    for lead_pat in ("/client_b_secret/*.pdf", "\\client_b_secret\\*.pdf"):
        with pytest.raises(ValueError):
            default_scanner(str(client_a), lead_pat)

    # 2. default_scanner ignores .. traversal patterns and returns zero outside files.
    assert default_scanner(str(client_a), "../client_b_secret/*.pdf") == {}
    assert default_scanner(str(client_a), "..\\client_b_secret\\*.pdf") == {}

    # Control: valid relative glob inside client_a finds only in_scope.
    found_valid = default_scanner(str(client_a), "*.pdf")
    assert set(found_valid.keys()) == {str(in_scope)}

    # 2b. Windows OneDrive Files-On-Demand cloud placeholder reparse points
    #     (FILE_ATTRIBUTE_REPARSE_POINT=0x400, IO_REPARSE_TAG_CLOUD=0x9000101A)
    #     MUST stay visible to default_scanner (only SYMLINK / MOUNT_POINT are skipped).
    orig_lstat = os.lstat

    def _mock_cloud_lstat(p: Any, *a: Any, **kw: Any) -> Any:
        real_st = orig_lstat(p, *a, **kw)
        if Path(str(p)) == in_scope:
            return types.SimpleNamespace(
                st_mode=real_st.st_mode,
                st_mtime=real_st.st_mtime,
                st_file_attributes=0x400,
                st_reparse_tag=0x9000101A,
            )
        return real_st

    monkeypatch.setattr(os, "lstat", _mock_cloud_lstat)
    found_cloud = default_scanner(str(client_a), "*.pdf")
    assert set(found_cloud.keys()) == {str(in_scope)}
    found_cloud_rec = default_scanner(str(client_a), "**/*.pdf")
    assert set(found_cloud_rec.keys()) == {str(in_scope)}
    monkeypatch.setattr(os, "lstat", orig_lstat)

    # 3. Windows NTFS directory junction pointing outside watch root (Windows only).
    if sys.platform == "win32":
        junc = client_a / "sub_junction"
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc), str(client_b)],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0:
            assert default_scanner(str(client_a), "sub_junction/*.pdf") == {}
            assert set(default_scanner(str(client_a), "**/*.pdf").keys()) == {str(in_scope)}

    # 4. POSIX/Windows symlinks (directory symlink + file symlink pointing outside root).
    sym_dir = client_a / "sub_symlink"
    sym_file = client_a / "linked_secret.pdf"
    created_any_symlink = False
    try:
        os.symlink(str(client_b), str(sym_dir), target_is_directory=True)
        created_any_symlink = True
    except OSError:
        pass
    try:
        os.symlink(str(out_of_scope), str(sym_file))
        created_any_symlink = True
    except OSError:
        pass
    if created_any_symlink:
        assert default_scanner(str(client_a), "sub_symlink/*.pdf") == {}
        assert set(default_scanner(str(client_a), "*.pdf").keys()) == {str(in_scope)}
        assert set(default_scanner(str(client_a), "**/*.pdf").keys()) == {str(in_scope)}


# =========================================================================== #
# C11-B12 (P1): agents/hand_over_code.py Post-Patch Filter Neutralization
# =========================================================================== #


def test_c11_b12_hand_over_code_clone_config_and_post_patch_driver_neutralization(
    tmp_path: Path,
) -> None:
    # 1. _CLONE_CONFIG enforces core.symlinks=false, core.fsmonitor=false, and core.hooksPath.
    cfg_pairs = list(zip(HC._CLONE_CONFIG[0::2], HC._CLONE_CONFIG[1::2]))
    cfg_vals = [v for k, v in cfg_pairs if k == "-c"]
    assert "core.symlinks=false" in cfg_vals
    assert "core.fsmonitor=false" in cfg_vals
    assert any(v.startswith("core.hooksPath=") for v in cfg_vals)

    # 2. Build a real source repo + bundle + uncommitted changes.patch that adds .gitattributes.
    src_repo = tmp_path / "src_repo"
    src_repo.mkdir()

    def _git(cwd: Path, *args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    _git(src_repo, "init", "-q", "-b", "main")
    _git(src_repo, "config", "user.name", "Unit Tester")
    _git(src_repo, "config", "user.email", "unit@example.test")
    (src_repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    _git(src_repo, "add", "hello.txt")
    _git(src_repo, "-c", "user.name=Unit Tester", "-c", "user.email=unit@example.test", "commit", "-q", "-m", "initial")
    head_sha = _git(src_repo, "rev-parse", "HEAD").strip()

    staged = tmp_path / "staged"
    staged.mkdir()
    _git(src_repo, "bundle", "create", str(staged / "0.part"), "HEAD")

    # Unpack via real hand_over_code.unpack()
    home = tmp_path / "home"
    home.mkdir()
    unpacked = HC.unpack(
        home,
        caller="peer-box",
        title="demo",
        staged=staged,
        code={"head": head_sha, "branch": "main", "subdir": ""},
    )

    # Verify local .git/config received the safe _CLONE_CONFIG entries.
    local_cfg = _git(unpacked.repo, "config", "--local", "--list")
    assert "core.symlinks=false" in local_cfg
    assert "core.fsmonitor=false" in local_cfg
    assert "core.hookspath=" in local_cfg.lower()

    # Create an uncommitted changes.patch that introduces .gitattributes with filter/diff/merge.
    patch_file = tmp_path / "changes.patch"
    patch_file.write_text(
        "diff --git a/.gitattributes b/.gitattributes\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/.gitattributes\n"
        "@@ -0,0 +1,2 @@\n"
        "+*.dat filter=lfs diff=lfs merge=lfs -text\n"
        "+*.bin filter=evilfilt diff=evildiff merge=evilmerge\n",
        encoding="utf-8",
    )

    HC.apply_changes(str(unpacked.repo), patch_file)

    # Verify ALL drivers introduced by changes.patch are neutralized in local .git/config!
    local_after = _git(unpacked.repo, "config", "--local", "--list")
    for expected in (
        "filter.lfs.process=",
        "filter.lfs.clean=",
        "filter.lfs.smudge=",
        "filter.lfs.required=false",
        "diff.lfs.command=",
        "diff.lfs.textconv=",
        "merge.lfs.driver=",
        "filter.evilfilt.process=",
        "filter.evilfilt.clean=",
        "filter.evilfilt.smudge=",
        "filter.evilfilt.required=false",
        "diff.evildiff.command=",
        "diff.evildiff.textconv=",
        "merge.evilmerge.driver=",
    ):
        assert expected in local_after, f"missing local neutralization {expected!r} in:\n{local_after}"

    # 3. Malicious patches touching .git/ (plain, C-quoted octal, trailing-dot Windows),
    #    escaped .. traversal, escaping symlinks, binary symlinks, or mode-only 120000
    #    changes are ALL refused BEFORE git apply.
    bad_patches = {
        "dotgit.patch": (
            "diff --git a/.git/hooks/pre-commit b/.git/hooks/pre-commit\n"
            "new file mode 100755\n"
            "--- /dev/null\n"
            "+++ b/.git/hooks/pre-commit\n"
            "@@ -0,0 +1 @@\n"
            "+#!/bin/sh\n"
        ),
        "dotgit_octal.patch": (
            'diff --git "a/.g\\151t/hooks/pre-commit" "b/.g\\151t/hooks/pre-commit"\n'
            "new file mode 100755\n"
            "--- /dev/null\n"
            '+++ "b/.g\\151t/hooks/pre-commit"\n'
            "@@ -0,0 +1 @@\n"
            "+#!/bin/sh\n"
        ),
        "dotgit_trailing_dot.patch": (
            "diff --git a/.git./hooks/pre-commit b/.git./hooks/pre-commit\n"
            "new file mode 100755\n"
            "--- /dev/null\n"
            "+++ b/.git./hooks/pre-commit\n"
            "@@ -0,0 +1 @@\n"
            "+#!/bin/sh\n"
        ),
        "octal_traversal.patch": (
            'diff --git "a/sub/\\056\\056/\\056\\056/escape.txt" "b/sub/\\056\\056/\\056\\056/escape.txt"\n'
            "new file mode 100644\n"
            "--- /dev/null\n"
            '+++ "b/sub/\\056\\056/\\056\\056/escape.txt"\n'
            "@@ -0,0 +1 @@\n"
            "+escaped\n"
        ),
        "symlink_escape.patch": (
            "diff --git a/escape_link b/escape_link\n"
            "new file mode 120000\n"
            "--- /dev/null\n"
            "+++ b/escape_link\n"
            "@@ -0,0 +1 @@\n"
            "+../../../outside.txt\n"
        ),
        "symlink_binary.patch": (
            "diff --git a/bin_link b/bin_link\n"
            "new file mode 120000\n"
            "index 0000000..1111111\n"
            "GIT binary patch\n"
            "literal 10\n"
            "RcmZQzU|<0R002M$0003100000\n"
        ),
        "symlink_mode_only.patch": (
            "diff --git a/hello.txt b/hello.txt\n"
            "old mode 100644\n"
            "new mode 120000\n"
        ),
        "symlink_to_git.patch": (
            "diff --git a/git_link b/git_link\n"
            "new file mode 120000\n"
            "--- /dev/null\n"
            "+++ b/git_link\n"
            "@@ -0,0 +1 @@\n"
            "+.git/config\n"
        ),
        "inflated_hunk_git.patch": (
            "diff --git a/hello.txt b/hello.txt\n"
            "--- a/hello.txt\n"
            "+++ b/hello.txt\n"
            "@@ -1,1 +1,5 @@\n"
            " hi\n"
            "diff --git a/.git/config b/.git/config\n"
            "--- a/.git/config\n"
            "+++ b/.git/config\n"
            "@@ -1,1 +1,2 @@\n"
            "+[core]\n"
        ),
    }
    for fname, body in bad_patches.items():
        pf = tmp_path / fname
        pf.write_text(body, encoding="utf-8")
        with pytest.raises(HC._GitFailed, match=".*"):
            HC.apply_changes(str(unpacked.repo), pf)

    # 4. Regression guards against false positives in _reject_unsafe_patch:
    #    (a) Normal file whose index SHA contains "120000" and adds lines with ':' / '..'
    #    (b) Normal SQL file deleting a '-- note: remove old query' comment ('--- note: ...' in hunk)
    fp_sha_patch = tmp_path / "fp_sha.patch"
    fp_sha_patch.write_text(
        "diff --git a/app.py b/app.py\n"
        "index 9a120000..4b825dc 100644\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,1 +1,2 @@\n"
        " x = 1\n"
        "+url = 'https://example.test:8080/a/../b'\n",
        encoding="utf-8",
    )
    HC._reject_unsafe_patch(unpacked.repo, fp_sha_patch)

    fp_sql_patch = tmp_path / "fp_sql.patch"
    fp_sql_patch.write_text(
        "diff --git a/query.sql b/query.sql\n"
        "index 1111111..2222222 100644\n"
        "--- a/query.sql\n"
        "+++ b/query.sql\n"
        "@@ -1,2 +1,1 @@\n"
        "--- note: remove old query\n"
        " SELECT 1;\n",
        encoding="utf-8",
    )
    HC._reject_unsafe_patch(unpacked.repo, fp_sql_patch)

    # Real end-to-end apply_changes() with a hunk deleting '-- note: ...' line succeeds cleanly.
    sql_repo = unpacked.repo / "query.sql"
    sql_repo.write_text("-- note: remove old query\nSELECT 1;\n", encoding="utf-8")
    _git(unpacked.repo, "add", "query.sql")
    _git(unpacked.repo, "-c", "user.name=Unit Tester", "-c", "user.email=unit@example.test", "commit", "-q", "-m", "add sql")
    sql_repo.write_text("SELECT 1;\n", encoding="utf-8")
    real_sql_patch = tmp_path / "real_sql.patch"
    real_sql_patch.write_text(_git(unpacked.repo, "diff"), encoding="utf-8")
    _git(unpacked.repo, "checkout", "--", "query.sql")
    HC.apply_changes(str(unpacked.repo), real_sql_patch)
    assert sql_repo.read_text(encoding="utf-8") == "SELECT 1;\n"
