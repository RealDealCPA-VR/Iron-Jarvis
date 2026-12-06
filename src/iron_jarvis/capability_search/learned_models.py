"""The tables of what Iron Jarvis learns from replies (intent-first release 6,
``capability_search/learned.py``): requests that went wrong, grouped, and the
ways the user asked for something when a reply's tools really did the job.

A LATE model (``core.db._LATE_MODEL_MODULES``), so a fresh install and an
upgraded one both get the tables on boot. Written only by
``capability_search/learned.py``. Kept on this PC only; nothing from a Local
only chat is ever written here.
"""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

#: Where a miss came from: the reply ended saying it could not do it though
#: Iron Jarvis has a feature for it (release 3's check), a feature the
#: understanding step named got no place (release 2's record), or the user
#: pressed the bug icon under the reply (Copy as a fix request).
SOURCE_CANT, SOURCE_NO_PLACE, SOURCE_REPORT = "cant", "no_place", "report"
SOURCES = (SOURCE_CANT, SOURCE_NO_PLACE, SOURCE_REPORT)

#: A group's states (the same three answers as 20-a's misses).
OPEN, DECLINED, NOTED = "open", "declined", "noted"
STATUSES = (OPEN, DECLINED, NOTED)


class WentWrong(SQLModel, table=True):
    """One reply that went wrong.

    * ``source``: :data:`SOURCES`; ``feature``: the id of the feature from
      Iron Jarvis's own list (never the user's words); ``why``: a code
      (``join.WHY_CODES``, or the check's own state).
    * ``words``: the user's own message, secrets masked, at most 300
      characters (``misses.clean_words``). Shown only on Improvements;
      removed after 90 days.
    * ``reply_key``: the chat and the reply (``thread:turn``), so the same
      reply is one miss however often it is reported.
    """

    __tablename__ = "wentwrong"

    id: str = Field(default_factory=lambda: new_id("wrong"), primary_key=True)
    group_id: str = Field(default="", index=True)
    source: str = SOURCE_CANT
    feature: str = ""
    why: str = ""
    words: str = ""
    reply_key: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)


class WentWrongGroup(SQLModel, table=True):
    """Misses of one kind: the same source, feature and reason.

    * ``key``: ``source|feature|why``; ``title``: the feature's own plain
      words from Iron Jarvis's list, at the last miss.
    * ``count``: every miss the group ever had (kept when old rows go).
    * ``status``: :data:`STATUSES`; ``decided_at``: when the user answered.
    """

    __tablename__ = "wentwronggroup"

    id: str = Field(default_factory=lambda: new_id("wronggroup"), primary_key=True)
    key: str = Field(default="", index=True)
    source: str = SOURCE_CANT
    feature: str = ""
    why: str = ""
    title: str = ""
    count: int = 0
    first_at: datetime = Field(default_factory=utcnow)
    last_at: datetime = Field(default_factory=utcnow, index=True)
    status: str = Field(default=OPEN, index=True)
    decided_at: datetime | None = None


class AskedExample(SQLModel, table=True):
    """"Asked like this, that did the job": a reply whose own tool calls all
    ran (the reply's ledger, never its closing words).

    * ``words``: the user's own message, masked, at most 300 characters:
      never text read from a file, a page or a tool.
    * ``tools_json``: the names of the tools that did it (``["pdf_arrange"]``).
    * ``provider``: the reply's provider; ``stays_here``: that provider never
      leaves this network. A step whose model leaves it is shown an example
      only when the example's words already went to that same provider.
    * ``folder``: the turn's folder as the client wall reads it
      (``keys.home_folder``), "" for a turn with no folder, None when it
      was not known (review 2: a new chat's first message has no thread id,
      so its folder is the only thing the wall can judge it by).
    """

    __tablename__ = "askedexample"

    id: str = Field(default_factory=lambda: new_id("asked"), primary_key=True)
    words: str = ""
    tools_json: str = "[]"
    provider: str = ""
    stays_here: bool = False
    thread_id: str = ""
    folder: str | None = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)
