"""Leap 08-a: ``goal_start`` — ONE chat door for a goal that works.

Through the real daemon: the real stream lane (a scripted model calls the
tool, the card is answered through ``/chat/approvals``, the Undo through
``POST /undo/{id}``), the real registry, the real goal engine and the real
``GET /goals``. The only stand-ins: the model's words, the try's run
(``orchestrator.run_session``) and, where a real model is chosen, the
checker's one call. Pinned:

* it ASKS first (a card); the goal it makes is the row ``GET /goals``
  returns, with who works on it, "Done when", its budget and its checker;
  its first try starts at once; its Undo removes the goal;
* the arming: the stream lane offers it for "keep at it until it is done" and
  "set a goal …"; the POST lane, which cannot show a card, never does;
* made inside Local only work it is Local only on every try, and one whose
  tries would leave this network is refused at the door, nothing made;
* an agent that cannot take it is refused at the door, in words;
* DONE WHEN (the phase's own): a goal made in chat for a custom agent ends
  itself as satisfied.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.engine import _JUDGE_SYSTEM
from iron_jarvis.providers import egress
from iron_jarvis.settings import records
from iron_jarvis.tools.base import ToolContext
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_settings_chat_tools_v1321 import _body, _calls_stream, _undo_card
from tests.test_settings_records_v1321 import _approve_all, _card

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

ASK = "keep chasing the suppliers until every quote is in"
MODEL = "claude-haiku-test"


def _first_tries(p, monkeypatch) -> list:
    """The goal's first tries the tool launches, through the REAL managed
    launcher (watched, never stubbed), so a test can await them."""
    tasks: list = []
    real = p.orchestrator.spawn_managed

    def spy(key, coro):
        task = real(key, coro)
        if str(key).startswith("goal-start:") and task is not None:
            tasks.append(task)
        return task

    monkeypatch.setattr(p.orchestrator, "spawn_managed", spy)
    return tasks


def _completing_run(p, summary="Chased two suppliers."):
    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = summary
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    return run_session


def _goal_sessions(p, goal_id):
    with session_scope(p.engine) as db:
        return list(db.exec(select(Session).where(Session.origin == f"goal:{goal_id}")))


async def _approve_noting(app, asked: list):
    """``_approve_all``, keeping each approval card the stream lane showed."""
    approve = await _approve_all(app, [])

    async def note(data):
        asked.append(dict(data))
        await approve(data)

    return note


@pytest.mark.asyncio
async def test_it_asks_first_and_its_goal_is_the_row_get_goals_returns(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    # Leap 06-c: the user said to start it now (``rehearse_first: false``).
    args = {"text": ASK, "done_when": 'quotes.xlsx is made and it says "all quotes in"', "budget": 3,
            "rehearse_first": False}
    p.router.stream = _calls_stream([("goal_start", args)])
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    asked: list[dict] = []

    frames = await _drive_stream(app, _body(ASK), await _approve_noting(app, asked))

    assert [a["tool"] for a in asked] == ["goal_start"], "goal_start asks first, on a card"
    # Review (G10): the card says what it may spend, in dollars, every time,
    # and (review 4) only what the engine does: the budget is checked before
    # each try, so the try that reaches it may go past it.
    # Leap 06-c review: and, asked to start it for real now, that the yes
    # keeps it without rehearsing.
    assert asked[0].get("cost_note") == (
        "This goal's budget is $3.00, checked before each try, so the try that reaches it may go past it. "
        "Its first try starts as soon as you say yes. "
        "Keep it without rehearsing: it runs for real from the start, with no rehearsal first."
    ), asked[0]
    assert "up to" not in asked[0]["cost_note"] and "in all" not in asked[0]["cost_note"]
    assert asked[0].get("can_always") is False
    card = _card(frames, "Goal created")
    assert card["label"] == f"Goal “{ASK}”"
    assert "Who works on it: Iron Jarvis" in card["new"] and "budget $3.00" in card["new"]
    client = TestClient(app)
    (goal,) = client.get("/goals").json()["goals"]
    assert goal["contract_text"] == ASK and goal["origin"] == "chat"
    assert goal["agent_name"] == "" and goal["done_when"] == args["done_when"]
    assert goal["budget"] == {"max_dollars": 3.0}
    # No real model is chosen here (the demo model): only the owner ends it.
    assert goal["verifier"]["kind"] == "manual"
    assert goal["checker_words"] == (
        "Only you can mark this done. Press Mark done on Autonomy, or say it is done in chat."
    )
    # Its first try started at once (after the card's yes).
    assert len(tries) == 1
    await asyncio.wait_for(tries[0], 30)
    assert len(_goal_sessions(p, goal["id"])) == 1
    assert client.get(f"/goals/{goal['id']}").json()["goal"]["spent"]["iterations"] == 1

    # Its Undo removes the goal (and its schedule, and stops a try in flight).
    await _undo_card(app, card)
    assert client.get("/goals").json()["goals"] == []


def test_the_stream_lane_offers_it_and_the_post_lane_never_does(tmp_path):
    app = create_app(str(tmp_path))
    d = app.state.d
    for text in (
        ASK,
        "keep working on the migration until the tests pass",
        "don't stop after one go",
        "set a goal to finish the Johnson audit",
    ):
        assert "goal_start" in records.record_tools_for(text), text
        assert "goal_start" in CT.settings_ask_tools(d, text, [], []), text
        # The POST lane serves the phone and API callers: no card there.
        assert "goal_start" not in CT.post_record_tools(d, text, []), text
    for text in (
        "my goal this year is to run a marathon",
        "keep the lights on",
        "what goals do I have?",
        "keep it short",
    ):
        assert "goal_start" not in records.record_tools_for(text), text
    tool = app.state.platform.registry.get("goal_start")
    assert app.state.platform.permissions.mode_for(tool.perm_key()).value == "ask"


def _ctx(p, ws) -> ToolContext:
    return ToolContext(
        workspace=ws, session_id="session_l08a", agent_run_id="run_l08a", config=p.config,
        event_bus=p.event_bus, engine=p.engine, turn_id="turn-l08a", thread_id="",
    )


async def _invoke(p, ws, args, *, local_only=False):
    # Leap 06-c: started for real (``rehearse_first: false``), as the user can
    # say; a goal that waits to be kept is pinned in tests/test_leap06c_*.py.
    args = {"rehearse_first": False, **args}
    if local_only:
        with egress.local_only_scope(True):
            return await p.registry.invoke("goal_start", args, _ctx(p, ws), p.permissions, session_allow=["goal_start"])
    return await p.registry.invoke("goal_start", args, _ctx(p, ws), p.permissions, session_allow=["goal_start"])


@pytest.mark.asyncio
async def test_made_in_local_only_work_it_is_local_only_on_every_try(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    p.config.default_provider, p.config.default_model = "mock", ""
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    res = await _invoke(p, ws, {"text": ASK}, local_only=True)
    assert res.ok, res.error
    goal = p.goal_engine.store.get(res.data["goal_id"])
    assert goal.local_only is True
    await asyncio.wait_for(tries[0], 30)
    second = await p.goal_engine.run_iteration(goal.id)  # a later try, outside any scope
    assert second["ok"] is True
    from iron_jarvis.scheduling.knobs import session_options

    rows = _goal_sessions(p, goal.id)
    assert len(rows) == 2 and all(session_options(r).get("local_only") is True for r in rows)

    # A model off this network: refused at the door, in words; nothing made.
    p.config.default_provider, p.config.default_model = "anthropic", MODEL
    before = len(p.goal_engine.store.list())
    refused = await _invoke(p, ws, {"text": "keep at it until it is done"}, local_only=True)
    assert not refused.ok
    assert refused.error.startswith("This work is Local only, so a goal it sets up may run only on a model")
    assert "Nothing was made." in refused.error
    assert len(p.goal_engine.store.list()) == before


@pytest.mark.asyncio
async def test_an_agent_that_cannot_take_it_is_refused_at_the_door(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    p.agents_registry.register("remy", "You chase quotes.", ["read_file"])
    p.agents_registry.set_paused("remy", "day off")
    tries = _first_tries(p, monkeypatch)
    res = await _invoke(p, ws, {"text": ASK, "agent": "remy"})
    assert not res.ok and res.error == "That agent cannot work on a goal now: remy is paused: day off."
    assert p.goal_engine.store.list() == [] and tries == []


@pytest.mark.asyncio
async def test_a_goal_made_in_chat_for_a_custom_agent_ends_itself_as_satisfied(tmp_path, monkeypatch):
    """The phase's DONE WHEN: chat makes it, the custom agent works it, Jarvis
    decides it is done — the check from "Done when" passes and the second
    model fails to prove it is not done."""
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    p.agents_registry.register("remy", "You chase quotes.", ["read_file"], provider="anthropic", model=MODEL)
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p, "Every supplier replied: all quotes in."))
    judged: list = []

    async def complete(**kw):
        assert kw.get("system") == _JUDGE_SYSTEM, "only the checker may call a model here"
        judged.append(kw)
        return SimpleNamespace(
            response=SimpleNamespace(text="VERDICT: SATISFIED — the record holds it",
                                     usage={"input_tokens": 900, "output_tokens": 60}),
            provider="anthropic", model=MODEL,
        )

    monkeypatch.setattr(p.router, "complete", complete)
    call = {"text": ASK, "agent": "remy", "done_when": 'it says "all quotes in"', "budget": 4}
    # Review (G10): its card names the checker's cost, counted in the budget,
    # every time (no Always), and an unattended run is refused, not asked.
    check = await p.registry.get("goal_start").spend_check(dict(call), _ctx(p, ws))
    assert check is not None and check.ask is True and check.attended_only is True, check
    # Leap 06-c review: a goal that waits to be kept starts no try on the yes.
    assert check.words == (
        "This goal's budget is $4.00, checked before each try, so the try that reaches it may go past it. "
        "Its first try waits for you to rehearse it or keep it, "
        "and the check after each try is one small model call, counted in that budget."
    ), check.words
    # The short form the ledger row and the bell carry makes the same promise.
    assert check.cost_note == "budget $4.00, checked before each try", check.cost_note
    # Started for real now (as ``_invoke`` below runs it): the try starts on
    # the yes, and the card says the yes keeps it without rehearsing.
    now = await p.registry.get("goal_start").spend_check({**call, "rehearse_first": False}, _ctx(p, ws))
    assert now.words == (
        "This goal's budget is $4.00, checked before each try, so the try that reaches it may go past it. "
        "Its first try starts as soon as you say yes, "
        "and the check after each try is one small model call, counted in that budget. "
        "Keep it without rehearsing: it runs for real from the start, with no rehearsal first."
    ), now.words
    assert now.cost_note == "budget $4.00, checked before each try; kept without rehearsing", now.cost_note
    res = await _invoke(p, ws, call)
    assert res.ok, res.error
    assert res.data["verifier"] == "adversarial"
    assert "a second model tries to prove it is not done" in res.output
    await asyncio.wait_for(tries[0], 30)
    goal = p.goal_engine.store.get(res.data["goal_id"])
    assert goal.state == "satisfied"
    (row,) = _goal_sessions(p, goal.id)
    assert row.agent_name == "custom:remy" and (row.provider, row.model) == ("anthropic", MODEL)
    assert len(judged) == 1 and goal.decoded_spent()["checker_calls"] == 1
    sat = [e for e in p.event_bus.history if e.type == "goal.satisfied" and e.payload.get("goal_id") == goal.id]
    assert len(sat) == 1


@pytest.mark.asyncio
async def test_undo_removes_the_goal_and_stops_its_try_in_flight(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    p.router.stream = _calls_stream([("goal_start", {"text": ASK, "rehearse_first": False})])
    tries = _first_tries(p, monkeypatch)
    started = asyncio.Event()

    async def held_run(session_id, **kw):
        started.set()
        await asyncio.sleep(3600)  # a try still working when Undo is pressed

    monkeypatch.setattr(p.orchestrator, "run_session", held_run)
    asked: list[dict] = []
    frames = await _drive_stream(app, _body(ASK), await _approve_noting(app, asked))
    # Review (G10): a request that names no budget still says the one it
    # gets, on the card, before the yes.
    assert [a["tool"] for a in asked] == ["goal_start"]
    assert asked[0].get("cost_note", "").startswith("This goal's budget is $2.00, checked before each try,"), asked[0]
    card = _card(frames, "Goal created")
    await asyncio.wait_for(started.wait(), 30)
    (goal_id,) = [g.id for g in p.goal_engine.store.list()]
    (row,) = _goal_sessions(p, goal_id)

    await _undo_card(app, card)

    assert p.goal_engine.store.list() == []
    # The try was stopped, not left spending for a goal that is gone.
    result = await asyncio.wait_for(tries[0], 30)
    assert result["status"] == "cancelled", result
    with session_scope(p.engine) as db:
        assert db.get(Session, row.id).status is SessionStatus.CANCELLED


def _plain_chat(p, tid="thread-l08a-plain"):
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=tid, title="Plain", messages_json="[]", setup_json="{}"))
        db.commit()
    return tid


def _reports(p, tid):
    import json

    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(p.engine) as db:
        msgs = json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")
    return [m for m in msgs if isinstance(m, dict) and m.get("reportFrom")]


@pytest.mark.asyncio
async def test_a_local_only_goal_reports_no_words_or_name_into_a_chat_that_is_not(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    chat = _plain_chat(p)
    goal = await p.goal_engine.create_goal(
        name="Hartley PROBE-NAME", contract_text="Chase the Hartley invoice.", budget={"max_dollars": 1},
        chat_thread_id=chat, local_only=True, origin="chat",
    )
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p, "Found PROBE-WORDS in the ledger."))
    p.goal_engine.store.add_spend(goal.id, dollars=0.5, iterations=0)
    await p.goal_engine.run_iteration(goal.id)
    # Review: the TRY's own report, read before the budget pause below folds
    # it away (a goal's reports fold to one line a day).
    (tried,) = _reports(p, chat)
    assert tried["reportFrom"]["name"] == "", tried["reportFrom"]
    assert tried["reportFrom"]["outcome"] != "Needs you", tried["reportFrom"]  # the try's, not the pause's
    assert "PROBE-WORDS" not in tried["content"] and "PROBE-NAME" not in tried["content"], tried["content"]
    p.goal_engine.store.add_spend(goal.id, dollars=0.5, iterations=0)
    await p.goal_engine.run_iteration(goal.id)  # at its budget: pauses, one notice
    reports = _reports(p, chat)
    assert reports, "the goal reports into its chat"
    for r in reports:
        assert "PROBE-WORDS" not in r["content"] and "PROBE-NAME" not in r["content"], r["content"]
        assert r["reportFrom"]["name"] == ""
    reached = [e for e in p.event_bus.history if e.type == "goal.budget_reached"]
    assert len(reached) == 1 and reached[0].payload["name"] == ""


@pytest.mark.asyncio
async def test_a_local_only_goal_whose_agent_leaves_the_network_is_refused_by_name(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.agents_registry.register("remy", "You chase quotes.", ["read_file"], provider="anthropic", model=MODEL)
    chat = _plain_chat(p)
    goal = await p.goal_engine.create_goal(
        name="quotes", contract_text="Chase quotes.", budget={"max_dollars": 1}, agent_name="remy", local_only=True,
        chat_thread_id=chat,
    )

    async def never(*a, **k):
        raise AssertionError("nothing may run: the model leaves this network")

    monkeypatch.setattr(p.orchestrator, "run_session", never)
    for _ in range(3):
        result = await p.goal_engine.run_iteration(goal.id)
        assert result["refused"] is True and "local only" in result["reason"].lower(), result
    after = p.goal_engine.store.get(goal.id)
    assert after.state == "active" and int(after.decoded_breaker().get("consecutive") or 0) == 0
    assert _goal_sessions(p, goal.id) == []  # refused before any session row
    # Said ONCE in its chat (once a day) as "Needs you" with the model named,
    # never again as a failed try (a try that never ran did not fail).
    (said,) = _reports(p, chat)
    assert said["reportFrom"]["outcome"] == "Needs you", said
    assert "local only" in said["content"].lower() and "Failed" not in said["content"], said["content"]
    # Review (D-08.3): one event too, not one per fire; and never its name.
    refused = [e for e in p.event_bus.history if e.type == "goal.iteration_refused" and e.payload.get("goal_id") == goal.id]
    assert len(refused) == 1 and refused[0].payload["name"] == "", [e.payload for e in refused]


@pytest.mark.asyncio
async def test_a_card_made_goal_in_a_local_only_chat_stays_local_only(tmp_path, monkeypatch):
    """Review: the chat's Make it a goal card (``POST /goals``) pressed in a
    Local only chat makes a Local only goal: its tries stay Local only after
    Stop reporting and after the chat itself stops being Local only. One
    whose model would leave this network is refused at the door, in words."""
    from iron_jarvis.agents.chat_delivery import set_report_target
    from iron_jarvis.scheduling.knobs import session_options

    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    chat = _plain_chat(p, "thread-l08a-local")
    assert egress.set_thread_local_only(p.engine, chat, True) is not None
    client = TestClient(app)
    body = {"name": "quotes", "contract_text": "Chase quotes.", "budget": {"max_dollars": 2},
            "done_when": "", "chat_thread_id": chat}
    r = client.post("/goals", json=body)
    assert r.status_code == 200, r.text
    goal_id = r.json()["goal"]["id"]
    assert r.json()["goal"]["local_only"] is True
    # Stop reporting, and the chat is no longer Local only: still Local only.
    assert set_report_target(p.engine, "goal", goal_id, "").get("ok")
    egress.set_thread_local_only(p.engine, chat, False)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    assert (await p.goal_engine.run_iteration(goal_id))["ok"] is True
    (row,) = _goal_sessions(p, goal_id)
    assert session_options(row).get("local_only") is True
    # A card in a plain chat is not stamped (only ever turned ON).
    plain = client.post("/goals", json={**body, "chat_thread_id": _plain_chat(p, "thread-l08a-plain2")})
    assert plain.status_code == 200 and plain.json()["goal"]["local_only"] is False
    # A model off this network: nothing is made, said in words.
    egress.set_thread_local_only(p.engine, chat, True)
    p.config.default_provider, p.config.default_model = "anthropic", MODEL
    before = len(p.goal_engine.store.list())
    refused = client.post("/goals", json=body)
    assert refused.status_code == 400
    assert refused.json()["detail"].startswith("This work is Local only, so a goal it sets up may run only on a model")
    assert len(p.goal_engine.store.list()) == before


@pytest.mark.asyncio
async def test_with_emergency_stop_on_it_never_says_its_first_try_started(tmp_path, monkeypatch):
    """Review: Emergency stop refuses every try, so the answer says the first
    try did not start (and why), and no try is launched."""
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    ws = tmp_path / "work"
    ws.mkdir()
    p.config.default_provider, p.config.default_model = "mock", ""
    tries = _first_tries(p, monkeypatch)
    p.config.autonomy_kill_switch = True
    res = await _invoke(p, ws, {"text": ASK})
    assert res.ok, res.error
    assert "Its first try did not start" in res.output and "starts now" not in res.output, res.output
    assert "asked to start" not in res.output
    assert tries == []
    p.config.autonomy_kill_switch = False
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    res2 = await _invoke(p, ws, {"text": "keep at the migration until the tests pass"})
    assert "Its first try was asked to start now" in res2.output, res2.output
    assert len(tries) == 1
    await asyncio.wait_for(tries[0], 30)


@pytest.mark.asyncio
async def test_the_budget_words_the_model_reads_say_what_the_card_says(tmp_path):
    """Review 5 (note 2): every text the model reads about a goal's budget
    says what goal_start's card says, "checked before each try", never a cap
    ("the dollars it may use in all"): goal_start's and goal_update's
    descriptions and both refusals of a budget that is not above 0."""
    from iron_jarvis.goals.tools import GoalStartTool
    from iron_jarvis.settings.records_history import _add_contract_budget

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    for words in (
        GoalStartTool.description,
        GoalStartTool.input_schema["properties"]["budget"]["description"],
        records.GoalUpdateTool.description,
    ):
        assert "checked before each try" in words and "in all" not in words, words
    said = "budget is the goal's budget in dollars, checked before each try, as a number above 0."
    res = await GoalStartTool(p).execute({"text": ASK, "budget": -1}, _ctx(p, str(tmp_path)))
    assert res.ok is False and res.error == said
    res = await _add_contract_budget(None, None, "goal_l08a", {}, 0)
    assert res.ok is False and res.error == said
