"""A paired phone (next leaps 11-a).

One row per phone. The phone's key is 32 random bytes; only its SHA-256 is
kept here (``key_hash``). The plain key exists only in the one response that
sets the phone's cookie, so nothing on this PC can hand it out again.
"""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow


class PhoneDevice(SQLModel, table=True):
    """A phone signed in to this PC (a "paired phone")."""

    __tablename__ = "phonedevice"

    id: str = Field(default_factory=lambda: new_id("phone"), primary_key=True)
    #: What the user called the phone when pairing it ("Phone" by default).
    name: str = ""
    #: Hex SHA-256 of the phone's key. Never the key itself.
    key_hash: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    #: The last time the phone reached this PC (written at most every few
    #: minutes).
    last_seen_at: datetime | None = None
    #: The address it last came from (a Tailscale address).
    last_address: str = ""
    #: When it was switched off (None = it may come in).
    switched_off_at: datetime | None = None
    #: The phone browser's own description, its first 120 characters.
    user_agent: str = ""
    #: Next leaps 11-b (D-11.2): when this phone last typed a code from this
    #: PC (paired, or signed in again with a new code). The cards that always
    #: ask are answered on it only within a day of this; None = the pairing
    #: time (``created_at``), for a phone paired before 11-b.
    signed_in_at: datetime | None = None


class PhonePairedOnce(SQLModel, table=True):
    """One row, written with the first phone paired on this PC and kept when
    every phone is removed (fourth review). While it exists, the tools held
    for the PC (``phone/allowed.PHONE_HELD_TOOLS``) run only in work a person
    at this PC started: work saved on a phone that runs later, after the
    phone is gone, is still held."""

    __tablename__ = "phonepairedonce"

    id: str = Field(default="paired", primary_key=True)
    at: datetime = Field(default_factory=utcnow)
