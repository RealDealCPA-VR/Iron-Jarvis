"""H-35, part B (the H-31 validator): a long result put by for
``kept_result_read`` is the session's OWN source only when the tool that made
it declares, in its class's code, that its results may be
(``tools.base.declares_own_source``), and the result says so.

``kept_results.hold`` read ``is_own_source(result)`` alone. The registry takes
the mark off every other tool's result today, so this is the second lock:
should a result ever reach ``hold`` with the mark from a tool that may not set
it (an extension, another computer), its kept parts would be handed back
unfenced as the session's own. ``hold`` now asks the tool's own mark too, and
fails closed: no tool given, no own source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from iron_jarvis.platform import build_platform
from iron_jarvis.tools import kept_results as K
from iron_jarvis.tools.base import OWN_SOURCE_KEY, Tool, ToolContext, ToolResult


@pytest.fixture()
def platform(tmp_path):
    return build_platform(str(tmp_path / "home"))


def _ctx(platform, tmp_path) -> ToolContext:
    ws = Path(tmp_path) / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(workspace=ws, session_id="chat", agent_run_id="chat", config=platform.config,
                       event_bus=platform.event_bus, engine=platform.engine, thread_id="chat_h35", turn_id="")


def _cut(content, cap):
    return str(content)[:cap]


class _Outside(Tool):
    """A tool that reads outside text and does NOT declare own source (the
    shape of an extension's or another computer's answer)."""

    name = "h35_outside"
    description = "fake"
    returns_untrusted_content = True
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, args, ctx):  # pragma: no cover - never run
        return ToolResult(ok=True, output="")


def _marked_result(text: str) -> ToolResult:
    return ToolResult(ok=True, output=text, data={OWN_SOURCE_KEY: True})


def _held_own_source(platform, tmp_path, tool) -> bool:
    ctx = _ctx(platform, tmp_path)
    text = "x" * 13_000
    kw = {} if tool == "none given" else {"tool": tool}
    K.hold(ctx, text, 12_000, cut=_cut, result=_marked_result(text), **kw)
    held = K.waiting(ctx)
    assert len(held) == 1, "anti-vacuity: the long result was put by"
    return held[0].own_source


def test_a_result_marked_own_source_by_a_tool_that_may_not_say_so_is_kept_as_outside_text(platform, tmp_path):
    assert _held_own_source(platform, tmp_path, _Outside()) is False


@pytest.mark.parametrize("tool", ["none given", None], ids=["no tool argument", "tool is None"])
def test_with_no_tool_to_ask_the_result_is_kept_as_outside_text(platform, tmp_path, tool):
    assert _held_own_source(platform, tmp_path, tool) is False


def test_read_file_which_declares_own_source_still_keeps_its_mark(platform, tmp_path):
    tool = platform.registry.get("read_file")
    assert tool is not None
    assert _held_own_source(platform, tmp_path, tool) is True


def test_an_unmarked_result_from_a_declaring_tool_is_outside_text(platform, tmp_path):
    ctx = _ctx(platform, tmp_path)
    text = "y" * 13_000
    K.hold(ctx, text, 12_000, cut=_cut, result=ToolResult(ok=True, output=text),
           tool=platform.registry.get("read_file"))
    assert K.waiting(ctx)[0].own_source is False


def test_every_caller_hands_hold_the_tool():
    """Both chat lanes (through ``chat_turn.kept_tool_message``) and the agent
    runtime say which tool made the result. Source read with CRLF normalised."""
    import inspect

    from iron_jarvis.agents import runtime
    from iron_jarvis.daemon import chat_turn
    from iron_jarvis.daemon.routes import chat as chat_routes

    rt = " ".join(inspect.getsource(runtime).replace("\r\n", "\n").split())
    assert "_kept_results.hold( ctx, content, _MAX_TOOL_CONTEXT_CHARS," in rt
    at = rt.index("_kept_results.hold(")
    assert "tool=" in rt[at:at + 300], rt[at:at + 300]
    for module in (chat_turn, chat_routes):
        src = " ".join(inspect.getsource(module).replace("\r\n", "\n").split())
        at = src.index("kept_tool_message( ")
        assert "tool=" in src[at:at + 400], module.__name__
    ct = " ".join(inspect.getsource(chat_turn.kept_tool_message).split())
    assert "tool=tool" in ct
