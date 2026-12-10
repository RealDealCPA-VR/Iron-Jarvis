"""H-14 review: a chat TURN whose chat's Local only switch cannot be read
runs kept home, never on a guess that the chat is ordinary.

``egress.effective_local_only`` (both chat lanes, and the routes that work
for one chat) read the saved switch through ``egress.thread_local_only``,
which answers "not Local only" when its read fails. The page sends the
chat's switch with every turn, but the PHONE does not
(``comm/inbound`` builds ``ChatBody(messages=..., thread_id=...)``): a phone
message to a Local only chat whose switch could not be read went, with the
chat's history, to a cloud model. Now a read that fails is Local only, and
the refusal says what really happened, in its own words, with no "send
once" (the chat's apps held on it could not be read either).

Also the two readers that parsed a saved setup themselves
(``comm/files_back.work_is_local_only``, files back to the phone, and
``triggers/starts._chat_local_only``, a run's report): a setup that cannot
be parsed is a read that failed (H-12), never "not Local only".

The read fails inside the real reader: the chat's saved setup cannot be
parsed, or ``setup_says_local_only`` raises. No test reaches a real model
or service: the cloud model is a counting double.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.providers import egress
from tests._fakes.phone_files import chat_root, message, poller, run, telegram, FakeTelegram
from tests.test_local_only_chat_v1332 import _cloud_default, _save_thread, _sse, app  # noqa: F401

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

UNREADABLE = "{not json"


def _make_unreadable(engine, tid: str) -> None:
    with session_scope(engine) as db:
        row = db.get(ChatThreadRecord, tid)
        row.setup_json = UNREADABLE
        db.add(row)
        db.commit()
    assert egress.thread_local_only(engine, tid) is False, "the old reader: 'not Local only'"


def _unread_words(provider_name: str = "Claude") -> str:
    return egress.LOCAL_ONLY_UNREAD_SEND_WORDS.format(name=provider_name)


# --------------------------------------------------------------------------- #
# the phone: its body never carries the switch
# --------------------------------------------------------------------------- #


def test_a_phone_message_runs_kept_home_when_its_chats_switch_cannot_be_read(platform, tmp_path, monkeypatch):
    from iron_jarvis.daemon.chat_turn import local_only_scope_for

    chat_root(platform, tmp_path)
    scopes: list = []
    bodies: list = []

    async def turn(platform_, personas, body, **kw):
        # The door's own body, through the turn's own scope reader.
        bodies.append(body)
        scopes.append(await local_only_scope_for(platform_, body))
        return {"reply": "Done.", "provider": "mock", "model": "m", "tools_used": [],
                "escalate": False, "escalate_reason": "", "documents": []}

    fake = FakeTelegram([message(10, text="what did the refund come to?")])
    poll = poller(platform, telegram(fake), turn=turn)
    run(poll)
    assert len(scopes) == 1 and scopes[0].on is False, "the control: an ordinary phone chat is not kept home"
    tid = bodies[0].thread_id
    assert tid and bodies[0].local_only is False, "the phone's body never carries the switch"

    def unreadable(_setup_json):
        raise OSError("the database could not be read")

    monkeypatch.setattr(egress, "setup_says_local_only", unreadable)
    fake.updates = [message(11, text="and the year before?")]
    run(poll)
    assert len(scopes) == 2 and bodies[1].thread_id == tid
    assert scopes[1].on is True, "a phone message ran as an ordinary chat's when its switch could not be read"
    assert scopes[1].unread is True and scopes[1].allowed_once == ""


# --------------------------------------------------------------------------- #
# both chat lanes, a body that leaves the switch out
# --------------------------------------------------------------------------- #


def test_a_turn_that_names_an_unreadable_chat_sends_nothing_and_says_why(app):  # noqa: F811
    cloud = _cloud_default(app)
    client = TestClient(app)
    tid = _save_thread(client, {})
    body = {"messages": [{"role": "user", "content": "what is 2+2"}], "thread_id": tid}
    r = client.post("/chat", json=body)
    assert r.status_code == 200 and cloud.calls == 1, "the control: an ordinary chat reaches its model"

    _make_unreadable(app.state.platform.engine, tid)
    r = client.post("/chat", json=body)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == _unread_words(), r.json()
    assert r.json()["code"] == "local_only" and r.json()["provider"] == "", "no 'send once' on a guess"
    assert cloud.calls == 1, "the turn reached the cloud model"
    # Even with a one-message OK: the apps held on this chat could not be read.
    r = client.post("/chat", json={**body, "provider": "claude-cli", "allow_cloud_once": "claude-cli"})
    assert r.status_code == 409 and cloud.calls == 1, r.text

    r = client.post("/chat/stream", json=body)
    errors = [d for ev, d in _sse(r.text) if ev == "error"]
    assert errors and errors[-1]["detail"] == _unread_words(), r.text
    assert errors[-1]["provider"] == ""
    assert cloud.calls == 1, "the stream reached the cloud model"


def test_compacting_an_unreadable_chat_sends_nothing_and_says_why(app):  # noqa: F811
    cloud = _cloud_default(app)
    client = TestClient(app)
    tid = _save_thread(client, {})
    _make_unreadable(app.state.platform.engine, tid)
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " * 20} for i in range(30)]
    r = client.post("/chat/compact", json={"messages": msgs, "thread_id": tid})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == _unread_words() and r.json()["provider"] == ""
    assert cloud.calls == 0


def test_sharing_an_unreadable_chat_as_a_digest_sends_nothing_and_says_why(app):  # noqa: F811
    """The per-thread routes (share, remember, crystallize) read the saved
    setup themselves (``routes/chat._thread_scope_for``)."""
    cloud = _cloud_default(app)
    client = TestClient(app)
    tid = _save_thread(client, {})
    r = client.post(f"/chat/threads/{tid}/share", json={"mode": "compact"})
    assert r.status_code == 200 and cloud.calls == 1, ("the control: an ordinary chat's digest", r.text)
    _make_unreadable(app.state.platform.engine, tid)
    r = client.post(f"/chat/threads/{tid}/share", json={"mode": "compact"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == _unread_words() and r.json()["provider"] == ""
    assert cloud.calls == 1, "the chat's text reached the cloud model"


def test_the_ordinary_refusal_keeps_its_words_and_its_send_once():
    """Anti-vacuity: a chat that IS Local only keeps the words and the
    provider the page offers "send once" from."""
    with egress.local_only_scope(True):
        refused = egress.LocalOnlyRefused("claude-cli")
    assert str(refused).startswith("This chat is local only, so nothing was sent to Claude.")
    assert refused.payload()["provider"] == "claude-cli"
    with egress.local_only_scope(True, unread=True):
        refused = egress.LocalOnlyRefused("claude-cli")
    assert str(refused) == _unread_words() and refused.payload()["provider"] == ""


def test_effective_local_only_reads_a_failed_read_as_local_only(tmp_path):
    engine = make_engine(tmp_path / "h14.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id="thr_u", title="x", messages_json="[]", setup_json=UNREADABLE))
        db.add(ChatThreadRecord(id="thr_o", title="y", messages_json="[]", setup_json="{}"))
        db.commit()
    go = asyncio.run
    assert go(egress.effective_local_only(engine, False, "thr_u")) is True
    assert go(egress.effective_local_only_read(engine, False, "thr_u")) is None
    assert go(egress.effective_local_only(engine, False, "thr_o")) is False
    assert go(egress.effective_local_only(engine, False, "")) is False
    assert go(egress.effective_local_only(engine, False, "no-such-chat")) is False
    assert go(egress.effective_local_only(engine, True, "thr_o")) is True


# --------------------------------------------------------------------------- #
# the two readers that parsed a setup themselves
# --------------------------------------------------------------------------- #


def _engine_with(tmp_path: Path, setup: str):
    engine = make_engine(tmp_path / "h14r.db")
    init_db(engine)
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id="thr_r", title="x", messages_json="[]", setup_json=setup))
        db.commit()
    return engine


def test_files_go_back_to_the_phone_only_when_the_switch_was_read(tmp_path):
    from iron_jarvis.comm.files_back import work_is_local_only

    assert work_is_local_only(_engine_with(tmp_path / "a", "{}"), "thr_r") is False, "the control"
    assert work_is_local_only(_engine_with(tmp_path / "b", json.dumps({"local_only": True})), "thr_r") is True
    assert work_is_local_only(_engine_with(tmp_path / "c", UNREADABLE), "thr_r") is True, (
        "files went back to the phone from a chat whose switch could not be read")


def test_a_runs_report_reads_an_unreadable_chat_as_a_fault(tmp_path):
    from iron_jarvis.triggers.starts import _chat_local_only

    assert _chat_local_only(_engine_with(tmp_path / "a", "{}"), "thr_r") is False, "the control"
    with pytest.raises(ValueError):
        _chat_local_only(_engine_with(tmp_path / "b", UNREADABLE), "thr_r")


def test_the_words_are_in_the_vocabulary():
    root = Path(__file__).resolve().parents[1]
    text = (root / "VOCABULARY.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert _unread_words() in text
