"""THE NIGHT REVIEW (17-a, build-out plan R1.8, idea 17).

Each night, while the PC has nothing else to do and well inside the owner's
plan limits, Iron Jarvis looks at what went wrong during the day and runs the
right suggestion maker for each problem. The suggestions wait in
Improvements, each saying why it was made, and ONE bell row says how many
there are. Nothing changes until the owner accepts one.

WHEN A PASS RUNS (:func:`review_pass`). ALL of these hold, read at the start
of the pass and again before each suggestion maker:

* the setting is on (``config.night_review is True``). Not set (``None``,
  the default) means it is OFFERED once on Improvements (D-17.1: "up to 6
  requests a night on your plan") and nothing runs until the owner says yes;
* Emergency stop is off;
* the night window is open (``harness.night.window_open``, 23:00 to 07:00
  by default), read through :data:`CLOCK` (tests set it; never a sleep);
* Iron Jarvis is idle: ``routes/system.activity_snapshot`` says nothing is
  ``working`` (no live run, no running workflow, no chat or coding reply,
  no working terminal), no chat changed in the last :data:`IDLE_CHAT_S` (30
  minutes), no night task is running. Work parked on the owner with no
  clock does not hold it (a workflow run waiting for an answer, an attended
  run on its card, a terminal showing its question, a dev server left
  running: ``busy`` counts those, ``working`` does not);
* tonight's review has not finished (its ``nightreview`` row is not done or
  skipped). A pass cut off midway (the PC became busy, the window closed, a
  restart) leaves its row ``waiting`` with what it already ran and why it
  stopped, and the next pass carries on from there without running anything
  twice.

A NIGHT THE WINDOW CLOSED ON (:func:`_close_cut_off`): the first look after
a night's window closed ends a row of that night still ``waiting`` (or
``running`` with no pass in this process: a restart) with what it ran, plus
one ``cut off`` entry saying why it stopped, and ends ``done`` (never
``skipped``: the jobs it never reached might have asked a model). The rest
of that night's work is not run, and the night's
ONE bell row rings for
what it made, the way a finished night's does. A night first seen only after
the next window opened (the PC was off all day) is ended without a ring, so
two nights never ring in one. Its suggestions still wait on Improvements,
and the page's line counts them only while that night is still last night
(:func:`last_night`): until the next night's review has finished, or the
next night is over. After that the line speaks of the newer night (or is
gone when that night made nothing), and the earlier suggestions stay in
the list.

ONE PASS = gather, match, run (one suggestion maker at a time):

1. GATHER, from the records only (never a model): yesterday's agent runs,
   per roster name, with the coach's own signals (``coach/signals.
   run_signals``) and clusters (``coach/taxonomy.clusters``); the skill
   drafts still waiting to be written (``SkillCandidateRecord`` pending).
   "Yesterday" is the 24 hours before tonight's window opened.
2. MATCH, the fixed table :data:`PROPOSERS`: the tool-failure scan (no
   model; the daily scan in ``daemon/app._tool_failure_pass`` then leaves a
   day the review covered alone); a CUSTOM agent with a pattern in
   yesterday's runs gets the coach; a BUILT-IN agent with the same pattern
   gets nothing from the coach (its instructions are the app's) and is only
   named in the night's record; ONE waiting skill draft gets one distill.
   Ideas 19, 20 and 21 add rows here; none has its own night loop.
3. RUN, each through ``improve/budget.may_spend`` with the model that did
   the work (the run's own provider and model, on its own account): pinned,
   no failover, inside ``background_call.background("night_review")`` (a
   failed request rings nothing), inside ``egress.local_only_scope`` when the
   work was Local only (the router's own gate refuses a model off this
   network), counted against the night's cap right before it is sent, and
   bounded (:data:`CALL_TIMEOUT_S`; cancelled at once by Emergency stop).
4. RESULTS (18-a), once the pass has run every job: ``improve/results.
   refresh`` makes and measures the result of each change the owner
   accepted (no model, its own table only, never raises into the pass).

THE RECORD (``improve/models.NightReviewRecord``): what each suggestion maker
did and why, the suggestions made (``[{kind, ref, why}]``, by the
Improvements kind and the suggestion's own id), the requests spent. The
Improvements inbox reads it to say why each suggestion was made
(``inbox/collect``: a read, so the inbox still decides nothing), and
:func:`page_view` is ``GET /improvements/night``: the one-time offer, and
the page's top line, shown only when last night's review made something that
still waits, or was skipped for a reason only the owner can change.

THE NOTICE: ``improvement.night_review`` with ``{night, made, by_kind,
title, body}`` and never a suggestion's words, published ONCE per night when
the pass ends having made something (claim first, given back when the
publish fails, the ``routes/night._announce_once`` pattern). The bell and the
desktop app's tray say it; it is not a default alert, and the notifier's
event path never sends it anywhere (``Notifier.on_event``).
``config.night_review_notice`` off: the night is marked told and nothing
rings. It is the night's ONLY notice: the suggestion makers it runs publish
none of their own (``coach.propose(announce=False)``, whose
``coach.proposal`` is a bell row that pings, and ``distill_candidates(
announce=False)``, whose ``skill.proposal_created`` is a default phone
alert).

18-b (D-18.2): a pass that ended (never an asked one) takes on the results
of accepted changes that may be making things worse that no night told yet
(:func:`_assign_worse`, ``results.assign_worse``). Its notice adds "1 change
you accepted may be making things worse" (``worse`` in the payload, the
count only, never which change), and a night that made no suggestion but
found one rings with that line as its title; the phone's one message carries
the same line under the same switch. Nothing here undoes anything: the
owner answers on Improvements (``improve/undo_change``, through its route).

17-b, THE MORNING LINE (``improve/morning_line``):

* the bell row that really rang stamps ``rang_at``. The next chat reply on
  the dashboard carries "3 suggestions from last night" (:func:`claim_line`:
  last night's row only, it rang, its suggestions still wait, the bell switch
  is on, claimed first, once). Reading the bell row (:func:`mark_line_seen`,
  ``POST /improvements/night/seen``) uses it up too: the line shows only
  while the bell row is unread.
* the phone (D-17.3): with ``config.night_review_phone`` on, the night's ONE
  message goes the MORNING after: at the first look after its window closed
  (:func:`phone_once`, claimed first on ``phoned_at``), once the night is
  told (its bell row rang, or was claimed with the bell switch off; a failed
  publish sends nothing until it rings). Never during the night. The count
  of suggestions still waiting only, never a suggestion's words, to the
  destinations :func:`phone_destinations` names (never "This PC" or the
  in-app test log; a destination limited to chosen alerts only if it chose
  this one). That moment taken with the switch off sends nothing later.
* asked for in chat (``improve/tools.NightReviewRunTool``, a card whenever
  it would run): :func:`review_pass` with ``asked`` runs the night that last
  opened now, outside the window and whatever the setting, under the same
  budget; the asking reply or run is not "other work". A night it finishes
  is marked told (the answer is in the chat): no bell row, no chat line, no
  phone. One it STOPPED (other work, Emergency stop) is stamped
  ``asked_at``: outside the window the loop neither ends nor rings it until
  it is asked again or the next night opens (which ends it unrung: only the
  newest night rings); inside the window the loop carries it on as its own
  and tells it as usual.

17-c (build-out plan R4.36, idea 17), MORE OF THE DAY, AND A MISSED NIGHT:

* ``library`` (:data:`PROPOSERS`): a coding session's stretch the library
  KEPT FOR LATER (its account was at or near its limit: ``harness/library.
  _retry_later``) is kept in the ``librarywait`` table, so a restart no
  longer loses it, and is reflected on here (:func:`_run_library`): claimed
  first, ONE request through the budget with the session's own model,
  account and Local only reading, given back when nothing was sent.
* ``memory_review``: once a week (:func:`memory_review_due`, counting one
  the owner ran), and only when the steward's plan has conversations no
  memory review read yet: the memory review's plan and prompt
  (``routes/memory_review``), run SUGGEST-ONLY (:data:`TIDY_UP_TOOLS`, no
  tool that writes memory) and not recorded as a review (the facts wait for
  the owner's own review), counted as ONE request, its model asked of the budget
  before it starts and held for the whole run (:func:`_run_memory_review`).
* A MISSED NIGHT (D-17.2: no pass began in its window: the PC was off or
  asleep, or every look in it was held by work) is caught up ONCE, outside
  the window, after 30 idle minutes (each catch-up its own), never
  within 2 hours of the next opening (:func:`_catch_up_wait`). Idle = Iron
  Jarvis idle now (:func:`busy_reason`) and, from the desktop app's report
  (``POST /system/idle``, sent while :func:`catch_up_wanted`), the PC had
  no input for 30 minutes; with no fresh report, every look for 30 minutes
  found Iron Jarvis idle. The night is stamped ``catch_up_at``; one stopped
  midway carries on at a later idle look that day and is ended (cut off,
  rung) 2 hours before the next opening. Its bell row and phone message are
  the night's usual ones.

Every database read here is BLOCKING (SQLite): the async functions hop with
``asyncio.to_thread``. Nothing here raises into the daemon's loop.
"""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from . import budget as B
from . import morning_line as ML
from .models import DONE, RUNNING, SKIPPED, WAITING, NightReviewRecord

log = logging.getLogger(__name__)

#: The LOCAL clock a pass reads (aware). None = ``harness.night.now_local``
#: (whose own ``CLOCK`` seam tests may set instead).
CLOCK: "Callable[[], datetime] | None" = None

#: The loop: the first look after start, then one look every few minutes.
#: With the setting off a look reads no table; outside the window it reads
#: the unfinished rows of nights already over (one indexed query, ended
#: there) and one row (a notice still owed is rung then).
FIRST_PASS_S = 120.0
PASS_EVERY_S = 300.0
#: No chat may have changed for this long before a pass runs.
IDLE_CHAT_S = 1800.0
#: Yesterday's agent runs read at most, and per agent.
RUNS_MAX = 200
PER_AGENT = 25
#: Skill drafts written in one night (the plan: "skill candidates get one
#: distill").
SKILL_DRAFTS = 1
#: Waiting skill drafts looked at to find the one the budget allows.
SKILL_LOOK = 20
#: 19-a: drafts from repeated chat tasks written in one night (one request
#: each, inside the night's cap).
REPEAT_DRAFTS = 2
#: One suggestion maker's time limit (its model request included).
CALL_TIMEOUT_S = 180.0
#: Night rows read for the reasons shown on Improvements.
REASON_NIGHTS = 14
#: 17-c: coding-session stretches kept for later that one night reflects on
#: (one request each, inside the night's cap), and their time limit (the
#: reflection's own, plus reading the session).
LIBRARY_STRETCHES = 2
LIBRARY_TIMEOUT_S = 300.0
#: 17-c: the memory tidy-up runs at most once in this many days (counting
#: one the owner started or a schedule ran), and only when the steward's
#: plan has new conversations to read. Its run is an agent run: ONE request
#: against the night's cap, and at most this long.
MEMORY_REVIEW_DAYS = 7
MEMORY_REVIEW_TIMEOUT_S = 1800.0
#: 17-c (D-17.2): a MISSED night is caught up once, outside the window, after
#: the PC has been idle this long, and never this close to the next opening.
CATCH_UP_IDLE_S = 1800.0
CATCH_UP_BEFORE_OPEN_S = 7200.0
#: Two looks further apart than this (the loop looks every
#: :data:`PASS_EVERY_S`) mean the PC slept, or Iron Jarvis was not looking,
#: in between: Iron Jarvis's own count of idle minutes starts again.
CATCH_UP_GAP_S = 2 * PASS_EVERY_S
#: The desktop app's report of the PC's idle time counts while it is this
#: fresh (it reports every 5 minutes while a catch-up waits).
IDLE_REPORT_FRESH_S = 420.0

# What a pass that did not run says (``review_pass``'s ``skipped``).
SKIP_STOPPED = "Emergency stop is on"
SKIP_WINDOW = "outside the night window"
SKIP_BUSY = "Iron Jarvis is working"
SKIP_RECENT_CHAT = "a chat was used in the last 30 minutes"
SKIP_NIGHT_TASK = "a night task is running"
SKIP_DONE = "tonight's review is done"
SKIP_RUNNING = "a review pass is already running"
SKIP_UNREADABLE = "Iron Jarvis could not tell whether the PC is idle"
STOP_OFF = "the night review was switched off"
# 17-c: why a missed night's catch-up waits (``review_pass``'s ``catch_up``).
CATCH_UP_NOT_MISSED = "last night's review ran"
CATCH_UP_LATE = "tonight's window opens within 2 hours"
CATCH_UP_WAIT = "waiting for 30 idle minutes"
CATCH_UP_IN_USE = "the PC is in use"

# What one suggestion maker did (``ran_json[*].result``), and the one entry
# a night the window closed on ends with (``CUT_OFF``).
MADE, NOTHING, REFUSED, NAMED, CUT_OFF = "made", "nothing", "refused", "named", "cut off"

WHY_BUILT_IN = "built-in agents are not coached: their instructions are the app's"
WHY_REMOTE = "an agent on another computer is coached on that computer"
WHY_NO_COACH = "the coach is not available"
WHY_NO_SKILLS = "skill drafts are not available"
WHY_TIMEOUT = "the model did not answer in time"
WHY_FAILED = "the model did not answer"
WHY_KEPT = "the draft was kept without asking (Approve learned skills automatically is on)"
WHY_CUT_OFF = "the night window closed before the review finished"
# 17-c
WHY_LIBRARY = "Written from a coding session's work that waited while its account was busy."
WHY_LIBRARY_RUNNING = "a look back at that coding session is running now"
WHY_NO_MEMORY_REVIEW = "the memory tidy-up is not available"
MEMORY_ORIGIN = "memory-review"
#: 17-c: the night's memory tidy-up SUGGESTS only. Its run's whole roster:
#: reads, and ``memory_propose`` (which writes no memory: it queues one
#: suggestion for the owner's Accept). No tool that writes memory (no
#: ``ltm_append``, ``memory_write``, ...), and a roster with no writer on it
#: never gains one from its task's words (``agents/runtime.arm_for_task``):
#: the tool registry refuses any other tool the model names.
TIDY_UP_TOOLS: tuple[str, ...] = (
    "history_search", "recall", "ltm_search", "memory_search", "memory_read", "memory_propose",
)
#: What the night's tidy-up is told before the memory review's own prompt.
TIDY_UP_NOTE = (
    "This is the night review's memory tidy-up. It runs while nobody is watching, so it changes "
    "nothing in memory: `ltm_append` is not one of your tools here. Skip step 3 below and write no "
    "new note; new facts wait for a memory review the user starts. Do step 4: file each housekeeping "
    "suggestion with `memory_propose`, and the user accepts or declines each one. Finish with how "
    "many suggestions you filed."
)

#: The suggestion makers, in the order a pass runs them: ``(name, what it
#: does)``. Ideas 19, 20 and 21 add rows (and a runner in ``_RUNNERS``).
PROPOSERS: tuple[tuple[str, str], ...] = (
    ("tool_failures", "the tool-failure scan: a tool that kept failing this week (no model)"),
    # Next leaps 21-a: problems Iron Jarvis's coding sessions ran into this
    # week (``agents/fix_request.gather``, no model) become "Fixes to Iron
    # Jarvis itself" (``improve/self_fix``); only with Self-development on.
    # The tool-failure scan above makes the same kind of item for a tool.
    ("self_fix", "fixes to Iron Jarvis itself: problems its coding sessions ran into this week (no model)"),
    ("coach", "the coach: a custom agent with a pattern in yesterday's runs"),
    ("skill", "one skill draft that was waiting to be written"),
    # Next leaps 19-a: the same kind of task asked for in chat on three
    # different days (``learning/repeats``, no model) becomes one draft,
    # written on the model of the newest of those chats.
    ("repeat", "a skill draft from the same kind of task asked for on three different days, in chat or as a task"),
    # The skill tryouts plan, release A (``skills/tryout``): right after the
    # draft is written, it is tried three times on a copy of the work, so the
    # owner sees it already tried. Picked when it runs (tonight's new draft
    # included), on the reference's own model.
    ("tryout", "a new skill draft tried three times on a copy of the work before you see it"),
    # Next leaps 19-b: when those three times fell on a rhythm (the same
    # weekday each week), an offer to run the task by itself on it, beside
    # the draft. No model, no schedule, no rehearsal: the owner's Accept
    # makes the schedule and their Rehearse runs the rehearsal.
    ("schedule_offer", "an offer to run a repeated task by itself, when the times it was asked for fell on a rhythm"),
    # 17-c: a coding session's stretch the library kept for later (its
    # account was at or near its limit) gets its lesson tonight, on the
    # session's own model and account (``harness/library.reflect``).
    ("library", "a lesson from a coding session's work that waited while its account was busy"),
    # 17-c: once a week, when there are conversations no memory review read
    # yet, memory is tidied, suggest-only (the memory review's plan and
    # prompt, ``routes/memory_review``, on a roster with no memory writer);
    # its suggestions wait on Improvements under Memory tidy-up.
    ("memory_review", "the weekly memory tidy-up, when there are new conversations to read"),
)

#: The coach's categories as the reason on a suggestion (``{n}`` is how
#: many of yesterday's runs showed it).
_CATEGORY_WORDS: dict[str, Callable[[int], str]] = {
    "scope-creep": lambda n: f"ran out of steps {_times(n)}",
    "avoidable-rework": lambda n: f"had the same tool fail again and again {_in_runs(n)}",
    "tool-misuse": lambda n: f"had calls refused or used a tool wrongly {_in_runs(n)}",
    "late-escalation": lambda n: f"asked for you only near the end of its steps {_in_runs(n)}",
    "instruction-miss": lambda n: f"left a question unanswered, or failed without using a tool, {_in_runs(n)}",
    "stale-context": lambda n: f"read the same file again and again {_in_runs(n)}",
    "human-correction": lambda n: f"had to be picked up again by you {_times(n)}",
    "verifier-miss": lambda n: f"said it was done when it was not, {_in_runs(n)}",
}

@dataclass(frozen=True)
class Asked:
    """17-b: the owner asked for the night's review NOW, in chat or a run
    (``night_review_run``, a card every time). The run or reply that asks is
    not "other work" holding it: ``session_id`` is the asking run's own
    session ("" or ``chat`` for a chat reply), ``reply`` says a chat reply
    asked (one reply being written is the asker's)."""

    session_id: str = ""
    reply: bool = True


#: ``True`` while this process runs a pass (one at a time).
_IN_PASS = False
#: The clock the running pass reads (a test's fixed ``now`` stays fixed for
#: the tryout's own between-attempt check too).
_PASS_CLOCK: Callable[[], datetime] = lambda: now_local()


def _times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def _in_runs(n: int) -> str:
    return "in one run" if n == 1 else f"in {n} runs"


def reset() -> None:
    """Tests: forget this process's pass flag and the injected clock."""
    global _IN_PASS, CLOCK
    _IN_PASS = False
    CLOCK = None


# --------------------------------------------------------------------------- #
# 17-c: is the PC idle? (a missed night's catch-up)
# --------------------------------------------------------------------------- #
class _Idle:
    """What THIS daemon knows of the PC's idleness (one per platform, in
    memory: a restart knows nothing again). Every read and write holds
    ``lock``."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        #: The desktop app's last report: (seconds with no input, when).
        self.report: "tuple[float, datetime] | None" = None
        #: Since when every look outside the window found Iron Jarvis idle
        #: (only while a catch-up waits: None again whenever none does).
        self.since: "datetime | None" = None
        #: When the last look that read it was (a longer gap than
        #: :data:`CATCH_UP_GAP_S` starts ``since`` again).
        self.last_look: "datetime | None" = None
        #: A missed night's catch-up is waiting (the desktop app then reports
        #: the PC's idle time: ``GET /system/activity``'s ``idle_wanted``).
        self.wanted = False
        #: 17-c review: the first look after a gap (the PC slept). The desktop
        #: app's report counts no idle time from before it: a PC's idle clock
        #: runs on through sleep, so a PC woken without a key or mouse press
        #: says it was idle for hours.
        self.woke: "datetime | None" = None


_IDLE_STATES_LOCK = threading.Lock()


def _idle(platform: Any) -> _Idle:
    with _IDLE_STATES_LOCK:
        state = getattr(platform, "_night_review_idle", None)
        if not isinstance(state, _Idle):
            state = _Idle()
            try:
                setattr(platform, "_night_review_idle", state)
            except Exception:  # noqa: BLE001 — a platform that takes no attribute: a fresh state each time
                pass
        return state


def note_pc_idle(platform: Any, seconds: Any, at: "datetime | None" = None) -> float:
    """``POST /system/idle``: the desktop app says the PC has had no keyboard
    or mouse input for ``seconds`` (``powerMonitor.getSystemIdleTime``).
    Kept in memory with the time it was said; returns the seconds kept.
    Never raises."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        value = 0.0
    if value != value or value < 0:  # NaN, negative
        value = 0.0
    value = min(value, 365 * 24 * 3600.0)
    state = _idle(platform)
    with state.lock:
        state.report = (value, at or now_local())
    return value


def pc_idle_seconds(platform: Any, at: datetime) -> "float | None":
    """The desktop app's word on the PC's idle time, or None when it has not
    said one in the last :data:`IDLE_REPORT_FRESH_S` ("not known": Iron
    Jarvis then goes by its own activity only)."""
    state = _idle(platform)
    with state.lock:
        report = state.report
    if report is None:
        return None
    seconds, when = report
    age = (_utc(at) - _utc(when)).total_seconds()
    if age < -60 or age > IDLE_REPORT_FRESH_S:
        return None
    return seconds


def catch_up_wanted(platform: Any) -> bool:
    """Is a missed night's catch-up waiting for the PC to be idle? (Read by
    ``GET /system/activity`` every few seconds: a flag, no table.) Never
    while the night review is off or Emergency stop is on, whatever the
    flag still says (the next look clears it)."""
    config = getattr(platform, "config", None)
    try:
        if not enabled(config) or _stopped(config):
            return False
    except Exception:  # noqa: BLE001 — a setting that cannot be read asks for nothing
        return False
    state = _idle(platform)
    with state.lock:
        return bool(state.wanted)


def _set_wanted(platform: Any, wanted: bool) -> None:
    """Say whether a catch-up waits. When none does, Iron Jarvis's own count
    of idle minutes is forgotten too: the next catch-up waits its own 30
    idle minutes, counted from its own first look."""
    state = _idle(platform)
    with state.lock:
        state.wanted = bool(wanted)
        if not wanted:
            state.since = None
            state.last_look = None
            state.woke = None


def _restart_idle(platform: Any) -> None:
    """A catch-up pass begins: the idle minutes it waited for are used up (a
    catch-up stopped midway waits 30 idle minutes again, unless the desktop
    app says the PC has had no input that long)."""
    state = _idle(platform)
    with state.lock:
        state.since = None
        state.last_look = None


def catch_up_hours(config: Any, at: datetime) -> bool:
    """May a catch-up run at ``at``? Outside the night window, and not within
    :data:`CATCH_UP_BEFORE_OPEN_S` of the next opening."""
    from ..harness import night as N

    if N.window_open(config, at):
        return False
    next_open = _opened(config, at) + timedelta(days=1)
    return (next_open - at).total_seconds() > CATCH_UP_BEFORE_OPEN_S


def _missed(engine: Any, night: str) -> bool:
    """Was night ``night`` missed (no pass began in its window), or is its
    catch-up still to finish? BLOCKING."""
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is None:
            return True
        return (row.catch_up_at is not None and row.asked_at is None
                and row.state in (WAITING, RUNNING))


def _idle_for_catch_up(d: Any, at: datetime) -> str:
    """"" when the PC has been idle for :data:`CATCH_UP_IDLE_S`; else why not.
    Iron Jarvis must be idle now (:func:`busy_reason`: nothing working, no
    chat used in the last 30 minutes, no night task). Then the desktop app's
    fresh report decides (under 30 minutes: the PC is in use); with no
    report, Iron Jarvis's own activity does: every look for the last 30
    minutes found it idle. BLOCKING; never raises."""
    platform = d.platform
    state = _idle(platform)
    busy = busy_reason(d, at)
    seconds = None if busy else pc_idle_seconds(platform, at)
    # One lock for the whole reading and writing of the count.
    with state.lock:
        last, state.last_look = state.last_look, at
        gap = last is not None and (last > at or (at - last).total_seconds() > CATCH_UP_GAP_S)
        if gap:
            state.woke = at
        if seconds is not None and state.woke is not None and state.woke <= at:
            # After a gap the report counts only the time since this daemon
            # looked again (the 30 minutes start again, report or not).
            seconds = min(float(seconds), (at - state.woke).total_seconds())
        if busy or (seconds is not None and seconds < CATCH_UP_IDLE_S):
            state.since = None
            return busy or CATCH_UP_IN_USE
        if seconds is not None:
            return ""
        if last is None or gap:
            # The first look of this wait, or the first after a gap (the PC
            # slept): the 30 minutes start now.
            state.since = None
        if state.since is None or state.since > at:
            state.since = at
        since = state.since
    return "" if (at - since).total_seconds() >= CATCH_UP_IDLE_S else CATCH_UP_WAIT


def _catch_up_wait(d: Any, at: datetime, night: str) -> str:
    """"" = night ``night`` (the one whose window last closed) is caught up
    NOW; else why it is not (said in the look's answer, never on screen).
    Sets :func:`catch_up_wanted`. BLOCKING; never raises."""
    platform = d.platform
    try:
        if not catch_up_hours(platform.config, at):
            _set_wanted(platform, False)
            return CATCH_UP_LATE
        if not _missed(platform.engine, night):
            _set_wanted(platform, False)
            return CATCH_UP_NOT_MISSED
    except Exception:  # noqa: BLE001 — cannot tell: nothing runs
        log.debug("night review: the catch-up could not be read", exc_info=True)
        _set_wanted(platform, False)
        return SKIP_UNREADABLE
    _set_wanted(platform, True)
    return _idle_for_catch_up(d, at)


# --------------------------------------------------------------------------- #
# the clock, the night and the day before it
# --------------------------------------------------------------------------- #
def now_local() -> datetime:
    clock = CLOCK
    if clock is not None:
        return clock()
    from ..harness import night as N

    return N.now_local()


def _utc(at: datetime) -> datetime:
    """An aware time as naive UTC (the database's own convention)."""
    if at.tzinfo is None:
        return at
    return at.astimezone(timezone.utc).replace(tzinfo=None)


def _naive(at: Any) -> "datetime | None":
    if not isinstance(at, datetime):
        return None
    return _utc(at) if at.tzinfo is not None else at


def night_of(config: Any, at: datetime) -> str:
    from ..harness import night as N
    from ..harness.night_morning import night_key

    start, end = N.window_of(config)
    return night_key(at, start, end)


def _opened(config: Any, at: datetime) -> datetime:
    """When the night window last opened, at or before ``at`` (local)."""
    from ..harness import night as N
    from ..harness.night_window import clean_time

    start, _end = N.window_of(config)
    h, m = (clean_time(start) or "23:00").split(":")
    opened = at.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
    if opened > at:
        opened -= timedelta(days=1)
    return opened


def period_of(config: Any, at: datetime) -> tuple[datetime, datetime]:
    """"Yesterday" for tonight's review, as naive UTC: the 24 hours before
    the window opened. Each moment belongs to exactly one night."""
    opened = _opened(config, at)
    return _utc(opened - timedelta(days=1)), _utc(opened)


def enabled(config: Any) -> bool:
    return getattr(config, "night_review", None) is True


def _stopped(config: Any) -> bool:
    try:
        from ..agents.orchestrator import emergency_stop_on

        return bool(emergency_stop_on(config))
    except Exception:  # noqa: BLE001 — cannot read the switch: hold
        return True


# --------------------------------------------------------------------------- #
# is Iron Jarvis idle?
# --------------------------------------------------------------------------- #
def busy_reason(d: Any, at: datetime, *, asked: "Asked | None" = None) -> str:
    """"" when nothing is running and nobody used a chat lately; else why the
    pass waits. BLOCKING; never raises (a reading that fails waits).

    17-b, ``asked``: the owner asked for it now, so the asking reply or run
    is not counted as work, and "a chat was used in the last 30 minutes" does
    not hold it (the owner is in that chat); any OTHER work still does."""
    try:
        from sqlalchemy import func, or_

        from ..core.models import ChatThreadRecord
        from ..daemon.routes.system import activity_snapshot
        from ..harness.night import RUNNING as NIGHT_RUNNING, NightTaskRecord

        # ``working``, never ``busy``: ``busy`` also counts work parked on
        # the owner with no clock (a workflow run waiting for an answer, an
        # attended run on its card, a terminal showing its question, a dev
        # server left running), so one card open overnight held every pass
        # and nothing said why. ``working`` is the part that runs by itself
        # (``routes/system._working``, the sleep blocker's own reading).
        snap = (activity_snapshot(d) if asked is None
                else activity_snapshot(d, own_session=asked.session_id, own_reply=asked.reply))
        if snap.get("working"):
            return SKIP_BUSY
        engine = d.platform.engine
        if asked is not None:
            with session_scope(engine) as db:
                night_task = db.exec(
                    select(NightTaskRecord.id).where(NightTaskRecord.state == NIGHT_RUNNING)
                ).first()
            return SKIP_NIGHT_TASK if night_task is not None else ""
        with session_scope(engine) as db:
            # A thread from before owners were kept has NULL there and reads
            # as the user's (core/models.ChatThreadRecord.owner): in SQL
            # ``owner != 'daemon'`` is NULL for it, so it is named.
            newest = db.exec(
                select(func.max(ChatThreadRecord.updated_at)).where(
                    or_(ChatThreadRecord.owner.is_(None), ChatThreadRecord.owner != "daemon")  # type: ignore[union-attr]
                )
            ).one()
            night_task = db.exec(
                select(NightTaskRecord.id).where(NightTaskRecord.state == NIGHT_RUNNING)
            ).first()
        newest = newest[0] if isinstance(newest, tuple) else newest
        latest = _naive(newest)
        if latest is not None and latest > _utc(at) - timedelta(seconds=IDLE_CHAT_S):
            return SKIP_RECENT_CHAT
        if night_task is not None:
            return SKIP_NIGHT_TASK
        return ""
    except Exception:  # noqa: BLE001
        log.debug("night review: idle could not be read", exc_info=True)
        return SKIP_UNREADABLE


# --------------------------------------------------------------------------- #
# gather and match (BLOCKING; no model)
# --------------------------------------------------------------------------- #
def _agent_name(roster: str) -> str:
    return roster.split(":", 1)[1] if ":" in roster else roster


def coach_why(roster: str, category: str, n: int) -> str:
    """"Your agent research ran out of steps 4 times yesterday."""
    words = _CATEGORY_WORDS.get(category)
    phrase = words(n) if words is not None else f"had the same trouble {_in_runs(n)}"
    return f"Your agent {_agent_name(roster)} {phrase} yesterday."


def _coach_jobs(platform: Any, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """One job per agent whose runs in [start, end) show a pattern."""
    from ..coach.signals import run_signals
    from ..coach.taxonomy import clusters
    from ..core.models import Session, SessionStatus
    from ..scheduling.knobs import session_options

    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(Session)
            .where(Session.created_at >= start, Session.created_at < end, Session.agent_name != "")
            .where(Session.status.notin_([SessionStatus.ACTIVE, SessionStatus.QUEUED]))  # type: ignore[attr-defined]
            .order_by(Session.created_at.desc())  # type: ignore[attr-defined]
            .limit(RUNS_MAX)
        ))
        for r in rows:
            db.expunge(r)
    # Leap 06-a: a REHEARSAL's run did nothing and was told to carry on as if
    # it had; no agent is coached from it (``coach/signals.recent_runs`` keeps
    # it out the same way).
    from ..tools.rehearsal import rehearsal_of

    rows = [r for r in rows if not rehearsal_of(r)]
    by_agent: dict[str, list[Any]] = {}
    for r in rows:
        by_agent.setdefault(str(r.agent_name), []).append(r)
    coach = getattr(platform, "coach", None)
    jobs: list[dict[str, Any]] = []
    for roster, runs in by_agent.items():
        runs = runs[:PER_AGENT]
        signals = []
        for s in runs:
            try:
                signals.append(run_signals(platform, s))
            except Exception:  # noqa: BLE001 — one odd run never hides the rest
                log.debug("night review: signals of %s could not be read", s.id, exc_info=True)
        found = clusters(signals)
        if not found:
            continue
        top = found[0]
        newest = runs[0]
        if roster.startswith("custom:") and coach is not None and coach._slug(roster) is not None:
            kind = "custom"
        elif roster.startswith("remote:"):
            kind = "remote"
        elif roster.startswith("custom:"):
            continue  # an agent that no longer exists
        else:
            kind = "builtin"
        try:
            account = str(session_options(newest).get("account") or "").strip()
        except Exception:  # noqa: BLE001
            account = ""
        jobs.append({
            "key": f"coach:{roster}", "proposer": "coach", "target": roster, "kind": kind,
            "provider": str(newest.provider or ""), "model": str(newest.model or ""), "account": account,
            "local_only": any(bool(sig.get("local_only", True)) for sig in signals),
            "weight": float(top.weight), "why": coach_why(roster, top.category, int(top.count)),
        })
    jobs.sort(key=lambda j: (-j["weight"], j["target"]))
    return jobs


def _one_line(text: Any, cap: int = 80) -> str:
    words = " ".join(str(text or "").split())
    return words if len(words) <= cap else words[: cap - 1].rstrip() + "…"


def skill_why(cand: Any, task: str = "") -> str:
    """Why the review wrote the run lane's waiting draft. The intelligence
    plan, release 10: that lane now waits only with an IMPROVEMENT (a run
    that used a skill failed or scored low: ``SkillLearningEngine.
    _record_uses``); a new skill from one run, noted before, is ended."""
    if str(getattr(cand, "kind", "") or "") == "refine":
        name = _one_line(getattr(cand, "skill_name", "") or "")
        return (f"A run that used the skill “{name}” did not go well, and an improvement to it was waiting."
                if name else "A run that used a skill did not go well, and an improvement to it was waiting.")
    return (f"A run did something worth keeping as a skill, and its draft was waiting: “{task}”."
            if task else "A run did something worth keeping as a skill, and its draft was waiting.")


def _skill_jobs(platform: Any, night: str = "") -> list[dict[str, Any]]:
    """The :data:`SKILL_DRAFTS` oldest skill drafts still waiting to be
    written that the budget allows tonight (``budget.may_spend``), out of the
    :data:`SKILL_LOOK` oldest. A draft the budget refuses (its run's model
    bills per use, was picked by Auto, a Local only run's model off this
    network) never holds up the newer ones behind it. When the budget
    refuses every one, the oldest is still the job, so the night's record
    says why (the cap reached, the same reason for all)."""
    if getattr(platform, "skill_learning", None) is None:
        return []
    from ..core.models import Session
    from ..scheduling.knobs import session_options
    from ..skills.learning_models import SkillCandidateRecord as C

    from ..skills.learning import _not_repeat

    out: list[dict[str, Any]] = []
    with session_scope(platform.engine) as db:
        # 19-a: a chat candidate is the ``repeat`` row's (its own model).
        # Release 10: so is a repeat of runs.
        cands = list(db.exec(
            select(C).where(C.status == "pending", _not_repeat(C.evidence_json))
            .order_by(C.created_at.asc()).limit(SKILL_LOOK)  # type: ignore[attr-defined]
        ))
        for cand in cands:
            sess = db.get(Session, cand.session_id)
            try:
                from ..agents.orchestrator import session_local_only

                local = bool(session_local_only(sess)) if sess is not None else False
                account = str(session_options(sess).get("account") or "").strip() if sess is not None else ""
            except Exception:  # noqa: BLE001 — fail closed: the work stays home
                local, account = True, ""
            from ..goals.goal_list import shown_task_of  # H-3: the owner's words

            task = _one_line(cand.task or (shown_task_of(sess) if sess is not None else ""))
            out.append({
                "key": f"skill:{cand.id}", "proposer": "skill", "target": cand.id,
                "provider": str(getattr(sess, "provider", "") or ""), "model": str(getattr(sess, "model", "") or ""),
                "account": account, "local_only": local,
                "why": skill_why(cand, task),
            })
    allowed = [
        job for job in out
        if not B.may_spend(platform, provider=job["provider"], model=job["model"], account=job["account"],
                           local_only=bool(job["local_only"]), night=night)
    ]
    return (allowed or out)[:SKILL_DRAFTS]


def repeat_why(n: int, source: str = "chat") -> str:
    """Why the review made a draft from repeated tasks (the item's own
    evidence says the days and the tools). Release 10: a repeat of runs is
    said without "in chat"."""
    if str(source or "") == "work":
        # 19-c: from the work record's coding sessions.
        return f"Written from the {int(n)} times you did the same kind of task in a coding session."
    where = " in chat" if str(source or "chat") == "chat" else ""
    return f"Written from the {int(n)} times you asked for the same kind of task{where}."


def _taught_why(evidence: dict[str, Any]) -> str:
    """Release D1: why a taught draft was made (the chat the owner taught)."""
    from ..skills import teach as TT

    return TT.card_line(evidence)


def _repeat_jobs(platform: Any, end: datetime, night: str = "") -> list[dict[str, Any]]:
    """19-a: first the repeat detector (``learning/repeats.detect``: the
    chats of the 35 days before ``end``, no model; it adds a chat candidate
    per new repeat and never raises), then one job per waiting chat
    candidate, at most :data:`REPEAT_DRAFTS`, each pinned to the model of
    its NEWEST chat task (provider, model AND account) and Local only
    when any of its chats was. The
    budget's refusals are handled as :func:`_skill_jobs` does."""
    if getattr(platform, "skill_learning", None) is None:
        return []
    from ..learning import repeats
    from ..skills.learning_models import SkillCandidateRecord as C

    # 19-c: with the night's key, so the near repeats are kept for the
    # moment line under a reply (``learning/repeat_line``).
    repeats.detect(platform, now=end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end, night=night)
    _retry_held_once(platform.engine)
    out: list[dict[str, Any]] = []
    with session_scope(platform.engine) as db:
        # Release 10: chats and runs (a repeat carries its evidence).
        cands = list(db.exec(
            select(C).where(C.status == "pending", C.evidence_json.is_not(None),  # type: ignore[union-attr]
                            C.evidence_json != "")
            .order_by(C.created_at.asc()).limit(SKILL_LOOK)  # type: ignore[attr-defined]
        ))
    for cand in cands:
        evidence = repeats.load_evidence(cand.evidence_json)
        units = [u for u in evidence.get("units") or [] if isinstance(u, dict)]
        newest = units[0] if units else {}
        out.append({
            "key": f"repeat:{cand.id}", "proposer": "repeat", "target": cand.id,
            "provider": str(newest.get("provider") or ""), "model": str(newest.get("model") or ""),
            # The account the newest chat ran on (never the vendor's Default
            # in its place): ``_arm_account`` pins it, and an account that is
            # gone or turned off refuses the night's draft; no other login.
            "account": str(newest.get("account") or ""),
            # Fail closed: a unit that does not say is Local only.
            "local_only": (not units) or any(bool(u.get("local_only", True)) for u in units),
            "why": (_taught_why(evidence) or repeat_why(len(units), str(cand.source or "chat"))),
        })
    allowed = [
        job for job in out
        if not B.may_spend(platform, provider=job["provider"], model=job["model"], account=job["account"],
                           local_only=bool(job["local_only"]), night=night)
    ]
    return (allowed or out)[:REPEAT_DRAFTS]


#: 19-c: the key a held repeat's evidence gets when it is drafted once more.
CLIENT_RETRY = "client_retry"


def _retry_held_once(engine: Any) -> int:
    """19-c: a repeat whose draft was HELD because it named a client (19-a,
    "held until client-only skills") waits again, ONCE: tonight it may become
    a skill for that one client (``skills/learning._checked_mint``). Its
    evidence is marked :data:`CLIENT_RETRY` in the same write, so a draft
    held again is never drafted a third time. A compare-and-set on the
    status, at most :data:`SKILL_LOOK` a night. How many. BLOCKING; never
    raises."""
    from sqlalchemy import update

    from ..learning import repeats
    from ..skills.learning_models import HELD, SkillCandidateRecord as C

    try:
        changed = 0
        with session_scope(engine) as db:
            held = list(db.exec(
                select(C.id, C.evidence_json).where(C.status == HELD, C.evidence_json.is_not(None),  # type: ignore[union-attr]
                                                    C.evidence_json != "")
                .order_by(C.created_at.asc()).limit(SKILL_LOOK)  # type: ignore[attr-defined]
            ))
            for cid, text in held:
                evidence = repeats.load_evidence(text)
                if evidence.get(CLIENT_RETRY) or not evidence.get("units"):
                    continue
                owner = str(evidence.get("owner") or "")
                if "owner" in evidence and not (owner.startswith("client:") and "," not in owner):
                    # The review of 19-c: no single client's work can never
                    # become a client's own skill: not woken (no request
                    # spent). One kept before 19-c says no owner: woken, and
                    # whose it is is read again when drafted.
                    continue
                evidence[CLIENT_RETRY] = True
                res = db.exec(
                    update(C).where(C.id == cid, C.status == HELD)  # type: ignore[call-overload]
                    .values(status="pending", evidence_json=json.dumps(evidence))
                )
                changed += int(getattr(res, "rowcount", 0) or 0)
            db.commit()
        return changed
    except Exception:  # noqa: BLE001 — the night carries on without it
        log.warning("night review: held repeats could not be woken for client-only skills", exc_info=True)
        return 0


def match(platform: Any, start: datetime, end: datetime, night: str = "") -> list[dict[str, Any]]:
    """Tonight's jobs, in :data:`PROPOSERS` order. BLOCKING; RAISES when the
    records cannot be read (the pass then waits). The one write: the repeat
    detector (19-a) adds a chat candidate for each NEW repeat it finds (no
    model; the same repeat is never added twice)."""
    jobs: list[dict[str, Any]] = []
    if getattr(platform, "improvement", None) is not None:
        jobs.append({"key": "tool_failures", "proposer": "tool_failures", "target": ""})
    if getattr(getattr(platform, "config", None), "self_dev_enabled", False) is True:
        # 21-a: only with Self-development on (the owner's switch).
        jobs.append({"key": "self_fix", "proposer": "self_fix", "target": ""})
    jobs += _coach_jobs(platform, start, end)
    jobs += _skill_jobs(platform, night)
    jobs += _repeat_jobs(platform, end, night)
    if getattr(platform, "skill_learning", None) is not None:
        # The skill tryouts plan: its draft is picked when the job runs, so
        # a draft the ``repeat`` row writes tonight is tried tonight.
        jobs.append({"key": "tryout", "proposer": "tryout", "target": ""})
    if getattr(platform, "skill_learning", None) is not None:
        # 19-b: after the repeat drafts, so tonight's draft gets its offer.
        jobs.append({"key": "schedule_offer", "proposer": "schedule_offer", "target": ""})
    # 17-c
    jobs += _library_jobs(platform)
    jobs += _memory_jobs(platform, end, night)
    return jobs


# --------------------------------------------------------------------------- #
# 17-c: coding-session stretches kept for later, and the weekly memory tidy-up
# --------------------------------------------------------------------------- #
def _library_jobs(platform: Any) -> list[dict[str, Any]]:
    """One job per coding session whose stretch the library kept for later
    (``librarywait``, oldest first), at most :data:`LIBRARY_STRETCHES`. Its
    model, account and Local only reading are the session's own, read when
    the request is about to be sent (``library.reflect(before_call=...)``).
    None while learning from coding sessions is off. BLOCKING; RAISES when
    the table cannot be read."""
    if getattr(getattr(platform, "config", None), "build_reflect", True) is False:
        return []
    from ..harness import library as L

    return [{"key": f"library:{tid}", "proposer": "library", "target": tid}
            for tid in L.waiting_sessions(platform.engine, LIBRARY_STRETCHES)]


def memory_why(n: int) -> str:
    """Why the review made a memory tidy-up suggestion."""
    n = int(n)
    if n <= 0:
        return "Found while tidying memory over conversations no memory review has read yet."
    return (f"Found while tidying memory over {n} conversation{'' if n == 1 else 's'} "
            "no memory review has read yet.")


def _parse_utc(text: Any) -> "datetime | None":
    try:
        got = datetime.fromisoformat(str(text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return _utc(got)


def _tidy_up_ran(entry: dict[str, Any]) -> bool:
    """Did this night's memory tidy-up entry spend (or may it have)? Every
    entry counts but a refusal and one that says it asked nothing: a run
    that timed out or failed midway may have asked a model, so it waits a
    week like one that finished (never a tidy-up every night)."""
    return entry.get("result") != REFUSED and entry.get("asked") is not False


def memory_review_due(platform: Any, steward: Any, now: datetime, night: str) -> bool:
    """Is a memory tidy-up due for night ``night`` (none in the last
    :data:`MEMORY_REVIEW_DAYS` nights)? One the night review ran in one of
    those nights counts, whatever came of it (:func:`_tidy_up_ran`: only a
    refusal or an entry with ``asked`` False does not; a pass stopped before
    the job recorded no entry, so it may run again); so does one that
    finished well from the Memory page or a schedule in the
    :data:`MEMORY_REVIEW_DAYS` days before ``now`` (the steward's own record;
    ``now`` naive UTC). BLOCKING; RAISES when the night's record cannot be
    read."""
    since = _naive(now) - timedelta(days=MEMORY_REVIEW_DAYS)
    try:
        first = (datetime.fromisoformat(str(night)) - timedelta(days=MEMORY_REVIEW_DAYS - 1)).date().isoformat()
    except ValueError:
        return False
    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(NightReviewRecord.ran_json)
            .where(NightReviewRecord.night >= first, NightReviewRecord.night <= str(night))
        ))
    for text in rows:
        for r in _loads(text):
            if str(r.get("key") or "") == "memory_review" and _tidy_up_ran(r):
                return False
    lister = getattr(steward, "runs", None)
    if callable(lister):
        try:
            runs = list(lister(20, kind="review") or [])
        except Exception:  # noqa: BLE001 — the steward's record unreadable: the night's own is enough
            runs = []
        for run in runs:
            if not isinstance(run, dict) or not run.get("ok"):
                continue
            at = _parse_utc(run.get("created_at"))
            if at is not None and at >= since:
                return False
    return True


def _plan_local_only(engine: Any, plan: dict[str, Any]) -> bool:
    """Does the tidy-up read Local only work (a chat switched Local only, or
    a Local only run)? Fail closed: a list that cannot be read, or a
    conversation whose kind is not known, is Local only."""
    from ..core.models import Session
    from ..providers import egress as _egress

    hits = [h for h in plan.get("hits") or [] if isinstance(h, dict)]
    if not hits and int(plan.get("conversations") or 0) > 0:
        return True
    kept_home = _egress.local_only_thread_ids(engine)
    if kept_home is None:
        return True
    try:
        from ..agents.orchestrator import session_local_only
    except Exception:  # noqa: BLE001
        return True
    for h in hits:
        thread = str(h.get("thread_id") or "")
        if thread and thread in kept_home:
            return True
        if str(h.get("kind") or "") == "session":
            with session_scope(engine) as db:
                sess = db.get(Session, str(h.get("ref") or ""))
            if sess is None or session_local_only(sess):
                return True
        elif not thread:
            return True
    return False


def _memory_jobs(platform: Any, end: datetime, night: str = "") -> list[dict[str, Any]]:
    """The weekly memory tidy-up, when it is due (:func:`memory_review_due`)
    and the steward's plan has new conversations to read (an empty plan is
    never a run: asking a model to curate nothing is how memory fills with
    invented facts). On the model a memory review from the Memory page uses
    (the default model), pinned; Local only when it reads Local only work.
    BLOCKING; RAISES when the records cannot be read."""
    if getattr(platform, "orchestrator", None) is None:
        return []
    from ..daemon.routes import memory_review as MR

    steward = MR.steward_of(platform)
    if steward is None or not memory_review_due(platform, steward, end, night or night_of(platform.config, now_local())):
        return []
    plan = MR.plan_of(steward)
    if not plan or not str(plan.get("task") or "").strip():
        return []
    config = platform.config
    return [{
        "key": "memory_review", "proposer": "memory_review", "target": "",
        "provider": str(getattr(config, "default_provider", "") or ""),
        "model": str(getattr(config, "default_model", "") or ""),
        "account": "", "local_only": _plan_local_only(platform.engine, plan),
        "why": memory_why(int(plan.get("conversations") or 0)), "plan": plan,
    }]


# --------------------------------------------------------------------------- #
# the record (BLOCKING)
# --------------------------------------------------------------------------- #
def _loads(text: Any) -> list[dict[str, Any]]:
    try:
        got = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [g for g in got if isinstance(g, dict)] if isinstance(got, list) else []


def _state_of(engine: Any, night: str) -> str:
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        return str(row.state) if row is not None else ""


def _begin(engine: Any, night: str, *, asked: bool = False,
           catch_up: bool = False) -> "dict[str, Any] | None":
    """Mark ``night`` running; what an earlier, cut-off pass already did, or
    None when the night is already finished. 17-b: the LOOP (``asked``
    False) carrying on, inside its window, a night an asked pass stopped
    (``asked_at``) takes it back as its own: it is told as usual when it
    ends (its bell row, the chat line, the phone the morning after), and the
    window closing on it ends it as any other night. 17-c: a CATCH-UP pass
    stamps ``catch_up_at`` (a missed night, caught up the next day)."""
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is None:
            row = NightReviewRecord(night=night, state=RUNNING, started_at=utcnow())
        elif row.state in (DONE, SKIPPED):
            return None
        else:
            row.state = RUNNING
            row.started_at = row.started_at or utcnow()
            if not asked:
                row.asked_at = None
        if catch_up and row.catch_up_at is None:
            row.catch_up_at = utcnow()
        db.add(row)
        db.commit()
        return {"ran": _loads(row.ran_json), "made": _loads(row.made_json)}


def _save(engine: Any, night: str, *, state: str, ran: list[dict[str, Any]], made: list[dict[str, Any]],
          requests: int, skipped_why: str = "", needs_you: bool = False, ended: bool = False) -> None:
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night) or NightReviewRecord(night=night, started_at=utcnow())
        row.state = state
        row.ran_json = json.dumps(ran)
        row.made_json = json.dumps(made)
        row.requests = int(requests)
        row.skipped_why = skipped_why
        row.needs_you = bool(needs_you)
        if ended:
            row.ended_at = utcnow()
        db.add(row)
        db.commit()


def _close_cut_off(engine: Any, config: Any, at: datetime, *, keep: str = "") -> list[str]:
    """End every night whose window has closed at ``at`` while its review was
    still ``waiting`` (cut off: the PC stayed busy, the window closed, the
    setting went off) or ``running`` (a restart: the caller runs no pass).
    Each keeps what it ran and made, gains one ``cut off`` entry with why it
    last stopped, and ends ``done``: never ``skipped``, since a night cut off
    before its last job cannot say that EVERY request it would have sent was
    refused (a refusal it met stays in ``ran_json``). The rest of its work is
    not run. Returns the nights ended. ``keep`` (17-b): the night an ASKED
    pass is about to carry on is left alone. So is an asked night that
    STOPPED (``asked_at``) while it is still the night that last opened: it
    carries on when it is asked again, and is ended only once the next
    night's window opens. BLOCKING; RAISES when the record cannot be read.

    17-c: so is a CATCH-UP (``catch_up_at``) of the night that last opened
    while it may still run (:func:`catch_up_hours`): it carries on at a later
    idle look. Within 2 hours of the next opening it is ended here like any
    other, and the caller rings what it made."""
    from sqlalchemy import or_

    from ..harness import night as N

    current = night_of(config, at)
    with session_scope(engine) as db:
        stmt = select(NightReviewRecord).where(
            NightReviewRecord.state.in_([WAITING, RUNNING])  # type: ignore[attr-defined]
        )
        if keep:
            stmt = stmt.where(NightReviewRecord.night != keep)
        stmt = stmt.where(or_(NightReviewRecord.asked_at.is_(None),  # type: ignore[union-attr]
                              NightReviewRecord.night < current))
        if catch_up_hours(config, at):
            stmt = stmt.where(or_(NightReviewRecord.catch_up_at.is_(None),  # type: ignore[union-attr]
                                  NightReviewRecord.night < current))
        # While the window is open, tonight is still tonight's to finish.
        if N.window_open(config, at):
            stmt = stmt.where(NightReviewRecord.night < current)
        else:
            stmt = stmt.where(NightReviewRecord.night <= current)
        ended: list[str] = []
        for row in list(db.exec(stmt)):
            ran = _loads(row.ran_json)
            stopped = str(row.skipped_why or "")
            ran.append({"proposer": "night", "target": "", "result": CUT_OFF,
                        "reason": f"{WHY_CUT_OFF} ({stopped})" if stopped else WHY_CUT_OFF, "key": "cut_off"})
            row.state, row.skipped_why, row.needs_you = DONE, "", False
            row.ran_json = json.dumps(ran)
            row.ended_at = utcnow()
            db.add(row)
            ended.append(str(row.night))
        if ended:
            db.commit()
    for night in ended:
        log.info("night review %s: ended when its window closed", night)
    return ended


def reviewed_within(engine: Any, *, hours: float = 24.0, now: "datetime | None" = None) -> bool:
    """Did a night review that RAN the tool-failure scan finish in the last
    ``hours``? (The daily tool-failure scan leaves such a day alone. A night
    the window closed on before the scan ran did not cover the day.)
    BLOCKING; never raises (False when it cannot tell, so the daily scan
    runs)."""
    try:
        moment = _naive(now) if now is not None else _naive(utcnow())
        since = moment - timedelta(hours=float(hours))
        with session_scope(engine) as db:
            rows = list(db.exec(
                select(NightReviewRecord.ran_json)
                .where(NightReviewRecord.state.in_([DONE, SKIPPED]))  # type: ignore[attr-defined]
                .where(NightReviewRecord.ended_at >= since)  # type: ignore[operator]
            ))
        return any(str(r.get("key") or "") == "tool_failures" for text in rows for r in _loads(text))
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# run one suggestion maker
# --------------------------------------------------------------------------- #
def _entry(job: dict[str, Any], result: str, reason: str = "") -> dict[str, Any]:
    return {"proposer": job["proposer"], "target": job.get("target", ""), "result": result,
            "reason": reason, "key": job["key"]}


async def _bounded(platform: Any, work: Awaitable[Any], *, timeout: "float | None" = None) -> Any:
    """``work`` with :data:`CALL_TIMEOUT_S` (or ``timeout``: the tryout's
    own), cancelled at once when Emergency stop is turned on. RAISES
    ``TimeoutError`` / ``_Stopped``."""
    task = asyncio.ensure_future(work)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (CALL_TIMEOUT_S if timeout is None else float(timeout))
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=1.0)
            if done:
                return task.result()
            if _stopped(getattr(platform, "config", None)):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise _Stopped(SKIP_STOPPED)
            if loop.time() >= deadline:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise TimeoutError(WHY_TIMEOUT)
    except asyncio.CancelledError:
        if not task.done():
            task.cancel()
        raise


class _Stopped(Exception):
    """Emergency stop during a request: the pass stops here."""


class _Refused(Exception):
    """The budget said no right before a request was sent."""


def _gate(platform: Any, job: dict[str, Any], night: str) -> Callable[..., Awaitable[str]]:
    """The check right before ONE request is sent: the budget again (the cap
    included), then the request is counted. "" = send it. ``local_only``:
    the suggestion maker's own reading of the material it sends (the coach's
    evidence reaches past yesterday), added to the job's, so an off-network
    model is refused BEFORE a request is counted."""
    home = getattr(getattr(platform, "config", None), "home", None)

    async def check(*, local_only: bool = False) -> str:
        why = await asyncio.to_thread(
            B.may_spend, platform, provider=job["provider"], model=job["model"],
            account=job.get("account", ""), local_only=bool(job.get("local_only")) or bool(local_only),
            night=night,
        )
        if why:
            return why
        await asyncio.to_thread(B.count, home, night)
        return ""

    return check


async def _run_tool_failures(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    from . import self_fix
    from .models import SelfFixRecord

    improvement = getattr(platform, "improvement", None)
    if improvement is None:
        return _entry(job, NOTHING), []

    def scan() -> list[dict[str, Any]]:
        # Only a suggestion THIS scan made is the night's. The scan also hands
        # back the id of one made earlier this week for the same failures
        # (one per week, ``improve/self_fix``): still waiting (the daily scan
        # made it) or already answered. Every id from before counts as old,
        # whatever its status. 21-a: the scan's suggestion is a fix to Iron
        # Jarvis itself (kind ``self_fix``), never a maintainer task.
        with session_scope(platform.engine) as db:
            before = set(db.exec(select(SelfFixRecord.id)))
        found = list(improvement.scan_tool_failures() or [])
        ids = [str(f["self_fix_id"]) for f in found if f.get("self_fix_id") and f["self_fix_id"] not in before]
        why = self_fix.made_why(platform.engine, ids)
        return [{"kind": "self_fix", "ref": i, "why": why.get(i, "")} for i in ids]

    made = await asyncio.to_thread(scan)
    return _entry(job, MADE if made else NOTHING), made


async def _run_self_fix(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """21-a: the coding sessions' problems of the week become fixes to Iron
    Jarvis itself (no model, nothing sent; ``improve/self_fix``)."""
    from . import self_fix

    config = getattr(platform, "config", None)
    if getattr(config, "self_dev_enabled", False) is not True:
        return _entry(job, NOTHING), []

    def make() -> list[dict[str, Any]]:
        ids = self_fix.make_from_fix_request(platform.engine, config)
        why = self_fix.made_why(platform.engine, ids)
        return [{"kind": "self_fix", "ref": i, "why": why.get(i, "")} for i in ids]

    made = await asyncio.to_thread(make)
    return _entry(job, MADE if made else NOTHING), made


async def _run_coach(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    if job.get("kind") == "remote":
        return _entry(job, NAMED, WHY_REMOTE), []
    coach = getattr(platform, "coach", None)
    if job.get("kind") == "builtin":
        if coach is None or not hasattr(coach, "propose_builtin_lesson"):
            return _entry(job, NAMED, WHY_BUILT_IN), []
        got = await coach.propose_builtin_lesson(job["target"], announce=False)
        if got is not None:
            return {**_entry(job, MADE), "asked": False}, [
                {"kind": str(got["kind"]), "ref": str(got["id"]), "why": job["why"]}
            ]
        why_none = coach.last_reason_for(job["target"]) or WHY_BUILT_IN
        return {**_entry(job, NOTHING, why_none), "asked": False}, []
    if coach is None:
        return _entry(job, NOTHING, WHY_NO_COACH), []
    why = await asyncio.to_thread(
        B.may_spend, platform, provider=job["provider"], model=job["model"], account=job.get("account", ""),
        local_only=bool(job.get("local_only")), night=night,
    )
    if why:
        return _entry(job, REFUSED, why), []
    check = _gate(platform, job, night)
    refused = {"why": ""}

    async def before_call(*, local_only: bool = False) -> str:
        # ``local_only``: the coach's evidence reading (a Local only run from
        # before yesterday included), heard before the request is counted.
        refused["why"] = await check(local_only=local_only)
        return refused["why"]

    # announce=False: the coach's own ``coach.proposal`` is a bell row that
    # pings; the night's ONE row (``improvement.night_review``) says it.
    record = await coach.propose(
        job["target"], pin=(job["provider"], job["model"], job.get("account", "")),
        before_call=before_call, local_only=bool(job.get("local_only")), announce=False,
    )
    if record is not None:
        return _entry(job, MADE), [{"kind": "coach", "ref": str(record.id), "why": job["why"]}]
    if refused["why"]:
        return _entry(job, REFUSED, refused["why"]), []
    return _entry(job, NOTHING, coach.last_reason_for(job["target"])), []


async def _run_skill(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    from ..providers import egress as _egress
    from ..providers.adapters.base import LLMMessage

    learning = getattr(platform, "skill_learning", None)
    router = getattr(platform, "router", None)
    if learning is None or router is None:
        return _entry(job, NOTHING, WHY_NO_SKILLS), []
    why = await asyncio.to_thread(
        B.may_spend, platform, provider=job["provider"], model=job["model"], account=job.get("account", ""),
        local_only=bool(job.get("local_only")), night=night,
    )
    if why:
        return _entry(job, REFUSED, why), []
    check = _gate(platform, job, night)

    async def complete(system: str, prompt: str) -> str:
        # The account first: one that cannot be used now refuses before the
        # budget counts a request that would never be sent.
        token = await _arm_account(platform, job)
        try:
            refused = await check()
            if refused:
                raise _Refused(refused)
            # Never switches Local only OFF: the sweep's own scope (the
            # candidate's run) stays on when it is on.
            local = bool(job.get("local_only")) or _egress.current_scope().on
            with _egress.local_only_scope(local):
                route = await router.complete(
                    provider=job["provider"], model=job["model"] or None, system=system,
                    messages=[LLMMessage(role="user", content=prompt)], tools=[], session_id=None, pin=True,
                )
        finally:
            _disarm(token)
        return str(getattr(getattr(route, "response", route), "text", "") or "")

    try:
        # announce=False: ``skill.proposal_created`` is a default phone alert
        # (D-17.3: nothing from the night review reaches a phone in 17-a);
        # the night's ONE bell row says it.
        out = await learning.distill_candidates(complete, limit=1, ids=[job["target"]], announce=False)
    except _Refused as exc:
        return _entry(job, REFUSED, str(exc)), []
    except Exception as exc:  # noqa: BLE001 — a failed draft is a reason, never a crash
        refusal = _egress.refusal_of(exc)
        if refusal is not None:
            return _entry(job, REFUSED, B.WHY_LOCAL.format(name=B._name(job["provider"], platform))), []
        log.info("night review: the skill draft failed", exc_info=True)
        return _entry(job, NOTHING, WHY_FAILED), []
    ids = [str(i) for i in (out or {}).get("proposals") or [] if i]
    # Only a draft that WAITS on Improvements is a suggestion: one the
    # owner's "Approve learned skills automatically" kept unasked is not.
    waiting = await asyncio.to_thread(_waiting_refs, platform.engine, "skill", ids) if ids else set()
    made = [{"kind": "skill", "ref": i, "why": job["why"]} for i in ids if i in waiting]
    if made:
        return _entry(job, MADE), made
    reason = WHY_KEPT if ids else str((out or {}).get("note") or "")
    return _entry(job, NOTHING, reason), []


# --------------------------------------------------------------------------- #
# the skill tryout (the skill tryouts plan, release A)
# --------------------------------------------------------------------------- #
WHY_NO_TRYOUT = "no new skill draft was waiting to be tried"
WHY_TRYOUT_CUT = "the night window closed before every try ran"
WHY_TRYOUT_ANSWERED = "the skill draft was answered while it was being tried"
WHY_TRYOUT_NO_ANSWER = "the work's model did not answer, so the try will run again another night"
WHY_OWN_TRY_NO_ANSWER = ("your own model did not answer, so the taught skill will be tried on the model its "
                         "chat came from another night")
#: The tryout's own time limit: every try, its copy and its judging.
#: Release B: every version (the first and each fix) and each fixing call.
TRYOUT_TIMEOUT_S = 3 * 3 * (600.0 + 120.0 + 120.0) + 2 * 120.0 + 120.0
#: Waiting drafts looked at to find one the budget allows (as ``SKILL_LOOK``).
TRYOUT_LOOK = 5


def _tryout_drafts(platform: Any) -> tuple[list[Any], list[Any]]:
    """``(to try, waited too long)``: the waiting NEW skill drafts written
    from repeated work whose tryout is not finished (``tryout_json`` empty or
    ``trying``), oldest first: the first :data:`TRYOUT_LOOK` made in the last
    ``tryout.FRESH_DAYS`` days, and those older than that. Removes the copies
    of drafts that no longer wait. BLOCKING."""
    from ..learning import repeats
    from ..skills import tryout as T
    from ..skills.learning_models import SkillProposalRecord as P

    since = _naive(utcnow()) - timedelta(days=T.FRESH_DAYS)
    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(P).where(P.status.in_(("pending", "approved")), P.kind == "create")  # type: ignore[attr-defined]
            .order_by(P.created_at.asc())  # type: ignore[attr-defined]
        ))
        # Release C: an ADDED skill stays only while its own-model tries are
        # unfinished (the draft's own tries were done before it was added).
        rows = [r for r in rows if r.status == "pending" or _own_trying(r)]
        for r in rows:
            db.expunge(r)
    keep = {str(r.id) for r in rows if T.load(r.tryout_json).get("state") == T.TRYING}
    home = getattr(getattr(platform, "config", None), "home", None)
    if home is not None:
        T.sweep(home, keep)
    open_ = [r for r in rows if (str(T.load(r.tryout_json).get("state") or "") in ("", T.TRYING)
                                 or (T.load(r.tryout_json).get("state") == T.NOT_TRIED
                                     and T.load(r.tryout_json).get("why") in ("no_room", "no_image")))
             and repeats.load_evidence(r.evidence_json).get("units")]
    fresh = [r for r in open_ if r.created_at is not None and _naive(r.created_at) >= since]
    # Release D2: drafts waiting for a sealed room are looked at after every other one.
    waiting = [r for r in fresh if T.load(r.tryout_json).get("state") == T.NOT_TRIED]
    fresh = [r for r in fresh if r not in waiting] + waiting
    stale = [r for r in open_ if r not in fresh]
    return fresh[:TRYOUT_LOOK], stale


def _own_trying(row: Any) -> bool:
    from ..skills import tryout as T

    t = T.load(getattr(row, "tryout_json", ""))
    own = t.get("own") if isinstance(t.get("own"), dict) else None
    return str(t.get("state") or "") == T.TRYING and own is not None and own.get("state") == T.TRYING


def _save_tryout(engine: Any, proposal_id: str, tryout: dict[str, Any]) -> bool:
    """Keep the tryout on its draft while the draft still waits. BLOCKING."""
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        if row is None or row.status != "pending":
            return False
        row.tryout_json = json.dumps(tryout)
        db.add(row)
        db.commit()
        return True


def _keep_unasked(learning: Any, proposal_id: str) -> bool:
    """After its tryout, a run draft follows "Approve learned skills
    automatically" (``SkillLearningEngine.keep_after_tryout``: the setting,
    and never a draft from Local only work). True when it was kept: it is
    then no longer one of the night's suggestions. BLOCKING; never raises."""
    try:
        return bool(learning.keep_after_tryout(proposal_id))
    except Exception:  # noqa: BLE001 - it stays waiting, reviewable
        log.warning("night review: a tried draft could not be kept", exc_info=True)
        return False


#: Nights a taught try's image download is tried before it is left alone.
ROOM_PULLS = 3


async def _baseline_check(platform: Any, prop: Any, ref: Any, tryout: dict[str, Any]) -> None:
    """Release D2: the work's own last command is a check only if it
    succeeds in the room on an UNTOUCHED copy first (else nothing could pass
    it: a test needing packages, a file never read). Decided once per draft
    (``tryout["check_baseline"]``); a room that failed decides nothing
    tonight (the check is left out). BLOCKING parts off the loop."""
    from ..skills import tryout as T

    known = tryout.get("check_baseline")
    if isinstance(known, bool):
        if not known:
            ref.check = ""
        return
    home = platform.config.home
    folder = T.attempt_folder(home, prop.id, 0)
    try:
        await asyncio.to_thread(T.practice_copy, ref, folder)
        ok, _short, broke = await asyncio.to_thread(T.run_check, ref, folder)
    finally:
        await asyncio.to_thread(T.remove, home, prop.id, 0)
    if broke:
        ref.check = ""
        return
    tryout["check_baseline"] = bool(ok)
    if not ok:
        ref.check = ""


def _room_for_try(ref: Any, prop: Any) -> tuple[str, str]:
    """Release D2: ``(image, why not)`` of the sealed room a taught try's
    commands run in: the image named to the owner when they pressed Teach
    (``teach`` stores it; the Teach answer named it and said it is
    downloaded once). Downloaded only when it is THAT image, at most
    :data:`ROOM_PULLS` nights. BLOCKING."""
    from ..learning import repeats
    from ..sandbox import room as R
    from ..skills import teach as TT
    from ..skills import tryout as T

    try:
        if not R.container_status().ready:  # 29-c: a try's room runs an image
            return "", "no_room"
        image = str(TT.taught_of(repeats.load_evidence(getattr(prop, "evidence_json", ""))).get("image") or "")
        if not image:
            return "", "no_image"
        if not R.image_present(image):
            t = T.load(getattr(prop, "tryout_json", ""))
            pulls = int(t.get("pulls") or 0)
            if pulls >= ROOM_PULLS:
                return image, "no_image"
            ref._pulls = pulls + 1  # kept on the draft with its "not tried" (or its tries)
            try:
                R.pull(image, timeout=600.0)
            except Exception:  # noqa: BLE001 - said, never guessed
                log.info("night review: the sealed room's image could not be downloaded", exc_info=True)
                return image, "no_image"
            if not R.image_present(image):
                return image, "no_image"
        return image, ""
    except Exception:  # noqa: BLE001
        log.info("night review: the sealed room could not be checked", exc_info=True)
        return "", "no_room"


def _not_tried(engine: Any, learning: Any, prop: Any, why: str, more: "dict[str, Any] | None" = None) -> bool:
    """Mark a draft NOT tried (``why``: a key of ``tryout.NOT_TRIED_WORDS``);
    a run draft then follows the auto-approve setting as before (there is no
    tryout to wait for). True when it was kept unasked. BLOCKING."""
    from ..skills import tryout as T

    # A draft that waited with tries already on it keeps them in its record
    # (release B: a fix may have been made); the card shows no line.
    before = T.load(getattr(prop, "tryout_json", ""))
    kept = _save_tryout(engine, prop.id, {**before, **(more or {}), "state": T.NOT_TRIED, "why": why,
                                          "at": utcnow().isoformat()})
    # A draft with tries already on it is never kept unasked: it was not
    # shown to do the job every time (D4), and a fix may be untried.
    tried = bool(before.get("attempts") or before.get("versions") or before.get("dropped"))
    return bool(kept and not tried and str(prop.source or "run") != "chat" and _keep_unasked(learning, prop.id))


def _tryout_stop(platform: Any) -> str:
    """Why the tryout must stop before its next try: Emergency stop (it
    raises, the pass stops), the setting off, the window closed."""
    from ..harness import night as N

    config = getattr(platform, "config", None)
    if _stopped(config):
        raise _Stopped(SKIP_STOPPED)
    if not enabled(config):
        return STOP_OFF
    if not N.window_open(config, _PASS_CLOCK()):
        return WHY_TRYOUT_CUT
    return ""


async def _tryout_attempt(platform: Any, ref: Any, prop: Any, n: int, words: str, folder: Any,
                          job: dict[str, Any], max_steps: int) -> tuple[str, bool, str, int]:
    """One try (:func:`_tryout_attempt_run`). Release D2: when the taught work
    ran commands, the try's sealed room is open for exactly this try's
    rehearsal (``tryout.open_room``) and closed after it, whatever happens."""
    from ..skills import tryout as T

    room = str(getattr(ref, "room", "") or "")
    rid = T.rehearsal_id(prop.id, n)
    if room:
        T.open_room(rid, room)
    try:
        return await _tryout_attempt_run(platform, ref, prop, n, words, folder, job, max_steps)
    finally:
        if room:
            T.close_room(rid)


async def _tryout_attempt_run(platform: Any, ref: Any, prop: Any, n: int, words: str, folder: Any,
                          job: dict[str, Any], max_steps: int) -> tuple[str, bool, str, int]:
    """ONE try: an agent run of the owner's words with the draft, in the
    practice copy, rehearsed (``tools/rehearsal``), on the reference's own
    model and account, at most ``max_steps`` model steps (what the night's
    limit has left). ``(session id, finished, final reply, steps used)``.
    Bounded by ``tryout.ATTEMPT_TIMEOUT_S``; Emergency stop cancels it (and
    raises), and so does a cancel of the night review itself: a try never
    runs on after the review stopped waiting for it. RAISES ``_Refused`` when
    the work's account cannot be used now."""
    from ..core.models import AgentRun, AgentType, Session, SessionStatus
    from ..skills import tryout as T
    from ..tools.rehearsal import REHEARSAL_OPTION

    orch = getattr(platform, "orchestrator", None)
    if orch is None:
        return "", False, "", 0
    try:
        atype = AgentType(ref.agent_type) if ref.agent_type else AgentType.BUILDER
    except ValueError:
        atype = AgentType.BUILDER
    options: dict[str, Any] = {REHEARSAL_OPTION: T.rehearsal_id(prop.id, n), "skip_memory": True,
                               T.SKILL_OPTION: str(prop.body_md or "")}
    if getattr(ref, "room", ""):
        options["tryout_room"] = ref.room  # release D2: its commands run in the sealed room
    if job.get("local_only"):
        options["local_only"] = True
    if job.get("account"):
        # The run arms the account it was handed (``_arm_handed_account``)
        # even when it starts after this pin is reset (a queued run).
        options["account"] = str(job["account"])
    token = await _arm_account(platform, job)
    try:
        sess = await orch.create_session(
            words, atype, provider=job["provider"] or None, model=job["model"] or None,
            workspace_root=str(folder), origin=f"{T.ORIGIN}{prop.id}", options=options,
            max_steps=max(1, int(max_steps)),
        )
        task = asyncio.ensure_future(orch.run_session(sess.id))
    finally:
        _disarm(token)
    register = getattr(orch, "register_running", None)
    if callable(register):
        register(sess.id, task)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + T.ATTEMPT_TIMEOUT_S
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=1.0)
            if task.done():
                break
            if _stopped(getattr(platform, "config", None)) or loop.time() >= deadline:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if _stopped(getattr(platform, "config", None)):
                    raise _Stopped(SKIP_STOPPED)
                break
    except asyncio.CancelledError:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise
    if task.done() and not task.cancelled():
        task.exception()  # a run that raised is a failed try, read below

    def read() -> tuple[bool, str, int]:
        with session_scope(platform.engine) as db:
            row = db.get(Session, sess.id)
            steps = sum(int(r.steps or 0) for r in db.exec(select(AgentRun).where(AgentRun.session_id == sess.id)))
            if row is None:
                return False, "", steps
            return row.status == SessionStatus.COMPLETED, str(row.summary or ""), steps

    finished, reply, steps = await asyncio.to_thread(read)
    return str(sess.id), finished, reply, steps


async def _run_tryout(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """The ``tryout`` row: try the oldest untried new draft the budget allows
    ``ATTEMPTS`` times (``skills/tryout``), keeping each try on the draft as it
    is judged, so a night cut off midway carries on the next night. A draft
    the budget refuses never holds up the newer ones behind it (as
    :func:`_skill_jobs`); one that waited past ``FRESH_DAYS`` is not tried.
    EVERY model step counts against the night's limit: the judging call is
    counted before the try starts, the try's run may use only what is left
    (``max_steps``) and its steps are counted after it; a try the limit cut
    short is counted neither way and is run again the next night. Release
    B: a version that missed is fixed where it went wrong and tried again
    (:func:`_tryout_fix`, at most ``tryout.MAX_FIXES``; the fixing call is
    counted too). Makes no suggestion of its own (the draft is the
    suggestion)."""
    from ..providers import egress as _egress
    from ..providers.adapters.base import LLMMessage
    from ..skills import tryout as T

    learning = getattr(platform, "skill_learning", None)
    router = getattr(platform, "router", None)
    if learning is None or router is None or getattr(platform, "orchestrator", None) is None:
        return {**_entry(job, NOTHING, WHY_NO_SKILLS), "asked": False}, []
    engine = platform.engine
    home = platform.config.home
    fresh, stale = await asyncio.to_thread(_tryout_drafts, platform)
    kept_ids: list[str] = []
    for old in stale:
        if str(old.status) == "approved":
            # An added skill whose own-model tries waited too long: they end
            # (no offer), and it is not looked at again.
            t_old = T.load(old.tryout_json)
            if isinstance(t_old.get("own"), dict):
                t_old["own"].update(state=T.NOT_TRIED, why="waited")
                await asyncio.to_thread(_save_own, engine, old.id, t_old)
            continue
        if await asyncio.to_thread(_not_tried, engine, learning, old, "waited"):
            kept_ids.append(str(old.id))
    prop = ref = None
    refusal = ""
    for cand in fresh:
        got = await asyncio.to_thread(T.reference_of, engine, cand)
        if isinstance(got, str):
            if await asyncio.to_thread(_not_tried, engine, learning, cand, got):
                kept_ids.append(str(cand.id))
            continue
        why = await asyncio.to_thread(
            B.may_spend, platform, provider=got.provider, model=got.model, account=got.account,
            local_only=bool(got.local_only), night=night,
        )
        if why:
            refusal = refusal or why
            continue
        if got.commands:
            # Release D2: taught work that ran commands is tried in the
            # sealed room; without one it is not tried tonight, and says why.
            image, no_room = await asyncio.to_thread(_room_for_try, got, cand)
            if no_room:
                more = {"image": image, **({"pulls": got._pulls} if getattr(got, "_pulls", 0) else {})}
                if await asyncio.to_thread(_not_tried, engine, learning, cand, no_room, more):
                    kept_ids.append(str(cand.id))
                continue
            got.room = image
            got._pid = str(cand.id)
        prop, ref = cand, got
        break
    extra: dict[str, Any] = {"kept": kept_ids} if kept_ids else {}
    if prop is None or ref is None:
        if refusal:
            return {**_entry(job, REFUSED, refusal), **extra}, []
        return {**_entry(job, NOTHING, WHY_NO_TRYOUT), "asked": False, **extra}, []
    job = {**job, "target": str(prop.id), "provider": ref.provider, "model": ref.model,
           "account": ref.account, "local_only": bool(ref.local_only)}
    name = _one_line(prop.skill_name, 60)
    check = _gate(platform, job, night)
    cap = B.cap_of(platform.config)

    async def complete(system: str, prompt: str) -> str:
        # The judging call: the reference's own model and account, inside
        # Local only when the work was; counted before its try started.
        token = await _arm_account(platform, job)
        try:
            with _egress.local_only_scope(bool(job.get("local_only")) or _egress.current_scope().on):
                route = await router.complete(
                    provider=job["provider"], model=job["model"] or None, system=system,
                    messages=[LLMMessage(role="user", content=prompt)], tools=[], session_id=None, pin=True,
                )
        finally:
            _disarm(token)
        return str(getattr(getattr(route, "response", route), "text", "") or "")

    tryout = T.load(prop.tryout_json)
    attempts: list[dict[str, Any]] = [a for a in tryout.get("attempts") or [] if isinstance(a, dict)]
    tryout.update(state=T.TRYING, model=ref.model, attempts=attempts)
    try_job = await _taught_try_job(platform, job, prop, ref, tryout, night)
    if getattr(ref, "room", "") and getattr(ref, "check", ""):
        await _baseline_check(platform, prop, ref, tryout)
    while True:
        attempts, early = await _tryout_version(platform, job, prop, ref, tryout, attempts, check, complete,
                                                cap, night, extra, try_job=try_job)
        if early is not None:
            return early, []
        # Release B: the version was tried ATTEMPTS times. Fix it where it
        # went wrong, or stop (it did the job every time, a fix did worse,
        # the fixes are used up, or the fix could not be made).
        nxt = await _tryout_fix(platform, job, prop, ref, tryout, attempts, check, complete, extra)
        if isinstance(nxt, dict):
            return nxt, []
        if nxt is None:
            break
        attempts = nxt
    matched, judged = T.counts(tryout)
    on = tryout.get("on") if isinstance(tryout.get("on"), dict) else None
    if on is not None and judged:
        # Release D1: the tries WERE on the owner's own model: they are its
        # tries too (Release C's offer, no second set).
        tryout["own"] = {**on, "attempts": list(tryout.get("attempts") or []), "state": T.TRIED, "same": True,
                         **({"answer": tryout["own"]["answer"]} if isinstance(tryout.get("own"), dict)
                            and tryout["own"].get("answer") else {})}
    if judged == T.ATTEMPTS and matched == judged:
        # Release C: it did the job every time; now on the owner's own model.
        early_own = await _tryout_own(platform, job, prop, ref, tryout, check, complete, extra)
        if early_own is not None:
            return early_own, []
    tryout.update(state=T.TRIED, at=utcnow().isoformat())
    kept = await asyncio.to_thread(_save_own, engine, prop.id, tryout) and str(
        await asyncio.to_thread(_status_of, engine, prop.id)) == "pending"
    await asyncio.to_thread(T.remove, home, prop.id)
    matched, judged = T.counts(tryout)
    if (kept and T.passed_every_time(tryout) and str(prop.source or "run") != "chat"
            # D4: a draft from repeated RUNS is kept unasked (the owner's
            # setting) only once it did the job every time.
            and await asyncio.to_thread(_keep_unasked, learning, prop.id)):
        kept_ids.append(str(prop.id))
    fixed = len(T.versions(tryout))
    after = f" after {fixed} fix{'es' if fixed > 1 else ''}" if fixed else ""
    entry = _entry(job, NOTHING, f"tried the skill draft “{name}”: {matched} of {judged}{after}")
    if tryout.get("fix_failed"):
        entry["fix_failed"] = str(tryout["fix_failed"])
    return ({**entry, "kept": kept_ids} if kept_ids else entry), []


def _save_fix(engine: Any, proposal_id: str, tryout: dict[str, Any], body_md: str, checked: bool) -> bool:
    """Release B: the draft's new text, whether it is ``checked`` (the
    "no client names … figures" line, ``skills/learning._with_checked``) and
    its tryout, in ONE write while the draft still waits. BLOCKING."""
    from ..skills.learning import _with_checked
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        if row is None or row.status != "pending":
            return False
        row.body_md = body_md
        row.evidence_json = _with_checked(str(row.evidence_json or ""), bool(checked))
        row.tryout_json = json.dumps(tryout)
        db.add(row)
        db.commit()
        return True


def _checked_now(prop: Any) -> bool:
    from ..learning import repeats

    return bool(repeats.load_evidence(getattr(prop, "evidence_json", "")).get("checked"))


async def _tryout_fix(platform: Any, job: dict[str, Any], prop: Any, ref: Any, tryout: dict[str, Any],
                      attempts: list[dict[str, Any]], check: Any, complete: Any,
                      extra: dict[str, Any]) -> "list[dict[str, Any]] | dict[str, Any] | None":
    """Release B, after a version was tried: ``None`` = stop here (the draft
    is shown as it scored); a list = the NEW version's (empty) attempts, the
    draft fixed and saved; a dict = the night's entry (stopped or refused,
    the tryout saved to carry on). A fix that did worse than the version
    before is dropped and the earlier text put back. The fixing call is
    counted before it is made, on the draft's own model."""
    from ..skills import draft_check
    from ..skills import tryout as T

    engine = platform.engine
    earlier = T.versions(tryout)
    if isinstance(tryout.get("dropped"), dict):
        return None  # a fix did worse: no further fix (whatever night it is)
    if "step" in tryout and earlier and T.did_worse(attempts, earlier[-1].get("attempts")):
        prev = earlier.pop()
        back = [a for a in prev.get("attempts") or [] if isinstance(a, dict)]
        dropped = {**tryout, "dropped": {"step": tryout.get("step"), "attempts": attempts},
                   "versions": earlier, "attempts": back, "state": T.TRIED, "at": utcnow().isoformat()}
        if "step" in prev and prev["step"] is not None:
            dropped["step"] = prev["step"]
        else:
            dropped.pop("step", None)
        body = str(prev.get("body_md") or "")
        # ONE write: the earlier text back AND the tryout finished, so a
        # night that dies here never makes another fix.
        if not await asyncio.to_thread(_save_fix, engine, prop.id, dropped, body, bool(prev.get("checked"))):
            return {**_entry(job, NOTHING, WHY_TRYOUT_ANSWERED), **extra}
        tryout.clear()
        tryout.update(dropped)
        prop.body_md = body
        return None
    miss = T.first_missed(attempts)
    if miss is None or T.fixes_made(tryout) >= T.MAX_FIXES:
        return None
    if not await asyncio.to_thread(_still_waits, engine, prop.id):
        return {**_entry(job, NOTHING, WHY_TRYOUT_ANSWERED), **extra}
    stop = _tryout_stop(platform)
    if stop:
        await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
        return {**_entry(job, NOTHING, stop), **extra}
    refused = await check()  # the fixing call, counted first
    if refused:
        await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
        return {**_entry(job, REFUSED, refused), **extra}
    steps, raw, reply = await asyncio.to_thread(T.attempt_record, engine, str(miss.get("session") or ""))
    before = str(prop.body_md or "")
    prompt = await asyncio.to_thread(T.fix_prompt, ref, before, str(miss.get("missed") or ""), steps, reply)
    try:
        answer = await asyncio.wait_for(complete(T.FIX_SYSTEM, prompt), T.FIX_TIMEOUT_S)
    except (_Stopped, _Refused):
        raise
    except Exception:  # noqa: BLE001 - a fix that failed is no fix (incl. a timeout)
        log.info("night review: a tryout's fixing call failed", exc_info=True)
        answer = ""
    got: Any = T.apply_fix(before, answer) if answer else "unreadable"
    clean = False
    if not isinstance(got, str):
        new_md, _step = got
        added = draft_check.new_lines(new_md, before)
        if await asyncio.to_thread(T.leaks_result, added, ref):
            got = "leaks"
        else:
            verdict = await asyncio.to_thread(draft_check.check, engine, new_md, [*ref.raw, *raw], before=before)
            if verdict.refused:
                got = "refused"
            # The rest of the draft was checked when it was written; what the
            # fix ADDED is checked against everything the fixer was shown.
            clean = _checked_now(prop) and await asyncio.to_thread(_added_clean, engine, added, [*ref.raw, *raw])
    if isinstance(got, str):
        tryout["fix_failed"] = got  # the night's record; the card shows the score as it is
        return None
    new_md, step = got
    version: dict[str, Any] = {"attempts": attempts, "body_md": before, "checked": _checked_now(prop)}
    if "step" in tryout:
        version["step"] = tryout["step"]
    # Built on a COPY: the record changes only once the fix is saved.
    fixed = {**tryout, "versions": [*earlier, version], "attempts": [], "step": int(step),
             "base": int(tryout.get("base") or 0) + len(attempts)}
    fixed.pop("fix_failed", None)
    if not await asyncio.to_thread(_save_fix, engine, prop.id, fixed, new_md, clean):
        return {**_entry(job, NOTHING, WHY_TRYOUT_ANSWERED), **extra}
    tryout.clear()
    tryout.update(fixed)
    prop.body_md = new_md
    prop.evidence_json = await asyncio.to_thread(_evidence_of, engine, prop.id)
    return tryout["attempts"]


def _status_of(engine: Any, proposal_id: str) -> str:
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        return str(getattr(row, "status", "") or "")


def _still_waits(engine: Any, proposal_id: str) -> bool:
    """Is the draft still waiting for the owner? BLOCKING."""
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        return row is not None and row.status == "pending"


def _added_clean(engine: Any, added: str, record: list[str]) -> bool:
    """No figure of ``record``, no client name and nothing secret-shaped in
    the text a fix ADDED (``skills/draft_check``). BLOCKING."""
    from ..skills import draft_check as D

    return (D.is_clean(added, record) and not D.secret_shaped(added)
            and not D.client_named_any_case(engine, added))


def _evidence_of(engine: Any, proposal_id: str) -> str:
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        return str(getattr(row, "evidence_json", "") or "")


def _clear_attempts(tryout: dict[str, Any]) -> None:
    """Drop a version's tries IN PLACE (the caller holds the same list)."""
    got = tryout.get("attempts")
    if isinstance(got, list):
        got.clear()
    else:
        tryout["attempts"] = []


async def _taught_try_job(platform: Any, job: dict[str, Any], prop: Any, ref: Any,
                          tryout: dict[str, Any], night: str = "") -> "dict[str, Any] | None":
    """Release D1 (T1): a draft the owner TAUGHT is tried on their own model
    when one is connected (``skills/own_model.pick``), free and Local only,
    so the work moves off the subscription it came from; its judging stays on
    the work's own model (T2). Kept on the tryout (``on``) so a night cut off
    carries on on the same model. None = tried as release A does."""
    from ..learning import repeats
    from ..skills import own_model as OM
    from ..skills import teach as TT

    if not TT.taught_of(repeats.load_evidence(getattr(prop, "evidence_json", ""))):
        return None
    on = tryout.get("on") if isinstance(tryout.get("on"), dict) else None
    if on is not None and on.get("local") is False:
        # Release D3 review: a model off the owner's network is used only
        # while it is STILL the one they name and the night's budget allows
        # it; otherwise its tries are dropped (never a mixed count) and the
        # draft is tried afresh below.
        still = OM.chosen(platform) == (str(on.get("provider") or ""), str(on.get("model") or ""))
        refused = "" if not still else await asyncio.to_thread(
            B.may_spend, platform, provider=str(on.get("provider") or ""), model=str(on.get("model") or ""),
            account="", local_only=False, night=night)
        if not still or refused:
            tryout.pop("on", None)
            tryout.pop("on_words", None)
            _clear_attempts(tryout)
            on = None
    if on is None:
        from ..providers.local import is_local_provider

        if is_local_provider(ref.provider):
            return None  # the work already runs on the owner's own model
        if tryout.get("on_failed"):
            return None  # it did not answer before: tried on the work's own model
        # Release D3: the model the owner named in "Move taught work to",
        # else their own model (D1).
        got = await asyncio.to_thread(OM.target, platform, not_this=(ref.provider, ref.model),
                                      local_only=bool(ref.local_only))
        if got is None:
            return None
        if not got["local"]:
            # Not on the owner's network: its steps are counted like any
            # model's, and the night's budget must allow it; refused, the
            # owner's own model is still tried (D1), never skipped.
            refused = await asyncio.to_thread(
                B.may_spend, platform, provider=got["provider"], model=got["model"], account="",
                local_only=False, night=night)
            if refused:
                own = await asyncio.to_thread(OM.pick, platform, not_this=(ref.provider, ref.model))
                if own is None:
                    return None
                got = {"provider": own[0], "model": own[1], "local": True,
                       "place": await asyncio.to_thread(OM.place_words, platform, *own)}
        # Every try of this draft from now on is on this model: earlier tries
        # (on the work's own model, a night it could not be used) are dropped.
        _clear_attempts(tryout)
        on = {"provider": got["provider"], "model": got["model"], "place": got["place"], "local": got["local"],
              "match": OM.match_tokens(ref.words)}
        tryout["on"] = on
        tryout["on_words"] = " ".join(x for x in (got["model"], got["place"]) if x)
    local = on.get("local", True) is not False
    return {**job, "provider": str(on.get("provider") or ""), "model": str(on.get("model") or ""),
            "account": "", "local_only": local or bool(ref.local_only), "free": local}


async def _tryout_version(platform: Any, job: dict[str, Any], prop: Any, ref: Any, tryout: dict[str, Any],
                          attempts: list[dict[str, Any]], check: Any, complete: Any, cap: int, night: str,
                          extra: dict[str, Any], *,
                          try_job: "dict[str, Any] | None" = None
                          ) -> "tuple[list[dict[str, Any]], dict[str, Any] | None]":
    """Try the draft's CURRENT text until its version has ``ATTEMPTS``
    tries. ``(attempts, None)`` when done; ``(attempts, entry)`` when the
    night stops first (saved, carried on the next night)."""
    from ..skills import tryout as T

    engine = platform.engine
    home = platform.config.home
    while len(attempts) < T.ATTEMPTS:
        # Numbered on across versions (release B), so each try has its own
        # rehearsal and copy.
        n = int(tryout.get("base") or 0) + len(attempts) + 1
        stop = _tryout_stop(platform)
        if stop:
            await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
            return attempts, {**_entry(job, NOTHING, stop), **extra}
        if not await asyncio.to_thread(_still_waits, engine, prop.id):
            return attempts, {**_entry(job, NOTHING, WHY_TRYOUT_ANSWERED), **extra}
        refused = await check()  # the judging call, counted first
        free = bool(try_job and try_job.get("free"))
        left = OWN_MAX_STEPS if free else cap - await asyncio.to_thread(B.requests_tonight, home, night)
        if not refused and left < 1:
            refused = B.WHY_CAP.format(cap=cap)
        if refused:
            await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
            return attempts, {**_entry(job, REFUSED, refused), **extra}
        folder = T.attempt_folder(home, prop.id, n)
        try:
            words, _mapping = await asyncio.to_thread(T.practice_copy, ref, folder)
            before = await asyncio.to_thread(T.snapshot, folder)
            try:
                sid, finished, reply, steps = await _tryout_attempt(
                    platform, ref, prop, n, words, folder, try_job or job, left)
            except _Refused as exc:
                await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
                return attempts, {**_entry(job, REFUSED, str(exc)), **extra}
            for _ in range(0 if free else max(0, steps)):  # every model step the run made (free: local)
                await asyncio.to_thread(B.count, home, night)
            if not finished and steps == 0:
                # The model never answered (down, signed out): not the
                # draft's fault, so the try counts neither way, nothing is
                # "fixed" for it, and it runs again another night. Release
                # D1: the owner's own model did not answer, so a taught
                # draft's tries go back to the work's own model (and say so).
                if free:
                    failed = tryout.pop("on", None)
                    tryout.pop("on_words", None)
                    tryout["on_failed"] = {k: (failed or {}).get(k, "") for k in ("provider", "model")}
                    attempts.clear()  # never a count mixed from two models
                await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
                return attempts, {**_entry(job, REFUSED, WHY_OWN_TRY_NO_ANSWER if free else WHY_TRYOUT_NO_ANSWER),
                                  **extra}
            if not finished and steps >= left and not free:
                # The night's limit cut the try short: not the draft's
                # fault, so it is counted neither way and runs again.
                await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
                return attempts, {**_entry(job, REFUSED, B.WHY_CAP.format(cap=cap)), **extra}
            row = await _judge_try(engine, ref, n, sid, finished, reply, folder, before, complete)
        finally:
            await asyncio.to_thread(T.remove, home, prop.id, n)
        attempts.append(row)
        await asyncio.to_thread(_save_tryout, engine, prop.id, tryout)
    return attempts, None


async def _judge_try(engine: Any, ref: Any, n: int, sid: str, finished: bool, reply: str, folder: Any,
                     before: Any, complete: Any) -> dict[str, Any]:
    """One try's row: the code checks first, then ONE judging call on the
    work's own model (already counted). Shared by the draft's tries and the
    owner's own model's (release C)."""
    from ..skills import tryout as T

    room_broke = False
    if getattr(ref, "room", ""):
        # Release D2: nothing the room left in the copy is followed out of it.
        await asyncio.to_thread(T.strip_links, Path(folder))
        room_broke = T.room_failed(T.rehearsal_id(str(getattr(ref, "_pid", "") or ""), n)) if \
            getattr(ref, "_pid", "") else False
    written = await asyncio.to_thread(T.changed_files, folder, before)
    ok, short = T.code_checks(ref, finished=finished, written=written)
    if ok and getattr(ref, "room", "") and getattr(ref, "check", "") and not room_broke:
        # Release D2: the work's own last command, again, in the room.
        ok, short, room_broke = await asyncio.to_thread(T.run_check, ref, folder)
    row: dict[str, Any] = {"n": n, "session": sid, "finished": finished, "code_ok": ok,
                           "matched": False, "missed": short, "judged": True}
    if room_broke:
        # The sealed room itself failed (the engine stopped mid-night): never
        # blamed on the skill; the try counts neither way.
        row.update(judged=False, room_failed=True, missed="")
        return row
    if not ok and await asyncio.to_thread(T.held_inside, engine, sid, folder):
        # A file write the copy could not let through was held: the copy
        # cannot show whether the skill works, so the try counts neither way
        # (never blamed on the skill).
        row.update(judged=False, held=True, missed="")
    if ok:
        prompt = await asyncio.to_thread(T.judge_prompt, ref, ref.words, reply, written, folder)
        try:
            row["matched"], row["missed"] = await asyncio.wait_for(T.judge(complete, prompt), T.JUDGE_TIMEOUT_S)
        except (asyncio.TimeoutError, TimeoutError):
            row["judged"] = False  # never a guess: not counted either way
        except (_Stopped, _Refused):
            raise
        except Exception:  # noqa: BLE001 - a judge that failed decides nothing
            log.info("night review: a tryout's judging failed", exc_info=True)
            row["judged"] = False
    return row


#: Release C: the most model steps one try on the owner's own model may take
#: (free and local, so not counted against the night's limit; bounded anyway).
OWN_MAX_STEPS = 30
WHY_OWN_NO_ANSWER = "no_answer"


def _save_own(engine: Any, proposal_id: str, tryout: dict[str, Any]) -> bool:
    """Release C: keep the tryout on its draft while it waits OR after the
    owner added it (the own-model offer is made for an added skill).
    BLOCKING."""
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        row = db.get(P, proposal_id)
        if row is None or row.status not in ("pending", "approved"):
            return False
        row.tryout_json = json.dumps(tryout)
        db.add(row)
        db.commit()
        return True


async def _tryout_own(platform: Any, job: dict[str, Any], prop: Any, ref: Any, tryout: dict[str, Any],
                      check: Any, complete: Any, extra: dict[str, Any]) -> "dict[str, Any] | None":
    """Release C, after the draft did the job every time on the work's own
    model: try it ``ATTEMPTS`` times on the OWNER'S OWN model
    (``skills/own_model.pick``: a model on this PC or their network, never a
    cloud one; none when the work's model already is one). Its steps are
    free and local, so they are not counted against the night's limit; each
    try's judging call on the work's own model IS counted. A model that does
    not answer ends its tries (no offer). None when done; an entry when the
    night stops first (saved, carried on)."""
    from ..providers.local import is_local_provider
    from ..skills import own_model as OM
    from ..skills import tryout as T

    engine = platform.engine
    home = platform.config.home
    own = tryout.get("own") if isinstance(tryout.get("own"), dict) else None
    if own is None:
        if is_local_provider(ref.provider):
            return None  # the work already ran on the owner's own model
        got = await asyncio.to_thread(OM.pick, platform, not_this=(ref.provider, ref.model))
        if got is None:
            return None
        place = await asyncio.to_thread(OM.place_words, platform, got[0], got[1])
        own = {"provider": got[0], "model": got[1], "place": place, "attempts": [], "state": T.TRYING,
               # The words a later message is compared with (the repeat rule).
               "match": OM.match_tokens(ref.words)}
        tryout["own"] = own
    if str(own.get("state") or "") != T.TRYING:
        return None
    attempts: list[dict[str, Any]] = [a for a in own.get("attempts") or [] if isinstance(a, dict)]
    own["attempts"] = attempts
    ojob = {**job, "provider": str(own.get("provider") or ""), "model": str(own.get("model") or ""),
            "account": "", "local_only": True}
    while len(attempts) < T.ATTEMPTS:
        n = int(tryout.get("base") or 0) + T.ATTEMPTS + len(attempts) + 1
        stop = _tryout_stop(platform)
        if stop:
            await asyncio.to_thread(_save_own, engine, prop.id, tryout)
            return {**_entry(job, NOTHING, stop), **extra}
        if await asyncio.to_thread(_status_of, engine, prop.id) not in ("pending", "approved"):
            return {**_entry(job, NOTHING, WHY_TRYOUT_ANSWERED), **extra}  # rejected: nothing more
        refused = await check()  # the judging call on the work's model, counted first
        if refused:
            await asyncio.to_thread(_save_own, engine, prop.id, tryout)
            return {**_entry(job, REFUSED, refused), **extra}
        folder = T.attempt_folder(home, prop.id, n)
        try:
            words, _mapping = await asyncio.to_thread(T.practice_copy, ref, folder)
            before = await asyncio.to_thread(T.snapshot, folder)
            try:
                sid, finished, reply, steps = await _tryout_attempt(
                    platform, ref, prop, n, words, folder, ojob, OWN_MAX_STEPS)
            except _Stopped:
                raise
            except Exception:  # noqa: BLE001 - e.g. Local only refused it: no offer, nothing blamed
                log.info("night review: a try on the owner's own model could not start", exc_info=True)
                sid, finished, reply, steps = "", False, "", 0
            if not finished and steps == 0:
                # The owner's model did not answer: no offer, nothing blamed.
                own.update(state=T.NOT_TRIED, why=WHY_OWN_NO_ANSWER)
                await asyncio.to_thread(_save_own, engine, prop.id, tryout)
                return None
            row = await _judge_try(engine, ref, n, sid, finished, reply, folder, before, complete)
        finally:
            await asyncio.to_thread(T.remove, home, prop.id, n)
        attempts.append(row)
        await asyncio.to_thread(_save_own, engine, prop.id, tryout)
    own["state"] = T.TRIED
    await asyncio.to_thread(_save_own, engine, prop.id, tryout)
    return None


#: 19-b: why the review made an offer to run a task by itself (the item's
#: own lines say the days, the tools and the rhythm).
OFFER_WHY = "Offered beside the skill draft written from the same chats."


async def _run_schedule_offer(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """19-b: an offer for each new chat skill draft whose tasks fell on a
    rhythm (``scheduling/offers.make_offers``). No model, nothing scheduled,
    nothing rehearsed."""
    from ..scheduling import offers as O

    # The scheduler's own zone, so "10am" on the card is 10am on the schedule.
    sched = getattr(platform, "scheduler", None)
    tz = getattr(getattr(sched, "scheduler", None), "timezone", None)
    made = await asyncio.to_thread(lambda: O.make_offers(platform, tz=tz))
    out = [{"kind": "schedule_offer", "ref": str(o.id), "why": OFFER_WHY} for o in made]
    return _entry(job, MADE if out else NOTHING), out


def _library_kind(row: Any) -> str:
    """The Improvements kind of a library row (``inbox/collect.library_item``)."""
    from ..harness.library_models import KIND_LAYER_EDIT

    return "session_edit" if str(getattr(row, "kind", "") or "") == KIND_LAYER_EDIT else "lesson"


async def _run_library(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """17-c: a coding session's stretch kept for later gets its reflection
    tonight (``harness/library.reflect``): the stretch is CLAIMED first
    (taken from the table and from memory, so it is never reflected on twice)
    and given back when nothing was sent because the budget or the account
    said no, or the pass stopped; a reflection that ran (minted or not) uses
    it up, as the idle wait's does. ONE request, checked by the night budget
    right before it is sent, with the session's own model, account and
    Local only reading; no ``library.proposal`` of its own (the night's one
    notice says it)."""
    from ..harness import library as L

    engine = platform.engine
    tid = str(job["target"])
    if L.reflecting_now(tid):
        return {**_entry(job, NOTHING, WHY_LIBRARY_RUNNING), "asked": False}, []
    turns = await asyncio.to_thread(L.take_waiting, engine, tid)
    if not turns:
        return {**_entry(job, NOTHING), "asked": False}, []
    L.drop_noted(tid, turns)
    home = getattr(getattr(platform, "config", None), "home", None)
    refused = {"why": ""}

    async def before_call(*, provider: str, model: str, account: str = "", local_only: bool = False) -> str:
        why = await asyncio.to_thread(
            B.may_spend, platform, provider=provider, model=model, account=account,
            local_only=bool(local_only), night=night,
        )
        if not why:
            await asyncio.to_thread(B.count, home, night)
        refused["why"] = why
        return why

    settled = False
    try:
        out = await L.reflect(platform, tid, turns, before_call=before_call, announce=False)
        if refused["why"] or (not out.sent and L._retry_later(out.reason)):
            # Nothing was sent: it waits for a night the account has room.
            return {**_entry(job, REFUSED, refused["why"] or out.reason), "asked": False}, []
        settled = True
        made = [{"kind": _library_kind(r), "ref": str(r.id), "why": WHY_LIBRARY} for r in out.minted]
        if made:
            return _entry(job, MADE), made
        return {**_entry(job, NOTHING, out.reason), "asked": bool(out.sent)}, []
    finally:
        if not settled:
            try:
                await asyncio.to_thread(L.keep_waiting, engine, tid, turns)
            except Exception:  # noqa: BLE001 — logged; nothing was spent on it
                log.warning("night review: a kept coding-session stretch could not be given back", exc_info=True)


def tidy_up_task(plan: "dict[str, Any] | None") -> str:
    """The night's tidy-up prompt: :data:`TIDY_UP_NOTE`, then the memory
    review's own (the steward's plan, with how to file a suggestion)."""
    from ..daemon.routes import memory_review as MR

    return TIDY_UP_NOTE + "\n\n" + MR.review_task(plan)


def tidy_up_definition() -> Any:
    """The night's tidy-up run's definition: a reviewer whose roster is
    :data:`TIDY_UP_TOOLS` and nothing else."""
    from ..agents.types import AgentDefinition, AgentType, get_agent_definition

    base = get_agent_definition(AgentType.REVIEWER)
    return AgentDefinition(type=AgentType.REVIEWER, system_prompt=base.system_prompt, tools=list(TIDY_UP_TOOLS))


async def _run_memory_review(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """17-c: the weekly memory tidy-up: the steward's plan, read over the
    memory review's own prompt (``routes/memory_review.review_task``), run
    SUGGEST-ONLY (:func:`tidy_up_definition`: no tool that writes memory;
    :data:`TIDY_UP_NOTE`). It does not move the memory review's review
    point (the steward's record is not written), so the facts in those
    conversations still wait for a memory review the owner starts. An agent
    run, so its model is asked of the night budget BEFORE it starts and it
    is counted as ONE request; it runs pinned to that model (a model hold:
    no failover, no other provider), as background work, Local only when it
    reads Local only work, and is stopped with the pass (Emergency stop, the
    time limit). Its suggestions are the ones it filed that still wait."""
    from ..agents.types import AgentType
    from ..core.models import Session
    from ..daemon.routes import memory_review as MR
    from ..memory.proposals import MemoryProposalRecord
    from ..providers import egress as _egress
    from ..providers import hold as _hold

    orchestrator = getattr(platform, "orchestrator", None)
    steward = MR.steward_of(platform)
    if orchestrator is None or steward is None:
        return {**_entry(job, NOTHING, WHY_NO_MEMORY_REVIEW), "asked": False}, []
    refused = await _gate(platform, job, night)()
    if refused:
        return _entry(job, REFUSED, refused), []
    plan = job.get("plan") or {}
    # 17-c review: created inside the pass's ``background("night_review")``
    # (:func:`_run`), the run is stamped background work
    # (``Orchestrator.create_session``): its outcome reaches no destination
    # (``comm/notifier.is_background_run``); the night's one notice says
    # what it made.
    options = {"local_only": True} if job.get("local_only") else None
    try:
        session = await orchestrator.create_session(
            tidy_up_task(plan), agent_type=AgentType.REVIEWER, provider=job["provider"],
            model=job["model"] or None, origin=MEMORY_ORIGIN, options=options,
        )
    except Exception as exc:  # noqa: BLE001 — refused at the door: a reason, never a crash
        if _egress.refusal_of(exc) is not None:
            return _entry(job, REFUSED, B.WHY_LOCAL.format(name=B._name(job["provider"], platform))), []
        if _stopped(getattr(platform, "config", None)):
            raise _Stopped(SKIP_STOPPED) from None
        log.info("night review: the memory tidy-up could not start", exc_info=True)
        return {**_entry(job, NOTHING, WHY_FAILED), "asked": False}, []
    # The run's context: pinned to the budget's model (created inside it, so
    # the run's task carries it), and the pass's background mark.
    token = _hold.set_hold(job["provider"], job["model"])
    try:
        run = asyncio.ensure_future(_tidy_up(orchestrator, session.id))
    finally:
        _hold.reset_hold(token)
    try:
        orchestrator.register_running(session.id, run)
    except Exception:  # noqa: BLE001 — the pass still stops it
        log.debug("night review: the memory tidy-up could not be registered", exc_info=True)
    try:
        await asyncio.wait({run})
    except asyncio.CancelledError:
        # The pass stopped (Emergency stop, its time limit, a shutdown): the
        # run stops with it; a run stopped midway records nothing.
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        raise

    def filed() -> tuple[list[str], str]:
        with session_scope(platform.engine) as db:
            ids = [str(i) for i in db.exec(
                select(MemoryProposalRecord.id).where(
                    MemoryProposalRecord.run_id == session.id, MemoryProposalRecord.status == "pending")
            )]
            row = db.get(Session, session.id)
            status = str(getattr(getattr(row, "status", ""), "value", getattr(row, "status", "")) or "")
        return ids, status

    ids, status = await asyncio.to_thread(filed)
    made = [{"kind": "memory", "ref": i, "why": job["why"]} for i in ids]
    # ``asked``: the run was started (what makes the tidy-up weekly).
    if made:
        return {**_entry(job, MADE), "asked": True}, made
    return {**_entry(job, NOTHING, "" if status == "completed" else WHY_FAILED), "asked": True}, []


async def _tidy_up(orchestrator: Any, session_id: str) -> Any:
    """Run the tidy-up session with its suggest-only definition. NEVER
    raises but a cancel (the pass stopped). Records nothing in the memory
    review's own record (its review point stays where it was)."""
    try:
        return await orchestrator.run_session(session_id, tidy_up_definition())
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — a failed run is a failed entry, not a crash
        log.info("night review: the memory tidy-up failed", exc_info=True)
        return None


async def _arm_account(platform: Any, job: dict[str, Any]) -> Any:
    """The account pin for the work's own account (``iron_proxy.choice.
    pin_for``), or None with no account. RAISES ``_Refused`` when that
    account cannot be used now (never another login)."""
    account = str(job.get("account") or "").strip()
    if not account:
        return None
    from ..iron_proxy import choice as _choice
    from ..iron_proxy.pin import set_pin

    pin, why = await asyncio.to_thread(
        _choice.pin_for, platform, _choice.clean(account), job["provider"], job["model"], who="agent",
    )
    if pin is None:
        raise _Refused(why or "its account cannot be used now")
    return set_pin(pin)


def _disarm(token: Any) -> None:
    if token is None:
        return
    try:
        from ..iron_proxy.pin import reset_pin

        reset_pin(token)
    except Exception:  # noqa: BLE001
        pass


_RUNNERS: dict[str, Callable[[Any, dict[str, Any], str], Awaitable[tuple[dict[str, Any], list]]]] = {
    "tool_failures": _run_tool_failures,
    # 21-a: no model.
    "self_fix": _run_self_fix,
    "coach": _run_coach,
    "skill": _run_skill,
    # 19-a: a chat candidate is drafted by the same runner (the skill
    # learner reads its chats; the job carries the newest chat's model).
    "repeat": _run_skill,
    # The skill tryouts plan, release A.
    "tryout": _run_tryout,
    # 19-b: no model.
    "schedule_offer": _run_schedule_offer,
    # 17-c
    "library": _run_library,
    "memory_review": _run_memory_review,
}
assert set(_RUNNERS) == {name for name, _ in PROPOSERS}


#: The suggestion makers with a time limit of their own (else
#: :data:`CALL_TIMEOUT_S`).
_TIMEOUTS: dict[str, float] = {
    "tryout": TRYOUT_TIMEOUT_S,
    "library": LIBRARY_TIMEOUT_S,
    "memory_review": MEMORY_REVIEW_TIMEOUT_S,
}


async def _run(platform: Any, job: dict[str, Any], night: str) -> tuple[dict[str, Any], list]:
    """One suggestion maker, bounded, as background work. Never raises
    (except a cancel and an Emergency stop, which ends the pass)."""
    from ..providers.background_call import background

    runner = _RUNNERS.get(job["proposer"])
    if runner is None:
        return _entry(job, NOTHING), []
    try:
        with background("night_review"):
            return await _bounded(platform, runner(platform, job, night),
                                  timeout=_TIMEOUTS.get(str(job["proposer"])))
    except (asyncio.CancelledError, _Stopped):
        raise
    except TimeoutError:
        return _entry(job, NOTHING, WHY_TIMEOUT), []
    except Exception:  # noqa: BLE001 — one suggestion maker never breaks the night
        log.warning("night review: %s failed", job["key"], exc_info=True)
        return _entry(job, NOTHING, WHY_FAILED), []


# --------------------------------------------------------------------------- #
# the notice
# --------------------------------------------------------------------------- #
def notice_title(made: int) -> str:
    """The bell's row, the tray's notice: "3 suggestions from yesterday's
    review" (never a suggestion's own words)."""
    n = int(made)
    return f"{n} suggestion{'' if n == 1 else 's'} from yesterday's review"


NOTICE_BODY = "Accept or decline each one on Improvements."


def worse_body(worse: int) -> str:
    """18-b: the body of a notice that tells only of changes that may be
    making things worse."""
    return "Undo it or keep it on Improvements." if int(worse) == 1 else "Undo or keep each one on Improvements."


def notice_payload(night: str, made: list[dict[str, Any]], worse: int = 0, fixes: int = 0) -> dict[str, Any]:
    """The bell's row. 18-b (D-18.2): ``worse`` results of changes the owner
    accepted may be making things worse: the notice adds "1 change you
    accepted may be making things worse" (the count only, never which
    change); a night that made no suggestion and found one rings with that
    line as its title.

    21-b: ``fixes`` ready fixes to Iron Jarvis itself not named before: a
    notice that rings anyway names them ("A fix to Iron Jarvis itself is
    ready on its own branch."), the count only; they never make it ring (the
    night shift's own summary already rang for their night task)."""
    by_kind: dict[str, int] = {}
    for m in made:
        kind = str(m.get("kind") or "")
        if kind:
            by_kind[kind] = by_kind.get(kind, 0) + 1
    w = max(0, int(worse))
    if made:
        title = notice_title(len(made))
        body = f"{ML.worse_words(w)}. {NOTICE_BODY}" if w else NOTICE_BODY
    else:
        title, body = ML.worse_words(w), worse_body(w)
    out = {"night": night, "made": len(made), "worse": w, "by_kind": by_kind, "title": title, "body": body}
    f = max(0, int(fixes))
    if f and (made or w):
        from .self_fix import told_words

        out["body"] = f"{told_words(f)} {body}"
        out["fixes"] = f
    return out


def _worse_of(engine: Any, night: str) -> int:
    """18-b: how many of night ``night``'s worse results still warn; 0 when
    they cannot be read (said in the log: a suggestion's notice is never held
    back by them). BLOCKING."""
    try:
        from . import results as RS

        return RS.worse_of_night(engine, night)
    except Exception:  # noqa: BLE001
        log.warning("night review %s: the results that may be worse could not be read", night, exc_info=True)
        return 0


def _seen_worse(engine: Any, night: str) -> None:
    """18-b: night ``night``'s worse results were told. BLOCKING; never
    raises (only ``seen_at`` is lost)."""
    try:
        from . import results as RS

        RS.mark_seen(engine, night)
    except Exception:  # noqa: BLE001
        log.warning("night review %s: the results it told could not be marked seen", night, exc_info=True)


def _assign_worse(engine: Any, night: str, at: datetime) -> None:
    """18-b: at the end of night ``night``'s pass, the worse results no
    night told yet become this night's to tell (``results.assign_worse``).
    BLOCKING; never raises (the next night tries)."""
    try:
        from . import results as RS

        RS.assign_worse(engine, night, now=_utc(at))
    except Exception:  # noqa: BLE001
        log.warning("night review %s: the results that may be worse could not be taken on", night, exc_info=True)


def _to_tell(engine: Any, night: str) -> "tuple[list[dict[str, Any]], int] | None":
    """``(the night's made suggestions, how many of its worse results still
    warn)`` when its notice is still owed and has something to say."""
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is None or row.state not in (DONE, SKIPPED) or row.notified_at is not None:
            return None
        made = _loads(row.made_json)
    worse = _worse_of(engine, night)
    return (made, worse) if made or worse else None


def _claim(engine: Any, night: str) -> bool:
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(NightReviewRecord)  # type: ignore[call-overload]
            .where(NightReviewRecord.night == night, NightReviewRecord.notified_at.is_(None))  # type: ignore[union-attr]
            .values(notified_at=utcnow())
        )
        db.commit()
        return bool(getattr(res, "rowcount", 0))


def _release(engine: Any, night: str) -> None:
    from sqlalchemy import update

    try:
        with session_scope(engine) as db:
            db.exec(
                update(NightReviewRecord)  # type: ignore[call-overload]
                .where(NightReviewRecord.night == night).values(notified_at=None)
            )
            db.commit()
    except Exception:  # noqa: BLE001
        log.warning("night review %s: its notice could not be given back", night, exc_info=True)


def _stamp(engine: Any, night: str, **values: Any) -> int:
    """Set ``values`` on night ``night``'s row where each is still unset (a
    compare-and-set per column); how many rows changed. BLOCKING."""
    from sqlalchemy import update

    stmt = update(NightReviewRecord).where(NightReviewRecord.night == night)  # type: ignore[call-overload]
    for column in values:
        stmt = stmt.where(getattr(NightReviewRecord, column).is_(None))
    with session_scope(engine) as db:
        res = db.exec(stmt.values(**values))
        db.commit()
        return int(getattr(res, "rowcount", 0) or 0)


#: 17-b: destinations that are not a phone: the in-app test log ("mock",
#: only there while no real destination is set up) and the daemon's log.
_NOT_A_PHONE = frozenset({"mock", "console"})


def phone_destinations(notifier: Any) -> dict[str, list[dict[str, str]]]:
    """17-b (D-17.3; master plan: "Anything to the phone: only kinds you
    turned on; the service is named"): where the night review's phone
    message goes, ``{"to": [{name, service}], "left_out": [{name,
    service}]}``. Every destination but "This PC" (the bell and the tray say
    it there) and the in-app test log; one the owner limited to chosen
    alerts (its ``events`` list, the Notifications page's boxes) is LEFT OUT
    unless it chose this kind. The send and the Notifications card read this
    ONE list. Never raises."""
    out: dict[str, list[dict[str, str]]] = {"to": [], "left_out": []}
    if notifier is None:
        return out
    try:
        from ..core.events import EventType

        for name in notifier.without_desktop(notifier.channels()):
            ch = notifier.get(name)
            service = str(getattr(ch, "name", "") or "")
            if ch is None or service in _NOT_A_PHONE:
                continue
            row = {"name": str(name), "service": service}
            events = (getattr(ch, "config", None) or {}).get("events") or []
            chose = not events or EventType.IMPROVEMENT_NIGHT_REVIEW in events
            out["to" if chose else "left_out"].append(row)
    except Exception:  # noqa: BLE001 — a config quirk sends nothing
        log.warning("night review: the phone's destinations could not be read", exc_info=True)
        return {"to": [], "left_out": []}
    return out


def _phone_due(engine: Any, night: str) -> tuple[int, int]:
    """``(how many of night ``night``'s suggestions still wait, how many of
    its worse results still warn)`` (18-b), when its phone moment is still
    open and the night was told (rang, or claimed with the bell switch off);
    ``(0, 0)`` otherwise. BLOCKING."""
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        if (row is None or row.state not in (DONE, SKIPPED) or row.notified_at is None
                or row.phoned_at is not None):
            return 0, 0
        made = _loads(row.made_json)
    return (_still_waiting(engine, made) if made else 0), _worse_of(engine, night)


async def phone_once(platform: Any, night: str) -> bool:
    """17-b (D-17.3): night ``night``'s ONE phone message, "Iron Jarvis has 3
    suggestions from last night.", sent THE MORNING AFTER: the caller is the
    first look after the night's window closed (:func:`review_pass`), never
    a pass inside it. Due only once the night was told (:func:`announce_once`
    rang it, or claimed it with the bell switch off) and while some of its
    suggestions still wait; then the moment is claimed FIRST
    (``phoned_at``, a compare-and-set: two processes never send twice) and
    taken whatever the switch says, so turning the switch on later in the
    day sends nothing for that night. Sent only with ``night_review_phone``
    on, to :func:`phone_destinations`. True when it was sent. Never raises.

    18-b (D-18.2): the message carries one more line when changes the owner
    accepted may be making things worse ("1 change you accepted may be
    making things worse", the count only), and a night with only that sends
    that line alone, under the same switch and the same one moment."""
    engine = platform.engine
    try:
        waiting, worse = await asyncio.to_thread(_phone_due, engine, night)
        if waiting <= 0 and worse <= 0:
            return False
        if not await asyncio.to_thread(_stamp, engine, night, phoned_at=utcnow()):
            return False
        if getattr(platform.config, "night_review_phone", False) is not True:
            return False
        notifier = getattr(platform, "notifier", None)
        targets = [d["name"] for d in phone_destinations(notifier)["to"]]
        if not targets:
            return False
        await asyncio.to_thread(notifier.notify, ML.phone_words(waiting, worse), targets)
        return True
    except Exception:  # noqa: BLE001 — a destination never breaks the night
        log.warning("night review %s: the phone message could not be sent", night, exc_info=True)
        return False


async def announce_once(platform: Any, night: str) -> bool:
    """Ring night ``night``'s ONE bell row, if it made something and was not
    told yet: the claim is written FIRST, and given back when the publish
    fails (the next pass tries again). With ``night_review_notice`` off the
    night is marked told and nothing rings. 17-b: a row that rang stamps
    ``rang_at`` (the chat line shows only for it). The phone's message is
    NOT sent here (a night told inside its window would buzz the phone that
    evening): :func:`phone_once`, the morning after. Never raises.

    18-b: the notice also tells the results of accepted changes that may be
    making things worse that this night took on (:func:`_assign_worse`); a
    night with only those rings too, with that line as its title. Once told
    (rung, or claimed with the bell off) they are marked seen."""
    from ..core.events import EventType

    engine = platform.engine
    try:
        told = await asyncio.to_thread(_to_tell, engine, night)
        if not told:
            return False
        made, worse = told
        if not await asyncio.to_thread(_claim, engine, night):
            return False
        rang = False
        if getattr(platform.config, "night_review_notice", True) is not False:
            bus = getattr(platform, "event_bus", None)
            if bus is None:
                await asyncio.to_thread(_release, engine, night)
                return False
            # 21-b: ready fixes to Iron Jarvis itself are named in a notice
            # that rings anyway (once each), never a ring of their own.
            from . import self_fix as SF

            fixes = await asyncio.to_thread(SF.ready_untold, engine)
            try:
                await bus.publish(EventType.IMPROVEMENT_NIGHT_REVIEW,
                                  notice_payload(night, made, worse, fixes=len(fixes)), session_id=None)
            except Exception:  # noqa: BLE001 — the night's record stands; the next pass rings
                log.warning("night review %s: the notice could not be sent yet", night, exc_info=True)
                await asyncio.to_thread(_release, engine, night)
                return False
            rang = True
            if fixes:
                await asyncio.to_thread(SF.mark_told, engine, fixes, night)
            try:
                await asyncio.to_thread(_stamp, engine, night, rang_at=utcnow())
            except Exception:  # noqa: BLE001 — the bell rang; only the chat line is lost
                log.warning("night review %s: the ring could not be recorded", night, exc_info=True)
        if worse:
            await asyncio.to_thread(_seen_worse, engine, night)
        return rang
    except Exception:  # noqa: BLE001
        log.warning("night review %s: the notice failed", night, exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# 17-b: the morning line under the next chat reply (BLOCKING)
# --------------------------------------------------------------------------- #
def claim_line(engine: Any, config: Any, *, at: "datetime | None" = None,
               deadline: "float | None" = None) -> "dict[str, Any] | None":
    """The reply's ``review_line`` ``{night, made, href}`` for LAST night
    (:func:`last_night`), claimed for this one reply, or None. Only when:
    the bell switch (``night_review_notice``, this kind's stop answer) is on,
    the night's bell row RANG, the line was not told yet (not shown, the bell
    row not read), and some of its suggestions still wait (``made`` is how
    many). Claim first (a compare-and-set on ``line_shown_at``): two lanes,
    two windows or two processes never show it twice. Past ``deadline``
    (``time.monotonic``) it claims nothing: the reply went out without it.
    BLOCKING; raises when the record cannot be read (the caller says
    nothing)."""
    if getattr(config, "night_review_notice", True) is False:
        return None
    row = last_night(engine, config, at or now_local())
    if row is None or row.rang_at is None or row.line_shown_at is not None or row.state not in (DONE, SKIPPED):
        return None
    made = _loads(row.made_json)
    waiting = _still_waiting(engine, made) if made else 0
    if waiting <= 0:
        return None
    if deadline is not None and time.monotonic() > deadline:
        return None
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(NightReviewRecord)  # type: ignore[call-overload]
            .where(NightReviewRecord.night == row.night,
                   NightReviewRecord.line_shown_at.is_(None))  # type: ignore[union-attr]
            .values(line_shown_at=utcnow())
        )
        if deadline is not None and time.monotonic() > deadline:
            # The write waited (a lock) past the reply: the reply went out
            # without the line, so the line is not used up.
            db.rollback()
            return None
        db.commit()
        if not getattr(res, "rowcount", 0):
            return None
    return ML.line_of(row.night, waiting)


def mark_line_seen(engine: Any, night: str) -> bool:
    """The bell row of night ``night`` was read on the dashboard: its chat
    line is used up too ("reading either clears both"). True when this read
    changed it. BLOCKING."""
    return _stamp(engine, str(night), line_shown_at=utcnow()) > 0


def _mark_told(engine: Any, night: str) -> None:
    """An ASKED pass ended the night and the owner read the answer where they
    asked: nothing more is owed (no bell row, no chat line, no phone).
    BLOCKING; never raises."""
    try:
        for column in ("notified_at", "line_shown_at", "phoned_at"):
            _stamp(engine, night, **{column: utcnow()})
    except Exception:  # noqa: BLE001
        log.warning("night review %s: could not be marked told", night, exc_info=True)


def _mark_asked(engine: Any, night: str) -> None:
    """An ASKED pass STOPPED before it finished (other work started,
    Emergency stop): what it made so far was in the answer. ``asked_at``
    keeps the loop from ending it, and so from ringing it, outside the window
    (:func:`_close_cut_off`) until it is asked again (which carries it on and
    marks it told) or the next night opens (which ends it, never rung: only
    the newest night rings). BLOCKING; never raises."""
    try:
        _stamp(engine, night, asked_at=utcnow())
    except Exception:  # noqa: BLE001
        log.warning("night review %s: could not be marked as asked", night, exc_info=True)


# --------------------------------------------------------------------------- #
# the pass and the loop
# --------------------------------------------------------------------------- #
async def _stop_reason(d: Any, at: datetime, asked: "Asked | None" = None, *, catch_up: bool = False) -> str:
    """Why the pass must stop before its next suggestion maker, read at
    ``at`` (the clock read again, never the pass's start): the setting,
    Emergency stop, the night window, idle. "" = carry on. An ASKED pass
    (17-b) reads Emergency stop and other work only. A CATCH-UP (17-c) reads
    its own hours instead of the window, and stops when the desktop app says
    the PC is in use again."""
    from ..harness import night as N

    config = d.platform.config
    if asked is None and not enabled(config):
        return STOP_OFF
    if _stopped(config):
        return SKIP_STOPPED
    if catch_up:
        if not catch_up_hours(config, at):
            return CATCH_UP_LATE
        seconds = pc_idle_seconds(d.platform, at)
        if seconds is not None and seconds < CATCH_UP_IDLE_S:
            return CATCH_UP_IN_USE
    elif asked is None and not N.window_open(config, at):
        return SKIP_WINDOW
    return await asyncio.to_thread(functools.partial(busy_reason, d, at, asked=asked))


#: The suggestion makers that send a model request, and the answers of
#: theirs that mean no request was ever going to be sent (the maker is not
#: there at all).
_ASKS_A_MODEL = frozenset({"coach", "skill", "repeat", "tryout", "library", "memory_review"})
_UNAVAILABLE = frozenset({WHY_NO_COACH, WHY_NO_SKILLS, WHY_NO_MEMORY_REVIEW})


def _would_ask(entry: dict[str, Any]) -> bool:
    """Was this entry a job that would have sent a model request? (A built-in
    or remote agent only named, the tool-failure scan and a maker that is not
    there send none.)"""
    if str(entry.get("proposer") or "") not in _ASKS_A_MODEL:
        return False
    if entry.get("asked") is False:  # a tryout with nothing to try sent nothing
        return False
    if entry.get("result") not in (MADE, NOTHING, REFUSED):
        return False
    return str(entry.get("reason") or "") not in _UNAVAILABLE


def _finish(ran: list[dict[str, Any]], made: list[dict[str, Any]]) -> tuple[str, str, bool]:
    """``(state, skipped_why, needs_you)`` for a pass that ran every job (a
    night cut off before its last job ends ``done``, :func:`_close_cut_off`).
    SKIPPED only by the record's contract (``improve/models``): it made
    nothing because EVERY request it would have sent was refused. A night
    where one agent was refused and another was reviewed (and the model found
    nothing to suggest) RAN: it is ``done``, and the refusal stays in
    ``ran_json`` with its reason."""
    if made:
        return DONE, "", False
    asked = [r for r in ran if _would_ask(r)]
    if not asked or any(r.get("result") != REFUSED for r in asked):
        return DONE, "", False
    refused = [str(r.get("reason") or "") for r in asked if r.get("reason")]
    if not refused:
        return DONE, "", False
    mine = [r for r in refused if B.needs_you(r)]
    return SKIPPED, (mine or refused)[0], bool(mine)


async def _refresh_results(engine: Any, at: datetime) -> None:
    """18-a (``improve/results.refresh``): make and measure the results of
    the changes the owner accepted, off the loop. Reads the records and
    writes its own tables only; never raises into the pass. What it could
    not read is kept as the last count (``results.last_check``): Improvements
    and chat name it, and the daily pass counts again and reports it on its
    health row (it covers the day only when every record was read)."""
    try:
        from . import results as RS

        got = await asyncio.to_thread(RS.refresh, engine, now=_utc(at))
        if got.get("unreadable"):
            log.warning("night review: results of %s could not be read", ", ".join(got["unreadable"]))
    except Exception:  # noqa: BLE001 — a result is never worth a failed night
        log.warning("night review: the results of accepted changes were not measured", exc_info=True)


async def review_pass(d: Any, *, now: "datetime | None" = None,
                      asked: "Asked | None" = None) -> "dict[str, Any] | None":
    """ONE look. None = the review is off or not answered yet (the loop then
    clears its health row). Otherwise what happened:
    ``{"skipped": why}`` (nothing ran), ``{"stopped": why, ...}`` (it began
    and stopped before it finished: the next pass carries on), or ``{"state",
    "night", "made", "requests"}``. A suggestion maker's own failure never
    raises; a record that cannot be READ does (the loop's health row).

    17-b, ``asked`` (:class:`Asked`): the owner asked for it now. It runs
    the night that last opened (:func:`night_of`) outside the window and
    whatever the setting says, through the same jobs and the same budget,
    and Emergency stop and OTHER work still hold it. A night it ends is
    marked told (:func:`_mark_told`) instead of rung; one it stops is
    stamped ``asked_at`` (:func:`_mark_asked`: it carries on when asked
    again, and the loop does not end or ring it outside the window).

    17-b, the phone: the first look after a night's window closed sends that
    night's one phone message (:func:`phone_once`), right after its bell row
    (:func:`announce_once`). A pass inside the window never does."""
    global _IN_PASS, _PASS_CLOCK
    platform = d.platform
    config = platform.config
    if asked is None and not enabled(config):
        # 17-c: no catch-up waits while the review is off (the desktop app
        # stops reporting the PC's idle time).
        _set_wanted(platform, False)
        return None
    if _stopped(config):
        _set_wanted(platform, False)
        return {"skipped": SKIP_STOPPED}
    # The clock is read again before each suggestion maker (the window may
    # close mid-pass); a test's fixed ``now`` stays fixed.
    clock: Callable[[], datetime] = (lambda: now) if now is not None else now_local
    _PASS_CLOCK = clock
    at = clock()
    from ..harness import night as N

    engine = platform.engine
    night = night_of(config, at)
    if not _IN_PASS:
        # A night whose window closed before its review finished ends here,
        # with what it ran (the next lines ring what it made). An asked pass
        # carries its own night on instead.
        await asyncio.to_thread(functools.partial(_close_cut_off, engine, config, at,
                                                  keep=night if asked is not None else ""))
    catch_up = False
    if asked is None and not N.window_open(config, at):
        # A notice still owed (the publish failed, or Iron Jarvis stopped
        # between the night's end and its notice) is rung the next morning:
        # one row read. 17-b: the phone's one message goes now, the morning
        # after (never from a pass inside the window).
        if _IN_PASS:
            return {"skipped": SKIP_WINDOW}
        await announce_once(platform, night)
        await phone_once(platform, night)
        # 17-c (D-17.2): a night no pass began in (the PC was off or asleep,
        # or every look in its window was held by work)
        # is caught up ONCE, now, after 30 idle minutes, never within 2
        # hours of the next opening.
        wait = await asyncio.to_thread(_catch_up_wait, d, at, night)
        if wait:
            return {"skipped": SKIP_WINDOW, "catch_up": wait}
        catch_up = True
        _restart_idle(platform)
    elif asked is None:
        _set_wanted(platform, False)
    if _IN_PASS:
        return {"skipped": SKIP_RUNNING}
    _IN_PASS = True
    home = getattr(config, "home", None)
    try:
        state = await asyncio.to_thread(_state_of, engine, night)
        if state in (DONE, SKIPPED):
            if asked is None:
                await announce_once(platform, night)
            return {"skipped": SKIP_DONE, "night": night}
        busy = await asyncio.to_thread(functools.partial(busy_reason, d, at, asked=asked))
        if busy:
            return {"skipped": busy, "night": night}
        prior = await asyncio.to_thread(functools.partial(_begin, engine, night, asked=asked is not None,
                                                          catch_up=catch_up))
        if prior is None:
            return {"skipped": SKIP_DONE, "night": night}
        ran: list[dict[str, Any]] = prior["ran"]
        made: list[dict[str, Any]] = prior["made"]
        start, end = period_of(config, at)
        try:
            jobs = await asyncio.to_thread(match, platform, start, end, night)
        except Exception:
            spent = await asyncio.to_thread(B.requests_tonight, home, night)
            await asyncio.to_thread(_save, engine, night, state=WAITING, ran=ran, made=made, requests=spent)
            raise
        done_keys = {str(r.get("key") or "") for r in ran}
        for job in jobs:
            if job["key"] in done_keys:
                continue
            stop = await _stop_reason(d, clock(), asked, catch_up=catch_up)
            if not stop:
                try:
                    entry, new = await _run(platform, job, night)
                except _Stopped:
                    stop = SKIP_STOPPED
            if stop:
                spent = await asyncio.to_thread(B.requests_tonight, home, night)
                # Why it stopped is kept: a night the window then closes on
                # says it in its ``cut off`` entry (:func:`_close_cut_off`).
                await asyncio.to_thread(_save, engine, night, state=WAITING, ran=ran, made=made, requests=spent,
                                        skipped_why=stop)
                if asked is not None:
                    # 17-b: what it made so far is in the answer; the loop
                    # leaves the night to the asker outside the window.
                    await asyncio.to_thread(_mark_asked, engine, night)
                out = {"stopped": stop, "night": night, "made": len(made), "requests": spent}
                return {**out, "catch_up": True} if catch_up else out
            ran.append(entry)
            made += new
            if entry.get("kept"):
                # Drafts the tryout kept unasked (the owner's setting) are no
                # longer suggestions: tonight's notice does not count them.
                gone = {str(k) for k in entry["kept"]}
                made = [m for m in made if not (m.get("kind") == "skill" and str(m.get("ref")) in gone)]
            done_keys.add(job["key"])
            spent = await asyncio.to_thread(B.requests_tonight, home, night)
            await asyncio.to_thread(_save, engine, night, state=RUNNING, ran=ran, made=made, requests=spent)
        final, why, needs = _finish(ran, made)
        spent = await asyncio.to_thread(B.requests_tonight, home, night)
        await asyncio.to_thread(_save, engine, night, state=final, ran=ran, made=made, requests=spent,
                                skipped_why=why, needs_you=needs, ended=True)
        log.info("night review %s: %s, %d suggestion(s), %d request(s)", night, final, len(made), spent)
        # 18-a: the results of the changes the owner accepted are measured at
        # the end of each pass (no model; never raises; the daily pass then
        # leaves the day alone).
        await _refresh_results(engine, clock())
        if asked is None:
            # 18-b: the worse results no night told yet are this night's
            # (its notice and its phone line say how many, never which).
            await asyncio.to_thread(_assign_worse, engine, night, clock())
            await announce_once(platform, night)
            if catch_up:
                # 17-c: a caught-up night ends the morning after (or later
                # that day): its one phone message may go now.
                await phone_once(platform, night)
                _set_wanted(platform, False)
        else:
            # 17-b: asked for and answered where it was asked.
            await asyncio.to_thread(_mark_told, engine, night)
        out = {"state": final, "night": night, "made": len(made), "requests": spent}
        return {**out, "catch_up": True} if catch_up else out
    finally:
        _IN_PASS = False


async def review_loop(d: Any, on_tick: Callable[[bool, Any], None], *, on_off: "Callable[[], None] | None" = None,
                      first: "float | None" = None, interval: "float | None" = None) -> None:
    """The lifespan loop: a look :data:`FIRST_PASS_S` after start, then every
    :data:`PASS_EVERY_S`. Each look reports ITS OWN outcome (``on_tick``);
    off or not answered yet pops the health row (``on_off``)."""
    await asyncio.sleep(FIRST_PASS_S if first is None else first)
    while True:
        try:
            if await review_pass(d) is None:
                if on_off is not None:
                    on_off()
            else:
                on_tick(True, None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed look is a health row, not a crash
            on_tick(False, exc)
        # 28-c: the nightly test runs inside this loop, after the review's
        # look (never beside it), by its own switch (``nightly_test_folders``,
        # empty by default) and the same night rules. Its failure is logged,
        # never the review's health row.
        try:
            from ..harness_bench.replay import night_pass as _nightly_test

            await _nightly_test(d)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.warning("the nightly test's look failed", exc_info=True)
        await asyncio.sleep(PASS_EVERY_S if interval is None else interval)


# --------------------------------------------------------------------------- #
# what Improvements shows (BLOCKING reads)
# --------------------------------------------------------------------------- #
def _pending_models() -> dict[str, tuple[Any, Any]]:
    """Improvements kind -> (table, the "still waiting" status)."""
    from ..coach.models import PENDING, CoachProposalRecord
    from ..harness.library_models import PROPOSED as LIB_PROPOSED, HarnessLibraryRecord
    from ..learning.models import STATUS_PROPOSED as PREF_PROPOSED, LessonRecord
    from ..memory.proposals import MemoryProposalRecord
    from ..motivation.models import ProposalRecord
    from ..scheduling.offers import WAITING as OFFER_WAITING, ScheduleOfferRecord
    from ..skills.learning_models import SkillProposalRecord
    from .models import FIX_WAITING, SelfFixRecord

    return {
        "schedule_offer": (ScheduleOfferRecord, OFFER_WAITING),
        "coach": (CoachProposalRecord, PENDING),
        "skill": (SkillProposalRecord, "pending"),
        "wants": (ProposalRecord, "pending"),
        # 21-a: a fix to Iron Jarvis itself.
        "self_fix": (SelfFixRecord, FIX_WAITING),
        # 17-c: a memory tidy-up, a coding session's lesson or instructions edit.
        "memory": (MemoryProposalRecord, "pending"),
        "lesson": (HarnessLibraryRecord, LIB_PROPOSED),
        "session_edit": (HarnessLibraryRecord, LIB_PROPOSED),
        "preference": (LessonRecord, PREF_PROPOSED),
    }


def _waiting_refs(engine: Any, kind: str, refs: list[str]) -> set[str]:
    """Which of ``refs`` (suggestions of the Improvements ``kind``) still
    wait for the owner's answer. BLOCKING."""
    tables = _pending_models()
    refs = [str(r) for r in refs if r]
    if kind not in tables or not refs:
        return set()
    model, pending = tables[kind]
    with session_scope(engine) as db:
        return {str(i) for i in db.exec(
            select(model.id).where(model.id.in_(refs), model.status == pending)  # type: ignore[attr-defined]
        )}


def _still_waiting(engine: Any, made: list[dict[str, Any]]) -> int:
    by_kind: dict[str, list[str]] = {}
    for m in made:
        by_kind.setdefault(str(m.get("kind") or ""), []).append(str(m.get("ref") or ""))
    return sum(len(_waiting_refs(engine, kind, refs)) for kind, refs in by_kind.items())


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def last_night(engine: Any, config: Any, at: datetime) -> "NightReviewRecord | None":
    """The ONE night the page speaks of at ``at``: last night. ``night_of(at)``
    is the night the window last opened. With the window closed that IS last
    night (its review finished, or was cut off when the window closed).
    While the window is open it is tonight: until tonight's review has
    finished, last night is the one before it. Never two nights back.
    BLOCKING."""
    from ..harness import night as N

    current = night_of(config, at)
    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, current)
        if N.window_open(config, at) and (row is None or row.state not in (DONE, SKIPPED)):
            previous = (datetime.fromisoformat(current) - timedelta(days=1)).date().isoformat()
            row = db.get(NightReviewRecord, previous)
        if row is not None:
            db.expunge(row)
    return row


def night_line(engine: Any, config: Any, at: datetime) -> "dict[str, Any] | None":
    """Last night's line on Improvements (:func:`last_night`), or None: "From
    last night's review: 3" while 3 of its suggestions still wait, or
    "Skipped: …" when it made nothing for a reason only the owner can
    change."""
    row = last_night(engine, config, at)
    if row is None:
        return None
    made = _loads(row.made_json)
    waiting = _still_waiting(engine, made) if made else 0
    view = {
        "night": row.night, "state": row.state, "made": len(made), "waiting": waiting,
        "skipped_why": row.skipped_why, "needs_you": bool(row.needs_you), "line": "",
    }
    if waiting:
        view["line"] = f"From last night's review: {waiting}"
        return view
    if row.state == SKIPPED and row.needs_you and row.skipped_why:
        view["line"] = f"Skipped: {_capital(row.skipped_why)}."
        return view
    return None


def offer_of(config: Any) -> "dict[str, Any] | None":
    """The one-time offer (D-17.1), while the owner has not answered."""
    if getattr(config, "night_review", None) is not None:
        return None
    cap = B.cap_of(config)
    return {"requests": cap, "words": f"up to {cap} request{'' if cap == 1 else 's'} a night on your plan"}


def page_view(d: Any, now: "datetime | None" = None) -> dict[str, Any]:
    """``GET /improvements/night``: ``{offer: {requests, words} | null,
    night: {night, state, made, waiting, skipped_why, needs_you, line} |
    null}``. BLOCKING; RAISES when the record cannot be read."""
    config = d.platform.config
    at = now or now_local()
    return {"offer": offer_of(config), "night": night_line(d.platform.engine, config, at)}


def reasons(engine: Any) -> dict[tuple[str, str], dict[str, str]]:
    """``{(kind, ref): {night, why}}`` over the newest nights' suggestions:
    why the review made each one (the inbox puts it on the item). BLOCKING;
    RAISES when the record cannot be read."""
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(NightReviewRecord.night, NightReviewRecord.made_json)
            .order_by(NightReviewRecord.night.desc()).limit(REASON_NIGHTS)  # type: ignore[attr-defined]
        ))
    out: dict[tuple[str, str], dict[str, str]] = {}
    for night, made_json in rows:
        for m in _loads(made_json):
            key = (str(m.get("kind") or ""), str(m.get("ref") or ""))
            if key[0] and key[1] and key not in out:
                out[key] = {"night": str(night), "why": str(m.get("why") or "")}
    return out


__all__ = [
    "Asked", "claim_line", "last_night", "mark_line_seen", "phone_destinations", "phone_once",
    "CALL_TIMEOUT_S", "CLOCK", "CUT_OFF", "DONE", "FIRST_PASS_S", "IDLE_CHAT_S", "MADE", "NAMED", "NOTHING",
    "NOTICE_BODY", "PASS_EVERY_S", "PROPOSERS", "REFUSED", "RUNNING", "SKIPPED", "SKIP_BUSY", "SKIP_DONE",
    "SKIP_NIGHT_TASK", "SKIP_RECENT_CHAT", "SKIP_RUNNING", "SKIP_STOPPED", "SKIP_WINDOW", "WAITING",
    "WHY_BUILT_IN", "WHY_CUT_OFF", "WHY_KEPT", "announce_once", "busy_reason", "coach_why", "enabled", "match", "night_line", "night_of",
    "notice_payload", "notice_title", "now_local", "offer_of", "page_view", "period_of", "reasons", "reset",
    "review_loop", "review_pass", "reviewed_within",
    # 17-c
    "CATCH_UP_IDLE_S", "LIBRARY_STRETCHES", "MEMORY_REVIEW_DAYS", "WHY_LIBRARY", "catch_up_hours",
    "catch_up_wanted", "memory_review_due", "memory_why", "note_pc_idle", "pc_idle_seconds",
]
