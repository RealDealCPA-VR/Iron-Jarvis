"""Auto model routing (§6 — the routing model).

When the user selects **Auto**, a cheap user-chosen *routing model* classifies each
request into a difficulty TIER (light / standard / heavy) and the router sends it
to the best CONNECTED model for that tier. This module is the pure-logic half:

* a cost/capability RANK for known model families (cheaper/lighter = lower),
* :func:`cheapest` — the suggested routing model (typically the cheapest),
* :func:`derive_tiers` — a sensible light/standard/heavy mapping over whatever is
  connected,
* a lightweight :func:`heuristic_tier` pre-pass (so obvious requests skip the
  classifier call entirely) and the classifier prompt + :func:`parse_tier`.

No I/O, no adapters — trivially testable. The router (``ModelRouter``) and the
platform wire these into a live ``auto_route`` callable.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable


class LatencyTracker:
    """EWMA of successful-completion latency per ``(provider, model)``.

    Used as a SECONDARY signal: when Auto has multiple equally-cheap candidates
    for a tier, the faster-observed one wins. Pure in-memory, process-local, and
    self-contained — no persistence, no I/O. ``alpha`` weights the newest sample
    (0.3 => a moderately sticky average that still tracks a provider slowing
    down). Unknown pairs return ``None`` so callers can treat "no data" as
    neutral rather than infinitely slow.
    """

    def __init__(self, alpha: float = 0.3) -> None:
        self._alpha = alpha
        self._ewma: dict[tuple[str, str], float] = {}

    def record(self, provider: str, model: str, seconds: float) -> None:
        if seconds < 0:
            return
        key = (str(provider), str(model or ""))
        prev = self._ewma.get(key)
        self._ewma[key] = seconds if prev is None else (
            self._alpha * seconds + (1 - self._alpha) * prev
        )

    def ewma(self, provider: str, model: str) -> float | None:
        return self._ewma.get((str(provider), str(model or "")))


#: Process-global latency tracker. The router records into it on every
#: successful ``complete()``; :func:`derive_tiers` reads it (via an injected
#: accessor) to break ties among equally-cheap tier candidates.
LATENCY = LatencyTracker()

#: The three difficulty tiers, cheapest → most capable.
TIERS = ("light", "standard", "heavy")

#: Cost/capability rank by model-id SUBSTRING (checked longest-first). Lower =
#: cheaper & lighter. Flat-rate subscription CLIs are treated as cheap (they cost
#: nothing marginal), which makes them great default routing models.
_RANK_RULES: tuple[tuple[str, int], ...] = (
    ("mock", 0),
    ("subscription", 1),      # claude-cli / codex-cli — flat-rate, $0 marginal
    ("mini", 1), ("nano", 1), ("flash", 1), ("haiku", 1), ("fable", 1),
    ("fast", 1), ("lite", 1), ("small", 1), ("8b", 1), ("7b", 1),
    ("openrouter/auto", 1),
    ("sonnet", 2), ("gpt-4o", 2), ("gpt-4.1", 2), ("1.5-pro", 2),
    ("grok-build", 2), ("code", 2), ("medium", 2), ("13b", 2), ("mixtral", 2),
    ("opus", 3), ("gpt-5", 3), ("grok-4", 3), ("ultra", 3), ("70b", 3),
    ("large", 3), ("o1", 3), ("o3", 3),
)

#: Rank for a model whose id matches none of the rules — assume mid-tier.
_DEFAULT_RANK = 2

#: Tie-break preference among equally-cheap models for the SUGGESTED routing
#: model: a flat-rate CLI or a local model first, then metered minis.
_SUGGEST_PREFERENCE = (
    "claude-cli", "codex-cli", "grok-cli", "ollama", "custom", "opencode-cli",
    "openrouter", "google", "openai", "anthropic", "xai",
)


#: Frontier MoE families whose "-flash" variants are large multi-expert coding
#: or multimodal models rather than 7B/8B mini models (preventing ``("flash", 1)``
#: from ranking ``deepseek-v4.1-flash`` or ``glm-5.3-flash`` below 35B models).
_FRONTIER_MOE_HEAVY_RE = re.compile(r"deepseek[-_](?:v4|v3|r1)|kimi[-_]k2", re.I)
_FRONTIER_MOE_STANDARD_RE = re.compile(r"glm[-_]?5|glm[-_]?4\.[567]", re.I)


def _local_unstated_capability_tier(model: str) -> int:
    """Tie-breaker among local models that omit an explicit ``<N>b`` parameter
    count in their ID: ``0`` generic, ``1`` multimodal mid-frontier (GLM-5),
    ``2`` heavy coding/reasoning frontier MoE (DeepSeek-V4/V3/R1, Kimi-K2)."""
    low = str(model or "").lower()
    if _FRONTIER_MOE_HEAVY_RE.search(low):
        return 2
    if _FRONTIER_MOE_STANDARD_RE.search(low):
        return 1
    return 0


def model_rank(provider: str, model: str) -> int:
    """Cost/capability rank of a ``(provider, model)`` — lower is cheaper/lighter.

    A model that advertises a CHEAP tier suffix (mini / nano / flash / fast /
    haiku / lite …) is cheap regardless of its base family, so we take the MINIMUM
    rank among every matched token: "gpt-4o-mini" matches both "gpt-4o" (2) and
    "mini" (1) → 1, while a bare "gpt-4o" stays 2.

    Exception: frontier MoE families whose flagship open/agentic releases carry
    ``-flash`` (e.g. ``deepseek-v4.1-flash``, ``glm-5.3-flash``) rank by their
    true capability tier (3 and 2 respectively) rather than 7B/8B mini tier 1.

    When no token rule matches, fall back to parameter-count buckets for local
    models (e.g. 3b/4b/9b -> 1, 14b/24b/27b/32b/35b -> 2, 70b/72b/120b -> 3).
    """
    m_low = str(model or "").lower()
    if _FRONTIER_MOE_HEAVY_RE.search(m_low):
        try:
            from .local import model_size_b

            sz = model_size_b(model)
            if sz is not None and sz <= 16.0:
                return 1
            if sz is not None and sz <= 35.0:
                return 2
        except Exception:  # noqa: BLE001
            pass
        return 3
    if _FRONTIER_MOE_STANDARD_RE.search(m_low):
        return 2
    hay = f"{provider} {model}".lower()
    matched = [rank for token, rank in _RANK_RULES if token in hay]
    if matched:
        return min(matched)
    try:
        from .local import model_size_b

        size = model_size_b(model)
        if size is not None:
            if size <= 9.0:
                return 1
            if size <= 35.0:
                return 2
            return 3
    except Exception:  # noqa: BLE001
        pass
    return _DEFAULT_RANK


def _pm(entry: Any) -> "tuple[str, str] | None":
    """Coerce a connected-model entry ({'provider','model'} or a (p,m) tuple)."""
    if isinstance(entry, dict):
        p, m = entry.get("provider"), entry.get("model")
    elif isinstance(entry, (tuple, list)) and len(entry) == 2:
        p, m = entry
    else:
        return None
    if not p:
        return None
    return str(p), str(m or "")


def _real(connected: Iterable[Any]) -> list[tuple[str, str]]:
    """Connected (provider, model) pairs, excluding the offline mock."""
    out: list[tuple[str, str]] = []
    for e in connected:
        pm = _pm(e)
        if pm and pm[0] != "mock":
            out.append(pm)
    return out


def _snapshot_models_by_provider(provider_manager: Any) -> dict[str, list[str]]:
    """Active/live model ids per provider from cached fleet sampler snapshots
    (no network I/O). For servers that distinguish loaded vs installed models
    (e.g. Ollama ``loaded=True``), prefer the models currently loaded in VRAM;
    otherwise return all listed models on non-offline nodes."""
    sampler = getattr(provider_manager, "fleet_sampler", None)
    if sampler is None:
        return {}
    snapshots_fn = getattr(sampler, "snapshots", None)
    if not callable(snapshots_fn):
        return {}
    out: dict[str, list[str]] = {}
    try:
        snaps = list(snapshots_fn() or ())
    except Exception:  # noqa: BLE001
        return {}
    for snap in snaps:
        if getattr(snap, "status", None) == "offline":
            continue
        node = getattr(snap, "node", None)
        nid = str(getattr(node, "id", "") or getattr(snap, "id", "") or "").strip()
        if not nid:
            continue
        entries = list(getattr(snap, "models", None) or ())
        if not entries:
            continue
        loaded = [
            str(getattr(e, "id", "") or "").strip()
            for e in entries
            if getattr(e, "loaded", None) is True and str(getattr(e, "id", "") or "").strip()
        ]
        chosen = loaded or [
            str(getattr(e, "id", "") or "").strip()
            for e in entries
            if str(getattr(e, "id", "") or "").strip()
        ]
        if not chosen:
            continue
        uniq = list(dict.fromkeys(chosen))
        out[f"fleet-{nid}"] = uniq
        if nid in ("ollama", "custom"):
            out[nid] = uniq
    return out


def _adapter_model(provider: str, provider_manager: Any) -> str:
    """Best-effort live/default model name from *provider_manager*'s adapter."""
    try:
        from .egress import default_model_of

        return str(default_model_of(provider, provider_manager) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def connected_real_models(provider_manager: Any, config: Any) -> list[dict]:
    """Live pool of connected, real (non-mock) ``{provider, model}`` options that
    Auto routes among + derives its tiers from. Shared by the platform's
    ``auto_route``, ``local_models``/``local_ladder``, and the ``/routing``
    endpoint so all surfaces dynamically see the same active models."""
    from ..agents.dynamic import available_models
    from ..fleet.registry import may_pick_by_itself

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def _add(provider: str, model: str) -> None:
        from .local import is_local_candidate

        p = str(provider or "").strip()
        mm = str(model or "").strip()
        if not p or p == "mock" or not may_pick_by_itself(p):
            return
        key = (p, mm)
        if key in seen:
            return
        seen.add(key)
        out.append(
            {
                "provider": p,
                "model": mm,
                "local": is_local_candidate(p, mm, provider_manager, config),
            }
        )

    def _avail(provider: str) -> bool:
        try:
            return bool(provider_manager.available(provider))
        except Exception:  # noqa: BLE001 — a probe failure just skips that entry
            return False

    # 1. Hosted API & subscription-CLI catalog.
    for m in available_models():
        p, mm = str(m.get("provider") or ""), str(m.get("model") or "")
        if p == "mock" or not may_pick_by_itself(p) or not _avail(p):
            continue
        _add(p, mm)

    # 2. Signed-in Grok CLI (hosted CLI, not in KNOWN_MODELS).
    if may_pick_by_itself("grok-cli") and _avail("grok-cli"):
        _add("grok-cli", _adapter_model("grok-cli", provider_manager) or "subscription")

    # 3. OpenCode CLI (dynamically inspect its active local-only allowlist).
    if may_pick_by_itself("opencode-cli") and _avail("opencode-cli"):
        oc_models: list[str] = []
        allowed_fn = getattr(provider_manager, "_opencode_allowed", None)
        if callable(allowed_fn):
            try:
                oc_models = [str(x).strip() for x in (allowed_fn() or ()) if str(x or "").strip()]
            except Exception:  # noqa: BLE001
                oc_models = []
        if oc_models:
            for mid in oc_models:
                _add("opencode-cli", mid)
        else:
            fallback = _adapter_model("opencode-cli", provider_manager)
            if fallback:
                _add("opencode-cli", fallback)

    # Cached live model lists from the fleet sampler (no network I/O).
    live_by_provider = _snapshot_models_by_provider(provider_manager)

    # 4. Local config slots (ollama / custom): prefer live loaded/listed models
    #    from the server when observed, else the slot's configured/adapter model.
    if _avail("ollama"):
        live = live_by_provider.get("ollama")
        if live:
            for mid in live:
                _add("ollama", mid)
        elif getattr(config, "ollama_base_url", None) or _adapter_model("ollama", provider_manager):
            _add(
                "ollama",
                str(getattr(config, "ollama_model", "") or "").strip()
                or _adapter_model("ollama", provider_manager)
                or "default",
            )
    if _avail("custom"):
        live = live_by_provider.get("custom")
        if live:
            for mid in live:
                _add("custom", mid)
        elif getattr(config, "custom_base_url", None) or _adapter_model("custom", provider_manager):
            _add(
                "custom",
                str(getattr(config, "custom_model", "") or "").strip()
                or _adapter_model("custom", provider_manager)
                or "default",
            )

    # 5. Dynamic fleet-* providers (registered user hardware: Ollama, LM Studio,
    #    vLLM, llama.cpp, LiteLLM, etc.), respecting may_pick_by_itself so
    #    paired computers' shared servers are never auto-picked.
    runtime_fn = getattr(provider_manager, "runtime_provider_names", None)
    fleet_providers: list[str] = []
    if callable(runtime_fn):
        try:
            fleet_providers = list(runtime_fn() or ())
        except Exception:  # noqa: BLE001
            fleet_providers = []
    configured_defaults: dict[str, str] = {}
    for raw in getattr(config, "fleet_nodes", None) or ():
        if isinstance(raw, dict) and raw.get("id"):
            configured_defaults[f"fleet-{raw['id']}"] = str(raw.get("default_model") or "").strip()
    for p in fleet_providers:
        if not may_pick_by_itself(p) or not _avail(p):
            continue
        live = live_by_provider.get(p)
        if live:
            for mid in live:
                _add(p, mid)
        else:
            model = _adapter_model(p, provider_manager) or configured_defaults.get(p, "") or "default"
            _add(p, model)

    return out


def cheapest(connected: Iterable[Any]) -> "tuple[str, str] | None":
    """The suggested routing model: the cheapest connected model, breaking ties by
    :data:`_SUGGEST_PREFERENCE`. ``None`` when nothing real is connected."""
    reals = _real(connected)
    if not reals:
        return None

    local_slot = _SUGGEST_PREFERENCE.index("custom")

    def key(pm: tuple[str, str]) -> tuple[int, int]:
        prov = pm[0]
        if prov in _SUGGEST_PREFERENCE:
            pref = _SUGGEST_PREFERENCE.index(prov)
        elif prov.startswith("fleet-"):
            pref = local_slot
        else:
            pref = 99
        return (model_rank(*pm), pref)

    return min(reals, key=key)


def derive_tiers(
    connected: Iterable[Any],
    latency: Callable[[str, str], "float | None"] | None = None,
    local_first: bool = False,
    *,
    is_local: Callable[[str, str], bool] | None = None,
) -> dict[str, tuple[str, str]]:
    """A light/standard/heavy mapping over the connected models: light = cheapest,
    heavy = most capable, standard = something in between (falling back to the
    neighbours when only one or two distinct models are connected).

    LATENCY-AWARE (opt-in): when ``latency`` is supplied it is a SECONDARY sort
    key after cost rank, so among several equally-cheap models the faster-
    observed one is chosen for its tier; unmeasured models sort AFTER measured
    ones (``float("inf")``) so an unmeasured slow model never beats a measured
    fast one. With ``latency=None`` (the default) the ordering is byte-for-byte
    as before — existing callers/tests are unaffected.

    LOCAL-FIRST (v1.148.0, opt-in via ``config.prefer_local_when_capable``):
    when local models are connected, ALL THREE tiers are drawn from them,
    ordered by parameter size — the 14B takes light, the 120B takes heavy. The
    request never starts at a cloud model. C7-B7: honors per-entry ``"local"``
    metadata stamped by :func:`connected_real_models` (or an explicit
    ``is_local`` predicate) and excludes Ollama ``:cloud``/``-cloud`` names so
    cloud-routed ``custom``/``fleet-*``/``ollama`` entries are never picked as
    local rungs.

    Cloud is then reached only by ESCALATION, which is what the brief asked for:
    a capability the local model lacks (the router's tools/vision reroute), a
    failure (its cross-provider failover), or a context window that cannot hold
    the turn (v1.146.0 reports it). Escalation is deliberately NOT "the task
    looked hard" — that judgement is what the tiers already encode, and paying
    for a cloud model because a heuristic felt uncertain is the behaviour a
    local-first user turned this on to avoid. With no local model connected this
    falls through to the ordinary mapping.
    """
    raw_entries = list(connected)
    reals = _real(raw_entries)
    if not reals:
        return {}

    def _lat(pm: tuple[str, str]) -> float:
        if latency is None:
            return 0.0
        val = latency(*pm)
        return float(val) if val is not None else float("inf")

    if local_first:
        from .egress import is_cloud_model_name
        from .local import is_local_provider, model_size_b

        locals_only: list[tuple[str, str]] = []
        for entry in raw_entries:
            pm = _pm(entry)
            if not pm or pm[0] == "mock":
                continue
            if is_local is not None:
                ok = bool(is_local(pm[0], pm[1]))
            elif isinstance(entry, dict) and "local" in entry:
                ok = bool(entry["local"]) and not is_cloud_model_name(pm[1])
            else:
                ok = is_local_provider(pm[0]) and not is_cloud_model_name(pm[1])
            if ok:
                locals_only.append(pm)
        if locals_only:
            # Smallest first; an unstated size sorts last rather than being
            # guessed at (see providers.local.model_size_b). Among unstated-size
            # frontier MoE models, _local_unstated_capability_tier orders
            # multimodal mid-frontier (glm-5.3-flash) before heavy coding MoEs
            # (deepseek-v4.1-flash); measured faster latency breaks remaining ties.
            def _local_key(pm: tuple[str, str]) -> tuple[bool, float, int]:
                sz = model_size_b(pm[1])
                return (
                    sz is None,
                    sz or 0.0,
                    _local_unstated_capability_tier(pm[1]) if sz is None else 0,
                )

            ordered = sorted(
                locals_only,
                key=lambda pm: (*_local_key(pm), _lat(pm), pm[1]),
            )
            light = ordered[0]
            if latency is None:
                heavy = ordered[-1]
            else:
                max_size_key = _local_key(ordered[-1])
                heavies = [pm for pm in ordered if _local_key(pm) == max_size_key]
                heavy = heavies[0]
            standard = ordered[len(ordered) // 2] if len(ordered) > 2 else heavy
            return {"light": light, "standard": standard, "heavy": heavy}

    def sort_key(pm: tuple[str, str]) -> tuple[float, float]:
        rank = float(model_rank(*pm))
        if latency is None:
            return (rank, 0.0)
        # Unmeasured models sort AFTER measured ones of the same rank so a
        # fast measured model beats an unmeasured slow one.
        return (rank, _lat(pm))

    ranked = sorted(reals, key=sort_key)
    light = ranked[0]
    if latency is None:
        heavy = ranked[-1]
    else:
        max_rank = model_rank(*ranked[-1])
        heavies = [pm for pm in ranked if model_rank(*pm) == max_rank]
        heavy = heavies[0]
    # Prefer a genuine mid model; else the one just above light; else light.
    mids = [pm for pm in ranked if model_rank(*pm) == 2]
    standard = mids[0] if mids else (ranked[len(ranked) // 2] if len(ranked) > 1 else light)
    return {"light": light, "standard": standard, "heavy": heavy}


def parse_pm(value: str) -> "tuple[str, str] | None":
    """Parse a ``"provider:model"`` (or ``"provider"``) string."""
    if not value or ":" not in value:
        return (value.strip(), "") if value and value.strip() else None
    prov, _, model = value.partition(":")
    prov = prov.strip()
    return (prov, model.strip()) if prov else None


def format_pm(pm: "tuple[str, str] | None") -> str:
    if not pm:
        return ""
    return f"{pm[0]}:{pm[1]}" if pm[1] else pm[0]


def parse_tiers_json(raw: str) -> dict[str, tuple[str, str]]:
    """Parse a ``routing_tiers_json`` override into {tier: (provider, model)}."""
    import json

    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    out: dict[str, tuple[str, str]] = {}
    if isinstance(data, dict):
        for tier in TIERS:
            pm = parse_pm(str(data.get(tier, "")))
            if pm:
                out[tier] = pm
    return out


# --------------------------------------------------------------------------- #
# Classification.
# --------------------------------------------------------------------------- #
CLASSIFY_SYSTEM = (
    "You are a request router. Read the user's request and reply with EXACTLY ONE "
    "word — its difficulty tier:\n"
    "  light    = quick facts, chit-chat, formatting, tiny edits.\n"
    "  standard = moderate reasoning, short code, summaries, normal tasks.\n"
    "  heavy    = deep reasoning, long/complex code, architecture, multi-step "
    "planning, or anything with tools/agents.\n"
    "Answer with only: light, standard, or heavy."
)


def classify_input(messages: list[Any], *, max_chars: int = 2000) -> str:
    """The compact text handed to the routing model — the latest user turn(s)."""
    parts: list[str] = []
    for m in reversed(messages):
        role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else "")
        content = getattr(m, "content", None) or (m.get("content") if isinstance(m, dict) else "")
        if role == "user" and content:
            parts.append(str(content))
            break
    if not parts:  # no user turn — use whatever last message there is
        for m in reversed(messages):
            content = getattr(m, "content", None) or (m.get("content") if isinstance(m, dict) else "")
            if content:
                parts.append(str(content))
                break
    return " ".join(parts)[:max_chars]


_WORD_RE = re.compile(r"\b(light|standard|heavy)\b", re.I)


def parse_tier(text: str, default: str = "standard") -> str:
    """Extract the tier word from a classifier reply; ``default`` when unclear."""
    m = _WORD_RE.search(text or "")
    return m.group(1).lower() if m else default


#: Task classes that are inherently heavy (real agent work / coding) — skip the
#: classifier and route heavy directly.
_HEAVY_TASK_CLASSES = frozenset({"builder", "maintainer", "supervisor", "automation"})


#: Passive meta-tools always armed on plain chat turns that should NOT force
#: every conversational turn into the "heavy" tier.
_PASSIVE_META_TOOLS = frozenset({"escalate_to_agent", "workflow_draft", "find_capability"})


def _has_action_tools(tools: list[Any] | None) -> bool:
    if not tools:
        return False
    for t in tools:
        name = ""
        if isinstance(t, dict):
            name = str(t.get("name") or (t.get("function") or {}).get("name") or "")
        else:
            name = str(getattr(t, "name", "") or "")
        if name not in _PASSIVE_META_TOOLS:
            return True
    return False


def heuristic_tier(
    messages: list[Any],
    tools: list[Any] | None,
    task_class: str | None,
) -> "str | None":
    """A zero-cost pre-pass that decides the OBVIOUS cases so they skip the
    classifier call. Returns a tier, or ``None`` when the routing model should
    decide.

    * action tools armed, or an agent/coding task class -> ``heavy``.
    * a single short user message with no code markers -> ``light``.
    * otherwise -> ``None`` (ambiguous; ask the routing model).
    """
    if _has_action_tools(tools):
        return "heavy"
    if task_class and task_class.lower() in _HEAVY_TASK_CLASSES:
        return "heavy"
    text = classify_input(messages)
    if not text:
        return "light"
    low = text.lower()
    code_markers = ("```", "def ", "class ", "function ", "import ", "select ", "npm ", "git ")
    # Signals a request is NON-trivial even when it's short — leave it to the
    # routing model rather than shortcutting to light.
    complexity = (
        "explain", "why", "how ", "design", "architect", "depth", "compare",
        "tradeoff", "trade-off", "analy", "implement", "debug", "optimi",
        "refactor", "plan", "strateg", "prove", "derive", "review", "in detail",
        "step by step", "pros and cons",
    )
    # ONLY the obviously trivial fast-paths to light: very short, single-line, no
    # code, no complexity words. Everything else asks the routing model.
    if (
        len(text) <= 80
        and text.count("\n") == 0
        and not any(mk in low for mk in code_markers)
        and not any(w in low for w in complexity)
    ):
        return "light"
    return None
