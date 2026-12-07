"""Next leaps 35-b: the acting child (``desktop_act_worker.py``) acts through
the program's own controls, never the mouse, and sends a key only from the
short list, only after the user's own input has paused two seconds.

* it is reachable in the packaged app (the entry's fast path and the CLI's
  hidden command) and runs through ``core/procs`` (cancelled = its process
  tree killed), never ``subprocess``;
* it is per-monitor DPI aware before its first window call (the pointer lands
  where the control is);
* it never moves or clicks the mouse, never posts window messages, and sends
  input only in ``send_key`` (one key down and up);
* the daemon's key list and the child's are the same keys;
* a key waits for two seconds without the user's own input, is refused when
  the user keeps typing, and is refused again when the user's input came
  back while the window was brought up (an injected clock, no sleep);
* the reading child stays read-only (pinned by test_leap35a_worker_pin).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import iron_jarvis
from iron_jarvis import desktop_act_worker as A
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client

SRC = Path(iron_jarvis.__file__).resolve().parent
REPO = SRC.parent.parent
CHILD = SRC / "desktop_act_worker.py"

#: Names whose call would take the user's mouse or go around the program's
#: own controls.
NEVER = frozenset({
    "SetCursorPos", "mouse_event", "keybd_event", "PostMessageW", "PostMessageA", "PostMessage",
    "SendMessageW", "SendMessageA", "SendMessage", "SetForegroundWindow", "BringWindowToTop",
    "SetActiveWindow", "MoveWindow", "SetWindowPos", "ShowWindow", "BlockInput", "ClipCursor",
})


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _calls(tree: ast.AST) -> list[tuple[str, str]]:
    """(name, enclosing function) for every call and attribute in the file."""
    out: list[tuple[str, str]] = []

    def walk(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(child, ast.Attribute):
                out.append((child.attr, here))
            elif isinstance(child, ast.Name):
                out.append((child.id, here))
            walk(child, here)

    walk(tree, "")
    return out


def test_the_child_is_reachable_in_the_packaged_app_and_runs_through_procs() -> None:
    entry = _read(REPO / "packaging" / "ironjarvis_entry.py")
    assert f'DESKTOP_ACT_WORKER_SUBCOMMAND = "{client.ACT_SUBCOMMAND}"' in entry
    assert "from iron_jarvis.desktop_act_worker import main" in entry
    cli = _read(SRC / "daemon" / "cli.py")
    assert f'@app.command("{client.ACT_SUBCOMMAND}", hidden=True)' in cli
    src = _read(SRC / "desktop" / "client.py")
    body = src[src.index("async def act("):]
    body = body[: body.index("\ndef ") if "\ndef " in body else len(body)]
    assert "procs.run_async(" in body and "subprocess" not in src


def test_the_child_is_dpi_aware_before_its_first_window_call() -> None:
    tree = ast.parse(_read(CHILD))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    first = main.body[0]
    assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Call)
    assert getattr(first.value.func, "attr", "") == "dpi_aware"


def test_the_child_never_takes_the_mouse_and_sends_input_only_as_one_key() -> None:
    calls = _calls(ast.parse(_read(CHILD)))
    assert {name for name, _fn in calls} & NEVER == set()
    assert {fn for name, fn in calls if name == "SendInput"} == {"send_key"}
    assert {fn for name, fn in calls if name == "send_key"} == {"_key"}  # its only caller
    # It never imports comtypes itself: it reaches Windows UI Automation
    # through the reading child's own helper.
    assert "import comtypes" not in _read(CHILD) and "from comtypes" not in _read(CHILD)


def test_the_daemons_keys_are_the_childs_keys() -> None:
    assert set(acting.KEYS.values()) == set(A.VK) | {"Shift+Tab"}
    assert A.IDLE_S == 2.0


class _El:
    def __init__(self) -> None:
        self.focused = 0

    def SetFocus(self) -> None:  # noqa: N802 — the Windows name
        self.focused += 1


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"now": 0.0, "idle": [], "sent": [], "front": True, "focus": True}

    def idle() -> int:
        seq = state["idle"]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(A, "_now", lambda: state["now"])
    monkeypatch.setattr(A, "_sleep", lambda s: state.__setitem__("now", state["now"] + s))
    monkeypatch.setattr(A, "idle_ms", idle)
    monkeypatch.setattr(A, "in_front", lambda hwnd: state["front"])
    monkeypatch.setattr(A, "has_focus", lambda el, uia, key="": state["focus"])
    monkeypatch.setattr(A, "send_key", lambda name: state["sent"].append(name))
    return state


def test_a_key_waits_for_two_quiet_seconds(clock: dict[str, Any]) -> None:
    clock["idle"] = [400, 900, 1500, 2100, 2400]
    el = _El()
    assert A._key(el, 1, "Enter", A.Act(), None) is None
    assert clock["sent"] == ["Enter"] and el.focused == 1


def test_a_key_is_refused_while_the_user_keeps_typing(clock: dict[str, Any]) -> None:
    clock["idle"] = [100]
    el = _El()
    out = A._key(el, 1, "Enter", A.Act(), None)
    assert out is not None and out["code"] == "user_busy"
    assert clock["sent"] == [] and el.focused == 0
    assert clock["now"] >= A.IDLE_WAIT_S  # it waited, on the injected clock, then gave up


def test_a_key_is_refused_when_the_user_came_back_meanwhile(clock: dict[str, Any]) -> None:
    clock["idle"] = [2500, 50]
    out = A._key(_El(), 1, "Tab", A.Act(), None)
    assert out is not None and out["code"] == "user_busy" and clock["sent"] == []


def test_a_key_is_refused_when_the_window_is_not_in_front_or_the_answer_went(clock: dict[str, Any]) -> None:
    clock["idle"] = [2500]
    clock["front"] = False
    out = A._key(_El(), 1, "Enter", A.Act(), None)
    assert out is not None and out["code"] == "not_front" and clock["sent"] == []
    clock["front"] = True
    late = A.Act()
    late.close()  # the daemon was already answered: nothing starts after that
    out = A._key(_El(), 1, "Enter", late, None)
    assert out is not None and clock["sent"] == []
    out = A._key(_El(), 1, "Alt+F4", A.Act(), None)
    assert out is not None and out["code"] == "bad_key" and clock["sent"] == []


def test_a_key_is_refused_when_the_keyboard_is_not_on_the_control_named(clock: dict[str, Any]) -> None:
    # 35-b review: the key is judged on the control named (the risk door, the
    # Save dialog's rules) and Windows sends it to whatever holds the
    # keyboard. Focus left on another control (the name box, a Delete
    # button): the key is not sent.
    clock["idle"] = [2500]
    clock["focus"] = False
    out = A._key(_El(), 1, "Enter", A.Act(), None)
    assert out is not None and out["code"] == "not_focus" and clock["sent"] == []
    assert "Nothing was pressed" in out["error"]


class _Node:
    """A control for ``desktop_act_worker.has_focus`` (nothing real)."""

    def __init__(self, parent: "_Node | None" = None, *, focus: bool = False, ctype: int = 50033) -> None:
        self.parent = parent
        self.CurrentHasKeyboardFocus = focus
        self.CurrentControlType = ctype  # UI Automation's control type (50033: a pane)
        self.focused = 0

    def SetFocus(self) -> None:  # noqa: N802 — the Windows name
        self.focused += 1


class _Walker:
    def GetParentElement(self, el: _Node) -> "_Node | None":  # noqa: N802 — the Windows name
        return el.parent


class _Uia:
    """UI Automation's focus questions, over :class:`_Node` (nothing real)."""

    ControlViewWalker = _Walker()

    def __init__(self, focused: "_Node | None", fail: bool = False) -> None:
        self.focused = focused
        self.fail = fail

    def GetFocusedElement(self) -> "_Node | None":  # noqa: N802
        if self.fail:
            raise OSError("UI Automation did not answer")
        return self.focused

    def CompareElements(self, a: Any, b: Any) -> bool:  # noqa: N802
        return a is b


def test_the_keyboard_counts_as_on_a_control_only_when_it_is_on_it_or_inside_it() -> None:
    window = _Node()
    combo = _Node(window)
    inner = _Node(_Node(combo))  # the drop-down's own box, two levels in
    other = _Node(window)
    # The control itself says it holds the keyboard.
    assert A.has_focus(_Node(window, focus=True), _Uia(None)) is True
    # An editable drop-down gives the keyboard to its own box inside it.
    assert A.has_focus(combo, _Uia(inner)) is True
    # Another control holds it, or one around it: not on it.
    assert A.has_focus(combo, _Uia(other)) is False
    assert A.has_focus(inner, _Uia(combo)) is False
    deep = combo
    for _ in range(A.FOCUS_UP + 1):
        deep = _Node(deep)
    assert A.has_focus(combo, _Uia(deep)) is False  # deeper than it looks
    # Nothing holds it, or it cannot be told: not on it (the key is not sent).
    assert A.has_focus(combo, _Uia(None)) is False
    assert A.has_focus(combo, _Uia(inner, fail=True)) is False


BUTTON, COMBO, EDIT, LIST_ITEM, LIST, GROUP, WINDOW = 50000, 50003, 50004, 50007, 50008, 50026, 50032


def test_enter_and_space_count_only_on_the_control_named_or_its_own_box() -> None:
    # 35-b review round 3: Enter and Space do what the control holding the
    # keyboard does. Named on a window, a group or a list while a button or an
    # item inside it holds the keyboard, they would press THAT control, which
    # the risk door never judged (Enter named on "Invoices" pressing "Delete
    # invoice"): not on it.
    window = _Node(ctype=WINDOW)
    group = _Node(window, ctype=GROUP)
    delete = _Node(group, ctype=BUTTON)
    combo = _Node(window, ctype=COMBO)
    own_box = _Node(_Node(combo), ctype=EDIT)  # the drop-down's own box, two levels in
    a_list = _Node(window, ctype=LIST)
    item = _Node(a_list, ctype=LIST_ITEM)
    for key in ("Enter", "Space"):
        assert A.has_focus(window, _Uia(delete), key) is False, key
        assert A.has_focus(group, _Uia(delete), key) is False, key
        assert A.has_focus(a_list, _Uia(item), key) is False, key
        assert A.has_focus(delete, _Uia(delete), key) is True, key       # the control itself
        assert A.has_focus(combo, _Uia(own_box), key) is True, key        # an editable drop-down's box
        assert A.has_focus(combo, _Uia(_Node(_Node(_Node(combo)), ctype=EDIT)), key) is False, key  # deeper
        assert A.has_focus(group, _Uia(_Node(group, ctype=EDIT)), key) is False, key  # a group is no box
    # A key that only moves still counts inside the control named (a list
    # gives the keyboard to its item).
    for key in ("Down", "Tab", "Escape"):
        assert A.has_focus(a_list, _Uia(item), key) is True, key
        assert A.has_focus(window, _Uia(delete), key) is True, key


def test_enter_named_on_a_window_never_presses_the_button_holding_the_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Through the shipped ``_key`` and the real ``has_focus`` (only the clock,
    # the user's input, the front window and the keyboard are pretend).
    sent: list[str] = []
    monkeypatch.setattr(A, "_now", lambda: 0.0)
    monkeypatch.setattr(A, "_sleep", lambda s: None)
    monkeypatch.setattr(A, "idle_ms", lambda: 10_000)
    monkeypatch.setattr(A, "in_front", lambda hwnd: True)
    monkeypatch.setattr(A, "send_key", sent.append)
    window = _Node(ctype=WINDOW)
    delete = _Node(window, ctype=BUTTON)
    out = A._key(window, 1, "Enter", A.Act(), _Uia(delete))
    assert out is not None and out["code"] == "not_focus" and sent == []
    assert A._key(window, 1, "Tab", A.Act(), _Uia(delete)) is None and sent == ["Tab"]
    assert A._key(delete, 1, "Enter", A.Act(), _Uia(delete)) is None and sent == ["Tab", "Enter"]
