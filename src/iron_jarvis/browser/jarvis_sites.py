"""The sites the Jarvis browser may open (idea 07, phase 07-a).

One row per site (its host, lower case, no port), the table
``jarvisbrowsersite``:

* ``access``: ``off`` (the Jarvis browser does not open it), ``read`` (it may
  open and read it, never act on it) or ``act`` (it may also act on it, each
  action through the risk door as in Your browser). The switch on the card is
  ``act`` when on and ``off`` when off; ``read`` is kept for the later phases.
* ``unattended``: whether it may run there with nobody present (07-b). It is
  ALWAYS False in 07-a: nothing in this phase runs unattended, and the route
  that changes a row refuses to turn it on.

A site with NO row is asked about once, by name, the first time a task wants
to open it ("Let the Jarvis browser open example.com?"); a yes writes the row
(``act``), a no writes nothing and the next try asks again.

Every method here is BLOCKING (SQLite): call it through ``asyncio.to_thread``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlmodel import Field, Session, SQLModel, select

from ..core.ids import utcnow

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


def host_of(url: str) -> str:
    """The host of ``url`` (lower case, no port, no ``www.`` dropped), or
    "" when it has none (``about:blank``, a ``data:`` page)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    return (parts.hostname or "").strip().lower().rstrip(".")


def clean_host(raw: str) -> str:
    """A host typed or sent by a route: an address is read for its host,
    a bare name is lower-cased. "" when nothing usable is left."""
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        return host_of(text)
    text = text.split("/", 1)[0].split(":", 1)[0].rstrip(".")
    if not text or any(ch.isspace() for ch in text):
        return ""
    return text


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
        never turned on here (07-a)."""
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
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return _row(rec)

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
