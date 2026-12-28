"""Goal records — a STANDING INTENTION with a contract, a hard budget, a
verifier, and a lifecycle that survives restarts (G1, v1.208.0).

A :class:`GoalContractRecord` is not a task: a task runs once and ends; a goal stays
until its contract is verifiably met, its budget refuses further spend, its
breaker trips, or the user stops it. Each *iteration* is one ordinary agent
session (same permission engine, same ledger, same review posture) — the goal
adds bookkeeping around it, never power.

Trust posture, stated plainly:

* **The deny floor is NOT representable here.** ``allowed_grants_json`` holds
  tools pre-granted to every iteration's session, and a goal runs UNATTENDED —
  so :func:`grants_violation` refuses the host-touching floor tools
  (``shell`` / ``repl`` / ``browser_use`` / ``web_action`` / ``mcp_call``,
  :data:`~iron_jarvis.tools.permissions.DENY_FLOOR_TOOLS`) at WRITE time. The
  interactive per-session grant is the sanctioned way to arm one of those for
  one task; a durable record that re-grants it forever, headless, is exactly
  the loophole the floor exists to close. Checked again at spawn time
  (one rule set, two call sites — the capability-store pattern), because a row
  can reach the database from an older build or a hand edit.
* **A budget bound is absent only by explicit choice.** A missing key in
  ``budget_json`` means unlimited BY EXPLICIT ABSENCE — so a FRESH record must
  carry at least one bound, or ``unlimited: true`` set deliberately
  (:func:`budget_violation`). "I forgot to cap it" must not parse the same as
  "I chose not to cap it".
* **A ``checks`` verifier must actually check something.** ``kind:"checks"``
  with zero usable checks would auto-satisfy vacuously on the first completed
  session, so it is refused at write time (validated in ``store.py``, which
  reuses the workflows ``expect:`` coercion — one vocabulary, not two).

Registration: this table is created lazily by ``GoalStore._ensure_table``
(belt-and-braces), and the coordinator must ALSO add ``"..goals.models"`` to
``core.db._LATE_MODEL_MODULES`` so an EXISTING install's reconciler can see it
— the v1.151.2 lesson (a lazily-created table lands on every fresh test DB and
on no real install). This module stays import-light for exactly that reason
(the capability/routes lesson: nothing heavy behind a table registration).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

#: Lifecycle states. ``tripped`` is the circuit breaker's state (failures, not
#: intent); ``stopped`` is the user's "no more"; ``satisfied`` is the verifier's
#: verdict and only an explicit ``reopen`` resurrects it.
GOAL_STATES: tuple[str, ...] = (
    "active",
    "paused",
    "satisfied",
    "failed",
    "stopped",
    "tripped",
)

#: Valid transitions for :meth:`GoalStore.transition`. Deliberately narrow:
#: ``satisfied`` / ``failed`` / ``stopped`` have NO outgoing edges here, and
#: ``tripped`` can only be stopped — every resurrection (satisfied→active,
#: tripped→active, …) goes through the EXPLICIT :meth:`GoalStore.reopen`, which
#: also clears the breaker so a reopened goal does not instantly re-trip on
#: stale failures. "It quietly went active again" must be impossible.
GOAL_TRANSITIONS: dict[str, frozenset[str]] = {
    "active": frozenset({"paused", "satisfied", "failed", "stopped", "tripped"}),
    "paused": frozenset({"active", "stopped"}),
    "tripped": frozenset({"stopped"}),
    "satisfied": frozenset(),
    "failed": frozenset(),
    "stopped": frozenset(),
}

#: Circuit breaker (the renderer-watchdog pattern): this many failed iterations
#: inside the window trips the goal instead of letting it burn budget retrying
#: a broken world state forever — OR this many CONSECUTIVE failures with no
#: successful iteration between them, whatever their spacing (v1.231.0, audit
#: AE5: a nightly goal's failures were each 24 h apart, so the 30-minute window
#: could never hold three and "every night at 3 am" could fail forever). The
#: counter lives at ``breaker_json.consecutive`` and resets on a success.
BREAKER_MAX_FAILURES = 3
BREAKER_WINDOW_S = 30 * 60

#: The recognized budget bounds and the ``spent_json`` counter each gates.
BUDGET_BOUNDS: tuple[tuple[str, str], ...] = (
    ("max_tokens", "tokens"),
    ("max_dollars", "dollars"),
    ("max_wallclock_s", "wallclock_s"),
)

#: Verifier kinds — the LADDER (G2, v1.209.0). The doer never grades itself
#: unlabeled:
#:
#: * "checks"      — tier 1: deterministic, ledger-evidenced expectations (the
#:   workflows verified-steps machinery). Shipped in G1, byte-identical since.
#: * "adversarial" — tier 2: optional checks run FIRST (all must pass exactly
#:   as tier 1); then a fresh-context one-shot judge is briefed to REFUTE
#:   satisfaction. Satisfied only when the checks pass AND the judge fails to
#:   refute. No real provider ⇒ the judge cannot run ⇒ the iteration records
#:   "verification pending" and does NOT satisfy (the honest-mock rule — a
#:   scripted mock verdict would be a fabricated one, and silently falling
#:   back to checks-only would quietly demote the tier the user chose).
#: * "judged"      — tier 3: the judge alone, same refute framing, same
#:   honest-mock refusal — and ``goal_view`` labels a satisfaction earned this
#:   way loudly (``verifier.judged_note``), because "a model said so" must
#:   never read like "the ledger proved it".
#: * "manual"      — only the user can declare it satisfied; the engine NEVER
#:   auto-satisfies a manual goal.
VERIFIER_KINDS: tuple[str, ...] = ("checks", "adversarial", "judged", "manual")

#: Leap 08-a (D-08.1): what a goal's checker (the second model that tries to
#: prove a goal is NOT done) has cost, kept INSIDE the four counters it is
#: also added to (it is counted against the goal's budget) so the goal card
#: can say which part of the spend was the checker's. Additive keys of
#: ``spent_json``; an older row reads 0.
_ZERO_CHECKER = {"checker_tokens": 0, "checker_dollars": 0.0, "checker_calls": 0}

_ZERO_SPENT = {"tokens": 0, "dollars": 0.0, "wallclock_s": 0.0, "iterations": 0, **_ZERO_CHECKER}

#: Leap 08-a: the breaker's word for a goal that paused itself at its budget
#: (``breaker_json.last_reason``), and the mark that says the pause was the
#: budget's, not the user's (``breaker_json.paused_by``; any other state
#: change clears it).
BUDGET_REACHED = "budget reached"
PAUSED_BY_BUDGET = "budget"

#: Leap 08-d: the ``agent_name`` of a goal given to the TEAM. Each try is one
#: objective (``agents/objective.create_objective``, the mission door's own
#: function), its cost on the goal is every run of that objective. Resolved
#: BEFORE the user's own agents, so a custom agent named "team" is not a goal
#: worker (the goal card leaves it off its list). "the team" is kept as this.
TEAM_WORKER = "team"
_TEAM_SAID = frozenset({"team", "the team"})


def names_the_team(name: Any) -> bool:
    """Does a goal's ``agent_name`` give it to the team ("team" or "the
    team", any case, any spacing)? Pure."""
    return " ".join(str(name or "").split()).casefold() in _TEAM_SAID


class GoalContractRecord(SQLModel, table=True):
    """One durable GOAL CONTRACT (see the module docstring).

    ``__tablename__`` is EXPLICIT because the natural default would collide:
    the Motivation Layer's ``motivation/models.py`` defines its own
    ``GoalRecord`` (table ``goalrecord``) — a different concept (a dial-based
    standing intent the deliberation loop reads), not this
    contract+budget+verifier record — and two SQLModel classes may not share
    one table. Hence the distinct class name AND the distinct table name. The
    id prefix stays ``goal_`` (ids never collide across tables; the prefix is
    for humans).
    """

    __tablename__ = "goalcontract"  # type: ignore[assignment]

    id: str = Field(default_factory=lambda: new_id("goal"), primary_key=True)
    name: str = ""
    #: The goal, stated CHECKABLY — this text is the first line of every
    #: iteration's task, so it must say what "done" looks like.
    contract_text: str = ""
    #: The builtin agent shape iterations run as (unknown values fall back to
    #: builder at spawn, the workflows convention).
    agent_type: str = "builder"
    #: Context spine: iterations run grounded in this project (None = ungrounded).
    project_id: str | None = Field(default=None, index=True)
    #: Cron string for the scheduler's ``kind="goal"`` dispatch, or "" =
    #: manual / continuous (run-now only). NOTHING in this package runs on its
    #: own timer — cadence always comes from outside (see ``engine.py``).
    schedule: str = ""
    #: JSON list of tool names pre-granted to every iteration session
    #: (``Session.allow_tools_json``). Deny-floor tools are refused at write
    #: AND spawn time — see the module docstring.
    allowed_grants_json: str = "[]"
    #: JSON ``{max_tokens?, max_dollars?, max_wallclock_s?, unlimited?}``.
    budget_json: str = "{}"
    #: JSON ``{tokens, dollars, wallclock_s, iterations}`` — accumulated across
    #: every iteration. Single-writer (the GoalEngine) by design.
    spent_json: str = json.dumps(_ZERO_SPENT)
    #: JSON ``{kind: "checks"|"manual", checks?: [expect-dicts]}`` where each
    #: check is a workflows ``expect:`` shape ({files?, summary_contains?}).
    verifier_json: str = json.dumps({"kind": "manual"})
    state: str = Field(default="active", index=True)
    #: JSON ``{failures: [iso...], consecutive?, last_reason?, tripped_at?}``
    #: — failure timestamps pruned to the breaker window on write;
    #: ``consecutive`` counts failures since the last success (never pruned,
    #: reset by a successful iteration and by reopen).
    breaker_json: str = json.dumps({"failures": []})
    #: JSON carry-forward: ``{last_session_id?, running_session_id?, iteration?,
    #: files?, remaining?, at?}`` — DETERMINISTIC (session id + ledger files +
    #: the session's recorded summary), never model-written in G1.
    checkpoint_json: str = "{}"
    #: TX-01 provenance of the RECORD itself (who created the goal): user_task |
    #: chat | api | "" = unattributed. Iteration sessions carry their own
    #: ``origin="goal:<id>"`` stamp.
    origin: str = ""
    #: Idea 39 (39-a): the saved chat this was set up from; each result is
    #: written there as a REPORT (``agents/chat_delivery.report_to_chat``).
    #: "" = it reports nowhere (made on a page, or Stop reporting).
    #: Additive; NULL on an older table reads as "". Indexed (the plan;
    #: ``core.db._HOT_INDEXES`` gives an older table the same index).
    chat_thread_id: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_run_at: datetime | None = None
    #: Leap 06-b: when the user pressed Keep it on a rehearsal of this goal
    #: (None = never). Additive column (auto-reconciled).
    rehearsed_at: datetime | None = None
    #: Leap 08-a: WHO works on it — one of the user's own agents by name (a
    #: custom agent, resolved at every try through
    #: ``agents/resolve.resolve_for_unattended``: held to its own model and
    #: allowance, refused in words when it is paused, supervisor-based or
    #: gone), or a builtin type's value. "" = ``agent_type`` as before.
    #: Additive column (auto-reconciled; NULL on an older row reads "").
    agent_name: str = ""
    #: Leap 08-a: the "Done when" words the goal was made with (shown on its
    #: card; its checks were derived from them by code, ``goals/checker``).
    #: "" = none given. Additive column.
    done_when: str = ""
    #: H-1 / leap 08-a: made inside Local only work, so every try runs Local
    #: only (and its checker with it), whatever becomes of its chat. Only
    #: ever turned ON, and only when the record is made. Additive column.
    local_only: bool = False
    #: Leap 06-c: "live", or "rehearse_first" for a goal Jarvis made that
    #: waits for the user before its first try (``tools/rehearse_first``):
    #: a try nobody asked for starts nothing until it is kept. Additive;
    #: NULL reads as live.
    mode: str | None = Field(default="live")
    #: Next leaps 07-c: "jarvis" when its tries may use the Jarvis browser
    #: with nobody there, inside each site's consent (``browser/unattended``);
    #: "" otherwise. Additive; NULL reads as "".
    browser: str | None = Field(default="")
    #: Intent-first release 5: what the understanding step named when the
    #: user described the goal (``capability_search/task_step``: ``{"tools",
    #: "record"}``, feature names only), kept for every try; the step is not
    #: asked again on a try's task (it holds the goal's progress). "" = none
    #: (a goal made before release 5: its tries arm on the word rules).
    #: Additive column.
    understood_json: str = ""
    #: Leap 08-c: what wakes it (``goals/wake``): JSON ``{"on": [{kind,
    #: match?, url?}], "gap_s": 900}``; a hub start that matches starts ONE
    #: try, at most one every ``gap_s``. "" = nothing wakes it (its schedule
    #: and Run now still do). This record IS the waiter (the hub's waiter is
    #: armed from it): a restart loses none. Additive column.
    wake_json: str = ""
    #: Leap 08-c (D-08.3): when its tries report: "" or "on_change" (only a
    #: try that changed something, a few a day, plus its finish), or "less"
    #: (Tell me less: only when it finishes or needs you). Additive column.
    tell: str = ""
    #: Leap 08-c: the wake's own books (``goals/wake``): ``{heard, ran,
    #: last_woke_at, held, seen, quiet, streak, gap_s, reports, page_seen}``.
    #: Written by code only, under a compare-and-set. Additive column.
    wake_state_json: str = ""

    # -- never-raising decoded views ---------------------------------------
    # (the store's loads must not die on a hand-edited or half-written row)

    def decoded_grants(self) -> list[str]:
        vals = _loads(self.allowed_grants_json, [])
        if not isinstance(vals, list):
            return []
        return [str(v).strip() for v in vals if str(v).strip()]

    def decoded_budget(self) -> dict[str, Any]:
        val = _loads(self.budget_json, {})
        return val if isinstance(val, dict) else {}

    def decoded_spent(self) -> dict[str, Any]:
        val = _loads(self.spent_json, {})
        if not isinstance(val, dict):
            val = {}
        out = dict(_ZERO_SPENT)
        for key in out:
            try:
                out[key] = type(out[key])(val.get(key) or 0)
            except (TypeError, ValueError):
                pass
        return out

    def paused_for_budget(self) -> bool:
        """Leap 08-a: is this goal paused BECAUSE its budget was reached
        (not by the user's own hand)? Never raises."""
        return self.state == "paused" and self.decoded_breaker().get("paused_by") == PAUSED_BY_BUDGET

    def decoded_verifier(self) -> dict[str, Any]:
        val = _loads(self.verifier_json, {})
        if not isinstance(val, dict):
            return {"kind": "manual"}
        kind = str(val.get("kind") or "manual").strip().lower()
        if kind not in VERIFIER_KINDS:
            kind = "manual"
        checks = val.get("checks")
        return {"kind": kind, "checks": checks if isinstance(checks, list) else []}

    def decoded_breaker(self) -> dict[str, Any]:
        val = _loads(self.breaker_json, {})
        if not isinstance(val, dict):
            val = {}
        failures = val.get("failures")
        val["failures"] = [str(f) for f in failures] if isinstance(failures, list) else []
        return val

    def decoded_checkpoint(self) -> dict[str, Any]:
        val = _loads(self.checkpoint_json, {})
        return val if isinstance(val, dict) else {}

    def decoded_wake(self) -> dict[str, Any]:
        """Leap 08-c: ``{"on": [...], "gap_s": int}`` (``on`` empty = nothing
        wakes it). Never raises."""
        val = _loads(getattr(self, "wake_json", "") or "", {})
        if not isinstance(val, dict):
            val = {}
        on = val.get("on")
        try:
            gap = int(val.get("gap_s") or 0)
        except (TypeError, ValueError):
            gap = 0
        return {
            "on": [dict(w) for w in on if isinstance(w, dict) and w.get("kind")] if isinstance(on, list) else [],
            "gap_s": gap,
        }

    def decoded_wake_state(self) -> dict[str, Any]:
        """Leap 08-c: the wake's books (``{}`` for none). Never raises."""
        val = _loads(getattr(self, "wake_state_json", "") or "", {})
        return val if isinstance(val, dict) else {}


class PageWatchRecord(SQLModel, table=True):
    """Leap 08-c: one public web page a goal watches ("a watcher on a web
    page"), shared by every goal that watches the same address. The goal
    waker (``goals/wake.GoalWaker``) reads it at most every ``interval_s``
    (never under 15 minutes, D-08.2) and ONLY while an active goal watches
    it. Whether a reading WAKES a goal is decided against the fingerprint
    that goal last saw (its own wake books, ``wake.PAGE_SEEN_KEY``), never
    this shared row's, which outlives the goals that watched it. Holds no
    page text: only a fingerprint of it."""

    __tablename__ = "pagewatch"  # type: ignore[assignment]

    id: str = Field(default_factory=lambda: new_id("page"), primary_key=True)
    url: str = Field(default="", index=True)
    interval_s: int = 900
    #: sha256 of the page's readable text at its last reading, whitespace
    #: folded ("" = no reading yet).
    last_hash: str = ""
    last_checked_at: datetime | None = None
    #: Why the last reading failed, in words ("" = it was read).
    last_error: str = ""
    last_changed_at: datetime | None = None
    #: The page's title at the last reading (outside words: fenced in a task).
    title: str = ""
    created_at: datetime = Field(default_factory=utcnow)


def _loads(raw: str, default):
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# write-time validators (pure, importable — one rule set for store AND engine)
# ---------------------------------------------------------------------------


def grants_violation(grants: Any) -> str:
    """Why this ``allowed_grants`` value may never be stored, or ``""``.

    Returns the sentence to show, never a bare bool (a refusal without a "why"
    is what makes a caller retry the same thing). The floor set is imported,
    not copied — if the floor grows, this check grows with it.
    """
    from ..tools.permissions import DENY_FLOOR_TOOLS

    if grants is None:
        return ""
    if not isinstance(grants, (list, tuple)):
        return "allowed_grants must be a list of tool names"
    floor_hits = sorted(
        {str(g).strip() for g in grants if str(g).strip() in DENY_FLOOR_TOOLS}
    )
    if floor_hits:
        return (
            f"{', '.join(floor_hits)} cannot be pre-granted to a goal — "
            f"{', '.join(sorted(DENY_FLOOR_TOOLS))} are on the deny floor, and a "
            "goal runs unattended, so a durable grant here would be a standing "
            "headless bypass. Grant one of these per-session, interactively, "
            "or give the goal a narrow tool that does the one thing it needs."
        )
    return ""


def budget_violation(budget: Any) -> str:
    """Why this budget may never be stored on a FRESH record, or ``""``.

    The rule: at least one positive finite bound, OR ``unlimited: true`` set
    deliberately — and never both, because "unlimited but capped" is a
    contradiction someone will read the convenient half of.
    """
    import math

    if budget is None or not isinstance(budget, dict):
        return (
            "a goal needs a budget: set at least one of max_tokens / "
            "max_dollars / max_wallclock_s, or unlimited: true if no bound is "
            "genuinely intended"
        )
    bounds: list[str] = []
    for bound_key, _spent_key in BUDGET_BOUNDS:
        val = budget.get(bound_key)
        if val is None:
            continue
        if isinstance(val, bool):
            return f"budget {bound_key} must be a positive number, got {val!r}"
        try:
            num = float(val)
        except (TypeError, ValueError):
            return f"budget {bound_key} must be a positive number, got {val!r}"
        if not math.isfinite(num) or num <= 0:
            return f"budget {bound_key} must be a positive number, got {val!r}"
        bounds.append(bound_key)
    unlimited = bool(budget.get("unlimited"))
    if unlimited and bounds:
        return (
            f"unlimited: true contradicts the bound(s) {', '.join(bounds)} — "
            "pick one: bounds that gate, or an explicit unlimited"
        )
    if not unlimited and not bounds:
        return (
            "a goal needs a budget: set at least one of max_tokens / "
            "max_dollars / max_wallclock_s, or unlimited: true if no bound is "
            "genuinely intended"
        )
    return ""


def _hours(seconds: float) -> str:
    import math

    try:
        raw = float(seconds or 0)
    except (TypeError, ValueError):
        raw = 0.0
    if not math.isfinite(raw):
        return "0h"
    h = max(0.0, raw) / 3600
    return f"{round(h) if h >= 10 else round(h, 1):g}h"


def used_words(budget: Any, spent: dict[str, Any]) -> str:
    """Leap 08-a: what a goal has used against EACH bound it has, in the
    goal card's own words ("$5.00 of $5.00", "120,000 of 100,000 tokens",
    "2.1h of 2h"), joined with " and ". "" for an unlimited or unbounded
    budget. Pure; never raises."""
    import math

    if not isinstance(budget, dict) or budget.get("unlimited"):
        return ""
    parts: list[str] = []
    try:
        if budget.get("max_dollars") is not None:
            raw_d = budget["max_dollars"]
            if isinstance(raw_d, bool):
                return ""
            lim_d = float(raw_d)
            used_d = float(spent.get("dollars") or 0)
            if not (math.isfinite(lim_d) and math.isfinite(used_d)):
                return ""
            parts.append(f"${used_d:.2f} of ${lim_d:.2f}")
        if budget.get("max_tokens") is not None:
            raw_t = budget["max_tokens"]
            if isinstance(raw_t, bool):
                return ""
            lim_t = float(raw_t)
            used_t = float(spent.get("tokens") or 0)
            if not (math.isfinite(lim_t) and math.isfinite(used_t)):
                return ""
            parts.append(f"{int(used_t):,} of {int(lim_t):,} tokens")
        if budget.get("max_wallclock_s") is not None:
            raw_w = budget["max_wallclock_s"]
            if isinstance(raw_w, bool):
                return ""
            lim_w = float(raw_w)
            used_w = float(spent.get("wallclock_s") or 0)
            if not (math.isfinite(lim_w) and math.isfinite(used_w)):
                return ""
            parts.append(f"{_hours(used_w)} of {_hours(lim_w)}")
    except (TypeError, ValueError, OverflowError):
        return ""
    return " and ".join(parts)


def budget_reached_words(budget: Any, spent: dict[str, Any]) -> str:
    """Leap 08-a: the ONE sentence a goal that paused at its budget says, on
    its card, in its chat and on the bell: "Budget reached: $5.00 of $5.00.
    Add more?". Pure; never raises."""
    used = used_words(budget, spent)
    return f"Budget reached: {used}. Add more?" if used else "Budget reached. Add more?"


def budget_exceeded(budget: dict[str, Any], spent: dict[str, Any]) -> str:
    """The honest reason no further iteration may spawn, or ``""``.

    An ABSENT bound gates nothing (unlimited by explicit absence — write-time
    validation guaranteed the absence was chosen). ``>=`` on purpose: a bound
    is a ceiling, and spend AT the ceiling means the next iteration would
    exceed it. Non-finite/invalid persisted bounds fail closed (C13-B9).
    Wallclock is the ACCUMULATED across-iterations figure — the gate runs
    before spawn, so an iteration that starts under budget runs to completion
    even if it crosses mid-flight (stated, not hidden).
    """
    import math

    if not isinstance(budget, dict) or budget.get("unlimited"):
        return ""
    for bound_key, spent_key in BUDGET_BOUNDS:
        raw = budget.get(bound_key)
        if raw is None:
            continue
        if isinstance(raw, bool):
            return f"budget invalid: {bound_key} must be a finite positive number, got {raw!r}"
        try:
            bound = float(raw)
        except (TypeError, ValueError):
            return f"budget invalid: {bound_key} must be a finite positive number, got {raw!r}"
        if not math.isfinite(bound) or bound <= 0:
            return f"budget invalid: {bound_key} must be a finite positive number, got {raw!r}"
        try:
            used = float(spent.get(spent_key) or 0)
        except (TypeError, ValueError):
            return f"budget invalid: {spent_key} spent value is unreadable"
        if not math.isfinite(used) or used >= bound:
            return (
                f"budget exhausted: {spent_key} spent {used:g} has reached "
                f"{bound_key} {bound:g}"
            )
    return ""
