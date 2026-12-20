"""ACP protocol compliance and agy 1.6+ UX improvements for Antigravity in Build › Code.

Pins every ACP compliance fix in ``hosted/acp.py`` and ``hosted/antigravity.py``
plus the agy 1.6.1 capabilities measured against the real binary (scratch home,
local stand-in Gemini API):

* ``initialize`` validates ``protocolVersion`` compatibility and retains
  ``agent_capabilities`` / ``session_capabilities``.
* ``session/update`` notifications are scoped by ``sessionId`` in ``AcpDriver``.
* ``session/new`` normalizes relative ``cwd`` paths to absolute paths per ACP.
* ``session/cancel`` answers pending permission requests with ACP
  ``{outcome: {outcome: "cancelled"}}`` and pending elicitations with
  ``{action: "cancel"}``.
* ``usage_update`` feeds Antigravity's live context window fill into the turn's
  ``usage`` event (``context: {used, window}``).
* ``current_mode_update`` syncs Antigravity's autonomous mode switches without
  clobbering Full access or custom agent modes.
* Live steering marks notes read on clean completion even when agy 1.6+ does
  not echo ``user_message_chunk`` (while keeping echo detection and returning
  cancelled/refused notes to the box).
* ``elicitation/create`` supports standard JSON Schema ``enum`` / ``enumNames``.
* ``update_steps`` tool calls emit normalized ``plan`` events for the Plan card.
* Multi-edit ``edit_file`` (``Edits``), ``read_file`` ``StartLine``, and
  Antigravity's PascalCase tool args render diffs, line links, and rich titles.
* Whole-session branching via ACP ``session/fork`` + ``session/close`` (and
  graceful refusal on older agy without ``sessionCapabilities.fork``).
* Typed ``/model`` and ``/effort`` commands in Build › Code for Antigravity.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import antigravity as A
from iron_jarvis.hosted import branching as BR
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted import typed as T
from iron_jarvis.hosted.driver import ControlRefused
from iron_jarvis.hosted.events import EventLog
from tests._build_app_helpers_v1409 import client, stop_all


class _Wire:
    def __init__(self) -> None:
        self.out: list[dict] = []

    async def write(self, obj: dict) -> None:
        self.out.append(obj)

    def prompts(self) -> list[dict]:
        return [m for m in self.out if m.get("method") == "session/prompt"]


def _driver(wire: _Wire, *, mode: str = A.OWN, cwd: str = "", on_mode=None):
    events: list[dict] = []
    asks: list = []
    read_refs: list[str] = []
    d = A.AntigravityDriver(
        write=wire.write,
        emit=events.append,
        ask=asks.append,
        on_session_id=lambda _s: None,
        mode=mode,
        cwd=cwd,
    )
    d.session_id = "sess-active"
    d.steer_read = read_refs.append
    d.on_mode = on_mode
    return d, events, asks, read_refs


# --------------------------------------------------------------------------- #
# 1. ACP initialize protocolVersion negotiation & session_capabilities
# --------------------------------------------------------------------------- #
def test_initialize_refuses_incompatible_protocol_version():
    async def go() -> None:
        wire = _Wire()
        d, _events, _asks, _reads = _driver(wire)
        task = asyncio.ensure_future(d.initialize())
        await asyncio.sleep(0)
        rid = wire.out[0]["id"]
        d.on_message({
            "jsonrpc": "2.0",
            "id": rid,
            "result": {"protocolVersion": 99, "agentCapabilities": {}},
        })
        with pytest.raises(ControlRefused, match="protocol version 99"):
            await task

    asyncio.run(go())


def test_initialize_keeps_session_capabilities_and_normalizes_relative_cwd(tmp_path):
    async def go() -> None:
        wire = _Wire()
        d, _events, _asks, _reads = _driver(wire, cwd="relative/subdir")
        d.session_id = ""
        task = asyncio.ensure_future(d.open(session_id="", resume=False))
        await asyncio.sleep(0)
        init_req = wire.out[0]
        assert init_req["method"] == "initialize"
        d.on_message({
            "jsonrpc": "2.0",
            "id": init_req["id"],
            "result": {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "loadSession": True,
                    "sessionCapabilities": {"resume": {}, "fork": {}, "close": {}},
                    "mcpCapabilities": {"http": True},
                    "promptCapabilities": {"image": True},
                },
            },
        })
        await asyncio.sleep(0)
        new_req = wire.out[1]
        assert new_req["method"] == "session/new"
        assert os.path.isabs(new_req["params"]["cwd"])
        assert "fork" in d.session_capabilities and "close" in d.session_capabilities
        d.on_message({
            "jsonrpc": "2.0",
            "id": new_req["id"],
            "result": {"sessionId": "s-1"},
        })
        await task

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 2. session/update sessionId scoping
# --------------------------------------------------------------------------- #
def test_session_updates_for_another_session_id_are_ignored():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, _reads = _driver(wire)
        await d.send_user("hello", [])
        # Notification from a forked session must not bleed into active session.
        d.on_message({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-other",
                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "LEAK"}},
            },
        })
        d.on_message({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-other",
                "update": {"sessionUpdate": "usage_update", "used": 999999, "size": 1048576},
            },
        })
        assert not events
        assert getattr(d, "seen_context", None) is None

        # Active session's update IS processed.
        d.on_message({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-active",
                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OK"}},
            },
        })
        assert [e.get("delta") for e in events if e.get("type") == "text"] == ["OK"]

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 3. ACP cancelled outcome on Stop
# --------------------------------------------------------------------------- #
def test_stop_answers_permission_and_question_with_acp_cancel_semantics():
    async def go() -> None:
        wire = _Wire()
        d, _events, asks, _reads = _driver(wire)
        await d.send_user("do it", [])
        d.on_message({
            "jsonrpc": "2.0",
            "id": "p1",
            "method": "session/request_permission",
            "params": {
                "sessionId": "sess-active",
                "toolCall": {"toolCallId": "tc1", "name": "run_command", "kind": "execute",
                             "rawInput": {"CommandLine": "echo hi"}},
                "options": [
                    {"optionId": "allow", "kind": "allow_once"},
                    {"optionId": "deny", "kind": "reject_once"},
                ],
            },
        })
        d.on_message({
            "jsonrpc": "2.0",
            "id": "q1",
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "Pick one",
                "requestedSchema": {
                    "type": "object",
                    "properties": {"q1": {"title": "Color?", "oneOf": [{"const": "1", "title": "Red"}]}},
                },
            },
        })
        perm_ask, q_ask = asks[0], asks[1]
        # Normal user Deny/Skip uses reject_once / decline.
        assert d.prepare_answer(perm_ask, "deny", "", None)["result"] == {
            "outcome": {"outcome": "selected", "optionId": "deny"}
        }
        assert d.prepare_answer(q_ask, "deny", "", None)["result"] == {"action": "decline"}

        # During Stop (_interrupting=True), ACP requires cancelled / cancel.
        d.stopping()
        assert d.prepare_answer(perm_ask, "deny", "", None)["result"] == {
            "outcome": {"outcome": "cancelled"}
        }
        assert d.prepare_answer(q_ask, "deny", "", None)["result"] == {"action": "cancel"}

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 4. ACP usage_update -> live context meter
# --------------------------------------------------------------------------- #
def test_usage_update_attaches_live_context_fill_to_turn_usage():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, _reads = _driver(wire)
        await d.send_user("hi", [])
        rid = wire.prompts()[0]["id"]
        d.on_message({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-active",
                "update": {"sessionUpdate": "usage_update", "used": 4200, "size": 1048576},
            },
        })
        d.on_message({
            "jsonrpc": "2.0",
            "id": rid,
            "result": {"stopReason": "end_turn", "usage": {"inputTokens": 4000, "outputTokens": 200}},
        })
        await asyncio.sleep(0)
        usage = next(e for e in events if e["type"] == "usage")
        assert usage["context"] == {"used": 4200, "window": 1048576}

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 5. ACP current_mode_update -> live mode sync
# --------------------------------------------------------------------------- #
def test_current_mode_update_syncs_mode_without_overwriting_full_or_agent():
    seen: list[str] = []
    wire = _Wire()
    d, _events, _asks, _reads = _driver(wire, mode=A.OWN, on_mode=seen.append)
    d.on_message({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "sess-active", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "plan"}},
    })
    assert d.mode == "plan" and seen == ["plan"]
    d.on_message({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "sess-active", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "accept-edits"}},
    })
    assert d.mode == "edits" and seen == ["plan", "edits"]

    # Full access and custom agents run under ACP mode "default": never downgraded.
    d.mode = "full"
    seen.clear()
    d.on_message({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "sess-active", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "default"}},
    })
    assert d.mode == "full" and seen == []

    d.mode = "agent:tax-reviewer"
    d.on_message({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "sess-active", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "default"}},
    })
    assert d.mode == "agent:tax-reviewer" and seen == []


async def test_mode_from_tool_persists_to_session_row(tmp_path):
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    row = store.create(svc.engine, harness="antigravity", folder=str(tmp_path), mode="own")
    live = S.LiveSession(row.id, "antigravity", EventLog(svc.home, row.id))
    svc._mode_from_tool(live, "plan")
    for _ in range(50):
        await asyncio.sleep(0.02)
        if store.get(svc.engine, row.id).mode == "plan":
            break
    assert store.get(svc.engine, row.id).mode == "plan"
    await stop_all(app)


# --------------------------------------------------------------------------- #
# 6. Live steering on agy 1.6+ (no user_message_chunk echo)
# --------------------------------------------------------------------------- #
def test_steer_without_user_message_chunk_echo_marks_notes_read_on_clean_finish():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, reads = _driver(wire)
        await d.send_user("first task", [])
        await d.steer("n1", "also do X", [])
        await d.steer("n2", "and Y", [])
        r1, r2, r3 = (p["id"] for p in wire.prompts())
        # agy 1.6+ supersedes r1 and r2 with end_turn and emits NO user_message_chunk.
        d.on_message({"jsonrpc": "2.0", "id": r1, "result": {"stopReason": "end_turn"}})
        d.on_message({"jsonrpc": "2.0", "id": r2, "result": {"stopReason": "end_turn"}})
        await asyncio.sleep(0)
        assert "n1" in reads and d.turn_open
        d.on_message({"jsonrpc": "2.0", "id": r3, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 10}}})
        await asyncio.sleep(0)
        assert reads == ["n1", "n2"]
        assert d.unread_steers() == []
        assert [e["stop"] for e in events if e["type"] == "done"] == ["completed"]

    asyncio.run(go())


def test_steer_cancelled_by_stop_stays_unread_for_composer_return():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, reads = _driver(wire)
        await d.send_user("first task", [])
        await d.steer("n1", "also do X", [])
        r1, r2 = (p["id"] for p in wire.prompts())
        d.on_message({"jsonrpc": "2.0", "id": r1, "result": {"stopReason": "end_turn"}})
        d.stopping()
        d.on_message({"jsonrpc": "2.0", "id": r2, "result": {"stopReason": "cancelled"}})
        await asyncio.sleep(0)
        assert reads == []
        assert d.unread_steers() == ["n1"]
        assert [e["stop"] for e in events if e["type"] == "done"] == ["interrupted"]

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 7. elicitation/create enum + enumNames support
# --------------------------------------------------------------------------- #
def test_form_questions_supports_json_schema_enum_and_enum_names():
    schema = {
        "type": "object",
        "properties": {
            "q1": {"type": "string", "title": "Mode?", "enum": ["a", "b"], "enumNames": ["Alpha", "Beta"]},
            "q2": {"type": "array", "title": "Tags?", "items": {"type": "string", "enum": ["x", "y"]}},
        },
    }
    qs = A.form_questions(schema)
    assert [o["label"] for o in qs[0]["options"]] == ["Alpha", "Beta"]
    assert A.form_answer(qs, {"Mode?": "Beta", "Tags?": ["x", "y"]}) == {"q1": "b", "q2": ["x", "y"]}


# --------------------------------------------------------------------------- #
# 8. Live Plan card from update_steps & rich tool rendering
# --------------------------------------------------------------------------- #
def test_update_steps_emits_plan_events_without_duplicates():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, _reads = _driver(wire)
        await d.send_user("plan it", [])
        steps_1 = [{"title": "Inspect code", "status": "done"}, {"title": "Patch bug", "status": "in_progress"},
                   {"title": "Run tests", "status": "pending"}]
        u1 = {
            "sessionUpdate": "tool_call",
            "toolCallId": "u1",
            "name": "update_steps",
            "status": "in_progress",
            "kind": "other",
            "rawInput": {"steps": steps_1},
        }
        d._on_update(u1)
        # Completing the same tool call with identical steps should not emit a duplicate plan.
        d._on_update({**u1, "sessionUpdate": "tool_call_update", "status": "completed"})
        plans = [e for e in events if e["type"] == "plan"]
        assert len(plans) == 1
        assert plans[0]["steps"] == [
            {"text": "Inspect code", "status": "completed"},
            {"text": "Patch bug", "status": "in_progress"},
            {"text": "Run tests", "status": "pending"},
        ]
        tool_ev = next(e for e in events if e["type"] == "tool")
        assert tool_ev["kind"] == "todo" and tool_ev["title"] == "Update the plan"

    asyncio.run(go())


def test_rich_antigravity_tool_normalization_and_titles():
    async def go() -> None:
        wire = _Wire()
        d, events, _asks, _reads = _driver(wire)
        await d.send_user("work", [])

        # Multi-edit edit_file produces unified diff for every hunk.
        d._on_update({
            "sessionUpdate": "tool_call",
            "toolCallId": "e1",
            "name": "edit_file",
            "status": "completed",
            "kind": "edit",
            "rawInput": {
                "Path": "/C:/repo/app.py",
                "Edits": [
                    {"Target": "old_one", "Replacement": "new_one"},
                    {"Target": "old_two", "Replacement": "new_two"},
                ],
            },
        })
        edit_ev = next(e for e in events if e.get("item") == "e1")
        assert edit_ev["path"] == "C:/repo/app.py"
        assert "-old_one" in edit_ev["diff"] and "+new_one" in edit_ev["diff"]
        assert "-old_two" in edit_ev["diff"] and "+new_two" in edit_ev["diff"]

        # read_file StartLine maps to line for open-in-editor.
        d._on_update({
            "sessionUpdate": "tool_call",
            "toolCallId": "r1",
            "name": "read_file",
            "status": "completed",
            "kind": "read",
            "rawInput": {"Path": "C:/repo/app.py", "StartLine": 42},
        })
        read_ev = next(e for e in events if e.get("item") == "r1")
        assert read_ev["line"] == 42 and read_ev["title"] == "Read app.py"

        # PascalCase args for grep_search / read_url_content / run_workflow / swarm.
        d._on_update({
            "sessionUpdate": "tool_call", "toolCallId": "g1", "name": "grep_search",
            "status": "completed", "kind": "search", "rawInput": {"Query": "session/fork"},
        })
        assert next(e for e in events if e.get("item") == "g1")["title"] == "Search for session/fork"

        d._on_update({
            "sessionUpdate": "tool_call", "toolCallId": "w1", "name": "read_url_content",
            "status": "completed", "kind": "fetch", "rawInput": {"Url": "https://example.com/spec"},
        })
        assert next(e for e in events if e.get("item") == "w1")["title"] == "Fetch https://example.com/spec"

        d._on_update({
            "sessionUpdate": "tool_call", "toolCallId": "wf1", "name": "run_workflow",
            "status": "completed", "kind": "other", "rawInput": {"Description": "Audit modules"},
        })
        wf_ev = next(e for e in events if e.get("item") == "wf1")
        assert wf_ev["kind"] == "task" and wf_ev["title"] == "Run workflow: Audit modules"

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# 9. Antigravity branching (session/fork + session/close)
# --------------------------------------------------------------------------- #
async def test_antigravity_branches_via_session_fork_and_refuses_when_older_agy_lacks_fork(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    row = store.create(svc.engine, harness="antigravity", folder=str(work), harness_session_id="agy-old")
    calls: list[tuple] = []

    class _FakeAgy:
        mcp_servers: list = []
        session_capabilities: dict = {"fork": {}, "close": {}}
        _loading = False

        def acp_cwd(self):
            return str(work)

        async def request(self, method, params=None):
            calls.append((method, params, self._loading))
            if method == "session/fork":
                return {"sessionId": "agy-new"}
            return {}

    fake = _FakeAgy()

    async def _running(_svc, _row, _live):
        return svc._live(_row), fake

    monkeypatch.setattr(BR, "_running_driver", _running)
    try:
        async with client(app) as c:
            view = (await c.get(f"/build/app/sessions/{row.id}")).json()
            assert {k: view["branch"][k] for k in ("fork", "fork_at", "rewind", "at")} == {
                "fork": True, "fork_at": False, "rewind": False, "at": [],
            }
            r = await c.post(f"/build/app/sessions/{row.id}/fork", json={})
            assert r.status_code == 201, r.text
            assert r.json()["session"]["harness_session_id"] == "agy-new"
            assert calls[0] == ("session/fork", {"sessionId": "agy-old", "cwd": str(work), "mcpServers": []}, True)
            assert calls[1][0] == "session/close" and calls[1][1] == {"sessionId": "agy-new"}

            # Older agy (1.5.x) without sessionCapabilities.fork refuses cleanly in words.
            fake.session_capabilities = {"resume": {}, "close": {}}
            r2 = await c.post(f"/build/app/sessions/{row.id}/fork", json={})
            assert r2.status_code == 409 and r2.json()["code"] == "not_offered"
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 10. Typed /model and /effort commands for Antigravity
# --------------------------------------------------------------------------- #
def test_antigravity_menu_offers_model_and_effort_and_typed_builtin_recognizes_them(tmp_path):
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    names = [r["name"] for r in svc.commands_for(A.HARNESS)]
    assert names[:2] == ["model", "effort"]
    assert T.typed_builtin("antigravity", "/model gemini-4-neon", []) == ("model", "gemini-4-neon")
    assert T.typed_builtin("antigravity", "/effort high", []) == ("effort", "high")
    assert T.typed_builtin("antigravity", "/compact", []) is None
