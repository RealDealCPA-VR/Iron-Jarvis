"""Idea 39, phase 39-b: big tasks start inside the chat, as a live card.

Through the real app (``create_app``), its two chat lanes, the mission door,
the orchestrator and the runtime; only the model is scripted:

* a long request of several pieces of work gets the team's door with
  ``start`` ({kind: "objective", request_turn}) in BOTH lanes, and the coding
  door gets ``start`` too; the answer starts nothing (no run until the
  press); a Local only chat gets no team door, so no "Start it here";
* the press (``POST /missions`` with the chat) opens an objective carrying
  ``chat_thread_id``, writes ONE live card line into that chat (before the
  run starts) and leaves the result as ONE line in that chat, from the run's
  own record; a second press for the same request (two windows) gets the
  first run back, never a second run or a second card;
* the done line of the plan: the card's run shows its steps
  (``GET /sessions/{id}/mission``), takes one note while it works (read at
  the coordinator's next step, as the user's words, and marked read), and
  leaves its result in the chat; a note after it ended is refused in words;
* a Local only chat, an unknown chat, a phone conversation start nothing.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session
from iron_jarvis.daemon import start_here as SH
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_append import LINE_KEYS, append_to_chat_thread
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter
from iron_jarvis.agents import run_notes as RN
from iron_jarvis.tools import autoselect as A

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

LONG = (
    "For the product launch next month: research the three main competitors and their prices, "
    "compare their feature lists with ours, draft a one-page summary for the team, and then prepare "
    "a checklist of what we still need before launch day."
)
SOFTWARE = "build me a todo app in react"
NOTE = "Keep the summary under one page, please."
RESULT = "The launch summary is ready: three competitors, one page, and a checklist."


class _Team(MockLLMAdapter):
    """The coordinator delegates one piece, then writes the result. The
    teammate waits on ``gate`` before its first step (so a note can arrive
    mid-run), lists its folder once, then reports. Every coordinator call's
    messages are recorded."""

    gate = threading.Event()
    coordinator: list[list[tuple[str, str]]] = []
    worker_started = threading.Event()

    async def complete(self, *, system, messages, tools, **kw):
        tool_msgs = [m for m in messages if m.role == "tool"]
        if "As the Supervisor" in system:
            _Team.coordinator.append([(m.role, str(m.content or "")) for m in messages])
            if tool_msgs:
                return LLMResponse(text=RESULT, finish_reason="stop")
            return LLMResponse(
                tool_calls=[ToolCall(id="d1", name="delegate", arguments={
                    "agent_type": "researcher", "task": "research the three main competitors",
                })],
                finish_reason="tool_use",
            )
        if tool_msgs:
            return LLMResponse(text="found three competitors", finish_reason="stop")
        _Team.worker_started.set()
        await asyncio.to_thread(_Team.gate.wait, 30)
        return LLMResponse(tool_calls=[ToolCall(id="l1", name="list_files", arguments={})],
                           finish_reason="tool_use")


@pytest.fixture()
def team_app(tmp_path):
    _Team.gate = threading.Event()
    _Team.worker_started = threading.Event()
    _Team.coordinator = []
    app = create_app(str(tmp_path / "home"))
    app.state.platform.providers.register("mock", lambda model=None: _Team())
    yield app
    _Team.gate.set()


def _chat(app, title="Launch plan", **cols) -> str:
    rec = ChatThreadRecord(title=title, messages_json=json.dumps(
        [{"role": "user", "content": LONG}, {"role": "assistant", "content": "Here is a start."}]), **cols)
    with session_scope(app.state.platform.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _messages(app, tid) -> list[dict]:
    with session_scope(app.state.platform.engine) as db:
        return json.loads(db.get(ChatThreadRecord, tid).messages_json or "[]")


def _cards(app, tid) -> list[dict]:
    return [m for m in _messages(app, tid) if m.get("liveRun")]


def _missions(app) -> list[str]:
    from sqlmodel import select

    with session_scope(app.state.platform.engine) as db:
        return [s.id for s in db.exec(select(Session).where(Session.origin == "job:mission"))]


def _wait(fn, seconds: float = 30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return fn()


def _terminal(c: TestClient, sid: str) -> dict:
    row = _wait(lambda: (lambda r: r if r["status"] in ("completed", "failed", "cancelled") else None)(
        c.get(f"/sessions/{sid}").json()["session"]))
    assert row, f"run {sid} never ended"
    return row


# --------------------------------------------------------------------------- #
# the offer: "Start it here" rides the door, both lanes; nothing starts
# --------------------------------------------------------------------------- #


def _doors_post(app, text, **body):
    with TestClient(app) as c:
        r = c.post("/chat", json={"messages": [{"role": "user", "content": text}], **body})
        assert r.status_code == 200, r.text
        return r.json().get("doors") or []


def _doors_stream(app, text, **body):
    with TestClient(app) as c:
        with c.stream("POST", "/chat/stream",
                      json={"messages": [{"role": "user", "content": text}], **body}) as r:
            assert r.status_code == 200
            raw = "".join(r.iter_text())
    for block in raw.split("\n\n"):
        if block.startswith("event: done"):
            return json.loads(block.split("data: ", 1)[1]).get("doors") or []
    raise AssertionError("no done frame")


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


@pytest.mark.parametrize("lane", [_doors_post, _doors_stream])
def test_both_lanes_offer_start_it_here_and_start_nothing(app, lane):
    """MIRROR NOTE (lock-step). MUTATION (red): drop ``_with_start`` from
    ``with_mission_offer`` (or from ``with_coding_offer``)."""
    team = [d for d in lane(app, LONG, turn_id="chat-turn-1") if d.get("href") == A.MISSION_OFFER_HREF]
    assert team and team[0]["start"] == {"kind": "objective", "request_turn": "chat-turn-1"}, team
    # The old link stays beside the press.
    assert team[0]["label"] == A.MISSION_OFFER_LABEL
    code = [d for d in lane(app, SOFTWARE, turn_id="chat-turn-2") if d.get("href") == A.CODING_OFFER_HREF]
    assert code and code[0]["start"] == {"kind": "coding", "request_turn": "chat-turn-2"}, code
    # Nothing started: the offer is a press, never a run.
    assert _missions(app) == []
    # A Local only chat gets no team door, so no Start it here.
    assert not [d for d in lane(app, LONG, local_only=True) if d.get("href") == A.MISSION_OFFER_HREF]


def test_the_phone_gets_no_start():
    from iron_jarvis.daemon.chat_turn import with_coding_offer, with_mission_offer
    from iron_jarvis.daemon.schemas import ChatBody
    from iron_jarvis.providers.failure_words import phone_surface

    long_body = ChatBody(messages=[{"role": "user", "content": LONG}], turn_id="t1")
    code_body = ChatBody(messages=[{"role": "user", "content": SOFTWARE}], turn_id="t2")
    with phone_surface():
        assert with_mission_offer([], long_body) == []
        assert with_coding_offer([], code_body) == []


# --------------------------------------------------------------------------- #
# the press: one objective, one card, one result line
# --------------------------------------------------------------------------- #


def test_the_press_runs_an_objective_whose_card_shows_its_steps_takes_a_note_and_comes_home(team_app):
    """The plan's "done when". MUTATION (red): drop ``chat_thread_id=chat``
    from ``create_mission`` (no result line); drop the card's ``write_card``
    (no card); drop the run-notes read in ``runtime`` (the note is never
    read)."""
    app = team_app
    chat = _chat(app)
    with TestClient(app) as c:
        res = c.post("/missions", json={"objective": LONG, "chat_thread_id": chat, "request_turn": "chat-t1"})
        assert res.status_code == 201, res.text
        sid = res.json()["id"]
        # The run carries the chat (its asks show there; its line comes home).
        with session_scope(app.state.platform.engine) as db:
            opts = json.loads(db.get(Session, sid).options_json or "{}")
        assert opts.get("chat_thread_id") == chat and opts.get("deliverable") is True
        # ONE card in the chat, Iron Jarvis's own words, naming the run.
        cards = _cards(app, chat)
        assert [m["liveRun"] for m in cards] == [{"kind": "objective", "id": sid, "fromTurn": "chat-t1"}]
        assert cards[0]["content"] == SH.CARD_WORDS["objective"] and cards[0]["role"] == "assistant"
        assert "sessionId" not in cards[0], "the card must never pass for the run's result line"
        # A second press for the same request: the same run, no second card.
        again = c.post("/missions", json={"objective": LONG, "chat_thread_id": chat, "request_turn": "chat-t1"})
        assert again.status_code in (200, 201) and again.json()["id"] == sid
        assert len(_cards(app, chat)) == 1 and _missions(app) == [sid]

        # The card's steps: the team is working (the view the card reads).
        assert _Team.worker_started.wait(30), "the teammate never started"
        view = c.get(f"/sessions/{sid}/mission").json()
        assert view["found"] is True and len(view["members"]) == 1
        assert view["members"][0]["status"] == "working", view["members"]
        assert any("Researcher" in a["text"] for a in view["activity"]), view["activity"]

        # One note while it works.
        sent = c.post(f"/sessions/{sid}/note", json={"text": NOTE})
        assert sent.status_code == 200, sent.text
        assert sent.json()["note"]["text"] == NOTE and sent.json()["note"]["read_at"] is None
        _Team.gate.set()
        done = _terminal(c, sid)
        assert done["status"] == "completed", done

        # Read at the coordinator's NEXT step, as the user's own words.
        assert len(_Team.coordinator) == 2, _Team.coordinator
        first, second = _Team.coordinator
        assert not any(NOTE in text for _, text in first)
        assert ("user", f"{RN.READ_HEADER}\n\n{NOTE}") in second
        notes = c.get(f"/sessions/{sid}/notes").json()["notes"]
        assert [n["text"] for n in notes] == [NOTE] and notes[0]["read_at"]

        # The result comes home as ONE line, from the run's own record.
        lines = _wait(lambda: [m for m in _messages(app, chat) if m.get("sessionId") == sid])
        assert len(lines) == 1 and lines[0]["content"] == RESULT, lines
        assert lines[0]["receipt"]["found"] is True and lines[0]["receipt"]["status"] == "completed"
        # The card is still the one card, above the result.
        msgs = _messages(app, chat)
        assert len(_cards(app, chat)) == 1
        card_at = [i for i, m in enumerate(msgs) if m.get("liveRun")][0]
        result_at = [i for i, m in enumerate(msgs) if m.get("sessionId") == sid][0]
        assert card_at < result_at

        # A note to a run that ended is refused in words.
        late = c.post(f"/sessions/{sid}/note", json={"text": "one more thing"})
        assert late.status_code == 409 and late.json()["detail"] == RN.ENDED_WORDS


def test_a_local_only_chat_an_unknown_chat_and_a_phone_chat_start_nothing(team_app):
    """MUTATION (red): drop the Local only check in ``create_mission``."""
    app = team_app
    local = _chat(app, setup_json=json.dumps({"local_only": True}))
    phone = _chat(app, owner="daemon", comm_channel="telegram")
    with TestClient(app) as c:
        r = c.post("/missions", json={"objective": LONG, "chat_thread_id": local, "request_turn": "t"})
        assert r.status_code == 409 and r.json()["detail"] == SH.LOCAL_ONLY_WORDS
        r = c.post("/missions", json={"objective": LONG, "chat_thread_id": "no-such-chat"})
        assert r.status_code == 404 and r.json()["detail"] == SH.NO_CHAT_WORDS
        r = c.post("/missions", json={"objective": LONG, "chat_thread_id": phone})
        assert r.status_code == 404
    assert _missions(app) == []
    assert _cards(app, local) == [] and _cards(app, phone) == []


def test_the_agents_page_door_is_unchanged(team_app):
    """No chat named: exactly the v1.307.0 door (no card, no chat option)."""
    app = team_app
    _Team.gate.set()
    with TestClient(app) as c:
        r = c.post("/missions", json={"objective": LONG})
        assert r.status_code == 201
        assert r.json()["options"] == {"deliverable": True}
        _terminal(c, r.json()["id"])


# --------------------------------------------------------------------------- #
# the card line: one shape, kept by the chat's one writer
# --------------------------------------------------------------------------- #


def test_the_card_line_is_whitelisted_and_kept_once(app):
    assert "liveRun" in LINE_KEYS
    chat = _chat(app)
    line = SH.card_line("objective", "run-1", from_turn="t-9")
    engine = app.state.platform.engine
    out = append_to_chat_thread(engine, chat, [line, dict(line)])
    assert out["ok"] and out["appended"] == 1 and out["skipped"] == 1
    # A junk card keeps the words but not the card.
    junk = {"role": "assistant", "content": "x", "liveRun": {"kind": "rocket", "id": "r", "evil": "<script>"}}
    append_to_chat_thread(engine, chat, [junk])
    assert [m["liveRun"] for m in _cards(app, chat)] == [{"kind": "objective", "id": "run-1", "fromTurn": "t-9"}]
    extra = {"role": "assistant", "content": "y", "liveRun": {"kind": "coding", "id": "s1", "turn": "bt_1",
                                                               "evil": "x"}}
    append_to_chat_thread(engine, chat, [extra])
    assert _cards(app, chat)[-1]["liveRun"] == {"kind": "coding", "id": "s1", "turn": "bt_1"}
    assert SH.card_line("rocket", "x") is None and SH.card_line("objective", "") is None
    assert SH.card_from_turn(engine, chat, "objective", "t-9") == {"kind": "objective", "id": "run-1",
                                                                    "fromTurn": "t-9"}
    assert SH.card_from_turn(engine, chat, "coding", "t-9") is None
