"""Before and after pictures for every coding tool, the night and the sealed
room (R5.18, phase 27-c of ``docs/next-leaps/07-coding-github-evidence-
scoreboard-sealed-room.md``, idea 27 "Show me it works").

27-a (``harness/evidence``) takes the pictures under a Chat › Code reply,
from the session's Browser. This module brings the SAME pictures — the same
store, the same words, the same rules — to the other places coding happens:

BUILD › CODE (the user's own Claude Code, Codex, Pi, OpenCode, Grok or
Antigravity, ``hosted/service``). Such a session has no Browser of its own, so
the page is the folder's PAGE (``folder_defaults.VIEW_PAGE``: its address on
this PC, said once in chat). Iron Jarvis takes its own pictures around the
tool's reply:

* BEFORE — started as the message begins (:func:`begin`, once its ``user``
  is on the record) and KEPT right before the tool hears it (:func:`hold`):
  a tool's own file writes cannot be held, so its message is, at most
  ``evidence.BEFORE_WAIT_S``. A slow one is ended, never kept (the tool could
  change the page meanwhile), and the record says why.
* AFTER — once the reply has ended, beside the check before "done" (22-a's
  seam in ``service._end_turn``): :func:`after_turn`. The session's NEXT
  message waits for it (its :func:`hold`, at most ``AFTER_WAIT_S`` and a
  little), so the next reply can never change the page before it is taken.

Same rules as 27-a (decision D-27.1): pictures by themselves only when the
message asks ("show me it works") or the setting ``reply_pictures`` is on, and
only for a message of the user's; only a COMPLETED reply that changed a
screen file (git's own record of the message's changes, else the tool's own
file steps) is marked or pictured; any other one keeps nothing (a before taken
for it is removed). A reply that did not ask is only MARKED, and Show me under
the newest one takes the after picture then (``routes/build_app_evidence``).
A folder that names no page gets nothing (said nowhere: calm). Never under
Emergency stop. The record is ONE ``pictures`` event in the session's log
(:data:`EVENT`, ``for_turn`` names its reply; a newer one for the same reply
replaces it on screen). The pictures are kept with the session's other
pictures (``reply-evidence/<session>``, newest 40 replies, D-27.2) and go to
the trash with it.

THE NIGHT (:func:`after_night_task`, called by ``routes/night.settle_running``
BEFORE the task's programs end — a sealed room goes with them). A night task
whose work changed a screen file gets its AFTER picture when its folder names
its page: the page's own command starts it from the TASK'S copy of the folder
through ``core/procs`` (its own job, the background lane), Iron Jarvis waits —
bounded — until a program IT started listens on the page's port, takes the
picture itself and stops what it started (the whole tree). The task's model
never gets a page tool for this. A page the task's own programs already serve
on that port is pictured as it is; anything else answering there is NEVER
pictured (the main folder's own dev server, another program: not the task's
work). The picture lands on the task's reply line (Chat › Code shows it) and
on its morning row; a missing one says why.

SEALED NIGHT TASKS. The page starts INSIDE the task's sealed room (the room's
own program line, ``sandbox/room.Room.program_argv``) and the picture comes
only through the room's page door (``sandbox/room_door.Door``) — nothing is
ever started on this PC for it. With no room: "No picture: the page was not
started outside the sealed room."

Nothing here is drawn or reused; nothing blocks the event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from ..core.logging import get_logger
from . import evidence as E

log = get_logger(__name__)

#: The session log's event for a Build › Code reply's pictures (``for_turn``
#: names the reply, ``evidence`` is 27-a's record).
EVENT = "pictures"

#: The page started for a night picture must listen within this long.
PAGE_START_S = 60.0
#: How often the start is looked at again meanwhile.
LOOK_S = 0.25
#: How long a stopped page's tree is waited for after the kill.
STOP_WAIT_S = 5.0
#: The clock and the pause of the start's wait (tests move the clock).
CLOCK: Callable[[], float] = time.monotonic
PAUSE = asyncio.sleep

# ---- the words (VOCABULARY.md: "before and after pictures", "the folder's page") ----
EMERGENCY_AFTER_WORDS = "No after picture: Emergency stop is on."
EMERGENCY_BEFORE_WORDS = "No before picture: Emergency stop is on."
EMERGENCY_PICTURES_WORDS = "No pictures: Emergency stop is on."
NEW_MESSAGE_AFTER_WORDS = "No after picture: a new message reached the tool before it was taken."
EMERGENCY_WORDS = "No picture: Emergency stop is on, so the page was not started."
STOPPED_WORDS = "No picture: the task was stopped, so its page was not started."
#: The row's own words (R5.18's calm note).
SEALED_NO_ROOM_WORDS = "No picture: the page was not started outside the sealed room."
NO_PAGE_NAMED_WORDS = (
    "No picture: this folder has no page named. Tell Iron Jarvis its address and how to start it "
    "(\"this folder's page is http://localhost:5173, started with npm run dev\")."
)
NO_START_WORDS = "No picture: the page was not answering, and this folder names no command that starts it."
PORT_TAKEN_WORDS = (
    "No picture: another program already answers at {where}, so the task's page was not started there."
)
NOT_STARTED_WORDS = "No picture: the page did not start within {s} seconds."
ENDED_WORDS = "No picture: the page's command ended before the page answered."
NO_DOOR_WORDS = "No picture: the sealed room's page door could not open."
NOT_KEPT_WORDS = "No picture: it was taken but could not be kept on this PC."
#: Show me (Build › Code) refused in words.
SHOW_ME_NO_PAGE = (
    "This folder has no page named, so there is nothing to take a picture of. Tell Iron Jarvis its address "
    "first (\"this folder's page is http://localhost:5173\")."
)
SHOW_ME_EMERGENCY = "Emergency stop is on, so no picture is taken."


def _emergency(platform: Any) -> bool:
    """Emergency stop, read live (cannot tell = on: nothing starts)."""
    try:
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(getattr(platform, "config", None)))
    except Exception:  # noqa: BLE001
        return True


def page_port(address: str) -> int:
    """The port a page address names (80 / 443 when it names none); 0 for
    one that is not an address."""
    try:
        parts = urlsplit(str(address or ""))
        if parts.scheme not in ("http", "https"):
            return 0
        return int(parts.port or (443 if parts.scheme == "https" else 80))
    except (TypeError, ValueError):
        return 0


def door_address(address: str, host_port: int) -> str:
    """``address`` through the room's page door: the same path and query on
    ``127.0.0.1:<the door's port on this PC>``. Pure."""
    parts = urlsplit(str(address or ""))
    return urlunsplit(("http", f"127.0.0.1:{int(host_port)}", parts.path or "/", parts.query, ""))


def _picked(row: Any) -> str:
    """The folder the user picked for a Build › Code session (22-b: a session
    on its own branch keeps its answers under the picked folder)."""
    folder = str(getattr(row, "folder", "") or "")
    try:
        from ..hosted.session_git import checkout_of

        return checkout_of(row) or folder
    except Exception:  # noqa: BLE001
        return folder


def page_of(engine: Any, folder: str) -> "dict[str, str] | None":
    """The folder's page (``folder_defaults.read_page``), or None. BLOCKING;
    never raises."""
    if not folder:
        return None
    try:
        from . import folder_defaults as FD

        return FD.read_page(engine, folder)
    except Exception:  # noqa: BLE001
        return None


def branched_event(ev: dict[str, Any]) -> dict[str, Any]:
    """A ``pictures`` event as a BRANCHED session's log holds it: the
    pictures stay in the folder of the session they were taken in (27-a's
    ``copied_lines``), so the copy keeps the mark and says where they are.
    Pure."""
    out = {k: v for k, v in ev.items() if k != "seq"}
    rec = E.saved_record(ev.get("evidence"))
    if rec is not None and rec.get("items"):
        out["evidence"] = {"kind": E.KIND, "screen": True, "items": [], "note": E.BRANCHED_WORDS}
    return out


# --------------------------------------------------------------------------- #
# Build › Code: the pictures around a tool's reply
# --------------------------------------------------------------------------- #


@dataclass
class _Turn:
    """One Build › Code message's pictures (held from its start to its end)."""

    sid: str
    turn_id: str
    address: str
    take: bool
    why: str
    early: "asyncio.Task[Any] | None" = None
    before: "dict[str, Any] | None" = None
    before_note: str = ""
    held: bool = False
    #: The next message stopped waiting for this reply's after picture (the
    #: tool may change the page now): a late after is not kept.
    released: bool = False


#: session id -> the message whose pictures are being taken now.
_TURNS: dict[str, _Turn] = {}
#: session id -> (the after picture being taken, its message's state).
_AFTER: dict[str, "tuple[asyncio.Task[Any], _Turn]"] = {}


def picturing(sid: str) -> bool:
    """Is a reply's after picture being taken for this session now? (The
    screen reads the session again meanwhile, ``buildApp.backgroundRereadMs``.)"""
    got = _AFTER.get(str(sid or ""))
    return got is not None and not got[0].done()


async def begin(svc: Any, live: Any, row: Any, turn: Any, text: str, *, carry: "dict[str, Any] | None") -> None:
    """``service._drive``'s hook as a message starts (its ``user`` is on the
    record; the tool has not heard it): decide this message's pictures, and
    start the before picture now (the tool's start runs meanwhile). Never
    raises (a Stop still cancels)."""
    sid = str(getattr(live, "sid", "") or "")
    try:
        old = _TURNS.pop(sid, None)
        if old is not None and old.early is not None and not old.early.done():
            old.early.cancel()
        page = await asyncio.to_thread(page_of, svc.engine, _picked(row))
        address = str((page or {}).get("address") or "")
        if not address:
            return  # a folder that names no page: nothing, said nowhere
        setting = getattr(getattr(svc.platform, "config", None), "reply_pictures", None)
        carried = bool(carry) and str((carry or {}).get("why") or "") in ("restart", "reset", "move")
        why = E.no_before_words(setting, text, address, by_person=not carry, carried=carried)
        st = _Turn(sid, str(turn.id), address, take=not why, why=why)
        _TURNS[sid] = st
        if st.take and not _emergency(svc.platform):
            st.early = asyncio.get_running_loop().create_task(
                E._early_take(address), name=f"build-app-before-picture-{st.turn_id}",  # noqa: SLF001
            )
            st.early.add_done_callback(E._retrieved)  # noqa: SLF001
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — pictures never fail a message
        log.warning("a Build › Code message's pictures could not be prepared", exc_info=True)


async def hold(svc: Any, live: Any, turn: Any) -> None:
    """``service._drive``'s hook right BEFORE the tool hears the message:
    (1) the previous reply's after picture, if it is still being taken,
    finishes first (at most ``AFTER_WAIT_S`` and a little: the page it shows
    is the one that reply left); (2) this message's before picture is KEPT
    (at most ``BEFORE_WAIT_S``; a slow one is ended, never kept). Never
    raises (a Stop still cancels)."""
    sid = str(getattr(live, "sid", "") or "")
    prior = _AFTER.get(sid)
    if prior is not None and not prior[0].done():
        try:
            await asyncio.wait_for(asyncio.shield(prior[0]), E.AFTER_WAIT_S + 5)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                prior[1].released = True
                raise
        except Exception:  # noqa: BLE001 — a slow after never holds a message longer
            pass
        if not prior[0].done():
            prior[1].released = True
    st = _TURNS.get(sid)
    if st is None or st.turn_id != str(getattr(turn, "id", "")) or st.held or not st.take:
        return
    st.held = True
    if st.early is None or _emergency(svc.platform):
        # Emergency stop (on as the message began, or pressed since): the
        # before is never kept, nor taken again.
        if st.early is not None and not st.early.done():
            st.early.cancel()
        st.before_note = EMERGENCY_BEFORE_WORDS
        return
    try:
        early = st.early
        if early.done() and (early.cancelled() or early.exception() is not None):
            # It failed as the message began (a page not up yet): once more,
            # within the same hold.
            got = await asyncio.wait_for(E._take(st.address, limit_s=E.BEFORE_WAIT_S), E.BEFORE_WAIT_S)  # noqa: SLF001
        else:
            got = await asyncio.wait_for(early, E.BEFORE_WAIT_S)
        png, blocked, at = got
        st.before = await asyncio.to_thread(
            E._save, svc.home, sid, st.turn_id, "before", png, st.address, blocked, at=at,  # noqa: SLF001
        )
    except (TimeoutError, asyncio.TimeoutError):
        st.before_note = E.BEFORE_SLOW_WORDS
    except E.PictureProblem as exc:
        st.before_note = f"No before picture: {E._plain(str(exc))}"  # noqa: SLF001
    except asyncio.CancelledError:
        me = asyncio.current_task()
        if me is not None and me.cancelling():
            raise
        st.before_note = "No before picture: it was stopped."
    except Exception:  # noqa: BLE001 — said, never a made-up picture
        log.warning("a Build › Code reply's before picture failed", exc_info=True)
        st.before_note = "No before picture: it could not be taken."


def after_turn(svc: Any, live: Any, turn: Any, done: "dict[str, Any] | None") -> None:
    """``service._end_turn``'s hook, right after the reply's ``done`` (beside
    the check before "done"): the reply's pictures are finished in a task —
    the next message of the session waits for it (:func:`hold`). Never
    raises."""
    try:
        sid = str(getattr(live, "sid", "") or "")
        st = _TURNS.get(sid)
        if st is None or st.turn_id != str(getattr(turn, "id", "")):
            return
        _TURNS.pop(sid, None)
        if st.early is not None and not st.early.done():
            st.early.cancel()
        task = asyncio.get_running_loop().create_task(
            _after(svc, live, turn, dict(done or {}), st), name=f"build-app-after-picture-{st.turn_id}",
        )
        _AFTER[sid] = (task, st)

        def _gone(t: "asyncio.Task[Any]", sid: str = sid) -> None:
            got = _AFTER.get(sid)
            if got is not None and got[0] is t:
                _AFTER.pop(sid, None)
            if not t.cancelled():
                t.exception()

        task.add_done_callback(_gone)
    except Exception:  # noqa: BLE001 — pictures never break a reply's end
        log.warning("a Build › Code reply's pictures could not be finished", exc_info=True)


def forget(sid: str) -> None:
    """A deleted session: the pictures being taken for it stop (its message's
    before and its reply's after), so none is kept once its pictures have
    gone to the trash. Never raises."""
    sid = str(sid or "")
    st = _TURNS.pop(sid, None)
    if st is not None and st.early is not None and not st.early.done():
        st.early.cancel()
    got = _AFTER.pop(sid, None)
    if got is not None and not got[0].done():
        got[1].released = True
        got[0].cancel()


async def _drop(home: Any, st: _Turn) -> None:
    if st.before is not None:
        await asyncio.to_thread(E._drop_before, home, st.sid, st.turn_id)  # noqa: SLF001


def screen_changes(home: Any, sid: str, row: Any, log_events: list[dict[str, Any]], turn_id: str,
                   turn_events: list[dict[str, Any]]) -> list[str]:
    """BLOCKING: the screen files ONE message changed — git's own record of
    the message's changes (``panes.changes_view(scope="turn")``) when the
    folder's state at its start is known, else the tool's own finished file
    steps of that message (22-a's reading). Never raises ([] = none)."""
    from ..hosted import panes as PN
    from ..hosted import words as W

    folder = str(getattr(row, "folder", "") or "")
    tool = W.label(str(getattr(row, "harness", "") or ""))
    rows: list[dict[str, Any]] = []
    try:
        view = PN.changes_view(row, log_events, tool, scope=PN.SCOPE_TURN, turn=turn_id, home=home, sid=sid,
                               running=False)
        if view.get("source") == "git" and view.get("scope") == PN.SCOPE_TURN \
                and view.get("turn_how") in ("start", "seen", "first"):
            rows = list(view.get("changes") or [])
        else:
            rows = list(PN.tool_changes(turn_events, folder).get("changes") or [])
    except Exception:  # noqa: BLE001
        try:
            rows = list(PN.tool_changes(turn_events, folder).get("changes") or [])
        except Exception:  # noqa: BLE001
            rows = []
    out: list[str] = []
    for c in rows:
        name = str(c.get("rel") or c.get("path") or c.get("name") or "")
        if E.screen_file(name) and name not in out:
            out.append(name)
    return out[:20]


async def _after(svc: Any, live: Any, turn: Any, done: dict[str, Any], st: _Turn) -> None:
    home = svc.home
    sid, turn_id = st.sid, st.turn_id
    try:
        if str(done.get("stop") or "") != "completed" or getattr(turn, "account_limit", False):
            await _drop(home, st)  # only a COMPLETED reply is pictured
            return
        from ..hosted import store

        row = await asyncio.to_thread(store.get, svc.engine, sid)
        if row is None:
            return
        log_events, _total, _dropped = await asyncio.to_thread(live.log.read, 2000)
        screens = await asyncio.to_thread(screen_changes, home, sid, row, log_events, turn_id,
                                          list(getattr(turn, "events", []) or []))
        if not screens:
            await _drop(home, st)  # no screen file changed: no mark, no before
            return
        if not st.take:
            mark: dict[str, Any] = {"kind": E.KIND, "screen": True, "items": [], "note": ""}
            if st.why:
                mark["beforeNote"] = st.why
            _write(svc, live, turn_id, mark)
            return
        items = [st.before] if st.before else []
        after_note = ""
        before_note = st.before_note
        if _emergency(svc.platform):
            if before_note == EMERGENCY_BEFORE_WORDS:
                before_note, after_note = "", EMERGENCY_PICTURES_WORDS  # one sentence for both
            else:
                after_note = EMERGENCY_AFTER_WORDS
        else:
            try:
                png, blocked, at = await asyncio.wait_for(
                    E._take(st.address, limit_s=E.AFTER_WAIT_S), E.AFTER_WAIT_S)  # noqa: SLF001
                if st.released:
                    after_note = NEW_MESSAGE_AFTER_WORDS
                else:
                    items.append(await asyncio.to_thread(
                        E._save, home, sid, turn_id, "after", png, st.address, blocked, at=at,  # noqa: SLF001
                    ))
            except (TimeoutError, asyncio.TimeoutError):
                after_note = "No after picture: the page did not answer in time."
            except E.PictureProblem as exc:
                after_note = f"No after picture: {E._plain(str(exc))}"  # noqa: SLF001
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("a Build › Code reply's after picture failed", exc_info=True)
                after_note = "No after picture: it could not be taken."
        rec = E._record(items, before_note=before_note, folder=E.reply_folder(home, sid, turn_id),  # noqa: SLF001
                        after_note=after_note)
        if items:
            await asyncio.to_thread(E._write_note, home, sid, turn_id, rec["note"])  # noqa: SLF001
        _write(svc, live, turn_id, rec)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — the reply stands; the pictures are only missing
        log.warning("a Build › Code reply's pictures could not be recorded", exc_info=True)


def _write(svc: Any, live: Any, turn_id: str, rec: dict[str, Any]) -> None:
    """The record goes into the session's LOG only (never into a reply that
    runs now: it belongs to the reply it names)."""
    from ..hosted.events import make

    if svc.live.get(live.sid) is not live:
        return
    live.log.append(make(EVENT, for_turn=turn_id, evidence=rec))


def write_record(svc: Any, sid: str, turn_id: str, rec: dict[str, Any]) -> bool:
    """A Show me press's record for reply ``turn_id`` (the newest record of a
    reply is the one shown). False when the session is not open."""
    live = svc.live.get(sid)
    if live is None:
        return False
    _write(svc, live, turn_id, rec)
    return True


def records_of(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``{turn: its NEWEST pictures record}`` from a session's log. Pure."""
    out: dict[str, dict[str, Any]] = {}
    for ev in events:
        if ev.get("type") == EVENT and isinstance(ev.get("for_turn"), str):
            rec = E.saved_record(ev.get("evidence"))
            if rec is not None:
                out[ev["for_turn"]] = rec
    return out


# --------------------------------------------------------------------------- #
# the night: the settle step pictures the folder's page
# --------------------------------------------------------------------------- #


def night_screens(worktree: str, base_commit: str) -> list[str]:
    """BLOCKING: the screen files a night task's copy of the folder changed
    since its base (changed and new files, git's own record, through the
    guarded git of ``night_room``). Never raises ([] = none, or unreadable)."""
    import os

    if not worktree or not base_commit or not os.path.isdir(worktree):
        return []
    try:
        from ..sandbox.room import git_link_problem
        from .night_room import _git

        if git_link_problem(worktree):
            return []
        names: list[str] = []
        for args in (["-c", "core.quotepath=off", "diff", "--name-only", base_commit],
                     ["-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard"]):
            got = _git(args, worktree, 60.0)
            if got.ok:
                names += [ln.strip().replace("\\", "/") for ln in got.out.splitlines() if ln.strip()]
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for n in names:
        if E.screen_file(n) and n not in out:
            out.append(n)
    return out[:20]


def _answers(port: int) -> bool:
    """BLOCKING: does anything answer at this PC's ``port`` (IPv4 or IPv6
    loopback)? One short connect each."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket_conn(host, port):
                return True
        except OSError:
            continue
    return False


@contextlib.contextmanager
def socket_conn(host: str, port: int) -> Any:
    import socket

    s = socket.create_connection((host, int(port)), timeout=1.0)
    try:
        yield s
    finally:
        s.close()


def _port_state(port: int, session_id: str) -> str:
    """BLOCKING: ``"task"`` — the task's own programs listen on it (read from
    the operating system, ``process.listening_ports``); ``"other"`` —
    something else answers there; ``"free"``."""
    try:
        from .process import listening_ports

        if session_id and port in listening_ports([session_id]):
            return "task"
    except Exception:  # noqa: BLE001
        pass
    return "other" if _answers(port) else "free"


def _tree_pids(proc: Any) -> set[int]:
    """BLOCKING: the started page's process and everything it started."""
    from ..core import procs

    pids: set[int] = {int(proc.pid)}
    job = procs._job_of(proc)  # noqa: SLF001
    if job is not None and not job.closed:
        with contextlib.suppress(Exception):
            pids.update(int(p) for p in job.member_pids())
    with contextlib.suppress(Exception):
        import psutil

        pids.update(int(c.pid) for c in psutil.Process(int(proc.pid)).children(recursive=True))
    return pids


def _tree_listens(proc: Any, port: int) -> bool:
    """BLOCKING: does a program the page's command started listen on
    ``port``? Read from the operating system, never from its output. Where
    the system will not say whose a port is, the port answering while the
    started page runs counts (the port was free when it started)."""
    try:
        import psutil

        pids = _tree_pids(proc)
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and int(c.laddr.port) == port and c.pid in pids:
                return True
        return False
    except Exception:  # noqa: BLE001 — psutil.AccessDenied (macOS without rights)
        return proc.poll() is None and _answers(port)


def _stop(proc: Any) -> None:
    """BLOCKING: stop what the page's command started — the whole tree."""
    from ..core import procs

    with contextlib.suppress(Exception):
        if proc.stdin is not None:
            proc.stdin.close()
    with contextlib.suppress(Exception):
        procs.kill_tree(proc)
    with contextlib.suppress(Exception):
        proc.wait(timeout=STOP_WAIT_S)
    with contextlib.suppress(Exception):
        procs.release(proc)


async def _wait_until(check: Callable[[], bool], proc: Any) -> str:
    """Wait, bounded by :data:`PAGE_START_S` on :data:`CLOCK`, until
    ``check()`` (BLOCKING, run off the loop) says the page listens. "" when
    it does; else why not."""
    end = CLOCK() + PAGE_START_S
    while True:
        if await asyncio.to_thread(check):
            return ""
        if proc is not None and proc.poll() is not None:
            return ENDED_WORDS
        if CLOCK() >= end:
            return NOT_STARTED_WORDS.format(s=int(PAGE_START_S))
        await PAUSE(LOOK_S)


def _room_for(thread: str, spec: dict[str, Any], home: Any, engine: Any) -> Any:
    """BLOCKING: the night task's sealed room, running (the seam a test
    replaces). Raises ``RoomRefused`` / ``OSError`` when there is none."""
    from ..sandbox import room as R

    room = R.room_for(thread, spec, home=home, engine=engine)
    room.start()
    if not room._alive():  # noqa: SLF001 — gone since: started again once
        room.started = False
        room.start()
    return room


class _PageRoom:
    """The room as its page door sees it, with the PAGE's port alone (a
    night task's room recipe names no port)."""

    def __init__(self, room: Any, port: int) -> None:
        self.name = room.name
        self.ports = [int(port)]


async def _take(address: str, local_only: bool) -> tuple[bytes, list[str], str]:
    from ..providers import egress as _egress

    with _egress.local_only_scope(local_only is True):
        return await asyncio.wait_for(E._take(address, limit_s=E.AFTER_WAIT_S), E.AFTER_WAIT_S + 5)  # noqa: SLF001


def _why(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "No picture: the page did not answer in time."
    if isinstance(exc, E.PictureProblem):
        return f"No picture: {E._plain(str(exc))}"  # noqa: SLF001
    return "No picture: it could not be taken."


async def _sealed_shot(platform: Any, thread: str, spec: dict[str, Any], page: dict[str, str], worktree: str,
                       local_only: bool) -> "tuple[bytes, list[str], str] | str":
    """The picture of the page served IN the task's sealed room, through its
    page door; words when there is none. Nothing starts on this PC."""
    from ..core import procs
    from ..sandbox import room as R
    from ..sandbox.room_door import Door

    address, start = page["address"], str(page.get("start") or "")
    port = page_port(address)
    try:
        room = await asyncio.to_thread(_room_for, thread, spec, platform.config.home, platform.engine)
    except (R.RoomRefused, OSError):
        return SEALED_NO_ROOM_WORDS
    proc: Any = None
    token = ""
    door: Any = None
    try:
        if port not in await asyncio.to_thread(room.listening):
            if not start:
                return NO_START_WORDS
            if _emergency(platform):
                return EMERGENCY_WORDS
            token = secrets.token_hex(8)
            try:
                # BLOCKING: the line asks the engine's status.
                argv = await asyncio.to_thread(room.program_argv, start, cwd=worktree, token=token)
            except (R.RoomRefused, OSError):
                token = ""
                return SEALED_NO_ROOM_WORDS
            proc = await asyncio.to_thread(
                procs.spawn, argv, shell=False, env=R.engine_env(), background=True,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            why = await _wait_until(lambda: port in room.listening(), proc)
            if why:
                return why
        try:
            door = await asyncio.to_thread(Door, _PageRoom(room, port))
            host_port = door.ports().get(port)
        except Exception:  # noqa: BLE001
            host_port = None
        if not host_port:
            return NO_DOOR_WORDS
        try:
            return await _take(door_address(address, host_port), local_only)
        except Exception as exc:  # noqa: BLE001 — said, never a made-up picture
            if isinstance(exc, asyncio.CancelledError):
                raise
            return _why(exc)
    finally:
        if door is not None:
            await asyncio.to_thread(door.close)
        if token:
            await asyncio.to_thread(room.kill_command, token)
        if proc is not None:
            await asyncio.to_thread(_stop, proc)


async def _pc_shot(platform: Any, page: dict[str, str], worktree: str, session_id: str,
                   env: "dict[str, str] | None", local_only: bool) -> "tuple[bytes, list[str], str] | str":
    """The picture of the page started from the task's copy of the folder on
    this PC (or already served by the task's own programs); words when there
    is none."""
    from ..core import procs

    address, start = page["address"], str(page.get("start") or "")
    port = page_port(address)
    state = await asyncio.to_thread(_port_state, port, session_id)
    if state == "other":
        return PORT_TAKEN_WORDS.format(where=E.where_of(address).split("/", 1)[0])
    proc: Any = None
    try:
        if state == "free":
            if not start:
                return NO_START_WORDS
            if _emergency(platform):
                return EMERGENCY_WORDS
            if env is None:
                from ..sandbox.native import build_env

                env = await asyncio.to_thread(build_env)
            proc = await asyncio.to_thread(
                procs.spawn, start, shell=True, cwd=worktree, env=env, background=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            why = await _wait_until(lambda: _tree_listens(proc, port), proc)
            if why:
                return why
        try:
            return await _take(address, local_only)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, asyncio.CancelledError):
                raise
            return _why(exc)
    finally:
        if proc is not None:
            await asyncio.to_thread(_stop, proc)


async def night_picture(platform: Any, *, thread: str, turn_id: str, page: "dict[str, str] | None",
                        worktree: str, sealed_spec: "dict[str, Any] | None", session_id: str, local_only: bool, env: "dict[str, str] | None",
                        stopped: str = "") -> dict[str, Any]:
    """The after picture of a night task that changed a screen file:
    ``{"picture": the item the morning row shows, or None, "note": why there
    is none ("" when there is one)}``. Kept with the task's session and put
    on its reply line. Never raises (a Stop still cancels)."""
    try:
        if stopped:
            return {"picture": None, "note": stopped}
        if not page or not page.get("address"):
            return {"picture": None, "note": NO_PAGE_NAMED_WORDS}
        if _emergency(platform):
            return {"picture": None, "note": EMERGENCY_WORDS}
        if sealed_spec is not None:
            got = await _sealed_shot(platform, thread, sealed_spec, page, worktree, local_only)
        else:
            got = await _pc_shot(platform, page, worktree, session_id, env, local_only)
        if isinstance(got, str):
            return {"picture": None, "note": got}
        png, blocked, at = got
        home = platform.config.home
        try:
            item = await asyncio.to_thread(E._save, home, thread, turn_id, "after", png, page["address"],  # noqa: SLF001
                                           blocked, at=at)
        except Exception:  # noqa: BLE001
            log.warning("a night task's picture could not be kept", exc_info=True)
            return {"picture": None, "note": NOT_KEPT_WORDS}
        rec = E._record([item], before_note=E.NIGHT_WORDS, folder=E.reply_folder(home, thread, turn_id))  # noqa: SLF001
        await asyncio.to_thread(E._write_note, home, thread, turn_id, rec["note"])  # noqa: SLF001
        await asyncio.to_thread(_onto_line, platform.engine, thread, turn_id, rec)
        return {"picture": {"thread_id": thread, "turn": turn_id, "id": "after", "where": item["where"],
                            "at": item["at"], "sha": item["sha"]},
                "note": ""}
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — the morning stands; the picture is only missing
        log.warning("a night task's picture failed", exc_info=True)
        return {"picture": None, "note": "No picture: it could not be taken."}


def _onto_line(engine: Any, thread: str, turn_id: str, rec: dict[str, Any]) -> bool:
    """BLOCKING: the night picture onto the task's reply line (its steps, if
    any, stay), only while that line has no after picture yet."""
    from . import sessions as S

    row = S.get_row(engine, thread)
    line = None
    if row is not None:
        line = next((m for m in reversed(S._messages(row))  # noqa: SLF001
                     if m.get("role") == "assistant" and m.get("turnId") == turn_id), None)
    steps = (E.saved_record((line or {}).get("evidence")) or {}).get("steps")
    return S.amend_reply(engine, thread, turn_id, {"evidence": E.with_steps(rec, steps)},
                         expect=lambda stored: not E.has_after(stored.get("evidence")))


async def after_night_task(platform: Any, *, task: dict[str, Any], thread: str, line: "dict[str, Any] | None",
                           git: "dict[str, Any] | None", worktree: str, sealed_spec: "dict[str, Any] | None",
                           local_only: bool, env: "dict[str, str] | None", stopped: str) -> "dict[str, Any] | None":
    """``routes/night.settle_running``'s step for ONE ended night task,
    BEFORE its programs end: None when its work changed no screen file
    (nothing is said); else :func:`night_picture`'s answer for the morning
    facts. Never raises (a Stop still cancels)."""
    try:
        turn_id = str((line or {}).get("turnId") or "")
        base = str((git or {}).get("base_commit") or "")
        if not turn_id or not worktree:
            return None
        screens = await asyncio.to_thread(night_screens, worktree, base)
        if not screens:
            return None
        folder = str(task.get("folder") or "") or str((git or {}).get("checkout") or "")
        page = await asyncio.to_thread(page_of, platform.engine, folder)
        from .sessions import session_id_for

        return await night_picture(
            platform, thread=thread, turn_id=turn_id, page=page, worktree=worktree, sealed_spec=sealed_spec, session_id=session_id_for(thread), local_only=local_only, env=env,
            stopped=stopped,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        log.warning("a night task's picture step failed", exc_info=True)
        return None


_SHA_RX = re.compile(r"[^0-9a-f]")


def morning_picture(raw: Any) -> "dict[str, str] | None":
    """A morning row's picture, whitelisted (``night_morning.summary_row``):
    the reply it is kept with and the picture's own facts. None for anything
    else. Pure."""
    if not isinstance(raw, dict) or raw.get("id") != "after":
        return None
    thread = str(raw.get("thread_id") or "")[:120]
    turn = str(raw.get("turn") or "")
    if not thread or not turn or E._clean_id(turn) != turn or turn[0] == "." or turn[-1] == ".":  # noqa: SLF001
        return None
    return {"thread_id": thread, "turn": turn, "id": "after", "where": str(raw.get("where") or "")[:200],
            "at": str(raw.get("at") or "")[:40], "sha": _SHA_RX.sub("", str(raw.get("sha") or ""))[:16]}


__all__ = [
    "EVENT", "after_night_task", "after_turn", "begin", "branched_event", "door_address", "forget", "hold",
    "morning_picture", "night_picture", "night_screens", "page_of", "page_port", "picturing", "records_of",
    "screen_changes", "write_record",
]
