"""The desktop ACTING tools (next leaps 35-b): Jarvis acts in a window you
allowed, and you can stop it at any time.

* ``desktop_press``   press a button, a check box, a tab, a menu item.
* ``desktop_type``    put text in a field (never a password or other private
  field).
* ``desktop_choose``  choose an item in a list, a drop-down or a menu.
* ``desktop_key``     one key from a short list (Enter, Escape, Tab, the
  arrows ...), sent only after two seconds without the user's own input.

Each acts through the program's OWN control actions (Windows UI Automation:
invoke, set value, toggle, select, expand), in a short-lived child
(``iron_jarvis.desktop_act_worker``), so the user's mouse is never taken and
no screen position is ever clicked. All four sit on the deny floor
(``tools/permissions.DENY_FLOOR_TOOLS``) and on no low-trust run's roster.

THE ORDER OF AN ACTION (each step by code; :meth:`_ActTool.execute`, the one
path, never overridden):

1. Only from a chat in Iron Jarvis on this PC (like reading); not while
   Emergency stop is on; not in a chat turn whose desktop actions were
   stopped (``POST /desktop/stop``, a chat's own Stop).
2. The window and the control come from the window as Jarvis last READ it in
   this turn (``desktop_look``, :func:`remember_look`): a control is named by
   the id the look gave it, or its exact name. Nothing read, nothing done.
3. The never list, with the user's additions.
4. The program's own answer about ACTING (D-35.2, a separate answer from
   reading): ``act`` acts; ``read`` not yet asked asks ONCE ("Let Jarvis act
   in windows of <program>?", the "program" safety reason, under the
   program's lock); a No keeps it to reading, kept.
5. The never list again, read after the answer.
6. A file dialog (Save, Export, Open ...: ``desktop/dialogs.py``; every one
   is checked as one that writes, whatever its buttons read), the window
   read or one ANYWHERE in it (a program's Save dialog is owned by its
   window, so it is read inside the program's window): its path is checked
   BY CODE against where this chat may write (its folder:
   ``tools/base.safe_path``; a task's own limits; Iron Jarvis's protected
   folders; never a path the dialog would read as another file, such as a
   shortcut: :func:`_not_as_named`) before it is typed; a commit (Save,
   Enter in a box, Space or
   Enter on Save) is checked on what the box held as Jarvis last read it, or
   typed it since, before any card, and again by the child as the box is (it
   commits only while the box holds the path that was checked, read again
   after the keyboard is put on the control); nothing else is done in it but
   Cancel, a drop-down like Save as type, another box and a key that moves
   (Enter on a file, the list or the tree, anything on or inside the list or
   the tree but a key that moves, and Space, Up, Down, Page Up or Page Down
   where they can land in the file name box, are refused: a key is judged on
   every control it can land on, ``dialogs.verdict``); and a key aimed outside
   it while it is open is refused (it would land in the dialog). In a Save
   dialog the program draws itself (a file name box in no Windows dialog
   box), only the checked path is typed into the name box; everything else
   there, Save included, is left to the user. A Windows dialog box whose
   look was cut before a file name box was found in it (``unsure``) is one
   Jarvis cannot check: every step in it is refused, and the words say what
   works (``dialogs.UNSURE``: the default depth or deeper; a dialog box with
   more controls than one look holds is the user's).
7. THE ONE RISK DOOR: ``browser/risk.browser_risk_decision`` in its desktop
   form (the control's name and role, the dialog's title), so a press that
   reads as deleting, sending, paying or confirming asks every time, and
   Enter in a field asks (what it submits is not known).
8. The action, raced against Stop, through ONE door to the child
   (:meth:`_ActTool._go`, for the first ask and for the second after a Save
   box's check): Emergency stop is read again, then the action is registered
   only if its reply was not stopped (checked and written under one lock,
   :func:`_begin`), so a Stop or Emergency stop that landed while a card was
   open sends nothing and says so (outcome ``stopped``). Then
   ``desktop.acting`` (start) is published, so the desktop app shows the
   border, the pointer with a word under it ("Pressing Export") and the Stop
   button; a Stop that lands while it is shown still sends nothing
   (:meth:`_ActTool._send` reads it just before the child starts); after
   that, Stop cancels the child at once (its process tree killed). A step
   cut off, or an answer that never came, is an UNKNOWN outcome, said so,
   and never retried.
9. The record: the registry writes the call's ledger row (typed text never
   kept, :meth:`DesktopTypeTool.redact_args`); a picture of the window after
   the action is saved through the artifact store; the turn's trace
   (``TraceRecorder``) is saved beside it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..core import risk_door as _risk_door
from ..core.ids import new_id
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from . import client
from . import dialogs as D
from .programs import ACCESS_ACT, ACCESS_OFF, ACCESS_READ, DesktopPrograms
from .tools import DOOR, ONCE_REASON, PLACE, _lock_for, program_name, same_program

log = logging.getLogger("iron_jarvis.desktop.acting")

EVENT_ACTING = "desktop.acting"
ACT_TOOLS: tuple[str, ...] = ("desktop_press", "desktop_type", "desktop_choose", "desktop_key")

#: The keys ``desktop_key`` sends, by the name a call gives (lower case).
KEYS: dict[str, str] = {
    "enter": "Enter", "return": "Enter", "escape": "Escape", "esc": "Escape", "tab": "Tab",
    "shift+tab": "Shift+Tab", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "home": "Home", "end": "End", "pageup": "PageUp", "page up": "PageUp", "pagedown": "PageDown",
    "page down": "PageDown", "space": "Space",
}
KEY_LIST = "Enter, Escape, Tab, Shift+Tab, Up, Down, Left, Right, Home, End, PageUp, PageDown, Space"
#: The roles text can be put in.
FIELD_ROLES = frozenset({"edit", "document", "combo box", "spinner"})
#: The roles an item is chosen in.
CHOOSE_ROLES = frozenset({"list", "combo box", "tab", "menu", "menu bar", "tree", "data grid", "table",
                          "split button", "menu item", "button"})
#: The value a private field's look gives instead of its contents.
NOT_READ = "(not read)"
#: The longest text one ``desktop_type`` call puts in a field.
TYPE_MAX = 4000
#: How long a look stays usable for acting, and how many are kept.
LOOK_KEEP_S = 900.0
LOOKS_MAX = 64
#: A turn that acted this recently is stopped by a Stop that names no turn
#: (the desktop app's Stop between two steps).
RECENT_S = 180.0
STOPPED_MAX = 256

NOT_HERE = (
    "Jarvis acts in other programs' windows only from a chat in Iron Jarvis on this PC, where it can ask "
    "you first and you can stop it. Nothing was done."
)
EMERGENCY = (
    "Emergency stop is on, so Jarvis does not act in other programs' windows. Nothing was done. "
    "Turn Emergency stop off first if you want Jarvis to carry on."
)
STOPPED = (
    "You stopped Jarvis acting in other programs' windows for this reply, so nothing more was done there. "
    "Send a new message to carry on."
)
NO_STORE = "This install cannot keep which programs Jarvis may act in. Nothing was done."
LOOK_FIRST = (
    "Read the window first (desktop_look) in this reply, then name a control from what it gives. "
    "Nothing was done."
)
NAME_CONTROL = "Say which control: its id from desktop_look (or its exact name). Nothing was done."
NO_CONTROL = (
    "No control in the window as Jarvis last read it matches that. Read the window again (desktop_look) "
    "and use a control's id. Nothing was done."
)
SEVERAL = "Several controls are named that ({ids}). Use the id of the one you mean. Nothing was done."
NOT_AVAILABLE = "\"{control}\" is not available right now (the program greys it out). Nothing was done."
NOT_A_FIELD = "\"{control}\" is not a box text can be put in. Nothing was done."
PRIVATE = (
    "Jarvis never types into password fields or other private fields (card numbers, security codes, "
    "account numbers). Nothing was typed. Ask the user to type it themselves."
)
TOO_LONG = "That is more text than Jarvis puts in one field at once ({n} characters at most). Nothing was typed."
NO_OPTION = "Say which item to choose: its name as the list shows it. Nothing was done."
NO_KEY = "Jarvis presses only these keys: " + KEY_LIST + ". Nothing was pressed."
READ_FIRST = (
    "Jarvis has not been allowed to read {name} yet, and it acts only in programs it may read. "
    "Read it first (desktop_look). Nothing was done."
)
OFF = "You switched {name} off, so Jarvis does not read or act in its windows. Nothing was done."
DECLINED = (
    "You let Jarvis read {name} but not act in it. Nothing was done. You can change that under "
    + PLACE + " (Read and act)."
)
NOT_ANSWERED = "Jarvis did not get your OK to act in windows of {name}, so nothing was done."
CHANGED_MEANWHILE = (
    "What Jarvis may do in {name} was changed while the question was open, so nothing was done. Ask again."
)
FULL_PATH = (
    "The file name box needs the FULL path of the file (in a folder inside {folder}), so Iron Jarvis can "
    "check where it goes before anything is saved or opened."
)
OUTSIDE = (
    "In a Save, Export or Open dialog Jarvis uses files only inside this chat's folder ({folder}), and "
    "{path} is not in it. Name a file inside that folder, or open a chat in the folder it belongs in. To "
    "open or save a file anywhere else, pick it in the dialog yourself."
)
PROTECTED = "{path} is in one of Iron Jarvis's own protected folders, so Jarvis does not save there."
#: A path whose text a Save or Open dialog reads as ANOTHER file than it
#: names (35-b review round 7; :func:`_not_as_named`).
#: A shortcut: the dialog follows it to what it points to (Windows' own
#: dialog does, unless the program asked it not to).
SHORTCUT_ENDINGS = (".lnk", ".url", ".pif")
SHORTCUT = (
    "{path} goes through a shortcut ({part}): a Save or Open dialog follows a shortcut to the file or folder "
    "it points to, which can be outside this chat's folder, so Jarvis does not use it. Name the file itself, "
    "through real folders."
)
STREAM = (
    "{path} has a colon (:) after the drive, which Windows reads as a hidden part of a file, not a file of "
    "its own, so Jarvis does not use it. Name the file without one."
)
NOT_AS_WRITTEN = (
    "Windows reads {path} as {other}, which is not the file the path names, so Jarvis does not use it. "
    "Name the file without a dot or a space at the end of a name, and not with a name Windows keeps for a "
    "device (like NUL)."
)
SETTING_NAME = (
    "{path} has a name between percent signs (like %TEMP%), which a Save or Open dialog can replace with a "
    "folder of this PC, so it may not be the file the path names. Name the file without one."
)
HARD_LINK = (
    "{path} is also a file somewhere else on this PC (a hard link), so saving over it would change that file "
    "too. Name a new file, or one that is only in this folder."
)
#: What follows a path refusal: before typing, and before a Save press.
NOT_TYPED = " Nothing was typed."
NOT_SAVED = (
    " Save (or Open) was not pressed, so nothing was saved or opened. Type the full path into the file name "
    "box first (desktop_type)."
)
SAVE_UNCHECKED = (
    "The file name box does not hold a path Iron Jarvis checked, so nothing was done. Type the full path "
    "into the file name box first (desktop_type)."
)
UNKNOWN = (
    "Iron Jarvis did not get an answer from {name} in time, so it cannot tell whether \"{doing}\" happened. "
    "Look at the window (desktop_look) before doing it again; it was not tried again."
)
STOPPED_MIDWAY = (
    "You stopped it while Jarvis was {doing_lc} in {name}. It may already have happened: look at the "
    "window (desktop_look) before doing it again."
)
LOOK_AGAIN = "The window may have changed: read it again (desktop_look) before the next step."
#: Why the door to the child sent nothing, or cut the action off
#: (:meth:`_ActTool._go`).
_EMERGENCY = "emergency"
_NOT_BEGUN = "not_begun"
_CUT_OFF = "cut_off"


# --------------------------------------------------------------------------- #
# the window as Jarvis last read it, per chat turn
# --------------------------------------------------------------------------- #
_LOOKS: dict[tuple[str, str], dict[str, Any]] = {}
_STATE = threading.Lock()


def remember_look(turn: str, target: dict[str, Any], out: dict[str, Any]) -> None:
    """Keep a look's window and controls for this turn's actions (called by
    ``desktop_look`` after a read). Bounded; no I/O."""
    turn = str(turn or "")
    wid = str(target.get("id") or "")
    if not turn or not wid:
        return
    now = time.monotonic()
    with _STATE:
        for key in [k for k, v in _LOOKS.items() if now - v["at"] > LOOK_KEEP_S]:
            _LOOKS.pop(key, None)
        _LOOKS.pop((turn, wid), None)
        _LOOKS[(turn, wid)] = {"window": dict(target), "nodes": list(out.get("nodes") or []), "at": now}
        while len(_LOOKS) > LOOKS_MAX:
            _LOOKS.pop(next(iter(_LOOKS)))


def _seen(turn: str, want: str, wid: str) -> dict[str, Any] | None:
    """The newest look of this turn that the call names: its window id, else
    the program by name or file name, else the only window read."""
    now = time.monotonic()
    with _STATE:
        mine = [v for (t, _w), v in _LOOKS.items() if t == turn and now - v["at"] <= LOOK_KEEP_S]
    if not mine:
        return None
    mine.sort(key=lambda v: v["at"], reverse=True)
    for key in (wid, want):
        k = str(key or "").strip()
        if k.lower().startswith("w") and k[1:].isdigit():
            for v in mine:
                if str(v["window"].get("id")) == k:
                    return v
            if key is wid:
                return None
    low = str(want or "").strip().casefold()
    if not low:
        return mine[0] if len({str(v["window"].get("id")) for v in mine}) == 1 else None
    from .never import exe_of  # noqa: PLC0415

    for v in mine:
        w = v["window"]
        exe = exe_of(w.get("path"))
        if low in {program_name(w).casefold(), exe, exe.removesuffix(".exe")}:
            return v
    for v in mine:
        if low in program_name(v["window"]).casefold():
            return v
    return None


# --------------------------------------------------------------------------- #
# Stop: the running actions and the turns stopped
# --------------------------------------------------------------------------- #
class _Live:
    __slots__ = ("turn", "event", "loop")

    def __init__(self, turn: str, event: asyncio.Event, loop: asyncio.AbstractEventLoop) -> None:
        self.turn = turn
        self.event = event
        self.loop = loop


_RUNNING: dict[str, _Live] = {}
_STOPPED: dict[str, float] = {}
_RECENT: dict[str, float] = {}


def _mark_stopped(turn: str) -> None:
    if not turn:
        return
    _STOPPED[turn] = time.monotonic()
    while len(_STOPPED) > STOPPED_MAX:
        _STOPPED.pop(next(iter(_STOPPED)))


def stopped(turn: str) -> bool:
    """Whether this turn's desktop actions were stopped."""
    with _STATE:
        return bool(turn) and turn in _STOPPED


def stop(turn: str | None = None) -> int:
    """Stop Jarvis acting in windows AT ONCE: every running desktop action of
    ``turn`` (or of every turn when None) is cancelled, its child killed, and
    every later desktop action of those turns is refused. A Stop that names
    no turn also stops the turns that acted in the last :data:`RECENT_S`
    seconds (the desktop app's Stop between two steps). Thread safe, no I/O.
    Returns how many turns it stopped."""
    now = time.monotonic()
    hit: set[str] = set()
    with _STATE:
        for live in list(_RUNNING.values()):
            if turn and live.turn != turn:
                continue
            hit.add(live.turn)
            with contextlib.suppress(RuntimeError):  # a loop that closed
                live.loop.call_soon_threadsafe(live.event.set)
        if turn:
            hit.add(turn)
        else:
            hit.update(t for t, at in _RECENT.items() if now - at <= RECENT_S)
        for t in hit:
            _mark_stopped(t)
    return len(hit)


def _begin(call_id: str, live: _Live) -> bool:
    """Register a running action, unless its turn was stopped (checked and
    written under one lock, so a Stop cannot land between the two)."""
    with _STATE:
        if live.turn in _STOPPED:
            return False
        _RUNNING[call_id] = live
        _RECENT[live.turn] = time.monotonic()
        while len(_RECENT) > STOPPED_MAX:
            _RECENT.pop(next(iter(_RECENT)))
        return True


def _end(call_id: str) -> None:
    with _STATE:
        _RUNNING.pop(call_id, None)


def running() -> list[str]:
    """The turns with a desktop action running now."""
    with _STATE:
        return sorted({live.turn for live in _RUNNING.values()})


def _reset_for_tests() -> None:
    with _STATE:
        _LOOKS.clear()
        _RUNNING.clear()
        _STOPPED.clear()
        _RECENT.clear()
        _TRACES.clear()


# --------------------------------------------------------------------------- #
# the turn's trace
# --------------------------------------------------------------------------- #
_TRACES: dict[str, Any] = {}


def _trace(turn: str, artifacts: Any) -> Any:
    from ..computeruse.trace import TraceRecorder  # noqa: PLC0415

    with _STATE:
        rec = _TRACES.get(turn)
        if rec is None:
            rec = TraceRecorder(artifacts)
            rec.start(f"desktop-{turn}"[:120])
            _TRACES[turn] = rec
            while len(_TRACES) > LOOKS_MAX:
                _TRACES.pop(next(iter(_TRACES)))
        return rec


# --------------------------------------------------------------------------- #
# controls, dialogs and paths
# --------------------------------------------------------------------------- #
def _pick_control(nodes: list[dict[str, Any]], want: str) -> tuple[int, str]:
    """The index of the control a call names (its id, else its exact name),
    or ``(-1, refusal)``."""
    want = " ".join(str(want or "").split())
    if not want:
        return -1, NAME_CONTROL
    for i, n in enumerate(nodes):
        if n.get("id") and str(n["id"]) == want:
            return i, ""
    low = want.casefold()
    hits = [i for i, n in enumerate(nodes) if n.get("id") and str(n.get("name") or "").casefold() == low]
    if not hits:
        return -1, NO_CONTROL
    if len(hits) > 1:
        return -1, SEVERAL.format(ids=", ".join(str(nodes[i]["id"]) for i in hits[:6]))
    return hits[0], ""


def _ancestors(nodes: list[dict[str, Any]], idx: int) -> list[dict[str, Any]]:
    """The controls around ``nodes[idx]``, nearest first (the look's order is
    a walk from the window down, each with its depth)."""
    out: list[dict[str, Any]] = []
    depth = int(nodes[idx].get("depth") or 0)
    for j in range(idx - 1, -1, -1):
        d = int(nodes[j].get("depth") or 0)
        if d < depth:
            out.append(nodes[j])
            depth = d
            if d == 0:
                break
    return out


def _private(node: dict[str, Any]) -> bool:
    return node.get("value") == NOT_READ or "password" in node


def dialog_title(seen: dict[str, Any], idx: int) -> str:
    """The title of the dialog the control sits in, for the risk door: the
    nearest window inside the window, else the window's own title when it is
    a dialog box."""
    for anc in _ancestors(seen["nodes"], idx):
        if anc.get("role") == "window" and int(anc.get("depth") or 0) > 0 and anc.get("name"):
            return str(anc["name"])
    window = seen["window"]
    if str(window.get("cls") or "") == "#32770":
        return str(window.get("title") or "")
    return ""


def file_dialog(seen: dict[str, Any], idx: int) -> dict[str, Any] | None:
    """``{"fields": [<the name box's ids>], "native": <Windows' own>}`` (and
    ``"unsure": True`` for a dialog box whose look was cut before a file
    name box was found in it) for the file dialog whose rules the control
    ``seen["nodes"][idx]`` follows (the nearest dialog around it, the window
    read or one anywhere inside it: ``desktop/dialogs.governing``), else
    None. The name box is the edit AND the drop-down that holds it: typing
    into either is a path. Every file dialog (Save, Export, Save as, Open,
    one in another language, one the program draws itself) is checked as
    one that writes, whatever its buttons read."""
    nodes = seen["nodes"]
    gov = D.governing(nodes, idx, seen["window"].get("cls"))
    if gov is None:
        return None
    out = {"fields": [str(nodes[i]["id"]) for i in gov["boxes"] if nodes[i].get("id")],
           "native": bool(gov.get("native", True))}
    if gov.get("unsure"):
        out["unsure"] = True
    return out


def _box_text(nodes: list[dict[str, Any]], gov: dict[str, Any]) -> str:
    """What a file dialog's name box holds as Jarvis last read it (the edit
    first, the box the acting child reads too), or typed into it since
    (:func:`_note_typed`); "" when nothing was read there."""
    edits = [i for i in gov["boxes"] if nodes[i].get("role") == "edit"]
    value = nodes[(edits or gov["boxes"])[0]].get("value")
    return "" if value is None or value == NOT_READ else str(value)


def _note_typed(seen: dict[str, Any], indexes: list[int], value: str) -> None:
    """What Jarvis typed becomes what its look holds for those boxes (an
    action does not read the window again; :func:`_box_text` reads this).
    A new list item per box, under the looks' lock."""
    with _STATE:
        nodes = seen["nodes"]
        for i in indexes:
            if 0 <= i < len(nodes) and not _private(nodes[i]):
                nodes[i] = {**nodes[i], "value": value}


def _not_as_named(target: Path, root: Path) -> str:
    """Why a Save or Open dialog, given ``str(target)`` (the full path Jarvis
    types: ``safe_path`` resolved it, so ``..``, a junction or a symbolic
    link and a short 8.3 name are already the folders they lead to, checked
    inside the chat's folder), would use ANOTHER file than that text names;
    "" when it would not (35-b review round 7). A shortcut (``.lnk``,
    ``.url``, ``.pif``, read as Windows keeps the name, without dots or
    spaces at its end), as the file or a folder on the way, and a folder
    shortcut (a folder holding ``desktop.ini`` and ``target.lnk``) from the
    chat's folder down: the dialog follows it. A name between percent signs:
    the dialog can put a folder there. Windows' own reading of the text
    (``os.path.abspath`` is ``GetFullPathNameW`` on Windows) when it differs:
    a dot or a space dropped at the end of a name, a name this Windows keeps
    for a device (``NUL``; ``CON`` and ``COM1`` too on older versions), a
    long-path prefix. A hard link: the same file under another name.
    BLOCKING (reads the folders on the way)."""
    import re  # noqa: PLC0415
    import stat  # noqa: PLC0415

    text = str(target)
    for part in target.parts[1:]:
        if part.rstrip(" .").casefold().endswith(SHORTCUT_ENDINGS):
            return SHORTCUT.format(path=text, part=part)
    try:
        inner = target.relative_to(root).parts[:-1]
        folders = [root, *(root.joinpath(*inner[: k + 1]) for k in range(len(inner)))]
    except ValueError:
        folders = [target.parent]  # a task's scratch folder (safe_path)
    for folder in folders:
        if (folder / "desktop.ini").is_file() and (folder / "target.lnk").is_file():
            return SHORTCUT.format(path=text, part=folder.name or str(folder))
    if re.search(r"%[^%\\/]+%", text):
        return SETTING_NAME.format(path=text)
    if os.name == "nt":
        other = os.path.abspath(text)
        if text.startswith(("\\\\", "//")) or os.path.normcase(other) != os.path.normcase(text):
            return NOT_AS_WRITTEN.format(path=text, other=other)
    try:
        st = os.stat(text)
    except OSError:
        return ""  # a new file
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        return HARD_LINK.format(path=text)
    return ""


def check_save_path(ctx: Any, raw: str) -> tuple[str, str]:
    """``(full path, "")`` when ``raw`` is a full path this chat may write
    (its folder; a task's own limits; never Iron Jarvis's protected
    folders) and a file dialog given it uses the file it names
    (:func:`_not_as_named`; never a stream of a file, :data:`STREAM`), else
    ``("", refusal)``. BLOCKING (resolves the path)."""
    from ..core.fs_policy import is_protected_path  # noqa: PLC0415
    from ..tools.base import safe_path  # noqa: PLC0415

    workspace = Path(getattr(ctx, "workspace", None) or ".")
    folder = str(workspace)
    text = " ".join(str(raw or "").split()).strip().strip('"')
    # Another computer, a device, a long-path prefix (``\\host``, ``//host``,
    # ``\\?\``, ``\\.\``, ``\??\``): never a plain full path.
    if not text or not os.path.isabs(text) or text.replace("/", "\\").startswith(("\\\\", "\\??\\")):
        return "", FULL_PATH.format(folder=folder)
    if os.name == "nt" and ":" in os.path.splitdrive(text)[1]:
        # A stream of a file (``x.pdf:hidden``); safe_path refuses it too,
        # in its own words (35-b review round 7).
        return "", STREAM.format(path=text)
    try:
        target = safe_path(workspace, text)
    except PermissionError:
        return "", OUTSIDE.format(folder=folder, path=text)
    if target == workspace.resolve():
        return "", FULL_PATH.format(folder=folder)
    why = _not_as_named(target, workspace.resolve())
    if why:
        return "", why
    if is_protected_path(target):
        return "", PROTECTED.format(path=str(target))
    scope = getattr(ctx, "task_scope", None)
    if scope is not None:
        from ..deliverables.scope import refusal_for  # noqa: PLC0415

        words = refusal_for(scope, "desktop_type", target)
        if words:
            return "", words
    return str(target), ""


# --------------------------------------------------------------------------- #
# the tools
# --------------------------------------------------------------------------- #
def _refused(text: str, **data: Any) -> ToolResult:
    return ToolResult(ok=False, error=text, output=text, data=dict(data))


class _ActTool(Tool):
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    #: What the child is asked to do (``desktop_act_worker``).
    action = ""
    input_schema: dict[str, Any] = {}

    def __init__(
        self,
        programs: DesktopPrograms | None,
        event_bus: Any = None,
        *,
        config: Any = None,
        artifacts: Any = None,
    ) -> None:
        self.programs = programs
        self.event_bus = event_bus
        self.config = config
        self.artifacts = artifacts

    # -- per tool --------------------------------------------------------------
    def _check(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        """A refusal of this call's own arguments, or ""."""
        return ""

    def _words(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        """What the pointer's word says ("Pressing Export")."""
        raise NotImplementedError

    def _label(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        return str(node.get("name") or "")

    def _payload(self, args: dict[str, Any]) -> dict[str, Any]:
        """The action's own part of the child's request."""
        return {}

    def _door_kwargs(self, args: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        return {}

    # -- the one path ------------------------------------------------------------
    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """The one acting path. Do not override this in a subclass."""
        from .tools import _chat_page, _never_refusal, _outside  # noqa: PLC0415

        args = dict(args or {})
        turn = str(getattr(ctx, "turn_id", "") or "")
        # (1) where, Emergency stop, a stopped turn.
        if _outside(ctx) or not _chat_page(ctx):
            return _refused(NOT_HERE)
        if self._emergency():
            return _refused(EMERGENCY)
        if stopped(turn):
            return _refused(STOPPED, outcome="stopped")
        if self.programs is None:
            return _refused(NO_STORE)
        # (2) the window and the control, as Jarvis last read them.
        seen = _seen(turn, " ".join(str(args.get("program") or "").split()), str(args.get("window") or "").strip())
        if seen is None:
            return _refused(LOOK_FIRST)
        target = seen["window"]
        name = program_name(target)
        idx, why = _pick_control(seen["nodes"], str(args.get("control") or ""))
        if idx < 0:
            return _refused(why, program=name)
        node = seen["nodes"][idx]
        control = str(node.get("name") or node.get("id") or "")
        if node.get("enabled") is False:
            return _refused(NOT_AVAILABLE.format(control=control), program=name)
        why = self._check(args, node)
        if why:
            return _refused(why, program=name)
        # (3) the never list.
        extra = await self._never_names()
        from .never import own_pids  # noqa: PLC0415

        mine = await asyncio.to_thread(own_pids)
        refusal = _never_refusal(target, name, extra, mine)
        if refusal is not None:
            return refusal
        # (4) the program's own answer about acting.
        refusal = await self._consent(ctx, target, name)
        if refusal is not None:
            return refusal
        # (5) the never list again, after the answer.
        extra = await self._never_names()
        refusal = _never_refusal(target, name, extra, mine)
        if refusal is not None:
            return refusal
        # (6) a file dialog, the window read or one anywhere in it, whatever
        # its buttons read (desktop/dialogs): only its checked path, its
        # commit, and nothing else; a dialog box the look could not read to
        # its file name box refuses everything; and no key aimed outside
        # either while it is open.
        root_cls = target.get("cls")
        found = D.dialogs(seen["nodes"], root_cls)
        gov = D.governing(seen["nodes"], idx, root_cls, found)
        checked = ""
        if gov is not None:
            # A key is judged on every control it can land on (round 7).
            rule, where = D.verdict(seen["nodes"], idx, gov, self.action,
                                    key=str(self._payload(args).get("key") or ""), aid=node.get("aid"),
                                    root_cls=root_cls, found=found)
            if rule == D.REFUSE:
                return _refused(D.refusal(where), program=name, code="in_dialog")
            if rule == D.PATH:
                checked, why = await asyncio.to_thread(check_save_path, ctx, str(args.get("text") or ""))
                if why:
                    return _refused(why + NOT_TYPED, program=name, code="outside")
            elif rule == D.COMMIT:
                # The commit saves what the name box holds. What Jarvis last
                # read there (or typed there since, :func:`_note_typed`) is
                # checked NOW, so a Save to a path anywhere else is refused
                # before any card asks about it; the child checks the box
                # again as it is when it acts (6b).
                _full, why = await asyncio.to_thread(check_save_path, ctx, _box_text(seen["nodes"], gov))
                if why:
                    return _refused(why + NOT_SAVED, program=name, code="outside")
        elif self.action == "key" and D.outside(found, idx):
            return _refused(D.KEY_OUTSIDE, program=name, code="dialog_open")
        # (7) the one risk door, in its desktop form.
        from ..browser.risk import browser_risk_decision, risk_row  # noqa: PLC0415

        element: dict[str, Any] = {"role": str(node.get("role") or ""), "name": str(node.get("name") or "")}
        if element["role"] in FIELD_ROLES:
            element["type"] = "text"
        if _private(node):
            element["sensitive"] = True
        decision = browser_risk_decision(
            self.name,
            target_label=self._label(args, node),
            target_element=element,
            window_title=dialog_title(seen, idx),
            **self._door_kwargs(args, node),
        )
        row = risk_row(self.name, decision, tool=self.name)
        doing = self._words(args, node)
        recorder = _trace(turn, self.artifacts) if turn else None
        if decision.requires_approval:
            why_card = f"{doing} in {name}: {decision.reason}"
            req = SimpleNamespace(reason=why_card, once_reason=_risk_door.REASON, id="")
            resolver = _risk_door.resolver_for(ctx, None)
            granted, tail = await _risk_door.consult(
                resolver, req, ctx, name=self.name, args=self.redact_args(dict(args))
            )
            if recorder is not None:
                recorder.record_approval("", "approved" if granted else "denied", why_card)
            if not granted:
                end = tail or (_risk_door.NO_RESOLVER_TAIL if resolver is None else _risk_door.NOT_ALLOWED_TAIL)
                text = f"approval required: {decision.reason}. Nothing was done in {name}. {end}"
                return _refused(text, program=name, risk=row, status="denied")
        # (8) the action, raced against Stop, through the one door to the child.
        request = {
            "op": "act", "action": self.action, "window": target.get("id"), "pid": target.get("pid"),
            "path": target.get("path"), "never": extra, "own_pids": sorted(mine),
            "element": {"id": str(node.get("id") or ""), "name": str(node.get("name") or ""),
                        "role": str(node.get("role") or "")},
            **self._payload(args),
        }
        if gov is not None:
            request["dialog"] = {"checked": checked}
        out, how = await self._go(request, turn, target, node, name, doing)
        if (
            not how and out is not None and out.get("code") == "check_path"
            and not (request.get("dialog") or {}).get("checked")
        ):
            # (6b) The child found a file dialog that writes and answered with
            # what its name box would hold: checked here by code, then asked
            # again with that path (it acts only while the box holds it).
            raw = str(out.get("path") or "")
            full, why = await asyncio.to_thread(check_save_path, ctx, raw)
            if why:
                tail = NOT_TYPED if self.action == "set_value" else NOT_SAVED
                return _refused(why + tail, program=name, code="outside", risk=row)
            request["dialog"] = {**(request.get("dialog") or {}),
                                 "checked": full if self.action == "set_value" else raw}
            out, how = await self._go(request, turn, target, node, name, doing)
        if how == _EMERGENCY:
            return _refused(EMERGENCY, program=name, outcome="not_done", risk=row)
        if how == _NOT_BEGUN:
            # Stopped before it began (a Stop pressed while a card was open,
            # while the child answered about a Save box, or while the border
            # was being shown): nothing was sent.
            return _refused(STOPPED, program=name, outcome="stopped", risk=row)
        # (9) the record.
        if how == _CUT_OFF:
            text = STOPPED_MIDWAY.format(doing_lc=doing[:1].lower() + doing[1:], name=name)
            if recorder is not None:
                recorder.record_error(text, where=self.name)
                await self._save_trace(recorder, turn)
            return _refused(text, program=name, outcome="unknown", risk=row)
        assert out is not None
        if not out.get("ok"):
            if out.get("lost"):
                text = UNKNOWN.format(name=name, doing=doing)
                outcome = "unknown"
            elif out.get("code") == "check_path":
                text = SAVE_UNCHECKED
                outcome = "not_done"
            else:
                text = str(out.get("error") or "It could not be done.")
                if "Nothing was done" not in text:
                    text = f"{text} Nothing was done."
                outcome = "not_done"
            if recorder is not None:
                recorder.record_error(text, where=self.name)
                await self._save_trace(recorder, turn)
            return _refused(text, program=name, outcome=outcome, risk=row, code=out.get("code"))
        await asyncio.to_thread(self.programs.touch, str(target.get("path") or ""))
        if self.action == "set_value":
            # A Save dialog's name box: every box of it holds the path the
            # child typed (the checked one); anywhere else, the text typed.
            typed = str((request.get("dialog") or {}).get("checked") or args.get("text") or "")
            boxes = gov["boxes"] if gov is not None and idx in gov["boxes"] else [idx]
            _note_typed(seen, boxes, typed)
        lines = [f"Done: {doing} in {name}."]
        if out.get("busy"):
            lines.append(f"{name} is still busy with it (it may show a dialog).")
        data: dict[str, Any] = {"program": name, "control": control, "risk": row, "outcome": "done"}
        picture = await self._picture(out, ctx, turn)
        if picture:
            data["picture"] = picture
            lines.append(f"A picture of the window after it: {picture}")
        lines.append(LOOK_AGAIN)
        if recorder is not None:
            recorder.record_note(f"{doing} in {name}", tool=self.name, outcome="done", picture=picture or "")
            if picture:
                recorder.record_artifact(f"{doing} in {name}", picture, kind="screenshot")
            await self._save_trace(recorder, turn)
        return ToolResult(ok=True, output="\n".join(lines), data=data)

    # -- the pieces ----------------------------------------------------------------
    def _emergency(self) -> bool:
        from ..agents.orchestrator import emergency_stop_on  # noqa: PLC0415

        return bool(emergency_stop_on(self.config))

    async def _never_names(self) -> list[str]:
        if self.programs is None:
            return []
        return await asyncio.to_thread(self.programs.never_names)

    async def _consent(self, ctx: ToolContext, target: dict[str, Any], name: str) -> ToolResult | None:
        """None when Jarvis may act in this program; else the refusal. Asks
        once (the "program" reason), under the program's lock; the answer is
        written in one transaction on the row that was asked about."""
        assert self.programs is not None
        path = str(target.get("path") or "")
        publisher = str(target.get("publisher") or "")
        async with _lock_for(path):
            row = await asyncio.to_thread(self.programs.get, path)
            if not same_program(row, target):
                return _refused(READ_FIRST.format(name=name), program=name)
            assert row is not None
            access = row["access"]
            if access == ACCESS_ACT:
                return None
            if access == ACCESS_OFF:
                return _refused(OFF.format(name=name), program=name, door=DOOR)
            if access != ACCESS_READ:
                return _refused(READ_FIRST.format(name=name), program=name)
            if row.get("act_asked"):
                return _refused(DECLINED.format(name=name), program=name, door=DOOR)
            why = (
                f"Let Jarvis act in windows of {name}? It would press buttons, type in boxes and choose "
                f"items in {name}'s windows, never with your mouse ({path}"
                + (f", from {publisher}" if publisher else "")
                + "). Anything that reads as deleting, sending or paying still asks every time. Jarvis asks "
                f"once for each program and keeps your answer; you can change it under {PLACE}"
            )
            req = SimpleNamespace(reason=why, once_reason=ONCE_REASON, id="")
            resolver = _risk_door.resolver_for(ctx, None)
            granted, tail = await _risk_door.consult(resolver, req, ctx, name=self.name, args={"program": name})
            if granted:
                allow = True
            elif tail == _risk_door.DECLINED_TAIL:
                allow = False
            else:
                return _refused(NOT_ANSWERED.format(name=name), program=name)
            try:
                wrote = await asyncio.to_thread(self.programs.answer_act, path, allow=allow, expect=row)
            except PermissionError:
                from .tools import _never_refusal  # noqa: PLC0415
                from .never import own_pids  # noqa: PLC0415

                refused = _never_refusal(target, name, await self._never_names(), await asyncio.to_thread(own_pids))
                return refused or _refused(CHANGED_MEANWHILE.format(name=name), program=name)
            if wrote is None:
                return _refused(CHANGED_MEANWHILE.format(name=name), program=name)
            if not allow:
                return _refused(DECLINED.format(name=name), program=name, door=DOOR)
            return None

    async def _go(
        self,
        request: dict[str, Any],
        turn: str,
        target: dict[str, Any],
        node: dict[str, Any],
        name: str,
        doing: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """THE ONE DOOR TO THE CHILD (both asks of an action go through it):
        Emergency stop read again just before, then the run raced against
        Stop. ``(answer, "")``, or ``(None, why)``: :data:`_EMERGENCY` or
        :data:`_NOT_BEGUN` (nothing was sent), :data:`_CUT_OFF` (Stop landed
        while the child acted)."""
        if self._emergency():
            return None, _EMERGENCY
        return await self._run(request, turn, target, node, name, doing)

    async def _publish(self, payload: dict[str, Any]) -> None:
        bus = self.event_bus
        if bus is None:
            return
        try:
            await bus.publish(EVENT_ACTING, payload)
        except Exception:  # noqa: BLE001 — the overlay never fails an action
            log.debug("desktop.acting was not published", exc_info=True)

    async def _run(
        self,
        request: dict[str, Any],
        turn: str,
        target: dict[str, Any],
        node: dict[str, Any],
        name: str,
        doing: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """``(answer, "")``: the child's answer; ``(None, _NOT_BEGUN)`` when
        the reply was stopped before the child was started (nothing was
        sent: a Stop before the action was registered, while the border was
        being shown, or just before the child starts); ``(None, _CUT_OFF)``
        when Stop landed while the child acted (it is then killed, tree and
        all). Whatever happens after the registration (a cancel included),
        it is ended and the end frame closes the border."""
        call_id = new_id("dact")
        live = _Live(turn, asyncio.Event(), asyncio.get_running_loop())
        if not _begin(call_id, live):
            return None, _NOT_BEGUN
        rect = node.get("rect")
        point = None
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            with contextlib.suppress(TypeError, ValueError):
                point = [int((int(rect[0]) + int(rect[2])) / 2), int((int(rect[1]) + int(rect[3])) / 2)]
        child: asyncio.Future[Any] | None = None
        waiter: asyncio.Future[Any] | None = None
        outcome = "stopped"
        try:
            await self._publish({"state": "start", "id": call_id, "turn": turn, "program": name,
                                 "rect": target.get("rect"), "point": point, "words": doing})
            child = asyncio.ensure_future(self._send(request, live))
            waiter = asyncio.ensure_future(live.event.wait())
            done, _pending = await asyncio.wait({child, waiter}, return_when=asyncio.FIRST_COMPLETED)
            if child in done:
                out = child.result()
                if out is None:
                    return None, _NOT_BEGUN
                outcome = "done" if out.get("ok") else ("unknown" if out.get("lost") else "not_done")
                return out, ""
            child.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await child
            return None, _CUT_OFF
        except BaseException:
            outcome = "stopped"
            if child is not None:
                child.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(asyncio.gather(child, return_exceptions=True))
            raise
        finally:
            if waiter is not None:
                waiter.cancel()
            _end(call_id)
            await self._publish({"state": "end", "id": call_id, "turn": turn, "program": name, "outcome": outcome})

    @staticmethod
    async def _send(request: dict[str, Any], live: _Live) -> dict[str, Any] | None:
        """Start the child, unless a Stop landed since the action was
        registered (while the border was being shown, or just after): then
        None, and nothing was sent. Read in the same loop step that begins
        the child's launch, so a Stop lands either before it (nothing sent,
        said so) or after the launch began (cut off: it may have happened)."""
        if live.event.is_set() or stopped(live.turn):
            return None
        return await client.act(request, client.ACT_S)

    async def _picture(self, out: dict[str, Any], ctx: ToolContext, turn: str) -> str:
        png = out.get("png")
        if not png or self.artifacts is None:
            return ""
        from ..browser.screenshot import save_capture  # noqa: PLC0415

        try:
            saved = await save_capture(
                self.artifacts, str(png), name=f"desktop/{turn or 'turn'}/{new_id('pic')}",
                filename="window.png", session_id=str(getattr(ctx, "session_id", "") or "") or None,
            )
        except Exception:  # noqa: BLE001 — a picture that could not be kept never fails the action
            log.debug("the picture after a desktop action was not saved", exc_info=True)
            return ""
        return saved.abs_path

    async def _save_trace(self, recorder: Any, turn: str) -> None:
        if self.artifacts is None:
            return
        try:
            body = recorder.to_json()
            await asyncio.to_thread(
                self.artifacts.save, f"desktop/{turn or 'turn'}/trace", body, kind="trace", filename="trace.json"
            )
        except Exception:  # noqa: BLE001 — the trace never fails the action
            log.debug("the desktop trace was not saved", exc_info=True)


_CONTROL = {"type": "string", "description": "The control's id from desktop_look (or its exact name)."}
_PROGRAM = {"type": "string", "description": "The program's name as desktop_look read it (or its window id)."}
_WINDOW = {"type": "string", "description": "The window id, when the program has several (optional)."}


class DesktopPressTool(_ActTool):
    name = "desktop_press"
    action = "press"
    description = (
        "Press a button, a check box, a tab or a menu item in another program's window on this PC "
        "(Windows), through the program's own controls (never with the mouse). Read the window first "
        "with desktop_look in this reply and name the control by its id. The first time for a program "
        "Jarvis asks the user once about acting in it; a press that reads as deleting, sending, paying or "
        "confirming asks every time. The user can stop it at any time."
    )
    input_schema = {
        "type": "object",
        "properties": {"program": _PROGRAM, "window": _WINDOW, "control": _CONTROL},
        "required": ["control"],
    }

    def _words(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        return f"Pressing {str(node.get('name') or 'a control')[:60]}"


class DesktopTypeTool(_ActTool):
    name = "desktop_type"
    action = "set_value"
    description = (
        "Put text in a box (a field) in another program's window on this PC (Windows), replacing what it "
        "holds, through the program's own controls. Read the window first with desktop_look and name the "
        "box by its id. Never a password or other private field. In a Save or Export dialog, type the FULL "
        "path of the file into the file name box: it must be inside this chat's folder, and Iron Jarvis "
        "checks it before typing. Asks once per program about acting."
    )
    input_schema = {
        "type": "object",
        "properties": {"program": _PROGRAM, "window": _WINDOW, "control": _CONTROL,
                       "text": {"type": "string", "description": "The text to put in the box."}},
        "required": ["control", "text"],
    }

    def _check(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        if _private(node):
            return PRIVATE
        from .never import sensitive_field  # noqa: PLC0415

        if sensitive_field(str(node.get("name") or "")):
            return PRIVATE
        if str(node.get("role") or "") not in FIELD_ROLES:
            return NOT_A_FIELD.format(control=str(node.get("name") or node.get("id") or ""))
        if len(str(args.get("text") or "")) > TYPE_MAX:
            return TOO_LONG.format(n=TYPE_MAX)
        return ""

    def _words(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        return f"Typing in {str(node.get('name') or 'a box')[:60]}"

    def _payload(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"value": str(args.get("text") or "")}

    def _door_kwargs(self, args: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        return {"text": str(args.get("text") or "")}

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The typed text is never kept (``browser_type``'s rule): only how
        long it was."""
        out = dict(args or {})
        if "text" in out:
            out["text"] = "***REDACTED***"
            out["chars"] = len(str((args or {}).get("text") or ""))
        return out


class DesktopChooseTool(_ActTool):
    name = "desktop_choose"
    action = "choose"
    description = (
        "Choose an item in a list, a drop-down, a tab strip or a menu in another program's window on this "
        "PC (Windows), through the program's own controls. Read the window first with desktop_look; "
        "`control` is the list (its id), `option` the item's name as the list shows it. Asks once per "
        "program about acting; an item that reads as deleting, sending or paying asks every time."
    )
    input_schema = {
        "type": "object",
        "properties": {"program": _PROGRAM, "window": _WINDOW, "control": _CONTROL,
                       "option": {"type": "string", "description": "The item to choose, by its name."}},
        "required": ["control", "option"],
    }

    def _check(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        if not " ".join(str(args.get("option") or "").split()):
            return NO_OPTION
        return ""

    def _label(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        option = " ".join(str(args.get("option") or "").split())
        return f"{option} ({node.get('name')})" if node.get("name") else option

    def _words(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        option = " ".join(str(args.get("option") or "").split())[:60]
        return f"Choosing {option} in {str(node.get('name') or 'a list')[:40]}"

    def _payload(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"option": " ".join(str(args.get("option") or "").split())}


class DesktopKeyTool(_ActTool):
    name = "desktop_key"
    action = "key"
    description = (
        "Press ONE key in another program's window on this PC (Windows), on the control named (its id from "
        "desktop_look): " + KEY_LIST + ". Sent only after two seconds without the user's own typing or mouse, "
        "and only while that program is in front. Enter in a box asks first (what it submits is not known)."
    )
    input_schema = {
        "type": "object",
        "properties": {"program": _PROGRAM, "window": _WINDOW, "control": _CONTROL,
                       "key": {"type": "string", "description": "One key: " + KEY_LIST + "."}},
        "required": ["control", "key"],
    }

    def _key(self, args: dict[str, Any]) -> str:
        return KEYS.get(" ".join(str(args.get("key") or "").split()).casefold(), "")

    def _check(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        return "" if self._key(args) else NO_KEY

    def _words(self, args: dict[str, Any], node: dict[str, Any]) -> str:
        return f"Pressing {self._key(args)}"

    def _payload(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"key": self._key(args)}

    def _door_kwargs(self, args: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        return {"key": self._key(args)}


def acting_tools(
    programs: DesktopPrograms | None, event_bus: Any = None, *, config: Any = None, artifacts: Any = None
) -> list[Tool]:
    return [
        cls(programs, event_bus, config=config, artifacts=artifacts)
        for cls in (DesktopPressTool, DesktopTypeTool, DesktopChooseTool, DesktopKeyTool)
    ]


__all__ = [
    "ACT_TOOLS", "DesktopChooseTool", "DesktopKeyTool", "DesktopPressTool", "DesktopTypeTool", "EVENT_ACTING",
    "KEYS", "acting_tools", "check_save_path", "dialog_title", "file_dialog", "remember_look", "running",
    "stop", "stopped",
]
