"""Queued work goes to whichever of your computers is free (next leaps 42-b, R4.17).

A queued task has "Where it may run" (``AssignmentRecord.run_where``):

* ``here`` — this PC only (the default, and every task from before);
* ``peer:<pairing id>`` — this PC, or that paired computer;
* ``any`` — this PC, or any paired computer in the pool.

This PC always goes first: the dispatcher starts the task here when its agent
and a slot are free (``dispatcher._hold_reason`` answers ""). Only when it
would HOLD the task because this PC is busy (the agent is busy with another
task here, or every session slot is: ``HELD_BUSY`` / ``HELD_SLOTS``) does
:func:`try_elsewhere` look at the other computers, and a computer is chosen
only when ALL of these hold (two switches, one on each side):

1. this PC put it in the pool: its card's "Send it my queued tasks when it is
   free" (``PeerRecord.send_queued``), off for every pairing until the
   person's press;
2. it takes tasks from this PC and says it has a free slot: its
   ``GET /peer/v1/load`` (behind ITS "Send me tasks" switch for this PC)
   answers ``slots_free > 0`` (its own work goes first: :func:`load_here`);
3. a Local only task goes only to a computer on your own network
   (``providers/egress.private_host`` on the pairing's address), and the task
   tells it so; a computer that answers 409 ``local_only`` puts the task back
   to wait HERE, never elsewhere (its ``run_where`` becomes ``here``);
4. the task did not come from another computer (a run whose origin is
   ``remote:`` queues only ``here``: no ping-pong), and it needs nothing only
   this PC has (a folder, a project, a model, tools or a step limit set for
   its run: :func:`_needs_this_pc`).

PACED (the build-out plan's background table: "Other computers' load (42-b):
only while a waiting task may go elsewhere, minutes apart"): a computer is
asked how busy it is only from :func:`try_elsewhere`, i.e. only while a task
that may go there is waiting because this PC is busy, and at most once every
:data:`LOAD_EVERY_S` per computer (:data:`CLOCK` is the seam the tests move).

SENT ONCE: the row is claimed for that computer in one compare-and-swap
(``AssignmentStore.claim_for_peer``) and its answer room is written
(``set_room``) BEFORE the task is sent through the task door
(``agents/remote.RemoteAgentRegistry.run``, the same body a chat's "@desk"
sends, with ``conversation_id`` / ``reply_to`` / ``reply_token`` from
``remote.open_handoff_room``). A restart never puts such a row back
(``requeue_lost`` skips it). A computer that turns it away (a refusal, no
answer at all) puts it back in words; one that did not answer in time may
have it, so the row stays running there and its answer, a Cancel or the long
wait's end (``threads.REMOTE_REPORT_LIMIT_S``) settles it.

The job card does not travel: the other computer runs the task's words as a
task from this PC (its own low-trust run with the keep list, none of its
memory), and the answer coming home (``POST /agents/remote/{name}/inbound``,
``kind: "done"``) finishes the row through :func:`finish_from_answer`, with
what came back and its files kept on the row.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from .store import WHERE_ANY, WHERE_HERE, WHERE_PEER, cancelled_here_words, decode_payload, where_of

log = logging.getLogger("iron_jarvis.assignments.pool")

#: At most one "how busy are you?" per computer this often (seconds).
LOAD_EVERY_S = 180.0
#: How long sending one task may take (the task door answers at once).
SEND_TIMEOUT_S = 15
#: The clock the pacing reads (monotonic seconds); the tests move it.
CLOCK: Callable[[], float] = time.monotonic
#: A computer with no cap of its own (``max_concurrent_sessions`` 0) counts
#: as free while it runs fewer than this many runs: its own busy notice's
#: number (``busy_runs_notice_at``), or this when that is off.
DEFAULT_FREE_BELOW = 4

# --------------------------------------------------------------------------- #
# words (VOCABULARY.md: "this PC", a computer's name, "Send it my queued tasks
# when it is free")
# --------------------------------------------------------------------------- #

#: The card's switch, this PC's own for each paired computer.
SEND_QUEUED_LABEL = "Send it my queued tasks when it is free"
PLACE = "Settings › Connections › Your other computers"
#: The lead of every held sentence of a task that may run elsewhere.
BUSY_HERE = "this PC is busy"
NOT_IN_POOL = (
    "no other computer takes your queued tasks yet: turn on “" + SEND_QUEUED_LABEL + "” under one in "
    + PLACE
)
GONE = "the computer it may also run on is no longer paired with this one"
NEEDS_FOLDER = "it works in a folder on this PC, so it runs only here"
NEEDS_PROJECT = "it works with a project's notes and files on this PC, so it runs only here"
NEEDS_SETTINGS = "it is set to run with a model, tools or a step limit on this PC, so it runs only here"
NEEDS_CODE = "it works on its own copy of this PC's code folder, so it runs only here"
FROM_ANOTHER_COMPUTER = (
    "This task came from another computer, so what it queues runs only on this PC: it is never sent "
    "on to another computer."
)


def named_not_in_pool(name: str) -> str:
    return f"{name} does not take your queued tasks: turn on “{SEND_QUEUED_LABEL}” under {name} in {PLACE}"


def busy_too(name: str) -> str:
    return f"{name} is busy too"


def no_answer(name: str) -> str:
    return f"{name} did not answer"


def takes_none(name: str) -> str:
    return f"{name} does not take tasks from this PC (its “Send me tasks” switch for this PC is off)"


def cannot_say(name: str) -> str:
    return f"{name} cannot say how busy it is (update Iron Jarvis there, or check the pairing)"


def off_network(name: str) -> str:
    return f"{name} is not on your own network, and this task is Local only"


def local_only_refused(name: str) -> str:
    return (
        f"{name} would answer with a model off its network and this task is Local only, "
        "so it runs only on this PC now"
    )


def not_taken(name: str, why: str) -> str:
    said = " ".join(str(why or "").split())
    lead = f"{name} turned the task away: "
    if said.startswith(lead):
        said = said[len(lead):]
    return f"{name} did not take it: {said}" if said else f"{name} did not take it"


def no_way_back(name: str) -> str:
    return f"{name}'s answer could not come back here (its pairing needs a Check)"


def ran_on_words(name: str) -> str:
    """What a row that ran on another computer says (VOCABULARY.md)."""
    return f"Ran on {name}, as a task from this PC."


def held_words(phrases: list[str]) -> str:
    """"this PC is busy, desk is busy too" (the row says "held: …")."""
    said = [p for p in phrases if p]
    return ", ".join([BUSY_HERE, *said])


# --------------------------------------------------------------------------- #
# where a task may run, as the person (or chat) says it
# --------------------------------------------------------------------------- #

#: Words that mean "this PC only" / "any of my computers".
_HERE_WORDS = frozenset({"", "here", "this pc", "this computer", "only here", "this pc only"})
_ANY_WORDS = frozenset({"any", "anywhere", "any of my computers", "any computer", "whichever is free"})


def no_such_computer(name: str) -> str:
    return (
        f"No paired computer is called “{name}”. Say “here”, “any”, or the name of one of your "
        f"other computers ({PLACE})."
    )


def resolve_where(platform: Any, raw: Any) -> tuple[str, str]:
    """``(run_where, where_name)`` for what was said: ``("here", "")``,
    ``("any", "")`` or ``("peer:<id>", "<name>")`` for a paired computer's
    name (any case, an "@" in front allowed). ValueError in words for a name
    no pairing has. BLOCKING (one read of the pairings, only for a name)."""
    said = " ".join(str(raw or "").split())
    low = said.casefold()
    if low in _HERE_WORDS:
        return WHERE_HERE, ""
    if low in _ANY_WORDS:
        return WHERE_ANY, ""
    from ..peers.store import store_for

    want = low.lstrip("@")
    for peer in store_for(platform).list():
        if peer.name.casefold() == want:
            return f"{WHERE_PEER}{peer.id}", peer.name
    raise ValueError(no_such_computer(said.lstrip("@")))


# --------------------------------------------------------------------------- #
# the desk side: how busy this computer is
# --------------------------------------------------------------------------- #


def load_here(platform: Any) -> dict[str, int]:
    """What ``GET /peer/v1/load`` answers a paired computer: ``{slots_free,
    running, queued}``. This computer's OWN work goes first (D-42.1's rule,
    for tasks): its runs, its parked runs and its own queued tasks waiting
    for a slot are taken off the free slots. Emergency stop on: none free.
    BLOCKING (one SQLite read); never raises (nothing free)."""
    try:
        orch = getattr(platform, "orchestrator", None)
        cfg = getattr(platform, "config", None)
        try:
            limit = int(getattr(cfg, "max_concurrent_sessions", 0) or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit > 0:
            cap = limit
        else:
            try:
                cap = int(getattr(cfg, "busy_runs_notice_at", 0) or 0) or DEFAULT_FREE_BELOW
            except (TypeError, ValueError):
                cap = DEFAULT_FREE_BELOW
        running = len(getattr(orch, "_governed", ()) or ())
        parked = len(getattr(orch, "_queued", ()) or ())
        own = 0
        waiting = 0
        store = getattr(platform, "assignments", None)
        if store is not None:
            from .dispatcher import HELD_SLOTS

            rows = store.queued(limit=500)
            own = len(rows)
            waiting = sum(
                1 for r in rows
                if str(r.held_reason or "") == HELD_SLOTS or str(r.held_reason or "").startswith(BUSY_HERE)
            )
        free = max(0, cap - running - parked - waiting)
        stop = getattr(orch, "emergency_stop_reason", None)
        if callable(stop) and stop("remote:load"):
            free = 0
        return {"slots_free": int(free), "running": int(running), "queued": int(parked + own)}
    except Exception:  # noqa: BLE001 — cannot tell: nothing free
        log.warning("pool: this computer's load could not be read", exc_info=True)
        return {"slots_free": 0, "running": 0, "queued": 0}


# --------------------------------------------------------------------------- #
# the laptop side: the pick
# --------------------------------------------------------------------------- #


@dataclass
class _Load:
    at: float
    free: int
    words: str


#: (platform, pairing id) -> the last answer. Read and written only on the
#: dispatcher's own loop, inside its serialized pass.
_LOADS: dict[tuple[int, str], _Load] = {}
#: How many times each computer was asked (the tests read it).
ASKED: dict[tuple[int, str], int] = {}


def _reset_for_tests() -> None:
    _LOADS.clear()
    ASKED.clear()


def may_travel(row: Any) -> bool:
    """May this queued task run on another computer at all?"""
    return where_of(row) != WHERE_HERE


#: The session knobs a queued task may carry (``schemas.
#: ASSIGNMENT_PAYLOAD_KEYS``) that another computer would not honour: it runs
#: the task's words with ITS models and its own keep list, so a task that
#: names a model, a list of tools or a step limit for its run stays here.
#: (``workspace_root`` is the folder's own case; ``local_only`` travels.)
_KNOBS_FOR_THIS_PC = ("provider", "model", "allow_tools", "max_steps")


def _needs_this_pc(platform: Any, row: Any) -> str:
    """Why this task needs THIS PC (its held words), or "" when it may go.
    Review 2 (close the kind): EVERY way a queued run uses what only this PC
    has keeps it here:

    * a folder: the task names one (``payload.workspace_root``, the
      dispatcher's ``_start``), or it is tagged to a project that has one
      (``orchestrator._project_folder`` runs it there) -> ``NEEDS_FOLDER``;
    * a project with no folder: every project-tagged run here is grounded in
      the project's instructions, brief, knowledge (the text of files added
      to it) and recent work (``runtime``), none of which travels ->
      ``NEEDS_PROJECT``. A project that cannot be read, or is gone, stays too;
    * this PC's own code: with Git-native workspaces on and this PC's
      project root a git checkout, a run with no folder of its own works on a
      worktree of THAT checkout (``orchestrator.create_session``,
      ``_git_enabled``), review-gated here -> ``NEEDS_CODE``. Cannot tell:
      it stays;
    * a model, tools or a step limit set on the task itself
      (``_KNOBS_FOR_THIS_PC``) -> ``NEEDS_SETTINGS``.

    BLOCKING (one SQLite read); unknown keeps it here."""
    payload = decode_payload(getattr(row, "payload_json", None))
    if str(payload.get("workspace_root") or "").strip():
        return NEEDS_FOLDER
    project_id = str(getattr(row, "project_id", "") or "").strip()
    if project_id:
        try:
            from ..core.db import session_scope
            from ..core.models import Project

            with session_scope(platform.engine) as db:
                project = db.get(Project, project_id)
                root = str(getattr(project, "root", "") or "").strip() if project is not None else ""
        except Exception:  # noqa: BLE001 — cannot tell: it stays here
            log.warning("pool: project %s could not be read", project_id, exc_info=True)
            return NEEDS_PROJECT
        return NEEDS_FOLDER if root else NEEDS_PROJECT
    try:
        orch = getattr(platform, "orchestrator", None)
        git_check = getattr(orch, "_git_enabled", None)
        on_this_pcs_code = bool(git_check()) if callable(git_check) else False
    except Exception:  # noqa: BLE001 — cannot tell: it stays here
        log.warning("pool: the Git-native workspaces check could not be read", exc_info=True)
        on_this_pcs_code = True
    if on_this_pcs_code:
        return NEEDS_CODE
    if any(payload.get(k) not in (None, "", [], {}) for k in _KNOBS_FOR_THIS_PC):
        return NEEDS_SETTINGS
    return ""


def _from_another_computer(platform: Any, row: Any) -> bool:
    """Was this task queued by a run another computer sent here? (Such a task
    never goes back into the pool.) BLOCKING. Unknown is True (it stays)."""
    src = str(getattr(row, "source", "") or "")
    if not src.startswith("agent:"):
        return False
    sid = src[len("agent:"):]
    if sid == "chat":
        return False
    try:
        orch = getattr(platform, "orchestrator", None)
        parent = orch.get_session(sid) if orch is not None else None
    except Exception:  # noqa: BLE001
        return True
    if parent is None:
        return False
    return is_remote_origin(getattr(parent, "origin", ""))


def is_remote_origin(origin: Any) -> bool:
    """A run another computer sent here (``task_door.remote_origin``)."""
    return str(origin or "").startswith("remote:")


def _pool_peers(platform: Any, where: str) -> tuple[list[Any], str]:
    """The paired computers this task may go to, or ``([], why not)``.
    BLOCKING."""
    from ..peers.store import store_for

    peers = store_for(platform).list()
    if where.startswith(WHERE_PEER):
        pid = where[len(WHERE_PEER):]
        peer = next((p for p in peers if p.id == pid), None)
        if peer is None:
            return [], GONE
        if not bool(getattr(peer, "send_queued", False)):
            return [], named_not_in_pool(peer.name)
        return [peer], ""
    pool = sorted((p for p in peers if bool(getattr(p, "send_queued", False))), key=lambda p: p.name.casefold())
    if not pool:
        return [], NOT_IN_POOL
    return pool, ""


async def _load_of(platform: Any, peer: Any) -> _Load:
    """How busy ``peer`` is: its last answer when younger than
    :data:`LOAD_EVERY_S`, else ONE bounded ask (``peers/link.load``)."""
    key = (id(platform), str(peer.id))
    now = CLOCK()
    got = _LOADS.get(key)
    if got is not None and 0 <= now - got.at < LOAD_EVERY_S:
        return got
    from ..peers import link
    from ..peers.store import store_for

    ASKED[key] = ASKED.get(key, 0) + 1
    name = str(peer.name)
    try:
        token = await asyncio.to_thread(lambda: store_for(platform).out_token(peer))
        answer = await link.load(peer.address, token)
        free = int(answer.get("slots_free") or 0)
        load = _Load(now, free, "" if free > 0 else busy_too(name))
    except link.LinkFailed as exc:
        if exc.status == 403:
            words = takes_none(name)
        elif exc.status in (401, 404, 405):
            words = cannot_say(name)
        else:
            words = no_answer(name)
        load = _Load(now, 0, words)
    except Exception:  # noqa: BLE001 — cannot tell: not free
        log.warning("pool: %s could not be asked how busy it is", name, exc_info=True)
        load = _Load(now, 0, no_answer(name))
    _LOADS[key] = load
    return load


def _not_free_until_asked(platform: Any, peer: Any, words: str) -> None:
    """After a refusal: not free, and not asked again before the pace."""
    _LOADS[(id(platform), str(peer.id))] = _Load(CLOCK(), 0, words)


async def try_elsewhere(disp: Any, row: Any, busy: str) -> tuple[str | None, str]:
    """``row`` would be held because this PC is busy (``busy``, the
    dispatcher's sentence). Try the computers it may run on. Returns
    ``(assignment id, "")`` when it went (or is in flight) to one,
    ``(None, "")`` when another pass or a Cancel took the row first (nothing
    to hold), else ``(None, the held sentence)``. Never raises."""
    try:
        return await _try_elsewhere(disp, row, busy)
    except Exception:  # noqa: BLE001 — the pool never stops the queue
        log.warning("pool: task %s could not be offered to another computer", getattr(row, "id", "?"),
                    exc_info=True)
        return None, busy


async def _try_elsewhere(disp: Any, row: Any, busy: str) -> tuple[str | None, str]:
    p = disp.p
    where = where_of(row)
    if where == WHERE_HERE:
        return None, busy
    only_here = await asyncio.to_thread(_needs_this_pc, p, row)
    if only_here:
        return None, held_words([only_here])
    if await asyncio.to_thread(_from_another_computer, p, row):
        return None, busy
    peers, why = await asyncio.to_thread(_pool_peers, p, where)
    if not peers:
        return None, held_words([why])
    local_only = await disp._local_only_of(row, unknown=True)
    from ..providers.egress import private_host

    phrases: list[str] = []
    for peer in peers:
        if local_only and not private_host(str(peer.address or "")):
            phrases.append(off_network(peer.name))
            continue
        load = await _load_of(p, peer)
        if load.free <= 0:
            phrases.append(load.words or busy_too(peer.name))
            continue
        started, said, stop = await _send(disp, row, peer, local_only)
        if started:
            return started, ""
        if said is None:
            return None, ""
        phrases.append(said)
        if stop:
            return None, said
    return None, held_words(phrases)


def task_words(row: Any) -> str:
    """What travels: the task's own words (and why it was queued), nothing of
    the agent's job card."""
    task = str(getattr(row, "task", "") or "")
    reason = str(getattr(row, "reason", "") or "")
    return f"{task}\n\nWhy this was queued: {reason}" if reason else task


async def _send(disp: Any, row: Any, peer: Any, local_only: bool) -> tuple[str | None, str | None, bool]:
    """Claim ``row`` for ``peer``, open its answer room, send it. Returns
    ``(id, "", False)`` when it went; ``(None, None, False)`` when the claim
    was lost (nothing sent); ``(None, words, stop)`` when it was put back
    (``stop``: do not offer it to another computer now)."""
    p = disp.p
    store = disp.store
    name = str(peer.name)
    claimed = await asyncio.to_thread(store.claim_for_peer, row.id, peer.id, name)
    if claimed is None:
        return None, None, False
    token = str(claimed.claim_token or "")

    async def back(words: str, *, here: bool = False) -> tuple[None, str, bool]:
        await asyncio.to_thread(store.put_back, row.id, token, words, here=here)
        return None, words, here

    from ..agents.remote import RemoteAgentRegistry, note_accepted_in_room, open_handoff_room

    reg = RemoteAgentRegistry(p.engine)
    rec = await asyncio.to_thread(reg.get, name)
    if rec is None or not bool(getattr(rec, "enabled", True)):
        _not_free_until_asked(p, peer, no_way_back(name))
        return await back(no_way_back(name))
    text = task_words(row)
    room = await open_handoff_room(p, rec, text)
    room_id = str((room or {}).get("room_id") or "")
    if not room_id:
        _not_free_until_asked(p, peer, no_way_back(name))
        return await back(no_way_back(name))
    if await asyncio.to_thread(store.set_room, row.id, token, room_id) is None:
        return None, None, False  # cancelled meanwhile: nothing was sent
    kwargs = dict(room.get("kwargs") or {})
    # Queued work has no chat to ask a question in (41-b needs one).
    kwargs.pop("ask_back", None)
    kwargs.pop("local_only", None)
    if local_only:
        kwargs["local_only"] = True
    secret_name = str(getattr(rec, "secret_name", "") or "")
    secret = await asyncio.to_thread(p.secrets.get, secret_name) if secret_name else ""
    res = await reg.run(rec, text, lambda _n: secret, timeout_s=SEND_TIMEOUT_S, **kwargs)
    if res.get("ok") or res.get("kind") == "timeout":
        # Accepted (202); or no answer in time, so it may have it: either way
        # it stays running there and its answer (or the long wait) settles it.
        if res.get("ok") and res.get("accepted"):
            await note_accepted_in_room(p, room_id, name)
        elif res.get("ok"):
            # An answer at once (an older door): it is the answer.
            await finish_from_answer(p, room_id, name, "done", {}, str(res.get("result") or ""), [])
        load = _LOADS.get((id(p), str(peer.id)))
        if load is not None:
            load.free = max(0, load.free - 1)
            if load.free <= 0:
                load.words = busy_too(name)
        await _publish_started(disp, row, name)
        return str(row.id), "", False
    if res.get("status") == 409 and res.get("code") == "local_only":
        _not_free_until_asked(p, peer, local_only_refused(name))
        return await back(local_only_refused(name), here=True)
    if res.get("kind") == "unreachable":
        words = no_answer(name)
    else:
        words = not_taken(name, str(res.get("detail") or ""))
    _not_free_until_asked(p, peer, words)
    return await back(words)


async def _publish_started(disp: Any, row: Any, name: str) -> None:
    from ..core.events import EventType

    await disp._publish(
        EventType.ASSIGNMENT_STARTED,
        {"id": row.id, "assignee": row.assignee, "title": row.title, "ran_on": name},
    )


# --------------------------------------------------------------------------- #
# the answer coming home
# --------------------------------------------------------------------------- #


async def finish_from_answer(
    platform: Any,
    room_id: str,
    name: str,
    kind: str,
    ending: dict[str, Any],
    message: str,
    documents: list[str],
) -> bool:
    """The other computer's answer landed in ``room_id`` (the message-back
    door already checked its token and that it sits in that room). When the
    room is a queued task's that went to ``name`` and is still running there,
    the answer finishes it: done (with the verdict there), failed or stopped,
    the answer (masked, data) and its files kept on the row, and one
    ``assignment.finished``. Only ``kind: "done"`` finishes. True when a row
    was finished. Never raises."""
    if kind != "done" or not room_id:
        return False
    store = getattr(platform, "assignments", None)
    if store is None:
        return False
    try:
        row = await asyncio.to_thread(store.remote_for_room, room_id)
        if row is None:
            return False
        from ..agents.task_door import wire_ending
        from ..detections.redact import mask

        status, verdict = wire_ending((ending or {}).get("outcome")) or ("completed", None)
        said = " ".join(str((ending or {}).get("outcome_words") or "").split())
        text = str(mask(str(message or "")) or "")
        if status == "failed":
            error = said or _first_line(text) or f"It failed on {name}."
        elif status == "cancelled":
            error = f"Stopped on {name}."
        else:
            error = said
        done = await asyncio.to_thread(
            lambda: store.finish_remote(
                row.id, room_id=room_id, peer_name=name, ending=status, error=error,
                outcome=verdict, result=text, files=list(documents or []),
            )
        )
        if done is None:
            return False
        from ..core.events import EventType

        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            try:
                await bus.publish(
                    EventType.ASSIGNMENT_FINISHED,
                    {
                        "id": done.id,
                        "assignee": done.assignee,
                        "title": done.title,
                        "ok": status == "completed",
                        "error": done.last_error or "",
                        "status": done.status,
                        "outcome": verdict,
                        "ran_on": name,
                    },
                )
            except Exception:  # noqa: BLE001 — an event is never worth the answer
                log.debug("pool: finished event failed", exc_info=True)
        disp = getattr(platform, "assignment_dispatcher", None)
        if disp is not None:
            try:
                disp.wake()
            except Exception:  # noqa: BLE001
                pass
        return True
    except Exception:  # noqa: BLE001 — the room has the answer either way
        log.warning("pool: an answer from %s could not finish its task", name, exc_info=True)
        return False


def _first_line(text: str, limit: int = 200) -> str:
    for line in str(text or "").splitlines():
        words = " ".join(line.split())
        if words:
            return words[:limit]
    return ""


__all__ = [
    "WHERE_ANY", "WHERE_HERE", "WHERE_PEER", "LOAD_EVERY_S", "SEND_QUEUED_LABEL", "load_here",
    "try_elsewhere", "finish_from_answer", "may_travel", "is_remote_origin", "ran_on_words",
    "cancelled_here_words",
]
