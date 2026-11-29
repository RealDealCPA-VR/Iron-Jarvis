"""Which problems to offer to send to the Iron Jarvis team (problem reports,
Phase 2c, ``docs/PROBLEM-REPORTS-PLAN-2026-11-28.md``).

ONE card per problem (its fingerprint, ``improve/problem_report``), made
from the tool-call ledger by :func:`refresh` (run with the daily failure
scan) and answered through ``routes/problem_reports``:

* WHAT COUNTS: a failed call of a BUILT-IN tool (never an extension's
  ``mcp__…``: its errors are another program's words) whose kind is a fault
  in Iron Jarvis, a missing ability, or a model's mistake nobody put right;
  never a refusal (``tool.denied``, a DENY verdict), a command that ran and
  said no, a probe, an environment mismatch or an unclassified failure.
* LOCAL ONLY STAYS HOME: only calls of a run whose own Local only flag is
  plainly off are read (an inner join on its Session row; a flag that cannot
  be read counts as on). Plain chat and coding-session calls have no such
  row and are left out until their Local only state is read per turn.
* HOW OFTEN: :data:`THRESHOLD` in :data:`DAYS` days; a model's mistakes need
  many more (they usually point to a tool description, and come as one card
  per tool and shape a week).
* AFTER AN ANSWER: a card answered Send or Not now comes back only when its
  count doubles, or a newer Iron Jarvis still has the problem.

:func:`search_existing` is the feature's ONLY network call: GitHub's issue
search, made only after the user pressed Send. Everything else is the
database. BLOCKING throughout (callers run it off the loop).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..harness import failure_kind as FK
from . import problem_report as PR
from .report_models import DISMISSED, OPENED, STATUSES, WAITING, ProblemReportRecord

log = logging.getLogger("ironjarvis.improve.problem_cards")

DAYS = 7
THRESHOLD: dict[str, int] = {FK.HARNESS: 3, FK.MISSING: 3, FK.MODEL: 20}
#: The most failed calls one count reads (bounded: the newest first).
WINDOW = 5000
#: The most cards listed at once.
PER_PAGE = 30
SEARCH_TIMEOUT_S = 5.0


class NotFound(LookupError):
    pass


class AlreadyAnswered(RuntimeError):
    pass


def _local_only(options_json: Any) -> bool:
    """A run's own Local only flag; anything that is not plainly off is on."""
    if options_json is None or str(options_json).strip() == "":
        return False
    try:
        opts = json.loads(options_json)
    except (TypeError, ValueError):
        return True
    if not isinstance(opts, dict):
        return True
    flag = opts.get("local_only", False)
    return flag not in (False, None, 0, "", "false", "0")


def gather(engine: Any, *, now: datetime | None = None, days: int = DAYS) -> list[dict[str, Any]]:
    """The problems past their threshold in the last ``days`` days:
    ``[{tool, kind, problem, count, last_seen}]``, most seen first. RAISES
    when the ledger cannot be read."""
    from ..core.events import EventType
    from ..core.models import EventRecord, PermissionMode, Session, ToolInvocation

    moment = now or utcnow()
    since = moment - timedelta(days=max(1, int(days)))
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(ToolInvocation.id, ToolInvocation.session_id, ToolInvocation.tool, ToolInvocation.args_json,
                   ToolInvocation.output, ToolInvocation.verdict, ToolInvocation.created_at, Session.options_json)
            .join(Session, Session.id == ToolInvocation.session_id)
            .where(ToolInvocation.ok == False)  # noqa: E712 - SQL boolean
            .where(ToolInvocation.created_at >= since, ToolInvocation.created_at <= moment)
            .order_by(ToolInvocation.created_at.desc())
            .limit(WINDOW)
        ))
        denied: set[str] = set()
        if rows:
            for payload in db.exec(select(EventRecord.payload_json)
                                   .where(EventRecord.type == EventType.TOOL_DENIED)
                                   .where(EventRecord.created_at >= since)):
                try:
                    inv = json.loads(payload or "{}").get("invocation_id")
                except (TypeError, ValueError, AttributeError):
                    inv = None
                if inv:
                    denied.add(str(inv))
        worked: dict[str, list[tuple[datetime, str, str]]] = {}
        sessions = {str(r[1]) for r in rows}
        if sessions:
            for sid, tool, args_json, at in db.exec(
                select(ToolInvocation.session_id, ToolInvocation.tool, ToolInvocation.args_json,
                       ToolInvocation.created_at)
                .where(ToolInvocation.ok == True)  # noqa: E712 - SQL boolean
                .where(ToolInvocation.created_at >= since, ToolInvocation.created_at <= moment)
                .where(ToolInvocation.session_id.in_(sessions))  # type: ignore[attr-defined]
                .limit(WINDOW * 4)
            ):
                worked.setdefault(str(sid), []).append((at, str(tool), FK.target_of(str(tool), args_json)))
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for iid, sid, tool, args_json, output, verdict, at, options_json in rows:
        tool = str(tool or "")
        if not tool or tool.startswith("mcp_") or str(iid) in denied or verdict == PermissionMode.DENY:
            continue
        if _local_only(options_json):
            continue
        kind = FK.classify(tool, args_json, output)
        if kind not in THRESHOLD:
            continue
        if kind == FK.MODEL:
            target = FK.target_of(tool, args_json)
            if any(w_at > at and w_tool == tool and w_target == target for w_at, w_tool, w_target in worked.get(str(sid), ())):
                continue
        problem = FK.shape_id(tool, args_json, output)
        if not problem:
            continue
        g = groups.setdefault((tool, kind, problem), {"tool": tool, "kind": kind, "problem": problem,
                                                       "count": 0, "last_seen": at})
        g["count"] += 1
        if at and (g["last_seen"] is None or at > g["last_seen"]):
            g["last_seen"] = at
    found = [g for g in groups.values() if g["count"] >= THRESHOLD[g["kind"]]]
    return sorted(found, key=lambda g: (-g["count"], g["tool"], g["problem"]))


def _comes_back(row: ProblemReportRecord, count: int, last_seen: datetime | None) -> bool:
    """An answered card comes back when its count doubled, or a newer Iron
    Jarvis still has the problem (seen after the answer, on another version)."""
    if row.answered_count and count >= 2 * row.answered_count:
        return True
    newer = row.answered_version and row.answered_version != PR.this_version()
    return bool(newer and last_seen and row.decided_at and last_seen > row.decided_at)


def refresh(engine: Any, *, now: datetime | None = None, days: int = DAYS) -> list[str]:
    """Make or update one card per problem past its threshold; returns the
    fingerprints that are waiting NEW (made, or come back). Never raises."""
    try:
        found = gather(engine, now=now, days=days)
    except Exception:  # noqa: BLE001 - a count must never break the scan
        log.warning("problem cards: the ledger could not be read", exc_info=True)
        return []
    new: list[str] = []
    try:
        with session_scope(engine) as db:
            for g in found:
                try:
                    report = PR.make_report(g["tool"], g["kind"], g["problem"], g["count"], days)
                except ValueError:
                    continue  # a field that does not fit is never a card
                fp = report.fingerprint
                row = db.get(ProblemReportRecord, fp)
                if row is None:
                    db.add(ProblemReportRecord(id=fp, tool=report.tool, kind=report.kind, problem=report.problem,
                                               count=report.count, days=days, last_seen=g["last_seen"]))
                    new.append(fp)
                    continue
                if row.status != WAITING and _comes_back(row, report.count, g["last_seen"]):
                    row.status = WAITING
                    new.append(fp)
                row.count, row.days, row.last_seen = report.count, days, g["last_seen"]
                db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("problem cards: could not be saved", exc_info=True)
        return []
    return new


def waiting(engine: Any) -> tuple[list[ProblemReportRecord], int]:
    """The waiting cards (newest first, at most :data:`PER_PAGE`) and how many
    wait in all. RAISES when the table cannot be read (the inbox names it)."""
    from sqlalchemy import func

    with session_scope(engine) as db:
        total = db.exec(select(func.count()).select_from(ProblemReportRecord)
                        .where(ProblemReportRecord.status == WAITING)).one()
        rows = list(db.exec(select(ProblemReportRecord).where(ProblemReportRecord.status == WAITING)
                            .order_by(ProblemReportRecord.count.desc(), ProblemReportRecord.created_at.desc())
                            .limit(PER_PAGE)))
        for r in rows:
            db.expunge(r)
    return rows, int(total or 0)


def get(engine: Any, fp: str) -> ProblemReportRecord:
    with session_scope(engine) as db:
        row = db.get(ProblemReportRecord, str(fp))
        if row is None:
            raise NotFound(fp)
        db.expunge(row)
        return row


def report_of(row: ProblemReportRecord) -> PR.Report:
    return PR.make_report(row.tool, row.kind, row.problem, max(1, row.count), max(1, row.days))


def answer(engine: Any, fp: str, status: str, *, issue_url: str = "") -> dict[str, Any]:
    """Save Send (:data:`OPENED`) or Not now (:data:`DISMISSED`). Raises
    :class:`NotFound` / :class:`AlreadyAnswered`."""
    if status not in STATUSES or status == WAITING:
        raise ValueError(status)
    with session_scope(engine) as db:
        row = db.get(ProblemReportRecord, str(fp))
        if row is None:
            raise NotFound(fp)
        if row.status != WAITING:
            raise AlreadyAnswered(fp)
        row.status = status
        row.answered_count = row.count
        row.answered_version = PR.this_version()
        row.decided_at = utcnow()
        if issue_url:
            row.issue_url = issue_url
        db.add(row)
        db.commit()
        return {"id": row.id, "status": row.status}


def search_existing(report: PR.Report) -> str:
    """The open issue about the same problem, or "" (none, or the search
    failed: the new-issue page opens instead). GitHub's public search, no
    sign-in, bounded; the request carries the search words and nothing else
    (a generic client name, no user details). Called only after a press."""
    import httpx

    try:
        got = httpx.get(
            "https://api.github.com/search/issues",
            params={"q": PR.github_search_query(report), "per_page": "1"},
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Iron-Jarvis"},
            timeout=SEARCH_TIMEOUT_S,
        )
        if got.status_code != 200:
            return ""
        items = (got.json() or {}).get("items") or []
        url = str((items[0] or {}).get("html_url") or "") if items else ""
    except Exception:  # noqa: BLE001 - offline, slow, rate limited: open the new-issue page
        return ""
    return url if url.startswith(f"https://github.com/{PR.REPO}/issues/") else ""


__all__ = [
    "AlreadyAnswered", "DAYS", "NotFound", "THRESHOLD", "answer", "gather", "get", "refresh", "report_of",
    "search_existing", "waiting", "DISMISSED", "OPENED", "WAITING",
]
