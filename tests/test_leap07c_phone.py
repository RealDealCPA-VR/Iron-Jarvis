"""Next leaps 07-c review: the Jarvis browser is given to work that runs with
nobody there on the PC, never from a paired phone (review 3: nor, once a
phone has been paired, from other work no person at this PC started: a
destination's message, another computer's or app's door, work on its own).

Every door that turns a schedule's, rule's or goal's use of the Jarvis
browser ON asks ``unattended.turn_on_refusal`` (the schedule's add-time
check asks ``away_refusal`` when the payload turns it on). From the
phone each is refused in the same words and nothing is written; turning it
OFF (a row's Turn off) still works there, and so does an edit of a schedule
that already used it (a new time). A task is recorded in the Jarvis browser
on the PC only (``phone/allowed.REFUSED`` "recorder").

The doors, each reached below through the phone's REAL door (or, for a chat
tool, inside the phone's mark as a chat turn typed there carries it):

* ``POST /reflex/rules`` (browser "jarvis")
* ``POST /reflex/rules/{id}/browser`` ("jarvis", the row's Undo)
* ``POST /goals/{id}/browser`` ("jarvis", the row's Undo)
* ``POST /schedules`` and ``PATCH /schedules/{name}`` (``scheduling/checks
  .check_payload``, which the schedule tools and Accept on an offer ask too)
* the chat tools ``reflex_create``, ``goal_start`` and ``schedule_create``
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.browser import unattended as U
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.scheduling.checks import ScheduleRefused, check_payload
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

INSTALL = "install-word-for-the-07c-phone-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
SAME = {"Origin": f"http://{PC}:8789"}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    platform.config.jarvis_browser_access = "interactive"
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    yield app, platform, door
    try:
        platform.jarvis_browser.backend.shutdown()
        platform.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


async def paired(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    c = httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
    assert r.status_code == 303, r.text
    return c


async def _send(c: httpx.AsyncClient, method: str, path: str, body: dict) -> httpx.Response:
    return await c.request(method, path, headers=SAME, json=body)


def _ctx(platform) -> ToolContext:
    return ToolContext(workspace=".", session_id="s-07c-phone", agent_run_id="r", config=platform.config,
                       event_bus=platform.event_bus, engine=platform.engine)


def _goal_id(platform) -> str:
    from iron_jarvis.goals.models import GoalContractRecord

    with session_scope(platform.engine) as db:
        (goal,) = list(db.exec(select(GoalContractRecord)))
        return goal.id


def test_a_rules_and_a_goals_undo_is_refused_from_the_phone_and_turn_off_works(setup):
    """MUTATION (red): make ``turn_on_refusal`` return only ``off_refusal``
    -> the phone's "jarvis" is written (200)."""
    _app, p, door = setup
    rule = p.reflex.add(name="Look", source="webhook", match="look", action="session",
                        task_template="Look at my inbox", browser="jarvis")
    res = asyncio.run(p.registry.get("goal_start").execute(
        {"text": "Keep my inbox at zero", "budget": 1, "browser": "jarvis", "rehearse_first": False}, _ctx(p)))
    assert res.ok, res.error
    gid = _goal_id(p)

    async def go():
        c = await paired(door)
        async with aclosing(c):
            for path, read in (
                (f"/api/reflex/rules/{rule.id}/browser", lambda: p.reflex.get(rule.id).browser),
                (f"/api/goals/{gid}/browser", lambda: p.goal_engine.store.get(gid).browser),
            ):
                off = await _send(c, "POST", path, {"browser": ""})
                assert off.status_code == 200, (path, off.text)
                assert read() == ""
                back = await _send(c, "POST", path, {"browser": "jarvis"})
                assert back.status_code == 403, (path, back.text)
                assert back.json()["detail"] == U.FROM_PHONE_REFUSAL
                assert read() == "", path

    asyncio.run(go())


def test_a_rule_made_from_the_phone_cannot_use_it(setup):
    _app, p, door = setup

    async def go():
        c = await paired(door)
        async with aclosing(c):
            made = await _send(c, "POST", "/api/reflex/rules", {
                "name": "Look", "source": "webhook", "match": "look", "action": "session",
                "task_template": "Look at my inbox", "browser": "jarvis",
            })
            assert made.status_code == 403, made.text
            assert made.json()["detail"] == U.FROM_PHONE_REFUSAL
            plain = await _send(c, "POST", "/api/reflex/rules", {
                "name": "Look", "source": "webhook", "match": "look", "action": "session",
                "task_template": "Look at my inbox",
            })
            assert plain.status_code == 200, plain.text

    asyncio.run(go())
    assert [r.browser for r in p.reflex.list()] == [""]


def test_a_schedule_is_given_it_on_the_pc_and_a_new_time_still_works_from_the_phone(setup):
    """MUTATION (red): drop the ``away_refusal`` look in
    ``check_payload`` -> the phone's schedule is made; make
    ``_browsed_with_nobody_there`` answer False -> the phone's new time on a
    schedule that already used it is refused."""
    _app, p, door = setup
    p.scheduler.add_task("pc-made", "0 7 * * *", kind="task",
                         payload={"task": "Look at my inbox", "browser": "jarvis"})

    async def go():
        c = await paired(door)
        async with aclosing(c):
            made = await _send(c, "POST", "/api/schedules", {
                "name": "phone-made", "cron": "0 8 * * *", "kind": "task",
                "payload": {"task": "Look at my inbox", "browser": "jarvis"},
            })
            assert made.status_code == 403, made.text
            assert made.json()["detail"] == U.FROM_PHONE_REFUSAL
            turned_on = await _send(c, "POST", "/api/schedules", {
                "name": "phone-plain", "cron": "0 8 * * *", "kind": "task",
                "payload": {"task": "Look at my inbox"},
            })
            assert turned_on.status_code == 200, turned_on.text
            on_later = await _send(c, "PATCH", "/api/schedules/phone-plain", {"payload_set": {"browser": "jarvis"}})
            assert on_later.status_code == 403, on_later.text
            moved = await _send(c, "PATCH", "/api/schedules/pc-made", {"cron": "0 9 * * *"})
            assert moved.status_code == 200, moved.text

    asyncio.run(go())
    assert p.scheduler.get("phone-made") is None
    assert "browser" not in (p.scheduler.get("phone-plain").decoded_payload() or {})


def test_a_recorded_task_turned_into_free_browsing_from_the_phone_is_refused(setup):
    """A schedule that replays a recording (07-b) with its recording taken
    off would browse freely: from the phone that is turning it on."""
    _app, p, _door = setup
    p.scheduler.add_task("replayed", "0 7 * * *", kind="task",
                         payload={"task": "Run my recording", "browser": "jarvis", "replay": "inbox-zero"})
    merged = {"task": "Run my recording", "browser": "jarvis"}
    with as_phone("ph1", "Pocket", True):
        with pytest.raises(ScheduleRefused) as got:
            check_payload(p, "replayed", "task", merged)
    assert got.value.detail == U.FROM_PHONE_REFUSAL and got.value.status_code == 403
    check_payload(p, "replayed", "task", merged)  # from the PC: allowed


def test_the_chat_tools_refuse_it_in_a_turn_typed_on_the_phone(setup):
    """``reflex_create``, ``goal_start`` and ``schedule_create`` in a chat
    turn typed on the phone (its mark). MUTATION (red): call
    ``off_refusal`` in ``goals/tools`` -> the goal is made."""
    _app, p, _door = setup
    ctx = _ctx(p)
    calls = {
        "reflex_create": {"name": "Look", "source": "webhook", "match": "look", "action": "session",
                          "task_template": "Look at my inbox", "browser": "jarvis"},
        "goal_start": {"text": "Keep my inbox at zero", "budget": 1, "browser": "jarvis", "rehearse_first": False},
        "schedule_create": {"name": "chat-made", "cron": "0 7 * * *", "kind": "task",
                            "task": "Look at my inbox", "browser": "jarvis"},
    }
    for name, args in calls.items():
        tool = p.registry.get(name)
        assert tool is not None, name

        async def one():
            with as_phone("ph1", "Pocket", True):
                return await tool.execute(dict(args), ctx)

        res = asyncio.run(one())
        assert not res.ok and U.FROM_PHONE_REFUSAL in str(res.error or res.output), (name, res.error, res.output)
    assert p.reflex.list() == []
    assert p.scheduler.get("chat-made") is None
    from iron_jarvis.goals.models import GoalContractRecord

    with session_scope(p.engine) as db:
        assert list(db.exec(select(GoalContractRecord))) == []


def test_a_recording_is_started_and_stopped_on_the_pc_only(setup):
    app, _p, door = setup
    for path in ("/browser/jarvis/record/start", "/browser/jarvis/record/stop"):
        got = A.refusal_for("POST", path)
        assert got is not None and got.key == "recorder" and "your PC" in got.words

    async def go():
        c = await paired(door)
        async with aclosing(c):
            r = await _send(c, "POST", "/api/browser/jarvis/record/start", {})
            assert r.status_code == 403, r.text
            assert r.json()["code"] == A.CODE

    asyncio.run(go())


def _calls(tag: str) -> dict[str, dict]:
    return {
        "reflex_create": {"name": f"Look {tag}", "source": "webhook", "match": "look", "action": "session",
                          "task_template": "Look at my inbox", "browser": "jarvis"},
        "goal_start": {"text": f"Keep my inbox at zero {tag}", "budget": 1, "browser": "jarvis",
                       "rehearse_first": False},
        "schedule_create": {"name": f"chat-made-{tag}", "cron": "0 7 * * *", "kind": "task",
                            "task": "Look at my inbox", "browser": "jarvis"},
    }


def _run_marked(p, marks: tuple, name: str, args: dict):
    from iron_jarvis.phone.context import set_marks

    async def one():
        set_marks(marks)
        return await p.registry.get(name).execute(dict(args), _ctx(p))

    return asyncio.run(one())


def _goal_count(p) -> int:
    from iron_jarvis.goals.models import GoalContractRecord

    with session_scope(p.engine) as db:
        return len(list(db.exec(select(GoalContractRecord))))


def test_other_work_nobody_at_the_pc_started_cannot_give_it_once_a_phone_is_paired(setup):
    """Review 3: the same decision as ``phone/allowed._held``. A chat turn
    from a destination's message (Slack, email), work through another
    computer's or app's door, and work running on its own are refused in
    ``away_words()`` + ``AWAY_REFUSAL`` once a phone has been paired; a
    person at the PC is not; before any pairing nothing changes. MUTATION
    (red): make ``away_refusal`` look at ``from_phone`` only -> the Slack
    turn's rule, goal and schedule are made."""
    from iron_jarvis.phone.context import FROM_DESTINATION, FROM_DOOR

    _app, p, door = setup
    # Before any phone was paired: a destination's turn may (nothing changes).
    for name, args in _calls("before").items():
        res = _run_marked(p, ("", False, FROM_DESTINATION), name, args)
        assert res.ok, (name, res.error, res.output)

    async def pair():
        c = await paired(door)
        await c.aclose()

    asyncio.run(pair())
    assert A.paired_for_now(p.engine) is True
    rules, goals = len(p.reflex.list()), _goal_count(p)
    for marks, lead in (
        (("", False, FROM_DESTINATION), A.FROM_A_DESTINATION),
        (("", False, FROM_DOOR), A.FROM_ANOTHER_DOOR),
        (("", False, ""), A.ON_ITS_OWN),
    ):
        for name, args in _calls(f"after-{marks[2] or 'own'}").items():
            res = _run_marked(p, marks, name, args)
            said = str(res.error or res.output)
            assert not res.ok and (lead + U.AWAY_REFUSAL) in said, (marks, name, said)
        assert p.scheduler.get(f"chat-made-after-{marks[2] or 'own'}") is None
    assert len(p.reflex.list()) == rules and _goal_count(p) == goals
    # A person at this PC still may.
    for name, args in _calls("pc").items():
        res = _run_marked(p, ("", True, ""), name, args)
        assert res.ok, (name, res.error, res.output)
    # The schedule's own check (PATCH, Accept on an offer) asks the same.
    from iron_jarvis.phone.context import run_with_marks

    with pytest.raises(ScheduleRefused) as got:
        run_with_marks(("", False, FROM_DESTINATION), check_payload, p, "new-one", "task",
                       {"task": "Look at my inbox", "browser": "jarvis"})
    assert got.value.status_code == 403
    assert got.value.detail == A.FROM_A_DESTINATION + U.AWAY_REFUSAL
    assert U.refusal_status(A.FROM_A_DESTINATION + U.AWAY_REFUSAL) == 403
    assert U.refusal_status(U.OFF_REFUSAL) == 400
