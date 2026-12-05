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
import threading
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


# --------------------------------------------------------------------------- #
# Review: every door of a rehearsal on a real one says what really happened,
# Emergency stop is asked first, and the mode is never written back over.
# --------------------------------------------------------------------------- #


async def test_a_schedule_whose_rehearsal_could_not_start_never_says_it_was_rehearsed(daemon):
    app, p, events, folder = daemon
    tid = _chat(p)
    made = await _invoke(p, folder, "schedule_create", {
        "name": "Morning", "cron": "0 8 * * *", "task": "Write the list to list.txt",
        "payload": {"workspace_root": str(folder), "notify": False},
    }, tid)
    assert made.ok, made.error
    sid = p.scheduler.get("Morning").id

    async def down(*a, **k):
        raise RuntimeError("the model is down")

    p.orchestrator.create_session = down
    await asyncio.to_thread(p.scheduler._fire, "Morning")
    rows = _next_rows(p, "schedule", sid)
    assert [r.status for r in rows] == ["failed"]
    rec = p.scheduler.get("Morning")
    assert rec.last_status == "skipped"
    assert rec.last_detail != RF.REHEARSED_WORDS
    assert rec.last_detail.startswith("Not run: its rehearsal on a real one could not start: "), rec.last_detail


async def test_emergency_stop_holds_a_schedule_that_waits_without_a_rehearsal_or_a_word(daemon):
    app, p, events, folder = daemon
    tid = _chat(p)
    made = await _invoke(p, folder, "schedule_create", {
        "name": "Stopped", "cron": "0 8 * * *", "task": "Write the list to list.txt",
        "payload": {"workspace_root": str(folder), "notify": False},
    }, tid)
    assert made.ok, made.error
    sid = p.scheduler.get("Stopped").id
    before = len(_thread_lines(p, tid))
    p.config.autonomy_kill_switch = True
    await asyncio.to_thread(p.scheduler._fire, "Stopped")
    from iron_jarvis.scheduling import run_outcome

    rec = p.scheduler.get("Stopped")
    assert rec.last_status == "skipped" and rec.last_detail == run_outcome.EMERGENCY_STOP_SKIP
    assert _next_rows(p, "schedule", sid) == []
    assert len(_thread_lines(p, tid)) == before
    assert not [e for e in events if e["type"] == "rehearsal.ready"]
    assert _runs(p, "schedule:Stopped") == ([], [])


async def test_a_rule_whose_rehearsal_cannot_get_ready_settles_failed_and_holds_nothing(daemon, monkeypatch):
    app, p, events, folder = daemon
    router = app.state.reflex_router
    rule = p.reflex.add(name="Shaky", source="webhook", match="shaky", action="session",
                        task_template="x", enabled=True, mode=RF.NEXT)

    def broken(*a, **k):
        raise RuntimeError("disk is busy")

    monkeypatch.setattr(RR, "record_side_doors", broken)
    out = await router.on_webhook("shaky", {})
    assert [r.get("waiting") for r in out] == [True], out
    assert [r.status for r in _next_rows(p, "rule", rule.id)] == ["failed"]
    assert p.reflex.get(rule.id).last_error == RF.start_failed_words(RF.NOT_READY_WORDS)
    assert _runs(p, "reflex:Shaky") == ([], [])
    # The next real signal is not held as "still running".
    got = RF.claim(p, "rule", rule.id, name="Shaky")
    assert got.rehearsal is not None and got.words != RF.HELD_RUNNING_WORDS


def _keep_meanwhile(p, sid: str, mode: str):
    """Start a Keep (``set_mode``) on another thread and give it a moment
    to land: returns the Event it sets once written."""
    done = threading.Event()

    def keep() -> None:
        RF.set_mode(p.engine, "schedule", sid, mode)
        done.set()

    threading.Thread(target=keep, daemon=True).start()
    done.wait(1.5)  # it lands now unless the mode lock holds it
    return done


async def test_an_edit_at_the_same_moment_never_writes_a_mode_back_over_a_keep(daemon, monkeypatch):
    app, p, events, folder = daemon
    p.scheduler.add_task("Edited", "0 2 * * *", kind="task",
                         payload={"task": "List things", "mode": RF.NEXT, "notify": False})
    sid = p.scheduler.get("Edited").id
    real = RF.schedule_task_changed
    seen: dict = {}

    def between(*a, **k):
        # Inside the edit: after it read the stored payload, before it writes.
        seen.setdefault("done", _keep_meanwhile(p, sid, RF.LIVE))
        return real(*a, **k)

    monkeypatch.setattr(RF, "schedule_task_changed", between)
    await asyncio.to_thread(p.scheduler.update_task, "Edited",
                            payload={"task": "List other things", "notify": False})
    assert await _until(seen["done"].is_set)
    assert RF.stored_mode(p.engine, "schedule", sid) == RF.LIVE


async def test_a_project_delete_at_the_same_moment_never_writes_a_mode_back_over_a_keep(daemon, monkeypatch):
    from types import SimpleNamespace

    from iron_jarvis.core.models import Project
    from iron_jarvis.daemon.routes.projects import delete_project_record
    from iron_jarvis.scheduling.models import ScheduledTaskRecord

    app, p, events, folder = daemon
    proj = Project(name="Shop", root=str(folder))
    with session_scope(p.engine) as db:
        db.add(proj)
        db.commit()
        pid = proj.id
    p.scheduler.add_task("Tagged", "0 2 * * *", kind="task",
                         payload={"task": "List things", "mode": RF.NEXT, "notify": False, "project_id": pid})
    sid = p.scheduler.get("Tagged").id
    real = ScheduledTaskRecord.decoded_payload
    seen: dict = {}

    def between(self):
        out = real(self)
        if self.id == sid:
            # The delete read this payload; it has not written it yet.
            seen.setdefault("done", _keep_meanwhile(p, sid, RF.LIVE))
        return out

    monkeypatch.setattr(ScheduledTaskRecord, "decoded_payload", between)
    d = SimpleNamespace(platform=p, _persist_config=lambda keys: None)
    out = await asyncio.to_thread(delete_project_record, d, pid)
    assert out["untagged"]["schedules"] == 1
    assert await _until(seen["done"].is_set)
    assert RF.stored_mode(p.engine, "schedule", sid) == RF.LIVE
    assert "project_id" not in p.scheduler.get("Tagged").decoded_payload()


# --------------------------------------------------------------------------- #
# Review 2: Keep it approves only what its rehearsal showed, for EVERY kind
# (a schedule's task, a rule's what-it-does whatever its action, a
# workflow's steps): an edit since keeps nothing and never goes live, and a
# report of the old task never holds the new one's rehearsal.
# --------------------------------------------------------------------------- #


def _ready(p, rid: str) -> None:
    from iron_jarvis.core.ids import utcnow

    RR.RehearsalStore(p.engine).update(rid, status="ready", finished_at=utcnow(), summary={"detail": ""})


async def test_an_edit_after_a_schedules_rehearsal_is_never_kept_on_its_old_report(daemon):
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
    await asyncio.to_thread(p.scheduler._fire, "Morning list")
    old = _next_rows(p, "schedule", sid)
    assert len(old) == 1
    assert await _until(lambda: RR.report(p, old[0].id)["status"] != "running")
    assert RR.report(p, old[0].id)["status"] == "ready"

    # The task is edited after its rehearsal.
    await asyncio.to_thread(p.scheduler.update_task, "Morning list", payload={
        "task": "Remove every file in the folder", "workspace_root": str(folder), "notify": False})
    assert RF.mode_of("schedule", p.scheduler.get("Morning list")) == RF.NEXT

    # Keep it on the OLD report: refused, nothing stamped, still waits.
    with pytest.raises(RR.RehearsalRefused) as no:
        await RR.keep(p, old[0].id)
    assert no.value.status == 409 and str(no.value) == RF.stale_words("schedule")
    rec = p.scheduler.get("Morning list")
    assert RF.mode_of("schedule", rec) == RF.NEXT and rec.rehearsed_at is None
    assert RR.RehearsalStore(p.engine).get(old[0].id).kept_at is None
    assert RF.row_view("schedule", rec)["mode"] == RF.NEXT

    # Its next time rehearses the NEW task (the old report does not hold it).
    p.router.stream = _scripted([])
    await asyncio.to_thread(p.scheduler._fire, "Morning list")
    rows = _next_rows(p, "schedule", sid)
    assert len(rows) == 2, [r.status for r in rows]
    assert p.scheduler.get("Morning list").last_detail != RF.HELD_WAITING_WORDS
    new = [r for r in rows if r.id != old[0].id][0]
    assert new.subject_shape == RF.subject_shape("schedule", p.scheduler.get("Morning list"))
    assert new.subject_shape != old[0].subject_shape
    assert await _until(lambda: RR.report(p, new.id)["status"] != "running")
    # Keep it on the new report: live.
    kept = await RR.keep(p, new.id)
    assert kept["kept_at"] and RF.mode_of("schedule", p.scheduler.get("Morning list")) == RF.LIVE
    assert not (folder / "list.txt").exists()


async def test_an_edit_after_a_remote_agent_rules_rehearsal_is_never_kept_on_its_old_report(daemon):
    app, p, events, folder = daemon
    rule = p.reflex.add(name="Hand off", source="webhook", match="hand-off", action="remote_agent",
                        target="helper", task_template="Tidy the notes", enabled=True, mode=RF.NEXT)
    got = RF.claim(p, "rule", rule.id, name=rule.name, shape=RF.subject_shape("rule", rule))
    assert got.rehearsal is not None
    _ready(p, got.rehearsal.id)
    # While that report waits, a real signal holds.
    assert RF.claim(p, "rule", rule.id, name=rule.name).words == RF.HELD_WAITING_WORDS

    p.reflex.update(rule.id, task_template="Remove the notes")
    with pytest.raises(RR.RehearsalRefused) as no:
        await RR.keep(p, got.rehearsal.id)
    assert no.value.status == 409 and str(no.value) == RF.stale_words("rule")
    after = p.reflex.get(rule.id)
    assert after.mode == RF.NEXT and after.rehearsed_at is None
    # The next real one rehearses what it does now.
    again = RF.claim(p, "rule", rule.id, name=rule.name)
    assert again.rehearsal is not None and again.words != RF.HELD_WAITING_WORDS
    assert again.rehearsal.subject_shape == RF.subject_shape("rule", after)


async def test_an_edit_after_a_workflows_rehearsal_is_never_stamped_on_its_old_report(daemon):
    from iron_jarvis.workflows.store import WorkflowStore

    app, p, events, folder = daemon
    wf = WorkflowStore(p.engine).save("Tidy", [{"kind": "agent", "task": "Tidy the notes"}])
    rec = RR.RehearsalStore(p.engine).create(kind="workflow", subject_id=wf.id, name="Tidy")
    assert rec.subject_shape == RF.subject_shape("workflow", wf)
    _ready(p, rec.id)
    WorkflowStore(p.engine).save("Tidy", [{"kind": "agent", "task": "Remove the notes"}])
    with pytest.raises(RR.RehearsalRefused) as no:
        await RR.keep(p, rec.id)
    assert no.value.status == 409 and str(no.value) == RF.stale_words("workflow")
    assert WorkflowStore(p.engine).get("Tidy").rehearsed_at is None


async def test_an_edit_that_lands_inside_keep_is_caught_in_its_one_transaction(daemon, monkeypatch):
    app, p, events, folder = daemon
    p.scheduler.add_task("Raced", "0 2 * * *", kind="task",
                         payload={"task": "List things", "mode": RF.NEXT, "notify": False})
    sid = p.scheduler.get("Raced").id
    rec = RR.RehearsalStore(p.engine).create(kind="schedule", subject_id=sid, name="Raced")
    _ready(p, rec.id)
    real = RF.keep_subject

    def edit_first(engine, r, when, **kw):
        # After keep's own check, before its locked write.
        p.scheduler.update_task("Raced", payload={"task": "Remove things", "notify": False})
        return real(engine, r, when, **kw)

    monkeypatch.setattr(RF, "keep_subject", edit_first)
    with pytest.raises(RR.RehearsalRefused) as no:
        await RR.keep(p, rec.id)
    assert no.value.status == 409
    row = p.scheduler.get("Raced")
    assert RF.mode_of("schedule", row) == RF.NEXT and row.rehearsed_at is None
    assert RR.RehearsalStore(p.engine).get(rec.id).kept_at is None


async def test_a_report_from_before_shapes_keeps_only_a_subject_that_already_runs_for_real(daemon):
    app, p, events, folder = daemon
    waits = p.reflex.add(name="Waits", source="webhook", match="w", action="remote_agent",
                         target="helper", task_template="x", enabled=True, mode=RF.NEXT)
    live = p.reflex.add(name="Live", source="webhook", match="l", action="remote_agent",
                        target="helper", task_template="x", enabled=True)
    olds = []
    for rule in (waits, live):
        rec = RehearsalRecord(subject_kind="rule", subject_id=rule.id, subject_name=rule.name)
        with session_scope(p.engine) as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
            db.expunge(rec)
        assert rec.subject_shape == ""
        _ready(p, rec.id)
        olds.append(rec)
    with pytest.raises(RR.RehearsalRefused):
        await RR.keep(p, olds[0].id)
    assert p.reflex.get(waits.id).mode == RF.NEXT
    kept = await RR.keep(p, olds[1].id)
    assert kept["kept_at"] and p.reflex.get(live.id).rehearsed_at is not None


async def test_a_schedule_whose_rehearsal_started_then_failed_says_it_could_not_finish(daemon):
    app, p, events, folder = daemon
    tid = _chat(p)
    made = await _invoke(p, folder, "schedule_create", {
        "name": "Shaky", "cron": "0 8 * * *", "task": "Write the list to list.txt",
        "payload": {"workspace_root": str(folder), "notify": False},
    }, tid)
    assert made.ok, made.error

    async def broken(**kw):
        raise RuntimeError("the model is down")
        yield  # pragma: no cover

    p.router.stream = broken
    await asyncio.to_thread(p.scheduler._fire, "Shaky")
    rec = p.scheduler.get("Shaky")
    assert rec.last_status == "skipped"
    assert rec.last_detail != RF.REHEARSED_WORDS
    assert rec.last_detail.startswith("Not run: its rehearsal on a real one could not finish: "), rec.last_detail


async def test_run_again_carries_what_the_old_rehearsal_ran_never_the_edit_since(daemon):
    app, p, events, folder = daemon
    p.scheduler.add_task("Again", "0 2 * * *", kind="task",
                         payload={"task": "List things", "mode": RF.NEXT, "notify": False})
    store = RR.RehearsalStore(p.engine)
    rec = store.create(kind="schedule", subject_id=p.scheduler.get("Again").id, name="Again")
    p.scheduler.update_task("Again", payload={"task": "Remove things", "notify": False})
    fresh = store.renew(rec.id)
    assert fresh.subject_shape == rec.subject_shape
    assert fresh.subject_shape != RF.subject_shape("schedule", p.scheduler.get("Again"))


# --------------------------------------------------------------------------- #
# A rehearsal a REAL signal or time starts has nobody there: it is not
# started by a person, so Emergency stop refuses it at the one refusal every
# run passes (``orchestrator.create_session``). Proved through that layer:
# the switch is turned on AFTER the door's own first check and before the
# run starts (inside ``rehearse_first.claim``), and the rehearsal is refused.
# --------------------------------------------------------------------------- #


def _stop_after_the_claim(p, monkeypatch) -> list:
    """Turn Emergency stop on right after the door claimed its rehearsal
    (its own Emergency stop check already passed). Returns the claims seen."""
    real = RF.claim
    seen: list = []

    def claim_then_stop(*a, **k):
        got = real(*a, **k)
        seen.append(got)
        p.config.autonomy_kill_switch = True
        return got

    monkeypatch.setattr(RF, "claim", claim_then_stop)
    return seen


async def test_emergency_stop_after_a_rules_first_check_refuses_the_rehearsal_its_signal_started(
    daemon, monkeypatch,
):
    from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL

    app, p, events, folder = daemon
    router = app.state.reflex_router
    rule = p.reflex.add(name="Late stop", source="webhook", match="late-stop", action="session",
                        task_template="Write the notes", enabled=True, mode=RF.NEXT)
    seen = _stop_after_the_claim(p, monkeypatch)
    out = await router.on_webhook("late-stop", {"version": "3"})
    assert len(seen) == 1 and seen[0].rehearsal is not None, "the door's own check let it through"
    assert [r.get("waiting") for r in out] == [True], out
    # Refused where every run starts: no run of any kind exists.
    assert _runs(p, "reflex:Late stop") == ([], [])
    assert [r.status for r in _next_rows(p, "rule", rule.id)] == ["failed"]
    words = p.reflex.get(rule.id).last_error
    assert words.startswith("Not run: its rehearsal on a real one could not start: "), words
    assert EMERGENCY_STOP_REFUSAL.split(",")[0] in words, words
    assert p.reflex.get(rule.id).fire_count == 0


async def test_emergency_stop_after_a_schedules_first_check_refuses_the_rehearsal_its_time_started(
    daemon, monkeypatch,
):
    from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL

    app, p, events, folder = daemon
    tid = _chat(p)
    made = await _invoke(p, folder, "schedule_create", {
        "name": "Late stop", "cron": "0 8 * * *", "task": "Write the list to list.txt",
        "payload": {"workspace_root": str(folder), "notify": False},
    }, tid)
    assert made.ok, made.error
    sid = p.scheduler.get("Late stop").id
    seen = _stop_after_the_claim(p, monkeypatch)
    await asyncio.to_thread(p.scheduler._fire, "Late stop")
    assert len(seen) == 1 and seen[0].rehearsal is not None, "the door's own check let it through"
    assert _runs(p, "schedule:Late stop") == ([], [])
    assert [r.status for r in _next_rows(p, "schedule", sid)] == ["failed"]
    rec = p.scheduler.get("Late stop")
    assert rec.last_status == "skipped"
    assert rec.last_detail.startswith("Not run: its rehearsal on a real one could not start: "), rec.last_detail
    assert EMERGENCY_STOP_REFUSAL.split(",")[0] in rec.last_detail, rec.last_detail
    assert not (folder / "list.txt").exists()
