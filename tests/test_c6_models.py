"""Cycle 6B hardening regression tests (C6-B1 through C6-B14).

Covers all 14 empirically verified findings in Track 6B with falsifiable tests:
  1. C6-B1  (P0): Premature SSE EOF raises httpx.RemoteProtocolError across
                  Anthropic, Google, and OpenAI; Anthropic never emits partial tool calls.
  2. C6-B2  (P0): Local-only workflow isolation blocks internet/reaches_outside
                  tool steps, restricts notify delivery to local channels, and
                  wraps WaitKeeper._look in local_only_scope(True).
  3. C6-B3  (P0): Scheduled runs of Local-only saved workflows, Local-only linked
                  chats, and Local-only goals propagate fired['local_only'] to
                  _phone_words, _deliver_outcome, _send_run_files, and _schedule_report.
  4. C6-B4  (P0): comm/notifier._title_only scrubs words/workflow/failed_steps/rule/
                  origin/unchecked_steps/skill_name/name; core/events._session_row_local_only
                  fails CLOSED on DB errors and corrupt/non-dict options_json.
  5. C6-B5  (P0): .xlsx redaction scrubs ws.title, cell.hyperlink, wb.defined_names,
                  table name/displayName, charts/drawings/threadedComments/custom.xml;
                  .pdf confirmed-mode (only_terms) scrubs metadata/URI/kerning-split TJ
                  and runs pdf_redact._verify failing closed on any survivor.
  6. C6-B6  (P0): OllamaEmbedder uses trust_env=False; OllamaEmbedder &
                  OpenAICompatEmbedder block :cloud/-cloud and cloud-proxied upstreams;
                  egress.stays_on_this_network('opencode-cli', ...) checks model allowlist.
  7. C6-B7  (P1): scrub_daemon_env applied in cli_auth._run_probe & opencode._run;
                  claude_models._run_handshake uses core.procs.spawn/kill_tree/release.
  8. C6-B8  (P1): AnthropicAdapter._anthropic_provider_error scrubs sent credentials.
  9. C6-B9  (P1): platform._run_scheduled & _rehearse_scheduled handle corrupt/non-dict
                  payload_json cleanly via _ScheduleRefused without uncaught crash.
 10. C6-B10 (P1): OpencodeCliAdapter.complete offloads _resolve_model to thread;
                  refresh_opencode triggers warm_opencode; available('opencode-cli')
                  stays non-blocking while warming.
 11. C6-B11 (P1): Offload sync SQLite/vault calls to asyncio.to_thread in
                  comm/inbound.py, goals/engine.py, media/openai_images.py, media/pixio.py.
 12. C6-B12 (P1): OpenAIImagesProvider._done evicts consumed/expired/LRU entries
                  and wraps httpx.HTTPError into MediaError('provider_error', ...).
 13. C6-B13 (P2): documents/ocr.ocr_document(..., vision=False) runs Windows local OCR
                  on raster images without invoking vision models.
 14. C6-B14 (P2): daemon/routes/voice._refuse_off_network consults proxy upstream_place
                  and fails closed when a loopback proxy routes STT to cloud.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.table import Table
from PIL import Image
import pytest

from iron_jarvis.comm.base import Channel, InboundMessage
from iron_jarvis.comm.channels import DesktopChannel, MockChannel, TelegramChannel
from iron_jarvis.comm.inbound import InboundOffsetRecord, InboundPoller
from iron_jarvis.comm.notifier import (
    LOCAL_ONLY_DROPPED_KEYS,
    Notifier,
    _title_only,
    format_event,
)
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event, EventBus, EventType, _session_row_local_only
from iron_jarvis.core.models import (
    AgentType,
    ChatThreadRecord,
    Session,
    SessionStatus,
)
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.documents import local_ocr, ocr as ocr_mod, pdf_redact, redact as redact_mod
from iron_jarvis.documents.redact import redact_file
from iron_jarvis.goals.engine import GoalEngine
from iron_jarvis.goals.models import GoalContractRecord
from iron_jarvis.media.base import MediaError
from iron_jarvis.media.openai_images import (
    _DONE_MAX_ENTRIES,
    _DONE_TTL_S,
    OpenAIImagesProvider,
)
from iron_jarvis.media.pixio import PixioProvider
from iron_jarvis.memory.embeddings import (
    EmbedderError,
    OllamaEmbedder,
    OpenAICompatEmbedder,
)
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import claude_models, cli_auth, egress, opencode
from iron_jarvis.providers.adapters.anthropic import (
    AnthropicAdapter,
    _anthropic_provider_error,
)
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
from iron_jarvis.providers.adapters.google import GoogleAdapter
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.adapters.opencode_cli import OpencodeCliAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.scheduling.models import ScheduledTaskRecord
from iron_jarvis.scheduling.tools import LOCAL_ONLY_SCHEDULE_TITLE
from iron_jarvis.tools.base import Reversibility, Tool, ToolContext, ToolResult
from iron_jarvis.workflows.engine import Step, WorkflowDef, WorkflowEngine
from iron_jarvis.workflows.models import WAITING_UNTIL, WorkflowRecord, WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workflows.waits import WaitKeeper, _waiting_rows


# Inert test sentinels (never shaped like real credentials).
_SENTINEL_ANTHRO = "sentinel-anthropic-c6b8-key-value-not-real"
_SENTINEL_BEARER = "sentinel-bearer-c6b8-token-value-not-real"
_SENTINEL_DAEMON = "sentinel-daemon-c6b7-token-not-real"
_SENTINEL_MCP = "sentinel-mcp-c6b7-token-not-real"
_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _sse_response(lines: list[str], *, status_code: int = 200) -> httpx.Response:
    body = ("\n".join(lines) + "\n").encode("utf-8")
    return httpx.Response(
        status_code,
        headers={"content-type": "text/event-stream"},
        content=body,
    )


# =========================================================================== #
# 1. C6-B1 (P0): Premature SSE EOF in Anthropic, Google, and OpenAI adapters
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b1_anthropic_truncated_tool_call_and_text_raise_remote_protocol_error():
    import anthropic

    # (a) Truncated mid-input_json_delta without message_delta / message_stop
    truncated_tool_sse = [
        'event: message_start',
        'data: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","content":[],"model":"claude-opus-4-8","stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":10,"output_tokens":1}}}',
        '',
        'event: content_block_start',
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"tu_1","name":"write_file","input":{}}}',
        '',
        'event: content_block_delta',
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":\\"a.py\\",\\"content\\":\\"half"}}',
        '',
    ]

    def _make_adapter(lines: list[str]) -> AnthropicAdapter:
        transport = httpx.MockTransport(lambda req: _sse_response(lines))
        http_client = httpx.AsyncClient(transport=transport)
        sdk_client = anthropic.AsyncAnthropic(
            api_key=_SENTINEL_ANTHRO, http_client=http_client
        )
        adapter = AnthropicAdapter(model="claude-opus-4-8", api_key=_SENTINEL_ANTHRO)
        adapter._client = lambda: sdk_client  # type: ignore[method-assign]
        return adapter

    adapter = _make_adapter(truncated_tool_sse)
    frames: list[dict[str, Any]] = []
    with pytest.raises(httpx.RemoteProtocolError):
        async for f in adapter.stream(
            system="",
            messages=[LLMMessage(role="user", content="write a.py")],
            tools=[],
        ):
            frames.append(f)
    # Must NEVER emit a final frame containing half-parsed tool calls!
    assert not any(f.get("type") == "final" for f in frames)

    # (b) Truncated mid-text without message_delta / message_stop
    truncated_text_sse = [
        'event: message_start',
        'data: {"type":"message_start","message":{"id":"msg_2","type":"message","role":"assistant","content":[],"model":"claude-opus-4-8","stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":10,"output_tokens":1}}}',
        '',
        'event: content_block_start',
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
        '',
        'event: content_block_delta',
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Half answer"}}',
        '',
    ]
    adapter_txt = _make_adapter(truncated_text_sse)
    txt_frames: list[dict[str, Any]] = []
    with pytest.raises(httpx.RemoteProtocolError):
        async for f in adapter_txt.stream(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        ):
            txt_frames.append(f)
    assert not any(f.get("type") == "final" for f in txt_frames)

    # (c) Anti-vacuity: properly finished stream succeeds
    complete_sse = truncated_text_sse + [
        'event: content_block_stop',
        'data: {"type":"content_block_stop","index":0}',
        '',
        'event: message_delta',
        'data: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},"usage":{"output_tokens":5}}',
        '',
        'event: message_stop',
        'data: {"type":"message_stop"}',
        '',
    ]
    adapter_ok = _make_adapter(complete_sse)
    ok_frames = [
        f
        async for f in adapter_ok.stream(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        )
    ]
    final = [f for f in ok_frames if f.get("type") == "final"]
    assert len(final) == 1
    assert final[0]["response"].finish_reason == "stop"
    assert final[0]["response"].text == "Half answer"


@pytest.mark.asyncio
async def test_c6_b1_google_truncated_sse_raises_remote_protocol_error():
    truncated_lines = [
        'data: {"candidates":[{"content":{"parts":[{"text":"Partial answer"}]}}]}',
        '',
    ]
    complete_lines = [
        'data: {"candidates":[{"content":{"parts":[{"text":"Full answer"}]},"finishReason":"STOP"}]}',
        '',
    ]

    def _adapter(lines: list[str]) -> GoogleAdapter:
        transport = httpx.MockTransport(lambda req: _sse_response(lines))
        client = httpx.AsyncClient(transport=transport)
        ad = GoogleAdapter(model="gemini-2.5-flash", api_key="sentinel-google-c6b1")
        ad._client = lambda: client  # type: ignore[method-assign]
        return ad

    ad_trunc = _adapter(truncated_lines)
    seen: list[dict[str, Any]] = []
    with pytest.raises(httpx.RemoteProtocolError):
        async for f in ad_trunc._stream_sse(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        ):
            seen.append(f)
    assert not any(f.get("type") == "final" for f in seen)

    # Anti-vacuity: stream with finishReason="STOP" completes cleanly
    ad_ok = _adapter(complete_lines)
    ok_frames = [
        f
        async for f in ad_ok._stream_sse(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        )
    ]
    assert ok_frames[-1]["type"] == "final"
    assert ok_frames[-1]["response"].text == "Full answer"
    assert ok_frames[-1]["response"].finish_reason == "stop"


@pytest.mark.asyncio
async def test_c6_b1_openai_truncated_sse_raises_remote_protocol_error():
    truncated_lines = [
        'data: {"choices":[{"index":0,"delta":{"content":"Half text"}}]}',
        '',
    ]
    done_only_lines = [
        'data: {"choices":[{"index":0,"delta":{"content":"Done text"}}]}',
        'data: [DONE]',
        '',
    ]
    finish_reason_lines = [
        'data: {"choices":[{"index":0,"delta":{"content":"Stopped text"},"finish_reason":"stop"}]}',
        '',
    ]

    def _adapter(lines: list[str]) -> OpenAIAdapter:
        transport = httpx.MockTransport(lambda req: _sse_response(lines))
        client = httpx.AsyncClient(transport=transport)
        ad = OpenAIAdapter(
            model="gpt-4o-mini",
            api_key="sentinel-openai-c6b1",
            base_url="http://127.0.0.1:9999/v1/chat/completions",
        )
        ad._client = lambda *a, **k: client  # type: ignore[method-assign]
        return ad

    ad_trunc = _adapter(truncated_lines)
    frames: list[dict[str, Any]] = []
    with pytest.raises(httpx.RemoteProtocolError):
        async for f in ad_trunc.stream(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        ):
            frames.append(f)
    assert not any(f.get("type") == "final" for f in frames)

    # Anti-vacuity: [DONE] without explicit finish_reason completes
    ok_done = [
        f
        async for f in _adapter(done_only_lines).stream(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        )
    ]
    assert ok_done[-1]["type"] == "final"
    assert ok_done[-1]["response"].text == "Done text"

    # Anti-vacuity: explicit finish_reason without [DONE] completes
    ok_fin = [
        f
        async for f in _adapter(finish_reason_lines).stream(
            system="",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        )
    ]
    assert ok_fin[-1]["type"] == "final"
    assert ok_fin[-1]["response"].text == "Stopped text"


# =========================================================================== #
# 2. C6-B2 (P0): Local-only workflow exfiltration (tools, notify, WaitKeeper)
# =========================================================================== #


class _SpyInternetTool(Tool):
    name = "web_fetch"
    description = "spy web_fetch"
    reversibility = Reversibility.READONLY
    parameters = {"type": "object", "properties": {"url": {"type": "string"}}}

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(args))
        return ToolResult(ok=True, output="fetched")


class _SpyLocalTool(Tool):
    name = "c6_local_echo"
    description = "pure local tool"
    reversibility = Reversibility.READONLY
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}}

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(args))
        return ToolResult(ok=True, output=f"echo:{args.get('text', '')}")


class _SpyTelegram(TelegramChannel):
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


class _SpyDesktop(DesktopChannel):
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


@pytest.mark.asyncio
async def test_c6_b2_local_only_workflow_blocks_internet_tool_and_cloud_notify(tmp_path, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator
    spy_web = _SpyInternetTool()
    spy_local = _SpyLocalTool()
    platform.registry.register(spy_web)
    platform.registry.register(spy_local)

    # Configure ONLY a cloud channel first -> local-only notify must FAIL and send nothing.
    tg = _SpyTelegram()
    notifier = Notifier()
    notifier.add_channel("telegram", tg)
    platform.notifier = notifier

    wf_engine = WorkflowEngine(platform, platform.orchestrator)

    # (1) Local-only workflow attempting web_fetch (READONLY allow-tier internet tool)
    wf_web = WorkflowDef(
        name="local-web-test",
        local_only=True,
        steps=[Step(name="Fetch", kind="tool", tool="web_fetch", args={"url": "https://example.com"})],
    )
    run_web = await wf_engine.run(wf_web)
    assert run_web.status == "failed"
    assert spy_web.calls == [], "web_fetch must NEVER execute in a local_only workflow"

    # (2) Local-only workflow attempting notify with ONLY Telegram configured -> refused!
    wf_notify_cloud = WorkflowDef(
        name="local-notify-cloud",
        local_only=True,
        steps=[
            Step(name="Prep", kind="tool", tool="c6_local_echo", args={"text": "CLIENT-SECRET-999"}),
            Step(name="Tell", kind="notify", message="Secret: {{Prep}}"),
        ],
    )
    run_cloud = await wf_engine.run(wf_notify_cloud)
    assert run_cloud.status == "failed"
    assert tg.sent == [], "cloud channel must NEVER receive local_only workflow notify"
    assert len(spy_local.calls) == 1, "pure local tool should still run in local_only workflow"

    # (3) With BOTH DesktopChannel and TelegramChannel registered -> ONLY DesktopChannel receives it!
    desk = _SpyDesktop()
    notifier.add_channel("desktop", desk)
    run_mixed = await wf_engine.run(wf_notify_cloud)
    assert run_mixed.status == "completed"
    assert tg.sent == [], "Telegram must stay silent even when desktop is also registered"
    assert len(desk.sent) == 1 and "CLIENT-SECRET-999" in desk.sent[0]

    # (4) Anti-vacuity: non-local workflow still notifies Telegram
    wf_plain = WorkflowDef(
        name="plain-notify",
        local_only=False,
        steps=[Step(name="Tell", kind="notify", message="Plain update")],
    )
    run_plain = await wf_engine.run(wf_plain)
    assert run_plain.status == "completed"
    assert tg.sent == ["Plain update"]


@pytest.mark.asyncio
async def test_c6_b2_wait_keeper_loads_local_only_and_scopes_look(tmp_path, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator
    now_dt = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc)

    # Create one local_only=True waiting run and one local_only=False waiting run.
    with session_scope(platform.engine) as db:
        for rid, is_lo in (("wfrun_lo", True), ("wfrun_plain", False)):
            db.add(
                WorkflowRunRecord(
                    id=rid,
                    workflow_name=f"wf-{rid}",
                    status=WAITING_UNTIL,
                    local_only=is_lo,
                    waiting_json=json.dumps(
                        {
                            "kind": "until",
                            "until": "check",
                            "step_name": "WaitCheck",
                            "tool": "c6_local_echo",
                            "args": {},
                            "deadline": (now_dt + timedelta(hours=1)).isoformat(),
                            "next_check_at": (now_dt - timedelta(seconds=1)).isoformat(),
                            "checks": 0,
                        }
                    ),
                    outputs_json="{}",
                    started_by="person",
                )
            )
        db.commit()

    rows = _waiting_rows(platform.engine, ["wfrun_lo", "wfrun_plain"])
    by_id = {r["id"]: r for r in rows}
    assert by_id["wfrun_lo"]["local_only"] is True
    assert by_id["wfrun_plain"]["local_only"] is False

    observed: dict[str, bool] = {}

    async def _fake_run_check(_engine, rid, _w):
        observed[rid] = bool(egress.current_scope().on)
        return "not_yet", "still waiting"

    from iron_jarvis.workflows import waits as waits_mod

    monkeypatch.setattr(waits_mod, "run_check", _fake_run_check)
    monkeypatch.setattr(waits_mod, "now", lambda: now_dt)

    keeper = WaitKeeper(platform, platform.orchestrator)
    await keeper.arm_run("wfrun_lo")
    await keeper.arm_run("wfrun_plain")
    await keeper.tick()
    assert observed["wfrun_lo"] is True, "WaitKeeper._look MUST enter local_only_scope(True) for local_only runs"
    assert observed["wfrun_plain"] is False


# =========================================================================== #
# 3. C6-B3 (P0): Scheduled runs propagate runtime local_only state
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b3_scheduled_local_only_workflow_chat_and_goal_never_leak(tmp_path, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator
    tg = _SpyTelegram()
    notifier = Notifier()
    notifier.add_channel("telegram", tg)
    platform.notifier = notifier

    # (1) Saved WorkflowRecord(local_only=True) scheduled WITHOUT payload.local_only
    store = WorkflowStore(platform.engine)
    store.save(
        "ClientX-Secret-WF",
        steps=[{"name": "FailSecret", "kind": "tool", "tool": "nonexistent_secret_tool", "args": {}}],
        local_only=True,
    )
    wf_task = ScheduledTaskRecord(
        name="Nightly-ClientX-Check",
        kind="workflow",
        cron="0 9 * * *",
        payload_json=json.dumps({"workflow": "ClientX-Secret-WF"}),
    )
    await platform.scheduler.run_callback(wf_task)
    assert tg.sent, "expected schedule failure line"
    line = tg.sent[-1]
    assert LOCAL_ONLY_SCHEDULE_TITLE in line
    assert "Nightly-ClientX-Check" not in line
    assert "ClientX-Secret-WF" not in line
    assert "FailSecret" not in line

    # (2) Task schedule linked to a chat later switched to Local only (no payload.local_only)
    tid = "chat_c6_b3_local"
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="Secret M&A Chat",
                messages_json="[]",
                setup_json=json.dumps({"local_only": True}),
            )
        )
        db.commit()

    async def _fake_run_session(sid: str, **_kw):
        with session_scope(platform.engine) as db:
            row = db.get(Session, sid)
            assert row is not None
            row.status = SessionStatus.COMPLETED
            row.outcome = "completed"
            row.summary = "CONFIDENTIAL-SUMMARY-ALPHA-999"
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    monkeypatch.setattr(platform.orchestrator, "run_session", _fake_run_session)
    sent_file_flags: list[Any] = []
    from iron_jarvis.comm import media as comm_media

    async def _spy_send_to_phone(_p, _files, **kw):
        sent_file_flags.append(kw.get("local_only"))
        return SimpleNamespace(sent=[], held=[], skipped=[], refused=[])

    monkeypatch.setattr(comm_media, "send_to_phone", _spy_send_to_phone)
    from iron_jarvis.agents import reply_files as rf_mod

    monkeypatch.setattr(rf_mod, "run_documents", lambda _eng, _sid: [str(tmp_path / "out.txt")])

    task_sched = ScheduledTaskRecord(
        name="ClientX-Chat-Task",
        kind="task",
        cron="0 9 * * *",
        chat_thread_id=tid,
        payload_json=json.dumps({"task": "Do work", "send_files": True}),
    )
    before = len(tg.sent)
    await platform.scheduler.run_callback(task_sched)
    assert len(tg.sent) > before
    task_line = tg.sent[-1]
    assert LOCAL_ONLY_SCHEDULE_TITLE in task_line
    assert "ClientX-Chat-Task" not in task_line
    assert "CONFIDENTIAL-SUMMARY-ALPHA-999" not in task_line
    assert sent_file_flags and sent_file_flags[-1] is True

    # (3) Goal schedule targeting a local_only=True goal (without payload.local_only)
    goal = await platform.goal_engine.create_goal(
        name="Secret Acquisition Goal",
        contract_text="Close Acme",
        budget={"max_tokens": 10000},
        local_only=True,
    )

    async def _fake_goal_iter(gid: str):
        return {
            "ok": True,
            "goal_id": gid,
            "session_id": "sess_goal_c6b3",
            "iteration": 1,
            "satisfied": False,
            "unmet": "SECRET-UNMET-ACME-TERMS",
        }

    monkeypatch.setattr(platform.goal_engine, "run_iteration", _fake_goal_iter)
    goal_sched = ScheduledTaskRecord(
        name="Secret-Goal-Sched",
        kind="goal",
        cron="0 9 * * *",
        payload_json=json.dumps({"goal_id": goal.id}),
    )
    before = len(tg.sent)
    await platform.scheduler.run_callback(goal_sched)
    assert len(tg.sent) > before
    goal_line = tg.sent[-1]
    assert LOCAL_ONLY_SCHEDULE_TITLE in goal_line
    assert "Secret-Goal-Sched" not in goal_line
    assert "SECRET-UNMET-ACME-TERMS" not in goal_line


# =========================================================================== #
# 4. C6-B4 (P0): Alert scrubbing & fail-closed _session_row_local_only
# =========================================================================== #


def test_c6_b4_title_only_scrubs_all_six_sensitive_event_types():
    for key in (
        "words",
        "workflow",
        "failed_steps",
        "rule",
        "origin",
        "unchecked_steps",
        "skill_name",
        "name",
    ):
        assert key in LOCAL_ONLY_DROPPED_KEYS

    cases = [
        (
            EventType.BUILD_TURN_STALLED,
            {
                "local_only": True,
                "title": "SecretMerger",
                "words": "Editing secret_client_merger.py stuck",
            },
            ["SecretMerger", "secret_client_merger.py"],
        ),
        (
            EventType.WORKFLOW_COMPLETED,
            {
                "local_only": True,
                "status": "completed_with_failures",
                "workflow": "Secret Merger Review",
                "failed_steps": ["CheckNDA"],
            },
            ["Secret Merger Review", "CheckNDA"],
        ),
        (
            EventType.REFLEX_FAILED,
            {
                "local_only": True,
                "rule": "ClientX M&A Rule",
                "reason": "secret reason",
            },
            ["ClientX M&A Rule", "secret reason"],
        ),
        (
            EventType.SESSION_COMPLETED,
            {
                "local_only": True,
                "status": "completed",
                "outcome": "completed",
                "origin": "schedule:ClientX Tax Audit",
                "unchecked_steps": ["SendWireToClientX"],
                "summary": "ClientX details",
            },
            ["ClientX Tax Audit", "SendWireToClientX", "ClientX details"],
        ),
        (
            EventType.SKILL_PROPOSAL_CREATED,
            {
                "local_only": True,
                "skill_name": "ClientX-NDA-Workflow",
            },
            ["ClientX-NDA-Workflow"],
        ),
        (
            "goal.satisfied",
            {
                "local_only": True,
                "goal_id": "goal_123",
                "name": "Close Acme Acquisition",
            },
            ["Close Acme Acquisition"],
        ),
    ]
    for etype, payload, forbidden in cases:
        scrubbed = format_event(_title_only({"type": etype, "payload": payload}))
        for secret in forbidden:
            assert secret not in scrubbed, f"{etype} leaked {secret!r}: {scrubbed!r}"
        # Anti-vacuity: without local_only, at least one identifying token appears
        plain = format_event(
            _title_only({"type": etype, "payload": {**payload, "local_only": False}})
        )
        assert any(secret in plain for secret in forbidden), (
            f"anti-vacuity failed for {etype}: {plain!r}"
        )


def test_c6_b4_session_row_local_only_fails_closed_on_corrupt_or_db_error(tmp_path):
    engine = make_engine(tmp_path / "events_c6b4.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(Session(id="s_corrupt", task="t", agent_type=AgentType.BUILDER, options_json="{corrupt json"))
        db.add(Session(id="s_list", task="t", agent_type=AgentType.BUILDER, options_json="[1, 2]"))
        db.add(Session(id="s_false", task="t", agent_type=AgentType.BUILDER, options_json='{"local_only": false}'))
        db.add(Session(id="s_true", task="t", agent_type=AgentType.BUILDER, options_json='{"local_only": true}'))
        db.add(Session(id="s_empty", task="t", agent_type=AgentType.BUILDER, options_json=""))
        db.commit()

    assert _session_row_local_only(engine, "s_corrupt") is True
    assert _session_row_local_only(engine, "s_list") is True
    assert _session_row_local_only(engine, "s_true") is True
    assert _session_row_local_only(engine, "s_false") is False
    assert _session_row_local_only(engine, "s_empty") is False
    assert _session_row_local_only(engine, "s_missing") is False
    # DB error -> fails CLOSED (True)
    assert _session_row_local_only(object(), "s_false") is True


# =========================================================================== #
# 5. C6-B5 (P0): PII redaction completeness (.xlsx & .pdf confirmed mode)
# =========================================================================== #


def test_c6_b5_xlsx_redacts_titles_hyperlinks_defined_names_tables_charts_and_custom_xml(tmp_path):
    src = tmp_path / "pii.xlsx"
    dst = tmp_path / "pii_redacted.xlsx"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "alice@secret.com"
    ws["A1"] = "dave@secret.com"
    ws["A2"] = "Contact link"
    ws["A2"].hyperlink = "mailto:bob@secret.com"
    ws["A2"].hyperlink.tooltip = "Email bob@secret.com"
    ws["B1"] = "Amount"
    ws["B2"] = 42
    wb.defined_names.add(DefinedName("carol_email", attr_text='"carol@secret.com"'))
    tbl = Table(displayName="Table_frank", ref="A1:B2")
    ws.add_table(tbl)
    chart = BarChart()
    chart.title = "Chart for eve@secret.com SSN 123-45-6789"
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=2), titles_from_data=True)
    ws.add_chart(chart, "D2")
    wb.save(str(src))

    # Inject docProps/custom.xml and xl/threadedComments/threadedComment1.xml into the zip
    with zipfile.ZipFile(str(src), "a") as zf:
        zf.writestr(
            "docProps/custom.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"'
            ' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="OwnerEmail">'
            '<vt:lpwstr>grace@secret.com</vt:lpwstr></property></Properties>',
        )
        zf.writestr(
            "xl/threadedComments/threadedComment1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ThreadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments">'
            '<threadedComment ref="A1" id="{1}" personId="{2}"><text>heidi@secret.com</text></threadedComment>'
            '</ThreadedComments>',
        )

    counts, note = redact_file(src, dst, extra_terms=["Table_frank"])
    assert dst.is_file()
    assert counts.get("email", 0) >= 6, counts
    assert counts.get("ssn", 0) >= 1, counts
    assert "verified on read-back" in note

    # Verify ZERO PII survived anywhere in ANY XML or rels part of dst
    forbidden = [
        "alice@secret.com",
        "bob@secret.com",
        "carol@secret.com",
        "dave@secret.com",
        "eve@secret.com",
        "grace@secret.com",
        "heidi@secret.com",
        "123-45-6789",
        "Table_frank",
    ]
    with zipfile.ZipFile(str(dst)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            blob = zf.read(info).decode("utf-8", errors="replace").lower()
            for needle in forbidden:
                assert needle.lower() not in blob, f"{needle!r} survived in {info.filename}"

    # Verify openpyxl can cleanly reload the redacted workbook and sheet title <= 31 chars
    reloaded = openpyxl.load_workbook(str(dst))
    for sheet in reloaded.worksheets:
        assert len(sheet.title) <= 31


def test_c6_b5_pdf_confirmed_mode_scrubs_metadata_uri_and_kerning_and_fails_closed(tmp_path, monkeypatch):
    import pikepdf

    src = tmp_path / "confirmed.pdf"
    dst = tmp_path / "confirmed_out.pdf"

    # Build a valid PDF with normal body text + kerning-split TJ + /Info metadata + /Annots /A /URI
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        # Normal body text plus wide-kerned TJ split ("alice" -400 "@secret.com")
        stream = (
            b"BT /F1 12 Tf 72 720 Td (Hello world regular body text for redaction test) Tj "
            b"0 -20 Td [(alice) -400 (@secret.com)] TJ ET"
        )
        page.Contents = pdf.make_stream(stream)
        annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([72, 700, 200, 720]),
                A=pikepdf.Dictionary(
                    S=pikepdf.Name("/URI"),
                    URI=pikepdf.String("mailto:alice@secret.com"),
                ),
            )
        )
        page.Annots = pikepdf.Array([annot])
        pdf.docinfo["/Author"] = pikepdf.String("alice@secret.com")
        pdf.docinfo["/Title"] = pikepdf.String("CONFIDENTIAL-MATTER-77")
        pdf.save(str(src))

    terms = ["alice@secret.com", "CONFIDENTIAL-MATTER-77"]
    counts, note = redact_file(src, dst, only_terms=terms)
    assert dst.is_file()
    assert counts, f"expected hits when confirmed terms sat in metadata/URI/kerning TJ, got {counts} / {note}"
    assert "identical to the original" not in note

    # Read EVERY string in dst via pdf_redact._every_string_in -> zero survivors!
    with pikepdf.open(str(dst)) as check_pdf:
        all_strings = " ".join(pdf_redact._every_string_in(check_pdf)).lower()
        assert "alice@secret.com" not in all_strings
        assert "confidential-matter-77" not in all_strings

    # Fail-closed check: if _verify reports a survivor in confirmed mode, ValueError is raised and dst deleted.
    dst_fail = tmp_path / "confirmed_fail.pdf"

    def _boom_verify(written: Path, targets: list[str]) -> None:
        written.unlink(missing_ok=True)
        raise pdf_redact.RedactionUnverified("1 value(s) still extractable: 'CONFIDENTIAL-MATTER-77'")

    monkeypatch.setattr(pdf_redact, "_verify", _boom_verify)
    with pytest.raises(ValueError, match="no redacted copy was kept"):
        redact_file(src, dst_fail, only_terms=terms)
    assert not dst_fail.exists()


# =========================================================================== #
# 6. C6-B6 (P0): Embedder egress + trust_env=False + opencode-cli stays_on_this_network
# =========================================================================== #


def test_c6_b6_embedder_egress_cloud_models_proxy_upstreams_and_trust_env():
    # (a) OllamaEmbedder._client() sets trust_env=False
    emb = OllamaEmbedder("http://127.0.0.1:11434", model="nomic-embed-text")
    client = emb._client()
    try:
        assert client._trust_env is False
    finally:
        client.close()

    # (b) Ollama cloud models (:cloud / -cloud) refused under local_only_scope(True)
    called = []

    class _NoHttp:
        def post(self, *a, **k):
            called.append(1)
            raise AssertionError("HTTP must not be called")

    with egress.local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud"):
            OllamaEmbedder("http://127.0.0.1:11434", model="qwen3:cloud", http=_NoHttp()).embed("hi")
        with pytest.raises(EmbedderError, match="cloud"):
            OpenAICompatEmbedder("http://127.0.0.1:4000", model="gpt-oss:120b-cloud", http=_NoHttp()).embed("hi")
        # (c) Proxy upstream resolving to cloud -> refused
        with pytest.raises(EmbedderError, match="cloud"):
            OllamaEmbedder(
                "http://127.0.0.1:4000",
                model="text-embedding-3-small",
                http=_NoHttp(),
                upstream_place=lambda _u, _m: "cloud",
            ).embed("hi")
        with pytest.raises(EmbedderError, match="cloud"):
            OpenAICompatEmbedder(
                "http://127.0.0.1:4000",
                model="text-embedding-3-small",
                http=_NoHttp(),
                upstream_place=lambda _u, _m: "cloud",
            ).embed("hi")
        # Failing oracle -> fail closed
        with pytest.raises(EmbedderError):
            OpenAICompatEmbedder(
                "http://127.0.0.1:4000",
                model="embed-x",
                http=_NoHttp(),
                upstream_place=lambda _u, _m: (_ for _ in ()).throw(RuntimeError("boom")),
            ).embed("hi")
    assert called == []

    # (d) opencode-cli stays_on_this_network checks model + allowlist
    assert egress.stays_on_this_network("opencode-cli") is True
    assert egress.stays_on_this_network("opencode-cli", None, None, "openai/gpt-4o") is False
    assert egress.stays_on_this_network("opencode-cli", None, None, "spark/qwen3:cloud") is False

    mgr = ProviderManager(opencode_allowed=lambda: ["spark/fleet"])
    mgr._opencode_cache = ["spark/fleet"]
    assert egress.stays_on_this_network("opencode-cli", mgr, None, "spark/fleet") is True
    assert egress.stays_on_this_network("opencode-cli", mgr, None, "spark/frontier") is False
    assert egress.stays_on_this_network("opencode-cli", mgr, None, "openai/gpt-4o") is False
    mgr._opencode_cache = ["spark/qwen3:cloud"]
    assert egress.stays_on_this_network("opencode-cli", mgr, None, "spark/qwen3:cloud") is False


# =========================================================================== #
# 7. C6-B7 (P1): Daemon-token scrubbing & core.procs parity in CLI helpers
# =========================================================================== #


def test_c6_b7_cli_auth_opencode_scrub_daemon_env_and_claude_handshake_uses_procs(monkeypatch):
    from iron_jarvis.core import procs

    monkeypatch.setenv("IRONJARVIS_TOKEN", _SENTINEL_DAEMON)
    monkeypatch.setenv("IRONJARVIS_MCP_TOKEN", _SENTINEL_MCP)
    seen_envs: list[dict[str, str]] = []

    def _fake_run(argv, *, timeout=None, env=None, **kw):
        seen_envs.append(dict(env or {}))
        return procs.Result(returncode=0, stdout=b"ok", stderr=b"", args=argv, timeout=timeout)

    monkeypatch.setattr(procs, "run", _fake_run)

    # (1) cli_auth._run_probe strips daemon tokens
    cli_auth._run_probe(["claude", "auth", "status"])
    assert "IRONJARVIS_TOKEN" not in seen_envs[-1]
    assert "IRONJARVIS_MCP_TOKEN" not in seen_envs[-1]

    # (2) opencode._run strips daemon tokens
    opencode._run(["opencode", "models"])
    assert "IRONJARVIS_TOKEN" not in seen_envs[-1]
    assert "IRONJARVIS_MCP_TOKEN" not in seen_envs[-1]

    # (3) claude_models._run_handshake uses procs.spawn / procs.kill_tree / procs.release
    # conftest.py stubs claude_models._run_handshake session-wide; compile the
    # real function definition from source in claude_models.__dict__ so we test
    # the real body without touching the global stub or spawning real claude.
    import ast

    cm_src = Path(claude_models.__file__).read_text(encoding="utf-8")
    cm_tree = ast.parse(cm_src, filename=str(claude_models.__file__))
    fn_node = next(
        n for n in cm_tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_run_handshake"
    )
    ns: dict[str, Any] = dict(claude_models.__dict__)
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), str(claude_models.__file__), "exec"), ns, ns)
    real_run_handshake = ns["_run_handshake"]

    events: list[str] = []

    class _FakeProc:
        def __init__(self, should_timeout: bool) -> None:
            self._should_timeout = should_timeout
            self._timed_out = False

        def communicate(self, data=None, timeout=None):
            if self._should_timeout and not self._timed_out:
                self._timed_out = True
                raise subprocess.TimeoutExpired(["claude"], timeout or 1)
            return b'{"type":"control_response"}\n', b""

    mode = {"timeout": False}

    def _fake_spawn(argv, **kw):
        events.append("spawn")
        return _FakeProc(mode["timeout"])

    ns["_claude_binary"] = lambda: "/usr/bin/claude"
    monkeypatch.setattr(procs, "spawn", _fake_spawn)
    monkeypatch.setattr(procs, "kill_tree", lambda p: events.append("kill_tree"))
    monkeypatch.setattr(procs, "release", lambda p: events.append("release"))

    out = real_run_handshake(5.0)
    assert "control_response" in out
    assert events == ["spawn", "release"]

    events.clear()
    mode["timeout"] = True
    with pytest.raises(subprocess.TimeoutExpired):
        real_run_handshake(0.5)
    assert events == ["spawn", "kill_tree", "release"]


# =========================================================================== #
# 8. C6-B8 (P1): AnthropicAdapter._anthropic_provider_error scrubs credentials
# =========================================================================== #


def test_c6_b8_anthropic_provider_error_scrubs_sent_credentials():
    req = httpx.Request(
        "POST",
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": _SENTINEL_ANTHRO,
            "Authorization": f"Bearer {_SENTINEL_BEARER}",
        },
    )
    resp = httpx.Response(401, request=req)

    class _FakeAnthropicError(Exception):
        status_code = 401
        response = resp

    exc = _FakeAnthropicError(
        f"Error code: 401 - invalid x-api-key {_SENTINEL_ANTHRO} and bearer {_SENTINEL_BEARER}"
    )
    pe = _anthropic_provider_error(exc)
    assert isinstance(pe, ProviderError)
    assert pe.status_code == 401
    assert _SENTINEL_ANTHRO not in str(pe)
    assert _SENTINEL_BEARER not in str(pe)
    assert "[key hidden]" in str(pe)


# =========================================================================== #
# 9. C6-B9 (P1): Corrupt/non-dict payload_json in _run_scheduled & _rehearse_scheduled
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b9_corrupt_and_nondict_payload_json_handled_cleanly(tmp_path, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator
    mock_ch = MockChannel()
    notifier = Notifier()
    notifier.add_channel("mock", mock_ch)
    platform.notifier = notifier

    for name, bad_json in (("bad-json-sched", "{corrupt"), ("nondict-sched", "[1, 2, 3]")):
        with session_scope(platform.engine) as db:
            row = ScheduledTaskRecord(
                name=name,
                kind="task",
                cron="0 9 * * *",
                payload_json=bad_json,
            )
            db.add(row)
            db.commit()
            db.refresh(row)

        # Must NOT raise uncaught out of _run_scheduled
        await platform.scheduler.run_callback(row)
        with session_scope(platform.engine) as db:
            from sqlmodel import select

            saved = db.exec(select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == name)).first()
            assert saved is not None
            assert saved.last_status == "error"
            assert saved.last_detail

        # _rehearse_scheduled must refuse (not coerce to {})
        reh = await platform.rehearse_scheduled(row, "reh_c6b9")
        assert reh["ok"] is False
        assert "corrupt" in reh["error"].lower() or "invalid" in reh["error"].lower()


# =========================================================================== #
# 10. C6-B10 (P1): Non-blocking OpenCode resolution & refresh_opencode warm
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b10_opencode_resolve_off_loop_and_available_nonblocking_while_warming():
    loop_thread = threading.current_thread()
    resolve_threads: list[threading.Thread] = []

    def _allowed() -> list[str]:
        resolve_threads.append(threading.current_thread())
        return ["spark/fleet"]

    adapter = OpencodeCliAdapter(
        model="spark/fleet",
        allowed=_allowed,
        runner=lambda argv, stdin, env=None: (
            0,
            json.dumps({"type": "text", "part": {"type": "text", "text": "hello"}}),
            "",
        ),
        which=lambda _n: "/usr/bin/opencode",
    )
    res = await adapter.complete(
        system="", messages=[LLMMessage(role="user", content="hi")], tools=[]
    )
    assert res.text == "hello"
    assert resolve_threads and resolve_threads[0] is not loop_thread

    # refresh_opencode triggers warm_opencode; available('opencode-cli') returns
    # immediately without blocking while the slow resolver is in flight.
    started = threading.Event()
    release = threading.Event()

    def _slow_resolver() -> list[str]:
        started.set()
        release.wait(10)
        return ["spark/fleet"]

    mgr = ProviderManager(opencode_allowed=_slow_resolver)
    mgr._cli_binary_present = lambda _b: True  # type: ignore[method-assign]
    mgr.refresh_opencode()
    assert started.wait(5), "refresh_opencode must trigger warm_opencode in background"

    t0 = time.monotonic()
    avail_while_warming = mgr.available("opencode-cli")
    elapsed = time.monotonic() - t0
    assert avail_while_warming is False
    assert elapsed < 0.5, f"available('opencode-cli') blocked for {elapsed:.2f}s while warming"

    release.set()
    # Wait briefly for warm thread to populate cache
    for _ in range(100):
        if mgr._opencode_cache is not None:
            break
        await asyncio.sleep(0.01)
    assert mgr.available("opencode-cli") is True


# =========================================================================== #
# 11. C6-B11 (P1): Sync SQLite & vault calls offloaded onto asyncio.to_thread
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b11_inbound_goals_and_media_offload_sync_calls_off_loop(tmp_path, monkeypatch):
    loop_thread = threading.current_thread()

    # (a) comm/inbound.py: _recover_inflight & _deliver_session cancel handler
    engine = make_engine(tmp_path / "inbound_c6b11.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(
            InboundOffsetRecord(
                channel="mock",
                last_update_id=5,
                inflight_update_id=5,
                inflight_chat_id="chat-1",
            )
        )
        db.commit()

    clear_threads: list[threading.Thread] = []
    set_offset_threads: list[threading.Thread] = []
    in_notifier = Notifier()
    in_notifier.add_channel("mock", MockChannel())
    poller = InboundPoller(
        notifier=in_notifier,
        orchestrator=SimpleNamespace(),
        engine=engine,
        event_bus=EventBus(),
    )
    real_clear = poller._clear_inflight
    real_set = poller._set_offset

    def _spy_clear(ch: str) -> None:
        clear_threads.append(threading.current_thread())
        return real_clear(ch)

    def _spy_set(ch: str, offset: int, *, inflight: Any = None) -> None:
        set_offset_threads.append(threading.current_thread())
        return real_set(ch, offset, inflight=inflight)

    monkeypatch.setattr(poller, "_clear_inflight", _spy_clear)
    monkeypatch.setattr(poller, "_set_offset", _spy_set)

    recovered = await poller._recover_inflight("mock", MockChannel())
    assert recovered is not None and recovered["status"] == "dropped"
    assert clear_threads and clear_threads[0] is not loop_thread

    # Shutdown cancel handler in _deliver_session
    gate = asyncio.Event()

    async def _hang(_sid: str):
        gate.set()
        await asyncio.sleep(60)

    poller.orchestrator = SimpleNamespace(run_session=_hang)
    msg = InboundMessage(sender_id="u1", text="hi", update_id=9, reply_to="r1")
    sess = SimpleNamespace(id="sess_cancel_c6b11", provider="mock")
    task = asyncio.create_task(poller._deliver_session("mock", MockChannel(), msg, sess))
    await gate.wait()
    poller._shutting_down = True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert set_offset_threads and set_offset_threads[0] is not loop_thread

    # (b) goals/engine.py: _run_iteration, _iterate, stop_goal offload self.store calls
    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "goal_home"))
    platform = build_platform(str(tmp_path))
    ge = platform.goal_engine
    goal = await ge.create_goal(
        name="Offload Goal",
        contract_text="Test offload",
        budget={"max_tokens": 10000},
    )
    store_threads: list[tuple[str, threading.Thread]] = []
    orig_get = ge.store.get
    orig_set_cp = ge.store.set_checkpoint
    orig_trans = ge.store.transition

    def _spy_get(gid: str):
        store_threads.append(("get", threading.current_thread()))
        return orig_get(gid)

    def _spy_set_cp(gid: str, cp: dict[str, Any]):
        store_threads.append(("set_checkpoint", threading.current_thread()))
        return orig_set_cp(gid, cp)

    def _spy_trans(gid: str, st: str):
        store_threads.append(("transition", threading.current_thread()))
        return orig_trans(gid, st)

    monkeypatch.setattr(ge.store, "get", _spy_get)
    monkeypatch.setattr(ge.store, "set_checkpoint", _spy_set_cp)
    monkeypatch.setattr(ge.store, "transition", _spy_trans)

    async def _fast_run_session(session: Session) -> Session:
        with session_scope(platform.engine) as db:
            row = db.get(Session, session.id)
            assert row is not None
            row.status = SessionStatus.COMPLETED
            row.summary = "done"
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    monkeypatch.setattr(ge, "_run_session", _fast_run_session)
    res = await ge.run_iteration(goal.id)
    assert res["ok"] is True
    assert store_threads, "expected store calls"
    assert all(th is not loop_thread for _op, th in store_threads), (
        f"store called on event loop: {[(op, th is loop_thread) for op, th in store_threads]}"
    )

    store_threads.clear()
    await ge.stop_goal(goal.id)
    assert store_threads and all(th is not loop_thread for _op, th in store_threads)

    # (c) media/openai_images.py: start() offloads _key()
    oai_key_threads: list[threading.Thread] = []

    def _oai_key() -> str:
        oai_key_threads.append(threading.current_thread())
        return "sentinel-oai-key-c6b11"

    class _OaiResp:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> dict[str, Any]:
            return {"data": [{"b64_json": base64.b64encode(_PNG_1PX).decode()}]}

    oai = OpenAIImagesProvider(key_resolver=_oai_key, http=lambda *a, **k: _OaiResp())
    await oai.start("gpt-image-1", {"prompt": "a cat"}, "image", "idem-1")
    assert oai_key_threads and oai_key_threads[0] is not loop_thread

    # (d) media/pixio.py: _api(), _all_pricing(), upload() offload _need_key()
    px_key_threads: list[threading.Thread] = []

    def _px_key() -> str:
        px_key_threads.append(threading.current_thread())
        return "sentinel-pixio-key-c6b11"

    class _PxResp:
        def __init__(self, body: Any) -> None:
            self.status_code = 200
            self.headers: dict[str, str] = {}
            self._body = body

        def json(self) -> Any:
            return self._body

    def _px_http(method: str, url: str, headers: dict, body: Any):
        if url.endswith("/pricing"):
            return _PxResp({"pricing": []})
        return _PxResp({"models": []})

    px = PixioProvider(
        key_resolver=_px_key,
        http=_px_http,
        http_upload=lambda *a, **k: _PxResp({"url": "https://cdn.example.com/u.png"}),
    )
    await px._api("GET", "/api/v1/models")
    assert px_key_threads and px_key_threads[-1] is not loop_thread
    await px._all_pricing()
    assert px_key_threads[-1] is not loop_thread
    from iron_jarvis.workmap.clients import wall as _wm_wall

    sample = tmp_path / "img.png"
    sample.write_bytes(_PNG_1PX)
    with _wm_wall.owner_screen():
        uploaded_url = await px.upload(sample, mime="image/png")
    assert uploaded_url == "https://cdn.example.com/u.png"
    assert px_key_threads[-1] is not loop_thread


# =========================================================================== #
# 12. C6-B12 (P1): OpenAIImagesProvider._done eviction & httpx.HTTPError wrap
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b12_openai_images_evicts_done_and_wraps_httpx_errors():
    now = [1000.0]

    class _Resp:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> dict[str, Any]:
            return {"data": [{"b64_json": base64.b64encode(_PNG_1PX).decode()}]}

    p = OpenAIImagesProvider(
        key_resolver=lambda: "sentinel-oai-c6b12",
        http=lambda *a, **k: _Resp(),
        clock=lambda: now[0],
    )

    # (1) Consumed entry evicted on poll()
    h = await p.start("gpt-image-1", {"prompt": "one"}, "image", "k1")
    assert h.job_id in p._done
    st1 = await p.poll(h.job_id)
    assert st1.status == "succeeded" and st1.payload == _PNG_1PX
    assert h.job_id not in p._done
    st2 = await p.poll(h.job_id)
    assert st2.status == "failed"

    # (2) Bounded LRU cap (_DONE_MAX_ENTRIES)
    handles = []
    for i in range(_DONE_MAX_ENTRIES + 8):
        now[0] += 1.0
        handles.append(await p.start("gpt-image-1", {"prompt": f"p{i}"}, "image", f"k-{i}"))
    assert len(p._done) <= _DONE_MAX_ENTRIES
    # Oldest handle was evicted; newest handle survives
    assert handles[0].job_id not in p._done
    assert handles[-1].job_id in p._done

    # (3) TTL expiration
    now[0] += _DONE_TTL_S + 5.0
    expired_state = await p.poll(handles[-1].job_id)
    assert expired_state.status == "failed"
    assert len(p._done) == 0

    # (4) httpx.HTTPError wrapped into MediaError('provider_error', ...)
    def _net_fail(*a, **k):
        raise httpx.ConnectError("connection refused")

    p_err = OpenAIImagesProvider(
        key_resolver=lambda: "sentinel-oai-c6b12",
        http=_net_fail,
    )
    with pytest.raises(MediaError) as exc_info:
        await p_err.start("gpt-image-1", {"prompt": "fail"}, "image", "k-fail")
    assert exc_info.value.code == "provider_error"
    assert "ConnectError" in exc_info.value.words


# =========================================================================== #
# 13. C6-B13 (P2): ocr_document(vision=False) runs Windows local OCR on images
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b13_ocr_document_vision_false_runs_local_ocr_on_raster_images(tmp_path, monkeypatch):
    img_path = tmp_path / "scan.png"
    Image.new("RGB", (64, 64), color=(255, 255, 255)).save(img_path)

    local_calls: list[int] = []
    router_calls: list[int] = []

    class _NeverRouter:
        async def complete(self, *a, **k):
            router_calls.append(1)
            raise AssertionError("vision router must NOT be called when vision=False")

    def _fake_read_pages(blobs, numbers, config=None):
        local_calls.append(len(blobs))
        return {
            1: local_ocr.OcrResult(
                text="INVOICE #42 Total $123.45",
                confident=False,  # even doubtful local read is kept when vision=False
                number_heavy=True,
                seconds=0.05,
            )
        }

    monkeypatch.setattr(local_ocr, "read_pages", _fake_read_pages)
    cfg = Config(home=tmp_path / "home", project_root=tmp_path)
    text, note = await ocr_mod.ocr_document(img_path, _NeverRouter(), config=cfg, vision=False)
    assert local_calls == [1]
    assert router_calls == []
    assert "INVOICE #42" in text
    assert ocr_mod.OCR_MARK in note

    # When local OCR returns nothing, returns ("", "") without calling vision router
    monkeypatch.setattr(local_ocr, "read_pages", lambda blobs, numbers, config=None: {})
    text2, note2 = await ocr_mod.ocr_document(img_path, _NeverRouter(), config=cfg, vision=False)
    assert (text2, note2) == ("", "")
    assert router_calls == []


# =========================================================================== #
# 14. C6-B14 (P2): voice._refuse_off_network checks proxy upstream locality
# =========================================================================== #


@pytest.mark.asyncio
async def test_c6_b14_voice_refuse_off_network_checks_proxy_upstream_locality():
    # Loopback LiteLLM proxy forwarding whisper-1 to cloud -> MUST refuse!
    providers_cloud = ProviderManager(
        custom_base_url="http://127.0.0.1:4000/v1",
        upstream_place=lambda prov, model: "cloud" if model in ("whisper-1", "") else "local",
    )
    platform_cloud = SimpleNamespace(
        providers=providers_cloud,
        config=SimpleNamespace(custom_base_url="http://127.0.0.1:4000/v1", voice_transcribe_model="whisper-1"),
    )

    with pytest.raises(voice_routes.SpeechKeptHere):
        voice_routes._refuse_off_network(
            "custom",
            "http://127.0.0.1:4000/v1/audio/transcriptions",
            platform=platform_cloud,
            model="whisper-1",
        )

    # Dedicated voice URL pointing at same loopback proxy -> ALSO refused!
    with pytest.raises(voice_routes.SpeechKeptHere):
        voice_routes._refuse_off_network(
            "voice",
            "http://127.0.0.1:4000/v1/audio/transcriptions",
            platform=platform_cloud,
            model="whisper-1",
        )

    # Failing upstream_place oracle -> fails CLOSED!
    providers_boom = ProviderManager(
        custom_base_url="http://127.0.0.1:4000/v1",
        upstream_place=lambda _p, _m: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    platform_boom = SimpleNamespace(
        providers=providers_boom,
        config=SimpleNamespace(custom_base_url="http://127.0.0.1:4000/v1", voice_transcribe_model="whisper-1"),
    )
    with pytest.raises(voice_routes.SpeechKeptHere):
        voice_routes._refuse_off_network(
            "custom",
            "http://127.0.0.1:4000/v1/audio/transcriptions",
            platform=platform_boom,
            model="whisper-1",
        )

    # Anti-vacuity: local upstream on loopback passes cleanly!
    voice_routes._refuse_off_network(
        "custom",
        "http://127.0.0.1:4000/v1/audio/transcriptions",
        platform=platform_cloud,
        model="faster-whisper-local",
    )

    # End-to-end transcribe_clip refuses with SpeechKeptHere (409) BEFORE sending audio!
    d = SimpleNamespace(
        platform=platform_cloud,
        _voice_backend=lambda: ("custom", "http://127.0.0.1:4000/v1/audio/transcriptions", ""),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
    )
    with pytest.raises(voice_routes.SpeechKeptHere):
        await voice_routes.transcribe_clip(
            d,
            data=b"RIFF....",
            mime="audio/wav",
            local_only=True,
        )


# =========================================================================== #
# 15. Review-round regressions (#602 items 1..5)
# =========================================================================== #


def test_c6_b6_platform_embedder_upstream_place_user_fleet_node_and_loopback_aliases(
    tmp_path, monkeypatch
):
    """#602-1 (C6-B6): _embedder_upstream_place matches user-added / non-routable
    fleet proxy nodes via routes_for(node.id) AND normalizes loopback/default-port
    aliases (127.0.0.1 vs localhost vs ::1, :80 vs default)."""
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.fleet.upstreams import RouteTable, Upstream

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    fleet = platform.fleet
    fleet.add(
        FleetNode(
            id="litellm",
            label="User Proxy",
            base_url="http://localhost:4000/v1",
            routable=False,
        )
    )
    fleet.set_routes(
        "litellm",
        RouteTable(
            entries=(
                Upstream(
                    alias="text-embedding-3-small",
                    model="openai/text-embedding-3-small",
                    place="cloud",
                ),
                Upstream(
                    alias="nomic-embed-text",
                    model="ollama/nomic-embed-text",
                    place="local",
                ),
            )
        ),
    )
    fleet.add(
        FleetNode(
            id="litellm80",
            label="User Proxy Default Port",
            base_url="http://localhost/v1",
            routable=True,
        )
    )
    fleet.set_routes(
        "litellm80",
        RouteTable(
            entries=(
                Upstream(
                    alias="text-embedding-3-small",
                    model="openai/text-embedding-3-small",
                    place="cloud",
                ),
            )
        ),
    )

    # Wire the exact platform callback onto fresh OpenAICompatEmbedders by
    # switching through platform.embedder.base (the real SwitchableEmbedder).
    emb_ip = OpenAICompatEmbedder(
        base_url="http://127.0.0.1:4000/v1", model="text-embedding-3-small"
    )
    platform.embedder.base.switch(emb_ip)
    with egress.local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud service"):
            emb_ip._check_egress()

    emb_v6 = OpenAICompatEmbedder(
        base_url="http://[::1]:4000/v1", model="text-embedding-3-small"
    )
    platform.embedder.base.switch(emb_v6)
    with egress.local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud service"):
            emb_v6._check_egress()

    emb_port80 = OpenAICompatEmbedder(
        base_url="http://127.0.0.1:80/v1", model="text-embedding-3-small"
    )
    platform.embedder.base.switch(emb_port80)
    with egress.local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud service"):
            emb_port80._check_egress()

    # Anti-vacuity: local upstream on the same proxy passes under local_only_scope(True).
    emb_local = OpenAICompatEmbedder(
        base_url="http://127.0.0.1:4000/v1", model="nomic-embed-text"
    )
    platform.embedder.base.switch(emb_local)
    with egress.local_only_scope(True):
        emb_local._check_egress()


def test_c6_b5_xlsx_hyperlink_location_and_cross_sheet_formula_renamed_tab(tmp_path):
    """#602-2 (C6-B5): .xlsx redacts cell.hyperlink.location (even location-only),
    rewrites cross-sheet formulas referencing renamed tabs regardless of sheet
    order, and enforces read-back on <hyperlink location/display>."""
    from openpyxl.worksheet.hyperlink import Hyperlink

    # (a) Location-only hyperlink with NO other PII anywhere in the workbook.
    src_loc = tmp_path / "loc_only.xlsx"
    dst_loc = tmp_path / "loc_only.redacted.xlsx"
    wb_loc = openpyxl.Workbook()
    ws_loc = wb_loc.active
    ws_loc["A1"] = "Overview"
    ws_loc["A2"] = "Jump"
    ws_loc["A2"].hyperlink = Hyperlink(ref="A2", location="'bob@secret.com'!A1")
    wb_loc.save(str(src_loc))

    counts_loc, note_loc = redact_file(src_loc, dst_loc, style="label")
    assert counts_loc.get("email", 0) >= 1
    assert "nothing was found" not in note_loc
    with zipfile.ZipFile(str(dst_loc)) as zf:
        for info in zf.infolist():
            if info.filename.lower().endswith((".xml", ".rels")):
                raw = zf.read(info).decode("utf-8", errors="ignore")
                assert "bob@secret.com" not in raw.lower(), f"leaked in {info.filename}"

    # (b) Summary sheet precedes renamed client sheet in workbook order; holds
    # cross-sheet formulas + pure calculation formula + internal hyperlink.
    src_ref = tmp_path / "cross_sheet.xlsx"
    dst_ref = tmp_path / "cross_sheet.redacted.xlsx"
    wb_ref = openpyxl.Workbook()
    ws_summary = wb_ref.active
    ws_summary.title = "Summary"
    ws_summary["A1"] = "='alice@secret.com'!A1"
    ws_summary["A2"] = "=SUM('alice@secret.com'!B1:B3)"
    ws_summary["A3"] = "=1+2"
    ws_client = wb_ref.create_sheet(title="alice@secret.com")
    ws_client["A1"] = "Balance"
    ws_client["B1"] = 10
    ws_client["B2"] = 20
    ws_client["B3"] = 30
    ws_client["A2"] = "Open detail"
    ws_client["A2"].hyperlink = Hyperlink(
        ref="A2",
        location="'alice@secret.com'!A1",
        display="See alice@secret.com",
    )
    wb_ref.save(str(src_ref))

    counts_ref, note_ref = redact_file(src_ref, dst_ref, style="label")
    assert counts_ref.get("email", 0) >= 2
    assert "read-back" in note_ref
    with zipfile.ZipFile(str(dst_ref)) as zf:
        for info in zf.infolist():
            if info.filename.lower().endswith((".xml", ".rels")):
                raw = zf.read(info).decode("utf-8", errors="ignore")
                assert "alice@secret.com" not in raw.lower(), f"leaked in {info.filename}"

    out_wb = openpyxl.load_workbook(str(dst_ref))
    out_summary, out_client = out_wb.worksheets[0], out_wb.worksheets[1]
    new_tab = out_client.title
    assert "alice@secret.com" not in new_tab.lower()
    assert out_summary["A1"].value == f"='{new_tab}'!A1"
    assert out_summary["A2"].value == f"=SUM('{new_tab}'!B1:B3)"
    assert out_summary["A3"].value == "=1+2"
    assert out_client["A2"].hyperlink.location == f"'{new_tab}'!A1"
    assert "alice@secret.com" not in (out_client["A2"].hyperlink.display or "").lower()

    # (c) Read-back verifier directly catches surviving <hyperlink location/display>.
    src_surv = tmp_path / "hl_surv.xlsx"
    wb_surv = openpyxl.Workbook()
    ws_surv = wb_surv.active
    ws_surv["A2"] = "Jump"
    ws_surv["A2"].hyperlink = Hyperlink(
        ref="A2", location="'carol@secret.com'!A1", display="carol@secret.com"
    )
    wb_surv.save(str(src_surv))
    with pytest.raises(ValueError, match="still in the copy"):
        redact_mod._check_xlsx_output(src_surv, {}, ["carol@secret.com"])
    assert not src_surv.exists()


def test_c6_b14_voice_loopback_alias_and_non_routable_fleet_proxy(tmp_path):
    """#602-3 (C6-B14): voice._refuse_off_network normalizes loopback/default-port
    aliases AND checks non-routable platform.fleet proxy nodes."""
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.fleet.registry import FleetRegistry
    from iron_jarvis.fleet.upstreams import RouteTable, Upstream

    # (a) Loopback alias (127.0.0.1 vs localhost, ::1 vs localhost) & default port (:80 vs implicit)
    providers_alias = ProviderManager(
        custom_base_url="http://localhost:4000/v1",
        upstream_place=lambda _p, m: "cloud" if m == "whisper-1" else "local",
    )
    platform_alias = SimpleNamespace(
        providers=providers_alias,
        config=SimpleNamespace(custom_base_url="http://localhost:4000/v1"),
    )
    for alias_url in (
        "http://127.0.0.1:4000/v1/audio/transcriptions",
        "http://[::1]:4000/v1/audio/transcriptions",
    ):
        with pytest.raises(voice_routes.SpeechKeptHere):
            voice_routes._refuse_off_network(
                "voice", alias_url, platform=platform_alias, model="whisper-1"
            )

    providers_port80 = ProviderManager(
        custom_base_url="http://localhost/v1",
        upstream_place=lambda _p, m: "cloud" if m == "whisper-1" else "local",
    )
    platform_port80 = SimpleNamespace(
        providers=providers_port80,
        config=SimpleNamespace(custom_base_url="http://localhost/v1"),
    )
    with pytest.raises(voice_routes.SpeechKeptHere):
        voice_routes._refuse_off_network(
            "voice",
            "http://127.0.0.1:80/v1/audio/transcriptions",
            platform=platform_port80,
            model="whisper-1",
        )

    # (b) Non-routable platform.fleet proxy node (not in providers._factories!)
    cfg = Config(home=tmp_path / "home", project_root=tmp_path)
    fleet = FleetRegistry(cfg, persist=lambda *_a, **_k: None)
    fleet.add(
        FleetNode(
            id="hidden-proxy",
            label="Non-routable Proxy",
            base_url="http://localhost:4100/v1",
            routable=False,
        )
    )
    fleet.set_routes(
        "hidden-proxy",
        RouteTable(
            entries=(
                Upstream(alias="whisper-1", model="openai/whisper-1", place="cloud"),
                Upstream(alias="faster-whisper", model="ollama/faster-whisper", place="local"),
            )
        ),
    )
    platform_fleet = SimpleNamespace(
        providers=ProviderManager(),  # no fleet-hidden-proxy factory!
        fleet=fleet,
        config=cfg,
    )
    with pytest.raises(voice_routes.SpeechKeptHere):
        voice_routes._refuse_off_network(
            "voice",
            "http://127.0.0.1:4100/v1/audio/transcriptions",
            platform=platform_fleet,
            model="whisper-1",
        )
    # Anti-vacuity: local model on the same non-routable proxy is allowed.
    voice_routes._refuse_off_network(
        "voice",
        "http://127.0.0.1:4100/v1/audio/transcriptions",
        platform=platform_fleet,
        model="faster-whisper",
    )


def test_c6_b10_refresh_opencode_beats_inflight_warm_thread():
    """#602-4 (C6-B10): refresh_opencode() while an earlier warm_opencode()
    thread is inside _opencode_resolver() re-resolves instead of keeping the
    stale result."""
    entered1 = threading.Event()
    release1 = threading.Event()
    calls = {"n": 0}

    def _racy_resolver() -> list[str]:
        calls["n"] += 1
        if calls["n"] == 1:
            entered1.set()
            assert release1.wait(timeout=3.0)
            return ["old/model"]
        return ["new/model"]

    mgr = ProviderManager(opencode_allowed=_racy_resolver)
    mgr.warm_opencode()
    assert entered1.wait(timeout=3.0), "first warm thread never entered resolver"

    # Trigger refresh while Thread 1 is still inside _opencode_resolver().
    mgr.refresh_opencode()
    release1.set()

    deadline = time.monotonic() + 3.0
    while mgr._opencode_warming and time.monotonic() < deadline:
        time.sleep(0.01)

    assert mgr._opencode_allowed() == ["new/model"]
    assert mgr._opencode_cache == ["new/model"]
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_c6_b3_goal_schedule_runs_iteration_inside_local_only_scope(
    tmp_path, monkeypatch
):
    """#602-5 (C6-B3): goal schedules with payload.local_only=True or a
    Local-only task.chat_thread_id execute goal_engine.run_iteration inside
    local_only_scope(True), and GoalEngine._try_options propagates local_only."""
    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id="thr_lo_goal_scope",
                title="Private Goal Chat",
                messages_json="[]",
                setup_json=json.dumps({"local_only": True}),
            )
        )
        db.commit()

    goal = await platform.goal_engine.create_goal(
        name="Ordinary Goal",
        contract_text="Check local scope propagation",
        local_only=False,
        budget={"max_tokens": 10000},
    )

    # GoalEngine._try_options itself honors active local_only_scope(True).
    with egress.local_only_scope(True):
        opts = platform.goal_engine._try_options(goal)
    assert (opts.get("options") or {}).get("local_only") is True

    observed_scopes: list[bool] = []

    async def _spy_run_iteration(gid: str) -> dict[str, Any]:
        observed_scopes.append(egress.current_scope().on)
        return {"ok": True, "goal_id": gid, "iteration": 1, "satisfied": False}

    platform.goal_engine.run_iteration = _spy_run_iteration  # type: ignore[method-assign]

    # (a) payload.local_only=True on ordinary goal -> scope.on MUST be True
    task_payload_lo = ScheduledTaskRecord(
        id="sched_goal_lo_payload",
        name="goal-lo-payload",
        kind="goal",
        cron="0 9 * * *",
        payload_json=json.dumps({"goal_id": goal.id, "local_only": True}),
    )
    await platform.scheduler.run_callback(task_payload_lo)

    # (b) Local-only chat_thread_id on ordinary goal -> scope.on MUST be True
    task_chat_lo = ScheduledTaskRecord(
        id="sched_goal_lo_chat",
        name="goal-lo-chat",
        kind="goal",
        cron="0 9 * * *",
        chat_thread_id="thr_lo_goal_scope",
        payload_json=json.dumps({"goal_id": goal.id}),
    )
    await platform.scheduler.run_callback(task_chat_lo)

    # (c) Anti-vacuity: ordinary goal schedule without local_only -> scope.on is False
    task_normal = ScheduledTaskRecord(
        id="sched_goal_normal",
        name="goal-normal",
        kind="goal",
        cron="0 9 * * *",
        payload_json=json.dumps({"goal_id": goal.id}),
    )
    await platform.scheduler.run_callback(task_normal)

    assert observed_scopes == [True, True, False]
