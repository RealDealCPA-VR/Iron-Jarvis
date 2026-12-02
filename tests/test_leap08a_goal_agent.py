"""Leap 08-a: a goal has an OWNER — one of the user's own agents works on it.

Pinned here, through the real goal engine, the real orchestrator's
``create_session`` and the real dynamic-agent registry (the only stand-in is
the run itself, ``orchestrator.run_session``, so no model is called):

* a goal named for a custom agent runs EACH try as that agent: the session is
  credited to ``custom:<name>`` (its own standing OKs apply beside the
  goal's), runs on the agent's own model pair, and is driven with the
  agent's own definition;
* an agent that cannot take the work — paused, supervisor-based, gone — is
  refused IN WORDS at the try: no session, no spend, NO breaker strike, the
  goal stays active; a paused agent's try says so in the goal's own chat;
* a goal is never MADE for such an agent (the create door says why);
* the goal card's two lines ride ``goal_view``: who works on it, and "Done
  when".
"""

from __future__ import annotations

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.goals.engine import GOAL_ITERATION_REFUSED, GoalEngine
from iron_jarvis.goals.store import goal_view

BUDGET = {"max_tokens": 1_000_000}


@pytest.fixture
def engine(platform, orchestrator):
    return GoalEngine(platform, orchestrator)


def _agent(platform, name="remy", **kw):
    return platform.agents_registry.register(
        name, "You chase supplier quotes.", ["read_file"], description="quotes", **kw
    )


def _events(platform, type_, goal_id):
    return [e for e in platform.event_bus.history if e.type == type_ and e.payload.get("goal_id") == goal_id]


def _sessions(platform, goal_id):
    with session_scope(platform.engine) as db:
        return list(db.exec(select(Session).where(Session.origin == f"goal:{goal_id}")))


def _completing_run(orchestrator, seen: list):
    """Stand in for ``run_session``: record HOW it was asked to run, then end
    the row completed (no model is called)."""

    async def run_session(session_id, **kw):
        seen.append({"session_id": session_id, **kw})
        with session_scope(orchestrator.p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = "Chased two suppliers."
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    return run_session


async def test_a_custom_agents_try_runs_as_that_agent(engine, platform, orchestrator, monkeypatch):
    _agent(platform, provider="anthropic", model="claude-test-model")
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET, agent_name="remy"
    )
    seen: list = []
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, seen))

    result = await engine.run_iteration(goal.id)

    assert result["ok"] is True and result["status"] == "completed", result
    rows = _sessions(platform, goal.id)
    assert len(rows) == 1
    row = rows[0]
    # Credited to the custom agent (its own OKs apply), on ITS model pair.
    assert row.agent_name == "custom:remy"
    assert (row.provider, row.model) == ("anthropic", "claude-test-model")
    # Driven with the agent's own definition (its prompt), not the builtin.
    assert len(seen) == 1 and seen[0]["session_id"] == row.id
    definition = seen[0].get("definition")
    assert definition is not None and "chase supplier quotes" in (definition.system_prompt or "")
    started = [e for e in platform.event_bus.history if e.type == "goal.iteration_started"]
    assert started[-1].payload["agent"] == "custom:remy"


async def test_a_goal_without_an_agent_runs_as_before(engine, platform, orchestrator, monkeypatch):
    goal = await engine.create_goal(name="g", contract_text="Do the thing.", budget=BUDGET)
    seen: list = []
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, seen))
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True
    row = _sessions(platform, goal.id)[0]
    assert row.agent_name in ("", None) or not str(row.agent_name).startswith("custom:")
    assert seen[0].get("definition") is None  # exactly run_session(id) as before


async def test_a_paused_agent_refuses_in_words_and_strikes_no_breaker(engine, platform, orchestrator, monkeypatch):
    _agent(platform)
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET, agent_name="remy"
    )
    platform.agents_registry.set_paused("remy", "day off")

    async def never(*a, **k):
        raise AssertionError("a paused agent's try must not start a session")

    monkeypatch.setattr(orchestrator, "run_session", never)
    for _ in range(4):  # more fires than the breaker's three
        result = await engine.run_iteration(goal.id)
        assert result["refused"] is True and result["ok"] is False
        assert result["reason"] == "remy is paused: day off"

    after = engine.store.get(goal.id)
    assert after.state == "active"  # resting, not broken
    assert int(after.decoded_breaker().get("consecutive") or 0) == 0
    assert after.decoded_breaker().get("failures") == []
    assert after.decoded_spent()["iterations"] == 0
    assert _sessions(platform, goal.id) == []
    refusals = _events(platform, GOAL_ITERATION_REFUSED, goal.id)
    assert refusals and refusals[-1].payload["reason"] == "remy is paused: day off"

    # Resumed, the next try runs as remy again.
    platform.agents_registry.resume("remy")
    seen: list = []
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, seen))
    assert (await engine.run_iteration(goal.id))["ok"] is True
    assert _sessions(platform, goal.id)[0].agent_name == "custom:remy"


async def test_a_supervisor_based_or_deleted_agent_is_refused_at_the_try(engine, platform):
    _agent(platform)
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET, agent_name="remy"
    )
    _agent(platform, base_type="supervisor")  # edited to a supervisor base since
    result = await engine.run_iteration(goal.id)
    assert result["refused"] is True and "supervisor" in result["reason"] and "goal" in result["reason"]

    platform.agents_registry.remove("remy")
    result = await engine.run_iteration(goal.id)
    assert result["refused"] is True
    assert result["reason"].startswith("the agent 'remy' this goal names no longer exists")
    assert engine.store.get(goal.id).state == "active"
    assert _sessions(platform, goal.id) == []


async def test_a_goal_is_never_made_for_an_agent_that_cannot_take_it(engine, platform):
    _agent(platform)
    platform.agents_registry.set_paused("remy", "")
    with pytest.raises(ValueError, match="That agent cannot work on a goal now: remy is paused"):
        await engine.create_goal(name="g", contract_text="Do it.", budget=BUDGET, agent_name="remy")
    with pytest.raises(ValueError, match="no longer exists"):
        await engine.create_goal(name="g", contract_text="Do it.", budget=BUDGET, agent_name="nobody")
    assert engine.store.list() == []


async def test_the_goal_view_says_who_works_on_it_and_done_when(engine, platform):
    _agent(platform)
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET,
        agent_name="remy", done_when='quotes.xlsx is made and it says "all quotes in"',
    )
    view = goal_view(engine.store.get(goal.id))
    assert view["agent_name"] == "remy"
    assert view["done_when"] == 'quotes.xlsx is made and it says "all quotes in"'
    assert view["paused_reason"] is None
    # And each try is told what done means, in the owner's words.
    assert 'Done when: quotes.xlsx is made and it says "all quotes in"' in engine._compose_task(
        engine.store.get(goal.id)
    )
