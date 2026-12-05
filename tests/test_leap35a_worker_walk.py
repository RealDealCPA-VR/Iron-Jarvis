"""Next leaps 35-a, review round 1: the child's walk of a window checks each
part drawn by ANOTHER process against the never list before it reads it.

A program can raise a part of another process inside its own window (a
sign-in prompt, a password manager's fill box). The never list and the
program's answer were checked on the top-level window only; a part whose
process is on the never list (or cannot be told) is now listed as "part of
another program, not read", with nothing under it read. A part of an
ordinary helper process (an embedded web view) is read as before.

Pure: the child's Windows calls are replaced by a fake tree.
"""

from __future__ import annotations

from typing import Any

import pytest

from iron_jarvis import desktop_worker as W

PROGRAM_PID = 100
HOST_PID = 101
HELPER_PID = 300
VAULT_PID = 400
GONE_PID = 500
SECRET = "made-up-vault-entry-words"


class El:
    def __init__(self, name: str, pid: int, kids: "list[El] | None" = None, value: str = "") -> None:
        self.CurrentName = name
        self.CurrentProcessId = pid
        self.CurrentControlType = 50004  # edit
        self.CurrentAutomationId = ""
        self.CurrentIsPassword = False
        self.CurrentIsEnabled = True
        self.CurrentClassName = ""
        self.kids = kids or []
        self.value = value
        self.reads = 0

    def GetCurrentPropertyValue(self, _pid: Any) -> str:  # noqa: N802 — UI Automation's name
        self.reads += 1
        return self.value

    def GetRuntimeId(self) -> list[int]:  # noqa: N802
        return [id(self) % 1000]


class Walker:
    def __init__(self, parent_of: dict[int, list[El]]) -> None:
        self.parent_of = parent_of

    def GetFirstChildElement(self, el: El) -> "El | None":  # noqa: N802
        return el.kids[0] if el.kids else None

    def GetNextSiblingElement(self, el: El) -> "El | None":  # noqa: N802
        for parent in self.parent_of.values():
            if el in parent:
                at = parent.index(el)
                return parent[at + 1] if at + 1 < len(parent) else None
        return None


def _look(
    monkeypatch: pytest.MonkeyPatch, root: El, paths: dict[int, str], exe_path: Any = None
) -> dict[str, Any]:
    everything: dict[int, list[El]] = {}
    stack = [root]
    while stack:
        el = stack.pop()
        everything[id(el)] = el.kids
        stack.extend(el.kids)
    facts = {"id": "w1", "hwnd": 1, "pid": PROGRAM_PID, "path": paths[PROGRAM_PID], "title": "Notes",
             "product": "Notes", "rect": [0, 0, 10, 10]}
    monkeypatch.setattr(W, "_checked", lambda req: (facts, None))
    walker = Walker(everything)

    class UIA:
        UIA_ValueValuePropertyId = 1
        UIA_TextPatternId = 2

    class Auto:
        ControlViewWalker = walker

        def ElementFromHandle(self, _h: int) -> El:  # noqa: N802
            return root

    monkeypatch.setattr(W, "_automation", lambda: (UIA, Auto()))
    monkeypatch.setattr(W, "_window_pid", lambda hwnd: HOST_PID)
    monkeypatch.setattr(W, "_exe_path", exe_path or (lambda pid: paths.get(pid, "")))
    monkeypatch.setattr(W, "_version_strings", lambda path: ("", ""))
    return W.op_look({"op": "look", "window": "w1", "never": [], "own_pids": []})


def test_a_part_of_a_program_on_the_never_list_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    vault_field = El("Entry", VAULT_PID, value=SECRET)
    vault = El("Fill box", VAULT_PID, [vault_field], value=SECRET)
    gone = El("Unknown part", GONE_PID, [El("Inner", GONE_PID, value=SECRET)], value=SECRET)
    web = El("Help page", HELPER_PID, [El("Paragraph", HELPER_PID, value="helper words")])
    frame = El("Title bar", HOST_PID, value="frame words")
    root = El("Notes", PROGRAM_PID, [El("Note", PROGRAM_PID, value="milk"), frame, web, vault, gone])
    paths = {
        PROGRAM_PID: r"C:\Programs\Notes\notes.exe",
        HOST_PID: r"C:\Programs\Notes\notes.exe",
        HELPER_PID: r"C:\Programs\Notes\notes-helper.exe",
        VAULT_PID: r"C:\Programs\KeePass\KeePass.exe",
        # GONE_PID: its program file cannot be told: the safe side.
    }
    out = _look(monkeypatch, root, paths)
    assert out["ok"] is True
    text = repr(out["nodes"])
    assert SECRET not in text
    names = [n["name"] for n in out["nodes"]]
    assert names.count(W.OTHER_PART) == 2, names
    # Nothing under a refused part was even asked for its value.
    assert vault.reads == 0 and vault_field.reads == 0 and gone.reads == 0
    assert "Entry" not in names and "Inner" not in names
    # The program's own parts, its frame and an ordinary helper are read.
    values = {n["name"]: n.get("value") for n in out["nodes"]}
    assert values["Note"] == "milk" and values["Title bar"] == "frame words"
    assert values["Paragraph"] == "helper words"


def test_a_store_apps_frame_is_the_windows_own_part(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Store app's window is made by its frame host (on the never list as a
    program that cannot be told by itself); the app draws the content. The
    frame host that made THIS window is one of the window's own processes,
    so the app's content under it is read."""
    content = El("Display", PROGRAM_PID, value="42")
    root = El("Calculator", HOST_PID, [content])
    paths = {
        PROGRAM_PID: r"C:\Program Files\WindowsApps\Calc\CalculatorApp.exe",
        HOST_PID: r"C:\Windows\System32\ApplicationFrameHost.exe",
    }
    out = _look(monkeypatch, root, paths)
    assert out["ok"] is True
    values = {n["name"]: n.get("value") for n in out["nodes"]}
    assert values.get("Display") == "42", out["nodes"]
    assert W.OTHER_PART not in values



def test_a_part_whose_check_fails_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """35-a review round 5: a part of another process whose program cannot be
    LOOKED UP (Windows raises while the child asks) is refused, the safe
    side, never read. Only the "a check that fails is a refusal" branch of
    ``_part_refused`` reaches this case: the lookup raises before the never
    list is asked."""
    broken = El("Odd part", HELPER_PID, [El("Inner", HELPER_PID, value=SECRET)], value=SECRET)
    root = El("Notes", PROGRAM_PID, [El("Note", PROGRAM_PID, value="milk"), broken])
    paths = {PROGRAM_PID: r"C:\Programs\Notes\notes.exe", HOST_PID: r"C:\Programs\Notes\notes.exe",
             HELPER_PID: r"C:\Programs\Notes\notes-helper.exe"}

    def exe_path(pid: int) -> str:
        if pid == HELPER_PID:
            raise OSError("access denied")
        return paths.get(pid, "")

    out = _look(monkeypatch, root, paths, exe_path)
    assert out["ok"] is True
    assert SECRET not in repr(out["nodes"])
    names = [n["name"] for n in out["nodes"]]
    assert names.count(W.OTHER_PART) == 1 and "Inner" not in names
    assert broken.reads == 0
    assert {n["name"]: n.get("value") for n in out["nodes"]}["Note"] == "milk"
