"""The EXPERIENCE LIBRARY, one per project folder (v1.370.0, IJ harness plan
Phase 7; Harness² principle 9 — ideas only, no code taken).

After a Build session's turn ends having done REAL work (it changed files or
ran commands — read off the ledger, never off the model's words), a reflector
may write ONE evidence-supported lesson for that session's folder, and may
PROPOSE one edit to the folder's harness layer
(``<folder>/.ironjarvis/harness/<file>``, one of the Phase 3 text files).

THE THREE RULES, each the v1.153.0 / v1.297.0 precedent:

* LEDGER-CHECKED (compaction's rule, made stricter): every file path a lesson
  names must appear in that SESSION'S LEDGER (a journal target, a path
  argument, or a path inside a command the session ran), and every quoted
  span (``"…"`` or ``\\`…\\```) must be VERBATIM in the turn's transcript (the
  question, the reply, and what its tool calls were given and answered). A
  line with an unsupported claim is REMOVED; a lesson that survives with no
  line — or with no verified claim at all (it would not be evidence-supported)
  — is not stored. An edit's ADDED lines are checked the same way.
* HONEST MOCK: no real model, no lesson. A turn the demo model answered is not
  reflected on, and a reflection the demo model answered is thrown away —
  this text is read back into every later session in that folder as
  authoritative.
* NOTHING ADOPTED WITHOUT THE USER: every row is minted ``proposed``. An
  accepted LESSON rides later sessions in that folder; an accepted layer EDIT
  is written into the folder's file at that moment (stale-checked, validated
  by Phase 3's validator, all or nothing). Nothing is written into the user's
  folder before an Accept. Lessons themselves live in the app's own database.

AN EDIT is validated like the coach's revisions (:func:`validate_edit`: not
empty, not identical, growth at most +20% or +:data:`MIN_GROWTH_CHARS`, every
never/always line kept) and then as a LAYER: the folder's current harness
files with the edit applied are copied to a scratch folder under the app's
home and read by :func:`components.read_project_layer` — an edit that would
make the layer invalid is never proposed.

THE LIBRARY COMPONENT (:func:`library_lines`): the folder's accepted lessons,
newest first, each through ``core.promptguard`` (a flagged one is dropped),
bounded (:data:`MAX_LESSONS`, :data:`MAX_LIBRARY_CHARS`), rendered by
``components.render`` as its own section of the component tree — read by
``chat_turn._build_harness``, i.e. BEFORE the history planner, like the rest
of the tree.

The reflection is ONE router completion on the model that served the
session's newest turn, PINNED (no failover: the user chose that model) and on
the session's ONE account (its ``AccountPin``) and under its Local only scope;
billed to the session's usage. ``build_reflect`` (a setting) turns it off.

COST AND PACE (review, v1.370.0). On a Claude Code or Codex plan that call
spends the user's own plan limits on work they did not ask for, so it is
rationed: a finished turn that did work is only NOTED; the session is
reflected on ONCE it has been idle for :data:`REFLECT_IDLE_S` (a new turn
restarts the wait), or when it is archived — one call over the whole stretch
of noted turns (at most :data:`MAX_STRETCH_TURNS`), never one per turn. The
call is bounded: the prompt is cut to :data:`PROMPT_CHARS`, the call to
:data:`REFLECT_TIMEOUT_S`. It never runs while the session's account is at
its limit (a limit card, a "Resume when ready" wait, or Iron-Proxy says so),
nor when Iron-Proxy says the account has used :data:`ACCOUNT_BUSY_PERCENT` or
more of a window — those stretches wait for a later idle period. A stretch in
which a turn's trust was lowered (it read something flagged) is not learned
from at all: injected words must not become a lesson. Pending stretches live
in memory; 17-c (build-out plan R4.36): a stretch KEPT FOR LATER (its
account was at or near its limit, or the session was answering:
:func:`_retry_later`) is also written to the ``librarywait`` table
(:func:`keep_waiting`), so a restart no longer loses it, and the night
review reflects on it (:func:`take_waiting`, ``reflect(before_call=...,
announce=False)``) once the account has room. A reflection that covers the
turns, or a rewind of them, takes them out (:func:`clear_waiting`,
:func:`forget_turns`).

Every database / file function here is BLOCKING; the async ones hop.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..core.db import session_scope
from ..core.ids import new_id, utcnow
from .library_models import (
    ACCEPTED,
    DECLINE_SUPPRESS_DAYS,
    DECLINED,
    KIND_LAYER_EDIT,
    KIND_LESSON,
    PROPOSED,
    STALE,
    HarnessLibraryRecord,
    LibraryWaitRecord,
)

log = logging.getLogger(__name__)

#: A lesson, at most (after the check).
MAX_LESSON_CHARS = 500
MAX_LESSON_LINES = 5
#: Accepted lessons a session reads, and their total size.
MAX_LESSONS = 10
MAX_LIBRARY_CHARS = 2500
#: Proposals waiting for the user in one folder before the reflector stops
#: asking (the preferences' open limit).
OPEN_LIMIT = 3
#: An edit may grow the file by +20% or this many characters (the coach's
#: rule with a larger floor: a new memory.md starts from nothing).
MAX_GROWTH = 0.20
MIN_GROWTH_CHARS = 400
#: Lines that carry one of these are SAFETY lines an edit must keep.
SAFETY_WORDS = ("never", "always")
#: The files an edit may change (the Phase 3 text components).
EDIT_FILES = ("system_prompt.md", "guardrails.md", "memory.md", "tool_guidance.md")
#: v1.423.0 (Team notes, Phase 2): a ROLE's helper brief,
#: ``sub_agents/<name>.md`` — the one other file a layer edit may change. The
#: reflector never proposes one (it is shown the four text files only);
#: ``agents/team_notes`` does, when two members holding one role were given
#: the same working habit (:func:`propose_role_brief_edit`). It goes through
#: this module's own validators and Accept path like any edit.
SUB_AGENTS_DIR = "sub_agents"


def editable_file(name: Any) -> bool:
    """May a layer edit change the harness file ``name``? One of
    :data:`EDIT_FILES`, or (v1.423.0) ``sub_agents/<name>.md`` with the
    validator's own lower-case name rule (``components._NAME_RX``) — never a
    path that walks anywhere else."""
    text = str(name or "")
    if text in EDIT_FILES:
        return True
    parts = text.split("/")
    if len(parts) != 2 or parts[0] != SUB_AGENTS_DIR or not parts[1].endswith(".md"):
        return False
    from .components import _NAME_RX

    # v1.423.0 review: the WHOLE name (``fullmatch``) — ``match`` with ``$``
    # took a trailing newline (``sub_agents/code\n.md``).
    return bool(_NAME_RX.fullmatch(parts[1][: -len(".md")]))
#: Evidence handed to the reflector, at most.
PROMPT_STEPS = 30
STEP_OUTPUT_CHARS = 600
PROMPT_CHARS = 14_000
LAYER_FILE_CHARS = 4000
#: The harness notes shown to the reflector, in all (the rest of
#: :data:`PROMPT_CHARS` is the session's work). A file longer than
#: :data:`LAYER_FILE_CHARS`, or past this total, is NAMED and never offered
#: for an edit: an edit is the file's FULL new text, so a model shown a cut
#: copy would write the cut copy back (review, v1.370.0).
NOTES_CHARS = 6000
#: A session is reflected on once it has been idle this long after a turn
#: that did work (a new turn restarts the wait) — review, v1.370.0.
REFLECT_IDLE_S = 600.0
#: Turns one reflection covers, at most (the newest).
MAX_STRETCH_TURNS = 8
#: The reflection call's own time limit.
REFLECT_TIMEOUT_S = 180.0
#: An account Iron-Proxy says has used this much of a window or more is not
#: used for a reflection (it must never push the account into its limit).
ACCOUNT_BUSY_PERCENT = 70
#: Ledger rows read for one session's path facts.
LEDGER_ROWS = 2000
#: The tools that count as "ran a command".
COMMAND_TOOLS = frozenset({"shell", "process_start", "process_write", "run_code"})
_FILE_KINDS = frozenset({"file_restore", "file_delete", "files_delete", "files_patch", "file_rename"})

REASON_OFF = "learning from coding sessions is turned off"
REASON_NO_TURN = "the turn's question or reply is not in the session"
REASON_NO_WORK = "the turn changed no file and ran no command"
REASON_MOCK = "the demo model answered — the library never learns from it"
REASON_NO_MODEL = "no model to reflect with"
REASON_FULL = f"{OPEN_LIMIT} suggestions for this folder are already waiting for you"
REASON_MODEL_FAILED = "the reflection call failed"
REASON_NOTHING = "nothing the record supports was left to keep"
REASON_ACCOUNT = "the session's account could not be used for the reflection"
REASON_REWOUND = "the turn was rewound while it was being reflected on"
REASON_LOW_TRUST = "a turn read something that lowered its trust, so the library does not learn from it"
REASON_ACCOUNT_LIMIT = "the session's account is at its limit"
REASON_ACCOUNT_BUSY = "the session's account is close to its limit ({percent}% used), so it is not spent on this"
REASON_SESSION_BUSY = "the session is answering"

STALE_SENTENCE = "The file changed since this was suggested, so it was not written. Ask again after your next turn."
INVALID_SENTENCE = "With this edit the folder's harness files would not be valid ({note}), so nothing was written."


class LibraryRefused(Exception):
    """A plain sentence; ``status`` is the HTTP status the route answers."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- #
# folders
# --------------------------------------------------------------------------- #


def folder_key(folder: Any) -> str:
    from .sessions import folder_key as _key

    return _key(str(folder or ""))


def _folder_name(folder: str) -> str:
    text = str(folder or "").replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1] or text


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


# --------------------------------------------------------------------------- #
# reading: the library component and the views
# --------------------------------------------------------------------------- #


def library_lines(engine: Any, folder: Any, *, event_bus: Any = None, session_id: str | None = "chat") -> list[str]:
    """The folder's ACCEPTED lessons for the component tree: newest first,
    each through promptguard (a flagged lesson is DROPPED, like a flagged
    learning lesson), at most :data:`MAX_LESSONS` and :data:`MAX_LIBRARY_CHARS`
    in all. ``[]`` for no folder / no lessons / any failure. BLOCKING."""
    key = folder_key(folder)
    if not key or engine is None:
        return []
    try:
        from sqlmodel import select

        from ..core.promptguard import publish_blocked, scan_context

        with session_scope(engine) as db:
            rows = list(db.exec(
                select(HarnessLibraryRecord.text)
                .where(HarnessLibraryRecord.folder_key == key)
                .where(HarnessLibraryRecord.kind == KIND_LESSON)
                .where(HarnessLibraryRecord.status == ACCEPTED)
                .order_by(HarnessLibraryRecord.decided_at.desc())  # type: ignore[union-attr]
                .limit(MAX_LESSONS * 2)
            ))
        out: list[str] = []
        total = 0
        for text in rows:
            text = str(text or "").strip()
            if not text:
                continue
            result = scan_context(text, source="Build library lesson", cap=None)
            if result.blocked:
                publish_blocked(event_bus, session_id, result)
                continue
            if total + len(text) > MAX_LIBRARY_CHARS:
                break
            out.append(text)
            total += len(text)
            if len(out) >= MAX_LESSONS:
                break
        return out
    except Exception:  # noqa: BLE001 — a library read must never break a turn
        log.warning("reading the Build library failed", exc_info=True)
        return []


def accepted_folder_lessons(
    engine: Any,
    folder: Any = None,
    *,
    limit: int = MAX_LESSONS,
    event_bus: Any = None,
    session_id: str | None = "chat",
) -> list[dict[str, str]]:
    """Accepted ``KIND_LESSON`` rows (for one ``folder`` when given, else
    newest across folders), promptguard-scanned and masked, bounded by
    ``limit``. ``[]`` on failure or missing table. BLOCKING."""
    if engine is None:
        return []
    key = folder_key(folder) if folder else ""
    if folder and not key:
        return []
    try:
        from sqlmodel import select

        from ..core.promptguard import publish_blocked, scan_context
        from ..detections.redact import mask

        stmt = (
            select(HarnessLibraryRecord.folder, HarnessLibraryRecord.text)
            .where(HarnessLibraryRecord.kind == KIND_LESSON)
            .where(HarnessLibraryRecord.status == ACCEPTED)
        )
        if key:
            stmt = stmt.where(HarnessLibraryRecord.folder_key == key)
        stmt = stmt.order_by(HarnessLibraryRecord.decided_at.desc()).limit(max(1, int(limit)) * 2)  # type: ignore[union-attr]
        with session_scope(engine) as db:
            rows = list(db.exec(stmt))
        out: list[dict[str, str]] = []
        total = 0
        for row_folder, raw_text in rows:
            text = str(mask(str(raw_text or "").strip()))
            if not text:
                continue
            result = scan_context(text, source="Build library lesson", cap=None)
            if result.blocked:
                publish_blocked(event_bus, session_id, result)
                continue
            if total + len(text) > MAX_LIBRARY_CHARS:
                break
            fstr = str(row_folder or "")
            out.append({
                "folder": fstr,
                "folder_name": _folder_name(fstr),
                "text": text,
            })
            total += len(text)
            if len(out) >= limit:
                break
        return out
    except Exception:  # noqa: BLE001 — never break a turn or share render
        log.debug("reading accepted Build library lessons failed", exc_info=True)
        return []


def _notify_share() -> None:
    """Re-render switched-on Build profile shares when an accepted lesson
    changes (debounced, off the loop; never raises)."""
    try:
        from ..profile.share import notify_changed

        notify_changed()
    except Exception:  # noqa: BLE001
        log.debug("profile share notify after library change failed", exc_info=True)


def row_view(row: HarnessLibraryRecord) -> dict[str, Any]:
    try:
        evidence = json.loads(row.evidence_json or "{}")
    except (TypeError, ValueError):
        evidence = {}
    out: dict[str, Any] = {
        "id": row.id,
        "kind": row.kind,
        "status": row.status,
        "text": row.text,
        "evidence": evidence if isinstance(evidence, dict) else {},
        "thread_id": row.thread_id,
        "turn_id": row.turn_id,
        "provider": row.provider,
        "model": row.model,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
    }
    if row.kind == KIND_LAYER_EDIT:
        out.update({
            "file": row.file,
            "path": f".ironjarvis/harness/{row.file}",
            "before": row.before,
            "after": row.after,
            "new_file": not row.before,
        })
    return out


def view(engine: Any, folder: Any) -> dict[str, Any]:
    """``{folder, folder_name, lessons, proposals, open_limit}`` — accepted
    lessons and the proposals waiting for the user, newest first. BLOCKING."""
    from sqlmodel import select

    key = folder_key(folder)
    if not key:
        raise LibraryRefused("Say which folder.", 400)
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(HarnessLibraryRecord)
            .where(HarnessLibraryRecord.folder_key == key)
            .where(HarnessLibraryRecord.status.in_([ACCEPTED, PROPOSED]))  # type: ignore[attr-defined]
            .order_by(HarnessLibraryRecord.created_at.desc())  # type: ignore[attr-defined]
        ))
        for r in rows:
            db.expunge(r)
    return {
        "folder": str(folder),
        "folder_name": _folder_name(str(folder)),
        "lessons": [row_view(r) for r in rows if r.status == ACCEPTED and r.kind == KIND_LESSON],
        "edits": [row_view(r) for r in rows if r.status == ACCEPTED and r.kind == KIND_LAYER_EDIT],
        "proposals": [row_view(r) for r in rows if r.status == PROPOSED],
        "open_limit": OPEN_LIMIT,
    }


def get(engine: Any, item_id: str) -> HarnessLibraryRecord | None:
    with session_scope(engine) as db:
        row = db.get(HarnessLibraryRecord, str(item_id or ""))
        if row is not None:
            db.expunge(row)
        return row


# --------------------------------------------------------------------------- #
# the evidence: the ledger and the turn's transcript
# --------------------------------------------------------------------------- #


@dataclass
class Evidence:
    thread_id: str
    #: The NEWEST turn reflected on (a stretch's proposals carry it: a rewind
    #: to any of the stretch's turns takes the newest one too).
    turn_id: str
    folder: str
    question: str
    reply: str
    route: dict[str, Any]
    #: The turns' transcript: every text a quote may be checked against.
    transcript: str
    #: Normalised paths the SESSION's ledger names (see :func:`_norm_path`).
    paths: set[str]
    #: The turns changed a file / ran a command (from the ledger).
    changed_files: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    #: For the prompt: [{tool, args, ok, output, turn}] of the turns (newest
    #: :data:`PROMPT_STEPS` kept).
    steps: list[dict[str, Any]] = field(default_factory=list)
    #: Every turn reflected on, oldest first: [{turn_id, question, reply}].
    turns: list[dict[str, Any]] = field(default_factory=list)
    #: A turn's trust was lowered (it read something flagged).
    low_trust: bool = False
    #: v1.375.0 review: where the session's harness LAYER is read from
    #: (``sessions.layer_folder_of`` — on a branch, the worktree when it
    #: carries a tracked layer, else the folder the user picked). An edit is
    #: proposed for, and accepted into, THAT copy; "" = ``folder``.
    layer_folder: str = ""
    #: Every turn asked for was answered by the demo model.
    mock_only: bool = False

    @property
    def real_work(self) -> bool:
        return bool(self.changed_files or self.commands)

    @property
    def turn_ids(self) -> list[str]:
        return [str(t["turn_id"]) for t in self.turns]


def _norm_path(path: str) -> str:
    text = str(path or "").strip().strip("'\"`").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/.,;:").lower()


def _strings(value: Any) -> list[str]:
    """Every string inside a decoded JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _path_tokens(text: str) -> set[str]:
    from ..context.compaction import _PATH_RX

    return {_norm_path(m.group(0)) for m in _PATH_RX.finditer(str(text or ""))}


def _journal_targets(pre_inline: str | None, kind: str) -> set[str]:
    from ..tools.undo import patch_entries

    try:
        meta = json.loads(pre_inline or "{}")
    except (TypeError, ValueError):
        return set()
    if not isinstance(meta, dict):
        return set()
    rels: list[str] = []
    if kind == "files_delete":
        rels = [str(p) for p in meta.get("paths") or [] if isinstance(p, str)]
    elif kind == "files_patch":
        rels = [str(e["path"]) for e in patch_entries(meta)]
    else:
        for key in ("path", "rename_from"):
            if isinstance(meta.get(key), str) and meta[key]:
                rels.append(meta[key])
    out = {_norm_path(r) for r in rels}
    ws = meta.get("workspace")
    if isinstance(ws, str) and ws:
        out |= {_norm_path(str(Path(ws) / r)) for r in rels}
    return out


def turn_evidence(engine: Any, thread_id: str, turn_id: str) -> Evidence | None:
    """What the record says about one turn of a Build session, or None when
    the session or the turn's question + reply are not there. BLOCKING."""
    return stretch_evidence(engine, thread_id, [turn_id])


def stretch_evidence(engine: Any, thread_id: str, turn_ids: Any) -> Evidence | None:
    """What the record says about a STRETCH of a Build session's turns (one
    reflection covers every turn since the last one — review, v1.370.0), or
    None when the session or none of the turns' question + reply are there.

    A turn the demo model answered is left out (HONEST MOCK); when every turn
    was, ``mock_only`` is set. A turn whose trust was lowered sets
    ``low_trust``. A ledger row belongs to a turn when it was recorded at or
    after the turn's question AND strictly after the line before it (the
    previous turn's reply): on a coarse clock the previous turn's last tool
    row can carry the very stamp of the next question. BLOCKING."""
    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.models import ChatThreadRecord, ToolInvocation, UndoJournal, is_build_thread
    from .rewind import _naive_utc
    from .sessions import checkout_of, is_folderless, layer_folder_of, session_id_for

    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, str(thread_id or ""))
        if row is None or not is_build_thread(row):
            return None
        if is_folderless(row):
            # v1.379.0: a session with no folder learns nothing for a folder
            # (its own folder is one-off): no evidence, so no reflection.
            return None
        try:
            messages = json.loads(row.messages_json or "[]")
        except (TypeError, ValueError):
            messages = []
        # v1.375.0: a session on its own branch keeps its lessons with the
        # folder the user picked (its worktree is one of many). Review: its
        # layer EDITS go to the copy of the layer the session reads — a
        # tracked layer is the worktree's, and an accepted edit written into
        # the main checkout's copy left the user's checkout changed (which
        # then blocked Merge) while the session never read it.
        folder = checkout_of(row)
        layer_folder = layer_folder_of(row)
    messages = [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []
    wanted = list(dict.fromkeys(str(t) for t in (turn_ids or []) if t))
    kept: list[dict[str, Any]] = []
    windows: list[tuple[Any, Any, Any]] = []
    mock_seen = False
    low_trust = False
    for tid in wanted:
        qi = next((i for i, m in enumerate(messages) if m.get("turnId") == tid and m.get("role") == "user"
                   and not m.get("steer")), None)
        reply = next((m for m in reversed(messages) if m.get("turnId") == tid
                      and m.get("role") == "assistant"), None)
        if qi is None or reply is None:
            continue
        route = reply.get("route") if isinstance(reply.get("route"), dict) else {}
        if _is_mock(route.get("provider"), route.get("reason")):
            mock_seen = True
            continue
        if reply.get("trust") and reply.get("trust") != "full":
            low_trust = True
        question = messages[qi]
        prev_end = _naive_utc(messages[qi - 1].get("at")) if qi > 0 else None
        windows.append((_naive_utc(question.get("at")), _naive_utc(reply.get("at")), prev_end))
        kept.append({"turn_id": tid, "question": str(question.get("content") or ""),
                     "reply": str(reply.get("content") or ""), "route": route, "steps_detail": reply.get("steps")})
    if not kept:
        if mock_seen:
            return Evidence(thread_id=thread_id, turn_id=wanted[-1] if wanted else "", folder=folder,
                            question="", reply="", route={"provider": "mock"}, transcript="", paths=set(),
                            mock_only=True)
        return None
    sid = session_id_for(thread_id)
    texts: list[str] = []
    for t in kept:
        texts += [t["question"], t["reply"]]
        for step in t.pop("steps_detail") or []:
            detail = step.get("detail") if isinstance(step, dict) else None
            if isinstance(detail, dict):
                texts += [str(detail.get("input") or ""), str(detail.get("output") or "")]

    def owner(created: Any) -> "int | None":
        if created is None:
            return None
        for i, (since, until, prev_end) in enumerate(windows):
            if since is None or created < since:
                continue
            if prev_end is not None and created <= prev_end:
                continue
            if until is not None and created > until:
                continue
            return i
        return None

    paths: set[str] = set()
    changed: list[str] = []
    commands: list[str] = []
    steps: list[dict[str, Any]] = []
    rowid = literal_column("toolinvocation.rowid")
    with session_scope(engine) as db:
        led = db.exec(
            select(ToolInvocation, UndoJournal)
            .join(UndoJournal, UndoJournal.action_id == ToolInvocation.id, isouter=True)  # type: ignore[arg-type]
            .where(ToolInvocation.session_id == sid)
            .order_by(ToolInvocation.created_at.desc(), rowid.desc())  # type: ignore[attr-defined]
            .limit(LEDGER_ROWS)
        ).all()
        rows = [(inv.tool, inv.args_json, inv.ok, inv.output, _naive_utc(inv.created_at),
                 inv.undone_at is not None, bool(inv.undo_of),
                 None if j is None else (j.kind, j.pre_inline)) for inv, j in led]
    for tool, args_json, ok, output, created, undone, is_undo, journal in reversed(rows):
        try:
            args = json.loads(args_json or "{}")
        except (TypeError, ValueError):
            args = {}
        values = _strings(args)
        for v in values:
            paths |= _path_tokens(v)
        for key in ("path", "file_path", "notebook_path", "cwd"):
            if isinstance(args, dict) and isinstance(args.get(key), str) and args[key]:
                paths.add(_norm_path(args[key]))
        if journal is not None:
            paths |= _journal_targets(journal[1], journal[0])
        turn_index = owner(created)
        if turn_index is None or is_undo:
            continue
        texts += values + [str(output or "")]
        if ok and not undone:
            if journal is not None and journal[0] in _FILE_KINDS:
                changed += sorted(_journal_targets(journal[1], journal[0]))[:1] or [tool]
            elif tool in COMMAND_TOOLS:
                commands.append(next((v for v in values if v.strip()), tool))
        steps.append({
            "tool": tool,
            "args": {k: (v if len(str(v)) < 300 else str(v)[:300] + "…") for k, v in args.items()}
            if isinstance(args, dict) else {},
            "ok": bool(ok),
            "output": str(output or "")[:STEP_OUTPUT_CHARS],
            "turn": turn_index,
        })
    newest = kept[-1]
    return Evidence(
        thread_id=thread_id, turn_id=newest["turn_id"], folder=folder,
        question="\n\n".join(t["question"] for t in kept), reply="\n\n".join(t["reply"] for t in kept),
        route=newest["route"], transcript="\n".join(t for t in texts if t),
        paths={p for p in paths if p}, changed_files=changed, commands=commands,
        steps=steps[-PROMPT_STEPS:],
        turns=[{"turn_id": t["turn_id"], "question": t["question"], "reply": t["reply"]} for t in kept],
        low_trust=low_trust, layer_folder=layer_folder,
    )


# --------------------------------------------------------------------------- #
# the check: every path in the ledger, every quote verbatim
# --------------------------------------------------------------------------- #

_TICK_RX = re.compile(r"`([^`\n]{2,})`")


def _path_supported(claim: str, known: set[str]) -> bool:
    c = _norm_path(claim)
    if not c:
        return True
    for k in known:
        if k == c or k.endswith("/" + c) or c.endswith("/" + k):
            return True
    return False


def check_lines(text: str, evidence: Evidence, *, only: "set[str] | None" = None) -> tuple[str, dict[str, Any]]:
    """``(kept text, {paths, quotes, stripped})``: every line of ``text``
    whose path claims are not in the session's ledger, or whose quoted spans
    are not verbatim in the turn's transcript, is removed. ``only``: check
    just these lines (an edit's ADDED lines); the others are kept as they
    are."""
    from ..context.compaction import _PATH_RX, _QUOTED_RX

    kept: list[str] = []
    paths: list[str] = []
    quotes: list[str] = []
    stripped: list[str] = []
    for line in str(text or "").splitlines():
        probe = line.strip()
        if not probe or (only is not None and line not in only):
            kept.append(line)
            continue
        claim_paths = [m.group(0).rstrip(".,;:") for m in _PATH_RX.finditer(probe)]
        claim_quotes = [m.group(1).strip() for m in _QUOTED_RX.finditer(probe)]
        claim_quotes += [m.group(1).strip() for m in _TICK_RX.finditer(probe)]
        bad = ""
        for p in claim_paths:
            if not _path_supported(p, evidence.paths):
                bad = p
                break
        if not bad:
            for q in claim_quotes:
                if q and q not in evidence.transcript:
                    bad = q
                    break
        if bad:
            stripped.append(bad)
            continue
        paths += [p for p in claim_paths if p not in paths]
        quotes += [q for q in claim_quotes if q and q not in quotes]
        kept.append(line)
    return "\n".join(kept).strip(), {"paths": paths, "quotes": quotes, "stripped": stripped}


# --------------------------------------------------------------------------- #
# edits: the coach's revision rules + the Phase 3 validator
# --------------------------------------------------------------------------- #


def _safety_lines(text: str) -> list[str]:
    return [
        line.strip() for line in str(text or "").splitlines()
        if line.strip() and any(w in line.lower() for w in SAFETY_WORDS)
    ]


def validate_edit(before: str, after: str) -> str | None:
    """Why ``after`` is NOT an acceptable small edit of ``before`` (None = it
    is): the coach's rules (``coach.engine.validate_revision``) with a larger
    growth floor (:data:`MIN_GROWTH_CHARS`)."""
    before = str(before or "")
    after = str(after or "")
    if not after.strip():
        return "the proposed text is empty"
    if after.strip() == before.strip():
        return "the proposed text is the same as the file"
    limit = max(int(len(before) * (1.0 + MAX_GROWTH)), len(before) + MIN_GROWTH_CHARS)
    if len(after) > limit:
        return f"the proposed text grows too much ({len(after)} > {limit} characters)"
    kept = {line.strip() for line in after.splitlines()}
    for line in _safety_lines(before):
        if line not in kept:
            return f"the proposed text drops a never/always line: {line[:80]!r}"
    return None


def _harness_dir(folder: str) -> Path:
    from .components import HARNESS_PARTS

    return Path(folder).joinpath(*HARNESS_PARTS)


def read_layer_file(folder: str, name: str) -> str | None:
    """The folder's harness file ``name`` as text ("" = it does not exist),
    or None when it cannot be read as UTF-8 text. BLOCKING."""
    if _link_problem(folder, name):
        return None
    path = _harness_dir(folder) / name
    try:
        if not path.exists():
            return ""
        data = path.read_bytes()
    except OSError:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")


def layer_with_edit_problem(home: Any, folder: str, name: str, after: str, known_tools: Any = None) -> str | None:
    """Would the folder's harness layer be VALID with ``name`` = ``after``?
    The current layer is copied to a scratch folder under the app's home, the
    edit applied there, and Phase 3's validator reads it. None = valid; else
    the validator's note. BLOCKING."""
    from ..core import pathcase
    from .components import HARNESS_PARTS, read_project_layer

    link_err = _link_problem(folder, name)
    if link_err:
        return link_err
    scratch = Path(home) / "tmp" / f"library-check-{new_id('lc')}"
    try:
        target = scratch.joinpath(*HARNESS_PARTS)
        src = _harness_dir(folder)
        if src.is_dir():
            is_junc = getattr(os.path, "isjunction", None)
            for walk_root, walk_dirs, walk_files in os.walk(src, followlinks=False):
                wr = Path(walk_root)
                for entry_name in (*walk_dirs, *walk_files):
                    entry = wr / entry_name
                    if callable(is_junc) and is_junc(entry):
                        rel = entry.relative_to(src).as_posix()
                        return LINK_SENTENCE.format(name=rel)
            shutil.copytree(src, target, symlinks=True)
        else:
            target.mkdir(parents=True, exist_ok=True)
        # C19-A1: Never follow a symlink or NTFS junction in scratch before
        # writing ``after``.
        rel_parts = _safe_layer_rel_parts(name)
        if rel_parts is None:
            return LINK_SENTENCE.format(name=name)
        cur = target
        for seg in rel_parts:
            cur = cur / seg
            if _is_link(cur):
                return LINK_SENTENCE.format(name=name)
        dest = target.joinpath(*rel_parts)
        # v1.423.0: a role brief lives one folder down (``sub_agents/``),
        # which a layer that has no brief yet does not have.
        dest.parent.mkdir(parents=True, exist_ok=True)
        if _is_link(dest) or not pathcase.within(dest.resolve(), target.resolve()):
            return LINK_SENTENCE.format(name=name)
        dest.write_bytes(after.encode("utf-8"))
        layer = read_project_layer(scratch, known_tools=known_tools, session_id=None)
        if layer.used:
            return None
        return layer.note or "the harness files could not be read"
    except OSError as exc:
        return f"the edit could not be checked ({exc.strerror or exc})"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# --------------------------------------------------------------------------- #
# minting
# --------------------------------------------------------------------------- #


def signature(key: str, kind: str, file: str, text: str) -> str:
    norm = " ".join(str(text or "").lower().split())
    return hashlib.sha256(f"{key}|{kind}|{file}|{norm}".encode("utf-8")).hexdigest()


def _open_count(engine: Any, key: str) -> int:
    from sqlmodel import func, select

    with session_scope(engine) as db:
        return int(db.exec(
            select(func.count()).select_from(HarnessLibraryRecord)
            .where(HarnessLibraryRecord.folder_key == key)
            .where(HarnessLibraryRecord.status == PROPOSED)
        ).one())


def _suppressed(engine: Any, sig: str) -> bool:
    from sqlmodel import select

    from .rewind import _naive_utc

    cutoff = _naive_utc(utcnow() - timedelta(days=DECLINE_SUPPRESS_DAYS))
    with session_scope(engine) as db:
        rows = list(db.exec(select(HarnessLibraryRecord).where(HarnessLibraryRecord.signature == sig)))
    for r in rows:
        if r.status in (PROPOSED, ACCEPTED):
            return True
        decided = _naive_utc(r.decided_at) if r.decided_at else None
        if r.status == DECLINED and decided is not None and cutoff is not None and decided >= cutoff:
            return True
    return False


def _mint(engine: Any, row: HarnessLibraryRecord) -> HarnessLibraryRecord:
    with session_scope(engine) as db:
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)
    return row


def _turn_present(engine: Any, thread_id: str, turn_id: str) -> bool:
    """Does the session's transcript still hold ``turn_id``'s reply?"""
    from ..core.models import ChatThreadRecord, is_build_thread

    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, str(thread_id or ""))
        if row is None or not is_build_thread(row):
            return False
        try:
            messages = json.loads(row.messages_json or "[]")
        except (TypeError, ValueError):
            return False
    return any(
        isinstance(m, dict) and m.get("role") == "assistant" and m.get("turnId") == turn_id
        for m in (messages if isinstance(messages, list) else [])
    )


def _mint_for_turn(engine: Any, row: HarnessLibraryRecord) -> HarnessLibraryRecord | None:
    """Mint ``row`` only while its turn is still in the session — checked and
    inserted under the ONE conversation lock a rewind's cut takes, so a turn
    rewound during the reflection never gets a proposal (a mint that landed
    BEFORE the cut is removed by the rewind, :func:`forget_turns`). None =
    the turn is gone. BLOCKING."""
    from ..core.db import CONVERSATION_WRITE_LOCK

    with CONVERSATION_WRITE_LOCK:
        if not _turn_present(engine, row.thread_id, row.turn_id):
            return None
        return _mint(engine, row)


def forget_turns(engine: Any, thread_id: str, turn_ids: Any) -> int:
    """A REWIND's library half: the PROPOSALS made from the rewound turns go
    (they describe work that is no longer there). Accepted lessons and edits
    were the user's decision and stay. Returns how many went. BLOCKING."""
    from sqlmodel import select

    turns = [str(t) for t in (turn_ids or []) if t]
    if not turns:
        return 0
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(HarnessLibraryRecord)
            .where(HarnessLibraryRecord.thread_id == str(thread_id or ""))
            .where(HarnessLibraryRecord.turn_id.in_(turns))  # type: ignore[attr-defined]
            .where(HarnessLibraryRecord.status == PROPOSED)
        ))
        for r in rows:
            db.delete(r)
        db.commit()
    # 17-c: a stretch kept for later loses the rewound turns too (the night
    # review never reflects on work that is no longer there).
    clear_waiting(engine, thread_id, turns)
    return len(rows)


# --------------------------------------------------------------------------- #
# 17-c: stretches kept for later, in the database (BLOCKING)
# --------------------------------------------------------------------------- #

#: Every read-modify-write of the ``librarywait`` table holds this lock, in
#: ONE transaction: a stretch kept by an idle reflection and the night review
#: taking it never interleave.
_WAIT_LOCK = threading.Lock()


def _wait_turns(row: "LibraryWaitRecord | None") -> list[str]:
    if row is None:
        return []
    try:
        got = json.loads(row.turn_ids_json or "[]")
    except (TypeError, ValueError):
        return []
    return [str(t) for t in got if isinstance(t, str) and t] if isinstance(got, list) else []


def keep_waiting(engine: Any, thread_id: str, turn_ids: Any) -> list[str]:
    """Keep ``turn_ids`` (oldest first) of session ``thread_id`` for later,
    merged with what is already kept (at most :data:`MAX_STRETCH_TURNS`, the
    newest). Returns the turns now kept. BLOCKING; raises when the database
    cannot be written (the caller logs it: the stretch still waits in
    memory)."""
    tid = str(thread_id or "")
    turns = [str(t) for t in (turn_ids or []) if t]
    if not tid or not turns:
        return []
    with _WAIT_LOCK, session_scope(engine) as db:
        row = db.get(LibraryWaitRecord, tid)
        merged = list(dict.fromkeys([*_wait_turns(row), *turns]))[-MAX_STRETCH_TURNS:]
        if row is None:
            row = LibraryWaitRecord(thread_id=tid)
        row.turn_ids_json = json.dumps(merged)
        row.at = utcnow()
        db.add(row)
        db.commit()
        return merged


def clear_waiting(engine: Any, thread_id: str, turn_ids: Any) -> int:
    """Take ``turn_ids`` out of session ``thread_id``'s kept stretch (a
    reflection covered them, or they were rewound); the row goes when none is
    left. How many were taken out. BLOCKING; never raises."""
    tid = str(thread_id or "")
    gone = {str(t) for t in (turn_ids or []) if t}
    if not tid or not gone or engine is None:
        return 0
    try:
        with _WAIT_LOCK, session_scope(engine) as db:
            row = db.get(LibraryWaitRecord, tid)
            have = _wait_turns(row)
            left = [t for t in have if t not in gone]
            if row is None or len(left) == len(have):
                return 0
            if left:
                row.turn_ids_json = json.dumps(left)
                db.add(row)
            else:
                db.delete(row)
            db.commit()
            return len(have) - len(left)
    except Exception:  # noqa: BLE001 — a kept stretch is a nicety, never a failed turn
        log.warning("Build library: a kept stretch could not be updated", exc_info=True)
        return 0


def waiting_sessions(engine: Any, limit: int = 20) -> list[str]:
    """The sessions with a stretch kept for later, oldest kept first, at most
    ``limit``. BLOCKING; raises when the table cannot be read."""
    from sqlmodel import select

    with session_scope(engine) as db:
        return [str(t) for t in db.exec(
            select(LibraryWaitRecord.thread_id)
            .order_by(LibraryWaitRecord.at.asc()).limit(max(1, int(limit)))  # type: ignore[attr-defined]
        )]


def take_waiting(engine: Any, thread_id: str) -> list[str]:
    """CLAIM session ``thread_id``'s kept stretch (the night review is about
    to reflect on it): its turns, and the row is gone, in one transaction
    under :data:`_WAIT_LOCK`. A caller that does not reflect gives it back
    with :func:`keep_waiting`. ``[]`` when nothing is kept. BLOCKING."""
    tid = str(thread_id or "")
    if not tid:
        return []
    with _WAIT_LOCK, session_scope(engine) as db:
        row = db.get(LibraryWaitRecord, tid)
        turns = _wait_turns(row)
        if row is not None:
            db.delete(row)
            db.commit()
        return turns


#: v1.423.0: a NEW role brief starts with the header the validator requires
#: (``components._trigger_of``: a ``description:`` field).
ROLE_BRIEF_HEADER = (
    "---\n"
    "description: Working habits for the {role} role, from your reviewers' confirmed findings.\n"
    "---\n"
)
#: v1.423.0: why a role-brief edit was not proposed (plain words).
REASON_NO_FOLDER = "the coding session has no folder of its own"
REASON_BRIEF_UNREADABLE = "the role's brief could not be read as text"
REASON_BRIEF_HAS_IT = "the role's brief already says this"
REASON_FLAGGED = "the edit reads like an instruction to the model, so it is not suggested"
REASON_SUPPRESSED = "the same edit was already suggested"


def role_brief_file(layer_folder: str, role: str) -> str:
    """The brief file a ROLE's habit goes into: ``sub_agents/<role>.md`` when
    the folder has it, else the role's NOUN's brief when THAT exists
    (``standard.ROLE_NOUNS``: a folder that named it ``coder.md`` keeps one
    brief, never two), else a new ``sub_agents/<role>.md``. BLOCKING."""
    from .standard import ROLE_NOUNS

    role = str(role or "").strip().lower()
    for stem in (role, ROLE_NOUNS.get(role, "")):
        name = f"{SUB_AGENTS_DIR}/{stem}.md"
        if not stem or not editable_file(name):
            continue
        # v1.423.0 review: never READ through a link (a junction to a network
        # share is a sign-in sent to that host): a candidate with a link on
        # its way is the answer, and the caller's own link check refuses it.
        if _link_problem(layer_folder, name):
            return name
        if read_layer_file(layer_folder, name):
            return name
    return f"{SUB_AGENTS_DIR}/{role}.md"


def propose_role_brief_edit(
    platform: Any, *, thread_id: str, role: str, line: str, why: str,
    evidence: dict[str, Any], same: Any = None,
) -> tuple["HarnessLibraryRecord | None", str]:
    """v1.423.0 (Team notes, Phase 2): PROPOSE adding the working habit
    ``line`` to the ROLE's helper brief (:func:`role_brief_file`) in the
    folder of the coding session ``thread_id`` — the library's own
    ``layer_edit``, minted ``proposed`` and checked by this module's own
    rules: the open limit per folder, the coach's revision rules
    (:func:`validate_edit`), promptguard, the folder's harness layer still
    VALID with the edit (:func:`layer_with_edit_problem`), no link out of
    the folder, and the 14-day signature rule. Nothing is written into the
    folder before the user's Accept (:func:`accept`, which writes it and
    validates again). ``same(existing_line) -> bool`` (optional): the brief
    already holds this habit. Returns ``(row, "")`` or ``(None, reason)``;
    the caller publishes the row (:func:`_publish`). BLOCKING; never raises.

    v1.423.0 (lane E, a round-2 review leftover): THE LIBRARY'S OWN SWITCH
    holds here too — ``build_reflect`` ("learn from Build sessions") off
    means NO library suggestion of any kind, a role brief's included
    (:data:`REASON_OFF`, nothing read, nothing minted). Team notes' own
    switch (``team_notes``) is the caller's; both must be on."""
    try:
        if not bool(getattr(getattr(platform, "config", None), "build_reflect", True)):
            return None, REASON_OFF
        from ..core.promptguard import scan_context
        from .sessions import checkout_of, get_row, is_folderless, layer_folder_of

        engine = platform.engine
        row = get_row(engine, str(thread_id or ""))
        if row is None or is_folderless(row):
            return None, REASON_NO_FOLDER
        folder = checkout_of(row)
        layer_at = layer_folder_of(row) or folder
        if not folder or not layer_at:
            return None, REASON_NO_FOLDER
        key = folder_key(folder)
        if _open_count(engine, key) >= OPEN_LIMIT:
            return None, REASON_FULL
        # v1.423.0 review: :func:`role_brief_file` checks each candidate for
        # a link BEFORE it reads it, and answers the first one with a link on
        # its way — refused just below, never read through.
        name = role_brief_file(layer_at, role)
        if not editable_file(name):
            return None, REASON_NOTHING
        link = _link_problem(layer_at, name)
        if link:
            return None, link
        before = read_layer_file(layer_at, name)
        if before is None:
            return None, REASON_BRIEF_UNREADABLE
        habit = _one_line(line)
        if not habit:
            return None, REASON_NOTHING
        if _quotes_a_secret(habit) or _quotes_a_secret(_one_line(why)):
            # Second review S7: a habit that quotes a secret is never proposed.
            log.info("Build library: a working habit that quoted a secret was not kept (session %s)", thread_id)
            return None, REASON_NOTHING
        if callable(same) and any(same(ln.lstrip("-*• ").strip()) for ln in before.splitlines() if ln.strip()):
            return None, REASON_BRIEF_HAS_IT
        if before:
            after = before if before.endswith("\n") else before + "\n"
        else:
            after = ROLE_BRIEF_HEADER.format(role=str(role or "").strip().lower()) + "\n"
        after += f"- {habit}\n"
        problem = validate_edit(before, after)
        if problem:
            return None, problem
        if scan_context(after, source=f"Build library edit {name}", cap=None).blocked:
            return None, REASON_FLAGGED
        try:
            known = set(platform.registry.names())
        except Exception:  # noqa: BLE001
            known = None
        invalid = layer_with_edit_problem(platform.config.home, layer_at, name, after, known)
        if invalid is not None:
            return None, invalid
        sig = signature(key, KIND_LAYER_EDIT, name, after)
        if _suppressed(engine, sig):
            return None, REASON_SUPPRESSED
        minted = _mint(engine, HarnessLibraryRecord(
            folder_key=key, folder=layer_at, kind=KIND_LAYER_EDIT,
            text=_one_line(why)[:200], file=name, before=before, after=after,
            evidence_json=json.dumps({"paths": [], "quotes": [], **(evidence or {})}),
            signature=sig, thread_id=str(thread_id or ""), turn_id="",
        ))
        return minted, ""
    except Exception:  # noqa: BLE001 — a suggestion never breaks the Accept that made it
        log.warning("a role-brief edit could not be proposed", exc_info=True)
        return None, REASON_NOTHING


# --------------------------------------------------------------------------- #
# the reflector
# --------------------------------------------------------------------------- #

REFLECT_SYSTEM = (
    "You review ONE finished turn of a coding session in a project folder and write down what a "
    "later session in this SAME folder should know. You are given the user's request, the tools "
    "the session called (with their arguments and output), its reply, and the folder's current "
    "harness notes.\n"
    "Write a LESSON of 1 to 3 short lines: concrete facts about THIS project that the record "
    "shows (how its tests are run, which file holds what, a command that failed and the one that "
    "worked). Name files by the paths the tool calls used. Quote a command or an output only in "
    "backticks and only exactly as it appears in the record. No general coding advice, nothing "
    "about the user, nothing about the assistant, its tools or this computer's setup, nothing the "
    "record does not show. If nothing specific was learned, the lesson is \"\".\n"
    "You MAY also propose ONE small edit to one of the folder's harness files "
    "(memory.md, tool_guidance.md, guardrails.md, system_prompt.md): its FULL new text, keeping "
    "what the file already says (and every line that says never or always) unless the record "
    "shows it is now wrong, and growing it only a little. Usually, add the lesson to memory.md. "
    "Propose no edit when the lesson is empty.\n"
    "Answer with ONE JSON object and nothing else: "
    "{\"lesson\": \"...\", \"edit\": null} or "
    "{\"lesson\": \"...\", \"edit\": {\"file\": \"memory.md\", \"text\": \"...\", \"why\": \"...\"}}"
)


def notes_shown(layer_files: dict[str, str]) -> tuple[list[str], set[str]]:
    """``(prompt lines, files shown IN FULL)`` for the folder's harness notes.
    A file is shown whole or not at all (named as too long): an edit is the
    file's FULL new text, so only a file the model read whole may be edited —
    a model shown a cut copy would write the cut copy back. A file that does
    not exist is shown as empty and may be started."""
    lines: list[str] = []
    full: set[str] = set()
    used = 0
    for name in EDIT_FILES:
        text = layer_files.get(name) or ""
        if not text:
            full.add(name)
            continue
        if len(text) > LAYER_FILE_CHARS or used + len(text) > NOTES_CHARS:
            lines.append(f"--- {name} --- (too long to show here; do not propose an edit to it)")
            continue
        lines += [f"--- {name} ---", text]
        used += len(text)
        full.add(name)
    if not lines:
        lines.append("(none yet)")
    return lines, full


def reflect_prompt(evidence: Evidence, layer_files: dict[str, str]) -> str:
    """The user message of the ONE reflection call — the stretch of turns,
    bounded at :data:`PROMPT_CHARS` in all. The harness notes come first in
    the budget (the edit rule above needs them whole), the turns get the
    rest, each cut to its share."""
    notes, _full = notes_shown(layer_files)
    tail = ["", "THE FOLDER'S HARNESS NOTES NOW:", *notes]
    room = max(2000, PROMPT_CHARS - len("\n".join(tail)))
    turns = evidence.turns or [{"turn_id": evidence.turn_id, "question": evidence.question,
                                "reply": evidence.reply}]
    share = max(400, min(3000, room // (3 * len(turns))))
    parts: list[str] = []
    for index, turn in enumerate(turns):
        if len(turns) > 1:
            parts.append(f"=== TURN {index + 1} OF {len(turns)} ===")
        parts += ["THE REQUEST:", turn["question"][:share], "", "THE TOOL CALLS (in order):"]
        mine = [s for s in evidence.steps if s.get("turn", 0) == index] if len(turns) > 1 else evidence.steps
        if not mine:
            parts.append("(none)")
        for i, step in enumerate(mine, 1):
            parts.append(
                f"{i}. {step['tool']} {json.dumps(step['args'], ensure_ascii=False)[:600]} -> "
                + ("ok" if step["ok"] else "FAILED")
            )
            out = step["output"].strip()
            if out:
                parts.append("   output: " + out.replace("\n", "\n   "))
        parts += ["", "THE REPLY:", turn["reply"][:share], ""]
    head = "\n".join(parts)[:room]
    return head + "\n".join(tail)


def _is_mock(provider: Any, reason: Any = "") -> bool:
    return str(provider or "").strip().lower() == "mock" or str(reason or "").strip().lower() == "mock"


@dataclass
class Reflection:
    minted: list[HarnessLibraryRecord] = field(default_factory=list)
    reason: str = ""
    #: 17-c: a request was sent to the model (the night review's record).
    sent: bool = False


def account_refusal(platform: Any, setup: dict[str, Any]) -> str:
    """Why the session's account must NOT be spent on a reflection now ("" =
    it may): a limit card or a "Resume when ready" wait on the session, or
    Iron-Proxy's CACHED word for that account — at its limit, signed out,
    turned off, or :data:`ACCOUNT_BUSY_PERCENT` or more of a window used.
    An account Iron-Proxy has not listed yet is not refused here: the
    reflection's pinned pick refuses a parked account without spending
    anything. Never a network call; never raises."""
    if setup.get("account_limit") or setup.get("account_wait"):
        return REASON_ACCOUNT_LIMIT
    account = str(setup.get("account") or "")
    if not account:
        return ""
    try:
        from . import build_accounts as BA

        row = BA.find(getattr(platform, "iron_proxy", None), account)
    except Exception:  # noqa: BLE001 — unknown is not a refusal
        return ""
    if row is None:
        return ""
    status = row.get("status")
    if status in (BA.LIMIT, BA.NEEDS_SIGN_IN, BA.OFF):
        return REASON_ACCOUNT_LIMIT
    usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
    percent = usage.get("percent")
    if status == BA.USAGE and isinstance(percent, (int, float)) and percent >= ACCOUNT_BUSY_PERCENT:
        return REASON_ACCOUNT_BUSY.format(percent=int(percent))
    return ""


def _retry_later(reason: str) -> bool:
    """A stretch kept for a LATER idle period: nothing was spent and its
    turns are still worth learning from (the account was at or near its
    limit, or the session was answering)."""
    return reason in (REASON_ACCOUNT_LIMIT, REASON_SESSION_BUSY) or reason.startswith(
        REASON_ACCOUNT_BUSY.split("{", 1)[0]
    )


async def _complete(platform: Any, evidence: Evidence, prompt: str,
                    setup: "dict[str, Any] | None" = None) -> tuple[Any, str]:
    """ONE pinned completion on the model that served the turn, on the
    session's account and under its Local only scope, within
    :data:`REFLECT_TIMEOUT_S`. ``(route, reason)``."""
    from ..providers import egress as _egress
    from ..providers.adapters.base import LLMMessage

    router = getattr(platform, "router", None)
    if router is None:
        return None, REASON_NO_MODEL
    provider = str(evidence.route.get("provider") or "")
    model = str(evidence.route.get("model") or "")
    if not provider:
        return None, REASON_NO_MODEL
    if setup is None:
        from .sessions import _setup, get_row

        row = await asyncio.to_thread(get_row, platform.engine, evidence.thread_id)
        setup = _setup(row) if row is not None else {}
    pin = None
    if setup.get("account"):
        try:
            from ..daemon.routes.build import turn_account

            pin, _prov = await asyncio.to_thread(turn_account, platform, evidence.thread_id, setup)
        except Exception:  # noqa: BLE001 — an unreachable account: no reflection on another
            return None, REASON_ACCOUNT
    from ..iron_proxy.pin import reset_pin, set_pin

    token = set_pin(pin) if pin is not None else None
    try:
        from .local_tuning import background_slot_kw, yield_if_local_background

        with _egress.local_only_scope(setup.get("local_only") is True):
            async with asyncio.timeout(REFLECT_TIMEOUT_S):
                await yield_if_local_background(platform, provider, model, timeout_s=2.0)
                route = await router.complete(
                    provider=provider, model=model or None, system=REFLECT_SYSTEM,
                    messages=[LLMMessage(role="user", content=prompt)], tools=[],
                    session_id=None, pin=True,
                    **background_slot_kw(router.complete, provider, model, platform=platform),
                )
    except Exception:  # noqa: BLE001 — a failed reflection is a reason, never a crash
        log.info("Build library reflection failed", exc_info=True)
        return None, REASON_MODEL_FAILED
    finally:
        if token is not None:
            reset_pin(token)
    _bill(platform, route, evidence.thread_id)
    return route, ""


#: What the usage row of a reflection is called (the row's ``result``, in the
#: user's words; the intelligence plan, release 6). The row is in the
#: session's totals and is NOT one of its replies: a reader that numbers a
#: chat's replies skips a labelled row (``scripts/measure_tool_definitions.py``;
#: the twin is ``routes/followups.FOLLOWUPS_USAGE_LABEL``).
REFLECT_USAGE_LABEL = "A look back at this coding session's work for a lesson"


def _bill(platform: Any, route: Any, thread_id: str) -> None:
    """The reflection's usage on the session's own total (the follow-ups' way)."""
    try:
        from types import SimpleNamespace

        from ..core.models import AgentState
        from ..daemon.chat_turn import _persist_chat_usage
        from ..eval.pricing import UsageTally

        usage = getattr(getattr(route, "response", None), "usage", None) or {}
        provider = str(getattr(route, "provider", "") or "")
        model = str(getattr(route, "model", "") or "")
        tally = UsageTally()
        tally.add(provider, model, usage)
        _persist_chat_usage(
            SimpleNamespace(platform=platform), provider=provider, model=model,
            state=AgentState.COMPLETED, completions=1, usage_in=tally.input_tokens,
            usage_out=tally.output_tokens, cost_usd=tally.cost_usd, thread_id=thread_id,
            cost_source=tally.cost_source, label=REFLECT_USAGE_LABEL,
        )
    except Exception:  # noqa: BLE001 — accounting never fails the reflection
        log.debug("Build library reflection usage not recorded", exc_info=True)


def _quotes_a_secret(text: str) -> bool:
    """Second review S7: True when the app's one secret mask
    (``providers/failure_words.mask_failure_text``, the masker a session's
    title goes through) would change ``text`` — it quotes something shaped
    like a key, a token or a password. A mask that faults reads as a secret
    (fail closed: the lesson is dropped, never kept unread)."""
    if not text:
        return False
    try:
        from ..providers import failure_words as _fw

        return _fw.mask_failure_text(text, strict=True) != text
    except Exception:  # noqa: BLE001
        return True


def _publish_summary(row: HarnessLibraryRecord) -> str:
    """The bell's one line for a proposal: a lesson's first line (masked once
    more on the way out), or the file an edit changes."""
    if row.kind == KIND_LESSON and row.text:
        from ..providers.failure_words import mask_failure_text

        return mask_failure_text(row.text.splitlines()[0][:160])
    return row.file


def _clean_lesson(text: Any) -> str:
    lines = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    text = "\n".join(lines[:MAX_LESSON_LINES]).strip()
    return text[:MAX_LESSON_CHARS].rstrip()


#: 17-c: the check the NIGHT REVIEW makes right before the one request is
#: sent, with the model, account and Local only reading the request will
#: really use: "" = send it (and it was counted), else why not (nothing is
#: sent; the reason is the reflection's).
BeforeCall = Callable[..., Awaitable[str]]


async def reflect(platform: Any, thread_id: str, turn_id: "str | Any", *,
                  before_call: "BeforeCall | None" = None, announce: bool = True) -> Reflection:
    """Reflect on finished build turns — ``turn_id`` is one turn, or a
    stretch of them (oldest first): ONE model call, at most one lesson and
    one edit proposal minted for the session's folder (see the module
    docstring). Never raises; ``reason`` says why nothing was minted.

    17-c, for the night review: ``before_call(provider=, model=, account=,
    local_only=)`` is asked right before the request is sent (its "" lets it
    go); ``announce`` False publishes no ``library.proposal`` (the night's
    ONE notice says it). ``sent`` says whether a request was sent."""
    out = Reflection()
    turns = [turn_id] if isinstance(turn_id, str) else [str(t) for t in (turn_id or [])]
    try:
        return await _reflect(platform, thread_id, turns, out, before_call=before_call, announce=announce)
    except Exception:  # noqa: BLE001 — a reflector must never take anything down
        log.warning("Build library reflection failed", exc_info=True)
        out.reason = REASON_MODEL_FAILED
        return out


async def _reflect(platform: Any, thread_id: str, turn_ids: list[str], out: Reflection, *,
                   before_call: "BeforeCall | None" = None, announce: bool = True) -> Reflection:
    from ..core.promptguard import scan_context
    from .components import TEXT_FILES
    from .sessions import _setup, get_row

    if not bool(getattr(getattr(platform, "config", None), "build_reflect", True)):
        out.reason = REASON_OFF
        return out
    engine = platform.engine
    evidence = await asyncio.to_thread(stretch_evidence, engine, thread_id, turn_ids)
    if evidence is None or not evidence.folder:
        out.reason = REASON_NO_TURN
        return out
    if evidence.mock_only or _is_mock(evidence.route.get("provider"), evidence.route.get("reason")):
        out.reason = REASON_MOCK
        return out
    if evidence.low_trust:
        out.reason = REASON_LOW_TRUST
        return out
    if not evidence.real_work:
        out.reason = REASON_NO_WORK
        return out
    turn_id = evidence.turn_id
    key = folder_key(evidence.folder)
    if await asyncio.to_thread(_open_count, engine, key) >= OPEN_LIMIT:
        out.reason = REASON_FULL
        return out
    row = await asyncio.to_thread(get_row, engine, thread_id)
    setup = _setup(row) if row is not None else {}
    refusal = await asyncio.to_thread(account_refusal, platform, setup)
    if refusal:
        out.reason = refusal
        return out
    layer_at = evidence.layer_folder or evidence.folder
    layer_files = {}
    blocked_files: set[str] = set()
    for name in EDIT_FILES:
        if await asyncio.to_thread(_link_problem, layer_at, name):
            blocked_files.add(name)
            layer_files[name] = ""
            continue
        layer_files[name] = await asyncio.to_thread(read_layer_file, layer_at, name) or ""
    _notes, shown_full = notes_shown(layer_files)
    shown_full -= blocked_files
    if before_call is not None:
        # 17-c: the night budget, with what the request will really use (the
        # turn's own model, the session's account and Local only reading:
        # ``_complete``'s own).
        held = await before_call(
            provider=str(evidence.route.get("provider") or ""), model=str(evidence.route.get("model") or ""),
            account=str(setup.get("account") or ""), local_only=setup.get("local_only") is True,
        )
        if held:
            out.reason = str(held)
            return out
    out.sent = True
    route, why = await _complete(platform, evidence, reflect_prompt(evidence, layer_files), setup)
    if route is None:
        out.reason = why
        return out
    # v1.423.0 review: the switch is read AGAIN once the model has answered —
    # the owner may have turned "learn from Build sessions" off while it was
    # writing, and off means NO library suggestion of any kind (the call
    # already made is billed; nothing is minted from it).
    if not bool(getattr(getattr(platform, "config", None), "build_reflect", True)):
        out.reason = REASON_OFF
        return out
    if _is_mock(getattr(route, "provider", ""), getattr(route, "reason", "")):
        out.reason = REASON_MOCK
        return out
    from ..core import jsonish

    text = str(getattr(getattr(route, "response", None), "text", "") or "")
    answer = jsonish.loads_object(text) or {}
    provider = str(getattr(route, "provider", "") or "")
    model = str(getattr(route, "model", "") or "")

    # THE LESSON
    lesson = _clean_lesson(answer.get("lesson"))
    if lesson and _quotes_a_secret(lesson):
        # Second review S7: a lesson that quotes a secret is never kept,
        # masked or not (it would be stored, sent on the bell and put in
        # every later prompt in this folder). Nothing else is minted with it.
        log.info("Build library: a lesson that quoted a secret was not kept (session %s)", thread_id)
        lesson = ""
    kept_lesson = ""
    if lesson and not scan_context(lesson, source="Build library lesson", cap=None).blocked:
        kept_lesson, ev = check_lines(lesson, evidence)
        if kept_lesson and (ev["paths"] or ev["quotes"]):
            sig = signature(key, KIND_LESSON, "", kept_lesson)
            if not await asyncio.to_thread(_suppressed, engine, sig):
                minted = await asyncio.to_thread(_mint_for_turn, engine, HarnessLibraryRecord(
                    folder_key=key, folder=evidence.folder, kind=KIND_LESSON, text=kept_lesson,
                    evidence_json=json.dumps({**ev, "turns": evidence.turn_ids}), signature=sig,
                    thread_id=thread_id,
                    turn_id=turn_id, provider=provider, model=model,
                ))
                if minted is None:
                    out.reason = REASON_REWOUND
                    return out
                out.minted.append(minted)
        else:
            kept_lesson = ""

    # THE EDIT (only beside a lesson the record supports)
    edit = answer.get("edit")
    # (only to a file the reflector was shown WHOLE: an edit is the file's full
    # new text, and a model shown a cut copy writes the cut copy back.)
    if (kept_lesson and isinstance(edit, dict) and str(edit.get("file") or "") in EDIT_FILES
            and str(edit.get("file")) in shown_full):
        name = str(edit["file"])
        before = None if await asyncio.to_thread(_link_problem, layer_at, name) else (
            await asyncio.to_thread(read_layer_file, layer_at, name)
        )
        after = str(edit.get("text") or "").replace("\r\n", "\n").replace("\r", "\n")
        old_lines = set((before or "").splitlines())
        added_text = "\n".join(ln for ln in after.splitlines() if ln not in old_lines)
        if _quotes_a_secret(added_text) or _quotes_a_secret(str(edit.get("why") or "")):
            # Second review S7: an edit that writes (or explains itself with)
            # a secret is not proposed; the clean lesson stays.
            log.info("Build library: an edit that quoted a secret was not kept (session %s)", thread_id)
            after = ""
        if before is not None and after.strip():
            if not after.endswith("\n"):
                after += "\n"
            added = {ln for ln in after.splitlines() if ln not in set(before.splitlines())}
            after_checked, ev = check_lines(after, evidence, only=added)
            after_checked = after_checked + "\n" if after_checked else ""
            problem = validate_edit(before, after_checked)
            scanned = scan_context(after_checked, source=f"Build library edit {name}", cap=None)
            if problem is None and not scanned.blocked and name in TEXT_FILES:
                try:
                    known = set(platform.registry.names())
                except Exception:  # noqa: BLE001
                    known = None
                invalid = await asyncio.to_thread(
                    layer_with_edit_problem, platform.config.home, layer_at, name, after_checked, known,
                )
                why_line = _one_line(edit.get("why"))[:200] or f"Keep this lesson in {name}."
                sig = signature(key, KIND_LAYER_EDIT, name, after_checked)
                if invalid is None and not await asyncio.to_thread(_suppressed, engine, sig):
                    minted = await asyncio.to_thread(_mint_for_turn, engine, HarnessLibraryRecord(
                        folder_key=key, folder=layer_at, kind=KIND_LAYER_EDIT,
                        text=why_line, file=name, before=before, after=after_checked,
                        evidence_json=json.dumps({**ev, "turns": evidence.turn_ids}), signature=sig,
                        thread_id=thread_id,
                        turn_id=turn_id, provider=provider, model=model,
                    ))
                    if minted is not None:
                        out.minted.append(minted)
    if not out.minted:
        out.reason = out.reason or REASON_NOTHING
    if announce:
        for row in out.minted:
            await _publish(platform, row)
    return out


async def _publish(platform: Any, row: HarnessLibraryRecord) -> None:
    bus = getattr(platform, "event_bus", None)
    if bus is None:
        return
    from ..core.events import EventType
    from .sessions import session_id_for

    summary = _publish_summary(row)
    try:
        await bus.publish(EventType.LIBRARY_PROPOSAL, {
            "id": row.id, "kind": row.kind, "folder_name": _folder_name(row.folder),
            "thread_id": row.thread_id, "summary": summary,
        }, session_id=session_id_for(row.thread_id))
    except Exception:  # noqa: BLE001 — a bus hiccup never loses the row
        log.debug("library.proposal publish failed", exc_info=True)


#: A finished turn arms the idle reflection by itself (production). The test
#: suite turns this off for every bare test (``tests/conftest.py``) so a
#: background model call never lands in another test's exact counts.
AUTO_REFLECT = True

#: thread -> its finished turns not yet reflected on, oldest first.
_STRETCH: dict[str, list[str]] = {}
#: thread -> its idle timer, and when it fires (``time.time()``).
_TIMERS: dict[str, asyncio.Task] = {}
_DUE: dict[str, float] = {}
#: thread -> (its running reflection, the turns it covers).
_REFLECTING: dict[str, tuple[asyncio.Task, tuple[str, ...]]] = {}
#: Every timer and reflection task (kept so they are not collected, and so
#: tests and the shutdown can wait for / stop them).
_PENDING: set[asyncio.Task] = set()


def _track(task: asyncio.Task) -> None:
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


def _session_busy(platform: Any, thread_id: str) -> bool:
    """Is a turn of this session starting or running right now?"""
    try:
        from ..core.turns import TURNS
        from ..daemon.routes.build import _STARTING

        if thread_id in _STARTING:
            return True
        logs = getattr(platform, "turn_logs", None)
        if logs is not None and any(lg.thread_id == thread_id for lg in logs.running()):
            return True
        return bool((TURNS.thread_states().get(thread_id) or {}).get("running"))
    except Exception:  # noqa: BLE001 — unknown is not busy
        return False


def _cancel_timer(thread_id: str) -> None:
    timer = _TIMERS.pop(thread_id, None)
    _DUE.pop(thread_id, None)
    if timer is not None and not timer.done() and timer is not asyncio.current_task():
        timer.cancel()


def _arm(platform: Any, thread_id: str, delay: float) -> "asyncio.Task | None":
    _cancel_timer(thread_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    async def _wait() -> None:
        await asyncio.sleep(max(0.0, delay))
        if _TIMERS.get(thread_id) is asyncio.current_task():
            _TIMERS.pop(thread_id, None)
            _DUE.pop(thread_id, None)
        flush(platform, thread_id)

    task = loop.create_task(_wait())
    _TIMERS[thread_id] = task
    _DUE[thread_id] = time.time() + max(0.0, delay)
    _track(task)
    return task


def note_turn_finished(platform: Any, thread_id: str, turn_id: str) -> "asyncio.Task | None":
    """A turn of the session FINISHED: note it, and (re)start the session's
    idle wait — the reflection runs ONCE the session has been idle for
    :data:`REFLECT_IDLE_S`, over every turn noted since the last one (review,
    v1.370.0: one model call per idle period, never one per turn). Must be
    called on the loop. Never raises; returns the idle timer."""
    if not AUTO_REFLECT:
        return None
    # v1.423.0 (Team notes, Phase 2): the model team's working habits ride
    # the SAME idle pacing (their own switch, ``team_notes``, decides — not
    # ``build_reflect``): the session's members are distilled once it has been
    # idle (``agents/team_notes``). Never raises into the turn's end.
    _team_notes_hook("note_turn_finished", platform, thread_id, turn_id)
    try:
        if not bool(getattr(getattr(platform, "config", None), "build_reflect", True)):
            return None
        turns = _STRETCH.setdefault(thread_id, [])
        if turn_id and turn_id not in turns:
            turns.append(turn_id)
        del turns[:-MAX_STRETCH_TURNS]
        return _arm(platform, thread_id, REFLECT_IDLE_S)
    except Exception:  # noqa: BLE001 — a turn's end never fails on this
        log.debug("noting a Build turn for the library failed", exc_info=True)
        return None


#: The name v1.370.0's first cut gave the turn's end call.
schedule = note_turn_finished


def _team_notes_hook(name: str, *args: Any) -> Any:
    """v1.423.0: call ``agents/team_notes.<name>`` (the working habits'
    pacing rides this module's) — never raises, never imports more than that
    module."""
    try:
        from ..agents import team_notes as _team_notes

        return getattr(_team_notes, name)(*args)
    except Exception:  # noqa: BLE001 — the library's own pacing never fails on it
        log.debug("team notes %s failed", name, exc_info=True)
        return None


def note_turn_started(thread_id: str) -> None:
    """A turn of the session STARTED: it is not idle — the wait stops (the
    turn's end starts it again). A reflection already running is left to
    finish (its call was already made). Never raises."""
    with contextlib.suppress(Exception):
        _cancel_timer(thread_id)
    # v1.423.0: the team's working habits wait too, and the new reply reads
    # each member's habits afresh (``team_notes.note_turn_started``).
    _team_notes_hook("note_turn_started", thread_id)


def _keep_for_later(thread_id: str, turns: list[str]) -> None:
    have = _STRETCH.get(thread_id, [])
    merged = list(dict.fromkeys([*turns, *have]))[-MAX_STRETCH_TURNS:]
    if merged:
        _STRETCH[thread_id] = merged


def flush(platform: Any, thread_id: str) -> "asyncio.Task | None":
    """Reflect on the session's noted stretch NOW (the idle wait ended, or
    the session was archived): ONE reflection task over every noted turn.
    Nothing when nothing is noted; when a turn of the session is running the
    stretch waits (that turn's end restarts the wait); when a reflection of
    the session still runs, the stretch waits one more idle period. Must be
    called on the loop. Never raises.

    v1.423.0: the model team's working habits are distilled at the same
    moment (``team_notes.flush`` — its own noted stretch; nothing when none),
    the archive's call included."""
    _team_notes_hook("flush", platform, thread_id)
    try:
        _cancel_timer(thread_id)
        turns = _STRETCH.pop(thread_id, None)
        if not turns:
            return None
        running = _REFLECTING.get(thread_id)
        if running is not None and not running[0].done():
            _keep_for_later(thread_id, turns)
            _arm(platform, thread_id, REFLECT_IDLE_S)
            return None
        if _session_busy(platform, thread_id):
            # Not idle after all: the stretch waits one more idle period (a
            # running turn's end restarts the wait anyway; a turn that had
            # just ended and still read as running gets its reflection).
            _keep_for_later(thread_id, turns)
            _arm(platform, thread_id, REFLECT_IDLE_S)
            return None
        loop = asyncio.get_running_loop()
    except Exception:  # noqa: BLE001 — never raises
        log.debug("starting a Build library reflection failed", exc_info=True)
        return None
    stretch = tuple(turns)

    async def _run() -> Reflection:
        out = await reflect(platform, thread_id, list(stretch))
        engine = getattr(platform, "engine", None)
        if _retry_later(out.reason):
            _keep_for_later(thread_id, list(stretch))
            # 17-c: kept in the database too, so a restart does not lose it
            # and the night review reflects on it once the account has room.
            try:
                if engine is not None:
                    await asyncio.to_thread(keep_waiting, engine, thread_id, list(stretch))
            except Exception:  # noqa: BLE001 — it still waits in memory
                log.warning("Build library: a stretch kept for later could not be saved", exc_info=True)
        elif engine is not None:
            # Reflected on (or never to be): no longer waiting anywhere.
            await asyncio.to_thread(clear_waiting, engine, thread_id, list(stretch))
        return out

    task = loop.create_task(_run())
    _REFLECTING[thread_id] = (task, stretch)
    _track(task)

    def _done(t: asyncio.Task) -> None:
        current = _REFLECTING.get(thread_id)
        if current is not None and current[0] is t:
            _REFLECTING.pop(thread_id, None)

    task.add_done_callback(_done)
    return task


def reflecting_now(thread_id: str) -> bool:
    """17-c: is a reflection of this session running in this process right
    now? (The night review then leaves its kept stretch for later.)"""
    running = _REFLECTING.get(str(thread_id or ""))
    return bool(running is not None and not running[0].done())


def drop_noted(thread_id: str, turn_ids: Any) -> None:
    """17-c: the night review reflects on these turns now: they leave the
    session's noted stretch in memory (its idle wait stops when none is
    left), so they are never reflected on twice. Call on the loop; never
    raises."""
    gone = {str(t) for t in (turn_ids or []) if t}
    with contextlib.suppress(Exception):
        noted = _STRETCH.get(thread_id)
        if noted is None or not gone:
            return
        left = [t for t in noted if t not in gone]
        if left:
            _STRETCH[thread_id] = left
        else:
            _STRETCH.pop(thread_id, None)
            _cancel_timer(thread_id)


def take_stretch(thread_id: str) -> list[str]:
    """The session's noted turns, TAKEN (the reflect route reflects on them
    now, so the idle wait has nothing left to do)."""
    _cancel_timer(thread_id)
    return list(_STRETCH.pop(thread_id, None) or [])


def status_of(thread_id: str) -> dict[str, Any]:
    """``{due_at, running, turns}`` — when the session's next reflection is
    due (ISO; None when nothing waits for one), whether one is running now,
    and how many finished turns wait for it. In memory; never raises."""
    from datetime import datetime, timezone

    due = _DUE.get(thread_id)
    running = _REFLECTING.get(thread_id)
    return {
        "due_at": (datetime.fromtimestamp(due, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                   if due is not None else None),
        "running": bool(running is not None and not running[0].done()),
        "turns": len(_STRETCH.get(thread_id) or []),
    }


def cancel_reflections(thread_id: str, turn_ids: Any) -> int:
    """A REWIND took these turns away: they leave the session's noted stretch
    (no turn left = no idle wait), and a running reflection that covers any
    of them stops. Returns how many reflections were stopped. Call on the
    loop."""
    gone = {str(t) for t in (turn_ids or []) if t}
    if not gone:
        return 0
    noted = _STRETCH.get(thread_id)
    if noted is not None:
        left = [t for t in noted if t not in gone]
        if left:
            _STRETCH[thread_id] = left
        else:
            _STRETCH.pop(thread_id, None)
            _cancel_timer(thread_id)
    running = _REFLECTING.get(thread_id)
    if running is not None and not running[0].done() and gone & set(running[1]):
        running[0].cancel()
        return 1
    return 0


def shutdown() -> None:
    """At the daemon's shutdown: every idle wait and running reflection stops
    (a stretch not reflected on is forgotten — nothing was spent on it).
    Never raises."""
    for task in list(_PENDING):
        with contextlib.suppress(Exception):  # a task of a loop already closed
            if not task.done():
                task.cancel()
    _PENDING.clear()
    _STRETCH.clear()
    _TIMERS.clear()
    _DUE.clear()
    _REFLECTING.clear()
    # v1.423.0: the team's working-habit waits and distills stop with it
    # (only when that module was ever imported: a shutdown imports nothing).
    import sys

    if "iron_jarvis.agents.team_notes" in sys.modules:
        _team_notes_hook("shutdown")


async def drain(timeout: float = 30.0) -> None:
    """Wait for the idle waits and reflections started so far (and the ones
    they start), up to ``timeout``."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        me = asyncio.current_task()
        tasks = [t for t in list(_PENDING) if not t.done() and t is not me]
        left = end - loop.time()
        if not tasks or left <= 0:
            return
        await asyncio.wait(tasks, timeout=left)


# --------------------------------------------------------------------------- #
# the user's decisions
# --------------------------------------------------------------------------- #


def _decide(engine: Any, item_id: str, status: str) -> HarnessLibraryRecord:
    with session_scope(engine) as db:
        row = db.get(HarnessLibraryRecord, str(item_id or ""))
        if row is None:
            raise LibraryRefused("No such suggestion.", 404)
        if row.status != PROPOSED:
            raise LibraryRefused(f"This suggestion was already {row.status}.", 409)
        row.status = status
        row.decided_at = utcnow()
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)
        return row


def decline(engine: Any, item_id: str) -> HarnessLibraryRecord:
    return _decide(engine, item_id, DECLINED)


LINK_SENTENCE = (
    "The folder's .ironjarvis/harness/{name} leads outside the folder (a link), so nothing was "
    "written. Move the link away first."
)


def _is_link(path: Path) -> bool:
    """v1.423.0 review: is ``path`` ITSELF a link — a symlink, a junction,
    any NAME-SURROGATE reparse point (``git_read``'s rule: OneDrive and
    ProjFS placeholders are reparse points that hold the folder's OWN files,
    never links)? ``lstat`` never follows the last part. Missing: no. Any
    other ``OSError`` is raised (the caller refuses)."""
    import stat as _stat

    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if _stat.S_ISLNK(st.st_mode):
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc) and is_junc(path):
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if not attrs & getattr(_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        return False
    return bool((getattr(st, "st_reparse_tag", 0) or 0) & 0x20000000)


def _safe_layer_rel_parts(name: str) -> "tuple[str, ...] | None":
    """Return validated relative path segments for a harness file name, or
    None when *name* is empty, absolute, drive-relative (``C:memory.md``),
    traverses ``..``, or contains NUL / colon characters."""
    raw = str(name or "")
    if not raw or "\x00" in raw:
        return None
    norm = raw.replace("\\", "/")
    p = Path(norm)
    if p.is_absolute() or p.drive:
        return None
    parts = p.parts
    if not parts or any(seg in ("", ".", "..") or ":" in seg for seg in parts):
        return None
    return parts


def _link_problem(folder: str, name: str) -> str:
    """Why writing ``<folder>/.ironjarvis/harness/<name>`` would land
    OUTSIDE the folder ("" = it would not): the harness folder must resolve
    inside the folder, and the file must not be a link.

    v1.423.0 review: NO LINK ON THE WAY AT ALL — ``.ironjarvis``,
    ``harness``, a role brief's ``sub_agents`` and the file are each looked at
    with ``lstat``, SHALLOWEST FIRST, and the first link (a symlink, a
    junction — even one that leads back INSIDE the folder: a ``sub_agents``
    junction to ``<project>/src`` put the brief into ``src``) is refused
    before anything below it is touched; nothing is resolved or read through
    a link (``lstat`` of a deeper part would follow it, and a junction to a
    network share is a sign-in sent to that host)."""
    from ..tools.base import _network_spelling as _net_spelling
    from .components import _inside

    if _net_spelling(str(folder or "")):
        return LINK_SENTENCE.format(name=name)
    rel_parts = _safe_layer_rel_parts(name)
    if rel_parts is None:
        return LINK_SENTENCE.format(name=name)
    try:
        root = Path(folder).resolve()
    except OSError:
        return LINK_SENTENCE.format(name=name)
    hdir = _harness_dir(folder)
    # v1.423.0 / C19-A1: walk every segment under ``folder`` shallowest first
    # (``.ironjarvis``, ``harness``, any intermediate folders, and the file).
    parts = [hdir.parent, hdir]
    cur = hdir
    for seg in rel_parts:
        cur = cur / seg
        parts.append(cur)
    for part in parts:
        try:
            if _is_link(part) or (part.exists() and not _inside(part, root)):
                return LINK_SENTENCE.format(name=name)
        except OSError:
            return LINK_SENTENCE.format(name=name)
    return ""


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.ij-{new_id('w')}")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)


#: v1.510.0 (second review S11): the ledger name an accepted edit's Undo row
#: is filed under — the file tool whose own ``revert`` (``tools/undo.
#: revert_workspace_file``) puts a ``file_restore`` / ``file_delete`` back, so
#: ``POST /undo/{id}`` needs no new code (the memory review's way,
#: ``memory/proposals._journal``).
UNDO_TOOL = "write_file"
#: Refused when the Undo row cannot be written: nothing is changed.
NOT_RECORDED_SENTENCE = "The change could not be recorded for Undo, so the file was not changed."


def _journal_edit(engine: Any, row: HarnessLibraryRecord, old_bytes: "bytes | None") -> str:
    """Write the Undo row of an accepted edit BEFORE the file is written (the
    journal row is written with the intent): a ``file_restore`` holding the
    file's exact old bytes, or a ``file_delete`` for a file the edit makes,
    under the session it came from (``build:<thread>``, the session's Undo
    list) with the folder as its workspace. The old bytes ride INLINE in the
    row (the library has no app home for a blob; a harness file is small).
    Returns the action id. Raises when it cannot be written. BLOCKING."""
    import base64

    from ..core.models import PermissionMode, ToolInvocation, UndoJournal
    from ..tools.base import Reversibility
    from ..tools.undo import make_file_descriptor, sha256_bytes
    from .components import HARNESS_PARTS
    from .sessions import session_id_for

    rel = "/".join([*HARNESS_PARTS, *str(row.file).replace("\\", "/").split("/")])
    # The hash an Undo checks first (text mode: newline-invariant, read back
    # the way ``sha256_target(..., "text")`` reads it).
    after = str(row.after or "")
    post = sha256_bytes(after.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"))
    desc = make_file_descriptor(
        "", kind="file_restore" if old_bytes is not None else "file_delete", path=rel, mode="text",
        pre_sha256=sha256_bytes(old_bytes) if old_bytes is not None else None, post_sha256=post,
        exact=old_bytes is not None,
    )
    meta = json.loads(desc["pre_inline"])
    meta["workspace"] = str(row.folder)
    if old_bytes is not None:
        meta["data"] = base64.b64encode(old_bytes).decode("ascii")
    session = session_id_for(row.thread_id) if row.thread_id else "build:library"
    action_id = new_id("tool")
    words = f"Accepted a suggested edit to {rel}"
    with session_scope(engine) as db:
        db.add(ToolInvocation(
            id=action_id, session_id=session, agent_run_id="", tool=UNDO_TOOL,
            args_json=json.dumps({"path": rel, "actor": "library", "suggestion": row.id}),
            verdict=PermissionMode.ALLOW, ok=True, output=words,
            reversibility=Reversibility.REVERSIBLE.value,
        ))
        db.add(UndoJournal(
            action_id=action_id, session_id=session, agent_run_id="", tool=UNDO_TOOL,
            kind=desc["kind"], reversible=True, pre_ref=None, pre_inline=json.dumps(meta),
            pre_sha256=desc["pre_sha256"], post_sha256=desc["post_sha256"],
        ))
        db.commit()
    return action_id


def _unjournal_edit(engine: Any, action_id: str) -> None:
    """The edit was NOT made after all (its write failed, or it was put
    back): its Undo row goes, so Undo never offers a change that is not
    there. Never raises."""
    from ..core.models import ToolInvocation, UndoJournal

    try:
        with session_scope(engine) as db:
            for model in (UndoJournal, ToolInvocation):
                found = db.get(model, action_id)
                if found is not None:
                    db.delete(found)
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("removing the Undo row of a change not made failed", exc_info=True)


def accept(engine: Any, item_id: str, *, known_tools: Any = None) -> HarnessLibraryRecord:
    """Accept a proposal. A LESSON is kept (it rides the next sessions in
    that folder). A LAYER EDIT is written into the folder's harness file now —
    refused honestly when the file moved since it was proposed (``stale``),
    when the folder cannot be written, or when the folder's harness layer
    would not be valid with it (the file is put back as it was; nothing is
    left half-written). BLOCKING."""
    from .components import read_project_layer
    from .sessions import folder_problem

    row = get(engine, item_id)
    if row is None:
        raise LibraryRefused("No such suggestion.", 404)
    if row.status != PROPOSED:
        raise LibraryRefused(f"This suggestion was already {row.status}.", 409)
    if row.kind == KIND_LESSON:
        out = _decide(engine, item_id, ACCEPTED)
        _notify_share()
        return out
    if not editable_file(row.file):
        raise LibraryRefused("This suggestion names a file Iron Jarvis does not edit.", 409)
    problem = folder_problem(row.folder)
    if problem:
        raise LibraryRefused(f"The folder cannot be written now: {problem}", 409)
    # WRITES ONLY INSIDE THE FOLDER (review, v1.370.0): a `.ironjarvis` or
    # `harness` junction / link, or a harness file that is itself a link,
    # would carry the write somewhere else — refused before anything is
    # written (the validator run after the write could void the layer, never
    # take the write back).
    link = _link_problem(row.folder, row.file)
    if link:
        raise LibraryRefused(link, 409)
    current = read_layer_file(row.folder, row.file)
    if current is None or current != row.before:
        _decide(engine, item_id, STALE)
        raise LibraryRefused(STALE_SENTENCE, 409)
    path = _harness_dir(row.folder) / row.file
    existed = path.exists()
    try:
        old_bytes = path.read_bytes() if existed else None
    except OSError as exc:
        raise LibraryRefused(f"The file could not be read ({exc.strerror or exc}).", 409) from None
    # v1.510.0 (second review S11): the Undo row is written with the intent,
    # BEFORE the file changes — the edit is on the session's Undo list and
    # Undo puts the old text back. No row, no change.
    try:
        action_id = _journal_edit(engine, row, old_bytes)
    except Exception:  # noqa: BLE001 — refused in words, nothing changed
        log.warning("recording the Undo of library edit %s failed", item_id, exc_info=True)
        raise LibraryRefused(NOT_RECORDED_SENTENCE, 409) from None
    try:
        _atomic_write(path, row.after)
    except OSError as exc:
        _unjournal_edit(engine, action_id)
        raise LibraryRefused(f"The file could not be written ({exc.strerror or exc}).", 409) from None
    layer = read_project_layer(row.folder, known_tools=known_tools, session_id=None)
    if not layer.used:
        # All or nothing: put the file back exactly as it was — saved beside,
        # then swapped (v1.510.0), never truncated half-way.
        try:
            if old_bytes is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write(path, old_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            log.warning("putting %s back failed", path, exc_info=True)
        else:
            _unjournal_edit(engine, action_id)
        raise LibraryRefused(INVALID_SENTENCE.format(note=layer.note or "it could not be read"), 409)
    return _decide(engine, item_id, ACCEPTED)


def forget(engine: Any, item_id: str) -> dict[str, Any]:
    """Forget an ACCEPTED lesson (the row is deleted; it no longer rides any
    session). A proposal is declined, not forgotten; an accepted edit lives in
    the folder's own file now (edit or delete that file). BLOCKING."""
    with session_scope(engine) as db:
        row = db.get(HarnessLibraryRecord, str(item_id or ""))
        if row is None:
            raise LibraryRefused("No such lesson.", 404)
        if row.kind != KIND_LESSON or row.status != ACCEPTED:
            raise LibraryRefused("Only a kept lesson can be forgotten.", 409)
        db.delete(row)
        db.commit()
    _notify_share()
    return {"forgotten": item_id}


__all__ = [
    "EDIT_FILES",
    "Evidence",
    "LibraryRefused",
    "accept",
    "accepted_folder_lessons",
    "check_lines",
    "decline",
    "drain",
    "editable_file",
    "propose_role_brief_edit",
    "role_brief_file",
    "forget",
    "library_lines",
    "flush",
    "note_turn_finished",
    "note_turn_started",
    "reflect",
    "schedule",
    "status_of",
    "stretch_evidence",
    "turn_evidence",
    "validate_edit",
    "view",
]
