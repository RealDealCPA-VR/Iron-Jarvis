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
A folder that names no page gets nothing (said nowhere: calm). A session on
its own branch (22-b) works in its own copy of the folder, and the folder's
page shows the folder itself: nothing is pictured — asked for, its record
says so (:data:`OWN_COPY_WORDS`, no Show me), else nothing. Never under
Emergency stop, read again before each picture is kept. The record is ONE ``pictures`` event in the session's log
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
work). Emergency stop is read right before EVERY start — the room, the
page's command, the page door, the browser — with no wait of Iron Jarvis's
own in between (a start's read runs in the start's own worker thread,
:func:`_unless_stopped`), on every turn of the start's wait, and again before
the picture is kept. Before the page's command
starts, the task's changes are set aside (:func:`set_aside`); once the page
is stopped, whatever its command changed in the copy is put back
(:func:`put_back`) and said on the row, so the night's commit holds only the
task's own work. The picture lands on the task's reply line (Chat › Code
shows it) and on its morning row; a missing one says why.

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
#: How often the start is looked at again meanwhile (this PC's own ports).
LOOK_S = 0.25
#: How often a SEALED room's ports are looked at again: each look is one
#: engine program, so far less often (G7: light on the PC).
ROOM_LOOK_S = 1.5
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
#: Pressed once the page was started for the picture (while it started, or
#: right before the picture): the page is stopped, nothing is pictured.
EMERGENCY_STOPPED_WORDS = "No picture: Emergency stop was pressed, so the page was stopped before its picture."
#: Pressed while the picture itself was taken: it is not kept.
EMERGENCY_NOT_KEPT_WORDS = "No picture: Emergency stop was pressed while it was taken, so it was not kept."
STOPPED_WORDS = "No picture: the task was stopped, so its page was not started."
#: The task's changes could not be set aside before its page started, so
#: what the page's command writes could not be told apart from them.
COPY_NOT_KEPT_WORDS = "No picture: the task's changes could not be set aside first, so its page was not started."
#: 22-b: a Build › Code session on its own branch works in its own copy of
#: the folder; the folder's page serves the folder itself, not that copy.
OWN_COPY_WORDS = (
    "No pictures: this session works in its own copy of the folder, and the folder's page shows the folder "
    "itself, not this session's changes."
)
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
#: 29-c: a room bubblewrap made has no page door (each command a network of
#: its own), so its page is never started for a picture.
BWRAP_NO_DOOR_WORDS = (
    "No picture: its sealed room was made by bubblewrap, which has no page door, so the page was not started."
)
#: 29-d: the same for a room in Iron Jarvis's own small Linux.
WSL_NO_DOOR_WORDS = (
    "No picture: its sealed room was Iron Jarvis's own small Linux, which has no page door, so the page was not "
    "started."
)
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


class _Stopped(Exception):
    """Emergency stop, read right before a start: nothing was started."""


def _unless_stopped(platform: Any, start: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """BLOCKING: ``start(*args, **kwargs)`` only while Emergency stop is off,
    read in the SAME worker thread right before it — no wait of Iron
    Jarvis's own (a git read, an engine call, a lock) lies between the last
    read and the start. None when it is on: nothing was started."""
    if _emergency(platform):
        return None
    return start(*args, **kwargs)


async def _early_unless_stopped(platform: Any, address: str) -> tuple[bytes, list[str], str]:
    """A Build › Code before picture: Emergency stop read again as this
    task's FIRST step (pressed after :func:`begin` read it and before the
    task ran, no browser starts; :func:`hold` then says why)."""
    if _emergency(platform):
        raise E.PictureProblem("Emergency stop is on")
    return await E._early_take(address)  # noqa: SLF001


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


def own_copy(row: Any) -> bool:
    """Does this Build › Code session work in its OWN copy of the folder it
    was picked for (22-b, a session on its own branch)? Then the folder's
    page shows the picked folder, never this session's changes: no picture
    of it is the reply's. Pure (no git call)."""
    import os

    folder = str(getattr(row, "folder", "") or "")
    picked = _picked(row)
    if not folder or not picked:
        return False
    return os.path.normcase(os.path.normpath(folder)) != os.path.normcase(os.path.normpath(picked))


def page_of(engine: Any, folder: str, *, config: Any = None) -> "dict[str, str] | None":
    """The folder's page (``folder_defaults.read_page``), or None. ``config``
    (the app's settings; H-25 review): a page on the port set for the phone
    is none. BLOCKING; never raises."""
    if not folder:
        return None
    try:
        from . import folder_defaults as FD

        return FD.read_page(engine, folder, config=config)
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
    #: 22-b: the session works in its own copy of the folder — the message
    #: asked for pictures, and none is taken (:data:`OWN_COPY_WORDS`).
    copy: bool = False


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
        page = await asyncio.to_thread(page_of, svc.engine, _picked(row),
                                       config=getattr(getattr(svc, "platform", None), "config", None))
        address = str((page or {}).get("address") or "")
        if not address:
            return  # a folder that names no page: nothing, said nowhere
        setting = getattr(getattr(svc.platform, "config", None), "reply_pictures", None)
        carried = bool(carry) and str((carry or {}).get("why") or "") in ("restart", "reset", "move")
        why = E.no_before_words(setting, text, address, by_person=not carry, carried=carried)
        if own_copy(row):
            # 22-b: the folder's page shows the picked folder, never this
            # session's own copy — no picture of it is this reply's. Asked
            # for, the reply says so (no Show me: it would show the same);
            # not asked, nothing at all (calm, as a folder with no page).
            if not why:
                _TURNS[sid] = _Turn(sid, str(turn.id), address, take=False, why=OWN_COPY_WORDS, copy=True)
            return
        st = _Turn(sid, str(turn.id), address, take=not why, why=why)
        _TURNS[sid] = st
        if st.take and not _emergency(svc.platform):
            st.early = asyncio.get_running_loop().create_task(
                _early_unless_stopped(svc.platform, address), name=f"build-app-before-picture-{st.turn_id}",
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
        if _emergency(svc.platform):
            # Pressed while the before was being taken: never kept.
            st.before_note = EMERGENCY_BEFORE_WORDS
            return
        png, blocked, at = got
        st.before = await asyncio.to_thread(_keep, svc.home, sid, st.turn_id, "before", png, st.address, blocked, at)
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


#: Sessions deleted while this Iron Jarvis runs (:func:`forget`): a picture a
#: thread was still keeping for one when it was deleted follows its pictures
#: to the trash (:func:`_keep`, and Show me's own check after it keeps).
_GONE: set[str] = set()


def gone(sid: str) -> bool:
    """Was this session deleted (its pictures moved to the trash)?"""
    return str(sid or "") in _GONE


def _keep(home: Any, sid: str, turn_id: str, item: str, png: bytes, address: str, blocked: list[str],
          at: str) -> dict[str, Any]:
    """BLOCKING: keep one picture of a Build › Code reply (27-a's store). The
    session deleted while it was kept: its pictures go to the trash again —
    a cancelled task cannot stop a thread already writing — and nothing is
    kept (:class:`evidence.PictureProblem`)."""
    saved = E._save(home, sid, turn_id, item, png, address, blocked, at=at)  # noqa: SLF001
    if gone(sid):
        E.trash_session_evidence(home, sid)
        raise E.PictureProblem("its session was deleted")
    return saved


def forget(sid: str) -> None:
    """A deleted session: the pictures being taken for it stop (its message's
    before and its reply's after), so none is kept once its pictures have
    gone to the trash. Never raises."""
    sid = str(sid or "")
    if sid:
        _GONE.add(sid)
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
            if st.copy:
                # 22-b: asked for, and none is taken — said, with no Show me
                # (the screen offers none in a session on its own copy).
                _write(svc, live, turn_id, {"kind": E.KIND, "screen": True, "items": [], "note": OWN_COPY_WORDS})
                return
            mark: dict[str, Any] = {"kind": E.KIND, "screen": True, "items": [], "note": ""}
            if st.why:
                mark["beforeNote"] = st.why
            _write(svc, live, turn_id, mark)
            return
        items = [st.before] if st.before else []
        after_note = ""
        before_note = st.before_note
        got: "tuple[bytes, list[str], str] | None" = None
        if not _emergency(svc.platform):
            try:
                got = await asyncio.wait_for(
                    E._take(st.address, limit_s=E.AFTER_WAIT_S), E.AFTER_WAIT_S)  # noqa: SLF001
            except (TimeoutError, asyncio.TimeoutError):
                after_note = "No after picture: the page did not answer in time."
            except E.PictureProblem as exc:
                after_note = f"No after picture: {E._plain(str(exc))}"  # noqa: SLF001
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("a Build › Code reply's after picture failed", exc_info=True)
                after_note = "No after picture: it could not be taken."
        if not after_note:
            # Read again once the picture is taken: on before it, or pressed
            # while it was taken, it is never kept.
            if _emergency(svc.platform):
                if before_note == EMERGENCY_BEFORE_WORDS:
                    before_note, after_note = "", EMERGENCY_PICTURES_WORDS  # one sentence for both
                else:
                    after_note = EMERGENCY_AFTER_WORDS
            elif st.released:
                after_note = NEW_MESSAGE_AFTER_WORDS
            elif got is not None:
                png, blocked, at = got
                try:
                    items.append(await asyncio.to_thread(
                        _keep, home, sid, turn_id, "after", png, st.address, blocked, at,
                    ))
                except Exception:  # noqa: BLE001
                    log.warning("a Build › Code reply's after picture could not be kept", exc_info=True)
                    after_note = "No after picture: it could not be kept on this PC."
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


async def _wait_until(check: Callable[[], bool], proc: Any, platform: Any, look_s: float = LOOK_S) -> str:
    """Wait, bounded by :data:`PAGE_START_S` on :data:`CLOCK`, until
    ``check()`` (BLOCKING, run off the loop) says the page listens. "" when
    it does; else why not. Emergency stop is read on EVERY turn: pressed
    while the page starts, the wait ends at once (the caller stops it)."""
    end = CLOCK() + PAGE_START_S
    while True:
        if _emergency(platform):
            return EMERGENCY_STOPPED_WORDS
        if await asyncio.to_thread(check):
            return ""
        if proc is not None and proc.poll() is not None:
            return ENDED_WORDS
        if CLOCK() >= end:
            return NOT_STARTED_WORDS.format(s=int(PAGE_START_S))
        await PAUSE(look_s)


# ---- what the page's own command writes into the task's copy is put back ----
#: The most changed files of a night task's copy set aside before its page
#: starts; past it the page is not started (:data:`COPY_NOT_KEPT_WORDS`).
KEEP_MAX_FILES = 5000
#: Why a path was not put back, said on the morning row with its name.
PUT_BACK_WORDS = (
    "Starting the page for its picture changed {names} in the task's copy of the folder; Iron Jarvis put "
    "{them} back, so the commit holds only the task's own work."
)
NOT_PUT_BACK_WORDS = (
    "Starting the page for its picture changed {names} in the task's copy of the folder, and Iron Jarvis "
    "could not put {them} back, so the commit may hold {them}."
)
UNCHECKED_WORDS = (
    "Iron Jarvis could not check whether starting the page for its picture changed the task's copy of the "
    "folder, so the commit may hold a change the page made."
)
_STATUS_ARGS = ["-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--no-renames", "--ignore-submodules=all"]


def _copy_git(args: list[str], worktree: str, *, data: "bytes | None" = None, keep_bytes: bool = False) -> Any:
    """Iron Jarvis's own guarded git in a night task's copy (the same guard
    as ``night_room._git``: hooks off, no file system monitor, refused when
    the copy's ``.git`` link is not git's own). BLOCKING; raises."""
    from pathlib import Path

    from ..git.integration import run_git
    from ..sandbox.room import guard_host_git, host_git_args
    from .branches import git_env

    guard_host_git(worktree)
    return run_git([*host_git_args(), *args], Path(worktree), timeout=120.0, env=git_env(), identity=False,
                   encoding="utf-8", input=data, keep_bytes=keep_bytes)


def _changed_paths(worktree: str) -> "dict[str, str] | None":
    """BLOCKING: ``{path: git's two-letter status}`` of every changed, new or
    removed path of the copy that a night commit could take (a new file in a
    dependency or cache folder never is: ``night_commit``'s own rule). None
    when git cannot say."""
    from pathlib import Path

    from . import night_commit as NC

    got = _copy_git(_STATUS_ARGS, worktree)
    if not got.ok:
        return None
    out: dict[str, str] = {}
    for ent in got.out.split("\0"):
        if len(ent) < 4 or ent[2] != " ":
            continue
        rel = ent[3:]
        if ent[:2] == "??" and NC._heavy(rel, Path(worktree)):  # noqa: SLF001
            continue
        out[rel] = ent[:2]
    return out


def _held(worktree: str, paths: list[str], *, keep: bool) -> "dict[str, str] | None":
    """BLOCKING: what each path holds now — "" not there, ``dir:`` a
    folder, ``link:<target>`` a link, ``big:<size>`` past the size a night
    commit takes (never committed, so never kept), else the git name of its
    EXACT bytes; ``keep`` writes those bytes into git's own store so they can
    be put back. None when git cannot say."""
    import os

    from . import night_commit as NC

    out: dict[str, str] = {}
    files: list[str] = []
    for rel in paths:
        if "\n" in rel or "\r" in rel:
            return None
        p = os.path.join(worktree, rel)
        try:
            if os.path.islink(p):
                out[rel] = "link:" + os.readlink(p)
            elif not os.path.lexists(p):
                out[rel] = ""
            elif os.path.isdir(p):
                out[rel] = "dir:"
            elif os.path.getsize(p) > NC.MAX_COMMIT_FILE_BYTES:
                out[rel] = f"big:{os.path.getsize(p)}"
            else:
                files.append(rel)
        except OSError:
            return None
    if files:
        got = _copy_git(["hash-object", "--no-filters", "--stdin-paths", *(["-w"] if keep else [])], worktree,
                        data="\n".join(files).encode("utf-8"))
        names = got.out.split() if got.ok else []
        if len(names) != len(files):
            return None
        out.update(zip(files, names))
    return out


def set_aside(worktree: str) -> "dict[str, str] | None":
    """BLOCKING: the task's copy as it is BEFORE its page starts — every
    changed, new or removed path and what it holds (:func:`_held`, its bytes
    kept in git's own store). None when that cannot be made sure of (the page
    is then not started). Never raises."""
    try:
        status = _changed_paths(worktree)
        if status is None or len(status) > KEEP_MAX_FILES:
            return None
        return _held(worktree, sorted(status), keep=True)
    except Exception:  # noqa: BLE001
        log.warning("a night task's changes could not be set aside before its page started", exc_info=True)
        return None


def _to_trash(home: Any, thread: str, worktree: str, rel: str) -> bool:
    """BLOCKING: MOVE a file the page's command made into the trash
    (``<home>/trash/<stamp>/night-page/<task's session>/<path>``)."""
    import os
    import shutil
    from pathlib import Path

    from ..maintenance import TRASH_DIRNAME, trash_stamp

    src = Path(worktree) / rel
    dest = Path(home) / TRASH_DIRNAME / trash_stamp() / "night-page" / (E._clean_id(thread) or "task") / rel  # noqa: SLF001
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest = dest.with_name(f"{dest.name}-{secrets.token_hex(3)}")
        shutil.move(str(src), str(dest))
        return not os.path.lexists(src)
    except OSError:
        return False


def put_back(worktree: str, before: dict[str, str], *, home: Any, thread: str) -> dict[str, Any]:
    """BLOCKING: once the page is stopped, every path its command changed in
    the task's copy is put back as :func:`set_aside` found it — a file it
    made goes to the trash, one it changed or removed is written back from
    git's own store (or, untouched by the task, from git's index) — and then
    read again to prove it. ``{"put_back": [...], "not_put_back": [...],
    "unchecked": bool}``. Never raises."""
    import os

    out: dict[str, Any] = {"put_back": [], "not_put_back": [], "unchecked": False}
    try:
        status = _changed_paths(worktree)
        if status is None:
            out["unchecked"] = True
            return out
        paths = sorted(set(status) | set(before))
        now = _held(worktree, paths, keep=False)
        if now is None:
            out["unchecked"] = True
            return out
        changed = [rel for rel in paths
                   if (rel not in before and rel in status) or (rel in before and now.get(rel) != before[rel])]
        for rel in changed:
            was = before.get(rel)
            ok = False
            try:
                if was is None:
                    if status.get(rel) == "??":
                        ok = _to_trash(home, thread, worktree, rel)  # made by the page's command
                    else:  # untouched by the task: git's index holds it as it was
                        ok = _copy_git(["--literal-pathspecs", "checkout", "--", rel], worktree).ok
                elif was == "":
                    ok = _to_trash(home, thread, worktree, rel)  # the task removed it; the page made it again
                elif was.startswith("big:"):
                    continue  # never committed (night_commit leaves it out): nothing to claim
                elif was.startswith(("link:", "dir:")):
                    ok = False
                else:
                    blob = _copy_git(["cat-file", "blob", was], worktree, keep_bytes=True)
                    if blob.ok:
                        p = os.path.join(worktree, rel)
                        if os.path.isdir(p) and not os.path.islink(p):
                            ok = False
                        else:
                            if os.path.islink(p):
                                os.unlink(p)
                            os.makedirs(os.path.dirname(p) or worktree, exist_ok=True)
                            with open(p, "wb") as fh:
                                fh.write(blob.stdout)
                            ok = True
            except Exception:  # noqa: BLE001 — said on the row, never a claim
                ok = False
            (out["put_back"] if ok else out["not_put_back"]).append(rel)
        if out["put_back"]:
            # Read again: only what now holds what it held before is "put back"
            # (git failing on this read proves nothing: none of it is claimed).
            again = _changed_paths(worktree)
            held = _held(worktree, out["put_back"], keep=False)
            for rel in list(out["put_back"]):
                was = before.get(rel)
                if was is None:
                    fine = again is not None and rel not in again
                else:
                    fine = held is not None and held.get(rel) == was
                if not fine:
                    out["put_back"].remove(rel)
                    out["not_put_back"].append(rel)
    except Exception:  # noqa: BLE001
        log.warning("what a night task's page changed could not be put back", exc_info=True)
        out["unchecked"] = True
    return out


def _names(paths: list[str], cap: int = 5) -> str:
    shown = [f'"{p}"' for p in paths[:cap]]
    more = len(paths) - len(shown)
    if more > 0:
        shown.append(f"{more} more")
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def put_back_words(report: "dict[str, Any] | None") -> list[str]:
    """The morning row's sentences for :func:`put_back`'s report (none when
    the page changed nothing). Pure."""
    if not report:
        return []
    out: list[str] = []
    done, left = list(report.get("put_back") or []), list(report.get("not_put_back") or [])
    if done:
        out.append(PUT_BACK_WORDS.format(names=_names(done), them="it" if len(done) == 1 else "them"))
    if left:
        out.append(NOT_PUT_BACK_WORDS.format(names=_names(left), them="it" if len(left) == 1 else "them"))
    if report.get("unchecked"):
        out.append(UNCHECKED_WORDS)
    return out


def _room_for(thread: str, spec: dict[str, Any], home: Any, engine: Any, platform: Any = None) -> Any:
    """BLOCKING: the night task's sealed room, running (the seam a test
    replaces). Raises ``RoomRefused`` / ``OSError`` when there is none, and
    :class:`_Stopped` when Emergency stop (read right before EACH start of
    the room, in this thread) is on."""
    from ..sandbox import room as R

    room = R.room_for(thread, spec, home=home, engine=engine)
    if platform is not None and _emergency(platform):
        raise _Stopped
    room.start()
    if not room._alive():  # noqa: SLF001 — gone since: started again once
        if platform is not None and _emergency(platform):
            raise _Stopped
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
                       local_only: bool, report: "dict[str, Any] | None" = None,
                       ) -> "tuple[bytes, list[str], str] | str":
    """The picture of the page served IN the task's sealed room, through its
    page door; words when there is none. Nothing starts on this PC.
    ``report`` (a git copy): the task's changes are set aside before the
    page starts and what its command changed is put back once it is stopped
    (:func:`put_back`'s answer lands in it)."""
    from ..core import procs
    from ..sandbox import room as R
    from ..sandbox.room_door import Door

    if spec.get("kind") == R.KIND_WSL:
        return WSL_NO_DOOR_WORDS  # 29-d: nothing starts: no door could show it
    if R.imageless(spec.get("kind")):
        return BWRAP_NO_DOOR_WORDS  # 29-c: nothing starts: no door could show it
    address, start = page["address"], str(page.get("start") or "")
    port = page_port(address)
    try:
        room = await asyncio.to_thread(_room_for, thread, spec, platform.config.home, platform.engine, platform)
    except _Stopped:
        return EMERGENCY_WORDS
    except (R.RoomRefused, OSError):
        return SEALED_NO_ROOM_WORDS
    proc: Any = None
    token = ""
    door: Any = None
    before: "dict[str, str] | None" = None
    try:
        if port not in await asyncio.to_thread(room.listening):
            if not start:
                return NO_START_WORDS
            if _emergency(platform):
                return EMERGENCY_WORDS
            if report is not None:
                before = await asyncio.to_thread(set_aside, worktree)
                if before is None:
                    return COPY_NOT_KEPT_WORDS
            token = secrets.token_hex(8)
            try:
                # BLOCKING: the line asks the engine's status.
                argv = await asyncio.to_thread(room.program_argv, start, cwd=worktree, token=token)
            except (R.RoomRefused, OSError):
                token = ""
                return SEALED_NO_ROOM_WORDS
            # Emergency stop read again right before the start, in its thread
            # (set_aside and the line above are waits of their own).
            proc = await asyncio.to_thread(
                _unless_stopped, platform, procs.spawn, argv, shell=False, env=R.engine_env(), background=True,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if proc is None:
                token = ""  # nothing was started in the room
                return EMERGENCY_WORDS
            why = await _wait_until(lambda: port in room.listening(), proc, platform, ROOM_LOOK_S)
            if why:
                return why
        stopped = False
        try:
            # The door, read again right before it opens, in its thread.
            door = await asyncio.to_thread(_unless_stopped, platform, Door, _PageRoom(room, port))
            stopped = door is None
            host_port = door.ports().get(port) if door is not None else None
        except Exception:  # noqa: BLE001
            host_port = None
        if stopped or _emergency(platform):  # and again right before the picture
            return EMERGENCY_STOPPED_WORDS if token else EMERGENCY_WORDS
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
        if before is not None and report is not None:
            report.update(await asyncio.to_thread(put_back, worktree, before, home=platform.config.home,
                                                  thread=thread))


async def _pc_shot(platform: Any, page: dict[str, str], worktree: str, session_id: str,
                   env: "dict[str, str] | None", local_only: bool, report: "dict[str, Any] | None" = None,
                   thread: str = "") -> "tuple[bytes, list[str], str] | str":
    """The picture of the page started from the task's copy of the folder on
    this PC (or already served by the task's own programs); words when there
    is none. ``report``: as :func:`_sealed_shot`'s."""
    from ..core import procs

    address, start = page["address"], str(page.get("start") or "")
    port = page_port(address)
    state = await asyncio.to_thread(_port_state, port, session_id)
    if state == "other":
        return PORT_TAKEN_WORDS.format(where=E.where_of(address).split("/", 1)[0])
    proc: Any = None
    before: "dict[str, str] | None" = None
    try:
        if state == "free":
            if not start:
                return NO_START_WORDS
            if _emergency(platform):
                return EMERGENCY_WORDS
            if report is not None:
                before = await asyncio.to_thread(set_aside, worktree)
                if before is None:
                    return COPY_NOT_KEPT_WORDS
            if env is None:
                from ..sandbox.native import build_env

                env = await asyncio.to_thread(build_env)
            # Emergency stop read again right before the start, in its thread
            # (set_aside and build_env are waits of their own).
            proc = await asyncio.to_thread(
                _unless_stopped, platform, procs.spawn, start, shell=True, cwd=worktree, env=env, background=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if proc is None:
                return EMERGENCY_WORDS
            why = await _wait_until(lambda: _tree_listens(proc, port), proc, platform)
            if why:
                return why
        if _emergency(platform):  # read again right before the picture
            return EMERGENCY_STOPPED_WORDS if proc is not None else EMERGENCY_WORDS
        try:
            return await _take(address, local_only)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, asyncio.CancelledError):
                raise
            return _why(exc)
    finally:
        if proc is not None:
            await asyncio.to_thread(_stop, proc)
        if before is not None and report is not None:
            report.update(await asyncio.to_thread(put_back, worktree, before, home=platform.config.home,
                                                  thread=thread))


async def night_picture(platform: Any, *, thread: str, turn_id: str, page: "dict[str, str] | None",
                        worktree: str, sealed_spec: "dict[str, Any] | None", session_id: str, local_only: bool,
                        env: "dict[str, str] | None", stopped: str = "", copy: bool = False) -> dict[str, Any]:
    """The after picture of a night task that changed a screen file:
    ``{"picture": the item the morning row shows, or None, "note": why there
    is none ("" when there is one)}``, and ``"put_back"`` (:func:`put_back`'s
    report) when the page's command changed the task's copy. ``copy``: the
    worktree is the task's own git copy — its changes are set aside before
    the page starts and what the page changed is put back, so the night's
    commit never claims it. Kept with the task's session and put on its reply
    line. Never raises (a Stop still cancels)."""
    report: "dict[str, Any] | None" = {} if copy else None

    def answer(picture: "dict[str, Any] | None", note: str) -> dict[str, Any]:
        out: dict[str, Any] = {"picture": picture, "note": note}
        if report and (report.get("put_back") or report.get("not_put_back") or report.get("unchecked")):
            out["put_back"] = report
        return out

    try:
        if stopped:
            return answer(None, stopped)
        if not page or not page.get("address"):
            return answer(None, NO_PAGE_NAMED_WORDS)
        if _emergency(platform):
            return answer(None, EMERGENCY_WORDS)
        if sealed_spec is not None:
            got = await _sealed_shot(platform, thread, sealed_spec, page, worktree, local_only, report)
        else:
            got = await _pc_shot(platform, page, worktree, session_id, env, local_only, report, thread)
        if isinstance(got, str):
            return answer(None, got)
        if _emergency(platform):  # pressed while the picture was taken: not kept
            return answer(None, EMERGENCY_NOT_KEPT_WORDS)
        png, blocked, at = got
        home = platform.config.home
        try:
            item = await asyncio.to_thread(E._save, home, thread, turn_id, "after", png, page["address"],  # noqa: SLF001
                                           blocked, at=at)
        except Exception:  # noqa: BLE001
            log.warning("a night task's picture could not be kept", exc_info=True)
            return answer(None, NOT_KEPT_WORDS)
        rec = E._record([item], before_note=E.NIGHT_WORDS, folder=E.reply_folder(home, thread, turn_id))  # noqa: SLF001
        await asyncio.to_thread(E._write_note, home, thread, turn_id, rec["note"])  # noqa: SLF001
        await asyncio.to_thread(_onto_line, platform.engine, thread, turn_id, rec)
        return answer({"thread_id": thread, "turn": turn_id, "id": "after", "where": item["where"],
                       "at": item["at"], "sha": item["sha"]}, "")
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — the morning stands; the picture is only missing
        log.warning("a night task's picture failed", exc_info=True)
        return answer(None, "No picture: it could not be taken.")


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
        page = await asyncio.to_thread(page_of, platform.engine, folder, config=getattr(platform, "config", None))
        from .sessions import session_id_for

        return await night_picture(
            platform, thread=thread, turn_id=turn_id, page=page, worktree=worktree, sealed_spec=sealed_spec,
            session_id=session_id_for(thread), local_only=local_only, env=env, stopped=stopped,
            copy=bool((git or {}).get("worktree")) and worktree == str((git or {}).get("worktree")),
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
    "EVENT", "after_night_task", "after_turn", "begin", "branched_event", "door_address", "forget", "gone", "hold",
    "morning_picture", "night_picture", "night_screens", "own_copy", "page_of", "page_port", "picturing",
    "put_back", "put_back_words", "records_of", "screen_changes", "set_aside", "write_record",
]
