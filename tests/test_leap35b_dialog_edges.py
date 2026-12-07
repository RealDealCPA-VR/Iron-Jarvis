"""Next leaps 35-b, review round 6: the edges of a file dialog's rules.

* The live desktop tests (``IJ_LIVE_DESKTOP=1``) never run on CI, so a
  refusal whose words changed in the code and not in them went unseen: every
  words they look for in a refusal is in a refusal Jarvis says today.
* The file name box takes only the checked path. Space there types a space,
  and Up, Down, Page Up and Page Down pick a name the box remembers (as its
  own drop-down does): each is refused, in the daemon and in the child. Tab,
  Shift+Tab, Esc, Left, Right, Home and End there go (they move the cursor or
  the keyboard), and a Space in another box (Search) is a typed space.
* A dialog box Jarvis could not read to its file name box: the refusal names
  what works. A look cut by the depth asked is read whole again at the
  default depth; a Windows dialog box with more controls than one look holds
  is refused at every depth, and the user acts there.
* The child's walk finds no file dialog around a control the daemon judged
  in one: the dialog changed, and the words say so.
* A file's or a folder's row, and the list or tree itself, is in the view:
  only a key that moves goes there, whatever holds the row.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis import desktop_act_worker as A
from iron_jarvis import desktop_worker as W
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import dialogs as D
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn
from .test_leap35b_save_dialog_scope import (
    IN_WORDS,
    UNSURE_WORDS,
    El,
    _deep_child,
    _el,
    _owned_child,
    _owned_nodes,
    _RealReader,
    _setup_owned,
    _uia_over,
)

HERE = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def db_dir(tmp_path: Path) -> Path:
    (tmp_path / "db").mkdir()
    return tmp_path


async def _step(db_dir: Path, look: Any, tool: Any, args: dict[str, Any]) -> tuple[Any, H.Answers]:
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        (db_dir / "work").mkdir(exist_ok=True)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tool.execute({"program": "Notes", **args}, c)
    finally:
        close_chat_turn(turn)
    return res, answers


# ------------------------------------- the live tests' words are said today --


def _said() -> list[str]:
    """Every refusal Jarvis says about acting in a window, as written in the
    code (the module constants of the daemon's and the children's sides)."""
    out: list[str] = []
    for mod in (acting, D, A, W, desktop_tools):
        out += [v for k, v in vars(mod).items() if k.isupper() and isinstance(v, str)]
    return out


def test_every_refusal_the_live_desktop_tests_expect_is_one_jarvis_says_today() -> None:
    # 35-b review round 6: the real-window proof asserted "In a Save dialog"
    # after the refusal's words had changed, and CI (which never sets
    # IJ_LIVE_DESKTOP) stayed green. These files are read, not run.
    said = _said()
    wanted: list[tuple[str, str]] = []
    for name in ("test_leap35b_desktop_real.py", "test_leap35a_desktop_real.py"):
        text = (HERE / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        wanted += [(name, w) for w in re.findall(r'"([^"\n]+)" in \w+(?:\.error|\["error"\])', text)]
    assert len(wanted) >= 6, wanted  # the reader finds them
    missing = [(name, w) for name, w in wanted if not any(w in s for s in said)]
    assert missing == [], missing


# ------------------------------------------------- the file name box's keys --

#: Keys that put something in the file name box that is not the checked path.
BOX_REFUSED = ["Space", "Up", "Down", "PageUp", "PageDown"]
#: Keys that move only the cursor or the keyboard there.
BOX_MOVES = ["Tab", "Shift+Tab", "Escape", "Left", "Right", "Home", "End"]


@pytest.mark.parametrize("control", ["42.1.7.1.1", "42.1.7.1"])  # the edit, and the drop-down holding it
@pytest.mark.parametrize("key", BOX_REFUSED)
async def test_a_key_that_puts_text_in_the_file_name_box_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str, control: str
) -> None:
    # The box holds the checked path as read: these would change it to text
    # Iron Jarvis did not check (a later commit is refused by the child's own
    # check, but the Handbook says Jarvis does not do them).
    act, look, tools = _setup_owned(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    res, answers = await _step(db_dir, look, tools["desktop_key"], {"control": control, "key": key})
    assert res.ok is False and IN_WORDS in res.error, res.error
    assert res.data["code"] == "in_dialog"
    assert answers.asked == [] and act.requests == []


@pytest.mark.parametrize("key", BOX_MOVES)
async def test_a_key_that_moves_the_cursor_or_the_keyboard_goes_in_the_file_name_box(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    act, look, tools = _setup_owned(db_dir, monkeypatch, value=str(db_dir / "work" / "report.pdf"))
    res, _answers = await _step(db_dir, look, tools["desktop_key"], {"control": "42.1.7.1.1", "key": key})
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and act.requests[0]["key"] == key
    assert act.requests[0]["dialog"] == {"checked": ""}


def _with_search(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.9")
    return nodes[:at] + [{"depth": 2, "role": "edit", "name": "Search", "enabled": True, "id": "42.1.7.9"}] + nodes[at:]


async def test_a_space_in_another_box_of_the_dialog_is_a_typed_space(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=_with_search(_owned_nodes()))
    res, _answers = await _step(db_dir, look, tools["desktop_key"], {"control": "42.1.7.9", "key": "Space"})
    assert res.ok is True, res.error
    assert len(act.requests) == 1 and act.requests[0]["key"] == "Space"


@pytest.mark.parametrize(("on", "role"), [("box", "edit"), ("name_combo", "combo box")])
@pytest.mark.parametrize("key", BOX_REFUSED)
def test_the_child_refuses_a_key_that_puts_text_in_the_file_name_box(
    monkeypatch: pytest.MonkeyPatch, key: str, on: str, role: str
) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    out = A._act({"action": "key", "key": key, "element": _el(els, on, role),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and IN_WORDS in out["error"], out
    assert sent == [] and els[on].calls == [] and els["box"].value == "C:\\Work\\report.pdf"


@pytest.mark.parametrize("key", BOX_MOVES)
def test_the_child_sends_a_key_that_moves_in_the_file_name_box(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    out = A._act({"action": "key", "key": key, "element": _el(els, "box", "edit"),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out == {"ok": True} and sent == [key]


def test_the_child_sends_a_space_in_another_box_of_the_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    els["search"] = El("Search", 50004, rid="42.1.7.9")
    els["dialog"].kids.append(els["search"])
    out = A._act({"action": "key", "key": "Space", "element": _el(els, "search", "edit"),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out == {"ok": True} and sent == ["Space"]


# ----------------------------------- a dialog box Jarvis could not read whole --


def _reader(db_dir: Path, monkeypatch: pytest.MonkeyPatch, facts: dict[str, Any]) -> tuple[Any, Any, dict[str, Any]]:
    facts = {**facts, "title": H.NOTES["title"], "product": "Notes", "rect": H.NOTES["rect"]}
    monkeypatch.setattr(W, "_checked", lambda req: (facts, None))
    monkeypatch.setattr(desktop_client, "ask", _RealReader(H.NOTES))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(db_dir / "db")
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    return act, look, {t.name: t for t in acting.acting_tools(store, H.Bus())}


REMEDY = "at the default depth or deeper"
TOO_BIG = "more controls than one look holds, do this step yourself"


def test_the_unsure_refusal_names_what_works() -> None:
    # Never "a smaller depth": a smaller depth cuts more (35-b review round 6).
    assert REMEDY in D.UNSURE and TOO_BIG in D.UNSURE and "smaller" not in D.UNSURE
    assert UNSURE_WORDS in D.UNSURE


async def test_a_dialog_cut_by_the_depth_asked_is_read_whole_at_the_default_depth(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    els, _sent, facts = _deep_child(monkeypatch)
    act, look, tools = _reader(db_dir, monkeypatch, facts)
    answers = H.Answers("allow", "allow", "allow")
    turn = open_chat_turn(answers)
    (db_dir / "work").mkdir()
    want = db_dir / "work" / "March" / "report.pdf"
    want.parent.mkdir(parents=True, exist_ok=True)  # a dialog saves only into a folder that exists
    try:
        c = H.ctx(db_dir / "work", turn)
        # Read with a small depth: the file name box is past it, so the dialog
        # box is one Jarvis cannot check.
        assert (await look.execute({"program": "Notes", "depth": 3}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "42.1.7.1"}, c)
        assert res.ok is False and REMEDY in res.error and res.data["code"] == "in_dialog", res.error
        # What the refusal says works: read again at the default depth.
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        mine = acting._seen(turn, "", H.NOTES["id"])
        assert mine is not None
        box = next(i for i, n in enumerate(mine["nodes"]) if n.get("aid") == "1001")
        assert acting.file_dialog(mine, box) == {"fields": ["42.1.7.3.2.1", "42.1.7.3.2.1.1"], "native": True}
        res = await tools["desktop_type"].execute(
            {"program": "Notes", "control": "42.1.7.3.2.1.1", "text": str(want)}, c)
        assert res.ok is True, res.error
    finally:
        close_chat_turn(turn)
    assert len(act.requests) == 1 and act.requests[0]["dialog"] == {"checked": str(want.resolve())}
    assert els["save"].calls == []


def _font_dialog(monkeypatch: pytest.MonkeyPatch, fonts: int) -> tuple[dict[str, El], list[str], dict[str, Any]]:
    """A Windows dialog box that is not a file dialog, its list of fonts
    longer than one look holds, inside the program's window."""
    els = {
        "export": El("Export", 50000, rid="42.1.2"),
        "ok": El("OK", 50000, aid="1", rid="42.1.7.1"),
        "cancel": El("Cancel", 50000, aid="2", rid="42.1.7.2"),
        "note": El("Note", 50004, rid="42.1.9"),
    }
    els["fonts"] = El("Font:", 50008, rid="42.1.7.3",
                      kids=[El(f"Font {i}", 50007, rid=f"42.1.7.3.{i}") for i in range(fonts)])
    els["dialog"] = El("Font", 50032, rid="42.1.7", cls="#32770", kids=[els["ok"], els["cancel"], els["fonts"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="AppWindowClass",
              kids=[els["export"], els["dialog"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "AppWindowClass"}
    return els, sent, facts


async def test_a_dialog_box_with_more_controls_than_one_look_is_refused_at_every_depth(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cost of failing closed, said in the Handbook: a Windows dialog box
    # Jarvis cannot read whole is one it cannot check, whatever it is. Every
    # depth a look takes that reads its buttons (1 does not), and the default.
    monkeypatch.setattr(W, "MAX_NODES", 20)
    els, _sent, facts = _font_dialog(monkeypatch, fonts=30)
    act, look, tools = _reader(db_dir, monkeypatch, facts)
    answers = H.Answers("allow", "allow", "allow")
    turn = open_chat_turn(answers)
    (db_dir / "work").mkdir()
    try:
        c = H.ctx(db_dir / "work", turn)
        for depth in (None, *range(2, 31)):
            assert (await look.execute({"program": "Notes", **({"depth": depth} if depth else {})}, c)).ok is True
            for control in ("42.1.7.1", "42.1.7.2"):  # OK, Cancel
                res = await tools["desktop_press"].execute({"program": "Notes", "control": control}, c)
                assert res.ok is False and TOO_BIG in res.error and res.data["code"] == "in_dialog", (depth, res.error)
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == []
    assert els["ok"].calls == [] and els["cancel"].calls == []


def test_the_child_refuses_in_a_dialog_box_with_more_controls_than_it_walks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(W, "MAX_NODES", 20)
    els, sent, facts = _font_dialog(monkeypatch, fonts=30)
    for on in ("ok", "cancel"):
        out = A._act({"action": "press", "element": _el(els, on, "button")}, facts, A.Act())
        assert out["ok"] is False and out["code"] == "in_dialog" and TOO_BIG in out["error"], out
    assert els["ok"].calls == [] and els["cancel"].calls == [] and sent == []
    # The same dialog box read whole: no file dialog, acted in as any other.
    monkeypatch.setattr(W, "MAX_NODES", 400)
    assert A._act({"action": "press", "element": _el(els, "ok", "button")}, facts, A.Act()) == {"ok": True}


# ------------------------------------- the dialog changed since the look --


def test_the_child_says_the_dialog_changed_when_it_finds_none_where_the_daemon_judged_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Its walk read the whole window and found no file dialog: it is not that
    # the dialog could not be read (35-b review round 6).
    els = {"width": El("Width", 50004, rid="42.1.1"), "export": El("Export", 50000, rid="42.1.2")}
    root = El("Picture - Notes", 50032, rid="42.1", cls="NotesMainWnd", kids=[els["width"], els["export"]])
    _uia_over(monkeypatch, root)
    facts = {"id": "w404", "hwnd": 404, "pid": 100, "path": H.NOTES["path"], "cls": "NotesMainWnd"}
    out = A._act({"action": "press", "element": _el(els, "export", "button"), "dialog": {"checked": ""}},
                 facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert out["error"] == D.DIALOG_CHANGED and "could not read" not in out["error"]
    assert els["export"].calls == []


# ------------------------------------------------- the view, itself included --


def test_a_files_row_is_in_the_view_itself_whatever_holds_it() -> None:
    # 35-b review round 6: in_view read only the controls AROUND the target,
    # so a file's row held by a group (not a list) was not in the view.
    nodes = [{**n, "role": "group"} if n["id"] == "42.1.7.3" else n for n in _owned_nodes()]
    row = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.3.1")
    gov = D.governing(nodes, row)
    assert gov is not None and D.in_view(nodes, row, gov) is True
    assert D.judge(nodes, row, gov, "set_value") == D.REFUSE
    assert D.judge(nodes, row, gov, "key", key="Space") == D.REFUSE
    assert D.judge(nodes, row, gov, "key", key="Down") == D.FREE
    # The list and the tree themselves: only a key that moves.
    nodes = _owned_nodes()
    for cid in ("42.1.7.3", "42.1.7.7"):
        at = next(i for i, n in enumerate(nodes) if n["id"] == cid)
        gov = D.governing(nodes, at)
        assert gov is not None and D.in_view(nodes, at, gov) is True, cid
        assert D.judge(nodes, at, gov, "set_value") == D.REFUSE, cid
        assert D.judge(nodes, at, gov, "key", key="Down") == D.FREE, cid
    # Not the boxes, buttons and drop-downs beside the view.
    for cid in ("42.1.7.1.1", "42.1.7.2", "42.1.7.5", "42.1.7.6"):
        at = next(i for i, n in enumerate(nodes) if n["id"] == cid)
        assert D.in_view(nodes, at, D.governing(nodes, at)) is False, cid


def test_the_child_refuses_typing_on_a_files_row_in_a_group(monkeypatch: pytest.MonkeyPatch) -> None:
    els, sent, facts = _owned_child(monkeypatch, "C:\\Work\\report.pdf")
    els["list"].CurrentControlType = 50026  # a group
    out = A._act({"action": "set_value", "value": "new.pdf", "element": _el(els, "item", "list item"),
                  "dialog": {"checked": "C:\\Work\\report.pdf"}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog", out
    assert els["item"].calls == [] and sent == [] and els["box"].value == "C:\\Work\\report.pdf"
