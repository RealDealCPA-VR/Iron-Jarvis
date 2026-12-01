"""H-1 (north star 2, local stays local): WHAT LOCAL ONLY WORK CREATES STAYS
LOCAL ONLY.

The 05-b review found it (the OPEN entry in docs/rules/automations.md): a
Local only rule's run is linked to a chat that is NOT Local only, and a
schedule it makes ("remind me tomorrow") was stamped with that chat only, so
its fire ran the Local only task's words on the default model and reported
them into that chat. A record made inside Local only work now carries Local
only itself, at every door a run can use to make something that later runs a
model by itself, and only ever ON:

* schedules (``schedule_create``, ``schedule_update``'s new payload,
  ``workflow_schedule``): 19-b's ``payload.local_only``, which every fire
  reads (a task, a workflow) and which keeps the run's words off the phone
  and out of a chat that is not Local only;
* rules (``reflex_create``, ``reflex_update``'s task words):
  ``ReflexRule.local_only``;
* saved workflows (``workflow_create``, ``workflow_update``'s steps):
  ``WorkflowRecord.local_only``, kept on each run's record, so every start
  (a schedule, a rule, the Run button, a resume) is Local only;
* standing goals (``goal_add``, ``goal_update``'s words):
  ``GoalRecord.local_only``: the deliberation that reads it, and the work on
  it, are Local only;
* night tasks (``night_task_add``): ``NightTaskRecord.local_only``, so its
  coding session's own setup is Local only.

Proven through the layer that would refuse: each create tool called through
the REAL registry inside a Local only scope (what the runtime sets around a
Local only run), then the record's run through its real door (a schedule's
fire through ``platform._dispatch_scheduled``; a rule through the router; a
goal through the engine), asserting the run's options say Local only and that
the real ``Orchestrator.create_session`` refuses a cloud model by name.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.agents import chat_delivery as cd
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers import egress
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

PLAIN = "thread-h1-plain"
TASK = "Chase the Hartley invoice PROBE-H1-WORDS and remind me tomorrow"


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    with session_scope(p.engine) as db:
        # The chat a Local only rule's run is linked to: an ordinary one.
        db.add(ChatThreadRecord(id=PLAIN, title="Chat", messages_json="[]", setup_json="{}"))
        db.commit()
    p.config.default_provider, p.config.default_model = "mock", ""
    ws = tmp_path / "work"
    ws.mkdir()
    yield SimpleNamespace(app=app, p=p, ws=ws, router=app.state.reflex_router, tmp=tmp_path)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _ctx(desk, thread_id: str = PLAIN) -> ToolContext:
    p = desk.p
    return ToolContext(
        workspace=desk.ws, session_id="session_h1", agent_run_id="run_h1", config=p.config,
        event_bus=p.event_bus, engine=p.engine, turn_id="turn-h1", thread_id=thread_id,
    )


def call(desk, tool: str, args: dict, *, local_only: bool):
    """``tool`` through the REAL registry, inside a Local only scope when
    ``local_only`` (exactly what the runtime sets around a Local only run's
    body), from a run linked to the ordinary chat."""

    async def go():
        if local_only:
            with egress.local_only_scope(True):
                return await desk.p.registry.invoke(tool, args, _ctx(desk), desk.p.permissions, session_allow=[tool])
        return await desk.p.registry.invoke(tool, args, _ctx(desk), desk.p.permissions, session_allow=[tool])

    return asyncio.run(go())


def spy_sessions(desk, monkeypatch) -> list[dict]:
    """Every ``create_session`` call's options, with what the REAL one raised
    (the layer that refuses is not stubbed: it runs, and is watched)."""
    seen: list[dict] = []
    orch = desk.p.orchestrator
    real = orch.create_session

    async def spy(*a, **kw):
        seen.append({"options": dict(kw.get("options") or {}), "provider": kw.get("provider")})
        try:
            return await real(*a, **kw)
        except Exception as exc:
            seen[-1]["raised"] = exc
            raise

    monkeypatch.setattr(orch, "create_session", spy)
    return seen


def _schedule_payload(desk, name: str) -> dict:
    return json.loads(desk.p.scheduler.get(name).payload_json or "{}")


def _sessions(desk, origin_prefix: str) -> list[Session]:
    with session_scope(desk.p.engine) as db:
        rows = list(db.exec(select(Session).order_by(Session.created_at)))
        for r in rows:
            db.expunge(r)
    return [r for r in rows if str(r.origin or "").startswith(origin_prefix)]


def _chat_lines(desk, tid: str = PLAIN) -> list[dict]:
    with session_scope(desk.p.engine) as db:
        return json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")


# --------------------------------------------------------------------------- #
# schedules
# --------------------------------------------------------------------------- #


def test_a_schedule_a_local_only_run_makes_runs_local_only_and_a_cloud_model_is_refused_by_name(desk, monkeypatch):
    """THE 05-b CASE. Made while the model it would use stays home (the door
    refuses one that does not, below); the default model then moves to the
    cloud, and the fire refuses it by name. MUTATION (red): drop
    ``stamp_local_only`` in ``ScheduleCreateTool.execute`` -> no
    ``local_only`` on the payload, the fire's options say nothing, and the
    cloud model is asked."""
    res = call(desk, "schedule_create", {
        "name": "hartley-reminder", "run_at": "2099-01-01T09:00:00", "task": TASK,
    }, local_only=True)
    assert res.ok, res.error
    payload = _schedule_payload(desk, "hartley-reminder")
    assert payload["local_only"] is True and payload["task"] == TASK
    assert desk.p.scheduler.get("hartley-reminder").chat_thread_id == PLAIN, "it still reports where it was made"
    desk.p.config.default_provider, desk.p.config.default_model = "anthropic", "claude-sonnet-4-6"
    seen = spy_sessions(desk, monkeypatch)
    sent: list[str] = []
    monkeypatch.setattr(desk.p.notifier, "notify", lambda message, channels=None, **kw: sent.append(message) or {})
    asyncio.run(desk.p.scheduler.run_now("hartley-reminder"))
    (fire,) = seen
    assert fire["options"]["local_only"] is True
    assert fire["options"][cd.REPORT_OPTION][cd.REPORT_WORDS_HOME] is True
    raised = fire.get("raised")
    assert isinstance(raised, egress.LocalOnlyRefused) and raised.provider == "anthropic", raised
    assert "nothing was sent to" in str(raised) and egress.friendly_name("anthropic") in str(raised)
    row = desk.p.scheduler.get("hartley-reminder")
    assert row.last_status == "error" and not row.last_session_id, (row.last_status, row.last_detail)
    assert _sessions(desk, "schedule:hartley-reminder") == [], "no run was made"
    # No run existed, so the phone line may say Iron Jarvis's own reason (the
    # model it refused by name), never the task's words.
    (line,) = [m for m in sent if "hartley-reminder" in m]
    assert "nothing was sent to" in line and "PROBE" not in line, line
    # A "when another task fails" rule hears this end as Local only work's
    # (its own words, ``does``, are that work's), though no run existed.
    # MUTATION (red): drop ``_schedule_kept_home`` in ``ending_of_schedule``.
    from iron_jarvis.triggers import starts

    ended = starts.ending_of_schedule(row, "error", row.last_detail or "", engine=desk.p.engine)
    assert ended["local_only"] == "1", ended


def test_a_schedule_made_outside_local_only_work_is_not_marked(desk, monkeypatch):
    res = call(desk, "schedule_create", {
        "name": "plain-reminder", "run_at": "2099-01-01T09:00:00", "task": "Water the plants",
    }, local_only=False)
    assert res.ok, res.error
    assert "local_only" not in _schedule_payload(desk, "plain-reminder")
    seen = spy_sessions(desk, monkeypatch)
    asyncio.run(desk.p.scheduler.run_now("plain-reminder"))
    assert seen and "local_only" not in seen[0]["options"]


def _never_runs(model: str, nothing: str, fix: str) -> str:
    from iron_jarvis.scheduling import checks

    return checks.LOCAL_ONLY_SCHEDULE.format(model=model, nothing=nothing) + fix


def test_a_schedule_local_only_work_sets_up_that_could_never_run_is_never_made(desk):
    """H-1 review (19-b's rule, "a schedule that could never run is never
    made"): stamped BEFORE the add-time check, so inside Local only work a
    schedule whose runs would leave this network is refused at the door, in
    words; one that names a model that stays home is made; outside Local
    only work nothing changes. MUTATION (red): stamp after the check (or
    drop ``local_only_problem``) in ``schedule_create``, ``schedule_update``
    or ``workflow_schedule`` -> it is made, and every fire is refused."""
    from iron_jarvis.scheduling import checks

    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"
    cloud = f"{egress.friendly_name('openai')} (gpt-5)"
    res = call(desk, "schedule_create", {"name": "away", "run_at": "2099-01-01T09:00:00", "task": TASK},
               local_only=True)
    assert not res.ok and res.error == _never_runs(cloud, "Nothing was made.", checks.LOCAL_ONLY_SCHEDULE_FIX_TASK)
    assert desk.p.scheduler.get("away") is None
    home = call(desk, "schedule_create", {"name": "home", "run_at": "2099-01-01T09:00:00", "task": TASK,
                                          "payload": {"provider": "mock"}}, local_only=True)
    assert home.ok, home.error
    assert _schedule_payload(desk, "home")["local_only"] is True
    plain = call(desk, "schedule_create", {"name": "plain", "run_at": "2099-01-01T09:00:00", "task": TASK},
                 local_only=False)
    assert plain.ok and "local_only" not in _schedule_payload(desk, "plain")
    # schedule_update: new words written inside Local only work, the same.
    upd = call(desk, "schedule_update", {"name": "plain", "payload": {"task": "Water the plants"}}, local_only=True)
    assert not upd.ok
    assert upd.error == _never_runs(cloud, "Nothing was changed.", checks.LOCAL_ONLY_SCHEDULE_FIX_TASK)
    assert _schedule_payload(desk, "plain") == {"task": TASK}
    # workflow_schedule: its agent steps run on the default model.
    _save_workflow(desk, "books")
    wf = call(desk, "workflow_schedule", {"workflow": "books", "cron": "0 9 * * 1"}, local_only=True)
    assert not wf.ok
    assert wf.error == _never_runs(cloud, "Nothing was made.", checks.LOCAL_ONLY_SCHEDULE_FIX_WORKFLOW)
    assert desk.p.scheduler.get("books") is None
    assert call(desk, "workflow_schedule", {"workflow": "books", "cron": "0 9 * * 1"}, local_only=False).ok


def test_a_local_only_schedule_can_always_be_paused_from_the_schedules_page(desk):
    """H-1 review: the default model moved to the cloud after a Local only
    run made the schedule; the page's pause and a new time land nothing new,
    so they are never refused (they were 409, "Nothing was made"); an edit
    of its words is still judged (19-b). Through the REAL route. MUTATION
    (red): drop ``same`` in ``checks.check_payload``."""
    import httpx

    from iron_jarvis.scheduling import offers

    assert call(desk, "schedule_create", {"name": "kept", "run_at": "2099-01-01T09:00:00", "task": TASK},
                local_only=True).ok
    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"

    async def patch(body: dict) -> httpx.Response:
        transport = httpx.ASGITransport(app=desk.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.patch("/schedules/kept", json=body)

    paused = asyncio.run(patch({"enabled": False}))
    assert paused.status_code == 200, paused.text
    assert desk.p.scheduler.get("kept").enabled is False
    moved = asyncio.run(patch({"run_at": "2099-02-01T09:00:00"}))
    assert moved.status_code == 200, moved.text
    reworded = asyncio.run(patch({"payload_set": {"task": "Something else"}}))
    assert reworded.status_code == 409 and reworded.json()["detail"] == offers.LOCAL_ONLY_OFF_NETWORK
    assert _schedule_payload(desk, "kept") == {"task": TASK, "local_only": True}


def test_a_local_only_schedules_words_stay_off_the_phone_and_out_of_a_chat_that_is_not_local_only(desk, monkeypatch):
    """Its run's own report says the fixed words in the ordinary chat, and the
    phone / desktop line says how it ended with no words. MUTATION (red):
    drop the ``REPORT_WORDS_HOME`` mark in ``_dispatch_scheduled`` -> the run's
    words reach the chat; pass ``detail`` for ``kept_home`` -> they reach the
    phone."""
    sent: list[str] = []
    monkeypatch.setattr(desk.p.notifier, "notify", lambda message, channels=None, **kw: sent.append(message) or {})
    assert call(desk, "schedule_create", {"name": "kept", "run_at": "2099-01-01T09:00:00", "task": TASK},
                local_only=True).ok
    assert call(desk, "schedule_create", {"name": "told", "run_at": "2099-01-01T09:00:00", "task": TASK},
                local_only=False).ok
    asyncio.run(desk.p.scheduler.run_now("kept"))
    (run,) = _sessions(desk, "schedule:kept")
    assert session_options(run)["local_only"] is True
    with session_scope(desk.p.engine) as db:
        run = db.get(Session, run.id)
        db.expunge(run)
    out = cd.deliver_session_line(desk.p.engine, run)
    assert out.get("ok"), out
    line = [m for m in _chat_lines(desk) if (m.get("reportFrom") or {}).get("name") == "kept"][-1]
    assert cd.LOCAL_ONLY_RUN_WORDS in line["content"] and "PROBE-H1-WORDS" not in json.dumps(line), line
    kept_line = [m for m in sent if "“kept”" in m]
    assert kept_line and all("—" not in m and "PROBE" not in m for m in kept_line), kept_line
    # The control: the same schedule made outside Local only work is told.
    asyncio.run(desk.p.scheduler.run_now("told"))
    told_line = [m for m in sent if "“told”" in m]
    assert told_line and any("—" in m for m in told_line), told_line


def test_schedule_update_stamps_only_new_words_written_inside_local_only_work(desk):
    desk.p.scheduler.add_task("weekly", "0 9 * * 1", kind="task", payload={"task": "Water the plants"})
    assert call(desk, "schedule_update", {"name": "weekly", "enabled": False}, local_only=True).ok
    assert "local_only" not in _schedule_payload(desk, "weekly"), "a pause writes no words"
    assert call(desk, "schedule_update", {"name": "weekly", "payload": {"task": TASK}}, local_only=True).ok
    payload = _schedule_payload(desk, "weekly")
    assert payload == {"task": TASK, "local_only": True}
    # No edit takes it off (19-b), from outside Local only work either.
    assert call(desk, "schedule_update", {"name": "weekly", "payload": {"task": "Water the plants"}},
                local_only=False).ok
    assert _schedule_payload(desk, "weekly")["local_only"] is True


def _save_workflow(desk, name: str, task: str = "Sum the client ledger") -> None:
    from iron_jarvis.workflows.store import WorkflowStore

    WorkflowStore(desk.p.engine).save(name, [{"name": "Sum", "kind": "agent", "agent": "builder", "task": task}])


def test_workflow_schedule_made_inside_local_only_work_runs_its_workflow_local_only(desk, monkeypatch):
    """MUTATION (red): drop the Local only scope around the workflow fire in
    ``_dispatch_scheduled`` AND the run record's mark -> the step's run is
    not Local only."""
    from iron_jarvis.workflows.models import WorkflowRunRecord

    _save_workflow(desk, "books")  # saved on the page: not Local only itself
    res = call(desk, "workflow_schedule", {"workflow": "books", "schedule_name": "books-weekly",
                                           "cron": "0 9 * * 1"}, local_only=True)
    assert res.ok, res.error
    assert _schedule_payload(desk, "books-weekly") == {"workflow": "books", "local_only": True}
    asyncio.run(desk.p.scheduler.run_now("books-weekly"))
    steps = _sessions(desk, "workflow:")
    assert steps and all(session_options(s).get("local_only") is True for s in steps), steps
    with session_scope(desk.p.engine) as db:
        (run,) = list(db.exec(select(WorkflowRunRecord)))
    assert run.local_only is True


# --------------------------------------------------------------------------- #
# saved workflows
# --------------------------------------------------------------------------- #


def test_a_workflow_saved_inside_local_only_work_runs_local_only_whoever_starts_it(desk):
    """A page-made schedule (not Local only) runs a workflow a Local only run
    saved: its step is refused by name when the model leaves this network.
    MUTATION (red): drop ``local_only=`` in ``WorkflowCreateTool.execute`` or
    the scope in ``WorkflowEngine.run_record``."""
    from iron_jarvis.workflows.models import WorkflowRecord, WorkflowRunRecord

    steps = [{"name": "Chase", "kind": "agent", "agent": "builder", "task": TASK}]
    assert call(desk, "workflow_create", {"name": "chase", "steps": steps}, local_only=True).ok
    assert call(desk, "workflow_create", {"name": "plain", "steps": steps}, local_only=False).ok
    with session_scope(desk.p.engine) as db:
        marks = {r.name: r.local_only for r in db.exec(select(WorkflowRecord))}
    assert marks == {"chase": True, "plain": False}
    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"
    desk.p.scheduler.add_task("chase-daily", "0 9 * * *", kind="workflow", payload={"workflow": "chase"})
    asyncio.run(desk.p.scheduler.run_now("chase-daily"))
    with session_scope(desk.p.engine) as db:
        (run,) = list(db.exec(select(WorkflowRunRecord)))
    assert run.local_only is True and run.status == "failed", run.status
    said = json.loads(run.outputs_json)["Chase"]["summary"]
    assert "nothing was sent to" in said and egress.friendly_name("openai") in said, said
    assert _sessions(desk, "workflow:") == [], "no run left this network"
    # Its end is heard as Local only work's, though no step's run existed.
    # MUTATION (red): drop the run's own mark in ``starts._workflow_posture``.
    from iron_jarvis.triggers import starts

    ended = starts.ending_of_workflow(desk.p.engine, {"status": "failed", "workflow": "chase", "run_id": run.id})
    assert ended is not None and ended["local_only"] == "1", ended


def test_workflow_update_stamps_new_steps_only_and_no_save_takes_the_mark_off(desk):
    from iron_jarvis.workflows.store import WorkflowStore

    _save_workflow(desk, "books")
    store = WorkflowStore(desk.p.engine)
    assert call(desk, "workflow_update", {"name": "books", "description": "the books"}, local_only=True).ok
    assert store.get("books").local_only is False, "a description writes no step"
    steps = [{"name": "Sum", "kind": "agent", "agent": "builder", "task": TASK}]
    assert call(desk, "workflow_update", {"name": "books", "steps": steps}, local_only=True).ok
    assert store.get("books").local_only is True
    store.save("books", [{"name": "Sum", "kind": "agent", "agent": "builder", "task": "x"}], "page save")
    assert store.get("books").local_only is True and store.load_def("books").local_only is True


# --------------------------------------------------------------------------- #
# rules
# --------------------------------------------------------------------------- #


def _rule(desk, name: str, *, local_only: bool, action: str = "session", target: str = "") -> object:
    args = {"name": name, "source": "run_ended", "action": action, "task_template": TASK, "what": "any"}
    if target:
        args["target"] = target
    res = call(desk, "reflex_create", args, local_only=local_only)
    assert res.ok, res.error
    return desk.p.reflex.get(res.data["id"])


def test_a_rule_a_local_only_run_makes_starts_local_only_runs_and_a_cloud_model_is_refused_by_name(desk, monkeypatch):
    """MUTATION (red): drop ``local_only=`` in ``ReflexCreateTool.execute``, or
    ``rule_is_local_only`` in ``ReflexRouter._run_session``."""
    desk.router._launch = lambda coro, _sid: coro.close()
    rule = _rule(desk, "Tell me", local_only=True)
    plain = _rule(desk, "Tell me plainly", local_only=False)
    assert rule.local_only is True and plain.local_only is False and rule.chat_thread_id == PLAIN
    seen = spy_sessions(desk, monkeypatch)
    out = asyncio.run(desk.router.execute(rule, {"text": "x"}))
    assert out.get("ok"), out
    assert seen[-1]["options"]["local_only"] is True
    assert seen[-1]["options"][cd.REPORT_OPTION][cd.REPORT_WORDS_HOME] is True
    out = asyncio.run(desk.router.execute(plain, {"text": "x"}))
    assert out.get("ok") and "local_only" not in seen[-1]["options"]
    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"
    out = asyncio.run(desk.router.execute(rule, {"text": "x"}))
    assert not out.get("ok"), out
    raised = seen[-1].get("raised")
    assert isinstance(raised, egress.LocalOnlyRefused) and raised.provider == "openai", raised


def test_a_local_only_rule_hands_nothing_to_a_remote_agent(desk):
    rule = _rule(desk, "Hand it on", local_only=True, action="remote_agent", target="far-box")
    out = asyncio.run(desk.router.execute(rule, {"text": "x"}))
    assert not out.get("ok")
    assert out["error"] == "This rule was made in Local only work, so it was not handed to the remote agent “far-box”."


def test_reflex_update_stamps_new_task_words_only(desk):
    rule = _rule(desk, "Tell me later", local_only=False)
    assert call(desk, "reflex_update", {"rule": rule.id, "enabled": False}, local_only=True).ok
    assert desk.p.reflex.get(rule.id).local_only is False, "a switch writes no words"
    assert call(desk, "reflex_update", {"rule": rule.id, "task_template": TASK}, local_only=True).ok
    assert desk.p.reflex.get(rule.id).local_only is True
    assert call(desk, "reflex_update", {"rule": rule.id, "task_template": "Say hello"}, local_only=False).ok
    assert desk.p.reflex.get(rule.id).local_only is True, "never turned off"


# --------------------------------------------------------------------------- #
# standing goals
# --------------------------------------------------------------------------- #


def test_a_goal_a_local_only_run_records_is_deliberated_and_worked_on_local_only(desk, monkeypatch):
    """MUTATION (red): drop the stamp in ``GoalAddTool.execute``, or the scope
    in ``IntentEngine.deliberate`` (the decision is then made outside it),
    or the ``options`` in ``_execute`` (the approved work is asked of the
    cloud model)."""
    from iron_jarvis.motivation.models import GoalRecord

    res = call(desk, "goal_add", {"text": TASK}, local_only=True)
    assert res.ok, res.error
    goal = desk.p.intent.get_goal(res.data["id"])
    assert isinstance(goal, GoalRecord) and goal.local_only is True
    scopes: list[bool] = []

    def decide(context):
        scopes.append(egress.local_only_now())
        return {"goal_id": goal.id, "title": "Chase it", "rationale": "r", "agent_type": "builder",
                "task": TASK, "risk": "high"}

    desk.p.intent._deliberator = decide
    desk.p.config.autonomy_enabled = True
    out = asyncio.run(desk.p.intent.deliberate())
    assert out["ran"] and scopes == [True], (out, scopes)
    proposal = desk.p.intent.get_proposal(out["proposal_id"])
    assert proposal.local_only is True
    desk.p.intent.orchestrator = desk.p.orchestrator
    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"
    seen = spy_sessions(desk, monkeypatch)
    with pytest.raises(egress.LocalOnlyRefused) as refused:
        asyncio.run(desk.p.intent.approve(proposal.id))
    assert refused.value.provider == "openai"
    assert seen[-1]["options"]["local_only"] is True


def test_a_goal_recorded_outside_local_only_work_is_deliberated_as_before(desk):
    res = call(desk, "goal_add", {"text": "Keep the inbox under 20"}, local_only=False)
    assert res.ok and desk.p.intent.get_goal(res.data["id"]).local_only is False
    scopes: list[bool] = []
    desk.p.intent._deliberator = lambda context: scopes.append(egress.local_only_now()) or None
    desk.p.config.autonomy_enabled = True
    assert asyncio.run(desk.p.intent.deliberate())["ran"]
    assert scopes == [False]


def test_a_pulse_that_reads_a_local_only_goal_keeps_every_proposal_it_writes_local_only(desk, monkeypatch):
    """H-1 review: one goal of each kind. The pulse read the Local only
    goal's words, so the proposal it writes for the PLAIN goal is Local only
    too, and its work is Local only the same way whether it runs in the pulse
    (act_low) or on an Approve later (it was not, the review found). The
    plain goal itself stays as it was. MUTATION (red): drop
    ``_local_only_now()`` in ``_find_or_create_proposal``, or
    ``proposal.local_only`` in ``_execute``."""
    from iron_jarvis.motivation.models import ProposalRecord

    home = call(desk, "goal_add", {"text": TASK}, local_only=True)
    assert home.ok, home.error
    plain = desk.p.intent.add_goal("Keep the inbox under 20", autonomy_level="act_low", priority=5)
    assert plain.local_only is False
    picks = iter([("Tidy it", "high"), ("Tidy it again", "low")])

    def decide(context):
        title, risk = next(picks)
        return {"goal_id": plain.id, "title": title, "rationale": "r", "agent_type": "builder",
                "task": "Tidy the inbox", "risk": risk}

    desk.p.intent._deliberator = decide
    desk.p.config.autonomy_enabled = True
    desk.p.config.autonomy_level, desk.p.config.autonomy_dry_run = "act_low", False
    desk.p.intent.orchestrator = desk.p.orchestrator
    desk.p.config.default_provider, desk.p.config.default_model = "openai", "gpt-5"
    seen = spy_sessions(desk, monkeypatch)
    # A suggestion (high risk: never run unasked), approved later.
    out = asyncio.run(desk.p.intent.deliberate())
    assert out["ran"] and out["goal_id"] == plain.id and not out["executed"], out
    later = desk.p.intent.get_proposal(out["proposal_id"])
    assert later.local_only is True
    with pytest.raises(egress.LocalOnlyRefused) as refused:
        asyncio.run(desk.p.intent.approve(later.id))
    assert refused.value.provider == "openai" and seen[-1]["options"]["local_only"] is True
    # The same work run in the pulse (low risk, act_low) is Local only too.
    with pytest.raises(egress.LocalOnlyRefused):
        asyncio.run(desk.p.intent.deliberate())
    assert seen[-1]["options"]["local_only"] is True
    with session_scope(desk.p.engine) as db:
        made = {r.title: r.local_only for r in db.exec(select(ProposalRecord))}
    assert made == {"Tidy it": True, "Tidy it again": True}, made
    assert desk.p.intent.get_goal(plain.id).local_only is False, "the plain goal is left as it was"


def test_goal_update_stamps_new_words_only(desk):
    gid = desk.p.intent.add_goal("Keep the inbox under 20").id
    assert call(desk, "goal_update", {"goal": gid, "priority": 5}, local_only=True).ok
    assert desk.p.intent.get_goal(gid).local_only is False, "a priority writes no words"
    assert call(desk, "goal_update", {"goal": gid, "text": TASK}, local_only=True).ok
    assert desk.p.intent.get_goal(gid).local_only is True


# --------------------------------------------------------------------------- #
# night tasks
# --------------------------------------------------------------------------- #


def test_a_night_task_queued_inside_local_only_work_runs_its_session_local_only(desk):
    """The queue check judged its model at the time; the mark keeps the
    session Local only by night, whatever becomes of the default model.
    MUTATION (red): drop ``local_only=`` in ``NightTaskAddTool.execute``, or
    the key in ``routes/night.night_setup``."""
    from iron_jarvis.daemon.routes.night import night_setup
    from iron_jarvis.harness import night as N
    from iron_jarvis.harness import sessions as S
    from tests.test_build_git_v1375 import make_repo

    repo = make_repo(desk.tmp / "shop")
    res = call(desk, "night_task_add", {"words": "update the README", "folder": str(repo)}, local_only=True)
    assert res.ok, res.error
    plain = call(desk, "night_task_add", {"words": "fix lint", "folder": str(repo)}, local_only=False)
    assert plain.ok, plain.error
    tasks = {t["words"]: t for t in N.list_tasks(desk.p.engine)}
    assert tasks["update the README"]["local_only"] is True and tasks["fix lint"]["local_only"] is False
    setup = night_setup(tasks["update the README"])
    assert setup == {"local_only": True}
    assert night_setup(tasks["fix lint"]) == {}
    # The coding session made from that setup is Local only by its own row
    # (what every turn of it reads), with no flag on the request.
    row = S.create(desk.p.engine, str(repo), "night", setup)
    assert asyncio.run(egress.effective_local_only(desk.p.engine, None, row.id)) is True
