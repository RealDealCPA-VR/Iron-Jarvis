"""H-14 (the validator's green breaks of H-12, and three Handbook sentences
made true word for word): when a goal's try tells you.

* AN UNANSWERED QUESTION ALONE, UNDER TELL ME LESS. ``wake.ledger_needs_you``
  counts a question nobody answered (``unanswered_asks``) as needing you even
  when the ledger's own verdict is not "needs you". Every H-12 receipt with a
  question also said "needs you", so ignoring the question left them green.
  Pinned here through ``decide_report`` and through the real try.
* THE RECORD'S OWN "NEEDS YOU" WITH NO QUESTION, ON EVERY GOAL (the 08-c
  Handbook's "Quiet unless something is new"): a try that changed nothing and
  whose check says what the last one said is still told when its record says
  it needs you (a run stopped at its kept limits), without Tell me less too.
* A TRY THAT COULD NOT START, UNDER TELL ME LESS (the Handbook's list): a
  try at its set time, or one you start with Run now, tells you when it could
  not start because the goal is set to use a tool it may not run on its own,
  or because it stopped after its tries kept failing; a try the goal woke for
  by itself says nothing of either (08-c).
* THE BELL AND AN ARCHIVED CHAT (the Handbook's "adds nothing to the bell"):
  a try the goal woke for by itself adds nothing to the bell, EXCEPT that a
  report it writes into a chat you archived adds the one quiet "a report
  arrived" row every report into an archived chat adds (the chat stays
  archived: D-39.2); a woken try it keeps quiet adds nothing, archived or not.

Through the real daemon (``create_app``): the real engine, its report writer
counted as it is called, the real event bus. The try's run is the only stand
in (``orchestrator.run_session``); what the ledger says a try did is set per
try through the engine's own receipt reader; time through the waker's clock.
The fixtures are H-12's own (``tests/test_h12_tell_me_less.py``).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from iron_jarvis.agents.outcome import WORD_NEEDS_YOU
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.goals import engine as GE
from iron_jarvis.goals import wake as W
from iron_jarvis.goals.models import GoalContractRecord
from tests.test_h12_tell_me_less import (  # noqa: F401 — the shared fixture
    A_FILE,
    CHAT,
    NOTHING,
    _card,
    _goal,
    _goal_row,
    _woken,
    desk,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
#: A question nobody answered, and a verdict that is NOT "needs you".
QUESTION_ALONE = {**NOTHING, "unanswered_asks": 1, "outcome": "done"}
#: The record's own "needs you", no question asked (stopped at its kept limits).
VERDICT_ALONE = {**NOTHING, "outcome": "needs_you"}


# --------------------------------------------------------------------------- #
# an unanswered question alone
# --------------------------------------------------------------------------- #


def test_a_question_nobody_answered_needs_you_whatever_the_ledgers_verdict():
    assert W.ledger_needs_you(QUESTION_ALONE) is True
    assert W.ledger_needs_you({**NOTHING, "outcome": "done"}) is False, "the control"
    goal = _goal_row(tell="less")
    state: dict = {"seen": "same"}  # not its first try
    told = W.decide_report(state, goal, at=T0, signature="same", changed=W.ledger_changed(QUESTION_ALONE),
                           satisfied=False, woke=True, needs_you=W.ledger_needs_you(QUESTION_ALONE))
    assert told == (True, ""), "Tell me less held back a question nobody answered"


async def test_on_tell_me_less_a_question_nobody_answered_is_told_whatever_the_ledgers_verdict(desk):  # noqa: F811
    goal = await _goal(desk.p)
    desk.state["receipt"] = A_FILE
    await _woken(desk, goal.id)  # its first try (a new check): kept quiet, Tell me less
    assert desk.told == []
    desk.state["receipt"] = QUESTION_ALONE
    out = await _woken(desk, goal.id)
    assert [r["run_id"] for r in desk.told] == [out["session_id"]], desk.told
    assert _card(desk.app, goal.id)["quiet_words"] == ""


# --------------------------------------------------------------------------- #
# the record's own "needs you", on every goal
# --------------------------------------------------------------------------- #


async def test_without_tell_me_less_a_try_whose_record_says_it_needs_you_is_told_though_nothing_changed(desk):  # noqa: F811
    goal = await _goal(desk.p, tell="")
    await _woken(desk, goal.id)  # its first try: told
    await _woken(desk, goal.id)  # nothing new: quiet
    assert len(desk.told) == 1
    assert _card(desk.app, goal.id)["quiet_words"] == "Its last try found nothing new, so it did not tell you."
    desk.state["receipt"] = VERDICT_ALONE
    out = await _woken(desk, goal.id)
    assert len(desk.told) == 2 and desk.told[-1]["run_id"] == out["session_id"], desk.told
    # The control: nothing new again, and no "needs you": quiet.
    desk.state["receipt"] = NOTHING
    await _woken(desk, goal.id)
    assert len(desk.told) == 2


# --------------------------------------------------------------------------- #
# a try that could not start, under Tell me less
# --------------------------------------------------------------------------- #


def _set(p, goal_id: str, **cols) -> None:
    with session_scope(p.engine) as db:
        row = db.get(GoalContractRecord, goal_id)
        for k, v in cols.items():
            setattr(row, k, v)
        db.add(row)
        db.commit()


def _stopped(p, goal_id: str) -> None:
    """The goal stopped after its tries kept failing (the breaker)."""
    _set(p, goal_id, state="tripped",
         breaker_json=json.dumps({"failures": 3, "last_reason": "The inbox could not be opened."}))


def _tool_it_may_not_run(p, goal_id: str) -> None:
    """A grant on the deny floor (an older build's row, a hand edit)."""
    from iron_jarvis.tools.permissions import DENY_FLOOR_TOOLS

    _set(p, goal_id, allowed_grants_json=json.dumps([sorted(DENY_FLOOR_TOOLS)[0]]))


@pytest.mark.parametrize("why, words", [
    ("stopped", GE.REFUSED_TRIPPED_WORDS),
    ("a-tool-it-may-not-run", GE.REFUSED_TOOLS_WORDS),
])
@pytest.mark.parametrize("how", ["at-its-set-time", "run-now"])
async def test_on_tell_me_less_a_try_that_could_not_start_tells_you_why(desk, why, words, how):  # noqa: F811
    goal = await _goal(desk.p)
    assert goal.tell == "less"
    (_stopped if why == "stopped" else _tool_it_may_not_run)(desk.p, goal.id)
    # A try the goal woke for by itself: nothing (08-c).
    out = await _woken(desk, goal.id)
    assert out.get("refused") is True and out.get("quiet") is True, out
    assert desk.told == []
    out = await desk.p.goal_engine.run_iteration(goal.id, by_person=(how == "run-now"))
    assert out.get("refused") is True and not out.get("session_id"), out
    assert [(r["outcome"], r["reason"]) for r in desk.told] == [(WORD_NEEDS_YOU, words)], desk.told


# --------------------------------------------------------------------------- #
# the bell, and a chat you archived
# --------------------------------------------------------------------------- #


def _archive(p) -> None:
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, CHAT)
        row.archived_at = datetime(2026, 12, 9, tzinfo=timezone.utc)
        db.add(row)
        db.commit()


def _bell(p) -> list:
    return [e for e in p.event_bus.history if str(e.type) in (EventType.REPORT_ARRIVED, "report.arrived")]


async def test_a_woken_try_rings_the_bell_only_as_a_report_into_a_chat_you_archived(desk):  # noqa: F811
    goal = await _goal(desk.p, tell="")
    _archive(desk.p)
    desk.state["receipt"] = A_FILE
    out = await _woken(desk, goal.id)  # changed something: told, into the archived chat
    assert [r["run_id"] for r in desk.told] == [out["session_id"]]
    rows = _bell(desk.p)
    assert len(rows) == 1, rows
    assert rows[0].payload.get("thread_id") == CHAT and rows[0].payload.get("kind") == "goal", rows[0].payload
    with session_scope(desk.p.engine) as db:
        assert db.get(ChatThreadRecord, CHAT).archived_at is not None, "the chat stays archived"
    # A woken try it keeps quiet (nothing new) adds nothing to the bell.
    desk.state["receipt"] = NOTHING
    await _woken(desk, goal.id)
    await _woken(desk, goal.id)
    assert len(desk.told) == 1 and len(_bell(desk.p)) == 1


async def test_a_woken_try_into_a_chat_that_is_not_archived_adds_nothing_to_the_bell(desk):  # noqa: F811
    goal = await _goal(desk.p, tell="")
    desk.state["receipt"] = A_FILE
    await _woken(desk, goal.id)
    assert len(desk.told) == 1
    assert _bell(desk.p) == []
    # The goal's chat report is the notice; nothing else from a woken try is
    # a bell row (its session.completed carries ``woken``: notifier.bell_pings).
    assert all(str(e.type) != "report.chat_gone" for e in desk.p.event_bus.history)
