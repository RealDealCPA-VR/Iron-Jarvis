"""A task another app handed Jarvis and the chat it came from point at each
other in the work record (next leaps 44-c, idea 44, master plan R5.36).

In Claude desktop the owner says "ask Jarvis what we decided for Hartley's
and draft the follow-up". The task runs here (``mcpserver/app_work``) and its
run is a row of the work record (kind ``run``, origin ``app:<app>``, with the
draft among its files). The app's model then records its own chat with
``chat_record`` and names the task's id under ``tasks``
(``workmap/reported.record``, which keeps only ids of runs THAT app handed
in). This module reads those links when a row is shown, both ways:

* a run row whose origin is ``app:<app>`` gets an ``asked_in`` link: the ONE
  chat of that app that asked for it (H-37: the first to name it), by its title, opening the chat's own row
  when it is on record (a Claude Chat row is ``outside:claude-chat:r:<id>``;
  a Codex or Claude Code chat's row carries its report's id in
  ``WorkEntry.report_id``);
* a chat row (that app's reported chat) gets ``handed`` links: each run it
  asked for (H-37: it is the first chat of that app to name it),
  named that is still a run of that app, by its title, opening the run.

A chat whose app is switched out of the work record (``other_tools_in_memory``)
is not named on the run. Nothing here is told to a model or to another app:
it is the owner's own page (the Memory page, a piece of work, a client's
page). The links are read when shown, never stored on the row, so a chat
reported after its task, or a run that is gone, needs no rebuild.

BLOCKING (SQLite): every caller is off the event loop, inside its own read.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from sqlmodel import or_, select

from .models import KIND_OUTSIDE, KIND_RUN, ReportedChat, WorkEntry

#: What a link is.
ASKED_IN = "asked_in"
HANDED = "handed"
#: The Memory page at one piece of work, and a run's own page.
PIECE_HREF = "/memory?work="
RUN_HREF = "/sessions/"
#: At most this many links on one row, and ids asked about per query.
LINKS_MAX = 20
_CHUNK = 50
TITLE_CHARS = 120

#: The app whose chats a run names, and the other-tools switch that keeps
#: that app's chats in the work record (``outside.SWITCH``'s names).
_APP_TOOL = {"claude-desktop": "claude-chat", "codex": "codex", "claude-code": "claude-code"}


def _app_of_origin(origin: Any) -> str:
    text = str(origin or "")
    app = text[len("app:"):] if text.startswith("app:") else ""
    return app if app in _APP_TOOL else ""


def _report_of_ref(ref: Any) -> str:
    """A Claude Chat row's report id (its ref is ``claude-chat:r:<id>``)."""
    text = str(ref or "")
    prefix = "claude-chat:r:"
    return text[len(prefix):] if text.startswith(prefix) else ""


def _short(text: Any) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= TITLE_CHARS else one[: TITLE_CHARS - 1].rstrip() + "…"


def _chunks(items: list[str]) -> list[list[str]]:
    return [items[i : i + _CHUNK] for i in range(0, len(items), _CHUNK)]


def _allowed(db: Any) -> frozenset[str]:
    from . import outside

    try:
        return outside.allowed(db)
    except Exception:  # noqa: BLE001 — unreadable: no chat is named
        return frozenset()


def _task_titles(db: Any, ids: list[str]) -> dict[str, tuple[str, str]]:
    """``{session id: (title, origin)}`` for the runs that still exist: the
    work record's title when the run is on record, else its task's first
    line as the record would write it."""
    from ..core.models import Session as RunRow
    from ..goals.goal_list import shown_task_of

    out: dict[str, tuple[str, str]] = {}
    for chunk in _chunks(ids):
        for run in db.exec(select(RunRow).where(RunRow.id.in_(chunk))):  # type: ignore[attr-defined]
            shown = str(shown_task_of(run) or "").strip()
            out[str(run.id)] = (_short(shown.splitlines()[0] if shown else ""), str(run.origin or ""))
        recorded = [f"{KIND_RUN}:{i}" for i in chunk]
        for eid, title in db.exec(select(WorkEntry.id, WorkEntry.title).where(WorkEntry.id.in_(recorded))):  # type: ignore[attr-defined]
            sid = str(eid)[len(KIND_RUN) + 1 :]
            if sid in out and str(title or "").strip():
                out[sid] = (_short(title), out[sid][1])
    return out


def _first_askers(db: Any, ids: list[str]) -> dict[str, str]:
    """``{session id: report id}``: for each task, the reported chat of ITS
    app that named it first (H-37: the chat that asked for it; oldest row,
    then its id). A task no chat of its app names is absent."""
    from ..core.models import Session as RunRow
    from .reported import task_list

    out: dict[str, str] = {}
    for chunk in _chunks(ids):
        apps = {str(i): str(o or "") for i, o in db.exec(
            select(RunRow.id, RunRow.origin).where(RunRow.id.in_(chunk)))}  # type: ignore[attr-defined]
        cond = or_(*[ReportedChat.tasks_json.contains(f'"{sid}"') for sid in chunk])  # type: ignore[union-attr]
        for rep in db.exec(select(ReportedChat).where(cond).order_by(
                ReportedChat.created_at, ReportedChat.id)):  # type: ignore[arg-type]
            for sid in task_list(rep.tasks_json):
                if sid in apps and apps[sid] == f"app:{rep.app}" and sid not in out:
                    out[sid] = str(rep.id)
    return out


def links_for(db: Any, rows: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """``{work entry id: [{"how", "app", "title", "href"}]}`` for the rows
    shown (each row as ``index._row`` makes it). ``how`` is :data:`ASKED_IN`
    (a run: the chat that handed it) or :data:`HANDED` (a chat: a task it
    handed); ``href`` opens the other piece ("" when it is not on record).
    A row with none is absent. RAISES on a failed read (the caller shows the
    row without links)."""
    from .reported import task_list

    runs: dict[str, str] = {}  # session id -> app, for run rows of an app's task
    chats: dict[str, str] = {}  # report id -> the chat row's id
    for r in rows:
        if r.get("kind") == KIND_RUN:
            app = _app_of_origin(r.get("origin"))
            if app:
                runs[str(r.get("ref") or "")] = app
        elif r.get("kind") == KIND_OUTSIDE:
            rid = _report_of_ref(str(r.get("ref") or "")) or str(r.get("report_id") or "")
            if rid:
                chats[rid] = str(r["id"])
    out: dict[str, list[dict[str, str]]] = {}
    allowed = _allowed(db) if runs else frozenset()

    # A chat row: the tasks its report named, each still a run of that app.
    if chats:
        reports = []
        for chunk in _chunks(list(chats)):
            reports += list(db.exec(select(ReportedChat).where(ReportedChat.id.in_(chunk))))  # type: ignore[attr-defined]
        named = {str(rep.id): (str(rep.app), task_list(rep.tasks_json)) for rep in reports}
        wanted_tasks = sorted({t for _app, ts in named.values() for t in ts})
        titles = _task_titles(db, wanted_tasks)
        asker = _first_askers(db, wanted_tasks)
        for rid, (app, ts) in named.items():
            links = []
            for sid in reversed(ts):  # newest first
                got = titles.get(sid)
                if got is None or got[1] != f"app:{app}":
                    continue  # gone, or (never written so) not that app's
                if asker.get(sid) != rid:
                    continue  # H-37: another chat asked for it
                links.append({"how": HANDED, "app": app, "title": got[0],
                              "href": RUN_HREF + quote(sid, safe="")})
            if links:
                out[chats[rid]] = links[:LINKS_MAX]

    # A run row: the chats of its app that named it.
    if runs:
        by_run: dict[str, list[ReportedChat]] = {}
        for chunk in _chunks(list(runs)):
            cond = or_(*[ReportedChat.tasks_json.contains(f'"{sid}"') for sid in chunk])  # type: ignore[union-attr]
            # H-37: a task is linked to the ONE chat that asked for it: the
            # first of its app to name it (``reported.record`` links no
            # second one; rows written before that keep the oldest chat).
            for rep in db.exec(select(ReportedChat).where(cond).order_by(
                    ReportedChat.created_at, ReportedChat.id)):  # type: ignore[arg-type]
                for sid in task_list(rep.tasks_json):
                    if runs.get(sid) == rep.app and sid not in by_run:
                        by_run[sid] = [rep]
        wanted = {str(rep.id) for reps in by_run.values() for rep in reps}
        pieces: dict[str, str] = {}
        if wanted:
            claude = [f"{KIND_OUTSIDE}:claude-chat:r:{i}" for i in wanted]
            for chunk in _chunks(claude):
                for eid in db.exec(select(WorkEntry.id).where(WorkEntry.id.in_(chunk))):  # type: ignore[attr-defined]
                    pieces[_report_of_ref(str(eid)[len(KIND_OUTSIDE) + 1 :])] = str(eid)
            for chunk in _chunks(sorted(wanted)):
                for eid, rid in db.exec(
                    select(WorkEntry.id, WorkEntry.report_id)
                    .where(WorkEntry.kind == KIND_OUTSIDE, WorkEntry.report_id.in_(chunk))  # type: ignore[union-attr]
                ):
                    pieces.setdefault(str(rid), str(eid))
        for r in rows:
            if r.get("kind") != KIND_RUN:
                continue
            sid = str(r.get("ref") or "")
            app = runs.get(sid, "")
            if not app or _APP_TOOL[app] not in allowed:
                continue  # that app's chats are kept out of the work record
            links = []
            for rep in by_run.get(sid, []):
                piece = pieces.get(str(rep.id), "")
                links.append({"how": ASKED_IN, "app": app, "title": _short(rep.title),
                              "href": PIECE_HREF + quote(piece, safe="") if piece else ""})
            if links:
                out[str(r["id"])] = links[:LINKS_MAX]
    return out


def safe_links(db: Any, rows: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """:func:`links_for`, or ``{}`` when it cannot be read: a link is extra,
    the row is shown without it. Never raises."""
    try:
        return links_for(db, rows)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("iron_jarvis.workmap.app_links").debug("work record: links could not be read", exc_info=True)
        return {}


__all__ = ["ASKED_IN", "HANDED", "LINKS_MAX", "links_for", "safe_links"]
