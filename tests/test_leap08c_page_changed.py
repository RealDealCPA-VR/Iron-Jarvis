"""Leap 08-c (D-08.2): a watcher on a web page wakes a goal when the page's
text changes, and an unchanged page produces no run and no notice.

The release's own "done when": "a changed test page wakes the goal once, and
an unchanged one produces no run and no notice". Through the real daemon
(``create_app``), the real goal waker and start hub and the real engine; the
page is read through an injected reader (no network) and time through the
waker's injected clock. Pinned:

* the first reading is the baseline and wakes nothing; the same text (even
  re-spaced) wakes nothing, and writes no report and no notice; a changed
  text sends ONE ``page_changed`` start and the goal tries once; reading
  that changed text again wakes nothing more; a restart keeps the reading,
  so a change made while closed is seen at the next reading;
* a page is read at most every 15 minutes, and only while an active goal
  watches it: a paused goal's page is not read; the waker's loop exists only
  while an active goal watches a page;
* a page that cannot be read says so on the goal's card and wakes nothing;
* ``read_public_page`` (web_fetch's vetted reading) refuses a private
  address before any request, an HTTP failure and a page that is not text.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals import wake as W
from iron_jarvis.goals.engine import GOAL_ITERATION_REFUSED
from iron_jarvis.tools.webfetch import PageNotRead, read_public_page

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CHAT = "thread-leap08c-page"
PAGE = "https://example.org/prices"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=CHAT, title="Prices", messages_json="[]", setup_json="{}"))
        db.commit()
    clock = [T0]
    W.set_clock(lambda: clock[0])
    yield app, p, clock
    W.set_clock(None)
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


class _Pages:
    """The injected reader: what each address says now, and every read."""

    def __init__(self) -> None:
        self.text = {PAGE: ("Prices", "Widget  $10\nGadget $12")}
        self.reads: list[str] = []
        self.fail = ""

    def __call__(self, url: str) -> tuple[str, str]:
        self.reads.append(url)
        if self.fail:
            raise PageNotRead(self.fail)
        return self.text[url]


def _completing_run(p):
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

    return run_session


def _tries(p, goal_id):
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(Session).where(Session.origin == f"goal:{goal_id}")))
        for r in rows:
            db.expunge(r)
    return sorted(rows, key=lambda r: r.created_at)


def _reports(p):
    with session_scope(p.engine) as db:
        msgs = json.loads(db.get(ChatThreadRecord, CHAT).messages_json or "[]")
    return [m for m in msgs if isinstance(m, dict) and m.get("reportFrom")]


async def _goal(p, **kw):
    return await p.goal_engine.create_goal(
        name="prices", contract_text="Keep my price sheet in step with the supplier's page.",
        budget={"max_dollars": 5}, chat_thread_id=CHAT, origin="chat",
        wake_on=[{"kind": "page_changed", "url": PAGE}], **kw,
    )


async def test_a_changed_page_wakes_the_goal_once_and_an_unchanged_one_does_nothing(desk, monkeypatch):
    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    sent: list = []
    monkeypatch.setattr(p.notifier, "notify", lambda *a, **k: sent.append((a, k)) or {})
    pages = _Pages()
    goal = await _goal(p)
    waker = W.GoalWaker(p, reader=pages)
    await waker.refresh()
    assert waker.armed_kinds() == {"page_changed"}

    out = await waker.tick()
    await waker.settle()
    assert out["read"] == [PAGE] and out["changed"] == [], "the first reading is the baseline"
    assert _tries(p, goal.id) == []

    clock[0] = T0 + timedelta(seconds=60)
    out = await waker.tick()
    assert out["read"] == [] and pages.reads == [PAGE], "read at most every 15 minutes"

    # The same text, spaced differently: no run, no report, no notice.
    pages.text[PAGE] = ("Prices", "Widget $10   Gadget $12 ")
    clock[0] = T0 + timedelta(seconds=W.PAGE_INTERVAL_S + 1)
    out = await waker.tick()
    await waker.settle()
    assert out["read"] == [PAGE] and out["changed"] == []
    assert _tries(p, goal.id) == [] and _reports(p) == [] and sent == []
    assert [e for e in p.event_bus.history if str(e.type).startswith("goal.iteration")] == []

    # A changed page wakes the goal once.
    pages.text[PAGE] = ("Prices", "Widget $11\nGadget $12")
    clock[0] = T0 + timedelta(seconds=2 * W.PAGE_INTERVAL_S + 2)
    out = await waker.tick()
    await waker.settle()
    assert out["changed"] == [PAGE]
    tries = _tries(p, goal.id)
    assert len(tries) == 1
    assert "This try started because the web page example.org/prices changed." in tries[0].task
    assert tries[0].trust == "low" and "a web page" in tries[0].trust_reason

    # Reading the changed text again wakes nothing more.
    clock[0] = T0 + timedelta(seconds=3 * W.PAGE_INTERVAL_S + 3)
    out = await waker.tick()
    await waker.settle()
    assert out["read"] == [PAGE] and out["changed"] == [] and len(_tries(p, goal.id)) == 1
    assert _events_refused(p, goal.id) == []
    view = TestClient(app).get(f"/goals/{goal.id}").json()["goal"]["wake"]
    assert view["counts_words"] == "Woke 1 time, ran 1."

    # A restart keeps the page's reading: a change made while Iron Jarvis was
    # closed is seen at the next reading by the new waker (never a new
    # baseline), and wakes the goal once.
    await waker.stop()
    pages.text[PAGE] = ("Prices", "Widget $12\nGadget $12")
    again = W.GoalWaker(p, reader=pages)
    try:
        await again.refresh()
        clock[0] = T0 + timedelta(seconds=5 * W.PAGE_INTERVAL_S)
        out = await again.tick()
        await again.settle()
        assert out["changed"] == [PAGE] and len(_tries(p, goal.id)) == 2
    finally:
        await again.stop()


def _events_refused(p, goal_id):
    return [e for e in p.event_bus.history if e.type == GOAL_ITERATION_REFUSED and e.payload.get("goal_id") == goal_id]


async def _until_asleep(waker):
    """Until the waker's loop waits on its event (the event has a waiter).
    Polls a condition, bounded; never measures time."""
    for _ in range(2000):
        event = waker._wake
        if event is not None and getattr(event, "_waiters", None) and waker.loop_running():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the waker's loop never went to sleep")


async def test_a_paused_goals_page_is_not_read_and_the_loop_runs_only_while_one_watches(desk, monkeypatch):
    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    pages = _Pages()
    waker = W.GoalWaker(p, reader=pages)
    waker.start(asyncio.get_running_loop())
    try:
        await waker.settle()
        assert not waker.loop_running(), "no goal watches a page: no loop"
        goal = await _goal(p)
        await waker.settle()
        assert waker.loop_running(), "an active goal watches a page: the loop runs"
        task = waker._task
        # Its first look reads the baseline, then the loop goes to sleep until
        # the next look is due (15 minutes on the injected clock: its longest
        # sleep, 600 s). The pause must wake it, never leave it asleep.
        await _until_asleep(waker)
        assert pages.reads == [PAGE]
        p.goal_engine.store.transition(goal.id, "paused")
        await waker.settle()
        # The loop is woken and ends (never left asleep for its next look).
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=20)
        assert not waker.loop_running(), "paused: the loop ends"
        before = list(pages.reads)
        clock[0] = T0 + timedelta(days=1)
        out = await waker.tick()
        assert out["read"] == [] and pages.reads == before, "a paused goal's page is not read"
    finally:
        await waker.stop()


async def test_a_page_that_cannot_be_read_says_so_and_wakes_nothing(desk, monkeypatch):
    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    pages = _Pages()
    goal = await _goal(p)
    waker = W.GoalWaker(p, reader=pages)
    await waker.refresh()
    await waker.tick()  # the baseline
    pages.fail = "the site answered HTTP 503"
    clock[0] = T0 + timedelta(seconds=W.PAGE_INTERVAL_S + 1)
    out = await waker.tick()
    await waker.settle()
    assert out["read"] == [PAGE] and out["changed"] == [] and _tries(p, goal.id) == []
    view = TestClient(app).get(f"/goals/{goal.id}").json()["goal"]["wake"]
    assert view["page_problem"] == "The watcher could not read example.org/prices last time: the site answered HTTP 503."
    # Read again (the same text as the baseline): no change, and the line goes.
    pages.fail = ""
    clock[0] = T0 + timedelta(seconds=2 * W.PAGE_INTERVAL_S + 2)
    out = await waker.tick()
    await waker.settle()
    assert out["changed"] == [] and _tries(p, goal.id) == []
    assert TestClient(app).get(f"/goals/{goal.id}").json()["goal"]["wake"]["page_problem"] == ""


class _Resp:
    def __init__(self, url, status=200, ctype="text/html", text="<title>T</title><p>Hello</p>"):
        self.url, self.status_code, self.text = url, status, text
        self.headers = {"content-type": ctype}


def test_read_public_page_is_web_fetchs_reading():
    calls: list[str] = []

    def boom(url):
        calls.append(url)
        raise AssertionError("no request to a private address")

    with pytest.raises(PageNotRead, match="public web page"):
        read_public_page("http://127.0.0.1/admin", http_get=boom)
    with pytest.raises(PageNotRead, match="public web page"):
        read_public_page("file:///C:/secret.txt", http_get=boom)
    assert calls == []
    with pytest.raises(PageNotRead, match="public web page"):
        read_public_page(PAGE, http_get=lambda u: _Resp("http://10.0.0.5/"))  # a redirect inward
    with pytest.raises(PageNotRead, match="HTTP 500"):
        read_public_page(PAGE, http_get=lambda u: _Resp(u, status=500))
    with pytest.raises(PageNotRead, match="not text"):
        read_public_page(PAGE, http_get=lambda u: _Resp(u, ctype="application/pdf"))
    final, title, text = read_public_page(PAGE, http_get=lambda u: _Resp(u))
    assert (final, title) == (PAGE, "T") and "Hello" in text
