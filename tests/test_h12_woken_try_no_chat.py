"""H-12 (a fix of 08-c, v1.702.0): a goal that reports to NO chat says
nothing of a try it woke for, and its card counts the try.

08-c's own pin (``test_leap08c_woken_notices.py::test_a_goal_with_no_chat_
says_nothing_of_a_woken_try_and_its_card_counts_it``) built a goal with no
chat; it never pressed Stop reporting, and nothing tried a goal whose chat
was DELETED. Both through the real doors here:

* **Stop reporting** (``POST /reports/target`` with ``thread_id: ""``, the
  press on the goal's card and on each report) on a goal that HAS a chat:
  every woken try after it, even one that changed something, writes no
  report, sends no phone line and no This PC line; the card counts it.
* **The chat deleted** (``DELETE /chat/threads/{id}``, the chat list's own
  delete): the same. A woken try never writes toward the chat that is gone,
  so it rings no bell either (``report.chat_gone`` is the notice of a report
  that had nowhere to go: a try you start with Run now, or a schedule's,
  still finds that out and says it once).

Through the real daemon (``create_app``), the REAL ``orchestrator.
run_session`` (only the model loop, ``runtime.run``, is a stand-in), the
app's own phone stand-in (``MockChannel``) and This PC (``DesktopChannel``,
its sink counted): ``test_leap08c_woken_notices``'s own desk.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.events import EventType
from iron_jarvis.goals import wake as W
from tests.test_leap08c_woken_notices import CHAT, NOTHING, _wake, desk  # noqa: F401 — the shared desk

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHANGED = {**NOTHING, "files_created": ["prices.csv"], "revertable": 1}


def _goal_payload(app, goal_id: str) -> dict:
    return TestClient(app).get(f"/goals/{goal_id}").json()["goal"]


def _bell_rows(p, etype: str) -> list:
    return [e for e in p.event_bus.history if e.type == etype]


async def _three_woken_tries_that_changed_something(desk, monkeypatch, goal_id: str) -> list[str]:
    async def changed(session_id):
        return {**CHANGED, "session_id": session_id}

    monkeypatch.setattr(desk.p.goal_engine, "_try_receipt", changed)
    ran = []
    for _ in range(3):
        desk.clock[0] += timedelta(minutes=16)
        out = await desk.p.goal_engine.run_iteration(goal_id, wake=_wake())
        if out.get("session_id"):
            ran.append(out["session_id"])
    return ran


async def _goal_with_its_chat(p):
    return await p.goal_engine.create_goal(
        name="prices", contract_text="Keep the price list in step with the supplier's page.",
        budget={"max_dollars": 50}, chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "webhook"}],
    )


async def test_after_stop_reporting_a_woken_try_says_nothing_even_when_it_changed_something(desk, monkeypatch):
    goal = await _goal_with_its_chat(desk.p)
    # The press on the goal's card ("Stop reporting"): the real door.
    r = TestClient(desk.app).post("/reports/target", json={"kind": "goal", "id": goal.id, "thread_id": ""})
    assert r.status_code == 200 and r.json()["previous"] == CHAT, r.text
    before = len(desk.phone.sent)
    ran = await _three_woken_tries_that_changed_something(desk, monkeypatch, goal.id)
    assert len(ran) == 3, ran
    assert desk.told == [], "Stop reporting: no report"
    assert desk.phone.sent[before:] == [] and desk.this_pc == [], "a woken try sends no line"
    view = _goal_payload(desk.app, goal.id)
    assert view["reports_to"] is None
    assert view["wake"]["counts_words"] == "Woke 3 times, ran 3."
    assert view["wake"]["quiet_words"] == "", "no chat: nothing was held back from one"


async def test_a_goal_pointed_at_its_chat_again_tells_its_next_try_the_same_day(desk, monkeypatch):
    """H-12 (review): the tries it woke for while it had no chat told
    nobody, so they never use up the day's three: pointed at its chat again
    (the real door), its next try that changed something is told, and its
    card never says "It already told you 3 times today"."""
    goal = await _goal_with_its_chat(desk.p)
    client = TestClient(desk.app)
    assert client.post("/reports/target", json={"kind": "goal", "id": goal.id, "thread_id": ""}).status_code == 200
    ran = await _three_woken_tries_that_changed_something(desk, monkeypatch, goal.id)
    assert len(ran) == 3 and desk.told == [], (ran, desk.told)
    r = client.post("/reports/target", json={"kind": "goal", "id": goal.id, "thread_id": CHAT})
    assert r.status_code == 200, r.text
    desk.clock[0] += timedelta(minutes=16)
    out = await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
    assert out.get("session_id"), out
    assert [t["run_id"] for t in desk.told] == [out["session_id"]], desk.told
    assert _goal_payload(desk.app, goal.id)["wake"]["quiet_words"] == ""


async def test_after_its_chat_is_deleted_a_woken_try_says_nothing_rings_nothing_and_is_counted(desk, monkeypatch):
    goal = await _goal_with_its_chat(desk.p)
    # The chat list's own delete: the real door.
    r = TestClient(desk.app).delete(f"/chat/threads/{CHAT}")
    assert r.status_code == 200, r.text
    before = len(desk.phone.sent)
    ran = await _three_woken_tries_that_changed_something(desk, monkeypatch, goal.id)
    assert len(ran) == 3, ran
    assert desk.told == [], "the chat is gone: a woken try writes toward it no report"
    assert _bell_rows(desk.p, EventType.REPORT_CHAT_GONE) == [], "a woken try rings no bell"
    assert desk.phone.sent[before:] == [] and desk.this_pc == [], "a woken try sends no line"
    view = _goal_payload(desk.app, goal.id)
    assert view["reports_to"] is None
    assert view["wake"]["counts_words"] == "Woke 3 times, ran 3."
    # A woken try with nothing new still counts toward a slower pace there.
    row = desk.p.goal_engine.store.get(goal.id)
    assert row.decoded_wake_state().get("seen"), "its tries were still weighed"


async def test_a_woken_try_that_could_not_start_after_its_chat_is_deleted_says_once_that_the_chat_is_gone(desk, monkeypatch):
    """H-12 (review): a try that could not start is its refusal's own report
    (said once per reason), not a try it woke for and ran: toward a deleted
    chat it finds the chat gone, clears the link and rings the bell once."""
    from iron_jarvis.agents.resolve import UnattendedRefusal

    goal = await _goal_with_its_chat(desk.p)
    assert TestClient(desk.app).delete(f"/chat/threads/{CHAT}").status_code == 200

    def paused(_goal):
        raise UnattendedRefusal("Its agent is paused.")

    monkeypatch.setattr(desk.p.goal_engine, "_resolve_who", paused)
    for _ in range(2):
        desk.clock[0] += timedelta(minutes=16)
        out = await desk.p.goal_engine.run_iteration(goal.id, wake=_wake())
        assert out.get("refused") is True and not out.get("session_id"), out
    gone = _bell_rows(desk.p, EventType.REPORT_CHAT_GONE)
    assert len(gone) == 1 and gone[0].payload["kind"] == "goal", [e.payload for e in gone]
    assert desk.p.goal_engine.store.get(goal.id).chat_thread_id == ""


async def test_the_control_run_now_on_a_goal_whose_chat_is_gone_says_so_once_on_the_bell(desk):
    goal = await _goal_with_its_chat(desk.p)
    assert TestClient(desk.app).delete(f"/chat/threads/{CHAT}").status_code == 200
    out = await desk.p.goal_engine.run_iteration(goal.id, by_person=True)
    assert out.get("session_id"), out
    gone = _bell_rows(desk.p, EventType.REPORT_CHAT_GONE)
    assert len(gone) == 1 and gone[0].payload["kind"] == "goal", [e.payload for e in gone]
    assert desk.p.goal_engine.store.get(goal.id).chat_thread_id == "", "the link to the gone chat is cleared"
    assert W.state_words(desk.p.goal_engine.store.get(goal.id))["quiet_words"] == ""
