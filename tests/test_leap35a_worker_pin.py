"""Next leaps 35-a: the desktop child only READS, and only the child talks to
UI Automation.

* ``desktop_worker.py`` calls nothing that presses, types, selects, focuses,
  scrolls or moves (no ``Invoke``, ``SetValue``, ``SetFocus``, ``Select``,
  ``SendInput``, ``SetForegroundWindow``, ``PostMessage`` ...): acting is a
  later release's own answer.
* No module the daemon loads imports ``comtypes`` (a COM call into another
  program can wait inside Windows; the v1.410.2 rule): only the child does,
  inside its functions.
* The child is reachable in the packaged app (its fast path and the hidden
  command) and its UI Automation code is made at build time (the spec).
"""

from __future__ import annotations

import ast
from pathlib import Path

import iron_jarvis

SRC = Path(iron_jarvis.__file__).resolve().parent
REPO = SRC.parent.parent
WORKER = SRC / "desktop_worker.py"

#: Names whose call would act on another program's window.
ACTING = frozenset({
    "Invoke", "SetValue", "SetFocus", "Select", "AddToSelection", "RemoveFromSelection", "Toggle",
    "Expand", "Collapse", "ScrollIntoView", "Scroll", "SetScrollPercent", "DoDefaultAction", "Move",
    "Resize", "Rotate", "SetWindowVisualState", "Close", "SetDockPosition", "SendInput", "keybd_event",
    "mouse_event", "SetCursorPos", "SetForegroundWindow", "BringWindowToTop", "SetActiveWindow",
    "SetFocus", "PostMessageW", "PostMessageA", "PostMessage", "SendMessageW", "SendMessageA",
    "SendMessage", "ShowWindow", "SetWindowPos", "MoveWindow", "SetWindowTextW", "Realize",
})


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _called_names(tree: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute):
                out.add(f.attr)
            elif isinstance(f, ast.Name):
                out.add(f.id)
        elif isinstance(node, ast.Attribute):
            # A method taken without a call (passed on, stored) counts too.
            if node.attr in ACTING:
                out.add(node.attr)
    return out


def test_the_child_calls_nothing_that_acts() -> None:
    names = _called_names(ast.parse(_read(WORKER)))
    assert names & ACTING == set(), sorted(names & ACTING)
    # What it does call: it reads properties, walks the tree, draws a copy.
    assert {"ElementFromHandle", "GetFirstChildElement", "GetNextSiblingElement", "PrintWindow"} <= names


def _imports_comtypes(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "comtypes" for a in node.names):
            lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "comtypes":
            lines.append(node.lineno)
    return lines


def test_only_the_child_imports_comtypes_and_only_inside_its_functions() -> None:
    found = {
        str(path.relative_to(SRC)): _imports_comtypes(ast.parse(_read(path)))
        for path in SRC.rglob("*.py")
    }
    users = {k for k, v in found.items() if v}
    assert users == {"desktop_worker.py"}, users
    worker = ast.parse(_read(WORKER))
    top_level = [n for n in worker.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert _imports_comtypes(ast.Module(body=top_level, type_ignores=[])) == []


def test_the_child_is_reachable_in_the_packaged_app() -> None:
    from iron_jarvis.desktop import client

    entry = _read(REPO / "packaging" / "ironjarvis_entry.py")
    assert f'DESKTOP_WORKER_SUBCOMMAND = "{client.WORKER_SUBCOMMAND}"' in entry
    assert "from iron_jarvis.desktop_worker import main as desktop_main" in entry
    cli = _read(SRC / "daemon" / "cli.py")
    assert f'@app.command("{client.WORKER_SUBCOMMAND}", hidden=True)' in cli
    spec = _read(REPO / "packaging" / "ironjarvis.spec")
    assert 'GetModule("UIAutomationCore.dll")' in spec
    assert "comtypes.gen" in spec


def test_the_client_runs_the_child_through_procs_with_a_deadline() -> None:
    src = _read(SRC / "desktop" / "client.py")
    assert "procs.run(" in src and "timeout=timeout + WORKER_START_S" in src
    assert "subprocess" not in src
