"""Leap 08-a (D-08.3): a goal STOPS AT ITS BUDGET — it pauses ONCE and says
so ONCE ("Budget reached: $5.00 of $5.00. Add more?"), not once per fire.

Through the real daemon (``create_app``): the real scheduler's goal fire
(``Scheduler.run_now`` -> ``platform._dispatch_scheduled`` ->
``GoalEngine.run_iteration``), the real store, the real ``PATCH /goals/{id}``
and the real chat report writer. The only stand-in is the try's run
(``orchestrator.run_session``), so no model is called. Pinned:

* five fires of a goal at its budget: ONE ``goal.budget_reached``, ONE report
  in its chat, the goal ``paused`` (no breaker strike) and its schedule row
  disabled, so no cron fire follows;
* the try that REACHES the budget pauses the goal at once (one notice);
* the bell's row is not a phone message (the kind is not a default alert);
* Add budget (``PATCH /goals/{id}``, and chat's ``goal_update`` ``budget``)
  resumes a goal that paused at its budget, refuses a budget it has already
  used in words, leaves a goal the user paused paused, and its Undo puts the
  budget and the pause back;
* a pause by the user's own hand never says "Budget reached".
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.comm.notifier import DEFAULT_ALERT_EVENTS
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.engine import GOAL_BUDGET_REACHED, GOAL_ITERATION_REFUSED
from iron_jarvis.goals.models import GoalContractRecord

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-leap08a-budget"


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Quotes", messages_json="[]", setup_json="{}"))
        db.commit()
    yield app, p
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _events(p, type_, goal_id):
    return [e for e in p.event_bus.history if e.type == type_ and e.payload.get("goal_id") == goal_id]


def _chat_reports(p):
    import json

    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, CHAT)
        msgs = json.loads(row.messages_json or "[]")
    return [m for m in msgs if isinstance(m, dict) and m.get("reportFrom")]


def _completing_run(p, tokens=(0, 0), dollars=0.0):
    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = "Chased one supplier."
            row.input_tokens, row.output_tokens = tokens
            row.cost_usd = dollars
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    return run_session


async def _goal(p, *, budget=None, schedule="0 9 * * *") -> GoalContractRecord:
    return await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.",
        budget=budget or {"max_dollars": 5}, schedule=schedule, chat_thread_id=CHAT, origin="chat",
    )


async def test_five_fires_at_the_budget_pause_once_and_say_it_once(desk, monkeypatch):
    app, p = desk
    goal = await _goal(p)
    p.goal_engine.store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    sent: list = []
    monkeypatch.setattr(p.notifier, "notify", lambda *a, **k: sent.append((a, k)) or {})

    async def never(*a, **k):
        raise AssertionError("a goal at its budget must not start a try")

    monkeypatch.setattr(p.orchestrator, "run_session", never)
    name = f"goal:{goal.id}"
    for _ in range(5):
        # The cron path itself: APScheduler's entrypoint, on its own thread.
        await asyncio.to_thread(p.scheduler._fire, name)

    after = p.goal_engine.store.get(goal.id)
    assert after.state == "paused" and after.paused_for_budget()
    assert int(after.decoded_breaker().get("consecutive") or 0) == 0  # a budget is not a failure
    reached = _events(p, GOAL_BUDGET_REACHED, goal.id)
    assert len(reached) == 1, [e.payload for e in reached]
    assert reached[0].payload["words"] == "Budget reached: $5.00 of $5.00. Add more?"
    # The schedule row follows the goal: disabled, so no cron fire follows.
    assert p.scheduler.get(name).enabled is False
    # ONE report in the goal's chat, not one per fire.
    budget_reports = [m for m in _chat_reports(p) if "Budget reached" in str(m.get("content") or m)]
    assert len(budget_reports) == 1, _chat_reports(p)
    # The bell says it; the phone gets no new kind by default (G6): what
    # reaches it is the first fire's own line (the schedule's "did not run
    # this time"), ONCE — the four fires after it never ran.
    assert GOAL_BUDGET_REACHED not in DEFAULT_ALERT_EVENTS
    assert len(sent) == 1, sent
    # Review: that one line, and the Schedules row, say the release's own
    # sentence, never the gate's engine words ("max_dollars").
    line = str(sent[0][0][0])
    assert "Budget reached: $5.00 of $5.00. Add more?" in line, line
    assert "max_dollars" not in line and "exhausted" not in line, line
    row = p.scheduler.get(name)
    assert "Budget reached: $5.00 of $5.00. Add more?" in row.last_detail, row.last_detail
    assert "max_dollars" not in row.last_detail
    # A Run now pressed on it afterwards is refused in words, QUIETLY.
    again = await p.goal_engine.run_iteration(goal.id)
    assert again["refused"] is True and "Budget reached" in again["reason"]
    assert _events(p, GOAL_ITERATION_REFUSED, goal.id) == [] and len(sent) == 1
    # The card says why it is paused.
    view = TestClient(app).get(f"/goals/{goal.id}").json()["goal"]
    assert view["state"] == "paused"
    assert view["paused_reason"] == "Budget reached: $5.00 of $5.00. Add more?"


async def test_the_try_that_reaches_the_budget_pauses_at_once(desk, monkeypatch):
    app, p = desk
    goal = await _goal(p, budget={"max_dollars": 1})
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p, tokens=(1000, 100), dollars=1.25))
    result = await p.goal_engine.run_iteration(goal.id)
    assert result["ok"] is True and result["budget_reached"] is True and result["state"] == "paused"
    assert len(_events(p, GOAL_BUDGET_REACHED, goal.id)) == 1
    # A Run now on it afterwards is refused in words, and says nothing new.
    again = await p.goal_engine.run_iteration(goal.id)
    assert again["refused"] is True
    assert again["reason"] == "goal is paused: Budget reached: $1.25 of $1.00. Add more?"
    assert len(_events(p, GOAL_BUDGET_REACHED, goal.id)) == 1


async def test_add_budget_resumes_a_goal_paused_at_its_budget(desk, monkeypatch):
    app, p = desk
    goal = await _goal(p)
    p.goal_engine.store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    await p.goal_engine.run_iteration(goal.id)
    assert p.goal_engine.store.get(goal.id).paused_for_budget()
    client = TestClient(app)

    too_little = client.patch(f"/goals/{goal.id}", json={"budget": {"max_dollars": 5}})
    assert too_little.status_code == 400
    assert "not more than this goal has already used ($5.00 of $5.00)" in too_little.json()["detail"]
    assert p.goal_engine.store.get(goal.id).state == "paused"

    r = client.patch(f"/goals/{goal.id}", json={"budget": {"max_dollars": 10}})
    assert r.status_code == 200, r.text
    view = r.json()["goal"]
    assert view["state"] == "active" and view["budget"] == {"max_dollars": 10}
    assert view["paused_reason"] is None
    assert p.scheduler.get(f"goal:{goal.id}").enabled is True
    # Recorded with its Undo: the budget AND the pause come back.
    undo = client.post(f"/undo/{r.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    back = p.goal_engine.store.get(goal.id)
    assert back.decoded_budget() == {"max_dollars": 5}
    assert back.state == "paused" and back.paused_for_budget()


async def test_a_goal_the_user_paused_stays_paused_and_never_says_budget(desk):
    app, p = desk
    goal = await _goal(p)
    p.goal_engine.store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    await p.goal_engine.run_iteration(goal.id)  # paused at its budget
    client = TestClient(app)
    # Resumed by hand (no budget added), then paused by hand: no budget words.
    assert client.post(f"/goals/{goal.id}/resume").json()["goal"]["state"] == "active"
    paused = client.post(f"/goals/{goal.id}/pause").json()["goal"]
    assert paused["state"] == "paused" and paused["paused_reason"] is None
    # Add budget to a goal the user paused: the budget changes, the pause stays.
    r = client.patch(f"/goals/{goal.id}", json={"budget": {"max_dollars": 9}})
    assert r.status_code == 200 and r.json()["goal"]["state"] == "paused"


async def test_chat_adds_budget_with_an_undo(desk, monkeypatch):
    from tests.test_chat_approvals_v1187 import _drive_stream
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream, _undo_card
    from tests.test_settings_records_v1321 import _approve_all, _card

    app, p = desk
    goal = await _goal(p)
    p.goal_engine.store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    await p.goal_engine.run_iteration(goal.id)
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "budget": 12})])
    seen: list[str] = []
    frames = await _drive_stream(app, _body("add more budget to my quotes goal"), await _approve_all(app, seen))
    assert seen == ["goal_update"], "Add budget asks first"
    after = p.goal_engine.store.get(goal.id)
    assert after.decoded_budget() == {"max_dollars": 12.0} and after.state == "active"
    card = _card(frames, "Goal changed")
    assert card["old"] == "paused, budget $5.00" and card["new"] == "running, budget $12.00"
    await _undo_card(app, card)
    back = p.goal_engine.store.get(goal.id)
    assert back.decoded_budget() == {"max_dollars": 5} and back.paused_for_budget()


def test_one_notice_needs_no_sleep_or_clock(desk):
    """The once is a compare-and-set on the row, not a timer: two pauses
    raced on one goal move it once."""
    app, p = desk
    goal = asyncio.run(_goal(p))
    store = p.goal_engine.store
    first = store.pause_for_budget(goal.id)
    second = store.pause_for_budget(goal.id)
    assert first[1] is True and second[1] is False
    assert _events(p, GOAL_ITERATION_REFUSED, goal.id) == []
