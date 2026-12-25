"""Fleet data shapes — the vocabulary every fleet module speaks.

A "fleet" is the user's own inference hardware: Ollama boxes, vLLM servers, and
LiteLLM proxies that front OTHER servers. These models exist to keep one promise
that the rest of the feature is built around:

    **A metric we could not read is ``None``, never ``0``.**

That is why almost every numeric field here is ``| None`` with a ``None``
default. A vLLM server reporting ``vllm:num_requests_running 0.0`` and a server
we could not reach at all are completely different facts, and the dashboard must
be able to tell them apart. Collapsing the second into a confident zero would
show the user an idle-looking green node that is in fact dead — exactly the
fabricated-output failure this project refuses to ship.

The same honesty drives :class:`NodeStatus`: a node behind a LiteLLM proxy whose
``api_base`` we cannot open (bound to localhost on the far host) is
``"not-probeable"`` — a THIRD state, distinct from both ``"online"`` and
``"offline"``. We know it exists, we know its address, we simply cannot ask it
anything from here, and its ``metrics`` stay ``None``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

#: What kind of server lives at a base URL. ``"openai-compat"`` is the honest
#: fallback for something that answers ``/v1/models`` but identifies as nothing
#: more specific; ``"unknown"`` means detection has not run or failed.
#: Next leaps 43-c: ``"lmstudio"`` (LM Studio 0.4 and newer, told apart by its
#: own ``/api/v1/models``) and ``"llamacpp"`` (llama.cpp's router mode, told
#: apart by ``/models`` entries that carry a status).
#: v1.795.0: ``"omlx"``, ``"tensorfold"``, and ``"strata"`` (first-class local
#: OpenAI-compatible engines told apart via ``/metrics`` and ``/v1/models``
#: ``owned_by`` with zero extra detection round-trips).
NodeKind = Literal[
    "ollama",
    "vllm",
    "litellm",
    "lmstudio",
    "llamacpp",
    "omlx",
    "tensorfold",
    "strata",
    "openai-compat",
    "unknown",
]

#: Next leaps 43-c (third review) / v1.795.0: the rules ``detect_kind`` reads a
#: kind by. 1 = LM Studio and llama.cpp's router told apart; 2 = oMLX,
#: TensorFold, and Strata told apart. A saved server last asked under older
#: rules (``FleetNode.kind_rules`` below this) is asked once more when the
#: daemon starts (``probes.recheck_kinds``). Raise it when a later release
#: teaches ``detect_kind`` a new kind.
KIND_RULES = 2

#: Reachability, as four distinct facts. ``"not-probeable"`` is the load-bearing
#: one: the node is KNOWN (a proxy told us about it) but unreachable from this
#: machine, so it gets a bind hint instead of invented numbers.
NodeStatus = Literal["online", "offline", "not-probeable", "unknown"]

#: Which API a node CHATS in (v1.329.0). ``"openai"`` (the default, and every
#: node saved before this field existed) is ``POST /v1/chat/completions`` with
#: a Bearer key; ``"anthropic"`` is the Messages API (``POST /v1/messages``,
#: ``x-api-key``). ``fleet/adapter.adapter_for`` picks the adapter by it.
NodeProtocol = Literal["openai", "anthropic"]

#: The values a route or an edit may set, in one place.
NODE_PROTOCOLS: tuple[str, ...] = ("openai", "anthropic")

#: Inclusive bounds for user-configured parallel stream limits on a model server.
MAX_STREAMS_MIN = 1
MAX_STREAMS_MAX = 128


class FleetNode(BaseModel):
    """One inference endpoint the user owns — config, not observation.

    Nothing here is measured; it is the durable description of a node. Anything
    we learned by asking the node lives on :class:`NodeSnapshot` instead, so a
    node's identity survives every failed probe unchanged.
    """

    id: str
    label: str = ""
    base_url: str = ""
    kind: NodeKind = "unknown"
    #: When ``kind`` was last confirmed by a probe (monotonic-free wall clock).
    #: ``0.0`` means "never detected" — the kind is a guess from config.
    kind_detected_at: float = 0.0
    #: How this node entered the registry. ``"topology"`` = discovered as a
    #: child of a proxy, so re-absorbing a proxy may legitimately replace it.
    #: ``"peer"`` (next leaps 42-a) = a model server on a PAIRED computer,
    #: reached through that computer's relay (``peers/model_relay``): made
    #: and changed only by the pairing, never saved, never edited here.
    source: Literal["config", "user", "topology", "peer"] = "user"
    #: The proxy that fronts this node (empty for a top-level node).
    parent_id: str = ""
    #: The name the parent proxy routes by (e.g. "coder"), not the model id.
    alias: str = ""
    #: Secret-vault key name for this node's API key — never the key itself.
    api_key_name: str = ""
    enabled: bool = True
    #: Whether this node is registered as a provider the router may send work
    #: to. Off by default: discovering a server is not consent to use it.
    routable: bool = False
    default_model: str = ""
    #: Capability flags. ``None`` = unverified, which is NOT the same as
    #: ``False`` ("we checked, it cannot").
    tool_use: bool | None = None
    vision: bool | None = None
    verified_at: float = 0.0
    #: The API this node chats in (see :data:`NodeProtocol`). Last, and with a
    #: default, so every stored row written before v1.329.0 loads unchanged.
    protocol: NodeProtocol = "openai"
    #: v1.424.0 (D8): what a live check found for EACH model behind this
    #: node, by model name: ``{"tool_use": bool, "vision": bool,
    #: "verified_at": float}`` (a flag only once that check answered). The
    #: node-level ``tool_use`` / ``vision`` above describe its DEFAULT model
    #: (every check before v1.424.0 asked that one); another model has only
    #: its own entry here, else what its server states, else "not known"
    #: (``fleet/adapter.model_capability``). Last, with a default, so every
    #: stored row written before v1.424.0 loads unchanged; an empty map is
    #: never written (``FleetRegistry._save``).
    model_caps: dict[str, dict[str, Any]] = {}
    #: Next leaps 42-a: the pairing a ``source="peer"`` node belongs to (its
    #: ``PeerRecord.id``); "" for every other node. Last, with a default, so
    #: every stored row loads unchanged (a peer node is never stored).
    peer_id: str = ""
    #: Next leaps 43-c (third review): the :data:`KIND_RULES` this server was
    #: last asked what it is under (add, Re-detect, the background check). 0
    #: (every row an older version saved, whenever it saved it) = asked under
    #: older rules, so the background check asks it once more. Last, with a
    #: default; 0 is never written (``FleetRegistry._save``).
    kind_rules: int = 0
    #: v1.805.0 (Native Swarm): optional user-configured parallel stream cap
    #: (``1..128``; ``None`` = auto from probed server slots or safe default).
    #: ``None`` is never written by ``FleetRegistry._save``.
    max_streams: int | None = None
    #: v1.805.0 (Native Swarm): optional per-model parallel stream overrides
    #: (``model_name -> 1..128``). Empty dict is never written by
    #: ``FleetRegistry._save``.
    model_streams: dict[str, int] = {}


class ModelEntry(BaseModel):
    """A model as reported by a node — every field optional by design.

    Different servers volunteer wildly different facts: Ollama's ``/api/ps``
    knows ``size_vram``/``expires_at``/quantization, vLLM's ``/v1/models`` knows
    ``max_model_len``/``root``, a LiteLLM alias knows only its upstream id.
    Whatever a given server does not say stays ``None``/``""`` rather than being
    back-filled with a plausible-looking default.
    """

    id: str
    #: Ollama distinguishes "installed" from "loaded in VRAM right now".
    #: ``None`` = the node does not report loadedness at all.
    loaded: bool | None = None
    size_bytes: int | None = None
    vram_bytes: int | None = None
    context_length: int | None = None
    parameter_size: str = ""
    quantization: str = ""
    #: Ollama's model-unload deadline, kept as the server's own ISO string.
    expires_at: str = ""
    max_model_len: int | None = None
    #: The upstream/HuggingFace id behind an alias (vLLM ``root``, LiteLLM
    #: ``litellm_params.model``).
    hf_id: str = ""
    #: VRAM-spill telemetry derived from ``size_vram`` vs ``size`` (Ollama
    #: ``/api/ps``): ``vram_spilled=True`` when a loaded model partially or
    #: wholly spilled into system RAM (``size_vram < size``); ``vram_ratio``
    #: stays ``None`` whenever the server did not report both sizes.
    vram_spilled: bool = False
    vram_ratio: float | None = None


class NodeMetrics(BaseModel):
    """A single Prometheus scrape, as raw counters/gauges.

    Every field is ``None`` when the metric was absent from the payload and a
    real number (including ``0.0``) when the server actually reported it. The
    parser preserves that distinction; do not "helpfully" default these to 0.
    """

    requests_running: float | None = None
    requests_waiting: float | None = None
    #: Fraction, not percent: 1.0 means the KV cache is full.
    kv_cache_usage: float | None = None
    generation_tokens_total: float | None = None
    prompt_tokens_total: float | None = None
    prefix_cache_queries_total: float | None = None
    prefix_cache_hits_total: float | None = None


class NodeRates(BaseModel):
    """Deltas derived from two consecutive scrapes — never from one.

    Rates need a previous sample, so the first scrape of a node legitimately has
    all-``None`` rates. ``counter_reset`` records that a counter went BACKWARDS
    (the server restarted): the window is unusable, so the rates are ``None``
    and this flag explains why instead of reporting a bogus negative or zero.
    """

    window_seconds: float | None = None
    generation_tps: float | None = None
    prompt_tps: float | None = None
    prefix_cache_hit_rate: float | None = None
    counter_reset: bool = False


class NodeSnapshot(BaseModel):
    """Everything we observed about one node at one moment.

    ``evidence`` is how we know: ``"direct"`` = we talked to the node itself,
    ``"proxy"`` = only its proxy vouched for it, ``"none"`` = we know nothing.
    A ``"proxy"`` snapshot may say ``status="online"`` while ``metrics`` stays
    ``None`` — the health is second-hand and the numbers were never readable.
    """

    node: FleetNode
    status: NodeStatus = "unknown"
    evidence: Literal["direct", "proxy", "none"] = "none"
    latency_ms: float | None = None
    #: Human-readable failure text. Empty on success — never a fake success.
    error: str = ""
    #: Actionable next step for a failure (e.g. the ``--host 0.0.0.0`` bind hint
    #: for a node bound to localhost on another machine).
    hint: dict | None = None
    #: False for servers that simply have no ``/metrics`` (Ollama, LiteLLM).
    #: ``metrics_reason`` says WHY so the UI shows "no metrics endpoint" rather
    #: than an empty gauge the user reads as zero load.
    metrics_supported: bool = False
    metrics_reason: str = ""
    metrics: NodeMetrics | None = None
    rates: NodeRates | None = None
    models: list[ModelEntry] = []
    #: Node ids this node fronts (LiteLLM proxies only).
    children: list[str] = []
    proxy_health: Literal["healthy", "unhealthy", "unknown"] = "unknown"
    sampled_at: float = 0.0
    #: v1.805.0: probed parallel serving slots (e.g. llama.cpp ``/props``
    #: ``total_slots`` or ``len(slots)``). ``None`` when unknown — never 0.
    total_slots: int | None = None
