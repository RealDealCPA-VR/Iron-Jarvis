"""Chats other apps report through Iron Jarvis's connector (v1.528.0).

Claude desktop keeps its Chat-tab conversations on claude.ai, not on this PC,
so Iron Jarvis cannot read them. Instead, once the owner connects Claude
desktop (``mcpserver/apps.py``), Claude records each chat itself through the
``chat_record`` tool (``workmap/connector_tools.py``), and the record lands
here. Codex can report the same way; its report adds a summary to the Codex
chat already read from Codex's own files.

THE RULES THIS MODULE KEEPS

* The app is the KEY's, never the model's: :func:`record` takes it from the
  grant the call came in on (``ToolContext.session_id`` is ``mcp:app:<app>``).
* Everything here is model-written by another app: bounded, one line where a
  line is wanted, and DATA wherever it is read back. It reaches a prompt only
  through the work record's lines (``workmap/block.py``), which promptguard
  scans; it reaches the screen only as text.
* Paths are kept only when absolute, never opened, and kept where they REALLY
  are on this PC (H-37: an 8.3 name, a junction or a link resolved, so the
  wall's text compare sees the folder itself), unless the spelling as
  written is a client's on the client list as recorded and the real one is
  not (H-37 review: ``_paths``); another computer's path is never looked up.
* A second report of the same chat updates its row (the app's own chat id
  when given, else the title's key on the same day), so a chat reported at
  each pause is one row.
* Nothing is ever deleted here by a report. The owner's Disconnect leaves the
  rows; ``forget_app`` removes them only when the owner asks.

BLOCKING (SQLite): every caller is off the event loop.
"""

from __future__ import annotations

import json
import re
import threading
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import select

from ..core.db import session_scope, storable_text
from ..core.ids import new_id, utcnow
from . import keys
from .models import ReportedChat

log = logging.getLogger(__name__)

APP_CLAUDE = "claude-desktop"
APP_CODEX = "codex"
#: v1.530.0: Claude Code itself; like Codex, its report only adds a summary
#: to the Claude Code chat it belongs to.
APP_CLAUDE_CODE = "claude-code"
APPS: tuple[str, ...] = (APP_CLAUDE, APP_CODEX, APP_CLAUDE_CODE)
APP_LABELS = {APP_CLAUDE: "Claude desktop", APP_CODEX: "Codex", APP_CLAUDE_CODE: "Claude Code"}

TITLE_CHARS = 120
SUMMARY_CHARS = 1200
LINK_CHARS = 500
CHAT_ID_CHARS = 200
FOLDERS_MAX = 5
FILES_MAX = 20
PATH_CHARS = 1000
#: Next leaps 44-c: the tasks one chat may name (``tasks``), and the longest
#: id kept. A repeat report adds to them; the newest :data:`TASKS_MAX` stay.
TASKS_MAX = 20
TASK_ID_CHARS = 80

#: The session id an app's calls carry (``mcpserver.server.harness_session_id``
#: of ``app:<app>``).
SESSION_PREFIX = "mcp:app:"

NO_TITLE = "Say what the chat was about (title)."
NOT_AN_APP = "Only a connected app can record a chat here."
#: Next leaps 44-c: what ``chat_record`` says about the tasks it was given.
LINKED = "Linked it to the {what} {ids} in Iron Jarvis."
NOT_LINKED = "Not linked: {ids} ({which} not a task {label} handed Iron Jarvis)."
#: H-37: a task is linked to the ONE chat that asked for it; another chat of
#: the same app naming it is told so.
ASKED_ELSEWHERE = "Not linked: {ids} (another {label} chat asked for it)."

#: One report at a time: a report reads its row, checks the tasks it names
#: and writes the row back under this lock (and in one transaction), so two
#: reports of one chat never make two rows or lose each other's tasks.
_RECORD_LOCK = threading.Lock()

_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/]{1,2}[^\\/])")
_SPACES = re.compile(r"\s+")
_LINK = re.compile(r"^https://[^\s]+$")


def app_of_session(session_id: Any) -> str:
    """The connected app a tool call came from, or "" (not an app's call)."""
    text = str(session_id or "")
    if not text.startswith(SESSION_PREFIX):
        return ""
    app = text[len(SESSION_PREFIX):]
    return app if app in APPS else ""


def _line(text: Any, cap: int) -> str:
    return storable_text(_SPACES.sub(" ", str(text or "")).strip())[:cap]


def _lines(text: Any, cap: int) -> str:
    """Plain text with its line breaks, blank runs folded, cut at ``cap``."""
    rows = [_SPACES.sub(" ", r).strip() for r in str(text or "").replace("\r", "\n").split("\n")]
    out = "\n".join(r for r in rows if r)
    return storable_text(out)[:cap]


def _paths(value: Any, most: int, cmap: Any = None) -> list[str]:
    """The folders or files a report names, each kept where it REALLY is
    (H-37, ``clients.real.kept_spelling``: an app on this PC may name a
    client's folder by its 8.3 short name, a junction or a link), unless the
    spelling as written is a client's on the client list as recorded
    (``cmap``) and the real one is not: then as written, so the owner's own
    walls (text) still see whose it is (H-37 review). A path of another
    computer is never looked up: kept as written, and the wall another app
    meets holds that chat back (``lookup.Reader.told``). A relative path is
    dropped ("~/…" is the home folder's)."""
    from .clients import real

    out: list[str] = []
    seen: set[str] = set()
    for item in value if isinstance(value, list) else []:
        path = _line(item, PATH_CHARS)
        if not path:
            continue
        where = real.kept_spelling(path, cmap)
        if where and len(where) <= PATH_CHARS:
            path = where  # where it really is ("~/…" filled in too)
        elif not _ABSOLUTE.match(path):
            continue  # relative: no folder to read it in
        # else another computer's (or unreadable): as written, never looked up
        key = keys.folder_key(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
        if len(out) >= most:
            break
    return out


#: v1.532.0: how much of an app's text is looked at before it is masked.
_MASK_SCAN = 16000


def masked(text: Any) -> str:
    """v1.532.0 (fourth review OT2): an app's text with every secret-looking
    value masked (``keys.mask_line``), BEFORE it is cut. The ONE helper for
    the title, summary and link :func:`record` keeps, the key
    :func:`key_for_args` computes for an Undo, and the arguments the ledger
    keeps (``connector_tools.ChatRecordTool.redact_args``)."""
    return keys.mask_line(str(text or "")[:_MASK_SCAN]) if text else ""


def _title(args: dict[str, Any]) -> str:
    return _line(masked(args.get("title")), TITLE_CHARS)


def masked_args(args: Any) -> dict[str, Any]:
    """A copy of a ``chat_record`` call's arguments with every text masked."""
    out: dict[str, Any] = {}
    for k, v in (args or {}).items() if isinstance(args, dict) else ():
        if isinstance(v, str):
            out[k] = masked(v)
        elif isinstance(v, list):
            out[k] = [masked(x) if isinstance(x, str) else x for x in v]
        else:
            out[k] = v
    return out


def chat_key(app: str, title: str, chat_id: str, when: datetime) -> str:
    """What makes two reports one chat. v1.532.0 (fourth review MS9): the
    title's own words in any letters (Unicode, case-folded), else its folded
    text, so "Отчёт 2024" and "План 2024" are two chats."""
    if chat_id:
        return f"id:{chat_id}"
    folded = title.casefold()
    words = " ".join(re.findall(r"\w+", folded))[:80] or " ".join(folded.split())[:80]
    return f"day:{when.date().isoformat()}:{words}"


def key_for_args(app: str, args: dict[str, Any], *, now: datetime | None = None) -> str:
    """The ``chat_key`` :func:`record` would use for these arguments ("" when
    it would refuse them)."""
    title = _title(args)
    if app not in APPS or not title:
        return ""
    return chat_key(app, title, _line(args.get("chat_id"), CHAT_ID_CHARS), now or utcnow())


_KEPT = ("title", "summary", "folders_json", "files_json", "link", "reports", "created_at", "updated_at",
         "tasks_json")


def snapshot(engine: Any, app: str, key: str) -> dict[str, Any] | None:
    """The stored columns of one reported chat, for an Undo (None = none)."""
    with session_scope(engine) as db:
        row = db.exec(select(ReportedChat).where(ReportedChat.app == app, ReportedChat.chat_key == key)).first()
        if row is None:
            return None
        out = {k: getattr(row, k) for k in _KEPT}
        for k in ("created_at", "updated_at"):
            out[k] = _iso(out[k])
        return {"id": row.id, **out}


def restore(engine: Any, app: str, key: str, before: dict[str, Any] | None) -> str:
    """Undo one report: remove the row it made, or put back the one it
    replaced. Plain words for the Undo's answer."""
    with _RECORD_LOCK, session_scope(engine) as db:
        row = db.exec(select(ReportedChat).where(ReportedChat.app == app, ReportedChat.chat_key == key)).first()
        if before is None:
            if row is not None:
                db.delete(row)
                db.commit()
            return "Removed the recorded chat."
        if row is None:
            row = ReportedChat(id=str(before.get("id") or new_id("rchat")), app=app, chat_key=key)
        for k in _KEPT:
            value = before.get(k)
            if k in ("created_at", "updated_at"):
                value = _at(str(value or "")) or utcnow()
            elif k == "tasks_json" and not isinstance(value, str):
                value = "[]"  # 44-c: an Undo kept before the tasks were
            setattr(row, k, value)
        db.add(row)
        db.commit()
        return "Put the recorded chat back as it was."


def _recorded_map(engine: Any) -> Any:
    """The client list AS RECORDED (text, the owner's own walls' map), for
    :func:`_paths`; None when it cannot be read (then where it really is)."""
    try:
        from .clients import store

        return store.load_map(engine) if engine is not None else None
    except Exception:  # noqa: BLE001 — unreadable: where it really is
        log.debug("reported chats: the client list could not be read", exc_info=True)
        return None


def record(engine: Any, app: str, args: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Keep one reported chat (or update it). Raises ValueError with a plain
    sentence for a call that cannot be kept."""
    if app not in APPS:
        raise ValueError(NOT_AN_APP)
    title = _title(args)
    if not title:
        raise ValueError(NO_TITLE)
    summary = _lines(masked(args.get("summary")), SUMMARY_CHARS)
    cmap = _recorded_map(engine)
    folders = _paths(args.get("folders"), FOLDERS_MAX, cmap)
    files = _paths(args.get("files"), FILES_MAX, cmap)
    link = _line(masked(args.get("link")), LINK_CHARS)
    if link and not _LINK.match(link):
        link = ""  # only a web address: never a file or a program to start
    given_id = _line(args.get("chat_id"), CHAT_ID_CHARS)
    named = task_ids(args.get("tasks"))
    when = now or utcnow()
    key = chat_key(app, title, given_id, when)
    with _RECORD_LOCK, session_scope(engine) as db:
        row = db.exec(
            select(ReportedChat).where(ReportedChat.app == app, ReportedChat.chat_key == key)
        ).first()
        updated = row is not None
        if row is None:
            row = ReportedChat(id=new_id("rchat"), app=app, chat_key=key, created_at=when, reports=0)
        # Next leaps 44-c: only a run THIS app handed in is linked (read in
        # the same transaction the row is written in); a later report adds.
        handed = handed_by(db, app, named)
        # H-37: a task is linked to the ONE chat that asked for it: one
        # another chat of this app already holds is not linked here.
        elsewhere = asked_elsewhere(db, app, handed, row.id)
        linked = [t for t in handed if t not in elsewhere]
        refused = [t for t in named if t not in handed]
        row.tasks_json = json.dumps(merged_tasks(task_list(row.tasks_json), linked), ensure_ascii=True)
        row.title = title
        # A later report with no summary or folders keeps what was said before.
        row.summary = summary or row.summary
        row.folders_json = json.dumps(folders, ensure_ascii=True) if folders else (row.folders_json or "[]")
        row.files_json = json.dumps(files, ensure_ascii=True) if files else (row.files_json or "[]")
        row.link = link or row.link
        row.reports = int(row.reports or 0) + 1
        row.updated_at = when
        db.add(row)
        db.commit()
        db.refresh(row)
        return {**view(row), "updated": updated, "linked": linked, "not_linked": refused,
                "asked_elsewhere": elsewhere}


def task_ids(value: Any) -> list[str]:
    """The task ids a report names: strings only, one line each, at most
    :data:`TASK_ID_CHARS`, each once, at most :data:`TASKS_MAX`."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, str):
            continue
        tid = _line(item, TASK_ID_CHARS)
        if tid and tid not in out:
            out.append(tid)
        if len(out) >= TASKS_MAX:
            break
    return out


def handed_by(db: Any, app: str, ids: list[str]) -> list[str]:
    """The ones among ``ids`` that are runs ``app`` handed Iron Jarvis (their
    origin is ``app:<app>``, written only by ``mcpserver/app_work.start``), in
    the order given. BLOCKING."""
    if not ids or app not in APPS:
        return []
    from ..core.models import Session as RunRow

    have = {str(i) for i in db.exec(
        select(RunRow.id).where(RunRow.id.in_(ids), RunRow.origin == f"app:{app}")  # type: ignore[attr-defined]
    )}
    return [i for i in ids if i in have]


def asked_elsewhere(db: Any, app: str, ids: list[str], own_id: str) -> list[str]:
    """The ones among ``ids`` another reported chat of ``app`` (not the row
    ``own_id``) already names: the chat that asked for each (H-37). BLOCKING."""
    if not ids:
        return []
    from sqlmodel import or_

    held: set[str] = set()
    cond = or_(*[ReportedChat.tasks_json.contains(f'"{t}"') for t in ids])  # type: ignore[union-attr]
    for other in db.exec(select(ReportedChat).where(ReportedChat.app == app, ReportedChat.id != own_id, cond)):
        held.update(t for t in task_list(other.tasks_json) if t in ids)
    return [t for t in ids if t in held]


def task_list(text: Any) -> list[str]:
    """A row's ``tasks_json`` as a list (NULL, a row from before 44-c, or
    anything unreadable is none)."""
    return [t for t in _json_list(text) if t][:TASKS_MAX]


def merged_tasks(before: list[str], added: list[str]) -> list[str]:
    """The tasks a chat names after one more report: what it named before,
    then the new ones, each once; the newest :data:`TASKS_MAX` stay."""
    out = [t for t in before if t not in added] + list(added)
    return out[-TASKS_MAX:]


def linked_words(app: str, linked: list[str], refused: list[str], elsewhere: list[str] | None = None) -> str:
    """What ``chat_record`` adds about the tasks it was given ("" for none)."""
    parts: list[str] = []
    if linked:
        parts.append(LINKED.format(what="task" if len(linked) == 1 else "tasks", ids=", ".join(linked)))
    if refused:
        parts.append(NOT_LINKED.format(ids=", ".join(refused), which="it is" if len(refused) == 1 else "each is",
                                       label=APP_LABELS.get(app, app)))
    if elsewhere:
        parts.append(ASKED_ELSEWHERE.format(ids=", ".join(elsewhere), label=APP_LABELS.get(app, app)))
    return " ".join(parts)


def _json_list(text: Any) -> list[str]:
    try:
        data = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in data if isinstance(x, str)] if isinstance(data, list) else []


def view(row: ReportedChat) -> dict[str, Any]:
    folders = _json_list(row.folders_json)
    return {
        "id": row.id,
        "app": row.app,
        "title": row.title,
        "summary": row.summary,
        "folder": folders[0] if folders else "",
        "folders": folders,
        "files": _json_list(row.files_json),
        "link": row.link,
        "tasks": task_list(row.tasks_json),
        "reports": int(row.reports or 0),
        "started": _iso(row.created_at),
        "ended": _iso(row.updated_at),
    }


def _iso(value: Any) -> str:
    if not isinstance(value, datetime):
        return ""
    v = value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)
    return v.replace(tzinfo=timezone.utc).isoformat()


def rows(engine: Any, app: str | None = None, *, limit: int = 500) -> list[dict[str, Any]]:
    """Reported chats, newest first. A read that fails RAISES (never "none")."""
    with session_scope(engine) as db:
        stmt = select(ReportedChat)
        if app:
            stmt = stmt.where(ReportedChat.app == app)
        stmt = stmt.order_by(ReportedChat.updated_at.desc()).limit(limit)  # type: ignore[attr-defined]
        return [view(r) for r in db.exec(stmt)]


def stats(engine: Any) -> dict[str, dict[str, Any]]:
    """Per app: how many chats it reported and when it last did."""
    out: dict[str, dict[str, Any]] = {a: {"count": 0, "last": ""} for a in APPS}
    with session_scope(engine) as db:
        for app, updated in db.exec(select(ReportedChat.app, ReportedChat.updated_at)):
            if app not in out:
                continue
            out[app]["count"] += 1
            stamp = _iso(updated)
            if stamp > out[app]["last"]:
                out[app]["last"] = stamp
    return out


def _at(iso: str) -> datetime | None:
    try:
        v = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return v if v.tzinfo is None else v.astimezone(timezone.utc).replace(tzinfo=None)


#: A Codex report belongs to the Codex chat in its folder that was going at
#: the time: started at most this long before the chat began is refused, and
#: at most this long after its last line.
CODEX_MATCH_BEFORE = timedelta(minutes=1)
CODEX_MATCH_AFTER = timedelta(minutes=30)


def match_reports(reports: list[dict[str, Any]], chats: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """v1.530.0: :func:`match_codex`'s rule for any coding tool whose chats
    are read from its own files (Codex, Claude Code)."""
    return match_codex(reports, chats)


def folder_keys(folder: Any) -> set[str]:
    """The keys one folder is matched by: as written, and where it really is
    (H-37 review: a report keeps a folder where it really is, while the
    coding tool's own files may keep the junction or 8.3 spelling it ran
    in). Empty for no folder. BLOCKING; never raises."""
    text = str(folder or "")
    if not text:
        return set()
    out = {keys.folder_key(text)}
    try:
        from .clients import real

        where = real.real_path(text)
        if where:
            out.add(keys.folder_key(where))
    except Exception:  # noqa: BLE001 — as written only
        pass
    out.discard("")
    return out


def match_codex(reports: list[dict[str, Any]], chats: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``{codex chat id: report}``: each Codex report given to the ONE Codex
    chat in the same folder whose time it falls in (the nearest end wins). A
    report that matches no chat is not shown anywhere: Codex's own files are
    the record of its chats (a report from a Codex that Iron Jarvis itself
    started matches nothing, because those chats are left out)."""
    out: dict[str, dict[str, Any]] = {}
    seen: dict[str, set[str]] = {}

    def where(folder: Any) -> set[str]:
        text = str(folder or "")
        if text not in seen:
            seen[text] = folder_keys(text)
        return seen[text]

    for rep in reports:
        when = _at(rep.get("ended") or "")
        fkeys = where(rep.get("folder"))
        if when is None or not fkeys:
            continue
        best: tuple[timedelta, str] | None = None
        for chat in chats:
            if not (where(chat.get("folder")) & fkeys):
                continue
            start, end = _at(chat.get("started") or ""), _at(chat.get("ended") or "")
            if start is None or end is None:
                continue
            if not (start - CODEX_MATCH_BEFORE <= when <= end + CODEX_MATCH_AFTER):
                continue
            gap = abs(when - end)
            if best is None or gap < best[0]:
                best = (gap, str(chat.get("id") or ""))
        if best is not None and best[1] and best[1] not in out:
            out[best[1]] = rep
    return out


__all__ = [
    "APPS", "APP_CLAUDE", "APP_CODEX", "APP_LABELS", "FILES_MAX", "FOLDERS_MAX", "SUMMARY_CHARS",
    "TITLE_CHARS", "APP_CLAUDE_CODE", "app_of_session", "chat_key", "match_codex", "match_reports", "record", "rows", "stats", "view",
]
