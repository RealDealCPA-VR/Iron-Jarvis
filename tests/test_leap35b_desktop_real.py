"""Next leaps 35-b, the real thing: the shipped acting child acts in a real
window through Windows UI Automation.

Runs only with ``IJ_LIVE_DESKTOP=1`` on Windows. The test starts its OWN
small program (``tests/_fakes/desktop_act_window.py``: a Name box, a Copy
button, a Result box, an Export button; made-up words), shown without taking
the front, and acts only in that window, through the shipped
``desktop_look`` / ``desktop_type`` / ``desktop_press``, the real child
processes and Windows UI Automation. No key is sent (keys need the window in
front); the other windows on the PC are listed by the child but never read.

* typing puts the words in the Name box (the Value pattern), and pressing
  Copy (the Invoke pattern) copies them into Result, read back by a look;
* the child's answer carries a picture of the window after the action;
* with ``IJ_LIVE_DESKTOP_DIALOG=1`` as well (it opens the Windows Save
  dialog, which comes to the front): Export opens the dialog, the full path
  of a file in the test's own folder is typed into its name box (checked
  first), Save is pressed, and the program wrote the file there.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_act_window as P
from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

pytestmark = [
    pytest.mark.skipif(os.environ.get("IJ_LIVE_DESKTOP") != "1", reason="needs IJ_LIVE_DESKTOP=1"),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
    pytest.mark.timeout(240),
]

TITLE = "IJ acting test 35b window"


@pytest.fixture()
def own_program(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv(desktop_client.OFF_ENV, raising=False)
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    python = getattr(sys, "_base_executable", "") or sys.executable
    proc = subprocess.Popen(  # noqa: S603 — the test's own program
        [python, str(Path(P.__file__).resolve()), TITLE], stdout=subprocess.PIPE, text=True,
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


async def _window(title: str, cls: str = "") -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        out = await desktop_client.ask({"op": "windows"}, desktop_client.WINDOWS_S)
        assert out.get("ok"), out
        for w in out["windows"]:
            if w.get("title") == title and (not cls or w.get("cls") == cls):
                return w
        await asyncio.sleep(0.3)
    raise AssertionError(f"window {title!r} was not listed")


def _control(look_out: str, role: str, name: str) -> str:
    for line in look_out.splitlines():
        text = line.strip()
        if text.startswith(f"[{role}] {name}") and "(id " in text:
            return text.rsplit("(id ", 1)[1].rstrip(")")
    raise AssertionError(f"no [{role}] {name} in the look:\n{look_out}")


async def test_typing_and_pressing_in_the_tests_own_window(tmp_path: Any, own_program: Any) -> None:
    mine = await _window(TITLE)
    store = H.store(tmp_path)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow", "allow")  # read, then act: once each
    turn = open_chat_turn(answers)
    try:
        ctx = H.ctx(tmp_path, turn)
        seen = await look.execute({"program": mine["id"]}, ctx)
        assert seen.ok is True, seen.error
        name_box = _control(seen.output, "edit", "Name")
        copy = _control(seen.output, "button", "Copy")
        typed = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": name_box, "text": "after 35b"}, ctx)
        assert typed.ok is True, typed.error
        pressed = await tools["desktop_press"].execute({"program": mine["id"], "control": copy}, ctx)
        assert pressed.ok is True, pressed.error
        again = await look.execute({"program": mine["id"]}, ctx)
    finally:
        close_chat_turn(turn)
    assert [a["once_reason"] for a in answers.asked] == ["program", "program"]
    assert "[edit] Result = after 35b" in again.output, again.output
    assert store.get(mine["path"])["access"] == "act"


async def test_the_childs_answer_carries_a_picture(own_program: Any) -> None:
    mine = await _window(TITLE)
    out = await desktop_client.act({
        "op": "act", "action": "press", "window": mine["id"], "pid": mine["pid"], "path": mine["path"],
        "element": {"id": "none", "name": "nothing", "role": "button"},
    })
    # A control that is not there: refused, and nothing was done.
    assert out["ok"] is False and out["code"] == "changed"
    look = await desktop_client.ask({"op": "look", "window": mine["id"], "pid": mine["pid"], "path": mine["path"]},
                                    desktop_client.LOOK_S)
    copy = next(n for n in look["nodes"] if n["role"] == "button" and n["name"] == "Copy")
    assert copy.get("rect") and len(copy["rect"]) == 4  # the pointer's place
    out = await desktop_client.act({
        "op": "act", "action": "press", "window": mine["id"], "pid": mine["pid"], "path": mine["path"],
        "element": {"id": copy["id"], "name": "Copy", "role": "button"},
    })
    assert out["ok"] is True, out
    assert len(out.get("png") or "") > 100


@pytest.mark.skipif(os.environ.get("IJ_LIVE_DESKTOP_DIALOG") != "1", reason="opens the Save dialog")
async def test_an_export_into_a_named_folder(tmp_path: Any, own_program: Any) -> None:
    mine = await _window(TITLE)
    folder = tmp_path / "work" / "March"
    folder.mkdir(parents=True)
    store = H.store(tmp_path)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    turn = open_chat_turn(H.Answers("allow", "allow"))
    try:
        ctx = H.ctx(tmp_path / "work", turn)
        seen = await look.execute({"program": mine["id"]}, ctx)
        assert seen.ok is True, seen.error
        pressed = await tools["desktop_press"].execute(
            {"program": mine["id"], "control": _control(seen.output, "button", "Export")}, ctx)
        assert pressed.ok is True, pressed.error
        dialog = await _window("Export report", "#32770")
        seen = await look.execute({"program": dialog["id"]}, ctx)
        assert seen.ok is True, seen.error
        box = next(n for n in acting._seen(turn, "", dialog["id"])["nodes"]
                   if n.get("aid") in ("1001", "1148") and n["role"] == "edit")
        target = folder / "report.txt"
        typed = await tools["desktop_type"].execute(
            {"program": dialog["id"], "control": box["id"], "text": str(target)}, ctx)
        assert typed.ok is True, typed.error
        save = next(n for n in acting._seen(turn, "", dialog["id"])["nodes"]
                    if n.get("aid") == "1" and n["role"] == "button")
        saved = await tools["desktop_press"].execute({"program": dialog["id"], "control": save["id"]}, ctx)
        assert saved.ok is True, saved.error
    finally:
        close_chat_turn(turn)
    deadline = time.monotonic() + 15
    while not target.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
    assert target.read_text(encoding="utf-8") == P.BEFORE
