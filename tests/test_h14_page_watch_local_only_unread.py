"""H-14 (a fix of 08-c's review 3 and H-12): a goal NEVER has its web page
read when whether its chat is Local only cannot be read.

The page watcher read the chat's switch through ``egress.thread_local_only``,
which answers "not Local only" when the read fails: so when a goal's chat was
Local only and that one read failed, the goal's watched page was fetched from
the internet (H-12 closed this for the goal's TRY, not for the watcher). Now
the watcher reads it FAIL CLOSED (``egress.thread_local_only_read``, through
``wake.kept_home``): a read that fails means the page is NOT read this round,
no baseline is changed, nothing is recorded as changed, and the goal's card
says why in plain words. Once the switch reads again (and is off), the page
is read at the next look and a change made meanwhile wakes the goal once (it
was not swallowed as a new baseline). No door sets a page while the switch
cannot be read, in its own words (never "a goal kept on this computer").

Through the real daemon (``create_app``), the real waker and the real goal
routes; the page is read through an injected reader (no network); time
through the waker's injected clock. The read fails inside the real reader: a
saved chat setup that cannot be parsed (H-12's own unreadable case), so the
old reader (``thread_local_only``) answers "not Local only" for the very
same chat.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.goals.models import GoalContractRecord, PageWatchRecord
from iron_jarvis.providers import egress

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-h14-page"
PAGE = "https://example.org/prices"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
#: A saved setup that cannot be parsed: the switch cannot be read.
UNREADABLE = "{not json"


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

    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = "Updated the sheet."
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    yield SimpleNamespace(app=app, p=p, clock=clock)
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


class _Pages:
    """The injected reader: what the page says now, and every read."""

    def __init__(self) -> None:
        self.text = ("Prices", "Widget $10\nGadget $12")
        self.reads: list[str] = []

    def __call__(self, url: str) -> tuple[str, str]:
        self.reads.append(url)
        return self.text


def _setup(p, saved: str) -> None:
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, CHAT)
        row.setup_json = saved
        db.add(row)
        db.commit()


def _tries(p, goal_id: str) -> list:
    with session_scope(p.engine) as db:
        return list(db.exec(select(Session.id).where(Session.origin == f"goal:{goal_id}")))


def _page_row(p) -> tuple[str, object]:
    with session_scope(p.engine) as db:
        row = db.exec(select(PageWatchRecord).where(PageWatchRecord.url == W.page_key(PAGE))).first()
        return str(row.last_hash or ""), row.last_checked_at


def _seen(p, goal_id: str) -> dict:
    with session_scope(p.engine) as db:
        return dict(db.get(GoalContractRecord, goal_id).decoded_wake_state().get(W.PAGE_SEEN_KEY) or {})


async def _goal(p):
    return await p.goal_engine.create_goal(
        name="prices", contract_text="Keep my price sheet in step with the supplier's page.",
        budget={"max_dollars": 5}, chat_thread_id=CHAT, origin="chat",
        wake_on=[{"kind": "page_changed", "url": PAGE}],
    )


async def test_a_goal_whose_chats_switch_cannot_be_read_has_its_page_unread_and_says_why(desk):
    p, clock = desk.p, desk.clock
    pages = _Pages()
    goal = await _goal(p)
    waker = W.GoalWaker(p, reader=pages)
    try:
        await waker.refresh()
        # The control: its chat reads as not Local only, so its first reading
        # is taken (the baseline).
        out = await waker.tick()
        assert out["read"] == [PAGE] and pages.reads == [PAGE], out
        baseline, checked = _page_row(p)
        seen = _seen(p, goal.id)
        assert baseline and seen

        # The page changes, and its chat's switch cannot be read.
        pages.text = ("Prices", "Widget $11\nGadget $12")
        _setup(p, UNREADABLE)
        assert egress.thread_local_only(p.engine, CHAT) is False, "the old reader: 'not Local only'"
        assert egress.thread_local_only_read(p.engine, CHAT) is None
        clock[0] = T0 + timedelta(seconds=W.PAGE_INTERVAL_S + 1)
        out = await waker.tick()
        await waker.settle()
        assert pages.reads == [PAGE], "the page was fetched while its chat's Local only could not be read"
        assert out["read"] == [] and out["changed"] == [], out
        assert W.watched_pages(p.engine) == {}
        assert waker._next_due() is None, "nothing is due: no look is spent on a page it may not read"
        # No baseline changed, nothing recorded as changed, no try.
        assert _page_row(p) == (baseline, checked)
        assert _seen(p, goal.id) == seen
        assert _tries(p, goal.id) == []
        # Its card says why it did not look, in plain words.
        view = TestClient(desk.app).get(f"/goals/{goal.id}").json()["goal"]["wake"]
        assert view["page_problem"] == W.LOCAL_ONLY_PAGE_UNREAD_HELD_WORDS, view

        # The switch reads again (off): the page is read at the next look, and
        # the change made meanwhile wakes the goal once.
        _setup(p, "{}")
        clock[0] = T0 + timedelta(seconds=2 * W.PAGE_INTERVAL_S + 2)
        out = await waker.tick()
        await waker.settle()
        assert out["read"] == [PAGE] and out["changed"] == [PAGE], out
        assert len(_tries(p, goal.id)) == 1
        view = TestClient(desk.app).get(f"/goals/{goal.id}").json()["goal"]["wake"]
        assert view.get("page_problem", "") == ""
    finally:
        await waker.stop()


async def test_no_door_sets_a_page_while_the_chats_switch_cannot_be_read_and_says_so_in_its_own_words(desk):
    from iron_jarvis.settings.records_history import _change_contract_wake

    p = desk.p
    goal = await p.goal_engine.create_goal(
        name="prices", contract_text="Keep my price sheet current.", budget={"max_dollars": 5},
        chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "webhook"}],
    )
    _setup(p, UNREADABLE)
    words = W.LOCAL_ONLY_PAGE_UNREAD_WORDS
    # The store (every door, under its lock) …
    with pytest.raises(ValueError) as refused:
        p.goal_engine.store.set_wake(goal.id, [{"kind": "page_changed", "url": PAGE}])
    assert str(refused.value) == words
    # … goal_update from chat …
    res = await _change_contract_wake(SimpleNamespace(platform=p), p.goal_engine, goal.id, {"name": "prices"},
                                      {"watch_page": PAGE})
    assert not res.ok and words in res.error, res
    assert p.goal_engine.store.get(goal.id).decoded_wake()["on"] == [{"kind": "webhook"}]
    # … and a new goal from that chat.
    with pytest.raises(ValueError) as refused:
        await _goal(p)
    assert str(refused.value) == words
    # The control: a kind that reads no page is still set.
    p.goal_engine.store.set_wake(goal.id, [{"kind": "webhook", "match": "orders"}])


def test_the_words_are_in_the_canon():
    from pathlib import Path

    vocab = (Path(__file__).resolve().parents[1] / "VOCABULARY.md").read_text(encoding="utf-8")
    assert W.LOCAL_ONLY_PAGE_UNREAD_HELD_WORDS in vocab
    assert W.LOCAL_ONLY_PAGE_UNREAD_WORDS in vocab
    # json-safe: the card carries the line as it is.
    assert json.loads(json.dumps(W.LOCAL_ONLY_PAGE_UNREAD_HELD_WORDS)) == W.LOCAL_ONLY_PAGE_UNREAD_HELD_WORDS
