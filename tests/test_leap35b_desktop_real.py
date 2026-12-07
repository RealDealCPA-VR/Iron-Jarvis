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
* a Save-like dialog box the program OWNS (35-b review: Windows does not list
  an owned window, so Jarvis reaches it only inside a look at the program's
  window), shown without taking the front: Save with a bare name in its box
  is not pressed, a path outside the chat's folder is not typed, New folder
  is refused, and the full path of a file in the chat's folder is typed and
  saved there;
* the same dialog of the program's OWN window class (a Save dialog the
  program draws itself, 35-b review round 3): a path outside the chat's
  folder is not typed, the checked full path is, and Save is left to the
  user (refused, nothing saved);
* with ``IJ_LIVE_DESKTOP_DIALOG=1`` as well (it opens the Windows Save
  dialog, which comes to the front): Export opens the dialog, which is read
  inside the program's window (it is owned, so never listed), the full path
  of a file in the test's own folder is typed into its name box (checked
  first), Tab is sent in that box (a key that reaches the child), Save is
  pressed, and the program wrote the file there.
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


def _start(monkeypatch: pytest.MonkeyPatch, *extra: str, cwd: "Path | None" = None) -> Any:
    monkeypatch.delenv(desktop_client.OFF_ENV, raising=False)
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    python = getattr(sys, "_base_executable", "") or sys.executable
    return subprocess.Popen(  # noqa: S603 — the test's own program
        [python, str(Path(P.__file__).resolve()), TITLE, *extra], stdout=subprocess.PIPE, text=True,
        cwd=str(cwd) if cwd is not None else None,
    )


@pytest.fixture()
def own_program(monkeypatch: pytest.MonkeyPatch) -> Any:
    yield from _run(_start(monkeypatch))


@pytest.fixture()
def own_dialog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The test's own program with an OWNED Save-like dialog box open, shown
    without taking the front; its working folder is the test's own."""
    (tmp_path / "prog").mkdir()
    yield from _run(_start(monkeypatch, "dialog", cwd=tmp_path / "prog"))


@pytest.fixture()
def own_drawn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The same, with the dialog of the program's OWN window class (a Save
    dialog the program draws itself, not Windows' dialog box)."""
    (tmp_path / "prog").mkdir()
    yield from _run(_start(monkeypatch, "drawn", cwd=tmp_path / "prog"))


def _run(proc: Any) -> Any:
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


def _node(turn: str, wid: str, want: Any) -> dict[str, Any]:
    """A control of the window as Jarvis last read it in this turn."""
    seen = acting._seen(turn, "", wid)
    assert seen is not None
    hits = [n for n in seen["nodes"] if want(n)]
    assert hits, seen["nodes"]
    return hits[0]


async def _saved(target: Path) -> str:
    deadline = time.monotonic() + 15
    while not target.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.2)
    return target.read_text(encoding="utf-8")


async def test_an_owned_save_dialog_is_checked_like_any_other(tmp_path: Path, own_dialog: Any) -> None:
    mine = await _window(TITLE)
    listed = await desktop_client.ask({"op": "windows"}, desktop_client.WINDOWS_S)
    # Owned by the program's window: never listed as a window of its own.
    assert not [w for w in listed["windows"] if w.get("title") == P.DIALOG_TITLE]
    work = tmp_path / "work"
    (work / "March").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "report.txt"
    outside.parent.mkdir()
    store = H.store(tmp_path)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow", "allow")  # read, then act: once each
    turn = open_chat_turn(answers)
    target = work / "March" / "report.txt"
    try:
        ctx = H.ctx(work, turn)
        seen = await look.execute({"program": mine["id"]}, ctx)
        assert seen.ok is True, seen.error
        assert f"[window] {P.DIALOG_TITLE}" in seen.output, seen.output  # read INSIDE the program's window
        box = _node(turn, mine["id"], lambda n: n.get("aid") == "1001" and n["role"] == "edit")
        save = _node(turn, mine["id"], lambda n: n.get("aid") == "1" and n["role"] == "button")
        new_folder = _node(turn, mine["id"], lambda n: n["role"] == "button" and n["name"] == "New folder")
        # The DAEMON finds the owned dialog in what the real reader read (the
        # class of a window inside the one read): its rules run before any
        # card, not only in the acting child.
        read = acting._seen(turn, "", mine["id"])
        assert read is not None
        at = next(i for i, n in enumerate(read["nodes"]) if n.get("id") == box["id"])
        assert acting.file_dialog(read, at) is not None, read["nodes"]
        # Save while the box holds a bare name: checked first, not pressed.
        res = await tools["desktop_press"].execute({"program": mine["id"], "control": save["id"]}, ctx)
        assert res.ok is False and "was not pressed, so nothing was saved" in res.error, res.error
        # Enter in the box holding it: refused by code before any card (no
        # key is sent: it never reaches the child).
        res = await tools["desktop_key"].execute({"program": mine["id"], "control": box["id"], "key": "Enter"}, ctx)
        assert res.ok is False and "was not pressed, so nothing was saved" in res.error, res.error
        # A path outside the chat's folder: refused before it is typed.
        res = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": box["id"], "text": str(outside)}, ctx)
        assert res.ok is False and "only inside this chat's folder" in res.error, res.error
        # Anything but the name box, Save and Cancel: refused.
        res = await tools["desktop_press"].execute({"program": mine["id"], "control": new_folder["id"]}, ctx)
        assert res.ok is False and "In a Save, Export or Open dialog Jarvis only" in res.error, res.error
        assert res.data["code"] == "in_dialog"
        again = await look.execute({"program": mine["id"]}, ctx)
        assert again.ok is True, again.error
        box = _node(turn, mine["id"], lambda n: n.get("aid") == "1001" and n["role"] == "edit")
        assert box.get("value") == P.DIALOG_NAME  # nothing was typed
        typed = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": box["id"], "text": str(target)}, ctx)
        assert typed.ok is True, typed.error
        saved = await tools["desktop_press"].execute({"program": mine["id"], "control": save["id"]}, ctx)
        assert saved.ok is True, saved.error
    finally:
        close_chat_turn(turn)
    assert await _saved(target) == P.BEFORE
    assert not outside.exists() and not (tmp_path / "prog" / P.DIALOG_NAME).exists()
    assert not (tmp_path / "prog" / P.NEW_FOLDER_MARK).exists()
    assert [a["once_reason"] for a in answers.asked] == ["program", "program"]


async def test_a_save_dialog_the_program_draws_itself_is_left_to_you(tmp_path: Path, own_drawn: Any) -> None:
    # 35-b review round 3: a Save dialog that is not Windows' dialog box (its
    # window class is the program's own): only a checked full path is typed
    # into its file name box; Save, Cancel and the rest are left to the user.
    mine = await _window(TITLE)
    work = tmp_path / "work"
    (work / "March").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "report.txt"
    outside.parent.mkdir()
    store = H.store(tmp_path)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow", "allow")  # read, then act: once each
    turn = open_chat_turn(answers)
    target = work / "March" / "report.txt"
    try:
        ctx = H.ctx(work, turn)
        seen = await look.execute({"program": mine["id"]}, ctx)
        assert seen.ok is True, seen.error
        assert f"[window] {P.DIALOG_TITLE}" in seen.output, seen.output  # read INSIDE the program's window
        read = acting._seen(turn, "", mine["id"])
        assert read is not None
        dialog = next(n for n in read["nodes"] if n["role"] == "window" and n.get("depth", 0) > 0)
        assert dialog.get("cls") == P.DRAWN_CLASS, dialog
        box = _node(turn, mine["id"], lambda n: n.get("aid") == "1001" and n["role"] == "edit")
        save = _node(turn, mine["id"], lambda n: n["role"] == "button" and n["name"] == "Save")
        at = next(i for i, n in enumerate(read["nodes"]) if n.get("id") == box["id"])
        assert acting.file_dialog(read, at) == {"fields": [box["id"]], "native": False}
        # A path outside the chat's folder: refused before it is typed.
        res = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": box["id"], "text": str(outside)}, ctx)
        assert res.ok is False and "only inside this chat's folder" in res.error, res.error
        # The full path of a file in the chat's folder: typed, checked first.
        typed = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": box["id"], "text": str(target)}, ctx)
        assert typed.ok is True, typed.error
        # Save is left to the user, even with the checked path in the box.
        res = await tools["desktop_press"].execute({"program": mine["id"], "control": save["id"]}, ctx)
        assert res.ok is False and "draws itself" in res.error, res.error
        # The acting child finds it on the real window too: asked straight
        # (past the daemon) to press Save with that very path checked, it
        # refuses.
        out = await desktop_client.act({
            "op": "act", "action": "press", "window": mine["id"], "pid": mine["pid"], "path": mine["path"],
            "element": {"id": save["id"], "name": "Save", "role": "button"},
            "dialog": {"checked": str(target)},
        })
        assert out["ok"] is False and out["code"] == "in_dialog" and "draws itself" in out["error"], out
        again = await look.execute({"program": mine["id"]}, ctx)
        assert again.ok is True, again.error
        box = _node(turn, mine["id"], lambda n: n.get("aid") == "1001" and n["role"] == "edit")
        assert box.get("value") == str(target)  # the checked path, in the box
    finally:
        close_chat_turn(turn)
    await asyncio.sleep(1.0)
    assert not target.exists() and not outside.exists()  # nothing saved: Save is yours
    assert not (tmp_path / "prog" / P.DIALOG_NAME).exists()
    assert [a["once_reason"] for a in answers.asked] == ["program", "program"]


@pytest.mark.skipif(os.environ.get("IJ_LIVE_DESKTOP_DIALOG") != "1", reason="opens the Save dialog")
async def test_an_export_into_a_named_folder(tmp_path: Any, own_program: Any) -> None:
    mine = await _window(TITLE)
    folder = tmp_path / "work" / "March"
    folder.mkdir(parents=True)
    store = H.store(tmp_path)
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    turn = open_chat_turn(H.Answers("allow", "allow"))
    target = folder / "report.txt"
    try:
        ctx = H.ctx(tmp_path / "work", turn)
        seen = await look.execute({"program": mine["id"]}, ctx)
        assert seen.ok is True, seen.error
        pressed = await tools["desktop_press"].execute(
            {"program": mine["id"], "control": _control(seen.output, "button", "Export")}, ctx)
        assert pressed.ok is True, pressed.error
        # The Save dialog is OWNED by the program's window: Windows does not
        # list it, and a look at the program's window shows it inside.
        deadline = time.monotonic() + 20
        while True:
            seen = await look.execute({"program": mine["id"], "depth": 30}, ctx)
            assert seen.ok is True, seen.error
            nodes = acting._seen(turn, "", mine["id"])["nodes"]
            if any(n.get("aid") in ("1001", "1148") and n["role"] == "edit" for n in nodes):
                break
            assert time.monotonic() < deadline, seen.output
            await asyncio.sleep(0.5)
        box = _node(turn, mine["id"], lambda n: n.get("aid") in ("1001", "1148") and n["role"] == "edit")
        typed = await tools["desktop_type"].execute(
            {"program": mine["id"], "control": box["id"], "text": str(target)}, ctx)
        assert typed.ok is True, typed.error
        # One key that reaches the child and is sent (the dialog is in front
        # anyway): Tab in the name box, with the keyboard on that box
        # (35-b review round 3: has_focus on a real window).
        moved = await tools["desktop_key"].execute({"program": mine["id"], "control": box["id"], "key": "Tab"}, ctx)
        assert moved.ok is True, moved.error
        save = _node(turn, mine["id"], lambda n: n.get("aid") == "1" and n["role"] == "button")
        saved = await tools["desktop_press"].execute({"program": mine["id"], "control": save["id"]}, ctx)
        assert saved.ok is True, saved.error
    finally:
        close_chat_turn(turn)
    assert await _saved(target) == P.BEFORE
