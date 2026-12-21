"""Before a long task, which account will run out (next leaps 46-b, R3.31).

Idea 46, "Know before you run out". Before a coding session's first reply, a
night task, a custom agent's queued task or a piece handed to a model team
member by name starts on one of the user's subscription accounts, this module
says whether that account is likely to run out on the way, and, when another
account of the SAME account group and the SAME vendor has room, names that
account so the start goes there (D-46.1: "Yes, and say so on the first line").

Three numbers, each from a record that already exists:

* :func:`need` — how many tokens a task like this one used: the MEDIAN of the
  last :data:`LAST_RUNS` finished runs of the same kind (a folder's night
  tasks, a folder's coding replies, one custom agent's runs), from the usage
  rows the app already writes. Fewer than :data:`MIN_RUNS` runs: None
  (nothing is said).
* :func:`rate` — how much of a usage window 1,000 tokens take on one account,
  learned by :func:`observe_call` from the window reads that ALREADY ride
  every finished call on an account (Claude's ``anthropic-ratelimit-unified-*``
  headers, Codex's rate-limit snapshot, both handed to
  ``iron_proxy.accounts.report_success``) and kept in :class:`AccountRate`.
  Nothing here asks a vendor anything (the master plan's "Account rate
  (46-b): only reads that already happen"): no CLI, no usage page, no
  Iron-Proxy call.
* the room — the account's own window read, from Iron-Proxy's CACHED account
  snapshot (``harness.build_accounts.snapshot``), with the time it was read
  (the window's ``at``).

:func:`look_ahead` puts them together. It says NOTHING (None) when anything
is not known: fewer than three runs, no rate learned, no window read, the
task fits. Every number it says carries "estimated" or "measured" and the
read's age. A move only ever goes to another account of the same group
(``Config.account_groups``) and the same vendor, that is usable now
(``build_accounts.usable_now``), not signed in to the same Claude login
(``build_accounts.shares_login``: two such accounts share one limit) and
whose own room is known and big enough; never to a pay-per-use model (the
candidates are subscription accounts only) and never for Local only work
(``local_only`` answers None).

:func:`assess` is the same answer with what it KNOWS (unknown / fits /
short), and :func:`decide_queued` is the one rule for QUEUED work (the night
pass and the agents' queue): start, move, hold for the user's Start anyway /
Wait for the reset, or leave a held piece waiting. A hold is let go only on a
read that shows room, its reset time passing, or the user's press — never
because a read went missing; Wait for the reset needs a known reset time.
A held piece's words are written again when a NEWER read still finds it
short (the newest figure), and a row shows its read as a clock time
(:func:`shown`), so a hold that lasts hours never says a stale age.

The rate is learned per account id, from every finished call's reads: use of
the same account outside Iron Jarvis (or by another account on the same
Claude login) between two reads is counted as this call's, so the estimate
can read high. Whether a look ahead came true is not recorded.

Times come through ``now``; with none, :data:`CLOCK` — the PC's own local
time, so a reset time is said in the user's time zone (tests inject either).
Everything here is BLOCKING (SQLite, small file reads): callers are off the
event loop. Nothing here raises.
"""

from __future__ import annotations

import logging
import re
import statistics
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import Field, SQLModel

log = logging.getLogger(__name__)

#: Fewer finished runs than this: nothing is known, nothing is said.
MIN_RUNS = 3
#: The need is the median of at most this many of the newest runs.
LAST_RUNS = 10
#: How many rows a need read looks through at most (bounded, never a scan of
#: all history).
SCAN_MAX = 200
#: A window must move at least this many points between two reads before the
#: pair becomes a sample (Claude reports to a tenth of a point; a smaller
#: move is mostly rounding).
MIN_MOVE_PERCENT = 1.0
#: ... and the calls between them must have used at least this many tokens.
MIN_SAMPLE_TOKENS = 1_000
#: A sample above this many points per 1,000 tokens is not a real reading
#: (something else used the account in between): left out.
MAX_RATE = 50.0
#: The running mean weighs the newest sample at least 1 in this many.
RATE_WEIGHT_MAX = 20
#: Two reads whose window ends this close together are the same window.
SAME_RESET_S = 120.0
#: A night task's usage rows written up to this long after it ended still
#: count as its own (a reply's row is written at its end).
ROW_SLACK_S = 300.0

KIND_NIGHT = "night"
KIND_FOLDER = "folder"
#: A custom agent's finished runs (a queued task's, a team member's piece).
KIND_AGENT = "agent"
KINDS = (KIND_NIGHT, KIND_FOLDER, KIND_AGENT)

#: How each kind's past runs are named in the sentence.
_RUNS_WORDS = {
    KIND_NIGHT: "the last {n} night tasks in this folder",
    KIND_FOLDER: "the last {n} replies in this folder",
    KIND_AGENT: "this agent's last {n} runs",
}

#: What the look ahead knows about one start (:func:`assess`).
UNKNOWN = "unknown"
FITS = "fits"
SHORT = "short"

#: The session a chat or coding reply's usage row carries.
_CHAT_SESSION = "chat"
#: Ids per ``IN (...)`` read.
_IN_CHUNK = 400


# --------------------------------------------------------------------------- #
# the table
# --------------------------------------------------------------------------- #


class AccountRate(SQLModel, table=True):
    """How much of one usage window 1,000 tokens take on one account,
    learned from pairs of window reads around finished work
    (:func:`observe_call`). One row per (account, window kind)."""

    #: ``"<account id>|<window kind>"``.
    id: str = Field(primary_key=True)
    account: str = Field(default="", index=True)
    #: The vendor's window kind: Claude ``5h`` / ``7d``, Codex ``primary`` /
    #: ``secondary``.
    window: str = ""
    window_mins: int | None = None
    samples: int = 0
    #: Points of the window per 1,000 tokens (a running mean).
    rate: float = 0.0
    updated: datetime | None = None


# --------------------------------------------------------------------------- #
# where the learned numbers are kept
# --------------------------------------------------------------------------- #

_ENGINE_LOCK = threading.Lock()
_ENGINE: Any = None


def bind(engine: Any) -> None:
    """The database :func:`observe_call` keeps what it learns in (the
    daemon's, set once when the platform is built; tests bind their own)."""
    global _ENGINE
    with _ENGINE_LOCK:
        _ENGINE = engine


def bound_engine() -> Any:
    with _ENGINE_LOCK:
        return _ENGINE


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _local_now() -> datetime:
    return datetime.now().astimezone()


#: The LOCAL clock a sentence is said in when the caller passes no ``now``
#: (a seam: tests set a clock they control). An aware datetime in the PC's
#: own time zone, so "It resets at 3:40 PM" is the user's 3:40 PM, never UTC.
CLOCK = _local_now


def now_local() -> datetime:
    return CLOCK()


def _aware(moment: Any) -> "datetime | None":
    if not isinstance(moment, datetime):
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _parse(value: Any) -> "datetime | None":
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        text = str(value).strip()
        if text.isdigit():
            return datetime.fromtimestamp(float(text), tz=timezone.utc)
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return _aware(when)


def _iso(moment: datetime) -> str:
    """``2026-12-03T18:00:00Z``: how a kept look ahead stores a time."""
    return (_aware(moment) or moment).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- #
# learning: pairs of window reads around finished work
# --------------------------------------------------------------------------- #


@dataclass
class _Anchor:
    used: float
    resets: "datetime | None"
    tokens: int = 0


_ANCHORS: dict[tuple[str, str], _Anchor] = {}
_ANCHOR_LOCK = threading.Lock()


def reset() -> None:
    """TESTS: forget the reads in hand (the table is the database's)."""
    with _ANCHOR_LOCK:
        _ANCHORS.clear()


def _usage_tokens(usage: Any) -> "int | None":
    """A finished call's tokens (input, cache included, plus output): the
    same count the usage rows keep. None when the call did not say."""
    if not isinstance(usage, Mapping):
        return None
    total = 0
    seen = False
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        seen = True
        total += max(0, int(value))
    return total if seen else None


def windows_read(headers: Any = None, rate_limits: Any = None) -> list[dict[str, Any]]:
    """The usage windows a finished call carried: ``{kind, mins, used,
    resets}``. Claude's ``anthropic-ratelimit-unified-<5h|7d>-utilization``
    (0..1) and ``-reset`` (unix seconds) headers; Codex's rate-limit snapshot
    (``primary`` / ``secondary`` ``{usedPercent, windowDurationMins,
    resetsAt}``). A shape it cannot read is left out (never a number)."""
    out: list[dict[str, Any]] = []
    if isinstance(headers, Mapping):
        low = {str(k).lower(): v for k, v in headers.items()}
        for kind, mins in (("5h", 300), ("7d", 10080)):
            raw = low.get(f"anthropic-ratelimit-unified-{kind}-utilization")
            try:
                used = float(str(raw).strip()) * 100.0 if raw is not None else None
            except (TypeError, ValueError):
                used = None
            if used is None or not 0.0 <= used <= 150.0:
                continue
            out.append({"kind": kind, "mins": mins, "used": round(used, 2),
                        "resets": _parse(low.get(f"anthropic-ratelimit-unified-{kind}-reset"))})
    if isinstance(rate_limits, Mapping):
        for kind in ("primary", "secondary"):
            win = rate_limits.get(kind)
            if not isinstance(win, Mapping):
                continue
            used = win.get("usedPercent", win.get("used_percent"))
            if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 150:
                continue
            mins = win.get("windowDurationMins", win.get("window_minutes"))
            out.append({
                "kind": kind,
                "mins": int(mins) if isinstance(mins, (int, float)) and not isinstance(mins, bool) else None,
                "used": float(used),
                "resets": _parse(win.get("resetsAt", win.get("resets_at"))),
            })
    return out


def _same_window(a: "datetime | None", b: "datetime | None") -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs((a - b).total_seconds()) <= SAME_RESET_S


def observe_call(account_id: Any, usage: Any = None, headers: Any = None,
                 rate_limits: Any = None, *, now: "datetime | None" = None) -> list[float]:
    """One finished call on ``account_id``, with the usage windows that rode
    its answer (no new read: ``iron_proxy.accounts.report_success`` hands
    them over). The window read of the call before is the anchor; the tokens
    of the calls since are added up, and once the window has moved
    :data:`MIN_MOVE_PERCENT` points on :data:`MIN_SAMPLE_TOKENS` or more, the
    pair becomes one sample (points per 1,000 tokens) folded into
    :class:`AccountRate`. A new window (another reset), a window that went
    DOWN, or a call that did not say its tokens starts again from this read.
    Returns the samples taken (for tests). Never raises."""
    taken: list[tuple[float, str, "int | None"]] = []
    try:
        account = str(account_id or "").strip()
        reads = windows_read(headers, rate_limits)
        if not account or not reads:
            return []
        tokens = _usage_tokens(usage)
        when = _aware(now) or _utcnow()
        with _ANCHOR_LOCK:
            for w in reads:
                key = (account, str(w["kind"]))
                anchor = _ANCHORS.get(key)
                if (anchor is None or tokens is None or not _same_window(anchor.resets, w["resets"])
                        or w["used"] < anchor.used - 0.05):
                    _ANCHORS[key] = _Anchor(used=w["used"], resets=w["resets"])
                    continue
                anchor.tokens += tokens
                moved = w["used"] - anchor.used
                if moved >= MIN_MOVE_PERCENT and anchor.tokens >= MIN_SAMPLE_TOKENS:
                    sample = moved / (anchor.tokens / 1000.0)
                    if 0.0 < sample <= MAX_RATE:
                        taken.append((sample, str(w["kind"]), w["mins"]))
                    _ANCHORS[key] = _Anchor(used=w["used"], resets=w["resets"])
        engine = bound_engine()
        for sample, kind, mins in taken:
            if engine is not None:
                fold(engine, account, kind, mins, sample, now=when)
        return [s for s, _k, _m in taken]
    except Exception:  # noqa: BLE001 — learning never fails a call
        log.debug("forecast: a call could not be learned from", exc_info=True)
        return []


def fold(engine: Any, account: str, window: str, mins: "int | None", sample: float, *,
         now: "datetime | None" = None) -> "AccountRate | None":
    """Fold one sample into the account's rate for ``window`` (a running mean
    that weighs a new sample at least 1 in :data:`RATE_WEIGHT_MAX`). BLOCKING;
    never raises (None when it could not be kept)."""
    try:
        from ..core.db import session_scope

        key = f"{account}|{window}"
        when = _aware(now) or _utcnow()
        with session_scope(engine) as db:
            row = db.get(AccountRate, key)
            if row is None:
                row = AccountRate(id=key, account=account, window=window, window_mins=mins,
                                  samples=1, rate=float(sample), updated=when)
            else:
                n = min(max(int(row.samples or 0), 0), RATE_WEIGHT_MAX)
                row.rate = (float(row.rate or 0.0) * n + float(sample)) / (n + 1)
                row.samples = int(row.samples or 0) + 1
                row.window_mins = mins if mins is not None else row.window_mins
                row.updated = when
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
            return row
    except Exception:  # noqa: BLE001
        log.debug("forecast: a sample could not be kept", exc_info=True)
        return None


@dataclass(frozen=True)
class Rate:
    """Points of a window per 1,000 tokens on one account (estimated)."""

    account: str
    window: str
    rate: float
    samples: int
    updated: "datetime | None"


def rate(engine: Any, account_id: str, window: str) -> "Rate | None":
    """The learned rate of ``account_id``'s ``window``, or None when no
    sample was ever taken. BLOCKING; never raises."""
    try:
        from ..core.db import session_scope

        if engine is None or not account_id or not window:
            return None
        with session_scope(engine) as db:
            row = db.get(AccountRate, f"{account_id}|{window}")
            if row is None or int(row.samples or 0) <= 0 or not float(row.rate or 0.0) > 0.0:
                return None
            return Rate(account=account_id, window=window, rate=float(row.rate), samples=int(row.samples),
                        updated=_aware(row.updated))
    except Exception:  # noqa: BLE001
        log.debug("forecast: a rate could not be read", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# the need: how much a task like this one used
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Need:
    """The median tokens of ``runs_seen`` earlier runs like this one
    (estimated)."""

    tokens: int
    runs_seen: int
    kind: str


def _median_need(kind: str, totals: Iterable[int]) -> "Need | None":
    kept = [int(t) for t in totals if isinstance(t, int) and t > 0][:LAST_RUNS]
    if len(kept) < MIN_RUNS:
        return None
    return Need(tokens=int(round(statistics.median(kept))), runs_seen=len(kept), kind=kind)


def _thread_variants(ids: Iterable[str]) -> list[str]:
    out: list[str] = []
    for tid in ids:
        t = str(tid or "").strip()
        if t:
            out.extend((t, "build:" + t))
    return out


def _night_need(engine: Any, folder: str) -> "Need | None":
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun
    from ..harness import night as N
    from ..harness import sessions as S

    key = S.folder_key(folder)
    if not key:
        return None
    T = N.NightTaskRecord
    with session_scope(engine) as db:
        stmt = (
            select(T.folder, T.thread_id, T.started_at, T.ended_at)
            .where(T.state.in_(N.ENDED))  # type: ignore[attr-defined]
            .where(T.thread_id != "")
            .order_by(T.ended_at.desc())  # type: ignore[union-attr]
            .limit(SCAN_MAX)
        )
        tasks = [(str(tid), _aware(start), _aware(end)) for f, tid, start, end in db.exec(stmt)
                 if S.folder_key(str(f or "")) == key and start is not None]
        totals: list[int] = []
        for tid, start, end in tasks:
            if len(totals) >= LAST_RUNS:
                break
            q = select(AgentRun.input_tokens, AgentRun.output_tokens, AgentRun.provider,
                       AgentRun.created_at).where(
                AgentRun.thread_id.in_(_thread_variants([tid]))  # type: ignore[union-attr]
            )
            total = 0
            for tin, tout, provider, created in db.exec(q):
                if str(provider or "").strip().lower() == "mock":
                    continue  # the demo model: no AI model ran
                at = _aware(created)
                if at is None or at < start - timedelta(seconds=1):
                    continue
                if end is not None and at > end + timedelta(seconds=ROW_SLACK_S):
                    continue
                total += max(0, int(tin or 0)) + max(0, int(tout or 0))
            if total > 0:
                totals.append(total)
    return _median_need(KIND_NIGHT, totals)


#: How many coding sessions (newest first) a folder's need looks through.
THREADS_MAX = 200


def folder_threads(engine: Any, folder: str) -> list[str]:
    """The coding sessions that belong to ``folder`` (the folder the user
    PICKED — ``harness/sessions.checkout_of``, so a session on its own branch
    counts for its folder), newest first, at most :data:`THREADS_MAX`. The
    id and setup columns only. BLOCKING."""
    import json
    from types import SimpleNamespace

    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord as T
    from ..harness import sessions as S

    key = S.folder_key(folder)
    if not key:
        return []
    out: list[str] = []
    with session_scope(engine) as db:
        stmt = (
            select(T.id, T.setup_json).where(T.surface == BUILD_SURFACE)
            .order_by(T.updated_at.desc())  # type: ignore[union-attr]
            .limit(THREADS_MAX)
        )
        for tid, raw in db.exec(stmt):
            try:
                json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            if S.folder_key(S.checkout_of(SimpleNamespace(setup_json=raw or "{}"))) == key:
                out.append(str(tid))
    return out


def _folder_need(engine: Any, folder: str) -> "Need | None":
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun

    threads = folder_threads(engine, folder)
    if not threads:
        return None
    rows: list[tuple[datetime, int]] = []
    variants = _thread_variants(threads)
    with session_scope(engine) as db:
        for i in range(0, len(variants), _IN_CHUNK):
            stmt = (
                select(AgentRun.input_tokens, AgentRun.output_tokens, AgentRun.provider, AgentRun.created_at)
                .where(AgentRun.session_id == _CHAT_SESSION)
                .where(AgentRun.thread_id.in_(variants[i:i + _IN_CHUNK]))  # type: ignore[union-attr]
                .order_by(AgentRun.created_at.desc())  # type: ignore[union-attr]
                .limit(SCAN_MAX)
            )
            for tin, tout, provider, created in db.exec(stmt):
                if str(provider or "").strip().lower() == "mock":
                    continue  # the demo model: no AI model ran
                total = max(0, int(tin or 0)) + max(0, int(tout or 0))
                at = _aware(created)
                if total > 0 and at is not None:
                    rows.append((at, total))
    rows.sort(key=lambda r: r[0], reverse=True)
    return _median_need(KIND_FOLDER, [t for _at, t in rows])


def _agent_need(engine: Any, roster_name: str) -> "Need | None":
    """A custom agent's finished runs (``Session.agent_name``, the roster
    name every door stamps: ``custom:<name>``), newest first: each run's own
    token count. The demo model and runs still going are left out."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import Session, SessionStatus

    name = " ".join(str(roster_name or "").split())
    if not name:
        return None
    ended = (SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED)
    totals: list[int] = []
    with session_scope(engine) as db:
        stmt = (
            select(Session.input_tokens, Session.output_tokens, Session.provider)
            .where(Session.agent_name == name)
            .where(Session.status.in_(ended))  # type: ignore[attr-defined]
            .order_by(Session.created_at.desc())  # type: ignore[union-attr]
            .limit(SCAN_MAX)
        )
        for tin, tout, provider in db.exec(stmt):
            if str(provider or "").strip().lower() == "mock":
                continue  # the demo model: no AI model ran
            total = max(0, int(tin or 0)) + max(0, int(tout or 0))
            if total > 0:
                totals.append(total)
    return _median_need(KIND_AGENT, totals)


def need(engine: Any, kind: str, key: str) -> "Need | None":
    """How many tokens a task of ``kind`` keyed ``key`` is likely to use: the
    median of the newest :data:`LAST_RUNS` finished runs of the same kind
    (``night``: the night tasks that ended in folder ``key``; ``folder``: the
    coding replies of the sessions working in folder ``key``; ``agent``: the
    runs of the custom agent whose roster name is ``key``). None with fewer
    than :data:`MIN_RUNS`. Bounded reads (:data:`SCAN_MAX`). BLOCKING; never
    raises."""
    try:
        if engine is None or not str(key or "").strip():
            return None
        if kind == KIND_NIGHT:
            return _night_need(engine, str(key))
        if kind == KIND_FOLDER:
            return _folder_need(engine, str(key))
        if kind == KIND_AGENT:
            return _agent_need(engine, str(key))
    except Exception:  # noqa: BLE001 — not known is the safe answer
        log.debug("forecast: the need could not be read", exc_info=True)
    return None


# --------------------------------------------------------------------------- #
# the room: an account's own window read, from the CACHED snapshot
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Room:
    """One live usage window of one account, as the vendor last reported it
    (measured), and when that read was made."""

    kind: str
    mins: "int | None"
    used: float
    resets: "datetime | None"
    read_at: "datetime | None"

    @property
    def left(self) -> float:
        return max(0.0, 100.0 - self.used)


def rooms(state: Any, now: datetime) -> list[Room]:
    """The live windows of one account's cached Iron-Proxy state (a window
    whose reset has passed is over and left out; a window with no number is
    left out, never read as 0%; a window with no read time is left out too,
    because every number said must say how old its read is)."""
    out: list[Room] = []
    if not isinstance(state, Mapping):
        return out
    for w in state.get("windows") or []:
        if not isinstance(w, Mapping):
            continue
        used = w.get("usedPercent")
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        resets = _parse(w.get("resetsAt"))
        if resets is not None and resets <= now:
            continue
        read_at = _parse(w.get("at"))
        if read_at is None:
            continue
        mins = w.get("windowMins")
        out.append(Room(
            kind=str(w.get("kind") or ""),
            mins=int(mins) if isinstance(mins, (int, float)) and not isinstance(mins, bool) else None,
            used=float(used),
            resets=resets,
            read_at=read_at,
        ))
    return out


@dataclass(frozen=True)
class _Fit:
    """How a task of ``need`` sits on one account: the window it would run
    out in (or the tightest one when it fits), in points."""

    fits: bool
    room: Room
    need_points: float
    rate: Rate


def _fit(engine: Any, account_id: str, state: Any, need_: Need, now: datetime, *,
         line: bool = False) -> "_Fit | None":
    """None when nothing is known (no window read, or no rate learned for any
    window read). Otherwise the window it would run out in first, or — when
    it fits every window known — the tightest one. With ``line`` (H-36, the
    night's own check) a window "fits" only while it keeps at least
    ``harness.night.LINE_LEFT`` points after the task (95% used at most)."""
    reserve = _line_left() if line else 0.0
    worst: "_Fit | None" = None
    for room in rooms(state, now):
        if not room.kind:
            continue
        learned = rate(engine, account_id, room.kind)
        if learned is None:
            continue
        points = need_.tokens / 1000.0 * learned.rate
        fits = points <= room.left - reserve and (not line or room.left > reserve)
        fit = _Fit(fits=fits, room=room, need_points=points, rate=learned)
        if worst is None:
            worst = fit
            continue
        # A window it runs out in beats one it fits; among the same, the
        # smaller share of what is left.
        def _key(f: _Fit) -> tuple[int, float]:
            return (0 if not f.fits else 1, (f.room.left / f.need_points) if f.need_points > 0 else 1e9)

        if _key(fit) < _key(worst):
            worst = fit
    return worst


def _line_left() -> float:
    from ..harness.night import LINE_LEFT

    return LINE_LEFT


#: H-36: why a night task does not start on an account at (or that the plan
#: would take over) the 95% line, in the words its row, its first line and
#: its record say (``harness/night.LINE_PERCENT``).
LINE_WORDS = "no night task starts on an account at 95% used or more, or takes one past it"


# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #


def _window_adjective(room: Room) -> str:
    from ..harness.build_accounts import window_words

    words = window_words(room.mins, room.kind)  # "5 hours"
    parts = words.split()
    if len(parts) == 2 and parts[0].isdigit():
        unit = parts[1].rstrip("s")
        return f"{parts[0]}-{unit}"
    return words


def age_words(read_at: "datetime | None", now: datetime) -> str:
    """"just now", "3 minutes ago", "2 hours ago", "yesterday", "4 days ago";
    "" when the read's time is not known."""
    if read_at is None:
        return ""
    secs = max(0.0, (now - read_at).total_seconds())
    if secs < 60:
        return "just now"
    mins = int(secs // 60)
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    hours = int(mins // 60)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = int(hours // 24)
    return "yesterday" if days == 1 else f"{days} days ago"


def clock_words(when: "datetime | None", now: datetime) -> str:
    """"3:40 PM" in ``now``'s time zone; another day gets its weekday
    ("Tue 9:00 AM"). "" when not known."""
    if when is None:
        return ""
    tz = now.tzinfo or timezone.utc
    local = when.astimezone(tz)
    words = local.strftime("%I:%M %p").lstrip("0")
    if local.date() != now.astimezone(tz).date():
        words = local.strftime("%a ") + words
    return words


def _how_far(fraction: float) -> str:
    """How far into the task an account runs out, from the share of the task
    its room covers."""
    if fraction < 0.2:
        return "near the start"
    if fraction < 0.4:
        return "about a third of the way in"
    if fraction < 0.65:
        return "about halfway"
    return "near the end"


def _percent(points: float) -> str:
    return f"{max(1, int(round(points)))}%"


@dataclass(frozen=True)
class Look:
    """What :func:`look_ahead` found: the task would run ``account`` out.
    ``move_to`` is the account of the same group it starts on instead
    (D-46.1), else None (then ``resets`` is when the account resets)."""

    account_id: str
    account_name: str
    move_to: "dict[str, Any] | None"
    need: "Need | None"
    need_points: float
    left: float
    window: str
    read_at: "datetime | None"
    resets: "datetime | None"
    sentence: str
    group: str = ""
    extras: dict[str, Any] = field(default_factory=dict)
    #: Next leaps 46-c (D-46.2): the night's plan puts a task marked "any
    #: model" on one of the user's own local models instead (``{provider,
    #: model, name}``); only ``harness/night_forecast`` makes one.
    local_to: "dict[str, Any] | None" = None

    @property
    def moved(self) -> bool:
        return self.move_to is not None

    def line(self) -> dict[str, Any]:
        """What a reply line or a night row keeps: the sentence and, for a
        move, both accounts (ids and names only)."""
        out: dict[str, Any] = {"words": self.sentence, "from": self.account_id, "fromName": self.account_name}
        if self.move_to is not None:
            out.update({"to": str(self.move_to.get("id") or ""),
                        "toName": str(self.move_to.get("name") or ""),
                        "group": self.group})
        elif self.local_to is not None:
            out.update({"toName": str(self.local_to.get("name") or ""), "local": True})
        elif self.resets is not None:
            out["resetsAt"] = self.resets.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return out


def _need_words(need_: Need, points: float, window: str) -> str:
    runs = _RUNS_WORDS.get(need_.kind, "{n} earlier runs like it").format(n=need_.runs_seen)
    # A window whose length the vendor did not send (Codex may not): no
    # length is made up.
    of = f"a {window} window" if window else "a usage window"
    return f"This task needs about {_percent(points)} of {of} (estimated from {runs})."


def _left_words(name: str, left: float, read_at: "datetime | None", now: datetime) -> str:
    age = age_words(read_at, now)
    measured = f"measured {age}" if age else "measured"
    return f"{name} has {int(left)}% left ({measured})"


def sentence_for(look_need: Need, fit: _Fit, name: str, now: datetime, *,
                 move_to_name: str = "", line: bool = False) -> str:
    """The one sentence (pure): the need (estimated), the room (measured, and
    how old), then either the account it starts on or how far it would get
    and when the account resets. ``line`` (H-36): only the 95% line keeps it
    off the account (it would not run out): the sentence says that instead
    of how far it gets."""
    window = _window_adjective(fit.room)
    head = _need_words(look_need, fit.need_points, window)
    left = _left_words(name, fit.room.left, fit.room.read_at, now)
    if move_to_name:
        return f"{head} {left}. Starting on {move_to_name}."
    if line:
        when = clock_words(fit.room.resets, now)
        tail = f" It resets at {when}." if when else ""
        return f"{head} {left}, and {LINE_WORDS}.{tail}"
    how = _how_far(fit.room.left / fit.need_points if fit.need_points > 0 else 1.0)
    when = clock_words(fit.room.resets, now)
    tail = f" It resets at {when}." if when else ""
    return f"{head} {left}, so it will likely run out {how}.{tail}"


def planned_sentence(look_need: "Need | None", room: Room, need_points: float, name: str, now: datetime, *,
                     before: float = 0.0, move_to_name: str = "", local_name: str = "",
                     line: bool = False) -> str:
    """Next leaps 46-c: the one sentence for a task the night's plan placed
    (pure). With nothing held by tonight's earlier tasks it is
    :func:`sentence_for`'s own sentence (a move, or how far it gets);
    otherwise it says what they hold of the account (estimated). A task
    marked "any model" placed on a local model says where. ``line`` (H-36):
    the account is at the 95% line, or the plan's estimate would take it
    over: the sentence says so (with no need known, ``look_need`` None, it
    says only the measured room)."""
    window = _window_adjective(room)
    left = _left_words(name, room.left, room.read_at, now)
    if before > 0.0:
        left = f"{left}, and tonight's tasks before it need about {_percent(before)} of it"
    if line:
        left = f"{left}{';' if before > 0.0 else ', and'} {LINE_WORDS}"
    said = f"{_need_words(look_need, need_points, window)} {left}" if look_need is not None else left
    if local_name:
        return f"{said}. Starting on {local_name}, as this task may run on any model."
    if move_to_name:
        return f"{said}. Starting on {move_to_name}."
    when = clock_words(room.resets, now)
    tail = f" It resets at {when}." if when else ""
    if line:
        return f"{said}.{tail}"
    if before > 0.0:
        return f"{said}, so there is not enough left for it.{tail}"
    how = _how_far(room.left / need_points if need_points > 0 else 1.0)
    return f"{said}, so it will likely run out {how}.{tail}"


def _svc(platform: Any) -> Any:
    return getattr(platform, "iron_proxy", None)


def look_ahead(platform: Any, need_: "Need | None", account_id: str, *, may_move: bool,
               local_only: bool = False, now: "datetime | None" = None) -> "Look | None":
    """Before a task starts on ``account_id``: will it run that account out?

    None — nothing is said — when the work is Local only, nothing is known
    (no need, no window read, no rate), or the task fits. Otherwise a
    :class:`Look`: with ``may_move`` (the account was not the user's own
    pick for this task), another account of the SAME group (``Config.
    account_groups``) and the SAME vendor that is usable now, is not
    signed in to the same Claude login, and whose own known room fits the
    task — the one with the most room left — is named in ``move_to``. Cached
    reads only (``build_accounts.snapshot``); BLOCKING (the shared-login
    check reads two small files); never raises. With no ``now``, the PC's
    own clock (:data:`CLOCK`): its reset time is said in the user's time."""
    return assess(platform, need_, account_id, may_move=may_move, local_only=local_only, now=now)[1]


def assess(platform: Any, need_: "Need | None", account_id: str, *, may_move: bool,
           local_only: bool = False, now: "datetime | None" = None,
           line: bool = False) -> "tuple[str, Look | None]":
    """:func:`look_ahead` with what it KNOWS: ``(UNKNOWN, None)`` — nothing
    known (Local only, no need, no snapshot, the account not listed, no
    window read with its read time, no rate); ``(FITS, None)`` — a window
    read with a learned rate says the task fits every window known;
    ``(SHORT, Look)`` — it would run the account out. A task held for its
    account is let go only on ``FITS`` (or a press, or its reset passing),
    never because something stopped being known. ``line`` (H-36: the night's
    own check, ``harness/night_forecast.decide``): the task fits an account,
    its own or one to move to, only while it leaves it at 95% used at most.
    Never raises (UNKNOWN)."""
    try:
        if local_only or need_ is None or not account_id:
            return UNKNOWN, None
        from ..harness import build_accounts as BA

        when = _aware(now) or now_local()
        engine = getattr(platform, "engine", None)
        svc = _svc(platform)
        snap = BA.snapshot(svc)
        if snap is None:
            return UNKNOWN, None
        own = BA.find(svc, account_id)
        if own is None:
            return UNKNOWN, None
        fit = _fit(engine, account_id, snap[1].get(account_id), need_, when, line=line)
        if fit is None:
            return UNKNOWN, None
        if fit.fits:
            return FITS, None
        name = str(own.get("name") or account_id)
        move_to: "dict[str, Any] | None" = None
        group_name = ""
        if may_move:
            groups = getattr(getattr(platform, "config", None), "account_groups", None)
            found = BA.group_of(groups, account_id)
            if found is not None:
                group_name, ids = found
                best: "tuple[float, int, dict[str, Any]] | None" = None
                order = {r["id"]: i for i, r in enumerate(BA.vendor_rows(snap, own["vendor"], include_off=True))}
                for pid in ids:
                    if pid == account_id or pid not in order:
                        continue
                    row = BA.find(svc, pid)
                    if row is None or row.get("vendor") != own.get("vendor"):
                        continue
                    state = snap[1].get(pid)
                    if not BA.usable_now(row, state, when):
                        continue
                    if BA.shares_login(snap, account_id, pid):
                        continue  # one Claude login: one account's room
                    theirs = _fit(engine, pid, state, need_, when, line=line)
                    if theirs is None or not theirs.fits:
                        continue  # room not known, or not enough
                    key = (-theirs.room.left, order[pid], row)
                    if best is None or key[:2] < best[:2]:
                        best = key
                if best is not None:
                    move_to = best[2]
        by_line = line and (fit.need_points <= fit.room.left or fit.room.left <= _line_left())
        sentence = sentence_for(need_, fit, name, when,
                                move_to_name=str(move_to.get("name") or "") if move_to else "", line=by_line)
        return SHORT, Look(
            account_id=account_id, account_name=name, move_to=move_to, need=need_,
            need_points=fit.need_points, left=fit.room.left, window=_window_adjective(fit.room),
            read_at=fit.room.read_at, resets=fit.room.resets, sentence=sentence,
            group=group_name if move_to is not None else "",
        )
    except Exception:  # noqa: BLE001 — not known is the safe answer: nothing said
        log.debug("forecast: the look ahead failed", exc_info=True)
        return UNKNOWN, None


#: Default token estimate for an interactive Chat/Agent turn when no folder-
#: or agent-specific need history is supplied, used with learned rates to
#: detect accounts approaching 100% rate limits.
INTERACTIVE_DEFAULT_TOKENS = 10_000
#: Measured window usage percent at or above which an unpinned interactive
#: pick proactively prefers another usable account with more headroom even
#: before a learned rate exists.
INTERACTIVE_HIGH_WATER_PERCENT = 85.0


def select_interactive_account(
    platform: Any,
    proxy_provider: str,
    *,
    need_: "Need | None" = None,
    local_only: bool = False,
    now: "datetime | None" = None,
) -> "str | None":
    """Choose an account id for an UNPINNED interactive Chat/Agent turn on
    ``proxy_provider`` (``"anthropic"`` / ``"openai"`` or ``"claude-cli"`` /
    ``"codex-cli"``), proactively avoiding accounts approaching 100% rate
    limits.

    Consults :func:`assess` first (using learned rates and cached window reads),
    and also checks measured window headroom against
    :data:`INTERACTIVE_HIGH_WATER_PERCENT` when no rate is learned yet.

    Guarantees:
    * Returns ``None`` (keep Iron-Proxy's default pick) when a user pin is
      armed (``iron_proxy.pin.current()``), when Local only is active, when
      fewer than 2 usable accounts exist, when forecast/snapshot data is
      unavailable, or when the default account already has healthy headroom.
    * Never crosses outside the default account's configured account group
      (``Config.account_groups``) when one is defined.
    * Never picks an account sharing the same Claude login, never makes
      network calls (cached snapshot only), and never raises.
    """
    try:
        from ..iron_proxy import pin as _pin
        from . import egress as _egress

        if local_only or _egress.current_scope().on:
            return None
        if _pin.current() is not None:
            return None

        from ..harness import build_accounts as BA

        raw = str(proxy_provider or "").strip().lower()
        vendor = (
            BA.VENDOR_OF_PROXY.get(raw)
            or BA.VENDOR_OF_PROVIDER.get(raw)
            or (raw if raw in ("claude", "codex") else "")
        )
        if vendor not in ("claude", "codex"):
            return None

        svc = _svc(platform)
        snap = BA.snapshot(svc)
        if snap is None:
            return None

        when = _aware(now) or now_local()
        rows = BA.vendor_rows(snap, vendor, include_off=False)
        usable = [r for r in rows if BA.usable_now(r, snap[1].get(r["id"]), when)]
        if len(usable) < 2:
            return None

        primary = usable[0]
        primary_id = str(primary["id"])
        groups = getattr(getattr(platform, "config", None), "account_groups", None)
        found_group = BA.group_of(groups, primary_id)

        # Eligible alternatives: same group when primary belongs to a group;
        # otherwise any other usable account of the same vendor (not sharing
        # the same Claude login).
        group_ids = set(found_group[1]) if found_group is not None else None
        alternatives = [
            r for r in usable[1:]
            if (group_ids is None or r["id"] in group_ids)
            and not BA.shares_login(snap, primary_id, r["id"])
        ]
        if not alternatives:
            return None

        turn_need = need_ or Need(
            tokens=INTERACTIVE_DEFAULT_TOKENS,
            runs_seen=MIN_RUNS,
            kind=KIND_FOLDER,
        )
        status, look = assess(
            platform,
            turn_need,
            primary_id,
            may_move=True,
            local_only=local_only,
            now=when,
        )
        if status == SHORT and look is not None and look.moved and look.move_to:
            target_id = str(look.move_to.get("id") or "")
            if target_id and target_id != primary_id:
                return target_id

        engine = getattr(platform, "engine", None)
        if status == SHORT and found_group is None:
            # No account group was configured, so assess() did not populate
            # move_to; choose the ungrouped same-vendor alternative with the
            # most room that fits (or, if none has a learned rate yet, the
            # lowest measured usage below the high-water mark).
            best_fit: "tuple[float, int, str] | None" = None
            for idx, row in enumerate(alternatives):
                pid = str(row["id"])
                theirs = _fit(engine, pid, snap[1].get(pid), turn_need, when)
                if theirs is not None and theirs.fits:
                    key = (-theirs.room.left, idx, pid)
                    if best_fit is None or key[:2] < best_fit[:2]:
                        best_fit = key
            if best_fit is not None:
                return best_fit[2]

        # Measured headroom fallback (also covers accounts approaching 100%
        # before a per-account rate has been learned).
        def _peak_used(pid: str) -> "float | None":
            live = rooms(snap[1].get(pid), when)
            if live:
                return max(r.used for r in live)
            peak = BA.peak_percent(snap[1].get(pid), when)
            return float(peak) if peak is not None else None

        primary_peak = _peak_used(primary_id)
        if primary_peak is None or (status != SHORT and primary_peak < INTERACTIVE_HIGH_WATER_PERCENT):
            return None

        best_alt: "tuple[float, int, str] | None" = None
        for idx, row in enumerate(alternatives):
            pid = str(row["id"])
            alt_peak = _peak_used(pid)
            # An account with no window usage yet (0% used / freshly reset) or
            # strictly lower usage below the high-water mark has headroom.
            eff_used = 0.0 if alt_peak is None else alt_peak
            if eff_used < primary_peak and eff_used < INTERACTIVE_HIGH_WATER_PERCENT:
                key = (eff_used, idx, pid)
                if best_alt is None or key[:2] < best_alt[:2]:
                    best_alt = key
        return best_alt[2] if best_alt is not None else None
    except Exception:  # noqa: BLE001 — never fail or block an interactive turn
        log.debug("forecast: interactive account selection failed", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# a queued piece of work: start it, move it, or hold it for the user's press
# --------------------------------------------------------------------------- #

START = "start"
MOVE = "move"
HOLD = "hold"
SKIP = "skip"
#: Next leaps 46-c (D-46.2): a night task marked "any model" starts on one of
#: the user's own local models (only the night's plan answers it).
LOCAL = "local"

#: The user's two answers to work held because it would run its account out.
CHOICE_ANYWAY = "anyway"
CHOICE_WAIT = "wait"
CHOICES = (CHOICE_ANYWAY, CHOICE_WAIT)
#: The keys a held or moved piece of work keeps (everything else is dropped).
#: ``read_at``: when the window read its sentence says was made (a held or
#: moved row says it as a clock time, :func:`shown`); ``held_at``: when this hold
#: began (kept while a newer read rewrites the words; an Undo checks it).
KEPT_KEYS = ("words", "account", "account_name", "to", "to_name", "resets_at", "choice", "read_at", "held_at",
             # H-38 part C: why a night task waits when its account's use
             # could not be read ("account", ``night_forecast.UNREAD_MARK``).
             "unread")


@dataclass
class Decision:
    """What a queue does with one piece of work before it starts."""

    kind: str = START
    #: The account it starts on when it is not its own ("" = as before).
    account: str = ""
    #: What to keep on the work (``{}`` clears it; None leaves it as it is).
    keep: "dict[str, Any] | None" = None
    #: The session's first line (:meth:`Look.line`).
    line: "dict[str, Any] | None" = None
    #: For a move: the account's row (``id``, ``name``, ``provider``); for
    #: :data:`LOCAL` (46-c): the local model (``provider``, ``model``,
    #: ``name``).
    move_to: "dict[str, Any] | None" = None


def clean_kept(data: Any, limit: int = 2000) -> dict[str, Any]:
    """A piece of work's kept look ahead, cleaned: ``{}`` when there is none.
    ``held`` / ``moved`` are booleans; ``choice`` only when it is one of
    :data:`CHOICES`. Pure."""
    if not isinstance(data, Mapping) or not str(data.get("words") or "").strip():
        return {}
    out: dict[str, Any] = {k: str(data[k])[:limit] for k in KEPT_KEYS
                           if isinstance(data.get(k), str) and data.get(k)}
    out["held"] = data.get("held") is True
    out["moved"] = data.get("moved") is True
    if out.get("choice") not in CHOICES:
        out.pop("choice", None)
    return out


def decide_queued(kept: "Mapping[str, Any] | None", look: Any, now: datetime) -> Decision:
    """The one rule for a queued piece of work (a night task, an agent's
    queued task), given what it kept (``kept``: :func:`clean_kept`'s shape)
    and a zero-argument ``look`` that answers :func:`assess`'s ``(status,
    Look)`` for the account it would start on:

    * Start anyway pressed: it starts on its own account (``keep={}``).
    * Wait for the reset pressed, and the reset time has passed: it starts.
    * the look ahead says it FITS: it starts; a hold is over.
    * nothing is known: a held piece stays held (``SKIP``) until a read shows
      room or its reset time passes; one that was never held starts as before
      and nothing is said.
    * it would run the account out and another account of the group has room
      (``Look.moved``): ``MOVE`` there, said.
    * it would run out with no room in the group: ``HOLD`` with the sentence
      (a later pass that finds the same account still short ``SKIP``s it and
      keeps the user's press, if any; its words are written again only when
      that look comes from a NEWER window read, so the row says the newest
      figure — once per read, never every pass).

    A piece whose reset time has passed is let go too, unless a new read
    finds it short again (then it is held with the new words). ``kept`` is
    what the caller READ; a press can land before it writes, so the callers
    (the night pass, the agents' dispatcher) write ``keep``, and start or
    move work that kept a look ahead, only while the stored look ahead is
    still that hold (:func:`same_hold`, review 4). Pure but for ``look``;
    never raises (START, nothing kept)."""
    try:
        kept = dict(kept or {})
        held = kept.get("held") is True
        choice = str(kept.get("choice") or "") if held else ""
        resets = _parse(kept.get("resets_at")) if held else None
        reset_passed = resets is not None and resets <= now
        if held and choice == CHOICE_ANYWAY:
            return Decision(keep={})
        if held and choice == CHOICE_WAIT and reset_passed:
            return Decision(keep={})
        status, found = look()
        if status == FITS:
            return Decision(keep={} if kept else None)
        if status != SHORT or found is None:
            if held and not reset_passed:
                return Decision(kind=SKIP)  # nothing known: it waits on, as it said
            return Decision(keep={} if kept else None)
        if found.local_to is not None and not found.moved:
            # Next leaps 46-c (D-46.2): a night task marked "any model" that
            # no account of its group has room for starts on one of the
            # user's own local models, said like a move (no account: ``to``
            # stays empty, ``to_name`` names the model).
            to = dict(found.local_to)
            local = {"words": found.sentence, "moved": True, "account": found.account_id,
                     "account_name": found.account_name, "to_name": str(to.get("name") or "")}
            if found.read_at is not None:
                local["read_at"] = _iso(found.read_at)
            return Decision(kind=LOCAL, line=found.line(), move_to=to, keep=local)
        if found.moved:
            to = found.move_to or {}
            moved = {"words": found.sentence, "moved": True, "account": found.account_id,
                     "account_name": found.account_name, "to": str(to.get("id") or ""),
                     "to_name": str(to.get("name") or "")}
            if found.read_at is not None:
                # Review 4: a moved row stays on Tonight and in an agent's
                # inbox after the start; its read is said as a clock time
                # there (shown), never the age written at the start.
                moved["read_at"] = _iso(found.read_at)
            return Decision(
                kind=MOVE, account=str(to.get("id") or ""), line=found.line(), move_to=dict(to), keep=moved,
            )
        if held and not reset_passed and kept.get("account") == found.account_id:
            # Still short, still waiting for the user's answer: the words
            # already kept stand, unless this look comes from a NEWER read
            # (review 3): then they say its figure, the answer and the hold's
            # start kept.
            before = _parse(kept.get("read_at"))
            if found.read_at is None or (before is not None and found.read_at <= before):
                return Decision(kind=SKIP)
            return Decision(kind=SKIP, keep=_reheld(kept, found))
        line = found.line()
        keep = {"words": found.sentence, "held": True, "account": found.account_id,
                "account_name": found.account_name, "held_at": _iso(now)}
        if found.read_at is not None:
            keep["read_at"] = _iso(found.read_at)
        if line.get("resetsAt"):
            keep["resets_at"] = str(line["resetsAt"])  # none known: nothing to wait for
        return Decision(kind=HOLD, line=line, keep=keep)
    except Exception:  # noqa: BLE001 — a look ahead never stops the queue
        log.debug("forecast: a queued decision failed", exc_info=True)
        return Decision()


def _reheld(kept: Mapping[str, Any], found: Look) -> dict[str, Any]:
    """A held piece of work's kept look ahead, rewritten from a NEWER read
    that still finds its account short: the new sentence, read time and
    reset time; the user's answer and when the hold began stay."""
    keep: dict[str, Any] = {k: kept[k] for k in ("choice", "held_at", "resets_at") if kept.get(k)}
    keep.update({"words": found.sentence, "held": True, "account": found.account_id,
                 "account_name": found.account_name})
    if found.read_at is not None:
        keep["read_at"] = _iso(found.read_at)
    if found.resets is not None:
        keep["resets_at"] = _iso(found.resets)
    return keep


#: The read's age in a sentence: "Account A has 25% left (measured 3 minutes
#: ago)" (:func:`_left_words`).
_MEASURED = re.compile(r"(\bhas \d{1,3}% left )\(measured[^()]{0,40}\)")


def shown(kept: "Mapping[str, Any] | None", now: "datetime | None" = None) -> dict[str, Any]:
    """A kept look ahead as a row shows it (review 3). A row stays for hours
    or days (a HELD piece of work waits; a MOVED one stays on Tonight and in
    an agent's inbox after it started, review 4), so an age written when it
    was kept ("3 minutes ago") would go stale: its read is said as the clock
    time it was made instead ("measured at 12:57 PM"; another day gets its
    weekday, :func:`clock_words`). Words whose read time was not kept are
    shown as kept. Pure but for the clock; never raises."""
    out = dict(kept or {})
    try:
        read_at = _parse(out.get("read_at"))
        words = str(out.get("words") or "")
        if read_at is None or not words:
            return out
        when = clock_words(read_at, _aware(now) or now_local())
        out["words"] = _MEASURED.sub(lambda m: f"{m.group(1)}(measured at {when})", words, count=1)
    except Exception:  # noqa: BLE001 — the words as kept
        log.debug("forecast: a kept row's words could not be re-said", exc_info=True)
    return out


def same_hold(stored: "Mapping[str, Any] | None", read: "Mapping[str, Any] | None") -> bool:
    """Is a queued piece of work's STORED look ahead still the one a pass
    read before it decided (review 4)? The same hold (``held``, when it
    began) with the same answer (``choice``): a Start anyway, a Wait for the
    reset, an Undo of either, or an edit that cleared a hold, landed since
    make it another, and the pass's write is refused (the next pass decides
    with it). Words a row re-says (:func:`shown`) do not count. Pure."""
    def key(k: "Mapping[str, Any] | None") -> tuple[bool, str, str]:
        k = k or {}
        return (k.get("held") is True, str(k.get("choice") or ""), str(k.get("held_at") or ""))

    return key(stored) == key(read)


def hold_mark(kept: "Mapping[str, Any] | None") -> str:
    """Which hold a kept look ahead is (an Undo puts back only the hold its
    answer was given to): when the hold began, or, for one kept without it,
    its words. Pure."""
    kept = kept or {}
    return str(kept.get("held_at") or "") or "words:" + str(kept.get("words") or "")


def held_words(kept: "Mapping[str, Any] | None") -> str:
    """What happens next to a held piece of work, after its sentence: what
    :func:`decide_queued` really does, so the row never says it waits for a
    press it does not wait for ("" for work that is not held). Pure.

    * nobody answered, reset time known: it starts by itself when a read
      shows room, or once its reset time has passed unless a read then still
      finds it short (then it is held again, in new words);
    * nobody answered, no reset time: a read that shows room, or Start anyway;
    * Wait for the reset: it starts once the reset time has passed, whatever
      a read then says, or sooner when a read shows room;
    * Start anyway: at the next chance, on its own account.

    The dashboard's twin is ``lib/nightShift.forecastWords``."""
    kept = kept or {}
    if kept.get("held") is not True:
        return ""
    resets = _parse(kept.get("resets_at"))
    name = str(kept.get("account_name") or "its account")
    if kept.get("choice") == CHOICE_WAIT and resets is not None:
        return (f"You chose Wait for the reset: it starts by itself after {name}'s reset at "
                f"{clock_words(resets, now_local())}, or sooner when a read shows room.")
    if kept.get("choice") == CHOICE_ANYWAY:
        return "Starts on its account at the next chance (you chose Start anyway)."
    if resets is None:
        return "Waits for your Start anyway, or for a new read that shows room."
    return (f"It starts by itself when a read shows room, or after {name}'s reset at "
            f"{clock_words(resets, now_local())} unless a read then still finds it short.")


__all__ = [
    "AccountRate",
    "CHOICES",
    "CHOICE_ANYWAY",
    "CHOICE_WAIT",
    "CLOCK",
    "Decision",
    "FITS",
    "HOLD",
    "INTERACTIVE_DEFAULT_TOKENS",
    "INTERACTIVE_HIGH_WATER_PERCENT",
    "KIND_AGENT",
    "KIND_FOLDER",
    "KIND_NIGHT",
    "LAST_RUNS",
    "LOCAL",
    "Look",
    "MIN_RUNS",
    "MOVE",
    "Need",
    "Rate",
    "Room",
    "SHORT",
    "SKIP",
    "START",
    "UNKNOWN",
    "age_words",
    "assess",
    "bind",
    "clean_kept",
    "clock_words",
    "decide_queued",
    "fold",
    "held_words",
    "hold_mark",
    "look_ahead",
    "need",
    "now_local",
    "observe_call",
    "planned_sentence",
    "rate",
    "rooms",
    "same_hold",
    "select_interactive_account",
    "sentence_for",
    "shown",
    "windows_read",
]
