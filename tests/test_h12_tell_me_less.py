"""H-12 (a fix of 08-c, v1.702.0): Tell me less keeps a goal QUIET, never
SLOWER, and never calls real work "nothing new".

THE DEFECT. ``goals/wake.decide_report`` read Tell me less BEFORE what the try
did, so on Tell me less every woken try that did not finish was recorded as
``nothing_new``, even one that changed files or whose check said something
new. The card then said "Its last try found nothing new" (false), and since a
woken ``nothing_new`` adds to the streak, every three such tries DOUBLED the
goal's gap between tries, up to a day: a goal making progress slowed down
because the user asked to hear less.

THE RULE NOW.
* Tell me less still writes no report for such a try, under its OWN reason,
  ``asked_less``, and the card says so in true words.
* The streak counts ONLY a try that really had nothing new (nothing changed by
  the ledger AND its check said the same), with or without Tell me less; a try
  that changed something or whose check is new resets the streak and the
  widened gap, told or not.
* "Or needs you" (the Handbook's Tell me less): a try that left a question
  unanswered (the ledger's ``unanswered_asks`` or its "needs you" verdict, or
  a receipt that could not be read) is told under Tell me less, inside the
  same three a day; a try after which the goal STOPPED because its tries kept
  failing (the breaker) is told always, like its finish; a budget used up is
  told by its own one report. A failure the goal goes on from is not.
* An unknown reason in the books never reads as the nothing-new words.

Pure tests for the rule; the real daemon (``create_app``: the real engine, its
report writer counted as it is called, the real routes) for the rest. The
try's run is the only stand-in (``orchestrator.run_session``); what the
ledger says a try did is set per try through the engine's own receipt reader
(``GoalEngine._try_receipt``); time comes from the waker's injected clock.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import chat_delivery
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.goals.models import BREAKER_MAX_FAILURES, GoalContractRecord

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-h12-tell-less"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
NOTHING = {"found": True, "files_created": [], "files_changed": [], "revertable": 0, "unanswered_asks": 0}
A_FILE = {**NOTHING, "files_created": ["quotes.md"]}
#: The card's line for a try Tell me less kept quiet: the literal words.
ASKED_LESS = "You asked it to tell you less, so it did not tell you about its last try."
NOTHING_NEW = "Its last try found nothing new, so it did not tell you."
CAPPED = "It already told you 3 times today, so it did not tell you about its last try."


# --------------------------------------------------------------------------- #
# the rule, pure
# --------------------------------------------------------------------------- #


def _goal_row(tell: str = "less") -> GoalContractRecord:
    return GoalContractRecord(name="quotes", contract_text="Get every supplier quote in.", tell=tell,
                              chat_thread_id=CHAT, wake_json=W.wake_record([{"kind": "webhook"}]))


def _try(state: dict, goal: GoalContractRecord, i: int, *, changed: bool = False,
         signature: str = "same") -> tuple[bool, str]:
    return W.decide_report(state, goal, at=T0 + timedelta(minutes=16 * i), signature=signature,
                           changed=changed, satisfied=False, woke=True)


def _words(goal: GoalContractRecord, state: dict) -> dict:
    goal.wake_state_json = json.dumps(state)
    return W.state_words(goal)


def test_a_try_that_changed_something_on_tell_me_less_is_quiet_for_its_own_reason_and_never_slows_the_goal():
    """The validator's probe: four woken tries that each changed something,
    on Tell me less. None is told; none is "nothing new"; the gap stays."""
    goal = _goal_row()
    state: dict = {}
    for i in range(4):
        assert _try(state, goal, i, changed=True) == (False, "asked_less"), i
        assert state["quiet"]["why"] == "asked_less"
        assert int(state.get("streak") or 0) == 0 and "gap_s" not in state, state
    # A try that changed nothing but whose check says something new: the same.
    assert _try(state, goal, 4, signature="a new verdict") == (False, "asked_less")
    assert int(state.get("streak") or 0) == 0 and "gap_s" not in state, state
    words = _words(goal, state)
    assert words["quiet_words"] == ASKED_LESS
    assert words["widened_words"] == ""
    assert W.current_gap(goal, state) == W.MIN_GAP_S


def test_on_tell_me_less_only_tries_with_nothing_new_widen_the_gap_and_one_with_something_new_puts_it_back():
    goal = _goal_row()
    state: dict = {}
    # Its first try: its check is new, so it is not "nothing new".
    assert _try(state, goal, 0) == (False, "asked_less")
    for i in (1, 2):
        assert _try(state, goal, i) == (False, "nothing_new"), i
        assert "gap_s" not in state, (i, state)
    # The third try in a row that really had nothing new doubles the gap.
    assert _try(state, goal, 3) == (False, "nothing_new")
    assert W.current_gap(goal, state) == 2 * W.MIN_GAP_S
    words = _words(goal, state)
    assert words["quiet_words"] == NOTHING_NEW
    assert "now waits at least 30 minutes between tries" in words["widened_words"]
    # A try that changed something: still not told (Tell me less), and the
    # goal is back to its own pace.
    assert _try(state, goal, 4, changed=True) == (False, "asked_less")
    assert W.current_gap(goal, state) == W.MIN_GAP_S and int(state["streak"]) == 0
    words = _words(goal, state)
    assert words["widened_words"] == "" and words["quiet_words"] == ASKED_LESS


def test_without_tell_me_less_a_try_with_something_new_past_the_days_three_puts_the_gap_back_too():
    """Told or not: a try that changed something over the day's cap resets
    the streak and the widened gap as a told one does."""
    goal = _goal_row(tell="")
    state: dict = {}
    for i in range(W.REPORTS_PER_DAY):
        assert _try(state, goal, i, changed=True) == (True, "")
    for i in range(3, 3 + W.QUIET_STREAK_WIDENS):
        assert _try(state, goal, i) == (False, "nothing_new")
    assert W.current_gap(goal, state) == 2 * W.MIN_GAP_S
    assert _try(state, goal, 10, changed=True) == (False, "capped")
    assert _words(goal, state)["quiet_words"] == CAPPED
    assert W.current_gap(goal, state) == W.MIN_GAP_S and int(state["streak"]) == 0


def test_a_try_with_no_chat_to_tell_does_not_use_up_the_days_three():
    """H-12 (review): a woken try of a goal with no chat (Stop reporting, or
    its chat deleted) that would have been told writes nothing, so it never
    counts toward the day's three nor moves "told": a goal pointed at a chat
    again that day tells its next try."""
    goal = _goal_row(tell="")
    state: dict = {}
    for i in range(W.REPORTS_PER_DAY + 1):
        assert W.decide_report(state, goal, at=T0 + timedelta(minutes=16 * i), signature="same",
                               changed=True, satisfied=False, woke=True, reachable=False) == (True, ""), i
    assert "reports" not in state and "told_at" not in state, state
    assert state["quiet"] is None and int(state["streak"]) == 0
    assert W.decide_report(state, goal, at=T0 + timedelta(hours=2), signature="same", changed=True,
                           satisfied=False, woke=True) == (True, "")
    assert state["reports"]["n"] == 1


@pytest.mark.parametrize("why, words", [
    ("nothing_new", NOTHING_NEW),
    ("capped", CAPPED),
    ("asked_less", ASKED_LESS),
    # A reason this build does not know never reads as "nothing new".
    ("a_reason_from_a_newer_build", ""),
    ("", ""),
])
def test_each_reason_has_its_own_line_and_an_unknown_one_says_nothing(why, words):
    goal = _goal_row()
    state = {"quiet": {"at": "2026-12-07T09:00:00+00:00", "why": why}}
    assert _words(goal, state)["quiet_words"] == words


# --------------------------------------------------------------------------- #
# through the real daemon
# --------------------------------------------------------------------------- #


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Quotes", messages_json="[]", setup_json="{}"))
        db.commit()
    clock = [T0]
    W.set_clock(lambda: clock[0])
    told: list[dict] = []
    real = chat_delivery.report_to_chat

    def counting(platform, thread_id, report, **kw):
        if report.get("kind") == "goal":
            told.append(dict(report))
        return real(platform, thread_id, report, **kw)

    monkeypatch.setattr(chat_delivery, "report_to_chat", counting)
    state: dict = {"receipt": NOTHING, "status": SessionStatus.COMPLETED, "summary": "Looked again.",
                   "tokens": 0}

    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = state["status"]
            row.summary = state["summary"]
            row.input_tokens = state["tokens"]
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    async def receipt(session_id):
        got = state["receipt"]
        return None if got is None else {**got, "session_id": session_id}

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    monkeypatch.setattr(p.goal_engine, "_try_receipt", receipt)
    yield SimpleNamespace(app=app, p=p, clock=clock, told=told, state=state)
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


async def _goal(p, tell: str = "less", **kw):
    kw.setdefault("budget", {"max_dollars": 50})
    return await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", chat_thread_id=CHAT, origin="chat",
        wake_on=[{"kind": "webhook"}], tell=tell, **kw,
    )


async def _woken(desk, goal_id: str) -> dict:
    desk.clock[0] += timedelta(seconds=W.MIN_GAP_S + 60)
    return await desk.p.goal_engine.run_iteration(
        goal_id, wake=W.wake_signal("webhook", {"slug": "orders"}, {"kind": "webhook"}))


def _card(app, goal_id: str) -> dict:
    return TestClient(app).get(f"/goals/{goal_id}").json()["goal"]["wake"]


def _listed(app, goal_id: str) -> dict:
    goals = TestClient(app).get("/goals").json()["goals"]
    return next(g for g in goals if g["id"] == goal_id)["wake"]


async def test_a_goal_on_tell_me_less_that_keeps_changing_things_says_why_it_is_quiet_and_keeps_its_pace(desk):
    goal = await _goal(desk.p)
    desk.state["receipt"] = A_FILE
    for i in range(4):
        out = await _woken(desk, goal.id)
        assert out.get("held") is not True and out.get("session_id"), (i, out)
    assert desk.told == [], "Tell me less: a try that changed something writes no report"
    row = desk.p.goal_engine.store.get(goal.id)
    assert W.current_gap(row, row.decoded_wake_state()) == W.MIN_GAP_S
    # The goal's card (the detail route, and the list the Autonomy page reads).
    for view in (_card(desk.app, goal.id), _listed(desk.app, goal.id)):
        assert view["quiet_words"] == ASKED_LESS, view
        assert view["widened_words"] == "", view
        assert view["counts_words"] == "Woke 4 times, ran 4.", view


async def test_on_tell_me_less_tries_with_nothing_new_still_widen_the_gap_and_say_so(desk):
    goal = await _goal(desk.p)
    for _ in range(1 + W.QUIET_STREAK_WIDENS):  # its first try's check is new
        out = await _woken(desk, goal.id)
        assert out.get("held") is not True, out
    assert desk.told == []
    view = _card(desk.app, goal.id)
    assert view["quiet_words"] == NOTHING_NEW
    assert "now waits at least 30 minutes between tries" in view["widened_words"]
    # Something new puts the pace back, said or not.
    desk.state["receipt"] = A_FILE
    desk.clock[0] += timedelta(seconds=W.MIN_GAP_S)
    out = await _woken(desk, goal.id)
    assert out.get("session_id"), out
    assert desk.told == []
    view = _card(desk.app, goal.id)
    assert view["widened_words"] == "" and view["quiet_words"] == ASKED_LESS


@pytest.mark.parametrize("receipt", [
    {**NOTHING, "unanswered_asks": 1, "outcome": "needs_you"},
    # The ledger's own verdict, with no ask counted (a run stopped at its kept limits).
    {**NOTHING, "outcome": "needs_you"},
    # A receipt that could not be read: unsure, so it tells (never hidden).
    None,
], ids=["an-unanswered-question", "the-ledger-says-needs-you", "a-receipt-that-could-not-be-read"])
async def test_on_tell_me_less_a_try_that_needs_you_tells_you(desk, receipt):
    goal = await _goal(desk.p)
    desk.state["receipt"] = receipt
    out = await _woken(desk, goal.id)
    assert [r["run_id"] for r in desk.told] == [out["session_id"]], desk.told
    assert _card(desk.app, goal.id)["quiet_words"] == ""


async def test_on_tell_me_less_questions_left_open_are_told_at_most_three_times_a_day(desk):
    goal = await _goal(desk.p)
    desk.state["receipt"] = {**NOTHING, "unanswered_asks": 1, "outcome": "needs_you"}
    for _ in range(W.REPORTS_PER_DAY + 1):
        await _woken(desk, goal.id)
    assert len(desk.told) == W.REPORTS_PER_DAY
    assert _card(desk.app, goal.id)["quiet_words"] == CAPPED


async def test_on_tell_me_less_a_failure_it_goes_on_from_is_quiet_and_the_stop_after_it_is_told(desk):
    goal = await _goal(desk.p)
    desk.state["status"] = SessionStatus.FAILED
    desk.state["receipt"] = {**NOTHING, "errors": ["The inbox could not be opened."]}
    for i in range(BREAKER_MAX_FAILURES - 1):
        out = await _woken(desk, goal.id)
        assert out["status"] == "failed" and out["state"] == "active", (i, out)
    assert desk.told == [], "a failed try the goal goes on from does not need you"
    assert _card(desk.app, goal.id)["quiet_words"] == ASKED_LESS
    row = desk.p.goal_engine.store.get(goal.id)
    assert int(row.decoded_wake_state().get("streak") or 0) == 0
    out = await _woken(desk, goal.id)
    assert out["state"] == "tripped", out
    assert [(r["run_id"], r["outcome"]) for r in desk.told] == [(out["session_id"], "Failed")], desk.told


async def test_without_tell_me_less_the_stop_is_told_even_past_the_days_three(desk):
    goal = await _goal(desk.p, tell="")
    desk.state["receipt"] = A_FILE
    for _ in range(W.REPORTS_PER_DAY):
        await _woken(desk, goal.id)
    assert len(desk.told) == W.REPORTS_PER_DAY
    desk.state["status"] = SessionStatus.FAILED
    desk.state["receipt"] = {**NOTHING, "errors": ["The inbox could not be opened."]}
    for _ in range(BREAKER_MAX_FAILURES - 1):
        out = await _woken(desk, goal.id)
        assert out["state"] == "active"
    assert len(desk.told) == W.REPORTS_PER_DAY, "past the day's three: a failure it goes on from is not told"
    out = await _woken(desk, goal.id)
    assert out["state"] == "tripped"
    assert len(desk.told) == W.REPORTS_PER_DAY + 1 and desk.told[-1]["run_id"] == out["session_id"]


async def test_on_tell_me_less_a_used_up_budget_is_told_once_by_its_own_report(desk):
    from iron_jarvis.agents.outcome import WORD_NEEDS_YOU

    goal = await _goal(desk.p, budget={"max_tokens": 50})
    desk.state["receipt"] = A_FILE
    desk.state["tokens"] = 80
    out = await _woken(desk, goal.id)
    assert out.get("budget_reached") is True and out["state"] == "paused", out
    assert [r["outcome"] for r in desk.told] == [WORD_NEEDS_YOU], desk.told
    assert desk.told[0]["key"].startswith(f"goal:{goal.id}:budget:"), desk.told


async def test_a_try_you_start_with_run_now_still_tells_you_on_tell_me_less(desk):
    goal = await _goal(desk.p)
    out = await desk.p.goal_engine.run_iteration(goal.id, by_person=True)
    assert [r["run_id"] for r in desk.told] == [out["session_id"]]


#: H-12 (review): the refusal H-12 added, in its own words.
UNREAD = "It did not try: whether its chat is Local only could not be read, so nothing was sent."
AGENT_PAUSED = "Its agent is paused."


@pytest.mark.parametrize("why", [
    "its-agent-cannot-take-it", "its-model-would-leave-this-network", "its-local-only-switch-cannot-be-read",
])
async def test_on_tell_me_less_a_try_that_could_not_start_is_told_once_in_its_own_report(desk, monkeypatch, why):
    """H-12 (review): "or needs you" includes a try that could not start.
    Its refusal is its own "Needs you" report (``_report_refused``), which
    does not read Tell me less: told once for each reason, nothing run."""
    from iron_jarvis.agents.outcome import WORD_NEEDS_YOU
    from iron_jarvis.agents.resolve import UnattendedRefusal
    from iron_jarvis.providers import egress

    goal = await _goal(desk.p)
    assert goal.tell == "less"
    if why == "its-agent-cannot-take-it":
        def paused(_goal):
            raise UnattendedRefusal(AGENT_PAUSED)

        monkeypatch.setattr(desk.p.goal_engine, "_resolve_who", paused)
        words = f"It did not try: {AGENT_PAUSED}"
    elif why == "its-model-would-leave-this-network":
        assert egress.set_thread_local_only(desk.p.engine, CHAT, True) is True
        desk.p.config.default_provider, desk.p.config.default_model = "anthropic", "claude-haiku-test"
        words = ("It did not try: This chat is local only, so nothing was sent to Claude. Pick a local model, "
                 "or allow Claude for this one message.")
    else:
        def unreadable(_setup_json):
            raise OSError("the database could not be read")

        monkeypatch.setattr(egress, "setup_says_local_only", unreadable)
        words = UNREAD
    out = await _woken(desk, goal.id)
    assert out.get("refused") is True and not out.get("session_id"), out
    assert [(r["outcome"], r["reason"]) for r in desk.told] == [(WORD_NEEDS_YOU, words)], desk.told
    # Said once for each reason: the next woken try refused the same way
    # writes nothing more, and nothing ran either time.
    out = await _woken(desk, goal.id)
    assert out.get("refused") is True and not out.get("session_id"), out
    assert len(desk.told) == 1, desk.told
    from sqlmodel import select

    with session_scope(desk.p.engine) as db:
        assert list(db.exec(select(Session).where(Session.origin == f"goal:{goal.id}"))) == []
