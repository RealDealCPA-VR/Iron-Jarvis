"""Fleet sampler — hybrid-cadence polling + honest rate derivation.

Prometheus/Ollama expose COUNTERS and GAUGES; a dashboard wants *rates* ("142
tok/s"). Turning one into the other is where telemetry code usually starts
lying, so the two rules here are absolute:

* **A rate we cannot compute is ``None``, never ``0``.** No previous sample, a
  zero-length window, a server restart, a counter that vanished — every one of
  those is *unknown*, and unknown renders as "—" not as "0 tok/s". A fabricated
  zero during a vLLM restart looks exactly like an idle GPU, which is the class
  of lie CLAUDE.md forbids ("honest errors ALWAYS beat fabricated output").
* **Counters are never clamped.** No ``abs()``, no ``max(0, …)``. If a counter
  went backwards the server restarted; we say so (``counter_reset``) and emit
  ``None`` rather than a 0 or an enormous spike.

:func:`derive` is a pure module-level function (trivially testable with no
sampler at all). :class:`FleetSampler` is the loop around it:

* **Hybrid cadence** — a background loop samples every ``interval_idle`` (30s).
  ``touch()`` (called by ``GET /fleet``) leases ``interval_active`` (2s) for
  ``lease`` seconds, so the fleet page is live while someone is watching it and
  cheap when nobody is.
* **Per-node backoff** — after 3 consecutive failures a node backs off
  30s → 2min → 10min until one success resets it, and failures log at DEBUG.
  The user is frequently OFF the fleet's Tailscale network; that must cost one
  quiet line, not an error-spam loop. Backoff is per-node, so a dead node never
  delays a healthy one.
* **Bounded history** — per-node ring of ``(t, NodeMetrics)`` trimmed to 30
  minutes, IN MEMORY ONLY, never persisted. ``core/config.py`` (the
  ``event_retention_days`` note) records that unbounded EventRecord growth is
  what forced retention limits on this project; 2s telemetry is that same
  failure re-run 15× faster, so it is capped by time *and* by point count.
* **Never on the event loop** — probes run in threads with a per-node deadline,
  concurrently, so one hung node cannot stall the cycle or the daemon.

``clock`` and ``probe`` are injectable so the tests are deterministic: no
sleeps, no network.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Iterable

from ..core.logging import get_logger
from .models import FleetNode, NodeMetrics, NodeRates, NodeSnapshot
from .probes import MetricsMemo, normalize_root, probe_node
from .upstreams import NOT_A_PROXY, NOT_A_PROXY_TTL_S, ROUTES_TTL_S, RouteTable

log = get_logger("fleet.sampler")

#: One point of per-node history: (logical clock seconds, metrics as read).
MetricPoint = tuple[float, NodeMetrics]

#: The monotonic counters we difference. Everything else on NodeMetrics is a
#: GAUGE (requests_running/waiting, kv_cache_usage) and is read straight off the
#: current sample — differencing a gauge is meaningless.
_COUNTERS = (
    "generation_tokens_total",
    "prompt_tokens_total",
    "prefix_cache_queries_total",
    "prefix_cache_hits_total",
)

#: History retention: 30 minutes of wall time (not a point count — the cadence
#: switches between 2s and 30s, so a fixed count would mean anywhere from 30
#: minutes to 7 hours of history).
_HISTORY_SECONDS = 30 * 60.0

#: Hard backstop on points per node. Time-trimming alone is unbounded if a
#: caller hammers sample_once() faster than the clock advances; 2s telemetry for
#: 30 minutes is ~900 points, so this only ever fires on abuse.
_MAX_HISTORY_POINTS = 2000

#: Consecutive failures before a node starts backing off.
_FAIL_THRESHOLD = 3

#: Backoff ladder applied at failure 3, 4, 5+ (seconds). The last step repeats.
_BACKOFF_STEPS = (30.0, 120.0, 600.0)

#: Per-node probe deadline (seconds). ``probes._get`` bounds each request
#: (``GET_TOTAL_S``) and a probe asks nothing new after ``PROBE_TOTAL_S``
#: (v1.516.0); this bounds how long the cycle WAITS for a node.
_NODE_TIMEOUT = 10.0

#: v1.333.0 (D6): the cadence sleep used to wake every 0.25 s to re-read the
#: interval (~345,000 wakeups a day while nobody watched the fleet). It now
#: sleeps the whole interval on two events: ``stop`` and a ``touch()`` that
#: starts a watch (``_wake``), which re-reads the interval at once.

#: What is left of an interval below this counts as elapsed. Windows' monotonic
#: clock ticks every 15.6 ms and asyncio fires a timer up to one tick EARLY, so
#: a wait for the last few ms of an interval returned before the clock moved and
#: the sleep spun on it until the next tick.
_CLOCK_SLACK_S = 0.02

#: v1.329.0: the reason a configured node that no probe has looked at yet
#: carries in place of metrics. Plain words; the page shows it as written.
NOT_CHECKED_REASON = "Not checked yet."


def not_checked_snapshot(node: FleetNode) -> NodeSnapshot:
    """What a configured but never-probed node honestly is (v1.329.0).

    Status ``unknown``, evidence ``none``, no metrics, no rates, no models and
    ``sampled_at`` 0: nothing here was observed, so nothing here claims to be.
    It exists so a node the user just saved is LISTED at once (Settings showed
    no saved endpoint until the sampler had sampled it) without inventing an
    ``online`` or a zero. It never touches the registry's reachability cache,
    so the router still reads such a node as unknown, never as healthy.
    """
    return NodeSnapshot(
        node=node,
        status="unknown",
        evidence="none",
        metrics=None,
        rates=None,
        metrics_supported=False,
        metrics_reason=NOT_CHECKED_REASON,
    )


def derive(prev: MetricPoint | None, cur: MetricPoint | None) -> NodeRates:
    """Derive per-second rates from two metric samples.

    ``prev``/``cur`` are ``(t_monotonic, NodeMetrics)`` or None. Returns rates
    that are **None wherever the truth is unknown**:

    * no ``prev`` (first sample ever) or ``dt <= 0`` → everything None, and
      never a ZeroDivisionError;
    * any counter lower than last time → the server restarted:
      ``counter_reset=True`` and ALL counter-derived rates None. Not clamped to
      0, not ``abs()``-ed, not spiked;
    * a counter present before and absent now → None (*unknown*, NOT a reset —
      a scrape that dropped a series says nothing about a restart);
    * ``prefix_cache_hit_rate`` only when the query delta is > 0, since a window
      with no queries has an UNKNOWN hit rate, not a 0% one.

    ``window_seconds`` is set on every computable result so the client reads the
    real window instead of assuming the cadence (which switches 2s/30s).
    """
    if cur is None or prev is None:
        return NodeRates()
    t_prev, m_prev = prev
    t_cur, m_cur = cur
    dt = t_cur - t_prev
    if dt <= 0:
        # Same instant (or a clock that went backwards): no window, no rates.
        return NodeRates()

    # Delta per counter: None means "unknown for this window" (missing on
    # either side); a reset on ANY counter invalidates them all.
    deltas: dict[str, float | None] = {}
    reset = False
    for name in _COUNTERS:
        before = getattr(m_prev, name, None)
        after = getattr(m_cur, name, None)
        if before is None or after is None:
            deltas[name] = None
            continue
        if after < before:
            reset = True
        deltas[name] = after - before

    if reset:
        # The window spans a restart, so every counter-derived number would be
        # a fiction. Report the window and the reset; report no rates.
        return NodeRates(window_seconds=dt, counter_reset=True)

    gen = deltas["generation_tokens_total"]
    prompt = deltas["prompt_tokens_total"]
    queries = deltas["prefix_cache_queries_total"]
    hits = deltas["prefix_cache_hits_total"]

    hit_rate: float | None = None
    if queries is not None and hits is not None and queries > 0:
        hit_rate = hits / queries

    return NodeRates(
        window_seconds=dt,
        generation_tps=None if gen is None else gen / dt,
        prompt_tps=None if prompt is None else prompt / dt,
        prefix_cache_hit_rate=hit_rate,
        counter_reset=False,
    )


@dataclass
class _Failure:
    """Per-node consecutive-failure state driving the backoff ladder."""

    count: int = 0
    #: Logical clock time before which the node is not probed again.
    next_at: float = 0.0


@dataclass
class _NodeState:
    """Everything the sampler holds per node (all in memory, never persisted)."""

    snapshot: NodeSnapshot | None = None
    history: Deque[MetricPoint] = field(
        default_factory=lambda: deque(maxlen=_MAX_HISTORY_POINTS)
    )
    failure: _Failure = field(default_factory=_Failure)


class FleetSampler:
    """Hybrid-cadence fleet poller with per-node backoff and bounded history."""

    def __init__(
        self,
        registry: Any,
        *,
        interval_idle: float = 30.0,
        interval_active: float = 2.0,
        lease: float = 45.0,
        clock: Callable[[], float] = time.monotonic,
        probe: Callable[..., tuple[NodeSnapshot, list[FleetNode]]] = probe_node,
        node_timeout: float = _NODE_TIMEOUT,
        on_tick: Callable[[bool, BaseException | None], None] | None = None,
        route_reader: Callable[[FleetNode], Any] | None = None,
    ) -> None:
        self.registry = registry
        #: v1.362.0: reads a model proxy's routing table (``upstreams.
        #: read_routes``) so the local-only lock can tell a name the proxy
        #: sends to the cloud from one it serves on the user's network.
        #: Injected, and None by default, so a sampler built in a test with a
        #: fake probe never makes a real request.
        self._route_reader = route_reader
        #: node id -> logical time its routing table is next read.
        self._routes_due: dict[str, float] = {}
        #: v1.229.0: loop-health seam. Called ``(True, None)`` after a cycle
        #: that ran to completion and ``(False, exc)`` after one that raised —
        #: the daemon used to mark ``fleet`` healthy when it ARMED the loop,
        #: so a sampler whose every cycle blew up read ok forever. Node
        #: reachability is NOT this signal (an offline node is a normal
        #: snapshot); this is whether the loop itself is doing its job.
        self._on_tick = on_tick
        self.interval_idle = float(interval_idle)
        self.interval_active = float(interval_active)
        self.lease = float(lease)
        self.node_timeout = float(node_timeout)
        #: LOGICAL time source (rates, lease, retention, backoff). Real waits
        #: use time.monotonic() directly — an injected test clock does not tick.
        self._clock = clock
        #: The gateway-key review: a proxy's settled ``/metrics`` answer (there,
        #: not there, behind other auth) is not asked again for
        #: ``probes.METRICS_TTL_S`` (on the LOGICAL clock) — it only feeds a
        #: sentence. Handed to the default probe only — an injected test probe
        #: is called exactly as before. Forgotten on a forced pass and on a
        #: Re-detect (:meth:`forget_metrics`).
        self._metrics_memo = MetricsMemo(clock=clock)
        if probe is probe_node:
            probe = functools.partial(probe_node, metrics_memo=self._metrics_memo)
        self._probe = probe
        self._state: dict[str, _NodeState] = {}
        #: sample_once() runs in FastAPI's threadpool while _loop() runs on the
        #: event loop, so both can record into _state at once. Without this the
        #: two could interleave history appends out of order, which derive()
        #: would (honestly) report as an unknown window — correct, but avoidable.
        #: Only ever held around non-awaiting bookkeeping.
        self._lock = threading.RLock()
        #: Logical time of the last touch(); None = never viewed.
        self._touched_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        #: Set by a touch() that starts a watch, so an idle sleep re-reads the
        #: interval at once (v1.333.0). Set on the loop that runs ``_loop``.
        self._wake = asyncio.Event()
        self._loop_ref: asyncio.AbstractEventLoop | None = None

    # -- cadence / lease ---------------------------------------------------
    def touch(self) -> None:
        """Mark the fleet as being watched — leases the active (2s) cadence.

        Called from FastAPI's threadpool (``GET /fleet``), so the sleeping loop
        is woken on its own loop, and only when this touch STARTS a watch: a
        touch during an active lease changes nothing the sleep is waiting on."""
        was_active = self._active()
        self._touched_at = self._clock()
        if not was_active:
            loop = self._loop_ref
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(self._wake.set)
                except RuntimeError:  # the loop has closed; nothing is sleeping
                    pass

    def _active(self) -> bool:
        if self._touched_at is None:
            return False
        return (self._clock() - self._touched_at) < self.lease

    def _current_interval(self) -> float:
        return self.interval_active if self._active() else self.interval_idle

    def status(self) -> dict[str, Any]:
        """Cadence state for the route: active, current interval, lease left."""
        active = self._active()
        expires_in = 0.0
        if active and self._touched_at is not None:
            expires_in = max(0.0, self._touched_at + self.lease - self._clock())
        return {
            "active": active,
            "interval": self.interval_active if active else self.interval_idle,
            "lease_expires_in": expires_in,
        }

    # -- reads -------------------------------------------------------------
    def latest(self, node_id: str) -> NodeSnapshot | None:
        """The most recent snapshot for a node, or None if never sampled.

        None means "we have not looked yet" — the caller must render that as
        unknown, never as an idle/zeroed node.
        """
        with self._lock:
            st = self._state.get(node_id)
            return st.snapshot if st else None

    def listing(self) -> list[tuple[NodeSnapshot, bool]]:
        """Every enabled node in registry order, with whether it was checked.

        A node no probe has looked at yet is LISTED (v1.329.0) as
        :func:`not_checked_snapshot` with ``False`` beside it: a node the user
        just saved used to be absent from ``GET /fleet`` until the sampler's
        next pass (and forever when the loop was not running), so Settings
        listed no saved endpoint right after saving. Listed, never invented:
        the stand-in has no metrics, no ``online`` and no reachability write.

        The node record is re-attached from the REGISTRY, not served from the
        snapshot (v1.102.1). A snapshot is *observation*; the node is *config*
        (``models.py``: "nothing here is measured"). Freezing config into the
        observation meant a rename saved correctly and then never appeared —
        the sampler kept handing back the label it captured when it last
        probed, so editing a node looked like a no-op until the next restart.
        Observation still comes from the snapshot; identity always comes from
        the registry.
        """
        out: list[tuple[NodeSnapshot, bool]] = []
        for node in self._nodes():
            if getattr(node, "source", "") == "peer":
                # Next leaps 42-a: a server a paired computer shares reads as
                # its pairing's last ask says, now (never a request; whether
                # or not this loop runs).
                reading = getattr(self.registry, "peer_snapshot", None)
                if callable(reading):
                    try:
                        out.append((reading(node), True))
                        continue
                    except Exception:  # noqa: BLE001 — listed as not checked instead
                        pass
            snap = self.latest(node.id)
            if snap is None:
                out.append((not_checked_snapshot(node), False))
                continue
            if getattr(snap, "node", None) is not node:
                try:
                    snap = snap.model_copy(update={"node": node})
                except Exception:  # noqa: BLE001 — stale label beats no snapshot
                    pass
            out.append((snap, True))
        return out

    def snapshots(self) -> list[NodeSnapshot]:
        """Latest snapshot per node, in registry order; a node not checked yet
        is its honest stand-in (see :meth:`listing`)."""
        return [snap for snap, _checked in self.listing()]

    def record(
        self, node: FleetNode, snapshot: NodeSnapshot, children: list[FleetNode] | None = None
    ) -> None:
        """Keep a probe the CALLER already ran as this node's latest reading.

        ``POST /fleet/nodes`` probes the node it saves once; handing that real
        reading here means the new node fills in at once instead of reading
        "not checked yet" until the loop's next pass. Same bookkeeping as a
        cycle (rates, backoff, the reachability cache), so a probe that found
        the node offline counts exactly as a cycle that found it offline.
        """
        self._record_result(node, snapshot, list(children or []))

    def forget(self, node_ids: Iterable[str]) -> int:
        """Drop everything held for these nodes: the last reading, the metric
        history and the backoff (v1.330.0). Returns how many were held.

        For a removed node: a node re-added under the same id (a proxy's
        models come back with the same ids) starts from "not checked yet"
        instead of an old reading and an old backoff, and the per-node state
        does not grow forever. Under the sampler's lock, like every other
        write to that state.
        """
        dropped = 0
        with self._lock:
            for node_id in node_ids:
                self._routes_due.pop(node_id, None)  # a re-added proxy is read at once
                if self._state.pop(node_id, None) is not None:
                    dropped += 1
        return dropped

    def series(self, node_id: str, limit: int | None = None) -> list[MetricPoint]:
        """Bounded metric history for a node, oldest → newest (a copy)."""
        with self._lock:
            st = self._state.get(node_id)
            if st is None:
                return []
            points = list(st.history)
        if limit is not None and limit >= 0:
            points = points[-limit:] if limit else []
        return points

    # -- sampling ----------------------------------------------------------
    def sample_once(self, *, force: bool = False) -> list[NodeSnapshot]:
        """Probe every due node once, synchronously. The route refresh path.

        Probes run concurrently in a thread pool with a shared deadline, and the
        pool is abandoned (``wait=False``) rather than joined, so a hung node
        delays nothing. Returns the resulting snapshots.

        ``force=True`` ignores the backoff ladder — use it for an explicit user
        refresh. Someone who just fixed a node's bind address and pressed
        Refresh must not be told nothing happened because the node is serving a
        10-minute penalty; the button has to mean what it says.
        """
        due = self._nodes() if force else self._due_nodes()
        if not due:
            return self.snapshots()
        if force:
            # The user asked: a remembered "/metrics is not there" is asked again.
            for node in due:
                self.forget_metrics(node)

        pool = ThreadPoolExecutor(
            max_workers=min(8, len(due)), thread_name_prefix="fleet-probe"
        )
        try:
            futures = [(node, pool.submit(self._probe_one, node)) for node in due]
            # Real-time deadline: the injected logical clock does not advance on
            # its own, so it cannot bound a real wait.
            deadline = time.monotonic() + self.node_timeout
            for node, fut in futures:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    snapshot, children = fut.result(timeout=remaining)
                except FutureTimeout:
                    self._record_failure(node, "probe timed out")
                except Exception as exc:  # noqa: BLE001 — one node never breaks the cycle
                    self._record_failure(node, str(exc))
                else:
                    self._record_result(node, snapshot, children)
            # v1.362.0: then each proxy's routing table, under the same deadline.
            reads = [pool.submit(self._read_routes_one, n) for n in self._route_nodes(due)]
            for fut in reads:
                try:
                    fut.result(timeout=max(0.0, deadline - time.monotonic()))
                except Exception:  # noqa: BLE001 — a table read is best-effort
                    log.debug("fleet sampler: routing table read failed", exc_info=True)
        finally:
            # Never join: a wedged probe thread must not hold up the caller. It
            # dies on its own (probes carry their own request timeouts).
            pool.shutdown(wait=False)
        return self.snapshots()

    async def _sample_all_async(self) -> None:
        """One cycle on the loop: probe all due nodes concurrently, off-loop."""
        due = self._due_nodes()
        if not due:
            return
        results = await asyncio.gather(
            *(self._probe_async(node) for node in due), return_exceptions=True
        )
        for node, result in zip(due, results):
            if isinstance(result, BaseException):
                # gather(return_exceptions=True) also captures CancelledError —
                # re-raise so stop() cancels the loop cleanly.
                if isinstance(result, asyncio.CancelledError):
                    raise result
                self._record_failure(node, str(result))
                continue
            snapshot, children = result
            self._record_result(node, snapshot, children)
        await self._read_routes_async(due)

    async def _read_routes_async(self, probed: list[FleetNode]) -> None:
        """v1.362.0: read the routing table of each proxy this cycle reached,
        off the loop, each under the per-node deadline. A failed read changes
        nothing (the registry keeps the last table)."""
        nodes = self._route_nodes(probed)
        if not nodes:
            return
        results = await asyncio.gather(
            *(
                asyncio.wait_for(asyncio.to_thread(self._read_routes_one, n), timeout=self.node_timeout)
                for n in nodes
            ),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result

    def _route_nodes(self, probed: list[FleetNode]) -> list[FleetNode]:
        """The probed nodes whose routing table is due: top-level (a proxy's
        own backends are never asked), with an address, ONLINE this cycle (a
        dead node is not asked twice), and past their next-read time."""
        if self._route_reader is None:
            return []
        now = self._clock()
        out: list[FleetNode] = []
        for node in probed:
            if getattr(node, "parent_id", None) or not getattr(node, "base_url", ""):
                continue
            if getattr(node, "source", "") == "peer":
                continue  # next leaps 42-a: never asked from here
            with self._lock:
                st = self._state.get(node.id)
                online = st is not None and st.snapshot is not None and st.snapshot.status == "online"
                due_at = self._routes_due.get(node.id, 0.0)
                if not online or now < due_at:
                    continue
                # Claimed before the read, so an overlapping pass (a Refresh
                # while the loop runs) does not read the same table twice.
                self._routes_due[node.id] = now + ROUTES_TTL_S
            out.append(node)
        return out

    def _read_routes_one(self, node: FleetNode) -> None:
        """Read one node's routing table and hand it to the registry. Runs in
        a worker thread — never on the loop."""
        reader = self._route_reader
        if reader is None:
            return
        result = reader(node)
        if result == NOT_A_PROXY:
            with self._lock:
                self._routes_due[node.id] = self._clock() + NOT_A_PROXY_TTL_S
        setter = getattr(self.registry, "set_routes", None)
        if callable(setter) and (isinstance(result, RouteTable) or isinstance(result, str)):
            setter(node.id, result)

    async def _probe_async(
        self, node: FleetNode
    ) -> tuple[NodeSnapshot, list[FleetNode]]:
        """Probe one node in a worker thread under a per-node deadline."""
        return await asyncio.wait_for(
            asyncio.to_thread(self._probe_one, node), timeout=self.node_timeout
        )

    def _probe_one(self, node: FleetNode) -> tuple[NodeSnapshot, list[FleetNode]]:
        """Call the injected probe. Runs in a worker thread — never on the loop.

        THE GATEWAY-KEY FIX: the probe carries the node's saved key
        (``registry.headers_for`` — ``fleet/endpoint_auth``). This pass runs
        every 30 s (2 s while the Fleet page is open) and used to ask a keyed
        LiteLLM gateway with no ``Authorization`` at all; every answer was a
        401, the node read offline, and its routing table (read only for an
        online node) was never refreshed. Headers are passed only when there
        are some, so a keyless node and an injected test probe see the same
        call as before.

        Next leaps 42-a: a server a PAIRED computer shares is never asked
        from here (its computer answers for it when the pairing syncs):
        its reading is the registry's, with no request."""
        if getattr(node, "source", "") == "peer":
            reading = getattr(self.registry, "peer_snapshot", None)
            if callable(reading):
                return reading(node), []
        headers: dict[str, str] = {}
        lookup = getattr(self.registry, "headers_for", None)
        if callable(lookup):
            try:
                headers = dict(lookup(node) or {})
            except Exception:  # noqa: BLE001 — no key: probe as before
                headers = {}
        if headers:
            return self._probe(node, headers=headers)
        return self._probe(node)

    def forget_metrics(self, node: FleetNode | None = None) -> None:
        """Ask *node*'s ``/metrics`` again on its next pass (every node when
        None) — a forced Refresh and a Re-detect, so a user who just turned
        metrics on is never told "not enabled" from memory."""
        if node is None:
            self._metrics_memo.forget()
            return
        root = normalize_root(getattr(node, "base_url", "") or "")
        if root:
            self._metrics_memo.forget(root)

    # -- bookkeeping -------------------------------------------------------
    def _nodes(self) -> list[FleetNode]:
        """Enabled nodes from the registry; a registry blip yields none, not a
        crashed cycle."""
        try:
            return [n for n in self.registry.nodes() if getattr(n, "enabled", True)]
        except Exception:  # noqa: BLE001 — a bad registry read never kills the loop
            log.debug("fleet sampler: registry read failed", exc_info=True)
            return []

    def _due_nodes(self) -> list[FleetNode]:
        """Enabled nodes not currently serving a backoff penalty."""
        now = self._clock()
        due: list[FleetNode] = []
        for node in self._nodes():
            with self._lock:
                st = self._state.get(node.id)
                backing_off = st is not None and now < st.failure.next_at
            if backing_off:
                continue  # skipping it delays no one else
            due.append(node)
        return due

    def _state_for(self, node_id: str) -> _NodeState:
        st = self._state.get(node_id)
        if st is None:
            st = _NodeState()
            self._state[node_id] = st
        return st

    def _record_failure(self, node: FleetNode, reason: str) -> None:
        """Count a failure, arm the backoff ladder, and DEMOTE the snapshot.

        DEBUG only: the user is regularly off the fleet's network and that is
        not an error condition.

        The demotion is the honesty-critical half. This path runs when the probe
        RAISED (timeout / transport blow-up) rather than returning an offline
        snapshot, and simply keeping the previous one meant a node that died
        mid-session went on rendering ``online`` with its last-good tokens/sec
        forever — a live number that is not live, which is the exact lie this
        feature exists to avoid. So the retained snapshot keeps what is still
        TRUE (which models the node had) and drops what is now UNKNOWN (metrics,
        rates), flips to ``offline``, and carries the reason. ``sampled_at`` is
        deliberately NOT bumped: the UI shows the reading's real age.
        """
        now = self._clock()
        with self._lock:
            st = self._state_for(node.id)
            st.failure.count += 1
            if st.failure.count >= _FAIL_THRESHOLD:
                step = min(st.failure.count - _FAIL_THRESHOLD, len(_BACKOFF_STEPS) - 1)
                st.failure.next_at = now + _BACKOFF_STEPS[step]
            count = st.failure.count
            prev = st.snapshot
            if prev is not None:
                st.snapshot = prev.model_copy(
                    update={
                        "status": "not-probeable" if node.parent_id else "offline",
                        "metrics": None,
                        "rates": None,
                        "error": reason or "unreachable",
                    }
                )
        log.debug(
            "fleet sampler: node %s failed (%d consecutive): %s", node.id, count, reason
        )
        # The router reads this cache on the hot path — a node we just failed to
        # reach must stop reporting itself available (previously only the
        # success path updated it, so a dead node stayed "available" forever).
        setter = getattr(self.registry, "set_reachable", None)
        if callable(setter):
            try:
                setter(node.id, False)
            except Exception:  # noqa: BLE001 — a cache write never breaks a cycle
                log.debug("fleet sampler: set_reachable failed", exc_info=True)

    def _record_result(
        self, node: FleetNode, snapshot: NodeSnapshot, children: list[FleetNode]
    ) -> None:
        """Store a snapshot, derive its rates, and update the backoff ladder.

        ``probe_node`` does NOT raise for an unreachable host — it returns an
        ``offline`` (direct node) or ``not-probeable`` (topology child)
        snapshot. So backoff keys off the STATUS, not off an exception: any
        status other than ``online`` means we got no readable data and paid a
        full connection attempt for it, which is exactly what the ladder exists
        to stop repeating. The snapshot is stored either way — an offline node
        must still show its error and bind hint, just not be re-hammered.
        """
        now = self._clock()
        readable = getattr(snapshot, "status", "") == "online"
        if not readable:
            self._record_failure(node, snapshot.error or snapshot.status or "unreadable")

        with self._lock:
            st = self._state_for(node.id)
            if readable:
                st.failure.count = 0
                st.failure.next_at = 0.0

            # Rates are derived against the previous point BEFORE appending, and
            # only when this sample actually carried metrics. No metrics = no
            # rates (Ollama has no /metrics at all — that is None, not zero).
            # Engines that report instantaneous rates on /health (e.g.
            # TensorFold) keep those rates for any field counter-differencing
            # left as None — never overriding a counter reset.
            metrics = getattr(snapshot, "metrics", None)
            if metrics is not None:
                probe_rates = getattr(snapshot, "rates", None)
                prev = st.history[-1] if st.history else None
                point: MetricPoint = (now, metrics)
                derived = derive(prev, point)
                if not derived.counter_reset and probe_rates is not None:
                    derived = NodeRates(
                        window_seconds=derived.window_seconds,
                        generation_tps=(
                            derived.generation_tps
                            if derived.generation_tps is not None
                            else getattr(probe_rates, "generation_tps", None)
                        ),
                        prompt_tps=(
                            derived.prompt_tps
                            if derived.prompt_tps is not None
                            else getattr(probe_rates, "prompt_tps", None)
                        ),
                        prefix_cache_hit_rate=(
                            derived.prefix_cache_hit_rate
                            if derived.prefix_cache_hit_rate is not None
                            else getattr(probe_rates, "prefix_cache_hit_rate", None)
                        ),
                        counter_reset=False,
                    )
                snapshot.rates = derived
                st.history.append(point)
                self._trim(st.history, now)

            snapshot.sampled_at = now
            st.snapshot = snapshot

        # Registry calls stay OUTSIDE the lock: they can persist to disk, and
        # holding a lock across that would stall every reader of the fleet page.
        if children:
            try:
                self.registry.absorb_children(node.id, children)
            except Exception:  # noqa: BLE001 — topology discovery is best-effort
                log.debug("fleet sampler: absorb_children failed", exc_info=True)

        # Cache reachability for the router (reachable() must never do network).
        setter = getattr(self.registry, "set_reachable", None)
        if callable(setter):
            try:
                setter(node.id, readable)
            except Exception:  # noqa: BLE001 — a cache write never breaks a cycle
                log.debug("fleet sampler: set_reachable failed", exc_info=True)

    @staticmethod
    def _trim(history: Deque[MetricPoint], now: float) -> None:
        """Drop points older than the 30-minute window (the deque's maxlen is
        only the abuse backstop)."""
        cutoff = now - _HISTORY_SECONDS
        while history and history[0][0] < cutoff:
            history.popleft()

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        """Start the background loop. Idempotent."""
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._loop_ref = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._loop(), name="fleet-sampler")

    async def stop(self) -> None:
        """Stop the loop and await its exit. Idempotent, leaves no pending task."""
        task, self._task = self._task, None
        self._stop.set()
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:  # pragma: no cover - expected on cancel
            pass
        except Exception:  # noqa: BLE001 — shutdown never raises
            log.debug("fleet sampler: loop exited with an error", exc_info=True)

    def _report(self, ok: bool, exc: BaseException | None = None) -> None:
        """Hand the cycle's outcome to ``on_tick``; a reporter that raises
        must not take the loop down with it."""
        if self._on_tick is None:
            return
        try:
            self._on_tick(ok, exc)
        except Exception:  # noqa: BLE001 — health bookkeeping never kills a cycle
            log.debug("fleet sampler: on_tick raised", exc_info=True)

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._sample_all_async()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a cycle must never kill the daemon
                log.debug("fleet sampler: cycle failed", exc_info=True)
                self._report(False, exc)
            else:
                self._report(True)
            await self._sleep_cadence()

    async def _sleep_cadence(self) -> None:
        """Sleep the current interval, re-reading it so a touch() mid-idle-sleep
        switches to the active cadence without waiting out the full 30s.

        One wait per interval (v1.333.0): the sleep ends early only on stop or
        on a touch() that started a watch, never on a polling slice."""
        started = time.monotonic()
        while not self._stop.is_set():
            remaining = self._current_interval() - (time.monotonic() - started)
            if remaining <= _CLOCK_SLACK_S:
                # Every cycle still yields the loop once: a cycle with nothing
                # to probe awaits nothing, and an interval under the slack
                # would otherwise spin without ever letting the loop run.
                await asyncio.sleep(0)
                return
            self._wake.clear()
            await self._wait_for_wake(remaining)

    async def _wait_for_wake(self, timeout: float) -> None:
        """Wait up to *timeout* s for stop or a watch-starting touch()."""
        stop = asyncio.ensure_future(self._stop.wait())
        wake = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({stop, wake}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.cancel()
            wake.cancel()
