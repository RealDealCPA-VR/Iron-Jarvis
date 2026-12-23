"""Focused regression tests for PiDriver 4 Hz cadence, tail-preserving output,
with_full() input_text preservation, and subagent parent propagation."""

from __future__ import annotations

import asyncio

from iron_jarvis.hosted import events as E
from iron_jarvis.hosted import pi as P


def _pi(emitted: list[dict] | None = None) -> P.PiDriver:
    out = emitted if emitted is not None else []

    async def write(_obj: dict) -> None:
        pass

    d = P.PiDriver(write=write, emit=out.append, ask=lambda _a: None, on_session_id=lambda _s: None, mode=P.OWN)
    d.session_id = "pi-sess-1"
    d.turn_open = True
    return d


async def test_pi_4hz_cadence_tail_output_full_input_and_parent_propagation(tmp_path, monkeypatch):
    assert P.UPDATE_EVERY_S == 0.25

    now = [5.0]

    class _Loop:
        def time(self) -> float:
            return now[0]

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: _Loop())

    emitted: list[dict] = []
    d = _pi(emitted)
    long_args = {"command": "pytest", "note": "k" * 500}
    long_live = "START_LINE\n" + ("m" * 4000) + "\nPI_TAIL_END"
    long_done = "DONE_START\n" + ("n" * 4000) + "\nDONE_END"

    d.on_message({
        "type": "tool_execution_start",
        "toolCallId": "p1",
        "toolName": "bash",
        "args": long_args,
        "parentToolCallId": "sub-root",
    })
    assert emitted[-1]["parent"] == "sub-root"

    d.on_message({
        "type": "tool_execution_update",
        "toolCallId": "p1",
        "toolName": "bash",
        "partialResult": {"content": [{"type": "text", "text": long_live}]},
    })
    u1 = emitted[-1]
    assert u1["partial"] is True and u1["parent"] == "sub-root"
    assert u1["output"].startswith("…") and u1["output"].endswith("PI_TAIL_END")
    assert len(u1["output"]) == E.OUTPUT_CHARS

    # 0.1s later -> throttled.
    now[0] = 5.10
    before = len(emitted)
    d.on_message({
        "type": "tool_execution_update",
        "toolCallId": "p1",
        "toolName": "bash",
        "partialResult": {"content": [{"type": "text", "text": long_live + "\nSKIPPED"}]},
    })
    assert len(emitted) == before

    # 0.26s later -> passes 4 Hz cadence.
    now[0] = 5.26
    d.on_message({
        "type": "tool_execution_update",
        "toolCallId": "p1",
        "toolName": "bash",
        "partialResult": {"content": [{"type": "text", "text": long_live + "\nTICK2"}]},
    })
    assert len(emitted) == before + 1 and emitted[-1]["output"].endswith("TICK2")

    # tool_execution_end preserves BOTH full input_text and output_text in EventLog.
    d.on_message({
        "type": "tool_execution_end",
        "toolCallId": "p1",
        "toolName": "bash",
        "isError": False,
        "result": {"content": [{"type": "text", "text": long_done}]},
    })
    done = emitted[-1]
    assert done["status"] == "done" and done["parent"] == "sub-root"
    assert done["more"] is True and done["input_chars"] > E.INPUT_CHARS and done["output_chars"] == len(long_done)

    log = E.EventLog(tmp_path, "pi-s1")
    for ev in emitted:
        log.append(ev)
    log.close()
    kept = log.item_text("p1")
    assert kept is not None
    assert "k" * 500 in kept["input"]
    assert kept["output"] == long_done
    assert "p1" not in d._running and "p1" not in d._tool_parent
