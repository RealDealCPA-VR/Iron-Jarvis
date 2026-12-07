"""Leap 08-c: what wakes a goal, and when it tells you, from CHAT.

Through the real stream lane (``POST /chat/stream``): the real arming
(``records.record_tools_for``), the real registry and its card, the real
goal engine and the real Undo (``POST /undo/{id}``). The model is a scripted
stream; the goal's first try is a stand-in run. Pinned:

* "watch the page … and tell me when …" offers ``goal_start``, and "tell me
  less about my quotes goal" offers ``goal_update``; a question about a page
  offers neither;
* a goal made in chat with ``watch_page`` asks first on a card that says what
  wakes it, and the goal's card says it (``wake.words``);
* ``goal_update``'s ``tell: less`` and ``watch_page`` change the goal on a
  "Goal changed" card whose Undo puts it back; a private address is refused
  and changes nothing.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.settings import records
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_leap08a_goal_start_tool import _approve_noting, _completing_run, _first_tries
from tests.test_settings_chat_tools_v1321 import _body, _calls_stream, _undo_card
from tests.test_settings_records_v1321 import _approve_all, _card

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

PAGE = "https://example.org/prices"
PAGE_WORDS = "Wakes when a watcher on a web page sees example.org/prices change."
ASK_PAGE = "watch the page https://example.org/prices and tell me when the blue chair costs under $100"


def test_chat_offers_a_watched_page_and_tell_me_less(tmp_path):
    app = create_app(str(tmp_path))
    d = app.state.d
    for text in (
        ASK_PAGE,
        "keep an eye on the pricing page at example.org and buy when it drops",
        "whenever the site https://example.org/news changes, summarise it for me",
        "watch example.org/prices and tell me when it changes",
        "whenever https://example.org/news is updated, add it to my notes",
    ):
        assert "goal_start" in records.record_tools_for(text), text
        assert "goal_start" in CT.settings_ask_tools(d, text, [], []), text
    for text in ("tell me less about my quotes goal", "only tell me when the quotes goal finishes"):
        assert "goal_update" in records.record_tools_for(text), text
    for text in (
        "what does the page at example.org say?",
        "summarise this web page for me",
        "read https://example.org/prices and tell me the price of the blue chair",
        "watch the video my friend sent",
    ):
        assert "goal_start" not in records.record_tools_for(text), text


@pytest.mark.asyncio
async def test_a_goal_made_in_chat_watches_its_page_and_the_cards_say_so(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    args = {"text": "get the blue chair when it is under $100", "watch_page": PAGE, "budget": 3,
            "rehearse_first": False}
    p.router.stream = _calls_stream([("goal_start", args)])
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    asked: list[dict] = []

    await _drive_stream(app, _body(ASK_PAGE), await _approve_noting(app, asked))

    assert [a["tool"] for a in asked] == ["goal_start"], "it asks first, on a card"
    assert PAGE_WORDS.rstrip(".") + ", at most one try every 15 minutes" in asked[0]["cost_note"], asked[0]
    assert "the page is read at most every 15 minutes, only while the goal runs" in asked[0]["cost_note"]
    client = TestClient(app)
    (goal,) = client.get("/goals").json()["goals"]
    wake = client.get(f"/goals/{goal['id']}").json()["goal"]["wake"]
    assert wake["on"] == [{"kind": "page_changed", "url": PAGE}]
    assert wake["words"] == PAGE_WORDS
    assert wake["tell"] == W.TELL_ON_CHANGE
    for task in tries:
        await asyncio.wait_for(task, 30)


@pytest.mark.asyncio
async def test_chat_changes_when_a_goal_tells_you_and_what_wakes_it_with_an_undo(tmp_path):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    goal = await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget={"max_dollars": 5}, origin="chat",
    )
    store = p.goal_engine.store

    # Tell me less, from chat: asks, changes, and its Undo puts it back.
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "tell": "less"})])
    seen: list[str] = []
    frames = await _drive_stream(app, _body("tell me less about my quotes goal"), await _approve_all(app, seen))
    assert seen == ["goal_update"]
    assert store.get(goal.id).tell == W.TELL_LESS
    card = _card(frames, "Goal changed")
    assert card["old"] == "Nothing wakes it. " + W.TELL_WORDS[W.TELL_ON_CHANGE]
    assert card["new"] == "Nothing wakes it. " + W.TELL_WORDS[W.TELL_LESS]
    await _undo_card(app, card)
    assert store.get(goal.id).tell == ""

    # A page to watch: the same card and Undo.
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "watch_page": PAGE})])
    seen.clear()
    frames = await _drive_stream(app, _body(f"change my quotes goal to watch {PAGE}"), await _approve_all(app, seen))
    assert seen == ["goal_update"]
    assert store.get(goal.id).decoded_wake()["on"] == [{"kind": "page_changed", "url": PAGE}]
    card = _card(frames, "Goal changed")
    assert card["new"].startswith(PAGE_WORDS)
    await _undo_card(app, card)
    assert store.get(goal.id).decoded_wake()["on"] == []

    # A page on this network is refused, and nothing changes.
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "watch_page": "http://192.168.1.20/admin"})])
    seen.clear()
    frames = await _drive_stream(
        app, _body("change my quotes goal to watch http://192.168.1.20/admin"), await _approve_all(app, seen)
    )
    assert store.get(goal.id).decoded_wake()["on"] == []
    assert [c for c in _done_cards(frames) if c.get("title") == "Goal changed"] == []

    # An email nothing on this computer listens for is refused too (the
    # chat door reads what listens; the store alone cannot), and nothing changes.
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "wake_on": [{"kind": "email", "match": "quote"}]})])
    frames = await _drive_stream(
        app, _body("change my quotes goal to wake when an email about quotes arrives"), await _approve_all(app, [])
    )
    assert store.get(goal.id).decoded_wake()["on"] == []
    assert [c for c in _done_cards(frames) if c.get("title") == "Goal changed"] == []


@pytest.mark.asyncio
async def test_the_undo_of_a_wake_change_from_chat_never_moves_the_goals_state(tmp_path):
    """Review: the Undo put back the snapshot's state too. Now, from chat as
    from the card, the Undo of a change to what wakes a goal or when it
    tells puts back only what that change touched: a goal stopped or paused
    since stays stopped or paused (the Handbook's sentence), and a goal
    paused BEFORE the change stays paused."""
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    store = p.goal_engine.store
    for args, said, then, state in (
        ({"tell": "less"}, "tell me less about my quotes goal", "stopped", "stopped"),
        ({"watch_page": PAGE}, f"change my quotes goal to watch {PAGE}", "paused", "paused"),
    ):
        goal = await p.goal_engine.create_goal(
            name=f"quotes {then}", contract_text="Get every supplier quote in.", budget={"max_dollars": 5},
            origin="chat",
        )
        p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, **args})])
        frames = await _drive_stream(app, _body(said), await _approve_all(app, []))
        card = _card(frames, "Goal changed")
        if then == "stopped":
            await p.goal_engine.stop_goal(goal.id)
        else:
            store.transition(goal.id, "paused")
        await _undo_card(app, card)
        row = store.get(goal.id)
        assert row.state == state, args
        assert row.tell == "" and row.decoded_wake()["on"] == [], args

    # A goal paused BEFORE the change: its Undo puts back what wakes it and
    # when it tells, and the goal stays paused (the snapshot's state is
    # paused too, so this pins the Undo's own words and fields).
    goal = await p.goal_engine.create_goal(
        name="quotes paused first", contract_text="Get every supplier quote in.", budget={"max_dollars": 5},
        origin="chat",
    )
    store.transition(goal.id, "paused")
    p.router.stream = _calls_stream([("goal_update", {"goal": goal.id, "tell": "less"})])
    frames = await _drive_stream(app, _body("tell me less about my quotes goal"), await _approve_all(app, []))
    await _undo_card(app, _card(frames, "Goal changed"))
    row = store.get(goal.id)
    assert row.state == "paused" and row.tell == "" and row.decoded_wake()["on"] == []


NEWER = "Undo the newer change to the goal “quotes” first"


async def _chat_change(app, p, goal_id, args, said):
    p.router.stream = _calls_stream([("goal_update", {"goal": goal_id, **args})])
    frames = await _drive_stream(app, _body(said), await _approve_all(app, []))
    card = _card(frames, "Goal changed")
    return TestClient(app).get(f"/config/changes/{card['change_id']}").json()["action_id"]


@pytest.mark.asyncio
async def test_the_undo_of_tell_me_less_never_wipes_a_later_change_to_what_wakes_the_goal(tmp_path):
    """Review (P1): Tell me less, then "watch this page", then the Undo of
    Tell me less put back the snapshot's wake too: the page watch was gone,
    with no refusal. The later change is a newer change to the same goal
    (``records._left_view`` judges both), so the Undo waits for it: newest
    first, and nothing is written over."""
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    store = p.goal_engine.store
    goal = await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget={"max_dollars": 5}, origin="chat",
    )
    less = await _chat_change(app, p, goal.id, {"tell": "less"}, "tell me less about my quotes goal")
    watch = await _chat_change(app, p, goal.id, {"watch_page": PAGE}, f"change my quotes goal to watch {PAGE}")
    client = TestClient(app)

    r = client.post(f"/undo/{less}")
    assert r.status_code == 409 and NEWER in r.json()["detail"], r.text
    row = store.get(goal.id)
    assert row.decoded_wake()["on"] == [{"kind": "page_changed", "url": PAGE}] and row.tell == W.TELL_LESS

    # Newest first: the page's Undo puts back only what wakes it ...
    r = client.post(f"/undo/{watch}")
    assert r.status_code == 200 and "what wakes the goal" in r.text and "tells you" not in r.text, r.text
    row = store.get(goal.id)
    assert row.decoded_wake()["on"] == [] and row.tell == W.TELL_LESS
    # ... then Tell me less's only when it tells.
    r = client.post(f"/undo/{less}")
    assert r.status_code == 200 and "tells you" in r.text and "what wakes" not in r.text, r.text
    row = store.get(goal.id)
    assert row.tell == "" and row.decoded_wake()["on"] == []


@pytest.mark.asyncio
async def test_the_undo_of_the_cards_tell_me_less_never_wipes_a_later_change_to_what_wakes_the_goal(tmp_path):
    """Review (P2): the same through the Autonomy card's Tell me less
    (``POST /goals/{id}/tell``), whose Undo stays beside "It will tell you
    less." on the card and in the record of changes."""
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    store = p.goal_engine.store
    goal = await p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", budget={"max_dollars": 5}, origin="chat",
    )
    client = TestClient(app)
    pressed = client.post(f"/goals/{goal.id}/tell", json={"tell": "less"})
    assert pressed.status_code == 200, pressed.text
    less = pressed.json()["action_id"]
    watch = await _chat_change(app, p, goal.id, {"watch_page": PAGE}, f"change my quotes goal to watch {PAGE}")

    r = client.post(f"/undo/{less}")
    assert r.status_code == 409 and NEWER in r.json()["detail"], r.text
    row = store.get(goal.id)
    assert row.decoded_wake()["on"] == [{"kind": "page_changed", "url": PAGE}] and row.tell == W.TELL_LESS
    assert client.post(f"/undo/{watch}").status_code == 200
    r = client.post(f"/undo/{less}")
    assert r.status_code == 200, r.text
    row = store.get(goal.id)
    assert row.tell == "" and row.decoded_wake()["on"] == []


@pytest.mark.asyncio
async def test_a_goal_from_chat_that_would_wake_on_what_nothing_here_hears_is_not_made(tmp_path):
    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    args = {"text": "file every invoice", "wake_on": [{"kind": "email", "match": "invoice"}], "budget": 2,
            "rehearse_first": False}
    p.router.stream = _calls_stream([("goal_start", args)])
    await _drive_stream(app, _body("keep at it until every invoice is filed, whenever an email arrives"),
                        await _approve_all(app, []))
    assert TestClient(app).get("/goals").json()["goals"] == [], "nothing listens for an email here: nothing made"


def _done_cards(frames):
    done = next(d for ev, d in frames if ev == "done")
    return list(done.get("config_cards") or [])
