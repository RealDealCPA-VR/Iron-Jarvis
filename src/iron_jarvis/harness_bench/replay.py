"""28-c (R5.19): THE NIGHTLY TEST FROM YOUR OWN PAST CHANGES.

Idea 28 ("which model is best on my code"), phase c. A folder the user
turned the nightly test on for (``nightly_test_folders``, D-28.3: empty by
default) has its past KEPT changes given again, at night, to the models of
its coding record, and each is graded by the folder's own check with the
tests that change added. The panel "This folder's record" then shows a
second line per model, "Nightly test: passed 4 of 6", apart from the real
work. It chooses nothing (D-28.1).

ONE TASK, from one kept piece of a Chat › Code session (a ``work`` row of
the coding record: kept, its own check passed, a reply that names the files
it changed):

* the REQUEST is the user's own first message of that session, so a piece
  makes a task only when its reply answered that message (no message of the
  user's, a steer during a reply included, came before it) and its change is
  the session's FIRST kept change (the change of its first kept reply,
  whatever that reply's check said): a later change answered a later
  message;
* the CHANGE holds that request's work alone: a commit that also may hold
  other work the coding record kept as it happened (a reply to a later
  message, another session's reply, a coding tool's turn:
  :func:`_holds_other_work`, file by file: a file of that work no commit
  touched since it ended, its files read where the record keeps them (a
  coding tool's steps in its session's log, a kept attempt's card); work
  whose files cannot be read may have touched any file, unless the record
  kept it before the change's parent was made) makes no task, and neither
  does one whose earlier work
  was not all read (read by time up to the change, at most
  :data:`OTHERS_READ` rows: what was not read is never taken as not there);
  work the record never saw (edits made by hand, what a reply changed by a
  command beside the files its own file tools named) is not told apart;
* ONE TASK PER CHANGE: replies to the first message that one commit kept
  (the user committed once after several) are one task, the oldest piece's
  (:func:`one_per_change`), and a change drawn for a model and version is
  never drawn again through another piece (:func:`drawn_changes`);
* the STARTING FOLDER is the commit before the kept change (the oldest
  commit on the folder's current branch, made at or after the reply ended,
  that changed one of its files), exported with ``git archive`` into a
  scratch folder: files only, no ``.git``, no later commit;
* the GRADE is the folder's own check command from that reply's finish
  record, run in a copy of the model's finished folder AFTER the run, with
  every test file and the check's own runner and configuration as the kept
  change had them and none the model added (:func:`lay_grade`: the files the
  command names and :data:`RUNNER_FILES` by name in any folder; one the kept
  change itself changed is its work, so the model's stands).

A task is used only when the check PASSES on the kept change itself and does
NOT pass on the folder before it with those tests (:func:`validate`): so a
"failed" is the model's, never a missing environment or a test that passes
anyway. The check borrows the folder's own ``.venv`` / ``node_modules``
(``harness/main_env``); nothing is installed. The folder before the change
is checked exactly as a model that changed nothing would be graded
(:func:`lay_grade`).

THE HELD-OUT RULES:

1. the graded tests never enter the run folder (:func:`leaks`, before the
   run) or the model's context: every request the run's model is sent is
   read first (off the loop), and one that carries a line of the graded
   tests the run did not make itself is never sent (:class:`HeldOutLeak`;
   the run is then not counted). The graded lines are only those no file of
   the parent holds (a shared import is not held-out text), and a line the
   model wrote (its own turns, or a file it changed) is its own. The run's
   reads are confined to its folder (``fs_policy.confine_reads``), it may
   use only :data:`REPLAY_TOOLS` (no command, no web, no extension, no
   helper, no memory tool), and every card it raises is declined. Every
   request in the run's name goes to the model tested or is never sent
   (:meth:`_Guard.fenced`: the run is then not counted), and the team's
   reviewer never reads a run's plan or change (``chat_turn.finish_for_turn``
   reads :func:`in_run`);
2. its rows (``source="replay"``) are read by nothing but this module's view
   (:func:`nightly`); every other reader of the coding record leaves them
   out (``scoreboard._real``), pinned by ``tests/test_scoreboard_replay_heldout.py``;
   and a run's turn TEACHES NOTHING (:func:`in_run`: no example of the
   user's words for the lookup's routing, no miss and nothing that went
   wrong for Improvements);
3. one task runs ONCE per tool, model and app version: the row's ``ref`` is
   that tuple (:func:`replay_ref`), written as a claim BEFORE the run, so a
   night draws only tasks not drawn before;
4. a figure never mixes app versions: each model's line is its newest
   version's alone.

SPENDING (D-28.2): only a model on this PC, on the user's network or on a
plan with room; never one that bills per use; only while each account is
under 70% of its limits (read before each run and every
:data:`ACCOUNT_LOOK_S` during one); Local only work only on a model that
stays on the network (``improve/budget.may_spend``, the night review's own
rule, without the night review's own request tally). Its own cap: at most
:data:`RUNS_A_NIGHT` runs a night, all folders together, counted under the
coding record's lock in the claim's own transaction (and read again before
every check), each run at most :data:`REQUESTS_A_TEST` requests (the guard
refuses the next). Only in the night window, while Iron Jarvis is idle
(``night_review.busy_reason``) and never under Emergency stop, all read
before EVERY check and EVERY test; Emergency stop also ends a running check
(its tree killed) and a running test at once, and an account near its limit
ends a running test within :data:`ACCOUNT_LOOK_S`; the user coming back does
NOT end a test already under way (at most :data:`RUN_TIMEOUT_S`, then its
check). A step that raises is a failed step: a change that cannot be copied
or checked is kept as unusable with its reason, and anything else that goes
wrong in one folder is said for that folder while the look moves on. Runs are NOT in a sealed room
(29's room needs a git copy of the folder; the run folder has no ``.git``):
each row says so. Each folder's outcome of a night is kept
(:data:`STATUS_FILE`), so the panel and chat say why a night tested nothing.

Build › Code's coding tools (Claude Code, Codex and the rest) are not run at
night: each would start the real tool unattended.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import secrets
import shlex
import shutil
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..harness import scoreboard as SB
from . import replay_folders as RF

log = logging.getLogger(__name__)

#: The most model runs the nightly test makes in one night, every folder
#: together.
RUNS_A_NIGHT = 4
#: The newest kept pieces read in one folder in one pass.
PIECES_READ = 60
#: The most graded tests one task carries.
TESTS_MAX = 20
#: A folder bigger than this is never copied for a test.
EXPORT_BYTES_MAX = 300 * 1024 * 1024
EXPORT_FILES_MAX = 20_000
#: One run's bound. A test sends the model at most :data:`REQUESTS_A_TEST`
#: requests (its rounds, and every other request made in its name): the
#: guard refuses the next one. This cap is the nightly test's own, apart from
#: the night review's request limit (``night_review_requests``).
RUN_TIMEOUT_S = 900.0
REQUESTS_A_TEST = 40
RUN_ROUNDS = REQUESTS_A_TEST
#: One check's bound, and how often a running check reads Emergency stop.
CHECK_TIMEOUT_S = 300.0
STOP_LOOK_S = 0.5
#: The most tasks one look checks before it is used (each check runs the
#: folder's own check command twice): the next look checks the next one.
VALIDATIONS_A_LOOK = 1
#: How long the panel looks through a folder's kept pieces for one that
#: makes a task (bounded git reads; kept per process). Past it the switch is
#: offered: not known yet is never "nothing can be tested".
OFFER_LOOK_S = 2.0
#: The nightly test's own small file in the home folder: per folder, the
#: newest night it looked, how many tests it graded there and, when none,
#: why not.
STATUS_FILE = "nightly-test.json"
STATUS_KEEP = 200
#: How often a running test reads its account's room again.
ACCOUNT_LOOK_S = 60.0
#: A graded test's line this long or longer is its own text.
LEAK_LINE_CHARS = 40
#: The request's bound.
REQUEST_CHARS = 20_000
#: A run's tool session: ``bench-`` (the approvals and the autonomy metrics
#: count its asks as the benchmark's, never the user's).
SESSION_PREFIX = "bench-replay-"
#: A run left "running" by a stop of Iron Jarvis.
ORPHAN_AFTER = timedelta(seconds=RUN_TIMEOUT_S * 2)

HOW_RUNNING = "running"
HOW_GRADED = "graded"
HOW_NOT_RUN = "not_run"

#: What a run's model may use: read, search and change files in its folder.
#: Every one is read-only or journaled (so the coding record's reading of a
#: model's commit never counts one), and none reaches past the folder.
REPLAY_TOOLS: frozenset[str] = frozenset({
    "read_file", "write_file", "edit_file", "multi_edit", "apply_patch",
    "glob", "grep", "list_files", "plan_update",
})
#: The posture: an edit inside the run folder runs; every other card is
#: declined by the run itself.
APPROVAL_MODE = "accept_edits"

#: The words (VOCABULARY.md).
LINE = "Nightly test"
SWITCH_LABEL = "Test models on this folder's past changes at night"
#: The switch's note: the models it names are the ones that will be tested.
SWITCH_NOTE = (
    "Each night while your PC is idle, a change you kept here is given again to {models}, from before "
    "that change, and graded by this folder's own check. At most {tests} tests a night, each at most "
    "{requests} requests to the model, only on this PC, your network or a plan with room, never pay per "
    "use. The model's code runs on this PC, not in a sealed room."
)
NOT_SEALED = "not in a sealed room"
#: Said instead of the switch where nothing can be tested at night.
CANNOT_NO_MODEL = (
    "Nothing here can be tested at night: the nightly test gives past changes to Chat › Code's models, "
    "and none worked in this folder."
)
CANNOT_PAY = (
    "Nothing here can be tested at night: every model that worked here in Chat › Code bills per use, "
    "and the nightly test never spends money."
)
#: Next leaps 42-a: a model a paired computer no longer shares is not
#: "billed per use"; asked first (``egress.peer_gone_name``).
CANNOT_GONE = "Nothing here can be tested at night: {name} no longer shares its models with this computer."
CANNOT_NO_TASK = (
    "Nothing here can be tested at night yet: it needs a change you kept from Chat › Code whose check "
    "passed and whose commit added or changed tests."
)
#: Said instead of :data:`CANNOT_NO_TASK` where kept changes of that kind
#: were set aside (:func:`look`): one may also hold other work, or the work
#: done before them could not all be read yet.
CANNOT_MIXED = (
    "Nothing here can be tested at night yet: the changes you kept here that could otherwise be used may "
    "also hold other work done here (another request's, or a coding tool's), so none is used."
)
CANNOT_UNREAD = (
    "Nothing here can be tested at night yet: your kept changes here, with the work done here before them, "
    "could not all be read, so none is used yet. It looks again later."
)
#: Under the switch (and in chat) when the newest night the nightly test
#: looked here graded nothing.
LAST_NIGHT = "No test ran here on the night of {night}: {why}."

SKIP_OFF = "off"
SKIP_STOPPED = "Emergency stop is on"
SKIP_WINDOW = "outside the night window"
SKIP_RUNNING = "a nightly test is already running"
SKIP_REVIEW = "the night review is running"

WHY_STOPPED = "Emergency stop was turned on"
WHY_ACCOUNT = "the account came near its limit during the test"
WHY_TIMEOUT = "the test ran past its time"
WHY_SPENT = f"the test reached its {REQUESTS_A_TEST} requests"
WHY_LEAK = "a line of the graded tests reached the model's request, so it was not sent"
#: A request in the test's name was bound for another model than the one
#: tested (a helper on a model of its own, such as the team's reviewer): it
#: was not sent, and the test is not counted.
WHY_OTHER_MODEL = "a request in the test's name was bound for another model, so it was not sent"
WHY_RESTARTED = "Iron Jarvis stopped during the test"
WHY_FAILED_TO_RUN = "the model's run did not finish"
#: A folder's reasons for a night with no test.
WHY_NO_MODEL = "no model of this folder's record worked in Chat › Code"
WHY_NO_TASK = "no change kept here in Chat › Code has a passed check and tests added after it"
WHY_MIXED = ("the changes kept here that could otherwise be used may also hold other work done here "
             "(another request's, or a coding tool's)")
WHY_UNREAD = "the kept changes here, with the work done here before them, could not all be read yet"
WHY_ALL_DRAWN = "every change kept here was already tested on these models in this version of Iron Jarvis"
WHY_UNUSABLE = "the changes kept here could not be used ({why})"
WHY_NOT_COUNTED = "a test ran but was not counted ({why})"
WHY_CAP = "tonight's {cap} tests are done"
#: A change whose folder could not be copied (:func:`export`), and a change
#: whose check could not be run at all (:func:`validate`): never raised.
WHY_COPY = "the folder's files could not be copied for a test: {why}"
WHY_CHECK_BROKE = "its check could not be run on this PC"
#: Anything else that went wrong while one folder was looked at: said for
#: that folder, and the look moves on to the next folder.
WHY_LOOK_BROKE = "the nightly test could not look here this time; it looks again at its next look"


class HeldOutLeak(RuntimeError):
    """A request to the run's model carried a graded test's text."""


class RequestsSpent(RuntimeError):
    """The test already sent :data:`REQUESTS_A_TEST` requests."""


# --------------------------------------------------------------------------- #
# the task
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Piece:
    """One kept piece of a Chat › Code session, as its session kept it."""

    ref: str
    session_id: str
    turn_id: str
    #: The folder the user picked, and the session's own working folder (its
    #: copy of the folder on its own branch, else the same).
    folder: str
    work_folder: str
    local_only: bool
    #: When the reply ended (naive UTC).
    ended_at: datetime
    request: str
    command: str
    #: The absolute paths the reply's file tools made or changed.
    files: tuple[str, ...]
    #: The session's FIRST kept reply (whatever its check said): the change
    #: the session's first message led to. "" = this piece itself. A piece
    #: makes a task only when its change IS that one (:func:`_task_of`), so
    #: the request, the first message, asked for the work graded.
    first_ref: str = ""
    first_ended_at: "datetime | None" = None
    first_files: tuple[str, ...] = ()
    #: The piece's reply answered the session's FIRST message: no message of
    #: the user's (a steer during a reply included; the daemon's own carry-on
    #: not) came before it. Else its request never asked for its work alone.
    first_asked: bool = False
    #: The folder's other recorded work, read by time up to the kept change
    #: once its commit is known (:class:`_OtherWork`, one per
    #: :func:`pieces`): one piece of it in the change makes it work the
    #: first message never asked for (:func:`_holds_other_work`). None = not
    #: known (no task).
    reader: "_OtherWork | None" = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Other:
    """Another piece of recorded work in the folder (any session, any reply,
    any coding tool), as the coding record and its session keep it."""

    ref: str
    #: When it ended (naive UTC).
    ended_at: datetime
    folder: str
    work_folder: str
    #: The absolute paths its file tools made or changed (a Chat › Code
    #: reply's own, a coding tool's own finished steps in its session's log,
    #: the files a plain copy's attempt card names); () = not known (a
    #: command's changes, a session or card no longer on record).
    files: tuple[str, ...] = ()
    #: Repository-relative names (a kept attempt's card, on its branch).
    names: tuple[str, ...] = ()
    #: Its files are a kept attempt's card's: a card never names a file
    #: under a build or cache folder (``attempts.left_off``).
    card: bool = False
    #: When the record decided it KEPT (naive UTC; a kept row with no
    #: decision time on record: when it was written); None = not kept.
    kept_at: "datetime | None" = None


@dataclass(frozen=True)
class ReplayTask:
    """One task of the nightly test."""

    ref: str
    folder: str
    key: str
    #: The repository's top folder, and the picked folder inside it ("" = the
    #: top itself; ``/`` separated).
    top: str
    offset: str
    commit: str
    parent: str
    #: The graded tests (repository-relative), and of those the ones the
    #: change ADDED (no copy of them before it).
    tests: tuple[str, ...]
    added: tuple[str, ...]
    request: str
    command: str
    local_only: bool
    #: The graded tests' own lines (none the folder had before) and their
    #: contents' digests: the held-out text.
    lines: frozenset[str] = field(default_factory=frozenset)
    digests: frozenset[str] = field(default_factory=frozenset)
    #: Every path the kept change added, changed or removed
    #: (repository-relative): a runner or configuration file among them is
    #: the change's own work, never put back over the model's (:func:`lay_grade`).
    changed: frozenset[str] = field(default_factory=frozenset)


def _git(args: list[str], cwd: Any, *, timeout: float = 30.0, keep_bytes: bool = False) -> Any:
    """One read-only git call (no optional locks, no terminal prompt, paths
    unquoted, UTF-8). BLOCKING."""
    from ..git.integration import git_env, run_git

    return run_git(["-c", "core.quotepath=off", *args], Path(cwd), timeout=timeout,
                   env=git_env({"GIT_OPTIONAL_LOCKS": "0"}), identity=False, encoding="utf-8",
                   keep_bytes=keep_bytes)


def _naive_utc(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


#: The most pieces of other recorded work one read takes in a folder: the
#: newest that ended at or before the kept change was made
#: (:meth:`_OtherWork.upto`). More than that: what was not read is never
#: taken as not there (:func:`_holds_other_work`).
OTHERS_READ = 200


def _users(m: Any) -> bool:
    """A message of the user's own: their words, a steer during a reply
    included; never the daemon's own carry-on (``continuation``)."""
    return isinstance(m, dict) and m.get("role") == "user" and not m.get("continuation")


def _asked(messages: "list[Any]") -> dict[str, int]:
    """``{turn id: which of the user's own messages its reply answered}``:
    0 = the first. A reply line written twice (a resumed reply) counts as its
    latest. Pure."""
    out: dict[str, int] = {}
    n = 0
    for m in messages:
        if _users(m):
            n += 1
        elif isinstance(m, dict) and m.get("role") == "assistant" and m.get("turnId"):
            turn = str(m["turnId"])
            out[turn] = max(out.get(turn, -1), n - 1)
    return out


def _turn_of(ref: str, sid: str, unit: str) -> str:
    """The reply's turn in a coding record ref (``sid:turn``, an attempt's
    ``sid:turn:attempt``); "" when the ref is not the session's."""
    if not sid or not ref.startswith(sid + ":"):
        return ""
    rest = ref[len(sid) + 1:]
    return rest.rsplit(":", 1)[0] if unit == SB.UNIT_ATTEMPT and ":" in rest else rest


def _naive_at(seconds: int) -> datetime:
    """Whole seconds (as git dates a commit) as a naive UTC time. Pure."""
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).replace(tzinfo=None)


def _attempt_files(messages: "list[Any]") -> "dict[str, tuple[tuple[str, ...], bool]]":
    """``{"<turn>:<attempt>": (the files its card names, they are named
    from the picked folder (a plain copy's card) rather than the
    repository)}`` of every attempt card on a session's reply lines. An
    attempt whose card names none, or as many as a card keeps
    (``attempts.MAX_FILES``: more may have been left out), is not here: its
    files are not known. Pure; never raises."""
    from ..harness import attempts as A

    out: dict[str, tuple[tuple[str, ...], bool]] = {}
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "assistant" or not m.get("turnId"):
            continue
        try:
            card = A.saved_card(m.get(A.LINE_KEY))
        except Exception:  # noqa: BLE001 — a card not read: its attempts' files are not known
            continue
        if card is None:
            continue
        plain = card.get("plain") is True
        for it in card.get("items") or []:
            names = tuple(str(f) for f in it.get("files") or [] if isinstance(f, str) and f.strip())
            if it.get("id") and names and len(names) < A.MAX_FILES:
                out[f"{m['turnId']}:{it['id']}"] = (names, plain)
    return out


def _log_events(home: Any, sid: str) -> "list[dict[str, Any]] | None":
    """A Build › Code session's own log (``hosted/events``, bounded by the
    log's own size), only its events that name a turn; None when it could
    not be read. BLOCKING (one file)."""
    from ..hosted.events import session_dir

    try:
        with open(Path(session_dir(home, sid)) / "events.jsonl", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if b'"turn"' not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


#: A coding tool's file steps that may change SEVERAL files in one step
#: (Codex's ``apply_patch``, one per ``fileChange`` item; OpenCode's
#: ``patch``): the ``path`` such a step carries names its FIRST file at most
#: (:func:`_step_files`).
SEVERAL_FILES = frozenset({"apply_patch", "patch"})
#: Every coding tool's file step known to change ONE file, the one its
#: ``path`` names (lower case, as :func:`_step_files` reads a step's name):
#: Claude Code's Edit, MultiEdit, NotebookEdit and Write; OpenCode's edit,
#: multiedit and write; Pi's edit and write; Antigravity's edit_file and
#: write_file; Grok's edit, edit_file, multi_edit, search_replace and write.
#: Any other file step (an ACP tool's move or delete, a tool not listed
#: here) may change a file its ``path`` does not name: its files are not
#: known.
ONE_FILE_STEPS = frozenset({
    "edit", "multiedit", "notebookedit", "write",
    "edit_file", "write_file", "multi_edit", "search_replace",
})
#: How a patch's text marks a move (``*** Move to: <new path>``): a step
#: whose patch moves a file, or whose patch text was cut, is not read from
#: its diff alone (the diff may name one place of the file only).
_PATCH_MOVE = "*** Move to:"
#: How a session's log marks a field it cut (``events.clip``) and a value it
#: masked (``redact.mask``): a name holding either names no file.
_CUT = "…"
_MASKED = "***"


def _named(name: str) -> bool:
    return bool(name) and not name.endswith(_CUT) and _MASKED not in name


def _diff_files(diff: str) -> "list[str] | None":
    """The files a unified diff's headers name (``--- a/x`` / ``+++ b/x``,
    each kept with and without its ``a/`` or ``b/``: a name too many never
    keeps work out of a change); None when the diff was cut, names none, or
    does not open with a file's headers (a part before them names no file).
    Pure."""
    if not diff or diff.endswith(_CUT):
        return None
    lines = diff.split("\n")
    if len(lines) < 2 or not (lines[0].startswith("--- ") and lines[1].startswith("+++ ")):
        return None
    out: list[str] = []
    for a, b in zip(lines, lines[1:]):
        if not (a.startswith("--- ") and b.startswith("+++ ")):
            continue
        for side, prefix in ((a[4:], "a/"), (b[4:], "b/")):
            name = side.split("\t", 1)[0].strip()
            if not name or name == "/dev/null":
                continue
            if _MASKED in name:
                return None
            out.append(name)
            if name.startswith(prefix) and len(name) > len(prefix):
                out.append(name[len(prefix):])
    return out or None


def _step_files(ev: "dict[str, Any]") -> "list[str] | None":
    """Every file one file step of a coding tool (its event in the
    session's own log) names, in the step's own spelling; None when it may
    have changed a file it does not name. A step that changes one file names
    it in ``path`` (and its diff, if any, adds the names it holds); one that
    changes SEVERAL (:data:`SEVERAL_FILES`) names them all in Codex's
    ``input`` list (its first name being ``path``), else in its diff's file
    headers. No ``path`` for a one-file step, a name or list cut or masked,
    a list that cannot be read, a step not known to change one file alone
    (:data:`ONE_FILE_STEPS`), a patch that moves a file or whose text was
    cut, read from its diff: None. Pure."""
    name = str(ev.get("name") or "").strip().lower()
    path = str(ev.get("path") or "").strip()
    if path and not _named(path):
        return None
    diff = _diff_files(str(ev.get("diff") or ""))
    if name not in SEVERAL_FILES:
        if name not in ONE_FILE_STEPS:
            return None  # a move, a delete, a tool not known: it may change a file it does not name
        return [path, *(diff or [])] if path else None
    listed = str(ev.get("input") or "")
    if path and (listed == path or listed.startswith(path + ", ")):
        # Codex: ``input`` names every file of the step, ``path`` first, each
        # move's new place right after its source (``hosted/codex._step_names``).
        names = [n.strip() for n in listed.split(", ")]
        if not all(_named(n) for n in names):
            return None
        if os.path.isabs(path) and not all(os.path.isabs(n) for n in names):
            return None  # a name holding ", " was split: the list cannot be read
        return names + (diff or [])
    if diff is None or not listed or listed.endswith(_CUT) or _PATCH_MOVE in listed:
        return None  # a patch's diff alone: only when its whole text is read and it moves no file
    return ([path] if path else []) + diff


def _turn_files(events: "list[dict[str, Any]]", folder: str) -> "dict[str, tuple[str, ...]]":
    """``{turn: every file its tool's own file steps name}``
    (:func:`_step_files`), each in its step's own spelling made absolute
    from ``folder``. A turn is here only when its files are all known: its
    start (its ``user`` event, always a turn's first) is still in the log
    (else it lost steps from its head), it has a file step (else it changed
    files some other way), every file step it began ended (done, or failed:
    a step that failed may have changed part of what it names; one that
    never ended may have changed its files) and each names every file it
    changed. Pure."""
    by_turn: dict[str, list[dict[str, Any]]] = {}
    begun: set[str] = set()
    for ev in events:
        turn = str(ev.get("turn") or "")
        if not turn:
            continue
        by_turn.setdefault(turn, []).append(ev)
        if ev.get("type") == "user":
            begun.add(turn)
    out: dict[str, tuple[str, ...]] = {}
    for turn, evs in by_turn.items():
        if turn not in begun:
            continue  # its start was cut from the log: its steps are not all there
        steps: dict[str, list[dict[str, Any]]] = {}
        for i, ev in enumerate(evs):
            if ev.get("type") == "tool" and ev.get("kind") in ("edit", "write"):
                steps.setdefault(str(ev.get("item") or f"#{i}"), []).append(ev)
        mine: list[str] = []
        known = bool(steps)
        for step in steps.values():
            named = [_step_files(ev) for ev in step if ev.get("status") in ("done", "failed")]
            if not named or any(n is None for n in named):
                known = False  # a step that never ended, or one that does not name all its files
                break
            for raw in (r for n in named for r in n or ()):
                mine.append(raw if os.path.isabs(raw) else os.path.join(folder, raw))
        if known and mine:
            out[turn] = tuple(dict.fromkeys(mine))
    return out


#: One row of the folder's other recorded work as :meth:`_OtherWork.upto`
#: reads it: ``(ref, session, ended, unit, folder, surface, kept_at)``.
_Row = "tuple[str, str, datetime, str, str, str, datetime | None]"
#: One Chat › Code session's facts (:meth:`_OtherWork._facts_of`): which of
#: the user's messages each turn answered, each turn's files, its working
#: folder, its attempts' files (:func:`_attempt_files`).
_Facts = "tuple[dict[str, int], dict[str, list[str]], str, dict[str, tuple[tuple[str, ...], bool]]]"


class _OtherWork:
    """The folder's other recorded work for one look (one :func:`pieces`
    call): every ``source="work"`` row of the folder that was not thrown,
    any surface, unit, check or decision, read BY TIME up to the kept change
    being judged (:meth:`upto`), each session read once (only the facts are
    kept, never the session): a Chat › Code session's messages and attempt
    cards, a Build › Code session's own log (``home``: the daemon's home
    folder; None = not read). BLOCKING; never raises."""

    def __init__(self, engine: Any, key: str, home: Any = None) -> None:
        self.engine = engine
        self.key = key
        self.home = home
        #: ``{Chat › Code session: its facts}``; None = not read.
        self._facts: "dict[str, _Facts | None]" = {}
        #: ``{Build › Code session: ({turn: its files}, its folder)}``; None
        #: = not read.
        self._tools: "dict[str, tuple[dict[str, tuple[str, ...]], str] | None]" = {}
        self._reads: "dict[int, tuple[list[_Row], int | None] | None]" = {}

    def _facts_of(self, sid: str, row: Any = None) -> "_Facts | None":
        """One Chat › Code session's facts; ``row``: the session already
        read."""
        if sid not in self._facts:
            from ..harness import sessions as S

            try:
                if row is None and sid:
                    row = SB._chat_row(self.engine, sid)  # noqa: SLF001
                if row is None:
                    self._facts[sid] = None
                else:
                    messages = S._messages(row)  # noqa: SLF001
                    self._facts[sid] = (_asked(messages), SB._documents_by_turn(row),  # noqa: SLF001
                                        S.folder_of(row) or S.checkout_of(row), _attempt_files(messages))
            except Exception:  # noqa: BLE001 — not read: its files are not known
                self._facts[sid] = None
        return self._facts[sid]

    def _tool_facts(self, sid: str) -> "tuple[dict[str, tuple[str, ...]], str] | None":
        """One Build › Code session's ``({turn: its files}, its folder)``
        (:func:`_turn_files` over its own log). None when the session, its
        folder or its log could not be read."""
        if sid not in self._tools:
            got: "tuple[dict[str, tuple[str, ...]], str] | None" = None
            try:
                if sid and self.home:
                    from ..hosted import store

                    row = store.get(self.engine, sid)
                    folder = str(getattr(row, "folder", "") or "") if row is not None else ""
                    events = _log_events(self.home, sid) if folder else None
                    if events is not None:
                        got = (_turn_files(events, folder), folder)
            except Exception:  # noqa: BLE001 — not read: its files are not known
                log.debug("the nightly test could not read Build › Code session %s", sid, exc_info=True)
                got = None
            self._tools[sid] = got
        return self._tools[sid]

    def upto(self, at: int) -> "tuple[list[_Row], int | None] | None":
        """``(rows, cut)``: the work recorded here that ended at or before
        ``at`` (whole seconds, as git dates the commit), newest first, at
        most :data:`OTHERS_READ` rows ``(ref, session, ended, unit, folder,
        surface, kept_at)``; ``cut`` = the time (whole seconds) of the
        oldest row read when there is MORE (rows that ended then or earlier
        were not all read), None when every one was read. Work recorded after
        the change was made is never read: it cannot be in it. None when the
        record could not be read."""
        if at in self._reads:
            return self._reads[at]
        C = SB.CodingOutcome
        most = int(OTHERS_READ)
        got: "tuple[list[_Row], int | None] | None"
        try:
            with session_scope(self.engine) as db:
                raw = db.exec(
                    select(C.ref, C.session_id, C.created_at, C.unit, C.folder, C.surface, C.verdict,
                           C.decided_at)
                    .where(C.folder_key == self.key, C.source == SB.SOURCE_WORK, C.verdict != SB.THROWN,
                           C.created_at < _naive_at(at + 1))
                    .order_by(col(C.created_at).desc(), col(C.ref).desc()).limit(most + 1)
                ).all()
            rows: "list[_Row]" = []
            oldest = at
            for ref, sid, when, unit, folder, surface, verdict, decided in raw[:most]:
                ended = _naive_utc(when)
                if ended is None:
                    raise ValueError("a row of the record has no time")
                oldest = _epoch(ended)
                if ref:
                    # Kept: when the record decided so; a kept row with no
                    # decision time on record was written decided.
                    kept_at = (_naive_utc(decided) or ended) if verdict == SB.KEPT else None
                    rows.append((str(ref), str(sid or ""), ended, str(unit or ""), str(folder or ""),
                                 str(surface or ""), kept_at))
            # More than one read takes: rows that ended at ``oldest`` or
            # earlier were not all read.
            got = (rows, oldest if len(raw) > most else None)
        except Exception:  # noqa: BLE001
            log.warning("the nightly test could not read the other work of %s", self.key, exc_info=True)
            got = None
        self._reads[at] = got
        return got

    def other(self, row: "_Row") -> "tuple[Other, str, bool]":
        """``(the work, its session, it answered its session's first
        message)`` of one row :meth:`upto` read, with the files the record
        keeps for it: a Chat › Code reply's own, a kept attempt's card's, a
        Build › Code reply's own steps in its session's log."""
        ref, sid, ended, unit, folder, surface, kept_at = row
        turn = _turn_of(ref, sid, unit)
        files: tuple[str, ...] = ()
        names: tuple[str, ...] = ()
        card = False
        first = False
        work_folder = folder
        if surface == SB.SURFACE_TOOL:
            tool = self._tool_facts(sid) if turn else None
            if tool is not None:
                by_turn, own_folder = tool
                files = by_turn.get(turn, ())
                work_folder = own_folder or work_folder
            return Other(ref=ref, ended_at=ended, folder=folder, work_folder=work_folder, files=files,
                         kept_at=kept_at), sid, False
        facts = self._facts_of(sid) if turn else None
        if facts is not None:
            asked, docs, own_folder, tries = facts
            first = asked.get(turn, -1) == 0
            work_folder = own_folder or work_folder
            if unit != SB.UNIT_ATTEMPT:
                files = tuple(docs.get(turn) or ())
            else:
                got = tries.get(f"{turn}:{ref.rsplit(':', 1)[-1]}")
                if got is not None:
                    listed, plain = got
                    card = True
                    if plain:
                        files = tuple(os.path.join(work_folder, n) for n in listed)
                    else:
                        names = listed
        return Other(ref=ref, ended_at=ended, folder=folder, work_folder=work_folder, files=files, names=names,
                     kept_at=kept_at, card=card), sid, first


def pieces(engine: Any, key: str, *, limit: int = PIECES_READ, home: Any = None) -> list[Piece]:
    """The folder's newest kept pieces a task can be made from: Chat › Code
    replies of the user's real work (never a backfilled row: its time is not
    the reply's end), kept, whose own check passed, whose session still
    names the files they changed, the check's command and a first message.
    Each carries whether it answered its session's first message and the
    reader of the folder's other recorded work (:attr:`Piece.reader`, one
    for the pieces of one call; ``home``: where Build › Code sessions keep
    their logs). BLOCKING; never raises."""
    from ..harness import council_hosts
    from ..harness import sessions as S

    if engine is None or not key:
        return []
    C = SB.CodingOutcome
    kept = (C.folder_key == key, C.surface == SB.SURFACE_CODE, C.unit == SB.UNIT_REPLY,
            C.source == SB.SOURCE_WORK, C.verdict == SB.KEPT)
    try:
        with session_scope(engine) as db:
            got = db.exec(
                select(C.ref, C.session_id, C.created_at, C.local_only)
                .where(*kept, C.checked == SB.CHECK_PASSED)
                .order_by(col(C.created_at).desc()).limit(int(limit))
            ).all()
            sids = sorted({str(sid or "") for _r, sid, _a, _l in got} - {""})
            # Each session's FIRST kept reply, whatever its check said.
            firsts: dict[str, tuple[str, Any]] = {}
            for i in range(0, len(sids), 200):
                for ref, sid, at in db.exec(
                    select(C.ref, C.session_id, C.created_at)
                    .where(*kept, col(C.session_id).in_(sids[i:i + 200]))
                    .order_by(col(C.created_at).asc(), col(C.ref).asc())
                ).all():
                    firsts.setdefault(str(sid or ""), (str(ref), at))
    except Exception:  # noqa: BLE001
        log.warning("the nightly test could not read the record of %s", key, exc_info=True)
        return []
    rows: dict[str, Any] = {}

    def _row(sid: str) -> Any:
        if sid not in rows:
            try:
                rows[sid] = SB._chat_row(engine, sid)  # noqa: SLF001
            except Exception:  # noqa: BLE001 — a session not read: its files and message not known
                rows[sid] = None
        return rows[sid]

    # The folder's other recorded work is read once a piece's commit is
    # known, by time up to it (:func:`_holds_other_work`).
    reader = _OtherWork(engine, key, home)
    out: list[Piece] = []
    for ref, sid, at, local_only in got:
        sid = str(sid or "")
        ended = _naive_utc(at)
        if not sid or ended is None or not str(ref).startswith(sid + ":"):
            continue
        row = _row(sid)
        if row is None or council_hosts.is_hidden(row):
            continue
        reader._facts_of(sid, row)  # noqa: SLF001 — read once
        turn = str(ref)[len(sid) + 1:]
        messages = S._messages(row)  # noqa: SLF001
        first = next((m for m in messages if _users(m)), None)
        request = _text_of((first or {}).get("content")).strip()[:REQUEST_CHARS]
        reply = next((m for m in messages if m.get("role") == "assistant" and str(m.get("turnId") or "") == turn
                      and isinstance(m.get("finish"), dict)), None)
        command = str(((reply or {}).get("finish") or {}).get("command") or "").strip()
        files = tuple(SB._documents_by_turn(row).get(turn) or ())  # noqa: SLF001
        folder = S.checkout_of(row)
        if not request or not command or not files or RF.key(folder) != key:
            continue
        setup_local = bool(S._setup(row).get("local_only"))  # noqa: SLF001
        first_ref, first_at = firsts.get(sid, (str(ref), at))
        first_ended = _naive_utc(first_at) or ended
        first_turn = first_ref[len(sid) + 1:] if first_ref.startswith(sid + ":") else ""
        same = first_ref == str(ref)
        out.append(Piece(
            ref=str(ref), session_id=sid, turn_id=turn, folder=folder,
            work_folder=S.folder_of(row) or folder, local_only=bool(local_only) or setup_local,
            ended_at=ended, request=request, command=command, files=files,
            first_ref="" if same else first_ref, first_ended_at=None if same else first_ended,
            first_files=() if same else tuple(SB._documents_by_turn(row).get(first_turn) or ()),  # noqa: SLF001
            first_asked=_asked(messages).get(turn, -1) == 0, reader=reader,
        ))
    return out


def _rel(path: str, base: str) -> "str | None":
    """``path`` relative to ``base`` (``/`` separated), None when outside."""
    try:
        rel = os.path.relpath(path, base).replace("\\", "/")
    except ValueError:
        return None
    if rel == ".." or rel.startswith("../") or os.path.isabs(rel) or rel == ".":
        return None
    return rel


def _lines(data: bytes) -> set[str]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return {ln.strip() for ln in text.split("\n") if len(ln.strip()) >= LEAK_LINE_CHARS}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _held_in_tree(top: str, rev: str, candidates: set[str]) -> "set[str] | None":
    """Of ``candidates``, the ones some file of ``rev``'s tree already holds,
    as a line or inside one (``git grep -F``, text files). None when the tree
    could not be read. BLOCKING (one bounded git call)."""
    if not candidates:
        return set()
    fd, name = tempfile.mkstemp(prefix="ij-nightly-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(sorted(candidates)))
        got = _git(["grep", "-h", "-I", "-F", "--no-color", "-f", name, rev, "--"], top, timeout=60.0)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)
    if got.code not in (0, 1):  # 1 = no line matched
        return None
    found = got.out.splitlines()
    return {c for c in candidates if any(c in line for line in found)}


#: Why a kept piece made no task (:func:`look`): it is not of the kind
#: (:data:`CANNOT_NO_TASK`), or it was SET ASIDE: its change may also hold
#: other work (:data:`CANNOT_MIXED`), or what it and the work before it
#: needed could not all be read yet (:data:`CANNOT_UNREAD`).
NOT_OF_THE_KIND = "none"
SET_ASIDE_MIXED = "mixed"
SET_ASIDE_UNREAD = "unread"

#: ``{piece ref: (its task, read again after, why none)}``: a task found, or
#: a "none" whose reason cannot change (no test in the change, another
#: change than the session's first, work another message asked for in the
#: change), is kept for the process (a kept change's commit never moves); a
#: "none" that can change (no commit after the reply YET, a git read that
#: failed, the folder's earlier work not all read) is read again after
#: :data:`TASK_RECHECK_S`. At most :data:`TASKS_KEPT`.
_TASKS: "dict[str, tuple[ReplayTask | None, float, str]]" = {}
TASKS_KEPT = 500
TASK_RECHECK_S = 3600.0
#: ``{a piece of work's ref: (the commit that kept it or "", read again
#: after, why none)}``: a session's first kept reply (:func:`_first_change`).
_COMMITS: "dict[str, tuple[str, float, str]]" = {}
_FOREVER = float("inf")


def _known(ref: str) -> bool:
    """Is ``ref``'s task known and still fresh?"""
    got = _TASKS.get(ref)
    return got is not None and time.monotonic() < got[1]


def look(piece: Piece) -> "tuple[ReplayTask | None, str]":
    """``(the task one kept piece makes, why none)``, read from the
    folder's git history: the task, else None and :data:`NOT_OF_THE_KIND`,
    :data:`SET_ASIDE_MIXED` or :data:`SET_ASIDE_UNREAD`. Kept as
    :data:`_TASKS` says. BLOCKING; never raises."""
    got = _TASKS.get(piece.ref)
    if got is not None and time.monotonic() < got[1]:
        return got[0], got[2]
    task, final, why = _task_of(piece)
    why = "" if task is not None else why
    if len(_TASKS) >= TASKS_KEPT:
        _TASKS.clear()
    _TASKS[piece.ref] = (task, _FOREVER if final else time.monotonic() + TASK_RECHECK_S, why)
    return task, why


def task_of(piece: Piece) -> "ReplayTask | None":
    """The task one kept piece makes (:func:`look`); None when it makes
    none. BLOCKING; never raises."""
    return look(piece)[0]


def set_aside_why(whys: "list[str]", mixed: str, unread: str, none: str) -> str:
    """Of the words for a folder whose kept pieces made no task, the one
    that is true: ``mixed`` when one was set aside as it may also hold other
    work, else ``unread`` when one was set aside as what it needed could not
    all be read yet, else ``none``. Pure."""
    if SET_ASIDE_MIXED in whys:
        return mixed
    if SET_ASIDE_UNREAD in whys:
        return unread
    return none


def _epoch(when: datetime) -> int:
    """A naive UTC time as whole seconds, as git dates a commit."""
    return int(when.replace(tzinfo=timezone.utc).timestamp())


def _repo_paths(files: "tuple[str, ...]", work_folder: str, offset: str) -> list[str]:
    """``files`` (absolute, in ``work_folder``) repository-relative. Pure."""
    out: list[str] = []
    for f in files:
        rel = _rel(f, work_folder)
        if rel is not None:
            out.append(f"{offset}/{rel}" if offset else rel)
    return out


def _not_a_repository(got: Any) -> bool:
    """Did git answer that the folder is no repository (as opposed to a read
    that timed out or failed: not read)?"""
    return (got.code not in (0, -1) and not getattr(got, "timed_out", False)
            and "not a git repository" in str(getattr(got, "err", "") or "").lower())


def _change_after(folder: str, work_folder: str, files: "tuple[str, ...]", ended_at: datetime,
                  ) -> "tuple[str, str, str, str, bool, int, str]":
    """``(top, offset, commit, parent, final, at, why)``: the OLDEST commit on
    the folder's current branch, made at or after ``ended_at``, that changed
    one of ``files``, its parent and when it was made (whole seconds, its
    commit time). ``commit`` "" = none; ``why`` says why:
    :data:`NOT_OF_THE_KIND` (git says the folder is no repository, none of
    ``files`` is in it, no such commit yet), :data:`SET_ASIDE_UNREAD` (a git
    read failed: timed out, a lock held) or :data:`SET_ASIDE_MIXED` (that
    commit was WRITTEN before ``ended_at``, its later commit time given by a
    rebase, a cherry-pick or an amend: older work, or work holding it, so
    never taken as the reply's change); ``final`` says whether that can
    change (a commit not made yet, a read that failed, can). BLOCKING
    (bounded git reads)."""
    top_r = _git(["rev-parse", "--show-toplevel"], folder)
    top = top_r.out.strip() if top_r.code == 0 else ""
    if not top:
        return "", "", "", "", False, 0, NOT_OF_THE_KIND if _not_a_repository(top_r) else SET_ASIDE_UNREAD
    offset = "" if RF.key(top) == RF.key(folder) else (_rel(folder, top) or "")
    rels = _repo_paths(files, work_folder, offset)
    if not rels:
        return top, offset, "", "", True, 0, NOT_OF_THE_KIND
    floor = _epoch(ended_at)
    lg = _git(["log", "--reverse", "--no-renames", f"--since=@{max(0, floor - 1)}", "--format=%H %ct %at %P",
               "HEAD", "--", *[f":(literal){r}" for r in rels]], top)
    if lg.code != 0:
        return top, offset, "", "", False, 0, SET_ASIDE_UNREAD
    for line in lg.out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit() and int(parts[1]) >= floor:
            if int(parts[2]) < floor:
                return top, offset, "", "", True, 0, SET_ASIDE_MIXED  # written before the reply ended
            # A first commit has no parent: nothing to start from.
            return top, offset, parts[0], (parts[3] if len(parts) >= 4 else ""), True, int(parts[1]), ""
    return top, offset, "", "", False, 0, NOT_OF_THE_KIND


def _commit_of(ref: str, folder: str, work_folder: str, files: "tuple[str, ...]",
               ended_at: datetime) -> "tuple[str, bool, str]":
    """``(commit, final, why none)``: the commit that kept one piece of work
    (its files, after it ended), "" = none yet (``why`` as
    :func:`_change_after` says). Kept as :data:`_COMMITS` says. BLOCKING."""
    got = _COMMITS.get(ref)
    if got is not None and time.monotonic() < got[1]:
        return got[0], got[1] == _FOREVER, got[2]
    _top, _offset, commit, _parent, final, _at, why = _change_after(folder, work_folder, files, ended_at)
    final = bool(commit) or final
    if len(_COMMITS) >= TASKS_KEPT:
        _COMMITS.clear()
    _COMMITS[ref] = (commit, _FOREVER if final else time.monotonic() + TASK_RECHECK_S, why)
    return commit, final, why


def _first_change(piece: Piece) -> "tuple[str, bool, str]":
    """``(commit, final, why none)`` of the session's FIRST kept reply
    (``piece`` itself when it is that reply). BLOCKING."""
    if not piece.first_ref:
        return "", True, ""
    return _commit_of(piece.first_ref, piece.folder, piece.work_folder, piece.first_files,
                      piece.first_ended_at or piece.ended_at)


#: The files one git read asks about (:func:`_last_commits`): the command
#: line stays short whatever the change touched.
LOG_PATHS = 100


def _first_time(times: str) -> "int | None":
    """Of a commit's commit and author times (``"%ct %at"``), the EARLIER:
    a rebase, a cherry-pick or an amend gives a commit a later commit time
    than when its work was written. None when not read. Pure."""
    got = [int(t) for t in times.split() if t.isdigit()]
    return min(got) if len(got) == 2 else None


def _last_commits(top: str, parent: str, touched: "set[str]", since: int) -> "dict[str, int] | None":
    """``{file: when the newest commit on ``parent``'s history that touched
    it was made}`` (whole seconds, :func:`_first_time`: a commit a rebase
    moved counts from when it was written, so it never stands for work that
    ended after that) for each of ``touched``, read back to ``since``: 0 = no
    commit at or after ``since`` touched it. None when git could not say.
    BLOCKING (bounded git reads, :data:`LOG_PATHS` files a read)."""
    out = {f: 0 for f in touched}
    names = sorted(touched)
    for i in range(0, len(names), LOG_PATHS):
        got = _git(["log", "-z", "--no-renames", f"--since=@{max(0, since - 1)}", "--format=%x01%ct %at",
                    "--name-only", parent, "--", *[f":(literal){n}" for n in names[i:i + LOG_PATHS]]],
                   top, timeout=60.0)
        if got.code != 0:
            return None
        when = 0
        for token in got.out.split("\0"):
            token = token.lstrip("\n")
            if token.startswith("\x01"):
                when = _first_time(token[1:]) or 0
            elif token in out and when >= since:
                out[token] = max(out[token], when)
    return out


def _made_at(top: str, rev: str) -> "int | None":
    """When the commit ``rev`` was made (whole seconds, :func:`_first_time`:
    the earlier of its commit and author times, so work kept after it was
    written is never taken as kept before it); None when git could not say.
    BLOCKING (one git read)."""
    got = _git(["show", "-s", "--format=%ct %at", rev], top)
    return _first_time(got.out) if got.code == 0 else None


def _holds_other_work(piece: Piece, top: str, offset: str, commit: str, parent: str, at: int,
                      touched: "set[str]") -> "bool | None":
    """Does the kept change ``commit`` (made at ``at``, after ``parent``,
    touching ``touched``) hold work its session's first message never asked
    for: another piece of the folder's recorded work (:class:`_OtherWork`: a
    reply to a later message or a steer, another session's, a coding tool's,
    a kept attempt; never this piece or another reply to its session's first
    message) that ended at or before the change was made and may be in it?

    FILE BY FILE: its work on a file the change touches is in the change
    when no commit up to the parent touched THAT file at or after the work
    ended (a commit that kept another of its files, the parent included,
    says nothing about this one; a commit counts from when it was WRITTEN
    when a rebase gave it a later time: :func:`_last_commits`). Its files are
    those the record keeps (a Chat › Code reply's own; a coding tool's own
    file steps in its session's log, every one naming all its files:
    :func:`_turn_files`; a kept attempt's card, plus any file of the change
    under a build or cache folder, which a card never names:
    :meth:`_OtherWork.other`). Work whose files cannot be read (a command's
    changes, a session, log or card no longer on record, a log that lost the
    turn's start, a step that never ended or does not name all its files, a
    card that may have left names out) is out of the change when the record
    KEPT it before the parent was WRITTEN (:func:`_made_at`: a commit,
    merge, pull request or kept attempt the user pressed for before the
    commit the change was made from); else it may have changed any file the
    change touches.

    The work is read BY TIME, up to the change (:meth:`_OtherWork.upto`);
    when there is more than one read takes, what was not read ended at or
    before the oldest work read, and the change holds none of it only when
    every file the change touches had a commit at or after that: else None
    (not known: no task now, read again later). None also when the record or
    git could not say. BLOCKING (bounded reads)."""
    reader = piece.reader
    if reader is None:
        return None
    got = reader.upto(at)
    if got is None:
        return None
    rows, cut = got
    ends = [_epoch(r[2]) for r in rows] + ([cut] if cut is not None else [])
    if not ends:
        return False
    last = _last_commits(top, parent, touched, min(ends))
    if last is None:
        return None
    parent_at: "int | None" = None
    for row in rows:
        other, sid, first = reader.other(row)
        if other.ref == piece.ref or (sid == piece.session_id and first):
            continue  # this piece, or another reply to the same first message: the same request
        end = _epoch(other.ended_at)
        if end > at:
            continue  # it ended after the change was made: not in it
        if other.files or other.names:
            files = (set(_repo_paths(other.files, other.work_folder, offset)) | set(other.names)) & touched
            if other.card:
                from ..harness import attempts as A

                # A card never names a file under a build or cache folder:
                # the attempt may have changed any such file of the change.
                files |= {f for f in touched if A.left_off(f)}
        else:
            if other.kept_at is not None:
                if parent_at is None:
                    parent_at = _made_at(top, parent)
                    if parent_at is None:
                        return None
                if _epoch(other.kept_at) < parent_at:
                    continue  # kept before the commit the change was made from: not in it
            files = touched  # its files cannot be read: it may have changed any of them
        if any(last[f] < end for f in files):
            return True  # a file of its work had no commit since it ended: in the change
    if cut is not None and any(last[f] < cut for f in touched):
        return None  # work not read may be in the change: never taken as not there
    return False


def _task_of(piece: Piece) -> "tuple[ReplayTask | None, bool, str]":
    """``(the task one kept piece makes, final, why none)``, read from the
    folder's git history; None when it makes none: a reply that did not answer its
    session's first message (a later message or a steer asked for it), not a
    repository, no commit of its files after the reply, a first commit, a
    change that is not the session's FIRST kept change (its request, the
    session's first message, did not ask for it), a change that may also
    hold other recorded work or whose earlier work was not all read
    (:func:`_holds_other_work`: the latter is read again), no test the change added
    or changed or more than :data:`TESTS_MAX`, a request that carries a line
    of those tests. ``final`` False = that can change (read again later).
    ``why``: :data:`SET_ASIDE_MIXED` or :data:`SET_ASIDE_UNREAD` for a change
    set aside (:func:`_holds_other_work`); :data:`SET_ASIDE_UNREAD` too for
    ANY git read that failed (the folder's top, the commits after the reply
    or after the session's first kept reply, the change itself), and
    :data:`SET_ASIDE_MIXED` for a commit after the reply that was written
    before it (:func:`_change_after`); else :data:`NOT_OF_THE_KIND`.
    BLOCKING (bounded git reads); never raises."""
    try:
        if not piece.first_asked:
            return None, True, NOT_OF_THE_KIND  # the request, the session's first message, did not ask for it
        top, offset, commit, parent, final, at, why = _change_after(piece.folder, piece.work_folder, piece.files,
                                                                    piece.ended_at)
        if not commit or not parent:
            return None, final, why or NOT_OF_THE_KIND  # a git read that failed is never "none of the kind"
        if piece.first_ref:
            first, first_final, first_why = _first_change(piece)
            if first != commit:
                return None, first_final, (first_why if not first else "") or NOT_OF_THE_KIND
        diff = _git(["diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-status", "-z", parent, commit],
                    top)
        if diff.code != 0:
            return None, False, SET_ASIDE_UNREAD
        fields = diff.out.split("\0")
        touched: set[str] = set()
        tests: list[str] = []
        added: list[str] = []
        for i in range(0, len(fields) - 1, 2):
            status, path = fields[i].strip(), fields[i + 1]
            if not path:
                continue
            touched.add(path)
            if status in ("A", "M") and SB.is_test_path(path):
                tests.append(path)
                if status == "A":
                    added.append(path)
        if not tests or len(tests) > TESTS_MAX:
            return None, True, NOT_OF_THE_KIND
        mixed = _holds_other_work(piece, top, offset, commit, parent, at, touched)
        if mixed is None:
            return None, False, SET_ASIDE_UNREAD
        if mixed:
            return None, True, SET_ASIDE_MIXED  # another message's (or session's) work may be in it
        lines: set[str] = set()
        digests: set[str] = set()
        for path in tests:
            now = _git(["show", f"{commit}:{path}"], top, keep_bytes=True)
            if now.code != 0:
                return None, False, SET_ASIDE_UNREAD
            lines |= _lines(now.stdout)
            digests.add(_digest(now.stdout))
        # The held-out text is only what the folder did NOT hold before the
        # change: a line any file of the parent already has (a shared
        # import, a changed test's old lines) is in the run folder anyway.
        held = _held_in_tree(top, parent, lines)
        if held is None:
            return None, False, SET_ASIDE_UNREAD
        lines -= held
        if any(line in piece.request for line in lines):
            return None, True, NOT_OF_THE_KIND  # the request itself carries the graded tests
        return ReplayTask(
            ref=piece.ref, folder=piece.folder, key=RF.key(piece.folder), top=top, offset=offset,
            commit=commit, parent=parent, tests=tuple(tests), added=tuple(added),
            request=piece.request, command=piece.command, local_only=piece.local_only,
            lines=frozenset(lines), digests=frozenset(digests), changed=frozenset(touched),
        ), True, ""
    except Exception:  # noqa: BLE001
        log.warning("the nightly test could not read the change of %s", piece.ref, exc_info=True)
        return None, False, SET_ASIDE_UNREAD


def one_per_change(tasks: "list[ReplayTask]") -> "list[ReplayTask]":
    """One task per kept change: replies to a session's first message that
    one commit kept (the user committed once after several) are ONE task,
    the oldest piece's (``tasks`` oldest first). (A commit that also kept
    another message's or another session's work makes no task at all:
    :func:`_holds_other_work`.) Pure."""
    seen: set[tuple[str, str]] = set()
    out: list[ReplayTask] = []
    for t in tasks:
        k = (t.key, t.commit)
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def _extract(tar_path: Path, dest: Path) -> None:
    with tarfile.open(tar_path) as tf:
        tf.extractall(dest, filter="data")


def _copy_problem(exc: BaseException, dest: Path) -> str:
    """Why a folder's files could not be copied, in plain words, naming the
    file by its place in the folder when it is known. Pure."""
    name = str(getattr(getattr(exc, "tarinfo", None), "name", "") or "")
    if not name and isinstance(exc, OSError) and exc.filename:
        name = _rel(str(exc.filename), str(dest)) or ""
    if isinstance(exc, (tarfile.LinkOutsideDestinationError, tarfile.AbsoluteLinkError)):
        return f"{name} is a link that points outside the folder" if name else (
            "a link in it points outside the folder")
    if isinstance(exc, (tarfile.OutsideDestinationError, tarfile.AbsolutePathError)):
        return f"{name} would be written outside the folder" if name else (
            "a file in it would be written outside the folder")
    if isinstance(exc, tarfile.SpecialFileError):
        return f"{name} is a special file that is not copied" if name else "it holds a special file"
    if isinstance(exc, OSError):
        return f"{name} could not be written on this PC" if name else "a file in it could not be written on this PC"
    return "the copy did not finish"


def export(task: ReplayTask, rev: str, dest: Path, *, paths: "tuple[str, ...]" = ()) -> str:
    """``rev``'s files (``paths`` only, when given) written into ``dest``:
    files alone, no ``.git``. "" = done, else why not, in plain words (a
    link that points outside the folder, a name or a length this system
    refuses, a git read that failed: :data:`WHY_COPY`). BLOCKING; never
    raises (a step that raises is a failed step: the look moves on)."""
    try:
        return _export(task, rev, dest, paths=paths)
    except Exception as exc:  # noqa: BLE001 — said, never raised
        log.info("the nightly test could not copy %s at %s: %s", task.ref, rev[:12], exc)
        return WHY_COPY.format(why=_copy_problem(exc, dest))


def _export(task: ReplayTask, rev: str, dest: Path, *, paths: "tuple[str, ...]" = ()) -> str:
    dest.mkdir(parents=True, exist_ok=True)
    if not paths:
        tree = _git(["ls-tree", "-r", "-l", "--full-tree", "-z", rev], task.top, timeout=60.0)
        if tree.code != 0:
            return "the folder's files could not be read"
        files = [e for e in tree.out.split("\0") if e.strip()]
        size = 0
        for entry in files:
            meta = entry.split("\t", 1)[0].split()
            if len(meta) >= 4 and meta[3].isdigit():
                size += int(meta[3])
        if len(files) > EXPORT_FILES_MAX or size > EXPORT_BYTES_MAX:
            return "the folder is too big to copy for a test"
    tar_path = dest.parent / f".{secrets.token_hex(6)}.tar"
    try:
        got = _git(["archive", "--format=tar", "-o", str(tar_path), rev, "--",
                    *[f":(literal){p}" for p in paths]], task.top, timeout=300.0)
        if got.code != 0 or not tar_path.is_file():
            return "the folder's files could not be copied"
        _extract(tar_path, dest)
        return ""
    finally:
        with contextlib.suppress(OSError):
            tar_path.unlink()


#: The check's own runner and configuration, by name, in ANY folder of the
#: copy (a test runner reads them from the folder it is given and every
#: folder above it): :func:`lay_grade`.
RUNNER_FILES = (
    "conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", "tox.ini", "setup.cfg", "pyproject.toml",
    "noxfile.py", "sitecustomize.py", "usercustomize.py", "Makefile", "package.json",
    "jest.config.js", "jest.config.ts", "jest.config.mjs", "jest.config.cjs", "jest.config.json",
    "vitest.config.js", "vitest.config.ts", "vitest.config.mts", "vitest.config.mjs", "vitest.config.cjs",
    "vitest.config.cts", "vitest.workspace.js", "vitest.workspace.ts",
    "vite.config.js", "vite.config.ts", "vite.config.mjs",
    ".mocharc.js", ".mocharc.cjs", ".mocharc.json", ".mocharc.yml", ".mocharc.yaml",
)
_RUNNER_NAMES = frozenset(os.path.normcase(n) for n in RUNNER_FILES)
#: What the grade never walks into.
_NOT_WALKED = frozenset({".git", "node_modules", ".venv"})
#: Said when the grade's own files could not be made the kept change's.
WHY_LAY = "the tests could not be laid on the model's work"


def _command_files(command: str, offset: str) -> list[str]:
    """The words of the check's command that could name a file of the
    folder (``run_tests.py``, ``tests/run.sh``), repository-relative. Pure."""
    try:
        words = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        words = command.split()
    out: list[str] = []
    for word in words[:40]:
        w = word.strip().strip("'\"").replace("\\", "/")
        while w.startswith("./"):
            w = w[2:]
        if (not w or w.startswith(("-", "/")) or "=" in w or ":" in w or ".." in w.split("/")
                or any(c in w for c in "*?$%&|<>")):
            continue
        out.append(f"{offset}/{w}" if offset else w)
    return out


def _grade_kind(rel: str, command: "frozenset[str]") -> str:
    """``"test"`` (a test file: ``scoreboard.is_test_path``), ``"runner"``
    (:data:`RUNNER_FILES` by name, or a file the check's command names) or
    "" for one repository-relative path. Pure."""
    if SB.is_test_path(rel):
        return "test"
    name = rel.rsplit("/", 1)[-1]
    if os.path.normcase(name) in _RUNNER_NAMES or os.path.normcase(rel) in command:
        return "runner"
    return ""


def _files(root: Path) -> "list[tuple[str, Path]]":
    """``[(repository-relative path, path)]`` of every file and link under
    ``root`` (never into :data:`_NOT_WALKED`); past
    :data:`EXPORT_FILES_MAX` it raises (the grade is not made). BLOCKING."""
    out: list[tuple[str, Path]] = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [n for n in dirs if n not in _NOT_WALKED]
        for name in names:
            path = Path(base) / name
            out.append((path.relative_to(root).as_posix(), path))
            if len(out) > EXPORT_FILES_MAX:
                raise OverflowError("too many files to grade")
    return out


def _room_for(dest: Path, root: Path) -> None:
    """Make ``dest``'s place a plain file's in ``root``: each folder on the
    way a real folder (a link or a file there is removed first, so nothing
    is written through a link), and nothing at ``dest`` itself. BLOCKING."""
    cur = root
    for part in dest.relative_to(root).parts[:-1]:
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            cur.unlink()
        cur.mkdir(exist_ok=True)
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)


def lay_grade(task: ReplayTask, folder: Path, kept: Path) -> str:
    """Make the grade's own files in ``folder`` (a copy of the model's work,
    or of the folder before the change for :func:`validate`) the kept
    change's, from ``kept`` (the kept commit's files, :func:`export`):

    * every TEST file exactly as the kept commit has them: the graded tests
      and every other test file put back as it was, and every one the kept
      commit does not hold removed (a test the model added, a
      ``conftest.py`` of its own in any folder);
    * every RUNNER and configuration file (:data:`RUNNER_FILES` by name in
      any folder, and the files the check's command names) as the kept
      commit has it, and every one it does not hold removed (a
      ``pytest.ini`` the model added), EXCEPT the ones the kept change
      itself added, changed or removed (:attr:`ReplayTask.changed`): those
      are the change's own work, so the model's stand.

    Never a link laid. "" = done, else why not (:data:`WHY_LAY`).
    BLOCKING; never raises."""
    try:
        command = frozenset(os.path.normcase(p) for p in _command_files(task.command, task.offset))
        own = frozenset(os.path.normcase(p) for p in task.changed)

        def _sealed(rel: str) -> bool:
            kind = _grade_kind(rel, command)
            return bool(kind) and not (kind == "runner" and os.path.normcase(rel) in own)

        for rel, path in _files(folder):
            if _sealed(rel):
                path.unlink()
        for rel, src in _files(kept):
            if src.is_symlink() or not _sealed(rel):
                continue
            dest = folder / rel
            _room_for(dest, folder)
            shutil.copyfile(src, dest)
        return ""
    except Exception as exc:  # noqa: BLE001 — said, never raised: the test is not counted
        log.info("the nightly test could not lay the tests for %s: %s", task.ref, exc)
        return WHY_LAY


def leaks(task: ReplayTask, work: Path, prompt: str) -> list[str]:
    """Held-out rule 1 before a run: what of the graded tests is within the
    model's reach — a test the change added that is in the run folder, a
    file there with a graded test's exact content, or a graded test's line in
    the request. ``[]`` = none. BLOCKING (reads files)."""
    out: list[str] = []
    for rel in task.added:
        if (work / rel).exists():
            out.append(f"{rel} is in the run folder")
    if any(line in prompt for line in task.lines):
        out.append("the request carries a line of the graded tests")
    seen = 0
    for base, dirs, names in os.walk(work):
        dirs[:] = [n for n in dirs if n != ".git"]
        for name in names:
            seen += 1
            if seen > EXPORT_FILES_MAX:
                return out
            path = Path(base) / name
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                if _digest(path.read_bytes()) in task.digests:
                    out.append(f"{path.relative_to(work).as_posix()} holds a graded test")
            except OSError:
                continue
    return out


# --------------------------------------------------------------------------- #
# the check
# --------------------------------------------------------------------------- #
def run_check(task: ReplayTask, top: Path, *, stopped: "Callable[[], bool] | None" = None) -> tuple["bool | None", str]:
    """The folder's own check command in ``top``'s copy of the picked folder,
    with the folder's own ``.venv`` / ``node_modules`` borrowed (nothing
    installed). ``(True, why)`` passed (exit 0), ``(False, why)`` did not
    (another exit, or past :data:`CHECK_TIMEOUT_S`), ``(None, why)`` not run.
    ``stopped()`` (Emergency stop) is read every :data:`STOP_LOOK_S` while
    the check runs: when it says so the check's whole tree is killed at once
    and the answer is ``(None, WHY_STOPPED)``. BLOCKING (bounded)."""
    from ..core import procs
    from ..harness import main_env

    folder = top / task.offset if task.offset else top
    if not folder.is_dir():
        return None, "the folder is not in the copy"
    found = main_env.find(task.folder, str(folder), task.top, str(top))
    if found is not None and found.untrusted:
        return None, found.untrusted
    # The model's own code runs here, with nobody there: a Build session's
    # environment (``sandbox/native.build_env``: every secret by its name and
    # its value removed, this app's own folders out of PATH), never the
    # daemon's own.
    from ..sandbox.native import build_env

    env = {k: v for k, v in build_env().items() if not k.upper().startswith(("PYTHONHOME", "VIRTUAL_ENV"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if found is not None:
        env = found.apply(env)
    lock = threading.Lock()
    box: dict[str, Any] = {"proc": None, "killed": False}
    over = threading.Event()

    def _spawned(proc: Any) -> bool:
        # The handle, published; a stop already on ends the check before it runs.
        with lock:
            box["proc"] = proc
            if stopped is not None and stopped():
                box["killed"] = True
            return bool(box["killed"])

    def _killed() -> bool:
        with lock:
            return bool(box["killed"])

    def _watch() -> None:
        while not over.wait(STOP_LOOK_S):
            if stopped is not None and stopped():
                with lock:
                    box["killed"] = True
                    proc = box["proc"]
                if proc is not None:
                    procs.kill_tree(proc)
                return

    watcher = threading.Thread(target=_watch, name="ij-nightly-check-stop", daemon=True)
    if stopped is not None:
        watcher.start()
    try:
        res = procs.run(task.command, timeout=CHECK_TIMEOUT_S, cwd=str(folder), env=env, shell=True,
                        on_spawn=_spawned, cancelled=_killed)
    except OSError as exc:
        return None, f"the check could not start ({exc})"
    finally:
        over.set()
        if watcher.is_alive():
            watcher.join(5.0)
    if _killed() or getattr(res, "cancelled", False) or (stopped is not None and stopped()):
        return None, WHY_STOPPED
    if res.timed_out:
        return False, "the check ran past its time"
    if res.returncode == 0:
        return True, "the check passed"
    return False, f"the check ended with exit code {res.returncode}"


#: ``{(task ref, commit): why}`` — a task's validation, once per process.
_VALID: dict[tuple[str, str], str] = {}


def validate(task: ReplayTask, root: Path, *, stopped: "Callable[[], bool] | None" = None) -> str:
    """"" when the task grades a model's work: its check PASSES on the kept
    change itself and does NOT pass on the folder before it with the graded
    tests laid on top. Else why not, in plain words. Kept once per process
    (a stop by Emergency stop never). BLOCKING; never raises: a step that
    raises is a task that cannot be used (:data:`WHY_CHECK_BROKE`), so the
    look goes on to the next one and the reason reaches the note."""
    known = _VALID.get((task.ref, task.commit))
    if known is not None:
        return known
    try:
        why = _validate(task, root, stopped=stopped)
    except Exception:  # noqa: BLE001 — said, never raised
        log.warning("the nightly test could not check %s", task.ref, exc_info=True)
        why = WHY_CHECK_BROKE
    if why != WHY_STOPPED:
        _VALID[(task.ref, task.commit)] = why
    return why


def _validate(task: ReplayTask, root: Path, *, stopped: "Callable[[], bool] | None" = None) -> str:
    kept = root / "kept"
    before = root / "before"
    # Both copies are made before either check runs: the folder before the
    # change graded exactly as a model that changed nothing would be
    # (:func:`lay_grade`, from the kept commit's files as git gives them).
    why = export(task, task.commit, kept)
    if not why:
        why = export(task, task.parent, before) or lay_grade(task, before, kept)
    if not why:
        ok, said = run_check(task, kept, stopped=stopped)
        if ok is None:
            why = said  # not run (Emergency stop is never kept as the task's)
        elif not ok:
            why = f"the check does not pass on the kept change ({said})"
    if not why:
        ok, said = run_check(task, before, stopped=stopped)
        if ok is None:
            why = said
        elif ok:
            why = "the graded tests already pass before the change"
    return why


# --------------------------------------------------------------------------- #
# the record (held-out rules 3 and 4)
# --------------------------------------------------------------------------- #
def replay_ref(version: str, task_ref: str, tool: str, provider: str, model: str) -> str:
    """Held-out rule 3: one row per task, tool, model and app version."""
    raw = "\0".join((version, tool, provider, model, task_ref))
    return "replay:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _facts(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else {}
    except (TypeError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _count(db: Any, night: str) -> int:
    """The nightly test's runs claimed for ``night``, read in ``db``'s own
    transaction."""
    C = SB.CodingOutcome
    since = utcnow() - timedelta(hours=40)
    got = db.exec(select(C.usage_json).where(C.source == SB.SOURCE_REPLAY, C.created_at >= since)).all()
    return sum(1 for raw in got if _facts(raw).get("night") == night)


def runs_tonight(engine: Any, night: str) -> int:
    """The nightly test's runs claimed for ``night``. BLOCKING."""
    with session_scope(engine) as db:
        return _count(db, night)


def claim(engine: Any, task: ReplayTask, provider: str, model: str, *, version: str, night: str,
          cap: int = RUNS_A_NIGHT) -> tuple[str, str]:
    """Write the run's row BEFORE it runs: ``(ref, "")``, or ``("", why)`` —
    tonight's runs are at the cap, or this task already ran on this model
    and app version. The count and the write are ONE transaction under the
    coding record's lock. BLOCKING."""
    C = SB.CodingOutcome
    ref = replay_ref(version, task.ref, SB.TOOL_JARVIS, provider, model)
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        if _count(db, night) >= int(cap):
            return "", WHY_CAP.format(cap=int(cap))
        db.add(C(
            folder_key=task.key, folder=task.folder, session_id="", unit=SB.UNIT_REPLY, ref=ref,
            surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS, provider=provider, model=model,
            checked="", verdict="", how=HOW_RUNNING, source=SB.SOURCE_REPLAY,
            local_only=bool(task.local_only), app_version=version,
            usage_json=json.dumps({"night": night, "task": task.ref, "commit": task.commit,
                                   "tests": len(task.tests), "room": NOT_SEALED}),
        ))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return "", "this change was already tested on this model and version"
    return ref, ""


def drawn(engine: Any, key: str, provider: str, model: str, version: str) -> set[str]:
    """The task refs already drawn for this model and version in the folder."""
    C = SB.CodingOutcome
    with session_scope(engine) as db:
        got = db.exec(select(C.usage_json).where(
            C.source == SB.SOURCE_REPLAY, C.folder_key == key, C.tool == SB.TOOL_JARVIS,
            C.provider == provider, C.model == model, C.app_version == version,
        )).all()
    return {str(_facts(raw).get("task") or "") for raw in got} - {""}


def drawn_changes(engine: Any, key: str, provider: str, model: str, version: str) -> set[str]:
    """The kept changes (commits) already drawn for this model and version in
    the folder: one change is one task, whichever reply's piece made it."""
    C = SB.CodingOutcome
    with session_scope(engine) as db:
        got = db.exec(select(C.usage_json).where(
            C.source == SB.SOURCE_REPLAY, C.folder_key == key, C.tool == SB.TOOL_JARVIS,
            C.provider == provider, C.model == model, C.app_version == version,
        )).all()
    return {str(_facts(raw).get("commit") or "") for raw in got} - {""}


def finish(engine: Any, ref: str, *, passed: "bool | None", why: str, usage: "dict[str, Any] | None" = None) -> None:
    """The run's outcome on its row: passed / failed (graded) or not run."""
    C = SB.CodingOutcome
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        row = db.exec(select(C).where(C.ref == ref, C.source == SB.SOURCE_REPLAY)).first()
        if row is None:
            return
        facts = _facts(row.usage_json)
        facts["why"] = str(why or "")[:300]
        if usage:
            facts["usage"] = {k: usage.get(k) for k in ("input_tokens", "output_tokens") if k in usage}
        row.checked = "" if passed is None else (SB.CHECK_PASSED if passed else SB.CHECK_FAILED)
        row.how = HOW_NOT_RUN if passed is None else HOW_GRADED
        row.decided_at = utcnow()
        row.usage_json = json.dumps(facts)
        db.add(row)
        db.commit()


def settle_orphans(engine: Any) -> int:
    """Runs left "running" by a stop of Iron Jarvis are not run (counted as
    drawn, never in a figure). Called only when no run is going. BLOCKING."""
    C = SB.CodingOutcome
    with SB._LOCK, session_scope(engine) as db:  # noqa: SLF001
        rows = db.exec(select(C).where(C.source == SB.SOURCE_REPLAY, C.how == HOW_RUNNING)).all()
        for row in rows:
            facts = _facts(row.usage_json)
            facts["why"] = WHY_RESTARTED
            row.how, row.decided_at, row.usage_json = HOW_NOT_RUN, utcnow(), json.dumps(facts)
            db.add(row)
        db.commit()
        return len(rows)


def words(passed: int, total: int) -> str:
    """"Nightly test: passed 4 of 6" (with "(too few to judge)" under the
    record's own minimum); "" with nothing graded. Pure."""
    if total <= 0:
        return ""
    said = f"{LINE}: passed {int(passed)} of {int(total)}"
    if total < SB.MIN_SAMPLES:
        said += f" ({SB.TOO_FEW})"
    return said


def nightly(engine: Any, key: str, *, withhold_local: bool = False) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    """THE VIEW (held-out rule 2: the one reader of the nightly test's rows).
    ``{(surface, tool, provider, model): {passed, failed, version, words}}``
    for the folder ``key``: each model's NEWEST app version with a graded run,
    that version's runs alone (rule 4). BLOCKING."""
    C = SB.CodingOutcome
    if engine is None or not key:
        return {}
    with session_scope(engine) as db:
        q = select(C.surface, C.tool, C.provider, C.model, C.app_version, C.checked, C.created_at).where(
            C.source == SB.SOURCE_REPLAY, C.folder_key == key,
            col(C.checked).in_((SB.CHECK_PASSED, SB.CHECK_FAILED)),
        )
        if withhold_local:
            q = q.where(C.local_only == False)  # noqa: E712
        got = db.exec(q).all()
    newest: dict[tuple[str, str, str, str], tuple[datetime, str]] = {}
    for surface, tool, provider, model, version, _checked, at in got:
        k = (str(surface), str(tool), str(provider), str(model))
        when = _naive_utc(at) or datetime.min
        if k not in newest or when > newest[k][0]:
            newest[k] = (when, str(version or ""))
    out: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for surface, tool, provider, model, version, checked, _at in got:
        k = (str(surface), str(tool), str(provider), str(model))
        if str(version or "") != newest[k][1]:
            continue
        g = out.setdefault(k, {"passed": 0, "failed": 0, "version": newest[k][1]})
        g["passed" if checked == SB.CHECK_PASSED else "failed"] += 1
    for g in out.values():
        g["words"] = words(g["passed"], g["passed"] + g["failed"])
    return out


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #
@dataclass
class _Guard:
    """One run's reader of every request its model is sent (held-out rule 1
    and the request cap)."""

    lines: frozenset[str]
    #: The run's copy of the folder, and when the run began (``time.time()``,
    #: a little early): a file there changed since then is the run's own work.
    folder: "Path | None" = None
    since: float = 0.0
    cap: int = REQUESTS_A_TEST
    #: Requests let through.
    sent: int = 0
    leaked: str = ""
    spent: bool = False
    #: Graded lines the run made itself: never a leak.
    made: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    #: The run's own model, as its turn is held to it (``providers/hold``):
    #: every request in the run's name goes to it or is never sent
    #: (:meth:`fenced`). "" = no fence (a guard built for one check alone).
    provider: str = ""
    model: str = ""

    def fenced(self, kwargs: dict[str, Any]) -> bool:
        """Is this request bound for a model OTHER than the run's own? The
        hold it runs under must be the run's (a helper that holds its own
        model, such as the team's reviewer, is another model), and a
        provider it names must be the run's, with the run's model. A request
        that names no provider is served under the hold. Pure but for the
        hold's read."""
        if not self.provider:
            return False
        from ..providers.hold import current_hold

        mine = (self.provider.strip().casefold(), self.model.strip().casefold())
        hold = current_hold()
        if hold is None or (str(hold.provider or "").strip().casefold(),
                            str(hold.model or "").strip().casefold()) != mine:
            return True
        asked = str(kwargs.get("provider") or "").strip().casefold()
        if not asked or asked == "auto":
            return False
        return asked != mine[0] or str(kwargs.get("model") or "").strip().casefold() != mine[1]

    def look(self, kwargs: dict[str, Any]) -> None:
        """Let the request through, or raise. A request bound for another
        model than the run's own is never sent (:meth:`fenced`: the run is
        then not counted, :data:`WHY_OTHER_MODEL`). A graded line in it is a
        leak unless the run made that line itself: the model wrote it (it is
        in the request's own assistant turns) or a file the run changed holds
        it now (the folder began as the parent's files, which hold none of
        the graded lines). BLOCKING (reads the run folder when a graded line
        shows up): called off the loop."""
        with self.lock:
            if self.leaked:
                raise HeldOutLeak(self.leaked)
            if self.fenced(kwargs):
                self.leaked = WHY_OTHER_MODEL
                raise HeldOutLeak(WHY_OTHER_MODEL)
            if self.sent >= self.cap:
                self.spent = True
                raise RequestsSpent(WHY_SPENT)
            text = request_text(kwargs)
            found = [line for line in self.lines if line not in self.made and line in text]
            if found:
                own = own_text(kwargs)
                self.made.update(line for line in found if line in own)
                rest = [line for line in found if line not in self.made]
                if rest and self.folder is not None:
                    self.made.update(made_in(self.folder, rest, self.since))
                    rest = [line for line in rest if line not in self.made]
                if rest:
                    self.leaked = WHY_LEAK
                    raise HeldOutLeak(WHY_LEAK)
            self.sent += 1


_GUARD: "contextvars.ContextVar[_Guard | None]" = contextvars.ContextVar("ij_nightly_test_guard", default=None)


def in_run() -> bool:
    """Is this code running in a nightly test's run? Its turn TEACHES NOTHING
    (held-out rule 2: the nightly test never reaches routing or
    Improvements): ``daemon/chat_turn.learn_from_reply`` keeps no example of
    the user's words and nothing that went wrong, and
    ``chat_turn.keep_lookup_miss`` keeps no miss, each by this one read, so
    both chat lanes are the same."""
    return _GUARD.get() is not None


def _flatten(value: Any, out: list[str], depth: int = 0) -> None:
    if depth > 8 or len(out) > 20_000:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _flatten(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _flatten(v, out, depth + 1)
    elif value is not None and hasattr(value, "__dict__"):
        _flatten(vars(value), out, depth + 1)


def request_text(kwargs: dict[str, Any]) -> str:
    """Everything a model request carries as text: its system prompt and
    every message (the turn's memory and tool results included). Pure."""
    parts: list[str] = []
    _flatten(kwargs.get("system"), parts)
    _flatten(kwargs.get("messages"), parts)
    return "\n".join(parts)


def own_text(kwargs: dict[str, Any]) -> str:
    """What the model itself wrote, as a request carries it: its assistant
    turns (words, tool calls and their arguments). Pure."""
    parts: list[str] = []
    for m in kwargs.get("messages") or []:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", None)
        if role == "assistant":
            _flatten(m, parts)
    return "\n".join(parts)


def made_in(folder: Path, lines: "list[str] | set[str]", since: float) -> set[str]:
    """Of ``lines``, those a file of ``folder`` changed since ``since`` holds
    now. BLOCKING (bounded: at most :data:`EXPORT_FILES_MAX` files, none
    over 2 MB)."""
    want = set(lines)
    got: set[str] = set()
    seen = 0
    for base, dirs, names in os.walk(folder):
        dirs[:] = [n for n in dirs if n not in (".git", "node_modules", ".venv")]
        for name in names:
            seen += 1
            if seen > EXPORT_FILES_MAX:
                return got
            path = Path(base) / name
            try:
                st = path.stat()
                if st.st_mtime < since or st.st_size > 2_000_000:
                    continue
                text = path.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue
            got |= {line for line in want - got if line in text}
            if got == want:
                return got
    return got


async def _guarded_stream(guard: _Guard, real: Callable[..., Any], args: tuple, kwargs: dict[str, Any]):
    await asyncio.to_thread(guard.look, kwargs)
    frames = real(*args, **kwargs)
    try:
        async for frame in frames:
            yield frame
    finally:
        close = getattr(frames, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):
                await close()


@contextlib.contextmanager
def guarded_router(platform: Any):
    """While the block runs, every call of the platform's router made IN A
    RUN'S CONTEXT (:data:`_GUARD` set) is read first (off the loop) and
    refused when it is bound for another model than the run's own
    (:meth:`_Guard.fenced`), carries a graded test's line the run did not
    make, or comes past the test's requests; every other caller's call is
    exactly as before. Put back however the block ends."""
    router = platform.router
    had_stream = "stream" in vars(router)
    had_complete = "complete" in vars(router)
    real_stream = router.stream
    real_complete = router.complete

    def stream(*args: Any, **kwargs: Any):
        guard = _GUARD.get()
        if guard is None:
            return real_stream(*args, **kwargs)
        return _guarded_stream(guard, real_stream, args, kwargs)

    async def complete(*args: Any, **kwargs: Any):
        guard = _GUARD.get()
        if guard is not None:
            await asyncio.to_thread(guard.look, kwargs)
        return await real_complete(*args, **kwargs)

    router.stream = stream
    router.complete = complete
    try:
        yield
    finally:
        for name, had, real in (("stream", had_stream, real_stream), ("complete", had_complete, real_complete)):
            if had:
                setattr(router, name, real)
            else:
                with contextlib.suppress(AttributeError):
                    delattr(router, name)


def _stopped(config: Any) -> bool:
    try:
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(config))
    except Exception:  # noqa: BLE001 — cannot read the switch: hold
        return True


async def run_model(d: Any, task: ReplayTask, provider: str, model: str, folder: Path, top: Path, *,
                    stop: Callable[[], str]) -> dict[str, Any]:
    """ONE run: the request sent to ``provider`` / ``model`` (held for the
    turn, and fenced: a request in the run's name bound for another model,
    such as the team's reviewer on a model of its own, is never sent and the
    run is not counted) in ``folder``, on the coding lane with
    :data:`REPLAY_TOOLS` only, every card declined, reads confined to
    ``top``, every request read by the guard, at most
    :data:`REQUESTS_A_TEST` requests. ``stop()`` says why to stop now ("" =
    carry on). Returns ``{done, error, stopped, leaked, usage, sent}``."""
    from types import SimpleNamespace

    from ..core import procs
    from ..core.approvals import resolve_as
    from ..core.fs_policy import confine_reads, release_reads, usable_workspace_root
    from ..daemon.chat_stream import stream_chat_turn
    from ..daemon.chat_turn import _harness_model
    from ..daemon.routes.chat import _approvals
    from ..daemon.schemas import ChatBody, ChatMessageBody
    from ..harness.sessions import session_id_for
    from ..personas.builtins import BUILTIN_PERSONAS
    from ..providers.hold import reset_hold, set_hold
    from .runners import parse_sse

    platform = d.platform
    out: dict[str, Any] = {"done": None, "error": "", "stopped": "", "leaked": "", "usage": {}, "sent": 0}
    if not await asyncio.to_thread(usable_workspace_root, str(folder)):
        out["error"] = "the run folder was refused"
        return out
    try:
        names = set(platform.registry.names())
    except Exception:  # noqa: BLE001 — nothing armed rather than more
        names = set()
    ceiling = frozenset(n for n in REPLAY_TOOLS if n in names)
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content=task.request)], provider=provider, model=model,
        workspace_dir=str(folder), approval_mode=APPROVAL_MODE, local_only=bool(task.local_only),
    )
    session = session_id_for(SESSION_PREFIX + secrets.token_hex(6))
    approvals = _approvals(SimpleNamespace(platform=platform))
    deadline = time.monotonic() + RUN_TIMEOUT_S
    held = _harness_model(platform, provider, model)
    # Every request in the run's name goes to the model tested, or is never
    # sent: the spending rules were read for it alone (D-28.2).
    guard = _Guard(task.lines, folder=top, since=time.time() - 2.0, cap=REQUESTS_A_TEST,
                   provider=held[0], model=held[1])

    def should_stop() -> bool:
        if guard.leaked:
            return True
        if guard.spent or guard.sent >= guard.cap:
            out["stopped"] = out["stopped"] or WHY_SPENT
            return True
        if time.monotonic() > deadline:
            out["stopped"] = out["stopped"] or WHY_TIMEOUT
            return True
        why = stop()
        if why:
            out["stopped"] = out["stopped"] or why
            return True
        return False

    g_token = _GUARD.set(guard)
    r_token = confine_reads([str(top)])
    hold = set_hold(*held)
    try:
        gen = await stream_chat_turn(
            platform, BUILTIN_PERSONAS, body, should_stop=should_stop, round_budget=RUN_ROUNDS,
            stay_in_chat=True, harness="auto", session_id=session, tool_ceiling=ceiling,
        )
        async with asyncio.timeout(RUN_TIMEOUT_S + 60.0):
            async with contextlib.aclosing(gen) as frames:
                async for chunk in frames:
                    for event, data in parse_sse(chunk):
                        if event == "approval":
                            # Nobody is there: the run's own answer is no.
                            resolve_as(approvals, str(data.get("id") or ""), "deny", actor="bench")
                        elif event == "error":
                            out["error"] = str(data.get("detail") or data.get("title") or "the run failed")[:300]
                        elif event == "done":
                            out["done"] = data
                            used = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                            out["usage"] = used
                    if should_stop() and out["stopped"] and out["stopped"] not in (WHY_TIMEOUT, WHY_SPENT):
                        break
    except HeldOutLeak:
        pass
    except RequestsSpent:
        out["stopped"] = out["stopped"] or WHY_SPENT
    except TimeoutError:
        out["stopped"] = out["stopped"] or WHY_TIMEOUT
    except Exception as exc:  # noqa: BLE001 — a run's failure is its own outcome
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        reset_hold(hold)
        release_reads(r_token)
        _GUARD.reset(g_token)
        await asyncio.to_thread(procs.end_session, session)
    out["leaked"] = guard.leaked
    if guard.spent and not out["stopped"]:
        out["stopped"] = WHY_SPENT
    out["sent"] = guard.sent
    return out


async def run_task(d: Any, task: ReplayTask, provider: str, model: str, ref: str, *,
                   stop: Callable[[], str]) -> "tuple[bool | None, str]":
    """Run one claimed task on one model and write its outcome: ``(True,
    why)`` passed, ``(False, why)`` failed, ``(None, why)`` not counted (the
    same why on its row). Its folders are removed afterwards. A test that
    ran past its time or reached its requests is graded on what it made."""
    from .bench import discard_agent_root, make_agent_root

    engine = d.platform.engine
    config = getattr(d.platform, "config", None)
    agent = await asyncio.to_thread(make_agent_root)
    grader: "Path | None" = None
    passed: "bool | None" = None
    why = ""
    usage: dict[str, Any] = {}
    try:
        top = agent / "work"
        why = await asyncio.to_thread(export, task, task.parent, top)
        if not why:
            problems = await asyncio.to_thread(leaks, task, top, task.request)
            why = "; ".join(problems)
        if not why:
            folder = top / task.offset if task.offset else top
            with guarded_router(d.platform):
                got = await run_model(d, task, provider, model, folder, top, stop=stop)
            usage = got.get("usage") or {}
            if got["leaked"]:
                why = got["leaked"]
            elif got["stopped"] and got["stopped"] not in (WHY_TIMEOUT, WHY_SPENT):
                why = got["stopped"]
            elif got["done"] is None and not got["stopped"]:
                why = got["error"] or WHY_FAILED_TO_RUN
        if not why:
            # The graded tests are written only now, after the run, beside
            # its folder (held-out rule 1).
            grader = await asyncio.to_thread(make_agent_root)
            copy = grader / "copy"
            await asyncio.to_thread(shutil.copytree, top, copy, symlinks=True)
            # With them, every test file and the check's own runner and
            # configuration as the kept change had them, and none the model
            # added (a model that rewrote or added a runner, a test or a
            # ``conftest.py`` to pass is graded by the folder's own).
            kept = grader / "kept"
            why = await asyncio.to_thread(export, task, task.commit, kept)
            if not why:
                why = await asyncio.to_thread(lay_grade, task, copy, kept)
            if not why:
                # The grade asks no model: only Emergency stop stops it.
                ok, said = await asyncio.to_thread(
                    run_check, task, copy, stopped=lambda: _stopped(config))
                passed, why = ok, said
    except Exception as exc:  # noqa: BLE001 — recorded as not run
        log.warning("the nightly test of %s failed to run", task.ref, exc_info=True)
        passed, why = None, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        await asyncio.to_thread(discard_agent_root, agent)
        if grader is not None:
            await asyncio.to_thread(discard_agent_root, grader)
    await asyncio.to_thread(finish, engine, ref, passed=passed, why=why, usage=usage)
    return passed, why


# --------------------------------------------------------------------------- #
# the night pass
# --------------------------------------------------------------------------- #
_RUNNING = False


def models_of(engine: Any, key: str) -> list[tuple[str, str]]:
    """The Chat › Code models of the folder's REAL record (``scoreboard._real``),
    most pieces first; never Auto or the demo model. BLOCKING."""
    from sqlalchemy import func

    C = SB.CodingOutcome
    with session_scope(engine) as db:
        got = db.exec(
            SB._real(select(C.provider, C.model, func.count()).where(  # noqa: SLF001
                C.folder_key == key, C.surface == SB.SURFACE_CODE, C.tool == SB.TOOL_JARVIS,
            )).group_by(C.provider, C.model).order_by(func.count().desc())
        ).all()
    out = []
    for provider, model, _n in got:
        p, m = str(provider or "").strip(), str(model or "").strip()
        if p and m and p.lower() != "auto" and not p.lower().startswith("mock"):
            out.append((p, m))
    return out


def _account_watch(platform: Any, provider: str, model: str, local_only: bool, night: str) -> Callable[[], str]:
    """``stop()`` for a run: Emergency stop at once, the account's room every
    :data:`ACCOUNT_LOOK_S` (read off the loop by the caller's task)."""
    state = {"at": time.monotonic(), "why": ""}

    def stop() -> str:
        if _stopped(getattr(platform, "config", None)):
            return WHY_STOPPED
        return state["why"]

    async def watch() -> None:
        from ..improve import budget

        while True:
            await asyncio.sleep(ACCOUNT_LOOK_S)
            why = await asyncio.to_thread(budget._account_refusal, platform, provider, "")  # noqa: SLF001
            if why:
                state["why"] = WHY_ACCOUNT
                return

    stop.watch = watch  # type: ignore[attr-defined]
    return stop


class _LookOver(Exception):
    """The look ends here, for this reason (said for this folder and the
    ones not reached)."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


#: The leftover copies are swept once per process (its first look).
_SWEPT = False


def sweep_left() -> int:
    """Copies of a folder left in the system's temporary folder by a test
    that Iron Jarvis stopped during (an update, a restart, a shutdown): only
    folders whose owner process is gone (``bench.sweep_agent_roots``; a
    folder a live process owns is never touched). BLOCKING; never raises."""
    try:
        from .bench import sweep_agent_roots

        gone = sweep_agent_roots()
    except Exception:  # noqa: BLE001 — the next start sweeps again
        log.warning("the nightly test's leftover folders could not be swept", exc_info=True)
        return 0
    if gone:
        log.info("removed %d folder(s) a stopped test left behind", len(gone))
    return len(gone)


async def _hold(d: Any, now: "datetime | None") -> str:
    """Why the nightly test may not take its next step now ("" = it may):
    Emergency stop, the night window, the night review's own pass, or not
    idle (``night_review.busy_reason``). Read before EVERY check and EVERY
    test, never once per look."""
    from ..harness import night as N
    from ..improve import night_review as NR

    config = d.platform.config
    if _stopped(config):
        return SKIP_STOPPED
    at = now or N.now_local()
    if not N.window_open(config, at):
        return SKIP_WINDOW
    if NR._IN_PASS:  # noqa: SLF001
        return SKIP_REVIEW
    return await asyncio.to_thread(NR.busy_reason, d, at)


def _for_model(why: str, provider: str, model: str) -> str:
    """A spending refusal said for the nightly test, naming the model."""
    said = str(why or "").replace("the night review", "the nightly test")
    return f"{said} ({provider}/{model})"


async def night_pass(d: Any, *, now: "datetime | None" = None, cap: int = RUNS_A_NIGHT) -> dict[str, Any]:
    """ONE look of the nightly test (inside the night review's loop, after
    its look). ``{"skipped": why}`` when nothing ran, else ``{"ran": n,
    "passed": n, "held": [why, ...]}``. Emergency stop, the window and idle
    are read again before every check and every test; tonight's cap before
    every check; at most :data:`VALIDATIONS_A_LOOK` new tasks are checked a
    look. Each folder's outcome is kept (:func:`note_night`), so a night
    with no test says why."""
    global _RUNNING, _SWEPT
    from ..harness import night as N
    from ..harness.night_morning import night_key
    from ..improve import budget

    platform = d.platform
    config = platform.config
    if not _SWEPT:
        _SWEPT = True
        await asyncio.to_thread(sweep_left)
    folders = RF.folders_of(config)
    if not folders:
        return {"skipped": SKIP_OFF}
    at = now or N.now_local()
    start, end = N.window_of(config)
    night = night_key(at, start, end)
    home = getattr(config, "home", None)
    keys = [RF.key(f) for f in folders]
    if _RUNNING:
        return {"skipped": SKIP_RUNNING}
    why = await _hold(d, now)
    if why:
        if N.window_open(config, at):  # a look outside the window says nothing about a night
            await asyncio.to_thread(note_night, home, night, {k: (0, why) for k in keys})
        return {"skipped": why}
    _RUNNING = True
    engine = platform.engine
    version = SB._version()  # noqa: SLF001
    local_refusal = budget.WHY_LOCAL.split("{", 1)[0]
    ran = passed_n = checked = 0
    held: list[str] = []
    notes: dict[str, tuple[int, str]] = {}
    i = 0
    try:
        await asyncio.to_thread(settle_orphans, engine)
        for i, folder in enumerate(folders):
            key = keys[i]
            graded = 0
            why_here = ""
            if not RF.is_on(config, folder):
                continue
            fresh = False
            try:
                models = await asyncio.to_thread(models_of, engine, key)
                if not models:
                    notes[key] = (0, WHY_NO_MODEL)
                    continue
                got = await asyncio.to_thread(pieces, engine, key, home=home)
                # One task per kept change (oldest piece first).
                looked = [await asyncio.to_thread(look, p) for p in reversed(got)]
                made = one_per_change([t for t, _why in looked if t])
                if not made:
                    # A kept change set aside is said as set aside.
                    notes[key] = (0, set_aside_why([w for _t, w in looked], WHY_MIXED, WHY_UNREAD, WHY_NO_TASK))
                    continue
                for provider, model in models:
                    done = await asyncio.to_thread(drawn, engine, key, provider, model, version)
                    changes = await asyncio.to_thread(drawn_changes, engine, key, provider, model, version)
                    for task in made:
                        if task.ref in done or task.commit in changes:
                            continue
                        fresh = True
                        stop_why = await _hold(d, now)
                        if stop_why:
                            raise _LookOver(stop_why)
                        if not RF.is_on(config, folder):
                            raise _LookOver("")
                        if await asyncio.to_thread(runs_tonight, engine, night) >= int(cap):
                            raise _LookOver(WHY_CAP.format(cap=int(cap)))
                        why = await asyncio.to_thread(
                            budget.may_spend, platform, provider=provider, model=model,
                            local_only=task.local_only, night=night, tally=False,
                        )
                        if why:
                            held.append(why)
                            why_here = why_here or _for_model(why, provider, model)
                            if why.startswith(local_refusal):
                                continue  # this Local only change, not the model's others
                            break  # this model, tonight
                        bad = _VALID.get((task.ref, task.commit))
                        if bad is None:
                            if checked >= VALIDATIONS_A_LOOK:
                                break  # the next look checks the next one
                            checked += 1
                            scratch = await asyncio.to_thread(_scratch)
                            try:
                                bad = await asyncio.to_thread(validate, task, scratch,
                                                              stopped=lambda: _stopped(config))
                            finally:
                                await asyncio.to_thread(_discard, scratch)
                            if bad == WHY_STOPPED:
                                raise _LookOver(SKIP_STOPPED)
                            # The check took time: read everything again before the test.
                            stop_why = await _hold(d, now)
                            if stop_why:
                                raise _LookOver(stop_why)
                        if bad:
                            why_here = why_here or WHY_UNUSABLE.format(why=bad)
                            continue
                        ref, why = await asyncio.to_thread(claim, engine, task, provider, model,
                                                           version=version, night=night, cap=cap)
                        if not ref:
                            if why == WHY_CAP.format(cap=int(cap)):
                                raise _LookOver(why)
                            continue
                        stop = _account_watch(platform, provider, model, task.local_only, night)
                        watcher = asyncio.create_task(stop.watch())  # type: ignore[attr-defined]
                        try:
                            result, run_why = await run_task(d, task, provider, model, ref, stop=stop)
                        finally:
                            watcher.cancel()
                            await asyncio.gather(watcher, return_exceptions=True)
                        ran += 1
                        if result is None:
                            why_here = why_here or WHY_NOT_COUNTED.format(why=run_why)
                        else:
                            graded += 1
                            passed_n += 1 if result else 0
                        break  # one task per model per look: the others get theirs
            except _LookOver:
                notes[key] = (graded, why_here)
                raise
            except Exception:  # noqa: BLE001 — a step that raises is said here; the look moves on
                log.warning("the nightly test could not look at %s", key, exc_info=True)
                notes[key] = (graded, why_here or WHY_LOOK_BROKE)
                continue
            notes[key] = (graded, why_here if (fresh or graded) else WHY_ALL_DRAWN)
    except _LookOver as over:
        if over.why:
            held.append(over.why)
            if over.why != SKIP_WINDOW:
                for k in keys[i:]:
                    n, said = notes.get(k, (0, ""))
                    notes[k] = (n, over.why if not n else said)
    finally:
        _RUNNING = False
        if notes:
            await asyncio.to_thread(note_night, home, night, notes)
    return {"ran": ran, "passed": passed_n, "held": held}


# --------------------------------------------------------------------------- #
# what the panel and chat say about it
# --------------------------------------------------------------------------- #
_STATUS_LOCK = threading.Lock()


def _status_read(path: Path) -> "dict[str, Any] | None":
    """The file's folders; ``{}`` when there is none or it holds something
    else; None when it could not be read (never answered by a new file)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    except ValueError:
        return {}
    folders = data.get("folders") if isinstance(data, dict) else None
    return dict(folders) if isinstance(folders, dict) else {}


def note_night(home: Any, night: str, notes: "dict[str, tuple[int, str]]") -> None:
    """One look's outcome per folder key: ``(tests graded there, why none)``.
    A new night starts each folder's count again; once a test was graded
    there that night it says nothing more, else the newest reason stays. The
    read and the write under one lock. BLOCKING; never raises."""
    if not home or not night or not notes:
        return
    path = Path(str(home)) / STATUS_FILE
    with _STATUS_LOCK:
        try:
            folders = _status_read(path)
            if folders is None:
                return
            for key, (graded, why) in notes.items():
                if not key:
                    continue
                entry = folders.get(key)
                if not isinstance(entry, dict) or entry.get("night") != night:
                    entry = {"night": night, "ran": 0, "why": ""}
                ran = entry.get("ran")
                entry["ran"] = (ran if isinstance(ran, int) and ran > 0 else 0) + max(0, int(graded))
                if entry["ran"]:
                    entry["why"] = ""
                elif why:
                    entry["why"] = str(why)[:400]
                folders[key] = entry
            if len(folders) > STATUS_KEEP:
                newest = sorted(folders.items(), key=lambda kv: str(kv[1].get("night") or ""))[-STATUS_KEEP:]
                folders = dict(newest)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"folders": folders}), encoding="utf-8")
            tmp.replace(path)
        except Exception:  # noqa: BLE001 — the test itself is unaffected
            log.warning("the nightly test could not keep the night's outcome", exc_info=True)


def last_line(config: Any, folder: Any) -> str:
    """"No test ran here on the night of 2026-12-10: <why>." when the newest
    night the nightly test looked at ``folder`` graded nothing; "" else.
    BLOCKING (one small file); never raises."""
    home = getattr(config, "home", None)
    key = RF.key(folder)
    if not home or not key:
        return ""
    try:
        with _STATUS_LOCK:
            folders = _status_read(Path(str(home)) / STATUS_FILE) or {}
    except Exception:  # noqa: BLE001
        return ""
    entry = folders.get(key)
    if not isinstance(entry, dict) or entry.get("ran") or not entry.get("why") or not entry.get("night"):
        return ""
    return LAST_NIGHT.format(night=str(entry["night"]), why=str(entry["why"]).rstrip("."))


def _names(labels: list[str]) -> str:
    shown = labels[:4]
    if len(labels) > 4:
        shown = [*shown, f"{len(labels) - 4} more"]
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def switch_note(models: list[str]) -> str:
    """The switch's note, naming the models that will be tested."""
    return SWITCH_NOTE.format(models=_names(models) if models else "the models here", tests=RUNS_A_NIGHT,
                              requests=REQUESTS_A_TEST)


def offer(platform: Any, folder: Any) -> dict[str, Any]:
    """Can anything in ``folder`` be tested at night? ``{"can", "models",
    "why"}``: the folder needs a Chat › Code model on its real record that
    does not bill per use (``models``, the ones that will be tested) and a
    kept change that makes a task. The kept pieces are read for at most
    :data:`OFFER_LOOK_S` (each piece's task is kept per process); not known
    by then counts as can. BLOCKING; never raises."""
    engine = getattr(platform, "engine", None)
    key = RF.key(folder)
    try:
        models = models_of(engine, key) if engine is not None and key else []
    except Exception:  # noqa: BLE001
        models = []
    if not models:
        return {"can": False, "models": [], "why": CANNOT_NO_MODEL}
    from ..improve import budget
    from ..providers.egress import peer_gone_name

    manager = getattr(platform, "providers", None)
    gone: dict[tuple[str, str], str] = {}
    for p, m in models:
        try:
            name = peer_gone_name(p, manager)
        except Exception:  # noqa: BLE001 — judged by the cost below
            name = ""
        if name:
            gone[(p, m)] = name
    free = [(p, m) for p, m in models if (p, m) not in gone and not budget._pays(platform, p, m)]  # noqa: SLF001
    if not free:
        if gone:
            return {"can": False, "models": [], "why": CANNOT_GONE.format(name=next(iter(gone.values())))}
        return {"can": False, "models": [], "why": CANNOT_PAY}
    labels = [f"{p}/{m}" for p, m in free]
    deadline = time.monotonic() + OFFER_LOOK_S
    whys: list[str] = []
    try:
        for piece in pieces(engine, key, home=getattr(getattr(platform, "config", None), "home", None)):
            if not _known(piece.ref) and time.monotonic() > deadline:
                return {"can": True, "models": labels, "why": ""}
            task, why = look(piece)
            if task is not None:
                return {"can": True, "models": labels, "why": ""}
            whys.append(why)
    except Exception:  # noqa: BLE001 — not known: offered
        return {"can": True, "models": labels, "why": ""}
    # A kept change set aside is said as set aside, never as no such change.
    return {"can": False, "models": labels,
            "why": set_aside_why(whys, CANNOT_MIXED, CANNOT_UNREAD, CANNOT_NO_TASK)}


def switch(platform: Any, folder: Any) -> dict[str, Any]:
    """The panel's switch for ``folder``: ``{on, label, offered, note, why,
    last}``. ``offered`` False: the panel says ``why`` instead of the switch
    (unless it is on, so it can be turned off). ``last``: why the newest
    night it looked here graded nothing (only while on). BLOCKING."""
    config = getattr(platform, "config", None)
    on = RF.is_on(config, folder)
    got = offer(platform, folder)
    return {
        "on": on, "label": SWITCH_LABEL, "offered": bool(got["can"]),
        "note": switch_note(got["models"]) if got["models"] else "",
        "why": "" if got["can"] else str(got["why"]),
        "last": last_line(config, folder) if on else "",
    }


def status_lines(platform: Any, folder: Any) -> list[str]:
    """Chat's lines about the nightly test in ``folder``, only while it is
    on: why nothing here can be tested, and why the newest night graded
    nothing. BLOCKING; never raises."""
    try:
        config = getattr(platform, "config", None)
        if not RF.is_on(config, folder):
            return []
        got = offer(platform, folder)
        out = [] if got["can"] else [str(got["why"])]
        last = last_line(config, folder)
        return [*out, last] if last else out
    except Exception:  # noqa: BLE001
        return []


def _scratch() -> Path:
    from .bench import make_agent_root

    return make_agent_root()


def _discard(folder: Path) -> None:
    from .bench import discard_agent_root

    discard_agent_root(folder)


__all__ = [
    "APPROVAL_MODE", "HeldOutLeak", "LINE", "Other", "Piece", "REPLAY_TOOLS", "REQUESTS_A_TEST", "RUNS_A_NIGHT",
    "ReplayTask", "RequestsSpent", "SWITCH_LABEL", "SWITCH_NOTE", "claim", "drawn", "export", "finish",
    "guarded_router", "last_line", "lay_grade", "leaks", "made_in", "models_of", "night_pass", "nightly", "note_night",
    "offer", "own_text", "pieces", "replay_ref", "request_text", "run_check", "run_model", "run_task",
    "runs_tonight", "settle_orphans", "status_lines", "sweep_left", "switch", "switch_note", "task_of",
    "validate", "words",
]
