"""Next leaps 41-b (build-out plan R4.14): the other computer can ask you a question.

While the desk works on a task the laptop sent from a chat, the desk's run may
ask the laptop ONE short question (``agents/remote_ask.AskSenderTool``,
``ask_sender``) when the laptop lets it ("Ask me questions about tasks I send
it", the laptop's switch for the desk). The question lands in the laptop chat
that sent the task with a box to answer (``peers/ask_back``); the answer goes
back to the desk (``POST /peer/v1/answer``) and the run carries on with it.

Through the REAL code (the two-computer harness of
``tests/test_next_leaps_41a_peer_switches.py``): two ``create_app`` factories,
their middleware, the real pairing, task door, runtime, registry and reply.
Stand-ins: the network between the two computers and the desk's model.

  Q1 THE ACCEPTANCE: a question with choices arrives in the chat that sent
     the task; the laptop answers it; the desk's run reads the answer (fenced,
     as data) and its answer uses it; the card says it was answered.
  Q2 an answer from ANOTHER paired computer is refused, and the question
     still waits for the computer that sent the task.
  Q3 with the switch off: the task does not say it may ask, ``ask_sender`` is
     not on the run's roster, the run is told it cannot ask, and a call is
     refused by name.
  Q4 no answer in time (an injected clock, no sleep measures it) ends in
     words, and an answer after that says the question is gone.
  Q5 the switch turned off while the task runs: the laptop's door refuses the
     question in words, nothing is written in the chat, the desk decides by
     itself.
  Q6 the small pieces: the keep list, one question at a time and three in
     all, the first answer is the answer, the line's whitelist.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.agents import remote_ask as RA
from iron_jarvis.agents import task_door as td
from iron_jarvis.computeruse.safety import wrap_untrusted
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus, ToolInvocation
from iron_jarvis.core.trust import REMOTE_RUN_ASK_KEEP, remote_run_keeps, remote_run_refusal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.auth import PEER_ANSWER_PATH, PEER_DOOR_PATHS, TASK_DOOR_PATH, _is_exempt
from iron_jarvis.daemon.routes import peers as R
from iron_jarvis.peers import allows as A
from iron_jarvis.peers import ask_back as AB
from iron_jarvis.peers import link as L
from iron_jarvis.peers import store as S
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

INSTALL = "install-bearer-for-both-computers"
AUTH = {"Authorization": f"Bearer {INSTALL}"}
A_IP, B_IP = "10.0.0.1", "10.0.0.2"
A_HOST, B_HOST = f"{A_IP}:8787", f"{B_IP}:8787"
INBOUND_PATH = "/agents/remote/desk/inbound"

QUESTION = "Which price list should I use for the summary?"
CHOICES = ["The blue list", "The red list"]
ANSWER = "Use the blue one from March"
USED = "Summary done with the blue list from March, as laptop said."
DECIDED = "Summary done: I chose the blue list by myself."


# --------------------------------------------------------------------------- #
# harness: two computers, one network (as the 41-a test)
# --------------------------------------------------------------------------- #


class _Network(httpx.AsyncBaseTransport):
    def __init__(self, apps: dict[str, Any], senders: dict[str, str]) -> None:
        self.apps = {
            host: httpx.ASGITransport(app=app, client=(senders[host], 50000))
            for host, app in apps.items()
        }
        self.calls: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.netloc.decode()
        self.calls.append({"method": request.method, "url": str(request.url),
                           "auth": request.headers.get("authorization", ""), "body": request.content})
        transport = self.apps.get(host)
        if transport is None:
            raise httpx.ConnectError(f"no route to {host}", request=request)
        return await transport.handle_async_request(request)


@pytest.fixture(autouse=True)
def _fresh_questions():
    RA._reset_for_tests()
    yield
    RA._reset_for_tests()


@pytest.fixture()
def lan(monkeypatch):
    monkeypatch.setenv("IRONJARVIS_HOST_ALLOWLIST", f"{A_IP},{B_IP}")
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    holder: dict[str, Any] = {}
    real_init = httpx.AsyncClient.__init__

    def _init(self, *a, **kw):
        kw.pop("transport", None)
        kw["transport"] = holder["net"]
        real_init(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)

    def make(apps: dict[str, Any]) -> _Network:
        hosts = list(apps)
        senders = {hosts[0]: hosts[1].split(":")[0], hosts[1]: hosts[0].split(":")[0]}
        holder["net"] = _Network(apps, senders)
        return holder["net"]

    return make


def _client(host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=f"http://{host}", headers=AUTH)


def _two(tmp_path) -> tuple[Any, Any]:
    return create_app(str(tmp_path / "laptop")), create_app(str(tmp_path / "desk"))


async def _pair(ca, cb, *, ask_back: bool) -> None:
    """Pair, let the laptop send the desk tasks, and (when asked) let the desk
    ask the laptop questions: each switch on the computer that owns it."""
    shown = (await cb.post("/peers/code", json={"this_name": "desk"})).json()
    r = await ca.post("/peers/join", json={"address": B_HOST, "code": shown["code"]["code"],
                                            "name": "", "this_name": "laptop"})
    assert r.status_code == 200, r.text
    on = await cb.patch("/peers/laptop/allows", json={A.SEND_TASKS: True})
    assert on.status_code == 200, on.text
    if ask_back:
        on = await ca.patch("/peers/desk/allows", json={A.ASK_BACK: True})
        assert on.status_code == 200, on.text
        assert on.json()["after"][A.ASK_BACK] is True
    await R.drain_tells()


class _Desk:
    """The desk's scripted model. The task's own run asks ``ask_sender`` on
    its first turn (unless ``asks`` is False), then answers: with the
    laptop's words when they reached it, else deciding by itself. ``after``:
    a tool it calls once the question is settled (an answer is no OK)."""

    def __init__(self, *, asks: bool = True, hold: asyncio.Event | None = None,
                 after: str = "") -> None:
        self.asks = asks
        self.hold = hold
        self.after = after
        self.root: str | None = None
        self.systems: list[str] = []
        self.tools: list[list[str]] = []
        self.results: list[str] = []
        self.turn = 0

    async def stream(self, *, system, messages, tools, session_id=None, **kw):
        sid = str(session_id or "")
        if self.root is None:
            self.root = sid
        if sid == self.root:
            self.systems.append(str(system))
            self.tools.append([t.get("name") if isinstance(t, dict) else getattr(t, "name", "")
                               for t in (tools or [])])
            n, self.turn = self.turn, self.turn + 1
        else:
            n = 1
        if n == 0 and self.hold is not None:
            await self.hold.wait()
        if n == 0 and self.asks:
            resp = LLMResponse(text="", tool_calls=[ToolCall(
                id="ask1", name=RA.ASK_SENDER, arguments={"question": QUESTION, "choices": CHOICES})])
        elif n == 1 and self.after:
            self.results.append(_text_of(messages))
            resp = LLMResponse(text="", tool_calls=[ToolCall(id="after1", name=self.after, arguments={})])
        else:
            said = _text_of(messages)
            self.results.append(said)
            resp = LLMResponse(text=USED if ANSWER in said else DECIDED)
        yield {"type": "final", "response": resp, "provider": "openai", "model": "gpt-5"}


def _text_of(obj: Any) -> str:
    """Every string the model was sent, one per line (what it reads)."""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return "\n".join(_text_of(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return "\n".join(_text_of(v) for v in obj)
    if hasattr(obj, "__dict__"):
        return _text_of(vars(obj))
    return ""


def _remote_sessions(app) -> list[Session]:
    with session_scope(app.state.platform.engine) as db:
        rows = [s for s in db.exec(select(Session)) if str(s.origin or "").startswith("remote:")]
        for r in rows:
            db.expunge(r)
        return rows


def _invocations(app, sid: str) -> list[ToolInvocation]:
    with session_scope(app.state.platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == sid)))
        for r in rows:
            db.expunge(r)
        return rows


async def _settled(app, *, timeout_s: float = 30.0) -> Session:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    running = app.state.orchestrator._running
    while True:
        rows = await asyncio.to_thread(_remote_sessions, app)
        done = [r for r in rows
                if r.status in (SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED)
                and (running.get(r.id) is None or running[r.id].done())]
        if done or loop.time() > end:
            break
        await asyncio.sleep(0.05)
    await td.drain_replies()
    (row,) = await asyncio.to_thread(_remote_sessions, app)
    return row


async def _send_from_chat(ca) -> str:
    """The laptop's person writes "@desk ..." in a chat; returns the chat id."""
    words = "@desk write the summary with the right price list"
    made = await ca.put("/chat/threads/new", json={"messages": [{"role": "user", "content": words}]})
    tid = made.json()["id"]
    r = await ca.post("/chat/panel", json={"message": words, "thread_id": tid, "chat_thread_id": tid,
                                           "history": [{"who": "user", "content": words}]})
    assert r.status_code == 200, r.text
    assert r.json()["spoke"] == ["remote:desk"]
    return tid


async def _messages(ca, tid: str) -> list[dict[str, Any]]:
    return (await ca.get(f"/chat/threads/{tid}")).json()["messages"]


async def _question_line(ca, tid: str, *, timeout_s: float = 30.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while True:
        lines = [m for m in await _messages(ca, tid) if isinstance(m.get("peerQuestion"), dict)]
        if lines or loop.time() > end:
            break
        await asyncio.sleep(0.05)
    assert len(lines) == 1, "the question reached the chat once"
    return lines[0]


def _task_bodies(net: _Network) -> list[dict[str, Any]]:
    return [json.loads(c["body"]) for c in net.calls
            if c["method"] == "POST" and c["url"].endswith(TASK_DOOR_PATH)]


def _questions_sent(net: _Network) -> list[dict[str, Any]]:
    out = []
    for c in net.calls:
        if c["method"] == "POST" and c["url"].endswith(INBOUND_PATH):
            body = json.loads(c["body"])
            if body.get("kind") == "question":
                out.append(body)
    return out


# --------------------------------------------------------------------------- #
# Q1 — THE ACCEPTANCE
# --------------------------------------------------------------------------- #


async def test_the_desks_question_arrives_in_the_chat_and_the_answer_reaches_its_run(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    # After the answer the run tries a tool kept away from another computer's
    # task: the answer is the person's words, never an OK.
    desk = _Desk(after="config_list")
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=True)
        tid = await _send_from_chat(ca)
        # The task said it may ask (the laptop's switch was on when it went).
        assert [body.get("ask_back") for body in _task_bodies(net)] == [True]

        line = await _question_line(ca, tid)
        # In the chat that sent the task, as the desk's line, with its choices.
        assert line["panelWho"] == "remote:desk" and line["role"] == "assistant"
        assert line["content"] == QUESTION
        q = line["peerQuestion"]
        assert q["peer"] == "desk" and q["state"] == AB.OPEN and q["choices"] == CHOICES
        assert q["until"], "the card says until when the desk waits"
        # The desk's run waits on exactly that question.
        assert RA.waiting(q["session"]) == [q["id"]]
        # The desk's run had the tool and was told it may ask.
        assert RA.ASK_SENDER in desk.tools[0]
        assert RA.ask_note("laptop") in desk.systems[0]

        # Another window is sending an answer right now (its claim on the
        # line): this press is told so (409), and the line is left to that
        # claim, never ended as gone.
        why, held = await asyncio.to_thread(AB.claim, a.state.platform.engine, tid, "desk", q["id"])
        assert why == "" and held is not None
        busy = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                         "text": "the red one"})
        assert busy.status_code == 409 and busy.json()["detail"] == AB.BEING_SENT
        (mid,) = [m for m in await _messages(ca, tid) if isinstance(m.get("peerQuestion"), dict)]
        assert mid["peerQuestion"]["state"] == AB.SENDING
        # That window's send did not reach: its claim opens the line again.
        assert await asyncio.to_thread(AB.settle, a.state.platform.engine, tid, "desk", q["id"],
                                       held["claim"], AB.OPEN)
        assert RA.waiting(q["session"]) == [q["id"]], "nothing reached the desk from that claim"

        # The laptop answers from the card (the install bearer: this PC's page).
        r = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                      "text": ANSWER})
        assert r.status_code == 200, r.text
        assert r.json()["state"] == AB.ANSWERED

        row = await _settled(b)
        assert row.status is SessionStatus.COMPLETED and row.id == q["session"]
        # The run read the answer fenced, as data, after the plain lead.
        assert any(wrap_untrusted(ANSWER) in s for s in desk.results), \
            "the answer reached the run inside the data fence"
        assert any(RA.answer_lead("laptop") in s for s in desk.results)
        asked = [i for i in _invocations(b, row.id) if i.tool == RA.ASK_SENDER]
        assert len(asked) == 1 and asked[0].ok is True
        # An answer is not an OK: the run is still another computer's task.
        after = [i for i in _invocations(b, row.id) if i.tool == "config_list"]
        assert len(after) == 1 and after[0].ok is False
        assert after[0].output == remote_run_refusal("config_list")
        assert row.trust == "low"

        # The run's answer used it, and it came home to the same chat.
        msgs = await _messages(ca, tid)
        homed = [m for m in msgs if m.get("panelWho") == "remote:desk" and USED in str(m.get("content"))]
        assert len(homed) == 1
        (line,) = [m for m in msgs if isinstance(m.get("peerQuestion"), dict)]
        assert line["peerQuestion"]["state"] == AB.ANSWERED
        assert line["peerQuestion"]["answer"] == ANSWER
        # A second press is refused in words: the first answer is the answer.
        again = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                          "text": "the red one"})
        assert again.status_code == 409 and again.json()["detail"] == AB.ALREADY
        (kept,) = [m for m in await _messages(ca, tid) if isinstance(m.get("peerQuestion"), dict)]
        assert kept["peerQuestion"]["state"] == AB.ANSWERED and kept["peerQuestion"]["answer"] == ANSWER
    assert RA.waiting() == []
    # One question went, the answer's way, with the key the laptop gave.
    (sent,) = _questions_sent(net)
    assert sent["message"] == QUESTION and sent["choices"] == CHOICES
    assert str(sent["conversation_id"]).startswith("athr_"), "the room the task came from"
    assert INSTALL not in json.dumps(sent)


# --------------------------------------------------------------------------- #
# Q2 — only the computer that sent the task answers
# --------------------------------------------------------------------------- #


async def test_an_answer_from_another_paired_computer_is_refused(tmp_path, lan):
    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    desk = _Desk()
    b.state.platform.router.stream = desk.stream
    # A third computer the desk is also paired with, that may send it tasks.
    spare_in = "spare-computer-door-word"
    store = S.store_for(b.state.platform)
    spare = await asyncio.to_thread(lambda: store.add(
        name="spare", their_name="spare", address="10.0.0.3:8787", in_token=spare_in,
        out_token="spare-computer-out-word", my_address=B_HOST))
    await asyncio.to_thread(store.set_allows, spare.id, {A.SEND_TASKS: True})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=True)
        tid = await _send_from_chat(ca)
        q = (await _question_line(ca, tid))["peerQuestion"]

        body = {"protocol": L.PROTOCOL, "session_id": q["session"], "question_id": q["id"],
                "text": "the red one"}
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}") as raw:
            r = await raw.post(PEER_ANSWER_PATH, json=body, headers={"Authorization": f"Bearer {spare_in}"})
            assert r.status_code == 404 and r.json()["detail"] == R.QUESTION_GONE
            # Nor the install bearer, nor no token: only a pairing's own token.
            r = await raw.post(PEER_ANSWER_PATH, json=body, headers=AUTH)
            assert r.status_code == 401
            r = await raw.post(PEER_ANSWER_PATH, json=body)
            assert r.status_code == 401
        # The question still waits for the laptop, and the laptop's answer wins.
        assert RA.waiting(q["session"]) == [q["id"]]
        r = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                      "text": ANSWER})
        assert r.status_code == 200, r.text
        row = await _settled(b)
    assert row.status is SessionStatus.COMPLETED
    assert not any("the red one" in s for s in desk.results), "the other computer's answer never reached the run"
    assert any(ANSWER in s for s in desk.results)


# --------------------------------------------------------------------------- #
# Q3 — with the switch off the run cannot ask
# --------------------------------------------------------------------------- #


async def test_with_the_switch_off_the_tool_is_not_on_the_roster_and_the_run_decides(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    desk = _Desk()  # it calls ask_sender anyway: the call is refused by name
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=False)
        tid = await _send_from_chat(ca)
        row = await _settled(b)
        assert row.status is SessionStatus.COMPLETED
        assert all("ask_back" not in body for body in _task_bodies(net))
        assert RA.ASK_SENDER not in desk.tools[0], "ask_sender reached the roster with the switch off"
        assert RA.no_ask_note("laptop") in desk.systems[0]
        assert RA.ask_note("laptop") not in desk.systems[0]
        refused = [i for i in _invocations(b, row.id) if i.tool == RA.ASK_SENDER]
        assert len(refused) == 1 and refused[0].ok is False
        assert refused[0].output == remote_run_refusal(RA.ASK_SENDER)
        assert _questions_sent(net) == []
        msgs = await _messages(ca, tid)
        assert not any("peerQuestion" in m for m in msgs)
        assert any(DECIDED in str(m.get("content")) for m in msgs if m.get("panelWho") == "remote:desk")


async def test_a_task_from_the_hand_made_door_cannot_ask_even_when_it_says_so(tmp_path, monkeypatch):
    """``ask_back`` in a body from the hand-made door (no pairing) is ignored:
    only a paired computer's task with an answer address may ask."""
    monkeypatch.setenv("IRONJARVIS_HOST_ALLOWLIST", "b-pc")

    class _Nowhere(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("no network in this test", request=request)

    real_init = httpx.AsyncClient.__init__

    def _init(self, *a, **kw):
        kw.setdefault("transport", _Nowhere())
        real_init(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
    app = create_app(str(tmp_path / "desk"))
    desk = _Desk()
    app.state.platform.router.stream = desk.stream
    _state, token = td.door_for(app.state.platform).enable(caller="phone")
    transport = httpx.ASGITransport(app=app, client=("10.0.0.7", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://b-pc:8787") as c:
        r = await c.post(TASK_DOOR_PATH, json={"task": "write the summary", "ask_back": True,
                                               "reply_to": "http://10.0.0.9:8787/agents/remote/x/inbound",
                                               "reply_token": "reply-word-for-a-test",
                                               "conversation_id": "room1"},
                         headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 202, r.text
    row = await _settled(app)
    assert RA._options(row).get(td.ASK_BACK_OPTION) is None
    assert RA.may_ask(row) is False
    assert RA.ASK_SENDER not in desk.tools[0]
    assert RA.ask_note("phone") not in desk.systems[0]
    refused = [i for i in _invocations(app, row.id) if i.tool == RA.ASK_SENDER]
    assert len(refused) == 1 and refused[0].output == remote_run_refusal(RA.ASK_SENDER)


# --------------------------------------------------------------------------- #
# Q4 — no answer in time ends in words
# --------------------------------------------------------------------------- #


async def test_no_answer_in_time_ends_in_words_and_a_late_answer_is_gone(tmp_path, lan, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(RA, "CLOCK", lambda: now[0])
    monkeypatch.setattr(RA, "WAKE_S", 0.01)  # the wait re-reads the clock often; the clock decides
    # The question reaches the chat DURING the desk's send; its 30 minutes
    # start on the clock only once the send has returned. A clock moved before
    # then starts the wait 29 minutes late (seen on a loaded PC). So the clock
    # moves only after the wait has begun: the real wait reads its deadline
    # before its first await, in the same step that records `began`.
    began: dict[str, float] = {}
    real_wait = RA.wait_answer

    async def _wait_answer(question_id: str, wait_s: float = RA.ASK_WAIT_S):
        began[question_id] = RA.CLOCK()
        return await real_wait(question_id, wait_s)

    monkeypatch.setattr(RA, "wait_answer", _wait_answer)
    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    desk = _Desk()
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=True)
        tid = await _send_from_chat(ca)
        q = (await _question_line(ca, tid))["peerQuestion"]
        loop = asyncio.get_running_loop()
        end = loop.time() + 30.0
        while q["id"] not in began and loop.time() < end:
            await asyncio.sleep(0.02)
        assert began.get(q["id"]) == now[0], "the desk's wait did not begin on the unmoved clock"
        # 29 minutes on the clock: still waiting.
        now[0] += RA.ASK_WAIT_S - 60
        for _ in range(20):
            await asyncio.sleep(0.02)
        assert RA.waiting(q["session"]) == [q["id"]], "it gave up before its 30 minutes"
        # Past 30 minutes on the clock: the run carries on, in words.
        now[0] += 61
        row = await _settled(b)
        assert row.status is SessionStatus.COMPLETED
        assert any(RA.no_answer_words("laptop") in s for s in desk.results)
        msgs = await _messages(ca, tid)
        assert any(DECIDED in str(m.get("content")) for m in msgs if m.get("panelWho") == "remote:desk")
        # The card still shows the box; a press now says the question is gone.
        r = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                      "text": ANSWER})
        assert r.status_code == 410, r.text
        assert r.json()["detail"] == AB.gone_words("desk")
        # A second press on the line now gone: the same 410, from the line.
        r2 = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                       "text": ANSWER})
        assert r2.status_code == 410 and r2.json()["detail"] == AB.gone_words("desk")
        (line,) = [m for m in await _messages(ca, tid) if isinstance(m.get("peerQuestion"), dict)]
        assert line["peerQuestion"]["state"] == AB.GONE
    assert RA.waiting() == []


async def test_the_wait_is_measured_on_the_clock_not_on_how_long_it_slept(monkeypatch):
    """A wake that comes early (on Windows a sleep can end early) is waited
    again for what is left on the clock."""
    now = [0.0]
    monkeypatch.setattr(RA, "CLOCK", lambda: now[0])
    monkeypatch.setattr(RA, "WAKE_S", 0.01)
    loop = asyncio.get_running_loop()
    RA._open("qclock", RA._Open(session_id="s1", peer_id="p1", loop=loop, event=asyncio.Event()))
    task = asyncio.create_task(RA.wait_answer("qclock", 100))
    for _ in range(10):
        await asyncio.sleep(0.02)
    assert not task.done(), "the wait ended though the clock did not move"
    now[0] = 99.0
    await asyncio.sleep(0.05)
    assert not task.done()
    now[0] = 100.0
    assert await asyncio.wait_for(task, 5) is None
    RA._close("qclock")


async def test_the_per_call_deadline_does_not_cut_the_wait_short(tmp_path, lan):
    """The run's per-call deadline (``tool_call_timeout_s``, 600 s by default)
    is a guard for a wedged call; ``ask_sender`` keeps its own 30-minute bound
    (``Tool.bounds_itself``). Through the real runtime and registry, with a
    deadline far shorter than the wait: an answer pressed after that deadline
    is still taken and read by the run."""
    deadline_s = 1  # whole seconds: the setting is an integer
    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    b.state.platform.config.tool_call_timeout_s = deadline_s
    desk = _Desk()
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=True)
        tid = await _send_from_chat(ca)
        q = (await _question_line(ca, tid))["peerQuestion"]
        # Wait on the loop's own clock (the one the deadline is kept on) until
        # the deadline is well past: a sleep that ends early is waited again.
        loop = asyncio.get_running_loop()
        past = loop.time() + deadline_s * 2.5
        while loop.time() < past:
            await asyncio.sleep(0.05)
        for _ in range(5):
            await asyncio.sleep(0.02)
        assert RA.waiting(q["session"]) == [q["id"]], "the per-call deadline ended the wait"
        r = await ca.post("/peers/desk/answer", json={"thread_id": tid, "question_id": q["id"],
                                                      "text": ANSWER})
        assert r.status_code == 200, r.text
        row = await _settled(b)
        assert row.status is SessionStatus.COMPLETED
        assert any(wrap_untrusted(ANSWER) in s for s in desk.results)
        asked = [i for i in _invocations(b, row.id) if i.tool == RA.ASK_SENDER]
        assert len(asked) == 1 and asked[0].ok is True
    assert RA.waiting() == []


def test_ask_sender_bounds_itself_and_stays_in_the_stop_race():
    tool = RA.AskSenderTool(None)
    assert tool.bounds_itself is True
    assert tool.deadline_exempt is False, "a Build session's Stop must still reach it"


# --------------------------------------------------------------------------- #
# Q5 — the switch turned off while the task runs
# --------------------------------------------------------------------------- #


async def test_the_switch_turned_off_while_it_works_refuses_the_question_in_words(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    hold = asyncio.Event()
    desk = _Desk(hold=hold)
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=True)
        tid = await _send_from_chat(ca)
        assert [body.get("ask_back") for body in _task_bodies(net)] == [True]
        off = await ca.patch("/peers/desk/allows", json={A.ASK_BACK: False})
        assert off.status_code == 200, off.text
        hold.set()
        row = await _settled(b)
        assert row.status is SessionStatus.COMPLETED
        assert any(RA.switched_off_words("laptop") in s for s in desk.results)
        msgs = await _messages(ca, tid)
        assert not any("peerQuestion" in m for m in msgs), "a refused question was written in the chat"
        assert not any(QUESTION in str(m.get("content")) for m in msgs)
        assert any(DECIDED in str(m.get("content")) for m in msgs if m.get("panelWho") == "remote:desk")
    # It was asked once and refused at the laptop's door.
    assert len(_questions_sent(net)) == 1


# --------------------------------------------------------------------------- #
# Q6 — the small pieces
# --------------------------------------------------------------------------- #


def test_ask_sender_is_kept_for_a_remote_run_only_when_the_sender_allows_it():
    assert REMOTE_RUN_ASK_KEEP == frozenset({RA.ASK_SENDER})
    assert remote_run_keeps(RA.ASK_SENDER) is False
    assert remote_run_keeps(RA.ASK_SENDER, asks=True) is True
    # asks=True keeps nothing else.
    for name in ("browser_read_page", "config_list", "a_tool_added_tomorrow"):
        assert remote_run_keeps(name, asks=True) is False


def test_the_answer_door_is_exempt_for_exactly_its_own_path():
    assert PEER_ANSWER_PATH == "/peer/v1/answer" and PEER_ANSWER_PATH in PEER_DOOR_PATHS
    assert _is_exempt(PEER_ANSWER_PATH)
    for guarded in (PEER_ANSWER_PATH + "/", PEER_ANSWER_PATH + "/x", "/peer/v1/answers"):
        assert not _is_exempt(guarded), guarded
    assert not _is_exempt("/peers/desk/answer"), "the laptop's own answer route needs the install bearer"


async def test_one_question_at_a_time_and_three_in_all():
    assert RA._claim_slot("s1") == ""
    loop = asyncio.get_running_loop()
    RA._open("qa", RA._Open(session_id="s1", peer_id="p1", loop=loop, event=asyncio.Event()))
    assert RA._claim_slot("s1") == "waiting"
    RA._close("qa")
    assert RA._claim_slot("s1") == ""
    assert RA._claim_slot("s1") == ""
    assert RA._claim_slot("s1") == "limit"
    assert RA._claim_slot("s2") == "", "another task has its own three"


async def test_the_first_answer_is_the_answer_and_only_from_the_sender():
    loop = asyncio.get_running_loop()
    RA._open("qb", RA._Open(session_id="s1", peer_id="p1", loop=loop, event=asyncio.Event()))
    assert RA.take_answer("p2", "s1", "qb", "other") == RA.NOT_WAITING
    assert RA.take_answer("p1", "s9", "qb", "wrong run") == RA.NOT_WAITING
    assert RA.take_answer("p1", "s1", "nope", "no such question") == RA.NOT_WAITING
    assert RA.take_answer("p1", "s1", "qb", "first") == RA.TAKEN
    assert RA.take_answer("p1", "s1", "qb", "second") == RA.NOT_WAITING
    assert await RA.wait_answer("qb", 5) == "first"
    RA._close("qb")


def test_a_question_line_keeps_only_its_own_facts():
    raw = {"peer": "desk", "id": "q1", "session": "s1", "state": AB.OPEN,
           "choices": ["a", "b", "c", "d", "e"], "until": "2026-12-04T10:00:00+00:00",
           "command": "rm -rf", "approve": True}
    got = AB.clean(raw)
    assert got is not None
    assert set(got) <= {"peer", "id", "session", "state", "choices", "until", "answer", "words"}
    assert len(got["choices"]) <= RA.CHOICES_MAX
    assert AB.clean({"peer": "desk", "id": "not an id!", "session": "s1"}) is None


def test_a_question_without_a_question_or_with_a_bad_id_is_refused():
    assert AB.question_of({"kind": "question", "message": QUESTION, "question_id": "bad id",
                           "session_id": "s1"}, "desk") is None
    assert AB.question_of({"kind": "question", "message": QUESTION, "question_id": "q1",
                           "session_id": ""}, "desk") is None
    ok = AB.question_of({"kind": "question", "message": QUESTION, "question_id": "q1",
                         "session_id": "s1", "choices": CHOICES + ["", 3]}, "desk")
    assert ok is not None and ok["choices"] == CHOICES and ok["state"] == AB.OPEN


def test_the_phone_hears_the_choices_and_where_to_answer():
    text = AB.phone_text(QUESTION, {"peer": "desk", "choices": CHOICES})
    assert QUESTION in text and all(c in text for c in CHOICES)


def _session(origin: str, **options: Any) -> Any:
    from types import SimpleNamespace

    spec = {"to": f"http://{A_HOST}/agents/remote/desk/inbound", "conversation_id": "athr_1",
            "caller": "laptop", "door": td.DOOR_PEER, "peer_id": "p1"}
    return SimpleNamespace(id="s1", origin=origin,
                           options_json=json.dumps({td.REPLY_OPTION: spec, **options}))


def test_only_the_tasks_own_run_may_ask_never_a_helper_inside_it():
    """A helper the task's run starts has no ``remote:`` origin (a child's is
    ``inherited_origin``'s) and never inherits the run's options: it cannot
    ask, whatever it carries."""
    assert RA.may_ask(_session("remote:laptop", **{td.ASK_BACK_OPTION: True})) is True
    assert RA.may_ask(_session("remote:laptop")) is False, "the sender did not allow it"
    for origin in ("", "job:mission-member", "chat", "agent:helper"):
        assert RA.may_ask(_session(origin, **{td.ASK_BACK_OPTION: True})) is False, origin
    # A task from the hand-made door (no pairing in its reply) cannot either.
    hand = _session("remote:phone", **{td.ASK_BACK_OPTION: True})
    raw = json.loads(hand.options_json)
    raw[td.REPLY_OPTION].pop("door")
    hand.options_json = json.dumps(raw)
    assert RA.may_ask(hand) is False
    assert RA.prompt_note(_session("chat")) == ""


async def test_a_delegated_job_to_a_paired_computer_says_it_may_ask_only_while_the_switch_is_on(tmp_path, lan):
    """The other caller that sends an answer key (an agent run's job handed
    to the desk, ``open_handoff_room``) reads the same switch, every time."""
    from iron_jarvis.agents.remote import RemoteAgentRegistry, open_handoff_room

    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, ask_back=False)
        rec = RemoteAgentRegistry(a.state.platform.engine).get("desk")
        off = await open_handoff_room(a.state.platform, rec, "write the summary", "", "")
        assert off["kwargs"].get("reply_token") and "ask_back" not in off["kwargs"]
        assert (await ca.patch("/peers/desk/allows", json={A.ASK_BACK: True})).status_code == 200
        on = await open_handoff_room(a.state.platform, rec, "write the summary", "", "")
        assert on["kwargs"].get("ask_back") is True
        assert (await ca.patch("/peers/desk/allows", json={A.ASK_BACK: False})).status_code == 200
        again = await open_handoff_room(a.state.platform, rec, "write the summary", "", "")
        assert "ask_back" not in again["kwargs"]
        await R.drain_tells()


def test_a_rehearsal_holds_the_question(tmp_path):
    """``ask_sender`` changes nothing here, yet it sends to another computer
    and waits for a person: a rehearsal holds it (``tools/rehearsal``) and
    says what it would have asked."""
    from iron_jarvis.tools import rehearsal as RH

    app = create_app(str(tmp_path / "desk"))
    tool = app.state.platform.registry.get(RA.ASK_SENDER)
    assert tool is not None and RH.holds(tool)
    effect = RH.effect_of(RA.ASK_SENDER, {"question": QUESTION}, tool)
    assert effect.kind == "send" and QUESTION in effect.words
