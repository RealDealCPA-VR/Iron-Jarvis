"""GoalEngine — one honest iteration of a standing goal at a time (G1, v1.208.0).

An *iteration* is one ordinary agent session: same orchestrator, same
permission engine, same ledger, same review posture. What the engine adds is
bookkeeping with teeth, in this order and nowhere else:

1. **Hard budget gate BEFORE spawning.** Any bound already reached refuses the
   iteration with an honest ``goal.iteration_refused`` event — the goal stays
   ``active`` (a budget is not a failure), and nothing is spawned, so a
   refused iteration costs zero. Wallclock is the figure ACCUMULATED across
   iterations; the gate runs pre-spawn, so an iteration that starts under
   budget runs to completion even if it crosses mid-flight (stated, not
   hidden).
2. **One session per iteration** — ``origin="goal:<id>"``, the goal's project
   threaded (context spine), the goal's pre-granted tools attached (the deny
   floor was refused at write time and is re-checked here — one rule set, two
   call sites).
3. **Spend from recorded truth**: the session row's token counts and
   ``eval.pricing.cost_for`` — never the model's own claims.
4. **The verifier is a LADDER, and the doer never grades itself unlabeled**
   (G2). Tier 1 ``"checks"`` is the workflows verified-steps machinery, not a
   rewrite: each check is a workflows ``expect:`` shape evaluated by
   ``WorkflowEngine._expect_failure`` against the session's LEDGER evidence
   (files from ``agents/outcome.session_result``, summary from the recorded
   row) — satisfies only when EVERY check passes. Tier 2 ``"adversarial"``
   runs any checks first (identically), THEN a fresh-context one-shot judge
   briefed to REFUTE satisfaction (``_judge_satisfaction`` — through
   ``platform.router.complete(..., tools=[])``, the consult/decompose seam,
   on the session's OWN provider); satisfied only when the checks pass AND
   the judge fails to refute. Tier 3 ``"judged"`` is the judge alone, and
   ``goal_view`` labels such a satisfaction loudly. No real provider ⇒ the
   judge cannot run ⇒ the iteration records
   :data:`VERIFICATION_PENDING_NOTE` and does NOT satisfy (the honest-mock
   rule — never a fabricated verdict, never a silent demotion to
   checks-only). ``kind:"manual"`` NEVER auto-satisfies.
5. **Checkpoint is deterministic**: session id, ledger-recorded files, the
   session's recorded summary — composed by code, never model-written in G1.
6. **The breaker trips honestly**: 3 failed iterations inside 30 minutes, OR
   3 failed iterations in a row at any spacing (v1.231.0 — a nightly goal
   fails 24 h apart and the window alone could never trip it) →
   ``state="tripped"`` + a ``goal.tripped`` event naming the reason (the
   renderer-watchdog pattern) — and a tripped goal refuses to iterate until
   explicitly reopened. A successful iteration resets the run of failures.
7. **Waiting is not work** (v1.231.0, AE13): the wall-clock an iteration is
   charged excludes the time its session sat parked on an approval
   (``ChatApprovals.waited_s``) — an unattended 3 am ask is five minutes of
   nobody working, and ``max_wallclock_s`` must not be eaten by it.

NOTHING HERE RUNS ON ITS OWN TIMER. Cadence comes from OUTSIDE: the scheduler
(a ``kind="goal"`` schedule dispatching :meth:`GoalEngine.run_iteration`) or a
manual "run now" route. This module never spawns a loop, never sleeps, never
re-arms itself — a goal that fires when nobody asked it to would be the exact
trust breach "suggest-don't-act" exists to prevent.

Restart survival: :meth:`rehydrate` runs at boot from the daemon lifespan's
``_rehydrate_step`` wiring, AFTER ``orchestrator.reconcile_interrupted_sessions``
(the session layer marks stranded sessions FAILED; this reconciles the goals
that were mid-iteration on top of that truth).

Events (string types, payload conventions per ``core/events.py`` neighbors,
session_id-tagged where a session exists): ``goal.created`` /
``goal.iteration_started`` / ``goal.iteration_completed`` /
``goal.iteration_refused`` / ``goal.satisfied`` / ``goal.tripped`` /
``goal.stopped``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any

from ..core.logging import get_logger
from ..core.models import AgentType, Session, SessionStatus
from ..core.db import session_scope
from .goal_list import LIST_INSTRUCTION, PROGRESS_TITLE, list_block
from .models import (
    TEAM_WORKER,
    GoalContractRecord,
    budget_exceeded,
    budget_reached_words,
    grants_violation,
    names_the_team,
)
from .store import GoalStore

log = get_logger("goals.engine")

# Canonical goal event names. Plain strings on purpose — the bus takes any
# string; the coordinator may hoist these onto core.events.EventType (a shared
# file this module does not touch).
GOAL_CREATED = "goal.created"
GOAL_ITERATION_STARTED = "goal.iteration_started"
GOAL_ITERATION_COMPLETED = "goal.iteration_completed"
GOAL_ITERATION_REFUSED = "goal.iteration_refused"
#: Idea 39 (39-a): the verdict words on a goal's report in its chat.
GOAL_REPORT_SATISFIED = "Satisfied"
GOAL_REPORT_NOT_YET = "Not yet"
GOAL_SATISFIED = "goal.satisfied"
GOAL_TRIPPED = "goal.tripped"
GOAL_STOPPED = "goal.stopped"
#: Leap 08-a (D-08.3): a goal reached its budget and PAUSED itself — published
#: ONCE per pause (``GoalStore.pause_for_budget`` is compare-and-set), never
#: once per fire. The bell's row (Add budget on Autonomy, or keep it paused)
#: and the goal's chat say it; it is not sent to the phone by default (G6).
GOAL_BUDGET_REACHED = "goal.budget_reached"

#: Leap 08-a: the agent a goal names cannot take this try (paused, out of its
#: allowance, supervisor-based, gone). The try is refused in the agent's own
#: sentence (``agents/resolve``: "remy is paused: day off"), the breaker is NOT
#: struck (the world is not broken, the agent is resting) and the goal stays
#: active. A goal is never MADE for such an agent: these words lead the
#: create door's refusal.
AGENT_REFUSED_LEAD = "That agent cannot work on a goal now"


#: H-1 / leap 08-a (review): what a Local only goal's breaker notice says in
#: place of the try's own words (a notice may leave this PC).
LOCAL_ONLY_TRIPPED_WORDS = "its tries failed several times in a row"


def _notice_name(goal: Any) -> dict[str, Any]:
    """H-1 / leap 08-a (review): the ``name`` a goal's event carries (the
    phone and the bell read it). A goal Local only work made is never named
    on a notice (its name was written by that work, and a notice may travel):
    ``{"name": "", "local_only": True}``, as ``goal.budget_reached`` does.
    Pure."""
    if getattr(goal, "local_only", False) is True:
        return {"name": "", "local_only": True}
    return {"name": goal.name}


def _tripped_reason(goal: Any, reason: str) -> str:
    """The breaker reason a ``goal.tripped`` notice may carry: a Local only
    goal's stays on its card (the try's words are its run's). Pure."""
    return LOCAL_ONLY_TRIPPED_WORDS if getattr(goal, "local_only", False) is True else reason


def _chat_of(goal: Any) -> dict[str, str]:
    """Idea 39 (39-a): ``{"chat_thread_id": id}`` for a goal set up from a
    chat (its try's event then names the chat its report went to), ``{}``
    otherwise so every other goal's event is as before. Pure."""
    chat = " ".join(str(getattr(goal, "chat_thread_id", "") or "").split())
    return {"chat_thread_id": chat} if chat else {}


#: Idea 39 (39-a, review): what a goal's chat is told about a try it did not
#: make, in plain words (the engine's reason, "budget exhausted: dollars spent
#: 1 has reached max_dollars 1", stays on the event and the Autonomy page).
REFUSED_BUDGET_WORDS = "It did not try: its budget is used up. The Autonomy page shows what it spent."
REFUSED_TRIPPED_WORDS = (
    "It did not try: it failed several times in a row, so it stopped. "
    "Reopen it on the Autonomy page to try again."
)
REFUSED_TOOLS_WORDS = (
    "It did not try: it is set to use a tool it may not run on its own. "
    "The Autonomy page shows which."
)
#: H-12: a try whose chat's Local only switch could not be read is NOT run
#: (it used to read as "not Local only" and run, on a cloud model if that was
#: the default). Said once per reason, like a Local only refusal.
LOCAL_ONLY_UNREAD_WORDS = "whether its chat is Local only could not be read, so nothing was sent"
#: Leap 08-d: a try of the team whose members' runs could not be read is a
#: failed try in these words, never "done" over runs nobody read.
TEAM_UNREAD_WORDS = "its team's runs could not be read, so whether each member finished is not known"


class LocalOnlyUnread(Exception):
    """H-12: the chat's Local only switch could not be read for a try; the
    try is refused (fail closed) in :data:`LOCAL_ONLY_UNREAD_WORDS`."""


def _cut_by_a_time_limit(member: Session) -> bool:
    """H-23: was this member STOPPED by a time limit, not by the user? Read
    from its own record: ``delegate`` and ``spawn_agent`` settle a member
    their time limit stopped CANCELLED with ``TIME_LIMIT_REASON`` as its
    summary (``orchestrator._finalize_cancelled(reason=...)``; a folder note
    may follow it), and a user's stop with other words. Pure; never raises."""
    if getattr(member, "status", None) is not SessionStatus.CANCELLED:
        return False
    try:
        from ..agents.delegate_tool import TIME_LIMIT_REASON

        return str(member.summary or "").lstrip().startswith(TIME_LIMIT_REASON)
    except Exception:  # noqa: BLE001 — unread: as before H-23
        return False


def refused_try_words(reason: str) -> str:
    """The plain sentence for a refused try's report (a budget used up, a
    tripped breaker, tools it may not run). Pure."""
    text = " ".join(str(reason or "").split())
    if text.startswith("budget exhausted"):
        return REFUSED_BUDGET_WORDS
    if text.startswith("goal is tripped"):
        return REFUSED_TRIPPED_WORDS
    if text.startswith("allowed_grants are not runnable"):
        return REFUSED_TOOLS_WORDS
    return f"It did not try: {text.rstrip('.')}." if text else "It did not try."


#: The standing instruction appended to every iteration task, after the
#: contract, the checkpoint block and (leap 08-b) the goal's list: "Take the
#: next items from the list. Add what you find. Report what remains."
_CONTINUE_INSTRUCTION = LIST_INSTRUCTION

#: Bounds on the deterministic checkpoint (it feeds the NEXT iteration's
#: prompt, so it is budgeted like any other injected context).
_CHECKPOINT_MAX_FILES = 50
_CHECKPOINT_MAX_REMAINING = 2000
#: Leap 08-a: how many of a goal's newest tries a "Done when" file is looked
#: for in (bounded: one ledger read each).
_EARLIER_TRIES_READ = 20

#: The breaker reason for a goal whose iteration session died with the daemon.
#: v1.354.0 (G30): in the app's name, the words the run's own summary uses
#: (``agents.orchestrator.RESTART_SUMMARY``) — it reaches the phone as
#: "Goal breaker tripped: <name> — stopped when Iron Jarvis restarted".
_INTERRUPTED_REASON = "stopped when Iron Jarvis restarted"

#: H-29: what the goal's checkpoint says (``spend_not_counted``) when a try's
#: session row is gone (or cannot be read) and its run records hold nothing of
#: it either (deleting a session deletes its runs, and its members can no
#: longer be found from it): said plainly, never a number made up. Review 4:
#: a member keeps its own row and runs after the try is deleted (nothing links
#: them to it any more), so the words never say that every record was gone.
SPEND_NOT_COUNTED_WORDS = (
    "What one try spent could not be counted: its own records were deleted or could not be read, "
    "and the work it handed to other agents can no longer be traced to it, "
    "so the budget does not include it."
)

#: H-23 review 5: a session in one of these has ended, so nothing of it
#: writes again and a marker left naming it can be counted.
_ENDED_STATUSES = frozenset({SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED})

#: HONEST-MOCK REFUSAL (G2). Recorded on the iteration when the adversarial/
#: judged tier's judge cannot run — no real provider, a route that resolved to
#: mock, or the call itself failing. The goal is NOT satisfied and NOT failed:
#: the work happened, the verdict is simply still owed. Never a fabricated
#: verdict (mock text is scripted), never a silent fallthrough to checks-only
#: (that would quietly demote the tier the user chose).
VERIFICATION_PENDING_NOTE = "verification pending — no model available to judge"

#: Wall-clock ceiling on one judge call (the consult tool's own bound).
_JUDGE_TIMEOUT_S = 120.0

#: The refute framing. The judge is briefed to ATTACK the satisfaction claim
#: from fresh context — the doer never grades itself unlabeled — and to
#: default to REFUTED when uncertain, so ambiguity fails closed.
_JUDGE_SYSTEM = (
    "You are an adversarial verifier with fresh context and no stake in the "
    "outcome. Your only job is to try to REFUTE the claim that a goal is "
    "satisfied. Only ledger-proven evidence counts: the files the session "
    "verifiably created or changed, and its recorded summary — prose claims "
    "without evidence count against satisfaction. Default to REFUTED when "
    "uncertain. Reply with exactly one line first — 'VERDICT: SATISFIED' or "
    "'VERDICT: REFUTED' — followed by a short reason."
)


def _goal_origin(goal_id: str) -> str:
    """The Session origin stamp for a goal iteration. Goal ids are
    ``goal_<hex12>`` (``new_id``), already inside the origin charset
    (``daemon/schemas._ORIGIN_RE``) and well under its 64-char cap."""
    return f"goal:{goal_id}"[:64]


def _names_a_full_path(name: Any) -> bool:
    """Leap 08-a (review 4): does a check's file name start at a root?
    ``goals/checker.names_a_full_path``, the one rule ``derive_checks``
    reads a full path by too. Pure."""
    from .checker import names_a_full_path

    return names_a_full_path(name)


def _after_marker(text: str, index: int) -> str:
    """The judge's reason after its VERDICT marker: separators stripped,
    bounded, first-line-ish. ``""`` when the verdict stood alone."""
    tail = text[index:].strip().lstrip("—–-:. ").strip()
    return tail[:300]


def _agent_type(name: str) -> AgentType:
    """Map the goal's ``agent_type`` string to an AgentType, default builder
    (the workflows convention — an unknown shape degrades, never raises)."""
    try:
        return AgentType(str(name or "builder"))
    except ValueError:
        return AgentType.BUILDER


def _breaker_reason(exc: BaseException, row: Any, platform: Any) -> str:
    """A goal iteration's failure in the run's plain words (readiness 12A
    review): ``failure_words.plain_reason`` — the sentence
    ``Orchestrator._finalize_failed`` puts after "The run failed: " in the
    run's own summary, with the run's provider as its hint (and never the
    run's folder note, which is not a reason). Never the class name or the
    raw text. Bounded; never raises."""
    try:
        from ..providers.failure_words import plain_reason

        return plain_reason(
            exc,
            manager=getattr(platform, "providers", None),
            provider=str(getattr(row, "provider", "") or ""),
        )[:400]
    except Exception:  # noqa: BLE001 — wording only
        return "the run could not finish"


class GoalEngine:
    """Runs goal iterations via the orchestrator. See the module docstring.

    ``orchestrator`` is the SHARED daemon orchestrator when the daemon wires
    this (cancel/observability reach the live session through it); bare
    callers/tests may pass none and get a lazily-built private one.
    """

    def __init__(self, platform, orchestrator=None) -> None:
        self.p = platform
        self._orch = orchestrator
        # The store carries the scheduler handle because EVERY state door runs
        # through the store (the resume route calls transition/reopen directly,
        # never this engine), and the schedule row must track the state no
        # matter which door was used (D2). A LAZY resolver, not the instance:
        # build_platform constructs this engine two lines BEFORE it attaches
        # platform.scheduler, so an __init__-time getattr binds None forever.
        self.store = GoalStore(
            platform.engine, scheduler=lambda: getattr(platform, "scheduler", None)
        )
        #: Goal ids with an iteration IN FLIGHT in this process — a scheduler
        #: double-fire or an overlapping "run now" is refused honestly instead
        #: of running two sessions against one budget row (the single-writer
        #: premise ``add_spend`` rests on). In-memory on purpose: a restart
        #: releases it, and :meth:`rehydrate` owns the durable half.
        self._iterating: set[str] = set()
        #: Leap 08-c (review): goal ids whose in-flight try a start WOKE, so a
        #: schedule's fire that meets it is refused quietly even once what
        #: wakes the goal was changed meanwhile.
        self._woken_now: set[str] = set()
        #: Leap 08-a: the agent each IN-FLIGHT try runs as (resolved at its
        #: gate), keyed by goal id; read by :meth:`_iterate` and
        #: :meth:`_run_session`, dropped when the try ends.
        self._who: dict[str, Any] = {}
        #: Leap 08-a: the agent of each running try, keyed by SESSION id, so
        #: :meth:`_run_session` (the test seam, one argument) runs it as that
        #: agent.
        self._who_by_session: dict[str, Any] = {}
        #: Strong refs to fire-and-forget event tasks published from sync
        #: contexts (rehydrate), until they settle — the orchestrator pattern.
        self._event_tasks: set[asyncio.Task] = set()

    # -- doors (the route/scheduler build against these) ----------------------

    @property
    def orch(self):
        if self._orch is None:
            from ..agents.orchestrator import Orchestrator  # lazy — heavy import

            self._orch = Orchestrator(self.p)
        return self._orch

    async def create_goal(self, **kwargs: Any) -> GoalContractRecord:
        """Validate + persist a goal and announce it (``goal.created``).

        Same keyword surface as :meth:`GoalStore.create`; raises ``ValueError``
        with the honest reason (deny-floor grant, unbounded budget, empty
        checks verifier, blank contract, rejected cron) for the route to map
        to a 400. A non-empty ``schedule`` creates the REAL scheduler row
        (D2 — the store owns that lifecycle; a cron the scheduler rejects
        refuses the whole create rather than selling a cadence that never
        fires).
        """
        agent = " ".join(str(kwargs.get("agent_name") or "").split())
        if names_the_team(agent):
            # Leap 08-d: "team" or "the team" is the team, kept as one word.
            agent = kwargs["agent_name"] = TEAM_WORKER
        if agent:
            # Leap 08-a: who works on it is checked NOW (the same helper a try
            # uses), so a goal is never made for an agent that is gone,
            # supervisor-based, paused or out of its allowance: refused in
            # the agent's own words. Off the loop (an agent read).
            why = await asyncio.to_thread(self._agent_refusal, agent)
            if why:
                raise ValueError(why)
        # Off the loop (SQLite, and the scheduler row a schedule adds).
        record = await asyncio.to_thread(lambda: self.store.create(**kwargs))
        await self.p.event_bus.publish(
            GOAL_CREATED,
            {
                "goal_id": record.id,
                **_notice_name(record),
                "state": record.state,
                "schedule": record.schedule,
                "verifier_kind": record.decoded_verifier()["kind"],
            },
        )
        return record

    async def stop_goal(self, goal_id: str) -> GoalContractRecord:
        """User-initiated terminal stop (valid from every non-terminal state).

        STOP ALWAYS WORKS (D5): if an iteration is IN FLIGHT (the checkpoint's
        ``running_session_id``), its session is CANCELLED through the
        orchestrator — merely preventing future runs while the current one
        keeps calling the model would make "Stop" a half-truth. The transition
        lands FIRST, so the iteration's cancel handler reads ``stopped`` and
        records the honest cancelled result; cancelled-by-stop is NOT a
        breaker failure (the user's decision is not evidence the world broke).
        The store's transition also disabled any schedule row (D2).
        """
        before = await asyncio.to_thread(self.store.get, goal_id)
        running_sid = ""
        if before is not None:
            running_sid = str(
                before.decoded_checkpoint().get("running_session_id") or ""
            )
        record = await asyncio.to_thread(self.store.transition, goal_id, "stopped")
        if running_sid:
            try:
                self.orch.cancel_session(running_sid)
            except (KeyError, ValueError):
                pass  # already finished / unknown — nothing left to stop
            except Exception:  # noqa: BLE001 — the stop itself already landed
                log.exception(
                    "could not cancel goal %s's running session %s",
                    goal_id,
                    running_sid,
                )
        stopped_home = (
            getattr(record, "local_only", False) is True
            or getattr(before, "local_only", False) is True
        )
        stopped_payload: dict[str, Any] = {"goal_id": goal_id}
        if stopped_home:
            stopped_payload["local_only"] = True
        await self.p.event_bus.publish(GOAL_STOPPED, stopped_payload)
        return record

    def resume_goal(self, goal_id: str) -> GoalContractRecord:
        """``POST /goals/{id}/resume`` (lifted v1.435.0 so chat's goal tools
        run the SAME door): paused → active through the guarded transition;
        TRIPPED → active through ``reopen`` so the breaker is cleared. Any
        other state raises the transition guard's ``ValueError`` verbatim.
        Blocking (SQLite)."""
        record = self.store.get(goal_id)
        if record is None:
            raise ValueError(f"no such goal: {goal_id}")
        if record.state == "tripped":
            return self.store.reopen(goal_id)
        return self.store.transition(goal_id, "active")

    def add_budget(self, goal_id: str, budget: dict[str, Any]) -> GoalContractRecord:
        """Leap 08-a: Add budget — the ONE door ``PATCH /goals/{id}`` and
        chat's ``goal_update`` (a goal from chat, ``budget``) both run: the
        new budget through the store's write-time rule (more than it has
        used), then a goal that PAUSED AT ITS BUDGET resumes (its schedule
        fires again). A goal paused by the user's own hand stays paused.
        Raises ``ValueError`` with the reason. Blocking (SQLite)."""
        before = self.store.get(goal_id)
        if before is None:
            raise ValueError(f"no such goal: {goal_id}")
        record = self.store.set_budget(goal_id, budget)
        if before.paused_for_budget():
            record = self.store.transition(goal_id, "active")
        return record

    async def mark_done(self, goal_id: str) -> GoalContractRecord:
        """Leap 08-a (review): Mark done — the ONE door ``POST
        /goals/{id}/done`` and chat's ``goal_update`` ``status: done`` both
        run, for a goal ONLY ITS OWNER can finish ("Only you can mark this
        done": ``verifier.kind == "manual"``). ``GoalStore.mark_done`` moves
        it to ``satisfied`` (its schedule stops) and refuses, in words, a goal
        Jarvis checks or one already finished. A try IN FLIGHT is cancelled,
        as Stop does (done means no more work on it). The owner's own press
        rings nothing (no ``goal.satisfied`` to the phone). Raises
        ``ValueError`` with the sentence."""
        before = await asyncio.to_thread(self.store.get, goal_id)
        if before is None:
            raise ValueError(f"no such goal: {goal_id}")
        running_sid = str(before.decoded_checkpoint().get("running_session_id") or "")
        record = await asyncio.to_thread(self.store.mark_done, goal_id)
        if running_sid:
            try:
                self.orch.cancel_session(running_sid)
            except (KeyError, ValueError):
                pass  # already finished
            except Exception:  # noqa: BLE001 — the goal is done either way
                log.exception("could not cancel goal %s's running try %s", goal_id, running_sid)
        return record

    def delete_goal(self, goal_id: str) -> list[str] | None:
        """``DELETE /goals/{id}`` (lifted v1.435.0, the route and chat's
        ``goal_delete`` both call it): the row and its schedule go, and the
        goal's standing grants are revoked (v1.299.0 — a goal-scoped grant
        has no other reader). Returns the revoked grant ids, or None when
        there is no such goal. Blocking (SQLite).

        Leap 08-a: a try IN FLIGHT is cancelled too (the checkpoint's
        ``running_session_id``), so the Undo of ``goal_start`` (which starts
        the first try at once) removes the goal AND stops its work, never
        leaving a run that spends for a goal that is gone."""
        before = self.store.get(goal_id)
        running_sid = (
            str(before.decoded_checkpoint().get("running_session_id") or "") if before is not None else ""
        )
        if not self.store.remove(goal_id):
            return None
        if running_sid:
            try:
                self.orch.cancel_session(running_sid)
            except (KeyError, ValueError):
                pass  # already finished
            except Exception:  # noqa: BLE001 — the goal is gone either way
                log.exception("could not cancel deleted goal %s's running try %s", goal_id, running_sid)
        # Leap 08-b: deleting a goal clears its list: the items are MOVED
        # aside for the delete's Undo (``put_back_list``), never deleted.
        self.set_aside_list(goal_id)
        revoked: list[str] = []
        grants = getattr(self.p, "grants", None)
        if grants is not None:
            try:
                for rec in grants.list("goal", goal_id):
                    grants.revoke(rec.id)
                    revoked.append(rec.id)
            except Exception:  # noqa: BLE001 — the goal is gone; say what was not revoked
                log.exception("standing grants of %s not revoked", goal_id)
        return revoked

    # -- the goal's list (leap 08-b) --------------------------------------------

    def list_store(self) -> Any:
        """The worklist store the goal's list lives in (the platform's), or
        None on a bare platform without one."""
        return getattr(self.p, "worklist", None)

    def list_view(self, goal_id: str, *, items: bool = False) -> "dict[str, Any] | None":
        """The goal's list for ``GET /goals`` (``{summary, words}``) and
        ``GET /goals/{id}`` (with ``items``). BLOCKING; never raises (no
        list read is None)."""
        from .goal_list import list_view

        try:
            return list_view(self.list_store(), goal_id, items=items)
        except Exception:  # noqa: BLE001 — the goal still shows, without its list
            log.warning("goal %s: its list could not be read", goal_id, exc_info=True)
            return None

    def set_aside_list(self, goal_id: str) -> int:
        """Clear a goal's list by MOVING its items to where the delete's
        Undo finds them (``worklist.store.removed_goal_board``); returns how
        many moved. Called by :meth:`delete_goal` and again after a try of a
        goal that was deleted while it ran (what that try added after the
        delete goes too). BLOCKING; never raises."""
        store = self.list_store()
        if store is None:
            return 0
        from ..worklist.store import removed_goal_board

        try:
            return int(store.move_board(store.board_for_goal(goal_id), removed_goal_board(goal_id))["moved"])
        except Exception:  # noqa: BLE001 — the goal is gone; its Undo still finds the list where it was
            log.warning("goal %s: its list was not set aside", goal_id, exc_info=True)
            return 0

    def put_back_list(self, goal_id: str) -> dict[str, int]:
        """The Undo of a delete: MOVE the goal's set-aside list back onto it;
        returns ``{"moved", "dropped"}`` (an item the goal's list holds again
        already stays as it is there). BLOCKING; raises when the list cannot
        be read, so the Undo says so."""
        store = self.list_store()
        if store is None:
            return {"moved": 0, "dropped": 0}
        from ..worklist.store import removed_goal_board

        return store.move_board(removed_goal_board(goal_id), store.board_for_goal(goal_id))

    def failed_items_door(self, board_id: str) -> str:
        """H-3 review 3: the press a list's failed items get on a run page
        (``goal_list.failed_items_door``, with the goal's state read now).
        BLOCKING (SQLite); never raises (a goal that cannot be read gets no
        press)."""
        from ..worklist.store import own_goal_of_board
        from .goal_list import failed_items_door

        goal_id = own_goal_of_board(board_id)
        state = None
        if goal_id:
            try:
                record = self.store.get(goal_id)
                state = record.state if record is not None else None
            except Exception:  # noqa: BLE001 — unsure: no press
                log.warning("goal %s: its state could not be read", goal_id, exc_info=True)
        return failed_items_door(board_id, state)

    def open_failed_again(self, board_id: str) -> int:
        """H-3 review 3: "Open the N failed items again" on a goal's try's
        page: the failed items of the goal's OWN list go back to still to do
        (``WorklistStore.reset_failed``; nothing done is touched, each keeps
        its note) and NOTHING STARTS: no run, no spend, no event. The goal's
        next try (Run now, its schedule, or once it is resumed or given more
        budget) reads the list as it is now and takes them up, inside the
        goal's budget check, counted on the goal. Raises
        :class:`~.goal_list.GoalTryDoorClosed` for any list
        :meth:`failed_items_door` gives no such press (a rehearsal's copy, a
        deleted goal's set-aside list, a finished goal), before anything is
        written. Returns how many were opened. BLOCKING (SQLite)."""
        from .goal_list import FAILED_DOOR_OPEN_AGAIN, GoalTryDoorClosed

        store = self.list_store()
        if store is None or self.failed_items_door(board_id) != FAILED_DOOR_OPEN_AGAIN:
            raise GoalTryDoorClosed()
        return int(store.reset_failed(board_id) or 0)

    def _release_list(self, goal_id: str) -> int:
        """At the START of a try: hand back every item a try that stopped
        was still holding (``WorklistStore.release_stopped``: a holder whose
        session is over; a helper still working keeps its own. H-3: a try is
        never continued or run again outside this engine).
        Returns how many. BLOCKING; never raises."""
        store = self.list_store()
        if store is None:
            return 0
        try:
            return int(store.release_stopped(store.board_for_goal(goal_id)) or 0)
        except Exception:  # noqa: BLE001 — the claim tool still re-offers a dead run's items
            log.warning("goal %s: its list's held items were not released", goal_id, exc_info=True)
            return 0

    def _list_block(self, goal_id: str, released: int = 0) -> str:
        """The list block a try's task carries (``goal_list.list_block``):
        the counts and the first items still to do, read now. BLOCKING;
        never raises (a list that cannot be read is said so)."""
        from ..worklist.models import PENDING
        from .goal_list import LIST_BLOCK_ITEMS, LIST_TITLE

        store = self.list_store()
        if store is None:
            return ""
        try:
            board = store.board_for_goal(goal_id)
            summary = store.summary(board)
            # The items the try can take: those held by a run still working
            # (a Continue beside it) are counted, never handed to it.
            pending = store.items(board, statuses=[PENDING], limit=LIST_BLOCK_ITEMS)
            return list_block(summary, pending, released=released)
        except Exception:  # noqa: BLE001 — the try still runs; the list says it could not be read
            log.warning("goal %s: its list could not be read for the try", goal_id, exc_info=True)
            return f"{LIST_TITLE}\n\nThe list could not be read this time: `worklist_status` reads it."

    def _copy_list_for(self, goal_id: str, rehearsal: str) -> str:
        """Copy a goal's list for a rehearsal of it; returns the copy's board
        ("" when there is no list store). BLOCKING; never raises (a copy that
        failed leaves the rehearsal an empty list, never the goal's own)."""
        store = self.list_store()
        if store is None:
            return ""
        from ..worklist.store import rehearsal_goal_board

        copy = rehearsal_goal_board(goal_id, rehearsal)
        try:
            store.copy_board(store.board_for_goal(goal_id), copy)
        except Exception:  # noqa: BLE001
            log.warning("goal %s: its list was not copied for the rehearsal", goal_id, exc_info=True)
        return copy

    def _clear_list_copy(self, copy: str) -> None:
        """Drop a rehearsal's copy of the list. BLOCKING; never raises."""
        store = self.list_store()
        if store is None or not copy:
            return
        try:
            store.clear(copy)
        except Exception:  # noqa: BLE001
            log.warning("a rehearsal's copy of a goal's list was not cleared (%s)", copy, exc_info=True)

    async def _tidy_list_of_gone_goal(self, goal_id: str) -> None:
        """After a try: when the goal was deleted while the try ran, what the
        try added to its list after the delete is set aside too, so a
        deleted goal's list stays clear. Never raises."""
        try:
            gone = await asyncio.to_thread(self.store.get, goal_id) is None
            if gone:
                await asyncio.to_thread(self.set_aside_list, goal_id)
        except Exception:  # noqa: BLE001
            log.warning("goal %s: its list was not tidied after its try", goal_id, exc_info=True)

    # -- who works on it (leap 08-a) --------------------------------------------

    def _resolve_who(self, goal: GoalContractRecord) -> Any:
        """WHO runs this goal's try: its ``agent_name`` resolved at THIS try
        through the one helper a schedule's and a rule's fire use
        (``agents/resolve.resolve_for_unattended``, ``who="goal"``): a custom
        agent with its definition, its own model pair, its job card and its
        allowance, a model team member held to its own model; else the goal's
        ``agent_type`` (builder), exactly as before. Raises
        ``UnattendedRefusal`` with the sentence. BLOCKING (an agent read).

        Leap 08-d: a goal given to the team (``names_the_team``) is worked by
        the team's coordinator, the builtin supervisor, before any agent of
        the user's own is looked up: its try is one objective
        (:meth:`_runs_as_team`)."""
        from ..agents.resolve import UnattendedAgent, resolve_for_unattended

        if names_the_team(getattr(goal, "agent_name", "")):
            return UnattendedAgent(agent_type=AgentType.SUPERVISOR)
        return resolve_for_unattended(
            self.p,
            str(getattr(goal, "agent_name", "") or ""),
            who="goal",
            default=_agent_type(goal.agent_type),
        )

    def _agent_refusal(self, agent_name: str) -> str:
        """The sentence that refuses ``agent_name`` for a goal, or "" when it
        can take one (the create door). BLOCKING; never raises but for the
        refusal it returns."""
        from ..agents.resolve import UnattendedRefusal, resolve_for_unattended

        if names_the_team(agent_name):
            return ""  # leap 08-d: the team can always be given a goal
        try:
            resolve_for_unattended(self.p, agent_name, who="goal")
        except UnattendedRefusal as exc:
            return f"{AGENT_REFUSED_LEAD}: {exc}."
        except Exception as exc:  # noqa: BLE001 — unsure: refuse, in words
            return f"{AGENT_REFUSED_LEAD}: it could not be read ({type(exc).__name__})."
        return ""

    async def _who_or_refusal(self, goal: GoalContractRecord) -> tuple[Any, str]:
        """``(who, "")`` or ``(None, sentence)`` for this try, the sentence
        being the agent's own (``agents/resolve``). Off the loop."""
        from ..agents.resolve import UnattendedRefusal

        try:
            return await asyncio.to_thread(self._resolve_who, goal), ""
        except UnattendedRefusal as exc:
            return None, str(exc) or "its agent cannot take it"
        except Exception as exc:  # noqa: BLE001 — never a silent run of another agent
            log.warning("goal %s: its agent could not be resolved", goal.id, exc_info=True)
            return None, f"its agent could not be read ({type(exc).__name__})"

    @staticmethod
    def _who_kwargs(who: Any) -> dict[str, Any]:
        """The ``create_session`` keywords a resolved agent adds: its model
        pair, its job card and (a custom agent) its roster name, so its own
        standing OKs apply beside the goal's. Passed ONLY when set, so a
        builtin goal's call is byte-identical to before."""
        out: dict[str, Any] = {}
        if who is None:
            return out
        for key in ("provider", "model", "max_steps", "approval_mode", "agent_name"):
            value = getattr(who, key, None)
            if value:
                out[key] = value
        return out

    # -- a goal given to the team (leap 08-d) -----------------------------------

    @staticmethod
    def _runs_as_team(goal: GoalContractRecord, who: Any) -> bool:
        """Is this try ONE OBJECTIVE of the team? A goal given to the team
        (``names_the_team``), and EVERY try that would run as a supervisor (a
        goal made before 08-d with ``agent_type`` or ``agent_name``
        "supervisor"): a supervisor hands the work to members, so its try is
        made through the mission door's own function and its cost on the goal
        is every run's. A custom agent never resolves to a supervisor (it is
        refused, ``agents/resolve``). Pure."""
        if names_the_team(getattr(goal, "agent_name", "")):
            return True
        kind = who.agent_type if who is not None else _agent_type(goal.agent_type)
        return kind is AgentType.SUPERVISOR

    async def _create_try(
        self, goal: GoalContractRecord, who: Any, task_text: str, *,
        options: "dict[str, Any] | None" = None, **create_kw: Any,
    ) -> Session:
        """Make the session of one try (or of a rehearsal of one), stamped
        ``goal:<id>``. A try of the team (:meth:`_runs_as_team`) is ONE
        objective, made by ``agents/objective.create_objective`` (the
        function ``POST /missions`` calls: a supervisor run, ``deliverable``,
        the project's team), with the try's own run options beside them;
        every other try is a run of its agent, the call exactly as before
        (``options`` passed only when the try has some). ``create_kw`` (a
        woken try's trust) rides either. Raises what ``create_session``
        raises (Local only refused by name, Emergency stop)."""
        who_kw = self._who_kwargs(who)
        if self._runs_as_team(goal, who):
            from ..agents.objective import create_objective

            provider = who_kw.pop("provider", None)
            return await create_objective(
                self.orch,
                task_text,
                engine=self.p.engine,
                origin=_goal_origin(goal.id),
                provider=provider,
                project_id=goal.project_id,
                options=options,
                allow_tools=goal.decoded_grants(),
                **who_kw,
                **create_kw,
            )
        return await self.orch.create_session(
            task_text,
            who.agent_type if who is not None else _agent_type(goal.agent_type),
            project_id=goal.project_id,  # context spine, threaded
            allow_tools=goal.decoded_grants(),
            origin=_goal_origin(goal.id),
            **({"options": options} if options is not None else {}),
            # Leap 08-a: its model pair, job card and (a custom agent) roster
            # name, so its own OKs apply beside the goal's. Passed only when
            # set: a builtin goal's call is as before.
            **who_kw,
            **create_kw,
        )

    def _try_runs(self, session_id: str) -> list[Session]:
        """Every run of one try: its own session first, then each member's
        (``agents/objective.run_tree``). BLOCKING; raises on a database
        fault."""
        from ..agents.objective import run_tree

        return run_tree(self.p.engine, session_id)

    def _members_of(self, session_id: str) -> list[Session]:
        """The runs a try handed work to (its tree without itself), ``[]``
        for a try that handed none. BLOCKING; raises on a database fault."""
        return [r for r in self._try_runs(session_id) if r.id != session_id]

    def _failed_member(self, session_id: str, *, team: bool) -> str:
        """Leap 08-d: "<member> failed: <its reason>" for the FIRST run under
        this try that failed (the order they were handed work), else "". Read
        for EVERY try (a planner-based agent hands work out too). A member the
        user stopped is not a failure (``CANCELLED``); H-23: a member a time
        limit stopped IS one (:func:`_cut_by_a_time_limit`: who stopped it, as
        its own record says). The reason is the member's own recorded summary,
        first line, bounded. BLOCKING; never raises. A tree that cannot be
        read fails a TEAM try in words (never "every member finished" unread);
        any other try keeps its own verdict, as before 08-d."""
        from ..agents.mission import display_name
        from ..agents.roster import session_roster_name

        try:
            members = self._members_of(session_id)
        except Exception:  # noqa: BLE001 — decided just below
            log.warning("try %s: its members could not be read", session_id, exc_info=True)
            return TEAM_UNREAD_WORDS if team else ""
        for m in members:
            if m.status is not SessionStatus.FAILED and not _cut_by_a_time_limit(m):
                continue
            name = display_name(session_roster_name(m) or "builder")
            text = str(m.summary or "").strip()
            for lead in ("The run failed:", "The run failed"):
                if text.startswith(lead):
                    text = text[len(lead):].strip()
                    break
            why = " ".join(text.splitlines()[0].split())[:200] if text else ""
            return f"{name} failed: {why}" if why else f"{name} failed"
        return ""

    def _report_options(self, goal: GoalContractRecord) -> dict[str, Any]:
        """``{"options": {...}}`` for a goal that reports to a chat, else
        ``{}``. BLOCKING (the chat's Local only switch, read for EACH try).

        H-12: the read FAILS CLOSED. A read that fails raises
        :class:`LocalOnlyUnread` (the caller refuses the try in its words)
        unless the goal itself was made inside Local only work, which runs
        Local only whatever its chat says."""
        from ..agents import chat_delivery as _cd

        chat = _cd.clean_chat_thread_id(getattr(goal, "chat_thread_id", "") or "")
        if not chat:
            return {}
        options: dict[str, Any] = {
            "chat_thread_id": chat,
            _cd.REPORT_OPTION: {"kind": "goal", "name": goal.name, "id": goal.id,
                                "href": "/autonomy", "by": _cd.REPORT_BY_SOURCE},
        }
        try:
            from ..providers.egress import thread_local_only_read

            local = thread_local_only_read(self.p.engine, chat)
        except Exception:  # noqa: BLE001 — unsure: decided just below
            log.warning("could not read whether goal %s's chat is Local only", goal.id, exc_info=True)
            local = None
        if local is None:
            if getattr(goal, "local_only", False) is not True:
                raise LocalOnlyUnread(LOCAL_ONLY_UNREAD_WORDS)
            local = True
        if local:
            options["local_only"] = True
        return {"options": options}

    def _try_options(self, goal: GoalContractRecord) -> dict[str, Any]:
        """``{"options": {...}}`` for one try, or ``{}``: the report options
        (:meth:`_report_options`) and, for a goal made inside Local only
        work (H-1, leap 08-a: ``GoalContractRecord.local_only``), Local only
        on EVERY try whatever its chat says now (refused by name at
        ``create_session`` when its model leaves this network). Only ever
        turns Local only on. BLOCKING; raises only :class:`LocalOnlyUnread`
        (H-12: the chat's switch could not be read; the try is refused)."""
        kw = self._report_options(goal)
        from ..providers.egress import local_only_now

        if getattr(goal, "local_only", False) is True or local_only_now():
            options = dict(kw.get("options") or {})
            options["local_only"] = True
            kw = {"options": options}
        # Intent-first release 5: the list the understanding step named when
        # the user described the goal rides every try; the step is never
        # asked on the try's task (it holds the goal's progress). A goal
        # made before release 5 has none: the word rules, as before.
        from ..capability_search import task_step as _task_step

        kept = _task_step.stored(getattr(goal, "understood_json", "") or "")
        if kept is not None:
            kw = {"options": {**dict(kw.get("options") or {}), _task_step.STEP_TOOLS_OPTION: kept}}
        from ..browser import unattended as _unattended

        if _unattended.wanted(getattr(goal, "browser", "")):
            # Next leaps 07-c: every try may use the Jarvis browser with
            # nobody there, inside each site's consent (the try's OWN option;
            # a rehearsed try holds no browser tool).
            kw = {"options": {**dict(kw.get("options") or {}), _unattended.RUN_OPTION: True}}
        return kw

    async def run_iteration(
        self, goal_id: str, rehearsal: str = "", *, by_person: bool = False,
        wake: "dict[str, Any] | None" = None,
    ) -> dict[str, Any]:
        """ONE iteration: gate → spawn → account → verify → checkpoint.

        ``wake`` (leap 08-c): the start that WOKE the goal
        (``goals/wake.wake_signal``; only ``goals/wake.GoalWaker`` passes
        it). Every gate below still applies, QUIETLY (no event, no report: a
        start nobody asked about never makes a notice); a start inside the
        goal's gap, or while a try runs, is HELD and starts one try once the
        gap has passed. A try that starts carries why in its task (fenced),
        runs carefully when an outside start woke it, and counts on the card.

        ``by_person`` (leap 06-c): the person pressed Run now. A goal Jarvis
        made in chat that waits to be kept (``mode`` not ``live``) runs only
        as a rehearsal or by the person's own Run now; every other door (its
        schedule, a fire on its way) is refused QUIETLY in words.

        ``rehearsal`` (leap 06-b): a REHEARSAL's id. The try runs once as a
        rehearsal (:meth:`_rehearse_try`): every change it would make is
        held, and it settles no spend against the budget, moves no
        checkpoint and strikes no breaker. Only ``tools/rehearsal_runs``
        passes it.

        Returns an honest result dict ``{ok, goal_id, state, reason?/status?,
        session_id?, iteration?, spent?, satisfied?, unmet?, note?}`` —
        refusals are ``ok=False`` WITH a ``goal.iteration_refused`` event,
        never silence. A crash ESCAPING the session layer once a session
        exists is caught too (D6): breaker failure with the real reason,
        marker cleared, wallclock/iteration accounted, and the honest failure
        dict returned — nothing re-raised, because a provider outage that
        records nothing could never trip the breaker it exists to trip.

        A HELD start (``wake["held"]``, the goal waker's tick) that is not
        held again is gone once this returns: it either started its try (the
        claim cleared it) or a gate refused it, and a refused one is dropped,
        as a fresh start that gate refused would be (review: kept, it was
        due again at every look and the waker's loop spun).
        """
        held = isinstance(wake, dict) and bool(wake.get("kind")) and bool(wake.get("held"))
        if not held:
            return await self._run_iteration(goal_id, rehearsal, by_person=by_person, wake=wake)
        result: Any = None
        try:
            result = await self._run_iteration(goal_id, rehearsal, by_person=by_person, wake=wake)
            return result
        finally:
            if not (isinstance(result, dict) and result.get("held")):
                await asyncio.to_thread(self._drop_held, goal_id, wake)

    async def _run_iteration(
        self, goal_id: str, rehearsal: str = "", *, by_person: bool = False,
        wake: "dict[str, Any] | None" = None,
    ) -> dict[str, Any]:
        """:meth:`run_iteration`'s body (see there)."""
        goal = await asyncio.to_thread(self.store.get, goal_id)
        if goal is None:
            return {"ok": False, "goal_id": goal_id, "reason": f"unknown goal '{goal_id}'"}
        if str(rehearsal or "").strip():
            return await self._rehearse_try(goal, str(rehearsal).strip())
        woke = isinstance(wake, dict) and bool(wake.get("kind"))

        def quiet(reason: str, **extra: Any) -> dict[str, Any]:
            # Leap 08-c: a woken try that does not start says nothing.
            return {"ok": False, "refused": True, "quiet": True, "goal_id": goal.id,
                    "state": goal.state, "reason": reason, **extra}

        if woke and goal.state != "active":
            return quiet(f"goal is {goal.state}")

        if goal.state != "active":
            reason = f"goal is {goal.state}"
            if goal.paused_for_budget():
                # Leap 08-a (D-08.3): a goal that paused at its budget says so
                # to whoever asks it to run (Run now, a fire already on its
                # way), QUIETLY: its ONE notice was sent when it paused, so no
                # event, no phone line, no chat report repeats it.
                return {
                    "ok": False,
                    "refused": True,
                    "goal_id": goal.id,
                    "state": goal.state,
                    "budget_reached": True,
                    "reason": "goal is paused: "
                    + budget_reached_words(goal.decoded_budget(), goal.decoded_spent()),
                }
            if goal.state == "tripped":
                breaker = goal.decoded_breaker()
                why = str(breaker.get("last_reason") or "").strip()
                reason = (
                    "goal is tripped (circuit breaker"
                    + (f": {why}" if why else "")
                    + ") — reopen it explicitly to continue"
                )
                # Idea 39 (39-a, review): a try the breaker refused is
                # reported in the goal's chat (a pause or a stop is the
                # user's own choice and says nothing).
                return await self._refuse(goal, reason, report=True)
            return await self._refuse(goal, reason)

        if not by_person:
            from ..tools import rehearse_first as RF

            if RF.mode_of("goal", goal) != RF.LIVE:
                # Leap 06-c (D-06.1): it waits to be kept. Quiet (no event,
                # no phone line, no chat report): its card and its row
                # already say it waits; the fire's row says it too.
                return {
                    "ok": False,
                    "refused": True,
                    "quiet": True,
                    "waiting": True,
                    "goal_id": goal.id,
                    "state": goal.state,
                    "reason": RF.GOAL_HELD_WORDS,
                }

        # Deny-floor re-check at spawn time (one rule set, two call sites —
        # the capability-store pattern): a row from an older build or a hand
        # edit must not arm a floor tool headlessly. Refuse, never strip —
        # silently running with fewer tools than the record claims would make
        # every failure that follows unexplainable.
        grants = goal.decoded_grants()
        floor_problem = grants_violation(grants)
        if floor_problem:
            if woke:
                return quiet(f"allowed_grants are not runnable: {floor_problem}")
            return await self._refuse(
                goal, f"allowed_grants are not runnable: {floor_problem}", report=True
            )

        # H-23 review 5: a running marker no try of this daemon holds (the
        # Undo of a delete puts one back) is counted BEFORE the budget gate
        # reads the books, so the next try never overwrites it unbilled. The
        # goal is claimed while the count runs off the loop (claimed on the
        # loop, so a second start meets "already running", never a second
        # count).
        if goal.decoded_checkpoint().get("running_session_id") and goal.id not in self._iterating:
            self._iterating.add(goal.id)
            try:
                goal = await asyncio.to_thread(self._count_a_left_marker, goal)
            finally:
                self._iterating.discard(goal.id)

        # HARD budget gate, BEFORE anything spawns. An exhausted budget is a
        # boundary, not a failure: leap 08-a (D-08.3) PAUSES the goal ONCE
        # (no breaker strike) and says so ONCE, instead of leaving it active
        # to be refused again at every fire. The pause disables its schedule.
        spent = goal.decoded_spent()
        exhausted = budget_exceeded(goal.decoded_budget(), spent)
        if exhausted:
            paused = await self._pause_at_budget(goal)
            return {
                "ok": False,
                "refused": True,
                "goal_id": goal.id,
                "state": paused.state if paused is not None else goal.state,
                # Review: the release's own sentence ("Budget reached: $5.00
                # of $5.00. Add more?"), which the fire's row and its one
                # phone line quote, never the gate's "max_dollars" words
                # (those stay in ``exhausted`` for whoever reads the engine).
                "reason": budget_reached_words(
                    (paused or goal).decoded_budget(), (paused or goal).decoded_spent()
                ),
                "exhausted": exhausted,
                "budget_reached": True,
            }

        if goal.id in self._iterating:
            if woke:
                # Leap 08-c: held (the newest start wins) and started once
                # this try has ended and the gap has passed.
                await asyncio.to_thread(self._take_wake, goal.id, wake, busy=True)
                return quiet("an iteration is already running for this goal", held=True)
            if not by_person and (goal.decoded_wake()["on"] or goal.id in self._woken_now):
                # Leap 08-c (review, D-08.3, G6): a goal that wakes on
                # something has a try running at any time, so its schedule's
                # fire (or another try nobody pressed Run now for) meeting
                # one is routine: refused QUIETLY (no event, no phone line,
                # no chat report; the fire's row says it), as a start that
                # woke it is held quietly in the other order. Run now still
                # answers why, out loud.
                return quiet("an iteration is already running for this goal")
            return await self._refuse(
                goal, "an iteration is already running for this goal"
            )
        # EMERGENCY STOP (v1.351.0, G13): an honest refusal (state untouched,
        # no breaker strike), never create_session's EmergencyStopOn escaping
        # as a 500 from the goal's Run now.
        _stop = getattr(self.orch, "emergency_stop_reason", None)
        _why = _stop(_goal_origin(goal.id)) if callable(_stop) else ""
        if _why:
            if woke:
                return quiet(_why)
            return await self._refuse(goal, _why)
        # Leap 08-a: WHO works on it, resolved at THIS try (an edit to the
        # agent applies to later tries). An agent that cannot take it (paused,
        # out of its allowance, supervisor-based, gone) refuses in its own
        # words: no session, no breaker strike, the goal stays active.
        # The try is marked running BEFORE that read (a thread hop): a second
        # try of this goal arriving during it (goal_start's first try and a
        # Run now, a fire and a Run now) meets "already running" above, never
        # a second session against one budget row (review, 08-a round 3).
        self._iterating.add(goal.id)
        why_not = ""
        held = False
        try:
            who, why_not = await self._who_or_refusal(goal)
            if not why_not and woke:
                # Leap 08-c: at most one try every gap: claimed here, inside
                # the overlap guard, so two starts at once start ONE try.
                held = await asyncio.to_thread(self._take_wake, goal.id, wake, busy=False) != "run"
            if not why_not and not held:
                self._who[goal.id] = who
                if woke:
                    self._woken_now.add(goal.id)
                # ``wake`` only for a woken try: every other call is as before.
                result = await self._iterate(
                    goal, iteration=int(spent["iterations"]) + 1, **({"wake": wake} if woke else {})
                )
        finally:
            self._iterating.discard(goal.id)
            self._woken_now.discard(goal.id)
            self._who.pop(goal.id, None)
            if str(getattr(goal, "wake_json", "") or ""):
                # Leap 08-c (review): a start held while this try ran is due
                # once it ends; the goal waker looks again (a try its
                # schedule or Run now started, too).
                from .store import notify_changed

                notify_changed(self.p.engine, goal.id)
        if held:
            return quiet("it woke inside its gap between tries; the start is held", held=True)
        if why_not:
            # Said ONCE per reason (review, D-08.3), never at every fire.
            return await self._refuse_once(goal, why_not)
        # Leap 08-b: a goal deleted while this try ran keeps its list clear.
        await self._tidy_list_of_gone_goal(goal.id)
        # Idea 39 (39-a): a goal set up from a chat reports each try there,
        # ONCE, after its checks (its run writes nothing itself). Leap 08-c
        # (D-08.3): a try nobody pressed Run now for reports only when it
        # changed something, a few a day, and always its finish.
        await self._report_try(goal, result, by_person=by_person, woke=woke)
        # Leap 08-a: the try that REACHED the budget pauses the goal right
        # away (a satisfied goal is done and is left alone), so no further
        # fire is even attempted; one notice.
        if isinstance(result, dict) and not result.get("satisfied"):
            live = await asyncio.to_thread(self.store.get, goal.id)
            if (
                live is not None
                and live.state == "active"
                and budget_exceeded(live.decoded_budget(), live.decoded_spent())
            ):
                paused = await self._pause_at_budget(live)
                if paused is not None:
                    result = {**result, "state": paused.state, "budget_reached": True}
        return result

    async def _pause_at_budget(self, goal: GoalContractRecord) -> "GoalContractRecord | None":
        """Leap 08-a: pause ``goal`` at its budget (``GoalStore.
        pause_for_budget``, compare-and-set) and, ONLY for the write that
        moved it, publish ONE ``goal.budget_reached`` (the bell's row) and
        write ONE report into the goal's chat: "Budget reached: $5.00 of
        $5.00. Add more?". A second fire, a race or a Run now finds it paused
        and says nothing new. Returns the record after; never raises."""
        try:
            record, now = await asyncio.to_thread(self.store.pause_for_budget, goal.id)
        except Exception:  # noqa: BLE001 — the gate still refused the try
            log.warning("goal %s could not pause at its budget", goal.id, exc_info=True)
            return None
        if record is None or not now:
            return record
        words = budget_reached_words(record.decoded_budget(), record.decoded_spent())
        payload: dict[str, Any] = {
            "goal_id": record.id,
            # H-1 / C9-B7: a Local only goal is never named on a notice and
            # stamps local_only=True so outbound webhooks and cloud channels
            # suppress it.
            **_notice_name(record),
            "words": words,
            "budget": record.decoded_budget(),
            "spent": record.decoded_spent(),
            **_chat_of(record),
        }
        try:
            await self.p.event_bus.publish(GOAL_BUDGET_REACHED, payload)
        except Exception:  # noqa: BLE001 — the pause stands
            log.warning("goal %s: budget notice not published", record.id, exc_info=True)
        await self._report_budget(record, words)
        return record

    async def _report_budget(self, goal: GoalContractRecord, words: str) -> None:
        """ONE report of a budget pause in the goal's chat ("Needs you" and
        the budget sentence), keyed by the pause so it is written once.
        Never raises."""
        try:
            from ..agents import chat_delivery as _cd
            from ..agents.outcome import WORD_NEEDS_YOU

            chat = await asyncio.to_thread(_cd.report_target_of, self.p.engine, "goal", goal.id)
            if not chat:
                return
            name_home = await asyncio.to_thread(self._name_home, goal, chat)
            at = goal.updated_at.isoformat() if goal.updated_at else ""
            report = {
                "kind": "goal", "name": "" if name_home else goal.name, "id": goal.id, "href": "/autonomy",
                "outcome": WORD_NEEDS_YOU, "reason": words,
                "key": f"goal:{goal.id}:budget:{at}",
            }
            await asyncio.to_thread(_cd.report_to_chat, self.p, chat, report)
        except Exception:  # noqa: BLE001 — the pause stands
            log.warning("goal %s could not report its budget pause", goal.id, exc_info=True)

    def _name_home(self, goal: GoalContractRecord, chat: str) -> bool:
        """H-1: a goal Local only work made reports into a chat that is NOT
        Local only (read now) without its words or its name. BLOCKING; a
        read that fails is not Local only, so the words stay home."""
        if not getattr(goal, "local_only", False):
            return False
        try:
            from ..providers.egress import thread_local_only

            return not thread_local_only(self.p.engine, chat)
        except Exception:  # noqa: BLE001
            return True

    async def _rehearse_try(self, goal: GoalContractRecord, rehearsal: str) -> dict[str, Any]:
        """Leap 06-b: ONE try of ``goal`` as a REHEARSAL. The same gates a
        real try meets refuse it in the same words (a goal that is finished,
        stopped or tripped, a budget reached, tools it may not run,
        Emergency stop), but a refusal here publishes nothing and reports
        nowhere: the rehearsal's report says it. A paused goal can be
        rehearsed (a goal that is not live yet is what a rehearsal is for).

        The try runs the goal's own task, agent, tools and project, with the
        rehearsal on its run (every change it would make is held), Local
        only when the goal's chat is. It touches none of the goal's books:
        no spend is settled against the budget, no checkpoint (not even the
        running marker) is written, no breaker is struck or reset, no state
        moves, no goal event is published, and the checks or the judge are
        not run (a held change has nothing to check, and the judge would be
        a second model call). When the goal reports to a chat, one rehearsed
        row says the report it would write there. Returns ``{ok, goal_id,
        session_id?, status?, reason?, refused?}``; never raises but for a
        cancellation of the caller itself."""
        from ..tools import rehearsal as _rehearsal

        def refused(reason: str) -> dict[str, Any]:
            return {"ok": False, "refused": True, "goal_id": goal.id, "state": goal.state, "reason": reason}

        if goal.state not in ("active", "paused"):
            if goal.state == "tripped":
                why = str(goal.decoded_breaker().get("last_reason") or "").strip()
                return refused(
                    "goal is tripped (circuit breaker" + (f": {why}" if why else "")
                    + ") — reopen it explicitly to continue"
                )
            return refused(f"goal is {goal.state}")
        floor_problem = grants_violation(goal.decoded_grants())
        if floor_problem:
            return refused(f"allowed_grants are not runnable: {floor_problem}")
        exhausted = budget_exceeded(goal.decoded_budget(), goal.decoded_spent())
        if exhausted:
            return refused(exhausted)
        _stop = getattr(self.orch, "emergency_stop_reason", None)
        _why = _stop(_goal_origin(goal.id)) if callable(_stop) else ""
        if _why:
            return refused(_why)
        # Leap 08-a: the rehearsal runs as the goal's own agent, refused in
        # the same words a real try is.
        who, why_not = await self._who_or_refusal(goal)
        if why_not:
            return refused(why_not)
        from ..agents import chat_delivery as _cd

        try:
            report_kw = await asyncio.to_thread(self._try_options, goal)
        except LocalOnlyUnread as exc:  # H-12: fail closed, like a real try
            return refused(str(exc))
        options: dict[str, Any] = {_rehearsal.REHEARSAL_OPTION: rehearsal}
        if (report_kw.get("options") or {}).get("local_only"):
            options["local_only"] = True  # Local only stays local
        from ..capability_search.task_step import STEP_TOOLS_OPTION as _STEP_TOOLS

        if (report_kw.get("options") or {}).get(_STEP_TOOLS):
            # Intent-first release 5: a rehearsed try is armed as a real one.
            options[_STEP_TOOLS] = report_kw["options"][_STEP_TOOLS]
        if await asyncio.to_thread(_cd.report_target_of, self.p.engine, "goal", goal.id):
            # A side door: the real try writes one report into the goal's chat.
            await asyncio.to_thread(
                lambda: _rehearsal.record_side_door(
                    self.p.engine, session_id=rehearsal, door="chat_delivery",
                    words="report this try in the chat the goal was set up from",
                )
            )
        # Leap 08-b: the rehearsed try works a COPY of the goal's list
        # (``worklist.store.rehearsal_goal_board``; its runs are pointed at it
        # by their rehearsal option), so it takes, finishes and adds exactly
        # as a real try would and the goal's own list is left as it was. Its
        # task shows the list as it is (no held item is released: that is the
        # goal's books). The copy is cleared when the rehearsal ends.
        copy = await asyncio.to_thread(self._copy_list_for, goal.id, rehearsal)
        try:
            task_text = await asyncio.to_thread(self._compose_task, goal)
            # Leap 08-d: a rehearsal of the team's goal is one objective too
            # (its members inherit the rehearsal, ``REHEARSAL_HELPERS``).
            session = await self._create_try(goal, who, task_text, options=options)
        except BaseException:
            await asyncio.to_thread(self._clear_list_copy, copy)
            raise
        self._who_by_session[session.id] = who
        try:
            session = await self._run_session(session)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # the rehearsal itself is being stopped
            return {"ok": False, "goal_id": goal.id, "session_id": session.id, "status": "cancelled"}
        except Exception as exc:  # noqa: BLE001 — a crashed try is a failed rehearsal
            row = await asyncio.to_thread(self._session_row, session.id) or session
            return {"ok": False, "goal_id": goal.id, "session_id": session.id, "status": "failed",
                    "reason": _breaker_reason(exc, row, self.p)}
        finally:
            self._who_by_session.pop(session.id, None)
            await asyncio.shield(asyncio.to_thread(self._clear_list_copy, copy))
        completed = session.status is SessionStatus.COMPLETED
        return {"ok": completed, "goal_id": goal.id, "session_id": session.id,
                "status": "completed" if completed else "failed"}

    def _take_wake(self, goal_id: str, wake: dict[str, Any], *, busy: bool) -> str:
        """Leap 08-c: count a start that reached the goal and claim its try
        (``run``) or hold it (``held``), compare-and-set under the wake lock
        (``goals/wake.take``). A held start is told to the goal waker, so its
        loop comes back for it. BLOCKING; never raises (unsure: held)."""
        from . import wake as _wake
        from .store import notify_changed

        try:
            _row, said = self.store.update_wake_state(
                goal_id, lambda state, row: _wake.take(state, row, wake, _wake.now(), busy=busy)
            )
        except Exception:  # noqa: BLE001 — unsure: nothing starts twice
            log.warning("goal %s: its wake could not be counted", goal_id, exc_info=True)
            return "held"
        if said != "run":
            notify_changed(self.p.engine, goal_id)
        return str(said or "held")

    def _drop_held(self, goal_id: str, wake: dict[str, Any]) -> None:
        """Leap 08-c (review): forget a held start that was tried and not
        held again, compare-and-set under the wake lock: only when the start
        held now is still that one (a newer start held meanwhile stays).
        BLOCKING; never raises."""
        tried = {k: v for k, v in wake.items() if k != "held"}

        def _drop(state: dict, _row: Any) -> bool:
            if state.get("held") == tried:
                state["held"] = None
                return True
            return False

        try:
            self.store.update_wake_state(goal_id, _drop)
        except Exception:  # noqa: BLE001 — the waker's floor keeps its loop calm
            log.warning("goal %s: its held start could not be dropped", goal_id, exc_info=True)

    def _note_wake_ran(self, goal_id: str) -> None:
        """Leap 08-c: a woken try started (the card's "ran"). BLOCKING;
        never raises."""
        def _ran(state: dict, _row: Any) -> None:
            state["ran"] = int(state.get("ran") or 0) + 1

        try:
            self.store.update_wake_state(goal_id, _ran)
        except Exception:  # noqa: BLE001 — the try runs all the same
            log.warning("goal %s: its woken try could not be counted", goal_id, exc_info=True)

    def _quiet_or_tell(self, goal: GoalContractRecord, result: dict[str, Any],
                       receipt: "dict[str, Any] | None", *, woke: bool,
                       reachable: bool = True) -> tuple[bool, str]:
        """Leap 08-c (D-08.3): does this try (not one a person started)
        write its report? ``goals/wake.decide_report`` over the ledger's
        receipt and the check's verdict, compare-and-set under the wake
        lock. ``reachable`` False (H-12, review): it has no chat, so a try
        it would tell uses up none of the day's three. BLOCKING; never
        raises (unsure: it tells).

        Leap 08-d (review 2): the ledger is EVERY run's of the try. The
        receipt is the try's own session's, so the runs it handed work to
        (a member of the team, a helper) are read beside it
        (``wake.members_ledger``): a member that changed a file, or left a
        question open, is the try's doing."""
        from . import wake as _wake

        try:
            view = self.list_view(goal.id) or {}
            signature = _wake.check_signature(result, view.get("summary"))
            members_changed, members_need_you = _wake.members_ledger(
                self.p.engine, result.get("session_id")
            )
            changed = _wake.ledger_changed(receipt) or members_changed
            satisfied = bool(result.get("satisfied"))
            # H-12: "tells you only when it finishes or needs you": a question
            # left unanswered (by the ledger), and a stop after its tries kept
            # failing (the breaker tripped on THIS try), are told.
            needs_you = _wake.ledger_needs_you(receipt) or members_need_you
            stopped = str(result.get("state") or "") == "tripped"
            _row, said = self.store.update_wake_state(
                goal.id,
                lambda state, row: _wake.decide_report(
                    state, row, at=_wake.now(), signature=signature, changed=changed,
                    satisfied=satisfied, woke=woke, needs_you=needs_you, stopped=stopped,
                    reachable=reachable,
                ),
            )
            return said if isinstance(said, tuple) else (True, "")
        except Exception:  # noqa: BLE001 — unsure: it tells (never hidden)
            log.warning("goal %s: whether to tell could not be read", goal.id, exc_info=True)
            return True, ""

    async def _report_try(
        self, goal: GoalContractRecord, result: dict[str, Any], *,
        by_person: bool = True, woke: bool = False,
    ) -> None:
        """Write ONE report of a try into the chat the goal was set up from:
        the verdict from the checks (satisfied, not yet with what is unmet,
        failed), then the try's own summary. A try the user stopped writes
        nothing. Leap 08-c (D-08.3): a try nobody pressed Run now for writes
        it only when it changed something by the ledger or its check says
        something new, at most a few a day; under "Tell me less" (H-12) only
        its finish, the stop after its tries kept failing, and a try that
        needs you (``wake.ledger_needs_you``). A quiet try leaves one line on
        the goal's page instead. A try that could not start is not reported
        here: its own refusal report says it (``_report_refused``).
        Never raises."""
        from ..agents import chat_delivery as _cd

        if not isinstance(result, dict) or result.get("status") == "cancelled" or result.get("refused"):
            # A refused try (leap 08-a: its model refused by name inside the
            # try) was said by its own refusal report.
            return
        # Review: read where the goal reports NOW (Stop reporting pressed
        # while the try ran holds this report), not the row loaded before it.
        chat = await asyncio.to_thread(_cd.report_target_of, self.p.engine, "goal", goal.id)
        if not chat and not woke:
            return
        if chat and woke and await asyncio.to_thread(self._chat_gone, chat):
            # H-12: a goal whose chat was deleted is as one with no chat (Stop
            # reporting) for a try it woke for: no report, so no
            # ``report.chat_gone`` row in the bell either. (A told try into an
            # ARCHIVED chat still adds ``report.arrived``: an 08-c gap, not
            # changed here.) Its card counts the try; Run now and a schedule's try still find
            # the chat gone, clear the link and say so once.
            chat = ""
        sid = str(result.get("session_id") or "")
        receipt = await self._try_receipt(sid) if sid else None
        if not by_person:
            # Leap 08-c: decided for a woken try even with no chat, so a goal
            # that keeps waking to nothing new widens its gap all the same.
            tell, _why = await asyncio.to_thread(
                self._quiet_or_tell, goal, result, receipt, woke=woke, reachable=bool(chat)
            )
            if not tell:
                return
        if not chat:
            return
        try:
            row = await asyncio.to_thread(self._session_row, sid) if sid else None
            summary = str(getattr(row, "summary", "") or "").strip()
            # H-1 / leap 08-a: a goal Local only work made keeps its try's
            # words and its own name out of a chat that is not Local only.
            home = await asyncio.to_thread(self._name_home, goal, chat)
            if home:
                summary = _cd.LOCAL_ONLY_RUN_WORDS
            if result.get("satisfied"):
                outcome, reason = GOAL_REPORT_SATISFIED, ""
            elif result.get("status") == "completed" and result.get("only_you"):
                # Leap 08-a (D-08.1): no model checks it, so the try's report
                # says who may end it, never a verdict.
                outcome, reason = GOAL_REPORT_NOT_YET, str(result["only_you"])
            elif result.get("status") == "completed":
                unmet = str(result.get("unmet") or result.get("pending") or "").strip()
                outcome = GOAL_REPORT_NOT_YET
                reason = f"Not satisfied yet: {unmet}" if unmet and not home else "Not satisfied yet."
            else:
                outcome = "Failed"
                reason = str(result.get("reason") or "").strip() or "The try did not finish."
                if home and result.get("member_failed"):
                    # Leap 08-d: a member's words are the try's words: kept
                    # out of a chat that is not Local only, its name is not.
                    reason = reason.split(":", 1)[0].strip() + "."
            report = {
                "kind": "goal", "name": "" if home else goal.name, "id": goal.id, "href": "/autonomy",
                "run_id": sid, "outcome": outcome, "reason": reason, "words": summary,
                "key": f"goal:{goal.id}:{sid or result.get('iteration')}",
            }
            # Review (39-a, round 3): the try's receipt, as a schedule's run
            # report carries its run's, so a try that read flagged content
            # (its session at low trust) keeps the chat out of the recap
            # pass (``workmap.recap._low_trust``). Read above (08-c: the
            # quiet decision reads it too).
            if receipt is not None:
                report["receipt"] = _cd.receipt_kept_home(receipt) if home else receipt
            await asyncio.to_thread(_cd.report_to_chat, self.p, chat, report)
        except Exception:  # noqa: BLE001 — the goal's own record stands
            log.warning("goal %s could not report its try", goal.id, exc_info=True)

    def _chat_gone(self, chat: str) -> bool:
        """H-12: is the saved chat ``chat`` GONE (its row read, and not
        there)? A read that fails is not gone: the report is written and its
        writer finds out (``chat_delivery._write_report``). BLOCKING; never
        raises."""
        try:
            from ..core.db import session_scope
            from ..core.models import ChatThreadRecord

            with session_scope(self.p.engine) as db:
                return db.get(ChatThreadRecord, str(chat)) is None
        except Exception:  # noqa: BLE001 — unsure: not gone (never hidden)
            log.warning("could not read whether goal chat %s is still there", chat, exc_info=True)
            return False

    async def _try_receipt(self, session_id: str) -> "dict[str, Any] | None":
        """The ledger's receipt of one try (``chat_delivery.delivery_result``,
        what a schedule's run report carries), read off the loop; None when
        it could not be read (the report still lands, without it)."""
        from ..agents import chat_delivery as _cd

        try:
            return await asyncio.to_thread(
                _cd.delivery_result,
                self.p.engine,
                session_id,
                manager=getattr(self.p, "providers", None),
                config=getattr(self.p, "config", None),
            )
        except Exception:  # noqa: BLE001 — the report lands without its card
            log.warning("could not read the receipt of goal try %s", session_id, exc_info=True)
            return None

    # -- the iteration body ----------------------------------------------------

    async def _iterate(
        self, goal: GoalContractRecord, iteration: int, *, wake: "dict[str, Any] | None" = None
    ) -> dict[str, Any]:
        started = time.monotonic()
        # Leap 08-b: nothing is done twice. Items a try that stopped was
        # still holding go back on the list at the START of this one (a run
        # still working, such as a Continue of an earlier try, keeps its own),
        # and this try's task says so; then the task is composed with the
        # list read NOW (both off the loop). The list block rides the task,
        # so it is in before any history planner.
        released = await asyncio.to_thread(self._release_list, goal.id)
        # Leap 08-c: a woken try's task says why it started (fenced: outside
        # words), composed before any planner, like the list block.
        task_text = await asyncio.to_thread(self._compose_task, goal, released, wake)
        # Idea 39 (39-a): a goal set up from a chat — its try's asks show in
        # that chat, the GOAL writes the report (``by: source``), and a Local
        # only chat keeps the try Local only. Passed only then, so every
        # other goal's call is as before.
        # H-1 / leap 08-a: a goal made inside Local only work runs Local only
        # on every try (``_try_options``). H-12: a switch that cannot be read
        # refuses the try (fail closed), said once like a Local only refusal.
        try:
            report_kw = await asyncio.to_thread(self._try_options, goal)
        except LocalOnlyUnread as exc:
            return await self._refuse_once(goal, str(exc))
        wake_kw: dict[str, Any] = {}
        if wake:
            from . import wake as _wake

            # Leap 08-c: a try an outside start woke runs carefully (the
            # rules' reading of an outside signal); the end of a Local only
            # task keeps the try it woke Local only.
            wake_kw = _wake.trust_for(wake, goal.name, getattr(self.p, "config", None))
            if wake.get("local_only"):
                report_kw = {"options": {**dict(report_kw.get("options") or {}), "local_only": True}}
            # Leap 08-c (review 3, D-08.3, G6): the run says its goal's wake
            # started it, so its end reaches no phone, no This PC toast, no
            # bell row and no tray notice: the goal's quiet decision
            # (``_report_try``) is its one notice, and its finish, a pause
            # and an ask keep their own.
            report_kw = {"options": {**dict(report_kw.get("options") or {}), _wake.WOKE_OPTION: goal.id}}
        # Leap 08-a: the agent resolved at this try's gate (``run_iteration``);
        # a bare ``_iterate`` caller resolves here (refusals were said there).
        who = self._who.get(goal.id)
        from ..providers.egress import LocalOnlyRefused

        # Leap 08-d: a try of the team is ONE objective (the mission door's
        # own function), its run options beside the objective's.
        team = self._runs_as_team(goal, who)
        try:
            session = await self._create_try(goal, who, task_text, **report_kw, **wake_kw)
        except LocalOnlyRefused as exc:
            # H-1 / leap 08-a: a Local only goal whose model would leave this
            # network is refused BY NAME before any session exists: nothing
            # was sent, no spend, no breaker strike (the model is the
            # problem, not the world), said ONCE per reason (review, D-08.3).
            return await self._refuse_once(goal, str(exc))
        self._who_by_session[session.id] = who
        # A try RUNS: the last refusal is forgotten, so a later one is said.
        await asyncio.to_thread(self.store.clear_refusal, goal.id)
        if wake:
            # Leap 08-c: "woke N times, ran M": counted once a try exists.
            await asyncio.to_thread(self._note_wake_ran, goal.id)
        _goal_local_stamp: dict[str, Any] = (
            {"local_only": True} if getattr(goal, "local_only", False) is True else {}
        )
        await self.p.event_bus.publish(
            GOAL_ITERATION_STARTED,
            {
                "goal_id": goal.id,
                "iteration": iteration,
                "agent": (
                    getattr(who, "agent_name", None)
                    or (TEAM_WORKER if names_the_team(getattr(goal, "agent_name", "")) else goal.agent_type)
                ),
                # Leap 08-c: why it started, composed by code (no outside words).
                **({"woke": str(wake.get("words") or "")[:300]} if wake else {}),
                **_goal_local_stamp,
            },
            session_id=session.id,
        )
        # Durable mid-iteration marker: rehydrate() reconciles this honestly
        # if the daemon dies while the session runs.
        checkpoint = goal.decoded_checkpoint()
        checkpoint["running_session_id"] = session.id
        await asyncio.to_thread(self.store.set_checkpoint, goal.id, checkpoint)

        try:
            session = await self._run_session(session)
        except asyncio.CancelledError:
            # The user stopped the session mid-iteration. The time was truly
            # spent and any tokens the run recorded before the cancel are on
            # the session ROW (D8) — both are accounted; it is NOT a breaker
            # failure — a cancel is the user's decision, not evidence the
            # world is broken.
            elapsed, _waited = self._worked_s(started, session.id)
            # Leap 08-d (review): the row and every run of the try are read
            # off the loop, as the completed ending reads them (shielded so
            # shutdown/cancel bookkeeping finishes cleanly).
            row = await asyncio.shield(asyncio.to_thread(self._session_row, session.id)) or session
            await asyncio.shield(asyncio.to_thread(self._settle_spend, goal, row, elapsed))
            checkpoint.pop("running_session_id", None)
            checkpoint["last_session_id"] = session.id
            await asyncio.shield(
                asyncio.to_thread(self.store.set_checkpoint, goal.id, checkpoint)
            )
            await self.p.event_bus.publish(
                GOAL_ITERATION_COMPLETED,
                {
                    "goal_id": goal.id,
                    "iteration": iteration,
                    "ok": False,
                    "status": "cancelled",
                    **_goal_local_stamp,
                },
                session_id=session.id,
            )
            current = await asyncio.shield(asyncio.to_thread(self.store.get, goal.id))
            return {
                "ok": False,
                "goal_id": goal.id,
                "session_id": session.id,
                "iteration": iteration,
                "status": "cancelled",
                "state": current.state if current else "active",
            }
        except Exception as exc:  # noqa: BLE001 — D6: an escaping crash (a
            # provider blow-up, a DB error inside run_session) must leave the
            # goal's books TRUE, not just propagate: without this branch the
            # breaker recorded nothing (a provider outage could never trip),
            # the running marker stayed stranded (the NEXT restart would log a
            # false "interrupted by a daemon restart" days later), and the
            # wallclock/iteration spend was lost. The session layer already
            # finalized the session FAILED (run_session's own handler) — this
            # is the goal-side half, and it returns the honest failure dict
            # rather than re-raising, exactly like a failed-but-completed run.
            elapsed, _waited = self._worked_s(started, session.id)
            # Leap 08-d (review): off the loop, as in the other endings.
            row = await asyncio.to_thread(self._session_row, session.id) or session
            # Readiness 12A review (G28): the breaker's reason — shown
            # verbatim on the Autonomy page and sent to the phone ("Goal
            # breaker tripped: … — <reason>") — is the run's ONE rule
            # (failure_words.plain_reason), never "session X raised
            # ProviderError: codex-cli: CLI exited 1: …". The raw text stays
            # on the run itself (its page's folded Details); the checkpoint
            # names that run (`last_session_id`).
            reason = _breaker_reason(exc, row, self.p)
            await asyncio.to_thread(self._settle_spend, goal, row, elapsed)
            checkpoint.pop("running_session_id", None)
            checkpoint["last_session_id"] = session.id
            await asyncio.to_thread(self.store.set_checkpoint, goal.id, checkpoint)
            record, tripped = await asyncio.to_thread(self.store.record_failure, goal.id, reason)
            if tripped and record is not None:
                await self.p.event_bus.publish(
                    GOAL_TRIPPED,
                    {
                        "goal_id": goal.id,
                        # The phone lines read the NAME — a Telegram ping
                        # saying "goal_3f9a1c tripped" is a lookup chore, not
                        # a notification (the digest agent's finding).
                        # H-1: never a Local only goal's name or words.
                        **_notice_name(goal),
                        "reason": _tripped_reason(goal, reason),
                        "failures": len(record.decoded_breaker().get("failures", [])),
                    },
                    session_id=session.id,
                )
            await self.p.event_bus.publish(
                GOAL_ITERATION_COMPLETED,
                {
                    "goal_id": goal.id,
                    "iteration": iteration,
                    "ok": False,
                    "status": "failed",
                    "error": reason,
                    **_chat_of(goal),
                    **_goal_local_stamp,
                },
                session_id=session.id,
            )
            current = await asyncio.to_thread(self.store.get, goal.id)
            return {
                "ok": False,
                "goal_id": goal.id,
                "session_id": session.id,
                "iteration": iteration,
                "status": "failed",
                "reason": reason,
                "state": current.state if current else ("tripped" if tripped else "active"),
            }
        elapsed, waited = self._worked_s(started, session.id)

        # Spend from RECORDED truth: the session row's token counts + the
        # pricing table. Never the transcript's own claims. The accounted
        # session id lands in the same write (D7 — see GoalStore.add_spend).
        # Leap 08-d: every run of the try (each member's too), off the loop.
        await asyncio.to_thread(self._settle_spend, goal, session, elapsed)

        completed = session.status is SessionStatus.COMPLETED
        # Leap 08-d: the try's verdict is every run's: one member that FAILED
        # makes it a failed try, in that member's words (a breaker strike).
        failed_member = ""
        if completed:
            failed_member = await asyncio.to_thread(self._failed_member, session.id, team=team)
            completed = not failed_member
        # Leap 08-d: the checkpoint names the files every run of it made.
        checkpoint_now = await asyncio.to_thread(self._compose_checkpoint, goal, session, iteration)
        await asyncio.to_thread(self.store.set_checkpoint, goal.id, checkpoint_now)

        # D3 — RE-READ the state before any transition: the user may have
        # stopped/paused the goal WHILE the session ran (stop_goal even
        # cancels, but a fast run can complete first), and "stopped" has no
        # outgoing satisfied edge — transitioning blind would crash AFTER the
        # work happened. The result is recorded either way; the state is not
        # touched, and the note says so.
        live = await asyncio.to_thread(self.store.get, goal.id)
        live_state = live.state if live else "active"
        note = (
            ""
            if live_state == "active"
            else f"goal was {live_state} during the run — result recorded, state unchanged"
        )

        satisfied = False
        unmet = ""
        pending = ""
        only_you = ""
        tripped = False
        if completed:
            # A completed iteration ends the run of failures (AE5): the
            # consecutive counter resets, the 30-minute window is untouched.
            await asyncio.to_thread(self.store.record_success, goal.id)
            verifier = goal.decoded_verifier()
            kind = verifier["kind"]
            may_satisfy = False
            if kind == "checks":
                # Tier 1 (G1) — deterministic checks, byte-identical since.
                # Leap 08-d: off the loop (it reads every run of the try).
                unmet = await asyncio.to_thread(self._verify_checks, verifier["checks"], session) or ""
                may_satisfy = not unmet
            elif kind in ("adversarial", "judged"):
                # Tier 2/3 (G2). Adversarial: optional checks FIRST (all must
                # pass, exactly as tier 1 — and a failed check saves the judge
                # call), THEN the refute-framed judge. Judged: the judge alone.
                if kind == "adversarial" and verifier["checks"]:
                    # Off the loop: the ledger reads of every try.
                    unmet = await asyncio.to_thread(
                        lambda: self._verify_checks(verifier["checks"], session, goal_id=goal.id)
                    ) or ""
                if not unmet:
                    verdict, detail = await self._judge_satisfaction(goal, session)
                    if verdict == "satisfied":
                        may_satisfy = True
                    elif verdict == "pending":
                        pending = detail or VERIFICATION_PENDING_NOTE
                    else:
                        unmet = (
                            f"judge refuted satisfaction: {detail}"
                            if detail
                            else "judge refuted satisfaction"
                        )
            # kind "manual": NEVER auto-satisfies — only the user's explicit
            # decision (the route) moves it. The iteration result still says
            # what happened, and (leap 08-a, D-08.1) its report says who may
            # end it: "Only you can mark this done."
            if kind == "manual":
                from .checker import verifier_words

                # "Only you can mark this done. Press Mark done …" (review:
                # the step that really exists, on Autonomy and in chat).
                only_you = verifier_words(verifier)
            if may_satisfy and live_state == "active":
                await asyncio.to_thread(self.store.transition, goal.id, "satisfied")
                satisfied = True
                await self.p.event_bus.publish(
                    GOAL_SATISFIED,
                    # "name" rides along for the notifier's phone lines —
                    # payload.name first, goal_id as the honest fallback.
                    {"goal_id": goal.id, **_notice_name(goal), "iteration": iteration},
                    session_id=session.id,
                )
        else:
            # Leap 08-d: a member's failure is said in the member's words.
            reason = failed_member or f"session {session.id} failed: {(session.summary or '')[:200]}"
            record, tripped = await asyncio.to_thread(self.store.record_failure, goal.id, reason)
            if tripped and record is not None:
                await self.p.event_bus.publish(
                    GOAL_TRIPPED,
                    {
                        "goal_id": goal.id,
                        **_notice_name(goal),  # the notifier's phone lines
                        "reason": _tripped_reason(goal, reason),
                        "failures": len(record.decoded_breaker().get("failures", [])),
                    },
                    session_id=session.id,
                )

        await self.p.event_bus.publish(
            GOAL_ITERATION_COMPLETED,
            {
                "goal_id": goal.id,
                "iteration": iteration,
                "ok": completed,
                "status": "completed" if completed else "failed",
                "satisfied": satisfied,
                **({"unmet": unmet[:400]} if unmet else {}),
                **({"pending": pending[:400]} if pending else {}),
                **({"note": note} if note else {}),
                **({"waited_s": round(waited, 3)} if waited > 0 else {}),
                # Leap 08-d: the failed member, in its words.
                **({"error": failed_member} if failed_member else {}),
                # Idea 39 (39-a): a goal set up from a chat names it.
                **_chat_of(goal),
                **_goal_local_stamp,
            },
            session_id=session.id,
        )
        current = await asyncio.to_thread(self.store.get, goal.id)
        return {
            "ok": completed,
            "goal_id": goal.id,
            "session_id": session.id,
            "iteration": iteration,
            "status": "completed" if completed else "failed",
            "state": current.state if current else ("tripped" if tripped else "active"),
            "satisfied": satisfied,
            **({"unmet": unmet} if unmet else {}),
            **({"pending": pending} if pending else {}),
            **({"only_you": only_you} if only_you else {}),
            **({"note": note} if note else {}),
            **({"waited_s": round(waited, 3)} if waited > 0 else {}),
            # Leap 08-d: why a try whose coordinator finished still failed
            # (its report says it: "Failed" and these words).
            **({"reason": failed_member, "member_failed": True} if failed_member else {}),
            "spent": current.decoded_spent() if current else {},
        }

    def _worked_s(self, started: float, session_id: str) -> tuple[float, float]:
        """``(worked, waited)``: the iteration's wall-clock MINUS the seconds
        its session sat parked on approvals (v1.231.0, audit AE13).

        An unattended ask pauses the run for ``SESSION_APPROVAL_TIMEOUT_S``
        (300 s) and resolves "timeout"; billing that against
        ``max_wallclock_s`` let six sleeping-owner asks exhaust a 30-minute
        budget with zero work done. The registry accumulates the wait per
        session on every exit (answer, timeout, cancel); a bare platform with
        no registry waited nothing.
        """
        elapsed = max(0.0, time.monotonic() - started)
        approvals = getattr(self.p, "approvals", None)
        waited = 0.0
        reader = getattr(approvals, "waited_s", None)
        if callable(reader):
            try:
                waited = max(0.0, float(reader(session_id) or 0.0))
            except Exception:  # noqa: BLE001 — accounting must never crash the iteration
                waited = 0.0
        return max(0.0, elapsed - waited), min(waited, elapsed)

    def _settle_spend(self, goal: GoalContractRecord, session: Any, elapsed: float, *,
                      members: "list[Session] | None" = None) -> None:
        """Bill one iteration from the session ROW's recorded usage — shared by
        the completed, failed, crashed and cancelled endings so no ending can
        lose spend. ``session_id`` rides in the same write (D7 idempotence).

        Leap 08-d: EVERY run of the try is billed, in ONE write: the try's own
        session (the object its run returned, as before) plus each member's
        ROW (``agents/objective.run_tree``: the runs it handed work to, at
        every depth), each priced by its own provider and model. So a try of
        the team costs the goal the sum of its runs, never the coordinator's
        alone. Read once the try has ended (``delegate`` and ``spawn_agent``
        await their members, so no run of it writes again). Members that
        cannot be read leave the try's own run billed and say so in the log.

        H-23: each session of the try is billed the LARGER of its row and its
        runs' own records (``AgentRun``, saved after every step), never their
        sum (the orchestrator's own rule for a member's row). A run's tokens
        and dollars reach its session ROW only when the run is finalized (its
        tokens only on success), so a try the daemon died under (``rehydrate``)
        or a member a stop cut short holds less on its row than its runs
        spent. Runs that cannot be read leave the rows billed (logged). The
        rule is ``agents/objective.session_spend``, the one Autonomy's Last
        24h reads too (review 1), so the two never differ.
        ``members`` given: the try's members as already read (H-29,
        :meth:`_settle_a_gone_try`: a try whose own row is gone).
        BLOCKING (SQLite): async callers hop it off the loop."""
        from ..agents.objective import runs_by_session, session_spend

        if members is None:
            try:
                members = self._members_of(session.id)
            except Exception:  # noqa: BLE001 — the try's own run is still billed
                log.warning("goal %s: the runs try %s handed work to were not read", goal.id, session.id,
                            exc_info=True)
                members = []
        try:
            runs = runs_by_session(self.p.engine, [session.id, *[m.id for m in members]])
        except Exception:  # noqa: BLE001 — the rows are still billed
            log.warning("goal %s: the run records of try %s were not read", goal.id, session.id, exc_info=True)
            runs = {}
        tokens, dollars = 0, 0.0
        for row in (session, *members):
            # v1.300.0: each row's (and run's) recorded cost, else the table
            # over its tokens, by its OWN provider and model (08-d).
            row_tokens, parts = session_spend(row, runs.get(row.id, ()))
            tokens += row_tokens
            dollars += sum(d for d, _p, _m in parts)
        self.store.add_spend(
            goal.id,
            tokens=tokens,
            dollars=dollars,
            wallclock_s=elapsed,
            iterations=1,
            session_id=session.id,
        )

    async def _run_session(self, session: Session) -> Session:
        """Await ONE created session end to end (split out so tests can
        substitute the run). Registered with the orchestrator so a cancel can
        find it — the workflows ``_run_agent_step`` pattern."""
        # Leap 08-a: the try runs AS its agent, the way a rule's run does
        # (``ReflexRouter._run_as``): a model team member held to its own
        # model, a custom agent with its definition, else exactly
        # ``run_session(id)`` as before.
        who = self._who_by_session.pop(session.id, None)
        if getattr(who, "member", None) is not None:
            from ..agents import model_team as _mt

            coro = _mt.run_as_member(
                self.p, who.member,
                lambda: self.orch.run_session(session.id, definition=who.definition),
            )
        elif getattr(who, "definition", None) is not None:
            coro = self.orch.run_session(session.id, definition=who.definition)
        else:
            coro = self.orch.run_session(session.id)
        task = asyncio.ensure_future(coro)
        self.orch.register_running(session.id, task)
        return await task

    async def _refuse(self, goal: GoalContractRecord, reason: str, *, report: bool = False) -> dict[str, Any]:
        """The honest no: an event naming why, state untouched, nothing spawned.
        ``report`` (idea 39, 39-a, review): a goal set up from a chat says in
        that chat that it did not try and why (a budget reached, a tripped
        breaker, tools it may not run), once a day per reason."""
        await self.p.event_bus.publish(
            GOAL_ITERATION_REFUSED,
            # "name" for the notifier's phone lines (payload.name preferred,
            # goal_id the honest fallback). H-1 / leap 08-a (review): never a
            # Local only goal's name.
            {"goal_id": goal.id, **_notice_name(goal), "reason": reason, **_chat_of(goal)},
        )
        if report:
            await self._report_refused(goal, reason)
        return {
            "ok": False,
            "refused": True,
            "goal_id": goal.id,
            "state": goal.state,
            "reason": reason,
        }

    async def _refuse_once(self, goal: GoalContractRecord, reason: str) -> dict[str, Any]:
        """Leap 08-a (review, D-08.3): a refusal that leaves the goal ACTIVE
        and will meet every fire until the world changes (its agent is paused
        or out of its allowance, its model would leave this network) is SAID
        ONCE per reason: the event, the chat report and the schedule fire's
        own line (``quiet`` tells the fire to keep it) speak only when the
        reason is new (``GoalStore.note_refusal``, compare-and-set on the
        row, not a timer). A try that runs clears it, so the next refusal is
        said again. The answer to whoever asked (Run now) always says why."""
        new = await asyncio.to_thread(self.store.note_refusal, goal.id, reason)
        if new:
            return await self._refuse(goal, reason, report=True)
        return {
            "ok": False,
            "refused": True,
            "quiet": True,
            "goal_id": goal.id,
            "state": goal.state,
            "reason": reason,
        }

    async def _report_refused(self, goal: GoalContractRecord, reason: str) -> None:
        """One report of a refused try in the goal's chat: "Needs you" and
        the reason in plain words (:func:`refused_try_words`). The key is the
        day and those words, so an hourly schedule refused for the same reason
        writes it once a day. Never raises."""
        try:
            import hashlib

            from ..agents import chat_delivery as _cd
            from ..agents.outcome import WORD_NEEDS_YOU

            chat = await asyncio.to_thread(_cd.report_target_of, self.p.engine, "goal", goal.id)
            if not chat:
                return
            day = _cd._now().date().isoformat()  # noqa: SLF001 — the reports' one clock
            words = refused_try_words(reason)
            digest = hashlib.sha1(words.encode("utf-8", "replace")).hexdigest()[:12]
            name_home = await asyncio.to_thread(self._name_home, goal, chat)
            report = {
                "kind": "goal", "name": "" if name_home else goal.name, "id": goal.id, "href": "/autonomy",
                "outcome": WORD_NEEDS_YOU, "reason": words,
                "key": f"goal:{goal.id}:refused:{day}:{digest}",
            }
            await asyncio.to_thread(_cd.report_to_chat, self.p, chat, report)
        except Exception:  # noqa: BLE001 — the refusal stands
            log.warning("goal %s could not report a refused try", goal.id, exc_info=True)

    # -- prompt + checkpoint composition (deterministic, bounded) ---------------

    def _compose_task(
        self, goal: GoalContractRecord, released: int = 0, wake: "dict[str, Any] | None" = None
    ) -> str:
        """A try's task, composed BY CODE: the contract, "Done when", the
        deterministic checkpoint, (leap 08-c) why a woken try started, the
        goal's list (leap 08-b: its counts and the first items still to do,
        bounded and fenced as data; ``released`` = items a stopped try held,
        handed back at this try's start) and the standing instruction.
        BLOCKING (it reads the list): an async caller hops it off the loop."""
        parts = [goal.contract_text.strip()]
        done_when = " ".join(str(getattr(goal, "done_when", "") or "").split())
        if done_when:
            # Leap 08-a: what "done" means, in the owner's words (bounded at
            # the store), so the try works toward the check that ends it.
            parts.append(f"Done when: {done_when}")
        checkpoint = goal.decoded_checkpoint()
        last_sid = str(checkpoint.get("last_session_id") or "")
        if last_sid:
            lines = [
                PROGRESS_TITLE,  # H-3 review: shown_task cuts here
                f"- previous session: {last_sid} (iteration "
                f"{int(checkpoint.get('iteration') or 0)})",
            ]
            files = checkpoint.get("files")
            if isinstance(files, list) and files:
                shown = [str(f) for f in files[:_CHECKPOINT_MAX_FILES]]
                lines.append("- files recorded by the ledger: " + ", ".join(shown))
            remaining = str(checkpoint.get("remaining") or "").strip()
            if remaining:
                lines.append("- previous report: " + remaining)
            parts.append("\n".join(lines))
        if wake:
            # Leap 08-c: why this try started (code's words) and what arrived
            # (fenced as data). After the goal's own words, so
            # ``goal_list.shown_task`` never shows it as the owner's.
            from .wake import wake_block

            parts.append(wake_block(wake))
        block = self._list_block(goal.id, released)
        if block:
            parts.append(block)
        parts.append(_CONTINUE_INSTRUCTION)
        return "\n\n".join(parts)

    def _compose_checkpoint(
        self, goal: GoalContractRecord, session: Session, iteration: int
    ) -> dict[str, Any]:
        """The carry-forward summary, from RECORDED truth only: the session id,
        the ledger's created/changed files (``agents/outcome.session_result``,
        derived from ToolInvocation + UndoJournal), and the session's recorded
        summary. Composed by code — never model-written in G1 (the honest-mock
        rule: no model is asked to summarize, so no model can fabricate).

        Leap 08-d: the files EVERY run of the try made: its own as before,
        then each member's (``_member_files``: named in full when the member
        worked in another folder), so the next try and the judge read the
        objective's whole ledger. BLOCKING."""
        files: list[str] = []
        try:
            from ..agents import outcome as _outcome

            res = _outcome.session_result(self.p.engine, session.id)
            files = (
                list(res.get("files_created") or []) + list(res.get("files_changed") or [])
            )[:_CHECKPOINT_MAX_FILES]
        except Exception:  # noqa: BLE001 — a checkpoint must not fail the iteration
            log.exception("checkpoint file harvest failed for %s", session.id)
        for path in self._member_files(session):
            if len(files) >= _CHECKPOINT_MAX_FILES:
                break
            if path not in files:
                files.append(path)
        out: dict[str, Any] = {
            "last_session_id": session.id,
            "iteration": iteration,
            "files": [str(f) for f in files],
            "remaining": (session.summary or "")[:_CHECKPOINT_MAX_REMAINING],
            "at": (session.finished_at or session.created_at).isoformat()
            if (session.finished_at or session.created_at)
            else "",
        }
        # H-29: a try whose spend could not be counted leaves the budget short
        # for good, so its words stay on every later checkpoint (read from the
        # stored goal: the one this try started from may be older).
        try:
            stored = self.store.get(goal.id) or goal
            words = stored.decoded_checkpoint().get("spend_not_counted")
        except Exception:  # noqa: BLE001 — a checkpoint must not fail the iteration
            words = goal.decoded_checkpoint().get("spend_not_counted")
        if words:
            out["spend_not_counted"] = str(words)
        return out

    def _member_files(self, session: Session) -> list[str]:
        """Leap 08-d: the files the runs under a try made or changed, by each
        one's ledger (``outcome.session_result``), in the order they were
        handed work; a file a member made in a folder other than the try's
        is named in full (the try's folder is the one the judge is told).
        ``[]`` for a try that handed out no work. The reading itself is
        ``agents/objective.member_files``, the goal digest's too. BLOCKING;
        never raises."""
        from ..agents.objective import member_files

        try:
            members = self._members_of(session.id)
        except Exception:  # noqa: BLE001 — the try's own files still count
            log.warning("try %s: its members' files were not read", session.id, exc_info=True)
            return []
        return member_files(self.p.engine, str(getattr(session, "workspace_path", "") or ""), members)

    def _kept_by_try(self, session_id: str) -> list[tuple[str, str]]:
        """``outcome.files_kept`` of one try AND of every run under it (leap
        08-d), as ``(name, full path)`` pairs. BLOCKING. The try's own read
        raises on a fault (as before); a member that cannot be read is left
        out."""
        from ..agents import outcome as _outcome

        out = list(_outcome.files_kept(self.p.engine, session_id))
        try:
            members = self._members_of(session_id)
        except Exception:  # noqa: BLE001 — the try's own files still count
            log.warning("try %s: its members' files were not read", session_id, exc_info=True)
            members = []
        for m in members:
            try:
                out += _outcome.files_kept(self.p.engine, m.id)
            except Exception:  # noqa: BLE001
                log.warning("try %s: member %s's files were not read", session_id, m.id, exc_info=True)
        return out

    # -- the verifier (REUSES the workflows verified-steps machinery) -----------

    def _goal_try_files(self, goal_id: str, current: str) -> list[tuple[str, str]]:
        """Leap 08-a: the files the goal's tries made or changed that still
        stand, by the ledger (``outcome.files_kept``), as ``(name, full
        path)`` pairs: THIS try's (``current``) first, then each earlier run
        stamped ``goal:<id>``, the newest :data:`_EARLIER_TRIES_READ`. A "Done
        when" file an earlier try made (its second look refuted it) still
        counts; one the owner undid does not (review 4). BLOCKING. This try's
        read raises on a fault (the check then says it could not verify); an
        earlier try that cannot be read is left out.

        Leap 08-d: each try's files are every run's of it (``_kept_by_try``):
        a file a member of the team made counts as the try's."""
        from sqlmodel import select

        out = self._kept_by_try(current)
        try:
            with session_scope(self.p.engine) as db:
                ids = list(
                    db.exec(
                        select(Session.id)
                        .where(Session.origin == _goal_origin(goal_id))
                        .order_by(Session.created_at.desc())  # type: ignore[attr-defined]
                        .limit(_EARLIER_TRIES_READ)
                    )
                )
            for sid in ids:
                if str(sid) != current:
                    out += self._kept_by_try(str(sid))
        except Exception:  # noqa: BLE001 — this try's own files still count
            log.warning("goal %s: earlier tries' files not read", goal_id, exc_info=True)
        return out[: _CHECKPOINT_MAX_FILES * 4]

    def _verify_checks(self, checks: list, session: Session, *, goal_id: str = "") -> str | None:
        """Evaluate every check via ``WorkflowEngine._expect_failure`` — THE
        workflows implementation, not a re-derivation: files match the
        session's ledger-recorded created/changed lists and
        ``summary_contains`` matches the recorded summary, with the exact
        normalization and failure wording workflows users already know.

        Returns the FIRST unmet check's honest detail, or ``None`` when every
        check holds. A check that coerces to nothing cannot pass vacuously —
        write-time validation refuses it, and a hand-edited row gets the same
        refusal here.
        """
        from ..workflows.engine import Step, WorkflowEngine, _coerce_expect

        weng = WorkflowEngine(self.p, self._orch)
        if goal_id:
            # Leap 08-a (the adversarial tier of a goal made in chat): a file
            # the "Done when" names counts when ANY of the goal's tries made
            # it and it still stands, by the ledger. The same check, the same
            # words; only the candidates are the goal's, not one try's.
            # Review 4: a check that names the file in full ("C:\Clients\
            # Hartley\Q3 summary.xlsx", Explorer's Copy as path) is matched
            # against the full paths, never only the names relative to the
            # try's folder, which a full path can never equal.

            read: list = []  # the tries' files, read once for every check

            def _goal_candidates(step: Any, out: dict) -> tuple[list[str], str]:
                wanted = (step.expect or {}).get("files") or []
                full = any(_names_a_full_path(f) for f in wanted)
                if not read:
                    read.append(self._goal_try_files(goal_id, session.id))
                return [p if full else n for n, p in read[0]], "the ledger-recorded files of this goal's tries"

            weng._expect_file_candidates = _goal_candidates  # type: ignore[method-assign]
        else:
            # Leap 08-d: a try that handed work to members (a try of the
            # team) is checked against EVERY run's ledger-recorded files: a
            # file a member made is the try's. A try that handed out none is
            # checked exactly as before (its own session's files).
            team_files = self._member_files(session)
            if team_files:
                own_candidates = weng._expect_file_candidates

                def _try_candidates(step: Any, out: dict) -> tuple[list[str], str]:
                    names, _source = own_candidates(step, out)
                    return (
                        names + [f for f in team_files if f not in names],
                        "the ledger-recorded created/changed files of this try's runs",
                    )

                weng._expect_file_candidates = _try_candidates  # type: ignore[method-assign]
        from .checker import names_any

        out = {
            "session_id": session.id,
            "status": "completed",
            "summary": session.summary or "",
            "kind": "agent",
        }
        for i, raw in enumerate(checks):
            expect = _coerce_expect(raw)
            if not expect:
                return (
                    f"check {i + 1} has no usable expectation, so it cannot be "
                    "verified (and an unverifiable check must not pass)"
                )
            # Leap 08-a (review 5): a check derived from an unquoted name
            # lists the names the owner's words give (``any_of``, longest
            # first); ONE of them made counts, each matched exactly as a
            # single name is (the ledger's files, never a name that merely
            # ends the same way). Its other expectations still all hold.
            names = names_any(raw) if expect.get("files") else []
            if names:
                expect = {k: v for k, v in expect.items() if k != "files"}
                tried = []
                for name in names:
                    problem = weng._expect_failure(
                        Step(name=f"goal-check-{i + 1}", kind="agent", expect={"files": [name]}), out
                    )
                    if problem is None:
                        break
                    tried.append(problem)
                else:
                    nor = " or ".join(f"'{n}'" for n in names[1:])
                    return tried[0] + (f" (nor {nor})" if nor else "")
                if not expect:
                    continue
            step = Step(name=f"goal-check-{i + 1}", kind="agent", expect=expect)
            problem = weng._expect_failure(step, out)
            if problem:
                return problem
        return None

    # -- the adversarial judge (tiers 2/3, G2) -----------------------------------

    async def _judge_satisfaction(
        self, goal: GoalContractRecord, session: Session
    ) -> tuple[str, str]:
        """One fresh-context, refute-framed judge call. Returns
        ``(verdict, detail)`` with verdict ``"satisfied" | "refuted" |
        "pending"`` — never raises (a crashed judge is a PENDING verdict, not a
        failed iteration; the session's work already happened).

        THE SEAM, and why: ``platform.router.complete(..., tools=[])`` — the
        agents-layer one-shot door that ``consult`` and ``agents/decompose``
        already use, carrying the router's transient retry, failover, and the
        v1.162.0 rule that an unreachable REAL provider raises rather than
        returning mock prose. The daemon's ``_one_shot_complete`` is a closure
        inside ``daemon/app.py``'s factory — a platform-held engine cannot
        reach it, and ``consult_tool``'s docstring records that the router
        door is the one a non-daemon component can actually use.

        PROVIDER: the SESSION's own (explicit), never a different one — this
        goal's content may be client data, and judging it must not move it to
        another provider as a side effect (the never-auto-switch rule).

        HONEST-MOCK: a route that lands on the mock provider means the judge
        CANNOT run — mock text is scripted, and a scripted verdict is a
        fabricated one — so the verdict is ``pending`` with
        :data:`VERIFICATION_PENDING_NOTE`. The same for a raised/timed-out
        call. An UNREADABLE reply from a real model is ``refuted`` (fail
        closed, per the judge's own default-to-refuted brief), never
        satisfied.

        The evidence brief is the DETERMINISTIC CHECKPOINT — the ledger's
        files + the recorded summary — composed by code, so the judge attacks
        the record, not the doer's prose about the record.

        LEAP 08-a (D-08.1): the judge's call IS billed to the goal's budget —
        its tokens and dollars are added to the goal's counters and to the
        ``checker_*`` counters the goal card shows (:meth:`_bill_checker`),
        whatever its verdict. A goal made in Local only work (or a try that
        ran Local only) is judged inside ``local_only_scope(True)``: its
        words never leave this network for a verdict. The "Done when" words
        ride the brief.
        """
        stored_goal = await asyncio.to_thread(self.store.get, goal.id)
        checkpoint = (stored_goal or goal).decoded_checkpoint()
        files = [str(f) for f in (checkpoint.get("files") or [])][:_CHECKPOINT_MAX_FILES]
        summary = str(checkpoint.get("remaining") or session.summary or "").strip()
        done_when = " ".join(str(getattr(goal, "done_when", "") or "").split())
        # Review 4: the ledger names a file inside the try's folder by its
        # name there, so a "Done when" that names it in full can be read
        # against the folder. The try's own model saw that folder already
        # (a tool that writes a file reports its full path).
        folder = str(getattr(session, "workspace_path", "") or "").strip()
        user = (
            f"GOAL CONTRACT:\n{goal.contract_text.strip()}\n\n"
            + (f"DONE WHEN (the owner's words):\n{done_when}\n\n" if done_when else "")
            + "LEDGER-PROVEN RESULTS (deterministic checkpoint):\n"
            f"- files created/changed per the ledger: "
            f"{', '.join(files) if files else '(none recorded)'}\n"
            + (f"- the try's folder (a file named above without a folder is in it): {folder}\n" if folder else "")
            + "\n"
            f"SESSION REPLY (recorded summary):\n{summary or '(empty)'}\n\n"
            "Try to refute that the goal is satisfied. Default to refuted "
            "when uncertain."
        )
        home = bool(getattr(goal, "local_only", False))
        if not home:
            try:
                from ..scheduling.knobs import session_options

                home = session_options(session).get("local_only") is True
            except Exception:  # noqa: BLE001 — unsure: judge Local only
                home = True
        try:
            from ..providers.adapters.base import LLMMessage
            from ..providers.egress import local_only_now, local_only_scope

            # Review: a try worked by a model team member (its model held, its
            # account pinned) or by an agent with an account of its own is
            # checked in that same scope, so the call billed to the goal never
            # fails over to another provider or runs on an account the user
            # did not give that agent. Built off the loop (an account read).
            member = getattr(self._who.get(goal.id), "member", None)
            agent_scope: Any = contextlib.nullcontext()
            if member is not None:
                from ..agents import model_team as _mt

                agent_scope = await asyncio.to_thread(_mt.member_scope, self.p, member)
            # Only ever narrows: an outer Local only scope stays on.
            with local_only_scope(home or local_only_now()), agent_scope:
                route = await asyncio.wait_for(
                    self.p.router.complete(
                        provider=session.provider or None,
                        model=session.model or None,
                        system=_JUDGE_SYSTEM,
                        messages=[LLMMessage(role="user", content=user)],
                        tools=[],
                        session_id=session.id,
                        pin=bool(session.provider),
                    ),
                    _JUDGE_TIMEOUT_S,
                )
        except Exception as exc:  # noqa: BLE001 — no judge is a pending verdict
            return (
                "pending",
                f"{VERIFICATION_PENDING_NOTE} ({type(exc).__name__}: {str(exc)[:160]})",
            )
        if str(getattr(route, "provider", "") or "") == "mock":
            return "pending", VERIFICATION_PENDING_NOTE
        await self._bill_checker(goal, route)
        text = (getattr(route.response, "text", "") or "").strip()
        upper = text.upper()
        i_ref = upper.find("VERDICT: REFUTED")
        i_sat = upper.find("VERDICT: SATISFIED")
        if i_ref != -1 and (i_sat == -1 or i_ref < i_sat):
            return "refuted", _after_marker(text, i_ref + len("VERDICT: REFUTED"))
        if i_sat != -1:
            return "satisfied", _after_marker(text, i_sat + len("VERDICT: SATISFIED"))
        return (
            "refuted",
            "the judge's verdict was unreadable — refusing to satisfy "
            f"(reply began: {text[:160]!r})",
        )

    async def _bill_checker(self, goal: GoalContractRecord, route: Any) -> None:
        """Leap 08-a: add ONE checker call's cost to the goal's budget (the
        call's recorded usage priced by ``eval.pricing.step_cost``: the
        provider's own figure when it gave one, else the price table). Off
        the loop; never raises (a lost bill is logged, the verdict stands)."""
        try:
            from ..eval import pricing

            response = getattr(route, "response", None)
            usage = getattr(response, "usage", None)
            usage = usage if isinstance(usage, dict) else {}
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            dollars = pricing.step_cost(
                str(getattr(route, "provider", "") or ""), str(getattr(route, "model", "") or ""), usage
            )
            await asyncio.to_thread(
                lambda: self.store.add_checker_spend(goal.id, tokens=tokens, dollars=dollars)
            )
        except Exception:  # noqa: BLE001
            log.warning("goal %s: the checker's cost was not counted", goal.id, exc_info=True)

    # -- restart survival --------------------------------------------------------

    def rehydrate(self) -> int:
        """Boot-time reconciliation of goals left MID-ITERATION by a crash.

        Called from the daemon lifespan's ``_rehydrate_step`` wiring, AFTER
        ``orchestrator.reconcile_interrupted_sessions`` (the session layer has
        already marked stranded sessions FAILED with "interrupted by a daemon
        restart" — this reads that truth, it never invents its own).

        For each goal whose checkpoint carries a ``running_session_id``,
        WHATEVER ITS STATE (H-23 review 5: a goal paused, stopped, marked
        done or checked while its try ran is billed too; before, the state
        filter came first, and the next try overwrote the marker so the
        spend was lost for good):

        * session COMPLETED → the run actually finished before the crash but
          its accounting never landed: accumulate its recorded tokens/cost and
          the checkpoint now (wallclock is unknowable and stays 0 — an honest
          gap, stated, over an invented number). The verifier is deliberately
          NOT re-run here: satisfaction is an ordinary-iteration decision, not
          a boot side effect.
        * anything else (FAILED / CANCELLED / missing / still marked
          ACTIVE-QUEUED because reconcile didn't run) → ONE breaker failure
          with reason "stopped when Iron Jarvis restarted"; the goal stays active
          or trips per the 3-in-30-min window, exactly like any other failure.
          H-23: and what it spent (every run of it, from the runs' own
          records) is billed first, once, exactly as a completed one's is.
          The breaker strike (and its trip notice) is for a goal still meant
          to run, active or tripped, only: a goal the owner paused, stopped
          or marked done gets its spend counted and its marker cleared,
          nothing more.

        Synchronous (the lifespan pattern); events are scheduled onto the
        running loop fire-and-forget. Returns the number of goals reconciled.
        """
        reconciled = 0
        for goal in self.store.list():
            checkpoint = goal.decoded_checkpoint()
            sid = str(checkpoint.get("running_session_id") or "")
            if not sid:
                continue
            reconciled += 1
            session = self._session_row(sid)
            checkpoint.pop("running_session_id", None)
            if session is not None and session.status is SessionStatus.COMPLETED:
                # NEVER DOUBLE-BILL (D7): the crash may have landed BETWEEN
                # add_spend and set_checkpoint — spend committed, marker still
                # up. ``spent_json.last_session_id`` was written in the same
                # transaction as the spend, so it is the one flag that cannot
                # disagree with the balance: already stamped → clear the
                # marker only; not stamped → the crash beat add_spend and this
                # is the FIRST billing (wallclock stays 0 — unknowable across
                # a restart; an honest gap over an invented number).
                if self.store.last_accounted_session(goal) != session.id:
                    self._settle_spend(goal, session, 0.0)
                iteration = int(self.store.get(goal.id).decoded_spent()["iterations"])
                self.store.set_checkpoint(
                    goal.id, self._compose_checkpoint(goal, session, iteration)
                )
                continue
            if session is None:
                # H-29: its row is gone (or cannot be read): what its run
                # records still hold is counted, once, else the goal says
                # plainly that it could not be (never a silent nothing).
                if self.store.last_accounted_session(goal) != sid and not self._settle_a_gone_try(goal, sid):
                    checkpoint["spend_not_counted"] = SPEND_NOT_COUNTED_WORDS
            elif self.store.last_accounted_session(goal) != session.id:
                # H-23: what an interrupted try spent is the goal's too, every
                # member's run included, read from the runs' own records (its
                # rows were never finalized), ONCE: the stamp lands in the same
                # write as the spend, so a second restart before the marker
                # comes down bills nothing more. The budget check before the
                # next try reads it. Wallclock unknowable: 0, as above.
                self._settle_spend(goal, session, 0.0)
            checkpoint["last_session_id"] = sid
            self.store.set_checkpoint(goal.id, checkpoint)
            if goal.state not in ("active", "tripped"):
                continue  # counted and cleared; the owner's pause or stop is no failure
            record, tripped = self.store.record_failure(goal.id, _INTERRUPTED_REASON)
            if tripped and record is not None:
                self._publish_bg(
                    GOAL_TRIPPED,
                    {
                        "goal_id": goal.id,
                        **_notice_name(goal),  # the notifier's phone lines
                        "reason": _INTERRUPTED_REASON,
                        "failures": len(record.decoded_breaker().get("failures", [])),
                    },
                    session_id=sid,
                )
        return reconciled

    def _count_a_left_marker(self, goal: GoalContractRecord) -> GoalContractRecord:
        """H-23 review 5: a running marker that NO try of this daemon holds
        (the caller has claimed the goal in ``_iterating``) and whose session
        has ENDED is a try whose spend never reached this row: the Undo of a
        delete puts the row back as its snapshot had it (the books from
        before the try, the marker up; the try's own billing found no row).
        Its spend is counted ONCE (the same ``last_accounted_session`` guard
        as ``rehydrate``) and the marker comes down, so the next try never
        overwrites it unbilled and the budget check reads it. No breaker
        strike: a count, never a verdict. A session still running is left as
        it is; H-29: one whose row is gone (or cannot be read) is counted
        from what its run records still hold, else the goal says plainly that
        it could not be (:meth:`_settle_a_gone_try`), as ``rehydrate`` does.
        Returns the goal as it now stands. BLOCKING (SQLite)."""
        checkpoint = goal.decoded_checkpoint()
        sid = str(checkpoint.get("running_session_id") or "")
        if not sid:
            return goal
        session = self._session_row(sid)
        if session is not None and session.status not in _ENDED_STATUSES:
            return goal
        if session is None:
            if self.store.last_accounted_session(goal) != sid and not self._settle_a_gone_try(goal, sid):
                checkpoint["spend_not_counted"] = SPEND_NOT_COUNTED_WORDS
        elif self.store.last_accounted_session(goal) != session.id:
            self._settle_spend(goal, session, 0.0)
        checkpoint.pop("running_session_id", None)
        checkpoint["last_session_id"] = sid
        self.store.set_checkpoint(goal.id, checkpoint)
        return self.store.get(goal.id) or goal

    def _settle_a_gone_try(self, goal: GoalContractRecord, sid: str) -> bool:
        """H-29: count a try whose session ROW is gone (or cannot be read)
        from what the run records still hold: its own runs (``AgentRun``
        keyed by its id) and the members found from them
        (``objective.tree_members``, the walk ``run_tree`` uses, which needs
        no root row), billed by the one rule (:meth:`_settle_spend`, its own
        row read as nothing) and stamped with ``sid``, once. True when it was
        counted. False when the records hold nothing of it (deleting a
        session deletes its runs, and then its members, which keep their own
        rows and runs, cannot be found from it) or cannot be read: the try is
        still counted as a try (stamped, no
        spend), the log says so, and the caller writes
        :data:`SPEND_NOT_COUNTED_WORDS` on the goal. BLOCKING (SQLite)."""
        from types import SimpleNamespace

        from ..agents.objective import runs_by_session, tree_members

        try:
            members = tree_members(self.p.engine, [sid]).get(sid, [])
            own = runs_by_session(self.p.engine, [sid]).get(sid, [])
        except Exception:  # noqa: BLE001 — said below, never a number made up
            log.warning("goal %s: the run records of try %s were not read", goal.id, sid, exc_info=True)
            members, own = [], []
        if own or members:
            gone = SimpleNamespace(id=sid, input_tokens=0, output_tokens=0, provider="", model="", cost_usd=0.0)
            self._settle_spend(goal, gone, 0.0, members=members)
            return True
        log.warning("goal %s: what try %s spent could not be counted: its own records were deleted or could "
                    "not be read, and the work it handed out can no longer be traced to it", goal.id, sid)
        self.store.add_spend(goal.id, iterations=1, session_id=sid)
        return False

    def _session_row(self, session_id: str) -> Session | None:
        try:
            with session_scope(self.p.engine) as db:
                return db.get(Session, session_id)
        except Exception:  # noqa: BLE001 — rehydration must not brick boot
            log.exception("goal rehydrate could not read session %s", session_id)
            return None

    def _publish_bg(self, type_: str, payload: dict, session_id: str | None = None) -> None:
        """Publish from a SYNC caller: schedule on the running loop with a
        strong ref until it settles (the orchestrator's ``_publish_bg``). No
        loop (bare sync test) = no event — boot always has one."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        t = loop.create_task(
            self.p.event_bus.publish(type_, payload, session_id=session_id)
        )
        self._event_tasks.add(t)
        t.add_done_callback(self._event_tasks.discard)
