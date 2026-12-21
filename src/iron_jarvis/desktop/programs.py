"""The programs Jarvis may read (next leaps 35-a, D-35.2): the ``desktopapp``
table, and the user's own additions to the never list (``desktopnever``).

One row per program, keyed by its program file's full path (lower case):

* ``access``: ``off`` (the user said No, or switched it off), ``read`` (it may
  read the program's windows) or ``act`` (it may read them and act in them:
  press, type, choose, a key from a short list; next leaps 35-b).
* ``act_asked``: the user already answered about ACTING in this program (its
  card's Allow or No, or a person's Read only / Read and act choice under
  Settings). Reading and acting are separate answers (D-35.2): a program that
  may be read is asked about acting once, the first time Jarvis needs to act
  in it (:meth:`DesktopPrograms.answer_act`); after a No it stays ``read``
  and is not asked again.
* ``publisher``: the company the program names itself after, as it was when
  the user answered. A program whose publisher changed, or the same name from
  a NEW path (a new row), is asked about again.
* ``unattended``: "may run with nobody there" (35-c). Only the person's Allow
  on a schedule's row turns it on (:meth:`DesktopPrograms.mark_unattended`,
  every program of the task in one transaction); every switch, answer and
  never-list addition clears it, and Settings can only turn it off
  (:meth:`DesktopPrograms.unattended_off`).

A program with NO row is asked about once, by name, the first time Jarvis
needs to read it ("Let Jarvis read windows of Notepad?"); Allow writes
``read``, Deny writes ``off`` (an answer, kept like Allow); a card that was
stopped or never shown writes nothing.

:meth:`DesktopPrograms.answer` checks and writes in ONE transaction: the yes
lands only on the row that was asked about (none, or the same access and
publisher), so a switch the user flipped in Settings while the card was open
is never overwritten by the card's answer. Every write here takes SQLite's
writer slot BEFORE its first read (``BEGIN IMMEDIATE``, :func:`_writing`):
pysqlite runs a leading SELECT outside any transaction, so without it a
Settings switch or a never-list addition could commit between the check and
the write and be written over.

The never list's own rows (``desktopnever``): a name or a program file the
user added. There is no way to remove one: no method, route or tool (D-35.1).

Every method here is BLOCKING (SQLite): call it through ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlmodel import Field, Session, SQLModel, select

from ..core.ids import utcnow

log = logging.getLogger("iron_jarvis.desktop.programs")

ACCESS_OFF = "off"
ACCESS_READ = "read"
ACCESS_ACT = "act"
PROGRAM_ACCESS: tuple[str, ...] = (ACCESS_OFF, ACCESS_READ, ACCESS_ACT)
#: What a person may set from Settings (35-b adds acting: "Read and act").
SETTABLE: tuple[str, ...] = (ACCESS_OFF, ACCESS_READ, ACCESS_ACT)
#: What the reading card's answer writes (acting is its own card's answer).
READ_ANSWERS: tuple[str, ...] = (ACCESS_OFF, ACCESS_READ)
#: The longest name the never list keeps.
NEVER_NAME_MAX = 260
#: The most additions the never list keeps (a typing loop must not grow it).
NEVER_MAX = 200


class NeverRefused(ValueError):
    """The never list refused an addition. Its text is a sentence written for
    the user (shown as it stands by ``POST /desktop/never``)."""


class DesktopApp(SQLModel, table=True):
    """One program and what Jarvis may do in its windows."""

    __tablename__ = "desktopapp"

    program_path: str = Field(primary_key=True)
    publisher: str = ""
    name: str = ""
    access: str = ACCESS_OFF
    #: 35-b: the user answered about acting here (see the module docstring).
    act_asked: bool = False
    unattended: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None


class DesktopNever(SQLModel, table=True):
    """A program the user added to the list Jarvis never touches."""

    __tablename__ = "desktopnever"

    name: str = Field(primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)


def clean_path(raw: Any) -> str:
    """A program path as a key: back slashes, trimmed, lower case."""
    text = str(raw or "").strip().strip('"').replace("/", "\\")
    return text.casefold()


def clean_never_name(raw: Any) -> str:
    """A never-list addition as kept: one line, trimmed, lower case."""
    text = " ".join(str(raw or "").split()).strip().strip('"').casefold()
    return text[:NEVER_NAME_MAX]


@contextmanager
def _writing(engine: Any) -> Iterator[Session]:
    """A session whose transaction holds SQLite's writer slot from its FIRST
    statement (``BEGIN IMMEDIATE``), so a check and the write it guards are
    one transaction no other writer can commit inside. Same reasoning as
    ``SearchIndex._begin_immediate``. A failure to take the slot UP FRONT
    (another engine) degrades to the deferred transaction, logged."""
    with Session(engine) as db:
        try:
            raw = db.connection().connection
            driver = getattr(raw, "driver_connection", None) or raw
            if not getattr(driver, "in_transaction", False):
                cur = raw.cursor()
                try:
                    cur.execute("BEGIN IMMEDIATE")
                finally:
                    cur.close()
        except Exception:  # noqa: BLE001 — degrade to a deferred transaction
            log.debug("BEGIN IMMEDIATE unavailable; using a deferred transaction", exc_info=True)
        yield db


def _row(rec: DesktopApp) -> dict[str, Any]:
    return {
        "program_path": rec.program_path,
        "publisher": rec.publisher or "",
        "name": rec.name or "",
        "access": rec.access if rec.access in PROGRAM_ACCESS else ACCESS_OFF,
        "act_asked": bool(rec.act_asked),
        "unattended": bool(rec.unattended),
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
        "last_used_at": rec.last_used_at.isoformat() if rec.last_used_at else None,
    }


class DesktopPrograms:
    """The ``desktopapp`` and ``desktopnever`` rows. BLOCKING."""

    #: H-33 (35-c's validator): called with the program files whose "may run
    #: with nobody there" a write took back (every answer, switch, never-list
    #: addition and Turn off), after that write committed, so every
    #: schedule's yes for them goes too (``desktop/replay.take_back``, wired
    #: by ``replay.wire_take_back``). Before, only the flag went, and the next
    #: Allow on another schedule in that program brought every earlier yes
    #: back with it.
    on_taken_back: Any = None

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        for table in (DesktopApp, DesktopNever):
            try:
                table.__table__.create(engine, checkfirst=True)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — the reconciler creates it too
                pass

    def _taken_back(self, paths: list[str]) -> None:
        """Tell :attr:`on_taken_back` (outside the write's transaction).
        Never raises."""
        hook = self.on_taken_back
        keys = sorted({p for p in paths if p})
        if hook is None or not keys:
            return
        try:
            hook(keys)
        except Exception:  # noqa: BLE001 — the flag is off; the run checks it too
            log.warning("the schedules' yeses for %s could not be taken back", keys, exc_info=True)

    # ----------------------------------------------------------------- reads --

    def all(self) -> list[dict[str, Any]]:
        with Session(self._engine) as db:
            rows = db.exec(select(DesktopApp)).all()
        return sorted((_row(r) for r in rows), key=lambda r: (r["name"].casefold(), r["program_path"]))

    def get(self, path: Any) -> dict[str, Any] | None:
        key = clean_path(path)
        if not key:
            return None
        with Session(self._engine) as db:
            rec = db.get(DesktopApp, key)
            return _row(rec) if rec is not None else None

    def find(self, words: Any) -> list[dict[str, Any]]:
        """Rows whose name, file name or path the words name (exact, case
        ignored; else the name contains them)."""
        want = " ".join(str(words or "").split()).casefold()
        if not want:
            return []
        rows = self.all()
        exact = [
            r for r in rows
            if want in (r["name"].casefold(), r["program_path"], r["program_path"].rsplit("\\", 1)[-1],
                        r["program_path"].rsplit("\\", 1)[-1].removesuffix(".exe"))
        ]
        if exact:
            return exact
        return [r for r in rows if want in r["name"].casefold()]

    # ---------------------------------------------------------------- writes --

    def answer(
        self,
        path: Any,
        *,
        name: str,
        publisher: str,
        access: str,
        expect: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Write the answer to the card that asked about ``path``, in ONE
        transaction, only while the row is still what the card was shown
        about (``expect``: the row read before asking, or None for no row).
        Returns the row written, or None when the row changed meanwhile (the
        answer is then dropped: what the user set in Settings stands).
        Raises ``PermissionError`` for a ``read`` answer about a program the
        never list names, the user's additions read in the same transaction
        (one added while the card was open is honoured, D-35.1)."""
        key = clean_path(path)
        if not key:
            raise ValueError("a program needs its file's full path")
        if access not in READ_ANSWERS:
            raise ValueError("access must be off or read")
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key)
            now = _row(rec) if rec is not None else None
            if not _same(now, expect):
                return None
            if access != ACCESS_OFF:
                _refuse_never(db, key, name, publisher)
            if rec is None:
                rec = DesktopApp(program_path=key)
            rec.name = str(name or "")[:200]
            rec.publisher = str(publisher or "")[:200]
            rec.access = access
            # A reading answer (a new program, or one whose publisher
            # changed) is never an answer about acting: that is asked anew.
            rec.act_asked = False
            rec.unattended = False
            db.add(rec)
            db.commit()
            db.refresh(rec)
            out = _row(rec)
        self._taken_back([key])
        return out

    def answer_act(self, path: Any, *, allow: bool, expect: dict[str, Any]) -> dict[str, Any] | None:
        """Write the answer to the card that asked about ACTING in ``path``
        (35-b, D-35.2), in ONE transaction, only while the row is still the
        one the card was shown about (``expect``: same access, publisher and
        ``act_asked``). Allow writes ``act``; No keeps ``read``; both mark
        the question answered, so it is not asked again. Returns the row
        written, or None when it changed meanwhile (the answer is dropped).
        Raises ``PermissionError`` for an Allow about a program the never
        list names, the user's additions read in the same transaction."""
        key = clean_path(path)
        if not key:
            raise ValueError("a program needs its file's full path")
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key)
            now = _row(rec) if rec is not None else None
            if (
                rec is None
                or not _same(now, expect)
                # H-15: the card named the program by its name too (its file
                # is the row's key: the row is read by that path).
                or now.get("name") != (expect or {}).get("name")
                or bool(now.get("act_asked")) != bool((expect or {}).get("act_asked"))
                or now.get("access") != ACCESS_READ
            ):
                return None
            if allow:
                _refuse_never(db, rec.program_path, rec.name, rec.publisher)
                rec.access = ACCESS_ACT
            rec.act_asked = True
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return _row(rec)

    def register_off(self, path: Any, *, name: str = "", publisher: str = "") -> dict[str, Any]:
        """Ensure ``path`` has a row in ``desktopapp`` starting at ``off``.

        If a row already exists, its access is preserved (never elevated or
        downgraded silently). Used when a user adds a local program via the
        Plug-ins add box so it appears on the Programs screen ready for their
        explicit permission choice.
        """
        key = clean_path(path)
        if not key:
            raise ValueError("a program needs its file's full path")
        display = str(name or "").strip() or key.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key)
            if rec is None:
                rec = DesktopApp(
                    program_path=key,
                    name=display,
                    publisher=str(publisher or "").strip(),
                    access=ACCESS_OFF,
                    act_asked=False,
                    unattended=False,
                )
                db.add(rec)
                db.commit()
                db.refresh(rec)
            return _row(rec)

    def set_access(self, path: Any, access: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """Set an EXISTING row's access (Settings, chat, an Undo). Returns
        ``(before, after)``; raises ``KeyError`` for no row. One transaction.
        ``unattended`` is cleared with anything but ``act``. Raises
        ``PermissionError`` for switching ON a program the never list names
        (checked in the same transaction)."""
        key = clean_path(path)
        if access not in PROGRAM_ACCESS:
            raise ValueError("access must be off, read or act")
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key) if key else None
            if rec is None:
                raise KeyError(key)
            if access != ACCESS_OFF:
                _refuse_never(db, rec.program_path, rec.name, rec.publisher)
            before = _row(rec)
            rec.access = access
            if access != ACCESS_ACT:
                rec.unattended = False
            db.add(rec)
            db.commit()
            db.refresh(rec)
            after = _row(rec)
        if access != ACCESS_ACT:
            self._taken_back([key])
        return before, after

    def switch(
        self, path: Any, access: str, *, expect: str | None = None, answers_act: bool = False
    ) -> dict[str, Any]:
        """A person's switch (Settings, an Undo press): set an EXISTING row's
        access, checked and written in ONE transaction. Raises ``KeyError``
        (no row), ``PermissionError`` (switching on a program the never list
        names, the user's additions read in the same transaction) or
        ``LookupError`` (``expect`` given and the row's access is not it).
        ``answers_act``: the press was a choice about acting too (Settings'
        Read only / Read and act), so Jarvis does not ask about acting
        later; an Undo press leaves that as it was."""
        key = clean_path(path)
        if access not in SETTABLE:
            raise ValueError("access must be off, read or act")
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key) if key else None
            if rec is None:
                raise KeyError(key)
            if expect is not None and rec.access != expect:
                raise LookupError(rec.access)
            if access != ACCESS_OFF:
                _refuse_never(db, rec.program_path, rec.name, rec.publisher)
            rec.access = access
            if access == ACCESS_ACT or (answers_act and access == ACCESS_READ):
                rec.act_asked = True
            rec.unattended = False
            db.add(rec)
            db.commit()
            db.refresh(rec)
            out = _row(rec)
        self._taken_back([key])
        return out

    def mark_unattended(self, programs: dict[str, str]) -> list[dict[str, Any]]:
        """35-c: the person's yes on a schedule's row: every program named
        (``{path: publisher as the task recorded it}``) "may run with nobody
        there". ONE transaction for all of them, holding the writer slot from
        its first read: each row must exist, be ``act`` and be the same
        publisher's, and the never list (the user's additions read inside it)
        must not name it; otherwise nothing at all is written and
        ``LookupError`` (no row, not ``act``, another publisher) or
        ``PermissionError`` (the never list) names the first program that
        failed. Returns the rows written."""
        keys = {clean_path(p): str(pub or "") for p, pub in (programs or {}).items() if clean_path(p)}
        if not keys:
            raise LookupError("")
        with _writing(self._engine) as db:
            recs: list[DesktopApp] = []
            for key, publisher in sorted(keys.items()):
                rec = db.get(DesktopApp, key)
                if rec is None or rec.access != ACCESS_ACT or str(rec.publisher or "") != publisher:
                    raise LookupError(key)
                _refuse_never(db, rec.program_path, rec.name, rec.publisher)
                recs.append(rec)
            for rec in recs:
                rec.unattended = True
                db.add(rec)
            db.commit()
            out = []
            for rec in recs:
                db.refresh(rec)
                out.append(_row(rec))
            return out

    def unattended_off(self, path: Any) -> dict[str, Any]:
        """35-c: "may run with nobody there" taken back (Settings › Programs,
        a failed yes put back). Never turns it ON. Raises ``KeyError`` for no
        row. One transaction."""
        key = clean_path(path)
        with _writing(self._engine) as db:
            rec = db.get(DesktopApp, key) if key else None
            if rec is None:
                raise KeyError(key)
            rec.unattended = False
            db.add(rec)
            db.commit()
            db.refresh(rec)
            out = _row(rec)
        # H-33: every schedule's yes for it goes too (Settings › Programs'
        # Turn off says so): each needs its own two-press Allow again.
        self._taken_back([key])
        return out

    def touch(self, path: Any) -> None:
        """Stamp ``last_used_at``. Never raises."""
        key = clean_path(path)
        if not key:
            return
        try:
            with Session(self._engine) as db:
                rec = db.get(DesktopApp, key)
                if rec is None:
                    return
                rec.last_used_at = utcnow()
                db.add(rec)
                db.commit()
        except Exception:  # noqa: BLE001 — a stamp must never fail a read
            pass

    # ------------------------------------------------------- the never list --

    def never_names(self) -> list[str]:
        """The user's own additions, oldest first. Never raises (an
        unreadable list refuses nothing more; the fixed list still holds)."""
        try:
            with Session(self._engine) as db:
                rows = db.exec(select(DesktopNever)).all()
        except Exception:  # noqa: BLE001
            return []
        return [r.name for r in sorted(rows, key=lambda r: (r.created_at or utcnow(), r.name))]

    def never_add(self, raw: Any) -> tuple[str, bool]:
        """Add a name or a program file to the never list. Returns ``(name,
        added)``; ``added`` is False when it was already there. Also switches
        a program row it names OFF, in the same transaction. There is no
        removal (D-35.1)."""
        name = clean_never_name(raw)
        if not name:
            raise NeverRefused("Say which program: its name or its program file, like notes.exe.")
        from .never import matches_extra  # noqa: PLC0415

        with _writing(self._engine) as db:
            if db.get(DesktopNever, name) is not None:
                return name, False
            count = len(db.exec(select(DesktopNever)).all())
            if count >= NEVER_MAX:
                raise NeverRefused(f"The list already holds {NEVER_MAX} programs you added.")
            db.add(DesktopNever(name=name))
            off: list[str] = []
            for rec in db.exec(select(DesktopApp)).all():
                facts = {"path": rec.program_path, "product": rec.name}
                if matches_extra(facts, [name]):
                    rec.access = ACCESS_OFF
                    rec.unattended = False
                    db.add(rec)
                    off.append(rec.program_path)
            db.commit()
        self._taken_back(off)
        return name, True


def _refuse_never(db: Session, path: str, name: Any, publisher: Any) -> None:
    """Raise ``PermissionError`` when the never list names this program: the
    fixed list, and the user's additions read INSIDE the caller's writing
    transaction, so an addition cannot commit between this check and the
    write it guards. Every write that switches a program ON calls it."""
    from .never import never_hit  # noqa: PLC0415

    extra = [r.name for r in db.exec(select(DesktopNever)).all()]
    facts = {"path": path, "product": str(name or ""), "publisher": str(publisher or "")}
    if never_hit(facts, extra) is not None:
        raise PermissionError(path)


def _same(now: dict[str, Any] | None, expect: dict[str, Any] | None) -> bool:
    if now is None or expect is None:
        return now is None and expect is None
    return now.get("access") == expect.get("access") and now.get("publisher") == expect.get("publisher")


__all__ = [
    "ACCESS_ACT", "ACCESS_OFF", "ACCESS_READ", "DesktopApp", "DesktopNever", "DesktopPrograms",
    "NEVER_MAX", "NeverRefused", "PROGRAM_ACCESS", "READ_ANSWERS", "SETTABLE", "clean_never_name", "clean_path",
]
