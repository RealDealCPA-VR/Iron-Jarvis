"""The fleet node registry — which endpoints exist, and which are routable.

Two ideas carry this module:

**Seeds are derived, never copied.** The two long-standing config slots
(``ollama_base_url`` / ``custom_base_url``) are rendered as fleet nodes on every
read instead of being duplicated into ``fleet_nodes``. So the config keys stay
the single source of truth, a ``PUT /settings`` change shows up in the fleet
with no sync code and no drift, and the page is populated on first open with
zero setup.

**Topology children are never routable.** A proxy's backends are already
reachable through the proxy's own alias; registering them again as providers
would show the same GPU twice in every picker under two different names. They
exist in the registry for observability only.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable

from ..core.config import persist_config_values
from ..core.logging import get_logger
from .adapter import FleetAdapter, adapter_for  # noqa: F401 — FleetAdapter re-exported
from .models import (
    MAX_STREAMS_MAX,
    MAX_STREAMS_MIN,
    NODE_PROTOCOLS,
    FleetNode,
    NodeSnapshot,
)
from .probes import normalize_root
from .upstreams import NOT_A_PROXY, PLACE_CLOUD, UNREAD, RouteTable

log = get_logger("fleet.registry")

#: The file under the home that keeps each proxy's last routing table
#: (v1.362.0), so a restart answers "where does this name go" from the last
#: read instead of from the address alone until the sampler's first pass.
ROUTES_FILE = "fleet-routes.json"

#: Node ids become provider names (``fleet-<id>``), and provider names cannot
#: contain a colon — ``providers/routing.py::parse_pm`` partitions on the first
#: one, so "fleet-a:b" would parse as provider "fleet-a" + model "b".
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")

_PROVIDER_PREFIX = "fleet-"

#: Next leaps 42-a: the id of a model server a PAIRED computer shares
#: (``peers/model_relay.peer_node_id``): "peer-" and ten hex digits. Kept for
#: those: ``FleetRegistry.add`` refuses it for a server saved here.
PEER_NODE_RX = re.compile(r"^peer-[0-9a-f]{10}$")

#: Next leaps 42-a review round 4: in an error a paired computer passes on
#: from its model server, where its own sentence ends and the server's words
#: begin. Its sentence is the chat's headline; the server's words go to the
#: detail and the hover only (``peers/model_relay``, ``router._peer_said``).
PEER_SAID_LEAD = " It said: "

#: Next leaps 43-c (review): every read-change-write of the saved servers
#: (``add``, ``update``, ``remove``, ``set_kind_if``) holds this, so a kind
#: found in the background is written only to the server it was read from
#: (its address unchanged, its kind still the one that was asked again).
_WRITE_LOCK = threading.RLock()


def provider_name(node_id: str) -> str:
    return f"{_PROVIDER_PREFIX}{node_id}"


def is_peer_provider(provider: str) -> bool:
    """Is ``provider`` (``fleet-<id>``) a model server a paired computer
    shares (next leaps 42-a)? By its reserved id shape. Never raises."""
    p = str(provider or "").strip().lower()
    return p.startswith(_PROVIDER_PREFIX) and bool(PEER_NODE_RX.match(p[len(_PROVIDER_PREFIX):]))


def may_pick_by_itself(provider: str) -> bool:
    """THE rule for every list Iron Jarvis picks a model from with no person
    naming one (next leaps 42-a review round 5): a stand-in, a failover, a
    replacement default, a starter team's ticked rows, "try it on two
    models", "the local model", a background job's local-first pick. A
    model a PAIRED computer shares is never on such a list: work goes to
    another computer only when a person picked that model by name (the model
    menu, a chat's or a session's own model, a default they set, a card that
    names it). ``tests/test_next_leaps_42a_peer_models`` fails when a new
    list of providers forgets to ask. Never raises."""
    return not is_peer_provider(provider)


#: How many paired computers' server names are kept after they go (below).
PEER_NAMES_MAX = 64


def _check_protocol(value: object) -> None:
    """Refuse a protocol this build cannot speak (v1.329.0), in one sentence."""
    if value not in NODE_PROTOCOLS:
        raise ValueError("protocol must be openai or anthropic")


#: Safe default stream concurrency when neither config nor server probes state a cap.
DEFAULT_LOCAL_MAX_STREAMS = 1
DEFAULT_CLOUD_MAX_STREAMS = 4

#: Bounds on ``FleetNode.model_streams`` to keep config.toml bounded and safe.
MAX_MODEL_STREAMS_ENTRIES = 64
MAX_MODEL_STREAM_KEY_LEN = 200

#: Live backpressure thresholds on Prometheus/telemetry gauges.
KV_PRESSURE_HIGH = 0.85
KV_PRESSURE_CRITICAL = 0.95


def validate_max_streams(value: Any) -> int | None:
    """Validate optional ``max_streams`` (``None`` or whole number in ``1..128``).
    Rejects booleans, floats, strings, and out-of-range values with a plain
    sentence."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"Max parallel streams must be a whole number from {MAX_STREAMS_MIN} to {MAX_STREAMS_MAX}."
        )
    if not (MAX_STREAMS_MIN <= value <= MAX_STREAMS_MAX):
        raise ValueError(
            f"Max parallel streams must be a whole number from {MAX_STREAMS_MIN} to {MAX_STREAMS_MAX}."
        )
    return int(value)


def validate_model_streams(value: Any) -> dict[str, int]:
    """Validate optional per-model stream concurrency overrides
    (``dict[str, int]`` with values in ``1..128``, bounded count & key length,
    no control characters)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(
            f"Per-model stream limits must be a mapping of model names to whole numbers from {MAX_STREAMS_MIN} to {MAX_STREAMS_MAX}."
        )
    if len(value) > MAX_MODEL_STREAMS_ENTRIES:
        raise ValueError(
            f"Per-model stream limits may include at most {MAX_MODEL_STREAMS_ENTRIES} models per server."
        )
    cleaned: dict[str, int] = {}
    for raw_key, raw_val in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError("Each per-model stream limit needs a non-empty model name.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_key):
            raise ValueError("Per-model stream model names cannot contain control characters.")
        key = raw_key.strip()
        if len(key) > MAX_MODEL_STREAM_KEY_LEN:
            raise ValueError(
                f"Per-model stream model names must be at most {MAX_MODEL_STREAM_KEY_LEN} characters."
            )
        safe_name = " ".join(key.split())[:60]
        if isinstance(raw_val, bool) or not isinstance(raw_val, int):
            raise ValueError(
                f"Per-model stream limit for {safe_name} must be a whole number from {MAX_STREAMS_MIN} to {MAX_STREAMS_MAX}."
            )
        if not (MAX_STREAMS_MIN <= raw_val <= MAX_STREAMS_MAX):
            raise ValueError(
                f"Per-model stream limit for {safe_name} must be a whole number from {MAX_STREAMS_MIN} to {MAX_STREAMS_MAX}."
            )
        cleaned[key] = int(raw_val)
    return cleaned


def _valid_cap(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if MAX_STREAMS_MIN <= value <= MAX_STREAMS_MAX:
        return int(value)
    return None


def effective_max_streams(
    node: FleetNode | None,
    model: str = "",
    snapshot: NodeSnapshot | None = None,
    *,
    is_local: bool = True,
) -> tuple[int, str]:
    """Resolve the effective stream concurrency cap and its source.

    Precedence:
    1. Explicit ``node.model_streams[model]`` -> ``"model_config"``
    2. Explicit ``node.max_streams`` -> ``"node_config"``
    3. Probed ``snapshot.total_slots`` -> ``"probed_slots"``
    4. Safe default (``1`` for local, ``4`` for cloud/API) -> ``"default"``
    """
    model_key = (model or "").strip()
    if node is not None and model_key:
        model_map = getattr(node, "model_streams", None)
        if isinstance(model_map, dict):
            raw = model_map.get(model_key)
            if raw is None and model != model_key:
                raw = model_map.get(model)
            cap = _valid_cap(raw)
            if cap is not None:
                return cap, "model_config"

    if node is not None:
        cap = _valid_cap(getattr(node, "max_streams", None))
        if cap is not None:
            return cap, "node_config"

    if snapshot is not None:
        raw_slots = getattr(snapshot, "total_slots", None)
        if not isinstance(raw_slots, bool) and isinstance(raw_slots, int) and raw_slots >= MAX_STREAMS_MIN:
            return min(int(raw_slots), MAX_STREAMS_MAX), "probed_slots"

    return (DEFAULT_LOCAL_MAX_STREAMS if is_local else DEFAULT_CLOUD_MAX_STREAMS), "default"


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def backpressure_cap(base_cap: int, snapshot: NodeSnapshot | None) -> int:
    """Gracefully reduce *base_cap* under live server pressure
    (``kv_cache_usage >= 0.85`` or ``requests_waiting > 0``), never below ``1``.
    Unread (``None``) metrics apply no backpressure."""
    cap = max(1, int(base_cap))
    if cap <= 1 or snapshot is None:
        return cap
    metrics = getattr(snapshot, "metrics", None)
    if metrics is None:
        return cap

    effective = cap
    kv = _finite_number(getattr(metrics, "kv_cache_usage", None))
    if kv is not None:
        if kv >= KV_PRESSURE_CRITICAL:
            effective = max(1, min(effective - 1, effective // 4))
        elif kv >= KV_PRESSURE_HIGH:
            effective = max(1, min(effective - 1, effective // 2))

    waiting = _finite_number(getattr(metrics, "requests_waiting", None))
    if waiting is not None and waiting > 0.0:
        if waiting >= effective:
            effective = 1
        elif waiting >= 3.0:
            effective = max(1, min(effective - 1, effective // 2))
        else:
            effective = max(1, min(effective - 1, (effective * 3) // 4))

    return max(1, effective)


def _peer_adapter(node: FleetNode, **kw: Any) -> Any:
    """The adapter for a paired computer's server (next leaps 42-a)."""
    from ..peers.model_relay import PeerRelayAdapter

    return PeerRelayAdapter(node=node, **kw)


class ChildNodeError(ValueError):
    """Removing or changing a model a proxy reports (v1.330.0). The proxy names
    its backends again on every sampling pass, so removing one here would be
    undone within seconds; the honest answer is "remove the proxy", in plain
    words. An edit (rename, re-detect, a verify result) is refused with the
    same sentence: saving it used to store the model as a top-level row, so
    ``GET /fleet`` listed it twice and the row outlived its proxy."""


class FleetRegistry:
    """Nodes = derived config seeds + persisted user nodes + absorbed children."""

    def __init__(
        self,
        config: Any,
        *,
        persist: Callable[..., Any] = persist_config_values,
    ) -> None:
        self.config = config
        self._persist = persist
        #: parent id -> its topology children (IN MEMORY ONLY: re-derived from
        #: the proxy every cycle, so an alias removed there disappears here).
        self._children: dict[str, list[FleetNode]] = {}
        #: node id -> last known reachability, fed by the sampler. Read by
        #: ``reachable`` on the routing hot path, so it is never a network call.
        self._reachable: dict[str, bool] = {}
        #: v1.332.0: moves whenever the node LIST changes (a node added,
        #: edited or removed, a proxy's children replaced by different ones).
        #: The model catalog reads it as part of its fingerprint, so a cached
        #: picker list is rebuilt after a fleet change and NOT after a sampler
        #: pass that changed nothing (it calls ``absorb_children`` every pass).
        #: v1.362.0: also when a proxy's routing table changes a verdict.
        self._revision = 0
        #: v1.362.0: node id -> (the node's address root when it was read, its
        #: routing table). Written by the sampler from a worker thread, read on
        #: the routing path (``route_place``), so writes swap whole entries
        #: under ``_routes_lock`` and a read is one dict lookup.
        self._routes: dict[str, tuple[str, RouteTable]] = {}
        #: The intelligence plan, release 9: node id -> the address root at
        #: which the sampler last read "this server answers itself, it is not
        #: a model proxy" (``upstreams.NOT_A_PROXY``). In memory only: after a
        #: restart nothing is known until the sampler reads again.
        self._plain: dict[str, str] = {}
        self._routes_lock = threading.Lock()
        self._routes_path = self._routes_file()
        self._load_routes()
        #: Next leaps 42-a: the model servers PAIRED computers share with this
        #: one (``source="peer"``), by node id, IN MEMORY ONLY: made and
        #: replaced by the pairing's sync (``peers/model_relay``), never
        #: saved in ``fleet_nodes`` and never edited here. With the models each
        #: one shares and whether its computer answered the last ask.
        self._peers: dict[str, FleetNode] = {}
        self._peer_models: dict[str, list[str]] = {}
        self._peer_state: dict[str, tuple["bool | None", str]] = {}
        self._peers_lock = threading.Lock()
        #: 42-a review round 5: the last name of each server a paired
        #: computer shared ("desk", "desk · Desk GPU"), KEPT after it goes
        #: (the switch turned off, the pairing removed, a restart), so a chat
        #: or a default that still names it is refused by that name, never
        #: by its id. At most :data:`PEER_NAMES_MAX`, the oldest go first.
        self._peer_names: dict[str, str] = {}
        #: Called with a pairing's id when its computer turned a relayed call
        #: away (401/403/404), so what it shares is asked again and a stale
        #: row leaves the model menu (42-a review round 3; set by
        #: ``peers/model_relay.register``).
        self.peer_refused: "Callable[[str], Any] | None" = None

    def note_peer_refused(self, peer_id: str) -> None:
        """A paired computer turned a relayed call away: tell the hook.
        Never raises (the menu only)."""
        hook = self.peer_refused
        if hook is None:
            return
        try:
            hook(str(peer_id or ""))
        except Exception:  # noqa: BLE001
            log.debug("paired computers: a refusal could not ask again", exc_info=True)

    @property
    def revision(self) -> int:
        """A counter that moves whenever the node list changes (v1.332.0)."""
        return self._revision

    # -- seeds ---------------------------------------------------------------

    def seeded(self) -> list[FleetNode]:
        """The two config endpoint slots as fleet nodes (derived every call)."""
        cfg = self.config
        out: list[FleetNode] = []
        if getattr(cfg, "ollama_base_url", None):
            out.append(
                FleetNode(
                    id="ollama",
                    label="Ollama endpoint",
                    base_url=cfg.ollama_base_url,
                    kind="ollama",
                    source="config",
                    routable=True,
                    default_model=getattr(cfg, "ollama_model", "") or "",
                )
            )
        if getattr(cfg, "custom_base_url", None):
            out.append(
                FleetNode(
                    id="custom",
                    label="Custom endpoint",
                    base_url=cfg.custom_base_url,
                    source="config",
                    routable=True,
                    default_model=getattr(cfg, "custom_model", "") or "",
                    api_key_name="custom_api_key",
                )
            )
        return out

    def _stored(self) -> list[FleetNode]:
        out: list[FleetNode] = []
        for raw in getattr(self.config, "fleet_nodes", []) or []:
            try:
                out.append(FleetNode(**raw))
            except Exception:  # noqa: BLE001 — one bad row never hides the rest
                continue
        return out

    # -- reads ---------------------------------------------------------------

    def _top_level(self) -> dict[str, FleetNode]:
        """Seeds + stored nodes by id. A stored node OVERRIDES the seed with its
        id, so a user can label / flag their Ollama box without leaving the
        config slot."""
        by_id: dict[str, FleetNode] = {n.id: n for n in self.seeded()}
        stored = self._stored()
        for node in stored:
            if node.parent_id:
                continue
            if node.id in self._SEED_KEYS and node.source == "config":
                # v1.365.3: a PROMOTED seed (the custom/ollama slot after a
                # rename) is the seed plus the user's label and flags. It
                # exists only while its config slot is set, and the slot's
                # address, model and key name win. The stored row used to
                # override the seed whole, so clearing the slot (Remove on
                # Connections) left the old endpoint in place with its old
                # address — the user could not remove their DGX Spark, and a
                # changed address in Settings was silently ignored.
                seed = by_id.get(node.id)
                if seed is None:
                    continue
                by_id[node.id] = node.model_copy(update={
                    "base_url": seed.base_url,
                    "default_model": seed.default_model or node.default_model,
                    "api_key_name": seed.api_key_name or node.api_key_name,
                })
                continue
            by_id[node.id] = node
        # A stored row with a parent is a proxy's model that an older build
        # saved on an edit (v1.330.0 refuses that edit). While its proxy is a
        # node, the proxy's own report is the truth: listing the saved copy as
        # well showed the model twice, and kept it after the proxy was
        # switched off. Only a row whose proxy is gone stays listed, so it can
        # still be removed.
        for node in stored:
            if node.parent_id and node.parent_id not in by_id:
                by_id[node.id] = node
        return by_id

    def nodes(self) -> list[FleetNode]:
        """Every known node: the top-level ones, then each proxy's children.

        A proxy's children are listed ONLY while that proxy is itself listed
        and switched on (v1.330.0). They are the proxy's own report, so once the
        proxy is gone (or off) they are not part of the fleet any more. Before
        this, removing a LiteLLM proxy left its backends on the Fleet page,
        Online, each with a Remove button that did nothing, until a restart.
        """
        by_id = self._top_level()
        out = list(by_id.values())
        for parent_id, kids in self._children.items():
            parent = by_id.get(parent_id)
            if parent is None or not parent.enabled:
                continue
            out.extend(kids)
        # Next leaps 42-a: a paired computer's shared servers, after the
        # user's own (a node of the user's own with the same id wins).
        taken = {n.id for n in out}
        out.extend(n for n in self.peer_nodes() if n.id not in taken)
        return out

    # -- a paired computer's model servers (next leaps 42-a) -----------------

    def peer_nodes(self) -> list[FleetNode]:
        """The model servers paired computers share with this one (a copy)."""
        with self._peers_lock:
            return list(self._peers.values())

    @staticmethod
    def is_peer_node(node: FleetNode | None) -> bool:
        return node is not None and getattr(node, "source", "") == "peer"

    def peer_models(self, node_id: str) -> list[str]:
        """The models the paired computer shares on this server (a copy)."""
        with self._peers_lock:
            return list(self._peer_models.get(node_id, ()))

    def peer_state(self, node_id: str) -> tuple["bool | None", str]:
        """(did its computer answer the last ask — None: not asked yet, the
        words when it did not)."""
        with self._peers_lock:
            return self._peer_state.get(node_id, (None, ""))

    def set_peer_nodes(
        self,
        peer_id: str,
        nodes: "list[FleetNode]",
        models: "dict[str, list[str]]",
        *,
        answered: "bool | None",
        error: str = "",
    ) -> list[str]:
        """Replace what the pairing ``peer_id`` shares with ``nodes`` (each a
        ``source="peer"`` node of that pairing) and their models. ``answered``
        is whether its computer answered the ask that produced them (None:
        read from what was kept, not asked yet). Returns the node ids that
        went (their providers are unregistered by the caller). Moves
        :attr:`revision` when the list or a node changed."""
        keep = [n for n in nodes if self.is_peer_node(n) and n.peer_id == peer_id]
        with self._peers_lock:
            old = {nid: n for nid, n in self._peers.items() if n.peer_id == peer_id}
            gone = [nid for nid in old if nid not in {n.id for n in keep}]
            changed = bool(gone) or any(
                old.get(n.id) is None or old[n.id].model_dump() != n.model_dump()
                or self._peer_models.get(n.id) != list(models.get(n.id, ()))
                for n in keep
            )
            for nid in gone:
                self._peers.pop(nid, None)
                self._peer_models.pop(nid, None)
                self._peer_state.pop(nid, None)
                self._reachable.pop(nid, None)
            for n in keep:
                self._peers[n.id] = n
                self._peer_models[n.id] = list(models.get(n.id, ()))
                self._peer_state[n.id] = (answered, str(error or "") if answered is False else "")
                if answered is not None:
                    self._reachable[n.id] = bool(answered)
            self._keep_names({n.id: n.label for n in keep})
        if changed:
            self._revision += 1
        return gone

    def _keep_names(self, names: "dict[str, str]") -> None:
        """Remember these servers' names (lock held by the caller)."""
        for nid, label in names.items():
            label = " ".join(str(label or "").split())[:120]
            if not PEER_NODE_RX.match(str(nid or "")) or not label:
                continue
            self._peer_names.pop(nid, None)
            self._peer_names[nid] = label
        while len(self._peer_names) > PEER_NAMES_MAX:
            self._peer_names.pop(next(iter(self._peer_names)))

    def remember_peer_names(self, names: "dict[str, str]") -> None:
        """Names kept from before a restart (``peers/model_relay``): what is
        known now wins. Never raises."""
        try:
            with self._peers_lock:
                older = {k: v for k, v in dict(names or {}).items() if k not in self._peer_names}
                current = dict(self._peer_names)
                self._peer_names.clear()
                self._keep_names(older)
                self._keep_names(current)
        except Exception:  # noqa: BLE001 — a name only
            log.debug("paired computers: kept names could not be read", exc_info=True)

    def peer_names(self) -> dict[str, str]:
        """Every kept name, by node id (a copy)."""
        with self._peers_lock:
            return dict(self._peer_names)

    def peer_name(self, provider: str) -> str:
        """The paired computer's name for ``provider`` (``fleet-peer-…``, or
        its node id): the computer part of its server's last label ("desk"),
        "" when it was never known here. Never raises."""
        try:
            p = str(provider or "").strip().lower()
            nid = p[len(_PROVIDER_PREFIX):] if p.startswith(_PROVIDER_PREFIX) else p
            with self._peers_lock:
                node = self._peers.get(nid)
                label = (node.label if node is not None else "") or self._peer_names.get(nid, "")
            return " ".join(str(label or "").split()).split(" · ")[0].strip()
        except Exception:  # noqa: BLE001 — a name only
            return ""

    def note_peer_answer(self, peer_id: str, answered: bool, error: str = "") -> None:
        """Its computer answered (or not) without changing what it shares:
        the servers stay listed, marked as answering or not. Moves
        :attr:`revision` when that changed (the menu greys them)."""
        moved = False
        with self._peers_lock:
            for nid, n in self._peers.items():
                if n.peer_id != peer_id:
                    continue
                state = (bool(answered), "" if answered else str(error or ""))
                if self._peer_state.get(nid) != state:
                    moved = True
                self._peer_state[nid] = state
                self._reachable[nid] = bool(answered)
        if moved:
            self._revision += 1

    #: What a paired computer's server says where numbers would be.
    PEER_METRICS_REASON = "Its numbers stay on the paired computer that shares it."

    def peer_snapshot(self, node: FleetNode) -> Any:
        """A paired computer's server as the Model servers page reads it,
        from its pairing's last ask: NEVER a request of its own (the sampler
        calls this instead of a probe, so nothing reaches the other computer
        while this one is idle)."""
        from .models import ModelEntry, NodeSnapshot

        answered, error = self.peer_state(node.id)
        status = "online" if answered else ("offline" if answered is False else "unknown")
        return NodeSnapshot(
            node=node,
            status=status,
            evidence="none",
            error=error if answered is False else "",
            metrics_supported=False,
            metrics_reason=self.PEER_METRICS_REASON,
            models=[ModelEntry(id=m) for m in self.peer_models(node.id)],
        )

    def peer_refusal(self, node: FleetNode | None) -> str:
        """The one sentence that refuses changing or removing a paired
        computer's model server here, or "" when ``node`` is not one."""
        if not self.is_peer_node(node):
            return ""
        return (
            f"{node.label or node.id} is shared by a paired computer. What it shares is changed on that "
            "computer (its “Use my models” switch), or by removing the pairing."
        )

    def children_of(self, parent_id: str) -> list[FleetNode]:
        """The topology children currently held for one proxy (a copy)."""
        return list(self._children.get(parent_id, ()))

    def family(self, node_id: str) -> list[str]:
        """``node_id`` plus every child id that :meth:`remove` takes with it,
        so a caller can clear what it holds per node (the sampler's readings)."""
        ids = [node_id] + [k.id for k in self.children_of(node_id)]
        ids += [n.id for n in self._stored() if n.parent_id == node_id and n.id not in ids]
        return ids

    def get(self, node_id: str) -> FleetNode | None:
        return next((n for n in self.nodes() if n.id == node_id), None)

    def routable_nodes(self) -> list[FleetNode]:
        """Nodes that may back a provider — never topology children."""
        return [n for n in self.nodes() if n.routable and n.enabled and not n.parent_id]

    # -- writes --------------------------------------------------------------

    def _save(self, rows: list[FleetNode]) -> None:
        # TOML has no null, and tomli_w RAISES on one (live-hit while wiring:
        # an unverified node carries tool_use=None/vision=None). Dropping the
        # None keys is lossless — they reload as None via the model defaults,
        # which is exactly what "never verified" means.
        # v1.424.0: an EMPTY map (``model_caps`` before any per-model check)
        # is not written either — every row saved before it reads back the
        # same, so nothing is rewritten just because the field exists.
        # Next leaps 42-a: ``peer_id`` is "" on every saved row (a paired
        # computer's server is never saved), so it is not written either.
        # Next leaps 43-c (third review): nor is ``kind_rules`` 0 (a row read
        # under older rules), so a row saved before reads back the same.
        # v1.805.0 (Native Swarm): ``max_streams=None`` and empty
        # ``model_streams={}`` are omitted by the None / empty-dict filters
        # below so existing saved rows remain byte-identical.
        payload = [
            {
                k: v for k, v in n.model_dump().items()
                if v is not None and not (isinstance(v, dict) and not v)
                and not (k in ("peer_id", "kind_rules") and not v)
            }
            for n in rows
            if getattr(n, "source", "") != "peer"
        ]
        if payload != list(getattr(self.config, "fleet_nodes", None) or []):
            self._revision += 1
        self.config.fleet_nodes = payload  # keep the live object in agreement
        self._persist(self.config.home, {"fleet_nodes": payload})

    def add(self, node: FleetNode) -> FleetNode:
        if not _ID_RE.match(node.id or ""):
            raise ValueError(
                "node id must be lowercase letters/digits/hyphens (no colons), "
                "1-31 chars — it becomes the provider name"
            )
        if not (node.base_url or "").strip():
            raise ValueError("base_url is required")
        # Next leaps 42-a: "peer-" + ten hex digits names a paired computer's
        # server (``peers/model_relay.peer_node_id``), never one saved here.
        if PEER_NODE_RX.match(node.id or "") or getattr(node, "source", "") == "peer":
            raise ValueError("that node id is kept for model servers a paired computer shares")
        _check_protocol(node.protocol)
        max_streams = validate_max_streams(node.max_streams)
        model_streams = validate_model_streams(node.model_streams)
        if max_streams != node.max_streams or model_streams != node.model_streams:
            node = node.model_copy(update={"max_streams": max_streams, "model_streams": model_streams})
        with _WRITE_LOCK:
            rows = [n for n in self._stored() if n.id != node.id]
            rows.append(node)
            self._save(rows)
        return node

    def child_refusal(self, node: FleetNode | None) -> str:
        """The one sentence that refuses removing or changing a proxy's model,
        or "" when ``node`` is not one (v1.330.0).

        A row whose proxy is no longer a node (a copy an older build saved) is
        not refused: nothing will report it again, so removing it works.
        """
        # Next leaps 42-a: a paired computer's server is the pairing's.
        peer = self.peer_refusal(node)
        if peer:
            return peer
        if node is None or not node.parent_id:
            return ""
        parent = self._top_level().get(node.parent_id)
        if parent is None:
            return ""
        return (
            f"{node.alias or node.id} comes from the proxy "
            f"{parent.label or parent.id}. Remove the proxy to remove it."
        )

    def update(self, node_id: str, **fields: Any) -> FleetNode:
        with _WRITE_LOCK:
            return self._update(node_id, **fields)

    def set_kind_if(self, node_id: str, *, base_url: str, was: "frozenset[str] | set[str]",
                    kind: str | None, at: float | None, rules: int) -> "FleetNode | None":
        """Next leaps 43-c (review): write what the background check found
        only while the saved server *node_id* still has the address it was
        read at, a kind in *was*, and was last asked under rules older than
        *rules* (third review: an add or a Re-detect meanwhile wins); checked
        and written under one lock with every other change to the saved
        servers. *kind* None keeps the saved kind and only marks the server
        asked; *at* None leaves ``kind_detected_at`` as it was. None when it
        changed meanwhile (nothing is written)."""
        with _WRITE_LOCK:
            now = self.get(node_id)
            if now is None or now.parent_id or getattr(now, "source", "") == "peer":
                return None
            if normalize_root(now.base_url) != normalize_root(base_url) or now.kind not in was:
                return None
            if int(getattr(now, "kind_rules", 0) or 0) >= int(rules):
                return None
            fields: dict[str, Any] = {"kind_rules": int(rules)}
            if kind is not None:
                fields["kind"] = kind
            if at is not None:
                fields["kind_detected_at"] = at
            return self._update(node_id, **fields)

    def _update(self, node_id: str, **fields: Any) -> FleetNode:
        current = self.get(node_id)
        if current is None:
            raise KeyError(node_id)
        # v1.330.0: a proxy's model is the proxy's report, rebuilt every pass.
        # Saving an edit stored it as a top-level row: GET /fleet then listed
        # it twice, and the saved copy stayed after the proxy was switched off.
        refusal = self.child_refusal(current)
        if refusal:
            raise ChildNodeError(refusal)
        # model_copy(update=) does not validate, so a bad protocol would be
        # stored as typed and then drop the whole row on the next load.
        if fields.get("protocol") is not None:
            _check_protocol(fields["protocol"])
        if "max_streams" in fields:
            fields["max_streams"] = validate_max_streams(fields["max_streams"])
        if "model_streams" in fields:
            fields["model_streams"] = validate_model_streams(fields["model_streams"])
        if "base_url" in fields and fields["base_url"] is not None:
            new_url = str(fields["base_url"]).strip()
            if not new_url:
                raise ValueError("base_url is required")
            fields["base_url"] = new_url
            if current.source == "config" and node_id in self._SEED_KEYS:
                seed_url_key = self._SEED_KEYS[node_id][0]
                # Daemon HTTP edits persist via ConfigWriter.apply first (ledger
                # + Undo); keep this fallback only when config wasn't updated yet
                # (e.g. standalone FleetRegistry.update calls).
                if getattr(self.config, seed_url_key, None) != new_url:
                    setattr(self.config, seed_url_key, new_url)
                    self._revision += 1
                    self._persist(self.config.home, {seed_url_key: new_url})
        clearable = {"max_streams"}
        merged = current.model_copy(
            update={k: v for k, v in fields.items() if v is not None or k in clearable}
        )
        # A seed edited for the first time is PROMOTED to a stored node so the
        # label/capability flags survive, while its base_url stays config-driven.
        if current.source == "config":
            merged = merged.model_copy(update={"source": "config"})
        rows = [n for n in self._stored() if n.id != node_id]
        rows.append(merged)
        self._save(rows)
        return merged

    #: Config keys backing each derived seed. Removing a seeded endpoint has to
    #: clear these — the node is RENDERED from them on every read, so deleting a
    #: stored row alone would just let it reappear on the next call.
    _SEED_KEYS: dict[str, tuple[str, ...]] = {
        "ollama": ("ollama_base_url", "ollama_model"),
        "custom": ("custom_base_url", "custom_model"),
    }

    def remove(self, node_id: str) -> list[str]:
        """Remove a node. Returns the config keys cleared (empty for a plain
        user-added node), so the caller can tell the user what else changed.

        A config-seeded endpoint (``ollama`` / ``custom``) used to be refused
        outright with "managed in Settings", which left a dead endpoint pinned to
        the page forever — exactly what happens after moving from Ollama to vLLM.
        Since the seed is derived from the config keys, clearing them IS the
        removal. Note this also retires the matching top-level provider, which is
        the honest reading of "remove this endpoint": the user isn't running it
        any more. Re-entering the URL in Settings brings it straight back.
        """
        node = self.get(node_id)
        if node is None:
            raise KeyError(node_id)

        # v1.330.0: a model a proxy reports is not ours to remove. Its row is
        # rebuilt from the proxy's own list on the next sampling pass, so this
        # used to answer {"ok": true} and change nothing. Say what does work.
        refusal = self.child_refusal(node)
        if refusal:
            raise ChildNodeError(refusal)

        # Drop any stored row first (a promoted seed has one; a user node is
        # one). A child row an older build saved on an edit goes with its
        # proxy too.
        with _WRITE_LOCK:
            stored = self._stored()
            rows = [n for n in stored if n.id != node_id and n.parent_id != node_id]
            if len(rows) != len(stored):
                self._save(rows)

        # v1.330.0: a proxy's children go with it, from every place they are
        # held here: the topology list and the reachability cache. They used
        # to stay listed, Online, until the daemon restarted.
        kids = self._children.pop(node_id, [])
        if kids:
            self._revision += 1
        for kid in kids:
            self._reachable.pop(kid.id, None)
        self._reachable.pop(node_id, None)
        # v1.362.0: and its routing table (a re-added node is read again).
        with self._routes_lock:
            dropped = self._routes.pop(node_id, None)
        if dropped is not None:
            self._revision += 1
            self._save_routes()

        if node.source != "config":
            return []

        cleared: list[str] = []
        for key in self._SEED_KEYS.get(node_id, ()):
            if getattr(self.config, key, None):
                setattr(self.config, key, "")  # keep the live object in agreement
                cleared.append(key)
        if cleared:
            self._revision += 1
            self._persist(self.config.home, {k: "" for k in cleared})
        return cleared

    def absorb_children(self, parent_id: str, children: list[FleetNode]) -> None:
        """Replace a proxy's discovered backends (in memory only).

        Ignored when the proxy is no longer a node (v1.330.0): a sampling pass
        that probed it just before the user removed it lands its result after
        the removal, and adopting those children would put the removed proxy's
        backends straight back on the page.
        """
        if parent_id not in self._top_level():
            if self._children.pop(parent_id, None):
                self._revision += 1
            return
        new = list(children)
        old = self._children.get(parent_id)
        if old is None or [k.model_dump() for k in old] != [k.model_dump() for k in new]:
            self._revision += 1
        self._children[parent_id] = new

    # -- routing tables (v1.362.0) -------------------------------------------

    def _routes_file(self) -> Path | None:
        home = getattr(self.config, "home", None)
        if not home:
            return None
        try:
            return Path(home) / ROUTES_FILE
        except TypeError:
            return None

    def _load_routes(self) -> None:
        """The tables saved by the last run. A file we cannot read is no
        tables at all: the sampler reads them again within its first pass."""
        path = self._routes_path
        if path is None:
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception:  # noqa: BLE001 — a damaged file is re-read from the proxies
            log.debug("fleet routes: saved tables unreadable", exc_info=True)
            return
        if not isinstance(raw, dict):
            return
        for node_id, saved in raw.items():
            if not isinstance(saved, dict):
                continue
            table = RouteTable.from_json(saved.get("table"))
            root = str(saved.get("root") or "")
            if table is not None and root:
                self._routes[str(node_id)] = (root, table)

    def _save_routes(self) -> None:
        path = self._routes_path
        if path is None:
            return
        with self._routes_lock:
            payload = {
                nid: {"root": root, "table": table.to_json()}
                for nid, (root, table) in self._routes.items()
            }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 — the table in memory still answers
            log.debug("fleet routes: could not save", exc_info=True)

    def set_routes(self, node_id: str, result: "RouteTable | str") -> None:
        """Record what the sampler read for one node (``upstreams.read_routes``).

        A table replaces the last one; :data:`~.upstreams.NOT_A_PROXY` removes
        it (the address decides again); :data:`~.upstreams.UNREAD` keeps what we
        had — a proxy that did not answer this once has not changed its
        routing. A change to any verdict moves :attr:`revision`, so the model
        list is rebuilt with the new places."""
        node = self._top_level().get(node_id)
        with self._routes_lock:
            # Release 9 review: "answers itself" is only as fresh as the last
            # read that SAID so; an unread pass (the server changed, a key it
            # now wants) forgets it, so a stale verdict never lets a trial go.
            if result == NOT_A_PROXY and node is not None:
                self._plain[node_id] = normalize_root(node.base_url)
            else:
                self._plain.pop(node_id, None)
        if result == UNREAD:
            return
        changed = False
        with self._routes_lock:
            old = self._routes.get(node_id)
            if node is None or not isinstance(result, RouteTable):
                if old is not None:
                    self._routes.pop(node_id, None)
                    changed = True
            else:
                root = normalize_root(node.base_url)
                if old is None or old[0] != root or old[1].signature() != result.signature():
                    changed = True
                self._routes[node_id] = (root, result)
        if changed:
            self._revision += 1
            self._save_routes()

    def routes_for(self, node_id: str) -> RouteTable | None:
        """The routing table held for one node, while it still describes the
        node's CURRENT address (a node re-pointed elsewhere has none until the
        sampler reads the new one)."""
        node = self._top_level().get(node_id)
        if node is None or not node.enabled:
            return None
        held = self._routes.get(node_id)
        if held is None:
            return None
        root, table = held
        return table if root == normalize_root(node.base_url) else None

    #: The server kinds that are KNOWN to answer with their own models (release 9
    #: review: positive identification only). Anything else that is not a
    #: LiteLLM proxy may still be a proxy we cannot read (OpenWebUI, one-api,
    #: an nginx forward), so it is never called "answers itself".
    _SELF_ANSWERING_KINDS = frozenset({"ollama", "vllm"})

    def answers_itself(self, provider: str) -> bool:
        """Release 9: is this node POSITIVELY a server that answers with its
        own models? All of: a probe DETECTED its kind as Ollama or vLLM
        (``kind_detected_at > 0``; a kind guessed from the config slot does
        not count), it speaks the OpenAI protocol, and the sampler's last
        read at its CURRENT address said it is not a model proxy. Anything
        else (openai-compat, unknown, an Anthropic-protocol node, a changed
        address, an unread pass) is False. Never a network call; never
        raises."""
        try:
            node_id = self._node_id_for(provider)
            node = self._top_level().get(node_id) if node_id else None
            if node is None or not node.enabled:
                return False
            if node.kind not in self._SELF_ANSWERING_KINDS or not (node.kind_detected_at or 0) > 0:
                return False
            if (getattr(node, "protocol", "openai") or "openai") != "openai":
                return False
            with self._routes_lock:
                held = self._plain.get(node_id)
            return held is not None and held == normalize_root(node.base_url)
        except Exception:  # noqa: BLE001
            return False

    def table_holds_cloud(self, provider: str) -> bool | None:
        """Release 9 review: does this node's proxy routing table hold ANY
        cloud entry (or was it cut short)? A LiteLLM fallback to a cloud
        model is invisible in ``/model/info``, so a proxy that can reach the
        cloud at all is never trialled unasked. ``None`` = no table read.
        Never raises (a fault reads as True)."""
        try:
            node_id = self._node_id_for(provider)
            table = self.routes_for(node_id) if node_id else None
            if table is None:
                return None
            return bool(table.truncated) or any(e.place != "local" for e in table.entries)
        except Exception:  # noqa: BLE001 — fail closed
            return True

    @staticmethod
    def _node_id_for(provider: str) -> str:
        p = (provider or "").strip().lower()
        if p.startswith(_PROVIDER_PREFIX):
            return p[len(_PROVIDER_PREFIX):]
        return p if p in ("custom", "ollama") else ""

    def route_place(self, provider: str, model: str) -> str | None:
        """``ProviderManager`` upstream oracle: where a request for *model* on
        *provider* goes, by the proxy's own routing table — ``"local"``,
        ``"cloud"``, or ``None`` when no table describes it (not a proxy, not
        read yet, or not a fleet provider at all; the address then decides).
        NEVER a network call: this runs on every model call. Never raises; a
        fault reads as cloud."""
        try:
            node_id = self._node_id_for(provider)
            if not node_id:
                return None
            table = self.routes_for(node_id)
            if table is None:
                return None
            return table.place(model)
        except Exception:  # noqa: BLE001 — fail closed
            return PLACE_CLOUD

    # -- the saved key for a configured endpoint (the gateway-key fix) --------

    def set_secret_resolver(self, resolver: Any) -> None:
        """The vault read (``secrets.get``) every key lookup below uses. The
        platform hands it over at boot (also via :meth:`register_providers`)."""
        self._secret_resolver = resolver

    def key_for(self, node: FleetNode | None) -> str:
        """THE key lookup for a configured endpoint: the node's
        ``api_key_name`` read from the vault (``endpoint_auth.node_key``) —
        the same lookup the node's chat adapter uses (:meth:`register_providers`
        hands it this method), so a background read sends exactly the key a
        chat call sends. ``""`` for a keyless node or a topology child.

        A top-level node that names no key of its own takes the key saved for
        the SAME server by another endpoint (``endpoint_auth.root_key``): the
        user's gateway saved once as the custom slot (keyed) and once as a
        fleet node (no key name) is one server with one key, and the second
        entry used to be asked with none. A key never goes to another server."""
        from .endpoint_auth import node_key, root_key

        resolver = getattr(self, "_secret_resolver", None)
        own = node_key(node, resolver)
        # Next leaps 42-a: a paired computer's server is reached with the
        # pairing's own token and nothing else (never another server's key).
        if own or node is None or getattr(node, "parent_id", "") or self.is_peer_node(node):
            return own
        want = root_key(getattr(node, "base_url", "") or "")
        if not want:
            return ""
        try:
            others = list(self._top_level().values())
        except Exception:  # noqa: BLE001 — no key, never a crash
            return ""
        for other in others:
            if other.id == node.id or root_key(other.base_url) != want:
                continue
            key = node_key(other, resolver)
            if key:
                return key
        return ""

    def headers_for(self, node: FleetNode | None) -> dict[str, str]:
        """The request headers that carry :meth:`key_for` (Bearer, or
        ``x-api-key`` for an Anthropic-compatible node). ``{}`` when the node
        has no key — a keyless server is asked exactly as before."""
        from .endpoint_auth import auth_headers

        if node is None:
            return {}
        return auth_headers(self.key_for(node), str(getattr(node, "protocol", "openai") or "openai"))

    def node_for_url(self, url: str) -> FleetNode | None:
        """The top-level endpoint (a settings slot or a saved node) whose
        address is the same server as *url* (``endpoint_auth.root_key``), or
        ``None``. When several share the server, one with a saved key wins.
        A topology child is never answered: its address is another server's
        and it holds no key."""
        from .endpoint_auth import root_key

        want = root_key(url)
        if not want:
            return None
        try:
            matches = [n for n in self._top_level().values() if root_key(n.base_url) == want]
        except Exception:  # noqa: BLE001 — no match, never a crash
            return None
        if not matches:
            return None
        keyed = [n for n in matches if self.key_for(n)]
        return (keyed or matches)[0]

    def headers_for_url(self, url: str) -> dict[str, str]:
        """:meth:`headers_for` the saved endpoint that owns *url* — for a
        caller that holds only an address (OpenCode's provider list, a typed
        form address, the envelope seed). ``{}`` when no saved endpoint is
        that server: a key only ever goes to the server it was saved for."""
        return self.headers_for(self.node_for_url(url))

    def key_for_url(self, url: str) -> str:
        """:meth:`key_for` the saved endpoint that owns *url*, or ``""``."""
        return self.key_for(self.node_for_url(url))

    def slot_key(self, slot: str) -> str:
        """The saved key of a settings slot (``custom`` / ``ollama``), or
        ``""`` when the slot is empty or keyless. The doctor and voice read
        the custom endpoint's key through this, not their own vault read."""
        seed = next((n for n in self.seeded() if n.id == slot), None)
        return self.key_for(seed)

    #: Kinds that are known NOT to be Ollama: a server of one of these is
    #: never asked Ollama's own addresses (``/api/tags``, ``/api/show``,
    #: ``/api/version``) — a LiteLLM gateway 404s them all.
    _NOT_OLLAMA_KINDS = frozenset({
        "litellm", "vllm", "lmstudio", "llamacpp", "omlx", "tensorfold", "strata", "openai-compat",
    })

    def ollama_style_ok(self, url: str) -> bool | None:
        """May *url* be asked Ollama's native addresses?

        ``True`` for the Ollama settings slot and a node detected as Ollama;
        ``False`` for a node known to be something else (detected LiteLLM /
        vLLM / OpenAI-compatible, or a model proxy whose routing table was
        read); ``None`` when nothing is known (no saved endpoint is that
        server, or its kind was never detected) — the caller then asks
        Ollama's addresses only after the server said 404, never after an
        auth refusal (Ollama has no keys)."""
        from .endpoint_auth import root_key

        want = root_key(url)
        if not want:
            return None
        verdict: bool | None = None
        try:
            for node in self._top_level().values():
                if root_key(node.base_url) != want:
                    continue
                if (node.id == "ollama" and node.source == "config") or node.kind == "ollama":
                    return True
                if node.kind in self._NOT_OLLAMA_KINDS or self.routes_for(node.id) is not None:
                    verdict = False
        except Exception:  # noqa: BLE001 — unknown, never a crash
            return None
        return verdict

    def model_caps(self, provider: str, model: str) -> dict[str, Any]:
        """What the model PROXY behind *provider* states *model* can do, from
        its own ``/model/info`` (``RouteTable.caps``): ``{"vision",
        "tool_use", "context_window", "max_output"}``, each ``None`` when
        nothing says (``max_output`` since v1.387.0: the stated output limit
        the reply budget prefers). NEVER a network call (the table is read in
        the background by the sampler, with the node's key). Never raises."""
        unknown: dict[str, Any] = {
            "vision": None, "tool_use": None, "context_window": None, "max_output": None,
        }
        try:
            node_id = self._node_id_for(provider)
            if not node_id:
                return unknown
            table = self.routes_for(node_id)
            if table is None:
                return unknown
            return table.caps(model)
        except Exception:  # noqa: BLE001 — unknown, never a guess
            return unknown

    # -- per-model capability (v1.424.0, D8) ---------------------------------

    #: At most this many per-model check results are kept on one node (the
    #: newest win) — a proxy can list hundreds of names.
    MAX_MODEL_CHECKS = 64

    def record_check(
        self,
        node_id: str,
        model: str,
        *,
        tool_use: "bool | None" = None,
        vision: "bool | None" = None,
        at: "float | None" = None,
        default: "bool | None" = None,
    ) -> FleetNode:
        """Save what a live check of *model* on *node_id* found (v1.424.0,
        D8): into ``model_caps[model]``, and — when *model* is the node's
        DEFAULT model (``fleet/adapter.is_default_model``, or ``default``
        True: the check asked the node with no model named, i.e. its own
        default) — onto the node's own ``tool_use`` / ``vision`` too, which
        keep their meaning (the default model's answer). A flag left
        ``None`` (that check did not answer) is not written. Raises
        ``KeyError`` for an unknown node and ``ChildNodeError`` for a proxy's
        model, like :meth:`update`."""
        import time as _time

        from .adapter import is_default_model

        node = self.get(node_id)
        if node is None:
            raise KeyError(node_id)
        when = float(_time.time() if at is None else at)
        name = (model or "").strip() or (node.default_model or "").strip() or "default"
        held = {
            str(k): dict(v) for k, v in (node.model_caps or {}).items() if isinstance(v, dict)
        }
        entry = dict(held.pop(name, {}) or {})
        if tool_use is not None:
            entry["tool_use"] = bool(tool_use)
        if vision is not None:
            entry["vision"] = bool(vision)
        entry["verified_at"] = when
        held[name] = entry  # newest last
        if len(held) > self.MAX_MODEL_CHECKS:
            held = dict(list(held.items())[-self.MAX_MODEL_CHECKS:])
        fields: dict[str, Any] = {"model_caps": held, "verified_at": when}
        if default if default is not None else is_default_model(node, name):
            if tool_use is not None:
                fields["tool_use"] = bool(tool_use)
            if vision is not None:
                fields["vision"] = bool(vision)
        return self.update(node_id, **fields)

    def model_capability(self, provider: str, model: str) -> dict[str, Any]:
        """What *model* on the node behind *provider* (``fleet-<id>``, or the
        ``custom`` / ``ollama`` slot) can do BY ITSELF (v1.424.0, D8):
        ``fleet/adapter.model_capability`` over the node's record and its
        server's own statement. Every key ``None`` / ``""`` (not known) for a
        provider that is no node. NEVER a network call. Never raises."""
        from .adapter import CAP_FLAGS, model_capability

        unknown: dict[str, Any] = {}
        for key in CAP_FLAGS:
            unknown[key] = None
            unknown[f"{key}_from"] = ""
        try:
            node_id = self._node_id_for(provider)
            node = self.get(node_id) if node_id else None
            if node is None:
                return unknown
            return model_capability(
                node, model, lambda m, p=provider: self.model_caps(p, m)
            )
        except Exception:  # noqa: BLE001 — not known, never a guess
            return unknown

    def capability_rows(self, node: FleetNode, names: "list[str]") -> dict[str, dict[str, Any]]:
        """``{model: model_capability(...)}`` for each name *node* serves, for
        the Fleet page (``GET /fleet``). A proxy's CHILD (a topology node) is
        answered by its PROXY: the proxy's check of the child's served name
        and the proxy's own statement about it — never the child's own copy
        of an old node-wide flag. Never raises; what was read so far on a
        fault."""
        from .adapter import model_capability

        out: dict[str, dict[str, Any]] = {}
        try:
            owner = node
            if node.parent_id:
                owner = self._top_level().get(node.parent_id) or node
            provider = provider_name(owner.id)
            for name in names:
                # "" is the node's DEFAULT model when it saved none by name.
                name = (name or "").strip()
                if name in out:
                    continue
                out[name] = model_capability(
                    owner, name, lambda m, p=provider: self.model_caps(p, m)
                )
        except Exception:  # noqa: BLE001 — the page shows "not known"
            return out
        return out

    # -- reachability (routing hot path) -------------------------------------

    def set_reachable(self, node_id: str, ok: bool) -> None:
        self._reachable[node_id] = bool(ok)

    def reachable(self, name: str) -> bool | None:
        """``ProviderManager.dynamic_available`` hook.

        ``None`` for any non-fleet provider so every other provider keeps its
        existing logic untouched. NEVER makes a network call — ``available()``
        runs per provider per request inside the router's snapshot.
        """
        if not name.startswith(_PROVIDER_PREFIX):
            return None
        node_id = name[len(_PROVIDER_PREFIX) :]
        node = self.get(node_id)
        if node is None:
            # A fleet-prefixed name IS ours: no node record means the endpoint
            # was deleted — report unavailable rather than deferring to a
            # possibly-lingering factory (a ghost provider the router picks).
            return False
        if not node.enabled:
            return False
        # Only the sampler can turn "reachable" into a fact. UNPROBED defers
        # (None) to the manager's own "is a factory registered?" test rather
        # than asserting availability we have not observed — claiming True here
        # made an unregistered node look ready to serve.
        return self._reachable.get(node_id)

    # -- provider registration -----------------------------------------------

    def register_providers(self, manager: Any, secret_resolver: Any = None) -> int:
        """Register ``fleet-<id>`` for each routable node. Returns the count.

        ``secret_resolver`` (name -> value | None) resolves a node's
        ``api_key_name`` from the secrets vault at REQUEST time — without it a
        keyed endpoint is silently sent no Authorization at all. Passed once at
        boot and remembered, so runtime re-registration (add/edit/delete on the
        Connections page) keeps working credentials.

        Per-node try/except: one malformed node must never be able to crash
        daemon boot.
        """
        if secret_resolver is not None:
            self._secret_resolver = secret_resolver
        # 42-a review round 5: a paired computer's server is named by its
        # computer even after it went (``ProviderManager.peer_name``).
        if hasattr(manager, "peer_name_of"):
            try:
                manager.peer_name_of = self.peer_name
            except Exception:  # noqa: BLE001 — a name only
                pass
        count = 0
        for node in self.routable_nodes():
            try:

                def _cred(n=node):  # noqa: ANN202 — adapter credential thunk
                    # The gateway-key fix: THE key lookup (key_for), shared
                    # with every background read of this node.
                    return self.key_for(n) or None

                def _caps(model, nid=node.id):  # noqa: ANN001, ANN202
                    # What the proxy's own /model/info says this model can
                    # do (vision, tools, window); read live, never a request.
                    return self.model_caps(provider_name(nid), model)

                if self.is_peer_node(node):
                    # Next leaps 42-a: a paired computer's server is reached
                    # through its relay, whose adapter also reads the
                    # "waiting for a free slot" lines (D-42.1).
                    manager.register(
                        provider_name(node.id),
                        lambda model=None, n=node, c=_cred,
                        f=getattr(manager, "reply_facts_of", None): _peer_adapter(
                            n, model=model, credential=c, reply_facts=f,
                            on_refused=self.note_peer_refused,
                        ),
                    )
                    count += 1
                    continue
                # v1.329.0: the node's PROTOCOL picks the adapter (OpenAI
                # chat-completions, or the Anthropic Messages API).
                # v1.387.0: with the manager's reply-budget reader (a double
                # without one passes None: the default budget).
                manager.register(
                    provider_name(node.id),
                    lambda model=None, n=node, c=_cred, k=_caps,
                    f=getattr(manager, "reply_facts_of", None): adapter_for(
                        n, model=model, credential=c, caps=k, reply_facts=f
                    ),
                )
                count += 1
            except Exception:  # noqa: BLE001 — skip the bad node, keep the fleet
                continue
        return count
