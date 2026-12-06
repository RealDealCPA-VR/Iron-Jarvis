"""03-b (build-out plan R3.35, idea 03; D-03.2): A SUGGESTION ON YOUR TWO-WAY
DESTINATION, ANSWERED WITH A NUMBER.

Off until the owner turns on "Send suggestions to <service>" (the setting
names the service, never a phone). Then each NEW suggestion from the owner's
own record goes ONCE to each two-way destination they talk to Iron Jarvis
from, its one sentence only, answered with a number through the SAME approve
and reject routes the page presses: 1 Yes (only where a Yes starts the work
there; a Yes that opens a chat is given on the PC), 2 No, 3 Stop suggesting
this kind (that kind's switch off, with Undo). Never a Local only one, never
a client's folder, never under Emergency stop, never one that is no longer
true (withdrawn first), never twice.

Every destination is a stand-in (a Telegram that answers from memory): no
test reaches a real phone channel. Through the real app factory, the real
suggestion pass, the real phone door and the real routes.
"""

from __future__ import annotations

import itertools
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.comm import prompts as P
from iron_jarvis.comm.channels import TelegramChannel
from iron_jarvis.comm.models import PendingPromptRecord
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.motivation import notice_phone as NP
from iron_jarvis.motivation import notices as N
from iron_jarvis.motivation.models import ProposalRecord
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.settings.schema import BY_KEY
from iron_jarvis.workmap.index import work_map
from tests._fakes.phone_back import FakeTelegramBack, telegram_back
from tests._fakes.phone_code import text
from tests._fakes.phone_files import BOT_TOKEN, ME, TG_CFG, run
from tests.test_work_notice_line import _failed_run

pytestmark = pytest.mark.usefixtures("no_network")

STRANGER = 999
_IDS = itertools.count(500)


class _Orch:
    """Records the run a Yes starts (no agent runs)."""

    def __init__(self):
        self.calls: list[dict] = []

    async def create_session(self, task, agent_type, **kw):
        self.calls.append({"task": task, **kw})
        return SimpleNamespace(id="session_000000000002", input_tokens=0, output_tokens=0)

    async def run_session(self, sid):
        return SimpleNamespace(id=sid, input_tokens=0, output_tokens=0)

    def register_running(self, *a):
        pass


@pytest.fixture
def phone(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform

    async def fake_complete(*, system, messages, tools=None, **kw):
        return RouteResult(LLMResponse(text="OK.", usage={"input_tokens": 1, "output_tokens": 1}), "mock", "mock")

    monkeypatch.setattr(p.router, "complete", fake_complete)
    # Stand-in destinations only: a two-way Telegram that answers from memory.
    for name in list(p.notifier.channels()):
        p.notifier.remove_channel(name)
    fake = FakeTelegramBack([])
    p.notifier.add_channel("tg", telegram_back(fake))
    poll = app.state.inbound_poller
    poll.thread_store.resolve("tg", str(ME), "Val")  # the owner talks to Iron Jarvis there
    s = SimpleNamespace(app=app, d=app.state.d, platform=p, engine=p.engine, home=p.config.home,
                        client=TestClient(app), tmp=tmp_path, fake=fake, poll=poll)
    s.wm = work_map(s.engine, s.home)
    s.intake = str(tmp_path / "Work" / "Intake")
    Path(s.intake).mkdir(parents=True, exist_ok=True)
    return s


def _on(s, on: bool = True) -> None:
    s.platform.config.notice_to_destination = on


def _stalled(s) -> ProposalRecord:
    """One waiting suggestion whose Yes opens a chat (work that failed)."""
    _failed_run(s, s.intake)
    assert N.pass_once(s.platform)["made"] == 1
    return _rows(s)[-1]


def _watcher(s, name: str = "Inbox") -> tuple[ProposalRecord, str]:
    """One waiting suggestion whose Yes starts the work (a watcher's files)."""
    from iron_jarvis.sentinels.models import SentinelRecord

    folder = str(s.tmp / "Work" / name)
    Path(folder).mkdir(parents=True, exist_ok=True)
    with session_scope(s.engine) as db:
        w = db.exec(select(SentinelRecord).where(SentinelRecord.name == name)).first()
        if w is None:
            w = SentinelRecord(name=name, kind="file", config_json=json.dumps({"path": folder}), enabled=True,
                               task="File the new statements")
            db.add(w)
            db.commit()
            db.refresh(w)
        db.expunge(w)
    row = N.mint_watcher(s.platform, w, [{"path": str(Path(folder) / f"scan-{next(_IDS)}.pdf")}])
    assert row is not None
    return row, folder


def _rows(s) -> list[ProposalRecord]:
    with session_scope(s.engine) as db:
        return list(db.exec(select(ProposalRecord).where(ProposalRecord.source == "notice")
                            .order_by(ProposalRecord.created_at)))


def _row(s, pid: str) -> ProposalRecord:
    with session_scope(s.engine) as db:
        row = db.get(ProposalRecord, pid)
        db.expunge(row)
        return row


def _prompts(s) -> list[PendingPromptRecord]:
    with session_scope(s.engine) as db:
        return [r for r in db.exec(select(PendingPromptRecord)) if r.kind == P.SUGGESTION_KIND]


def _say(s, words: str, sender: int = ME) -> list[dict]:
    s.fake.updates = [text(next(_IDS), words, sender=sender)]
    return run(s.poll)


# --------------------------------------------------------------------------- #
# 1. off until turned on; then once, the sentence only, numbered
# --------------------------------------------------------------------------- #
def test_off_until_the_owner_turns_it_on(phone):
    assert phone.platform.config.notice_to_destination is False
    d = BY_KEY[NP.SETTING]
    assert d.type == "bool" and d.floor_when == (True,)  # from chat it asks every time
    row = _stalled(phone)
    assert phone.fake.sent == [] and _prompts(phone) == []
    assert _row(phone, row.id).phoned_at is None
    # Turning it on later sends nothing for what already waits: only NEW ones.
    _on(phone)
    N.pass_once(phone.platform)
    assert phone.fake.sent == []


def test_a_new_suggestion_goes_once_with_its_sentence_and_the_numbers(phone):
    _on(phone)
    row = _stalled(phone)
    (sent,) = phone.fake.sent
    assert sent["chat_id"] in (ME, str(ME))
    assert sent["text"] == NP.message_words(row.title, N.HOW_CHAT)
    assert sent["text"].startswith("Iron Jarvis noticed something in your work: “Tidy the intake folder” failed")
    assert "\n2. No\n3. Stop suggesting this kind\n" in sent["text"] and "1. Yes" not in sent["text"]
    # Only the sentence leaves the PC: never a fact line, a file or a folder path.
    for fact in row.decoded_evidence():
        if fact["text"] not in row.title:
            assert fact["text"] not in sent["text"]
    assert phone.intake not in sent["text"]
    (prompt,) = _prompts(phone)
    assert prompt.ref_id == row.id and json.loads(prompt.options_json) == NP.OPTIONS
    assert _row(phone, row.id).phoned_at is not None
    # The phone chat on the PC shows the same line.
    tid = phone.poll.thread_store.resolve("tg", str(ME), "").id
    assert sent["text"] in [m["content"] for m in phone.poll.thread_store.history_body(tid)]
    # Never twice: the same suggestion again sends nothing.
    assert NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store, notifier=phone.platform.notifier) == []
    assert len(phone.fake.sent) == 1


def test_the_prompt_kind_is_one_word_on_both_sides():
    assert NP.PROMPT_KIND == P.SUGGESTION_KIND == "suggestion"


# --------------------------------------------------------------------------- #
# 2. the numbered answers go through the page's own routes
# --------------------------------------------------------------------------- #
def test_two_answers_no(phone):
    _on(phone)
    row = _stalled(phone)
    res = _say(phone, "2")
    assert res[0]["status"] == "suggestion_answered", res
    assert phone.fake.texts[-1].endswith(NP.SAID_NO)
    assert _row(phone, row.id).status == "rejected"
    assert phone.platform.config.notice_stalled_work is True  # a plain No changes no setting
    (prompt,) = _prompts(phone)
    assert prompt.status == "answered"


def _two_nos_on_record(s, kind: str = "stalled_work") -> None:
    """Two No answers to ``kind`` already on record (next leaps 03-d)."""
    now = utcnow()
    with session_scope(s.engine) as db:
        for n in range(2):
            db.add(ProposalRecord(
                title=f"An earlier {kind} suggestion", source="notice", kind=kind,
                subject_key=f"test:earlier-{next(_IDS)}", status="rejected", risk="low",
                created_at=now - timedelta(days=9), decided_at=now - timedelta(days=8, hours=n),
            ))
        db.commit()


def test_two_on_the_third_no_in_a_row_hears_the_question_through_the_poller(phone):
    """03-d through the REAL two-way door: the poller builds the reply the
    destination gets. The third No in a row for one kind hears "Stop
    suggesting this kind?" and where to answer it."""
    _two_nos_on_record(phone)
    _on(phone)
    row = _stalled(phone)
    res = _say(phone, "2")
    assert res[0]["status"] == "suggestion_answered", res
    reply = phone.fake.texts[-1]
    assert reply.endswith(
        f"{NP.SAID_NO} That is your third No in a row to work that did not finish. "
        "Stop suggesting this kind? Answer 3 on the next suggestion about work that did not finish, "
        "or turn them off in Settings › Automation."
    ), reply
    assert _row(phone, row.id).status == "rejected"
    assert phone.platform.config.notice_stalled_work is True  # the question switches nothing off
    (prompt,) = _prompts(phone)
    assert prompt.status == "answered"


def test_two_on_a_first_no_hears_no_question_through_the_poller(phone):
    _on(phone)
    _stalled(phone)
    _say(phone, "2")
    assert phone.fake.texts[-1].endswith(NP.SAID_NO)
    assert "Stop suggesting this kind?" not in phone.fake.texts[-1]


def test_three_stops_the_kind_through_the_settings_writer_with_undo(phone):
    from iron_jarvis.core.models import UndoJournal

    _on(phone)
    row = _stalled(phone)
    res = _say(phone, "3")
    assert res[0]["status"] == "suggestion_answered", res
    assert "won't suggest work that did not finish again" in phone.fake.texts[-1]
    assert _row(phone, row.id).status == "rejected"
    assert phone.platform.config.notice_stalled_work is False
    with session_scope(phone.engine) as db:
        undo = [json.loads(u.pre_inline) for u in db.exec(
            select(UndoJournal).where(UndoJournal.tool == "update_settings"))]
    assert {"notice_stalled_work": True} in [u["prior"] for u in undo], undo


def test_one_on_a_suggestion_that_opens_a_chat_is_answered_on_the_pc(phone):
    _on(phone)
    row = _stalled(phone)
    res = _say(phone, "1")
    assert res[0]["status"] == "answer_usage", res
    assert phone.fake.texts[-1].endswith(NP.YES_ON_PC)
    assert _row(phone, row.id).status == "pending"
    (prompt,) = _prompts(phone)
    assert prompt.status == "open"  # still answerable with 2 or 3
    assert _say(phone, "2")[0]["status"] == "suggestion_answered"


def test_one_starts_a_watchers_work_through_the_approve_route_and_emergency_stop_refuses_it(phone, monkeypatch):
    _on(phone)
    orch = _Orch()
    monkeypatch.setattr(phone.platform.intent, "orchestrator", orch)
    row, folder = _watcher(phone)
    assert "\n1. Yes\n2. No\n3. Stop suggesting this kind\nReply with a number." in phone.fake.texts[-1]
    phone.platform.config.autonomy_kill_switch = True
    res = _say(phone, "1")
    assert res[0]["status"] == "suggestion_refused", res
    # The app's word, Emergency stop, never the engine's "kill switch" (03-b review).
    assert phone.fake.texts[-1].endswith(NP.STOPPED_ON), phone.fake.texts[-1]
    assert "Emergency stop is on" in NP.STOPPED_ON and "kill switch" not in phone.fake.texts[-1].lower()
    assert orch.calls == []
    assert _row(phone, row.id).status == "pending"  # it still waits on Improvements
    phone.platform.config.autonomy_kill_switch = False
    row2, _ = _watcher(phone, "Statements")
    res = _say(phone, "1")
    assert res[0]["status"] == "suggestion_answered", res
    assert phone.fake.texts[-1].endswith(NP.STARTED)
    (made,) = orch.calls
    assert made["workspace_root"] == str(phone.tmp / "Work" / "Statements")
    assert _row(phone, row2.id).status == "executed"


def test_an_answer_given_on_the_pc_closes_the_phones_question(phone):
    _on(phone)
    row = _stalled(phone)
    assert phone.client.post(f"/proposals/{row.id}/reject").status_code == 200
    prompt, _gone = phone.poll._fresh_open_prompt_ex("tg", str(ME))
    assert prompt is None
    (rec,) = _prompts(phone)
    assert rec.status == "expired"


def test_a_no_on_a_suggestion_answered_on_the_pc_that_moment_hears_plain_words(phone, monkeypatch):
    """03-d review 2, through the REAL poller and the real reject route: the
    suggestion is answered on the PC in the moment between the phone's
    question check and its No. The route refuses (409, in plain words) and
    the destination hears the phone's own sentence, never the row's status."""
    _on(phone)
    row = _stalled(phone)
    real = NP.answer_full

    async def answered_meanwhile(d, pid, said):
        with session_scope(phone.engine) as db:
            rec = db.get(ProposalRecord, pid)
            rec.status = "approved"
            db.add(rec)
            db.commit()
        return await real(d, pid, said)

    monkeypatch.setattr(NP, "answer_full", answered_meanwhile)
    res = _say(phone, "2")
    assert res[0]["status"] == "suggestion_refused", res
    reply = phone.fake.texts[-1]
    assert reply.endswith(NP.NOT_WAITING), reply
    assert "proposal" not in reply and "approved" not in reply
    assert _row(phone, row.id).status == "approved"


def test_a_question_older_than_a_day_is_closed(phone):
    _on(phone)
    _stalled(phone)
    (rec,) = _prompts(phone)
    assert NP.prompt_fresh(phone.engine, rec) is True
    assert NP.prompt_fresh(phone.engine, rec, now=utcnow() + NP.PROMPT_TTL + timedelta(minutes=1)) is False


def test_a_stranger_can_neither_hear_nor_answer(phone):
    _on(phone)
    phone.poll.thread_store.resolve("tg", str(STRANGER), "Someone")  # not on the allowlist
    row = _stalled(phone)
    assert [m["chat_id"] for m in phone.fake.sent] in ([ME], [str(ME)])
    _say(phone, "2", sender=STRANGER)
    assert _row(phone, row.id).status == "pending"


# --------------------------------------------------------------------------- #
# 3. never Local only, never a client's folder, never past Emergency stop
# --------------------------------------------------------------------------- #
def _local_only(s, pid: str) -> None:
    with session_scope(s.engine) as db:
        row = db.get(ProposalRecord, pid)
        row.local_only = True
        row.phoned_at = None
        db.add(row)
        db.commit()


def test_a_local_only_suggestion_is_never_sent(phone):
    row = _stalled(phone)  # made while off: nothing sent
    _on(phone)
    _local_only(phone, row.id)
    assert NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store, notifier=phone.platform.notifier) == []
    # The bus's own Local only stamp on the event sends nothing either.
    event = {"type": "autonomy.proposed", "payload": {"proposal_id": row.id, "source": "notice",
                                                      "local_only": True}}
    assert NP.deliver(event, platform=phone.platform, store=phone.poll.prompt_store,
                      notifier=phone.platform.notifier) == []
    assert phone.fake.sent == [] and _row(phone, row.id).phoned_at is None


def test_a_suggestion_about_a_clients_folder_is_never_sent(phone, monkeypatch):
    from iron_jarvis.workmap import keys
    from iron_jarvis.workmap.clients import ClientRoot, names, store

    key = keys.folder_key(keys.home_folder(phone.intake))
    cmap = store.ClientMap(
        version=1, confirmed=(ClientRoot("client_00000000000b", "Intake Co", key, phone.intake),), waiting=(),
        names={"client_00000000000b": ("Intake Co", names.signature("Intake Co"), ())}, waiting_names={},
    )
    monkeypatch.setattr(store, "load_map", lambda engine: cmap)
    _on(phone)
    row = _stalled(phone)
    assert phone.fake.sent == [] and _row(phone, row.id).phoned_at is None

    def broken(engine):
        raise store.ClientsUnreadable("no")

    monkeypatch.setattr(store, "load_map", broken)  # unsure: a client's, for all we know
    assert NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store, notifier=phone.platform.notifier) == []
    assert phone.fake.sent == []


def test_nothing_is_sent_under_emergency_stop_or_with_the_kind_off(phone):
    row = _stalled(phone)
    _on(phone)
    for key, value in (("autonomy_kill_switch", True), ("notice_stalled_work", False), ("notice_work", False)):
        old = getattr(phone.platform.config, key)
        setattr(phone.platform.config, key, value)
        try:
            assert NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store,
                               notifier=phone.platform.notifier) == [], key
        finally:
            setattr(phone.platform.config, key, old)
    assert phone.fake.sent == []
    assert len(NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store,
                           notifier=phone.platform.notifier)) == 1


def test_a_suggestion_no_longer_true_is_withdrawn_before_it_is_sent(phone):
    row = _stalled(phone)
    _on(phone)
    _failed_run(phone, phone.intake, days_ago=0.01)  # newer work in that folder: it was picked up
    assert NP.send_one(phone.platform, row.id, store=phone.poll.prompt_store, notifier=phone.platform.notifier) == []
    assert phone.fake.sent == []
    assert _row(phone, row.id).status == "withdrawn"


def test_a_destination_that_is_not_two_way_gets_nothing(phone):
    one_way = FakeTelegramBack([])
    phone.platform.notifier.add_channel("tg-alerts", TelegramChannel(
        {**TG_CFG, "chat_enabled": False}, http_post=one_way.post, http_get=one_way.get,
        http_get_bytes=one_way.get_bytes, secret_resolver=lambda n: BOT_TOKEN if n == "tg_token" else None,
    ))
    phone.poll.thread_store.resolve("tg-alerts", str(ME), "Val")
    _on(phone)
    _stalled(phone)
    assert len(phone.fake.sent) == 1 and one_way.sent == []


# --------------------------------------------------------------------------- #
# 4. the setting names the service, never a phone
# --------------------------------------------------------------------------- #
def _label(s) -> str:
    rows = s.client.get("/settings/schema").json()["settings"]
    return next(r["label"] for r in rows if r["key"] == NP.SETTING)


def test_the_setting_names_the_service(phone):
    assert _label(phone) == "Send suggestions to Telegram"
    from iron_jarvis.comm.channels import SlackChannel

    phone.platform.notifier.add_channel("team", SlackChannel(
        {"token_secret": "sl", "channel": "C1", "inbound_enabled": True, "chat_enabled": True,
         "allowed_senders": ["U1"]}, secret_resolver=lambda n: "not-a-real-value" if n == "sl" else None,
    ))
    assert _label(phone) == "Send suggestions to Slack and Telegram"
    for name in list(phone.platform.notifier.channels()):
        phone.platform.notifier.remove_channel(name)
    assert _label(phone) == NP.LABEL_BASE == BY_KEY[NP.SETTING].label
    for label in (NP.LABEL_BASE, NP.LABEL_NAMED, BY_KEY[NP.SETTING].label):
        assert "phone" not in label.lower()
