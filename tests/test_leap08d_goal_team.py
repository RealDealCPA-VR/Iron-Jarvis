"""Leap 08-d: a goal given to the TEAM (build-out plan R5.5, idea 08).

"Who works on it" can be the team (``agent_name = "team"``). Pinned here
through the REAL goal engine, the REAL orchestrator (``create_session`` and
``run_session``), the REAL supervisor runtime and the REAL ``delegate`` door;
the only stand-in is the model, a scripted adapter that reports its own usage
and cost on every call (so no model is called and the sums are not zero):

* each try is ONE objective: a supervisor run made through the mission door's
  own function (``agents/objective.create_objective``, the one ``POST
  /missions`` calls), stamped ``goal:<id>``, carrying ``deliverable``, and it
  is listed on the Agents page (``GET /missions``) with the goal named on its
  screen (``mission_view``'s ``goal_id``);
* the try's cost on the goal is the SUM of every run of the objective (the
  coordinator's and each member's, each priced by its own row), never the
  coordinator's alone;
* one failed member is a failed try, with that member's reason, and a strike
  on the goal's breaker;
* the goal's list (08-b) is the objective's list: a member works ``goal:<id>``;
* the checker reads the objective's ledger: a file a MEMBER made passes a
  check that names it;
* a goal is made for the team (the create door does not refuse "team"), and
  a builtin "supervisor" goal runs through the same door, so no goal's try
  delegates with its members' spend left off the goal.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, AgentType, Session, SessionStatus
from iron_jarvis.platform import build_platform
from iron_jarvis.goals.engine import GoalEngine
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter
from iron_jarvis.tools.permissions import headless_ask_resolver

BUDGET = {"max_dollars": 50.0}

#: What one coordinator call and one member call report (the adapter's own
#: figures, so ``eval.pricing.step_cost`` takes them as they are).
LEAD_USAGE = {"input_tokens": 1000, "output_tokens": 100, "cost_usd": 0.25}
MEMBER_USAGE = {"input_tokens": 400, "output_tokens": 40, "cost_usd": 0.125}
REPORT = "# Supplier prices\n\nAll three suppliers checked.\n"


class _Team(MockLLMAdapter):
    """The coordinator hands one task to the Builder, then writes the report.
    The Builder writes ``notes.md`` once, then reports. ``fail_member`` makes
    the Builder's model fail instead (the coordinator still finishes)."""

    fail_member = False
    systems: list[str] = []

    async def complete(self, *, system, messages, tools, **kw):
        _Team.systems.append(system)
        tool_msgs = [m for m in messages if m.role == "tool"]
        if "As the Supervisor" in system:
            if tool_msgs:
                return LLMResponse(text=REPORT, finish_reason="stop", usage=dict(LEAD_USAGE))
            return LLMResponse(
                tool_calls=[ToolCall(id="d1", name="delegate", arguments={
                    "agent_type": "builder",
                    "task": "check the three suppliers' prices and note them",
                })],
                finish_reason="tool_use",
                usage=dict(LEAD_USAGE),
            )
        if _Team.fail_member:
            raise RuntimeError("the builder's model stopped answering")
        if tool_msgs:
            return LLMResponse(text="noted the prices", finish_reason="stop", usage=dict(MEMBER_USAGE))
        return LLMResponse(
            tool_calls=[ToolCall(id="w1", name="write_file", arguments={
                "path": "notes.md", "content": "supplier a: 4.10\n",
            })],
            finish_reason="tool_use",
            usage=dict(MEMBER_USAGE),
        )


@pytest.fixture
def platform(project_root):
    """Built the way the daemon builds it (``daemon/app.py``): with the
    headless resolver, which grants ``delegate`` and nothing that touches the
    computer, so the coordinator can hand work to the team unattended."""
    return build_platform(project_root, ask_resolver=headless_ask_resolver())


@pytest.fixture
def engine(platform, orchestrator):
    _Team.fail_member = False
    _Team.systems = []
    platform.providers.register("mock", lambda model=None: _Team())
    return GoalEngine(platform, orchestrator)


def _tries(platform, goal_id):
    with session_scope(platform.engine) as db:
        return [Session(**r.model_dump()) for r in db.exec(select(Session).where(Session.origin == f"goal:{goal_id}"))]


def _members(platform, root_id):
    """Every session under ``root_id`` by the ``AgentRun.parent_id`` edge."""
    out: list[Session] = []
    with session_scope(platform.engine) as db:
        frontier = [r.id for r in db.exec(select(AgentRun).where(AgentRun.session_id == root_id))]
        seen = {root_id}
        while frontier:
            kids = list(db.exec(select(AgentRun).where(AgentRun.parent_id.in_(frontier))))  # type: ignore[union-attr]
            frontier = []
            for k in kids:
                if k.session_id in seen:
                    continue
                seen.add(k.session_id)
                row = db.get(Session, k.session_id)
                if row is not None:
                    out.append(Session(**row.model_dump()))
                frontier += [r.id for r in db.exec(select(AgentRun).where(AgentRun.session_id == k.session_id))]
    return out


def _events(platform, type_, goal_id):
    return [e for e in platform.event_bus.history if e.type == type_ and e.payload.get("goal_id") == goal_id]


async def test_a_team_try_is_one_objective_and_costs_the_sum_of_its_runs(engine, platform):
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True and result["status"] == "completed", result

    tries = _tries(platform, goal.id)
    assert len(tries) == 1, [t.id for t in tries]
    root = tries[0]
    # ONE objective: the coordinator, made through the mission door's function.
    assert root.agent_type is AgentType.SUPERVISOR
    assert json.loads(root.options_json or "{}").get("deliverable") is True
    members = _members(platform, root.id)
    assert members, "the coordinator handed no work to the team"
    assert all(m.status is SessionStatus.COMPLETED for m in members)
    assert all(float(m.cost_usd or 0) > 0 for m in members)

    # The try's cost on the goal is the SUM of every run of the objective.
    runs = [root, *members]
    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(sum(float(r.cost_usd or 0) for r in runs))
    assert spent["tokens"] == sum(int(r.input_tokens or 0) + int(r.output_tokens or 0) for r in runs)
    assert spent["dollars"] > float(root.cost_usd or 0)  # never the coordinator's alone
    assert spent["iterations"] == 1
    started = _events(platform, "goal.iteration_started", goal.id)
    assert started and started[-1].payload["agent"] == "team"


async def test_one_failed_member_is_a_failed_try_with_its_reason(engine, platform):
    _Team.fail_member = True
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    result = await engine.run_iteration(goal.id)

    root = _tries(platform, goal.id)[0]
    members = _members(platform, root.id)
    assert root.status is SessionStatus.COMPLETED  # the coordinator finished...
    assert any(m.status is SessionStatus.FAILED for m in members)  # ...one member did not
    assert result["ok"] is False and result["status"] == "failed", result
    assert result["reason"].startswith("Builder failed"), result["reason"]
    after = engine.store.get(goal.id)
    assert int(after.decoded_breaker().get("consecutive") or 0) == 1
    assert after.decoded_breaker()["failures"], "a failed try strikes the breaker"
    assert after.state == "active"
    done = _events(platform, "goal.iteration_completed", goal.id)
    assert done[-1].payload["ok"] is False and done[-1].payload["error"].startswith("Builder failed")
    # The failed try's cost is still every run's.
    runs = [root, *members]
    assert after.decoded_spent()["dollars"] == pytest.approx(sum(float(r.cost_usd or 0) for r in runs))


async def test_the_team_works_the_goals_own_list(engine, platform):
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    await engine.run_iteration(goal.id)
    root = _tries(platform, goal.id)[0]
    member = _members(platform, root.id)[0]
    assert platform.worklist.root_session_for(member.id) == f"goal:{goal.id}"
    assert platform.worklist.root_session_for(root.id) == f"goal:{goal.id}"


async def test_the_check_reads_the_objectives_ledger(engine, platform):
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team",
        verifier={"kind": "checks", "checks": [{"files": ["notes.md"]}]},
    )
    result = await engine.run_iteration(goal.id)
    # notes.md was written by the MEMBER, not the coordinator.
    root = _tries(platform, goal.id)[0]
    from iron_jarvis.agents.outcome import session_result

    assert "notes.md" not in (session_result(platform.engine, root.id).get("files_created") or [])
    assert result["satisfied"] is True, result
    assert engine.store.get(goal.id).state == "satisfied"
    # The checkpoint the next try reads names the member's file too (in full
    # when the member worked in a folder of its own, so the next try finds it).
    files = engine.store.get(goal.id).decoded_checkpoint()["files"]
    assert any(f.replace("\\", "/").endswith("/notes.md") or f == "notes.md" for f in files), files


async def test_a_goal_is_made_for_the_team_and_a_supervisor_goal_runs_as_one(engine, platform):
    made = await engine.create_goal(
        name="t", contract_text="Keep the price list current.", budget=BUDGET, agent_name="team"
    )
    assert made.agent_name == "team"
    old = await engine.create_goal(
        name="s", contract_text="Keep the price list current.", budget=BUDGET, agent_type="supervisor"
    )
    result = await engine.run_iteration(old.id)
    assert result["ok"] is True, result
    root = _tries(platform, old.id)[0]
    assert json.loads(root.options_json or "{}").get("deliverable") is True
    runs = [root, *_members(platform, root.id)]
    assert len(runs) > 1
    spent = engine.store.get(old.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(sum(float(r.cost_usd or 0) for r in runs))


async def test_each_team_try_is_listed_on_the_agents_page_with_its_goal(engine, platform, orchestrator):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.agents.mission import mission_view
    from iron_jarvis.daemon.routes import sessions as session_routes

    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    await engine.run_iteration(goal.id)
    solo = await engine.create_goal(name="solo", contract_text="Tidy the notes folder.", budget=BUDGET)
    await engine.run_iteration(solo.id)
    root = _tries(platform, goal.id)[0]
    solo_try = _tries(platform, solo.id)[0]

    app = FastAPI()
    session_routes.register(app, SimpleNamespace(platform=platform, orchestrator=orchestrator))
    rows = TestClient(app).get("/missions").json()["missions"]
    listed = {r["id"]: r for r in rows}
    assert root.id in listed, rows
    assert listed[root.id]["goal_id"] == goal.id
    # Listed in the goal's own words, never the list block the model was given.
    assert listed[root.id]["objective"].startswith("Keep the supplier price list current.")
    assert "## The goal's list" not in listed[root.id]["objective"]
    # A goal worked by one agent alone is not an objective.
    assert solo_try.id not in listed
    # Its screen names the goal (so it offers the goal's doors, not Run it again).
    assert mission_view(platform, root.id)["session"]["goal_id"] == goal.id


async def test_the_agents_page_door_still_makes_the_same_objective(platform, orchestrator):
    """``POST /missions`` makes its objective through the same function a
    team goal's try does: a supervisor run, ``deliverable``, ``job:mission``."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.agents.team import MISSION_ORIGIN
    from iron_jarvis.daemon.routes import sessions as session_routes

    platform.providers.register("mock", lambda model=None: _Team())
    started: list[str] = []

    def _spawn_bg(session_id, coro):  # the made run is not started here
        started.append(session_id)
        coro.close()
        return object()

    deps = SimpleNamespace(platform=platform, orchestrator=orchestrator, _spawn_bg=_spawn_bg)
    app = FastAPI()
    session_routes.register(app, deps)
    res = TestClient(app).post("/missions", json={"objective": "Compare the three suppliers."})
    assert res.status_code == 201, res.text
    with session_scope(platform.engine) as db:
        row = db.get(Session, res.json()["id"])
        assert row.origin == MISSION_ORIGIN
        assert row.agent_type is AgentType.SUPERVISOR
        assert json.loads(row.options_json or "{}").get("deliverable") is True
    assert started == [res.json()["id"]]


@pytest.mark.timeout(120)
async def test_chat_can_give_a_goal_to_the_team(tmp_path, monkeypatch):
    """goal_start's ``agent`` takes "team": the goal is made for the team and
    chat says so. The try's run is stood in for (the team's run is pinned
    above); the tool, the registry and the goal engine are the daemon's."""
    import asyncio

    from iron_jarvis.daemon.app import create_app
    from tests.test_leap08a_goal_start_tool import _completing_run, _ctx, _first_tries, _invoke

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    p.config.default_provider, p.config.default_model = "mock", ""
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    assert _ctx  # the shared context helper the call goes through
    res = await _invoke(p, ws, {"text": "keep chasing the suppliers until every quote is in", "agent": "Team"})
    assert res.ok, res.error
    assert "Who works on it: the team" in res.output, res.output
    goal = p.goal_engine.store.get(res.data["goal_id"])
    assert goal.agent_name == "team"
    await asyncio.wait_for(tries[0], 30)
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(Session).where(Session.origin == f"goal:{goal.id}")))
    assert rows and rows[0].agent_type is AgentType.SUPERVISOR
    assert json.loads(rows[0].options_json or "{}").get("deliverable") is True
