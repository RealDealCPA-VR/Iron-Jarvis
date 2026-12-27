"""Stage 2 cross-track wire integration tests (`feat/c6-v1812`).

Verifies all Cycle 6 cross-track hardening contracts end-to-end across merged
Track 6A (`feat/c6-ext`, C6-A1..A14), Track 6B (`feat/c6-models`, C6-B1..B14),
Track 6C (`feat/c6-devices`, C6-C1..C9), and Track 6D (`feat/c6-ux`, C6-D1..D12):

1. Cross-track Local-only & Client Wall invariants:
   - `ToolRegistry` read-cache keying under Client Wall + thread/turn scope (C6-A1):
     same thread + same TurnWall hits cache; different thread, later non-naming turn,
     fail-closed `TurnWall(ok=False)`, and unreadable client map never hit cache.
   - `MemoryRecord.local_only` + `build:<tid>~try1` blocking across `memory/origin.py`
     and `/mcp` (`mcpserver._memory_row_allowed`) (C6-A6), including live
     `MemoryLayers.write` stamping and legacy migrated `local_only=None` rows.
   - `told_lessons` parity across `LearningEngine.apply_to_prompt`,
     `RecallLessonsTool`, and `told_lessons` (C6-A5).
   - Local-only workflow/goal schedules (without `payload.local_only`) + `WaitKeeper`
     scoped checks (C6-B2, C6-B3) + embedder/voice loopback alias normalization
     (`127.0.0.1` / `[::1]` vs `localhost`, `:80` vs default) + non-routable fleet
     proxy refusal on the real platform (C6-B6, C6-B14).
2. Cross-track runtime, DB, and device invariants:
   - `POST /diagnostics/repair` `db_vacuum` pool isolation restoration & invalidation
     under lock failure preserving ACID rollback semantics (C6-C1).
   - `EventBus` / `_EventWriteBatcher` 150ms `BEGIN IMMEDIATE` timer backoff +
     SQLite trace proving `PRAGMA busy_timeout` restoration + retry-after-claim
     release (`_external_in_flight == 0`) preventing AB-BA deadlock (C6-C3).
   - `PhoneDoor` canonical path gate blocking raw, dot-segment, percent-encoded,
     double-slash, and backslash traversal with HTTP 400 and 0 upstream hits (C6-C6).
   - `remove_kit` on an enabled kit immediately unregistering its `ScriptTool`
     (and `restore_kit` restoring it) (C6-A10).
3. Cross-track document, desktop, dashboard, and Chrome add-on invariants:
   - `.xlsx` confirmed-mode redaction (renamed tabs, cross-sheet formulas,
     `hyperlink.location`/`display`, comments, properties, fail-closed read-back)
     and `.pdf` confirmed-mode redaction (body/kerning `TJ`, `/Info`, `/URI`,
     `/AcroForm`, fail-closed `_verify`) (C6-B5).
   - PDF AcroForm Client Wall check in `RedactScanTool` and `RedactPiiTool`,
     preserving honest refusal on password-protected PDFs (C6-A14).
   - `dashboard/lib/api.ts` contract untouched, `dashboard/lib/useChatStream.ts`
     export surface preserved, `desktop/main.js` syntax + C6-C5/C6-C7 guards valid,
     and Chrome add-on `dist/` integrity + git hygiene (`node_modules/` & `dist/`
     ignored and untracked).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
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
import pytest
from fastapi.testclient import TestClient
from openpyxl.comments import Comment
from openpyxl.worksheet.hyperlink import Hyperlink
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.exc import OperationalError as SAOperationalError
from sqlmodel import select

import iron_jarvis.core.db as db_mod
from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.comm.channels import DesktopChannel, TelegramChannel
from iron_jarvis.comm.notifier import Notifier
from iron_jarvis.core.db import (
    _EVENT_BATCHER_ATTR,
    _TIMER_BUSY_TIMEOUT_MS,
    flush_events,
    init_db,
    make_engine,
    persist_event,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import Event, EventBus, EventType
from iron_jarvis.core.models import (
    ChatThreadRecord,
    EventRecord,
    Session as IJSession,
    SessionStatus,
)
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.documents import pdf_redact
from iron_jarvis.documents import redact as redact_mod
from iron_jarvis.documents.redact import redact_file
from iron_jarvis.documents.tools import RedactPiiTool, RedactScanTool
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.fleet.upstreams import RouteTable, Upstream
from iron_jarvis.kits import lifecycle as kit_lifecycle
from iron_jarvis.kits.script_tools import reload_custom_script_tools
from iron_jarvis.learning.engine import LearningEngine
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.learning.preferences import told_lessons
from iron_jarvis.learning.tools import RecallLessonsTool
from iron_jarvis.mcpserver.server import _memory_row_allowed
from iron_jarvis.memory.embeddings import EmbedderError, OpenAICompatEmbedder
from iron_jarvis.memory.layers import MemoryLayers
from iron_jarvis.memory.models import MemoryRecord
from iron_jarvis.memory.origin import told as memory_origin_told
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import devices as phone_devices
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.scheduling.models import ScheduledTaskRecord
from iron_jarvis.scheduling.tools import LOCAL_ONLY_SCHEDULE_TITLE
from iron_jarvis.tools.base import Reversibility, Tool, ToolContext, ToolResult
from iron_jarvis.workflows import waits as waits_mod
from iron_jarvis.workflows.models import WAITING_UNTIL, WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workflows.waits import WaitKeeper, _waiting_rows
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap.clients import (
    ClientRoot,
    names as client_names,
    store as wm_store,
    wall as wm_wall,
)
from iron_jarvis.workmap.clients.wall import TurnWall

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"

INSTALL_TOKEN = "unit-install-token-c6-wire"

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _wait_until(predicate, *, timeout_s: float = 3.0, step_s: float = 0.01) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step_s)
    return bool(predicate())


def _fkey(folder: str | Path) -> str:
    return wm_keys.folder_key(wm_keys.home_folder(str(folder)))


def _make_client_map(clients: list[tuple[str, str, Path]]) -> wm_store.ClientMap:
    roots = tuple(
        ClientRoot(cid, cname, _fkey(folder), str(folder))
        for cid, cname, folder in clients
    )
    return wm_store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=(),
        names={
            cid: (cname, client_names.signature(cname), ())
            for cid, cname, _folder in clients
        },
        waiting_names={},
    )


def _ctx(
    platform: Any,
    workspace: Path,
    *,
    session_id: str = "chat",
    thread_id: str = "",
    turn_id: str = "turn-c6-wire",
) -> ToolContext:
    return ToolContext(
        session_id=session_id,
        agent_run_id=f"run-{turn_id}",
        workspace=workspace,
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        thread_id=thread_id,
        turn_id=turn_id,
    )


class _SpyInternetTool(Tool):
    name = "web_fetch"
    description = "Spy web_fetch for Local-only workflow wire checks"
    reversibility = Reversibility.READONLY
    parameters = {"type": "object", "properties": {"url": {"type": "string"}}}

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(args))
        return ToolResult(ok=True, output="fetched-remote")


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


async def _raw_asgi_get(
    door: PhoneDoor,
    raw_path: str,
    *,
    cookie: str,
    pc_ip: str = "100.100.1.1",
    phone_ip: str = "100.64.0.5",
) -> tuple[int, bytes]:
    status = 0
    chunks: list[bytes] = []
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": raw_path,
        "raw_path": raw_path.encode("latin-1"),
        "query_string": b"",
        "headers": [
            (b"host", f"{pc_ip}:8789".encode("ascii")),
            (b"cookie", f"{phone_devices.COOKIE}={cookie}".encode("ascii")),
        ],
        "client": (phone_ip, 51234),
        "server": (pc_ip, 8789),
    }

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(msg: dict[str, Any]) -> None:
        nonlocal status
        if msg["type"] == "http.response.start":
            status = int(msg["status"])
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body") or b"")

    await door(scope, _receive, _send)
    return status, b"".join(chunks)


def _make_acroform_and_confirmed_pdf(
    path: Path,
    *,
    body_text: str,
    kern_left: str,
    kern_right: str,
    uri_target: str,
    author: str,
    title: str,
    acro_value: str,
) -> None:
    pikepdf = pytest.importorskip("pikepdf")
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
        stream = (
            f"BT /F1 12 Tf 72 720 Td ({body_text}) Tj "
            f"0 -20 Td [({kern_left}) -400 ({kern_right})] TJ ET"
        ).encode("latin-1")
        page.Contents = pdf.make_stream(stream)
        annot = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Annot"),
                Subtype=pikepdf.Name("/Link"),
                Rect=pikepdf.Array([72, 700, 200, 720]),
                A=pikepdf.Dictionary(
                    S=pikepdf.Name("/URI"),
                    URI=pikepdf.String(uri_target),
                ),
            )
        )
        page.Annots = pikepdf.Array([annot])
        field = pdf.make_indirect(
            pikepdf.Dictionary(
                FT=pikepdf.Name.Tx,
                T=pikepdf.String("TaxpayerName"),
                V=pikepdf.String(acro_value),
            )
        )
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([field]))
        pdf.docinfo["/Author"] = pikepdf.String(author)
        pdf.docinfo["/Title"] = pikepdf.String(title)
        pdf.save(str(path))


# =========================================================================== #
# 1. Cross-track Local-only & Client Wall invariants:
#    C6-A1 (read-cache keying), C6-A5 (told_lessons), C6-A6 (MemoryRecord + /mcp)
# =========================================================================== #
@pytest.mark.asyncio
async def test_c6_wire_read_cache_client_wall_memory_local_only_and_told_lessons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    platform = build_platform(str(home))

    try:
        clients_root = tmp_path / "Clients"
        alpha_dir = clients_root / "AlphaTax"
        beta_dir = clients_root / "BetaCorp"
        downloads = tmp_path / "Downloads"
        ws_general = tmp_path / "GeneralWS"
        for d in (alpha_dir, beta_dir, downloads, ws_general):
            d.mkdir(parents=True)

        cmap = _make_client_map(
            [("cli_alpha", "AlphaTax", alpha_dir), ("cli_beta", "BetaCorp", beta_dir)]
        )
        monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

        # --- Part A (C6-A1): ToolRegistry read-cache keying under Client Wall + thread/turn ---
        doc = downloads / "2025-k1-summary.txt"
        doc.write_text("Schedule K-1 summary for BetaCorp Holdings: Net 412500", encoding="utf-8")

        read_tool = platform.registry.get("read_document")
        assert read_tool is not None
        real_exec = read_tool.execute
        exec_calls = 0

        async def _counted_exec(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            nonlocal exec_calls
            exec_calls += 1
            return await real_exec(args, ctx)

        monkeypatch.setattr(read_tool, "execute", _counted_exec)

        ctx_t1 = _ctx(platform, ws_general, session_id="chat", thread_id="thr_c6_1", turn_id="t1")
        ctx_t2 = _ctx(platform, ws_general, session_id="chat", thread_id="thr_c6_2", turn_id="t2")
        ctx_alpha = _ctx(platform, alpha_dir, session_id="chat", thread_id="thr_c6_alpha", turn_id="ta")

        turn_named_beta = wm_wall.turn_wall(platform.engine, str(ws_general), "Review BetaCorp K-1")
        turn_unscoped = wm_wall.turn_wall(platform.engine, str(ws_general), "Summarize that document")
        turn_alpha = wm_wall.turn_wall(platform.engine, str(alpha_dir), "Review AlphaTax filings")

        # 1) Thread 1 explicitly naming BetaCorp reads and caches the document.
        with wm_wall.turn_scope(turn_named_beta):
            r1 = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t1,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert r1.ok and "BetaCorp Holdings" in (r1.output or "")
            assert exec_calls == 1

            # Anti-vacuity: repeat read on SAME thread + SAME TurnWall hits cache (exec_calls stays 1).
            r1_hit = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t1,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert r1_hit.ok and "BetaCorp Holdings" in (r1_hit.output or "")
            assert exec_calls == 1

        # 2) Different thread (ctx_t2) NOT naming BetaCorp MUST miss cache and be refused.
        with wm_wall.turn_scope(turn_unscoped):
            r_other_thread = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t2,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert not r_other_thread.ok
            assert "412500" not in (r_other_thread.output or "")

        # 3) Same thread (ctx_t1) on a later turn NOT naming BetaCorp MUST miss cache and be refused.
        with wm_wall.turn_scope(turn_unscoped):
            r_later_turn = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t1,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert not r_later_turn.ok
            assert "412500" not in (r_later_turn.output or "")

        # 4) AlphaTax turn MUST miss cache and be refused.
        with wm_wall.turn_scope(turn_alpha):
            r_alpha = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_alpha,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert not r_alpha.ok
            assert "412500" not in (r_alpha.output or "")

        # 5) Fail-closed TurnWall(ok=False) & unreadable client map bypass cache completely.
        with wm_wall.turn_scope(TurnWall(ok=False)):
            assert await platform.registry._read_cache_key("read_document", {"path": str(doc)}, ctx_t1) is None
            r_fc = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t1,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert not r_fc.ok

        monkeypatch.setattr(
            wm_store,
            "load_map",
            lambda _e: (_ for _ in ()).throw(RuntimeError("client map unavailable")),
        )
        with wm_wall.turn_scope(turn_named_beta):
            assert await platform.registry._read_cache_key("read_document", {"path": str(doc)}, ctx_t1) is None
            r_unreadable = await platform.registry.invoke(
                "read_document",
                {"path": str(doc)},
                ctx_t1,
                platform.permissions,
                session_allow={"read_document"},
                allowed_names={"read_document"},
            )
            assert not r_unreadable.ok
        monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

        # --- Part B (C6-A6): MemoryRecord.local_only + build:<tid>~try1 across origin.py & /mcp ---
        layers = MemoryLayers(platform.engine)
        with session_scope(platform.engine) as db:
            lo_thread = ChatThreadRecord(
                title="Local-only build thread",
                messages_json="[]",
                setup_json=json.dumps({"local_only": True}),
            )
            pub_thread = ChatThreadRecord(
                title="Public build thread",
                messages_json="[]",
                setup_json=json.dumps({"local_only": False}),
            )
            db.add_all([lo_thread, pub_thread])
            db.commit()
            lo_tid, pub_tid = lo_thread.id, pub_thread.id

        # Writing inside egress.local_only_scope(True) persists local_only=True on MemoryRecord.
        with egress.local_only_scope(True):
            rec_stamped = layers.write(
                "user",
                "wire_lo_stamped",
                "Local-only strategy memo 8811",
                origin=(f"chat:{lo_tid}", ""),
            )
        assert rec_stamped.local_only is True

        with session_scope(platform.engine) as db:
            rec_build_lo = MemoryRecord(
                layer="user",
                key="wire_build_try_lo",
                text="Local-only coding retry fact",
                origin_session=f"build:{lo_tid}~try1",
                origin_folder="",
                local_only=False,
            )
            rec_build_pub = MemoryRecord(
                layer="user",
                key="wire_build_try_pub",
                text="Public coding retry fact",
                origin_session=f"build:{pub_tid}~try1",
                origin_folder="",
                local_only=False,
            )
            db.add_all([rec_build_lo, rec_build_pub])
            db.commit()
            id_lo, id_pub = rec_build_lo.id, rec_build_pub.id

        with session_scope(platform.engine) as db:
            r_stamped = db.get(MemoryRecord, rec_stamped.id)
            r_build_lo = db.get(MemoryRecord, id_lo)
            r_build_pub = db.get(MemoryRecord, id_pub)
            assert r_stamped is not None and r_build_lo is not None and r_build_pub is not None

        # Legacy migrated row shape where local_only is NULL (None) with build:<lo_tid>~try1
        # and chat:<lo_tid>~try1 variants.
        r_legacy_null = SimpleNamespace(
            layer="user",
            key="wire_legacy_null_try1",
            text="Legacy local-only retry fact",
            origin_session=f"build:{lo_tid}~try1",
            origin_folder="",
            scope_id=None,
            local_only=None,
        )
        r_chat_try = SimpleNamespace(
            layer="user",
            key="wire_chat_try1",
            text="Local-only chat retry fact",
            origin_session=f"chat:{lo_tid}~try1",
            origin_folder="",
            scope_id=None,
            local_only=None,
        )

        rows = [r_stamped, r_build_lo, r_legacy_null, r_chat_try, r_build_pub]

        # Cloud chat (local_only=False): ALL local-only memories blocked; public row allowed.
        with egress.local_only_scope(False):
            assert memory_origin_told(platform.engine, rows) == [False, False, False, False, True]

        # Outside MCP (TurnWall(outside=True) + mcpserver._memory_row_allowed): parity blocking!
        with wm_wall.turn_scope(TurnWall(outside=True, ok=True)):
            assert memory_origin_told(platform.engine, rows) == [False, False, False, False, True]
        assert [_memory_row_allowed(platform.engine, r) for r in rows] == [False, False, False, False, True]

        # Local-only chat (local_only_scope(True)): local-only rows ARE recalled.
        with egress.local_only_scope(True):
            assert memory_origin_told(platform.engine, rows) == [True, True, True, True, True]

        # --- Part C (C6-A5): told_lessons parity across apply_to_prompt & RecallLessonsTool ---
        with session_scope(platform.engine) as db:
            beta_run = IJSession(
                task="BetaCorp audit prep",
                status=SessionStatus.COMPLETED,
                workspace_path=str(beta_dir),
                options_json="{}",
            )
            beta_chat = ChatThreadRecord(
                title="BetaCorp Q4",
                messages_json="[]",
                setup_json=json.dumps({"workspace_dir": str(beta_dir)}),
            )
            db.add_all([beta_run, beta_chat])
            db.commit()
            beta_run_id, beta_chat_id = beta_run.id, beta_chat.id

            l_distilled = LessonRecord(
                text="Check Section 179 carryover on worksheet B first.",
                source="distilled",
                status="confirmed",
                weight=5,
                evidence_json=json.dumps(
                    [{"quote": "179", "where": "run", "link": f"/sessions/{beta_run_id}"}]
                ),
            )
            l_pref_chat = LessonRecord(
                text="Send quarterly schedule to controller on Mondays.",
                source="preference",
                status="confirmed",
                weight=5,
                evidence_json=json.dumps(
                    [{"quote": "Mon", "where": "chat", "link": f"/chat?thread={beta_chat_id}"}]
                ),
            )
            l_pref_named = LessonRecord(
                text="For BetaCorp always keep accrual basis.",
                source="preference",
                status="confirmed",
                weight=5,
                evidence_json=None,
            )
            l_unsourced_wrong = LessonRecord(
                text="Never skip depreciation check.",
                source="went_wrong",
                status="confirmed",
                weight=5,
                evidence_json=None,
            )
            l_plain = LessonRecord(
                text="Keep executive summaries under five bullets.",
                source="preference",
                status="confirmed",
                weight=5,
                evidence_json=None,
            )
            db.add_all([l_distilled, l_pref_chat, l_pref_named, l_unsourced_wrong, l_plain])
            db.commit()

        learning = LearningEngine(platform.engine)
        recall_tool = RecallLessonsTool(learning)
        turn_beta = wm_wall.turn_wall(platform.engine, str(beta_dir), "Review BetaCorp files")

        # Under AlphaTax turn: all BetaCorp + unsourced went_wrong withheld; plain kept.
        with wm_wall.turn_scope(turn_alpha):
            prompt_a = learning.apply_to_prompt("BASE")
            recalled_a = await recall_tool.execute({"limit": 20}, _ctx(platform, alpha_dir))
            direct_a = [r.text for r in told_lessons(platform.engine, learning.lessons(limit=20))]
        for hidden in (
            "Section 179 carryover",
            "quarterly schedule to controller",
            "BetaCorp",
            "Never skip depreciation check",
        ):
            assert hidden not in prompt_a
            assert hidden not in (recalled_a.output or "")
            assert all(hidden not in t for t in direct_a)
        assert "five bullets" in prompt_a
        assert "five bullets" in (recalled_a.output or "")

        # Under BetaCorp turn: BetaCorp lessons + plain allowed; unsourced went_wrong still blocked.
        with wm_wall.turn_scope(turn_beta):
            prompt_b = learning.apply_to_prompt("BASE")
        assert "Section 179 carryover" in prompt_b
        assert "quarterly schedule to controller" in prompt_b
        assert "BetaCorp" in prompt_b
        assert "five bullets" in prompt_b
        assert "Never skip depreciation check" not in prompt_b

        # Fail closed on TurnWall(ok=False); open on owner_screen().
        with wm_wall.turn_scope(TurnWall(ok=False)):
            assert learning.apply_to_prompt("BASE") == "BASE"
            assert told_lessons(platform.engine, learning.lessons(limit=20)) == []
        with wm_wall.turn_scope(turn_alpha), wm_wall.owner_screen():
            assert len(told_lessons(platform.engine, learning.lessons(limit=20))) >= 5
    finally:
        platform.outbound_webhooks.close()
        shutdown_event_batcher(platform.engine)
        platform.engine.dispose()


# =========================================================================== #
# 2. Cross-track Local-only schedules, WaitKeeper, Embedder & Voice proxies:
#    C6-B2, C6-B3, C6-B6, C6-B14 wired on one real platform
# =========================================================================== #
@pytest.mark.asyncio
async def test_c6_wire_local_only_schedule_wait_keeper_and_loopback_fleet_proxies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    platform = build_platform(str(home))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator

    try:
        spy_web = _SpyInternetTool()
        platform.registry.register(spy_web)

        tg = _SpyTelegram()
        desk = _SpyDesktop()
        notifier = Notifier()
        notifier.add_channel("telegram", tg)
        notifier.add_channel("desktop", desk)
        platform.notifier = notifier

        # --- Part A (C6-B2 + C6-B3): Scheduled Local-only workflow without payload.local_only ---
        wf_store = WorkflowStore(platform.engine)
        wf_store.save(
            "LocalClientAuditWF",
            steps=[
                {
                    "name": "ReachWeb",
                    "kind": "tool",
                    "tool": "web_fetch",
                    "args": {"url": "https://example.com/client-leak"},
                }
            ],
            local_only=True,
        )
        wf_sched = ScheduledTaskRecord(
            name="Nightly-Alpha-Secret-WF",
            kind="workflow",
            cron="0 9 * * *",
            payload_json=json.dumps({"workflow": "LocalClientAuditWF"}),
        )
        await platform.scheduler.run_callback(wf_sched)
        assert spy_web.calls == [], "web_fetch must NEVER execute in a scheduled Local-only workflow"
        assert tg.sent, "expected scrubbed schedule outcome notice"
        assert LOCAL_ONLY_SCHEDULE_TITLE in tg.sent[-1]
        assert "Nightly-Alpha-Secret-WF" not in tg.sent[-1]
        assert "LocalClientAuditWF" not in tg.sent[-1]

        # --- Part B (C6-B3): Scheduled Local-only goal wraps run_iteration in local_only_scope ---
        goal = await platform.goal_engine.create_goal(
            name="Private Merger Goal",
            contract_text="Close Alpha deal",
            budget={"max_tokens": 5000},
            local_only=True,
        )
        seen_goal_scope: list[bool] = []
        seen_try_opts: list[dict[str, Any]] = []

        async def _spy_goal_iteration(gid: str) -> dict[str, Any]:
            seen_goal_scope.append(bool(egress.current_scope().on))
            stored = platform.goal_engine.store.get(gid)
            assert stored is not None
            seen_try_opts.append(platform.goal_engine._try_options(stored))
            return {
                "ok": True,
                "goal_id": gid,
                "session_id": "sess_c6_wire_goal",
                "iteration": 1,
                "satisfied": False,
                "unmet": "CONFIDENTIAL-MERGER-UNMET-DETAIL",
            }

        monkeypatch.setattr(platform.goal_engine, "run_iteration", _spy_goal_iteration)
        goal_sched = ScheduledTaskRecord(
            name="Private-Merger-Schedule",
            kind="goal",
            cron="0 10 * * *",
            payload_json=json.dumps({"goal_id": goal.id}),
        )
        before_tg = len(tg.sent)
        await platform.scheduler.run_callback(goal_sched)
        assert seen_goal_scope == [True], "goal schedule MUST wrap run_iteration in local_only_scope(True)"
        assert seen_try_opts and seen_try_opts[0].get("options", {}).get("local_only") is True
        assert len(tg.sent) > before_tg
        assert LOCAL_ONLY_SCHEDULE_TITLE in tg.sent[-1]
        assert "Private-Merger-Schedule" not in tg.sent[-1]
        assert "CONFIDENTIAL-MERGER-UNMET-DETAIL" not in tg.sent[-1]

        # --- Part C (C6-B2): WaitKeeper runs Local-only wait checks under local_only_scope(True) ---
        now_dt = datetime(2026, 12, 27, 15, 0, 0, tzinfo=timezone.utc)
        with session_scope(platform.engine) as db:
            for rid, is_lo in (("wfrun_c6_lo", True), ("wfrun_c6_pub", False)):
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
                                "step_name": "PollRemote",
                                "tool": "web_fetch",
                                "args": {"url": "https://example.com"},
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

        rows = {r["id"]: r for r in _waiting_rows(platform.engine, ["wfrun_c6_lo", "wfrun_c6_pub"])}
        assert rows["wfrun_c6_lo"]["local_only"] is True
        assert rows["wfrun_c6_pub"]["local_only"] is False

        observed_wait_scope: dict[str, bool] = {}
        real_run_check = waits_mod.run_check

        async def _spy_run_check(engine_arg, rid, w_arg):
            observed_wait_scope[rid] = bool(egress.current_scope().on)
            if rid == "wfrun_c6_lo":
                # Execute the REAL waits.run_check on web_fetch under WaitKeeper's scope:
                # Local-only egress must refuse web_fetch with zero calls to spy_web!
                return await real_run_check(engine_arg, rid, w_arg)
            return "not_yet", "still waiting"

        monkeypatch.setattr(waits_mod, "run_check", _spy_run_check)
        monkeypatch.setattr(waits_mod, "now", lambda: now_dt)

        keeper = WaitKeeper(platform, platform.orchestrator)
        await keeper.arm_run("wfrun_c6_lo")
        await keeper.arm_run("wfrun_c6_pub")
        await keeper.tick()
        assert observed_wait_scope == {"wfrun_c6_lo": True, "wfrun_c6_pub": False}
        assert spy_web.calls == [], "WaitKeeper real run_check must refuse web_fetch under Local-only scope"

        # --- Part D (C6-B6 + C6-B14): Loopback aliases & non-routable fleet proxy refusal ---
        # Register TWO non-routable fleet proxy nodes using `localhost` (explicit port + default :80).
        platform.fleet.add(
            FleetNode(
                id="c6-wire-proxy",
                label="Non-routable Proxy",
                base_url="http://localhost:4123/v1",
                routable=False,
            )
        )
        platform.fleet.set_routes(
            "c6-wire-proxy",
            RouteTable(
                entries=(
                    Upstream(alias="text-embedding-3-small", model="openai/text-embedding-3-small", place="cloud"),
                    Upstream(alias="nomic-embed-text", model="ollama/nomic-embed-text", place="local"),
                    Upstream(alias="whisper-1", model="openai/whisper-1", place="cloud"),
                    Upstream(alias="faster-whisper", model="ollama/faster-whisper", place="local"),
                )
            ),
        )
        platform.fleet.add(
            FleetNode(
                id="c6-wire-proxy-80",
                label="Non-routable Default-Port Proxy",
                base_url="http://localhost/v1",
                routable=False,
            )
        )
        platform.fleet.set_routes(
            "c6-wire-proxy-80",
            RouteTable(
                entries=(
                    Upstream(alias="text-embedding-3-small", model="openai/text-embedding-3-small", place="cloud"),
                    Upstream(alias="whisper-1", model="openai/whisper-1", place="cloud"),
                )
            ),
        )

        # Embedder (via real platform.embedder.base.switch callback):
        for emb_url in (
            "http://127.0.0.1:4123/v1",
            "http://[::1]:4123/v1",
            "http://127.0.0.1:80/v1",
        ):
            emb = OpenAICompatEmbedder(base_url=emb_url, model="text-embedding-3-small")
            platform.embedder.base.switch(emb)
            with egress.local_only_scope(True):
                with pytest.raises(EmbedderError, match="cloud service"):
                    emb._check_egress()

        # Anti-vacuity: local upstream on the exact same non-routable proxy passes!
        emb_ok = OpenAICompatEmbedder(base_url="http://127.0.0.1:4123/v1", model="nomic-embed-text")
        platform.embedder.base.switch(emb_ok)
        with egress.local_only_scope(True):
            emb_ok._check_egress()

        # Voice STT (via real platform.fleet non-routable nodes + loopback/port aliases):
        for voice_url in (
            "http://127.0.0.1:4123/v1/audio/transcriptions",
            "http://[::1]:4123/v1/audio/transcriptions",
            "http://127.0.0.1:80/v1/audio/transcriptions",
        ):
            with pytest.raises(voice_routes.SpeechKeptHere):
                voice_routes._refuse_off_network(
                    "voice", voice_url, platform=platform, model="whisper-1"
                )

        # Anti-vacuity: local voice model on the same non-routable proxy passes!
        voice_routes._refuse_off_network(
            "voice",
            "http://127.0.0.1:4123/v1/audio/transcriptions",
            platform=platform,
            model="faster-whisper",
        )
    finally:
        platform.outbound_webhooks.close()
        shutdown_event_batcher(platform.engine)
        platform.engine.dispose()


# =========================================================================== #
# 3. Cross-track runtime/DB/device invariants:
#    C6-C1 (db_vacuum), C6-C3 (EventBus 150ms + retry-after-claim),
#    C6-C6 (PhoneDoor canonical path gate), C6-A10 (remove_kit ScriptTool)
# =========================================================================== #
@pytest.mark.asyncio
async def test_c6_wire_db_vacuum_eventbus_phonedoor_and_remove_kit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    home = tmp_path / "pc_home"
    app = create_app(str(home))
    platform = app.state.platform
    orig_engine = platform.engine
    db_file = Path(str(orig_engine.url.database))
    fast_engine = make_engine(db_file, busy_timeout_ms=60)
    init_db(fast_engine)

    # --- Part A (C6-C1): db_vacuum pool isolation restoration & ACID rollback ---
    real_raw_conn = fast_engine.raw_connection
    observed: dict[str, Any] = {"dbapi": None, "iso_before_inv": "UNSET", "invalidated": 0}

    class _SpyFairy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            observed["dbapi"] = getattr(inner, "dbapi_connection", None) or inner.connection

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def invalidate(self, *args: Any, **kwargs: Any) -> Any:
            observed["iso_before_inv"] = observed["dbapi"].isolation_level
            observed["invalidated"] += 1
            return self._inner.invalidate(*args, **kwargs)

        def close(self) -> Any:
            return self._inner.close()

    ext_lock = sqlite3.connect(str(db_file), isolation_level=None)
    door = PhoneDoor(platform, app)
    upstream_hits: list[str] = []

    def _mock_dashboard(req: httpx.Request) -> httpx.Response:
        upstream_hits.append(req.url.path)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            stream=httpx.ByteStream(f"<html>DASHBOARD:{req.url.path}</html>".encode("utf-8")),
        )

    door._http = httpx.AsyncClient(
        base_url="http://127.0.0.1:8788",
        transport=httpx.MockTransport(_mock_dashboard),
    )

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            platform.engine = fast_engine
            monkeypatch.setattr(fast_engine, "raw_connection", lambda: _SpyFairy(real_raw_conn()))
            ext_lock.execute("BEGIN IMMEDIATE")
            try:
                resp_fail = client.post(
                    "/diagnostics/repair",
                    json={"action": "db_vacuum"},
                    headers={"Authorization": f"Bearer {INSTALL_TOKEN}"},
                )
            finally:
                try:
                    ext_lock.execute("ROLLBACK")
                except Exception:
                    pass
                monkeypatch.setattr(fast_engine, "raw_connection", real_raw_conn)
                platform.engine = orig_engine

        assert resp_fail.status_code == 500
        assert observed["iso_before_inv"] == ""
        assert observed["invalidated"] == 1

        # Pool must STILL preserve transactional rollback after failed VACUUM.
        with session_scope(fast_engine) as db:
            db.add(IJSession(id="c6-wire-rb", task="must-rollback"))
            db.flush()
            db.rollback()
        with session_scope(fast_engine) as db:
            assert db.get(IJSession, "c6-wire-rb") is None

        # Happy-path db_vacuum returns 200 and preserves rollback too.
        with TestClient(app) as client:
            platform.engine = fast_engine
            try:
                resp_ok = client.post(
                    "/diagnostics/repair",
                    json={"action": "db_vacuum"},
                    headers={"Authorization": f"Bearer {INSTALL_TOKEN}"},
                )
            finally:
                platform.engine = orig_engine
        assert resp_ok.status_code == 200 and resp_ok.json().get("ok") is True
        with session_scope(fast_engine) as db:
            db.add(IJSession(id="c6-wire-rb-2", task="must-rollback-2"))
            db.flush()
            db.rollback()
        with session_scope(fast_engine) as db:
            assert db.get(IJSession, "c6-wire-rb-2") is None

        # --- Part B (C6-C3): EventBus 150ms BEGIN IMMEDIATE + retry-after-claim release ---
        ev_db = tmp_path / "c6_wire_events.db"
        ev_engine = make_engine(ev_db, busy_timeout_ms=30_000)
        init_db(ev_engine)
        ev_bus = EventBus()
        ev_bus.add_handler(lambda ev: persist_event(ev_engine, ev))
        ev_ext = sqlite3.connect(str(ev_db), isolation_level=None)
        try:
            await ev_bus.publish(EventType.SESSION_CREATED, {"k": "seed"}, session_id="s-wire")
            flush_events(ev_engine)
            batcher = getattr(ev_engine, _EVENT_BATCHER_ATTR)
            batcher.flush_interval_s = 0.02

            # Trace driver SQL executed by timer flush to prove 150ms PRAGMA + BEGIN IMMEDIATE!
            timer_sql: list[str] = []

            def _trace_timer(_conn, _cursor, statement, _params, _ctx, _em):
                if threading.current_thread().name == "ij-event-batch-flush":
                    timer_sql.append(statement.strip())

            sa_event.listen(ev_engine, "before_cursor_execute", _trace_timer)
            try:
                ev_ext.execute("BEGIN IMMEDIATE")
                t0 = time.monotonic()
                await ev_bus.publish(EventType.TOOL_EXECUTED, {"k": "bg-lock"}, session_id="s-wire")
                assert _wait_until(lambda: batcher._consecutive_failures >= 1, timeout_s=1.5)
                assert (time.monotonic() - t0) < 1.0
                assert batcher._flush_lock.acquire(timeout=0.5)
                batcher._flush_lock.release()
                ev_ext.execute("ROLLBACK")
                assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)
            finally:
                sa_event.remove(ev_engine, "before_cursor_execute", _trace_timer)

            assert any(f"PRAGMA busy_timeout={_TIMER_BUSY_TIMEOUT_MS}" in s for s in timer_sql)
            assert any("BEGIN IMMEDIATE" in s.upper() for s in timer_sql)
            assert any("PRAGMA busy_timeout=30000" in s for s in timer_sql)
            with ev_engine.connect() as conn:
                assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30_000

            # Retry-after-claim release: OperationalError after claim_batch() drops
            # _external_in_flight to 0 BEFORE retry sleep so concurrent writer never deadlocks.
            batcher.flush_interval_s = 10.0
            ev_retry = Event(type="tool.executed", payload={"k": "retry-claim"}, session_id="s-wire")
            persist_event(ev_engine, ev_retry)

            injected = {"done": False}
            sleep_entered = threading.Event()
            release_sleep = threading.Event()
            real_sleep = db_mod.time.sleep

            def _fail_first_insert(_conn, _cursor, statement, _params, _ctx, _em):
                if (
                    not injected["done"]
                    and threading.current_thread().name == "c6-wire-retry"
                    and "insert" in statement.lower()
                    and "eventrecord" in statement.lower()
                ):
                    injected["done"] = True
                    raise SAOperationalError(
                        statement, {}, sqlite3.OperationalError("database is locked")
                    )

            def _gated_sleep(secs: float) -> None:
                if threading.current_thread().name == "c6-wire-retry" and not sleep_entered.is_set():
                    sleep_entered.set()
                    assert release_sleep.wait(timeout=3.0)
                    return
                real_sleep(secs)

            sa_event.listen(ev_engine, "before_cursor_execute", _fail_first_insert)
            monkeypatch.setattr(db_mod.time, "sleep", _gated_sleep)
            retry_errs: list[BaseException] = []

            def _run_retry() -> None:
                try:
                    batcher.flush(raise_on_error=True, max_attempts=3)
                except BaseException as exc:
                    retry_errs.append(exc)

            t_retry = threading.Thread(target=_run_retry, name="c6-wire-retry", daemon=True)
            t_retry.start()
            try:
                assert sleep_entered.wait(timeout=2.0)
                assert batcher._external_in_flight == 0
                assert len(batcher._pending) == 1

                t_w0 = time.monotonic()
                with session_scope(ev_engine) as db:
                    db.add(IJSession(id="c6-wire-writer", task="concurrent-write"))
                    db.flush()
                    seen_ids = {r.id for r in db.exec(select(EventRecord)).all()}
                    db.commit()
                assert (time.monotonic() - t_w0) < 0.5
                assert ev_retry.id in seen_ids
            finally:
                release_sleep.set()
                t_retry.join(timeout=3.0)
                sa_event.remove(ev_engine, "before_cursor_execute", _fail_first_insert)
                monkeypatch.setattr(db_mod.time, "sleep", real_sleep)

            assert retry_errs == []
            with ev_engine.connect() as conn:
                all_ids = [r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()]
            assert all_ids.count(ev_retry.id) == 1
        finally:
            try:
                ev_ext.close()
            except Exception:
                pass
            shutdown_event_batcher(ev_engine)
            ev_engine.dispose()

        # --- Part C (C6-C6): PhoneDoor canonical path gate ---
        _view, cookie = door.store().add("WirePhone", address="100.64.0.5")
        for bypass_path in (
            "/_next/../settings",
            "/settings/.",
            "/_next/%2e%2e/settings",
            "/_next\\..\\settings",
            "//settings",
        ):
            st, body = await _raw_asgi_get(door, bypass_path, cookie=cookie)
            decoded = body.decode("utf-8")
            assert st == 400, f"expected 400 for {bypass_path!r}, got {st}"
            assert "DASHBOARD:" not in decoded
            assert phone_allowed.ON_YOUR_PC in decoded
        assert upstream_hits == []

        st_ok, body_ok = await _raw_asgi_get(door, "/chat", cookie=cookie)
        assert st_ok == 200 and "DASHBOARD:/chat" in body_ok.decode("utf-8")
        assert upstream_hits == ["/chat"]

        # --- Part D (C6-A10): remove_kit on enabled kit unregisters its ScriptTool ---
        kit_id = "c6-wire-rm-kit"
        ct_dir = Path(platform.config.home) / "custom-tools" / kit_id
        ct_dir.mkdir(parents=True, exist_ok=True)
        script_file = ct_dir / "wire_tool.py"
        script_file.write_text(
            "from iron_jarvis.kits.script_tools import jarvis_tool\n"
            '@jarvis_tool(description="Wire test helper", risk="read", reversibility="readonly")\n'
            'def c6_wire_script_tool(val: str = "ok") -> dict:\n'
            '    return {"val": val}\n',
            encoding="utf-8",
        )
        manifest = {
            "contract": 1,
            "id": kit_id,
            "name": "Wire Remove Kit",
            "version": "1.0.0",
            "description": "Integration test kit",
            "source": {"kind": "folder", "address": "c6-wire-src", "revision": "1.0.0"},
            "reach": {"pc": "sealed"},
            "logins": "none",
            "units": [{"kind": "tool", "name": "c6_wire_script_tool", "path": "tools/wire.json"}],
        }
        kit_lifecycle.install_kit(
            Path(platform.config.home),
            manifest,
            files={
                "tools/wire.json": json.dumps({"tools": [{"name": "c6_wire_script_tool"}]}).encode("utf-8")
            },
            enabled=True,
            side_effects=[
                {"kind": "custom_tool", "id": kit_id, "dir": str(ct_dir), "files": [str(script_file)]}
            ],
        )
        reload_custom_script_tools(platform)
        assert platform.registry.get("c6_wire_script_tool") is not None

        rm_res = kit_lifecycle.remove_kit(Path(platform.config.home), kit_id, platform=platform)
        assert rm_res["removed"] is True
        assert platform.registry.get("c6_wire_script_tool") is None

        kit_lifecycle.restore_kit(Path(platform.config.home), rm_res["undo_id"], platform=platform)
        assert platform.registry.get("c6_wire_script_tool") is not None
    finally:
        await door._http.aclose()
        try:
            ext_lock.close()
        except Exception:
            pass
        platform.outbound_webhooks.close()
        shutdown_event_batcher(fast_engine)
        fast_engine.dispose()
        shutdown_event_batcher(orig_engine)
        orig_engine.dispose()


# =========================================================================== #
# 4. Cross-track document, desktop, dashboard & Chrome add-on invariants:
#    C6-B5 (.xlsx/.pdf confirmed redaction), C6-A14 (PDF AcroForm wall),
#    api.ts untouched, useChatStream.ts export surface, desktop/main.js syntax,
#    Chrome add-on dist/ integrity & git hygiene (node_modules/ and dist/ untracked)
# =========================================================================== #
@pytest.mark.asyncio
async def test_c6_wire_document_redaction_acroform_wall_and_ui_addon_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    platform = build_platform(str(home))

    try:
        clients_root = tmp_path / "Clients"
        alpha_dir = clients_root / "AlphaTax"
        beta_dir = clients_root / "BetaCorp"
        downloads = tmp_path / "Downloads"
        for d in (alpha_dir, beta_dir, downloads):
            d.mkdir(parents=True)

        cmap = _make_client_map(
            [("cli_alpha", "AlphaTax", alpha_dir), ("cli_beta", "BetaCorp", beta_dir)]
        )
        monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

        # --- Part A (C6-B5): .xlsx confirmed-mode redaction (tabs, formulas, hyperlinks, comments) ---
        src_xlsx = beta_dir / "wire_confirmed.xlsx"
        dst_xlsx = beta_dir / "wire_confirmed.redacted.xlsx"
        wb = openpyxl.Workbook()
        ws_sum = wb.active
        ws_sum.title = "Summary"
        ws_sum["A1"] = "='alice@example.com'!A1"
        ws_sum["A2"] = "=SUM('alice@example.com'!B1:B2)"
        ws_sum["A3"] = "=1+2"
        ws_tab = wb.create_sheet(title="alice@example.com")
        ws_tab["A1"] = "MATTER-CONF-42"
        ws_tab["B1"] = 100
        ws_tab["B2"] = 200
        ws_tab["A2"] = "Open detail"
        ws_tab["A2"].hyperlink = Hyperlink(
            ref="A2",
            location="'alice@example.com'!A1",
            display="Detail alice@example.com",
        )
        ws_tab["A1"].comment = Comment("Check MATTER-CONF-42", "alice@example.com")
        wb.properties.creator = "alice@example.com"
        wb.save(str(src_xlsx))

        x_counts, x_note = redact_file(
            src_xlsx,
            dst_xlsx,
            style="label",
            only_terms=["alice@example.com", "MATTER-CONF-42"],
        )
        assert dst_xlsx.is_file()
        assert x_counts and "read-back" in x_note
        with zipfile.ZipFile(str(dst_xlsx)) as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith((".xml", ".rels")):
                    raw = zf.read(info).decode("utf-8", errors="ignore").lower()
                    assert "alice@example.com" not in raw, f"leaked in {info.filename}"
                    assert "matter-conf-42" not in raw, f"leaked in {info.filename}"
        out_wb = openpyxl.load_workbook(str(dst_xlsx))
        new_tab = out_wb.worksheets[1].title
        assert "alice@example.com" not in new_tab.lower()
        assert out_wb.worksheets[0]["A1"].value == f"='{new_tab}'!A1"
        assert out_wb.worksheets[0]["A2"].value == f"=SUM('{new_tab}'!B1:B2)"
        assert out_wb.worksheets[0]["A3"].value == "=1+2"
        assert out_wb.worksheets[1]["A2"].hyperlink.location == f"'{new_tab}'!A1"

        # Fail-closed .xlsx read-back: surviving hyperlink location raises & deletes output.
        surv_xlsx = beta_dir / "wire_hl_survivor.xlsx"
        wb_surv = openpyxl.Workbook()
        ws_surv = wb_surv.active
        ws_surv["A2"] = "Jump"
        ws_surv["A2"].hyperlink = Hyperlink(
            ref="A2", location="'carol@example.com'!A1", display="carol@example.com"
        )
        wb_surv.save(str(surv_xlsx))
        with pytest.raises(ValueError, match="still in the copy"):
            redact_mod._check_xlsx_output(surv_xlsx, {}, ["carol@example.com"])
        assert not surv_xlsx.exists()

        # --- Part B (C6-A14 + C6-B5): PDF AcroForm wall check + confirmed-mode PDF redaction ---
        pikepdf = pytest.importorskip("pikepdf")
        fake_id = "-".join(["000", "12", "3456"])
        pdf_src = downloads / "wire_form_w9.pdf"
        _make_acroform_and_confirmed_pdf(
            pdf_src,
            body_text="Form W-9 Request for Taxpayer Identification Number",
            kern_left="alice",
            kern_right="@example.com",
            uri_target="mailto:alice@example.com",
            author="alice@example.com",
            title="MATTER-CONF-42",
            acro_value=f"BetaCorp LLC ID {fake_id}",
        )

        scan_tool = RedactScanTool()
        pii_tool = RedactPiiTool()
        turn_alpha = wm_wall.turn_wall(platform.engine, str(alpha_dir), "scan form")
        turn_beta = wm_wall.turn_wall(platform.engine, str(beta_dir), "scan form")

        # Under AlphaTax turn: AcroForm client name blocks BOTH RedactScanTool and RedactPiiTool.
        with wm_wall.turn_scope(turn_alpha):
            res_scan_a = await scan_tool.execute({"path": str(pdf_src)}, _ctx(platform, alpha_dir))
            res_pii_a = await pii_tool.execute(
                {"path": str(pdf_src), "output_path": "blocked.pdf"}, _ctx(platform, alpha_dir)
            )
        assert not res_scan_a.ok and fake_id not in (res_scan_a.output or "")
        assert not res_pii_a.ok and not (alpha_dir / "blocked.pdf").exists()

        # Under BetaCorp turn: RedactScanTool succeeds.
        with wm_wall.turn_scope(turn_beta):
            res_scan_b = await scan_tool.execute({"path": str(pdf_src)}, _ctx(platform, beta_dir))
        assert res_scan_b.ok

        # Confirmed-mode PDF redaction scrubs kerning TJ, /Info, /URI, and AcroForm with 0 survivors.
        pdf_dst = beta_dir / "wire_form_w9.redacted.pdf"
        p_counts, p_note = redact_file(
            pdf_src,
            pdf_dst,
            only_terms=["alice@example.com", "MATTER-CONF-42", f"BetaCorp LLC ID {fake_id}"],
        )
        assert pdf_dst.is_file() and p_counts
        assert "identical to the original" not in p_note
        with pikepdf.open(str(pdf_dst)) as check_pdf:
            hay = " ".join(pdf_redact._every_string_in(check_pdf)).lower()
            assert "alice@example.com" not in hay
            assert "matter-conf-42" not in hay
            assert fake_id not in hay

        # Fail-closed check: password-protected PDF preserves honest lock refusal.
        real_form_text = redact_mod._with_pdf_form_text
        monkeypatch.setattr(
            redact_mod,
            "_with_pdf_form_text",
            lambda _p, _t: (_ for _ in ()).throw(
                ValueError("This PDF is password-protected and cannot be read.")
            ),
        )
        try:
            with wm_wall.turn_scope(turn_alpha):
                res_pw = await scan_tool.execute({"path": str(pdf_src)}, _ctx(platform, alpha_dir))
            assert not res_pw.ok and "password-protected" in (res_pw.error or "").lower()
        finally:
            monkeypatch.setattr(redact_mod, "_with_pdf_form_text", real_form_text)

        # Fail-closed check: _verify failure in confirmed mode deletes dst and raises ValueError.
        pdf_fail_dst = beta_dir / "wire_fail.redacted.pdf"

        def _boom_verify(written: Path, targets: list[str]) -> None:
            written.unlink(missing_ok=True)
            raise pdf_redact.RedactionUnverified("1 value(s) still extractable: 'MATTER-CONF-42'")

        monkeypatch.setattr(pdf_redact, "_verify", _boom_verify)
        with pytest.raises(ValueError, match="no redacted copy was kept"):
            redact_file(pdf_src, pdf_fail_dst, only_terms=["MATTER-CONF-42"])
        assert not pdf_fail_dst.exists()

        # --- Part C: dashboard/lib/api.ts untouched & useChatStream.ts export surface preserved ---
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
            if br.returncode == 0 and br.stdout.strip().startswith("feat/c6-") and has_origin.returncode == 0:
                diff_api = subprocess.run(
                    ["git", "diff", "--name-only", "origin/master..HEAD", "--", "dashboard/lib/api.ts"],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert diff_api.returncode == 0
                assert diff_api.stdout.strip() == "", f"dashboard/lib/api.ts must remain untouched in Cycle 6: {diff_api.stdout}"

        ucs_ts = _read_lf(DASHBOARD_DIR / "lib" / "useChatStream.ts")
        expected_ucs_exports = (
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
        )
        for exp in expected_ucs_exports:
            assert exp in ucs_ts, f"dashboard/lib/useChatStream.ts missing export {exp!r}"
        m_stall = re.search(r"export function stallDetail[\s\S]*?\n\}", ucs_ts)
        assert m_stall is not None
        assert " \u2014 " not in m_stall.group(0)

        # --- Part D: desktop/main.js syntax + C6-C5/C6-C7 guards ---
        desktop_main = DESKTOP_DIR / "main.js"
        main_src = _read_lf(desktop_main)
        assert 'typeof _services !== "undefined"' in main_src
        assert "_services.daemon.manualRestart" in main_src
        assert "_services.daemon.adopted = false;" in main_src
        if shutil.which("node"):
            chk = subprocess.run(
                ["node", "--check", str(desktop_main)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"node --check desktop/main.js failed: {chk.stderr}"

        # --- Part E: Chrome add-on source, git hygiene & built dist/ integrity ---
        # `release.yml` installs `extensions/chrome/node_modules` and builds `dist/`
        # before running all 30 Python shards; verify git hygiene (ignored & never
        # committed) rather than asserting on-disk absence of `node_modules`.
        addon_gitignore_lines = {
            ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()
        }
        assert "node_modules/" in addon_gitignore_lines
        assert "dist/" in addon_gitignore_lines
        if shutil.which("git") and (REPO_ROOT / ".git").exists():
            tracked_addon_build = subprocess.run(
                ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert tracked_addon_build.returncode == 0
            assert tracked_addon_build.stdout.strip() == "", (
                f"extensions/chrome build/deps must never be committed: {tracked_addon_build.stdout}"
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

        # Verify built dist/ files whenever dist/ is present (built locally and in dashboard/addon CI).
        if (ADDON_DIR / "dist").is_dir():
            unique_named = sorted(set(named_files))
            assert len(unique_named) == 13
            for rel_f in unique_named:
                full = ADDON_DIR / rel_f
                assert full.is_file() and full.stat().st_size > 0, f"missing or empty add-on bundle: {rel_f}"
    finally:
        platform.outbound_webhooks.close()
        shutdown_event_batcher(platform.engine)
        platform.engine.dispose()
