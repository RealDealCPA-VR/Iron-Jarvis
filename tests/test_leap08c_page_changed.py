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


async def test_settle_waits_for_cross_thread_refresh_started_by_create_goal(desk, monkeypatch):
    """v1.788.1: create_goal runs store.create on a worker thread, so
    note_changed queues refresh() cross-thread; settle() must wait for that
    refresh even when _waking_goals is slow on a busy Linux runner."""
    import time

    _app, p, _clock = desk
    real_wg = W._waking_goals

    def slow_wg(eng):
        time.sleep(0.05)
        return real_wg(eng)

    monkeypatch.setattr(W, "_waking_goals", slow_wg)
    pages = _Pages()
    waker = W.GoalWaker(p, reader=pages)
    waker.start(asyncio.get_running_loop())
    try:
        await waker.settle()
        assert not waker.loop_running()
        await _goal(p)
        await waker.settle()
        assert waker.loop_running(), "settle() returned before cross-thread refresh armed the loop"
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
    with pytest.raises(PageNotRead, match="not a page of text"):
        read_public_page(PAGE, http_get=lambda u: _Resp(u, ctype="application/pdf"))
    final, title, text = read_public_page(PAGE, http_get=lambda u: _Resp(u))
    assert (final, title) == (PAGE, "T") and "Hello" in text


def _raises(exc):
    def get(url):
        raise exc

    return get


def test_a_page_that_did_not_answer_is_said_in_plain_words():
    """Review (G8): the card's line never shows an exception's class name, an
    address class or an address."""
    import httpx

    from iron_jarvis.tools.webfetch import FetchRefused

    for exc, words in (
        (OSError("could not resolve host 'example.org': [Errno 11001] getaddrinfo failed"),
         "its address could not be found (is this computer online?)"),
        (httpx.ConnectTimeout("timed out"), "the site did not answer in time"),
        (httpx.ReadTimeout("timed out"), "the site did not answer in time"),
        (TimeoutError("timed out"), "the site did not answer in time"),
        (httpx.ConnectError("[WinError 10061]"), "the site could not be reached (is this computer online?)"),
        (ConnectionRefusedError(10061, "refused"), "the site refused the connection"),
        (httpx.TooManyRedirects("more than 5 redirects"), "the page sent it on to other pages too many times"),
        (httpx.RemoteProtocolError("peer closed"), "the site broke off its answer"),
        (RuntimeError("boom"), "the page could not be read"),
        (FetchRefused("host 'example.org' resolves to 10.0.0.5, which is private/loopback/link-local "
                      "(not publicly routable)", PAGE, 0),
         "only a public web page can be read: its address is on this computer or a private network, "
         "not on the public web"),
    ):
        with pytest.raises(PageNotRead) as got:
            read_public_page(PAGE, http_get=_raises(exc))
        assert got.value.words == words, (type(exc).__name__, got.value.words)
    with pytest.raises(PageNotRead) as got:
        read_public_page("file:///C:/notes.txt")
    assert got.value.words == "only a public web page can be read: its address must start with https:// or http://"


@pytest.mark.parametrize("exc, words", [
    (OSError("could not resolve host 'example.org': [Errno 11001] getaddrinfo failed"),
     "its address could not be found (is this computer online?)"),
    ("timeout", "the site did not answer in time"),
])
async def test_the_cards_line_for_a_page_that_did_not_answer_is_plain(desk, monkeypatch, exc, words):
    """Review (G8): read through ``read_public_page`` as the daemon reads a
    page (an offline computer, a site that times out), the goal's card says
    why in a person's words."""
    import httpx

    app, p, clock = desk
    if exc == "timeout":
        exc = httpx.ConnectTimeout("timed out")
    goal = await _goal(p)
    waker = W.GoalWaker(p, reader=lambda url: read_public_page(url, http_get=_raises(exc))[1:])
    await waker.refresh()
    out = await waker.tick()
    assert out["read"] == [PAGE] and out["changed"] == []
    line = TestClient(app).get(f"/goals/{goal.id}").json()["goal"]["wake"]["page_problem"]
    assert line == f"The watcher could not read example.org/prices last time: {words}."
    assert type(exc).__name__ not in line
    await waker.stop()


async def test_a_goal_that_starts_watching_a_page_starts_from_its_own_first_reading(desk, monkeypatch):
    """Review: the page's row is shared and outlives the goals that watched
    it, so a goal made later woke at once on a change from before it
    existed. Each goal now starts from its own first reading."""
    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    pages = _Pages()
    a = await _goal(p)
    waker = W.GoalWaker(p, reader=pages)
    await waker.refresh()
    await waker.tick()  # a's baseline
    await waker.settle()

    async def another(name):
        return await p.goal_engine.create_goal(
            name=name, contract_text="Tell me when the gadget is cheaper.", budget={"max_dollars": 5},
            chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "page_changed", "url": PAGE}],
        )

    # The page changes; b starts watching it while a still does: the change
    # wakes a, never b (b's first reading is where b starts).
    pages.text[PAGE] = ("Prices", "Widget $11\nGadget $12")
    b = await another("gadget")
    await waker.refresh()
    clock[0] = T0 + timedelta(seconds=W.PAGE_INTERVAL_S + 1)
    out = await waker.tick()
    await waker.settle()
    assert out["changed"] == [PAGE]
    assert len(_tries(p, a.id)) == 1 and _tries(p, b.id) == []

    # a and b stop; the page changes; a month later c starts watching it:
    # its first reading wakes nothing.
    await p.goal_engine.stop_goal(a.id)
    await p.goal_engine.stop_goal(b.id)
    pages.text[PAGE] = ("Prices", "Widget $9\nGadget $12")
    clock[0] = T0 + timedelta(days=30)
    c = await another("widget")
    await waker.refresh()
    out = await waker.tick()
    await waker.settle()
    assert out["read"] == [PAGE] and out["changed"] == [] and _tries(p, c.id) == []
    # A later change wakes c, once.
    pages.text[PAGE] = ("Prices", "Widget $8\nGadget $12")
    clock[0] += timedelta(seconds=W.PAGE_INTERVAL_S + 1)
    out = await waker.tick()
    await waker.settle()
    assert out["changed"] == [PAGE] and len(_tries(p, c.id)) == 1
    assert len(_tries(p, a.id)) == 1 and _tries(p, b.id) == []

    # c stops watching the page and watches it again later: a new first
    # reading, so a change made between wakes nothing.
    p.goal_engine.store.set_wake(c.id, [])
    pages.text[PAGE] = ("Prices", "Widget $7\nGadget $12")
    p.goal_engine.store.set_wake(c.id, [{"kind": "page_changed", "url": PAGE}])
    await waker.refresh()
    clock[0] += timedelta(seconds=W.PAGE_INTERVAL_S + 1)
    out = await waker.tick()
    await waker.settle()
    assert out["changed"] == [] and len(_tries(p, c.id)) == 1
    await waker.stop()


CHAIRS = "https://example.org/chairs"


async def _waiting_goal(p, url=CHAIRS):
    """A goal made in chat that waits to be kept ("Ready to rehearse",
    D-06.1: how a goal made in chat starts by default)."""
    return await p.goal_engine.create_goal(
        name="chairs", contract_text="Tell me when the blue chair is under $100.", budget={"max_dollars": 5},
        chat_thread_id=CHAT, origin="chat", wake_on=[{"kind": "page_changed", "url": url}], mode="rehearse_first",
    )


async def _until(cond, what):
    """Until ``cond()`` holds: a bounded poll of a condition (a write made off
    the loop tells the waker across threads), never a measure of time."""
    for _ in range(1000):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(what)


async def test_a_page_is_read_only_while_a_kept_goal_watches_it(desk, monkeypatch):
    """Review: a goal that waits to be kept never has its page read, even
    while another (kept) goal keeps the waker's loop running; kept, its page
    is read from the next look."""
    from iron_jarvis.tools import rehearse_first as RF

    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    pages = _Pages()
    pages.text[CHAIRS] = ("Chairs", "Blue chair $120")
    await _goal(p)  # kept (live), watches PAGE
    waiting = await _waiting_goal(p)
    waker = W.GoalWaker(p, reader=pages)
    try:
        await waker.refresh()
        out = await waker.tick()
        await waker.settle()
        assert out["read"] == [PAGE] and pages.reads == [PAGE], "a goal that waits to be kept: its page is not read"
        assert list(W.watched_pages(p.engine)) == [PAGE]
        clock[0] = T0 + timedelta(days=1)
        out = await waker.tick()
        await waker.settle()
        assert CHAIRS not in out["read"] and CHAIRS not in pages.reads, "still waiting: still not read"
        # Kept (the mode Keep it without rehearsing writes): read from its next look.
        RF.set_mode(p.engine, "goal", waiting.id, RF.LIVE)
        clock[0] = T0 + timedelta(days=1, seconds=60)
        out = await waker.tick()
        await waker.settle()
        assert out["read"] == [CHAIRS] and pages.reads.count(CHAIRS) == 1
        assert _tries(p, waiting.id) == [], "its first reading is its baseline"
    finally:
        await waker.stop()


async def _keep_without_rehearsing(p, goal):
    from iron_jarvis.tools import rehearse_first as RF

    went = await RF.go_live(p, "goal", goal.id)  # POST /rehearsals/live's door
    assert went["ok"] and went["previous"] == RF.FIRST, went


async def _keep_on_its_rehearsal(p, goal):
    from types import SimpleNamespace

    from iron_jarvis.tools import rehearse_first as RF

    row = p.goal_engine.store.get(goal.id)
    rec = SimpleNamespace(subject_kind="goal", subject_id=goal.id, subject_shape=RF.subject_shape("goal", row))
    got = await asyncio.to_thread(RF.keep_subject, p.engine, rec, W.now())  # Keep it on its report
    assert got == {"status": "ok", "previous": RF.FIRST}, got


@pytest.mark.parametrize("keep", [_keep_without_rehearsing, _keep_on_its_rehearsal])
async def test_keeping_a_goal_that_watches_a_page_arms_the_waker_by_itself(desk, monkeypatch, keep):
    """Review: the mode's own notice (``rehearse_first._goal_changed``) is
    what tells the waker a kept goal now wakes: nothing else refreshes it
    here (a first try that started is held in its run, so its end tells
    nothing yet)."""
    app, p, clock = desk
    gate = asyncio.Event()
    done = _completing_run(p)

    async def run_session(session_id, **kw):
        await gate.wait()
        return await done(session_id, **kw)

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    pages = _Pages()
    pages.text[CHAIRS] = ("Chairs", "Blue chair $120")
    waker = W.GoalWaker(p, reader=pages)
    waker.start(asyncio.get_running_loop())
    goal = None
    try:
        goal = await _waiting_goal(p)
        await waker.settle()
        assert waker.armed_kinds() == set() and not waker.loop_running(), "waiting to be kept: nothing armed"
        await keep(p, goal)
        await _until(lambda: waker.armed_kinds() == {"page_changed"}, "kept: the waker was never told")
        await _until(waker.loop_running, "kept: the loop never started")
        assert all(t.status != SessionStatus.COMPLETED for t in _tries(p, goal.id)), "no try ended meanwhile"
    finally:
        gate.set()
        if goal is not None:
            await _until(lambda: goal.id not in p.goal_engine._iterating, "its first try never ended")
        await waker.stop()


async def _loop_waits(p, waker, *, passes):
    """Run the waker's real loop with a stand-in for its waits: every wait it
    asks for is recorded (no clock, no sleep), and the loop ends after
    ``passes`` waits."""
    waits: list[tuple[float, bool]] = []

    def sleeper(seconds, kicks):
        waits.append((round(seconds, 3), kicks))
        if len(waits) >= passes:
            waker._stopped = True

    waker._sleeper = sleeper
    waker.start(asyncio.get_running_loop())
    await waker.settle()
    task = waker._task
    if task is not None:
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)
    return waits


async def test_under_emergency_stop_the_loop_sleeps_its_longest_and_reads_nothing(desk, monkeypatch):
    """Review (G7): under Emergency stop the look read nothing but left the
    page due, so the loop looked again at once, hundreds of times a second."""
    app, p, clock = desk
    pages = _Pages()
    await _goal(p)
    first = W.GoalWaker(p, reader=pages)
    await first.refresh()
    await first.tick()  # the baseline
    await first.stop()
    assert pages.reads == [PAGE]
    p.config.autonomy_kill_switch = True
    clock[0] = T0 + timedelta(seconds=W.PAGE_INTERVAL_S + 1)  # the page is due
    looks: list[bool] = []
    waker = W.GoalWaker(p, reader=pages, on_tick=lambda ok, exc: looks.append(ok))
    try:
        waits = await _loop_waits(p, waker, passes=6)
    finally:
        p.config.autonomy_kill_switch = False
        await waker.stop()
    assert pages.reads == [PAGE], "nothing is read under Emergency stop"
    assert [s for s, kicks in waits if kicks] and all(s == W._MAX_SLEEP_S for s, kicks in waits if kicks), waits


async def test_the_loop_waits_at_least_its_floor_between_two_looks(desk, monkeypatch):
    """Review (G7): whatever is left due by a look that could not act on it
    (a case nobody foresaw), the loop waits ``_MIN_PASS_S`` before the next."""
    app, p, clock = desk
    await _goal(p)
    looks: list[bool] = []
    waker = W.GoalWaker(p, reader=_Pages(), on_tick=lambda ok, exc: looks.append(ok))

    async def nothing_done():
        return {"read": [], "changed": [], "held": []}

    monkeypatch.setattr(waker, "_next_due", lambda: W.now())  # always due
    monkeypatch.setattr(waker, "tick", nothing_done)
    try:
        waits = await _loop_waits(p, waker, passes=9)
    finally:
        await waker.stop()
    floors = [s for s, kicks in waits if not kicks]
    assert len(looks) >= 3, waits
    assert len(floors) >= len(looks) - 1, waits
    assert all(s == W._MIN_PASS_S for s in floors), waits


def _chat_local_only(p, on: bool) -> None:
    with session_scope(p.engine) as db:
        row = db.get(ChatThreadRecord, CHAT)
        row.setup_json = json.dumps({"local_only": True}) if on else "{}"
        db.add(row)
        db.commit()


async def test_a_goal_whose_chat_is_local_only_now_has_its_page_unread_and_none_can_be_set(desk, monkeypatch):
    """Review 3: a goal's tries run Local only while its chat is Local only
    NOW (switched on later, or held for an app it read), so its page is not
    read either, and no door sets a page for it; when the chat stops being
    Local only, the page is read again without a restart."""
    from types import SimpleNamespace

    from iron_jarvis.capability_search import task_step
    from iron_jarvis.providers.egress import local_only_scope
    from iron_jarvis.settings.records_history import _change_contract_wake

    app, p, clock = desk
    pages = _Pages()
    goal = await _goal(p)  # made while its chat is not Local only: allowed
    waker = W.GoalWaker(p, reader=pages)
    await waker.refresh()
    assert W.watched_pages(p.engine) == {PAGE: [goal.id]}

    _chat_local_only(p, True)
    await waker.refresh()
    # The loop's work still counts it (only the goal's own flag takes it out),
    # so the page is read again once the chat stops being Local only.
    assert waker._work is True
    out = await waker.tick()
    assert out["read"] == [] and pages.reads == [], "its chat is Local only now: the page is not read"
    assert W.watched_pages(p.engine) == {}
    client = TestClient(app)
    assert client.get(f"/goals/{goal.id}").json()["goal"]["wake"]["page_problem"] == W.LOCAL_ONLY_PAGE_HELD_WORDS

    # No door sets a page for it: the store (every door, under its lock) …
    with pytest.raises(ValueError, match="Local only"):
        p.goal_engine.store.set_wake(goal.id, [{"kind": "page_changed", "url": PAGE}])
    # … goal_update from chat …
    tool = SimpleNamespace(platform=p)
    res = await _change_contract_wake(tool, p.goal_engine, goal.id, {"name": "prices"}, {"watch_page": PAGE})
    assert not res.ok and "Local only" in res.error, res
    # … a new goal from that chat …
    with pytest.raises(ValueError, match="Local only"):
        await _goal(p)
    # … and POST /goals (a chat that is Local only now makes the goal Local
    # only there, H-1), before the understanding step spends a model call.
    calls: list = []

    async def understand(*a, **kw):
        calls.append(a)
        return None, None

    monkeypatch.setattr(task_step, "understand", understand)
    r = client.post("/goals", json={
        "contract_text": "Keep my price sheet current.", "budget": {"max_dollars": 1},
        "chat_thread_id": CHAT, "wake_on": [{"kind": "page_changed", "url": PAGE}],
    })
    assert r.status_code == 400 and r.json()["detail"] == W.LOCAL_ONLY_PAGE_WORDS, r.text
    assert calls == []

    # Its chat is not Local only any more: the page is read again at the next
    # look, with no restart and no change to the goal.
    _chat_local_only(p, False)
    out = await waker.tick()
    assert out["read"] == [PAGE] and pages.reads == [PAGE]
    assert client.get(f"/goals/{goal.id}").json()["goal"]["wake"].get("page_problem", "") == ""

    # goal_update from a Local only TURN (another chat's) sets no page either.
    p.goal_engine.store.set_wake(goal.id, [])
    with local_only_scope(True):
        res = await _change_contract_wake(tool, p.goal_engine, goal.id, {"name": "prices"}, {"watch_page": PAGE})
    assert not res.ok and "Local only" in res.error, res
    assert p.goal_engine.store.get(goal.id).decoded_wake()["on"] == []


async def test_a_page_start_wakes_only_a_goal_that_watches_that_address(desk, monkeypatch):
    """Review 3 (note): a page's start names the goals it is new to AND its
    address; a goal named by it that watches another address wakes nothing
    (``matches``, the second guard after the reading's own list)."""
    app, p, clock = desk
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    goal = await _goal(p)
    waker = W.GoalWaker(p, reader=_Pages())
    await waker.refresh()
    assert waker.armed_kinds() == {"page_changed"}
    try:
        other = "https://example.org/other"
        await p.start_hub.signal("page_changed", {"url": other, "site": W.site_words(other), "goals": [goal.id]})
        await waker.settle()
        assert _tries(p, goal.id) == [], "another address wakes nothing"
        await p.start_hub.signal("page_changed", {"url": PAGE, "site": W.site_words(PAGE), "goals": [goal.id]})
        await waker.settle()
        assert len(_tries(p, goal.id)) == 1
    finally:
        await waker.stop()
