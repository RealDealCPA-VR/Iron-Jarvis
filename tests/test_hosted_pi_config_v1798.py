"""v1.798.0 — Pi Config UI backend & Local-Engine Sync tests.

Covers:
* ``GET /build/app/pi/config`` — secret redaction (raw ``apiKey`` NEVER echoed,
  env-var references surfaced in ``apiKeyEnv``), resources overview, and
  Iron Jarvis configured local engines (oMLX, vLLM, TensorFold, Strata, Ollama).
* ``PUT /build/app/pi/config`` — ``baseUrl`` validation (http/https only),
  omitted ``apiKey`` preservation + explicit ``clearApiKey``, atomic writes
  with ``.bak`` backups, unknown-key preservation in ``models.json`` and
  ``settings.json``, ``pi_catalog.invalidate_and_refresh``, and live Pi reload.
* ``POST /build/app/pi/sync-local`` — idempotent merge of selected or all
  local OpenAI-compatible engines without disturbing user providers/keys.

All tests strictly isolate ``PI_CODING_AGENT_DIR`` inside ``tmp_path`` so the
real ``~/.pi/agent`` is never touched, and contain zero credential-shaped values.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
from iron_jarvis.hosted import pi as P
from iron_jarvis.hosted import pi_catalog as PC
from iron_jarvis.hosted import pi_config as PCFG
from iron_jarvis.hosted import service as S
from tests._build_app_helpers_v1409 import FAKE, client, new_session, sent, starts, stop_all, until

FIX = Path(__file__).parent / "fixtures"
CATALOG = FIX / "build_app_v1429" / "pi_catalog.json"
PI_READ = FIX / "build_app_v1411" / "pi_read.json"


@pytest.fixture(autouse=True)
def isolated_pi_dir(tmp_path, monkeypatch) -> Path:
    """Every test in this module uses a scratch PI_CODING_AGENT_DIR."""
    agent = tmp_path / "pi-agent-scratch"
    agent.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
    monkeypatch.setattr(P, "LAST_MODELS", [])
    monkeypatch.setattr(P, "LAST_DEFAULT", {})
    monkeypatch.setattr(PC, "_FAILED_AT", {})
    monkeypatch.setattr(PC, "_PENDING_RESCAN", set())
    return agent


def _steps(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["steps"]


def _scenario(tmp_path: Path, steps: list[dict], name: str = "scenario") -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"harness": "pi", "steps": steps}), encoding="utf-8")
    return path


def _fake_pi(monkeypatch, scenario: Path, log: Path) -> None:
    monkeypatch.setattr(S, "binary_for", lambda harness: [sys.executable, str(FAKE)])
    monkeypatch.setenv("IJ_FAKE_SCENARIO", str(scenario))
    monkeypatch.setenv("IJ_FAKE_LOG", str(log))


def _seed_local_fleet(app) -> None:
    """Populate the app's fleet registry + sampler with oMLX, vLLM, TensorFold,
    Strata, a topology child, a peer node, and a remote cloud custom server."""
    d = app.state.d
    fleet = app.state.platform.fleet
    sampler = d.fleet_sampler
    nodes = [
        FleetNode(
            id="omlx",
            label="oMLX Studio",
            base_url="http://127.0.0.1:18001",
            kind="omlx",
            source="user",
            routable=True,
            default_model="qwen3-coder-30b",
        ),
        FleetNode(
            id="vllm",
            label="vLLM Rig",
            base_url="http://192.168.1.50:18002/v1",
            kind="vllm",
            source="user",
            routable=True,
        ),
        FleetNode(
            id="tensorfold",
            label="TensorFold",
            base_url="http://127.0.0.1:18003/v1/chat/completions",
            kind="tensorfold",
            source="user",
            routable=True,
        ),
        FleetNode(
            id="strata",
            label="Strata",
            base_url="http://127.0.0.1:18004",
            kind="strata",
            source="user",
            routable=True,
            default_model="gemma4-27b",
        ),
        FleetNode(
            id="disabled-box",
            label="Disabled Box",
            base_url="http://127.0.0.1:18005",
            kind="vllm",
            source="user",
            enabled=False,
        ),
        FleetNode(
            id="cloud-custom",
            label="Cloud Remote",
            base_url="https://api.example.com/v1",
            kind="openai-compat",
            source="user",
            routable=True,
        ),
    ]
    app.state.platform.config.fleet_nodes = [n.model_dump() for n in nodes]
    # Topology child and peer node must NEVER leak into localEngines.
    fleet._children["vllm"] = [
        FleetNode(
            id="vllm-child",
            label="Proxy Child",
            base_url="http://127.0.0.1:19999",
            kind="vllm",
            source="topology",
            parent_id="vllm",
        )
    ]
    fleet.set_peer_nodes(
        "peer1",
        [
            FleetNode(
                id="peer-0123456789",
                label="Desk GPU",
                base_url="http://127.0.0.1:19998",
                kind="omlx",
                source="peer",
                peer_id="peer1",
            )
        ],
        {"peer-0123456789": ["peer-model"]},
        answered=True,
    )
    sampler.record(
        nodes[0],
        NodeSnapshot(
            node=nodes[0],
            status="online",
            evidence="direct",
            models=[ModelEntry(id="qwen3-coder-30b", context_length=131072)],
        ),
    )
    sampler.record(
        nodes[1],
        NodeSnapshot(
            node=nodes[1],
            status="online",
            evidence="direct",
            models=[
                ModelEntry(id="deepseek-r1-32b", max_model_len=65536),
                ModelEntry(id="qwen3-32b", max_model_len=32768),
            ],
        ),
    )
    sampler.record(
        nodes[2],
        NodeSnapshot(
            node=nodes[2],
            status="online",
            evidence="direct",
            models=[ModelEntry(id="tensorfold-coder-14b", max_model_len=98304)],
        ),
    )


# --------------------------------------------------------------------------- #
# 1. GET /build/app/pi/config — secret redaction, resources, localEngines
# --------------------------------------------------------------------------- #


def test_extract_env_var_distinguishes_env_refs_from_raw_values():
    assert PCFG.extract_env_var("OPENAI_API_KEY") == "OPENAI_API_KEY"
    assert PCFG.extract_env_var("$VLLM_API_KEY") == "VLLM_API_KEY"
    assert PCFG.extract_env_var("${OMLX_TOKEN}") == "OMLX_TOKEN"
    # Raw secrets, shell directives, and no-underscore tokens are NEVER echoed.
    assert PCFG.extract_env_var("placeholder-raw-value-12345") == ""
    assert PCFG.extract_env_var("!pass show my-provider") == ""
    assert PCFG.extract_env_var("ABCDEF0123456789") == ""
    assert PCFG.extract_env_var("AKIA_NOT_AN_ENV_VAR") == ""
    assert PCFG.extract_env_var("") == ""


async def test_get_config_redacts_raw_secrets_exposes_env_refs_and_lists_resources_and_local_engines(
    tmp_path, isolated_pi_dir
):
    raw_secret = "local-placeholder-unexposed-value-999"
    (isolated_pi_dir / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "raw-prov": {
                        "baseUrl": "http://127.0.0.1:9001/v1",
                        "api": "openai-completions",
                        "apiKey": raw_secret,
                        "models": [
                            {
                                "id": "m-raw",
                                "name": "Raw Model",
                                "reasoning": True,
                                "input": ["text", "image"],
                                "contextWindow": 65536,
                                "maxTokens": 8192,
                            }
                        ],
                    },
                    "env-bare": {
                        "baseUrl": "https://gateway.example.org/v1",
                        "api": "anthropic-messages",
                        "apiKey": "GATEWAY_API_KEY",
                        "models": [{"id": "m-env"}],
                    },
                    "env-dollar": {
                        "baseUrl": "https://gateway2.example.org/v1",
                        "api": "openai-completions",
                        "apiKey": "${SECOND_GATEWAY_KEY}",
                        "models": [],
                    },
                    "no-key": {
                        "baseUrl": "http://127.0.0.1:9002/v1",
                        "api": "openai-completions",
                        "models": [],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    (isolated_pi_dir / "settings.json").write_text(
        json.dumps(
            {
                "defaultProvider": "raw-prov",
                "defaultModel": "m-raw",
                "defaultThinkingLevel": "medium",
                "compaction": {"enabled": False, "reserveTokens": 12000},
                "packages": ["npm:pi-helper", {"source": "git:local-pack", "extensions": ["x.ts"]}],
            }
        ),
        encoding="utf-8",
    )
    (isolated_pi_dir / "extensions").mkdir()
    (isolated_pi_dir / "extensions" / "plan.ts").write_text("// ext\n", encoding="utf-8")
    (isolated_pi_dir / "extensions" / ".hidden.ts").write_text("// ignore\n", encoding="utf-8")
    (isolated_pi_dir / "skills" / "refactor").mkdir(parents=True)
    (isolated_pi_dir / "prompts").mkdir()
    (isolated_pi_dir / "prompts" / "review.md").write_text("# review\n", encoding="utf-8")
    (isolated_pi_dir / "APPEND_SYSTEM.md").write_text("Be concise.\n", encoding="utf-8")

    app = create_app(str(tmp_path / "home"))
    _seed_local_fleet(app)

    async with client(app) as c:
        resp = await c.get("/build/app/pi/config")
    assert resp.status_code == 200, resp.text
    # Hard security check: the raw secret NEVER appears anywhere in the response.
    assert raw_secret not in resp.text

    body = resp.json()
    assert Path(body["agent_dir"]) == isolated_pi_dir

    provs = {p["id"]: p for p in body["providers"]}
    assert provs["raw-prov"]["hasApiKey"] is True
    assert provs["raw-prov"]["apiKeyEnv"] == ""
    assert "apiKey" not in provs["raw-prov"]
    assert provs["raw-prov"]["models"] == [
        {
            "id": "m-raw",
            "name": "Raw Model",
            "reasoning": True,
            "input": ["text", "image"],
            "contextWindow": 65536,
            "maxTokens": 8192,
        }
    ]
    assert provs["env-bare"]["hasApiKey"] is True
    assert provs["env-bare"]["apiKeyEnv"] == "GATEWAY_API_KEY"
    assert provs["env-dollar"]["hasApiKey"] is True
    assert provs["env-dollar"]["apiKeyEnv"] == "SECOND_GATEWAY_KEY"
    assert provs["no-key"]["hasApiKey"] is False
    assert provs["no-key"]["apiKeyEnv"] == ""

    assert body["settings"]["defaultProvider"] == "raw-prov"
    assert body["settings"]["defaultModel"] == "m-raw"
    assert body["settings"]["defaultThinkingLevel"] == "medium"
    assert body["settings"]["compaction"] == {"enabled": False, "reserveTokens": 12000}
    assert body["settings"]["packages"][0] == "npm:pi-helper"

    assert body["resources"] == {
        "extensions": ["plan.ts"],
        "skills": ["refactor"],
        "prompts": ["review.md"],
        "hasAppendSystem": True,
    }

    engines = {e["id"]: e for e in body["localEngines"]}
    assert set(engines) == {"omlx", "vllm", "tensorfold", "strata"}
    assert engines["omlx"]["baseUrl"] == "http://127.0.0.1:18001/v1"
    assert engines["omlx"]["label"] == "oMLX Studio"
    assert engines["omlx"]["models"] == [{"id": "qwen3-coder-30b", "name": "qwen3-coder-30b"}]
    assert engines["vllm"]["baseUrl"] == "http://192.168.1.50:18002/v1"
    assert [m["id"] for m in engines["vllm"]["models"]] == ["deepseek-r1-32b", "qwen3-32b"]
    assert engines["tensorfold"]["baseUrl"] == "http://127.0.0.1:18003/v1"
    assert engines["strata"]["baseUrl"] == "http://127.0.0.1:18004/v1"
    assert engines["strata"]["models"] == [{"id": "gemma4-27b", "name": "gemma4-27b"}]


# --------------------------------------------------------------------------- #
# 2. PUT /build/app/pi/config — validation, key preservation, .bak, unknown keys
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://127.0.0.1:8000/v1",
        "http://",
        "http://user:pass@127.0.0.1:8000/v1",
        "http://127.0.0.1:8000/v1 bad",
    ],
)
async def test_put_rejects_invalid_base_url_and_writes_nothing(tmp_path, isolated_pi_dir, bad_url):
    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        resp = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {"id": "bad", "baseUrl": bad_url, "api": "openai-completions", "models": []}
                ],
                "settings": {"defaultProvider": "bad"},
            },
        )
    assert resp.status_code == 400
    assert resp.json()["detail"]
    assert not (isolated_pi_dir / "models.json").exists()
    assert not (isolated_pi_dir / "settings.json").exists()


async def test_put_preserves_existing_keys_unknown_fields_and_writes_atomic_backups(
    tmp_path, isolated_pi_dir
):
    preserved_secret = "existing-disk-placeholder-secret-777"
    orig_models = {
        "customTopLevel": {"keep": True},
        "providers": {
            "local-a": {
                "baseUrl": "http://127.0.0.1:8000/v1",
                "api": "openai-completions",
                "apiKey": preserved_secret,
                "headers": {"X-Custom": "keep-me"},
                "authHeader": True,
                "models": [
                    {
                        "id": "coder-1",
                        "name": "Old Name",
                        "reasoning": False,
                        "input": ["text"],
                        "contextWindow": 32768,
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                        "compat": {"supportsDeveloperRole": False},
                    }
                ],
            },
            "env-p": {
                "baseUrl": "https://api.example.org/v1",
                "api": "openai-completions",
                "apiKey": "$KEEP_THIS_SPELLING",
                "models": [],
            },
            "clear-me": {
                "baseUrl": "http://127.0.0.1:8009/v1",
                "api": "openai-completions",
                "apiKey": "to-be-cleared-placeholder",
                "models": [],
            },
        },
    }
    orig_settings = {
        "sessionDir": "/custom/pi/sessions",
        "defaultProjectTrust": "always",
        "theme": "nord",
        "defaultProvider": "old",
        "compaction": {"enabled": True, "reserveTokens": 16384, "keepRecentTokens": 20000},
        "packages": [{"source": "npm:rich-pkg", "extensions": ["only-this.ts"]}],
    }
    orig_models_bytes = json.dumps(orig_models, indent=2).encode("utf-8")
    orig_settings_bytes = json.dumps(orig_settings, indent=2).encode("utf-8")
    (isolated_pi_dir / "models.json").write_bytes(orig_models_bytes)
    (isolated_pi_dir / "settings.json").write_bytes(orig_settings_bytes)

    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        resp = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "local-a",
                        "baseUrl": "http://127.0.0.1:8001/v1",
                        "api": "openai-completions",
                        # apiKey omitted -> existing raw key MUST be preserved!
                        "models": [
                            {
                                "id": "coder-1",
                                "name": "Coder One",
                                "reasoning": True,
                                "input": ["text", "image"],
                                "contextWindow": 131072,
                                "maxTokens": 16384,
                            }
                        ],
                    },
                    {
                        "id": "env-p",
                        "baseUrl": "https://api.example.org/v1",
                        "api": "openai-completions",
                        "apiKeyEnv": "KEEP_THIS_SPELLING",
                        "models": [],
                    },
                    {
                        "id": "clear-me",
                        "baseUrl": "http://127.0.0.1:8009/v1",
                        "api": "openai-completions",
                        "clearApiKey": True,
                        "models": [],
                    },
                ],
                "settings": {
                    "defaultProvider": "local-a",
                    "defaultModel": "coder-1",
                    "defaultThinkingLevel": "high",
                    "compaction": {"enabled": False},
                    "packages": ["npm:rich-pkg", "npm:second-pkg"],
                },
                "reload": False,
            },
        )
    assert resp.status_code == 200, resp.text
    assert preserved_secret not in resp.text
    res = resp.json()
    assert res["ok"] is True
    assert res["reloaded"] == 0

    # Atomic .bak backups hold exact original bytes; zero leftover .tmp files.
    assert (isolated_pi_dir / "models.json.bak").read_bytes() == orig_models_bytes
    assert (isolated_pi_dir / "settings.json.bak").read_bytes() == orig_settings_bytes
    assert list(isolated_pi_dir.glob("*.tmp")) == []

    # Verify models.json on disk kept unknown keys + existing secret + cleared key.
    disk_models = json.loads((isolated_pi_dir / "models.json").read_text(encoding="utf-8"))
    assert disk_models["customTopLevel"] == {"keep": True}
    pa = disk_models["providers"]["local-a"]
    assert pa["apiKey"] == preserved_secret
    assert pa["headers"] == {"X-Custom": "keep-me"}
    assert pa["authHeader"] is True
    assert pa["models"][0]["name"] == "Coder One"
    assert pa["models"][0]["cost"] == {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    assert pa["models"][0]["compat"] == {"supportsDeveloperRole": False}
    assert disk_models["providers"]["env-p"]["apiKey"] == "$KEEP_THIS_SPELLING"
    assert "apiKey" not in disk_models["providers"]["clear-me"]

    # Verify settings.json on disk kept unknown top-level, compaction, and rich package keys.
    disk_settings = json.loads((isolated_pi_dir / "settings.json").read_text(encoding="utf-8"))
    assert disk_settings["sessionDir"] == "/custom/pi/sessions"
    assert disk_settings["defaultProjectTrust"] == "always"
    assert disk_settings["theme"] == "nord"
    assert disk_settings["defaultProvider"] == "local-a"
    assert disk_settings["defaultModel"] == "coder-1"
    assert disk_settings["defaultThinkingLevel"] == "high"
    assert disk_settings["compaction"] == {
        "enabled": False,
        "reserveTokens": 16384,
        "keepRecentTokens": 20000,
    }
    assert disk_settings["packages"] == [
        {"source": "npm:rich-pkg", "extensions": ["only-this.ts"]},
        "npm:second-pkg",
    ]


# --------------------------------------------------------------------------- #
# 3. Live Pi reload + pi_catalog immediate refresh on PUT
# --------------------------------------------------------------------------- #


async def test_put_reloads_idle_pi_live_and_marks_busy_pi_for_restart(
    tmp_path, monkeypatch, isolated_pi_dir
):
    work = tmp_path / "work"
    work.mkdir()
    log = tmp_path / "fake.log"
    steps = _steps(PI_READ) + [
        {"await": "command", "command": "reload"},
        {
            "out": {"id": "x", "type": "response", "command": "reload", "success": True, "data": {}},
            "reply_to_command": "reload",
        },
        {"await": "command", "command": "get_available_models"},
        {
            "out": {
                "id": "x",
                "type": "response",
                "command": "get_available_models",
                "success": True,
                "data": {"models": [{"provider": "omlx", "id": "qwen3-coder-30b", "name": "Qwen3 Coder"}]},
            },
            "reply_to_command": "get_available_models",
        },
    ]
    _fake_pi(monkeypatch, _scenario(tmp_path, steps, "pi_reload"), log)
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    async with client(app) as c:
        s_idle = await new_session(c, work, harness="pi")
        r0 = await asyncio.wait_for(
            c.post(f"/build/app/sessions/{s_idle['id']}/turn", json={"text": "hi", "turn_id": "t0"}),
            30,
        )
        assert r0.status_code == 200

        # Also create a second Pi session simulated as busy with an active turn.
        s_busy = await new_session(c, work, harness="pi")
        live_busy = svc._live(
            await asyncio.to_thread(S.store.get, app.state.platform.engine, s_busy["id"])
        )
        live_busy.proc = type("_P", (), {"alive": True})()
        busy_turn = S.HostedTurn("t-busy", s_busy["id"])
        live_busy.turn = busy_turn

        resp = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "omlx",
                        "baseUrl": "http://127.0.0.1:18001/v1",
                        "api": "openai-completions",
                        "models": [{"id": "qwen3-coder-30b", "name": "Qwen3 Coder"}],
                    }
                ],
                "settings": {"defaultProvider": "omlx", "defaultModel": "qwen3-coder-30b"},
                "reload": True,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["reloaded"] == 1
        assert live_busy.restart is True, "busy Pi session must be scheduled for restart, never interrupted"
        busy_turn.end("completed")
        live_busy.proc = None
    await stop_all(app)
    cmds = [m.get("type") for m in sent(log)]
    assert "reload" in cmds


async def test_put_invalidates_and_refreshes_pi_catalog_immediately(
    tmp_path, monkeypatch, isolated_pi_dir
):
    log = tmp_path / "catalog.log"
    _fake_pi(monkeypatch, CATALOG, log)
    monkeypatch.setattr(PC, "AUTO_PROBE", True)
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    # Simulate a recent failed probe backoff that invalidate_and_refresh must clear.
    PC._FAILED_AT[str(svc._pi_catalog)] = 10**12
    async with client(app) as c:
        resp = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "omlx",
                        "baseUrl": "http://127.0.0.1:18001/v1",
                        "api": "openai-completions",
                        "models": [{"id": "m1", "name": "M1"}],
                    }
                ],
                "reload": True,
            },
        )
        assert resp.status_code == 200
        await until(lambda: not PC.reading(svc._pi_catalog) and len(starts(log)) == 1)
    assert P.cached_models(svc._pi_catalog), "catalog re-probe populated cached Pi models"


# --------------------------------------------------------------------------- #
# 4. POST /build/app/pi/sync-local — oMLX / vLLM / TensorFold / Strata merge
# --------------------------------------------------------------------------- #


async def test_sync_local_merges_engines_idempotently_and_preserves_other_providers(
    tmp_path, isolated_pi_dir
):
    user_secret = "user-kept-placeholder-token-42"
    (isolated_pi_dir / "models.json").write_text(
        json.dumps(
            {
                "extraMeta": "keep",
                "providers": {
                    "custom-cloud": {
                        "baseUrl": "https://custom.example.org/v1",
                        "api": "openai-completions",
                        "apiKey": user_secret,
                        "models": [{"id": "cloud-m1", "name": "Cloud M1"}],
                    },
                    "omlx": {
                        "baseUrl": "http://127.0.0.1:9999/v1",
                        "api": "openai-completions",
                        "apiKey": "OMLX_CUSTOM_KEY",
                        "models": [
                            {
                                "id": "qwen3-coder-30b",
                                "name": "My Custom Name",
                                "reasoning": True,
                                "input": ["text", "image"],
                                "maxTokens": 32768,
                            },
                            {"id": "manual-extra", "name": "Manual Extra"},
                        ],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    app = create_app(str(tmp_path / "home"))
    _seed_local_fleet(app)

    async with client(app) as c:
        # Sync ONLY selected subset first (oMLX + Strata).
        r1 = await c.post("/build/app/pi/sync-local", json={"engineIds": ["omlx", "strata"]})
        assert r1.status_code == 200, r1.text
        assert user_secret not in r1.text
        b1 = r1.json()
        assert b1["ok"] is True
        assert b1["synced"] == ["omlx", "strata"]
        assert b1["reloaded"] == 0

        # Sync ALL local engines (oMLX, vLLM, TensorFold, Strata).
        r2 = await c.post("/build/app/pi/sync-local", json={})
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["synced"] == ["omlx", "vllm", "tensorfold", "strata"]
        after_first_full = (isolated_pi_dir / "models.json").read_text(encoding="utf-8")

        # Second identical full sync MUST be strictly idempotent.
        r3 = await c.post("/build/app/pi/sync-local", json={})
        assert r3.status_code == 200
        after_second_full = (isolated_pi_dir / "models.json").read_text(encoding="utf-8")
        assert after_second_full == after_first_full

        # Empty engineIds syncs nothing.
        r4 = await c.post("/build/app/pi/sync-local", json={"engineIds": []})
        assert r4.status_code == 200 and r4.json()["synced"] == []

    disk = json.loads((isolated_pi_dir / "models.json").read_text(encoding="utf-8"))
    assert disk["extraMeta"] == "keep"
    # Existing user provider + secret completely untouched.
    assert disk["providers"]["custom-cloud"]["apiKey"] == user_secret
    assert disk["providers"]["custom-cloud"]["models"] == [{"id": "cloud-m1", "name": "Cloud M1"}]

    # Existing oMLX provider updated baseUrl, preserved apiKey & model customizations, filled contextWindow.
    omlx = disk["providers"]["omlx"]
    assert omlx["baseUrl"] == "http://127.0.0.1:18001/v1"
    assert omlx["apiKey"] == "OMLX_CUSTOM_KEY"
    by_id = {m["id"]: m for m in omlx["models"]}
    assert set(by_id) == {"qwen3-coder-30b", "manual-extra"}
    assert by_id["qwen3-coder-30b"]["name"] == "My Custom Name"
    assert by_id["qwen3-coder-30b"]["reasoning"] is True
    assert by_id["qwen3-coder-30b"]["contextWindow"] == 131072
    assert by_id["qwen3-coder-30b"]["maxTokens"] == 32768

    # Newly merged vLLM, TensorFold, Strata engines have normalized /v1 URLs and models.
    assert disk["providers"]["vllm"]["baseUrl"] == "http://192.168.1.50:18002/v1"
    assert [m["id"] for m in disk["providers"]["vllm"]["models"]] == ["deepseek-r1-32b", "qwen3-32b"]
    assert disk["providers"]["vllm"]["models"][0]["contextWindow"] == 65536
    assert disk["providers"]["tensorfold"]["baseUrl"] == "http://127.0.0.1:18003/v1"
    assert disk["providers"]["tensorfold"]["models"][0]["id"] == "tensorfold-coder-14b"
    assert disk["providers"]["strata"]["baseUrl"] == "http://127.0.0.1:18004/v1"
    assert disk["providers"]["strata"]["models"][0]["id"] == "gemma4-27b"
    assert (isolated_pi_dir / "models.json.bak").is_file()


async def test_put_falls_back_to_restart_when_pi_refuses_live_reload(
    tmp_path, monkeypatch, isolated_pi_dir
):
    work = tmp_path / "work"
    work.mkdir()
    log = tmp_path / "fake-refuse.log"
    steps = _steps(PI_READ) + [
        {"await": "command", "command": "reload"},
        {
            "out": {
                "id": "x",
                "type": "response",
                "command": "reload",
                "success": False,
                "error": "Unknown command: reload",
            },
            "reply_to_command": "reload",
        },
    ]
    _fake_pi(monkeypatch, _scenario(tmp_path, steps, "pi_reload_refuse"), log)
    app = create_app(str(tmp_path / "home"))
    svc = S.service_for(app.state.platform)
    async with client(app) as c:
        s = await new_session(c, work, harness="pi")
        r0 = await asyncio.wait_for(
            c.post(f"/build/app/sessions/{s['id']}/turn", json={"text": "hi", "turn_id": "t0"}),
            30,
        )
        assert r0.status_code == 200
        resp = await c.put(
            "/build/app/pi/config",
            json={"settings": {"defaultThinkingLevel": "low"}, "reload": True},
        )
        assert resp.status_code == 200
        assert resp.json()["reloaded"] == 0
        assert svc.live[s["id"]].restart is True
    await stop_all(app)


async def test_put_rejects_invalid_settings_and_duplicates_atomically(
    tmp_path, isolated_pi_dir
):
    (isolated_pi_dir / "models.json").write_text('{"providers": {"kept": {"baseUrl": "http://127.0.0.1:8000/v1", "models": []}}}\n', encoding="utf-8")
    orig = (isolated_pi_dir / "models.json").read_text(encoding="utf-8")
    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        # Invalid thinking level must NOT overwrite models.json even if providers is valid.
        r1 = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [{"id": "new-one", "baseUrl": "http://127.0.0.1:8001/v1", "models": []}],
                "settings": {"defaultThinkingLevel": "ultra-bogus"},
            },
        )
        assert r1.status_code == 400
        assert (isolated_pi_dir / "models.json").read_text(encoding="utf-8") == orig

        # Duplicate provider id -> 400.
        r2 = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {"id": "dup", "baseUrl": "http://127.0.0.1:8001/v1", "models": []},
                    {"id": "dup", "baseUrl": "http://127.0.0.1:8002/v1", "models": []},
                ]
            },
        )
        assert r2.status_code == 400 and "Duplicate provider" in r2.json()["detail"]

        # Duplicate model id inside same provider -> 400.
        r3 = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "p1",
                        "baseUrl": "http://127.0.0.1:8001/v1",
                        "models": [{"id": "m1"}, {"id": "m1"}],
                    }
                ]
            },
        )
        assert r3.status_code == 400 and "duplicate model" in r3.json()["detail"].lower()

        # Non-positive contextWindow -> 400.
        r4 = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "p1",
                        "baseUrl": "http://127.0.0.1:8001/v1",
                        "models": [{"id": "m1", "contextWindow": 0}],
                    }
                ]
            },
        )
        assert r4.status_code == 400
    assert (isolated_pi_dir / "models.json").read_text(encoding="utf-8") == orig


@pytest.mark.parametrize(
    "bad_fields",
    [
        {"apiKeyEnv": "!whoami"},
        {"apiKeyEnv": "OPENAI API KEY"},
        {"apiKeyEnv": "OPENAI_API_KEY\n"},
        {"apiKeyEnv": "bad-env-name"},
        {"apiKey": "!pass show mykey"},
        {"apiKey": "  !echo injected"},
        {"apiKey": "line1\nline2"},
        {"apiKey": "bad\x00key"},
    ],
)
async def test_put_rejects_shell_command_and_invalid_api_key_or_env_inputs(
    tmp_path, isolated_pi_dir, bad_fields
):
    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        resp = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "p1",
                        "baseUrl": "http://127.0.0.1:8001/v1",
                        "api": "openai-completions",
                        "models": [],
                        **bad_fields,
                    }
                ]
            },
        )
    assert resp.status_code == 400, (bad_fields, resp.text)
    assert not (isolated_pi_dir / "models.json").exists()


async def test_put_preserves_existing_bang_directive_on_disk_when_omitted(
    tmp_path, isolated_pi_dir
):
    (isolated_pi_dir / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "vaulted": {
                        "baseUrl": "http://127.0.0.1:8001/v1",
                        "api": "openai-completions",
                        "apiKey": "!pass show existing-local",
                        "models": [],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    app = create_app(str(tmp_path / "home"))
    async with client(app) as c:
        g = await c.get("/build/app/pi/config")
        assert "!pass show" not in g.text
        assert g.json()["providers"][0]["hasApiKey"] is True
        assert g.json()["providers"][0]["apiKeyEnv"] == ""
        r = await c.put(
            "/build/app/pi/config",
            json={
                "providers": [
                    {
                        "id": "vaulted",
                        "baseUrl": "http://127.0.0.1:8002/v1",
                        "api": "openai-completions",
                        "models": [],
                    }
                ],
                "reload": False,
            },
        )
        assert r.status_code == 200
    disk = json.loads((isolated_pi_dir / "models.json").read_text(encoding="utf-8"))
    assert disk["providers"]["vaulted"]["apiKey"] == "!pass show existing-local"


async def test_put_and_sync_local_refuse_corrupt_json_without_clobbering_or_writing_bak(
    tmp_path, isolated_pi_dir
):
    corrupt_models = b"{not valid json at all"
    corrupt_settings = b'["not-an-object"]'
    (isolated_pi_dir / "models.json").write_bytes(corrupt_models)
    (isolated_pi_dir / "settings.json").write_bytes(corrupt_settings)

    app = create_app(str(tmp_path / "home"))
    _seed_local_fleet(app)
    async with client(app) as c:
        # GET stays forgiving.
        g = await c.get("/build/app/pi/config")
        assert g.status_code == 200

        # PUT refuses malformed models.json and touches nothing.
        r_put_m = await c.put(
            "/build/app/pi/config",
            json={"providers": [{"id": "p1", "baseUrl": "http://127.0.0.1:8001/v1", "models": []}]},
        )
        assert r_put_m.status_code == 400 and "invalid JSON" in r_put_m.json()["detail"]

        # PUT refuses non-object settings.json and touches nothing.
        r_put_s = await c.put(
            "/build/app/pi/config",
            json={"settings": {"defaultProvider": "p1"}},
        )
        assert r_put_s.status_code == 400 and "JSON object" in r_put_s.json()["detail"]

        # sync-local refuses malformed models.json and touches nothing.
        r_sync = await c.post("/build/app/pi/sync-local", json={})
        assert r_sync.status_code == 400 and "invalid JSON" in r_sync.json()["detail"]

    assert (isolated_pi_dir / "models.json").read_bytes() == corrupt_models
    assert (isolated_pi_dir / "settings.json").read_bytes() == corrupt_settings
    assert not (isolated_pi_dir / "models.json.bak").exists()
    assert not (isolated_pi_dir / "settings.json.bak").exists()


async def test_put_and_sync_local_never_double_probe_local_engines(
    tmp_path, monkeypatch, isolated_pi_dir
):
    from iron_jarvis.providers import local_servers_seen as _lss

    monkeypatch.setattr(_lss, "PROBE_FORCED_OFF", False)
    probes: list[str] = []

    def fake_probe(base_url: str, headers=None):
        probes.append(base_url)
        return ([{"id": "probed-m1", "name": "probed-m1"}], {"probed-m1": 65536})

    monkeypatch.setattr(PCFG, "_probe_local_models", fake_probe)
    app = create_app(str(tmp_path / "home"))
    app.state.platform.config.fleet_nodes = [
        FleetNode(
            id="omlx-cold",
            label="oMLX Cold",
            base_url="http://127.0.0.1:18099",
            kind="omlx",
            source="user",
            routable=True,
        ).model_dump()
    ]

    async with client(app) as c:
        # sync-local probes at most ONCE (reuses discovered list in response config).
        r_sync = await c.post("/build/app/pi/sync-local", json={})
        assert r_sync.status_code == 200
        assert len(probes) == 1
        assert r_sync.json()["config"]["localEngines"][0]["models"] == [
            {"id": "probed-m1", "name": "probed-m1"}
        ]

        # PUT does not re-probe missing local engines.
        probes.clear()
        r_put = await c.put("/build/app/pi/config", json={"settings": {"defaultThinkingLevel": "low"}, "reload": False})
        assert r_put.status_code == 200
        assert probes == []
