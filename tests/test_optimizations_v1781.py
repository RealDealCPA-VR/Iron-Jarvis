"""Targeted regression & proof tests for v1.781.0 optimization waves (1-4)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.desktop.programs import DesktopPrograms
from iron_jarvis.fleet.probes import _probe_llamacpp, lmstudio_models
from iron_jarvis.fleet.registry import FleetNode
from iron_jarvis.kits.door import add_from_target
from iron_jarvis.kits.housekeeping import post_update_check_if_changed
from iron_jarvis.kits.plugged import plugged_in
from iron_jarvis.kits.suggestions import list_suggestions, record_capability_gap
from iron_jarvis.mcp.manifest import PackManifest
from iron_jarvis.memory.embedding_cache import EmbeddingStore
from iron_jarvis.memory.embeddings import MockEmbedder
from iron_jarvis.memory.models import MemoryRecord
from iron_jarvis.memory.retrieval import SqliteVectorRetriever
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.routing import heuristic_tier, model_rank
from iron_jarvis.skills.framework import SkillRegistry


def test_wave1_passive_meta_tools_do_not_force_heavy_tier():
    meta_only = [
        {"name": "escalate_to_agent"},
        {"name": "workflow_draft"},
        {"name": "find_capability"},
    ]
    assert heuristic_tier("hello there", meta_only, "chat") == "light"
    assert heuristic_tier("hello there", [*meta_only, {"name": "read_file"}], "chat") == "heavy"


def test_wave1_model_rank_uses_size_buckets_for_unknown_local_models():
    assert model_rank("ollama", "qwen3-4b-instruct") == 1
    assert model_rank("ollama", "mistral-nemo-12b-q4") == 2
    assert model_rank("ollama", "custom-70b-fp8") == 3


def test_wave1_lmstudio_loaded_context_caps_theoretical_max():
    models = lmstudio_models({
        "models": [
            {
                "key": "qwen3-30b-a3b",
                "max_context_length": 131_072,
                "loaded_instances": [{"config": {"context_length": 8192}}],
            }
        ]
    })
    assert len(models) == 1
    assert models[0].context_length == 8192
    assert models[0].max_model_len == 8192


def test_wave1_llamacpp_probe_reads_props_n_ctx():
    node = FleetNode(id="llama", label="llama", base_url="http://127.0.0.1:8080/v1", kind="llamacpp")

    def _get(url: str, headers=None):  # noqa: ANN001
        if url.endswith("/models"):
            return SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "qwen3-8b", "status": {"value": "loaded"}}]}, text="")
        if url.endswith("/props"):
            return SimpleNamespace(status_code=200, json=lambda: {"default_generation_settings": {"n_ctx": 16384}}, text="")
        return SimpleNamespace(status_code=404, json=lambda: {}, text="")

    snap = _probe_llamacpp(node, "http://127.0.0.1:8080", _get)
    assert len(snap.models) == 1
    assert snap.models[0].context_length == 16384


def test_wave1_openai_note_reuse_reads_llamacpp_timings_cache_n():
    from iron_jarvis.providers.adapters.base import LLMResponse

    resp = LLMResponse(text="hi", usage={"input_tokens": 1000, "output_tokens": 50})
    OpenAIAdapter(model="qwen3-8b", base_url="http://127.0.0.1:8080/v1", provider_name="custom")._note_reuse(
        resp, {"timings": {"cache_n": 820}}
    )
    assert resp.usage["cache_read_input_tokens"] == 820


def test_wave1_embedding_store_mem_lru_and_vector_matrix_cache(tmp_path: Path):
    engine = make_engine(tmp_path / "vec.db")
    init_db(engine)

    store = EmbeddingStore(engine)
    store.put("alpha", [1.0, 0.0, 0.0], model="mock")
    # Second read served from in-memory LRU without error.
    assert store.get("alpha", model="mock") == [1.0, 0.0, 0.0]

    emb = MockEmbedder()
    ret = SqliteVectorRetriever(engine, emb)
    ret.add(MemoryRecord(layer="semantic", scope_id="s1", key="k1", text="quarterly tax deadline april"))
    ret.add(MemoryRecord(layer="semantic", scope_id="s1", key="k2", text="chocolate cake recipe"))

    hits1, note1 = ret.search_report("tax deadline", k=2, layer="semantic", scope_id="s1")
    assert note1 == ""
    assert hits1[0][0].text.startswith("quarterly tax")
    # Second query hits pre-normalized matrix cache and stays identical.
    hits2, note2 = ret.search_report("tax deadline", k=2, layer="semantic", scope_id="s1")
    assert note2 == ""
    assert [r.id for r, _ in hits2] == [r.id for r, _ in hits1]
    # Adding a new row invalidates the cache immediately.
    ret.add(MemoryRecord(layer="semantic", scope_id="s1", key="k3", text="tax deadline extension form"))
    hits3, _ = ret.search_report("extension form", k=3, layer="semantic", scope_id="s1")
    assert hits3[0][0].text.endswith("extension form")


def test_wave2_pack_manifest_skips_unchanged_rewrite(tmp_path: Path):
    mf = PackManifest(tmp_path)
    specs = [{"name": "list_items", "description": "read only", "inputSchema": {"type": "object"}}]
    first = mf.record("demo", specs)
    p = mf.path("demo")
    mtime1 = p.stat().st_mtime_ns
    second = mf.record("demo", specs)
    assert second["at"] == first["at"]
    assert p.stat().st_mtime_ns == mtime1


def test_wave2_skill_discovery_prunes_node_modules_and_git(tmp_path: Path):
    good = tmp_path / "good-skill"
    good.mkdir()
    (good / "SKILL.md").write_text("---\nname: good-skill\ndescription: real skill\n---\nbody\n", encoding="utf-8")

    bad = tmp_path / "node_modules" / "pkg"
    bad.mkdir(parents=True)
    (bad / "SKILL.md").write_text("---\nname: bad-skill\ndescription: ignored\n---\nbody\n", encoding="utf-8")

    reg = SkillRegistry().discover_recursive(tmp_path, source="custom")
    assert reg.get("good-skill") is not None
    assert reg.get("bad-skill") is None


def test_wave4_desktop_programs_register_off_and_door_exe_add(tmp_path: Path):
    engine = make_engine(tmp_path / "prog.db")
    init_db(engine)
    progs = DesktopPrograms(engine)

    fake_exe = tmp_path / "QuickTool.exe"
    fake_exe.write_bytes(b"MZ")

    row = progs.register_off(str(fake_exe), name="QuickTool")
    assert row["access"] == "off"
    assert row["name"] == "QuickTool"

    platform = SimpleNamespace(
        config=SimpleNamespace(home=tmp_path),
        desktop_programs=progs,
    )
    res = add_from_target(platform, str(fake_exe), approved=True)
    assert res["added"] is True
    assert progs.get(str(fake_exe))["access"] == "off"


def test_wave4_post_update_check_runs_once_per_version(tmp_path: Path):
    (tmp_path / "kits").mkdir(parents=True)
    platform = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    first = post_update_check_if_changed(platform, "1.781.0")
    assert first is not None
    assert first["current_version"] == "1.781.0"
    second = post_update_check_if_changed(platform, "1.781.0")
    assert second is None


def test_wave4_suggestions_dismiss_and_popular_synced_folders(tmp_path: Path, monkeypatch):
    record_capability_gap(tmp_path, "search my notion docs")
    res = record_capability_gap(tmp_path, "search my notion docs")
    assert res["suggestion"] is not None
    assert len(list_suggestions(tmp_path, status="pending")) == 1

    # Mock discovered local synced Google Drive folder on this PC.
    fake_drive = tmp_path / "Google Drive"
    fake_drive.mkdir()
    monkeypatch.setattr(
        "iron_jarvis.connections.specs.discover_synced_cloud_folders",
        lambda **kw: [SimpleNamespace(provider="google_drive", label="Google Drive", path=fake_drive)],
    )
    platform = SimpleNamespace(
        config=SimpleNamespace(home=tmp_path, mcp_servers=[]),
        integrations=SimpleNamespace(list_status=lambda: []),
        desktop_programs=SimpleNamespace(all=lambda: []),
        connections=SimpleNamespace(list_all=lambda: []),
        projects=SimpleNamespace(list_all=lambda: []),
        registry=SimpleNamespace(list_all=lambda: []),
        ltm=SimpleNamespace(list_sources=lambda: []),
        skills=SimpleNamespace(list=lambda: []),
    )
    data = plugged_in(platform)
    gd = next(item for item in data["popular"] if item["id"] == "google_drive")
    assert gd["synced_folders"] == [{"label": "Google Drive", "path": str(fake_drive)}]
