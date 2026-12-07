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
    state: dict[str, Any] = {"now": 0.0, "idle": [], "sent": [], "front": True}

    def idle() -> int:
        seq = state["idle"]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(A, "_now", lambda: state["now"])
    monkeypatch.setattr(A, "_sleep", lambda s: state.__setitem__("now", state["now"] + s))
    monkeypatch.setattr(A, "idle_ms", idle)
    monkeypatch.setattr(A, "in_front", lambda hwnd: state["front"])
    monkeypatch.setattr(A, "send_key", lambda name: state["sent"].append(name))
    return state


def test_a_key_waits_for_two_quiet_seconds(clock: dict[str, Any]) -> None:
    clock["idle"] = [400, 900, 1500, 2100, 2400]
    el = _El()
    assert A._key(el, 1, "Enter", A.Act()) is None
    assert clock["sent"] == ["Enter"] and el.focused == 1


def test_a_key_is_refused_while_the_user_keeps_typing(clock: dict[str, Any]) -> None:
    clock["idle"] = [100]
    el = _El()
    out = A._key(el, 1, "Enter", A.Act())
    assert out is not None and out["code"] == "user_busy"
    assert clock["sent"] == [] and el.focused == 0
    assert clock["now"] >= A.IDLE_WAIT_S  # it waited, on the injected clock, then gave up


def test_a_key_is_refused_when_the_user_came_back_meanwhile(clock: dict[str, Any]) -> None:
    clock["idle"] = [2500, 50]
    out = A._key(_El(), 1, "Tab", A.Act())
    assert out is not None and out["code"] == "user_busy" and clock["sent"] == []


def test_a_key_is_refused_when_the_window_is_not_in_front_or_the_answer_went(clock: dict[str, Any]) -> None:
    clock["idle"] = [2500]
    clock["front"] = False
    out = A._key(_El(), 1, "Enter", A.Act())
    assert out is not None and out["code"] == "not_front" and clock["sent"] == []
    clock["front"] = True
    late = A.Act()
    late.close()  # the daemon was already answered: nothing starts after that
    out = A._key(_El(), 1, "Enter", late)
    assert out is not None and clock["sent"] == []
    out = A._key(_El(), 1, "Alt+F4", A.Act())
    assert out is not None and out["code"] == "bad_key" and clock["sent"] == []
