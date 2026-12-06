"""Next leaps 42-b (build-out plan R4.17): queued work goes to whichever computer is free.

A queued task has "Where it may run": this PC (the default), this PC or a
named computer, or any of my computers. This PC goes first; while it is busy,
a paired computer that THIS PC put in the pool ("Send it my queued tasks when
it is free", off by default) and that takes tasks and says it has a free slot
(``GET /peer/v1/load``) gets it through the task door. The row stays running
with where it ran, and the answer coming home finishes it here.

Through the REAL code (the two-computer harness of the 41-a and 41-b tests):
two ``create_app`` factories, their middleware, the real pairing, task door,
dispatcher, message-back door and reply. Stand-ins: the network between the
two computers and the desk's model.

  P1 THE ACCEPTANCE: this PC's one slot taken, a second queued task runs on
     the desk and its row is finished from the desk's answer; sent once.
  P2 a computer not in the pool is never chosen, and never even asked.
  P3 a Local only task never goes to a public address; to the desk on the
     network it says Local only, and the desk's 409 puts it back to wait
     here, never elsewhere.
  P4 one task is never sent twice: the claim's compare-and-swap, a restart,
     a Cancel, an answer from the wrong room or computer.
  P5 the pace: a busy desk is asked at most once per pace, and nothing is
     asked while no waiting task may go elsewhere.
  P6 the desk's door: only a pairing's token with "Send me tasks" on, and
     its own work goes first.
  P7 a task from another computer never goes back into the pool.
  P8 no answer within the long wait ends the row in words.
  P9 the switch is this PC's own: starts off, the card's press (install
     bearer) only; chat names a computer by its name.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.agents import task_door as td
from iron_jarvis.assignments import pool as P
from iron_jarvis.assignments.dispatcher import HELD_SLOTS, AssignmentDispatcher
from iron_jarvis.assignments.tools import AssignWorkTool
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.auth import PEER_LOAD_PATH, TASK_DOOR_PATH, _exempt_for, _is_exempt
from iron_jarvis.daemon.routes import peers as R
from iron_jarvis.peers import allows as A
from iron_jarvis.peers import store as S
from iron_jarvis.peers.models import PeerRecord
from iron_jarvis.providers.adapters.base import LLMResponse

INSTALL = "install-bearer-for-both-computers"
AUTH = {"Authorization": f"Bearer {INSTALL}"}
A_IP, B_IP = "10.0.0.1", "10.0.0.2"
A_HOST, B_HOST = f"{A_IP}:8787", f"{B_IP}:8787"

FIRST = "Sort the March photos into folders by place"
SECOND = "Write a short list of what changed in the garden plan"
DONE_WORDS = "Done on the desk: the list has five points."


# --------------------------------------------------------------------------- #
# harness: two computers, one network (as the 41-a and 41-b tests)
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


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _fresh_pool(monkeypatch):
    P._reset_for_tests()
    clock = _Clock()
    monkeypatch.setattr(P, "CLOCK", clock)
    yield clock
    P._reset_for_tests()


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


async def _pair(ca, cb, *, tasks: bool = True, pool: bool = True) -> None:
    """Pair; the desk lets the laptop send it tasks (the desk's switch); the
    laptop puts the desk in its pool (the laptop's own switch)."""
    shown = (await cb.post("/peers/code", json={"this_name": "desk"})).json()
    r = await ca.post("/peers/join", json={"address": B_HOST, "code": shown["code"]["code"],
                                            "name": "", "this_name": "laptop"})
    assert r.status_code == 200, r.text
    if tasks:
        on = await cb.patch("/peers/laptop/allows", json={A.SEND_TASKS: True})
        assert on.status_code == 200, on.text
    if pool:
        on = await ca.patch("/peers/desk/send-queued", json={"on": True})
        assert on.status_code == 200, on.text
        assert on.json()["after"] is True and on.json()["peer"]["send_queued"] is True
    await R.drain_tells()


class _Desk:
    """The desk's scripted model: it answers at once."""

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, *, system, messages, tools, session_id=None, **kw):
        self.calls += 1
        yield {"type": "final", "response": LLMResponse(text=DONE_WORDS), "provider": "openai", "model": "gpt-5"}


def _dispatcher(app) -> AssignmentDispatcher:
    disp = AssignmentDispatcher(app.state.platform)
    app.state.platform.assignment_dispatcher = disp
    return disp


def _take_the_one_slot(app) -> None:
    """This computer may run one session at a time, and one is running."""
    app.state.platform.config.max_concurrent_sessions = 1
    app.state.orchestrator._governed.add("a-run-already-here")


def _task_bodies(net: _Network) -> list[dict[str, Any]]:
    return [json.loads(c["body"]) for c in net.calls
            if c["method"] == "POST" and c["url"].endswith(TASK_DOOR_PATH)]


def _load_asks(net: _Network) -> list[dict[str, Any]]:
    return [c for c in net.calls if c["method"] == "GET" and c["url"].endswith(PEER_LOAD_PATH)]


def _remote_sessions(app) -> list[Session]:
    with session_scope(app.state.platform.engine) as db:
        rows = [s for s in db.exec(select(Session)) if str(s.origin or "").startswith("remote:")]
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


async def _all_settled(app, n: int, *, timeout_s: float = 30.0) -> list[Session]:
    """Wait for ``n`` tasks from another computer to end here and their
    answers to go (a test never leaves an answer in flight for the next)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    running = app.state.orchestrator._running
    while True:
        rows = await asyncio.to_thread(_remote_sessions, app)
        done = [r for r in rows
                if r.status in (SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED)
                and (running.get(r.id) is None or running[r.id].done())]
        if len(done) >= n or loop.time() > end:
            break
        await asyncio.sleep(0.05)
    await td.drain_replies()
    return rows


async def _queue(ca, task: str, where: str = "any", *, assignee: str = "builder", **extra: Any) -> str:
    r = await ca.post("/assignments", json={"assignee": assignee, "task": task, "where": where, **extra})
    assert r.status_code == 201, r.text
    return r.json()["assignment"]["id"]


async def _row(ca, row_id: str) -> dict[str, Any]:
    r = await ca.get(f"/assignments/{row_id}")
    assert r.status_code == 200, r.text
    return r.json()["assignment"]


def _peer_row(app, name: str) -> PeerRecord:
    return S.store_for(app.state.platform).get(name)


# --------------------------------------------------------------------------- #
# P1 — THE ACCEPTANCE
# --------------------------------------------------------------------------- #


async def test_busy_here_and_free_there_sends_it_there_and_the_answer_finishes_its_row(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    desk = _Desk()
    b.state.platform.router.stream = desk.stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _queue(ca, SECOND, "any", reason="the garden plan changed")
        assert (await _row(ca, row_id))["where"] == "any"

        out = await disp.tick()
        assert out["started"] == [row_id]
        # Sent ONCE, through the desk's task door, the task's own words (the
        # job card does not travel), with the way home.
        (body,) = _task_bodies(net)
        assert body["task"].startswith(SECOND) and "the garden plan changed" in body["task"]
        assert body["reply_to"].endswith("/agents/remote/desk/inbound") and body["reply_token"]
        assert "local_only" not in body and "ask_back" not in body
        assert len(_load_asks(net)) == 1
        row = await _row(ca, row_id)
        assert row["status"] == "running" and row["ran_on"] == "desk" and row["session_id"] == ""

        # The desk runs it as a task from this PC (low trust, none of its memory).
        sess = await _settled(b)
        assert sess.origin == "remote:laptop" and sess.status is SessionStatus.COMPLETED
        assert sess.trust == "low"

        # The answer came home and finished the row here.
        row = await _row(ca, row_id)
        assert row["status"] == "done", row
        assert row["ran_on"] == "desk" and DONE_WORDS in row["result"]
        assert row["files"] == []

        # Nothing is sent again: the next passes find nothing queued.
        await disp.tick()
        await disp.tick()
        assert len(_task_bodies(net)) == 1


async def test_free_here_runs_here_and_asks_nobody(tmp_path, lan, monkeypatch):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        started: list[str] = []

        async def _start(assignee):  # this PC's own start (its run is not this test's)
            started.append(assignee)
            return "here"

        monkeypatch.setattr(disp, "_start", _start)
        await _queue(ca, FIRST, "any")
        await disp.tick()
        assert started == ["builder"], "this PC goes first while it is free"
        assert _load_asks(net) == [] and _task_bodies(net) == []


# --------------------------------------------------------------------------- #
# P2 — a computer not in the pool is never chosen
# --------------------------------------------------------------------------- #


async def test_a_computer_not_in_the_pool_is_never_chosen_nor_asked(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, pool=False)
        # The switch starts off, and the card says so.
        view = (await ca.get("/peers")).json()
        (desk_view,) = view["peers"]
        assert desk_view["send_queued"] is False
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        any_id = await _queue(ca, FIRST, "any")
        await disp.tick()
        named_id = await _queue(ca, SECOND, "desk", assignee="researcher")
        await disp.tick()
        assert _load_asks(net) == [] and _task_bodies(net) == []
        any_row = await _row(ca, any_id)
        assert any_row["status"] == "queued"
        assert any_row["held_reason"] == P.held_words([P.NOT_IN_POOL])
        # The named computer is said by its name, with the one step.
        named = await _row(ca, named_id)
        assert named["where_name"] == "desk"
        assert named["held_reason"] == P.held_words([P.named_not_in_pool("desk")])

        # Turned on: the next pass sends the first one.
        assert (await ca.patch("/peers/desk/send-queued", json={"on": True})).status_code == 200
        out = await disp.tick()
        assert out["started"] == [any_id, named_id]
        assert len(_task_bodies(net)) == 2
        await _all_settled(b, 2)
        assert (await _row(ca, any_id))["status"] == "done"
        assert (await _row(ca, named_id))["status"] == "done"


async def test_a_task_for_this_pc_only_never_goes_and_never_asks(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        here_id = await _queue(ca, FIRST, "")  # the default
        await disp.tick()
        row = await _row(ca, here_id)
        assert row["where"] == "here" and row["held_reason"] == HELD_SLOTS
        assert _load_asks(net) == [] and _task_bodies(net) == []


# --------------------------------------------------------------------------- #
# P3 — Local only
# --------------------------------------------------------------------------- #


async def test_a_task_that_works_in_a_folder_here_never_goes_and_never_asks(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        store = a.state.platform.assignments
        rec, _ = await asyncio.to_thread(
            lambda: store.create("builder", FIRST, where="any", payload={"workspace_root": str(tmp_path)}))
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        row = await _row(ca, rec.id)
        assert row["status"] == "queued" and row["held_reason"] == P.held_words([P.NEEDS_FOLDER])


async def _local_only_row(app, task: str) -> str:
    store = app.state.platform.assignments
    rec, _ = await asyncio.to_thread(
        lambda: store.create("builder", task, payload={"local_only": True}, where="any"))
    return rec.id


async def test_a_local_only_task_never_goes_to_a_public_address(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        peer = _peer_row(a, "desk")
        with session_scope(a.state.platform.engine) as db:
            row = db.get(PeerRecord, peer.id)
            row.address = "http://203.0.113.7:8787"  # a public address
            db.add(row)
            db.commit()
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _local_only_row(a, FIRST)
        await disp.tick()
        assert _load_asks(net) == [] and _task_bodies(net) == []
        row = await _row(ca, row_id)
        assert row["status"] == "queued"
        assert row["held_reason"] == P.held_words([P.off_network("desk")])


async def test_a_local_only_task_says_so_and_the_desks_409_puts_it_back_here(tmp_path, lan, monkeypatch):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    from iron_jarvis.providers import egress

    # The desk would answer with a model off its network.
    real = egress.stays_on_this_network

    def _off(*args, **kw):
        return False

    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _local_only_row(a, FIRST)
        monkeypatch.setattr(egress, "stays_on_this_network", _off)
        try:
            out = await disp.tick()
        finally:
            monkeypatch.setattr(egress, "stays_on_this_network", real)
        assert out["started"] == []
        (body,) = _task_bodies(net)
        assert body["local_only"] is True, "the task told the desk it is Local only"
        assert _remote_sessions(b) == [], "the desk ran nothing"
        row = await _row(ca, row_id)
        assert row["status"] == "queued" and row["where"] == "here", "back to wait here"
        assert row["held_reason"] == P.local_only_refused("desk")
        assert row["ran_on"] == ""
        # Never elsewhere: later passes, past the pace, send nothing more.
        P.CLOCK.now += P.LOAD_EVERY_S + 1
        await disp.tick()
        assert len(_task_bodies(net)) == 1
        assert (await _row(ca, row_id))["held_reason"] == HELD_SLOTS


# --------------------------------------------------------------------------- #
# P4 — one task is never sent twice
# --------------------------------------------------------------------------- #


async def test_one_task_is_never_sent_twice(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    desk = _Desk()
    b.state.platform.router.stream = desk.stream
    store = a.state.platform.assignments
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        peer = _peer_row(a, "desk")
        # The claim is ONE compare-and-swap: the second claimer gets nothing.
        rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST, where="any"))
        won = await asyncio.to_thread(store.claim_for_peer, rec.id, peer.id, "desk")
        lost = await asyncio.to_thread(store.claim_for_peer, rec.id, peer.id, "desk")
        assert won is not None and lost is None
        # A restart never puts a row sent to another computer back.
        assert await asyncio.to_thread(store.requeue_lost, set()) == []
        assert (await asyncio.to_thread(store.get, rec.id)).status == "running"
        # A put back needs the claimer's own token.
        assert await asyncio.to_thread(store.put_back, rec.id, "not-the-token", "x") is None
        await asyncio.to_thread(store.cancel, rec.id)

        # Two passes at once: one send.
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _queue(ca, SECOND, "any")
        first, second = await asyncio.gather(disp.tick(), disp.tick())
        assert (first["started"] + second["started"]) == [row_id]
        assert len(_task_bodies(net)) == 1
        sess = await _settled(b)
        assert sess.status is SessionStatus.COMPLETED
        row = await asyncio.to_thread(store.get, row_id)
        assert row.status == "done"

        # The same answer again (the desk retries until it hears a 2xx), or
        # an answer into the room from another computer's name, changes nothing.
        again = await P.finish_from_answer(a.state.platform, row.remote_room, "desk", "done", {}, "again", [])
        assert again is False
        assert await asyncio.to_thread(
            lambda: store.finish_remote(row.id, room_id=row.remote_room, peer_name="spare",
                                        ending="failed", error="x")) is None


async def test_a_cancel_while_it_runs_there_is_kept_when_the_answer_comes(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    hold = asyncio.Event()

    class _Slow(_Desk):
        async def stream(self, **kw):
            await hold.wait()
            async for item in super().stream(**kw):
                yield item

    b.state.platform.router.stream = _Slow().stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _queue(ca, SECOND, "any")
        assert (await disp.tick())["started"] == [row_id]
        await asyncio.sleep(0.3)
        assert [x.status for x in _remote_sessions(b)] in ([SessionStatus.ACTIVE], []), "the desk still works on it"
        r = await ca.post(f"/assignments/{row_id}/cancel")
        assert r.status_code == 200 and r.json()["assignment"]["status"] == "cancelled"
        hold.set()
        await _settled(b)
        row = await _row(ca, row_id)
        assert row["status"] == "cancelled" and row["result"] == ""
        assert len(_task_bodies(net)) == 1


async def test_an_answer_that_failed_there_fails_the_row_and_files_are_kept(tmp_path):
    app = create_app(str(tmp_path / "laptop"))
    store = app.state.platform.assignments
    rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST, where="any"))
    won = await asyncio.to_thread(store.claim_for_peer, rec.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec.id, won.claim_token, "athr_room1")
    # An answer naming another computer, or into another room, changes nothing
    # while it still runs there.
    assert await P.finish_from_answer(app.state.platform, "athr_room1", "spare", "done", {}, "x", []) is False
    assert await P.finish_from_answer(app.state.platform, "athr_other", "desk", "done", {}, "x", []) is False
    assert (await asyncio.to_thread(store.get, rec.id)).status == "running"
    ok = await P.finish_from_answer(app.state.platform, "athr_room1", "desk", "done",
                                    {"outcome": "failed", "outcome_words": "The run failed: no model."},
                                    "It failed.", [str(tmp_path / "notes.txt")])
    assert ok is True
    row = await asyncio.to_thread(store.get, rec.id)
    assert row.status == "failed" and row.last_error == "The run failed: no model."
    assert store.as_dict(row)["files"] == [str(tmp_path / "notes.txt")]
    assert store.as_dict(row)["ran_on"] == "desk"
    # A progress line (not "done") never finishes a row.
    rec2, _ = await asyncio.to_thread(lambda: store.create("builder", SECOND, where="any"))
    won2 = await asyncio.to_thread(store.claim_for_peer, rec2.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec2.id, won2.claim_token, "athr_room2")
    assert await P.finish_from_answer(app.state.platform, "athr_room2", "desk", "progress", {}, "half", []) is False
    # Stopped there: cancelled here, said, never a failure strike.
    assert await P.finish_from_answer(app.state.platform, "athr_room2", "desk", "done",
                                      {"outcome": "stopped"}, "stopped", []) is True
    row2 = await asyncio.to_thread(store.get, rec2.id)
    assert row2.status == "cancelled" and row2.failure_count == 0 and row2.last_error == "Stopped on desk."


async def test_a_cancel_racing_the_answer_is_never_written_over(tmp_path):
    """Review (CLAUDE.md: a check made outside the lock its write is under):
    the answer's check-and-write and a Cancel's run one at a time
    (``store._ROW_LOCK``), so the Cancel the person saw is what the row says,
    or the Cancel finds the row already finished and says that."""
    import threading

    app = create_app(str(tmp_path / "laptop"))
    store = app.state.platform.assignments
    rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST, where="any"))
    won = await asyncio.to_thread(store.claim_for_peer, rec.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec.id, won.claim_token, "athr_race")
    seen: dict[str, Any] = {}
    real = store._finish_fn

    def _finish_fn(*args, **kwargs):
        settle = real(*args, **kwargs)

        def fn(row):
            # The answer has read the row RUNNING: a Cancel comes in now.
            t = threading.Thread(target=lambda: seen.setdefault("cancel", store.cancel(rec.id)))
            t.start()
            t.join(timeout=1.0)
            seen["thread"] = t
            return settle(row)

        return fn

    store._finish_fn = _finish_fn
    done = await asyncio.to_thread(
        lambda: store.finish_remote(rec.id, room_id="athr_race", peer_name="desk", ending="completed")
    )
    seen["thread"].join(timeout=10)
    del store._finish_fn
    final = await asyncio.to_thread(store.get, rec.id)
    assert done is not None and final.status == "done"
    # The Cancel waited for the answer, then found it finished: it says so.
    assert seen["cancel"] is not None and seen["cancel"].status == final.status


# --------------------------------------------------------------------------- #
# P5 — the pace
# --------------------------------------------------------------------------- #


async def test_a_busy_desk_is_asked_at_most_once_a_pace_then_takes_it_when_free(tmp_path, lan, _fresh_pool):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _Desk().stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        _take_the_one_slot(b)  # the desk is busy too
        row_id = await _queue(ca, SECOND, "any")
        for _ in range(4):
            await disp.tick()
        assert len(_load_asks(net)) == 1, "asked once, not every pass"
        row = await _row(ca, row_id)
        assert row["held_reason"] == "this PC is busy, desk is busy too"
        assert _task_bodies(net) == []
        # Within the pace: still nothing more.
        _fresh_pool.now += P.LOAD_EVERY_S - 1
        await disp.tick()
        assert len(_load_asks(net)) == 1
        # The desk frees up; past the pace it is asked again and takes it.
        b.state.orchestrator._governed.discard("a-run-already-here")
        _fresh_pool.now += 2
        out = await disp.tick()
        assert len(_load_asks(net)) == 2
        assert out["started"] == [row_id]
        await _settled(b)
        assert (await _row(ca, row_id))["status"] == "done"
        # Nothing waits that may go elsewhere: nobody is asked again.
        _fresh_pool.now += 10 * P.LOAD_EVERY_S
        await _queue(ca, FIRST, "here")
        await disp.tick()
        assert len(_load_asks(net)) == 2


# --------------------------------------------------------------------------- #
# P6 — the desk's door
# --------------------------------------------------------------------------- #


async def test_the_load_door_takes_only_a_pairing_with_send_me_tasks_on_and_its_own_work_goes_first(tmp_path, lan):
    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, tasks=False)
        token = S.store_for(a.state.platform).out_token(_peer_row(a, "desk"))
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}") as raw:
            # The install bearer and no token never open it.
            assert (await raw.get(PEER_LOAD_PATH, headers=AUTH)).status_code == 401
            assert (await raw.get(PEER_LOAD_PATH)).status_code == 401
            # "Send me tasks" off: 403 in words naming the desk.
            r = await raw.get(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 403
            assert r.json()["detail"] == A.switch_off_words(A.SEND_TASKS, "desk", "laptop")
            assert (await cb.patch("/peers/laptop/allows", json={A.SEND_TASKS: True})).status_code == 200
            r = await raw.get(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 200 and r.json() == {"slots_free": 4, "running": 0, "queued": 0}
            # The desk's own work first: with two slots, one run and one of
            # its own queued tasks waiting for a slot, none is free.
            b.state.platform.config.max_concurrent_sessions = 2
            b.state.orchestrator._governed.add("the-desks-own-run")
            store = b.state.platform.assignments
            rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST))
            await asyncio.to_thread(store.hold, rec.id, HELD_SLOTS)
            r = await raw.get(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})
            assert r.json() == {"slots_free": 0, "running": 1, "queued": 1}
            b.state.platform.config.max_concurrent_sessions = 8
            r = await raw.get(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})
            assert r.json() == {"slots_free": 6, "running": 1, "queued": 1}
            # Emergency stop on the desk: nothing is free there.
            b.state.platform.config.autonomy_kill_switch = True
            r = await raw.get(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})
            assert r.json()["slots_free"] == 0
            # Only a GET, and only exactly this path.
            assert (await raw.post(PEER_LOAD_PATH, headers={"Authorization": f"Bearer {token}"})).status_code == 401
    assert _is_exempt(PEER_LOAD_PATH) and not _is_exempt(PEER_LOAD_PATH + "/x")

    class _Req:
        def __init__(self, method: str) -> None:
            self.method = method
            self.url = httpx.URL(f"http://{B_HOST}{PEER_LOAD_PATH}")
            self.client = None
            self.headers: dict[str, str] = {}

    assert _exempt_for(_Req("GET")) and not _exempt_for(_Req("POST"))


# --------------------------------------------------------------------------- #
# P7 — a task from another computer never goes back into the pool
# --------------------------------------------------------------------------- #


async def test_a_task_from_another_computer_never_goes_back_into_the_pool(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        platform = a.state.platform
        # A run here that the desk sent (origin remote:).
        with session_scope(platform.engine) as db:
            sess = Session(task="a task from desk", origin="remote:desk")
            db.add(sess)
            db.commit()
            sid = sess.id
        tool = AssignWorkTool(platform)

        class _Ctx:
            session_id = sid
            project_id = ""

        out = await tool.execute({"agent": "builder", "task": FIRST, "where": "any"}, _Ctx())
        assert out.ok is False and out.error == P.FROM_ANOTHER_COMPUTER
        # Here it may queue (it runs on this PC).
        out = await tool.execute({"agent": "builder", "task": FIRST}, _Ctx())
        assert out.ok is True
        # A row such a run queued that says "any" (made around the tool) is
        # still never offered elsewhere, and nobody is asked.
        store = platform.assignments
        rec, _ = await asyncio.to_thread(
            lambda: store.create("reviewer", SECOND, source=f"agent:{sid}", where="any"))
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        assert (await asyncio.to_thread(store.get, rec.id)).status == "queued"

        # A chat names a computer by its name; an unknown name is said.
        class _Chat:
            session_id = "chat"
            project_id = ""

        out = await tool.execute({"agent": "builder", "task": SECOND, "where": "@Desk"}, _Chat())
        assert out.ok is True
        made = await asyncio.to_thread(store.get, out.data["assignment_id"])
        assert made.run_where == f"peer:{_peer_row(a, 'desk').id}" and made.where_name == "desk"
        out = await tool.execute({"agent": "builder", "task": SECOND, "where": "garage"}, _Chat())
        assert out.ok is False and out.error == P.no_such_computer("garage")
        r = await ca.post("/assignments", json={"assignee": "builder", "task": FIRST, "where": "garage"})
        assert r.status_code == 422 and r.json()["detail"] == P.no_such_computer("garage")


# --------------------------------------------------------------------------- #
# P8 — no answer within the long wait
# --------------------------------------------------------------------------- #


async def test_no_answer_within_the_long_wait_fails_the_row_in_words(tmp_path):
    from iron_jarvis.agents.threads import REMOTE_REPORT_LIMIT_S, not_reported_words

    app = create_app(str(tmp_path / "laptop"))
    platform = app.state.platform
    store = platform.assignments
    rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST, where="any"))
    won = await asyncio.to_thread(store.claim_for_peer, rec.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec.id, won.claim_token, "athr_room1")
    disp = _dispatcher(app)
    start = utcnow()
    platform.reply_clock = lambda: start + timedelta(seconds=REMOTE_REPORT_LIMIT_S - 60)
    await disp.sweep()
    assert (await asyncio.to_thread(store.get, rec.id)).status == "running", "still within the wait"
    platform.reply_clock = lambda: start + timedelta(seconds=REMOTE_REPORT_LIMIT_S + 60)
    await disp.sweep()
    row = await asyncio.to_thread(store.get, rec.id)
    assert row.status == "failed" and row.last_error == not_reported_words("desk", paired=True)


# --------------------------------------------------------------------------- #
# P9 — the switch is this PC's own
# --------------------------------------------------------------------------- #


async def test_the_send_queued_switch_is_this_pcs_press_only(tmp_path, lan):
    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb, pool=False)
        token = S.store_for(b.state.platform).out_token(_peer_row(b, "laptop"))
        async with httpx.AsyncClient(base_url=f"http://{A_HOST}") as raw:
            # The other computer's own token never opens this PC's switch.
            r = await raw.patch("/peers/desk/send-queued", json={"on": True},
                                headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 401
        assert _peer_row(a, "desk").send_queued is False
        r = await ca.patch("/peers/desk/send-queued", json={"on": "yes"})
        assert r.status_code == 422
        r = await ca.patch("/peers/nobody/send-queued", json={"on": True})
        assert r.status_code == 404
        r = await ca.patch("/peers/desk/send-queued", json={"on": True})
        assert r.status_code == 200 and r.json()["said"] == R.send_queued_words("desk", True)
        r = await ca.patch("/peers/desk/send-queued", json={"on": False})
        assert r.json()["before"] is True and r.json()["after"] is False
        assert _peer_row(a, "desk").send_queued is False


# --------------------------------------------------------------------------- #
# P10 — what is not "this PC is busy" never goes; a task there is not busy here
# --------------------------------------------------------------------------- #


async def test_emergency_stop_holds_it_here_and_asks_nobody(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        a.state.platform.config.autonomy_kill_switch = True
        row_id = await _queue(ca, FIRST, "any")
        await disp.tick()
        assert _load_asks(net) == [] and _task_bodies(net) == []
        row = await _row(ca, row_id)
        assert row["status"] == "queued" and row["held_reason"]
        assert not row["held_reason"].startswith(P.BUSY_HERE)


async def test_a_task_running_on_the_desk_never_keeps_the_agents_next_task_waiting_here(tmp_path, lan, monkeypatch):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    hold = asyncio.Event()

    class _Slow(_Desk):
        async def stream(self, **kw):
            await hold.wait()
            async for item in super().stream(**kw):
                yield item

    b.state.platform.router.stream = _Slow().stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        first = await _queue(ca, FIRST, "any")
        assert (await disp.tick())["started"] == [first]
        # This PC's slot frees; the agent's next task (this PC only) starts
        # here: the agent's task on the desk is not its work here.
        a.state.orchestrator._governed.discard("a-run-already-here")
        started: list[str] = []

        async def _start(assignee):
            started.append(assignee)
            return "here"

        monkeypatch.setattr(disp, "_start", _start)
        await _queue(ca, SECOND, "here")
        await disp.tick()
        assert started == ["builder"]
        assert len(_task_bodies(net)) == 1
        hold.set()
        await _settled(b)
        assert (await _row(ca, first))["status"] == "done"


# --------------------------------------------------------------------------- #
# P11 — chat reaches the switch: reads it, turns it off, a person's Undo
# --------------------------------------------------------------------------- #


def _tool_ctx(p):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id="chat_t1")


async def test_chat_reads_the_switch_turns_it_off_and_only_a_persons_undo_turns_it_back_on(tmp_path, lan):
    from fastapi import HTTPException

    from iron_jarvis.daemon.routes.undo import perform_undo
    from iron_jarvis.settings import records_peers as RP

    a, b = _two(tmp_path)
    lan({A_HOST: a, B_HOST: b})
    p = a.state.platform
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        res = await p.registry.invoke(RP.READER, {}, _tool_ctx(p), p.permissions)
        assert res.ok, res.error
        assert f"This PC's “{P.SEND_QUEUED_LABEL}” for desk: on." in res.output
        assert res.data["computers"][0]["send_queued"] is True
        # "all" is what the desk may do HERE: never this PC's own switch.
        res = await p.registry.invoke(RP.WRITER, {"computer": "desk", "switch": RP.ALL}, _tool_ctx(p),
                                      p.permissions)
        assert _peer_row(a, "desk").send_queued is True
        res = await p.registry.invoke(RP.WRITER, {"computer": "@Desk", "switch": RP.SEND_QUEUED}, _tool_ctx(p),
                                      p.permissions)
        assert res.ok, res.error
        assert _peer_row(a, "desk").send_queued is False
        card = res.data["record_change"]
        assert (card["label"], card["old"], card["new"]) == (f"“{P.SEND_QUEUED_LABEL}” for desk", "on", "off")
        assert R.send_queued_words("desk", False) in res.output
        action = (await ca.get(f"/config/changes/{card['change_id']}")).json()["action_id"]
        # A model's undo never turns it on (it sends work off this PC).
        with pytest.raises(HTTPException) as err:
            await perform_undo(p.config_writer.d, action)
        assert err.value.status_code == 409 and err.value.detail == RP.PRESS_TO_UNDO
        assert _peer_row(a, "desk").send_queued is False
        pressed = await ca.post(f"/undo/{action}")
        assert pressed.status_code == 200, pressed.text
        assert _peer_row(a, "desk").send_queued is True
        # Already off, said; the words arm the writer.
        assert RP.WRITER in RP.peers_tools_for("stop sending my queued tasks to the desk", ("desk",))
        assert RP.peers_tools_for("does desk get my queued tasks?", ("desk",)) == [RP.READER]
        await R.drain_tells()


# --------------------------------------------------------------------------- #
# P12 — review: the kinds closed (a project's folder, a mixed queue, a Cancel
# of a task running on another computer, a late "stopped")
# --------------------------------------------------------------------------- #


def _project(app, name: str, root: str) -> str:
    from iron_jarvis.core.models import Project

    with session_scope(app.state.platform.engine) as db:
        proj = Project(name=name, root=root)
        db.add(proj)
        db.commit()
        return proj.id


async def test_a_task_in_a_projects_folder_never_goes_and_never_asks(tmp_path, lan):
    """Both ways a queued run gets a folder on this PC: the task names one
    (``workspace_root``, above) or it is tagged to a project that has one (the
    orchestrator runs it in the project's folder). Through POST /assignments
    and through ``assign_work`` from a chat in that project."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _Desk().stream
    folder = tmp_path / "project-folder"
    folder.mkdir()
    with_folder = _project(a, "Garden", str(folder))
    without = _project(a, "Notes", "")
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        by_route = await _queue(ca, FIRST, "any", project_id=with_folder)
        tool = AssignWorkTool(a.state.platform)

        class _Chat:
            session_id = "chat"
            project_id = with_folder

        out = await tool.execute({"agent": "researcher", "task": SECOND, "where": "any"}, _Chat())
        assert out.ok is True, out.error
        by_tool = out.data["assignment_id"]
        made = await asyncio.to_thread(a.state.platform.assignments.get, by_tool)
        assert made.project_id == with_folder and made.run_where == "any"
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        for row_id in (by_route, by_tool):
            row = await _row(ca, row_id)
            assert row["status"] == "queued" and row["held_reason"] == P.held_words([P.NEEDS_FOLDER]), row
        # Review 2: a project with no folder stays here too (its notes and
        # files are this PC's: below).
        stays = await _queue(ca, FIRST, "any", assignee="reviewer", project_id=without)
        out2 = await disp.tick()
        assert out2["started"] == [] and _task_bodies(net) == [] and _load_asks(net) == []
        assert (await _row(ca, stays))["held_reason"] == P.held_words([P.NEEDS_PROJECT])


async def test_a_task_of_a_project_with_no_folder_never_goes_and_never_asks(tmp_path, lan):
    """Review 2 (close the kind): every project-tagged run here is grounded in
    the project's instructions, brief, knowledge (the text of files added to
    it) and recent work; none of that travels, so the task stays here. A
    project id that cannot be found stays too (unknown stays). A task with no
    project and nothing set for this PC still goes (the control)."""
    from iron_jarvis.core.models import ProjectKnowledge

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _Desk().stream
    notes = _project(a, "Notes", "")
    with session_scope(a.state.platform.engine) as db:
        db.add(ProjectKnowledge(project_id=notes, name="plan.txt", kind="file",
                                text="The garden plan: three beds, one path.", size=38))
        db.commit()
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        with_notes = await _queue(ca, FIRST, "any", project_id=notes)
        gone = await _queue(ca, FIRST, "any", assignee="reviewer", project_id="project_not_here")
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        for row_id in (with_notes, gone):
            row = await _row(ca, row_id)
            assert row["status"] == "queued" and row["held_reason"] == P.held_words([P.NEEDS_PROJECT]), row
        free_id = await _queue(ca, SECOND, "any", assignee="researcher")
        out = await disp.tick()
        assert out["started"] == [free_id]
        (body,) = _task_bodies(net)
        assert body["task"].startswith(SECOND)
        await _settled(b)
        assert (await _row(ca, free_id))["status"] == "done"


@pytest.mark.parametrize("knob", [
    {"provider": "openai"},
    {"model": "gpt-5"},
    {"allow_tools": ["read_file"]},
    {"max_steps": 5},
])
async def test_a_task_set_to_run_with_this_pcs_model_tools_or_steps_never_goes(tmp_path, lan, knob):
    """Review 2 (close the kind): the other computer runs the task's words
    with ITS models and its own keep list, so a task that names a model, a
    list of tools or a step limit for its run (every session knob of
    ``ASSIGNMENT_PAYLOAD_KEYS`` but the folder, above) stays here."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        row_id = await _queue(ca, FIRST, "any", payload=knob)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        row = await _row(ca, row_id)
        assert row["status"] == "queued" and row["held_reason"] == P.held_words([P.NEEDS_SETTINGS]), row


@pytest.mark.parametrize("case", ["git checkout", "cannot tell"])
async def test_a_task_that_works_on_this_pcs_own_code_never_goes_and_never_asks(tmp_path, lan, monkeypatch, case):
    """Review 3 (close the kind): with Git-native workspaces on and this
    PC's project root a git checkout, a queued run with no folder and no
    project works on a worktree of THAT checkout (``orchestrator.
    create_session``), so it stays here, nothing asked and nothing sent. A
    check that cannot be read keeps it here too."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    p = a.state.platform
    p.config.git_native = True
    (Path(p.config.project_root) / ".git").mkdir(parents=True, exist_ok=True)
    if case == "cannot tell":
        def _broken() -> bool:
            raise OSError("cannot read the folder")

        monkeypatch.setattr(p.orchestrator, "_git_enabled", _broken)
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        row_id = await _queue(ca, FIRST, "any")
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _task_bodies(net) == [] and _load_asks(net) == []
        row = await _row(ca, row_id)
        assert row["status"] == "queued" and row["held_reason"] == P.held_words([P.NEEDS_CODE]), row


async def test_git_native_on_without_a_checkout_here_still_lets_a_task_go(tmp_path, lan):
    """The check above is exact: Git-native workspaces on but no git
    checkout at this PC's project root runs on a scratch folder, so the task
    may still go to the free desk."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    a.state.platform.config.git_native = True
    assert not (Path(a.state.platform.config.project_root) / ".git").exists()
    b.state.platform.router.stream = _Desk().stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        row_id = await _queue(ca, FIRST, "any")
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        out = await disp.tick()
        assert out["started"] == [row_id] and len(_task_bodies(net)) == 1, out
        await _settled(b)


def test_every_session_knob_is_a_folder_or_a_setting_for_this_pc():
    """A new knob added to ``ASSIGNMENT_PAYLOAD_KEYS`` must be placed: it
    stays here (a folder or a setting for this PC) or the pool is changed on
    purpose."""
    from iron_jarvis.daemon.schemas import ASSIGNMENT_PAYLOAD_KEYS

    assert set(ASSIGNMENT_PAYLOAD_KEYS) == {"workspace_root", *P._KNOBS_FOR_THIS_PC}


async def test_a_local_only_task_whose_parent_cannot_be_read_never_goes_off_the_network(tmp_path, lan, monkeypatch):
    """Review 2 (note): unknown is Local only where it decides whether a task
    may go to a computer off your network."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        peer = _peer_row(a, "desk")
        with session_scope(a.state.platform.engine) as db:
            row = db.get(PeerRecord, peer.id)
            row.address = "http://203.0.113.7:8787"  # a public address
            db.add(row)
            db.commit()
        store = a.state.platform.assignments
        rec, _ = await asyncio.to_thread(
            lambda: store.create("builder", FIRST, source="agent:session_unreadable", where="any"))
        orch = a.state.orchestrator
        real = orch.get_session
        reads: list[str] = []

        def _get(sid):
            # The pool's first read (did another computer send it?) finds no
            # run; the Local only read after it fails (the database is busy).
            if sid == "session_unreadable":
                reads.append(sid)
                if len(reads) > 1:
                    raise RuntimeError("the database is locked")
            return real(sid)

        monkeypatch.setattr(orch, "get_session", _get)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        await disp.tick()
        assert _load_asks(net) == [] and _task_bodies(net) == []
        assert (await _row(ca, rec.id))["held_reason"] == P.held_words([P.off_network("desk")])
        assert len(reads) >= 2


async def test_a_later_task_held_for_its_own_reason_never_goes(tmp_path, lan):
    """Review 2: a LATER task of an agent busy here may travel only when ITS
    OWN hold reason is "this PC is busy". A model team member's later task
    that is Local only, while the member's model leaves your network, is held
    in that sentence and sent nowhere (the desk is on your network and free)."""
    from iron_jarvis.agents import model_team as MT

    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _Desk().stream
    p = a.state.platform
    p.agents_registry.register("codex", "Writes code.", [], provider="codex-cli", roles=["code"])
    store = p.assignments
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        busy, _ = await asyncio.to_thread(lambda: store.create("custom:codex", "Tidy the downloads folder"))
        assert (await asyncio.to_thread(store.claim_next, "custom:codex")).id == busy.id
        first = await _queue(ca, FIRST, "any", assignee="custom:codex")
        rec, _ = await asyncio.to_thread(
            lambda: store.create("custom:codex", SECOND, payload={"local_only": True}, where="any"))
        record = await asyncio.to_thread(p.agents_registry.get, "codex")
        own = await asyncio.to_thread(MT.local_only_refusal, p, record, "custom:codex")
        assert own, "the member's model must leave the network for this case"
        disp = _dispatcher(a)
        out = await disp.tick()
        # The first goes to the free desk (this PC is busy); the later one is
        # held in its own words and nothing more is sent.
        assert out["started"] == [first]
        assert len(_task_bodies(net)) == 1
        later = await _row(ca, rec.id)
        assert later["status"] == "queued" and "this work is Local only" in later["held_reason"], later
        assert not later["held_reason"].startswith(P.BUSY_HERE)
        await _settled(b)


async def test_a_task_that_may_travel_is_never_kept_waiting_behind_one_for_this_pc_only(tmp_path, lan):
    """The agent is busy here, its queue is [this PC only (older), any]: the
    second goes to the free desk in the same pass; the first waits here."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    b.state.platform.router.stream = _Desk().stream
    store = a.state.platform.assignments
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        # The builder is busy here with a task of its own.
        busy, _ = await asyncio.to_thread(lambda: store.create("builder", "Tidy the downloads folder"))
        assert (await asyncio.to_thread(store.claim_next, "builder")).id == busy.id
        here_id = await _queue(ca, FIRST, "here")
        any_id = await _queue(ca, SECOND, "any")
        later_here = await _queue(ca, "Rename the holiday photos", "here")
        disp = _dispatcher(a)
        out = await disp.tick()
        assert out["started"] == [any_id]
        (body,) = _task_bodies(net)
        assert body["task"].startswith(SECOND)
        assert len(_load_asks(net)) == 1
        first = await _row(ca, here_id)
        assert first["status"] == "queued" and first["held_reason"] == "builder is busy with another queued task"
        assert (await _row(ca, later_here))["status"] == "queued"
        await _settled(b)
        assert (await _row(ca, any_id))["status"] == "done"
        # Nothing else may travel: the next passes ask nobody.
        P.CLOCK.now += 10 * P.LOAD_EVERY_S
        await disp.tick()
        assert len(_load_asks(net)) == 1 and len(_task_bodies(net)) == 1


async def test_a_later_task_held_elsewhere_says_why(tmp_path, lan):
    """The desk is busy too: the later task that may travel is held in the
    pool's own words, not left saying nothing."""
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    store = a.state.platform.assignments
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        _take_the_one_slot(b)
        await asyncio.to_thread(lambda: store.create("builder", "Tidy the downloads folder"))
        await asyncio.to_thread(store.claim_next, "builder")
        await _queue(ca, FIRST, "here")
        any_id = await _queue(ca, SECOND, "any")
        disp = _dispatcher(a)
        out = await disp.tick()
        assert out["started"] == [] and _task_bodies(net) == []
        assert (await _row(ca, any_id))["held_reason"] == "this PC is busy, desk is busy too"


async def test_cancel_of_a_task_running_elsewhere_says_it_may_still_finish_there(tmp_path, lan):
    a, b = _two(tmp_path)
    net = lan({A_HOST: a, B_HOST: b})
    hold = asyncio.Event()

    class _Slow(_Desk):
        async def stream(self, **kw):
            await hold.wait()
            async for item in super().stream(**kw):
                yield item

    b.state.platform.router.stream = _Slow().stream
    async with _client(A_HOST) as ca, _client(B_HOST) as cb:
        await _pair(ca, cb)
        disp = _dispatcher(a)
        _take_the_one_slot(a)
        row_id = await _queue(ca, SECOND, "any")
        assert (await disp.tick())["started"] == [row_id]
        r = await ca.post(f"/assignments/{row_id}/cancel")
        assert r.status_code == 200, r.text
        said = P.cancelled_here_words("desk")
        assert said == "Cancelled here. desk may still finish it; its answer will not change this row."
        assert r.json()["said"] == said
        assert r.json()["assignment"]["last_error"] == said
        hold.set()
        await _settled(b)
        row = await _row(ca, row_id)
        assert row["status"] == "cancelled" and row["last_error"] == said and row["result"] == ""
        # A task cancelled before it went anywhere says nothing of the kind.
        here_id = await _queue(ca, FIRST, "here")
        r = await ca.post(f"/assignments/{here_id}/cancel")
        assert r.status_code == 200 and "said" not in r.json()
        assert r.json()["assignment"]["last_error"] == ""
        assert len(_task_bodies(net)) == 1


async def test_a_late_stopped_answer_never_changes_a_finished_or_cancelled_row(tmp_path):
    app = create_app(str(tmp_path / "laptop"))
    store = app.state.platform.assignments
    p = app.state.platform
    # Done there: a late "stopped" into the same room changes nothing.
    rec, _ = await asyncio.to_thread(lambda: store.create("builder", FIRST, where="any"))
    won = await asyncio.to_thread(store.claim_for_peer, rec.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec.id, won.claim_token, "athr_done")
    assert await P.finish_from_answer(p, "athr_done", "desk", "done", {}, DONE_WORDS,
                                      [str(tmp_path / "list.txt")]) is True
    before = await asyncio.to_thread(store.get, rec.id)
    assert before.status == "done"
    assert await P.finish_from_answer(p, "athr_done", "desk", "done", {"outcome": "stopped"}, "stopped", []) is False
    after = await asyncio.to_thread(store.get, rec.id)
    assert (after.status, after.remote_result, after.remote_files_json, after.last_error) == (
        before.status, before.remote_result, before.remote_files_json, before.last_error)
    # Cancelled here: a late "stopped" keeps the person's Cancel and its words.
    rec2, _ = await asyncio.to_thread(lambda: store.create("builder", SECOND, where="any"))
    won2 = await asyncio.to_thread(store.claim_for_peer, rec2.id, "peer_x", "desk")
    await asyncio.to_thread(store.set_room, rec2.id, won2.claim_token, "athr_cancel")
    await asyncio.to_thread(store.cancel, rec2.id)
    assert await P.finish_from_answer(p, "athr_cancel", "desk", "done", {"outcome": "stopped"}, "x", []) is False
    row2 = await asyncio.to_thread(store.get, rec2.id)
    assert row2.status == "cancelled" and row2.last_error == P.cancelled_here_words("desk")
    assert row2.remote_result == "" and store.as_dict(row2)["files"] == []
