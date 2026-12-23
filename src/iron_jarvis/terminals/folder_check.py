"""A TERMINAL'S CODING TOOL CAN BE CHECKED TOO (22-d, R5.13 of the build-out
plan; ``docs/next-leaps/06-coding-proof-council-board-landing.md``, idea 22).

Build › Code checks every reply by itself (22-a, ``hosted/proof``). A Claude
Code or Codex the user runs in a Build TERMINAL has no reply Iron Jarvis can
see end: the terminal shows only its screen. So the check is OFFERED, never
run by itself:

* **The offer.** The terminal's header shows **Check this folder** while a
  coding tool sits QUIET at its prompt (``agent_state`` reads ``idle`` /
  ``done``) after the terminal printed something AND its folder changed since
  the last look (``git status`` of the terminal's folder through
  ``harness.branches._g``: the branch head, every changed and new path, and
  each one's size and time on disk). ``working``, ``blocked`` and ``unknown``
  offer nothing: an unknown state does not prove the work ended
  (``agent_state.py``'s own rule). A folder that is not a git repository is
  never offered (nothing can tell what changed).
* **The press** (:func:`press`) runs THE SAME CHECK as Build › Code:
  ``hosted.proof.decide`` picks the command (the folder's own
  ``finish.toml`` can turn it off), ``proof.run_checks`` runs it (the user's
  PATH and home and no secret, bounded, killed as a tree, below-normal
  priority, one check per folder at a time), ``proof.from_run`` writes the
  record and ``proof.line_for`` the line: "Checked by Iron Jarvis: 1 test
  ran, 0 passed. 1 new file: `tests/test_x.py`." A command the user has not
  said yes to is SHOWN first ("Run `npm test` in this folder?"); only a press
  of Run with exactly that command runs it, and that yes is kept for this
  terminal only (never as the folder's after-reply answer: Build › Code still
  asks its own question). A command a coding tool wrote or ran is never run.
* **The result** goes in the terminal's own side line (``check`` on the
  terminal's row of ``GET /terminals/activity``). Nothing is sent to the
  coding tool and nothing is written to the folder.

PACING. The offer is worked out whenever something reads the terminals'
activity (``GET /terminals/activity``: the Build page while its Terminal
view is on screen, the bell every 15 s, Chat › Code while it is shown, and
the desktop app) or the board's Coding view (24-c: ``GET /board/coding``
and chat's ``coding_board``, through ``harness/board``), and git is read at
most once per terminal every
:data:`READ_EVERY_S`, only when the terminal printed since the last read
while its tool is quiet. A quiet terminal that prints nothing costs no git
read at all, however often it is read.

THE FOLDER is the one the terminal was opened in (``session.cwd``); a ``cd``
typed inside the shell is not followed.

STOPS. A running check ends on the side line's Stop, when its terminal
closes (``TerminalManager.kill`` calls :func:`forget`), on Emergency stop
(:func:`stop_all`, from ``agents/orchestrator``) and when Iron Jarvis closes
(``TerminalManager.kill_all``).

LOCKING. Every change of a terminal's check state is checked and written
under the one :data:`_LOCK`; a git read or a run happens outside it and is
applied only when nothing reset the state meanwhile (``gen``).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

#: At most one git read per terminal in this many seconds (the Build page
#: reads the terminals every 2.5 s while the Terminal view is on screen).
READ_EVERY_S = 10.0
#: The bound of one ``git status`` of the terminal's folder.
GIT_READ_S = 10.0
#: At most this many changed paths are looked at (their size and time).
MAX_PATHS = 2000
#: The states that read as "the tool is quiet at its prompt".
QUIET = frozenset({"idle", "done"})

CHECKING_WORDS = "Iron Jarvis is checking this folder: running `{command}`."
ASK_WORDS = "Run `{command}` in this folder?"
ASK_DETAIL = (
    "Iron Jarvis runs it once, itself, and writes what happened here. Nothing is sent to the coding tool, "
    "and Iron Jarvis asks again only for a different command."
)
#: The command the side line showed is no longer the folder's.
COMMAND_CHANGED = (
    "This folder now proposes another test command, so that one did not run. Press Check this folder again "
    "to see the new one."
)
#: A command the side line cannot show whole is never run from a press.
#: (H-25: a command the side line cannot show exactly is refused in the words
#: of ``proof.why_not_shown_exactly``, the one rule; chat refuses it too.)
#: Chat's words when the folder changed after the check its line describes.
CHANGED_SINCE_WORDS = "The folder changed after that check, so it does not cover what changed since."
#: Chat's words beside a "Not checked" line when the press is offered again.
OFFERED_AGAIN_WORDS = "Check this folder is offered again in the terminal's header on Build."
#: The terminal-only reasons a check did not run (the rest are 22-a's words).
WHY_NOT_GIT = "not_git"
WORDS = {
    "folder": "the terminal's folder is not on this PC (or is a network share).",
    "gone": "the terminal was closed.",
}


@dataclass(frozen=True)
class Snapshot:
    """One look at a folder: its branch head, a digest of every changed path
    with its size and time on disk, and the paths that are new (untracked or
    added)."""

    head: str
    digest: str
    added: frozenset = frozenset()


#: The folder is not a git repository: never offered.
NOT_GIT = Snapshot("", WHY_NOT_GIT)


@dataclass
class _Pane:
    folder: str
    baseline: "Snapshot | None" = None
    baseline_seq: int = 0
    read_key: "tuple | None" = None
    read_at: float = float("-inf")
    reading: bool = False
    gen: int = 0
    offer: bool = False
    result: "dict[str, Any] | None" = None
    ask: str = ""
    yes: set = field(default_factory=set)
    run: Any = None
    runs: int = 0


_LOCK = threading.Lock()
_PANES: "dict[str, _Pane]" = {}
_REFRESH_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="folder-check"
)
_INFLIGHT: "set[concurrent.futures.Future[None]]" = set()


def _now() -> float:
    """The clock (a seam: tests move it, never sleep)."""
    return time.monotonic()


def _ran(rec: "dict[str, Any] | None") -> bool:
    """The record is of a check whose tests RAN (passed, failed, or ran and
    found none): its line describes the folder as it was. A "Not checked"
    record describes no folder."""
    from ..hosted import proof as PROOF

    return bool(rec) and rec.get("tests") in (PROOF.TESTS_PASSED, PROOF.TESTS_FAILED, PROOF.TESTS_NONE)


def _key(folder: str) -> str:
    return os.path.normcase(os.path.normpath(str(folder or ""))).rstrip("\\/")


# --------------------------------------------------------------------------- #
# The folder's state (git)
# --------------------------------------------------------------------------- #
def parse_status(out: str) -> "tuple[str, list[tuple[str, str]]]":
    """``git status --porcelain=v2 -z --branch`` -> ``(head, [(code, path)])``.
    ``code`` is ``?`` for an untracked path, else the entry's two-letter XY
    (``u`` for an unmerged one). Pure."""
    head = ""
    entries: list[tuple[str, str]] = []
    parts = str(out or "").split("\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if not rec:
            continue
        if rec.startswith("# branch.oid "):
            head = rec[len("# branch.oid "):].strip()
        elif rec.startswith("#"):
            continue
        elif rec.startswith("? "):
            entries.append(("?", rec[2:]))
        elif rec.startswith("1 "):
            bits = rec.split(" ", 8)
            if len(bits) == 9:
                entries.append((bits[1], bits[8]))
        elif rec.startswith("2 "):
            bits = rec.split(" ", 9)
            if len(bits) == 10:
                entries.append((bits[1], bits[9]))
            i += 1  # the original path is the next record
        elif rec.startswith("u "):
            bits = rec.split(" ", 10)
            if len(bits) == 11:
                entries.append(("u", bits[10]))
    return head, entries


def snapshot(folder: str) -> "Snapshot | None":
    """BLOCKING (one bounded ``git status`` through ``branches._g``, then a
    stat of each changed path): the folder's :class:`Snapshot`, :data:`NOT_GIT`
    for a folder that is not a git repository, None when git could not say
    (it is asked again later). Never raises."""
    folder = str(folder or "").strip()
    if not folder or folder.replace("/", "\\").startswith("\\\\") or not os.path.isdir(folder):
        return NOT_GIT
    try:
        from ..harness.branches import _g

        got = _g(["status", "--porcelain=v2", "-z", "--branch", "--untracked-files=all"], folder,
                 reads=True, timeout=GIT_READ_S)
    except Exception:  # noqa: BLE001 — cannot tell: asked again later
        log.debug("a terminal's folder could not be read", exc_info=True)
        return None
    if getattr(got, "timed_out", False):
        return None
    if getattr(got, "code", 1) != 0:
        err = str(getattr(got, "err", "") or "").lower()
        return NOT_GIT if "not a git repository" in err else None
    head, entries = parse_status(str(getattr(got, "out", "") or ""))
    entries = sorted(entries)[:MAX_PATHS]
    h = hashlib.sha256(head.encode("utf-8", "replace"))
    added: set[str] = set()
    for code, path in entries:
        try:
            st = os.stat(os.path.join(folder, path))
            stamp = f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            stamp = "gone"
        h.update(f"\0{code}\0{path}\0{stamp}".encode("utf-8", "replace"))
        if code == "?" or code[:1] == "A":
            added.add(path)
    return Snapshot(head, h.hexdigest()[:32], frozenset(added))


# --------------------------------------------------------------------------- #
# The offer (read by GET /terminals/activity, on its threadpool)
# --------------------------------------------------------------------------- #
def _pane(pid: str, folder: str) -> _Pane:
    """The terminal's state; a changed folder starts it again. Under _LOCK."""
    p = _PANES.get(pid)
    if p is None or _key(p.folder) != _key(folder):
        if p is not None and p.run is not None:
            _stop(p.run, "gone")
        p = _PANES[pid] = _Pane(folder=folder)
    return p


def row_for(session: Any, activity: Any = None, *, background: bool = False) -> "dict[str, Any] | None":
    """The ``check`` of one terminal's activity row, or None.
    ``activity``: the session's ``activity()`` (read here when not given).
    Works out the offer (see the module) and NEVER starts a check. When
    ``background=True`` (used by ``GET /terminals/activity``), any needed git
    snapshot runs on the bounded background refresh worker so the activity poll
    returns immediately with the latest cached view. Never raises."""
    try:
        if activity is None:
            activity = session.activity()
        return _row_for(session, activity, background=background)
    except Exception:  # noqa: BLE001 — the activity row never fails on this
        log.debug("a terminal's check could not be read", exc_info=True)
        return None


def _finish_read(pid: str, p: _Pane, folder: str, need: str, seq: int, state: str, gen: int) -> None:
    snap = None
    try:
        snap = snapshot(folder)
    except Exception:  # noqa: BLE001 — never fail a background worker
        log.debug("a terminal's folder snapshot failed", exc_info=True)
    finally:
        with _LOCK:
            p.reading = False
            if _PANES.get(pid) is p and p.gen == gen:
                p.read_at = _now()
                if need == "baseline":
                    if snap is not None:
                        p.baseline, p.baseline_seq = snap, seq
                elif snap is not None and p.baseline is not None:
                    p.read_key = (seq, state)
                    moved = snap.digest != p.baseline.digest
                    if need == "offer":
                        p.offer = moved
                    if moved and _ran(p.result):
                        # The last check's line describes an older folder.
                        # (A "Not checked" line describes none: it stays
                        # beside the offer.)
                        p.result = None


def _row_for(session: Any, activity: Any, *, background: bool = False) -> "dict[str, Any] | None":
    pid = str(getattr(session, "id", "") or "")
    folder = str(getattr(session, "cwd", "") or "")
    if not pid:
        return None
    seq = int(getattr(session, "output_seq", 0) or 0)
    state = str(getattr(getattr(activity, "state", None), "value", "") or "")
    cli = getattr(activity, "cli", None)
    alive = bool(getattr(session, "alive", False))
    quiet = bool(cli) and alive and state in QUIET
    need = ""
    gen = 0
    with _LOCK:
        p = _pane(pid, folder)
        if not quiet:
            # Working, blocked, unknown, a plain shell: nothing is offered.
            p.offer = False
        if alive and p.run is None and not p.reading and _now() - p.read_at >= READ_EVERY_S:
            if p.baseline is None:
                if cli:
                    need = "baseline"
            elif p.baseline is not NOT_GIT and seq > p.baseline_seq and (seq, state) != p.read_key:
                if quiet:
                    need = "offer"
                elif _ran(p.result):
                    # Review round 3: the tool works again (or waits for an
                    # answer, or cannot be told, or the terminal is a plain
                    # shell) while a check's line stands: the folder is read
                    # too, so a change takes the line away now. Nothing is
                    # offered until the tool is quiet.
                    need = "stale"
        if need:
            p.reading = True
            gen = p.gen
    if need:
        if background:
            try:
                fut = _REFRESH_POOL.submit(_finish_read, pid, p, folder, need, seq, state, gen)
            except RuntimeError:  # pool shutting down
                with _LOCK:
                    p.reading = False
            else:
                with _LOCK:
                    _INFLIGHT.add(fut)
                fut.add_done_callback(_drop_inflight)
        else:
            _finish_read(pid, p, folder, need, seq, state, gen)
    with _LOCK:
        p = _PANES.get(pid)
        return _view(p, quiet) if p is not None else None


def _drop_inflight(fut: "concurrent.futures.Future[None]") -> None:
    with _LOCK:
        _INFLIGHT.discard(fut)


def has_pending() -> bool:
    """True while any background folder refresh is still running."""
    with _LOCK:
        return bool(_INFLIGHT)


def wait_pending(timeout: float = 10.0) -> None:
    """Wait for any in-flight background folder refreshes to settle (test seam)."""
    with _LOCK:
        pending = list(_INFLIGHT)
    if pending:
        concurrent.futures.wait(pending, timeout=timeout)


def _view(p: _Pane, quiet: bool) -> "dict[str, Any] | None":
    """What the side line shows. Under _LOCK."""
    from ..hosted import proof as PROOF

    out: dict[str, Any] = {}
    if p.run is not None:
        command = PROOF.shown_command(getattr(p.run, "command", ""))
        out = {"state": "checking", "command": command, "line": CHECKING_WORDS.format(command=command)}
    elif p.ask:
        command = PROOF.shown_command(p.ask)
        out = {"state": "ask", "command": command, "line": ASK_WORDS.format(command=command),
               "detail": ASK_DETAIL}
    elif p.result is not None:
        rec = p.result
        out = {"state": "done", "tests": rec.get("tests"), "why": rec.get("why"), "line": rec.get("line"),
               "at": rec.get("at"), "id": rec.get("for_turn"), "ran": rec.get("ran"),
               "passed": rec.get("passed"), "failed": rec.get("failed"),
               "new_files": list(rec.get("new_files") or [])}
    if quiet and p.offer and p.run is None and not p.ask:
        out["offer"] = True
    return out or None


def state_of(pid: str) -> "dict[str, Any] | None":
    """The terminal's side line as it stands (no git read, no offer worked
    out): for chat. Never raises."""
    with _LOCK:
        p = _PANES.get(str(pid or ""))
        if p is None:
            return None
        view = _view(p, True)
    return view


def for_chat(pid: str) -> "dict[str, Any] | None":
    """BLOCKING (at most one bounded git read): the terminal's side line for
    chat, with ``changed_since`` True when its line is of a check whose tests
    ran and the folder differs from the folder that check covered. Chat never
    gives a line as the folder's state now without this look. Never raises."""
    try:
        with _LOCK:
            p = _PANES.get(str(pid or ""))
            if p is None:
                return None
            view = _view(p, True)
            base, folder = p.baseline, p.folder
            look = bool(view) and view.get("state") == "done" and _ran(p.result)
        if look and base is not None and base is not NOT_GIT:
            snap = snapshot(folder)
            if snap is not None and snap is not NOT_GIT and snap.digest != base.digest:
                view["changed_since"] = True
        return view
    except Exception:  # noqa: BLE001 — chat says what the record holds
        log.debug("a terminal's check could not be read for chat", exc_info=True)
        return state_of(pid)


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #
def line_for(record: dict[str, Any]) -> str:
    """The side line's words for a finished record: 22-a's line, with the
    terminal's own words where 22-a's name a session."""
    from ..hosted import proof as PROOF

    why = str(record.get("why") or "")
    if record.get("tests") == PROOF.TESTS_NOT_RUN and why in WORDS:
        return f"{PROOF.NOT_CHECKED} {WORDS[why]}"
    return PROOF.line_for(record)


def _record(check_id: str, tests: str, why: str, **extra: Any) -> dict[str, Any]:
    from ..hosted import proof as PROOF

    rec = PROOF._record(check_id, tests, why, **extra)  # noqa: SLF001 — the one record shape
    rec["line"] = line_for(rec)
    return rec


# --------------------------------------------------------------------------- #
# The press
# --------------------------------------------------------------------------- #
class Refused(Exception):
    """A press that cannot be done, with its sentence (a 409)."""

    def __init__(self, sentence: str) -> None:
        super().__init__(sentence)
        self.sentence = sentence


def _emergency(platform: Any) -> bool:
    from ..hosted.check_again import _emergency_stop

    return bool(_emergency_stop(platform))


def _stop(run: Any, why: str) -> None:
    from ..hosted import proof as PROOF

    PROOF._stop_run(run, why)  # noqa: SLF001 — the one way a check's tree is ended


async def press(platform: Any, session: Any, command: "str | None" = None) -> "dict[str, Any] | None":
    """Check this folder (see the module). ``command``: the command the side
    line SHOWED, sent by its Run (None for the header's press). Returns the
    side line. Raises :class:`Refused` for a Run whose command is no longer
    the folder's. Starts at most one check per terminal."""
    from ..hosted import proof as PROOF

    pid = str(session.id)
    folder = str(getattr(session, "cwd", "") or "")
    with _LOCK:
        p = _pane(pid, folder)
        if p.run is not None:
            return _view(p, False)
    engine = getattr(platform, "engine", None)
    plan = await asyncio.to_thread(PROOF.decide, engine, folder)
    state = plan.get("state")
    if state == "off" and plan.get("why") == PROOF.WHY_FOLDER_FILE:
        return _finish_now(pid, folder, PROOF.TESTS_OFF, PROOF.WHY_FOLDER_FILE)
    timeout_s = float(plan.get("timeout_s") or PROOF.TIMEOUT_S)
    kept = str(plan.get("command") or "") if state == "run" else ""
    proposed = ""
    if not kept:
        if state == "ask":
            proposed = str(plan.get("command") or "")
        elif state == "off":
            # The user turned off tests after REPLIES in this folder; a press
            # is a request of its own, so the folder's command is shown first.
            proposed = await asyncio.to_thread(PROOF.proposal, folder)
        if not proposed:
            if command:
                raise Refused(COMMAND_CHANGED)
            return _finish_now(pid, folder, PROOF.TESTS_NOT_RUN, PROOF.WHY_NO_COMMAND)
    if command is not None and command != (kept or proposed):
        raise Refused(COMMAND_CHANGED)
    if proposed and PROOF.why_not_shown_exactly(proposed):
        raise Refused(PROOF.why_not_shown_exactly(proposed))
    if _emergency(platform):
        return _finish_now(pid, folder, PROOF.TESTS_NOT_RUN, PROOF.WHY_EMERGENCY)
    seq = int(getattr(session, "output_seq", 0) or 0)
    with _LOCK:
        p = _pane(pid, folder)
        if p.run is not None:
            return _view(p, False)
        if proposed and command is None and (_key(folder), proposed) not in p.yes:
            # Never run before the yes: the side line shows the command.
            p.ask = proposed
            p.result = None
            return _view(p, False)
        if proposed:
            p.yes.add((_key(folder), proposed))
        run = PROOF._Running(sid=f"terminal:{pid}", folder=folder)  # noqa: SLF001
        run.command = kept or proposed  # type: ignore[attr-defined]
        p.ask, p.offer, p.result = "", False, None
        p.gen += 1
        p.runs += 1
        p.run = run
        check_id = f"terminal-check-{p.runs}"
        base = p.baseline
        task = asyncio.ensure_future(
            _drive(platform, session, p, run, folder, kept or proposed, timeout_s, check_id, base, seq))
        run.task = task  # type: ignore[attr-defined]
        return _view(p, False)


def _finish_now(pid: str, folder: str, tests: str, why: str) -> "dict[str, Any] | None":
    """A press that runs nothing: its line, at once."""
    from ..hosted import proof as PROOF

    with _LOCK:
        p = _pane(pid, folder)
        if p.run is not None:
            return _view(p, False)
        p.runs += 1
        p.ask, p.offer = "", False
        p.result = _record(f"terminal-check-{p.runs}", tests, why)
        if tests == PROOF.TESTS_NOT_RUN:
            # Review round 4: Emergency stop already on at the press, or no
            # test command: the tests did not run, so (as in _drive's not-run
            # end) the baseline stays and the next quiet read offers the
            # press again, with nothing printed meanwhile. A folder whose own
            # finish.toml turns checks off (TESTS_OFF) is not re-offered until
            # the terminal prints again: a press there can only say so again.
            p.read_key = None
        return _view(p, False)


async def _drive(platform: Any, session: Any, p: _Pane, run: Any, folder: str, command: str, timeout_s: float,
                 check_id: str, base: "Snapshot | None", seq: int) -> None:
    from ..hosted import proof as PROOF

    pid = str(session.id)
    rec: "dict[str, Any] | None" = None
    snap: "Snapshot | None" = None
    after: "Snapshot | None" = None
    try:
        snap = await asyncio.to_thread(snapshot, folder)
        new_files: list[str] = []
        if snap is not None and snap is not NOT_GIT and base is not None and base is not NOT_GIT:
            new_files = sorted(snap.added - base.added)
        files = {"new_files": new_files, "new_source": "git" if new_files else ""}
        if _emergency(platform) and not run.why:
            _stop(run, PROOF.WHY_EMERGENCY)

        def hold(proc: Any) -> None:
            run.proc = proc

        if run.stop.is_set():
            res = PROOF.RunResult(stopped=True)
        else:
            res = await asyncio.to_thread(PROOF.run_checks, folder, command, f"terminal:{pid}", timeout_s,
                                          stop=run.stop, on_proc=hold)
        proof = await asyncio.to_thread(PROOF.from_run, check_id, command, res, why_stopped=run.why,
                                        timeout_s=timeout_s, **files)
        rec = dict(proof.record)
        rec["line"] = line_for(rec)
        # The folder as the check LEFT it, for the next baseline (see below).
        after = await asyncio.to_thread(snapshot, folder)
    except asyncio.CancelledError:
        _stop(run, PROOF.WHY_CLOSING)
        rec = _record(check_id, PROOF.TESTS_NOT_RUN, PROOF.WHY_CLOSING, command=command)
        raise
    except Exception:  # noqa: BLE001 — a check is said, never raised
        log.warning("a terminal's folder check failed", exc_info=True)
        rec = _record(check_id, PROOF.TESTS_NOT_RUN, PROOF.WHY_START, command=command)
    finally:
        with _LOCK:
            if p.run is run:
                p.run = None
                p.result = rec
                p.offer = False
                p.read_key = None
                # Review round 3: a check whose tests did NOT run (Stop,
                # Emergency stop, a command that could not start, the time
                # limit, Iron Jarvis closing) checked nothing, so the changes
                # it was pressed for are still changes: the old baseline
                # stays and the next quiet read offers the press again.
                # When the tests ran, the next baseline: when the terminal
                # printed NOTHING while the check ran, the folder as the
                # check LEFT it: what the
                # test command itself wrote there (a snapshot file, a coverage
                # folder, a cache git does not ignore) is not a change by the
                # coding tool, so it never takes the line away. When the
                # terminal DID print (the tool may have changed the folder
                # meanwhile), the folder as it was when the check BEGAN, so a
                # change the check never covered offers the press again and
                # the line goes (never more than was proved). Read under the
                # lock, after the last git read.
                printed = int(getattr(session, "output_seq", 0) or 0) != seq
                base_now = snap if printed or after is None else after
                if base_now is not None and _ran(rec):
                    p.baseline, p.baseline_seq = base_now, seq


# --------------------------------------------------------------------------- #
# The side line's other presses, and the stops
# --------------------------------------------------------------------------- #
def dismiss(pid: str) -> "dict[str, Any] | None":
    """Not now (the question) / × (a finished line): the side line goes. A
    running check is not touched (its Stop does that)."""
    with _LOCK:
        p = _PANES.get(str(pid or ""))
        if p is None:
            return None
        if p.run is None:
            p.ask = ""
            p.result = None
        return _view(p, False)


def stop(pid: str, why: str = "stopped") -> bool:
    """The side line's Stop: the running check's tree is killed now. True
    when one ran."""
    with _LOCK:
        p = _PANES.get(str(pid or ""))
        run = p.run if p is not None else None
    if run is None:
        return False
    _stop(run, why)
    return True


def forget(pid: str) -> None:
    """The terminal closed (``TerminalManager.kill``): its check stops and its
    state goes. Never raises."""
    with contextlib.suppress(Exception):
        with _LOCK:
            p = _PANES.pop(str(pid or ""), None)
        if p is not None and p.run is not None:
            _stop(p.run, "gone")


def stop_all(why: str = "emergency") -> list[str]:
    """Emergency stop's part (and Iron Jarvis closing): every running check of
    a terminal is stopped; ``terminal_check:<id>`` for each. Never raises."""
    out: list[str] = []
    with _LOCK:
        runs = [(pid, p.run) for pid, p in _PANES.items() if p.run is not None]
    for pid, run in runs:
        try:
            _stop(run, why)
            out.append(f"terminal_check:{pid}")
        except Exception:  # noqa: BLE001
            log.warning("could not stop a terminal's check", exc_info=True)
    return out


def prune(is_open: Any) -> None:
    """Forget every terminal that is no longer open (a backstop to
    :func:`forget`). ``is_open(pid)`` is asked AT PRUNE TIME, one terminal at
    a time (never a list taken earlier: a terminal opened and pressed while a
    slow activity read ran is open and keeps its check). A terminal whose
    state cannot be told is kept. Never raises."""
    with _LOCK:
        pids = list(_PANES)
    for pid in pids:
        try:
            gone = not is_open(pid)
        except Exception:  # noqa: BLE001 — cannot tell: kept (forget() still runs on close)
            continue
        if gone:
            forget(pid)


def reset() -> None:
    """Test seam: forget every terminal (running checks are stopped)."""
    stop_all("gone")
    with _LOCK:
        _PANES.clear()
    wait_pending(timeout=2.0)


__all__ = [
    "ASK_WORDS", "CHECKING_WORDS", "NOT_GIT", "QUIET", "READ_EVERY_S", "Refused", "Snapshot", "dismiss",
    "for_chat", "forget", "has_pending", "line_for", "parse_status", "press", "prune", "row_for", "snapshot",
    "state_of", "stop", "stop_all", "wait_pending",
]
