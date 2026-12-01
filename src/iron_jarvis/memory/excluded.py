"""What the owner said not to bring up again (next leaps 15-b, master plan R3.20).

Idea 15, "See what it remembered, and correct it". A reply's ``used`` list
(``memory/used.py``) names what Iron Jarvis was given from memory. For an
item kept OUTSIDE a store Iron Jarvis edits for the owner (a note in a memory
base, an earlier chat, an agent run, a file, a piece of earlier work, project
knowledge), "That's wrong" cannot change the thing itself: a note is never
edited for the owner (decision D-15.2). It can only stop USING it. This module
is that list: one row per ``(kind, ref)``, where ``ref`` is the item's own id
as the reply carried it (``used.item_ref``, the mask applied).

WHO READS IT. Every place that recalls such an item into a prompt asks
:func:`refs` once per read and leaves an excluded one out:

* ``memory.fabric.MemoryFabric.recall`` (notes, chats, runs, files, project
  knowledge: every store it asks, by the ``used`` kind of its hits);
* ``daemon.chat_turn._connector_memory_block`` (a toggled memory base's notes);
* ``workmap.lookup.Reader.allowed`` (earlier work, for every reader of the
  record: the chat's block, ``work_history``, the folder card, open items).

So a prompt with nothing excluded is byte for byte what it was before 15-b.

UNSURE KEEPS MEMORY. A list that cannot be read excludes nothing (the log
says so): this is the owner's "don't bring this up", not a wall. The client
wall and the Local only rule are walls and stay where they are.

The Memory page lists every row with "Use again" (:func:`listing`,
``GET /memory/excluded``), with its count, so the list never grows silently.
Every add and every "Use again" is recorded with its Undo
(``memory/fix.py``). BLOCKING (SQLite): callers on the loop use
``asyncio.to_thread``. Never raises out of :func:`refs`.

Registered in ``core.db._LATE_MODEL_MODULES``.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

#: The kinds that are excluded rather than changed (D-15.2: never edited for
#: the owner). ``memory`` entries, preferences, a client's preferences and
#: recaps are changed at their source instead (``memory/fix.py``).
KINDS: tuple[str, ...] = ("note", "chat", "run", "file", "work", "project")
#: The most rows the Memory page is sent at once (each one is listed there).
LIST_MAX = 500


class MemoryExcluded(SQLModel, table=True):
    """One thing the owner said not to bring up again."""

    __tablename__ = "memoryexcluded"

    id: str = Field(default_factory=lambda: new_id("excl"), primary_key=True)
    #: One of :data:`KINDS`.
    kind: str = Field(default="", index=True)
    #: The item's id as its reply carried it (``memory.used.item_ref``).
    ref: str = Field(default="", index=True)
    #: The item's label as its reply carried it (masked, at most 80).
    label: str = ""
    #: Where it lives, for "open it where it lives" (an app path or an https
    #: address), or "".
    href: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


def _engine_ok(engine: Any) -> bool:
    return engine is not None


def refs(engine: Any, kinds: "tuple[str, ...] | None" = None) -> "dict[str, frozenset[str]]":
    """``{kind: frozenset(refs)}`` of what is excluded now (only ``kinds``
    when given). ``{}`` when nothing is, or the list cannot be read
    (unsure keeps memory: module docstring). BLOCKING. Never raises."""
    if not _engine_ok(engine):
        return {}
    try:
        from ..core.db import session_scope

        stmt = select(MemoryExcluded.kind, MemoryExcluded.ref)
        if kinds:
            stmt = stmt.where(MemoryExcluded.kind.in_(list(kinds)))  # type: ignore[attr-defined]
        out: dict[str, set[str]] = {}
        with session_scope(engine) as db:
            for kind, ref in db.exec(stmt):
                out.setdefault(str(kind), set()).add(str(ref))
        return {k: frozenset(v) for k, v in out.items()}
    except Exception:  # noqa: BLE001 — unsure: nothing is excluded, memory is kept
        log.warning("memory: the list of what not to bring up could not be read; nothing is left out",
                    exc_info=True)
        return {}


#: An earlier chat and its piece of earlier work (``workmap`` id ``chat:<id>``,
#: with its recap) are ONE conversation: "Don't bring this up again" on either
#: leaves out both (review of 15-b).
_CHAT_WORK = "chat:"


def _twin(kind: str, ref: str) -> "tuple[str, str] | None":
    if kind == "chat" and ref:
        return "work", _CHAT_WORK + ref
    if kind == "work" and ref.startswith(_CHAT_WORK) and len(ref) > len(_CHAT_WORK):
        return "chat", ref[len(_CHAT_WORK):]
    return None


def is_excluded(table: "dict[str, frozenset[str]]", kind: str, ref: object) -> bool:
    """Is ``ref`` (a source's own ref, masked here the way the reply masked
    it) of ``kind`` in ``table`` (:func:`refs`)? An earlier chat and its
    piece of work (``chat:<id>``) are one conversation: either one on the
    list leaves out both. Pure; never raises."""
    if not table:
        return False
    try:
        from .used import item_ref

        rid = item_ref(ref)
        if rid in (table.get(kind) or ()):
            return True
        twin = _twin(kind, rid)
        return bool(twin) and twin[1] in (table.get(twin[0]) or ())
    except Exception:  # noqa: BLE001 — a ref that cannot be masked is not excluded
        return False


def find(engine: Any, kind: str, ref: str) -> "dict[str, Any] | None":
    """The row for ``(kind, ref)`` as a dict, or None. BLOCKING."""
    from ..core.db import session_scope

    with session_scope(engine) as db:
        row = db.exec(select(MemoryExcluded).where(
            MemoryExcluded.kind == kind, MemoryExcluded.ref == ref)).first()
        return _view(row) if row is not None else None


def add(engine: Any, kind: str, ref: str, label: str = "", href: str = "") -> "dict[str, Any] | None":
    """Exclude ``(kind, ref)``. The new row as a dict, or None when it was
    already excluded (nothing changed, nothing to undo). RAISES ValueError
    for a kind that is changed at its source instead. BLOCKING."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is not excluded; it is changed where it is kept")
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("there is nothing to exclude")
    from ..core.db import session_scope

    with session_scope(engine) as db:
        have = db.exec(select(MemoryExcluded).where(
            MemoryExcluded.kind == kind, MemoryExcluded.ref == ref)).first()
        if have is not None:
            return None
        row = MemoryExcluded(kind=kind, ref=ref, label=str(label or "")[:80], href=str(href or "")[:300])
        db.add(row)
        db.commit()
        db.refresh(row)
        return _view(row)


def remove(engine: Any, kind: str, ref: str) -> "dict[str, Any] | None":
    """Use ``(kind, ref)`` again: the row that was removed, or None when it
    was not excluded. BLOCKING."""
    from ..core.db import session_scope

    with session_scope(engine) as db:
        row = db.exec(select(MemoryExcluded).where(
            MemoryExcluded.kind == kind, MemoryExcluded.ref == ref)).first()
        if row is None:
            return None
        out = _view(row)
        db.delete(row)
        db.commit()
        return out


def by_id(engine: Any, row_id: str) -> "dict[str, Any] | None":
    """The row ``row_id`` as a dict, or None. BLOCKING."""
    from ..core.db import session_scope

    with session_scope(engine) as db:
        row = db.get(MemoryExcluded, str(row_id or ""))
        return _view(row) if row is not None else None


def listing(engine: Any) -> "dict[str, Any]":
    """``{count, items}`` for the Memory page, the newest first: every row
    (at most :data:`LIST_MAX` sent; ``count`` is all of them). BLOCKING."""
    from sqlalchemy import func

    from ..core.db import session_scope

    with session_scope(engine) as db:
        count = int(db.exec(select(func.count()).select_from(MemoryExcluded)).one() or 0)
        rows = list(db.exec(select(MemoryExcluded).order_by(
            MemoryExcluded.created_at.desc()).limit(LIST_MAX)))  # type: ignore[attr-defined]
        return {"count": count, "items": [_view(r) for r in rows]}


def _view(row: MemoryExcluded) -> dict[str, Any]:
    when = row.created_at.isoformat() if isinstance(row.created_at, datetime) else ""
    return {"id": row.id, "kind": row.kind, "ref": row.ref, "label": row.label, "href": row.href,
            "created_at": when}


__all__ = ["KINDS", "LIST_MAX", "MemoryExcluded", "add", "by_id", "find", "is_excluded", "listing",
           "refs", "remove"]
