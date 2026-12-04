"""Next leaps 46-b (R3.31) from chat: a task held for its account.

* ``night_task_list`` says a held task is held, with the look ahead's
  sentence and what happens next — never a plain "queued".
* ``night_task_answer`` (ask tier: a card, with an Undo) gives the two
  presses in words: Start anyway / Wait for the reset, on a Tonight row or
  (review) on a task queued for an agent. Wait is refused in words when no
  reset time is known. Undo makes the task wait for an answer again while it
  has not started, and refuses once it has.
* "start it anyway" / "wait for the reset" arm it in the stream lane; a
  question does not. A low-trust turn keeps it away (review).

Every behaviour test drives the REAL stream lane (``/chat/stream``) and reads
the record straight from the night store.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.assignments.store import forecast_of
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import night as N
from iron_jarvis.settings import records as R
from iron_jarvis.settings import records_build as RB
from tests.test_build_git_v1375 import make_repo
from tests.test_chat_approvals_v1187 import _drive_stream
from tests.test_records_build_v14380 import _seen_cards, _undo, _words
from tests.test_records_projects_v14350 import _lanes
from tests.test_settings_chat_tools_v1321 import _body
from tests.test_settings_records_v1321 import _app, _card

WORDS = ("This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). "
         "Account A has 25% left (measured 3 minutes ago), so it will likely run out about halfway. "
         "It resets at 3:40 PM.")
RESET = "2030-01-01T20:40:00Z"
AGENT_WORDS = ("This task needs about 40% of a 5-hour window (estimated from this agent's last 3 runs). "
               "Work Max has 25% left (measured 3 minutes ago), so it will likely run out about halfway. "
               "It resets at 3:40 PM.")


def held(resets: bool = True) -> dict:
    out = {"words": WORDS, "held": True, "account": "acct-a", "account_name": "Account A"}
    if resets:
        out["resets_at"] = RESET
    return out


def agent_held() -> dict:
    return {"words": AGENT_WORDS, "held": True, "account": "c-work", "account_name": "Work Max", "resets_at": RESET}


@pytest.fixture()
def repo(tmp_path):
    return make_repo(tmp_path / "shop")


@pytest.fixture(scope="module")
def d(tmp_path_factory):
    app = create_app(str(tmp_path_factory.mktemp("arming") / "home"))
    return SimpleNamespace(platform=app.state.platform)


@pytest.mark.asyncio
async def test_the_list_says_a_held_task_is_held_and_what_it_waits_for(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_list", {})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    N.add_task(p.engine, folder=str(repo), words="fix lint")
    assert N.set_forecast(p.engine, a["id"], held())

    async def never(data):  # pragma: no cover
        raise AssertionError(data)

    frames = await _drive_stream(app, _body("what's queued for tonight?"), never)
    (out,) = _words(frames, "night_task_list")
    lines = out.splitlines()
    # Review: what happens with nobody's answer, not "waits for your press".
    assert any(line.startswith(f"1. “update the README” — held, in {repo} (id {a['id']}). {WORDS} It starts by "
                               "itself when a read shows room, or after Account A's reset at ")
               and line.endswith(" unless a read then still finds it short.") for line in lines), out
    assert any(line.startswith("2. “fix lint” — queued, in ") for line in lines), out


def test_the_lists_words_for_each_answer():
    state = RB._queued_state  # noqa: SLF001
    assert state({"forecast": {}}) == ("queued", "")
    assert state({"forecast": {"words": WORDS, "moved": True}}) == ("queued", "")
    assert state({"forecast": held(resets=False)}) == (
        "held", f"{WORDS} Waits for your Start anyway, or for a new read that shows room.")
    assert state({"forecast": {**held(), "choice": "anyway"}}) == (
        "held", f"{WORDS} Starts on its account at the next chance (you chose Start anyway).")


@pytest.mark.asyncio
async def test_wait_for_the_reset_from_chat_asks_answers_and_undo_makes_it_wait_again(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "wait_for_reset"})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], held())
    seen: list[dict] = []
    frames = await _drive_stream(app, _body("wait for the reset on the README task"), await _seen_cards(app, seen))
    assert [c["tool"] for c in seen] == ["night_task_answer"], "the answer asks first"
    (out,) = _words(frames, "night_task_answer")
    assert out.startswith("Wait for the reset for “update the README”. You chose Wait for the reset: it starts by "
                          "itself after Account A's reset at "), out
    assert out.endswith(", or sooner when a read shows room."), out
    assert N.get_task(p.engine, a["id"])["forecast"]["choice"] == "wait"
    card = _card(frames, "Night task answered")
    assert card["new"] == "Wait for the reset"
    undone = await _undo(app, card)
    assert "waits for your answer about its account again" in undone["output"]
    after = N.get_task(p.engine, a["id"])["forecast"]
    assert after.get("choice") is None and after["held"] is True and after["words"] == WORDS


@pytest.mark.asyncio
async def test_start_anyway_from_chat_and_undo_refuses_once_it_started(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "start_anyway"})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], held())
    seen: list[dict] = []
    frames = await _drive_stream(app, _body("start the README task anyway"), await _seen_cards(app, seen))
    assert [c["tool"] for c in seen] == ["night_task_answer"]
    assert N.get_task(p.engine, a["id"])["forecast"]["choice"] == "anyway"
    card = _card(frames, "Night task answered")
    assert N.mark_running(p.engine, a["id"])
    refused = await _undo(app, card, status=409)
    assert "has already started" in refused["detail"]


@pytest.mark.asyncio
async def test_wait_with_no_reset_known_is_refused_in_words(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "wait_for_reset"})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], held(resets=False))
    seen: list[dict] = []
    frames = await _drive_stream(app, _body("wait for the reset on the README task"), await _seen_cards(app, seen))
    (err,) = _words(frames, "night_task_answer")
    assert err == N.FORECAST_NO_RESET
    assert N.get_task(p.engine, a["id"])["forecast"].get("choice") is None


@pytest.mark.asyncio
async def test_a_task_that_is_not_held_is_refused_in_words(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "start_anyway"})])
    p = app.state.platform
    N.add_task(p.engine, folder=str(repo), words="update the README")
    frames = await _drive_stream(app, _body("start the README task anyway"), await _seen_cards(app, []))
    (err,) = _words(frames, "night_task_answer")
    assert err == N.FORECAST_NOT_HELD


ORDERS = (
    "start the README task anyway",
    "start it anyway",
    "Start tonight's held task anyway please",
    "wait for the reset",
    "wait for its reset before running the night task",
    "ok, wait for the reset on that one",
)
NOT_ORDERS = (
    "should I start it anyway?",
    "can it wait for the reset?",
    "what's queued for tonight?",
    "I reset my password and waited",
    "start the build",
    "wait a minute",
)


def test_an_order_arms_the_answer_with_the_list_in_the_stream_lane(d):
    for text in ORDERS:
        assert {"night_task_answer", "night_task_list"} <= set(RB.build_tools_for(text)), text
        armed, ask = _lanes(d, text)
        assert "night_task_answer" in ask and "night_task_answer" not in armed, text
    for text in NOT_ORDERS:
        assert "night_task_answer" not in RB.build_tools_for(text), text
        assert "night_task_answer" not in R.record_tools_for(text), text


def test_the_answer_is_an_ask_tier_record_tool_with_an_undo():
    assert RB.TIERS["night_task_answer"] == "ask"
    assert R.RECORD_TOOL_TIERS["night_task_answer"] == "ask"
    assert "night_answer" in RB.KINDS and "night_answer" in RB.SNAP
    names = {t.name for t in RB.build_record_tools(SimpleNamespace())}
    assert "night_task_answer" in names


# --------------------------------------------------------------------------- #
# review: an agent's queued task held for its account, from chat (G9)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_an_agents_held_task_is_answered_from_chat_and_undo_makes_it_wait_again(tmp_path):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "summary", "answer": "start_anyway"})])
    store = app.state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    assert store.set_forecast(rec.id, agent_held()) is not None
    seen: list[dict] = []
    frames = await _drive_stream(app, _body("start the summary task anyway"), await _seen_cards(app, seen))
    assert [c["tool"] for c in seen] == ["night_task_answer"], "the answer asks first"
    (out,) = _words(frames, "night_task_answer")
    assert out == ("Start anyway for “Write the summary” for builder. Starts on its account at the next chance "
                   "(you chose Start anyway)."), out
    assert forecast_of(store.get(rec.id))["choice"] == "anyway"
    card = _card(frames, "Queued task answered")
    assert card["new"] == "Start anyway"
    undone = await _undo(app, card)
    assert "waits for your answer about its account again" in undone["output"]
    after = forecast_of(store.get(rec.id))
    assert after.get("choice") is None and after["held"] is True and after["words"] == AGENT_WORDS


@pytest.mark.asyncio
async def test_undo_of_an_agents_answer_refuses_once_the_task_started(tmp_path):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "summary", "answer": "wait_for_reset"})])
    store = app.state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    store.set_forecast(rec.id, agent_held())
    frames = await _drive_stream(app, _body("wait for the reset on the summary task"), await _seen_cards(app, []))
    assert forecast_of(store.get(rec.id))["choice"] == "wait"
    card = _card(frames, "Queued task answered")
    assert store.claim_next("builder") is not None
    refused = await _undo(app, card, status=409)
    assert "has already started" in refused["detail"]


def test_the_answer_finds_a_held_task_of_either_kind_by_its_words(tmp_path, repo):
    p = create_app(str(tmp_path / "home")).state.platform
    night = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, night["id"], held())
    rec, _ = p.assignments.create("builder", "Write the summary")
    p.assignments.set_forecast(rec.id, agent_held())
    p.assignments.create("builder", "Update the summary notes")  # queued, not held
    assert RB.resolve_answer_task(p, "README") == (RB.NIGHT, night["id"], "")
    assert RB.resolve_answer_task(p, "write the summary") == (RB.AGENT, rec.id, "")
    assert RB.resolve_answer_task(p, rec.id) == (RB.AGENT, rec.id, "")
    # Held tasks of both kinds match: say which.
    kind, tid, problem = RB.resolve_answer_task(p, "the")
    assert (kind, tid) == ("", "")
    assert problem == ("More than one task that waits for its account matches “the”: “update the README” "
                       "(tonight), “Write the summary” for builder. Say which one."), problem
    # Nothing matches: the night list's words, and the agents' held tasks named.
    kind, tid, problem = RB.resolve_answer_task(p, "deploy")
    assert tid == "" and problem.endswith(
        "Agents' queued tasks that wait for their account: “Write the summary” for builder."), problem


def test_a_low_trust_turn_keeps_the_answer_away():
    """Review: a flagged page must not start work held for its account. Through
    the helper BOTH chat lanes call before a call runs."""
    from iron_jarvis.core.trust import LOW_TRUST_DENY, kept_away
    from iron_jarvis.daemon.chat_turn import _low_trust_invoke_kwargs

    assert "night_task_answer" in LOW_TRUST_DENY
    assert "night_task_answer" in kept_away(RB.build_tools_for("start the summary task anyway"))
    for state in ({"low": True}, {"tainted": True}):
        refused = _low_trust_invoke_kwargs(state, "night_task_answer")
        assert refused.get("deny_label") == "low trust" and "night_task_answer is kept away" in refused["deny_reason"]
    assert _low_trust_invoke_kwargs({}, "night_task_answer") == {}
