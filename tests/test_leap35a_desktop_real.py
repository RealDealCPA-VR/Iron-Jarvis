"""Next leaps 35-a, the real thing: the shipped child reads a real window.

Runs only with ``IJ_LIVE_DESKTOP=1`` on Windows. The test starts its OWN
window (``tests/_fakes/desktop_window.py``: a text box and a password box,
made-up words) and reads only that window, through the shipped
``desktop_look``, the real child process and Windows UI Automation. The
other windows on the PC are listed by the child (as ``desktop_windows``
does) but never read and never printed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes import desktop_window as W
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

pytestmark = [
    pytest.mark.skipif(os.environ.get("IJ_LIVE_DESKTOP") != "1", reason="needs IJ_LIVE_DESKTOP=1"),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
    pytest.mark.timeout(180),
]

TITLE = "IJ reading test 35a window"


def _ours(windows: list[dict[str, Any]]) -> "dict[str, Any] | None":
    """Our window, by its title (a virtual environment's python starts the
    real interpreter as its child, so the process is not ``Popen``'s)."""
    return next((w for w in windows if w.get("title") == TITLE), None)


@pytest.fixture()
def own_window(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv(desktop_client.OFF_ENV, raising=False)
    # The base interpreter (the window needs only ctypes): a virtual
    # environment's python.exe would start it as a child of its own.
    python = getattr(sys, "_base_executable", "") or sys.executable
    proc = subprocess.Popen(  # noqa: S603 — the test's own window
        [python, str(Path(W.__file__).resolve()), TITLE],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "ready"
        yield proc
    finally:
        import psutil

        try:
            kids = psutil.Process(proc.pid).children(recursive=True)
        except psutil.Error:
            kids = []
        for kid in kids:
            try:
                kid.kill()
            except psutil.Error:
                pass
        proc.kill()
        proc.wait(timeout=10)


async def test_the_child_reads_the_tests_own_window_and_never_its_password(
    tmp_path: Any, own_window: Any
) -> None:
    desktop_tools._LOCKS.clear()
    # The child's list of windows: find OUR window by its title.
    deadline = time.monotonic() + 20
    mine: dict[str, Any] | None = None
    while mine is None and time.monotonic() < deadline:
        out = await desktop_client.ask({"op": "windows"}, desktop_client.WINDOWS_S)
        assert out.get("ok"), out
        mine = _ours(out["windows"])
    assert mine is not None, "the test's own window was not listed"
    assert mine["title"] == TITLE and mine["path"].lower().endswith(".exe")

    store = H.store(tmp_path)
    answers = H.Answers("allow")
    tool = desktop_tools.DesktopLookTool(store, H.Bus())
    turn = open_chat_turn(answers)
    try:
        res = await tool.execute({"program": mine["id"]}, H.ctx(tmp_path, turn))
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    assert len(answers.asked) == 1
    assert W.VISIBLE in res.output
    assert W.HIDDEN not in res.output
    assert res.data["not_read"] >= 1
    assert "(not read)" in res.output
    assert store.get(mine["path"])["access"] == "read"


async def test_the_child_refuses_a_window_the_daemon_did_not_check(own_window: Any) -> None:
    out = await desktop_client.ask({"op": "windows"}, desktop_client.WINDOWS_S)
    mine = _ours(out["windows"])
    assert mine is not None, "the test's own window was not listed"
    # The program file the daemon checked is not the window's: refused.
    got = await desktop_client.ask(
        {"op": "look", "window": mine["id"], "pid": mine["pid"], "path": r"C:\elsewhere\other.exe"},
        desktop_client.LOOK_S,
    )
    assert got["ok"] is False and got["code"] == "changed"
    # The user's own addition, checked again by the child itself.
    exe = Path(mine["path"]).name
    got = await desktop_client.ask(
        {"op": "look", "window": mine["id"], "pid": mine["pid"], "path": mine["path"], "never": [exe]},
        desktop_client.LOOK_S,
    )
    assert got["ok"] is False and got["code"] == "never"
