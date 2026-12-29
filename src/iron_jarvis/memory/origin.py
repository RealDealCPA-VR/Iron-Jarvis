"""Where a layered-memory entry was written, and who may be told it
(v1.501.0, north-star 1.2).

``memory_write`` used to drop ``scope_id``: two runs writing
``("session", "plan")`` shared one row, and an entry written while working in
one client's folder was recalled into any other turn. Now:

* THE KEY. A ``session`` entry is keyed by the writing session
  (:func:`session_tag`: the run's id; ``chat:<thread>`` for a saved chat). A
  ``project`` entry is keyed by the turn's project, else by its folder
  (``folder:<key>``). ``user`` and ``org`` stay one row per key, as before.
* THE STAMP. Every ``memory_write`` row carries ``origin_session`` and
  ``origin_folder`` (the folder the CLIENT WALL keyed the turn by,
  ``workmap.clients.wall.current().folder_key``; "" = none).
* THE TELLING (:func:`told`, every reader of the model's side: memory recall
  in ``fabric._memory``, ``memory_search``, ``memory_read``). A stamped row is
  told only in its scope (a ``session`` row in its own session; a ``project``
  row in its own project or folder) and only where the wall's ``may_tell``
  allows its folder and text. A wall that cannot be read tells NO stamped row
  (fail closed, as ``fabric._sessions``). The owner's own screens
  (``wall.owner_screen()``) are not walled.
* A row with no origin (written before this change, or by the owner's own
  Memory page / CLI) is told as before: the owner's existing memory is never
  hidden.

Text and one cached map read: nothing here opens a file. BLOCKING (the map
read); never raises.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

log = logging.getLogger(__name__)

#: The prefix of a ``project`` entry's scope when the turn has no project.
FOLDER_SCOPE = "folder:"


def chat_tag(thread_id: Any) -> str:
    """The session a CHAT's ``session`` entries are keyed by:
    ``chat:<thread>`` for a saved chat, "chat" for an unsaved one. The chat
    lanes pass it as their grounding call's ``memory_session`` so a chat
    recalls its own entries (and no other chat's). Never raises."""
    thread = str(thread_id or "").strip()
    return f"chat:{thread}" if thread else "chat"


def session_tag(ctx: Any) -> str:
    """The writing session as a ``session`` entry is keyed by: the run's
    id; :func:`chat_tag` for a chat turn (every chat turn's ``session_id``
    is "chat"). Never raises."""
    sid = str(getattr(ctx, "session_id", "") or "").strip()
    if sid == "chat":
        return chat_tag(getattr(ctx, "thread_id", ""))
    return sid


def _turn_folder() -> str:
    try:
        from ..workmap.clients import wall

        return str(wall.current().folder_key or "")
    except Exception:  # noqa: BLE001 — no wall: no folder
        return ""


def writer_scope(layer: str, ctx: Any) -> str | None:
    """The ``scope_id`` a ``memory_write`` from ``ctx`` keys its row by
    (module docstring, "THE KEY"). None = one row per key, as before."""
    if layer == "session":
        return session_tag(ctx) or None
    if layer == "project":
        project = str(getattr(ctx, "project_id", "") or "").strip()
        if project:
            return project
        folder = _turn_folder()
        return FOLDER_SCOPE + folder if folder else None
    return None


def writer_origin(ctx: Any) -> tuple[str, str]:
    """``(origin_session, origin_folder)`` for a ``memory_write`` from ``ctx``."""
    return session_tag(ctx), _turn_folder()


def stamped(record: Any) -> bool:
    """Did ``memory_write`` write this row (since v1.501.0)?"""
    return getattr(record, "origin_session", None) is not None


def _in_scope(record: Any, *, session: str | None, project_id: str | None, folder: str) -> bool:
    layer = str(getattr(record, "layer", "") or "")
    scope = getattr(record, "scope_id", None)
    if scope is None:
        return True
    scope = str(scope)
    if layer == "session":
        return bool(session) and scope == str(session)
    if layer == "project":
        if scope.startswith(FOLDER_SCOPE):
            return bool(folder) and scope == FOLDER_SCOPE + folder
        return bool(project_id) and scope == str(project_id)
    return True


_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _may_tell_chunked(
    wall: Any,
    turn: Any,
    cmap: Any,
    *,
    folder: str = "",
    title: str = "",
    text: str = "",
) -> bool:
    """Check *folder*, *title*, and the ENTIRE *text* against ``wall.may_tell``
    in overlapping chunks (never capped at 4,000 chars so late client names
    cannot slip past ``wall.TEXT_MAX``)."""
    full = str(text or "")
    if not wall.may_tell(turn, cmap, folder=folder, title=title, snippet=full[:_WALL_CHUNK_CHARS]):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = _WALL_CHUNK_STEP
    while pos < len(full):
        if not wall.may_tell(
            turn,
            cmap,
            folder=folder,
            title="",
            snippet=full[pos : pos + _WALL_CHUNK_CHARS],
        ):
            return False
        pos += _WALL_CHUNK_STEP
    return True


def local_only_flags(engine: Any, rows: Iterable[Any]) -> list[bool]:
    """C6-A6 (P0): One boolean per row — True when the row is Local-only (either
    ``r.local_only`` is True OR its ``origin_session`` belongs to a Local-only
    chat thread / coding session / agent ``Session``). Fails closed (True) when
    a stamped ``origin_session`` cannot be verified against *engine*. BLOCKING;
    never raises."""
    items = list(rows or ())
    if not items:
        return []
    flags = [bool(getattr(r, "local_only", False)) for r in items]
    thread_refs: dict[int, str] = {}
    session_refs: dict[int, str] = {}
    for idx, r in enumerate(items):
        if flags[idx]:
            continue
        orig = str(getattr(r, "origin_session", "") or "").strip()
        if not orig or orig == "chat":
            continue
        if orig.startswith("chat:"):
            tid = orig[len("chat:") :].split("~", 1)[0].strip()
            if tid:
                thread_refs[idx] = tid
        elif orig.startswith("build:"):
            tid = orig[len("build:") :].split("~", 1)[0].strip()
            if tid:
                thread_refs[idx] = tid
        else:
            session_refs[idx] = orig

    if thread_refs:
        if engine is None:
            for idx in thread_refs:
                flags[idx] = True
        else:
            try:
                from ..providers import egress as _egress

                lo_threads = _egress.local_only_thread_ids(engine)
            except Exception:  # noqa: BLE001 — unreadable: fail closed
                lo_threads = None
            if lo_threads is None:
                for idx in thread_refs:
                    flags[idx] = True
            else:
                for idx, tid in thread_refs.items():
                    if tid in lo_threads:
                        flags[idx] = True

    if session_refs:
        if engine is None:
            for idx in session_refs:
                flags[idx] = True
        else:
            import json as _json

            try:
                from sqlmodel import select as _select

                from ..core.db import session_scope
                from ..core.models import Session as _Session

                wanted = sorted(set(session_refs.values()))
                found_opts: dict[str, str | None] = {}
                with session_scope(engine) as db:
                    for chunk_i in range(0, len(wanted), 400):
                        chunk = wanted[chunk_i : chunk_i + 400]
                        for sid, opts_raw in db.exec(
                            _select(_Session.id, _Session.options_json).where(_Session.id.in_(chunk))  # type: ignore[attr-defined]
                        ).all():
                            found_opts[str(sid)] = opts_raw
                for idx, sid in session_refs.items():
                    if sid not in found_opts:
                        continue
                    raw = found_opts[sid]
                    if not raw:
                        continue
                    try:
                        parsed = _json.loads(raw) if isinstance(raw, str) else raw
                    except (TypeError, ValueError):
                        flags[idx] = True  # fail closed on corrupt options_json
                        continue
                    if not isinstance(parsed, dict) or (
                        "local_only" in parsed
                        and parsed["local_only"] is not False
                        and parsed["local_only"] is not None
                    ):
                        flags[idx] = True
            except Exception:  # noqa: BLE001 — unreadable: fail closed
                for idx in session_refs:
                    flags[idx] = True

    return flags


def row_is_local_only(engine: Any, row: Any) -> bool:
    """Single-row helper for :func:`local_only_flags` (used by ``mcpserver``)."""
    got = local_only_flags(engine, [row])
    return bool(got and got[0])


def told(
    engine: Any,
    records: Iterable[Any],
    *,
    session: str | None = None,
    project_id: str | None = None,
) -> list[bool]:
    """One verdict per record, in order: may the turn in flight be told it?
    (module docstring, "THE TELLING"). ``session`` / ``project_id`` are the
    turn's own (a ``session`` / ``project`` row outside them is not told).
    When ``turn.outside`` is True (e.g. external MCP tokens), unstamped rows
    are also checked with chunked ``wall.may_tell`` across ``key`` + full
    ``text`` and fail closed on any exception. Local-only memories (``r.local_only``
    or Local-only ``origin_session``) are withheld whenever
    ``not egress.may_recall_local_only_chats()`` or ``turn.outside`` (C6-A6).
    Never raises."""
    rows = list(records or ())
    if not rows:
        return []
    is_outside = False
    wall_strict = False
    lo_blocked: list[bool] = [bool(getattr(r, "local_only", False)) for r in rows]
    enforce_local_only = True
    try:
        from ..providers import egress as _egress
        from ..workmap.clients import store as client_store
        from ..workmap.clients import wall

        turn = wall.current()
        is_outside = bool(getattr(turn, "outside", False))
        has_owner = getattr(turn, "owner", None) is not None
        is_spans = bool(getattr(turn, "spans", False))
        turn_ok = bool(getattr(turn, "ok", True))
        if wall.on_owner_screen():
            return [True] * len(rows)
        try:
            enforce_local_only = is_outside or (not bool(_egress.may_recall_local_only_chats()))
        except Exception:  # noqa: BLE001 — fail closed
            enforce_local_only = True
        if enforce_local_only:
            lo_blocked = local_only_flags(engine, rows)
        else:
            lo_blocked = [False] * len(rows)
        # C4-A2 + C5-A6 (P0): Evaluate the Client Wall on unstamped rows too
        # whenever not on owner screen and either turn is outside, owned,
        # spanning, failed closed (not turn.ok), or the client map is non-empty
        # (non-client rows still pass may_tell Rule 2 unchanged).
        wall_strict = is_outside or has_owner or is_spans or (not turn_ok)
        folder = str(turn.folder_key or "")
        try:
            # H-37 review rounds 3-4: EVERY turn reads the client list where
            # it really is (``store.load_wall_map``).
            if wall_strict or engine is not None:
                cmap = client_store.load_wall_map(engine)
            else:
                cmap = None
                try:
                    cmap = client_store.load_wall_map(None)
                except Exception:  # noqa: BLE001 — bare test without DB
                    cmap = None
            if cmap is not None and not isinstance(cmap, client_store.ClientMap):
                cmap = None
        except Exception:  # noqa: BLE001 — unreadable: fail closed
            log.debug("memory: the client record could not be read", exc_info=True)
            cmap = None
        has_clients = bool(
            cmap is not None
            and (cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names)
        )
        wall_active = wall_strict or has_clients or bool(folder) or (engine is not None and cmap is None)
        if not wall_active and not any(stamped(r) for r in rows):
            return [not blocked for blocked in lo_blocked]
        out: list[bool] = []
        for idx, r in enumerate(rows):
            if lo_blocked[idx]:
                out.append(False)
                continue
            if is_outside:
                if cmap is None or not turn.ok:
                    out.append(False)
                    continue
                layer = str(getattr(r, "layer", "") or "").strip().lower()
                scope_id = getattr(r, "scope_id", None)
                if layer in ("project", "session") and scope_id is not None:
                    out.append(False)
                    continue
                origin_folder = str(getattr(r, "origin_folder", "") or "")
                scope_folder = (
                    scope_id[len(FOLDER_SCOPE) :]
                    if isinstance(scope_id, str) and scope_id.startswith(FOLDER_SCOPE)
                    else ""
                )
                key = str(getattr(r, "key", "") or "")
                full_text = str(getattr(r, "text", "") or "")
                if scope_folder and not wall.may_tell(turn, cmap, folder=scope_folder, title=key):
                    out.append(False)
                    continue
                out.append(
                    _may_tell_chunked(
                        wall,
                        turn,
                        cmap,
                        folder=origin_folder,
                        title=key,
                        text=full_text,
                    )
                )
                continue
            if not stamped(r):
                if wall_active:
                    if not turn.ok or cmap is None:
                        out.append(False)
                        continue
                    scope_id = getattr(r, "scope_id", None)
                    origin_folder = str(getattr(r, "origin_folder", "") or "")
                    scope_folder = (
                        scope_id[len(FOLDER_SCOPE) :]
                        if isinstance(scope_id, str) and scope_id.startswith(FOLDER_SCOPE)
                        else ""
                    )
                    key = str(getattr(r, "key", "") or "")
                    full_text = str(getattr(r, "text", "") or "")
                    if scope_folder and not wall.may_tell(
                        turn, cmap, folder=scope_folder, title=key
                    ):
                        out.append(False)
                        continue
                    out.append(
                        _may_tell_chunked(
                            wall,
                            turn,
                            cmap,
                            folder=origin_folder,
                            title=key,
                            text=full_text,
                        )
                    )
                    continue
                out.append(True)
                continue
            # A record that cannot be read tells nothing to a turn that read
            # fine; a turn that already failed closed keeps to exactly its
            # folder (``may_tell`` rule 1 needs no record).
            if (cmap is None and turn.ok) or not _in_scope(
                r, session=session, project_id=project_id, folder=folder
            ):
                out.append(False)
                continue
            out.append(
                _may_tell_chunked(
                    wall,
                    turn,
                    cmap or client_store.EMPTY_MAP,
                    folder=str(getattr(r, "origin_folder", "") or ""),
                    title=str(getattr(r, "key", "") or ""),
                    text=str(getattr(r, "text", "") or ""),
                )
            )
        return out
    except Exception:  # noqa: BLE001 — fail closed for strict/outside turns; unstamped only for open owner
        log.debug("memory: the client wall could not be read", exc_info=True)
        if is_outside or wall_strict:
            return [False] * len(rows)
        return [
            (not stamped(r)) and (not lo_blocked[idx])
            for idx, r in enumerate(rows)
        ]


__all__ = [
    "FOLDER_SCOPE",
    "chat_tag",
    "session_tag",
    "stamped",
    "told",
    "writer_origin",
    "writer_scope",
]
