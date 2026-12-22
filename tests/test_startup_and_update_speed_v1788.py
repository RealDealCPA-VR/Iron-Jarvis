"""Regression tests for startup, packaging, and CI/update speedups (v1.788.0).

Every optimization here is strictly quality-preserving:
  - CachedAPIRoute reuses immutable FastAPI/Pydantic route metadata across
    create_app() calls without retaining Platform/Engine references (GC-safe).
  - core/db.py caches blank SQLite schema bytes in memory for fresh DBs and
    falls back transparently whenever DDL helpers are monkeypatched.
  - guide/corpus.py defers disk reads until first Guide access and caches
    parsed sections keyed by (mtime_ns, size).
  - packaging/ironjarvis_entry.py fast-paths the packaged 7-arg `serve`
    invocation without importing Typer/Rich while keeping bare `serve` slow.
  - desktop/integrity.js exports async manifest verification; desktop/main.js
    caches clean install verification stamps across normal reboots and prewarms
    the hidden BrowserWindow as soon as Next.js answers.
  - Packaging trims unused Chromium locales, standalone dev/sharp bloat, and
    third-party test/header data without removing any runtime feature.
  - CI workflows enable uv/pnpm/Next/PyInstaller/Vosk caches, run `publish` on
    ubuntu-latest, and skip dashboard `pnpm install` on Python shards that do
    not contain tests needing `dashboard/node_modules`.
"""

from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import sys
import weakref
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- #
# 1. FastAPI route template cache (daemon/route_cache.py)
# --------------------------------------------------------------------------- #


def test_cached_api_route_reuses_templates_and_releases_platform(tmp_path):
    from iron_jarvis.daemon import app as app_mod
    from iron_jarvis.daemon import route_cache

    with route_cache._CACHE_LOCK:
        route_cache._TEMPLATES.clear()
    assert len(route_cache._TEMPLATES) == 0

    app1 = app_mod.create_app(str(tmp_path / "r1"))
    n_after_first = len(route_cache._TEMPLATES)
    assert n_after_first > 400, f"expected hundreds of cached route templates, got {n_after_first}"

    app2 = app_mod.create_app(str(tmp_path / "r2"))
    # Second create_app reuses the exact same templates (no unbounded growth).
    assert len(route_cache._TEMPLATES) == n_after_first

    # Real endpoints and OpenAPI generation work normally on the cached-template app.
    with TestClient(app2) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200 and r_health.json()["status"] == "ok"
        r_proj = client.get("/projects")
        assert r_proj.status_code == 200
        r_guide = client.get("/guide/status")
        assert r_guide.status_code == 200
        r_openapi = client.get("/openapi.json")
        assert r_openapi.status_code == 200 and len(r_openapi.json()["paths"]) > 400

    # GC safety: the module-level route template cache must NOT retain Platform
    # or SQLAlchemy engines across repeated create_app() calls (matches
    # test_north_star_platform_freed_v1505_1.ALLOWED_ALIVE == 1).
    del app1, app2, client
    engines = []
    for i in range(6):
        a = app_mod.create_app(str(tmp_path / f"gc_{i}"))
        engines.append(weakref.ref(a.state.platform.engine))
        del a
    for _ in range(3):
        gc.collect()
    alive = sum(1 for ref in engines if ref() is not None)
    assert alive <= 1, f"{alive} of 6 create_app() engines stayed alive while route cache holds {len(route_cache._TEMPLATES)} templates"


# --------------------------------------------------------------------------- #
# 2. Blank SQLite DB template seed (core/db.py)
# --------------------------------------------------------------------------- #


def test_blank_db_template_seeds_fresh_db_and_respects_monkeypatches(tmp_path, monkeypatch):
    from sqlmodel import Session, text

    from iron_jarvis.core import db as db_mod

    db_mod._BLANK_DB_TEMPLATES.clear()

    # First open creates & caches the blank template.
    e1 = db_mod.open_db(tmp_path / "first.db")
    assert len(db_mod._BLANK_DB_TEMPLATES) >= 1
    # Second open seeds from cached bytes and produces a complete, working DB.
    e2 = db_mod.open_db(tmp_path / "second.db")
    try:
        with Session(e2) as s:
            tables = {
                row[0]
                for row in s.exec(text("SELECT name FROM sqlite_master WHERE type='table'")).all()
            }
            assert "project" in tables and "agentrun" in tables and db_mod._FTS_TABLE in tables
            meta = dict(s.exec(text("SELECT key, value FROM _ironjarvis_meta")).all())
            assert db_mod.OLDER_KEPT_SINCE_KEY in meta
    finally:
        e1.dispose()
        e2.dispose()

    # If a test monkeypatches init_db, template seeding MUST step aside so the
    # patched helper actually runs.
    called: list[bool] = []
    real_init = db_mod.init_db

    def tracked_init(engine):
        called.append(True)
        return real_init(engine)

    monkeypatch.setattr(db_mod, "init_db", tracked_init)
    e3 = db_mod.open_db(tmp_path / "patched.db")
    try:
        assert called == [True]
    finally:
        e3.dispose()


# --------------------------------------------------------------------------- #
# 3. Lazy + mtime/size-cached Guide corpus (guide/corpus.py)
# --------------------------------------------------------------------------- #


def test_guide_index_lazy_load_and_mtime_cache_invalidation(tmp_path, monkeypatch):
    from iron_jarvis.guide import corpus as corpus_mod

    doc = tmp_path / "GUIDE.md"
    doc.write_text("# Intro\nAlpha banana topic.\n", encoding="utf-8")
    specs = (("intro", "GUIDE.md", "Intro Guide"),)

    parse_calls = 0
    real_split = corpus_mod.split_markdown

    def counting_split(slug, title, text, **kw):
        nonlocal parse_calls
        parse_calls += 1
        return real_split(slug, title, text, **kw)

    monkeypatch.setattr(corpus_mod, "BUNDLED_DOCS", specs)
    monkeypatch.setattr(corpus_mod, "doc_path", lambda rel: tmp_path / rel)
    monkeypatch.setattr(corpus_mod, "split_markdown", counting_split)
    with corpus_mod._DOC_CACHE_LOCK:
        corpus_mod._DOC_PARSE_CACHE.clear()

    # Constructing GuideIndex does NOT parse files from disk yet.
    g1 = corpus_mod.GuideIndex()
    assert parse_calls == 0

    # First access parses once.
    hits = g1.search("banana")
    assert len(hits) == 1 and parse_calls == 1

    # Second GuideIndex pointing at the unchanged file hits the mtime/size cache.
    g2 = corpus_mod.GuideIndex()
    assert len(g2.search("banana")) == 1
    assert parse_calls == 1, "expected second GuideIndex to reuse parsed doc cache"

    # Modifying the file invalidates the cache entry and re-parses.
    doc.write_text("# Intro\nUpdated mango topic with extra text.\n", encoding="utf-8")
    st = doc.stat()
    os.utime(doc, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    g3 = corpus_mod.GuideIndex()
    assert len(g3.search("mango")) == 1
    assert parse_calls == 2


# --------------------------------------------------------------------------- #
# 4. Packaged `serve` fast path (packaging/ironjarvis_entry.py + serve_fast.py)
# --------------------------------------------------------------------------- #


def test_packaged_serve_fast_path_skips_typer_and_rich(tmp_path):
    # Verify in a clean subprocess that matching the 7-arg packaged launch
    # dispatches through daemon.serve_fast without importing typer or rich.
    code = f"""
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, str(Path({str(ROOT / "src")!r})))
spec = importlib.util.spec_from_file_location("ij_entry", {str(ROOT / "packaging" / "ironjarvis_entry.py")!r})
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# Bare `serve` and invalid ports must NOT fast-path (preserves test_entry_fast_paths_v1333).
assert mod._fast_path(["serve"]) is None
assert mod._fast_path(["serve", "--help"]) is None
assert mod._fast_path(["serve", "--host", "127.0.0.1", "--port", "99999", "--root", "/tmp"]) is None

# Exact packaged 7-arg form fast-paths and never imports typer or rich.
import iron_jarvis.daemon.serve_fast as sf
seen = []
sf.run_serve = lambda **kw: (seen.append(kw) or 0)
rc = mod._fast_path(["serve", "--host", "127.0.0.1", "--port", "8799", "--root", {str(tmp_path)!r}])
assert rc == 0, rc
assert seen == [{{"host": "127.0.0.1", "port": 8799, "root": {str(tmp_path)!r}}}], seen
assert "typer" not in sys.modules, "typer was imported on fast serve path"
assert "rich" not in sys.modules, "rich was imported on fast serve path"
print("OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stdout + proc.stderr


# --------------------------------------------------------------------------- #
# 5. Desktop async manifest check, stamp caching, and hidden window prewarm
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_desktop_integrity_async_matches_sync(tmp_path):
    script = f"""
const fs = require("fs");
const path = require("path");
const integrity = require({json.dumps(str(ROOT / "desktop" / "integrity.js"))});

(async () => {{
  const resDir = {json.dumps(str(tmp_path / "res"))};
  fs.mkdirSync(path.join(resDir, "daemon"), {{ recursive: true }});
  fs.writeFileSync(path.join(resDir, "daemon", "a.bin"), "hello");
  fs.writeFileSync(path.join(resDir, "daemon", "b.bin"), "world!");

  const manifest = integrity.buildManifest(resDir, ["daemon"], "1.788.0");
  const s1 = integrity.verifyManifest(resDir, manifest);
  const a1 = await integrity.verifyManifestAsync(resDir, manifest, 2);
  if (!s1.ok || !a1.ok || a1.checked !== 2) throw new Error("clean mismatch: " + JSON.stringify({{ s1, a1 }}));

  fs.unlinkSync(path.join(resDir, "daemon", "a.bin"));
  fs.writeFileSync(path.join(resDir, "daemon", "b.bin"), "wrong-size-now");
  const s2 = integrity.verifyManifest(resDir, manifest);
  const a2 = await integrity.verifyManifestAsync(resDir, manifest, 2);
  if (s2.ok || a2.ok) throw new Error("damaged not caught");
  if (JSON.stringify(a2.missing) !== JSON.stringify(s2.missing)) throw new Error("missing mismatch");
  if (JSON.stringify(a2.mismatched) !== JSON.stringify(s2.mismatched)) throw new Error("mismatched mismatch");
  console.log("OK");
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "OK" in proc.stdout, proc.stdout + proc.stderr


def test_desktop_main_wires_cached_integrity_and_hidden_prewarm():
    main_js = (ROOT / "desktop" / "main.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "install-verified.json" in main_js
    assert "verifyInstallIntegrity({ allowCached: !pendingUpdate })" in main_js
    assert "setImmediate(verifyInstallIntegrityInBackground)" in main_js
    assert "function prewarmMainWindow()" in main_js
    assert "function onDashboardReady()" in main_js
    assert "function discardPrewarmedMainWindow()" in main_js
    assert "ij-service-ready" in main_js

    daemon_tsx = (ROOT / "dashboard" / "lib" / "daemon.tsx").read_text(encoding="utf-8").replace("\r\n", "\n")
    events_ts = (ROOT / "dashboard" / "lib" / "useEvents.ts").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "ij-service-ready" in daemon_tsx
    assert "ij-service-ready" in events_ts


# --------------------------------------------------------------------------- #
# 6. Packaging trims and CI workflow caches / Ubuntu publish
# --------------------------------------------------------------------------- #


def test_packaging_trims_locales_dev_bloat_and_third_party_tests():
    pkg = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    langs = pkg["build"].get("electronLanguages")
    assert langs == ["en-US", "en-GB"], langs

    next_cfg = (ROOT / "dashboard" / "next.config.mjs").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "unoptimized: true" in next_cfg
    assert "outputFileTracingExcludes" in next_cfg
    assert "node_modules/typescript/**" in next_cfg

    after_pack = (ROOT / "desktop" / "afterPack.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "SKIP_STANDALONE_PKGS" in after_pack
    for mod in ("typescript", "sharp", "@img"):
        assert f'"{mod}"' in after_pack

    spec = (ROOT / "packaging" / "ironjarvis.spec").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "def _not_bloat_data(" in spec
    assert "_not_bloat_data(e)" in spec


def test_ci_workflows_use_caches_shard_pruning_and_ubuntu_publish():
    rel = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8").replace("\r\n", "\n"))
    tests_wf = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n"))
    linux_wf = yaml.safe_load((ROOT / ".github" / "workflows" / "linux-release.yml").read_text(encoding="utf-8").replace("\r\n", "\n"))

    # Release publish job runs on ubuntu-latest (pure gh/git/bash, ~15s vs 3m Windows boot).
    assert rel["jobs"]["publish"]["runs-on"] == "ubuntu-latest"

    # uv cache enabled on Python shards and build jobs.
    for wf, job_name in ((rel, "python"), (rel, "windows-installer"), (tests_wf, "backend"), (linux_wf, "python"), (linux_wf, "build")):
        uv_step = next(s for s in wf["jobs"][job_name]["steps"] if str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
        assert uv_step.get("with", {}).get("enable-cache") is True, (job_name, uv_step)

    # pnpm cache configured with pnpm/action-setup BEFORE setup-node.
    for wf, job_name in ((rel, "suite"), (rel, "python"), (rel, "windows-installer"), (tests_wf, "dashboard"), (linux_wf, "python"), (linux_wf, "dashboard"), (linux_wf, "build")):
        steps = wf["jobs"][job_name]["steps"]
        pnpm_i = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("pnpm/action-setup@"))
        node_i = next(i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/setup-node@"))
        assert pnpm_i < node_i, (job_name, pnpm_i, node_i)
        assert steps[node_i].get("with", {}).get("cache") == "pnpm", job_name

    # Both Windows and Linux Python shards gate `Install dashboard deps` on BOTH
    # Python test files that read dashboard/node_modules (zero skipped tests).
    for wf in (rel, linux_wf):
        steps = wf["jobs"]["python"]["steps"]
        plan_step = next(s for s in steps if s.get("id") == "shard_plan")
        assert "test_update_rehearsal_v1338" in plan_step["run"]
        assert "test_harness_checkers_v1387" in plan_step["run"]
        dash_install = next(s for s in steps if s.get("name") == "Install dashboard deps")
        assert dash_install.get("if") == "steps.shard_plan.outputs.need_dash == 'true'"

    # Vosk model, Next.js build cache, and PyInstaller work dir are cached on installer builds.
    for wf, job_name in ((rel, "windows-installer"), (linux_wf, "build")):
        paths = [
            str(s.get("with", {}).get("path", ""))
            for s in wf["jobs"][job_name]["steps"]
            if str(s.get("uses", "")).startswith("actions/cache@")
        ]
        assert "desktop/resources/vosk-model" in paths, (job_name, paths)
        assert "dashboard/.next/cache" in paths, (job_name, paths)
        assert "packaging/build" in paths, (job_name, paths)
