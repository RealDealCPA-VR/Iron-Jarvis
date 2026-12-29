"""Stage 2 cross-track wire integration tests (`feat/c11-v1817`).

Verifies live cross-track interactions across all four merged Cycle 11 Stage 1
tracks on the combined branch:

- Track 11A (`work/c11-ext`, C11-A1..C11-A13): Brain Client Wall, Multi-Harness
  caps, LearningEngine Local-only/Client Wall, `memory/fix.py` undo preserving
  `local_only=True`, MemorySteward Client Wall, Workflow wall, HTTP RAG SSRF &
  `core/http.py` `trust_env=False`, MCP/tool_script pre-FS UNC refusal,
  `documents/legacy.py` env scrubbing.
- Track 11B (`work/c11-models`, C11-B1..C11-B12): Reflex & EventBus Local-only
  redaction + webhook/remote suppression, SSRF BSD `inet_aton` validators in
  `task_door.py` & `comm/base.py`, pre-stat UNC refusal in `phone_send.py` and
  `daemon/routes/chat.py`.
- Track 11C (`work/c11-devices`, C11-C1..C11-C12): Multi-`@` & `'` URL password
  redaction across `sandbox/native.py`, `detections/redact.py`, and
  `core/logging.py:RecentErrorsHandler`, vendored `iron-proxy.mjs` pure-LF +
  `SOURCE.txt` SHA-256 + desktop Node security suite, Python/Chrome-addon
  `UNSUPPORTED_HOSTS` agreement, terminal resize clamp & bounded `PipeBackend`.
- Track 11D (`work/c11-ux`, C11-D1..C11-D14): Falsifiable dashboard UX race /
  epoch / copy-hygiene pins.

Anti-CI-surprise guarantees:
- Fully offline, zero bare sleeps, zero live-service touches.
- Zero secret-shaped literals and zero spaced em/en dashes.
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never asserts `not (ADDON_DIR / "node_modules").exists()` or
  `not (ADDON_DIR / "dist").exists()` because `release.yml` installs
  `extensions/chrome/node_modules` before pytest; checks `.gitignore` and
  `git ls-files` hygiene instead.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.agents import task_door
from iron_jarvis.brain import profiles as brain_profiles
from iron_jarvis.brain import turn as brain_turn
from iron_jarvis.browser import protocol as browser_protocol
from iron_jarvis.comm import base as comm_base
from iron_jarvis.comm.phone_send import PhoneSendTool, card_words, phone_card
from iron_jarvis.core import http as core_http
from iron_jarvis.core import logging as core_logging
from iron_jarvis.core import procs as core_procs
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope
from iron_jarvis.core.events import Event, EventBus, EventType, event_is_local_only
from iron_jarvis.core.models import ChatThreadRecord, Project
from iron_jarvis.daemon.routes.chat import _derive_thread_documents
from iron_jarvis.detections import redact
from iron_jarvis.documents import legacy as legacy_docs
from iron_jarvis.learning.engine import LearningEngine
from iron_jarvis.ltm.http_rag import validate_rag_url
from iron_jarvis.ltm.manager import LongTermMemory
from iron_jarvis.ltm.obsidian import ObsidianConnector
from iron_jarvis.mcpserver import server as mcp_server
from iron_jarvis.memory import fix as memory_fix
from iron_jarvis.memory import origin as memory_origin
from iron_jarvis.memory import used as memory_used
from iron_jarvis.memory.layers import MemoryLayers
from iron_jarvis.memory.steward import MemorySteward
from iron_jarvis.providers import egress
from iron_jarvis.reflex.router import ReflexRouter, local_only_hand_off_words
from iron_jarvis.reflex.store import ReflexStore
from iron_jarvis.sandbox import native as sandbox_native
from iron_jarvis.terminals import backend as term_backend
from iron_jarvis.terminals.backend import FakeBackend, PipeBackend, clamp_terminal_size
from iron_jarvis.terminals.session import TerminalSession
from iron_jarvis.tools.base import ToolContext, _network_spelling
from iron_jarvis.tools.tool_script import network_path as tool_script_network_path
from iron_jarvis.webhooks.outbound import OutboundWebhooks
from iron_jarvis.workmap.clients import TurnWall
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.clients import wall as wm_wall

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
MAIN_JS = DESKTOP_DIR / "main.js"
PRELOAD_JS = DESKTOP_DIR / "preload.js"
PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"
ADDON_PROTOCOL_TS = ADDON_DIR / "src" / "protocol.ts"
ADDON_TABS_TS = ADDON_DIR / "src" / "background" / "tabs.ts"

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _add_client(engine: Any, name: str, folder: Path) -> dict[str, Any]:
    return client_store.create(
        SimpleNamespace(engine=engine, event_bus=None),
        name=name,
        folder=str(folder),
    )


# =========================================================================== #
# 1. Track 11A + 11B: Cross-Track Client Wall & Local-Only End-to-End
#    brain/turn.py + memory/steward.py + learning/engine.py + memory/fix.py
#    + reflex/router.py + core/events.py + OutboundWebhooks
# =========================================================================== #


def test_c11_wire_client_wall_and_local_only_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_turn.forget_guides()
    eng = make_engine(tmp_path / "c11_wire_wall.db")
    init_db(eng)
    try:
        vault = tmp_path / "vault"
        hartleys_dir = vault / "hartleys"
        hartleys_notes = hartleys_dir / "brain_notes"
        smith_dir = vault / "smith"
        ops_dir = tmp_path / "ops"
        for d in (hartleys_notes, smith_dir, ops_dir):
            d.mkdir(parents=True)

        (hartleys_notes / "tax-guide.md").write_text(
            "# Hartleys Tax Guide\nHartleys LLP confidential code HARTLEYS-ZEBRA-77.\n",
            encoding="utf-8",
        )
        (vault / "firm-handbook.md").write_text(
            "# Firm Handbook\nGeneral firm procedure code HANDBOOK-ALPHA-11.\n",
            encoding="utf-8",
        )

        c_h = _add_client(eng, "Hartleys LLP", hartleys_dir)
        c_s = _add_client(eng, "Smith Audit", smith_dir)
        assert c_h["client"]["id"] != c_s["client"]["id"]

        with session_scope(eng) as db:
            db.add_all([
                Project(id="proj_hartleys", name="Hartleys 2026", root=str(hartleys_dir)),
                Project(id="proj_ops", name="Internal Ops", root=str(ops_dir)),
                ChatThreadRecord(
                    id="thr_hartleys_lo",
                    title="Hartleys private closing",
                    messages_json="[]",
                    setup_json=json.dumps({"workspace_dir": str(hartleys_dir), "local_only": True}),
                ),
                ChatThreadRecord(
                    id="thr_comm_hartleys",
                    title="Hartleys telegram update",
                    owner="daemon",
                    comm_channel="telegram",
                    messages_json="[]",
                    setup_json=json.dumps({"workspace_dir": str(hartleys_dir)}),
                ),
                ChatThreadRecord(
                    id="thr_public_ops",
                    title="Ops weekly",
                    messages_json="[]",
                    setup_json=json.dumps({"workspace_dir": str(ops_dir), "local_only": False}),
                ),
            ])
            db.commit()

        wall_h = wm_wall.turn_wall(eng, str(hartleys_dir), "")
        wall_s = wm_wall.turn_wall(eng, str(smith_dir), "")
        assert wall_h.owner is not None and wall_s.owner is not None
        assert wall_h.owner != wall_s.owner

        # --- C11-A1: Brain build_turn() Client Wall across warm _GUIDE_CACHE ---
        ltm = LongTermMemory()
        conn = ObsidianConnector(vault)
        conn.name = "vault"
        ltm.register(conn)
        brain_plat = SimpleNamespace(
            engine=eng,
            ltm=ltm,
            skills=None,
            config=SimpleNamespace(home=str(tmp_path), brain_profile=""),
        )
        prof = brain_profiles.BrainProfileStore(brain_plat).create({
            "name": "Wire Vault",
            "primary": "vault",
            "guide_ref": "hartleys/brain_notes/tax-guide.md",
            "search_first": True,
        })
        brain_plat.config.brain_profile = prof["id"]

        with wm_wall.turn_scope(wall_h):
            out_h = brain_turn.build_turn(brain_plat, None, "HARTLEYS-ZEBRA-77")
        assert "HARTLEYS-ZEBRA-77" in out_h.block
        assert out_h.receipt is not None and out_h.receipt["guide"] == "loaded"

        # Warm cache must still withhold Hartleys guide and hits under Smith's wall.
        with wm_wall.turn_scope(wall_s):
            out_s = brain_turn.build_turn(brain_plat, None, "HARTLEYS-ZEBRA-77")
            out_s_gen = brain_turn.build_turn(brain_plat, None, "HANDBOOK-ALPHA-11")
        assert "HARTLEYS-ZEBRA-77" not in out_s.block
        assert out_s.receipt is not None
        assert out_s.receipt["guide"] == "withheld"
        assert out_s.receipt["searched"] == 0
        assert "HANDBOOK-ALPHA-11" in out_s_gen.block

        # --- C11-A5: MemorySteward excludes client chat, comm & late mentions ---
        idx = search_index(eng)
        t0 = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
        idx.sync_thread(
            "thr_hartleys_lo",
            "chat",
            "Hartleys private closing",
            "proj_hartleys",
            [
                {"role": "user", "content": "STEWARD-CHAT-SECRET-H", "at": t0.isoformat()},
                {"role": "assistant", "content": "Recorded", "at": (t0 + timedelta(minutes=1)).isoformat()},
            ],
        )
        idx.sync_thread(
            "thr_comm_hartleys",
            "comm",
            "Quick phone note",
            None,
            [
                {"role": "user", "content": "STEWARD-COMM-SECRET-H", "at": (t0 + timedelta(minutes=2)).isoformat()},
                {"role": "assistant", "content": "Noted", "at": (t0 + timedelta(minutes=3)).isoformat()},
            ],
        )
        idx.sync_thread(
            "thr_late_mention",
            "chat",
            "General catchup",
            None,
            [
                {"role": "user", "content": "STEWARD-MID-SECRET-H morning check", "at": (t0 + timedelta(minutes=4)).isoformat()},
                {"role": "assistant", "content": "Sent filing schedule to Hartleys LLP today.", "at": (t0 + timedelta(minutes=5)).isoformat()},
                {"role": "user", "content": "Great thanks.", "at": (t0 + timedelta(minutes=6)).isoformat()},
            ],
        )
        idx.sync_thread(
            "thr_public_ops",
            "chat",
            "Ops weekly",
            "proj_ops",
            [
                {"role": "user", "content": "STEWARD-SAFE-OPS concise bullet format", "at": (t0 + timedelta(minutes=8)).isoformat()},
                {"role": "assistant", "content": "Understood.", "at": (t0 + timedelta(minutes=9)).isoformat()},
            ],
        )
        steward = MemorySteward(SimpleNamespace(engine=eng, search_index=idx, config=SimpleNamespace()))
        plan = steward.plan()
        assert plan["conversations"] == 1
        assert "STEWARD-SAFE-OPS" in plan["task"]
        for leaked in ("STEWARD-CHAT-SECRET-H", "STEWARD-COMM-SECRET-H", "STEWARD-MID-SECRET-H"):
            assert leaked not in plan["task"]

        # Fail-closed check when Client Wall cannot be read (both brain & steward).
        with monkeypatch.context() as mc:
            mc.setattr(
                client_store,
                "load_wall_map",
                lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("locked")),
            )
            mc.setattr(
                client_store,
                "load_map",
                lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("locked")),
            )
            with wm_wall.turn_scope(wall_s):
                out_fail = brain_turn.build_turn(brain_plat, None, "HANDBOOK-ALPHA-11")
            assert "HANDBOOK-ALPHA-11" not in out_fail.block
            assert out_fail.receipt is not None and out_fail.receipt["guide"] == "unreadable"
            fail_plan = steward.plan()
            assert fail_plan["empty"] is True and fail_plan["conversations"] == 0

        # --- C11-A3: LearningEngine distill() + chat:<tid> feedback wall/Local-only ---
        learning = LearningEngine(eng)
        with egress.local_only_scope(True):
            for i in range(5):
                learning.reflect(
                    f"lo_wire_{i}",
                    task=f"local-task-{i}",
                    summary=f"WIRE-LOCAL-REFLECT-{i}",
                    ok=True,
                )

        cloud_seen: list[str] = []

        async def _cloud_distill(prompt: str) -> str:
            cloud_seen.append(prompt)
            return json.dumps(["MUST-NOT-RUN-ON-CLOUD"])

        async def _local_distill(prompt: str) -> str:
            return json.dumps(["WIRE-LOCAL-DISTILLED-RULE"])

        res_cloud = asyncio.run(learning.distill(_cloud_distill, is_local_provider=False))
        assert cloud_seen == [] and res_cloud["distilled"] == 0
        res_local = asyncio.run(learning.distill(_local_distill, is_local_provider=True))
        assert res_local["distilled"] == 1

        # Feedback on Local-only Client A chat thread OUTSIDE any ContextVar scope.
        learning.record_feedback(
            "chat:thr_hartleys_lo",
            "up",
            "WIRE-HARTLEYS-CHAT-FB-RULE",
            lesson_on_bare_down=False,
            lesson_on_note=True,
        )
        with egress.local_only_scope(False), wm_wall.turn_scope(wall_s):
            assert "WIRE-HARTLEYS-CHAT-FB-RULE" not in learning.apply_to_prompt("SYS")
        with egress.local_only_scope(True), wm_wall.turn_scope(wall_s):
            assert "WIRE-HARTLEYS-CHAT-FB-RULE" not in learning.apply_to_prompt("SYS")
        with egress.local_only_scope(False), wm_wall.turn_scope(wall_h):
            assert "WIRE-HARTLEYS-CHAT-FB-RULE" not in learning.apply_to_prompt("SYS")
        with egress.local_only_scope(True), wm_wall.turn_scope(wall_h):
            assert "WIRE-HARTLEYS-CHAT-FB-RULE" in learning.apply_to_prompt("SYS")

        # --- C11-A4: memory/fix.py forget + correct Undo preserves local_only=True ---
        layers = MemoryLayers(eng)
        mem_plat = SimpleNamespace(engine=eng, memory=layers)
        with egress.local_only_scope(True):
            mem_row = layers.write(
                "user",
                "wire_local_pin",
                "Hartleys private schedule rule",
                origin=("thr_hartleys_lo", str(hartleys_dir)),
            )
        assert mem_row.local_only is True

        item_forget = {
            "kind": "memory",
            "id": mem_row.id,
            "fix": [memory_used.FIX_FORGET, memory_used.FIX_CORRECT],
        }
        with egress.local_only_scope(False):
            fixed_del = memory_fix.apply(mem_plat, item_forget, memory_used.FIX_FORGET)
            assert fixed_del.steps[0]["prior"]["local_only"] is True
            assert layers.find("user", "wire_local_pin") is None
            memory_fix._undo_memory(mem_plat, fixed_del.steps[0])
            restored = layers.find("user", "wire_local_pin")
            assert restored is not None and restored.local_only is True
            assert memory_origin.told(eng, [restored]) == [False]

            item_edit = {"kind": "memory", "id": restored.id, "fix": [memory_used.FIX_CORRECT]}
            fixed_edit = memory_fix.apply(mem_plat, item_edit, memory_used.FIX_CORRECT, "Updated private rule")
            edited = layers.find("user", "wire_local_pin")
            assert edited is not None and edited.local_only is True
            memory_fix._undo_memory(mem_plat, fixed_edit.steps[0])
            reverted = layers.find("user", "wire_local_pin")
            assert reverted is not None and reverted.local_only is True
            assert memory_origin.told(eng, [reverted]) == [False]

        # --- C11-B2: ReflexRouter + core/events + OutboundWebhooks on SAME Local-only thread ---
        rstore = ReflexStore(eng)
        bus = EventBus()
        rule_explicit_lo = rstore.add(
            name="Hartleys Private Rule",
            source="file",
            match=str(hartleys_dir / "tax.pdf"),
            action="workflow",
            target="wire_wf",
            local_only=True,
        )
        rule_chat_linked = rstore.add(
            name="Chat-Linked Hartleys Remote",
            source="webhook",
            match="hartleys-hook",
            action="remote_agent",
            target="peer_box",
            chat_thread_id="thr_hartleys_lo",
            local_only=False,
        )
        rule_public = rstore.add(
            name="Public Ops Rule",
            source="webhook",
            match="ops-hook",
            action="workflow",
            target="ops_wf",
            chat_thread_id="thr_public_ops",
            local_only=False,
        )

        # event_is_local_only resolves rule_id across both explicit & chat-linked rules and fails closed.
        assert event_is_local_only(
            Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_explicit_lo.id}), eng
        ) is True
        assert event_is_local_only(
            Event(type=EventType.REFLEX_PAUSED, payload={"rule_id": rule_chat_linked.id}), eng
        ) is True
        assert event_is_local_only(
            Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_public.id}), eng
        ) is False
        assert event_is_local_only(
            Event(type=EventType.REFLEX_FIRED, payload={"rule_id": rule_public.id}), object()
        ) is True

        # Remote-agent handoff refused for chat-linked Local-only rule.
        refusal = local_only_hand_off_words(rule_chat_linked, {}, engine=eng)
        assert refusal and "Local only" in refusal

        seen_events: list[Event] = []
        delivered: list[dict[str, Any]] = []
        bus.add_handler(seen_events.append)
        monkeypatch.setattr(
            "iron_jarvis.webhooks.outbound.assert_safe_webhook_url", lambda *a, **k: None
        )
        webhooks = OutboundWebhooks(
            engine=eng,
            http_post=lambda url, body, headers: delivered.append({"url": url, "body": body})
            or types.SimpleNamespace(status_code=200),
        )
        try:
            webhooks.register(
                "wire-audit",
                "https://hooks.example.test/c11-wire",
                [EventType.REFLEX_FIRED, EventType.REFLEX_PAUSED],
            )
            bus.add_handler(webhooks.on_event)

            r_plat = SimpleNamespace(
                engine=eng,
                event_bus=bus,
                config=Config(project_root=str(tmp_path), home=str(tmp_path)),
            )
            router = ReflexRouter(r_plat, orchestrator=SimpleNamespace())

            async def _fire_events() -> None:
                await router._publish(rule_explicit_lo, {"ok": False, "error": "Hartleys leak detail"})
                await router._announce_pause(rule_explicit_lo, "Paused on Hartleys tax.pdf")
                await router._publish(rule_chat_linked, {"ok": False, "error": "Hartleys chat leak"})
                await router._publish(rule_public, {"ok": True, "kind": "workflow"})

            asyncio.run(_fire_events())
        finally:
            webhooks.close(timeout=2.0)

        lo_events = [
            e for e in seen_events if e.payload.get("rule_id") in (rule_explicit_lo.id, rule_chat_linked.id)
        ]
        assert len(lo_events) == 3
        for ev in lo_events:
            assert ev.payload.get("local_only") is True
            assert ev.payload.get("rule") == ""
            assert ev.payload.get("detail", "") == ""
            assert ev.payload.get("reason", "") == ""
            assert "Hartleys" not in json.dumps(ev.payload)

        # OutboundWebhooks delivered ONLY the public event; all 3 Local-only events suppressed.
        assert len(delivered) == 1
        delivered_json = json.dumps(delivered[0]["body"])
        assert "Public Ops Rule" in delivered_json
        assert "Hartleys" not in delivered_json
    finally:
        brain_turn.forget_guides()
        eng.dispose()


# =========================================================================== #
# 2. Track 11A + 11B + 11C: Cross-Track Redaction, UNC Pre-Stat & SSRF Parity
#    sandbox/native.py + documents/legacy.py + detections/redact.py +
#    core/logging.py + tool_script.py + mcpserver/server.py + phone_send.py +
#    daemon/routes/chat.py + http_rag.py + task_door.py + comm/base.py + http.py
# =========================================================================== #


def test_c11_wire_ssrf_unc_and_redaction_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # --- Part A: Multi-@ and RFC 3986 `'` URL redaction parity (11A + 11C) ---
    multi_at_url = "postgresql://alice:myP@ss'99@db.internal:5432/prod"
    http_multi_url = "https://alice:a@b'c@api.example.com/v1?key=demo-k-42&auth=demo-a-99"
    leaked_tokens = ("myP@ss'99", "a@b'c", "demo-k-42", "demo-a-99", "demo-bearer-c11")

    assert sandbox_native.without_url_credentials(multi_at_url) == "postgresql://db.internal:5432/prod"
    assert redact.mask(multi_at_url) == "postgresql://alice:***@db.internal:5432/prod"
    assert redact.mask(redact.mask(multi_at_url)) == redact.mask(multi_at_url)
    # Non-HTTP username-only URLs and bare emails remain intact.
    assert sandbox_native.without_url_credentials("postgres://alice@localhost/app") == "postgres://alice@localhost/app"
    assert redact.mask("postgres://alice@localhost/app") == "postgres://alice@localhost/app"

    # Track 11A legacy .doc converter inherits Track 11C sandbox.native.build_env() scrubbing.
    src_doc = tmp_path / "wire_memo.doc"
    dst_docx = tmp_path / "wire_memo.docx"
    src_doc.write_bytes(b"fake-doc")
    monkeypatch.setenv("DATABASE_URL", multi_at_url)
    monkeypatch.setenv("IRONJARVIS_TOKEN", "demo-daemon-tok-c11")
    monkeypatch.setenv("OPENAI_API_KEY", "demo-provider-val-c11")
    monkeypatch.setattr(legacy_docs, "word_available", lambda: True)
    spawned_env: dict[str, str] = {}

    class _FakeWordProc:
        def communicate(self, timeout=None):
            dst_docx.write_bytes(b"PK\x03\x04fake-docx")
            return f"{legacy_docs._OK_MARK}\n".encode("utf-8"), b""

    monkeypatch.setattr(
        core_procs,
        "spawn",
        lambda cmd, *, env=None, **kw: spawned_env.update(env or {}) or _FakeWordProc(),
    )
    monkeypatch.setattr(core_procs, "release", lambda _p: None)
    legacy_docs.convert_doc_to_docx(src_doc, dst_docx)
    assert "IRONJARVIS_TOKEN" not in spawned_env
    assert "OPENAI_API_KEY" not in spawned_env
    assert spawned_env.get("DATABASE_URL") == "postgresql://db.internal:5432/prod"
    assert "myP@ss'99" not in spawned_env.get("DATABASE_URL", "")

    # Track 11C RecentErrorsHandler + QueryCredentialRedactionFilter end-to-end.
    core_logging.configure_logging()
    core_logging._RECENT_ERRORS.clear()
    try:
        try:
            raise RuntimeError(f"Authorization: Bearer demo-bearer-c11 on {multi_at_url}")
        except RuntimeError:
            logging.getLogger("iron_jarvis.c11_wire").exception(
                "request failed for %s", http_multi_url
            )
        entries = core_logging.recent_errors()
        assert len(entries) == 1
        rec_msg = entries[0]["message"]
        for tok in leaked_tokens:
            assert tok not in rec_msg, f"leaked {tok!r} in RecentErrorsHandler: {rec_msg}"
        assert "key=REDACTED" in rec_msg
        assert "auth=REDACTED" in rec_msg

        # Split-arg %s redaction never crashes getMessage().
        flt = core_logging.QueryCredentialRedactionFilter()
        fmt_rec = logging.LogRecord(
            "iron_jarvis.c11_wire",
            logging.WARNING,
            __file__,
            1,
            "https://alice:%s@db.internal/app?key=%s",
            ("myP@ss'99", "demo-k-42"),
            None,
        )
        assert flt.filter(fmt_rec) is True
        rendered = fmt_rec.getMessage()
        assert "myP@ss'99" not in rendered and "demo-k-42" not in rendered
        assert "key=REDACTED" in rendered
    finally:
        core_logging._RECENT_ERRORS.clear()

    # --- Part B: Pre-stat UNC / device refusal parity across 11A + 11B ---
    unconditional_device_unc = (
        r"\\attacker.invalid\share\secret.pdf",
        r"\\?\UNC\attacker.invalid\share\secret.pdf",
        r"\\.\UNC\attacker.invalid\share\secret.pdf",
        "//./UNC/attacker.invalid/share/secret.pdf",
        r"\??\UNC\attacker.invalid\share\secret.pdf",
        r"\\.\pipe\docker_engine",
        "//./pipe/docker_engine",
    )
    for hp in unconditional_device_unc:
        assert tool_script_network_path(hp, key="target") is True, hp
        assert _network_spelling(hp) is True, hp
    # Forward-slash UNC `//host/share` is matched by tool_script on path keys and unconditionally by _network_spelling.
    fwd_unc = "//attacker.invalid/share/secret.pdf"
    assert tool_script_network_path(fwd_unc, key="path") is True
    assert _network_spelling(fwd_unc) is True
    hostile_paths = (*unconditional_device_unc, fwd_unc)
    for safe_local in (r"\\?\C:\Users\demo\ok.txt", r"\\.\C:\Users\demo\ok.txt"):
        assert tool_script_network_path(safe_local, key="target") is False
        assert _network_spelling(safe_local) is False

    good_pdf = tmp_path / "wire_ok.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    fs_probes: list[tuple[str, str]] = []
    orig_resolve = Path.resolve
    orig_is_dir = Path.is_dir
    orig_is_file = Path.is_file
    orig_stat = Path.stat

    def _is_hostile(s: str) -> bool:
        low = s.lower()
        return (
            "attacker.invalid" in low
            or low.startswith(("\\\\", "//", "\\??\\"))
            or "\\pipe\\" in low
        )

    def _spy_resolve(self: Path, *a: Any, **kw: Any) -> Path:
        if _is_hostile(str(self)):
            fs_probes.append(("resolve", str(self)))
            raise AssertionError(f"Path.resolve probed hostile path: {self}")
        return orig_resolve(self, *a, **kw)

    def _spy_is_dir(self: Path) -> bool:
        if _is_hostile(str(self)):
            fs_probes.append(("is_dir", str(self)))
            raise AssertionError(f"Path.is_dir probed hostile path: {self}")
        return orig_is_dir(self)

    def _spy_is_file(self: Path) -> bool:
        if _is_hostile(str(self)):
            fs_probes.append(("is_file", str(self)))
            raise AssertionError(f"Path.is_file probed hostile path: {self}")
        return orig_is_file(self)

    def _spy_stat(self: Path, *a: Any, **kw: Any) -> Any:
        if _is_hostile(str(self)):
            fs_probes.append(("stat", str(self)))
            raise AssertionError(f"Path.stat probed hostile path: {self}")
        return orig_stat(self, *a, **kw)

    with monkeypatch.context() as mc:
        mc.setattr(Path, "resolve", _spy_resolve)
        mc.setattr(Path, "is_dir", _spy_is_dir)
        mc.setattr(Path, "is_file", _spy_is_file)
        mc.setattr(Path, "stat", _spy_stat)

        # 1. Track 11A: MCP _office_args_wall_refusal
        outside_turn = TurnWall(ok=True, outside=True, folder_key="")
        for hp in (*hostile_paths, "file://attacker.invalid/share/secret.pdf"):
            err = mcp_server._office_args_wall_refusal(
                outside_turn, client_store.EMPTY_MAP, {"path": hp}, "", tool_name="read_pdf"
            )
            assert err != "", f"MCP must refuse {hp}"

        # 2. Track 11B: phone_send (card_words, PhoneSendTool.execute, phone_card)
        ps_plat = SimpleNamespace(engine=None, notifier=None)
        ps_ctx = ToolContext(
            workspace=tmp_path,
            session_id="s-wire",
            agent_run_id="r-wire",
            config=Config(project_root=str(tmp_path), home=str(tmp_path)),
            event_bus=EventBus(),
            engine=None,
        )
        ps_tool = PhoneSendTool(ps_plat)
        who = SimpleNamespace(channel="tg", sender_id="1", thread_id="", store=None, local_only=False)
        for hp in hostile_paths:
            assert "Send " in card_words(ps_plat, {"path": hp}, ps_ctx)
            res = asyncio.run(ps_tool.execute({"path": hp}, ps_ctx))
            assert res.ok is False and "denied" in (res.error or "").lower()
            assert phone_card(ps_plat, who, Path(hp)).ok is False

        # 3. Track 11B: daemon/routes/chat._derive_thread_documents
        chat_msgs = [
            {
                "role": "assistant",
                "toolsUsed": ["write_document"],
                "content": (
                    r"Saved \\attacker.invalid\share\a.pdf, "
                    r"`\\?\UNC\attacker.invalid\share\b.docx`, "
                    r"**\??\UNC\attacker.invalid\share\c.xlsx**, "
                    f"and `{good_pdf}`."
                ),
            }
        ]
        derived = _derive_thread_documents(chat_msgs, {"workspace_dir": r"\\attacker.invalid\share"})
        assert derived == [str(good_pdf)]

    assert fs_probes == [], f"Hostile UNC/device path probed filesystem: {fs_probes}"

    # --- Part C: Cross-track SSRF BSD inet_aton + metadata parity (11A + 11B) ---
    ssrf_hosts = (
        "127.1",
        "0177.0.0.1",
        "0x7f000001",
        "169.254.169.254",
        "0.0.0.0",
        "[::ffff:127.0.0.1]",
        "metadata.google.internal",
    )
    for host in ssrf_hosts:
        with pytest.raises(ValueError):
            validate_rag_url(f"https://{host}/v1/query", resolve_dns=False)
        assert task_door.valid_reply_to(f"https://{host}/agents/tasks/reply") is False, host
        assert comm_base.validate_channel_webhook_url("slack", f"https://{host}/services/t") is not None, host

    # Track 11A core/http.client defaults trust_env=False so ambient proxies never intercept tokens.
    seen_client_kw: list[dict[str, Any]] = []
    with monkeypatch.context() as mc:
        mc.setattr(httpx, "Client", lambda **kw: seen_client_kw.append(kw) or SimpleNamespace(**kw))
        core_http.client(timeout=5.0)
    assert seen_client_kw and seen_client_kw[0].get("trust_env") is False
    assert "verify" in seen_client_kw[0]


# =========================================================================== #
# 3. Track 11C + 11D: Desktop/Proxy, Browser UNSUPPORTED_HOSTS Parity,
#    Terminals Hardening, Dashboard 11D Pins & CI-Safe Chrome Add-on Hygiene
# =========================================================================== #


def test_c11_wire_desktop_proxy_browser_terminals_ux_and_addon_hygiene() -> None:
    # --- C11-C2: Vendored iron-proxy.mjs pure-LF + SOURCE.txt SHA-256 ---
    proxy_bytes = PROXY_MJS.read_bytes()
    assert b"\r\n" not in proxy_bytes, "iron-proxy.mjs must stay pure LF (0 CRLF)"
    proxy_sha = hashlib.sha256(proxy_bytes).hexdigest()
    assert f"sha256: {proxy_sha}" in _read_lf(PROXY_SOURCE)

    # --- C11-C8: Python browser/protocol.py <-> Chrome add-on protocol.ts & tabs.ts parity ---
    proto_ts = _read_lf(ADDON_PROTOCOL_TS)
    tabs_ts = _read_lf(ADDON_TABS_TS)
    hosts_m = re.search(r"export const UNSUPPORTED_HOSTS\s*=\s*(\[[\s\S]*?\])\s*as const;", proto_ts)
    schemes_m = re.search(r"export const UNSUPPORTED_SCHEMES\s*=\s*(\[[\s\S]*?\])\s*as const;", proto_ts)
    assert hosts_m and schemes_m
    ts_hosts = tuple(json.loads(hosts_m.group(1)))
    ts_schemes = tuple(json.loads(schemes_m.group(1)))
    assert ts_hosts == browser_protocol.UNSUPPORTED_HOSTS
    assert ts_schemes == browser_protocol.UNSUPPORTED_SCHEMES

    url_matrix = [
        ("https://chromewebstore.google.com/", "https:"),
        ("https://chromewebstore.google.com:443/detail/foo", "https:"),
        ("https://chromewebstore.google.com:8443/detail/foo", "https:"),
        ("https://chromewebstore.google.com?hl=en", "https:"),
        ("https://chromewebstore.google.com#top", "https:"),
        ("https://chromewebstore.google.com./detail/foo", "https:"),
        ("http://chromewebstore.google.com:80/detail", "http:"),
        ("https://microsoftedge.microsoft.com:443/addons", "https:"),
        ("https://chrome.google.com:443/webstore", "https:"),
        ("https://user@chromewebstore.google.com/detail", "https:"),
        ("  https://CHROMEWEBSTORE.GOOGLE.COM:443/  ", "https:"),
        ("chrome://settings", "chrome:"),
        ("javascript:alert(1)", "javascript:"),
        ("https://chromewebstore.google.com.evil.example/", ""),
        ("https://evil.example/chromewebstore.google.com", ""),
        ("https://example.com:443/page?a=1#frag", ""),
    ]
    for url, expected in url_matrix:
        assert browser_protocol.unsupported_page_scheme(url) == expected, url

    if shutil.which("node"):
        # Syntax-check desktop JS and execute C9/C10/C11 desktop security suites.
        for js_file in (MAIN_JS, PRELOAD_JS, PROXY_MJS):
            chk = subprocess.run(
                ["node", "--check", str(js_file)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            assert chk.returncode == 0, f"node --check {js_file.name} failed: {chk.stderr}"

        node_suites = [
            DESKTOP_DIR / "__tests__" / "c9-desktop-security.test.js",
            DESKTOP_DIR / "__tests__" / "c10-desktop-iron-proxy.test.js",
            DESKTOP_DIR / "__tests__" / "c11-desktop-security.test.js",
        ]
        run_node = subprocess.run(
            ["node", "--test", *(str(p) for p in node_suites)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert run_node.returncode == 0, (
            f"Desktop Node suites failed:\nSTDOUT:\n{run_node.stdout}\nSTDERR:\n{run_node.stderr}"
        )

        # Live cross-language parity check: execute tabs.ts unsupportedScheme() in Node
        # on the exact same URL matrix and assert 1:1 identity with Python.
        fn_start = tabs_ts.index("export function unsupportedScheme(")
        depth = 0
        fn_end = -1
        for idx_ch in range(tabs_ts.index("{", fn_start), len(tabs_ts)):
            ch = tabs_ts[idx_ch]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    fn_end = idx_ch + 1
                    break
        assert fn_end > fn_start
        fn_js = re.sub(
            r"^export function unsupportedScheme\(url: string\): string \{",
            "function unsupportedScheme(url) {",
            tabs_ts[fn_start:fn_end],
        )
        script = "\n".join([
            f"const UNSUPPORTED_SCHEMES = {schemes_m.group(1)};",
            f"const UNSUPPORTED_HOSTS = {hosts_m.group(1)};",
            fn_js,
            f"const urls = {json.dumps([u for u, _ in url_matrix])};",
            "console.log(JSON.stringify(urls.map(u => unsupportedScheme(u))));",
        ])
        eval_res = subprocess.run(
            ["node", "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert eval_res.returncode == 0, eval_res.stderr
        ts_results = json.loads(eval_res.stdout.strip())
        py_results = [browser_protocol.unsupported_page_scheme(u) for u, _ in url_matrix]
        assert ts_results == py_results

    # --- C11-C9 + C11-C10: Terminals bounded PipeBackend & clamped atomic resize ---
    pb = PipeBackend()
    assert pb._queue.maxsize == term_backend._PIPE_QUEUE_MAX_CHUNKS > 0
    overflow_total = pb._queue.maxsize + 40
    for i in range(overflow_total):
        pb._enqueue_chunk(f"{i:04d}\n".encode("ascii"))
    drained_lines = pb.read_nonblocking(max_bytes=4 * 1024 * 1024).decode("ascii").splitlines()
    assert len(drained_lines) == pb._queue.maxsize
    assert drained_lines[0] == "0040" and drained_lines[-1] == f"{overflow_total - 1:04d}"

    class _FailOnceBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False
            self.seen: list[tuple[int, int]] = []

        def resize(self, cols: int, rows: int) -> None:
            if self.fail:
                raise RuntimeError("pty busy")
            self.seen.append((cols, rows))

    be = _FailOnceBackend()
    tsess = TerminalSession(backend=be, cols=100, rows=30)
    assert clamp_terminal_size(-5, 9999) == (1, 500)
    tsess.resize(5000, -3)
    assert (tsess.cols, tsess.rows) == (1000, 1) and be.seen[-1] == (1000, 1)
    be.fail = True
    with pytest.raises(RuntimeError, match="pty busy"):
        tsess.resize(80, 24)
    assert (tsess.cols, tsess.rows) == (1000, 1)

    # --- Track 11D (C11-D1..C11-D14): falsifiable dashboard UX pins & copy hygiene ---
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c11-dashboard-ux.test.tsx")
    for tag in (f"C11-D{n}" for n in range(1, 15)):
        assert tag in ux_test_src, f"missing {tag} coverage in c11-dashboard-ux.test.tsx"

    for rel_comp, markers in (
        ("components/tools/EnableDialog.tsx", (".then(unlock, unlock)", "prevPlanIdRef", "genRef")),
        ("components/agents/world/TeamEditor.tsx", ("trackedProject", "staleData")),
        ("components/agents/mission/RoomTranscript.tsx", ("useDaemonEpoch", "errorRef")),
        ("components/RehearsalReport.tsx", ("useDaemonEpoch", "activeIdRef")),
        ("components/settings/MaintenanceCard.tsx", ("busyRef.current",)),
        ("lib/useEvents.ts", ("CONNECT_STALE_MS", "isConnecting(")),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing Track 11D marker {marker!r} in {rel_comp}"

    spaced_dash_rx = re.compile(r"\s[\u2014\u2013]\s")
    block_comment_rx = re.compile(r"/\*.*?\*/", re.DOTALL)
    for polished_rel in (
        "components/SessionFeedback.tsx",
        "components/agents/world/TeamEditor.tsx",
        "components/ReviewPanel.tsx",
    ):
        src = _read_lf(DASHBOARD_DIR / polished_rel)
        no_blocks = block_comment_rx.sub("", src)
        code_only = "\n".join(ln for ln in no_blocks.splitlines() if not ln.lstrip().startswith("//"))
        assert not spaced_dash_rx.search(code_only), f"spaced em/en dash found in {polished_rel}"

    # --- ANTI-CI-SURPRISE Chrome add-on git hygiene ---
    # NEVER assert `not (ADDON_DIR / "node_modules").exists()` or `not (ADDON_DIR / "dist").exists()`
    # because `.github/workflows/release.yml` installs `extensions/chrome/node_modules` before pytest.
    gitignore_lines = {ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()}
    assert "node_modules/" in gitignore_lines
    assert "dist/" in gitignore_lines

    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        tracked = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert tracked.returncode == 0
        assert tracked.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be tracked: {tracked.stdout}"
        )
