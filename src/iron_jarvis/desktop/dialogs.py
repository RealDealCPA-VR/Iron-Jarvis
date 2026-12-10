"""A file dialog (next leaps 35-b): what Jarvis may do in a program's Save,
Save as, Export or Open dialog, decided BY CODE. Every file dialog is
checked as one that WRITES, whatever its buttons read (35-b review round 5:
Windows' own Save dialog relabels Save to "Open" while a folder is selected
in its list, so no word on a button may switch a check off). The cost: a
file outside the chat's folder cannot be picked through a program's Open
dialog either; the refusal says so, and the user opens it themselves.

The daemon (``desktop/acting.py``, on the window as Jarvis last read it) and
the acting child (``desktop_act_worker.py``, on the window as it is when it
acts) ask the same questions here. Pure, and it needs only ``core/pathcase``
(pure too): the child imports it.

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
(:func:`governing`); a dialog box that is not a file dialog but sits inside
one (a question it asks: "Replace the file?", "Save in Documents
instead?") refuses everything (:data:`PROMPT`): its answer can save where
no path was checked (35-b review round 5).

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

WHAT JARVIS DOES IN ONE (Windows' own, in any language, whatever its commit
button reads), :func:`step`:

* types into the file name box only the full path the daemon checked
  (:data:`PATH`);
* commits it (its commit button pressed, id ``1``, which reads Save, Open
  or anything else; Enter in a box; Space or Enter on that button) only
  while the file name box holds exactly that path (:data:`COMMIT`); the
  child checks the box again after it puts the keyboard on the control, just
  before the key;
* types into another box outside the list and the tree (Search, the
  address; a Space there is a typed space), chooses in a drop-down that is
  not the file name box (Save as type), presses Cancel (id ``2``, or Space or
  Enter on it), or presses a key from :data:`MOVE_KEYS` (Tab, Shift+Tab, Esc,
  the arrows, Home, End, Page Up, Page Down), where the key can land in the
  file name box (on it, or aimed at a control around it: :func:`lands`)
  only one from :data:`NAME_BOX_KEYS` (:data:`FREE`);
* nothing else (:data:`REFUSE`): not a file in the list (pressing it, or
  Enter on it, saves over it: focusing a file puts its name in the box), not
  Enter on the list or a folder in the tree, nothing on or INSIDE the list or
  the tree but a key from :data:`MOVE_KEYS` (:func:`in_view`: the box showing
  a file's name in the Details view too, and a file's or a folder's row and
  anything inside it, whatever holds the row), not New folder (it writes
  where the dialog stands), not the file name box's own drop-down (it puts a
  name in the box unchecked), not Space, Up, Down, Page Up or Page Down
  where they can land in the file name box (a space, or a name the box
  remembers, put in it unchecked: 35-b review round 6; aimed at the dialog
  or a pane around the box, round 7), no other button. The full path in the
  file name box is the one way.

WHEN IT CANNOT TELL, IT REFUSES (35-b review round 5). A look or a walk can
stop before it reaches a dialog box's file name box: the daemon's look stops
at ``desktop_worker.MAX_NODES`` controls and at the depth asked; the child's
walk at ``desktop_act_worker.FIND_MAX``; both keep at most ``MAX_NODES``
controls under one control; a control that goes away mid-walk takes the
controls under it; a part of another program on the never list is not read.
Each marks the control whose controls were not all read ``"cut"``. A Windows
dialog box with no file name box found and a cut anywhere inside it is
``"unsure"`` (:func:`dialogs`): every step on a control in it is refused
(:data:`UNSURE`), and a key aimed outside it is refused like one aimed
outside a file dialog. What works, said in :data:`UNSURE` (35-b review
round 6): a look cut by the depth asked reads the dialog whole again at the
default depth or deeper; a smaller depth cuts more. A dialog box with more
controls than one look holds (a long list of fonts) is refused at every
depth, whatever it is: the user acts there.

A window inside the one read whose CLASS could not be read (the acting
child: a control whose role could not be read, too) may be a Windows dialog
box or not: it is ``"unsure"`` whatever it holds (35-b review round 7).

A key aimed at a control OUTSIDE every such dialog while one is open in the
window is refused too (:func:`outside`): the dialog holds the keyboard, so
the key would land in it.

A KEY IS JUDGED WHERE IT CAN LAND (35-b review round 7). Windows sends a key
to whatever holds the keyboard, and the acting child sends one only while
that is the control named or one :func:`lands` names inside it (a key that
moves: up to :data:`FOCUS_UP` levels in, so Down aimed at the dialog lands in
its file name box; Enter and Space: only the control itself, or the box of a
drop-down or spinner named). :func:`verdict` judges the key on EVERY one of
those controls, each under the dialog whose rules it follows, and refuses it
if any refuses it; the child also refuses a key whose keyboard is, when the
key goes, on a control its walk did not judge that is or sits in a window or
a box (``desktop_act_worker.landed``).
"""

from __future__ import annotations

import os
from typing import Any

from ..core import pathcase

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
#: A file's or a folder's row: a control inside one is in the view whatever
#: holds the row (35-b review round 5: a view Windows shows as a group).
ROW_ROLES = frozenset({"list item", "tree item", "data item"})
#: Keys that only move the focus or the selection (Esc closes the dialog,
#: as Cancel does).
MOVE_KEYS = frozenset({
    "Escape", "Tab", "Shift+Tab", "Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown",
})
#: The keys that move only the cursor or the keyboard in a file name box, the
#: only keys pressed there besides Enter (the commit). Space types a space
#: into the path, and Up, Down, Page Up and Page Down pick a name the box
#: remembers, as its own drop-down does (35-b review round 6).
NAME_BOX_KEYS = frozenset({"Escape", "Tab", "Shift+Tab", "Left", "Right", "Home", "End"})
#: Where a key aimed at a control can land (:func:`lands`; the acting child's
#: ``has_focus`` reads these, so the two never differ): a key that moves, on
#: any control up to FOCUS_UP levels inside the control named (a list gives
#: the keyboard to its item, a dialog to its file name box); Enter and Space,
#: which press or submit what holds the keyboard, only on the control named
#: itself or on the edit of a drop-down or spinner named, at most BOX_UP
#: levels inside it.
FOCUS_UP = 4
BOX_UP = 2
ACTING_KEYS = frozenset({"Enter", "Space"})
BOX_HOLDERS = frozenset({"combo box", "spinner"})

#: What a step in a file dialog needs (:func:`step`).
FREE = ""
PATH = "path"
COMMIT = "commit"
REFUSE = "refuse"

IN_DIALOG = (
    "In a Save, Export or Open dialog Jarvis only types the FULL path into the file name box and then "
    "presses Save or Open (or Enter in a box) while the box holds it, presses Cancel, chooses in a list "
    "like Save as type, types into another box like Search (a Space too), and presses a key that moves "
    "(Tab, Shift+Tab, Esc, the arrows, Home, End, Page Up, Page Down; where the key can land in the file "
    "name box, as when it is aimed at the dialog around it, only Tab, Shift+Tab, Esc, Left, Right, Home and "
    "End). Nothing was done."
)
IN_OWN_DIALOG = (
    "Jarvis treats this as a Save dialog the program draws itself (a file name box outside Windows' own "
    "Save dialog), so Iron Jarvis cannot check what its buttons and lists do with the file. In it Jarvis "
    "only types the FULL path into the file name box (checked first); press Save, Cancel or anything else "
    "there yourself. Nothing was done."
)
UNSURE = (
    "Jarvis could not read all of this dialog box, so it cannot tell whether it is a Save or Open dialog, "
    "and it does not act in one it cannot check. Read the window again (desktop_look) at the default depth "
    "or deeper so its file name box is read; if it has more controls than one look holds, do this step "
    "yourself. Nothing was done."
)
#: The acting child, reading the window whole, finds no file dialog around a
#: control the daemon judged inside one (35-b review round 6).
DIALOG_CHANGED = (
    "The dialog changed since Jarvis read it: this control is no longer in a Save or Open dialog. Read the "
    "window again (desktop_look). Nothing was done."
)
PROMPT = (
    "This is a question a Save or Open dialog asks (like \"Replace the file?\"), and Jarvis does not answer "
    "it: its answer can save where Iron Jarvis did not check. Answer it yourself. Nothing was done."
)
KEY_OUTSIDE = (
    "A Save or Open dialog is open in this window, and a key would land in it. Finish it first (type the "
    "full path into its file name box, then press Save or Open) or press Cancel. Nothing was pressed."
)
#: The same refusal when no file dialog is known to be open, only a part of
#: the window Jarvis could not read that may be one (``unsure``: a window
#: whose class or a control whose role could not be read, a dialog box read
#: only in part; 35-b review round 8).
KEY_UNREAD = (
    "Jarvis could not read part of this window (it may be a Save or Open dialog), so it does not press a key "
    "that could land there. Read the window again (desktop_look); if that part is still not read, do this "
    "step yourself. Nothing was pressed."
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


def _is_dialog_box(nodes: list[dict[str, Any]], i: int, root_cls: Any) -> bool:
    """Whether ``nodes[i]`` is, or may be, a Windows dialog box (``#32770``;
    ``may_be_dialog``: a window whose class could not be read)."""
    if i == 0:
        return str(root_cls or "") == DIALOG_CLASS
    n = nodes[i]
    if n.get("may_be_dialog"):
        return True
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
    class), and ``cut`` on a control whose controls were not all read;
    ``root_cls``: the window's own class. Each found:
    ``{"at": i, "end": j, "boxes": [indexes], "native": bool}``, the dialog
    being ``nodes[at]`` and its controls ``nodes[at+1:end]``: a Windows
    dialog box holding a file name box (``native``); a Windows dialog box
    with no file name box found but a cut inside it, or a window whose class
    could not be read (``may_be_dialog``), whatever it holds
    (``"unsure": True``, no boxes: it may hold one that was not read, or be
    one); or the window nearest around
    a file name box that sits in no Windows dialog box (a dialog the program
    draws itself). No word on any button decides any of it. In walk order.
    Pure."""
    out: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []  # every Windows dialog box
    for i in range(len(nodes)):
        if not _is_dialog_box(nodes, i, root_cls):
            continue
        end = _end(nodes, i)
        spans.append((i, end))
        boxes = [j for j in range(i + 1, end) if is_name_box(nodes, j, True)]
        if i > 0 and nodes[i].get("may_be_dialog"):
            # A window whose class could not be read: a Windows dialog box or
            # a program's own, it cannot tell (35-b review round 7). The safe
            # side, whatever it holds.
            out.append({"at": i, "end": end, "boxes": [], "native": True, "unsure": True})
        elif boxes:
            out.append({"at": i, "end": end, "boxes": boxes, "native": True})
        elif any(nodes[j].get("cut") for j in range(i, end)):
            # Its file name box may lie past the cut: the safe side.
            out.append({"at": i, "end": end, "boxes": [], "native": True, "unsure": True})
    own: dict[int, list[int]] = {}
    for j in range(1, len(nodes)):
        if any(a <= j < e for a, e in spans):
            continue  # Windows' own dialog box: its rules above
        if not is_name_box(nodes, j, False):
            continue
        own.setdefault(_nearest_window(nodes, j), []).append(j)
    for at, boxes in own.items():
        out.append({"at": at, "end": _end(nodes, at), "boxes": boxes, "native": False})
    out.sort(key=lambda f: f["at"])
    return out


def governing(
    nodes: list[dict[str, Any]], idx: int, root_cls: Any = "", found: "list[dict[str, Any]] | None" = None
) -> dict[str, Any] | None:
    """The file dialog whose rules ``nodes[idx]`` follows: the NEAREST dialog
    around it (itself included, then the window read) that is a Windows
    dialog box or a file dialog the program draws itself, when that one is a
    file dialog (found by :func:`dialogs`, ``unsure`` ones included). A
    dialog box that is not one but sits INSIDE one (a question the file
    dialog asks: "Replace the file?", "Save in Documents instead?") gives
    the file dialog around it with ``"prompt": True``: every step there is
    refused (:data:`PROMPT`, 35-b review round 5; its answer can write where
    no path was checked). Else None. Pure."""
    found = dialogs(nodes, root_cls) if found is None else found
    if not 0 <= idx < len(nodes):
        return None
    by_at = {f["at"]: f for f in found}
    own = {f["at"] for f in found if not f.get("native", True)}
    depth = _depth(nodes[idx]) + 1
    inner = False  # a dialog box around it that is not a file dialog
    for j in range(idx, -1, -1):
        d = _depth(nodes[j])
        if d >= depth:
            continue
        depth = d
        if _is_dialog_box(nodes, j, root_cls) or j in own:
            f = by_at.get(j)
            if f is not None:
                return {**f, "prompt": True} if inner else f
            inner = True
        if d == 0:
            break
    return None


def in_view(nodes: list[dict[str, Any]], idx: int, gov: dict[str, Any]) -> bool:
    """Whether ``nodes[idx]`` is, or sits inside, a list, tree or grid of the
    file dialog ``gov``, or a file's or a folder's row (:data:`VIEW_ROLES`,
    :data:`ROW_ROLES`: the control itself, then those between it and the
    dialog; 35-b review round 6: a row held by a group is in the view
    itself). Pure."""
    if not 0 <= idx < len(nodes):
        return False
    if nodes[idx].get("role") in VIEW_ROLES or nodes[idx].get("role") in ROW_ROLES:
        return True
    at = int(gov.get("at") or 0)
    depth = _depth(nodes[idx])
    for k in range(idx - 1, at, -1):
        d = _depth(nodes[k])
        if d >= depth:
            continue
        if nodes[k].get("role") in VIEW_ROLES or nodes[k].get("role") in ROW_ROLES:
            return True
        depth = d
    return False


def outside(found: list[dict[str, Any]], idx: int) -> bool:
    """Whether a file dialog (or a dialog box that may be one, ``unsure``) is
    open in the window with ``nodes[idx]`` outside it (a key aimed there
    would land in the dialog). Pure."""
    return any(not f["at"] <= idx < f["end"] for f in found)


def outside_words(found: list[dict[str, Any]], idx: int) -> str:
    """The words for a key refused by :func:`outside`: :data:`KEY_OUTSIDE`
    when a file dialog found whole is open with ``nodes[idx]`` outside it;
    :data:`KEY_UNREAD` when every one it is outside of is only ``unsure`` (a
    part Jarvis could not read, which may or may not be a dialog: never
    said to be one); "" when it is outside none. Pure."""
    around = [f for f in found if not f["at"] <= idx < f["end"]]
    if not around:
        return ""
    return KEY_UNREAD if all(f.get("unsure") for f in around) else KEY_OUTSIDE


def unquote(text: Any) -> str:
    """What a file name box's text names, as the path check and the acting
    child read it: without the white space at its two ends and ONE pair of
    double quotes around it (a dialog reads ``"C:\\x.pdf"`` as that one
    file). Nothing inside is changed: any other double quote stays, and
    ``acting.check_save_path`` refuses it (a dialog reads quotes inside as a
    list of several files). Pure."""
    s = str(text or "").strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        s = s[1:-1]
    return s


def box_key(text: Any) -> str:
    """A file name box's text as a commit compares it with the path that was
    checked (35-b review round 9): the ONE comparison the daemon
    (``acting.check_save_path`` at a commit) and the acting child (its
    ``recheck`` before the commit) both make. :func:`unquote`, then the
    folding that names no other place: a forward slash read as a backslash,
    ``.`` and ``..`` folded as written (as Windows folds them before it opens
    anything), and the letter case as the disk compares names
    (``core.pathcase.fold``: Windows' own lower case, one letter for one
    letter, so the sharp s (U+00DF) is not ``ss``, the ligature U+FB01 is
    not ``fi``, the Kelvin sign (U+212A) is not ``k``, 35-b review round 10;
    and only below U+10000, where the disk's upcase table reaches, so the
    40 Deseret pairs ``os.path.normcase`` merges stay two names, H-15; off
    Windows, where only the tests run, no case is folded). Nothing else:
    a dot or a space at a name's end, a short 8.3 name and a link are NOT
    folded, so a box holding one is not the checked path. "" for no text.
    Pure."""
    s = unquote(text)
    return pathcase.fold(os.path.normpath(s)) if s else ""


def step(
    action: str, *, key: str = "", role: Any = "", aid: Any = "", on_box: bool = False, native: bool = True,
    view: bool = False,
) -> str:
    """What one step on a control INSIDE a file dialog needs:
    :data:`FREE`, :data:`PATH`, :data:`COMMIT` or :data:`REFUSE`. ``on_box``:
    the control is the dialog's file name box. ``native``: Windows' own
    dialog box; in one the program draws itself only typing the checked path
    into the name box is done, everything else is refused (its words:
    :data:`IN_OWN_DIALOG`). ``view``: the control is or sits inside the
    dialog's list or tree (:func:`in_view`): only a key that moves. Pure."""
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
        if on_box:
            # The file name box takes only the checked path: a key that
            # moves the cursor or the keyboard, nothing that puts text in it
            # (35-b review round 6).
            return FREE if key in NAME_BOX_KEYS else REFUSE
        if key == "Space":
            # A space typed in another box; on anything else, a press.
            return FREE if role in TEXT_ROLES else step("press", role=role, aid=aid)
        return FREE if key in MOVE_KEYS else REFUSE
    return REFUSE


def lands(nodes: list[dict[str, Any]], idx: int, key: str) -> list[int]:
    """Every control a key aimed at ``nodes[idx]`` can land on, ``idx``
    first: a key that moves, every control up to :data:`FOCUS_UP` levels
    inside it; Enter and Space, only on it, or (named on a drop-down or a
    spinner) on an edit at most :data:`BOX_UP` levels inside it. The acting
    child's ``has_focus`` sends a key to no other. Pure."""
    if not 0 <= idx < len(nodes):
        return []
    out = [idx]
    if key in ACTING_KEYS:
        if nodes[idx].get("role") not in BOX_HOLDERS:
            return out
        reach, only = BOX_UP, "edit"
    else:
        reach, only = FOCUS_UP, ""
    base = _depth(nodes[idx])
    for j in range(idx + 1, _end(nodes, idx)):
        if _depth(nodes[j]) - base <= reach and (not only or nodes[j].get("role") == only):
            out.append(j)
    return out


def _one(nodes: list[dict[str, Any]], idx: int, gov: dict[str, Any], action: str, key: str, aid: Any) -> str:
    """What one step on ``nodes[idx]`` itself needs in ``gov``."""
    if gov.get("unsure") or gov.get("prompt"):
        return REFUSE
    return step(action, key=key, role=nodes[idx].get("role"), aid=aid, on_box=idx in gov["boxes"],
                native=gov.get("native", True), view=in_view(nodes, idx, gov))


def verdict(
    nodes: list[dict[str, Any]], idx: int, gov: dict[str, Any], action: str, *, key: str = "", aid: Any = "",
    root_cls: Any = "", found: "list[dict[str, Any]] | None" = None,
) -> tuple[str, dict[str, Any]]:
    """What one step on ``nodes[idx]`` needs in the file dialog ``gov``
    (:func:`governing`), and the file dialog whose words a refusal says
    (:func:`refusal`): the one call the daemon and the child both make. In a
    dialog box Jarvis could not read to its file name box (``unsure``) and
    in a question the file dialog asks (``prompt``), everything is refused;
    else :func:`step`. A KEY is judged on every control it can land on
    (:func:`lands`), each under the file dialog whose rules it follows: it
    is refused if any of them refuses it (35-b review round 7: Down aimed at
    the dialog lands in its file name box). A key that can land on a control
    where it is a commit is one where it is named too (Enter: in a box, and
    on a drop-down whose box it lands in), so the commit check runs.
    ``root_cls`` and ``found``: as for :func:`governing`. Pure."""
    rule = _one(nodes, idx, gov, action, key, aid)
    if action != "key" or rule == REFUSE:
        return rule, gov
    found = dialogs(nodes, root_cls) if found is None else found
    for j in lands(nodes, idx, key)[1:]:
        where = governing(nodes, j, root_cls, found)
        if where is None:
            return REFUSE, gov  # inside a file dialog, so never: the safe side
        if _one(nodes, j, where, "key", key, nodes[j].get("aid")) == REFUSE:
            return REFUSE, where
    return rule, gov


def judge(
    nodes: list[dict[str, Any]], idx: int, gov: dict[str, Any], action: str, *, key: str = "", aid: Any = "",
    root_cls: Any = "", found: "list[dict[str, Any]] | None" = None,
) -> str:
    """:func:`verdict`'s rule alone. Pure."""
    return verdict(nodes, idx, gov, action, key=key, aid=aid, root_cls=root_cls, found=found)[0]


def refusal(gov: dict[str, Any]) -> str:
    """The words for a step refused in the file dialog ``gov``."""
    if gov.get("prompt"):
        return PROMPT
    if gov.get("unsure"):
        return UNSURE
    return IN_DIALOG if gov.get("native", True) else IN_OWN_DIALOG


__all__ = [
    "ACTING_KEYS", "BOX_HOLDERS", "BOX_UP", "CANCEL_ID", "COMMIT", "COMMIT_ID", "DIALOG_CHANGED", "DIALOG_CLASS",
    "FOCUS_UP", "FREE", "IN_DIALOG", "IN_OWN_DIALOG",
    "KEY_OUTSIDE", "KEY_UNREAD", "NAME_BOX_KEYS", "NAME_BOX_ROLES", "NAME_EDIT_ID", "NAME_HOST_IDS",
    "NAME_HOST_WORDS", "PATH", "PROMPT", "REFUSE",
    "ROW_ROLES", "UNSURE", "VIEW_ROLES", "dialogs", "governing", "in_view", "is_name_box", "judge", "lands", "outside",
    "outside_words", "refusal", "step", "unquote", "verdict", "box_key",
]
