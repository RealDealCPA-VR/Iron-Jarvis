"""Everything › Status — the system map, in ONE read (v1.334.0).

The Status tab used to be a second directory (a module grid, saved tasks,
recent sessions, a connections list) plus eight polls. It is now one picture:
every part of Iron Jarvis as a star, grouped like the Directory, each saying
whether it is SET UP, USED in the last 7 days, or IN USE right now. This
module computes that picture, plus the status line's own counts and the day's
heartbeat, so the page makes one slow poll instead of eight.

COST RULES (the user's 2026-10-11 ask: the app must not eat the PC). Every
number here is an in-memory read or one SQL aggregate over an indexed range.
Nothing spawns a process, touches the network, walks a folder or loads every
row of a table:
  * no ``/memory/overview`` (it globs note vaults) — a grouped count instead;
  * no ``/artifacts`` listing (it walks the artifact store) — a distinct count;
  * no ``/usage`` (it reads OpenCode's and Pi's own stores) — AgentRun sums;
  * no fleet ``sample_once``/``touch`` — the sampler's cached listing only;
  * providers come from ``d._visible_providers()``, the same call ``/health``
    makes every 5 s (its CLI probe is cached and rate-limited there).

Every star is computed in its own ``try``: a store that cannot be read shows
as "not set up" rather than failing the map, and the endpoint never raises.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import timedelta, timezone
from typing import Any

from sqlalchemy import case, func, or_
from sqlmodel import select

from ...core.db import session_scope
from ...core.ids import utcnow

#: The window "used" means.
USED_DAYS = 7
#: Heartbeat buckets (hours, the last one being the current hour).
HEARTBEAT_HOURS = 24

#: v1.356.0 (G77): the user's own server as the model menu names it — the
#: twin of the dashboard's ``lib/onboarding`` HEADING table
#: (``providerHeading``); every other provider reads through
#: ``providers.failure_words.plain_name``, the twin of ``providerDisplay``.
_MODEL_HEADINGS: dict[str, str] = {"custom": "Your model server"}

#: A browser name longer than this is cut (the add-on's text is its own).
_BROWSER_NAME_MAX = 40


def provider_heading(provider: str, manager: Any = None) -> str:
    """A provider as a list entry reads it ("Claude Code", "Your model
    server", a fleet node's own label) — never a raw id the tables know.
    An id no table knows reads as itself. Never raises."""
    p = " ".join(str(provider or "").split())
    if not p:
        return ""
    if p in _MODEL_HEADINGS:
        return _MODEL_HEADINGS[p]
    try:
        from ...providers.failure_words import heading, plain_name

        name = plain_name(p, manager) or p
    except Exception:  # noqa: BLE001 — wording only
        return p
    # An id no table knows (and a fleet node with no label) stays exactly
    # as it is — not ours to re-case; a known phrase starts the entry.
    return p if name == p else heading(name)


def answers_from(provider: str, manager: Any = None) -> str:
    """The Models star's second sentence: where answers come from, in the
    same words as the list ("Answers come from your model server.")."""
    p = " ".join(str(provider or "").split())
    if p == "auto":
        return "Auto picks a model for each message."
    if p in _MODEL_HEADINGS:
        # Mid-sentence, our own phrase loses its capital ("your model server").
        head = _MODEL_HEADINGS[p]
        name = head[:1].lower() + head[1:]
    else:
        # plain_name is already the mid-sentence form; a brand keeps its own
        # casing ("Claude Code", "xAI").
        try:
            from ...providers.failure_words import plain_name

            name = plain_name(p, manager) or p
        except Exception:  # noqa: BLE001 — wording only
            name = p
    return f"Answers come from {name}."


def paired_browser_name(d) -> str:
    """The name of the browser the add-on said it runs in ("Microsoft Edge"),
    from the transport's own status view (in memory: no socket round trip, no
    probe), or "" when it has not said (nothing connected, or an older
    add-on). Never raises."""
    try:
        runtime = getattr(d.platform, "browser", None)
        backend = getattr(runtime, "backend", None)
        if backend is None:
            return ""
        view = backend.status() or {}
        name = " ".join(str(view.get("browser_name") or "").split())
        return name[:_BROWSER_NAME_MAX]
    except Exception:  # noqa: BLE001 — wording only
        return ""


def browser_detail(connected: bool, paired: bool, name: str) -> str:
    """The Browser star's line, naming the paired browser when it is known."""
    if connected:
        return f"Your own {name}, connected." if name else "Your own browser, connected."
    if paired:
        return "Paired — your browser is not connected right now."
    return "Not paired with a browser yet."


#: The constellations, in the Directory's words.
AREAS: list[tuple[str, str]] = [
    ("work", "Work"),
    ("automations", "Automations"),
    ("system", "System"),
    ("knowledge", "Knowledge"),
    ("setup", "Setup"),
]


def _node(
    key: str,
    page: str,
    *,
    setup: int = 0,
    used: int = 0,
    live: int = 0,
    unit: str = "",
    detail: str = "",
    attention: str | None = None,
) -> dict[str, Any]:
    """One star. v1.507.0 (north-star plan 8.2): ``page`` is the id of its
    row in THE page table (``daemon/pages.py``), and the star's name and
    link are that row's — the map never words a page itself, so it cannot
    call ``/sessions`` "Sessions" while the sidebar says "Agent runs". An id
    that is no row raises (a typo is found by the map's tests, never shown)."""
    from ..pages import BY_ID

    row = BY_ID[page]
    return {
        "key": key,
        "label": row.name,
        "href": row.href,
        "setup": max(0, int(setup)),
        "used": max(0, int(used)),
        "live": max(0, int(live)),
        "unit": unit,
        "detail": detail,
        "attention": attention,
    }


def _count(db, stmt) -> int:
    return int(db.scalar(stmt) or 0)


def _sum_case(cond) -> Any:
    return func.coalesce(func.sum(case((cond, 1), else_=0)), 0)


def _session_summary(db, since) -> dict[str, int]:
    """DC-P1-3: compute all Session star/status metrics in ONE aggregate query
    instead of 10 separate COUNT(*) scans."""
    from ...core.models import Session, SessionStatus

    live_cond = Session.status.in_([SessionStatus.ACTIVE, SessionStatus.QUEUED])  # type: ignore[attr-defined]
    recent_cond = Session.created_at >= since
    done_cond = Session.status.in_(  # type: ignore[attr-defined]
        [SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED]
    )
    row = db.exec(
        select(
            func.count(),
            _sum_case(live_cond),
            _sum_case(live_cond & Session.project_id.is_not(None)),  # type: ignore[union-attr]
            _sum_case(live_cond & (Session.origin == "job:mission")),
            _sum_case(live_cond & Session.origin.like("schedule:%")),  # type: ignore[union-attr]
            _sum_case(
                live_cond
                & (Session.origin.like("goal:%") | (Session.origin == "autonomy"))  # type: ignore[union-attr]
            ),
            _sum_case(recent_cond),
            _sum_case(recent_cond & (Session.status == SessionStatus.COMPLETED)),
            _sum_case(recent_cond & done_cond),
            _sum_case(recent_cond & (Session.origin == "job:mission")),
        ).select_from(Session)
    ).one()
    return {
        "total": int(row[0] or 0),
        "live": int(row[1] or 0),
        "live_project": int(row[2] or 0),
        "live_mission": int(row[3] or 0),
        "live_schedule": int(row[4] or 0),
        "live_goal": int(row[5] or 0),
        "runs_7d": int(row[6] or 0),
        "runs_ok_7d": int(row[7] or 0),
        "runs_done_7d": int(row[8] or 0),
        "missions_7d": int(row[9] or 0),
    }


def _event_summary(db, since_7d, since_24h) -> dict[str, int]:
    """DC-P1-3: compute all EventRecord counts in ONE aggregate query over the
    7-day indexed range instead of 5 separate COUNT(*) scans."""
    from ...core.models import EventRecord

    row = db.exec(
        select(
            func.count(),
            _sum_case(EventRecord.type == "reflex.fired"),
            _sum_case(EventRecord.type == "webhook.received"),
            _sum_case(EventRecord.type == "comm.received"),
            _sum_case(
                (EventRecord.created_at >= since_24h)
                & EventRecord.type.in_(("provider.failed", "provider.failover"))  # type: ignore[attr-defined]
            ),
        )
        .select_from(EventRecord)
        .where(EventRecord.created_at >= since_7d)
    ).one()
    return {
        "all_7d": int(row[0] or 0),
        "reflex_fired_7d": int(row[1] or 0),
        "webhook_received_7d": int(row[2] or 0),
        "comm_received_7d": int(row[3] or 0),
        "provider_failures_24h": int(row[4] or 0),
    }


def _proposal_summary(db, since) -> dict[str, int]:
    """DC-P1-3: compute all ProposalRecord counts in ONE aggregate query."""
    from ...motivation.models import ProposalRecord

    row = db.exec(
        select(
            _sum_case(ProposalRecord.status == "pending"),
            _sum_case(ProposalRecord.created_at >= since),
            _sum_case(
                (ProposalRecord.created_at >= since)
                & or_(ProposalRecord.source == "sentinel", ProposalRecord.kind == "new_files")
            ),
        ).select_from(ProposalRecord)
    ).one()
    return {
        "pending": int(row[0] or 0),
        "used_7d": int(row[1] or 0),
        "sentinel_used_7d": int(row[2] or 0),
    }


def _artifact_summary(db, since) -> dict[str, int]:
    """DC-P1-3: compute ArtifactRecord distinct-name totals (all & media, total
    & 7d) in ONE aggregate query instead of 4 separate scans."""
    from ...artifacts.models import ArtifactRecord
    from ...creative.service import _MEDIA_KINDS

    media_cond = ArtifactRecord.kind.in_(sorted(_MEDIA_KINDS))  # type: ignore[attr-defined]
    recent_cond = ArtifactRecord.created_at >= since
    row = db.exec(
        select(
            func.count(func.distinct(ArtifactRecord.name)),
            func.count(func.distinct(case((recent_cond, ArtifactRecord.name)))),
            func.count(func.distinct(case((media_cond, ArtifactRecord.name)))),
            func.count(func.distinct(case((media_cond & recent_cond, ArtifactRecord.name)))),
        ).select_from(ArtifactRecord)
    ).one()
    return {
        "all_total": int(row[0] or 0),
        "all_used": int(row[1] or 0),
        "creative_total": int(row[2] or 0),
        "creative_used": int(row[3] or 0),
    }


def _agentrun_summary(db, since) -> dict[str, int]:
    """DC-P1-3: compute 7-day AgentRun usage & non-mock call counts in ONE query."""
    from ...core.models import AgentRun

    row = db.exec(
        select(
            func.count(),
            func.coalesce(func.sum(AgentRun.input_tokens), 0),
            func.coalesce(func.sum(AgentRun.output_tokens), 0),
            _sum_case(AgentRun.provider != "mock"),
        )
        .select_from(AgentRun)
        .where(AgentRun.created_at >= since)
    ).one()
    return {
        "calls_7d": int(row[0] or 0),
        "tin_7d": int(row[1] or 0),
        "tout_7d": int(row[2] or 0),
        "non_mock_7d": int(row[3] or 0),
    }


def _tool_summary(db, since) -> dict[str, int]:
    """DC-P1-3: compute 7-day mcp__* and browser_* tool counts in ONE query."""
    from ...core.models import ToolInvocation

    row = db.exec(
        select(
            _sum_case(ToolInvocation.tool.like("mcp\\_\\_%", escape="\\")),  # type: ignore[attr-defined]
            _sum_case(ToolInvocation.tool.like("browser\\_%", escape="\\")),  # type: ignore[attr-defined]
        )
        .select_from(ToolInvocation)
        .where(ToolInvocation.created_at >= since)
    ).one()
    return {
        "mcp_7d": int(row[0] or 0),
        "browser_7d": int(row[1] or 0),
    }


def _build_replies(d) -> int:
    """Running Build coding-session replies (the durable turn registry, in
    memory; ``routes/ui.build_replies_running``). Never raises."""
    from .ui import build_replies_running

    return build_replies_running(d)


def _active_session_count(db, *where) -> int:
    from ...core.models import Session, SessionStatus

    stmt = select(func.count()).select_from(Session).where(
        Session.status.in_([SessionStatus.ACTIVE, SessionStatus.QUEUED])  # type: ignore[attr-defined]
    )
    for w in where:
        stmt = stmt.where(w)
    return _count(db, stmt)


def _event_count(db, types: tuple[str, ...], since) -> int:
    from ...core.models import EventRecord

    return _count(
        db,
        select(func.count())
        .select_from(EventRecord)
        .where(EventRecord.created_at >= since)
        .where(EventRecord.type.in_(types)),  # type: ignore[attr-defined]
    )


# --------------------------------------------------------------------- stars


def _work(d, db, since, *, sess_agg: dict[str, int] | None = None, art_agg: dict[str, int] | None = None) -> list[dict[str, Any]]:
    from ...core.models import ChatThreadRecord, LiveDocRecord, Project, SavedPromptRecord, Session

    out: list[dict[str, Any]] = []

    def star(fn: Callable[[], dict[str, Any]], fallback: dict[str, Any]) -> None:
        try:
            out.append(fn())
        except Exception:  # noqa: BLE001 — an unreadable store is "not set up"
            out.append(fallback)

    def projects() -> dict[str, Any]:
        total = _count(db, select(func.count()).select_from(Project).where(Project.status == "active"))
        touched = set(
            db.exec(
                select(Session.project_id).where(Session.created_at >= since).where(Session.project_id.is_not(None))  # type: ignore[union-attr]
            )
        ) | set(
            db.exec(
                select(ChatThreadRecord.project_id)
                .where(ChatThreadRecord.updated_at >= since)
                .where(ChatThreadRecord.project_id.is_not(None))  # type: ignore[union-attr]
            )
        )
        live = (
            sess_agg["live_project"]
            if sess_agg is not None
            else _active_session_count(db, Session.project_id.is_not(None))  # type: ignore[union-attr]
        )
        return _node(
            "projects", "page_projects", setup=total, used=len(touched), live=live, unit="project",
            detail="Folders Jarvis works in, each with its own chats, tasks and team.",
        )

    def chats() -> dict[str, Any]:
        from ...core.turns import CHAT_INFLIGHT

        from ...core.models import chat_surface_only

        # v1.367.0: Build sessions are not chats.
        chats_only = chat_surface_only(ChatThreadRecord.surface)
        row = db.exec(
            select(
                func.count(),
                _sum_case(ChatThreadRecord.updated_at >= since),
            )
            .select_from(ChatThreadRecord)
            .where(ChatThreadRecord.archived_at.is_(None))  # type: ignore[union-attr]
            .where(chats_only)
        ).one()
        total, used = int(row[0] or 0), int(row[1] or 0)
        # Harness gaps (fix 1): CHAT_INFLIGHT counts every daemon-owned reply,
        # a Build coding session's too — and Build sessions are not chats
        # (v1.367.0), so theirs are taken back out and lit on the Build star.
        live = max(0, CHAT_INFLIGHT.count() - _build_replies(d))
        return _node(
            "chats", "page_chat", setup=total, used=used, live=live, unit="chat",
            detail="Your conversations with Jarvis.",
        )

    def agents() -> dict[str, Any]:
        from ...core.models import AgentType

        custom = 0
        try:
            custom = len(d.platform.agents_registry.list())
        except Exception:  # noqa: BLE001
            pass
        if sess_agg is not None:
            used = sess_agg["missions_7d"]
            live = sess_agg["live_mission"]
        else:
            used = _count(
                db,
                select(func.count()).select_from(Session).where(Session.created_at >= since).where(Session.origin == "job:mission"),
            )
            live = _active_session_count(db, Session.origin == "job:mission")
        return _node(
            "agents", "page_agents", setup=len(list(AgentType)) + custom, used=used, live=live, unit="agent",
            detail="Your team. Give Jarvis one objective and the team works it.",
        )

    def panes() -> dict[str, Any]:
        rows = list(d.platform.terminals.list())
        alive = [r for r in rows if r.get("alive") is not False]
        busy = sum(1 for r in alive if r.get("state") in ("working", "blocked"))
        # Harness gaps (fix 1): a coding session whose reply runs is Build in
        # use too (it is not a terminal, so it adds to "in use", never to the
        # open terminals).
        replies = _build_replies(d)
        detail = f"{len(alive)} open terminal{'s' if len(alive) != 1 else ''}; a terminal counts as in use while its program works."
        if replies:
            detail += f" {replies} coding session{'s are' if replies != 1 else ' is'} answering now."
        return _node(
            "build", "page_build", setup=len(alive), used=busy + replies, live=busy + replies, unit="terminal",
            detail=detail,
        )

    def documents() -> dict[str, Any]:
        row = db.exec(
            select(func.count(), _sum_case(LiveDocRecord.updated_at >= since)).select_from(LiveDocRecord)
        ).one()
        return _node(
            "documents", "page_documents", setup=int(row[0] or 0), used=int(row[1] or 0), unit="live document",
            detail="Documents Jarvis keeps up to date for you.",
        )

    def templates() -> dict[str, Any]:
        total = _count(db, select(func.count()).select_from(SavedPromptRecord))
        return _node(
            "templates", "page_templates", setup=total, unit="template",
            detail="Saved tasks you can start again in one press.",
        )

    def creative() -> dict[str, Any]:
        if art_agg is not None:
            setup_n, used_n = art_agg["creative_total"], art_agg["creative_used"]
        else:
            from ...artifacts.models import ArtifactRecord
            from ...creative.service import _MEDIA_KINDS

            base = select(func.count(func.distinct(ArtifactRecord.name))).where(
                ArtifactRecord.kind.in_(sorted(_MEDIA_KINDS))  # type: ignore[attr-defined]
            )
            setup_n = _count(db, base)
            used_n = _count(db, base.where(ArtifactRecord.created_at >= since))
        return _node(
            "creative", "page_creative", setup=setup_n,
            used=used_n, unit="piece",
            detail="Images, video and audio made here.",
        )

    for fn, key, page in (
        (projects, "projects", "page_projects"),
        (chats, "chats", "page_chat"),
        (agents, "agents", "page_agents"),
        (panes, "build", "page_build"),
        (documents, "documents", "page_documents"),
        (creative, "creative", "page_creative"),
        (templates, "templates", "page_templates"),
    ):
        star(fn, _node(key, page))
    return out


def schedules_attention(failed: int, short: int) -> str | None:
    """The Schedules star's amber words (v1.351.0, G02): "1 schedule failed
    on its last run", "2 schedules finished but need a look", or both joined.
    None when every enabled schedule's last run was fine. Pure."""
    parts: list[str] = []
    if failed > 0:
        parts.append(
            "1 schedule failed on its last run"
            if failed == 1
            else f"{failed} schedules failed on their last run"
        )
    if short > 0:
        parts.append(
            "1 schedule finished but needs a look"
            if short == 1
            else f"{short} schedules finished but need a look"
        )
    return " · ".join(parts) or None


def _automations(
    d,
    db,
    since,
    *,
    sess_agg: dict[str, int] | None = None,
    ev_agg: dict[str, int] | None = None,
    prop_agg: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    from ...core.models import Session

    out: list[dict[str, Any]] = []

    def star(fn: Callable[[], dict[str, Any]], key: str, page: str) -> None:
        try:
            out.append(fn())
        except Exception:  # noqa: BLE001
            out.append(_node(key, page))

    def schedules() -> dict[str, Any]:
        from ...scheduling.models import ScheduledTaskRecord as S

        from ...scheduling.run_outcome import FAILED_STATUSES, NEEDS_A_LOOK_STATUSES

        row = db.exec(
            select(
                _sum_case(S.enabled == True),  # noqa: E712
                _sum_case(S.last_run >= since),  # type: ignore[operator]
                _sum_case((S.enabled == True) & S.last_status.in_(FAILED_STATUSES)),  # noqa: E712  # type: ignore[attr-defined]
                _sum_case((S.enabled == True) & S.last_status.in_(NEEDS_A_LOOK_STATUSES)),  # noqa: E712  # type: ignore[attr-defined]
            ).select_from(S)
        ).one()
        enabled, used, failing, short = (
            int(row[0] or 0),
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
        )
        live = (
            sess_agg["live_schedule"]
            if sess_agg is not None
            else _active_session_count(db, Session.origin.like("schedule:%"))  # type: ignore[union-attr]
        )
        return _node(
            "schedules", "page_schedules", setup=enabled, used=used, live=live, unit="schedule",
            detail="Work handed to an agent on a clock.",
            attention=schedules_attention(failing, short),
        )

    def workflows() -> dict[str, Any]:
        from ...workflows.models import LIVE_RUN_STATUSES, WorkflowRecord, WorkflowRunRecord, real_runs

        total = _count(db, select(func.count()).select_from(WorkflowRecord))
        # Leap 06-b review: a rehearsal's run is no use of a workflow.
        row = db.exec(
            select(
                _sum_case(WorkflowRunRecord.started_at >= since),
                _sum_case(WorkflowRunRecord.status.in_(list(LIVE_RUN_STATUSES))),  # type: ignore[attr-defined]
            )
            .select_from(WorkflowRunRecord)
            .where(real_runs())
        ).one()
        used, live = int(row[0] or 0), int(row[1] or 0)
        return _node(
            "workflows", "page_workflows", setup=total, used=used, live=live, unit="workflow",
            detail="Multi-step work wired from agents.",
        )

    def reflexes() -> dict[str, Any]:
        from ...reflex.models import ReflexRule

        enabled = _count(db, select(func.count()).select_from(ReflexRule).where(ReflexRule.enabled == True))  # noqa: E712
        used = (
            ev_agg["reflex_fired_7d"]
            if ev_agg is not None
            else _event_count(db, ("reflex.fired",), since)
        )
        return _node(
            "reflexes", "page_rules", setup=enabled, used=used,
            unit="rule", detail="Something happens, Jarvis acts — on its own.",
        )

    def sentinels() -> dict[str, Any]:
        from ...motivation.models import ProposalRecord
        from ...sentinels.models import SentinelRecord

        on = bool(getattr(d.platform.config, "sentinels_enabled", True))
        if on:
            srow = db.exec(
                select(
                    func.count(),
                    _sum_case(
                        SentinelRecord.last_error.is_not(None)  # type: ignore[union-attr]
                        & (SentinelRecord.last_error != "")
                    ),
                )
                .select_from(SentinelRecord)
                .where(SentinelRecord.enabled == True)  # noqa: E712
            ).one()
            enabled, erroring = int(srow[0] or 0), int(srow[1] or 0)
        else:
            enabled, erroring = 0, 0
        used = (
            prop_agg["sentinel_used_7d"]
            if prop_agg is not None
            else _count(
                db,
                select(func.count())
                .select_from(ProposalRecord)
                # Next leaps 03-a: a watcher's suggestion is a "notice" of kind
                # new_files now; an older row keeps its "sentinel" source.
                .where(or_(ProposalRecord.source == "sentinel", ProposalRecord.kind == "new_files"))
                .where(ProposalRecord.created_at >= since),
            )
        )
        return _node(
            "sentinels", "page_watchers", setup=enabled, used=used, unit="watcher",
            detail="Always-on watchers that suggest, never act.",
            attention=f"{erroring} watcher{'s' if erroring != 1 else ''} cannot check" if erroring else None,
        )

    def goals() -> dict[str, Any]:
        from ...goals.models import GoalContractRecord as G
        from ...motivation.models import GoalRecord

        grow = db.exec(
            select(
                _sum_case(G.state == "active"),
                _sum_case(G.last_run_at >= since),  # type: ignore[operator]
                _sum_case(G.state.in_(["tripped", "failed"])),  # type: ignore[attr-defined]
            ).select_from(G)
        ).one()
        mrow = db.exec(
            select(
                _sum_case(GoalRecord.status == "active"),
                _sum_case(GoalRecord.last_acted_at >= since),  # type: ignore[operator]
            ).select_from(GoalRecord)
        ).one()
        active = int(grow[0] or 0) + int(mrow[0] or 0)
        used = int(grow[1] or 0) + int(mrow[1] or 0)
        tripped = int(grow[2] or 0)
        live = (
            sess_agg["live_goal"]
            if sess_agg is not None
            else (
                _active_session_count(db, Session.origin.like("goal:%"))  # type: ignore[union-attr]
                + _active_session_count(db, Session.origin == "autonomy")
            )
        )
        return _node(
            "goals", "page_autonomy", setup=active, used=used, live=live, unit="active goal",
            detail="What Jarvis wants to do on its own, and the switch that stops it.",
            attention=f"{tripped} goal{'s' if tripped != 1 else ''} stopped by its safety breaker" if tripped else None,
        )

    def webhooks() -> dict[str, Any]:
        from ...webhooks.models import WebhookRecord

        enabled = _count(db, select(func.count()).select_from(WebhookRecord).where(WebhookRecord.enabled == True))  # noqa: E712
        used = (
            ev_agg["webhook_received_7d"]
            if ev_agg is not None
            else _event_count(db, ("webhook.received",), since)
        )
        return _node(
            "webhooks", "page_webhooks", setup=enabled, used=used,
            unit="webhook", detail="Other apps knocking on Jarvis's door, and Jarvis knocking on theirs.",
        )

    for fn, key, page in (
        (schedules, "schedules", "page_schedules"),
        (workflows, "workflows", "page_workflows"),
        (goals, "goals", "page_autonomy"),
        (reflexes, "reflexes", "page_rules"),
        (sentinels, "sentinels", "page_watchers"),
        (webhooks, "webhooks", "page_webhooks"),
    ):
        star(fn, key, page)
    return out


def _knowledge(d, db, since, *, art_agg: dict[str, int] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def star(fn: Callable[[], dict[str, Any]], key: str, page: str) -> None:
        try:
            out.append(fn())
        except Exception:  # noqa: BLE001
            out.append(_node(key, page))

    def memory() -> dict[str, Any]:
        from ...memory.models import MemoryRecord

        row = db.exec(
            select(func.count(), _sum_case(MemoryRecord.created_at >= since)).select_from(MemoryRecord)
        ).one()
        return _node(
            "memory", "page_memory", setup=int(row[0] or 0), used=int(row[1] or 0), unit="memory",
            detail="Working notes, lessons learned and long-term facts. Used = new this week.",
        )

    def skills() -> dict[str, Any]:
        from ...skills.learning_models import SkillStatRecord as K

        total = len(d.platform.skills.list())
        used = _count(
            db,
            select(func.count()).select_from(K).where((K.last_used_at >= since) | (K.last_injected_at >= since)),  # type: ignore[operator]
        )
        return _node(
            "skills", "page_skills", setup=total, used=used, unit="skill",
            detail="Know-how your agents call on.",
        )

    def artifacts() -> dict[str, Any]:
        from ...artifacts.models import ArtifactRecord
        from ...codelab.models import CodeArtifactRecord

        if art_agg is not None:
            total, used = art_agg["all_total"], art_agg["all_used"]
        else:
            total = _count(db, select(func.count(func.distinct(ArtifactRecord.name))))
            used = _count(
                db, select(func.count(func.distinct(ArtifactRecord.name))).where(ArtifactRecord.created_at >= since)
            )
        crow = db.exec(
            select(func.count(), _sum_case(CodeArtifactRecord.last_run_at >= since)).select_from(CodeArtifactRecord)  # type: ignore[operator]
        ).one()
        total += int(crow[0] or 0)
        used += int(crow[1] or 0)
        return _node(
            "artifacts", "page_what_agents_made", setup=total, used=used, unit="item",
            detail="Files and code your agents made.",
        )

    def you() -> dict[str, Any]:
        from ...profile.store import ProfileStore

        prof = ProfileStore(d.platform.engine).get()
        filled = any(str(getattr(prof, f, "") or "").strip() for f in ("about", "tone", "writing_style"))
        on = bool(getattr(prof, "enabled", True))
        updated = getattr(prof, "updated_at", None)
        # SQLite hands back a NAIVE datetime (stored as UTC); `since` is aware.
        if updated is not None and updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        used = 1 if updated is not None and updated >= since and filled else 0
        return _node(
            "you", "page_you", setup=1 if (filled and on) else 0, used=used,
            detail="Who you are and how you like answers — applied to every model.",
        )

    def improvements() -> dict[str, Any]:
        # v1.507.0 (north-star plan 8.2): the page every suggestion waits on.
        # No count here: the waiting suggestions live in eleven stores, and
        # the map reads one aggregate per number (the cost rules above).
        return _node(
            "improvements", "page_improvements", setup=1,
            detail="Suggestions Iron Jarvis is waiting on you to keep or decline.",
        )

    def clients() -> dict[str, Any]:
        # v1.507.0 (north-star plan 8.2): the people and businesses the
        # owner works for, and the names that wait for an answer.
        from ...workmap.models import CLIENT_CONFIRMED, CLIENT_PROPOSED, WorkClient

        row = db.exec(
            select(
                _sum_case(WorkClient.status == CLIENT_CONFIRMED),
                _sum_case(WorkClient.status == CLIENT_PROPOSED),
            ).select_from(WorkClient)
        ).one()
        confirmed, waiting = int(row[0] or 0), int(row[1] or 0)
        detail = "The people and businesses you do work for, each kept to their own folders."
        if waiting:
            detail += f" {waiting} name{'s wait' if waiting != 1 else ' waits'} for your answer."
        return _node("clients", "page_clients", setup=confirmed, unit="client", detail=detail)

    for fn, key, page in (
        (memory, "memory", "page_memory"),
        (skills, "skills", "page_skills"),
        (artifacts, "artifacts", "page_what_agents_made"),
        (you, "you", "page_you"),
        (improvements, "improvements", "page_improvements"),
        (clients, "clients", "page_clients"),
    ):
        star(fn, key, page)
    return out


def _system(
    d,
    db,
    since,
    *,
    sess_agg: dict[str, int] | None = None,
    ev_agg: dict[str, int] | None = None,
    prop_agg: dict[str, int] | None = None,
    run_agg: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from ...core.models import AgentRun, EventRecord, Session, SessionStatus

    out: list[dict[str, Any]] = []
    vitals: dict[str, Any] = {}

    def star(fn: Callable[[], dict[str, Any]], key: str, page: str) -> None:
        try:
            out.append(fn())
        except Exception:  # noqa: BLE001
            out.append(_node(key, page))

    def sessions() -> dict[str, Any]:
        if sess_agg is not None:
            runs = sess_agg["runs_7d"]
            ok = sess_agg["runs_ok_7d"]
            done = sess_agg["runs_done_7d"]
            total_s = sess_agg["total"]
            live_s = sess_agg["live"]
        else:
            runs = _count(db, select(func.count()).select_from(Session).where(Session.created_at >= since))
            ok = _count(
                db,
                select(func.count())
                .select_from(Session)
                .where(Session.created_at >= since)
                .where(Session.status == SessionStatus.COMPLETED),
            )
            done = _count(
                db,
                select(func.count())
                .select_from(Session)
                .where(Session.created_at >= since)
                .where(
                    Session.status.in_(  # type: ignore[attr-defined]
                        [SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED]
                    )
                ),
            )
            total_s = _count(db, select(func.count()).select_from(Session))
            live_s = _active_session_count(db)
        failed = done - ok
        vitals["runs_7d"] = runs
        vitals["runs_ok_7d"] = ok
        # The share that went well is of FINISHED runs: one still going is
        # neither a success nor a failure yet.
        vitals["runs_done_7d"] = done
        return _node(
            "sessions", "page_agent_runs", setup=total_s,
            used=runs, live=live_s, unit="run",
            detail=f"Every agent run. This week: {runs} started, {ok} finished cleanly"
            + (f", {failed} did not." if failed > 0 else "."),
        )

    def activity() -> dict[str, Any]:
        events = (
            ev_agg["all_7d"]
            if ev_agg is not None
            else _count(db, select(func.count()).select_from(EventRecord).where(EventRecord.created_at >= since))
        )
        return _node(
            "activity", "page_activity", setup=1, used=events,
            detail="Every action, tool and decision, replayable.",
        )

    def usage() -> dict[str, Any]:
        if run_agg is not None:
            calls, tin, tout = run_agg["calls_7d"], run_agg["tin_7d"], run_agg["tout_7d"]
        else:
            row = db.exec(
                select(
                    func.count(),
                    func.coalesce(func.sum(AgentRun.input_tokens), 0),
                    func.coalesce(func.sum(AgentRun.output_tokens), 0),
                ).where(AgentRun.created_at >= since)
            ).one()
            calls, tin, tout = int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)
        tokens = tin + tout
        return _node(
            "usage", "page_usage", setup=1, used=calls,
            detail=f"{tokens:,} tokens across {calls} model run{'s' if calls != 1 else ''} this week.",
        )

    def fleet() -> dict[str, Any]:
        listing = list(d.fleet_sampler.listing())
        online = 0
        busy = 0
        for snap, _checked in listing:
            if getattr(snap, "status", "") == "online":
                online += 1
                metrics = getattr(snap, "metrics", None)
                if metrics is not None and (getattr(metrics, "requests_running", 0) or 0) > 0:
                    busy += 1
        return _node(
            "fleet", "page_model_servers", setup=len(listing), used=online, live=busy, unit="server",
            detail=f"{online} of {len(listing)} model server{'s' if len(listing) != 1 else ''} reachable.",
        )

    def self_dev() -> dict[str, Any]:
        from ...motivation.models import ProposalRecord

        if prop_agg is not None:
            pending, used = prop_agg["pending"], prop_agg["used_7d"]
        else:
            pending = _count(
                db, select(func.count()).select_from(ProposalRecord).where(ProposalRecord.status == "pending")
            )
            used = _count(
                db, select(func.count()).select_from(ProposalRecord).where(ProposalRecord.created_at >= since)
            )
        return _node(
            "self-dev", "page_self_development", setup=1,
            used=used,
            detail=f"{pending} suggestion{'s' if pending != 1 else ''} waiting for your review." if pending else
            "Ideas Jarvis has for improving itself — every change review-gated.",
        )

    for fn, key, page in (
        (sessions, "sessions", "page_agent_runs"),
        (activity, "activity", "page_activity"),
        (usage, "usage", "page_usage"),
        (fleet, "fleet", "page_model_servers"),
        (self_dev, "self-dev", "page_self_development"),
    ):
        star(fn, key, page)
    return out, vitals


def _setup(
    d,
    db,
    since,
    failing_packs: list[dict[str, str]],
    *,
    sess_agg: dict[str, int] | None = None,
    ev_agg: dict[str, int] | None = None,
    run_agg: dict[str, int] | None = None,
    tool_agg: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    from ...core.models import ToolInvocation

    out: list[dict[str, Any]] = []

    def star(fn: Callable[[], dict[str, Any]], key: str, page: str) -> None:
        try:
            out.append(fn())
        except Exception:  # noqa: BLE001
            out.append(_node(key, page))

    def models() -> dict[str, Any]:
        from ...core.models import AgentRun

        rows = [r for r in d._visible_providers() if r.get("class") != "mock"]
        ready = [r for r in rows if r.get("available")]
        cfg = d.platform.config
        default = str(getattr(cfg, "default_provider", "") or "")
        calls = (
            run_agg["non_mock_7d"]
            if run_agg is not None
            else _count(
                db,
                select(func.count()).select_from(AgentRun).where(AgentRun.created_at >= since).where(AgentRun.provider != "mock"),
            )
        )
        live = sess_agg["live"] if sess_agg is not None else _active_session_count(db)  # a run in flight is a model in use
        # v1.356.0 (G77): providers in the model menu's words ("Claude
        # Code", "Your model server"), never a raw id like "custom".
        manager = getattr(d.platform, "providers", None)
        names = ", ".join(provider_heading(str(r.get("provider") or ""), manager) for r in ready[:4]) or "none yet"
        demo = default in ("", "mock")
        return _node(
            "models", "page_connections", setup=len(ready), used=calls, live=1 if live > 0 and not demo else 0,
            unit="model",
            detail=(f"Ready: {names}. " + ("No model chosen for answers yet — replies are a demo." if demo else
                    answers_from(default, manager))),
        )

    def tools() -> dict[str, Any]:
        from ...mcp.tools import load_status, pack_enabled

        packs = [s for s in (getattr(d.platform.config, "mcp_servers", None) or []) if isinstance(s, dict)]
        # v1.356.0 integrate (G78): a pack the user switched off is not "not
        # running" - it is counted apart, so "N of M running" stays honest.
        off = sum(1 for s in packs if not pack_enabled(s))
        on = len(packs) - off
        ready = 0
        for s in packs:
            st = load_status(str(s.get("name") or "")) or {}
            # v1.342.0: the load record writes "ok" (was "ready").
            if st.get("state") == "ok":
                ready += 1
        custom = 0
        try:
            custom = len(d.platform.tools_registry.list())
        except Exception:  # noqa: BLE001
            pass
        used = (
            tool_agg["mcp_7d"]
            if tool_agg is not None
            else _count(
                db,
                select(func.count())
                .select_from(ToolInvocation)
                .where(ToolInvocation.created_at >= since)
                .where(ToolInvocation.tool.like("mcp\\_\\_%", escape="\\")),  # type: ignore[attr-defined]
            )
        )
        names = ", ".join(p["name"] for p in failing_packs)
        return _node(
            "tools", "page_tools", setup=len(packs) + custom, used=used, live=0, unit="extension",
            detail=f"{ready} of {on} extension{'s' if on != 1 else ''} running"
            + (f" ({off} switched off)" if off else "")
            + (f", plus {custom} custom tool{'s' if custom != 1 else ''}." if custom else "."),
            attention=f"Didn't start: {names}" if failing_packs else None,
        )

    def browser() -> dict[str, Any]:
        from .system import _browser_health

        b = _browser_health(d) or {}
        used = (
            tool_agg["browser_7d"]
            if tool_agg is not None
            else _count(
                db,
                select(func.count())
                .select_from(ToolInvocation)
                .where(ToolInvocation.created_at >= since)
                .where(ToolInvocation.tool.like("browser\\_%", escape="\\")),  # type: ignore[attr-defined]
            )
        )
        connected = bool(b.get("connected"))
        # v1.356.0 (G77): the PAIRED browser by its own name ("Microsoft
        # Edge"), read off the transport's cached status — never a probe and
        # never "Chrome" on a guess.
        return _node(
            "browser", "page_browser", setup=1 if (b.get("paired") or connected) else 0, used=used,
            live=1 if connected else 0,
            detail=browser_detail(connected, bool(b.get("paired")), paired_browser_name(d)),
        )

    def channels() -> dict[str, Any]:
        configured = (getattr(d.platform.config, "comm", None) or {}).get("channels") or {}
        n = len(configured) if hasattr(configured, "__len__") else 0
        used = (
            ev_agg["comm_received_7d"]
            if ev_agg is not None
            else _event_count(db, ("comm.received",), since)
        )
        return _node(
            "channels", "page_notifications", setup=n, used=used,
            unit="channel", detail="Where Jarvis reaches you, and where you can reach it.",
        )

    def connections() -> dict[str, Any]:
        rows = d.platform.connections.status()
        connected = sum(1 for r in rows if r.get("connected"))
        return _node(
            "directory", "page_directory", setup=connected, unit="app",
            detail="Apps you connected — Notion, GitHub, Slack and more.",
        )

    for fn, key, page in (
        (models, "models", "page_connections"),
        (tools, "tools", "page_tools"),
        (browser, "browser", "page_browser"),
        (channels, "channels", "page_notifications"),
        (connections, "directory", "page_directory"),
    ):
        star(fn, key, page)
    return out


# ------------------------------------------------------------------- status


def _status(
    d,
    db,
    *,
    sess_agg: dict[str, int] | None = None,
    ev_agg: dict[str, int] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"running": 0, "failing_loops": [], "failing_packs": [], "provider_failures_24h": 0}
    try:
        out["running"] = sess_agg["live"] if sess_agg is not None else _active_session_count(db)
    except Exception:  # noqa: BLE001
        pass
    # Harness gaps (fix 1): "Working on N tasks" counts a Build coding
    # session's running reply, like the home line (routes/ui.status_line) —
    # the Running number opens Running now, which lists it.
    out["running"] += _build_replies(d)
    try:
        out["failing_loops"] = [
            {"name": str(name), "error": str(v.get("last_error") or v.get("error") or "failed")}
            for name, v in (getattr(d, "loop_health", {}) or {}).items()
            if isinstance(v, dict) and v.get("ok") is False
        ]
    except Exception:  # noqa: BLE001
        pass
    try:
        from ...mcp.tools import load_status

        for s in getattr(d.platform.config, "mcp_servers", None) or []:
            if not isinstance(s, dict):
                continue
            name = str(s.get("name") or "")
            err = (load_status(name) or {}).get("last_error")
            if err:
                out["failing_packs"].append({"name": name, "error": str(err)})
    except Exception:  # noqa: BLE001
        pass
    try:
        out["provider_failures_24h"] = (
            ev_agg["provider_failures_24h"]
            if ev_agg is not None
            else _event_count(
                db, ("provider.failed", "provider.failover"), utcnow() - timedelta(hours=24)
            )
        )
    except Exception:  # noqa: BLE001
        pass
    return out


def heartbeat(db, now=None) -> list[int]:
    """Events per hour over the last 24 hours, oldest first; the last bucket
    is the current (partial) hour. One grouped count over the indexed
    ``created_at`` range."""
    from ...core.models import EventRecord

    now = now or utcnow()
    top = now.replace(minute=0, second=0, microsecond=0)
    start = top - timedelta(hours=HEARTBEAT_HOURS - 1)
    bucket = func.strftime("%Y-%m-%dT%H", EventRecord.created_at)
    rows = db.exec(
        select(bucket, func.count()).where(EventRecord.created_at >= start).group_by(bucket)
    ).all()
    counts = {str(k): int(v) for k, v in rows}
    return [
        counts.get((start + timedelta(hours=i)).strftime("%Y-%m-%dT%H"), 0) for i in range(HEARTBEAT_HOURS)
    ]


def system_map(d) -> dict[str, Any]:
    """The whole picture. Never raises."""
    now = utcnow()
    since = now - timedelta(days=USED_DAYS)
    since_24h = now - timedelta(hours=24)
    result: dict[str, Any] = {"areas": [], "heartbeat": [0] * HEARTBEAT_HOURS, "vitals": {}, "status": {}}

    def _safe_agg(fn: Callable[[], dict[str, int]]) -> dict[str, int] | None:
        try:
            return fn()
        except Exception:  # noqa: BLE001 — preserve per-star isolation
            return None

    try:
        with session_scope(d.platform.engine) as db:
            # DC-P1-3: one aggregate query per shared table instead of ~48
            # separate COUNT(*) queries across the stars.
            sess_agg = _safe_agg(lambda: _session_summary(db, since))
            ev_agg = _safe_agg(lambda: _event_summary(db, since, since_24h))
            prop_agg = _safe_agg(lambda: _proposal_summary(db, since))
            art_agg = _safe_agg(lambda: _artifact_summary(db, since))
            run_agg = _safe_agg(lambda: _agentrun_summary(db, since))
            tool_agg = _safe_agg(lambda: _tool_summary(db, since))

            status = _status(d, db, sess_agg=sess_agg, ev_agg=ev_agg)
            result["status"] = status
            system_nodes, vitals = _system(
                d, db, since,
                sess_agg=sess_agg, ev_agg=ev_agg, prop_agg=prop_agg, run_agg=run_agg,
            )
            built = {
                "work": _work(d, db, since, sess_agg=sess_agg, art_agg=art_agg),
                "automations": _automations(
                    d, db, since, sess_agg=sess_agg, ev_agg=ev_agg, prop_agg=prop_agg,
                ),
                "system": system_nodes,
                "knowledge": _knowledge(d, db, since, art_agg=art_agg),
                "setup": _setup(
                    d, db, since, status.get("failing_packs") or [],
                    sess_agg=sess_agg, ev_agg=ev_agg, run_agg=run_agg, tool_agg=tool_agg,
                ),
            }
            result["areas"] = [{"key": k, "label": label, "nodes": built[k]} for k, label in AREAS]
            result["vitals"].update(vitals)
            try:
                result["heartbeat"] = heartbeat(db, now=now)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 — the map is a picture; it never 500s
        pass
    try:
        usage = shutil.disk_usage(str(d.platform.config.home))
        result["vitals"]["disk_free"] = usage.free
        result["vitals"]["disk_total"] = usage.total
    except Exception:  # noqa: BLE001
        pass
    try:
        import psutil

        result["vitals"]["memory_mb"] = round(psutil.Process().memory_info().rss / 1_048_576)
    except Exception:  # noqa: BLE001
        pass
    return result
