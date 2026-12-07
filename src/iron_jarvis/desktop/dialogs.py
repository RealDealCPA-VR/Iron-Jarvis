"""A file dialog that WRITES (next leaps 35-b): what Jarvis may do in a
program's Save, Save as or Export dialog, decided BY CODE.

The daemon (``desktop/acting.py``, on the window as Jarvis last read it) and
the acting child (``desktop_act_worker.py``, on the window as it is when it
acts) ask the same questions here. Pure and dependency-free: the child
imports it.

WHERE A FILE DIALOG IS. A Windows dialog box (window class ``#32770``) that
holds a file name box (:func:`is_name_box`: a box named "File name", or by
Windows' own ids, the file name drop-down and the edit INSIDE it; ``1001``
alone is the id of every drop-down's edit and of many a program's own box,
so never one by itself). It can be the window Jarvis read, or sit ANYWHERE in
it: a program's Save dialog is OWNED by the program's window, so Windows
does not list it as a window of its own (``desktop_worker.op_windows`` skips
owned windows, and stays so) and a look at the program's window shows it
inside. Every dialog box in the window is found, at any depth
(:func:`dialogs`), and a control follows the NEAREST dialog box around it
(:func:`governing`): a "Replace the file?" prompt inside a Save dialog is a
prompt of its own (the risk door asks there), not the Save dialog.

A SAVE DIALOG A PROGRAM DRAWS ITSELF (35-b review round 3). Some programs
(many Java, GTK and Qt ones) draw their own Save dialog instead of Windows'
one, in a window of another class. A file name box OUTSIDE every Windows
dialog box (there by its name, or Windows' word ``FileNameControlHost``,
never by a number: 35-b review round 4) makes the window nearest around it
(the one read, or one inside
it) a file dialog of the program's own (``"native": False``). Its buttons
carry no ids Iron Jarvis can trust (which one saves, which one cancels, what
its lists do with the name), so in it Jarvis only types a checked full path
into the file name box and leaves everything else, Save included, to the
user (:func:`step`). An Open dialog a program draws itself cannot be told
from a Save one: it is checked the same way, the safe side.

WHAT JARVIS DOES IN ONE THAT WRITES (its commit button does not read exactly
"Open": Save, Export, Save as, one in another language, all the safe side),
:func:`step`:

* types into the file name box only the full path the daemon checked
  (:data:`PATH`);
* commits it (Save pressed, Enter in a box, Space or Enter on Save) only
  while the file name box holds exactly that path (:data:`COMMIT`); the
  child checks the box again after it puts the keyboard on the control, just
  before the key;
* types into another box, chooses in a drop-down that is not the file name
  box (Save as type), presses Cancel, or a key that only moves (:data:`FREE`);
* nothing else (:data:`REFUSE`): not a file in the list (pressing it, or
  Enter on it, saves over it: focusing a file puts its name in the box), not
  Enter on the list or a folder in the tree, nothing INSIDE the list or the
  tree but a key that moves (:func:`in_view`: the box showing a file's name
  in the Details view too), not New folder (it writes where the dialog
  stands), not the file name box's own drop-down (it puts a name in the box
  unchecked). The full path in the file name box is the one way.

A key aimed at a control OUTSIDE every such dialog while one is open in the
window is refused too (:func:`outside`): the dialog holds the keyboard, so
the key would land in it.
"""

from __future__ import annotations

from typing import Any

#: The window class of a Windows dialog box.
DIALOG_CLASS = "#32770"
#: The ids Windows gives a file dialog's name drop-down (``1148`` in the older
#: Save dialog, ``FileNameControlHost`` in today's), the edit INSIDE that
#: drop-down (``1001``), its commit button and its Cancel button. ``1001`` is
#: the id Windows gives the edit of EVERY drop-down, and a program numbers its
#: own controls from 1000, so it counts only inside the file name drop-down;
#: a number counts only inside a Windows dialog box (35-b review round 4).
NAME_HOST_IDS = frozenset({"1148", "FileNameControlHost"})
#: The one id that is a file name drop-down's outside a Windows dialog box
#: (a word, not a number a program's own form could give a control).
NAME_HOST_WORDS = frozenset({"FileNameControlHost"})
NAME_EDIT_ID = "1001"
COMMIT_ID = "1"
CANCEL_ID = "2"
#: Roles text is typed into (a Space there is a typed space).
TEXT_ROLES = frozenset({"edit", "document", "combo box", "spinner"})
#: The roles a file name box has (the edit, and the drop-down holding it).
NAME_BOX_ROLES = frozenset({"edit", "combo box"})
#: Roles a Space or Enter on presses.
BUTTON_ROLES = frozenset({"button", "split button"})
#: Where a file dialog shows files and folders (its list, its tree, a grid):
#: a control INSIDE one (a file, the box showing a file's name in the
#: Details view, a folder) takes only a key that moves (35-b review round 4).
VIEW_ROLES = frozenset({"list", "tree", "data grid", "table"})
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
IN_OWN_DIALOG = (
    "Jarvis treats this as a Save dialog the program draws itself (a file name box outside Windows' own "
    "Save dialog), so Iron Jarvis cannot check what its buttons and lists do with the file. In it Jarvis "
    "only types the FULL path into the file name box (checked first); press Save, Cancel or anything else "
    "there yourself. Nothing was done."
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


def _parent(nodes: list[dict[str, Any]], j: int) -> int:
    """The control ``nodes[j]`` sits in (walk order), or -1."""
    depth = _depth(nodes[j])
    for k in range(j - 1, -1, -1):
        if _depth(nodes[k]) < depth:
            return k
    return -1


def is_name_box(nodes: list[dict[str, Any]], j: int, native: bool = True) -> bool:
    """Whether ``nodes[j]`` is a file dialog's name box (the edit or the
    drop-down that holds it): named "File name", or Windows' file name
    drop-down by its id, or the edit with id ``1001`` INSIDE such a
    drop-down. ``native``: the control sits in a Windows dialog box; outside
    one, only a name or :data:`NAME_HOST_WORDS` counts, never a number. Pure."""
    n = nodes[j]
    role = str(n.get("role") or "")
    if role not in NAME_BOX_ROLES:
        return False
    if str(n.get("name") or "").casefold().startswith("file name"):
        return True
    aid = str(n.get("aid") or "")
    hosts = NAME_HOST_IDS if native else NAME_HOST_WORDS
    if aid in hosts:
        return True
    if role != "edit" or aid != NAME_EDIT_ID:
        return False
    p = _parent(nodes, j)
    return p >= 0 and nodes[p].get("role") == "combo box" and is_name_box(nodes, p, native)


def opens_only(commit_name: Any) -> bool:
    """Whether a commit button reads exactly "Open" (a dialog that only
    opens). Every other word is a dialog that writes: the safe side."""
    return " ".join(str(commit_name or "").replace("&", "").split()).casefold() == "open"


def _is_dialog_box(nodes: list[dict[str, Any]], i: int, root_cls: Any) -> bool:
    """Whether ``nodes[i]`` is a Windows dialog box (``#32770``)."""
    if i == 0:
        return str(root_cls or "") == DIALOG_CLASS
    n = nodes[i]
    return n.get("role") == "window" and str(n.get("cls") or "") == DIALOG_CLASS


def _end(nodes: list[dict[str, Any]], i: int) -> int:
    """Where the controls inside ``nodes[i]`` end (walk order)."""
    depth = _depth(nodes[i])
    end = i + 1
    while end < len(nodes) and _depth(nodes[end]) > depth:
        end += 1
    return end


def _nearest_window(nodes: list[dict[str, Any]], j: int) -> int:
    """The nearest window around ``nodes[j]``: one inside the window read
    (role window), else the window read itself (0)."""
    depth = _depth(nodes[j])
    for k in range(j - 1, 0, -1):
        d = _depth(nodes[k])
        if d >= depth:
            continue
        if nodes[k].get("role") == "window":
            return k
        depth = d
        if d <= 0:
            break
    return 0


def dialogs(nodes: list[dict[str, Any]], root_cls: Any = "") -> list[dict[str, Any]]:
    """Every file dialog in a window, at any depth. ``nodes``: the window's
    controls in walk order (the window first), each with ``depth``, ``role``,
    ``name``, ``aid`` and, for a window inside it, ``cls`` (its window
    class); ``root_cls``: the window's own class. Each found:
    ``{"at": i, "end": j, "boxes": [indexes], "open": bool, "native": bool}``,
    the dialog being ``nodes[at]`` and its controls ``nodes[at+1:end]``:
    a Windows dialog box holding a file name box (``native``), or the window
    nearest around a file name box that sits in no Windows dialog box (a
    dialog the program draws itself: never ``open``). In walk order. Pure."""
    out: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []  # every Windows dialog box
    for i in range(len(nodes)):
        if not _is_dialog_box(nodes, i, root_cls):
            continue
        end = _end(nodes, i)
        spans.append((i, end))
        boxes: list[int] = []
        commit: str | None = None
        for j in range(i + 1, end):
            n = nodes[j]
            if is_name_box(nodes, j, True):
                boxes.append(j)
            if commit is None and n.get("role") == "button" and str(n.get("aid") or "") == COMMIT_ID:
                commit = str(n.get("name") or "")
        if boxes:
            out.append({"at": i, "end": end, "boxes": boxes, "open": opens_only(commit), "native": True})
    own: dict[int, list[int]] = {}
    for j in range(1, len(nodes)):
        if any(a <= j < e for a, e in spans):
            continue  # Windows' own dialog box: its rules above
        if not is_name_box(nodes, j, False):
            continue
        own.setdefault(_nearest_window(nodes, j), []).append(j)
    for at, boxes in own.items():
        out.append({"at": at, "end": _end(nodes, at), "boxes": boxes, "open": False, "native": False})
    out.sort(key=lambda f: f["at"])
    return out


def governing(
    nodes: list[dict[str, Any]], idx: int, root_cls: Any = "", found: "list[dict[str, Any]] | None" = None
) -> dict[str, Any] | None:
    """The file dialog whose rules ``nodes[idx]`` follows: the NEAREST dialog
    around it (itself included, then the window read) that is a Windows
    dialog box or a file dialog the program draws itself, when that one is a
    file dialog; else None. Pure."""
    found = dialogs(nodes, root_cls) if found is None else found
    if not 0 <= idx < len(nodes):
        return None
    own = {f["at"] for f in found if not f.get("native", True)}
    depth = _depth(nodes[idx]) + 1
    for j in range(idx, -1, -1):
        d = _depth(nodes[j])
        if d >= depth:
            continue
        depth = d
        if _is_dialog_box(nodes, j, root_cls) or j in own:
            return next((f for f in found if f["at"] == j), None)
        if d == 0:
            break
    return None


def in_view(nodes: list[dict[str, Any]], idx: int, gov: dict[str, Any]) -> bool:
    """Whether ``nodes[idx]`` sits inside a list, tree or grid of the file
    dialog ``gov`` (:data:`VIEW_ROLES`, between it and the dialog). Pure."""
    at = int(gov.get("at") or 0)
    depth = _depth(nodes[idx]) if 0 <= idx < len(nodes) else 0
    for k in range(idx - 1, at, -1):
        d = _depth(nodes[k])
        if d >= depth:
            continue
        if nodes[k].get("role") in VIEW_ROLES:
            return True
        depth = d
    return False


def outside(found: list[dict[str, Any]], idx: int) -> bool:
    """Whether a dialog that writes is open in the window with ``nodes[idx]``
    outside it (a key aimed there would land in the dialog). Pure."""
    return any(not f["open"] and not f["at"] <= idx < f["end"] for f in found)


def step(
    action: str, *, key: str = "", role: Any = "", aid: Any = "", on_box: bool = False, native: bool = True,
    view: bool = False,
) -> str:
    """What one step on a control INSIDE a file dialog that writes needs:
    :data:`FREE`, :data:`PATH`, :data:`COMMIT` or :data:`REFUSE`. ``on_box``:
    the control is the dialog's file name box. ``native``: Windows' own
    dialog box; in one the program draws itself only typing the checked path
    into the name box is done, everything else is refused (its words:
    :data:`IN_OWN_DIALOG`). ``view``: the control sits inside the dialog's
    list or tree (:func:`in_view`): only a key that moves. Pure."""
    role = str(role or "")
    aid = str(aid or "")
    if not native:
        return PATH if action == "set_value" and on_box else REFUSE
    if view and not on_box:
        return FREE if action == "key" and key in MOVE_KEYS else REFUSE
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
            # Enter in a box is the dialog's commit (it presses Save); on a
            # button it presses THAT button; on anything else (a file in the
            # list, the list, a folder in the tree) it acts on what it names:
            # focusing a file puts its name in the box and Enter saves over
            # it (35-b review round 4). Refused.
            if role in TEXT_ROLES:
                return COMMIT
            if role in BUTTON_ROLES:
                return step("press", role=role, aid=aid, on_box=on_box)
            return REFUSE
        return FREE if key in MOVE_KEYS else REFUSE
    return REFUSE


def refusal(gov: dict[str, Any]) -> str:
    """The words for a step refused in the file dialog ``gov``."""
    return IN_DIALOG if gov.get("native", True) else IN_OWN_DIALOG


__all__ = [
    "CANCEL_ID", "COMMIT", "COMMIT_ID", "DIALOG_CLASS", "FREE", "IN_DIALOG", "IN_OWN_DIALOG", "KEY_OUTSIDE",
    "NAME_BOX_ROLES", "NAME_EDIT_ID", "NAME_HOST_IDS", "NAME_HOST_WORDS", "PATH", "REFUSE", "VIEW_ROLES",
    "dialogs", "governing", "in_view", "is_name_box", "opens_only", "outside", "refusal", "step",
]
