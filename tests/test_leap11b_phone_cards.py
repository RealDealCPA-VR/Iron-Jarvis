"""Watch and steer coding work from the phone (next leaps 11-b): a card that
always asks, answered on the phone.

Driven through the real door (``phone/door.PhoneDoor``) in front of a real
``create_app``, the network an httpx ASGI transport from a Tailscale address
(as in ``test_leap11a_phone_door_auth.py``). The store's clock is injected,
never a sleep.

  C1 (D-11.2) a phone signed in under a day answers a card that always asks
     (a push on a session's branch, a project's own command, a risky page
     click, a spend): the run waiting on it goes on, and the card's
     ``interrupt.answered`` says ``answered_on: "phone"`` (a PC answer
     does not).
  C2 a day after the phone signed in, an Allow on such a card waits for the
     PC in words (the card keeps waiting); Deny is the phone's; an ordinary
     card is still answered.
  C3 letting work leave a Local only chat, turning Local only off and
     letting Iron Jarvis read a program's windows wait for the PC however
     fresh the sign-in.
  C4 signing in again: a phone that is still paired types a new code; it
     keeps its row and name, gets a new key (the old cookie is refused), and
     the cards are answered on it again.
  C5 the registry is the backstop: ``ChatApprovals.resolve`` itself refuses
     a stale phone's Allow, whatever route asked.
  C6 Build › Code: ``HostedService.answer`` asks the same question.
  C7 the phone destination still gets no message for such a card (the
     messaging-service rule is unchanged), with a phone paired.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

from iron_jarvis.core.approvals import INTERRUPT_ANSWERED, InterruptNote, flush_interrupt_notes
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import devices as D
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor

INSTALL = "install-word-for-the-phone-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
ORIGIN = f"http://{PC}:8789"
SAME = {"Origin": ORIGIN}

#: The cards that always ask, by the kind they are filed with (D-11.2's list).
ALWAYS_ASK = [
    ("git_push", {"branch": "ij/fix"}, {"once_only": True, "once_reason": "git"}),
    ("shell", {"command": "npm run deploy"}, {"once_only": True, "once_reason": "command"}),
    ("browser_click", {"ref": "Pay"}, {"once_only": True, "once_reason": "page"}),
    ("media_generate", {"prompt": "x"}, {"cost_note": "Generate 1 image for 12 credits"}),
]
#: The kinds an Allow from the phone never answers.
PC_ONLY = [
    ("web_search", {"q": "x"}, {"once_only": True, "once_reason": "local_only"}),
    ("chat_local_only", {"on": False}, {"once_only": True, "once_reason": "privacy"}),
    ("desktop_read", {"program": "x"}, {"once_only": True, "once_reason": "program"}),
]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    now = [utcnow()]
    store = D.PhoneDevices(platform.engine, clock=lambda: now[0])
    monkeypatch.setitem(D._STORES, platform.engine, store)
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door, now


def phone_client(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False)


def pc_client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                             headers={"Authorization": f"Bearer {INSTALL}"})


async def paired(door: PhoneDoor, name: str = "Pocket") -> httpx.AsyncClient:
    c = phone_client(door)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": name}, headers=SAME)
    assert r.status_code == 303, r.text
    return c


def _answers(platform) -> list[dict]:
    return [dict(e.payload) for e in platform.event_bus.history if e.type == INTERRUPT_ANSWERED]


class _Run:
    """A run waiting on its card, the way every lane waits (the future the
    registry hands out), that goes on once the card is answered."""

    def __init__(self, platform, tool: str, args: dict, kind: dict) -> None:
        self.approvals = platform.approvals
        self.id, self.fut = self.approvals.request(tool, dict(args), **kind)
        self.note = InterruptNote(platform.event_bus, kind="card", tool=tool, surface="build",
                                  ask_id=self.id, once_only=bool(kind.get("once_only")))
        self.note.asked()
        self.went_on: list[str] = []
        self.task = asyncio.ensure_future(self._wait())

    async def _wait(self) -> None:
        decision = await self.fut
        self.note.answered(decision, "app")
        self.approvals.pop(self.id)
        if decision != "deny":
            self.went_on.append(decision)

    async def settled(self) -> None:
        await asyncio.wait_for(self.task, timeout=10)
        await flush_interrupt_notes()


# --------------------------------------------------------------------------- #
# C1 a phone signed in under a day answers it, and the run goes on
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("tool", "args", "kind"), ALWAYS_ASK, ids=[k[0] for k in ALWAYS_ASK])
async def test_a_card_that_always_asks_is_answered_on_a_phone_signed_in_under_a_day(setup, tool, args, kind):
    app, door, now = setup
    platform = app.state.platform
    run = _Run(platform, tool, args, kind)
    assert platform.approvals.once_kind(run.id), "not a card that always asks"
    c = await paired(door)
    now[0] += timedelta(hours=23, minutes=59)
    async with aclosing(c):
        r = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "once"}, headers=SAME)
        assert r.status_code == 200, r.text
    await run.settled()
    assert run.went_on == ["once"]
    mine = [a for a in _answers(platform) if a.get("ask_id") == run.id]
    assert len(mine) == 1 and mine[0]["answered_on"] == "phone" and mine[0]["decision"] == "once"


async def test_the_same_card_answered_on_the_pc_says_nothing_about_a_phone(setup):
    app, door, _now = setup
    platform = app.state.platform
    tool, args, kind = ALWAYS_ASK[0]
    run = _Run(platform, tool, args, kind)
    await (await paired(door)).aclose()
    async with pc_client(app) as pc:
        r = await pc.post(f"/chat/approvals/{run.id}", json={"decision": "once"})
        assert r.status_code == 200, r.text
    await run.settled()
    mine = [a for a in _answers(platform) if a.get("ask_id") == run.id]
    assert len(mine) == 1 and "answered_on" not in mine[0]


# --------------------------------------------------------------------------- #
# C2 a day after signing in: the Allow waits for the PC, Deny does not
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("tool", "args", "kind"), ALWAYS_ASK, ids=[k[0] for k in ALWAYS_ASK])
async def test_a_day_after_signing_in_the_allow_waits_for_the_pc(setup, tool, args, kind):
    app, door, now = setup
    platform = app.state.platform
    run = _Run(platform, tool, args, kind)
    c = await paired(door)
    now[0] += timedelta(days=1, seconds=1)
    async with aclosing(c):
        for decision in ("once", "conversation", "always"):
            r = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": decision}, headers=SAME)
            assert r.status_code == 403, r.text
            assert "Pocket signed in more than a day ago" in r.json()["detail"]
        assert not run.fut.done()
        no = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "deny"}, headers=SAME)
        assert no.status_code == 200, no.text
    await run.settled()
    assert run.went_on == []


async def test_an_ordinary_card_is_answered_on_a_phone_whatever_its_sign_in(setup):
    app, door, now = setup
    platform = app.state.platform
    run = _Run(platform, "read_file", {"path": "a.txt"}, {})
    assert platform.approvals.once_kind(run.id) == ""
    c = await paired(door)
    now[0] += timedelta(days=5)
    async with aclosing(c):
        r = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "once"}, headers=SAME)
        assert r.status_code == 200, r.text
    await run.settled()
    assert run.went_on == ["once"]


# --------------------------------------------------------------------------- #
# C3 the kinds that are the PC's
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("tool", "args", "kind"), PC_ONLY, ids=[k[2]["once_reason"] for k in PC_ONLY])
async def test_local_only_and_a_programs_windows_wait_for_the_pc_however_fresh(setup, tool, args, kind):
    app, door, _now = setup
    platform = app.state.platform
    run = _Run(platform, tool, args, kind)
    c = await paired(door)
    async with aclosing(c):
        r = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "once"}, headers=SAME)
        assert r.status_code == 403 and r.json()["detail"] == A.CARD_PC_ONLY
        assert not run.fut.done()
        no = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "deny"}, headers=SAME)
        assert no.status_code == 200, no.text
    await run.settled()
    assert run.went_on == []


# --------------------------------------------------------------------------- #
# C4 signing in again
# --------------------------------------------------------------------------- #


async def test_signing_in_again_keeps_the_phone_and_answers_the_cards_again(setup):
    app, door, now = setup
    platform = app.state.platform
    c = await paired(door)
    store = D.store_for(platform)
    [before] = store.list()
    old_cookie = c.cookies.get(D.COOKIE)
    now[0] += timedelta(days=2)
    tool, args, kind = ALWAYS_ASK[0]
    run = _Run(platform, tool, args, kind)
    async with aclosing(c):
        stale = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "once"}, headers=SAME)
        assert stale.status_code == 403
        assert store.list()[0]["cards_here"] is False
        code, _ = door.codes.make()
        again = await c.post("/pair", data={"code": code, "name": "Another name"}, headers=SAME)
        assert again.status_code == 303, again.text
        new_cookie = again.cookies.get(D.COOKIE)
        assert new_cookie and new_cookie != old_cookie
        [after] = store.list()
        assert after["id"] == before["id"] and after["name"] == "Pocket"
        assert after["cards_here"] is True
        ok = await c.post(f"/api/chat/approvals/{run.id}", json={"decision": "once"}, headers=SAME)
        assert ok.status_code == 200, ok.text
    await run.settled()
    assert run.went_on == ["once"]
    async with phone_client(door) as old:
        old.cookies.set(D.COOKIE, old_cookie)
        assert (await old.get("/api/health")).status_code == 401
    kinds = [(e.type, dict(e.payload).get("what")) for e in platform.event_bus.history]
    assert ("phone.changed", "signed_in") in kinds


async def test_a_switched_off_phone_that_types_a_new_code_is_paired_as_a_new_phone(setup):
    app, door, _now = setup
    store = D.store_for(app.state.platform)
    c = await paired(door)
    async with aclosing(c):
        [first] = store.list()
        await door.switch_off(first["id"])
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket 2"}, headers=SAME)
        assert r.status_code == 303, r.text
    by_name = {p["name"]: p for p in store.list()}
    assert set(by_name) == {"Pocket", "Pocket 2"}
    assert by_name["Pocket"]["switched_off_at"] and not by_name["Pocket 2"]["switched_off_at"]


# --------------------------------------------------------------------------- #
# C5 the registry is the backstop
# --------------------------------------------------------------------------- #


async def test_the_registry_refuses_a_stale_phones_allow_whatever_route_asked(setup):
    app, _door, _now = setup
    approvals = app.state.platform.approvals
    tool, args, kind = ALWAYS_ASK[0]
    stale_id, stale_fut = approvals.request(tool, dict(args), **kind)
    fresh_id, fresh_fut = approvals.request(tool, dict(args), **kind)
    local_id, local_fut = approvals.request(*PC_ONLY[0][:2], **PC_ONLY[0][2])
    with as_phone("phone_x", "Pocket", False):
        assert approvals.resolve(stale_id, "once") is False
        assert approvals.resolve(stale_id, "deny") is True
    with as_phone("phone_x", "Pocket", True):
        assert approvals.resolve(local_id, "once") is False
        assert approvals.resolve(fresh_id, "once") is True
    assert stale_fut.result() == "deny" and fresh_fut.result() == "once" and not local_fut.done()
    # the PC's own answer is unchanged
    assert approvals.resolve(local_id, "once") is True


# --------------------------------------------------------------------------- #
# C6 Build › Code asks the same
# --------------------------------------------------------------------------- #


class _Driver:
    def __init__(self) -> None:
        self.told: list[str] = []

    async def answer(self, ask, decision, message, answers) -> None:  # noqa: ANN001
        self.told.append(decision)


def _hosted(platform, event: dict):
    from iron_jarvis.hosted import service as HS

    svc = HS.service_for(platform)
    ask = SimpleNamespace(id="req_1", kind="approval", tool="Bash", event=event, can_session=False, data={})
    driver = _Driver()
    live = SimpleNamespace(asks={"req_1": ask}, driver=driver, harness=HS.CLAUDE, notes={}, sid="s1")

    async def _row(sid):  # noqa: ANN001
        return SimpleNamespace(id=sid)

    svc._row = _row  # noqa: SLF001
    svc.live["s1"] = live
    svc._emit = lambda live, ev: None  # noqa: SLF001
    return svc, live, driver


@pytest.mark.parametrize("event", [{"once_only": True}, {"cost_note": "12 credits"}],
                         ids=["once_only", "priced"])
async def test_build_code_asks_the_same_question(setup, event):
    from iron_jarvis.hosted.service import Refused

    app, _door, _now = setup
    svc, live, driver = _hosted(app.state.platform, dict(event))
    with as_phone("phone_x", "Pocket", False):
        with pytest.raises(Refused) as got:
            await svc.answer("s1", "req_1", "allow")
        assert got.value.status == 403 and "signed in more than a day ago" in got.value.sentence
        assert "req_1" in live.asks and driver.told == []
    with as_phone("phone_x", "Pocket", True):
        done = await svc.answer("s1", "req_1", "allow")
    assert done["ok"] is True and driver.told == ["allow"]


async def test_build_code_keeps_a_local_only_card_for_the_pc(setup):
    from iron_jarvis.hosted.service import Refused

    app, _door, _now = setup
    svc, live, driver = _hosted(app.state.platform, {"local_only": True})
    with as_phone("phone_x", "Pocket", True):
        with pytest.raises(Refused) as got:
            await svc.answer("s1", "req_1", "allow")
        assert got.value.sentence == A.CARD_PC_ONLY
        done = await svc.answer("s1", "req_1", "deny")
    assert done["ok"] is True and driver.told == ["deny"]


# --------------------------------------------------------------------------- #
# C6b every answer seam says where it was pressed (review round 2): the card
# route's registry (C1/C2 above), Build › Code's answer and an app's question
# (``mcp_turn._Ask.resolve``) each call ``note_answered_here``.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("place", "said"), [("phone", "phone"), ("pc", None)])
async def test_a_build_code_answer_says_answered_on_phone_only_when_pressed_on_one(setup, place, said):
    from contextlib import nullcontext

    app, _door, _now = setup
    platform = app.state.platform
    svc, live, driver = _hosted(platform, {})
    note = InterruptNote(platform.event_bus, kind="card", tool="Bash", surface="build_app", ask_id="req_1")
    note.asked()
    live.notes["req_1"] = note
    where = as_phone("phone_x", "Pocket", True) if place == "phone" else nullcontext()
    with where:
        done = await svc.answer("s1", "req_1", "allow")
    await flush_interrupt_notes()
    assert done["ok"] is True and driver.told == ["allow"]
    mine = [a for a in _answers(platform) if a.get("ask_id") == "req_1"]
    assert len(mine) == 1, mine
    assert mine[0].get("answered_on") == said


async def test_a_build_code_answer_with_no_metric_leaves_no_note_behind(setup):
    from iron_jarvis.core import approvals as AP

    app, _door, _now = setup
    svc, live, driver = _hosted(app.state.platform, {})
    live.asks["req_nometric"] = live.asks.pop("req_1")
    live.asks["req_nometric"].id = "req_nometric"
    with as_phone("phone_x", "Pocket", True):
        done = await svc.answer("s1", "req_nometric", "allow")
    assert done["ok"] is True and driver.told == ["allow"]
    with AP._ANSWERED_HERE_LOCK:  # noqa: SLF001
        assert "req_nometric" not in AP._ANSWERED_HERE  # noqa: SLF001


@pytest.mark.parametrize(("place", "said"), [("phone", "phone"), ("pc", None)])
async def test_an_apps_question_says_answered_on_phone_only_when_pressed_on_one(setup, place, said):
    from contextlib import nullcontext

    from iron_jarvis.daemon import mcp_turn as MT

    app, _door, _now = setup
    platform = app.state.platform
    loop = asyncio.get_running_loop()
    ask_id = f"elic_{place}"
    ask = MT._Ask(id=ask_id, kind="elicitation", turn=None, loop=loop, fut=loop.create_future(),  # noqa: SLF001
                  pack="pack", call_id="c1")
    note = InterruptNote(platform.event_bus, kind="question", tool="pack", surface="chat", ask_id=ask_id)
    note.asked()
    where = as_phone("phone_x", "Pocket", True) if place == "phone" else nullcontext()
    with where:
        assert ask.resolve("accept", {"x": 1}) is True
    assert await asyncio.wait_for(ask.fut, timeout=10) == ("accept", {"x": 1})
    note.answered("answered", ask.actor)
    await flush_interrupt_notes()
    mine = [a for a in _answers(platform) if a.get("ask_id") == ask_id]
    assert len(mine) == 1, mine
    assert mine[0].get("answered_on") == said


# --------------------------------------------------------------------------- #
# C7 the phone destination still gets no message for it
# --------------------------------------------------------------------------- #


#: The safety cards among them (``core/approvals.SAFETY_REASONS``).
SAFETY = ALWAYS_ASK[:3]


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize(("tool", "args", "kind"), SAFETY, ids=[k[0] for k in SAFETY])
async def test_the_phone_destination_still_gets_no_message_for_it(setup, tool, args, kind):
    from iron_jarvis.comm.prompts import handle_workflow_waiting
    from tests._fakes.phone_back import FakeTelegramBack, telegram_back
    from tests._fakes.phone_files import ME, poller

    app, door, _now = setup
    platform = app.state.platform
    await (await paired(door)).aclose()
    fake = FakeTelegramBack([])
    poll = poller(platform, telegram_back(fake, chat_id=ME))
    poll.thread_store.resolve("tg", str(ME), "Val")
    poll.notifier.engine = platform.engine
    approval_id, _fut = platform.approvals.request(tool, dict(args), session_id="s1", **kind)
    payload = {"approval_id": approval_id, "tool": tool, "args": dict(args), "timeout_s": 300}
    if kind.get("once_only"):
        payload["once_only"] = True
        payload["once_reason"] = kind["once_reason"]
    if kind.get("cost_note"):
        payload["cost_note"] = kind["cost_note"]
    event = {"type": "approval.requested", "payload": payload}
    regs = handle_workflow_waiting(event, store=poll.prompt_store, notifier=poll.notifier,
                                   thread_store=poll.thread_store)
    out = poll.notifier.on_event(event)
    assert regs == [] and out == {}
    assert fake.sent == []


# --------------------------------------------------------------------------- #
# C8 a socket never carries a fresh sign-in (it can outlive the phone's day)
# --------------------------------------------------------------------------- #


async def test_a_phones_socket_never_counts_as_signed_in_under_a_day(setup):
    """A socket opened a minute after signing in can stay open past the
    phone's day (D-11.2): the work behind it never reads the sign-in as
    fresh, so nothing answered over it could allow a card that always asks.
    Its name is still the phone's."""
    from iron_jarvis.phone.context import phone_name, signed_in_fresh

    _app, door, _now = setup
    c = await paired(door)
    cookie = c.cookies.get(D.COOKIE)
    await c.aclose()
    seen: list[tuple[str, bool]] = []

    async def inner(scope, receive, send):  # noqa: ANN001
        assert scope["type"] == "websocket"
        seen.append((phone_name(), signed_in_fresh()))
        await receive()
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.close", "code": 1000})

    door.app = inner
    inbox: asyncio.Queue = asyncio.Queue()
    outbox: asyncio.Queue = asyncio.Queue()
    await inbox.put({"type": "websocket.connect"})
    scope = {
        "type": "websocket", "path": "/api/events", "raw_path": b"/api/events", "query_string": b"",
        "headers": [(b"host", f"{PC}:8789".encode()), (b"origin", ORIGIN.encode()),
                    (b"cookie", f"{D.COOKIE}={cookie}".encode())],
        "server": (PC, 8789), "client": (PHONE, 51000), "scheme": "ws", "subprotocols": [],
        "asgi": {"version": "3.0"}, "root_path": "",
    }
    await asyncio.wait_for(door(scope, inbox.get, outbox.put), 10)
    assert (await asyncio.wait_for(outbox.get(), 10))["type"] == "websocket.accept"
    # the phone signed in seconds ago, and still the socket's work is not fresh
    assert D.store_for(_app.state.platform).list()[0]["cards_here"] is True
    assert seen == [("Pocket", False)]


# --------------------------------------------------------------------------- #
# C9 chat says it too ("is my phone connected?")
# --------------------------------------------------------------------------- #


async def test_chat_says_until_when_the_phone_answers_the_cards_and_that_they_wait_after(setup, tmp_path):
    from iron_jarvis.settings import records_phone as RP
    from iron_jarvis.tools.base import ToolContext

    app, door, now = setup
    platform = app.state.platform
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    tool = platform.registry.get(RP.READER)
    await (await paired(door)).aclose()
    [p] = D.store_for(platform).list()
    fresh = await tool.execute({}, ctx)
    assert fresh.ok
    until = p["cards_until"][:16].replace("T", " ")
    assert f"Cards that always ask can be answered on it until {until} (UTC)." in fresh.output
    now[0] += timedelta(days=1, minutes=1)
    stale = await tool.execute({}, ctx)
    # one sentence in chat and on Your phone (dashboard/lib/yourPhone.ts CARDS_WAIT, VOCABULARY.md)
    assert ("Cards that always ask wait for this PC: it signed in more than a day ago. To answer them on the "
            "phone again, press Add your phone and type the new code on it.") in stale.output
    assert "can be answered on it until" not in stale.output
