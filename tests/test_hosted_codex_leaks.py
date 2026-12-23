"""Focused regression tests for CodexDriver item eviction, snapshot bounds,
and sub-agent parent propagation."""

from __future__ import annotations

import json

from iron_jarvis.hosted import codex as X
from iron_jarvis.hosted import events as E


def _codex(emitted: list[dict] | None = None, asks: list | None = None) -> X.CodexDriver:
    out = emitted if emitted is not None else []
    ask_list = asks if asks is not None else []

    async def write(_obj: dict) -> None:
        pass

    d = X.CodexDriver(
        write=write,
        emit=out.append,
        ask=ask_list.append,
        on_session_id=lambda _s: None,
        mode="ask",
    )
    d.session_id = "thread-main"
    d.turn_id = "turn-1"
    d.turn_open = True
    return d


def test_codex_evicts_completed_items_and_skips_non_tool_items():
    emitted: list[dict] = []
    asks: list = []
    d = _codex(emitted, asks)

    # Non-tool items should not pollute _items at all.
    d.on_message({"method": "item/started", "params": {
        "threadId": "thread-main",
        "item": {"id": "msg-1", "type": "agentMessage", "text": "thinking"},
    }})
    assert "msg-1" not in d._items

    # Active command item is retained while running so approval lookup works.
    cmd_item = {"id": "cmd-1", "type": "commandExecution", "command": "pytest -q"}
    d.on_message({"method": "item/started", "params": {"threadId": "thread-main", "item": cmd_item}})
    assert "cmd-1" in d._items

    d.on_message({
        "id": 99,
        "method": "item/commandExecution/requestApproval",
        "params": {"itemId": "cmd-1", "availableDecisions": ["accept", "decline"]},
    })
    assert asks and asks[-1].event["command"] == "pytest -q"

    # Completing the item emits the finished event with full output and evicts
    # the item from _items and _out so large outputs do not linger in RAM.
    big_out = "ok\n" * 10_000
    d.on_message({"method": "item/commandExecution/outputDelta", "params": {
        "threadId": "thread-main", "itemId": "cmd-1", "delta": "running...",
    }})
    assert "cmd-1" in d._out

    d.on_message({"method": "item/completed", "params": {
        "threadId": "thread-main",
        "item": {**cmd_item, "status": "completed", "exitCode": 0, "aggregatedOutput": big_out},
    }})
    assert "cmd-1" not in d._items
    assert "cmd-1" not in d._out
    done = [e for e in emitted if e["type"] == "tool" and e["item"] == "cmd-1" and e["status"] == "done"]
    assert len(done) == 1 and done[0]["more"] is True and E.FULL_KEY in done[0]


def test_codex_finish_prunes_stranded_items_and_state_caps_bound_snapshots():
    emitted: list[dict] = []
    d = _codex(emitted)

    # Populate many open items with huge payloads to verify STATE_DICT_CAPS and STATE_TEXT_CAPS.
    d._items = {f"it-{i}": {"id": f"it-{i}", "type": "commandExecution", "command": "echo hi"} for i in range(120)}
    d._items["it-119"] = {
        "id": "it-119",
        "type": "fileChange",
        "changes": [{"path": "big.txt", "kind": "update", "diff": "+" + ("z" * 40_000)}],
    }
    d._out = {f"it-{i}": {"tail": "y" * 30_000, "n": 30_000, "sent": 0.0, "dirty": True} for i in range(80)}

    kept = json.loads(json.dumps(d.state()))
    assert len(kept["_items"]) == 50
    assert "it-0" not in kept["_items"] and "it-119" in kept["_items"]
    assert len(kept["_items"]["it-119"]["changes"][0]["diff"]) == 24_000
    assert len(kept["_out"]) == 50
    assert len(kept["_out"]["it-79"]["tail"]) == 24_000

    restored = _codex()
    restored.restore(kept)
    assert len(restored._items) == 50 and "it-119" in restored._items

    # Finishing the turn clears any stranded in-flight items and tracking maps.
    d._thread_parent["sub-1"] = "helper-1"
    d._item_parent["it-1"] = "helper-1"
    d._finish("completed")
    assert d._items == {}
    assert d._out == {}
    assert d._thread_parent == {}
    assert d._item_parent == {}


def test_codex_subagent_steps_propagate_parent_from_collab_agent_tool_call(monkeypatch):
    monkeypatch.setattr(X, "OUTPUT_EVERY_S", 0.0)
    emitted: list[dict] = []
    d = _codex(emitted)

    # Main thread starts a collabAgentToolCall spawning thread-sub.
    d.on_message({"method": "item/started", "params": {
        "threadId": "thread-main",
        "item": {
            "id": "helper-1",
            "type": "collabAgentToolCall",
            "tool": "spawnAgent",
            "prompt": "Check tests",
            "receiverThreadIds": ["thread-sub"],
        },
    }})

    # Sub-agent thread runs a command and emits its own message.
    sub_cmd = {"id": "sub-cmd-1", "type": "commandExecution", "command": "pytest"}
    d.on_message({"method": "item/started", "params": {"threadId": "thread-sub", "item": sub_cmd}})
    d.on_message({"method": "item/commandExecution/outputDelta", "params": {
        "threadId": "thread-sub", "itemId": "sub-cmd-1", "delta": "1 passed\n",
    }})
    d.on_message({"method": "item/completed", "params": {
        "threadId": "thread-sub",
        "item": {**sub_cmd, "status": "completed", "exitCode": 0, "aggregatedOutput": "1 passed\n"},
    }})
    # Sub-agent's own agentMessage is still suppressed.
    d.on_message({"method": "item/completed", "params": {
        "threadId": "thread-sub",
        "item": {"id": "sub-msg-1", "type": "agentMessage", "text": "internal subagent words"},
    }})

    # Main-thread step has no parent.
    main_cmd = {"id": "main-cmd-1", "type": "commandExecution", "command": "git status"}
    d.on_message({"method": "item/started", "params": {"threadId": "thread-main", "item": main_cmd}})

    sub_events = [e for e in emitted if e.get("type") == "tool" and e.get("item") == "sub-cmd-1"]
    assert len(sub_events) == 3  # running, partial delta, done
    assert all(e.get("parent") == "helper-1" for e in sub_events)
    assert not any(e.get("type") == "text_done" for e in emitted)

    main_events = [e for e in emitted if e.get("type") == "tool" and e.get("item") == "main-cmd-1"]
    assert len(main_events) == 1 and "parent" not in main_events[0]
    assert "sub-cmd-1" not in d._items and "sub-cmd-1" not in d._item_parent
