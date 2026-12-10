"""Next leaps 35-b: every action in a program's window is recorded.

Through the real app (``create_app``): the registered ``desktop_look``,
``desktop_press`` and ``desktop_type``, the real registry
(``ToolRegistry.invoke`` and the ledger it writes), the real artifact store,
with a pretend reading child and a pretend acting child whose answer carries a
small picture (nothing on this PC is read or touched):

* one ledger row per call, on success and on a refusal, and the typed text is
  never in it;
* the picture of the window after the action is kept through the artifact
  store, and the result names its absolute path;
* the reply's trace (``TraceRecorder``) is kept as an artifact, with the step
  and its picture.

The armed list is passed as ``session_allow``, as both chat lanes do.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools
from iron_jarvis.tools.base import ToolContext

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

# The smallest real PNG (1 x 1), made here.
PNG = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
).decode()
TYPED = "made-up words 35b"
NODES = [
    {"depth": 0, "role": "window", "name": "Invoices - Notes", "enabled": True, "id": "42.1"},
    {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
    {"depth": 1, "role": "edit", "name": "Title", "enabled": True, "id": "42.1.4", "value": "old"},
]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def platform(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    H.stop_control(p.event_bus)  # the desktop app shows the Stop control (H-15)
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], [dict(n) for n in NODES]))
    p.desktop_programs.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read",
                              expect=None)
    p.desktop_programs.switch(H.NOTES["path"], "act")
    return p


def _ctx(platform: Any, tmp_path: Any, turn: str) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(
        workspace=ws, session_id="chat-35b", agent_run_id="", config=platform.config,
        event_bus=platform.event_bus, engine=platform.engine, turn_id=turn,
    )


def _rows(platform: Any, tool: str) -> list[ToolInvocation]:
    with session_scope(platform.engine) as db:
        return [r for r in db.exec(select(ToolInvocation)) if r.tool == tool]


async def _invoke(platform: Any, ctx: ToolContext, name: str, args: dict[str, Any]) -> Any:
    return await platform.registry.invoke(
        name, args, ctx, platform.permissions, session_allow=["desktop_look", name],
    )


async def test_a_press_writes_one_row_keeps_its_picture_and_the_trace(
    platform: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act = H.FakeAct({"ok": True, "png": PNG})
    monkeypatch.setattr(desktop_client, "act", act)
    turn = open_chat_turn(H.Answers(), "turn-35b-record")
    try:
        ctx = _ctx(platform, tmp_path, turn)
        seen = await _invoke(platform, ctx, "desktop_look", {"program": "Notes"})
        assert seen.ok is True, seen.error
        res = await _invoke(platform, ctx, "desktop_press", {"program": "Notes", "control": "Export"})
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    assert len(act.requests) == 1
    rows = _rows(platform, "desktop_press")
    assert len(rows) == 1 and rows[0].ok is True
    # The picture, kept through the artifact store, named by its absolute path.
    picture = Path(res.data["picture"])
    assert picture.is_absolute() and picture.read_bytes()[:8] == bytes.fromhex("89504e470d0a1a0a")
    assert str(picture) in res.output
    # The reply's trace, kept as an artifact, with the step and its picture.
    trace = platform.artifacts.latest(f"desktop/{turn}/trace")
    assert trace is not None and Path(trace.path).name == "trace.json"
    body = json.loads(platform.artifacts.read(f"desktop/{turn}/trace").decode("utf-8"))
    text = json.dumps(body)
    assert "Pressing Export in Notes" in text and str(picture).replace("\\", "\\\\") in text


async def test_typing_writes_one_row_without_the_text_and_a_refusal_writes_one_too(
    platform: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    turn = open_chat_turn(H.Answers(), "turn-35b-record-type")
    try:
        ctx = _ctx(platform, tmp_path, turn)
        # Before any look in this reply: refused, and still one row.
        refused = await _invoke(platform, ctx, "desktop_type", {"program": "Notes", "control": "42.1.4",
                                                                 "text": TYPED})
        assert refused.ok is False
        assert (await _invoke(platform, ctx, "desktop_look", {"program": "Notes"})).ok is True
        typed = await _invoke(platform, ctx, "desktop_type", {"program": "Notes", "control": "42.1.4",
                                                               "text": TYPED})
    finally:
        close_chat_turn(turn)
    assert typed.ok is True, typed.error
    assert act.requests[-1]["value"] == TYPED  # it went to the program, and only there
    rows = _rows(platform, "desktop_type")
    assert len(rows) == 2
    for row in rows:
        assert TYPED not in (row.args_json or "") and TYPED not in (row.output or "")
        assert json.loads(row.args_json)["text"] == "***REDACTED***"


@pytest.mark.parametrize("name", ["desktop_press", "desktop_type", "desktop_choose", "desktop_key"])
def test_an_action_counts_as_one_that_may_have_written_a_file(name: str) -> None:
    """An Export or a Save in a program's window writes a file without a file
    tool: the reply's folder comparison counts what it did, and neither honesty
    note says "no file was written" after one (``folder_changes``)."""
    from iron_jarvis.daemon.chat_turn import _writes_local_files_unnamed
    from iron_jarvis.harness.finish import _wrote_unjournaled
    from iron_jarvis.harness.folder_changes import JOURNALED_TOOLS, unjournaled
    from iron_jarvis.tools.base import ToolResult

    assert unjournaled(name) and name not in JOURNALED_TOOLS
    assert _wrote_unjournaled(name, ToolResult(ok=True, output="done"))
    assert _writes_local_files_unnamed(name)
