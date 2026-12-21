"""Regression tests for P0-5: dynamic Auto & Prefer Local Models routing.

Covers:
(a) Dynamic discovery of active/connected real & local models in
    ``connected_real_models()``, ``local_models()``/``local_ladder()``, and
    ``ProviderManager.get("auto")`` / ``_auto_concrete_default()`` — including
    ``fleet-*`` (respecting ``may_pick_by_itself``), live ``fleet_sampler``
    loaded/active models, ``opencode-cli``, and ``grok-cli``, with no
    hardcoded model lists and no silent fallback to ``mock``.
(b) ``derive_tiers()`` latency sort places measured fast models ahead of
    unmeasured models (``float("inf")`` instead of ``0.0``).
(c) ``ProviderManager.is_trusted_provider()`` excludes ``opencode-cli`` so it
    preserves local capability envelopes and guided mode.
(d) ``GET /routing`` passes ``local_first`` and measured latency to
    ``derive_tiers()`` so displayed tiers match ``_auto_route()``.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
from iron_jarvis.providers import routing as R
from iron_jarvis.providers.local import local_ladder, local_models
from iron_jarvis.providers.manager import ProviderManager


class _FakeAdapter:
    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model


class _FakeSampler:
    def __init__(self, snaps: list[NodeSnapshot]) -> None:
        self._snaps = snaps

    def snapshots(self) -> list[NodeSnapshot]:
        return list(self._snaps)


def _cfg(**kw):
    base = dict(
        ollama_base_url=None,
        ollama_model="llama3.1",
        custom_base_url=None,
        custom_model="",
        fleet_nodes=[],
        routing_local_ladder=[],
        prefer_local_when_capable=False,
    )
    base.update(kw)
    return SimpleNamespace(**base)


# --------------------------------------------------------------------------- #
# (a) Dynamic discovery of active fleet-*, opencode-cli, grok-cli, live models
# --------------------------------------------------------------------------- #


def test_connected_real_models_discovers_fleet_opencode_and_grok_dynamically(monkeypatch):
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: b == "opencode"))
    pm = ProviderManager(
        presence_resolver=lambda p: False,
        grok_cli_available=lambda: True,
        opencode_allowed=lambda: ["ollama/qwen3:32b", "ollama/qwen2.5-coder:14b"],
    )
    # Register a user fleet node AND a paired-computer peer node.
    pm.register("fleet-spark", lambda model=None: _FakeAdapter("fleet-spark", model or "gpt-oss-120b"))
    pm.register(
        "fleet-peer-0123456789",
        lambda model=None: _FakeAdapter("fleet-peer-0123456789", model or "peer-70b"),
    )

    pool = R.connected_real_models(pm, _cfg())
    pairs = {(m["provider"], m["model"]) for m in pool}

    assert ("fleet-spark", "gpt-oss-120b") in pairs
    assert ("opencode-cli", "ollama/qwen3:32b") in pairs
    assert ("opencode-cli", "ollama/qwen2.5-coder:14b") in pairs
    assert any(p == "grok-cli" for p, _ in pairs)
    # Paired computer's shared server must NEVER be auto-picked.
    assert all(p != "fleet-peer-0123456789" for p, _ in pairs)
    assert all(p != "mock" for p, _ in pairs)

    # Local ladder dynamically sees the discovered fleet + opencode local models,
    # ordered smallest-first (14B -> 32B -> 120B), with grok-cli excluded (hosted).
    ladder = local_ladder(pm, _cfg())
    assert [e["model"] for e in ladder] == [
        "ollama/qwen2.5-coder:14b",
        "ollama/qwen3:32b",
        "gpt-oss-120b",
    ]
    assert all(e["provider"] != "grok-cli" for e in ladder)


def test_connected_real_models_reads_live_active_models_from_fleet_sampler(monkeypatch):
    """Prefer local models inspects the ACTUAL active local models from the live
    fleet sampler (e.g. VRAM-loaded models on Ollama and served models on a
    fleet node) without any hardcoded model lists."""
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: False))
    pm = ProviderManager(
        presence_resolver=lambda p: False,
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="llama3.1",  # stale default, NOT currently loaded
    )
    pm.register("fleet-studio", lambda model=None: _FakeAdapter("fleet-studio", model or "default"))

    ollama_node = FleetNode(id="ollama", base_url="http://127.0.0.1:11434", kind="ollama", routable=True)
    studio_node = FleetNode(id="studio", base_url="http://127.0.0.1:1234/v1", kind="lmstudio", routable=True)
    pm.fleet_sampler = _FakeSampler([
        NodeSnapshot(
            node=ollama_node,
            status="online",
            models=[
                ModelEntry(id="qwen2.5-coder:14b", loaded=True),
                ModelEntry(id="unused-installed:7b", loaded=False),
            ],
        ),
        NodeSnapshot(
            node=studio_node,
            status="online",
            models=[
                ModelEntry(id="deepseek-r1:70b", loaded=None),
                ModelEntry(id="qwen3:32b", loaded=None),
            ],
        ),
    ])

    cfg = _cfg(ollama_base_url="http://127.0.0.1:11434", ollama_model="llama3.1")
    pool = R.connected_real_models(pm, cfg)
    pairs = {(m["provider"], m["model"]) for m in pool}

    # Ollama reports the ACTUALLY LOADED model (loaded=True), not the unloaded
    # one or the stale config default.
    assert ("ollama", "qwen2.5-coder:14b") in pairs
    assert ("ollama", "unused-installed:7b") not in pairs
    assert ("ollama", "llama3.1") not in pairs
    # LM Studio reports all active served models dynamically.
    assert ("fleet-studio", "qwen3:32b") in pairs
    assert ("fleet-studio", "deepseek-r1:70b") in pairs
    assert ("fleet-studio", "default") not in pairs

    # derive_tiers(local_first=True) automatically tiers the live active models!
    tiers = R.derive_tiers(pool, local_first=True)
    assert tiers["light"] == ("ollama", "qwen2.5-coder:14b")
    assert tiers["standard"] == ("fleet-studio", "qwen3:32b")
    assert tiers["heavy"] == ("fleet-studio", "deepseek-r1:70b")


def test_manager_get_auto_never_falls_back_to_mock_with_fleet_opencode_or_grok(monkeypatch):
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: False))

    # 1. Only a fleet-* local endpoint connected -> picks fleet-spark, NOT mock.
    pm_fleet = ProviderManager(presence_resolver=lambda p: False)
    pm_fleet.register("fleet-spark", lambda model=None: _FakeAdapter("fleet-spark", model or "qwen3:32b"))
    assert pm_fleet.has_available_api_provider() is True
    assert pm_fleet.get("auto").provider == "fleet-spark"

    # 2. Paired computer's peer node is NEVER picked by get("auto").
    pm_peer = ProviderManager(presence_resolver=lambda p: False)
    pm_peer.register(
        "fleet-peer-abcdef1234",
        lambda model=None: _FakeAdapter("fleet-peer-abcdef1234", model or "qwen3:32b"),
    )
    assert pm_peer.get("auto").provider == "mock"

    # 3. Only grok-cli connected -> picks grok-cli, NOT mock.
    pm_grok = ProviderManager(presence_resolver=lambda p: False, grok_cli_available=lambda: True)
    assert pm_grok.has_available_api_provider() is True
    assert pm_grok.get("auto").provider == "grok-cli"

    # 4. Only opencode-cli connected -> picks opencode-cli, NOT mock.
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: b == "opencode"))
    pm_oc = ProviderManager(
        presence_resolver=lambda p: False,
        opencode_allowed=lambda: ["ollama/qwen3:32b"],
    )
    assert pm_oc.has_available_api_provider() is True
    assert pm_oc.get("auto").provider == "opencode-cli"

    # 5. With prefer_local enabled, active local hardware beats subscription CLI.
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: b == "claude"))
    monkeypatch.setattr(ProviderManager, "_cli_signed_in", staticmethod(lambda b: True))
    pm_pref = ProviderManager(presence_resolver=lambda p: False)
    pm_pref.register("fleet-spark", lambda model=None: _FakeAdapter("fleet-spark", model or "qwen3:32b"))
    pm_pref.prefer_local = True
    assert pm_pref.get("auto").provider == "fleet-spark"


# --------------------------------------------------------------------------- #
# (b) derive_tiers() latency sort: measured fast beats unmeasured
# --------------------------------------------------------------------------- #


def test_derive_tiers_sorts_measured_fast_ahead_of_unmeasured():
    pool = [
        {"provider": "anthropic", "model": "claude-haiku-4-5"},   # rank 1, unmeasured
        {"provider": "openai", "model": "gpt-4o-mini"},           # rank 1, measured 0.4s
        {"provider": "google", "model": "gemini-3.8-flash"},      # rank 1, measured 1.2s
        {"provider": "anthropic", "model": "claude-sonnet-4-6"},  # rank 2, unmeasured
        {"provider": "openai", "model": "gpt-4o"},                # rank 2, measured 0.8s
        {"provider": "anthropic", "model": "claude-opus-4-8"},    # rank 3, unmeasured
        {"provider": "openai", "model": "gpt-5.5"},               # rank 3, measured 1.5s
    ]
    tracker = R.LatencyTracker()
    tracker.record("openai", "gpt-4o-mini", 0.4)
    tracker.record("google", "gemini-3.8-flash", 1.2)
    tracker.record("openai", "gpt-4o", 0.8)
    tracker.record("openai", "gpt-5.5", 1.5)

    tiers = R.derive_tiers(pool, latency=tracker.ewma)
    assert tiers["light"] == ("openai", "gpt-4o-mini")
    assert tiers["standard"] == ("openai", "gpt-4o")
    assert tiers["heavy"] == ("openai", "gpt-5.5")


def test_derive_tiers_local_first_breaks_equal_size_ties_by_measured_latency():
    pool = [
        {"provider": "fleet-unmeasured", "model": "qwen3:32b"},
        {"provider": "fleet-fast", "model": "qwen3:32b"},
        {"provider": "fleet-slow", "model": "qwen3:32b"},
    ]
    tracker = R.LatencyTracker()
    tracker.record("fleet-fast", "qwen3:32b", 0.3)
    tracker.record("fleet-slow", "qwen3:32b", 2.5)

    tiers = R.derive_tiers(pool, latency=tracker.ewma, local_first=True)
    assert tiers["light"] == ("fleet-fast", "qwen3:32b")
    assert tiers["heavy"] == ("fleet-fast", "qwen3:32b")


# --------------------------------------------------------------------------- #
# (c) is_trusted_provider excludes opencode-cli
# --------------------------------------------------------------------------- #


def test_opencode_cli_is_not_trusted_cloud_and_keeps_local_envelopes(tmp_path):
    pm = ProviderManager(envelope_home=tmp_path)
    assert pm.is_trusted_provider("opencode-cli") is False
    assert pm.is_trusted_provider("OPENCODE-CLI") is False
    assert pm.is_own_model_provider("opencode-cli") is True
    # Local envelope profile (floor/measured) instead of trusted_profile().
    prof = pm.capability_profile("opencode-cli", "ollama/qwen3:32b")
    assert prof.source == "default"
    assert not prof.is_trusted()
    # Hosted CLIs stay trusted.
    for hosted in ("claude-cli", "codex-cli", "grok-cli"):
        assert pm.is_trusted_provider(hosted) is True


# --------------------------------------------------------------------------- #
# (d) GET /routing parity with _auto_route (local_first + measured latency)
# --------------------------------------------------------------------------- #


def test_get_routing_matches_auto_route_for_local_first_and_latency(tmp_path, monkeypatch):
    app = create_app(str(tmp_path))
    client = TestClient(app)
    platform = app.state.platform

    # Connect a cloud provider AND two active fleet local models.
    monkeypatch.setattr(platform.providers, "_present", lambda p: p in ("anthropic", "openai"))
    platform.fleet.add(
        FleetNode(
            id="spark",
            label="Spark",
            base_url="http://127.0.0.1:9/v1",
            source="user",
            routable=True,
            default_model="gpt-oss-120b",
        )
    )
    platform.fleet.add(
        FleetNode(
            id="mini",
            label="Mini",
            base_url="http://127.0.0.1:10/v1",
            source="user",
            routable=True,
            default_model="qwen2.5-coder:14b",
        )
    )
    platform.fleet.register_providers(platform.providers)

    # 1. With prefer_local_when_capable=True, GET /routing tiers MUST be local-first,
    #    matching what _auto_route derives.
    platform.config.prefer_local_when_capable = True
    body = client.get("/routing").json()
    assert body["tiers"]["light"] == {"provider": "fleet-mini", "model": "qwen2.5-coder:14b"}
    assert body["tiers"]["heavy"] == {"provider": "fleet-spark", "model": "gpt-oss-120b"}
    assert any(c["provider"] == "fleet-spark" for c in body["connected"])
    assert any(c["provider"] == "fleet-mini" for c in body["connected"])

    # 2. With prefer_local_when_capable=False and a measured fast latency on
    #    openai:gpt-4o-mini (vs unmeasured anthropic:claude-haiku-4-5),
    #    GET /routing must pick the measured fast model for light tier!
    platform.config.prefer_local_when_capable = False
    fresh_tracker = R.LatencyTracker()
    fresh_tracker.record("openai", "gpt-4o-mini", 0.25)
    monkeypatch.setattr(R, "LATENCY", fresh_tracker)

    body2 = client.get("/routing").json()
    assert body2["tiers"]["light"] == {"provider": "openai", "model": "gpt-4o-mini"}
