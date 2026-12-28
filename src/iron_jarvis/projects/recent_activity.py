"""'Recent activity in this project' — runs, chats and coding sessions
(v1.414.0).

The block every chat turn and agent run in a project carries ("Recent
activity in this project (newest first):") read the project's last five
``Session`` rows and nothing else, so a project whose real work happened in
its chats or its coding sessions looked idle to the model. This merges in the
project's recent CHATS (threads tagged with the project) and its CODING
SESSIONS from both Code views (``projects/coding_sessions`` — by folder),
newest first, under a small fixed cap.

Rules, each pinned:

* BYTE-IDENTICAL when the project has no chats and no coding sessions: the
  run lines are built here in the exact format both callers always used
  (:func:`run_line`) and come back in the same order, so a project with only
  runs gets the same five lines as before.
* A chat / coding-session line is a TITLE, its KIND and its AGE — never a
  transcript. Every title goes through ``core/promptguard.scan_context``; a
  flagged one is left out (never repeated as a placeholder: a title is the
  user's typing, and a line naming a blocked title helps no one).
* LOCAL ONLY (v1.332.0): a chat or coding session switched to local only
  keeps even its title home from work that leaves this network — the fabric
  recall's own rule (``egress.may_recall_local_only_chats``: only a turn whose
  scope is on and that the user has not allowed off the network for this
  message may see them). v1.414.0 review: a Build › Code session on Pi or
  OpenCode (any tool but Claude Code / Codex) may run on a local model and
  has no Local only switch, so its title is kept home the same way.
  The scope is a context variable and
  ``asyncio.to_thread`` copies it, so this reads the CALLER's scope.
* The turn's OWN conversation (``exclude_thread``) is not listed as recent
  activity of itself.
* ``told`` (next leaps 44-b): a run whose answer goes back to ANOTHER APP
  (``agents/runtime._project_context``) passes the judge of what that app may
  be told (``mcpserver/app_work.AppTold.rows``): each line, run, chat or
  coding session, is listed only when it says yes; a judge that fails lists
  none. Left out (every other caller), nothing changes.
* BLOCKING (SQLite), bounded (a few indexed reads), never raises: a store
  that cannot answer leaves the extra lines out and the run lines stand.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import literal_column
from sqlmodel import select

from ..core.db import session_scope

log = logging.getLogger(__name__)

#: Run lines (the cap the block always had).
RUNS_MAX = 5
#: Chats / coding sessions looked at, each.
OTHERS_MAX = 5
#: Lines in the merged block, at most.
RECENT_MAX = 8
#: A title's length on its line.
TITLE_CHARS = 80
#: Coding-session rows of each view looked at for the block (the newest —
#: recent activity is about now, so far fewer than the project list's scan).
RECENT_SCAN = 60

KIND_CHAT = "chat"
KIND_CODING = "coding session"
#: The kind a run's line is judged as (``told``; the work record's word).
KIND_RUN = "session"


def _told_only(told: Any, entries: list[Any], asked: list[tuple[str, str, str, str]]) -> list[Any]:
    """``entries`` the judge ``told`` says yes to, one ``(kind, id, folder,
    line)`` asked per entry, in order. None at all when it fails or answers
    the wrong number (fail closed). Never raises."""
    if not entries:
        return []
    try:
        verdicts = list(told(asked) or ())
    except Exception:  # noqa: BLE001 — unsure: none is listed
        log.debug("the judge of what may be told left the recent activity out", exc_info=True)
        return []
    if len(verdicts) != len(entries):
        return []
    return [e for e, yes in zip(entries, verdicts) if yes is True]


def _wall_only(
    engine: Any,
    entries: list[Any],
    asked: list[tuple[str, str, str, str]],
) -> list[Any]:
    """THE CLIENT WALL over recent-activity entries (runs, chats, coding
    sessions): gate each ``(kind, id, folder, line)`` through
    ``workmap.clients.wall.may_tell`` (including work-record folders/files) so
    confirmed or walled client activity never bleeds into general, cross-client,
    spanning, or outside turns. Only the owner's own screens pass through
    unwalled. Fails closed when ``engine is None`` or on any error. Never
    raises."""
    if not entries:
        return []
    try:
        from ..workmap.clients import wall

        if wall.on_owner_screen():
            return entries
        turn = wall.current()
        if not turn.ok:
            return []
        if engine is None:
            return []
        from ..workmap.clients import store as client_store

        cmap = client_store.load_wall_map(engine)
        if turn.owner is None and not turn.spans and not turn.outside and not cmap.confirmed:
            return entries
        run_ids = [rid for kind, rid, _f, _ln in asked if kind == KIND_RUN and rid]
        chat_ids = [cid for kind, cid, _f, _ln in asked if kind == KIND_CHAT and cid]
        code_ids = [cid for kind, cid, _f, _ln in asked if kind == KIND_CODING and cid]
        run_folders = wall.session_owners(engine, cmap, run_ids) if run_ids else {}
        chat_folders = wall.thread_owners(engine, cmap, chat_ids) if chat_ids else {}
        if run_folders is None or chat_folders is None:
            return []
        run_files = wall.work_files(engine, wall.PASSAGE_RUN, run_ids) if run_ids else {}
        chat_code_ids = chat_ids + code_ids
        chat_files = wall.work_files(engine, wall.PASSAGE_CHAT, chat_code_ids) if chat_code_ids else {}
        if run_files is None or chat_files is None:
            return []
        kept: list[Any] = []
        for entry, (kind, ref, explicit_folder, line) in zip(entries, asked):
            if kind == KIND_RUN:
                folder = (run_folders.get(ref) or "") if ref else ""
                folder = folder or explicit_folder
                files = run_files.get(ref, ()) if ref else ()
            elif kind == KIND_CHAT:
                folder = (chat_folders.get(ref) or "") if ref else ""
                folder = folder or explicit_folder
                files = chat_files.get(ref, ()) if ref else ()
            else:
                folder = explicit_folder
                files = chat_files.get(ref, ()) if ref else ()
            if wall.may_tell(
                turn,
                cmap,
                folder=folder,
                title=line,
                files=files,
                snippet=line,
            ):
                kept.append(entry)
        return kept
    except Exception:  # noqa: BLE001 — unsure: none is listed
        log.debug("recent activity: the client wall could not be read", exc_info=True)
        return []


#: Leap 06-a: a REHEARSAL's run line says so instead of its closing words.
REHEARSED_LINE = "(a rehearsal: nothing was changed)"


def _is_rehearsal_run(s: Any) -> bool:
    """Is ``s`` a REHEARSAL's run (its OWN options carry the rehearsal)?
    Never raises."""
    try:
        from ..tools.rehearsal import rehearsal_of  # local import: avoids cycles

        return bool(rehearsal_of(s))
    except Exception:  # noqa: BLE001
        return False


def _scan_run_field(raw: Any, limit: int, *, fallback: str) -> str:
    """Scan a run's task or summary through promptguard before it enters a
    system prompt (C13-A3). Uses ``strict=True`` so scanner faults fail closed
    to ``(withheld)`` rather than leaking raw text, and avoids slicing a
    ``[BLOCKED: ...]`` placeholder mid-bracket."""
    text = str(raw or "")
    if not text:
        return fallback
    try:
        from ..core.promptguard import scan_context

        res = scan_context(text, source="recent project activity", cap=None, strict=True)
        if res.blocked:
            cleaned = " ".join(res.text.split())
            if not cleaned or len(cleaned) > limit:
                return "(withheld)"[:limit]
            return cleaned
    except Exception:  # noqa: BLE001 — fail closed when scanner errors
        return "(withheld)"[:limit]
    return text[:limit]


def run_line(s: Any) -> str:
    """One run's line — THE format both callers used (v1.141.0 parity).

    Leap 06-a: a REHEARSAL's run changed nothing, and its closing words were
    told to "carry on as if it worked" ("Renamed the files."): its line says
    it was a rehearsal and never repeats them, so no chat or run in the
    project takes it as past work."""
    from ..goals.goal_list import shown_task_of

    # H-3: the run's task as the owner is shown it (a goal's try in its
    # goal's words, never its list's fenced items).
    task = _scan_run_field(shown_task_of(s), 80, fallback="")
    if _is_rehearsal_run(s):
        return f"- [rehearsed] {task}: {REHEARSED_LINE}"
    status = getattr(getattr(s, "status", None), "value", getattr(s, "status", ""))
    summary = _scan_run_field(getattr(s, "summary", None), 160, fallback="(no summary)")
    line = f"- [{status}] {task}: {summary}"
    try:
        from ..core.promptguard import scan_context

        if scan_context(f"{task}: {summary}", source="recent project activity", cap=None, strict=True).blocked:
            return f"- [{status}] (withheld): (withheld)"
    except Exception:  # noqa: BLE001 — fail closed when scanner errors
        return f"- [{status}] (withheld): (withheld)"
    return line


def _naive(value: Any) -> datetime:
    if not isinstance(value, datetime):
        return datetime.min
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def age_words(when: Any, now: datetime) -> str:
    """Coarse on purpose (the prompt should not change every minute):
    "within the hour", "N h ago", "N d ago"."""
    then = _naive(when)
    if then == datetime.min:
        return "a while ago"
    secs = max(0.0, (now - then).total_seconds())
    if secs < 3600:
        return "within the hour"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    return f"{int(secs // 86400)} d ago"


def _clean_title(raw: Any) -> str:
    title = " ".join(str(raw or "").split())
    if len(title) > TITLE_CHARS:
        title = title[: TITLE_CHARS - 1].rstrip() + "…"
    return title


def _safe_title(raw: Any, source: str) -> str:
    """The title, or "" when it is empty or reads as an injection."""
    title = _clean_title(raw)
    if not title:
        return ""
    try:
        from ..core.promptguard import scan_context

        if scan_context(title, source=source, cap=None, strict=True).blocked:
            return ""
    except Exception:  # noqa: BLE001 — fail closed when scanner errors
        return ""
    return title


def _withhold_local_only() -> bool:
    try:
        from ..providers.egress import may_recall_local_only_chats

        return not may_recall_local_only_chats()
    except Exception:  # noqa: BLE001 — unsure: keep them home (fail closed)
        return True


def _run_local_only(s: Any) -> bool:
    """Is this run row LOCAL ONLY (``options_json.local_only``, v1.332.0)?
    The orchestrator's own reading (never raises)."""
    from ..agents.orchestrator import session_local_only

    return session_local_only(s)


def _chat_rows(engine: Any, project_id: str, exclude: str) -> list[tuple[str, Any, Any, Any]]:
    from ..core.models import ChatThreadRecord as T, chat_surface_only

    with session_scope(engine) as db:
        stmt = (
            select(T.id, T.title, T.updated_at, T.setup_json)
            .where(T.project_id == project_id)
            .where(chat_surface_only(T.surface))
            .where(T.archived_at.is_(None))  # type: ignore[union-attr]
            .order_by(T.updated_at.desc(), literal_column("rowid").desc())  # type: ignore[attr-defined]
            .limit(OTHERS_MAX + 1)
        )
        rows = list(db.exec(stmt))
    return [(str(t), title, u, s) for t, title, u, s in rows if str(t) != exclude][:OTHERS_MAX]


def extra_entries(
    engine: Any, project_id: str, *, platform: Any = None, exclude_thread: str = "",
    now: datetime | None = None, told: Any = None,
) -> list[tuple[datetime, str]]:
    """``[(when, line)]`` for the project's recent chats and coding sessions
    (never runs); with ``told``, only those it says yes to (module
    docstring). Never raises."""
    pid = str(project_id or "")
    if not pid or engine is None:
        return []
    exclude = str(exclude_thread or "")
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    withhold = _withhold_local_only()
    out: list[tuple[datetime, str]] = []
    asked: list[tuple[str, str, str, str]] = []  # one per line in ``out``, for ``told``
    try:
        from ..providers.egress import setup_local_only_or_unread

        for _tid, title, updated, setup in _chat_rows(engine, pid, exclude):
            # H-17: a saved setup that cannot be parsed is withheld too.
            if withhold and setup_local_only_or_unread(setup or ""):
                continue
            words = _safe_title(title, "chat title") or ""
            if not words:
                continue
            line = f"- [{KIND_CHAT}] {words} · {age_words(updated, now)}"
            out.append((_naive(updated), line))
            asked.append((KIND_CHAT, str(_tid), "", line))
    except Exception:  # noqa: BLE001 — the chats are extra; the runs stand
        log.debug("recent chats for the project could not be read", exc_info=True)
    try:
        from .coding_sessions import for_project

        rows = for_project(
            engine, pid, platform=platform, scan=RECENT_SCAN, limit=OTHERS_MAX + 1,
            with_state=False,
        )
        kept = 0
        for r in rows:
            if r["id"] == exclude or kept >= OTHERS_MAX:
                continue
            # v1.414.0 review: a Pi / OpenCode session may run on a local
            # model (coding_sessions.VENDOR_TOOLS) — kept home the same way.
            if withhold and (r.get("local_only") or r.get("_may_stay_local")):
                continue
            words = _safe_title(r.get("title"), "coding session title")
            if not words:
                continue
            kind = f"{KIND_CODING} · {r['tool']}" if r.get("tool") else KIND_CODING
            line = f"- [{kind}] {words} · {age_words(r.get('_updated'), now)}"
            out.append((_naive(r.get("_updated")), line))
            asked.append((KIND_CODING, str(r.get("id") or ""), str(r.get("folder") or ""), line))
            kept += 1
    except Exception:  # noqa: BLE001
        log.debug("recent coding sessions for the project could not be read", exc_info=True)
    if told is not None:
        return _told_only(told, out, asked)
    return _wall_only(engine, out, asked)


def recent_lines(
    engine: Any,
    project_id: str,
    runs: Iterable[Any],
    *,
    platform: Any = None,
    exclude_thread: str = "",
    now: datetime | None = None,
    told: Any = None,
) -> list[str]:
    """The block's lines, newest first: ``runs`` (the caller's ``Session``
    rows, newest first, at most :data:`RUNS_MAX`) merged with the project's
    recent chats and coding sessions, at most :data:`RECENT_MAX`. With no
    chats and no coding sessions this is exactly ``[run_line(s) for s in
    runs]``. With ``told``, only the lines it says yes to (module
    docstring)."""
    run_list = list(runs)
    # v1.414.0 review: a run switched to LOCAL ONLY keeps its task and summary
    # (far more than a title) home from work that leaves this network — the
    # same rule as a local-only chat or coding session. Every other run's line
    # is unchanged (byte-identical).
    if any(_run_local_only(s) for s in run_list) and _withhold_local_only():
        run_list = [s for s in run_list if not _run_local_only(s)]
    def _raw_run_text(s: Any, line: str) -> str:
        from ..goals.goal_list import shown_task_of

        parts = [line, str(shown_task_of(s) or ""), str(getattr(s, "summary", "") or "")]
        return " ".join(p for p in parts if p)

    base = [(_naive(getattr(s, "created_at", None)), run_line(s)) for s in run_list]
    if told is not None:
        base = _told_only(told, base, [
            (KIND_RUN, str(getattr(s, "id", "") or ""), "", _raw_run_text(s, line))
            for s, (_when, line) in zip(run_list, base)
        ])
    else:
        base = _wall_only(engine, base, [
            (
                KIND_RUN,
                str(getattr(s, "id", "") or ""),
                str(getattr(s, "workspace_path", "") or ""),
                _raw_run_text(s, line),
            )
            for s, (_when, line) in zip(run_list, base)
        ])
    extras = extra_entries(
        engine, project_id, platform=platform, exclude_thread=exclude_thread, now=now,
        **({"told": told} if told is not None else {}),
    )
    if not extras:
        return [line for _when, line in base]
    merged = base + extras
    # Stable: equal times keep runs before the others, each in its own order.
    merged.sort(key=lambda pair: pair[0], reverse=True)
    return [line for _when, line in merged[:RECENT_MAX]]


class ProjectNotFound(LookupError):
    """No project with that id."""


def open_items_on_screen(platform: Any, project_id: str) -> dict[str, Any]:
    """THE OWNER'S SCREEN ONLY (next leaps 04-c, ``GET
    /projects/{id}/open-items``): the open items of the project's folder (and
    the folders under it), each folder as a new chat's card there reads it
    (``workmap/standing.under``). Never part of :func:`recent_lines`: what a
    chat or run in the project is told is unchanged (a test pins it).
    ``{folder, where_things_stand}``; a failed read is ``unreadable`` with
    its words. Raises :class:`ProjectNotFound`. BLOCKING."""
    from ..core.models import Project
    from ..workmap import standing

    engine = getattr(platform, "engine", None)
    try:
        if engine is None:
            raise RuntimeError("there is no record")
        with session_scope(engine) as db:
            project = db.get(Project, str(project_id or ""))
            if project is None:
                raise ProjectNotFound(str(project_id or ""))
            root = str(project.root or "").strip()
    except ProjectNotFound:
        raise
    except Exception:  # noqa: BLE001 — said in words, never "nothing here"
        log.info("project open items: the project could not be read", exc_info=True)
        return {"folder": "", "where_things_stand": standing.unreadable()}
    return {"folder": root, "where_things_stand": standing.under(platform, [root] if root else ())}


__all__ = [
    "KIND_CHAT",
    "KIND_CODING",
    "OTHERS_MAX",
    "RECENT_MAX",
    "RUNS_MAX",
    "ProjectNotFound",
    "age_words",
    "extra_entries",
    "open_items_on_screen",
    "recent_lines",
    "run_line",
]
