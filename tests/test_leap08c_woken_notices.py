"""Leap 08-c (review 3, D-08.3, G6): a try a goal's OWN WAKE started is told
by the goal, and by nothing else.

Before this, the quiet rule and Tell me less held back only the goal's
report in its chat: every woken try still ended with a ``session.completed``
(origin ``goal:<id>``, a default alert) that the notifier sent to the phone
and to This PC ("Your goal's run finished — …"), with no cap and whether or
not anything changed, and a try that fell short rang the bell and the tray.
A goal that wakes on email could send ~96 lines a day.

Through the real daemon (``create_app``), the REAL ``orchestrator.
run_session`` (only the model loop, ``runtime.run``, is a stand-in), the
app's own phone stand-in (``MockChannel``) and This PC (``DesktopChannel``,
its sink counted). Pinned:

* woken tries with nothing new send NO phone line and NO This PC line, with
  ``tell`` on its default and with Tell me less; the goal's own report is
  the one notice (its first try, in the chat);
* a woken try that FAILED rings nothing either (the bell's and the tray's
  rule read the same ``woken`` mark); the goal's report says it in the chat;
* a goal with no chat (Stop reporting) says nothing of a woken try, even
  one that changed something; its card counts it;
* the control: a try a person started (Run now) still sends its line;
* a helper run a woken try hands work to (``delegate`` / ``spawn_agent``)
  carries the mark, and a person's follow-up (Continue) never does.

The one-notice fixture (``dashboard/__tests__/fixtures/one-notice-
v13600.json``, cases ``goal-woken-*``) holds the bell, the tray (main.js)
and the daemon to the same rule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from iron_jarvis.agents import chat_delivery
from iron_jarvis.agents.orchestrator import _completion_payload
from iron_jarvis.agents.types import AgentType
from iron_jarvis.comm.channels import DesktopChannel, MockChannel
from iron_jarvis.comm.notifier import bell_attention, bell_pings, tray_says
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import AgentState, ChatThreadRecord, Session, SessionStatus, ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-leap08c-notices"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
NOTHING = {"found": True, "files_created": [], "files_changed": [], "revertable": 0, "unanswered_asks": 0}


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Quotes", messages_json="[]", setup_json="{}"))
        db.commit()
    this_pc: list[str] = []
    monkeypatch.setattr(DesktopChannel, "sink", lambda title, message: this_pc.append(message))
    phone = next(ch for ch in p.notifier._channels.values() if isinstance(ch, MockChannel))
    told: list[dict] = []
    real = chat_delivery.report_to_chat

    def counting(platform, thread_id, report, **kw):
        if report.get("kind") == "goal":
            told.append(dict(report))
        return real(platform, thread_id, report, **kw)

    monkeypatch.setattr(chat_delivery, "report_to_chat", counting)
    state = {"agent": AgentState.COMPLETED, "result": "Looked again; nothing new."}

    async def run(session, agent_def, *a, **kw):
        # One successful read on the ledger: a clean try that DID its work.
        with session_scope(p.engine) as db:
            db.add(ToolInvocation(session_id=session.id, agent_run_id="r", tool="read_file",
                                  ok=True, reversibility="read_only"))
            db.commit()
        return SimpleNamespace(state=state["agent"], provider=session.provider, model=session.model,
                               result=state["result"], input_tokens=0, output_tokens=0)

    monkeypatch.setattr(p.orchestrator.runtime, "run", run)

    async def receipt(session_id):
        return {**NOTHING, "session_id": session_id}

    monkeypatch.setattr(p.goal_engine, "_try_receipt", receipt)
    completed: list[dict] = []

    def on_event(ev) -> None:
        if ev.type == EventType.SESSION_COMPLETED:
            completed.append({"type": ev.type, "session_id": ev.session_id, "payload": dict(ev.payload or {})})

    p.event_bus.add_handler(on_event)
    clock = [T0]
    W.set_clock(lambda: clock[0])
    yield SimpleNamespace(app=app, p=p, phone=phone, this_pc=this_pc, told=told, state=state,
                          completed=completed, clock=clock)
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


async def _goal(p, tell: str = ""):
    return await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget={"max_dollars": 50},
        chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "webhook"}], tell=tell,
    )


def _wake():
    return W.wake_signal("webhook", {"slug": "orders"}, {"kind": "webhook"})


@pytest.mark.parametrize("tell", ["", "less"])
async def test_woken_tries_with_nothing_new_send_no_phone_line_and_no_this_pc_line(desk, tell):
    goal = await _goal(desk.p, tell)
    before = len(desk.phone.sent)
    ran = []
    for _ in range(4):
        desk.clock[0] += timedelta(minutes=16)
        out = await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
        if out.get("session_id"):
            ran.append(out["session_id"])
    assert len(ran) >= 3, ran
    tries = [c for c in desk.completed if c["session_id"] in ran]
    assert len(tries) == len(ran)
    for ev in tries:
        assert ev["payload"].get("woken") is True, ev
        assert bell_pings(ev) is False and bell_attention(ev) is False and tray_says(ev) is False, ev
    assert desk.phone.sent[before:] == [], "a woken try sends no phone line"
    assert desk.this_pc == [], "a woken try sends no This PC line"
    # The goal's own report is the one notice: its first try, in the chat
    # (Tell me less: none until it finishes).
    assert len(desk.told) == (0 if tell == "less" else 1), desk.told


async def test_a_woken_try_that_failed_rings_nothing_and_the_goal_says_it_in_its_chat(desk):
    goal = await _goal(desk.p)
    desk.clock[0] += timedelta(minutes=16)
    await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
    assert len(desk.told) == 1
    before = len(desk.phone.sent)
    desk.state["agent"], desk.state["result"] = AgentState.FAILED, "Stopped at the inbox it could not open."
    desk.clock[0] += timedelta(minutes=16)
    out = await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
    [ev] = [c for c in desk.completed if c["session_id"] == out["session_id"]]
    assert ev["payload"]["status"] == "failed" and ev["payload"].get("woken") is True, ev
    assert bell_pings(ev) is False and tray_says(ev) is False, ev
    assert desk.phone.sent[before:] == [] and desk.this_pc == []
    assert len(desk.told) == 2, "its check says something new: the goal reports it in the chat"


async def test_a_goal_with_no_chat_says_nothing_of_a_woken_try_and_its_card_counts_it(desk, monkeypatch):
    """Review 4: a goal that reports to no chat (Stop reporting sets its
    chat to "") says nothing of a try it woke for, even one that changed
    something: no chat report, no phone line, no This PC line. Its card on
    Autonomy counts the try. The Handbook says so."""

    async def changed(session_id):
        return {**NOTHING, "files_created": ["prices.csv"], "revertable": 1, "session_id": session_id}

    monkeypatch.setattr(desk.p.goal_engine, "_try_receipt", changed)
    goal = await desk.p.goal_engine.create_goal(
        name="prices", contract_text="Keep the price list in step with the supplier's page.",
        budget={"max_dollars": 50}, chat_thread_id="", origin="chat", wake_on=[{"kind": "webhook"}],
    )
    before = len(desk.phone.sent)
    ran = []
    for _ in range(3):
        desk.clock[0] += timedelta(minutes=16)
        out = await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
        if out.get("session_id"):
            ran.append(out["session_id"])
    assert len(ran) == 3, ran
    assert desk.told == [], "no chat: no report"
    assert desk.phone.sent[before:] == [] and desk.this_pc == [], "a woken try sends no line"
    row = desk.p.goal_engine.store.get(goal.id)
    assert W.state_words(row)["counts_words"] == "Woke 3 times, ran 3."


async def test_the_control_a_try_a_person_started_still_sends_its_line(desk):
    goal = await _goal(desk.p)
    before = len(desk.phone.sent)
    out = await desk.p.goal_engine.run_iteration(goal.id, by_person=True)
    [ev] = [c for c in desk.completed if c["session_id"] == out["session_id"]]
    assert "woken" not in ev["payload"], ev
    assert len(desk.phone.sent[before:]) == 1, desk.phone.sent[before:]
    assert desk.phone.sent[-1].startswith("Your goal's run finished"), desk.phone.sent[-1]


async def test_a_helper_of_a_woken_try_carries_the_mark_and_a_follow_up_never_does(desk, tmp_path, monkeypatch):
    from iron_jarvis.agents import runtime as runtime_mod
    from iron_jarvis.agents.agent_tools import SpawnAgentTool
    from iron_jarvis.agents.delegate_tool import DelegateTool
    from iron_jarvis.core.models import AgentRun

    async def fake_run(self, session, agent_def, parent_id=None):
        return AgentRun(session_id=session.id, parent_id=parent_id, agent_type=agent_def.type,
                        state=AgentState.COMPLETED, result="child done")

    monkeypatch.setattr(runtime_mod.AgentRuntime, "run", fake_run)
    p = desk.p
    orch = p.orchestrator
    woken = await orch.create_session("parent", AgentType.SUPERVISOR, options={W.WOKE_OPTION: "goal_abc"})
    plain = await orch.create_session("parent2", AgentType.SUPERVISOR)

    def ctx(sid):
        return ToolContext(workspace=tmp_path, session_id=sid, agent_run_id="r1",
                           config=p.config, event_bus=p.event_bus, engine=p.engine)

    def new_child(before):
        rows = [s for s in orch.list_sessions(limit=50) if s.id not in before]
        assert len(rows) == 1, rows
        with session_scope(p.engine) as db:
            row = db.get(Session, rows[0].id)
            db.expunge(row)
        return row

    helper = None
    for parent, mark in ((woken, "goal_abc"), (plain, "")):
        before = {s.id for s in orch.list_sessions(limit=50)}
        res = await DelegateTool(p).execute({"agent_type": "builder", "task": "do a thing"}, ctx(parent.id))
        assert res.ok, res.error
        child = new_child(before)
        assert W.woke_mark(session_options(child)) == mark
        assert (_completion_payload(child).get("woken") is True) is bool(mark)
        helper = helper or child

        before = {s.id for s in orch.list_sessions(limit=50)}
        spawn = p.registry.get("spawn_agent")
        assert isinstance(spawn, SpawnAgentTool)
        res = await spawn.execute({"agent": "builder", "task": "do a thing"}, ctx(parent.id))
        assert res.ok, res.error
        assert W.woke_mark(session_options(new_child(before))) == mark

    # A person's follow-up on a woken try is their own run: said as any is.
    with session_scope(p.engine) as db:
        row = db.get(Session, woken.id)
        row.status = SessionStatus.COMPLETED
        db.add(row)
        db.commit()
    follow = await orch.continue_session(woken.id, "and the next one")
    assert W.woke_mark(session_options(follow)) == ""
    assert "woken" not in _completion_payload(follow)
    # …and Run again on the woken try's helper.
    again = await orch.rerun_session(helper.id)
    assert W.woke_mark(session_options(again)) == ""
    assert "woken" not in _completion_payload(again)
