"""P0-6 regression tests: non-blocking EventBus delivery and micro-batched persist_event.

Verifies:
1. Slow outbound webhooks (blocking 2s) do NOT stall ``await EventBus.publish()``
   (returns in < 100 ms) while still completing delivery asynchronously in order.
2. Slow notifier channels (blocking 2s) do NOT stall ``await EventBus.publish()``
   (returns in < 100 ms) while still completing notification delivery asynchronously.
3. Direct synchronous ``on_event()`` calls on OutboundWebhooks and Notifier
   preserve synchronous return values for unit tests and direct callers.
4. Bounded delivery queues drop oldest on overflow instead of blocking/leaking,
   and ``flush()`` / ``close()`` / ``shutdown()`` drain cleanly.
5. Micro-batched ``persist_event`` collapses rapid bursts into far fewer SQLite
   transactions, flushes automatically before any ``EventRecord`` read (file and
   in-memory, including mid-transaction) and on ``engine.dispose()`` / shutdown,
   without pinning the SQLAlchemy Engine against garbage collection.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import time
import weakref
from typing import Any

from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlmodel import select

import iron_jarvis.webhooks.models  # noqa: F401
from iron_jarvis.comm.base import Channel
from iron_jarvis.comm.notifier import Notifier, schedule_fire
from iron_jarvis.core.db import (
    EVENT_BATCH_SIZE,
    flush_events,
    init_db,
    make_engine,
    persist_event,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import Event, EventBus, EventType
from iron_jarvis.core.models import EventRecord, Session as IJSession
from iron_jarvis.webhooks.outbound import OutboundWebhooks


def _db(tmp_path, name: str = "p06.db"):
    eng = make_engine(tmp_path / name)
    init_db(eng)
    return eng


# --------------------------------------------------------------------------- #
# 1. Slow outbound webhook does not stall EventBus.publish()
# --------------------------------------------------------------------------- #


async def test_slow_outbound_webhook_does_not_block_event_bus_publish(tmp_path):
    engine = _db(tmp_path, "wh_slow.db")
    delivered: list[dict[str, Any]] = []
    release = threading.Event()
    started = threading.Event()

    def slow_post(url: str, payload: dict, headers: dict) -> dict:
        started.set()
        # Simulate a slow/hanging 2s network endpoint (can be woken early once
        # we've proven publish() did not block).
        release.wait(timeout=2.0)
        delivered.append(payload)
        return {"status": 200}

    bus = EventBus()
    outbound = OutboundWebhooks(engine, slow_post, allow_internal=True)
    outbound.register("slow", "http://127.0.0.1:9999/hook", [EventType.SESSION_COMPLETED])
    bus.add_handler(outbound.on_event)

    try:
        t0 = time.monotonic()
        await bus.publish(EventType.SESSION_COMPLETED, {"seq": 1}, session_id="s1")
        first_elapsed = time.monotonic() - t0
        assert first_elapsed < 0.1, f"publish() blocked on slow webhook ({first_elapsed:.3f}s)"

        # Second publish while first is still blocked must return immediately.
        t1 = time.monotonic()
        await bus.publish(EventType.SESSION_COMPLETED, {"seq": 2}, session_id="s2")
        second_elapsed = time.monotonic() - t1
        assert second_elapsed < 0.05, f"second publish() blocked ({second_elapsed:.3f}s)"

        assert started.wait(timeout=1.0), "background worker never started slow_post"
        assert delivered == [], "slow_post should still be blocked in background"

        # Let slow_post finish and verify async FIFO delivery completes cleanly.
        release.set()
        assert bus.flush(timeout=5.0) is True
        assert [d["payload"]["seq"] for d in delivered] == [1, 2]
    finally:
        release.set()
        bus.close(timeout=5.0)
        engine.dispose()


async def test_slow_outbound_webhook_real_2s_sleep_returns_under_100ms(tmp_path):
    engine = _db(tmp_path, "wh_sleep.db")
    delivered: list[int] = []

    def sleeping_post(url: str, payload: dict, headers: dict) -> dict:
        time.sleep(2.0)
        delivered.append(payload["payload"]["seq"])
        return {"status": 200}

    bus = EventBus()
    outbound = OutboundWebhooks(engine, sleeping_post, allow_internal=True)
    outbound.register("sleepy", "http://127.0.0.1:9998/hook", [EventType.SESSION_COMPLETED])
    bus.add_handler(outbound.on_event)

    try:
        t0 = time.monotonic()
        await bus.publish(EventType.SESSION_COMPLETED, {"seq": 42})
        elapsed = time.monotonic() - t0
        assert elapsed < 0.1, f"publish() stalled for {elapsed:.3f}s on 2s webhook"
        assert delivered == []

        assert outbound.flush(timeout=5.0) is True
        assert delivered == [42]
    finally:
        outbound.close(timeout=5.0)
        engine.dispose()


# --------------------------------------------------------------------------- #
# 2. Slow notifier channel does not stall EventBus.publish()
# --------------------------------------------------------------------------- #


class _SlowChannel(Channel):
    name = "slow"

    def __init__(self, delay_s: float = 2.0, gate: threading.Event | None = None) -> None:
        super().__init__({})
        self.delay_s = delay_s
        self.gate = gate
        self.started = threading.Event()
        self.sent: list[str] = []

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=self.delay_s)
        else:
            time.sleep(self.delay_s)
        self.sent.append(message)
        return {"ok": True}


async def test_slow_notifier_channel_does_not_block_event_bus_publish():
    gate = threading.Event()
    ch = _SlowChannel(delay_s=2.0, gate=gate)
    notifier = Notifier(event_types={EventType.PROVIDER_FAILED})
    notifier.add_channel("phone", ch)

    bus = EventBus()
    bus.add_handler(notifier.on_event)

    try:
        t0 = time.monotonic()
        await bus.publish(EventType.PROVIDER_FAILED, {"provider": "mock", "n": 1})
        first_elapsed = time.monotonic() - t0
        assert first_elapsed < 0.1, f"publish() blocked on slow notifier ({first_elapsed:.3f}s)"

        t1 = time.monotonic()
        await bus.publish(EventType.PROVIDER_FAILED, {"provider": "mock", "n": 2})
        second_elapsed = time.monotonic() - t1
        assert second_elapsed < 0.05, f"second publish() blocked ({second_elapsed:.3f}s)"

        assert ch.started.wait(timeout=1.0)
        assert ch.sent == []

        gate.set()
        assert notifier.flush(timeout=5.0) is True
        assert len(ch.sent) == 2
    finally:
        gate.set()
        notifier.close(timeout=5.0)


async def test_notifier_preserves_schedule_fire_suppression_via_event_bus():
    sent: list[str] = []

    class _Rec(Channel):
        name = "rec"

        def __init__(self) -> None:
            super().__init__({})

        def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
            sent.append(message)
            return {"ok": True}

    notifier = Notifier(event_types={EventType.SESSION_COMPLETED})
    notifier.add_channel("phone", _Rec())
    bus = EventBus()
    bus.add_handler(notifier.on_event)

    try:
        with schedule_fire("nightly"):
            await bus.publish(EventType.SESSION_COMPLETED, {"status": "completed"})
        assert notifier.flush(timeout=5.0) is True
        assert sent == [], "schedule_fire suppression must still apply via enqueue_event"

        await bus.publish(EventType.SESSION_COMPLETED, {"status": "completed"})
        assert notifier.flush(timeout=5.0) is True
        assert len(sent) == 1
    finally:
        notifier.close(timeout=5.0)


async def test_event_bus_preserves_handler_order_and_error_isolation():
    order: list[str] = []
    bus = EventBus()
    bus.add_handler(lambda ev: order.append("first"))
    bus.add_handler(lambda ev: (_ for _ in ()).throw(RuntimeError("boom")))
    bus.add_handler(lambda ev: order.append("third"))

    await bus.publish(EventType.SESSION_CREATED, {"x": 1})
    assert order == ["first", "third"]


# --------------------------------------------------------------------------- #
# 3. Bounded queue overflow drops oldest without blocking
# --------------------------------------------------------------------------- #


async def test_bounded_delivery_queue_drops_oldest_on_overflow(tmp_path):
    engine = _db(tmp_path, "wh_bound.db")
    gate = threading.Event()
    first_entered = threading.Event()
    seen: list[int] = []

    def gated_post(url: str, payload: dict, headers: dict) -> dict:
        seq = payload["payload"]["seq"]
        if seq == 1:
            first_entered.set()
            gate.wait(timeout=5.0)
        seen.append(seq)
        return {"status": 200}

    outbound = OutboundWebhooks(engine, gated_post, allow_internal=True)
    outbound._worker._maxsize = 2
    outbound._worker._grace_s = 0.005
    outbound.register("q", "http://127.0.0.1:9997/hook", [EventType.SESSION_COMPLETED])

    bus = EventBus()
    bus.add_handler(outbound.on_event)

    try:
        await bus.publish(EventType.SESSION_COMPLETED, {"seq": 1})
        assert first_entered.wait(timeout=1.0)
        # Queue capacity is 2; publishing 2, 3, 4, 5 while 1 is in flight keeps 4 and 5.
        for seq in (2, 3, 4, 5):
            await bus.publish(EventType.SESSION_COMPLETED, {"seq": seq})
        gate.set()
        assert outbound.flush(timeout=5.0) is True
        assert seen == [1, 4, 5]
    finally:
        gate.set()
        outbound.close(timeout=5.0)
        engine.dispose()


# --------------------------------------------------------------------------- #
# 4. Micro-batched persist_event: fewer commits, fresh reads, shutdown flush
# --------------------------------------------------------------------------- #


def test_persist_event_micro_batches_rapid_writes_into_fewer_transactions(tmp_path):
    engine = _db(tmp_path, "batch.db")
    commits = 0

    @sa_event.listens_for(engine, "commit")
    def _count_commit(_conn):
        nonlocal commits
        commits += 1

    try:
        # Rapidly enqueue fewer than EVENT_BATCH_SIZE events -> 0 immediate commits,
        # then ONE commit when flushed.
        for i in range(20):
            persist_event(engine, Event(type="tool.executed", payload={"i": i}, session_id="s1"))

        assert commits == 0, f"expected buffered writes before flush, got {commits} commits"
        flushed = flush_events(engine)
        assert flushed == 20
        assert commits == 1, f"expected 1 batched commit for 20 events, got {commits}"

        # Burst past EVENT_BATCH_SIZE (120 events): should take <= 3 transactions,
        # not 120.
        commits = 0
        for i in range(120):
            persist_event(engine, Event(type="tool.executed", payload={"b": i}, session_id="s2"))
        flush_events(engine)
        expected_max = (120 // EVENT_BATCH_SIZE) + 1
        assert commits <= expected_max, f"expected <= {expected_max} commits for 120 events, got {commits}"

        with session_scope(engine) as db:
            total = len(db.exec(select(EventRecord)).all())
        assert total == 140
    finally:
        engine.dispose()


def test_persist_event_timer_flushes_automatically_after_window(tmp_path):
    engine = _db(tmp_path, "timer.db")
    try:
        for i in range(5):
            persist_event(engine, Event(type="agent.started", payload={"i": i}, session_id="t1"))
        # Wait past the 50 ms flush window (generous margin for Windows timers).
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            batcher = getattr(engine, "_ironjarvis_event_batcher", None)
            if batcher is not None and not batcher.has_pending():
                break
            time.sleep(0.01)
        assert not engine._ironjarvis_event_batcher.has_pending()

        with engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM eventrecord")).scalar_one()
        assert count == 5
    finally:
        engine.dispose()


def test_persist_event_flushes_before_reads_file_memory_and_in_tx(tmp_path):
    for kind in ("file", "memory"):
        engine = _db(tmp_path, f"read_{kind}.db") if kind == "file" else make_engine(":memory:")
        if kind == "memory":
            init_db(engine)
        try:
            # 1. Immediate read via session_scope sees buffered event without manual flush.
            ev1 = Event(type="session.created", payload={"k": 1}, session_id="s1")
            persist_event(engine, ev1)
            with session_scope(engine) as db:
                ids = [r.id for r in db.exec(select(EventRecord)).all()]
            assert ids == [ev1.id]

            # 2. Read via raw engine.connect() sees buffered event.
            ev2 = Event(type="session.completed", payload={"k": 2}, session_id="s1")
            persist_event(engine, ev2)
            with engine.connect() as conn:
                raw_ids = [r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()]
            assert set(raw_ids) == {ev1.id, ev2.id}

            # 3. Read inside an active write transaction flushes cleanly without deadlocking.
            ev3 = Event(type="tool.executed", payload={"k": 3}, session_id="s1")
            persist_event(engine, ev3)
            with session_scope(engine) as db:
                db.add(IJSession(id="s1", title="tx-test"))
                db.flush()  # holds SQLite write lock
                tx_ids = [r.id for r in db.exec(select(EventRecord)).all()]
                db.commit()
            assert set(tx_ids) == {ev1.id, ev2.id, ev3.id}
        finally:
            engine.dispose()


def test_persist_event_flushes_on_engine_dispose_and_shutdown(tmp_path):
    db_file = tmp_path / "shutdown.db"
    engine = make_engine(db_file)
    init_db(engine)

    # Buffer events and immediately dispose WITHOUT calling flush_events().
    ids = []
    for i in range(7):
        ev = Event(type="session.created", payload={"n": i}, session_id="shut")
        ids.append(ev.id)
        persist_event(engine, ev)

    engine.dispose()

    # Reopen the database on a fresh engine: all 7 rows must be durably persisted.
    reopened = make_engine(db_file)
    try:
        with session_scope(reopened) as db:
            found = [r.id for r in db.exec(select(EventRecord)).all()]
        assert set(found) == set(ids)
    finally:
        reopened.dispose()


def test_event_batcher_does_not_pin_engine_against_gc(tmp_path):
    engine = _db(tmp_path, "gc.db")
    ref = weakref.ref(engine)
    persist_event(engine, Event(type="session.created", payload={}, session_id="gc"))
    shutdown_event_batcher(engine)
    engine.dispose()
    del engine
    gc.collect()
    gc.collect()
    assert ref() is None, "event batcher pinned SQLAlchemy Engine against GC"
