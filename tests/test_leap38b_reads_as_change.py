"""Next leaps 38-b (R4.41): Ctrl K does a simple request in the box.

The search box offers "Do it here" under "Ask Iron Jarvis" only when the
words read as a CHANGE (``GET /chat/reads-as-change``,
``chat_turn.reads_as_change``). Pinned here, through the REAL app factory:

* a change to a setting ("turn on dark mode") and to a record ("pause the
  backup schedule") read as a change;
* a question, a record named with no verb ("schedules", a search for the
  page), a word that only looks ("show my schedules") and plain words do not;
* the answer follows the stream lane's own matcher: a writer it would arm,
  never a reader (a question about schedules arms ``schedule_list`` only);
* never a page's tools (on Schedules every word would read as a change);
* words longer than a simple request, a matcher fault and a late answer read
  as no; the matcher runs off the event loop.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings.trigger import asks_for_change

@pytest.fixture
def env(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.scheduler.add_task("backup", "0 9 * * 1", kind="event", payload={"type": "x"})
    client = TestClient(app)
    return SimpleNamespace(app=app, platform=platform, client=client, d=SimpleNamespace(platform=platform))


def _ask(env, q: str) -> dict:
    r = env.client.get("/chat/reads-as-change", params={"q": q})
    assert r.status_code == 200, r.text
    return r.json()


CHANGES = [
    "turn on dark mode",
    "switch to light theme",
    "pause the backup schedule",
    "delete the backup schedule",
]
NOT_CHANGES = [
    "",
    "   ",
    "what theme am I using?",
    "what schedules do I have?",
    "schedules",
    "backup schedule",
    "show my schedules",
    "dark mode",
    "what does this page mean?",
    "hello there",
]


@pytest.mark.parametrize("q", CHANGES)
def test_a_change_reads_as_a_change(env, q):
    assert _ask(env, q) == {"change": True}


@pytest.mark.parametrize("q", NOT_CHANGES)
def test_a_question_a_search_or_plain_words_do_not(env, q):
    assert _ask(env, q) == {"change": False}


@pytest.mark.parametrize("q", ["should I pause the backup schedule?", "did the backup schedule run?"])
def test_a_question_that_arms_a_reader_is_not_a_change(env, q):
    # The stream lane's matcher arms only the READER for these questions,
    # though each holds a verb that asks for a change; the box never offers
    # to carry out a read.
    names = CT.settings_ask_tools(env.d, q, [], [])
    assert names == ["schedule_list"], names
    assert asks_for_change(q) is True
    assert CT.reads_as_change(env.d, q) is False
    assert _ask(env, q) == {"change": False}


def test_a_polite_request_shaped_as_a_question_is_a_change(env):
    assert _ask(env, "can you pause the backup schedule?") == {"change": True}


def test_a_record_named_without_a_verb_is_not_a_change_though_the_lane_arms_writers(env):
    # "schedules" alone arms schedule_update in a chat turn (shown, never
    # granted); typed in the search box it is a search for the page.
    names = CT.settings_ask_tools(env.d, "schedules", [], [])
    assert "schedule_update" in names, names
    assert asks_for_change("schedules") is False
    assert CT.reads_as_change(env.d, "schedules") is False
    assert asks_for_change("pause the backup schedule") is True
    assert CT.reads_as_change(env.d, "pause the backup schedule") is True


def test_the_verdict_never_takes_a_pages_tools(env, monkeypatch):
    seen: list[dict] = []
    real = CT.settings_ask_tools

    def spy(d, text, armed, ask_armed, **kw):
        seen.append(kw)
        return real(d, text, armed, ask_armed, **kw)

    monkeypatch.setattr(CT, "settings_ask_tools", spy)
    assert CT.reads_as_change(env.d, "pause the backup schedule") is True
    assert seen and all("page_path" not in kw for kw in seen), seen
    # The route takes no page either.
    assert _ask(env, "pause the backup schedule") == {"change": True}
    r = env.client.get("/chat/reads-as-change", params={"q": "stop it", "path": "/schedules"})
    assert r.json() == {"change": False}


def test_words_longer_than_a_simple_request_are_not_offered(env, monkeypatch):
    long = "turn on dark mode " + "and please also " * 30
    assert len(long) > CT.READS_AS_CHANGE_CHARS
    assert CT.reads_as_change(env.d, long) is False
    assert _ask(env, long) == {"change": False}
    # The route answers no without starting the matcher at all.
    called: list[str] = []
    monkeypatch.setattr(CT, "reads_as_change", lambda d, text: called.append(text) or True)
    assert _ask(env, long) == {"change": False}
    assert called == []
    # At the bound it still reads.
    edge = "turn on dark mode".ljust(CT.READS_AS_CHANGE_CHARS)
    assert CT.reads_as_change(env.d, edge) is True


def test_a_matcher_fault_reads_as_no(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("matcher fault")

    monkeypatch.setattr(CT, "settings_ask_tools", boom)
    assert CT.reads_as_change(env.d, "pause the backup schedule") is False
    monkeypatch.setattr(CT, "reads_as_change", boom)
    assert _ask(env, "turn on dark mode") == {"change": False}


def test_the_matcher_runs_off_the_loop_and_a_late_answer_is_no(env, monkeypatch):
    where: list[bool] = []
    real = CT.reads_as_change

    def spy(d, text):
        # Off the loop = no event loop runs in this thread.
        try:
            asyncio.get_running_loop()
            where.append(True)
        except RuntimeError:
            where.append(False)
        return real(d, text)

    monkeypatch.setattr(CT, "reads_as_change", spy)
    assert _ask(env, "turn on dark mode") == {"change": True}
    assert where == [False], where

    async def late(fut, timeout):
        fut.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", late)
    assert _ask(env, "turn on dark mode") == {"change": False}


class _ClockLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock the test moves (``loop.time()`` is what
    ``asyncio.wait_for`` schedules its cap on). Nothing here waits on the
    wall clock: the loop is only ever turned while a step is ready."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0

    def time(self) -> float:
        return self.now


def test_the_matchers_wait_is_capped_at_two_seconds_on_an_injected_clock(env, monkeypatch):
    """H-19: the route gives the matcher ``READS_AS_CHANGE_WAIT_S`` (2 s) and
    no longer. A matcher that never answers: at 1.9 s on the loop's own
    clock the answer is still waited for; at 2 s it is no. (1.9, not 1.99:
    the loop runs what is due within its clock's resolution, 15.6 ms on
    Windows.) MUTATION (red):
    drop the ``asyncio.wait_for`` cap (await the thread alone) or change the
    2.0 -> the route is still waiting at 2 s."""
    import threading

    assert CT.READS_AS_CHANGE_WAIT_S == 2.0
    release = threading.Event()
    entered = threading.Event()

    def never(d, text):
        entered.set()
        release.wait(60)  # a worker held until the test lets it go
        return True

    monkeypatch.setattr(CT, "reads_as_change", never)
    (route,) = [r for r in env.app.routes if getattr(r, "path", "") == "/chat/reads-as-change"]
    loop = _ClockLoop()

    async def turn() -> None:
        for _ in range(20):
            await asyncio.sleep(0)  # a turn of the loop, not a wait: the clock is ours

    async def main() -> tuple[bool, bool, dict]:
        task = asyncio.ensure_future(route.endpoint(q="turn on dark mode"))
        await turn()
        assert await asyncio.to_thread(entered.wait, 30), "the matcher was asked"
        loop.now = 1.9
        await turn()
        waiting_at_19 = not task.done()
        loop.now = 2.0
        await turn()
        done_at_2 = task.done()
        answer = task.result() if done_at_2 else {}
        release.set()
        if not done_at_2:
            answer = await task
        return waiting_at_19, done_at_2, answer

    try:
        waiting_at_19, done_at_2, answer = loop.run_until_complete(main())
    finally:
        release.set()
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
    assert waiting_at_19, "the cap ran out before 2 s"
    assert done_at_2, "still waiting for the matcher at 2 s"
    assert answer == {"change": False}


def test_a_run_verb_reads_the_saved_workflows_like_the_lane(env, monkeypatch):
    from iron_jarvis.settings import records

    asked: list[str] = []
    monkeypatch.setattr(records, "saved_workflow_names", lambda p: asked.append("read") or ["triage"])
    CT.reads_as_change(env.d, "run triage now")
    assert asked == ["read"]
    asked.clear()
    CT.reads_as_change(env.d, "pause the backup schedule")
    assert asked == []
