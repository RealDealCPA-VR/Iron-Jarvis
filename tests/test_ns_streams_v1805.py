"""Falsifiable proof tests for Native Swarm stream concurrency & Fleet config (v1.805.0).

Zero live sockets, zero bare sleeps (strictly asyncio.Event barriers), and zero
secret-shaped values. Covers:
1. FleetNode max_streams / model_streams persistence & byte-identical omission when unset.
2. llama.cpp /props total_slots extraction (and openai-compat zero-/api/* guardrail).
3. effective_max_streams precedence & backpressure_cap curve.
4. POST/PATCH /fleet/nodes validation (clean 400s), clearing to null, & response exposure.
5. Per-endpoint async StreamScheduler (serialization, 4-stream GLM cap, 32-stream DeepSeek
   concurrency, independent pools, strict priority heap, sticky KV slot_id affinity,
   dynamic max_streams adjustment, cancellation/exception/handoff-race safety, snapshot()).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.config import load_config
from iron_jarvis.daemon.app import create_app
from iron_jarvis.fleet import probes
from iron_jarvis.fleet.models import FleetNode, NodeMetrics, NodeSnapshot
from iron_jarvis.fleet.registry import (
    MAX_MODEL_STREAM_KEY_LEN,
    MAX_MODEL_STREAMS_ENTRIES,
    FleetRegistry,
    backpressure_cap,
    effective_max_streams,
    validate_model_streams,
)
from iron_jarvis.providers.stream_scheduler import (
    PRIORITY_ACTIVE_DOER,
    PRIORITY_BACKGROUND,
    PRIORITY_LEAD,
    PRIORITY_NEW_DOER,
    PRIORITY_REVIEWER,
    StreamLease,
    StreamScheduler,
    get_stream_scheduler,
    normalize_endpoint_key,
    reset_stream_scheduler_for_tests,
)


class _FakeResp:
    def __init__(self, status_code: int = 200, *, json_body: Any = None, text: str = ""):
        self.status_code = status_code
        self._json = json_body
        self.text = text if text else (json.dumps(json_body) if json_body is not None else "")

    def json(self) -> Any:
        if self._json is None:
            raise ValueError("not json")
        return self._json


@pytest.fixture(autouse=True)
def _clean_scheduler():
    reset_stream_scheduler_for_tests()
    yield
    reset_stream_scheduler_for_tests()


# =========================================================================
# 1. FleetNode persistence & byte-identical omission when unset
# =========================================================================


class TestFleetNodeStreamPersistence:
    def test_unset_max_streams_and_model_streams_are_omitted_byte_identically(self, tmp_path):
        root = tmp_path / "proj"
        cfg = load_config(root)
        reg = FleetRegistry(cfg)
        node = FleetNode(
            id="studio",
            label="Mac Studio",
            base_url="http://192.168.1.50:8080/v1",
            kind="llamacpp",
            routable=True,
            default_model="deepseek-v4",
        )
        reg.add(node)

        # Persisted dict omits max_streams=None and model_streams={}.
        assert len(cfg.fleet_nodes) == 1
        saved_row = cfg.fleet_nodes[0]
        assert "max_streams" not in saved_row
        assert "model_streams" not in saved_row
        raw_toml = (cfg.home / "config.toml").read_text(encoding="utf-8")
        assert "max_streams" not in raw_toml
        assert "model_streams" not in raw_toml

        # Reloading from disk recovers clean defaults.
        reloaded = FleetRegistry(load_config(root)).get("studio")
        assert reloaded is not None
        assert reloaded.max_streams is None
        assert reloaded.model_streams == {}

    def test_set_and_clear_max_streams_and_model_streams_persist_cleanly(self, tmp_path):
        root = tmp_path / "proj"
        cfg = load_config(root)
        reg = FleetRegistry(cfg)
        reg.add(
            FleetNode(
                id="studio",
                label="Mac Studio",
                base_url="http://192.168.1.50:8080/v1",
                kind="llamacpp",
                routable=True,
                max_streams=32,
                model_streams={"deepseek-v4": 32, "glm-5.3": 4},
            )
        )

        reloaded = FleetRegistry(load_config(root)).get("studio")
        assert reloaded is not None
        assert reloaded.max_streams == 32
        assert reloaded.model_streams == {"deepseek-v4": 32, "glm-5.3": 4}

        # Clearing max_streams to None and model_streams to {} removes both from config.toml.
        reg.update("studio", max_streams=None, model_streams={})
        raw_toml = (cfg.home / "config.toml").read_text(encoding="utf-8")
        assert "max_streams" not in raw_toml
        assert "model_streams" not in raw_toml
        after = FleetRegistry(load_config(root)).get("studio")
        assert after is not None
        assert after.max_streams is None
        assert after.model_streams == {}


# =========================================================================
# 2. llama.cpp /props total_slots extraction & openai-compat guardrail
# =========================================================================


class TestLlamacppTotalSlotsProbe:
    def test_llamacpp_props_extracts_total_slots_and_slots_fallback(self):
        node = FleetNode(
            id="lc-router",
            label="llama.cpp router",
            kind="llamacpp",
            base_url="http://127.0.0.1:8080",
        )

        # Case A: explicit total_slots int > 0 wins over len(slots).
        def get_explicit(url: str, headers=None):
            if url.endswith("/models"):
                return _FakeResp(
                    200,
                    json_body={"data": [{"id": "deepseek-v4", "status": {"value": "loaded"}}]},
                )
            if url.endswith("/props"):
                return _FakeResp(
                    200,
                    json_body={
                        "default_generation_settings": {"n_ctx": 131_072},
                        "total_slots": 16,
                        "slots": [{"id": 0}, {"id": 1}],
                    },
                )
            return _FakeResp(404)

        snap_a, _ = probes.probe_node(node, get=get_explicit)
        assert snap_a.status == "online"
        assert snap_a.total_slots == 16
        assert snap_a.models[0].context_length == 131_072

        # Case B: no total_slots (or 0 / bool) -> falls back to len(slots) when non-empty list of dicts.
        def get_slots_list(url: str, headers=None):
            if url.endswith("/v1/models"):
                return _FakeResp(
                    200,
                    json_body={"data": [{"id": "deepseek-v4.gguf", "context_length": 65_536}]},
                )
            if url.endswith("/props"):
                return _FakeResp(
                    200,
                    json_body={
                        "total_slots": 0,
                        "slots": [{"id": 0, "n_ctx": 65_536}, {"id": 1}, {"id": 2}, {"id": 3}],
                    },
                )
            return _FakeResp(404)

        snap_b, _ = probes.probe_node(node, get=get_slots_list)
        assert snap_b.status == "online"
        assert snap_b.total_slots == 4
        assert snap_b.models[0].context_length == 65_536

        # Case C: unknown / zero / empty / float / inf / nan stays None — NEVER invented 0 or truncated!
        for bad_props in (
            {"total_slots": 0, "slots": []},
            {"total_slots": -2},
            {"total_slots": True, "slots": ["not-a-dict"]},
            {"total_slots": 1.5},
            {"total_slots": float("inf"), "n_ctx": float("inf")},
            {"total_slots": float("nan"), "n_ctx": float("nan")},
            {},
        ):
            def _mk(body):
                def _g(url: str, headers=None):
                    if url.endswith("/models"):
                        return _FakeResp(
                            200,
                            json_body={"data": [{"id": "m", "status": {"value": "loaded"}}]},
                        )
                    if url.endswith("/props"):
                        return _FakeResp(200, json_body=body)
                    return _FakeResp(404)

                return _g

            snap_c, _ = probes.probe_node(node, get=_mk(bad_props))
            assert snap_c.total_slots is None, f"expected None for {bad_props}"

        # Direct _extract_llamacpp_props check on floats/inf/nan (never raises OverflowError).
        assert probes._extract_llamacpp_props({"total_slots": 1.5}) == (None, None)
        assert probes._extract_llamacpp_props({"total_slots": float("inf"), "n_ctx": float("inf")}) == (None, None)
        assert probes._extract_llamacpp_props({"total_slots": float("nan")}) == (None, None)

    def test_openai_compat_reads_props_total_slots_and_never_calls_api_routes(self):
        node = FleetNode(
            id="single-llama",
            label="Single llama-server",
            kind="openai-compat",
            base_url="http://127.0.0.1:8081",
        )
        seen: list[str] = []

        def fake_get(url: str, headers=None):
            seen.append(url)
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "qwen3-coder.gguf"}]})
            if url.endswith("/props"):
                return _FakeResp(
                    200,
                    json_body={
                        "default_generation_settings": {"n_ctx": 98_304},
                        "total_slots": 8,
                    },
                )
            return _FakeResp(404)

        snap, _ = probes.probe_node(node, get=fake_get)
        assert snap.status == "online"
        assert snap.total_slots == 8
        assert snap.models[0].context_length == 98_304
        assert not any("/api/" in u for u in seen), f"forbidden /api/* request: {seen}"


# =========================================================================
# 3. effective_max_streams precedence & backpressure_cap
# =========================================================================


class TestEffectiveMaxStreamsAndBackpressure:
    def test_effective_max_streams_precedence(self):
        node = FleetNode(
            id="studio",
            base_url="http://192.168.1.50:8080/v1",
            max_streams=8,
            model_streams={"deepseek-v4": 32, "glm-5.3": 4},
        )
        snap = NodeSnapshot(node=node, status="online", total_slots=12)

        # 1. Explicit model_streams[model] wins first.
        assert effective_max_streams(node, "deepseek-v4", snap, is_local=True) == (32, "model_config")
        assert effective_max_streams(node, "glm-5.3", snap, is_local=True) == (4, "model_config")

        # 2. Explicit node.max_streams wins over probed_slots when model has no override.
        assert effective_max_streams(node, "other-model", snap, is_local=True) == (8, "node_config")
        assert effective_max_streams(node, "", snap, is_local=True) == (8, "node_config")

        # 3. Probed snapshot.total_slots wins when node config is Auto (None).
        auto_node = FleetNode(id="auto", base_url="http://192.168.1.50:8080/v1")
        auto_snap = NodeSnapshot(node=auto_node, status="online", total_slots=6)
        assert effective_max_streams(auto_node, "m", auto_snap, is_local=True) == (6, "probed_slots")
        # Huge probed slots clamp at MAX_STREAMS_MAX (128).
        huge_snap = NodeSnapshot(node=auto_node, status="online", total_slots=256)
        assert effective_max_streams(auto_node, "m", huge_snap, is_local=True) == (128, "probed_slots")

        # 4. Safe defaults when nothing is configured or probed: 1 for local, 4 for cloud/API.
        empty_snap = NodeSnapshot(node=auto_node, status="online", total_slots=None)
        assert effective_max_streams(auto_node, "m", empty_snap, is_local=True) == (1, "default")
        assert effective_max_streams(auto_node, "m", empty_snap, is_local=False) == (4, "default")
        assert effective_max_streams(None, "claude-opus-4-6", None, is_local=False) == (4, "default")
        assert effective_max_streams(None, "qwen3:32b", None, is_local=True) == (1, "default")

    def test_backpressure_cap_reduces_gracefully_and_never_below_one(self):
        node = FleetNode(id="vllm", base_url="http://192.168.1.50:8000/v1")

        def _snap(kv: float | None = None, waiting: float | None = None) -> NodeSnapshot:
            return NodeSnapshot(
                node=node,
                status="online",
                metrics=NodeMetrics(kv_cache_usage=kv, requests_waiting=waiting),
            )

        # Unread or healthy metrics do not throttle.
        assert backpressure_cap(16, None) == 16
        assert backpressure_cap(16, NodeSnapshot(node=node, status="online", metrics=None)) == 16
        assert backpressure_cap(16, _snap(kv=None, waiting=None)) == 16
        assert backpressure_cap(16, _snap(kv=0.84, waiting=0.0)) == 16

        # High KV cache (>= 0.85) throttles gracefully.
        high_kv = backpressure_cap(16, _snap(kv=0.85, waiting=0.0))
        assert 1 <= high_kv < 16

        # Critical KV cache (>= 0.95) throttles further, never below 1.
        crit_kv = backpressure_cap(16, _snap(kv=0.96, waiting=0.0))
        assert 1 <= crit_kv <= high_kv

        # Live waiting queue throttles even when KV is healthy or unread.
        q_small = backpressure_cap(16, _snap(kv=0.40, waiting=1.0))
        q_large = backpressure_cap(16, _snap(kv=None, waiting=5.0))
        assert 1 <= q_large <= q_small < 16

        # Combined pressure and base_cap == 1 never drop below 1.
        assert backpressure_cap(32, _snap(kv=0.98, waiting=50.0)) >= 1
        assert backpressure_cap(1, _snap(kv=1.0, waiting=100.0)) == 1
        assert backpressure_cap(2, _snap(kv=0.90, waiting=2.0)) == 1


# =========================================================================
# 4. POST/PATCH /fleet/nodes validation & API response exposure
# =========================================================================


class TestFleetRoutesStreamValidation:
    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            probes, "detect_kind", lambda url, **kw: ("llamacpp", "")
        )
        monkeypatch.setattr(
            probes,
            "probe_node",
            lambda node, **kw: (
                NodeSnapshot(node=node, status="online", evidence="direct", total_slots=6),
                [],
            ),
        )
        app = create_app(str(tmp_path / "home"))
        return TestClient(app)

    def test_post_patch_and_get_fleet_expose_and_clear_stream_limits(self, client):
        # POST with max_streams + model_streams
        r = client.post(
            "/fleet/nodes",
            json={
                "base_url": "http://192.168.1.50:8080/v1",
                "label": "DeepSeek Studio",
                "routable": True,
                "default_model": "deepseek-v4",
                "max_streams": 16,
                "model_streams": {"deepseek-v4": 32, "glm-5.3": 4},
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        nid = data["node"]["id"]
        assert data["node"]["max_streams"] == 16
        assert data["node"]["model_streams"] == {"deepseek-v4": 32, "glm-5.3": 4}
        assert data["snapshot"]["total_slots"] == 6
        assert data["snapshot"]["effective_max_streams"] == 32
        assert data["snapshot"]["effective_max_streams_source"] == "model_config"

        # GET /fleet exposes max_streams, model_streams, total_slots, effective_max_streams
        fleet_rows = {row["node"]["id"]: row for row in client.get("/fleet").json()["nodes"]}
        row = fleet_rows[nid]
        assert row["node"]["max_streams"] == 16
        assert row["node"]["model_streams"] == {"deepseek-v4": 32, "glm-5.3": 4}
        assert row["total_slots"] == 6
        assert row["effective_max_streams"] == 32
        assert row["effective_max_streams_source"] == "model_config"

        # PATCH touching only label leaves max_streams and model_streams intact
        r_label = client.patch(f"/fleet/nodes/{nid}", json={"label": "DeepSeek Studio 2"})
        assert r_label.status_code == 200
        assert r_label.json()["node"]["max_streams"] == 16
        assert r_label.json()["node"]["model_streams"] == {"deepseek-v4": 32, "glm-5.3": 4}

        # PATCH clearing model_streams={} drops to node.max_streams (16)
        r_clear_models = client.patch(f"/fleet/nodes/{nid}", json={"model_streams": {}})
        assert r_clear_models.status_code == 200
        assert r_clear_models.json()["node"]["model_streams"] == {}
        assert r_clear_models.json()["effective_max_streams"] == 16
        assert r_clear_models.json()["effective_max_streams_source"] == "node_config"

        # PATCH clearing max_streams to null falls back to probed total_slots (6)
        r_clear_max = client.patch(f"/fleet/nodes/{nid}", json={"max_streams": None})
        assert r_clear_max.status_code == 200
        assert r_clear_max.json()["node"]["max_streams"] is None
        assert r_clear_max.json()["effective_max_streams"] == 6
        assert r_clear_max.json()["effective_max_streams_source"] == "probed_slots"

    @pytest.mark.parametrize(
        "bad_max",
        [0, -1, 129, 999, True, False, "32", 4.5, [4], {"a": 1}],
    )
    def test_invalid_max_streams_returns_400_on_post_and_patch(self, client, bad_max):
        r_post = client.post(
            "/fleet/nodes",
            json={"base_url": "http://192.168.1.51:8080/v1", "max_streams": bad_max},
        )
        assert r_post.status_code == 400, f"expected 400 for POST max_streams={bad_max!r}, got {r_post.status_code}"

        ok = client.post(
            "/fleet/nodes",
            json={"base_url": "http://192.168.1.52:8080/v1", "label": "valid-box"},
        )
        assert ok.status_code == 200
        nid = ok.json()["node"]["id"]
        r_patch = client.patch(f"/fleet/nodes/{nid}", json={"max_streams": bad_max})
        assert r_patch.status_code == 400, f"expected 400 for PATCH max_streams={bad_max!r}, got {r_patch.status_code}"

    @pytest.mark.parametrize(
        "bad_models",
        [
            "not-a-dict",
            [4],
            {"": 4},
            {"   ": 4},
            {"m": 0},
            {"m": -5},
            {"m": 129},
            {"m": True},
            {"m": "4"},
            {"m": 2.5},
            {"bad\nkey": 4},
            {"bad\rkey": 4},
            {"bad\x00key": 4},
            {"a" * (MAX_MODEL_STREAM_KEY_LEN + 1): 4},
            {f"model-{i}": 4 for i in range(MAX_MODEL_STREAMS_ENTRIES + 1)},
        ],
    )
    def test_invalid_model_streams_returns_400_on_post_and_patch(self, client, bad_models):
        with pytest.raises(ValueError):
            validate_model_streams(bad_models)

        r_post = client.post(
            "/fleet/nodes",
            json={"base_url": "http://192.168.1.53:8080/v1", "model_streams": bad_models},
        )
        assert r_post.status_code == 400, f"expected 400 for POST model_streams, got {r_post.status_code}"

        ok = client.post(
            "/fleet/nodes",
            json={"base_url": "http://192.168.1.54:8080/v1", "label": "valid-box-m"},
        )
        assert ok.status_code == 200
        nid = ok.json()["node"]["id"]
        r_patch = client.patch(f"/fleet/nodes/{nid}", json={"model_streams": bad_models})
        assert r_patch.status_code == 400, f"expected 400 for PATCH model_streams, got {r_patch.status_code}"

    def test_invalid_model_streams_error_truncates_long_key_and_rejects_control_chars(self):
        long_key = "m" * 180
        with pytest.raises(ValueError) as exc_info:
            validate_model_streams({long_key: 999})
        assert long_key not in str(exc_info.value)
        assert len(str(exc_info.value)) < 160


# =========================================================================
# 5. Per-endpoint async StreamScheduler
# =========================================================================


class TestStreamScheduler:
    def test_stream_scheduler_has_zero_sleep_calls(self):
        src = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "iron_jarvis"
            / "providers"
            / "stream_scheduler.py"
        ).read_text(encoding="utf-8")
        # Strip comments/docstrings is unnecessary — even simple call scan confirms zero sleep().
        assert not re.search(r"\b(?:asyncio|time)\.sleep\s*\(", src)

    def test_endpoint_key_normalization_and_singleton(self):
        assert (
            normalize_endpoint_key("http://Studio.Local:8080/v1/chat/completions")
            == normalize_endpoint_key("http://studio.local:8080/v1")
            == normalize_endpoint_key("http://studio.local:8080")
            == "http://studio.local:8080"
        )
        assert (
            normalize_endpoint_key("http://studio.local:8080/v1")
            != normalize_endpoint_key("http://studio.local:8081/v1")
        )
        assert normalize_endpoint_key("", provider="Anthropic", model="Claude-Opus-4-6") == "anthropic:claude-opus-4-6"

        # Credentials are stripped on both valid and malformed URLs (never leaked into endpoint_key/snapshot).
        assert normalize_endpoint_key("http://user:pass@studio.local:8080/v1") == "http://studio.local:8080"
        malformed = normalize_endpoint_key("http://user:pass@studio.local:badport/v1")
        assert "user" not in malformed and "pass" not in malformed and "@" not in malformed
        assert malformed == "http://studio.local:badport"
        tricky = normalize_endpoint_key("http://u:p@ss@studio.local:badport/v1")
        assert "u:" not in tricky and "ss@" not in tricky and "@" not in tricky
        assert tricky == "http://studio.local:badport"

        s1 = get_stream_scheduler()
        s2 = get_stream_scheduler()
        assert s1 is s2
        reset_stream_scheduler_for_tests()
        assert get_stream_scheduler() is not s1

    @pytest.mark.asyncio
    async def test_single_stream_strict_serialization(self):
        sched = StreamScheduler()
        ep = "http://127.0.0.1:11434/v1"
        in_flight = 0
        peak = 0
        w1_entered = asyncio.Event()
        w1_release = asyncio.Event()
        w2_queued = asyncio.Event()
        queued_calls: list[tuple[int, int, int]] = []
        order: list[str] = []

        async def worker1():
            nonlocal in_flight, peak
            async with sched.acquire(ep, max_streams=1, worker_name="w1", provider="ollama", label="Local Ollama", model="qwen3:32b") as lease:
                assert lease == StreamLease(endpoint_key="http://127.0.0.1:11434", slot_id=0, active=1, max_streams=1)
                in_flight += 1
                peak = max(peak, in_flight)
                order.append("w1-start")
                w1_entered.set()
                await w1_release.wait()
                order.append("w1-end")
                in_flight -= 1

        async def worker2():
            nonlocal in_flight, peak
            def on_q(active: int, cap: int, queued: int):
                queued_calls.append((active, cap, queued))
                w2_queued.set()

            async with sched.acquire(ep, max_streams=1, worker_name="w2", on_queued=on_q) as lease:
                assert lease.slot_id == 0
                in_flight += 1
                peak = max(peak, in_flight)
                order.append("w2-start")
                in_flight -= 1

        t1 = asyncio.create_task(worker1())
        await asyncio.wait_for(w1_entered.wait(), 5.0)
        t2 = asyncio.create_task(worker2())
        await asyncio.wait_for(w2_queued.wait(), 5.0)

        assert queued_calls == [(1, 1, 1)]
        assert order == ["w1-start"]
        w1_release.set()
        await asyncio.wait_for(asyncio.gather(t1, t2), 5.0)

        assert peak == 1
        assert order == ["w1-start", "w1-end", "w2-start"]

    @pytest.mark.asyncio
    async def test_glm_four_stream_cap_queues_fifth_and_releases(self):
        sched = StreamScheduler()
        ep = "http://192.168.1.40:8000/v1"
        active_now = 0
        peak = 0
        all_four_entered = asyncio.Event()
        release_first = asyncio.Event()
        release_rest = asyncio.Event()
        fifth_queued = asyncio.Event()
        fifth_acquired = asyncio.Event()
        queued_info: list[tuple[int, int, int]] = []
        acquired_leases: list[StreamLease] = []

        async def holder(idx: int):
            nonlocal active_now, peak
            async with sched.acquire(
                ep,
                max_streams=4,
                worker_name=f"glm-{idx}",
                provider="fleet-glm",
                label="GLM-5.3",
                model="glm-5.3",
            ) as lease:
                acquired_leases.append(lease)
                active_now += 1
                peak = max(peak, active_now)
                if active_now == 4:
                    all_four_entered.set()
                await (release_first.wait() if idx == 0 else release_rest.wait())
                active_now -= 1

        async def fifth():
            nonlocal active_now, peak
            def on_q(active: int, cap: int, queued: int):
                queued_info.append((active, cap, queued))
                fifth_queued.set()

            def on_a(lease: StreamLease):
                acquired_leases.append(lease)
                fifth_acquired.set()

            async with sched.acquire(
                ep,
                max_streams=4,
                worker_name="glm-5",
                on_queued=on_q,
                on_acquired=on_a,
            ):
                active_now += 1
                peak = max(peak, active_now)
                active_now -= 1

        holders = [asyncio.create_task(holder(i)) for i in range(4)]
        await asyncio.wait_for(all_four_entered.wait(), 5.0)
        assert peak == 4

        t5 = asyncio.create_task(fifth())
        await asyncio.wait_for(fifth_queued.wait(), 5.0)
        assert queued_info == [(4, 4, 1)]
        assert not fifth_acquired.is_set()

        # Snapshot reflects live 4/4 active + 1 queued.
        snap = sched.snapshot()
        assert snap == [
            {
                "endpoint_key": "http://192.168.1.40:8000",
                "provider": "fleet-glm",
                "label": "GLM-5.3",
                "model": "glm-5.3",
                "active": 4,
                "max_streams": 4,
                "queued": 1,
            }
        ]

        # Release one holder -> 5th wakes immediately while other 3 stay active!
        release_first.set()
        await asyncio.wait_for(fifth_acquired.wait(), 5.0)
        await asyncio.wait_for(t5, 5.0)
        release_rest.set()
        await asyncio.wait_for(asyncio.gather(*holders), 5.0)

        assert peak == 4
        assert sched.snapshot()[0]["active"] == 0
        assert sched.snapshot()[0]["queued"] == 0

    @pytest.mark.asyncio
    async def test_deepseek_32_stream_concurrency_and_independent_pools(self):
        sched = StreamScheduler()
        ds_ep = "http://192.168.1.60:8080/v1"
        glm_ep = "http://192.168.1.61:8000/v1"
        ollama_ep = "http://127.0.0.1:11434/v1"

        # Saturate Ollama (1/1 + 1 queued) and GLM (4/4 + 1 queued) FIRST.
        sat_ready = asyncio.Event()
        sat_release = asyncio.Event()
        sat_count = 0
        ollama_waiter_queued = asyncio.Event()
        glm_waiter_queued = asyncio.Event()

        async def hold_ep(ep: str, cap: int, total_needed: int):
            nonlocal sat_count
            async with sched.acquire(ep, max_streams=cap):
                sat_count += 1
                if sat_count == total_needed:
                    sat_ready.set()
                await sat_release.wait()

        sat_tasks = [asyncio.create_task(hold_ep(ollama_ep, 1, 5))] + [
            asyncio.create_task(hold_ep(glm_ep, 4, 5)) for _ in range(4)
        ]
        await asyncio.wait_for(sat_ready.wait(), 5.0)

        async def park_waiter(ep: str, cap: int, evt: asyncio.Event):
            async with sched.acquire(ep, max_streams=cap, on_queued=lambda *_: evt.set()):
                pass

        w_ol = asyncio.create_task(park_waiter(ollama_ep, 1, ollama_waiter_queued))
        w_glm = asyncio.create_task(park_waiter(glm_ep, 4, glm_waiter_queued))
        await asyncio.wait_for(asyncio.gather(ollama_waiter_queued.wait(), glm_waiter_queued.wait()), 5.0)

        # Now launch 32 concurrent DeepSeek streams + 1 queued 33rd — MUST NOT be blocked by Ollama or GLM!
        ds_active = 0
        ds_peak = 0
        ds_all_32 = asyncio.Event()
        ds_release = asyncio.Event()
        ds_33_queued = asyncio.Event()
        ds_slots: set[int] = set()

        async def ds_worker(idx: int):
            nonlocal ds_active, ds_peak
            # Mix /v1 and /v1/chat/completions to prove URL normalization shares one pool.
            url = ds_ep if idx % 2 == 0 else f"{ds_ep}/chat/completions"
            async with sched.acquire(
                url,
                max_streams=32,
                worker_name=f"ds-{idx}",
                provider="fleet-studio",
                label="DeepSeek V4.1",
                model="deepseek-v4.1",
            ) as lease:
                ds_slots.add(lease.slot_id)
                ds_active += 1
                ds_peak = max(ds_peak, ds_active)
                if ds_active == 32:
                    ds_all_32.set()
                await ds_release.wait()
                ds_active -= 1

        ds_tasks = [asyncio.create_task(ds_worker(i)) for i in range(32)]
        await asyncio.wait_for(ds_all_32.wait(), 5.0)
        assert ds_peak == 32
        assert ds_slots == set(range(32))

        t33 = asyncio.create_task(park_waiter(ds_ep, 32, ds_33_queued))
        await asyncio.wait_for(ds_33_queued.wait(), 5.0)

        by_key = {row["endpoint_key"]: row for row in sched.snapshot()}
        assert by_key["http://192.168.1.60:8080"]["active"] == 32
        assert by_key["http://192.168.1.60:8080"]["queued"] == 1
        assert by_key["http://192.168.1.61:8000"]["active"] == 4
        assert by_key["http://192.168.1.61:8000"]["queued"] == 1
        assert by_key["http://127.0.0.1:11434"]["active"] == 1
        assert by_key["http://127.0.0.1:11434"]["queued"] == 1

        ds_release.set()
        sat_release.set()
        await asyncio.wait_for(asyncio.gather(*ds_tasks, t33, *sat_tasks, w_ol, w_glm), 5.0)
        assert all(row["active"] == 0 and row["queued"] == 0 for row in sched.snapshot())

    @pytest.mark.asyncio
    async def test_strict_priority_ordering_and_fifo_within_tier(self):
        sched = StreamScheduler()
        ep = "http://127.0.0.1:11434/v1"
        holder_entered = asyncio.Event()
        holder_release = asyncio.Event()

        async def blocker():
            async with sched.acquire(ep, max_streams=1, worker_name="blocker"):
                holder_entered.set()
                await holder_release.wait()

        t_hold = asyncio.create_task(blocker())
        await asyncio.wait_for(holder_entered.wait(), 5.0)

        # Queue waiters in REVERSE priority order plus two ACTIVE_DOERs to prove FIFO tie-break.
        specs = [
            ("bg", PRIORITY_BACKGROUND),
            ("new-doer", PRIORITY_NEW_DOER),
            ("active-1", PRIORITY_ACTIVE_DOER),
            ("active-2", PRIORITY_ACTIVE_DOER),
            ("reviewer", PRIORITY_REVIEWER),
            ("lead", PRIORITY_LEAD),
        ]
        wake_order: list[str] = []
        tasks: list[asyncio.Task[Any]] = []
        for name, prio in specs:
            queued_evt = asyncio.Event()

            async def _waiter(n=name, p=prio, ev=queued_evt):
                async with sched.acquire(
                    ep,
                    max_streams=1,
                    priority=p,
                    worker_name=n,
                    on_queued=lambda *_args, e=ev: e.set(),
                ):
                    wake_order.append(n)

            tasks.append(asyncio.create_task(_waiter()))
            # Wait deterministically until THIS waiter is queued before pushing the next
            # so seq order matches specs order strictly!
            await asyncio.wait_for(queued_evt.wait(), 5.0)

        holder_release.set()
        await asyncio.wait_for(asyncio.gather(t_hold, *tasks), 5.0)

        assert wake_order == ["lead", "reviewer", "active-1", "active-2", "new-doer", "bg"]

    @pytest.mark.asyncio
    async def test_sticky_kv_slot_affinity_and_reuse_after_release(self):
        sched = StreamScheduler()
        ep = "http://192.168.1.70:8080/v1"
        held: dict[str, int] = {}
        all_three = asyncio.Event()
        release_all = asyncio.Event()

        async def first_pass(name: str):
            async with sched.acquire(ep, max_streams=3, worker_name=name) as lease:
                held[name] = lease.slot_id
                if len(held) == 3:
                    all_three.set()
                await release_all.wait()

        tasks = [asyncio.create_task(first_pass(w)) for w in ("alpha", "beta", "gamma")]
        await asyncio.wait_for(all_three.wait(), 5.0)
        assert set(held.values()) == {0, 1, 2}
        release_all.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5.0)

        # Re-acquire in REVERSE order: each worker MUST get back its own sticky slot_id!
        for name in ("gamma", "beta", "alpha"):
            async with sched.acquire(ep, max_streams=3, worker_name=name) as lease:
                assert lease.slot_id == held[name], f"{name} lost sticky slot {held[name]}, got {lease.slot_id}"

        # Now prove a parked worker wakes straight into its warm slot when that slot frees!
        ep2 = "http://192.168.1.71:8080/v1"
        a_slot_first: list[int] = []
        b_slot_first: list[int] = []
        e_a = asyncio.Event()
        e_b = asyncio.Event()
        r_a = asyncio.Event()
        r_b = asyncio.Event()
        a2_queued = asyncio.Event()
        a2_got: list[int] = []

        async def run_a():
            async with sched.acquire(ep2, max_streams=2, worker_name="alpha") as lease:
                a_slot_first.append(lease.slot_id)
                e_a.set()
                await r_a.wait()

        async def run_b():
            async with sched.acquire(ep2, max_streams=2, worker_name="beta") as lease:
                b_slot_first.append(lease.slot_id)
                e_b.set()
                await r_b.wait()

        ta = asyncio.create_task(run_a())
        await asyncio.wait_for(e_a.wait(), 5.0)
        tb = asyncio.create_task(run_b())
        await asyncio.wait_for(e_b.wait(), 5.0)
        assert a_slot_first == [0] and b_slot_first == [1]

        # Park a second alpha call behind (alpha=0, beta=1), release alpha -> alpha wakes into slot 0!
        async def run_a2():
            async with sched.acquire(
                ep2,
                max_streams=2,
                worker_name="alpha",
                on_queued=lambda *_: a2_queued.set(),
            ) as lease:
                a2_got.append(lease.slot_id)

        ta2 = asyncio.create_task(run_a2())
        await asyncio.wait_for(a2_queued.wait(), 5.0)
        r_a.set()
        await asyncio.wait_for(asyncio.gather(ta, ta2), 5.0)
        r_b.set()
        await asyncio.wait_for(tb, 5.0)
        assert a2_got == [0]

    @pytest.mark.asyncio
    async def test_dynamic_max_streams_down_and_up(self):
        sched = StreamScheduler()
        ep = "http://192.168.1.80:8000/v1"
        entered = 0
        all_four = asyncio.Event()
        releases = [asyncio.Event() for _ in range(4)]

        async def hold(i: int):
            nonlocal entered
            async with sched.acquire(ep, max_streams=4, worker_name=f"h-{i}"):
                entered += 1
                if entered == 4:
                    all_four.set()
                await releases[i].wait()

        hs = [asyncio.create_task(hold(i)) for i in range(4)]
        await asyncio.wait_for(all_four.wait(), 5.0)

        # Dynamically lower cap to 2 via next queued caller.
        w_queued = asyncio.Event()
        w_acquired = asyncio.Event()

        async def newcomer():
            async with sched.acquire(
                ep,
                max_streams=2,
                worker_name="newcomer",
                on_queued=lambda *_: w_queued.set(),
                on_acquired=lambda _lease: w_acquired.set(),
            ):
                pass

        tw = asyncio.create_task(newcomer())
        await asyncio.wait_for(w_queued.wait(), 5.0)

        # Releasing 2 of 4 brings active from 4 -> 2 (still AT new cap 2): newcomer must stay parked!
        releases[0].set()
        releases[1].set()
        await asyncio.wait_for(asyncio.gather(hs[0], hs[1]), 5.0)
        assert not w_acquired.is_set()
        assert sched.snapshot()[0]["active"] == 2
        assert sched.snapshot()[0]["queued"] == 1

        # Raising cap back to 3 via set_max_streams wakes newcomer immediately!
        sched.set_max_streams(ep, 3)
        await asyncio.wait_for(w_acquired.wait(), 5.0)
        await asyncio.wait_for(tw, 5.0)

        releases[2].set()
        releases[3].set()
        await asyncio.wait_for(asyncio.gather(hs[2], hs[3]), 5.0)
        assert sched.snapshot()[0]["active"] == 0
        assert sched.snapshot()[0]["queued"] == 0

    @pytest.mark.asyncio
    async def test_dynamic_resize_1_to_4_wakes_all_parked_and_4_to_1_clamps_sticky_slot(self):
        sched = StreamScheduler()

        # 1. Raising 1 -> 4 while 3 waiters are parked wakes all 3 immediately (4 concurrent).
        ep_up = "http://192.168.1.81:8000/v1"
        h_in = asyncio.Event()
        all_four = asyncio.Event()
        rel_all = asyncio.Event()
        active_cnt = 0

        async def hold_one():
            nonlocal active_cnt
            async with sched.acquire(ep_up, max_streams=1, worker_name="lead"):
                active_cnt += 1
                h_in.set()
                await rel_all.wait()
                active_cnt -= 1

        t_hold = asyncio.create_task(hold_one())
        await asyncio.wait_for(h_in.wait(), 5.0)

        w_tasks: list[asyncio.Task[Any]] = []
        for idx in range(3):
            q_ev = asyncio.Event()

            async def _park(i=idx, ev=q_ev):
                nonlocal active_cnt
                async with sched.acquire(ep_up, max_streams=1, worker_name=f"w-{i}", on_queued=lambda *_, e=ev: e.set()):
                    active_cnt += 1
                    if active_cnt == 4:
                        all_four.set()
                    await rel_all.wait()
                    active_cnt -= 1

            w_tasks.append(asyncio.create_task(_park()))
            await asyncio.wait_for(q_ev.wait(), 5.0)

        assert sched.snapshot()[0]["queued"] == 3
        sched.set_max_streams(ep_up, 4)
        await asyncio.wait_for(all_four.wait(), 5.0)
        assert active_cnt == 4
        rel_all.set()
        await asyncio.wait_for(asyncio.gather(t_hold, *w_tasks), 5.0)

        # 2. Lowering 4 -> 1 while 3 are active clamps sticky slot_id (3 -> 0) without deadlock.
        ep_dn = "http://192.168.1.82:8000/v1"
        # Give worker "sticky-w" preferred slot 3 on a 4-slot pool.
        got_four = asyncio.Event()
        rel_four = [asyncio.Event() for _ in range(4)]
        slots_seen: dict[str, int] = {}

        async def grab(name: str, idx: int):
            async with sched.acquire(ep_dn, max_streams=4, worker_name=name) as lease:
                slots_seen[name] = lease.slot_id
                if len(slots_seen) == 4:
                    got_four.set()
                await rel_four[idx].wait()

        t_four = [
            asyncio.create_task(grab(nm, i))
            for i, nm in enumerate(("k0", "k1", "k2", "sticky-w"))
        ]
        await asyncio.wait_for(got_four.wait(), 5.0)
        assert slots_seen["sticky-w"] == 3

        # Release sticky-w so 3 remain active, then lower cap 4 -> 1 and re-queue sticky-w.
        rel_four[3].set()
        await asyncio.wait_for(t_four[3], 5.0)
        sched.set_max_streams(ep_dn, 1)

        re_q = asyncio.Event()
        clamped_slot: list[int] = []

        async def sticky_again():
            async with sched.acquire(
                ep_dn, max_streams=1, worker_name="sticky-w", on_queued=lambda *_: re_q.set()
            ) as lease:
                clamped_slot.append(lease.slot_id)

        t_sticky = asyncio.create_task(sticky_again())
        await asyncio.wait_for(re_q.wait(), 5.0)
        for ev in rel_four[:3]:
            ev.set()
        await asyncio.wait_for(asyncio.gather(*t_four[:3], t_sticky), 5.0)
        assert clamped_slot == [0]
        assert all(row["active"] == 0 and row["queued"] == 0 for row in sched.snapshot())

    @pytest.mark.asyncio
    async def test_async_callback_exceptions_and_bounded_ephemeral_pools(self):
        sched = StreamScheduler()
        ep = "http://192.168.1.95:8080/v1"

        # 1. Async on_queued raising AFTER another task grants the slot while on_queued awaits!
        h_in = asyncio.Event()
        h_rel = asyncio.Event()
        oq_entered = asyncio.Event()
        oq_resume = asyncio.Event()
        next_q = asyncio.Event()
        next_ran = asyncio.Event()

        async def hold():
            async with sched.acquire(ep, max_streams=1, worker_name="h"):
                h_in.set()
                await h_rel.wait()

        async def bad_async_on_queued(_a: int, _c: int, _q: int):
            oq_entered.set()
            await oq_resume.wait()
            raise RuntimeError("boom-async-on-queued")

        async def failing_queued_caller():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_LEAD, on_queued=bad_async_on_queued
            ):
                raise AssertionError("must not enter body after on_queued raised")

        async def waiter_after():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_ACTIVE_DOER, on_queued=lambda *_: next_q.set()
            ):
                next_ran.set()

        th = asyncio.create_task(hold())
        await asyncio.wait_for(h_in.wait(), 5.0)
        tf = asyncio.create_task(failing_queued_caller())
        await asyncio.wait_for(oq_entered.wait(), 5.0)
        tw = asyncio.create_task(waiter_after())
        await asyncio.wait_for(next_q.wait(), 5.0)

        # Holder releases while tf is still paused inside async on_queued -> slot is granted to tf!
        h_rel.set()
        await asyncio.wait_for(th, 5.0)
        # Now let on_queued raise -> tf MUST hand the granted slot cleanly to tw!
        oq_resume.set()
        with pytest.raises(RuntimeError, match="boom-async-on-queued"):
            await tf
        await asyncio.wait_for(tw, 5.0)
        assert next_ran.is_set()
        assert sched.snapshot()[0]["active"] == 0 and sched.snapshot()[0]["queued"] == 0

        # 2. Async on_acquired raising on a woken waiter releases its slot to the next waiter!
        h2_in = asyncio.Event()
        h2_rel = asyncio.Event()
        a1_q = asyncio.Event()
        a2_q = asyncio.Event()
        a2_ran = asyncio.Event()

        async def hold2():
            async with sched.acquire(ep, max_streams=1):
                h2_in.set()
                await h2_rel.wait()

        async def bad_async_on_acquired(_lease: StreamLease):
            raise RuntimeError("boom-async-on-acquired")

        async def waking_failer():
            async with sched.acquire(
                ep,
                max_streams=1,
                priority=PRIORITY_LEAD,
                on_queued=lambda *_: a1_q.set(),
                on_acquired=bad_async_on_acquired,
            ):
                raise AssertionError("must not enter body after on_acquired raised")

        async def second_waiter():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_ACTIVE_DOER, on_queued=lambda *_: a2_q.set()
            ):
                a2_ran.set()

        th2 = asyncio.create_task(hold2())
        await asyncio.wait_for(h2_in.wait(), 5.0)
        ta1 = asyncio.create_task(waking_failer())
        await asyncio.wait_for(a1_q.wait(), 5.0)
        ta2 = asyncio.create_task(second_waiter())
        await asyncio.wait_for(a2_q.wait(), 5.0)

        h2_rel.set()
        await asyncio.wait_for(th2, 5.0)
        with pytest.raises(RuntimeError, match="boom-async-on-acquired"):
            await ta1
        await asyncio.wait_for(ta2, 5.0)
        assert a2_ran.is_set()
        assert sched.snapshot()[0]["active"] == 0 and sched.snapshot()[0]["queued"] == 0

        # 3. Bounded pool memory under >128 ephemeral keys.
        for i in range(200):
            async with sched.acquire(f"http://192.168.2.{i % 250}:{8000 + i}/v1", max_streams=2):
                pass
        assert len(sched._pools) <= 128

    @pytest.mark.asyncio
    async def test_cancellation_exception_and_handoff_race_safety(self):
        sched = StreamScheduler()
        ep = "http://192.168.1.90:8080/v1"

        # 1. Exception inside body releases slot cleanly.
        with pytest.raises(RuntimeError, match="boom-body"):
            async with sched.acquire(ep, max_streams=1, worker_name="err-body"):
                raise RuntimeError("boom-body")
        assert sched.snapshot()[0]["active"] == 0

        # 2. Exception inside on_acquired releases slot cleanly.
        def bad_acquired(_lease: StreamLease):
            raise RuntimeError("boom-acquired")

        with pytest.raises(RuntimeError, match="boom-acquired"):
            async with sched.acquire(ep, max_streams=1, on_acquired=bad_acquired):
                pass
        assert sched.snapshot()[0]["active"] == 0

        # 3. Parked waiter cancelled BEFORE release + on_queued exception leave zero ghost waiters.
        h_in = asyncio.Event()
        h_rel = asyncio.Event()

        async def hold1():
            async with sched.acquire(ep, max_streams=1, worker_name="h1"):
                h_in.set()
                await h_rel.wait()

        th = asyncio.create_task(hold1())
        await asyncio.wait_for(h_in.wait(), 5.0)

        # 3a. Failing on_queued cleans up its waiter immediately.
        with pytest.raises(ValueError, match="boom-queued"):
            async with sched.acquire(
                ep,
                max_streams=1,
                on_queued=lambda *_: (_ for _ in ()).throw(ValueError("boom-queued")),
            ):
                pass
        assert sched.snapshot()[0]["queued"] == 0

        # 3b. Cancel parked waiter w_cancel, ensure w_survivor wakes on release!
        c_queued = asyncio.Event()
        s_queued = asyncio.Event()
        s_done = asyncio.Event()

        async def doomed():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_LEAD, on_queued=lambda *_: c_queued.set()
            ):
                pass

        async def survivor():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_ACTIVE_DOER, on_queued=lambda *_: s_queued.set()
            ):
                s_done.set()

        t_cancel = asyncio.create_task(doomed())
        await asyncio.wait_for(c_queued.wait(), 5.0)
        t_surv = asyncio.create_task(survivor())
        await asyncio.wait_for(s_queued.wait(), 5.0)

        t_cancel.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t_cancel
        assert sched.snapshot()[0]["queued"] == 1

        h_rel.set()
        await asyncio.wait_for(asyncio.gather(th, t_surv), 5.0)
        assert s_done.is_set()
        assert sched.snapshot()[0]["active"] == 0
        assert sched.snapshot()[0]["queued"] == 0

        # 4. THE HANDOFF RACE: holder releases -> hands slot to waiter_1 -> waiter_1 is
        #    cancelled in the SAME turn BEFORE waiter_1 resumes -> slot MUST pass to waiter_2!
        h2_in = asyncio.Event()
        h2_rel = asyncio.Event()
        w1_q = asyncio.Event()
        w2_q = asyncio.Event()
        w2_ran = asyncio.Event()
        tw1_holder: list[asyncio.Task[Any]] = []

        async def hold2():
            async with sched.acquire(ep, max_streams=1, worker_name="h2"):
                h2_in.set()
                await h2_rel.wait()
            # Synchronously right after __aexit__ handed the slot to tw1 (setting
            # waiter1.event) and BEFORE tw1 has had an event-loop turn to resume:
            tw1_holder[0].cancel()

        async def race_waiter1():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_LEAD, on_queued=lambda *_: w1_q.set()
            ):
                raise AssertionError("cancelled race_waiter1 must not enter body")

        async def race_waiter2():
            async with sched.acquire(
                ep, max_streams=1, priority=PRIORITY_ACTIVE_DOER, on_queued=lambda *_: w2_q.set()
            ):
                w2_ran.set()

        th2 = asyncio.create_task(hold2())
        await asyncio.wait_for(h2_in.wait(), 5.0)
        tw1 = asyncio.create_task(race_waiter1())
        tw1_holder.append(tw1)
        await asyncio.wait_for(w1_q.wait(), 5.0)
        tw2 = asyncio.create_task(race_waiter2())
        await asyncio.wait_for(w2_q.wait(), 5.0)

        h2_rel.set()
        await asyncio.wait_for(th2, 5.0)
        with pytest.raises(asyncio.CancelledError):
            await tw1

        # tw2 MUST NOT hang — tw1's cancellation handler returns the handed-off slot!
        await asyncio.wait_for(tw2, 5.0)
        assert w2_ran.is_set()
        assert sched.snapshot()[0]["active"] == 0
        assert sched.snapshot()[0]["queued"] == 0
