"""Native Swarm runtime for Chat › Code (v1.805.0).

Coordinates one Lead (``coordinator``) and persistent wakeable workers
(``doer-*``, ``rev-*``, ``researcher-*``, ``integrator-*``) over a shared
atomic :class:`~iron_jarvis.harness.swarm_board.SwarmBoard`.

Design invariants:

* **Strict model binding (North Star #2).** Every worker is bound exclusively
  to one of the user's chosen :class:`~iron_jarvis.harness.team.SessionTeam`
  model seats. Never falls back to an unchosen provider, never uses the demo
  model in production seat resolution, and strictly enforces ``local_only=True``
  (refusing any off-network seat).
* **Persistent wakeable workers (0 tokens while parked).** Each spawned worker
  keeps its conversation history across wakeups, executes through the optional
  ``stream_scheduler`` (transitioning ``stream_state`` cleanly across
  ``queued`` -> ``active`` -> ``idle``), posts its result, and parks at
  ``state="waiting"`` on :meth:`SwarmBoard.wait_for_mention` — enabling direct
  peer bounces (``doer-1 <-> rev-1``) WITHOUT waking the Lead until someone
  mentions ``@coordinator`` or ``@all``.
* **Zero-LLM deterministic stall watcher.** Uses event/timeout waiting
  (:meth:`SwarmBoard.wait_for_activity`, ZERO bare ``asyncio.sleep``) to detect
  when all live workers are parked with an unanswered ``@mention`` and posts a
  single ``[stall]`` wakeup automatically (0 model tokens).
* **Clean cancellation & worktree teardown.** :meth:`SwarmSession.close`
  cancels all workers and the stall watcher, removes any leftover temporary
  ``ij/swarm/...`` worktrees, sets ``live=False``, and flushes the final
  snapshot to disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from .branches import (
    GitRefused,
    WorkerWorktree,
    cleanup_worker_worktree,
    create_worker_worktree,
    merge_worker_worktree,
)
from .swarm_board import (
    SwarmBoard,
    clean_text,
    group_prefix,
)
from .team import SessionTeam

log = logging.getLogger(__name__)

#: Roles that can be spawned as persistent swarm workers (never ``lead`` / ``coordinator``).
SPAWNABLE_ROLES: tuple[str, ...] = ("doer", "reviewer", "researcher", "integrator")
_SPAWNABLE_ROLES_SET: frozenset[str] = frozenset(SPAWNABLE_ROLES)

#: Strict worker roster name (matches swarm worker rules).
_WORKER_NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_RESERVED_NAMES: frozenset[str] = frozenset({
    "all", "coordinator", "monitor",
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

#: Default ceiling on concurrent workers in one swarm turn.
MAX_SWARM_WORKERS = 16
#: Default ceiling on wakeups per worker in one swarm turn (prevents infinite ping-pong).
DEFAULT_MAX_WORKER_WAKEUPS = 16
#: Default stall watcher inactivity window (seconds).
DEFAULT_STALL_TIMEOUT_S = 90.0


class SwarmRefused(ValueError):
    """A Swarm action refused cleanly in one plain sentence."""


@dataclass(frozen=True)
class ModelSeat:
    """One user-chosen model seat from the session's :class:`SessionTeam`."""

    seat_id: str
    role_kind: Literal["lead", "worker", "reviewer"]
    member_name: str
    provider: str
    model: str
    label: str = ""
    on_this_network: bool = True
    account: str = ""
    endpoint_key: str = ""
    max_streams: int = 1


@runtime_checkable
class StreamSchedulerProtocol(Protocol):
    """Protocol compatible with Track 1's ``providers/stream_scheduler.py`` and
    Stage 1 mock schedulers."""

    def acquire(self, *args: Any, **kwargs: Any) -> AbstractAsyncContextManager[Any]: ...


@dataclass
class WorkerStepRequest:
    """Context delivered to ``run_worker_step`` for one worker wakeup."""

    worker_name: str
    swarm_role: str
    seat: ModelSeat
    workspace: Path
    worktree_branch: str
    brief: str
    inbox: list[dict[str, Any]]
    history: list[dict[str, Any]]
    step_index: int
    session_id: str
    board: SwarmBoard
    swarm: "SwarmSession"
    stream_lease: Any = None


@dataclass
class WorkerStepResult:
    """Outcome returned by ``run_worker_step`` after one worker wakeup."""

    ok: bool = True
    post_text: str = ""
    posted_directly: bool = False
    done: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    cache_pct: float | None = None
    steps: int = 1
    error: str = ""
    history_delta: list[dict[str, Any]] = field(default_factory=list)
    mentions_only: bool = True


WorkerStepRunner = Callable[[WorkerStepRequest], Awaitable[WorkerStepResult]]


@dataclass
class SwarmWorker:
    """Runtime record for one persistent worker inside a :class:`SwarmSession`."""

    name: str
    swarm_role: str
    seat: ModelSeat
    brief: str
    workspace: Path
    child_session_id: str
    initial_since: int
    worktree: WorkerWorktree | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    state: str = "waiting"
    stream_state: str = "idle"
    stream_note: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cache_pct: float | None = None
    steps: int = 0
    step_count: int = 0
    posts_made: int = 0
    step_posted_done: bool = False
    failed: bool = False
    last_read_seq: int = 0
    mentions_only: bool = True
    merged: bool = False
    retired: bool = False
    worker_task: asyncio.Task[None] | None = None


# --------------------------------------------------------------------------- #
# ContextVars (matching SESSION_TEAM / HELPER_PARENT conventions)
# --------------------------------------------------------------------------- #

ACTIVE_SWARM: ContextVar["SwarmSession | None"] = ContextVar("ij_active_swarm", default=None)
ACTIVE_SWARM_ACTOR: ContextVar[str] = ContextVar("ij_active_swarm_actor", default="coordinator")


def current_swarm() -> "SwarmSession | None":
    try:
        return ACTIVE_SWARM.get()
    except Exception:  # noqa: BLE001
        return None


def set_swarm(session: "SwarmSession | None") -> Token["SwarmSession | None"]:
    return ACTIVE_SWARM.set(session)


def reset_swarm(token: Token["SwarmSession | None"]) -> None:
    try:
        ACTIVE_SWARM.reset(token)
    except (ValueError, LookupError):
        ACTIVE_SWARM.set(None)


def current_actor() -> str:
    try:
        return str(ACTIVE_SWARM_ACTOR.get() or "coordinator")
    except Exception:  # noqa: BLE001
        return "coordinator"


def set_actor(name: str) -> Token[str]:
    return ACTIVE_SWARM_ACTOR.set(str(name or "coordinator"))


def reset_actor(token: Token[str]) -> None:
    try:
        ACTIVE_SWARM_ACTOR.reset(token)
    except (ValueError, LookupError):
        ACTIVE_SWARM_ACTOR.set("coordinator")


# --------------------------------------------------------------------------- #
# Building validated ModelSeats from SessionTeam (Stage 2 helper)
# --------------------------------------------------------------------------- #


def seats_from_team(
    platform: Any,
    team: SessionTeam,
    *,
    lead_provider: str,
    lead_model: str,
    local_only: bool = False,
) -> list[ModelSeat]:
    """Resolve the user's :class:`SessionTeam` into strict :class:`ModelSeat`
    entries. Refuses the demo model (``mock``), any peer model no longer shared
    by a paired computer (``egress.peer_gone_name``), and any off-network model
    when ``local_only=True``. BLOCKING (registry reads)."""
    from ..agents import model_team as MT
    from ..providers import egress
    from ..providers.failure_words import peer_gone_words
    from . import swarm_runtime as SR
    from . import team as T

    provs = getattr(platform, "providers", None)
    cfg = getattr(platform, "config", None)
    seats: list[ModelSeat] = []

    raw_entries: list[tuple[str, str, str, str, str, str]] = []
    lp = str(lead_provider or "").strip()
    lm = str(lead_model or "").strip()
    if lp:
        if lp.lower() == "mock":
            raise SwarmRefused("The demo model cannot lead a Swarm session.")
        raw_entries.append(("lead", "lead", "coordinator", lp, lm, ""))

    reg = getattr(platform, "agents_registry", None)
    for wname in team.workers:
        rec = reg.get(wname) if reg is not None else None
        if rec is None:
            raise SwarmRefused(f"Team worker '{wname}' is not in the model team registry.")
        prov = str(getattr(rec, "provider", "") or "").strip()
        mod = str(MT.pinned_model(platform, rec) or "").strip()
        if not prov or prov.lower() == "mock":
            raise SwarmRefused(f"Team worker '{wname}' has no real provider configured.")
        acct = str(getattr(rec, "account", "") or "").strip()
        raw_entries.append((f"worker:{wname}", "worker", wname, prov, mod, acct))

    if team.reviewer:
        rec = reg.get(team.reviewer) if reg is not None else None
        if rec is None:
            raise SwarmRefused(f"Team reviewer '{team.reviewer}' is not in the model team registry.")
        prov = str(getattr(rec, "provider", "") or "").strip()
        mod = str(MT.pinned_model(platform, rec) or "").strip()
        if not prov or prov.lower() == "mock":
            raise SwarmRefused(f"Team reviewer '{team.reviewer}' has no real provider configured.")
        acct = str(getattr(rec, "account", "") or "").strip()
        raw_entries.append((f"reviewer:{team.reviewer}", "reviewer", team.reviewer, prov, mod, acct))

    for seat_id, role_kind, member_name, prov, mod, acct in raw_entries:
        gone = egress.peer_gone_name(prov, provs)
        if gone:
            raise SwarmRefused(peer_gone_words(gone))
        try:
            on_net = bool(egress.stays_on_this_network(prov, provs, cfg, mod))
        except Exception:  # noqa: BLE001
            on_net = False
        if local_only and not on_net:
            if role_kind == "lead":
                raise SwarmRefused(f"Lead model {prov}/{mod} leaves this network, which Local only refuses.")
            raise SwarmRefused(
                f"Team {role_kind} '{member_name}' ({prov}/{mod}) leaves this network, which Local only refuses."
            )
        ep_key, max_st = SR.resolve_seat_streams(platform, prov, mod, on_this_network=on_net)
        seats.append(
            ModelSeat(
                seat_id=seat_id,
                role_kind=role_kind,
                member_name=member_name,
                provider=prov,
                model=mod,
                label=T.label_of(platform, prov, mod),
                on_this_network=on_net,
                account=acct,
                endpoint_key=ep_key,
                max_streams=max_st,
            )
        )
    return seats


# --------------------------------------------------------------------------- #
# Helper to inspect optional scheduler kwargs cleanly
# --------------------------------------------------------------------------- #


def _accepts_kw(fn: Any, kw: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.kind == inspect.Parameter.VAR_KEYWORD or p.name == kw:
            return True
    return False


def _first_param_name(fn: Any) -> str:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return ""
    for p in sig.parameters.values():
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            return p.name
    return ""


def _worker_priority(worker: SwarmWorker) -> int:
    """Aligns with ``providers/stream_scheduler.py`` priority tiers:
    reviewer=1, active doer (step > 1)=2, new doer/researcher/integrator=3."""
    if worker.swarm_role == "reviewer":
        return 1
    if worker.step_count > 1:
        return 2
    return 3


def _validate_worker_name(raw: Any) -> str:
    name = str(raw or "").strip().lower()
    if (
        not name
        or name in _RESERVED_NAMES
        or name.startswith("coordinator-")
        or _WORKER_NAME_RX.fullmatch(name) is None
    ):
        raise SwarmRefused(
            f"Invalid worker name '{str(raw or '')[:32]}': use 1-24 lowercase letters, digits, hyphens, or underscores."
        )
    return name


# --------------------------------------------------------------------------- #
# Native SwarmSession
# --------------------------------------------------------------------------- #


class SwarmSession:
    """Persistent multi-worker Native Swarm runtime for one Chat › Code turn."""

    def __init__(
        self,
        *,
        home: Path | str,
        thread_id: str,
        turn_id: str,
        workspace: Path | str,
        team: SessionTeam,
        seats: dict[str, ModelSeat] | list[ModelSeat],
        run_worker_step: WorkerStepRunner,
        stream_scheduler: Any = None,
        local_only: bool = False,
        title: str = "",
        on_event: Callable[[str, dict[str, Any]], Any] | None = None,
        stall_timeout_s: float | None = DEFAULT_STALL_TIMEOUT_S,
        max_workers: int = MAX_SWARM_WORKERS,
        max_worker_wakeups: int = DEFAULT_MAX_WORKER_WAKEUPS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.home = Path(home)
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.workspace = Path(workspace)
        self.team = team
        self.local_only = bool(local_only)
        self.run_worker_step = run_worker_step
        self.stream_scheduler = stream_scheduler
        self.on_event = on_event
        self.stall_timeout_s = stall_timeout_s
        self.max_workers = max(1, int(max_workers))
        self.max_worker_wakeups = max(1, int(max_worker_wakeups))

        seat_list = list(seats.values()) if isinstance(seats, dict) else list(seats)
        if not seat_list:
            raise SwarmRefused("A Swarm session needs at least one configured model seat.")
        self._seats: dict[str, ModelSeat] = {}
        self._worker_seats: list[ModelSeat] = []
        self._reviewer_seats: list[ModelSeat] = []
        self._lead_seat: ModelSeat | None = None
        for seat in seat_list:
            self._seats[seat.seat_id.lower()] = seat
            if seat.member_name:
                self._seats.setdefault(seat.member_name.lower(), seat)
            if seat.role_kind == "lead" and self._lead_seat is None:
                self._lead_seat = seat
            elif seat.role_kind == "worker":
                self._worker_seats.append(seat)
            elif seat.role_kind == "reviewer":
                self._reviewer_seats.append(seat)
        if self._lead_seat is None:
            self._lead_seat = seat_list[0]

        self.board = SwarmBoard(self.home, thread_id, turn_id, title=title, clock=clock)
        self.title = str(title or "").strip()
        self._workers: dict[str, SwarmWorker] = {}
        self._spawning: set[str] = set()
        self._merge_lock = asyncio.Lock()
        self._last_merge_seq: int = 0
        self._merged_files: list[str] = []
        self._rr_index = 0
        self._watcher_task: asyncio.Task[None] | None = None
        self._nudged_stalls: set[tuple[str, int]] = set()
        self._closed = False
        self._bg_callbacks: set[asyncio.Task[Any]] = set()
        self._write_tail: asyncio.Task[Any] | None = None

        # Register Lead ("coordinator") on the board and publish initial stream
        # snapshot: offload via FIFO-serialized asyncio.to_thread when an event
        # loop is running (C18-A15) so start_turn_swarm / SwarmSession.__init__
        # never runs blocking disk I/O on the event-loop thread.
        init_upsert = self.board.upsert_member
        init_set_streams = self.board.set_streams
        init_streams = self._collect_streams()
        lead_provider = self._lead_seat.provider
        lead_model = self._lead_seat.model

        async def _init_board_async() -> None:
            await asyncio.to_thread(
                init_upsert,
                "coordinator",
                role="coordinator",
                swarm_role="lead",
                provider=lead_provider,
                model=lead_model,
                state="working",
                stream_state="active",
            )
            if init_streams is not None:
                await asyncio.to_thread(init_set_streams, init_streams)

        if self._enqueue_ordered_write(_init_board_async) is None:
            init_upsert(
                "coordinator",
                role="coordinator",
                swarm_role="lead",
                provider=lead_provider,
                model=lead_model,
                state="working",
                stream_state="active",
            )
            if init_streams is not None:
                init_set_streams(init_streams)

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def lead_seat(self) -> ModelSeat | None:
        return self._lead_seat

    @property
    def workers(self) -> dict[str, SwarmWorker]:
        return dict(self._workers)

    @property
    def merged_files(self) -> list[str]:
        return list(self._merged_files)

    def finish_summary(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        """Pure snapshot of worker counts, merged files, and verdict for
        walk-away completion notices (v1.806.0)."""
        all_workers = list(self._workers.values())
        total = len(all_workers)
        done = sum(
            1
            for w in all_workers
            if (w.state == "done" or w.step_posted_done or w.merged) and not w.failed
        )
        failed = sum(1 for w in all_workers if w.failed)
        rev = self.reviewer_summary(snapshot=snapshot)
        verdict = ""
        if isinstance(rev, dict):
            verdict = str(rev.get("verdict") or "")
        if not verdict:
            if total == 0:
                verdict = ""
            elif failed == 0 and done == total:
                verdict = "completed"
            elif failed > 0 and done > 0:
                verdict = "part_failed"
            elif failed > 0:
                verdict = "failed"
            else:
                verdict = "completed"
        return {
            "title": self.title or f"Team task ({self.workspace.name})",
            "workers_done": done,
            "workers_total": total,
            "merged_files": list(self._merged_files),
            "verdict": verdict,
            "thread_id": self.thread_id,
        }

    def reviewer_summary(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Return reviewer metadata ONLY when a non-failed Swarm ``reviewer``
        worker explicitly posted ``VERDICT: approved`` AFTER the latest
        ``swarm_merge`` and no reviewer posted ``VERDICT: changes needed`` or
        failed. Fails closed (returns ``None``) on ambiguity, rejections,
        failures, or stale pre-merge reviews."""
        from ..agents.team_record import REVIEW_BAD, REVIEW_GOOD, verdict_of

        reviewers = {
            w.name.lower(): w
            for w in self._workers.values()
            if w.swarm_role == "reviewer"
        }
        if not reviewers:
            return None
        # Fail closed if any reviewer failed or stopped on error.
        if any(w.failed or w.state == "stopped" for w in reviewers.values()):
            return None

        snap = snapshot if snapshot is not None else self.board.read_snapshot(after=0)
        messages = snap.get("messages") or []
        latest_verdict_by_rev: dict[str, tuple[str, int]] = {}
        for m in messages:
            agent = str(m.get("agent") or "").lower()
            if agent not in reviewers:
                continue
            v = verdict_of(m.get("text") or "")
            if v:
                latest_verdict_by_rev[agent] = (v, int(m.get("seq") or 0))

        if not latest_verdict_by_rev:
            return None
        # Any reviewer whose latest verdict asks for changes blocks skipping review.
        if any(v == REVIEW_BAD for v, _seq in latest_verdict_by_rev.values()):
            return None

        best: tuple[int, SwarmWorker] | None = None
        for rname, (v, seq) in latest_verdict_by_rev.items():
            if v != REVIEW_GOOD:
                continue
            # Must post AFTER the latest swarm_merge so post-approval merges invalidate it.
            if seq <= self._last_merge_seq:
                continue
            w = reviewers[rname]
            if best is None or seq > best[0]:
                best = (seq, w)

        if best is None:
            return None
        _, chosen = best
        return {
            "member": chosen.seat.member_name or chosen.name,
            "model": chosen.seat.label or chosen.seat.model or chosen.seat.provider,
            "verdict": "approved",
        }

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            res = self.on_event(event_type, payload)
            if inspect.isawaitable(res):
                try:
                    loop = asyncio.get_running_loop()
                    task = loop.create_task(res)  # type: ignore[arg-type]
                    self._bg_callbacks.add(task)
                    task.add_done_callback(self._bg_callbacks.discard)
                except RuntimeError:
                    pass
        except Exception:  # noqa: BLE001 — telemetry callback never crashes a swarm
            log.debug("swarm on_event callback failed", exc_info=True)

    def _enqueue_ordered_write(
        self, coro_factory: Callable[[], Awaitable[Any]]
    ) -> "asyncio.Task[Any] | None":
        """Schedule an ordered off-loop board write chained onto ``_write_tail``
        so concurrent/callback writes (init, ``_mark_queued``, ``_mark_acquired``)
        always commit strictly in FIFO submission order (C18-A15)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        prev = self._write_tail

        async def _runner() -> Any:
            if prev is not None and not prev.done():
                with contextlib.suppress(BaseException):
                    await prev
            return await coro_factory()

        task = loop.create_task(_runner())
        self._write_tail = task
        self._bg_callbacks.add(task)
        task.add_done_callback(self._bg_callbacks.discard)
        return task

    async def _drain_pending_board_writes(self) -> None:
        while self._write_tail is not None and not self._write_tail.done():
            tail = self._write_tail
            with contextlib.suppress(BaseException):
                await tail

    def _collect_streams(self) -> list[dict[str, Any]] | None:
        sched = self.stream_scheduler
        if sched is None:
            return None
        for attr in ("snapshot", "stats"):
            fn = getattr(sched, attr, None)
            if callable(fn):
                try:
                    raw = fn()
                    if isinstance(raw, list):
                        return raw
                    if isinstance(raw, dict):
                        return [raw]
                except Exception:  # noqa: BLE001
                    log.debug("stream_scheduler.%s failed", attr, exc_info=True)
                return None
        return None

    def _refresh_streams(self) -> None:
        streams = self._collect_streams()
        if streams is not None:
            self.board.set_streams(streams)

    async def _refresh_streams_async(self) -> None:
        streams = self._collect_streams()
        if streams is not None:
            await asyncio.to_thread(self.board.set_streams, streams)

    def _apply_member_state(self, name: str, rec: dict[str, Any], kwargs: dict[str, Any]) -> None:
        w = self._workers.get(name)
        if w is not None:
            if "state" in kwargs and kwargs["state"] is not None:
                w.state = rec["state"]
            if "stream_state" in kwargs and kwargs["stream_state"] is not None:
                w.stream_state = rec["stream_state"]
            if "stream_note" in kwargs and kwargs["stream_note"] is not None:
                w.stream_note = rec["stream_note"]

    def _update_member(self, name: str, **kwargs: Any) -> dict[str, Any]:
        rec = self.board.upsert_member(name, **kwargs)
        self._apply_member_state(name, rec, kwargs)
        self._emit("swarm_member", rec)
        return rec

    async def _update_member_async(self, name: str, **kwargs: Any) -> dict[str, Any]:
        """C18-A15: Offload blocking SwarmBoard.upsert_member disk I/O off the
        asyncio event loop."""
        await self._drain_pending_board_writes()
        rec = await asyncio.to_thread(self.board.upsert_member, name, **kwargs)
        self._apply_member_state(name, rec, kwargs)
        self._emit("swarm_member", rec)
        return rec

    async def _post_as_async(self, agent: str, text: str) -> dict[str, Any]:
        """C18-A15: Offload blocking SwarmBoard.post disk I/O off the asyncio
        event loop."""
        if self._closed:
            raise SwarmRefused("This Swarm session is already closed.")
        await self._drain_pending_board_writes()
        msg = await asyncio.to_thread(self.board.post, agent, text)
        w = self._workers.get(agent)
        if w is not None:
            w.posts_made += 1
            if msg.get("done"):
                w.step_posted_done = True
        self._emit("swarm_message", msg)
        return msg

    def _resolve_seat(self, *, role: str, model_seat: str = "") -> ModelSeat:
        chosen: ModelSeat | None = None
        req = str(model_seat or "").strip().lower()
        if req:
            if req in self._seats:
                chosen = self._seats[req]
            elif req == "worker" and self._worker_seats:
                chosen = self._worker_seats[self._rr_index % len(self._worker_seats)]
                self._rr_index += 1
            elif req == "reviewer" and self._reviewer_seats:
                chosen = self._reviewer_seats[0]
            elif req == "lead" and self._lead_seat is not None:
                chosen = self._lead_seat
            else:
                raise SwarmRefused(
                    f"Model seat '{model_seat}' is not on this session's team; choose one of the user's team seats."
                )
        else:
            if role == "reviewer":
                if self._reviewer_seats:
                    chosen = self._reviewer_seats[0]
                elif self._worker_seats:
                    chosen = self._worker_seats[0]
                else:
                    chosen = self._lead_seat
            else:
                if self._worker_seats:
                    chosen = self._worker_seats[self._rr_index % len(self._worker_seats)]
                    self._rr_index += 1
                else:
                    chosen = self._lead_seat

        if chosen is None:
            raise SwarmRefused("No model seat is configured on this session's team.")
        if str(chosen.provider or "").strip().lower() == "mock":
            raise SwarmRefused("The demo model cannot run as a Swarm worker.")
        if self.local_only and not chosen.on_this_network:
            raise SwarmRefused(
                f"Model seat '{chosen.seat_id}' ({chosen.provider}/{chosen.model}) leaves this network, "
                "which is refused while Local only is on."
            )
        return chosen

    def _ensure_watcher(self) -> None:
        if self._closed or self.stall_timeout_s is None or self.stall_timeout_s <= 0:
            return
        if self._watcher_task is None or self._watcher_task.done():
            self._watcher_task = asyncio.create_task(
                self._stall_watcher_loop(),
                name=f"swarm-stall-watcher-{self.turn_id}",
            )

    def set_plan(
        self,
        *,
        goal: dict[str, Any] | None = None,
        threads: list[dict[str, Any]] | None = None,
        tasks: dict[str, str] | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Update the Swarm Board's goal, threads, and task map atomically."""
        if self._closed:
            raise SwarmRefused("This Swarm session is already closed.")
        plan = self.board.set_plan(goal=goal, threads=threads, tasks=tasks, title=title)
        self._emit("swarm_plan", plan)
        return plan

    def post_as(self, agent: str, text: str) -> dict[str, Any]:
        """Post a message to the shared board as *agent* and emit an SSE event."""
        if self._closed:
            raise SwarmRefused("This Swarm session is already closed.")
        msg = self.board.post(agent, text)
        w = self._workers.get(agent)
        if w is not None:
            w.posts_made += 1
            if msg.get("done"):
                w.step_posted_done = True
        self._emit("swarm_message", msg)
        return msg

    async def spawn_worker(
        self,
        *,
        role: str,
        name: str,
        brief: str,
        model_seat: str = "",
        workspace: Literal["inherit", "worktree"] = "inherit",
        tasks: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Spawn one persistent worker (or a sharded group ``<name>-1..N`` when
        *tasks* is non-empty), bound strictly to the user's chosen team seats."""
        if self._closed:
            raise SwarmRefused("This Swarm session is already closed.")
        clean_role = str(role or "").strip().lower()
        if clean_role not in _SPAWNABLE_ROLES_SET:
            raise SwarmRefused(
                f"Invalid worker role '{role}'. Choose one of: {', '.join(SPAWNABLE_ROLES)}."
            )
        ws_mode = str(workspace or "inherit").strip().lower()
        if ws_mode not in ("inherit", "worktree"):
            raise SwarmRefused("Worker workspace must be 'inherit' or 'worktree'.")
        clean_brief = str(brief or "").strip()
        if not clean_brief:
            raise SwarmRefused("Provide a non-empty brief for the worker.")

        base_name = _validate_worker_name(name)
        slice_list = [str(t).strip() for t in (tasks or []) if str(t).strip()]
        specs: list[tuple[str, str, str]] = []
        if slice_list:
            for idx, slice_text in enumerate(slice_list, start=1):
                wname = _validate_worker_name(f"{base_name}-{idx}")
                full_brief = f"{clean_brief}\n\nAssigned slice ({idx}/{len(slice_list)}):\n{slice_text}"
                specs.append((wname, full_brief, slice_text))
        else:
            specs.append((base_name, clean_brief, clean_brief))

        if len(self._workers) + len(self._spawning) + len(specs) > self.max_workers:
            raise SwarmRefused(f"A Swarm session can have at most {self.max_workers} workers.")
        for wname, _fb, _task_label in specs:
            if wname in self._workers or wname in self._spawning:
                raise SwarmRefused(f"A worker named '{wname}' already exists in this swarm.")

        # Validate all seats BEFORE reserving names or creating any worktree/task.
        resolved_seats: list[ModelSeat] = [
            self._resolve_seat(role=clean_role, model_seat=model_seat) for _ in specs
        ]

        reserved_names = [wname for wname, _fb, _tl in specs]
        self._spawning.update(reserved_names)
        created_worktrees: list[WorkerWorktree] = []
        worktrees_by_name: dict[str, WorkerWorktree | None] = {}
        spawned_workers: list[SwarmWorker] = []
        spawned_records: list[dict[str, Any]] = []
        try:
            # Phase 1: create ALL isolated worktrees BEFORE touching the board
            # or worker registry, so any partial failure or cancellation leaves
            # zero ghost members, zero orphaned briefs, and zero leaked worktrees.
            for (wname, _full_brief, _task_label), _seat in zip(specs, resolved_seats):
                wt: WorkerWorktree | None = None
                if ws_mode == "worktree":
                    wt = await asyncio.to_thread(
                        create_worker_worktree,
                        self.workspace,
                        wname,
                        session_id=self.turn_id,
                    )
                    created_worktrees.append(wt)
                    if self._closed:
                        raise SwarmRefused("This Swarm session closed while starting a worker.")
                worktrees_by_name[wname] = wt

            if self._closed:
                raise SwarmRefused("This Swarm session closed while starting a worker.")

            # Phase 2: all worktrees are ready -> register board members, post
            # briefs, and attach workers atomically.
            for (wname, full_brief, task_label), seat in zip(specs, resolved_seats):
                wt = worktrees_by_name[wname]
                worker_ws = wt.path if wt is not None else self.workspace
                child_sid = f"swarm-{self.turn_id}-{wname}"
                await self._update_member_async(
                    wname,
                    role="worker",
                    swarm_role=clean_role,
                    provider=seat.provider,
                    model=seat.model,
                    state="waiting",
                    killed=False,
                    task=task_label,
                    worktree_branch=wt.branch if wt is not None else "",
                    stream_state="idle",
                    stream_note="",
                    child_session_id=child_sid,
                )
                brief_msg = await self._post_as_async("coordinator", f"@{wname} {full_brief}")
                worker = SwarmWorker(
                    name=wname,
                    swarm_role=clean_role,
                    seat=seat,
                    brief=full_brief,
                    workspace=worker_ws,
                    child_session_id=child_sid,
                    initial_since=max(0, brief_msg["seq"] - 1),
                    worktree=wt,
                )
                self._workers[wname] = worker
                spawned_workers.append(worker)
                spawned_records.append(
                    {
                        "name": wname,
                        "role": clean_role,
                        "provider": seat.provider,
                        "model": seat.model,
                        "seat_id": seat.seat_id,
                        "workspace": str(worker_ws),
                        "worktree_branch": wt.branch if wt is not None else "",
                        "brief_seq": brief_msg["seq"],
                    }
                )
        except BaseException:
            for wt in created_worktrees:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(cleanup_worker_worktree, self.workspace, wt, delete_branch=True)
            for w in spawned_workers:
                self._workers.pop(w.name, None)
            raise
        finally:
            self._spawning.difference_update(reserved_names)

        self._ensure_watcher()
        for worker in spawned_workers:
            worker.worker_task = asyncio.create_task(
                self._worker_loop(worker),
                name=f"swarm-worker-{self.turn_id}-{worker.name}",
            )
        return spawned_records

    @contextlib.asynccontextmanager
    async def _stream_slot(self, worker: SwarmWorker):
        sched = self.stream_scheduler
        if sched is None:
            yield None
            return
        seat = worker.seat
        acquire = sched.acquire

        async def _bg_stream_update(stream_state: str, stream_note: str) -> None:
            if self._closed or worker.retired:
                return
            rec = await asyncio.to_thread(
                self.board.upsert_member,
                worker.name,
                state="working",
                stream_state=stream_state,
                stream_note=stream_note,
            )
            self._apply_member_state(
                worker.name, rec, {"state": "working", "stream_state": stream_state, "stream_note": stream_note}
            )
            self._emit("swarm_member", rec)
            await self._refresh_streams_async()

        def _mark_queued(*args: Any, **kw: Any) -> None:
            note = str(args[0]) if args and isinstance(args[0], str) else ""
            msg = note or f"Waiting for stream slot ({seat.provider}/{seat.model})"
            worker.state = "working"
            worker.stream_state = "queued"
            worker.stream_note = msg
            if self._enqueue_ordered_write(lambda m=msg: _bg_stream_update("queued", m)) is None:
                self._update_member(worker.name, state="working", stream_state="queued", stream_note=msg)
                self._refresh_streams()

        def _mark_acquired(*args: Any, **kw: Any) -> None:
            worker.state = "working"
            worker.stream_state = "active"
            worker.stream_note = ""
            if self._enqueue_ordered_write(lambda: _bg_stream_update("active", "")) is None:
                self._update_member(worker.name, state="working", stream_state="active", stream_note="")
                self._refresh_streams()

        first_param = _first_param_name(acquire)
        if first_param == "endpoint_key":
            # Direct Track 1 ``providers/stream_scheduler.py`` contract!
            endpoint_key = seat.endpoint_key or f"{seat.provider}:{seat.model}"
            kwargs: dict[str, Any] = {}
            for k, v in (
                ("max_streams", max(1, int(seat.max_streams or 1))),
                ("priority", _worker_priority(worker)),
                ("worker_name", worker.name),
                ("label", seat.label or seat.model or seat.provider),
                ("model", seat.model),
                ("provider", seat.provider),
                ("on_queued", _mark_queued),
                ("on_acquired", _mark_acquired),
            ):
                if _accepts_kw(acquire, k):
                    kwargs[k] = v
            cm = acquire(endpoint_key, **kwargs)
        else:
            kwargs = {}
            if _accepts_kw(acquire, "owner"):
                kwargs["owner"] = worker.name
            has_on_queued = _accepts_kw(acquire, "on_queued")
            if has_on_queued:
                kwargs["on_queued"] = _mark_queued
            else:
                sat_fn = getattr(sched, "is_saturated", None)
                if callable(sat_fn):
                    try:
                        if sat_fn(seat.provider, seat.model):
                            _mark_queued()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    _mark_queued()
            cm = acquire(seat.provider, seat.model, **kwargs)

        try:
            async with cm as slot:
                await self._update_member_async(worker.name, state="working", stream_state="active", stream_note="")
                await self._refresh_streams_async()
                yield slot
        finally:
            if not self._closed and not worker.retired:
                await self._update_member_async(worker.name, state="working", stream_state="idle", stream_note="")
            await self._refresh_streams_async()

    @contextlib.asynccontextmanager
    async def acquire_worker_slot(self, worker_name: str):
        """Acquire and release one inference stream slot strictly around a
        single LLM call for *worker_name* (released BEFORE worker tool calls
        such as ``swarm_wait`` or ``shell`` to prevent single-stream deadlocks)."""
        worker = self._workers.get(str(worker_name or "").strip().lower())
        if worker is None or self.stream_scheduler is None:
            yield None
            return
        async with self._stream_slot(worker) as slot:
            yield slot

    async def _execute_worker_step(self, worker: SwarmWorker, inbox: list[dict[str, Any]]) -> None:
        worker.step_count += 1
        posts_before = worker.posts_made
        worker.step_posted_done = False

        swarm_tok = set_swarm(self)
        actor_tok = set_actor(worker.name)
        manages_slot = bool(getattr(self.run_worker_step, "manages_stream_slot", False))
        try:
            if manages_slot:
                await self._update_member_async(worker.name, state="working", stream_state="idle", stream_note="")
                req = WorkerStepRequest(
                    worker_name=worker.name,
                    swarm_role=worker.swarm_role,
                    seat=worker.seat,
                    workspace=worker.workspace,
                    worktree_branch=worker.worktree.branch if worker.worktree is not None else "",
                    brief=worker.brief,
                    inbox=inbox,
                    history=list(worker.history),
                    step_index=worker.step_count,
                    session_id=worker.child_session_id,
                    board=self.board,
                    swarm=self,
                    stream_lease=None,
                )
                res = await self.run_worker_step(req)
            else:
                async with self._stream_slot(worker) as lease:
                    if self.stream_scheduler is None:
                        await self._update_member_async(worker.name, state="working", stream_state="active", stream_note="")
                    req = WorkerStepRequest(
                        worker_name=worker.name,
                        swarm_role=worker.swarm_role,
                        seat=worker.seat,
                        workspace=worker.workspace,
                        worktree_branch=worker.worktree.branch if worker.worktree is not None else "",
                        brief=worker.brief,
                        inbox=inbox,
                        history=list(worker.history),
                        step_index=worker.step_count,
                        session_id=worker.child_session_id,
                        board=self.board,
                        swarm=self,
                        stream_lease=lease,
                    )
                    res = await self.run_worker_step(req)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — report failure honestly on the board
            log.warning("swarm worker %s step failed", worker.name, exc_info=True)
            worker.failed = True
            worker.step_posted_done = False
            err = clean_text(f"{type(exc).__name__}: {exc}", 500)
            if not self._closed and not worker.retired:
                await self._post_as_async(worker.name, f"@coordinator Worker {worker.name} stopped on an error: {err}")
                await self._update_member_async(worker.name, state="stopped", stream_state="idle", stream_note=err)
            return
        finally:
            reset_actor(actor_tok)
            reset_swarm(swarm_tok)

        if self._closed or worker.retired:
            return

        worker.tokens_in += max(0, int(res.tokens_in or 0))
        worker.tokens_out += max(0, int(res.tokens_out or 0))
        worker.steps += max(0, int(res.steps or 0))
        if res.cache_pct is not None:
            worker.cache_pct = res.cache_pct
        if res.history_delta:
            worker.history.extend(res.history_delta)
        worker.mentions_only = bool(res.mentions_only)

        posted_msg: dict[str, Any] | None = None
        if not res.posted_directly and str(res.post_text or "").strip():
            posted_msg = await self._post_as_async(worker.name, res.post_text)
        elif not res.ok and worker.posts_made == posts_before:
            err = clean_text(res.error or "Worker step failed.", 500)
            posted_msg = await self._post_as_async(worker.name, f"@coordinator Worker {worker.name} failed: {err}")

        if not res.ok:
            worker.failed = True
            worker.step_posted_done = False
            is_done = False
        else:
            worker.failed = False
            is_done = bool(res.done or worker.step_posted_done or (posted_msg is not None and posted_msg.get("done")))
            if is_done:
                worker.step_posted_done = True
        next_state = "stopped" if not res.ok else ("done" if is_done else "waiting")
        await self._update_member_async(
            worker.name,
            state=next_state,
            stream_state="idle",
            stream_note="",
            tokens_in=worker.tokens_in,
            tokens_out=worker.tokens_out,
            cache_pct=worker.cache_pct,
            steps=worker.steps,
        )

    async def _worker_loop(self, worker: SwarmWorker) -> None:
        since = worker.initial_since
        try:
            while not self._closed and not worker.retired:
                inbox = await self.board.wait_for_mention(
                    worker.name,
                    since,
                    mentions_only=worker.mentions_only,
                )
                if self._closed or worker.retired or not inbox:
                    break
                since = inbox[-1]["seq"]
                worker.last_read_seq = since
                if worker.step_count >= self.max_worker_wakeups:
                    worker.failed = True
                    worker.step_posted_done = False
                    await self._post_as_async(
                        worker.name,
                        f"@coordinator Worker {worker.name} stopped after reaching the "
                        f"{self.max_worker_wakeups}-wakeup limit; intervene or spawn a fresh worker if needed.",
                    )
                    await self._update_member_async(
                        worker.name,
                        state="stopped",
                        stream_state="idle",
                        stream_note="wakeup limit reached",
                    )
                    break
                await self._execute_worker_step(worker, inbox)
        except asyncio.CancelledError:
            raise

    # -- Deterministic zero-LLM stall watcher ------------------------------- #

    def _find_unanswered_mention_from_messages(
        self, messages: list[dict[str, Any]], live_workers: list[SwarmWorker]
    ) -> tuple[str, int] | None:
        if not messages:
            return None

        last_post_by: dict[str, int] = {}
        for m in messages:
            ag = str(m.get("agent") or "").lower()
            if ag:
                last_post_by[ag] = max(last_post_by.get(ag, 0), int(m["seq"]))

        live_by_name = {w.name.lower(): w for w in live_workers}

        for m in reversed(messages):
            sender = str(m.get("agent") or "").lower()
            if sender == "monitor":
                continue
            seq = int(m["seq"])
            for target in m.get("mentions") or []:
                t = str(target or "").lower()
                if not t or t == "all" or t == sender:
                    continue
                if t == "coordinator":
                    if last_post_by.get("coordinator", 0) < seq and ("coordinator", seq) not in self._nudged_stalls:
                        return ("coordinator", seq)
                    continue
                if t in live_by_name:
                    w = live_by_name[t]
                    if last_post_by.get(t, 0) < seq and (w.name, seq) not in self._nudged_stalls:
                        return (w.name, seq)
                else:
                    # Group prefix match (e.g. @doer matching parked doer-1)
                    for wname, w in live_by_name.items():
                        if (
                            group_prefix(wname) == t
                            and last_post_by.get(wname, 0) < seq
                            and (w.name, seq) not in self._nudged_stalls
                        ):
                            return (w.name, seq)
        return None

    def _find_unanswered_mention(self) -> tuple[str, int] | None:
        """Pure deterministic check: if all live workers are parked (none
        ``working``), find the newest unanswered ``@mention`` on the board."""
        live_workers = [w for w in self._workers.values() if not w.retired]
        if not live_workers:
            return None
        if any(w.state == "working" for w in live_workers):
            return None
        snap = self.board.read_snapshot(after=0)
        return self._find_unanswered_mention_from_messages(snap.get("messages") or [], live_workers)

    async def _find_unanswered_mention_async(self) -> tuple[str, int] | None:
        live_workers = [w for w in self._workers.values() if not w.retired]
        if not live_workers:
            return None
        if any(w.state == "working" for w in live_workers):
            return None
        snap = await asyncio.to_thread(self.board.read_snapshot, after=0)
        return self._find_unanswered_mention_from_messages(snap.get("messages") or [], live_workers)

    def _check_and_nudge_stall(self) -> dict[str, Any] | None:
        if self._closed:
            return None
        found = self._find_unanswered_mention()
        if found is None or found in self._nudged_stalls:
            return None
        target, seq = found
        self._nudged_stalls.add(found)
        return self.post_as(
            "monitor",
            f"[stall] @{target} has an unanswered mention from #{seq}; please respond or hand back to @coordinator.",
        )

    async def _check_and_nudge_stall_async(self) -> dict[str, Any] | None:
        if self._closed:
            return None
        found = await self._find_unanswered_mention_async()
        if found is None or found in self._nudged_stalls:
            return None
        target, seq = found
        self._nudged_stalls.add(found)
        return await self._post_as_async(
            "monitor",
            f"[stall] @{target} has an unanswered mention from #{seq}; please respond or hand back to @coordinator.",
        )

    async def _stall_watcher_loop(self) -> None:
        try:
            while not self._closed:
                woke = await self.board.wait_for_activity(timeout_s=self.stall_timeout_s)
                if self._closed:
                    return
                if woke:
                    continue
                await self._check_and_nudge_stall_async()
        except asyncio.CancelledError:
            raise

    # -- Merge, retire & close ---------------------------------------------- #

    async def merge_worker(self, name: str, *, message: str = "") -> dict[str, Any]:
        """Merge a worker's isolated ``ij/swarm/...`` worktree into the session folder.

        Serialized by ``self._merge_lock`` so concurrent ``swarm_merge`` calls
        never race on ``.git/index.lock`` or ``MERGE_HEAD`` in ``self.workspace``.
        """
        async with self._merge_lock:
            if self._closed:
                raise SwarmRefused("This Swarm session is already closed.")
            key = str(name or "").strip().lower()
            worker = self._workers.get(key)
            if worker is None:
                raise SwarmRefused(f"No worker named '{name}' in this swarm.")
            if worker.state == "working":
                raise SwarmRefused(f"Worker '{worker.name}' is still working; wait for it to finish before merging.")
            if worker.worktree is None:
                res: dict[str, Any] = {
                    "ok": True,
                    "merged": False,
                    "commit": "",
                    "branch": "",
                    "conflicts": [],
                    "excluded": [],
                    "files": [],
                    "summary": f"Worker {worker.name} worked in the shared session folder; no separate branch to merge.",
                }
                self._emit("swarm_merge", {"worker": worker.name, **res})
                return res

            try:
                res = await asyncio.to_thread(
                    merge_worker_worktree,
                    self.workspace,
                    worker.worktree,
                    message=message,
                )
            except GitRefused as exc:
                res = {
                    "ok": False,
                    "merged": False,
                    "commit": "",
                    "branch": worker.worktree.branch,
                    "conflicts": [],
                    "excluded": [],
                    "files": [],
                    "summary": str(exc),
                }
            if res.get("ok") and res.get("merged"):
                worker.merged = True
                self._last_merge_seq = max(self._last_merge_seq, self.board.head)
                for fpath in res.get("files") or ():
                    fstr = str(fpath or "").strip()
                    if fstr and fstr not in self._merged_files:
                        self._merged_files.append(fstr)
            self._emit("swarm_merge", {"worker": worker.name, **res})
            return res

    async def retire_worker(self, name: str, *, cleanup_worktree: bool = True) -> dict[str, Any]:
        """Stop a worker permanently and remove its temporary sub-worktree."""
        key = str(name or "").strip().lower()
        worker = self._workers.get(key)
        if worker is None:
            raise SwarmRefused(f"No worker named '{name}' in this swarm.")
        worker.retired = True
        wtask = worker.worker_task
        if wtask is not None and not wtask.done():
            wtask.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await wtask
        if cleanup_worktree and worker.worktree is not None:
            wt = worker.worktree
            worker.worktree = None
            with contextlib.suppress(GitRefused, OSError):
                await asyncio.to_thread(cleanup_worker_worktree, self.workspace, wt, delete_branch=True)
        await self._update_member_async(
            worker.name,
            state="killed",
            killed=True,
            stream_state="idle",
            stream_note="",
            worktree_branch="",
        )
        return {"ok": True, "worker": worker.name, "retired": True}

    async def close(self) -> dict[str, Any]:
        """Cancel all workers and the stall watcher, clean up temporary
        worktrees, set ``live=False``, and flush the final board snapshot."""
        if self._closed:
            return await asyncio.to_thread(self.board.read_snapshot, after=0)
        self._closed = True

        # Cancel stall watcher first.
        watcher = self._watcher_task
        self._watcher_task = None
        if watcher is not None and not watcher.done():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher

        # Cancel all live worker tasks cleanly.
        tasks: list[asyncio.Task[None]] = []
        for w in self._workers.values():
            if w.worker_task is not None and not w.worker_task.done():
                w.worker_task.cancel()
                tasks.append(w.worker_task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        await self._drain_pending_board_writes()

        # Clean up any remaining temporary ij/swarm/... worktrees.
        for w in self._workers.values():
            if w.worktree is not None:
                wt = w.worktree
                w.worktree = None
                try:
                    await asyncio.to_thread(cleanup_worker_worktree, self.workspace, wt, delete_branch=True)
                except Exception:  # noqa: BLE001 — never fail teardown on one locked copy
                    log.warning("could not clean up swarm worktree %s", wt.path, exc_info=True)
            if not w.retired and w.state != "done":
                await asyncio.to_thread(
                    self.board.upsert_member, w.name, state="stopped", stream_state="idle", stream_note=""
                )

        # Mark coordinator settled and flush final snapshot with live=False.
        await asyncio.to_thread(
            self.board.upsert_member, "coordinator", state="done", stream_state="idle", stream_note=""
        )
        final_snap = await asyncio.to_thread(self.board.close)
        self._emit("swarm_closed", {"head": final_snap["head"], "live": False})

        if self._bg_callbacks:
            await asyncio.gather(*list(self._bg_callbacks), return_exceptions=True)
            self._bg_callbacks.clear()
        return final_snap


__all__ = [
    "ACTIVE_SWARM",
    "ACTIVE_SWARM_ACTOR",
    "DEFAULT_MAX_WORKER_WAKEUPS",
    "DEFAULT_STALL_TIMEOUT_S",
    "MAX_SWARM_WORKERS",
    "ModelSeat",
    "SPAWNABLE_ROLES",
    "StreamSchedulerProtocol",
    "SwarmRefused",
    "SwarmSession",
    "SwarmWorker",
    "WorkerStepRequest",
    "WorkerStepResult",
    "WorkerStepRunner",
    "current_actor",
    "current_swarm",
    "reset_actor",
    "reset_swarm",
    "seats_from_team",
    "set_actor",
    "set_swarm",
]
