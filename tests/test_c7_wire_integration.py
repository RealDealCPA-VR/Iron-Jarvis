"""Stage 2 cross-track wire integration tests (`feat/c7-v1813`).

Verifies all Cycle 7 cross-track hardening contracts end-to-end across merged
Track 7A (`feat/c7-ext`, C7-A1..A12), Track 7B (`feat/c7-models`, C7-B1..B13),
Track 7C (`feat/c7-devices`, C7-C1..C12 + C7-B2 `core/events.py`), and
Track 7D (`feat/c7-ux`, C7-D1..D14):

1. Cross-track Local-only workflow, EventBus & Proxy Egress (`C7-B2` + `C7-C3` + `C7-A1` + `C7-B1`):
   - Real `WorkflowRunRecord(local_only=True)` + `core/events.py:event_is_local_only`
     (both `run_id` and `chat_thread_id`) + `comm/prompts.py:handle_workflow_waiting`
     and `handle_approval_requested` blocking / scrubbing.
   - `EventBus` (`C7-C3`) thread-safe subscriber delivery surviving a closed foreign
     event loop without dropping healthy subscribers or sync handlers.
   - `memory/steward.py:plan_is_local_only` weekly review lock (Local-only chat,
     Local-only session, unknown hit kind with non-empty `thread_id` all fail closed)
     wired through real `platform.scheduler.run_callback` on `memory-review-weekly`.
   - `C7-B1` zero `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` exfiltration across local
     clients (`OpenAIAdapter`, `OllamaAdapter`, `AnthropicFleetAdapter`, `fleet.probes`,
     `peers.link`, `peers.model_relay`, `voice.transcribe_clip`, `opencode`, `discovery`,
     `core.http.get`) plus `local_only_scope` client cache separation.

2. Cross-track Client Wall, Trust, Tools & Redaction (`C7-A2..A12` + `C7-B4..B6`):
   - `DataSandboxTool` (`run_data_script`) in `core/trust.py:CODE_DENY` and synced
     with `dashboard/lib/trustWords.ts`, plus live spanning-workspace & deep
     provisional Client Wall refusal.
   - `GrepTool` `output_mode="count"` wall (0 walled counts leaked), full-file
     attribution across both `_search_v2` and `plain_grep_bounded`, and `fs_read_ok`
     enforcement across `list_files` and `grep`.
   - `MemoryProposalStore` Undo-before-write (failed `_journal` leaves note intact),
     secret masking (runtime-built sentinel), and concurrent double-apply lock.
   - `.xlsx` formula string literal redaction preserving `=SUM(C1:C100)`, `=A1+100`,
     `=MAX(C1:C10)` while scrubbing `="SSN: ..."`, `=HYPERLINK(...)`, cached `<v>`,
     and failing closed in `_check_xlsx_output`.
   - PDF XMP attribute (`pdf:Keywords="..."`) + XMP element + `/Info` + `/Annots /A /URI`
     discovery and auto-redaction, preserving honest refusal on image-only PDFs.
   - `OpenAIAdapter._consume_chat_stream` premature SSE EOF (`""`, `"{}"`, `"{   }"`,
     `"{not valid json}"`) raising `httpx.RemoteProtocolError` vs clean full non-empty
     tool call and terminated 0-arg tool call succeeding.

3. Cross-track Runtime, Desktop, Dashboard & Chrome Add-on (`C7-C1..C12` + `C7-D1..D14`):
   - `ConfigWriter` rollback on persist failure (mocked errors & real corrupt TOML)
     leaving `Config`, `permissions._base`, `mcp_servers`, `computeruse.policy`, and
     `iron_proxy_enabled` completely untouched.
   - `/events` WebSocket cancel-safe teardown (awaited task cancellation before
     `it.aclose()`, bounded send timeout, zero lingering subscribers on real Starlette
     `TestClient` cycles).
   - `PhoneDoor` WebSocket `/pair` closing with `websocket.close(1008)` and zero
     `http.response.*` frames while HTTP `GET /pair` returns 200 HTML.
   - `desktop/main.js` syntax (`node --check`), `shouldInjectAuth` non-HTTP(S)
     fail-closed execution, `quitCodeHost` ordering before `shutdown()` /
     `quitAndInstall()`, and bounded `taskkill` timeouts.
   - `dashboard/lib/api.ts` untouched, `dashboard/lib/useChatStream.ts` export surface
     untouched, and Chrome add-on git hygiene (`extensions/chrome/.gitignore` ignores
     `node_modules/` & `dist/`, `git ls-files extensions/chrome/node_modules extensions/chrome/dist`
     empty — passing in both `release.yml` mode with `node_modules` installed and
     clean `tests.yml` mode without it).
"""

from __future__ import annotations

import asyncio
import http.server
import json
import re
import shutil
import socket
import subprocess
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pikepdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import etree
from starlette.websockets import WebSocketDisconnect

import iron_jarvis.daemon.routes.system as system_routes
from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.comm.channels import DesktopChannel, TelegramChannel
from iron_jarvis.comm.notifier import Notifier
from iron_jarvis.comm.prompts import (
    PendingPromptStore,
    handle_approval_requested,
    handle_workflow_waiting,
)
from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.core import fs_policy, http as core_http, trust
from iron_jarvis.core.config import Config, ConfigUnreadableError
from iron_jarvis.core.db import (
    init_db,
    make_engine,
    search_index,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import Event, EventBus, event_is_local_only
from iron_jarvis.core.models import (
    ChatThreadRecord,
    Session as IJSession,
    SessionStatus,
)
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.documents import pdf_redact
from iron_jarvis.documents.data_sandbox import DataSandboxTool
from iron_jarvis.documents.redact import (
    _check_xlsx_output,
    redact_file,
    scan_document,
)
from iron_jarvis.fleet import anthropic_compat, probes as fleet_probes
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.ltm.manager import LongTermMemory
from iron_jarvis.ltm.obsidian import MarkdownDirConnector
from iron_jarvis.memory.proposals import MemoryProposalStore
from iron_jarvis.memory.steward import plan_is_local_only
from iron_jarvis.peers import link as peers_link, model_relay
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import discovery, egress, opencode
from iron_jarvis.providers.adapters.base import LLMMessage
from iron_jarvis.providers.adapters.ollama import OllamaAdapter
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.scheduling.models import ScheduledTaskRecord
from iron_jarvis.settings.writer import ConfigWriter
from iron_jarvis.templates import MEMORY_REVIEW_SCHEDULE
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap.clients import (
    ClientRoot,
    names as client_names,
    store as client_store,
    wall as wm_wall,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
MAIN_JS = DESKTOP_DIR / "main.js"

# Inert test sentinels (never shaped like real credentials).
_TOK_GW = "sentinel-c7wire-local-gw-not-real"
_TOK_ANT = "sentinel-c7wire-ant-gw-not-real"
_TOK_PROBE = "sentinel-c7wire-probe-not-real"
_TOK_VOICE = "sentinel-c7wire-voice-not-real"
_TOK_PEER = "sentinel-c7wire-peer-not-real"
_TOK_RELAY = "sentinel-c7wire-relay-not-real"
_TOK_DISC = "sentinel-c7wire-disc-not-real"

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _fake_secret_token() -> str:
    # Built from pieces at runtime so no secret-shaped literal exists in source.
    return "ghp" + "_" + ("A" * 36)


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _fkey(folder: str | Path) -> str:
    return wm_keys.folder_key(wm_keys.home_folder(str(folder)))


def _make_client_map(clients: list[tuple[str, str, Path]]) -> client_store.ClientMap:
    roots = tuple(
        ClientRoot(cid, cname, _fkey(folder), str(folder))
        for cid, cname, folder in clients
    )
    return client_store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=(),
        names={
            cid: (cname, client_names.signature(cname), ())
            for cid, cname, _folder in clients
        },
        waiting_names={},
    )


def _lift_js(start_marker: str, end_fn_marker: str | None = None) -> str:
    src = _read_lf(MAIN_JS)
    start = src.index(start_marker)
    tail = src.index(end_fn_marker or start_marker, start)
    end = src.index("\n}\n", tail) + 3
    return src[start:end]


def _run_node(script: str, tmp_path: Path, stem: str) -> dict[str, Any]:
    path = tmp_path / f"{stem}.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


class _DummyProxy:
    """Ephemeral 127.0.0.1:0 HTTP proxy recording every proxied request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        captured = self.requests

        class _Handler(http.server.BaseHTTPRequestHandler):
            def _record(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                captured.append((self.command, self.path, dict(self.headers.items())))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"proxied": true}')

            do_GET = _record
            do_POST = _record
            do_CONNECT = _record

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> "_DummyProxy":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._srv.shutdown()
        self._srv.server_close()


class _ChatSpyChannel(TelegramChannel):
    supports_inbound = True

    def __init__(self) -> None:
        super().__init__(
            {"inbound_enabled": True, "chat_enabled": True, "allowed_senders": ["777"]}
        )
        self.sent: list[str] = []

    def has_credentials(self) -> bool:
        return True

    def is_authorized(self, sender_id: str) -> bool:
        return str(sender_id) == "777"

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


class _DesktopSpyChannel(DesktopChannel):
    def __init__(self) -> None:
        super().__init__({})
        self.sent: list[str] = []

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


class _SSELines:
    def __init__(self, chunks: list[Any]) -> None:
        self._lines: list[str] = []
        for c in chunks:
            self._lines.append(c if isinstance(c, str) else f"data: {json.dumps(c)}")
            self._lines.append("")

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


def _inject_cached_formula_value(xlsx_path: Path, cell_ref: str, cached: str) -> None:
    """Inject a cached <v> element into a formula cell inside sheet1.xml."""
    with zipfile.ZipFile(xlsx_path, "r") as zin:
        entries = [(info, zin.read(info)) for info in zin.infolist()]
    new_entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    for info, data in entries:
        if info.filename == "xl/worksheets/sheet1.xml":
            root = etree.fromstring(data)
            ns = etree.QName(root).namespace
            tag_v = f"{{{ns}}}v" if ns else "v"
            for el in root.iter():
                if (
                    isinstance(el.tag, str)
                    and etree.QName(el).localname == "c"
                    and el.get("r") == cell_ref
                ):
                    el.set("t", "str")
                    v_el = etree.SubElement(el, tag_v)
                    v_el.text = cached
            data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        new_entries.append((info, data))
    with zipfile.ZipFile(xlsx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for info, data in new_entries:
            zout.writestr(info.filename, data)


# =========================================================================== #
# 1. Cross-track Local-only workflow, EventBus, Weekly Review & Proxy Egress
#    (C7-B2 + C7-C3 + C7-A1 + C7-B1 + C7-B9)
# =========================================================================== #
@pytest.mark.asyncio
async def test_c7_wire_local_only_workflow_eventbus_steward_and_proxy_egress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    platform = build_platform(str(home))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator

    try:
        # --- Part A (C7-B2 + C7-C3): WorkflowRunRecord(local_only=True) + event_is_local_only
        #     (run_id & chat_thread_id) + handle_workflow_waiting / handle_approval_requested ---
        with session_scope(platform.engine) as db:
            db.add(
                WorkflowRunRecord(
                    id="wfrun_c7_wire_lo",
                    workflow_name="PrivateClientAudit",
                    status="waiting",
                    local_only=True,
                    waiting_json=json.dumps({"index": 0, "step": "Ask", "question": "Approve wire?"}),
                )
            )
            db.add(
                WorkflowRunRecord(
                    id="wfrun_c7_wire_pub",
                    workflow_name="PublicSummaryWF",
                    status="waiting",
                    local_only=False,
                    waiting_json=json.dumps({"index": 0, "step": "Ask", "question": "Continue?"}),
                )
            )
            db.add(
                ChatThreadRecord(
                    id="thr_c7_wire_lo",
                    title="Confidential Client Tax Chat",
                    messages_json=json.dumps(
                        [{"role": "user", "content": "Confidential Client Tax Chat balance $412,500"}]
                    ),
                    setup_json=json.dumps({"local_only": True}),
                )
            )
            db.add(
                ChatThreadRecord(
                    id="thr_c7_wire_pub",
                    title="Public Weekly Status",
                    messages_json=json.dumps([{"role": "user", "content": "Public status ok"}]),
                    setup_json=json.dumps({"local_only": False}),
                )
            )
            db.add(
                IJSession(
                    id="ses_c7_wire_lo",
                    task="Private local review",
                    status=SessionStatus.COMPLETED,
                    options_json=json.dumps({"local_only": True}),
                )
            )
            db.commit()

        # event_is_local_only detects BOTH run_id (WorkflowRunRecord.local_only) and chat_thread_id!
        ev_wf_lo = Event(
            type="workflow.waiting",
            payload={"run_id": "wfrun_c7_wire_lo", "workflow": "PrivateClientAudit"},
        )
        ev_wf_pub = Event(
            type="workflow.waiting",
            payload={"run_id": "wfrun_c7_wire_pub", "workflow": "PublicSummaryWF"},
        )
        ev_chat_tid_lo = Event(
            type="workflow.waiting",
            payload={"run_id": "wfrun_c7_wire_pub", "chat_thread_id": "thr_c7_wire_lo"},
        )
        ev_chat_tid_pub = Event(
            type="workflow.waiting",
            payload={"run_id": "wfrun_c7_wire_pub", "chat_thread_id": "thr_c7_wire_pub"},
        )
        assert event_is_local_only(ev_wf_lo, platform.engine) is True
        assert event_is_local_only(ev_wf_pub, platform.engine) is False
        assert event_is_local_only(ev_chat_tid_lo, platform.engine) is True
        assert event_is_local_only(ev_chat_tid_pub, platform.engine) is False

        # Wire Notifier + CommThreadStore + PendingPromptStore for handle_workflow_waiting
        # and handle_approval_requested checks.
        tg = _ChatSpyChannel()
        desk = _DesktopSpyChannel()
        notifier = Notifier()
        notifier.add_channel("telegram", tg)
        notifier.add_channel("desktop", desk)
        platform.notifier = notifier

        tstore = CommThreadStore(platform.engine)
        pstore = PendingPromptStore(platform.engine)
        comm_thread = tstore.resolve("telegram", "777", "Val")

        # 1) Local-only workflow.waiting via DB run_id (NO payload["local_only"] stamp!) MUST block.
        assert (
            handle_workflow_waiting(
                {
                    "type": "workflow.waiting",
                    "payload": {
                        "run_id": "wfrun_c7_wire_lo",
                        "workflow": "PrivateClientAudit",
                        "question": "Approve wire for Hartleys SSN 123-45-6789?",
                    },
                },
                store=pstore,
                notifier=notifier,
                thread_store=tstore,
            )
            == []
        )
        assert tg.sent == []
        assert pstore.newest_open("telegram", "777") is None
        assert tstore.history_body(comm_thread.id) == []

        # 2) Local-only workflow.waiting via chat_thread_id MUST also block.
        assert (
            handle_workflow_waiting(
                {
                    "type": "workflow.waiting",
                    "payload": {
                        "run_id": "wfrun_c7_wire_pub",
                        "chat_thread_id": "thr_c7_wire_lo",
                        "workflow": "PublicSummaryWF",
                        "question": "Secret linked chat question?",
                    },
                },
                store=pstore,
                notifier=notifier,
                thread_store=tstore,
            )
            == []
        )
        assert tg.sent == []

        # Anti-vacuity: public workflow.waiting DOES send and register a pending prompt.
        res_pub_wf = handle_workflow_waiting(
            {
                "type": "workflow.waiting",
                "payload": {
                    "run_id": "wfrun_c7_wire_pub",
                    "chat_thread_id": "thr_c7_wire_pub",
                    "workflow": "PublicSummaryWF",
                    "question": "Continue public summary?",
                },
            },
            store=pstore,
            notifier=notifier,
            thread_store=tstore,
        )
        assert len(res_pub_wf) == 1 and len(tg.sent) == 1
        assert "Continue public summary?" in tg.sent[0]
        pstore.expire(res_pub_wf[0]["prompt_id"])
        tg.sent.clear()

        # 3) handle_approval_requested on Local-only build session scrubs sensitive title/args
        #    via notifier._title_only while public approval preserves its detail.
        res_app_lo = handle_approval_requested(
            {
                "type": "approval.requested",
                "session_id": "ses_c7_wire_lo",
                "payload": {
                    "approval_id": "appr_c7_wire_lo",
                    "surface": "build",
                    "title": "CONFIDENTIAL-CLIENT-MERGER-REPO",
                    "tool": "shell",
                    "args": {"command": "echo SECRET_TAX_412500"},
                },
            },
            store=pstore,
            notifier=notifier,
            thread_store=tstore,
        )
        assert len(res_app_lo) == 1
        lo_prompt = pstore.get(res_app_lo[0]["prompt_id"])
        assert lo_prompt is not None
        assert "CONFIDENTIAL-CLIENT-MERGER-REPO" not in lo_prompt.question
        assert "SECRET_TAX_412500" not in lo_prompt.question
        lo_thread_text = "\n".join(str(m.get("content", "")) for m in tstore.history_body(comm_thread.id))
        assert "CONFIDENTIAL-CLIENT-MERGER-REPO" not in lo_thread_text
        assert "SECRET_TAX_412500" not in lo_thread_text

        # Anti-vacuity: non-local build approval DOES preserve its title.
        res_app_pub = handle_approval_requested(
            {
                "type": "approval.requested",
                "payload": {
                    "approval_id": "appr_c7_wire_pub",
                    "surface": "build",
                    "title": "Public README Polish",
                    "tool": "run_command",
                    "local_only": False,
                },
            },
            store=pstore,
            notifier=notifier,
            thread_store=tstore,
        )
        assert len(res_app_pub) == 1
        pub_prompt = pstore.get(res_app_pub[0]["prompt_id"])
        assert pub_prompt is not None and "Public README Polish" in pub_prompt.question

        # --- Part B (C7-C3): EventBus survives closed & closing foreign loops without dropping subscribers ---
        bus = EventBus()
        sync_seen: list[str] = []
        bus.add_handler(lambda ev: sync_seen.append(ev.type))

        foreign_loop = asyncio.new_event_loop()
        foreign_q: asyncio.Queue[Event] = asyncio.Queue()
        foreign_loop.close()

        class _ClosingLoop:
            def is_running(self) -> bool:
                return True

            def call_soon_threadsafe(self, *_a: Any, **_kw: Any) -> None:
                raise RuntimeError("Event loop is closed")

        closing_q: asyncio.Queue[Event] = asyncio.Queue()
        with bus._sub_lock:
            bus._subscribers.add(foreign_q)
            bus._queue_loops[id(foreign_q)] = foreign_loop
            bus._subscribers.add(closing_q)
            bus._queue_loops[id(closing_q)] = _ClosingLoop()  # type: ignore[assignment]

        healthy_got: list[Event] = []
        ready_ev = asyncio.Event()

        async def _consume_one() -> None:
            it = bus.subscribe()
            ready_ev.set()
            try:
                healthy_got.append(await it.__anext__())
            finally:
                await it.aclose()

        consumer_task = asyncio.create_task(_consume_one())
        await ready_ev.wait()
        await bus.publish("c7.wire.bus_ok", {"v": 1})
        await asyncio.wait_for(consumer_task, timeout=2.0)
        assert [e.type for e in healthy_got] == ["c7.wire.bus_ok"]
        assert "c7.wire.bus_ok" in sync_seen
        assert foreign_q.empty()
        assert closing_q.empty()

        # --- Part C (C7-A1): plan_is_local_only & weekly memory-review-weekly lock ---
        assert (
            plan_is_local_only(
                platform.engine,
                {"hits": [{"kind": "chat", "ref": "thr_c7_wire_lo", "thread_id": "thr_c7_wire_lo"}]},
            )
            is True
        )
        assert (
            plan_is_local_only(
                platform.engine,
                {"hits": [{"kind": "session", "ref": "ses_c7_wire_lo", "thread_id": ""}]},
            )
            is True
        )
        # Unknown hit kind fails closed even with a public non-empty thread_id.
        assert (
            plan_is_local_only(
                platform.engine,
                {"hits": [{"kind": "mystery_kind", "ref": "r1", "thread_id": "thr_c7_wire_pub"}]},
            )
            is True
        )
        # Anti-vacuity: public chat only -> False.
        assert (
            plan_is_local_only(
                platform.engine,
                {"hits": [{"kind": "chat", "ref": "thr_c7_wire_pub", "thread_id": "thr_c7_wire_pub"}]},
            )
            is False
        )

        # Real platform weekly review schedule: indexing thr_c7_wire_lo locks the weekly
        # memory-review-weekly dispatch to options={"local_only": True}!
        search_index(platform.engine).backfill(force=True)
        captured_review: list[dict[str, Any]] = []

        async def _spy_create_session(task: str, *args: Any, **kwargs: Any) -> Any:
            captured_review.append({"task": task, "options": dict(kwargs.get("options") or {})})
            raise RuntimeError("sentinel-stop-after-capture")

        monkeypatch.setattr(platform.orchestrator, "create_session", _spy_create_session)
        weekly_sched = ScheduledTaskRecord(
            name=MEMORY_REVIEW_SCHEDULE["name"],
            kind="task",
            cron=MEMORY_REVIEW_SCHEDULE["cron"],
            payload_json=json.dumps(
                {"task": MEMORY_REVIEW_SCHEDULE["task"], "template_id": MEMORY_REVIEW_SCHEDULE["id"]}
            ),
        )
        await platform.scheduler.run_callback(weekly_sched)
        assert len(captured_review) == 1
        assert captured_review[0]["options"].get("local_only") is True
        assert "Confidential Client Tax Chat" in captured_review[0]["task"]

        # --- Part D (C7-B1): Zero HTTP_PROXY exfiltration across local clients ---
        dead_port = _unused_loopback_port()
        dead_base = f"http://127.0.0.1:{dead_port}"

        with _DummyProxy() as proxy:
            for env_k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                monkeypatch.setenv(env_k, proxy.url)
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")

            # Anti-vacuity: default httpx.get DOES hit our dummy proxy.
            canary = httpx.get(f"{dead_base}/canary", timeout=2.0)
            assert canary.status_code == 200 and proxy.requests
            proxy.requests.clear()

            fleet_probes._close_probe_http_client()
            with egress.local_only_scope(True):
                oa = OpenAIAdapter(
                    model="local-qwen",
                    api_key=_TOK_GW,
                    base_url=f"{dead_base}/v1/chat/completions",
                    provider_name="custom",
                )
                with pytest.raises(Exception):
                    await oa.complete(
                        system="sys",
                        messages=[LLMMessage(role="user", content="LOCAL-WIRE-OPENAI")],
                        tools=[],
                    )

                ol = OllamaAdapter(model="qwen3:8b", base_url=dead_base, provider_name="ollama")
                with pytest.raises(Exception):
                    await ol.complete(
                        system="sys",
                        messages=[LLMMessage(role="user", content="LOCAL-WIRE-OLLAMA")],
                        tools=[],
                    )

                af = anthropic_compat.AnthropicFleetAdapter(
                    node=FleetNode(
                        id="ant-wire",
                        base_url=dead_base,
                        protocol="anthropic",
                        routable=True,
                        default_model="claude-local",
                    ),
                    credential=lambda: _TOK_ANT,
                )
                with pytest.raises(Exception):
                    await af.complete(
                        system="sys",
                        messages=[LLMMessage(role="user", content="LOCAL-WIRE-FLEET")],
                        tools=[],
                    )

                with pytest.raises(Exception):
                    fleet_probes._get(
                        f"{dead_base}/v1/models",
                        headers={"Authorization": f"Bearer {_TOK_PROBE}"},
                    )

                async with peers_link._client() as c:
                    with pytest.raises(Exception):
                        await c.get(
                            f"{dead_base}/peer/status",
                            headers={"Authorization": f"Bearer {_TOK_PEER}"},
                        )

                async with model_relay._client() as c:
                    with pytest.raises(Exception):
                        await c.post(
                            f"{dead_base}/v1/chat/completions",
                            headers={"Authorization": f"Bearer {_TOK_RELAY}"},
                            json={"prompt": "LOCAL-WIRE-RELAY"},
                        )

                fake_d = SimpleNamespace(
                    _VOICE_MAX_BYTES=25 * 1024 * 1024,
                    _voice_backend=lambda: ("stt", f"{dead_base}/v1/audio/transcriptions", _TOK_VOICE),
                    platform=SimpleNamespace(
                        config=SimpleNamespace(voice_transcribe_model="whisper-local"),
                        providers=None,
                        fleet=None,
                    ),
                )
                with pytest.raises(Exception):
                    await voice_routes.transcribe_clip(
                        fake_d,
                        data=b"RIFF....WAVEfmt ",
                        mime="audio/wav",
                        local_only=True,
                    )

                opencode._passthrough_aliases(f"{dead_base}/v1")

                with pytest.raises(Exception):
                    discovery._get_json(
                        f"{dead_base}/v1/models",
                        {"Authorization": f"Bearer {_TOK_DISC}"},
                    )

                with pytest.raises(Exception):
                    core_http.get(f"{dead_base}/core-http", timeout=1.0, trust_env=False)

            assert proxy.requests == [], f"Local clients leaked through proxy: {proxy.requests}"
            fleet_probes._close_probe_http_client()

        # Verify OpenAIAdapter._loop_http_client splits cache entries by local_only_scope.
        pub_ad = OpenAIAdapter(
            model="gpt-4o-mini",
            api_key=_TOK_GW,
            base_url="https://api.openai.com/v1/chat/completions",
            provider_name="openai",
        )
        c_pub = pub_ad._loop_http_client()
        with egress.local_only_scope(True):
            c_loc = pub_ad._loop_http_client()
        assert c_pub is not c_loc
        assert c_pub._trust_env is True
        assert c_loc._trust_env is False
    finally:
        fleet_probes._close_probe_http_client()
        platform.outbound_webhooks.close()
        shutdown_event_batcher(platform.engine)
        platform.engine.dispose()


# =========================================================================== #
# 2. Cross-track Client Wall + Trust + Tools + Redaction + OpenAI Stream EOF
#    (C7-A2..A12 + C7-B4..B6)
# =========================================================================== #
@pytest.mark.asyncio
async def test_c7_wire_client_wall_trust_tools_redaction_and_openai_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    platform = build_platform(str(home))

    try:
        # --- Part A (C7-A3): run_data_script in CODE_DENY & synced with dashboard/lib/trustWords.ts ---
        assert "run_data_script" in trust.CODE_DENY
        assert "run_data_script" in trust.deny_names(tainted=False)
        assert trust.low_trust_overrides({}).get("run_data_script") == "deny"

        tw_src = _read_lf(DASHBOARD_DIR / "lib" / "trustWords.ts")
        m_fams = re.search(r"export const LOW_TRUST_FAMILIES\b[\s\S]*?=\s*\[([\s\S]*?)\n\];", tw_src)
        assert m_fams is not None, "LOW_TRUST_FAMILIES not found in trustWords.ts"
        ts_tools: set[str] = set()
        for m_arr in re.finditer(r"tools:\s*\[([^\]]*)\]", m_fams.group(1)):
            ts_tools.update(re.findall(r'"([a-z0-9_]+)"', m_arr.group(1)))
        assert "run_data_script" in ts_tools
        assert ts_tools == set(trust.LOW_TRUST_DENY | trust.CODE_DENY)

        # Live DataSandboxTool Client Wall: spanning workspace + deep provisional subtree refused;
        # clean client workspace allowed.
        docs = tmp_path / "Documents"
        hartleys = docs / "Clients" / "Hartleys"
        smith = docs / "Clients" / "Smith"
        hartleys.mkdir(parents=True)
        smith.mkdir(parents=True)
        (hartleys / "hart_k1.txt").write_text("Hartleys K-1 secret 987654\n", encoding="utf-8")
        (smith / "smith_notes.txt").write_text("Smith routine note 321\n", encoding="utf-8")
        (docs / "plain.txt").write_text("general 987654 line\n", encoding="utf-8")
        (hartleys / "k1_counts.txt").write_text("987654 a\n987654 b\n987654 c\n", encoding="utf-8")
        attr_lines = (
            ["Header: Client Hartleys Tax Summary"]
            + [f"row {i}" for i in range(2, 22)]
            + ["Total due: 554433"]
        )
        (docs / "summary.txt").write_text("\n".join(attr_lines) + "\n", encoding="utf-8")

        cmap = _make_client_map(
            [("cli_hart", "Hartleys", hartleys), ("cli_smith", "Smith", smith)]
        )
        monkeypatch.setattr(client_store, "load_map", lambda _e: cmap)

        ctx_docs = ToolContext(
            workspace=docs,
            session_id="chat",
            agent_run_id="run_c7_wire",
            turn_id="turn_c7_wire",
            thread_id="thr_c7_wire",
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
        )
        span_turn = wm_wall.turn_wall(platform.engine, str(docs), "check files")
        assert span_turn.spans is True

        sandbox_tool = DataSandboxTool()
        with wm_wall.turn_scope(span_turn):
            res_ds_block = await sandbox_tool.execute(
                {"code": "print((INPUT_DIR / 'Clients/Hartleys/hart_k1.txt').read_text())"},
                ctx_docs,
            )
            assert res_ds_block.ok is False
            assert "987654" not in (res_ds_block.output or "")

        ctx_smith = ToolContext(
            workspace=smith,
            session_id="chat",
            agent_run_id="run_c7_wire",
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
        )
        smith_turn = wm_wall.turn_wall(platform.engine, str(smith), "review smith notes")
        with wm_wall.turn_scope(smith_turn):
            res_ds_ok = await sandbox_tool.execute(
                {"code": "print((INPUT_DIR / 'smith_notes.txt').read_text(encoding='utf-8'))"},
                ctx_smith,
            )
            assert res_ds_ok.ok is True and "321" in (res_ds_ok.output or "")

        # Deep provisional client subtree (WorkPlain/2026/Clients/AcmeProv) refused by DataSandboxTool.
        work_plain = tmp_path / "WorkPlain"
        acme_prov = work_plain / "2026" / "Clients" / "AcmeProv"
        acme_prov.mkdir(parents=True)
        (acme_prov / "doc.txt").write_text("PROVISIONAL_WIRE_SECRET_12345\n", encoding="utf-8")
        empty_cmap = client_store.ClientMap(
            version=1, confirmed=(), waiting=(), names={}, waiting_names={}
        )
        with monkeypatch.context() as m:
            m.setattr(client_store, "load_map", lambda _e: empty_cmap)
            ctx_prov = ToolContext(
                workspace=work_plain,
                session_id="chat",
                agent_run_id="run_c7_wire_prov",
                config=platform.config,
                event_bus=platform.event_bus,
                engine=platform.engine,
            )
            plain_turn = wm_wall.turn_wall(platform.engine, str(work_plain), "analyze workplain")
            with wm_wall.turn_scope(plain_turn):
                res_prov = await sandbox_tool.execute(
                    {"code": "print((INPUT_DIR / '2026/Clients/AcmeProv/doc.txt').read_text())"},
                    ctx_prov,
                )
            assert res_prov.ok is False
            assert "PROVISIONAL_WIRE_SECRET_12345" not in (res_prov.output or "")

        # --- Part B (C7-A4): GrepTool count / full-file attribution / fs_read_ok wall ---
        with wm_wall.turn_scope(span_turn):
            r_cnt = await platform.registry.invoke(
                "grep",
                {"pattern": "987654", "output_mode": "count"},
                ctx_docs,
                platform.permissions,
            )
            assert r_cnt.ok is True
            assert r_cnt.data["matches"] == 1
            assert "4 matches" not in (r_cnt.output or "")
            assert "Hartleys" not in (r_cnt.output or "")

            r_v2 = await platform.registry.invoke(
                "grep",
                {"pattern": "554433", "case_insensitive": True},
                ctx_docs,
                platform.permissions,
            )
            assert r_v2.ok is True
            assert "554433" not in (r_v2.output or "")
            assert r_v2.data["matches"] == 0

            r_bnd = await platform.registry.invoke(
                "grep",
                {"pattern": "(55443)3"},
                ctx_docs,
                platform.permissions,
            )
            assert r_bnd.ok is True
            assert "554433" not in (r_bnd.output or "")
            assert r_bnd.data["matches"] == 0

        ssh_dir = docs / ".ssh"
        ssh_dir.mkdir()
        (ssh_dir / "id_rsa").write_text("SSH_WIRE_MARKER_CONTENT\n", encoding="utf-8")
        orig_fs_ok = fs_policy.fs_read_ok

        def _fake_fs_ok(p: Any) -> tuple[bool, str]:
            if ".ssh" in str(p):
                return False, "protected ssh directory is not readable"
            return orig_fs_ok(p)

        monkeypatch.setattr(fs_policy, "fs_read_ok", _fake_fs_ok)
        try:
            r_ls = await platform.registry.invoke(
                "list_files", {"path": ".ssh"}, ctx_docs, platform.permissions
            )
            r_gp = await platform.registry.invoke(
                "grep",
                {"pattern": "SSH_WIRE_MARKER_CONTENT", "path": ".ssh/id_rsa"},
                ctx_docs,
                platform.permissions,
            )
            r_gv2 = await platform.registry.invoke(
                "grep",
                {
                    "pattern": "SSH_WIRE_MARKER_CONTENT",
                    "path": ".ssh/id_rsa",
                    "case_insensitive": True,
                },
                ctx_docs,
                platform.permissions,
            )
            assert r_ls.ok is False and "id_rsa" not in (r_ls.output or "")
            assert r_gp.ok is False and "SSH_WIRE_MARKER_CONTENT" not in (r_gp.output or "")
            assert r_gv2.ok is False and "SSH_WIRE_MARKER_CONTENT" not in (r_gv2.output or "")
        finally:
            monkeypatch.setattr(fs_policy, "fs_read_ok", orig_fs_ok)

        # --- Part C (C7-A11): MemoryProposalStore Undo-before-write & secret masking ---
        notes_dir = tmp_path / "brain_notes"
        notes_dir.mkdir()
        ltm = LongTermMemory()
        conn = MarkdownDirConnector(notes_dir)
        conn.name = "brain"
        ltm.register(conn)
        prop_store = MemoryProposalStore(platform.engine, ltm=ltm, home=home)

        secret_tok = _fake_secret_token()
        tax_note = notes_dir / "tax.md"
        tax_note.write_text("Original tax note\n", encoding="utf-8")
        p_sec = prop_store.create(
            kind="stale",
            base="brain",
            refs=["tax.md"],
            rationale=f"Drop exposed key {secret_tok}",
            payload={"survivor_ref": "tax.md", "text": f"Updated note with {secret_tok}"},
        )
        assert p_sec is not None
        assert secret_tok not in (p_sec.rationale or "")
        assert secret_tok not in (p_sec.payload_json or "")
        _rec_s, res_s = prop_store.approve(p_sec.id)
        assert res_s.ok is True
        disk_body = tax_note.read_text(encoding="utf-8")
        assert secret_tok not in disk_body and "Updated note with" in disk_body

        # Undo-before-write: failed _journal leaves file untouched & proposal pending.
        undo_note = notes_dir / "undo_guard.md"
        undo_note.write_text("Original v1\n", encoding="utf-8")
        p_jfail = prop_store.create(
            kind="stale",
            base="brain",
            refs=["undo_guard.md"],
            payload={"survivor_ref": "undo_guard.md", "text": "Must not overwrite"},
        )
        assert p_jfail is not None
        with monkeypatch.context() as m:
            m.setattr(prop_store, "_journal", lambda **_kw: "")
            rec_jf, res_jf = prop_store.approve(p_jfail.id)
            assert res_jf.ok is False
            assert rec_jf.status == "pending"
            assert undo_note.read_text(encoding="utf-8") == "Original v1\n"

        # Concurrent double-apply lock: two threads racing on approve() enter _apply_inner ONCE.
        race_note = notes_dir / "wire_race.md"
        race_note.write_text("Before race\n", encoding="utf-8")
        p_race = prop_store.create(
            kind="stale",
            base="brain",
            refs=["wire_race.md"],
            payload={"survivor_ref": "wire_race.md", "text": "After race"},
        )
        assert p_race is not None
        apply_entries = 0
        entered_apply = threading.Event()
        release_apply = threading.Event()
        orig_apply_inner = prop_store._apply_inner

        def _slowed_apply_inner(**kw: Any) -> Any:
            nonlocal apply_entries
            apply_entries += 1
            entered_apply.set()
            release_apply.wait(timeout=5.0)
            return orig_apply_inner(**kw)

        race_outcomes: list[tuple[str, Any]] = []
        with monkeypatch.context() as m:
            m.setattr(prop_store, "_apply_inner", _slowed_apply_inner)

            def _worker_first() -> None:
                try:
                    rec_r, res_r = prop_store.approve(p_race.id)
                    race_outcomes.append(("ok", (rec_r.status, res_r.ok)))
                except Exception as exc:  # noqa: BLE001
                    race_outcomes.append(("err", str(exc)))

            def _worker_second() -> None:
                assert entered_apply.wait(timeout=5.0)
                try:
                    rec_r, res_r = prop_store.approve(p_race.id)
                    race_outcomes.append(("ok", (rec_r.status, res_r.ok)))
                except Exception as exc:  # noqa: BLE001
                    race_outcomes.append(("err", str(exc)))
                finally:
                    release_apply.set()

            t1 = threading.Thread(target=_worker_first)
            t2 = threading.Thread(target=_worker_second)
            t1.start()
            t2.start()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)

        assert apply_entries == 1, f"expected single apply, got {apply_entries}"
        ok_items = [o for o in race_outcomes if o[0] == "ok"]
        err_items = [o for o in race_outcomes if o[0] == "err"]
        assert len(ok_items) == 1 and ok_items[0][1] == ("approved", True)
        assert len(err_items) == 1 and "already" in err_items[0][1]

        # --- Part D (C7-B5): .xlsx formula string literal redaction preserving =SUM(C1:C100) ---
        xlsx_src = tmp_path / "wire_formula.xlsx"
        xlsx_dst = tmp_path / "wire_formula.redacted.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "Invoice 100"
        ws["A2"] = '="SSN: 123-45-6789"'
        ws["A3"] = '=HYPERLINK("mailto:alice@example.com","Email Alice")'
        ws["B1"] = "=SUM(C1:C100)"
        ws["B2"] = "=A1+100"
        ws["B3"] = '=IF(A1=100,"Invoice 100","other")'
        ws["B4"] = "=MAX(C1:C10)"
        wb.save(str(xlsx_src))
        _inject_cached_formula_value(xlsx_src, "A2", "SSN: 123-45-6789")

        x_counts, _x_note = redact_file(
            xlsx_src,
            xlsx_dst,
            style="black",
            only_terms=["100", "Max", "123-45-6789", "alice@example.com"],
        )
        assert sum(x_counts.values()) >= 3
        with zipfile.ZipFile(xlsx_dst) as zf:
            all_xml = "\n".join(
                zf.read(i).decode("utf-8", errors="ignore") for i in zf.infolist()
            ).lower()
        assert "123-45-6789" not in all_xml
        assert "alice@example.com" not in all_xml

        out_ws = openpyxl.load_workbook(str(xlsx_dst)).active
        assert out_ws["B1"].value == "=SUM(C1:C100)"
        assert out_ws["B2"].value == "=A1+100"
        assert out_ws["B3"].value == '=IF(A1=100,"Invoice ███","other")'
        assert out_ws["B4"].value == "=MAX(C1:C10)"

        surv_xlsx = tmp_path / "wire_surv.xlsx"
        surv_xlsx.write_bytes(xlsx_src.read_bytes())
        with pytest.raises(ValueError, match="still in the copy"):
            _check_xlsx_output(surv_xlsx, {}, ["123-45-6789"])
        assert not surv_xlsx.exists()

        # --- Part E (C7-B6): PDF XMP attribute + /Info + /URI discovery & redaction ---
        pdf_src = tmp_path / "wire_xmp_meta.pdf"
        pdf_dst = tmp_path / "wire_xmp_meta.redacted.pdf"
        pdf_obj = pikepdf.Pdf.new()
        pg = pdf_obj.add_blank_page(page_size=(612, 792))
        fnt = pdf_obj.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
                Encoding=pikepdf.Name("/WinAnsiEncoding"),
            )
        )
        pg["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=fnt))
        pg.Contents = pdf_obj.make_stream(
            b"BT /F1 12 Tf 72 720 Td (Quarterly Financial Summary Q4 2026) Tj ET"
        )
        pg["/Annots"] = pikepdf.Array(
            [
                pdf_obj.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name("/Annot"),
                        Subtype=pikepdf.Name("/Link"),
                        Rect=pikepdf.Array([72, 700, 200, 715]),
                        A=pikepdf.Dictionary(
                            S=pikepdf.Name("/URI"),
                            URI=pikepdf.String("mailto:uri-user@example.com"),
                        ),
                    )
                )
            ]
        )
        pdf_obj.trailer["/Info"] = pdf_obj.make_indirect(
            pikepdf.Dictionary(Subject=pikepdf.String("Info SSN 123-45-6789"))
        )
        xmp_bytes = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            b'<rdf:Description xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
            b'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            b'pdf:Keywords="XMPAttr carol-attr@example.com">'
            b"<dc:description>Taxpayer ITIN 987-65-4321</dc:description>"
            b"</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
        )
        ms = pikepdf.Stream(pdf_obj, xmp_bytes)
        ms["/Type"] = pikepdf.Name("/Metadata")
        ms["/Subtype"] = pikepdf.Name("/XML")
        pdf_obj.Root["/Metadata"] = pdf_obj.make_indirect(ms)
        pdf_obj.save(str(pdf_src))

        found_pdf = {f["value"] for f in scan_document(pdf_src)}
        assert {
            "123-45-6789",
            "987-65-4321",
            "uri-user@example.com",
            "carol-attr@example.com",
        } <= found_pdf, found_pdf

        p_counts, p_note = redact_file(pdf_src, pdf_dst, style="black")
        assert sum(p_counts.values()) >= 4 and "nothing was found" not in p_note.lower()
        with pikepdf.Pdf.open(str(pdf_dst)) as out_pdf:
            hay = "\n".join(pdf_redact._every_string_in(out_pdf)).lower()
            for tok in ("123-45-6789", "987-65-4321", "uri-user@example.com", "carol-attr@example.com"):
                assert tok not in hay, f"{tok} survived PDF redaction"
            assert "/Metadata" not in out_pdf.Root

        # Anti-vacuity: image-only PDF with /Info metadata is STILL refused.
        blank_pdf_path = tmp_path / "wire_blank.pdf"
        blank_pdf = pikepdf.Pdf.new()
        blank_pdf.add_blank_page(page_size=(612, 792))
        blank_pdf.trailer["/Info"] = blank_pdf.make_indirect(
            pikepdf.Dictionary(Subject=pikepdf.String("SSN 123-45-6789"))
        )
        blank_pdf.save(str(blank_pdf_path))
        with pytest.raises(ValueError, match="NO TEXT LAYER"):
            scan_document(blank_pdf_path)

        # --- Part F (C7-B4): OpenAI premature EOF {   } refusal vs clean full tool call ---
        ad = OpenAIAdapter(
            model="m",
            api_key=_TOK_GW,
            base_url="http://127.0.0.1:9999/v1/chat/completions",
            provider_name="custom",
        )
        for bad_args in ("", "{}", "{   }", "{not valid json}"):
            eof_chunks = [
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_eof",
                                        "type": "function",
                                        "function": {"name": "delete_file", "arguments": bad_args},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            ]
            with pytest.raises(httpx.RemoteProtocolError):
                _ = [f async for f in ad._consume_chat_stream(_SSELines(eof_chunks))]

        # Clean full non-empty tool call without finish_reason still arrives unchanged.
        full_no_finish = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_full",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": '{"path":"notes.txt"}',
                                    },
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            }
        ]
        frames_full = [f async for f in ad._consume_chat_stream(_SSELines(full_no_finish))]
        assert frames_full[-1]["response"].tool_calls[0].name == "read_file"
        assert frames_full[-1]["response"].tool_calls[0].arguments == {"path": "notes.txt"}

        # Clean terminated 0-arg tool call with finish_reason="tool_calls" succeeds.
        zero_arg_ok = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_zero",
                                    "type": "function",
                                    "function": {"name": "list_files", "arguments": "{}"},
                                }
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ]
        frames_zero = [f async for f in ad._consume_chat_stream(_SSELines(zero_arg_ok))]
        assert frames_zero[-1]["response"].tool_calls[0].name == "list_files"
        assert frames_zero[-1]["response"].tool_calls[0].arguments == {}
    finally:
        platform.outbound_webhooks.close()
        shutdown_event_batcher(platform.engine)
        platform.engine.dispose()


# =========================================================================== #
# 3. Cross-track Runtime, Desktop, Dashboard & Chrome Add-on Contracts
#    (C7-C2, C7-C7, C7-C10, C7-C11, C7-C12, C7-D1..D14)
# =========================================================================== #
def _extract_events_ws_handler(bus: EventBus) -> Any:
    app = FastAPI()
    platform = SimpleNamespace(event_bus=bus, engine=None, config=SimpleNamespace(home=Path(".")))
    d = SimpleNamespace(platform=platform, loop_health={})
    system_routes.register(app, d)
    for route in app.routes:
        if getattr(route, "path", None) == "/events":
            return route.endpoint
    raise AssertionError("/events WebSocket route not registered")


class _FakeEventsWS:
    def __init__(
        self,
        *,
        recv_queue: asyncio.Queue[Any],
        accepted_ev: asyncio.Event,
        send_hang: bool = False,
    ) -> None:
        self.headers: dict[str, str] = {}
        self.query_params: dict[str, str] = {}
        self._recv_queue = recv_queue
        self._accepted_ev = accepted_ev
        self._send_hang = send_hang
        self.closed = False
        self.sent: list[str] = []

    async def accept(self) -> None:
        self._accepted_ev.set()

    async def receive(self) -> Any:
        item = await self._recv_queue.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def send_text(self, text: str) -> None:
        if self._send_hang:
            # Park indefinitely without using sleep() until wait_for cancels it.
            await asyncio.Event().wait()
        self.sent.append(text)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_c7_wire_config_writer_events_ws_phonedoor_desktop_dashboard_addon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # --- Part A (C7-C2): ConfigWriter rollback on persist failure (mock & real corrupt TOML) ---
    w_home = tmp_path / "writer_home"
    w_home.mkdir()
    cfg = Config(home=w_home, project_root=w_home)
    cfg.default_model = "claude-opus-4-8"
    cfg.mcp_auto_approve = True
    cfg.mcp_servers = [{"name": "alpha", "enabled": True, "auto_approve": True}]
    cfg.computer_use = {"enabled": False}
    cfg.permissions = {"run_command": "ask"}
    cfg.iron_proxy_enabled = False
    cfg.sandbox = {"filesystem": "workspace_only", "internet": "ask"}

    w_engine = make_engine(w_home / "writer.db")
    init_db(w_engine)
    try:
        perms_engine = SimpleNamespace(_base={"run_command": "ask"})
        cu_svc = SimpleNamespace(policy=SimpleNamespace(enabled=False))

        class _MutatingFailingProxy:
            def set_enabled(self, on: bool) -> None:
                cfg.iron_proxy_enabled = on
                raise ConfigUnreadableError("corrupt proxy config")

            def start(self) -> None:
                raise AssertionError("start must not run after failed set_enabled")

            def stop(self) -> None:
                raise AssertionError("stop must not run after failed set_enabled")

        w_platform = SimpleNamespace(
            config=cfg,
            engine=w_engine,
            permissions=perms_engine,
            computeruse=cu_svc,
            iron_proxy=_MutatingFailingProxy(),
            event_bus=EventBus(),
            providers=SimpleNamespace(_factories={}),
            undo_journal=None,
        )
        writer = ConfigWriter(SimpleNamespace(platform=w_platform, loop_health={}, _live_rearm={}))

        # Corrupt config.toml on disk (real persist_config_values, no mock!)
        (w_home / "config.toml").write_text("default_model = [broken\n", encoding="utf-8")
        with pytest.raises(ConfigUnreadableError):
            writer.apply({"default_model": "gpt-5-unsaved"}, actor="user", journal=False)
        assert cfg.default_model == "claude-opus-4-8"

        with pytest.raises(ConfigUnreadableError):
            writer.apply(
                {"sandbox.filesystem": "allow", "permissions.run_command": "deny"},
                actor="user",
                journal=False,
            )
        assert cfg.sandbox == {"filesystem": "workspace_only", "internet": "ask"}
        assert cfg.permissions == {"run_command": "ask"}
        assert perms_engine._base == {"run_command": "ask"}

        with pytest.raises(ConfigUnreadableError):
            writer.apply({"mcp_auto_approve": False}, actor="user", journal=False)
        assert cfg.mcp_auto_approve is True
        assert cfg.mcp_servers[0].get("auto_approve") is True

        with pytest.raises(ConfigUnreadableError):
            writer.apply({"agent_browser_enabled": True}, actor="user", journal=False)
        assert cfg.computer_use == {"enabled": False}
        assert cu_svc.policy.enabled is False

        with pytest.raises(ConfigUnreadableError):
            writer.apply({"iron_proxy_enabled": True}, actor="user", journal=False)
        assert cfg.iron_proxy_enabled is False
    finally:
        shutdown_event_batcher(w_engine)
        w_engine.dispose()

    # --- Part B (C7-C11): /events WS cancel-safe teardown + bounded send timeout ---
    monkeypatch.setattr(system_routes, "_ws_token_ok", lambda _ws: True)

    # (b1) Direct handler disconnect: awaits cancelled tasks before it.aclose() with 0 errors.
    bus_disc = EventBus()
    aclose_errors: list[BaseException] = []
    aclose_called = False
    subscribed_ev = asyncio.Event()
    real_sub = bus_disc.subscribe

    class _SpyGen:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            subscribed_ev.set()
            return await self._inner.__anext__()

        async def aclose(self) -> None:
            nonlocal aclose_called
            aclose_called = True
            try:
                await self._inner.aclose()
            except BaseException as exc:  # noqa: BLE001
                aclose_errors.append(exc)
                raise

    monkeypatch.setattr(bus_disc, "subscribe", lambda: _SpyGen(real_sub()))
    handler_disc = _extract_events_ws_handler(bus_disc)
    recv_q: asyncio.Queue[Any] = asyncio.Queue()
    acc_ev = asyncio.Event()
    ws_disc = _FakeEventsWS(recv_queue=recv_q, accepted_ev=acc_ev)
    t_disc = asyncio.create_task(handler_disc(ws_disc))
    await asyncio.wait_for(subscribed_ev.wait(), timeout=2.0)
    assert len(bus_disc._subscribers) == 1
    await recv_q.put(WebSocketDisconnect(code=1000))
    await asyncio.wait_for(t_disc, timeout=2.0)
    assert aclose_called is True
    assert aclose_errors == []
    assert len(bus_disc._subscribers) == 0
    assert ws_disc.closed is True

    # (b2) Hanging ws.send_text times out on _EVENTS_SEND_TIMEOUT_S & unsubscribes.
    # Scope timeout override tightly so it NEVER leaks into (b3) live TestClient cycles.
    orig_events_timeout = system_routes._EVENTS_SEND_TIMEOUT_S
    with monkeypatch.context() as m:
        m.setattr(system_routes, "_EVENTS_SEND_TIMEOUT_S", 0.05)
        bus_hang = EventBus()
        hang_sub_ev = asyncio.Event()
        real_hang_sub = bus_hang.subscribe

        class _ReadyGen:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def __aiter__(self) -> Any:
                return self

            async def __anext__(self) -> Any:
                hang_sub_ev.set()
                return await self._inner.__anext__()

            async def aclose(self) -> None:
                await self._inner.aclose()

        m.setattr(bus_hang, "subscribe", lambda: _ReadyGen(real_hang_sub()))
        handler_hang = _extract_events_ws_handler(bus_hang)
        ws_hang = _FakeEventsWS(
            recv_queue=asyncio.Queue(), accepted_ev=asyncio.Event(), send_hang=True
        )
        t_hang = asyncio.create_task(handler_hang(ws_hang))
        await asyncio.wait_for(hang_sub_ev.wait(), timeout=2.0)
        assert len(bus_hang._subscribers) == 1
        await bus_hang.publish("c7.wire.stalled", {"x": 1})
        await asyncio.wait_for(t_hang, timeout=2.0)
        assert len(bus_hang._subscribers) == 0
        assert ws_hang.closed is True
    assert system_routes._EVENTS_SEND_TIMEOUT_S == orig_events_timeout

    # (b3) Real FastAPI/Starlette TestClient `/events` multi-cycle teardown leaves 0 subscribers.
    ev_app_home = tmp_path / "events_app_home"
    ev_app_home.mkdir(parents=True, exist_ok=True)
    with monkeypatch.context() as m:
        m.setenv("IRONJARVIS_HOME", str(ev_app_home))
        ev_app = create_app(str(ev_app_home))
        ev_platform = ev_app.state.platform
        try:
            async def _wait_for_sub() -> None:
                loop = asyncio.get_running_loop()
                for _ in range(200):
                    if len(ev_platform.event_bus._subscribers) == 1:
                        return
                    fut: asyncio.Future[None] = loop.create_future()
                    loop.call_soon(fut.set_result, None)
                    await fut
                assert len(ev_platform.event_bus._subscribers) == 1

            with TestClient(ev_app) as client:
                for i in range(15):
                    with client.websocket_connect("/events") as ws:
                        client.portal.call(_wait_for_sub)
                        client.portal.call(ev_platform.event_bus.publish, "c7.wire.tc", {"i": i})
                        frame = None
                        for _ in range(20):
                            msg = ws.receive_json()
                            if msg.get("type") == "c7.wire.tc":
                                frame = msg
                                break
                        assert frame is not None
                        assert frame["payload"]["i"] == i
                assert len(ev_platform.event_bus._subscribers) == 0
        finally:
            ev_platform.outbound_webhooks.close()
            shutdown_event_batcher(ev_platform.engine)
            ev_platform.engine.dispose()

    # --- Part C (C7-C10): PhoneDoor WS /pair closes with 1008 & zero http.response.* frames ---
    p_home = tmp_path / "phone_home"
    p_home.mkdir()
    p_engine = make_engine(p_home / "phone.db")
    init_db(p_engine)
    try:
        p_platform = SimpleNamespace(
            config=Config(home=p_home, project_root=p_home),
            engine=p_engine,
            event_bus=EventBus(),
        )
        door = PhoneDoor(p_platform, FastAPI())

        async def _call_door(scope: dict[str, Any]) -> list[dict[str, Any]]:
            sent: list[dict[str, Any]] = []

            async def _recv() -> dict[str, Any]:
                return (
                    {"type": "websocket.connect"}
                    if scope["type"] == "websocket"
                    else {"type": "http.request", "body": b""}
                )

            async def _send(msg: dict[str, Any]) -> None:
                sent.append(msg)

            await door(scope, _recv, _send)
            return sent

        ws_msgs = await _call_door(
            {
                "type": "websocket",
                "path": "/pair",
                "query_string": b"",
                "headers": [(b"host", b"100.64.0.2:8790")],
                "client": ("100.64.0.1", 54321),
                "server": ("100.64.0.2", 8790),
            }
        )
        assert ws_msgs == [{"type": "websocket.close", "code": 1008}]
        assert not any(m.get("type", "").startswith("http.response.") for m in ws_msgs)

        http_msgs = await _call_door(
            {
                "type": "http",
                "method": "GET",
                "path": "/pair",
                "query_string": b"",
                "headers": [(b"host", b"100.64.0.2:8790")],
                "client": ("100.64.0.1", 54321),
                "server": ("100.64.0.2", 8790),
            }
        )
        assert http_msgs[0]["type"] == "http.response.start"
        assert http_msgs[0]["status"] == 200
    finally:
        shutdown_event_batcher(p_engine)
        p_engine.dispose()

    # --- Part D (C7-C7 + C7-C12): desktop/main.js syntax, shouldInjectAuth & quitCodeHost ordering ---
    main_src = _read_lf(MAIN_JS)
    # quitCodeHost runs BEFORE shutdown() in the quit handler and BEFORE quitAndInstall() in update flow.
    m_quit = re.search(
        r"requestDaemonShutdown\(5000\)\.finally\([\s\S]*?quitCodeHost\(codeHostHome\(\), 2500\)[\s\S]*?\.finally\(\(\)\s*=>\s*\{\s*shutdown\(\);",
        main_src,
    )
    assert m_quit is not None, "quitCodeHost must complete before shutdown() on quit"
    pos_upd_qch = main_src.index("await quitCodeHost(codeHostHome(), 4000);")
    pos_upd_qai = main_src.index("_autoUpdater.quitAndInstall(false, true);", pos_upd_qch)
    assert pos_upd_qch < pos_upd_qai
    assert "timeout: 15000" in main_src

    if shutil.which("node"):
        chk = subprocess.run(
            ["node", "--check", str(MAIN_JS)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert chk.returncode == 0, f"node --check desktop/main.js failed: {chk.stderr}"

        auth_cases = {
            "srcdoc_ref": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "about:srcdoc",
            },
            "data_ref": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "data:text/html,<script>1</script>",
            },
            "blob_ref": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "blob:http://127.0.0.1:8788/1234",
            },
            "file_ref": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "file:///C:/Users/evil.html",
            },
            "js_ref": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "javascript:void(0)",
            },
            "blank_dash_ref": {
                "url": "http://127.0.0.1:8787/documents/file?path=a.pdf",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "about:blank",
            },
            "genuine_dash": {
                "url": "http://127.0.0.1:8787/health",
                "requestHeaders": {},
                "referrer": "http://127.0.0.1:8788/",
                "frameUrl": "http://127.0.0.1:8788/chat",
            },
        }
        node_script = "\n".join(
            [
                'const DASH = new Set(["http://localhost:8788", "http://127.0.0.1:8788"]);',
                _lift_js("function shouldInjectAuth("),
                f"const cases = {json.dumps(auth_cases)};",
                "const out = {};",
                "for (const k of Object.keys(cases)) out[k] = shouldInjectAuth(cases[k], DASH, 8787);",
                "console.log(JSON.stringify(out));",
            ]
        )
        verdicts = _run_node(node_script, tmp_path, "c7_wire_should_inject_auth")
        for k, v in verdicts.items():
            assert v is (k in {"blank_dash_ref", "genuine_dash"}), f"{k}: got {v}"

    # --- Part E (C7-D1..D14): dashboard/lib/api.ts untouched & useChatStream.ts export surface ---
    api_ts = _read_lf(DASHBOARD_DIR / "lib" / "api.ts")
    for req_export in (
        "export const API_BASE",
        "export function ijToken(): string",
        "export function setIjToken(",
        "export class ApiError extends Error",
        "export function flattenDetail(",
        "export function phoneSignedOut(",
        'export const PHONE_REFUSED_WORDS = "Open this on your PC."',
        "export async function api<T>(",
        "export const get =",
        "export const post =",
        "export const patch =",
        "export const del =",
    ):
        assert req_export in api_ts, f"dashboard/lib/api.ts missing {req_export!r}"

    ucs_ts = _read_lf(DASHBOARD_DIR / "lib" / "useChatStream.ts")
    for exp in (
        'export type { McpAsk, McpProgress, ResourceReceipt } from "./mcpInteract";',
        "export type SSEEvent =",
        "export interface ToolCard {",
        "export interface TurnStep {",
        "export interface TurnTiming {",
        "export interface PriorToolResult {",
        "export const PRIOR_TOOL_RESULTS_MAX = 12;",
        "export const PRIOR_TOOL_RESULTS_CHARS = 12_000;",
        "export const PRIOR_ARGS_SUMMARY_MAX = 200;",
        "export const PRIOR_OUTPUT_HEAD_MAX = 1_500;",
        "export function stepsFromTools(",
        "export interface ChatStreamResult {",
        "export interface ContextUsage {",
        "export type PrepStep =",
        "export function decodePriorToolResults(",
        "export function sseEventFrom(",
        "export function decodeSSE(",
        "export const STREAM_STALL_MS = 60_000;",
        "export const STREAM_PREP_MS = 10 * 60_000;",
        "export function stallDetail(",
        "export function prepDetail(",
        "export interface StreamWatch {",
        "export async function* streamSSE(",
        "export function upsertTool(",
        "export class StreamError extends ApiError {",
        "export interface PendingApproval {",
        "export interface TextStore {",
        "export interface ValueStore<T> {",
        "export interface LiveFinish {",
        "export interface UseChatStreamOptions {",
        "export interface StreamSeed {",
        "export function useLiveText(",
        'export { useLiveThinking } from "./liveThinking";',
        "export interface UseChatStream {",
        "export interface RunOptions {",
        'export type TurnPhase = "preparing" | "working";',
        "export function useChatStream(",
    ):
        assert exp in ucs_ts, f"dashboard/lib/useChatStream.ts missing export {exp!r}"

    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        has_origin = subprocess.run(
            ["git", "rev-parse", "--verify", "origin/master"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if (
            br.returncode == 0
            and br.stdout.strip().startswith("feat/c7-")
            and has_origin.returncode == 0
        ):
            for untouched_path in ("dashboard/lib/api.ts", "dashboard/lib/useChatStream.ts"):
                diff_chk = subprocess.run(
                    ["git", "diff", "--name-only", "origin/master..HEAD", "--", untouched_path],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert diff_chk.returncode == 0
                assert diff_chk.stdout.strip() == "", (
                    f"{untouched_path} must remain untouched in Cycle 7: {diff_chk.stdout}"
                )

    # --- Part F: Chrome add-on git hygiene & dist/ integrity ---
    # IMPORTANT: NEVER assert `not (ADDON_DIR / "node_modules").exists()` because
    # `release.yml` installs `extensions/chrome/node_modules` before running pytest.
    addon_gitignore_lines = {
        ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()
    }
    assert "node_modules/" in addon_gitignore_lines
    assert "dist/" in addon_gitignore_lines
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        tracked_addon = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert tracked_addon.returncode == 0
        assert tracked_addon.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be committed: {tracked_addon.stdout}"
        )

    manifest = json.loads(_read_lf(ADDON_DIR / "manifest.json"))
    named_files: list[str] = [
        manifest["background"]["service_worker"],
        manifest["side_panel"]["default_path"],
        "dist/managed-content.js",
    ]
    for icon_file in (manifest.get("icons") or {}).values():
        named_files.append(icon_file)
    tabs_src = _read_lf(ADDON_DIR / "src" / "background" / "tabs.ts")
    hostperms_src = _read_lf(ADDON_DIR / "src" / "background" / "hostperms.ts")
    for pat, src_text in (
        (r'CONTENT_SCRIPT_FILE = "([^"]+)"', tabs_src),
        (r'SETUP_PAGE = "([^"]+)"', hostperms_src),
        (r'MIC_PAGE = "([^"]+)"', hostperms_src),
    ):
        m = re.search(pat, src_text)
        assert m is not None
        named_files.append(m.group(1))
    for f in list(named_files):
        if f.endswith(".html"):
            named_files.append(f[:-5] + ".js")

    if (ADDON_DIR / "dist").is_dir():
        unique_named = sorted(set(named_files))
        assert len(unique_named) == 13
        for rel_f in unique_named:
            full = ADDON_DIR / rel_f
            assert full.is_file() and full.stat().st_size > 0, f"missing/empty add-on file: {rel_f}"
