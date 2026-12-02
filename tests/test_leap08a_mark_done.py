"""Leap 08-a (review): "Only you can mark this done" names a step that really
exists, and chat can answer about everything this release adds to a goal.

Through the real daemon (``create_app``): the real ``POST /goals`` (the chat's
Make it a goal card), the real ``POST /goals/{id}/done`` and ``POST
/undo/{id}``, the real stream lane for chat's ``goal_update`` (its card
answered through ``/chat/approvals``) and the real ``goal_list`` tool. No
model is called. Pinned:

* a goal only its owner can finish has Mark done: it ends as done, its
  schedule stops, nothing rings the phone (the owner's own press), and its
  Undo puts it back as it was (running, or paused at its budget);
* a goal Jarvis checks is never marked done by hand (a 409, in words);
* chat's ``goal_update`` ``status: done`` runs the same door, with an Undo;
  a goal Jarvis checks is refused there in the same words;
* ``goal_list`` says who works on a goal, "Done when", what it has used,
  why it paused (Budget reached) and who decides it is done, and offers Add
  budget and Mark done; a Local only goal's words stay out of a chat that is
  not Local only.
"""

from __future__ import annotations

import contextlib

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.store import DONE_BY_ITS_CHECK, MARKED_DONE_WORDS
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_settings_chat_tools_v1321 import _body, _calls_stream, _undo_card
from tests.test_settings_records_v1321 import _approve_all, _card

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CARD = {"name": "quotes", "contract_text": "Chase every supplier quote.", "budget": {"max_dollars": 5},
        "schedule": "0 9 * * *", "done_when": 'it says "all quotes in"'}


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    # No real model chosen: the card's goal is one only its owner can finish.
    p.config.default_provider, p.config.default_model = "mock", ""
    yield app, p
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _made(client) -> dict:
    r = client.post("/goals", json=CARD)
    assert r.status_code == 200, r.text
    return r.json()["goal"]


def test_mark_done_ends_a_goal_only_you_can_finish_and_undo_puts_it_back(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    assert goal["verifier"]["kind"] == "manual" and goal["can_mark_done"] is True
    assert goal["checker_words"].startswith("Only you can mark this done. Press Mark done")
    name = f"goal:{goal['id']}"
    assert p.scheduler.get(name).enabled is True

    r = client.post(f"/goals/{goal['id']}/done")
    assert r.status_code == 200, r.text
    done = r.json()["goal"]
    assert done["state"] == "satisfied" and done["can_mark_done"] is False
    assert done["checker_words"] == MARKED_DONE_WORDS
    assert p.scheduler.get(name).enabled is False  # no more tries
    # The owner's own press: nothing is published to ring the phone.
    assert not [e for e in p.event_bus.history if e.type == "goal.satisfied"]
    # A second press: it is already done, said in words.
    again = client.post(f"/goals/{goal['id']}/done")
    assert again.status_code == 409 and "cannot be marked done" in again.json()["detail"]

    undo = client.post(f"/undo/{r.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    back = client.get(f"/goals/{goal['id']}").json()["goal"]
    assert back["state"] == "active" and back["can_mark_done"] is True
    assert p.scheduler.get(name).enabled is True


def test_a_goal_paused_at_its_budget_can_be_marked_done_and_undo_pauses_it_again(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    p.goal_engine.store.pause_for_budget(goal["id"])
    r = client.post(f"/goals/{goal['id']}/done")
    assert r.status_code == 200, r.text
    assert r.json()["goal"]["state"] == "satisfied" and r.json()["goal"]["paused_reason"] is None
    client.post(f"/undo/{r.json()['action_id']}")
    back = p.goal_engine.store.get(goal["id"])
    assert back.state == "paused" and back.paused_for_budget()


def test_a_goal_jarvis_checks_is_never_marked_done_by_hand(desk):
    app, p = desk
    client = TestClient(app)
    r = client.post("/goals", json={**CARD, "done_when": None,
                                    "verifier": {"kind": "checks", "checks": [{"files": ["quotes.xlsx"]}]}})
    assert r.status_code == 200, r.text
    goal = r.json()["goal"]
    assert goal["can_mark_done"] is False
    refused = client.post(f"/goals/{goal['id']}/done")
    assert refused.status_code == 409
    assert refused.json()["detail"] == DONE_BY_ITS_CHECK
    assert p.goal_engine.store.get(goal["id"]).state == "active"


@pytest.mark.asyncio
async def test_chat_marks_done_a_goal_only_you_can_finish_with_an_undo(desk):
    app, p = desk
    goal = _made(TestClient(app))
    p.router.stream = _calls_stream([("goal_update", {"goal": goal["id"], "status": "done"})])
    seen: list[str] = []
    frames = await _drive_stream(app, _body("the quotes goal is done"), await _approve_all(app, seen))
    assert seen == ["goal_update"], "it asks first, on a card"
    assert p.goal_engine.store.get(goal["id"]).state == "satisfied"
    card = _card(frames, "Goal changed")
    assert card["old"].startswith("running") and card["new"].startswith("done")
    await _undo_card(app, card)
    assert p.goal_engine.store.get(goal["id"]).state == "active"


def _goal_list(p) -> str:
    import asyncio

    res = asyncio.run(p.registry.get("goal_list").execute({}, None))
    assert res.ok, res.error
    return res.output


def test_goal_list_says_what_this_release_adds_to_a_goal(desk):
    app, p = desk
    p.agents_registry.register("remy", "You chase quotes.", ["read_file"])
    import asyncio

    goal = asyncio.run(p.goal_engine.create_goal(
        name="quotes", contract_text="Chase every supplier quote.", budget={"max_dollars": 5},
        agent_name="remy", done_when='it says "all quotes in"',
    ))
    p.goal_engine.store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    p.goal_engine.store.add_checker_spend(goal.id, tokens=1100, dollars=0.03)
    p.goal_engine.store.pause_for_budget(goal.id)
    out = _goal_list(p)
    assert "add budget to one that paused at its budget" in out and "mark done one only you can finish" in out
    (line,) = [ln for ln in out.splitlines() if goal.id in ln]
    assert "[goal from chat, paused] quotes" in line
    assert "who works on it: remy" in line
    assert 'done when: it says "all quotes in"' in line
    assert "used $5.03 of $5.00" in line
    assert "paused: Budget reached: $5.03 of $5.00. Add more?" in line
    assert "Only you can mark this done" in line
    assert "the checker used $0.03 of the $5.03 in 1 check" in line


def test_goal_list_keeps_a_local_only_goals_words_home(desk):
    app, p = desk
    import asyncio

    from iron_jarvis.providers import egress

    goal = asyncio.run(p.goal_engine.create_goal(
        name="Hartley PROBE-NAME", contract_text="Chase the PROBE-WORDS invoice.", budget={"max_dollars": 5},
        done_when='it says "PROBE-DONE"', local_only=True,
    ))
    out = _goal_list(p)
    (line,) = [ln for ln in out.splitlines() if goal.id in ln]
    assert "A Local only goal" in line
    for probe in ("PROBE-NAME", "PROBE-WORDS", "PROBE-DONE"):
        assert probe not in out, out
    with egress.local_only_scope(True):
        inside = _goal_list(p)
    assert "PROBE-NAME" in inside and "PROBE-DONE" in inside


def test_goal_update_answers_never_name_a_local_only_goal_outside_local_only_work(desk):
    """Review (08-a round 3): goal_list calls a Local only goal "A Local only
    goal"; goal_update's answers (Add budget, pause, resume, Mark done) do not
    say its name back into the same kind of turn either. Inside Local only
    work (no one-message OK) its name is said as before."""
    app, p = desk
    import asyncio

    from iron_jarvis.providers import egress

    goal = asyncio.run(p.goal_engine.create_goal(
        name="Hartley PROBE-NAME", contract_text="Chase the PROBE-WORDS invoice.", budget={"max_dollars": 5},
        local_only=True,
    ))
    tool = p.registry.get("goal_update")
    said = f"A Local only goal ({goal.id})"
    def plain():
        return contextlib.nullcontext()

    def once():
        return egress.local_only_scope(True, allowed_once="anthropic")

    for scope, args in (
        (plain, {"goal": goal.id, "budget": 9}),
        (once, {"goal": goal.id, "status": "paused"}),
        (plain, {"goal": goal.id, "status": "active"}),
        (once, {"goal": goal.id, "status": "done"}),
    ):
        with scope():
            res = asyncio.run(tool.execute(dict(args), None))
        assert res.ok, (args, res.error)
        assert "PROBE-NAME" not in res.output and said in res.output, (args, res.output)
    with egress.local_only_scope(True):
        res = asyncio.run(tool.execute({"goal": goal.id, "status": "active"}, None))
    assert res.ok, res.error
    assert "Hartley PROBE-NAME" in res.output, res.output


def test_goal_list_keeps_a_local_only_goals_checks_home(desk):
    """Review: a goal Jarvis checks carries checks derived from its "Done
    when" (a client's file name, a quoted phrase) in its checker sentence;
    listed in a turn that is not Local only, it says only THAT Jarvis checks
    it, never what."""
    app, p = desk
    import asyncio

    from iron_jarvis.goals import checker as C
    from iron_jarvis.providers import egress

    done_when = 'HARTLEY-FILE.xlsx is made and it says "PROBE-SECRET-PHRASE"'
    goal = asyncio.run(p.goal_engine.create_goal(
        name="Hartley PROBE-NAME", contract_text="Chase the PROBE-WORDS invoice.", budget={"max_dollars": 5},
        done_when=done_when, local_only=True,
        verifier={"kind": "adversarial", "checks": C.derive_checks(done_when)},
    ))
    out = _goal_list(p)
    (line,) = [ln for ln in out.splitlines() if goal.id in ln]
    for probe in ("PROBE-NAME", "PROBE-WORDS", "PROBE-SECRET-PHRASE", "HARTLEY-FILE"):
        assert probe not in out, out
    # It still says who decides it is done, without the checks.
    assert "Jarvis checks it after each try, then a second model tries to prove it is not done" in line, line
    # Review (08-a round 3): a Local only chat's message sent with the
    # one-message OK goes to a model off this network; H-1's lister rule
    # (egress.may_recall_local_only_chats) keeps the words home there too.
    with egress.local_only_scope(True, allowed_once="anthropic"):
        once = _goal_list(p)
    (line,) = [ln for ln in once.splitlines() if goal.id in ln]
    assert "A Local only goal" in line, line
    for probe in ("PROBE-NAME", "PROBE-WORDS", "PROBE-SECRET-PHRASE", "HARTLEY-FILE"):
        assert probe not in once, once
    with egress.local_only_scope(True):
        inside = _goal_list(p)
    assert "HARTLEY-FILE.xlsx" in inside and "PROBE-SECRET-PHRASE" in inside, inside
