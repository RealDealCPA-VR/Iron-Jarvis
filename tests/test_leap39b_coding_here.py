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
