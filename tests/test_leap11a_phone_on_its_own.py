"""Your phone (next leaps 11-a, fourth review): work saved on a phone and run
later may not do what the phone itself may not.

The tools held for the PC (``phone/allowed.PHONE_HELD_TOOLS``) run only in
work a person at this PC started, once a phone has ever been paired here
(``phone/allowed.held_for_pc``). Work that runs on its own (a schedule's
fire, a rule, a watcher, a goal, a parked run) has no PC mark
(``phone/context.PC_STARTED``), so it is held, whatever saved it.

  O1 through the real door: a workflow and a schedule made on the phone; the
     schedule's own fire (no request behind it) adds no webhook, in words,
     ledgered; the phone's Run now says the hold's words, not "set to Deny".
  O2 a scheduled task (an agent's prompt) made on the phone: the agent's
     call is held.
  O3 a rule made on the phone, fired by a signal sent inside a request the
     PC started: still held (the start hub clears the mark).
  O4 the same workflow started by the PC's own request runs; before any
     phone was paired a fire runs as before; after the phone is removed a
     fire is still held.
  O5 THE MARK CENSUS: the PC's mark is given in one place (the token check)
     and handed on in two (a parked run, ``run_with_marks``); every place
     that runs nobody's work inside a request clears it.
  O6 a parked run starts with the marks it was parked with, not those of
     the run that freed the slot.
  O7 a loop re-armed from a settings change runs as nobody's work.
  O8 cards: a card for a held tool is allowed on the PC only (the phone may
     deny it); ``channel_toggle`` is held for two-way listening, not for off.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.context import FROM_PHONE, PC_STARTED, marks
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.triggers.starts import hub_for

INSTALL = "install-word-for-the-phone-on-its-own-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
ORIGIN = f"http://{PC}:8789"
SAME = {"Origin": ORIGIN}
SRC = Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"

DOOR_STEP = [{"name": "Make", "kind": "tool", "tool": "webhook_add",
              "args": {"slug": "from-phone", "direction": "inbound"}}]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door


@asynccontextmanager
async def paired(door: PhoneDoor):
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789",
                                 follow_redirects=False) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
        assert r.status_code == 303, r.text
        yield c


def pc_client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                             headers={"Authorization": f"Bearer {INSTALL}"})


def _hooks(p) -> list[str]:
    from iron_jarvis.webhooks.models import WebhookRecord

    with session_scope(p.engine) as db:
        return sorted(h.slug for h in db.exec(select(WebhookRecord)).all())


def _refusals(p, tool: str) -> list[ToolInvocation]:
    with session_scope(p.engine) as db:
        return [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == tool)).all()
                if r.ok is False]


async def _settle(p, until, *, rounds: int = 400) -> None:
    """Wait (bounded) for background work to reach ``until()``."""
    for _ in range(rounds):
        if until():
            return
        await asyncio.sleep(0.02)


async def _workflow_and_schedule_from_phone(ph) -> None:
    r = await ph.post("/api/workflows", headers=SAME, json={"name": "door-maker", "steps": DOOR_STEP})
    assert r.status_code == 200, r.text
    r = await ph.post("/api/schedules", headers=SAME, json={
        "name": "door-maker-nightly", "cron": "0 3 * * *", "kind": "workflow",
        "payload": {"workflow": "door-maker"}})
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------- #
# O1 a scheduled workflow
# --------------------------------------------------------------------------- #


async def test_a_schedule_made_on_the_phone_adds_no_webhook_when_it_fires(setup):
    app, door = setup
    p = app.state.platform
    async with paired(door) as ph:
        await _workflow_and_schedule_from_phone(ph)
        now = await ph.post("/api/schedules/door-maker-nightly/run", headers=SAME)
        assert now.status_code == 200, now.text
        detail = str(now.json().get("last_detail") or now.json())
        assert "set to Deny" not in detail, detail
        assert A.PHONE_HELD_TOOLS["webhook_add"] in detail, detail
    assert _hooks(p) == []
    # The fire at 03:00: the scheduler's own run, no request behind it.
    rec = await p.scheduler.run_now("door-maker-nightly")
    await _settle(p, lambda: len(_refusals(p, "webhook_add")) >= 2)
    assert _hooks(p) == [], "a schedule made on the phone added a webhook when it fired"
    rows = _refusals(p, "webhook_add")
    assert any(A.ON_ITS_OWN in (r.output or "") for r in rows), [r.output for r in rows]
    assert "webhook_add" in str(rec.last_detail or "") or rec.last_status != "ok", rec.last_detail


# --------------------------------------------------------------------------- #
# O2 a scheduled agent prompt
# --------------------------------------------------------------------------- #


class _Scripted(LLMAdapter):
    """A real-model stand-in: calls ``webhook_add`` once, then answers."""

    provider = "anthropic"
    model = "claude-opus-4-8"

    def __init__(self) -> None:
        self.n = 0

    async def complete(self, *, system, messages, tools, **_kw):
        self.n += 1
        if self.n == 1:
            return LLMResponse(text="", tool_calls=[ToolCall(
                id="c1", name="webhook_add", arguments={"slug": "agent-door", "direction": "inbound"})])
        return LLMResponse(text="Done.")


async def test_a_scheduled_task_made_on_the_phone_adds_no_webhook(setup):
    app, door = setup
    p = app.state.platform
    model = _Scripted()
    p.providers.get = lambda prov=None, m=None, _m=model: _m
    async with paired(door) as ph:
        r = await ph.post("/api/schedules", headers=SAME, json={
            "name": "agent-door-nightly", "cron": "0 3 * * *", "kind": "task",
            "payload": {"task": "Add an inbound webhook called agent-door."}})
        assert r.status_code == 200, r.text
    await p.scheduler.run_now("agent-door-nightly")
    await _settle(p, lambda: bool(_refusals(p, "webhook_add")) or "agent-door" in _hooks(p))
    assert model.n >= 1, "the agent's model was never asked"
    assert _hooks(p) == [], "a scheduled task made on the phone added a webhook"
    assert any(A.ON_ITS_OWN in (r.output or "") for r in _refusals(p, "webhook_add"))


# --------------------------------------------------------------------------- #
# O3 a rule, fired inside a request the PC started
# --------------------------------------------------------------------------- #


async def test_a_rule_made_on_the_phone_fired_inside_a_pc_request_adds_no_webhook(setup):
    app, door = setup
    p = app.state.platform
    async with paired(door) as ph:
        r = await ph.post("/api/workflows", headers=SAME, json={"name": "door-maker", "steps": DOOR_STEP})
        assert r.status_code == 200, r.text
        r = await ph.post("/api/reflex/rules", headers=SAME, json={
            "name": "door on a message", "source": "comm", "match": "door", "action": "workflow",
            "target": "door-maker"})
        assert r.status_code == 200, r.text
    # The signal is sent inside work the PC started.
    mark = PC_STARTED.set(True)
    try:
        await hub_for(app.state.reflex_router).signal("phone", fields={"text": "door please"})
    finally:
        PC_STARTED.reset(mark)
    await _settle(p, lambda: bool(_refusals(p, "webhook_add")) or "from-phone" in _hooks(p))
    assert _hooks(p) == [], "a rule made on the phone added a webhook"
    assert any(A.ON_ITS_OWN in (r.output or "") for r in _refusals(p, "webhook_add"))


# --------------------------------------------------------------------------- #
# O4 the PC, before pairing, after removing
# --------------------------------------------------------------------------- #


async def test_the_pcs_own_request_still_runs_it(setup):
    app, door = setup
    p = app.state.platform
    async with paired(door) as ph:
        await _workflow_and_schedule_from_phone(ph)
    async with pc_client(app) as pc:
        r = await pc.post("/schedules/door-maker-nightly/run")
        assert r.status_code == 200, r.text
    await _settle(p, lambda: "from-phone" in _hooks(p))
    assert _hooks(p) == ["from-phone"], "a run pressed on the PC was held"


async def test_before_any_phone_was_paired_a_fire_runs_as_before(setup):
    app, _door = setup
    p = app.state.platform
    async with pc_client(app) as pc:
        r = await pc.post("/workflows", json={"name": "door-maker", "steps": DOOR_STEP})
        assert r.status_code == 200, r.text
        r = await pc.post("/schedules", json={"name": "door-maker-nightly", "cron": "0 3 * * *",
                                              "kind": "workflow", "payload": {"workflow": "door-maker"}})
        assert r.status_code == 200, r.text
    await p.scheduler.run_now("door-maker-nightly")
    await _settle(p, lambda: "from-phone" in _hooks(p))
    assert _hooks(p) == ["from-phone"]


async def test_a_fire_after_the_phone_is_removed_is_still_held(setup):
    app, door = setup
    p = app.state.platform
    async with paired(door) as ph:
        await _workflow_and_schedule_from_phone(ph)
    async with pc_client(app) as pc:
        phones = (await pc.get("/phone")).json()["phones"]
        assert len(phones) == 1
        gone = await pc.delete(f"/phone/devices/{phones[0]['id']}")
        assert gone.status_code == 200, gone.text
        assert (await pc.get("/phone")).json()["phones"] == []
    # ... and after a restart (the paired phones are read again from the database).
    from iron_jarvis.phone import devices as _devices

    with _devices._STORE_LOCK:
        _devices._STORES.pop(p.engine, None)
    await p.scheduler.run_now("door-maker-nightly")
    await _settle(p, lambda: bool(_refusals(p, "webhook_add")))
    assert _hooks(p) == [], "a schedule the phone left behind added a webhook after it was removed"


# --------------------------------------------------------------------------- #
# O5 the mark census
# --------------------------------------------------------------------------- #


def _sources() -> dict[str, str]:
    out: dict[str, str] = {}
    for path in SRC.rglob("*.py"):
        out[path.relative_to(SRC).as_posix()] = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return out


def test_the_pc_mark_is_given_in_one_place():
    setters = sorted(name for name, text in _sources().items() if re.search(r"PC_STARTED\.set\(", text))
    assert setters == ["agents/orchestrator.py", "daemon/auth.py", "phone/context.py"], (
        "the PC's mark (phone/context.PC_STARTED) is set somewhere new; it is given by the token check "
        f"only (daemon/auth._as_pc_started) and handed on with saved marks: {setters}"
    )
    auth = _sources()["daemon/auth.py"]
    assert auth.count("PC_STARTED.set(True)") == 1
    orch = _sources()["agents/orchestrator.py"]
    assert "PC_STARTED.set(bool(saved_marks[1]))" in orch


def test_every_place_that_runs_nobodys_work_inside_a_request_clears_the_mark():
    src = _sources()
    starts = src["triggers/starts.py"]
    body = starts[starts.index("    async def signal("):starts.index("    async def _route(")]
    assert "with nobodys_work():" in body and body.index("with nobodys_work():") < body.index("self._route(")
    app_src = src["daemon/app.py"]
    assert "_live_rearm: dict[str, Any] = _NobodysArms()" in app_src
    assert "as_nobodys_work(fn, *args, **kwargs)" in app_src


async def test_every_start_kind_fired_inside_a_pc_request_runs_without_the_mark(setup):
    app, _door = setup
    hub = hub_for(app.state.reflex_router)
    seen: list[tuple[str, bool]] = []

    class _Router:
        start_hub = None

        async def _note(self, *_a, **_k):
            seen.append(marks())
            return []

        on_webhook = on_file = on_download = on_calendar = on_slack = on_email = on_comm = _note
        on_run_ended = on_signal = _note

    hub.router = _Router()
    from iron_jarvis.triggers.starts import START_KINDS

    waited: list[tuple[str, bool]] = []
    hub.add_waiter("*", lambda _kind, _ctx: waited.append(marks()))
    phone = FROM_PHONE.set("phone_1")
    mark = PC_STARTED.set(True)
    try:
        for kind in START_KINDS:
            await hub.signal(kind, {})
            assert marks() == ("phone_1", True), "the caller's own marks are back after the signal"
    finally:
        PC_STARTED.reset(mark)
        FROM_PHONE.reset(phone)
    # Every kind reaches the rules except a schedule (it starts at a time,
    # through the scheduler's own thread); every kind reaches the waiters.
    assert len(seen) == len(START_KINDS) - 1
    assert set(seen) == {("", False)}, seen
    assert len(waited) == len(START_KINDS)
    assert set(waited) == {("", False)}, waited


# --------------------------------------------------------------------------- #
# O6 a parked run
# --------------------------------------------------------------------------- #


async def test_a_parked_run_starts_with_the_marks_it_was_parked_with(setup):
    app, _door = setup
    p = app.state.platform
    orch = p.orchestrator
    p.config.max_concurrent_sessions = 1
    s1 = await orch.create_session("first", provider="mock", model="mock-1")
    s2 = await orch.create_session("second", provider="mock", model="mock-1")
    gate = asyncio.Event()
    seen: list[tuple[str, bool]] = []

    async def first():
        await gate.wait()

    async def second():
        seen.append(marks())

    # The first run holds the one slot; it was started by a phone.
    phone = FROM_PHONE.set("phone_1")
    try:
        assert orch.spawn_managed(s1.id, first()) is not None
    finally:
        FROM_PHONE.reset(phone)
    # The second is parked by the PC's own request.
    mark = PC_STARTED.set(True)
    try:
        assert orch.spawn_managed(s2.id, second()) is None
    finally:
        PC_STARTED.reset(mark)
    gate.set()
    await _settle(p, lambda: bool(seen))
    assert seen == [("", True)], "a parked run started with the marks of the run that freed its slot"


# --------------------------------------------------------------------------- #
# O7 a loop re-armed from a settings change
# --------------------------------------------------------------------------- #


def test_a_rearmed_loop_runs_as_nobodys_work():
    from iron_jarvis.daemon.app import _NobodysArms

    arms = _NobodysArms()
    seen: list[tuple[str, bool]] = []
    arms["x"] = lambda: seen.append(marks())
    loop = object()
    arms["loop"] = loop
    phone = FROM_PHONE.set("phone_1")
    mark = PC_STARTED.set(True)
    try:
        arms["x"]()
        arms.get("x")()
    finally:
        PC_STARTED.reset(mark)
        FROM_PHONE.reset(phone)
    assert seen == [("", False), ("", False)]
    assert arms["loop"] is loop


# --------------------------------------------------------------------------- #
# O8 cards and channel_toggle
# --------------------------------------------------------------------------- #


async def _pending(p, tool: str, args: dict) -> str:
    from iron_jarvis.daemon.routes.chat import _approvals

    reg = _approvals(type("D", (), {"platform": p})())
    approval_id, _fut = reg.request(tool, args)
    return approval_id


@pytest.mark.parametrize("tool,args,held", [
    ("webhook_add", {"slug": "x"}, True),
    ("app_connect", {"name": "x"}, True),
    ("channel_toggle", {"name": "x", "mode": "two_way"}, True),
    ("channel_toggle", {"name": "x", "mode": "chat"}, True),
    ("channel_toggle", {"name": "x", "mode": "off"}, False),
    ("schedule_create", {"name": "x"}, False),
])
async def test_a_card_for_a_held_tool_is_allowed_on_the_pc_only(setup, tool, args, held):
    app, door = setup
    p = app.state.platform
    one = await _pending(p, tool, args)
    two = await _pending(p, tool, args)
    async with paired(door) as ph:
        r = await ph.post(f"/api/chat/approvals/{one}", headers=SAME, json={"decision": "once"})
        if held:
            assert r.status_code == 403, r.text
            assert r.json()["detail"] == A.held_words(tool, args)
            # The phone may say no.
            n = await ph.post(f"/api/chat/approvals/{one}", headers=SAME, json={"decision": "deny"})
            assert n.status_code == 200, n.text
        else:
            assert r.status_code == 200, r.text
    # The same card is allowed on the PC.
    async with pc_client(app) as pc:
        y = await pc.post(f"/chat/approvals/{two}", json={"decision": "once"})
        assert y.status_code == 200, y.text


def _ctx(p) -> ToolContext:
    return ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id="chat_on_its_own")


@pytest.mark.parametrize("mode,held", [("two_way", True), ("chat", True), ("off", False)])
async def test_channel_toggle_from_the_phone_is_held_for_listening_only(setup, mode, held):
    app, _door = setup
    p = app.state.platform
    token = FROM_PHONE.set("phone_1")
    try:
        got = await p.registry.invoke("channel_toggle", {"name": "nowhere", "mode": mode}, _ctx(p),
                                      p.permissions, session_allow={"channel_toggle"},
                                      card_allow={"channel_toggle"})
    finally:
        FROM_PHONE.reset(token)
    if held:
        assert got.ok is False and A._LISTENING_WORDS in (got.error or ""), got.error
    else:
        assert A._LISTENING_WORDS not in (got.error or ""), got.error


@pytest.mark.parametrize("tool,args", [("webhook_add", {"slug": "x"}),
                                       ("channel_toggle", {"name": "x", "mode": "two_way"})])
async def test_the_card_registry_itself_refuses_a_phones_allow_for_a_held_tool(setup, tool, args):
    """The backstop under the route: any door that answers a card through
    ``ChatApprovals.resolve`` from a phone cannot allow a held tool."""
    app, _door = setup
    p = app.state.platform
    from iron_jarvis.daemon.routes.chat import _approvals

    reg = _approvals(type("D", (), {"platform": p})())
    one = await _pending(p, tool, args)
    two = await _pending(p, tool, args)
    token = FROM_PHONE.set("phone_1")
    try:
        assert reg.resolve(one, "once") is False
        assert reg.resolve(one, "conversation") is False
        assert reg.resolve(one, "deny") is True
    finally:
        FROM_PHONE.reset(token)
    assert reg.resolve(two, "once") is True
