"""Idea 39, phase 39-c: reports into a phone conversation (the mechanism).

Review 1: no door in the app points a record at a phone conversation yet
(the phone's own chat arms no ask-tier record tool, a run the phone started
is low trust and carries no chat, the Chat page sends a phone conversation
through that same lane, and the Reports to control offers no chooser), so
these tests set the target through ``chat_delivery.set_report_target`` (the
writer behind ``POST /reports/target``) and the Handbook promises none of it.

A schedule that reports to a phone conversation (a daemon-owned chat with
its destination) writes each report through the comm store, its one writer,
and out to the destination:

* the first report asks once, "Send this schedule's reports to Telegram?",
  answered with 1 or 2 like every other question there; nothing of the report
  leaves the PC before a Yes;
* Yes sends its newest report and every later one; No keeps them on the PC;
* a second report on the same day folds into the day's line and is not sent
  again;
* never for Local only work (the phone chat set to Local only, or the
  report's words kept home), never to a person the destination no longer
  allows;
* a report in the phone chat is said to a model as a report (fenced), never
  as Iron Jarvis's own words.

Every destination is a stand-in (a Telegram that answers from memory): no
test reaches a real phone channel. Through the real app factory, the real
schedule run, the real comm store and the real phone door.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents import chat_delivery as cd
from iron_jarvis.comm import report_phone as RP
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters import mock as M
from iron_jarvis.providers.adapters.base import LLMResponse
from tests._fakes.phone_back import FakeTelegramBack, telegram_back
from tests._fakes.phone_code import prompts, text
from tests._fakes.phone_files import ME, run

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

FRIDAY = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
WORDS = ["Prices today: paper 10, ink 20.", "Prices today: paper 12, ink 20.", "Prices today: paper 13, ink 21."]
ASK = "Send this schedule's reports to Telegram?"


class Model:
    def __init__(self) -> None:
        self.n = 0

    def __call__(self, messages, tools, system=""):
        words = WORDS[min(self.n, len(WORDS) - 1)]
        self.n += 1
        return LLMResponse(text=words)


@pytest.fixture
def phone(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    monkeypatch.setattr(M.MockLLMAdapter, "_default_behavior", staticmethod(Model()))
    for name in list(p.notifier.channels()):
        p.notifier.remove_channel(name)
    fake = FakeTelegramBack([])
    p.notifier.add_channel("tg", telegram_back(fake))
    poll = app.state.inbound_poller
    thread = poll.thread_store.resolve("tg", str(ME), "Val")
    p.scheduler.add_task("Friday prices", "0 9 * * 5", kind="task", payload={"task": "check the prices"})
    rec = p.scheduler.get("Friday prices")
    out = cd.set_report_target(p.engine, "schedule", rec.id, thread.id)
    assert out["ok"], out
    c = TestClient(app)
    yield type("S", (), {"app": app, "p": p, "fake": fake, "poll": poll, "tid": thread.id, "rid": rec.id,
                         "client": c})
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _fire(s, monkeypatch, day):
    monkeypatch.setattr(cd, "_now", lambda day=day: day)
    out = s.client.post("/schedules/Friday prices/run")
    assert out.status_code == 200, out.text


def _lines(s) -> list[dict]:
    with session_scope(s.p.engine) as db:
        return json.loads(db.get(ChatThreadRecord, s.tid).messages_json or "[]")


def _reports(s) -> list[dict]:
    return [m for m in _lines(s) if m.get("reportFrom")]


def _sent(s) -> list[str]:
    return list(s.fake.texts)


def _answer(s, words: str, n: int = 1):
    s.fake.updates.append(text(900 + n, words))
    run(s.poll)


def test_the_first_report_lands_in_the_phone_chat_and_asks_once(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    reports = _reports(s)
    assert len(reports) == 1 and WORDS[0] in reports[0]["content"]
    sent = _sent(s)
    assert len(sent) == 1 and ASK in sent[0] and "1. Yes" in sent[0] and "2. No" in sent[0]
    assert WORDS[0] not in sent[0], "nothing of the report leaves before a Yes"
    asked = prompts(s.p, RP.PROMPT_KIND)
    assert len(asked) == 1 and asked[0].ref_id == f"schedule:{s.rid}"
    # The next report waits for the answer: no second question.
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert len(_reports(s)) == 2 and len(_sent(s)) == 1


def test_yes_sends_the_newest_report_and_every_later_one(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    _answer(s, "1")
    assert "come here from now on" in _sent(s)[-2]
    assert WORDS[0] in _sent(s)[-1], "its newest report, by itself"
    # The report stays a report in the chat: the reply never repeats it as
    # Iron Jarvis's own words.
    own = [m for m in _lines(s) if m.get("role") == "assistant" and not m.get("reportFrom")]
    assert not any(WORDS[0] in str(m.get("content")) for m in own)
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert WORDS[1] in _sent(s)[-1]
    n = len(_sent(s))
    # The same day again: one line a day per record, folded, not sent again.
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7, hours=2))
    assert len(_reports(s)) == 2
    assert len(_sent(s)) == n


def test_no_keeps_them_on_the_pc(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    _answer(s, "2")
    assert "stay in this chat" in _sent(s)[-1]
    n = len(_sent(s))
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert len(_reports(s)) == 2
    assert len(_sent(s)) == n
    assert not any(WORDS[1] in t for t in _sent(s))


def test_a_local_only_phone_chat_never_sends_or_asks(phone, monkeypatch):
    s = phone
    with session_scope(s.p.engine) as db:
        row = db.get(ChatThreadRecord, s.tid)
        row.setup_json = json.dumps({"local_only": True})
        db.add(row)
        db.commit()
    _fire(s, monkeypatch, FRIDAY)
    assert len(_reports(s)) == 1
    assert _sent(s) == []
    assert prompts(s.p, RP.PROMPT_KIND) == []


def test_after_yes_local_only_still_never_sends(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    _answer(s, "1")
    n = len(_sent(s))
    with session_scope(s.p.engine) as db:
        row = db.get(ChatThreadRecord, s.tid)
        setup = json.loads(row.setup_json)
        setup["local_only"] = True
        row.setup_json = json.dumps(setup)
        db.add(row)
        db.commit()
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert len(_reports(s)) == 2
    assert len(_sent(s)) == n


def test_a_report_whose_words_stay_home_is_never_sent(phone):
    s = phone
    from iron_jarvis.comm.threads import CommThreadStore

    CommThreadStore(s.p.engine).set_report_out(s.tid, f"schedule:{s.rid}", RP.SAID_YES)
    line = cd.report_line({"kind": "schedule", "name": "Friday prices", "id": s.rid, "words": "kept words",
                           "outcome": "Done", "key": "schedule:test:1"})
    assert line is not None
    out = RP.write(s.p.engine, s.p.event_bus, s.tid, line,
                   {**line["reportFrom"], cd.REPORT_WORDS_HOME: True}, platform=s.p)
    assert out["appended"] == 1 and out["phone"] == "local_only"
    assert _sent(s) == []


def test_a_person_the_destination_no_longer_allows_gets_nothing(phone, monkeypatch):
    s = phone
    s.p.notifier.remove_channel("tg")
    s.p.notifier.add_channel("tg", telegram_back(s.fake, allowed_senders=["123"]))
    _fire(s, monkeypatch, FRIDAY)
    assert len(_reports(s)) == 1
    assert _sent(s) == []


def test_a_report_in_the_phone_chat_is_said_as_a_report(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    body = s.poll.thread_store.history_body(s.tid)
    said = [m for m in body if WORDS[0] in m["content"]]
    assert said and said[0]["content"].startswith('[Report from your schedule "Friday prices"')


def test_pointing_it_at_the_phone_chat_again_asks_again(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    _answer(s, "2")
    assert cd.set_report_target(s.p.engine, "schedule", s.rid, "")["ok"]
    assert cd.set_report_target(s.p.engine, "schedule", s.rid, s.tid)["ok"]
    from iron_jarvis.comm.threads import CommThreadStore

    assert CommThreadStore(s.p.engine).report_out(s.tid, f"schedule:{s.rid}") == ""


def test_an_answer_after_it_stopped_reporting_there_changes_nothing(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    assert cd.set_report_target(s.p.engine, "schedule", s.rid, "")["ok"]
    _answer(s, "1")
    assert "no longer reports to this chat" in _sent(s)[-1]
    assert not any(WORDS[0] in t for t in _sent(s))


def test_a_schedule_made_in_the_phone_chat_reports_there_and_start_doors_still_refuse_it(phone, tmp_path):
    """The tool itself, called with the phone chat as its chat: no turn in
    the app reaches this today (see the module docstring)."""
    import asyncio

    from iron_jarvis.scheduling.tools import ScheduleCreateTool
    from iron_jarvis.tools.base import ToolContext

    s = phone
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=s.p.config,
                      event_bus=s.p.event_bus, engine=s.p.engine, thread_id=s.tid)
    r = asyncio.run(ScheduleCreateTool(s.p).execute(
        {"name": "Phone prices", "cron": "0 9 * * 1", "task": "check the prices"}, ctx))
    assert r.ok, r.error
    assert s.p.scheduler.get("Phone prices").chat_thread_id == s.tid
    # Starting work in a chat (39-b) still takes a chat on the Chat page only.
    assert cd.stampable_chat(s.p.engine, s.tid) == ""


def test_a_question_that_did_not_reach_the_phone_is_asked_again_next_time(phone, monkeypatch):
    s = phone
    real = RP._send
    down = {"on": True}
    monkeypatch.setattr(RP, "_send", lambda ch, words, sender: False if down["on"] else real(ch, words, sender))
    _fire(s, monkeypatch, FRIDAY)
    from iron_jarvis.comm.threads import CommThreadStore

    assert CommThreadStore(s.p.engine).report_out(s.tid, f"schedule:{s.rid}") == ""
    down["on"] = False
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert ASK in _sent(s)[-1]


def test_yes_after_a_chat_turned_local_only_sends_nothing(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    with session_scope(s.p.engine) as db:
        row = db.get(ChatThreadRecord, s.tid)
        row.setup_json = json.dumps({**json.loads(row.setup_json or "{}"), "local_only": True})
        db.add(row)
        db.commit()
    _answer(s, "1")
    assert not any(WORDS[0] in t for t in _sent(s))


def test_an_answer_to_a_question_forgotten_since_claims_no_change(phone, monkeypatch):
    """Review 1: the record pointed away and back while the question was open
    forgets its answer; a 1 then writes nothing, so it says nothing changed
    and sends nothing."""
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    assert ASK in _sent(s)[-1]
    assert cd.set_report_target(s.p.engine, "schedule", s.rid, "")["ok"]
    assert cd.set_report_target(s.p.engine, "schedule", s.rid, s.tid)["ok"]
    _answer(s, "1")
    last = _sent(s)[-1]
    assert "no longer open, so nothing changed" in last, last
    assert "come here from now on" not in last
    assert not any(WORDS[0] in t for t in _sent(s))
    from iron_jarvis.comm.threads import CommThreadStore

    assert CommThreadStore(s.p.engine).report_out(s.tid, f"schedule:{s.rid}") == ""


def test_a_question_left_unanswered_past_a_day_is_asked_again(phone, monkeypatch):
    """Review 1 (note 5): an expired question does not leave the record
    waiting for good: its next report asks again, and a late answer to the old
    one is not taken."""
    from iron_jarvis.comm.models import PendingPromptRecord
    from sqlmodel import select

    s = phone
    _fire(s, monkeypatch, FRIDAY)
    n_asked = sum(ASK in t for t in _sent(s))
    assert n_asked == 1
    with session_scope(s.p.engine) as db:
        rows = db.exec(select(PendingPromptRecord).where(PendingPromptRecord.kind == RP.PROMPT_KIND)).all()
        assert len(rows) == 1
        rows[0].created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=25)
        db.add(rows[0])
        db.commit()
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert sum(ASK in t for t in _sent(s)) == 2, _sent(s)
    with session_scope(s.p.engine) as db:
        rows = db.exec(select(PendingPromptRecord).where(PendingPromptRecord.kind == RP.PROMPT_KIND)).all()
        assert sorted(r.status for r in rows) == ["expired", "open"], [r.status for r in rows]


def test_a_question_still_open_is_not_asked_twice(phone, monkeypatch):
    s = phone
    _fire(s, monkeypatch, FRIDAY)
    _fire(s, monkeypatch, FRIDAY + timedelta(days=7))
    assert sum(ASK in t for t in _sent(s)) == 1, _sent(s)
