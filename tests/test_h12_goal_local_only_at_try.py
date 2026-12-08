"""H-12 (a promise of 39-a and 08-c that no test reached): a goal's try reads
its chat's Local only switch AT TRY TIME, and a read that fails never sends
the try off this network.

``GoalEngine._report_options`` reads the chat's switch for each try and puts
``local_only`` on the try's run. Removing that read left every test green:
the goals the tests made in a Local only chat were stamped Local only
themselves (H-1), so they never needed it. Here the goal is made in an
ORDINARY chat (not stamped), and the chat is turned Local only afterwards:

* the next try (woken, and timed: the goal's own schedule firing) is made
  Local only, and a try whose model would leave this network is refused BY
  NAME before anything is sent;
* when the switch cannot be read, the try does not run and says why, in its
  chat and on its answer (it used to read as "not Local only" and run, on a
  cloud model if that was the default); a rehearsal too. A goal made inside
  Local only work runs Local only all the same.

Through the real daemon (``create_app``) and the real ``create_session``
(where Local only refuses); the try's run is the only stand-in
(``orchestrator.run_session``); the read fails inside the real reader.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from iron_jarvis.agents import chat_delivery
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.providers import egress
from iron_jarvis.scheduling.knobs import session_options

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-h12-local-only"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
NOTHING = {"found": True, "files_created": [], "files_changed": [], "revertable": 0, "unanswered_asks": 0}
#: A model off this network (a cloud vendor's name; no key exists here).
CLOUD = ("anthropic", "claude-haiku-test")
UNREAD = "It did not try: whether its chat is Local only could not be read, so nothing was sent."


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Prices", messages_json="[]", setup_json="{}"))
        db.commit()
    clock = [T0]
    W.set_clock(lambda: clock[0])
    told: list[dict] = []
    real_report = chat_delivery.report_to_chat

    def counting(platform, thread_id, report, **kw):
        if report.get("kind") == "goal":
            told.append(dict(report))
        return real_report(platform, thread_id, report, **kw)

    monkeypatch.setattr(chat_delivery, "report_to_chat", counting)
    orch = p.goal_engine.orch
    asked: list[dict] = []
    real_create = orch.create_session

    async def create_session(task, *a, **kw):
        asked.append(dict(kw.get("options") or {}))
        return await real_create(task, *a, **kw)

    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = "Looked again."
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    async def receipt(session_id):
        return {**NOTHING, "session_id": session_id}

    monkeypatch.setattr(orch, "create_session", create_session)
    monkeypatch.setattr(orch, "run_session", run_session)
    monkeypatch.setattr(p.goal_engine, "_try_receipt", receipt)
    yield SimpleNamespace(app=app, p=p, clock=clock, asked=asked, told=told)
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


async def _goal(p, **kw):
    goal = await p.goal_engine.create_goal(
        name="prices", contract_text="Keep the price list in step.", budget={"max_dollars": 5},
        chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "webhook"}], schedule="0 9 * * *", **kw,
    )
    return goal


async def _woken(desk, goal_id: str) -> dict:
    desk.clock[0] += timedelta(seconds=W.MIN_GAP_S + 60)
    return await desk.p.goal_engine.run_iteration(
        goal_id, wake=W.wake_signal("webhook", {"slug": "orders"}, {"kind": "webhook"}))


async def _timed(desk, goal_id: str) -> None:
    """The goal's own schedule fires (the scheduler's job entrypoint)."""
    name = desk.p.goal_engine.store.schedule_name(goal_id)
    await asyncio.to_thread(desk.p.scheduler._fire, name)


def _runs(p, goal_id: str) -> list:
    from sqlmodel import select

    with session_scope(p.engine) as db:
        rows = list(db.exec(select(Session).where(Session.origin == f"goal:{goal_id}")))
        for r in rows:
            db.expunge(r)
    return rows


async def test_a_goal_from_an_ordinary_chat_tries_local_only_once_that_chat_is_local_only(desk):
    goal = await _goal(desk.p)
    assert goal.local_only is False, "made in an ordinary chat: the goal itself is not stamped"
    await _woken(desk, goal.id)
    assert desk.asked[-1].get("local_only") is not True, "the control: an ordinary chat, an ordinary try"
    assert egress.set_thread_local_only(desk.p.engine, CHAT, True) is True
    # Woken.
    out = await _woken(desk, goal.id)
    assert out.get("session_id"), out
    assert desk.asked[-1].get("local_only") is True
    (row,) = [r for r in _runs(desk.p, goal.id) if r.id == out["session_id"]]
    assert session_options(row).get("local_only") is True
    # Timed: its schedule fires.
    n = len(desk.asked)
    await _timed(desk, goal.id)
    assert len(desk.asked) == n + 1 and desk.asked[-1].get("local_only") is True, desk.asked[n:]


async def test_its_try_on_a_model_off_this_network_is_refused_by_name_and_nothing_is_sent(desk):
    goal = await _goal(desk.p)
    assert egress.set_thread_local_only(desk.p.engine, CHAT, True) is True
    desk.p.config.default_provider, desk.p.config.default_model = CLOUD
    out = await _woken(desk, goal.id)
    assert out.get("refused") is True and not out.get("session_id"), out
    # By name: the model's vendor as the app calls it.
    assert out["reason"] == "This chat is local only, so nothing was sent to Claude. Pick a local model, " \
                            "or allow Claude for this one message.", out["reason"]
    assert _runs(desk.p, goal.id) == [], "no run was made: nothing was sent"
    # Its chat is told once, as "Needs you", naming why.
    assert [r["outcome"] for r in desk.told] == ["Needs you"], desk.told
    assert "local only" in desk.told[0]["reason"].lower(), desk.told
    # The timed try: refused the same way (said once: quiet the second time).
    n = len(desk.told)
    await _timed(desk, goal.id)
    assert _runs(desk.p, goal.id) == [] and len(desk.told) == n


def _the_read_fails(monkeypatch) -> None:
    """The chat's switch cannot be read: the real reader's row read raises."""

    def unreadable(_setup_json):
        raise OSError("the database could not be read")

    monkeypatch.setattr(egress, "setup_says_local_only", unreadable)


async def test_when_the_chats_switch_cannot_be_read_the_try_does_not_run_and_says_why(desk, monkeypatch):
    goal = await _goal(desk.p)
    desk.p.config.default_provider, desk.p.config.default_model = CLOUD
    _the_read_fails(monkeypatch)
    out = await _woken(desk, goal.id)
    assert out.get("refused") is True and not out.get("session_id"), out
    assert desk.asked == [], "no try was even asked for"
    assert _runs(desk.p, goal.id) == []
    assert [(r["outcome"], r["reason"]) for r in desk.told] == [("Needs you", UNREAD)], desk.told
    # The timed try: the same, said once.
    await _timed(desk, goal.id)
    assert desk.asked == [] and _runs(desk.p, goal.id) == [] and len(desk.told) == 1
    # Run now answers out loud.
    out = await desk.p.goal_engine.run_iteration(goal.id, by_person=True)
    assert out.get("refused") is True and "could not be read" in out["reason"], out
    assert desk.asked == []


@pytest.mark.parametrize("saved, runs", [
    ("{not json", False),
    # The controls: an empty setup and an ordinary one are read (not Local only).
    ("", True),
    ('{"model": "mock"}', True),
], ids=["a-setup-that-cannot-be-parsed", "an-empty-setup", "an-ordinary-setup"])
async def test_a_chat_whose_saved_setup_cannot_be_parsed_is_a_switch_that_cannot_be_read(desk, saved, runs):
    """H-12 (review): the row was read, but what it says could not be: the
    try does not run (it used to read as "not Local only" and run)."""
    goal = await _goal(desk.p)
    desk.p.config.default_provider, desk.p.config.default_model = CLOUD if not runs else ("mock", "")
    with session_scope(desk.p.engine) as db:
        row = db.get(ChatThreadRecord, CHAT)
        row.setup_json = saved
        db.add(row)
        db.commit()
    assert egress.thread_local_only_read(desk.p.engine, CHAT) is (None if not runs else False)
    out = await _woken(desk, goal.id)
    if runs:
        assert out.get("session_id"), out
        assert desk.asked[-1].get("local_only") is not True
        return
    assert out.get("refused") is True and not out.get("session_id"), out
    assert desk.asked == [] and _runs(desk.p, goal.id) == []
    assert [(r["outcome"], r["reason"]) for r in desk.told] == [("Needs you", UNREAD)], desk.told


async def test_a_rehearsal_does_not_run_either_when_the_switch_cannot_be_read(desk, monkeypatch):
    goal = await _goal(desk.p)
    _the_read_fails(monkeypatch)
    out = await desk.p.goal_engine.run_iteration(goal.id, rehearsal="rehearsal_h12")
    assert out.get("refused") is True and "could not be read" in out["reason"], out
    assert desk.asked == []


def test_the_words_are_in_the_canon():
    from pathlib import Path

    vocab = (Path(__file__).resolve().parents[1] / "VOCABULARY.md").read_text(encoding="utf-8")
    assert UNREAD in vocab


async def test_a_goal_made_inside_local_only_work_runs_local_only_when_the_switch_cannot_be_read(desk, monkeypatch):
    goal = await _goal(desk.p)
    with session_scope(desk.p.engine) as db:
        from iron_jarvis.goals.models import GoalContractRecord

        row = db.get(GoalContractRecord, goal.id)
        row.local_only = True
        db.add(row)
        db.commit()
    _the_read_fails(monkeypatch)
    out = await _woken(desk, goal.id)
    assert out.get("session_id"), out
    assert desk.asked[-1].get("local_only") is True
