"""17-b (build-out plan R3.22, idea 17): THE MORNING LINE REACHES YOU WHERE YOU ARE.

After a night whose review made suggestions and rang its ONE bell row, the
next chat reply on the dashboard carries ONE quiet line, "3 suggestions from
last night. Open Improvements" (``review_line`` {night, made, href}). Both
chat lanes carry the same key for the same turn (always present, null when
there is nothing to say), it shows once, never twice, never on a phone turn,
in the browser sidebar, a Build pane or a coding session, and only while the
bell row is unread: reading the bell row (``POST /improvements/night/seen``)
clears it. A night that did not ring (the bell switch off, the publish
failed), or whose suggestions were all answered, has no line.

The phone gets ONE message a night, the MORNING after (the first look after
the night's window closed, never during the night), the count only ("Iron
Jarvis has 3 suggestions from last night."), and only after the owner turned
on ``night_review_phone`` (D-17.3: off until then), to the destinations the
Notifications card names (never This PC or the in-app test log, and one
limited to chosen alerts only if it chose this one). No suggestion's words,
no agent's name and no reason ever leave by that path. Every destination
here is a stand-in: no test reaches a real phone channel.

``night_review_run`` (a card whenever it would run; none when that night
already ran, and then it runs nothing) runs the night's review now when
Iron Jarvis is idle, under the night's own budget, and is kept away from a
low-trust run (and so from another computer's task). One it stopped is
neither ended nor rung by the loop outside the window, and carries on when
asked again. ``suggestion_list`` with ``from_last_night`` lists what last
night's review made, each with why.

Through the real app factory, the real night review, the real chat lanes and
the real notifier; the model is a recording stand-in, time is an injected
clock (no sleep).
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

import iron_jarvis.daemon.chat_turn as CT
import iron_jarvis.daemon.routes.chat as chat_routes
from iron_jarvis.coach.models import CoachProposalRecord
from iron_jarvis.comm.channels import DesktopChannel, MockChannel, TelegramChannel
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import AgentType, EventRecord, Session, SessionStatus
from iron_jarvis.core.trust import LOW_TRUST_DENY, deny_names
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import morning_line as ML
from iron_jarvis.improve import night_review as NR
from iron_jarvis.improve import tools as IT
from iron_jarvis.improve.models import NightReviewRecord
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.failure_words import phone_surface, reset_surface, set_sidebar_surface
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools.base import ToolContext
from tests.test_next_leaps_17a_night_review import (
    IN_WINDOW,
    NIGHT,
    YESTERDAY,
    Router,
    _agent,
    _local,
    _ran_out_of_steps,
)

LANES = ("post", "stream")
#: The morning after the night (the window closed at 07:00).
MORNING = _local(IN_WINDOW, 9, 0)
LINE = {"night": NIGHT, "made": 3, "href": "/improvements"}
AGENTS = ("research", "sorter", "mailer")


@pytest.fixture(autouse=True)
def _a_line_never_misses_its_wait_on_a_busy_runner():
    """(H-9) The lanes give the morning line's claim REVIEW_LINE_WAIT_S of wall clock (1 s) before the
    reply goes out without it. A loaded CI runner can take longer than that,
    so a test that waits for the morning line would see None and pass only on its retry
    (the repeat line's did: v1.690.1). Every test here gets a wait no runner
    reaches; the wait itself is pinned by test_a_morning_line_past_the_lanes_wait_takes_nothing, which sets its own. Its
    own MonkeyPatch, so a test's ``monkeypatch.undo()`` keeps it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(CT, "REVIEW_LINE_WAIT_S", 60.0)
        yield


# --------------------------------------------------------------------------- #
# the scene
# --------------------------------------------------------------------------- #
class _Phone(TelegramChannel):
    """A stand-in phone destination (a Telegram one, as the owner would have
    set up): records what it was sent, sends nothing (no transport either)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent: list[str] = []

    def send(self, message: str, **kw):
        self.sent.append(message)
        return {"ok": True, "detail": "recorded"}


class _ThisPC(DesktopChannel):
    """A stand-in "This PC": records instead of reaching the desktop's sink."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent: list[str] = []

    def send(self, message: str, **kw):
        self.sent.append(message)
        return {"ok": True, "detail": "recorded"}


def _scripted(platform, monkeypatch, final: str = "Done.") -> None:
    """The chat model: one answer, no tools (both lanes)."""

    async def fake_complete(*, system, messages, tools=None, **kw):
        return RouteResult(LLMResponse(text=final, usage={"input_tokens": 3, "output_tokens": 1}), "mock", "mock")

    async def fake_stream(*, system, messages, tools=None, **kw):
        yield {"type": "text", "text": final}
        yield {"type": "final", "response": LLMResponse(text=final, usage={"input_tokens": 3, "output_tokens": 1}),
               "provider": "mock", "model": "mock"}

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.router, "stream", fake_stream)


def _scene(tmp_path, monkeypatch, *, run_pass: bool = True, phone: bool = False, notice: bool = True):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.providers.configure_local(ollama_base_url="http://127.0.0.1:11434")
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.night_review = True
    p.config.night_review_notice = notice
    p.config.night_review_phone = phone
    router = Router()
    monkeypatch.setattr(p.router, "complete", router.complete)
    B.reset()
    NR.reset()
    # Stand-in destinations only: a phone and "This PC".
    for name in list(p.notifier.channels()):
        p.notifier.remove_channel(name)
    phone_ch, pc_ch = _Phone(), _ThisPC()
    p.notifier.add_channel("phone", phone_ch)
    p.notifier.add_channel("this-pc", pc_ch)
    s = SimpleNamespace(app=app, d=app.state.d, platform=p, router=router, client=TestClient(app),
                        engine=p.engine, phone=phone_ch, pc=pc_ch)
    for i, name in enumerate(AGENTS):
        _ran_out_of_steps(s, _agent(s, name), 4, at=YESTERDAY + timedelta(minutes=10 * i))
    if run_pass:
        out = asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
        assert out["made"] == 3, out
    NR.CLOCK = lambda: MORNING
    return s


@pytest.fixture
def morning(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch)
    _scripted(s.platform, monkeypatch)
    yield s
    B.reset()
    NR.reset()


def _frames(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        ev, data = None, ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if ev:
            out.append((ev, json.loads(data or "{}")))
    return out


def _turn(client, lane: str, text: str = "hello", **extra) -> dict:
    """One dashboard turn on ``lane``: the POST answer, or the stream's done frame."""
    payload = {"messages": [{"role": "user", "content": text}], "auto_tools": False, **extra}
    if lane == "post":
        r = client.post("/chat", json=payload)
        assert r.status_code == 200, r.text
        return r.json()
    r = client.post("/chat/stream", json=payload)
    assert r.status_code == 200, r.text
    done = [d for e, d in _frames(r.text) if e == "done"]
    assert done, r.text[-800:]
    return done[-1]


def _row(s, night: str = NIGHT) -> NightReviewRecord | None:
    with session_scope(s.engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is not None:
            db.expunge(row)
        return row


def _unshow(s, night: str = NIGHT) -> None:
    """Give the line back (to show the OTHER lane the same turn)."""
    with session_scope(s.engine) as db:
        row = db.get(NightReviewRecord, night)
        row.line_shown_at = None
        db.add(row)
        db.commit()


def _bell_rows(s) -> list[dict]:
    with session_scope(s.engine) as db:
        rows = list(db.exec(select(EventRecord).where(EventRecord.type == EventType.IMPROVEMENT_NIGHT_REVIEW)))
    return [json.loads(r.payload_json or "{}") for r in rows]


def _suggestion_words(s) -> list[str]:
    """Every word a suggestion of last night says: the agents' names, the
    instructions written, the reasons."""
    out = list(AGENTS)
    with session_scope(s.engine) as db:
        for r in db.exec(select(CoachProposalRecord)):
            out += [r.after[-60:], r.rationale[:40]]
    row = _row(s)
    out += [str(m.get("why") or "") for m in json.loads(row.made_json)]
    return [w for w in out if w.strip()]


# --------------------------------------------------------------------------- #
# 1. the line under the next reply: both lanes, once
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("first", LANES)
def test_both_lanes_carry_the_same_review_line_once(morning, first):
    other = "stream" if first == "post" else "post"
    assert _row(morning).rang_at is not None and _row(morning).line_shown_at is None
    got = _turn(morning.client, first)
    assert got["review_line"] == LINE, got.get("review_line")
    assert _row(morning).line_shown_at is not None
    # The SAME turn on the other lane carries the same line (the claim given
    # back first: both lanes call the one helper).
    _unshow(morning)
    again = _turn(morning.client, other)
    assert again["review_line"] == got["review_line"]
    # Never twice: the next reply on either lane carries null (the key is
    # always there, like client_question).
    for lane in LANES:
        nxt = _turn(morning.client, lane, "and now?")
        assert "review_line" in nxt and nxt["review_line"] is None, (lane, nxt.get("review_line"))


def test_the_line_says_the_count_in_the_plan_words():
    assert ML.words(3) == "3 suggestions from last night"
    assert ML.words(1) == "1 suggestion from last night"
    assert ML.phone_words(3) == "Iron Jarvis has 3 suggestions from last night."
    assert ML.phone_words(1) == "Iron Jarvis has 1 suggestion from last night."
    assert ML.clean_line(LINE) == LINE
    for junk in (None, {}, {"night": NIGHT, "made": 0, "href": "/improvements"},
                 {"night": NIGHT, "made": 3, "href": "https://example.com/x"},
                 {"night": "not a date", "made": 3, "href": "/improvements"},
                 {"night": NIGHT, "made": True, "href": "/improvements"}):
        assert ML.clean_line(junk) is None, junk


async def _stream_done(platform, body, **kw) -> dict:
    gen = await chat_routes.stream_chat_turn(platform, {}, body, **kw)
    raw = []
    async for chunk in gen:
        raw.append(chunk.decode() if isinstance(chunk, bytes) else str(chunk))
    done = [d for e, d in _frames("".join(raw)) if e == "done"]
    assert done, "".join(raw)[-600:]
    return done[-1]


def test_a_phone_turn_the_sidebar_a_pane_and_a_coding_session_never_take_the_line(morning):
    p, personas = morning.platform, morning.d._PERSONAS
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)
    # The phone's conversation: comm.inbound runs the POST lane inside
    # phone_surface, with no suggestion asked for; asked anyway, still null.
    with phone_surface():
        for ask in (False, True):
            out = asyncio.run(CT.run_chat_turn(p, personas, body, suggest_preferences=ask))
            assert "review_line" in out and out["review_line"] is None
    # The browser sidebar (its own surface, the stream lane, a family armed).
    token = set_sidebar_surface()
    try:
        done = asyncio.run(_stream_done(p, body, suggest_preferences=True, arm_family=frozenset()))
    finally:
        reset_surface(token)
    assert "review_line" in done and done["review_line"] is None
    # A Build pane's chat (pane_id): both lanes.
    for lane in LANES:
        assert _turn(morning.client, lane, pane_id="pane-1")["review_line"] is None
    # A coding session (Chat › Code) runs under the build surface.
    from iron_jarvis.providers.failure_words import set_build_surface

    token = set_build_surface()
    try:
        done = asyncio.run(_stream_done(p, body, suggest_preferences=True))
    finally:
        reset_surface(token)
    assert done["review_line"] is None
    # None of them used the line up: the chat page's next reply still gets it.
    assert _row(morning).line_shown_at is None
    assert _turn(morning.client, "stream")["review_line"] == LINE


def test_a_morning_line_past_the_lanes_wait_takes_nothing(morning, monkeypatch):
    """(H-9) The lanes' wait (REVIEW_LINE_WAIT_S) is also the claim's
    deadline: a claim that runs past it shows no line and leaves the line
    for the next reply."""
    import time as _time

    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)

    def run():
        return asyncio.run(CT.review_line_for(morning.platform, body, dashboard=True))

    real = NR.claim_line

    def late(*a, **kw):
        # the claim runs only once the lane's deadline has passed: decided by
        # the clock's value, never by how long a sleep happened to last
        deadline = kw.get("deadline")
        while deadline is not None and _time.monotonic() <= deadline:
            _time.sleep(0.01)
        return real(*a, **kw)

    monkeypatch.setattr(NR, "claim_line", late)
    monkeypatch.setattr(CT, "REVIEW_LINE_WAIT_S", 0.05)
    # asyncio.run waits for the worker thread, so the late claim has run here
    assert run() is None and _row(morning).line_shown_at is None
    monkeypatch.setattr(NR, "claim_line", real)
    monkeypatch.setattr(CT, "REVIEW_LINE_WAIT_S", 60.0)
    assert run() == LINE and _row(morning).line_shown_at is not None


# --------------------------------------------------------------------------- #
# 2. only while the bell row is unread; reading either clears both
# --------------------------------------------------------------------------- #
def test_reading_the_bell_row_clears_the_chat_line(morning):
    r = morning.client.post("/improvements/night/seen", json={"night": NIGHT})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "night": NIGHT, "changed": True}
    assert _row(morning).line_shown_at is not None
    for lane in LANES:
        assert _turn(morning.client, lane)["review_line"] is None
    # Read again: nothing changes, and a junk night is refused in words.
    assert morning.client.post("/improvements/night/seen", json={"night": NIGHT}).json()["changed"] is False
    bad = morning.client.post("/improvements/night/seen", json={"night": "../etc"})
    assert bad.status_code == 400


def test_a_line_shown_marks_the_night_read_for_the_bell(morning):
    """The other way round: the daemon's claim IS the night read; the bell
    learns it from the reply (the dashboard notes the night), and the
    server's own answer says so to any window that asks."""
    assert _turn(morning.client, "post")["review_line"] == LINE
    seen = morning.client.post("/improvements/night/seen", json={"night": NIGHT}).json()
    assert seen == {"ok": True, "night": NIGHT, "changed": False}


def test_no_line_for_a_night_that_did_not_ring(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, notice=False)
    _scripted(s.platform, monkeypatch)
    row = _row(s)
    assert row.notified_at is not None and row.rang_at is None and _bell_rows(s) == []
    # The bell switch is the kind's stop answer: no bell row, no chat line.
    for lane in LANES:
        assert _turn(s.client, lane)["review_line"] is None
    # Turned on again in the morning: still no line (that night never rang).
    s.platform.config.night_review_notice = True
    assert _turn(s.client, "post")["review_line"] is None
    NR.reset()


def test_no_line_once_every_suggestion_was_answered(morning):
    with session_scope(morning.engine) as db:
        for r in db.exec(select(CoachProposalRecord)):
            r.status = "declined"
            db.add(r)
        db.commit()
    assert _turn(morning.client, "post")["review_line"] is None
    assert _row(morning).line_shown_at is None  # nothing was claimed for nothing


def test_the_line_counts_what_still_waits(morning):
    with session_scope(morning.engine) as db:
        first = db.exec(select(CoachProposalRecord)).first()
        first.status = "declined"
        db.add(first)
        db.commit()
    assert _turn(morning.client, "stream")["review_line"] == {**LINE, "made": 2}


def test_the_bell_switch_off_in_the_morning_stops_the_line(morning):
    morning.platform.config.night_review_notice = False
    assert _turn(morning.client, "post")["review_line"] is None
    assert _row(morning).line_shown_at is None


def test_an_older_night_never_comes_back_as_last_night(morning):
    """Two mornings later the line is gone: it speaks of LAST night only."""
    NR.CLOCK = lambda: MORNING + timedelta(days=2)
    assert _turn(morning.client, "post")["review_line"] is None


def test_the_claim_is_a_compare_and_set(morning):
    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING) == LINE
    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING) is None
    _unshow(morning)
    # Past its deadline the claim takes nothing (the reply went out without it).
    import time

    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING,
                         deadline=time.monotonic() - 1) is None
    assert _row(morning).line_shown_at is None


def test_a_claim_whose_write_lands_after_the_reply_left_is_given_back(morning, monkeypatch):
    """The claim's write waited (a database lock) past the reply's deadline:
    the reply went out without the line, so the line is not used up."""
    real = NR.time
    ticks = iter([0.0, 10.0])  # before the write: in time; after it: past the deadline
    monkeypatch.setattr(NR, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING, deadline=5.0) is None
    assert _row(morning).line_shown_at is None
    monkeypatch.setattr(NR, "time", real)
    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING) == LINE


def test_each_gate_of_the_lanes_helper_holds_on_its_own(morning):
    """The helper both lanes call: each surface that draws no line is
    refused by its OWN check (the lanes pass more than one of them, so one
    alone must hold)."""
    from iron_jarvis.providers.failure_words import mark_answers_the_phone, reset_answers_the_phone

    p = morning.platform
    body = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False)

    def run(**kw):
        return asyncio.run(CT.review_line_for(p, body, **kw))

    assert run(dashboard=False) is None
    assert run(dashboard=True, sidebar=True) is None
    pane = ChatBody(messages=[{"role": "user", "content": "hi"}], auto_tools=False, pane_id="pane-1")
    assert asyncio.run(CT.review_line_for(p, pane, dashboard=True)) is None
    token = mark_answers_the_phone(True)  # the work answers the phone, on the chat surface
    try:
        assert run(dashboard=True) is None
    finally:
        reset_answers_the_phone(token)
    from iron_jarvis.providers.failure_words import set_build_surface

    token = set_build_surface()
    try:
        assert run(dashboard=True) is None
    finally:
        reset_surface(token)
    assert _row(morning).line_shown_at is None
    assert run(dashboard=True) == LINE


def test_the_claim_loses_to_a_claim_made_while_it_read(morning, monkeypatch):
    """Two windows: the other one claims between this one's read and its
    write. The compare-and-set gives this one nothing."""
    real = NR._still_waiting

    def racing(engine, made):
        got = real(engine, made)
        NR.mark_line_seen(engine, NIGHT)  # the other claim lands here
        return got

    monkeypatch.setattr(NR, "_still_waiting", racing)
    assert NR.claim_line(morning.engine, morning.platform.config, at=MORNING) is None


def test_a_reply_written_home_keeps_its_line():
    from iron_jarvis.daemon.chat_append import _clean_line
    from iron_jarvis.daemon.durable_turns import reply_line

    frames = [("token", {"text": "Hello"}), ("done", {"reply": "Hello", "review_line": LINE})]
    line = reply_line("turn-1", frames, "done")
    assert line["reviewLine"] == LINE
    kept = _clean_line({**line}, "2026-12-01T09:00:00+00:00")
    assert kept["reviewLine"] == LINE
    junk = _clean_line({"role": "assistant", "content": "x",
                        "reviewLine": {**LINE, "href": "https://example.com"}}, "2026-12-01T09:00:00+00:00")
    assert "reviewLine" not in junk
    assert "reviewLine" not in reply_line("turn-2", [("done", {"reply": "Hi", "review_line": None})], "done")
    bad = reply_line("turn-3", [("done", {"reply": "Hi", "review_line": {**LINE, "made": "3"}})], "done")
    assert "reviewLine" not in bad


# --------------------------------------------------------------------------- #
# 3. the phone: the count only, only once turned on
# --------------------------------------------------------------------------- #
def test_the_phone_hears_nothing_until_it_is_turned_on(morning):
    assert morning.platform.config.night_review_phone is False
    assert len(_bell_rows(morning)) == 1
    asyncio.run(NR.review_pass(morning.d, now=MORNING))  # the morning's look
    assert morning.phone.sent == [] and morning.pc.sent == []


@pytest.mark.parametrize("notice", [True, False], ids=["bell on", "bell off"])
def test_the_phone_waits_for_the_morning_then_gets_the_count_once(tmp_path, monkeypatch, notice):
    """The night's pass ended (and was told) at 01:30, inside the window:
    the phone hears nothing during the night, whatever looks follow. The
    first look after the window closed sends the ONE message."""
    s = _scene(tmp_path, monkeypatch, phone=True, notice=notice)
    assert _row(s).notified_at is not None
    for at in (IN_WINDOW + timedelta(minutes=5), _local(IN_WINDOW, 6, 55)):
        asyncio.run(NR.review_pass(s.d, now=at))
    asyncio.run(NR.announce_once(s.platform, NIGHT))
    assert s.phone.sent == [] and _row(s).phoned_at is None, s.phone.sent
    # The first look of the morning (the window closed at 07:00).
    asyncio.run(NR.review_pass(s.d, now=_local(IN_WINDOW, 7, 5)))
    assert s.phone.sent == ["Iron Jarvis has 3 suggestions from last night."], s.phone.sent
    assert _row(s).phoned_at is not None
    sent = s.phone.sent[0]
    for word in _suggestion_words(s):
        assert word not in sent, word
    # "This PC" never repeats it: the bell (or the tray) says it there.
    assert s.pc.sent == []
    # Never twice: the next looks send nothing more.
    for at in (MORNING, MORNING + timedelta(minutes=5)):
        asyncio.run(NR.review_pass(s.d, now=at))
    asyncio.run(NR.announce_once(s.platform, NIGHT))
    assert len(s.phone.sent) == 1
    assert len(_bell_rows(s)) == (1 if notice else 0)
    NR.reset()


def test_the_phone_says_how_many_still_wait(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, phone=True)
    with session_scope(s.engine) as db:
        rows = list(db.exec(select(CoachProposalRecord)))
        rows[0].status = "declined"
        db.add(rows[0])
        db.commit()
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == ["Iron Jarvis has 2 suggestions from last night."]
    NR.reset()


def test_the_phone_moment_passes_while_the_switch_is_off(tmp_path, monkeypatch):
    """The morning's look found the switch off: turned on later that day, it
    sends nothing for that night (the next night's morning it will)."""
    s = _scene(tmp_path, monkeypatch, phone=False)
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == [] and _row(s).phoned_at is not None
    s.platform.config.night_review_phone = True
    asyncio.run(NR.review_pass(s.d, now=MORNING + timedelta(hours=2)))
    assert s.phone.sent == []
    NR.reset()


def test_the_phone_goes_only_where_the_card_says(tmp_path, monkeypatch):
    """The card's list IS the send's list: never This PC or the in-app test
    log, and a destination limited to chosen alerts only if it chose this
    kind (the Notifications page's per-destination boxes)."""
    s = _scene(tmp_path, monkeypatch, phone=True)
    narrowed = _Phone({"events": ["approval.requested"]})
    chose = _Phone({"events": ["approval.requested", EventType.IMPROVEMENT_NIGHT_REVIEW]})
    test_log = MockChannel()
    for name, ch in (("approvals-only", narrowed), ("chose-it", chose), ("mock", test_log)):
        s.platform.notifier.add_channel(name, ch)
    got = s.client.get("/improvements/night/phone")
    assert got.status_code == 200, got.text
    assert got.json() == {
        "to": [{"name": "chose-it", "service": "telegram"}, {"name": "phone", "service": "telegram"}],
        "left_out": [{"name": "approvals-only", "service": "telegram"}],
    }
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    words = "Iron Jarvis has 3 suggestions from last night."
    assert s.phone.sent == [words] and chose.sent == [words]
    assert narrowed.sent == [] and test_log.sent == [] and s.pc.sent == []
    NR.reset()


def test_no_destination_means_nothing_is_sent_and_the_card_says_so(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, phone=True)
    s.platform.notifier.remove_channel("phone")
    test_log = MockChannel()
    s.platform.notifier.add_channel("mock", test_log)
    assert s.client.get("/improvements/night/phone").json() == {"to": [], "left_out": []}
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert test_log.sent == [] and s.pc.sent == []
    NR.reset()


def test_a_failed_bell_publish_sends_no_phone_message_until_it_rings(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    bus = s.platform.event_bus
    real = bus.publish
    fails = {"n": 2}

    async def flaky(etype, payload=None, **kw):
        if etype == EventType.IMPROVEMENT_NIGHT_REVIEW and fails["n"]:
            fails["n"] -= 1
            raise RuntimeError("the bus hiccuped")
        return await real(etype, payload, **kw)

    monkeypatch.setattr(bus, "publish", flaky)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    assert s.phone.sent == [] and _row(s).notified_at is None and _row(s).rang_at is None
    # The morning's first look: the publish fails again, so the phone waits too.
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == [] and _row(s).notified_at is None and _row(s).phoned_at is None
    asyncio.run(NR.review_pass(s.d, now=MORNING + timedelta(minutes=5)))  # the owed notice rings
    assert s.phone.sent == ["Iron Jarvis has 3 suggestions from last night."]
    assert _row(s).rang_at is not None
    NR.reset()


def test_a_destination_that_subscribed_the_event_gets_no_second_copy(tmp_path, monkeypatch):
    """The night review sends its own phone line under its switch; the
    notifier's event path never sends a second one, whatever a destination
    subscribed (a hand-edited ``comm.event_types``)."""
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    s.platform.notifier.event_types.add(EventType.IMPROVEMENT_NIGHT_REVIEW)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    assert s.phone.sent == []  # the bell rang; the event path sent nothing
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == ["Iron Jarvis has 3 suggestions from last night."]
    assert s.platform.notifier.on_event(
        {"type": EventType.IMPROVEMENT_NIGHT_REVIEW, "payload": {"night": NIGHT, "made": 3}}) is None
    NR.reset()


def test_the_phone_switch_is_a_setting_with_undo_off_by_default():
    from iron_jarvis.core.config import Config
    from iron_jarvis.settings.schema import BY_KEY

    assert Config.model_fields["night_review_phone"].default is False
    row = BY_KEY.get("night_review_phone")
    assert row is not None and row.type == "bool" and row.group == "connections"
    assert row.section == "Notifications"
    # Turning it ON sends something off the PC: it asks every time; off does not.
    assert row.tier_for(True) == "ask-floor" and row.tier_for(False) == "allow"


# --------------------------------------------------------------------------- #
# 4. "run the night review now" (a card every time) and "what did you find?"
# --------------------------------------------------------------------------- #
def _ctx(s, session_id: str = "chat") -> ToolContext:
    return ToolContext(workspace=s.platform.config.home, session_id=session_id, agent_run_id="",
                       config=s.platform.config, event_bus=s.platform.event_bus, engine=s.engine)


def test_night_review_run_asks_every_time_it_would_run_and_low_trust_never_has_it(tmp_path, monkeypatch):
    from iron_jarvis.core.config import default_permissions

    s = _scene(tmp_path, monkeypatch, run_pass=False)
    tool = s.platform.registry.get("night_review_run")
    assert tool is not None
    assert default_permissions()["night_review_run"] == "ask"
    for _ in range(2):
        check = asyncio.run(tool.spend_check({}, _ctx(s)))
        assert check.ask is True and check.once_only is True and check.attended_only is True
        assert "up to 6 requests" in check.words and "your plan" in check.words
    assert "night_review_run" in LOW_TRUST_DENY
    assert "night_review_run" in deny_names(False, True)  # and so another computer's task
    NR.reset()


def test_night_review_run_asks_nothing_and_runs_nothing_when_that_night_already_ran(tmp_path, monkeypatch):
    """By day, with the review on, last night's review normally already
    ran: no card about spending, nothing run, and the answer says what it
    found (today's work is tonight's review)."""
    s = _scene(tmp_path, monkeypatch)
    tool = s.platform.registry.get("night_review_run")
    ctx = _ctx(s)
    check = asyncio.run(tool.spend_check({}, ctx))
    assert check.ask is False, check
    sent = len(s.router.calls)
    res = asyncio.run(tool.execute({}, ctx))
    assert res.ok and res.data["ran"] is False, res.output
    assert res.output.startswith(f"Last night's review already ran ({NIGHT}): 3 suggestions.")
    assert "ran out of steps 4 times" in res.output and "Today's work is reviewed tonight." in res.output
    assert len(s.router.calls) == sent
    NR.reset()


def test_a_call_cleared_without_a_card_never_runs_a_new_night(tmp_path, monkeypatch):
    """Cleared without a card because last night had run, the call comes
    just after the NEXT night's window opened: it runs nothing (no pass,
    no spend without its card) and says so; asked again, it is carded."""
    s = _scene(tmp_path, monkeypatch)
    tool = s.platform.registry.get("night_review_run")
    ctx = _ctx(s)
    assert asyncio.run(tool.spend_check({}, ctx)).ask is False
    NR.CLOCK = lambda: _local(IN_WINDOW, 23, 1)
    sent = len(s.router.calls)
    res = asyncio.run(tool.execute({}, ctx))
    assert not res.ok and res.error == IT.NEW_NIGHT, res
    assert len(s.router.calls) == sent
    assert asyncio.run(tool.spend_check({}, _ctx(s))).ask is True
    NR.reset()


def _stops_after_one_request(s) -> dict:
    """Other work starts right after the pass's first model request."""
    other: dict = {}

    def start() -> None:
        if other:
            return
        with session_scope(s.engine) as db:
            live = Session(task="other work", agent_type=AgentType.BUILDER, status=SessionStatus.ACTIVE)
            db.add(live)
            db.commit()
            other["id"] = live.id

    s.router.after_call = start
    return other


def _ends(s, other: dict) -> None:
    s.router.after_call = None
    with session_scope(s.engine) as db:
        live = db.get(Session, other["id"])
        live.status = SessionStatus.COMPLETED
        db.add(live)
        db.commit()


def test_an_asked_run_that_stopped_is_never_rung_and_carries_on_when_asked_again(tmp_path, monkeypatch):
    """By day: the asked pass stops when other work starts. The loop's looks
    outside the window neither end that night (so asking again still carries
    it on) nor ring it: no bell row, no phone message, no chat line about
    suggestions the answer already listed."""
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    tool = s.platform.registry.get("night_review_run")
    other = _stops_after_one_request(s)
    res = asyncio.run(tool.execute({}, _ctx(s)))
    assert res.ok, res.error
    assert res.data["stopped"] == NR.SKIP_BUSY and res.data["made"] == 1 and len(s.router.calls) == 1
    assert "Ask again when nothing else is running, before the next night begins at 23:00" in res.output
    row = _row(s)
    assert row.state == NR.WAITING and row.asked_at is not None
    for at in (MORNING + timedelta(minutes=5), MORNING + timedelta(hours=3)):
        assert asyncio.run(NR.review_pass(s.d, now=at))["skipped"] == NR.SKIP_WINDOW
    row = _row(s)
    assert row.state == NR.WAITING and "cut_off" not in [r.get("key") for r in json.loads(row.ran_json)]
    assert _bell_rows(s) == [] and s.phone.sent == [] and row.notified_at is None
    # The other work ends; asked again, it carries on from where it stopped.
    _ends(s, other)
    again = asyncio.run(tool.execute({}, _ctx(s)))
    assert again.ok and again.data["ran"] is True and not again.data["stopped"], again.output
    assert len(s.router.calls) == 3 and again.data["made"] == 3
    row = _row(s)
    assert row.state == NR.DONE and "cut_off" not in [r.get("key") for r in json.loads(row.ran_json)]
    asyncio.run(NR.review_pass(s.d, now=MORNING + timedelta(hours=4)))
    assert _bell_rows(s) == [] and s.phone.sent == []
    _scripted(s.platform, monkeypatch)
    assert _turn(s.client, "post")["review_line"] is None
    NR.reset()


def test_the_next_night_ends_an_asked_night_that_stopped_without_ringing_it(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    tool = s.platform.registry.get("night_review_run")
    other = _stops_after_one_request(s)
    assert asyncio.run(tool.execute({}, _ctx(s))).data["stopped"] == NR.SKIP_BUSY
    _ends(s, other)
    # The next night's window opens: that night is ended with what it ran.
    asyncio.run(NR.review_pass(s.d, now=_local(IN_WINDOW, 23, 5)))
    row = _row(s)
    assert row.state == NR.DONE and "cut_off" in [r.get("key") for r in json.loads(row.ran_json)]
    asyncio.run(NR.review_pass(s.d, now=_local(IN_WINDOW + timedelta(days=1), 9, 0)))
    assert [b for b in _bell_rows(s) if b.get("night") == NIGHT] == [] and s.phone.sent == []
    NR.reset()


def test_inside_the_window_the_loop_carries_an_asked_night_on_and_tells_it(tmp_path, monkeypatch):
    """Asked during the night and stopped: the loop's own pass, once the PC
    is idle, takes the night back and finishes it; it rings as usual."""
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    NR.CLOCK = lambda: IN_WINDOW
    tool = s.platform.registry.get("night_review_run")
    other = _stops_after_one_request(s)
    res = asyncio.run(tool.execute({}, _ctx(s)))
    assert res.data["stopped"] == NR.SKIP_BUSY, res.output
    assert "It carries on by itself tonight once nothing else is running." in res.output
    _ends(s, other)
    out = asyncio.run(NR.review_pass(s.d, now=IN_WINDOW + timedelta(minutes=40)))
    assert out["state"] == NR.DONE and out["made"] == 3, out
    row = _row(s)
    assert row.asked_at is None and len(s.router.calls) == 3
    assert [b["made"] for b in _bell_rows(s)] == [3]
    NR.reset()


@pytest.mark.parametrize("setting", [True, None, False], ids=["on", "not answered", "off"])
def test_night_review_run_runs_a_missed_night_now_pinned_and_says_what_it_made(tmp_path, monkeypatch, setting):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    # The PC slept through the window: in the morning the loop's own look
    # runs nothing (outside the window).
    assert asyncio.run(NR.review_pass(s.d))["skipped"] == NR.SKIP_WINDOW
    assert s.router.calls == []
    # Asked for by name, on a card: whatever the setting says.
    s.platform.config.night_review = setting
    # The owner is in a chat right now (the loop's 30-minute rule would wait).
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(s.engine) as db:
        chat = ChatThreadRecord(title="the chat asking")
        chat.updated_at = MORNING.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(minutes=2)
        db.add(chat)
        db.commit()
    assert NR.busy_reason(s.d, MORNING) == NR.SKIP_RECENT_CHAT  # the loop's own look would wait
    tool = s.platform.registry.get("night_review_run")
    res = asyncio.run(tool.execute({}, _ctx(s)))
    assert res.ok, res.error
    assert len(s.router.calls) == 3
    assert all(c["pin"] and c["background"] == "night_review" for c in s.router.calls), s.router.calls
    row = _row(s)
    assert row.state == NR.DONE and len(json.loads(row.made_json)) == 3
    assert "3 suggestions" in res.output and "ran out of steps 4 times" in res.output
    assert res.data["made"] == 3 and res.data["night"] == NIGHT
    # Asked for in chat and answered there: no bell row, no chat line, no
    # phone, and it never runs twice.
    assert _bell_rows(s) == [] and row.notified_at is not None and row.line_shown_at is not None
    again = asyncio.run(tool.execute({}, _ctx(s)))
    assert again.ok and len(s.router.calls) == 3 and "already" in again.output
    NR.reset()


def test_night_review_run_waits_while_other_work_runs_and_under_emergency_stop(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    tool = s.platform.registry.get("night_review_run")
    with session_scope(s.engine) as db:
        live = Session(task="working", agent_type=AgentType.BUILDER, status=SessionStatus.ACTIVE)
        db.add(live)
        db.commit()
        live_id = live.id
    res = asyncio.run(tool.execute({}, _ctx(s)))
    assert not res.ok and NR.SKIP_BUSY in res.error and s.router.calls == []
    # The run that asks is not "other work": its own session does not hold it.
    own = asyncio.run(tool.execute({}, _ctx(s, session_id=live_id)))
    assert own.ok, own.error
    assert len(s.router.calls) == 3
    NR.reset()
    s2 = _scene(tmp_path / "two", monkeypatch, run_pass=False)
    s2.platform.config.autonomy_kill_switch = True
    res = asyncio.run(s2.platform.registry.get("night_review_run").execute({}, _ctx(s2)))
    assert not res.ok and NR.SKIP_STOPPED in res.error and s2.router.calls == []
    NR.reset()


def test_night_review_run_leaves_out_the_reply_that_asks_and_no_other(tmp_path, monkeypatch):
    from iron_jarvis.core.turns import CHAT_INFLIGHT

    s = _scene(tmp_path, monkeypatch, run_pass=False)
    tool = s.platform.registry.get("night_review_run")
    with CHAT_INFLIGHT.track(), CHAT_INFLIGHT.track():
        # Two replies being written: the asker's and another one.
        res = asyncio.run(tool.execute({}, _ctx(s)))
    assert not res.ok and NR.SKIP_BUSY in res.error and s.router.calls == []
    with CHAT_INFLIGHT.track():
        # Only the asker's own.
        res = asyncio.run(tool.execute({}, _ctx(s)))
    assert res.ok, res.error
    assert len(s.router.calls) == 3
    NR.reset()


def test_night_review_run_carries_on_a_night_cut_off_before_it_finished(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    ran = [{"proposer": "tool_failures", "target": "", "result": NR.NOTHING, "reason": "", "key": "tool_failures"}]
    with session_scope(s.engine) as db:
        db.add(NightReviewRecord(night=NIGHT, state=NR.WAITING, ran_json=json.dumps(ran),
                                 skipped_why=NR.SKIP_RECENT_CHAT))
        db.commit()
    res = asyncio.run(s.platform.registry.get("night_review_run").execute({}, _ctx(s)))
    assert res.ok, res.error
    row = _row(s)
    keys = [r["key"] for r in json.loads(row.ran_json)]
    assert keys.count("tool_failures") == 1 and "cut_off" not in keys, keys
    assert row.state == NR.DONE and len(s.router.calls) == 3
    NR.reset()


def test_night_review_run_spends_under_the_nights_budget(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    s.platform.config.night_review_requests = 2
    res = asyncio.run(s.platform.registry.get("night_review_run").execute({}, _ctx(s)))
    assert res.ok, res.error
    assert len(s.router.calls) == 2 and res.data["made"] == 2
    NR.reset()


def test_what_did_you_find_last_night_lists_them_with_why(morning):
    tool = morning.platform.registry.get("suggestion_list")
    res = asyncio.run(tool.execute({"from_last_night": True}, _ctx(morning)))
    assert res.ok, res.error
    out = res.output
    assert out.startswith("Last night's review made 3 suggestions that still wait")
    for name in AGENTS:
        assert f"Your agent {name} ran out of steps 4 times yesterday." in out, out
    assert len(res.data["suggestions"]) == 3
    # The plain list is unchanged (no reasons).
    plain = asyncio.run(tool.execute({}, _ctx(morning))).output
    assert "Why:" not in plain


def test_what_did_you_find_when_nothing_waits(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    res = asyncio.run(s.platform.registry.get("suggestion_list").execute({"from_last_night": True}, _ctx(s)))
    assert res.ok and res.output == "Last night's review has nothing waiting for you."
    NR.reset()


def test_the_words_that_arm_them():
    from iron_jarvis.inbox.tools import suggestion_tools_for
    from iron_jarvis.settings.records import record_tools_for

    for text in ("what did you find last night?", "What did the night review find?",
                 "anything from last night's review?"):
        assert "suggestion_list" in record_tools_for(text), text
        assert "night_review_run" not in record_tools_for(text), text
    for text in ("run the night review now", "Please run tonight's review now", "start the nightly review now",
                 "can you run the night review now?"):
        assert "night_review_run" in suggestion_tools_for(text), text
        assert "night_review_run" in record_tools_for(text), text
    for text in ("did the night review run?", "suggest a good dinner for tonight"):
        assert "night_review_run" not in record_tools_for(text), text
    # A question that names the run is still a question: it never arms it.
    for text in ("should I run the night review now?", "why didn't you run the night review?"):
        assert "night_review_run" in suggestion_tools_for(text), text
        assert "night_review_run" not in record_tools_for(text), text
