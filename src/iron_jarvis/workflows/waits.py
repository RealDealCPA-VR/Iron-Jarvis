""""Wait until": a workflow step that waits, and the keeper that carries it on
(idea 09, phase 09-c; master plan R4.21, D-09.2).

A ``wait_until`` step waits for ONE thing:

* ``{time: {at}}`` or ``{time: {after_minutes}}``: a moment (a time with no
  zone is the PC's own, the scheduler's zone);
* ``{file: {folder, glob}}``: a NEW file matching ``glob`` in ``folder`` (one
  that was not there when the wait began), listed through the registry's own
  ``list_folder`` so the folder's permissions apply;
* ``{start: {kind, match}}``: a start of that kind reaching the start hub
  (``triggers/starts.StartHub``, a waiter: it reads a signal, never starts
  one), with ``match`` in its words when given;
* ``{check: {tool, args, condition, every_minutes}}``: ONE call of a tool that
  only reads, through the registry (its tier, its own check and the ledger
  apply), whose answer (``{{result}}``, ``{{result.data.field}}``) meets the
  condition (``workflows/logic``, no model).

Pacing and limits (the row's calm note). A file or a check is looked at
again at most every :data:`CHECK_EVERY_MIN` minutes (``every_minutes`` may
only be longer). Every look is counted against the run's step limit
(``engine.MAX_STEP_RUNS``), and a wait's looks take at most half the steps
its run had left (:func:`look_share`): a long wait spaces them out
(:func:`look_gap`), so a 30-day wait reaches its limit and the steps after it
have room; one that still reaches the step limit ends with its own words
(:func:`bound_words`). Met wins over the limit: a time that has come carries
the run on, and a file or a check gets one last look at its limit. A look asks no model and so spends no account: a check is
made inside ``providers/no_model.scope``, so the router refuses a model
request its tool makes (``consult`` says it only reads, yet asks one) and the
wait stops and says so. A check whose tool changes something, or whose tier
or own check would ask, is refused.
While Emergency stop is on, nothing is looked at and nothing carries on for a
run nobody pressed Run on (Emergency stop also stops those runs, as it stops
a run waiting on a question). The longest any wait waits is D-09.2's 30 days
(:data:`MAX_WAIT_MINUTES`); then ``on_timeout`` decides: ``fail`` (the step
fails and the run says so) or ``continue``.

Where it lives. A waiting run is ``models.WAITING_UNTIL`` with its plan in
``waiting_json`` (``kind: "until"``): the run's own record is the ONE place a
wait is kept, so a restart loses nothing (:meth:`WaitKeeper.arm_all`). The
keeper is on the platform (``platform.wait_keeper``), started by the daemon;
its loop runs only while a wait is parked. Ending a wait is ONE
compare-and-set (:func:`claim`, ``waiting_until`` -> ``resuming``), so a
cancel, a signal and a check that land together carry it on at most once.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from ..core.logging import get_logger

log = get_logger("workflows.waits")

#: D-09.2: the longest a "Wait until" waits before it stops and tells you
#: (30 days), and the default.
MAX_WAIT_MINUTES = 30 * 24 * 60
#: The row's calm note: a file or a check is looked at at most this often.
CHECK_EVERY_MIN = 15
#: The longest gap between two looks one may set (a day).
CHECK_EVERY_MAX = 24 * 60
#: The kinds of start a wait may wait for: every start kind but a schedule's
#: (``triggers/starts.START_KINDS``; a test keeps the two in step).
WAIT_START_KINDS: tuple[str, ...] = (
    "webhook", "email", "calendar", "phone", "slack", "file", "download", "run_ended",
)
#: The four things a wait can wait for.
UNTIL_KINDS: tuple[str, ...] = ("time", "file", "start", "check")
#: What a timeout does.
ON_TIMEOUT: tuple[str, ...] = ("fail", "continue")
#: The longest the keeper's loop sleeps before it looks at its list again.
_MAX_SLEEP_S = 600.0
#: How late past its limit the keeper may end a start wait and still say it
#: watched all along (its loop wakes AT the limit; later means it was not
#: running then: the computer slept or Iron Jarvis was closed).
_LATE_GRACE = timedelta(minutes=5)
#: How many file names a file wait remembers from when it began.
_SEEN_CAP = 1000
#: How many times a start wait remembers it was not watching (more are
#: joined into the last one, which only makes it claim less).
_BLIND_CAP = 20
#: Review 7 of 09-c: what must exist on this computer for a wait to hear
#: each kind of start (EVERY value of :data:`WAIT_START_KINDS`; a test keeps
#: the two in step), read by :func:`hearing`:
#:
#: * email, calendar, phone, Slack: ``triggers/readiness`` (the reading rules
#:   use): a mailbox that listens, the calendar's link, Slack, a phone
#:   destination.
#: * a file in a watched folder: folder watching on AND at least one enabled
#:   folder rule's watcher (``triggers/starts.file_rule_fire`` is the only
#:   sender of a ``file`` start, and only a rule's watcher calls it).
#: * a webhook call: at least one webhook made here that answers calls (the
#:   only senders of a ``webhook`` start are their handlers). Any one: the
#:   wait's words are matched against the whole call, not a webhook's name.
#: * a download: a browser Iron Jarvis can see, because only its two
#:   browsers report a finished download (``browser.download_completed``):
#:   Your browser, paired and not Off, or the Jarvis browser, not Off. A
#:   download in any other program is never seen.
#: * another task that ends short: always, while Iron Jarvis runs (its own
#:   runs report their ends; a time it was not running is a blind span).
#:
#: A wait for a kind nothing here can hear never parks, and a time it could
#: not hear is never read as "did not happen".
_FOLDER_RULE_WORDS = (
    "A file in a watched folder is heard through a folder rule. Open Rules and make a rule "
    "started by a new file in that folder."
)
_WEBHOOK_WORDS = "A webhook call is heard through a webhook made here. Open Webhooks to add one."
_DOWNLOAD_WORDS = (
    "A download is heard from a browser Iron Jarvis can see. Open Browser and pair Your browser, "
    "or turn on the Jarvis browser."
)

_START_WORDS = {
    "webhook": "a webhook call",
    "email": "an email",
    "calendar": "a calendar event",
    "phone": "a phone message",
    "slack": "a Slack message",
    "file": "a file in a watched folder",
    "download": "a download",
    "run_ended": "another task that ends short",
}

_TEMPLATE_RX = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")

# --------------------------------------------------------------------------- #
# the clock (tests inject one; never a sleep)
# --------------------------------------------------------------------------- #

_CLOCK: list[Callable[[], datetime]] = []


def now() -> datetime:
    """Aware UTC now, through the injected clock when a test set one."""
    if _CLOCK:
        return _CLOCK[0]()
    return datetime.now(timezone.utc)


def set_clock(fn: "Callable[[], datetime] | None") -> None:
    """Tests: read time from *fn* (None puts the real clock back)."""
    _CLOCK.clear()
    if fn is not None:
        _CLOCK.append(fn)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(text: Any) -> "datetime | None":
    try:
        dt = datetime.fromisoformat(str(text or "").strip())
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _local_zone() -> Any:
    """The scheduler's zone (a schedule's time and a wait's mean the same)."""
    try:
        from ..scheduling.service import _safe_local_tz

        return _safe_local_tz()[0]
    except Exception:  # noqa: BLE001 — a clock label never breaks a wait
        return timezone.utc


def parse_moment(text: Any) -> "datetime | None":
    """A moment written as ``2026-12-06 15:00`` or ``2026-12-06T15:00`` (an
    ISO date and time; with no zone it is the PC's own), as aware UTC, or
    None when it is not one."""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace(" ", "T", 1) if "T" not in raw else raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_local_zone())
    return dt.astimezone(timezone.utc)


def moment_words(dt: datetime) -> str:
    """"Sat 6 Dec 2026, 15:00" in the PC's own zone."""
    local = dt.astimezone(_local_zone())
    return f"{local:%a} {local.day} {local:%b %Y}, {local:%H:%M}"


def minutes_words(n: int) -> str:
    """"30 days", "2 hours", "45 minutes", "1 day and 6 hours"."""
    n = max(0, int(n))
    days, rest = divmod(n, 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    for value, word in ((days, "day"), (hours, "hour"), (mins, "minute")):
        if value:
            parts.append(f"{value} {word}{'' if value == 1 else 's'}")
    if not parts:
        return "0 minutes"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


# --------------------------------------------------------------------------- #
# words and the save-time check
# --------------------------------------------------------------------------- #


def until_kind(until: Any) -> "str | None":
    """Which of :data:`UNTIL_KINDS` *until* waits for (None for none or two)."""
    if not isinstance(until, dict):
        return None
    found = [k for k in UNTIL_KINDS if isinstance(until.get(k), dict)]
    return found[0] if len(found) == 1 else None


def what_words(until: Any) -> str:
    """What a wait waits for, as written (no values filled in): the run's
    line, the canvas's card, the draft card and the rehearsal's stop."""
    kind = until_kind(until)
    part = until.get(kind) if kind else {}
    if kind == "time":
        if part.get("after_minutes") is not None and not str(part.get("at") or "").strip():
            try:
                n = int(part.get("after_minutes"))
            except (TypeError, ValueError):
                return "a time"
            # "1 hour has passed", "30 minutes have passed".
            return f"{minutes_words(n)} {'has' if n in (1, 60, 1440) else 'have'} passed"
        at = str(part.get("at") or "").strip()
        moment = parse_moment(at)
        return moment_words(moment) if moment is not None else (at or "a time")
    if kind == "file":
        folder = str(part.get("folder") or "").strip() or "a folder"
        glob = str(part.get("glob") or "").strip()
        named = f" named {glob}" if glob and glob != "*" else ""
        return f"a new file{named} is in {folder}"
    if kind == "start":
        start = str(part.get("kind") or "").strip().lower()
        words = _START_WORDS.get(start, "a start")
        match = " ".join(str(part.get("match") or "").split())[:80]
        return f"{words} arrives" + (f" that says “{match}”" if match else "")
    if kind == "check":
        tool = str(part.get("tool") or "").strip() or "a tool"
        from .logic import describe

        cond = describe(part.get("condition"))
        return f"the check with “{tool}” passes" + (f" ({cond})" if cond else "")
    return "something"


def _whole(value: Any) -> "int | None":
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _cond_problem(condition: Any) -> "str | None":
    from .logic import condition_problem

    p = condition_problem(condition)
    if p is None:
        return None
    p = (
        p.replace("an If needs a condition", "it needs a condition")
        .replace("an If may hold", "it may hold")
        .replace("an If's checks", "its checks")
        .replace("an If's check", "it")
        .replace("an If's “", "a “")
        .replace("the If's “", "the “")
    )
    return f"its check: {p}"


def problem(raw: dict) -> "str | None":
    """What a ``wait_until`` step got wrong, in a few words, or None (the
    save check, ``validate``; also asked before a run starts)."""
    until = raw.get("until")
    if not isinstance(until, dict) or not until:
        return (
            "a Wait until needs what it waits for: a time, a new file in a folder, "
            "a start of some kind, or a check that passes"
        )
    found = [k for k in UNTIL_KINDS if k in until]
    if len(found) != 1 or not isinstance(until.get(found[0]), dict):
        return (
            "a Wait until waits for ONE thing: a time, a file, a start or a check "
            "(" + ", ".join(UNTIL_KINDS) + ")"
        )
    kind = found[0]
    part = until[kind]
    limit_raw = raw.get("timeout_minutes")
    limit = MAX_WAIT_MINUTES
    if limit_raw is not None:
        n = _whole(limit_raw)
        if n is None or not 1 <= n <= MAX_WAIT_MINUTES:
            return (
                "timeout_minutes is the longest it waits, a whole number of minutes "
                f"from 1 to {MAX_WAIT_MINUTES:,} (30 days)"
            )
        limit = n
    on_timeout = raw.get("on_timeout")
    if on_timeout is not None and str(on_timeout).strip().lower() not in ON_TIMEOUT:
        return f"on_timeout is what its limit does: {' or '.join(ON_TIMEOUT)}"
    if str(raw.get("on_failure") or "").strip().lower() == "retry":
        return "a Wait until is not tried again; set it to stop the run or to skip and go on"
    if str(raw.get("group") or "").strip():
        return "a Wait until runs on its own, so it cannot be in a parallel group; remove its group"
    if kind == "time":
        at = str(part.get("at") or "").strip()
        after = part.get("after_minutes")
        if bool(at) == (after is not None):
            return "a Wait until a time needs ONE of: at (a date and time) or after_minutes"
        if after is not None:
            n = _whole(after)
            if n is None or not 1 <= n <= limit:
                return (
                    f"after_minutes is a whole number of minutes from 1 to its limit "
                    f"({limit:,})"
                )
        elif not _TEMPLATE_RX.search(at) and parse_moment(at) is None:
            return f"“{at}” is not a date and time; write it like 2026-12-06 15:00"
    elif kind == "file":
        if not str(part.get("folder") or "").strip():
            return "a Wait until a file needs the folder it looks in"
    elif kind == "start":
        start = str(part.get("kind") or "").strip().lower()
        if start not in WAIT_START_KINDS:
            return "a Wait until a start needs its kind: " + ", ".join(WAIT_START_KINDS)
    elif kind == "check":
        if not str(part.get("tool") or "").strip():
            return "a Wait until a check needs the tool it calls"
        if part.get("args") is not None and not isinstance(part.get("args"), dict):
            return "a Wait until a check's args are named values"
        bad = _cond_problem(part.get("condition"))
        if bad:
            return bad
        every = part.get("every_minutes")
        if every is not None:
            n = _whole(every)
            if n is None or not CHECK_EVERY_MIN <= n <= CHECK_EVERY_MAX:
                return (
                    f"every_minutes is how often it checks, from {CHECK_EVERY_MIN} "
                    f"(the most often) to {CHECK_EVERY_MAX:,}"
                )
    if kind in ("file", "check"):
        least = least_limit({kind: part})
        if limit < least:
            looks = "checks" if kind == "check" else "looks for a new file"
            return (
                f"timeout_minutes is at least {least:,} here: it {looks} every "
                f"{minutes_words(least)} at most often, so a shorter limit would stop "
                "it before it could look"
            )
    return None


def least_limit(until: Any) -> int:
    """The shortest limit a wait may have, in minutes: a file or a check
    looks at most every :data:`CHECK_EVERY_MIN` minutes (a check: at most every
    ``every_minutes``), so its limit is at least that, or it would stop before
    it looked. A time or a start: 1."""
    kind = until_kind(until)
    if kind == "file":
        return CHECK_EVERY_MIN
    if kind == "check":
        every = _whole(until["check"].get("every_minutes")) or CHECK_EVERY_MIN
        return max(CHECK_EVERY_MIN, min(every, CHECK_EVERY_MAX))
    return 1


def texts(raw: Any) -> list[str]:
    """The texts of a wait that are filled in from earlier steps' values
    WHEN IT BEGINS (``checks._step_texts``, the save check's references): a
    time, a folder and its names, a start's words, a check's arguments. A
    check's condition is read at each check, with ``{{result}}`` its answer
    (:func:`condition_texts`)."""
    until = raw.get("until") if isinstance(raw, dict) else getattr(raw, "until", None)
    kind = until_kind(until)
    if kind is None:
        return []
    part = until[kind]
    out: list[str] = []
    if kind == "time" and isinstance(part.get("at"), str):
        out.append(part["at"])
    elif kind == "file":
        out.extend(part[k] for k in ("folder", "glob") if isinstance(part.get(k), str))
    elif kind == "start" and isinstance(part.get("match"), str):
        out.append(part["match"])
    elif kind == "check":
        args = part.get("args") if isinstance(part.get("args"), dict) else {}
        for v in args.values():
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, list):
                out.extend(x for x in v if isinstance(x, str))
    return out


def condition_texts(raw: Any) -> list[str]:
    """A check's condition's two sides (``{{result}}`` is its own answer)."""
    until = raw.get("until") if isinstance(raw, dict) else getattr(raw, "until", None)
    if until_kind(until) != "check":
        return []
    from .logic import condition_texts as _ct

    return _ct(until["check"].get("condition"))


def reads_before(raw: Any) -> list[str]:
    """Every text of a wait that names values from EARLIER steps: what it
    fills in when it begins (:func:`texts`) and its check's condition with
    its own ``{{result…}}`` left out (the save check and ``missing_values``
    read these, so a misspelt step name stops it before it waits)."""
    out = list(texts(raw))
    for t in condition_texts(raw):
        out.append(_TEMPLATE_RX.sub(
            lambda m: "" if _ref_base(m.group(1)) == RESULT_NAME else m.group(0), t
        ))
    return out


#: The name a check's own answer goes by in its condition.
RESULT_NAME = "result"


def _ref_base(ref: str) -> str:
    return ref.split(".", 1)[0].strip()


def _render_keeping_result(text: str, scope: dict) -> str:
    """Fill in every ``{{name}}`` of *text* now, except ``{{result…}}`` (the
    check's own answer, filled in at each check)."""
    from .engine import render_template

    def _sub(m: re.Match) -> str:
        if _ref_base(m.group(1)) == RESULT_NAME:
            return m.group(0)
        return render_template(m.group(0), scope)

    return _TEMPLATE_RX.sub(_sub, text or "")


def _render_condition(condition: Any, scope: dict) -> Any:
    if isinstance(condition, list):
        return [_render_condition(c, scope) for c in condition]
    if not isinstance(condition, dict):
        return condition
    out: dict = {}
    for k, v in condition.items():
        if k in ("left", "right") and isinstance(v, str):
            out[k] = _render_keeping_result(v, scope)
        elif k in ("all", "any"):
            out[k] = _render_condition(v, scope)
        else:
            out[k] = v
    return out


# --------------------------------------------------------------------------- #
# beginning a wait (called by the engine's step executor)
# --------------------------------------------------------------------------- #


def _failed(words: str, **extra: Any) -> dict:
    return {"out": {"status": "failed", "kind": "wait_until", "summary": words, **extra}}


def _done(words: str, **extra: Any) -> dict:
    return {"out": {"status": "completed", "kind": "wait_until", "summary": words, **extra}}


def _mark(plan: dict) -> dict:
    """``{"outside": True}`` when the plan's words may quote someone
    outside (review 3 of 09-c): every way :func:`begin` ends carries it, so a
    later step reads ``{{Wait}}`` fenced however the wait ended."""
    return {"outside": True} if plan.get("outside") else {}


async def begin(
    engine: Any, run_id: str, step: Any, scope: dict, workspace_root: "str | None",
    tool_workspace: Callable[[], str], *, key: str,
) -> dict:
    """Begin the wait of *step*: ``{"out": …}`` when it is a finished step
    now (already met, or it cannot wait: a time past its limit, a folder it
    cannot list, a check it may not make), else ``{"park": plan}``, the plan
    ``waiting_json`` keeps (``line`` is the run's "Waiting until …")."""
    from .engine import render_template

    until = step.until if isinstance(step.until, dict) else {}
    kind = until_kind(until)
    if kind is None:
        return _failed(problem({"until": until}) or "it does not say what it waits for")
    part = until[kind]
    limit = max(1, min(int(step.timeout_minutes or MAX_WAIT_MINUTES), MAX_WAIT_MINUTES))
    start = now()
    deadline = start + timedelta(minutes=limit)
    what = what_words(until)
    plan: dict = {
        "until": kind,
        "started_at": _iso(start),
        "deadline": _iso(deadline),
        "limit_minutes": limit,
        "on_timeout": step.on_timeout if step.on_timeout in ON_TIMEOUT else "fail",
        "checks": 0,
        "name": step.name,
    }
    from .engine import _reads_outside

    # Its words quote what it filled in when it began (a time, a folder, a
    # start's words, a check's arguments and condition): when any of those
    # read someone outside's words, every ending of this wait is outside
    # words too, failed or met (review 3 of 09-c: close the kind).
    if _reads_outside(texts(step) + condition_texts(step), scope):
        plan["outside"] = True
    if kind == "time":
        at = str(part.get("at") or "").strip()
        if at:
            rendered = render_template(at, scope).strip()
            wake = parse_moment(rendered)
            if wake is None:
                return _failed(f"“{rendered or at}” is not a date and time, so it could not wait for it",
                               **_mark(plan))
            what = moment_words(wake)
        else:
            wake = start + timedelta(minutes=max(1, int(_whole(part.get("after_minutes")) or 1)))
        if wake <= start:
            return _done(f"It was already past {moment_words(wake)}, so it did not wait.", met=True,
                         **_mark(plan))
        if wake > deadline:
            return _failed(
                f"it would wait until {moment_words(wake)}, past its limit of "
                f"{minutes_words(limit)}; raise its limit (30 days at most) or wait for an earlier time",
                **_mark(plan),
            )
        plan["wake_at"] = _iso(wake)
    elif kind == "file":
        # A folder's file names and the words of a listing that failed are
        # read from the disk, as read_file's are: outside words, always.
        plan["outside"] = True
        folder = render_template(str(part.get("folder") or ""), scope).strip()
        glob = render_template(str(part.get("glob") or ""), scope).strip() or "*"
        listed = await list_files(engine, run_id, folder, glob, workspace_root, tool_workspace)
        if listed.get("problem"):
            return _failed(str(listed["problem"]), outside=True)
        plan.update(folder=listed["path"], glob=glob, seen=listed["names"][:_SEEN_CAP],
                    workspace=workspace_root or tool_workspace())
        plan["next_check_at"] = _iso(start + timedelta(minutes=CHECK_EVERY_MIN))
        what = what_words({"file": {"folder": listed["path"], "glob": glob}})
    elif kind == "start":
        kind_s = str(part.get("kind") or "").strip().lower()
        match = render_template(str(part.get("match") or ""), scope).strip()
        # Review 3, round 4 and review 7: a wait for something nothing here
        # can hear (every kind: no mailbox that listens, no folder rule, no
        # webhook, no browser it can see, ...; or a reading that could not be
        # made) never parks: it could only end in "did not happen" over a
        # time it could not hear.
        deaf = await asyncio.to_thread(listen_problem, getattr(engine, "platform", None), kind_s)
        if deaf:
            return _failed(deaf, **_mark(plan))
        plan.update(start_kind=kind_s, match=match[:200])
        what = what_words({"start": {"kind": kind_s, "match": match}})
    else:  # check
        from .engine import _render_args

        tool = str(part.get("tool") or "").strip()
        if not engine._only_reads(tool):
            return _failed(
                f"a Wait until checks with a tool that only reads, and “{tool}” changes "
                "things (or is not on this computer), so it was not called",
                **_mark(plan),
            )
        args = part.get("args") if isinstance(part.get("args"), dict) else {}
        every = _whole(part.get("every_minutes")) or CHECK_EVERY_MIN
        every = max(CHECK_EVERY_MIN, min(every, CHECK_EVERY_MAX))
        plan.update(
            tool=tool,
            args=_render_args(args, scope),
            condition=_render_condition(part.get("condition"), scope),
            every_minutes=every,
            workspace=workspace_root or tool_workspace(),
        )
        state, said = await run_check(engine, run_id, plan)
        plan["checks"] = 1
        if state == "met":
            # run_check marks the plan outside when the answer came from
            # outside (a page, a file): the line quotes it.
            return _done(f"Waited until {what}: {said}", met=True, checks=1, **_mark(plan))
        if state == "error":
            # run_check marked the plan outside when its words may quote a
            # tool that reads outside words (its error, its answer).
            return _failed(str(said), checks=1, **_mark(plan))
        plan["next_check_at"] = _iso(start + timedelta(minutes=every))
        note_look(plan, start, state, said)
    plan["what"] = what
    plan["line"] = f"Waiting until {what}."
    return {"park": plan}


def _readiness_row(kind: str) -> Callable[[Any, dict], "tuple[bool, str]"]:
    """A reader of ``triggers/readiness.kinds`` for *kind* (read once per
    :func:`hearing`)."""

    def read(platform: Any, cache: dict) -> "tuple[bool, str]":
        if "kinds" not in cache:
            from ..triggers import readiness

            cache["kinds"] = readiness.kinds(platform)
        row = cache["kinds"].get(kind)
        if not isinstance(row, dict):
            raise LookupError(f"no readiness reading for {kind}")
        return bool(row.get("ready")), str(row.get("words") or "")

    return read


def _hears_file(platform: Any, cache: dict) -> "tuple[bool, str]":
    from ..triggers import readiness

    if not readiness.folder_watching_on():
        return False, _readiness_row("file")(platform, cache)[1]
    sentinels = getattr(platform, "sentinels", None)
    if sentinels is None:
        raise LookupError("no folder watchers on this platform")
    if not sentinels.has_rule_watchers():
        return False, _FOLDER_RULE_WORDS
    return True, ""


def _hears_webhook(platform: Any, cache: dict) -> "tuple[bool, str]":
    hooks = getattr(platform, "inbound_webhooks", None)
    if hooks is None:
        raise LookupError("no webhooks on this platform")
    return (True, "") if hooks.slugs() else (False, _WEBHOOK_WORDS)


def _hears_download(platform: Any, cache: dict) -> "tuple[bool, str]":
    cfg = getattr(platform, "config", None)
    if cfg is None:
        raise LookupError("no settings on this platform")

    def on(setting: str) -> bool:
        return str(getattr(cfg, setting, "off") or "off").strip().lower() != "off"

    if on("jarvis_browser_access") and getattr(platform, "jarvis_browser", None) is not None:
        return True, ""
    pairing = getattr(getattr(platform, "browser", None), "pairing", None)
    if on("browser_access") and pairing is not None and pairing.paired():
        return True, ""
    return False, _DOWNLOAD_WORDS


def _hears_always(platform: Any, cache: dict) -> "tuple[bool, str]":
    return True, ""


#: One reader per kind of start a wait may wait for (see the table above).
_HEARS: dict[str, Callable[[Any, dict], "tuple[bool, str]"]] = {
    "email": _readiness_row("email"),
    "calendar": _readiness_row("calendar"),
    "phone": _readiness_row("phone"),
    "slack": _readiness_row("slack"),
    "file": _hears_file,
    "webhook": _hears_webhook,
    "download": _hears_download,
    "run_ended": _hears_always,
}
#: :func:`hearing`'s answer for a kind whose reading could not be made.
UNREADABLE = "unreadable"


def hearing(platform: Any, kinds: Any) -> dict[str, "tuple[bool, str]"]:
    """``{kind: (heard, words)}`` for each of *kinds* (start kinds a wait may
    wait for): heard now, else the words and page that set it up. FAILS
    CLOSED (review 7): a reading that could not be made (no platform, a
    reader that raised, a kind with no reader) is ``(False,``
    :data:`UNREADABLE` ``)``, never heard on a guess. BLOCKING (channel and
    database reads); never raises."""
    want = sorted({str(k) for k in (kinds or ()) if str(k) in WAIT_START_KINDS})
    cache: dict = {}
    out: dict[str, tuple[bool, str]] = {}
    for k in want:
        reader = _HEARS.get(k)
        if platform is None or reader is None:
            out[k] = (False, UNREADABLE)
            continue
        try:
            heard, words = reader(platform, cache)
            out[k] = (bool(heard), str(words or ""))
        except Exception:  # noqa: BLE001 — unreadable: not heard
            log.warning("what listens for %s could not be read", k, exc_info=True)
            out[k] = (False, UNREADABLE)
    return out


def deaf_kinds(platform: Any, kinds: Any) -> set[str]:
    """Which of *kinds* (start kinds) nothing on this computer can hear now
    (:func:`hearing`; one whose reading could not be made counts as not
    heard). BLOCKING; never raises."""
    return {k for k, (heard, _words) in hearing(platform, kinds).items() if not heard}


def listen_problem(platform: Any, start_kind: str) -> str:
    """"" when this computer can hear a start of *start_kind* now (or it is
    not a kind a wait may wait for: :func:`problem` says so); else why a
    wait for one could not begin, with the words and the page that set it up.
    The save check and :func:`begin` ask it. BLOCKING; never raises."""
    kind = str(start_kind or "").strip().lower()
    if kind not in WAIT_START_KINDS:
        return ""
    heard, fix = hearing(platform, {kind}).get(kind, (False, UNREADABLE))
    if heard:
        return ""
    what = _START_WORDS.get(kind, "that")
    if fix == UNREADABLE:
        return (
            f"it could not read what on this computer listens for {what}, so it cannot "
            "wait for one. Try again in a moment."
        )
    said = f"nothing on this computer listens for {what} yet, so it cannot wait for one"
    return f"{said}. {fix}" if fix else said


async def list_files(
    engine: Any, run_id: str, folder: str, glob: str, workspace_root: "str | None",
    tool_workspace: Callable[[], str],
) -> dict:
    """``{path, names}`` of the files matching *glob* in *folder*, listed by
    the registry's own ``list_folder`` (the folder's permission, the ledger),
    or ``{problem}`` in words. A listing cut short is a problem: a wait never
    reads part of a folder as all of it."""
    from .engine import FOLDER_LIST_CAP, Step, folder_unlisted_words

    listing = Step(
        name="Wait until", kind="tool", tool="list_folder",
        args={"path": folder, "pattern": glob or "*", "limit": FOLDER_LIST_CAP},
    )
    kept: dict = {}
    out = await engine._run_tool_step(
        run_id, listing, {}, workspace_root, tool_workspace, keep=kept, rendered_args=True
    )
    result = kept.get("result")
    if out.get("status") != "completed" or result is None:
        return {"problem": f"could not list the folder {folder}: {out.get('summary') or 'it could not be read'}"}
    data = result.data if isinstance(result.data, dict) else {}
    entries = [e for e in (data.get("entries") or []) if isinstance(e, dict)]
    listed = int(data.get("total") or 0)
    base = str(data.get("path") or folder)
    if data.get("scan_capped") or listed > len(entries):
        return {"problem": folder_unlisted_words(base, listed, len(entries), bool(data.get("scan_capped")))}
    names = sorted(str(e.get("name")) for e in entries if not e.get("dir") and e.get("name"))
    return {"path": base, "names": names}


async def run_check(engine: Any, run_id: str, plan: dict) -> "tuple[str, Any]":
    """ONE look at a check: ``("met", words)``, ``("not_yet", words)`` or
    ``("error", words)``, or ``("unseen", words)`` when the tool ran and
    failed: that look saw nothing, so it never counts as having looked
    (:func:`note_look`). The tool is called through the registry (its tier,
    its own check and the ledger apply) with the arguments rendered when the
    wait began; the condition is worked out by ``workflows/logic`` on its
    answer (``{{result}}``). A call that was refused, or a condition that
    cannot be worked out, is an error (the step fails, never loops on it); a
    call that ran and failed is "unseen" (the next look tries again)."""
    from . import logic
    from .engine import Step, render_template

    call = Step(name=str(plan.get("name") or "Wait until"), kind="tool", tool=str(plan.get("tool") or ""),
                args=dict(plan.get("args") or {}))
    workspace = str(plan.get("workspace") or "") or None
    kept: dict = {}
    from ..providers import no_model

    # The row's "stop near account limits": a check asks NO model, so it
    # spends no account. A tool that says it only reads yet asks one (as
    # ``consult`` does) is refused by the router inside this scope, and the
    # wait stops and says so instead of asking again in 15 minutes.
    with no_model.scope() as held:
        out = await engine._run_tool_step(
            run_id, call, {}, workspace, (lambda: workspace or "."), keep=kept, rendered_args=True,
        )
    # Review 3 of 09-c (close the kind): EVERY answer below may quote this
    # call (its answer, its error, a value the condition could not read), so
    # the plan is marked outside BEFORE any return when the tool reads
    # outside words, whether the call worked, failed or raised.
    if out.get("outside") or _reads_untrusted(engine, call.tool):
        plan["outside"] = True
    if held.refused:
        return "error", (
            f"its check asks no model, and “{call.tool}” asked one, so it stopped "
            "(a Wait until never uses a model account)"
        )
    if "result" not in kept:
        return "error", f"its check could not be made: {out.get('summary') or 'the tool was not called'}"
    if out.get("status") != "completed":
        return "unseen", f"the check did not work: {out.get('summary') or 'the tool failed'}"
    scope = {RESULT_NAME: out}
    try:
        held, said = logic.explain(plan.get("condition"), lambda t: render_template(t, scope))
    except logic.ConditionError as exc:
        # As the If says it ("… Nothing was guessed." once, never twice).
        return "error", f"its check could not decide: {exc}."
    if held:
        return "met", f"{said}."
    return "not_yet", f"not yet: {said}."


def _reads_untrusted(engine: Any, tool_name: Any) -> bool:
    """Whether the check's tool reads outside words
    (``returns_untrusted_content`` or ``outside_source``: a page, a file, an
    extension), so its error is outside words too, even when the call failed or
    raised and ``_run_tool_step`` set no mark."""
    from ..tools.base import reads_untrusted_content

    if isinstance(engine, str) and (
        hasattr(tool_name, "returns_untrusted_content")
        or hasattr(tool_name, "outside_source")
    ):
        return reads_untrusted_content(tool_name)
    registry = getattr(getattr(engine, "platform", None), "registry", None)
    tool = registry.get(str(tool_name or "")) if registry is not None else None
    return reads_untrusted_content(tool)


# --------------------------------------------------------------------------- #
# ending a wait
# --------------------------------------------------------------------------- #


def note_look(waiting: dict, t: datetime, state: str, said: Any) -> None:
    """Record one look at a file or a check that did not end the wait. A look
    that SAW (``not_yet``) sets ``last_look_at``; a look that could not be
    made (``unseen``: the folder could not be listed, the check's tool
    failed) sets ``last_failed_at`` and ``last_failed`` instead, so no word
    ever claims what such a look did not see (:func:`_looked`)."""
    words = str(said)[:300]
    waiting["last_check"] = words
    if state == "unseen":
        waiting["last_failed_at"] = _iso(t)
        waiting["last_failed"] = words
    else:
        waiting["last_look_at"] = _iso(t)
        waiting.pop("last_failed_at", None)
        waiting.pop("last_failed", None)


def _last_attempt(waiting: dict) -> "datetime | None":
    """When it last tried to look (a look that saw or one that failed), else
    when the wait began: the pacing counts both."""
    tries = [d for d in (_parse_iso(waiting.get("last_look_at")),
                         _parse_iso(waiting.get("last_failed_at"))) if d is not None]
    return max(tries) if tries else _parse_iso(waiting.get("started_at"))


def _first_sentence(text: str) -> str:
    text = " ".join(str(text or "").split())
    head = text.split(". ", 1)[0]
    return head.rstrip(" .") or "it could not be made"


def _looked(waiting: dict) -> "tuple[datetime | None, str | None]":
    """``(seen, failed)`` of a file or a check: when its last look that SAW
    was (None: none did), and, when its latest look could not be made, the
    words that say so (``its last look, <moment>, could not be made
    (<why>)``), else None."""
    seen = _parse_iso(waiting.get("last_look_at"))
    failed_at = _parse_iso(waiting.get("last_failed_at"))
    if failed_at is None or (seen is not None and seen >= failed_at):
        return seen, None
    why = _first_sentence(str(waiting.get("last_failed") or ""))
    return seen, f"its last look, {moment_words(failed_at)}, could not be made ({why})"


def bound_words(what: str, checks: int, waiting: "dict | None" = None) -> str:
    """A wait that reached the run's step limit: its OWN words (how many
    looks, and what they saw), never a For each's advice, and never "did not
    happen" over a look it did not make or one that could not be made."""
    from . import engine as _engine

    reached = (
        f"with the steps before it, this run reached {_engine.MAX_STEP_RUNS:,} steps, "
        "the most one run may take"
    )
    seen, failed = _looked(waiting or {})
    if checks <= 0 or (waiting is not None and seen is None and failed is None):
        return f"Stopped waiting before its first look: {reached}, so it does not know whether {what}."
    looks = f"{checks:,} look{'' if checks == 1 else 's'}"
    if failed and seen is None:
        return f"Stopped waiting after {looks}: {reached}; {failed}, so it does not know whether {what}."
    if failed:
        return (
            f"Stopped waiting after {looks}: {reached}; {failed}, and {what} had not "
            f"happened by its last look that worked, {moment_words(seen)}."
        )
    return f"Stopped waiting after {looks}: {reached}, and {what} did not happen by the last look."


def timeout_words(waiting: dict, what: str) -> str:
    """A wait that reached its limit, in words that claim only what was
    looked at: a time or a start is watched all along ("did not happen"); a
    file or a check only at its looks, so unless its last look SAW, at its
    limit, the words name that look (one that could not be made says so and
    why), and a wait that never looked says so."""
    limit = minutes_words(_whole(waiting.get("limit_minutes")) or MAX_WAIT_MINUTES)
    if waiting.get("until") in ("file", "check"):
        seen, failed = _looked(waiting)
        deadline = _parse_iso(waiting.get("deadline"))
        if failed and seen is None:
            return f"Stopped waiting after {limit}: {failed}, so it does not know whether {what}"
        if failed:
            return (
                f"Stopped waiting after {limit}: {failed}; {what} had not happened by "
                f"its last look that worked, {moment_words(seen)}"
            )
        if seen is None:
            return (
                f"Stopped waiting after {limit}: it reached its limit before its first "
                f"look, so it does not know whether {what}"
            )
        if deadline is None or seen < deadline:
            return (
                f"Stopped waiting after {limit}: {what} had not happened by the last "
                f"look, {moment_words(seen)}"
            )
    return f"Stopped waiting after {limit}: {what} did not happen"


def blind_span(
    waiting: dict, t: datetime, prev: "datetime | None", since: datetime,
) -> "tuple[datetime, datetime] | None":
    """The span a START wait was not watched, seen at the keeper's tick at
    *t*, else None (review 3 of 09-c: a start is caught only while Iron
    Jarvis runs and the computer is awake). While a wait is armed the
    keeper's loop wakes at least every :data:`_MAX_SLEEP_S` and at the
    wait's limit, so a tick later than that (by more than
    :data:`_LATE_GRACE`) means the computer slept or the loop could not run:
    from the end of its previous tick (*prev*; else when this keeper began,
    *since*; never before the wait began) to *t*. Any such gap, in the
    middle of the wait or across its limit."""
    if waiting.get("until") != "start":
        return None
    started = _parse_iso(waiting.get("started_at"))
    deadline = _parse_iso(waiting.get("deadline"))
    if started is None or deadline is None:
        return None
    lo = max(d for d in (prev, since, started) if d is not None)
    if lo >= deadline:
        return None
    due = min(lo + timedelta(seconds=_MAX_SLEEP_S), deadline)
    if t <= due + _LATE_GRACE:
        return None
    return lo, t


def deaf_span(
    waiting: dict, t: datetime, prev: "datetime | None", since: datetime,
) -> "tuple[datetime, datetime] | None":
    """The span a START wait could not hear its kind (nothing here listened:
    :func:`deaf_kinds` at the keeper's tick at *t*), else None: from the end
    of the keeper's previous tick, when it last read the kind as listening
    (*prev*; else *since*; never before the wait began), to *t*. Review 3,
    round 4: at the limit too, so listening turned off mid-wait is never
    read as "did not happen"."""
    if waiting.get("until") != "start":
        return None
    started = _parse_iso(waiting.get("started_at"))
    if started is None:
        return None
    lo = max(d for d in (prev, since, started) if d is not None)
    if t < lo:
        return None
    return lo, t


def add_span(waiting: dict, span: "tuple[datetime, datetime]", key: str = "blind") -> None:
    """Remember one span a start wait was not watched (``blind``) or could
    not hear (``deaf``), kept in its plan so it survives a restart. One that
    overlaps the last one joins it (kept again after a write that failed),
    and a ``deaf`` one that starts within :data:`_LATE_GRACE` of the last
    one's end too (a kind still not heard at the next tick); past
    :data:`_BLIND_CAP` the last one stretches."""
    spans = [list(x) for x in (waiting.get(key) or []) if isinstance(x, (list, tuple)) and len(x) == 2]
    a, b = _iso(span[0]), _iso(span[1])
    last_b = _parse_iso(spans[-1][1]) if spans else None
    # A time not watched joins only one it overlaps (kept again after a
    # write that failed); a time not heard joins the one just before it.
    joins = last_b is not None and (
        span[0] < last_b if key == "blind" else span[0] <= last_b + _LATE_GRACE
    )
    if joins:
        if span[1] > last_b:
            spans[-1][1] = b
    elif len(spans) >= _BLIND_CAP:
        spans[-1][1] = b
    else:
        spans.append([a, b])
    waiting[key] = spans


def add_blind(waiting: dict, span: "tuple[datetime, datetime]") -> None:
    """:func:`add_span` of a time a start wait was not watched."""
    add_span(waiting, span, "blind")


def unwatched(waiting: dict, since: datetime) -> dict:
    """What a START wait's keeper adds, when it ends the wait at its limit:
    when this keeper (*since*: the daemon's start) began after the wait did,
    that Iron Jarvis was not running before then. The spans it was not
    watching are in its plan (``blind``, :func:`blind_span`); with neither,
    and only then, the step says "did not happen"."""
    if waiting.get("until") != "start":
        return {}
    started = _parse_iso(waiting.get("started_at"))
    if started is None:
        return {}
    out: dict = {}
    if since > started + _LATE_GRACE:
        out["closed_until"] = _iso(since)
    return out


def _spans_words(raw: Any) -> str:
    """"from <a> to <b>" for the first three spans of a plan's list, then
    "and N more times"; "" for none."""
    spans: list[tuple[datetime, datetime]] = []
    for x in (raw or []):
        if isinstance(x, (list, tuple)) and len(x) == 2:
            a, b = _parse_iso(x[0]), _parse_iso(x[1])
            if a is not None and b is not None:
                spans.append((a, b))
    if not spans:
        return ""
    shown = [f"from {moment_words(a)} to {moment_words(b)}" for a, b in spans[:3]]
    more = len(spans) - len(shown)
    listed = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]
    if more:
        listed += f" and {more:,} more time{'' if more == 1 else 's'}"
    return listed


def unwatched_words(waiting: dict, what: str, detail: dict) -> str:
    """The timeout words of a start wait that was not watched all along
    (its plan's ``blind`` spans and :func:`unwatched`) or could not hear its
    kind for a while (its ``deaf`` spans, :func:`deaf_span`), else ""."""
    closed = _parse_iso(detail.get("closed_until"))
    parts: list[str] = []
    if closed is not None:
        parts.append(f"Iron Jarvis was not running for part of it, until {moment_words(closed)}")
    listed = _spans_words(waiting.get("blind"))
    if listed:
        parts.append(
            f"it was not watching {listed} "
            "(the computer was asleep or Iron Jarvis was closed)"
        )
    listed = _spans_words(waiting.get("deaf"))
    if listed:
        heard = _START_WORDS.get(str(waiting.get("start_kind") or ""), "it")
        parts.append(f"nothing on this computer was listening for {heard} {listed}")
    if not parts:
        return ""
    limit = minutes_words(_whole(waiting.get("limit_minutes")) or MAX_WAIT_MINUTES)
    return f"Stopped waiting after {limit}: {'; '.join(parts)}, so it does not know whether {what}"


def settled_output(step: Any, waiting: dict, reason: str, detail: dict) -> dict:
    """The step's result when its wait ends (``engine._resume_after_wait``)."""
    what = str(waiting.get("what") or what_words(getattr(step, "until", {})))
    checks = _whole(waiting.get("checks")) or 0
    base: dict = {"kind": "wait_until", "checks": checks}
    if waiting.get("outside") or detail.get("outside"):
        base["outside"] = True
    words = str(detail.get("words") or "").strip()
    if reason == "met":
        out = {**base, "status": "completed", "met": True,
               "summary": f"Waited until {what}" + (f": {words}" if words else ".")}
        data = detail.get("data")
        if data is not None:
            try:
                out["data"] = json.dumps(data, ensure_ascii=False, default=str)[:8000]
            except (TypeError, ValueError):
                pass
        return out
    if reason == "timeout":
        said = unwatched_words(waiting, what, detail) or timeout_words(waiting, what)
        if str(waiting.get("on_timeout") or "fail") == "continue":
            return {**base, "status": "completed", "timed_out": True,
                    "summary": f"{said}, so the run went on, as set."}
        return {**base, "status": "failed", "timed_out": True, "summary": f"{said}."}
    if reason == "bound":
        return {**base, "status": "failed", "bound": True, "summary": bound_words(what, checks, waiting)}
    return {**base, "status": "failed", "summary": words or "its wait could not go on"}


def claim(db_engine: Any, run_id: str) -> Any:
    """``waiting_until`` -> ``resuming`` in ONE ``UPDATE … WHERE``: the record
    when THIS caller claimed it, else None (a cancel, a signal or a check got
    there first). BLOCKING."""
    from sqlalchemy import update as _sql_update

    from ..core.db import session_scope
    from .models import WAITING_UNTIL, WorkflowRunRecord

    with session_scope(db_engine) as db:
        done = db.exec(
            _sql_update(WorkflowRunRecord)
            .where(WorkflowRunRecord.id == run_id, WorkflowRunRecord.status == WAITING_UNTIL)
            .values(status="resuming")
        )
        db.commit()
        if getattr(done, "rowcount", 0) != 1:
            return None
        return db.get(WorkflowRunRecord, run_id)


def _write_plan(db_engine: Any, run_id: str, waiting: dict) -> bool:
    """Keep a look's count and the next look's time, ONLY while the run still
    waits (``UPDATE … WHERE status = waiting_until``). BLOCKING."""
    from sqlalchemy import update as _sql_update

    from ..core.db import session_scope
    from .models import WAITING_UNTIL, WorkflowRunRecord

    with session_scope(db_engine) as db:
        done = db.exec(
            _sql_update(WorkflowRunRecord)
            .where(WorkflowRunRecord.id == run_id, WorkflowRunRecord.status == WAITING_UNTIL)
            .values(waiting_json=json.dumps(waiting, ensure_ascii=False, default=str))
        )
        db.commit()
        return getattr(done, "rowcount", 0) == 1


def _waiting_rows(db_engine: Any, ids: "list[str] | None" = None) -> list[dict]:
    """Every run waiting until something (or those of *ids*), with what the
    keeper needs. BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from .models import WAITING_UNTIL, WorkflowRunRecord

    with session_scope(db_engine) as db:
        stmt = select(WorkflowRunRecord).where(WorkflowRunRecord.status == WAITING_UNTIL)
        if ids is not None:
            stmt = stmt.where(WorkflowRunRecord.id.in_(ids))  # type: ignore[attr-defined]
        rows = list(db.exec(stmt))
        out = []
        for r in rows:
            try:
                waiting = json.loads(r.waiting_json or "{}")
            except (TypeError, ValueError):
                waiting = {}
            try:
                outputs = json.loads(r.outputs_json or "{}")
            except (TypeError, ValueError):
                outputs = {}
            out.append({
                "id": r.id,
                "waiting": waiting if isinstance(waiting, dict) else {},
                "outputs": outputs if isinstance(outputs, dict) else {},
                "person": (r.started_by or "") == "person",
                "started_by": str(r.started_by or ""),
                "folder": str(r.folder or ""),
                "local_only": r.local_only is True,
            })
        return out


def _signal_wall_ok(
    db_engine: Any,
    run_id: str,
    started_by: Any,
    wf_folder: str,
    kind: str,
    context: dict,
    file_paths: "list[str] | None" = None,
) -> bool:
    """C13-A4: Enforce the Client Wall over StartHub signals before matching
    or waking a parked workflow wait. BLOCKING; fails closed on any error."""
    from ..workmap.clients import wall

    if db_engine is None:
        return False
    try:
        starter = started_by
        folder = str(wf_folder or "")
        if starter is None or (not folder and run_id):
            from ..core.db import session_scope
            from .models import WorkflowRunRecord

            with session_scope(db_engine) as db:
                rec = db.get(WorkflowRunRecord, str(run_id or ""))
                if rec is not None:
                    if starter is None:
                        starter = str(rec.started_by or "")
                    if not folder:
                        folder = str(rec.folder or "")
        starter_str = str(starter or "")
        if starter_str.startswith("app:"):
            turn, cmap = wall.outside_and_map(db_engine)
        else:
            turn, cmap = wall.turn_and_map(db_engine, folder, "")
        if not turn.ok:
            return False
        ctx = context if isinstance(context, dict) else {}
        if file_paths is not None:
            for raw_p in file_paths:
                pstr = str(raw_p or "").strip()
                if not pstr:
                    continue
                parent = wall.parent_folder(pstr)
                stem = Path(pstr).stem
                if not wall.may_tell(
                    turn, cmap, folder=parent, title=stem, files=[pstr], snippet=stem
                ):
                    return False
                if not wall.may_tell(
                    turn, cmap, folder=pstr, title=stem, files=[pstr], snippet=stem
                ):
                    return False
            return True
        sig_paths: list[str] = []
        sig_folders: list[str] = []
        for k in ("path", "file", "file_path", "filepath"):
            val = ctx.get(k)
            if isinstance(val, str):
                for raw_p in val.splitlines():
                    if raw_p.strip() and raw_p.strip() not in sig_paths:
                        sig_paths.append(raw_p.strip())
        for k in ("folder", "workspace", "workspace_path", "cwd", "dir", "directory"):
            val = ctx.get(k)
            if isinstance(val, str) and val.strip() and val.strip() not in sig_folders:
                sig_folders.append(val.strip())
        sig_folder = sig_folders[0] if sig_folders else ""
        title_parts = [
            str(ctx.get(k) or "").strip()
            for k in ("title", "name", "ended_name", "subject", "sender", "slug", "ended_workflow")
            if isinstance(ctx.get(k), str) and ctx.get(k).strip()
        ]
        # Collect EVERY string value from context (bounded recursion) so no key
        # that `_matches()` can match (e.g. name, reason, does, ended_workflow,
        # body, what, summary) can evade Client Wall checks (C13-A4).
        all_strings: list[str] = []

        def _collect_strings(obj: Any, depth: int = 0) -> None:
            if depth > 4 or len(all_strings) >= 200:
                return
            if isinstance(obj, str):
                s = obj.strip()
                if s:
                    all_strings.append(s)
            elif isinstance(obj, dict):
                for sub_v in obj.values():
                    _collect_strings(sub_v, depth + 1)
            elif isinstance(obj, (list, tuple)):
                for sub_v in obj:
                    _collect_strings(sub_v, depth + 1)

        _collect_strings(ctx)
        sig_title = " ".join(title_parts)
        # Check chunks under wall.TEXT_MAX so long values cannot push a client
        # name past the scanner window.
        chunks: list[str] = []
        buf: list[str] = []
        buf_len = 0
        for piece in all_strings:
            if len(piece) > 3000:
                if buf:
                    chunks.append(" ".join(buf))
                    buf = []
                    buf_len = 0
                for off in range(0, len(piece), 3000):
                    chunks.append(piece[off : off + 3000])
                continue
            if buf and buf_len + len(piece) + 1 > 3000:
                chunks.append(" ".join(buf))
                buf = [piece]
                buf_len = len(piece)
            else:
                buf.append(piece)
                buf_len += len(piece) + (1 if buf_len else 0)
        if buf:
            chunks.append(" ".join(buf))
        if not chunks:
            chunks = [""]
        for chunk in chunks:
            if not wall.may_tell(
                turn,
                cmap,
                folder=sig_folder,
                title=sig_title,
                files=sig_paths,
                snippet=chunk,
            ):
                return False
        for fstr in sig_folders[1:]:
            if not wall.may_tell(
                turn, cmap, folder=fstr, title=sig_title, files=sig_paths, snippet=chunks[0]
            ):
                return False
        for pstr in sig_paths:
            parent = wall.parent_folder(pstr)
            if parent and not wall.may_tell(
                turn, cmap, folder=parent, title=sig_title, files=[pstr], snippet=chunks[0]
            ):
                return False
        return True
    except Exception:  # noqa: BLE001 — fail closed when Client Wall cannot be verified
        log.debug("wait keeper: signal client wall check failed", exc_info=True)
        return False


def _matches(match: str, context: dict) -> bool:
    if not match:
        return True
    want = match.casefold()
    for v in (context or {}).values():
        if isinstance(v, str) and want in v.casefold():
            return True
    return False


def _signal_data(kind: str, context: dict) -> dict:
    """What a start that ended a wait leaves for later steps (its words are
    outside words: fenced when an agent step reads them)."""
    keep = {}
    for k in ("text", "subject", "sender", "file", "path", "folder", "site", "slug", "title"):
        v = (context or {}).get(k)
        if isinstance(v, str) and v.strip():
            keep[k] = v[:500]
    return {"kind": kind, **keep}


def look_gap(waiting: dict, t: datetime, base_runs: int, max_runs: int) -> int:
    """Minutes to the next look at a file or a check: at least its own
    ``every_minutes`` (never under :data:`CHECK_EVERY_MIN`), and spaced so the
    looks left fit in its share of the run's step limit until its deadline.
    The share is half the steps the run had left when the wait began
    (:func:`look_share`), so a wait as long as 30 days can reach its limit and
    the steps after it still have room."""
    every = max(CHECK_EVERY_MIN, int(_whole(waiting.get("every_minutes")) or CHECK_EVERY_MIN))
    deadline = _parse_iso(waiting.get("deadline"))
    if deadline is None:
        return every
    remaining = max(0.0, (deadline - t).total_seconds() / 60.0)
    left = look_share(base_runs, max_runs) - int(_whole(waiting.get("checks")) or 0)
    if left <= 1:
        spaced = remaining  # the next look is the last one, at the limit
    else:
        spaced = remaining / left
    return max(every, math.ceil(spaced))


def look_share(base_runs: int, max_runs: int) -> int:
    """How many looks a wait may take: half the steps its run had left
    (at least one)."""
    return max(1, (int(max_runs) - int(base_runs)) // 2)


def _may_look_again(waiting: dict, t: datetime) -> bool:
    """At the limit: may it make one last look now, keeping the pacing (no two
    looks closer than :data:`CHECK_EVERY_MIN` minutes)?"""
    last = _last_attempt(waiting)
    return last is None or t - last >= timedelta(minutes=CHECK_EVERY_MIN)


class WaitKeeper:
    """Carries on every run that waits until something (09-c). One per
    daemon (``platform.wait_keeper``). Its loop exists only while a wait is
    parked (nothing moves while idle) and sleeps until the next thing is due;
    a start reaches it through the hub at once. ``spawn(run_id, coro)`` runs
    a resume (the daemon's managed background runner); tests leave it out and
    await :meth:`settle`."""

    def __init__(
        self, platform: Any, orchestrator: Any = None, *,
        spawn: "Callable[[str, Any], Any] | None" = None,
        on_tick: "Callable[[bool, Any], None] | None" = None,
    ) -> None:
        self.platform = platform
        self.orchestrator = orchestrator
        self._spawn = spawn
        self._on_tick = on_tick
        #: run id -> {"waiting", "person", "base_runs"}
        self._armed: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._loop: "asyncio.AbstractEventLoop | None" = None
        self._task: "asyncio.Task | None" = None
        self._wake: "asyncio.Event | None" = None
        self._jobs: set = set()
        self._busy: set[str] = set()
        #: start kind -> the hub's remover of this keeper's waiter
        self._hub_off: dict[str, Callable[[], None]] = {}
        self._stopped = False
        #: When this keeper began watching (the daemon's start), and when its
        #: last look at its list ENDED: a start wait remembers every gap
        #: longer than its loop sleeps (:func:`blind_span`), and one that
        #: began before this keeper did says what it missed.
        self._since = now()
        self._seen_at: "datetime | None" = None
        #: run id -> the spans its plan has not kept yet ((key, span), key
        #: ``blind`` or ``deaf``). Worked out at the top of each tick, before
        #: anything that can fail, and dropped only once ``_write_plan``
        #: kept them: a tick that raised (a locked database as the PC wakes)
        #: loses no span, though ``_seen_at`` moves on (review 3, round 4).
        self._owed: dict[str, list[tuple[str, "tuple[datetime, datetime]"]]] = {}

    # ---- arming --------------------------------------------------------- #

    def start(self, loop: "asyncio.AbstractEventLoop | None" = None) -> None:
        """Arm every parked wait (a restart loses none). On the daemon's loop."""
        self._loop = loop or asyncio.get_event_loop()
        fut = asyncio.ensure_future(self.arm_all(), loop=self._loop)
        self._jobs.add(fut)
        fut.add_done_callback(self._jobs.discard)

    async def stop(self) -> None:
        self._stopped = True
        for off in list(self._hub_off.values()):
            off()
        self._hub_off.clear()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def arm_all(self) -> int:
        """Read every run that waits until something and arm it."""
        rows = await asyncio.to_thread(_waiting_rows, self.platform.engine)
        for row in rows:
            self._arm_row(row)
        self._kick()
        return len(rows)

    def _arm_and_kick(self, row: dict) -> None:
        if self._stopped:
            return
        self._arm_row(row)
        self._kick()

    def _schedule_arm_run(self, run_id: str) -> None:
        if self._stopped:
            return
        fut = asyncio.ensure_future(self.arm_run(run_id))
        self._jobs.add(fut)
        fut.add_done_callback(self._jobs.discard)

    def note_parked(
        self,
        run_id: str,
        *,
        waiting: "dict | None" = None,
        outputs: "dict | None" = None,
        person: "bool | None" = None,
        local_only: "bool | None" = None,
        started_by: "str | None" = None,
        folder: "str | None" = None,
    ) -> None:
        """The engine parked *run_id* (any thread: a schedule's fire runs on
        its own loop). Armed on the keeper's loop — synchronously when the
        caller already holds the parked plan and runs on the keeper's loop,
        avoiding a post-park DB re-read and arming race."""
        loop = self._loop
        if loop is None or self._stopped or loop.is_closed():
            return
        if local_only is None:
            from ..providers.egress import current_scope

            local_only = bool(current_scope().on)
        row = (
            {
                "id": run_id,
                "waiting": dict(waiting),
                "outputs": dict(outputs or {}),
                "person": bool(person),
                "started_by": started_by,
                "folder": str(folder or ""),
                "local_only": bool(local_only),
            }
            if waiting is not None
            else None
        )
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            if row is not None:
                self._arm_and_kick(row)
                return
            self._schedule_arm_run(run_id)
        else:
            if row is not None:
                loop.call_soon_threadsafe(self._arm_and_kick, row)
            else:
                loop.call_soon_threadsafe(self._schedule_arm_run, run_id)

    async def arm_run(self, run_id: str) -> bool:
        rows = await asyncio.to_thread(_waiting_rows, self.platform.engine, [run_id])
        if self._stopped:
            return False
        for row in rows:
            self._arm_row(row)
        self._kick()
        return bool(rows)

    def _arm_row(self, row: dict) -> None:
        waiting = row.get("waiting") or {}
        if waiting.get("kind") != "until":
            return
        from .engine import _leaf_runs

        with self._lock:
            self._armed[row["id"]] = {
                "waiting": waiting,
                "person": bool(row.get("person")),
                "started_by": row.get("started_by"),
                "folder": str(row.get("folder") or waiting.get("workspace") or ""),
                "local_only": bool(row.get("local_only")),
                "base_runs": _leaf_runs(row.get("outputs") or {}),
            }
        self._sync_hub()

    def _forget(self, run_id: str) -> None:
        with self._lock:
            self._armed.pop(run_id, None)
            self._owed.pop(run_id, None)
        self._sync_hub()

    def armed(self) -> list[str]:
        with self._lock:
            return list(self._armed)

    def _hub(self) -> Any:
        hub = getattr(self.platform, "start_hub", None)
        if hub is None:
            from ..triggers.starts import hub_for

            hub = hub_for(getattr(self.platform, "reflex_router", None))
        return hub

    def _sync_hub(self) -> None:
        """One hub waiter per start kind a parked wait listens for, and none
        for a kind nobody waits on (a file wait listens for ``file`` and
        ``download`` starts too, so a watched folder ends it at once)."""
        with self._lock:
            want: set[str] = set()
            for info in self._armed.values():
                w = info["waiting"]
                if w.get("until") == "start" and w.get("start_kind"):
                    want.add(str(w["start_kind"]))
                elif w.get("until") == "file":
                    want.update(("file", "download"))
        hub = self._hub()
        if hub is None:
            return
        for kind in list(self._hub_off):
            if kind not in want:
                self._hub_off.pop(kind)()
        for kind in want:
            if kind not in self._hub_off and not self._stopped:
                self._hub_off[kind] = hub.add_waiter(kind, self.on_signal)

    # ---- the loop ------------------------------------------------------- #

    def _kick(self) -> None:
        if self._stopped or self._loop is None:
            return
        with self._lock:
            empty = not self._armed
        if empty:
            return
        if self._wake is None:
            self._wake = asyncio.Event()
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run(), loop=self._loop)
        else:
            self._wake.set()

    def _next_due(self) -> "datetime | None":
        due: list[datetime] = []
        with self._lock:
            for info in self._armed.values():
                w = info["waiting"]
                for key in ("deadline", "wake_at", "next_check_at"):
                    dt = _parse_iso(w.get(key)) if w.get(key) else None
                    if dt is not None:
                        due.append(dt)
        return min(due) if due else None

    async def _run(self) -> None:
        while not self._stopped:
            with self._lock:
                if not self._armed:
                    break
            due = self._next_due()
            delay = _MAX_SLEEP_S if due is None else (due - now()).total_seconds()
            delay = max(0.0, min(delay, _MAX_SLEEP_S))
            if self._wake is not None:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            ok, exc = True, None
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001 — a wait never takes the daemon down
                ok, exc = False, e
                log.warning("the Wait until keeper's look failed", exc_info=True)
            if self._on_tick is not None:
                try:
                    self._on_tick(ok, exc)
                except Exception:  # noqa: BLE001
                    pass
        self._task = None

    async def tick(self) -> list[str]:
        """Look at every parked wait once: end those that are met or past
        their limit, check those that are due. Returns the run ids it carried
        on (or ended). Called by the loop; tests call it with their clock."""
        try:
            return await self._tick()
        finally:
            self._seen_at = now()

    def _owe(self, rid: str, key: str, span: "tuple[datetime, datetime]") -> None:
        with self._lock:
            owed = self._owed.setdefault(rid, [])
            for i, (k, (a, b)) in enumerate(owed):
                if k == key and span[0] <= b + (_LATE_GRACE if key == "deaf" else timedelta(0)):
                    owed[i] = (k, (min(a, span[0]), max(b, span[1])))
                    return
            owed.append((key, span))

    async def _tick(self) -> list[str]:
        ids = self.armed()
        if not ids:
            return []
        t = now()
        prev = self._seen_at
        # Every armed start wait's spans are worked out FIRST, before
        # anything here can fail, and kept owed until its plan holds them
        # (review 3, round 4): a tick that raises loses none.
        with self._lock:
            plans = [(rid, info["waiting"]) for rid, info in self._armed.items()]
        for rid, w in plans:
            span = blind_span(w, t, prev, self._since)
            if span is not None:
                self._owe(rid, "blind", span)
        kinds = {str(w.get("start_kind") or "") for _rid, w in plans if w.get("until") == "start"}
        deaf = await asyncio.to_thread(deaf_kinds, self.platform, kinds) if kinds else set()
        for rid, w in plans:
            if w.get("until") == "start" and str(w.get("start_kind") or "") in deaf:
                span = deaf_span(w, t, prev, self._since)
                if span is not None:
                    self._owe(rid, "deaf", span)
        rows = await asyncio.to_thread(_waiting_rows, self.platform.engine, ids)
        still = {r["id"] for r in rows}
        for rid in ids:
            if rid not in still:
                self._forget(rid)  # cancelled, stopped or carried on elsewhere
        from ..agents.orchestrator import emergency_stop_on

        stopped = emergency_stop_on(getattr(self.platform, "config", None))
        moved: list[str] = []
        for row in rows:
            rid = row["id"]
            with self._lock:
                info = self._armed.get(rid)
                owed = list(self._owed.get(rid) or [])
            if info is None or rid in self._busy:
                continue
            info["waiting"] = row["waiting"]  # the record's own is the truth
            info["started_by"] = row.get("started_by")
            info["folder"] = str(row.get("folder") or row["waiting"].get("workspace") or "")
            info["local_only"] = bool(row.get("local_only"))
            w = info["waiting"]
            if owed:
                # Kept in the plan before anything else (a restart keeps it,
                # and the step's words read it at the limit); owed until then.
                for key, span in owed:
                    add_span(w, span, key)
                if not await asyncio.to_thread(_write_plan, self.platform.engine, rid, w):
                    self._forget(rid)
                    continue
                with self._lock:
                    self._owed.pop(rid, None)  # kept: only ticks add owed spans
            if stopped and not info["person"]:
                continue  # Emergency stop: nothing nobody pressed Run on moves
            deadline = _parse_iso(w.get("deadline"))
            late = deadline is not None and t >= deadline
            kind = w.get("until")
            # Met wins over the limit: a time whose moment has come carries
            # the run on even when it is also the limit (a wait as long as
            # its limit) or the PC slept past both; a file or a check gets
            # one last look at its limit before the step says it did not
            # happen (when its pacing allows a look then).
            if kind == "time":
                wake = _parse_iso(w.get("wake_at"))
                if wake is not None and t >= wake:
                    if await self._resume(rid, "met", {"words": f"it is {moment_words(t)}."}):
                        moved.append(rid)
                    continue
            elif kind in ("file", "check"):
                if late:
                    look = _may_look_again(w, t)
                else:
                    nxt = _parse_iso(w.get("next_check_at"))
                    look = nxt is None or t >= nxt
                if look:
                    if await self._look(rid, info, t, final=late):
                        moved.append(rid)
                    continue
            if late:
                if await self._resume(rid, "timeout", unwatched(w, self._since)):
                    moved.append(rid)
        return moved

    async def _look(self, rid: str, info: dict, t: datetime, *, final: bool = False) -> bool:
        """One paced look at a file or a check (counted against the run's
        step limit). True when the wait ended. *final*: the look at (or
        past) the limit; when it finds nothing, the wait times out."""
        from .engine import MAX_STEP_RUNS, WorkflowEngine

        w = dict(info["waiting"])
        checks = int(_whole(w.get("checks")) or 0)
        if info["base_runs"] + checks >= MAX_STEP_RUNS:
            return await self._resume(rid, "timeout" if final else "bound", {})
        self._busy.add(rid)
        try:
            import contextlib

            from ..providers.egress import local_only_scope

            # A fresh engine: the look's call still meets the wall of whoever
            # started the run, read from its record (next leaps 44-b,
            # ``engine._app_wall``: a run another app started is told nothing
            # that has an owner, look after look).
            # C6-B2: a Local only workflow's wait checks run inside
            # ``local_only_scope(True)`` so tool/model checks cannot reach outside.
            engine = WorkflowEngine(self.platform, self.orchestrator)
            local = bool(info.get("local_only"))
            with local_only_scope(True) if local else contextlib.nullcontext():
                if w.get("until") == "file":
                    ws = str(w.get("workspace") or "") or None
                    listed = await list_files(
                        engine, rid, str(w.get("folder") or ""), str(w.get("glob") or "*"),
                        ws, (lambda: ws or "."),
                    )
                    if listed.get("problem"):
                        state, said = "unseen", str(listed["problem"])
                    else:
                        seen = set(w.get("seen") or [])
                        new = [n for n in listed["names"] if n not in seen]
                        if new:
                            path = str(Path(listed["path"]) / new[0])
                            w["checks"] = checks + 1
                            await asyncio.to_thread(_write_plan, self.platform.engine, rid, w)
                            return await self._resume(rid, "met", {
                                "words": f"“{new[0]}” is there.",
                                "data": {"name": new[0], "path": path, "new": new[:50]},
                                "outside": True,
                            })
                        state, said = "not_yet", "no new file yet."
                else:
                    state, said = await run_check(engine, rid, w)
            w["checks"] = checks + 1
            if state == "met":
                await asyncio.to_thread(_write_plan, self.platform.engine, rid, w)
                return await self._resume(rid, "met", {"words": str(said), "outside": bool(w.get("outside"))})
            if state == "error":
                await asyncio.to_thread(_write_plan, self.platform.engine, rid, w)
                return await self._resume(rid, "error", {"words": str(said)})
            note_look(w, t, state, said)
            if final:
                await asyncio.to_thread(_write_plan, self.platform.engine, rid, w)
                return await self._resume(rid, "timeout", {})
            gap = look_gap(w, t, info["base_runs"], MAX_STEP_RUNS)
            w["next_check_at"] = _iso(t + timedelta(minutes=gap))
            if await asyncio.to_thread(_write_plan, self.platform.engine, rid, w):
                with self._lock:
                    if rid in self._armed:
                        self._armed[rid]["waiting"] = w
            else:
                self._forget(rid)
            return False
        finally:
            self._busy.discard(rid)

    async def on_signal(self, kind: str, context: dict) -> None:
        """A start reached the hub: end every wait it is for."""
        with self._lock:
            items = list(self._armed.items())
        from ..agents.orchestrator import emergency_stop_on

        stopped = emergency_stop_on(getattr(self.platform, "config", None))
        ctx = context if isinstance(context, dict) else {}
        signal_local = bool(ctx.get("local_only"))
        db_engine = getattr(self.platform, "engine", None)
        for rid, info in items:
            if rid in self._busy or (stopped and not info["person"]):
                continue
            # C13-A4: Never expose Local-only signals (or allow match substring
            # probing over them) to non-Local-only workflows.
            if signal_local and not info.get("local_only"):
                continue
            w = info["waiting"]
            wf_folder = str(info.get("folder") or w.get("workspace") or "")
            started_by = info.get("started_by")
            if w.get("until") == "start" and w.get("start_kind") == kind:
                allowed = await asyncio.to_thread(
                    _signal_wall_ok, db_engine, rid, started_by, wf_folder, kind, ctx, None
                )
                if not allowed:
                    continue
                if _matches(str(w.get("match") or ""), ctx):
                    await self._resume(rid, "met", {
                        "words": f"{_START_WORDS.get(kind, 'a start')} arrived.",
                        "data": _signal_data(kind, ctx),
                        "outside": True,
                    })
            elif w.get("until") == "file" and kind in ("file", "download"):
                folder = str(w.get("folder") or "")
                seen = set(w.get("seen") or [])
                glob = str(w.get("glob") or "*")
                from .logic import wildcard_match

                import os

                want = os.path.normcase(os.path.abspath(folder)) if folder else ""
                for p in str(ctx.get("path") or "").splitlines():
                    pp = Path(p.strip())
                    if not p.strip() or pp.name in seen:
                        continue
                    # Text only (no disk on the loop): the same folder?
                    same = bool(want) and os.path.normcase(os.path.abspath(str(pp.parent))) == want
                    if same and wildcard_match(pp.name, glob):
                        allowed = await asyncio.to_thread(
                            _signal_wall_ok,
                            db_engine,
                            rid,
                            started_by,
                            wf_folder,
                            kind,
                            ctx,
                            [str(pp), folder],
                        )
                        if not allowed:
                            continue
                        await self._resume(rid, "met", {
                            "words": f"“{pp.name}” is there.",
                            "data": {"name": pp.name, "path": str(pp)},
                            "outside": True,
                        })
                        break

    async def _resume(self, rid: str, reason: str, detail: dict) -> bool:
        """Claim the run (compare-and-set) and carry it on. False when
        something else got there first."""
        self._busy.add(rid)
        try:
            record = await asyncio.to_thread(claim, self.platform.engine, rid)
        finally:
            self._busy.discard(rid)
        self._forget(rid)
        if record is None:
            return False
        from .engine import WorkflowEngine

        engine = WorkflowEngine(self.platform, self.orchestrator)
        coro = engine.resume_after_wait(record, reason, detail)
        task = None
        if self._spawn is not None:
            # None: queued behind a full set of slots (it starts when one
            # frees), or refused while the daemon drains (the runner closed
            # it; the start-up reconcile marks the run Interrupted).
            task = self._spawn(rid, coro)
        else:
            task = asyncio.ensure_future(coro)
        if isinstance(task, asyncio.Future):
            self._jobs.add(task)
            task.add_done_callback(self._jobs.discard)
        return True

    async def settle(self) -> None:
        """Tests: wait for every resume this keeper started."""
        from ..core.tasks import drain_tasks

        await drain_tasks(self._jobs)
