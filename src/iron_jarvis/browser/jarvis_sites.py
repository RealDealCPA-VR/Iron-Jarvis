"""The sites the Jarvis browser may open (idea 07, phase 07-a).

One row per site (its host, lower case, no port), the table
``jarvisbrowsersite``:

* ``access``: ``off`` (the Jarvis browser does not open it), ``read`` (it may
  open and read it, never act on it) or ``act`` (it may also act on it, each
  action through the risk door as in Your browser). The switch on the card is
  ``act`` when on and ``off`` when off; ``read`` is kept for the later phases.
* ``unattended``: whether a recorded task may run there with nobody present
  (07-b). Turned on ONLY by :meth:`JarvisSites.set_unattended`, which the
  user's press on a schedule's "Let it run with nobody there" calls, once per
  site, by name (``browser/replay.allow_schedule``); the card's switch can
  turn it off, never on. A site switched off or to read loses it.

A site with NO row is asked about once, by name, the first time a task wants
to open it ("Let the Jarvis browser open example.com?"); a yes writes the row
(``act``), a no writes nothing and the next try asks again.

Every method here is BLOCKING (SQLite): call it through ``asyncio.to_thread``.
"""

from __future__ import annotations

import ipaddress
import re
import threading
from datetime import datetime
from typing import Any

from sqlmodel import Field, Session, SQLModel, select

from ..core.ids import utcnow
from . import url_host

ACCESS_OFF = "off"
ACCESS_READ = "read"
ACCESS_ACT = "act"
SITE_ACCESS: tuple[str, ...] = (ACCESS_OFF, ACCESS_READ, ACCESS_ACT)


class JarvisBrowserSite(SQLModel, table=True):
    """One site and what the Jarvis browser may do there."""

    __tablename__ = "jarvisbrowsersite"

    host: str = Field(primary_key=True)
    access: str = ACCESS_OFF
    unattended: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None


#: H-23 review 4: the four letters Python's own ``idna`` codec (the old IDNA
#: 2003 rules) turns into other letters while a browser keeps them (ß, final
#: sigma ς and the two invisible joiners): "faß.de" would become "fass.de",
#: another site, while a browser goes to xn--fa-hia.de. A name with one of
#: them has no plain name here (:func:`ascii_host`).
_READ_TWO_WAYS = frozenset("ßς‌‍")


def ascii_host(host: str) -> str:
    """H-23: a host as a browser holds it. A name with letters that are not
    plain a to z (another alphabet's, which can look just like a known
    site's: a Cyrillic "а" in "exаmple.com") is written in its plain-letter
    form (``xn--exmple-4nf.com``), the form the page's address carries, so a
    row and its card never show a look-alike of another site's name. "" when
    the name has no such form, or (review 4) when it has a letter the old
    rules and a browser write differently (:data:`_READ_TWO_WAYS`). Pure."""
    text = str(host or "")
    if text.isascii():
        return text
    if any(ch in _READ_TWO_WAYS for ch in text):
        return ""
    try:
        return text.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return ""


def spelled_out(host: str) -> bool:
    """Whether ``host`` is a name of other letters written in plain letters
    (a part that starts ``xn--``). Pure."""
    return any(part.startswith("xn--") for part in str(host or "").split("."))


#: H-23: said beside a site's name written in plain letters, so the owner
#: never takes it for the site it looks like.
SPELLED_OUT_NOTE = (
    " (its name is written in plain letters because it uses letters from another alphabet, which can "
    "make it look like a different site's name)"
)


def shown_host(host: str) -> str:
    """A site's name as a card or an answer says it: as it is, with
    :data:`SPELLED_OUT_NOTE` after a name written in plain letters. Pure."""
    text = str(host or "")
    return f"{text}{SPELLED_OUT_NOTE}" if spelled_out(text) else text


def _canonical_ipv6(text: str) -> str:
    """Canonical RFC 5952 IPv6 string, rejecting zone IDs and invalid literals."""
    if "%" in text:
        return ""
    try:
        return str(ipaddress.IPv6Address(text))
    except ValueError:
        return ""


def host_of(url: str) -> str:
    """The host of ``url`` (lower case, no port, no ``www.`` dropped, H-23:
    in plain letters, :func:`ascii_host`), or "" when it has none
    (``about:blank``, a ``data:`` page). IPv6 literals are normalised via
    ``ipaddress.IPv6Address`` so expanded and compressed forms map to one row.

    Read the browser's way (``url_host.parse``), never Python's ``urlsplit``:
    ``https://evil.example\\@allowed.example/`` opens evil.example, so it is
    evil.example's row that is asked about, never allowed.example's."""
    found = url_host.parse(url)
    if found.scheme not in ("http", "https"):
        return ""
    raw_host = found.host.strip().lower().rstrip(".")
    if not raw_host:
        return ""
    if ":" in raw_host:
        return _canonical_ipv6(raw_host)
    return ascii_host(raw_host)


def clean_host(raw: str) -> str:
    """A host typed or sent by a route: an address is read for its host,
    a bare name is lower-cased (H-23: and written in plain letters,
    :func:`ascii_host`). IPv6 literals (``[::1]``, ``[::1]:8787``, ``::1``)
    are normalised via ``ipaddress.IPv6Address``. "" when nothing usable is left.

    C19-C13: bare host/authority inputs delegate through ``url_host.parse``
    so IPv4 shorthands (``127.1``, ``0x7f.0.0.1``), userinfo, backslashes, and
    query/fragment suffixes canonicalize identically to :func:`host_of`."""
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    cleaned = url_host.clean(text)
    if "://" in cleaned or cleaned.startswith(("http:", "https:")):
        return host_of(cleaned)
    # Bare unbracketed IPv6 literal (e.g. `::1`, `2001:db8::1`).
    if (
        not cleaned.startswith("[")
        and cleaned.count(":") >= 2
        and not any(ch in cleaned for ch in "/?#\\@")
        and not any(ch.isspace() for ch in cleaned)
    ):
        return _canonical_ipv6(cleaned)
    # Reject non-http(s) scheme prefixes (e.g. `javascript:user@bank.example`,
    # `mailto:user@bank.example`, `ftp:user@bank.example`) BEFORE prepending
    # `http://`, which would otherwise reinterpret `scheme:user@host` as HTTP
    # userinfo (C19-C13). Only allow `host:port` where the suffix is a valid port.
    scheme_m = re.match(r"^[a-z][a-z0-9+.\-]*:", cleaned)
    if scheme_m is not None:
        rest = cleaned[scheme_m.end() :]
        port_m = re.match(r"^(\d{1,5})(?:[/?#\\]|$)", rest)
        if port_m is None or int(port_m.group(1)) > 65535:
            return ""
    found = url_host.parse(f"http://{cleaned}")
    if found.scheme not in ("http", "https") or found.bad_port:
        return ""
    if found.problem and found.problem != "a user name in front of the site's name":
        return ""
    raw_host = found.host.strip().lower().rstrip(".")
    if not raw_host:
        return ""
    if ":" in raw_host:
        return _canonical_ipv6(raw_host)
    return ascii_host(raw_host)


#: H-23 review 4: what is said of an address or a name with a site's name
#: that cannot be written in plain letters as a browser writes it
#: (:func:`unclear_name`); each caller adds what was not done.
NAME_UNCLEAR = (
    "Iron Jarvis cannot write that site's name the way a browser does, so it cannot tell for sure "
    "which site it is."
)


def unclear_name(raw: str) -> bool:
    """Whether ``raw`` (a web address, or a bare name) names a site whose
    name has no plain-letter form here (:func:`ascii_host` gives ""), so its
    refusal says :data:`NAME_UNCLEAR` and never "web pages only". Pure."""
    text = str(raw or "").strip()
    if not text or clean_host(text):
        return False
    cleaned = url_host.clean(text)
    if "://" in cleaned or cleaned.lower().startswith(("http:", "https:")):
        found = url_host.parse(cleaned)
        return found.scheme in ("http", "https") and bool(found.host.strip().rstrip("."))
    authority = cleaned.lower().split("/", 1)[0]
    if ":" in authority and not authority.startswith("["):
        if authority.count(":") >= 2:
            return False
        host_part, port_part = authority.split(":", 1)
        if not port_part or not port_part.isascii() or not port_part.isdigit() or int(port_part) > 65535:
            return False
        name = host_part.rstrip(".")
    else:
        name = authority.split(":", 1)[0].rstrip(".")
    return bool(name) and not any(ch.isspace() for ch in name)


def _row(rec: JarvisBrowserSite) -> dict[str, Any]:
    return {
        "host": rec.host,
        "access": rec.access if rec.access in SITE_ACCESS else ACCESS_OFF,
        "unattended": bool(rec.unattended),
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
        "last_used_at": rec.last_used_at.isoformat() if rec.last_used_at else None,
    }


class JarvisSites:
    """The ``jarvisbrowsersite`` rows. BLOCKING; never raises on a read."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        try:
            JarvisBrowserSite.__table__.create(engine, checkfirst=True)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — the reconciler creates it too
            pass

    def all(self) -> list[dict[str, Any]]:
        with Session(self._engine) as db:
            rows = db.exec(select(JarvisBrowserSite)).all()
        return sorted((_row(r) for r in rows), key=lambda r: r["host"])

    def get(self, host: str) -> dict[str, Any] | None:
        key = clean_host(host)
        if not key:
            return None
        with Session(self._engine) as db:
            rec = db.get(JarvisBrowserSite, key)
            return _row(rec) if rec is not None else None

    def access_of(self, host: str) -> str | None:
        """``off`` / ``read`` / ``act``, or None when the site has no row."""
        row = self.get(host)
        return None if row is None else str(row["access"])

    def set_access(self, host: str, access: str) -> dict[str, Any]:
        """Write the row's access (made when missing). ``unattended`` is
        never turned on here, and is turned off with anything but ``act``."""
        key = clean_host(host)
        if not key:
            raise ValueError("a site needs a host name, like example.com")
        if access not in SITE_ACCESS:
            raise ValueError("access must be off, read or act")
        with Session(self._engine) as db:
            rec = db.get(JarvisBrowserSite, key)
            if rec is None:
                rec = JarvisBrowserSite(host=key, access=access)
            else:
                rec.access = access
            if access != ACCESS_ACT:
                # 07-b: running with nobody there needs the site switched on.
                rec.unattended = False
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return _row(rec)

    def set_unattended(self, host: str, on: bool) -> dict[str, Any]:
        """07-b: whether a recorded task may run on ``host`` with nobody
        there. Turning it on switches the site on (``act``) too; the row is
        made when missing. BLOCKING."""
        key = clean_host(host)
        if not key:
            raise ValueError("a site needs a host name, like example.com")
        with Session(self._engine) as db:
            rec = db.get(JarvisBrowserSite, key)
            if rec is None:
                if not on:
                    return {"host": key, "access": None, "unattended": False}
                rec = JarvisBrowserSite(host=key, access=ACCESS_ACT)
            if on:
                rec.access = ACCESS_ACT
            rec.unattended = bool(on)
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return _row(rec)

    #: One lock for :meth:`change`: its look at the row and its write.
    _CHANGE_LOCK = threading.Lock()

    @staticmethod
    def resulting(before: "dict[str, Any] | None", access: str, nobody_there: "bool | None") -> tuple[str, bool]:
        """The ``(access, unattended)`` a change leaves (07-c): ``act`` keeps
        "may run with nobody there" as it was unless ``nobody_there`` says
        otherwise; anything but ``act`` turns it off. Pure."""
        if access != ACCESS_ACT:
            return access, False
        if nobody_there is None:
            kept = bool(before) and before.get("access") == ACCESS_ACT and bool(before.get("unattended"))
            return ACCESS_ACT, kept
        return ACCESS_ACT, bool(nobody_there)

    @staticmethod
    def widens(before: "dict[str, Any] | None", after: tuple[str, bool]) -> bool:
        """Whether a change lets the Jarvis browser do MORE on the site than
        its row does now (a yes), rather than the same or less (taking it
        back). Pure."""
        rank = {ACCESS_OFF: 0, ACCESS_READ: 1, ACCESS_ACT: 2}
        old_access = str((before or {}).get("access") or ACCESS_OFF)
        old_nobody = bool((before or {}).get("unattended")) and old_access == ACCESS_ACT
        return rank.get(after[0], 0) > rank.get(old_access, 0) or (after[1] and not old_nobody)

    def change(
        self, host: str, access: str, nobody_there: "bool | None", *, may_widen: bool,
        card: "tuple[str, bool] | None" = None,
    ) -> tuple[dict[str, Any], bool]:
        """07-c: set what the Jarvis browser may do on ``host`` as said in
        chat. The look at the row and the write are under ONE lock and one
        transaction, so a change judged as taking a yes back cannot become a
        yes in between. ``card``: the ``(access, unattended)`` row this
        call's own card named (None: no card was shown). Returns ``(row,
        widened)``; raises :class:`PermissionError` (nothing written) when it
        would widen and either ``may_widen`` is False or the row it would
        leave is not the one its card named. BLOCKING."""
        key = clean_host(host)
        if not key:
            raise ValueError("a site needs a host name, like example.com")
        if access not in SITE_ACCESS:
            raise ValueError("access must be off, read or act")
        with self._CHANGE_LOCK, Session(self._engine) as db:
            rec = db.get(JarvisBrowserSite, key)
            before = _row(rec) if rec is not None else None
            after = self.resulting(before, access, nobody_there)
            widened = self.widens(before, after)
            if widened and (not may_widen or card is None or tuple(card) != tuple(after)):
                raise PermissionError(key)
            if rec is None:
                rec = JarvisBrowserSite(host=key, access=after[0])
            rec.access, rec.unattended = after[0], after[1]
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return _row(rec), widened

    def unattended_ok(self, host: str) -> bool:
        """``act`` AND ``unattended`` on ``host``. Never raises."""
        try:
            row = self.get(host)
        except Exception:  # noqa: BLE001 — unreadable: no
            return False
        return bool(row) and row.get("access") == ACCESS_ACT and bool(row.get("unattended"))

    def touch(self, host: str) -> None:
        """Stamp ``last_used_at`` on an existing row. Never raises."""
        key = clean_host(host)
        if not key:
            return
        try:
            with Session(self._engine) as db:
                rec = db.get(JarvisBrowserSite, key)
                if rec is None:
                    return
                rec.last_used_at = utcnow()
                db.add(rec)
                db.commit()
        except Exception:  # noqa: BLE001 — a stamp must never fail an action
            pass

    def delete(self, host: str) -> bool:
        key = clean_host(host)
        if not key:
            return False
        with Session(self._engine) as db:
            rec = db.get(JarvisBrowserSite, key)
            raw = str(host or "").strip().lower()
            if rec is None and raw and raw != key:
                # H-23: a row written before names were kept in plain letters
                # (``ascii_host``) is still taken away by the name it shows.
                rec = db.get(JarvisBrowserSite, raw)
            if rec is None:
                return False
            db.delete(rec)
            db.commit()
            return True


__all__ = [
    "ACCESS_ACT",
    "ACCESS_OFF",
    "ACCESS_READ",
    "JarvisBrowserSite",
    "JarvisSites",
    "SITE_ACCESS",
    "clean_host",
    "host_of",
]
