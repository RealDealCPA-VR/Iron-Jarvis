"""Provider connection routes: keys, OAuth, models, rescan.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio
import copy
import html as _html
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from ...core.failures import plain_failure
from ...providers.reasoning import reasoning_default, reasoning_levels
from ...providers import subscription_clis as _SUBS

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel
from typing import Any, Callable

from ...core import http as _http
from ..schemas import ConnectionKeyBody, OAuthCompleteBody


# --------------------------------------------------------------------------- #
#  The model catalog cache (v1.332.0)
# --------------------------------------------------------------------------- #

#: Bumped by :func:`invalidate_model_catalog` — every change that can change a
#: catalog row and is not visible in the fingerprint itself (a key saved, a
#: setting written, Re-detect, an endpoint added, an Iron-Proxy account list).
_CATALOG_GEN = 0
_CATALOG_GEN_LOCK = threading.Lock()
#: The most discovery calls asked at once while a catalog is built.
_DISCOVERY_WORKERS = 8
#: The Ollama and Custom settings slots are listed twice: as their own provider
#: and as a fleet endpoint (``fleet/registry.seeded``), which reads the same
#: vault key (``custom_api_key``). A change to one is a change to both.
_SLOT_TWINS = {
    "ollama": "fleet-ollama",
    "custom": "fleet-custom",
    "fleet-ollama": "ollama",
    "fleet-custom": "custom",
}


def invalidate_model_catalog(*, discovery: bool = False, provider: str = "") -> None:
    """Make the next catalog read rebuild (v1.332.0). ``discovery=True`` also
    forgets the live model lists (only ``provider``'s, and its settings-slot
    twin's, when one is named), so the rebuild asks those servers again
    (Re-detect, a connection or an endpoint changed). Returns at once."""
    global _CATALOG_GEN
    with _CATALOG_GEN_LOCK:
        _CATALOG_GEN += 1
    if discovery:
        try:
            from ...providers import discovery as _discovery

            _discovery.clear(provider)
            twin = _SLOT_TWINS.get(provider)
            if twin:
                _discovery.clear(twin)
        except Exception:  # noqa: BLE001 — an invalidation never breaks a route
            pass


class _AvailabilitySnapshot:
    """The provider manager, with ``available`` / ``inherited_from`` asked at
    most ONCE per provider during one catalog build (v1.332.0).

    The old build asked ``available()`` once per ROW (vault reads each time)
    and could stamp two rows of one provider with two different answers if a
    sign-in landed mid-build. The answers it recorded are also the catalog's
    fingerprint: the cached rows are served only while every one of them still
    reads the same, so a provider that goes away is never shown as available
    from the cache, and one that comes back is never hidden by it. Everything
    else passes through to the manager."""

    def __init__(self, providers: Any) -> None:
        self._p = providers
        self._lock = threading.Lock()
        self.availability: dict[str, bool] = {}
        self.inherited: dict[str, Any] = {}

    def available(self, name: str) -> bool:
        with self._lock:
            if name in self.availability:
                return self.availability[name]
        value = bool(self._p.available(name))
        with self._lock:
            return self.availability.setdefault(name, value)

    def inherited_from(self, name: str) -> Any:
        with self._lock:
            if name in self.inherited:
                return self.inherited[name]
        value = self._p.inherited_from(name)
        with self._lock:
            return self.inherited.setdefault(name, value)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._p, attr)


def _ask(fn: Callable[[str], Any], name: str) -> Any:
    try:
        return ("ok", fn(name))
    except Exception as exc:  # noqa: BLE001 — a fault is an answer that differs
        return ("error", type(exc).__name__)


class _CatalogEntry:
    __slots__ = ("gens", "availability", "inherited", "rows", "at")

    def __init__(self, gens: tuple, snap: _AvailabilitySnapshot, rows: list, at: float) -> None:
        self.gens = gens
        self.availability = {n: ("ok", v) for n, v in snap.availability.items()}
        self.inherited = {n: ("ok", v) for n, v in snap.inherited.items()}
        self.rows = rows
        self.at = at


class ModelCatalog:
    """``selectable_models`` for one platform, built once and shared by
    ``GET /models``, the templates' requirement check and the browser
    sidebar (v1.332.0).

    A read serves the cached rows while the FINGERPRINT still matches — the
    generations of everything that changes rows (:func:`invalidate_model_catalog`,
    the fleet registry's revision, the CLI presence memo, the Claude catalog,
    discovery, the endpoint settings) AND every availability answer the build
    used. A mismatch rebuilds before answering. A match older than
    :attr:`ttl_s` is served as it is while ONE rebuild runs behind it. Builds
    are single-flight, and every caller gets its own deep copy (callers edit
    rows)."""

    ttl_s = 60.0

    def __init__(self, platform: Any) -> None:
        self._lock = threading.Lock()  # _entry and _refreshing
        self._build_lock = threading.Lock()  # one build at a time
        self._entry: _CatalogEntry | None = None
        self._refreshing = False
        #: How many times the rows were built (tests count these).
        self.builds = 0
        iron_proxy = getattr(platform, "iron_proxy", None)
        listen = getattr(iron_proxy, "add_accounts_listener", None)
        if callable(listen):
            try:
                listen(invalidate_model_catalog)
            except Exception:  # noqa: BLE001 — the fingerprint still covers availability
                pass

    @staticmethod
    def _gens(d) -> tuple:
        from ...providers import claude_models, codex_models, discovery
        from ...providers import manager as _manager

        cfg = d.platform.config
        fleet = getattr(d, "fleet", None)
        return (
            _CATALOG_GEN,
            getattr(fleet, "revision", None),
            _manager._CLI_PRESENCE_GEN,  # noqa: SLF001
            getattr(claude_models, "_mem_at", None),
            # v1.424.0 (D2): Codex's own model list moved (read behind).
            codex_models.generation(),
            discovery.generation(),
            getattr(cfg, "ollama_base_url", None),
            getattr(cfg, "ollama_model", None),
            getattr(cfg, "custom_base_url", None),
            getattr(cfg, "custom_model", None),
        )

    def _matches(self, d, entry: _CatalogEntry) -> bool:
        if self._gens(d) != entry.gens:
            return False
        providers = d.platform.providers
        for name, answer in entry.availability.items():
            got = _ask(providers.available, name)
            if got[0] == "ok":
                got = ("ok", bool(got[1]))
            if got != answer:
                return False
        for name, answer in entry.inherited.items():
            if _ask(providers.inherited_from, name) != answer:
                return False
        return True

    def rows(self, d) -> list[dict[str, Any]]:
        entry = self._entry
        if entry is not None and self._matches(d, entry):
            if time.monotonic() - entry.at >= self.ttl_s:
                self._refresh_behind(d)
            return copy.deepcopy(entry.rows)
        return copy.deepcopy(self._build(d).rows)

    #: Providers whose rows come from on-disk DETECTION rather than from
    #: ``available()`` (the Grok CLI) or are decided by it (the subscription
    #: CLIs): asked before every build so a sign-in or sign-out moves the
    #: fingerprint even when no curated row names them.
    _WATCHED = ("grok-cli", "claude-cli", "codex-cli")

    def _build(self, d) -> _CatalogEntry:
        with self._build_lock:
            entry = self._entry
            if (
                entry is not None
                and time.monotonic() - entry.at < self.ttl_s
                and self._matches(d, entry)
            ):
                return entry  # built while this caller waited for the lock
            gens = self._gens(d)  # BEFORE the build: a change during it rebuilds
            snap = _AvailabilitySnapshot(d.platform.providers)
            for name in self._WATCHED:
                try:
                    snap.available(name)
                except Exception:  # noqa: BLE001 — not watched, then
                    pass
            rows = build_selectable_models(d, providers=snap)
            entry = _CatalogEntry(gens, snap, rows, time.monotonic())
            with self._lock:
                self._entry = entry
                self.builds += 1
            return entry

    def _refresh_behind(self, d) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def _run() -> None:
            try:
                self._build(d)
            except Exception:  # noqa: BLE001 — the next read builds in the open
                import logging

                logging.getLogger(__name__).debug(
                    "background model catalog build failed", exc_info=True
                )
            finally:
                with self._lock:
                    self._refreshing = False

        try:
            threading.Thread(target=_run, name="model-catalog", daemon=True).start()
        except Exception:  # noqa: BLE001
            with self._lock:
                self._refreshing = False


_CATALOGS_LOCK = threading.Lock()


def model_catalog(d) -> ModelCatalog:
    """The platform's one :class:`ModelCatalog` (made on first use)."""
    platform = d.platform
    cat = getattr(platform, "_model_catalog", None)
    if isinstance(cat, ModelCatalog):
        return cat
    with _CATALOGS_LOCK:
        cat = getattr(platform, "_model_catalog", None)
        if not isinstance(cat, ModelCatalog):
            cat = ModelCatalog(platform)
            platform._model_catalog = cat  # noqa: SLF001
        return cat


def selectable_models(d) -> list[dict[str, Any]]:
    """Every {provider, model} the pickers offer, with availability flags.

    Extracted from GET /models (v1.128.0) so the templates requirements
    engine checks pinned models against EXACTLY what the pickers show —
    a narrower list would raise false “not connected” warnings.

    v1.332.0: served from the platform's :class:`ModelCatalog` (the same
    rows, in the same order, built by :func:`build_selectable_models`); the
    caller owns the list it gets."""
    return model_catalog(d).rows(d)


def _run_concurrently(jobs: list[Callable[[], Any]]) -> list[Any]:
    """Run ``jobs`` at once (at most :data:`_DISCOVERY_WORKERS`) and return
    their results IN THE ORDER GIVEN. A job that raises answers its exception."""

    def _safe(job: Callable[[], Any]) -> Any:
        try:
            return job()
        except Exception as exc:  # noqa: BLE001 — merged as "nothing learned"
            return exc

    if len(jobs) <= 1:
        return [_safe(j) for j in jobs]
    with ThreadPoolExecutor(
        max_workers=min(_DISCOVERY_WORKERS, len(jobs)), thread_name_prefix="model-discovery"
    ) as pool:
        return list(pool.map(_safe, jobs))


def build_selectable_models(d, *, providers: Any = None) -> list[dict[str, Any]]:
    """The catalog rows, built NOW (uncached). ``providers`` defaults to the
    platform's manager; the cache passes an :class:`_AvailabilitySnapshot`."""
    from ...agents.dynamic import available_models

    if providers is None:
        providers = d.platform.providers
    # Hide the internal offline 'mock' model — not a selectable option in
    # the pickers (it stays the engine's silent fallback).
    models = [m for m in available_models() if m.get("provider") != "mock"]
    # Config-driven entries LIGHT UP once configured: the local model and
    # the custom endpoint appear in every picker (topbar switcher, New
    # Session, per-terminal AI) without hardcoding dead options.
    cfg = d.platform.config
    if cfg.ollama_base_url:
        models.append({"provider": "ollama", "model": cfg.ollama_model})
    if cfg.custom_base_url:
        models.append(
            {"provider": "custom", "model": cfg.custom_model or "default"}
        )
    # OpenCode CLI: ONLY the models that genuinely run on the user's own
    # hardware. Its hosted tier and any paid passthrough alias are excluded
    # upstream, so a picker can never offer a model this provider refuses.
    try:
        if providers.available("opencode-cli"):
            for entry in providers._opencode_allowed():  # noqa: SLF001
                models.append({"provider": "opencode-cli", "model": entry})
    except Exception:  # noqa: BLE001 — a picker never breaks on detection
        pass
    # LIVE DISCOVERY: ask each CONNECTED provider what it actually serves
    # (cached ~10 min). Discovered ids are ADDED; curated ids drop only when
    # the live list is non-empty (a failed probe — e.g. an OAuth token that
    # can't list models — degrades safely to the curated set).
    # v1.332.0: every provider below AND every fleet endpoint is asked AT THE
    # SAME TIME (they were asked one after another, so a picker load waited
    # for the sum of every server's answer); the answers are merged in the
    # original order, so the rows are exactly what the serial loop produced.
    from ...providers import discovery as _discovery

    discovering: list[str] = []
    for prov in ("anthropic", "openai", "google", "xai", "openrouter", "ollama", "custom"):
        try:
            if providers.available(prov):
                discovering.append(prov)
        except Exception:  # noqa: BLE001 — discovery must never break the picker
            continue
    try:
        nodes = list(d.fleet.routable_nodes())
    except Exception:  # noqa: BLE001 — a fleet fault never breaks the picker
        nodes = []

    def _provider_job(prov: str) -> Callable[[], Any]:
        return lambda: _discovery.discover_models(
            prov,
            lambda p=prov: providers._cred(p),  # noqa: SLF001
            base_url=(
                cfg.ollama_base_url
                if prov == "ollama"
                else cfg.custom_base_url
                if prov == "custom"
                else ""
            ),
        )

    def _node_job(node: Any) -> Callable[[], Any]:
        if getattr(node, "source", "") == "peer":
            # Next leaps 42-a: a paired computer's server lists what that
            # computer said it shares (its last answer), never a request.
            return lambda n=node: list(d.fleet.peer_models(n.id))

        def _cred(n=node):  # noqa: ANN202 — the node's vault key, read when asked
            # The gateway-key fix: THE key lookup (endpoint_auth.node_key,
            # through the registry when it has one — the chat adapter's own).
            lookup = getattr(d.fleet, "key_for", None)
            if callable(lookup):
                return lookup(n) or None
            from ...fleet.endpoint_auth import node_key

            return node_key(n, d.platform.secrets.get) or None

        protocol = getattr(node, "protocol", "openai") or "openai"
        extra: dict[str, Any] = {}
        if protocol != "openai":
            extra["protocol"] = protocol
        # The gateway-key fix: a node known NOT to be Ollama (a LiteLLM
        # gateway) is never asked Ollama's /api/tags when its listing fails.
        # Passed only when known, so the call is unchanged otherwise.
        try:
            ollama_ok = d.fleet.ollama_style_ok(node.base_url)
        except Exception:  # noqa: BLE001 — unknown (an older registry)
            ollama_ok = None
        if ollama_ok is not None:
            extra["ollama_ok"] = ollama_ok
        return lambda: _discovery.discover_models(
            f"fleet-{node.id}", _cred, base_url=node.base_url, **extra
        )

    answers = _run_concurrently(
        [_provider_job(p) for p in discovering] + [_node_job(n) for n in nodes]
    )
    for prov, live in zip(discovering, answers[: len(discovering)]):
        try:
            if isinstance(live, Exception) or not live:
                continue
            live_set = set(live)
            models = [
                m for m in models
                if m["provider"] != prov or m["model"] in live_set
            ]
            known = {m["model"] for m in models if m["provider"] == prov}
            for mid in live:
                if mid not in known:
                    models.append({"provider": prov, "model": mid})
        except Exception:  # noqa: BLE001 — discovery must never break the picker
            continue
    # CUSTOM ENDPOINTS (fleet nodes marked routable): each one is its own
    # provider ("fleet-<id>"), so EVERY endpoint the user added shows in
    # every picker — not just the single legacy custom slot. `name` carries
    # the user's label so pickers can render it instead of the raw id.
    # Per-endpoint live discovery reuses the same URL-keyed cache, asked the
    # way the endpoint chats (v1.332.0: it was never actually asked before);
    # an endpoint that lists nothing keeps its default model.
    # v1.350.1: a proxy's /v1/models answers every ALIAS in its config —
    # names it no longer runs, several names for one server, embedding
    # models that cannot chat. `fleet.picker.picker_rows` keeps one row per
    # real deployment (the sampler's topology children say where each alias
    # routes) with the other names in `aliases` (templates accept them), and
    # drops embedding models; never the endpoint's own default model.
    from ...fleet.picker import picker_rows as _picker_rows

    try:
        for node, ids in zip(nodes, answers[len(discovering):]):
            prov = f"fleet-{node.id}"
            label = node.label or node.id
            peer = getattr(node, "source", "") == "peer"
            if peer and (isinstance(ids, Exception) or not ids):
                continue  # next leaps 42-a: it shares nothing now, no made-up row
            if isinstance(ids, Exception) or not ids:
                ids = [node.default_model or "default"]
            try:
                children = d.fleet.children_of(node.id)
            except Exception:  # noqa: BLE001 — no topology: names kept as listed
                children = []
            for row in _picker_rows(ids, default_model=node.default_model or "", children=children):
                entry = {
                    "provider": prov,
                    "model": row["model"],
                    "name": label,
                    "source": "endpoint",
                }
                if row["aliases"]:
                    entry["aliases"] = row["aliases"]
                if peer:
                    # Next leaps 42-a: "qwen3-coder · on desk" (VOCABULARY.md).
                    computer = label.split(" · ")[0]
                    entry["source"] = "peer"
                    entry["peer"] = computer
                    entry["label"] = f"{row['model']} · on {computer}"
                models.append(entry)
    except Exception:  # noqa: BLE001 — a fleet fault never breaks the picker
        pass
    # THE CLAUDE SUBSCRIPTION'S OWN PICKER (v1.300.0): claude-cli lists the
    # models the logged-in account offers (the CLI's `initialize` handshake,
    # cached; the pinned table when it fails) after its "subscription" row
    # (= the CLI's default, no --model). A keyless `anthropic` is SERVED by
    # claude-cli (manager.inherited_from), so it lists the very same rows
    # FIRST and keeps every curated id the catalog does not cover after them
    # (claude-sonnet-4-6 still runs through the CLI, and templates pinned to it
    # are checked against this list). Never blocks: claude_catalog() serves
    # the cache and refreshes behind it.
    try:
        models = _with_claude_catalog(d, models, providers=providers)
    except Exception:  # noqa: BLE001 — the picker never breaks on the catalog
        pass
    # CODEX'S OWN LIST (v1.424.0, D2): the codex-cli subscription lists the
    # models Codex itself offers the signed-in account (``codex_models``: its
    # models_cache.json, read off the loop and cached) after its
    # "subscription" row, with Codex's own names and the plan's default
    # marked; a keyless `openai` SERVED by codex-cli lists exactly those
    # models (the curated API ids — gpt-4o & co. — are not ones a ChatGPT
    # plan runs, and a pick of one failed inside Codex). Nothing read (no
    # Codex, no list yet): today's rows exactly.
    try:
        models = _with_codex_catalog(models, providers=providers)
    except Exception:  # noqa: BLE001 — the picker never breaks on the catalog
        pass
    # Honesty flag: which entries the user can ACTUALLY run right now
    # (provider connected/configured). Pickers show available ones first
    # and grey/hide the rest — no more dead options that silently fail.
    for m in models:
        try:
            m["available"] = bool(providers.available(m["provider"]))
        except Exception:  # noqa: BLE001
            m["available"] = False
    # Locally-installed CLI providers (e.g. the `grok` CLI) are DETECTED on
    # disk, not configured — so a CLI a user just installed surfaces in every
    # picker automatically, no restart. Detection is live + cheap and never
    # raises; each entry carries its own freshly-computed `available` flag.
    try:
        from ...providers.cli_detect import detect_cli_providers

        for dm in detect_cli_providers(configured={"ollama": cfg.ollama_base_url}):
            avail = bool(dm.available)
            if avail and dm.provider == "ollama":
                # v1.353.0 (G34): ONE truth with the router. A running Ollama
                # whose address is not saved is refused by name on every turn
                # (ProviderManager.available('ollama') is False until
                # ollama_base_url is set), so listing its models as pickable
                # offered a press that could only fail. They stay listed,
                # greyed, until the one press (or Connections) saves it.
                try:
                    avail = bool(providers.available("ollama"))
                except Exception:  # noqa: BLE001 — unsure = not pickable
                    avail = False
            models.append(
                {
                    "provider": dm.provider,
                    "model": dm.model,
                    "name": dm.name,
                    "available": avail,
                    "source": "cli",
                }
            )
    except Exception:  # noqa: BLE001 — detection must never break the picker
        pass
    # WHERE DOES THIS RUN? (v1.148.0) Every picker had to guess, and none of
    # them did — so a local 14B and a metered frontier model looked identical
    # in the list. `kind` is the same classification /health serves
    # ("local" | "cli" | "api"), from the one definition in providers.local, and
    # `size_b` is the parameter count parsed out of the id so a local fleet can
    # be ordered smallest-first the way the router now orders it.
    from ...providers.egress import stays_on_this_network
    from ...providers.local import is_local_provider, model_size_b

    # v1.352.0 re-review (G21): WHERE each row really runs, by the predicate
    # the reply's receipt reads (`egress.stays_on_this_network`, the local-only
    # lock's). `kind` keeps the routing CLASS: a fleet node or a custom URL is
    # "local" there even when the user pointed it at a cloud server (an
    # Anthropic-compatible API, a hosted Ollama), and the model menu used to
    # call that row "local · no charge per message" while the reply's receipt
    # said "cloud". Pure (no DNS, no probe). v1.362.0: one answer per
    # (provider, MODEL) — a model proxy on the user's network can send one
    # name to a cloud service (fleet/upstreams.py), and that row is cloud.
    _where: dict[tuple[str, str], bool] = {}

    def _on_this_network(prov: str, model: str) -> bool:
        key = (prov, model)
        if key not in _where:
            _where[key] = bool(stays_on_this_network(prov, providers, cfg, model))
        return _where[key]

    _fleet = getattr(d, "fleet", None)
    _sampler = getattr(d, "fleet_sampler", None) or getattr(getattr(d, "platform", None), "fleet_sampler", None)
    _pin_windows = getattr(cfg, "model_context_windows", None)
    if not isinstance(_pin_windows, dict):
        _pin_windows = {}

    def _model_capability(prov: str, model: str) -> dict[str, Any]:
        fn = getattr(_fleet, "model_capability", None)
        if not callable(fn):
            return {}
        try:
            return dict(fn(prov, model) or {})
        except Exception:  # noqa: BLE001 — not known, never breaks the picker
            return {}

    def _pos_int(v: Any) -> "int | None":
        if isinstance(v, bool):
            return None
        try:
            n = int(v)
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None

    def _cached_context_window(prov: str, model: str, existing: Any) -> "int | None":
        got = _pos_int(existing)
        if got is not None:
            return got
        for key in (f"{prov}::{model}", model, prov):
            if key and key in _pin_windows:
                pin = _pos_int(_pin_windows.get(key))
                if pin is not None:
                    return pin
        mfn = getattr(providers, "measured_context_window", None)
        if callable(mfn):
            try:
                meas = _pos_int(mfn(prov, model))
                if meas is not None:
                    return meas
            except Exception:  # noqa: BLE001
                pass
        if _fleet is not None and (prov.startswith("fleet-") or prov in ("ollama", "custom")):
            caps_fn = getattr(_fleet, "model_caps", None)
            if callable(caps_fn):
                try:
                    stated = _pos_int((caps_fn(prov, model) or {}).get("context_window"))
                    if stated is not None:
                        return stated
                except Exception:  # noqa: BLE001
                    pass
            try:
                from ...fleet.windows import probed_entry_details, probed_window

                details = probed_entry_details(_fleet, _sampler, prov, model)
                if details.get("loaded_ctx"):
                    return details["loaded_ctx"]
                win = probed_window(_fleet, _sampler, prov, model)
                if win:
                    return win
            except Exception:  # noqa: BLE001
                pass
        return None

    def _cached_loaded(prov: str, model: str) -> bool:
        if _fleet is None or _sampler is None:
            return False
        try:
            from ...fleet.windows import probed_loaded

            return bool(probed_loaded(_fleet, _sampler, prov, model))
        except Exception:  # noqa: BLE001
            return False

    for m in models:
        prov = str(m.get("provider") or "")
        model_id = str(m.get("model") or "")
        m["kind"] = (
            "local"
            if is_local_provider(prov)
            else "cli"
            if prov in _SUBS.PROVIDER_SET  # v1.426.0 (E5): THE table
            else "api"
        )
        m["on_this_network"] = _on_this_network(prov, model_id)
        m["size_b"] = model_size_b(model_id)
        # v1.230.0 (U5): a keyless API provider served through the logged-in
        # CLI is flat-rate — the picker says "included", not "metered". Same
        # answer /health and /connections give (manager.inherited_from).
        try:
            m["inherited_from"] = providers.inherited_from(prov)
        except Exception:  # noqa: BLE001 — never breaks the picker
            m["inherited_from"] = None
        # v1.263.0: the reasoning levels this model offers (empty = none), so
        # the chat composer shows the control only where it does something.
        m["reasoning"] = list(reasoning_levels(prov, model_id))
        # v1.424.0 (D8) + v1.791.0 (Phase 3): local/endpoint rows carry
        # per-model capability (`tool_use`/`vision`), non-blocking cached
        # `loaded` state from the fleet sampler (omitted when unloaded/unknown),
        # and `context_window` (omitted when unknown) — strictly BEFORE
        # `reasoning_default`, which stays LAST on every row.
        if prov.startswith("fleet-"):
            view = _model_capability(prov, model_id)
            m["tool_use"] = view.get("tool_use")
            m["vision"] = view.get("vision")
        elif prov in ("ollama", "custom"):
            view = _model_capability(prov, model_id)
            if view.get("tool_use") is not None:
                m["tool_use"] = view.get("tool_use")
            if view.get("vision") is not None:
                m["vision"] = view.get("vision")
        if prov.startswith("fleet-") or prov in ("ollama", "custom"):
            if _cached_loaded(prov, model_id):
                m["loaded"] = True
        ctx_win = _cached_context_window(prov, model_id, m.get("context_window"))
        if ctx_win is not None:
            m["context_window"] = ctx_win
        # v1.330.0: the level that model runs at when NOTHING is sent ("" =
        # unknown, never a guess), so the chip can say it with no pick. A
        # keyless API provider served through a CLI runs on that CLI's own
        # settings, so it is unknown there. Added LAST on the row.
        m["reasoning_default"] = reasoning_default(
            prov,
            model_id,
            served_by=m.get("inherited_from") or None,
        )
    return models


def _claude_rows(provider: str, cat: dict) -> list[dict[str, Any]]:
    from ...providers.claude_models import newer_than_offered

    # v1.640.0: newer models this PC's Claude Code does not offer yet (it is
    # out of date). Each row carries it so the menu can offer the update.
    newer = newer_than_offered(cat)
    rows: list[dict[str, Any]] = []
    for r in cat.get("models") or []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        rows.append(
            {
                "provider": provider,
                "model": r["id"],
                "id": r["id"],
                "label": r.get("label") or r["id"],
                "description": r.get("description") or "",
                "native": r.get("native"),
                "context_window": r.get("context_window"),
                "usage_credits": bool(r.get("usage_credits")),
                "pinned": bool(r.get("pinned")),
                "cli_default": bool(r.get("default")),
                **({"cli_newer": list(newer)} if newer else {}),
            }
        )
    return rows


def _claude_bare(model: Any) -> str:
    """A Claude id lower-cased with any ``[1m]`` suffix stripped ("" = none)."""
    from ...providers.claude_models import _strip_1m

    return _strip_1m(str(model or "").strip()).lower()


def _claude_block(
    provider: str, cat: dict, curated: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The catalog rows FIRST (live picker order, their label/1M/credits),
    then every curated row the catalog does not already cover — deduplicated
    by canonical id, so a ``[1m]`` variant or a picker alias never doubles a
    model. Dropping the curated rows instead (the first v1.300.0 cut) took
    ``claude-sonnet-4-6`` & co. out of the list templates are checked against
    (``analyze_requirements``), though those ids run live through claude-cli."""
    from ...providers.claude_models import PINNED_ALIASES

    block = _claude_rows(provider, cat)
    by_id = {row["id"]: row for row in block}
    #: key -> the row that answers for it (a catalog row, or a curated row kept)
    owner: dict[str, dict[str, Any]] = {}
    for r in cat.get("models") or []:
        if isinstance(r, dict) and r.get("id") in by_id:
            # its id, and the picker's own value ("sonnet", "…[1m]") RAW — the
            # live picker, not the pinned alias table, decides what "sonnet" is.
            for key in (_claude_bare(r.get("id")), _claude_bare(r.get("value"))):
                if key:
                    owner.setdefault(key, by_id[r["id"]])
    for m in curated:
        bare = _claude_bare(m.get("model"))
        keys = [k for k in dict.fromkeys((bare, PINNED_ALIASES.get(bare, bare))) if k]
        if not keys:
            continue
        cover = next((owner[k] for k in keys if k in owner), None)
        if cover is not None:
            # Folded into the row that covers it, but still ANSWERED for: a
            # template pinned to the curated id (``claude-haiku-4-5``, covered by
            # the dated catalog row) must not read "isn't connected"
            # (``templates.analyze_requirements`` accepts ``aliases``).
            name = str(m.get("model") or "")
            if name and name != cover.get("model") and name not in cover.setdefault("aliases", []):
                cover["aliases"].append(name)
            continue
        for k in keys:
            owner[k] = m
        block.append(m)
    return block


def _with_claude_catalog(
    d, models: list[dict[str, Any]], *, providers: Any = None
) -> list[dict[str, Any]]:
    if providers is None:
        providers = d.platform.providers
    catalog_fn = getattr(providers, "claude_catalog", None)
    if not callable(catalog_fn):
        return models
    inherited = providers.inherited_from("anthropic") == "claude-cli"
    if not (providers.available("claude-cli") or inherited):
        return models  # nothing to serve them: keep today's rows untouched
    cat = catalog_fn()
    if not _claude_rows("claude-cli", cat):
        return models
    served = ["claude-cli"] + (["anthropic"] if inherited else [])
    curated: dict[str, list[dict[str, Any]]] = {p: [] for p in served}
    out: list[dict[str, Any]] = []
    slot: dict[str, int] = {}  # where each provider's first curated row stood
    for m in models:
        prov = m.get("provider")
        keep_in_place = prov == "claude-cli" and m.get("model") in ("subscription", "default")
        if prov in curated and not keep_in_place:
            curated[prov].append(m)
            slot.setdefault(prov, len(out))
            continue
        out.append(m)
    # claude-cli's block goes after its subscription row (the CLI's default);
    # anthropic's where its curated rows stood (else at the end).
    at = {
        "claude-cli": next(
            (i + 1 for i, m in enumerate(out) if m.get("provider") == "claude-cli"),
            slot.get("claude-cli", len(out)),
        )
    }
    if inherited:
        at["anthropic"] = slot.get("anthropic", len(out))
    # the LATER slot first, so the earlier index is still right afterwards
    for prov in sorted(at, key=lambda p: at[p], reverse=True):
        out[at[prov]:at[prov]] = _claude_block(prov, cat, curated[prov])
    return out


def _codex_rows(provider: str, offered: list[dict[str, Any]], default: str) -> list[dict[str, Any]]:
    """Codex's offered models as picker rows for ``provider`` (v1.424.0):
    Codex's own name (``label``), its description and window, and
    ``cli_default`` on the model Codex starts on with no model named (the
    dashboard folds the "subscription" row onto it, as for Claude Code)."""
    return [
        {
            "provider": provider,
            "model": r["id"],
            "id": r["id"],
            "label": r["label"],
            "description": r.get("description") or "",
            "context_window": r.get("window"),
            "cli_default": bool(default) and r["id"] == default,
        }
        for r in offered
    ]


def _with_codex_catalog(models: list[dict[str, Any]], *, providers: Any) -> list[dict[str, Any]]:
    """``models`` with Codex's own list in place (v1.424.0, D2; see the call
    site). Never blocks: ``codex_models`` answers its last reading and
    refreshes it behind. Unchanged when nothing is read or nothing serves."""
    from ...providers import codex_models

    inherited = providers.inherited_from("openai") == "codex-cli"
    if not (providers.available("codex-cli") or inherited):
        return models  # nothing to serve them: keep today's rows untouched
    offered = codex_models.offered()
    if not offered:
        return models
    default = codex_models.default_model()
    out: list[dict[str, Any]] = []
    openai_at: "int | None" = None
    for m in models:
        prov = m.get("provider")
        if prov == "codex-cli" and m.get("model") not in ("subscription", "default"):
            continue  # a curated codex-cli id: Codex's own list replaces it
        if inherited and prov == "openai":
            # A keyless `openai` IS Codex: only what Codex runs is offered.
            if openai_at is None:
                openai_at = len(out)
            continue
        out.append(m)
    # codex-cli's block goes right after its "subscription" row (else at the
    # end); a served `openai`'s where its curated rows stood. The later slot
    # first, so the earlier index is still right afterwards.
    at = {
        "codex-cli": next(
            (i + 1 for i, m in enumerate(out) if m.get("provider") == "codex-cli"), len(out)
        )
    }
    if inherited:
        at["openai"] = openai_at if openai_at is not None else len(out)
    for prov in sorted(at, key=lambda p: at[p], reverse=True):
        out[at[prov]:at[prov]] = _codex_rows(prov, offered, default)
    return out


# --------------------------------------------------------------------------- #
#  "Fetch available models" for a custom endpoint (v1.328.0)
# --------------------------------------------------------------------------- #

#: The whole probe's bound, every path it tries included. A model list is one
#: small GET; a server that needs longer than this is not one to wait on.
_ENDPOINT_PROBE_TIMEOUT_S = 5.0
#: Most ids kept from one listing (a gateway can list thousands).
_ENDPOINT_PROBE_MAX_MODELS = 1000
#: The ways a server can be asked for its model list. ``openai`` is
#: ``GET /v1/models`` with a Bearer key (plus the /models and Ollama
#: fallbacks); ``anthropic`` (v1.329.0) is the Anthropic Models API: ``GET
#: /v1/models`` with ``x-api-key`` + ``anthropic-version``, paged by
#: ``after_id``. Listing is all this does. Since v1.329.0 (H3) a saved
#: endpoint carries the same word as its fleet node's ``protocol``, and
#: ``fleet/adapter.adapter_for`` then CHATS that way too, so a model listed the
#: Anthropic way also answers the Anthropic way.
_ENDPOINT_PROTOCOLS = ("openai", "anthropic")
#: The Anthropic Models API version header (the one stable value it documents).
_ANTHROPIC_VERSION = "2023-06-01"
#: Rows asked for per page, and the most pages followed. 10 x 100 = the same
#: 1,000-id ceiling as one OpenAI listing.
_ANTHROPIC_PAGE_LIMIT = 100
_ANTHROPIC_MAX_PAGES = 10


class EndpointModelsProbeBody(BaseModel):
    """``POST /connections/endpoints/models``. Every field has a default and is
    checked in the handler: a pydantic 422 echoes the offending input, and for
    a missing field that input is the whole body, key included."""

    base_url: str = ""
    api_key: str = ""
    protocol: str = "openai"


def _saved_endpoint_auth(d, url: str, typed_key: str) -> tuple[str, bool | None]:
    """``(key, ollama_ok)`` for a typed endpoint address (the gateway-key fix).

    The key is the one the user typed, else the saved key of the endpoint
    that IS this server (``FleetRegistry.key_for_url`` — a key only ever goes
    to the server it was saved for). ``ollama_ok`` is whether Ollama's own
    address may be asked (``FleetRegistry.ollama_style_ok``). BLOCKING (a
    vault read); never raises — an older or broken registry answers
    ``(typed_key, None)``, exactly the old call."""
    fleet = getattr(d, "fleet", None) or getattr(getattr(d, "platform", None), "fleet", None)
    key = typed_key
    ollama_ok: bool | None = None
    try:
        if not key and fleet is not None and callable(getattr(fleet, "key_for_url", None)):
            key = fleet.key_for_url(url) or ""
        if fleet is not None and callable(getattr(fleet, "ollama_style_ok", None)):
            ollama_ok = fleet.ollama_style_ok(url)
    except Exception:  # noqa: BLE001 — the old call, never a crash
        return typed_key, None
    return key, ollama_ok


def _probe_words(kind: str) -> str:
    """The one sentence the form shows for a failed probe. Never the URL or
    the key, never an exception's text (it can carry either)."""
    secs = max(1, round(_ENDPOINT_PROBE_TIMEOUT_S))
    return {
        "unreachable": "Could not reach that address. Check the URL and that the server is running.",
        "timeout": f"The server did not answer within {secs} second{'' if secs == 1 else 's'}.",
        "refused_key": "The server refused this key. Check the key and try again.",
        "needs_key": "The server asks for a key. Paste it in the API key box and try again.",
        "not_model_server": (
            "That address answered, but it does not look like a model server. "
            "Check the URL (it often ends in /v1)."
        ),
        "no_models": "The server answered but lists no models. Type the model id yourself.",
        "server_error": (
            "The server answered with an error. Try again in a moment, "
            "or type the model id yourself."
        ),
        "bad_address": "That is not a web address this app can open.",
    }.get(kind, "Could not ask that server for its models. Type the model id yourself.")


def _probe_fail(kind: str) -> dict[str, Any]:
    return {"models": [], "error": _probe_words(kind), "reason": kind}


class _ProbeFailure(Exception):
    """A Test's typed facts as the shape ``failure_words.friendly_error``
    reads (an HTTP ``status_code`` and the ``failed_provider``) — so the
    headline of a refused key or a server error is the SAME classifier every
    chat failure goes through, never a second wording."""

    def __init__(self, provider: str, status: "int | None") -> None:
        super().__init__(f"{provider} test answered {status}")
        self.failed_provider = provider
        self.status_code = status


#: v1.420.0 (C6.6): the fix each Test answer gets, said for the press that
#: asked (a Test, not a chat: no "Retry", no "this chat").
_TEST_FIX: dict[str, str] = {
    "unreachable": "Check your internet connection, then press Test again.",
    "http": "That says nothing about the key. Press Test again in a moment.",
    "not_connected": "Connect it on this page first.",
    "no_credential": "Paste a key and press Connect.",
    "unchecked": "There is no quick check for it. A chat with it shows it works.",
    "not_wired": "Your credentials stay saved in the vault, but no live check or tools are wired for this app yet.",
    "account": "Start a chat with it to check that it answers.",
    "inherited": "No API key is needed.",
    "own_server": "Verify tools on its row asks it now.",
    "demo": "It runs on this PC.",
}


def probe_test_words(result: dict[str, Any], provider: str, manager: Any = None) -> dict[str, str]:
    """``{title, fix, technical}`` for a connection Test (v1.420.0, C6.6) —
    read off the TYPED facts the registry and the probe answer (``kind``,
    ``status``, ``via``), never off the probe's own text. A refused key and
    an error status take their headline from ``failure_words.friendly_error``;
    ``technical`` is the probe's text, masked, for a failed Test only (it
    folds under Details). ``detail`` is left as it was for a headless caller.
    Never raises."""
    from ...providers import failure_words as fw

    try:
        from ...connections.specs import BUILTIN_SPECS

        ok = bool(result.get("ok"))
        kind = str(result.get("kind") or "")
        name = fw.plain_name(provider, manager) or provider
        if name == provider and provider in BUILTIN_SPECS:
            name = BUILTIN_SPECS[provider].display_name
        Name = fw.heading(name)
        technical = "" if (ok or kind == "not_wired") else fw.mask_failure_text(str(result.get("detail") or ""))[:400]
        title = ""
        if kind in ("refused_key", "http"):
            status = result.get("status")
            status = status if isinstance(status, int) and not isinstance(status, bool) else (
                401 if kind == "refused_key" else 500
            )
            # The review: a REFUSED key is classified as one whatever status
            # carried it — Google answers an invalid AI Studio key with a 400,
            # which the chat classifier reads as "answered with an error.
            # Retry, or pick another model for this chat". The real status
            # stays on the result for a headless caller.
            if kind == "refused_key" and status not in (401, 403):
                status = 401
            words = fw.friendly_error(_ProbeFailure(provider, status), provider=provider, manager=manager)
            title = str(words.get("title") or "")
            fix = str(words.get("fix") or "") if kind == "refused_key" else _TEST_FIX["http"]
            return {"title": title, "fix": fix, "technical": technical}
        if kind == "ok":
            return {"title": f"{Name} accepted the key", "fix": "", "technical": ""}
        if kind == "unreachable":
            title = f"Couldn't reach {name} to check the key"
        elif kind == "not_connected":
            title = f"{Name} isn't connected"
        elif kind == "no_credential":
            title = f"{Name} has no key saved"
        elif kind == "unchecked":
            title = f"{Name} is connected"
        elif kind == "not_wired":
            title = f"{Name} is not yet connected to tools"
        elif kind == "account":
            title = f"{Name} is connected through your ChatGPT account"
        elif kind == "inherited":
            via = fw.plain_name(str(result.get("via") or ""), manager) or "your plan"
            title = f"{Name} works through your {via} sign-in"
        elif kind == "own_server":
            title = "Your model server needs no key"
        elif kind == "demo":
            title = "The demo model is always ready"
        elif kind == "unknown":
            return {"title": "Iron Jarvis doesn't know this provider", "fix": "", "technical": technical}
        if title:
            return {"title": title, "fix": _TEST_FIX.get(kind, ""), "technical": technical}
        # An older registry or an injected prober with no kind: still a plain
        # line, never the raw text as the headline.
        if ok:
            return {"title": f"{Name} is connected", "fix": "", "technical": ""}
        return {
            "title": f"{Name} didn't pass the check",
            "fix": "Press Test again. If it keeps failing, connect it again with a working key.",
            "technical": technical,
        }
    except Exception:  # noqa: BLE001 — words are never a new failure
        return {"title": "", "fix": "", "technical": ""}


def _model_list_urls(base_url: str, *, ollama_ok: bool | None = None) -> list[str]:
    """Where a server keeps its model list, most likely first: the
    OpenAI-compatible ``<base>/v1/models`` (or ``<base>/models`` when the base
    already ends in /v1), then ``<base>/models``, then Ollama's own
    ``/api/tags`` for a host that predates its /v1 shim. A pasted chat or
    models URL is cut back to its base first. The gateway-key fix: Ollama's
    address is left out for a server known NOT to be Ollama (``ollama_ok``
    False — a saved LiteLLM gateway 404s every ``/api/*`` address)."""
    u = base_url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions", "/models"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    if u.endswith("/v1"):
        host = u[: -len("/v1")].rstrip("/")
        urls = [f"{u}/models"]
    else:
        host = u
        urls = [f"{u}/v1/models", f"{u}/models"]
    if ollama_ok is not False:
        urls.append(f"{host}/api/tags")
    return list(dict.fromkeys(urls))


def _model_ids(payload: Any) -> list[str] | None:
    """The model ids in one listing, or None when *payload* is not a listing.
    OpenAI shape ``{"data": [{"id"}]}``, Ollama ``{"models": [{"name"}]}``,
    or a bare list of ids / rows."""
    rows: Any = None
    if isinstance(payload, dict):
        for k in ("data", "models"):
            if isinstance(payload.get(k), list):
                rows = payload[k]
                break
    elif isinstance(payload, list):
        rows = payload
    if rows is None:
        return None
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        mid: Any = row
        if isinstance(row, dict):
            mid = next(
                (row[k] for k in ("id", "name", "model") if isinstance(row.get(k), str) and row[k].strip()),
                "",
            )
        if not isinstance(mid, str):
            continue
        mid = mid.strip()
        if not mid or len(mid) > 256 or any(ord(c) < 32 for c in mid) or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
        if len(out) >= _ENDPOINT_PROBE_MAX_MODELS:
            break
    if rows and not out:
        return None  # a list, but of nothing that names a model
    return out


def _probe_endpoint_models(
    base_url: str, key: str, *, timeout_s: float, ollama_ok: bool | None = None
) -> dict[str, Any]:
    """BLOCKING: ask one server for its model list (the route runs this in a
    worker thread). Stops at the first decisive answer: unreachable, timed
    out, or a refused key end the probe; a 404 / not-JSON / not-a-listing
    moves on to the next likely path. Redirects are not followed, so the key
    never travels to a host the user did not type."""
    import httpx

    from ...fleet.endpoint_auth import auth_headers

    deadline = time.monotonic() + timeout_s
    headers = {"Accept": "application/json", **auth_headers(key)}
    saw: set[str] = set()
    with _http.client(follow_redirects=False) as client:  # v1.332.0: shared TLS context
        for url in _model_list_urls(base_url, ollama_ok=ollama_ok):
            left = deadline - time.monotonic()
            if left <= 0:
                return _probe_fail("timeout")
            try:
                resp = client.get(url, headers=headers, timeout=left)
            except httpx.TimeoutException:
                return _probe_fail("timeout")
            except httpx.ConnectError:
                return _probe_fail("unreachable")
            except (httpx.InvalidURL, httpx.UnsupportedProtocol):
                return _probe_fail("bad_address")
            except httpx.HTTPError:
                saw.add("not_model_server")  # dropped mid-answer, odd protocol
                continue
            if resp.status_code in (401, 403):
                return _probe_fail("refused_key" if key else "needs_key")
            if resp.status_code >= 500:
                saw.add("server_error")
                continue
            if resp.status_code != 200:
                saw.add("not_model_server")
                continue
            try:
                payload = resp.json()
            except ValueError:
                saw.add("not_model_server")
                continue
            ids = _model_ids(payload)
            if ids is None:
                saw.add("not_model_server")
            elif not ids:
                saw.add("no_models")
            else:
                return {"models": ids, "error": None, "reason": None}
    for kind in ("no_models", "server_error", "not_model_server"):
        if kind in saw:
            return _probe_fail(kind)
    return _probe_fail("not_model_server")


def _anthropic_models_url(base_url: str) -> str:
    """The Anthropic Models API address for *base_url*: ``<base>/v1/models``,
    or ``<base>/models`` when the base already ends in /v1. A pasted messages
    or models URL is cut back to its base first."""
    u = base_url.strip().rstrip("/")
    for suffix in ("/messages", "/models"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    return f"{u}/models" if u.endswith("/v1") else f"{u}/v1/models"


def _anthropic_page(payload: Any) -> tuple[list[tuple[str, str]], bool, str] | None:
    """One page of the Anthropic Models API: ``([(id, display_name)],
    has_more, last_id)``, or None when *payload* is not that shape. Rows
    without a usable id are skipped (the same rules as ``_model_ids``)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return None
    rows: list[tuple[str, str]] = []
    for row in payload["data"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        mid = row["id"].strip()
        if not mid or len(mid) > 256 or any(ord(c) < 32 for c in mid):
            continue
        name = row.get("display_name")
        label = name.strip() if isinstance(name, str) else ""
        if len(label) > 256 or any(ord(c) < 32 for c in label):
            label = ""
        rows.append((mid, label))
    if payload["data"] and not rows:
        return None  # a list, but of nothing that names a model
    last = payload.get("last_id")
    last_id = last.strip() if isinstance(last, str) else ""
    if not last_id and rows:
        last_id = rows[-1][0]
    return rows, payload.get("has_more") is True, last_id


def _probe_anthropic_models(base_url: str, key: str, *, timeout_s: float) -> dict[str, Any]:
    """BLOCKING: ask an Anthropic-compatible server for its model list (the
    route runs this in a worker thread, under the same bound as the OpenAI
    probe). The key rides ONE ``x-api-key`` header to that server; redirects
    are not followed. Pages are followed by ``after_id`` while ``has_more``,
    at most ``_ANTHROPIC_MAX_PAGES``. A page that fails AFTER the first one
    keeps what was listed and says the list is ``partial`` (a short list
    must never read as the whole list)."""
    import httpx

    from ...fleet.endpoint_auth import auth_headers

    deadline = time.monotonic() + timeout_s
    headers = {"Accept": "application/json", **auth_headers(key, "anthropic")}
    url = _anthropic_models_url(base_url)
    ids: list[str] = []
    seen: set[str] = set()
    labels: dict[str, str] = {}
    after = ""
    partial = False

    def _done() -> dict[str, Any]:
        if not ids:
            return _probe_fail("no_models")
        return {
            "models": ids,
            "error": None,
            "reason": None,
            "protocol": "anthropic",
            "labels": labels,
            "partial": partial,
        }

    with _http.client(follow_redirects=False) as client:  # v1.332.0: shared TLS context
        for page in range(_ANTHROPIC_MAX_PAGES):
            first = page == 0
            left = deadline - time.monotonic()
            if left <= 0:
                if first:
                    return _probe_fail("timeout")
                partial = True
                return _done()
            params: dict[str, str | int] = {"limit": _ANTHROPIC_PAGE_LIMIT}
            if after:
                params["after_id"] = after
            failed: str | None = None
            try:
                resp = client.get(url, headers=headers, params=params, timeout=left)
            except httpx.TimeoutException:
                failed = "timeout"
            except httpx.ConnectError:
                failed = "unreachable"
            except (httpx.InvalidURL, httpx.UnsupportedProtocol):
                failed = "bad_address"
            except httpx.HTTPError:
                failed = "not_model_server"
            else:
                if resp.status_code in (401, 403):
                    failed = "refused_key" if key else "needs_key"
                elif resp.status_code >= 500:
                    failed = "server_error"
                elif resp.status_code != 200:
                    failed = "not_model_server"
            if failed is None:
                try:
                    parsed = _anthropic_page(resp.json())
                except ValueError:
                    parsed = None
                if parsed is None:
                    failed = "not_model_server"
            if failed is not None:
                if first:
                    return _probe_fail(failed)
                partial = True
                return _done()
            rows, has_more, last_id = parsed  # type: ignore[misc]
            for n, (mid, label) in enumerate(rows):
                if mid in seen:
                    continue
                seen.add(mid)
                ids.append(mid)
                if label and label != mid:
                    labels[mid] = label
                if len(ids) >= _ENDPOINT_PROBE_MAX_MODELS:
                    partial = has_more or n < len(rows) - 1
                    return _done()
            if not has_more:
                return _done()
            if not last_id or last_id == after:
                partial = True  # says there is more but gives no way to it
                return _done()
            after = last_id
    partial = True  # still has_more after the last page we follow
    return _done()


def rescan_providers(d) -> dict[str, Any]:
    """The body of ``POST /providers/rescan`` (v1.344.0, lifted so the route
    and the ``provider_rescan`` tool share ONE rescan). ``d`` is the deps
    object or anything with a ``.platform``. BLOCKING (PATH scans and the
    sign-in probes): the route is a sync def on the threadpool, a tool calls
    it through ``asyncio.to_thread``. Answers ``{"detected": rows}``.
    """
    from ...providers.cli_detect import detect_cli_providers, forget_detection_memos
    from ...providers.manager import invalidate_cli_presence

    # v1.311.0 review: the PATH lookup is memoised now (cli-binary-probe-
    # uncached-on-loop), so a CLI installed a moment ago would read "not
    # installed" until its entry expired. Re-detect means LOOK AGAIN: drop
    # the memo first (a sync route on the threadpool, so the scan is fine).
    # v1.332.0: and every other memo the catalog leans on: the Ollama
    # "not answering" and Grok fallback memos, every live model list, and
    # the catalog itself (again at the end, after the sign-in probes).
    invalidate_cli_presence()
    forget_detection_memos()
    # v1.386.0: and look for Git for Windows' bash again (the shell a
    # bash-written command runs in) — a Git installed a moment ago is found.
    from ...sandbox import git_bash

    git_bash.forget()
    invalidate_model_catalog(discovery=True)
    detected = detect_cli_providers(
        configured={"ollama": getattr(d.platform.config, "ollama_base_url", None)}
    )
    # v1.353.0 (G34): this scan IS the Ollama probe /health's `detected`
    # reads, so Re-detect turns the one press on (or off) at once.
    try:
        from ...providers import ollama_seen

        # v1.449.0 (item 21): the whole answer (installed / running / has a
        # model), so a Look again after installing Ollama ungreys the door's
        # download step at once. A repeated miss is free (the probe's memo).
        ollama_seen.probe_now(getattr(d.platform.config, "ollama_base_url", None))
    except Exception:  # noqa: BLE001 — a cache write never breaks the rescan
        pass
    # v1.358.0 (integrate, lane 8D review): Re-detect looks again for LM
    # Studio / llama.cpp on this PC too (blocking ≤ the probe bound, the two
    # asked side by side — this is a sync route on the threadpool), so a
    # server started a moment ago is offered at once, not after the cache's
    # 20 s.
    try:
        from ...providers import local_servers_seen

        local_servers_seen.probe_now()
    except Exception:  # noqa: BLE001 — a probe never breaks the rescan
        pass
    rows = [dm.as_dict() for dm in detected]
    # v1.234.0: the subscription CLIs are re-PROBED for sign-in here
    # (blocking is fine — this is a sync route on the threadpool), so
    # "Re-detect" after `/login` turns the row green without a restart.
    try:
        from ...providers.cli_auth import CLI_BINARIES, SIGN_IN_FIX, DEFAULT_PROBE

        for prov, binary in CLI_BINARIES.items():
            if not d.platform.providers._cli_binary_present(binary):  # noqa: SLF001
                continue
            st = DEFAULT_PROBE.refresh(binary)
            usable = st.signed_in is not False
            rows.append(
                {
                    "provider": prov,
                    "model": "subscription",
                    "name": "Claude Code CLI" if binary == "claude" else "Codex CLI",
                    "available": usable,
                    "source": "cli",
                    "base_url": None,
                    "exec_path": None,
                    "context_window": None,
                    # Readiness 12A (G33): the CLI's own words stay out (the
                    # probe's ``detail`` is for the log); the sentence names
                    # the one Sign in press, never a terminal recipe. The
                    # Connections page draws that press itself, in a line of
                    # its own outside the green "Rescan complete" note.
                    "detail": "" if usable else SIGN_IN_FIX[binary],
                    "signed_in": st.signed_in,
                }
            )
    except Exception:  # noqa: BLE001 — a probe fault never breaks the rescan
        pass
    invalidate_model_catalog()
    return {"detected": rows}


async def fetch_endpoint_models(d: Any, base_url: str, protocol: str = "openai", api_key: str = "") -> dict[str, Any]:
    """The body of ``POST /connections/endpoints/models`` (v1.438.0: lifted so
    chat's ``model_server_add`` / ``model_server_default`` read a server's
    OWN model list the same way — the saved key goes only to its own
    server). Raises ``HTTPException(400)`` for input the form should not
    have sent; every server answer is ``{models, error?, reason?}``."""
    url = (base_url or "").strip()
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        parts, host = None, None
    if parts is None or parts.scheme.lower() not in ("http", "https") or not host:
        raise HTTPException(
            status_code=400,
            detail="Enter the model server address first, starting with http:// or https://.",
        )
    protocol = (protocol or "openai").strip().lower()
    if protocol not in _ENDPOINT_PROTOCOLS:
        raise HTTPException(
            status_code=400,
            detail="Models can be listed for OpenAI-compatible or Anthropic-compatible servers only.",
        )
    key = (api_key or "").strip()
    if len(key) > 8192 or any(not 32 <= ord(c) < 127 for c in key):
        raise HTTPException(
            status_code=400,
            detail="That key has characters a web request cannot carry. Paste it again.",
        )
    # The gateway-key fix: an address the user saved, asked with no key
    # typed, is asked with ITS saved key (the box never shows a saved
    # key, so "Fetch available models" on a saved keyed gateway used to
    # 401). A typed key always wins. Off the loop: a vault read.
    key, ollama_ok = await asyncio.to_thread(_saved_endpoint_auth, d, url, key)
    if key:
        # v1.515.0 (lead review, the same rule as the Model servers page and
        # the Settings slot): a key, typed or saved, is never sent over plain
        # http to an address outside this network. Refused before the request.
        from .fleet import KEY_WOULD_TRAVEL_UNENCRYPTED, key_would_travel_unencrypted

        if key_would_travel_unencrypted(url):
            raise HTTPException(status_code=400, detail=KEY_WOULD_TRAVEL_UNENCRYPTED)
    if protocol == "anthropic":
        probe = _probe_anthropic_models
        kw: dict[str, Any] = {}
    else:
        probe = _probe_endpoint_models
        kw = {"ollama_ok": ollama_ok} if ollama_ok is not None else {}
    timeout_s = _ENDPOINT_PROBE_TIMEOUT_S
    try:
        # The thread's own per-request timeouts already sum under the
        # bound; this outer one is the backstop, and only ITS expiry earns
        # the timeout words.
        async with asyncio.timeout(timeout_s + 1.0) as cm:
            return await asyncio.to_thread(probe, url, key, timeout_s=timeout_s, **kw)
    except TimeoutError:
        if cm.expired():
            return _probe_fail("timeout")
        return _probe_fail("failed")
    except Exception:  # noqa: BLE001 — a probe fault is data, never a 500
        return _probe_fail("failed")


def check_key_first(d: Any, provider: str, key: str) -> dict[str, Any] | None:
    """Test a pasted key BEFORE it is stored (v1.445.0, the connect door's
    ``POST /connections/{p}/key?check=1``): the registry's own prober asked
    with the candidate key, answered in the Test route's words
    (``probe_test_words``). ``None`` = nothing to check with (unknown provider,
    no prober wired, an empty key) -- the caller stores the key as before.

    A wrong key used to be saved AND made the default first; the door's Test
    ran after, and by then the panel had gone with its error. BLOCKING (the
    probe is one small HTTPS request): the route is a sync def on the
    threadpool. The key itself never reaches the answer (the probe scrubs
    it). Never raises."""
    conns = d.platform.connections
    try:
        spec = conns.get_spec(provider)
    except Exception:  # noqa: BLE001
        spec = None
    prober = getattr(conns, "_prober", None)
    value = (key or "").strip()
    if spec is None or prober is None or not value:
        return None
    try:
        from ...connections.probe import kind_of

        raw = prober(provider, value)
        ok, detail = raw
        facts = raw if getattr(raw, "kind", "") else kind_of(provider, ok, detail)
        result: dict[str, Any] = {"ok": bool(ok), "detail": str(detail or ""), "kind": facts.kind}
        if facts.status is not None:
            result["status"] = facts.status
    except Exception as exc:  # noqa: BLE001 — a probe fault is a failed check
        result = {
            "ok": False,
            "detail": plain_failure(f"{spec.display_name} could not be checked.", exc),
            "kind": "unreachable",
        }
    words = probe_test_words(result, provider, getattr(d.platform, "providers", None))
    if words.get("title"):
        result = {**result, **words}
    return result


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/connections")
    def connections() -> dict[str, Any]:
        # Hide the internal offline 'mock' provider — it's an engine fallback,
        # not something the user connects/manages.
        return {
            "connections": [
                c for c in d.platform.connections.status() if c.get("provider") != "mock"
            ]
        }

    @app.post("/connections/{provider}/default")
    def set_default_provider(provider: str) -> dict[str, Any]:
        """Make a CONNECTED provider the active default (+ a sensible model).

        One-click from the Connections page so a user with several accounts
        chooses which one runs their sessions — instead of the confusing
        auto-promote (which just picked whichever connected first)."""
        if d.platform.connections.get_spec(provider) is None:
            raise HTTPException(status_code=404, detail="unknown provider")
        if not d.platform.providers.available(provider):
            raise HTTPException(
                status_code=400, detail=f"connect {provider} before making it the default"
            )
        cfg = d.platform.config
        # Redesign S2: the one writer (ledger + Undo).
        from .settings import config_writer, promote_model

        config_writer(d).apply(
            {
                "default_provider": provider,
                # v1.445.0: a keyless Anthropic/OpenAI served through a
                # sign-in gets the plan's own default, not a fixed API id.
                "default_model": promote_model(d, provider),
            },
            actor="connections",
        )
        return {"default_provider": provider, "default_model": cfg.default_model}

    @app.post("/connections/{provider}/key")
    def connect_key(provider: str, body: ConnectionKeyBody, check: bool = False) -> dict[str, Any]:
        """Store an API key. Without ``check`` exactly as before (stored, and
        the first real provider replaces the untouched demo default).

        v1.445.0, ``?check=1`` (the connect door): the key is TESTED first
        (``check_key_first``) and stored only when the test passed; nothing
        is made the default here at all -- the door then chooses it with the
        one explicit press (``POST /onboarding/use-model``), so a wrong key
        changes nothing and its reason stays on screen. The answer carries
        ``saved`` and the ``test`` result in the Test route's words."""
        # v1.515.0 (second review): the "your own model server" slot's key is
        # refused while its address is plain http off this network — before
        # the check below, which would itself send the key there.
        from ...settings.writer import slot_key_problem

        refusal = slot_key_problem(d.platform, provider)
        if refusal:
            raise HTTPException(status_code=400, detail=refusal)
        tested: dict[str, Any] | None = None
        if check:
            tested = check_key_first(d, provider, body.key)
            if tested is not None and not tested.get("ok") and tested.get("kind") != "not_wired":
                return {
                    "provider": provider,
                    "status": "not_saved",
                    "saved": False,
                    "promoted_default": False,
                    "test": tested,
                }
        from .settings import credential_store

        try:
            rec, _action_id = credential_store(d).store_connection_key(
                provider, body.key, actor="connections"
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That key could not be saved.", exc))
        finally:
            invalidate_model_catalog(discovery=True, provider=provider)  # v1.332.0: a new key, new rows
        if check:
            if tested is not None:
                # The Directory's key card says what this check said (the
                # Test route's rule: one key, one verdict on both pages).
                try:
                    from ...connectors.service import note_key_check

                    note_key_check(d.platform, provider, tested)
                except Exception:  # noqa: BLE001 — a status note never fails a save
                    pass
            out: dict[str, Any] = {
                "provider": rec.provider,
                "status": rec.status,
                "saved": True,
                "promoted_default": False,
            }
            if tested is not None:
                out["test"] = tested
            return out
        promoted = d._maybe_autopromote_default(rec.provider)
        return {"provider": rec.provider, "status": rec.status, "promoted_default": promoted}

    @app.post("/connections/{provider}/test")
    async def connect_test(provider: str) -> dict[str, Any]:
        # test() may do a real network probe (when wired) → run it off the event
        # loop so a slow provider can't stall the daemon.
        try:
            result = await asyncio.to_thread(d.platform.connections.test, provider)
            # v1.420.0 (C6.6): the answer said for a person (title + fix, the
            # technical text folded) beside the unchanged ``detail``.
            if isinstance(result, dict):
                words = probe_test_words(result, provider, getattr(d.platform, "providers", None))
                if words.get("title"):
                    result = {**result, **words}
            # v1.358.0 (lane 8D): the Directory's key card says what THIS
            # check said (the same key, one verdict on both pages).
            try:
                from ...connectors.service import note_key_check

                await asyncio.to_thread(note_key_check, d.platform, provider, result)
            except Exception:  # noqa: BLE001 — a status note never fails a Test
                pass
            return result
        finally:
            invalidate_model_catalog()  # v1.332.0: a test can change a status

    # --- v1.358.0 (lane 8D): model servers already running on this PC ------
    @app.get("/connections/local-servers")
    def local_servers() -> dict[str, Any]:
        """Local model servers on this PC (``providers/local_servers_seen``):
        ``{servers: [{key, name, label, base_url, running, models, slot, ...}]}``.
        The cached probe only — never waits on a port; a stale answer is
        re-asked behind this read."""
        from ...providers import local_servers_seen

        return {
            "servers": local_servers_seen.rows(
                d.platform.config, fleet=getattr(d, "fleet", None)
            )
        }

    @app.post("/connections/local-servers/{key}/connect")
    def local_server_connect(key: str) -> dict[str, Any]:
        """The Accounts row's one press: connect a model server running on this
        PC into the "your own model server" slot when free, or register it as an
        additional routable fleet node when ``custom_base_url`` is already taken
        so multiple local servers (e.g. LM Studio + vLLM + oMLX + llama.cpp) can
        coexist cleanly. Sync: the probe runs on the threadpool."""
        from ...providers import local_servers_seen
        from .settings import config_writer

        server = local_servers_seen.server_for(key)
        if server is None:
            raise HTTPException(status_code=404, detail="no such model server")
        seen = local_servers_seen.probe_now((key,)).get(key)
        if seen is None or not seen.answering:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{server.name} isn't answering on this PC with a model to use, "
                    "so nothing changed. Start its server and load a model, then press again."
                ),
            )
        cfg = d.platform.config
        matched_url = seen.effective_base_url
        slot = local_servers_seen.slot_state(cfg, server, base_url=matched_url)
        if slot == "taken":
            model = seen.models[0]
            fleet = getattr(d, "fleet", None)
            if fleet is None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Your own model server is already set to {cfg.custom_base_url}, "
                        f"and the fleet registry is unavailable."
                    ),
                )
            existing = local_servers_seen.fleet_node_for(fleet, matched_url)
            if existing is not None:
                return {
                    "ok": True,
                    "key": key,
                    "name": server.name,
                    "base_url": matched_url,
                    "model": existing.default_model or model,
                    "fleet_node_id": existing.id,
                    "registered_as": "fleet",
                    "detail": (
                        f"{server.name} is already registered as a model server ({existing.label})."
                    ),
                }
            import time as _time

            from ...fleet.models import KIND_RULES, FleetNode
            from ...fleet.probes import detect_kind

            existing_ids = {n.id for n in fleet.nodes()}
            base_id = f"local-{key}"
            node_id = base_id
            suffix = 2
            while node_id in existing_ids:
                node_id = f"{base_id}-{suffix}"
                suffix += 1
            kind, _why = detect_kind(matched_url)
            if kind in ("unknown", "openai-compat") and key in ("lmstudio", "llamacpp", "vllm", "omlx"):
                kind = key
            node = FleetNode(
                id=node_id,
                label=server.name,
                base_url=matched_url,
                kind=kind,
                kind_detected_at=_time.time(),
                kind_rules=KIND_RULES,
                source="user",
                routable=True,
                default_model=model,
                protocol="openai",
            )
            node = fleet.add(node) or node
            try:
                fleet.register_providers(d.platform.providers)
            except Exception:  # noqa: BLE001 — registration cannot fail the connect
                pass
            invalidate_model_catalog(discovery=True, provider=f"fleet-{node.id}")
            # Best-effort initial probe + sampler record + fleet loop rearm
            # (mirrors add_fleet_node so freshly connected local servers show
            # loaded models / context windows right away without restart).
            try:
                from ...fleet.probes import probe_node
                from .fleet import fleet_auth_kw

                snapshot, children = probe_node(node, **fleet_auth_kw(fleet, node))
                if children:
                    try:
                        fleet.absorb_children(node.id, children)
                    except Exception:  # noqa: BLE001
                        pass
                record = getattr(getattr(d, "fleet_sampler", None), "record", None)
                if callable(record):
                    record(node, snapshot, [])
            except Exception:  # noqa: BLE001 — telemetry never fails the connect
                pass
            live_rearm = getattr(d, "_live_rearm", None) or {}
            rearm = live_rearm.get("fleet")
            if callable(rearm):
                try:
                    loop = live_rearm.get("loop")
                    if loop is not None and loop.is_running():
                        loop.call_soon_threadsafe(rearm)
                    else:
                        rearm()
                except Exception:  # noqa: BLE001
                    pass
            return {
                "ok": True,
                "key": key,
                "name": server.name,
                "base_url": matched_url,
                "model": model,
                "fleet_node_id": node.id,
                "registered_as": "fleet",
                "detail": (
                    f"{server.name} was added as an extra model server ({node.label}). "
                    "Pick it in any model menu."
                ),
            }
        saved_model = str(getattr(cfg, "custom_model", "") or "").strip()
        model = saved_model if slot == "saved" and saved_model in seen.models else seen.models[0]
        if slot == "free":
            try:
                config_writer(d).apply(
                    {"custom_base_url": matched_url, "custom_model": model},
                    actor="onboarding_press",
                )
            except Exception as exc:  # noqa: BLE001 — plain refusal
                raise HTTPException(
                    status_code=409,
                    detail=f"I couldn't save {server.name}'s address, so nothing changed. Try again.",
                ) from exc
        invalidate_model_catalog(discovery=True, provider="custom")
        return {
            "ok": True,
            "key": key,
            "name": server.name,
            "base_url": matched_url,
            "model": model,
            "detail": (
                f"{server.name} is connected. Pick it in any model menu as your own "
                "model server."
            ),
        }

    @app.delete("/connections/{provider}")
    def connect_disconnect(provider: str) -> dict[str, Any]:
        # v1.449.0 (readiness Wave C, item 24): compute what leaves before
        # dropping the account, disconnect through CredentialStore (backing up
        # any prior key/OAuth for Undo), then hand the DEFAULT model on so the
        # default-move row stays newest in the ledger for one-press Undo.
        from .. import default_replacement as _default
        from .settings import credential_store

        has_spec = d.platform.connections.get_spec(provider) is not None
        leaving = _default.names_for_disconnect(d, provider) if has_spec else set()
        try:
            credential_store(d).disconnect_connection(provider, actor="connections")
        finally:
            invalidate_model_catalog(discovery=True, provider=provider)  # v1.332.0
        default_replaced = None
        if has_spec:
            if leaving:
                default_replaced = _default.apply(d, leaving, actor="connection_disconnect")
            else:
                # The name stays (its CLI serves it): only its MODEL may need
                # the plan's own default (review: Codex refuses an API id).
                default_replaced = _default.keep_through_cli(d, provider, actor="connection_disconnect")
        out: dict[str, Any] = {"provider": provider, "status": "disconnected"}
        if default_replaced is not None:
            out["default_replaced"] = default_replaced  # additive; only when something moved
        return out

    @app.get("/oauth/{provider}/start")
    def oauth_start(provider: str) -> dict[str, Any]:
        try:
            out = d.platform.connections.start_oauth(provider)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Sign-in could not start. Try again.", exc))
        # RFC 8252 loopback: embedded public clients registered against a FIXED
        # localhost port (OpenAI's :1455) need a one-shot listener to catch the
        # redirect — it completes the flow server-side, then shuts down.
        loop = d.platform.connections.loopback_redirect(provider)
        if loop:
            from ...connections.loopback import OAuthLoopbackServer

            port, cb_path = loop
            old = d._loopback_servers.pop(provider, None)
            if old:
                old.stop()

            def _complete(code: str, state: str, _p: str = provider) -> None:
                try:
                    d.platform.connections.complete_oauth(_p, code=code, state=state)
                finally:
                    invalidate_model_catalog(discovery=True, provider=_p)  # v1.332.0
                d._maybe_autopromote_default(_p)

            srv = OAuthLoopbackServer(
                port=port,
                path=cb_path,
                provider=provider,
                on_code=_complete,
                on_cancel=lambda st, _p=provider: d.platform.connections.cancel_oauth(_p, st),
            )
            try:
                srv.start()
            except OSError:
                with d.platform.connections._lock:
                    d.platform.connections._pending.pop(out.get("state", ""), None)
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"port {port} is busy (another app — e.g. Codex CLI — is "
                        "using it). Close it and try again."
                    ),
                )
            d._loopback_servers[provider] = srv
        return out

    @app.post("/oauth/{provider}/complete")
    def oauth_complete(provider: str, body: OAuthCompleteBody) -> dict[str, Any]:
        """Manual-code OAuth completion (e.g. Anthropic's paste-the-code flow).

        The provider showed the user an authorization code (``code#state``);
        the Connections page posts it here instead of a browser redirect ever
        reaching the daemon.
        """
        try:
            rec = d.platform.connections.complete_oauth(
                provider, code=body.code, state=body.state
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Sign-in could not finish. Try again.", exc))
        finally:
            invalidate_model_catalog(discovery=True, provider=provider)  # v1.332.0
        promoted = d._maybe_autopromote_default(provider)
        return {
            "provider": rec.provider,
            "status": rec.status,
            "promoted_default": promoted,
        }

    @app.get("/oauth/{provider}/callback")
    def oauth_callback(
        provider: str,
        code: str = "",
        state: str = "",
        error: str = "",
        error_description: str = "",
    ) -> HTMLResponse:
        if provider == "mcp" or provider.startswith("mcp-"):
            # Next leaps 45-a: the return from an extension's own sign-in
            # page (``routes/mcp_sign_in``); no provider is named "mcp…".
            from .mcp_sign_in import callback_page

            return callback_page(d, provider, code=code, state=state, error=error)
        err_code = (error or "").strip()
        err_desc = (error_description or "").strip()
        if err_code:
            d.platform.connections.cancel_oauth(provider, state)
            if err_code.lower() in ("access_denied", "user_cancelled", "user_cancelled_authorize", "consent_required"):
                msg = f"Sign-in to {provider} was cancelled. Nothing changed. You can close this window."
            elif err_desc:
                msg = f"Sign-in to {provider} was not completed: {err_desc[:160]}. You can close this window."
            else:
                msg = f"Sign-in to {provider} was not completed ({err_code[:80]}). You can close this window."
            ok = False
        else:
            try:
                try:
                    d.platform.connections.complete_oauth(provider, code=code, state=state)
                finally:
                    invalidate_model_catalog(discovery=True, provider=provider)  # v1.332.0
                d._maybe_autopromote_default(provider)
                msg, ok = f"Connected to {provider}. You can close this window.", True
            except Exception as exc:  # noqa: BLE001
                msg, ok = f"Connection failed: {exc}", False
        color = "#22d3ee" if ok else "#fb7185"
        # SECURITY: this route is auth-exempt and `provider`/exception text are
        # attacker-influenced — a reflected-XSS sink. Escape every interpolated
        # value and build the postMessage payload as a JS-safe string literal.
        safe_msg = _html.escape(msg)
        payload = json.dumps(
            {"type": "ironjarvis-oauth", "provider": provider, "ok": ok}
        ).replace("<", "\\u003c")
        html = (
            "<!doctype html><meta charset=utf-8><title>Iron Jarvis</title>"
            "<body style='background:#0a0a0f;color:#e5e7eb;font-family:system-ui;"
            "display:grid;place-items:center;height:100vh;margin:0'>"
            f"<div style='text-align:center'><div style='font-size:42px;color:{color}'>"
            f"{'✓' if ok else '✕'}</div><p>{safe_msg}</p></div>"
            "<script>try{window.opener&&window.opener.postMessage("
            f"JSON.parse({json.dumps(payload)}),'*');"
            "setTimeout(()=>window.close(),1200)}catch(e){}</script></body>"
        )
        return HTMLResponse(
            html,
            headers={
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'"
                ),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/models")
    def list_models(request: Request) -> Response:
        """The catalog (v1.332.0: cached, see :class:`ModelCatalog`), with a
        weak ETag and a bodiless 304 when ``If-None-Match`` names this content
        — the same answer ``GET /sessions`` gives (``_etagged_json``). The
        dashboard's ``useApi`` sends the tag it holds, so a picker that
        revalidates an unchanged catalog costs no body."""
        from ...peers.model_relay import maybe_resync_later
        from .sessions import _etagged_json

        try:
            maybe_resync_later(d)
        except Exception:  # noqa: BLE001 — lazy peer resync never blocks /models
            pass
        return _etagged_json({"models": selectable_models(d)}, request)

    @app.post("/providers/rescan")
    def rescan_cli_providers() -> dict[str, Any]:
        """Re-scan for locally-installed CLI inference providers (Grok, etc.).

        Idempotent and on-demand: a CLI a user installs mid-session shows up the
        next time any picker fetches ``/models``, but this lets the dashboard
        force an immediate refresh (and is what the periodic boot loop calls).
        v1.344.0: the body is :func:`rescan_providers`, which the
        ``provider_rescan`` tool calls too — one rescan.
        """
        return rescan_providers(d)

    @app.post("/connections/endpoints/models")
    async def endpoint_models_probe(body: EndpointModelsProbeBody) -> dict[str, Any]:
        """The custom-endpoint form's "Fetch available models" (v1.328.0).

        Asks the server the user typed for its own model list, bounded by
        ``_ENDPOINT_PROBE_TIMEOUT_S`` and run in a worker thread (a dead host
        must never park the event loop). Probe-only: nothing is saved. The key
        rides one header to that server (``Authorization`` for ``openai``,
        ``x-api-key`` for ``anthropic``, v1.329.0) and is never logged,
        stored or returned. Always 200 for a server's answer, with ``error``
        in plain words and ``reason`` (unreachable / timeout / refused_key /
        needs_key / not_model_server / no_models / server_error /
        bad_address); 400 only for input the form should not have sent. An
        ``anthropic`` answer also carries ``protocol``, ``labels`` (id ->
        display name) and ``partial``."""
        return await fetch_endpoint_models(d, body.base_url, body.protocol, body.api_key)
