"""Leap 06-c (R4.19, D-06.2): "I will rehearse on the next real one".

Done when: a rule made in chat cannot act on a real signal until it is kept,
and its row says so. Through the real daemon (``create_app``), the real
router, scheduler door, orchestrator and ledger; only the model is a double:

* a rule made in chat: its FIRST real signal runs as a rehearsal (nothing
  changes, no real run, no fire counted), its row says so, and its report
  arrives in the chat that made it (with its report card) and ONCE on the
  bell; the SECOND signal, while that report waits, starts nothing; Keep it
  makes the THIRD one run for real;
* a task schedule made in chat: its first time runs as a rehearsal (its
  folder untouched), Keep it makes the next time real;
* at most :data:`rehearse_first.NEXT_MAX_PER_DAY` rehearsals a day;
* the router's "try once more" never runs a schedule that waits.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools import rehearsal_runs as RR
from iron_jarvis.tools import rehearse_first as RF
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.rehearsal import REHEARSAL_OPTION
from iron_jarvis.tools.rehearsal_store import RehearsalRecord

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]


def _scripted(steps: list[list[ToolCall]]):
    """One run's scripted turns: the calls, then a reply (armed again before
    each run, as test_leap06a_report does)."""
    state = {"n": 0}

    async def fake_stream(*, system=None, messages=None, tools=None, **kw):
        i = state["n"]
        state["n"] += 1
        if i < len(steps):
            resp = LLMResponse(text="", tool_calls=list(steps[i]))
        else:
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    return fake_stream


@pytest.fixture
def daemon(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    events: list[dict[str, Any]] = []
    real = p.event_bus.publish

    async def spy(type, payload=None, session_id=None, **kw):
        events.append({"type": str(getattr(type, "value", type)), "payload": payload or {}})
        return await real(type, payload, session_id=session_id, **kw)

    p.event_bus.publish = spy
    p.notifier.notify = lambda *a, **k: None  # type: ignore[method-assign]
    folder = tmp_path / "work"
    folder.mkdir()
    yield app, p, events, folder
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _chat(p) -> str:
    rec = ChatThreadRecord(title="Notes", messages_json=json.dumps(
        [{"role": "user", "content": "When a release is done, write the notes"}]))
    with session_scope(p.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _ctx(p, ws, thread_id: str) -> ToolContext:
    return ToolContext(workspace=ws, session_id="chat", agent_run_id="chat", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id=thread_id)


async def _invoke(p, ws, name: str, args: dict, thread_id: str):
    return await p.registry.invoke(name, args, _ctx(p, ws, thread_id), p.permissions, session_allow=[name])


def _runs(p, origin: str) -> tuple[list, list]:
    """(rehearsal runs, real runs) of ``origin``."""
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(SessionRow).where(SessionRow.origin == origin)))
    rehearsed = [r for r in rows if session_options(r).get(REHEARSAL_OPTION)]
    real = [r for r in rows if not session_options(r).get(REHEARSAL_OPTION)]
    return rehearsed, real


def _next_rows(p, kind: str, subject_id: str) -> list:
    with session_scope(p.engine) as db:
        return list(db.exec(select(RehearsalRecord)
                            .where(RehearsalRecord.subject_kind == kind)
                            .where(RehearsalRecord.subject_id == subject_id)
                            .where(RehearsalRecord.origin == "next")))


async def _until(cond, seconds: float = 60.0):
    # Polls a condition (never asserts a duration).
    deadline = time.monotonic() + seconds
    while not await asyncio.to_thread(cond):
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.05)
    return True


def _thread_lines(p, tid: str) -> list[dict]:
    with session_scope(p.engine) as db:
        return json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")


async def test_a_rule_from_chat_rehearses_on_its_first_real_signal_and_acts_only_once_kept(daemon):
    app, p, events, folder = daemon
    router = app.state.reflex_router
    tid = _chat(p)
    note = [[ToolCall(id="w", name="write_file", arguments={"path": "notes.txt", "content": "v1"})]]
    p.router.stream = _scripted(note)
    made = await _invoke(p, folder, "reflex_create", {
        "name": "Release notes", "source": "webhook", "match": "release-done", "action": "session",
        "task_template": "Write the release notes from {body}",
    }, tid)
    assert made.ok, made.error
    rid = made.data["id"]
    origin = "reflex:Release notes"

    # The FIRST real signal: a rehearsal, never the real thing.
    first = await router.on_webhook("release-done", {"version": "2.1"})
    assert [r.get("waiting") for r in first] == [True], first
    rows = _next_rows(p, "rule", rid)
    assert len(rows) == 1
    assert await _until(lambda: RR.report(p, rows[0].id)["status"] != "running")
    view = RR.report(p, rows[0].id)
    assert view["status"] == "ready", view
    rehearsed, real = _runs(p, origin)
    assert len(rehearsed) == 1 and real == []
    rule = p.reflex.get(rid)
    assert rule.fire_count == 0
    assert rule.last_error == RF.REHEARSED_WORDS
    assert not [e for e in events if e["type"] == "reflex.fired"]
    # Its report: in the chat that made it, with its report card, and ONE
    # quiet bell row.
    assert await _until(lambda: any(
        (line.get("reportKey") or "") == f"rehearsal:{rows[0].id}" for line in _thread_lines(p, tid)))
    line = [x for x in _thread_lines(p, tid) if x.get("reportKey") == f"rehearsal:{rows[0].id}"][0]
    assert line["configCards"] == [{"kind": "rehearsal", "rehearsal_id": rows[0].id,
                                     "subject_kind": "rule", "name": "Release notes"}]
    assert RF.REPORT_TAIL in line["content"]
    bells = [e for e in events if e["type"] == "rehearsal.ready"]
    assert len(bells) == 1 and bells[0]["payload"]["subject_id"] == rid
    # The row still says it waits.
    assert RF.row_view("rule", p.reflex.get(rid))["mode"] == RF.NEXT

    # The SECOND real signal while its report waits: nothing starts.
    second = await router.on_webhook("release-done", {"version": "2.2"})
    assert [r.get("waiting") for r in second] == [True]
    assert len(_next_rows(p, "rule", rid)) == 1
    rehearsed, real = _runs(p, origin)
    assert len(rehearsed) == 1 and real == []
    assert p.reflex.get(rid).last_error == RF.HELD_WAITING_WORDS

    # Keep it: the THIRD signal runs for real.
    kept = await RR.keep(p, rows[0].id)
    assert kept["kept_at"] and kept.get("live_words", "").startswith("Runs for real")
    assert p.reflex.get(rid).mode == RF.LIVE
    p.router.stream = _scripted(note)
    third = await router.on_webhook("release-done", {"version": "2.3"})
    assert [r.get("waiting") for r in third] == [None], third
    assert await _until(lambda: len(_runs(p, origin)[1]) == 1)
    assert p.reflex.get(rid).fire_count == 1
    assert len(_next_rows(p, "rule", rid)) == 1, "a kept rule is never rehearsed on a real one again"


async def test_a_schedule_from_chat_rehearses_on_its_first_time_and_runs_once_kept(daemon):
    app, p, events, folder = daemon
    tid = _chat(p)
    write = [[ToolCall(id="w", name="write_file", arguments={"path": "list.txt", "content": "orders"})]]
    p.router.stream = _scripted(write)
    made = await _invoke(p, folder, "schedule_create", {
        "name": "Morning list", "cron": "0 8 * * *", "task": "Write the list of open orders to list.txt",
        "payload": {"workspace_root": str(folder), "notify": False},
    }, tid)
    assert made.ok, made.error
    sid = p.scheduler.get("Morning list").id
    origin = "schedule:Morning list"

    # Its first time: a rehearsal, and the folder is untouched.
    await asyncio.to_thread(p.scheduler._fire, "Morning list")
    rows = _next_rows(p, "schedule", sid)
    assert len(rows) == 1
    assert await _until(lambda: RR.report(p, rows[0].id)["status"] != "running")
    view = RR.report(p, rows[0].id)
    assert view["status"] == "ready", view
    assert "write list.txt" in [w["words"] for w in view["would"]], view["would"]
    assert not (folder / "list.txt").exists()
    rec = p.scheduler.get("Morning list")
    assert rec.last_status == "skipped" and rec.last_detail == RF.REHEARSED_WORDS
    rehearsed, real = _runs(p, origin)
    assert len(rehearsed) == 1 and real == []
    assert await _until(lambda: any(
        (x.get("reportKey") or "") == f"rehearsal:{rows[0].id}" for x in _thread_lines(p, tid)))

    # Its next time, while the report waits: nothing runs.
    await asyncio.to_thread(p.scheduler._fire, "Morning list")
    assert len(_next_rows(p, "schedule", sid)) == 1
    assert not (folder / "list.txt").exists()

    # Keep it: the next time runs for real.
    await RR.keep(p, rows[0].id)
    assert RF.mode_of("schedule", p.scheduler.get("Morning list")) == RF.LIVE
    p.router.stream = _scripted(write)
    await asyncio.to_thread(p.scheduler._fire, "Morning list")
    assert (folder / "list.txt").read_text(encoding="utf-8") == "orders"
    rehearsed, real = _runs(p, origin)
    assert len(rehearsed) == 1 and len(real) == 1


async def test_at_most_three_rehearsals_on_a_real_one_a_day(daemon):
    app, p, events, folder = daemon
    rule = p.reflex.add(name="Busy", source="webhook", match="busy", action="session",
                        task_template="x", enabled=True, mode=RF.NEXT)
    for _ in range(RF.NEXT_MAX_PER_DAY):
        got = RF.claim(p, "rule", rule.id, name="Busy")
        assert got.rehearsal is not None
        RR.RehearsalStore(p.engine).update(got.rehearsal.id, status="failed", summary={"error": "x"})
    capped = RF.claim(p, "rule", rule.id, name="Busy")
    assert capped.rehearsal is None and capped.words == RF.HELD_CAP_WORDS.format(n=RF.NEXT_MAX_PER_DAY)


async def test_a_rule_that_waits_for_the_user_starts_nothing_on_a_real_signal(daemon):
    app, p, events, folder = daemon
    router = app.state.reflex_router
    rule = p.reflex.add(name="Waits", source="webhook", match="waits", action="session",
                        task_template="x", enabled=True, mode=RF.FIRST)
    out = await router.on_webhook("waits", {})
    assert [r.get("waiting") for r in out] == [True]
    assert _next_rows(p, "rule", rule.id) == []
    assert _runs(p, "reflex:Waits") == ([], [])
    assert p.reflex.get(rule.id).last_error == RF.HELD_FIRST_WORDS


async def test_try_once_more_never_runs_a_schedule_that_waits(daemon):
    app, p, events, folder = daemon
    router = app.state.reflex_router
    p.scheduler.add_task("Nightly", "0 2 * * *", kind="task",
                         payload={"task": "List things", "mode": RF.NEXT, "notify": False})
    rule = p.reflex.add(name="Again", source="run_ended", match="", action="session",
                        task_template="Say why", enabled=True,
                        start={"what": "schedule", "what_name": "Nightly", "outcome": "failed", "again": True})
    launched: list = []
    router._launch = lambda coro, key: (launched.append(key), coro.close())
    words = await router._once_more(rule, {"ended_kind": "schedule", "ended_name": "Nightly"})
    assert words == RF.ONCE_MORE_HELD_WORDS.format(name="Nightly")
    assert launched == []
    assert _runs(p, "schedule:Nightly") == ([], [])
