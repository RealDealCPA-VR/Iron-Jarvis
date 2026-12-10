"""H-14 (closing the kind H-12 found): where a wrong "not Local only" would
send a chat's words, audio or files off this PC, the chat's switch is read
FAIL CLOSED.

``egress.thread_local_only`` answers "not Local only" when its read fails.
These callers meant to fail closed ("an unreadable one counts as on") but
read through it, so the failure never reached their own ``except``:

* a phone voice note heard by the speech service chosen for voice
  (``comm/inbound`` ``_hear``, and the answer "1" that sends the waiting
  ones);
* a recording sent a minute at a time to a speech service
  (``recording_jobs._transcribe_service``), and who writes its notes
  (``_local_only_of`` behind ``notes_outlook`` and ``_notes``; the card's
  "Write the notes" press, ``notes_after_yes``);
* an event's words posted to an outbound webhook or put in a phone line
  (``core/events.event_is_local_only``, read by both);
* the night's one notice (``routes/night._mark_local_only``);
* a reply's checks, kept home when its chat is Local only
  (``checks/turn.reply_is_local_only``).

Each now reads ``egress.thread_local_only_or_unread``. The read fails inside
the real reader: the chat's saved setup cannot be parsed (H-12's own
unreadable case), so the old reader answers "not Local only" for the very
same chat. No test reaches a real service: every outside address is a
recording double.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event, EventType
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.documents import recording as R
from iron_jarvis.documents import recording_jobs as J
from iron_jarvis.providers import egress
from tests._fakes.phone_files import message, run
from tests._fakes.recordings import CLOUD_CHOICE, Deps, wav
from tests.test_leap10a_voice_note import OPENAI, _rig, speech  # noqa: F401 — the shared fixture
from tests.test_leap33a_notes_check import _heard, _Router

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

#: A saved setup that cannot be parsed: the switch cannot be read.
UNREADABLE = "{not json"
SECRET = "Hartley's 2025 return: refund of 4,210.55"


def _engine(tmp_path: Path, tid: str, setup: str = UNREADABLE):
    engine = make_engine(tmp_path / "h14.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id=tid, title="Hartley refund", messages_json="[]", setup_json=setup))
        db.commit()
    return engine


def _unreadable(engine, tid: str) -> None:
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.setup_json = UNREADABLE
        db.add(row)
        db.commit()
    assert egress.thread_local_only(engine, tid) is False, "the old reader: 'not Local only'"
    assert egress.thread_local_only_or_unread(engine, tid) is True


def _the_read_fails(monkeypatch) -> None:
    """The chat's switch cannot be read: the real reader's row read raises
    (H-12's own way). For the phone, whose own door rewrites a chat's setup
    (its working folder) before the voice note is heard."""

    def unreadable(_setup_json):
        raise OSError("the database could not be read")

    monkeypatch.setattr(egress, "setup_says_local_only", unreadable)


def test_the_fail_closed_reader_says_yes_only_for_on_or_unread(tmp_path):
    engine = _engine(tmp_path, "thr_x", "{}")
    assert egress.thread_local_only_or_unread(engine, "thr_x") is False
    assert egress.thread_local_only_or_unread(engine, "") is False, "no chat: nothing to keep home"
    assert egress.thread_local_only_or_unread(engine, "no-such-chat") is False
    egress.set_thread_local_only(engine, "thr_x", True)
    assert egress.thread_local_only_or_unread(engine, "thr_x") is True
    _unreadable(engine, "thr_x")


# --------------------------------------------------------------------------- #
# a phone voice note
# --------------------------------------------------------------------------- #


def test_a_phone_voice_note_is_not_sent_to_the_speech_service_when_the_switch_cannot_be_read(
        platform, tmp_path, monkeypatch, speech):  # noqa: F811
    from iron_jarvis.daemon.routes import voice as voice_routes

    root, fake, poll, turn = _rig(platform, tmp_path, model=None, backend=OPENAI)
    platform.config.phone_voice_service = "yes"
    _the_read_fails(monkeypatch)
    seen: list = []
    real = voice_routes.transcribe_clip

    async def spy(d, **kw):
        seen.append(kw.get("local_only"))
        if not kw.get("local_only"):
            return {"text": "buy milk"}  # never the real service
        return await real(d, **kw)

    monkeypatch.setattr(voice_routes, "transcribe_clip", spy)
    run(poll)
    assert seen == [True], "the voice note went to the service as an ordinary chat's"
    assert speech.calls == []
    assert any("local only" in t.lower() and "OpenAI" in t for t in fake.texts), fake.texts
    assert turn.calls == []


def test_the_answer_that_sends_waiting_voice_notes_sends_none_when_the_switch_cannot_be_read(
        platform, tmp_path, monkeypatch, speech):  # noqa: F811
    root, fake, poll, turn = _rig(platform, tmp_path, model=None, backend=OPENAI)
    run(poll)  # asks which service (the chat is ordinary)
    assert speech.calls == [] and len(fake.texts) == 1, fake.texts
    _the_read_fails(monkeypatch)
    fake.updates = [message(11, text="1")]
    run(poll)
    assert speech.calls == [], "the waiting voice note went to OpenAI"
    assert any("local only" in t.lower() and "OpenAI" in t for t in fake.texts[1:]), fake.texts
    assert turn.calls == []


# --------------------------------------------------------------------------- #
# a recording
# --------------------------------------------------------------------------- #


def test_a_recording_is_not_sent_to_a_speech_service_when_the_switch_cannot_be_read(tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import voice as voice_routes

    engine = _engine(tmp_path, "thr_rec")
    deps = Deps(SimpleNamespace(config=SimpleNamespace(voice_transcribe_model="")), model=None, backend=OPENAI)
    monkeypatch.setattr(J, "_DEPS", deps)
    clip = wav(tmp_path / "call.wav", 150.0, rate=16000)
    ws = tmp_path / "work"
    ws.mkdir()
    t, n = R.target_paths(ws, clip.name)
    tr = R.choose_transcriber("voice_service", OPENAI, None, local_only=False)
    env = J.Env(engine=engine, event_bus=None, config=SimpleNamespace(home=tmp_path / "home"))
    state = J.new_state(source=clip, sha256="x", workspace=ws, thread_id="thr_rec", turn_id="turn1",
                        local_only=False, transcriber=tr, transcript=t, notes=n)
    job = J.Job(state=state, env=env, transcriber=tr)
    real = voice_routes.transcribe_clip
    calls: list = []

    async def spy(d, **kw):
        calls.append(bool(kw.get("local_only")))
        if not kw.get("local_only"):
            return {"text": "a piece"}  # never the real service
        return await real(d, **kw)  # refuses OpenAI under Local only, sending nothing

    monkeypatch.setattr(voice_routes, "transcribe_clip", spy)
    asyncio.run(J._run(job))
    assert calls == [True], "a piece went to OpenAI as an ordinary chat's"
    assert job.state["status"] == J.STATUS_FAILED
    assert "local only" in job.state["error"].lower() and "OpenAI" in job.state["error"]


def _notes_job(tmp_path, monkeypatch, *, setup: str):
    router = _Router("anthropic", {"anthropic"})
    job = _heard(tmp_path, router=router)
    job.env = J.Env(engine=_engine(tmp_path, "thr_a", setup), event_bus=None, config=job.env.config,
                    router_resolver=lambda: router)
    asked: list[bool] = []

    def choice(r, c, local_only, chat=None):
        asked.append(bool(local_only))
        return None if local_only else dict(CLOUD_CHOICE)

    monkeypatch.setattr(J, "notes_choice", choice)
    return job, router, asked


def test_a_recordings_notes_never_go_to_a_cloud_model_when_the_switch_cannot_be_read(tmp_path, monkeypatch):
    job, router, asked = _notes_job(tmp_path, monkeypatch, setup=UNREADABLE)
    asyncio.run(J._notes(job))
    assert asked == [True], "who writes the notes was chosen as for an ordinary chat"
    assert job.state["status"] != J.STATUS_ASK and not J.card_of(job.state).get("offer"), job.state.get("status")
    assert router.model.calls == []


def test_the_write_the_notes_press_sends_nothing_when_the_switch_cannot_be_read(tmp_path, monkeypatch):
    job, router, asked = _notes_job(tmp_path, monkeypatch, setup="{}")
    asyncio.run(J._notes(job))
    assert job.state["status"] == J.STATUS_ASK, "the control: an ordinary chat is offered the cloud model"
    _unreadable(job.env.engine, "thr_a")
    out = asyncio.run(J.notes_after_yes(job.env, job.id, provider="anthropic", model=None, thread_id="thr_a",
                                        local_only=False))
    assert out["ok"] is False, out
    assert asked[-1] is True
    assert router.model.calls == [], "the transcript went to Claude"
    assert not J.consent_given(job.env.home, "thr_a", "anthropic")


# --------------------------------------------------------------------------- #
# an event's words: a webhook and the phone
# --------------------------------------------------------------------------- #


def _finished(tid: str) -> Event:
    return Event(type=EventType.CHAT_TURN_FINISHED, payload={
        "thread_id": tid, "turn_id": "t1", "title": SECRET, "seconds": 400, "outcome": "done",
    })


def test_an_events_words_reach_no_webhook_when_the_chats_switch_cannot_be_read(tmp_path, monkeypatch):
    from iron_jarvis.webhooks import outbound as outbound_mod
    from iron_jarvis.webhooks.outbound import OutboundWebhooks

    engine = _engine(tmp_path, "thr_hook", "{}")
    posted: list[dict] = []
    # The address is a recording double; its check (a DNS lookup) is not the subject here.
    monkeypatch.setattr(outbound_mod, "assert_safe_webhook_url", lambda *a, **k: None)
    out = OutboundWebhooks(engine, lambda u, p, h: posted.append(p) or {"status": 200})
    out.register("notify", "https://example.com/hook", [EventType.CHAT_TURN_FINISHED])
    # The control: an ordinary chat's event is posted.
    out.on_event(_finished("thr_hook"))
    assert len(posted) == 1 and SECRET in json.dumps(posted[0])
    _unreadable(engine, "thr_hook")
    deliveries = out.on_event(_finished("thr_hook"))
    assert len(posted) == 1, "the event was posted to an address outside this PC"
    assert deliveries and deliveries[0].get("skipped") == "local_only", deliveries


def test_a_phone_line_carries_no_words_when_the_chats_switch_cannot_be_read(tmp_path):
    from iron_jarvis.comm.channels import MockChannel
    from iron_jarvis.comm.notifier import Notifier

    engine = _engine(tmp_path, "thr_phone")
    n = Notifier()
    ch = MockChannel()
    n.add_channel("phone", ch)
    n.engine = engine
    n.event_types.add(EventType.CHAT_TURN_FINISHED)
    n.on_event(_finished("thr_phone"))
    assert ch.sent, "the control: the line is sent"
    assert "Hartley" not in ch.sent[-1], ch.sent


# --------------------------------------------------------------------------- #
# the night's one notice
# --------------------------------------------------------------------------- #


async def test_the_nights_notice_carries_no_words_of_a_task_whose_chats_switch_cannot_be_read(tmp_path):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night_morning as M

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    try:
        with session_scope(p.engine) as db:
            db.add(ChatThreadRecord(id="thr_night", title="acme", messages_json="[]", setup_json=UNREADABLE))
            db.commit()
        notices: list[dict] = []
        p.event_bus.add_handler(
            lambda ev: notices.append(dict(ev.payload or {})) if ev.type == EventType.BUILD_NIGHT_SUMMARY else None)
        row = M.summary_row({
            "id": "t1", "thread_id": "thr_night", "words": "TASK-L: merge acme into globex", "folder": "C:/p",
            "branch": "ij/task-l-merge-acme-into-globex-1a2b", "state": "done", "ran_s": 1.0, "notes": [],
            "morning": {},
        })
        assert M.make_summary(p.engine, "2026-12-09", [row])
        assert await night_routes._announce_once(p, "2026-12-09") is True
        assert len(notices) == 1, notices
        text = json.dumps(notices[0])
        assert "acme" not in text and "globex" not in text, text
    finally:
        p.scheduler.shutdown()


# --------------------------------------------------------------------------- #
# a reply's checks
# --------------------------------------------------------------------------- #


def test_a_replys_checks_are_kept_home_when_its_chats_switch_cannot_be_read(tmp_path):
    """A reply's checks name its files (and their text's figures): kept home
    (``kept_home``) when its chat is Local only, so no reply of a chat that
    is not Local only is handed them. The writer for a reply nobody waits
    on (``_checked_later``) reads the chat through ``reply_is_local_only``."""
    from sqlmodel import select

    from iron_jarvis.checks import turn as T
    from iron_jarvis.checks.record import CheckRecord

    engine = _engine(tmp_path, "thr_rows", "{}")
    made = tmp_path / "plan.txt"
    made.write_text("The plan: three steps.\n", encoding="utf-8")

    def rows(turn: str) -> list:
        with session_scope(engine) as db:
            return list(db.exec(select(CheckRecord).where(CheckRecord.turn_id == turn)))

    # The control: an ordinary chat's rows are not kept home.
    assert T._checked_later(engine, "turn-plain", "thr_rows", [str(made)], None, None, True, lambda: 0.0) > 0
    assert {r.kept_home for r in rows("turn-plain")} == {False}
    _unreadable(engine, "thr_rows")
    assert T._checked_later(engine, "turn-h14", "thr_rows", [str(made)], None, None, True, lambda: 0.0) > 0
    got = rows("turn-h14")
    assert got and {r.kept_home for r in got} == {True}, "its checks were not kept home"
