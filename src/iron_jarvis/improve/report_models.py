"""The table of problems Iron Jarvis could send to its team (problem reports,
Phase 2c): ONE row per problem (its fingerprint).

A LATE model (``core.db._LATE_MODEL_MODULES``), so a fresh install and an
upgraded one both get the table on boot. Written only by
``improve/problem_cards.py``. Holds the report's fixed fields only (never an
error's text, a path or a user's words): the same fields a report carries.
"""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import utcnow

#: Waiting for an answer, the user pressed Send (the GitHub page was opened
#: for them), the user pressed Not now, and (Phase 3) this version fixes it.
WAITING, OPENED, DISMISSED, FIXED = "waiting", "opened", "dismissed", "fixed"
STATUSES = (WAITING, OPENED, DISMISSED, FIXED)


class ProblemReportRecord(SQLModel, table=True):
    """One problem: ``id`` is its fingerprint (``improve/problem_report``).

    * ``tool``, ``kind``, ``problem``: the report's fixed fields.
    * ``count`` / ``days``: how often in the window the last count read.
    * ``answered_count`` / ``answered_version``: the count and the Iron Jarvis
      version when the user answered; the card comes back only when the count
      doubles, or a newer version still has the problem.
    * ``issue_url``: the page opened for the user (an existing issue or the
      new-issue page), so What's new can say it was sent (Phase 3).
    """

    __tablename__ = "problemreportrecord"

    id: str = Field(primary_key=True)
    tool: str = ""
    kind: str = ""
    problem: str = ""
    count: int = 0
    days: int = 7
    status: str = Field(default=WAITING, index=True)
    answered_count: int = 0
    answered_version: str = ""
    issue_url: str = ""
    last_seen: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    decided_at: datetime | None = None
    #: Phase 3: the version that fixes it (``problem_report.FIXED_IN``), when
    #: this install first ran a version with the fix, and when the user who
    #: sent it was told (once). Failures before ``fixed_noted_at`` never bring
    #: the card back; enough after it do ("it still happens after the fix").
    fixed_in: str = ""
    fixed_noted_at: datetime | None = None
    told_at: datetime | None = None
