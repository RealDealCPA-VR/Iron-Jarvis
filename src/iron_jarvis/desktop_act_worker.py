"""The desktop ACTING child (next leaps 35-b): acts in ONE control of another
program's window on this PC, through the program's own control actions.

``desktop/client.act`` starts this module as a short-lived process
(``ironjarvis.exe desktop-act-worker``) through ``core/procs``, hands it ONE
JSON request on stdin, reads ONE JSON answer from stdout, and kills it (tree
and all) at its deadline or on Stop. The READING child
(``desktop_worker.py``) stays one that can only read; this one reuses its
checks and its picture.

``{"op": "act", "action": press|set_value|choose|key, window, pid, path,
never, own_pids, element: {id, name, role}, value?, option?, key?,
dialog?: {checked}}``:

1. The window is checked again (``desktop_worker._checked``: the same
   program, not on the never list), and the control is found by the id the
   look gave it, with the same name and role (else "changed": read again).
   A control drawn by another process on the never list is refused.
2. A FILE DIALOG (a Windows dialog box with a file name box, whatever its
   buttons read: Save, Open, another language; the window itself or one
   ANYWHERE in it, found again here on the window as it is: a program's Save
   dialog is owned by its window and sits inside it; ``desktop/dialogs.py``
   decides, the daemon's same rules): typing into its name box types only
   the path the daemon checked (``dialog.checked``), and its commit (Save
   pressed, Enter in a box, Space or Enter on Save) happens only while the
   box holds exactly that path (for a key, checked again after the keyboard
   is put on the control, just before the key: :func:`_key`'s ``recheck``),
   else ``check_path`` with what the box would hold and nothing is done;
   anything but that, Cancel, a drop-down like Save as type, another box and
   a key that moves is refused (``in_dialog``: Enter on a file, the list or
   the tree, anything on or inside the list or the tree but a key that
   moves, and Space, Up, Down, Page Up or Page Down where they can land in
   the file name box, too: a key is judged on every control it can land on,
   ``dialogs.verdict``); and a key aimed
   outside it while it is open is refused (``dialog_open``). In a Save
   dialog the program draws itself (a file name box in no Windows dialog
   box), only the checked path is typed into the name box; all else there
   is refused (``in_dialog``). WHEN IT CANNOT TELL, IT REFUSES
   (``in_dialog``): a Windows dialog box whose walk here was cut
   (:func:`_walk`'s ``cut``: :data:`FIND_MAX` reached, more controls under
   one than are walked, a control that went away) before a file name box
   was found in it (:data:`dialogs.UNSURE`), a control inside the window
   whose role, or whose class as a window, cannot be read (it may be a
   dialog box: ``may_be_dialog``), and a control the daemon judged
   inside a file dialog (``dialog`` in the request) that this walk finds in
   none (:data:`dialogs.DIALOG_CHANGED`: the dialog changed since the look).
3. The action: press = Invoke, else Toggle, else Select, else Expand or
   Collapse (never a click at a screen position); set_value = the Value
   pattern (never a private field); choose = the item by its exact name
   (expanding a drop-down first); key = one key from :data:`VK`, sent only
   after :data:`IDLE_S` seconds without the user's own input, to the control
   it focused, only while that program's window is in front and the keyboard
   is on that control (Enter and Space: on it, or on the box of the drop-down
   it is; a key that moves: on it or inside it; :func:`has_focus`), and only
   while that is a control the key was judged on, or an unread one that is
   no window or box (:func:`landed`).
4. The action runs in a thread of its own: a program that opens a dialog
   from a press can keep the call waiting until the dialog closes, so after
   :data:`ACT_WAIT_S` the child answers ``busy`` (the action was sent) rather
   than wait. An action that had not started by then never starts.
5. A picture of the window after it (``PrintWindow``), and the answer.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any, Callable

from iron_jarvis import desktop_worker as W
from iron_jarvis.desktop import dialogs as D

#: How long the child waits for the program to take the action.
ACT_WAIT_S = 3.0
#: The pause before the picture after an action.
SETTLE_S = 0.7
#: The user's own input must have paused this long before a key is sent,
#: and the child waits at most this long for that.
IDLE_S = 2.0
IDLE_WAIT_S = 20.0
#: The most controls searched for the one named.
FIND_MAX = 2000
#: Virtual-key codes of the keys ``desktop_key`` sends.
VK: dict[str, int] = {
    "Enter": 0x0D, "Escape": 0x1B, "Tab": 0x09, "Up": 0x26, "Down": 0x28, "Left": 0x25,
    "Right": 0x27, "Home": 0x24, "End": 0x23, "PageUp": 0x21, "PageDown": 0x22, "Space": 0x20,
}
VK_SHIFT = 0x10
#: Roles an item is chosen as.
ITEM_ROLES = frozenset({"list item", "menu item", "tab item", "tree item", "data item", "radio button"})

CHANGED = (
    "That control is not in the window any more (it changed since Jarvis read it). Read the window "
    "again (desktop_look). Nothing was done."
)
NOT_AVAILABLE = "That control is not available right now (the program greys it out). Nothing was done."
NO_PRESS = "That control cannot be pressed through the program's own controls, so nothing was done."
NO_VALUE = "That box does not take text through the program's own controls (or is read-only), so nothing was typed."
PRIVATE = "Jarvis never types into password fields or other private fields. Nothing was typed."
NO_ITEM = "There is no item named \"{option}\" in that list. Nothing was chosen."
NO_CHOOSE = "That item cannot be chosen through the program's own controls, so nothing was done."
NOT_FRONT = (
    "Windows did not let that program come to the front, so the key was not pressed (it would have gone "
    "somewhere else). Nothing was pressed."
)
NOT_FOCUS = (
    "Windows did not put the keyboard on that control, so the key was not pressed (it would have gone to "
    "another control). Nothing was pressed."
)
USER_BUSY = (
    "You were typing or moving the mouse, so Jarvis did not press the key (it waits for two seconds of "
    "quiet). Nothing was pressed."
)
SLOW = "The program did not answer in time, so nothing was done."
OTHER_PART = "That control belongs to a program Jarvis never touches. Nothing was done."
CHECK_PATH = "The file name box does not hold the path Iron Jarvis checked. Nothing was done."


def _now() -> float:
    return time.monotonic()


def _sleep(s: float) -> None:
    time.sleep(s)


def idle_ms() -> int:
    """Milliseconds since the user's own last key or mouse input."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not W._user32().GetLastInputInfo(ctypes.byref(info)):
        return 0
    tick = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
    return int((tick - info.dwTime) & 0xFFFFFFFF)


def wait_idle() -> bool:
    """True once the user's own input has paused :data:`IDLE_S` seconds;
    False after :data:`IDLE_WAIT_S` seconds without such a pause."""
    deadline = _now() + IDLE_WAIT_S
    while True:
        if idle_ms() >= IDLE_S * 1000:
            return True
        if _now() >= deadline:
            return False
        _sleep(0.1)


def _root_owner(hwnd: int) -> int:
    try:
        return int(W._user32().GetAncestor(int(hwnd), 3) or 0)  # GA_ROOTOWNER
    except Exception:  # noqa: BLE001
        return 0


def in_front(hwnd: int) -> bool:
    """Whether the window (or a window it owns) is the one in front."""
    try:
        fg = int(W._user32().GetForegroundWindow() or 0)
    except Exception:  # noqa: BLE001
        return False
    if not fg:
        return False
    return fg == int(hwnd) or _root_owner(fg) == (_root_owner(hwnd) or int(hwnd))


#: How many levels above the control holding the keyboard the control named
#: is looked for, for a key that only moves (a list gives the keyboard to its
#: item, an editable drop-down to its own box). Kept in ``desktop/dialogs``,
#: whose ``lands`` judges a key on every control this lets it land on.
FOCUS_UP = D.FOCUS_UP
#: Keys that do what the control holding the keyboard does (press it, submit
#: it): sent only while the keyboard is on the control named itself, or on
#: the box of the drop-down or spinner named (at most :data:`BOX_UP` levels
#: inside it). A key named on a window, a group or a list never presses a
#: button inside it that the risk door did not judge (35-b review round 3).
ACTING_KEYS = D.ACTING_KEYS
BOX_HOLDERS = D.BOX_HOLDERS
BOX_UP = D.BOX_UP
#: What the keyboard may not be on, unjudged, when a key goes (:func:`landed`):
#: a window (a file dialog, or a question it asks), a box (a file name box),
#: or a control whose role cannot be read.
UNJUDGED_REFUSED = frozenset({"", "window"}) | D.NAME_BOX_ROLES
LANDS_UNREAD = (
    "The keyboard is on a control inside this one that Jarvis has not read (the window changed since, or it "
    "holds more controls than Jarvis reads), so the key was not pressed. Read the window again (desktop_look) "
    "and name the control that holds the keyboard. Nothing was pressed."
)


def _role(el: Any) -> str:
    try:
        return W.role_name(el.CurrentControlType)
    except Exception:  # noqa: BLE001
        return ""


def has_focus(el: Any, uia: Any, key: str = "") -> bool:
    """Whether the keyboard is on ``el`` (for Enter and Space, on it or on the
    box of the drop-down or spinner it is; for a key that only moves, on it
    or on a control inside it). A key is judged (the risk door, the Save
    dialog's rules) on the control named, and Windows sends it to whatever
    holds the keyboard: the two must be the same. A read; False when it
    cannot be told (the key is then not sent)."""
    try:
        if bool(el.CurrentHasKeyboardFocus):
            return True
        cur = uia.GetFocusedElement()
        if not cur:
            return False
        if bool(uia.CompareElements(cur, el)):
            return True
        # The same reach as desktop/dialogs.lands, which judged the key on
        # every control it names.
        if key in D.ACTING_KEYS:
            if _role(el) not in D.BOX_HOLDERS or _role(cur) != "edit":
                return False
            up = D.BOX_UP
        else:
            up = D.FOCUS_UP
        walker = uia.ControlViewWalker
        for _ in range(up):
            cur = walker.GetParentElement(cur)
            if not cur:
                return False
            if bool(uia.CompareElements(cur, el)):
                return True
    except Exception:  # noqa: BLE001 — a control that cannot be told: not sent
        return False
    return False


def landed(el: Any, uia: Any, judged: "list[Any]") -> "dict[str, Any] | None":
    """After :func:`has_focus`, just before the key: the refusal when the
    control that holds the keyboard was not judged, else None (35-b review
    round 7). ``judged``: ``el`` and every control ``desktop/dialogs.lands``
    names for this key, as this walk found them; ``dialogs.verdict`` judged
    the key on each before it. When the keyboard is on none of them (the
    window changed after the walk, or the walk stopped before that control),
    the key goes only if neither that control nor one between it and ``el``
    is a window or a box, or one whose role cannot be read
    (:data:`UNJUDGED_REFUSED`): none is then a file dialog, its file name
    box or a question it asks. A read."""
    try:
        cur = uia.GetFocusedElement()
        if not cur:
            return W.refuse("not_focus", NOT_FOCUS)
        for one in judged:
            if bool(uia.CompareElements(cur, one)):
                return None
        walker = uia.ControlViewWalker
        for _ in range(D.FOCUS_UP):
            if _role(cur) in UNJUDGED_REFUSED:
                return W.refuse("not_focus", LANDS_UNREAD)
            cur = walker.GetParentElement(cur)
            if not cur:
                break
            if bool(uia.CompareElements(cur, el)):
                return None
    except Exception:  # noqa: BLE001 — it cannot be told: not sent
        return W.refuse("not_focus", NOT_FOCUS)
    return W.refuse("not_focus", LANDS_UNREAD)


def send_key(name: str) -> None:
    """One key down and up (with Shift for Shift+Tab), by SendInput."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    keys: list[tuple[int, int]] = []
    if name == "Shift+Tab":
        keys = [(VK_SHIFT, 0), (VK["Tab"], 0), (VK["Tab"], 2), (VK_SHIFT, 2)]
    else:
        vk = VK[name]
        keys = [(vk, 0), (vk, 2)]  # KEYEVENTF_KEYUP = 2
    arr = (INPUT * len(keys))()
    for i, (vk, flags) in enumerate(keys):
        arr[i].type = 1  # INPUT_KEYBOARD
        arr[i].u.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
    W._user32().SendInput(len(keys), arr, ctypes.sizeof(INPUT))


# ------------------------------------------------------------------- finding --


def _aid(el: Any) -> str:
    try:
        return str(el.CurrentAutomationId or "")
    except Exception:  # noqa: BLE001
        return ""


def _walk(
    uia: Any, root: Any, limit: int = FIND_MAX, cut: "set[int] | None" = None
) -> "list[tuple[Any, int]]":
    """The window's controls, depth first, each with its depth (the window
    0), at most ``limit``. ``cut``, when given, gets the index of each
    control whose controls were not all walked: the walk stopped at
    ``limit`` before them, it has more than ``desktop_worker.MAX_NODES``, or
    reading them failed (a control that went away). ``desktop/dialogs``
    refuses in a dialog box cut before its file name box (35-b review round
    5)."""
    walker = uia.ControlViewWalker
    out: list[tuple[Any, int]] = []
    stack: list[tuple[Any, int, int]] = [(root, 0, -1)]
    while stack and len(out) < limit:
        el, depth, _parent = stack.pop()
        here = len(out)
        out.append((el, depth))
        kids: list[Any] = []
        try:
            child = walker.GetFirstChildElement(el)
            while child and len(kids) < W.MAX_NODES:
                kids.append(child)
                child = walker.GetNextSiblingElement(child)
            if child and cut is not None:
                cut.add(here)  # more controls under it than are walked
        except Exception:  # noqa: BLE001
            if cut is not None:
                cut.add(here)
        stack.extend((k, depth + 1, here) for k in reversed(kids))
    if stack and cut is not None:
        # Stopped at the limit: the next control not walked sits inside every
        # dialog box whose controls were not all walked, and so does its
        # parent.
        cut.add(stack[-1][2])
    return out


def find(tree: "list[tuple[Any, int]]", want: dict[str, Any]) -> int:
    """Where in ``tree`` (:func:`_walk`) the control the request names is:
    the id the look gave it, with the same name and role. -1 when it is not
    there any more."""
    want_id = str(want.get("id") or "")
    if not want_id:
        return -1
    for i, (el, _depth) in enumerate(tree):
        if W._runtime_id(el) != want_id:
            continue
        try:
            name = W._clip(el.CurrentName, W.NAME_CHARS)
            role = W.role_name(el.CurrentControlType)
        except Exception:  # noqa: BLE001
            return -1
        if name != str(want.get("name") or "") or role != str(want.get("role") or ""):
            return -1
        return i
    return -1


def _nodes(
    tree: "list[tuple[Any, int]]", root_cls: Any, cut: "set[int] | frozenset[int]" = frozenset()
) -> "list[dict[str, Any]]":
    """What ``desktop/dialogs`` needs of each control of the window as it is:
    its depth and role, a window's class, the name and program id of each
    control inside a dialog box and of each box anywhere (read only there),
    ``cut`` on a control whose controls were not all walked (:func:`_walk`),
    and ``may_be_dialog`` on a control inside the window whose role, or
    whose class as a window, cannot be read (it may be a Windows dialog box:
    ``dialogs.dialogs`` makes it ``unsure``, 35-b review round 7)."""
    nodes: list[dict[str, Any]] = []
    boxes: list[int] = []  # the depths of the dialog boxes around the walk
    for i, (el, depth) in enumerate(tree):
        while boxes and boxes[-1] >= depth:
            boxes.pop()
        node: dict[str, Any] = {"depth": depth, "role": ""}
        if i in cut:
            node["cut"] = True
        try:
            node["role"] = W.role_name(el.CurrentControlType)
        except Exception:  # noqa: BLE001 — a control that went away: not read whole
            node["cut"] = True
            if i > 0:
                node["may_be_dialog"] = True
        if node["role"] == "window" and i > 0:
            try:
                node["cls"] = str(el.CurrentClassName or "")
            except Exception:  # noqa: BLE001 — a window that went away: a dialog box or not, unknown
                node["cut"] = True
                node["may_be_dialog"] = True
        try:
            if boxes or node["role"] in D.NAME_BOX_ROLES or node.get("may_be_dialog"):
                # Inside a dialog box, every control; anywhere else, each box
                # that could be a file name box (a Save dialog the program
                # draws itself, 35-b review round 3).
                node["aid"] = str(el.CurrentAutomationId or "")
                node["name"] = str(el.CurrentName or "")
        except Exception:  # noqa: BLE001 — a control that went away: not read whole
            node["cut"] = True
        nodes.append(node)
        if ((i == 0 and str(root_cls or "") == D.DIALOG_CLASS) or node.get("cls") == D.DIALOG_CLASS
                or node.get("may_be_dialog")):
            boxes.append(depth)
    return nodes


def _norm(path: Any) -> str:
    """A path as the commit check compares it: ``dialogs.box_key``, the
    daemon's own comparison at a commit (``dialogs.unquote``: nothing inside
    changed, so two spaces are not one, 35-b review round 8; one comparison
    on both sides, round 9; the letter case as Windows compares names,
    never one letter read as two, round 10)."""
    return D.box_key(path)


def _value(el: Any, UIA: Any) -> str:
    try:
        v = el.GetCurrentPropertyValue(UIA.UIA_ValueValuePropertyId)
    except Exception:  # noqa: BLE001
        return ""
    return str(v or "")


def _pattern(el: Any, UIA: Any, pid_name: str, iface_name: str) -> Any:
    try:
        raw = el.GetCurrentPattern(getattr(UIA, pid_name))
        return raw.QueryInterface(getattr(UIA, iface_name)) if raw else None
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------- acting --


class Act:
    """One action, run on its own thread (:func:`op_act`). ``go()`` returns
    True when the action may start now (the answer has not been written)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.started = False
        self.closed = False

    def go(self) -> bool:
        with self.lock:
            if self.closed:
                return False
            self.started = True
            return True

    def close(self) -> bool:
        """No action starts after this. True when one had started."""
        with self.lock:
            self.closed = True
            return self.started


def _press(el: Any, UIA: Any, act: Act) -> "dict[str, Any] | None":
    inv = _pattern(el, UIA, "UIA_InvokePatternId", "IUIAutomationInvokePattern")
    if inv is not None:
        if not act.go():
            return W.refuse("slow", SLOW)
        inv.Invoke()
        return None
    tog = _pattern(el, UIA, "UIA_TogglePatternId", "IUIAutomationTogglePattern")
    if tog is not None:
        if not act.go():
            return W.refuse("slow", SLOW)
        tog.Toggle()
        return None
    sel = _pattern(el, UIA, "UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern")
    if sel is not None:
        if not act.go():
            return W.refuse("slow", SLOW)
        sel.Select()
        return None
    exp = _pattern(el, UIA, "UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern")
    if exp is not None:
        if not act.go():
            return W.refuse("slow", SLOW)
        try:
            state = int(exp.CurrentExpandCollapseState)
        except Exception:  # noqa: BLE001
            state = 0
        exp.Collapse() if state == 1 else exp.Expand()  # 1 = expanded
        return None
    return W.refuse("no_press", NO_PRESS)


def _set_value(el: Any, UIA: Any, value: str, act: Act) -> "dict[str, Any] | None":
    val = _pattern(el, UIA, "UIA_ValuePatternId", "IUIAutomationValuePattern")
    if val is None:
        return W.refuse("no_value", NO_VALUE)
    try:
        if bool(val.CurrentIsReadOnly):
            return W.refuse("no_value", NO_VALUE)
    except Exception:  # noqa: BLE001
        pass
    if not act.go():
        return W.refuse("slow", SLOW)
    val.SetValue(value)
    return None


def _choose(uia: Any, el: Any, UIA: Any, option: str, act: Act) -> "dict[str, Any] | None":
    want = " ".join(str(option or "").split()).casefold()
    exp = _pattern(el, UIA, "UIA_ExpandCollapsePatternId", "IUIAutomationExpandCollapsePattern")
    if exp is not None:
        try:
            if int(exp.CurrentExpandCollapseState) != 1:
                exp.Expand()  # a drop-down shows its items once opened
                _sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
    item = None
    for cand, _depth in _walk(uia, el, 800)[1:]:
        try:
            role = W.role_name(cand.CurrentControlType)
            name = " ".join(str(cand.CurrentName or "").split()).casefold()
        except Exception:  # noqa: BLE001
            continue
        if role in ITEM_ROLES and name == want:
            item = cand
            break
    if item is None:
        return W.refuse("no_item", NO_ITEM.format(option=option[:80]))
    sel = _pattern(item, UIA, "UIA_SelectionItemPatternId", "IUIAutomationSelectionItemPattern")
    inv = None if sel is not None else _pattern(item, UIA, "UIA_InvokePatternId", "IUIAutomationInvokePattern")
    if sel is None and inv is None:
        return W.refuse("no_choose", NO_CHOOSE)
    if not act.go():
        return W.refuse("slow", SLOW)
    if sel is not None:
        sel.Select()
    else:
        inv.Invoke()
    return None


def _key(
    el: Any, hwnd: int, key: str, act: Act, uia: Any,
    recheck: "Callable[[], dict[str, Any] | None] | None" = None,
    judged: "list[Any] | None" = None,
) -> "dict[str, Any] | None":
    """One key to ``el``. ``recheck``: a Save dialog's commit check (the box
    holds the checked path), run again after the keyboard is put on ``el``
    and just before the key: focusing a control can change what the box
    holds (a file focused in the list puts its name there). ``judged``: the
    controls the key was judged on (:func:`landed`)."""
    if key not in VK and key != "Shift+Tab":
        return W.refuse("bad_key", "That key is not one Jarvis presses. Nothing was pressed.")
    if not wait_idle():
        return W.refuse("user_busy", USER_BUSY)
    try:
        el.SetFocus()
    except Exception:  # noqa: BLE001
        return W.refuse("not_front", NOT_FRONT)
    _sleep(0.15)
    if not in_front(hwnd):
        return W.refuse("not_front", NOT_FRONT)
    if not has_focus(el, uia, key):
        # The key would land on another control than the one judged.
        return W.refuse("not_focus", NOT_FOCUS)
    if judged is not None:
        # And it lands on a control it was judged on (35-b review round 7).
        refused = landed(el, uia, judged)
        if refused is not None:
            return refused
    if idle_ms() < IDLE_S * 1000 - 300:
        # The user's own input came back while the window was brought up.
        return W.refuse("user_busy", USER_BUSY)
    if recheck is not None:
        refused = recheck()
        if refused is not None:
            return refused
    if not act.go():
        return W.refuse("slow", SLOW)
    send_key(key)
    return None


def _act(req: dict, facts: dict[str, Any], act: Act) -> dict[str, Any]:
    """Find the control and act on it (on the action thread). The answer."""
    from iron_jarvis.desktop.never import sensitive_field  # noqa: PLC0415

    UIA, uia = W._automation()
    root = uia.ElementFromHandle(int(facts["hwnd"]))
    cut: set[int] = set()
    tree = _walk(uia, root, FIND_MAX, cut)
    idx = find(tree, dict(req.get("element") or {}))
    if idx < 0:
        return W.refuse("changed", CHANGED)
    el = tree[idx][0]
    try:
        ours = {int(facts["pid"]), W._window_pid(int(facts["hwnd"]))}
    except Exception:  # noqa: BLE001
        ours = {int(facts["pid"])}
    try:
        pid = int(el.CurrentProcessId or 0)
        enabled = bool(el.CurrentIsEnabled)
        is_password = bool(el.CurrentIsPassword)
        name = str(el.CurrentName or "")
    except Exception:  # noqa: BLE001
        return W.refuse("changed", CHANGED)
    if pid and pid not in ours and W._part_refused(pid, el, req, {}):
        return W.refuse("never", OTHER_PART)
    if not enabled:
        return W.refuse("not_available", NOT_AVAILABLE)
    action = str(req.get("action") or "")
    value = str(req.get("value") or "")
    key = str(req.get("key") or "")
    # (2) a file dialog, the window itself or one anywhere in it (an owned
    # Save dialog sits inside its program's window), found again here on the
    # window as it is, whatever its buttons read: only the path the daemon
    # checked, its commit only while the box holds that path, nothing else;
    # a dialog box this walk could not read to its file name box, or a
    # control the daemon judged in a file dialog that this walk finds in
    # none, refuses everything; and no key aimed outside it while it is open
    # (desktop/dialogs).
    root_cls = facts.get("cls")
    nodes = _nodes(tree, root_cls, cut)
    found = D.dialogs(nodes, root_cls)
    gov = D.governing(nodes, idx, root_cls, found)
    if gov is None and req.get("dialog") is not None:
        # This walk found the window's dialogs whole (a cut one is ``unsure``,
        # not None): the dialog the daemon read is gone or changed.
        return W.refuse("in_dialog", D.DIALOG_CHANGED)
    recheck = None
    if gov is not None:
        checked = str((req.get("dialog") or {}).get("checked") or "")
        # A key is judged on every control it can land on (round 7).
        rule, where = D.verdict(nodes, idx, gov, action, key=key, aid=_aid(el), root_cls=root_cls, found=found)
        if rule == D.REFUSE:
            return W.refuse("in_dialog", D.refusal(where))
        if rule == D.PATH:
            if not checked:
                return W.refuse("check_path", CHECK_PATH, path=value)
            value = checked
        elif rule == D.COMMIT:
            edits = [i for i in gov["boxes"] if nodes[i]["role"] == "edit"]
            box_el = tree[(edits or gov["boxes"])[0]][0]

            def recheck() -> "dict[str, Any] | None":
                current = _value(box_el, UIA)
                if not checked or _norm(current) != _norm(checked):
                    return W.refuse("check_path", CHECK_PATH, path=current)
                return None

            # Now, and for a key again after the keyboard is on the control.
            refused = recheck()
            if refused is not None:
                return refused
    elif action == "key" and D.outside(found, idx):
        # Known to be a file dialog, or only a part this walk could not read.
        return W.refuse("dialog_open", D.outside_words(found, idx))
    if action == "press":
        refused = _press(el, UIA, act)
    elif action == "set_value":
        if sensitive_field(name, _aid(el), is_password):
            return W.refuse("private", PRIVATE)
        refused = _set_value(el, UIA, value, act)
    elif action == "choose":
        refused = _choose(uia, el, UIA, str(req.get("option") or ""), act)
    elif action == "key":
        # The controls it was judged on: the key goes to no other (landed).
        judged = [tree[j][0] for j in D.lands(nodes, idx, key)]
        refused = _key(el, int(facts["hwnd"]), key, act, uia, recheck, judged)
    else:
        return W.refuse("bad_request", "The request was not understood.")
    return refused or {"ok": True}


def op_act(req: dict) -> dict[str, Any]:
    facts, refusal = W._checked(req)
    if refusal is not None:
        return refusal
    assert facts is not None
    act = Act()
    box: dict[str, Any] = {}
    done = threading.Event()

    def work() -> None:
        try:
            # UI Automation on this thread, in the multithreaded apartment:
            # set before comtypes is first imported (it starts COM on import).
            sys.coinit_flags = 0  # type: ignore[attr-defined]
            box.update(_act(req, facts, act))
        except Exception as exc:  # noqa: BLE001 — one sentence, never a traceback
            box.update(W.refuse("failed", f"It could not be done ({type(exc).__name__})."))
        finally:
            done.set()

    wait = ACT_WAIT_S + (IDLE_WAIT_S if str(req.get("action") or "") == "key" else 0.0)
    threading.Thread(target=work, name="desktop-act", daemon=True).start()
    finished = done.wait(wait)
    began = act.close()
    if not finished:
        if not began:
            return W.refuse("slow", SLOW)
        out: dict[str, Any] = {"ok": True, "busy": True}
    else:
        out = dict(box)
    if out.get("ok"):
        _sleep(SETTLE_S)
        try:
            pic = W.op_picture(req)
        except Exception:  # noqa: BLE001 — a picture never fails the action
            pic = {}
        if pic.get("ok") and pic.get("png"):
            out["png"] = pic["png"]
    return out


OPS = {"act": op_act}


def handle(req: Any) -> dict[str, Any]:
    if sys.platform != "win32":
        return W.refuse("not_windows", "Acting in program windows needs Windows.")
    if not isinstance(req, dict):
        return W.refuse("bad_request", "The request was not understood.")
    op = OPS.get(str(req.get("op") or ""))
    if op is None:
        return W.refuse("bad_request", "The request was not understood.")
    try:
        return op(req)
    except Exception as exc:  # noqa: BLE001 — one sentence, never a traceback
        return W.refuse("failed", f"It could not be done ({type(exc).__name__}).")


def main() -> int:
    W.dpi_aware()
    try:
        raw = sys.stdin.buffer.read()
        req = json.loads(raw.decode("utf-8") or "null")
    except Exception:  # noqa: BLE001
        req = None
    out = handle(req)
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()
    # An action thread a program keeps waiting (a dialog it opened) must not
    # keep this child alive: the answer is written, so leave at once.
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
