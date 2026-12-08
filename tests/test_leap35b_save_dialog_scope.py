"""Next leaps 35-b: a Save dialog's path is checked BY CODE against where the
chat may write, before it is typed, and again before Save is pressed.

Daemon side, through the shipped ``desktop_type`` and ``desktop_press`` with
a pretend reading child (a Windows file dialog, "Export report") and a
pretend acting child:

* a path outside the chat's folder, a bare file name, another computer's
  share, a name Windows cannot use, and a path a task's own limits refuse
  are each refused in words before anything is typed (the acting child is
  never asked);
* a path inside the chat's folder is typed as the FULL checked path;
* Save pressed while the name box holds a path the child reports is checked
  first: outside, it is not pressed; inside, it is pressed only with that
  path pinned (the child presses only while the box still holds it);
* an Open dialog (its button reads "Open", in any language) is checked
  exactly like a Save one (35-b review round 5).

Child side (``desktop_act_worker._act`` on a pretend window, nothing on this
PC touched): in a file dialog that writes, typing into the name box types
only the checked path, and Save or Enter presses only while the box holds
exactly that path; otherwise ``check_path`` and nothing is done.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis import desktop_act_worker as A
from iron_jarvis import desktop_worker as W
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

DIALOG = H.window(202, H.NOTES["path"], title="Export report", product="Notes", publisher="Example Software",
                  cls="#32770")

#: A folder outside the chat's folder, written as a full path the way this
#: system writes one. The Linux release runs this file too, and there a full
#: path starts at "/" (``acting._from_a_drive``): a ``C:`` path would be
#: refused there as no full path at all, never as a place outside the folder.
ELSEWHERE = "C:\\Elsewhere" if os.name == "nt" else "/Elsewhere"


def elsewhere(name: str) -> str:
    """The full path of ``name`` in :data:`ELSEWHERE` (on Windows exactly
    ``C:\\Elsewhere\\<name>``)."""
    return os.path.join(ELSEWHERE, name)


def _nodes(commit: str = "Save", value: str = "report.pdf") -> list[dict[str, Any]]:
    return [
        {"depth": 0, "role": "window", "name": "Export report", "enabled": True, "id": "7.1"},
        {"depth": 1, "role": "combo box", "name": "File name:", "enabled": True, "id": "7.1.1",
         "aid": "FileNameControlHost"},
        {"depth": 2, "role": "edit", "name": "File name:", "enabled": True, "id": "7.1.1.1", "aid": "1001",
         "value": value},
        {"depth": 1, "role": "button", "name": commit, "enabled": True, "id": "7.1.2", "aid": "1"},
        {"depth": 1, "role": "button", "name": "Cancel", "enabled": True, "id": "7.1.3", "aid": "2"},
    ]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit: str = "Save", value: str = "report.pdf"
) -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([DIALOG], _nodes(commit, value)))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path / "db")
    store.answer(DIALOG["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(DIALOG["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    return act, look, tools


async def _do(tmp_path: Path, look: Any, tool: Any, args: dict[str, Any], **ctx: Any) -> Any:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    turn = open_chat_turn(H.Answers())
    try:
        c = H.ctx(work, turn, **ctx)
        seen = await look.execute({"program": "Notes"}, c)
        assert seen.ok is True, seen.error
        return await tool.execute(args, c)
    finally:
        close_chat_turn(turn)


@pytest.fixture()
def db_dir(tmp_path: Path) -> Path:
    (tmp_path / "db").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("typed", "words"),
    [
        (elsewhere("report.pdf"), "only inside this chat's folder"),
        ("report.pdf", "needs the FULL path"),
        ("\\\\fileserver\\share\\report.pdf", "needs the FULL path"),
        ("//fileserver/share/report.pdf", "needs the FULL path"),
    ],
)
async def test_a_path_outside_the_chats_folder_is_refused_before_it_is_typed(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, typed: str, words: str
) -> None:
    act, look, tools = _setup(db_dir, monkeypatch)
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": "7.1.1.1", "text": typed})
    assert res.ok is False and words in res.error, res.error
    assert "Nothing was typed." in res.error
    assert act.requests == []


async def test_a_path_inside_the_chats_folder_is_typed_as_the_full_checked_path(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, tools = _setup(db_dir, monkeypatch)
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": str(want)})
    assert res.ok is True, res.error
    sent = act.requests[0]
    assert sent["action"] == "set_value"
    assert sent["dialog"] == {"checked": str(want.resolve())}


async def test_a_tasks_own_limits_refuse_too(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from iron_jarvis.deliverables import scope as scope_mod

    act, look, tools = _setup(db_dir, monkeypatch)
    seen: list[Path] = []

    def refusal_for(scope: Any, name: str, target: Path, *, touch: bool = False) -> str:
        seen.append(target)
        return "NOTHING WAS WRITTEN. March is read-only for this task."

    monkeypatch.setattr(scope_mod, "refusal_for", refusal_for)
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": str(want)}, task_scope=object())
    assert res.ok is False and "read-only for this task" in res.error
    assert seen == [want.resolve()] and act.requests == []
    # At a commit too: Save with the box read holding that path (round 9).
    act, look, tools = _setup(db_dir, monkeypatch, value=str(want))
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "7.1.2"},
                    task_scope=object())
    assert res.ok is False and "read-only for this task" in res.error and "was not pressed" in res.error
    assert act.requests == []


PROTECTED_WORDS = "one of Iron Jarvis's own protected folders"


def _protected_target(db_dir: Path, kind: str) -> Path:
    """A path INSIDE the chat's folder that is one of Iron Jarvis's own
    protected places: a registered protected folder (a chat whose folder is
    the user's home holds Iron Jarvis's own home) or a key file by its name.
    ``tools/base.safe_path`` lets both through; only
    ``acting.check_save_path``'s own protected check refuses them."""
    from iron_jarvis.core import fs_policy

    work = db_dir / "work"
    work.mkdir(exist_ok=True)
    if kind == "root":
        home = work / "Iron Jarvis" / ".ironjarvis"
        home.mkdir(parents=True)
        fs_policy.register_protected_root(home)  # tests/conftest.py restores the list after the test
        return home / "config.toml"
    return work / ".vault.key.pdf"


@pytest.mark.parametrize("kind", ["root", "key_name"])
async def test_a_path_in_iron_jarviss_protected_folders_is_refused_every_way_in(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # 35-b review round 3: the protected check in check_save_path is the only
    # thing that refuses these (safe_path does not), so each way a path
    # reaches a Save dialog is driven here.
    from iron_jarvis.core import fs_policy

    target = _protected_target(db_dir, kind)
    assert fs_policy.is_protected_path(target)
    # (1) Typed into the name box: refused before it is typed.
    act, look, tools = _setup(db_dir, monkeypatch)
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        for box in ("7.1.1.1", "7.1.1"):
            res = await tools["desktop_type"].execute({"program": "Notes", "control": box, "text": str(target)}, c)
            assert res.ok is False and PROTECTED_WORDS in res.error and "Nothing was typed." in res.error, res.error
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == []
    # (2) A Save (pressed, Enter in the box, Space on Save) while the box, as
    # read, holds it: refused before any card and before the child.
    act, look, tools = _setup(db_dir, monkeypatch, value=str(target))
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        for tool, args in [("desktop_press", {"control": "7.1.2"}),
                           ("desktop_key", {"control": "7.1.1.1", "key": "Enter"}),
                           ("desktop_key", {"control": "7.1.2", "key": "Space"})]:
            res = await tools[tool].execute({"program": "Notes", **args}, c)
            assert res.ok is False and PROTECTED_WORDS in res.error, (tool, res.error)
            assert "was not pressed, so nothing was saved" in res.error
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == []
    # (3) The child's round trip: read holding a path the chat may write, the
    # box holding the protected one when the child acts. Checked again, not
    # pressed: the first ask only.
    act, look, tools = _setup(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    act.answers = [{"ok": False, "code": "check_path", "path": str(target)}]
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "7.1.2"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and PROTECTED_WORDS in res.error and "was not pressed, so nothing was saved" in res.error, res.error
    assert answers.asked == [] and len(act.requests) == 1
    # (4) A dialog the look did not show (it opened after the look): the
    # child finds it and answers with the path it was asked to type, which is
    # checked here before a second ask; refused, nothing typed.
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES]))
    act = H.FakeAct({"ok": False, "code": "check_path", "path": str(target)})
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    typer = acting.DesktopTypeTool(store, H.Bus())
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await typer.execute({"program": "Notes", "control": "42.1.3", "text": str(target)}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and PROTECTED_WORDS in res.error and "Nothing was typed." in res.error, res.error
    assert len(act.requests) == 1 and not act.requests[0].get("dialog")


async def test_save_is_pressed_only_with_a_checked_path_pinned(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The look read a path inside the chat's folder in the box; the child
    # finds what the box holds NOW and that is checked again.
    act, look, tools = _setup(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    outside = "C:\\Elsewhere\\report.pdf"
    act.answers = [{"ok": False, "code": "check_path", "path": outside}]
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "7.1.2"})
    assert res.ok is False and "was not pressed, so nothing was saved" in res.error
    assert len(act.requests) == 1 and not act.requests[0]["dialog"]["checked"]
    inside = str(db_dir / "work" / "report.pdf")
    act.requests.clear()
    act.answers = [{"ok": False, "code": "check_path", "path": inside}, {"ok": True}]
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "7.1.2"})
    assert res.ok is True, res.error
    assert len(act.requests) == 2
    # The path checked, which the box's text is (round 9: never the raw text).
    assert act.requests[1]["dialog"]["checked"] == str(Path(inside).resolve())


@pytest.mark.parametrize("held", ["report.pdf", elsewhere("report.pdf"), ""])
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop_press", {"control": "7.1.2"}),                      # Save
        ("desktop_key", {"control": "7.1.2", "key": "Space"}),        # Space on Save
        ("desktop_key", {"control": "7.1.1.1", "key": "Enter"}),      # Enter in the name box
    ],
)
async def test_a_save_of_what_the_box_was_read_holding_is_checked_before_any_card(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, held: str, tool: str, args: dict[str, Any]
) -> None:
    # 35-b review round 2: a commit while the box (as read) holds a bare name,
    # a path anywhere else, or nothing is refused by code BEFORE the risk
    # door: no card asks about a Save the code then refuses (Enter in a box
    # would ask), and the child is never started.
    act, look, tools = _setup(db_dir, monkeypatch, value=held)
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "was not pressed, so nothing was saved" in res.error, res.error
    assert res.data["code"] == "outside"
    assert answers.asked == [] and act.requests == []


@pytest.mark.parametrize("box", ["7.1.1.1", "7.1.1"])
async def test_a_path_jarvis_typed_is_what_the_save_is_checked_on(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, box: str
) -> None:
    # The look read a bare name; Jarvis types the full path (into the edit or
    # the drop-down holding it): the Save after it, in the same reply, is
    # checked on the path typed and goes to the child, which checks the box
    # again as it is.
    act, look, tools = _setup(db_dir, monkeypatch)
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    turn = open_chat_turn(H.Answers("allow"))
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        typed = await tools["desktop_type"].execute({"program": "Notes", "control": box, "text": str(want)}, c)
        assert typed.ok is True, typed.error
        res = await tools["desktop_key"].execute({"program": "Notes", "control": "7.1.1.1", "key": "Enter"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    assert [r["action"] for r in act.requests] == ["set_value", "key"]
    assert act.requests[1]["dialog"] == {"checked": ""}  # the child checks the box again


@pytest.mark.parametrize("commit", ["Open", "&Open", "Öffnen"])
async def test_an_open_dialog_is_checked_like_a_save(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, commit: str
) -> None:
    # 35-b review round 5: no word on a button switches a check off. In a
    # program's Open dialog a file outside the chat's folder is refused in
    # words that tell the user to pick it themselves.
    act, look, tools = _setup(db_dir, monkeypatch, commit=commit)
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": elsewhere("notes.txt")})
    assert res.ok is False and "only inside this chat's folder" in res.error, res.error
    assert "pick it in the dialog yourself" in res.error and "Nothing was typed." in res.error
    assert act.requests == []
    # A file inside it: typed as the full checked path, the child told it is
    # in a file dialog.
    want = db_dir / "work" / "notes.txt"
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": "7.1.1.1", "text": str(want)})
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and act.requests[0]["dialog"] == {"checked": str(want.resolve())}


def test_the_daemon_reads_a_file_dialog_from_what_was_read() -> None:
    seen = {"window": DIALOG, "nodes": _nodes()}
    assert acting.file_dialog(seen, 2) == {"fields": ["7.1.1", "7.1.1.1"], "native": True}
    # Whatever its commit button reads (35-b review round 5): the same.
    for commit in ("Open", "&Open", "Öffnen"):
        assert acting.file_dialog({"window": DIALOG, "nodes": _nodes(commit)}, 2) == {
            "fields": ["7.1.1", "7.1.1.1"], "native": True}
    # The same controls in a window that is not Windows' dialog box: a dialog
    # the program draws itself (35-b review round 3), whatever its button
    # reads.
    for commit in ("Save", "Open"):
        drawn = acting.file_dialog({"window": H.NOTES, "nodes": _nodes(commit)}, 2)
        assert drawn == {"fields": ["7.1.1", "7.1.1.1"], "native": False}
    assert acting.dialog_title(seen, 3) == "Export report"


# --------------------------------------------- a Save dialog the program OWNS --
# 35-b review: a program's Save dialog is owned by its window, so Windows does
# not list it (``desktop_worker.op_windows`` skips owned windows) and Jarvis
# reaches it only inside a look at the program's window. Every check holds
# there exactly as in a dialog read on its own.


def _owned_nodes(value: str = "report.pdf", commit: str = "Save", folder: bool = False) -> list[dict[str, Any]]:
    """Windows' Save dialog owned by the program's window. ``commit``: what
    its aid-1 button reads (Windows shows "Open" there while a folder is
    selected in its list); ``folder``: a folder, "Reports", first in the list
    (the one selected)."""
    nodes = [
        {"depth": 0, "role": "window", "name": "Report - Notes", "enabled": True, "id": "42.1"},
        {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
        {"depth": 1, "role": "window", "name": "Export report", "enabled": True, "id": "42.1.7", "cls": "#32770"},
        {"depth": 2, "role": "combo box", "name": "File name:", "enabled": True, "id": "42.1.7.1",
         "aid": "FileNameControlHost"},
        {"depth": 3, "role": "edit", "name": "File name:", "enabled": True, "id": "42.1.7.1.1", "aid": "1001",
         "value": value},
        {"depth": 2, "role": "combo box", "name": "Save as type:", "enabled": True, "id": "42.1.7.2",
         "aid": "FileTypeControlHost"},
        {"depth": 2, "role": "list", "name": "Items View", "enabled": True, "id": "42.1.7.3"},
        {"depth": 3, "role": "list item", "name": "old.pdf", "enabled": True, "id": "42.1.7.3.1"},
        # the Details view shows a file's name as a box inside its row
        {"depth": 4, "role": "edit", "name": "Name", "enabled": True, "id": "42.1.7.3.1.1",
         "aid": "System.ItemNameDisplay", "value": "old.pdf"},
        {"depth": 2, "role": "button", "name": "New folder", "enabled": True, "id": "42.1.7.4"},
        {"depth": 2, "role": "button", "name": commit, "enabled": True, "id": "42.1.7.5", "aid": "1"},
        {"depth": 2, "role": "button", "name": "Cancel", "enabled": True, "id": "42.1.7.6", "aid": "2"},
        {"depth": 2, "role": "tree", "name": "Navigation pane", "enabled": True, "id": "42.1.7.7"},
        {"depth": 3, "role": "tree item", "name": "Documents", "enabled": True, "id": "42.1.7.7.1"},
        {"depth": 1, "role": "edit", "name": "Note", "enabled": True, "id": "42.1.9"},
    ]
    if folder:
        at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.3.1")
        nodes.insert(at, {"depth": 3, "role": "list item", "name": "Reports", "enabled": True, "id": "42.1.7.3.0"})
    return nodes


def _setup_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str = "report.pdf", commit: str = "Save",
    folder: bool = False, nodes: "list[dict[str, Any]] | None" = None,
) -> tuple[Any, Any, dict[str, Any]]:
    nodes = _owned_nodes(value, commit, folder) if nodes is None else nodes
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], nodes))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    return act, look, tools


async def test_an_owned_save_dialog_inside_the_programs_window_is_checked(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    seen = {"window": H.NOTES, "nodes": _owned_nodes()}
    assert acting.file_dialog(seen, 4) == {"fields": ["42.1.7.1", "42.1.7.1.1"], "native": True}
    assert acting.file_dialog(seen, 1) is None and acting.file_dialog(seen, 14) is None  # the program's own
    # A path outside the chat's folder, typed into the owned dialog's name box
    # (the edit and the drop-down that holds it): refused before it is typed.
    for box in ("42.1.7.1.1", "42.1.7.1"):
        res = await _do(db_dir, look, tools["desktop_type"],
                        {"program": "Notes", "control": box, "text": elsewhere("report.pdf")})
        assert res.ok is False and "only inside this chat's folder" in res.error, res.error
    assert act.requests == []
    # Inside it: typed as the full checked path.
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "42.1.7.1.1", "text": str(want)})
    assert res.ok is True, res.error
    assert act.requests[-1]["dialog"]["checked"] == str(want.resolve())
    # Save while the box, as read, holds a bare name: refused before the child.
    act.requests.clear()
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.7.5"})
    assert res.ok is False and "was not pressed, so nothing was saved" in res.error, res.error
    assert act.requests == []
    # Read holding a path inside, the box holding one outside when the child
    # acts: checked again there, not pressed.
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], _owned_nodes(str(want))))
    act.answers = [{"ok": False, "code": "check_path", "path": "C:\\Elsewhere\\report.pdf"}]
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "42.1.7.5"})
    assert res.ok is False and "was not pressed, so nothing was saved" in res.error, res.error
    assert len(act.requests) == 1 and act.requests[0]["dialog"] == {"checked": ""}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        # a file in the list: pressing, choosing or Enter on it saves over
        # that file (focusing it puts its name in the name box, 35-b review
        # round 4), and so does Enter on the list holding it
        ("desktop_press", {"control": "42.1.7.3.1"}),
        ("desktop_choose", {"control": "42.1.7.3", "option": "old.pdf"}),
        ("desktop_key", {"control": "42.1.7.3.1", "key": "Enter"}),
        ("desktop_key", {"control": "42.1.7.3.1", "key": "Space"}),
        ("desktop_key", {"control": "42.1.7.3", "key": "Enter"}),
        # a folder in the tree: Enter there opens it, or saves into it
        ("desktop_key", {"control": "42.1.7.7.1", "key": "Enter"}),
        ("desktop_key", {"control": "42.1.7.7", "key": "Enter"}),
        # the box showing a file's name inside the list (Details view): Enter
        # there is Enter on that file, and typing there renames it
        ("desktop_key", {"control": "42.1.7.3.1.1", "key": "Enter"}),
        ("desktop_type", {"control": "42.1.7.3.1.1", "text": "new.pdf"}),
        ("desktop_press", {"control": "42.1.7.7.1"}),
        # New folder writes where the dialog stands
        ("desktop_press", {"control": "42.1.7.4"}),
        ("desktop_key", {"control": "42.1.7.4", "key": "Space"}),
        ("desktop_key", {"control": "42.1.7.4", "key": "Enter"}),
        # the name box's own drop-down puts a name in it unchecked
        ("desktop_choose", {"control": "42.1.7.1", "option": "C:\\Elsewhere\\report.pdf"}),
    ],
)
async def test_anything_else_in_a_save_dialog_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any]
) -> None:
    # The box, as read, holds a path inside the chat's folder: nothing about
    # the path stops these; what they are does, before any card.
    act, look, tools = _setup_owned(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "In a Save, Export or Open dialog Jarvis only" in res.error, res.error
    assert res.data["code"] == "in_dialog"
    assert answers.asked == [] and act.requests == []


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop_choose", {"control": "42.1.7.2", "option": "PDF files"}),  # Save as type
        ("desktop_press", {"control": "42.1.7.6"}),                           # Cancel
        ("desktop_key", {"control": "42.1.7.1.1", "key": "Tab"}),
        ("desktop_key", {"control": "42.1.7.1.1", "key": "Escape"}),
        ("desktop_key", {"control": "42.1.7.3.1", "key": "Down"}),             # a key that moves, in the list
        ("desktop_press", {"control": "42.1.7.5"}),                            # Save
        ("desktop_key", {"control": "42.1.7.5", "key": "Space"}),               # Space on Save
        ("desktop_key", {"control": "42.1.7.1.1", "key": "Enter"}),
    ],
)
async def test_save_cancel_the_type_list_and_moving_keys_go_to_the_child(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any]
) -> None:
    # The box, as read, holds a path inside the chat's folder (a commit while
    # it holds anything else is refused before the child: the test above).
    act, look, tools = _setup_owned(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    answers = H.Answers("allow")  # Enter in a box asks (what it submits is not known)
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    # The child is told it is in a dialog that writes: it checks the box again.
    assert len(act.requests) == 1 and act.requests[0]["dialog"] == {"checked": ""}


async def test_a_key_outside_an_open_save_dialog_is_refused(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    # The dialog holds the keyboard: a key aimed at the program's own box
    # would land in it.
    res = await _do(db_dir, look, tools["desktop_key"], {"program": "Notes", "control": "42.1.9", "key": "Tab"})
    assert res.ok is False and "A Save or Open dialog is open in this window" in res.error, res.error
    assert act.requests == []
    # A press or a typed word goes to that control itself: not refused.
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": "42.1.9", "text": "hi"})
    assert res.ok is True, res.error
    assert "dialog" not in act.requests[-1]


# ------------------------------------------ a Save dialog the program DRAWS --
# 35-b review round 3: a Save dialog that is not Windows' dialog box (a Java,
# GTK or Qt program draws its own, in a window of its own class). A file name
# box in no Windows dialog box makes the window nearest around it a file
# dialog of the program's own: only a checked full path is typed into the
# name box, and everything else there (Save, Cancel, its lists, another box,
# any key) is left to the user.

DRAWN_WORDS = "a Save dialog the program draws itself"


def _drawn_nodes(value: str = "report.pdf", cls: str = "SunAwtDialog") -> list[dict[str, Any]]:
    return [
        {"depth": 0, "role": "window", "name": "Report - Notes", "enabled": True, "id": "42.1"},
        {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
        {"depth": 1, "role": "window", "name": "Save", "enabled": True, "id": "42.1.7", "cls": cls},
        {"depth": 2, "role": "pane", "name": "", "enabled": True, "id": "42.1.7.1"},
        {"depth": 3, "role": "edit", "name": "File Name:", "enabled": True, "id": "42.1.7.1.1", "value": value},
        {"depth": 3, "role": "combo box", "name": "Save In:", "enabled": True, "id": "42.1.7.1.2"},
        {"depth": 3, "role": "combo box", "name": "Files of Type:", "enabled": True, "id": "42.1.7.1.3"},
        {"depth": 3, "role": "list", "name": "Files", "enabled": True, "id": "42.1.7.1.4"},
        {"depth": 4, "role": "list item", "name": "old.pdf", "enabled": True, "id": "42.1.7.1.4.1"},
        {"depth": 2, "role": "edit", "name": "Folder", "enabled": True, "id": "42.1.7.2"},
        {"depth": 2, "role": "button", "name": "Save", "enabled": True, "id": "42.1.7.5", "aid": "1"},
        {"depth": 2, "role": "button", "name": "Cancel", "enabled": True, "id": "42.1.7.6", "aid": "2"},
        {"depth": 1, "role": "edit", "name": "Note", "enabled": True, "id": "42.1.9"},
    ]


def _drawn_root_nodes(value: str = "report.pdf") -> list[dict[str, Any]]:
    """The same dialog read as a window by itself (a program's dialog with no
    owner is listed as a window of its own)."""
    return [{**n, "depth": n["depth"] - 1, "id": n["id"].replace("42.1.7", "9.1", 1)}
            for n in _drawn_nodes(value) if n["id"].startswith("42.1.7")]


DRAWN_ROOT = H.window(303, H.NOTES["path"], title="Save", product="Notes", publisher="Example Software",
                      cls="Qt5QWindowIcon")


def _setup_drawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str = "report.pdf", *, root: bool = False
) -> tuple[Any, Any, dict[str, Any]]:
    window = DRAWN_ROOT if root else H.NOTES
    nodes = _drawn_root_nodes(value) if root else _drawn_nodes(value)
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([window], nodes))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    return act, look, tools


def test_a_file_name_box_in_no_windows_dialog_box_makes_its_window_a_file_dialog() -> None:
    seen = {"window": H.NOTES, "nodes": _drawn_nodes()}
    want = {"fields": ["42.1.7.1.1"], "native": False}
    for i in (2, 4, 5, 8, 10, 11):  # the dialog itself, its box, its lists, its buttons
        assert acting.file_dialog(seen, i) == want, i
    assert acting.file_dialog(seen, 1) is None and acting.file_dialog(seen, 12) is None  # the program's own
    root = {"window": DRAWN_ROOT, "nodes": _drawn_root_nodes()}
    assert acting.file_dialog(root, 2) == {"fields": ["9.1.1.1"], "native": False}
    # A window INSIDE Windows' own dialog box is not one of these: the dialog
    # box's own rules hold for everything in it (Save there is pressed once
    # the box holds a checked path).
    nodes = _owned_nodes()
    nested = nodes[:3] + [{"depth": 2, "role": "window", "name": "", "enabled": True, "id": "42.1.7.0",
                           "cls": "DUIViewWndClassName"}] + [{**n, "depth": n["depth"] + 1} for n in nodes[3:5]] \
        + nodes[5:]
    seen = {"window": H.NOTES, "nodes": nested}
    box = next(i for i, n in enumerate(nested) if n.get("aid") == "1001")
    assert acting.file_dialog(seen, box) == {"fields": ["42.1.7.1", "42.1.7.1.1"], "native": True}


@pytest.mark.parametrize("root", [False, True])
async def test_only_a_checked_path_is_typed_into_a_dialog_the_program_draws(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, root: bool
) -> None:
    act, look, tools = _setup_drawn(db_dir, monkeypatch, root=root)
    box = "9.1.1.1" if root else "42.1.7.1.1"
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": box, "text": elsewhere("report.pdf")})
    assert res.ok is False and "only inside this chat's folder" in res.error, res.error
    assert "Nothing was typed." in res.error and act.requests == []
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": box, "text": str(want)})
    assert res.ok is True, res.error
    assert act.requests[-1]["dialog"] == {"checked": str(want.resolve())}


_DRAWN_STEPS = [
    ("desktop_press", {"control": "42.1.7.5"}),                            # Save (even with id 1)
    ("desktop_press", {"control": "42.1.7.6"}),                            # Cancel
    ("desktop_key", {"control": "42.1.7.1.1", "key": "Enter"}),            # Enter in the name box
    ("desktop_key", {"control": "42.1.7.5", "key": "Space"}),              # Space on Save
    ("desktop_key", {"control": "42.1.7.1.1", "key": "Tab"}),              # a key that moves
    ("desktop_key", {"control": "42.1.7.1.1", "key": "Escape"}),
    ("desktop_choose", {"control": "42.1.7.1.2", "option": "Documents"}),  # the folder list
    ("desktop_choose", {"control": "42.1.7.1.3", "option": "PDF files"}),  # the type list
    ("desktop_choose", {"control": "42.1.7.1.4", "option": "old.pdf"}),    # a file in its list
    ("desktop_press", {"control": "42.1.7.1.4.1"}),
    ("desktop_type", {"control": "42.1.7.2", "text": "C:\\Elsewhere"}),    # another box (a folder)
]


@pytest.mark.parametrize(("tool", "args"), _DRAWN_STEPS)
async def test_everything_else_in_a_dialog_the_program_draws_is_left_to_you(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any]
) -> None:
    # The box, as read, holds a path inside the chat's folder: nothing about
    # the path stops these; the dialog being the program's own does.
    act, look, tools = _setup_drawn(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and DRAWN_WORDS in res.error and "Nothing was done." in res.error, res.error
    assert res.data["code"] == "in_dialog"
    assert answers.asked == [] and act.requests == []


async def test_a_key_outside_a_dialog_the_program_draws_is_refused_and_its_own_controls_work(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, tools = _setup_drawn(db_dir, monkeypatch)
    res = await _do(db_dir, look, tools["desktop_key"], {"program": "Notes", "control": "42.1.9", "key": "Tab"})
    assert res.ok is False and "A Save or Open dialog is open in this window" in res.error, res.error
    assert act.requests == []
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": "42.1.9", "text": "hi"})
    assert res.ok is True, res.error
    assert "dialog" not in act.requests[-1]


# ------------------------------------------------------------ the child side --


class El:
    #: The control that holds the keyboard (``_uia_over`` clears it): the one
    #: last focused, unless its ``on_focus`` hands the keyboard on, the way a
    #: dialog gives it to its file name box (35-b review round 7).
    focused: "El | None" = None

    @property
    def CurrentHasKeyboardFocus(self) -> bool:  # noqa: N802 — UI Automation's name
        return El.focused is self

    def __init__(self, name: str, ctype: int, aid: str = "", rid: str = "", value: str = "",
                 kids: "list[El] | None" = None, cls: str = "") -> None:
        self.CurrentName = name
        self.CurrentControlType = ctype
        self.CurrentAutomationId = aid
        self.CurrentClassName = cls
        self.CurrentProcessId = 100
        self.CurrentIsEnabled = True
        self.CurrentIsPassword = False
        self.kids = kids or []
        self.rid = rid
        self.value = value
        self.calls: list[str] = []
        #: What the program does when the keyboard comes to this control (a
        #: file focused in a Save dialog's list puts its name in the box).
        self.on_focus: Any = None

    def GetRuntimeId(self) -> list[int]:  # noqa: N802 — UI Automation's name
        return [int(x) for x in self.rid.split(".")] if self.rid else []

    def SetFocus(self) -> None:  # noqa: N802
        self.calls.append("focus")
        El.focused = self
        if self.on_focus is not None:
            self.on_focus()

    def GetCurrentPropertyValue(self, _pid: Any) -> str:  # noqa: N802
        return self.value

    def GetCurrentPattern(self, pid: Any) -> Any:  # noqa: N802
        el = self

        class Pattern:
            CurrentIsReadOnly = False

            def QueryInterface(self, _iface: Any) -> Any:  # noqa: N802
                return self

            def Invoke(self) -> None:  # noqa: N802
                el.calls.append("invoke")

            def SetValue(self, v: str) -> None:  # noqa: N802
                el.calls.append(f"set:{v}")
                el.value = v

        return Pattern() if pid in ("invoke", "value") else None


def _child(monkeypatch: pytest.MonkeyPatch, box_value: str) -> tuple[El, El, Any]:
    box = El("File name:", 50004, aid="1001", rid="7.1.1.1", value=box_value)
    save = El("Save", 50000, aid="1", rid="7.1.2")
    root = El("Export report", 50032, rid="7.1", kids=[El("File name:", 50003, "FileNameControlHost", "7.1.1", kids=[box]),
                                                     save])
    facts = {"id": "w202", "hwnd": 202, "pid": 100, "path": DIALOG["path"], "cls": "#32770"}
    _uia_over(monkeypatch, root)
    return box, save, facts


def _uia_over(monkeypatch: pytest.MonkeyPatch, root: El) -> list[str]:
    """A pretend UI Automation over the tree of ``root`` (nothing real).
    Returns the keys the child would have sent. The keyboard is on
    ``El.focused`` (cleared here)."""
    El.focused = None

    class Walker:
        def GetFirstChildElement(self, el: El) -> "El | None":  # noqa: N802
            if getattr(el, "gone", False):
                raise OSError("the control went away")  # what is under it cannot be read
            return el.kids[0] if el.kids else None

        def GetNextSiblingElement(self, el: El) -> "El | None":  # noqa: N802
            stack = [root]
            while stack:
                p = stack.pop()
                if el in p.kids:
                    i = p.kids.index(el)
                    return p.kids[i + 1] if i + 1 < len(p.kids) else None
                stack.extend(p.kids)
            return None

        def GetParentElement(self, el: El) -> "El | None":  # noqa: N802
            stack = [root]
            while stack:
                p = stack.pop()
                if any(k is el for k in p.kids):
                    return p
                stack.extend(p.kids)
            return None

    class UIA:
        UIA_ValueValuePropertyId = 1
        UIA_InvokePatternId = "invoke"
        UIA_ValuePatternId = "value"
        UIA_TogglePatternId = "toggle"
        UIA_SelectionItemPatternId = "select"
        UIA_ExpandCollapsePatternId = "expand"
        IUIAutomationInvokePattern = IUIAutomationValuePattern = object

    class Auto:
        ControlViewWalker = Walker()

        def ElementFromHandle(self, _h: int) -> El:  # noqa: N802
            return root

        def GetFocusedElement(self) -> "El | None":  # noqa: N802
            return El.focused

        def CompareElements(self, a: Any, b: Any) -> bool:  # noqa: N802
            return a is b

    monkeypatch.setattr(W, "_automation", lambda: (UIA, Auto()))
    monkeypatch.setattr(W, "_window_pid", lambda hwnd: 100)
    # Nothing here may reach the real keyboard, whatever the code under test does.
    sent: list[str] = []
    monkeypatch.setattr(A, "send_key", sent.append)
    monkeypatch.setattr(A, "wait_idle", lambda: True)
    monkeypatch.setattr(A, "idle_ms", lambda: 10_000)
    monkeypatch.setattr(A, "in_front", lambda hwnd: True)
    monkeypatch.setattr(A, "has_focus", lambda el, uia, key="": True)
    monkeypatch.setattr(A, "_sleep", lambda s: None)
    return sent


def test_the_child_types_only_the_checked_path_into_the_name_box(monkeypatch: pytest.MonkeyPatch) -> None:
    box, _save, facts = _child(monkeypatch, "")
    req = {"action": "set_value", "value": "C:\\Elsewhere\\x.pdf",
           "element": {"id": "7.1.1.1", "name": "File name:", "role": "edit"}}
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and out["path"] == "C:\\Elsewhere\\x.pdf"
    assert box.calls == []
    req["dialog"] = {"checked": "C:\\Work\\March\\report.pdf"}
    out = A._act(dict(req), facts, A.Act())
    assert out == {"ok": True} and box.calls == ["set:C:\\Work\\March\\report.pdf"]


def test_the_child_presses_save_only_while_the_box_holds_the_checked_path(monkeypatch: pytest.MonkeyPatch) -> None:
    box, save, facts = _child(monkeypatch, "C:\\Elsewhere\\x.pdf")
    req = {"action": "press", "element": {"id": "7.1.2", "name": "Save", "role": "button"},
           "dialog": {"checked": "C:\\Work\\report.pdf"}}
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and save.calls == []
    # The same path, spelled another way, as Windows reads names (elsewhere,
    # where only the Linux release runs this, the same text).
    box.value = "c:/work/REPORT.pdf" if os.name == "nt" else "C:\\Work\\report.pdf"
    out = A._act(dict(req), facts, A.Act())
    assert out == {"ok": True} and save.calls == ["invoke"]
    # Enter in a file dialog is the same commit.
    box.value = "C:\\Elsewhere\\x.pdf"
    key = {"action": "key", "key": "Enter", "element": {"id": "7.1.1.1", "name": "File name:", "role": "edit"},
           "dialog": {"checked": "C:\\Work\\report.pdf"}}
    out = A._act(dict(key), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path"


def test_the_child_refuses_a_control_that_changed_since_the_look(monkeypatch: pytest.MonkeyPatch) -> None:
    _box, save, facts = _child(monkeypatch, "")
    out = A._act({"action": "press", "element": {"id": "7.1.2", "name": "Delete", "role": "button"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "changed" and save.calls == []
    out = A._act({"action": "press", "element": {"id": "9.9", "name": "Save", "role": "button"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "changed"


def test_an_action_that_had_not_started_never_starts_after_the_answer() -> None:
    act = A.Act()
    assert act.close() is False  # the child answered "slow": nothing began
    assert act.go() is False      # and the action thread can no longer start it


def _owned_child(
    monkeypatch: pytest.MonkeyPatch, box_value: str, commit: str = "Save", folder: bool = False
) -> tuple[dict[str, El], list[str], Any]:
    """The program's window with its OWNED Save dialog inside it, as UI
    Automation shows it (the window Jarvis acts in is the program's own).
    ``commit``: what its aid-1 button reads; ``folder``: a folder, "Reports",
    first in its list (focusing a folder puts nothing in the name box)."""
    els = {
        "export": El("Export", 50000, rid="42.1.2"),
        "box": El("File name:", 50004, aid="1001", rid="42.1.7.1.1", value=box_value),
        "type_item": El("PDF files", 50007, rid="42.1.7.2.1"),
        "folder_item": El("Reports", 50007, rid="42.1.7.3.0"),
        "item": El("old.pdf", 50007, rid="42.1.7.3.1"),
        "new_folder": El("New folder", 50000, rid="42.1.7.4"),
        "save": El(commit, 50000, aid="1", rid="42.1.7.5"),
        "cancel": El("Cancel", 50000, aid="2", rid="42.1.7.6"),
        "tree_item": El("Documents", 50024, rid="42.1.7.7.1"),
        "note": El("Note", 50004, rid="42.1.9"),
        # the Details view shows a file's name as a box inside its row
        "item_name": El("Name", 50004, aid="System.ItemNameDisplay", rid="42.1.7.3.1.1", value="old.pdf"),
    }
    els["item"].kids = [els["item_name"]]
    els["name_combo"] = El("File name:", 50003, "FileNameControlHost", "42.1.7.1", kids=[els["box"]])
    els["type_combo"] = El("Save as type:", 50003, "FileTypeControlHost", "42.1.7.2", kids=[els["type_item"]])
    els["list"] = El("Items View", 50008, rid="42.1.7.3", kids=([els["folder_item"]] if folder else []) + [els["item"]])
    els["tree"] = El("Navigation pane", 50023, rid="42.1.7.7", kids=[els["tree_item"]])
    els["dialog"] = El("Export report", 50032, rid="42.1.7", cls="#32770", kids=[
        els["name_combo"], els["type_combo"], els["list"], els["new_folder"], els["save"], els["cancel"],
        els["tree"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="AppWindowClass",
              kids=[els["export"], els["dialog"], els["note"]])

    def _picked(item: El) -> Any:
        # A single-select Save dialog: the file focused is the file picked,
        # and Windows puts its name in the name box.
        return lambda: setattr(els["box"], "value", item.CurrentName)

    els["item"].on_focus = _picked(els["item"])
    els["item_name"].on_focus = _picked(els["item"])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "AppWindowClass"}
    return els, sent, facts


def _el(els: dict[str, El], key: str, role: str) -> dict[str, str]:
    return {"id": els[key].rid, "name": els[key].CurrentName, "role": role}


def test_the_child_finds_an_owned_save_dialog_inside_the_programs_window(monkeypatch: pytest.MonkeyPatch) -> None:
    els, _sent, facts = _owned_child(monkeypatch, "report.pdf")
    # Typing into its name box: only the checked path.
    req = {"action": "set_value", "value": "C:\\Elsewhere\\x.pdf", "element": _el(els, "box", "edit")}
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and out["path"] == "C:\\Elsewhere\\x.pdf"
    assert els["box"].calls == []
    out = A._act({**req, "dialog": {"checked": "C:\\Work\\March\\report.pdf"}}, facts, A.Act())
    assert out == {"ok": True} and els["box"].calls == ["set:C:\\Work\\March\\report.pdf"]
    # Save: only while the box holds the checked path.
    els["box"].value = "C:\\Elsewhere\\x.pdf"
    press = {"action": "press", "element": _el(els, "save", "button"), "dialog": {"checked": "C:\\Work\\report.pdf"}}
    out = A._act(dict(press), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and out["path"] == "C:\\Elsewhere\\x.pdf"
    assert els["save"].calls == []
    els["box"].value = "C:\\Work\\report.pdf"
    assert A._act(dict(press), facts, A.Act()) == {"ok": True} and els["save"].calls == ["invoke"]


@pytest.mark.parametrize(
    ("req", "target"),
    [
        ({"action": "press", "element": ("item", "list item")}, "item"),
        ({"action": "choose", "option": "old.pdf", "element": ("list", "list")}, "item"),
        ({"action": "press", "element": ("new_folder", "button")}, "new_folder"),
        ({"action": "key", "key": "Space", "element": ("new_folder", "button")}, "new_folder"),
        ({"action": "key", "key": "Enter", "element": ("new_folder", "button")}, "new_folder"),
        ({"action": "choose", "option": "C:\\Elsewhere\\x.pdf", "element": ("name_combo", "combo box")}, "box"),
        # 35-b review round 4: Enter on a file in the list (focusing it puts
        # its name in the box, and Enter saves over it), on the list, on a
        # folder in the tree and on the tree.
        ({"action": "key", "key": "Enter", "element": ("item", "list item")}, "item"),
        ({"action": "key", "key": "Enter", "element": ("list", "list")}, "list"),
        ({"action": "key", "key": "Enter", "element": ("tree_item", "tree item")}, "tree_item"),
        ({"action": "key", "key": "Enter", "element": ("tree", "tree")}, "tree"),
        # the box showing a file's name inside the list: Enter on it, typing
        # into it (it would rename the file)
        ({"action": "key", "key": "Enter", "element": ("item_name", "edit")}, "item_name"),
        ({"action": "set_value", "value": "new.pdf", "element": ("item_name", "edit")}, "item_name"),
    ],
)
def test_the_child_refuses_anything_else_in_a_save_dialog(
    monkeypatch: pytest.MonkeyPatch, req: dict[str, Any], target: str
) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    key, role = req.pop("element")
    out = A._act({**req, "element": _el(els, key, role), "dialog": {"checked": "C:\\Work\\report.pdf"}},
                 facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert els[target].calls == [] and sent == []
    assert els["box"].value == "C:\\Work\\report.pdf"  # nothing was focused, nothing put in the box


@pytest.mark.parametrize(("key", "on"), [("Enter", "box"), ("Space", "save")])
def test_the_child_checks_the_box_again_after_it_moves_the_keyboard(
    monkeypatch: pytest.MonkeyPatch, key: str, on: str
) -> None:
    # 35-b review round 4: a commit key is sent to the control after the
    # child puts the keyboard on it, and that can change what the box holds
    # (a program that fills it on focus, a file picked). The box is checked
    # again after the focus moved, just before the key: not sent.
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    els[on].on_focus = lambda: setattr(els["box"], "value", "C:\\Elsewhere\\old.pdf")
    role = "edit" if on == "box" else "button"
    out = A._act({"action": "key", "key": key, "element": _el(els, on, role),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path", out
    assert out["path"] == "C:\\Elsewhere\\old.pdf"
    assert els[on].calls == ["focus"] and sent == []
    # The box unchanged by the focus: the key goes.
    els[on].on_focus = None
    els["box"].value = "C:\\Work\\report.pdf"
    out = A._act({"action": "key", "key": key, "element": _el(els, on, role),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out == {"ok": True} and sent == [key]


def test_the_child_lets_the_type_list_cancel_and_moving_keys_through(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "report.pdf")
    out = A._act({"action": "choose", "option": "PDF files", "element": _el(els, "type_combo", "combo box")},
                 facts, A.Act())
    assert out == {"ok": True} and els["type_item"].calls == ["invoke"]
    assert A._act({"action": "press", "element": _el(els, "cancel", "button")}, facts, A.Act()) == {"ok": True}
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "box", "edit")}, facts, A.Act())
    assert out == {"ok": True} and sent == ["Tab"]
    # Enter is the commit: refused while the box holds an unchecked name.
    out = A._act({"action": "key", "key": "Enter", "element": _el(els, "box", "edit")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and sent == ["Tab"]
    # A key that moves, on a file in the list: sent (it picks no Save).
    out = A._act({"action": "key", "key": "Down", "element": _el(els, "item", "list item")}, facts, A.Act())
    assert out == {"ok": True} and sent == ["Tab", "Down"]


class _RealReader:
    """``desktop/client.ask`` answered by the SHIPPED reading child's own
    ``op_look`` (``desktop_worker``), over a pretend UI Automation tree: the
    look the daemon keeps is what the real reader makes, not a hand-written
    list (35-b review round 2: the reader never wrote a nested window's
    class, so the daemon never found an owned Save dialog)."""

    def __init__(self, window: dict[str, Any]) -> None:
        self.window = window

    async def __call__(self, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        if request.get("op") == "windows":
            return {"ok": True, "windows": [dict(self.window)]}
        if request.get("op") == "look":
            return W.op_look(dict(request))
        return {"ok": False, "code": "bad_request", "error": "not understood"}


async def test_the_daemon_finds_an_owned_save_dialog_in_what_the_real_reader_read(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    els, sent, facts = _owned_child(monkeypatch, elsewhere("report.pdf"))
    facts = {**facts, "title": H.NOTES["title"], "product": "Notes", "rect": H.NOTES["rect"]}
    monkeypatch.setattr(W, "_checked", lambda req: (facts, None))
    monkeypatch.setattr(desktop_client, "ask", _RealReader(H.NOTES))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow", "allow", "allow", "allow")
    turn = open_chat_turn(answers)
    (db_dir / "work").mkdir()
    try:
        c = H.ctx(db_dir / "work", turn)
        seen = await look.execute({"program": "Notes"}, c)
        assert seen.ok is True, seen.error
        mine = acting._seen(turn, "", H.NOTES["id"])
        assert mine is not None
        nodes = mine["nodes"]
        dialog = next(n for n in nodes if n["role"] == "window" and n["depth"] > 0)
        assert dialog["cls"] == "#32770" and "cls" not in nodes[0]
        box = next(i for i, n in enumerate(nodes) if n.get("aid") == "1001")
        assert acting.file_dialog(mine, box) == {"fields": ["42.1.7.1", "42.1.7.1.1"], "native": True}
        assert "#32770" not in seen.output  # the class is never shown to the model
        # Each refused by the daemon, before any card and before the child.
        for tool, args, words in [
            ("desktop_type", {"control": "42.1.7.1.1", "text": elsewhere("x.pdf")}, "only inside this chat's folder"),
            ("desktop_key", {"control": "42.1.7.1.1", "key": "Enter"}, "was not pressed, so nothing was saved"),
            ("desktop_press", {"control": "42.1.7.3.1"}, "In a Save, Export or Open dialog Jarvis only"),
            ("desktop_key", {"control": "42.1.9", "key": "Tab"}, "A Save or Open dialog is open in this window"),
        ]:
            res = await tools[tool].execute({"program": "Notes", **args}, c)
            assert res.ok is False and words in res.error, (tool, args, res.error)
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == []
    assert all(el.calls == [] for el in els.values()) and sent == []


def test_the_child_refuses_a_key_outside_an_open_save_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Elsewhere\\x.pdf")
    out = A._act({"action": "key", "key": "Enter", "element": _el(els, "note", "edit")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "dialog_open", out
    assert sent == [] and els["note"].calls == []
    # A press of the program's own button goes to that button itself.
    assert A._act({"action": "press", "element": _el(els, "export", "button")}, facts, A.Act()) == {"ok": True}
    assert els["export"].calls == ["invoke"]


def _drawn_child(monkeypatch: pytest.MonkeyPatch, box_value: str) -> tuple[dict[str, El], list[str], Any]:
    """The program's window with a Save dialog it DRAWS ITSELF inside it (a
    window of the program's own class, not Windows' dialog box), as UI
    Automation shows it."""
    els = {
        "export": El("Export", 50000, rid="42.1.2"),
        "box": El("File Name:", 50004, rid="42.1.7.1.1", value=box_value),
        "folder_item": El("Documents", 50007, rid="42.1.7.1.2.1"),
        "item": El("old.pdf", 50007, rid="42.1.7.1.4.1"),
        "folder": El("Folder", 50004, rid="42.1.7.2"),
        "save": El("Save", 50000, aid="1", rid="42.1.7.5"),
        "cancel": El("Cancel", 50000, aid="2", rid="42.1.7.6"),
        "note": El("Note", 50004, rid="42.1.9"),
    }
    els["save_in"] = El("Save In:", 50003, rid="42.1.7.1.2", kids=[els["folder_item"]])
    els["list"] = El("Files", 50008, rid="42.1.7.1.4", kids=[els["item"]])
    els["pane"] = El("", 50033, rid="42.1.7.1", kids=[els["box"], els["save_in"], els["list"]])
    els["dialog"] = El("Save", 50032, rid="42.1.7", cls="SunAwtDialog",
                       kids=[els["pane"], els["folder"], els["save"], els["cancel"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="SunAwtFrame",
              kids=[els["export"], els["dialog"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "SunAwtFrame"}
    return els, sent, facts


def test_the_child_types_only_the_checked_path_in_a_dialog_the_program_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    els, _sent, facts = _drawn_child(monkeypatch, "report.pdf")
    req = {"action": "set_value", "value": "C:\\Elsewhere\\x.pdf", "element": _el(els, "box", "edit")}
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and out["path"] == "C:\\Elsewhere\\x.pdf"
    assert els["box"].calls == []
    out = A._act({**req, "dialog": {"checked": "C:\\Work\\March\\report.pdf"}}, facts, A.Act())
    assert out == {"ok": True} and els["box"].calls == ["set:C:\\Work\\March\\report.pdf"]


@pytest.mark.parametrize(
    ("req", "target"),
    [
        ({"action": "press", "element": ("save", "button")}, "save"),
        ({"action": "press", "element": ("cancel", "button")}, "cancel"),
        ({"action": "key", "key": "Enter", "element": ("box", "edit")}, "box"),
        ({"action": "key", "key": "Space", "element": ("save", "button")}, "save"),
        ({"action": "key", "key": "Tab", "element": ("box", "edit")}, "box"),
        ({"action": "choose", "option": "Documents", "element": ("save_in", "combo box")}, "folder_item"),
        ({"action": "choose", "option": "old.pdf", "element": ("list", "list")}, "item"),
        ({"action": "set_value", "value": "C:\\Elsewhere", "element": ("folder", "edit")}, "folder"),
    ],
)
def test_the_child_leaves_everything_else_in_a_dialog_the_program_draws_to_you(
    monkeypatch: pytest.MonkeyPatch, req: dict[str, Any], target: str
) -> None:
    # Even with the box holding exactly the path the daemon checked.
    els, sent, facts = _drawn_child(monkeypatch, "C:\\Work\\report.pdf")
    key, role = req.pop("element")
    out = A._act({**req, "element": _el(els, key, role), "dialog": {"checked": "C:\\Work\\report.pdf"}},
                 facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert DRAWN_WORDS in out["error"]
    assert els[target].calls == [] and sent == []


def test_the_child_refuses_a_key_outside_a_dialog_the_program_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _drawn_child(monkeypatch, "C:\\Work\\report.pdf")
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "note", "edit")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "dialog_open", out
    assert sent == []
    assert A._act({"action": "press", "element": _el(els, "export", "button")}, facts, A.Act()) == {"ok": True}
    assert els["export"].calls == ["invoke"]


# ------------------------------------------- what is NOT a file name box --
# 35-b review round 4: Windows gives the edit of EVERY drop-down the id 1001,
# and a program's own forms number their controls from 1000, so 1001 is a
# file name box's id only INSIDE the file name drop-down (1148 in the older
# Save dialog, FileNameControlHost in today's). Outside a Windows dialog box
# a box is a file name box by its name alone (or Windows' own word for the
# drop-down), never by a number. A window with a 1001 box that is not a Save
# dialog is acted in as any other.

from iron_jarvis.desktop import dialogs as D  # noqa: E402

FORM = H.window(404, H.NOTES["path"], title="Picture - Notes", product="Notes", publisher="Example Software",
                cls="NotesMainWnd")
GOTO = H.window(405, H.NOTES["path"], title="Go to line", product="Notes", publisher="Example Software",
                cls="#32770")


def _form_nodes() -> list[dict[str, Any]]:
    """A program's own window whose first box has the id 1001."""
    return [
        {"depth": 0, "role": "window", "name": "Picture - Notes", "enabled": True, "id": "42.1"},
        {"depth": 1, "role": "edit", "name": "Width", "enabled": True, "id": "42.1.1", "aid": "1001", "value": "640"},
        {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2", "aid": "1002"},
        {"depth": 1, "role": "combo box", "name": "Size", "enabled": True, "id": "42.1.4", "aid": "1148"},
        {"depth": 2, "role": "edit", "name": "Size", "enabled": True, "id": "42.1.4.1", "aid": "1001", "value": "12"},
        {"depth": 1, "role": "edit", "name": "Note", "enabled": True, "id": "42.1.3", "aid": "1003"},
    ]


def _goto_nodes() -> list[dict[str, Any]]:
    """A Windows dialog box that is not a Save dialog, its box with id 1001
    (and a drop-down of its own holding another 1001)."""
    return [
        {"depth": 0, "role": "window", "name": "Go to line", "enabled": True, "id": "8.1"},
        {"depth": 1, "role": "edit", "name": "Line number:", "enabled": True, "id": "8.1.1", "aid": "1001",
         "value": "1"},
        {"depth": 1, "role": "combo box", "name": "Find what:", "enabled": True, "id": "8.1.4", "aid": "1152"},
        {"depth": 2, "role": "edit", "name": "Find what:", "enabled": True, "id": "8.1.4.1", "aid": "1001"},
        {"depth": 1, "role": "button", "name": "Go to", "enabled": True, "id": "8.1.2", "aid": "1"},
        {"depth": 1, "role": "button", "name": "Cancel", "enabled": True, "id": "8.1.3", "aid": "2"},
    ]


def _foreign(host: str = "FileNameControlHost", cls: str = "#32770") -> list[dict[str, Any]]:
    """Windows' own Save dialog in another language: its boxes are found by
    their ids, the edit 1001 inside the file name drop-down."""
    return [
        {"depth": 0, "role": "window", "name": "Bericht exportieren", "enabled": True, "id": "7.1"},
        {"depth": 1, "role": "combo box", "name": "Dateiname:", "enabled": True, "id": "7.1.1", "aid": host},
        {"depth": 2, "role": "edit", "name": "Dateiname:", "enabled": True, "id": "7.1.1.1", "aid": "1001",
         "value": "bericht.pdf"},
        {"depth": 1, "role": "button", "name": "Speichern", "enabled": True, "id": "7.1.2", "aid": "1"},
        {"depth": 1, "role": "button", "name": "Abbrechen", "enabled": True, "id": "7.1.3", "aid": "2"},
    ]


def test_an_id_of_1001_alone_is_not_a_file_name_box() -> None:
    assert D.dialogs(_form_nodes(), "NotesMainWnd") == []
    assert D.dialogs(_goto_nodes(), "#32770") == []
    # The same inside a program's window, the dialog box owned by it.
    nested = [_form_nodes()[0]] + [{**n, "depth": n["depth"] + 1, **({"cls": "#32770"} if i == 0 else {})}
                                   for i, n in enumerate(_goto_nodes())]
    assert nested[1]["role"] == "window" and nested[1]["cls"] == "#32770"
    assert D.dialogs(nested, "NotesMainWnd") == []


@pytest.mark.parametrize("host", ["FileNameControlHost", "1148"])
def test_windows_own_save_dialog_is_found_by_its_ids_in_any_language(host: str) -> None:
    found = D.dialogs(_foreign(host), "#32770")
    assert found == [{"at": 0, "end": 5, "boxes": [1, 2], "native": True}]
    # The words of the drop-down's id, outside a Windows dialog box: still a
    # file name box (no program's own form gives a control that id); a number
    # there is not.
    drawn = D.dialogs(_foreign(host), "SunAwtDialog")
    if host == "FileNameControlHost":
        assert drawn == [{"at": 0, "end": 5, "boxes": [1, 2], "native": False}]
    else:
        assert drawn == []


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop_press", {"control": "42.1.2"}),                       # Export
        ("desktop_type", {"control": "42.1.1", "text": "42"}),          # the box with id 1001
        ("desktop_type", {"control": "42.1.4.1", "text": "14"}),        # a drop-down's own 1001 box
        ("desktop_key", {"control": "42.1.3", "key": "Tab"}),           # a key elsewhere in the window
    ],
)
async def test_a_window_with_a_1001_box_is_acted_in_as_any_other(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any]
) -> None:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([FORM], _form_nodes()))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(FORM["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(FORM["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    res = await _do(db_dir, look, tools[tool], {"program": "Notes", **args})
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and "dialog" not in act.requests[0]
    if tool == "desktop_type":
        assert act.requests[0]["value"] == args["text"]  # what was asked, not a path


@pytest.mark.parametrize(
    ("tool", "args", "cards"),
    [
        ("desktop_type", {"control": "8.1.1", "text": "42"}, 0),
        ("desktop_type", {"control": "8.1.4.1", "text": "milk"}, 0),
        ("desktop_press", {"control": "8.1.2"}, 0),                     # its OK button (id 1)
        ("desktop_key", {"control": "8.1.1", "key": "Enter"}, 1),       # Enter in a box asks, as anywhere
    ],
)
async def test_a_windows_dialog_box_with_a_1001_box_is_not_a_save_dialog(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any], cards: int
) -> None:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([GOTO], _goto_nodes()))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(GOTO["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(GOTO["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and "dialog" not in act.requests[0]
    assert len(answers.asked) == cards


def test_the_child_acts_in_a_window_with_a_1001_box_as_in_any_other(monkeypatch: pytest.MonkeyPatch) -> None:
    els = {
        "width": El("Width", 50004, aid="1001", rid="42.1.1"),
        "export": El("Export", 50000, aid="1002", rid="42.1.2"),
        "note": El("Note", 50004, aid="1003", rid="42.1.3"),
    }
    root = El("Picture - Notes", 50032, rid="42.1", cls="NotesMainWnd",
              kids=[els["width"], els["export"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w404", "hwnd": 404, "pid": 100, "path": H.NOTES["path"], "cls": "NotesMainWnd"}
    assert A._act({"action": "press", "element": _el(els, "export", "button")}, facts, A.Act()) == {"ok": True}
    assert els["export"].calls == ["invoke"]
    out = A._act({"action": "set_value", "value": "42", "element": _el(els, "width", "edit")}, facts, A.Act())
    assert out == {"ok": True} and els["width"].calls == ["set:42"]
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "note", "edit")}, facts, A.Act())
    assert out == {"ok": True} and sent == ["Tab"]
    # A Windows dialog box with a 1001 box ("Go to line"): not a Save dialog.
    box = El("Line number:", 50004, aid="1001", rid="8.1.1", value="1")
    ok = El("Go to", 50000, aid="1", rid="8.1.2")
    goto = El("Go to line", 50032, rid="8.1", kids=[box, ok])
    _uia_over(monkeypatch, goto)
    facts = {"id": "w405", "hwnd": 405, "pid": 100, "path": H.NOTES["path"], "cls": "#32770"}
    out = A._act({"action": "set_value", "value": "42", "element": {"id": "8.1.1", "name": "Line number:",
                                                                     "role": "edit"}}, facts, A.Act())
    assert out == {"ok": True} and box.calls == ["set:42"]
    out = A._act({"action": "press", "element": {"id": "8.1.2", "name": "Go to", "role": "button"}}, facts, A.Act())
    assert out == {"ok": True} and ok.calls == ["invoke"]


def test_the_child_finds_windows_own_save_dialog_in_another_language(monkeypatch: pytest.MonkeyPatch) -> None:
    box = El("Dateiname:", 50004, aid="1001", rid="7.1.1.1", value="C:\\Anderswo\\x.pdf")
    save = El("Speichern", 50000, aid="1", rid="7.1.2")
    root = El("Bericht exportieren", 50032, rid="7.1",
              kids=[El("Dateiname:", 50003, "FileNameControlHost", "7.1.1", kids=[box]), save])
    _uia_over(monkeypatch, root)
    facts = {"id": "w202", "hwnd": 202, "pid": 100, "path": DIALOG["path"], "cls": "#32770"}
    out = A._act({"action": "set_value", "value": "C:\\Anderswo\\x.pdf",
                  "element": {"id": "7.1.1.1", "name": "Dateiname:", "role": "edit"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and box.calls == []
    out = A._act({"action": "press", "element": {"id": "7.1.2", "name": "Speichern", "role": "button"},
                  "dialog": {"checked": "C:\\Work\\bericht.pdf"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and save.calls == []


# ------------------------------------ whatever its buttons read (review 5) --
# Windows' own Save dialog relabels its Save button "Open" while a folder is
# selected in its list, and Jarvis gets there by itself (a key that moves in
# the list is allowed). No word on a button switches a check off: every file
# dialog is checked as one that writes, in the daemon and in the child.

IN_WORDS = "In a Save, Export or Open dialog Jarvis only"
RELABELS = ["Open", "&Open", "Öffnen"]


@pytest.mark.parametrize("commit", RELABELS)
@pytest.mark.parametrize(
    ("tool", "args", "value", "words", "code"),
    [
        # a path anywhere else typed into the name box
        ("desktop_type", {"control": "42.1.7.1.1", "text": elsewhere("report.pdf")}, "report.pdf",
         "only inside this chat's folder", "outside"),
        # Enter on a file in the list (focusing it puts its name in the box)
        ("desktop_key", {"control": "42.1.7.3.1", "key": "Enter"}, "", IN_WORDS, "in_dialog"),
        # New folder (it writes where the dialog stands)
        ("desktop_press", {"control": "42.1.7.4"}, "", IN_WORDS, "in_dialog"),
        # its aid-1 button while the box holds a path anywhere else
        ("desktop_press", {"control": "42.1.7.5"}, elsewhere("report.pdf"),
         "was not pressed, so nothing was saved", "outside"),
    ],
)
async def test_a_save_dialog_whose_button_reads_open_is_checked_the_same(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, commit: str, tool: str, args: dict[str, Any], value: str,
    words: str, code: str,
) -> None:
    value = value or str(db_dir / "work" / "report.pdf")
    act, look, tools = _setup_owned(db_dir, monkeypatch, value=value, commit=commit, folder=True)
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and words in res.error, res.error
    assert res.data["code"] == code
    assert answers.asked == [] and act.requests == []


@pytest.mark.parametrize("commit", RELABELS)
@pytest.mark.parametrize(
    ("req", "box", "code", "target"),
    [
        ({"action": "set_value", "value": "C:\\Elsewhere\\report.pdf", "element": ("box", "edit")},
         "report.pdf", "check_path", "box"),
        ({"action": "key", "key": "Enter", "element": ("item", "list item"),
          "dialog": {"checked": "C:\\Work\\report.pdf"}}, "C:\\Work\\report.pdf", "in_dialog", "item"),
        ({"action": "press", "element": ("new_folder", "button")}, "C:\\Work\\report.pdf", "in_dialog",
         "new_folder"),
        ({"action": "press", "element": ("save", "button")}, "C:\\Elsewhere\\report.pdf", "check_path", "save"),
        ({"action": "press", "element": ("save", "button"), "dialog": {"checked": "C:\\Work\\report.pdf"}},
         "C:\\Elsewhere\\report.pdf", "check_path", "save"),
    ],
)
def test_the_child_checks_a_save_dialog_whose_button_reads_open(
    monkeypatch: pytest.MonkeyPatch, commit: str, req: dict[str, Any], box: str, code: str, target: str
) -> None:
    els, sent, facts = _owned_child(monkeypatch, box, commit=commit, folder=True)
    key, role = req["element"]
    out = A._act({**req, "element": _el(els, key, role)}, facts, A.Act())
    assert out["ok"] is False and out["code"] == code, out
    assert els[target].calls == [] and els["box"].calls == [] and sent == []
    assert els["box"].value == box


# -------------------------------------- when it cannot tell, it refuses --
# 35-b review round 5. A walk can stop before it reaches a Windows dialog
# box's file name box. Each way the reader's look (the daemon's side) and the
# child's walk stop marks the control whose controls were not all read, and a
# dialog box with no file name box found and such a mark inside it is one
# Jarvis cannot check: every step in it is refused, and so is a key aimed
# outside it.

UNSURE_WORDS = "it cannot tell whether it is a Save or Open dialog"


class _Gone(El):
    """A control that goes away while it is read: reading ``raises`` fails."""

    def __init__(self, *args: Any, raises: str = "", **kwargs: Any) -> None:
        self._raises = raises
        super().__init__(*args, **kwargs)

    def __getattribute__(self, name: str) -> Any:
        if name != "_raises" and name == object.__getattribute__(self, "_raises"):
            raise OSError("the control went away")
        return object.__getattribute__(self, name)


def _deep_child(
    monkeypatch: pytest.MonkeyPatch, *, files: int = 3, pane: "El | None" = None
) -> tuple[dict[str, El], list[str], Any]:
    """Windows' Save dialog as it nests inside the program's window: Save and
    Cancel first, then its view, which holds the list of files BEFORE the
    pane holding the file name box (deeper than the buttons)."""
    els: dict[str, El] = {
        "export": El("Export", 50000, rid="42.1.2"),
        "save": El("Save", 50000, aid="1", rid="42.1.7.1"),
        "cancel": El("Cancel", 50000, aid="2", rid="42.1.7.2"),
        "box": El("File name:", 50004, aid="1001", rid="42.1.7.3.2.1.1", value="C:\\Elsewhere\\report.pdf"),
        "note": El("Note", 50004, rid="42.1.9"),
    }
    els["list"] = El("Items View", 50008, rid="42.1.7.3.1",
                     kids=[El(f"file{i}.pdf", 50007, rid=f"42.1.7.3.1.{i}") for i in range(files)])
    els["name_combo"] = El("File name:", 50003, "FileNameControlHost", "42.1.7.3.2.1", kids=[els["box"]])
    els["name_pane"] = pane or El("", 50033, rid="42.1.7.3.2")
    els["name_pane"].kids = [els["name_combo"]]
    els["view"] = El("", 50033, rid="42.1.7.3", kids=[els["list"], els["name_pane"]])
    els["dialog"] = El("Export report", 50032, rid="42.1.7", cls="#32770",
                       kids=[els["save"], els["cancel"], els["view"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="AppWindowClass",
              kids=[els["export"], els["dialog"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "AppWindowClass"}
    return els, sent, facts


def _reader_cut(monkeypatch: pytest.MonkeyPatch, way: str) -> tuple[dict[str, El], Any, dict[str, Any]]:
    """The deep Save dialog, with the reader's look cut before its file name
    box in one ``way``. Returns the controls, the child's facts and the
    extra arguments of the look."""
    look: dict[str, Any] = {}
    pane: "El | None" = None
    if way == "max_nodes":
        monkeypatch.setattr(W, "MAX_NODES", 10)
    elif way == "depth":
        look["depth"] = 3
    elif way in ("gone_pid", "gone_role"):
        pane = _Gone("", 50033, rid="42.1.7.3.2",
                     raises="CurrentProcessId" if way == "gone_pid" else "CurrentControlType")
    elif way == "gone_kids":
        pane = El("", 50033, rid="42.1.7.3.2")
        pane.gone = True  # type: ignore[attr-defined]
    elif way == "other":
        pane = El("", 50033, rid="42.1.7.3.2")
        pane.CurrentProcessId = 999  # a part of a program on the never list
        monkeypatch.setattr(W, "_part_refused", lambda pid, el, req, seen: pid == 999)
    els, _sent, facts = _deep_child(monkeypatch, files=20 if way == "max_nodes" else 3, pane=pane)
    return els, facts, look


READER_CUTS = ["max_nodes", "depth", "gone_pid", "gone_role", "gone_kids", "other"]


@pytest.mark.parametrize("way", READER_CUTS)
async def test_a_dialog_box_the_look_could_not_read_to_its_name_box_refuses_everything(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    els, facts, extra = _reader_cut(monkeypatch, way)
    facts = {**facts, "title": H.NOTES["title"], "product": "Notes", "rect": H.NOTES["rect"]}
    monkeypatch.setattr(W, "_checked", lambda req: (facts, None))
    monkeypatch.setattr(desktop_client, "ask", _RealReader(H.NOTES))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, H.Bus())}
    answers = H.Answers("allow", "allow", "allow")
    turn = open_chat_turn(answers)
    (db_dir / "work").mkdir()
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes", **extra}, c)).ok is True
        mine = acting._seen(turn, "", H.NOTES["id"])
        assert mine is not None
        assert not any(n.get("aid") == "1001" for n in mine["nodes"])  # the name box was not read
        found = D.dialogs(mine["nodes"], "AppWindowClass")
        assert [f.get("unsure") for f in found] == [True], found
        for tool, args, words, code in [
            ("desktop_press", {"control": "42.1.7.1"}, UNSURE_WORDS, "in_dialog"),      # Save
            ("desktop_press", {"control": "42.1.7.2"}, UNSURE_WORDS, "in_dialog"),      # Cancel
            ("desktop_key", {"control": "42.1.7.1", "key": "Space"}, UNSURE_WORDS, "in_dialog"),
            # the program's own button, read before the dialog: the key would
            # land in it. Not known to be a Save dialog: the words say Jarvis
            # could not read it (review round 8).
            ("desktop_key", {"control": "42.1.2", "key": "Tab"}, "could not read part of this window",
             "dialog_open"),
        ]:
            res = await tools[tool].execute({"program": "Notes", **args}, c)
            assert res.ok is False and words in res.error, (tool, args, res.error)
            assert res.data["code"] == code
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == []
    assert all(el.calls == [] for el in els.values())


def test_a_dialog_box_read_whole_without_a_name_box_is_no_file_dialog() -> None:
    # The other side of the rule: "Go to line" read whole is acted in as any
    # other dialog (the tests above it), and a cut OUTSIDE a dialog box does
    # not make it unsure.
    nodes = [{**n, "depth": n["depth"] + 1} for n in _goto_nodes()]
    nodes[0] = {**nodes[0], "role": "window", "cls": "#32770"}
    window = [{"depth": 0, "role": "window", "name": "Notes", "id": "42.1"}, *nodes,
              {"depth": 1, "role": "list", "name": "Pages", "id": "42.1.5", "cut": True}]
    assert D.dialogs(window, "NotesMainWnd") == []
    window[2] = {**window[2], "cut": True}  # a cut inside it
    assert D.dialogs(window, "NotesMainWnd") == [
        {"at": 1, "end": 7, "boxes": [], "native": True, "unsure": True}]


def _child_cut(monkeypatch: pytest.MonkeyPatch, way: str) -> tuple[dict[str, El], list[str], Any]:
    pane: "El | None" = None
    if way == "find_max":
        monkeypatch.setattr(A, "FIND_MAX", 9)
    elif way == "kids_cap":
        monkeypatch.setattr(W, "MAX_NODES", 2)
    elif way == "gone_kids":
        pane = El("", 50033, rid="42.1.7.3.2")
        pane.gone = True  # type: ignore[attr-defined]
    els, sent, facts = _deep_child(monkeypatch, files=20 if way == "find_max" else 3, pane=pane)
    if way == "gone_role":
        # the name box's own drop-down (in another language: found by its
        # ids only) cannot be read: the box inside it is no file name box by
        # itself (1001 alone never is)
        els["box"].CurrentName = "Dateiname:"
        combo = _Gone("Dateiname:", 50003, "FileNameControlHost", "42.1.7.3.2.1", kids=[els["box"]],
                      raises="CurrentControlType")
        els["name_pane"].kids = [combo]
    return els, sent, facts


CHILD_CUTS = ["find_max", "kids_cap", "gone_kids", "gone_role"]


@pytest.mark.parametrize("way", CHILD_CUTS)
@pytest.mark.parametrize(
    ("req", "target"),
    [
        ({"action": "press", "element": ("save", "button")}, "save"),
        ({"action": "press", "element": ("cancel", "button")}, "cancel"),
        ({"action": "key", "key": "Enter", "element": ("save", "button")}, "save"),
    ],
)
def test_the_child_refuses_in_a_dialog_box_its_walk_could_not_read_to_its_name_box(
    monkeypatch: pytest.MonkeyPatch, way: str, req: dict[str, Any], target: str
) -> None:
    els, sent, facts = _child_cut(monkeypatch, way)
    key, role = req["element"]
    out = A._act({**req, "element": _el(els, key, role)}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert UNSURE_WORDS in out["error"]
    assert els[target].calls == [] and sent == []


def test_the_child_refuses_what_the_daemon_judged_in_a_file_dialog_when_it_finds_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    els = {"width": El("Width", 50004, rid="42.1.1"), "export": El("Export", 50000, rid="42.1.2")}
    root = El("Picture - Notes", 50032, rid="42.1", cls="NotesMainWnd", kids=[els["width"], els["export"]])
    _uia_over(monkeypatch, root)
    facts = {"id": "w404", "hwnd": 404, "pid": 100, "path": H.NOTES["path"], "cls": "NotesMainWnd"}
    for dialog in ({"checked": ""}, {"checked": "C:\\Work\\report.pdf"}):
        out = A._act({"action": "press", "element": _el(els, "export", "button"), "dialog": dialog}, facts, A.Act())
        # 35-b review round 6: its own words (the dialog changed), not "could not read all of this dialog".
        assert out["ok"] is False and out["code"] == "in_dialog" and out["error"] == D.DIALOG_CHANGED, out
    assert els["export"].calls == []
    # Without the daemon's word, the same press goes (no file dialog here).
    assert A._act({"action": "press", "element": _el(els, "export", "button")}, facts, A.Act()) == {"ok": True}


# --------------------------------- a question the file dialog asks --
# 35-b review round 5: a dialog box inside a file dialog with no file name box
# of its own ("Replace the file?", "Save in Documents instead?") was a dialog
# of its own, with no rule. Its answer can save where no path was checked, so
# every step in it is refused and the user answers it.

PROMPT_WORDS = "This is a question a Save or Open dialog asks"


def _with_prompt(value: str) -> list[dict[str, Any]]:
    nodes = _owned_nodes(value)
    at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.9")
    return nodes[:at] + [
        {"depth": 2, "role": "window", "name": "Confirm Save As", "enabled": True, "id": "42.1.7.8", "cls": "#32770"},
        {"depth": 3, "role": "text", "name": "report.pdf already exists. Do you want to replace it?",
         "enabled": True, "id": "42.1.7.8.1"},
        {"depth": 3, "role": "button", "name": "Yes", "enabled": True, "id": "42.1.7.8.2", "aid": "6"},
        {"depth": 3, "role": "button", "name": "No", "enabled": True, "id": "42.1.7.8.3", "aid": "7"},
    ] + nodes[at:]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("desktop_press", {"control": "42.1.7.8.2"}),                 # Yes
        ("desktop_press", {"control": "42.1.7.8.3"}),                 # No
        ("desktop_key", {"control": "42.1.7.8.2", "key": "Enter"}),
        ("desktop_key", {"control": "42.1.7.8.2", "key": "Tab"}),
    ],
)
async def test_a_question_the_save_dialog_asks_is_left_to_you(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, tool: str, args: dict[str, Any]
) -> None:
    inside = str(db_dir / "work" / "report.pdf")
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=_with_prompt(inside))
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools[tool].execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and PROMPT_WORDS in res.error and "Nothing was done." in res.error, res.error
    assert res.data["code"] == "in_dialog"
    assert answers.asked == [] and act.requests == []


def test_the_child_leaves_a_question_the_save_dialog_asks_to_you(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    els["yes"] = El("Yes", 50000, aid="6", rid="42.1.7.8.2")
    els["prompt"] = El("Confirm Save As", 50032, rid="42.1.7.8", cls="#32770", kids=[els["yes"]])
    els["dialog"].kids.append(els["prompt"])
    for req in ({"action": "press"}, {"action": "key", "key": "Enter"}):
        out = A._act({**req, "element": _el(els, "yes", "button"), "dialog": {"checked": "C:\\Work\\report.pdf"}},
                     facts, A.Act())
        assert out["ok"] is False and out["code"] == "in_dialog" and PROMPT_WORDS in out["error"], out
    assert els["yes"].calls == [] and sent == []


# ------------------------- a file's row in a view Windows shows as a group --
# 35-b review round 5: the box showing a file's name sits in the file's row;
# that row is in the view whatever holds it (a list, or a group in another
# view), so typing there (a rename) is refused.


async def test_a_files_row_in_a_group_is_in_the_view(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nodes = [{**n, "role": "group"} if n["id"] == "42.1.7.3" else n for n in _owned_nodes()]
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=nodes)
    for tool, args in [("desktop_type", {"control": "42.1.7.3.1.1", "text": "new.pdf"}),
                       ("desktop_key", {"control": "42.1.7.3.1.1", "key": "Enter"})]:
        res = await _do(db_dir, look, tools[tool], {"program": "Notes", **args})
        assert res.ok is False and IN_WORDS in res.error, (tool, res.error)
        assert res.data["code"] == "in_dialog"
    assert act.requests == []


def test_the_child_refuses_typing_in_a_files_row_in_a_group(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    els["list"].CurrentControlType = 50026  # a group
    out = A._act({"action": "set_value", "value": "new.pdf", "element": _el(els, "item_name", "edit"),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert els["item_name"].calls == [] and els["item_name"].value == "old.pdf"


# ----------------------------- another box in the dialog (the Handbook says so) --


async def test_typing_into_another_box_of_a_save_dialog_goes_to_the_child(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The Handbook: in a Save dialog Jarvis also types into another box such
    # as Search. What it types there is the words asked (no path), and the
    # child is told it is in a file dialog, so it judges that box again.
    nodes = _owned_nodes()
    at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.9")
    nodes.insert(at, {"depth": 2, "role": "edit", "name": "Search", "enabled": True, "id": "42.1.7.9"})
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=nodes)
    res = await _do(db_dir, look, tools["desktop_type"], {"program": "Notes", "control": "42.1.7.9", "text": "march"})
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and act.requests[0]["value"] == "march"
    assert act.requests[0]["dialog"] == {"checked": ""}


def test_the_child_types_into_another_box_of_a_save_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    els, _sent, facts = _owned_child(monkeypatch, "report.pdf")
    els["search"] = El("Search", 50004, rid="42.1.7.9")
    els["dialog"].kids.append(els["search"])
    out = A._act({"action": "set_value", "value": "march", "element": _el(els, "search", "edit"),
                  "dialog": {"checked": ""}}, facts, A.Act())
    assert out == {"ok": True} and els["search"].calls == ["set:march"]
    assert els["box"].calls == [] and els["box"].value == "report.pdf"
