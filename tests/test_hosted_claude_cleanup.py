"""Focused regression tests for ClaudeDriver tool/turn dict cleanup without
breaking nested subagent parent trees or partial-stream suppression."""

from __future__ import annotations

from iron_jarvis.hosted import claude as C


def _claude(emitted: list[dict] | None = None) -> C.ClaudeDriver:
    out = emitted if emitted is not None else []

    async def write(_obj: dict) -> None:
        pass

    d = C.ClaudeDriver(
        write=write,
        emit=out.append,
        ask=lambda _a: None,
        on_session_id=lambda _s: None,
        mode="full",
    )
    d.session_id = "sid-claude"
    d.turn_open = True
    return d


def _stream(ev: dict, parent: str | None = None) -> dict:
    return {"type": "stream_event", "event": ev, "parent_tool_use_id": parent, "session_id": "sid-claude"}


def test_claude_evicts_completed_tools_and_preserves_nested_subagent_parent_tree(monkeypatch):
    monkeypatch.setattr(C, "PARTIAL_EVERY_S", 0.0)
    emitted: list[dict] = []
    d = _claude(emitted)

    # Stream + settle a large Write tool and complete it.
    d.on_message(_stream({"type": "message_start", "message": {"id": "m1"}}))
    d.on_message(_stream({"type": "content_block_start", "index": 0,
                          "content_block": {"type": "tool_use", "id": "w1", "name": "Write", "input": {}}}))
    d.on_message(_stream({"type": "content_block_delta", "index": 0,
                          "delta": {"type": "input_json_delta", "partial_json": '{"file_path": "a.py"}'}}))
    d.on_message({"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": "a.py", "content": "x" * 50_000}},
    ]}})
    assert "w1" in d._tools

    # Tool result arrives BEFORE content_block_stop: evicts w1 from _tools and _tool_parent,
    # and a subsequent content_block_stop must not emit a duplicate partial row.
    d.on_message({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "w1", "content": "ok"},
    ]}})
    assert "w1" not in d._tools
    assert "w1" not in d._tool_parent
    before_stop = len(emitted)
    d.on_message(_stream({"type": "content_block_stop", "index": 0}))
    assert len(emitted) == before_stop

    # Nested subagent tree: main Agent (a1) -> child Agent (a2) -> grandchild Edit (e3).
    d.on_message({"type": "assistant", "message": {"id": "m2", "content": [
        {"type": "tool_use", "id": "a1", "name": "Agent", "input": {"description": "Outer helper"}},
    ]}})
    d.on_message({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "a1", "content": "Async agent launched"},
    ]}})
    assert "a1" not in d._tools and "a1" in d._tool_parent

    d.on_message({"type": "assistant", "parent_tool_use_id": "a1", "message": {"id": "m3", "content": [
        {"type": "tool_use", "id": "a2", "name": "Agent", "input": {"description": "Inner helper"}},
    ]}})
    # tool_result arrives with parent_tool_use_id omitted -> must resolve parent from _tool_parent!
    d.on_message({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "a2", "content": "Async agent launched"},
    ]}})
    assert "a2" not in d._tools and d._tool_parent.get("a2") == "a1"

    d.on_message({"type": "assistant", "parent_tool_use_id": "a2", "message": {"id": "m4", "content": [
        {"type": "tool_use", "id": "e3", "name": "Write", "input": {"file_path": "nested.py", "content": "ok\n"}},
    ]}})
    d.on_message({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "e3", "content": "written"},
    ]}})
    assert "e3" not in d._tools and "e3" not in d._tool_parent

    # Also verify non-task tool is evicted from _tool_parent even when user frame carries parent_tool_use_id.
    d.on_message({"type": "assistant", "parent_tool_use_id": "a2", "message": {"id": "m5", "content": [
        {"type": "tool_use", "id": "r4", "name": "Read", "input": {"file_path": "nested.py"}},
    ]}})
    d.on_message({"type": "user", "parent_tool_use_id": "a2", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "r4", "content": "ok\n"},
    ]}})
    assert "r4" not in d._tools and "r4" not in d._tool_parent

    done_by_item = {e["item"]: e for e in emitted if e["type"] == "tool" and e["status"] == "done"}
    assert "parent" not in done_by_item["a1"]
    assert done_by_item["a2"]["parent"] == "a1"
    assert done_by_item["e3"]["parent"] == "a2"


def test_claude_finish_clears_per_turn_dicts_when_idle_and_keeps_active_background_helpers():
    emitted: list[dict] = []
    d = _claude(emitted)

    d.on_message(_stream({"type": "message_start", "message": {"id": "m1"}}))
    d.on_message(_stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text"}}))
    d.on_message({"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "text", "text": "hello"},
        {"type": "tool_use", "id": "orphan-1", "name": "Read", "input": {"file_path": "x.py"}},
    ]}})
    d.on_message({"type": "assistant", "message": {"id": "m-whole", "content": [
        {"type": "thinking", "thinking": "pondering"},
    ]}})
    assert d._tools and d._stream_text and d._settled and d._streamed and d._thought and d._streams

    d.on_message({"type": "result", "subtype": "success", "result": "hello", "usage": {}})
    assert d._tools == {}
    assert d._tool_parent == {}
    assert d._streams == {}
    assert d._stream_text == {}
    assert d._settled == {}
    assert d._streamed == set()
    assert d._thought == {}

    # When a background task is open, _finish() keeps open helper tools intact.
    emitted.clear()
    d.turn_open = True
    d.on_message({"type": "system", "subtype": "task_started", "task_id": "bg-1",
                  "task_type": "local_agent", "is_backgrounded": True, "description": "Helper"})
    d.on_message({"type": "assistant", "parent_tool_use_id": "agent-bg", "message": {"id": "m-bg", "content": [
        {"type": "tool_use", "id": "child-read", "name": "Read", "input": {"file_path": "f.py"}},
    ]}})
    d.on_message({"type": "result", "subtype": "success", "result": "launched", "usage": {}})
    assert "child-read" in d._tools and d._tool_parent.get("child-read") == "agent-bg"

    # Child tool result arrives after main turn finished: still resolves name and parent!
    d.on_message({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "child-read", "content": "file body"},
    ]}})
    done = [e for e in emitted if e["type"] == "tool" and e["item"] == "child-read" and e["status"] == "done"]
    assert len(done) == 1 and done[0]["name"] == "Read" and done[0]["parent"] == "agent-bg"
    assert "child-read" not in d._tools


def test_claude_bounds_per_message_maps_inside_long_single_turn():
    d = _claude()
    for i in range(150):
        mid = f"msg-{i}"
        d.on_message(_stream({"type": "message_start", "message": {"id": mid}}))
        d.on_message(_stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text"}}))
        d.on_message({"type": "assistant", "message": {"id": mid, "content": [{"type": "text", "text": f"t{i}"}]}})
        d.on_message({"type": "assistant", "message": {"id": f"whole-{i}", "content": [
            {"type": "thinking", "thinking": f"k{i}"},
        ]}})

    assert len(d._stream_text) <= C.ClaudeDriver._MAX_MSG_TRACK
    assert len(d._settled) <= C.ClaudeDriver._MAX_MSG_TRACK
    assert len(d._thought) <= C.ClaudeDriver._MAX_MSG_TRACK
    assert len(d._streamed) <= C.ClaudeDriver._MAX_MSG_TRACK * 2
    assert "msg-149" in d._streamed
