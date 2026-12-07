"""A file dialog that WRITES (next leaps 35-b): what Jarvis may do in a
program's Save, Save as or Export dialog, decided BY CODE.

The daemon (``desktop/acting.py``, on the window as Jarvis last read it) and
the acting child (``desktop_act_worker.py``, on the window as it is when it
acts) ask the same questions here. Pure and dependency-free: the child
imports it.

WHERE A FILE DIALOG IS. A Windows dialog box (window class ``#32770``) that
holds a file name box. It can be the window Jarvis read, or sit ANYWHERE in
it: a program's Save dialog is OWNED by the program's window, so Windows
does not list it as a window of its own (``desktop_worker.op_windows`` skips
owned windows, and stays so) and a look at the program's window shows it
inside. Every dialog box in the window is found, at any depth
(:func:`dialogs`), and a control follows the NEAREST dialog box around it
(:func:`governing`): a "Replace the file?" prompt inside a Save dialog is a
prompt of its own (the risk door asks there), not the Save dialog.

WHAT JARVIS DOES IN ONE THAT WRITES (its commit button does not read exactly
"Open": Save, Export, Save as, one in another language, all the safe side),
:func:`step`:

* types into the file name box only the full path the daemon checked
  (:data:`PATH`);
* commits it (Save pressed, Enter, Space on Save) only while the file name box
  holds exactly that path (:data:`COMMIT`);
* types into another box, chooses in a drop-down that is not the file name
  box (Save as type), presses Cancel, or a key that only moves (:data:`FREE`);
* nothing else (:data:`REFUSE`): not a file in the list (pressing one saves
  over it), not New folder (it writes where the dialog stands), not the file
  name box's own drop-down (it puts a name in the box unchecked), not a
  folder in the tree. The full path in the file name box is the one way.

A key aimed at a control OUTSIDE every such dialog while one is open in the
window is refused too (:func:`outside`): the dialog holds the keyboard, so
the key would land in it.
"""

from __future__ import annotations

from typing import Any

#: The window class of a Windows dialog box.
DIALOG_CLASS = "#32770"
#: The ids Windows gives a file dialog's name box (the edit, and the drop-down
#: holding it), its commit button and its Cancel button.
NAME_BOX_IDS = frozenset({"1001", "1148", "FileNameControlHost"})
COMMIT_ID = "1"
CANCEL_ID = "2"
#: Roles text is typed into (a Space there is a typed space).
TEXT_ROLES = frozenset({"edit", "document", "combo box", "spinner"})
#: Roles a Space or Enter on presses.
BUTTON_ROLES = frozenset({"button", "split button"})
#: Keys that only move the focus or the selection.
MOVE_KEYS = frozenset({
    "Escape", "Tab", "Shift+Tab", "Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown",
})

#: What a step in a dialog that writes needs (:func:`step`).
FREE = ""
PATH = "path"
COMMIT = "commit"
REFUSE = "refuse"

IN_DIALOG = (
    "In a Save dialog Jarvis only types the FULL path into the file name box, chooses in a list like "
    "Save as type, and presses Save or Cancel. Nothing was done."
)
KEY_OUTSIDE = (
    "A Save dialog is open in this window, and a key would land in it. Finish it first (type the full path "
    "into its file name box, then press Save) or press Cancel. Nothing was pressed."
)


def _depth(node: dict[str, Any]) -> int:
    try:
        return int(node.get("depth") or 0)
    except (TypeError, ValueError):
        return 0


def is_name_box(role: Any, aid: Any, name: Any) -> bool:
    """Whether a control is a file dialog's name box (the edit or the
    drop-down that holds it)."""
    return str(role or "") in ("edit", "combo box") and (
        str(aid or "") in NAME_BOX_IDS or str(name or "").casefold().startswith("file name")
    )


def opens_only(commit_name: Any) -> bool:
    """Whether a commit button reads exactly "Open" (a dialog that only
    opens). Every other word is a dialog that writes: the safe side."""
    return " ".join(str(commit_name or "").replace("&", "").split()).casefold() == "open"


def _is_dialog_box(nodes: list[dict[str, Any]], i: int, root_cls: Any) -> bool:
    if i == 0:
        return str(root_cls or "") == DIALOG_CLASS
    n = nodes[i]
    return n.get("role") == "window" and str(n.get("cls") or "") == DIALOG_CLASS


def dialogs(nodes: list[dict[str, Any]], root_cls: Any = "") -> list[dict[str, Any]]:
    """Every file dialog in a window, at any depth. ``nodes``: the window's
    controls in walk order (the window first), each with ``depth``, ``role``,
    ``name``, ``aid`` and, for a window inside it, ``cls`` (its window
    class); ``root_cls``: the window's own class. Each found:
    ``{"at": i, "end": j, "boxes": [indexes], "open": bool}``, the dialog
    box being ``nodes[at]`` and its controls ``nodes[at+1:end]``. Pure."""
    out: list[dict[str, Any]] = []
    for i in range(len(nodes)):
        if not _is_dialog_box(nodes, i, root_cls):
            continue
        depth = _depth(nodes[i])
        end = i + 1
        while end < len(nodes) and _depth(nodes[end]) > depth:
            end += 1
        boxes: list[int] = []
        commit: str | None = None
        for j in range(i + 1, end):
            n = nodes[j]
            if is_name_box(n.get("role"), n.get("aid"), n.get("name")):
                boxes.append(j)
            if commit is None and n.get("role") == "button" and str(n.get("aid") or "") == COMMIT_ID:
                commit = str(n.get("name") or "")
        if boxes:
            out.append({"at": i, "end": end, "boxes": boxes, "open": opens_only(commit)})
    return out


def governing(
    nodes: list[dict[str, Any]], idx: int, root_cls: Any = "", found: "list[dict[str, Any]] | None" = None
) -> dict[str, Any] | None:
    """The file dialog whose rules ``nodes[idx]`` follows: the NEAREST dialog
    box around it (itself included, then the window when it is one), when
    that dialog box is a file dialog; else None. Pure."""
    found = dialogs(nodes, root_cls) if found is None else found
    if not 0 <= idx < len(nodes):
        return None
    depth = _depth(nodes[idx]) + 1
    for j in range(idx, -1, -1):
        d = _depth(nodes[j])
        if d >= depth:
            continue
        depth = d
        if _is_dialog_box(nodes, j, root_cls):
            return next((f for f in found if f["at"] == j), None)
        if d == 0:
            break
    return None


def outside(found: list[dict[str, Any]], idx: int) -> bool:
    """Whether a dialog that writes is open in the window with ``nodes[idx]``
    outside it (a key aimed there would land in the dialog). Pure."""
    return any(not f["open"] and not f["at"] <= idx < f["end"] for f in found)


def step(action: str, *, key: str = "", role: Any = "", aid: Any = "", on_box: bool = False) -> str:
    """What one step on a control INSIDE a file dialog that writes needs:
    :data:`FREE`, :data:`PATH`, :data:`COMMIT` or :data:`REFUSE`. ``on_box``:
    the control is the dialog's file name box. Pure."""
    role = str(role or "")
    aid = str(aid or "")
    if action == "set_value":
        return PATH if on_box else FREE
    if action == "choose":
        return FREE if role == "combo box" and not on_box else REFUSE
    if action == "press":
        if aid == COMMIT_ID:
            return COMMIT
        return FREE if aid == CANCEL_ID else REFUSE
    if action == "key":
        if key == "Space":
            # A space typed in a box; on anything else, a press.
            return FREE if role in TEXT_ROLES else step("press", role=role, aid=aid, on_box=on_box)
        if key == "Enter":
            # Enter on a button presses THAT button; anywhere else it is the
            # dialog's commit.
            if role in BUTTON_ROLES and aid != COMMIT_ID:
                return step("press", role=role, aid=aid, on_box=on_box)
            return COMMIT
        return FREE if key in MOVE_KEYS else REFUSE
    return REFUSE


__all__ = [
    "CANCEL_ID", "COMMIT", "COMMIT_ID", "DIALOG_CLASS", "FREE", "IN_DIALOG", "KEY_OUTSIDE", "NAME_BOX_IDS", "PATH",
    "REFUSE", "dialogs", "governing", "is_name_box", "opens_only", "outside", "step",
]
