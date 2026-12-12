"""Goal DIGEST (G2, v1.209.0) — the trust engine's report: what each goal DID,
SPENT, and HELD over a window, composed by code from recorded truth only.

The honest-mock rule applies with full force here: this text is trust
infrastructure — the user reads it to decide whether standing autonomy keeps
its keys — so NO LINE of it is model-written. Every figure traces to a durable
record a model cannot edit:

* **iterations ran** — counted from ``goal.iteration_completed``
  :class:`~iron_jarvis.core.models.EventRecord` rows in the window. This
  source is chosen over a ``spent.iterations`` delta deliberately:
  ``spent_json`` is a single CUMULATIVE counter with no history, so a windowed
  delta would need a snapshot that does not exist (and rehydration adjustments
  would blur it) — whereas the engine publishes ``iteration_completed`` at
  EVERY ending (completed / failed / cancelled / crashed — the D6 handler
  guarantees even an escaping crash publishes) and the bus's persistence
  handler writes it durably. A row either exists in the window or it does not;
  nothing reconstructs it after the fact. Stated gap: an iteration whose
  daemon died mid-run gets no completion event (rehydrate reconciles state,
  not history) — the breaker/state-change lines carry that story instead.
* **spend** — summed from the goal's session ROWS in the window (``origin ==
  "goal:<id>"``) AND, leap 08-d (review 3), the row of every run each of them
  handed work to, at every depth (a team's members, an agent's helpers: origin
  None, found by ``agents/objective.tree_members``), each through
  ``eval.pricing.recorded_cost`` (the stored figure, else the tokens priced)
  by its own provider and model — the exact same recorded truth
  ``GoalEngine._settle_spend`` bills a try from, never the cumulative
  ``spent_json`` (cumulative ≠ windowed) and never a transcript. H-23
  (review 1): each of those sessions is priced by
  ``agents/objective.session_spend``, the rule the engine bills by: the
  LARGER of its row and its runs' own records (``AgentRun``, saved after
  every step), so a try the daemon died under, or a member a stop cut short,
  shows here what the goal's budget counts. A run counts
  in the window its goal run STARTED in (members follow their goal run). One
  difference from the goal's own books, older than 08-d: a REHEARSAL's runs
  are stamped for the goal too and are counted here (they did run), while a
  goal's budget counts only its tries. ``dollars``
  is the whole figure (what a goal BUDGET counts — the user's decision). The
  part a flat subscription covered (``pricing.is_list_price_equivalent``) is a
  LIST-PRICE VALUE, not money spent: it is also reported apart as
  ``list_price_dollars`` with ``list_price_equivalent: true``, and the
  server-composed ``words`` say so ("≈$0.42 at list price (Claude
  subscription)"); a metered goal's words stay "$1.50 spent".
* **results** — per window session, the ledger's created/changed files
  (``agents/outcome.session_result``: ToolInvocation + UndoJournal), then
  the files every run under it made (``agents/objective.member_files``,
  leap 08-d), and the session row's recorded summary — the same sources the
  engine's deterministic checkpoint is composed from.
* **asks held** — ``approval.requested`` events tagged to the goal's sessions,
  or to a run one of them handed work to (leap 08-d), whose
  ``approval.resolved`` decision in the window was ``timeout`` or
  ``deny``: the run paused on an ask-tier tool and the answer, while the user
  was away, was NO. A still-open ask is not listed (it is live, not history);
  an approved ask is not "held".
* **state changes** — ``goal.satisfied`` / ``goal.tripped`` events in the
  window, with the tripped reason verbatim.

A goal with NOTHING in the window is ABSENT — a digest that pads itself with
"no activity" rows buries the line that matters. Refused iterations
(``goal.iteration_refused``) are deliberately not a digest line: a refusal
spawned nothing and spent nothing, and the notifier alerts it live
(``comm/notifier.py``, this same release) — the digest reports what RAN.

Deterministic: given the same database and the same ``now``, two calls return
identical dicts (pure function of the records; ordering is pinned by
``created_at, id``). Pure SYNC and bounded (every window query carries a
LIMIT; the member walk reads only the runs under those bounded rows, at most
``objective._TREE_DEPTH`` depths, ``IN`` lists chunked) —
callers on the event loop hop (the route registers a sync ``def`` handler, so
FastAPI threadpools it; v1.153.1 rule).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger
from ..core.models import EventRecord, Session
from .store import GoalStore

log = get_logger("goals.digest")

# Window bounds: at least one hour, at most ~30 days — a digest is a report,
# not an archive dump.
_MIN_HOURS = 1
_MAX_HOURS = 24 * 30

# Query bounds (every select below carries one — the off-loop rule's sibling:
# a digest must stay cheap no matter how big the event log has grown).
_MAX_EVENTS = 5000
_MAX_SESSIONS = 1000
_MAX_RESULTS_PER_GOAL = 20
_MAX_ITEMS_PER_GOAL = 50
_SUMMARY_CLIP = 400

# Goal event names — plain strings mirroring goals/engine.py's constants
# (imported lazily nowhere: the digest must not drag the engine/orchestrator
# import chain in). tests/test_goal_digest_v1209.py pins these against the
# engine's constants so the two files cannot drift.
_ITERATION_COMPLETED = "goal.iteration_completed"
_SATISFIED = "goal.satisfied"
_TRIPPED = "goal.tripped"
_GOAL_EVENT_TYPES = (_ITERATION_COMPLETED, _SATISFIED, _TRIPPED)

_APPROVAL_REQUESTED = "approval.requested"
_APPROVAL_RESOLVED = "approval.resolved"
#: The decisions that mean "the ask was HELD while nobody was watching":
#: the runtime's answer-window timeout, or an explicit deny. "once"/
#: "conversation" grants are not held, and a still-open ask is live, not
#: history.
_HELD_DECISIONS = frozenset({"timeout", "deny"})

_GOAL_ORIGIN_PREFIX = "goal:"


def _decode(payload_json: str) -> dict[str, Any]:
    """Payload JSON → dict; garbage decodes to ``{}`` (a hand-edited or
    truncated row must not take the whole digest down)."""
    try:
        raw = json.loads(payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _iso(value: Any) -> str:
    try:
        return value.isoformat()
    except AttributeError:
        return str(value or "")


def _cost_row(run: Any) -> dict[str, Any]:
    """A member run's usage in the shape a goal run's is gathered in."""
    return {
        "input_tokens": int(getattr(run, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(run, "output_tokens", 0) or 0),
        "cost_usd": getattr(run, "cost_usd", 0.0),
        "provider": getattr(run, "provider", "") or "",
        "model": getattr(run, "model", "") or "",
    }


#: The words a subscription's list-price value is said in (v1.300.0 review).
LIST_PRICE_WORDS = "at list price (Claude subscription)"
#: Which plan covered it, per list-price-equivalent provider (IJ harness
#: phase 2 made ``codex-cli`` one: the user's ChatGPT plan). Spend that more
#: than one plan covered names neither.
_PLAN_WORDS = {"claude-cli": "Claude subscription", "codex-cli": "ChatGPT plan"}


def _list_price_words(plans: set[str] | None) -> str:
    named = {_PLAN_WORDS.get(p, "subscription") for p in (plans or {"claude-cli"})}
    return f"at list price ({named.pop() if len(named) == 1 else 'subscription'})"


def _spent_words(metered: float, listed: float, plans: set[str] | None = None) -> str:
    """``spent``'s line, composed here so the page adds nothing: metered money
    is "$1.50 spent"; a subscription's share is "≈$0.42 at list price (Claude
    subscription)" — a value of work the plan covered, never "spent" — naming
    the plan that covered it (``plans``: the providers of the listed spend);
    both together are joined with " · "."""
    parts: list[str] = []
    if metered > 0 or listed <= 0:
        parts.append(f"${metered:.2f} spent")
    if listed > 0:
        parts.append(f"≈${listed:.2f} {_list_price_words(plans)}")
    return " · ".join(parts)


def compose_digest(
    platform, hours: int = 24, *, now: datetime | None = None
) -> dict[str, Any]:
    """The window digest: ``{since, hours, goals: [...]}`` — see the module
    docstring for what each figure is derived from and why.

    Each goal entry: ``{id, name, ran, spent: {tokens, dollars, words,
    [list_price_equivalent, list_price_dollars]}, results:
    [{session_id, files, summary}], asks_held: [{approval_id, tool, decision,
    at}], state_changes: [{to, reason, at}]}``. Goals quiet in the window are
    absent; no goals with activity → ``{"since": ..., "hours": ..., "goals":
    []}`` — an empty report, honestly empty, never an invented row.

    ``now`` exists for tests (determinism is asserted by calling twice with
    the same instant); production callers omit it.
    """
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        hours = 24
    hours = max(_MIN_HOURS, min(_MAX_HOURS, hours))
    at = now or utcnow()
    since = at - timedelta(hours=hours)

    store = GoalStore(platform.engine)
    goals = store.list()  # loads never raise; [] on failure

    # ---- gather the window's records (bounded, ordered, one pass) ---------
    goal_events: list[tuple[str, str | None, dict[str, Any], Any]] = []
    approval_events: list[tuple[str, str | None, dict[str, Any], Any]] = []
    sessions: list[dict[str, Any]] = []
    try:
        with session_scope(platform.engine) as db:
            rows = db.exec(
                select(EventRecord)
                .where(
                    EventRecord.type.in_(_GOAL_EVENT_TYPES),  # type: ignore[attr-defined]
                    EventRecord.created_at >= since,  # type: ignore[operator]
                )
                .order_by(EventRecord.created_at.asc(), EventRecord.id.asc())  # type: ignore[attr-defined]
                .limit(_MAX_EVENTS)
            )
            for r in rows:
                goal_events.append(
                    (r.type, r.session_id, _decode(r.payload_json), r.created_at)
                )
            rows = db.exec(
                select(EventRecord)
                .where(
                    EventRecord.type.in_((_APPROVAL_REQUESTED, _APPROVAL_RESOLVED)),  # type: ignore[attr-defined]
                    EventRecord.created_at >= since,  # type: ignore[operator]
                )
                .order_by(EventRecord.created_at.asc(), EventRecord.id.asc())  # type: ignore[attr-defined]
                .limit(_MAX_EVENTS)
            )
            for r in rows:
                approval_events.append(
                    (r.type, r.session_id, _decode(r.payload_json), r.created_at)
                )
            rows = db.exec(
                select(Session)
                .where(
                    Session.origin.like(_GOAL_ORIGIN_PREFIX + "%"),  # type: ignore[union-attr]
                    Session.created_at >= since,  # type: ignore[operator]
                )
                .order_by(Session.created_at.asc(), Session.id.asc())  # type: ignore[attr-defined]
                .limit(_MAX_SESSIONS)
            )
            for s in rows:
                # Plain values, harvested INSIDE the scope — rows detach on exit.
                sessions.append(
                    {
                        "id": s.id,
                        "goal_id": (s.origin or "")[len(_GOAL_ORIGIN_PREFIX) :],
                        "input_tokens": int(s.input_tokens or 0),
                        "output_tokens": int(s.output_tokens or 0),
                        "cost_usd": getattr(s, "cost_usd", 0.0),
                        "provider": s.provider or "",
                        "model": s.model or "",
                        "summary": (s.summary or "")[:_SUMMARY_CLIP],
                        "workspace_path": s.workspace_path or "",
                    }
                )
        # Leap 08-d (review 3): the runs each goal run handed work to, at
        # every depth (a team's members, an agent's helpers), for every run
        # the window names: its own goal runs and the runs its goal events
        # name. One walk for all of them (``objective.tree_members``: a fixed
        # number of statements per depth). A fault here is a fault of the
        # window's records: the digest degrades the same way.
        from ..agents.objective import tree_members

        roots = [s["id"] for s in sessions] + [
            sid for _etype, sid, _payload, _created in goal_events if sid
        ]
        members_of = tree_members(platform.engine, roots)
    except Exception:  # noqa: BLE001 — a digest read must degrade, never raise
        log.exception("digest window queries failed")
        return {"since": since.isoformat(), "hours": hours, "goals": []}
    # H-23 review 1: each billed session's runs' own records, for the one
    # rule the goal's books read (``objective.session_spend``: the larger of
    # a session's row and its runs). A try the daemon died under, or a member
    # a stop cut short, holds less on its row than its runs spent. Unread,
    # the rows alone are priced (logged), as before H-23.
    from ..agents.objective import runs_by_session, session_spend

    try:
        runs_of = runs_by_session(
            platform.engine,
            [s["id"] for s in sessions] + [m.id for ms in members_of.values() for m in ms],
        )
    except Exception:  # noqa: BLE001 — the rows are still priced
        log.warning("digest: the run records were not read", exc_info=True)
        runs_of = {}

    # ---- group by goal ------------------------------------------------------
    events_by_goal: dict[str, list[tuple[str, dict[str, Any], Any]]] = {}
    for etype, _sid, payload, created in goal_events:
        gid = str(payload.get("goal_id") or "")
        if gid:
            events_by_goal.setdefault(gid, []).append((etype, payload, created))

    sessions_by_goal: dict[str, list[dict[str, Any]]] = {}
    session_goal: dict[str, str] = {}
    for s in sessions:
        if s["goal_id"]:
            sessions_by_goal.setdefault(s["goal_id"], []).append(s)
            session_goal[s["id"]] = s["goal_id"]
    # An iteration event names its session too — covers a session that started
    # BEFORE the window (its asks still belong to the goal).
    for _etype, sid, payload, _created in goal_events:
        gid = str(payload.get("goal_id") or "")
        if sid and gid:
            session_goal.setdefault(sid, gid)
    # Leap 08-d (review 3): a run a goal run handed work to asks as itself
    # (its own session id, origin None): its held asks are the goal's too.
    for root_id, members in members_of.items():
        gid = session_goal.get(root_id, "")
        if gid:
            for m in members:
                session_goal.setdefault(m.id, gid)

    # Approval join: requested rows keyed by approval_id, resolution wins by
    # the LAST resolved decision in the window (the runtime publishes exactly
    # one, but a replayed log must not double-list).
    requested: dict[str, tuple[str | None, dict[str, Any], Any]] = {}
    resolutions: dict[str, str] = {}
    for etype, sid, payload, created in approval_events:
        apr = str(payload.get("approval_id") or "")
        if not apr:
            continue
        if etype == _APPROVAL_REQUESTED:
            requested[apr] = (sid, payload, created)
        else:
            resolutions[apr] = str(payload.get("decision") or "")

    asks_by_goal: dict[str, list[dict[str, Any]]] = {}
    for apr, (sid, payload, created) in requested.items():
        gid = session_goal.get(sid or "")
        if not gid:
            continue  # not a goal session's ask
        decision = resolutions.get(apr, "")
        if decision not in _HELD_DECISIONS:
            continue  # granted, or still open — not held
        asks_by_goal.setdefault(gid, []).append(
            {
                "approval_id": apr,
                "tool": str(payload.get("tool") or ""),
                "decision": decision,
                "at": _iso(created),
            }
        )

    # ---- compose (per goal, deterministic order: the store's created_at
    # desc listing, then id — stable for two calls over the same records) ----
    from ..eval import pricing  # lazy — keeps table registration light

    out_goals: list[dict[str, Any]] = []
    for goal in goals:
        gid = goal.id
        evs = events_by_goal.get(gid, [])
        sess = sessions_by_goal.get(gid, [])
        asks = asks_by_goal.get(gid, [])[:_MAX_ITEMS_PER_GOAL]

        ran = sum(1 for etype, _p, _c in evs if etype == _ITERATION_COMPLETED)
        # Leap 08-d (review 3): every run of each goal run, its members' rows
        # beside its own, each priced by its own provider and model. H-23
        # review 1: each session by ``objective.session_spend``, the rule
        # ``GoalEngine._settle_spend`` bills a try by (the larger of its row
        # and its runs' own records), so Last 24h never shows less than the
        # goal's budget counts.
        billed: list[tuple[dict[str, Any], str]] = [(s, s["id"]) for s in sess]
        for s in sess:
            billed += [(_cost_row(m), m.id) for m in members_of.get(s["id"], [])]
        tokens = 0
        # v1.300.0: the recorded cost first, the table for old metered rows;
        # a subscription's share is a list-price VALUE, kept apart in words.
        metered = listed = 0.0
        plans: set[str] = set()
        for s, sid in billed:
            row_tokens, parts = session_spend(s, runs_of.get(sid, ()))
            tokens += row_tokens
            for usd, provider, model in parts:
                if pricing.is_list_price_equivalent(provider, model):
                    listed += usd
                    if usd > 0:
                        plans.add(str(provider or "").lower().strip())
                else:
                    metered += usd
        dollars = round(metered + listed, 6)
        spent: dict[str, Any] = {"tokens": tokens, "dollars": dollars}
        if listed > 0:
            spent["list_price_equivalent"] = True
            spent["list_price_dollars"] = round(listed, 6)
        spent["words"] = _spent_words(metered, listed, plans)

        results: list[dict[str, Any]] = []
        for s in sess[:_MAX_RESULTS_PER_GOAL]:
            files: list[str] = []
            try:
                from ..agents import outcome as _outcome

                res = _outcome.session_result(platform.engine, s["id"])
                files = [
                    str(f)
                    for f in (
                        list(res.get("files_created") or [])
                        + list(res.get("files_changed") or [])
                    )
                ]
            except Exception:  # noqa: BLE001 — a ledger hiccup shrinks the
                # report, never fails it (the outcome module's own contract)
                log.exception("digest file harvest failed for %s", s["id"])
            # Leap 08-d (review 3): the files its members made too, read the
            # way the goal's checkpoint reads them (``objective.member_files``).
            members = members_of.get(s["id"], [])
            if members:
                from ..agents.objective import member_files

                for path in member_files(platform.engine, s["workspace_path"], members):
                    if path not in files:
                        files.append(path)
            results.append(
                {"session_id": s["id"], "files": files, "summary": s["summary"]}
            )

        state_changes: list[dict[str, Any]] = []
        for etype, payload, created in evs:
            if etype not in (_SATISFIED, _TRIPPED):
                continue
            state_changes.append(
                {
                    "to": "satisfied" if etype == _SATISFIED else "tripped",
                    "reason": str(payload.get("reason") or ""),
                    "at": _iso(created),
                }
            )
        state_changes = state_changes[:_MAX_ITEMS_PER_GOAL]

        if not (ran or sess or asks or state_changes):
            continue  # quiet goal — absent, not padded
        out_goals.append(
            {
                "id": gid,
                "name": goal.name,
                "ran": ran,
                "spent": spent,
                "results": results,
                "asks_held": asks,
                "state_changes": state_changes,
            }
        )

    return {"since": since.isoformat(), "hours": hours, "goals": out_goals}
