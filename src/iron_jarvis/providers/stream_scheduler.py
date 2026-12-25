"""Per-endpoint async stream scheduler for Iron Jarvis Native Swarm.

Coordinates concurrent model calls across heterogeneous local and cloud
endpoints without ever blocking one server behind another:

* **Independent per-endpoint pools** — keyed by normalized endpoint URL
  (or ``provider:model`` when no URL exists), so e.g. a 32-stream DeepSeek
  Mac Studio, a 4-stream GLM box, and a 1-stream local Ollama instance each
  run at full capacity independently.
* **Event-driven priority queue (ZERO bare ``sleep`` calls)** — waiters park
  on a per-waiter :class:`asyncio.Event` in a min-heap ordered by
  ``(priority, seq)``, with strict priority order:
  ``PRIORITY_LEAD (0) < PRIORITY_REVIEWER (1) < PRIORITY_ACTIVE_DOER (2) <
  PRIORITY_NEW_DOER (3) < PRIORITY_BACKGROUND (4)``.
* **Sticky KV ``slot_id`` affinity** — remembers ``(endpoint_key, worker_name)
  -> preferred_slot`` in ``0..max_streams-1`` and re-leases that slot whenever
  free, letting waking llama.cpp workers hit their warm KV cache slot.
* **Cancellation-safe and exception-safe** — cancelling a parked waiter (even
  in the narrow window after a slot is handed to it and before it resumes)
  or raising inside the ``async with`` body or callbacks never leaks a slot
  or strands a queued waiter.
* **Dynamic ``max_streams`` adjustment** — lowering or raising ``max_streams``
  between calls on the same endpoint adjusts active admission smoothly without
  interrupting in-flight leases or leaking permits.
"""

from __future__ import annotations

import asyncio
import heapq
import inspect
import itertools
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

#: Scheduling priority tiers (lower numeric value wakes first).
PRIORITY_LEAD = 0
PRIORITY_REVIEWER = 1
PRIORITY_ACTIVE_DOER = 2
PRIORITY_NEW_DOER = 3
PRIORITY_BACKGROUND = 4

#: Upper bound on retained idle pools and sticky worker-slot entries to keep
#: memory strictly bounded over multi-day daemon runs.
_MAX_POOLS = 128
_MAX_PREFERRED_PER_POOL = 512


@dataclass(frozen=True)
class StreamLease:
    """An active concurrency lease for one model stream on one endpoint."""

    endpoint_key: str
    slot_id: int
    active: int
    max_streams: int


@dataclass
class _Waiter:
    """One parked caller awaiting a stream slot on an endpoint pool."""

    priority: int
    seq: int
    worker_name: str
    event: asyncio.Event
    granted: bool = False
    cancelled: bool = False
    slot_id: int | None = None

    def __lt__(self, other: _Waiter) -> bool:
        return (self.priority, self.seq) < (other.priority, other.seq)


@dataclass
class _EndpointPool:
    """Per-endpoint concurrency state (event-loop confined, zero locks held
    across awaits, zero references to any Platform or Engine)."""

    endpoint_key: str
    max_streams: int = 1
    provider: str = ""
    label: str = ""
    model: str = ""
    active_slots: set[int] = field(default_factory=set)
    preferred_slots: dict[str, int] = field(default_factory=dict)
    waiters: list[_Waiter] = field(default_factory=list)
    live_waiters: int = 0
    last_seq: int = 0


def _strip_userinfo(url: str) -> str:
    """Remove any ``user:pass@`` authority prefix from a URL string so
    credentials can never leak into endpoint keys or snapshots even when URL
    parsing falls back on a malformed port."""
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    authority, sep, tail = rest.partition("/")
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    return f"{scheme}://{authority}{sep}{tail}"


def normalize_endpoint_key(
    endpoint_url: str = "",
    *,
    provider: str = "",
    model: str = "",
) -> str:
    """Return a stable concurrency pool key for *endpoint_url* (or
    ``provider:model`` when no endpoint URL is supplied).

    Two URLs pointing at the same inference server (e.g.
    ``http://studio.local:8080/v1`` and
    ``http://studio.local:8080/v1/chat/completions``) normalize to the same
    key; distinct hosts, ports, or base paths stay independent pools.
    """
    raw = (endpoint_url or "").strip()
    if raw:
        if "://" in raw:
            u = _strip_userinfo(raw.rstrip("/"))
            for suffix in ("/chat/completions", "/messages"):
                if u.lower().endswith(suffix):
                    u = u[: -len(suffix)].rstrip("/")
            if u.lower().endswith("/v1"):
                u = u[:-3].rstrip("/")
            try:
                parts = urlsplit(u)
                scheme = (parts.scheme or "http").lower()
                host = (parts.hostname or "").lower()
                port = parts.port or (443 if scheme == "https" else 80)
                path = parts.path.rstrip("/")
                if host:
                    if ":" in host and not host.startswith("["):
                        host = f"[{host}]"
                    return f"{scheme}://{host}:{port}{path}"
            except ValueError:
                pass
            return u.lower()
        return raw.lower()
    p = (provider or "").strip().lower()
    m = (model or "").strip().lower()
    if p and m:
        return f"{p}:{m}"
    return p or m or "default"


async def _maybe_await(result: Any) -> None:
    if inspect.isawaitable(result):
        await result


class StreamScheduler:
    """Async per-endpoint stream concurrency scheduler with priority queuing
    and sticky KV ``slot_id`` affinity."""

    def __init__(self) -> None:
        self._pools: dict[str, _EndpointPool] = {}
        self._seq = itertools.count(1)

    def _get_pool(
        self,
        endpoint_key: str,
        *,
        max_streams: int,
        provider: str,
        label: str,
        model: str,
    ) -> _EndpointPool:
        key = normalize_endpoint_key(endpoint_key, provider=provider, model=model)
        cap = max(1, int(max_streams))
        pool = self._pools.get(key)
        if pool is None:
            self._evict_idle_pools_if_needed()
            pool = _EndpointPool(
                endpoint_key=key,
                max_streams=cap,
                provider=provider.strip(),
                label=label.strip(),
                model=model.strip(),
            )
            self._pools[key] = pool
        else:
            pool.max_streams = cap
            if provider.strip():
                pool.provider = provider.strip()
            if label.strip():
                pool.label = label.strip()
            if model.strip():
                pool.model = model.strip()
        pool.last_seq = next(self._seq)
        return pool

    def _evict_idle_pools_if_needed(self) -> None:
        if len(self._pools) < _MAX_POOLS:
            return
        idle = sorted(
            (
                (p.last_seq, k)
                for k, p in self._pools.items()
                if not p.active_slots and p.live_waiters == 0
            )
        )
        for _seq, key in idle[: max(1, len(self._pools) - _MAX_POOLS + 1)]:
            self._pools.pop(key, None)

    def _alloc_slot(self, pool: _EndpointPool, worker_name: str) -> int:
        """Pick a free slot in ``0..pool.max_streams-1``, honoring the
        worker's sticky preferred slot whenever it is currently free."""
        wname = (worker_name or "").strip()
        if wname:
            preferred = pool.preferred_slots.get(wname)
            if (
                preferred is not None
                and 0 <= preferred < pool.max_streams
                and preferred not in pool.active_slots
            ):
                # Refresh insertion order for LRU bound.
                pool.preferred_slots.pop(wname, None)
                pool.preferred_slots[wname] = preferred
                return preferred

        chosen: int | None = None
        for candidate in range(pool.max_streams):
            if candidate not in pool.active_slots:
                chosen = candidate
                break
        if chosen is None:
            # Defensive fallback when in-flight slots exceed a lowered cap.
            chosen = 0
            while chosen in pool.active_slots:
                chosen += 1

        if wname:
            pool.preferred_slots.pop(wname, None)
            pool.preferred_slots[wname] = chosen
            while len(pool.preferred_slots) > _MAX_PREFERRED_PER_POOL:
                pool.preferred_slots.pop(next(iter(pool.preferred_slots)))
        return chosen

    def _prune_waiters(self, pool: _EndpointPool) -> None:
        if len(pool.waiters) > max(16, pool.live_waiters * 4):
            pool.waiters = [w for w in pool.waiters if not w.cancelled and not w.granted]
            heapq.heapify(pool.waiters)

    def _dispatch_waiters(self, pool: _EndpointPool) -> None:
        """Grant freed capacity to the highest-priority live waiters."""
        while len(pool.active_slots) < pool.max_streams and pool.waiters:
            waiter = heapq.heappop(pool.waiters)
            if waiter.cancelled or waiter.granted:
                continue
            slot_id = self._alloc_slot(pool, waiter.worker_name)
            pool.active_slots.add(slot_id)
            waiter.slot_id = slot_id
            waiter.granted = True
            pool.live_waiters = max(0, pool.live_waiters - 1)
            waiter.event.set()
        self._prune_waiters(pool)

    def _release_slot(self, pool: _EndpointPool, slot_id: int) -> None:
        pool.active_slots.discard(slot_id)
        self._dispatch_waiters(pool)

    def set_max_streams(self, endpoint_key: str, max_streams: int) -> None:
        """Dynamically update *max_streams* on an existing endpoint pool and
        immediately wake queued waiters if capacity increased."""
        key = normalize_endpoint_key(endpoint_key)
        pool = self._pools.get(key)
        if pool is None:
            return
        pool.max_streams = max(1, int(max_streams))
        self._dispatch_waiters(pool)

    @asynccontextmanager
    async def acquire(
        self,
        endpoint_key: str,
        *,
        max_streams: int = 1,
        priority: int = PRIORITY_ACTIVE_DOER,
        worker_name: str = "",
        label: str = "",
        model: str = "",
        provider: str = "",
        on_queued: Callable[[int, int, int], Any] | None = None,
        on_acquired: Callable[[StreamLease], Any] | None = None,
    ) -> AsyncIterator[StreamLease]:
        """Acquire a stream slot on *endpoint_key*, queuing by ``(priority, seq)``
        when the endpoint is at *max_streams*.

        Always releases its slot on normal exit, raised exception, or task
        cancellation.
        """
        pool = self._get_pool(
            endpoint_key,
            max_streams=max_streams,
            provider=provider,
            label=label,
            model=model,
        )
        wname = (worker_name or "").strip()
        slot_id: int | None = None

        # Fast path: capacity available and nobody waiting ahead of us.
        if pool.live_waiters == 0 and len(pool.active_slots) < pool.max_streams:
            slot_id = self._alloc_slot(pool, wname)
            pool.active_slots.add(slot_id)
        else:
            waiter = _Waiter(
                priority=int(priority),
                seq=next(self._seq),
                worker_name=wname,
                event=asyncio.Event(),
            )
            heapq.heappush(pool.waiters, waiter)
            pool.live_waiters += 1
            # If max_streams just increased, dispatch strictly by priority so
            # higher-priority waiters wake before lower-priority arrivals.
            self._dispatch_waiters(pool)

            if not waiter.granted:
                try:
                    if on_queued is not None:
                        await _maybe_await(
                            on_queued(
                                len(pool.active_slots),
                                pool.max_streams,
                                pool.live_waiters,
                            )
                        )
                    if not waiter.granted:
                        await waiter.event.wait()
                except BaseException:
                    if waiter.granted and waiter.slot_id is not None:
                        # A slot was handed to us right before cancellation
                        # or callback failure — return it immediately so the
                        # next waiter in the heap wakes up.
                        self._release_slot(pool, waiter.slot_id)
                        waiter.granted = False
                        waiter.slot_id = None
                    elif not waiter.cancelled:
                        waiter.cancelled = True
                        pool.live_waiters = max(0, pool.live_waiters - 1)
                        self._prune_waiters(pool)
                    raise

            slot_id = waiter.slot_id
            assert slot_id is not None

        lease = StreamLease(
            endpoint_key=pool.endpoint_key,
            slot_id=slot_id,
            active=len(pool.active_slots),
            max_streams=pool.max_streams,
        )
        try:
            if on_acquired is not None:
                await _maybe_await(on_acquired(lease))
            yield lease
        finally:
            self._release_slot(pool, slot_id)

    def snapshot(self) -> list[dict[str, Any]]:
        """Return live per-endpoint pool telemetry for the Swarm UI Stream
        Gauge Strip."""
        rows: list[dict[str, Any]] = []
        for key in sorted(self._pools):
            pool = self._pools[key]
            rows.append(
                {
                    "endpoint_key": pool.endpoint_key,
                    "provider": pool.provider,
                    "label": pool.label,
                    "model": pool.model,
                    "active": len(pool.active_slots),
                    "max_streams": pool.max_streams,
                    "queued": pool.live_waiters,
                }
            )
        return rows


_SCHEDULER: StreamScheduler | None = None


def get_stream_scheduler() -> StreamScheduler:
    """Return the process-wide :class:`StreamScheduler` singleton."""
    global _SCHEDULER
    if _SCHEDULER is None:
        _SCHEDULER = StreamScheduler()
    return _SCHEDULER


def reset_stream_scheduler_for_tests() -> None:
    """Reset the module-level :class:`StreamScheduler` singleton for tests."""
    global _SCHEDULER
    _SCHEDULER = None


__all__ = [
    "PRIORITY_ACTIVE_DOER",
    "PRIORITY_BACKGROUND",
    "PRIORITY_LEAD",
    "PRIORITY_NEW_DOER",
    "PRIORITY_REVIEWER",
    "StreamLease",
    "StreamScheduler",
    "get_stream_scheduler",
    "normalize_endpoint_key",
    "reset_stream_scheduler_for_tests",
]
