"""Leap 05-a (R1.3): the start hub, a folder and a download start a rule, and
a rule that starts too often pauses itself and says so once a day.

* every old caller (the webhook handlers, an inbound message, a Slack event,
  a calendar event) reaches the router THROUGH the hub, with the same call
  it made before (same method, same arguments), and the hub's waiters see it;
* a file rule fires once per SETTLED file: not for a half-written one (it
  grew between two scans), not twice after a restart; the 21st file of one
  scan waits for the next;
* a finished, verified download starts a download rule of that site, in the
  careful mode (D-05.2); an unverified one or another site's starts nothing;
* the 13th start in an hour pauses the rule (D-05.3), the pause is said once
  a day per rule, a paused file rule's files wait, Resume starts it again.

Through the real app (``create_app``), its store, router and watcher service;
a run's launch is closed (the session row is what is asserted, never a model).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.triggers import starts

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(300)]

ROOT = Path(__file__).resolve().parents[1]
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def desk(tmp_path):
    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    router = c.app.state.reflex_router
    # The run's launch is closed: the session row is the start under test.
    router._launch = lambda coro, _sid: coro.close()
    yield c, p, router
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _sessions(p) -> list[Session]:
    with session_scope(p.engine) as db:
        from sqlmodel import select

        return list(db.exec(select(Session).order_by(Session.created_at)))


# --------------------------------------------------------------------------- #
# 1. Every old caller reaches the router through the hub, the same way.
# --------------------------------------------------------------------------- #

#: The files that started rules before the hub existed, and the direct router
#: calls they made. None of them may call the router's entry points itself.
CALLERS = (
    "src/iron_jarvis/comm/inbound.py",
    "src/iron_jarvis/comm/slack_socket.py",
    "src/iron_jarvis/triggers/calendar.py",
    "src/iron_jarvis/daemon/app.py",
    "src/iron_jarvis/daemon/routes/comm.py",
    "src/iron_jarvis/webhooks/tools.py",
    # Review: the handler an Undo of a removed webhook puts back.
    "src/iron_jarvis/settings/records.py",
)
_DIRECT = re.compile(r"\.on_(?:webhook|signal|slack|calendar|email|comm|file|download)\(")


def test_no_old_caller_calls_the_router_past_the_hub():
    for rel in CALLERS:
        text = (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "hub_for(" in text, f"{rel} does not go through the start hub"
        hits = [m.group(0) for m in _DIRECT.finditer(text)]
        assert not hits, f"{rel} calls the router directly: {hits}"


def test_nothing_in_the_app_calls_the_router_past_the_hub():
    """Review: the list above missed the handler an Undo puts back; so the
    whole app is read. Only the router's own wrappers and the hub may call
    the router's entry points (a bench task's sample repository is not the
    app)."""
    own = {"src/iron_jarvis/reflex/router.py", "src/iron_jarvis/triggers/starts.py"}
    hits = []
    for path in sorted((ROOT / "src" / "iron_jarvis").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in own or "/harness_bench/tasks/" in rel:
            continue
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        hits += [f"{rel}: {m.group(0)}" for m in _DIRECT.finditer(text)]
    assert hits == []


def test_a_webhook_an_undo_puts_back_starts_its_rule_through_the_hub(desk):
    """MUTATION (red): call ``router.on_webhook`` in
    ``records._inbound_handler`` again -> the hub's waiters never see it."""
    from iron_jarvis.settings import records as R

    c, p, router = desk
    p.reflex.add(name="back", source="webhook", match="back", action="session", task_template="Handle: {body}")
    seen = _watched(router)
    handler = R._inbound_handler(p, "back")
    ack = asyncio.run(handler({"x": 1}))
    assert ack["fired"] == 1, ack
    assert [k for k, _ in seen] == ["webhook"]


class _Recorder:
    """A router double: records each entry point's call exactly."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def on_webhook(self, slug, body):
        self.calls.append(("on_webhook", slug, body))
        return []

    async def on_signal(self, source, context):
        self.calls.append(("on_signal", source, dict(context)))
        return [{"ok": True, "kind": "session", "rule": "r1", "rule_id": "r1"}]

    async def on_slack(self, *, text, channel="", sender=""):
        self.calls.append(("on_slack", text, channel, sender))
        return []

    async def on_calendar(self, *, title, start="", description=""):
        self.calls.append(("on_calendar", title, start, description))
        return [{"ok": True}]


def _watched(router) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    starts.hub_for(router).add_waiter("*", lambda kind, ctx: seen.append((kind, ctx)))
    return seen


def test_a_calendar_event_reaches_the_router_through_the_hub_unchanged():
    from iron_jarvis.triggers import models as _models  # registers the table
    from iron_jarvis.triggers.calendar import CalendarPoller

    assert _models.CalendarFiredRecord
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    soon = datetime.now(timezone.utc) + timedelta(minutes=5)
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e-1\r\nSUMMARY:Standup\r\n"
        f"DTSTART:{soon.strftime('%Y%m%dT%H%M%SZ')}\r\nDESCRIPTION:Daily\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    platform = SimpleNamespace(
        config=SimpleNamespace(calendar_trigger_enabled=True, calendar_lead_minutes=15),
        secrets=SimpleNamespace(get=lambda name: "https://cal.example.invalid/f.ics"),
    )
    rec = _Recorder()
    seen = _watched(rec)
    poller = CalendarPoller(platform, rec, engine, http_get=lambda _u: ics)
    asyncio.run(poller.poll_once())
    assert len(rec.calls) == 1
    name, title, start, description = rec.calls[0]
    assert (name, title, description) == ("on_calendar", "Standup", "Daily") and start
    assert [k for k, _ in seen] == ["calendar"] and seen[0][1]["title"] == "Standup"


def test_an_inbound_message_reaches_the_router_through_the_hub_unchanged(tmp_path):
    from iron_jarvis.comm.base import InboundMessage
    from iron_jarvis.comm.inbound import InboundPoller

    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    rec = _Recorder()
    seen = _watched(rec)
    poller = InboundPoller(p.notifier, c.app.state.orchestrator, p.engine, reflex_router=rec)

    class _Ch:
        reflex_source = "email"
        sent: list = []

        def is_authorized(self, _s):
            return True

        def send(self, message, **kw):
            self.sent.append(message)
            return {"ok": True}

    msg = InboundMessage(sender_id="boss@example.invalid", text="invoice attached", update_id=1,
                         reply_to="boss@example.invalid")
    asyncio.run(poller._handle("mail", _Ch(), msg))
    assert rec.calls == [("on_signal", "email", {
        "text": "invoice attached", "body": "invoice attached",
        "sender": "boss@example.invalid", "from": "boss@example.invalid", "slug": "",
    })]
    assert seen and seen[0][0] == "email"


def test_slack_and_webhook_reach_the_router_through_the_hub_unchanged():
    rec = _Recorder()
    seen = _watched(rec)
    hub = starts.hub_for(rec)
    asyncio.run(hub.signal("slack", fields={"text": "deploy", "channel": "C1", "sender": "U1"}))
    asyncio.run(hub.signal("webhook", fields={"slug": "gh", "body": {"ref": "main"}}))
    asyncio.run(hub.signal("comm", {"text": "hi", "body": "hi", "slug": ""}))
    assert rec.calls == [
        ("on_slack", "deploy", "C1", "U1"),
        ("on_webhook", "gh", {"ref": "main"}),
        ("on_signal", "comm", {"text": "hi", "body": "hi", "slug": ""}),
    ]
    assert [k for k, _ in seen] == ["slack", "webhook", "phone"]
    assert starts.hub_for(rec) is hub, "a router keeps one hub"


def test_the_apps_webhook_handler_starts_its_rule_through_the_hub(desk):
    c, p, router = desk
    p.reflex.add(name="note", source="webhook", match="note", action="session", task_template="Handle: {body}")
    seen = _watched(router)
    out = c.post("/webhooks", json={"slug": "note", "direction": "inbound"})
    assert out.status_code in (200, 201), out.text
    handler = p.inbound_webhooks._handlers["note"]  # noqa: SLF001 — the route's own handler
    ack = asyncio.run(handler({"x": 1}))
    assert ack["fired"] == 1, ack
    assert [k for k, _ in seen] == ["webhook"]


# --------------------------------------------------------------------------- #
# 2. A file rule: once per settled file, never half-written, never twice.
# --------------------------------------------------------------------------- #


def _file_rule(p, folder: Path, **kw):
    rule = p.reflex.add(
        name=kw.pop("name", "Sort intake"), source="file", match="", action="session",
        task_template=kw.pop("task", "Sort {file} by sender"),
        start={"path": str(folder)}, workspace_root=str(folder), **kw,
    )
    starts.ensure_file_watcher(p, rule)
    return rule


def _scan(p, router) -> None:
    """One watcher scan, on its own thread, with the daemon's real callback
    (the hub on this loop)."""

    async def go():
        loop = asyncio.get_running_loop()
        p.sentinels.rule_fire = starts.file_rule_fire(lambda: starts.hub_for(router), lambda: loop)
        await asyncio.to_thread(p.sentinels.poll_once, None, rules_only=True)

    asyncio.run(go())


def _started_on(p) -> list[str]:
    """The file names each rule run started on (its task names the file)."""
    out = []
    for s in _sessions(p):
        if str(s.origin or "").startswith("reflex:"):
            out.append(s.task)
    return out


def test_a_file_rule_fires_once_per_settled_file_never_half_written_never_twice(desk, tmp_path):
    c, p, router = desk
    folder = tmp_path / "Intake"
    folder.mkdir()
    (folder / "old.pdf").write_bytes(b"already here")
    rule = _file_rule(p, folder)
    _scan(p, router)  # the baseline: what is already there is left alone
    assert _started_on(p) == []
    (folder / "a.pdf").write_bytes(b"a" * 10)
    (folder / "big.pdf").write_bytes(b"b" * 10)  # still being written
    _scan(p, router)  # both new, neither settled yet
    assert _started_on(p) == []
    with open(folder / "big.pdf", "ab") as fh:  # it grew: not settled
        fh.write(b"b" * 4096)
    _scan(p, router)
    tasks = _started_on(p)
    assert len(tasks) == 1 and "a.pdf" in tasks[0] and "big.pdf" not in tasks[0], tasks
    _scan(p, router)  # big.pdf is the same on two scans now
    tasks = _started_on(p)
    assert len(tasks) == 2 and "big.pdf" in tasks[1], tasks
    # The rule's run: its folder, its rule's id (the scope of "Always for
    # this rule"), stamped by the rule.
    run = [s for s in _sessions(p) if str(s.origin or "").startswith("reflex:")][0]
    assert run.origin == "reflex:Sort intake"
    assert session_options(run)["rule_id"] == rule.id
    assert Path(run.workspace_path).resolve() == folder.resolve()
    # A restart (a fresh watcher service on the same database) starts nothing again.
    from iron_jarvis.sentinels.service import SentinelService

    p.sentinels = SentinelService(p.engine)
    _scan(p, router)
    assert len(_started_on(p)) == 2
    assert p.reflex.get(rule.id).fire_count == 2


def test_a_file_still_growing_with_the_same_time_does_not_count_until_its_size_holds(desk, tmp_path):
    """A synced or copied file can keep its time while it grows: the size
    must hold on two scans too."""
    c, p, router = desk
    folder = tmp_path / "Synced"
    folder.mkdir()
    _file_rule(p, folder)
    path = str(folder / "big.pdf")
    sizes = iter([None, 10.0, 4096.0, 8192.0, 8192.0])
    handed: list[str] = []

    def scanner(_path, _glob=None):
        size = next(sizes)
        return {} if size is None else {path: [1_700_000_000.0, size]}

    def fire(watcher, items):
        handed.extend(Path(i["path"]).name for i in items)
        return [True] * len(items)

    p.sentinels.rule_fire = fire
    for _ in range(4):
        p.sentinels.poll_once(None, rules_only=True, scanner=scanner)
    assert handed == [], "the same time, a new size each scan: not settled"
    p.sentinels.poll_once(None, rules_only=True, scanner=scanner)
    assert handed == ["big.pdf"]


def test_the_21st_file_of_one_scan_waits_for_the_next(desk, tmp_path):
    c, p, router = desk
    folder = tmp_path / "Busy"
    folder.mkdir()
    rule = _file_rule(p, folder, max_fires_per_hour=60)
    handed: list[list[str]] = []

    def fire(watcher, items):
        assert watcher.rule_id == rule.id
        handed.append([Path(i["path"]).name for i in items])
        return [True] * len(items)

    p.sentinels.rule_fire = fire
    p.sentinels.poll_once(None, rules_only=True)  # baseline
    for n in range(21):
        (folder / f"f{n:02}.txt").write_text(str(n))
    p.sentinels.poll_once(None, rules_only=True)  # new, settling
    p.sentinels.poll_once(None, rules_only=True)  # settled: 20 of 21
    assert [len(h) for h in handed] == [20]
    p.sentinels.poll_once(None, rules_only=True)
    assert [len(h) for h in handed] == [20, 1]
    assert set(handed[0]) | set(handed[1]) == {f"f{n:02}.txt" for n in range(21)}
    p.sentinels.poll_once(None, rules_only=True)
    assert [len(h) for h in handed] == [20, 1], "nothing twice"


def test_a_file_that_is_never_decided_waits_and_is_not_marked_seen(desk, tmp_path):
    c, p, router = desk
    folder = tmp_path / "Wait"
    folder.mkdir()
    _file_rule(p, folder)
    answers = iter([[False], [True]])
    handed: list[str] = []

    def fire(watcher, items):
        handed.extend(Path(i["path"]).name for i in items)
        return next(answers)

    p.sentinels.rule_fire = fire
    p.sentinels.poll_once(None, rules_only=True)
    (folder / "x.txt").write_text("x")
    p.sentinels.poll_once(None, rules_only=True)
    p.sentinels.poll_once(None, rules_only=True)  # not decided (paused): waits
    p.sentinels.poll_once(None, rules_only=True)  # decided now
    p.sentinels.poll_once(None, rules_only=True)
    assert handed == ["x.txt", "x.txt"]


class _SlowHub:
    """A hub whose start does not end until the test lets it go (a stalled
    loop, a locked database, a busy thread pool)."""

    def __init__(self, store) -> None:
        self.router = SimpleNamespace(store=store)
        self.calls: list[str] = []
        self.started = threading.Semaphore(0)
        self.gates: list[asyncio.Event] = []
        self.held = False

    async def signal(self, kind, ctx):
        gate = asyncio.Event()
        self.gates.append(gate)
        self.calls.append(ctx["file"])
        self.started.release()
        await gate.wait()
        return [{"ok": not self.held, "held": self.held}]


def test_a_start_that_outlasts_the_watchers_wait_starts_its_file_once(desk, tmp_path, monkeypatch):
    """Review (05-a): the watcher waits a bounded time for each start. A
    start that takes longer is still under way on the daemon's loop, so the
    next scan (which hands the same file again: it is not seen yet) must not
    start it a second time; once the start ends, its answer counts. A start
    that ended held (the rule paused) leaves its file waiting, so it starts
    once the rule may start again.

    MUTATION (each red): drop the under-way check in ``file_rule_fire`` ->
    a.txt starts twice; take a start that outlasts the wait as decided ->
    b.txt, whose start ended held, never starts again."""
    c, p, router = desk
    folder = tmp_path / "Slow"
    folder.mkdir()
    _file_rule(p, folder)
    monkeypatch.setattr(starts, "FILE_FIRE_TIMEOUT_S", 0.05)
    hub = _SlowHub(p.reflex)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    fire = starts.file_rule_fire(lambda: hub, lambda: loop)
    p.sentinels.rule_fire = fire

    def scan() -> None:
        p.sentinels.poll_once(None, rules_only=True)

    def started() -> None:
        assert hub.started.acquire(timeout=30), "the start never reached the loop"

    def let_go(n: int, *, held: bool = False) -> None:
        hub.held = held
        loop.call_soon_threadsafe(hub.gates[n].set)
        concurrent.futures.wait([v[0] for v in fire.under_way.values()], timeout=30)

    try:
        (folder / "a.txt").write_text("a")
        scan()  # new, settling
        scan()  # settled: its start outlasts the wait
        started()
        assert hub.calls == ["a.txt"]
        scan()  # handed again (not seen yet), but its start is under way
        assert hub.calls == ["a.txt"], "started twice for one file"
        let_go(0)
        scan()  # its start ended: decided, seen
        scan()
        assert hub.calls == ["a.txt"]
        # A start that ends held: the file waits, and goes on a later scan.
        (folder / "b.txt").write_text("b")
        scan()
        scan()
        started()
        let_go(1, held=True)
        scan()  # held: started again
        started()
        assert hub.calls == ["a.txt", "b.txt", "b.txt"]
        let_go(2)
        scan()
        scan()
        assert hub.calls == ["a.txt", "b.txt", "b.txt"]
    finally:
        for gate in list(hub.gates):
            loop.call_soon_threadsafe(gate.set)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=30)
        loop.close()


@pytest.fixture()
def slow_loop():
    """A daemon-like loop on its own thread, and a hub whose starts wait at
    a gate until the test lets them go."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    hubs: list[_SlowHub] = []

    def make(store) -> _SlowHub:
        hub = _SlowHub(store)
        hubs.append(hub)
        return hub

    yield loop, make
    for hub in hubs:
        for gate in list(hub.gates):
            loop.call_soon_threadsafe(gate.set)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=30)
    loop.close()


def test_two_sweeps_at_once_start_one_file_once(desk, tmp_path, slow_loop):
    """Review (05-a): two sweeps of the watchers at the same time (the loop
    re-armed while its old sweep still waits on a start) must not both read
    a settled file as new and start its rule twice. The second sweep leaves
    a watcher that is being scanned and started to the first.

    MUTATION (red): drop the one-sweep-at-a-time guard in
    ``SentinelService._poll_rule`` -> a.txt starts twice."""
    c, p, router = desk
    loop, make_hub = slow_loop
    folder = tmp_path / "Twice"
    folder.mkdir()
    _file_rule(p, folder)
    hub = make_hub(p.reflex)
    p.sentinels.rule_fire = starts.file_rule_fire(lambda: hub, lambda: loop)

    def scan() -> None:
        p.sentinels.poll_once(None, rules_only=True)

    (folder / "a.txt").write_text("a")
    scan()  # new, settling
    first = threading.Thread(target=scan, daemon=True)
    first.start()  # settled: its start waits at the gate
    assert hub.started.acquire(timeout=30), "the start never reached the loop"
    second = threading.Thread(target=scan, daemon=True)
    second.start()  # the other sweep, while the first one is starting a.txt
    second.join(timeout=30)
    assert not second.is_alive(), "the second sweep waited on a start of its own"
    assert hub.calls == ["a.txt"], "started twice for one file"
    loop.call_soon_threadsafe(hub.gates[0].set)
    first.join(timeout=30)
    assert not first.is_alive()
    scan()
    scan()
    assert hub.calls == ["a.txt"]


def test_a_late_start_that_ends_marks_its_file_seen_so_a_restart_starts_nothing(desk, tmp_path, slow_loop, monkeypatch):
    """Review (05-a): a start that outlasts the watcher's wait and then ends
    marks its file seen when it ends, not on the next scan; so a restart in
    between (the in-memory list of starts under way is gone) does not start
    the file again. A new file of the same name later starts the rule.

    MUTATION (each red): drop ``_seen_when_it_ends`` -> the file is never
    marked when its start ends (and starts again after the restart); answer
    an ended start for any file of that name (drop the time-and-size check)
    -> the new a.txt never starts."""
    c, p, router = desk
    loop, make_hub = slow_loop
    folder = tmp_path / "Late"
    folder.mkdir()
    rule = _file_rule(p, folder)
    monkeypatch.setattr(starts, "FILE_FIRE_TIMEOUT_S", 0.05)
    # The daemon's own callback marks a late start's files through the watcher service.
    assert p.sentinels.rule_fire.mark_seen == p.sentinels.mark_rule_seen
    hub = make_hub(p.reflex)
    marked = threading.Event()

    def mark_seen(name, items):
        p.sentinels.mark_rule_seen(name, items)
        marked.set()

    fire = starts.file_rule_fire(lambda: hub, lambda: loop, mark_seen=mark_seen)
    p.sentinels.rule_fire = fire
    (folder / "a.txt").write_text("a")
    p.sentinels.poll_once(None, rules_only=True)  # new, settling
    p.sentinels.poll_once(None, rules_only=True)  # settled: its start outlasts the wait
    assert hub.started.acquire(timeout=30)
    assert hub.calls == ["a.txt"]
    loop.call_soon_threadsafe(hub.gates[0].set)
    assert marked.wait(30), "the start ended, but its file was not marked seen"
    # A restart before the next scan: a fresh watcher service and callback.
    from iron_jarvis.sentinels.service import SentinelService

    svc = SentinelService(p.engine)
    svc.rule_fire = starts.file_rule_fire(lambda: hub, lambda: loop, mark_seen=svc.mark_rule_seen)
    svc.poll_once(None, rules_only=True)
    svc.poll_once(None, rules_only=True)
    assert hub.calls == ["a.txt"], "started again after a restart"
    # The same name, a new file: it starts the rule (through the first callback,
    # which still holds the ended start for the old a.txt).
    (folder / "a.txt").unlink()
    p.sentinels.poll_once(None, rules_only=True)  # gone: forgotten
    (folder / "a.txt").write_text("a new and longer file")
    p.sentinels.poll_once(None, rules_only=True)  # new, settling
    marked.clear()
    p.sentinels.poll_once(None, rules_only=True)  # settled: started
    assert hub.started.acquire(timeout=30), "a new file of the same name never started"
    assert hub.calls == ["a.txt", "a.txt"]
    loop.call_soon_threadsafe(hub.gates[1].set)
    assert marked.wait(30)
    assert p.reflex.get(rule.id) is not None


def test_check_now_checks_only_the_watchers_that_suggest(desk, tmp_path):
    """Review (05-a): the Watchers page's "Check now" answers with what it
    suggested; a rule's own watcher is the loop's to check (it starts the
    rule there), so the button never starts a rule behind a sentence that
    says nothing happened.

    MUTATION (red): sweep every watcher in ``POST /sentinels/poll`` -> the
    rule's file is handed on from the button."""
    c, p, router = desk
    folder = tmp_path / "Button"
    folder.mkdir()
    _file_rule(p, folder)
    handed: list[str] = []

    def fire(watcher, items):
        handed.extend(Path(i["path"]).name for i in items)
        return [True] * len(items)

    p.sentinels.rule_fire = fire
    p.config.sentinels_enabled = True
    (folder / "a.txt").write_text("a")
    for _ in range(3):
        out = c.post("/sentinels/poll")
        assert out.status_code == 200, out.text
        assert out.json()["ran"] is True
    assert handed == []
    p.sentinels.poll_once(None, rules_only=True)  # the loop: new, settling
    p.sentinels.poll_once(None, rules_only=True)  # settled: handed on
    assert handed == ["a.txt"]


# --------------------------------------------------------------------------- #
# 3. A finished download starts a download rule, carefully.
# --------------------------------------------------------------------------- #


def _download(p, router, payload: dict, *, times: int = 1) -> None:
    from iron_jarvis.core.events import Event

    async def go():
        loop = asyncio.get_running_loop()
        handler = starts.download_handler(lambda: starts.hub_for(router), lambda: loop)
        for _ in range(times):
            await asyncio.to_thread(handler, Event(type="browser.download_completed", payload=payload))
        for _ in range(50):
            await asyncio.sleep(0)  # let the sent start run on this loop
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if pending:
            await asyncio.gather(*pending)

    asyncio.run(go())


def test_a_verified_download_from_its_site_starts_the_rule_carefully(desk, tmp_path):
    c, p, router = desk
    got = tmp_path / "Downloads" / "W-9 form.pdf"
    got.parent.mkdir()
    got.write_bytes(b"%PDF")
    p.reflex.add(name="File tax forms", source="download", match="", action="session",
                 task_template="File {file}", start={"match_site": "irs.gov"})
    # The same download reported twice starts it once.
    _download(p, router, {"download_id": 7, "filename": str(got), "local_path": str(got),
                          "source_url": "https://www.irs.gov/pub/fw9.pdf?token=x"}, times=2)
    runs = [s for s in _sessions(p) if str(s.origin or "") == "reflex:File tax forms"]
    assert len(runs) == 1
    assert runs[0].trust == "low", "D-05.2: work a download starts begins in the careful mode"
    assert "W-9 form.pdf" in runs[0].task and "token" not in runs[0].task
    # Another site, or a download with no verified path, starts nothing.
    _download(p, router, {"filename": str(got), "local_path": str(got), "source_url": "https://example.com/a.pdf"})
    _download(p, router, {"filename": "W-9 form.pdf", "source_url": "https://www.irs.gov/x.pdf"})
    assert len([s for s in _sessions(p) if str(s.origin or "") == "reflex:File tax forms"]) == 1


# --------------------------------------------------------------------------- #
# 4. The hourly limit: the 13th start pauses the rule, said once a day.
# --------------------------------------------------------------------------- #


def _bus_events(p, kind: str) -> list[dict]:
    return [e.payload for e in p.event_bus.history if e.type == kind]


def test_the_thirteenth_start_in_an_hour_pauses_the_rule_and_says_so_once_a_day(desk):
    c, p, router = desk
    clock = {"now": NOON}
    router.clock = lambda: clock["now"]
    rule = p.reflex.add(name="ping", source="webhook", match="ping", action="session", task_template="Note it")
    hub = starts.hub_for(router)

    def fire():
        return asyncio.run(hub.signal("webhook", fields={"slug": "ping", "body": "x"}))[0]

    for n in range(12):
        clock["now"] = NOON + timedelta(minutes=n)
        assert fire()["ok"] is True, n
    clock["now"] = NOON + timedelta(minutes=20)
    held = fire()
    assert held["ok"] is False and held["held"] is True and held["paused"] is True
    assert held["error"] == "Paused: it started 12 times in an hour."
    row = p.reflex.get(rule.id)
    assert row.paused_at is not None and row.fire_count == 12 and not row.last_error
    assert len(_bus_events(p, "reflex.paused")) == 1
    paused = _bus_events(p, "reflex.paused")[0]
    assert paused["rule_id"] == rule.id and paused["reason"] == held["error"]
    # Still paused: held, and not said again.
    clock["now"] = NOON + timedelta(hours=3)
    assert fire()["held"] is True
    assert len(_bus_events(p, "reflex.paused")) == 1
    # Resume: it starts again; a second pause the SAME day is not said again.
    assert c.post(f"/reflex/rules/{rule.id}/resume").status_code == 200
    for n in range(12):
        clock["now"] = NOON + timedelta(hours=3, minutes=n)
        assert fire()["ok"] is True
    assert fire()["held"] is True
    assert len(_bus_events(p, "reflex.paused")) == 1, "at most once a day per rule"
    # The next day it is said again.
    assert c.post(f"/reflex/rules/{rule.id}/resume").status_code == 200
    for n in range(12):
        clock["now"] = NOON + timedelta(days=1, minutes=n)
        assert fire()["ok"] is True
    assert fire()["held"] is True
    assert len(_bus_events(p, "reflex.paused")) == 2
    # Keep it paused: the rule is off, and says nothing more.
    out = c.post(f"/reflex/rules/{rule.id}/keep-paused")
    assert out.status_code == 200 and out.json()["enabled"] is False and out.json()["paused_at"] is None


def test_an_hour_later_it_may_start_again_and_a_press_is_never_held(desk):
    c, p, router = desk
    clock = {"now": NOON}
    router.clock = lambda: clock["now"]
    rule = p.reflex.add(name="tick", source="webhook", match="tick", action="session",
                        task_template="Note it", max_fires_per_hour=2)
    hub = starts.hub_for(router)
    for n in range(2):
        clock["now"] = NOON + timedelta(minutes=n)
        assert asyncio.run(hub.signal("webhook", fields={"slug": "tick", "body": ""}))[0]["ok"]
    clock["now"] = NOON + timedelta(minutes=61, seconds=1)
    assert asyncio.run(hub.signal("webhook", fields={"slug": "tick", "body": ""}))[0]["ok"], "the hour moved on"
    # A person's Run now is neither held nor counted.
    for _ in range(3):
        assert c.post(f"/reflex/rules/{rule.id}/test").json()["ok"] is True
    assert p.reflex.get(rule.id).paused_at is None


def test_a_paused_file_rules_files_wait_and_go_after_resume(desk, tmp_path):
    c, p, router = desk
    folder = tmp_path / "Paused"
    folder.mkdir()
    rule = _file_rule(p, folder, max_fires_per_hour=1)
    _scan(p, router)
    (folder / "one.txt").write_text("1")
    (folder / "two.txt").write_text("2")
    _scan(p, router)
    _scan(p, router)  # one starts, the second finds it at its limit: paused
    assert len(_started_on(p)) == 1
    assert p.reflex.get(rule.id).paused_at is not None
    _scan(p, router)  # still paused: the file waits
    assert len(_started_on(p)) == 1
    assert c.post(f"/reflex/rules/{rule.id}/resume").status_code == 200
    _scan(p, router)
    assert len(_started_on(p)) == 2, "the waiting file went once the rule was resumed"


# --------------------------------------------------------------------------- #
# Review (05-a): signals that arrive TOGETHER are held to the hourly limit too.
# --------------------------------------------------------------------------- #


def test_thirty_signals_at_once_start_twelve_and_the_rest_are_held(desk):
    """A burst of webhooks (or several downloads) reaches the router at the
    same time: the gate counts each start as it lets it through, in one
    locked step, so exactly 12 start and the rest are held.

    MUTATION (each red): count the start only after the run was made
    (``reserve`` ignored in ``ReflexStore.start_gate``) -> 30 start; drop
    ``_GATE_LOCK`` from ``start_gate`` -> more than 12 can start."""
    c, p, router = desk
    rule = p.reflex.add(name="burst", source="webhook", match="burst", action="session", task_template="Note it")
    hub = starts.hub_for(router)
    real_create = router.orch.create_session

    async def slow_create(*a, **kw):
        # The run takes a moment to be made, as it does in the app: every
        # signal of the burst has passed the gate before any run exists.
        await asyncio.sleep(0.05)
        return await real_create(*a, **kw)

    router.orch.create_session = slow_create

    async def burst():
        return await asyncio.gather(*(hub.signal("webhook", fields={"slug": "burst", "body": n}) for n in range(30)))

    try:
        out = [r[0] for r in asyncio.run(burst())]
    finally:
        router.orch.create_session = real_create
    started = [r for r in out if r.get("ok")]
    held = [r for r in out if r.get("held")]
    assert (len(started), len(held)) == (12, 18), (len(started), len(held))
    row = p.reflex.get(rule.id)
    assert row.paused_at is not None and row.fire_count == 12
    assert len(_bus_events(p, "reflex.paused")) == 1


def test_starts_counted_out_of_their_stamps_order_all_count_toward_the_hour(desk):
    """Each signal takes its time BEFORE it waits for the gate's lock, so two
    signals of one burst can pass the gate in the other order than their
    stamps. A start already counted must still be there for the one behind
    it: the Linux release run 45687581501 (v1.576.0) saw 13 starts through a
    limit of 12 in the burst test above, on its first attempt.

    MUTATION (red): put ``timedelta(0) <=`` back in ``reflex/store._recent``
    -> a start stamped after ``now`` is forgotten and all three pass."""
    c, p, router = desk
    rule = p.reflex.add(name="order", source="webhook", match="order", action="session",
                        task_template="Note it", max_fires_per_hour=2)
    later, between, first = (NOON + timedelta(milliseconds=ms) for ms in (2, 1, 0))
    # They reach the gate newest stamp first.
    assert p.reflex.start_gate(rule.id, now=later, reserve=True)["ok"] is True
    assert p.reflex.start_gate(rule.id, now=between, reserve=True)["ok"] is True
    third = p.reflex.start_gate(rule.id, now=first, reserve=True)
    assert third["ok"] is False and third["tripped"] is True, third
    row = p.reflex.get(rule.id)
    assert len(json.loads(row.recent_starts_json)) == 2 and row.paused_at is not None


def test_a_start_that_fails_is_not_counted_toward_the_hour(desk):
    """The gate counts a start as it passes; one that then fails gives its
    count back (a failed start is not a start).

    MUTATION (red): drop the ``release_start`` call in ``execute`` -> the
    failed starts use up the hour and the next good one is held."""
    c, p, router = desk
    rule = p.reflex.add(name="flaky", source="webhook", match="flaky", action="session",
                        task_template="Note it", max_fires_per_hour=2)
    hub = starts.hub_for(router)
    real_create = router.orch.create_session

    async def broken(*a, **kw):
        raise RuntimeError("the run could not be made")

    router.orch.create_session = broken
    try:
        for _ in range(3):
            assert asyncio.run(hub.signal("webhook", fields={"slug": "flaky", "body": ""}))[0]["ok"] is False
    finally:
        router.orch.create_session = real_create
    assert json.loads(p.reflex.get(rule.id).recent_starts_json or "[]") == []
    for _ in range(2):
        assert asyncio.run(hub.signal("webhook", fields={"slug": "flaky", "body": ""}))[0]["ok"] is True
    assert p.reflex.get(rule.id).paused_at is None


# --------------------------------------------------------------------------- #
# Review (05-a): a file rule never starts itself on what its own work wrote.
# --------------------------------------------------------------------------- #


def test_a_file_the_rules_own_run_wrote_in_its_folder_starts_nothing(desk, tmp_path):
    """"When a file lands in Intake, write a summary of it": the run works in
    the folder it watches and saves "X summary.md" there. That file must not
    start the rule again (a chain the hourly limit would never stop: one hop
    every two scans). A file the user drops meanwhile still starts it, and a
    file the user drops with another's name but other bytes is the user's.

    MUTATION (each red): skip ``own_output`` in ``file_rule_fire`` -> the
    summary starts a second run; drop the hash check in ``own_output`` -> the
    user's file under the run's name is taken for the run's."""
    from iron_jarvis.tools.base import ToolContext

    c, p, router = desk
    folder = tmp_path / "Intake"
    folder.mkdir()
    rule = _file_rule(p, folder, task="Write a summary of {file} next to it")
    (folder / "letter.pdf").write_bytes(b"%PDF-1.4 letter")
    _scan(p, router)
    _scan(p, router)
    (run,) = [s for s in _sessions(p) if str(s.origin or "").startswith("reflex:")]
    # The run's own work writes its result in the folder, through the real
    # tool (its Undo journal records the file and what it left).
    ctx = ToolContext(workspace=Path(run.workspace_path), session_id=run.id, agent_run_id=run.id,
                      config=p.config, event_bus=p.event_bus, engine=p.engine)
    wrote = asyncio.run(p.registry.invoke("write_file", {"path": "letter summary.md", "content": "A letter."},
                                          ctx, p.permissions, session_allow=["write_file"]))
    assert wrote.ok, wrote.error
    assert (folder / "letter summary.md").exists()
    # The user drops another letter meanwhile.
    (folder / "second.pdf").write_bytes(b"%PDF-1.4 second")
    _scan(p, router)
    _scan(p, router)
    tasks = _started_on(p)
    assert len(tasks) == 2 and "second.pdf" in tasks[1], tasks
    assert not any("letter summary.md" in t for t in tasks), "its own result started it again"
    _scan(p, router)
    assert len(_started_on(p)) == 2, "and it is not handed again later"
    assert p.reflex.get(rule.id).fire_count == 2
    # The user removes the summary and drops their OWN file under that name:
    # other bytes, so it is the user's, and it starts the rule.
    (folder / "letter summary.md").unlink()
    _scan(p, router)
    (folder / "letter summary.md").write_text("the user's own notes")
    _scan(p, router)
    _scan(p, router)
    tasks = _started_on(p)
    assert len(tasks) == 3 and "letter summary.md" in tasks[2], tasks


def test_the_many_files_a_split_or_a_sort_writes_in_its_folder_start_nothing(desk, tmp_path, monkeypatch):
    """Review (05-a): "When a PDF lands in Intake, split it" (``pdf_split``:
    its Undo row names a folder and the parts it wrote there) and "sort this
    scan into documents" (``stack_apply``: its row lists every file it wrote,
    in their folders). Their results land in the folder the rule watches
    (``**/*.pdf``, subfolders too) and none of them starts the rule again; a
    PDF the user drops meanwhile still does.

    MUTATION (each red): read only a row's single ``path`` in
    ``_written_files`` (the old reading) -> the parts and the sorted
    documents start the rule again; drop the ``outputs`` reading -> the
    split's parts do; drop the ``paths`` reading -> the sorted documents do."""
    from iron_jarvis.documents.sources import SourceTurn
    from iron_jarvis.tools.base import ToolContext
    from tests.test_leap31a_boundaries import Planner, make_stack, model_plan

    c, p, router = desk
    folder = tmp_path / "Intake"
    folder.mkdir()
    rule = p.reflex.add(name="Split intake", source="file", match="", action="session",
                        task_template="Split {file} and sort it", start={"path": str(folder), "glob": "**/*.pdf"},
                        workspace_root=str(folder))
    starts.ensure_file_watcher(p, rule)
    _scan(p, router)
    make_stack(folder / "scan.pdf")
    _scan(p, router)
    _scan(p, router)
    (run,) = [s for s in _sessions(p) if str(s.origin or "").startswith("reflex:")]
    assert "scan.pdf" in run.task

    def ctx(turn: str) -> ToolContext:
        return ToolContext(workspace=Path(run.workspace_path), session_id=run.id, agent_run_id=run.id,
                           config=p.config, event_bus=p.event_bus, engine=p.engine,
                           source_turn=SourceTurn(turn_id=turn, engine=p.engine))

    def invoke(name: str, args: dict, turn: str):
        out = asyncio.run(p.registry.invoke(name, args, ctx(turn), p.permissions, session_allow=[name]))
        assert out.ok, (name, out.error)
        return out

    # The run's own work, through the real tools: three parts of 20 pages ...
    invoke("pdf_split", {"path": "scan.pdf", "every": 20}, "turn-1")
    parts = sorted(x.name for x in folder.glob("scan-part*.pdf"))
    assert len(parts) == 3, parts
    # ... and the scan sorted into eight documents in their own folders. A
    # rule's run makes no scan plan (idea 31-c: nobody sees its card), so the
    # plan is a chat's in the same folder; the run writes it.
    monkeypatch.setattr(p.router, "complete", Planner(model_plan(forget=(), double=False)).complete)
    in_chat = ToolContext(workspace=Path(run.workspace_path), session_id="chat", agent_run_id="chat",
                          config=p.config, event_bus=p.event_bus, engine=p.engine,
                          source_turn=SourceTurn(turn_id="turn-2", engine=p.engine))
    made = asyncio.run(p.registry.invoke("stack_plan", {"path": "scan.pdf"}, in_chat, p.permissions,
                                         session_allow=["stack_plan"]))
    assert made.ok, made.error
    plan = made.data["stack_plan"]
    invoke("stack_apply", {"plan_id": plan["plan_id"]}, "turn-3")
    sorted_docs = [x for x in folder.rglob("*.pdf") if x.parent != folder]
    assert len(sorted_docs) == 8, sorted_docs
    # The user drops a PDF meanwhile.
    (folder / "mine.pdf").write_bytes(b"%PDF-1.4 the user's own")
    _scan(p, router)
    _scan(p, router)
    tasks = _started_on(p)
    assert len(tasks) == 2 and "mine.pdf" in tasks[1], tasks
    _scan(p, router)
    assert len(_started_on(p)) == 2, "and none of its results is handed again later"
    assert p.reflex.get(rule.id).fire_count == 2


def test_a_file_written_against_the_watched_folder_from_another_run_folder_starts_nothing(desk, tmp_path):
    """Review (05-a): the folder a tool wrote against is the one the tool
    registry stamped on its Undo row, which need not be the run's own folder
    (a tool's folder can differ from the run's, as chat's does per turn). A
    result written against the watched folder starts nothing, even when the
    run's folder is elsewhere.

    MUTATION (red): read every row against the run's own folder in
    ``own_output`` -> the summary starts the rule again."""
    from iron_jarvis.tools.base import ToolContext

    c, p, router = desk
    folder = tmp_path / "Intake"
    folder.mkdir()
    rule = _file_rule(p, folder, task="Write a summary of {file} next to it")
    (folder / "letter.pdf").write_bytes(b"%PDF-1.4 letter")
    _scan(p, router)
    _scan(p, router)
    (run,) = [s for s in _sessions(p) if str(s.origin or "").startswith("reflex:")]
    elsewhere = tmp_path / "its own folder"
    elsewhere.mkdir()
    with session_scope(p.engine) as db:
        row = db.get(Session, run.id)
        row.workspace_path = str(elsewhere)
        db.add(row)
        db.commit()
    ctx = ToolContext(workspace=folder, session_id=run.id, agent_run_id=run.id,
                      config=p.config, event_bus=p.event_bus, engine=p.engine)
    wrote = asyncio.run(p.registry.invoke("write_file", {"path": "letter summary.md", "content": "A letter."},
                                          ctx, p.permissions, session_allow=["write_file"]))
    assert wrote.ok, wrote.error
    assert (folder / "letter summary.md").exists() and not (elsewhere / "letter summary.md").exists()
    _scan(p, router)
    _scan(p, router)
    _scan(p, router)
    assert len(_started_on(p)) == 1, _started_on(p)
    assert p.reflex.get(rule.id).fire_count == 1
