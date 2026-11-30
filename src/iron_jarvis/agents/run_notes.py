"""A NOTE TO A RUN WHILE IT WORKS (idea 39, phase 39-b).

A chat turn and a coding session already take a steer note mid-reply
(``core/turns.TurnRegistry.steer``, ``POST /chat/turns/{id}/steer``). An agent
run (a team's objective, a hand-off) took nothing but Stop. Now the live card
a big task shows in the chat that started it has a box: what is typed there is
kept on the run (:class:`RunNote`, one row per note) and the run reads its
unread notes at the top of its NEXT step, as the user's own words
(``agents/runtime``, beside the team's talk), so nothing waits on a window
being open and a restart loses nothing (an unread note is read when the run
picks up again).

* :func:`add_note` keeps a note for a run that is still going (active or
  queued) and refuses one for a run that ended, in words
  (:data:`ENDED_WORDS`), never a silent success;
* :func:`take_unread` returns the run's unread notes, oldest first, and marks
  them read in the same write (a note is read exactly once);
* :func:`notes_for` lists a run's notes for its card (read or not yet);
* :func:`left_unread` counts the notes a run that ENDED never read (one sent
  during its last step: notes are read only at the top of a step), so the
  card says so in words (:data:`UNREAD_WORDS`) instead of leaving
  "Note sent" as the last word (39-b review).

Every function is BLOCKING (SQLite): a caller on the loop hops off it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.ids import new_id, utcnow
from ..core.logging import get_logger

log = get_logger(__name__)

#: The longest note kept (a note is a sentence or two, never a document).
MAX_NOTE_CHARS = 2000
#: How many notes one run keeps (a card's box, not a chat).
MAX_NOTES_PER_RUN = 50
#: The words a note to a run that ended is refused with.
ENDED_WORDS = "This task has ended, so the note was not sent. Start a new one from the chat."
#: ... a note to a run that is not known.
GONE_WORDS = "That task could not be found."
#: ... an empty note.
EMPTY_WORDS = "Write a note first."
#: ... a note longer than :data:`MAX_NOTE_CHARS`.
LONG_WORDS = "That note is too long. Keep it to a few sentences."
#: ... a run that already holds :data:`MAX_NOTES_PER_RUN`.
FULL_WORDS = "This task already has as many notes as it can take."
#: What an ended run's card says when a note it accepted was never read
#: (it arrived during the last step; nothing reads a note after that).
UNREAD_WORDS = (
    "Your note arrived after the last step, so it was not read. "
    "Start a new task with it from the chat."
)
#: What the run reads in front of the user's note (the note is the user's own
#: words; the frame says only when they were sent).
READ_HEADER = "A note from me, sent while you were working:"

#: The run states that still read notes.
_GOING = ("active", "queued")


class RunNote(SQLModel, table=True):
    """One note the user sent to an agent run while it worked."""

    id: str = Field(default_factory=lambda: new_id("note"), primary_key=True)
    session_id: str = Field(index=True)
    text: str = ""
    at: datetime = Field(default_factory=utcnow)
    #: When the run read it (None: not read yet).
    read_at: datetime | None = None


class NoteRefused(Exception):
    """A note that was not kept; ``str(exc)`` is the sentence to show and
    ``status`` the HTTP status a route answers with."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.status = status


def _clean(text: Any) -> str:
    return str(text or "").strip()


def _status_of(row: Any) -> str:
    status = getattr(row, "status", None)
    return str(getattr(status, "value", status) or "").strip().lower()


def add_note(engine: Any, session_id: str, text: Any) -> dict[str, Any]:
    """Keep ``text`` as a note for the run ``session_id``. Returns the note
    (``{id, session_id, text, at, read_at}``). Raises :class:`NoteRefused` in
    words: an empty note (400), one too long (413), an unknown run (404), a run that ended or
    holds :data:`MAX_NOTES_PER_RUN` already (409). BLOCKING."""
    from ..core.db import session_scope
    from ..core.models import Session

    note = _clean(text)
    if not note:
        raise NoteRefused(EMPTY_WORDS, 400)
    if len(note) > MAX_NOTE_CHARS:
        raise NoteRefused(LONG_WORDS, 413)
    sid = str(session_id or "").strip()
    with session_scope(engine) as db:
        row = db.get(Session, sid) if sid else None
        if row is None:
            raise NoteRefused(GONE_WORDS, 404)
        if _status_of(row) not in _GOING:
            raise NoteRefused(ENDED_WORDS, 409)
        held = list(db.exec(select(RunNote.id).where(RunNote.session_id == sid)))
        if len(held) >= MAX_NOTES_PER_RUN:
            raise NoteRefused(FULL_WORDS, 409)
        rec = RunNote(session_id=sid, text=note)
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return _view(rec)


def take_unread(engine: Any, session_id: str) -> list[str]:
    """The run's unread notes, oldest first, each marked read in the same
    write (read exactly once). [] for none, a junk id or a failed read: a
    note is never worth breaking a step over. BLOCKING; never raises."""
    sid = str(session_id or "").strip()
    if not sid or engine is None:
        return []
    try:
        from ..core.db import session_scope

        with session_scope(engine) as db:
            rows = list(
                db.exec(
                    select(RunNote)
                    .where(RunNote.session_id == sid, RunNote.read_at.is_(None))  # type: ignore[union-attr]
                    .order_by(RunNote.at)  # type: ignore[arg-type]
                )
            )
            if not rows:
                return []
            now = utcnow()
            out: list[str] = []
            for r in rows:
                r.read_at = now
                db.add(r)
                if r.text.strip():
                    out.append(r.text.strip())
            db.commit()
            return out
    except Exception:  # noqa: BLE001 — a note never breaks a run
        log.warning("could not read the notes of run %s", sid, exc_info=True)
        return []


def read_message(notes: list[str]) -> str:
    """The ONE user-role message a step reads its notes as: the header, then
    each note as the user wrote it. "" for none. Pure."""
    kept = [n for n in (str(x or "").strip() for x in notes or []) if n]
    if not kept:
        return ""
    return READ_HEADER + "\n\n" + "\n\n".join(kept)


def notes_for(engine: Any, session_id: str) -> list[dict[str, Any]]:
    """A run's notes for its card, oldest first. BLOCKING; never raises."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    try:
        from ..core.db import session_scope

        with session_scope(engine) as db:
            rows = db.exec(
                select(RunNote).where(RunNote.session_id == sid).order_by(RunNote.at)  # type: ignore[arg-type]
            )
            return [_view(r) for r in rows]
    except Exception:  # noqa: BLE001
        log.warning("could not list the notes of run %s", sid, exc_info=True)
        return []


def left_unread(engine: Any, session_id: str) -> int:
    """How many notes the run ``session_id`` accepted and never read, once it
    has ENDED (0 while it is still going: its next step reads them, and 0 for
    an unknown run). BLOCKING; never raises (0 on a failed read)."""
    sid = str(session_id or "").strip()
    if not sid or engine is None:
        return 0
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            row = db.get(Session, sid)
            if row is None or _status_of(row) in _GOING:
                return 0
            ids = db.exec(
                select(RunNote.id).where(RunNote.session_id == sid, RunNote.read_at.is_(None))  # type: ignore[union-attr]
            )
            return len(list(ids))
    except Exception:  # noqa: BLE001
        log.warning("could not count the unread notes of run %s", sid, exc_info=True)
        return 0


def _iso(when: Any) -> "str | None":
    return when.isoformat() if isinstance(when, datetime) else None


def _view(r: RunNote) -> dict[str, Any]:
    return {
        "id": r.id,
        "session_id": r.session_id,
        "text": r.text,
        "at": _iso(r.at),
        "read_at": _iso(r.read_at),
    }


__all__ = [
    "ENDED_WORDS",
    "MAX_NOTE_CHARS",
    "NoteRefused",
    "READ_HEADER",
    "RunNote",
    "UNREAD_WORDS",
    "add_note",
    "left_unread",
    "notes_for",
    "read_message",
    "take_unread",
]
