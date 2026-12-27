"""The paired phones of this PC, and their open sockets (next leaps 11-a).

Every method here is BLOCKING (SQLite): call it off the event loop. The two
exceptions read memory only: :meth:`PhoneDevices.paired_known` and
:func:`peek_store` (the event loop's card question, ``phone/allowed``).

One lock (:attr:`PhoneDevices._lock`) holds the rows kept in memory, the
database writes and the open sockets together, so:

* a phone switched off is refused on its very next request: the check reads
  the same memory the switch-off wrote, under the same lock;
* a socket is admitted (checked AND listed) in one step, and a switch-off
  takes every listed socket of that phone in the same step, so a socket that
  was being opened while the phone was switched off is either refused or
  closed, never left open.

The phone's cookie is ``ij_phone=<id>.<key>``; only the key's SHA-256 is kept.
A phone that has not reached this PC for :data:`IDLE_DAYS` is refused (its
cookie also ends then); pairing it again makes a new key.

Next leaps 11-b (D-11.2): a phone's SIGN-IN is the last time it typed a code
from this PC (:meth:`PhoneDevices.add`, or :meth:`PhoneDevices.sign_in_again`
when a phone that is still paired types a new one). The cards that always ask
(a commit or push, a project's own command, a risky page click, a spend) are
answered on the phone only while that is under :data:`SIGN_IN_FRESH_S` old;
the door reads it with the cookie, under the same lock (:meth:`PhoneDevices.who`).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..core.ids import new_id, utcnow

#: The cookie the phone carries.
COOKIE = "ij_phone"
#: Random bytes in a phone's key.
KEY_BYTES = 32
#: A phone not seen for this long is refused (and its cookie lasts this long
#: from its last use).
IDLE_DAYS = 30
#: How often a phone's "last used" is written (and its cookie renewed).
TOUCH_EVERY_S = 600
#: The longest phone name kept.
NAME_MAX = 40
#: The phone browser's description kept, in characters.
AGENT_MAX = 120
#: How many paired phones one PC keeps (a pairing past it is refused in words).
MAX_PHONES = 10
DEFAULT_NAME = "Phone"
#: Next leaps 11-b (D-11.2): how long after a phone's sign-in the cards that
#: always ask may be answered on it (a day). After that they wait for the PC.
SIGN_IN_FRESH_S = 24 * 3600

#: Why a cookie was not let in.
OK = "ok"
NONE = "none"
OFF = "off"
IDLE = "idle"


def _aware(when: datetime | None) -> datetime | None:
    if when is None:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def key_hash(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()


def clean_name(raw: object) -> str:
    """The phone's name as kept: one line, spaces collapsed, at most
    :data:`NAME_MAX` characters; "Phone" when nothing usable was typed."""
    text = " ".join("".join(ch for ch in str(raw or "") if ch.isprintable()).split())
    return text[:NAME_MAX].strip() or DEFAULT_NAME


def clean_agent(raw: object) -> str:
    text = "".join(ch for ch in str(raw or "") if ch.isprintable())
    return text[:AGENT_MAX]


def split_cookie(value: object) -> tuple[str, str]:
    """``(id, key)`` from a cookie value, ``("", "")`` when it is not one."""
    text = str(value or "").strip()
    if text.count(".") != 1:
        return "", ""
    pid, key = text.split(".", 1)
    if not pid or not key or len(pid) > 80 or len(key) > 200:
        return "", ""
    if not all(ch.isalnum() or ch in "-_" for ch in pid + key):
        return "", ""
    return pid, key


@dataclass
class _Row:
    id: str
    name: str
    key_hash: str
    created_at: datetime
    last_seen_at: datetime | None
    last_address: str
    switched_off_at: datetime | None
    user_agent: str
    #: Open sockets of this phone: a closer each (called once, from any thread).
    sockets: dict[int, Callable[[], None]] = field(default_factory=dict)
    #: When "last used" was last written (monotonic-free: wall time).
    written_at: datetime | None = None
    #: 11-b: the phone's last sign-in (None = its pairing, ``created_at``).
    signed_in_at: datetime | None = None

    def last_used(self) -> datetime:
        return _aware(self.last_seen_at) or _aware(self.created_at) or utcnow()

    def idle(self, now: datetime) -> bool:
        return now - self.last_used() > timedelta(days=IDLE_DAYS)

    def signed_in(self) -> datetime:
        """11-b: the last time this phone typed a code from this PC."""
        return _aware(self.signed_in_at) or _aware(self.created_at) or utcnow()

    def cards_until(self) -> datetime:
        """11-b (D-11.2): until when the cards that always ask may be
        answered on this phone."""
        return self.signed_in() + timedelta(seconds=SIGN_IN_FRESH_S)

    def fresh(self, now: datetime) -> bool:
        """11-b (D-11.2): is this phone's sign-in under a day old?"""
        return now < self.cards_until()

    def view(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or utcnow()
        off = _aware(self.switched_off_at)
        return {
            "id": self.id,
            "name": self.name,
            "created_at": (_aware(self.created_at) or now).isoformat(),
            "last_seen_at": (_aware(self.last_seen_at).isoformat() if self.last_seen_at else None),
            "last_address": self.last_address,
            "switched_off_at": off.isoformat() if off else None,
            "on": off is None and not self.idle(now),
            "idle": off is None and self.idle(now),
            "user_agent": self.user_agent,
            "sockets": len(self.sockets),
            # 11-b (D-11.2): the last sign-in, and whether the cards that
            # always ask may be answered on it now (until ``cards_until``).
            "signed_in_at": self.signed_in().isoformat(),
            "cards_until": self.cards_until().isoformat(),
            "cards_here": off is None and not self.idle(now) and self.fresh(now),
        }


@dataclass(frozen=True)
class Seen:
    """11-b: what the door knows about the phone behind a cookie, read in one
    step under the store's lock (:meth:`PhoneDevices.who`)."""

    id: str
    why: str
    name: str = ""
    #: Is its sign-in under :data:`SIGN_IN_FRESH_S` old (D-11.2)?
    fresh: bool = False


class PhoneError(Exception):
    """A change to the paired phones that could not be made, in words."""


class PhoneDevices:
    """The paired phones (BLOCKING methods; one lock)."""

    def __init__(self, engine: Any, clock: Callable[[], datetime] = utcnow) -> None:
        from .models import PhoneDevice, PhonePairedOnce

        # Sixth review: the store is the value of a weak table keyed by its
        # engine (:data:`_STORES`); a strong reference here would keep the
        # engine, and every platform built on it, alive for ever.
        self._engine_ref = weakref.ref(engine)
        self._clock = clock
        self._lock = threading.RLock()
        self._rows: dict[str, _Row] | None = None
        self._next_socket = 0
        #: Has a phone ever been paired here (``PhonePairedOnce``)? Read once,
        #: then kept; set by :meth:`add` under the lock, in the same
        #: transaction as the phone's row.
        self._paired_once: bool | None = None
        for table in (PhoneDevice.__table__, PhonePairedOnce.__table__):
            try:
                table.create(engine, checkfirst=True)
            except Exception:  # noqa: BLE001 — made concurrently / already there
                pass

    @property
    def engine(self) -> Any:
        """The database (held weakly: see ``__init__``)."""
        return self._engine_ref()

    # ------------------------------------------------------------- reading
    def _load(self) -> dict[str, _Row]:
        """The rows, read once into memory (under the lock)."""
        if self._rows is not None:
            return self._rows
        from sqlmodel import select

        from ..core.db import session_scope
        from .models import PhoneDevice

        rows: dict[str, _Row] = {}
        with session_scope(self.engine) as db:
            for r in db.exec(select(PhoneDevice)).all():
                rows[r.id] = _Row(
                    id=r.id, name=r.name, key_hash=r.key_hash, created_at=_aware(r.created_at) or utcnow(),
                    last_seen_at=_aware(r.last_seen_at), last_address=r.last_address or "",
                    switched_off_at=_aware(r.switched_off_at), user_agent=r.user_agent or "",
                    signed_in_at=_aware(getattr(r, "signed_in_at", None)),
                )
        self._rows = rows
        return rows

    def paired_known(self) -> bool | None:
        """:meth:`paired_once` from memory only, None while it was never
        read. Never takes the lock and never reads the database, so the event
        loop may ask it (``phone/allowed.paired_cached``): the lock is held
        by threads across SQLite commits (:meth:`touch`, :meth:`add`, ...).
        The answer only ever goes from None to a bool, and from False to
        True (a pairing mark is never removed)."""
        return self._paired_once

    def paired_once(self) -> bool:
        """Has a phone ever been paired with this PC (kept after every phone
        is removed)? BLOCKING the first time; then from memory, without the
        lock (sixth review)."""
        known = self._paired_once
        if known is not None:
            return known
        with self._lock:
            if self._paired_once is None:
                from ..core.db import session_scope
                from .models import PhonePairedOnce

                with session_scope(self.engine) as db:
                    self._paired_once = db.get(PhonePairedOnce, "paired") is not None
            return bool(self._paired_once)

    def list(self) -> list[dict[str, Any]]:
        """Every paired phone, newest first. Never a key or its hash."""
        now = self._clock()
        with self._lock:
            rows = sorted(self._load().values(), key=lambda r: r.created_at, reverse=True)
            return [r.view(now) for r in rows]

    def get(self, phone_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._load().get(str(phone_id or ""))
            return row.view(self._clock()) if row else None

    def find(self, typed: str) -> dict[str, Any] | None:
        """The phone the words name: its name in any case, or its id."""
        want = " ".join(str(typed or "").split()).casefold()
        if not want:
            return None
        with self._lock:
            for row in self._load().values():
                if row.id == typed or row.name.casefold() == want:
                    return row.view(self._clock())
        return None

    # ------------------------------------------------------------- the gate
    def _check_locked(self, cookie: object, now: datetime) -> tuple[_Row | None, str]:
        pid, key = split_cookie(cookie)
        if not pid:
            return None, NONE
        row = self._load().get(pid)
        if row is None:
            return None, NONE
        if not hmac.compare_digest(key_hash(key).encode("ascii"), row.key_hash.encode("ascii")):
            return None, NONE
        if row.switched_off_at is not None:
            return None, OFF
        if row.idle(now):
            return None, IDLE
        return row, OK

    def check(self, cookie: object) -> tuple[str, str]:
        """``(phone id, why)``: the id is "" unless ``why`` is :data:`OK`."""
        with self._lock:
            row, why = self._check_locked(cookie, self._clock())
            return (row.id if row else ""), why

    def who(self, cookie: object) -> Seen:
        """11-b: :meth:`check`, with the phone's name and whether its sign-in
        is under a day old (D-11.2), read in the same step under the lock."""
        now = self._clock()
        with self._lock:
            row, why = self._check_locked(cookie, now)
            if row is None:
                return Seen("", why)
            return Seen(row.id, why, row.name, row.fresh(now))

    def admit_socket(self, cookie: object, closer: Callable[[], None]) -> tuple[str, str, int]:
        """Check the cookie and list the socket in ONE step: ``(phone id, why,
        socket number)``. A switch-off after this closes it; one before it
        refuses it."""
        with self._lock:
            row, why = self._check_locked(cookie, self._clock())
            if row is None:
                return "", why, 0
            self._next_socket += 1
            row.sockets[self._next_socket] = closer
            return row.id, OK, self._next_socket

    def drop_socket(self, phone_id: str, number: int) -> None:
        with self._lock:
            row = (self._rows or {}).get(phone_id)
            if row is not None:
                row.sockets.pop(number, None)

    def touch(self, phone_id: str, address: str) -> bool:
        """Note that the phone was used now, from ``address``. Written at most
        every :data:`TOUCH_EVERY_S` (or when the address changed). True when
        it was written (the cookie is renewed then)."""
        now = self._clock()
        address = str(address or "")[:64]
        with self._lock:
            row = self._load().get(phone_id)
            if row is None or row.switched_off_at is not None:
                return False
            fresh = row.written_at is not None and (now - row.written_at).total_seconds() < TOUCH_EVERY_S
            if fresh and address == row.last_address:
                return False
            self._write(phone_id, last_seen_at=now, last_address=address)
            row.last_seen_at = now
            row.last_address = address
            row.written_at = now
            return True

    # ------------------------------------------------------------- changes
    def _write(self, phone_id: str, **values: Any) -> None:
        from ..core.db import session_scope
        from .models import PhoneDevice

        with session_scope(self.engine) as db:
            rec = db.get(PhoneDevice, phone_id)
            if rec is None:
                raise PhoneError("That phone is no longer paired with this PC.")
            for k, v in values.items():
                setattr(rec, k, v)
            db.add(rec)
            db.commit()

    def add(self, name: object, *, user_agent: object = "", address: str = "") -> tuple[dict[str, Any], str]:
        """Pair a phone: ``(its view, the cookie value)``. The plain key is in
        the cookie value only; the row keeps its hash."""
        from ..core.db import session_scope
        from .models import PhoneDevice, PhonePairedOnce

        now = self._clock()
        key = secrets.token_urlsafe(KEY_BYTES)
        pid = new_id("phone")
        with self._lock:
            rows = self._load()
            live = [r for r in rows.values() if r.switched_off_at is None]
            if len(live) >= MAX_PHONES:
                raise PhoneError(
                    f"This PC already has {MAX_PHONES} paired phones. Switch one off or remove one first."
                )
            row = _Row(id=pid, name=clean_name(name), key_hash=key_hash(key), created_at=now, last_seen_at=now,
                       last_address=str(address or "")[:64], switched_off_at=None,
                       user_agent=clean_agent(user_agent), written_at=now, signed_in_at=now)
            with session_scope(self.engine) as db:
                db.add(PhoneDevice(
                    id=pid, name=row.name, key_hash=row.key_hash, created_at=now, last_seen_at=now,
                    last_address=row.last_address, user_agent=row.user_agent, signed_in_at=now,
                ))
                # Fourth review: the mark that a phone was paired here, in the
                # same transaction as the phone's row (never removed).
                if db.get(PhonePairedOnce, "paired") is None:
                    db.add(PhonePairedOnce(id="paired", at=now))
                db.commit()
            self._paired_once = True
            rows[pid] = row
            return row.view(now), f"{pid}.{key}"

    def sign_in_again(
        self, cookie: object, *, user_agent: object = "", address: str = ""
    ) -> tuple[dict[str, Any], str, list[Callable[[], None]]] | None:
        """11-b (D-11.2): a phone that is still paired typed a new code from
        this PC: it keeps its row and its name, gets a NEW key (the old cookie
        stops working), clears and returns closers for open sockets tied to the
        old cookie (C6-C8), and its sign-in is now. Checked and written in ONE
        step under the lock, so a switch-off meanwhile either comes first
        (None: the caller pairs it as a new phone) or after (it stays off).
        None when the cookie is not a phone that may come in now."""
        now = self._clock()
        key = secrets.token_urlsafe(KEY_BYTES)
        with self._lock:
            row, why = self._check_locked(cookie, now)
            if row is None or why != OK:
                return None
            fresh_hash = key_hash(key)
            agent = clean_agent(user_agent) or row.user_agent
            where = str(address or "")[:64] or row.last_address
            self._write(row.id, key_hash=fresh_hash, signed_in_at=now, last_seen_at=now,
                        last_address=where, user_agent=agent)
            row.key_hash = fresh_hash
            row.signed_in_at = now
            row.last_seen_at = now
            row.last_address = where
            row.user_agent = agent
            row.written_at = now
            closers = list(row.sockets.values())
            row.sockets.clear()
            return row.view(now), f"{row.id}.{key}", closers

    def switch_off(self, phone_id: str) -> tuple[dict[str, Any] | None, list[Callable[[], None]]]:
        """Switch a phone off: ``(its view, the closers of its open sockets)``.
        The caller calls each closer. ``(None, [])`` when no phone has that id.
        Switching off a phone that is already off changes nothing."""
        now = self._clock()
        with self._lock:
            row = self._load().get(str(phone_id or ""))
            if row is None:
                return None, []
            if row.switched_off_at is None:
                self._write(row.id, switched_off_at=now)
                row.switched_off_at = now
            closers = list(row.sockets.values())
            row.sockets.clear()
            return row.view(now), closers

    def switch_on(self, phone_id: str) -> dict[str, Any]:
        """Undo of a switch-off (a person's Undo press only, ``records_phone``):
        the phone may come in again with the key it already has. Refused in
        words when it is gone or idle past :data:`IDLE_DAYS`."""
        now = self._clock()
        with self._lock:
            row = self._load().get(str(phone_id or ""))
            if row is None:
                raise PhoneError("That phone is no longer paired with this PC, so nothing was put back.")
            if row.switched_off_at is None:
                raise PhoneError(f"{row.name} is already on, so nothing was changed.")
            if row.idle(now):
                raise PhoneError(f"{row.name} has not been used for {IDLE_DAYS} days. Add it again with a new code.")
            self._write(row.id, switched_off_at=None)
            row.switched_off_at = None
            return row.view(now)

    def rename(self, phone_id: str, name: object) -> dict[str, Any] | None:
        with self._lock:
            row = self._load().get(str(phone_id or ""))
            if row is None:
                return None
            clean = clean_name(name)
            self._write(row.id, name=clean)
            row.name = clean
            return row.view(self._clock())

    def remove(self, phone_id: str) -> tuple[dict[str, Any] | None, list[Callable[[], None]]]:
        """Forget a phone: ``(its last view, the closers of its sockets)``."""
        from ..core.db import session_scope
        from .models import PhoneDevice

        with self._lock:
            rows = self._load()
            row = rows.get(str(phone_id or ""))
            if row is None:
                return None, []
            with session_scope(self.engine) as db:
                rec = db.get(PhoneDevice, row.id)
                if rec is not None:
                    db.delete(rec)
                    db.commit()
            rows.pop(row.id, None)
            closers = list(row.sockets.values())
            row.sockets.clear()
            return row.view(self._clock()), closers


_STORE_LOCK = threading.Lock()
#: One store per database, whatever object asks for it: the chat tools hold
#: the platform through a forwarding wrapper (``platform._LazyPlatform``),
#: and two stores over one table would each keep their own copy of the rows
#: (a phone paired through one would be unknown to the other).
_STORES: "weakref.WeakKeyDictionary[Any, PhoneDevices]" = weakref.WeakKeyDictionary()


def store_for(platform: Any) -> PhoneDevices:
    """The one :class:`PhoneDevices` of the platform's database (made once,
    under a lock)."""
    return store_for_engine(platform.engine)


def store_for_engine(engine: Any) -> PhoneDevices:
    """The one :class:`PhoneDevices` of this database (made once, under a
    lock)."""
    with _STORE_LOCK:
        store = _STORES.get(engine)
        if store is None:
            store = PhoneDevices(engine)
            _STORES[engine] = store
        return store


def peek_store(engine: Any) -> PhoneDevices | None:
    """The store of this database when one was made, else None: memory only
    (no lock, no database), for the event loop (sixth review)."""
    try:
        return _STORES.get(engine)
    except TypeError:  # an engine that cannot be weakly referenced
        return None


def close_all(closers: list[Callable[[], None]]) -> int:
    """Call each closer; returns how many ran. Never raises."""
    ran = 0
    for close in closers:
        try:
            close()
            ran += 1
        except Exception:  # noqa: BLE001 — a socket already gone
            pass
    return ran
