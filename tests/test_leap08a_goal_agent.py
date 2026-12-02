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
    # Review (D-08.3): said ONCE, not at every fire; nothing changed since.
    refusals = _events(platform, GOAL_ITERATION_REFUSED, goal.id)
    assert len(refusals) == 1, [e.payload for e in refusals]
    assert refusals[0].payload["reason"] == "remy is paused: day off"

    # Resumed, the next try runs as remy again.
    platform.agents_registry.resume("remy")
    seen: list = []
    monkeypatch.setattr(orchestrator, "run_session", _completing_run(orchestrator, seen))
    assert (await engine.run_iteration(goal.id))["ok"] is True
    assert _sessions(platform, goal.id)[0].agent_name == "custom:remy"

    # Something changed (a try ran): the next day off is said again, once.
    platform.agents_registry.set_paused("remy", "day off")
    for _ in range(3):
        assert (await engine.run_iteration(goal.id))["refused"] is True
    assert len(_events(platform, GOAL_ITERATION_REFUSED, goal.id)) == 2
    # And a NEW reason is news too.
    platform.agents_registry.resume("remy")
    platform.agents_registry.remove("remy")
    assert (await engine.run_iteration(goal.id))["refused"] is True
    assert len(_events(platform, GOAL_ITERATION_REFUSED, goal.id)) == 3


@pytest.mark.usefixtures("no_network")
@pytest.mark.timeout(120)
async def test_fires_while_its_agent_rests_say_it_once_and_never_name_a_local_only_goal(tmp_path, monkeypatch):
    """Review (D-08.3, G6): through the REAL scheduler fire (APScheduler's
    entrypoint, ``Scheduler._fire``), an hourly goal whose agent has a day
    off says so ONCE — one event, one phone line from the fire — and the
    fires after it keep to the Schedules row. The goal Local only work made
    is never named on a notice."""
    import asyncio

    from iron_jarvis.comm.notifier import _goal_label
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    try:
        _agent(p)
        goal = await p.goal_engine.create_goal(
            name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET,
            agent_name="remy", schedule="0 * * * *", local_only=True,
        )
        p.agents_registry.set_paused("remy", "day off")
        sent: list = []
        monkeypatch.setattr(p.notifier, "notify", lambda *a, **k: sent.append((a, k)) or {})

        async def never(*a, **k):
            raise AssertionError("a resting agent's try must not start a session")

        monkeypatch.setattr(p.orchestrator, "run_session", never)
        name = f"goal:{goal.id}"
        await asyncio.to_thread(p.scheduler._fire, name)
        said_first = len(sent)
        # The first refusal is said: at most the goal's own alert
        # (goal.iteration_refused, a default alert since v1.208.0) and the
        # schedule's "did not run this time" line, which every goal refused by
        # its schedule has sent since before 08-a; never more.
        assert 1 <= said_first <= 2, sent
        for _ in range(3):
            await asyncio.to_thread(p.scheduler._fire, name)
        refusals = _events(p, GOAL_ITERATION_REFUSED, goal.id)
        assert len(refusals) == 1, [e.payload for e in refusals]
        assert len(sent) == said_first, sent[said_first:]
        # Every fire is still on the row: skipped, in the agent's words.
        row = p.scheduler.get(name)
        assert row.enabled is True and "remy is paused: day off" in row.last_detail
        # H-1: no name on the notice, and the phone line says what it is.
        payload = refusals[0].payload
        assert payload["name"] == "" and payload["local_only"] is True
        assert _goal_label(payload) == "a Local only goal"
        assert all("quotes" not in str(a) for a, _k in sent), sent
    finally:
        try:
            p.scheduler.shutdown()
        except Exception:  # noqa: BLE001
            pass


@pytest.mark.timeout(120)
async def test_two_tries_of_one_goal_at_once_start_one_session(engine, platform, orchestrator, monkeypatch):
    """Review (08-a round 3): the try reads who works on it off the loop (a
    thread hop) before it starts. A second try of the SAME goal arriving
    meanwhile (goal_start's first try and a Run now, a fire and a Run now) is
    refused "already running": one session, one try counted against one
    budget row, never two."""
    import asyncio

    _agent(platform)
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET, agent_name="remy"
    )
    seen: list = []
    inner = _completing_run(orchestrator, seen)
    started: list = []
    release = asyncio.Event()
    two_started = asyncio.Event()

    async def held(session_id, **kw):
        started.append(session_id)
        if len(started) >= 2:
            two_started.set()
        await release.wait()
        return await inner(session_id, **kw)

    monkeypatch.setattr(orchestrator, "run_session", held)
    tries = [asyncio.ensure_future(engine.run_iteration(goal.id)) for _ in range(2)]
    # Wait for the thing asserted: one try answered, or (the bug) both tries
    # holding a session of their own.
    waiter = asyncio.ensure_future(two_started.wait())
    await asyncio.wait([*tries, waiter], timeout=60, return_when=asyncio.FIRST_COMPLETED)
    release.set()
    results = await asyncio.gather(*tries)
    waiter.cancel()

    ran = [r for r in results if r.get("ok") is True]
    refused = [r for r in results if r.get("refused") is True]
    assert len(ran) == 1 and len(refused) == 1, results
    assert refused[0]["reason"] == "an iteration is already running for this goal"
    assert len(_sessions(platform, goal.id)) == 1
    assert len(started) == 1
    assert engine.store.get(goal.id).decoded_spent()["iterations"] == 1
    assert engine._iterating == set() and engine._who == {}


async def test_a_supervisor_based_or_deleted_agent_is_refused_at_the_try(engine, platform):
    _agent(platform)
    goal = await engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget=BUDGET, agent_name="remy"
    )
    _agent(platform, base_type="supervisor")  # edited to a supervisor base since
    result = await engine.run_iteration(goal.id)
    assert result["refused"] is True
    # Review: in the Agents page's own words, never the engine's.
    assert result["reason"].startswith(
        "remy has the Supervisor base type, so it hands work to other agents and cannot work on a goal itself"
    ), result["reason"]
    assert "dynamic agent" not in result["reason"]
    with pytest.raises(ValueError, match="That agent cannot work on a goal now: remy has the Supervisor base type"):
        await engine.create_goal(name="g", contract_text="Do it.", budget=BUDGET, agent_name="remy")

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
