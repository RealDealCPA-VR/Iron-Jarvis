"""IntentEngine — the Motivation Layer's deliberation loop ("the pulse").

The engine holds standing :class:`GoalRecord` goals and, when the user has opted
in (``config.autonomy_enabled``), periodically :meth:`deliberate` on the single
highest-value next action. Each tick makes ONE lightweight model call (via the
router, mock-friendly + injectable), turns the answer into a
:class:`ProposalRecord`, and — only when the goal's dial + the action's risk +
the remaining budget ALL permit, the kill switch is off, and dry-run is off —
auto-executes it through :meth:`Orchestrator.create_session`. Otherwise the
proposal stays ``pending`` for a human to approve.

SAFETY (see the daemon report for the full model):
  * OFF by default — :meth:`deliberate` no-ops unless ``autonomy_enabled``.
  * SUGGEST by default — every action is a proposal until the dial is raised.
  * Budget + kill switch + dry-run are all enforced in :meth:`_may_autoexecute`
    BEFORE any session is created.
  * Fully offline-safe: with the mock model the call is deterministic, never
    crashes, and always yields a valid proposal (a heuristic fallback covers an
    unparseable / empty model reply).
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlmodel import select

from ..agents.types import get_agent_definition
from ..core.db import session_scope
from ..core.events import EventType
from ..core.ids import utcnow
from ..core.logging import get_logger
from ..core.models import AgentType
from .models import (
    AUTONOMY_LEVELS,
    GoalRecord,
    ProposalRecord,
    RISKS,
)

log = get_logger("motivation")

# A deliberator may be injected for tests/offline determinism: it receives the
# gathered context dict and returns a decision dict (or None to fall back).
Deliberator = Callable[[dict[str, Any]], "dict[str, Any] | None | Awaitable[Any]"]

#: How far back the global rolling budget window looks (hours).
_BUDGET_WINDOW_HOURS = 24
#: How many recent events to feed the deliberation prompt.
_RECENT_EVENTS = 12
#: Risk levels each dial may auto-execute (high is NEVER auto, by design).
_DIAL_AUTOEXEC: dict[str, set[str]] = {
    "suggest": set(),
    "act_low": {"low"},
    "act_all": {"low", "med"},
}
#: Cap on pending (un-acted) proposals per goal so suggest-mode ticks can't pile
#: up an unbounded backlog; once full, a tick reuses the existing queue.
_MAX_PENDING_PER_GOAL = 5
#: Next leaps 03-b review: what a Yes hears while Emergency stop is on (the
#: approve route keeps it as its 403's words, so Improvements, the line under
#: a chat reply and the phone all say it in the app's own word, never the
#: engine's "kill switch").
EMERGENCY_STOP_YES = "Emergency stop is on, so nothing starts. Turn it off on the Autonomy page first."


async def _off_loop(fn: Any, *args: Any) -> Any:
    """A blocking SQLite write on a worker thread (v1.505.0, north-star 5.4):
    the orchestrator's ``off_loop_settled``, so a cancel waits for the write in
    flight. Lazy import, by import direction."""
    from ..agents.orchestrator import off_loop_settled

    return await off_loop_settled(fn, *args)


def _local_only_now() -> bool:
    """H-1 review: is this pulse Local only (``deliberate`` runs it inside
    the scope when it reads a Local only goal)? Lazy import."""
    from ..providers.egress import local_only_now

    return local_only_now()


class NoticeDoor:
    """What :meth:`IntentEngine.approve` answers for a suggestion whose Yes
    starts nothing (next leaps 03-a): the in-app address the page opens, a
    new chat in that folder (``/chat?new=1&folder=…``)."""

    __slots__ = ("door",)

    def __init__(self, door: str) -> None:
        self.door = door

    id = None  # the route reads ``session.id`` for a run; a door has none


def _level_rank(level: str) -> int:
    try:
        return AUTONOMY_LEVELS.index(level)
    except ValueError:
        return 0  # unknown -> most restrictive (suggest)


class IntentEngine:
    """Standing goals + the deliberate→propose→(maybe)act loop."""

    def __init__(
        self,
        platform,
        orchestrator=None,
        *,
        deliberator: Deliberator | None = None,
    ) -> None:
        self.p = platform
        self.orchestrator = orchestrator
        self._deliberator = deliberator
        # Serializes the budget check->book->execute span so concurrent ticks
        # (background loop + a manual /autonomy/tick) can't both spend the budget.
        self._exec_lock = asyncio.Lock()

    # -- goals -------------------------------------------------------------

    def add_goal(
        self,
        text: str,
        *,
        source: str = "user",
        category: str = "general",
        priority: int = 3,
        autonomy_level: str = "suggest",
        local_only: bool = False,
    ) -> GoalRecord:
        """Record a standing goal. Recording NEVER acts — acting is gated later by
        the goal's dial + budget + ``config.autonomy_enabled``. H-1:
        ``local_only`` for a goal recorded inside Local only work."""
        text = (text or "").strip()
        if not text:
            raise ValueError("goal text is required")
        if autonomy_level not in AUTONOMY_LEVELS:
            autonomy_level = "suggest"
        if source not in ("user", "inferred", "event"):
            source = "user"
        rec = GoalRecord(
            text=text,
            source=source,
            category=(category or "general").strip() or "general",
            priority=max(1, min(5, int(priority))),
            autonomy_level=autonomy_level,
            local_only=local_only is True,
        )
        with session_scope(self.p.engine) as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
        return rec

    def list_goals(self, status: str | None = None) -> list[GoalRecord]:
        with session_scope(self.p.engine) as db:
            q = select(GoalRecord)
            if status:
                q = q.where(GoalRecord.status == status)
            q = q.order_by(GoalRecord.priority.desc(), GoalRecord.created_at)
            return list(db.exec(q))

    def get_goal(self, goal_id: str) -> GoalRecord | None:
        with session_scope(self.p.engine) as db:
            return db.get(GoalRecord, goal_id)

    def update_goal(self, goal_id: str, **fields: Any) -> GoalRecord | None:
        """Tune a goal's dial / budget / status / priority. Unknown keys ignored."""
        allowed = {
            "text", "category", "priority", "autonomy_level", "status",
            "action_budget", "spend_budget", "actions_taken", "tokens_spent",
        }
        with session_scope(self.p.engine) as db:
            rec = db.get(GoalRecord, goal_id)
            if rec is None:
                return None
            for key, value in fields.items():
                if key == "local_only":
                    # H-1: only ever turned ON (its words were changed inside
                    # Local only work); nothing turns it off.
                    if value is True:
                        rec.local_only = True
                    continue
                if key not in allowed or value is None:
                    continue
                if key == "autonomy_level" and value not in AUTONOMY_LEVELS:
                    continue
                # Reject an unknown status (would drop the goal from every
                # list_goals(status=...) filter and make it vanish from the UI).
                if key == "status" and value not in ("active", "paused", "done", "abandoned"):
                    continue
                if key == "priority":
                    value = max(1, min(5, int(value)))
                setattr(rec, key, value)
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return rec

    # -- proposals ---------------------------------------------------------

    def list_proposals(self, status: str | None = None) -> list[ProposalRecord]:
        with session_scope(self.p.engine) as db:
            q = select(ProposalRecord)
            if status:
                q = q.where(ProposalRecord.status == status)
            q = q.order_by(ProposalRecord.created_at.desc())
            return list(db.exec(q))

    def get_proposal(self, proposal_id: str) -> ProposalRecord | None:
        with session_scope(self.p.engine) as db:
            return db.get(ProposalRecord, proposal_id)

    def _create_proposal(
        self,
        *,
        goal_id: str | None,
        title: str,
        rationale: str,
        agent_type: str,
        task: str,
        risk: str,
        source: str = "deliberation",
        action_extra: dict | None = None,
        kind: str = "",
        subject_key: str = "",
        folder: str = "",
        evidence: list | None = None,
        local_only: bool = False,
    ) -> ProposalRecord:
        action = {"agent_type": agent_type, "task": task}
        # 03-a: a suggestion from the record says what a Yes does ("how":
        # "chat" opens a chat in its folder, "run" starts an agent run there).
        for key, value in (action_extra or {}).items():
            if key not in action:
                action[key] = value
        rec = ProposalRecord(
            goal_id=goal_id,
            title=title[:200],
            rationale=rationale[:2000],
            action_json=json.dumps(action),
            risk=risk if risk in RISKS else "med",
            source=source,
            kind=str(kind or "")[:40],
            subject_key=str(subject_key or "")[:300],
            folder=str(folder or "")[:1000],
            evidence_json=json.dumps(list(evidence or [])[:4]),
            local_only=bool(local_only),
        )
        with session_scope(self.p.engine) as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
        return rec

    def add_backlog(
        self,
        *,
        title: str,
        task: str,
        risk: str = "low",
        source: str = "sentinel",
        agent_type: str = "builder",
        rationale: str = "",
        goal_id: str | None = None,
        dedupe: bool = True,
        producer: str = "",
        kind: str = "",
        subject_key: str = "",
        folder: str = "",
        evidence: list | None = None,
        local_only: bool = False,
        action_extra: dict | None = None,
    ) -> ProposalRecord | None:
        """Public, thin minting helper for EXTERNAL suggest-only producers.

        Sentinels (and the file trigger) call this to surface a noticed signal as
        a SUGGEST-ONLY :class:`ProposalRecord` in the backlog — exactly like the
        deliberation/event paths, but without reaching into private methods. It
        ONLY proposes: it never spawns a session (execution still flows through
        the autonomy dial + budget + approval).

        When ``dedupe`` (the default), an existing *pending* proposal with the same
        ``title`` + ``source`` is reused (returns it) so a repeating signal can't
        pile up an unbounded backlog. Never raises — returns None on failure so a
        bad signal can't break the producer's loop.

        v1.446.0 (ease-of-use review item 21): a NEW proposal publishes ONE
        ``autonomy.proposed`` (``source`` + ``producer``, e.g. the watcher's
        name, beside the pulse's own keys) so the bell can say "Your watcher X
        noticed changes · Review" — a suggestion that only sat in the backlog
        told nobody. A signal folded into a proposal already waiting
        publishes nothing (the user has not answered the first one yet).

        Next leaps 03-a (``motivation/notices.py``, ``source="notice"``):
        ``kind``, ``subject_key`` (what it is about), ``folder``,
        ``evidence`` (``[{text, link, at}]``, at most 4), ``local_only`` and
        ``action_extra`` (``{"how": "chat" | "run"}``) are stored on the row.
        With a ``subject_key`` the fold is by that key (the same subject
        waiting), never by the title, and the fold refreshes the facts too.
        The daily limit, the answered-subject rule and the kind's switch are
        the CALLER's (``notices.mint``): this door only stores.
        """
        title = (title or "").strip()
        if not title:
            return None
        try:
            if dedupe:
                with session_scope(self.p.engine) as db:
                    same = (
                        ProposalRecord.subject_key == str(subject_key)[:300]
                        if subject_key
                        else ProposalRecord.title == title[:200]
                    )
                    existing = db.exec(
                        select(ProposalRecord).where(
                            same,
                            ProposalRecord.status == "pending",
                            ProposalRecord.source == source,
                        )
                    ).first()
                    if existing is not None:
                        # Fold the new signal into the pending proposal instead of
                        # silently dropping it: refresh the rationale to the newest
                        # change so an accumulating watcher never loses an update.
                        changed = False
                        if rationale and rationale != existing.rationale:
                            existing.rationale = rationale[:2000]
                            changed = True
                        if local_only is True and existing.local_only is not True:
                            # H-5: a fold may only NARROW: work that became
                            # Local only makes the waiting row Local only too.
                            existing.local_only = True
                            changed = True
                        if subject_key and evidence is not None:
                            facts = json.dumps(list(evidence)[:4])
                            if facts != existing.evidence_json:
                                existing.evidence_json = facts
                                existing.title = title[:200]
                                changed = True
                        if changed:
                            db.add(existing)
                            db.commit()
                            db.refresh(existing)
                        return existing
            rec = self._create_proposal(
                goal_id=goal_id,
                title=title,
                rationale=rationale,
                agent_type=agent_type,
                task=task,
                risk=risk,
                source=source,
                action_extra=action_extra,
                kind=kind,
                subject_key=subject_key,
                folder=folder,
                evidence=evidence,
                local_only=local_only,
            )
        except Exception:  # noqa: BLE001 — a mint failure must not break the caller
            log.exception("add_backlog mint failed for %r", title)
            return None
        self._announce_backlog(rec, producer=producer)
        return rec

    #: The publishes a backlog announcement started on a running loop (kept
    #: so the task is never collected before it runs).
    _ANNOUNCING: "set[Any]" = set()

    def _announce_backlog(self, rec: ProposalRecord, *, producer: str = "") -> None:
        """Publish ``autonomy.proposed`` for a NEW backlog proposal, from
        wherever ``add_backlog`` was called (v1.446.0, review item 21).

        The sentinel sweep runs on a worker thread (``asyncio.to_thread``, the
        sync ``/sentinels/poll`` route), where no loop runs: the publish then
        runs under ``asyncio.run`` on that thread — the scheduler thread's
        pattern; ``EventBus.publish`` wakes each subscriber on its own loop. On
        a running loop it is a task. Never raises: the proposal is stored
        whatever happens to its notice."""
        bus = getattr(self.p, "event_bus", None)
        if bus is None or rec is None:
            return
        payload = {
            "proposal_id": rec.id,
            "goal_id": rec.goal_id,
            "title": rec.title,
            "risk": rec.risk,
            "source": rec.source,
            "rationale": (rec.rationale or "")[:300],
        }
        if getattr(rec, "kind", ""):
            # 03-a: the bell's quiet row for a suggestion from the record.
            payload["kind"] = rec.kind
        if producer:
            # The bell names the watcher by this key ("Your watcher X …"); a
            # watcher's suggestion is a "notice" of kind new_files since 03-a.
            watcher = rec.source == "sentinel" or getattr(rec, "kind", "") == "new_files"
            payload["sentinel" if watcher else "producer"] = producer[:200]
        if getattr(rec, "local_only", None) is not False:
            # H-1 review: a Local only suggestion's notice carries the bus's
            # Local only stamp, so no alert or webhook carries its words.
            # H-5: a switch that cannot be read is Local only (fail closed).
            from ..core.events import LOCAL_ONLY_KEY

            payload[LOCAL_ONLY_KEY] = True
        try:
            coro = bus.publish(EventType.AUTONOMY_PROPOSED, payload)
        except Exception:  # noqa: BLE001
            log.debug("autonomy.proposed publish failed", exc_info=True)
            return
        if not inspect.isawaitable(coro):
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        try:
            if running is not None:
                task = running.create_task(coro)  # type: ignore[arg-type]
                self._ANNOUNCING.add(task)
                task.add_done_callback(self._ANNOUNCING.discard)
            else:
                asyncio.run(coro)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 — a notice never breaks the producer
            log.debug("autonomy.proposed publish failed", exc_info=True)
            try:
                coro.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    # -- budget + governance ----------------------------------------------

    def _global_window_usage(self) -> tuple[int, int]:
        """(actions, tokens) auto-executed across all goals within the window."""
        cutoff = utcnow() - timedelta(hours=_BUDGET_WINDOW_HOURS)
        with session_scope(self.p.engine) as db:
            rows = list(
                db.exec(
                    select(ProposalRecord).where(
                        ProposalRecord.status == "executed",
                        ProposalRecord.created_at >= cutoff,
                    )
                )
            )
        return len(rows), sum(r.tokens for r in rows)

    def effective_level(self, goal: GoalRecord) -> str:
        """The goal's dial, capped by the global ``config.autonomy_level`` ceiling
        so lowering the global dial throttles EVERY goal at once."""
        global_level = getattr(self.p.config, "autonomy_level", "suggest")
        if _level_rank(global_level) < _level_rank(goal.autonomy_level):
            return global_level
        return goal.autonomy_level

    def _may_autoexecute(self, goal: GoalRecord, risk: str) -> tuple[bool, str]:
        """Decide if an action MAY be auto-executed. Returns (ok, reason).

        Every gate must pass: kill switch off, dry-run off, the (effective) dial
        permits this risk, and BOTH the global rolling budget and the per-goal
        budget have headroom. High risk is never auto-executed by any dial.
        """
        cfg = self.p.config
        if getattr(cfg, "autonomy_kill_switch", False):
            return False, "kill_switch"
        if getattr(cfg, "autonomy_dry_run", False):
            return False, "dry_run"
        level = self.effective_level(goal)
        if risk not in _DIAL_AUTOEXEC.get(level, set()):
            return False, f"dial '{level}' does not auto-execute {risk}-risk"
        # Per-goal budget.
        if goal.actions_taken >= goal.action_budget:
            return False, "goal action_budget exhausted"
        if goal.tokens_spent >= goal.spend_budget:
            return False, "goal spend_budget exhausted"
        # Global rolling budget.
        used_actions, used_tokens = self._global_window_usage()
        max_actions = int(getattr(cfg, "autonomy_max_actions_per_day", 5))
        max_tokens = int(getattr(cfg, "autonomy_max_tokens_per_day", 50000))
        if used_actions >= max_actions:
            return False, "global daily action budget exhausted"
        if used_tokens >= max_tokens:
            return False, "global daily token budget exhausted"
        return True, "ok"

    # -- deliberation ------------------------------------------------------

    async def deliberate(self, now: datetime | None = None, *, wait: bool = False) -> dict:
        """One pulse: gather context, make ONE lightweight call, propose / act.

        Returns a structured outcome (always — never raises). With autonomy off
        (the default) it no-ops immediately, so tests and the default install are
        untouched. ``wait`` runs an auto-executed session to completion (used by
        tests); the background tick leaves it False (fire-and-await the session
        inside the tick is acceptable, but tests assert on completion).
        """
        cfg = self.p.config
        if not getattr(cfg, "autonomy_enabled", False):
            return {"ran": False, "reason": "autonomy_disabled"}
        if getattr(cfg, "autonomy_kill_switch", False):
            return {"ran": False, "reason": "kill_switch"}
        goals = self.list_goals(status="active")
        if not goals:
            return {"ran": False, "reason": "no_active_goals"}
        # Skip the (expensive Opus) PLANNER call when every active goal already has a
        # full pending backlog: deliberation could only dedupe or hit the cap, so the
        # call is pure waste. This stops the steady-state token burn on an idle
        # daily driver where suggestions accumulate faster than they're reviewed.
        if self._all_backlogs_full(goals):
            return {"ran": False, "reason": "backlog_full"}
        # H-1: a goal recorded inside Local only work is read by this call,
        # so the WHOLE pulse runs Local only: the one decision call (the
        # router refuses a planner off this network; the heuristic then
        # decides), the proposal's notice (the bus stamps it, so the phone
        # gets no words) and a run it starts (``create_session``).
        if any(g.local_only is True for g in goals):
            from ..providers.egress import local_only_scope

            with local_only_scope(True):
                return await self._deliberate_on(goals, cfg, wait=wait)
        return await self._deliberate_on(goals, cfg, wait=wait)

    async def _deliberate_on(self, goals: list[GoalRecord], cfg: Any, *, wait: bool) -> dict:
        """The body of :meth:`deliberate` once there is something to decide."""
        context = self._gather_context(goals)
        decision = await self._decide(context, goals)
        goal = self._resolve_goal(decision.get("goal_id"), goals)
        proposal, created = self._find_or_create_proposal(goal, decision)
        out: dict[str, Any] = {
            "ran": True,
            "proposal_id": proposal.id,
            "goal_id": goal.id,
            "risk": proposal.risk,
            "executed": False,
            "deduped": not created,
            "auto_reason": "deduped" if not created else "",
            "dry_run": bool(getattr(cfg, "autonomy_dry_run", False)),
        }
        if not created:
            return out  # an equivalent proposal is already queued — don't re-act
        await self.p.event_bus.publish(
            EventType.AUTONOMY_PROPOSED,
            {
                "proposal_id": proposal.id,
                "goal_id": goal.id,
                "title": proposal.title,
                "risk": proposal.risk,
            },
        )
        # Serialize the check->book span so concurrent ticks can't over-spend.
        async with self._exec_lock:
            may, reason = self._may_autoexecute(goal, proposal.risk)
            out["auto_reason"] = reason
            if may and self.orchestrator is not None:
                from ..providers.egress import LocalOnlyRefused

                try:
                    session = await self._execute(proposal, goal, wait=wait)
                except LocalOnlyRefused as exc:
                    # H-1 review 3: Local only work whose model has left this
                    # network is refused by name; the pulse says so in its
                    # outcome (it never raises) and the proposal stays
                    # pending, where its Approve gives the same refusal.
                    log.info("autonomy run not started: %s", exc)
                    out["auto_reason"] = str(exc)
                    return out
                out["executed"] = True
                out["session_id"] = session.id if session else None
        return out

    def _all_backlogs_full(self, goals: list[GoalRecord]) -> bool:
        """True if EVERY active goal already has a full pending backlog — a fresh
        deliberation could only dedupe or be capped, so the LLM call is pure waste."""
        goal_ids = [g.id for g in goals]
        if not goal_ids:
            return False
        with session_scope(self.p.engine) as db:
            rows = list(
                db.exec(
                    select(ProposalRecord).where(
                        ProposalRecord.goal_id.in_(goal_ids),
                        ProposalRecord.status == "pending",
                    )
                )
            )
        counts: dict[str, int] = {}
        for r in rows:
            counts[r.goal_id] = counts.get(r.goal_id, 0) + 1
        return all(counts.get(gid, 0) >= _MAX_PENDING_PER_GOAL for gid in goal_ids)

    def _find_or_create_proposal(
        self, goal: GoalRecord, decision: dict
    ) -> tuple[ProposalRecord, bool]:
        """Dedupe + cap the pending backlog: reuse an identical pending proposal,
        or refuse to grow past the per-goal cap. Returns (proposal, created)."""
        title = decision["title"][:200]
        with session_scope(self.p.engine) as db:
            pending = list(
                db.exec(
                    select(ProposalRecord)
                    .where(
                        ProposalRecord.goal_id == goal.id,
                        ProposalRecord.status == "pending",
                    )
                    .order_by(ProposalRecord.created_at)
                )
            )
        for p in pending:  # identical action already queued — reuse it
            if p.title == title:
                return p, False
        if len(pending) >= _MAX_PENDING_PER_GOAL:  # backlog full — don't pile up
            return pending[0], False
        rec = self._create_proposal(
            goal_id=goal.id,
            title=decision["title"],
            rationale=decision["rationale"],
            agent_type=decision["agent_type"],
            task=decision["task"],
            risk=decision["risk"],
            # H-1: a Local only goal's proposal quotes its words, and (H-1
            # review) ANY proposal a Local only pulse writes may: that pulse
            # read a Local only goal's words. So the work on it is Local only
            # whether it runs now or on an Approve later (``_execute``).
            local_only=goal.local_only is True or _local_only_now(),
        )
        return rec, True

    def _gather_context(self, goals: list[GoalRecord]) -> dict[str, Any]:
        # 03-a review: a suggestion from the owner's record (``source``
        # "notice") is not this engine's backlog, and its title can quote a
        # Local only chat's words: it never reaches the deliberation model.
        # H-1: nor does a Local only goal's proposal, unless this pulse is
        # itself Local only (``deliberate``).
        from ..providers.egress import local_only_now

        home = local_only_now()
        pending = [
            p for p in self.list_proposals(status="pending")
            if p.source != "notice" and (home or p.local_only is not True)
        ]
        events = [
            {"type": e.type, "ts": e.ts}
            for e in list(self.p.event_bus.history)[-_RECENT_EVENTS:]
        ]
        used_actions, used_tokens = self._global_window_usage()
        cfg = self.p.config
        return {
            "goals": [
                {
                    "id": g.id, "text": g.text, "priority": g.priority,
                    "category": g.category, "autonomy_level": g.autonomy_level,
                }
                for g in goals
            ],
            "open_proposals": [
                {"id": p.id, "title": p.title, "goal_id": p.goal_id} for p in pending
            ],
            "recent_events": events,
            "budget_remaining": {
                "actions": max(0, int(getattr(cfg, "autonomy_max_actions_per_day", 5)) - used_actions),
                "tokens": max(0, int(getattr(cfg, "autonomy_max_tokens_per_day", 50000)) - used_tokens),
            },
        }

    async def _decide(self, context: dict, goals: list[GoalRecord]) -> dict:
        """Make the single lightweight decision call (injected or via router)."""
        raw: Any = None
        if self._deliberator is not None:
            raw = self._deliberator(context)
            if inspect.isawaitable(raw):
                raw = await raw
        else:
            raw = await self._router_decide(context)
        return self._normalize(raw, goals)

    async def _router_decide(self, context: dict) -> dict | None:
        """One lightweight PLANNER call asking for the highest-value next action.

        No tools are offered (we want a short text/JSON answer, not a session), so
        this is far cheaper than running a full agent loop per tick.
        """
        from ..providers.adapters.base import LLMMessage

        system = (
            get_agent_definition(AgentType.PLANNER).system_prompt
            + "\n\nYou are the Motivation Layer. Given the standing goals, open "
            "proposals, recent events, and remaining budget, choose the SINGLE "
            "highest-value next action. Reply ONLY with a compact JSON object: "
            '{"goal_id": str, "title": str, "rationale": str, '
            '"agent_type": "builder"|"planner"|"researcher"|"automation", '
            '"task": str, "risk": "low"|"med"|"high"}. Prefer low-risk, concrete, '
            "reversible actions; rate anything that touches the outside world or is "
            "hard to undo as high risk."
        )
        prompt = json.dumps(context, default=str)[:6000]
        try:
            route = await self.p.router.complete(
                system=system,
                messages=[LLMMessage(role="user", content=prompt)],
                tools=[],
            )
        except Exception:  # noqa: BLE001 - never let a model error break the tick
            log.exception("deliberation model call failed; using heuristic fallback")
            return None
        return self._parse_json(route.response.text)

    @staticmethod
    def _parse_json(text: str) -> dict | None:
        text = (text or "").strip()
        if not text:
            return None
        # Tolerate a fenced or chatty reply by extracting the first {...} span.
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else None
        except (TypeError, ValueError):
            return None

    def _normalize(self, raw: dict | None, goals: list[GoalRecord]) -> dict:
        """Coerce any decision (incl. None / garbage) into a valid proposal dict.

        The heuristic fallback guarantees the offline/mock path always yields a
        sound proposal: advance the highest-priority active goal with a low-key
        planning action rated medium risk (so it does NOT auto-execute on a bare
        ``act_low`` dial without an explicit risk).
        """
        top = goals[0]  # list_goals is ordered by priority desc
        raw = raw if isinstance(raw, dict) else {}

        agent = str(raw.get("agent_type") or "builder").lower()
        valid_agents = {a.value for a in AgentType}
        if agent not in valid_agents:
            agent = "builder"

        risk = str(raw.get("risk") or "med").lower()
        if risk not in RISKS:
            risk = "med"

        task = str(raw.get("task") or "").strip()
        goal_id = raw.get("goal_id")
        goal = self._resolve_goal(goal_id, goals)
        if not task:
            task = (
                f"Make concrete progress on the standing goal: {goal.text}. "
                "Take one small, reversible step and summarise what you did."
            )
        title = str(raw.get("title") or "").strip() or f"Advance: {goal.text[:80]}"
        rationale = str(raw.get("rationale") or "").strip() or (
            "Highest-priority active goal with no in-flight work toward it."
        )
        return {
            "goal_id": goal.id,
            "title": title,
            "rationale": rationale,
            "agent_type": agent,
            "task": task,
            "risk": risk,
        }

    @staticmethod
    def _resolve_goal(goal_id: Any, goals: list[GoalRecord]) -> GoalRecord:
        if goal_id:
            for g in goals:
                if g.id == goal_id:
                    return g
        return goals[0]

    # -- execution ---------------------------------------------------------

    async def _execute(
        self, proposal: ProposalRecord, goal: GoalRecord, *, wait: bool, chat_thread_id: str = ""
    ) -> Any:
        """Spawn the proposal's action as a real session and book the budget.

        Called only after governance has cleared it (auto-exec) or a human has
        approved it. Token usage is read back from the run when ``wait`` so the
        rolling budget reflects real spend.
        """
        action = proposal.decoded_action()
        agent_type = AgentType.BUILDER
        try:
            agent_type = AgentType(action.get("agent_type", "builder"))
        except ValueError:
            agent_type = AgentType.BUILDER
        # A MAINTAINER proposal patches Iron Jarvis's OWN source, so route it onto a
        # self-dev worktree (review-gated, never auto-merge). create_session raises
        # when self_dev_enabled is off, so approval FAILS CLOSED on that gate rather
        # than silently running a maintainer in a throwaway workspace.
        is_self_dev = agent_type == AgentType.MAINTAINER
        task = action.get("task", goal.text)
        workspace_root = None
        if getattr(proposal, "source", "") == "notice" and action.get("how") == "run":
            # Next leaps 03-a: a suggestion from the record (files a watcher
            # saw arrive) runs IN ITS FOLDER, and its task is the owner's own
            # watcher task (or a fixed sentence written in code) with the
            # facts fenced as data, never the facts as an instruction.
            from .notices import run_task

            task = run_task(proposal)
            workspace_root = (proposal.folder or "").strip() or None
        # ``origin="autonomy"`` (v1.231.0, audit N4/AE17): the TX-01 stamp
        # this door never applied; the runtime's ask allowlist reads it.
        session = await self.orchestrator.create_session(
            task,
            agent_type,
            self_dev=is_self_dev,
            origin="autonomy",
            **({"workspace_root": workspace_root} if workspace_root else {}),
            # 03-b: a Yes on the line under a chat reply: the run's last line
            # comes home to that chat (passed only then, so every other run
            # is created exactly as before).
            **({"chat_thread_id": chat_thread_id} if chat_thread_id else {}),
            # H-1: work on a goal recorded inside Local only work is Local
            # only (refused by name when its model leaves this network), an
            # Approve pressed later included; and (H-1 review) so is work on
            # any proposal a Local only pulse wrote, the same whether it runs
            # in that pulse or on an Approve later. Passed only then.
            **({"options": {"local_only": True}}
               if getattr(goal, "local_only", False) is True or getattr(proposal, "local_only", False) is True
               else {}),
        )
        # Book the action against the budget NOW (before the run finishes) so a
        # concurrent tick can't double-spend; mark the proposal executed durably.
        # v1.505.0 (north-star 5.4): off the loop, still awaited (the callers
        # hold ``_exec_lock``, an asyncio lock, across it) and still before
        # ``autonomy.executed`` is published.
        await _off_loop(
            functools.partial(self._book, proposal.id, goal.id, session.id, tokens=0)
        )
        await self.p.event_bus.publish(
            EventType.AUTONOMY_EXECUTED,
            {"proposal_id": proposal.id, "goal_id": goal.id, "session_id": session.id},
            session_id=session.id,
        )

        if wait:
            # Tests + synchronous callers: run to completion and reconcile spend.
            try:
                ran = await self.orchestrator.run_session(session.id)
                tokens = int(getattr(ran, "input_tokens", 0)) + int(
                    getattr(ran, "output_tokens", 0)
                )
                await _off_loop(self._reconcile_tokens, proposal.id, goal.id, tokens)
            except Exception:  # noqa: BLE001 - a failed autonomous run still counts
                log.exception("autonomous session %s failed", session.id)
        else:
            # Daemon tick: actually run it, in the background, cancellable like any
            # other session. Reconcile real token spend once it completes.
            async def _run_and_book(_sid=session.id, _pid=proposal.id, _gid=goal.id):
                try:
                    ran = await self.orchestrator.run_session(_sid)
                    await _off_loop(
                        self._reconcile_tokens,
                        _pid, _gid,
                        int(getattr(ran, "input_tokens", 0))
                        + int(getattr(ran, "output_tokens", 0)),
                    )
                except asyncio.CancelledError:  # pragma: no cover
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("autonomous session %s failed", _sid)

            try:
                task = asyncio.create_task(_run_and_book())
                self.orchestrator.register_running(session.id, task)
            except RuntimeError:  # pragma: no cover - no running loop
                log.warning("no event loop to run autonomous session %s", session.id)
        return session

    def _book(self, proposal_id: str, goal_id: str, session_id: str, *, tokens: int) -> None:
        """Mark a proposal executed + increment the goal's action budget (durable)."""
        with session_scope(self.p.engine) as db:
            p = db.get(ProposalRecord, proposal_id)
            if p is not None:
                p.status = "executed"
                p.session_id = session_id
                p.tokens = tokens
                db.add(p)
            g = db.get(GoalRecord, goal_id)
            if g is not None:
                g.actions_taken += 1
                g.tokens_spent += tokens
                g.last_acted_at = utcnow()
                db.add(g)
            db.commit()

    def _reconcile_tokens(self, proposal_id: str, goal_id: str, tokens: int) -> None:
        """Add the run's real token spend to the proposal + goal after completion."""
        if tokens <= 0:
            return
        with session_scope(self.p.engine) as db:
            p = db.get(ProposalRecord, proposal_id)
            if p is not None:
                p.tokens += tokens
                db.add(p)
            g = db.get(GoalRecord, goal_id)
            if g is not None:
                g.tokens_spent += tokens
                db.add(g)
            db.commit()

    def reconcile_executing_proposals(self) -> int:
        """Boot recovery for the H1 claim window: a hard crash between approve()'s
        claim (status→executing) and _book (status→executed) leaves a proposal
        durably 'executing' — invisible to the pending list and non-retryable
        (approve/_claim_for_execution accept only pending/approved). Reset any such
        orphan back to 'pending' on boot so it can be approved again (mirrors
        reconcile_interrupted_sessions for sessions). Returns the count reset."""
        with session_scope(self.p.engine) as db:
            rows = list(
                db.exec(select(ProposalRecord).where(ProposalRecord.status == "executing"))
            )
            for p in rows:
                p.status = "pending"
                # 03-d: a Yes that never finished starting is no answer (as
                # in _reset_proposal_status): a later Yes stamps its own time.
                p.decided_at = None
                db.add(p)
            if rows:
                db.commit()
        return len(rows)

    def _claim_for_execution(self, proposal_id: str) -> bool:
        """Atomically transition pending/approved → executing; True iff WE claimed
        it. A compare-and-set so two concurrent approvals of one proposal can't both
        pass the status check and double-run it / double-book the budget."""
        with session_scope(self.p.engine) as db:
            p = db.get(ProposalRecord, proposal_id)
            if p is None or p.status not in ("pending", "approved"):
                return False
            p.status = "executing"
            if p.decided_at is None:
                # 03-d: a Yes is an answer WHEN it is pressed (the order of
                # a kind's answers, ``notice_learning``, reads it).
                p.decided_at = utcnow()
            db.add(p)
            db.commit()
            return True

    def _reset_proposal_status(self, proposal_id: str, status: str) -> None:
        with session_scope(self.p.engine) as db:
            p = db.get(ProposalRecord, proposal_id)
            if p is not None:
                p.status = status
                if status == "pending":
                    # 03-d: a Yes that could not start is no answer.
                    p.decided_at = None
                db.add(p)
                db.commit()

    async def approve(self, proposal_id: str, *, wait: bool = False, chat_thread_id: str = "") -> Any:
        """Human approval path: execute a pending proposal as a real session.

        Bypasses the autonomy DIAL (a human said yes) but still books budget and
        refuses to act when the global kill switch is engaged.

        ``chat_thread_id`` (next leaps 03-b): the saved chat whose line under
        a reply was answered Yes (the route checked it): the run it starts
        writes its last line home there (``orchestrator.create_session``'s
        own field)."""
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(f"unknown proposal '{proposal_id}'")
        if proposal.status not in ("pending", "approved"):
            raise ValueError(f"proposal is already {proposal.status}")
        if getattr(proposal, "source", "") == "notice" and proposal.decoded_action().get("how") != "run":
            # Next leaps 03-a: a Yes to "pick it up" STARTS NOTHING. It opens
            # a new chat in that folder (the route answers the door), where
            # the folder's card and Continue wait for the owner's own press.
            # So Emergency stop does not refuse it: nothing runs. 03-c: "ask"
            # (mail waiting for a reply) opens a new chat with its request
            # in the box, never sent; any "how" but "run" starts nothing.
            from .notices import door_for

            door = door_for(proposal)
            if not await _off_loop(self._set_decided, proposal_id, "approved", ("pending",)):
                current = self.get_proposal(proposal_id)
                raise ValueError(f"proposal is already {current.status if current else 'gone'}")
            return NoticeDoor(door)
        if getattr(self.p.config, "autonomy_kill_switch", False):
            raise PermissionError(EMERGENCY_STOP_YES)
        if self.orchestrator is None:
            raise RuntimeError("no orchestrator wired to execute the proposal")
        # Serialize the claim→execute span (same lock deliberate() uses) and claim
        # the proposal atomically, so a double-clicked/retried/two-tab Approve runs
        # it exactly ONCE instead of spawning two sessions + double-booking budget.
        async with self._exec_lock:
            # v1.505.0: the claim's write is off the loop; the asyncio lock
            # still holds the whole claim→execute span.
            if not await _off_loop(self._claim_for_execution, proposal_id):
                current = self.get_proposal(proposal_id)
                raise ValueError(
                    f"proposal is already {current.status if current else 'gone'}"
                )
            proposal = self.get_proposal(proposal_id)  # refresh (now 'executing')
            goal = self.get_goal(proposal.goal_id) if proposal.goal_id else None
            if goal is None:  # backlog proposal with no goal — synthesise a throwaway
                goal = GoalRecord(id=proposal.goal_id or "goal_adhoc", text=proposal.title)
            try:
                return await self._execute(proposal, goal, wait=wait, chat_thread_id=chat_thread_id)
            except PermissionError as exc:
                # A maintainer (self-mod) proposal when self_dev_enabled is off:
                # release the claim back to pending and tell the approver.
                await _off_loop(self._reset_proposal_status, proposal_id, "pending")
                raise PermissionError(
                    f"cannot run this self-modifying proposal: {exc}. "
                    "Enable self_dev_enabled in Settings to let the Maintainer patch "
                    "Iron Jarvis's own source (still review-gated)."
                ) from exc
            except Exception:
                # Any other failure before _book durably marked it executed: release
                # the claim so the proposal is retryable, not stuck 'executing'.
                await _off_loop(self._reset_proposal_status, proposal_id, "pending")
                raise

    def _set_decided(self, proposal_id: str, status: str, only_from: tuple[str, ...]) -> bool:
        """Compare-and-set ``status`` (with ``decided_at``) on a proposal in
        one of ``only_from``; True iff WE changed it (03-a: two presses of
        one Yes open one chat)."""
        with session_scope(self.p.engine) as db:
            p = db.get(ProposalRecord, proposal_id)
            if p is None or p.status not in only_from:
                return False
            p.status = status
            p.decided_at = utcnow()
            db.add(p)
            db.commit()
            return True

    def reject(self, proposal_id: str) -> ProposalRecord | None:
        with session_scope(self.p.engine) as db:
            rec = db.get(ProposalRecord, proposal_id)
            if rec is None:
                return None
            rec.status = "rejected"
            # 03-a: a No is final for that subject (motivation/notices reads it).
            rec.decided_at = utcnow()
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return rec

    # -- goal sources: EventBus -> suggest-only backlog --------------------

    #: notable signals worth surfacing as a candidate (suggest-only) backlog item.
    _EVENT_BACKLOG: dict[str, tuple[str, str, str]] = {
        # event type -> (title, task, risk)
        EventType.PROVIDER_FAILED: (
            "A model provider just failed",
            "A model provider failed. Investigate why and report whether a "
            "connection needs attention; do not change credentials.",
            "low",
        ),
        EventType.REVIEW_REQUESTED: (
            "A change is awaiting your review",
            "Summarise the pending review so the user can decide quickly.",
            "low",
        ),
    }

    def on_event(self, event: Any) -> ProposalRecord | None:
        """EventBus handler: map a notable signal to a suggest-only backlog item.

        Guarded on ``autonomy_enabled`` so the DEFAULT install + the test suite
        see zero new rows. Cheap + non-spammy: it never executes, and dedupes
        against an existing pending backlog item with the same title.
        """
        if not getattr(self.p.config, "autonomy_enabled", False):
            return None
        etype = getattr(event, "type", None) or (
            event.get("type") if isinstance(event, dict) else None
        )
        spec = self._EVENT_BACKLOG.get(etype)
        if spec is None:
            return None
        title, task, risk = spec
        try:
            with session_scope(self.p.engine) as db:
                existing = db.exec(
                    select(ProposalRecord).where(
                        ProposalRecord.title == title,
                        ProposalRecord.status == "pending",
                        ProposalRecord.source == "event",
                    )
                ).first()
                if existing is not None:
                    return None  # already surfaced — don't spam
            return self._create_proposal(
                goal_id=None,
                title=title,
                rationale=f"Triggered by event {etype}.",
                agent_type="builder",
                task=task,
                risk=risk,
                source="event",
            )
        except Exception:  # noqa: BLE001 - a bad event must never break the bus
            log.exception("autonomy backlog mapping failed for %s", etype)
            return None

    # -- morning briefing --------------------------------------------------

    def briefing(self, notify: bool = False) -> dict:
        """Summarise recent self-activity + pending proposals (optionally pushed)."""
        cutoff = utcnow() - timedelta(hours=_BUDGET_WINDOW_HOURS)
        active = self.list_goals(status="active")
        pending = self.list_proposals(status="pending")
        with session_scope(self.p.engine) as db:
            recent = list(
                db.exec(
                    select(ProposalRecord).where(
                        ProposalRecord.status == "executed",
                        ProposalRecord.created_at >= cutoff,
                    )
                )
            )
        # 03-a review 3: a suggestion from the owner's record can quote a
        # Local only chat or name a client's folder, and this text may go to
        # the phone; it is counted, never quoted (D-03.2).
        own = [p for p in pending if p.source != "notice"]
        noticed = len(pending) - len(own)
        lines = [
            "Iron Jarvis — morning briefing",
            f"- Active goals: {len(active)}",
            f"- Actions I took in the last 24h: {len(recent)}",
            f"- Proposals awaiting your call: {len(own)}",
        ]
        for p in own[:5]:
            lines.append(f"  • [{p.risk}] {p.title}")
        if noticed:
            lines.append(f"- Suggestions about your work waiting on the Improvements page: {noticed}")
        text = "\n".join(lines)
        pushed = None
        if notify:
            try:
                pushed = self.p.notifier.notify(text)
            except Exception:  # noqa: BLE001
                log.exception("briefing notify failed")
        return {
            "text": text,
            "active_goals": len(active),
            "recent_actions": len(recent),
            "pending_proposals": len(pending),
            "pushed": pushed,
        }
