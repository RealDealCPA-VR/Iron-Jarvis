"""THE RESULT OF A CHANGE YOU ACCEPTED, IN NUMBERS (18-a, build-out plan
R2.8, idea 18 "Proof that a change helped"). PURE: no database, no model, no
clock of its own (``now`` is always passed in).

``improve/results`` reads the records and hands each change's tasks here;
this module splits them at the moment the change was accepted, counts each
side and says, in words built from the numbers alone, what happened. One
counter per kind:

* :func:`count_coach` (an agent's instructions, ``hands_off``): the agent's
  own runs, as ``eval.autonomy`` counts an agent run (a Continue follow-up is
  a nudge on the run it continues, never a task of its own); a task is GOOD
  when it ended well (``outcome == "completed"``) and the person did not
  have to help (``autonomy.helped``: no nudge, no answered question or card,
  no retry);
* :func:`count_skill` (a new skill) and :func:`count_refine` (an improved
  skill), ``ended_well``: the tasks that loaded the skill, GOOD when the
  task ended well by the skill learner's own record (its ``OutcomeRecord``,
  else the run's status);
* :func:`habit_sides` (a working habit, ``team_record``):
  ``agents/team_measure.measure`` exactly as Settings › Model team shows it.
* 18-c: :func:`count_lesson` (a lesson for coding sessions, ``hands_off``:
  the coding tasks in its folder, split as an agent's runs);
  :func:`count_tool` (a tool that was made, ``calls_worked``: every call in
  its two weeks, no before, no verdict); :func:`count_times` (a kept
  preference, ``corrections``, and an added extension, ``misses``: how
  often, in the :data:`AFTER_DAYS` days before the accept and since, with
  the owner's chat tasks there as the work; an extension has no verdict).
  :data:`NOT_MEASURED_WHY`: the kinds with nothing honest to count (a
  memory tidy-up), each with its one sentence and never a number.
* 21-c: :func:`self_fix_sides` (a kept fix to Iron Jarvis): how often its
  problem happened in the week before and the week from the first start of
  a version that holds it (:data:`WAITS_FOR` until one has started).

THE RULES, FIXED HERE BEFORE ANY RECORD IS READ (the held-out rule: they are
never moved after reading which changes they flag):

* A task belongs to the side its own START is on: a run that began before
  the accept counts BEFORE, however late it finished.
* AFTER: from the accept to :data:`AFTER_MAX` tasks or :data:`AFTER_DAYS`
  days, whichever comes first, and never past the next accepted change of
  the same thing (``until``: from then on the work ran under that one). A
  NEW skill has no before side to match, so it counts EVERY task in those
  days (no :data:`AFTER_MAX`), and its words say which days they were:
  "since" only while the two weeks are still running.
* BEFORE: the SAME number of tasks just before the accept, at most
  :data:`BEFORE_DAYS` days back.
* Under :data:`MIN_TASKS` on either side there are NO verdict and no "before
  and after" sentence: only "Not enough work yet" (D-18.1).
* VERDICT: the share of good tasks fell by :data:`SHIFT` (20 points) or more
  is ``worse``, rose by 20 or more is ``better``, anything between is
  ``same``. Compared EXACTLY with ``fractions.Fraction`` (``0.6 - 0.4`` is
  ``0.19999999999999996`` in floating point; a fall of exactly 20 points is
  worse: the ``agents/team_measure`` lesson). A new skill has no before, so
  no verdict; a habit says only ``worse`` (``team_measure.worse``).
* The words say "since" and "before", never "because": the work itself may
  have got easier.

A verdict is SHOWN, never acted on. Nothing here (or anywhere in 18-a)
undoes a change; 18-b offers the undo, and only the owner's press does it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Iterable

#: Fewer tasks than this on a side: "Not enough work yet" (D-18.1).
MIN_TASKS = 5
#: The after side ends at this many tasks…
AFTER_MAX = 10
#: …or this many days after the accept (D-18.1), whichever comes first.
AFTER_DAYS = 14
#: The before side reaches back at most this far.
BEFORE_DAYS = 30
#: A day after the after side's last day its numbers stop moving (a run
#: that started inside it and was still running at a check has ended by
#: then), so the row is not measured again.
SETTLE_DAYS = 1
#: The share that must move for a verdict: 20 points, exactly.
SHIFT = Fraction(1, 5)

# The states of a result (``ChangeResultRecord.state``).
WAITING, NOT_ENOUGH, READY, NOT_MEASURED = "waiting", "not_enough", "ready", "not_measured"
# Its verdicts ("" = no comparison).
BETTER, SAME, WORSE = "better", "same", "worse"
# What is counted.
HANDS_OFF, ENDED_WELL, TEAM_RECORD = "hands_off", "ended_well", "team_record"
# Why the after side ended (``Counted.ended``). 21-c: ``without``, a
# version of Iron Jarvis KNOWN to lack the fix started (never counted as
# after); ``unread`` (review 4), one NOT KNOWN either way started (its
# release tag not in the source folder, say): never counted as after, never
# said to lack it, and NEVER final, so the next count reads it again.
ENDED_DAYS, ENDED_NEXT, ENDED_REMOVED, ENDED_WITHOUT = "days", "next", "removed", "without"
ENDED_UNREAD = "unread"

KIND_COACH, KIND_SKILL, KIND_REFINE, KIND_HABIT = "coach", "skill", "skill_refine", "habit"
# 18-c: every other kind of change the owner accepts.
KIND_LESSON, KIND_PREFERENCE, KIND_TOOL = "lesson", "preference", "tool"
KIND_EXTENSION, KIND_SELF_FIX, KIND_TIDY_UP = "extension", "self_fix", "tidy_up"
# 18-c: what those kinds count. ``corrections``: the same correction again
# (a kept preference); ``calls_worked``: a tool's calls that worked;
# ``misses``: asks for something with no way to do it (an extension).
CORRECTIONS, CALLS_WORKED, MISSES = "corrections", "calls_worked", "misses"
#: 18-c: the kinds with nothing honest to count, each with the ONE sentence
#: that says why. They never carry a number (``state`` ``not_measured``).
NOT_MEASURED_WHY = {
    KIND_TIDY_UP: "Not measured: a tidy-up changes notes, not how work goes.",
}
#: 21-c: the kinds that WAIT for something before they can be counted, each
#: with the ONE sentence that says what (``state`` ``waiting``, no number):
#: a kept fix to Iron Jarvis is counted from the first start of a version
#: that holds it (``improve/fix_proof.after_window``).
WAITS_FOR = {
    KIND_SELF_FIX: ("Not measured yet: a fix to Iron Jarvis is counted once a version that contains it is "
                    "installed."),
}
#: 21-c: a kept fix is counted over this many whole days on each side of
#: the first start of a version that holds it (a week, as its item counted
#: the failures that made it).
SELF_FIX_DAYS = 7
#: 21-c: what a fix's counted thing is, by where the fix came from
#: (``SelfFixRecord.source``): ``(what happened, in words with {thing} and
#: {times}; the work it happened in; graded: each piece of work either
#: failed or did not, so a share and a verdict)``.
SELF_FIX_COUNTS = {
    "tool_failures": ("{thing} failed {times}", "uses", True),
    "fix_request": ("this problem came up {times}", "coding sessions", False),
    "missing": ("you asked for this {times} with no way to do it", "chat tasks", False),
}
#: 18-c: the kinds counted as how OFTEN something happened in two equal
#: stretches of days (:data:`AFTER_DAYS` before the accept and after it),
#: with the owner's chat tasks in those days as the work (:data:`MIN_TASKS`
#: on each side, D-18.1).
COUNT_KINDS = (KIND_PREFERENCE, KIND_EXTENSION)

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def naive(at: Any) -> "datetime | None":
    """A stamp as SQLite keeps it (naive UTC); ISO text is read too; None
    when unreadable."""
    if isinstance(at, str):
        text = at.strip()
        if not text:
            return None
        try:
            at = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(at, datetime):
        return None
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)
    return at


def day_words(at: Any, now: Any = None) -> str:
    """"12 March" in this PC's own time (the year too when it is not this
    year's). English month names, whatever the PC's locale."""
    when = naive(at)
    if when is None:
        return ""
    local = when.replace(tzinfo=timezone.utc).astimezone()
    ref = naive(now)
    this_year = ref.replace(tzinfo=timezone.utc).astimezone().year if ref is not None else local.year
    text = f"{local.day} {_MONTHS[local.month - 1]}"
    return text if local.year == this_year else f"{text} {local.year}"


# --------------------------------------------------------------------------- #
# one task, one side
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Outcome:
    """One task: when it STARTED (naive UTC) and whether it counts as good."""

    start: datetime
    good: bool


@dataclass(frozen=True)
class Side:
    """One side of an accept: ``n`` tasks, ``good`` of them good (None for a
    habit, whose record is several numbers: ``detail`` is the Model team's
    own side view), and the side's numbers in words."""

    n: int = 0
    good: "int | None" = 0
    words: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def enough(self) -> bool:
        return self.n >= MIN_TASKS

    @property
    def share(self) -> "Fraction | None":
        if not self.n or self.good is None:
            return None
        return Fraction(self.good, self.n)

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = {"n": self.n, "good": self.good, "words": self.words}
        if self.detail:
            out["detail"] = dict(self.detail)
        return out

    @classmethod
    def from_view(cls, raw: Any) -> "Side | None":
        """A stored side, or None when there is none (never measured: no
        numbers, never zeros)."""
        if not isinstance(raw, dict) or not isinstance(raw.get("n"), int) or isinstance(raw.get("n"), bool):
            return None
        good = raw.get("good")
        if good is not None and (not isinstance(good, int) or isinstance(good, bool)):
            return None
        detail = raw.get("detail")
        return cls(n=max(0, raw["n"]), good=good, words=str(raw.get("words") or ""),
                   detail=dict(detail) if isinstance(detail, dict) else {})


@dataclass(frozen=True)
class Counted:
    """A change's two sides and where its after side ends (``end``) and why
    (``ended``: :data:`ENDED_DAYS`, :data:`ENDED_NEXT`, :data:`ENDED_REMOVED`)."""

    before: Side
    after: Side
    end: datetime
    ended: str
    #: A habit only: ``team_measure``'s own flag (its rule, not this one's).
    worse: bool = False


def after_end(accepted_at: datetime, until: "datetime | None" = None) -> tuple[datetime, str]:
    """Where the after side ends: :data:`AFTER_DAYS` after the accept, or the
    next accepted change of the same thing when that came sooner."""
    end = accepted_at + timedelta(days=AFTER_DAYS)
    nxt = naive(until)
    if nxt is not None and accepted_at <= nxt < end:
        return nxt, ENDED_NEXT
    return end, ENDED_DAYS


def split(tasks: Iterable[Outcome], accepted_at: Any, *, until: Any = None,
          cap: "int | None" = AFTER_MAX) -> tuple[list[Outcome], list[Outcome], datetime, str]:
    """``(before, after, end, ended)`` by the rules in the module docstring.
    A task whose start is unreadable is on neither side. ``cap``: the after
    side's most tasks (None: every task until ``end``, a new skill's)."""
    accepted = naive(accepted_at)
    if accepted is None:
        raise ValueError("a change with no time it was accepted cannot be split")
    end, ended = after_end(accepted, naive(until))
    known = sorted((t for t in tasks if isinstance(t.start, datetime)), key=lambda t: t.start)
    after = [t for t in known if accepted <= t.start < end]
    if cap is not None:
        after = after[:cap]
    floor = accepted - timedelta(days=BEFORE_DAYS)
    earlier = [t for t in known if floor <= t.start < accepted]
    before = earlier[-len(after):] if after else []
    return before, after, end, ended


def _side(tasks: list[Outcome], phrase: str) -> Side:
    good = sum(1 for t in tasks if t.good)
    return Side(n=len(tasks), good=good, words=phrase.format(good=good, n=len(tasks)))


def count_coach(tasks: Iterable[Outcome], accepted_at: Any, *, until: Any = None) -> Counted:
    """An agent's instructions: its runs, good = ended well with no help."""
    before, after, end, ended = split(tasks, accepted_at, until=until)
    phrase = "{good} of {n} tasks without help"
    return Counted(_side(before, phrase), _side(after, phrase), end, ended)


def count_skill(tasks: Iterable[Outcome], accepted_at: Any, *, until: Any = None) -> Counted:
    """A NEW skill: EVERY task that loaded it in its after side's days (it
    had no before, so there is no number of tasks to match)."""
    _before, after, end, ended = split(tasks, accepted_at, until=until, cap=None)
    return Counted(Side(), _side(after, "used in {n} tasks; {good} ended well"), end, ended)


def count_refine(tasks: Iterable[Outcome], accepted_at: Any, *, until: Any = None) -> Counted:
    """An IMPROVED skill: the tasks that loaded it, before and after."""
    before, after, end, ended = split(tasks, accepted_at, until=until)
    phrase = "{good} of {n} tasks ended well"
    return Counted(_side(before, phrase), _side(after, phrase), end, ended)


def count_lesson(tasks: Iterable[Outcome], accepted_at: Any, *, until: Any = None) -> Counted:
    """18-c: a lesson for coding sessions: the coding tasks in its folder
    (``eval.autonomy``'s own tasks, surface ``build``), good = ended well
    with no help, split as an agent's runs are."""
    before, after, end, ended = split(tasks, accepted_at, until=until)
    phrase = "{good} of {n} coding tasks without help"
    return Counted(_side(before, phrase), _side(after, phrase), end, ended)


def count_tool(calls: Iterable[Outcome], accepted_at: Any, *, until: Any = None) -> Counted:
    """18-c: a NEW tool: EVERY call of it in its after side's days, good =
    the call worked (it had no before, as a new skill has none)."""
    _before, after, end, ended = split(calls, accepted_at, until=until, cap=None)
    return Counted(Side(), _side(after, "used {n} times; {good} worked"), end, ended)


def _times(n: Any) -> str:
    k = n if isinstance(n, int) and not isinstance(n, bool) else 0
    return "1 time" if k == 1 else f"{k} times"


def times_of(side: Side) -> int:
    """How often the counted thing happened on a side (``detail.times``)."""
    got = side.detail.get("times")
    return max(0, got) if isinstance(got, int) and not isinstance(got, bool) else 0


def count_times(tasks: Iterable[Outcome], hits: Iterable[Any], accepted_at: Any, *, until: Any = None,
                graded: bool = True) -> Counted:
    """18-c, :data:`COUNT_KINDS`: how often something happened in the
    :data:`AFTER_DAYS` days BEFORE the accept and from the accept to the end
    of its after side (two equal stretches of days, never a number of
    tasks: what is counted is rare). ``tasks``: the owner's chat tasks in
    those days, the work (a task is on the side its start is on; good = the
    thing did not happen in it); ``hits``: when it happened (a stamp that
    cannot be read is on neither side). A side's ``detail.times`` is how
    often. ``graded`` False: no share, so no verdict (an extension)."""
    accepted = naive(accepted_at)
    if accepted is None:
        raise ValueError("a change with no time it was accepted cannot be split")
    end, ended = after_end(accepted, naive(until))
    floor = accepted - timedelta(days=AFTER_DAYS)
    known = [t for t in tasks if isinstance(t.start, datetime)]
    stamps = [h for h in (naive(x) for x in hits) if h is not None]

    def side(lo: datetime, hi: datetime) -> Side:
        mine = [t for t in known if lo <= t.start < hi]
        times = sum(1 for h in stamps if lo <= h < hi)
        good = sum(1 for t in mine if t.good) if graded else None
        return Side(n=len(mine), good=good, words=f"{_times(times)} in {len(mine)} tasks", detail={"times": times})

    return Counted(side(floor, accepted), side(accepted, end), end, ended)


def self_fix_sides(before: tuple[int, int], after: tuple[int, int], *, source: str, thing: str, version: str,
                   start: Any, days: int, ended: str, upto: str = "") -> Counted:
    """21-c: a kept fix to Iron Jarvis: ``(work, times)`` on each side of the
    first start of ``version`` (one that holds it), over ``days`` whole days
    each (:data:`SELF_FIX_DAYS`, fewer when a version without it started
    sooner, ``ended`` :data:`ENDED_WITHOUT`, or one not known either way,
    :data:`ENDED_UNREAD`; ``upto`` names that version). A side's ``detail``
    keeps how often (``times``) and what the words need. Graded sources
    (:data:`SELF_FIX_COUNTS`): good = the work that did not fail."""
    begin = naive(start)
    if begin is None:
        raise ValueError("a fix with no version start cannot be split")
    _what, _unit, graded = SELF_FIX_COUNTS.get(source, SELF_FIX_COUNTS["fix_request"])
    detail = {"source": source, "thing": thing, "version": version, "from": begin.isoformat(),
              "days": max(0, int(days)), "upto": str(upto or "")}

    def side(raw: tuple[int, int]) -> Side:
        n, times = max(0, int(raw[0])), max(0, int(raw[1]))
        good = max(0, n - times) if graded else None
        return Side(n=n, good=good, words=f"{_times(times)} in {n}", detail={**detail, "times": times})

    return Counted(side(before), side(after), begin + timedelta(days=max(0, int(days))), ended)


def _team_side(raw: Any) -> Side:
    view = raw if isinstance(raw, dict) else {}
    pieces = view.get("pieces")
    n = pieces if isinstance(pieces, int) and not isinstance(pieces, bool) else 0
    return Side(n=max(0, n), good=None, words=f"{n} pieces of work", detail=dict(view))


def habit_sides(measure_view: dict[str, Any], accepted_at: Any, *, removed_at: Any = None,
                now: Any = None) -> Counted:
    """A working habit: ``team_measure.Measure.view()`` as Settings › Model
    team carries it. Its after side runs to its removal, or to now."""
    end = naive(removed_at) or naive(now) or naive(accepted_at) or datetime(1970, 1, 1)
    return Counted(_team_side(measure_view.get("before")), _team_side(measure_view.get("after")), end,
                   ENDED_REMOVED if naive(removed_at) is not None else "",
                   worse=measure_view.get("worse") is True)


# --------------------------------------------------------------------------- #
# the judgement: state, verdict and the words (from the numbers alone)
# --------------------------------------------------------------------------- #
def verdict(before: Side, after: Side) -> str:
    """``better`` | ``same`` | ``worse`` by the fixed rule, or "" when either
    side has under :data:`MIN_TASKS` tasks or no share."""
    if not (before.enough and after.enough):
        return ""
    b, a = before.share, after.share
    if b is None or a is None:
        return ""
    if b - a >= SHIFT:
        return WORSE
    if a - b >= SHIFT:
        return BETTER
    return SAME


@dataclass(frozen=True)
class Judged:
    state: str
    verdict: str
    words: str
    #: The after side can take no more work (its window is over).
    over: bool
    #: Its numbers stop moving: it is not measured again.
    final: bool


def _pair(raw: Any, key: str) -> "tuple[int, int] | None":
    if not isinstance(raw, dict):
        return None
    of, x = raw.get("of"), raw.get(key)
    if not isinstance(of, int) or not isinstance(x, int) or isinstance(of, bool) or of <= 0:
        return None
    return min(max(0, x), of), of


def _per(raw: Any) -> "float | None":
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def _num(v: float) -> str:
    text = f"{round(v, 2):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def habit_numbers(before: Side, after: Side) -> str:
    """The Model team's own line, part by part, each only when both sides
    have it: "first-pass approval 2 of 6 → 5 of 7 · confirmed findings per
    piece 0.5 → 0.2 · checks passed 3 of 5 → 6 of 6" (``lib/modelTeam.
    measureWords``)."""
    b, a = before.detail, after.detail
    parts: list[str] = []
    bf, af = _pair(b.get("first_pass"), "approved"), _pair(a.get("first_pass"), "approved")
    if bf and af:
        parts.append(f"first-pass approval {bf[0]} of {bf[1]} → {af[0]} of {af[1]}")
    bp, ap = _per(b.get("confirmed_per_piece")), _per(a.get("confirmed_per_piece"))
    if bp is not None and ap is not None:
        parts.append(f"confirmed findings per piece {_num(bp)} → {_num(ap)}")
    bc, ac = _pair(b.get("checks"), "passed"), _pair(a.get("checks"), "passed")
    if bc and ac:
        parts.append(f"checks passed {bc[0]} of {bc[1]} → {ac[0]} of {ac[1]}")
    return " · ".join(parts)


def judge(kind: str, counted: Counted, *, accepted_at: Any, now: Any, name: str = "") -> Judged:
    """The state, the verdict and the ONE sentence for a counted change. The
    words are built from the numbers alone (never a model's), and say
    "since" and "before", never "because"."""
    moment = naive(now) or datetime.now(timezone.utc).replace(tzinfo=None)
    day = day_words(accepted_at, moment)
    b, a = counted.before, counted.after
    if kind == KIND_HABIT:
        removed = counted.ended == ENDED_REMOVED
        over = removed
        final = removed and moment >= counted.end + timedelta(days=SETTLE_DAYS)
        gone = day_words(counted.end, moment) if removed else ""
        if not a.enough:
            words = (f"Not enough work to tell: {a.n} of {MIN_TASKS} pieces of work before you removed it "
                     f"on {gone}." if removed else
                     f"Not enough work yet: {a.n} of {MIN_TASKS} pieces of work since you accepted this on {day}.")
            return Judged(NOT_ENOUGH, "", words, over, final)
        if not b.enough:
            return Judged(NOT_ENOUGH, "", f"Not enough earlier work to compare: {b.n} of {MIN_TASKS} pieces of "
                          f"work before you accepted this on {day}.", over, final)
        numbers = habit_numbers(b, a)
        head = f"From {day} until you removed it on {gone}" if removed else f"Since you accepted this on {day}"
        words = (f"{head}: {numbers}." if numbers else
                 f"{head}, no piece of work was judged the same way before and after.")
        return Judged(READY, WORSE if counted.worse else "", words, over, final)

    over = moment >= counted.end
    final = moment >= counted.end + timedelta(days=SETTLE_DAYS)
    if kind == KIND_SELF_FIX:
        return _judge_self_fix(counted, moment, over, final)
    if kind == KIND_TOOL:
        return _judge_tool(a, day, over, final)
    if kind in COUNT_KINDS:
        return _judge_times(kind, counted, day, over, final, name)
    if not a.enough:
        if not over:
            words = f"Not enough work yet: {a.n} of {MIN_TASKS} tasks since you accepted this on {day}."
        elif counted.ended == ENDED_NEXT:
            words = (f"Not enough work to tell: {a.n} of {MIN_TASKS} tasks between your accept on {day} and the "
                     "next change to it.")
        else:
            words = (f"Not enough work to tell: {a.n} of {MIN_TASKS} tasks in the two weeks after you accepted "
                     f"this on {day}.")
        return Judged(NOT_ENOUGH, "", words, over, final)
    if kind == KIND_SKILL:
        # Every use in the after side's days, and the words say which days:
        # "since" only while they are still running.
        if not over:
            span = f"since you accepted it on {day}"
        elif counted.ended == ENDED_NEXT:
            span = f"between your accept on {day} and the next change to it"
        else:
            span = f"in the two weeks after you accepted it on {day}"
        return Judged(READY, "", f"Used in {a.n} tasks {span}; {a.good} ended well.", over, final)
    if not b.enough:
        return Judged(NOT_ENOUGH, "", f"Not enough earlier work to compare: {b.n} of {MIN_TASKS} tasks in the "
                      f"{BEFORE_DAYS} days before you accepted this on {day}.", over, final)
    if kind == KIND_REFINE:
        words = (f"Since you accepted this on {day}, tasks that used {name} ended well {a.good} of {a.n} times. "
                 f"Before, it was {b.good} of {b.n}.")
    elif kind == KIND_LESSON:
        words = (f"Since you accepted this on {day}, coding tasks in {name} finished {a.good} of {a.n} without "
                 f"help. Before, it was {b.good} of {b.n}.")
    else:
        words = (f"Since you accepted this on {day}, {name} finished {a.good} of {a.n} tasks without help. "
                 f"Before, it was {b.good} of {b.n}.")
    return Judged(READY, verdict(b, a), words, over, final)


def _judge_tool(a: Side, day: str, over: bool, final: bool) -> Judged:
    """18-c: a new tool: every call in its two weeks, and which worked."""
    if not a.enough:
        words = (f"Not enough use yet: {a.n} of {MIN_TASKS} uses since it was made on {day}." if not over else
                 f"Not enough use to tell: {a.n} of {MIN_TASKS} uses in the two weeks after it was made on {day}.")
        return Judged(NOT_ENOUGH, "", words, over, final)
    span = f"since it was made on {day}" if not over else f"in the two weeks after it was made on {day}"
    return Judged(READY, "", f"Used {a.n} times {span}; {a.good} worked.", over, final)


def _judge_times(kind: str, counted: Counted, day: str, over: bool, final: bool, name: str) -> Judged:
    """18-c, :data:`COUNT_KINDS`: how often, in the two weeks before and
    since. "Since" only while the after side's days run."""
    b, a = counted.before, counted.after
    if kind == KIND_EXTENSION:
        moment_words = f"Iron Jarvis first used {name} on {day}"
    else:
        moment_words = f"you accepted this on {day}"
    if not a.enough:
        if not over:
            words = f"Not enough work yet: {a.n} of {MIN_TASKS} tasks since {moment_words}."
        else:
            words = f"Not enough work to tell: {a.n} of {MIN_TASKS} tasks in the two weeks after {moment_words}."
        return Judged(NOT_ENOUGH, "", words, over, final)
    if not b.enough:
        return Judged(NOT_ENOUGH, "", f"Not enough earlier work to compare: {b.n} of {MIN_TASKS} tasks in the two "
                      f"weeks before {moment_words}.", over, final)
    bt, at = times_of(b), times_of(a)
    tail = f" Since: {at}." if not over else f" In the two weeks after: {at}."
    if kind == KIND_EXTENSION:
        head = f"You asked for this {_times(bt)} in the two weeks before {moment_words}, with no way to do it."
        return Judged(READY, "", head + tail, over, final)
    head = f"You corrected this {_times(bt)} in the two weeks before."
    return Judged(READY, verdict(b, a), head + tail, over, final)


def _days(n: int) -> str:
    return "the week" if n == SELF_FIX_DAYS else ("the day" if n == 1 else f"the {n} days")


def _judge_self_fix(counted: Counted, moment: datetime, over: bool, final: bool) -> Judged:
    """21-c: "Since version 1.552.0 was installed on 12 March, the PDF reader
    failed 0 times in 12 uses. In the week before, 5 times in 9." Built
    from the numbers alone; "since" only while its days run."""
    b, a = counted.before, counted.after
    d = a.detail
    source = str(d.get("source") or "")
    what, unit, graded = SELF_FIX_COUNTS.get(source, SELF_FIX_COUNTS["fix_request"])
    days = d.get("days") if isinstance(d.get("days"), int) and not isinstance(d.get("days"), bool) else 0
    since = f"version {d.get('version') or ''} was installed on {day_words(d.get('from'), moment)}"
    unread = counted.ended == ENDED_UNREAD
    # Review 4: a version not known either way may hold the fix: its count is
    # read again at the next check, never settled, never said to lack it.
    final = final and not unread
    later = f"version {d.get('upto')}" if d.get("upto") else "a later version"
    if days < 1:
        if unread:
            return Judged(NOT_ENOUGH, "", f"Not enough time to tell yet: {later} started within a day after "
                          f"{since}, and whether it contains the fix is not known yet.", True, final)
        return Judged(NOT_ENOUGH, "", f"Not enough time to tell: a version without the fix started within a day "
                      f"after {since}.", True, final)
    span = _days(days)
    cut = (f" (until {later} started; whether it contains the fix is not known yet)" if unread else
           " (until a version without the fix started)" if counted.ended == ENDED_WITHOUT else "")
    if not a.enough:
        words = (f"Not enough {unit} yet: {a.n} of {MIN_TASKS} since {since}." if not over else
                 f"Not enough {unit} to tell: {a.n} of {MIN_TASKS} in {span} after {since}{cut}.")
        return Judged(NOT_ENOUGH, "", words, over, final)
    if not b.enough:
        return Judged(NOT_ENOUGH, "", f"Not enough earlier {unit} to compare: {b.n} of {MIN_TASKS} in {span} "
                      f"before {since}.", over, final)
    head = f"Since {since}" if not over else f"In {span} after {since}{cut}"
    did = what.format(thing=str(d.get("thing") or "it"), times=_times(times_of(a)))
    words = f"{head}, {did} in {a.n} {unit}. In {span} before, {_times(times_of(b))} in {b.n}."
    return Judged(READY, verdict(b, a) if graded else "", words, over, final)


#: 18-b: the head of a result that may be making things worse.
WORSE_HEAD = "This change may be making things worse"


def warning_words(kind: str, before: Side, after: Side) -> str:
    """18-b: what a WORSE result reads while its warning shows, built from
    its numbers alone: "This change may be making things worse: 4 of 10
    without help since, 7 of 10 before." (an agent's instructions), "… 4 of
    10 tasks ended well since, 7 of 10 before." (an improved skill), and a
    working habit's Model team numbers. "may", "since" and "before", never
    "because": the work itself may have changed."""
    b, a = before, after
    if kind == KIND_HABIT:
        numbers = habit_numbers(b, a)
        return (f"{WORSE_HEAD}. Before and since: {numbers}." if numbers
                else f"{WORSE_HEAD}, by the Model team's own record.")
    if kind == KIND_PREFERENCE:
        return (f"{WORSE_HEAD}: you corrected this {_times(times_of(a))} since, {_times(times_of(b))} in the two "
                "weeks before.")
    if kind == KIND_SELF_FIX:
        thing = str(a.detail.get("thing") or "it")
        return (f"{WORSE_HEAD}: {thing} failed {_times(times_of(a))} in {a.n} uses since version "
                f"{a.detail.get('version') or ''}, {_times(times_of(b))} in {b.n} before.")
    what = ("tasks ended well" if kind == KIND_REFINE else
            "coding tasks without help" if kind == KIND_LESSON else "without help")
    return f"{WORSE_HEAD}: {a.good} of {a.n} {what} since, {b.good} of {b.n} before."


__all__ = [
    "AFTER_DAYS", "AFTER_MAX", "BEFORE_DAYS", "BETTER", "CALLS_WORKED", "CORRECTIONS", "COUNT_KINDS", "Counted",
    "KIND_EXTENSION", "KIND_LESSON", "KIND_PREFERENCE", "KIND_SELF_FIX", "KIND_TIDY_UP", "KIND_TOOL", "MISSES",
    "NOT_MEASURED_WHY", "SELF_FIX_COUNTS", "SELF_FIX_DAYS", "WAITS_FOR", "count_lesson", "count_times", "count_tool",
    "self_fix_sides", "times_of", "ENDED_DAYS", "ENDED_NEXT", "ENDED_REMOVED", "ENDED_UNREAD", "ENDED_WITHOUT",
    "ENDED_WELL", "HANDS_OFF", "Judged", "KIND_COACH", "KIND_HABIT", "KIND_REFINE", "KIND_SKILL", "MIN_TASKS",
    "NOT_ENOUGH", "NOT_MEASURED", "Outcome", "READY", "SAME", "SETTLE_DAYS", "SHIFT", "Side", "TEAM_RECORD",
    "WAITING", "WORSE", "WORSE_HEAD", "after_end", "count_coach", "count_refine", "count_skill", "day_words",
    "habit_numbers", "habit_sides", "judge", "naive", "split", "verdict", "warning_words",
]
