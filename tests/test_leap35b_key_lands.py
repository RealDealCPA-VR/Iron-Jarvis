"""Next leaps 35-b, review round 7: a key is judged on what it can LAND on,
a path typed into a file dialog names the file it says, and a window whose
class cannot be read is one Jarvis cannot check.

* A KEY JUDGED ON ONE CONTROL THAT LANDS ON ANOTHER. Windows sends a key to
  whatever holds the keyboard, and the acting child lets a key that moves
  land up to ``FOCUS_UP`` levels inside the control named (Enter and Space:
  only on it, or on the box of a drop-down named). Down aimed at a Save
  dialog lands in its file name box, where it puts a name the box remembers.
  For each rule of ``desktop/dialogs`` (the file name box, the list, the
  tree, the buttons, Enter, Space, a question the dialog asks), a key aimed
  at a control around the governed one: refused in the daemon
  (``dialogs.verdict`` over ``dialogs.lands``) and in the child, the child
  with the REAL ``has_focus`` and the keyboard where the program puts it.
  The child also refuses a key whose keyboard is, when the key goes, on a
  control its walk did not judge that is a window or a box
  (``desktop_act_worker.landed``: the window changed after the walk).
* A PATH THAT IS NOT THE FILE IT NAMES (``acting.check_save_path``): a
  shortcut (the dialog follows it), a folder shortcut, a stream, a long-path
  or device prefix, another computer, a dot or space Windows drops, a device
  name, a name between percent signs, a hard link; and what is already
  covered: ``..``, a junction or a symbolic link, a short 8.3 name, a tilde.
* A WINDOW WHOSE CLASS CANNOT BE READ (the child: a control whose role
  cannot be read) may be a Windows dialog box: ``unsure``, on both sides.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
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
    PROMPT_WORDS,
    UNSURE_WORDS,
    El,
    _el,
    _owned_child,
    _owned_nodes,
    _RealReader,
    _setup_owned,
    _uia_over,
    _with_prompt,
)

#: The shipped ``has_focus`` (``_uia_over`` puts a stand-in in its place).
REAL_HAS_FOCUS = A.has_focus
#: The keys that put a name the box remembers in the file name box.
REMEMBERED = ["Up", "Down", "PageUp", "PageDown"]
CHECKED = "C:\\Work\\report.pdf"
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="how Windows reads a path")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def db_dir(tmp_path: Path) -> Path:
    (tmp_path / "db").mkdir()
    (tmp_path / "work").mkdir()
    return tmp_path


async def _key(db_dir: Path, monkeypatch: pytest.MonkeyPatch, nodes: list[dict[str, Any]], control: str,
               key: str) -> tuple[Any, Any]:
    """``desktop_key`` on ``control`` after a look at ``nodes``, through the
    shipped tool (the child is a stand-in that records what reaches it)."""
    act, look, tools = _setup_owned(db_dir, monkeypatch, nodes=nodes)
    turn = open_chat_turn(H.Answers("allow", "allow", "allow"))
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_key"].execute({"program": "Notes", "control": control, "key": key}, c)
    finally:
        close_chat_turn(turn)
    return res, act


def _inside(db_dir: Path) -> str:
    return str(db_dir / "work" / "report.pdf")


def _with_pane(value: str) -> list[dict[str, Any]]:
    """The Save dialog with a pane around its file name box (the dialog box,
    a pane, the drop-down, its edit: the older dialog's shape)."""
    out: list[dict[str, Any]] = []
    for n in _owned_nodes(value):
        if n["id"] == "42.1.7.1":
            out.append({"depth": 2, "role": "pane", "name": "", "enabled": True, "id": "42.1.7.8"})
        if n["id"] in ("42.1.7.1", "42.1.7.1.1"):
            n = {**n, "depth": n["depth"] + 1}
        out.append(n)
    return out


def _with_plain_dropdown(value: str) -> list[dict[str, Any]]:
    """The file name edit inside a drop-down that is no file name box itself
    (no name, no id): Space on it is a typed space, and lands in the box."""
    return [{**n, "name": "", "aid": ""} if n["id"] == "42.1.7.1" else n for n in _owned_nodes(value)]


def _with_dropdown_view(value: str, role: str) -> list[dict[str, Any]]:
    """A drop-down whose own box sits in a list (or a tree) inside it."""
    nodes = _owned_nodes(value)
    at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.4")
    return nodes[:at] + [
        {"depth": 2, "role": "combo box", "name": "Look in:", "enabled": True, "id": "42.1.7.9"},
        {"depth": 3, "role": role, "name": "Places", "enabled": True, "id": "42.1.7.9.1"},
        {"depth": 4, "role": "edit", "name": "Place", "enabled": True, "id": "42.1.7.9.1.1"},
    ] + nodes[at:]


# ============================================= the file name box (rule 1) ==


@pytest.mark.parametrize("control", ["42.1.7", "42.1.7.8"])  # the dialog, the pane around the box
@pytest.mark.parametrize("key", REMEMBERED)
async def test_a_key_aimed_around_the_file_name_box_that_lands_in_it_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str, control: str
) -> None:
    res, act = await _key(db_dir, monkeypatch, _with_pane(_inside(db_dir)), control, key)
    assert res.ok is False and IN_WORDS in res.error and res.data["code"] == "in_dialog", res.error
    assert "where the key can land in the file name box" in res.error
    assert act.requests == []


@pytest.mark.parametrize("key", ["Tab", "Shift+Tab", "Escape"])
async def test_a_key_that_moves_only_the_keyboard_goes_when_aimed_at_the_dialog(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    res, act = await _key(db_dir, monkeypatch, _with_pane(_inside(db_dir)), "42.1.7", key)
    assert res.ok is True, res.error
    assert [r["key"] for r in act.requests] == [key]


async def test_space_aimed_at_a_dropdown_whose_box_is_the_file_name_box_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodes = _with_plain_dropdown(_inside(db_dir))
    at = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.1")
    assert at not in D.dialogs(nodes)[0]["boxes"]  # the drop-down is no file name box itself
    res, act = await _key(db_dir, monkeypatch, nodes, "42.1.7.1", "Space")
    assert res.ok is False and IN_WORDS in res.error and res.data["code"] == "in_dialog", res.error
    assert act.requests == []


def _child_with_pane(monkeypatch: pytest.MonkeyPatch, box: str = CHECKED) -> tuple[dict[str, El], list[str], Any]:
    """The child's window: the Save dialog with a pane around its file name
    box, the keyboard on the box (the dialog and the pane give it there)."""
    els, sent, facts = _owned_child(monkeypatch, box)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els["pane"] = El("", 50033, rid="42.1.7.8", kids=[els["name_combo"]])
    els["dialog"].kids[0] = els["pane"]
    for holder in ("dialog", "pane", "name_combo"):
        els[holder].on_focus = lambda: setattr(El, "focused", els["box"])
    return els, sent, facts


@pytest.mark.parametrize(("on", "role"), [("dialog", "window"), ("pane", "pane")])
@pytest.mark.parametrize("key", REMEMBERED)
def test_the_child_refuses_a_key_aimed_around_the_file_name_box_that_lands_in_it(
    monkeypatch: pytest.MonkeyPatch, key: str, on: str, role: str
) -> None:
    els, sent, facts = _child_with_pane(monkeypatch)
    out = A._act({"action": "key", "key": key, "element": _el(els, on, role), "dialog": {"checked": CHECKED}},
                 facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and IN_WORDS in out["error"], out
    assert sent == [] and els[on].calls == [] and els["box"].value == CHECKED


@pytest.mark.parametrize("key", ["Tab", "Escape"])
def test_the_child_sends_a_key_that_moves_only_the_keyboard_aimed_at_the_dialog(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    # The same keyboard, the real has_focus: what may land in the box goes.
    els, sent, facts = _child_with_pane(monkeypatch)
    out = A._act({"action": "key", "key": key, "element": _el(els, "dialog", "window"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out == {"ok": True} and sent == [key]
    assert El.focused is els["box"]  # it landed in the box


def test_the_child_refuses_space_aimed_at_a_dropdown_whose_box_is_the_file_name_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    combo = els["name_combo"]
    combo.CurrentName, combo.CurrentAutomationId = "", ""  # no file name box itself
    combo.on_focus = lambda: setattr(El, "focused", els["box"])  # an editable drop-down's own box
    out = A._act({"action": "key", "key": "Space", "element": _el(els, "name_combo", "combo box"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and IN_WORDS in out["error"], out
    assert sent == [] and els["box"].value == CHECKED


# ============================================ the list and the tree (2, 3) ==


@pytest.mark.parametrize("role", ["list", "tree"])
@pytest.mark.parametrize("key", ["Enter", "Space"])
async def test_enter_or_space_aimed_at_a_dropdown_whose_box_sits_in_a_view_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str, role: str
) -> None:
    nodes = _with_dropdown_view(_inside(db_dir), role)
    combo = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.9")
    box = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.9.1.1")
    assert D.lands(nodes, combo, key) == [combo, box]  # it can land only there
    res, act = await _key(db_dir, monkeypatch, nodes, "42.1.7.9", key)
    assert res.ok is False and IN_WORDS in res.error and res.data["code"] == "in_dialog", res.error
    assert act.requests == []


@pytest.mark.parametrize("control", ["42.1.7.3", "42.1.7.7"])  # the list, the tree
async def test_a_key_that_moves_goes_into_the_list_and_the_tree(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, control: str
) -> None:
    # What a key that moves can land on there (a file, a folder, the box with
    # a file's name) all take one: the rule is the same where it lands.
    res, act = await _key(db_dir, monkeypatch, _owned_nodes(_inside(db_dir)), control, "Down")
    assert res.ok is True, res.error
    assert [r["key"] for r in act.requests] == ["Down"]


def _child_with_dropdown_view(monkeypatch: pytest.MonkeyPatch, role_type: int) -> tuple[dict[str, El], list[str], Any]:
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els["place"] = El("Place", 50004, rid="42.1.7.9.1.1")
    els["places"] = El("Places", role_type, rid="42.1.7.9.1", kids=[els["place"]])
    els["look_in"] = El("Look in:", 50003, rid="42.1.7.9", kids=[els["places"]])
    els["look_in"].on_focus = lambda: setattr(El, "focused", els["place"])
    els["dialog"].kids.insert(3, els["look_in"])
    return els, sent, facts


@pytest.mark.parametrize("role_type", [50008, 50023])  # a list, a tree
@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_the_child_refuses_enter_or_space_aimed_at_a_dropdown_whose_box_sits_in_a_view(
    monkeypatch: pytest.MonkeyPatch, key: str, role_type: int
) -> None:
    els, sent, facts = _child_with_dropdown_view(monkeypatch, role_type)
    out = A._act({"action": "key", "key": key, "element": _el(els, "look_in", "combo box"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and IN_WORDS in out["error"], out
    assert sent == [] and els["look_in"].calls == []


@pytest.mark.parametrize(("on", "role", "into"), [("list", "list", "item"), ("tree", "tree", "tree_item")])
def test_the_child_sends_a_key_that_moves_into_the_list_and_the_tree(
    monkeypatch: pytest.MonkeyPatch, on: str, role: str, into: str
) -> None:
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els[on].on_focus = lambda: setattr(El, "focused", els[into])  # a view gives the keyboard to its item
    out = A._act({"action": "key", "key": "Down", "element": _el(els, on, role), "dialog": {"checked": CHECKED}},
                 facts, A.Act())
    assert out == {"ok": True} and sent == ["Down"]


# ================================================= the buttons, Enter (4, 5) ==


@pytest.mark.parametrize("control", ["42.1.7", "42.1.7.8", "42.1.7.3"])  # the dialog, a pane, the list
@pytest.mark.parametrize("key", ["Enter", "Space"])
async def test_enter_or_space_aimed_around_a_button_never_lands_on_it(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch, key: str, control: str
) -> None:
    nodes = _with_pane(_inside(db_dir))
    at = next(i for i, n in enumerate(nodes) if n["id"] == control)
    assert D.lands(nodes, at, key) == [at]  # not on a button (nor anything) inside it
    res, act = await _key(db_dir, monkeypatch, nodes, control, key)
    assert res.ok is False and IN_WORDS in res.error and res.data["code"] == "in_dialog", res.error
    assert act.requests == []


def test_a_dropdown_named_for_enter_lands_only_on_its_own_box() -> None:
    nodes = _owned_nodes()
    combo = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.1")
    box = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.1.1")
    for key in ("Enter", "Space"):
        assert D.lands(nodes, combo, key) == [combo, box]
    types = next(i for i, n in enumerate(nodes) if n["id"] == "42.1.7.2")
    assert D.lands(nodes, types, "Enter") == [types]  # no box inside it


def test_the_child_never_lets_enter_aimed_at_a_dropdown_land_on_save(monkeypatch: pytest.MonkeyPatch) -> None:
    # The box holds the checked path, so Enter on "Save as type" (a commit
    # where it is named) gets as far as the keyboard: on Save, it is refused.
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els["type_combo"].on_focus = lambda: setattr(El, "focused", els["save"])
    out = A._act({"action": "key", "key": "Enter", "element": _el(els, "type_combo", "combo box"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "not_focus", out
    assert sent == [] and els["save"].calls == []


async def test_enter_aimed_at_a_dropdown_whose_box_is_the_file_name_box_is_the_commit(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, act = await _key(db_dir, monkeypatch, _with_plain_dropdown(_inside(db_dir)), "42.1.7.1", "Enter")
    assert res.ok is True, res.error
    assert [r["key"] for r in act.requests] == ["Enter"]
    assert act.requests[0]["dialog"] == {"checked": ""}  # a commit: the child checks the box


async def test_enter_aimed_at_a_dropdown_whose_box_holds_a_path_elsewhere_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, act = await _key(db_dir, monkeypatch, _with_plain_dropdown("C:\\Elsewhere\\x.pdf"), "42.1.7.1", "Enter")
    assert res.ok is False and "nothing was saved" in res.error and act.requests == [], res.error


def test_the_child_commits_with_enter_aimed_at_a_dropdown_whose_box_is_the_file_name_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    combo = els["name_combo"]
    combo.CurrentName, combo.CurrentAutomationId = "", ""
    combo.on_focus = lambda: setattr(El, "focused", els["box"])
    req = {"action": "key", "key": "Enter", "element": _el(els, "name_combo", "combo box"),
           "dialog": {"checked": CHECKED}}
    assert A._act(dict(req), facts, A.Act()) == {"ok": True} and sent == ["Enter"]
    els["box"].value = "C:\\Elsewhere\\x.pdf"
    out = A._act(dict(req), facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and sent == ["Enter"]


# ==================================================== a question it asks (6) ==


async def test_a_key_aimed_at_the_dialog_that_can_land_in_its_question_is_refused(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, act = await _key(db_dir, monkeypatch, _with_prompt(_inside(db_dir)), "42.1.7", "Tab")
    assert res.ok is False and PROMPT_WORDS in res.error and res.data["code"] == "in_dialog", res.error
    assert act.requests == []


def test_the_child_refuses_a_key_aimed_at_the_dialog_that_lands_in_its_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els["yes"] = El("Yes", 50000, aid="6", rid="42.1.7.8.2")
    els["prompt"] = El("Confirm Save As", 50032, rid="42.1.7.8", cls="#32770", kids=[els["yes"]])
    els["dialog"].kids.append(els["prompt"])
    els["dialog"].on_focus = lambda: setattr(El, "focused", els["yes"])
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "dialog", "window"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and PROMPT_WORDS in out["error"], out
    assert sent == []


@pytest.mark.parametrize("shape", ["owned", "pane", "plain", "list", "tree", "prompt"])
def test_a_key_that_can_land_where_it_commits_is_a_commit_where_it_is_named(shape: str) -> None:
    # verdict refuses a key that can land where it is refused; a commit where
    # it lands is a commit where it is named too, so the box is checked.
    nodes = {
        "owned": _owned_nodes(CHECKED), "pane": _with_pane(CHECKED), "plain": _with_plain_dropdown(CHECKED),
        "list": _with_dropdown_view(CHECKED, "list"), "tree": _with_dropdown_view(CHECKED, "tree"),
        "prompt": _with_prompt(CHECKED),
    }[shape]
    found = D.dialogs(nodes)
    seen = 0
    for idx in range(len(nodes)):
        gov = D.governing(nodes, idx, "", found)
        if gov is None:
            continue
        for key in ["Enter", "Space", *sorted(D.MOVE_KEYS)]:
            rule = D.judge(nodes, idx, gov, "key", key=key, aid=nodes[idx].get("aid"), found=found)
            for j in D.lands(nodes, idx, key)[1:]:
                where = D.governing(nodes, j, "", found)
                assert where is not None, (shape, idx, j)
                if D._one(nodes, j, where, "key", key, nodes[j].get("aid")) == D.COMMIT:
                    seen += 1
                    assert rule in (D.COMMIT, D.REFUSE), (shape, nodes[idx]["id"], key, nodes[j]["id"])
    assert seen > 0  # Enter on a drop-down lands in its box: a commit there


# ====================================== where the child lets a key land at all ==


def _chain(roles: list[int]) -> list[El]:
    """A window, then one control inside the one before, of these types."""
    els = [El("Window", 50032, rid="1")]
    for i, ctype in enumerate(roles):
        els.append(El(f"c{i}", ctype, rid=".".join(["1"] * (i + 2))))
        els[-2].kids = [els[-1]]
    return els


@pytest.mark.parametrize(("roles", "keys"), [
    ([50033] * (D.FOCUS_UP + 2), ["Down", "Tab", "Escape", "PageUp"]),   # panes, deeper than the reach
    ([50003, 50004, 50004, 50004], ["Enter", "Space"]),                   # a drop-down, edits inside it
    ([50003, 50000, 50004], ["Enter", "Space"]),                          # a drop-down, a button, an edit
])
def test_the_child_sends_a_key_only_where_dialogs_judged_it_can_land(
    monkeypatch: pytest.MonkeyPatch, roles: list[int], keys: list[str]
) -> None:
    # dialogs.lands (what the key is judged on) and has_focus (where the child
    # lets it go) read the same reach: at every depth they agree.
    els = _chain(roles)
    _uia_over(monkeypatch, els[0])
    _UIA, uia = W._automation()
    tree = A._walk(uia, els[0])
    nodes = A._nodes(tree, "AppWindowClass")
    for key in keys:
        named = 1  # the first control inside the window
        for at in range(named, len(els)):
            El.focused = els[at]
            want = at in D.lands(nodes, named, key)
            assert REAL_HAS_FOCUS(els[named], uia, key) is want, (key, at)


def _long_list(monkeypatch: pytest.MonkeyPatch, inner: bool) -> tuple[dict[str, El], list[str], Any]:
    """A program's own window (no file dialog) whose list holds more files
    than the child walks; the list gives the keyboard to the last one (or to
    the box with its name, ``inner``)."""
    monkeypatch.setattr(W, "MAX_NODES", 20)
    files = [El(f"file{i}.pdf", 50007, rid=f"42.1.3.{i}") for i in range(30)]
    name_box = El("Name", 50004, rid="42.1.3.29.1")
    files[-1].kids = [name_box]
    els = {"list": El("Files", 50008, rid="42.1.3", kids=files), "last": files[-1], "name_box": name_box}
    root = El("Files - Notes", 50032, rid="42.1", cls="NotesMainWnd", kids=[els["list"]])
    sent = _uia_over(monkeypatch, root)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    els["list"].on_focus = lambda: setattr(El, "focused", name_box if inner else files[-1])
    facts = {"id": "w505", "hwnd": 505, "pid": 100, "path": H.NOTES["path"], "cls": "NotesMainWnd"}
    return els, sent, facts


def test_a_key_that_moves_goes_to_a_file_the_walk_did_not_reach(monkeypatch: pytest.MonkeyPatch) -> None:
    # The cost of the check below stays small: a long list still takes Down.
    els, sent, facts = _long_list(monkeypatch, inner=False)
    out = A._act({"action": "key", "key": "Down", "element": _el(els, "list", "list")}, facts, A.Act())
    assert out == {"ok": True} and sent == ["Down"]


def test_the_child_refuses_a_key_that_lands_on_a_box_its_walk_did_not_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    els, sent, facts = _long_list(monkeypatch, inner=True)
    out = A._act({"action": "key", "key": "Down", "element": _el(els, "list", "list")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "not_focus" and out["error"] == A.LANDS_UNREAD, out
    assert sent == []


def test_the_child_refuses_a_key_that_lands_in_a_dialog_that_opened_after_its_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Focusing the dialog makes the program ask a question, which takes the
    # keyboard: the walk never saw it, so nothing judged the key there.
    els, sent, facts = _owned_child(monkeypatch, CHECKED)
    monkeypatch.setattr(A, "has_focus", REAL_HAS_FOCUS)
    yes = El("Yes", 50000, aid="6", rid="42.1.7.8.2")
    prompt = El("Confirm Save As", 50032, rid="42.1.7.8", cls="#32770", kids=[yes])

    def asks() -> None:
        els["dialog"].kids.append(prompt)
        El.focused = yes

    els["dialog"].on_focus = asks
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "dialog", "window"),
                  "dialog": {"checked": CHECKED}}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "not_focus" and out["error"] == A.LANDS_UNREAD, out
    assert sent == [] and yes.calls == []


# =============================== a window whose class cannot be read (note 3) ==


class _NoClass(El):
    """A window whose class UI Automation cannot read (it went away)."""

    @property
    def CurrentClassName(self) -> str:  # noqa: N802
        raise OSError("the window went away")

    @CurrentClassName.setter
    def CurrentClassName(self, _value: str) -> None:  # noqa: N802
        pass


class _NoRole(El):
    """A control whose role UI Automation cannot read (it went away)."""

    @property
    def CurrentControlType(self) -> int:  # noqa: N802
        raise OSError("the control went away")

    @CurrentControlType.setter
    def CurrentControlType(self, _value: int) -> None:  # noqa: N802
        pass


def _older_dialog(monkeypatch: pytest.MonkeyPatch, kind: type[El]) -> tuple[dict[str, El], list[str], Any]:
    """The older Save dialog in another language (its file name box found
    only by Windows' ids 1148 and 1001), OWNED by the program's window, the
    dialog read as ``kind``."""
    els = {
        "box": El("Dateiname:", 50004, aid="1001", rid="42.1.7.1.1", value="C:\\Anderswo\\x.pdf"),
        "save": El("Speichern", 50000, aid="1", rid="42.1.7.5"),
        "cancel": El("Abbrechen", 50000, aid="2", rid="42.1.7.6"),
        "note": El("Note", 50004, rid="42.1.9"),
    }
    els["combo"] = El("Dateiname:", 50003, aid="1148", rid="42.1.7.1", kids=[els["box"]])
    els["dialog"] = kind("Bericht exportieren", 50032, rid="42.1.7", cls="#32770",
                         kids=[els["combo"], els["save"], els["cancel"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="AppWindowClass", kids=[els["dialog"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "AppWindowClass"}
    return els, sent, facts


def test_a_window_whose_class_was_not_read_is_unsure() -> None:
    nodes = [
        {"depth": 0, "role": "window", "name": "Report - Notes"},
        {"depth": 1, "role": "window", "name": "Bericht exportieren", "cls": "", "may_be_dialog": True},
        {"depth": 2, "role": "button", "name": "Speichern", "aid": "1"},
        {"depth": 1, "role": "edit", "name": "Note"},
    ]
    found = D.dialogs(nodes, "AppWindowClass")
    assert found == [{"at": 1, "end": 3, "boxes": [], "native": True, "unsure": True}]
    assert D.judge(nodes, 2, D.governing(nodes, 2, "AppWindowClass"), "press", aid="1") == D.REFUSE
    assert D.outside(found, 3) is True  # a key aimed at the program's own box would land in it


async def test_the_daemon_refuses_in_a_window_whose_class_its_look_could_not_read(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read by the SHIPPED reader: the class it cannot read leaves the window
    # unsure, so Save is not pressed on a box holding a path elsewhere.
    els, sent, facts = _older_dialog(monkeypatch, _NoClass)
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
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        mine = acting._seen(turn, "", H.NOTES["id"])
        assert mine is not None
        assert next(n for n in mine["nodes"] if n.get("id") == "42.1.7").get("may_be_dialog") is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "42.1.7.5"}, c)
        assert res.ok is False and UNSURE_WORDS in res.error and res.data["code"] == "in_dialog", res.error
        res = await tools["desktop_key"].execute({"program": "Notes", "control": "42.1.9", "key": "Tab"}, c)
        # Only SUSPECTED to be a dialog: the words say what is known (round 8).
        assert res.ok is False and res.data["code"] == "dialog_open" and res.error == D.KEY_UNREAD, res.error
    finally:
        close_chat_turn(turn)
    assert answers.asked == [] and act.requests == [] and els["save"].calls == [] and sent == []


@pytest.mark.parametrize("kind", [_NoClass, _NoRole])
def test_the_child_refuses_in_a_window_whose_class_or_role_it_could_not_read(
    monkeypatch: pytest.MonkeyPatch, kind: type[El]
) -> None:
    els, sent, facts = _older_dialog(monkeypatch, kind)
    out = A._act({"action": "press", "element": _el(els, "save", "button")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "in_dialog" and UNSURE_WORDS in out["error"], out
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "note", "edit")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "dialog_open" and out["error"] == D.KEY_UNREAD, out
    assert els["save"].calls == [] and sent == []


# ===== a key near a part Jarvis could not read is refused in true words (round 8) ==


def test_a_key_outside_only_a_suspected_dialog_says_jarvis_could_not_read_it() -> None:
    assert "could not read part of this window" in D.KEY_UNREAD and "Nothing was pressed" in D.KEY_UNREAD
    assert "is open" not in D.KEY_UNREAD
    known = {"at": 1, "end": 3, "boxes": [2], "native": True}
    suspected = {"at": 4, "end": 6, "boxes": [], "native": True, "unsure": True}
    assert D.outside_words([suspected], 0) == D.KEY_UNREAD
    assert D.outside_words([known], 0) == D.KEY_OUTSIDE                # a file dialog read whole
    assert D.outside_words([known, suspected], 0) == D.KEY_OUTSIDE     # one known is enough to say so
    assert D.outside_words([suspected], 5) == ""                       # inside it: not this refusal


def _no_dialog_window(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, El], list[str], Any]:
    """A program's window with NO dialog: a list whose second row went away
    while it was read (its role cannot be read), and a box."""
    els = {
        "row1": El("first.txt", 50007, rid="42.1.3.1"),
        "row2": _NoRole("second.txt", 50007, rid="42.1.3.2"),
        "note": El("Note", 50004, rid="42.1.9"),
    }
    els["list"] = El("Files", 50008, rid="42.1.3", kids=[els["row1"], els["row2"]])
    root = El("Report - Notes", 50032, rid="42.1", cls="AppWindowClass", kids=[els["list"], els["note"]])
    sent = _uia_over(monkeypatch, root)
    facts = {"id": "w101", "hwnd": 101, "pid": 100, "path": H.NOTES["path"], "cls": "AppWindowClass"}
    return els, sent, facts


def test_the_child_never_says_a_dialog_is_open_when_it_only_could_not_read_a_row(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    els, sent, facts = _no_dialog_window(monkeypatch)
    out = A._act({"action": "key", "key": "Tab", "element": _el(els, "note", "edit")}, facts, A.Act())
    assert out["ok"] is False and out["code"] == "dialog_open" and out["error"] == D.KEY_UNREAD, out
    assert "A Save or Open dialog is open" not in out["error"] and sent == []


async def test_the_daemon_never_says_a_dialog_is_open_when_its_look_could_not_read_a_window(
    db_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The look: no file dialog, one window inside whose class could not be
    # read (the reader marks it may_be_dialog).
    nodes = [
        {"depth": 0, "role": "window", "name": "Report - Notes", "enabled": True, "id": "42.1"},
        {"depth": 1, "role": "window", "name": "", "enabled": True, "id": "42.1.4", "cls": "", "may_be_dialog": True},
        {"depth": 1, "role": "edit", "name": "Note", "enabled": True, "id": "42.1.9"},
    ]
    res, act = await _key(db_dir, monkeypatch, nodes, "42.1.9", "Tab")
    assert res.ok is False and res.data["code"] == "dialog_open" and res.error == D.KEY_UNREAD, res.error
    assert act.requests == []
    # The control: a file dialog read whole is said to be open.
    res, act = await _key(db_dir, monkeypatch, _owned_nodes(CHECKED), "42.1.9", "Tab")
    assert res.ok is False and res.error == D.KEY_OUTSIDE and act.requests == [], res.error


def test_the_older_dialog_read_whole_is_checked_by_its_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    # The control: the same dialog with its class read is a file dialog.
    els, sent, facts = _older_dialog(monkeypatch, El)
    out = A._act({"action": "press", "element": _el(els, "save", "button"), "dialog": {"checked": CHECKED}},
                 facts, A.Act())
    assert out["ok"] is False and out["code"] == "check_path" and els["save"].calls == []


# ======================================= a path that is not the file it names ==


def _ctx(ws: Path) -> Any:
    return SimpleNamespace(workspace=str(ws), task_scope=None)


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    (tmp_path / "work" / "sub").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    return tmp_path / "work"


@pytest.mark.parametrize("name", [
    "report.lnk", "Report.LNK", "report.url", "report.pif",
    "report.lnk.", "report.lnk. .", "report.lnk . ",      # dots and spaces Windows drops
    "Link.lnk/x.pdf", "Link.url/x.pdf",                  # a folder on the way
])
def test_a_shortcut_is_refused(ws: Path, name: str) -> None:
    path, why = acting.check_save_path(_ctx(ws), str(ws.joinpath(*name.split("/"))))
    assert path == "" and "goes through a shortcut" in why and "follows a shortcut" in why, why


async def test_a_shortcut_is_refused_before_anything_is_typed(db_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, tools = _setup_owned(db_dir, monkeypatch)
    answers = H.Answers("allow")
    turn = open_chat_turn(answers)
    try:
        c = H.ctx(db_dir / "work", turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_type"].execute(
            {"program": "Notes", "control": "42.1.7.1.1", "text": str(db_dir / "work" / "report.lnk")}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is False and "goes through a shortcut" in res.error and "Nothing was typed" in res.error
    assert res.data["code"] == "outside" and answers.asked == [] and act.requests == []


def test_a_folder_shortcut_is_refused(ws: Path) -> None:
    # A folder Windows shows as a link to another (its desktop.ini and
    # target.lnk): the dialog saves into the folder it points to. Since
    # review round 8 ANY desktop.ini refuses (test_leap35b_path_is_the_file).
    (ws / "sub" / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (ws / "sub" / "target.lnk").write_bytes(b"L")
    path, why = acting.check_save_path(_ctx(ws), str(ws / "sub" / "x.pdf"))
    assert path == "" and "goes through the folder sub, which holds a desktop.ini file" in why, why
    (ws / "sub" / "target.lnk").unlink()
    assert acting.check_save_path(_ctx(ws), str(ws / "sub" / "x.pdf"))[0] == ""
    (ws / "sub" / "desktop.ini").unlink()  # neither: an ordinary folder
    assert acting.check_save_path(_ctx(ws), str(ws / "sub" / "x.pdf")) == (str((ws / "sub" / "x.pdf").resolve()), "")


def test_a_name_between_percent_signs_is_refused(ws: Path) -> None:
    path, why = acting.check_save_path(_ctx(ws), str(ws / "%TEMP%" / "x.pdf"))
    assert path == "" and "has a percent sign (%)" in why, why
    # Since review round 8 one percent sign is refused too: a dialog can read
    # it as the start of such a name.
    path, why = acting.check_save_path(_ctx(ws), str(ws / "50% off.pdf"))
    assert path == "" and "has a percent sign (%)" in why, why


def test_a_hard_link_is_refused(ws: Path) -> None:
    outside = ws.parent / "elsewhere" / "kept.txt"
    outside.write_text("kept", encoding="utf-8")
    os.link(outside, ws / "kept.txt")
    path, why = acting.check_save_path(_ctx(ws), str(ws / "kept.txt"))
    assert path == "" and "(a hard link)" in why, why
    (ws / "own.txt").write_text("mine", encoding="utf-8")
    assert acting.check_save_path(_ctx(ws), str(ws / "own.txt"))[1] == ""  # one name: its own


@pytest.mark.parametrize("raw", [
    "\\\\?\\C:\\Work\\x.pdf", "\\\\.\\C:\\Work\\x.pdf", "\\??\\C:\\Work\\x.pdf",  # long-path prefixes
    "\\\\server\\share\\x.pdf", "//server/share/x.pdf",                           # another computer
    "\\\\.\\COM1", "\\\\.\\pipe\\x",                                             # a device
    "%TEMP%\\x.pdf", "~\\x.pdf", "~/x.pdf", "x.pdf", "C:x.pdf",                  # not a full path
    "\\Work\\x.pdf",                                    # no drive letter: a reader's own current drive
    "shell:Documents\\x.pdf", "file:///C:/Work/x.pdf",                           # a shell place, a web address
])
def test_a_path_that_is_not_a_plain_full_path_is_refused(ws: Path, raw: str) -> None:
    path, why = acting.check_save_path(_ctx(ws), raw)
    assert path == "" and "needs the FULL path" in why, (raw, why)


def test_a_relative_part_is_folded_before_the_check(ws: Path) -> None:
    path, why = acting.check_save_path(_ctx(ws), str(ws / "sub" / ".." / ".." / "x.pdf"))
    assert path == "" and "is not in it" in why
    path, why = acting.check_save_path(_ctx(ws), str(ws / "sub" / ".." / "x.pdf"))
    assert why == "" and path == str((ws / "x.pdf").resolve())  # what is typed is the folded path


def test_a_link_to_another_folder_is_followed_before_the_check(ws: Path) -> None:
    link = ws / "linked"
    target = ws.parent / "elsewhere"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)
    path, why = acting.check_save_path(_ctx(ws), str(link / "x.pdf"))
    assert path == "" and "is not in it" in why, why


@WINDOWS
def test_a_stream_of_a_file_is_refused_in_its_own_words(ws: Path) -> None:
    for name in ("x.pdf:hidden", "x.pdf::$DATA"):
        path, why = acting.check_save_path(_ctx(ws), str(ws / name))
        assert path == "" and "has a colon (:) after the drive" in why and "is not in it" not in why, why


@WINDOWS
@pytest.mark.parametrize("name", ["report.pdf.", "NUL", "nul"])
def test_a_path_windows_reads_as_another_file_is_refused(ws: Path, name: str) -> None:
    # A dot or a space at the end of a name Windows drops: kept by Python's
    # resolve() while no file by the shorter name exists; one that exists is
    # resolved to it, and that is what is typed. NUL is a device in a full
    # path on every Windows. A FOLDER named so ("new.") that is not there is
    # refused as a folder that is not on this PC (review round 8, clause a).
    path, why = acting.check_save_path(_ctx(ws), str(ws.joinpath(*name.split("/"))))
    assert path == "" and "Windows reads" in why and "which is not the file the path names" in why, why
    path, why = acting.check_save_path(_ctx(ws), str(ws / "new." / "x.pdf"))
    assert path == "" and "not a folder:" in why, why


@WINDOWS
@pytest.mark.parametrize("name", ["con", "COM1", "AUX", "LPT1", "PRN"])
def test_a_device_name_is_refused_where_windows_reads_it_as_the_device(ws: Path, name: str) -> None:
    # This PC's Windows reads these as files inside a full path, older
    # versions as devices: the check follows what THIS Windows reads
    # (GetFullPathNameW).
    text = str(ws / name)
    path, why = acting.check_save_path(_ctx(ws), text)
    if os.path.normcase(os.path.abspath(text)) != os.path.normcase(text):
        assert path == "" and "Windows reads" in why, why
    else:
        assert why == "" and path == text


@WINDOWS
def test_a_short_name_is_the_folder_it_leads_to(ws: Path) -> None:
    import ctypes

    def short(p: Path) -> str:
        buf = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, 1024)  # type: ignore[attr-defined]
        return buf.value

    away = ws.parent / "elsewhere with a long name"
    away.mkdir()
    near = ws / "inside with a long name"
    near.mkdir()
    if short(away) in ("", str(away)):
        pytest.skip("this drive keeps no short names")
    path, why = acting.check_save_path(_ctx(ws), short(away) + "\\x.pdf")
    assert path == "" and "is not in it" in why, why
    path, why = acting.check_save_path(_ctx(ws), short(near) + "\\x.pdf")
    assert why == "" and path == str((near / "x.pdf").resolve())  # typed by its long name
