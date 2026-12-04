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
* Review 3: Undo of an answer to a task cancelled since says it was
  cancelled, never that it started; an answer survives a newer read that
  rewrote the held words; and "when will my writer agent use up its
  allowance?" is answered from the agent's row in ``usage_report``.

Every behaviour test drives the REAL stream lane (``/chat/stream``) and reads
the record straight from the night store.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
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


# --------------------------------------------------------------------------- #
# review 3: Undo's words are true for how the task left the queue, an answer
# survives a newer read, and an agent's allowance pace is asked in chat
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_undo_of_an_answer_to_a_night_task_cancelled_since_never_says_it_started(tmp_path, repo):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "start_anyway"})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], held())
    frames = await _drive_stream(app, _body("start the README task anyway"), await _seen_cards(app, []))
    card = _card(frames, "Night task answered")
    assert N.cancel_queued(p.engine, a["id"])
    refused = await _undo(app, card, status=409)
    assert refused["detail"] == ("The night task “update the README” was cancelled before it started, so there is "
                                 "nothing to put back."), refused
    assert N.get_task(p.engine, a["id"])["state"] == N.STOPPED


@pytest.mark.asyncio
async def test_undo_of_an_answer_to_an_agents_task_cancelled_since_never_says_it_started(tmp_path):
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "summary", "answer": "start_anyway"})])
    store = app.state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    store.set_forecast(rec.id, agent_held())
    frames = await _drive_stream(app, _body("start the summary task anyway"), await _seen_cards(app, []))
    card = _card(frames, "Queued task answered")
    assert store.cancel(rec.id).status == "cancelled"
    refused = await _undo(app, card, status=409)
    assert refused["detail"] == ("The task “Write the summary” for builder was cancelled, so there is nothing to "
                                 "put back."), refused


@pytest.mark.asyncio
async def test_undo_still_works_after_a_newer_read_rewrote_the_held_words(tmp_path):
    """Review 3: a newer read rewrites a held task's figure but it is the same
    hold (its start kept), so Undo of the answer still puts it back."""
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "summary", "answer": "wait_for_reset"})])
    store = app.state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    store.set_forecast(rec.id, {**agent_held(), "held_at": "2030-01-01T18:00:00Z", "read_at": "2030-01-01T17:57:00Z"})
    frames = await _drive_stream(app, _body("wait for the reset on the summary task"), await _seen_cards(app, []))
    card = _card(frames, "Queued task answered")
    kept = forecast_of(store.get(rec.id))
    newer = AGENT_WORDS.replace("25% left (measured 3 minutes ago)", "10% left (measured 1 minute ago)")
    store.set_forecast(rec.id, {**kept, "words": newer, "read_at": "2030-01-01T19:59:00Z"})
    undone = await _undo(app, card)
    assert "waits for your answer about its account again" in undone["output"]
    assert forecast_of(store.get(rec.id)).get("choice") is None


def test_undo_puts_back_only_the_hold_its_answer_was_given_to(tmp_path):
    """Review 3: the hold is told apart by when it began (``hold_mark``), not
    by its words: a rewritten figure is the same hold, a new hold is not."""
    from iron_jarvis.providers import forecast as F

    store = create_app(str(tmp_path / "home")).state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    answered = {**agent_held(), "held_at": "2030-01-01T18:00:00Z", "choice": "anyway"}
    store.set_forecast(rec.id, answered)
    another = F.hold_mark({**answered, "held_at": "2030-01-02T01:00:00Z"})
    assert store.put_back_forecast(rec.id, agent_held(), choice="anyway", mark=another) == "changed"
    assert forecast_of(store.get(rec.id))["choice"] == "anyway"
    same = F.hold_mark({**answered, "words": "Work Max has 10% left (measured 1 minute ago)."})
    assert store.put_back_forecast(rec.id, agent_held(), choice="anyway", mark=same) == ""
    assert forecast_of(store.get(rec.id)).get("choice") is None


PACE_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
PACE = "At this rate it uses its allowance about the 22nd (estimated from this month so far)."


def _writer(p, *, runs: int) -> None:
    """A custom agent with a 100,000-token monthly allowance and ``runs``
    finished runs of 15,000 tokens this month (45% used by the 10th at noon
    with three: about the 22nd at that pace), each with its usage row."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.ids import new_id
    from iron_jarvis.core.models import AgentRun, Session, SessionStatus

    p.agents_registry.register("writer", "Writes short summaries.", ["read_file"], allowance_tokens=100_000)
    with session_scope(p.engine) as db:
        for i in range(runs):
            at = PACE_NOW - timedelta(days=2 + 2 * i)
            sid = new_id("session")
            db.add(Session(id=sid, task="seeded", agent_name="custom:writer", provider="claude-cli", model="m",
                           status=SessionStatus.COMPLETED, input_tokens=14_000, output_tokens=1_000,
                           created_at=at))
            db.add(AgentRun(session_id=sid, provider="claude-cli", model="m", input_tokens=14_000,
                            output_tokens=1_000, created_at=at))
        db.commit()


@pytest.mark.parametrize("runs", [3, 2])
def test_when_an_agent_uses_up_its_allowance_is_asked_in_the_stream_lane(tmp_path, monkeypatch, runs):
    """Review 3 (G9): the agent card's look ahead is reached from chat. The
    question arms usage_report by its words alone; the agent's row says the
    day at this month's pace, and with too little to go on (two runs) it says
    nothing about a day: no guess, no zero."""
    from fastapi.testclient import TestClient

    from iron_jarvis.providers.adapters.base import ToolCall
    from iron_jarvis.settings import records_usage as RU
    from tests.test_next_leaps_46a_usage_by import _scripted, _tool_text

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    _writer(p, runs=runs)
    monkeypatch.setattr(RU, "CLOCK", lambda: PACE_NOW)
    seen = _scripted(p, monkeypatch, [ToolCall("c1", "usage_report", {"group": "agent", "name": "writer"})])
    body = {"messages": [{"role": "user", "content": "when will my writer agent use up its allowance?"}],
            "auto_tools": True}
    r = TestClient(app).post("/chat/stream", json=body)
    assert r.status_code == 200, r.text
    assert "usage_report" in seen["tools"][0], seen["tools"][0]  # armed by the words alone
    told = _tool_text(seen)
    assert "- writer: " in told, told[:800]
    if runs == 3:
        assert PACE in told, told[:800]
    else:
        assert "At this rate" not in told and "about the" not in told, told[:800]


def test_the_pace_sentence_is_the_cards_own():
    from iron_jarvis.settings import records_usage as RU

    assert [RU.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 20, 21, 22, 23, 31)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "20th", "21st", "22nd", "23rd", "31st"]
    assert RU.PACE_WORDS.format(day="20th") == (
        "At this rate it uses its allowance about the 20th (estimated from this month so far).")


# --- Review 5: Undo's check and its write are one step under the store's lock


class _PassClearsFirst:
    """Stands in for a store's lock. The FIRST time anything takes it (the
    Undo, here) the night pass's compare-and-set clear lands first: the pass
    read the task (Start anyway), decided START, and clears its look ahead
    with ``expect`` = what it read; a written clear means the pass starts the
    task. A real pass in another thread waits on the real lock the same way.
    With Undo's check outside the lock (before review 5), the clear lands
    between Undo's read and its write."""

    def __init__(self, real, clear):
        self.real, self.clear, self.fired, self._armed = real, clear, [], True

    def __enter__(self):
        if self._armed:
            self._armed = False  # the clear takes this lock too
            self.fired.append(self.clear())
        self.real.acquire()
        return True

    def __exit__(self, *exc):
        self.real.release()
        return False


@pytest.mark.asyncio
async def test_undo_never_puts_a_hold_back_on_a_task_the_night_pass_is_starting(tmp_path, repo, monkeypatch):
    """The reviewer's race, through the real Undo (``POST /undo``): the
    pass's clear lands as Undo goes to read. Undo refuses in words, and the
    task the pass starts carries no held look ahead (before review 5 Undo
    said it waits again and the running task's row said it was held)."""
    app = _app(tmp_path / "home", [("night_task_answer", {"task": "README", "answer": "start_anyway"})])
    p = app.state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], {**held(), "held_at": "2030-01-01T18:00:00Z"})
    frames = await _drive_stream(app, _body("start the README task anyway"), await _seen_cards(app, []))
    card = _card(frames, "Night task answered")
    read = N.get_task(p.engine, a["id"])["forecast"]  # what the night pass read
    assert read["choice"] == "anyway"
    lock = _PassClearsFirst(N._RECORD_LOCK, lambda: N.set_forecast(p.engine, a["id"], None, expect=read))  # noqa: SLF001
    monkeypatch.setattr(N, "_RECORD_LOCK", lock)
    refused = await _undo(app, card, status=409)
    monkeypatch.setattr(N, "_RECORD_LOCK", lock.real)
    assert lock.fired == [True], "the pass's clear was written: it starts the task"
    assert refused["detail"] == ("The night task “update the README” was answered or changed again since, "
                                 "so Undo leaves it as it is."), refused
    assert N.mark_running(p.engine, a["id"])  # the pass starts it
    row = N.get_task(p.engine, a["id"])
    assert row["state"] == N.RUNNING and row["forecast"] == {}, row


@pytest.mark.asyncio
async def test_undo_never_puts_a_hold_back_on_an_agents_task_the_dispatcher_is_starting(tmp_path, monkeypatch):
    """The same race for an agent's queued task: the dispatcher's clear
    (``AssignmentStore.set_forecast(..., expect=read)``) lands as Undo goes
    to read. Undo refuses; the task the agent claims carries no hold."""
    from iron_jarvis.assignments import store as S

    app = _app(tmp_path / "home", [("night_task_answer", {"task": "summary", "answer": "start_anyway"})])
    store = app.state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    assert store.set_forecast(rec.id, {**agent_held(), "held_at": "2030-01-01T18:00:00Z"}) is not None
    frames = await _drive_stream(app, _body("start the summary task anyway"), await _seen_cards(app, []))
    card = _card(frames, "Queued task answered")
    read = forecast_of(store.get(rec.id))  # what the dispatcher's pass read
    assert read["choice"] == "anyway"
    lock = _PassClearsFirst(S._FORECAST_LOCK, lambda: store.set_forecast(rec.id, {}, expect=read) is not None)  # noqa: SLF001
    monkeypatch.setattr(S, "_FORECAST_LOCK", lock)
    refused = await _undo(app, card, status=409)
    monkeypatch.setattr(S, "_FORECAST_LOCK", lock.real)
    assert lock.fired == [True], "the dispatcher's clear was written: it starts the task"
    assert refused["detail"] == ("The task “Write the summary” for builder was answered or changed again since, "
                                 "so Undo leaves it as it is."), refused
    claimed = store.claim_next("builder")
    assert claimed is not None and claimed.id == rec.id and forecast_of(claimed) == {}


def test_a_press_never_lands_on_a_night_task_the_pass_is_starting(tmp_path, repo, monkeypatch):
    """A press and the pass's clear are one step each under the night
    store's lock: a read showed room, the pass clears the hold and starts the
    task; Start anyway pressed then is refused in words, never written onto
    the started task."""
    p = create_app(str(tmp_path / "home")).state.platform
    a = N.add_task(p.engine, folder=str(repo), words="update the README")
    assert N.set_forecast(p.engine, a["id"], {**held(), "held_at": "2030-01-01T18:00:00Z"})
    read = N.get_task(p.engine, a["id"])["forecast"]
    lock = _PassClearsFirst(N._RECORD_LOCK, lambda: N.set_forecast(p.engine, a["id"], None, expect=read))  # noqa: SLF001
    monkeypatch.setattr(N, "_RECORD_LOCK", lock)
    with pytest.raises(N.NightRefused) as refused:
        N.choose_forecast(p.engine, a["id"], N.CHOICE_ANYWAY)
    monkeypatch.setattr(N, "_RECORD_LOCK", lock.real)
    assert lock.fired == [True] and str(refused.value) == N.FORECAST_NOT_HELD
    assert N.mark_running(p.engine, a["id"])
    assert N.get_task(p.engine, a["id"])["forecast"] == {}


def test_a_press_never_lands_on_an_agents_task_the_dispatcher_is_starting(tmp_path, monkeypatch):
    """The agents' twin: Start anyway pressed as the dispatcher clears the
    hold is refused in words, never written onto the task it starts."""
    from iron_jarvis.assignments import store as S
    from iron_jarvis.assignments.store import ForecastRefused

    store = create_app(str(tmp_path / "home")).state.platform.assignments
    rec, _ = store.create("builder", "Write the summary")
    assert store.set_forecast(rec.id, {**agent_held(), "held_at": "2030-01-01T18:00:00Z"}) is not None
    read = forecast_of(store.get(rec.id))
    lock = _PassClearsFirst(S._FORECAST_LOCK, lambda: store.set_forecast(rec.id, {}, expect=read) is not None)  # noqa: SLF001
    monkeypatch.setattr(S, "_FORECAST_LOCK", lock)
    with pytest.raises(ForecastRefused) as refused:
        store.choose_forecast(rec.id, "anyway")
    monkeypatch.setattr(S, "_FORECAST_LOCK", lock.real)
    assert lock.fired == [True]
    assert str(refused.value) == "This task is not waiting for an answer about its account."
    claimed = store.claim_next("builder")
    assert claimed is not None and forecast_of(claimed) == {}
