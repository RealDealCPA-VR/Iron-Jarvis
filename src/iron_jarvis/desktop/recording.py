"""A task Jarvis did in a program's window while you watched, kept so it can
run on a schedule with nobody there (next leaps 35-c, idea 35).

THE RECORDER. Every action 35-b did in a chat on this PC (``desktop_press``,
``desktop_type``, ``desktop_choose``, ``desktop_key``; :func:`note`, called by
``desktop/acting._ActTool.execute`` only when the action ended done) is noted
here, in memory, for that chat: the program (its file, publisher and name),
the window's title, and the control by its ROLE, its NAME and the program's
own id for it (``aid``); an item chosen by the name the list shows; a key by
its name. NEVER a typed value: a typing step keeps only that it typed, and
where (whether into a Save dialog's file name box). A recorded task's own run
(``desktop/replay``) is never noted again.

SAVING (``desktop_save_task``, from the same chat on this PC): the steps noted
since the last save, or the newest few, are written to
``<home>/desktop_tasks/<folder>/steps.json`` (:data:`STEPS_FILE`; the folder is
:func:`folder_name`'s, one per name) with

* the text each typing step types every time, said by the person for the
  saved task (``always_type``), checked as 07-b's "Always type" text is: not
  what the redaction rules would mask (a key, a password), one line, at most
  :data:`TEXT_MAX` characters; a file name box's text must be a full path
  this chat may write (``desktop/acting.check_save_path``), and every run
  checks it again before it is typed. A typing step with no such text is
  refused: a recorded task runs only with nobody there, where nobody can be
  asked for it;
* at least one CHECK of what shows it worked (:data:`CHECK_KINDS`): the
  window's title contains some words, the window shows some words, or it
  shows a control of a role with a name. A run says Done only when every
  check passed.

Words read from another program's window (its title, a control's name, an
item) are outside text: every one is scanned before the task is saved and
again whenever it is read (:func:`load_task`), and a flagged one refuses the
task. The hash of ``steps.json``'s bytes is what a schedule's standing OK
names (``desktop/replay``), so an edited task asks again.

Functions marked BLOCKING touch the disk.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult

#: Where saved tasks live under Iron Jarvis's home.
TASKS_DIR = "desktop_tasks"
STEPS_FILE = "steps.json"
STEPS_VERSION = 1
#: The step kinds, one per acting tool.
KINDS: tuple[str, ...] = ("press", "type", "choose", "key")
#: Which tool each step kind runs through (``desktop/acting``).
STEP_TOOL: dict[str, str] = {
    "press": "desktop_press", "type": "desktop_type", "choose": "desktop_choose", "key": "desktop_key",
}
#: A tool's ``action`` (``acting._ActTool.action``) → the step kind.
ACTION_KIND: dict[str, str] = {"press": "press", "set_value": "type", "choose": "choose", "key": "key"}
#: The checks a saved task may hold.
TITLE = "title_contains"
TEXT = "text_present"
ELEMENT = "element_present"
CHECK_KINDS: tuple[str, ...] = (TITLE, TEXT, ELEMENT)
CHECKS_MAX = 5
CHECK_CHARS = 200
#: Bounds on what is kept.
STEPS_MAX = 40
NAME_MAX = 60
TEXT_MAX = 500
TITLE_CHARS = 300
CONTROL_CHARS = 200
ROLE_CHARS = 40
AID_CHARS = 60
#: How deep a look reads a window: its default and its bound, as the reading
#: child has them (``desktop_worker.DEPTH_DEFAULT``/``DEPTH_MAX``; a test
#: keeps them equal). A step keeps its control's depth so a run reads as deep
#: as the chat did to find it (``desktop/replay.read_depth``).
DEPTH_DEFAULT = 12
DEPTH_MAX = 30
#: How long a chat's noted steps are kept, and for how many chats.
KEEP_S = 6 * 3600.0
CHATS_MAX = 64
#: How many new chats' first replies are remembered as linked to their chat
#: (:func:`link_turn`).
LINKS_MAX = 256

#: Said when the recorder holds no steps for the chat. It says what Jarvis
#: holds, never that nothing was done: the steps are kept only in memory,
#: for a while, and until a task is saved from them.
NOTHING = (
    "Jarvis holds no steps it did in a program's window for this chat, so there is nothing to save. "
    f"It keeps them while Iron Jarvis runs, for up to {int(KEEP_S // 3600)} hours, and until a task "
    "is saved from them. Ask Jarvis to do the task here first, while you watch. Nothing was saved."
)
NOT_HERE = (
    "A task Jarvis did in a program's window is saved from the chat it was done in, in Iron Jarvis on "
    "this PC. Nothing was saved."
)
NO_CHECK = (
    "Say what shows it worked (at least one check: the window's title contains some words, the window "
    "shows some words, or it shows a button or another control by its name). A run says Done only when "
    "every check passed. Nothing was saved."
)


class TaskRefused(ValueError):
    """A task that cannot be saved or read, with one plain sentence why."""


# --------------------------------------------------------------------------- #
# the recorder (in memory, per chat)
# --------------------------------------------------------------------------- #
_LOCK = threading.Lock()
#: A chat's key -> ``{"steps": [...], "at": monotonic, "n": how many steps
#: were ever noted under it}`` (``n`` tells a save which steps it took).
_NOTED: dict[str, dict[str, Any]] = {}
#: A NEW chat's first reply (``r:<turn>``) -> the chat the page named it
#: later (``t:<thread>``, :func:`link_turn`). Every read and write of
#: :data:`_NOTED` goes through :func:`_home`, under :data:`_LOCK`.
_LINKS: dict[str, str] = {}
#: A task's name is checked and its file written under this one lock: two
#: saves of one name never both pass the check.
_SAVE_LOCK = threading.Lock()


def _home(chat: str) -> str:
    """The key a chat's steps are kept under: a linked first reply's are its
    chat's. Call under :data:`_LOCK`."""
    return _LINKS.get(chat, chat)


def _flat(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].rstrip()


def _depth_of(value: Any) -> int | None:
    """A control's depth in the window as a look read it (0 is the window
    itself), or None when it is not a whole number within the look's bound."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= DEPTH_MAX:
        return value
    return None


def chat_key(ctx: Any) -> str:
    """Which chat's steps a call notes and saves: the saved chat it belongs
    to, else the one reply. A new chat's first reply has no chat id yet (the
    page saves the chat after sending it); once the page links that reply to
    its chat (:func:`link_turn`), its steps are the chat's."""
    thread = str(getattr(ctx, "thread_id", "") or "").strip()
    if thread:
        return f"t:{thread}"
    turn = str(getattr(ctx, "turn_id", "") or "").strip()
    return f"r:{turn}" if turn else ""


def note(
    ctx: Any,
    window: dict[str, Any],
    node: dict[str, Any],
    action: str,
    *,
    option: str = "",
    key: str = "",
    path_box: bool = False,
) -> None:
    """Note one action that was DONE in a program's window in this chat.
    Never the typed text. Bounded; no I/O; never raises."""
    try:
        chat = chat_key(ctx)
        kind = ACTION_KIND.get(str(action or ""), "")
        if not chat or not kind:
            return
        from .programs import clean_path  # noqa: PLC0415
        from .tools import program_name  # noqa: PLC0415

        step: dict[str, Any] = {
            "kind": kind,
            "program": {
                "path": clean_path(window.get("path")),
                "publisher": _flat(window.get("publisher"), 200),
                "name": program_name(window),
            },
            "title": _flat(window.get("title"), TITLE_CHARS),
            "control": {
                "role": _flat(node.get("role"), ROLE_CHARS),
                "name": _flat(node.get("name"), CONTROL_CHARS),
                "aid": _flat(node.get("aid"), AID_CHARS),
            },
        }
        depth = _depth_of(node.get("depth"))
        if depth is not None:
            step["control"]["depth"] = depth
        if kind == "choose":
            step["option"] = _flat(option, CONTROL_CHARS)
        elif kind == "key":
            step["key"] = _flat(key, 20)
        elif kind == "type":
            step["path_box"] = bool(path_box)
        now = time.monotonic()
        with _LOCK:
            for k in [k for k, v in _NOTED.items() if now - v["at"] > KEEP_S]:
                _NOTED.pop(k, None)
            home = _home(chat)
            entry = _NOTED.pop(home, None) or {"steps": [], "at": now, "n": 0}
            entry["steps"].append(step)
            del entry["steps"][:-STEPS_MAX]
            entry["at"] = now
            entry["n"] = int(entry.get("n") or 0) + 1
            _NOTED[home] = entry
            while len(_NOTED) > CHATS_MAX:
                _NOTED.pop(next(iter(_NOTED)))
    except Exception:  # noqa: BLE001 — noting never fails the action it follows
        pass


def link_turn(turn_id: Any, thread_id: Any) -> None:
    """``POST /chat/turns/{id}/thread``: a NEW chat's first reply, sent before
    the page's first save gave the chat an id (so its steps were noted under
    ``r:<turn>``), belongs to the chat ``thread_id``. The steps it noted join
    the chat's, before any a later reply of the chat noted, and every step it
    notes, reads or clears from now on is the chat's: a link that lands
    before the reply acted, while it acts, or after. The first link of a
    reply stands (the turn's record keeps its first chat too). One check and
    write under :data:`_LOCK`; in memory, never raises."""
    turn = str(turn_id or "").strip()
    thread = str(thread_id or "").strip()
    if not turn or not thread:
        return
    src, dst = f"r:{turn}", f"t:{thread}"
    try:
        now = time.monotonic()
        with _LOCK:
            if src in _LINKS:
                return
            while len(_LINKS) >= LINKS_MAX:
                _LINKS.pop(next(iter(_LINKS)))
            _LINKS[src] = dst
            moved = _NOTED.pop(src, None)
            if moved is None or now - moved["at"] > KEEP_S:
                return
            into = _NOTED.pop(dst, None)
            if into is not None and now - into["at"] <= KEEP_S:
                steps = moved["steps"] + into["steps"]
                count = int(moved.get("n") or 0) + int(into.get("n") or 0)
                at = max(moved["at"], into["at"])
            else:
                steps, count, at = moved["steps"], int(moved.get("n") or 0), moved["at"]
            del steps[:-STEPS_MAX]
            _NOTED[dst] = {"steps": steps, "at": at, "n": count}
            while len(_NOTED) > CHATS_MAX:
                _NOTED.pop(next(iter(_NOTED)))
    except Exception:  # noqa: BLE001 — the link itself already landed
        return


def _taken(chat: str) -> tuple[list[dict[str, Any]], int]:
    """The steps noted in a chat since its last save (copies), and how many
    steps were ever noted there (what :func:`_forget` is told was saved)."""
    now = time.monotonic()
    with _LOCK:
        entry = _NOTED.get(_home(str(chat or "")))
        if entry is None or now - entry["at"] > KEEP_S:
            return [], 0
        return json.loads(json.dumps(entry["steps"])), int(entry.get("n") or 0)


def noted(chat: str) -> list[dict[str, Any]]:
    """The steps noted in a chat since its last save (copies)."""
    return _taken(chat)[0]


def has_steps(chat: str) -> bool:
    return bool(noted(chat))


def _forget(chat: str, upto: int | None = None) -> None:
    """Clear a chat's noted steps. With ``upto`` (the count :func:`_taken`
    read before a save), only the steps noted up to then: one noted while
    the task was being saved stays for the next save. Under :data:`_LOCK`."""
    with _LOCK:
        home = _home(str(chat or ""))
        entry = _NOTED.get(home)
        if entry is None:
            return
        newer = int(entry.get("n") or 0) - int(upto) if upto is not None else 0
        if newer <= 0:
            _NOTED.pop(home, None)
        else:
            entry["steps"] = entry["steps"][-newer:]


def _reset_for_tests() -> None:
    with _LOCK:
        _NOTED.clear()
        _LINKS.clear()


# --------------------------------------------------------------------------- #
# checking what is kept
# --------------------------------------------------------------------------- #
def _scanned(words: str, where: str) -> None:
    from ..core.promptguard import scan_context  # noqa: PLC0415

    if words and scan_context(words, source=where, cap=None).blocked:
        raise TaskRefused(
            f"The words of {where} look like instructions to an AI, so this task was not kept. "
            "Leave that step out and save again."
        )


def clean_checks(raw: Any) -> list[dict[str, str]]:
    """The checks, each bounded and scanned; an unknown kind or a blank value
    is refused by number. Raises :class:`TaskRefused`."""
    if not isinstance(raw, list):
        raise TaskRefused(NO_CHECK)
    out: list[dict[str, str]] = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise TaskRefused(f"Check {i} is not a check Iron Jarvis knows.")
        kind = str(item.get("kind") or "")
        value = _flat(item.get("value"), CHECK_CHARS + 1)
        if kind not in CHECK_KINDS:
            raise TaskRefused(
                f"Check {i} is not a check Iron Jarvis knows (the window's title contains, the window "
                "shows, or the window shows a control by its name)."
            )
        if not value or len(value) > CHECK_CHARS:
            raise TaskRefused(f"Check {i} needs some words, at most {CHECK_CHARS} characters.")
        check = {"kind": kind, "value": value}
        if kind == ELEMENT:
            role = _flat(item.get("role"), ROLE_CHARS).lower()
            if role:
                check["role"] = role
        _scanned(value, f"check {i}")
        if check not in out:
            out.append(check)
    if not out:
        raise TaskRefused(NO_CHECK)
    if len(out) > CHECKS_MAX:
        raise TaskRefused(f"A task keeps at most {CHECKS_MAX} checks.")
    return out


#: H-33 (35-c's validator): a check that passes whatever the task did.
HOLLOW_CHECK = (
    "Check {i} ({what}) would pass whatever the task did: {why}. Use a check that only the task's result "
    "shows, such as the name of the file it saved in the window's title, or words that appear only once it "
    "worked. Nothing was saved."
)
HOLLOW_TYPED = "the task types those words itself"
HOLLOW_TITLE = "the window's title shows that before the task does anything"


def hollow_check(checks: list[dict[str, str]], steps: list[dict[str, Any]]) -> str:
    """H-33 (35-c's validator): the refusal for the first check the task's
    own typing, or the title of the window it starts in, already satisfies
    (``replay.run_checks`` reads the window's title and every control's name
    and text, the box the task typed in included), so a "Done" would prove
    nothing; ``""`` when every check can only pass by the task's result.
    A control check is not judged here. Pure."""
    from .replay import UNSAVED_MARKS, check_words, title_key  # noqa: PLC0415

    def flat(text: Any) -> str:
        return " ".join(str(text or "").split())

    typed = [flat(s.get("text")) for s in steps if s.get("kind") == "type" and not s.get("path_box")]
    first = flat(steps[0].get("title")) if steps else ""
    titles = {first, flat(first.lstrip(UNSAVED_MARKS))} - {""}
    program = flat((steps[0].get("program") or {}).get("name")) if steps else ""
    for i, check in enumerate(checks, start=1):
        kind, value = check.get("kind"), flat(check.get("value"))
        if not value:
            continue
        why = ""
        if kind == TEXT:
            if any(value in t for t in typed if t):
                why = HOLLOW_TYPED
            elif any(value in t for t in titles):
                why = HOLLOW_TITLE
        elif kind == TITLE:
            low = value.casefold()
            if (first and low in title_key(first)) or (program and low in program.casefold()):
                why = HOLLOW_TITLE
        if why:
            return HOLLOW_CHECK.format(i=i, what=check_words(check), why=why)
    return ""


def _text_refusal(text: str, n: int) -> str:
    if not text.strip():
        return ""
    if len(text) > TEXT_MAX or "\n" in text or "\r" in text:
        return f"Step {n}'s text is too long to keep (one line, at most {TEXT_MAX} characters)."
    from ..detections.redact import mask  # noqa: PLC0415

    if mask(text) != text:
        return f"Step {n}'s text looks like a password or a key, so it is not kept."
    return ""


def clean_steps(raw: Any) -> list[dict[str, Any]]:
    """Every step checked again (a save, and each read of ``steps.json``).
    Raises :class:`TaskRefused` naming the first that cannot be kept."""
    from .acting import KEYS  # noqa: PLC0415

    if not isinstance(raw, list) or not raw:
        raise TaskRefused(NOTHING)
    if len(raw) > STEPS_MAX:
        raise TaskRefused(f"A task keeps at most {STEPS_MAX} steps; this one has {len(raw)}.")
    keys = set(KEYS.values())
    out: list[dict[str, Any]] = []
    for n, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or str(item.get("kind") or "") not in KINDS:
            raise TaskRefused(f"Step {n} is not a step Iron Jarvis knows.")
        kind = str(item["kind"])
        prog = item.get("program") if isinstance(item.get("program"), dict) else {}
        ctl = item.get("control") if isinstance(item.get("control"), dict) else {}
        from .programs import clean_path  # noqa: PLC0415

        path = clean_path(prog.get("path"))
        role, name = _flat(ctl.get("role"), ROLE_CHARS), _flat(ctl.get("name"), CONTROL_CHARS)
        if not path:
            raise TaskRefused(f"Step {n} does not say which program it was done in.")
        if not role or not name:
            raise TaskRefused(
                f"Step {n}'s control has no name, so it could not be found again by itself. Leave it out "
                "and save again."
            )
        from .replay import title_key  # noqa: PLC0415

        if not title_key(item.get("title")):
            # A run finds the window by its title too (``replay.pick_window``):
            # with none to compare, it could not tell that window from another.
            raise TaskRefused(
                f"Step {n} was done in a window whose title Jarvis could not read, so a run could not tell "
                "that window from another. Leave it out and save again."
            )
        step: dict[str, Any] = {
            "kind": kind,
            "program": {"path": path, "publisher": _flat(prog.get("publisher"), 200),
                        "name": _flat(prog.get("name"), 80) or path.rsplit("\\", 1)[-1]},
            "title": _flat(item.get("title"), TITLE_CHARS),
            "control": {"role": role, "name": name, "aid": _flat(ctl.get("aid"), AID_CHARS)},
        }
        if "depth" in ctl:
            depth = _depth_of(ctl.get("depth"))
            if depth is None:
                raise TaskRefused(f"Step {n} is not a step Iron Jarvis knows.")
            step["control"]["depth"] = depth
        if kind == "choose":
            option = _flat(item.get("option"), CONTROL_CHARS)
            if not option:
                raise TaskRefused(f"Step {n} does not say which item it chose.")
            step["option"] = option
        elif kind == "key":
            key = str(item.get("key") or "")
            if key not in keys:
                raise TaskRefused(f"Step {n} presses a key a task does not keep.")
            step["key"] = key
        elif kind == "type":
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                raise TaskRefused(
                    f"Step {n} types into “{name}”: say the text to type there every time (always_type), "
                    "because nobody is there to ask when it runs. Nothing was saved."
                )
            why = _text_refusal(text, n)
            if why:
                raise TaskRefused(why + " Nothing was saved.")
            step["text"] = text
            step["path_box"] = item.get("path_box") is True
        words = " ".join(x for x in (step["title"], name, str(step.get("option") or ""),
                                     step["program"]["name"]) if x)
        _scanned(words, f"step {n}")
        out.append(step)
    return out


@dataclass
class DesktopTask:
    """A saved desktop task as a schedule runs it."""

    name: str
    steps: list[dict[str, Any]]
    checks: list[dict[str, str]]
    folder: str
    sha: str
    path: Path

    @property
    def programs(self) -> dict[str, dict[str, str]]:
        """Each program the task works in, by its file (in step order)."""
        out: dict[str, dict[str, str]] = {}
        for step in self.steps:
            prog = step["program"]
            out.setdefault(prog["path"], {"publisher": prog["publisher"], "name": prog["name"]})
        return out


def folder_name(name: Any) -> str:
    """The folder a task's name is kept in: its letters a to z and numbers
    (else "task"), then a short code made from the WHOLE name, case aside,
    so two names never share a folder: "Wöchentlich" and "Wächentlich" keep
    two, and a name in any alphabet ("周报", "Отчёт") has one. Pure."""
    flat = _flat(name, NAME_MAX + 20).casefold()
    base = re.sub(r"[^a-z0-9]+", "-", flat).strip("-")[:40].strip("-") or "task"
    return f"{base}-{hashlib.sha256(flat.encode('utf-8')).hexdigest()[:10]}"


def task_dir(home: Any, name: str) -> Path:
    return Path(home) / TASKS_DIR / folder_name(name)


def steps_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_task(home: Any, name: str) -> DesktopTask:
    """The saved task ``name``, checked AGAIN as a save checks it, with the
    hash of the bytes read. BLOCKING. Raises :class:`TaskRefused`."""
    want = _flat(name, NAME_MAX + 20)
    path = task_dir(home, want) / STEPS_FILE
    try:
        data = path.read_bytes()
    except OSError:
        raise TaskRefused(f"There is no recorded task called “{want}”.") from None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TaskRefused(f"The steps of “{want}” could not be read. Save it again.") from None
    if not isinstance(doc, dict) or _flat(doc.get("name"), NAME_MAX).casefold() != want.casefold():
        raise TaskRefused(f"There is no recorded task called “{want}”.")
    steps = clean_steps(doc.get("steps"))
    checks = clean_checks(doc.get("checks"))
    return DesktopTask(name=_flat(doc.get("name"), NAME_MAX), steps=steps, checks=checks,
                       folder=str(doc.get("folder") or ""), sha=steps_hash(data), path=path)


@dataclass
class Saved:
    name: str
    path: Path
    steps: list[dict[str, Any]] = field(default_factory=list)


def step_words(step: dict[str, Any], *, with_text: bool = False) -> str:
    """One step as a person says it. ``with_text``: a typing step says the
    text it types every time (the schedule's row shows it before Allow,
    ``desktop/replay.consent_state``); a run's words and the ledger never."""
    ctl = step.get("control") or {}
    what = f"the {ctl.get('role') or 'control'} “{ctl.get('name') or ''}”"
    where = (step.get("program") or {}).get("name") or "the program"
    kind = step.get("kind")
    if kind == "press":
        return f"press {what} in {where}"
    if kind == "type":
        if with_text:
            return f"type “{step.get('text') or ''}” in {what} in {where}"
        return f"type in {what} in {where}"
    if kind == "choose":
        return f"choose “{step.get('option') or ''}” in {what} in {where}"
    return f"press {step.get('key') or 'a key'} in {what} in {where}"


def save_task(
    home: Any,
    chat: str,
    ctx: Any,
    *,
    name: Any,
    checks: Any,
    always_type: Any = None,
    last: Any = None,
    skip: Any = None,
    replace: bool = False,
) -> Saved:
    """Write the chat's noted steps as the task ``name``. BLOCKING (writes a
    file; a file name box's path is checked on the disk). Raises
    :class:`TaskRefused` with a sentence for the person. The chat's noted
    steps it read are cleared once it is written (a step noted meanwhile
    stays)."""
    title = _flat(name, NAME_MAX + 1)
    if not title:
        raise TaskRefused("Give the task a name first. Nothing was saved.")
    if len(title) > NAME_MAX:
        raise TaskRefused(f"Use a name of at most {NAME_MAX} characters. Nothing was saved.")
    if not any(ch.isalnum() for ch in title):
        # Letters of any alphabet count: the folder keeps names apart
        # whatever they are written in (:func:`folder_name`).
        raise TaskRefused("Use a name with at least one letter or number in it. Nothing was saved.")
    _scanned(title, "the task's name")
    steps, upto = _taken(chat)
    if not steps:
        raise TaskRefused(NOTHING)
    numbered = list(enumerate(steps, start=1))
    if last is not None:
        try:
            count = int(last)
        except (TypeError, ValueError):
            count = 0
        if count < 1:
            raise TaskRefused("Say how many of the newest steps to keep (1 or more). Nothing was saved.")
        numbered = numbered[-count:]
    leave = set()
    for raw in skip or ():
        try:
            leave.add(int(raw))
        except (TypeError, ValueError):
            raise TaskRefused("Say the steps to leave out by their numbers. Nothing was saved.") from None
    numbered = [(n, s) for n, s in numbered if n not in leave]
    if not numbered:
        raise TaskRefused("That leaves no steps to keep. Nothing was saved.")
    texts = always_type if isinstance(always_type, dict) else {}
    kept: list[dict[str, Any]] = []
    for n, step in numbered:
        step = dict(step)
        if step.get("kind") == "type":
            text = texts.get(str(n), texts.get(n))
            if isinstance(text, str) and text.strip():
                step["text"] = text
        kept.append(step)
    try:
        cleaned = clean_steps(kept)
    except TaskRefused as exc:
        # The words name the step by its place in what is kept; say which
        # step of the chat it was too.
        raise TaskRefused(_renumbered(str(exc), [n for n, _s in numbered])) from None
    checks_ok = clean_checks(checks)
    for step, (n, _s) in zip(cleaned, numbered):
        if step["kind"] == "type" and step.get("path_box"):
            from .acting import check_save_path  # noqa: PLC0415

            _full, why = check_save_path(ctx, step["text"])
            if why:
                raise TaskRefused(f"Step {n}: {why} Nothing was saved.")
    hollow = hollow_check(checks_ok, cleaned)
    if hollow:
        raise TaskRefused(hollow)
    folder = task_dir(home, title)
    target = folder / STEPS_FILE
    doc = {
        "version": STEPS_VERSION,
        "name": title,
        "folder": str(getattr(ctx, "workspace", "") or ""),
        "steps": cleaned,
        "checks": checks_ok,
    }
    with _SAVE_LOCK:
        if target.exists():
            old_name = _saved_name(target)
            same = bool(old_name) and old_name.casefold() == title.casefold()
            if same and not replace:
                raise TaskRefused(
                    f"You already have a recorded task called “{old_name}”. Use another name. Nothing was saved."
                )
            if not same:
                # Two names in one folder (two names whose codes are the
                # same, or a file put there by hand): the words name the task
                # that is SAVED there, never the new name as if it were.
                held = f"the recorded task “{old_name}”" if old_name else "steps that could not be read"
                raise TaskRefused(
                    f"The folder for “{title}” already holds {held}, so it was not saved. Use another name. "
                    "Nothing was saved."
                )
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / (STEPS_FILE + ".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
    _forget(chat, upto)
    return Saved(name=title, path=target.resolve(), steps=cleaned)


def _saved_name(target: Path) -> str:
    """The name of the task saved in ``target`` (bounded), or "" when it
    cannot be read or reads like instructions to an AI. BLOCKING."""
    try:
        old = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    name = _flat(old.get("name"), NAME_MAX) if isinstance(old, dict) else ""
    try:
        _scanned(name, "a saved task's name")
    except TaskRefused:
        return ""
    return name


def _renumbered(words: str, numbers: list[int]) -> str:
    def swap(m: "re.Match[str]") -> str:
        i = int(m.group(1))
        return f"Step {numbers[i - 1]}" if 1 <= i <= len(numbers) else m.group(0)

    return re.sub(r"Step (\d+)", swap, words, count=1)


# --------------------------------------------------------------------------- #
# the tool (chat)
# --------------------------------------------------------------------------- #
class DesktopSaveTaskTool(Tool):
    """35-c: keep what Jarvis just did in a program's window (in this chat,
    while the person watched) as a task a schedule can run with nobody
    there. Never a typed value from the recorder; the text a typing step
    types every time is the person's (``always_type``)."""

    name = "desktop_save_task"
    description = (
        "Save what Jarvis just did in another program's window in this chat (its presses, typing, choices and "
        "keys, while the user watched) as a recorded task that can run on a schedule with nobody there. `name`: the "
        "task's name. `checks` (at least one): what shows it worked, each {kind, value}: kind "
        "\"title_contains\" (the window's title contains the words), \"text_present\" (the window shows the "
        "words) or \"element_present\" (the window shows a control by its name; add `role`, like \"button\"). "
        "`always_type`: for each typing step (by its number as this tool lists them), the text to type there "
        "every time, in the user's own words; a typed value is never kept by itself. `last` keeps only the "
        "newest steps; `skip` leaves steps out by number. Then put it on a schedule with schedule_create "
        "(`payload` {\"desktop\": <name>}); it runs only after the user presses Allow on its row."
    )
    permission_key = "desktop_save_task"
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.LOCAL_UI
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The task's name."},
            "checks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(CHECK_KINDS)},
                        "value": {"type": "string"},
                        "role": {"type": "string"},
                    },
                    "required": ["kind", "value"],
                },
            },
            "always_type": {
                "type": "object",
                "description": "Step number → the text to type there every time.",
                "additionalProperties": {"type": "string"},
            },
            "last": {"type": "integer", "minimum": 1, "description": "Keep only this many of the newest steps."},
            "skip": {"type": "array", "items": {"type": "integer"}, "description": "Step numbers to leave out."},
            "replace": {"type": "boolean", "description": "Replace a saved task of the same name."},
        },
        "required": ["name", "checks"],
    }

    def __init__(self, home: Any) -> None:
        self.home = home

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The ledger keeps how long each always-typed text is, never the
        text itself."""
        out = dict(args or {})
        texts = out.get("always_type")
        if isinstance(texts, dict):
            out["always_type"] = {str(k): f"***{len(str(v or ''))} characters***" for k, v in texts.items()}
        return out

    def wrote_path(self, args: dict[str, Any], result: ToolResult) -> str:
        """H-1: the task's steps file, by its absolute path, for the record of
        file changes (the call names the task, never a path)."""
        return str((result.data or {}).get("path") or "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..browser.tools import _from_a_chat_page, _from_outside  # noqa: PLC0415

        args = dict(args or {})
        if _from_outside(ctx) or not _from_a_chat_page(ctx):
            return ToolResult(ok=False, error=NOT_HERE, output=NOT_HERE)
        chat = chat_key(ctx)
        if not chat:
            return ToolResult(ok=False, error=NOTHING, output=NOTHING)
        try:
            saved = await asyncio.to_thread(
                save_task, self.home, chat, ctx, name=args.get("name"), checks=args.get("checks"),
                always_type=args.get("always_type"), last=args.get("last"), skip=args.get("skip"),
                replace=args.get("replace") is True,
            )
        except TaskRefused as exc:
            text = str(exc)
            return ToolResult(ok=False, error=text, output=text)
        lines = [f"Saved the recorded task “{saved.name}” ({len(saved.steps)} step{'s' if len(saved.steps) != 1 else ''}):"]
        for n, step in enumerate(saved.steps, start=1):
            lines.append(f"{n}. {step_words(step)}")
        progs = ", ".join(sorted({s["program"]["name"] for s in saved.steps}))
        lines.append(f"Kept in {saved.path}.")
        lines.append(
            f"To run it with nobody there, put it on a schedule (payload {{\"desktop\": \"{saved.name}\"}}); "
            f"it runs only after you press Allow on its row on the Schedules page, which names {progs}."
        )
        return ToolResult(ok=True, output="\n".join(lines), data={
            "task": saved.name, "steps": len(saved.steps), "path": str(saved.path),
        })


__all__ = [
    "CHECK_KINDS", "DesktopSaveTaskTool", "DesktopTask", "KINDS", "STEP_TOOL", "TaskRefused", "chat_key",
    "clean_checks", "clean_steps", "has_steps", "link_turn", "load_task", "note", "noted", "save_task",
    "step_words",
]
