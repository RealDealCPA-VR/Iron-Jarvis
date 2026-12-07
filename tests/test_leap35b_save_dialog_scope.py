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
* an Open dialog (its button reads "Open") is not a save.

Child side (``desktop_act_worker._act`` on a pretend window, nothing on this
PC touched): in a file dialog that writes, typing into the name box types
only the checked path, and Save or Enter presses only while the box holds
exactly that path; otherwise ``check_path`` and nothing is done.
"""

from __future__ import annotations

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


def _nodes(commit: str = "Save") -> list[dict[str, Any]]:
    return [
        {"depth": 0, "role": "window", "name": "Export report", "enabled": True, "id": "7.1"},
        {"depth": 1, "role": "combo box", "name": "File name:", "enabled": True, "id": "7.1.1",
         "aid": "FileNameControlHost"},
        {"depth": 2, "role": "edit", "name": "File name:", "enabled": True, "id": "7.1.1.1", "aid": "1001",
         "value": "report.pdf"},
        {"depth": 1, "role": "button", "name": commit, "enabled": True, "id": "7.1.2", "aid": "1"},
        {"depth": 1, "role": "button", "name": "Cancel", "enabled": True, "id": "7.1.3", "aid": "2"},
    ]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit: str = "Save") -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([DIALOG], _nodes(commit)))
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
        ("C:\\Elsewhere\\report.pdf", "Jarvis saves only inside this chat's folder"),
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
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": str(want)})
    assert res.ok is True, res.error
    sent = act.requests[0]
    assert sent["action"] == "set_value"
    assert sent["dialog"]["checked"] == str(want.resolve())
    assert sent["dialog"]["open"] is False


async def test_a_tasks_own_limits_refuse_too(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from iron_jarvis.deliverables import scope as scope_mod

    act, look, tools = _setup(db_dir, monkeypatch)
    seen: list[Path] = []

    def refusal_for(scope: Any, name: str, target: Path, *, touch: bool = False) -> str:
        seen.append(target)
        return "NOTHING WAS WRITTEN. March is read-only for this task."

    monkeypatch.setattr(scope_mod, "refusal_for", refusal_for)
    want = db_dir / "work" / "March" / "report.pdf"
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": str(want)}, task_scope=object())
    assert res.ok is False and "read-only for this task" in res.error
    assert seen == [want.resolve()] and act.requests == []


async def test_save_is_pressed_only_with_a_checked_path_pinned(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, tools = _setup(db_dir, monkeypatch)
    outside = "C:\\Elsewhere\\report.pdf"
    act.answers = [{"ok": False, "code": "check_path", "path": outside}]
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "7.1.2"})
    assert res.ok is False and "Save was not pressed, so nothing was saved" in res.error
    assert len(act.requests) == 1 and not act.requests[0]["dialog"]["checked"]
    inside = str(db_dir / "work" / "report.pdf")
    act.requests.clear()
    act.answers = [{"ok": False, "code": "check_path", "path": inside}, {"ok": True}]
    res = await _do(db_dir, look, tools["desktop_press"], {"program": "Notes", "control": "7.1.2"})
    assert res.ok is True, res.error
    assert len(act.requests) == 2
    assert act.requests[1]["dialog"]["checked"] == inside  # the box's own text, as checked


async def test_an_open_dialog_is_not_a_save(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, tools = _setup(db_dir, monkeypatch, commit="&Open")
    res = await _do(db_dir, look, tools["desktop_type"],
                    {"program": "Notes", "control": "7.1.1.1", "text": "C:\\Elsewhere\\notes.txt"})
    assert res.ok is True, res.error
    assert act.requests[0]["dialog"]["open"] is True


def test_the_daemon_reads_a_file_dialog_from_what_was_read() -> None:
    seen = {"window": DIALOG, "nodes": _nodes()}
    assert acting.file_dialog(seen) == {"fields": ["7.1.1", "7.1.1.1"], "open": False}
    assert acting.file_dialog({"window": DIALOG, "nodes": _nodes("Open")})["open"] is True
    assert acting.file_dialog({"window": H.NOTES, "nodes": _nodes()}) is None  # not a dialog box
    assert acting.dialog_title(seen, 3) == "Export report"


# ------------------------------------------------------------ the child side --


class El:
    def __init__(self, name: str, ctype: int, aid: str = "", rid: str = "", value: str = "",
                 kids: "list[El] | None" = None) -> None:
        self.CurrentName = name
        self.CurrentControlType = ctype
        self.CurrentAutomationId = aid
        self.CurrentProcessId = 100
        self.CurrentIsEnabled = True
        self.CurrentIsPassword = False
        self.kids = kids or []
        self.rid = rid
        self.value = value
        self.calls: list[str] = []

    def GetRuntimeId(self) -> list[int]:  # noqa: N802 — UI Automation's name
        return [int(x) for x in self.rid.split(".")] if self.rid else []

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

    class Walker:
        def GetFirstChildElement(self, el: El) -> "El | None":  # noqa: N802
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

    monkeypatch.setattr(W, "_automation", lambda: (UIA, Auto()))
    monkeypatch.setattr(W, "_window_pid", lambda hwnd: 100)
    facts = {"id": "w202", "hwnd": 202, "pid": 100, "path": DIALOG["path"], "cls": "#32770"}
    return box, save, facts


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
    box.value = "c:/work/REPORT.pdf"  # the same path, spelled another way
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
