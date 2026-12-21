"""C5 regression tests: PC Chat controls for Coding Sessions, Team Missions,
and the Agent Assignment Queue without breaking phone-only ``NOT_ON_PHONE``."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.comm.prompts import PendingPromptStore
from iron_jarvis.core.models import PermissionMode
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import phone_code as PC
from iron_jarvis.providers.failure_words import phone_surface
from iron_jarvis.settings import records_build as RB
from iron_jarvis.tools.base import Reversibility, ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "workspace"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        session_id="chat",
        agent_run_id="chat-c5",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        turn_id="turn-c5",
    )
    return app, platform, ctx, ws


# --------------------------------------------------------------------------- #
# 1. Phone-only tools remain strictly phone-only (NOT_ON_PHONE intact)
# --------------------------------------------------------------------------- #


def test_phone_code_tools_still_return_not_on_phone_from_pc_chat(desk):
    _app, platform, ctx, _ws = desk
    for name, args in (
        ("code_start", {"folder": "shop", "words": "fix bug"}),
        ("code_list", {}),
        ("code_carry_on", {"words": "also add tests"}),
    ):
        tool = platform.registry.get(name)
        assert tool is not None, name
        res = asyncio.run(tool.execute(args, ctx))
        assert not res.ok
        assert res.error == PC.NOT_ON_PHONE, (name, res.error)


# --------------------------------------------------------------------------- #
# 2. Arming in PC Chat via build_tools_for (and question guard + phone guard)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text, expected",
    [
        ("open Claude Code in D:\\code\\shop", {"coding_session_start", "coding_session_list"}),
        ("start a coding session in my repo", {"coding_session_start", "coding_session_list"}),
        ("launch Codex in D:\\code\\shop", {"coding_session_start", "coding_session_list"}),
        ("steer the running Claude Code session to add unit tests", {"coding_session_steer", "coding_session_list"}),
        ("start a mission with my team to audit the docs", {"mission_start", "mission_list"}),
        ("launch a team mission for Q4 cleanup", {"mission_start", "mission_list"}),
        ("unblock the failed assignment", {"assignment_manage", "assignment_list"}),
        ("cancel assignment asg_123 in the assignment queue", {"assignment_manage", "assignment_list"}),
    ],
)
def test_pc_chat_arms_coding_mission_and_assignment_tools(text, expected):
    armed = set(RB.build_tools_for(text))
    assert expected <= armed, (text, armed)


@pytest.mark.parametrize(
    "text, reader, forbidden",
    [
        ("what coding sessions are open?", "coding_session_list", {"coding_session_start", "coding_session_steer"}),
        ("list my active coding sessions", "coding_session_list", {"coding_session_start", "coding_session_steer"}),
        ("how is my team mission going?", "mission_list", {"mission_start"}),
        ("list my missions", "mission_list", {"mission_start"}),
        ("what's blocked in my assignment queue?", "assignment_list", {"assignment_manage"}),
        ("show queued assignments", "assignment_list", {"assignment_manage"}),
    ],
)
def test_questions_and_list_requests_arm_only_readers(text, reader, forbidden):
    armed = set(RB.build_tools_for(text))
    assert reader in armed, (text, armed)
    assert not (armed & forbidden), (text, armed)


def test_pc_coding_tools_are_not_armed_during_phone_turn(desk):
    _app, platform, _ctx, _ws = desk
    who = PC.Asking(
        channel="tg",
        sender_id="777",
        reply_to="777",
        store=PendingPromptStore(platform.engine),
    )
    tok = PC.set_asking(who)
    try:
        with phone_surface():
            armed = set(RB.build_tools_for("open Claude Code in D:\\code\\shop"))
            assert not (armed & set(RB.PC_CODE_TOOLS)), armed
    finally:
        PC.reset_asking(tok)


def test_pc_chat_tools_are_wired_into_stream_lane_and_have_proper_permissions(desk):
    _app, platform, _ctx, _ws = desk
    d = SimpleNamespace(platform=platform)
    stream_code = CT.settings_ask_tools(d, "open Claude Code in D:\\code\\shop", [], [])
    assert {"coding_session_start", "coding_session_list"} <= set(stream_code)
    stream_mission = CT.settings_ask_tools(d, "start a mission with my team", [], [])
    assert {"mission_start", "mission_list"} <= set(stream_mission)
    stream_asg = CT.settings_ask_tools(d, "what's blocked in my assignment queue?", [], [])
    assert "assignment_list" in stream_asg
    assert "assignment_manage" not in stream_asg

    readers = ("coding_session_list", "mission_list", "assignment_list")
    writers = ("coding_session_start", "coding_session_steer", "mission_start", "assignment_manage")
    for name in readers:
        tool = platform.registry.get(name)
        assert tool is not None, name
        assert tool.reversibility == Reversibility.READONLY, name
        assert platform.permissions.mode_for(tool.perm_key()) == PermissionMode.ALLOW, name
    for name in writers:
        tool = platform.registry.get(name)
        assert tool is not None, name
        assert tool.reversibility != Reversibility.READONLY, name
        assert platform.permissions.mode_for(tool.perm_key()) == PermissionMode.ASK, name


# --------------------------------------------------------------------------- #
# 3. Real tool execution: Coding Sessions, Team Missions, Assignment Queue
# --------------------------------------------------------------------------- #


def test_coding_session_start_list_and_safety_guards(desk):
    _app, platform, ctx, ws = desk
    start_tool = platform.registry.get("coding_session_start")
    list_tool = platform.registry.get("coding_session_list")
    assert start_tool is not None and list_tool is not None

    # Refuses Full access directly from chat
    bad_mode = asyncio.run(start_tool.execute({"folder": str(ws), "mode": "full"}, ctx))
    assert not bad_mode.ok and "Full access" in (bad_mode.error or "")

    # Refuses UNC / network paths by text
    bad_unc = asyncio.run(start_tool.execute({"folder": "\\\\server\\share\\repo"}, ctx))
    assert not bad_unc.ok and "network" in (bad_unc.error or "").lower()

    # Creates a real Chat › Code session on PC and lists it
    started = asyncio.run(start_tool.execute({"folder": str(ws), "title": "Fix contact form", "branch": False}, ctx))
    assert started.ok, started.error
    sid = started.data["session_id"]
    assert started.data["kind"] == "chat_code"

    listed = asyncio.run(list_tool.execute({}, ctx))
    assert listed.ok, listed.error
    assert sid in listed.output
    assert any(s["session_id"] == sid for s in listed.data["sessions"])


def test_coding_session_start_and_steer_build_code_tool(desk, monkeypatch):
    _app, platform, ctx, ws = desk
    from iron_jarvis.hosted import service as HS
    from iron_jarvis.hosted import store as HSTORE

    calls = {"created": [], "turns": [], "steers": []}

    class _FakeSvc:
        live = {
            "hs_demo": SimpleNamespace(
                turn=SimpleNamespace(running=True, ending=False),
            )
        }

        async def create(self, body):
            calls["created"].append(body)
            return {"id": "hs_demo", "harness": body["harness"], "folder": body["folder"]}

        async def start_turn(self, sid, text, turn_id):
            calls["turns"].append((sid, text))
            return {"turn_id": turn_id}

        async def steer(self, sid, text):
            calls["steers"].append((sid, text))
            return {"ok": True}

        async def list_sessions(self, archived=False):
            return {
                "sessions": [
                    {
                        "id": "hs_demo",
                        "harness": "claude-code",
                        "folder": str(ws),
                        "title": "Demo",
                        "running": True,
                        "waiting": False,
                    }
                ]
            }

    monkeypatch.setattr(HS, "service_for", lambda _p: _FakeSvc())
    monkeypatch.setattr(HSTORE, "get", lambda _eng, sid: SimpleNamespace(id=sid) if sid == "hs_demo" else None)

    start_tool = platform.registry.get("coding_session_start")
    steer_tool = platform.registry.get("coding_session_steer")
    list_tool = platform.registry.get("coding_session_list")

    res = asyncio.run(
        start_tool.execute({"tool": "Claude Code", "folder": str(ws), "prompt": "fix the tests"}, ctx)
    )
    assert res.ok, res.error
    assert calls["created"][0]["harness"] == "claude-code"
    assert calls["turns"] == [("hs_demo", "fix the tests")]

    steered = asyncio.run(
        steer_tool.execute({"session_id": "hs_demo", "message": "also check edge cases"}, ctx)
    )
    assert steered.ok, steered.error
    assert calls["steers"] == [("hs_demo", "also check edge cases")]

    listed = asyncio.run(list_tool.execute({}, ctx))
    assert listed.ok and "claude-code" in listed.output and "hs_demo" in listed.output


def test_mission_start_and_inspect_from_pc_chat(desk, monkeypatch):
    _app, platform, ctx, ws = desk
    start_tool = platform.registry.get("mission_start")
    list_tool = platform.registry.get("mission_list")
    assert start_tool is not None and list_tool is not None

    # Avoid executing a real background LLM call in this unit test; keep session creation real.
    async def _noop_run(_sid):
        return None

    monkeypatch.setattr(platform.orchestrator, "run_session", _noop_run)

    started = asyncio.run(
        start_tool.execute({"objective": "Audit the quarterly reports", "folder": str(ws)}, ctx)
    )
    assert started.ok, started.error
    sid = started.data["session_id"]

    listed = asyncio.run(list_tool.execute({}, ctx))
    assert listed.ok, listed.error
    assert sid in listed.output
    assert "Audit the quarterly reports" in listed.output

    inspected = asyncio.run(list_tool.execute({"session_id": sid}, ctx))
    assert inspected.ok, inspected.error
    assert sid in inspected.output
    assert inspected.data["mission"]["session"]["objective"] == "Audit the quarterly reports"


def test_assignment_list_and_manage_roundtrip(desk):
    _app, platform, ctx, _ws = desk
    list_tool = platform.registry.get("assignment_list")
    manage_tool = platform.registry.get("assignment_manage")
    assert list_tool is not None and manage_tool is not None

    # Add a queued item through assignment_manage
    added = asyncio.run(
        manage_tool.execute(
            {"action": "add", "agent": "builder", "task": "Clean up stale fixtures", "reason": "housekeeping"},
            ctx,
        )
    )
    assert added.ok, added.error
    aid = added.data["assignment"]["id"]

    # Force it into blocked state via store's 3-strike path to test blocked inspection + unblock
    store = platform.assignments
    for strike in range(3):
        claimed = store.claim_next("builder")
        assert claimed is not None
        aid = claimed.id
        store.finish(aid, ok=False, error="disk full")
        if strike < 2:
            retried = store.retry(aid)
            assert retried is not None
            aid = retried.id
    blocked_list = asyncio.run(list_tool.execute({"status": "blocked"}, ctx))
    assert blocked_list.ok, blocked_list.error
    assert blocked_list.data["count"] == 1
    assert aid in blocked_list.output
    assert "disk full" in blocked_list.output

    # Unblock it
    unblocked = asyncio.run(manage_tool.execute({"action": "unblock", "assignment_id": aid}, ctx))
    assert unblocked.ok, unblocked.error
    assert unblocked.data["assignment"]["status"] == "queued"

    # Cancel it
    cancelled = asyncio.run(manage_tool.execute({"action": "cancel", "assignment_id": aid}, ctx))
    assert cancelled.ok, cancelled.error
    assert cancelled.data["assignment"]["status"] == "cancelled"
