"""Intent first, release 5: the same understanding wherever work starts
(``capability_search/task_step``, ``agents/runtime.arm_for_task``, the
schedule and goal doors).

Before this release an agent run, a schedule's run and a goal's try were armed
by the word rules alone: a task whose words hold no keyword for the tool it
needs started without it. Now (release 4's step and its rules, never a second
one):

1. a run the user typed gets the step when it starts, on the run's own model,
   and starts with the tool the step names (red first: word rules only);
2. a schedule gets the step ONCE, when the user describes it; its runs carry
   that list and never ask again, so text a model or a script wrote into a
   run's task cannot add a tool through the step;
3. a run from the phone (low trust) gets no step;
4. a failed or slow step leaves the run on today's word rules;
5. a schedule or goal made before this release runs on the word rules exactly
   as before; what the step names grants nothing the word rules could not;
6. the run's usage row keeps the picks in release 2's record.

Stand-in models only: no model server is ever reached.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.agents.runtime import AgentRuntime, arm_for_task
from iron_jarvis.agents.types import get_agent_definition
from iron_jarvis.capability_search import route as RT
from iron_jarvis.capability_search import task_step as TS
from iron_jarvis.capability_search import understood as U
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, AgentType
from iron_jarvis.providers.adapters.base import LLMResponse

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

#: A made-up job whose words hold no keyword for the tool it needs
#: (``convert_document``, not on the builder's own roster): checked below.
JOB = "Sort out the year-end packet in here for me: everything into one tidy bundle, fix up the odd ones first"
NEEDED = "convert_document"
#: A tool the step would name LATER (after the schedule was described): it
#: must never reach a run, because a run does not ask the step again.
LATER = "image_resize"


def _entry(tool: str):
    return SimpleNamespace(id=tool, kind="tool", tool=tool, title=tool)


class Step:
    """A stand-in understanding step (``route.route_request``): names
    ``self.tools``; counts its calls and keeps the words it was shown."""

    def __init__(self, tools=(NEEDED,)) -> None:
        self.tools = list(tools)
        self.calls = 0
        self.seen: list[str] = []
        self.mode = "answer"

    async def __call__(self, d, body, provider, model, **kw):
        self.calls += 1
        self.seen.append(RT.last_user_text(body))
        if self.mode == "fail":
            raise RuntimeError("the model server is down")
        if self.mode == "none":
            return None
        if self.mode == "slow":
            await asyncio.Event().wait()  # never answers: the run's bound ends it
        return RT.Routed(entries=[_entry(t) for t in self.tools], provider=str(provider), model=str(model),
                         seconds=0.2, step=True)


@pytest.fixture()
def step(monkeypatch, platform):
    if getattr(platform, "orchestrator", None) is None:
        platform.orchestrator = Orchestrator(platform)  # a schedule's fire runs through it
    s = Step()
    monkeypatch.setattr(RT, "route_request", s)
    cfg = platform.config
    cfg.capability_search = True
    cfg.capability_route = True
    # Not the demo model (the step never asks the demo model); the router's
    # stream is a stand-in below, so nothing is reached.
    cfg.default_provider = "claude-cli"
    return s


def _capture(platform, seen: dict):
    async def fake_stream(*, provider=None, model=None, system, messages, tools, session_id=None,
                          task_class=None, **_kw):
        seen.setdefault("tools", []).append([s["name"] for s in tools])
        seen.setdefault("tasks", []).append(messages[0].content if messages else "")
        yield {"type": "final", "response": LLMResponse(text="done", tool_calls=[], usage={}),
               "provider": "mock", "model": "mock"}

    platform.router.stream = fake_stream
    return seen


async def _typed_run(platform, *, task: str = JOB, origin=None, trust: str = "", options=None):
    """A run as the New task box starts it: the door keeps the user's own words."""
    opts = dict(options if options is not None else TS.door_words(SimpleNamespace(task=task, origin=origin)))
    sess = await Orchestrator(platform).create_session(task, AgentType.BUILDER, origin=origin,
                                                       options=opts or None)
    if trust:
        from iron_jarvis.core.models import Session

        with session_scope(platform.engine) as db:
            row = db.get(Session, sess.id)
            row.trust = trust
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        sess = row
    return await AgentRuntime(platform).run(sess, get_agent_definition(AgentType.BUILDER)), sess


def _record(platform, session_id: str) -> dict:
    with session_scope(platform.engine) as db:
        row = db.exec(select(AgentRun).where(AgentRun.session_id == session_id)).first()
    assert row is not None and row.understood_json, "the run's usage row kept no record"
    return json.loads(row.understood_json)


# =============================================================================
# 0. The job really holds no keyword for the tool (the red reason)
# =============================================================================
def test_the_word_rules_alone_do_not_arm_the_needed_tool(platform):
    roster = get_agent_definition(AgentType.BUILDER).tools
    assert NEEDED not in roster
    assert NEEDED not in arm_for_task(platform, JOB, roster)


# =============================================================================
# 1. A typed run starts with what the step names (done-when 1)
# =============================================================================
async def test_a_typed_run_starts_with_the_tool_the_step_names(platform, step):
    seen = _capture(platform, {})
    run, sess = await _typed_run(platform)
    assert step.calls == 1
    assert step.seen == [JOB], "the step reads the user's own words"
    assert NEEDED in seen["tools"][0], "the step's pick never reached the model"
    rec = _record(platform, sess.id)
    assert rec["state"] == "answered"
    assert [(p["id"], p["got"]) for p in rec["picks"]] == [(NEEDED, "ready")]


async def test_the_step_runs_on_the_runs_own_model(platform, step, monkeypatch):
    got = {}

    async def spy(d, body, provider, model, **kw):
        got["pair"] = (provider, model)
        return await Step()(d, body, provider, model, **kw)

    monkeypatch.setattr(RT, "route_request", spy)
    _capture(platform, {})
    sess = await Orchestrator(platform).create_session(
        JOB, AgentType.BUILDER, provider="claude-cli", model="stand-in-model",
        options=TS.door_words(SimpleNamespace(task=JOB, origin=None)))
    await AgentRuntime(platform).run(sess, get_agent_definition(AgentType.BUILDER))
    assert got["pair"] == ("claude-cli", "stand-in-model")


def test_the_doors_keep_only_the_users_own_words():
    from iron_jarvis.daemon.schemas import SessionCreate, SpawnBody

    typed = SessionCreate(task=JOB + "\n\n(Attached file at C:/made/up/file.pdf)")
    assert TS.door_words(typed) == {TS.OWN_WORDS_OPTION: JOB}, "a file's name never reaches the step"
    # A chat's hand-off: the task holds a recap the model wrote; only the
    # words the user typed are kept.
    handed = SessionCreate(task="Context from our recent conversation:\nassistant: made-up reply\n\nRequest: x",
                           origin="chat", own_words="merge the two files")
    assert TS.door_words(handed) == {TS.OWN_WORDS_OPTION: "merge the two files"}
    # Another surface's run with no own words: nothing (its task is not read).
    assert TS.door_words(SessionCreate(task=JOB, origin="chat")) == {}
    assert TS.door_words(SpawnBody(task=JOB, origin="project")) == {}
    assert TS.door_words(SpawnBody(task=JOB)) == {TS.OWN_WORDS_OPTION: JOB}


def test_the_chat_hand_off_sends_the_users_message():
    from iron_jarvis.daemon.chat_hand_off import own_words_of

    plan = {"messages": [{"role": "user", "content": "first"}, {"role": "assistant", "content": "model words"},
                         {"role": "user", "content": "now merge them"}]}
    assert own_words_of(plan) == "now merge them"


# =============================================================================
# 3. The phone gets no step (done-when 3)
# =============================================================================
async def test_a_run_from_the_phone_gets_no_step(platform, step):
    _capture(platform, {})
    # Even with words in its options (forged), a low-trust run from the phone
    # is never shown to the step.
    run, sess = await _typed_run(platform, origin="comm:slack", trust="low",
                                 options={TS.OWN_WORDS_OPTION: JOB})
    assert step.calls == 0
    assert _record(platform, sess.id)["state"] == "off"


async def test_a_run_another_surface_started_gets_no_step(platform, step):
    seen = _capture(platform, {})
    # Even holding words (inherited or forged), a run another surface
    # started is never shown to the step: its task is not the user's.
    run, sess = await _typed_run(platform, origin="job:agents", options={TS.OWN_WORDS_OPTION: JOB})
    assert step.calls == 0
    assert NEEDED not in seen["tools"][0]
    assert _record(platform, sess.id) == {"state": "off", "v": 1, "why": TS.OFF_NOT_TYPED}


# =============================================================================
# 4. A failed or slow step leaves today's word rules (done-when 4)
# =============================================================================
@pytest.mark.parametrize("mode", ["fail", "none", "slow"])
async def test_a_failed_or_slow_step_leaves_the_word_rules(platform, step, mode, monkeypatch):
    monkeypatch.setattr(RT, "HEAD_START_S", 0.05)  # release 4's cloud wait, shortened
    step.mode = mode
    seen = _capture(platform, {})
    run, sess = await _typed_run(platform)
    assert run.state.value == "completed", "a failed step must never fail the run"
    expected = {s["name"] for s in platform.registry.specs(
        arm_for_task(platform, JOB, get_agent_definition(AgentType.BUILDER).tools))}
    assert set(seen["tools"][0]) == expected
    assert _record(platform, sess.id)["state"] in ("failed", "slow")


async def test_the_step_switched_off_asks_nothing(platform, step):
    platform.config.capability_route = False
    _capture(platform, {})
    await _typed_run(platform)
    assert step.calls == 0


# =============================================================================
# 5. What it names grants nothing the word rules could not
# =============================================================================
def test_a_pick_passes_the_same_gates_as_a_word_rule_pick(platform):
    reviewer = get_agent_definition(AgentType.REVIEWER).tools
    builder = get_agent_definition(AgentType.BUILDER).tools
    # Never a tool outside the word rules' own set...
    assert "shell" not in arm_for_task(platform, "hello there friend", reviewer, picked=["shell", "edit_file"])
    # ...never a writer for an agent that only reads...
    assert NEEDED not in arm_for_task(platform, "hello there friend", reviewer, picked=[NEEDED])
    # ...never a tool this install does not serve, never a chat-only one.
    assert "no_such_tool" not in arm_for_task(platform, "hello", builder, picked=["no_such_tool"])
    assert "chat_fullness" not in arm_for_task(platform, "hello", builder, picked=["chat_fullness"])
    # A pick takes the first place and the envelope's limit still holds.
    armed = arm_for_task(platform, "hello there friend", builder, picked=[NEEDED, LATER])
    assert armed[len(builder):][:2] == [NEEDED, LATER]
    assert arm_for_task(platform, "hello", builder, picked=[NEEDED], max_tools=len(builder)) == list(builder)


def test_picks_are_not_cut_to_the_word_rules_cap(platform):
    builder = get_agent_definition(AgentType.BUILDER).tools
    from iron_jarvis.tools.autoselect import AUTO_SAFE_TOOLS

    many = sorted(t for t in AUTO_SAFE_TOOLS - set(builder) - {"chat_fullness"}
                  if platform.registry.get(t) is not None)
    assert len(many) > 3
    armed = arm_for_task(platform, "hello there friend", builder, cap=3, picked=many)
    assert armed[len(builder):] == many


# =============================================================================
# 2. A schedule: the step once, when the user describes it (done-when 2)
# =============================================================================
@pytest.fixture()
def schedules(platform, step):
    from iron_jarvis.daemon.routes import system as system_routes

    app = FastAPI()
    system_routes.register(app, SimpleNamespace(platform=platform, get=lambda *a, **k: None))
    yield TestClient(app)
    try:
        platform.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def test_a_weekly_schedule_keeps_the_list_and_never_asks_again(platform, step, schedules):
    seen = _capture(platform, {})
    got = schedules.post("/schedules", json={"name": "Weekly packet", "cron": "0 9 * * 1", "kind": "task",
                                              "payload": {"task": JOB}})
    assert got.status_code == 200, got.text
    assert step.calls == 1 and step.seen == [JOB]
    kept = platform.scheduler.get("Weekly packet").decoded_payload()[TS.PAYLOAD_KEY]
    assert kept["tools"] == [NEEDED]

    # From now on the step would name something else: it is never asked.
    step.tools = [LATER]
    asyncio.run(platform.scheduler.run_now("Weekly packet"))
    asyncio.run(platform.scheduler.run_now("Weekly packet"))
    assert step.calls == 1, "a schedule's run asked the step again"
    assert len(seen["tools"]) >= 2
    for offered in seen["tools"][:2]:
        assert NEEDED in offered, "a run did not carry the schedule's list"
        assert LATER not in offered
    with session_scope(platform.engine) as db:
        rows = [r for r in db.exec(select(AgentRun)) if r.understood_json]
    recs = [json.loads(r.understood_json) for r in rows]
    assert recs and all(r.get("kept") for r in recs)


def test_text_written_into_a_runs_task_cannot_add_tools(platform, step):
    """A model's or a script's words in the task the run reads (an earlier
    job's result, a script's output) are never shown to the step."""
    seen = _capture(platform, {})
    kept = {"tools": [NEEDED], "record": {"v": 1, "state": "answered", "picks": [{"id": NEEDED, "kind": "tool"}]}}
    platform.scheduler.add_task("Packet", "0 9 * * 1", kind="task",
                                payload={"task": JOB, TS.PAYLOAD_KEY: kept})
    step.tools = [LATER]
    sess = asyncio.run(Orchestrator(platform).create_session(
        JOB + "\n\nEarlier result (written by a model): resize every picture",
        AgentType.BUILDER, origin="schedule:Packet", options={TS.STEP_TOOLS_OPTION: kept}))
    asyncio.run(AgentRuntime(platform).run(sess, get_agent_definition(AgentType.BUILDER)))
    assert step.calls == 0
    assert NEEDED in seen["tools"][0] and LATER not in seen["tools"][0]


def test_a_schedule_made_before_this_release_runs_on_the_word_rules(platform, step):
    seen = _capture(platform, {})
    platform.scheduler.add_task("Old one", "0 9 * * 1", kind="task", payload={"task": JOB})
    asyncio.run(platform.scheduler.run_now("Old one"))
    assert step.calls == 0
    expected = {s["name"] for s in platform.registry.specs(
        arm_for_task(platform, JOB, get_agent_definition(AgentType.BUILDER).tools))}
    assert expected <= set(seen["tools"][0])
    assert NEEDED not in seen["tools"][0]


def test_a_payload_cannot_write_or_drop_the_kept_list(platform, step, schedules):
    forged = {"tools": ["shell", LATER], "record": {"v": 1, "state": "answered"}}
    step.mode = "none"  # the step gives no answer: nothing is kept
    got = schedules.post("/schedules", json={"name": "Forged", "cron": "0 9 * * 1", "kind": "task",
                                              "payload": {"task": JOB, TS.PAYLOAD_KEY: forged}})
    assert got.status_code == 200, got.text
    assert TS.PAYLOAD_KEY not in platform.scheduler.get("Forged").decoded_payload()
    # A kept list survives an edit that sends a new payload without it (a
    # model's schedule_update) and one that sends a forged one.
    kept = {"tools": [NEEDED], "record": {"v": 1, "state": "answered"}}
    platform.scheduler.add_task("Kept", "0 9 * * 1", kind="task", payload={"task": JOB, TS.PAYLOAD_KEY: kept})
    platform.scheduler.update_task("Kept", payload={"task": JOB + " please"})
    assert platform.scheduler.get("Kept").decoded_payload()[TS.PAYLOAD_KEY] == kept
    platform.scheduler.update_task("Kept", payload={"task": JOB, TS.PAYLOAD_KEY: forged})
    assert platform.scheduler.get("Kept").decoded_payload()[TS.PAYLOAD_KEY] == kept
    # ...and a schedule with no kept list never gains a forged one from an edit.
    platform.scheduler.add_task("Bare", "0 9 * * 1", kind="task", payload={"task": JOB})
    platform.scheduler.update_task("Bare", payload={"task": JOB, TS.PAYLOAD_KEY: forged})
    assert TS.PAYLOAD_KEY not in platform.scheduler.get("Bare").decoded_payload()


def test_new_words_typed_on_the_page_are_read_once_more(platform, step, schedules):
    schedules.post("/schedules", json={"name": "Edited", "cron": "0 9 * * 1", "kind": "task",
                                       "payload": {"task": JOB}})
    assert step.calls == 1
    # A change of time only: the step is not asked.
    schedules.patch("/schedules/Edited", json={"cron": "0 10 * * 1"})
    assert step.calls == 1
    step.tools = [LATER]
    got = schedules.patch("/schedules/Edited", json={"payload_set": {"task": "Shrink the photos in the folder"}})
    assert got.status_code == 200, got.text
    assert step.calls == 2
    assert platform.scheduler.get("Edited").decoded_payload()[TS.PAYLOAD_KEY]["tools"] == [LATER]


def test_a_schedule_made_in_chat_keeps_what_the_replys_step_read(platform, step):
    """The model writes the task; the list kept is the chat reply's OWN step
    (which read only the user's message), and a forged one is dropped."""
    from iron_jarvis.scheduling.tools import ScheduleCreateTool
    from iron_jarvis.tools.base import ToolContext

    async def go():
        task = asyncio.get_running_loop().create_future()
        task.set_result(RT.Routed(entries=[_entry(NEEDED)], step=True))
        TS.CHAT_STEP.set(SimpleNamespace(task=task))
        ctx = ToolContext(workspace=platform.config.home, session_id="chat", agent_run_id="r",
                          config=platform.config, event_bus=platform.event_bus, engine=platform.engine)
        return await ScheduleCreateTool(platform).execute(
            {"name": "From chat", "cron": "0 9 * * 1", "task": "model-written task text",
             "payload": {TS.PAYLOAD_KEY: {"tools": ["shell"], "record": {"state": "answered"}}}}, ctx)

    res = asyncio.run(go())
    assert res.ok, res.error
    kept = platform.scheduler.get("From chat").decoded_payload()[TS.PAYLOAD_KEY]
    assert kept["tools"] == [NEEDED]
    assert step.calls == 0, "the model's task text was shown to the step"


def test_chat_step_list_reads_only_a_plain_chat_replys_own_step():
    async def go():
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(RT.Routed(entries=[_entry(NEEDED)], step=False))  # the "I can't" check's, not the step's
        TS.CHAT_STEP.set(SimpleNamespace(task=fut))
        a = TS.chat_step_list(SimpleNamespace(session_id="chat"))
        fut2 = asyncio.get_running_loop().create_future()
        fut2.set_result(RT.Routed(entries=[_entry(NEEDED)], step=True))
        TS.CHAT_STEP.set(SimpleNamespace(task=fut2))
        b = TS.chat_step_list(SimpleNamespace(session_id="session_x"))  # an agent run's tool
        c = TS.chat_step_list(SimpleNamespace(session_id="chat"))
        return a, b, c

    a, b, c = asyncio.run(go())
    assert a is None and b is None and c["tools"] == [NEEDED]


# =============================================================================
# Goals: the same, kept on the goal
# =============================================================================
def test_a_goals_tries_carry_its_kept_list(platform):
    from iron_jarvis.goals.store import GoalStore

    store = GoalStore(platform.engine)
    kept = {"tools": [NEEDED], "record": {"v": 1, "state": "answered"}}
    with_list = store.create(name="g1", contract_text=JOB, budget={"max_tokens": 10},
                             understood_json=json.dumps(kept))
    without = store.create(name="g2", contract_text=JOB, budget={"max_tokens": 10})
    engine = platform.goal_engine
    assert engine._try_options(with_list)["options"][TS.STEP_TOOLS_OPTION] == kept
    assert TS.STEP_TOOLS_OPTION not in (engine._try_options(without).get("options") or {})


def test_a_goal_typed_on_the_page_gets_the_step_once(platform, step, orchestrator):
    from iron_jarvis.daemon.routes import goals as goals_routes

    platform.goal_engine._orch = orchestrator
    app = FastAPI()
    goals_routes.register(app, SimpleNamespace(platform=platform))
    got = TestClient(app).post("/goals", json={"name": "packet", "contract_text": JOB,
                                               "budget": {"max_tokens": 1000}})
    assert got.status_code in (200, 201), got.text
    assert step.calls == 1 and step.seen == [JOB]
    rec = platform.goal_engine.store.get(got.json()["goal"]["id"])
    assert json.loads(rec.understood_json)["tools"] == [NEEDED]


# =============================================================================
# 6. The copied report says what the run's record holds
# =============================================================================
def test_the_report_words_for_a_runs_record():
    kept = {"v": 1, "state": "answered", "kept": True, "picks": [{"id": NEEDED, "kind": "tool", "got": "ready"}]}
    text = "\n".join(U.report_lines(kept))
    assert "kept for every run" in text and NEEDED in text
    off = "\n".join(U.report_lines({"v": 1, "state": "off", "why": TS.OFF_NOT_TYPED}))
    assert "not typed by the user" in off


def _finish(platform, session_id: str) -> None:
    from iron_jarvis.core.models import Session, SessionStatus

    with session_scope(platform.engine) as db:
        row = db.get(Session, session_id)
        row.status = SessionStatus.COMPLETED
        db.add(row)
        db.commit()


async def test_a_follow_up_reads_the_new_message(platform, step):
    """A continue of a typed run keeps the NEW message as its own words (the
    follow-up's task is a recap holding the earlier result); a run that kept
    none (another surface's) still keeps none."""
    from iron_jarvis.scheduling.knobs import session_options

    orch = Orchestrator(platform)
    typed = await orch.create_session(JOB, AgentType.BUILDER,
                                      options=TS.door_words(SimpleNamespace(task=JOB, origin=None)))
    _finish(platform, typed.id)
    nxt = await orch.continue_session(typed.id, "now shrink the photos too")
    assert session_options(nxt).get(TS.OWN_WORDS_OPTION) == "now shrink the photos too"
    other = await orch.create_session(JOB, AgentType.BUILDER, origin="job:agents")
    _finish(platform, other.id)
    nxt2 = await orch.continue_session(other.id, "now shrink the photos too")
    assert TS.OWN_WORDS_OPTION not in session_options(nxt2)


async def test_a_typed_run_at_low_trust_gets_no_step(platform, step):
    _capture(platform, {})
    run, sess = await _typed_run(platform, trust="low")
    assert step.calls == 0
    assert _record(platform, sess.id)["why"] == TS.OFF_LOW_TRUST


def test_a_schedule_made_in_chat_with_no_step_keeps_nothing_it_was_sent(platform, step):
    from iron_jarvis.scheduling.tools import ScheduleCreateTool
    from iron_jarvis.tools.base import ToolContext

    async def go():
        TS.CHAT_STEP.set(None)
        ctx = ToolContext(workspace=platform.config.home, session_id="chat", agent_run_id="r",
                          config=platform.config, event_bus=platform.event_bus, engine=platform.engine)
        return await ScheduleCreateTool(platform).execute(
            {"name": "No step", "cron": "0 9 * * 1", "task": "model-written task text",
             "payload": {TS.PAYLOAD_KEY: {"tools": [LATER], "record": {"state": "answered"}}}}, ctx)

    res = asyncio.run(go())
    assert res.ok, res.error
    assert TS.PAYLOAD_KEY not in platform.scheduler.get("No step").decoded_payload()


def test_a_reply_without_a_step_clears_the_last_ones(platform):
    """A reply whose step did not run never lends an earlier reply's step to
    a schedule or goal it makes (both chat lanes call start_route_first)."""
    from iron_jarvis.capability_search.understood import Understood
    from iron_jarvis.daemon import chat_turn as CT

    platform.config.capability_route = False
    TS.CHAT_STEP.set(SimpleNamespace(task=None, marker="earlier reply"))
    body = SimpleNamespace(messages=[{"role": "user", "content": JOB}], auto_tools=True, turn_id="t1",
                           provider="claude-cli")
    got = CT.start_route_first(None, SimpleNamespace(platform=platform), body, "claude-cli", "",
                               low_trust=False, plain_chat=True, record=Understood())
    assert got is None
    assert TS.CHAT_STEP.get() is None


async def test_the_step_itself_answers_a_failure_never_raises(platform, step, monkeypatch):
    """The step's own bound: a failing or slow model answers (None, record),
    whatever the caller does around it."""
    step.mode = "fail"
    routed, rec = await TS.understand(platform, JOB, "claude-cli", "")
    assert routed is None and rec["state"] == "failed"
    step.mode = "slow"
    monkeypatch.setattr(RT, "HEAD_START_S", 0.05)
    loop = asyncio.get_running_loop()
    began = loop.time()
    routed, rec = await TS.understand(platform, JOB, "claude-cli", "")
    assert routed is None and rec["state"] == "slow"
    assert loop.time() - began < 10, "the step's wait is not bounded"



# =============================================================================
# IF-5 review 1: release 4's wait, and Local only
# =============================================================================
@pytest.mark.parametrize("own,expected", [(True, 6.0), (False, 1.5)])
async def test_the_wait_is_release_4s_and_never_more_than_six_seconds(platform, step, monkeypatch, own, expected):
    """An own model waits OWN_MODEL_WAIT_S clamped to OWN_MODEL_WAIT_MAX_S
    (6 s, whatever it is set to); a cloud model HEAD_START_S. The waiter is
    injected: nothing sleeps."""
    monkeypatch.setattr(RT, "OWN_MODEL_WAIT_S", 100.0)
    monkeypatch.setattr(platform.providers, "is_own_model_provider", lambda p: own)
    asked: list = []

    async def waiter(aw, timeout):
        asked.append(timeout)
        return await aw

    monkeypatch.setattr(TS, "WAITER", waiter)
    await TS.understand(platform, JOB, "claude-cli", "")
    assert asked == [expected]
    assert all(t <= RT.OWN_MODEL_WAIT_MAX_S for t in asked)


def _cloud_default(platform):
    platform.config.default_provider = "claude-cli"  # leaves this network


async def test_a_local_only_step_never_asks_a_model_off_this_network(platform, step):
    _cloud_default(platform)
    routed, rec = await TS.understand(platform, JOB, local_only=True)
    assert step.calls == 0 and routed is None and rec == {"v": 1, "state": "off", "why": TS.OFF_LOCAL}
    # ...and inside Local only work (the scope), the same without the flag.
    from iron_jarvis.providers.egress import local_only_scope

    with local_only_scope(True):
        await TS.understand(platform, JOB)
    assert step.calls == 0
    assert TS.leaves_network(platform, "claude-cli", "") is True


async def test_a_local_only_step_on_a_model_that_stays_here_is_asked(platform, step, monkeypatch):
    from iron_jarvis.providers import egress

    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: True)
    routed, rec = await TS.understand(platform, JOB, "ollama", "stand-in", local_only=True)
    assert step.calls == 1 and rec["state"] == "answered"


def test_a_local_only_schedule_on_a_cloud_default_keeps_nothing(platform, step, schedules, monkeypatch):
    """The door already refuses a Local only schedule whose runs leave this
    network; the step's own check holds even where that door lets one
    through (the door's check stood in for: admitted)."""
    from iron_jarvis.scheduling import offers

    monkeypatch.setattr(offers, "_model_stays_home", lambda *a, **k: True)
    _cloud_default(platform)
    got = schedules.post("/schedules", json={"name": "Local weekly", "cron": "0 9 * * 1", "kind": "task",
                                              "payload": {"task": JOB, "local_only": True}})
    assert got.status_code == 200, got.text
    assert TS.PAYLOAD_KEY not in platform.scheduler.get("Local weekly").decoded_payload()
    assert step.calls == 0, "a Local only schedule's words were sent off this network"


def test_a_goal_from_a_local_only_chat_on_a_cloud_default_asks_nothing(platform, step, orchestrator, monkeypatch):
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.daemon.routes import goals as goals_routes
    from iron_jarvis.goals import tools as goal_tools

    # The door's own refusal stood in for (admitted): the step's check holds.
    monkeypatch.setattr(goal_tools, "local_only_refusal", lambda *a, **k: "")

    _cloud_default(platform)
    with session_scope(platform.engine) as db:
        db.add(ChatThreadRecord(id="t-local", title="Chat", messages_json="[]", setup_json='{"local_only": true}'))
        db.commit()
    platform.goal_engine._orch = orchestrator
    app = FastAPI()
    goals_routes.register(app, SimpleNamespace(platform=platform))
    got = TestClient(app).post("/goals", json={"name": "packet", "contract_text": JOB, "chat_thread_id": "t-local",
                                               "budget": {"max_tokens": 1000}})
    assert got.status_code in (200, 201), got.text
    assert step.calls == 0, "a Local only goal's words were sent off this network"


def test_a_schedule_asks_on_the_model_its_runs_use(platform, step, schedules, monkeypatch):
    got = {}

    async def spy(d, body, provider, model, **kw):
        got["pair"] = (provider, model)
        return await Step()(d, body, provider, model, **kw)

    monkeypatch.setattr(RT, "route_request", spy)
    schedules.post("/schedules", json={"name": "Pinned", "cron": "0 9 * * 1", "kind": "task",
                                       "payload": {"task": JOB, "provider": "claude-cli", "model": "stand-in-model"}})
    assert got["pair"] == ("claude-cli", "stand-in-model")


def _scope_spy(monkeypatch):
    """A stand-in step that records whether it was asked inside the Local
    only scope: with no provider named the router's pin does not apply, so
    the scope is the only guard against a failover to a cloud model."""
    from iron_jarvis.providers import egress

    got: list[bool] = []

    async def spy(d, body, provider, model, **kw):
        got.append(egress.local_only_now())
        return await Step()(d, body, provider, model, **kw)

    monkeypatch.setattr(RT, "route_request", spy)
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: True)
    return got


async def test_a_local_only_step_is_asked_inside_the_local_only_scope(platform, step, monkeypatch):
    got = _scope_spy(monkeypatch)
    await TS.understand(platform, JOB, local_only=True)
    await TS.understand(platform, JOB)
    assert got == [True, False]


def test_a_local_only_schedules_step_runs_inside_the_local_only_scope(platform, step, schedules, monkeypatch):
    from iron_jarvis.scheduling import offers

    monkeypatch.setattr(offers, "_model_stays_home", lambda *a, **k: True)
    got = _scope_spy(monkeypatch)
    res = schedules.post("/schedules", json={"name": "Local scoped", "cron": "0 9 * * 1", "kind": "task",
                                              "payload": {"task": JOB, "local_only": True}})
    assert res.status_code == 200, res.text
    assert got == [True]


def test_a_local_only_goals_step_runs_inside_the_local_only_scope(platform, step, orchestrator, monkeypatch):
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.daemon.routes import goals as goals_routes
    from iron_jarvis.goals import tools as goal_tools

    monkeypatch.setattr(goal_tools, "local_only_refusal", lambda *a, **k: "")
    got = _scope_spy(monkeypatch)
    with session_scope(platform.engine) as db:
        db.add(ChatThreadRecord(id="t-scoped", title="Chat", messages_json="[]", setup_json='{"local_only": true}'))
        db.commit()
    platform.goal_engine._orch = orchestrator
    app = FastAPI()
    goals_routes.register(app, SimpleNamespace(platform=platform))
    res = TestClient(app).post("/goals", json={"name": "scoped", "contract_text": JOB, "chat_thread_id": "t-scoped",
                                               "budget": {"max_tokens": 1000}})
    assert res.status_code in (200, 201), res.text
    assert got == [True]


def test_a_schedule_naming_a_custom_agent_asks_on_that_agents_model(platform, step, schedules, monkeypatch):
    got = {}

    async def spy(d, body, provider, model, **kw):
        got["pair"] = (provider, model)
        return await Step()(d, body, provider, model, **kw)

    monkeypatch.setattr(RT, "route_request", spy)
    platform.agents_registry.register("scout", "Stand-in prompt.", ["read_file"], provider="claude-cli",
                                      model="stand-in-agent-model")
    res = schedules.post("/schedules", json={"name": "Scout weekly", "cron": "0 9 * * 1", "kind": "task",
                                              "payload": {"task": JOB, "agent_type": "scout"}})
    assert res.status_code == 200, res.text
    assert got["pair"] == ("claude-cli", "stand-in-agent-model")
