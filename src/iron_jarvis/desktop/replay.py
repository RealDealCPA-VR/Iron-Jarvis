"""A saved desktop task, run on a schedule with nobody there, step by step BY
CODE (next leaps 35-c, idea 35; D-35.3).

It follows the recorded browser task's contract (``browser/replay.py``,
07-b), in another program's window:

* WHAT RUNS: ``steps.json`` (``desktop/recording.py``): each step names the
  program (its file and publisher), the control by its ROLE and NAME (and the
  program's own id for it), and what to do; never a typed value but the text
  the person said to type every time. :func:`run_steps` does each step
  itself, never a model choosing a press.
* RE-FOUND, NEVER GUESSED: before each step the program's window is found
  among the open windows (its file and publisher, AND the title the step
  had when the task was saved, :func:`pick_window`: the window is part of
  the match, as 07-b's ``arrive`` check is for a page; one window of the
  program open is never taken for "the one"), READ again through
  ``desktop_look``'s own path (the never list, the program's answer, the
  border; the title checked again on the look's own read), and the control
  found by its exact role and name: none, or more than one, stops the run
  at that step and says which. A program with no window open stops it
  "Needs you". The closing read reads only a window the run did a step in.
* NEVER TYPED OVER: the title is all a window is told apart by (a file of
  the same name in another folder looks the same), and typing replaces ALL
  of a box's text, so a typing step types only into a box that is empty, or
  holds the very text it types, or what this run typed there
  (:func:`box_ok`); anything else stops the run "Needs you" with nothing
  typed, and its words never say what the box holds.
* THE SAME ONE PATH: each step is done through the shipped acting tool
  (``desktop/acting._ActTool.execute``) on what that look read: the never
  list, the program's own act answer, a Save dialog's path checked by code
  against the task's folder, THE ONE RISK DOOR (anything that reads as
  deleting, sending, paying or confirming, and Enter in a box, needs an OK:
  with nobody there to give it the run stops "Needs you" and nothing is
  done), the border, the pointer and the Stop button, the child that uses
  the program's own controls, a lost answer never retried. Those tools let
  a call through from a chat on this PC, or from a run THIS module started
  (:func:`in_flight`), never anything else.
* BOTH YESES, EVERY RUN (:func:`fire`): ``desktop_replay`` is called through
  the REAL registry with the run's own ask and the schedule's standing OKs,
  so it runs only when every program the task works in "may run with nobody
  there" (``desktopapp.unattended``, given by the person's Allow on the
  schedule's row naming each program: :func:`allow_schedule`; read again
  under each program's lock before each step) AND the schedule holds a
  standing OK for these EXACT arguments: the task's name and the hash of its
  ``steps.json`` (:func:`replay_args`), so an edited task asks again.
* PROOF: after the last step the window is read once more and the checks run
  on it; a picture of the window is saved through the artifact store, with
  its absolute path. "Done" is said only when every check passed.
* STOPS: Emergency stop, the Stop button and the Stop key are read before
  every step (a step already sent finishes first, or is cut off and said
  "may already have happened").

Every run writes one :class:`DesktopReplayRun` row and publishes the recorded
task's ONE event (``browser/replay.EVENT_FINISHED``, with ``where:
"desktop"``), so the bell, the tray, the phone and the chat that set it up
say it once, as they do for a recorded browser task. A step that raises is a
failed step. Functions marked BLOCKING touch SQLite or the disk.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from sqlmodel import Field, Session, SQLModel, select

from ..browser.replay import (
    CANCELLED,
    DONE,
    EVENT_FINISHED,
    FAILED,
    NEEDS_YOU,
    NOT_PROVED,
    OUTCOMES,
    ReplayResult,
    picture_url,
)
from ..core.ids import new_id, utcnow
from ..core.logging import get_logger
from . import client
from .recording import CHECK_KINDS, ELEMENT, STEP_TOOL, TEXT, TITLE, DesktopTask, TaskRefused, load_task, step_words

log = get_logger("desktop.replay")

#: The tool a schedule runs a saved desktop task through.
REPLAY_TOOL = "desktop_replay"
#: Each step runs as one of these: a Deny on any refuses the whole run
#: (``registry.invoke`` reads ``acts_through``).
ACTS_THROUGH: tuple[str, ...] = ("desktop_press", "desktop_type", "desktop_choose", "desktop_key")
#: The ledger's session for a schedule's run, and the turn its steps act in.
SESSION_PREFIX = "dreplay:"
TURN_PREFIX = "dreplay-"
#: The schedule's knob: ``{"desktop": <the task's name>}``.
KNOB = "desktop"
#: A whole run may take this long at most.
REPLAY_DEADLINE_S = 15 * 60
#: How much of a look's or an act's words a run keeps, and its row: whole
#: (a Save box's refusal names two folders), so a "Nothing was ..." is never
#: cut in half before :func:`after_done` takes it out, and the count after it
#: is kept.
WORDS_MAX = 1200

NOT_FROM_HERE = (
    "A recorded task in a program's window runs from its schedule. Ask in chat to put it on a schedule; Run now in its "
    "row's menu on the Schedules page then runs it. Nothing was done."
)
CHANGED = (
    "The task “{name}” changed since it was allowed to run with nobody there, so it did not run. Allow it "
    "again on its schedule's row."
)
#: Allow for a version of the task other than the one the row showed.
CHANGED_SINCE_SHOWN = (
    "The task changed since its row showed it, so this yes was not kept. Read its steps again on the row, then "
    "Allow. Nothing was changed."
)
CONSENT_NEEDED = (
    "Needs you: let “{name}” run with nobody there. Press Allow on its row on the Schedules page; it names "
    "each program first."
)
DENIED = (
    "Running recorded tasks in programs' windows is set to Deny in Settings › Permissions, so “{name}” did not run. "
    "Nothing was done."
)
STEP_DENIED = (
    "{what} in a program's window is set to Deny in Settings › Permissions, so “{name}” did not run. "
    "Nothing was done."
)
_STEP_DENIED_WHAT: dict[str, str] = {
    "desktop_press": "Pressing", "desktop_type": "Typing", "desktop_choose": "Choosing",
    "desktop_key": "Pressing a key",
}
NOT_WINDOWS = "A recorded task in a program's window runs only on Windows, so “{name}” did not run. Nothing was done."
STOPPED = "The task was stopped before it finished."
STOPPED_BY_SWITCH = (
    "Emergency stop was turned on, so the task stopped before {before}. {done} of {total} steps were done; "
    "nothing more was done."
)
STOPPED_BY_YOU = (
    "You pressed Stop, so the task stopped at step {n}. {done} of {total} steps were done; nothing more "
    "was done."
)
#: A stop that landed while a step was being done: it may have happened.
STOPPED_MIDWAY = (
    "The task was stopped while step {n} ({said}) was being done, so it may already have happened. {done} "
    "of {total} steps were done before it; nothing more was done."
)
NOBODY_THERE = (
    "Needs you: {name} may not run with nobody there. Press Allow on the schedule's row on the Schedules "
    "page. Nothing was done."
)
#: A step's act found no Stop button and Stop key up in time
#: (``acting.NO_STOP``, code ``no_stop``): in a run that is the desktop app
#: not running, or not able to show them; never "ask again", nobody is there.
NO_STOP_IN_RUN = (
    "Needs you: step {n} ({said}) was not done: the Iron Jarvis app did not show its Stop Jarvis button and Stop "
    "key in time, and Jarvis acts only while they are up. Keep the app running on this PC; closed to the tray is "
    "enough. Nothing was done."
)
#: How much of a run's words the bell's line keeps (:func:`bell_line`).
BELL_MAX = 300
NO_PICTURE = "No picture could be saved."
#: The closing picture was not taken ON PURPOSE: the run was stopped, or the
#: window may not be read now (the never list, the program's answer taken
#: back), read again just before it (:func:`take_picture`).
NO_PICTURE_TAKEN = "No picture was taken."
#: Every step was done but the closing read (the checks) could not be made:
#: its own words, never a stopped step's ("run the task again", "nothing was
#: done" would both be false here).
CHECKS_UNREAD = "Could not prove it finished: every step was done, but {why}, so its checks could not be read."
#: A run that stops at step ``n`` after earlier steps WERE done ends with
#: this, never with a look's or an act's "Nothing was done" (true of the one
#: call it refused, false of the run; :func:`after_done`).
DONE_BEFORE = "{done} of {total} steps were done before step {n}; nothing more was done."
#: No window of the program file the task was saved with is open, but a
#: program of the same name is, from another place (:func:`pick_window`
#: ``"moved"``): the run, Check it and the closing read say so. H-33 (35-c's
#: validator): the words never vouch for it. Its file and its publisher are
#: only what the file says of itself (``desktop_worker._version_strings``),
#: so it is never called the same program or an update; it is a program of
#: the same name in another place, and a new place is a new program to the
#: answers kept (35-a), so Jarvis acts in it only once it is let in again.
MOVED = (
    "{name} is not open from the place it was when the task was saved, but a program of the same name is open "
    "from another place, so {what}. Jarvis does not act in a program from another place unless you let it "
    "again in a chat; then do the task again there and save it."
)
_NOTHING_WHAT = r"\w+(?: or \w+)?"
#: Marks a program puts at the START of a window's title while its document
#: has changes that were not saved ("*Untitled - Notepad").
UNSAVED_MARKS = "*●•"
#: How much of a window's title a run's words quote.
TITLE_SAID = 120
#: The window a step needs is not the one open (:func:`pick_window`
#: ``"title"``): both titles named, nothing done in it.
OTHER_TITLE = (
    "{name}'s window shows {seen}, not “{want}” as when the task was saved"
)
OTHER_TITLES = (
    "none of the {count} windows of {name} that are open has the title “{want}” it had when the task was saved"
)
#: A window whose document has changes that were not saved, before the run
#: did a step in it (:func:`pick_window` ``"unsaved"``): a typing step
#: replaces what a box holds, so the run does nothing there.
UNSAVED = "{name}'s window {seen} has changes that were not saved"
#: A title that could not be read, on either side: the run fails closed.
NO_TITLE = "the title of {name}'s window could not be read, so it cannot be told apart from another"
#: Two or more windows have the recorded title (:func:`pick_window`
#: ``"several"``).
SEVERAL_TITLED = "more than one window of {name} has the title “{want}” it had when the task was saved"
#: The closing read finds no window the run did a step in (``"gone"``).
GONE = "the window of {name} it worked in is not open now"
#: A typing step's box holds text this task did not put there
#: (:func:`box_check` ``"holds"``): typing replaces ALL of a box's text, so
#: nothing is typed. Never what the box holds (another file's text, someone's
#: draft). H-33 (35-c's validator): it names the window, says it may be
#: another file of the same name (a run tells windows apart by their title
#: only), and never advises emptying the box: that text may be someone's.
BOX_HOLDS = (
    "Needs you: step {n} ({said}) was not done: that box in {name}'s window {seen} already holds text this "
    "task did not put there, and typing would replace all of it. The window may be showing another file of "
    "the same name, or work someone has not saved, so leave its text as it is and open the file the task "
    "works on before the next run. Nothing was done in it."
)
#: H-33 (35-c's validator): a typing step's box whose text could not be read
#: (:func:`box_check` ``"unread"``): it may hold someone's text, so nothing
#: is typed. Before, it read as empty and was typed over.
BOX_UNREAD = (
    "Needs you: step {n} ({said}) was not done: the text in that box in {name}'s window {seen} could not be "
    "read, so Jarvis cannot tell whether typing would replace someone's text. Nothing was done in it."
)
#: Check it's words for the first step's box (:func:`box_check`).
PRECHECK_BOX = (
    "{who}'s window {seen} is open, but the {role} “{name}” the first step types in already holds text this "
    "task did not put there, so a run would stop there: typing would replace all of it. The window may be "
    "showing another file of the same name, or work someone has not saved, so leave its text as it is and "
    "open the file the task works on, then check again."
)
PRECHECK_UNREAD = (
    "{who}'s window {seen} is open, but the text in the {role} “{name}” the first step types in could not be "
    "read, so a run would stop there: Jarvis cannot tell whether typing would replace someone's text."
)


def after_done(words: str, n: int, done: int, total: int, name: str = "") -> str:
    """The words of a run that stops at step ``n``: once ``done`` steps
    before it WERE done, every "Nothing was done/read/typed..." a look, an
    act or the run itself says of the refused call is taken out (a clause
    "so nothing was ..." becomes "so step n was not done") and
    :data:`DONE_BEFORE` closes the words. Unchanged when nothing was done,
    or when the words already count the steps done. Pure."""
    import re  # noqa: PLC0415

    text = str(words or "").strip()
    if done <= 0 or f"{done} of {total} steps were done" in text:
        return text
    where = r"(?: in (?:it|" + (re.escape(name) + "|" if name else "") + r"[^.:]+?))?"
    # "Nothing was done in Notepad: Jarvis acts in a program's window only
    # while ..." (``acting.NO_STOP``): the reason after it stays.
    text = re.sub(r"\bNothing was " + _NOTHING_WHAT + where + r": ", "", text)
    text = re.sub(r"\s*\bNothing was " + _NOTHING_WHAT + where + r"\.", "", text)
    text = re.sub(r"\bnothing was " + _NOTHING_WHAT + where + r"(?=[.,;:])", f"step {n} was not done", text)
    text = text.strip()
    if text and text[-1] not in ".!?":
        text += "."
    if text[:1].islower():
        text = text[:1].upper() + text[1:]
    return (text + " " + DONE_BEFORE.format(done=done, total=total, n=n)).strip()


#: The sentence that says what a run did: how many steps were done, or that
#: nothing was (:func:`bell_line` keeps it whole).
_OUTCOME_SENTENCE = r"[^.!?]*\b(?:\d+ of \d+ steps were done|[Nn]othing was \w+)\b[^.!?]*[.!?]"


def _cut_at_end(text: str, room: int, *, words_ok: bool = True) -> str:
    """``text`` in at most ``room`` characters: whole, else cut after its
    last sentence that fits, else (``words_ok``) after its last whole word
    that fits, with "…". Never inside a word. Pure."""
    import re  # noqa: PLC0415

    text = text.strip()
    if len(text) <= room:
        return text
    if room < 2:
        return ""
    head = text[:room]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", text[: room + 1]) if m.end() <= room]
    if ends:
        return head[: ends[-1]].strip()
    if not words_ok:
        return ""
    words = head[: room - 1]
    if text[room - 1:room].strip():  # the cut falls inside a word: drop it
        words = words.rsplit(" ", 1)[0] if " " in words else ""
    words = words.rstrip(" ,;:")
    return f"{words}…" if words else ""


def bell_line(words: str, limit: int = BELL_MAX) -> str:
    """A run's words for the bell's line, at most ``limit`` characters: whole
    when they fit; else the LAST sentence that says how many steps were done
    (or that nothing was done) is kept whole, what comes before it is cut at a
    sentence's end (or a word's, with "…"), and what comes after it is kept
    as whole sentences that fit. Never cut inside a word. Pure."""
    import re  # noqa: PLC0415

    text = " ".join(str(words or "").split())
    if len(text) <= limit:
        return text
    found = list(re.finditer(_OUTCOME_SENTENCE, text))
    keep = found[-1].group(0).strip() if found else ""
    if not keep or len(keep) > limit - 20:
        return _cut_at_end(text, limit)
    start, end = found[-1].start(), found[-1].end()
    head = _cut_at_end(text[:start], limit - len(keep) - 1)
    line = f"{head} {keep}".strip()
    after = _cut_at_end(text[end:], limit - len(line) - 1, words_ok=False)
    return f"{line} {after}".strip() if after else line


class ReplayRefused(ValueError):
    """A yes or a check that cannot be given, with one plain sentence why."""


# --------------------------------------------------------------------------- #
# The run's record
# --------------------------------------------------------------------------- #


class DesktopReplayRun(SQLModel, table=True):
    """One run of a saved desktop task (35-c)."""

    __tablename__ = "desktopreplayrun"

    id: str = Field(primary_key=True)
    schedule: str = Field(default="", index=True)
    task: str = ""
    steps_hash: str = ""
    status: str = ""
    words: str = ""
    step: int = 0
    steps_done: int = 0
    checks_json: str = "[]"
    picture_path: str = ""
    picture_name: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None


def _run_row(rec: DesktopReplayRun) -> dict[str, Any]:
    try:
        checks = json.loads(rec.checks_json or "[]")
    except ValueError:
        checks = []
    return {
        "id": rec.id,
        "schedule": rec.schedule,
        "task": rec.task,
        "status": rec.status,
        "words": rec.words,
        "step": rec.step,
        "steps_done": rec.steps_done,
        "checks": checks if isinstance(checks, list) else [],
        "picture_path": rec.picture_path,
        "picture_url": picture_url(rec.picture_name),
        "started_at": rec.started_at.isoformat() if rec.started_at else None,
        "ended_at": rec.ended_at.isoformat() if rec.ended_at else None,
    }


def write_run(engine: Any, run_id: str, schedule: str, task: str, sha: str, result: ReplayResult) -> dict[str, Any]:
    """Write one run's result in ONE transaction. BLOCKING."""
    with Session(engine) as db:
        rec = db.get(DesktopReplayRun, run_id)
        if rec is None:
            rec = DesktopReplayRun(id=run_id, schedule=schedule, task=task, steps_hash=sha)
        rec.status = result.status
        rec.words = result.words[:WORDS_MAX]
        rec.step = int(result.step or 0)
        rec.steps_done = int(result.steps_done or 0)
        rec.checks_json = json.dumps(result.checks, ensure_ascii=False)
        rec.picture_path = result.picture_path
        rec.picture_name = result.picture_name
        rec.ended_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return _run_row(rec)


def last_runs(engine: Any, schedules: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The newest run of each named schedule. BLOCKING. Never raises."""
    names = [str(n) for n in schedules if n]
    if not names:
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        with Session(engine) as db:
            rows = db.exec(
                select(DesktopReplayRun)
                .where(DesktopReplayRun.schedule.in_(names))  # type: ignore[attr-defined]
                .order_by(DesktopReplayRun.started_at.desc())  # type: ignore[attr-defined]
            ).all()
            for rec in rows:
                out.setdefault(rec.schedule, _run_row(rec))
    except Exception:  # noqa: BLE001 — no table yet: no runs
        log.debug("desktop replay runs not readable", exc_info=True)
    return out


# --------------------------------------------------------------------------- #
# The runs in flight: who the acting tools let through, and their stops
# --------------------------------------------------------------------------- #


class _Live:
    """One run in flight: its stop flag, its turn (the Stop button and key
    stop it, ``desktop/acting.stop``), whether it is the nobody-there run of
    a schedule (``unattended``; the pre-check reads only), and the settings
    Emergency stop is read from live."""

    __slots__ = ("config", "flag", "turn", "unattended")

    def __init__(self, config: Any, turn: str, *, unattended: bool) -> None:
        self.flag = threading.Event()
        self.config = config
        self.turn = turn
        self.unattended = unattended

    def emergency(self) -> bool:
        from ..agents.orchestrator import emergency_stop_on  # noqa: PLC0415

        try:
            return bool(emergency_stop_on(self.config))
        except Exception:  # noqa: BLE001 — unreadable reads as off, as the scheduler reads it
            return False

    def stopped(self) -> bool:
        from . import acting  # noqa: PLC0415

        return self.flag.is_set() or self.emergency() or acting.stopped(self.turn)


_LIVE_LOCK = threading.Lock()
#: The runs in flight, by their ledger session (``dreplay:<run id>``).
_LIVE: dict[str, _Live] = {}


def _live_of(ctx: Any) -> _Live | None:
    """The run in flight ``ctx`` belongs to: a session THIS module made
    (:data:`SESSION_PREFIX`, registered in :data:`_LIVE`), with nobody to
    ask, acting in its own turn. Anything else is None."""
    session = str(getattr(ctx, "session_id", "") or "")
    if not session.startswith(SESSION_PREFIX) or not getattr(ctx, "cannot_ask", False):
        return None
    with _LIVE_LOCK:
        live = _LIVE.get(session)
    if live is None or str(getattr(ctx, "turn_id", "") or "") != live.turn:
        return None
    return live


def in_flight(ctx: Any) -> bool:
    """Whether ``ctx`` is a saved desktop task's run (or its pre-check)
    started by this module: the one door, besides a chat on this PC, the
    desktop reading and acting tools let through (``desktop/tools._chat_page``)."""
    return _live_of(ctx) is not None


def task_turns() -> set[str]:
    """The turns the saved tasks' runs with nobody there act in now: the
    desktop app gives their steps the Stop button and key with or without a
    window (``acting.task_steps``, ``GET /desktop/acting/tasks``), and their
    steps wait ``acting.STOP_SHOWN_TASK_S`` for them. Thread safe, no I/O."""
    with _LIVE_LOCK:
        return {live.turn for live in _LIVE.values() if live.unattended}


def with_nobody_there(ctx: Any) -> bool:
    """Whether ``ctx`` is a schedule's run with nobody there: then a program
    must also "may run with nobody there" (``desktopapp.unattended``), read
    under its lock by the look's and the act's own answer checks."""
    live = _live_of(ctx)
    return live is not None and live.unattended


def nobody_there_refusal(ctx: Any, row: Mapping[str, Any] | None, name: str) -> Any:
    """For a schedule's run with nobody there (:func:`with_nobody_there`):
    the refusal unless the program's saved answer (``row``, the same
    publisher's, read under the program's lock) is act AND "may run with
    nobody there". None for every other call. It never asks."""
    if not with_nobody_there(ctx):
        return None
    if row is not None and str(row.get("access") or "") == "act" and bool(row.get("unattended")):
        return None
    from ..tools.base import ToolResult  # noqa: PLC0415

    text = NOBODY_THERE.format(name=name)
    return ToolResult(ok=False, error=text, output=text, data={"program": name, "nobody_there": True})


def stop_all(platform: Any = None) -> list[str]:
    """Emergency stop's part (``Orchestrator.stop_unattended``): every saved
    desktop task in flight stops before its next step, its run row still
    written. Thread-safe; never raises."""
    with _LIVE_LOCK:
        items = list(_LIVE.items())
    from . import acting  # noqa: PLC0415

    for _sid, live in items:
        live.flag.set()
        try:
            # A step being done now is cut off, its child killed.
            acting.stop(live.turn)
        except Exception:  # noqa: BLE001 — the flag still stops the next step
            log.debug("a saved desktop task's step could not be cut off", exc_info=True)
    return [sid for sid, _live in items]


def _register(session: str, live: _Live) -> None:
    with _LIVE_LOCK:
        _LIVE[session] = live


def _unregister(session: str) -> None:
    with _LIVE_LOCK:
        _LIVE.pop(session, None)


# --------------------------------------------------------------------------- #
# Finding the window and the control
# --------------------------------------------------------------------------- #


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _file_name(path: str) -> str:
    """A program file's own name (``notepad.exe``), from a Windows or a
    POSIX path, case folded."""
    return str(path or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()


def title_key(text: Any) -> str:
    """A window's title as two titles are compared: white space, case and
    a leading mark of changes not saved (:data:`UNSAVED_MARKS`) aside.
    Blank when there is no title to read. Pure."""
    flat = " ".join(str(text or "").split())
    return " ".join(flat.lstrip(UNSAVED_MARKS).split()).casefold()


def unsaved(title: Any) -> bool:
    """Whether a window's title starts with a mark of changes not saved."""
    flat = " ".join(str(title or "").split())
    return bool(flat) and flat[0] in UNSAVED_MARKS


def _same_program(window: Mapping[str, Any], path: str, publisher: str) -> bool:
    from .programs import clean_path  # noqa: PLC0415

    return clean_path(window.get("path")) == path and str(window.get("publisher") or "") == publisher


def _same_window(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    """The same window of the same program and process (its id, program
    file, publisher and process id). Pure."""
    if not a or not b:
        return False
    return ours(a, {str(b.get("id") or ""): b})


#: :func:`pick_window`'s reasons that are about the window's title.
_TITLE_WHYS = ("title", "several", "unsaved", "no_title")


def ours(window: Mapping[str, Any] | None, acted: Mapping[str, Mapping[str, Any]] | None) -> bool:
    """Whether ``window`` is one this run did a step in (``acted``: window id
    -> the window as it was found for that step): the same id, program file,
    publisher and process. Pure."""
    if not window or not acted:
        return False
    was = acted.get(str(window.get("id") or ""))
    if was is None:
        return False
    from .programs import clean_path  # noqa: PLC0415

    return (
        clean_path(window.get("path")) == clean_path(was.get("path"))
        and str(window.get("publisher") or "") == str(was.get("publisher") or "")
        and str(window.get("pid") or "") == str(was.get("pid") or "")
    )


def window_mismatch(
    window: Mapping[str, Any], step: Mapping[str, Any], acted: Mapping[str, Mapping[str, Any]] | None = None
) -> str:
    """Why ``window`` is not the step's window by its title: ``""`` when its
    title is the one the step had when the task was saved (:func:`title_key`),
    else ``"no_title"`` (either title blank: fail closed), ``"title"``, or
    ``"unsaved"``: a window this run has not done a step in whose title
    carries a mark of changes not saved (a typing step replaces a box's whole
    text, so changes someone made there would be lost; the mark a run's own
    step put there is its own). Pure."""
    want = title_key(step.get("title"))
    seen = title_key(window.get("title"))
    if not want or not seen:
        return "no_title"
    if seen != want:
        return "title"
    if unsaved(window.get("title")) and not ours(window, acted):
        return "unsaved"
    return ""


def pick_window(
    windows: Iterable[Mapping[str, Any]],
    step: Mapping[str, Any],
    acted: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """The window a step works in: the program's file and publisher as
    recorded AND the title the step had when the task was saved
    (:func:`window_mismatch`), whether one window of the program is open or
    several: the window is part of the match, never "the only one there
    is". ``(window, "")`` or ``(None, why)``: ``"none"``, ``"moved"``,
    ``"title"`` (no window of the program has that title), ``"several"``
    (more than one has it), ``"unsaved"`` or ``"no_title"``. "moved": no
    window of the recorded file is open, but one whose file names the same
    publisher and has the same name is, from another folder. Both are only
    what that file says of itself, so the words (:data:`MOVED`) never call
    it the same program or an update (H-33). Only the words differ: it is
    never read or acted on (its saved answers are for the recorded file, 35-a).
    ``acted``: the windows this run did a step in (:func:`ours`)."""
    from .programs import clean_path  # noqa: PLC0415

    prog = step.get("program") or {}
    path = clean_path(prog.get("path"))
    publisher = str(prog.get("publisher") or "")
    rows = [w for w in windows or () if isinstance(w, Mapping)]
    mine = [dict(w) for w in rows if _same_program(w, path, publisher)]
    if not mine:
        if path and any(
            str(w.get("publisher") or "") == publisher and _file_name(clean_path(w.get("path"))) == _file_name(path)
            for w in rows if clean_path(w.get("path"))
        ):
            return None, "moved"
        return None, "none"
    if not title_key(step.get("title")):
        return None, "no_title"
    titled = [w for w in mine if title_key(w.get("title")) and title_key(w.get("title")) == title_key(step.get("title"))]
    if not titled:
        return None, "no_title" if not any(title_key(w.get("title")) for w in mine) else "title"
    if len(titled) > 1:
        return None, "several"
    why = window_mismatch(titled[0], step, acted)
    return (titled[0], "") if not why else (None, why)


def _said_title(title: Any) -> str:
    """A window's title as a run's words quote it: bounded, and never words
    that read as instructions to an AI (a title is outside text; the run's
    words reach the bell, the phone and the chat that set it up)."""
    from ..core.promptguard import scan_context  # noqa: PLC0415

    text = _flat(title, TITLE_SAID)
    if not text:
        return "no title that could be read"
    try:
        if scan_context(text, source="a window's title", cap=None).blocked:
            return "a title that reads like instructions to an AI (not repeated here)"
    except Exception:  # noqa: BLE001 — unread is unsaid
        return "a title that could not be checked (not repeated here)"
    return f"“{text}”"


def window_words(
    windows: Iterable[Mapping[str, Any]], step: Mapping[str, Any], why: str, seen: Mapping[str, Any] | None = None
) -> str:
    """What :func:`pick_window`'s ``"title"``, ``"several"``, ``"unsaved"``
    and ``"no_title"`` mean for ``step``, naming both titles (a clause, no
    full stop). ``seen``: the window read, when it is known."""
    from .programs import clean_path  # noqa: PLC0415

    prog = step.get("program") or {}
    name = str(prog.get("name") or "the program")
    want = _flat(step.get("title"), TITLE_SAID)
    if why == "no_title":
        return NO_TITLE.format(name=name)
    if why == "several":
        return SEVERAL_TITLED.format(name=name, want=want)
    mine = [
        w for w in windows or ()
        if isinstance(w, Mapping) and _same_program(w, clean_path(prog.get("path")), str(prog.get("publisher") or ""))
    ]
    if seen is None and why == "unsaved":
        seen = next((w for w in mine if title_key(w.get("title")) == title_key(step.get("title"))), None)
    if seen is None and len(mine) == 1:
        seen = mine[0]
    if why == "unsaved":
        return UNSAVED.format(name=name, seen=_said_title((seen or {}).get("title")))
    if seen is None:
        return OTHER_TITLES.format(count=len(mine), name=name, want=want)
    return OTHER_TITLE.format(name=name, seen=_said_title(seen.get("title")), want=want)


def box_check(node: Mapping[str, Any], text: Any, typed_here: Any = None) -> str:
    """Whether a typing step may type ``text`` into the box ``node``, as the
    look read it just before the step: ``""`` yes, ``"holds"`` (it holds
    other text) or ``"unread"`` (its text could not be read). Typing replaces
    ALL of a box's text (UI Automation SetValue), and a run tells windows
    apart by their title only (a file of the same name in another folder
    looks the same), so only a box that holds nothing, or exactly the text
    the step types (left by an earlier run), or what THIS run typed there
    itself (``typed_here``), white space aside. The look gives no value for
    an empty box (nor for one whose text is its own name). H-33: a box the
    look marks ``unread`` (reading its text failed: ``desktop_worker``) is
    never taken as empty. A box whose text is not read on purpose (a private
    field) is the acting tool's to refuse, in its own words. Pure."""
    from .acting import NOT_READ  # noqa: PLC0415

    if node.get("unread"):
        return "unread"
    value = node.get("value")
    if value is None or value == NOT_READ:
        return ""
    have = " ".join(str(value).split())
    if not have:
        return ""
    return "" if have in {" ".join(str(t).split()) for t in (text, typed_here) if t is not None} else "holds"


def box_ok(node: Mapping[str, Any], text: Any, typed_here: Any = None) -> bool:
    """:func:`box_check` says yes. Pure."""
    return box_check(node, text, typed_here) == ""


def find_controls(nodes: Iterable[Mapping[str, Any]], control: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The controls a look read that ARE the recorded one: the exact role and
    name (white space and case aside), and, when the recording kept the
    program's own id for it, that id too. Only controls a step can be done
    on (with a look id)."""
    role, name, aid = _norm(control.get("role")), _norm(control.get("name")), str(control.get("aid") or "")
    out = [
        dict(n) for n in nodes or ()
        if isinstance(n, Mapping) and n.get("id")
        and _norm(n.get("role")) == role and _norm(n.get("name")) == name
    ]
    if aid:
        out = [n for n in out if str(n.get("aid") or "") == aid]
    return out


def run_checks(checks: Iterable[Mapping[str, Any]], *, title: str, nodes: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each check against ONE read of the window: ``{kind, value, passed}``.
    A blank value never passes (``browser/endstate``'s rules)."""
    from ..browser.endstate import element_present, text_present  # noqa: PLC0415

    rows = [dict(n) for n in nodes or () if isinstance(n, Mapping)]
    words = " ".join(
        " ".join(str(x) for x in (n.get("name"), n.get("value")) if x and x != "(not read)") for n in rows
    )
    out: list[dict[str, Any]] = []
    for check in checks or ():
        kind, value = str(check.get("kind") or ""), str(check.get("value") or "")
        if kind == TITLE:
            passed = bool(value.strip()) and value.casefold() in str(title or "").casefold()
        elif kind == TEXT:
            passed = text_present(words, value)
        elif kind == ELEMENT:
            passed = element_present(rows, {"role": check.get("role") or "", "name": value})
        else:
            passed = False
        row: dict[str, Any] = {"kind": kind, "value": value, "passed": bool(passed)}
        if check.get("role"):
            row["role"] = str(check.get("role"))
        out.append(row)
    return out


def check_words(row: Mapping[str, Any]) -> str:
    kind, value = str(row.get("kind") or ""), str(row.get("value") or "")
    if kind == TITLE:
        return f"the window's title contains “{value}”"
    if kind == TEXT:
        return f"the window shows “{value}”"
    role = str(row.get("role") or "").strip()
    return f"the window shows the {role} “{value}”" if role else f"the window shows “{value}”"


# --------------------------------------------------------------------------- #
# Running the steps
# --------------------------------------------------------------------------- #


def _flat(text: Any, limit: int = 160) -> str:
    return " ".join(str(text or "").split())[:limit]


async def run_steps(
    task: DesktopTask,
    tools: Mapping[str, Any],
    ctx: Any,
    *,
    stopped: Callable[[], bool] | None = None,
    artifacts: Any = None,
    programs: Any = None,
) -> ReplayResult:
    """Do ``task``'s steps in the programs' windows, then its checks, and
    save the picture. ``tools``: the registry's ``desktop_windows`` /
    ``desktop_look`` and the four acting tools. Never raises but for a
    cancel: a step that raises is a failed step, with its number."""
    from . import acting  # noqa: PLC0415

    steps = list(task.steps)
    total = len(steps)
    done = 0
    last_window: dict[str, Any] | None = None
    reading_checks = False
    look_tool = tools.get("desktop_look")
    #: The windows this run did a step in (id -> the window as found for
    #: it), and in which order: the mark of changes not saved its own step
    #: put on a title is its own, and the closing read reads only these.
    acted: dict[str, dict[str, Any]] = {}
    acted_order: list[str] = []
    #: What this run typed, by (window id, control id): a later typing step
    #: may replace only that, or the text it types (:func:`box_ok`).
    typed: dict[tuple[str, str], str] = {}

    def halted() -> bool:
        if stopped is None:
            return False
        try:
            return bool(stopped())
        except Exception:  # noqa: BLE001 — unreadable reads as off
            return False

    def stop(status: str, n: int, words: str) -> ReplayResult:
        # Every stop at a step, whatever stopped it (a look's or an act's
        # refusal, the risk door, a control not found, a raise): once steps
        # before it were done, it never says "Nothing was done" (after_done).
        name = ""
        if 1 <= n <= total:
            name = str((steps[n - 1].get("program") or {}).get("name") or "")
        return ReplayResult(status=status, words=after_done(words, n, done, total, name), step=n,
                            steps_done=done, total=total)

    def halt_words(n: int, before: str) -> ReplayResult:
        live = _live_of(ctx)
        if live is not None and (live.flag.is_set() or live.emergency()):
            return stop(CANCELLED, n, STOPPED_BY_SWITCH.format(before=before, done=done, total=total))
        return stop(CANCELLED, n, STOPPED_BY_YOU.format(n=n, done=done, total=total))

    async def windows() -> list[dict[str, Any]]:
        out = await client.ask({"op": "windows"}, client.WINDOWS_S)
        if not out.get("ok"):
            raise _StepError(str(out.get("error") or "The open windows could not be listed."))
        rows = out.get("windows")
        return [dict(w) for w in rows] if isinstance(rows, list) else []

    def own_window(rows: list[dict[str, Any]], step: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """The closing read's window: the newest one this run did a step in
        that is still open (the same id, program file, publisher and
        process), of the last step's program, whatever its title now (a Save
        renames it). Never another window of the program. ``(window, "")``
        or ``(None, "none" | "moved" | "gone")``."""
        from .programs import clean_path  # noqa: PLC0415

        prog = step.get("program") or {}
        path, publisher = clean_path(prog.get("path")), str(prog.get("publisher") or "")
        here = {str(w.get("id") or ""): w for w in rows if ours(w, acted) and _same_program(w, path, publisher)}
        for wid in reversed(acted_order):
            if wid in here:
                return dict(here[wid]), ""
        _w, why = pick_window(rows, step)
        return None, why if why in ("none", "moved") else "gone"

    async def read(
        step: Mapping[str, Any], depth: int, *, closing: bool = False
    ) -> tuple[dict[str, Any] | None, tuple[str, str, dict[str, Any]] | None]:
        """Find the step's window and read it through ``desktop_look``'s own
        path, ``depth`` deep. ``(seen, None)``, or ``(None, (why, words,
        data))`` with ``why`` one of :func:`pick_window`'s, ``gone``,
        ``unavailable`` and ``refused``: the caller says it in the words that
        are true where it stands (a step not done, or the closing checks not
        read). The title is checked twice: on the run's list of windows, and
        on the look's own read of that window (it lists them again), so a
        window that changed document in between is never acted in. With
        ``closing``, only a window this run did a step in is read."""
        nonlocal last_window
        rows = await windows()
        window, why = own_window(rows, step) if closing else pick_window(rows, step, acted)
        if window is None:
            return None, (why, window_words(rows, step, why) if why in _TITLE_WHYS else "", {})
        if look_tool is None:
            return None, ("unavailable", "", {})
        res = await look_tool.execute({"window": str(window.get("id") or ""), "depth": depth}, ctx)
        if not res.ok:
            data = dict(res.data) if isinstance(res.data, Mapping) else {}
            return None, ("refused", _flat(res.error or res.output, WORDS_MAX), data)
        seen = acting._seen(str(getattr(ctx, "turn_id", "") or ""), "", str(window.get("id") or ""))
        if seen is None:
            return None, ("refused", "", {})
        read_window = seen.get("window") if isinstance(seen.get("window"), Mapping) else {}
        if closing:
            if not ours(read_window, acted):
                return None, ("gone", "", {})
        else:
            if not _same_window(read_window, window):
                return None, ("title", window_words(rows, step, "title", read_window), {})
            again = window_mismatch(read_window, step, acted)
            if again:
                return None, (again, window_words(rows, step, again, read_window), {})
        last_window = dict(read_window or window)
        return seen, None

    def step_missed(n: int, step: Mapping[str, Any], miss: tuple[str, str, dict[str, Any]]) -> ReplayResult:
        """Step ``n`` could not read its window: the run stops there."""
        why, words, data = miss
        name = str((step.get("program") or {}).get("name") or "the program")
        if why == "unsaved":
            # Someone's changes may be there: the person saves or closes them,
            # and leaves the window the task was saved in (saving a new
            # document gives its window a file's name).
            return stop(NEEDS_YOU, n, (
                f"Needs you: {words}, so step {n} ({step_words(step)}) was not done: a step could replace them. "
                f"Before the next run, save or close them, and leave a window of {name} titled "
                f"“{_flat(step.get('title'), TITLE_SAID)}” open with nothing unsaved in it. Nothing was done in it."
            ))
        if why in _TITLE_WHYS:
            return stop(FAILED, n, (
                f"Step {n} did not match: {words}, so the run stopped there. Nothing was done in it."
            ))
        if why == "none":
            lead = f"Needs you: {name} has no window open, and step {n} ({step_words(step)}) works in it. "
            if done == 0:
                return stop(NEEDS_YOU, n, lead + "Open it and run the task again. Nothing was done.")
            # Steps before it WERE done: a new run does them again.
            return stop(NEEDS_YOU, n, lead + (
                f"{done} of {total} steps were done before it; nothing more was done. Open it before the next "
                "run, which starts again from step 1."
            ))
        if why == "moved":
            return stop(NEEDS_YOU, n, "Needs you: " + MOVED.format(
                name=name, what=f"the run stopped before step {n} ({step_words(step)})",
            ) + " Nothing was done.")
        if why == "unavailable":
            return stop(FAILED, n, "Reading program windows is not available on this install.")
        if data.get("nobody_there") or data.get("door"):
            return stop(NEEDS_YOU, n, words if words.startswith("Needs you") else f"Needs you: {words}")
        if not words:
            return stop(FAILED, n, f"Step {n} could not read {name}'s window.")
        return stop(FAILED, n, f"Step {n} could not read {name}'s window: {words}")

    def checks_unread(why: str) -> ReplayResult:
        """Every step was done; the closing read could not be made."""
        return ReplayResult(NOT_PROVED, CHECKS_UNREAD.format(why=why), 0, done, total)

    def checks_missed(step: Mapping[str, Any], miss: tuple[str, str, dict[str, Any]]) -> ReplayResult:
        why, words, data = miss
        name = str((step.get("program") or {}).get("name") or "the program")
        if why == "none":
            return checks_unread(f"{name} has no window open now")
        if why == "moved":
            # H-33: never vouched for (:data:`MOVED`).
            return checks_unread(f"{name} is not open now from the place it was when the task was saved, only a "
                                 "program of the same name from another place")
        if why == "gone":
            return checks_unread(GONE.format(name=name))
        if why == "unavailable":
            return checks_unread("reading program windows is not available on this install")
        if data.get("nobody_there"):
            return checks_unread(f"{name} may not run with nobody there now")
        if data.get("never"):
            return checks_unread(f"{name} is on the list of programs Jarvis never touches")
        if data.get("door"):
            return checks_unread(f"Jarvis may not read {name}'s windows now")
        return checks_unread(f"{name}'s window could not be read")

    async def steps_then_checks() -> ReplayResult:
        nonlocal done, reading_checks
        if total == 0:
            return stop(FAILED, 0, "This task has no steps.")
        for n, step in enumerate(steps, start=1):
            if halted():
                return halt_words(n, f"step {n}")
            # As deep as the chat read to find this control (D: re-found,
            # never guessed; a control below the default depth is still there).
            seen, miss = await read(step, read_depth([step]))
            if miss is not None:
                return step_missed(n, step, miss)
            assert seen is not None
            said = step_words(step)
            hits = find_controls(seen["nodes"], step.get("control") or {})
            if not hits:
                return stop(FAILED, n, f"Step {n} did not match: {said} is not in the window now.")
            if len(hits) > 1:
                ctl = step.get("control") or {}
                return stop(FAILED, n, (
                    f"Step {n} did not match: more than one {_flat(ctl.get('role'), 30)} “{_flat(ctl.get('name'))}” "
                    "is in the window now."
                ))
            kind = step.get("kind")
            box = (str(seen["window"].get("id") or ""), str(hits[0].get("id") or ""))
            # A typing step never types over text this task did not put there
            # (a Save box's name is checked as a path by the acting tool).
            if kind == "type" and not step.get("path_box"):
                why_not = box_check(hits[0], step.get("text"), typed.get(box))
                if why_not:
                    name = str((step.get("program") or {}).get("name") or "the program")
                    words = BOX_UNREAD if why_not == "unread" else BOX_HOLDS
                    return stop(NEEDS_YOU, n, words.format(
                        n=n, said=said, name=name, seen=_said_title(seen["window"].get("title")),
                    ))
            if halted():
                return halt_words(n, f"step {n}")
            tool = tools.get(STEP_TOOL.get(str(step.get("kind") or ""), ""))
            if tool is None:
                return stop(FAILED, n, f"Step {n} is not a step Iron Jarvis knows.")
            args: dict[str, Any] = {"window": str(seen["window"].get("id") or ""), "control": str(hits[0]["id"])}
            if kind == "type":
                args["text"] = str(step.get("text") or "")
            elif kind == "choose":
                args["option"] = str(step.get("option") or "")
            elif kind == "key":
                args["key"] = str(step.get("key") or "")
            res = await tool.execute(args, ctx)
            if res.ok:
                done += 1
                if kind == "type":
                    typed[box] = args["text"]
                wid = str(seen["window"].get("id") or "")
                acted[wid] = dict(seen["window"])
                if wid in acted_order:
                    acted_order.remove(wid)
                acted_order.append(wid)
                continue
            data = res.data if isinstance(res.data, Mapping) else {}
            words = _flat(res.error or res.output, WORDS_MAX)
            if data.get("outcome") == "unknown" and halted():
                return stop(CANCELLED, n, STOPPED_MIDWAY.format(n=n, said=said, done=done, total=total))
            if data.get("outcome") == "stopped" or halted():
                return halt_words(n, f"step {n}")
            if words == _flat(acting.EMERGENCY, 300):
                return stop(CANCELLED, n, STOPPED_BY_SWITCH.format(before=f"step {n}", done=done, total=total))
            if data.get("status") == "denied":
                return stop(NEEDS_YOU, n, (
                    f"Needs you: step {n} ({said}) needs your OK, and nobody was there to give it. Nothing was "
                    "done in it."
                ))
            if data.get("code") == "no_stop":
                return stop(NEEDS_YOU, n, NO_STOP_IN_RUN.format(n=n, said=said))
            if data.get("outcome") == "unknown":
                return stop(FAILED, n, (
                    f"Step {n} ({said}) got no answer in time, so it is not known whether it was done. It was not "
                    "tried again."
                ))
            if data.get("nobody_there") or data.get("door"):
                return stop(NEEDS_YOU, n, words if words.startswith("Needs you") else f"Needs you: {words}")
            return stop(FAILED, n, f"Step {n} ({said}) could not be done: {words}")
        # The checks, on one more read of the window the last steps were
        # done in (never another window of the program), as deep as any step
        # in that program was read.
        if halted():
            return halt_words(total, "its checks")
        reading_checks = True
        last = steps[-1]
        same = [s for s in steps if (s.get("program") or {}).get("path") == (last.get("program") or {}).get("path")]
        seen, miss = await read(last, read_depth(same), closing=True)
        if miss is not None:
            return checks_missed(last, miss)
        assert seen is not None
        checks = run_checks(task.checks, title=str(seen["window"].get("title") or ""), nodes=seen["nodes"])
        failed = [c for c in checks if not c.get("passed")]
        if not checks:
            return ReplayResult(NOT_PROVED, "Could not prove it finished: this task has nothing to check it by.",
                                0, done, total, checks)
        if failed:
            return ReplayResult(NOT_PROVED, f"Could not prove it finished: {check_words(failed[0])} was not true.",
                                0, done, total, checks)
        return ReplayResult(DONE, "Done: " + "; ".join(check_words(c) for c in checks[:3]) + ".", 0, done, total, checks)

    try:
        result = await steps_then_checks()
    except asyncio.CancelledError:
        raise
    except _StepError as exc:
        if reading_checks:
            result = checks_unread("the open windows could not be listed")
        else:
            n = max(1, min(done + 1, total))
            result = stop(FAILED, n, f"Step {n} could not be done: {exc}")
    except Exception as exc:  # noqa: BLE001 — a step that raises is a failed step
        log.warning("a saved desktop task's step raised", exc_info=True)
        if reading_checks:
            result = checks_unread(f"reading its window failed ({type(exc).__name__})")
        else:
            n = max(1, min(done + 1, total))
            result = stop(FAILED, n, f"Step {n} could not be done ({type(exc).__name__}).")
    await take_picture(result, last_window, ctx, artifacts=artifacts, programs=programs)
    return result


def read_depth(steps: Iterable[Mapping[str, Any]]) -> int:
    """How deep a run reads a window for ``steps``: the look's default, or
    deeper when the chat read deeper to find one of their controls (each
    step keeps its control's depth, ``recording.note``). At most the look's
    bound."""
    from .recording import DEPTH_DEFAULT, DEPTH_MAX  # noqa: PLC0415

    deepest = DEPTH_DEFAULT
    for step in steps or ():
        depth = (step.get("control") or {}).get("depth") if isinstance(step, Mapping) else None
        if isinstance(depth, int) and not isinstance(depth, bool):
            deepest = max(deepest, depth)
    return min(DEPTH_MAX, deepest)


class _StepError(Exception):
    """A child that could not list the windows: the step fails, in words."""


async def _may_picture(window: dict[str, Any], ctx: Any, programs: Any) -> tuple[list[str], set[int]] | None:
    """Whether the closing picture may be taken now, read just before it as
    the look reads before each step: the run was not stopped (the Stop
    button or key, Emergency stop, ``stop_all``), the never list does not
    name the window, and the program's saved answer, read under its lock,
    still lets this run read it (with nobody there: act AND "may run with
    nobody there", :func:`nobody_there_refusal`). ``(never list, own
    processes)`` for the child, or None: no picture."""
    from .never import never_hit, own_pids  # noqa: PLC0415
    from .tools import _lock_for, may_read, program_name  # noqa: PLC0415

    live = _live_of(ctx)
    if live is None or live.stopped() or programs is None:
        return None
    path = str(window.get("path") or "")
    if not path:
        return None
    extra = await asyncio.to_thread(programs.never_names)
    mine = await asyncio.to_thread(own_pids)
    if never_hit(window, extra, mine) is not None:
        return None
    async with _lock_for(path):
        row = await asyncio.to_thread(programs.get, path)
        if not may_read(row, window) or nobody_there_refusal(ctx, row, program_name(window)) is not None:
            return None
    if live.stopped():
        return None
    return extra, mine


async def take_picture(
    result: ReplayResult, window: dict[str, Any] | None, ctx: Any, *, artifacts: Any, programs: Any
) -> None:
    """A picture of the last window the run READ (never one it did not),
    through the reading child with the never list, saved in the artifact
    store; its absolute path goes on ``result``. Only when the window may
    still be read (:func:`_may_picture`): a run stopped, or a yes taken back
    since the last step, takes none. None saved: the words say so."""
    said = result.words.strip()
    if said and said[-1] not in ".!?":
        said += "."
    if window is not None and artifacts is not None:
        from ..browser.screenshot import save_capture  # noqa: PLC0415

        try:
            allowed = await _may_picture(window, ctx, programs)
            if allowed is None:
                result.words = (said + " " + NO_PICTURE_TAKEN).strip()
                return
            extra, mine = allowed
            out = await client.ask({
                "op": "picture", "window": window.get("id"), "pid": window.get("pid"), "path": window.get("path"),
                "never": extra, "own_pids": sorted(mine),
            }, client.PICTURE_S)
            if out.get("ok") and out.get("png"):
                turn = str(getattr(ctx, "turn_id", "") or "turn")
                saved = await save_capture(
                    artifacts, str(out["png"]), name=f"desktop/{turn}/proof", filename="window.png",
                    session_id=str(getattr(ctx, "session_id", "") or "") or None,
                )
                result.picture_path = str(saved.abs_path)
                result.picture_name = str(saved.name)
                return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the outcome stands
            log.info("a saved desktop task's picture could not be saved", exc_info=True)
    result.words = (said + " " + NO_PICTURE).strip()


def replay_args(task: str, sha: str) -> dict[str, str]:
    """The EXACT arguments a schedule runs a task with, which its standing OK
    is minted for: the task's name and the hash of ``steps.json``."""
    return {"task": str(task), "steps": str(sha)}


# --------------------------------------------------------------------------- #
# Consent for running with nobody there (D-35.3): once per program, by name
# --------------------------------------------------------------------------- #

#: ONE lock for every consent check and write (the programs' rows and the
#: schedule's standing OK are written together, never half).
_CONSENT_LOCK = threading.Lock()


def _schedule_task(platform: Any, schedule: str) -> tuple[Any, dict[str, Any]]:
    sched = getattr(platform, "scheduler", None)
    row = sched.get(schedule) if sched is not None else None
    if row is None:
        raise ReplayRefused(f"There is no schedule called “{_flat(schedule, 80)}”.")
    payload = row.decoded_payload() if hasattr(row, "decoded_payload") else {}
    payload = payload if isinstance(payload, dict) else {}
    if not isinstance(payload.get(KNOB), str) or not payload.get(KNOB):
        raise ReplayRefused(f"The schedule “{_flat(schedule, 80)}” does not run a recorded task in a program's window.")
    return row, payload


def _home(platform: Any) -> Path:
    return Path(getattr(getattr(platform, "config", None), "home", "") or ".")


def _load(platform: Any, name: str) -> DesktopTask:
    try:
        return load_task(_home(platform), name)
    except TaskRefused as exc:
        raise ReplayRefused(str(exc)) from None


def consent_state(platform: Any, schedule: str) -> dict[str, Any]:
    """What running ``schedule`` with nobody there still needs: each program
    by name (allowed or not, and whether Jarvis may act in it at all) and
    whether its standing OK for THIS task is live. BLOCKING."""
    from ..core.grants import args_hash  # noqa: PLC0415

    _row, payload = _schedule_task(platform, schedule)
    task = _load(platform, str(payload.get(KNOB)))
    store = getattr(platform, "desktop_programs", None)
    rows = []
    for path, prog in task.programs.items():
        saved = store.get(path) if store is not None else None
        same = saved is not None and str(saved.get("publisher") or "") == prog["publisher"]
        rows.append({
            "path": path,
            "name": prog["name"],
            "may_act": bool(same and saved.get("access") == "act"),
            "allowed": bool(same and saved.get("access") == "act" and saved.get("unattended")),
        })
    grants = getattr(platform, "grants", None)
    live = False
    if grants is not None:
        args = replay_args(task.name, task.sha)
        hit = grants.match([("schedule", schedule)], REPLAY_TOOL, args, touch=False)
        live = hit is not None and hit.args_hash == args_hash(REPLAY_TOOL, args)
    return {
        "schedule": schedule,
        "task": task.name,
        # The version of the task these steps were read from: the row's
        # Allow sends it back, and a yes is kept only for that version
        # (:func:`allow_schedule`).
        "steps_hash": task.sha,
        "programs": rows,
        # Every step as it will run, read from steps.json by code: a typing
        # step with the text it types every time, so the person reads it on
        # the row before Allow (it passed the redaction mask when saved and
        # again when read, so it is not a secret).
        "steps": [
            {"n": n, "kind": str(step.get("kind") or ""), "words": step_words(step, with_text=True)}
            for n, step in enumerate(task.steps, start=1)
        ],
        "allowed": live and all(r["allowed"] for r in rows),
        "ok_live": live,
    }


def allow_schedule(platform: Any, schedule: str, programs: Iterable[str], steps_hash: str) -> dict[str, Any]:
    """The person's yes to running ``schedule``'s task with nobody there.
    ``programs`` must name EVERY program the task works in (by its file; the
    card names each one); each gets "may run with nobody there" and the
    schedule a standing OK for the exact arguments (:func:`replay_args`).
    ``steps_hash`` is the version of the task the row showed
    (:func:`consent_state`): a task changed since (or no version) is refused
    in :data:`CHANGED_SINCE_SHOWN`, so the yes is for the steps the person
    read. Every program must already let Jarvis act in it (its own answer,
    kept). The checks and both writes happen under one lock; the programs'
    rows are written in one transaction (``DesktopPrograms.mark_unattended``),
    and a failed write takes the OK back. BLOCKING."""
    from ..core.grants import args_hash  # noqa: PLC0415
    from .programs import clean_path  # noqa: PLC0415

    named = sorted({clean_path(p) for p in (programs or ()) if clean_path(p)})
    shown = str(steps_hash or "").strip()
    with _CONSENT_LOCK:
        _row, payload = _schedule_task(platform, schedule)
        task = _load(platform, str(payload.get(KNOB)))
        if not shown or shown != task.sha:
            raise ReplayRefused(CHANGED_SINCE_SHOWN)
        wanted = task.programs
        if named != sorted(wanted):
            names = ", ".join(p["name"] for p in wanted.values())
            raise ReplayRefused(f"The programs named are not the ones this task works in ({names}). Nothing was changed.")
        store = getattr(platform, "desktop_programs", None)
        grants = getattr(platform, "grants", None)
        if store is None or grants is None:
            raise ReplayRefused("This install cannot keep that yes. Nothing was changed.")
        # H-33 (35-c's validator): a program whose "may run with nobody
        # there" is off now had every earlier yes for it taken back (Turn
        # off, a switch, the never list). Any other schedule's yes still live
        # for it is from before that (an install before H-33 kept them), and
        # this Allow must not bring it back: it goes first.
        off = [path for path in wanted if not ((store.get(path) or {}).get("unattended"))]
        if off:
            take_back(platform, off, keep_schedule=schedule)
        args = replay_args(task.name, task.sha)
        grant = grants.create(
            "schedule", schedule, REPLAY_TOOL, args_hash(REPLAY_TOOL, args),
            _flat(f"Run the recorded task “{task.name}” in {', '.join(p['name'] for p in wanted.values())} "
                  "with nobody there", 160),
        )
        try:
            store.mark_unattended({path: prog["publisher"] for path, prog in wanted.items()})
        except (LookupError, PermissionError) as exc:
            grants.revoke(grant.id)
            key = str(exc.args[0] if exc.args else "")
            who = wanted.get(key, {}).get("name") or "one of its programs"
            if isinstance(exc, PermissionError):
                raise ReplayRefused(
                    f"{who} is on the list of programs Jarvis never touches, so it cannot run there. Nothing was changed."
                ) from None
            raise ReplayRefused(
                f"Jarvis may not act in {who} yet (or it changed since the task was saved). Let Jarvis act there "
                "in a chat first, or choose Read and act for it under Settings › Permissions & ledger › Programs. "
                "Nothing was changed."
            ) from None
        except Exception:
            grants.revoke(grant.id)
            raise
        # An OK for an older version of the task runs nothing (the hash
        # differs); it is taken back so the row lists one.
        for old in grants.list("schedule", schedule):
            if old.tool == REPLAY_TOOL and old.id != grant.id:
                grants.revoke(old.id)
    return {"schedule": schedule, "task": task.name, "programs": named, "grant_id": grant.id}


def take_back(platform: Any, paths: Iterable[str], *, keep_schedule: str = "") -> int:
    """H-33 (35-c's validator): every schedule's standing OK to run a recorded
    task that works in one of the programs ``paths`` is revoked (that
    schedule's own, ``keep_schedule``, aside), so each needs its own two-press
    Allow again. Called when a program's "may run with nobody there" is taken
    back (Settings › Programs' Turn off, a switch, an answer, the never list:
    ``DesktopPrograms.on_taken_back``) and before an Allow turns it on again.
    Before, only the program's flag went, and the next Allow on ANOTHER
    schedule in that program turned it on again under every earlier yes. A
    schedule whose task cannot be read loses its yes too (the safe side).
    Returns how many were revoked. BLOCKING; never raises."""
    from .programs import clean_path  # noqa: PLC0415

    keys = {clean_path(p) for p in (paths or ()) if clean_path(p)}
    grants = getattr(platform, "grants", None)
    if not keys or grants is None:
        return 0
    done = 0
    try:
        for grant in grants.list("schedule", live_only=True):
            if grant.tool != REPLAY_TOOL or (keep_schedule and grant.scope_id == keep_schedule):
                continue
            try:
                _row, payload = _schedule_task(platform, grant.scope_id)
                works_in: "set[str] | None" = set(_load(platform, str(payload.get(KNOB))).programs)
            except Exception:  # noqa: BLE001 — unreadable: taken back
                works_in = None
            if works_in is None or keys & works_in:
                if grants.revoke(grant.id) is not None:
                    done += 1
    except Exception:  # noqa: BLE001 — a yes not taken back still meets the program's own check
        log.warning("a schedule's yes for a recorded task could not be taken back", exc_info=True)
    return done


def wire_take_back(platform: Any) -> None:
    """Hand the programs' store its :func:`take_back` (held weakly: the
    store must not keep the platform alive). Never raises."""
    import weakref  # noqa: PLC0415

    store = getattr(platform, "desktop_programs", None)
    if store is None:
        return
    ref = weakref.ref(platform)

    def _taken_back(paths: list[str]) -> None:
        live = ref()
        if live is not None:
            take_back(live, paths)

    try:
        store.on_taken_back = _taken_back
    except Exception:  # noqa: BLE001
        log.warning("the programs' store could not be told to take back schedules' yeses", exc_info=True)


# --------------------------------------------------------------------------- #
# The schedule's knob (checked at add, at patch and at each run)
# --------------------------------------------------------------------------- #


def check_schedule_knob(platform: Any, payload: Mapping[str, Any]) -> None:
    """Refuse a schedule that runs a saved desktop task when it cannot
    (raises ``scheduling.knobs.KnobError``): not Windows, no such task (its
    steps and checks read and checked again), or a recorded browser task
    beside it. Local only work may run one: no model is used and nothing
    leaves this PC. BLOCKING."""
    from ..scheduling.knobs import KnobError  # noqa: PLC0415

    if KNOB not in payload:
        return
    if "browser" in payload or "replay" in payload:
        raise KnobError("A schedule runs either a recorded task in the Jarvis browser or one in a program's window, not both.")
    name = payload.get(KNOB)
    if not isinstance(name, str) or not name.strip():
        raise KnobError("desktop must name the recorded task to run in a program's window")
    if not client.available():
        raise KnobError(NOT_WINDOWS.format(name=_flat(name, 80)))
    try:
        load_task(_home(platform), name)
    except TaskRefused as exc:
        raise KnobError(str(exc)) from None


# --------------------------------------------------------------------------- #
# The pre-check (changes nothing): the row's Check it, and a rehearsal
# --------------------------------------------------------------------------- #


def tools_of(reg: Any) -> dict[str, Any]:
    """The registry's own reading and acting tools a run goes through."""
    out: dict[str, Any] = {}
    for name in ("desktop_windows", "desktop_look", *ACTS_THROUGH):
        tool = reg.get(name) if reg is not None else None
        if tool is not None:
            out[name] = tool
    return out


def _precheck_window_words(clause: str, why: str, step: Mapping[str, Any]) -> str:
    """Check it's words for a window that is not the first step's."""
    text = clause[:1].upper() + clause[1:]
    if why == "unsaved":
        return (f"{text}, so the task would not run in it: a step could replace them. Save or close them, and "
                f"leave a window titled “{_flat(step.get('title'), TITLE_SAID)}” open with nothing unsaved in it, "
                "then check again.")
    if why == "several":
        return f"{text}; close the others, then check again."
    if why == "no_title":
        return f"{text}, so the task would not run in it."
    return f"{text}, so the task would not run in it. Open the window it was saved in, then check again."


async def precheck(platform: Any, name: str) -> dict[str, Any]:
    """Find the task's first window (its program AND the title it had when
    the task was saved, as a run finds it: :func:`pick_window`), read it
    through ``desktop_look``'s own path (the never list, the program's
    answer, the border), check its title again on that read, and say
    whether the control its first step needs is there. Reads only: nothing
    is pressed, typed, chosen or keyed (no acting tool is called)."""
    from ..tools.base import ToolContext  # noqa: PLC0415

    try:
        task = await asyncio.to_thread(load_task, _home(platform), name)
    except TaskRefused as exc:
        return {"ok": False, "words": str(exc)}
    if not client.available():
        return {"ok": False, "words": NOT_WINDOWS.format(name=task.name)}
    look = tools_of(getattr(platform, "registry", None)).get("desktop_look")
    if look is None:
        return {"ok": False, "words": "Reading program windows is not available on this install."}
    first = task.steps[0]
    prog = str(first["program"]["path"])
    wanted = [s for s in task.steps if s["program"]["path"] == prog]
    run_id = new_id("dcheck")
    ctx = ToolContext(
        workspace=_home(platform), session_id=SESSION_PREFIX + run_id, agent_run_id=run_id,
        turn_id=TURN_PREFIX + run_id, config=getattr(platform, "config", None),
        event_bus=getattr(platform, "event_bus", None), engine=getattr(platform, "engine", None), cannot_ask=True,
    )
    _register(ctx.session_id, _Live(getattr(platform, "config", None), ctx.turn_id, unattended=False))
    try:
        out = await client.ask({"op": "windows"}, client.WINDOWS_S)
        if not out.get("ok"):
            return {"ok": False, "words": str(out.get("error") or "The open windows could not be listed.")}
        rows = [dict(w) for w in (out.get("windows") or []) if isinstance(w, Mapping)]
        window, why = pick_window(rows, first)
        who = first["program"]["name"]
        if window is None:
            if why in _TITLE_WHYS:
                return {"ok": False, "words": _precheck_window_words(window_words(rows, first, why), why, first)}
            if why == "moved":
                return {"ok": False, "words": MOVED.format(name=who, what="the task cannot run in it")}
            return {"ok": False, "words": f"{who} has no window open. Open it, then check again."}
        res = await look.execute({"window": str(window.get("id") or ""), "depth": read_depth([first])}, ctx)
        if not res.ok:
            return {"ok": False, "words": _flat(res.error or res.output, 300)}
        from . import acting  # noqa: PLC0415

        seen = acting._seen(ctx.turn_id, "", str(window.get("id") or ""))
        read_window = (seen or {}).get("window") if isinstance((seen or {}).get("window"), Mapping) else None
        again = "title" if not _same_window(read_window, window) else window_mismatch(read_window or {}, first)
        if again:
            return {"ok": False, "words": _precheck_window_words(
                window_words(rows, first, again, read_window), again, first,
            )}
        nodes = seen["nodes"] if seen else []
        missing = [s for s in wanted[:1] if len(find_controls(nodes, s["control"])) != 1]
        if missing:
            ctl = missing[0]["control"]
            return {"ok": False, "words": (
                f"{who} is open, but its window does not show exactly one {_flat(ctl.get('role'), 30)} "
                f"“{_flat(ctl.get('name'))}”, which the first step needs."
            )}
        why_not = ""
        if first.get("kind") == "type" and not first.get("path_box"):
            why_not = box_check(find_controls(nodes, first["control"])[0], first.get("text"))
        if why_not:
            ctl = first["control"]
            return {"ok": False, "words": (PRECHECK_UNREAD if why_not == "unread" else PRECHECK_BOX).format(
                who=who, seen=_said_title((read_window or window).get("title")), role=_flat(ctl.get("role"), 30),
                name=_flat(ctl.get("name")),
            )}
        return {"ok": True, "words": f"Ready: {who} is open, and its window has what the first step needs. Nothing was changed."}
    finally:
        _unregister(ctx.session_id)


# --------------------------------------------------------------------------- #
# A schedule's run, with nobody there
# --------------------------------------------------------------------------- #


def _step_denied_words(platform: Any, name: str) -> str:
    from ..tools.permissions import PermissionMode  # noqa: PLC0415

    for tool in ACTS_THROUGH:
        try:
            if platform.permissions.mode_for(tool) is PermissionMode.DENY:
                return STEP_DENIED.format(what=_STEP_DENIED_WHAT[tool], name=name)
        except Exception:  # noqa: BLE001
            continue
    return STEP_DENIED.format(what="A step of it", name=name)


def _from_tool(result: Any) -> tuple[str, str, dict[str, Any]]:
    data = dict(result.data) if isinstance(getattr(result, "data", None), Mapping) else {}
    status = str(data.get("status") or "")
    words = str(result.output or result.error or "").strip()
    if status in OUTCOMES:
        return status, str(data.get("words") or words), data
    if status == "refused":
        return FAILED, words, data
    return "", words, data


async def fire(platform: Any, schedule: str, payload: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Run ``schedule``'s saved desktop task with nobody there, through the
    real registry. Returns ``(status, words, run row)``; every run writes its
    row and publishes the recorded task's event. Never raises (a cancel
    still writes the row, then goes on)."""
    from ..scheduling.knobs import KnobError  # noqa: PLC0415
    from ..tools.base import ToolContext  # noqa: PLC0415
    from ..tools.permissions import PermissionMode  # noqa: PLC0415

    run_id = new_id("dreplay")
    cancelled = False
    name = str(payload.get(KNOB) or "") if isinstance(payload, Mapping) else ""
    sha = ""
    result = ReplayResult(FAILED, "The recorded task did not run.")
    try:
        await asyncio.to_thread(check_schedule_knob, platform, payload if isinstance(payload, Mapping) else {})
        task = await asyncio.to_thread(load_task, _home(platform), name)
    except (KnobError, TaskRefused) as exc:
        result = ReplayResult(FAILED, str(getattr(exc, "detail", "") or exc))
    except asyncio.CancelledError:
        cancelled = True
        result = ReplayResult(FAILED, STOPPED)
    except Exception as exc:  # noqa: BLE001 — every run writes a result
        result = ReplayResult(FAILED, f"The recorded task could not run ({type(exc).__name__}).")
    else:
        sha = task.sha
        try:
            base_denied = platform.permissions.mode_for(REPLAY_TOOL) is PermissionMode.DENY
            folder = Path(task.folder) if task.folder else _home(platform)
            ctx = ToolContext(
                workspace=folder, session_id=SESSION_PREFIX + run_id, agent_run_id=run_id,
                turn_id=TURN_PREFIX + run_id, config=platform.config, event_bus=platform.event_bus,
                engine=platform.engine, cannot_ask=True,
            )
            _register(ctx.session_id, _Live(platform.config, ctx.turn_id, unattended=True))
            try:
                answer = await platform.registry.invoke(
                    REPLAY_TOOL, replay_args(task.name, task.sha), ctx, platform.permissions,
                    # The run's own ask: no setting lifts it, only the
                    # schedule's standing OK for these exact arguments; a
                    # Deny stays a Deny.
                    {REPLAY_TOOL: PermissionMode.DENY.value if base_denied else PermissionMode.ASK.value},
                    grants=getattr(platform, "grants", None),
                    scopes=[("schedule", schedule)],
                    deadline_s=REPLAY_DEADLINE_S,
                )
            finally:
                _unregister(ctx.session_id)
            status, words, data = _from_tool(answer)
            if not status and base_denied:
                status, words = FAILED, DENIED.format(name=task.name)
            if not status:
                if "set to Deny" in words:
                    status, words = FAILED, _step_denied_words(platform, task.name)
                elif str(getattr(answer, "error", "") or "").startswith("permission denied"):
                    status, words = NEEDS_YOU, CONSENT_NEEDED.format(name=schedule)
                else:
                    status = FAILED
            result = ReplayResult(
                status, words or "The recorded task did not run.",
                step=int(data.get("step") or 0), steps_done=int(data.get("steps_done") or 0),
                total=int(data.get("total") or 0),
                checks=list(data.get("checks") or []) if isinstance(data.get("checks"), list) else [],
                picture_path=str(data.get("picture_path") or ""),
                picture_name=str(data.get("picture_name") or ""),
            )
        except asyncio.CancelledError:
            cancelled = True
            result = ReplayResult(FAILED, STOPPED)
        except Exception as exc:  # noqa: BLE001 — every run writes a result
            log.warning("a saved desktop task's run raised", exc_info=True)
            result = ReplayResult(FAILED, f"The recorded task could not run ({type(exc).__name__}).")
    try:
        row = await asyncio.to_thread(write_run, platform.engine, run_id, schedule, name, sha, result)
    except Exception:  # noqa: BLE001
        log.warning("a saved desktop task's run could not be written", exc_info=True)
        row = {"id": run_id, "status": result.status, "words": result.words,
               "picture_path": result.picture_path, "picture_url": picture_url(result.picture_name)}
    try:
        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            maybe = bus.publish(EVENT_FINISHED, {
                "schedule": schedule, "status": result.status, "words": bell_line(result.words),
                "picture_url": row.get("picture_url") or "", "run_id": run_id, "where": "desktop",
            })
            if asyncio.iscoroutine(maybe):
                await maybe
    except Exception:  # noqa: BLE001
        log.debug("the desktop task's bell event was not published", exc_info=True)
    if cancelled:
        raise asyncio.CancelledError
    return result.status, result.words, row


__all__ = [
    "ACTS_THROUGH", "CHECK_KINDS", "DesktopReplayRun", "KNOB", "REPLAY_TOOL", "ReplayRefused", "allow_schedule",
    "bell_line", "check_schedule_knob", "consent_state", "fire", "find_controls", "in_flight", "last_runs",
    "pick_window", "precheck", "replay_args", "run_checks", "run_steps", "stop_all", "task_turns",
    "with_nobody_there",
    # H-33
    "BOX_UNREAD", "PRECHECK_UNREAD", "box_check", "take_back", "wire_take_back",
]
