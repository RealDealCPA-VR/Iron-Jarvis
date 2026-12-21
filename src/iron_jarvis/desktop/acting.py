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
   after the keyboard is put on the control; the box's text must BE that
   path, compared by ``dialogs.box_key`` on both sides, because the dialog
   uses the text: :func:`check_save_path` ``as_is``); nothing else is done in it but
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
import re
import stat
import threading
import time
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any

from ..core import pathcase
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
    "The file name box needs the FULL path of the file, starting with its drive letter (like C:\\), in a "
    "folder inside {folder}, so Iron Jarvis can check where it goes before anything is saved or opened."
)
#: A chat whose folder is on the network: a share, a drive mapped to one, a
#: link to one (:func:`_folder_kind` ``"network"``). Every path is refused,
#: in these words and no others: nothing follows them (:func:`_then`; 35-b
#: review round 10). H-15: no longer said of a folder on THIS PC reached by
#: a share or a device name, or of a WSL folder (the two below), and true
#: of a share whose computer Jarvis cannot tell is this one (by its address).
ON_THE_NETWORK = (
    "This chat's folder ({folder}) is on the network (a folder shared over the network, like \\\\server\\share, "
    "or a network drive), and Jarvis does not yet type a file's path into a Save or Open dialog, or save or "
    "open through one, for a folder on the network. Nothing was typed or pressed. Save or open the file "
    "yourself, or open the chat in a folder on this PC."
)
#: H-15: a chat whose folder reaches THIS PC itself through a share
#: (``\\localhost\C$``, ``\\127.0.0.1\...``, ``\\<this PC's name>\...``) or a
#: device name (``\\?\C:\``, ``\\.\C:\``, ``\??\C:\``, ``\\?\Volume{...}\``).
THIS_PC_FOLDER = (
    "This chat's folder ({folder}) reaches this PC itself through a share or a device name (like "
    "\\\\localhost\\C$ or \\\\?\\C:\\), and Jarvis types a file's path into a Save or Open dialog, or saves or "
    "opens through one, only for a chat whose folder is written the way it is on this PC, from its drive letter "
    "(like C:\\Work). Nothing was typed or pressed. Open the chat in that folder by its drive letter (choose "
    "the folder again; for a drive with no letter, by the folder it is mounted in), or save or open the file "
    "yourself."
)
#: H-15 review: a chat whose folder is WRITTEN from a drive letter but leads
#: to this PC's own folder through a share: a network drive mapped to
#: ``\\localhost\C$`` or to this PC's own name, or a linked folder that
#: leads to one. Choosing the same folder again would give the same refusal,
#: so the words say where it leads and to choose that folder instead.
THIS_PC_SHARE = (
    "This chat's folder ({folder}) leads to a folder on this PC through a share (a network drive, or a linked "
    "folder, that leads to a share like \\\\localhost\\C$), and Jarvis types a file's path into a Save or Open "
    "dialog, or saves or opens through one, only for a chat whose folder is on this PC's own drive. Nothing was "
    "typed or pressed. Open the chat in the folder it leads to, chosen on this PC's own drive and not through the "
    "network drive or the link, or save or open the file yourself."
)
#: H-15: a chat whose folder is a Linux folder (WSL: ``\\wsl$\...``,
#: ``\\wsl.localhost\...``, or a drive mapped to one, or a link to one: so its
#: advice never names an example folder the chat may already be in).
LINUX_FOLDER = (
    "This chat's folder ({folder}) is a Linux folder (WSL), and Jarvis does not type a file's path into a Save "
    "or Open dialog, or save or open through one, for a Linux folder. Nothing was typed or pressed. Save or "
    "open the file yourself, or open the chat in a folder on this PC's own drive (one that is not a Linux "
    "folder, or a network drive or a link that leads to one)."
)
#: Each kind of chat folder :func:`check_save_path` refuses every path in,
#: and its words (:func:`_folder_kind`).
FOLDER_WORDS = {"network": ON_THE_NETWORK, "this_pc": THIS_PC_FOLDER, "this_pc_share": THIS_PC_SHARE,
                "linux": LINUX_FOLDER}
_AFTER_THE_FOLDER = tuple(w.split("{folder}", 1)[1] for w in FOLDER_WORDS.values())
#: A commit of box text that is not, letter for letter (but for the folding
#: in ``dialogs.box_key``), the path that was checked (35-b review round 9).
NOT_THE_CHECKED_PATH = (
    "The file name box holds {path}, which leads to {other} through a linked folder, a short name or a dot "
    "or a space at the end of a name, so a Save or Open dialog given that text may use another place."
)
OUTSIDE = (
    "In a Save, Export or Open dialog Jarvis uses files only inside this chat's folder ({folder}), and "
    "{path} is not in it. Name a file inside that folder, or open a chat in the folder it belongs in. To "
    "open or save a file anywhere else, pick it in the dialog yourself."
)
PROTECTED = "{path} is in one of Iron Jarvis's own protected folders, so Jarvis does not save there."
#: A path whose text a Save or Open dialog reads as ANOTHER file than it
#: names (35-b review rounds 7 and 8; :func:`_not_as_named`, by what Windows
#: and the dialog do, not by a list of endings).
#: The floor of file types Windows treats as a pointer to another place, on
#: every PC (on Windows the registry is read too: :func:`_shell_kind`).
SHORTCUT_ENDINGS = (".lnk", ".url", ".pif", ".website", ".appref-ms")
SHORTCUT = (
    "{path} goes through a shortcut ({part}): a Save or Open dialog follows a shortcut to the file or folder "
    "it points to, which can be outside this chat's folder, so Jarvis does not use it. Name the file itself, "
    "through real folders."
)
#: File types whose registry read may fail without a refusal (plainly
#: ordinary documents, pictures and sounds; every other type is refused when
#: its read fails).
PLAIN_TYPES = frozenset({
    ".txt", ".csv", ".md", ".json", ".xml", ".html", ".htm", ".pdf", ".rtf", ".doc", ".docx", ".xls", ".xlsx",
    ".ppt", ".pptx", ".odt", ".ods", ".odp", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".svg",
    ".mp3", ".wav", ".mp4",
})
#: Reparse points that keep the file where it is (a cloud file such as
#: OneDrive's, a deduplicated or compressed file): every other one, on the
#: file or on a file a dialog may add an ending to, is refused.
SAME_FILE_TAGS = frozenset({0x80000013, 0x80000017})  # deduplicated, compressed (WOF)
CLOUD_TAG, CLOUD_MASK = 0x9000001A, 0xFFFF0FFF  # IO_REPARSE_TAG_CLOUD and CLOUD_1 ... CLOUD_F
#: The most entries of one folder read to find the files a dialog may add an
#: ending to (:func:`_last_part`); a bigger folder is refused, the safe side.
SCAN_MAX = 50_000
STREAM = (
    "{path} has a colon (:) after the drive, which Windows reads as a hidden part of a file, not a file of "
    "its own, so Jarvis does not use it. Name the file without one."
)
NOT_AS_WRITTEN = (
    "Windows reads {path} as {other}, which is not the file the path names, so Jarvis does not use it. "
    "Name the file without a dot or a space at the end of a name, and not with a name Windows keeps for a "
    "device (like NUL)."
)
#: H-15: the path to type, as Windows gives it back, starts with two
#: backslashes (``\\?\``: a long path); NOT_AS_WRITTEN's advice is not it.
LONG_FORM = (
    "Windows gives {path} back only as {other}, a long form that starts with two backslashes, which a Save or "
    "Open dialog may not read as that file, so Jarvis does not use it. Name a file with a shorter path, or pick "
    "it in the dialog yourself."
)
SETTING_NAME = (
    "{path} has a percent sign (%), which a Save or Open dialog can read as the start of a name it replaces "
    "with a folder of this PC (like %TEMP%), so it may not be the file the path names. Name the file without "
    "one."
)
CHARACTER = (
    "{path} has {char}, which no Windows file name holds: a Save or Open dialog reads a double quote as the "
    "start of a list of several files, and * or ? as a filter, so Jarvis does not use it. Name the file "
    "without it."
)
OLDER_PROGRAMS = (
    "{path} has the character {char}, which older programs on this PC read as \"{other}\", so a Save or Open "
    "dialog can hand the program another path than the one named, and Jarvis does not use it. Name the file "
    "without it."
)
JUNCTION = (
    "{path} has a name ending in a dot and braces ({part}), which Windows reads as a special place, not a "
    "folder or file of its own, so Jarvis does not use it. Name the file through ordinary folders."
)
NOT_A_FOLDER = (
    "{path} goes through {part}, which is {what}, not a folder: a Save or Open dialog can read a file there "
    "(like a .zip file or a library) as a folder somewhere else, so Jarvis does not use it. Name the file "
    "through folders that exist (make the folder first if it is new)."
)
LEAVES = (
    "{path} passes through {part}, which is outside this chat's folder ({folder}): a link that leads out of "
    "it, or a .. above it. A Save or Open dialog would go through that place, so Jarvis does not use it. Name "
    "the file by its full path through folders inside the chat's folder."
)
CUSTOMISED = (
    "{path} goes through the folder {part}, which holds a desktop.ini file: Windows can show a folder "
    "customised that way as another place, so a Save or Open dialog may not use the folder the path names, "
    "and Jarvis does not use it. Name a file in a folder without one, or pick the file in the dialog yourself."
)
FILE_FOLDER = (
    "{path} names a kind of file ({part}) Windows opens as a folder, like a .zip file or a library, so a Save "
    "or Open dialog would go into it instead of using it as a file, and Jarvis does not use it. Pick it in "
    "the dialog yourself."
)
TYPE_UNREAD = (
    "Iron Jarvis could not read what Windows does with {ext} files, so it cannot tell whether a Save or Open "
    "dialog uses {path} as a file, and it does not use it. Pick it in the dialog yourself."
)
NOT_A_FILE = (
    "{path} is already there on this PC as {what}, not an ordinary file, so a Save or Open dialog would not "
    "use it as the file it names, and Jarvis does not use it. Name another file."
)
MAY_ADD = (
    "A Save or Open dialog may add an ending (like .txt) to the name in {path}, and {other} is already there "
    "as {what}, so Jarvis does not use it. Name the file with its ending, or another file."
)
FOLDER_UNREAD = (
    "Iron Jarvis could not read the folder {folder} whole{why}, so it cannot tell whether a Save or Open "
    "dialog would use another file there, and it does not use it. Pick the file in the dialog yourself."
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
#: H-15: the desktop app did not say its Stop button and Stop key are up
#: (``POST /desktop/acting/shown``) within :data:`STOP_SHOWN_S` of the start
#: frame: no desktop app (a chat in a plain browser tab, the app's window
#: closed to the tray), or it could not show them. Nothing is done then.
#: 35-c: a saved task's step is shown by the desktop app with or without a
#: window (:func:`task_steps`); a run says its own words then
#: (``replay.NO_STOP_IN_RUN``).
NO_STOP = (
    "Nothing was done in {name}: Jarvis acts in a program's window only while the Iron Jarvis app on this PC "
    "is open to show its Stop Jarvis button and Stop key, and they did not come up in time, so make sure the "
    "Iron Jarvis app is open and ask again."
)
#: How long the start frame waits for the desktop app to say the Stop
#: control is up (seconds; the tests' seam).
STOP_SHOWN_S = 6.0
#: 35-c: how long a saved task's step waits for it. Nobody waits on that
#: reply, and the desktop app may have no window open (closed to the tray,
#: or not opened since sign-in): it then learns of the step from ``GET
#: /desktop/acting/tasks`` (:func:`task_steps`), which it reads every few
#: seconds, not from a page (the tests' seam).
STOP_SHOWN_TASK_S = 20.0
#: Why the door to the child sent nothing, or cut the action off
#: (:meth:`_ActTool._go`).
_EMERGENCY = "emergency"
_NOT_BEGUN = "not_begun"
_CUT_OFF = "cut_off"
_NO_STOP = "no_stop"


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


#: H-15: the actions whose start frame waits for the desktop app to say its
#: Stop button and Stop key are up (:func:`stop_shown`).
_SHOWN: dict[str, tuple[asyncio.Event, asyncio.AbstractEventLoop]] = {}
#: 35-c: each of those actions' start frame (what the desktop app draws),
#: written and taken away with its :data:`_SHOWN` entry.
_FRAMES: dict[str, dict[str, Any]] = {}
#: What of a start frame the desktop app is given by :func:`task_steps`.
_FRAME_KEYS: tuple[str, ...] = ("id", "program", "rect", "point", "words")


def _await_shown(call_id: str, frame: dict[str, Any] | None = None) -> asyncio.Event:
    """Register ``call_id``'s wait for the Stop control BEFORE its start
    frame goes out, so an answer that comes at once is not lost, and keep
    the frame for :func:`task_steps`."""
    event = asyncio.Event()
    with _STATE:
        _SHOWN[call_id] = (event, asyncio.get_running_loop())
        if frame is not None:
            _FRAMES[call_id] = {k: frame.get(k) for k in (*_FRAME_KEYS, "turn")}
    return event


def task_steps(turns: Any) -> list[dict[str, Any]]:
    """35-c: the actions under way in ``turns`` (the turns saved tasks' runs
    act in, ``replay.task_turns``), each with its start frame and whether it
    still waits for the Stop control (``waiting``). ``GET
    /desktop/acting/tasks``: the desktop app reads it with or without a
    window open, so a run with nobody there gets its Stop button and key when
    no page is there to hear ``desktop.acting``. A chat's actions are never
    listed (a chat with no app window still acts in none, H-15). Thread
    safe, no I/O."""
    want = {str(t) for t in (turns or ()) if t}
    out: list[dict[str, Any]] = []
    if not want:
        return out
    with _STATE:
        for call_id, (event, _loop) in _SHOWN.items():
            frame = _FRAMES.get(call_id)
            if frame is None or str(frame.get("turn") or "") not in want:
                continue
            out.append({**{k: frame.get(k) for k in _FRAME_KEYS}, "waiting": not event.is_set()})
    return out


def stop_shown(call_id: str) -> bool:
    """The desktop app's word that the Stop button and the Stop key are up
    for the action ``call_id`` (``POST /desktop/acting/shown``, sent by
    ``desktop/main.js`` once it shows them). Wakes the action's wait. Thread
    safe, no I/O. False for an action not waiting (unknown, or over)."""
    with _STATE:
        hit = _SHOWN.get(str(call_id or ""))
    if hit is None:
        return False
    event, loop = hit
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    if here is loop:
        event.set()
    else:
        with contextlib.suppress(RuntimeError):  # a loop that closed
            loop.call_soon_threadsafe(event.set)
    return True


def _reset_for_tests() -> None:
    with _STATE:
        _LOOKS.clear()
        _RUNNING.clear()
        _STOPPED.clear()
        _RECENT.clear()
        _TRACES.clear()
        _SHOWN.clear()
        _FRAMES.clear()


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


#: A name Windows reads as a special place (a shell junction such as
#: ``docs.{450D8FBA-AD25-11D0-98A8-0800361B1103}``, shown as Documents): it
#: ends in a dot and braces, whatever is between them, in any case.
_BRACES_END = re.compile(r"\.\{[^{}\\/]*\}$")
#: Characters no Windows file name holds (a dialog reads a double quote as a
#: list of files, ``*`` and ``?`` as a filter), with the words for each.
_NOT_IN_NAMES = {
    '"': 'a double quote (")', "*": "an asterisk (*)", "?": "a question mark (?)", "<": 'a "<"', ">": 'a ">"',
    "|": 'a "|"',
}


def _shown(text: str) -> str:
    """``text`` with its control characters written out (``\\x09``), for words."""
    return "".join(c if 31 < ord(c) != 127 else f"\\x{ord(c):02x}" for c in text)


def _ansi_reads(ch: str) -> str:
    """What an older program on this PC (one that takes file names in the
    system's ANSI code page: a Save or Open dialog hands it the path in that
    code page) reads for ``ch``, when that is ANOTHER character: Windows'
    "best fit" reads U+FF3C, a full-width backslash, as ``\\`` and U+0101 as
    ``a``. "" when ``ch`` is read as itself or as no character at all (``?``:
    a name no file has). Off Windows "". The seam the tests control."""
    if os.name != "nt":
        return ""
    try:
        ch.encode("mbcs", "strict")
        return ""
    except UnicodeEncodeError:
        pass
    except LookupError:  # pragma: no cover - no such code page here
        return ""
    try:
        got = ch.encode("mbcs", "replace").decode("mbcs", "replace")
    except (UnicodeError, LookupError):  # pragma: no cover - cannot tell: the safe side
        return "another character"
    return "" if set(got) <= {"?"} else got


def _odd_character(text: str) -> str:
    """Why ``text`` (a path without its outer quotes) is not one file's
    name by its characters, or "": a character no Windows file name holds
    (``" * ? < > |``) or a control character; a percent sign (a dialog
    can read ``%NAME%`` as a folder of this PC); a character older programs
    on this PC read as another (:func:`_ansi_reads`)."""
    for ch in text:
        if ch in _NOT_IN_NAMES:
            return CHARACTER.format(path=text, char=_NOT_IN_NAMES[ch])
        if ord(ch) < 32 or ord(ch) == 127:
            return CHARACTER.format(path=_shown(text), char="a control character (like a tab or a new line)")
    if "%" in text:
        return SETTING_NAME.format(path=text)
    for ch in dict.fromkeys(c for c in text if ord(c) > 127):
        other = _ansi_reads(ch)
        if other:
            return OLDER_PROGRAMS.format(path=text, char=ch, other=other)
    return ""


def _shell_kind(ext: str, reg: Any = None) -> str:
    """What THIS PC's registry says a file ending in ``ext`` is to Windows,
    read NOW: ``"folder"`` (its class is a shell folder: a ``ShellFolder``
    key under the class or under the class's CLSID, as for ``.zip``, ``.cab``
    and ``.library-ms``), ``"pointer"`` (the extension's key or its class
    carries ``IsShortcut`` or ``NeverShowExt``, as ``.lnk``, ``.url``,
    ``.website``, ``.appref-ms`` and ``.scf`` do), ``""`` (an ordinary file,
    or a type with no class) or ``"unread"`` (a read failed). Its classes
    are the extension's default one and the user's own choice
    (``UserChoice``, and ``UserChoiceLatest\\ProgId``, where Windows 11
    24H2 and later keep it), all three. ``reg``: the registry module
    (``winreg``; a test gives its own). Off Windows, with none given, "".
    A plain read, never a write, BOUNDED (at most fifteen keys opened: three
    for the extension, four for each class; no listing); callers run it off
    the event loop. The seam the tests control."""
    if not ext:
        return ""
    if reg is None:
        if os.name != "nt":
            return ""
        import winreg as _winreg  # noqa: PLC0415

        reg = _winreg
    winreg: Any = reg
    root = winreg.HKEY_CLASSES_ROOT

    def value(key: Any, name: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, name)[0] or "")[:200]
        except FileNotFoundError:
            return ""

    def flagged(key: Any) -> bool:
        for name in ("IsShortcut", "NeverShowExt"):
            try:
                winreg.QueryValueEx(key, name)
                return True
            except FileNotFoundError:
                continue
        return False

    def has(key: Any, sub: str) -> bool:
        try:
            winreg.CloseKey(winreg.OpenKey(key, sub))
            return True
        except FileNotFoundError:
            return False

    try:
        pointer = False
        classes: list[str] = []
        try:
            with winreg.OpenKey(root, ext) as key:
                pointer = flagged(key)
                classes.append(value(key, ""))
        except FileNotFoundError:
            pass
        # The user's own choice: ``UserChoice``, and ``UserChoiceLatest``
        # (Windows 11 24H2 and later keep the current one there, and the two
        # can differ: 35-b review round 9).
        for chosen in ("UserChoice", "UserChoiceLatest\\ProgId"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows\\CurrentVersion"
                                    f"\\Explorer\\FileExts\\{ext}\\{chosen}") as key:
                    classes.append(value(key, "ProgId"))
            except FileNotFoundError:
                pass
        for name in dict.fromkeys(c for c in classes if c):
            try:
                with winreg.OpenKey(root, name) as key:
                    if has(key, "ShellFolder"):
                        return "folder"
                    pointer = pointer or flagged(key)
                    try:
                        with winreg.OpenKey(key, "CLSID") as sub:
                            clsid = value(sub, "")
                    except FileNotFoundError:
                        clsid = ""
            except FileNotFoundError:
                continue
            if clsid and has(root, f"CLSID\\{clsid}\\ShellFolder"):
                return "folder"
        return "pointer" if pointer else ""
    except OSError:
        return "unread"


def _kind_of(name: str) -> str:
    """What a file named ``name`` is to Windows, as :func:`_shell_kind` says
    (read as Windows keeps the name, without dots or spaces at its end):
    ``"pointer"`` also for every ending in :data:`SHORTCUT_ENDINGS`, on
    every PC; ``"unread"`` only for a type not in :data:`PLAIN_TYPES` (the
    safe side). BLOCKING (the registry)."""
    bare = name.rstrip(" .")
    if bare.casefold().endswith(SHORTCUT_ENDINGS):
        return "pointer"
    ext = os.path.splitext(bare)[1].casefold()
    if not ext:
        return ""
    kind = _shell_kind(ext)
    return "" if kind == "unread" and ext in PLAIN_TYPES else kind


def _type_refusal(text: str, name: str) -> str:
    kind = _kind_of(name)
    if kind == "pointer":
        return SHORTCUT.format(path=text, part=name)
    if kind == "folder":
        return FILE_FOLDER.format(path=text, part=name)
    if kind == "unread":
        return TYPE_UNREAD.format(path=text, ext=os.path.splitext(name.rstrip(" ."))[1])
    return ""


def _within(path: Path, base: Path) -> bool:
    r"""``path`` is ``base`` or inside it, as the disk reads names
    (``core.pathcase.within``, H-15: pathlib's ``str.lower`` took a
    look-alike sibling folder, a Kelvin sign for ``k`` or a Deseret capital
    for its small letter, for the folder itself)."""
    return pathcase.within(path, base)


def _resolved(path: Path) -> "Path | None":
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None  # a link that loops, or one Windows cannot follow


def _folder_refusal(text: str, target: Path, base: Path) -> str:
    """(a) and (c): every folder on the way, as written in ``text`` and as
    it leads (``target``, resolved by ``safe_path``), from the drive down,
    is a folder that exists: never a file a dialog reads as a folder (a
    library, a saved search, a .zip or .cab file) and never missing. Once
    the way as written is inside ``base`` (the chat's folder, or a task's
    scratch folder), no folder after it leads out of it (a link out and a
    link back in, or a ``..`` above it: ``safe_path`` sees only where the
    whole path ends). From ``base`` down, no folder holds a ``desktop.ini``
    (a customised folder, which Windows can show as another place); the
    folders above ``base`` are the user's choice of folder, and Windows
    customises some itself (``C:\\Users``). BLOCKING."""
    raw = Path(text)
    entered = False
    for q in reversed(raw.parents):
        if not os.path.isdir(q):
            what = "a file" if os.path.lexists(q) else "not on this PC"
            return NOT_A_FOLDER.format(path=text, part=q.name or str(q), what=what)
        if q.name not in ("..", "."):
            where = _resolved(q)
            if where is None:
                return NOT_A_FOLDER.format(path=text, part=q.name or str(q), what="a link that cannot be followed")
            inside = _within(where, base)
            if entered and not inside:
                return LEAVES.format(path=text, part=q.name or str(q), folder=str(base))
            entered = entered or inside
        if entered and os.path.lexists(q / "desktop.ini"):
            return CUSTOMISED.format(path=text, part=q.name or str(q))
    for q in reversed(target.parents):
        if not os.path.isdir(q):
            what = "a file" if os.path.lexists(q) else "not on this PC"
            return NOT_A_FOLDER.format(path=text, part=q.name or str(q), what=what)
        if _within(q, base) and os.path.lexists(q / "desktop.ini"):
            return CUSTOMISED.format(path=text, part=q.name or str(q))
    return ""


def _same_file_tag(tag: int) -> bool:
    return tag in SAME_FILE_TAGS or (tag & CLOUD_MASK) == CLOUD_TAG


def _entry_refusal(entry: Any, text: str, own: bool) -> str:
    """(f) for ``entry``, the file the path names (``own``) or a file a
    dialog may add an ending to it to reach: an ordinary file (not a
    folder, not a link or another reparse point but a cloud, deduplicated or
    compressed file's, not a device), on one name only (no hard link), and,
    for the latter, not a pointer or a file Windows opens as a folder."""
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        st = None
    if st is None:
        what = "a file Iron Jarvis could not read"
    else:
        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
        tag = int(getattr(st, "st_reparse_tag", 0) or 0)
        junction = bool(getattr(entry, "is_junction", lambda: False)())
        if entry.is_symlink() or junction or (attrs & 0x400 and not _same_file_tag(tag)):
            what = "a link to another place"
        elif stat.S_ISDIR(st.st_mode):
            what = "a folder"
        elif not stat.S_ISREG(st.st_mode):
            what = "something that is not a file (like a device)"
        else:
            kind = "" if own else _kind_of(entry.name)
            what = {"pointer": "a shortcut", "folder": "a kind of file Windows opens as a folder",
                    "unread": "a kind of file Iron Jarvis could not check"}.get(kind, "")
            if not what:
                try:
                    links = os.stat(entry.path).st_nlink
                except OSError:
                    links = 2  # cannot tell: the safe side
                if links > 1:
                    if own:
                        return HARD_LINK.format(path=text)
                    what = "a file that is also somewhere else on this PC (a hard link)"
    if not what:
        return ""
    if own:
        return NOT_A_FILE.format(path=text, what=what)
    return MAY_ADD.format(path=text, other=entry.path, what=what)


def _last_part(text: str, target: Path) -> str:
    """(d) and (f), and the files a dialog may reach by adding an ending: the
    file's type, by its name as written and as resolved (a short 8.3 name is
    the long one's type), is not a pointer or a file Windows opens as a
    folder (:func:`_kind_of`); in its folder, the file itself, if it is
    there, and every file named like it with one more ending (``report`` and
    ``report.txt``: a dialog adds the program's ending to a name without
    one, or with one Windows does not know) are ordinary files
    (:func:`_entry_refusal`). BLOCKING (reads the folder, at most
    :data:`SCAN_MAX` entries)."""
    names = list(dict.fromkeys(n for n in (target.name, Path(text).name) if n))
    for name in names:
        why = _type_refusal(text, name)
        if why:
            return why
    # ``casefold`` here, not the disk's own fold (``core.pathcase``): it
    # reads every two names the disk reads as one as one too, and more, so
    # no entry the disk opens by the name is skipped (H-15, pinned by
    # ``test_leap35b_h15.py``); a look-alike it also reads is checked too.
    keys = {n.casefold() for n in names}
    try:
        with os.scandir(target.parent) as entries:
            for k, entry in enumerate(entries):
                if k >= SCAN_MAX:
                    return FOLDER_UNREAD.format(folder=str(target.parent),
                                                why=f" (it holds more than {SCAN_MAX:,} files and folders)")
                low = entry.name.casefold()
                own = low in keys
                if not own and not any(low.startswith(key + ".") for key in keys):
                    continue
                why = _entry_refusal(entry, text, own)
                if why:
                    return why
    except OSError:
        return FOLDER_UNREAD.format(folder=str(target.parent), why="")
    return ""


def _part_refusal(text: str, parts: "list[str]") -> str:
    """(b) and the floor of (d) on each of ``parts`` (read as Windows keeps
    a name, without dots or spaces at its end): a name ending in a dot and
    braces (a shell junction), a name ending like a shortcut. Pure."""
    for part in parts:
        bare = part.rstrip(" .")
        if _BRACES_END.search(bare):
            return JUNCTION.format(path=text, part=part)
        if bare.casefold().endswith(SHORTCUT_ENDINGS):
            return SHORTCUT.format(path=text, part=part)
    return ""


def _not_as_named(target: Path, root: Path, text: str = "", base: "Path | None" = None) -> str:
    """Why a Save or Open dialog given ``text`` (the path as written; the
    resolved ``target`` is what Jarvis types, and ``safe_path`` already
    resolved ``..``, a junction, a symbolic link and a short 8.3 name and
    kept the end inside the chat's folder ``root``, or a task's scratch
    folder ``base``) would use ANOTHER place than the file it names; ""
    when it would not (35-b review rounds 7 and 8). By what Windows and the
    dialog do, as written and as resolved: (b) a name ending in a dot and
    braces, anywhere on the way (a shell junction), and a name ending like
    a shortcut (:data:`SHORTCUT_ENDINGS`); (a) and (c), the folders on the
    way (:func:`_folder_refusal`); Windows' own reading of the text
    (``os.path.abspath`` is ``GetFullPathNameW`` on Windows) when it differs:
    a dot or a space dropped at the end of a name, a name this Windows keeps
    for a device (``NUL``; ``CON`` and ``COM1`` too on older versions), a
    long-path prefix; (e) and (h), the characters of the path Jarvis types
    (:func:`_odd_character`; the text's own were read before ``safe_path``:
    a link to a folder named with a percent sign puts one in the box only
    when the resolved path is typed); (d) and (f), the file itself and the
    files a dialog may add an ending to it to reach (:func:`_last_part`).
    BLOCKING."""
    typed = str(target)
    text = text or typed
    base = base or root
    why = _part_refusal(text, [*Path(text).parts[1:], *target.parts[1:]])
    if why:
        return why
    why = _folder_refusal(text, target, base)
    if why:
        return why
    if os.name == "nt":
        if typed.startswith(("\\\\", "//")):
            # resolve() gave the path back in its long form (``\\?\``): its
            # own words, not NOT_AS_WRITTEN's advice (H-15).
            return LONG_FORM.format(path=text, other=typed)
        other = os.path.abspath(typed)
        if pathcase.fold(other) != pathcase.fold(typed):
            return NOT_AS_WRITTEN.format(path=typed, other=other)
    why = _odd_character(typed)
    if why:
        return why
    return _last_part(text, target)


#: A full path from a drive letter (``C:\`` or ``C:/``), the only text a
#: Windows file name box holds that names ONE place whoever reads it: with no
#: drive (``\Users\x``) each reader uses its own current drive, ``C:x`` that
#: drive's current folder, and ``\\host``, ``//host``, ``\\?\``, ``\\.\`` and
#: ``\??\`` are another computer, a device or a long-path prefix.
_FROM_A_DRIVE = re.compile(r"[A-Za-z]:[\\/]")


def _from_a_drive(text: str) -> bool:
    """Whether ``text`` starts as a full path from a drive letter (on
    Windows; elsewhere, where only the tests run, from the root and not
    ``//``). Pure."""
    if os.name == "nt":
        return bool(_FROM_A_DRIVE.match(text))
    return text.startswith("/") and not text.startswith("//")


#: H-15: what a chat's folder written with two slashes (or the object
#: prefix ``\??\``) reaches, BY ITS TEXT, so nothing is opened and no
#: computer is connected to (:func:`_spelled_kind`). Each kind has its own
#: words (:data:`FOLDER_WORDS`); 35-b's one ``_SHARE`` pattern called them
#: all "on the network".
_UNC_PREFIX = re.compile(r"\\\\[?.]\\UNC\\([^\\]*)|\\\?\?\\UNC\\([^\\]*)", re.IGNORECASE)
_NETWORK_DEVICE = re.compile(r"\\\\[?.]\\GLOBALROOT\\Device\\(?:Mup|LanmanRedirector|WebDavRedirector)\\(.*)",
                             re.IGNORECASE)
_DEVICE_PREFIX = re.compile(r"\\\\[?.]\\|\\\?\?\\")
_SERVER = re.compile(r"\\\\([^\\]*)")
#: A share's computer names that are THIS PC whatever it is called.
_THIS_PC_HOSTS = frozenset({"localhost", "localhost.localdomain", "::1", "[::1]", "0--1.ipv6-literal.net"})
_LOOPBACK = re.compile(r"127(?:\.\d{1,3}){3}")
#: WSL's own share names.
_LINUX_HOSTS = frozenset({"wsl$", "wsl.localhost"})
_DRIVE_REMOTE = 4  # GetDriveTypeW: a drive mapped to a folder on the network


def _this_pc_names() -> set[str]:
    """The names a share on THIS PC may be written with: ``localhost``, the
    loopback addresses, this PC's own name (``COMPUTERNAME``, the host
    name). Read from this PC alone: no name is looked up on the network.
    The tests' seam."""
    import socket  # noqa: PLC0415

    names = set(_THIS_PC_HOSTS)
    with contextlib.suppress(OSError):
        names.add(socket.gethostname())
    names.add(os.environ.get("COMPUTERNAME", ""))
    return {n.casefold().rstrip(".") for n in names if n}


def _host_kind(host: str) -> str:
    """``"linux"`` for WSL's share, ``"this_pc"`` for a name of this PC,
    else ``"network"`` (another computer, or one Jarvis cannot tell is this
    one: a share is reached over the network either way). Pure but for
    :func:`_this_pc_names`."""
    name = host.split("@", 1)[0].casefold().rstrip(".")  # WebDAV: server@SSL@port
    if name in _LINUX_HOSTS:
        return "linux"
    if name and (name in _this_pc_names() or _LOOPBACK.fullmatch(name)):
        return "this_pc"
    return "network"


def _spelled_kind(text: str) -> str:
    r"""What a path reaches by its text alone (H-15): ``"network"``,
    ``"this_pc"`` or ``"linux"`` for a share (``\\server\share``,
    ``//server/share``, ``\\?\UNC\server\share``, ``\??\UNC\...``, a
    redirector's device path) by its computer's name (:func:`_host_kind`);
    ``"device"`` for this PC reached by a device name (``\\?\C:\``,
    ``\\.\C:\``, ``\??\C:\``, ``\\?\Volume{...}\``); "" for anything else
    (a path from a drive letter). Opens nothing. Pure."""
    t = str(text).replace("/", "\\")
    m = _UNC_PREFIX.match(t)
    if m:
        return _host_kind(m.group(1) if m.group(1) is not None else m.group(2))
    m = _NETWORK_DEVICE.match(t)
    if m:
        # A redirector's own device path: its computer is the first part
        # that is not one of the redirector's ``;`` parts.
        host = next((p for p in m.group(1).split("\\") if not p.startswith(";")), "")
        return _host_kind(host)
    if _DEVICE_PREFIX.match(t):
        return "device"
    m = _SERVER.match(t)
    if m:
        return _host_kind(m.group(1))
    return ""


def _drive_kind(drive: str) -> str:
    """``"network"`` when Windows says the drive letter ``drive`` (``Z:``)
    is mapped to a folder on the network, else "" (no answer is "": the
    other checks then judge the path). Opens no file and connects to
    nothing; off Windows always "". The tests' seam."""
    if os.name != "nt":
        return ""
    try:
        import ctypes  # noqa: PLC0415

        kind = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return ""
    return "network" if kind == _DRIVE_REMOTE else ""


def _drive_target(drive: str) -> str:
    r"""The share a network drive ``drive`` (``Z:``) is mapped to
    (``\\server\share``), as Windows keeps it (``WNetGetConnectionW``: reads
    the mapping, connects to nothing); "" when it cannot tell, or off
    Windows. The tests' seam (H-15)."""
    if os.name != "nt":
        return ""
    try:
        import ctypes  # noqa: PLC0415

        size = ctypes.c_ulong(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        rc = ctypes.windll.mpr.WNetGetConnectionW(drive, buf, ctypes.byref(size))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return ""
    return str(buf.value) if rc == 0 else ""


def _folder_kind(folder: Path) -> str:
    r"""Why no path in the chat's folder ``folder`` can be used in a Save or
    Open dialog, as a key of :data:`FOLDER_WORDS`; "" when it can be checked.
    As WRITTEN (nothing opened): a share by its computer (:func:`_spelled_kind`:
    ``"network"``, ``"this_pc"`` for ``\\localhost\C$`` or this PC's own name,
    ``"linux"`` for WSL), this PC by a device name (``"this_pc"``), a drive
    letter mapped to a share (:func:`_drive_kind`, then the share it names,
    :func:`_drive_target`, judged the same way, a share of this PC being
    ``"this_pc_share"``: ``"network"`` when it cannot tell). As RESOLVED (a
    link to a share: ``resolve()`` gives the share): a share by its computer
    (this PC's: ``"this_pc_share"``); a long form of this PC's own drive (``\\?\C:\``,
    a long path) is not judged here (the path to type is, :data:`LONG_FORM`).
    BLOCKING (resolves the folder, but not one written as a share, a device
    name or on a network drive). H-15: 35-b's ``_on_the_network`` called each
    kind "on the network"; every folder it refused is refused here too."""
    text = str(folder)
    kind = _spelled_kind(text)
    if kind:
        return "this_pc" if kind == "device" else kind
    if re.match(r"[A-Za-z]:", text) and _drive_kind(text[:2]) == "network":
        mapped = _spelled_kind(_drive_target(text[:2]))
        return {"this_pc": "this_pc_share", "linux": "linux"}.get(mapped, "network")
    try:
        resolved = str(folder.resolve())
    except OSError:
        return ""
    kind = _spelled_kind(resolved)
    # Written from a drive letter, so a share of this PC is reached through
    # a link: :data:`THIS_PC_SHARE` (H-15 review), never "by its drive letter".
    return {"device": "", "this_pc": "this_pc_share"}.get(kind, kind)


def approved_network_roots(ctx: Any) -> tuple[str, ...]:
    """Explicitly allowlisted firm network share roots for Save/Open dialogs,
    read from ``ctx.approved_network_roots`` and/or
    ``ctx.config.approved_network_save_roots``. Empty unless the user/firm
    explicitly opted in."""
    seen: list[str] = []
    sources = (
        getattr(ctx, "approved_network_roots", None),
        getattr(getattr(ctx, "config", None), "approved_network_save_roots", None),
    )
    for src in sources:
        if not src or isinstance(src, (str, bytes)):
            continue
        for item in src:
            s = str(item or "").strip()
            if s and s not in seen:
                seen.append(s)
    return tuple(seen)


def _norm_network_text(raw: str) -> str:
    """Normalize slashes on a network/drive path without opening the network.
    Preserves a leading UNC ``\\\\`` and strips trailing slashes except on a
    bare drive root."""
    t = str(raw or "").strip().replace("/", "\\")
    if t.startswith("\\\\"):
        body = re.sub(r"\\+", "\\\\", t[2:]).rstrip("\\")
        return "\\\\" + body if body else ""
    t = re.sub(r"\\+", "\\\\", t)
    if len(t) > 3:
        t = t.rstrip("\\")
    return t


def _valid_approved_network_root(raw: str) -> str:
    """Return the normalized firm network root if ``raw`` names a concrete
    network share (``\\\\server\\share...``) or a mapped network drive
    (``Z:\\...``) that is NOT this PC and NOT WSL/Linux; else ``""``."""
    norm = _norm_network_text(raw)
    if not norm:
        return ""
    if _DEVICE_PREFIX.match(norm) or _UNC_PREFIX.match(norm) or _NETWORK_DEVICE.match(norm):
        return ""
    if norm.startswith("\\\\"):
        if _spelled_kind(norm) != "network":
            return ""
        parts = [p for p in norm[2:].split("\\") if p]
        # Require at least \\server\share (never bare \\server).
        if len(parts) < 2:
            return ""
        return norm
    if re.match(r"^[A-Za-z]:\\", norm):
        if _drive_kind(norm[:2]) != "network":
            return ""
        mapped = _spelled_kind(_drive_target(norm[:2]))
        if mapped in ("this_pc", "linux"):
            return ""
        return norm
    return ""


def _network_root_match(folder: Path, ctx: Any) -> str:
    """Return the matched allowlisted firm network root when ``folder`` is a
    genuine network workspace inside one of ``approved_network_roots(ctx)``,
    else ``""``. Never matches ``this_pc``, ``this_pc_share``, or ``linux``."""
    roots = approved_network_roots(ctx)
    if not roots:
        return ""
    folder_norm = _norm_network_text(str(folder))
    if not folder_norm:
        return ""
    if _DEVICE_PREFIX.match(folder_norm) or _UNC_PREFIX.match(folder_norm) or _NETWORK_DEVICE.match(folder_norm):
        return ""
    ws_win = PureWindowsPath(folder_norm)
    for raw_root in roots:
        root_norm = _valid_approved_network_root(raw_root)
        if not root_norm:
            continue
        root_win = PureWindowsPath(root_norm)
        if pathcase.within(ws_win, root_win):
            return root_norm
    return ""


def is_approved_network_workspace(ctx: Any) -> bool:
    """True when ``ctx.workspace`` is a network folder explicitly matched by
    an approved firm network root (so Save/Open dialogs run through the
    explicit network-path approval gate instead of the hard block)."""
    workspace = Path(getattr(ctx, "workspace", None) or ".")
    return _folder_kind(workspace) == "network" and bool(_network_root_match(workspace, ctx))


def _check_network_save_path(
    ctx: Any,
    workspace: Path,
    raw: str,
    matched_root: str,
    *,
    as_is: bool = False,
) -> tuple[str, str]:
    """Validate a Save/Open path inside an explicitly approved firm network
    workspace without connecting to arbitrary shares. Preserves every character,
    shortcut, junction, ADS, traversal, protected-folder, task-scope, and
    ``as_is`` check."""
    from ..core.fs_policy import is_protected_path  # noqa: PLC0415

    folder = str(workspace)
    folder_norm = _norm_network_text(folder)
    text = D.unquote(raw)
    if not text:
        return "", FULL_PATH.format(folder=folder)
    ws_is_unc = folder_norm.startswith("\\\\")
    norm_text = _norm_network_text(text)
    if _DEVICE_PREFIX.match(norm_text) or _UNC_PREFIX.match(norm_text) or _NETWORK_DEVICE.match(norm_text):
        return "", OUTSIDE.format(folder=folder, path=text)
    if ws_is_unc:
        if not norm_text.startswith("\\\\") or _spelled_kind(norm_text) != "network":
            return "", OUTSIDE.format(folder=folder, path=text)
        unc_parts = [p for p in norm_text[2:].split("\\") if p]
        if len(unc_parts) < 2:
            return "", OUTSIDE.format(folder=folder, path=text)
    else:
        if not _from_a_drive(text):
            return "", FULL_PATH.format(folder=folder)
    why = _odd_character(text)
    if why:
        return "", why
    # Reject any "." or ".." path segment explicitly on network paths (no
    # traversal out of the chat's folder).
    raw_segments = [seg for seg in text.replace("/", "\\").split("\\") if seg]
    if any(seg in (".", "..") for seg in raw_segments):
        return "", OUTSIDE.format(folder=folder, path=text)
    target_win = PureWindowsPath(norm_text)
    ws_win = PureWindowsPath(folder_norm)
    root_win = PureWindowsPath(matched_root)
    rel_parts = list(target_win.parts[1:])
    why = _part_refusal(text, rel_parts)
    if why:
        return "", why
    if any(":" in part for part in rel_parts):
        return "", STREAM.format(path=text)
    if not pathcase.within(target_win, ws_win) or not pathcase.within(target_win, root_win):
        return "", OUTSIDE.format(folder=folder, path=text)
    if len(target_win.parts) <= len(ws_win.parts):
        return "", FULL_PATH.format(folder=folder)
    why = _type_refusal(text, target_win.name)
    if why:
        return "", why
    target_path = Path(norm_text)
    if is_protected_path(target_path):
        return "", PROTECTED.format(path=norm_text)
    scope = getattr(ctx, "task_scope", None)
    if scope is not None:
        from ..deliverables.scope import refusal_for  # noqa: PLC0415

        words = refusal_for(scope, "desktop_type", target_path)
        if words:
            return "", words
    if as_is and D.box_key(text) != D.box_key(norm_text):
        return "", NOT_THE_CHECKED_PATH.format(path=text, other=norm_text)
    return norm_text, ""


def check_save_path(ctx: Any, raw: str, *, as_is: bool = False) -> tuple[str, str]:
    """``(full path, "")`` when ``raw`` is a full path this chat may write
    (its folder; a task's own limits; never Iron Jarvis's protected
    folders) and a file dialog given it uses the file it names (its
    characters, :func:`_odd_character`; never a stream of a file,
    :data:`STREAM`; :func:`_not_as_named`), else ``("", refusal)``. Read
    without the white space at its ends and one pair of quotes around it
    (``dialogs.unquote``, as the acting child reads the box). Called for a
    path before it is typed and for the box's text before a commit, so
    every check is made on the files as they are THEN. The full path is
    what the child is given as checked, always: typed into the box, or the
    path the box must hold for a commit.

    The text is the place (35-b review round 9): it must be a full path from
    a drive letter (:func:`_from_a_drive`) and one the model's scratch folder
    does not stand in for (``core.model_cwd.remap``, which ``safe_path``
    applies: the text itself is what a dialog uses). ``as_is``: the dialog
    uses the TEXT, a commit of what the box holds, so the text must be the
    full path itself, compared as the child compares it
    (``dialogs.box_key``); a text that reaches its file through a link, a
    short name, or a dot or a space at a name's end is refused
    (:data:`NOT_THE_CHECKED_PATH`). A chat whose folder is on the network,
    or reaches this PC by a share or a device name, or is a Linux folder
    (:func:`_folder_kind`) has every path refused first, in the words of its
    kind (:data:`FOLDER_WORDS`; 35-b review round 10, H-15) — EXCEPT when the
    folder is a genuine firm network share explicitly matched by
    :func:`approved_network_roots`, in which case :func:`_check_network_save_path`
    validates the path strictly and :meth:`_ActTool.execute` gates it behind
    an explicit once-only approval card naming the exact network path.
    BLOCKING (resolves the path, reads the folders on the way and the registry)."""
    from ..core.fs_policy import is_protected_path  # noqa: PLC0415
    from ..core.model_cwd import remap  # noqa: PLC0415
    from ..tools.base import safe_path  # noqa: PLC0415

    workspace = Path(getattr(ctx, "workspace", None) or ".")
    folder = str(workspace)
    kind = _folder_kind(workspace)
    if kind:
        if kind == "network":
            matched_root = _network_root_match(workspace, ctx)
            if matched_root:
                return _check_network_save_path(ctx, workspace, raw, matched_root, as_is=as_is)
        # Fails closed, in the words of its kind: no path can be one there
        # (35-b review round 10; H-15: each kind's true reason).
        return "", FOLDER_WORDS[kind].format(folder=folder)
    text = D.unquote(raw)
    # No drive letter, a drive with no backslash, another computer, a
    # device, a long-path prefix: never one place (:data:`_FROM_A_DRIVE`).
    if not text or not _from_a_drive(text):
        return "", FULL_PATH.format(folder=folder)
    # The text alone first, before anything is opened: its characters, and
    # its names (a junction name, a shortcut ending).
    why = _odd_character(text) or _part_refusal(text, list(Path(text).parts[1:]))
    if why:
        return "", why
    if os.name == "nt" and ":" in os.path.splitdrive(text)[1]:
        # A stream of a file (``x.pdf:hidden``); safe_path refuses it too,
        # in its own words (35-b review round 7).
        return "", STREAM.format(path=text)
    if remap(text, workspace) != text:
        # The model's own scratch folder: safe_path would check the chat's
        # folder in its place, while a dialog uses the scratch folder, which
        # is outside the chat's folder (35-b review round 9).
        return "", OUTSIDE.format(folder=folder, path=text)
    try:
        target = safe_path(workspace, text)
    except PermissionError:
        return "", OUTSIDE.format(folder=folder, path=text)
    root = workspace.resolve()
    if target == root:
        return "", FULL_PATH.format(folder=folder)
    base = root
    if not _within(target, root):
        scratch = getattr(getattr(ctx, "task_scope", None), "scratch", None)
        base = Path(scratch).resolve() if scratch and _within(target, Path(scratch).resolve()) else target.parent
    why = _not_as_named(target, root, text, base)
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
    full = str(target)
    if as_is and D.box_key(text) != D.box_key(full):
        # A commit: the dialog uses the box's text, so the text must BE the
        # path checked (35-b review round 9).
        return "", NOT_THE_CHECKED_PATH.format(path=text, other=full)
    return full, ""


def _then(why: str, tail: str) -> str:
    """A path refusal from :func:`check_save_path` and what follows it:
    ``tail`` (:data:`NOT_TYPED` before typing, :data:`NOT_SAVED` before a
    commit), but nothing after the words for a chat's folder no path can be
    used in (:data:`FOLDER_WORDS`), which say themselves what was not done
    (typing the full path, which :data:`NOT_SAVED` asks for, would be
    refused again). Used at every one of its callers. Pure."""
    return why if why.endswith(_AFTER_THE_FOLDER) else why + tail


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
        network_gate_path = ""
        rule = D.FREE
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
                    return _refused(_then(why, NOT_TYPED), program=name, code="outside")
                if await asyncio.to_thread(is_approved_network_workspace, ctx):
                    network_gate_path = checked
            elif rule == D.COMMIT:
                # The commit saves what the name box holds. What Jarvis last
                # read there (or typed there since, :func:`_note_typed`) is
                # checked NOW, so a Save to a path anywhere else is refused
                # before any card asks about it; the child checks the box
                # again as it is when it acts (6b). The dialog uses the
                # box's TEXT, so the text must be the checked path (as_is).
                commit_full, why = await asyncio.to_thread(check_save_path, ctx, _box_text(seen["nodes"], gov),
                                                           as_is=True)
                if why:
                    return _refused(_then(why, NOT_SAVED), program=name, code="outside")
                if await asyncio.to_thread(is_approved_network_workspace, ctx):
                    network_gate_path = commit_full
        elif self.action == "key" and D.outside(found, idx):
            # The words say whether a file dialog is known to be open, or a
            # part of the window Jarvis could not read only may be one.
            return _refused(D.outside_words(found, idx), program=name, code="dialog_open")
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
        if network_gate_path:
            # Explicitly approved firm network folder: ALWAYS ask once with the
            # exact network path shown before typing or committing.
            verb = "Type network path" if rule == D.PATH else "Save or open on the network"
            why_net = f"{verb} {network_gate_path} in {name}"
            req_net = SimpleNamespace(reason=why_net, once_reason=_risk_door.REASON, id="")
            resolver_net = _risk_door.resolver_for(ctx, None)
            granted_net, tail_net = await _risk_door.consult(
                resolver_net, req_net, ctx, name=self.name,
                args={**self.redact_args(dict(args)), "network_path": network_gate_path},
            )
            if recorder is not None:
                recorder.record_approval("", "approved" if granted_net else "denied", why_net)
            if not granted_net:
                end = tail_net or (
                    _risk_door.NO_RESOLVER_TAIL if resolver_net is None else _risk_door.NOT_ALLOWED_TAIL
                )
                text = f"approval required: {why_net}. Nothing was done in {name}. {end}"
                return _refused(text, program=name, risk=row, status="denied", code="network_approval")
            if rule == D.COMMIT and gov is not None:
                _full, why = await asyncio.to_thread(check_save_path, ctx, _box_text(seen["nodes"], gov),
                                                     as_is=True)
                if why:
                    return _refused(_then(why, NOT_SAVED), program=name, code="outside", risk=row)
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
            if rule == D.COMMIT and gov is not None:
                # The card was open for a while: the box's path is checked
                # again on the folders and files as they are now (35-b review
                # round 8), before the child is asked.
                _full, why = await asyncio.to_thread(check_save_path, ctx, _box_text(seen["nodes"], gov),
                                                     as_is=True)
                if why:
                    return _refused(_then(why, NOT_SAVED), program=name, code="outside", risk=row)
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
            # ``checked`` is ALWAYS the path checked: the one typed, or the
            # one a commit's box text must be (as_is: the text IS that path,
            # 35-b review round 9), never the raw text.
            raw = str(out.get("path") or "")
            typing = self.action == "set_value"
            full, why = await asyncio.to_thread(check_save_path, ctx, raw, as_is=not typing)
            if why:
                tail = NOT_TYPED if typing else NOT_SAVED
                return _refused(_then(why, tail), program=name, code="outside", risk=row)
            if (
                await asyncio.to_thread(is_approved_network_workspace, ctx)
                and D.box_key(full) != D.box_key(network_gate_path)
            ):
                verb = "Type network path" if typing else "Save or open on the network"
                why_net = f"{verb} {full} in {name}"
                req_net = SimpleNamespace(reason=why_net, once_reason=_risk_door.REASON, id="")
                resolver_net = _risk_door.resolver_for(ctx, None)
                granted_net, tail_net = await _risk_door.consult(
                    resolver_net, req_net, ctx, name=self.name,
                    args={**self.redact_args(dict(args)), "network_path": full},
                )
                if recorder is not None:
                    recorder.record_approval("", "approved" if granted_net else "denied", why_net)
                if not granted_net:
                    end = tail_net or (
                        _risk_door.NO_RESOLVER_TAIL if resolver_net is None else _risk_door.NOT_ALLOWED_TAIL
                    )
                    text = f"approval required: {why_net}. Nothing was done in {name}. {end}"
                    return _refused(text, program=name, risk=row, status="denied", code="network_approval")
            request["dialog"] = {**(request.get("dialog") or {}), "checked": full}
            out, how = await self._go(request, turn, target, node, name, doing)
        if how == _EMERGENCY:
            return _refused(EMERGENCY, program=name, outcome="not_done", risk=row)
        if how == _NO_STOP:
            # H-15: the desktop app did not show the Stop button and the Stop
            # key, so nothing was sent (a chat in a plain browser tab).
            return _refused(NO_STOP.format(name=name), program=name, outcome="not_done", risk=row, code="no_stop")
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
        # 35-c: a chat's action is noted for a task it may save (never the
        # text typed); a saved task's own run is not noted again.
        from . import recording, replay  # noqa: PLC0415

        if not replay.in_flight(ctx):
            recording.note(
                ctx, target, node, self.action, option=str(args.get("option") or ""),
                key=str(self._payload(args).get("key") or "") if self.action == "key" else "",
                path_box=self.action == "set_value" and (
                    rule == D.PATH or bool((request.get("dialog") or {}).get("checked"))
                ),
            )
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
            # 35-c: a saved task's run with nobody there acts only in a
            # program the person allowed for that ("may run with nobody
            # there", only ever with act), read here under its lock; it
            # never asks.
            from .replay import nobody_there_refusal  # noqa: PLC0415

            refusal = nobody_there_refusal(ctx, row, name)
            if refusal is not None:
                return refusal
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
        frame = {"state": "start", "id": call_id, "turn": turn, "program": name,
                 "rect": target.get("rect"), "point": point, "words": doing}
        shown = _await_shown(call_id, frame)
        try:
            await self._publish(frame)
            # H-15: nothing is done until the desktop app says its Stop
            # button and Stop key are up (a plain browser tab, or no app,
            # never says it). Read with no await when it already did, so a
            # Stop lands where it did before.
            if not shown.is_set():
                why = await self._stop_control(shown, live)
                if why:
                    outcome = "not_done" if why == _NO_STOP else "stopped"
                    return None, why
            # Emergency stop read again after the start frame and the wait
            # for the Stop control (H-15 review): one switched on meanwhile
            # sends nothing, as one switched on before ``_go`` does.
            if self._emergency():
                outcome = "not_done"
                return None, _EMERGENCY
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
            with _STATE:
                _SHOWN.pop(call_id, None)
                _FRAMES.pop(call_id, None)
            _end(call_id)
            await self._publish({"state": "end", "id": call_id, "turn": turn, "program": name, "outcome": outcome})

    @staticmethod
    async def _stop_control(shown: asyncio.Event, live: _Live) -> str:
        """Wait, at most :data:`STOP_SHOWN_S` (a saved task's step:
        :data:`STOP_SHOWN_TASK_S`), for the desktop app's word that the Stop
        control is up, raced against Stop: "" once it is up,
        :data:`_NOT_BEGUN` for a Stop first, :data:`_NO_STOP` for no word."""
        from .replay import task_turns  # noqa: PLC0415

        wait = STOP_SHOWN_TASK_S if live.turn in task_turns() else STOP_SHOWN_S
        up = asyncio.ensure_future(shown.wait())
        halt = asyncio.ensure_future(live.event.wait())
        try:
            await asyncio.wait({up, halt}, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for f in (up, halt):
                f.cancel()
        if live.event.is_set() or stopped(live.turn):
            return _NOT_BEGUN
        return "" if shown.is_set() else _NO_STOP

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
