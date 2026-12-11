"""Durable CRUD + lifecycle guards for :class:`GoalContractRecord` rows.

Pure persistence — no execution, no orchestrator (the ReflexStore shape): the
:class:`~iron_jarvis.goals.engine.GoalEngine` owns RUNNING a goal; this store
owns finding, validating and transitioning them, so it is cheap to build (just
an engine) and safe to expose on the platform.

Contracts:

* **Loads never raise.** ``get``/``list`` degrade to ``None``/``[]`` — a goal
  listing must not take a route down with it.
* **Writes validate.** :meth:`create` refuses deny-floor grants, an unbounded
  budget without ``unlimited: true``, and a ``checks`` verifier that checks
  nothing (see ``models.py`` for why each rule exists). ``ValueError`` with
  the reason — the route maps it to a 400, the engine relays it honestly.
* **Transitions are guarded.** :meth:`transition` follows
  :data:`~iron_jarvis.goals.models.GOAL_TRANSITIONS`; a satisfied/stopped/
  tripped goal comes back ONLY through the explicit :meth:`reopen`, which also
  clears the breaker.
* **Spend accumulation is atomic-enough.** :meth:`add_spend` is one
  read-modify-write inside one transaction, and the GoalEngine is the single
  writer of ``spent_json`` by design — two concurrent iterations of the same
  goal do not exist (an iteration is awaited end-to-end). The write also
  carries the ACCOUNTED session id in the same transaction
  (``spent_json.last_session_id``), which is what makes rehydration
  double-bill-proof: "was this session billed?" and "how much is billed?"
  cannot disagree, because they are one row written together.
* **The store owns the SCHEDULE ROW's lifecycle** (D2). A goal whose
  ``schedule`` is set is a promise ("daily at 09:00"), and every state door
  runs through this store — ``create``/``transition``/``reopen``/
  ``record_failure``/``remove`` — so this is the one place that promise can be
  kept without drifting: the scheduler row (``kind="goal"``, payload
  ``{goal_id}``, name ``goal:<id>``) is created at :meth:`create`, ENABLED
  IFF the goal is ``active``, and deleted with the goal. There is NO schedule
  EDIT path in G1 (there is no edit route): changing a goal's cadence means
  delete + recreate, stated here so a future edit route knows it must also
  move the scheduler row.
"""

from __future__ import annotations

import json
import weakref
from datetime import timedelta
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger
from .models import (
    BREAKER_MAX_FAILURES,
    BREAKER_WINDOW_S,
    BUDGET_REACHED,
    GOAL_STATES,
    GOAL_TRANSITIONS,
    PAUSED_BY_BUDGET,
    GoalContractRecord,
    budget_reached_words,
    budget_violation,
    grants_violation,
    used_words,
)

log = get_logger("goals.store")

#: Leap 08-a (review): why a goal Jarvis checks is not marked done by hand
#: (:meth:`GoalStore.mark_done` takes only a goal only its owner can finish).
DONE_BY_ITS_CHECK = (
    "Jarvis checks this goal after each try and ends it when its check passes, so it is not "
    "marked done by hand. Stop it instead if no more work should happen on it"
)
#: Leap 08-a (review): who finished a goal only its owner could finish.
MARKED_DONE_WORDS = "You marked this done."


def _raw_spent(record: GoalContractRecord) -> dict[str, Any]:
    """The row's ``spent_json`` as stored (``decoded_spent`` serves the
    counters only). ``{}`` for garbage."""
    try:
        raw = json.loads(record.spent_json or "{}")
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}

#: Leap 08-c: who must hear that a goal's wake, state or mode changed (the
#: daemon's goal waker): ``fn(db_engine, goal_id)``, called AFTER the write,
#: from any thread. Never raises into a door.
_LISTENERS: "list[Any]" = []


def add_listener(fn: Any) -> Any:
    """Hear every goal change (see :data:`_LISTENERS`). Returns the remover."""
    _LISTENERS.append(fn)

    def _remove() -> None:
        try:
            _LISTENERS.remove(fn)
        except ValueError:
            pass

    return _remove


def notify_changed(db_engine: Any, goal_id: str) -> None:
    """Tell every listener ``goal_id`` changed. Never raises."""
    for fn in list(_LISTENERS):
        try:
            fn(db_engine, goal_id)
        except Exception:  # noqa: BLE001 — a listener never breaks a door
            log.warning("a goal listener failed for %s", goal_id, exc_info=True)


#: Engines whose table has been ensured (idempotent DDL — this only skips the
#: re-run). A WeakSet of the ENGINES, not ``id(engine)``: ids are recycled after
#: a GC, which is routine in a test run building a platform per test (the
#: capability-store lesson, copied verbatim).
_ENSURED: "weakref.WeakSet[Any]" = weakref.WeakSet()


def _ensure_table(engine) -> None:
    """Create ``goalcontract`` if missing. Never raises.

    Belt-and-braces beside ``core.db._LATE_MODEL_MODULES`` (which the
    coordinator registers ``goals.models`` into): boot's ``create_all`` builds
    the table AND the additive-column reconciler can see it (the v1.151.2
    lesson). This covers a store constructed against an engine that never went
    through ``init_db`` at all — a bare unit-test platform.
    """
    try:
        if engine in _ENSURED:
            return
    except TypeError:  # pragma: no cover — a stub engine that is not hashable
        pass
    try:
        GoalContractRecord.__table__.create(engine, checkfirst=True)
        # Leap 08-c: the pages goals watch.
        from .models import PageWatchRecord

        PageWatchRecord.__table__.create(engine, checkfirst=True)
    except Exception:  # noqa: BLE001 — a DDL hiccup must never break a request
        log.exception("could not ensure the goal table")
    try:
        _ENSURED.add(engine)
    except TypeError:  # pragma: no cover — not weak-referenceable; re-run is safe
        pass


def verifier_violation(verifier: Any) -> str:
    """Why this verifier may never be stored, or ``""``.

    The tier rules (see ``models.VERIFIER_KINDS`` for the ladder):

    * ``checks`` must carry at least one check that COERCES to a non-empty
      workflows ``expect:`` shape — the coercion is IMPORTED from
      ``workflows.engine._coerce_expect`` (lazily, to keep table registration
      light), so the goal vocabulary and the workflow vocabulary cannot
      drift. Without this rule, ``{"kind": "checks", "checks": []}`` would
      auto-satisfy vacuously on the first completed session.
    * ``adversarial`` accepts checks OPTIONALLY (the judge is the gate either
      way) — but any check it DOES carry must still coerce, because a check
      that silently loads as {} would look deterministic while gating nothing.
    * ``judged`` accepts NO checks — the judge alone. A judged verifier
      carrying checks is refused rather than silently ignored, because the
      author plainly wanted both, and 'adversarial' is how you say that.
    * unknown kinds are refused with the whole vocabulary named.
    """
    from .models import VERIFIER_KINDS

    if verifier is None:
        return ""  # defaults to manual
    if not isinstance(verifier, dict):
        return (
            "verifier must be an object like "
            "{kind: 'checks'|'adversarial'|'judged'|'manual', checks?: [...]}"
        )
    kind = str(verifier.get("kind") or "manual").strip().lower()
    if kind not in VERIFIER_KINDS:
        return (
            f"unknown verifier kind {kind!r}; expected one of "
            f"{', '.join(VERIFIER_KINDS)}"
        )
    checks = verifier.get("checks")
    if kind == "manual":
        return ""
    if kind == "judged":
        if checks:
            return (
                "a 'judged' verifier runs the judge alone — use kind "
                "'adversarial' to combine deterministic checks with the judge"
            )
        return ""
    if kind == "adversarial" and not checks:
        return ""  # checks are optional on tier 2; the judge is the gate
    if not isinstance(checks, list) or not checks:
        return (
            "a 'checks' verifier needs at least one check — an empty checklist "
            "would declare the goal satisfied without verifying anything; use "
            "kind 'manual' if only you can judge it"
        )
    from ..workflows.engine import _coerce_expect  # lazy — see the docstring

    for i, raw in enumerate(checks):
        if not _coerce_expect(raw):
            return (
                f"check {i + 1} has no usable expectation — each check is a "
                "workflows expect: shape, e.g. {files: ['report.md']} or "
                "{summary_contains: ['filed']}"
            )
    return ""


class GoalStore:
    """See the module docstring. ``scheduler`` is the platform's
    ``scheduling.Scheduler`` (or ``None`` for a bare read-only store): the
    store needs it because EVERY state door lives here, and the schedule row
    must track the state no matter which door was used (the resume route goes
    straight to ``transition``/``reopen``, not through the engine).

    ``scheduler`` may also be a ZERO-ARG CALLABLE returning the scheduler —
    resolved at USE time, never at construction, because ``build_platform``
    constructs the GoalEngine (and therefore this store) two lines BEFORE it
    attaches ``platform.scheduler``; an ``__init__``-time capture would bind
    ``None`` forever and quietly kill the whole schedule lifecycle on every
    real install while tests (which build their own engine later) stay green.
    """

    def __init__(self, engine, scheduler=None) -> None:
        self.engine = engine
        self.scheduler = scheduler
        _ensure_table(engine)

    def _resolve_scheduler(self):
        """The live scheduler, or ``None`` (see the class docstring)."""
        sched = self.scheduler
        if sched is not None and callable(sched) and not hasattr(sched, "add_task"):
            try:
                return sched()
            except Exception:  # noqa: BLE001 — no scheduler beats a crashed door
                log.exception("goal scheduler resolver failed")
                return None
        return sched

    @staticmethod
    def schedule_name(goal_id: str) -> str:
        """The scheduler row's unique name for one goal (``goal:<id>``)."""
        return f"goal:{goal_id}"

    # -- CRUD ----------------------------------------------------------------

    def create(
        self,
        *,
        name: str,
        contract_text: str,
        agent_type: str = "builder",
        project_id: str | None = None,
        schedule: str = "",
        allowed_grants: list[str] | None = None,
        budget: dict[str, Any] | None = None,
        verifier: dict[str, Any] | None = None,
        origin: str = "",
        chat_thread_id: str = "",
        agent_name: str = "",
        done_when: str = "",
        local_only: bool = False,
        mode: str = "live",
        understood_json: str = "",
        wake_on: "list[dict[str, Any]] | None" = None,
        tell: str = "",
        browser: str = "",
    ) -> GoalContractRecord:
        """Validate + persist one goal (raises ``ValueError`` with the reason).
        ``chat_thread_id`` (idea 39, 39-a): the chat it was set up from, where
        each try reports (the route stamps only a saved chat). Leap 08-a:
        ``agent_name`` (who works on it; the engine checks it can take a goal
        before this is called), ``done_when`` (the words its checks came
        from) and ``local_only`` (made inside Local only work: every try runs
        Local only)."""
        contract = str(contract_text or "").strip()
        if not contract:
            raise ValueError("a goal needs contract_text — the goal, stated checkably")
        problem = grants_violation(allowed_grants)
        if problem:
            raise ValueError(problem)
        problem = budget_violation(budget)
        if problem:
            raise ValueError(problem)
        problem = verifier_violation(verifier)
        if problem:
            raise ValueError(problem)
        # Leap 08-c: what wakes it (the doors checked what listens; the rules
        # that need no reading are checked again here: a public page only,
        # and none for a goal kept on this computer).
        from . import wake as _wake

        # Review 3: kept on this computer means made inside Local only work OR
        # set up from a chat that is Local only now (``wake.kept_home``); H-14:
        # a chat whose switch could not be read sets no page (None: its words).
        problem = _wake.wakes_problem(
            wake_on,
            local_only=True if local_only is True else (
                bool(wake_on) and _wake.chat_kept_home_read(self.engine, chat_thread_id)),
        )
        if problem:
            raise ValueError(problem)
        record = GoalContractRecord(
            name=str(name or "").strip() or contract[:60],
            contract_text=contract,
            agent_type=str(agent_type or "builder").strip() or "builder",
            # Context spine: empty/whitespace normalizes to None (ungrounded)
            # so "" never masquerades as a project id downstream (reflex rule).
            project_id=(project_id or "").strip() or None,
            schedule=str(schedule or "").strip(),
            allowed_grants_json=json.dumps(
                [str(g).strip() for g in (allowed_grants or []) if str(g).strip()]
            ),
            budget_json=json.dumps(budget if isinstance(budget, dict) else {}),
            verifier_json=json.dumps(
                verifier if isinstance(verifier, dict) else {"kind": "manual"}
            ),
            origin=str(origin or "").strip()[:64],
            chat_thread_id=str(chat_thread_id or "").strip(),
            agent_name=" ".join(str(agent_name or "").split())[:80],
            done_when=" ".join(str(done_when or "").split())[:400],
            local_only=local_only is True,
            # Leap 06-c: a goal from chat waits to be kept (rehearse_first).
            mode="rehearse_first" if str(mode or "live") == "rehearse_first" else "live",
            # Intent-first release 5: the understanding step's kept list.
            understood_json=str(understood_json or "") if isinstance(understood_json, str) else "",
            wake_json=_wake.wake_record(wake_on),
            tell=_wake.norm_tell(tell) if str(tell or "").strip() else "",
            # Next leaps 07-c: only the one word ("jarvis") or nothing.
            browser="jarvis" if str(browser or "").strip().lower() == "jarvis" else "",
        )
        with session_scope(self.engine) as db:
            db.add(record)
            db.commit()
            db.refresh(record)
        if record.wake_json:
            notify_changed(self.engine, record.id)
        # D2 — the schedule is a PROMISE, so keep it or refuse it here, never
        # sell it. A non-empty cron creates the real scheduler row; a cron the
        # scheduler rejects (or a build with no scheduler at all) UNDOES the
        # goal row and raises — a card reading "daily at 09:00" over a goal
        # that can never fire is exactly the false promise this closes.
        if record.schedule:
            scheduler = self._resolve_scheduler()
            if scheduler is None:
                self._delete_row(record.id)
                raise ValueError(
                    "this store has no scheduler, so the schedule "
                    f"{record.schedule!r} would never fire — create the goal "
                    "without a schedule and run it manually"
                )
            try:
                scheduler.add_task(
                    self.schedule_name(record.id),
                    record.schedule,
                    kind="goal",
                    payload={"goal_id": record.id},
                )
            except Exception as exc:  # noqa: BLE001 — undo, then say why
                self._delete_row(record.id)
                raise ValueError(
                    f"schedule {record.schedule!r} was not accepted: {exc}"
                ) from exc
        return record

    def _delete_row(self, goal_id: str) -> None:
        """Best-effort row removal for :meth:`create`'s undo path."""
        try:
            with session_scope(self.engine) as db:
                row = db.get(GoalContractRecord, goal_id)
                if row is not None:
                    db.delete(row)
                    db.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not undo goal row %s after a schedule refusal", goal_id)

    def set_browser(self, goal_id: str, browser: str) -> GoalContractRecord | None:
        """Next leaps 07-c review: whether the goal's tries use the Jarvis
        browser ("jarvis") or not (""), turned off (or back on, its Undo)
        from its row; the next try reads it. One transaction. None when the
        goal is gone; ``ValueError`` for any other word. BLOCKING."""
        value = "jarvis" if str(browser or "").strip().lower() == "jarvis" else ""
        if value == "" and str(browser or "").strip():
            raise ValueError('browser must be "jarvis" or ""')
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            row.browser = value
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    def get(self, goal_id: str) -> GoalContractRecord | None:
        try:
            with session_scope(self.engine) as db:
                return db.get(GoalContractRecord, goal_id)
        except Exception:  # noqa: BLE001 — a listing/read must never raise
            log.exception("goal get failed for %s", goal_id)
            return None

    def list(self, state: str | None = None) -> list[GoalContractRecord]:
        try:
            with session_scope(self.engine) as db:
                stmt = select(GoalContractRecord)
                if state is not None:
                    stmt = stmt.where(GoalContractRecord.state == state)
                stmt = stmt.order_by(GoalContractRecord.created_at.desc())  # type: ignore[attr-defined]
                return list(db.exec(stmt))
        except Exception:  # noqa: BLE001
            log.exception("goal list failed")
            return []

    def remove(self, goal_id: str) -> bool:
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return False
            db.delete(row)
            db.commit()
        notify_changed(self.engine, goal_id)  # leap 08-c: its wake goes with it
        # The schedule row dies with the goal (D2) — unconditionally, so a
        # hand-edited record whose ``schedule`` was blanked still can't leave
        # an orphan row firing iterations for a deleted goal.
        scheduler = self._resolve_scheduler()
        if scheduler is not None:
            try:
                scheduler.remove(self.schedule_name(goal_id))
            except Exception:  # noqa: BLE001 — a scheduler hiccup must not undelete
                log.exception("could not remove the schedule row for goal %s", goal_id)
        return True

    def _sync_schedule(self, goal_id: str, schedule: str, state: str) -> None:
        """Keep the scheduler row's ``enabled`` in lock-step with the goal:
        ENABLED IFF ``active`` (D2). A paused/stopped/tripped/satisfied goal's
        cron must not keep firing refusals every morning; a resumed/reopened
        one must fire again without the user rebuilding anything. Re-creates a
        missing row for an active goal (an older build may have removed it on
        stop). Best-effort — a scheduler hiccup must never fail a state change
        that is already committed."""
        # Leap 08-c: every state door passes here, so the goal waker hears a
        # pause, a stop or a resume of a goal that wakes on something.
        notify_changed(self.engine, goal_id)
        scheduler = self._resolve_scheduler()
        if not schedule or scheduler is None:
            return
        name = self.schedule_name(goal_id)
        try:
            if scheduler.get(name) is None:
                if state == "active":
                    scheduler.add_task(
                        name, schedule, kind="goal", payload={"goal_id": goal_id}
                    )
                return
            scheduler.enable(name, state == "active")
        except Exception:  # noqa: BLE001
            log.exception("could not sync the schedule row for goal %s", goal_id)

    # -- lifecycle -------------------------------------------------------------

    def transition(self, goal_id: str, to_state: str) -> GoalContractRecord:
        """Move a goal along a VALID edge (raises ``ValueError`` otherwise).

        ``satisfied``/``failed``/``stopped``/``tripped``→``active`` are all
        refused here on purpose — resurrection is :meth:`reopen`, explicitly.
        """
        to_state = str(to_state or "").strip().lower()
        if to_state not in GOAL_STATES:
            raise ValueError(f"unknown goal state {to_state!r}; expected one of {GOAL_STATES}")
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            if to_state == row.state:
                return row  # idempotent no-op, not an error
            allowed = GOAL_TRANSITIONS.get(row.state, frozenset())
            if to_state not in allowed:
                raise ValueError(
                    f"a {row.state} goal cannot become {to_state}"
                    + (
                        " — use reopen() to resurrect it explicitly"
                        if to_state == "active"
                        else ""
                    )
                )
            row.state = to_state
            # Leap 08-a: any other state change ends a budget pause, so a goal
            # the user pauses later is never said to be out of budget.
            breaker = row.decoded_breaker()
            if breaker.pop("paused_by", None) is not None:
                row.breaker_json = json.dumps(breaker)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        self._sync_schedule(row.id, row.schedule, row.state)
        return row

    def pause_for_budget(self, goal_id: str) -> tuple[GoalContractRecord | None, bool]:
        """Leap 08-a: an ACTIVE goal whose budget is reached pauses itself:
        ``state="paused"``, ``breaker_json.last_reason = "budget reached"``
        and the ``paused_by`` mark, in ONE write, compare-and-set on the
        state. Returns ``(record, paused_now)``: ``paused_now`` is True only
        for the write that moved it, so the notice is published ONCE however
        many fires or tries reach the gate. The schedule row is disabled with
        it (enabled iff active), so no fire follows. Never raises for a
        missing goal (``(None, False)``)."""
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None, False
            if row.state != "active":
                return row, False
            breaker = row.decoded_breaker()
            breaker["last_reason"] = BUDGET_REACHED
            breaker["paused_by"] = PAUSED_BY_BUDGET
            row.breaker_json = json.dumps(breaker)
            row.state = "paused"
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        self._sync_schedule(row.id, row.schedule, row.state)
        return row, True

    def mark_done(self, goal_id: str) -> GoalContractRecord:
        """Leap 08-a (review): the owner marks a goal ONLY THEY can finish
        (``verifier.kind == "manual"``, "Only you can mark this done") done:
        ``active`` or ``paused`` -> ``satisfied`` in ONE write, the budget
        mark cleared, the schedule disabled with it (enabled iff active). A
        goal Jarvis checks ends by its own check, never by this door; a
        finished, stopped or tripped goal cannot be marked done. Raises
        ``ValueError`` with the sentence."""
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            if str(row.decoded_verifier().get("kind") or "manual") != "manual":
                raise ValueError(DONE_BY_ITS_CHECK)
            if row.state not in ("active", "paused"):
                raise ValueError(f"a {row.state} goal cannot be marked done")
            row.state = "satisfied"
            breaker = row.decoded_breaker()
            if breaker.pop("paused_by", None) is not None:
                row.breaker_json = json.dumps(breaker)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        self._sync_schedule(row.id, row.schedule, row.state)
        return row

    def note_refusal(self, goal_id: str, reason: str) -> bool:
        """Leap 08-a (review, D-08.3): remember why the goal's last try was
        refused while it stays ACTIVE (its agent is paused or out of its
        allowance, its model would leave this network). True only when the
        reason is NEW (compare-and-set on ``breaker_json.refused``), so the
        refusal is said ONCE per reason, not at every fire; a try that runs
        clears it (:meth:`clear_refusal`), so a later refusal speaks again.
        Never raises (False: nothing is said twice when unsure)."""
        said = " ".join(str(reason or "").split())[:400]
        try:
            with session_scope(self.engine) as db:
                row = db.get(GoalContractRecord, goal_id)
                if row is None:
                    return False
                breaker = row.decoded_breaker()
                if breaker.get("refused") == said:
                    return False
                breaker["refused"] = said
                row.breaker_json = json.dumps(breaker)
                db.add(row)
                db.commit()
            return True
        except Exception:  # noqa: BLE001 — unsure: say it (the old behaviour)
            log.warning("goal %s: its refusal could not be noted", goal_id, exc_info=True)
            return True

    def clear_refusal(self, goal_id: str) -> None:
        """A try RAN: forget the last refusal, so the next one is said.
        Writes only when there is one. Never raises."""
        try:
            with session_scope(self.engine) as db:
                row = db.get(GoalContractRecord, goal_id)
                if row is None:
                    return
                breaker = row.decoded_breaker()
                if breaker.pop("refused", None) is None:
                    return
                row.breaker_json = json.dumps(breaker)
                db.add(row)
                db.commit()
        except Exception:  # noqa: BLE001
            log.warning("goal %s: its last refusal could not be cleared", goal_id, exc_info=True)

    def set_budget(self, goal_id: str, budget: dict[str, Any]) -> GoalContractRecord:
        """Leap 08-a: Add budget. Replaces the goal's budget through the ONE
        write-time rule (:func:`budget_violation`), and refuses a bound at or
        below what the goal has already used (it would pause again at once;
        the sentence says what it used). The state is not touched here: the
        caller resumes. Raises ``ValueError`` with the reason."""
        problem = budget_violation(budget)
        if problem:
            raise ValueError(problem)
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            from .models import budget_exceeded

            if budget_exceeded(budget, row.decoded_spent()):
                raise ValueError(
                    "that budget is not more than this goal has already used "
                    f"({used_words(budget, row.decoded_spent())}); give it more than that"
                )
            row.budget_json = json.dumps(budget)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    def add_checker_spend(
        self, goal_id: str, *, tokens: int = 0, dollars: float = 0.0
    ) -> GoalContractRecord | None:
        """Leap 08-a (D-08.1): bill ONE checker call (the second model that
        tries to prove the goal is not done) against the goal's budget: its
        tokens and dollars are added to the goal's own counters AND to the
        ``checker_*`` counters the card shows, in one write. Not an
        iteration; the accounted session stamp is left as it is."""
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            raw = _raw_spent(row)
            spent = row.decoded_spent()
            tok = max(0, int(tokens or 0))
            usd = max(0.0, float(dollars or 0.0))
            spent["tokens"] = int(spent["tokens"]) + tok
            spent["dollars"] = round(float(spent["dollars"]) + usd, 6)
            spent["checker_tokens"] = int(spent["checker_tokens"]) + tok
            spent["checker_dollars"] = round(float(spent["checker_dollars"]) + usd, 6)
            spent["checker_calls"] = int(spent["checker_calls"]) + 1
            if raw.get("last_session_id"):
                spent["last_session_id"] = raw["last_session_id"]
            row.spent_json = json.dumps(spent)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    def reopen(self, goal_id: str) -> GoalContractRecord:
        """The EXPLICIT resurrection: any non-active goal → active.

        Clears the breaker (stale failures must not instantly re-trip a goal
        the user just deliberately revived) and stamps ``updated_at``. Raises
        ``ValueError`` for unknown / already-active.
        """
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            if row.state == "active":
                raise ValueError("goal is already active")
            row.state = "active"
            row.breaker_json = json.dumps({"failures": []})
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        self._sync_schedule(row.id, row.schedule, row.state)
        return row

    # -- accounting -------------------------------------------------------------

    def add_spend(
        self,
        goal_id: str,
        *,
        tokens: int = 0,
        dollars: float = 0.0,
        wallclock_s: float = 0.0,
        iterations: int = 1,
        session_id: str = "",
    ) -> GoalContractRecord | None:
        """Accumulate one iteration's spend (one read-modify-write transaction).

        Single-writer by design (the GoalEngine awaits each iteration end to
        end), so this is atomic-enough without a version column. Returns the
        updated row, or ``None`` for an unknown goal.

        ``session_id`` stamps ``spent_json.last_session_id`` IN THE SAME WRITE
        (D7): the billed-flag and the balance land in one transaction, so
        there is no crash window where the spend committed but the "already
        billed" marker did not — which is precisely the window that would let
        :meth:`GoalEngine.rehydrate` bill the same completed session twice.
        Empty ``session_id`` preserves the previous stamp (a seed/adjustment
        must not erase the idempotence key).
        """
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            prior_sid = self.last_accounted_session(row)
            spent = row.decoded_spent()
            spent["tokens"] = int(spent["tokens"]) + max(0, int(tokens or 0))
            spent["dollars"] = round(float(spent["dollars"]) + max(0.0, float(dollars or 0.0)), 6)
            spent["wallclock_s"] = round(
                float(spent["wallclock_s"]) + max(0.0, float(wallclock_s or 0.0)), 3
            )
            spent["iterations"] = int(spent["iterations"]) + max(0, int(iterations or 0))
            accounted = str(session_id or "").strip() or prior_sid
            if accounted:
                spent["last_session_id"] = accounted
            row.spent_json = json.dumps(spent)
            row.last_run_at = utcnow()
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    def record_success(self, goal_id: str) -> GoalContractRecord | None:
        """A successful iteration RESETS the consecutive-failure counter
        (v1.231.0, AE5). The windowed timestamps are left alone — three
        failures inside 30 minutes still trip whatever landed between them."""
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            breaker = row.decoded_breaker()
            if int(breaker.get("consecutive") or 0) == 0:
                return row
            breaker["consecutive"] = 0
            row.breaker_json = json.dumps(breaker)
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    def record_failure(self, goal_id: str, reason: str) -> tuple[GoalContractRecord | None, bool]:
        """Append one failure to the breaker and trip if the window fills —
        or if this is the ``BREAKER_MAX_FAILURES``-th failure IN A ROW.

        Returns ``(record, tripped_now)``. Failure timestamps are PRUNED to the
        window on every write, so old failures age out instead of counting
        forever; the ``consecutive`` counter is not pruned — it resets only on
        a success (:meth:`record_success`) or a reopen — so a goal that fails
        every night trips on the third night (v1.231.0, AE5). The state write
        happens here (durable before anything else reads it); the EVENT is
        the engine's job — this store has no bus.
        """
        now = utcnow()
        cutoff = now - timedelta(seconds=BREAKER_WINDOW_S)
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None, False
            breaker = row.decoded_breaker()
            failures = []
            for iso in breaker.get("failures", []):
                parsed = _parse_iso(iso)
                if parsed is not None and parsed >= cutoff:
                    failures.append(iso)
            failures.append(now.isoformat())
            breaker["failures"] = failures
            breaker["last_reason"] = str(reason or "")[:400]
            try:
                consecutive = int(breaker.get("consecutive") or 0) + 1
            except (TypeError, ValueError):
                consecutive = 1
            breaker["consecutive"] = consecutive
            tripped_now = False
            if (
                len(failures) >= BREAKER_MAX_FAILURES or consecutive >= BREAKER_MAX_FAILURES
            ) and row.state == "active":
                breaker["tripped_at"] = now.isoformat()
                row.state = "tripped"
                tripped_now = True
            row.breaker_json = json.dumps(breaker)
            row.updated_at = now
            db.add(row)
            db.commit()
            db.refresh(row)
        if tripped_now:
            # A tripped goal's cron must stop firing refusals (D2's iff-active
            # rule); reopen re-enables it along with clearing the breaker.
            self._sync_schedule(row.id, row.schedule, row.state)
        return row, tripped_now

    @staticmethod
    def last_accounted_session(record: GoalContractRecord) -> str:
        """The session id whose spend is already in ``spent_json`` (see
        :meth:`add_spend`), or ``""``. Read raw — ``decoded_spent`` serves the
        four counters only."""
        try:
            raw = json.loads(record.spent_json or "{}")
        except (TypeError, ValueError):
            return ""
        return str(raw.get("last_session_id") or "") if isinstance(raw, dict) else ""

    def set_checkpoint(self, goal_id: str, checkpoint: dict[str, Any]) -> GoalContractRecord | None:
        """Replace the carry-forward checkpoint (the engine composes it)."""
        with session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            row.checkpoint_json = json.dumps(checkpoint if isinstance(checkpoint, dict) else {})
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
            return row

    # -- leap 08-c: what wakes it, and when it tells you ----------------------

    def set_wake(self, goal_id: str, wake_on: Any) -> tuple[GoalContractRecord, str]:
        """Replace what wakes the goal (``[]`` = nothing does). The rules
        that need no reading are checked here (a public page, none for a goal
        kept on this computer); the door checked what listens. Returns
        ``(record, the wake_json it had)`` for Undo. Raises ``ValueError``."""
        from . import wake as _wake

        with _wake.WAKE_LOCK, session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            # Review 3: the goal's own flag OR its chat's Local only now (H-14:
            # a switch that could not be read sets no page, in its own words).
            problem = _wake.wakes_problem(wake_on, local_only=bool(wake_on) and _wake.kept_home_read(self.engine, row))
            if problem:
                raise ValueError(problem)
            before = str(row.wake_json or "")
            gap = row.decoded_wake().get("gap_s")
            row.wake_json = _wake.wake_record(wake_on, gap)
            # A page it no longer watches is forgotten: watched again later,
            # it starts from a new first reading (review).
            state = row.decoded_wake_state()
            _wake.keep_seen_pages(state, row.wake_json)
            row.wake_state_json = json.dumps(state, default=str) if state else ""
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        notify_changed(self.engine, goal_id)
        return row, before

    def put_wake_back(
        self, goal_id: str, *, wake_json: "str | None" = None, tell: "str | None" = None
    ) -> "GoalContractRecord | None":
        """Undo of a change to what wakes a goal or when it tells you: put
        back exactly the one(s) given (``None`` = left as it is; each was
        checked when it was set), in ONE transaction under the wake lock, and
        nothing else (never its state, its schedule or the rest of its
        books). None when the goal is gone."""
        from . import wake as _wake

        with _wake.WAKE_LOCK, session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None
            if wake_json is not None:
                row.wake_json = str(wake_json or "")
            if tell is not None:
                row.tell = str(tell or "")
            state = row.decoded_wake_state()
            _wake.keep_seen_pages(state, row.wake_json)
            row.wake_state_json = json.dumps(state, default=str) if state else ""
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        notify_changed(self.engine, goal_id)
        return row

    def set_tell(self, goal_id: str, tell: str) -> tuple[GoalContractRecord, str]:
        """"Tell me less" (``less``) or "Tell me when something changes"
        (``on_change``). Returns ``(record, the tell it had)`` for Undo (""
        reads as ``on_change``). Raises ``ValueError`` for a missing goal."""
        from . import wake as _wake

        with _wake.WAKE_LOCK, session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                raise ValueError(f"no such goal: {goal_id}")
            before = str(row.tell or "")
            row.tell = _wake.norm_tell(tell) if str(tell or "").strip() else ""
            row.updated_at = utcnow()
            db.add(row)
            db.commit()
            db.refresh(row)
        return row, before

    def update_wake_state(self, goal_id: str, fn: Any) -> tuple["GoalContractRecord | None", Any]:
        """Read-modify-write the wake's books under ONE lock and ONE
        transaction: ``fn(state, row) -> result`` mutates ``state``.
        ``(record after, result)``; ``(None, None)`` for a missing goal."""
        from . import wake as _wake

        with _wake.WAKE_LOCK, session_scope(self.engine) as db:
            row = db.get(GoalContractRecord, goal_id)
            if row is None:
                return None, None
            state = row.decoded_wake_state()
            result = fn(state, row)
            row.wake_state_json = json.dumps(state, default=str)
            db.add(row)
            db.commit()
            db.refresh(row)
            return row, result


def goal_view(record: GoalContractRecord) -> dict[str, Any]:
    """One goal contract, FLAT, for the route/dashboard — decoded, never raw JSON.

    ``trip_reason`` is the CANONICAL top-level field the surfaces read: the
    breaker's honest reason when ``state == "tripped"``, ``None`` otherwise
    (always present, so a typed client never branches on key existence). The
    same text is mirrored at ``breaker.reason`` for the fallback path the
    surfaces also carry — one truth, two addresses, both from the record.
    """
    breaker = record.decoded_breaker()
    reason = str(breaker.get("last_reason") or "").strip() or None
    tripped = record.state == "tripped"
    verifier = record.decoded_verifier()
    judge_was_the_only_gate = verifier.get("kind") == "judged" or (
        # D4: `adversarial` with ZERO checks is evidentially identical to
        # `judged` — the judge is the only gate — so satisfying it must not
        # read "adversarially verified" as if the ledger anchored anything.
        # The label follows the EVIDENCE, not the kind string.
        verifier.get("kind") == "adversarial"
        and not verifier.get("checks")
    )
    if record.state == "satisfied" and judge_was_the_only_gate:
        # LOUD LABEL (G2): this satisfaction rests on a model's judgment,
        # not on ledger-proven checks, and the card must say so — "a model
        # said so" must never read like "the ledger proved it".
        verifier["judged_note"] = "satisfied by model judgment — no deterministic checks"
    spent = record.decoded_spent()
    budget = record.decoded_budget()
    # Leap 08-a: a goal paused at its budget says so in ONE sentence ("Budget
    # reached: $5.00 of $5.00. Add more?"); a pause by the user's own hand
    # says nothing here.
    paused_reason = budget_reached_words(budget, spent) if record.paused_for_budget() else None
    from .checker import verifier_words as _checker_words

    checker_words = _checker_words(record.decoded_verifier())
    if record.state == "satisfied" and record.decoded_verifier().get("kind") == "manual":
        # Leap 08-a (review): a goal only its owner could finish, finished:
        # by their own press (the engine never satisfies one).
        checker_words = MARKED_DONE_WORDS
    return {
        "id": record.id,
        "name": record.name,
        # Leap 08-a: who works on it ("" = the goal's own agent type), the
        # words "Done when" was given, and whether it runs Local only.
        "agent_name": str(getattr(record, "agent_name", "") or ""),
        "done_when": str(getattr(record, "done_when", "") or ""),
        "local_only": bool(getattr(record, "local_only", False)),
        # Next leaps 07-c: "jarvis" when its tries use the Jarvis browser
        # with nobody there, else "".
        "browser": "jarvis" if str(getattr(record, "browser", "") or "") == "jarvis" else "",
        # Leap 06-c: "live", or "rehearse_first" while it waits to be kept.
        "mode": "live" if str(getattr(record, "mode", None) or "live") == "live" else "rehearse_first",
        "paused_reason": paused_reason,
        # Leap 08-a: the budget used, in words, per bound ("" = unlimited),
        # and who decides it is done, in words ("Only you can mark this
        # done.", or the checks and the second model with its cost).
        "used_words": used_words(budget, spent),
        "checker_words": checker_words,
        # Leap 08-a (review): the Mark done press is offered (a goal only its
        # owner can finish, still running or paused).
        "can_mark_done": record.state in ("active", "paused")
        and record.decoded_verifier().get("kind") == "manual",
        # Idea 39 (39-a): the chat its tries report to ("" = none).
        "chat_thread_id": str(getattr(record, "chat_thread_id", "") or ""),
        "contract_text": record.contract_text,
        "agent_type": record.agent_type,
        "project_id": record.project_id,
        "schedule": record.schedule,
        "allowed_grants": record.decoded_grants(),
        "budget": budget,
        "spent": spent,
        "verifier": verifier,
        "state": record.state,
        "trip_reason": reason if tripped else None,
        "breaker": {
            "failures": list(breaker.get("failures", [])),
            "consecutive": int(breaker.get("consecutive") or 0),
            "reason": reason,
            "tripped_at": breaker.get("tripped_at"),
        },
        "checkpoint": record.decoded_checkpoint(),
        # Leap 08-c: what wakes it, how often it woke and ran, a quiet try's
        # line, a widened gap, and when it tells you, all in words.
        "wake": _wake_view(record),
        "origin": record.origin,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
        "last_run_at": record.last_run_at.isoformat() if record.last_run_at else None,
    }


def _wake_view(record: GoalContractRecord) -> dict[str, Any]:
    """Leap 08-c: the wake's lines for a goal's card (``goals/wake.
    state_words``) plus what wakes it. Never raises."""
    try:
        from .wake import state_words

        out = state_words(record)
        out["on"] = record.decoded_wake()["on"]
        return out
    except Exception:  # noqa: BLE001 — the goal still shows
        log.warning("goal %s: its wake could not be read", getattr(record, "id", "?"), exc_info=True)
        return {"words": "", "on": [], "tell": "on_change", "tell_words": "", "counts_words": "",
                "quiet_words": "", "widened_words": "", "quiet_at": ""}


def _parse_iso(value: str):
    """Parse a breaker timestamp; ``None`` for garbage (a hand-edited row must
    not crash failure recording — it just stops counting the bad entry)."""
    from datetime import datetime, timezone

    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
