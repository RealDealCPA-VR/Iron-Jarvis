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
    the Builder's model fail on its second call instead (the coordinator
    still finishes)."""

    fail_member = False
    systems: list[str] = []

    async def complete(self, *, system, messages, tools, **kw):
        _Team.systems.append(system)
        tool_msgs = [m for m in messages if m.role == "tool"]
        # The Planner holds ``delegate`` too: one agent that hands parts of
        # its work to helpers (a goal worked by it is not the team's).
        if "As the Supervisor" in system or "As the Planner" in system:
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
        if _Team.fail_member and tool_msgs:
            # Review 3 (note): its first call answered (and cost something),
            # so a failed member's spend is a figure a test can miss.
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
    # Review: the exact figures the scripted model reported (two coordinator
    # calls, two member calls), so a member's cost rolled up into the
    # coordinator's row (counted twice) goes red here.
    assert float(root.cost_usd or 0) == pytest.approx(2 * LEAD_USAGE["cost_usd"])
    assert int(root.input_tokens or 0) + int(root.output_tokens or 0) == 2 * 1100
    assert spent["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + 2 * MEMBER_USAGE["cost_usd"])
    assert spent["tokens"] == 2 * 1100 + 2 * 440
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
    # The failed try's cost is still every run's, the failed member's call
    # included (review 3: it cost something, so leaving it out goes red).
    failed = [m for m in members if m.status is SessionStatus.FAILED]
    assert float(failed[0].cost_usd or 0) == pytest.approx(MEMBER_USAGE["cost_usd"])
    runs = [root, *members]
    assert after.decoded_spent()["dollars"] == pytest.approx(sum(float(r.cost_usd or 0) for r in runs))
    assert after.decoded_spent()["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + MEMBER_USAGE["cost_usd"])


async def test_a_member_the_user_stopped_is_not_a_failure(engine, platform):
    """The Handbook's "a part you stopped yourself does not count as a
    failure": ``_failed_member`` over the real run tree of a real try, with
    the member's row as the user's stop (CANCELLED) and as a failure."""
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    await engine.run_iteration(goal.id)
    root = _tries(platform, goal.id)[0]
    (member,) = _members(platform, root.id)

    def _set(status, summary):
        with session_scope(platform.engine) as db:
            row = db.get(Session, member.id)
            row.status, row.summary = status, summary
            db.add(row)
            db.commit()

    _set(SessionStatus.CANCELLED, "Stopped by you.")
    assert engine._failed_member(root.id, team=True) == ""
    _set(SessionStatus.FAILED, "The run failed: the disk is full\nmore detail")
    assert engine._failed_member(root.id, team=True) == "Builder failed: the disk is full"


async def test_in_a_project_with_a_team_only_that_team_is_asked(engine, platform):
    """The Handbook's "in a project with a team, only that team is asked":
    the try is made with the project's team on its run (``options.team``,
    which ``delegate`` / ``spawn_agent`` / ``consult`` hold to)."""
    from iron_jarvis.core.models import Project

    with session_scope(platform.engine) as db:
        project = Project(name="Suppliers", team_json=json.dumps(["builder"]))
        db.add(project)
        db.commit()
        pid = project.id
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team",
        project_id=pid,
    )
    await engine.run_iteration(goal.id)
    root = _tries(platform, goal.id)[0]
    assert root.project_id == pid
    assert json.loads(root.options_json or "{}").get("team") == ["builder"]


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


async def test_a_chat_goals_done_when_check_reads_every_run_of_the_try(engine, platform):
    """Review: a goal made in chat with a real model gets the ``adversarial``
    checker, whose checks read the goal-wide candidates
    (``_goal_try_files`` -> ``_kept_by_try``), not tier 1's. A file the
    MEMBER made passes its "Done when" check; with no real model the judge
    is pending (never a made-up verdict), so nothing is unmet."""
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team",
        verifier={"kind": "adversarial", "checks": [{"files": ["notes.md"]}]},
    )
    assert goal.decoded_verifier()["kind"] == "adversarial"
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True and result["status"] == "completed", result
    assert "unmet" not in result, result  # the member's notes.md passed the check
    assert result.get("pending"), result  # the judge could not run: pending
    assert result["satisfied"] is False
    root = _tries(platform, goal.id)[0]
    from iron_jarvis.agents.outcome import files_kept

    assert not [n for n, _p in files_kept(platform.engine, root.id) if n.endswith("notes.md")]


async def test_a_local_only_goal_says_only_the_failed_members_name_in_an_ordinary_chat(engine, platform):
    """Review: a Local only goal reporting into a chat that is NOT Local only
    keeps the failed member's own words home: the report says exactly
    "<Name> failed." (its name is not the goal's words)."""
    from iron_jarvis.agents.chat_delivery import report_lead
    from iron_jarvis.core.models import ChatThreadRecord

    _Team.fail_member = True
    tid = "thread-l08d-plain"
    with session_scope(platform.engine) as db:
        db.add(ChatThreadRecord(id=tid, title="Plain", messages_json="[]", setup_json="{}"))
        db.commit()
    goal = await engine.create_goal(
        name="prices PROBE-NAME", contract_text="Keep the supplier price list current.", budget=BUDGET,
        agent_name="team", chat_thread_id=tid, local_only=True, origin="chat",
    )
    result = await engine.run_iteration(goal.id, by_person=True)
    assert result["member_failed"] is True, result
    assert result["reason"].startswith("Builder failed: "), result["reason"]  # the goal's own record keeps it
    with session_scope(platform.engine) as db:
        msgs = json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")
    (line,) = [m for m in msgs if isinstance(m, dict) and m.get("reportFrom")]
    assert line["reportFrom"]["outcome"] == "Failed", line
    assert line["content"].splitlines()[0] == f"{report_lead('goal', '')} Builder failed.", line["content"]
    assert "stopped answering" not in line["content"] and "PROBE-NAME" not in line["content"], line["content"]


async def test_a_team_try_whose_runs_cannot_be_read_is_a_failed_try(engine, platform, monkeypatch):
    """Review: a TEAM try whose run tree cannot be read is never "done" over
    runs nobody read: it fails in ``TEAM_UNREAD_WORDS``, strikes the breaker
    and satisfies nothing."""
    from iron_jarvis.goals.engine import TEAM_UNREAD_WORDS

    def unreadable(session_id):
        raise RuntimeError("database is locked")

    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team",
        verifier={"kind": "checks", "checks": [{"files": ["notes.md"]}]},
    )
    monkeypatch.setattr(engine, "_members_of", unreadable)
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is False and result["status"] == "failed", result
    assert result["reason"] == TEAM_UNREAD_WORDS and result["satisfied"] is False
    after = engine.store.get(goal.id)
    assert after.state == "active" and int(after.decoded_breaker().get("consecutive") or 0) == 1
    assert after.decoded_breaker().get("last_reason") == TEAM_UNREAD_WORDS


async def test_a_solo_try_whose_runs_cannot_be_read_keeps_its_own_verdict(engine, platform, monkeypatch):
    """The other side of the same guard: a try of ONE agent (not the team)
    whose tree cannot be read keeps the verdict it had before 08-d."""

    def unreadable(session_id):
        raise RuntimeError("database is locked")

    goal = await engine.create_goal(name="notes", contract_text="Tidy the notes folder.", budget=BUDGET)
    monkeypatch.setattr(engine, "_members_of", unreadable)
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True and result["status"] == "completed", result


async def test_a_goal_whose_own_agent_hands_work_to_helpers_counts_them_and_fails_with_them(engine, platform):
    """Review: a goal worked by ONE agent that hands parts to helpers (the
    Planner holds ``delegate``) is not the team's (no objective), yet its
    try's cost is every run's and a helper that failed fails the try."""
    goal = await engine.create_goal(
        name="plan", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_type="planner"
    )
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True, result
    root = _tries(platform, goal.id)[0]
    assert root.agent_type is AgentType.PLANNER
    assert not json.loads(root.options_json or "{}").get("deliverable")  # not an objective
    helpers = _members(platform, root.id)
    assert helpers and all(h.status is SessionStatus.COMPLETED for h in helpers)
    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + 2 * MEMBER_USAGE["cost_usd"])

    _Team.fail_member = True
    failing = await engine.create_goal(
        name="plan2", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_type="planner"
    )
    result = await engine.run_iteration(failing.id)
    assert _tries(platform, failing.id)[0].status is SessionStatus.COMPLETED  # the planner finished...
    assert result["ok"] is False and result["reason"].startswith("Builder failed"), result
    assert int(engine.store.get(failing.id).decoded_breaker().get("consecutive") or 0) == 1


@pytest.mark.parametrize("ending", ["completed", "crashed", "cancelled"])
async def test_every_ending_settles_the_tries_spend_off_the_loop(engine, platform, monkeypatch, ending):
    """Review: ``_settle_spend`` reads every run of the try (several SELECTs
    per depth), so EVERY ending calls it off the event loop."""
    import asyncio

    seen: list[str] = []
    real = engine._settle_spend

    def settle(*a, **k):
        try:
            asyncio.get_running_loop()
            seen.append("loop")
        except RuntimeError:
            seen.append("thread")
        return real(*a, **k)

    monkeypatch.setattr(engine, "_settle_spend", settle)
    if ending != "completed":
        async def run_session(session):
            if ending == "crashed":
                raise RuntimeError("the model went away")
            raise asyncio.CancelledError()

        monkeypatch.setattr(engine, "_run_session", run_session)
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    result = await engine.run_iteration(goal.id)
    assert result["status"] == {"completed": "completed", "crashed": "failed", "cancelled": "cancelled"}[ending]
    assert seen == ["thread"], seen


async def test_chat_names_the_team_one_way_in_the_goal_list(engine, platform, monkeypatch):
    """Review: the goal list chat reads names the team as goal_start does
    ("the team"), never the stored "team"."""
    from iron_jarvis.goals.tools import TEAM_WORKER_WORDS
    from iron_jarvis.settings.records_history import contract_lines, contract_rows

    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    assert goal.agent_name == "team"
    monkeypatch.setattr(platform, "goal_engine", engine)
    (line,) = [ln for ln in contract_lines(contract_rows(platform)) if goal.id in ln]
    assert f"who works on it: {TEAM_WORKER_WORDS}" in line and TEAM_WORKER_WORDS == "the team", line
    assert "who works on it: team" not in line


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


# --------------------------------------------------------------------------- #
# Review 2: every "nothing new" decision reads every run of the try.
# --------------------------------------------------------------------------- #


def _chat_thread(platform, tid: str) -> str:
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(platform.engine) as db:
        db.add(ChatThreadRecord(id=tid, title="Suppliers", messages_json="[]", setup_json="{}"))
        db.commit()
    return tid


def _goal_reports(platform, tid: str) -> list[dict]:
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(platform.engine) as db:
        msgs = json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")
    return [m for m in msgs if isinstance(m, dict) and (m.get("reportFrom") or {}).get("kind") == "goal"]


async def test_a_team_try_whose_member_changed_a_file_is_told_never_quiet(engine, platform, monkeypatch):
    """Review 2 (blocking): the quiet decision (08-c, D-08.3) read only the
    coordinator's receipt, so a team try whose MEMBER wrote a file read as
    "found nothing new": no report, and the goal's page said so. Two tries
    nobody pressed Run now for, of a goal that reports to a chat; the
    member writes ``notes.md`` on each: both are told."""
    from iron_jarvis.agents import chat_delivery
    from iron_jarvis.agents.outcome import session_result

    told: list[dict] = []
    real = chat_delivery.report_to_chat

    def counting(p, thread_id, report, **kw):
        if report.get("kind") == "goal":
            told.append(dict(report))
        return real(p, thread_id, report, **kw)

    monkeypatch.setattr(chat_delivery, "report_to_chat", counting)
    tid = _chat_thread(platform, "thread-l08d-quiet")
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET,
        agent_name="team", chat_thread_id=tid,
    )
    first = await engine.run_iteration(goal.id)
    second = await engine.run_iteration(goal.id)
    assert first["status"] == second["status"] == "completed", (first, second)
    root = next(t for t in _tries(platform, goal.id) if t.id == second["session_id"])
    # The coordinator changed nothing itself: only its member did.
    own = session_result(platform.engine, root.id)
    assert not own.get("files_created") and not own.get("files_changed") and not int(own.get("revertable") or 0)
    (member,) = _members(platform, root.id)
    assert session_result(platform.engine, member.id).get("files_created") == ["notes.md"]

    # Both tries wrote their report (the chat folds a goal's reports of one
    # day into one line, so the writer's calls are counted).
    assert [r["run_id"] for r in told] == [first["session_id"], second["session_id"]], told
    assert _goal_reports(platform, tid), "the report reached the chat"
    assert engine.store.get(goal.id).decoded_wake_state().get("quiet") is None


async def test_a_member_that_left_a_question_open_is_told_under_tell_me_less(engine, platform):
    """Review 2, the same kind: "needs you" is every run's too. Under Tell me
    less, a try whose MEMBER left a question the clock answered is told (the
    coordinator's own receipt has none)."""
    from iron_jarvis.core.events import EventType
    from iron_jarvis.core.ids import new_id
    from iron_jarvis.core.models import EventRecord

    tid = _chat_thread(platform, "thread-l08d-less")
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET,
        agent_name="team", chat_thread_id=tid, tell="less",
    )
    result = await engine.run_iteration(goal.id, by_person=True)
    root = _tries(platform, goal.id)[0]
    (member,) = _members(platform, root.id)
    receipt = await engine._try_receipt(root.id)
    assert int(receipt.get("unanswered_asks") or 0) == 0
    goal = engine.store.get(goal.id)
    # Control: a member that changed a file but asked nothing is kept quiet
    # under Tell me less, in its own words.
    assert engine._quiet_or_tell(goal, result, receipt, woke=True) == (False, "asked_less")
    with session_scope(platform.engine) as db:
        db.add(EventRecord(id=new_id("evt"), type=EventType.APPROVAL_RESOLVED, session_id=member.id,
                           payload_json=json.dumps({"decision": "timeout"})))
        db.commit()
    assert engine._quiet_or_tell(engine.store.get(goal.id), result, receipt, woke=True) == (True, "")


async def test_runs_under_a_try_that_cannot_be_read_count_as_changed(engine, platform, monkeypatch):
    """Review 2: unsure is told, never hidden. A tree that cannot be read
    counts as changed and as needing you; a try that handed out no work
    reads (False, False)."""
    from iron_jarvis.agents import objective
    from iron_jarvis.goals import wake as W

    solo = await engine.create_goal(name="notes", contract_text="Tidy the notes folder.", budget=BUDGET)
    await engine.run_iteration(solo.id)
    solo_try = _tries(platform, solo.id)[0]
    assert W.members_ledger(platform.engine, solo_try.id) == (False, False)
    assert W.members_ledger(platform.engine, "") == (False, False)

    def unreadable(engine, session_id):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(objective, "run_tree", unreadable)
    assert W.members_ledger(platform.engine, solo_try.id) == (True, True)


class _DeepTeam(_Team):
    """The coordinator hands the work to the Automation agent (``delegate``
    takes it: it holds ``spawn_agent``, not ``delegate``), which starts the
    Builder as its own helper (``spawn_agent``): a member two levels down."""

    async def complete(self, *, system, messages, tools, **kw):
        answered = [m for m in messages if m.role == "tool"]
        if "As the Supervisor" in system and not answered:
            _Team.systems.append(system)
            return LLMResponse(
                tool_calls=[ToolCall(id="d0", name="delegate", arguments={
                    "agent_type": "automation",
                    "task": "get the supplier prices noted, by a helper of your own",
                })],
                finish_reason="tool_use",
                usage=dict(LEAD_USAGE),
            )
        if "As the Automation agent" in system:
            _Team.systems.append(system)
            if answered:
                return LLMResponse(text="the builder noted the prices", finish_reason="stop", usage=dict(LEAD_USAGE))
            return LLMResponse(
                tool_calls=[ToolCall(id="s0", name="spawn_agent", arguments={
                    "agent": "builder", "task": "check the three suppliers' prices and note them",
                })],
                finish_reason="tool_use",
                usage=dict(LEAD_USAGE),
            )
        return await super().complete(system=system, messages=messages, tools=tools, **kw)


async def test_a_member_two_levels_down_counts_on_the_goal_and_in_its_ledger(engine, platform):
    """Review 2 (note): "every run at every depth". The Builder works for
    the Automation agent, not the coordinator: its cost is on the goal, its
    file is in the checkpoint, and the quiet decision sees it changed
    something."""
    from iron_jarvis.goals import wake as W

    platform.providers.register("mock", lambda model=None: _DeepTeam())
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is True and result["status"] == "completed", result
    root = _tries(platform, goal.id)[0]
    members = _members(platform, root.id)
    assert [m.agent_type for m in members] == [AgentType.AUTOMATION, AgentType.BUILDER]
    assert all(m.status is SessionStatus.COMPLETED for m in members)
    # The Builder's run was handed out by the Automation agent's run (depth 2).
    with session_scope(platform.engine) as db:
        middle_runs = {r.id for r in db.exec(select(AgentRun).where(AgentRun.session_id == members[0].id))}
        builder_run = db.exec(select(AgentRun).where(AgentRun.session_id == members[1].id)).first()
    assert builder_run is not None and builder_run.parent_id in middle_runs

    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(4 * LEAD_USAGE["cost_usd"] + 2 * MEMBER_USAGE["cost_usd"])
    assert spent["tokens"] == 4 * 1100 + 2 * 440
    files = engine.store.get(goal.id).decoded_checkpoint()["files"]
    assert any(f.replace("\\", "/").endswith("/notes.md") or f == "notes.md" for f in files), files
    assert W.members_ledger(platform.engine, root.id) == (True, False)
    # Review 3: the Autonomy page's last day reads the same depth.
    from iron_jarvis.goals.digest import compose_digest

    (row,) = [g for g in compose_digest(platform, 24)["goals"] if g["id"] == goal.id]
    assert row["spent"]["dollars"] == pytest.approx(spent["dollars"]) and row["spent"]["tokens"] == spent["tokens"]
    assert [f.replace("\\", "/").rsplit("/", 1)[-1] for f in row["results"][0]["files"]] == ["notes.md"]


async def test_a_rehearsal_of_a_team_goal_is_one_objective_whose_members_changes_are_held(engine, platform, monkeypatch):
    """Review 2 (note): a goal made in chat rehearses first (D-06.1), so a
    team goal's first try is often a rehearsal. It is one objective too, its
    member inherits the rehearsal (its ``notes.md`` is held, not written),
    the report settles, and the goal's books do not move."""
    import asyncio
    from pathlib import Path

    from iron_jarvis.tools import rehearsal_runs as RR
    from iron_jarvis.tools.rehearsal import REHEARSAL_OPTION

    monkeypatch.setattr(platform, "goal_engine", engine)
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    before = engine.store.get(goal.id).decoded_spent()
    started = await RR.start(platform, "goal", goal.id)
    rid = started["id"]
    driver = RR._DRIVERS.get(rid)
    if driver is not None:
        await driver
    view = await asyncio.to_thread(RR.report, platform, rid)
    assert view["status"] == "ready", view

    root = _tries(platform, goal.id)[0]
    options = json.loads(root.options_json or "{}")
    assert root.agent_type is AgentType.SUPERVISOR
    assert options.get("deliverable") is True and options.get(REHEARSAL_OPTION) == rid
    (member,) = _members(platform, root.id)
    assert json.loads(member.options_json or "{}").get(REHEARSAL_OPTION) == rid
    assert [w["words"] for w in view["would"] if "notes.md" in w["words"]] == ["write notes.md"], view["would"]
    assert member.workspace_path and not (Path(member.workspace_path) / "notes.md").exists()
    assert engine.store.get(goal.id).decoded_spent() == before


class _ScheduleTeam:
    """The demo model's answer for a schedule run by the team: the
    coordinator hands the noting to the Builder, which writes ``NOTE.md``;
    given its last report, the coordinator says NO CHANGE."""

    def __call__(self, messages, tools, system=""):
        told = (system or "") + "\n".join(str(m.content or "") for m in messages)
        answered = any(m.role == "tool" for m in messages)
        if "As the Supervisor" in (system or ""):
            if not answered:
                return LLMResponse(tool_calls=[ToolCall(id="d1", name="delegate", arguments={
                    "agent_type": "builder", "task": "note today's prices in NOTE.md",
                })], finish_reason="tool_use")
            if "Your last report" in told:
                return LLMResponse(text="NO CHANGE\nThe same two prices as before.")
            return LLMResponse(text="Prices today: paper 10, ink 20.")
        if answered:
            return LLMResponse(text="noted the prices")
        return LLMResponse(tool_calls=[ToolCall(id="w1", name="write_file", arguments={
            "path": "NOTE.md", "content": "paper 10\n",
        })], finish_reason="tool_use")


@pytest.mark.usefixtures("no_network")
@pytest.mark.timeout(300)
def test_a_schedule_run_by_the_team_whose_member_changed_a_file_is_reported(tmp_path, monkeypatch):
    """Review 2, the same kind on the other door: a schedule told to report
    only when something changed (39-c) believed the coordinator's NO CHANGE
    over its own receipt, though its member wrote a file. Through the real
    app, its schedule tool and its fire: the second fire is a full report."""
    import asyncio

    from fastapi.testclient import TestClient

    from iron_jarvis.agents import chat_delivery as cd
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.providers.adapters import mock as M
    from iron_jarvis.scheduling.tools import ScheduleCreateTool
    from tests.test_leap39c_report_when import _chat, _ctx, _fire, _reports, _week

    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    monkeypatch.setattr(M.MockLLMAdapter, "_default_behavior", staticmethod(_ScheduleTeam()))
    try:
        chat = _chat(p)
        made = asyncio.run(ScheduleCreateTool(p).execute({
            "name": "Friday prices", "cron": "0 9 * * 5", "task": "check the prices and say what changed",
            "report_when": "changed", "payload": {"agent_type": "supervisor"},
        }, _ctx(p, tmp_path, chat)))
        assert made.ok, made.error
        _fire(c, monkeypatch, _week(0))
        _fire(c, monkeypatch, _week(1))
        with session_scope(p.engine) as db:
            runs = [r for r in db.exec(select(Session)) if r.agent_type is AgentType.SUPERVISOR]
        assert len(runs) == 2 and all(_members(p, r.id) for r in runs), "each fire was the team's"
        reports = _reports(p, chat)
        assert len(reports) == 2, [m.get("content") for m in reports]
        assert "NO CHANGE" not in reports[1]["content"], "the mark never reaches the chat"
    finally:
        try:
            p.scheduler.shutdown()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Review 3: every reader of a try's runs reads all of them, and a rehearsal
# is never listed as a try.
# --------------------------------------------------------------------------- #


async def test_the_last_day_on_autonomy_counts_every_run_of_a_team_try(engine, platform):
    """Review 3 (blocking): the Autonomy page's "Last 24h, what your goals
    did while you were away" (``goals/digest.compose_digest``) read only the
    runs stamped ``goal:<id>``, so a team goal's line left out every member:
    its spend was the coordinator's ($0.50 beside the card's $0.75), its
    result named no file a member made, and a member's question held while
    nobody watched was missing. One real team try: the digest's spend is
    the goal's own, its result names ``notes.md``, the member's held
    question is listed."""
    from iron_jarvis.core.events import EventType
    from iron_jarvis.core.ids import new_id
    from iron_jarvis.core.models import EventRecord
    from iron_jarvis.goals.digest import compose_digest

    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    result = await engine.run_iteration(goal.id)
    assert result["status"] == "completed", result
    root = _tries(platform, goal.id)[0]
    (member,) = _members(platform, root.id)
    assert member.origin is None  # a member is not stamped with the goal
    # The member asked for something and nobody answered before the clock did.
    with session_scope(platform.engine) as db:
        db.add(EventRecord(id=new_id("evt"), type=EventType.APPROVAL_REQUESTED, session_id=member.id,
                           payload_json=json.dumps({"approval_id": "apr-l08d-held", "tool": "run_command"})))
        db.add(EventRecord(id=new_id("evt"), type=EventType.APPROVAL_RESOLVED, session_id=member.id,
                           payload_json=json.dumps({"approval_id": "apr-l08d-held", "decision": "timeout"})))
        db.commit()

    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + 2 * MEMBER_USAGE["cost_usd"])
    (row,) = [g for g in compose_digest(platform, 24)["goals"] if g["id"] == goal.id]
    assert row["spent"]["dollars"] == pytest.approx(spent["dollars"]), row["spent"]
    assert row["spent"]["tokens"] == spent["tokens"], row["spent"]
    assert row["spent"]["words"] == f"${spent['dollars']:.2f} spent"
    (res,) = row["results"]
    assert res["session_id"] == root.id
    assert [f.replace("\\", "/").rsplit("/", 1)[-1] for f in res["files"]] == ["notes.md"], res
    assert [(a["approval_id"], a["decision"]) for a in row["asks_held"]] == [("apr-l08d-held", "timeout")]


async def test_a_rehearsal_of_a_team_goal_is_not_listed_as_one_of_its_tries(engine, platform, orchestrator, monkeypatch):
    """Review 3 (should): ``GET /missions`` listed a supervisor run stamped
    ``goal:`` as a goal's try, so a team goal's REHEARSAL (the first run of
    almost every goal made in chat, D-06.1) showed on the Agents page tagged
    "A goal's try" beside "Rehearsed". A rehearsal is not a try: it is left
    out, and the goal's real try after it is listed."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.routes import sessions as session_routes
    from iron_jarvis.tools import rehearsal_runs as RR
    from iron_jarvis.tools.rehearsal import REHEARSAL_OPTION

    monkeypatch.setattr(platform, "goal_engine", engine)
    goal = await engine.create_goal(
        name="prices", contract_text="Keep the supplier price list current.", budget=BUDGET, agent_name="team"
    )
    started = await RR.start(platform, "goal", goal.id)
    driver = RR._DRIVERS.get(started["id"])
    if driver is not None:
        await driver
    (rehearsal,) = _tries(platform, goal.id)
    assert json.loads(rehearsal.options_json or "{}").get(REHEARSAL_OPTION) == started["id"]
    assert rehearsal.agent_type is AgentType.SUPERVISOR
    result = await engine.run_iteration(goal.id, by_person=True)
    assert result["status"] == "completed", result
    (real,) = [t for t in _tries(platform, goal.id) if t.id != rehearsal.id]

    app = FastAPI()
    session_routes.register(app, SimpleNamespace(platform=platform, orchestrator=orchestrator))
    listed = {r["id"]: r for r in TestClient(app).get("/missions").json()["missions"]}
    assert rehearsal.id not in listed, listed.get(rehearsal.id)
    assert listed[real.id]["goal_id"] == goal.id


def test_only_the_objective_function_sets_the_deliverable_option():
    """The rules say only ``agents/objective.create_objective`` sets the
    run option ``deliverable`` (the Agents page's door and a team goal's
    try). A source guard: no other file under ``src/`` writes it True."""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    setter = re.compile(r"""["']deliverable["']\s*(?:\]\s*=|:)\s*True|\bdeliverable\s*=\s*True""")
    found = sorted(
        str(path.relative_to(src)).replace("\\", "/")
        for path in src.rglob("*.py")
        if setter.search(path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n"))
    )
    assert found == ["agents/objective.py"], found
