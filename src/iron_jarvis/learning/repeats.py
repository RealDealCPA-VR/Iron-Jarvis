"""THE THIRD TIME (next leaps 19-a, build-out plan R3.23, idea 19): the same
kind of task asked for in chat on three different days becomes ONE skill
draft, written in the night review and waiting in Improvements.

Three steps, each its own function:

* :func:`units` (BLOCKING, bounded) turns the owner's chats into UNITS of
  work: each task of ``eval.autonomy.split_conversation`` that ended well,
  with the owner's own request words, the tools Iron Jarvis used for it in
  order (from the LEDGER: the chat's run rows found by ``thread_id``, and the
  ``"chat"`` tool rows inside their windows, each row given to the ONE turn
  whose window holds it, ``detections/ledger``'s rule), the kinds of files
  read and written (extensions only, never names), the model that answered
  (the newest run row) and whether the chat was Local only. At most
  :data:`THREADS_MAX` chats touched in the last :data:`WINDOW_DAYS` days,
  newest first; the run and tool rows are read once, bounded.
* :func:`groups` (PURE) groups units: two match when their request words
  meet the templates' rule (``templates.similarity`` >= ``SAME_TASK``) AND
  they used at least two of the same tools in the same order, or read and
  wrote the same kinds of files. A group needs :data:`MIN_UNITS` units on
  :data:`MIN_DAYS` different days within :data:`WINDOW_DAYS` days (D-19.1).
  Left out before grouping: a task whose reply ran at LOW trust (it read a
  web page or a message from outside: what it read is data, never a skill),
  a chat another computer or a messaging channel writes (``owner ==
  "daemon"``), and a task whose client owner cannot be worked out. Units are
  grouped only with units of the SAME owner (no client, or one client): a
  draft never mixes two clients' work.
* :func:`detect` (BLOCKING) leaves out a group already covered (a skill that
  does it, ``SkillLearningEngine._matches_existing_skill``; a saved template;
  a schedule with the same words), one whose tasks an earlier candidate
  already holds, and one like a chat draft the owner rejected; every other
  group becomes ONE ``SkillCandidateRecord`` with ``source="chat"`` and its
  evidence. No model. The night review then writes the draft
  (``improve/night_review``, the ``repeat`` row) on the newest unit's model,
  through ``improve/budget.may_spend``, inside the Local only scope when any
  of the chats was Local only; ``skills/learning`` re-reads the chats, sends
  them masked, scanned and fenced, and HOLDS a draft that names a client.

AGENT RUNS (the intelligence plan, release 10): one run is no longer
enough for a new skill. :func:`run_units` makes a unit of each run the OWNER
asked for as a task of its own (:func:`asked_for`: untagged, ``user…`` or
``project…``), that ended well and did the run lane's bar of work; never a
run a chat handed its task to (``chat…``: that chat's task is already a
unit, so the work counts ONCE), a mission's (``job…``), an unattended door's
(a schedule, a workflow, a rule, the phone, another computer: nobody asked
just then), or a run another run started (``AgentRun.parent_id``). Runs are
grouped only with runs, by the same rule, and become ONE candidate with
``source="run"``; the night review writes it the same way, on the newest
run's model and account.

Release 10 also CHECKS every draft's final text when it is written
(``skills/draft_check``, at ``SkillLearningEngine._checked_mint``): masked,
scanned, no client named (else held), and :func:`checked_line` is said only
when no figure and no name from the work is in it.

Nothing here raises into the night review: :func:`detect` answers 0 when a
store cannot be read (fail closed: no candidate on a guess).
"""

from __future__ import annotations

import json
import logging
import math
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable, Sequence

log = logging.getLogger(__name__)

#: D-19.1: three times, on three different days, within five weeks.
MIN_UNITS = 3
MIN_DAYS = 3
WINDOW_DAYS = 35
#: Chats read at most (the newest touched in the window).
THREADS_MAX = 400
#: Chat run rows and chat tool rows read at most (the newest in the window).
RUNS_MAX = 20_000
TOOL_ROWS_MAX = 20_000
#: Two lists of tools match when they share this many, in the same order.
SHARED_TOOLS = 2
#: Units the grouping rule looks at, at most (the newest).
UNITS_MAX = 2000
#: Candidates one :func:`detect` call adds at most.
MINT_MAX = 5
#: A tool row is written a moment before its turn's run row (the ledger's
#: own slack, ``detections/ledger._TURN_SLACK``).
SLACK_S = 2.0
#: The longest file extension counted as a kind.
_EXT_MAX = 8

CHAT = "chat"
#: 19-c: a piece of work from the work record (``workmap/lookup.repeat_rows``):
#: a Build › Code session in a real coding tool, or the owner's chat in one.
WORK = "work"
#: The owner key of a unit whose client owner could not be worked out.
UNKNOWN_OWNER = "?"


@dataclass(frozen=True)
class Unit:
    """One task the owner asked for and Iron Jarvis finished well."""

    source: str                 # "chat"
    ref: str                    # the chat's id
    start: float                # epoch seconds (the request line's ``at``)
    end: float = math.inf       # the next task's start, or open
    words: str = ""             # the owner's request, as sent
    tools: tuple[str, ...] = ()  # the tools used, in order of first use
    kinds_in: frozenset[str] = frozenset()
    kinds_out: frozenset[str] = frozenset()
    provider: str = ""
    model: str = ""
    #: The Iron-Proxy account the task ran on ("" = none chosen: the chat ran
    #: on Iron-Proxy's own pick, unpinned). See :func:`_account_of`.
    account: str = ""
    local_only: bool = False
    low_trust: bool = False
    remote: bool = False
    #: "" = no client's work; "client:<id>[,…]" = whose; "?" = unknown.
    owner: str = ""
    #: 19-c, a piece of the work record (``source == "work"``): the coding
    #: tool's own chat it is read again from, ``<tool>:<the tool's chat id>``.
    chat: str = ""


@dataclass
class Group:
    """Units that are the same kind of task, newest first."""

    units: list[Unit]
    tools: list[str] = field(default_factory=list)   # used by every unit, newest's order
    kinds_in: list[str] = field(default_factory=list)
    kinds_out: list[str] = field(default_factory=list)
    days: list[str] = field(default_factory=list)    # ISO local days, oldest first

    @property
    def newest(self) -> Unit:
        return self.units[0]


# --------------------------------------------------------------------------- #
# pure pieces
# --------------------------------------------------------------------------- #
def _ordered_shared(a: Sequence[str], b: Sequence[str]) -> int:
    """How many tools two lists share in the same order (longest common
    subsequence). Pure."""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _work_matches(a: Unit, b: Unit) -> bool:
    """The work half of the rule: two shared tools in order, or the same
    file kinds in and out (not none)."""
    if _ordered_shared(a.tools, b.tools) >= SHARED_TOOLS:
        return True
    same_kinds = a.kinds_in == b.kinds_in and a.kinds_out == b.kinds_out
    return same_kinds and bool(a.kinds_in or a.kinds_out)


def matches(a: Unit, b: Unit) -> bool:
    """Are ``a`` and ``b`` the same kind of task? The words rule AND (two
    shared tools in order, or the same file kinds in and out, not none)."""
    from ..templates import SAME_TASK, similarity, task_tokens

    if similarity(task_tokens(a.words), task_tokens(b.words)) < SAME_TASK:
        return False
    return _work_matches(a, b)


def day_of(start: float, tz: "tzinfo | None" = None) -> date:
    """The day a unit was asked for, in ``tz`` (None = this PC's own)."""
    moment = datetime.fromtimestamp(start, timezone.utc)
    return moment.astimezone(tz).date() if tz is not None else moment.astimezone().date()


def eligible(u: Unit) -> bool:
    """May this unit be grouped at all? Not a low-trust reply, not a chat
    another computer or channel writes, an owner that is known, and a
    request with enough words for the rule."""
    from ..templates import MIN_TOKENS, task_tokens

    if u.low_trust or u.remote or u.owner == UNKNOWN_OWNER:
        return False
    return len(task_tokens(u.words)) >= MIN_TOKENS


def group_of(us: list[Unit], *, tz: "tzinfo | None" = None) -> Group:
    """The group these units make, newest first: the tools EVERY unit used
    (in the newest one's order), the file kinds when all agree, the days.
    Pure."""
    us = sorted(us, key=lambda u: (-u.start, u.ref))
    seed = us[0]
    return Group(
        units=us, tools=[t for t in seed.tools if all(t in u.tools for u in us)],
        kinds_in=sorted(seed.kinds_in) if all(u.kinds_in == seed.kinds_in for u in us) else [],
        kinds_out=sorted(seed.kinds_out) if all(u.kinds_out == seed.kinds_out for u in us) else [],
        days=sorted({day_of(u.start, tz).isoformat() for u in us}),
    )


def qualifies(us: list[Unit], *, tz: "tzinfo | None" = None) -> bool:
    """D-19.1: at least :data:`MIN_UNITS` units on :data:`MIN_DAYS` days."""
    return len(us) >= MIN_UNITS and len({day_of(u.start, tz) for u in us}) >= MIN_DAYS


def groups(units: Iterable[Unit], *, tz: "tzinfo | None" = None) -> list[Group]:
    """The repeats among ``units`` (see the module docstring). PURE: reads
    only its input. Each unit joins at most one group; a group is built
    around its newest unit, so the draft is written on the newest model.
    BOUNDED: the newest :data:`UNITS_MAX` eligible units only, each
    request's words split once (the night review runs this on a thread
    that holds the interpreter)."""
    from ..templates import SAME_TASK, similarity, task_tokens

    pool = sorted((u for u in units if eligible(u)), key=lambda u: (-u.start, u.ref))[:UNITS_MAX]
    words = [task_tokens(u.words) for u in pool]
    taken: set[int] = set()
    out: list[Group] = []
    for i, seed in enumerate(pool):
        if i in taken:
            continue
        members = [seed]
        picked = [i]
        for j in range(i + 1, len(pool)):
            other = pool[j]
            if seed.start - other.start > WINDOW_DAYS * 86400:
                break  # oldest last: none further back can be in the window
            # Release 10: a group is all chats or all runs (each is read
            # again, and drafted from, by its own source's rules).
            if j in taken or other.owner != seed.owner or other.source != seed.source:
                continue
            if similarity(words[i], words[j]) >= SAME_TASK and _work_matches(seed, other):
                members.append(other)
                picked.append(j)
        if not qualifies(members, tz=tz):
            continue
        taken.update(picked)
        out.append(group_of(members, tz=tz))
    return out


# --------------------------------------------------------------------------- #
# 19-c: one time short of a repeat (pure)
# --------------------------------------------------------------------------- #
#: Near repeats one night keeps at most (the newest first).
NEAR_MAX = 40


def near_groups(units: Iterable[Unit], *, tz: "tzinfo | None" = None,
                taken: "Iterable[tuple[str, float]]" = ()) -> list[Group]:
    """19-c: the kinds of task done ONE time short of a repeat: at least
    :data:`MIN_UNITS` - 1 units on :data:`MIN_DAYS` - 1 different days, by
    exactly the rule of :func:`groups` (built around the newest unit, same
    owner, same source, the words AND the work), that are not a repeat yet.
    One more such task on ANOTHER day would make them one (the moment line,
    ``learning/repeat_line``). ``taken``: ``(ref, start)`` of units a repeat
    already holds (left out). PURE and BOUNDED like :func:`groups`; at most
    :data:`NEAR_MAX` near repeats, the newest first."""
    from ..templates import SAME_TASK, similarity, task_tokens

    held = {(str(r), float(t)) for r, t in taken}
    pool = sorted((u for u in units if eligible(u) and (u.ref, u.start) not in held),
                  key=lambda u: (-u.start, u.ref))[:UNITS_MAX]
    words = [task_tokens(u.words) for u in pool]
    used: set[int] = set()
    out: list[Group] = []
    for i, seed in enumerate(pool):
        if len(out) >= NEAR_MAX:
            break
        if i in used:
            continue
        members = [seed]
        picked = [i]
        for j in range(i + 1, len(pool)):
            other = pool[j]
            if seed.start - other.start > WINDOW_DAYS * 86400:
                break
            if j in used or other.owner != seed.owner or other.source != seed.source:
                continue
            if similarity(words[i], words[j]) >= SAME_TASK and _work_matches(seed, other):
                members.append(other)
                picked.append(j)
        if qualifies(members, tz=tz):
            # Already a repeat (tonight's draft): none of its tasks is
            # "one time short" under another seed either.
            used.update(picked)
            continue
        days = {day_of(u.start, tz) for u in members}
        if len(members) < MIN_UNITS - 1 or len(days) < MIN_DAYS - 1:
            continue
        used.update(picked)
        out.append(group_of(members, tz=tz))
    return out


# --------------------------------------------------------------------------- #
# 19-b: the rhythm of a repeat (pure)
# --------------------------------------------------------------------------- #
#: Weekly: consecutive weeks, and at most this many skipped weeks in all.
WEEK_GAPS = 1
#: Monthly: every day within this many days of one day of the month.
MONTH_SPREAD = 2
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
#: APScheduler reads a crontab's day NUMBER from Monday = 0, every other
#: crontab from Sunday = 0; a day NAME reads the same everywhere.
_CRON_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Rhythm:
    """When a repeat comes round: ``weekly`` on ``weekday`` (Monday = 0) or
    ``monthly`` on ``day`` (1..28), at ``hour`` local time."""

    kind: str
    hour: int
    weekday: int = -1
    day: int = 0

    @property
    def cron(self) -> str:
        """The schedule's crontab (the scheduler's own zone: this PC's)."""
        if self.kind == "weekly":
            return f"0 {self.hour} * * {_CRON_DAYS[self.weekday]}"
        return f"0 {self.hour} {self.day} * *"

    @property
    def words(self) -> str:
        """"each Monday at 9am", "on the 1st of each month at 2pm"."""
        if self.kind == "weekly":
            return f"each {_DAY_NAMES[self.weekday]} at {clock_words(self.hour)}"
        return f"on the {ordinal(self.day)} of each month at {clock_words(self.hour)}"

    @property
    def often_words(self) -> str:
        """"every Monday", "around the 1st of each month" (the intelligence
        plan, release 11: "You do this every Monday.")."""
        if self.kind == "weekly":
            return f"every {_DAY_NAMES[self.weekday]}"
        return f"around the {ordinal(self.day)} of each month"

    @property
    def on_days_words(self) -> str:
        """"on a Monday", "within 2 days of the 1st of the month"."""
        if self.kind == "weekly":
            return f"on a {_DAY_NAMES[self.weekday]}"
        return f"within {MONTH_SPREAD} days of the {ordinal(self.day)} of the month"


def clock_words(hour: int) -> str:
    """9 -> "9am", 0 -> "12am", 12 -> "12pm", 16 -> "4pm" (the Schedules
    page's own way of saying an hour). Pure."""
    h = int(hour) % 24
    return f"{h % 12 or 12}{'am' if h < 12 else 'pm'}"


def ordinal(n: int) -> str:
    n = int(n)
    tail = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{tail}"


def rhythm(starts: "Iterable[float] | Group", *, tz: "tzinfo | None" = None) -> "Rhythm | None":
    """Do these tasks come round on a rhythm? PURE (reads its input only).

    ``starts`` are the tasks' start times (epoch seconds), or a
    :class:`Group`. WEEKLY when every task fell on the same weekday in
    consecutive weeks, at most :data:`WEEK_GAPS` week skipped in all.
    MONTHLY when every task fell in a different month, consecutive months
    (one skipped at most), and each within :data:`MONTH_SPREAD` days of the
    same day of the month (the median one; never past the 28th, so the
    schedule fires every month). The hour is the hour of the MEDIAN start
    (the time of day, local), so the run is done by when the owner usually
    asks. Needs :data:`MIN_DAYS` different days. None otherwise."""
    if isinstance(starts, Group):
        starts = [u.start for u in starts.units]
    moments = sorted(
        datetime.fromtimestamp(float(s), timezone.utc).astimezone(tz) if tz is not None
        else datetime.fromtimestamp(float(s), timezone.utc).astimezone()
        for s in starts if s is not None and math.isfinite(float(s))
    )
    days = sorted({m.date() for m in moments})
    if len(days) < MIN_DAYS:
        return None
    minutes = sorted(m.hour * 60 + m.minute for m in moments)
    hour = minutes[(len(minutes) - 1) // 2] // 60
    if len({d.weekday() for d in days}) == 1:
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        if all(g in (7, 14) for g in gaps) and sum(g == 14 for g in gaps) <= WEEK_GAPS:
            return Rhythm(kind="weekly", hour=hour, weekday=days[0].weekday())
        return None
    months = [d.year * 12 + d.month for d in days]
    steps = [b - a for a, b in zip(months, months[1:])]
    if not all(s in (1, 2) for s in steps) or sum(s == 2 for s in steps) > 1:
        return None
    doms = sorted(d.day for d in days)
    middle = doms[(len(doms) - 1) // 2]
    if middle > 28 or any(abs(x - middle) > MONTH_SPREAD for x in doms):
        return None
    return Rhythm(kind="monthly", hour=hour, day=middle)


def _iso(epoch: float) -> "str | None":
    if not math.isfinite(epoch):
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat()


def _masked(text: str) -> str:
    """The owner's words as kept: secret-shaped values masked
    (``detections/redact.mask``), the way every record a model may read is."""
    from ..detections.redact import mask

    return str(mask(str(text or "")) or "")


def evidence_of(group: Group, *, words: bool = True) -> dict[str, Any]:
    """What a chat candidate keeps (``evidence_json``): enough to find each
    task again, never a file's name. ``words=False`` (a DRAFT's evidence)
    keeps none of the owner's words: the rejected-draft check reads them off
    the candidate, which a deleted chat takes them from. Pure."""
    def _unit(u: Unit) -> dict[str, Any]:
        row: dict[str, Any] = {
            # Release 10: a run's task is found again by its run's id; 19-c:
            # a piece of the work record's by its row's id.
            ({RUN: "run", WORK: "work"}.get(u.source, "thread")): u.ref, "start": u.start,
            "end": u.end if math.isfinite(u.end) else None,
            "at": _iso(u.start), "provider": u.provider, "model": u.model,
            "account": u.account, "local_only": bool(u.local_only),
        }
        if u.source == WORK and u.chat:
            # 19-c: the coding tool's own chat it is read again from (the
            # tryout reads it the way a taught chat is read, ``skills/tryout``).
            row["outside"] = u.chat
        if words:
            row["words"] = _masked(u.words)[:2000]
        return row

    return {
        "units": [_unit(u) for u in group.units],
        # 19-c: whose work it was ("" none, "client:<id>" one client): a
        # draft that names ONLY that client becomes that client's own skill
        # (``skills/learning._client_of_draft`` reads the chats again).
        "owner": str(group.newest.owner or ""),
        "tools": list(group.tools),
        "kinds_in": list(group.kinds_in),
        "kinds_out": list(group.kinds_out),
        "days": list(group.days),
    }


def load_evidence(text: Any) -> dict[str, Any]:
    """A candidate's or a draft's evidence, or {} when it holds none."""
    try:
        got = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def days_words(days: Iterable[str]) -> str:
    """"3, 10 and 17 November"; "28 October, 4 and 11 November". Each day
    once, oldest first. "" when none can be read. Pure."""
    seen: list[date] = []
    for d in days or ():
        try:
            day = date.fromisoformat(str(d))
        except ValueError:
            continue
        if day not in seen:
            seen.append(day)
    seen.sort()
    if not seen:
        return ""
    runs: list[list[date]] = []
    for day in seen:
        if runs and (runs[-1][0].year, runs[-1][0].month) == (day.year, day.month):
            runs[-1].append(day)
        else:
            runs.append([day])
    pieces = [f"{_and([str(d.day) for d in run])} {_MONTHS[run[0].month - 1]}" for run in runs]
    if len(pieces) == 1:
        return pieces[0]
    return ", ".join(pieces[:-1]) + (", " if " and " in pieces[-1] else " and ") + pieces[-1]


def times_line(evidence: dict[str, Any]) -> str:
    """"You asked for this 3 times, on 3, 10 and 17 November." Counted from
    the evidence's own tasks: every one is a request the owner sent. ""
    when the evidence holds none."""
    units = evidence.get("units") if isinstance(evidence, dict) else None
    n = len(units) if isinstance(units, list) else 0
    if n <= 0:
        return ""
    when = days_words(evidence.get("days") or [])
    return f"You asked for this {n} times, on {when}." if when else f"You asked for this {n} times."


#: Release 10: said only of a draft whose final text passed every check
#: (``skills/draft_check``: masked, scanned, no client named) AND holds no
#: client name in any case, no contact detail and no figure of the work it
#: was written from. Never "no names": a person's name in lower case cannot
#: be found in general (the release-10 review).
CHECKED_LINE = "No client names, contact details or figures from your work are in it."


def checked_line(evidence: dict[str, Any]) -> str:
    """:data:`CHECKED_LINE` when the draft's evidence says its text was found
    clean when it was written (``checked`` is True, and nothing else); ""
    otherwise."""
    return CHECKED_LINE if isinstance(evidence, dict) and evidence.get("checked") is True else ""


def tools_line(evidence: dict[str, Any]) -> str:
    """"Each time Iron Jarvis used: read file, write document." The tools
    the ledger shows in EVERY task of the group, by their own names. ""
    when there are none."""
    tools = evidence.get("tools") if isinstance(evidence, dict) else None
    if not isinstance(tools, list) or not tools:
        return ""
    try:
        from ..agents.mission import tool_own_name
    except Exception:  # noqa: BLE001 — wording only
        def tool_own_name(t: str) -> str:  # type: ignore[misc]
            return " ".join(str(t).replace("_", " ").split())
    names = list(dict.fromkeys(tool_own_name(str(t)) for t in tools if str(t or "").strip()))
    return f"Each time Iron Jarvis used: {', '.join(names)}." if names else ""


# --------------------------------------------------------------------------- #
# reading the chats (BLOCKING)
# --------------------------------------------------------------------------- #
def _naive(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo is not None else at


def _epoch_of(at: datetime) -> float:
    return (at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)).timestamp()


def _kind(path: Any) -> str:
    name = str(path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    ext = name.rsplit(".", 1)[-1].lower()
    return ext if ext.isalnum() and len(ext) <= _EXT_MAX else ""


def _line_local(m: Any) -> bool:
    if not isinstance(m, dict):
        return False
    if m.get("localOnly") is True:
        return True
    route = m.get("route")
    # A reply a model on the owner's own PC or network answered counts too:
    # its words stay home even when the chat was not switched Local only.
    if isinstance(route, dict) and (route.get("local_only") is True or route.get("on_this_network") is True):
        return True
    return str(m.get("errorKind") or "") == "local_only"


def _account_of(lines: list[dict], setup_json: str) -> str:
    """The account a task ran on, as the chat recorded it: the newest reply
    that carries a route says it (``route.account.id``; a route with no
    account = the turn ran unpinned, ""). A reply saved before routes were
    kept falls back to the account chosen for the chat (``setup.account``,
    the one the chat lane would pin). Never a guess: "" means unpinned."""
    for m in reversed(lines):
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        route = m.get("route")
        if isinstance(route, dict):
            acct = route.get("account")
            got = acct.get("id") if isinstance(acct, dict) else acct
            return " ".join(str(got or "").split())
    try:
        setup = json.loads(setup_json or "{}")
    except (TypeError, ValueError):
        return ""
    got = setup.get("account") if isinstance(setup, dict) else ""
    return " ".join(str(got or "").split()) if isinstance(got, str) else ""


def _line_low(m: Any) -> bool:
    return isinstance(m, dict) and str(m.get("trust") or "").strip().lower() == "low"


@dataclass
class _Ledger:
    """The chat run rows and chat tool rows of the window, read once."""

    #: thread id -> [(created_at epoch, finished_at epoch, provider, model, run id)], oldest first
    runs: dict[str, list[tuple[float, float, str, str, str]]] = field(default_factory=dict)
    #: run id -> [ToolInvocation-like rows], oldest first
    tools: dict[str, list[Any]] = field(default_factory=dict)
    #: 19-c: a CODING SESSION's (a Chat > Code thread's) tool rows, by its
    #: thread id, oldest first: they run under its own session id
    #: (``harness.sessions.session_id_for``), so its tasks are matched by
    #: time inside that session alone (no other chat's row can be there).
    coding: dict[str, list[Any]] = field(default_factory=dict)


def _coding_ids(engine: Any, thread_ids: list[str]) -> set[str]:
    """19-c: which of these threads are coding sessions (``surface ==
    "build"``). BLOCKING; RAISES."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord as T

    ids = list(dict.fromkeys(str(t) for t in thread_ids if t))
    out: set[str] = set()
    with session_scope(engine) as db:
        for i in range(0, len(ids), _CHUNK):
            out.update(str(t) for t in db.exec(
                select(T.id).where(T.id.in_(ids[i:i + _CHUNK]), T.surface == BUILD_SURFACE)  # type: ignore[attr-defined]
            ))
    return out


def _read_ledger(engine: Any, since: datetime, thread_ids: list[str],
                 coding: "set[str] | None" = None) -> _Ledger:
    """BLOCKING; RAISES when the tables cannot be read. Every chat turn's run
    row (all chats, so a tool row is given to the right turn when two chats
    overlap), bounded; the ``"chat"`` tool rows of the window, bounded.
    19-c: for the CODING SESSIONS among ``thread_ids`` (``coding``; None =
    read which they are), their own run rows (by ``thread_id``, under a
    session id that is not ``"chat"``) and their own tool rows
    (``build:<thread id>``), bounded."""
    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun, ToolInvocation

    wanted = set(thread_ids)
    code = _coding_ids(engine, list(wanted)) if coding is None else (set(coding) & wanted)
    lo = _naive(since)
    with session_scope(engine) as db:
        run_rows = list(db.exec(
            select(AgentRun.id, AgentRun.created_at, AgentRun.finished_at, AgentRun.thread_id,
                   AgentRun.provider, AgentRun.model)
            .where(AgentRun.session_id == CHAT, AgentRun.created_at >= lo - timedelta(seconds=SLACK_S))
            .order_by(AgentRun.created_at.desc()).limit(RUNS_MAX)  # type: ignore[attr-defined]
        ))
        tool_rows = list(db.exec(
            select(ToolInvocation)
            .where(ToolInvocation.session_id == CHAT, ToolInvocation.created_at >= lo)
            .order_by(ToolInvocation.created_at.desc(), literal_column("toolinvocation.rowid").desc())
            .limit(TOOL_ROWS_MAX)
        ))
        for r in tool_rows:
            db.expunge(r)
        code_runs: list[Any] = []
        code_rows: list[Any] = []
        if code:
            from ..harness.sessions import session_id_for

            ids = sorted(code)
            for i in range(0, len(ids), _CHUNK):
                part = ids[i:i + _CHUNK]
                code_runs += list(db.exec(
                    select(AgentRun.id, AgentRun.created_at, AgentRun.finished_at, AgentRun.thread_id,
                           AgentRun.provider, AgentRun.model)
                    .where(AgentRun.thread_id.in_(part),  # type: ignore[union-attr]
                           AgentRun.session_id != CHAT,
                           AgentRun.created_at >= lo - timedelta(seconds=SLACK_S))
                    .order_by(AgentRun.created_at.desc()).limit(RUNS_MAX)  # type: ignore[attr-defined]
                ))
                if len(code_rows) < TOOL_ROWS_MAX:
                    got = list(db.exec(
                        select(ToolInvocation)
                        .where(ToolInvocation.session_id.in_([session_id_for(t) for t in part]),  # type: ignore[attr-defined]
                               ToolInvocation.created_at >= lo - timedelta(seconds=SLACK_S))
                        .order_by(ToolInvocation.created_at.desc(),
                                  literal_column("toolinvocation.rowid").desc())
                        .limit(TOOL_ROWS_MAX - len(code_rows))
                    ))
                    for r in got:
                        db.expunge(r)
                    code_rows += got
    tool_rows.reverse()
    turns = sorted(
        ((rid, created, finished) for rid, created, finished, *_ in run_rows
         if created is not None and finished is not None),
        key=lambda t: t[1],
    )
    starts = [created - timedelta(seconds=SLACK_S) for _, created, _ in turns]
    ends = [finished + timedelta(seconds=SLACK_S) for _, _, finished in turns]
    ids = [rid for rid, _, _ in turns]
    led = _Ledger()
    for rid, created, finished, thread, provider, model in run_rows:
        if created is None or str(thread or "") not in wanted:
            continue
        led.runs.setdefault(str(thread), []).append((
            _epoch_of(created), _epoch_of(finished) if finished is not None else math.inf,
            str(provider or ""), str(model or ""), str(rid),
        ))
    for rows in led.runs.values():
        rows.sort(key=lambda t: t[0])
    for row in tool_rows:
        if getattr(row, "rehearsed", False) or row.created_at is None:
            continue  # a rehearsal's row did nothing
        k = bisect_right(starts, row.created_at) - 1
        for i in range(k, max(-1, k - 16), -1):  # the latest-starting turn that holds it
            if ends[i] >= row.created_at:
                led.tools.setdefault(ids[i], []).append(row)
                break
    if code:
        # 19-c: a coding session's turns and tool rows are its own.
        from ..harness.sessions import thread_of

        for rid, created, finished, thread, provider, model in code_runs:
            if created is None or str(thread or "") not in code:
                continue
            led.runs.setdefault(str(thread), []).append((
                _epoch_of(created), _epoch_of(finished) if finished is not None else math.inf,
                str(provider or ""), str(model or ""), str(rid),
            ))
        for rows in led.runs.values():
            rows.sort(key=lambda t: t[0])
        for row in sorted((r for r in code_rows if r.created_at is not None), key=lambda r: r.created_at):
            if getattr(row, "rehearsed", False):
                continue
            led.coding.setdefault(thread_of(str(row.session_id or "")), []).append(row)
        for tid in code:
            led.coding.setdefault(tid, [])
    return led


def _tools_of(rows: list[Any]) -> tuple[tuple[str, ...], set[str], set[str], list[str]]:
    """(tools in order of first use, kinds read, kinds written, paths) of a
    task's ledger rows. Only calls that ran and were not refused count."""
    from ..detections.ledger import to_events

    tools: list[str] = []
    kinds_in: set[str] = set()
    kinds_out: set[str] = set()
    paths: list[str] = []
    for row in rows:
        if not bool(getattr(row, "ok", False)):
            continue
        name = str(getattr(row, "tool", "") or "")
        if name and name not in tools:
            tools.append(name)
        try:
            events = to_events(row)
        except Exception:  # noqa: BLE001 — a row that cannot be read adds no kind
            continue
        for ev in events:
            path = ev.get("path")
            kind = _kind(path)
            if not kind:
                continue
            if ev.get("action") == "file.read":
                kinds_in.add(kind)
            elif ev.get("action") == "file.write":
                kinds_out.add(kind)
            else:
                continue
            paths.append(str(path))
    return tuple(tools), kinds_in, kinds_out, paths


def _timed(messages: list, fallback: "float | None") -> tuple[list[float], list[dict]]:
    """``(times, lines)`` of a chat, ONE pass, by the same ``at`` reading
    ``split_conversation`` uses (a line with no ``at`` is where the last one
    was; a line with no time at all is left out). Times never go back."""
    from ..eval.autonomy import _epoch

    times: list[float] = []
    lines: list[dict] = []
    last = fallback
    for raw in messages or []:
        if not isinstance(raw, dict):
            continue
        at = _epoch(raw.get("at"))
        if at is None:
            at = last
        else:
            last = at
        if at is None:
            continue
        times.append(max(at, times[-1]) if times else at)
        lines.append(raw)
    return times, lines


def _task_lines(timed: tuple[list[float], list[dict]], start: float, end: float) -> list[dict]:
    """The lines that belong to the task [start, end) (bisect, no scan)."""
    from bisect import bisect_left

    times, lines = timed
    return lines[bisect_left(times, start):bisect_left(times, end)]


def _segments(task: Any, timed: tuple[list[float], list[dict]]) -> list[tuple[float, float, bool]]:
    """``(start, end, ended well)`` of each piece of one task. The chat's
    task splitter reads the SAME request sent again as a retry, so a chat
    reopened every Monday with the same line is one task spanning weeks.
    Here a re-send on a DIFFERENT local day, after the reply before it ended
    well, starts a new piece of work. Pure."""
    from bisect import bisect_left

    from ..eval.autonomy import normalize_request, reply_succeeded

    times, lines = timed
    lo, hi = bisect_left(times, task.start), bisect_left(times, task.end)
    want = normalize_request(task.request)
    cuts: list[int] = [lo]
    last_reply: Any = None
    for k in range(lo, hi):
        m = lines[k]
        role = m.get("role")
        if role == "assistant":
            last_reply = m
            continue
        if role != "user" or k == lo or m.get("steer") or m.get("continuation"):
            continue
        if (want and normalize_request(m.get("content")) == want and reply_succeeded(last_reply)
                and day_of(times[k]) != day_of(times[cuts[-1]])):
            cuts.append(k)
            last_reply = None
    out: list[tuple[float, float, bool]] = []
    for n, k in enumerate(cuts):
        stop = cuts[n + 1] if n + 1 < len(cuts) else hi
        replies = [lines[i] for i in range(k, stop) if lines[i].get("role") == "assistant"]
        start = times[k] if k < len(times) else task.start
        end = times[stop] if n + 1 < len(cuts) else task.end
        ok = reply_succeeded(replies[-1]) if replies else False
        out.append((float(start if n else task.start), float(end), ok if n + 1 < len(cuts) else bool(task.success)))
    return out


def chat_units(messages: list, *, ref: str, fallback_at: "float | None", since: float,
               setup_json: str = "", remote: bool = False, ledger: "_Ledger | None" = None,
               owner: str = "") -> list[tuple[Unit, list[str], list[dict]]]:
    """``(unit, file paths, the task's lines)`` for every task of one chat
    that ended well and began at or after ``since``. BLOCKING only through
    the already-read ``ledger`` (pure otherwise)."""
    from ..eval.autonomy import split_conversation
    from ..providers.egress import setup_local_only_or_unread

    # H-17: a saved setup that cannot be parsed is Local only (fail closed):
    # its words never go to a cloud model in a draft.
    chat_local = bool(setup_local_only_or_unread(setup_json))
    out: list[tuple[Unit, list[str], list[dict]]] = []
    timed: "tuple[list[float], list[dict]] | None" = None
    for task in split_conversation(messages, surface="chat", key=ref, fallback_at=fallback_at):
        if not task.whole or not task.request.strip() or task.end < since:
            continue
        if timed is None:
            timed = _timed(messages, fallback_at)
        for start, end, ok in _segments(task, timed):
            if ok and start >= since:
                out.append(_unit_of(task.request, start, end, timed, ref=ref, setup_json=setup_json,
                                    chat_local=chat_local, remote=remote, ledger=ledger, owner=owner))
    return out


def _unit_of(request: str, start: float, end: float, timed: tuple[list[float], list[dict]], *, ref: str,
             setup_json: str, chat_local: bool, remote: bool, ledger: "_Ledger | None",
             owner: str) -> tuple[Unit, list[str], list[dict]]:
    """One piece of work [start, end) of a chat as a unit (its ledger rows
    by the chat's run rows in the window)."""
    lines = _task_lines(timed, start, end)
    runs = _runs_in(ledger, ref, start, end)
    rows = rows_of(ledger, ref, start, end)
    tools, kinds_in, kinds_out, paths = _tools_of(rows)
    for line in lines:
        if line.get("role") == "user" and not line.get("steer"):
            for name in line.get("attachmentNames") or []:
                kind = _kind(name)
                if kind:
                    kinds_in.add(kind)
            break  # the request line only
    newest = runs[-1] if runs else None
    return (Unit(
        source=CHAT, ref=ref, start=float(start), end=float(end),
        words=" ".join(request.split()), tools=tools,
        kinds_in=frozenset(kinds_in), kinds_out=frozenset(kinds_out),
        provider=newest[2] if newest else "", model=newest[3] if newest else "",
        account=_account_of(lines, setup_json),
        local_only=chat_local or any(_line_local(m) for m in lines),
        low_trust=any(_line_low(m) for m in lines), remote=remote, owner=owner,
    ), paths, lines)


def _runs_in(ledger: "_Ledger | None", ref: str, start: float, end: float) -> list[tuple[float, float, str, str, str]]:
    """The chat ``ref``'s turns that began inside the piece of work [start, end)."""
    return [r for r in (ledger.runs.get(ref, []) if ledger is not None else [])
            if start - SLACK_S <= r[0] < end - SLACK_S]


def rows_of(ledger: "_Ledger | None", ref: str, start: float, end: float) -> list[Any]:
    """The ledger rows of one piece of work [start, end) of the chat ``ref``:
    the tool rows of its turns, oldest first (a rehearsal's rows are never
    here, :func:`_read_ledger`). The intelligence plan, release 11 reads the
    same rows a unit was made from, to see whether the steps were the same.
    Pure on the already-read ``ledger``."""
    rows: list[Any] = []
    if ledger is not None and ref in ledger.coding:
        # 19-c: a coding session's own rows inside the piece of work.
        return [r for r in ledger.coding[ref] if start - SLACK_S <= _epoch_of(r.created_at) < end]
    for r in _runs_in(ledger, ref, start, end):
        rows += ledger.tools.get(r[4], []) if ledger is not None else []
    return rows


def _owner_key(cmap: Any, folder: str, words: str, paths: list[str]) -> str:
    from ..workmap.clients.wall import owners_of

    got = owners_of(cmap, folder=folder, title=words, files=paths, waiting=True)
    if got is None:
        return UNKNOWN_OWNER
    return ",".join(sorted(got))


def units(engine: Any, since: datetime, *, cmap: Any = None,
          thread_ids: "list[str] | None" = None) -> list[Unit]:
    """The owner's chat tasks since ``since`` as units (module docstring).
    BLOCKING; RAISES when the chats or the ledger cannot be read. ``cmap``
    the client map (``workmap/clients/store.load_map``); None = no client
    is known (tests of the rule alone). ``thread_ids``: only these chats
    (the skill tryouts plan, D1: one chat the owner taught)."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import BUILD_SURFACE, ChatThreadRecord as T

    lo = _naive(since)
    with session_scope(engine) as db:
        # 19-c: coding sessions (Chat > Code threads, ``surface == "build"``)
        # are units too, read the same way, their tools from their own rows.
        query = select(T.id, T.messages_json, T.setup_json, T.owner, T.created_at, T.surface).where(
            T.updated_at >= lo)
        if thread_ids is not None:
            query = query.where(T.id.in_(list(thread_ids)))  # type: ignore[attr-defined]
        rows = list(db.exec(
            query.order_by(T.updated_at.desc()).limit(THREADS_MAX)  # type: ignore[attr-defined]
        ))
    ids = [str(r[0]) for r in rows]
    ledger = _read_ledger(engine, since, ids,
                          coding={str(r[0]) for r in rows if str(r[5] or "") == BUILD_SURFACE})
    folders: dict[str, str] = {}
    if cmap is not None:
        from ..workmap.clients.wall import thread_owners

        got = thread_owners(engine, cmap, ids)
        if got is None:
            raise RuntimeError("the chats' folders could not be read")
        folders = got
    floor = _epoch_of(since)
    out: list[Unit] = []
    for tid, messages_json, setup_json, owner, created, _surface in rows:
        try:
            messages = json.loads(messages_json or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(messages, list):
            continue
        remote = str(owner or "user") == "daemon"
        fallback = _epoch_of(created) if isinstance(created, datetime) else None
        for unit, paths, _lines in chat_units(
            messages, ref=str(tid), fallback_at=fallback, since=floor, setup_json=setup_json or "",
            remote=remote, ledger=ledger,
        ):
            if cmap is not None:
                unit = _with_owner(unit, _owner_key(cmap, folders.get(str(tid), ""), unit.words, paths))
            out.append(unit)
    return out


def _with_owner(u: Unit, owner: str) -> Unit:
    from dataclasses import replace

    return replace(u, owner=owner)


# --------------------------------------------------------------------------- #
# agent runs (the intelligence plan, release 10; BLOCKING)
# --------------------------------------------------------------------------- #
RUN = "run"
#: Agent runs read at most (the newest started in the window).
RUN_SESSIONS_MAX = 2000
#: The run lane's own bar for work worth a skill (``skills/learning``):
#: this many calls that ran, of at least two different tools.
RUN_MIN_CALLS = 3
RUN_MIN_TOOLS = 2
#: Ids per ``IN (...)`` read.
_CHUNK = 400


def asked_for(origin: Any) -> bool:
    """Was a run of ``origin`` one the OWNER asked for as a task of its own?
    Untagged (the Sessions page, Spotlight, a custom agent's Run, ``ij run``,
    a rerun of one of those), ``user…``, ``project…`` (a project's task) and
    ``assignment…`` (a queued task) MAY be: only when the owner queued it
    (:func:`_owner_queued`); never a self-development run, tagged or not
    (``_run_ok``). NOT counted: ``chat…`` (a chat handed its task over: that task is
    already counted as the chat's own, once), ``job…`` (a mission's
    coordinator and helpers: the owner asked for the mission, not this
    run), and every unattended door (a schedule, a workflow, a rule, a
    watcher, a goal, the phone, another computer, autonomy, self-development:
    nobody asked for that run just then). Pure."""
    text = str(origin or "").strip().lower()
    return not text or text.startswith(("user", "project", "assignment"))


#: Who queued a task (``AssignmentRecord.source``) when it was the OWNER:
#: the assignments route ("user") or a project's page ("project"). Never an
#: agent's ``assign_work`` ("agent:<session>"), "api", or anything unknown.
OWNER_QUEUED = frozenset({"user", "project"})
_ASSIGNMENT = "assignment:"
#: How many retries back a queued task is followed to the one first queued.
_RETRY_HOPS = 10


def _owner_queued(engine: Any, sessions: list[Any]) -> set[str]:
    """The ids of the runs among ``sessions`` started from a queued task
    (origin ``assignment:<id>``) that the OWNER queued (:data:`OWNER_QUEUED`;
    a retry is judged by the task it retries). A task with no record of who
    queued it is not the owner's. BLOCKING; RAISES when unreadable."""
    from sqlmodel import select

    from ..assignments.models import AssignmentRecord
    from ..core.db import session_scope

    asked = {str(x.id): str(x.origin or "")[len(_ASSIGNMENT):] for x in sessions
             if str(getattr(x, "origin", "") or "").startswith(_ASSIGNMENT)}
    if not asked:
        return set()
    source: dict[str, str] = {}
    want = set(asked.values())
    with session_scope(engine) as db:
        for _ in range(_RETRY_HOPS + 1):
            want -= set(source)
            if not want:
                break
            ids = sorted(want)
            for i in range(0, len(ids), _CHUNK):
                for aid, src in db.exec(
                    select(AssignmentRecord.id, AssignmentRecord.source)
                    .where(AssignmentRecord.id.in_(ids[i:i + _CHUNK]))  # type: ignore[attr-defined]
                ):
                    source[str(aid)] = str(src or "")
            want = {src[len("retry:"):] for src in source.values() if src.startswith("retry:")}

    def _first(aid: str) -> str:
        for _ in range(_RETRY_HOPS + 1):
            src = source.get(aid, "")
            if not src.startswith("retry:"):
                return src
            aid = src[len("retry:"):]
        return ""

    return {sid for sid, aid in asked.items() if _first(aid) in OWNER_QUEUED}


def _owners_runs(engine: Any, sessions: list[Any]) -> list[Any]:
    """``sessions`` less the queued tasks the owner did not queue.
    BLOCKING; RAISES."""
    mine = _owner_queued(engine, sessions)
    return [x for x in sessions
            if not str(getattr(x, "origin", "") or "").startswith(_ASSIGNMENT) or str(x.id) in mine]


def _run_ok(sess: Any) -> bool:
    from ..core.models import AgentType

    if getattr(sess, "agent_type", None) in (AgentType.MAINTAINER, AgentType.MAINTAINER.value):
        return False  # self-development, tagged or not: about the app, not the owner's work
    status = getattr(getattr(sess, "status", None), "value", str(getattr(sess, "status", "") or ""))
    if status != "completed" or not str(getattr(sess, "task", "") or "").strip():
        return False
    # The honest verdict (v1.227.0): a run that left failures or waited on
    # the owner did not end well. An older row has none.
    return str(getattr(sess, "outcome", None) or "completed") == "completed"


def _run_unit(sess: Any, rows: list[Any], cmap: Any = None) -> "tuple[Unit, list[str]] | None":
    """One finished run as a unit, or None when its work is under the run
    lane's bar. ``rows``: its own tool rows, oldest first."""
    from ..agents.orchestrator import session_local_only
    from ..core.trust import TRUST_LOW, normalize_trust
    from ..scheduling.knobs import session_options

    ran = [r for r in rows if bool(getattr(r, "ok", False)) and not getattr(r, "rehearsed", False)]
    tools, kinds_in, kinds_out, paths = _tools_of(ran)
    if len(ran) < RUN_MIN_CALLS or len(tools) < RUN_MIN_TOOLS:
        return None
    created = getattr(sess, "created_at", None)
    if not isinstance(created, datetime):
        return None
    try:
        account = " ".join(str(session_options(sess).get("account") or "").split())
    except Exception:  # noqa: BLE001
        account = ""
    words = " ".join(str(sess.task or "").split())
    owner = ""
    if cmap is not None:
        owner = _owner_key(cmap, str(getattr(sess, "workspace_path", "") or ""), words, paths)
    start = _epoch_of(created)
    return Unit(
        source=RUN, ref=str(sess.id), start=start, words=words, tools=tools,
        kinds_in=frozenset(kinds_in), kinds_out=frozenset(kinds_out),
        provider=str(getattr(sess, "provider", "") or ""), model=str(getattr(sess, "model", "") or ""),
        account=account, local_only=bool(session_local_only(sess)),
        low_trust=normalize_trust(getattr(sess, "trust", "")) == TRUST_LOW, owner=owner,
    ), paths


def _runs_read(engine: Any, sessions: list[Any]) -> tuple[set[str], dict[str, list[Any]]]:
    """``(children, tool rows by run)`` of these runs: a run that was handed
    its task by another (``AgentRun.parent_id``) is a child; its parent's
    task is the one that was asked for. BLOCKING; RAISES."""
    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import AgentRun, ToolInvocation

    ids = [str(s.id) for s in sessions]
    children: set[str] = set()
    tools: dict[str, list[Any]] = {}
    read = 0
    with session_scope(engine) as db:
        for i in range(0, len(ids), _CHUNK):
            part = ids[i:i + _CHUNK]
            children.update(str(s) for s in db.exec(
                select(AgentRun.session_id).where(
                    AgentRun.session_id.in_(part), AgentRun.parent_id.is_not(None),  # type: ignore[attr-defined,union-attr]
                )
            ))
            if read >= TOOL_ROWS_MAX:
                continue
            got = list(db.exec(
                select(ToolInvocation).where(ToolInvocation.session_id.in_(part))  # type: ignore[attr-defined]
                .order_by(ToolInvocation.created_at.asc(), literal_column("toolinvocation.rowid").asc())
                .limit(TOOL_ROWS_MAX - read)
            ))
            for row in got:
                db.expunge(row)
                tools.setdefault(str(row.session_id), []).append(row)
            read += len(got)
    return children, tools


def run_units(engine: Any, since: datetime, *, cmap: Any = None) -> list[Unit]:
    """The runs the OWNER asked for (:func:`asked_for`) since ``since`` that
    ended well (completed, no failures, nobody waited on) and did the run
    lane's bar of work, as units; a child run (handed its task by another
    run) is left out. BLOCKING, bounded (:data:`RUN_SESSIONS_MAX` runs,
    :data:`TOOL_ROWS_MAX` tool rows); RAISES when the records cannot be read."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import Session

    lo = _naive(since)
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(Session).where(Session.created_at >= lo)
            .order_by(Session.created_at.desc()).limit(RUN_SESSIONS_MAX)  # type: ignore[attr-defined]
        ))
        for row in rows:
            db.expunge(row)
    picked = [s for s in rows if asked_for(getattr(s, "origin", None)) and _run_ok(s)]
    if not picked:
        return []
    picked = _owners_runs(engine, picked)
    children, tools = _runs_read(engine, picked)
    out: list[Unit] = []
    for sess in picked:
        if str(sess.id) in children:
            continue
        got = _run_unit(sess, tools.get(str(sess.id), []), cmap)
        if got is not None:
            out.append(got[0])
    return out


def reread_runs(engine: Any, evidence: dict[str, Any]) -> "list[tuple[Unit, list[Any]]] | None":
    """Each run the evidence names, read AGAIN: ``(unit, its tool rows)``; a
    run that is gone, no longer ended well or is now under the bar is left
    out. None when the records cannot be read. BLOCKING; never raises."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import Session

        wanted = [str(u.get("run") or "") for u in (evidence.get("units") or [])
                  if isinstance(u, dict) and u.get("run")]
        if not wanted:
            return []
        with session_scope(engine) as db:
            rows = {str(s.id): s for s in db.exec(select(Session).where(Session.id.in_(wanted)))}  # type: ignore[attr-defined]
            for s in rows.values():
                db.expunge(s)
        live = _owners_runs(engine, [rows[i] for i in wanted
                                     if i in rows and _run_ok(rows[i]) and asked_for(rows[i].origin)])
        children, tools = _runs_read(engine, live)
        out: list[tuple[Unit, list[Any]]] = []
        for sess in live:
            if str(sess.id) in children:
                continue
            got = _run_unit(sess, tools.get(str(sess.id), []))
            if got is not None:
                out.append((got[0], tools.get(str(sess.id), [])))
        return out
    except Exception:  # noqa: BLE001 — unreadable: the caller holds the draft
        log.debug("repeats: the runs of a draft could not be read again", exc_info=True)
        return None


def reread(engine: Any, evidence: dict[str, Any]) -> "list[tuple[Unit, list[dict]]] | None":
    """Each task the evidence names, read AGAIN from its chat and the ledger:
    ``(unit, its lines)``; a task whose chat is gone or no longer holds it is
    left out. None when the chats cannot be read. BLOCKING; never raises."""
    got = reread_with_rows(engine, evidence)
    return None if got is None else [(u, lines) for u, lines, _rows in got]


def reread_with_rows(engine: Any, evidence: dict[str, Any]) -> "list[tuple[Unit, list[dict], list[Any]]] | None":
    """:func:`reread`, each task with its own ledger rows too
    (:func:`rows_of`): the intelligence plan, release 11 reads the steps.
    BLOCKING; never raises."""
    try:
        wanted = [u for u in (evidence.get("units") or []) if isinstance(u, dict)]
        tids = list(dict.fromkeys(str(u.get("thread") or "") for u in wanted if u.get("thread")))
        if not tids:
            return []
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord as T

        with session_scope(engine) as db:
            rows = {str(r[0]): r for r in db.exec(
                select(T.id, T.messages_json, T.setup_json, T.owner, T.created_at)
                .where(T.id.in_(tids))  # type: ignore[attr-defined]
            )}
        starts = [float(u.get("start") or 0.0) for u in wanted]
        oldest = min(starts) if starts else 0.0
        ledger = _read_ledger(engine, datetime.fromtimestamp(oldest, timezone.utc) - timedelta(seconds=60),
                              tids)
        out: list[tuple[Unit, list[dict], list[Any]]] = []
        for want in wanted:
            row = rows.get(str(want.get("thread") or ""))
            if row is None:
                continue
            tid, messages_json, setup_json, owner, created = row
            try:
                messages = json.loads(messages_json or "[]")
            except (TypeError, ValueError):
                continue
            fallback = _epoch_of(created) if isinstance(created, datetime) else None
            start = float(want.get("start") or 0.0)
            for unit, _paths, lines in chat_units(
                messages if isinstance(messages, list) else [], ref=str(tid), fallback_at=fallback,
                since=start, setup_json=setup_json or "", remote=str(owner or "user") == "daemon",
                ledger=ledger,
            ):
                if unit.start == start:
                    out.append((unit, lines, rows_of(ledger, str(tid), unit.start, unit.end)))
                    break
        return out
    except Exception:  # noqa: BLE001 — unreadable: the caller holds the draft
        log.debug("repeats: the chats of a draft could not be read again", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# 19-c: the work record's pieces (BLOCKING)
# --------------------------------------------------------------------------- #
def _tool_chat(engine: Any, rows: list[dict[str, Any]]) -> dict[str, str]:
    """``{row id: "<tool>:<chat id>"}`` for the pieces whose coding tool's own
    chat can be read again (``skills/teach.outside``): a chat in Claude Code
    or Codex (``outside`` rows), and a Build › Code session in one of them
    whose tool has answered. A session in another tool (Pi, OpenCode: kept
    home, no reader) is left out. BLOCKING; RAISES."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..skills.teach import TOOLS
    from ..workmap.models import KIND_OUTSIDE, KIND_TOOL_CODE
    from ..workmap.outside import split_ref

    out: dict[str, str] = {}
    hosted = [r for r in rows if r["kind"] == KIND_TOOL_CODE]
    for r in rows:
        if r["kind"] == KIND_OUTSIDE:
            tool, cid = split_ref(str(r.get("ref") or ""))
            if tool in TOOLS and cid:
                out[str(r["id"])] = f"{tool}:{cid}"
    if hosted:
        from ..hosted.models import HostedSessionRecord as H

        by_ref = {str(r["ref"]): str(r["id"]) for r in hosted}
        ids = list(by_ref)
        with session_scope(engine) as db:
            for i in range(0, len(ids), _CHUNK):
                for sid, harness, tool_sid in db.exec(
                    select(H.id, H.harness, H.harness_session_id).where(H.id.in_(ids[i:i + _CHUNK]))  # type: ignore[attr-defined]
                ):
                    tool, cid = str(harness or ""), str(tool_sid or "").strip()
                    if tool in TOOLS and cid:
                        out[by_ref[str(sid)]] = f"{tool}:{cid}"
    return out


def _work_unit(r: dict[str, Any], chat: str, cmap: Any) -> "Unit | None":
    """One piece of the work record as a unit: the piece's title as its
    request words, the kinds of files it made or changed, the coding tool's
    own subscription as its model (the draft is written on it, as a taught
    chat's is), Local only or kept home as the piece is now, and its owner
    from the wall (``wall.owners_of`` on its folder, title and files). Pure
    on the already-read row."""
    from ..skills.teach import TOOLS

    started = r.get("started") or r.get("updated")
    updated = r.get("updated") or started
    if not isinstance(started, datetime) or not isinstance(updated, datetime):
        return None
    if str(r.get("outcome") or "") in ("failed", "cancelled"):
        return None
    paths = [str(f.get("path") or "") for f in r.get("files") or [] if isinstance(f, dict)]
    kinds_out = frozenset(k for k in (_kind(x) for x in paths) if k)
    tool = chat.partition(":")[0]
    owner = _owner_key(cmap, str(r.get("folder") or ""), str(r.get("title") or ""), paths) if cmap is not None else ""
    return Unit(
        source=WORK, ref=str(r["id"]), start=_epoch_of(started), end=max(_epoch_of(updated), _epoch_of(started)),
        words=" ".join(str(r.get("title") or "").split()), tools=(), kinds_in=frozenset(), kinds_out=kinds_out,
        provider=TOOLS[tool][1] if tool in TOOLS else "", model="", account="",
        local_only=bool(r.get("local_only")) or bool(r.get("keep_home")), owner=owner, chat=chat,
    )


#: 19-c: the coding tools' chats one :func:`work_units` call reads at most
#: (only pieces whose words alone already repeat three times on three days).
WORK_READS_MAX = 60


def _with_chat(u: Unit, events: list[dict[str, Any]]) -> Unit:
    """A piece of the work record with what its tool's own chat shows: the
    tools in order, the kinds of files read and written (extensions only),
    and LOW trust when it read web pages or other outside text
    (``skills/teach.read_outside``: what a page says is never a skill).
    Pure on the already-read events."""
    from dataclasses import replace

    from ..skills import teach as TT

    read, wrote = TT.paths(events)
    return replace(
        u, tools=tuple(TT.tools_of(events)),
        kinds_in=frozenset(k for k in (_kind(x) for x in read) if k),
        kinds_out=frozenset(k for k in (_kind(x) for x in wrote) if k) | u.kinds_out,
        low_trust=bool(TT.read_outside(events)),
    )


def _words_repeat(pool: list[Unit], *, tz: "tzinfo | None" = None) -> list[Unit]:
    """The units whose WORDS alone already match at least
    :data:`MIN_UNITS` units of the same owner on :data:`MIN_DAYS` days within
    :data:`WINDOW_DAYS` days (itself counted), newest first: the only ones
    worth opening a chat file for. Pure."""
    from ..templates import SAME_TASK, similarity, task_tokens

    us = sorted((u for u in pool if eligible(u)), key=lambda u: (-u.start, u.ref))
    words = [task_tokens(u.words) for u in us]
    keep: list[Unit] = []
    for i, u in enumerate(us):
        mates = [v for j, v in enumerate(us) if v.owner == u.owner and abs(v.start - u.start) <= WINDOW_DAYS * 86400
                 and (i == j or similarity(words[i], words[j]) >= SAME_TASK)]
        if qualifies(mates, tz=tz):
            keep.append(u)
    return keep


def work_units(platform: Any, since: datetime, *, cmap: Any = None) -> list[Unit]:
    """19-c ("Coding sessions and the work record's folders join the
    units"): the pieces of the WORK RECORD worked on since ``since`` that the
    other readers here do not already count, read through the record's ONE
    reader (``workmap/lookup.repeat_rows``): Build › Code sessions in a real
    coding tool and the owner's chats in another coding tool, each with a
    folder. A piece whose tool's own chat cannot be read again is left out
    (no draft could be written from it). Only the pieces whose words alone
    already repeat (:func:`_words_repeat`) have their chat opened, at most
    :data:`WORK_READS_MAX`, for its tools, its kinds of files and whether it
    read outside text (:func:`_with_chat`: LOW trust, never grouped). Then
    grouped only with each other (``groups``: one source per group) by the
    same rule as every unit. BLOCKING, bounded (``lookup.REPEAT_ROWS_MAX``
    rows, :data:`WORK_READS_MAX` chats); RAISES when the record cannot be
    read."""
    from ..skills import teach as TT
    from ..workmap import lookup

    rows = lookup.repeat_rows(platform, since)
    chats = _tool_chat(platform.engine, rows)
    base: list[Unit] = []
    for r in rows:
        chat = chats.get(str(r["id"]))
        if not chat:
            continue
        u = _work_unit(r, chat, cmap)
        if u is not None:
            base.append(u)
    out: list[Unit] = []
    for u in _words_repeat(base)[:WORK_READS_MAX]:
        tool, _, cid = u.chat.partition(":")
        try:
            summary, events = TT.outside(tool, cid)
        except TT.TeachRefused:
            continue  # gone, or cannot be read: not counted
        if summary.get("truncated"):
            continue  # read in part: never counted on a guess
        out.append(_with_chat(u, events))
    return out


def reread_work(engine: Any, evidence: dict[str, Any]
                ) -> "list[tuple[Unit, dict[str, Any], list[dict[str, Any]]]] | None":
    """19-c: each piece of the work record the evidence names, read AGAIN:
    ``(unit, the tool chat's summary, its events)`` (``skills/teach.outside``,
    only read); a piece gone from the record, archived, or whose chat is gone
    or read in part is left out. None when the record or the client map
    cannot be read. BLOCKING; never raises."""
    try:
        from types import SimpleNamespace

        from ..skills import teach as TT
        from ..workmap import lookup
        from ..workmap.clients import store as client_store

        wanted = [str(u.get("work") or "") for u in (evidence.get("units") or [])
                  if isinstance(u, dict) and u.get("work")]
        if not wanted:
            return []
        cmap = client_store.load_wall_map(engine)
        rows = {str(r["id"]): r for r in lookup.repeat_rows(SimpleNamespace(engine=engine, config=None),
                                                             datetime.now(timezone.utc), ids=wanted)}
        chats = _tool_chat(engine, list(rows.values()))
        out: list[tuple[Unit, dict[str, Any], list[dict[str, Any]]]] = []
        for wid in wanted:
            r, chat = rows.get(wid), chats.get(wid)
            if r is None or not chat:
                continue
            unit = _work_unit(r, chat, cmap)
            if unit is None:
                continue
            tool, _, cid = chat.partition(":")
            try:
                summary, events = TT.outside(tool, cid)
            except TT.TeachRefused:
                continue
            if summary.get("truncated"):
                continue
            out.append((_with_chat(unit, events), summary, events))
        return out
    except Exception:  # noqa: BLE001 — unreadable: the caller holds the draft
        log.debug("repeats: the work record's pieces of a draft could not be read again", exc_info=True)
        return None


def owner_now(engine: Any, evidence: dict[str, Any]) -> "str | None":
    """19-c: whose work every task the evidence names is, read AGAIN from the
    record now (each chat's or run's folder, its words and the files its
    ledger rows touched, ``wall.owners_of`` with waiting names): "" (no
    client's), "client:<id>" (one confirmed client), another owner key, or
    None when the tasks disagree, a task is gone, or anything cannot be read.
    BLOCKING; never raises."""
    try:
        from ..workmap.clients import store as client_store
        from ..workmap.clients.wall import session_owners, thread_owners

        cmap = client_store.load_wall_map(engine)
        wanted = [u for u in (evidence.get("units") or []) if isinstance(u, dict)]
        if not wanted:
            return None
        keys: set[str] = set()
        if any(u.get("work") for u in wanted):
            got_w = reread_work(engine, evidence)
            if got_w is None or len(got_w) != len(wanted):
                return None
            for unit, _summary, _events in got_w:
                keys.add(unit.owner)
        elif any(u.get("run") for u in wanted):
            got = reread_runs(engine, evidence)
            if got is None or len(got) != len(wanted):
                return None
            folders = session_owners(engine, cmap, [u.ref for u, _r in got])
            if folders is None:
                return None
            for unit, rows in got:
                paths = _tools_of([r for r in rows if bool(getattr(r, "ok", False))])[3]
                keys.add(_owner_key(cmap, folders.get(unit.ref, ""), unit.words, paths))
        else:
            got2 = reread_with_rows(engine, evidence)
            if got2 is None or len(got2) != len(wanted):
                return None
            folders = thread_owners(engine, cmap, [u.ref for u, _l, _r in got2])
            if folders is None:
                return None
            for unit, _lines, rows in got2:
                keys.add(_owner_key(cmap, folders.get(unit.ref, ""), unit.words, _tools_of(rows)[3]))
        if len(keys) != 1 or UNKNOWN_OWNER in keys:
            return None
        return next(iter(keys))
    except Exception:  # noqa: BLE001 — unsure
        log.debug("repeats: whose work a repeat was could not be read again", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# detect: groups become candidates (BLOCKING; no model)
# --------------------------------------------------------------------------- #
@dataclass
class _Known:
    """What :func:`detect` checks each repeat against, read ONCE per call:
    the saved templates' and schedules' words, the tasks earlier chat
    candidates hold, and the words of the chat drafts the owner rejected
    (read off their candidates: a draft keeps none)."""

    saved: list[frozenset] = field(default_factory=list)
    held: set[tuple[str, float]] = field(default_factory=set)
    rejected: list[frozenset] = field(default_factory=list)


def _known(engine: Any) -> _Known:
    """BLOCKING; RAISES when a table cannot be read."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import SavedPromptRecord
    from ..scheduling.models import ScheduledTaskRecord
    from ..skills.learning_models import SOURCE_CHAT, SkillCandidateRecord as C, SkillProposalRecord as P
    from ..templates import task_tokens

    from .repeat_line import declined_words

    with session_scope(engine) as db:
        saved = [str(t or "") for t in db.exec(select(SavedPromptRecord.task))]
        payloads = [str(p or "") for p in db.exec(select(ScheduledTaskRecord.payload_json))]
        # Release 10: every repeat candidate (chats or runs: it carries its
        # evidence), and every rejected draft.
        cands = list(db.exec(select(C.signature, C.evidence_json).where(
            C.evidence_json.is_not(None), C.evidence_json != "",  # type: ignore[union-attr]
        )))
        rejected = [(str(sig or ""), str(src or "")) for sig, src in db.exec(
            select(P.signature, P.source).where(P.status == "rejected")
        )]
    rejected_sigs = {sig for sig, _src in rejected}
    out = _Known(saved=[task_tokens(t) for t in saved])
    # 19-c: "Not for this" under a reply is final for that kind of task, like
    # a rejected draft.
    out.rejected += [task_tokens(w) for w in declined_words(engine)]
    # A run's draft the owner rejected before release 10 keeps the task's
    # words in its own signature (``create::<the task>``).
    for sig, src in rejected:
        if src != SOURCE_CHAT and sig.startswith("create::"):
            out.rejected.append(task_tokens(sig[len("create::"):]))
    for raw in payloads:
        try:
            payload = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        task = payload.get("task") if isinstance(payload, dict) else None
        if isinstance(task, str):
            out.saved.append(task_tokens(task))
    for sig, text in cands:
        rejected = str(sig or "") in rejected_sigs
        for u in load_evidence(text).get("units") or []:
            if not isinstance(u, dict):
                continue
            out.held.add((_ref_of(u), float(u.get("start") or 0.0)))
            if rejected and u.get("words"):
                out.rejected.append(task_tokens(str(u["words"])))
    return out


def _ref_of(u: dict[str, Any]) -> str:
    """A unit's chat id, run id or (19-c) work record row id, as its
    evidence keeps it."""
    return str(u.get("thread") or u.get("run") or u.get("work") or "")


def _covered_by_saved(known: _Known, words: str) -> bool:
    """A saved template or a schedule already says this."""
    from ..templates import ALREADY_SAVED, similarity, task_tokens

    mine = task_tokens(words)
    return any(similarity(mine, t) >= ALREADY_SAVED for t in known.saved)


def _held_before(known: _Known, group: Group) -> bool:
    """Does an earlier chat candidate already hold one of these tasks, or
    did the owner reject a chat draft for the same kind of task?"""
    from ..templates import SAME_TASK, similarity, task_tokens

    if any((u.ref, u.start) in known.held for u in group.units):
        return True
    words = [task_tokens(u.words) for u in group.units]
    return any(similarity(theirs, w) >= SAME_TASK for theirs in known.rejected for w in words)


def drop_thread(db: Any, thread_id: str) -> int:
    """A chat was DELETED: what was taken from it goes too (called inside the
    delete's own transaction, ``routes/chat.delete_thread``). Every chat
    candidate that names it loses that task (its words with it); one that
    no longer holds three tasks on three days and was still waiting or held
    is dismissed. A draft keeps no words, so nothing else holds them. How
    many candidates changed. RAISES (the delete then fails whole)."""
    from ..skills.learning_models import SOURCE_CHAT

    return _drop(db, SOURCE_CHAT, "thread", thread_id)


def drop_run(db: Any, session_id: str) -> int:
    """Release 10: a run was DELETED (``Orchestrator.delete_session``, in
    its own transaction): :func:`drop_thread`'s rule for run candidates."""
    from ..skills.learning_models import SOURCE_RUN

    return _drop(db, SOURCE_RUN, "run", session_id)


def drop_work(db: Any, work_id: str) -> int:
    """19-c: a Build › Code session was DELETED (``hosted/store.delete``, in
    its own transaction): :func:`drop_thread`'s rule for the candidates made
    from the work record's pieces (``work_id`` is the record's row id,
    ``tool_code:<session id>``)."""
    from ..skills.learning_models import SOURCE_WORK

    return _drop(db, SOURCE_WORK, "work", work_id)


def _drop(db: Any, source: str, key: str, ref: str) -> int:
    from sqlmodel import select

    from ..skills.learning_models import HELD, SkillCandidateRecord as C

    tid = str(ref or "")
    if not tid:
        return 0
    changed = 0
    for cand in list(db.exec(select(C).where(
        C.source == source, C.evidence_json.is_not(None), C.evidence_json != "",  # type: ignore[union-attr]
    ))):
        evidence = load_evidence(cand.evidence_json)
        units = [u for u in evidence.get("units") or [] if isinstance(u, dict)]
        keep = [u for u in units if str(u.get(key) or "") != tid]
        if len(keep) == len(units):
            continue
        days = sorted({day_of(float(u.get("start") or 0.0)).isoformat() for u in keep})
        evidence.update(units=keep, days=days)
        cand.evidence_json = json.dumps(evidence)
        newest = keep[0] if keep else {}
        cand.session_id = str(newest.get(key) or "")
        cand.task = str(newest.get("words") or "")[:4000]
        if cand.status in ("pending", HELD) and (len(keep) < MIN_UNITS or len(days) < MIN_DAYS):
            cand.status = "dismissed"
        db.add(cand)
        changed += 1
    return changed


def _home_if_here(platform: Any, u: Unit) -> Unit:
    """A task a model on the owner's own PC or network answered is kept
    home (Local only) even when its chat was not switched Local only: its
    words never go to a cloud model in a draft. Unsure = home."""
    if u.local_only:
        return u
    if not u.provider:      # no model recorded: unsure, so home
        from dataclasses import replace

        return replace(u, local_only=True)
    try:
        from ..providers.egress import peer_gone_name, stays_on_this_network

        # Next leaps 42-a review round 7: asked FIRST: a paired computer that
        # no longer shares its models reads "cloud" now, which says nothing
        # true about where the task was answered: unsure, so home.
        here = bool(peer_gone_name(u.provider, getattr(platform, "providers", None))) or bool(
            stays_on_this_network(u.provider, getattr(platform, "providers", None),
                                  getattr(platform, "config", None), u.model))
    except Exception:  # noqa: BLE001
        here = True
    from dataclasses import replace

    return replace(u, local_only=True) if here else u


def _signature(words: str, source: str = CHAT) -> str:
    import re

    normalized = re.sub(r"[^a-z0-9]+", " ", (words or "").lower()).strip()
    return f"{source}::{normalized[:200]}"


def _declined_holds(db: Any, group: Group) -> bool:
    """19-c: does a "Not for this" row hold one of these tasks? Read inside
    the candidate's own write (after the insert took the write lock), so an
    answer given at the same moment is never missed."""
    from .repeat_line import DECLINED, RepeatWatchRecord, units_of
    from sqlmodel import select

    mine = {(u.ref, u.start) for u in group.units}
    for row in db.exec(select(RepeatWatchRecord).where(RepeatWatchRecord.status == DECLINED)):
        if any((u.ref, u.start) in mine for u in units_of(row)):
            return True
    return False


def detect(platform: Any, *, now: "datetime | None" = None, night: str = "") -> int:
    """Find the repeats of the last :data:`WINDOW_DAYS` days and add one
    chat candidate per new group. How many were added. BLOCKING; never
    raises (0 when a store cannot be read: no candidate on a guess).

    19-c: with ``night`` (the night review's own call), the kinds of task
    done ONE time short of a repeat are kept for the moment line
    (:func:`near_groups`, ``repeat_line.save_watch``), the ones a skill, a
    template, a schedule, an earlier candidate or a "Not for this" already
    covers left out."""
    learning = getattr(platform, "skill_learning", None)
    if learning is None or not learning._enabled():
        return 0
    engine = platform.engine
    try:
        from ..core.db import session_scope
        from ..skills.learning_models import SOURCE_CHAT, SOURCE_RUN, SOURCE_WORK, SkillCandidateRecord
        from ..workmap.clients import store as client_store

        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        since = moment - timedelta(days=WINDOW_DAYS)
        cmap = client_store.load_wall_map(engine)  # RAISES when unreadable: fail closed
        # Release 10: the runs the owner asked for are units too (grouped
        # only with runs: ``groups``).
        # 19-c: and the work record's pieces (Build › Code sessions in a
        # real coding tool, the owner's chats in one), grouped only with each
        # other.
        every = [_home_if_here(platform, u) for u in
                 units(engine, since, cmap=cmap) + run_units(engine, since, cmap=cmap)
                 + work_units(platform, since, cmap=cmap)]
        found = groups(every)
        near: list[Group] = []
        if night:
            taken = [(u.ref, u.start) for g in found for u in g.units]
            # 19-c: only chat tasks are noticed at the moment (a run is not
            # finished in a chat reply).
            near = near_groups([u for u in every if u.source == CHAT], taken=taken)
        known = _known(engine) if (found or near) else _Known()
        from ..templates import SAME_TASK, similarity, task_tokens

        added = 0
        minted: list[frozenset] = []
        for group in found:
            if added >= MINT_MAX:
                break
            words = group.newest.words
            if _covered_by_saved(known, words) or _held_before(known, group):
                continue
            # Release 10: the same kind of task found both in chats and in
            # runs makes ONE draft (the newer group's, ``groups`` order).
            mine = task_tokens(words)
            if any(similarity(mine, other) >= SAME_TASK for other in minted):
                continue
            if learning._matches_existing_skill(words):
                continue
            minted.append(mine)
            source = {RUN: SOURCE_RUN, WORK: SOURCE_WORK}.get(group.newest.source, SOURCE_CHAT)
            with session_scope(engine) as db:
                db.add(SkillCandidateRecord(
                    session_id=group.newest.ref, task=_masked(words)[:4000], kind="create",
                    signature=_signature(words, source), source=source,
                    evidence_json=json.dumps(evidence_of(group)),
                ))
                db.flush()  # the write lock first, then the check (19-c)
                if _declined_holds(db, group):
                    db.rollback()
                    continue
                db.commit()
            added += 1
        if night:
            from .repeat_line import save_watch

            keep = [g for g in near if not _covered_by_saved(known, g.newest.words)
                    and not _held_before(known, g) and not learning._matches_existing_skill(g.newest.words)]
            try:
                save_watch(engine, night, keep, now=moment)
            except Exception:  # noqa: BLE001 — the drafts carry on without it
                log.warning("repeats: the near repeats could not be kept for the moment line", exc_info=True)
        return added
    except Exception:  # noqa: BLE001 — the night review carries on without it
        log.warning("repeats: the chats could not be read for repeats", exc_info=True)
        return 0


__all__ = [
    "CHECKED_LINE", "Group", "MIN_DAYS", "MIN_UNITS", "NEAR_MAX", "RUN", "Rhythm", "THREADS_MAX", "UNKNOWN_OWNER", "Unit",
    "WORK", "drop_work", "reread_work", "work_units",
    "WINDOW_DAYS", "asked_for", "chat_units", "checked_line", "clock_words", "day_of", "days_words", "detect",
    "drop_run", "drop_thread", "eligible", "evidence_of", "group_of", "groups", "load_evidence", "matches",
    "near_groups",
    "ordinal", "reread", "reread_runs", "reread_with_rows", "rhythm", "rows_of", "run_units", "times_line",
    "tools_line", "units",
]
