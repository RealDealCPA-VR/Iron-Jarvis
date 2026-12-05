"""Your phone (next leaps 11-a, sixth review): the event loop never waits on
the paired phones' lock.

``PhoneDevices._lock`` is held by threads across SQLite commits (``touch``
on a phone's request, ``add``, ``switch_off``, ``switch_on``, ``remove``;
the busy timeout is 30 s). Every function the event loop calls synchronously
that 11-a added or changed reads memory only, or hands the wait to a thread.
Each test below holds the lock (or the store's own making lock) in a thread
and shows the loop call returns, or the loop keeps running, while the lock is
STILL held: the holder sets ``let_go`` only when it lets go, and lets go only
when the test says so (or after :data:`HOLD_MAX_S`, the safety net that makes
a broken build fail instead of hang). No sleep times anything.

  L1 ``PermissionEngine.mode_for`` and ``authorize`` (every lane's card
     question, the roster filters, Auto's candidates) answer at once.
  L2 ``PhoneDevices.paired_once`` answers from memory without the lock once
     it is known.
  L3 while the pairing answer is unknown the tool is held at once (fails
     closed) and ONE read starts off the loop; its answer is then used.
  L4 a failed read leaves the answer unknown, held, and is read again after
     ``RETRY_AFTER_S`` (an injected clock), never on the loop.
  L5 the registry's question (``held_for_pc``) waits in a thread.
  L6 the door's cookie check, the pairing form, a socket's admission, a switch-off and removal
     (which close the phone's sockets), the door's stop, the PC's phone
     routes and chat's ``phone_switch_off`` all wait in a thread.
  L7 the marks (``from_phone``, ``pc_started``, ``started_from``) and a
     card's held words are memory only.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import httpx
import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import devices as D
from iron_jarvis.phone.context import set_marks
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import PermissionMode
from tests.test_leap11a_phone_door_auth import _next, _open_socket, pair, phone_client

INSTALL = "install-word-for-the-phone-loop-tests"
#: The safety net: a broken build waits this long, then fails.
HOLD_MAX_S = 8.0
HELD = ("webhook_add", {"slug": "loop", "direction": "inbound"})
UNMARKED = ("", False, "")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door


class Holder:
    """Holds ``lock`` in a thread (a stand-in for ``touch`` committing under
    the lock while SQLite waits on a busy database) until released."""

    def __init__(self, lock: Any) -> None:
        self.lock = lock
        self.taken = threading.Event()
        self.release = threading.Event()
        self.let_go = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        with self.lock:
            self.taken.set()
            self.release.wait(HOLD_MAX_S)
        self.let_go.set()

    def __enter__(self) -> "Holder":
        self.thread.start()
        assert self.taken.wait(HOLD_MAX_S)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release.set()
        self.thread.join(HOLD_MAX_S)


def _store(p) -> D.PhoneDevices:
    return D.store_for_engine(p.engine)


async def _pair(p) -> dict[str, Any]:
    view, _cookie = await asyncio.to_thread(_store(p).add, "Pocket")
    return view


async def _unmarked(fn):
    """Run ``fn()`` in work no person at this PC started (its own task, so
    the marks do not leak)."""

    async def run():
        set_marks(UNMARKED)
        return fn()

    return await asyncio.create_task(run())


async def _loop_ran(holder: Holder, task: asyncio.Future) -> None:
    """The loop runs other work while ``task`` waits on the held lock."""
    for _ in range(50):
        await asyncio.sleep(0)
    assert not holder.let_go.is_set(), "the event loop waited for the lock"
    assert not task.done(), "the call never reached the lock (the test checks nothing)"


# --------------------------------------------------------------------------- #
# L1 the card question
# --------------------------------------------------------------------------- #


async def test_the_card_question_answers_at_once_while_a_thread_holds_the_lock(setup):
    app, _door = setup
    p = app.state.platform
    await _pair(p)
    tool, args = HELD
    with Holder(_store(p)._lock) as h:  # noqa: SLF001 — the store's own lock
        mode = await _unmarked(lambda: p.permissions.mode_for(tool, {}, args=args))
        decision = await _unmarked(lambda: p.permissions.authorize(tool, args, {}))
        assert not h.let_go.is_set(), "mode_for or authorize waited for the lock"
    assert mode is PermissionMode.DENY
    assert decision.allowed is False and decision.held == A.ON_ITS_OWN + A.held_words(tool, args)


# --------------------------------------------------------------------------- #
# L2 the pairing answer, once known
# --------------------------------------------------------------------------- #


async def test_paired_once_answers_from_memory_without_the_lock(setup):
    app, _door = setup
    p = app.state.platform
    await _pair(p)
    store = _store(p)
    with Holder(store._lock) as h:  # noqa: SLF001
        assert store.paired_once() is True
        assert A.paired_cached(p.engine) is True
        assert not h.let_go.is_set(), "paired_once waited for the lock"


# --------------------------------------------------------------------------- #
# L3 unknown: held at once, read off the loop
# --------------------------------------------------------------------------- #


async def test_an_unknown_pairing_is_held_at_once_and_read_off_the_loop(setup):
    app, _door = setup
    p = app.state.platform
    tool, args = HELD
    store = _store(p)
    store._paired_once = None  # noqa: SLF001 — as if the read at build had failed
    with Holder(store._lock) as h:  # noqa: SLF001
        mode = await _unmarked(lambda: p.permissions.mode_for(tool, {}, args=args))
        assert not h.let_go.is_set(), "the unknown answer was read on the loop"
        assert mode is PermissionMode.DENY  # fails closed while unknown
        read = A.last_read(p.engine)  # the read the ask started
        assert read is not None and not read.done()
        assert A.read_pairing_later(p.engine) is read  # one at a time
        assert await _unmarked(lambda: p.permissions.mode_for(tool, {}, args=args)) is PermissionMode.DENY
        assert A.last_read(p.engine) is read
    assert await asyncio.wrap_future(read) is False
    assert store.paired_known() is False
    # Known now: no phone was ever paired, so nothing is held.
    assert await _unmarked(lambda: p.permissions.mode_for(tool, {}, args=args)) is not PermissionMode.DENY


# --------------------------------------------------------------------------- #
# L4 a failed read is read again, off the loop
# --------------------------------------------------------------------------- #


async def test_a_failed_read_is_read_again_after_the_wait(setup, monkeypatch):
    app, _door = setup
    p = app.state.platform
    tool, args = HELD
    store = _store(p)
    store._paired_once = None  # noqa: SLF001
    now = [1000.0]
    monkeypatch.setattr(A, "_clock", lambda: now[0])
    monkeypatch.setattr(A, "_FAILED_AT", {})
    real = D.PhoneDevices.paired_once
    fails = [1]

    def flaky(self):
        if fails[0]:
            fails[0] -= 1
            raise OSError("database is locked")
        return real(self)

    monkeypatch.setattr(D.PhoneDevices, "paired_once", flaky)
    ask = lambda: p.permissions.mode_for(tool, {}, args=args)  # noqa: E731
    monkeypatch.setattr(A, "_READING", {})
    assert await _unmarked(ask) is PermissionMode.DENY
    first = A.last_read(p.engine)
    assert first is not None
    assert await asyncio.wrap_future(first) is True  # failed: held
    assert store.paired_known() is None  # nothing kept from a failed read
    # Within the wait: still held, and no second read is started.
    assert await _unmarked(ask) is PermissionMode.DENY
    assert A.last_read(p.engine) is first
    # After it: the next ask reads again, off the loop, and the answer lands.
    now[0] += A.RETRY_AFTER_S
    assert await _unmarked(ask) is PermissionMode.DENY
    again = A.last_read(p.engine)
    assert again is not None and again is not first
    assert await asyncio.wrap_future(again) is False
    assert store.paired_known() is False
    assert await _unmarked(ask) is not PermissionMode.DENY


# --------------------------------------------------------------------------- #
# L5 the registry's question
# --------------------------------------------------------------------------- #


async def test_the_registrys_question_waits_in_a_thread(setup):
    app, _door = setup
    p = app.state.platform
    tool, args = HELD
    store = _store(p)
    store._paired_once = None  # noqa: SLF001 — so the read has to wait for the lock

    async def ask():
        set_marks(UNMARKED)
        return await A.held_for_pc(tool, args, p.engine)

    with Holder(store._lock) as h:  # noqa: SLF001
        task = asyncio.ensure_future(ask())
        await _loop_ran(h, task)
    got = await asyncio.wait_for(task, HOLD_MAX_S)
    assert got == ""  # no phone was ever paired here


# --------------------------------------------------------------------------- #
# L6 the door, the sockets, the PC's routes and chat's switch-off
# --------------------------------------------------------------------------- #


async def test_the_doors_cookie_check_waits_in_a_thread(setup):
    app, door = setup
    async with phone_client(door) as c:
        await pair(door, c)
        with Holder(door.store()._lock) as h:  # noqa: SLF001
            task = asyncio.ensure_future(c.get("/api/health"))
            await _loop_ran(h, task)
        r = await asyncio.wait_for(task, HOLD_MAX_S)
    assert r.status_code == 200, r.text


async def test_the_pairing_form_adds_the_phone_in_a_thread(setup):
    from tests.test_leap11a_phone_door_auth import ORIGIN

    app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        with Holder(door.store()._lock) as h:  # noqa: SLF001
            task = asyncio.ensure_future(
                c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": ORIGIN}))
            await _loop_ran(h, task)
        r = await asyncio.wait_for(task, HOLD_MAX_S)
    assert r.status_code == 303, r.text


async def test_a_sockets_admission_waits_in_a_thread(setup):
    app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    with Holder(door.store()._lock) as h:  # noqa: SLF001
        outbox, task, _inbox = await _open_socket(door, cookie)
        await _loop_ran(h, task)
        assert outbox.empty()
    assert (await _next(outbox))["type"] == "websocket.accept"
    await door.switch_off(cookie.split(".", 1)[0])
    await asyncio.wait_for(task, HOLD_MAX_S)


@pytest.mark.parametrize("how", ["switch_off", "remove"])
async def test_a_switch_off_or_removal_closes_its_sockets_without_the_loop_waiting(setup, how):
    app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    phone_id = cookie.split(".", 1)[0]
    with Holder(door.store()._lock) as h:  # noqa: SLF001
        task = asyncio.ensure_future(getattr(door, how)(phone_id))
        await _loop_ran(h, task)
    got = await asyncio.wait_for(task, HOLD_MAX_S)
    assert got is not None and got["id"] == phone_id


async def test_the_doors_stop_waits_in_a_thread(setup):
    app, door = setup
    async with phone_client(door) as c:
        await pair(door, c)
    with Holder(door.store()._lock) as h:  # noqa: SLF001
        task = asyncio.ensure_future(door.stop())
        await _loop_ran(h, task)
    await asyncio.wait_for(task, HOLD_MAX_S)


@pytest.mark.parametrize("method,path", [
    ("GET", "/phone"),
    ("PATCH", "/phone/devices/{id}"),
    ("POST", "/phone/devices/{id}/off"),
    ("DELETE", "/phone/devices/{id}"),
])
async def test_the_pcs_phone_routes_wait_in_a_thread(setup, method, path):
    app, door = setup
    p = app.state.platform
    view = await _pair(p)
    p.phone_door = None  # the route's own path, with no door running
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                                 headers={"Authorization": f"Bearer {INSTALL}"}) as pc:
        with Holder(_store(p)._lock) as h:  # noqa: SLF001
            kw = {"json": {"name": "Other"}} if method == "PATCH" else {}
            task = asyncio.ensure_future(pc.request(method, path.format(id=view["id"]), **kw))
            await _loop_ran(h, task)
        r = await asyncio.wait_for(task, HOLD_MAX_S)
    assert r.status_code == 200, r.text


async def test_chats_phone_switch_off_makes_and_reads_the_store_in_a_thread(setup):
    app, _door = setup
    p = app.state.platform
    await _pair(p)
    tool = p.registry.get("phone_switch_off")
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                      event_bus=p.event_bus, engine=p.engine, thread_id="chat_loop")
    # The store's making lock: held while another thread makes a store (its
    # first making creates the tables).
    with Holder(D._STORE_LOCK) as h:  # noqa: SLF001
        task = asyncio.ensure_future(tool.execute({"phone": "all"}, ctx))
        await _loop_ran(h, task)
    await asyncio.wait_for(task, HOLD_MAX_S)


# --------------------------------------------------------------------------- #
# L7 memory only
# --------------------------------------------------------------------------- #


async def test_the_marks_and_a_cards_held_words_are_memory_only(setup):
    from iron_jarvis.core.approvals import ChatApprovals
    from iron_jarvis.phone.context import from_phone, pc_started, started_from

    app, _door = setup
    p = app.state.platform
    await _pair(p)
    # Seventh review: the registry asks the pairing for a destination's Allow
    # (``destination_held_words``), from memory on the loop too.
    reg = ChatApprovals(engine=p.engine)
    approval_id, _fut = reg.request(*HELD)
    with Holder(_store(p)._lock) as h, Holder(D._STORE_LOCK) as h2:  # noqa: SLF001
        assert (from_phone(), pc_started(), started_from()) == ("", False, "")
        assert reg.held_words(approval_id) == A.held_words(*HELD)
        assert reg.destination_held_words(approval_id) == A.held_words(*HELD)
        assert reg.resolve(approval_id, "once", actor="phone") is False
        assert not h.let_go.is_set() and not h2.let_go.is_set()


# --------------------------------------------------------------------------- #
# L8 the /mcp door's card question has the call's arguments
# --------------------------------------------------------------------------- #


def test_the_mcp_doors_card_question_passes_the_calls_arguments():
    """Every lane that cards one call passes ``args=`` to ``mode_for`` (a
    tool held for the PC only for some of its arguments); the /mcp door
    too."""
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis" / "mcpserver" / "server.py"
    tree = ast.parse(src.read_text(encoding="utf-8").replace("\r\n", "\n"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_call_tool")
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "mode_for"]
    assert calls, "the /mcp door no longer asks mode_for: read this test again"
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert "args" in kw and getattr(kw["args"], "id", "") == "arguments", ast.unparse(c)
