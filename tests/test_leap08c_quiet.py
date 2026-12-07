"""Leap 08-c (D-08.3): a goal stays QUIET unless something changed.

Through the real daemon (``create_app``): the real engine, its report writer
(``chat_delivery.report_to_chat``, counted as it is called) and the real
routes. The try's run is the only stand-in (``orchestrator.run_session``);
what the ledger says a try changed is read through the engine's own receipt
reader, set per try here (``GoalEngine._try_receipt``); time comes from the
waker's injected clock. Pinned:

* a goal's first try reports; a try that changed nothing by the ledger and
  whose check says what the last one said writes NO report, and the goal's
  card says so in one line; a try that changed something reports;
* a try a person started (Run now) always reports;
* at most three reports a day per goal ("It already told you 3 times
  today"), a new day tells again; its finish always reports;
* Tell me less (``POST /goals/{id}/tell``): only its finish; recorded with
  its Undo, which puts "when something changes" back;
* a goal that wakes three times in a row to nothing new doubles its gap
  between tries, and its card says so; a try that tells resets it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import chat_delivery
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-leap08c-quiet"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
NOTHING = {"found": True, "files_created": [], "files_changed": [], "revertable": 0, "unanswered_asks": 0}
A_FILE = {**NOTHING, "files_created": ["quotes.md"]}


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Quotes", messages_json="[]", setup_json="{}"))
        db.commit()
    clock = [T0]
    W.set_clock(lambda: clock[0])
    told: list[dict] = []
    real = chat_delivery.report_to_chat

    def counting(platform, thread_id, report, **kw):
        if report.get("kind") == "goal":
            told.append(dict(report))
        return real(platform, thread_id, report, **kw)

    monkeypatch.setattr(chat_delivery, "report_to_chat", counting)
    state = {"receipt": NOTHING, "summary": "Checked; nothing new."}

    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = state["summary"]
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    async def receipt(session_id):
        return {**state["receipt"], "session_id": session_id}

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    monkeypatch.setattr(p.goal_engine, "_try_receipt", receipt)
    yield app, p, clock, told, state
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


async def _goal(p, **kw):
    kw.setdefault("budget", {"max_dollars": 50})
    return await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.",
        chat_thread_id=CHAT, origin="chat", **kw,
    )


def _wake_view(app, goal_id):
    return TestClient(app).get(f"/goals/{goal_id}").json()["goal"]["wake"]


async def test_a_try_that_changed_nothing_says_nothing_and_one_that_did_reports(desk):
    app, p, clock, told, state = desk
    goal = await _goal(p)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 1, "its first try reports"

    clock[0] += timedelta(hours=1)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 1, "nothing changed and the check says the same: no report"
    view = _wake_view(app, goal.id)
    assert view["quiet_words"] == W.QUIET_WORDS

    clock[0] += timedelta(hours=1)
    state["receipt"] = A_FILE
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 2, "a try that made a file reports"
    assert _wake_view(app, goal.id)["quiet_words"] == ""

    # Run now: the person asked, so it reports even when nothing changed.
    state["receipt"] = NOTHING
    clock[0] += timedelta(hours=1)
    await p.goal_engine.run_iteration(goal.id, by_person=True)
    assert len(told) == 3


async def test_at_most_three_reports_a_day_and_its_finish_always(desk):
    app, p, clock, told, state = desk
    goal = await _goal(p, verifier={"kind": "checks", "checks": [{"summary_contains": ["all quotes in"]}]})
    state["receipt"] = A_FILE
    for _ in range(5):
        clock[0] += timedelta(minutes=20)
        await p.goal_engine.run_iteration(goal.id)
    assert len(told) == W.REPORTS_PER_DAY == 3
    assert _wake_view(app, goal.id)["quiet_words"] == W.CAPPED_WORDS
    # A new day tells again.
    clock[0] += timedelta(days=1)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 4
    # Its finish always reports, whatever the count.
    for _ in range(3):
        clock[0] += timedelta(minutes=20)
        await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 6
    state["summary"] = "Done: all quotes in."
    clock[0] += timedelta(minutes=20)
    res = await p.goal_engine.run_iteration(goal.id)
    assert res["satisfied"] is True
    assert len(told) == 7 and told[-1]["outcome"] == "Satisfied"


async def test_tell_me_less_keeps_only_its_finish_and_has_an_undo(desk):
    app, p, clock, told, state = desk
    goal = await _goal(p)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 1
    client = TestClient(app)
    r = client.post(f"/goals/{goal.id}/tell", json={"tell": "less"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["previous"] == "on_change" and body["action_id"]
    assert body["goal"]["wake"]["tell"] == "less"
    assert body["goal"]["wake"]["tell_words"] == "Tells you only when it finishes or needs you."
    state["receipt"] = A_FILE
    clock[0] += timedelta(hours=1)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 1, "Tell me less: a try that changed something says nothing"
    u = client.post(f"/undo/{body['action_id']}", json={})
    assert u.status_code == 200, u.text
    assert p.goal_engine.store.get(goal.id).tell == ""
    clock[0] += timedelta(hours=1)
    await p.goal_engine.run_iteration(goal.id)
    assert len(told) == 2, "Undo: it tells when something changes again"


async def _stopped(p, goal_id):
    await p.goal_engine.stop_goal(goal_id)


async def _paused(p, goal_id):
    p.goal_engine.store.transition(goal_id, "paused")


async def _done(p, goal_id):
    p.goal_engine.store.transition(goal_id, "satisfied")


@pytest.mark.parametrize("then, state", [(_stopped, "stopped"), (_paused, "paused"), (_done, "satisfied")])
async def test_the_undo_of_tell_me_less_puts_back_only_when_it_tells(desk, then, state):
    """Review: the Undo of Tell me less put back the goal's STATE from its
    snapshot, so Tell me less, then Stop, then Undo made a stopped goal
    active again (its schedule back on). It puts back only when it tells."""
    app, p, clock, told, _state = desk
    goal = await _goal(p, schedule="0 9 * * *", wake_on=[{"kind": "email"}])
    client = TestClient(app)
    r = client.post(f"/goals/{goal.id}/tell", json={"tell": "less"})
    assert r.status_code == 200, r.text
    await then(p, goal.id)
    u = client.post(f"/undo/{r.json()['action_id']}", json={})
    assert u.status_code == 200, u.text
    row = p.goal_engine.store.get(goal.id)
    assert row.state == state, "the Undo of Tell me less never moves the goal's state"
    assert row.tell == "" and row.decoded_wake()["on"] == [{"kind": "email"}]
    sched = p.scheduler.get(p.goal_engine.store.schedule_name(goal.id))
    assert sched is not None and sched.enabled is False, "its schedule stays off"


@pytest.mark.parametrize("moved", ["tell", "wake"])
async def test_the_cards_tell_me_less_is_never_undone_over_a_goal_moved_since(desk, moved):
    """Review: the card's change kept no record of what it LEFT, so its Undo
    wrote back over whatever moved what wakes the goal or when it tells
    since. It keeps one now (as a chat change does), so a goal moved since,
    by anything, is refused in the one sentence and nothing is written."""
    app, p, clock, told, _state = desk
    goal = await _goal(p, wake_on=[{"kind": "email"}])
    client = TestClient(app)
    r = client.post(f"/goals/{goal.id}/tell", json={"tell": "less"})
    assert r.status_code == 200, r.text
    store = p.goal_engine.store
    if moved == "tell":
        store.set_tell(goal.id, "on_change")  # moved with no record of its own
    else:
        store.set_wake(goal.id, [{"kind": "page_changed", "url": "https://example.org/prices"}])
    u = client.post(f"/undo/{r.json()['action_id']}", json={})
    assert u.status_code == 409 and "no longer as this change left it" in u.json()["detail"], u.text
    row = store.get(goal.id)
    if moved == "tell":
        assert row.tell == "on_change"
    else:
        assert row.tell == "less" and row.decoded_wake()["on"][0]["kind"] == "page_changed"


async def test_the_undo_of_a_wake_change_writes_back_only_what_it_touched(desk):
    """Review: Tell me less's Undo never writes what wakes the goal, and a
    wake change's Undo never when it tells (``wake_fields_touched``), even
    where nothing refused it first (a change recorded with no ``left``)."""
    from iron_jarvis.settings import records_history as H

    app, p, clock, told, _state = desk
    store = p.goal_engine.store
    goal = await _goal(p, wake_on=[{"kind": "email"}])
    snap = H.snap_goal_contract(p, goal.id)
    store.set_tell(goal.id, "less")
    store.set_wake(goal.id, [])
    said = H.restore_goal_contract(p, goal.id, {**snap, H.WAKE_CHANGE_MARK: ["tell"]})
    row = store.get(goal.id)
    assert row.tell == "" and row.decoded_wake()["on"] == [], "only when it tells was put back"
    assert said.endswith("tells you") and "what wakes" not in said, said
    store.set_tell(goal.id, "less")
    said = H.restore_goal_contract(p, goal.id, {**snap, H.WAKE_CHANGE_MARK: ["wake_json"]})
    row = store.get(goal.id)
    assert row.tell == "less" and row.decoded_wake()["on"] == [{"kind": "email"}], "only what wakes it"
    assert "what wakes the goal" in said and "tells you" not in said, said


async def test_a_goal_that_keeps_waking_to_nothing_new_widens_its_gap_and_says_so(desk):
    app, p, clock, told, state = desk
    goal = await _goal(p, wake_on=[{"kind": "email"}])

    async def woken():
        return await p.goal_engine.run_iteration(goal.id, wake=W.wake_signal("email", {"subject": "hi"}, {"kind": "email"}))

    await woken()
    assert len(told) == 1  # its first try
    for _ in range(W.QUIET_STREAK_WIDENS):
        clock[0] += timedelta(seconds=W.MIN_GAP_S + 1)
        res = await woken()
        assert res.get("held") is not True
    assert len(told) == 1
    record = p.goal_engine.store.get(goal.id)
    assert W.current_gap(record, record.decoded_wake_state()) == 2 * W.MIN_GAP_S
    view = _wake_view(app, goal.id)
    assert "now waits at least 30 minutes between tries" in view["widened_words"]
    # The old gap is not enough now: held.
    clock[0] += timedelta(seconds=W.MIN_GAP_S + 1)
    res = await woken()
    assert res.get("held") is True
    # A try that tells resets it.
    clock[0] += timedelta(seconds=2 * W.MIN_GAP_S + 1)
    state["receipt"] = A_FILE
    await woken()
    assert len(told) == 2
    record = p.goal_engine.store.get(goal.id)
    assert W.current_gap(record, record.decoded_wake_state()) == W.MIN_GAP_S
    assert _wake_view(app, goal.id)["widened_words"] == ""
