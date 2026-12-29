"""Slack Socket Mode: a long turn never holds up the ack, and a redelivery
never runs twice (review fix, high finding).

The pump used to await each envelope's whole turn inline, so while a DM's
model turn ran nothing else was read or acked within Slack's 3 s; Slack sent
the next envelope again (``retry_attempt`` 1) and, with no dedupe on the DM
path, a second DM sent during a long turn ran twice.

Fully offline: a fake socket fed from a queue, a fake poller whose turns wait
on events the test sets, a fake notifier. Timing is driven by events; every
``wait_for`` ceiling is only the bound on a failure, never what is asserted.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.comm.slack_socket import SlackSocketMode

CEILING = 5.0


class _Rec:
    """What the fakes saw, and one event that fires on every change."""

    def __init__(self) -> None:
        self.acks: list[str] = []
        self.log: list[tuple[str, str]] = []
        self.changed = asyncio.Event()

    def note(self) -> None:
        self.changed.set()

    async def until(self, pred) -> None:
        async def _wait() -> None:
            while not pred():
                self.changed.clear()  # no await between the check and here
                await self.changed.wait()

        await asyncio.wait_for(_wait(), CEILING)


class _FakeWS:
    def __init__(self, rec: _Rec, feed: asyncio.Queue, stop: asyncio.Event) -> None:
        self.rec, self.feed, self.stop = rec, feed, stop

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        raw = await self.feed.get()
        if raw is None:
            self.stop.set()
            raise StopAsyncIteration
        return raw

    async def send(self, data):
        self.rec.acks.append(json.loads(data)["envelope_id"])
        self.rec.note()


class _FakeCh:
    """Allows everyone but U999; records what is sent (the notices)."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def is_authorized(self, user):
        return user != "U999"

    def send(self, text, chat_id=None):
        self.sent.append((str(chat_id), text))
        return {"ok": True}


class _FakeNotifier:
    def __init__(self) -> None:
        self.ch = _FakeCh()

    def get(self, name):
        return self.ch


class _FakePoller:
    """``_handle`` as the pipeline's door: a text in ``gates`` waits for its
    event (a long model turn); "boom" raises."""

    def __init__(self, rec: _Rec) -> None:
        self.rec = rec
        self.gates: dict[str, asyncio.Event] = {}
        #: A text here unwinds slowly when cancelled: it waits for its event.
        self.unwind: dict[str, asyncio.Event] = {}

    async def _handle(self, name, ch, msg):
        self.rec.log.append(("start", msg.text))
        self.rec.note()
        try:
            gate = self.gates.get(msg.text)
            if gate is not None:
                await gate.wait()
            if msg.text == "boom":
                raise RuntimeError("the turn fell over")
        except asyncio.CancelledError:
            self.rec.log.append(("cancelled", msg.text))
            self.rec.note()
            slow = self.unwind.get(msg.text)
            if slow is not None:
                await slow.wait()
            raise
        self.rec.log.append(("end", msg.text))
        self.rec.note()
        return {"status": "handled"}


def _dm(env_id: str, event_id: str, text: str, *, user="U111", channel="D0AA",
        ts="1700000000.000100", retry: int = 0) -> str:
    env = {
        "type": "events_api",
        "envelope_id": env_id,
        "retry_attempt": retry,
        "retry_reason": "timeout" if retry else "",
        "payload": {
            "event_id": event_id,
            "event": {
                "type": "message", "channel_type": "im", "user": user,
                "text": text, "channel": channel, "ts": ts,
            },
        },
    }
    return json.dumps(env)


def _pump():
    rec = _Rec()
    poller = _FakePoller(rec)
    feed: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    sock = SlackSocketMode(
        poller, _FakeNotifier(), lambda name: None, lambda: {},
        open_ws=lambda token: "wss://wss-primary.slack.com/link/?ticket=test",
        ws_connect=lambda url: _FakeWS(rec, feed, stop),
    )
    task = asyncio.create_task(sock.run_channel("hq", "xapp-x", stop=stop))
    return sock, rec, poller, feed, stop, task


def _count(rec: _Rec, kind: str, text: str) -> int:
    return sum(1 for k, t in rec.log if (k, t) == (kind, text))


@pytest.mark.asyncio
async def test_a_second_dm_during_a_long_turn_is_acked_at_once_and_runs_once():
    sock, rec, poller, feed, stop, task = _pump()
    poller.gates["first"] = asyncio.Event()
    try:
        await feed.put(_dm("env-1", "Ev1", "first", ts="1.1"))
        await rec.until(lambda: ("start", "first") in rec.log)
        # The first turn is running (and stays running). The person sends a
        # second DM, and Slack, not having seen its ack, sends it again.
        await feed.put(_dm("env-2", "Ev2", "second", ts="1.2"))
        await feed.put(_dm("env-3", "Ev2", "second", ts="1.2", retry=1))
        await rec.until(lambda: {"env-2", "env-3"} <= set(rec.acks))
        assert ("end", "first") not in rec.log  # acked WHILE the turn runs
        poller.gates["first"].set()
        await rec.until(lambda: ("end", "second") in rec.log)
        await feed.put(None)
        await asyncio.wait_for(task, CEILING)
    finally:
        task.cancel()
    assert rec.acks == ["env-1", "env-2", "env-3"]
    assert _count(rec, "start", "second") == 1  # the redelivery never ran
    assert _count(rec, "start", "first") == 1


@pytest.mark.asyncio
async def test_a_redelivery_of_a_finished_dm_is_dropped_too():
    sock, rec, poller, feed, stop, task = _pump()
    try:
        await feed.put(_dm("env-1", "Ev1", "hello", ts="2.1"))
        await rec.until(lambda: ("end", "hello") in rec.log)
        await feed.put(_dm("env-9", "Ev1", "hello", ts="2.1", retry=2))
        await feed.put(None)
        await asyncio.wait_for(task, CEILING)
    finally:
        task.cancel()
    assert rec.acks == ["env-1", "env-9"]  # acked, so Slack stops sending it
    assert _count(rec, "start", "hello") == 1


@pytest.mark.asyncio
async def test_two_dms_in_one_conversation_are_handled_in_order_one_at_a_time():
    sock, rec, poller, feed, stop, task = _pump()
    poller.gates["one"] = asyncio.Event()
    try:
        await feed.put(_dm("env-1", "Ev1", "one", ts="3.1"))
        await feed.put(_dm("env-2", "Ev2", "two", ts="3.2"))
        await rec.until(lambda: "env-2" in rec.acks and ("start", "one") in rec.log)
        assert ("start", "two") not in rec.log  # waits for "one" to finish
        poller.gates["one"].set()
        await rec.until(lambda: ("end", "two") in rec.log)
        await feed.put(None)
        await asyncio.wait_for(task, CEILING)
    finally:
        task.cancel()
    assert rec.log == [("start", "one"), ("end", "one"), ("start", "two"), ("end", "two")]


@pytest.mark.asyncio
async def test_another_persons_dm_runs_while_a_long_turn_waits():
    sock, rec, poller, feed, stop, task = _pump()
    poller.gates["slow"] = asyncio.Event()
    try:
        await feed.put(_dm("env-1", "Ev1", "slow", ts="4.1"))
        await rec.until(lambda: ("start", "slow") in rec.log)
        await feed.put(_dm("env-2", "Ev2", "quick", user="U222", channel="D0BB", ts="4.2"))
        await rec.until(lambda: ("end", "quick") in rec.log)
        assert ("end", "slow") not in rec.log
        poller.gates["slow"].set()
        await feed.put(None)
        await asyncio.wait_for(task, CEILING)
    finally:
        task.cancel()
    assert _count(rec, "end", "slow") == 1


@pytest.mark.asyncio
async def test_a_turn_that_raises_does_not_stop_the_pump():
    sock, rec, poller, feed, stop, task = _pump()
    try:
        await feed.put(_dm("env-1", "Ev1", "boom", ts="5.1"))
        await feed.put(_dm("env-2", "Ev2", "after", ts="5.2"))
        await rec.until(lambda: ("end", "after") in rec.log)
        # A later envelope in another conversation is still read and acked.
        await feed.put(_dm("env-3", "Ev3", "later", user="U222", channel="D0BB", ts="5.3"))
        await rec.until(lambda: ("end", "later") in rec.log)
        assert not task.done()
        await feed.put(None)
        await asyncio.wait_for(task, CEILING)
    finally:
        task.cancel()
    assert rec.acks == ["env-1", "env-2", "env-3"]
    assert ("start", "boom") in rec.log and ("end", "boom") not in rec.log


@pytest.mark.asyncio
async def test_cancelling_the_pump_cancels_the_running_turn_and_says_what_was_not_answered():
    """The pump acks first, so Slack never sends a queued message again: when
    the pump is cancelled (an update, a restart, a Slack setting changed) each
    person whose message never started is told so, once per conversation,
    where the answer would have gone. Never a sender the allowlist refuses."""
    sock, rec, poller, feed, stop, task = _pump()
    for gate in ("long", "c-long", "spam-long"):
        poller.gates[gate] = asyncio.Event()  # never set
    await feed.put(_dm("env-1", "Ev1", "long", ts="6.1"))
    await feed.put(_dm("env-2", "Ev2", "queued one", ts="6.2"))
    await feed.put(_dm("env-3", "Ev3", "queued two", ts="6.3"))
    await feed.put(_dm("env-4", "Ev4", "c-long", user="U333", channel="D0CC", ts="6.4"))
    await feed.put(_dm("env-5", "Ev5", "c-queued please", user="U333", channel="D0CC", ts="6.5"))
    await feed.put(_dm("env-6", "Ev6", "spam-long", user="U999", channel="D0DD", ts="6.6"))
    await feed.put(_dm("env-7", "Ev7", "spam-queued", user="U999", channel="D0DD", ts="6.7"))
    await rec.until(lambda: "env-7" in rec.acks and ("start", "spam-long") in rec.log)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, CEILING)
    assert {t for k, t in rec.log if k == "cancelled"} == {"long", "c-long", "spam-long"}
    assert not any(k == "start" and "queued" in t for k, t in rec.log)
    assert sock._lane_tasks == {} and sock._lanes == {}  # noqa: SLF001
    sent = dict(sock.notifier.ch.sent)
    assert len(sock.notifier.ch.sent) == 2  # one per conversation, none to U999
    assert "last 2 messages" in sent["U111"] and "Send them again" in sent["U111"]
    assert "'c-queued please'" in sent["U333"] and "Send it again" in sent["U333"]


@pytest.mark.asyncio
async def test_a_cancel_while_draining_still_cancels_the_lanes():
    """Told to stop, the pump lets acked work finish for a while; a cancel
    during that wait must still cancel the running turns, never leave them
    running with no pump that owns them."""
    sock, rec, poller, feed, stop, task = _pump()
    poller.gates["long"] = asyncio.Event()  # never set
    await feed.put(_dm("env-1", "Ev1", "long", ts="8.1"))
    await rec.until(lambda: ("start", "long") in rec.log)
    await feed.put(None)  # stop: the pump now drains
    await asyncio.wait_for(stop.wait(), CEILING)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, CEILING)
    assert ("cancelled", "long") in rec.log
    assert sock._lane_tasks == {} and sock._lanes == {}  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_message_arriving_while_a_lane_is_cancelled_starts_a_fresh_lane():
    """A new pump's envelope for a conversation whose old lane is still
    unwinding its cancel must start a lane of its own, never join the one
    being cancelled (and be dropped with it)."""
    sock, rec, poller, feed, stop, task = _pump()
    poller.gates["long"] = asyncio.Event()  # never set
    poller.unwind["long"] = asyncio.Event()
    await feed.put(_dm("env-1", "Ev1", "long", ts="9.1"))
    await rec.until(lambda: ("start", "long") in rec.log)
    task.cancel()
    await rec.until(lambda: ("cancelled", "long") in rec.log)  # still unwinding
    sock._hand_on("hq", json.loads(_dm("env-2", "Ev2", "fresh", ts="9.2")))  # noqa: SLF001
    try:
        await rec.until(lambda: ("end", "fresh") in rec.log)
    finally:
        poller.unwind["long"].set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, CEILING)


def test_delivery_key_keeps_a_mentions_two_copies_apart():
    """A mention arrives as ``message`` and ``app_mention`` with one ts; with
    no event_id the pump's key still tells them apart (``_first_copy`` in
    ``process_envelope`` decides between them), and a repeat is dropped."""
    sock = SlackSocketMode(object(), _FakeNotifier(), lambda n: None, lambda: {})

    def env(etype: str) -> dict:
        return {"type": "events_api", "payload": {"event": {
            "type": etype, "channel": "C0123456", "user": "U1", "ts": "7.1"}}}

    assert sock._first_delivery("hq", env("message")) is True  # noqa: SLF001
    assert sock._first_delivery("hq", env("app_mention")) is True  # noqa: SLF001
    assert sock._first_delivery("hq", env("app_mention")) is False  # noqa: SLF001
    # One destination's key never drops another's.
    assert sock._first_delivery("other", env("message")) is True  # noqa: SLF001
    # Nothing to tell it by: never dropped.
    bare = {"type": "events_api", "payload": {"event": {"type": "message"}}}
    assert sock._first_delivery("hq", bare) is True  # noqa: SLF001
    assert sock._first_delivery("hq", bare) is True  # noqa: SLF001
