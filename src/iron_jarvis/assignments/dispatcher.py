"""The assignment dispatcher — the job waits for the agent (v1.296.0).

One background loop, wired in the daemon lifespan exactly like
``_autonomy_loop``: a named task, ``_tick("dispatcher", ok, exc)`` per pass,
``loop_health["dispatcher"]``, cancelled at shutdown. Each pass
(:meth:`AssignmentDispatcher.tick`) walks the queued assignments in dispatch
order and, for each one, either HOLDS it with a plain sentence or STARTS it:

* held — the agent is paused or has used its allowance
  (``allowance.refusal_for``, the v1.295.0 door every other door asks), the
  agent already has a claimed/running assignment (one at a time per agent —
  an employee works one job at a time), or every ``max_concurrent_sessions``
  slot is busy (the orchestrator's ``_governed`` set, the same denominator
  ``spawn_managed`` parks on);
* started — ``claim_next`` (the CAS) → ``create_session`` with
  ``origin="assignment:<id>"`` and the roster name as ``agent_name`` (so the
  run is CREDITED to the agent and its allowance is charged) → ``start`` →
  ``spawn_managed`` with the dynamic definition, the way ``POST
  /agents/{name}/spawn`` with ``wait=false`` does it.

The END of the run is not this module's: ``Orchestrator._post_run_assignment``
reads ``session.origin`` at every finalize site (completed, failed,
cancelled) and calls ``store.finish``; this loop's ``sweep`` is the backstop
for a row whose session settled without the hook (a cancel stamped from a
foreign thread, a reconcile) — it reads the session row's status and
finishes the assignment to match.

Every DB call hops off the loop (``asyncio.to_thread``); the loop survives
any exception (logged + reported through ``_tick``) and keeps ticking; a
``stop`` event ends it; :meth:`wake` cuts the interval short so a job queued
by a route or the tool starts without waiting the full interval. Since
v1.333.0 a pass that found nothing queued and nothing live waits
``IDLE_INTERVAL_S`` (60 s) instead of 5 s — the wakes carry the latency.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from ..core.ids import utcnow
from . import pool as _pool
from .models import CLAIMED, RUNNING, AssignmentRecord
from .store import CUSTOM_PREFIX, AssignmentStore, decode_payload

log = logging.getLogger("iron_jarvis.assignments.dispatcher")

#: Seconds between passes when nothing wakes the loop.
DEFAULT_INTERVAL_S = 5.0
#: Seconds between passes when the last pass found NOTHING to do — no queued
#: row and no claimed/running one (v1.333.0). An empty queue cost two SELECTs
#: every 5 s all day; everything that can give this loop work wakes it
#: (a route or the tool queuing a job, an assignment's session ending), so the
#: long wait is only the backstop for a row that appeared some other way.
IDLE_INTERVAL_S = 60.0
#: A row stuck in ``claimed`` (no session row ever appeared) longer than this
#: is handed back to ``queued`` — the create→start window is milliseconds.
STALE_CLAIM_S = 300
#: The held sentences (the dashboard prints them verbatim).
HELD_BUSY = "{name} is busy with another queued task"
HELD_SLOTS = "every session slot is busy — waiting for one to free"
HELD_GONE = "{name} no longer exists — cancel this task or re-create the agent"
HELD_NO_ORCH = "the agent orchestrator is not ready yet"
#: Next leaps 46-b (review): an agent takes its queued tasks one at a time,
#: so while its first task is held for its account (Start anyway / Wait for
#: the reset) the tasks after it wait too, and their rows say so.
HELD_BEHIND = "Waits behind {title}, which waits for its account."
_BEHIND_HEAD = HELD_BEHIND.split("{", 1)[0]

TickHook = Callable[[str, bool, BaseException | None], None]


def _noop_tick(name: str, ok: bool, exc: BaseException | None = None) -> None:
    return None


class AssignmentDispatcher:
    """Turns queued assignments into governed background sessions."""

    def __init__(
        self,
        platform: Any,
        interval_s: float = DEFAULT_INTERVAL_S,
        *,
        tick: TickHook | None = None,
        idle_interval_s: float = IDLE_INTERVAL_S,
    ) -> None:
        self.p = platform
        self.interval_s = max(0.05, float(interval_s))
        self.idle_interval_s = max(self.interval_s, float(idle_interval_s))
        #: Whether the last pass found nothing queued and nothing live
        #: (v1.333.0) — the loop then waits ``idle_interval_s``. False until
        #: a pass proves it, so a failing pass keeps the short interval.
        self._idle = False
        #: Whether the last sweep saw a claimed/running row (or could not tell).
        self._saw_live = True
        #: The loop ``run_forever`` runs on (a foreign-thread ``wake`` hops to it).
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tick_hook: TickHook = tick or _noop_tick
        self._wake = asyncio.Event()
        #: One pass at a time (reviewer, v1.296.0): two overlapping passes
        #: both see an agent free, and the CAS re-pick hands the LOSER the
        #: agent's NEXT row — two sessions for one agent. The lock binds to
        #: the running loop on first use, like ``_wake``.
        self._tick_lock = asyncio.Lock()
        #: Background run tasks this dispatcher started (tests ``drain()``).
        self._inflight: set[asyncio.Task] = set()
        #: Next leaps 46-b: a queued task the look ahead moves to another
        #: account of its group, by assignment id: that account's row.
        self._moves: dict[str, dict[str, Any]] = {}
        #: Next leaps 46-b (review): the ids whose LAST look ahead held them
        #: for their account (the agent's later tasks wait behind them).
        self._forecast_held: set[str] = set()

    # -- seams ------------------------------------------------------------- #

    @property
    def store(self) -> AssignmentStore | None:
        return getattr(self.p, "assignments", None)

    @property
    def orchestrator(self) -> Any:
        return getattr(self.p, "orchestrator", None)

    def wake(self) -> None:
        """Dispatch now instead of at the next interval. Thread-safe (v1.333.0):
        the ``assign`` tool can run inside a schedule-fired run, whose loop is
        on APScheduler's thread — an ``asyncio.Event`` set from there would
        not wake this loop until its (now idle-length) wait ran out, so a
        foreign caller hands the set to the dispatcher's own loop."""
        try:
            loop = self._loop
            try:
                here = asyncio.get_running_loop()
            except RuntimeError:
                here = None
            if loop is not None and loop is not here and loop.is_running():
                loop.call_soon_threadsafe(self._wake.set)
            else:
                self._wake.set()
        except Exception:  # noqa: BLE001
            pass

    async def drain(self) -> None:
        """Await every run this dispatcher started (tests). Never spins on a
        run that finished just before (core/tasks)."""
        from ..core.tasks import drain_tasks

        await drain_tasks(self._inflight)

    # -- the loop ---------------------------------------------------------- #

    async def run_forever(self, stop: asyncio.Event) -> None:
        store = self.store
        self._loop = asyncio.get_running_loop()
        if store is not None:
            store.bind_loop(self._loop)
        try:
            while not stop.is_set():
                # Cleared BEFORE the pass (v1.333.0): a job queued while the
                # pass runs keeps its wake, so the next wait returns at once
                # instead of sleeping out an idle minute on a stale "empty".
                self._wake.clear()
                try:
                    await self.tick()
                    self._tick_hook("dispatcher", True, None)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — a pass must never kill the loop
                    log.exception("assignment dispatch pass failed")
                    self._tick_hook("dispatcher", False, exc)
                    self._idle = False
                await self._sleep(
                    stop, self.idle_interval_s if self._idle else self.interval_s
                )
        finally:
            self._loop = None
            if store is not None:
                store.bind_loop(None)

    async def _sleep(self, stop: asyncio.Event, timeout: float) -> None:
        """Wait up to ``timeout`` for a wake or the stop (a seam: tests drive
        the loop on a counted fake clock)."""
        waiters = [
            asyncio.create_task(self._wake.wait()),
            asyncio.create_task(stop.wait()),
        ]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waiters:
                if not w.done():
                    w.cancel()

    async def requeue_lost_at_boot(self, live_session_ids: set[str] | None = None) -> list[dict]:
        """Boot: every claimed/running row without a live session goes back
        to ``queued``; ONE ``assignment.requeued`` event when any did."""
        store = self.store
        if store is None:
            return []
        rows = await asyncio.to_thread(store.requeue_lost, set(live_session_ids or ()))
        if rows:
            from ..core.events import EventType

            await self._publish(
                EventType.ASSIGNMENT_REQUEUED,
                {"count": len(rows), "ids": [r.id for r in rows]},
            )
        return [{"id": r.id, "assignee": r.assignee, "title": r.title} for r in rows]

    # -- one pass ---------------------------------------------------------- #

    async def tick(self) -> dict[str, Any]:
        """One dispatch pass. Returns ``{"started": [...], "held": n, "swept": n}``.
        Serialized: a pass that overlaps another waits for it."""
        async with self._tick_lock:
            return await self._tick_once()

    async def _tick_once(self) -> dict[str, Any]:
        result: dict[str, Any] = {"started": [], "held": 0, "swept": 0}
        self._idle = False
        store = self.store
        if store is None:
            return result
        result["swept"] = await self.sweep()
        orch = self.orchestrator
        queued = await asyncio.to_thread(store.queued)
        if not queued:
            # Nothing waiting; and with nothing claimed/running either, no
            # session end is due to free anything — the long wait is safe.
            self._idle = not self._saw_live
            return result
        if orch is None:
            for row in queued:
                await asyncio.to_thread(store.hold, row.id, HELD_NO_ORCH)
            result["held"] = len(queued)
            return result
        #: Agents handled THIS pass — one start per agent per tick, and the
        #: rest of its queue holds behind it.
        seen: set[str] = set()
        #: Next leaps 46-b (review): agent -> the words its later tasks wait
        #: in, while its first task is held for its account ("" otherwise).
        behind: dict[str, str] = {}
        #: Next leaps 42-b (review): agents whose first task waits because
        #: THIS PC is busy. Their later tasks that may run elsewhere are
        #: offered to the other computers in the same pass (a task for this
        #: PC only at the head of the queue never keeps them waiting).
        busy_here: set[str] = set()
        for row in queued:
            if row.assignee in seen:
                if row.assignee in busy_here and _pool.may_travel(row):
                    await self._later_elsewhere(row, result)
                    continue
                await self._behind(row, behind.get(row.assignee, ""))
                continue
            seen.add(row.assignee)
            self._forecast_held.discard(row.id)
            reason = await self._hold_reason(row)
            if reason and row.id in self._forecast_held:
                behind[row.assignee] = HELD_BEHIND.format(title=_quoted_title(row))
            if reason and self._busy_here(row, reason):
                busy_here.add(row.assignee)
            if reason and self._busy_here(row, reason) and _pool.may_travel(row):
                # Next leaps 42-b: this PC is busy, and the task may run on
                # another of your computers: the one that is free takes it
                # (``assignments/pool``), else it is held in words that say
                # where else it may run and why it did not.
                went, reason = await _pool.try_elsewhere(self, row, reason)
                if went:
                    result["started"].append(went)
                    continue
                if not reason:
                    continue  # taken by a Cancel or another pass: nothing to hold
            if reason:
                await asyncio.to_thread(store.hold, row.id, reason)
                result["held"] += 1
                continue
            started = await self._start(row.assignee)
            if started:
                result["started"].append(started)
        return result

    async def _later_elsewhere(self, row: AssignmentRecord, result: dict[str, Any]) -> None:
        """Next leaps 42-b (review): a later task of an agent whose first task
        waits because this PC is busy, and that may run elsewhere. Its own
        hold reason first (its allowance, its model, Emergency stop: the
        first task's rules, never skipped); only "this PC is busy" lets it
        go to a free computer (``pool.try_elsewhere``, paced per computer as
        for the first). Else it is held in its own words."""
        store = self.store
        reason = await self._hold_reason(row)
        if not reason:
            # This PC freed up since the first task's read: the next pass
            # starts the agent's tasks here, in order.
            return
        if self._busy_here(row, reason):
            went, reason = await _pool.try_elsewhere(self, row, reason)
            if went:
                result["started"].append(went)
                return
            if not reason:
                return  # taken by a Cancel or another pass: nothing to hold
        await asyncio.to_thread(store.hold, row.id, reason)
        result["held"] += 1

    @staticmethod
    def _busy_here(row: AssignmentRecord, reason: str) -> bool:
        """Is ``reason`` "this PC is busy" (the agent is busy with another
        task here, or every session slot is) — the only holds another
        computer may answer (next leaps 42-b)? Emergency stop, an allowance,
        a gone agent and an account's look ahead are never sent elsewhere."""
        return reason in (HELD_SLOTS, HELD_BUSY.format(name=row.assignee))

    async def _behind(self, row: AssignmentRecord, words: str) -> None:
        """Next leaps 46-b (review): a later task of an agent whose first task
        is held for its account says it waits behind it; once that hold is
        over, the words go (only these words: another held reason stays).
        Never raises."""
        try:
            now = str(row.held_reason or "")
            if words and now != words:
                await asyncio.to_thread(self.store.hold, row.id, words)
            elif not words and now.startswith(_BEHIND_HEAD):
                await asyncio.to_thread(self.store.hold, row.id, "")
        except Exception:  # noqa: BLE001 — words on a row never stop the queue
            log.debug("assignment waits-behind words failed", exc_info=True)

    async def sweep(self) -> int:
        """Finish rows whose session already ended without the hook; hand a
        stale ``claimed`` row (no session ever started) back to the queue."""
        store = self.store
        orch = self.orchestrator
        if store is None:
            return 0
        swept = 0
        self._saw_live = True  # unknown until the read answers
        try:
            live = await asyncio.to_thread(store.list, None, None, (CLAIMED, RUNNING), 200)
        except Exception:  # noqa: BLE001
            log.debug("sweep read failed", exc_info=True)
            return 0
        self._saw_live = bool(live)
        if not live:
            return 0
        from ..core.models import SessionStatus

        now = utcnow()
        for row in live:
            try:
                if str(getattr(row, "remote_peer", "") or ""):
                    # Next leaps 42-b: running on another computer, with no
                    # session here. Its answer settles it; past the long wait
                    # with none, it fails in words.
                    swept += await self._end_remote_wait(row)
                    continue
                if row.status == CLAIMED or not row.session_id:
                    stamp = row.claimed_at or row.updated_at or row.created_at
                    if stamp is not None and stamp.tzinfo is None:
                        from datetime import timezone

                        stamp = stamp.replace(tzinfo=timezone.utc)
                    if stamp is not None and (now - stamp).total_seconds() > STALE_CLAIM_S:
                        rows = await asyncio.to_thread(
                            store.requeue_lost, set(getattr(orch, "_running", {}) or {})
                        )
                        swept += len(rows)
                    continue
                if orch is None:
                    continue
                session = await asyncio.to_thread(orch.get_session, row.session_id)
                if session is None:
                    await asyncio.to_thread(
                        store.finish, row.id, False, "its session row is gone"
                    )
                    swept += 1
                    continue
                status = session.status
                if status in (SessionStatus.ACTIVE, SessionStatus.QUEUED):
                    continue
                if status is SessionStatus.CANCELLED:
                    # Stopped from outside (the sessions route, a foreign
                    # thread): cancelled, not a failure strike.
                    await asyncio.to_thread(store.cancel, row.id)
                    swept += 1
                    continue
                ok = status is SessionStatus.COMPLETED
                error = "" if ok else _first_line(getattr(session, "summary", "") or "")
                # v1.503.0 (north-star 3.4): the session's verdict, as the
                # orchestrator's hook passes it.
                await asyncio.to_thread(
                    store.finish, row.id, ok, error,
                    outcome=getattr(session, "outcome", None),
                )
                swept += 1
            except Exception:  # noqa: BLE001 — one bad row must not stop the sweep
                log.debug("sweep of %s failed", row.id, exc_info=True)
        return swept

    async def _end_remote_wait(self, row: AssignmentRecord) -> int:
        """Next leaps 42-b: a task sent to another computer whose answer has
        not come within ``threads.REMOTE_REPORT_LIMIT_S`` (the clock is
        ``task_door.now_for``) fails with the remote wait's own words. 1 when
        it ended."""
        from datetime import timedelta, timezone

        from ..agents.task_door import now_for
        from ..agents.threads import REMOTE_REPORT_LIMIT_S, not_reported_words

        started = row.started_at
        if started is None:
            return 0
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        cutoff = now_for(self.p) - timedelta(seconds=REMOTE_REPORT_LIMIT_S)
        if started > cutoff:
            return 0
        words = not_reported_words(str(row.ran_on or "the other computer"), paired=True)
        done = await asyncio.to_thread(self.store.end_remote_wait, row.id, cutoff, words)
        if done is None:
            return 0
        from ..core.events import EventType

        await self._publish(
            EventType.ASSIGNMENT_FINISHED,
            {"id": done.id, "assignee": done.assignee, "title": done.title, "ok": False,
             "error": done.last_error or "", "status": done.status, "ran_on": str(row.ran_on or "")},
        )
        return 1

    # -- helpers ----------------------------------------------------------- #

    async def _hold_reason(self, row: AssignmentRecord) -> str:
        """``""`` when ``row`` may start now, else the sentence to hold it with."""
        # EMERGENCY STOP (v1.351.0, G13): HOLD the job with the sentence; never
        # claim it and let create_session refuse it — that path FAILS the row
        # and counts a strike (3 = blocked), so every queued job would be lost
        # to "failed" until the user pressed Retry on each one.
        stop = getattr(self.orchestrator, "emergency_stop_reason", None)
        if callable(stop):
            reason = stop(f"assignment:{row.id}")
            if reason:
                return reason
        store = self.store
        name = row.assignee
        record = None
        if name.casefold().startswith(CUSTOM_PREFIX):
            registry = getattr(self.p, "agents_registry", None)
            slug = name[len(CUSTOM_PREFIX):]
            record = (
                await asyncio.to_thread(registry.get, slug) if registry is not None else None
            )
            if record is None:
                return HELD_GONE.format(name=name)
            from ..agents import allowance

            refusal = await asyncio.to_thread(allowance.refusal_for, record, self.p.engine)
            if refusal:
                return refusal
            # A MODEL TEAM MEMBER (v1.395.0, the Phase 5 review's open item):
            # the doors' rules, here too — its account must be one the user's
            # groups allow, Local only work never starts a member whose model
            # leaves the network, and a job naming ANOTHER model than the
            # member runs on is said, never swapped. HELD with the sentence
            # (never claimed: a refused start would count a strike).
            from ..agents import model_team as _mt

            if _mt.runs_elsewhere(record):
                payload = decode_payload(row.payload_json)
                why = await asyncio.to_thread(
                    _mt.queued_refusal,
                    self.p,
                    record,
                    provider=str(payload.get("provider") or ""),
                    model=str(payload.get("model") or ""),
                    local_only=await self._local_only_of(row),
                    # v1.395.0 review: a task an AGENT queued (assign_work)
                    # is a model handing out work — under the pay-per-use
                    # limit; one the user queued is theirs to spend on. And
                    # it is a piece of THAT agent's work: its account stays in
                    # that work's account group.
                    by_model=str(getattr(row, "source", "") or "").startswith("agent:"),
                    scope=_agent_scope(row),
                )
                if why:
                    return why
            elif _mt.has_own_account(record):
                # v1.424.0 (review): a custom agent NOT on the team that names
                # an account of its own runs on THAT account now (below) —
                # the account rule's refusal (another account group than the
                # work's) HOLDS the job in words, as for a member.
                why = await asyncio.to_thread(_mt.account_refusal, self.p, record)
                if why:
                    return why
        live = await asyncio.to_thread(store.live_for, name)
        if live:
            return HELD_BUSY.format(name=name)
        orch = self.orchestrator
        try:
            limit = int(getattr(self.p.config, "max_concurrent_sessions", 0) or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit > 0 and len(getattr(orch, "_governed", ()) or ()) >= limit:
            return HELD_SLOTS
        if record is not None:
            # Next leaps 46-b (R3.31): would it run its account out? Held with
            # the sentence for the user's Start anyway / Wait for the reset, or
            # started on another account of its group (said on its row).
            held = await self._forecast_hold(row, record)
            if held:
                return held
        return ""

    async def _forecast_hold(self, row: AssignmentRecord, record: Any) -> str:
        """Next leaps 46-b: the look ahead for a custom agent's queued task
        (``providers/forecast.decide_queued``, the rule the night shift uses).
        "" when it may start (a move is remembered for :meth:`_start`); else
        the held sentence. Never raises ("")."""
        from ..providers import forecast as F
        from .store import forecast_of

        store = self.store
        try:
            local_only = await self._local_only_of(row)
            plan = await asyncio.to_thread(_forecast_plan, self.p, row, record, local_only)
            kept = forecast_of(row)  # what this pass READ
            if plan.keep is not None and store is not None:
                # Review 4: written only over the hold this pass read. A press
                # (or an Undo) that landed since is kept, nothing starts on
                # this pass's view of it, and the row says what the press does
                # (the next pass decides with it). Nothing but this serialized
                # tick clears a hold here, so a refused write finds one.
                wrote = await asyncio.to_thread(store.set_forecast, row.id, plan.keep, expect=kept)
                if wrote is None:
                    self._moves.pop(row.id, None)
                    fresh = await asyncio.to_thread(store.get, row.id)
                    return self._held_words(forecast_of(fresh) if fresh is not None else {}, row.id)
            if plan.kind in (F.HOLD, F.SKIP):
                self._moves.pop(row.id, None)
                return self._held_words(plan.keep if plan.keep else kept, row.id)
            if plan.kind == F.MOVE and plan.move_to:
                self._moves[row.id] = dict(plan.move_to)
            else:
                self._moves.pop(row.id, None)
        except Exception:  # noqa: BLE001 — a look ahead never stops the queue
            log.debug("assignment look ahead failed", exc_info=True)
        return ""

    def _held_words(self, kept: dict[str, Any], row_id: str) -> str:
        """A held task's reason: its sentence, its read said as a clock time
        (review 3: never a stale age), then what happens next
        (``forecast.held_words``); "" for a task that is not held."""
        from ..providers import forecast as F

        said = str(F.shown(kept).get("words") or "") if kept.get("held") is True else ""
        words = " ".join(p for p in (said, F.held_words(kept)) if p)
        if words:
            self._forecast_held.add(row_id)
        return words

    async def _local_only_of(self, row: AssignmentRecord, *, unknown: bool = False) -> bool:
        """Was this job queued inside Local only work: its own mark (H-1
        review 4: ``payload_local_only``, stamped by ``assign_work``, kept by
        a Retry), or a Local only run queued it (``source ==
        "agent:<session>"`` and that run is Local only)? Off the loop.
        ``unknown`` is the answer when that run cannot be read: False for a
        run here, True where it decides whether the task may go to a computer
        off your network (next leaps 42-b review 2: ``pool._try_elsewhere``)."""
        if payload_local_only(row):
            return True
        src = str(getattr(row, "source", "") or "")
        if not src.startswith("agent:"):
            return False
        try:
            from ..agents.orchestrator import inherited_local_only

            parent = await asyncio.to_thread(self.orchestrator.get_session, src[len("agent:"):])
            return bool(inherited_local_only(parent))
        except Exception:  # noqa: BLE001
            return unknown

    async def _start(self, assignee: str) -> str | None:
        """Claim the agent's top job and run it. Returns the assignment id
        started, or None when the claim was lost or the row failed to start."""
        store = self.store
        orch = self.orchestrator
        row = await asyncio.to_thread(store.claim_next, assignee)
        if row is None:
            return None
        from ..core.events import EventType
        from ..core.models import AgentType
        from ..agents.types import get_agent_definition

        payload = decode_payload(row.payload_json)
        registry = getattr(self.p, "agents_registry", None)
        try:
            definition = None
            record = None
            if assignee.casefold().startswith(CUSTOM_PREFIX):
                slug = assignee[len(CUSTOM_PREFIX):]
                if registry is not None:  # both are SQLite reads — off the loop
                    definition = await asyncio.to_thread(registry.definition, slug)
                    record = await asyncio.to_thread(registry.get, slug)
                if definition is None or record is None:
                    raise RuntimeError(HELD_GONE.format(name=assignee))
                if definition.type is AgentType.SUPERVISOR:
                    raise RuntimeError(
                        f"{assignee} is based on the supervisor and cannot take a queued task"
                    )
                agent_type = definition.type
            else:
                agent_type = AgentType(assignee)
                if agent_type is AgentType.SUPERVISOR:
                    raise RuntimeError("the supervisor cannot take a queued task")
                get_agent_definition(agent_type)  # existence check
            workspace_root = str(payload.get("workspace_root") or "").strip() or None
            if workspace_root:
                from ..core.fs_policy import usable_workspace_root

                if not await asyncio.to_thread(usable_workspace_root, workspace_root):
                    raise RuntimeError(
                        "workspace_root must be an existing, absolute, non-protected "
                        f"folder this app may write in: {workspace_root}"
                    )
            provider = str(payload.get("provider") or "").strip() or (
                getattr(record, "provider", "") or None
            )
            model = str(payload.get("model") or "").strip() or (
                getattr(record, "model", "") or None
            )
            # v1.395.0: a MODEL TEAM MEMBER runs on ITS OWN model — that
            # provider's default when it names none (``model_team.
            # pinned_model``, the doors' rule; a job naming another model was
            # held by ``_hold_reason``), and its run is HELD there below.
            from ..agents import model_team as _mt

            _member = record if _mt.runs_elsewhere(record) else None
            if _member is not None:
                provider = str(_member.provider or "").strip() or None
                model = _mt.pinned_model(self.p, _member) or None
            allow_tools = payload.get("allow_tools")
            if not isinstance(allow_tools, list):
                allow_tools = None
            max_steps = payload.get("max_steps")
            if max_steps is None:
                max_steps = getattr(record, "max_steps", None)
            task = row.task
            if row.reason:
                task = f"{task}\n\nWhy this was assigned: {row.reason}"
            # TRUST (v1.298.0): the assignment row carries nothing new. A job
            # an AGENT queued (``source == "agent:<session id>"``) inherits
            # that parent's posture when the parent is low — trust flows
            # down, never up; a user-queued or retried row is full.
            _trust, _trust_reason = None, ""
            _tainted_at = None
            # v1.332.0: a local-only parent's job stays local. H-1 review 4:
            # and a job queued inside Local only work carries its own mark
            # (a Local only CHAT's ``assign_work``: "agent:chat" is no run
            # the parent read below can find). Only ever ON.
            _local_only = payload_local_only(row)
            _src = str(getattr(row, "source", "") or "")
            if _src.startswith("agent:"):
                from ..agents.orchestrator import (
                    inherited_local_only,
                    inherited_tainted_at,
                    inherited_trust,
                )

                # Off the loop, like every other store/DB read in this file.
                _parent = await asyncio.to_thread(orch.get_session, _src[len("agent:"):])
                _trust, _trust_reason = inherited_trust(_parent)
                _tainted_at = inherited_tainted_at(_parent)
                _local_only = _local_only or bool(inherited_local_only(_parent))
            session = await orch.create_session(
                task,
                agent_type,
                provider=provider or None,
                model=model or None,
                project_id=(row.project_id or None),
                allow_tools=allow_tools,
                workspace_root=workspace_root,
                origin=f"assignment:{row.id}",
                max_steps=max_steps,
                agent_name=assignee,
                approval_mode=str(getattr(record, "approval_mode", "") or "") or None,
                trust=_trust,
                trust_reason=_trust_reason,
                tainted_at=_tainted_at,
                **({"options": {"local_only": True}} if _local_only else {}),
            )
        except Exception as exc:  # noqa: BLE001 — a job that cannot start FAILS, honestly
            log.warning("assignment %s could not start: %s", row.id, exc)
            await asyncio.to_thread(store.finish, row.id, False, f"could not start: {exc}")
            return None
        await asyncio.to_thread(store.start, row.id, session.id)
        await self._publish(
            EventType.ASSIGNMENT_STARTED,
            {
                "id": row.id,
                "assignee": assignee,
                "session_id": session.id,
                "title": row.title,
            },
            session_id=session.id,
        )
        moved = self._moves.pop(row.id, None)
        if _member is not None:
            # v1.395.0: the member's model HELD and its account pinned for the
            # whole run — entered INSIDE the run's own task, so a run the
            # governor parks and promotes later keeps it.
            # Next leaps 46-b: on the account of its group the look ahead
            # moved it to, when it did (said on its row).
            run = _mt.run_as_member(
                self.p, _member, lambda: orch.run_session(session.id, definition=definition),
                scope=_agent_scope(row),
                **({"pin": _moved_pin(moved)} if moved else {}),
            )
        elif record is not None and _mt.has_own_account(record):
            # v1.424.0 (review): a custom agent NOT on the team that names an
            # account of its own runs on THAT account (``member_scope``'s
            # own-account pin, entered in the run's own task like a member's)
            # — before, a queued job leased Iron-Proxy's first free account.
            run = _mt.run_as_member(
                self.p, record, lambda: orch.run_session(session.id, definition=definition),
            )
        else:
            run = orch.run_session(session.id, definition=definition)
        task_obj = orch.spawn_managed(session.id, run)
        if task_obj is not None:
            self._inflight.add(task_obj)
            task_obj.add_done_callback(self._inflight.discard)
        else:
            # Parked by the governor (its row says QUEUED — still ours) or
            # refused (draining / already terminal): the sweep settles the
            # latter from the session row's own status.
            refreshed = await asyncio.to_thread(orch.get_session, session.id)
            if refreshed is not None and str(getattr(refreshed.status, "value", refreshed.status)) not in (
                "active", "queued",
            ):
                await asyncio.to_thread(
                    store.finish, row.id, False, "the run was refused before it started"
                )
                return None
        return row.id

    async def _publish(self, type_: str, payload: dict, session_id: str | None = None) -> None:
        bus = getattr(self.p, "event_bus", None)
        if bus is None:
            return
        try:
            result = bus.publish(type_, payload, session_id=session_id)
            if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
                await result
        except TypeError:
            result = bus.publish(type_, payload)
            if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
                await result
        except Exception:  # noqa: BLE001 — an event is never worth a pass
            log.debug("assignment publish failed", exc_info=True)


def payload_local_only(row: Any) -> bool:
    """H-1 review 4: the job's own Local only mark (``payload.local_only``,
    which ``assign_work`` stamps inside Local only work and a Retry copies).
    Only ``True`` counts; anything else (absent, false, unreadable) leaves
    the job as its source says. Never raises."""
    try:
        return decode_payload(getattr(row, "payload_json", None)).get("local_only") is True
    except Exception:  # noqa: BLE001
        return False


def _forecast_plan(platform: Any, row: Any, record: Any, local_only: bool) -> Any:
    """Next leaps 46-b: ``providers/forecast.decide_queued`` for one queued
    task of a custom agent: the account it would start on is its OWN (the
    user's pick: never moved) or, for a model team member with none, the
    account the team's rules give it in the work's group (may move inside
    that group only). The need is the agent's own last runs. Local only work
    runs on no subscription account: nothing is looked at. BLOCKING."""
    from ..agents import model_team as _mt
    from ..providers import forecast as F
    from .store import forecast_of

    kept = forecast_of(row)
    if local_only:
        return F.Decision(keep={} if kept else None)

    def look() -> Any:
        account, picked, subscription = _mt.queued_account(platform, record, _agent_scope(row))
        if not account:
            return (F.UNKNOWN if subscription else F.FITS), None
        need = F.need(getattr(platform, "engine", None), F.KIND_AGENT, str(getattr(row, "assignee", "") or ""))
        return F.assess(platform, need, account, may_move=not picked)

    return F.decide_queued(kept, look, F.now_local())


def _moved_pin(to: dict[str, Any]) -> Any:
    from ..iron_proxy.pin import AccountPin

    return AccountPin(profile_id=str(to.get("id") or ""), ij_provider=str(to.get("provider") or ""),
                      title=str(to.get("name") or ""))


def _quoted_title(row: Any) -> str:
    """A queued task's title in quotes, cut to 60 characters."""
    words = " ".join(str(getattr(row, "title", "") or getattr(row, "task", "") or "").split())
    return "“" + (words if len(words) <= 60 else words[:59] + "…") + "”"


def _agent_scope(row: Any) -> str:
    """v1.395.0 review: the WORK a task an agent queued belongs to — the
    queuing agent's own session (``source == "agent:<session>"``); "" for a
    task the user (or anything else) queued: its own piece of work."""
    src = str(getattr(row, "source", "") or "")
    return src[len("agent:"):] if src.startswith("agent:") else ""


def _first_line(text: str, limit: int = 200) -> str:
    for line in str(text or "").splitlines():
        words = " ".join(line.split())
        if words:
            return words[:limit]
    return ""
