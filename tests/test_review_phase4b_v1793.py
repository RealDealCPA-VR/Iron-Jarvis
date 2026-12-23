"""Phase 4B (v1.793.0) backend regression tests: unified Model Servers PATCH base_url."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.config import load_config
from iron_jarvis.daemon.app import create_app
from iron_jarvis.fleet import probes
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.fleet.registry import FleetRegistry


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Isolated FastAPI TestClient with probes stubbed (never touches live services)."""
    asked: list[str] = []

    def fake_detect(base_url, **kw):
        asked.append(base_url)
        return "ollama", "stub"

    def fake_probe(node, **kw):
        asked.append(node.base_url)
        return probes._unreadable(node, "stubbed", time.perf_counter()), []

    monkeypatch.setattr(probes, "detect_kind", fake_detect)
    monkeypatch.setattr(probes, "probe_node", fake_probe)
    app = create_app(str(tmp_path))
    c = TestClient(app)
    c.app = app  # type: ignore[attr-defined]
    c.tmp_path = tmp_path  # type: ignore[attr-defined]
    c.asked = asked  # type: ignore[attr-defined]
    return c


def _fleet(client) -> FleetRegistry:
    return client.app.state.platform.fleet  # type: ignore[attr-defined]


def test_patch_user_node_base_url_persists_resets_detect_and_invalidates_catalog(client):
    created = client.post(
        "/fleet/nodes",
        json={
            "base_url": "http://192.168.1.20:11434",
            "label": "Lab Ollama",
            "routable": True,
        },
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node"]["id"]
    assert created.json()["node"]["kind_detected_at"] > 0

    invalidations: list[tuple[bool, str | None]] = []

    def spy_invalidate(*, discovery: bool = False, provider: str | None = None):
        invalidations.append((discovery, provider))

    with patch("iron_jarvis.daemon.routes.connections.invalidate_model_catalog", side_effect=spy_invalidate):
        res = client.patch(
            f"/fleet/nodes/{node_id}",
            json={"base_url": "http://192.168.1.25:11434", "label": "Lab Ollama 2"},
        )
    assert res.status_code == 200, res.text
    node = res.json()["node"]
    assert node["base_url"] == "http://192.168.1.25:11434"
    assert node["label"] == "Lab Ollama 2"
    assert node["kind_detected_at"] == 0.0
    assert (True, f"fleet-{node_id}") in invalidations

    # Persisted to config.toml and survives a fresh Config + FleetRegistry reload.
    reloaded_cfg = load_config(client.tmp_path)
    reloaded = FleetRegistry(reloaded_cfg).get(node_id)
    assert reloaded is not None
    assert reloaded.base_url == "http://192.168.1.25:11434"
    assert reloaded.label == "Lab Ollama 2"


@pytest.mark.parametrize(
    "slot, cfg_key, initial_url, updated_url",
    [
        ("ollama", "ollama_base_url", "http://127.0.0.1:11434", "http://192.168.1.50:11434"),
        ("custom", "custom_base_url", "http://127.0.0.1:1234/v1", "https://models.example.com/v1"),
    ],
)
def test_patch_config_seeded_node_base_url_updates_slot_and_survives_rederivation(
    client, slot, cfg_key, initial_url, updated_url
):
    cfg = client.app.state.platform.config
    setattr(cfg, cfg_key, initial_url)
    assert _fleet(client).get(slot) is not None

    invalidations: list[tuple[bool, str | None]] = []

    def spy_invalidate(*, discovery: bool = False, provider: str | None = None):
        invalidations.append((discovery, provider))

    with patch("iron_jarvis.daemon.routes.connections.invalidate_model_catalog", side_effect=spy_invalidate):
        res = client.patch(f"/fleet/nodes/{slot}", json={"base_url": updated_url})
    assert res.status_code == 200, res.text
    assert res.json()["node"]["base_url"] == updated_url

    # Re-reading through FleetRegistry._top_level() keeps the updated URL (doesn't revert to old seed).
    assert getattr(cfg, cfg_key) == updated_url
    assert _fleet(client).get(slot).base_url == updated_url
    assert (True, f"fleet-{slot}") in invalidations
    assert (True, slot) in invalidations

    # Persisted in config.toml so a fresh load_config sees it too.
    reloaded_cfg = load_config(client.tmp_path)
    assert getattr(reloaded_cfg, cfg_key) == updated_url
    assert FleetRegistry(reloaded_cfg).get(slot).base_url == updated_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "file:///etc/passwd",
        "file:/etc/passwd",
        "javascript:alert(1)",
        "http://",
        "http://:11434",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:11434 /v1",
        "ftp://192.168.1.20:21/models",
        "gopher://127.0.0.1:70",
        "http://someone:plainword@10.0.0.5:8000",
        "http://10.0.0.5:8000/v1?key=abc",
        "http://10.0.0.5:8000/v1#frag",
        "http://10.0.0.5:8000\\@example.com",
    ],
)
def test_patch_base_url_refuses_invalid_or_unsafe_addresses(client, bad_url):
    created = client.post("/fleet/nodes", json={"base_url": "http://192.168.1.20:11434"}).json()["node"]
    res = client.patch(f"/fleet/nodes/{created['id']}", json={"base_url": bad_url})
    assert res.status_code == 400, f"expected 400 for {bad_url!r}, got {res.status_code}: {res.text}"
    assert _fleet(client).get(created["id"]).base_url == "http://192.168.1.20:11434"


def test_patch_base_url_refuses_plain_http_public_host_when_keyed(client):
    created = client.post(
        "/fleet/nodes",
        json={"base_url": "https://models.example.com/v1", "api_key_name": "endpoint_box_key"},
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node"]["id"]

    # Downgrading a keyed server to plain http:// on a public host must be refused.
    res = client.patch(f"/fleet/nodes/{node_id}", json={"base_url": "http://203.0.113.7:8000/v1"})
    assert res.status_code == 400, res.text
    assert "unencrypted" in res.json()["detail"]
    assert _fleet(client).get(node_id).base_url == "https://models.example.com/v1"

    # Also refused when sending both a public plain http:// URL and a key in the same PATCH.
    keyless = client.post("/fleet/nodes", json={"base_url": "http://192.168.1.20:8000/v1"}).json()["node"]
    res2 = client.patch(
        f"/fleet/nodes/{keyless['id']}",
        json={"base_url": "http://203.0.113.7:8000/v1", "api_key_name": "endpoint_k"},
    )
    assert res2.status_code == 400, res2.text
    assert "unencrypted" in res2.json()["detail"]
    assert _fleet(client).get(keyless["id"]).base_url == "http://192.168.1.20:8000/v1"


def test_patch_base_url_enforces_anthropic_scheme_and_refuses_topology_children(client):
    anth = client.post(
        "/fleet/nodes",
        json={"base_url": "https://relay.example.com", "protocol": "anthropic"},
    )
    assert anth.status_code == 200, anth.text
    anth_id = anth.json()["node"]["id"]
    bad_anth = client.patch(f"/fleet/nodes/{anth_id}", json={"base_url": "relay.example.com:8080"})
    assert bad_anth.status_code == 400, bad_anth.text

    # Child node reported by a proxy must be refused with 409.
    proxy = client.post("/fleet/nodes", json={"base_url": "http://192.168.1.9:4000"}).json()["node"]
    child = FleetNode(
        id="proxy-child-1",
        label="child",
        base_url="http://192.168.1.10:8000",
        source="topology",
        parent_id=proxy["id"],
        alias="coder",
    )
    _fleet(client).absorb_children(proxy["id"], [child])
    child_res = client.patch("/fleet/nodes/proxy-child-1", json={"base_url": "http://192.168.1.11:8000"})
    assert child_res.status_code == 409, child_res.text


def test_patch_fleet_node_route_remains_registered_in_phone_pc_only():
    from tests._fakes.phone_pc_only import PC_ONLY_ROUTES

    assert ("PATCH", "/fleet/nodes/{node_id}") in PC_ONLY_ROUTES


def test_patch_config_seeded_ollama_records_config_writer_undo_and_restores(client):
    cfg = client.app.state.platform.config
    cfg.ollama_base_url = "http://127.0.0.1:11434"
    assert _fleet(client).get("ollama") is not None

    res = client.patch("/fleet/nodes/ollama", json={"base_url": "http://192.168.1.55:11434"})
    assert res.status_code == 200, res.text
    assert res.json()["node"]["kind"] == "ollama"
    assert cfg.ollama_base_url == "http://192.168.1.55:11434"

    # ConfigWriter recorded a setting_restore entry that Undo can cleanly revert.
    undo_list = client.get("/undo")
    assert undo_list.status_code == 200, undo_list.text
    actions = undo_list.json().get("actions") or []
    match = next(
        (
            a
            for a in actions
            if a.get("kind") == "setting_restore"
            and a.get("undoable") is True
            and "ollama_base_url" in (a.get("output") or "")
        ),
        None,
    )
    assert match is not None, f"expected ConfigWriter setting_restore entry in /undo: {undo_list.json()}"
    action_id = match["action_id"]

    reverted = client.post(f"/undo/{action_id}")
    assert reverted.status_code == 200, reverted.text
    assert cfg.ollama_base_url == "http://127.0.0.1:11434"
    assert _fleet(client).get("ollama").base_url == "http://127.0.0.1:11434"


def test_patch_base_url_clears_stale_kind_rules_children_reachable_and_readings(client):
    created = client.post(
        "/fleet/nodes",
        json={"base_url": "http://192.168.1.9:4000", "label": "Proxy Box"},
    )
    assert created.status_code == 200, created.text
    node_id = created.json()["node"]["id"]
    fleet = _fleet(client)
    fleet.update(node_id, kind="litellm", kind_rules=7, kind_detected_at=12345.0)
    child = FleetNode(
        id=f"{node_id}-child-a",
        label="Child A",
        base_url="http://192.168.1.10:8000",
        source="topology",
        parent_id=node_id,
        alias="coder",
    )
    fleet.absorb_children(node_id, [child])
    fleet.set_reachable(node_id, True)
    fleet.set_reachable(child.id, True)

    forgotten: list[list[str]] = []
    with patch(
        "iron_jarvis.daemon.routes.fleet._forget_readings",
        side_effect=lambda _sampler, ids: forgotten.append(list(ids)),
    ):
        res = client.patch(f"/fleet/nodes/{node_id}", json={"base_url": "http://192.168.1.77:8000"})
    assert res.status_code == 200, res.text
    updated = res.json()["node"]
    assert updated["kind"] == "unknown"
    assert updated["kind_rules"] == 0
    assert updated["kind_detected_at"] == 0.0
    assert node_id not in fleet._children
    assert node_id not in fleet._reachable
    assert child.id not in fleet._reachable
    assert any(node_id in batch and child.id in batch for batch in forgotten), forgotten
