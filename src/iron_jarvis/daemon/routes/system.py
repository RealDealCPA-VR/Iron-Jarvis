"""System routes: health, updates, usage, schedules, blackboard, events WS.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio
import json

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from typing import Any

from ...core.failures import plain_failure
from .. import app as _app
from ..app import _ws_token_ok
from ..schemas import DesktopIncidentBody, ScheduleAdd, SchedulePatch, SystemIdleBody, UpdateBody
from ... import __version__
from ...core.db import session_scope
from ...scheduling import knobs as _knobs


def _browser_health(d) -> dict[str, Any]:
    """The ``browser`` object on ``GET /health`` (v1.235.0, plan section 3.2).

    Five facts, and every one of them is a fact the user can act on:
    ``access`` (the ``browser_access`` setting they chose), ``connected`` (a live
    paired socket right now), ``paired`` (a credential exists, so the add-on has
    been approved at least once), ``host_permission`` (Chrome's all-sites grant,
    without which every page-touching tool answers PERMISSION_DENIED) and
    ``extension_installed``.

    EVERY ONE OF THESE ASKS THE LAYER THAT OWNS THE FACT. The first cut read
    ``paired`` and ``host_permission`` straight off the runtime, and
    ``BrowserRuntime`` has neither attribute — ``host_permission`` belongs to the
    connection and ``paired`` to the pairing store — so this row answered
    ``paired: false, host_permission: false`` for every real install while
    ``GET /browser/status`` said ``paired: true`` on the same screen. Its own
    docstring's claim that "every surface reads ONE truth" was exactly inverted:
    a health row reading whichever attributes are convenient is a SECOND truth,
    the v1.230.0 U5 shape. So ``paired`` and ``host_permission`` now come from
    :func:`~iron_jarvis.browser.tools.browser_flag` — the same function the tools
    read — and ``paired`` falls through to the pairing store, which is the
    question the card asks through ``BrowserRuntime.status()``.

    Degrades honestly BEFORE the platform wires ``platform.browser``: no runtime
    means the capability is not built, which is reported as off/false rather
    than omitted, so a consumer never has to tell "absent" from "not connected".

    ``extension_installed`` is derived, not observed: nothing in the daemon can
    see Chrome's add-on list, and the only evidence the add-on exists is that it
    has spoken to us — so it means "paired, or connected right now", and that is
    what the card must say rather than claiming to inspect the browser. Reading
    ``paired`` correctly is what makes it work at all: with ``paired`` stuck at
    false it collapsed into ``connected`` and could not tell "add-on installed,
    Chrome closed" from "never installed" — the one distinction the field was
    added for.

    THE COST, STATED: the ``paired`` fall-through is a one-row SQLite select, and
    it is reached only when no live socket has already answered yes. ``/health``
    is a SYNC ``def`` route, so FastAPI runs it in the threadpool and NOTHING
    here touches the event loop (the v1.153.1 rule) — the ``active_project``
    lookup in the same handler is the same kind of read. There is still no
    ``await`` and no socket round trip on this path: a probe that awaited the
    browser would stop looking like a slow probe and start looking like "Daemon
    offline".

    Never raises: every enrichment sits inside the ``try``, because the dashboard
    maps a dead ``/health`` to "Daemon offline".
    """
    out: dict[str, Any] = {
        "connected": False,
        "access": "off",
        "paired": False,
        "host_permission": False,
        "extension_installed": False,
    }
    try:
        from ...browser.tools import browser_flag

        out["access"] = str(getattr(d.platform.config, "browser_access", "off") or "off")
        runtime = getattr(d.platform, "browser", None)
        if runtime is not None:
            out["connected"] = bool(browser_flag(runtime, "connected"))
            out["paired"] = bool(_paired_flag(runtime, browser_flag))
            out["host_permission"] = bool(browser_flag(runtime, "host_permission"))
            out["extension_installed"] = bool(out["paired"] or out["connected"])
    except Exception:  # noqa: BLE001 — health must never fail
        pass
    return out


def _paired_flag(runtime, browser_flag) -> bool:
    """Whether a pairing credential exists at all — a live socket, or the store.

    Two sources and BOTH are needed, in this order:

    * a connected socket is a paired one by construction (``/browser/ws`` lets an
      unpaired connection send nothing but a pairing ack), so the live connection
      answers first and costs nothing;
    * otherwise the PairingStore, because the state this field exists to report —
      "the add-on is installed and approved, but Chrome is not running" — is
      invisible to the transport. A socket answer of ``False`` must therefore NOT
      short-circuit: a restricted (unpaired) socket sitting on the wire while a
      credential exists is precisely the case that would report "never installed".

    Blocking (one indexed SQLite select), which is safe here and only here: see
    the threadpool paragraph in :func:`_browser_health`.
    """
    if browser_flag(runtime, "paired"):
        return True
    store = getattr(runtime, "pairing", None)
    if store is None:
        return False
    try:
        return bool(store.paired())
    except Exception:  # noqa: BLE001 — a health row that throws is worse
        return False


def _replies_running(d) -> dict[str, int]:
    """``{"chat": n, "build": n}`` — the replies the durable turn registry is
    writing now (``durable_turns.reply_counts``). Never raises."""
    try:
        from ..durable_turns import reply_counts

        out = dict(reply_counts(getattr(d.platform, "turn_logs", None)))
    except Exception:  # noqa: BLE001 — /health must never fail
        out = {"chat": 0, "build": 0}
    # v1.414.0: a Build › Code reply (the user's real Claude Code / Codex /
    # Pi / OpenCode) — in memory, never a database read.
    code = _code_counts(d)
    out["build_app"] = code["running"]
    # v1.420.0 (C6.9): how many of ALL those replies (chat, Chat › Code,
    # Build › Code) are parked on the user — a card or a question — so the
    # orb can say "Waiting for you" instead of "Working" when nothing is
    # actually being written. Additive; the same in-memory reads as the
    # counts above (``running_replies``' ``waiting`` and the Code view's
    # running-minus-working).
    out["waiting"] = _replies_waiting(d) + max(
        0, int(code.get("running") or 0) - int(code.get("working") or 0)
    )
    return out


def _background_running(d) -> dict[str, int]:
    """``{"workflows": n, "media": n}`` (v1.455.0, Wave F item 11). Never
    raises."""
    try:
        from ..background_counts import background_running

        return background_running(d)
    except Exception:  # noqa: BLE001 — /health must never fail
        return {"workflows": 0, "media": 0}


def _with_grok_sign_in(rows: "list[dict[str, Any]]") -> "list[dict[str, Any]]":
    """v1.420.0 (C6.8): the Grok CLI row carries ``installed`` / ``signed_in``
    / ``sign_in_fix`` like the Claude Code and Codex rows, so Settings ›
    Connections offers Grok the same Sign in press. Read off Grok's on-disk
    session (``cli_detect.grok_login_status``, memoised; /health is a sync
    route, so this runs in the threadpool, never on the loop). Additive: a
    row that already says is left as it is. Never raises."""
    try:
        for row in rows:
            if row.get("provider") == "grok-cli" and "signed_in" not in row:
                from ...providers.cli_detect import grok_login_status

                row.update(grok_login_status())
    except Exception:  # noqa: BLE001 — /health must never fail
        pass
    return rows


def _replies_waiting(d) -> int:
    """Daemon-owned replies (chat and Chat › Code) parked on the user: a card
    still in the shared approvals registry or the chat's ``waiting`` state
    (``durable_turns.running_replies``). In memory only. Never raises (0)."""
    try:
        from ...core.turns import TURNS
        from ..durable_turns import running_replies

        approvals = getattr(d.platform, "approvals", None)
        pending = approvals.pending_ids() if approvals is not None else []
        rows = running_replies(
            getattr(d.platform, "turn_logs", None), TURNS.thread_states(), pending
        )
        return sum(1 for r in rows if r.get("waiting"))
    except Exception:  # noqa: BLE001 — /health must never fail
        return 0


def _code_counts(d) -> dict[str, Any]:
    """``hosted/news.counts``: Build › Code replies running / working / the
    tools' names. Never raises."""
    try:
        from ...hosted.news import counts

        return counts(d.platform)
    except Exception:  # noqa: BLE001
        return {"running": 0, "working": 0, "tools": []}


def _code_serving(d) -> dict[str, Any]:
    """``hosted/programs.serving_counts``: Build › Code sessions whose tool
    runs a program it started (v1.422.0 review). Never raises."""
    try:
        from ...hosted.programs import serving_counts

        return serving_counts(d.platform)
    except Exception:  # noqa: BLE001
        return {"serving": 0, "tools": []}


def activity_snapshot(d, *, own_session: str = "", own_reply: bool = False) -> dict[str, Any]:
    """What the daemon is busy with RIGHT NOW (v1.226.0, contract C6).

    17-b: ``own_session`` / ``own_reply`` leave the CALLER out of ``working``
    only (the run whose session that is, or one chat reply being written):
    the night review asked for in chat asks "is anything ELSE working?".
    Every other key is unchanged.

    ``active_sessions`` counts session rows the orchestrator considers live
    (``active`` + ``queued`` — this app's names for running/pending);
    ``running_workflow_runs`` counts run records in ``running`` / ``waiting`` /
    ``cancelling`` (+ the transient ``resuming``). ``writing_workflow_runs``
    is the subset that actually holds work open (a ``waiting`` run is parked
    on a human answer and writes nothing) — the VACUUM gate keys off it.
    Both surfaces read this: ``GET /system/activity`` (Electron warns before
    killing the daemon for an update) and the Repair actions' 409."""
    from sqlmodel import select

    from ...core.models import Session, SessionStatus
    from ...workflows.models import LIVE_RUN_STATUSES, PARKED_RUN_STATUSES, WorkflowRunRecord, real_runs

    with session_scope(d.platform.engine) as db:
        live_sessions = list(
            db.exec(
                select(Session.id, Session.origin).where(
                    Session.status.in_([SessionStatus.ACTIVE, SessionStatus.QUEUED])  # type: ignore[attr-defined]
                )
            )
        )
        sessions = len(live_sessions)
        run_states = list(
            db.exec(
                select(WorkflowRunRecord.status).where(
                    WorkflowRunRecord.status.in_(  # type: ignore[attr-defined]
                        list(LIVE_RUN_STATUSES)
                    ),
                    real_runs(),  # leap 06-b review: a rehearsal is no workflow's run
                )
            )
        )
    writing = sum(1 for st in run_states if st not in PARKED_RUN_STATUSES)
    # v1.249.0 (R-02): the work an update used to kill without a word. A chat
    # reply has no Session row (it runs as session_id "chat"), and a Build
    # pane is a PTY the daemon owns — the update's tree kill ends the shell and
    # the Claude/Codex inside it mid-edit. Counted HERE so the desktop's
    # existing warning names them; the Repair gate reads its own explicit
    # keys (active_sessions / writing_workflow_runs) and is unchanged.
    from ...core.turns import CHAT_INFLIGHT

    chat_replies = CHAT_INFLIGHT.count()
    busy_panes = 0
    working_panes = 0
    busy_pane_clis: list[str] = []
    try:
        for info in d.platform.terminals.list():
            if info.get("alive") is False:
                continue
            if info.get("state") in ("working", "blocked"):
                busy_panes += 1
                if info.get("state") == "working":
                    working_panes += 1
                cli = info.get("agent_cli")
                if cli:
                    busy_pane_clis.append(str(cli))
    except Exception:  # noqa: BLE001 — an unreadable pane list is "none known", never a 500
        pass
    # v1.414.0: Build › Code replies. RUNNING counts toward `busy` (the update
    # would cut them off, so its warning names them — a reply parked on a
    # card included); only the part NOT parked on the user is `working`
    # (keeps the PC awake) — the v1.391.0 rule, unchanged.
    code = _code_counts(d)
    # v1.422.0 review (B4): a Build › Code session whose tool runs a program
    # it started (a dev server) — an update's stop ends it too, so `busy`
    # counts it and the warning names it; never `working` (a server waiting
    # for requests does not keep the PC awake).
    serving = _code_serving(d)
    return {
        "active_sessions": sessions,
        "running_workflow_runs": len(run_states),
        "writing_workflow_runs": writing,
        "chat_replies": chat_replies,
        "busy_panes": busy_panes,
        "busy_pane_clis": busy_pane_clis,
        "code_replies": code["running"],
        "code_tools": code["tools"],
        "code_serving": serving["serving"],
        "code_serving_tools": serving["tools"],
        "busy": bool(sessions or run_states or chat_replies or busy_panes or code["running"]
                     or serving["serving"]),
        # v1.391.0 (long jobs, Phase 2, decision 1): the "Keep this PC awake
        # while work runs" setting, read LIVE by the desktop app beside
        # `working` (it holds off sleep only while both are true).
        "keep_awake": bool(getattr(d.platform.config, "keep_awake", True)),
        # v1.391.0 review: is anything WORKING right now — the part of `busy`
        # that runs by itself (:func:`_working`). `busy` keeps counting work
        # parked on the user (the update's warning names it: an update still
        # cuts it off); the desktop's sleep blocker reads `working` — decision
        # 1 holds sleep off "only while ... is working", and the plan's own
        # words tell working from "waiting on you" (decision 2).
        "working": _working(
            d, [s for s in live_sessions if not own_session or str(s[0]) != own_session],
            writing, chat_replies, working_panes, own_reply=own_reply,
        ) or code["working"] > 0,
        # v1.398.0 (night shift N1): a night task is running, or one is queued
        # while the night window is open — the desktop keeps the PC awake for
        # it too (a night task parked on a question still waits only its card
        # wait, so it is never "parked forever"). `working` keeps its own
        # meaning (the update warning and Phase 2's rule read it).
        "night_shift": _night_shift_awake(d),
    }


def _night_shift_awake(d) -> bool:
    """``harness/night.awake_needed`` for this daemon, or (next leaps 21-c
    review) a fix to Iron Jarvis waiting for its check in the night window
    (``improve/self_fix.proof_waiting``). Never raises."""
    try:
        from ...harness.night import awake_needed

        if awake_needed(d.platform.engine, d.platform.config):
            return True
        from ...improve.self_fix import proof_waiting

        return bool(proof_waiting(d.platform.engine, d.platform.config))
    except Exception:  # noqa: BLE001
        return False


def _working(d, live_sessions: "list[Any]", writing: int, chat_replies: int, working_panes: int,
             *, own_reply: bool = False) -> bool:
    """WORK THAT RUNS BY ITSELF (v1.391.0 review, the long-jobs plan's
    decision 1: keep the PC awake "only while a coding reply, a mission or an
    agent run is working"). The doer's blocker read ``busy``, which also
    counts work PARKED ON THE USER with no clock — a coding reply on an
    approval card, a Build terminal whose coding tool shows a question
    (``blocked``), a workflow run waiting for an answer, an attended agent run
    on its card — so a laptop left with one card open overnight never slept.
    Such work goes on only when the person answers, and a sleeping PC wakes
    with the card still open.

    Working: a reply not waiting on the user (the durable registry's own
    ``waiting``, which counts its cards, its own question, an app's question
    and a helper's question), a reply outside that registry (a short chat
    turn), an agent run or a queued one not parked on an ask with NO clock (an
    UNATTENDED run's ask expires by itself, and its run goes on — it still
    counts), a workflow run that is not waiting, a Build terminal whose coding
    tool is working (never one that is ``blocked`` on its question). Never
    raises (a part it cannot read counts as working: the old answer)."""
    try:
        from ...core.turns import TURNS
        from ..durable_turns import running_replies

        approvals = getattr(d.platform, "approvals", None)
        pending = approvals.pending_ids() if approvals is not None else []
        rows = running_replies(getattr(d.platform, "turn_logs", None), TURNS.thread_states(), pending)
        replies_working = sum(1 for r in rows if not r.get("waiting"))
        # A reply outside the durable registry (CHAT_INFLIGHT counts both).
        replies_working += max(0, int(chat_replies) - len(rows))
    except Exception:  # noqa: BLE001
        replies_working = int(chat_replies)
    if own_reply:
        # 17-b: the caller's own reply is not "other work".
        replies_working = max(0, replies_working - 1)
    try:
        from ...agents.runtime import _ask_timeout_for

        approvals = getattr(d.platform, "approvals", None)
        sessions_working = 0
        for sid, origin in live_sessions:
            parked = (
                approvals is not None
                and _ask_timeout_for(str(origin or "")) is None
                and bool(approvals.pending_for(str(sid)))
            )
            if not parked:
                sessions_working += 1
    except Exception:  # noqa: BLE001
        sessions_working = len(live_sessions)
    return bool(replies_working or sessions_working or writing or working_panes)


#: Intent-first release 5: "leave the schedule's kept list as it is".
_KEEP_UNDERSTOOD: Any = object()


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    # v1.420.0 (C6.10): the daemon-owned chat turns (``durable_turns``, made
    # on first use with only the engine) announce a long reply's end on this
    # platform's bus — bound here, where the app is built.
    try:
        from ..durable_turns import bind_event_bus

        bind_event_bus(d.platform.engine, d.platform.event_bus)
    except Exception:  # noqa: BLE001 — a missing notice never stops the app
        pass

    def _excel_open() -> bool:
        try:
            from ...documents.excel_live import excel_seen

            return bool(excel_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    def _word_open() -> bool:
        # Idea 32-a: Word running, never waiting (the "In front" line reads
        # the document's name only while this says so).
        try:
            from ...documents.office_live import word_seen

            return bool(word_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    def _powerpoint_open() -> bool:
        # Idea 32-c: PowerPoint running, never waiting (the "In front" line
        # names the deck in front only while this says so).
        try:
            from ...documents.office_live import slides_seen

            return bool(slides_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    @app.get("/health")
    def health() -> dict[str, Any]:
        # The ACTIVE project (context spine) rides along so the UI can show
        # "working in: X" everywhere without a second poll.
        active_project = None
        pid = getattr(d.platform.config, "active_project_id", None)
        if pid:
            from ...core.models import Project

            try:
                with session_scope(d.platform.engine) as db:
                    p = db.get(Project, pid)
                if p is not None:
                    active_project = {"id": p.id, "name": p.name, "root": p.root}
            except Exception:  # noqa: BLE001 — health must never fail
                pass
        return {
            "status": "ok",
            "version": __version__,
            # v1.226.0 (contract C5): minted once per process in create_app so
            # the desktop shell can tell ITS daemon from a stale/foreign one.
            "instance": d.instance,
            "default_provider": d.platform.config.default_provider,
            "default_model": d.platform.config.default_model,
            "active_project": active_project,
            "providers": _with_grok_sign_in(d._visible_providers()),
            # BROWSER (v1.235.0, plan section 3.2): five booleans + the access
            # word, so every surface that must say whether Jarvis can see the
            # user's Chrome reads ONE truth instead of polling /browser/status
            # for a banner. Never raises: /health is the daemon's liveness
            # answer and the dashboard maps a dead fetch to "Daemon offline",
            # so a browser probe that threw would take the whole app down in
            # the UI (the v1.153.1 outage shape, one layer up).
            "browser": _browser_health(d),
            # HARNESS GAPS (fix 1): how many replies are being written right
            # now — {"chat": n, "build": n}, from the durable turn registry
            # (in memory, never a database read). The status orb reads it, so
            # a chat or a Build coding session answering is "working", not
            # "Idle — nothing running". Counts only: /health is polled every
            # 5 s by every window, and an equal answer keeps the held object.
            "replies": _replies_running(d),
            # v1.455.0 (Wave F, item 11): workflow runs and media jobs working
            # now — {"workflows": n, "media": n}, in memory only
            # (daemon/background_counts.py). Running now lists them; the orb
            # reads this so it never says "Idle" beside that list.
            "background": _background_running(d),
            # v1.468.0: whether Excel is running on this PC (a remembered
            # process check that never waits). The chat reads it to decide
            # whether to ask what is in front in Excel at all.
            "excel_open": _excel_open(),
            "word_open": _word_open(),
            "powerpoint_open": _powerpoint_open(),
        }

    @app.get("/system/activity")
    def system_activity() -> dict[str, Any]:
        """v1.226.0 (contract C6): is the daemon mid-work? Electron's update
        install reads this to warn before it kills the process."""
        out = activity_snapshot(d)
        # 17-c: a missed night's review waits for the PC to be idle: the
        # desktop app then reports the PC's idle time (POST /system/idle). A
        # flag in memory, no table read.
        try:
            from ...improve.night_review import catch_up_wanted

            out["idle_wanted"] = catch_up_wanted(d.platform)
        except Exception:  # noqa: BLE001 — the update warning reads this route
            out["idle_wanted"] = False
        return out

    @app.post("/system/idle")
    def system_idle(body: SystemIdleBody) -> dict[str, Any]:
        """17-c: how long the PC has had no keyboard or mouse input, from the
        desktop app, while a missed night's review waits for the PC to be
        idle. Kept in memory with the time it was said (a report older than
        a few minutes counts as not known). Answers whether it is still
        wanted."""
        from ...improve.night_review import catch_up_wanted, note_pc_idle

        seconds = note_pc_idle(d.platform, body.seconds)
        return {"ok": True, "seconds": seconds, "idle_wanted": catch_up_wanted(d.platform)}

    @app.get("/diagnostics/reliability")
    def diagnostics_reliability() -> dict[str, Any]:
        """Reliability signal (read-only, never raises): free disk on the state
        home plus a count of recent provider failures/failovers — the two silent
        degraders (a full disk, a flaky/rate-limited model) a daily driver hits
        that the polled /diagnostics doesn't surface. Additive to /diagnostics."""
        import shutil
        from datetime import timedelta

        from sqlalchemy import func, select

        from ...core.ids import utcnow
        from ...core.models import EventRecord

        out: dict[str, Any] = {}
        # Free disk on the state home — a full disk breaks the DB/backups/artifacts.
        try:
            usage = shutil.disk_usage(str(d.platform.config.home))
            out["disk"] = {"free": usage.free, "total": usage.total}
        except Exception:  # noqa: BLE001 — diagnostics must never raise
            out["disk"] = {"free": 0, "total": 0}
        # Recent provider failures/failovers (last 24h) aggregated into one signal.
        try:
            cutoff = utcnow() - timedelta(hours=24)
            with session_scope(d.platform.engine) as db:
                count = (
                    db.scalar(
                        select(func.count())
                        .select_from(EventRecord)
                        .where(EventRecord.type.in_(("provider.failed", "provider.failover")))
                        .where(EventRecord.created_at >= cutoff)
                    )
                    or 0
                )
            out["recent_provider_failures"] = int(count)
        except Exception:  # noqa: BLE001
            out["recent_provider_failures"] = 0
        return out

    @app.post("/system/incident")
    async def system_incident(body: DesktopIncidentBody) -> dict[str, Any]:
        """Desktop-shell incident intake (v1.130.0). The Electron watchdog
        reports renderer freezes, renderer crashes, and GPU-process deaths
        here; publishing lands them in the persisted event log (type
        ``desktop.incident``) — so the next "the app froze" arrives with
        queryable evidence instead of a shrug. Inputs are clamped: this is
        a log line, not a payload channel."""
        kind = (
            "".join(
                c for c in (body.kind or "").strip().lower() if c.isalnum() or c in "-_"
            )[:40]
            or "unknown"
        )
        detail = " ".join((body.detail or "").split())[:500]
        await d.platform.event_bus.publish(
            "desktop.incident", {"kind": kind, "detail": detail}
        )
        return {"ok": True, "kind": kind}

    @app.get("/blackboard/{board_id}")
    def blackboard(board_id: str) -> dict[str, Any]:
        """Read a department's shared blackboard (notes + messages) for the UI.

        The board is keyed by the ROOT session id, but a TeamTree link lands the
        user on a CHILD session's page (v1.166.0): when this id has no records
        of its own, walk the AgentRun ``parent_id`` chain upward (bounded — the
        delegation depth cap is 3) and serve the root's board instead. The
        response's ``board_id`` reports the board actually served so the client
        is never told a child id owns the root's notes."""
        from sqlmodel import select as _select

        from ...blackboard.tools import _to_view
        from ...core.db import session_scope as _scope
        from ...core.models import AgentRun as _Run

        store = d.platform.blackboard
        if store is None:
            return {"board_id": board_id, "records": []}
        records = store.list(board_id)
        resolved = board_id
        if not records:
            with _scope(d.platform.engine) as db:
                current = board_id
                for _hop in range(4):  # delegation depth cap +1, cycle-proof
                    runs = list(
                        db.exec(_select(_Run).where(_Run.session_id == current))
                    )
                    parent_run_id = next(
                        (r.parent_id for r in runs if r.parent_id), None
                    )
                    if not parent_run_id:
                        break
                    parent_run = db.get(_Run, parent_run_id)
                    if parent_run is None or not parent_run.session_id:
                        break
                    if parent_run.session_id == current:
                        break
                    current = parent_run.session_id
                if current != board_id:
                    up = store.list(current)
                    if up:
                        records, resolved = up, current
        return {"board_id": resolved, "records": _to_view(records)}

    @app.get("/self-dev")
    def self_dev_status() -> dict[str, Any]:
        """Whether agents may edit Iron Jarvis's own source (opt-in, review-gated)."""
        from ...core.self_dev import self_dev_status as _status

        return _status(d.platform.config)

    @app.get("/update/check")
    def update_check() -> dict[str, Any]:
        """Is a newer commit available on this checkout's upstream branch?"""
        from ...core.self_dev import iron_jarvis_repo_root
        from ...core.updates import update_status

        repo = iron_jarvis_repo_root(d.platform.config)
        if repo is None:
            return {
                "available": False,
                "reason": "not a source checkout (running from an installed package)",
            }
        return update_status(repo)

    # v1.405.0: "Keep this version off Stable" on the Updates page. Sync
    # handlers on purpose (FastAPI's thread pool): `gh auth status` and the
    # `gh workflow run` are blocking children, bounded by core/update_channel.
    @app.get("/update/stable-hold")
    def update_stable_hold_view(version: str = "") -> dict[str, Any]:
        """Can the app ask GitHub to keep ``version`` off the Stable channel
        (the GitHub CLI installed and signed in)? Always answers the command
        and the Actions page for doing it by hand."""
        from ...core import update_channel as U

        try:
            return U.hold_view(version)
        except U.HoldRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message)

    @app.post("/update/stable-hold")
    def update_stable_hold(body: dict[str, Any]) -> Any:
        """Run the Stable channel workflow with ``hold=<version>`` through the
        user's own GitHub CLI. ``confirm: true`` is the second press. A
        refusal is one sentence (``detail``); gh's own output, masked, rides
        ``details``."""
        from fastapi.responses import JSONResponse

        from ...core import update_channel as U

        try:
            return U.request_hold(
                str((body or {}).get("version") or ""), confirm=(body or {}).get("confirm") is True,
            )
        except U.HoldRefused as exc:
            return JSONResponse(
                status_code=exc.status,
                content={"detail": exc.message, **({"details": exc.details} if exc.details else {})},
            )

    @app.post("/update/apply")
    def update_apply(body: UpdateBody) -> dict[str, Any]:
        """Pull + rebuild this checkout. Returns the per-step log; restart required.

        NOTE: this updates the FILES on disk only — the daemon keeps running the
        old code until it is restarted (``restart_required`` in the response).
        """
        from ...core.self_dev import iron_jarvis_repo_root
        from ...core.updates import apply_update

        repo = iron_jarvis_repo_root(d.platform.config)
        if repo is None:
            return {
                "ok": False,
                "log": [],
                "restart_required": False,
                "reason": "not a source checkout",
            }
        return apply_update(repo, build_dashboard=body.build_dashboard)

    @app.post("/worktrees/prune")
    def prune_worktrees(all: bool = False) -> dict[str, Any]:
        """GC orphaned session worktrees (failed/missing; pass ?all=true for every orphan)."""
        return {"pruned": d.orchestrator.prune_orphan_worktrees(include_completed=all)}

    @app.get("/metrics")
    def metrics() -> dict[str, Any]:
        return d.platform.observability.metrics()

    @app.get("/usage")
    def usage(days: int = 30) -> dict[str, Any]:
        """Token + $ cost over time (totals, by-day, by-model) from agent runs
        PLUS the user's OpenCode sessions (read live from OpenCode's own store
        — local-model work done in OpenCode counts, not just in-app runs)."""
        from ...eval.usage_view import merged_usage

        return merged_usage(d.platform, days)

    @app.get("/usage/by")
    def usage_by(group: str = "folder", days: int = 30) -> dict[str, Any]:
        """Next leaps 46-a: what everything cost, by ``folder`` | ``client`` |
        ``automation`` | ``agent``, from the same usage rows as ``GET /usage``
        (no new counting). Each row keeps pay per use (money, measured or
        estimated), your plan (tokens, never money) and free apart; an
        automation row says how many times it asked. The owner's own screen:
        every row is named. A plain ``def`` (a bounded SQLite read, run off
        the event loop by the server)."""
        from fastapi.responses import JSONResponse

        from ...eval import usage_by as UB

        g = UB.clean_group(group)
        if not g:
            return JSONResponse(
                status_code=400,
                content={"detail": "Pick folder, client, automation or agent."},
            )
        return UB.usage_by(d.platform, g, UB.clamp_days(days))

    @app.post("/shutdown")
    def shutdown_daemon(body: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        """Gracefully stop the daemon — used by the desktop app on Quit.

        Token-guarded like every other route. The response returns FIRST (the
        Timer defers the signal) so the caller sees the ack instead of a reset
        connection; the desktop app then waits for process exit and only
        force-kills as a fallback.

        v1.422.0: ``{"restart": true}`` — Iron Jarvis is coming straight back:
        the coding tools the code host runs for Build › Code keep running and
        the next Iron Jarvis carries them on. With no body (every older
        desktop, the desktop's Quit and its update stop) it is a QUIT: they
        are stopped (their conversations saved) and the host goes too.
        """
        import threading as _threading

        if isinstance(body, dict) and body.get("restart") is True:
            d.platform.code_host_keep = True
        _threading.Timer(0.2, _app._graceful_stop).start()
        return {"ok": True, "detail": "Iron Jarvis is restarting" if getattr(d.platform, "code_host_keep", False)
                else "Iron Jarvis is shutting down"}

    @app.get("/schedules")
    def list_schedules() -> dict[str, Any]:
        # v1.169.0 (additive): each row also carries the DECODED payload
        # ``project_id`` so the project surface can answer "what runs on my
        # behalf here?" without re-parsing the payload blob client-side.
        # Non-string / unparseable values become "" — never coerced (a
        # stringified number could phantom-match a real project id). The
        # isinstance-dict guard matters: decoded_payload() returns whatever
        # json.loads produced, and VALID-but-non-object JSON ("[]", '"x"',
        # "3") has no .get — one such row must not 500 the whole list.
        rows: list[dict[str, Any]] = []
        # v1.505.0 (north-star 5.2, D10): what each schedule may already do
        # without asking — its LIVE standing grants ("Always for this
        # schedule"), the store's own dicts (labels redacted, never the
        # arguments), so its row shows them with a Remove press. One read.
        held: dict[str, list[dict[str, Any]]] = {}
        store = getattr(d.platform, "grants", None)
        if store is not None:
            try:
                for g in store.list("schedule"):
                    held.setdefault(g.scope_id, []).append(store.as_dict(g))
            except Exception:  # noqa: BLE001 — a store fault lists none, never breaks the page
                held = {}
        tasks = d.platform.scheduler.list()
        # Idea 39 (39-a): "Reports to <chat>" with Stop reporting, one read.
        from ...agents import chat_delivery as _cd

        titles = _cd.chat_titles(d.platform.engine, [getattr(t, "chat_thread_id", "") for t in tasks])
        # Leap 06-c: whether each schedule waits to be kept, and "Changed
        # since rehearsal" (one read of the kept rehearsals).
        from ...tools import rehearse_first as _rf

        kept = _rf.kept_ids(d.platform.engine, "schedule")
        for t in tasks:
            row = t.model_dump()
            row["rehearse"] = _rf.row_view("schedule", t, kept)
            row["chat_thread_id"] = str(getattr(t, "chat_thread_id", "") or "")
            row["reports_to"] = _cd.reports_to_view(row["chat_thread_id"], titles)
            payload = t.decoded_payload()
            pid = payload.get("project_id") if isinstance(payload, dict) else None
            row["project_id"] = pid if isinstance(pid, str) else ""
            # v1.171.0 (additive, same guard pattern): WHO a task fire runs as.
            # "" when absent (= builder); a non-string is refused, never
            # coerced — a stringified value could phantom-match a real agent.
            agent = payload.get("agent_type") if isinstance(payload, dict) else None
            row["agent_type"] = agent if isinstance(agent, str) else ""
            # v1.299.0 (additive, same guard pattern): the five KNOBS —
            # skills / workspace_root / context_from / script (command,
            # timeout, cwd — never any output) / skip_memory.
            row.update(_knobs.decode_knobs(payload))
            row["standing_grants"] = held.get(t.name, [])
            rows.append(row)
        # Next leaps 07-b: a recorded task's last run in the Jarvis browser,
        # with its picture's link, on its row. One read.
        replayed = [r["name"] for r in rows if r.get("browser") == "jarvis"]
        if replayed:
            from ...browser.replay import last_runs

            proofs = last_runs(d.platform.engine, replayed)
            for r in rows:
                if r.get("browser") == "jarvis":
                    r["proof"] = proofs.get(r["name"])
        # Next leaps 35-c: a saved desktop task's last run, the same way.
        on_desktop = [r["name"] for r in rows if r.get("desktop")]
        if on_desktop:
            from ...desktop.replay import last_runs as desktop_runs

            proofs = desktop_runs(d.platform.engine, on_desktop)
            for r in rows:
                if r.get("desktop"):
                    r["proof"] = proofs.get(r["name"])
        return {"schedules": rows}

    def _check_schedule_payload(name: str, kind: str, payload: dict) -> None:
        """The add-time rules (``scheduling/checks.check_payload``, ONE
        function for POST, PATCH and Accept on an offered schedule, 19-b)."""
        from ...scheduling.checks import ScheduleRefused, check_payload

        try:
            check_payload(d.platform, name, kind, payload)
        except ScheduleRefused as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None

    async def _understood_for(kind: str, payload: dict) -> "dict[str, Any] | None":
        """Intent-first release 5: the understanding step, ONCE, on the words
        the user typed for a TASK schedule, on the model its runs will use;
        the list it names is kept with the schedule for every run. None
        when the step gave no usable answer (its runs arm on the word rules,
        and it is not asked again). Never raises."""
        from ...capability_search import task_step as _ts

        if kind != "task" or not isinstance(payload, dict):
            return None
        # The model its runs will use: the fire's own resolver (the payload's
        # pair, else the named agent's, else the default). A Local only
        # schedule never sends the user's words off this network.
        provider, model = await asyncio.to_thread(
            _ts.unattended_pair, d.platform, payload.get("agent_type"), payload.get("provider"),
            payload.get("model"), "schedule",
        )
        routed, record = await _ts.understand(d.platform, payload.get("task"), provider, model,
                                              local_only=payload.get("local_only") is True)
        return _ts.kept_list(_ts.tools_of(routed), record)

    @app.post("/schedules")
    async def add_schedule(body: ScheduleAdd) -> dict[str, Any]:
        from ...capability_search import task_step as _ts

        payload = _ts.scrub(dict(body.payload or {}))
        # Off the loop (v1.299.0): the knob check may probe a folder and
        # add_task writes SQLite — this is the daemon's ONE event loop.
        await asyncio.to_thread(_check_schedule_payload, body.name, body.kind, payload)
        kept = await _understood_for(body.kind, payload)
        if kept is not None:
            payload[_ts.PAYLOAD_KEY] = kept
        try:
            rec = await asyncio.to_thread(
                d.platform.scheduler.add_task,
                body.name,
                body.cron,
                run_at=body.run_at,
                interval_seconds=body.interval_seconds,
                kind=body.kind,
                payload=payload,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That schedule could not be saved.", exc))
        return rec.model_dump()

    @app.patch("/schedules/{name}")
    async def patch_schedule(name: str, body: SchedulePatch) -> dict[str, Any]:
        """PARTIAL edit (v1.299.0). ``payload_set`` merges keys over the stored
        payload and ``payload_unset`` removes keys; the MERGED payload is
        re-validated with exactly the add-time rules, so an edit can never
        land what an add would refuse. A trigger field given re-arms the live
        job (``Scheduler.update_task`` → ``_schedule_job`` with
        ``replace_existing``); ``kind``/``enabled`` None = leave alone."""
        rec = d.platform.scheduler.get(name)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"no scheduled task named {name!r}")
        triggers = [
            body.cron is not None,
            body.run_at is not None,
            body.interval_seconds is not None,
        ]
        if sum(triggers) > 1:
            raise HTTPException(
                status_code=400, detail="set only one of cron, run_at, interval_seconds"
            )
        kind = body.kind if body.kind is not None else rec.kind
        before = rec.decoded_payload()
        merged = _knobs.merge_payload(
            before, body.payload_set, body.payload_unset
        )
        await asyncio.to_thread(_check_schedule_payload, name, kind, merged)
        # Intent-first release 5: the user typed NEW words for what it does,
        # so the understanding step reads them once (the old list described
        # the old words); any other edit keeps the stored list as it is.
        from ...capability_search import task_step as _ts

        understood: Any = _KEEP_UNDERSTOOD
        old_task = before.get("task") if isinstance(before, dict) else None
        if kind == "task" and isinstance(merged, dict) and merged.get("task") != old_task:
            understood = await _understood_for(kind, merged)
        try:
            rec = await asyncio.to_thread(
                lambda: d.platform.scheduler.update_task(
                    name,
                    cron=body.cron,
                    run_at=body.run_at,
                    interval_seconds=body.interval_seconds,
                    kind=body.kind,
                    payload=merged,
                    enabled=body.enabled,
                    **({} if understood is _KEEP_UNDERSTOOD else {"understood": understood}),
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That schedule could not be changed.", exc))
        row = rec.model_dump()
        row.update(_knobs.decode_knobs(rec.decoded_payload()))
        return row

    @app.delete("/schedules/{name}")
    def remove_schedule(name: str) -> dict[str, Any]:
        # v1.504.0 (north-star plan 4.8): recorded with its Undo, the way
        # chat's schedule_delete is (settings/page_records).
        from ...settings import page_records as _pr

        prior = _pr.snapshot(d.platform, "schedule", name)
        removed = d.platform.scheduler.remove(name)
        out: dict[str, Any] = {"removed": removed}
        if removed and prior is not None:
            out["action_id"] = _pr.journal_removal(
                d.platform, tool="schedule_delete", record="schedule", name=name, prior=prior,
                summary=f"Removed the schedule '{name}'.",
            )
        return out

    @app.post("/schedules/{name}/run")
    async def run_schedule(name: str) -> dict[str, Any]:
        """Fire now and return the OUTCOME (v1.119.0) — testing a schedule
        should feel like testing a destination: you learn how it went, not
        just that a trigger was pulled."""
        await d.platform.scheduler.run_now(name)
        rec = next((t for t in d.platform.scheduler.list() if t.name == name), None)
        return {
            "ran": name,
            "last_status": getattr(rec, "last_status", ""),
            "last_detail": getattr(rec, "last_detail", ""),
            "last_session_id": getattr(rec, "last_session_id", ""),
        }

    @app.websocket("/events")
    async def events(ws: WebSocket) -> None:
        # BaseHTTPMiddleware can't see WS scope, so guard the token here too.
        if not _ws_token_ok(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        # Race a receiver against the event stream so a client that disconnects
        # while idle is detected promptly (Starlette only surfaces a disconnect
        # via receive()) — otherwise the coroutine parks at queue.get() forever,
        # leaking the subscriber while publish() keeps appending to its queue.
        it = d.platform.event_bus.subscribe()
        recv_task = asyncio.ensure_future(ws.receive())
        next_task = asyncio.ensure_future(it.__anext__())
        # v1.226.0 (contract C1): ``?since=<event id>`` replays every LATER
        # bus-history entry before going live, so a reconnect gap (daemon
        # restart, sleeping laptop) no longer silently drops approval cards,
        # toasts and project surfaces. Unknown / evicted id → no replay. The
        # snapshot is taken with no await in between, and ids replayed are
        # skipped once if the live queue also carries them.
        since = (ws.query_params.get("since") or "").strip()
        replay: list = []
        if since:
            hist = list(d.platform.event_bus.history)
            for i, ev in enumerate(hist):
                if ev.id == since:
                    replay = hist[i + 1 :]
                    break
        replayed_ids = {ev.id for ev in replay}
        try:
            for ev in replay:
                await ws.send_text(json.dumps(ev.to_dict(), default=str))
            while True:
                done, _ = await asyncio.wait(
                    {recv_task, next_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if recv_task in done:
                    try:
                        msg = recv_task.result()
                    except WebSocketDisconnect:
                        break
                    if isinstance(msg, dict) and msg.get("type") == "websocket.disconnect":
                        break
                    recv_task = asyncio.ensure_future(ws.receive())  # ignore, keep streaming
                    continue
                if next_task in done:
                    event = next_task.result()
                    if event.id in replayed_ids:
                        replayed_ids.discard(event.id)
                    else:
                        # v1.226.0 (contract C3): default=str — one payload
                        # carrying a datetime/Path used to raise TypeError past
                        # the except below and close EVERY dashboard socket.
                        await ws.send_text(json.dumps(event.to_dict(), default=str))
                    next_task = asyncio.ensure_future(it.__anext__())
        except (WebSocketDisconnect, StopAsyncIteration, RuntimeError):
            pass
        finally:
            recv_task.cancel()
            next_task.cancel()
            try:
                await it.aclose()  # runs subscribe()'s finally -> discards subscriber
            except Exception:
                pass
            try:
                await ws.close()
            except Exception:
                pass
