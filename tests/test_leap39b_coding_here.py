"""Idea 39, phase 39-b: "Start a coding session here".

``POST /build/sessions`` with ``chat_thread_id`` and ``first_message`` (the
user's OWN request, sent by the press under a chat reply) makes the coding
session, starts its first turn with those words at once, keeps the chat in
the session's setup, writes the live card's line into the chat and, when the
reply ends, writes it home there as ONE report (kind ``coding_session``, the
ending from the turn's recorded status). Through the real app, routes and
turn registry; only the model is scripted.
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import start_here as SH
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import build as build_routes
from tests.test_build_sessions_v1367 import (
    CLAUDE,
    Script,
    asgi,
    messages_of,
    setup_of,
    until,
    wire,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

ASK = "build me a todo app in react"
REPLY = "Built the todo app: open index.html to try it."


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


@pytest.fixture()
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def _chat(app, **cols) -> str:
    rec = ChatThreadRecord(title="Todo app", messages_json=json.dumps(
        [{"role": "user", "content": ASK}, {"role": "assistant", "content": "Sure."}]), **cols)
    with session_scope(app.state.platform.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _body(work, chat, **extra) -> dict:
    return {"folder": str(work), "provider": CLAUDE[0], "model": CLAUDE[1], "branch": False,
            "chat_thread_id": chat, "first_message": ASK, "request_turn": "chat-t1", **extra}


def _sessions(app) -> list[str]:
    from sqlmodel import select

    with session_scope(app.state.platform.engine) as db:
        return [r.id for r in db.exec(select(ChatThreadRecord).where(ChatThreadRecord.surface == "build"))]


async def test_the_press_starts_the_session_with_the_users_words_and_the_reply_comes_home(app, work):
    """MUTATION (red): drop ``start_build_turn`` from the route (no turn);
    drop the ``coding_reply_hook`` (no report); drop the card's
    ``write_card`` (no card)."""
    chat = _chat(app)
    script = wire(app, Script([REPLY]))
    status, view = await asgi(app, "POST", "/build/sessions", _body(work, chat))
    assert status == 201, view
    sid, turn = view["id"], view["started_turn"]
    assert turn.startswith("bt_")
    assert setup_of(app, sid)["chat_thread_id"] == chat
    lg = app.state.platform.turn_logs.get(turn)
    await until(lambda: lg.status != "running")
    assert lg.status == "done"
    # The question is the user's own words, and the reply is the model's.
    assert [(m["role"], m["content"]) for m in messages_of(app, sid)][:2] == [("user", ASK), ("assistant", REPLY)]
    assert script.calls, "the model was asked"
    # The card: ONE line in the chat, naming the session and its turn.
    cards = [m for m in messages_of(app, chat) if m.get("liveRun")]
    assert [m["liveRun"] for m in cards] == [{"kind": "coding", "id": sid, "turn": turn, "fromTurn": "chat-t1"}]
    assert cards[0]["content"] == SH.CARD_WORDS["coding"]
    # The reply comes home as ONE report, after the card.
    reports = await until(lambda: [m for m in messages_of(app, chat) if m.get("reportFrom")])
    assert len(reports) == 1, reports
    rep = reports[0]
    assert rep["reportFrom"]["kind"] == "coding_session" and rep["reportFrom"]["id"] == sid
    assert rep["reportFrom"]["outcome"] == "Done" and rep["reportKey"] == f"coding:{turn}"
    assert rep["reportFrom"]["href"] == f"/chat?view=code&session={sid}"
    assert rep["content"].startswith("From your coding session") and REPLY in rep["content"]
    msgs = messages_of(app, chat)
    assert msgs.index(cards[0]) < msgs.index(rep)
    # A second press for the same request: the same session, nothing new.
    status, again = await asgi(app, "POST", "/build/sessions", _body(work, chat))
    assert status == 201 and again["id"] == sid and again["started_turn"] == turn
    assert len([m for m in messages_of(app, chat) if m.get("liveRun")]) == 1
    assert [m["role"] for m in messages_of(app, sid)] == ["user", "assistant"]
    assert _sessions(app) == [sid]


async def test_a_local_only_chat_starts_a_local_only_session(app, work):
    chat = _chat(app, setup_json=json.dumps({"local_only": True}))
    wire(app, Script([REPLY]))
    status, view = await asgi(app, "POST", "/build/sessions", _body(work, chat))
    assert status == 201, view
    assert setup_of(app, view["id"]).get("local_only") is True
    lg = app.state.platform.turn_logs.get(view["started_turn"])
    await until(lambda: lg.status != "running")


async def test_refusals_start_nothing_and_leave_no_empty_session(app, work, monkeypatch):
    """No chat, a phone conversation, no words: nothing made. A turn that
    cannot start: the empty session is not kept, the reason is said."""
    chat = _chat(app)
    status, out = await asgi(app, "POST", "/build/sessions", _body(work, "no-such-chat"))
    assert status == 404 and out["detail"] == SH.NO_CHAT_WORDS
    phone = _chat(app, owner="daemon", comm_channel="telegram")
    status, out = await asgi(app, "POST", "/build/sessions", _body(work, phone))
    assert status == 404
    status, out = await asgi(app, "POST", "/build/sessions", _body(work, chat, first_message="  "))
    assert status == 400
    assert _sessions(app) == []

    async def refuse(*a, **kw):
        raise HTTPException(status_code=409, detail="That account cannot be reached right now.")

    monkeypatch.setattr(build_routes, "start_build_turn", refuse)
    status, out = await asgi(app, "POST", "/build/sessions", _body(work, chat))
    assert status == 409 and out["detail"] == "That account cannot be reached right now."
    assert _sessions(app) == [], "the empty session was not kept"
    assert [m for m in messages_of(app, chat) if m.get("liveRun")] == []


def test_a_stopped_or_failed_reply_says_so_from_its_record():
    frames = [["token", json.dumps({"text": "half of it"})], ["error", json.dumps({"detail": "x"})]]
    rep = SH.coding_report("s1", "work", "bt_1", "stopped", frames)
    assert rep["outcome"] == "Stopped" and rep["reason"] == "The reply was stopped."
    assert rep["words"] == "half of it" and rep["key"] == "coding:bt_1"
    rep = SH.coding_report("s1", "work", "bt_1", "error", [])
    assert rep["outcome"] == "Failed" and rep["words"] == ""


def _set_chat_local_only(app, chat: str, on: bool) -> None:
    with session_scope(app.state.platform.engine) as db:
        row = db.get(ChatThreadRecord, chat)
        row.setup_json = json.dumps({"local_only": True} if on else {})
        db.add(row)
        db.commit()


def _report_of(app, chat: str) -> dict:
    reports = [m for m in messages_of(app, chat) if m.get("reportFrom")]
    assert len(reports) == 1, reports
    return reports[0]


async def _end_with(app, chat: str, sid: str, turn: str, status: str, frames, **kw) -> dict:
    import asyncio

    hook = SH.coding_reply_hook(app.state.platform, chat, sid, "work", turn, type("L", (), {"frames": frames})(), **kw)
    await asyncio.to_thread(hook, status, False)
    return _report_of(app, chat)


async def test_a_local_only_reply_keeps_its_words_home_when_the_chat_is_no_longer_local_only(app, work):
    """Review (39-b): Local only stays local. A coding session started from a
    Local only chat is Local only; when the chat's switch is turned off while
    the reply runs, the report there keeps its badge and link but not the
    reply's words or files. A chat still Local only gets the words.

    MUTATION (red): drop ``words_home`` in ``coding_report`` (the words leak);
    key a kept-home report ``coding:<turn>`` (the card says "It is below");
    drop ``and not thread_local_only(...)`` in the hook (a Local only chat
    loses them); drop the question line's ``localOnly`` read in
    ``turn_ran_local_only`` (a session switched off mid-reply leaks them)."""
    from iron_jarvis.agents.chat_delivery import LOCAL_ONLY_RUN_WORDS

    words = [["token", json.dumps({"text": REPLY})]]
    kept = [["error", json.dumps({"kept_note": "Kept a draft of the plan.", "documents": [str(work / "plan.docx")]})]]

    # The session is Local only (its setup); the chat was switched off since.
    chat = _chat(app, setup_json=json.dumps({"local_only": True}))
    status, view = await asgi(app, "POST", "/build/sessions",
                              {"folder": str(work), "provider": CLAUDE[0], "model": CLAUDE[1], "branch": False,
                               "local_only": True})
    assert status == 201, view
    sid = view["id"]
    _set_chat_local_only(app, chat, False)
    rep = await _end_with(app, chat, sid, "bt_a", "done", words)
    assert rep["reportFrom"]["outcome"] == "Done" and rep["reportFrom"]["href"] == f"/chat?view=code&session={sid}"
    assert REPLY not in rep["content"] and LOCAL_ONLY_RUN_WORDS in rep["content"], rep["content"]
    # Keyed apart: the card's "It is below" looks for ``coding:<turn>`` only.
    assert rep["reportKey"] == "coding-home:bt_a", rep["reportKey"]

    # A kept draft's words and files stay home too.
    chat2 = _chat(app)
    rep = await _end_with(app, chat2, sid, "bt_b", "error", kept)
    assert "Kept a draft" not in rep["content"] and not rep.get("documents"), rep

    # The chat is still Local only: the words are the reply's own.
    chat3 = _chat(app, setup_json=json.dumps({"local_only": True}))
    rep = await _end_with(app, chat3, sid, "bt_c", "done", words)
    assert REPLY in rep["content"] and LOCAL_ONLY_RUN_WORDS not in rep["content"]
    assert rep["reportKey"] == "coding:bt_c", rep["reportKey"]

    # The session was switched off mid-reply: its question line still says
    # the turn ran Local only (written before it started).
    status, _ = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"local_only": False})
    assert status == 200 and setup_of(app, sid).get("local_only") is not True
    with session_scope(app.state.platform.engine) as db:
        row = db.get(ChatThreadRecord, sid)
        row.messages_json = json.dumps([{"role": "user", "content": ASK, "turnId": "bt_d", "localOnly": True}])
        db.add(row)
        db.commit()
    chat4 = _chat(app)
    rep = await _end_with(app, chat4, sid, "bt_d", "done", words)
    assert REPLY not in rep["content"] and LOCAL_ONLY_RUN_WORDS in rep["content"]

    # A reply that did not run Local only keeps its words in any chat.
    chat5 = _chat(app)
    rep = await _end_with(app, chat5, sid, "bt_e", "done", words)
    assert REPLY in rep["content"]
