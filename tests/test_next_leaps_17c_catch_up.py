"""17-c (build-out plan R4.36, idea 17): MORE OF THE DAY IS REVIEWED, AND A
MISSED NIGHT IS CAUGHT UP.

Through the real app factory, the real night review, the real budget, the
real Build session and its library; the models are scripted stand-ins that
record every call they are sent, and time is an injected clock (no sleep).

What is pinned, each with the way it would fail:

* a night no pass began in (the PC was off or asleep) is reviewed ONCE the
  next day, only after 30 idle minutes, never twice, and never within 2
  hours of the next window opening (D-17.2); the desktop app's report of
  the PC's idle time decides when it has one (``POST /system/idle``), and
  ``GET /system/activity`` asks for it only while a catch-up waits;
* a catch-up stopped midway (the PC is in use again) carries on at a later
  idle look without running a job twice, and one still unfinished 2 hours
  before the next opening is ended and rung once;
* a coding session's stretch kept for later (its account at its limit)
  survives a restart, and the night review reflects on it with ONE request
  through the budget, on the session's own model, and it rings no
  ``library.proposal`` of its own;
* the memory tidy-up runs at most once a week, only when the steward's plan
  has new conversations, counted as ONE request, held to the budget's model
  as background work, Local only when it reads Local only work; its
  suggestions say why they were made.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import ChatThreadRecord, EventRecord, Session, SessionStatus
from iron_jarvis.harness import library as L
from iron_jarvis.harness import sessions as S
from iron_jarvis.harness.library_models import LibraryWaitRecord
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import night_review as NR
from iron_jarvis.memory.proposals import MemoryProposalRecord
from iron_jarvis.providers import background_call, hold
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

#: The morning after the night: the PC was off or asleep the whole window.
MORNING = _local(IN_WINDOW, 9, 0)


def _look(desk, at):
    return asyncio.run(NR.review_pass(desk.d, now=at))


def _activity(desk, at) -> dict:
    NR.CLOCK = lambda: at
    try:
        res = desk.client.get("/system/activity")
    finally:
        NR.CLOCK = None
    assert res.status_code == 200, res.text
    return res.json()


def _idle(desk, at, seconds) -> dict:
    """The desktop app's report, said at ``at``."""
    NR.CLOCK = lambda: at
    try:
        res = desk.client.post("/system/idle", json={"seconds": seconds})
    finally:
        NR.CLOCK = None
    assert res.status_code == 200, res.text
    return res.json()


# --------------------------------------------------------------------------- #
# 1. a missed night
# --------------------------------------------------------------------------- #


def test_a_missed_night_runs_once_after_30_idle_minutes_and_never_twice(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert _row(desk) is None  # no pass began in the night's window

    # The first idle look of the morning: not yet 30 idle minutes.
    first = _look(desk, MORNING)
    assert first == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, first
    assert _activity(desk, MORNING)["idle_wanted"] is True
    assert _look(desk, MORNING + timedelta(minutes=20))["catch_up"] == NR.CATCH_UP_WAIT
    assert desk.router.calls == [] and _row(desk) is None

    # 30 idle minutes: the night's review runs, as the night's would have.
    out = _look(desk, MORNING + timedelta(minutes=30))
    assert out["state"] == NR.DONE and out["made"] == 1 and out["catch_up"] is True, out
    assert out["night"] == NIGHT
    assert desk.router.calls == [{
        "provider": "claude-cli", "model": "claude-sonnet-4-6", "pin": True,
        "local_only": False, "background": "night_review",
    }]
    row = _row(desk)
    assert row.state == NR.DONE and row.catch_up_at is not None and row.requests == 1
    (notice,) = _notices(desk)
    assert notice["night"] == NIGHT and notice["made"] == 1

    # Never twice: later looks that day (and the next) do nothing.
    for later in (35, 60, 4 * 60):
        res = _look(desk, MORNING + timedelta(minutes=later))
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_NOT_MISSED}, res
    assert len(desk.router.calls) == 1 and len(_notices(desk)) == 1
    assert _activity(desk, MORNING + timedelta(hours=4))["idle_wanted"] is False


def test_a_night_that_ran_is_never_caught_up(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    # The window's own pass ran.
    assert _look(desk, IN_WINDOW)["state"] == NR.DONE
    assert len(desk.router.calls) == 1
    for minutes in (0, 30, 60, 90):
        res = _look(desk, MORNING + timedelta(minutes=minutes))
        assert res["catch_up"] == NR.CATCH_UP_NOT_MISSED, res
    assert len(desk.router.calls) == 1


def test_never_within_two_hours_of_the_window_opening(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    evening = _local(IN_WINDOW, 21, 1)  # the window opens at 23:00
    for minutes in (0, 30, 60, 100):
        res = _look(desk, evening + timedelta(minutes=minutes))
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_LATE}, res
    assert desk.router.calls == [] and _row(desk) is None
    assert _activity(desk, evening)["idle_wanted"] is False
    assert NR.catch_up_hours(desk.platform.config, _local(IN_WINDOW, 20, 59)) is True
    assert NR.catch_up_hours(desk.platform.config, _local(IN_WINDOW, 21, 0)) is False


def test_the_desktop_apps_idle_report_decides_when_it_has_one(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    # The PC is in use: Iron Jarvis's own quiet half hour does not run it.
    _idle(desk, MORNING, 40)
    assert _look(desk, MORNING)["catch_up"] == NR.CATCH_UP_IN_USE
    _idle(desk, MORNING + timedelta(minutes=35), 12)
    assert _look(desk, MORNING + timedelta(minutes=35))["catch_up"] == NR.CATCH_UP_IN_USE
    assert desk.router.calls == []
    # A report older than a few minutes is "not known": Iron Jarvis's own
    # activity decides again (it has just started watching).
    assert _look(desk, MORNING + timedelta(minutes=50))["catch_up"] == NR.CATCH_UP_WAIT
    # The PC says 31 minutes with no input: it runs at that look.
    at = MORNING + timedelta(minutes=55)
    answer = _idle(desk, at, 31 * 60)
    assert answer["ok"] is True and answer["seconds"] == 31 * 60 and answer["idle_wanted"] is True
    out = _look(desk, at)
    assert out["state"] == NR.DONE and out["catch_up"] is True, out
    assert len(desk.router.calls) == 1


def test_the_idle_report_takes_only_a_number_of_seconds(desk):
    for raw, kept in ((-5, 0.0), ("junk", 0.0), (1e12, 365 * 24 * 3600.0), (90.5, 90.5)):
        NR.CLOCK = lambda: MORNING
        try:
            res = desk.client.post("/system/idle", json={"seconds": raw})
        finally:
            NR.CLOCK = None
        if raw == "junk":
            assert res.status_code == 422
            continue
        assert res.status_code == 200 and res.json()["seconds"] == kept, res.text


def test_a_catch_up_stopped_midway_carries_on_and_runs_no_job_twice(desk):
    first, second = _agent(desk, "research"), _agent(desk, "writer")
    _ran_out_of_steps(desk, first, 4)
    _ran_out_of_steps(desk, second, 4)
    at = MORNING + timedelta(minutes=10)
    _idle(desk, at, 45 * 60)
    # The owner comes back while the first agent's request is answered.
    desk.router.after_call = lambda: _idle(desk, at, 3)
    out = _look(desk, at)
    assert out["stopped"] == NR.CATCH_UP_IN_USE and out["catch_up"] is True, out
    assert len(desk.router.calls) == 1 and out["made"] == 1
    row = _row(desk)
    assert row.state == NR.WAITING and row.catch_up_at is not None
    assert _notices(desk) == []
    # Still in use: it waits, and is not ended.
    assert _look(desk, at + timedelta(minutes=5))["catch_up"] == NR.CATCH_UP_IN_USE
    assert _row(desk).state == NR.WAITING
    # Idle again: it carries on with the second agent only.
    desk.router.after_call = None
    later = at + timedelta(minutes=50)
    _idle(desk, later, 40 * 60)
    out = _look(desk, later)
    assert out["state"] == NR.DONE and out["made"] == 2, out
    assert len(desk.router.calls) == 2
    ran = [r["target"] for r in json.loads(_row(desk).ran_json) if r["proposer"] == "coach"]
    assert ran == [first, second]
    (notice,) = _notices(desk)
    assert notice["made"] == 2


def test_a_catch_up_unfinished_two_hours_before_the_window_is_ended_and_rung_once(desk):
    first, second = _agent(desk, "research"), _agent(desk, "writer")
    _ran_out_of_steps(desk, first, 4)
    _ran_out_of_steps(desk, second, 4)
    at = MORNING + timedelta(minutes=10)
    _idle(desk, at, 45 * 60)
    desk.router.after_call = lambda: _idle(desk, at, 3)
    assert _look(desk, at)["stopped"] == NR.CATCH_UP_IN_USE
    desk.router.after_call = None
    # The PC stays in use all day; at 21:05 the night is ended, cut off, and
    # rung with what it made. The second agent never ran.
    evening = _local(IN_WINDOW, 21, 5)
    res = _look(desk, evening)
    assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_LATE}, res
    row = _row(desk)
    assert row.state == NR.DONE
    assert json.loads(row.ran_json)[-1]["result"] == NR.CUT_OFF
    (notice,) = _notices(desk)
    assert notice["made"] == 1
    _look(desk, evening + timedelta(minutes=30))
    assert len(_notices(desk)) == 1 and len(desk.router.calls) == 1


# --------------------------------------------------------------------------- #
# 2. a coding session's stretch kept for later survives a restart
# --------------------------------------------------------------------------- #

LOCAL_MODEL = ("ollama", "qwen3:8b")


@pytest.fixture
def _library_on(monkeypatch):
    L.shutdown()
    monkeypatch.setattr(L, "AUTO_REFLECT", True)
    yield
    L.shutdown()


def _waiting(engine) -> list[LibraryWaitRecord]:
    with session_scope(engine) as db:
        rows = list(db.exec(select(LibraryWaitRecord)))
        for r in rows:
            db.expunge(r)
        return rows


async def test_a_stretch_kept_for_later_survives_a_restart_and_is_reflected_on(tmp_path, monkeypatch, _library_on):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import new_session, open_turn, wire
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
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    # The session's account is at its limit: the idle wait's reflection is
    # not made, and the stretch is kept for later, in the database too.
    S.update(p.engine, sid, setup={"account_limit": {"account": "acc-1", "kind": "usage"}})
    L.flush(p, sid)
    await L.drain()
    assert script.reflections == []
    (kept,) = _waiting(p.engine)
    assert kept.thread_id == sid and json.loads(kept.turn_ids_json) == [f"{sid}-a"]

    # A restart: what was in memory is gone, the kept stretch is not.
    L.shutdown()
    assert L.status_of(sid)["turns"] == 0
    assert [r.thread_id for r in _waiting(p.engine)] == [sid]

    # The account has room again. Tonight's review reflects on it: ONE
    # request, through the budget, on the session's own model.
    S.update(p.engine, sid, setup={"account_limit": None})
    published: list[str] = []
    real_publish = p.event_bus.publish

    async def spy(event_type, payload=None, **kw):
        published.append(str(event_type))
        return await real_publish(event_type, payload, **kw)

    p.event_bus.publish = spy
    out = await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert out["state"] == NR.DONE and out["made"] == 1, out
    assert len(script.reflections) == 1
    call = script.reflections[0]
    assert (call["provider"], call["model"], call["pin"]) == (*LOCAL_MODEL, True)
    assert f"{sid}-a" in str(call["prompt"]) or "fix add" in str(call["prompt"])
    row = _row(SimpleNamespace(engine=p.engine))
    assert row.requests == 1
    (made,) = json.loads(row.made_json)
    assert made["kind"] == "lesson" and made["why"] == NR.WHY_LIBRARY
    # Used up: no longer kept, and the night's ONE notice said it (the
    # library rang nothing of its own).
    assert _waiting(p.engine) == []
    assert EventType.LIBRARY_PROPOSAL not in published
    assert EventType.IMPROVEMENT_NIGHT_REVIEW in published
    # The suggestion says why it was made, on the inbox's own item.
    from fastapi.testclient import TestClient

    inbox = TestClient(app).get("/improvements").json()
    (item,) = [i for i in inbox["items"] if i["kind"] == "lesson"]
    assert item["extra"]["night"] == {"night": NIGHT, "why": NR.WHY_LIBRARY}
    B.reset()
    NR.reset()


async def test_a_stretch_the_budget_refuses_is_given_back_and_nothing_is_sent(tmp_path, monkeypatch, _library_on):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import new_session, open_turn, wire
    from tests.test_harness_library_v1370 import GOOD, WORK_MOVES, LibScript

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.night_review = True
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    monkeypatch.setattr(L, "REFLECT_IDLE_S", 3600.0)
    # A model that bills per use: the night never spends money.
    paid = ("anthropic", "claude-sonnet-4-5")
    sid = new_session(app, work, approval_mode="yolo", provider=paid[0], model=paid[1])["id"]
    script = wire(app, LibScript(list(WORK_MOVES), GOOD, who=paid))
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    L.take_stretch(sid)
    L.keep_waiting(p.engine, sid, [f"{sid}-a"])
    out = await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert script.reflections == []
    ran = [r for r in json.loads(_row(SimpleNamespace(engine=p.engine)).ran_json) if r["proposer"] == "library"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "bills per use" in ran[0]["reason"], ran
    assert out["requests"] == 0
    # Given back: it waits for a night that may spend it.
    assert [json.loads(r.turn_ids_json) for r in _waiting(p.engine)] == [[f"{sid}-a"]]
    B.reset()
    NR.reset()


# --------------------------------------------------------------------------- #
# 3. the weekly memory tidy-up
# --------------------------------------------------------------------------- #


class Steward:
    """The memory steward's plan and record (the real one reads the history
    index); ``material`` says whether there are new conversations."""

    def __init__(self, thread: str = "t-1") -> None:
        self.material = True
        self.thread = thread
        self.recorded: list[dict] = []
        self.ran: list[dict] = []

    def plan(self) -> dict:
        if not self.material:
            return {"enabled": True, "empty": True, "task": "", "cursor": "", "since": "", "conversations": 0,
                    "docs": 0, "refs": [], "hits": []}
        return {"enabled": True, "empty": False, "task": "Review these 3 conversations for memory upkeep.",
                "cursor": "c-1", "since": "", "conversations": 3, "docs": 5, "refs": [self.thread],
                "hits": [{"kind": "chat", "ref": self.thread, "thread_id": self.thread}]}

    def runs(self, limit: int = 5, *, kind: str | None = None) -> list[dict]:
        return list(self.ran)

    def record_run(self, **kw) -> dict:
        self.recorded.append(kw)
        return {"recorded": True}


def _memory_desk(desk, monkeypatch, *, provider="ollama", model="qwen3:8b") -> tuple[Steward, list[dict]]:
    p = desk.platform
    p.config.default_provider = provider
    p.config.default_model = model
    steward = Steward()
    p.memory_steward = steward
    started: list[dict] = []

    async def run_session(session_id, definition=None):
        # The run's own context: what it was pinned to, and marked as.
        h = hold.current_hold()
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            started.append({"id": session_id, "hold": (h.provider, h.model) if h else None,
                            "background": background_call.what(), "origin": row.origin,
                            "options": json.loads(row.options_json or "{}"), "task": row.task})
            row.status = SessionStatus.COMPLETED
            db.add(row)
            db.add(MemoryProposalRecord(kind="dedupe", run_id=session_id, rationale="two notes say the same"))
            db.commit()
        # What the orchestrator hands back: the finished session's status.
        return SimpleNamespace(status=SessionStatus.COMPLETED, summary="tidied")

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    return steward, started


def test_the_memory_tidy_up_runs_once_a_week_with_new_material(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    out = _look(desk, IN_WINDOW)
    assert out["state"] == NR.DONE and out["made"] == 1 and out["requests"] == 1, out
    (run,) = started
    assert run["hold"] == ("ollama", "qwen3:8b") and run["background"] == "night_review"
    assert run["origin"] == "memory-review" and "memory upkeep" in run["task"]
    assert run["options"].get("local_only") is not True
    (rec,) = steward.recorded
    assert rec["ok"] is True and rec["session_id"] == run["id"] and rec["cursor"] == "c-1"
    (made,) = json.loads(_row(desk).made_json)
    assert made["kind"] == "memory" and made["why"] == NR.memory_why(3)
    inbox = desk.client.get("/improvements").json()
    (item,) = [i for i in inbox["items"] if i["kind"] == "memory"]
    assert item["extra"]["night"] == {"night": NIGHT, "why": NR.memory_why(3)}

    # The next nights of the week: not again.
    for days in range(1, NR.MEMORY_REVIEW_DAYS):
        at = IN_WINDOW + timedelta(days=days)
        res = _look(desk, at)
        assert res["state"] == NR.DONE, res
    assert len(started) == 1
    # A week on, with new conversations: once more.
    res = _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert res["made"] == 1 and len(started) == 2, res


def test_a_tidy_up_that_timed_out_or_failed_still_waits_a_week(desk, monkeypatch):
    # A run that ran out of time may have asked a model: it counts for the
    # week like one that finished (never a tidy-up every night).
    _steward, started = _memory_desk(desk, monkeypatch)
    tries: list[str] = []

    async def timed_out(platform, job, night):
        tries.append(night)
        raise TimeoutError(NR.WHY_TIMEOUT)

    monkeypatch.setitem(NR._RUNNERS, "memory_review", timed_out)
    _look(desk, IN_WINDOW)
    (entry,) = [r for r in json.loads(_row(desk).ran_json) if r["proposer"] == "memory_review"]
    assert entry["reason"] == NR.WHY_TIMEOUT
    for days in range(1, NR.MEMORY_REVIEW_DAYS):
        _look(desk, IN_WINDOW + timedelta(days=days))
    assert tries == [NIGHT]
    _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert len(tries) == 2


def test_no_new_material_or_a_tidy_up_this_week_starts_nothing(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    steward.material = False
    assert _look(desk, IN_WINDOW)["state"] == NR.DONE
    assert started == [] and "memory_review" not in _row(desk).ran_json
    # One the owner ran from the Memory page three days ago covers the week.
    steward.material = True
    from datetime import timezone

    when = (IN_WINDOW + timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None) - timedelta(days=3)
    steward.ran = [{"ok": True, "created_at": when.isoformat(), "kind": "review"}]
    assert _look(desk, IN_WINDOW + timedelta(days=1))["state"] == NR.DONE
    assert started == []


def test_a_tidy_up_that_reads_local_only_work_runs_only_on_a_model_on_this_network(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    with session_scope(desk.engine) as db:
        db.add(ChatThreadRecord(id=steward.thread, title="kept home",
                                setup_json=json.dumps({"local_only": True})))
        db.commit()
    with session_scope(desk.engine) as db:
        t = db.get(ChatThreadRecord, steward.thread)
        t.updated_at = t.updated_at - timedelta(days=2)
        db.add(t)
        db.commit()
    out = _look(desk, IN_WINDOW)
    assert out["made"] == 1, out
    (run,) = started
    assert run["options"].get("local_only") is True

    # A model off this network: refused before anything starts, and said.
    steward2, started2 = _memory_desk(desk, monkeypatch, provider="claude-cli", model="claude-sonnet-4-6")
    steward2.thread = steward.thread
    res = _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert started2 == []
    ran = [r for r in json.loads(_row(desk, (IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS - 1)).date().isoformat()).ran_json)
           if r["proposer"] == "memory_review"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "Local only" in ran[0]["reason"], (res, ran)


def test_a_tidy_up_on_a_model_that_bills_per_use_is_refused(desk, monkeypatch):
    _steward, started = _memory_desk(desk, monkeypatch, provider="anthropic", model="claude-sonnet-4-5")
    out = _look(desk, IN_WINDOW)
    assert started == [] and out["requests"] == 0
    ran = [r for r in json.loads(_row(desk).ran_json) if r["proposer"] == "memory_review"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "bills per use" in ran[0]["reason"], ran


# --------------------------------------------------------------------------- #
# 4. the desktop app reports idle time only while it is wanted
# --------------------------------------------------------------------------- #

requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
_MAIN = Path(__file__).resolve().parents[1] / "desktop" / "main.js"


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.index("\n}\n", start) + 3
    return src[start:end]


@requires_node
def test_the_desktop_app_sends_idle_time_only_while_a_catch_up_waits(tmp_path):
    src = _MAIN.read_text(encoding="utf-8").replace("\r\n", "\n")
    script = "\n".join([
        "const IDLE_REPORT_MS = 5 * 60 * 1000;",
        _fn(src, "idleReportDue"),
        "const out = [",
        "  idleReportDue({ idle_wanted: true }, 0, 1000),",
        "  idleReportDue({ idle_wanted: true }, 1000, 1000 + 4 * 60 * 1000),",
        "  idleReportDue({ idle_wanted: true }, 1000, 1000 + 5 * 60 * 1000),",
        "  idleReportDue({ idle_wanted: false }, 0, 1000),",
        "  idleReportDue({}, 0, 1000),",
        "  idleReportDue(null, 0, 1000),",
        "];",
        "console.log(JSON.stringify(out));",
    ])
    assert "const IDLE_REPORT_MS = 5 * 60 * 1000;" in src
    assert "maybeReportIdle(activity);" in src and '"/system/idle"' in src
    f = tmp_path / "idle.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8",
                          timeout=120, env={**os.environ})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [True, False, True, False, False, False]
