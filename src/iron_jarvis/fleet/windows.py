"""A local model's CONTEXT WINDOW, read off the fleet's last probe (v1.421.0, D3).

The context-window ladder (``daemon/chat_turn._ladder_window_source``) has had
an ``"endpoint"`` rung since v1.146.0 that walked ``fleet.nodes()`` reading
``node.models`` / ``m.name``. A :class:`~.models.FleetNode` is CONFIG and
carries no models at all — what a node serves is OBSERVATION, held by the
sampler on its :class:`~.models.NodeSnapshot` (``ModelEntry.id``, not
``name``). So the rung never answered: a local model planned at the 32k
default unless a LiteLLM gateway stated ``max_input_tokens`` (the rung above
it), and an Ollama model loaded with a 4,096-token window was sent 32k
prompts it silently cut from the FRONT (its system prompt first). The tests
that pinned the rung handed it fakes in the dead shape, so they stayed green.

:func:`probed_window` reads the sampler's LAST snapshot of the node that
serves the provider — a cached read under the sampler's lock, never a request:

* the provider names the node exactly as the registry's own lookups do
  (:meth:`~.registry.FleetRegistry._node_id_for`): ``custom`` / ``ollama``
  (the two settings slots) and ``fleet-<id>`` (a saved node — the slots' seed
  twins ``fleet-custom`` / ``fleet-ollama`` included). A proxy's topology
  child is never a provider and never answers here;
* the model is matched by ``id`` (Ollama's ``name`` and ``name:latest`` are
  ONE model — Ollama's own rule), else by ``hf_id`` (vLLM's ``root``);
* the window is the SERVER's own number: ``max_model_len`` (vLLM / an
  OpenAI-compatible server's ``/v1/models`` — the limit the server enforces),
  else ``context_length`` (Ollama's ``/api/ps`` — the allocation the LOADED
  runner really has; a model that is installed but not loaded has none);
* a LiteLLM proxy's own entries are ALIASES with no window: the alias is
  followed to the deployment(s) that serve it — the topology children the
  sampler absorbs (``alias`` → the routed ``default_model`` at ``base_url``,
  the shape ``fleet/picker`` groups by) — each matched on its OWN snapshot by
  the routed model, with and without LiteLLM's ``provider/`` prefix
  (``hosted_vllm/zai-org/GLM`` is sent to vLLM as ``zai-org/GLM``). Several
  deployments under one alias: the SMALLEST window, and only when EVERY one
  is known (a request may land on any of them).

UNKNOWN STAYS UNKNOWN: no sampler, no snapshot yet, a snapshot taken of an
address the node no longer has, a switched-off node, no matching model, or no
number → ``None``, and the ladder answers exactly what it answered before.
Never raises.
"""

from __future__ import annotations

from typing import Any, Iterable

from .probes import normalize_root


def vram_spill_telemetry(
    size_bytes: int | None, vram_bytes: int | None
) -> tuple[bool, float | None]:
    """Derive ``(vram_spilled, vram_ratio)`` from reported ``size`` and
    ``size_vram`` byte counts (e.g. Ollama ``/api/ps``).

    Honesty invariant: when either count is absent/unreadable (or
    ``size_bytes <= 0``), returns ``(False, None)`` — never a fabricated 0.0.
    When both are valid, ``vram_spilled`` is ``True`` iff
    ``vram_bytes < size_bytes`` (CPU/system-RAM spill), and ``vram_ratio`` is
    clamped to ``[0.0, 1.0]``. Never raises."""
    if isinstance(size_bytes, bool) or isinstance(vram_bytes, bool):
        return False, None
    try:
        sb = int(size_bytes) if size_bytes is not None else None
        vb = int(vram_bytes) if vram_bytes is not None else None
    except (TypeError, ValueError):
        return False, None
    if sb is None or vb is None or sb <= 0 or vb < 0:
        return False, None
    ratio = round(min(1.0, max(0.0, vb / sb)), 4)
    return (vb < sb), ratio


def _window_of(entry: Any) -> int | None:
    """The server's reported window on one :class:`ModelEntry`, or ``None``.

    When a server explicitly reports a loaded runner's live ``context_length``
    (e.g. Ollama ``/api/ps`` or LM Studio loaded instance), honor that live
    allocation before a larger theoretical ``max_model_len`` so callers never
    overflow the loaded KV cache."""
    loaded = getattr(entry, "loaded", None)
    ctx = getattr(entry, "context_length", None)
    mml = getattr(entry, "max_model_len", None)
    ctx_ok = isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0
    mml_ok = isinstance(mml, int) and not isinstance(mml, bool) and mml > 0
    if loaded is True and ctx_ok:
        return ctx
    if mml_ok:
        return mml
    if ctx_ok:
        return ctx
    return None


def _same_model(listed: str, wanted: str) -> bool:
    """One model by id: equal, or Ollama's implicit ``:latest`` tag."""
    if not listed or not wanted:
        return False
    return listed == wanted or listed == f"{wanted}:latest" or wanted == f"{listed}:latest"


def _entry_for(models: Iterable[Any], names: Iterable[str]) -> Any:
    """The first listed model matching *names* (in that order): by ``id``
    first, then by ``hf_id``. None when nothing matches."""
    listed = list(models or [])
    for name in [n for n in names if n]:
        for m in listed:
            if _same_model(str(getattr(m, "id", "") or ""), name):
                return m
        for m in listed:
            hf = str(getattr(m, "hf_id", "") or "")
            if hf and hf == name:
                return m
    return None


def _routed_names(routed: str) -> list[str]:
    """The names a deployment's own server may list for LiteLLM's routed
    model: the whole string, then without LiteLLM's ``provider/`` prefix (what
    LiteLLM sends), then its last segment."""
    r = str(routed or "").strip()
    out = [r]
    if "/" in r:
        out.append(r.split("/", 1)[1].strip())
        out.append(r.rsplit("/", 1)[1].strip())
    seen: list[str] = []
    for n in out:
        if n and n not in seen:
            seen.append(n)
    return seen


def _snapshot(sampler: Any, node: Any) -> Any:
    """The sampler's last snapshot of *node*, only while it describes the
    node's CURRENT address (a node re-pointed elsewhere has none until the
    sampler reads the new one — the routing table's rule)."""
    snap = sampler.latest(node.id)
    if snap is None:
        return None
    then = normalize_root(str(getattr(getattr(snap, "node", None), "base_url", "") or ""))
    if then != normalize_root(str(getattr(node, "base_url", "") or "")):
        return None
    return snap


def probed_window(registry: Any, sampler: Any, provider: str, model: str) -> int | None:
    """The window (tokens) the fleet's last probe says *model* on *provider*
    has, or None when nothing says (see the module doc). A cached read; never
    a request; never raises."""
    try:
        if registry is None or sampler is None:
            return None
        wanted = str(model or "").strip()
        if not wanted:
            return None
        from .registry import FleetRegistry

        node_id = FleetRegistry._node_id_for(provider)
        if not node_id:
            return None
        node = registry.get(node_id)
        if node is None or not getattr(node, "enabled", True) or getattr(node, "parent_id", ""):
            return None
        snap = _snapshot(sampler, node)
        if snap is None:
            return None
        entry = _entry_for(getattr(snap, "models", None) or [], [wanted])
        if entry is not None:
            own = _window_of(entry)
            if own:
                return own
        # A model PROXY: its entry is an alias — follow it to the server(s).
        alias = str(getattr(entry, "id", "") or "") if entry is not None else wanted
        children_of = getattr(registry, "children_of", None)
        kids = list(children_of(node_id)) if callable(children_of) else []
        deployments = [c for c in kids if str(getattr(c, "alias", "") or "").strip() == alias]
        if not deployments:
            return None
        windows: list[int] = []
        for child in deployments:
            csnap = _snapshot(sampler, child)
            if csnap is None:
                return None
            found = _entry_for(
                getattr(csnap, "models", None) or [],
                _routed_names(str(getattr(child, "default_model", "") or "")),
            )
            win = _window_of(found) if found is not None else None
            if not win:
                return None
            windows.append(win)
        return min(windows)
    except Exception:  # noqa: BLE001 — unknown stays unknown
        return None


def probed_entry_details(registry: Any, sampler: Any, provider: str, model: str) -> dict[str, Any]:
    """Cached probe details for ``(provider, model)``: ``loaded_ctx`` (active
    ``context_length`` when loaded, e.g. Ollama ``/api/ps``),
    ``max_model_len`` (probed model max, e.g. Ollama ``/api/show`` or vLLM),
    and VRAM-spill telemetry (``size_bytes``, ``vram_bytes``, ``vram_spilled``,
    ``vram_ratio``). Pure cached read; never a request; never raises."""
    out: dict[str, Any] = {
        "loaded_ctx": None,
        "max_model_len": None,
        "size_bytes": None,
        "vram_bytes": None,
        "vram_spilled": False,
        "vram_ratio": None,
    }
    try:
        if registry is None or sampler is None:
            return out
        wanted = str(model or "").strip()
        if not wanted:
            return out
        from .registry import FleetRegistry

        node_id = FleetRegistry._node_id_for(provider)
        if not node_id:
            return out
        node = registry.get(node_id)
        if node is None or not getattr(node, "enabled", True) or getattr(node, "parent_id", ""):
            return out
        snap = _snapshot(sampler, node)
        if snap is None:
            return out
        entry = _entry_for(getattr(snap, "models", None) or [], [wanted])
        if entry is None:
            return out
        ctx = getattr(entry, "context_length", None)
        if getattr(entry, "loaded", False) and isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
            out["loaded_ctx"] = ctx
        mml = getattr(entry, "max_model_len", None)
        if isinstance(mml, int) and not isinstance(mml, bool) and mml > 0:
            out["max_model_len"] = mml
        sb = getattr(entry, "size_bytes", None)
        vb = getattr(entry, "vram_bytes", None)
        if isinstance(sb, int) and not isinstance(sb, bool) and sb > 0:
            out["size_bytes"] = sb
        if isinstance(vb, int) and not isinstance(vb, bool) and vb >= 0:
            out["vram_bytes"] = vb
        stored_ratio = getattr(entry, "vram_ratio", None)
        stored_spilled = getattr(entry, "vram_spilled", None)
        if (
            isinstance(stored_ratio, (int, float))
            and not isinstance(stored_ratio, bool)
            and 0.0 <= float(stored_ratio) <= 1.0
        ):
            out["vram_ratio"] = round(float(stored_ratio), 4)
            out["vram_spilled"] = (
                bool(stored_spilled)
                if isinstance(stored_spilled, bool)
                else float(stored_ratio) < 1.0
            )
        else:
            spilled, ratio = vram_spill_telemetry(out["size_bytes"], out["vram_bytes"])
            out["vram_spilled"] = spilled
            out["vram_ratio"] = ratio
    except Exception:  # noqa: BLE001
        pass
    return out


def probed_loaded(registry: Any, sampler: Any, provider: str, model: str) -> bool | None:
    """Cached loaded-in-memory flag for ``(provider, model)`` from the fleet
    sampler's latest snapshot (or proxy deployment snapshots). ``None`` when
    unknown. Pure cached read; never makes a network request; never raises."""
    try:
        if registry is None or sampler is None:
            return None
        wanted = str(model or "").strip()
        if not wanted:
            return None
        from .registry import FleetRegistry

        node_id = FleetRegistry._node_id_for(provider)
        if not node_id:
            return None
        node = registry.get(node_id)
        if node is None or not getattr(node, "enabled", True) or getattr(node, "parent_id", ""):
            return None
        snap = _snapshot(sampler, node)
        if snap is None:
            return None
        entry = _entry_for(getattr(snap, "models", None) or [], [wanted])
        if entry is not None and isinstance(getattr(entry, "loaded", None), bool):
            return bool(entry.loaded)
        alias = str(getattr(entry, "id", "") or "") if entry is not None else wanted
        children_of = getattr(registry, "children_of", None)
        kids = list(children_of(node_id)) if callable(children_of) else []
        deployments = [c for c in kids if str(getattr(c, "alias", "") or "").strip() == alias]
        if not deployments:
            return None
        seen_false = False
        for child in deployments:
            csnap = _snapshot(sampler, child)
            if csnap is None:
                continue
            found = _entry_for(
                getattr(csnap, "models", None) or [],
                _routed_names(str(getattr(child, "default_model", "") or "")),
            )
            val = getattr(found, "loaded", None) if found is not None else None
            if val is True:
                return True
            if val is False:
                seen_false = True
        return False if seen_false else None
    except Exception:  # noqa: BLE001
        return None


__all__ = ["probed_window", "probed_entry_details", "probed_loaded", "vram_spill_telemetry"]
