"""The day as it happened (next leaps 40-c, master plan R5.33, idea 40
"Rewind the day").

40-a's "Your day" lists what Iron Jarvis CHANGED, grouped by where each
change came from. This reads the rest of the day beside it and puts it all in
ONE list, in time order: what you asked in chat, what ran (a run's start and
the ledger's verdict on it, a schedule's run named by its schedule, a
workflow's end), what each report said came in (idea 39), and the changes and
what cannot be undone in between, each linked to its chat or run.

WHERE EACH ENTRY COMES FROM
* The event log (``EventRecord``), read through the one audit timeline
  (``eval.observability.AuditTimeline``, what ``GET /audit`` reads): a run's
  ``session.created`` / ``session.completed``, ``workflow.completed``,
  ``schedule.fired``, and ``chat.thread_updated`` written by a report
  (``who == "report"``, ``agents.chat_delivery.REPORT_WHO``).
* What you asked: each chat reply's usage row (``AgentRun`` with
  ``session_id == "chat"``, written by BOTH chat lanes; a summary's row,
  which carries a ``result``, is no reply). A chat's replies in a row, in the
  same hour, are one entry ("9:00 am to 9:40 am").
* The changes: 40-a's own rows (``records_day.day_changes``), referenced by
  their ids, so the page draws each with its Undo and Before and after.
* What cannot be undone: EACH call of 40-a's rows at its own time
  (:func:`_cannot_calls`; 40-a folds a source's calls of one tool and reason
  across the whole day into one row stamped with the newest), linked to its
  own reply's chat (40-b's stamp) or its run; calls with nothing else between
  them in the same hour, of one place, tool, reason and Local only test, are
  one entry ("ran 3 commands", "10:00 am to 10:02 am").

THE RULES IT KEEPS
* Outcomes come from the ledger: a run's ending is ``agents.outcome.run_ending``
  of its row as it stands, never an event's or a model's words.
* Names only, and a Local only chat's or run's name never reaches a turn that
  may not recall it: every entry carries ``words_safe`` beside ``words``
  (:func:`for_model`); when the Local only chats cannot be read, every chat
  and run counts (fail closed). The page, the person's own screen, names all.
* A helper's run is part of its lead's, a rehearsal changed nothing, and a
  workflow's steps are its own entry: none is an entry of its own.
* Every read is bounded (``EVENTS_MAX``, ``CHAT_ROWS_MAX``, ``STORY_MAX``:
  over it the newest are kept and ``story_more`` says so). Everything here is
  BLOCKING (SQLite): callers use ``asyncio.to_thread``.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

from . import records_day as RD
from . import records_history as H

log = logging.getLogger("ironjarvis.settings")

#: The most entries one day gives the page (the newest are kept).
STORY_MAX = 300
#: The most run, workflow and schedule events one day reads.
EVENTS_MAX = 2000
#: The most chat-updated events one day reads (the reports are among them).
REPORT_EVENTS_MAX = 2000
#: The most chat replies one day reads.
CHAT_ROWS_MAX = 1000
#: The most entries a turn is told (the newest; the rest are on the page).
TOLD_MAX = 60
#: The audit timeline's own page (its hard cap).
_PAGE = 500

RUN_EVENTS = ("session.created", "session.completed", "workflow.completed", "schedule.fired")
CHAT_UPDATED = "chat.thread_updated"
#: ``agents.chat_delivery.REPORT_WHO``: the writer a report's line names.
REPORT_WHO = "report"
#: The run a workflow's step starts (``workflow:<name>``): the workflow's
#: own entry stands for it.
WORKFLOW_ORIGIN = "workflow:"
WORKFLOWS_HREF = "/workflows"

# The words (VOCABULARY.md, "The day as it happened").
ASKED = "You asked in “{name}”"
ASKED_CODE = "You worked in the coding session “{name}”"
ASKED_UNNAMED = "You asked in a chat"
LOCAL_CHAT_ASKED = "You asked in a Local only chat"
RUN_STARTED = "The run “{name}” started"
RUN_FINISHED = "The run “{name}” finished"
SCHEDULE_RAN = "The schedule “{name}” ran"
SCHEDULE_FINISHED = "The schedule “{name}” finished"
LOCAL_RUN_STARTED = "A Local only run started"
LOCAL_RUN_FINISHED = "A Local only run finished"
REPORT = "A report came into “{name}”"
REPORT_UNNAMED = "A report came into a chat"
LOCAL_REPORT = "A report came into a Local only chat"
WORKFLOW = "The workflow “{name}” ran"
WORKFLOW_UNNAMED = "A workflow ran"
#: 40-c review: a workflow run that is Local only (its own record says so,
#: H-1, or its chat is Local only). When that cannot be told, a turn hears
#: :data:`WORKFLOW_UNNAMED`: the name left out, nothing claimed.
LOCAL_WORKFLOW = "A Local only workflow ran"
FIRED = "A schedule fired"
STILL_GOING = "Still going"
NOTHING = "Nothing is recorded for {day}."
#: H-34: the day held entries, and the turn's client wall kept them all
#: back: never "nothing is recorded" (the count line follows).
NOTHING_HERE = "Nothing recorded for {day} can be listed here."
#: H-34 review 2: ... and the day held more than was read, so the wall could
#: not look at all of it: never only "nothing can be listed".
NOTHING_HERE_MORE = "Nothing read for {day} can be listed here, and this day holds more than was read."
#: H-34 review 2: the private mark of an entry older than the page's own cap
#: (``STORY_MAX`` of the whole day): a turn is never sent to the page for it.
OFF_PAGE = "_off_page"
HEAD = "Your day, {day}, in order, oldest first ({n} entr{ies}):"
EARLIER = "{n} earlier entr{ies} of this day {are} on Activity › Your day."
#: 40-c review: the page holds the same caps, so a turn is never sent there
#: for what the page does not show either.
MORE_TOLD = "This day holds more than is listed; the newest are here."
#: 40-c review: the event log could not be read (runs, workflows, schedules
#: and reports come from it); what was asked and what changed still read.
UNREAD = "The runs and reports of this day could not be read."
#: Where a ``story`` read refuses a narrowing it cannot keep.
WHOLE_DAY = "story lists a whole day in order; leave out {what}, or list without story."

#: The order of entries made at the same second.
_RANK = {"asked": 0, "run": 1, "workflow": 1, "fired": 1, "change": 2, "cannot": 3, "report": 4}


def _parse(ts: Any) -> datetime | None:
    """A timeline ``ts`` (naive UTC ISO) or a row's ``at`` as naive UTC."""
    if isinstance(ts, datetime):
        return H._naive(ts)
    try:
        return H._naive(datetime.fromisoformat(str(ts))) if ts else None
    except ValueError:
        return None


def _iso(at: datetime | None) -> str | None:
    return at.replace(tzinfo=timezone.utc).isoformat() if at is not None else None


def _entry(kind: str, at: datetime, *, ref: str, words: str, words_safe: str | None = None,
           local_work: bool = False, href: str = "", ending: str = "", place: str = "") -> dict[str, Any]:
    lt = RD._local(at)
    return {
        "kind": kind, "ref": ref, "at": _iso(at), "clock": RD.clock(at),
        "hour": lt.hour if lt is not None else None,
        "words": words, "words_safe": words if words_safe is None else words_safe,
        "local_work": bool(local_work), "href": href, "ending": ending,
        # 40-c review: a change's (or a call's) place by name (its chat or
        # run), for the person's own page only; :func:`for_model` never tells it.
        "place": place,
    }


def _timeline(engine: Any, types: tuple[str, ...], since: datetime, until: datetime, cap: int) -> tuple[list[dict[str, Any]], bool]:
    """The day's events of *types*, through the audit timeline, newest first:
    ``(entries, more)``. Paged at the timeline's own cap; at most *cap*."""
    from ..eval.observability import AuditTimeline

    tl = AuditTimeline(engine)
    out: list[dict[str, Any]] = []
    cursor = None
    s_iso, u_iso = since.isoformat(), until.isoformat()
    while True:
        page = tl.query(type=",".join(types), since=s_iso, until=u_iso, limit=_PAGE, before=cursor)
        for e in page.get("entries") or []:
            ts = _parse(e.get("ts"))
            # The timeline's ``until`` holds its own second; a day does not.
            if ts is not None and since <= ts < until:
                out.append({**e, "_at": ts})
        cursor = page.get("next_cursor")
        if not cursor or len(out) >= cap:
            break
    return out[:cap], bool(cursor) and len(out) >= cap


def _chat_rows(db: Any, since: datetime, until: datetime) -> tuple[list[tuple[str, datetime]], bool]:
    """``[(thread_id, started)]`` of the day's chat replies, oldest first."""
    from sqlalchemy import or_
    from sqlmodel import select

    from ..core.models import AgentRun

    rows = list(db.exec(
        select(AgentRun.thread_id, AgentRun.created_at)
        .where(AgentRun.session_id == "chat")
        .where(or_(AgentRun.result == "", AgentRun.result == None))  # noqa: E711
        .where(AgentRun.created_at >= since)
        .where(AgentRun.created_at < until)
        .order_by(AgentRun.created_at.desc())  # type: ignore[attr-defined]
        .limit(CHAT_ROWS_MAX + 1)
    ).all())
    more = len(rows) > CHAT_ROWS_MAX
    out = [(str(t or ""), H._naive(at)) for t, at in rows[:CHAT_ROWS_MAX] if at is not None]
    out.reverse()
    return out, more


def _chats(db: Any, ids: set[str]) -> dict[str, tuple[str, str]]:
    """``{thread_id: (title, surface)}`` for the chats named."""
    from sqlmodel import select

    from ..core.models import ChatThreadRecord

    out: dict[str, tuple[str, str]] = {}
    wanted = sorted(i for i in ids if i)
    for start in range(0, len(wanted), 500):
        for tid, title, surface in db.exec(
            select(ChatThreadRecord.id, ChatThreadRecord.title, ChatThreadRecord.surface).where(
                ChatThreadRecord.id.in_(wanted[start:start + 500])  # type: ignore[attr-defined]
            )
        ):
            out[str(tid)] = (str(title or ""), str(surface or ""))
    return out


def _chat_href(tid: str, surface: str) -> str:
    if not tid:
        return RD.CHAT_HREF
    if surface == "build":
        return f"{RD.CODE_HREF}&session={quote(tid, safe='')}"
    return f"/chat?thread={quote(tid, safe='')}"


def _local_chats(engine: Any) -> frozenset[str] | None:
    from ..providers import egress

    try:
        return egress.local_only_thread_ids(engine)
    except Exception:  # noqa: BLE001 — unknown: every chat counts (fail closed)
        return None


def _is_local(tid: str, local: frozenset[str] | None) -> bool:
    return local is None or (bool(tid) and tid in local)


def _ending(session: Any) -> str:
    status = str(getattr(getattr(session, "status", None), "value", getattr(session, "status", "")) or "")
    if status in ("active", "queued"):
        return STILL_GOING
    try:
        from ..agents.outcome import run_ending

        return run_ending(session).words
    except Exception:  # noqa: BLE001 — no verdict is said rather than a guess
        return ""


def _run_entries(db: Any, engine: Any, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per lead run of the day: at its start, or at its end when it
    started on an earlier day."""
    from sqlmodel import select

    from ..core.models import Session

    starts: dict[str, datetime] = {}
    ends: dict[str, datetime] = {}
    for e in events:
        sid = str(e.get("session_id") or "")
        if not sid:
            continue
        if e.get("type") == "session.created":
            starts[sid] = min(starts.get(sid, e["_at"]), e["_at"])
        elif e.get("type") == "session.completed":
            ends[sid] = max(ends.get(sid, e["_at"]), e["_at"])
    ids = sorted(set(starts) | set(ends))
    sessions: dict[str, Any] = {}
    for start in range(0, len(ids), 500):
        for s in db.exec(select(Session).where(Session.id.in_(ids[start:start + 500]))):  # type: ignore[attr-defined]
            sessions[s.id] = s
    leads = {sid for sid, _at in RD._named_runs(
        db, [(sid, s.created_at, s.options_json) for sid, s in sessions.items()]
    )}
    leads = {sid for sid in leads if not str(sessions[sid].origin or "").startswith(WORKFLOW_ORIGIN)}
    sources = RD.sources_for(db, leads, engine=engine) if leads else {}
    out: list[dict[str, Any]] = []
    for sid in sorted(leads):
        s, src = sessions[sid], sources.get(sid) or {}
        began_today = sid in starts
        at = starts.get(sid) or ends.get(sid)
        if at is None:
            continue
        name = str(src.get("name") or "")
        if src.get("kind") == "schedule":
            words = (SCHEDULE_RAN if began_today else SCHEDULE_FINISHED).format(name=name)
        else:
            words = (RUN_STARTED if began_today else RUN_FINISHED).format(name=name)
        local = bool(src.get("local_only"))
        out.append(_entry(
            "run", at, ref=sid, words=words,
            words_safe=(LOCAL_RUN_STARTED if began_today else LOCAL_RUN_FINISHED) if local else words,
            local_work=local, href=str(src.get("href") or f"/sessions/{quote(sid, safe='')}"),
            ending=_ending(s),
        ))
    return out


def _named(text: Any) -> str:
    return RD._clip(text, 120)


def day_story(engine: Any, day: date, *, home: Any = None, keep_days: Any = None,
              pick: Callable[[list[dict[str, Any]]], tuple[list[dict[str, Any]], int]] | None = None,
              ) -> dict[str, Any]:
    """40-a's day (``records_day.day_changes``) and ``story``: every entry of
    the day in time order, OLDEST first — ``{kind, ref, at, clock, hour,
    words, words_safe, local_work, href, ending, place}`` (``kind``: asked,
    run, workflow, fired, report, change, cannot; ``ref``: the chat, the run,
    the workflow run, the change's id, the first call's id of what cannot be
    undone, each call at its own time) — and ``story_more`` when the day held
    more than is listed (the newest are kept). Every name is kept for the
    person's own screen; a turn is told :func:`for_model`. ``pick`` (H-34
    review 2, a turn's client wall: ``(the entries told, how many left
    out)``) is applied to every entry read BEFORE the newest ``STORY_MAX``
    are kept; ``story_held`` is its count. Blocking; bounded."""
    from ..core.db import session_scope

    out = RD.day_changes(engine, day, home=home, keep_days=keep_days)
    since, until = RD.day_bounds(day)
    entries: list[dict[str, Any]] = []
    more = bool(out.get("more"))
    unread = False
    try:
        events, more_events = _timeline(engine, RUN_EVENTS, since, until, EVENTS_MAX)
        updates, more_updates = _timeline(engine, (CHAT_UPDATED,), since, until, REPORT_EVENTS_MAX)
        more = more or more_events or more_updates
    except Exception:  # noqa: BLE001 — the changes still read; the rest is said missing
        log.warning("your day: the event log could not be read", exc_info=True)
        # 40-c review: said as what it is (``story_unread``), never as "more".
        events, updates, unread = [], [], True
    reports = []
    for e in updates:
        p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        if p.get("who") == REPORT_WHO:
            reports.append((str(p.get("thread_id") or ""), e["_at"], str(e.get("id") or "")))
    wf_ids = sorted({
        str((e.get("payload") or {}).get("run_id") or "")
        for e in events if e.get("type") == "workflow.completed" and isinstance(e.get("payload"), dict)
    } - {""})
    local = _local_chats(engine)
    with session_scope(engine) as db:
        asked, more_asked = _chat_rows(db, since, until)
        more = more or more_asked
        entries += _run_entries(db, engine, events)
        # Each chat change links to its own chat (40-b stamps the call).
        chat_ids = [r["id"] for g in out["groups"] for r in g["rows"] if r["session_id"] == "chat"]
        threads = _change_threads(db, chat_ids)
        # 40-c review: each call that cannot be undone at its own time, with
        # its own chat (40-b's stamp) and its own Local only test.
        calls = _cannot_calls(db, engine, out["cannot"])
        chats = _chats(db, {t for t, _a in asked} | {t for t, _a, _i in reports} | set(threads.values())
                       | {k["thread_id"] for k in calls})
        wf_runs = _workflow_runs(db, wf_ids)
    # What you asked: a chat's replies in a row (in the same hour) are one entry.
    for tid, at in asked:
        title, surface = chats.get(tid, ("", ""))
        name = _named(title)
        if surface == "build":
            words = ASKED_CODE.format(name=name or "A coding session")
        else:
            words = ASKED.format(name=name) if name else ASKED_UNNAMED
        is_local = _is_local(tid, local)
        entries.append(_entry("asked", at, ref=tid, words=words, words_safe=LOCAL_CHAT_ASKED if is_local else words,
                              local_work=is_local, href=_chat_href(tid, surface)))
    for tid, at, eid in reports:
        title, surface = chats.get(tid, ("", ""))
        name = _named(title)
        words = REPORT.format(name=name) if name else REPORT_UNNAMED
        is_local = _is_local(tid, local)
        entries.append(_entry("report", at, ref=tid, words=words, words_safe=LOCAL_REPORT if is_local else words,
                              local_work=is_local, href=_chat_href(tid, surface)))
    for e in events:
        p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        if e.get("type") == "workflow.completed":
            name = _named(p.get("workflow"))
            words = WORKFLOW.format(name=name) if name else WORKFLOW_UNNAMED
            run_id = str(p.get("run_id") or "")
            rec = wf_runs.get(run_id) if wf_runs is not None else None
            withheld, safe = _workflow_withheld(rec, str(p.get("chat_thread_id") or ""), local)
            # Outcomes come from the ledger: the run's own record as it
            # stands; the event's status only when that record is gone.
            status = rec[0] if rec is not None else str(p.get("status") or "")
            entries.append({**_entry(
                "workflow", e["_at"], ref=run_id or str(e.get("id") or ""), words=words,
                words_safe=safe if withheld else words, local_work=withheld, href=WORKFLOWS_HREF,
                ending=_workflow_ending(status),
            ), "from_chat": str(p.get("chat_thread_id") or "")})
        elif e.get("type") == "schedule.fired":
            entries.append(_entry("fired", e["_at"], ref=str(e.get("id") or ""), words=FIRED,
                                  href="/schedules"))
    for g in out["groups"]:
        src = g.get("source") or {}
        for r in g["rows"]:
            at = _parse(r.get("at"))
            if at is None:
                continue
            tid = threads.get(r["id"], "")
            title, surface = chats.get(tid, ("", "")) if tid else ("", "")
            # 40-c review: each change names and links its place on the page:
            # the reply's own chat (40-b's stamp), else 40-a's source.
            entries.append({
                **_entry("change", at, ref=r["id"], words=r["what"], words_safe=r["what_safe"],
                         local_work=bool(r.get("local_work")),
                         href=_chat_href(tid, surface) if tid else str(src.get("href") or ""),
                         place=(_named(title) or str(src.get("name") or "")) if tid else str(src.get("name") or "")),
                "state": r["state"], "why": r.get("why") or "",
            })
    for k in calls:
        src = k["row"].get("source") or {}
        tid = k["thread_id"]
        title, surface = chats.get(tid, ("", "")) if tid else ("", "")
        entries.append({
            **_entry("cannot", k["at"], ref=k["id"], words=k["did"], words_safe=_cannot_safe(k["did"], k["local"]),
                     local_work=k["local"],
                     href=_chat_href(tid, surface) if tid else str(src.get("href") or ""),
                     place=(_named(title) or str(src.get("name") or "")) if tid else str(src.get("name") or "")),
            "why": k["why"], "count": 1,
            # private: what folds with what (:func:`_fold`), never sent
            "_did": k["did"], "_fold": (k["session_id"], tid, k["tool"], k["why"], k["local"]),
        })
    entries.sort(key=lambda x: (_parse(x["at"]) or datetime.min, _RANK.get(x["kind"], 5), x["ref"]))
    story = _fold(entries)
    if pick is not None:
        # H-34 review 2: a turn's client wall reads EVERY entry the day gave
        # before the newest STORY_MAX are kept (kept first, another client's
        # later work filled the list and this client's was said to be none);
        # an entry older than the page's own cap is marked, so the turn is
        # never sent to the page for it (:func:`told_story`).
        cut = max(0, len(story) - STORY_MAX)
        story = [{**e, OFF_PAGE: True} if i < cut else e for i, e in enumerate(story)]
        story, out["story_held"] = pick(story)
    if len(story) > STORY_MAX:
        story, more = story[-STORY_MAX:], True
    out["story"] = story
    out["story_more"] = bool(more)
    out["story_unread"] = unread
    return out


def _workflow_runs(db: Any, ids: list[str]) -> dict[str, tuple[str, bool]] | None:
    """``{run id: (status, local_only)}`` of the workflow runs named, from
    their own records (``WorkflowRunRecord``; H-1 sets ``local_only`` for a
    Local only workflow and for one started inside Local only work). None
    when they cannot be read (fail closed: every one counts as unknown)."""
    if not ids:
        return {}
    try:
        from sqlmodel import select

        from ..workflows.models import WorkflowRunRecord

        out: dict[str, tuple[str, bool]] = {}
        for start in range(0, len(ids), 500):
            for rid, status, local_only in db.exec(
                select(WorkflowRunRecord.id, WorkflowRunRecord.status, WorkflowRunRecord.local_only).where(
                    WorkflowRunRecord.id.in_(ids[start:start + 500])  # type: ignore[attr-defined]
                )
            ):
                out[str(rid)] = (str(status or ""), local_only is True)
        return out
    except Exception:  # noqa: BLE001 — unknown: every workflow's name is withheld
        log.warning("your day: the workflow runs could not be read", exc_info=True)
        return None


def _workflow_withheld(rec: tuple[str, bool] | None, tid: str, local: frozenset[str] | None) -> tuple[bool, str]:
    """``(withheld, words_safe)`` for one workflow entry (40-c review). Its
    name is withheld from a turn that may not recall Local only work when its
    run is Local only (its own record), when its chat is, or when either
    cannot be told (no record, an unreadable record or Local only list: fail
    closed, and then nothing is claimed, the name is only left out)."""
    if rec is not None and rec[1]:
        return True, LOCAL_WORKFLOW
    if tid and local is not None and tid in local:
        return True, LOCAL_WORKFLOW
    if rec is None or local is None:
        return True, WORKFLOW_UNNAMED
    return False, ""


def _workflow_ending(status: str) -> str:
    """A workflow run's ending in the vocabulary's words (40-c review): its
    statuses are the engine's own (``workflows.engine``: completed,
    ``PART_FAILED_STATUS``, failed, cancelled), never shown as they are. Any
    other status says nothing rather than an engine word."""
    from ..agents import outcome as OC

    return {
        "completed": OC.WORD_DONE,
        OC.OUTCOME_WITH_FAILURES: OC.WORD_PART_FAILED,
        "failed": OC.WORD_FAILED,
        "cancelled": OC.WORD_STOPPED,
    }.get(str(status or "").strip().lower(), "")


def _change_threads(db: Any, ids: list[str]) -> dict[str, str]:
    """``{change id: its chat}`` for chat changes a reply stamped (40-b)."""
    from sqlmodel import select

    from ..core.models import ToolInvocation

    out: dict[str, str] = {}
    for start in range(0, len(ids), 500):
        for aid, tid in db.exec(
            select(ToolInvocation.id, ToolInvocation.thread_id).where(
                ToolInvocation.id.in_(ids[start:start + 500])  # type: ignore[attr-defined]
            )
        ):
            if tid:
                out[str(aid)] = str(tid)
    return out


def _cannot_calls(db: Any, engine: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """40-c review: EACH call of 40-a's what-cannot-be-undone rows
    (``records_day.cannot_rows`` folds a source's calls of one tool and
    reason across the WHOLE day into one row stamped with its newest call,
    which in time order put an earlier message sent hours late, and every
    chat's sends under one "/chat" link) at its own time: ``[{id, at,
    session_id, thread_id, tool, why, did, local, row}]``. ``thread_id``: a
    chat call's own reply's chat (40-b's stamp), else "". ``local``: the
    call's own Local only test (``records_history.local_only_rows``, the
    one 40-a's row ORs together). One batched read of the ids 40-a listed
    (bounded by its ``CANNOT_ROWS``); a call gone since is not listed.
    Blocking."""
    from types import SimpleNamespace

    from sqlmodel import select

    from ..agents.mission import fallback_line
    from ..core.models import ToolInvocation

    of: dict[str, dict[str, Any]] = {}
    for c in rows:
        for aid in c.get("ids") or [c.get("id")]:
            if aid:
                of.setdefault(str(aid), c)
    ids = sorted(of)
    found: list[Any] = []
    for start in range(0, len(ids), 500):
        for aid, at, sid, tid in db.exec(
            select(ToolInvocation.id, ToolInvocation.created_at, ToolInvocation.session_id,
                   ToolInvocation.thread_id).where(
                ToolInvocation.id.in_(ids[start:start + 500])  # type: ignore[attr-defined]
            )
        ):
            if at is not None:
                found.append(SimpleNamespace(id=str(aid), created_at=H._naive(at), session_id=str(sid or ""),
                                             thread_id=str(tid or "")))
    local = H.local_only_rows(db, engine, found) if found else set()
    out: list[dict[str, Any]] = []
    for inv in found:
        c = of[inv.id]
        tool = str(c.get("tool") or "")
        out.append({
            "id": inv.id, "at": inv.created_at, "session_id": inv.session_id,
            "thread_id": inv.thread_id if inv.session_id == "chat" else "",
            "tool": tool, "why": str(c.get("why") or ""), "did": fallback_line(tool, True),
            "local": inv.id in local, "row": c,
        })
    return out


def _cannot_safe(words: str, local: bool) -> str:
    """A call's words for a turn that may not recall Local only work (40-a's
    ``what_safe``, the same words)."""
    return f"{words} {H.LOCAL_WORK_WORDS}" if local else words


def _folds_with(last: dict[str, Any], e: dict[str, Any]) -> bool:
    # 40-c review: a fold never leaves its hour, so an entry never reaches
    # past the hour the page lists it under (a send at 10:06 am and one at
    # 3:00 pm with nothing between them are two entries).
    if last["kind"] != e["kind"] or last.get("hour") != e.get("hour"):
        return False
    if e["kind"] == "asked":
        return last["ref"] == e["ref"]
    if e["kind"] == "cannot":
        return last.get("_fold") == e.get("_fold")
    return False


def _fold(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entries with nothing else between them, in the same hour, that say
    the same thing are ONE entry, from the first's time to the last's
    (``last_clock``, ``last_at``, ``count``): a chat's replies, and calls
    that cannot be undone of one place (the run, or the reply's own chat),
    tool, reason and Local only test ("ran 3 commands"). Its private keys
    are dropped."""
    out: list[dict[str, Any]] = []
    for e in entries:
        last = out[-1] if out else None
        if last is not None and _folds_with(last, e):
            last["count"] += 1
            last["last_clock"] = e["clock"]
            last["last_at"] = e["at"]
            if e["kind"] == "cannot":
                last["words"] = RD._times(last["_did"], last["count"])
                last["words_safe"] = _cannot_safe(last["words"], last["local_work"])
            continue
        if e["kind"] in ("asked", "cannot"):
            e = {**e, "count": 1, "last_clock": e["clock"], "last_at": e["at"]}
        out.append(e)
    for e in out:
        e.pop("_did", None)
        e.pop("_fold", None)
    return out


# --------------------------------------------------------------------------
# what a turn is told
# --------------------------------------------------------------------------


def for_model(entry: dict[str, Any], recall_local: bool) -> dict[str, Any]:
    """*entry* as a turn is told it: names only (no address), a Local only
    chat's or run's name withheld unless *recall_local*."""
    words = entry["words"] if recall_local or not entry.get("local_work") else entry["words_safe"]
    told = {"kind": entry["kind"], "at": entry["at"], "clock": entry["clock"], "words": words}
    for key in ("ending", "state", "why", "count", "last_clock"):
        if entry.get(key) not in (None, ""):
            told[key] = entry[key]
    if entry["kind"] in ("change", "cannot"):
        told["id"] = entry["ref"]
    return told


_STATE_WORDS = {"can": "can be undone", "undone": "already undone", "cannot": "cannot be undone"}


def told_line(e: dict[str, Any]) -> str:
    """One entry as a line of the reply (``for_model``'s shape)."""
    when = e["clock"]
    # A fold (replies in a row, calls in a row) spans its first to its last.
    if (e.get("count", 1) > 1 and e.get("last_clock") and e["last_clock"] != e["clock"]
            and e["kind"] in ("asked", "cannot")):
        when = f"{e['clock']} to {e['last_clock']}"
    if e["kind"] == "change":
        why = f" ({e['why']})" if e.get("state") == "cannot" and e.get("why") else ""
        return f"- {when} · {e['id']} — {e['words']} — {_STATE_WORDS.get(e.get('state', ''), '')}{why}"
    if e["kind"] == "cannot":
        return f"- {when} — {e['words']} — can't be undone: {e.get('why') or RD.KEEPS_NO_UNDO}"
    ending = f" — {e['ending']}" if e.get("ending") else ""
    return f"- {when} — {e['words']}{ending}"


def told_story(listed: dict[str, Any], day: date, recall_local: bool, *,
               left_out: str = "") -> tuple[str, list[dict[str, Any]]]:
    """``(reply, entries)`` — the day's list as a turn is told it: the newest
    :data:`TOLD_MAX` entries, oldest first, each in :func:`for_model`'s
    words, then what is left out and where the rest is. ``left_out`` (H-34)
    is the sentence that counts what the turn's client wall kept back
    (``records_day_wall``; *listed* is already walled). Pure."""
    raw = list(listed.get("story") or [])
    story = [for_model(e, recall_local) for e in raw]
    words = RD.day_words(day)
    cleared = listed.get("cleared")
    gone = str(cleared["words"]) if cleared else ""
    unread = UNREAD if listed.get("story_unread") else ""
    if not story:
        # 40-c review: a day whose runs could not be read is never "nothing";
        # H-34: nor one whose entries the wall kept back; H-34 review 2: nor
        # only "nothing can be listed" when the day held more than was read.
        if unread:
            head = unread
        elif left_out:
            head = (NOTHING_HERE_MORE if listed.get("story_more") else NOTHING_HERE).format(day=words)
        else:
            head = NOTHING.format(day=words)
        return " ".join(b for b in (head, left_out, gone) if b), []
    left = max(0, len(story) - TOLD_MAX)
    told = story[left:]
    n = len(told)
    lines = [HEAD.format(day=words, n=n, ies="y" if n == 1 else "ies")]
    lines += [told_line(e) for e in told]
    # H-34 review 2: only the earlier entries the page itself shows are said
    # to be there (a walled list reaches past the page's own cap).
    on_page = sum(1 for e in raw[:left] if not e.get(OFF_PAGE))
    if on_page:
        # These ARE on the page: the turn is told the newest of its list.
        lines.append(EARLIER.format(n=on_page, ies="y" if on_page == 1 else "ies",
                                    are="is" if on_page == 1 else "are"))
    if listed.get("story_more") or on_page < left:
        # 40-c review: the page holds the same caps, so the rest is not there either.
        lines.append(MORE_TOLD)
    if unread:
        lines.append(unread)
    if left_out:
        lines.append(left_out)
    if gone:
        lines.append(gone)
    lines.append(
        "To undo a change, call change_undo with its id; several, with action_ids (at most "
        f"{RD.CHAT_IDS_MAX})."
    )
    return "\n".join(lines), told
