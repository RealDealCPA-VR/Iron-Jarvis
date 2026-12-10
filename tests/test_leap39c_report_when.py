"""Idea 39, phase 39-c: "Only tell me when something changed".

Through the real app (``create_app``), its schedule tool, its scheduler and
its orchestrator. The model is the demo model with its answer swapped for a
stand-in that reads its own prompt: given its last report ("Your last
report"), it says ``NO CHANGE``; otherwise it reports the prices. The clock
for the report's day is injected (``chat_delivery._now``).

* a ``changed`` schedule fired twice on the same data leaves ONE report (the
  done-when line of the phase);
* ``changed_brief`` leaves one short line, said by the app, not the model;
* the run is believed only when the ledger agrees: a run that says NO CHANGE
  but made a file is a full report;
* the first fire has nothing to compare with and is a full report;
* a fire with new data reports again, and only a FULL report that landed
  moves what the next fire compares with (compare-and-set);
* ``always`` (the default) is 39-a unchanged;
* only a schedule that runs a task takes it; ``schedule_update`` changes it on
  a card with Undo, and ``POST /reports/when`` answers what it was.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import chat_delivery as cd
from iron_jarvis.agents import report_shape as RS
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters import mock as M
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.scheduling.tools import ScheduleCreateTool
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

FRIDAY = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
PRICES = "check this supplier's prices and say what changed"
FIRST_WORDS = "Prices today: paper 10, ink 20."
NEW_WORDS = "Prices changed: paper 12 (was 10), ink 20."


class Model:
    """The demo model's answer, read from its own prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.new_data = False
        self.write_file = False

    def __call__(self, messages, tools, system=""):
        told = (system or "") + "\n".join(str(m.content or "") for m in messages)
        self.prompts.append(told)
        if any(m.role == "tool" for m in messages):
            return LLMResponse(text="NO CHANGE\nI wrote a note.")
        if self.write_file and "write_file" in {t["name"] for t in tools}:
            from iron_jarvis.providers.adapters.base import ToolCall

            return LLMResponse(tool_calls=[ToolCall(id="w1", name="write_file",
                                                    arguments={"path": "NOTE.md", "content": "x"})],
                               finish_reason="tool_use")
        if "Your last report" in told and not self.new_data:
            return LLMResponse(text="NO CHANGE\nI checked the same two prices; both are as before.")
        return LLMResponse(text=NEW_WORDS if self.new_data else FIRST_WORDS)


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    model = Model()
    monkeypatch.setattr(M.MockLLMAdapter, "_default_behavior", staticmethod(model))
    yield c, p, model
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _chat(p, title="Supplier prices") -> str:
    rec = ChatThreadRecord(title=title, messages_json=json.dumps(
        [{"role": "user", "content": "Check this supplier's prices every Friday"}]))
    with session_scope(p.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _messages(p, tid) -> list[dict]:
    with session_scope(p.engine) as db:
        return json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")


def _reports(p, tid) -> list[dict]:
    return [m for m in _messages(p, tid) if m.get("reportFrom")]


def _ctx(p, tmp_path, thread_id: str) -> ToolContext:
    return ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat",
                       config=p.config, event_bus=p.event_bus, engine=p.engine, thread_id=thread_id)


def _make(p, tmp_path, chat, when="changed", name="Friday prices"):
    args = {"name": name, "cron": "0 9 * * 5", "task": PRICES}
    if when is not None:
        args["report_when"] = when
    r = asyncio.run(ScheduleCreateTool(p).execute(args, _ctx(p, tmp_path, chat)))
    assert r.ok, r.error
    return r


def _fire(c, monkeypatch, day, name="Friday prices"):
    monkeypatch.setattr(cd, "_now", lambda day=day: day)
    out = c.post(f"/schedules/{name}/run")
    assert out.status_code == 200, out.text


def _week(n: int) -> datetime:
    return FRIDAY + timedelta(days=7 * n)


# --------------------------------------------------------------------------- #
# The done-when line.
# --------------------------------------------------------------------------- #


def test_a_changed_schedule_fired_twice_on_the_same_data_leaves_one_report(desk, tmp_path, monkeypatch):
    c, p, model = desk
    chat = _chat(p)
    r = _make(p, tmp_path, chat)
    assert "only when something changed" in r.output
    rec = p.scheduler.get("Friday prices")
    assert rec.report_when == "changed" and rec.chat_thread_id == chat
    _fire(c, monkeypatch, _week(0))
    _fire(c, monkeypatch, _week(1))
    reports = _reports(p, chat)
    assert len(reports) == 1, [m.get("content") for m in _messages(p, chat)]
    assert FIRST_WORDS in reports[0]["content"]
    # The second fire was given the first report's words to compare with.
    assert "Your last report" in model.prompts[-1] and FIRST_WORDS in model.prompts[-1]
    assert NO_MARK_OUT(reports)
    # It compares with the report that landed.
    assert p.scheduler.get("Friday prices").report_last_run_id == reports[0]["sessionId"]


def NO_MARK_OUT(reports) -> bool:
    return all("NO CHANGE" not in m["content"] for m in reports)


def test_new_data_reports_again_and_moves_what_it_compares_with(desk, tmp_path, monkeypatch):
    c, p, model = desk
    chat = _chat(p)
    _make(p, tmp_path, chat)
    _fire(c, monkeypatch, _week(0))
    _fire(c, monkeypatch, _week(1))
    model.new_data = True
    _fire(c, monkeypatch, _week(2))
    reports = _reports(p, chat)
    assert [NEW_WORDS in m["content"] for m in reports] == [False, True]
    assert p.scheduler.get("Friday prices").report_last_run_id == reports[1]["sessionId"]
    model.new_data = False
    _fire(c, monkeypatch, _week(3))
    assert len(_reports(p, chat)) == 2
    assert NEW_WORDS in model.prompts[-1], "the next fire compares with the newest report"


def test_changed_brief_writes_one_short_line_in_the_apps_words(desk, tmp_path, monkeypatch):
    c, p, _ = desk
    chat = _chat(p)
    _make(p, tmp_path, chat, when="changed_brief")
    _fire(c, monkeypatch, _week(0))
    first = p.scheduler.get("Friday prices").report_last_run_id
    _fire(c, monkeypatch, _week(1))
    reports = _reports(p, chat)
    assert len(reports) == 2
    assert reports[1]["content"].endswith(RS.NO_CHANGE_WORDS)
    assert "checked the same" not in reports[1]["content"], "the app's line, not the model's"
    # A short line is not a report to compare with.
    assert p.scheduler.get("Friday prices").report_last_run_id == first


def test_the_ledger_decides_a_run_that_made_a_file_is_reported(desk, tmp_path, monkeypatch):
    c, p, model = desk
    chat = _chat(p)
    _make(p, tmp_path, chat)
    _fire(c, monkeypatch, _week(0))
    model.write_file = True
    _fire(c, monkeypatch, _week(1))
    reports = _reports(p, chat)
    assert len(reports) == 2, [m.get("content") for m in reports]
    assert "NO CHANGE" not in reports[1]["content"], "the mark never reaches the chat"


def test_nothing_changed_needs_every_condition():
    from types import SimpleNamespace

    ok = SimpleNamespace(summary="NO CHANGE\nsame", status="completed", error=None)
    src = {"baseline": "session_1"}
    quiet = {"files": [], "error": None}
    assert RS.said_no_change("No change.") and RS.said_no_change("**NO CHANGE**\nx")
    assert not RS.said_no_change("No change in prices, but ink rose")
    assert not RS.nothing_changed(ok, quiet, {}), "nothing to compare with"
    assert not RS.nothing_changed(SimpleNamespace(summary="Prices rose", status="completed"), quiet, src)
    assert not RS.nothing_changed(ok, None, src), "no ledger: reported"


def test_the_first_fire_has_nothing_to_compare_with(desk, tmp_path, monkeypatch):
    c, p, model = desk
    chat = _chat(p)
    _make(p, tmp_path, chat)
    _fire(c, monkeypatch, _week(0))
    assert RS.NO_BASELINE_WORDS in model.prompts[0]
    assert len(_reports(p, chat)) == 1


def test_always_is_39a_unchanged(desk, tmp_path, monkeypatch):
    c, p, model = desk
    chat = _chat(p)
    _make(p, tmp_path, chat, when=None)
    assert p.scheduler.get("Friday prices").report_when == "always"
    _fire(c, monkeypatch, _week(0))
    _fire(c, monkeypatch, _week(1))
    assert len(_reports(p, chat)) == 2
    assert not any("Your last report" in t for t in model.prompts)


def test_the_baseline_moves_only_from_what_the_run_was_given(desk, tmp_path):
    _, p, _ = desk
    chat = _chat(p)
    _make(p, tmp_path, chat)
    rid = p.scheduler.get("Friday prices").id
    assert RS.note_reported(p.engine, "schedule", rid, "session_a", after="")
    # A slower run that started before session_a landed never puts itself back.
    assert not RS.note_reported(p.engine, "schedule", rid, "session_old", after="")
    assert p.scheduler.get("Friday prices").report_last_run_id == "session_a"
    assert RS.note_reported(p.engine, "schedule", rid, "session_b", after="session_a")


def test_only_a_task_schedule_takes_it(desk, tmp_path):
    c, p, _ = desk
    p.scheduler.add_task("Event one", "0 9 * * 1", kind="event", payload={"type": "x"})
    rid = p.scheduler.get("Event one").id
    out = RS.set_report_when(p.engine, "schedule", rid, "changed")
    assert out["ok"] is False and out["why"] == RS.NOT_A_TASK_WORDS
    bad = c.post("/reports/when", json={"kind": "schedule", "id": rid, "when": "changed"})
    assert bad.status_code == 400 and RS.NOT_A_TASK_WORDS in bad.text
    assert c.post("/reports/when", json={"kind": "watcher", "id": rid, "when": "changed"}).status_code == 400
    assert c.post("/reports/when", json={"kind": "schedule", "id": rid, "when": "weekly"}).status_code == 400
    chat = _chat(p)
    r = asyncio.run(ScheduleCreateTool(p).execute(
        {"name": "Ev", "cron": "0 9 * * 1", "kind": "event", "payload": {"type": "y"}, "report_when": "changed"},
        _ctx(p, tmp_path, chat)))
    assert not r.ok and p.scheduler.get("Ev") is None, "refused before anything is made"


def test_the_route_answers_what_it_was_for_the_undo(desk, tmp_path):
    c, p, _ = desk
    chat = _chat(p)
    _make(p, tmp_path, chat, when=None)
    rid = p.scheduler.get("Friday prices").id
    out = c.post("/reports/when", json={"kind": "schedule", "id": rid, "when": "changed"})
    assert out.status_code == 200, out.text
    assert out.json()["previous"] == "always" and out.json()["when"] == "changed"
    rows = {r["name"]: r for r in c.get("/schedules").json()["schedules"]}
    assert rows["Friday prices"]["report_when"] == "changed"
    back = c.post("/reports/when", json={"kind": "schedule", "id": rid, "when": "always"})
    assert back.json()["previous"] == "changed"
    assert p.scheduler.get("Friday prices").report_when == "always"


def test_schedule_update_changes_it_and_its_undo_puts_it_back(desk, tmp_path):
    from iron_jarvis.settings.records import ScheduleUpdateTool, restore_schedule, snap_schedule

    _, p, _ = desk
    chat = _chat(p)
    _make(p, tmp_path, chat, when=None)
    before = snap_schedule(p, "Friday prices")
    assert before["report_when"] == "always"
    r = asyncio.run(ScheduleUpdateTool(p).execute(
        {"name": "Friday prices", "report_when": "changed"}, _ctx(p, tmp_path, chat)))
    assert r.ok, r.error
    assert p.scheduler.get("Friday prices").report_when == "changed"
    restore_schedule(p, "Friday prices", before)
    assert p.scheduler.get("Friday prices").report_when == "always"
    bad = asyncio.run(ScheduleUpdateTool(p).execute(
        {"name": "Friday prices", "report_when": "hourly", "cron": "0 9 * * 1"}, _ctx(p, tmp_path, chat)))
    assert not bad.ok
    rec = p.scheduler.get("Friday prices")
    assert rec.cron == "0 9 * * 5", "checked before anything changed"
