"""Focused regression tests for AcpDriver streaming/tool updates/MCP token
exclusion and sticky restart_needed clearing on Antigravity, OpenCode, and Grok."""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.hosted import acp
from iron_jarvis.hosted import antigravity as AG
from iron_jarvis.hosted import events as E
from iron_jarvis.hosted import grok as GR
from iron_jarvis.hosted import opencode as OC
from iron_jarvis.hosted.driver import ControlRefused


def _acp_driver(cls=OC.OpenCodeDriver, *, mode: str = "ask", emitted: list[dict] | None = None):
    out = emitted if emitted is not None else []

    async def write(_obj: dict) -> None:
        pass

    d = cls(write=write, emit=out.append, ask=lambda _a: None, on_session_id=lambda _s: None, mode=mode)
    d.session_id = "ses-test"
    d.turn_open = True
    return d, out


def test_acp_chunked_text_accumulation_bounds_tail_and_accepts_legacy_str(monkeypatch):
    monkeypatch.setattr(acp, "TEXT_CHARS", 20)
    d, emitted = _acp_driver()

    for ch in "abcdefghijklmnopqrstuvwxyz":
        d._on_update({"sessionUpdate": "agent_message_chunk", "messageId": "m1",
                      "content": {"type": "text", "text": ch}})
    # Chunks stay in a list rather than O(N^2) single-string concat per token.
    key = next(iter(d._texts))
    assert isinstance(d._texts[key], list)

    d._close_text()
    done = [e for e in emitted if e["type"] == "text_done"]
    assert len(done) == 1 and done[0]["text"] == "ghijklmnopqrstuvwxyz"
    assert d._texts == {} and d._text_lens == {}

    # Restore compatibility with a legacy snapshot whose _texts entry was a str.
    d.restore({"_texts": {"legacy-m": "0123456789abcdefghijklmno"}, "_text_open": "legacy-m"})
    d._append_text("legacy-m", "PQR")
    d._close_text()
    assert [e["text"] for e in emitted if e["type"] == "text_done"][-1] == "89abcdefghijklmnoPQR"


async def test_acp_tool_update_sets_partial_calls_with_full_keeps_tail_and_runs_at_4hz(tmp_path, monkeypatch):
    assert acp.UPDATE_EVERY_S == 0.25

    now = [10.0]

    class _Loop:
        def time(self) -> float:
            return now[0]

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: _Loop())

    d, emitted = _acp_driver()
    long_in = {"command": "pytest", "extra": "a" * 500}
    long_live_out = "LIVE_HEAD\n" + ("m" * 4000) + "\nLIVE_TAIL_LINE"
    long_final_out = "FINAL_HEAD\n" + ("z" * 4000) + "\nFINAL_EXIT_ERROR_1"

    # Initial tool_call (first=True): running without partial.
    d._on_update({
        "sessionUpdate": "tool_call",
        "toolCallId": "tc-1",
        "title": "bash",
        "kind": "execute",
        "status": "in_progress",
        "rawInput": long_in,
        "parentToolCallId": "helper-root",
    })
    assert emitted[-1]["status"] == "running" and "partial" not in emitted[-1]
    assert emitted[-1]["parent"] == "helper-root"

    # First running update at t=10.0: emitted with partial=True and tail-clipped output.
    d._on_update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-1",
        "status": "in_progress",
        "rawOutput": {"output": long_live_out},
    })
    u1 = emitted[-1]
    assert u1["partial"] is True and u1["status"] == "running" and u1["parent"] == "helper-root"
    assert u1["output"].startswith("…") and u1["output"].endswith("LIVE_TAIL_LINE")
    assert len(u1["output"]) == E.OUTPUT_CHARS

    # Update 0.10s later (< 0.25s): throttled.
    now[0] = 10.10
    before = len(emitted)
    d._on_update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-1",
        "status": "in_progress",
        "rawOutput": {"output": long_live_out + "\nTHROTTLED"},
    })
    assert len(emitted) == before

    # Update 0.26s later (>= 0.25s, 4 Hz): emitted with partial=True.
    now[0] = 10.26
    d._on_update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-1",
        "status": "in_progress",
        "rawOutput": {"output": long_live_out + "\nSECOND_TICK"},
    })
    assert len(emitted) == before + 1
    assert emitted[-1]["partial"] is True and emitted[-1]["output"].endswith("SECOND_TICK")

    # Verify coalesce_into replaces consecutive partial updates instead of growing unboundedly.
    coalesced: list[dict] = []
    for ev in emitted:
        E.coalesce_into(coalesced, {**ev, "turn": "t1"})
    assert len([e for e in coalesced if e.get("partial")]) == 1

    # Completed update: calls with_full(), keeps tail on screen, and stores full text in EventLog.
    d._on_update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-1",
        "status": "failed",
        "rawOutput": {"output": long_final_out},
    })
    done = emitted[-1]
    assert done["status"] == "failed" and "partial" not in done and done["parent"] == "helper-root"
    assert done["more"] is True and done["input_chars"] > E.INPUT_CHARS and done["output_chars"] == len(long_final_out)
    assert done["output"].startswith("…") and done["output"].endswith("FINAL_EXIT_ERROR_1")
    assert "LIVE_HEAD" not in done["output"] and "FINAL_HEAD" not in done["output"]
    assert E.FULL_KEY in done

    log = E.EventLog(tmp_path, "acp-s1")
    # Flush running rows first: EventLog._partial_logged keeps only the first partial row.
    for ev in emitted[:-1]:
        log.append(ev)
    log.flush()
    mid_rows, _, _ = log.read()
    assert len([r for r in mid_rows if r.get("partial")]) == 1

    log.append(done)
    log.close()
    assert E.FULL_KEY not in done
    kept = log.item_text("tc-1")
    assert kept is not None
    assert kept["output"] == long_final_out
    assert "a" * 500 in kept["input"]
    assert "tc-1" not in d._tools and "tc-1" not in d._tool_parent


def test_acp_state_excludes_mcp_servers_with_bearer_tokens():
    fake_token = "ij-test-mcp-placeholder-not-a-secret-0001"
    servers = [{
        "type": "http",
        "name": "iron-jarvis-code",
        "url": "http://127.0.0.1:8787/mcp",
        "headers": [{"name": "Authorization", "value": f"Bearer {fake_token}"}],
    }]
    for cls, mode in ((acp.AcpDriver, "ask"), (OC.OpenCodeDriver, "ask"),
                      (GR.GrokDriver, "ask"), (AG.AntigravityDriver, "own")):
        d, _ = _acp_driver(cls, mode=mode)
        d.mcp_servers = list(servers)
        blob = d.state()
        assert "mcp_servers" not in blob, cls.__name__
        assert fake_token not in json.dumps(blob), cls.__name__


async def test_mode_round_trip_clears_sticky_restart_needed():
    # Antigravity: own -> full -> own clears restart_needed without redundant RPC.
    calls: list[dict] = []

    async def record(method: str, params: dict | None = None, timeout: float | None = None):
        calls.append({"method": method, "params": params})
        return {}

    ag, _ = _acp_driver(AG.AntigravityDriver, mode="own")
    ag.turn_open = False
    ag.request = record  # type: ignore[method-assign]
    assert await ag.set_mode("full") == "next" and ag.restart_needed is True and calls == []
    assert await ag.set_mode("own") == "now" and ag.restart_needed is False and calls == []

    # own -> edits (live RPC) -> full (restart) -> own (clears restart + live RPC back to default).
    assert await ag.set_mode("edits") == "now" and ag.restart_needed is False
    assert calls[-1]["params"]["modeId"] == "accept-edits"
    assert await ag.set_mode("full") == "next" and ag.restart_needed is True
    assert await ag.set_mode("own") == "now" and ag.restart_needed is False
    assert calls[-1]["params"]["modeId"] == "default"

    # full -> own -> full round-trip clears restart_needed with no RPC.
    ag_full, _ = _acp_driver(AG.AntigravityDriver, mode="full")
    ag_full.turn_open = False
    ag_full.request = record  # type: ignore[method-assign]
    before_calls = len(calls)
    assert await ag_full.set_mode("own") == "next" and ag_full.restart_needed is True
    assert await ag_full.set_mode("full") == "now" and ag_full.restart_needed is False
    assert len(calls) == before_calls

    # own -> agent:tax -> own round-trip clears restart_needed.
    assert await ag.set_mode("agent:tax") == "next" and ag.restart_needed is True
    assert await ag.set_mode("own") == "now" and ag.restart_needed is False

    # OpenCode: ask -> plan -> edits -> ask clears restart_needed.
    oc, _ = _acp_driver(OC.OpenCodeDriver, mode="ask")
    oc.turn_open = False
    assert await oc.set_mode("plan") == "next" and oc.restart_needed is True
    assert await oc.set_mode("edits") == "next" and oc.restart_needed is True
    assert await oc.set_mode("ask") == "now" and oc.restart_needed is False

    # Grok: ask -> full -> auto -> ask clears restart_needed.
    gr, _ = _acp_driver(GR.GrokDriver, mode="ask")
    gr.turn_open = False
    assert await gr.set_mode("full") == "next" and gr.restart_needed is True
    assert await gr.set_mode("auto") == "next" and gr.restart_needed is True
    assert await gr.set_mode("ask") == "now" and gr.restart_needed is False


async def test_antigravity_failed_round_trip_keeps_restart_needed_and_mode_update_does_not_clobber_pending():
    # 1. If session/set_mode raises ControlRefused during full -> own round-trip
    #    (while _live_mode == "edits"), both mode and restart_needed stay consistent.
    calls: list[dict] = []
    should_fail = [False]

    async def maybe_fail(method: str, params: dict | None = None, timeout: float | None = None):
        calls.append({"method": method, "params": params})
        if should_fail[0]:
            raise ControlRefused("mode refused")
        return {}

    synced: list[str] = []
    ag, _ = _acp_driver(AG.AntigravityDriver, mode="own")
    ag.turn_open = False
    ag.on_mode = synced.append
    ag.request = maybe_fail  # type: ignore[method-assign]

    assert await ag.set_mode("edits") == "now" and ag._live_mode == "edits"
    assert await ag.set_mode("full") == "next" and ag.restart_needed is True and ag.mode == "full"

    should_fail[0] = True
    with pytest.raises(ControlRefused, match="mode refused"):
        await ag.set_mode("own")
    assert ag.mode == "full" and ag.restart_needed is True and ag._live_mode == "edits"

    # 2. While restart_needed is True, current_mode_update updates only _live_mode
    #    and never clobbers pending self.mode or triggers on_mode.
    ag.on_mode_update("plan")
    assert ag.mode == "full" and ag.restart_needed is True and ag._live_mode == "plan" and synced == []

    # Toggling back to "plan" now needs no RPC because _live_mode is already "plan".
    should_fail[0] = False
    before = len(calls)
    assert await ag.set_mode("plan") == "now" and ag.restart_needed is False and len(calls) == before

    # Switching back to "full", receiving current_mode_update("accept-edits"),
    # then toggling back to "own" sends set_mode("default") because _live_mode moved.
    assert await ag.set_mode("full") == "next" and ag.restart_needed is True
    ag.on_mode_update("accept-edits")
    assert ag.mode == "full" and ag._live_mode == "edits" and synced == []
    assert await ag.set_mode("own") == "now" and ag.restart_needed is False
    assert calls[-1]["params"]["modeId"] == "default" and ag._live_mode == "own"


def test_drivers_constructed_via_object_new_tolerate_missing_new_attributes():
    """Tests such as test_scoreboard_replay_task instantiate drivers via
    ``object.__new__`` and populate only legacy fields; newly added attributes
    must never raise AttributeError on those instances."""
    from iron_jarvis.hosted import claude as CL
    from iron_jarvis.hosted import codex as CX
    from iron_jarvis.hosted import pi as PI

    # OpenCode / ACP __new__ without _tool_parent or _text_lens
    oc = object.__new__(OC.OpenCodeDriver)
    oc_out: list[dict] = []
    oc._tools, oc._updated, oc._texts, oc._text_open, oc.emit = {}, {}, {}, "", oc_out.append
    oc._tool_update({"toolCallId": "m1", "title": "move_file", "kind": "move",
                     "status": "pending", "rawInput": {"path": "a.py"}}, first=True)
    oc._tool_update({"toolCallId": "m1", "status": "completed"}, first=False)
    oc._append_text("t1", "hi")
    oc._text_open = "t1"
    oc._close_text()
    oc.end_turn_tools()
    assert [e["status"] for e in oc_out if e["type"] == "tool"] == ["running", "done"]
    assert [e["text"] for e in oc_out if e["type"] == "text_done"] == ["hi"]

    # Antigravity __new__ on_mode_update and end_turn_tools
    ag = object.__new__(AG.AntigravityDriver)
    ag_out: list[dict] = []
    ag.mode, ag.on_mode, ag._tools, ag._interrupting, ag.emit = "own", None, {"t1": ("bash", "execute", {})}, False, ag_out.append
    ag.on_mode_update("plan")
    assert ag.mode == "plan"
    ag.end_turn_tools()
    assert len(ag_out) == 1

    # Grok __new__ end_turn_tools
    gr = object.__new__(GR.GrokDriver)
    gr_out: list[dict] = []
    gr._tools, gr._interrupting, gr.emit = {"t1": ("run_terminal_command", "execute", {})}, True, gr_out.append
    gr.end_turn_tools()
    assert len(gr_out) == 1 and gr.close_after_stop is True

    # Pi __new__ without _tool_parent
    pi = object.__new__(PI.PiDriver)
    pi_out: list[dict] = []
    pi._running, pi._updated, pi.emit = {}, {}, pi_out.append
    pi._tool_started({"toolCallId": "p1", "toolName": "read", "args": {"path": "a.py"}})
    pi._tool_ended({"toolCallId": "p1", "toolName": "read", "isError": False, "result": {"content": []}})
    assert [e["status"] for e in pi_out] == ["running", "done"]

    # Codex __new__ _finish without _thread_parent / _item_parent
    cx = object.__new__(CX.CodexDriver)
    cx_out: list[dict] = []
    cx._usage, cx._items, cx._out, cx._terminal_poll, cx.emit = {"input": 0, "output": 0, "cache_read": 0}, {}, {}, None, cx_out.append
    cx._finish("completed")
    assert cx_out[-1]["type"] == "done"

    # Claude __new__ _finish without _streams / _tasks
    cl = object.__new__(CL.ClaudeDriver)
    cl_out: list[dict] = []
    cl._hold_timer, cl._tools, cl._tool_parent, cl.emit = None, {"t1": ("Read", {})}, {"t1": ""}, cl_out.append
    cl._finish({"type": "done", "stop": "completed"})
    assert cl._tools == {} and cl._tool_parent == {} and cl_out[-1]["type"] == "done"
