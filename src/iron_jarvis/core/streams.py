"""Ephemeral per-session token/tool stream hub (FX-01).

A DELIBERATELY separate channel from the :class:`~iron_jarvis.core.events.EventBus`.
The event bus persists every publish to SQLite, keeps a bounded history, and fans
out to every WebSocket subscriber with no session filter — all correct for
lifecycle events, but catastrophic at O(output-tokens): a DB row per token, real
events evicted from history, private chat/agent tokens broadcast to everyone.

So token deltas + live tool-call frames flow HERE instead: in-memory only, never
persisted, keyed by ``session_id``, and a no-op when nobody is subscribed (an
active run with no viewer pays a single set lookup per frame). An SSE endpoint
subscribes and forwards the frames to one browser; the run's :class:`RunSink`
publishes them as the perceive->act loop produces text + runs tools.

Frames are SSE-ready dicts ``{"event": <name>, "data": <json-able dict>}`` so the
endpoint can serialize with zero mapping. Producers must NEVER ``await`` while
publishing — :meth:`StreamHub.publish` is sync + non-blocking (drop-oldest on a
slow consumer), so token production is never back-pressured by a lagging client.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

#: Bound each subscriber queue so a slow/stuck SSE consumer cannot grow memory
#: without limit; on overflow the OLDEST frame is dropped (mirrors EventBus).
_SUBSCRIBER_QUEUE_MAX = 2000


def _enqueue_drop_oldest(queue: "asyncio.Queue[dict[str, Any]]", frame: dict[str, Any]) -> None:
    """Bounded put with drop-oldest on overflow (a straight copy of the EventBus
    policy) — protects the run loop from a lagging stream reader."""
    try:
        queue.put_nowait(frame)
    except asyncio.QueueFull:
        try:
            queue.get_nowait()  # evict oldest
        except asyncio.QueueEmpty:  # pragma: no cover - race
            pass
        try:
            queue.put_nowait(frame)
        except asyncio.QueueFull:  # pragma: no cover - race
            pass


class StreamHub:
    """Fan-out of ephemeral per-session frames to zero-or-more SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        # v1.226.0: the loop each subscriber queue belongs to (EventBus keeps the
        # same map). A scheduled task session runs under asyncio.run on the
        # APScheduler thread, so its RunSink publishes from a FOREIGN loop; a
        # bare put_nowait there appends to the queue without waking the SSE
        # reader parked in q.get() on the main loop (it woke on the 15s
        # keepalive instead — every token arrived 15s late).
        self._queue_loops: dict[int, asyncio.AbstractEventLoop] = {}
        #: THE TEAM MIRROR (v1.307.0): child session id -> (root session id,
        #: member descriptor). A delegated/spawned child streams onto its OWN
        #: session id; the mission view watches ONE stream — the coordinator's
        #: — so every frame a linked child publishes is also delivered to the
        #: root's subscribers, wrapped as ``member`` so the root's own
        #: lifecycle frames (``done`` above all, which ends the SSE response)
        #: can never be impersonated by a teammate's. In-memory like the rest.
        self._mirror: dict[str, tuple[str, dict[str, Any]]] = {}

    def link(self, child_session_id: str, parent_session_id: str, member: dict[str, Any]) -> str:
        """Mirror ``child_session_id``'s frames to the ROOT of
        ``parent_session_id`` (a grandchild mirrors to the same root its parent
        does — one stream per team). Returns the root id. Never raises."""
        child = str(child_session_id or "")
        parent = str(parent_session_id or "")
        if not child or not parent or child == parent:
            return parent
        with self._lock:
            root = self._mirror.get(parent, (parent, {}))[0]
            if root == child:
                return parent
            self._mirror[child] = (root, {"session_id": child, **dict(member or {})})
            return root

    def unlink(self, child_session_id: str) -> None:
        with self._lock:
            self._mirror.pop(str(child_session_id or ""), None)

    def root_of(self, session_id: str) -> str:
        """The team root a session mirrors to, or the id itself."""
        with self._lock:
            return self._mirror.get(session_id, (session_id, {}))[0]

    def subscribe(self, session_id: str) -> "asyncio.Queue[dict[str, Any]]":
        """Register a subscriber for ``session_id``; the SSE endpoint drains the
        returned queue. Always pair with :meth:`unsubscribe` in a ``finally``."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAX)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:  # subscribed off-loop (tests): deliver inline
            loop = None
        with self._lock:
            self._subs.setdefault(session_id, set()).add(q)
            if loop is not None:
                self._queue_loops[id(q)] = loop
        return q

    def unsubscribe(self, session_id: str, q: "asyncio.Queue[dict[str, Any]]") -> None:
        with self._lock:
            self._queue_loops.pop(id(q), None)
            subs = self._subs.get(session_id)
            if not subs:
                return
            subs.discard(q)
            if not subs:
                self._subs.pop(session_id, None)

    def has_subscribers(self, session_id: str) -> bool:
        with self._lock:
            return bool(self._subs.get(session_id))

    def publish(self, session_id: str, frame: dict[str, Any]) -> None:
        """SYNC, non-blocking. Deliver ``frame`` to every subscriber of
        ``session_id`` (no-op when there are none). NEVER await this.

        A LINKED child's frame is delivered to its team root too, as
        ``{"event": "member", "data": {"member": {...}, "event", "data"}}``
        (v1.307.0) — never under the child's own event name."""
        self._deliver(session_id, frame)
        with self._lock:
            mirror = self._mirror.get(session_id)
            should_mirror = bool(mirror is not None and mirror[0] != session_id and self._subs.get(mirror[0]))
        if should_mirror and mirror is not None:
            root, member = mirror
            self._deliver(
                root,
                {
                    "event": "member",
                    "data": {
                        "member": member,
                        "event": frame.get("event"),
                        "data": frame.get("data"),
                    },
                },
            )

    def _deliver(self, session_id: str, frame: dict[str, Any]) -> None:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        with self._lock:
            subs = self._subs.get(session_id)
            if not subs:
                return
            targets = [(q, self._queue_loops.get(id(q))) for q in subs]
        for q, owner in targets:
            if owner is not None and owner is not running:
                if not owner.is_running():
                    # C7-C3: stopped/closed foreign loop — skip rather than
                    # mutating a foreign loop's asyncio.Queue cross-thread.
                    continue
                # v1.226.0: hop to the queue's own loop (the EventBus pattern).
                try:
                    owner.call_soon_threadsafe(_enqueue_drop_oldest, q, frame)
                except RuntimeError:
                    # Only fall back inline when called off-loop (preserves the
                    # synchronous D2 closed-loop fallback); never mutate a
                    # foreign running loop's queue cross-thread.
                    if running is None:
                        _enqueue_drop_oldest(q, frame)
            else:
                _enqueue_drop_oldest(q, frame)

    def sink(self, session_id: str, run_id: str) -> "RunSink":
        return RunSink(self, session_id, run_id)


class RunSink:
    """A per-run handle that formats SSE-ready frames and publishes them onto the
    hub. Cheap to create; all methods are sync + non-blocking. When no client is
    subscribed to the session, every call is a single set-lookup no-op."""

    def __init__(self, hub: StreamHub, session_id: str, run_id: str) -> None:
        self._hub = hub
        self._sid = session_id
        self._run = run_id

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        self._hub.publish(self._sid, {"event": event, "data": data})

    def meta(self, provider: str, model: str) -> None:
        self._emit("meta", {"provider": provider, "model": model})

    def token_delta(self, text: str) -> None:
        if text:
            self._emit("token", {"text": text})

    def tool_started(self, call_id: str, name: str, args: dict[str, Any]) -> None:
        # ``args`` MUST already be redacted by the caller (tool.redact_args).
        self._emit(
            "tool_call",
            {"id": call_id, "name": name, "status": "started", "args": args},
        )

    def tool_finished(
        self,
        call_id: str,
        name: str,
        ok: bool,
        preview: str = "",
        detail: dict[str, str] | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "id": call_id,
            "name": name,
            "status": "finished",
            "ok": bool(ok),
            "output": preview,
        }
        # v1.349.0 (B1d): WHAT THE STEP DID — ``{"input", "output"}``, which
        # MUST already be masked by the caller (``daemon/chat_turn.
        # step_detail``, the chat stream lane's own helper). Present only
        # when given, so a caller that sends none keeps its old frame.
        if detail is not None:
            data["detail"] = detail
        self._emit("tool_call", data)

    def step_end(self, step: int) -> None:
        self._emit("round", {"round": step})

    def phase(self, name: str, detail: str = "") -> None:
        """Where the run is in its own lifecycle (v1.149.0).

        ``planning`` | ``running`` | ``verifying`` | ``assembling``. The client
        showed one undifferentiated spinner from the moment a session started
        until it finished, which is why a run that was genuinely planning read
        as a run that was doing nothing. These are emitted by the runtime and
        the decomposition pipeline, which already knew the answer and had no way
        to say it.

        ``detail`` is short human text ("step 2 of 4: read the ledger").
        """
        if name:
            self._emit("phase", {"phase": name, "detail": detail})

    def reset(self, reason: str = "") -> None:
        """Tell the client to discard partial text (e.g. a pre-first-token
        failover swapped providers)."""
        self._emit("reset", {"reason": reason})

    def done(self, ok: bool, result: str = "") -> None:
        self._emit("done", {"ok": bool(ok), "reply": result})

    def error(self, detail: str) -> None:
        self._emit("error", {"detail": detail})
