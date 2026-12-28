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
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..harness import failure_kind as FK
from . import problem_report as PR
from .report_models import DISMISSED, FIXED, OPENED, STATUSES, WAITING, ProblemReportRecord

log = logging.getLogger("ironjarvis.improve.problem_cards")

DAYS = 7
THRESHOLD: dict[str, int] = {FK.HARNESS: 3, FK.MISSING: 3, FK.MODEL: 20}
#: The most failed calls one count reads (bounded: the newest first).
WINDOW = 5000
#: The most cards listed at once.
PER_PAGE = 30
SEARCH_TIMEOUT_S = 5.0
#: Phase 3: the most failure times one group keeps (to count those after a fix).
MAX_TIMES = 1000


def _naive(at: datetime | None) -> datetime | None:
    """UTC without a zone: the database answers naive times, ``utcnow`` an
    aware one; every comparison here goes through this."""
    if at is None:
        return None
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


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


#: Every plain chat turn's calls carry this one session id (``chat_turn``).
CHAT_SESSION = "chat"
#: The key the event bus stamps on an event published for Local only work
#: (``core/events.EventBus._stamp_local_only``).
FK_LOCAL_KEY = "local_only"


def _bare(session: str) -> str:
    """``build:<id>`` / ``build:<id>~try<n>`` -> the coding chat's id (as
    ``agents/fix_request.bare_thread``)."""
    sid = str(session or "").strip()
    if sid.startswith("build:"):
        sid = sid[len("build:"):]
    return sid.split("~", 1)[0]


def _local_threads(engine: Any) -> "frozenset[str] | None":
    """Every saved chat switched to Local only, or None when that cannot be
    read (then no coding-session call is read: fail closed)."""
    from ..providers.egress import local_only_thread_ids

    try:
        return local_only_thread_ids(engine)
    except Exception:  # noqa: BLE001
        return None


def home_ok(session_id: str, invocation_id: str, stamped: dict[str, bool], known_threads: set[str],
            local_threads: "frozenset[str] | None") -> bool:
    """Problem reports, rest of the plan: may a plain chat or coding-session
    call be read? Only when its OWN event was kept and carries no Local only
    stamp (the bus stamps every event published while Local only is on), and,
    for a coding session, its chat still exists and is not switched to Local
    only. Anything unknown (no event: the history was tidied; an unreadable
    list) is No. Pure."""
    if stamped.get(invocation_id, True):
        return False  # no event kept, or it says Local only
    if session_id == CHAT_SESSION:
        return True
    if session_id.startswith("build:"):
        thread = _bare(session_id)
        return bool(thread) and thread in known_threads and local_threads is not None and thread not in local_threads
    return False


def gather(engine: Any, *, now: datetime | None = None, days: int = DAYS) -> list[dict[str, Any]]:
    """The problems past their threshold in the last ``days`` days:
    ``[{tool, kind, problem, count, last_seen}]``, most seen first. RAISES
    when the ledger cannot be read."""
    from ..core.events import EventType
    from ..core.models import EventRecord, PermissionMode, Session, ToolInvocation

    moment = now or utcnow()
    since = moment - timedelta(days=max(1, int(days)))
    cols = (ToolInvocation.id, ToolInvocation.session_id, ToolInvocation.tool, ToolInvocation.args_json,
            ToolInvocation.output, ToolInvocation.verdict, ToolInvocation.created_at)
    with session_scope(engine) as db:
        # A run's calls: its own Local only flag is on its Session row.
        runs = list(db.exec(
            select(*cols, Session.options_json)
            .join(Session, Session.id == ToolInvocation.session_id)
            # A skill tryout's run (``skills/tryout``) is the night review's
            # practice on a throwaway copy, never a problem of the owner's.
            .where(Session.origin.is_(None) | ~Session.origin.like("tryout:%"))  # type: ignore[union-attr]
            .where(ToolInvocation.ok == False)  # noqa: E712 - SQL boolean
            .where(ToolInvocation.created_at >= since, ToolInvocation.created_at <= moment)
            .order_by(ToolInvocation.created_at.desc())
            .limit(WINDOW)
        ))
        # Plain chat and coding-session calls: no Session row; decided per
        # call below from the call's own event (``home_ok``).
        turns = list(db.exec(
            select(*cols)
            .where(ToolInvocation.ok == False)  # noqa: E712 - SQL boolean
            .where(ToolInvocation.created_at >= since, ToolInvocation.created_at <= moment)
            .where((ToolInvocation.session_id == CHAT_SESSION)
                   | ToolInvocation.session_id.like("build:%"))  # type: ignore[attr-defined]
            .order_by(ToolInvocation.created_at.desc())
            .limit(WINDOW)
        ))
        denied: set[str] = set()
        #: invocation id -> its event said Local only (True) or did not (False).
        stamped: dict[str, bool] = {}
        if runs or turns:
            for etype, payload in db.exec(
                select(EventRecord.type, EventRecord.payload_json)
                .where(EventRecord.type.in_((EventType.TOOL_DENIED, EventType.TOOL_EXECUTED)))  # type: ignore[attr-defined]
                .where(EventRecord.created_at >= since)
            ):
                try:
                    data = json.loads(payload or "{}")
                    inv = data.get("invocation_id") if isinstance(data, dict) else None
                except (TypeError, ValueError, AttributeError):
                    continue
                if not inv:
                    continue
                if str(etype) in (EventType.TOOL_DENIED, str(EventType.TOOL_DENIED)):
                    denied.add(str(inv))
                # Any ``local_only`` key at all counts as on (fail closed).
                stamped[str(inv)] = stamped.get(str(inv), False) or (FK_LOCAL_KEY in data)
        threads = {_bare(r[1]) for r in turns if str(r[1]).startswith("build:")}
        known_threads: set[str] = set()
        if threads:
            from ..core.models import ChatThreadRecord

            known_threads = {str(t) for t in db.exec(
                select(ChatThreadRecord.id).where(ChatThreadRecord.id.in_(threads)))}  # type: ignore[attr-defined]
    local_threads = _local_threads(engine) if threads else frozenset()
    rows = [(*r[:7], not _local_only(r[7])) for r in runs]
    rows += [(*r[:7], home_ok(str(r[1]), str(r[0]), stamped, known_threads, local_threads)) for r in turns]
    with session_scope(engine) as db:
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
    for iid, sid, tool, args_json, output, verdict, at, stays_home in rows:
        tool = str(tool or "")
        if not tool or tool.startswith("mcp_") or str(iid) in denied or verdict == PermissionMode.DENY:
            continue
        if not stays_home:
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
                                                       "count": 0, "last_seen": at, "times": []})
        g["count"] += 1
        if at is not None and len(g["times"]) < MAX_TIMES:
            g["times"].append(at)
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
    seen, decided = _naive(last_seen), _naive(row.decided_at)
    return bool(newer and seen and decided and seen > decided)


def refresh(engine: Any, *, now: datetime | None = None, days: int = DAYS) -> list[str]:
    """Make or update one card per problem past its threshold; returns the
    fingerprints that are waiting NEW (made, or come back). Never raises.

    Phase 3: a problem this version fixes (``problem_report.fixed_here``) is
    noted once (``fixed_in``, ``fixed_noted_at``); a waiting or set-aside card
    for it goes away (:data:`FIXED`). Only failures AFTER that moment count
    for it from then on: enough of them bring the card back, saying it still
    happens after the fix."""
    try:
        found = gather(engine, now=now, days=days)
    except Exception:  # noqa: BLE001 - a count must never break the scan
        log.warning("problem cards: the ledger could not be read", exc_info=True)
        return []
    moment = _naive(now or utcnow())
    new: list[str] = []
    try:
        with session_scope(engine) as db:
            for row in db.exec(select(ProblemReportRecord).where(ProblemReportRecord.fixed_noted_at == None)):  # noqa: E711
                fixed = PR.fixed_here(row.id)
                if fixed:
                    row.fixed_in, row.fixed_noted_at = fixed, moment
                    if row.status in (WAITING, DISMISSED):
                        row.status = FIXED
                    db.add(row)
            db.flush()
            for g in found:
                try:
                    report = PR.make_report(g["tool"], g["kind"], g["problem"], g["count"], days)
                except ValueError:
                    continue  # a field that does not fit is never a card
                fp = report.fingerprint
                row = db.get(ProblemReportRecord, fp)
                if row is None:
                    fixed = PR.fixed_here(fp)
                    if fixed:
                        # First seen on a version that fixes it: only what
                        # happens from now on can say the fix did not hold.
                        db.add(ProblemReportRecord(id=fp, tool=report.tool, kind=report.kind, problem=report.problem,
                                                   count=report.count, days=days, last_seen=g["last_seen"],
                                                   status=FIXED, fixed_in=fixed, fixed_noted_at=moment))
                        continue
                    db.add(ProblemReportRecord(id=fp, tool=report.tool, kind=report.kind, problem=report.problem,
                                               count=report.count, days=days, last_seen=g["last_seen"]))
                    new.append(fp)
                    continue
                if row.fixed_noted_at is not None:
                    noted = _naive(row.fixed_noted_at)
                    after = sum(1 for t in g["times"] if _naive(t) > noted)
                    if after:
                        row.count, row.days, row.last_seen = after, days, g["last_seen"]
                    if row.status != WAITING and after >= THRESHOLD[report.kind]:
                        row.status = WAITING  # it still happens after the fix
                        new.append(fp)
                    db.add(row)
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


def fixed_news(engine: Any) -> list[dict[str, Any]]:
    """Phase 3: the problems THIS user sent (Send was pressed: a page was
    opened for them) that this version fixes, not yet told. RAISES when the
    table cannot be read."""
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(ProblemReportRecord)
            .where(ProblemReportRecord.fixed_noted_at != None)  # noqa: E711
            .where(ProblemReportRecord.told_at == None)  # noqa: E711
            .where(ProblemReportRecord.issue_url != "")
            .where(ProblemReportRecord.status != WAITING)
            .order_by(ProblemReportRecord.decided_at)
        ))
        return [{"fingerprint": r.id, "tool": r.tool, "sent_at": r.decided_at, "fixed_in": r.fixed_in}
                for r in rows]


def mark_told(engine: Any, fingerprints: list[str], *, now: datetime | None = None) -> int:
    """Phase 3: the user was shown these lines; they are never shown again.
    Only rows :func:`fixed_news` would list are marked. Returns how many."""
    want = {str(f) for f in fingerprints or [] if isinstance(f, str)}
    if not want:
        return 0
    told = 0
    with session_scope(engine) as db:
        for row in db.exec(select(ProblemReportRecord).where(ProblemReportRecord.id.in_(want))):  # type: ignore[attr-defined]
            if row.fixed_noted_at is None or row.told_at is not None or not row.issue_url:
                continue
            row.told_at = now or utcnow()
            db.add(row)
            told += 1
        db.commit()
    return told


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

    req_url = "https://api.github.com/search/issues"
    req_params = {"q": PR.github_search_query(report), "per_page": "1"}
    req_headers = {"Accept": "application/vnd.github+json", "User-Agent": "Iron-Jarvis"}
    try:
        real_get = getattr(getattr(httpx, "_api", None), "get", None)
        real_client = getattr(getattr(httpx, "_client", None), "Client", None)
        if real_get is not None and httpx.get is real_get and real_client is not None and httpx.Client is real_client:
            with httpx.Client(
                trust_env=False, follow_redirects=False, timeout=SEARCH_TIMEOUT_S
            ) as client:
                got = client.get(req_url, params=req_params, headers=req_headers)
        else:
            got = httpx.get(
                req_url,
                params=req_params,
                headers=req_headers,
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
    "search_existing", "waiting", "fixed_news", "mark_told", "DISMISSED", "FIXED", "OPENED", "WAITING",
]
