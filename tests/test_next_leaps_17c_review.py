"""17-c review (build-out plan R4.36, idea 17): what the first review found.

* The night's memory tidy-up is a REAL agent run. Its end (completed, failed
  or stopped) reaches no destination: no phone line, no "This PC" toast.
  The night's one notice (the bell row, and the morning's count-only phone
  line when it is on) is the only thing it says. Proven through the real
  ``Orchestrator.run_session``, the real notifier on the platform's bus and
  stand-in destinations; the model is a scripted stand-in. A person's Run
  again of the same run is their own run and is said as any run is (the
  control that shows the destinations do hear a run's end).
* A coding session's stretch kept for later (its account at its limit) is
  cleared once it is reflected on, by the idle wait's ``flush`` and by
  ``POST /build/sessions/{id}/reflect``; the night review then sends no
  second reflection.
* After the PC slept, the desktop app's idle report counts no time from
  before the wake (a PC's idle clock runs on through sleep): the 30 minutes
  start again, report or not.
* A catch-up that waited, then a look inside the next window: the desktop
  app is told to stop reporting idle time.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.comm.channels import DesktopChannel, TelegramChannel
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import EventRecord, Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import library as L
from iron_jarvis.harness import sessions as S
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import morning_line as ML
from iron_jarvis.improve import night_review as NR
from iron_jarvis.memory.proposals import MemoryProposalRecord
from iron_jarvis.providers import background_call
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from tests.test_next_leaps_17a_night_review import (  # noqa: F401  (desk is a fixture)
    IN_WINDOW,
    NIGHT,
    _agent,
    _local,
    _notices,
    _ran_out_of_steps,
    _row,
    desk,
)
from tests.test_next_leaps_17c_catch_up import (  # noqa: F401  (_library_on is a fixture)
    LOCAL_MODEL,
    MORNING,
    Steward,
    _activity,
    _idle,
    _library_on,
    _look,
    _looks,
    _waiting,
)

# --------------------------------------------------------------------------- #
# 1. the tidy-up's run reaches no destination
# --------------------------------------------------------------------------- #

#: What the scripted model answers: the report the steward's prompt asks for
#: ("Finish with how many suggestions you filed"), with a suggestion's words.
REPORT = "Filed 1 suggestion: merge the two notes about the Friday report."


class _Phone(TelegramChannel):
    """A stand-in phone destination: records what it was sent, sends nothing."""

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


class _Model:
    """The scripted model of the tidy-up's run. ``mode``: ``file`` (files one
    suggestion for the run, then reports), ``fail`` (the model falls over)
    or ``hang`` (never answers: the pass's time limit stops the run)."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.mode = "file"
        self.calls: list[str] = []

    def _answer(self) -> LLMResponse:
        self.calls.append(background_call.what())
        if self.mode == "fail":
            raise RuntimeError("the model fell over")
        if self.mode == "file":
            with session_scope(self.engine) as db:
                run = db.exec(select(Session).where(Session.origin == NR.MEMORY_ORIGIN)
                              .order_by(Session.created_at.desc())).first()  # type: ignore[attr-defined]
                filed = db.exec(select(MemoryProposalRecord).where(MemoryProposalRecord.run_id == run.id)).first()
                if filed is None:
                    db.add(MemoryProposalRecord(kind="dedupe", run_id=run.id, rationale="two notes say the same"))
                    db.commit()
        return LLMResponse(text=REPORT, usage={"input_tokens": 3, "output_tokens": 1})

    async def complete(self, **kw):
        if self.mode == "hang":
            await asyncio.Event().wait()
        return RouteResult(self._answer(), *LOCAL_MODEL)

    async def stream(self, **kw):
        if self.mode == "hang":
            await asyncio.Event().wait()
        response = self._answer()
        yield {"type": "text", "text": response.text}
        yield {"type": "final", "response": response, "provider": LOCAL_MODEL[0], "model": LOCAL_MODEL[1]}


@pytest.fixture
def tidy(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.providers.configure_local(ollama_base_url="http://127.0.0.1:11434")
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.night_review = True
    p.config.night_review_phone = True
    p.config.default_provider, p.config.default_model = LOCAL_MODEL
    B.reset()
    NR.reset()
    p.memory_steward = Steward()
    model = _Model(p.engine)
    monkeypatch.setattr(p.router, "complete", model.complete)
    monkeypatch.setattr(p.router, "stream", model.stream)
    # Stand-in destinations only: a phone and "This PC".
    for name in list(p.notifier.channels()):
        p.notifier.remove_channel(name)
    phone, pc = _Phone(), _ThisPC()
    p.notifier.add_channel("phone", phone)
    p.notifier.add_channel("this-pc", pc)
    yield SimpleNamespace(app=app, d=app.state.d, platform=p, engine=p.engine, model=model, phone=phone, pc=pc,
                          client=TestClient(app))
    B.reset()
    NR.reset()


def _ends(s) -> list[dict]:
    """Every ``session.completed`` the tidy-up's runs published."""
    with session_scope(s.engine) as db:
        rows = list(db.exec(select(EventRecord).where(EventRecord.type == EventType.SESSION_COMPLETED)))
    out = [json.loads(r.payload_json or "{}") for r in rows]
    return [e for e in out if e.get("origin") == NR.MEMORY_ORIGIN]


def test_a_tidy_up_that_filed_a_suggestion_says_only_the_nights_one_notice(tidy):
    out = asyncio.run(NR.review_pass(tidy.d, now=IN_WINDOW))
    assert out["state"] == NR.DONE and out["made"] == 1, out
    assert tidy.model.calls and set(tidy.model.calls) == {"night_review"}
    # The run really ended and said so on the bus, marked background work.
    (end,) = _ends(tidy)
    assert end["status"] == "completed" and end["background"] == "night_review", end
    # It reached no destination: the night's bell row is the one notice.
    assert tidy.phone.sent == [] and tidy.pc.sent == []
    assert len(_notices(tidy)) == 1
    # The morning after: the phone's ONE count-only line, nothing on This PC.
    asyncio.run(NR.review_pass(tidy.d, now=MORNING))
    assert tidy.phone.sent == [ML.phone_words(1)] and tidy.pc.sent == []
    assert not any("Friday" in line for line in tidy.phone.sent)


@pytest.mark.parametrize("mode, status, why", [("fail", "failed", NR.WHY_FAILED),
                                               ("hang", "cancelled", NR.WHY_TIMEOUT)])
def test_a_tidy_up_that_failed_or_was_stopped_rings_nothing(tidy, monkeypatch, mode, status, why):
    tidy.model.mode = mode
    if mode == "hang":
        monkeypatch.setitem(NR._TIMEOUTS, "memory_review", 0.0)
    out = asyncio.run(NR.review_pass(tidy.d, now=IN_WINDOW))
    assert out["made"] == 0, out
    ran = [r for r in json.loads(_row(tidy).ran_json) if r["proposer"] == "memory_review"]
    assert [r["reason"] for r in ran] == [why], ran
    (end,) = _ends(tidy)
    assert end["status"] == status and end["background"] == "night_review", end
    assert tidy.phone.sent == [] and tidy.pc.sent == []
    asyncio.run(NR.review_pass(tidy.d, now=MORNING))
    assert tidy.phone.sent == [] and tidy.pc.sent == [] and _notices(tidy) == []


def test_run_again_of_the_tidy_up_is_the_persons_own_run(tidy):
    """The control: the destinations do hear a run's end. Run again of the
    tidy-up's run is the person's own run, so it is said as any run is."""
    asyncio.run(NR.review_pass(tidy.d, now=IN_WINDOW))
    (end,) = _ends(tidy)
    with session_scope(tidy.engine) as db:
        first = db.exec(select(Session).where(Session.origin == NR.MEMORY_ORIGIN)).one()
        first_id = first.id

    async def again():
        orch = tidy.app.state.orchestrator
        session = await orch.rerun_session(first_id)
        await orch.run_session(session.id)
        return session.id

    again_id = asyncio.run(again())
    with session_scope(tidy.engine) as db:
        options = json.loads(db.get(Session, again_id).options_json or "{}")
    assert background_call.RUN_OPTION not in options, options
    ends = _ends(tidy)
    assert len(ends) == 2 and "background" not in ends[1], ends
    assert len(tidy.phone.sent) == 1 and len(tidy.pc.sent) == 1, (tidy.phone.sent, tidy.pc.sent)


def test_a_follow_up_on_the_tidy_up_is_the_persons_own_run(tidy):
    """Close the kind: the two doors that start a new run from an old run's
    options are Run again (above) and a follow-up (``continue_session``).
    A person's follow-up on the tidy-up's run is their own run: not stamped
    background work, and its end is said as any run's is."""
    asyncio.run(NR.review_pass(tidy.d, now=IN_WINDOW))
    (end,) = _ends(tidy)
    assert end["background"] == "night_review", end
    with session_scope(tidy.engine) as db:
        first_id = db.exec(select(Session).where(Session.origin == NR.MEMORY_ORIGIN)).one().id

    async def follow_up():
        orch = tidy.app.state.orchestrator
        session = await orch.continue_session(first_id, "and look at the Monday notes too")
        await orch.run_session(session.id)
        return session.id

    follow_id = asyncio.run(follow_up())
    assert follow_id != first_id
    with session_scope(tidy.engine) as db:
        options = json.loads(db.get(Session, follow_id).options_json or "{}")
    assert background_call.RUN_OPTION not in options, options
    ends = _ends(tidy)
    assert len(ends) == 2 and "background" not in ends[1], ends
    assert len(tidy.phone.sent) == 1 and len(tidy.pc.sent) == 1, (tidy.phone.sent, tidy.pc.sent)


async def test_a_run_started_inside_background_work_is_marked(tmp_path):
    """Close the kind: ANY run created inside a background call is stamped
    (the tidy-up, and a helper it starts); a run outside one is not."""
    app = create_app(str(tmp_path / "home"))
    orch = app.state.orchestrator
    with background_call.background("night_review"):
        inside = await orch.create_session("tidy memory", origin=NR.MEMORY_ORIGIN)
    outside = await orch.create_session("tidy memory", origin=NR.MEMORY_ORIGIN)
    assert json.loads(inside.options_json)[background_call.RUN_OPTION] == "night_review"
    assert background_call.RUN_OPTION not in json.loads(outside.options_json or "{}")


# --------------------------------------------------------------------------- #
# 2. a kept stretch is cleared once it is reflected on
# --------------------------------------------------------------------------- #


def _build_scene(tmp_path, monkeypatch):
    from tests.test_build_sessions_v1367 import new_session, wire
    from tests.test_harness_library_v1370 import GOOD, WORK_MOVES, LibScript

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.providers.configure_local(ollama_base_url="http://127.0.0.1:11434")
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.night_review = True
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    monkeypatch.setattr(L, "REFLECT_IDLE_S", 3600.0)
    sid = new_session(app, work, approval_mode="yolo", provider=LOCAL_MODEL[0], model=LOCAL_MODEL[1])["id"]
    script = wire(app, LibScript(list(WORK_MOVES), GOOD, who=LOCAL_MODEL))
    return app, p, sid, script


async def _turn_noted(p, sid: str) -> None:
    """H-38 part D (passed only on CI's retry): the reply's stream ends on its
    done frame, and the turn's own end (its record written, the session no
    longer running, the turn NOTED for the idle wait,
    ``routes/build``'s ``note_turn_finished``) runs after it, in the turn's
    driver. A flush or a press before that finds no noted turn (or a busy
    session) and keeps nothing. Wait for exactly that: the turn noted and the
    session idle."""
    from tests.test_build_sessions_v1367 import until

    def ready() -> bool:
        return L.status_of(sid)["turns"] == 1 and not L._session_busy(p, sid)

    assert await until(ready), (L.status_of(sid), L._session_busy(p, sid))


async def test_a_stretch_the_idle_wait_kept_is_cleared_when_a_later_flush_reflects(tmp_path, monkeypatch,
                                                                                    _library_on):
    from tests.test_build_sessions_v1367 import open_turn

    app, p, sid, script = _build_scene(tmp_path, monkeypatch)
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    await _turn_noted(p, sid)
    S.update(p.engine, sid, setup={"account_limit": {"account": "acc-1", "kind": "usage"}})
    L.flush(p, sid)
    await L.drain()
    assert script.reflections == [] and [r.thread_id for r in _waiting(p.engine)] == [sid]
    # The account has room again, in the same process: the next idle wait
    # reflects on the kept stretch, and it is no longer kept anywhere.
    S.update(p.engine, sid, setup={"account_limit": None})
    L.flush(p, sid)
    await L.drain()
    assert len(script.reflections) == 1
    assert _waiting(p.engine) == []
    # Tonight's review has nothing of it left: no second reflection.
    await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert len(script.reflections) == 1
    B.reset()
    NR.reset()


async def test_the_reflect_button_keeps_a_stretch_at_the_limit_and_clears_it_after(tmp_path, monkeypatch,
                                                                                   _library_on):
    from tests.test_build_sessions_v1367 import asgi, open_turn

    app, p, sid, script = _build_scene(tmp_path, monkeypatch)
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    await _turn_noted(p, sid)
    S.update(p.engine, sid, setup={"account_limit": {"account": "acc-1", "kind": "usage"}})
    status, out = await asgi(app, "POST", f"/build/sessions/{sid}/reflect", {})
    assert status == 200 and L._retry_later(out["reason"]), out
    assert script.reflections == []
    assert [json.loads(r.turn_ids_json) for r in _waiting(p.engine)] == [[f"{sid}-a"]]
    # Room again: the press reflects, and the stretch is no longer kept.
    S.update(p.engine, sid, setup={"account_limit": None})
    status, out = await asgi(app, "POST", f"/build/sessions/{sid}/reflect", {})
    assert status == 200 and not L._retry_later(out["reason"]), out
    assert len(script.reflections) == 1 and _waiting(p.engine) == []
    await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert len(script.reflections) == 1
    B.reset()
    NR.reset()


# --------------------------------------------------------------------------- #
# 3. the PC woke: the idle report counts nothing from before
# --------------------------------------------------------------------------- #


def test_after_the_pc_slept_the_idle_report_waits_its_30_minutes_too(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert [r["catch_up"] for r in _looks(desk, MORNING, 10)] == [NR.CATCH_UP_WAIT] * 2
    # The PC sleeps from 09:05 to 12:00 and wakes with no key or mouse
    # press: its idle clock ran on through the sleep, so the desktop app says
    # three hours.
    noon = _local(IN_WINDOW, 12, 0)
    for minutes in range(0, 30, 5):
        at = noon + timedelta(minutes=minutes)
        _idle(desk, at, 3 * 3600 + minutes * 60)
        assert _look(desk, at) == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_IN_USE}, minutes
    assert desk.router.calls == [] and _row(desk) is None
    # Thirty minutes after the wake, still no input: it runs.
    at = noon + timedelta(minutes=30)
    _idle(desk, at, 3 * 3600 + 30 * 60)
    out = _look(desk, at)
    assert out.get("state") == NR.DONE and out.get("catch_up") is True, out


# --------------------------------------------------------------------------- #
# 4. a look inside the next window stops the idle reports
# --------------------------------------------------------------------------- #


def test_a_look_inside_the_next_window_stops_the_idle_reports(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert _look(desk, MORNING)["catch_up"] == NR.CATCH_UP_WAIT
    assert _activity(desk, MORNING)["idle_wanted"] is True
    # The PC sleeps from 09:00 until 23:30, past the whole late stretch: the
    # next look is inside the next night's window.
    late = _local(IN_WINDOW, 23, 30)
    _look(desk, late)
    assert _activity(desk, late)["idle_wanted"] is False
