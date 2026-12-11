"""Reads Iron Jarvis's own records into work rows (v1.491.0).

FIVE SOURCES, each a kind of work that has a folder:

* a CHAT bound to a folder (its ``workspace_dir``, else its project's folder);
* a CODING SESSION in Chat › Code (a Build thread): the folder the user
  picked (``harness/sessions.checkout_of``), or the session's own folder;
* a CODING SESSION in a real tool (Build › Code, ``hosted``): its folder;
* (v1.518.0) a CHAT IN ANOTHER CODING TOOL (Claude Code, Codex), read from
  that tool's own files by ``outside.py``: the one source that is not Iron
  Jarvis's own record, behind its own switch;
* an AGENT RUN the user or a schedule started in a folder (never a helper,
  a mission teammate or a delegated child: those are part of the work that
  started them, and that work has its own row).

A conversation counts as work once Iron Jarvis has REPLIED in it (a chat
that holds only the question just asked is not earlier work, and must never
be listed to its own first turn).

What a row keeps comes from columns and the undo journal only: the title,
the folder, when, how it ended, and the FILES the work wrote (a reply's
``documents``, the journal's created / changed files). No file on disk is
opened, no model is called, and a transcript is read only for its roles and
``documents`` lists.

Each source answers CANDIDATES: ``(id, stamp, build)``. The stamp is cheap
(columns of the listing read, plus one grouped count of the journal);
``build`` is called only for a row whose stamp changed since the record was
last built, and answers ``None`` for a source row that is gone or is not
work yet. BLOCKING (SQLite); every caller is off the event loop.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable

from sqlalchemy import func, inspect, literal_column, or_
from sqlmodel import select

from ..core.db import storable_text
from ..core.models import BUILD_SURFACE, AgentRun, ChatThreadRecord, Project, UndoJournal
from ..core.models import Session as RunRow
from . import keys
from . import outside
from .models import KIND_CHAT, KIND_CODE, KIND_HANDED, KIND_OUTSIDE, KIND_RUN, KIND_TOOL_CODE

log = logging.getLogger(__name__)

#: Files kept on one row, newest first (the count stays honest in
#: ``files_total``).
FILES_MAX = 40
TITLE_CHARS = 120
NOTE_CHARS = 240
#: Newest source rows looked at per kind. A row past the bound keeps its work
#: row until its source is really gone (``source_exists``).
SCAN_MAX = 20000
RUN_SCAN_MAX = 20000
#: Journal rows read for one piece of work.
JOURNAL_MAX = 2000
#: A piece of work never given a title.
UNTITLED = "(no title)"

_IN_CHUNK = 400


@dataclass
class Candidate:
    id: str
    kind: str
    ref: str
    stamp: str
    #: ``build(db) -> {column: value}`` for the row (without id/kind/ref/
    #: stamp), or None when the source is gone or is not work yet.
    build: Callable[[Any], "dict[str, Any] | None"]


def _naive(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value: Any) -> str:
    v = _naive(value)
    return v.isoformat() if v is not None else ""


def _one_line(text: Any, cap: int) -> str:
    # v1.532.0 (fourth review OT2): masked before it is cut (``keys.clean_line``).
    return keys.clean_line(text, cap)


def _json(text: Any) -> Any:
    try:
        return json.loads(text or "")
    except (TypeError, ValueError):
        return None


def _files_value(pairs: list[tuple[str, str]]) -> tuple[str, int]:
    """``[(path, how)]`` (oldest first) → the JSON kept (NEWEST first) and the
    honest total. A path listed twice is kept once; "made" wins over
    "changed". ASCII JSON: a path can hold a character SQLite cannot store."""
    shown: dict[str, str] = {}
    hows: dict[str, str] = {}
    for path, how in pairs:
        p = str(path or "").strip()
        key = keys.folder_key(p)
        if not key:
            continue
        shown.setdefault(key, p)
        if how == "made" or key not in hows:
            hows[key] = how
    order: list[str] = []
    seen: set[str] = set()
    for path, _how in reversed(pairs):
        key = keys.folder_key(str(path or "").strip())
        if key and key not in seen:
            seen.add(key)
            order.append(key)
    out = [{"path": shown[key], "how": hows[key]} for key in order]
    return json.dumps(out[:FILES_MAX], ensure_ascii=True), len(out)


_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|[\\/])")


def _under(base: str, path: str) -> str:
    """``path`` as a whole path: the journal keeps a file inside the working
    folder by its path FROM that folder. Text only."""
    p = str(path or "").strip()
    if not p or not base or _ABSOLUTE.match(p):
        return p
    sep = "\\" if "\\" in base else "/"
    return base.rstrip("\\/") + sep + p


def journal_files(db: Any, session_id: str, base: str = "") -> list[tuple[str, str]]:
    """The files the undo journal says ``session_id`` made or changed, oldest
    first, as ``[(path, "made" | "changed")]`` (a path the journal kept
    relative is put under ``base``, the work's own folder). A change that was
    undone is left out. The journal's own readers (``agents/outcome``) decode
    each row, so this and a run's receipt can never disagree about a kind."""
    from ..agents import outcome as _o

    J = UndoJournal
    stmt = (
        select(J.kind, J.pre_inline, J.applied_at)
        .where(J.session_id == session_id)
        .order_by(J.created_at, literal_column("rowid"))  # type: ignore[arg-type]
        .limit(JOURNAL_MAX)
    )
    out: list[tuple[str, str]] = []
    for kind, pre_inline, applied_at in db.exec(stmt):
        if applied_at is not None:
            continue
        row = SimpleNamespace(pre_inline=pre_inline, kind=kind)
        if kind == _o._CREATED_MANY_KIND:
            out += [(p, "made") for p in _o._envelope_paths(row)]
        elif kind == _o._PATCH_KIND:
            made, edited = _o._patch_paths(row)
            out += [(p, "made") for p in made]
            out += [(p, "changed") for p in edited]
        elif kind == _o._CREATED_KIND:
            out.append((_o._envelope_path(row), "made"))
        elif kind == _o._CHANGED_KIND:
            out.append((_o._envelope_path(row), "changed"))
    return [(_under(base, p), how) for p, how in out if str(p or "").strip()]


def journal_counts(db: Any) -> dict[str, tuple[int, int]]:
    """``{session id: (journal rows, undone rows)}`` in ONE grouped read: part
    of a row's stamp, so a file written or undone AFTER the work ended still
    rebuilds its row."""
    J = UndoJournal
    stmt = select(J.session_id, func.count(), func.count(J.applied_at)).group_by(J.session_id)
    return {str(sid): (int(n or 0), int(u or 0)) for sid, n, u in db.exec(stmt)}


def replied_and_files(messages_json: Any) -> tuple[bool, list[tuple[str, str]]]:
    """``(has Iron Jarvis replied?, [(path, "wrote")])``: the files a
    conversation's replies list as written (each reply's ``documents``),
    oldest first."""
    data = _json(messages_json)
    replied = False
    out: list[tuple[str, str]] = []
    if not isinstance(data, list):
        return False, out
    for m in data:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "assistant":
            replied = True
        docs = m.get("documents")
        if isinstance(docs, list):
            out += [(d, "wrote") for d in docs if isinstance(d, str) and d.strip()]
    return replied, out


def _project_roots(db: Any) -> dict[str, str]:
    return {
        str(p.id): str(p.root or "").strip()
        for p in db.exec(select(Project))
        if str(p.root or "").strip()
    }


# --------------------------------------------------------------------------- #
# chats and Chat › Code sessions (one table)
# --------------------------------------------------------------------------- #
def thread_candidates(db: Any, roots: dict[str, str],
                      journal: dict[str, tuple[int, int]]) -> tuple[list[Candidate], bool]:
    """``(candidates, complete)``; ``complete`` is False when the listing hit
    its bound (a row past it is then removed only once its source is gone)."""
    from ..harness.council_hosts import is_hidden
    from ..harness.sessions import NEW_SESSION_TITLE, checkout_of, folder_of
    from ..providers.egress import setup_local_only_or_unread

    T = ChatThreadRecord
    stmt = (
        select(T.id, T.updated_at, T.surface, T.setup_json, T.project_id, T.archived_at,
               T.owner, T.title)
        .order_by(T.updated_at.desc(), literal_column("rowid").desc())  # type: ignore[attr-defined]
        .limit(SCAN_MAX)
    )
    rows = list(db.exec(stmt))
    out: list[Candidate] = []
    for tid, updated, surface, setup_json, project_id, archived, owner, title in rows:
        if str(owner or "") == "daemon":
            continue  # a phone conversation: no folder of its own
        build_thread = str(surface or "") == BUILD_SURFACE
        row = SimpleNamespace(setup_json=setup_json or "")
        if build_thread and is_hidden(row):
            # Next leaps 23-c (review 1): a council's hidden host is no
            # session of the user's (its council is in the Build › Code
            # session that asked for it).
            continue
        works_in = str(folder_of(row) or "").strip()
        if build_thread:
            folder = checkout_of(row) or works_in
        else:
            folder = works_in or roots.get(str(project_id or ""), "")
        folder = str(folder or "").strip()
        if not folder:
            continue
        # H-17: a saved setup that cannot be parsed is Local only (fail
        # closed): its title and recap are never told to work off this PC.
        local = bool(setup_local_only_or_unread(setup_json or ""))
        kind = KIND_CODE if build_thread else KIND_CHAT
        ref = str(tid)
        is_archived = archived is not None
        jn = journal.get(f"build:{ref}", (0, 0)) if build_thread else (0, 0)
        # The title is part of the stamp: a coding session's rename does not
        # move ``updated_at``. v1.532.0: the CLEANED title, so no secret sits
        # in the stamp column.
        stamp = (
            f"{_iso(updated)}|{folder}|{int(local)}|{int(is_archived)}|{jn[0]}.{jn[1]}"
            f"|{keys.clean_line(title, TITLE_CHARS)}"
        )

        def build(db2: Any, *, ref=ref, kind=kind, folder=folder, local=local,
                  project_id=project_id, updated=updated, works_in=works_in,
                  is_archived=is_archived) -> "dict[str, Any] | None":
            got = db2.exec(
                select(T.title, T.messages_json, T.created_at).where(T.id == ref)
            ).first()
            if not got:
                return None  # deleted since it was listed
            title2, messages_json, created = got
            replied, pairs = replied_and_files(messages_json)
            if not replied:
                return None  # only a question so far: not earlier work yet
            if kind == KIND_CODE:
                pairs = journal_files(db2, f"build:{ref}", works_in or folder) + pairs
            files_json, total = _files_value(pairs)
            words = _one_line(title2, TITLE_CHARS)
            if kind == KIND_CODE and words == NEW_SESSION_TITLE:
                words = ""
            return {
                "title": words or UNTITLED,
                "folder": storable_text(folder),
                "folder_key": storable_text(keys.folder_key(folder)),
                "project_id": str(project_id) if project_id else None,
                "local_only": local,
                "archived": is_archived,
                "files_json": files_json,
                "files_total": total,
                "started_at": _naive(created),
                "updated_at": _naive(updated) or _now(),
            }

        out.append(Candidate(f"{kind}:{ref}", kind, ref, stamp, build))
    return out, len(rows) < SCAN_MAX


# --------------------------------------------------------------------------- #
# Build › Code sessions (the real coding tools)
# --------------------------------------------------------------------------- #
def _hosted_table(db: Any) -> bool:
    """Does the Build › Code table exist? (An install that never opened that
    view has none; that is "no rows", not a read that failed.)"""
    return bool(inspect(db.get_bind()).has_table("hostedsessionrecord"))


def hosted_candidates(db: Any) -> tuple[list[Candidate], bool]:
    try:
        from ..hosted.models import HostedSessionRecord as H
        from ..hosted.words import LABELS
        from ..projects.coding_sessions import VENDOR_TOOLS
    except Exception:  # noqa: BLE001 — no Build › Code view in this build
        return [], True
    if not _hosted_table(db):
        return [], True
    stmt = (
        select(H.id, H.harness, H.folder, H.title, H.updated_at, H.created_at, H.handed_from,
               H.archived_at, H.harness_session_id, H.git_json)
        .order_by(H.updated_at.desc(), literal_column("rowid").desc())  # type: ignore[attr-defined]
        .limit(SCAN_MAX)
    )
    rows = list(db.exec(stmt))  # a read that fails RAISES: never "no rows"
    from ..hosted.session_git import checkout_from

    out: list[Candidate] = []
    for sid, harness, folder, title, updated, created, handed_from, archived, tool_sid, git_json in rows:
        # 22-b: a session on its own branch is work in the folder the user
        # PICKED, never in its own copy of it.
        folder = checkout_from(folder, git_json).strip()
        if not folder or str(handed_from or "").strip():
            continue  # no folder yet, or a helper another session started
        if not str(tool_sid or "").strip():
            continue  # the tool has not answered yet: not earlier work
        ref = str(sid)
        tool = LABELS.get(str(harness or ""), str(harness or ""))
        words = _one_line(title, TITLE_CHARS) or UNTITLED
        keep_home = str(harness or "") not in VENDOR_TOOLS
        is_archived = archived is not None
        stamp = f"{_iso(updated)}|{folder}|{int(is_archived)}|{words}"

        def build(_db: Any, *, folder=folder, tool=tool, words=words, keep_home=keep_home,
                  updated=updated, created=created, is_archived=is_archived) -> dict[str, Any]:
            return {
                "title": words,
                "folder": storable_text(folder),
                "folder_key": storable_text(keys.folder_key(folder)),
                "tool": tool,
                "keep_home": keep_home,
                "archived": is_archived,
                "started_at": _naive(created),
                "updated_at": _naive(updated) or _now(),
            }

        out.append(Candidate(f"{KIND_TOOL_CODE}:{ref}", KIND_TOOL_CODE, ref, stamp, build))
    return out, len(rows) < SCAN_MAX


# --------------------------------------------------------------------------- #
# agent runs
# --------------------------------------------------------------------------- #
def _part_of_other_work() -> list[str]:
    """Origins of runs that are a PART of another piece of work."""
    out = []
    try:
        from ..harness.helpers import HELPER_ORIGIN

        out.append(HELPER_ORIGIN)
    except Exception:  # noqa: BLE001
        out.append("job:build-helper")
    try:
        from ..agents.team import MISSION_MEMBER_ORIGIN

        out.append(MISSION_MEMBER_ORIGIN)
    except Exception:  # noqa: BLE001
        out.append("job:mission-member")
    return out


def _child_sessions(db: Any, ids: list[str]) -> set[str]:
    """The sessions among ``ids`` whose run was started BY another run."""
    out: set[str] = set()
    for i in range(0, len(ids), _IN_CHUNK):
        chunk = ids[i : i + _IN_CHUNK]
        stmt = (
            select(AgentRun.session_id)
            .where(AgentRun.parent_id.is_not(None))  # type: ignore[union-attr]
            .where(AgentRun.session_id.in_(chunk))  # type: ignore[attr-defined]
        )
        out.update(str(s) for s in db.exec(stmt))
    return out


def run_candidates(db: Any, roots: dict[str, str], home: Any,
                   journal: dict[str, tuple[int, int]]) -> tuple[list[Candidate], bool]:
    from ..tools.rehearsal import REHEARSAL_OPTION

    S = RunRow
    skip = _part_of_other_work()
    stmt = (
        select(S.id, S.status, S.created_at, S.finished_at, S.workspace_path, S.project_id,
               S.origin, S.outcome, S.options_json)
        # Helpers and teammates are left out IN the query, so they never use
        # up the bound.
        .where(or_(S.origin.is_(None), S.origin.not_in(skip)))  # type: ignore[union-attr]
        .order_by(S.created_at.desc(), literal_column("rowid").desc())  # type: ignore[attr-defined]
        .limit(RUN_SCAN_MAX)
    )
    rows = list(db.exec(stmt))
    own_base = keys.folder_key(str(home) + "/workspaces") if home else ""
    kept: list[tuple[Any, ...]] = []
    for row in rows:
        _sid, _status, _created, _finished, ws, project_id, _origin, _outcome, _opts = row
        ws = str(ws or "").strip()
        if ws and not (own_base and keys.inside(keys.folder_key(ws), own_base)):
            folder = ws
        else:
            folder = roots.get(str(project_id or ""), "")
        if not folder:
            continue  # ran in a scratch folder of its own, in no project
        kept.append((*row, folder, ws or folder))
    children = _child_sessions(db, [str(r[0]) for r in kept]) if kept else set()
    out: list[Candidate] = []
    for sid, status, created, finished, _ws, project_id, origin, outcome, opts, folder, base in kept:
        ref = str(sid)
        if ref in children:
            continue
        status_word = str(getattr(status, "value", status) or "")
        options = _json(opts)
        if isinstance(options, dict) and str(options.get(REHEARSAL_OPTION) or "").strip():
            # Leap 06-a: a REHEARSAL changed nothing, and its closing words
            # were told to "carry on as if it worked": it is no piece of work
            # done, so the work record (every chat's memory of past work, the
            # recaps) never holds it. Its report lives on its own card.
            continue
        local = isinstance(options, dict) and options.get("local_only") is True
        jn = journal.get(ref, (0, 0))
        stamp = f"{status_word}|{_iso(finished)}|{outcome or ''}|{folder}|{int(local)}|{jn[0]}.{jn[1]}"

        def build(db2: Any, *, ref=ref, folder=folder, project_id=project_id, origin=origin,
                  outcome=outcome, status_word=status_word, local=local, created=created,
                  finished=finished, base=base) -> "dict[str, Any] | None":
            got = db2.exec(select(S.task, S.summary).where(S.id == ref)).first()
            if not got:
                return None  # deleted since it was listed
            task, summary = got
            from ..goals.goal_list import shown_task

            task = shown_task(task, origin)  # H-3: the owner's words, never a list block
            files_json, total = _files_value(journal_files(db2, ref, base))
            first_line = str(task or "").strip().splitlines()[0] if str(task or "").strip() else ""
            ended = str(outcome or "") or (
                status_word if status_word in ("completed", "failed", "cancelled") else ""
            )
            return {
                "title": _one_line(first_line, TITLE_CHARS) or UNTITLED,
                "folder": storable_text(folder),
                "folder_key": storable_text(keys.folder_key(folder)),
                "project_id": str(project_id) if project_id else None,
                "origin": str(origin or ""),
                "outcome": ended,
                "local_only": local,
                "files_json": files_json,
                "files_total": total,
                "note": _one_line(summary, NOTE_CHARS),
                "started_at": _naive(created),
                "updated_at": _naive(finished) or _naive(created) or _now(),
            }

        out.append(Candidate(f"{KIND_RUN}:{ref}", KIND_RUN, ref, stamp, build))
    return out, len(rows) < RUN_SCAN_MAX


def _handed_table(db: Any) -> bool:
    try:
        return bool(inspect(db.get_bind()).has_table("handoverrecord"))
    except Exception:  # noqa: BLE001
        return False


#: The work record's outcome words a run's ending reads as (the run's status,
#: then its ``Session.outcome`` verdict when it completed: ``agents/outcome.
#: run_ending``'s reading).
_HANDED_VERDICTS = ("completed_with_failures", "needs_you", "did_nothing")
#: How a hand-over ended, said in its row's note, by that outcome word.
#: ``{where}`` is "there" (sent from here) or "here" (taken here).
_HANDED_ENDED = {
    "completed": "it finished {where}",
    "completed_with_failures": "it finished {where}, but part of it failed",
    "needs_you": "it finished {where}, but part of it waited for an OK nobody gave",
    "did_nothing": "it finished {where} without doing anything",
    "failed": "it failed {where}",
    "cancelled": "it was stopped {where}",
}
#: A sent chat that ended with no answer, by its row's ``outcome``
#: (``agents/hand_over``: NOT_SENT, INTERRUPTED, NOT_REPORTED).
_HANDED_NO_ANSWER = {
    "not sent": ("failed", "it was not sent"),
    "interrupted": ("failed", "Iron Jarvis closed while it was being sent"),
    "not reported": ("", "no result has come back from {peer}"),
}


def _handed_ending(status: str, verdict: str) -> str:
    """One run's ending as a work record outcome word ("" while it runs).
    Pure."""
    if status == "completed":
        return verdict if verdict in _HANDED_VERDICTS else "completed"
    return status if status in ("failed", "cancelled") else ""


def _handed_out_ending(state: str, said: str, peer: str) -> tuple[str, str]:
    """``(outcome, how it ended)`` of a chat sent from here, from ITS row:
    the other computer's own word for how its run ended (``task_door.
    REPLY_OUTCOMES``, kept by ``hand_over.note_back``), never the row's state
    alone. Pure."""
    from ..agents.task_door import _WIRE_ENDING

    if state == "back":
        pair = _WIRE_ENDING.get(said)
        if pair is None:
            return "", "an answer came back"
        ended = _handed_ending(*pair)
        return ended, _HANDED_ENDED[ended].format(where="there") + "; the result came back"
    if state == "failed":
        outcome, words = _HANDED_NO_ANSWER.get(said, ("failed", "it was not sent"))
        return outcome, words.format(peer=peer)
    return "", f"still working on {peer}"


def _handed_runs(db: Any, ids: list[str]) -> dict[str, tuple[str, str]]:
    """``{session id: (status, verdict)}`` of the runs hand-overs taken here
    started, in one read per chunk."""
    out: dict[str, tuple[str, str]] = {}
    for i in range(0, len(ids), _IN_CHUNK):
        stmt = select(RunRow.id, RunRow.status, RunRow.outcome).where(  # type: ignore[attr-defined]
            RunRow.id.in_(ids[i : i + _IN_CHUNK])  # type: ignore[attr-defined]
        )
        for sid, status, verdict in db.exec(stmt):
            out[str(sid)] = (str(getattr(status, "value", status) or ""), str(verdict or ""))
    return out


def handed_candidates(db: Any) -> tuple[list[Candidate], bool]:
    """Next leaps 41-c: one row per chat handed to or from a paired computer
    (the newest hand-over of that chat), read from
    ``peers.models.HandOverRecord``. ``ref`` is the chat on this computer.
    Its outcome is how the work ended: a sent chat's, as the other computer
    said (:func:`_handed_out_ending`); a taken chat's, its run's status and
    verdict here, which are in the row's stamp so the row follows the run."""
    if not _handed_table(db):
        return [], True
    from ..peers.models import HandOverRecord as H

    rows = list(db.exec(
        select(H).order_by(H.updated_at.desc()).limit(SCAN_MAX)  # type: ignore[attr-defined]
    ))
    runs = _handed_runs(db, sorted({str(r.session_id) for r in rows if r.direction == "in" and r.session_id}))
    out: list[Candidate] = []
    seen: set[str] = set()
    for rec in rows:
        ref = str(rec.chat_id or "")
        if not ref or ref in seen:
            continue
        seen.add(ref)
        rid, direction, peer = str(rec.id), str(rec.direction), str(rec.peer_name or "")
        run_now = runs.get(str(rec.session_id or ""), ("", ""))
        stamp = (f"{rid}|{rec.state}|{_iso(rec.updated_at)}|{rec.session_id or ''}|{rec.outcome or ''}"
                 f"|{run_now[0]}|{run_now[1]}")

        def build(db2: Any, *, rid=rid, direction=direction, peer=peer) -> "dict[str, Any] | None":
            got = db2.get(H, rid)
            if got is None:
                return None
            folder = str(got.folder or "").strip()
            names = _json(got.files_json)
            pairs = [(_under(folder, str(f.get("name") or "")), "made" if direction == "in" else "changed")
                     for f in (names if isinstance(names, list) else []) if isinstance(f, dict)] if folder else []
            files_json, total = _files_value(pairs)
            title = _one_line(got.title, TITLE_CHARS) or UNTITLED
            state = str(got.state or "")
            if direction == "out":
                outcome, how = _handed_out_ending(state, str(got.outcome or "").strip().lower(), peer)
                words = f"Sent to {peer}; {how}"
            else:
                outcome, how = "", ""
                if got.session_id:
                    run = db2.get(RunRow, got.session_id)
                    if run is not None:
                        outcome = _handed_ending(str(getattr(run.status, "value", run.status) or ""),
                                                 str(run.outcome or ""))
                        how = _HANDED_ENDED[outcome].format(where="here") if outcome else "still working here"
                elif state == "failed":
                    outcome, how = "failed", "it could not start here"
                words = f"Handed over from {peer}" + (f"; {how}" if how else "")
            return {
                "title": (f"Sent to {peer}: " if direction == "out" else f"From {peer}: ") + title,
                "folder": storable_text(folder),
                "folder_key": storable_text(keys.folder_key(folder)) if folder else "",
                "origin": f"{'to' if direction == 'out' else 'from'}:{_one_line(peer, 80)}",
                "outcome": outcome,
                "local_only": bool(got.local_only),
                "files_json": files_json,
                "files_total": total,
                "note": words,
                "started_at": _naive(got.sent_at or got.created_at),
                "updated_at": _naive(got.back_at or got.updated_at) or _now(),
            }

        out.append(Candidate(f"{KIND_HANDED}:{ref}", KIND_HANDED, ref, stamp, build))
    return out, len(rows) < SCAN_MAX


def candidates(db: Any, *, home: Any = None) -> tuple[list[Candidate], set[str]]:
    """Every candidate, and the KINDS whose listing was read whole. A source
    that cannot be read contributes nothing and is not "complete" (its rows
    are then left exactly as they are)."""
    try:
        roots = _project_roots(db)
    except Exception:  # noqa: BLE001
        log.debug("work record: the projects could not be read", exc_info=True)
        roots = {}
    try:
        journal = journal_counts(db)
    except Exception:  # noqa: BLE001
        log.debug("work record: the journal could not be counted", exc_info=True)
        journal = {}
    out: list[Candidate] = []
    complete: set[str] = set()
    try:
        got, whole = thread_candidates(db, roots, journal)
        out += got
        if whole:
            complete.update({KIND_CHAT, KIND_CODE})
    except Exception:  # noqa: BLE001
        log.debug("work record: the chats could not be read", exc_info=True)
    try:
        got, whole = hosted_candidates(db)
        out += got
        if whole:
            complete.add(KIND_TOOL_CODE)
    except Exception:  # noqa: BLE001
        log.debug("work record: the Build coding sessions could not be read", exc_info=True)
    try:
        got, whole = run_candidates(db, roots, home, journal)
        out += got
        if whole:
            complete.add(KIND_RUN)
    except Exception:  # noqa: BLE001
        log.debug("work record: the agent runs could not be read", exc_info=True)
    try:
        got, whole = handed_candidates(db)
        out += got
        if whole:
            complete.add(KIND_HANDED)
    except Exception:  # noqa: BLE001
        log.debug("work record: the hand-overs could not be read", exc_info=True)
    try:
        # v1.518.0: the owner's chats in other coding tools (stat only here;
        # a file is opened when its row is built).
        got, whole = outside.candidates(db, Candidate)
        out += got
        if whole:
            complete.add(KIND_OUTSIDE)
    except Exception:  # noqa: BLE001
        log.debug("work record: the other tools' chats could not be read", exc_info=True)
    return out, complete


# --------------------------------------------------------------------------- #
# asking the SOURCE, by id
# --------------------------------------------------------------------------- #
def _split(rows: "list[tuple[str, str]]") -> dict[str, list[str]]:
    by_kind: dict[str, list[str]] = {}
    for kind, ref in rows:
        by_kind.setdefault(kind, []).append(ref)
    return by_kind


def live_state(db: Any, rows: "list[tuple[str, str]]") -> dict[tuple[str, str], dict[str, Any]]:
    """What each ``(kind, ref)`` looks like in its SOURCE right now:
    ``{(kind, ref): {"local_only": bool, "archived": bool}}``, and for a
    conversation also ``"updated"`` (its ``updated_at``, the way a recap
    remembers it: a recap written before the latest change is not told; 14-b:
    an agent run's is its ``finished_at``; 14-c: a Build › Code session's is
    its row's ``updated_at``). A source row
    that is gone is simply absent. Read by primary key, so a chat deleted or
    switched to Local only a moment ago is never told to another chat from a
    work row that has not been rebuilt yet. Raises when a source cannot be
    read (the caller then shows nothing). H-17: a saved setup that cannot
    be parsed is Local only (fail closed)."""
    from ..providers.egress import setup_local_only_or_unread

    out: dict[tuple[str, str], dict[str, Any]] = {}
    by_kind = _split(rows)
    T = ChatThreadRecord
    for kind in (KIND_CHAT, KIND_CODE, KIND_HANDED):
        # Next leaps 41-c: a hand-over's row is about its chat on this
        # computer: gone with it, Local only and archived as it is.
        refs = by_kind.get(kind) or []
        for i in range(0, len(refs), _IN_CHUNK):
            stmt = select(T.id, T.setup_json, T.archived_at, T.updated_at).where(
                T.id.in_(refs[i : i + _IN_CHUNK])  # type: ignore[attr-defined]
            )
            for tid, setup_json, archived, updated in db.exec(stmt):
                out[(kind, str(tid))] = {
                    "local_only": bool(setup_local_only_or_unread(setup_json or "")),
                    "archived": archived is not None,
                    "updated": _iso(updated),
                }
    refs = by_kind.get(KIND_RUN) or []
    for i in range(0, len(refs), _IN_CHUNK):
        stmt = select(RunRow.id, RunRow.options_json, RunRow.finished_at).where(  # type: ignore[attr-defined]
            RunRow.id.in_(refs[i : i + _IN_CHUNK])  # type: ignore[attr-defined]
        )
        for sid, opts, finished in db.exec(stmt):
            options = _json(opts)
            out[(KIND_RUN, str(sid))] = {
                "local_only": isinstance(options, dict) and options.get("local_only") is True,
                "archived": False,
                # 14-b: a run's recap is about the run as it FINISHED.
                "updated": _iso(finished),
            }
    refs = by_kind.get(KIND_TOOL_CODE) or []
    if refs:
        from ..hosted.models import HostedSessionRecord as H

        for i in range(0, len(refs), _IN_CHUNK):
            stmt = select(H.id, H.archived_at, H.updated_at).where(  # type: ignore[attr-defined]
                H.id.in_(refs[i : i + _IN_CHUNK])  # type: ignore[attr-defined]
            )
            for sid, archived, updated in db.exec(stmt):
                out[(KIND_TOOL_CODE, str(sid))] = {
                    "local_only": False, "archived": archived is not None,
                    # 14-c: a Build › Code session's recap is about the
                    # session as it was at this ``updated_at``.
                    "updated": _iso(updated),
                }
    refs = by_kind.get(KIND_OUTSIDE) or []
    if refs:
        # v1.518.0: still on disk, its tool still switched on, and not an
        # Iron Jarvis session since (a tool's folder that cannot be read RAISES).
        for ref, state in outside.live_state(db, refs).items():
            out[(KIND_OUTSIDE, ref)] = state
    return out


def source_exists(db: Any, rows: "list[tuple[str, str]]") -> set[tuple[str, str]]:
    """The ``(kind, ref)`` among ``rows`` whose source row still exists."""
    return set(live_state(db, rows))


__all__ = [
    "Candidate",
    "FILES_MAX",
    "UNTITLED",
    "candidates",
    "hosted_candidates",
    "journal_counts",
    "journal_files",
    "live_state",
    "replied_and_files",
    "run_candidates",
    "source_exists",
    "thread_candidates",
]
