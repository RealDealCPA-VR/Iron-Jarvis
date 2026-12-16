"""Remote: an ask for your OK reaches a destination only while Remote is on.

The owner's report: a coding session's ask for permission went to Slack at
once, unasked. Now ``config.remote_asks`` (the composer's Remote chip beside
the model name, off by default) decides:

* OFF: the notifier sends an ``approval.requested`` to NO destination, and
  ``comm/prompts`` registers no phone answer for it (a reply from Slack cannot
  answer an ask that was never sent there);
* ON: both as before;
* a notifier no platform built (no reader bound) keeps asks as before, and a
  reader that fails reads as OFF (a fault never sends an ask out);
* the platform's notifier reads the live setting, so a press applies at once;
* ``GET /comm/channels`` says the switch, so the chip can show it.
"""

from __future__ import annotations

from iron_jarvis.comm import MockChannel, Notifier
from iron_jarvis.comm.notifier import remote_asks_on
from iron_jarvis.comm.prompts import PendingPromptStore, handle_workflow_waiting
from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.settings import schema as _schema


class ChatMockChannel(MockChannel):
    supports_inbound = True

    def has_credentials(self) -> bool:
        return True


CHAT_CFG = {"inbound_enabled": True, "chat_enabled": True, "allowed_senders": ["777"]}


def _ask(approval_id: str = "apr_r1") -> dict:
    return {
        "type": "approval.requested",
        "payload": {"approval_id": approval_id, "tool": "shell", "args": {}, "timeout_s": 0},
    }


def _notifier(on: "bool | None") -> tuple[Notifier, MockChannel]:
    mock = MockChannel()
    n = Notifier()
    n.add_channel("slack", mock)
    if on is not None:
        n.remote_asks = lambda: on
    return n, mock


def test_remote_off_sends_no_ask_to_any_destination():
    n, mock = _notifier(False)
    assert not n.on_event(_ask())
    assert mock.sent == []


def test_remote_on_sends_the_ask_as_before():
    n, mock = _notifier(True)
    out = n.on_event(_ask())
    assert out and out["slack"]["ok"]
    assert len(mock.sent) == 1 and "shell" in mock.sent[0]


def test_remote_gates_only_asks_not_other_alerts():
    n, mock = _notifier(False)
    out = n.on_event({"type": "session.completed", "payload": {"summary": "done"}, "session_id": "s1"})
    assert out and out["slack"]["ok"]
    assert len(mock.sent) == 1


def test_unbound_reader_keeps_asks_and_a_failing_reader_reads_off():
    n, _ = _notifier(None)
    assert remote_asks_on(n) is True

    def boom() -> bool:
        raise RuntimeError("config unreadable")

    n.remote_asks = boom
    assert remote_asks_on(n) is False


def _register(platform, on: bool) -> tuple[list, PendingPromptStore]:
    ch = ChatMockChannel(dict(CHAT_CFG))
    n = Notifier()
    n.add_channel("tg", ch)
    n.remote_asks = lambda: on
    tstore = CommThreadStore(platform.engine)
    pstore = PendingPromptStore(platform.engine)
    tstore.resolve("tg", "777", "Val")
    out = handle_workflow_waiting(_ask(), store=pstore, notifier=n, thread_store=tstore)
    return out, pstore


def test_remote_off_registers_no_phone_answer(platform):
    out, pstore = _register(platform, False)
    assert out == []
    assert pstore.newest_open("tg", "777") is None


def test_remote_on_registers_the_phone_answer(platform):
    out, pstore = _register(platform, True)
    assert len(out) == 1
    assert pstore.newest_open("tg", "777") is not None


def test_the_platform_notifier_reads_the_live_setting_and_starts_off(platform):
    assert platform.config.remote_asks is False
    assert remote_asks_on(platform.notifier) is False
    platform.config.remote_asks = True
    assert remote_asks_on(platform.notifier) is True


def test_the_setting_is_one_schema_row_that_asks_from_chat_when_turned_on():
    row = _schema.get("remote_asks")
    assert row.type == "bool" and row.group == "connections"
    assert row.floor_when == (True,)
    assert row.section == "Notifications"


def test_channels_route_says_the_switch_and_the_writer_flips_it(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path)))
    assert client.get("/comm/channels").json().get("remote_asks") is False
    r = client.put("/settings/values", json={"values": {"remote_asks": True}})
    assert r.status_code == 200, r.text
    assert client.get("/comm/channels").json().get("remote_asks") is True
    assert client.get("/settings/values").json()["values"]["remote_asks"] is True


def _seed_session(platform, origin: str) -> str:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Session

    row = Session(task="rename the client files", origin=origin)
    with session_scope(platform.engine) as db:
        db.add(row)
        db.commit()
        return row.id


def test_work_started_from_a_destination_asks_back_there_alone_while_remote_is_off(platform):
    sid = _seed_session(platform, "comm:tg")
    slack, tg = MockChannel(), MockChannel()
    n = Notifier()
    n.add_channel("slack", slack)
    n.add_channel("tg", tg)
    n.remote_asks = lambda: False
    n.engine = platform.engine
    event = {**_ask(), "session_id": sid}

    out = n.on_event(event)

    assert out and list(out) == ["tg"] and out["tg"]["ok"]
    assert len(tg.sent) == 1 and slack.sent == []

    # ...and that one destination may answer it; no other may.
    ch = ChatMockChannel(dict(CHAT_CFG))
    other = ChatMockChannel(dict(CHAT_CFG))
    n2 = Notifier()
    n2.add_channel("tg", ch)
    n2.add_channel("slack", other)
    n2.remote_asks = lambda: False
    tstore = CommThreadStore(platform.engine)
    pstore = PendingPromptStore(platform.engine)
    tstore.resolve("tg", "777", "Val")
    tstore.resolve("slack", "777", "Val")
    rows = handle_workflow_waiting(event, store=pstore, notifier=n2, thread_store=tstore)
    assert [r["channel"] for r in rows] == ["tg"]


def test_work_started_on_this_pc_sends_nothing_while_remote_is_off(platform):
    sid = _seed_session(platform, "")
    n, mock = _notifier(False)
    n.engine = platform.engine
    assert not n.on_event({**_ask(), "session_id": sid})
    assert mock.sent == []
