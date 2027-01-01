"""Stage 2 Wave 2 wire integration tests (v1.831.0 -> v1.832.0).

Verifies all three permanent backend choke points working together end-to-end:

1. ``core/http.py`` (Pattern 1):
   - Top-level imports are strictly stdlib-only.
   - ``CONTROL_PORT_SET_ALLOWLIST`` is empty and zero duplicate control-port sets
     exist outside ``core/http.py``; ``kits/contract.py`` and ``kits/door.py``
     both resolve reserved ports through ``core.http.reserved_control_ports()``.
   - SSRF, NAT64 (RFC 6052 / RFC 8215), SIIT, 6to4, Teredo, non-canonical IPv4,
     and sync/async gzip decompression bombs are blocked with bounded memory.
2. ``core/safe_paths.py`` (Pattern 2):
   - Stdlib-only (+ sibling ``.pathcase``) with zero ``core -> tools`` inversion.
   - Zero bare ``os.path.isjunction(`` calls across ``src/iron_jarvis/``.
   - ``iron_proxy/service.py`` is migrated to ``core.safe_paths`` and removed from
     ``REPARSE_METADATA_ALLOWLIST``.
   - ``iron_proxy/service.py`` and ``core/fs_policy.py`` preserve lexical UNC /
     NT-object zero-I/O checks, OneDrive Files On-Demand cloud-placeholder safety
     (while failing closed on junctions, unknown tags, and zero-tag reparse
     points), and ``PERF-2`` ``SkillRegistry.repopulate`` lstat efficiency.
3. Paired-phone true default-deny (Pattern 3):
   - Ceilings hold (``len(census.ALLOWED) <= 410``,
     ``len(PHONE_ALLOWED_SETTINGS) <= 30``) with dynamic ``PHONE_PC_ONLY_KEYS``.
   - All 348 pinned ``PC_ONLY_ROUTES`` and all 10 ``FRESH_ROUTES`` stay intact.
   - A synthetic FastAPI route and a synthetic ``SettingDef`` both fail closed
     from a paired phone while remaining allowed on the PC.
4. Cross-choke-point composition & ``docs/DEPENDENCIES.md`` lockstep:
   - ``kits/door.py`` composes ``core/http`` (control-port/SSRF) and
     ``core/safe_paths`` (UNC + junction refusal on memory folders).
   - ``docs/DEPENDENCIES.md`` matches ``scripts/gen_dep_graph.py`` with zero
     eager outgoing edges from ``core``.

Offline, Windows + Linux portable, zero bare ``sleep(``, zero secret-shaped
literals, zero ``load_map(``, CRLF-normalized source reads.
"""

from __future__ import annotations

import ast
import gzip
import importlib.util
import os
import stat
import sys
import tracemalloc
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.routing import Route, WebSocketRoute

from iron_jarvis.core import fs_policy as FS
from iron_jarvis.core import http as core_http
from iron_jarvis.core import safe_paths as SP
from iron_jarvis.daemon.app import create_app
from iron_jarvis.iron_proxy import service as proxy_service
from iron_jarvis.kits import contract as kits_contract
from iron_jarvis.kits import door as kits_door
from iron_jarvis.kits.lifecycle import KitLifecycleError
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import census as phone_census
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.phone.presses import FRESH_ROUTES
from iron_jarvis.settings import schema as settings_schema
from iron_jarvis.settings import writer as settings_writer
from tests._fakes.phone_pc_only import PC_ONLY_ROUTES

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "iron_jarvis"

WIRE_INSTALL_WORD = "w2-wire-integration-install-word-0001"
PC_IP = "100.100.1.32"
PHONE_IP = "100.64.0.32"
ORIGIN = f"http://{PC_IP}:8789"
SAME_ORIGIN = {"Origin": ORIGIN}


def _read_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _make_dir_link(link: Path, target: Path) -> bool:
    """Create a real NTFS junction on Windows or directory symlink on POSIX."""
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except OSError:
        return False


class _SyncBombResp:
    def __init__(self, chunks: list[bytes], headers: dict[str, str]) -> None:
        self.status_code = 200
        self.headers = httpx.Headers(headers)
        self.request = httpx.Request("GET", "https://example.invalid/bomb")
        self.is_stream_consumed = False
        self._chunks = chunks

    def iter_raw(self, chunk_size: int = 65_536):
        yield from self._chunks


class _AsyncBombResp:
    def __init__(self, chunks: list[bytes], headers: dict[str, str]) -> None:
        self.status_code = 200
        self.headers = httpx.Headers(headers)
        self.request = httpx.Request("GET", "https://example.invalid/bomb")
        self.is_stream_consumed = False
        self._chunks = chunks

    async def aiter_raw(self, chunk_size: int = 65_536):
        for chunk in self._chunks:
            yield chunk


# --------------------------------------------------------------------------- #
# 1. Track W2-A choke point + kits/{contract,door}.py cross-track handoff
# --------------------------------------------------------------------------- #


async def test_w2_wire_http_choke_point_unified_ports_ssrf_and_gzip_bomb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests import test_http_choke_point as http_gate

    # Top-level imports of core/http.py remain strictly stdlib-only.
    http_tree = ast.parse(_read_lf(SRC_ROOT / "core" / "http.py"), filename="core/http.py")
    eager_roots: set[str] = set()
    for stmt in http_tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                eager_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level > 0:
                eager_roots.add("iron_jarvis")
            elif stmt.module:
                eager_roots.add(stmt.module.split(".", 1)[0])
    non_stdlib = sorted(
        mod
        for mod in eager_roots
        if mod != "__future__" and mod not in sys.stdlib_module_names
    )
    assert non_stdlib == []

    # CONTROL_PORT_SET_ALLOWLIST is now completely empty and zero duplicates exist.
    assert http_gate.CONTROL_PORT_SET_ALLOWLIST == frozenset()
    http_gate.test_no_duplicate_control_port_sets_outside_core_http()

    # Unified control-plane ports across core.http, kits.contract, and kits.door.
    assert kits_contract.RESERVED_OWN_PAGE_PORTS == core_http.CONTROL_PORTS
    assert kits_door._control_plane_ports is core_http.reserved_control_ports

    monkeypatch.setenv("IRONJARVIS_PORT", "19787")
    monkeypatch.setenv("IRONJARVIS_PROXY_PORT", "19765")
    expected_ports = core_http.reserved_control_ports()
    assert {8787, 8788, 8765, 19787, 19765} <= expected_ports
    assert kits_door._control_plane_ports() == expected_ports

    for blocked_port in (8787, 8788, 8765, 19787, 19765):
        url = f"http://127.0.0.1:{blocked_port}/ui"
        assert kits_contract.valid_own_page_url(url) is False, url
        with pytest.raises(KitLifecycleError) as exc_info:
            kits_door._validate_web_service_base_url(url, "wire-svc")
        assert exc_info.value.code == "unsafe_base_url"

    assert kits_contract.valid_own_page_url("http://127.0.0.1:19800/ui") is True
    # Manifest-level contract validation stays pure & P0-compatible.
    assert kits_contract.validate_manifest({
        "contract": 1,
        "id": "wire-demo",
        "name": "Wire Demo",
        "version": "1.0.0",
        "own_pages": [{"address": "http://127.0.0.1:19800/ui"}],
        "units": [{"kind": "skill", "path": "skills/demo"}],
    }) == []

    # SSRF / NAT64 / SIIT / 6to4 / Teredo / non-canonical IPv4 blocked via core.http.
    for bad_url in (
        "http://169.254.169.254/latest/meta-data",
        "http://[64:ff9b::169.254.169.254]/",
        "http://[64:ff9b:1::10.0.0.1]/",
        "http://[::ffff:0:169.254.169.254]/",
        "http://[2002:a9fe:a9fe::1]/",
        "http://[2001:0:a9fe:a9fe:0:0:f7f7:f7f7]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.0.0.1:19787/health",
        "http://[::1]:19765/iron/health",
    ):
        with pytest.raises(ValueError):
            core_http.validate_outbound_url(bad_url, policy="allow_private")

    # Sync + async gzip decompression bombs fail with bounded memory.
    bomb = gzip.compress(b"Z" * (16 * 1024 * 1024), compresslevel=9)
    assert len(bomb) < 64 * 1024
    chunks = [bomb[i : i + 4096] for i in range(0, len(bomb), 4096)]

    tracemalloc.start()
    try:
        with pytest.raises(httpx.ReadError, match="exceeded"):
            core_http.read_bounded_response(
                _SyncBombResp(chunks, {"Content-Encoding": "gzip"}), 4096
            )
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, f"sync gzip bomb peaked at {peak} bytes"

    with pytest.raises(httpx.ReadError, match="exceeded"):
        await core_http.aread_bounded_response(
            _AsyncBombResp(chunks, {"Content-Encoding": "gzip"}), 4096
        )

    with pytest.raises(httpx.ReadError, match="unsupported or stacked"):
        core_http.read_bounded_response(
            _SyncBombResp([b"abc"], {"Content-Encoding": "gzip, gzip"}), 100
        )


# --------------------------------------------------------------------------- #
# 2. Track W2-B choke point + iron_proxy/service.py handoff + PERF-2
# --------------------------------------------------------------------------- #


def test_w2_wire_safe_paths_iron_proxy_fs_policy_onedrive_and_perf2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.skills import framework as skill_fw
    from tests import test_safe_paths_choke_point as sp_gate

    # Stdlib-only (+ sibling .pathcase) and zero core -> tools inversion.
    sp_gate.test_safe_paths_stdlib_only_and_no_core_to_tools_inversion()

    # Zero bare os.path.isjunction( anywhere in src/iron_jarvis/.
    sp_gate.test_ast_zero_bare_os_path_isjunction_anywhere_in_src()

    # iron_proxy/service.py migrated to core.safe_paths & removed from allowlist.
    assert "iron_proxy/service.py" not in sp_gate.REPARSE_METADATA_ALLOWLIST
    assert proxy_service._is_link_path is SP.is_link_or_junction
    sp_gate.test_ast_zero_raw_reparse_bitmasks_outside_allowlist()

    # Lexical UNC / NT-object / device refusal in core.safe_paths & core.fs_policy
    # performs ZERO filesystem I/O.
    unc_samples = (
        r"\\attacker.invalid\share\secrets\.secrets.key",
        "//attacker.invalid/share/file.txt",
        r"\\?\UNC\attacker.invalid\share\file.txt",
        r"\??\UNC\attacker.invalid\share\file.txt",
        r"\??\\C:\Users\secret.txt",
        "/??//C:/Users/secret.txt",
        r"\\.\pipe\evil",
    )
    with monkeypatch.context() as mc:
        def _forbid_io(*_a: Any, **_kw: Any) -> Any:
            raise AssertionError("Filesystem I/O forbidden during lexical UNC check")

        mc.setattr(os, "stat", _forbid_io)
        mc.setattr(os, "lstat", _forbid_io)
        mc.setattr(Path, "resolve", _forbid_io)
        for sample in unc_samples:
            assert SP.is_unc_or_device_path(sample) is True, sample
            assert SP.is_network_spelling(sample) is True, sample
            assert FS._network_text(sample) is (os.name == "nt"), sample
        if os.name == "nt":
            assert FS.is_protected_path(r"\\attacker.invalid\share\secrets\.secrets.key") is True
    assert FS.is_protected_path("//attacker.invalid/share/secrets/.secrets.key") is True

    # OneDrive Files On-Demand cloud placeholders (0x9000101A) stay allowed in BOTH
    # iron_proxy/service.py and core/fs_policy.py, while junctions (0xA0000003),
    # unknown reparse tags (0x8000001B), and zero-tag reparse points fail closed.
    onedrive_home = tmp_path / "OneDriveHome"
    (onedrive_home / "logs").mkdir(parents=True)
    od_log = onedrive_home / "logs" / "iron-proxy.log"
    od_log.write_text("Control API token: wire-demo-token-12345\n", encoding="utf-8")

    real_lstat = os.lstat

    def _mock_onedrive_lstat(p: Any, *a: Any, **k: Any) -> Any:
        st = real_lstat(p, *a, **k)
        if Path(str(p)) in (onedrive_home, onedrive_home / "logs", od_log):
            return SimpleNamespace(
                st_mode=st.st_mode,
                st_file_attributes=0x410,
                st_reparse_tag=0x9000101A,
            )
        return st

    with monkeypatch.context() as mc:
        mc.setattr(os, "lstat", _mock_onedrive_lstat)
        assert proxy_service._is_link_path(od_log) is False
        assert FS.is_link_or_junction(od_log) is False
        assert FS.has_link_or_junction_ancestor(od_log, root=onedrive_home) is False
        svc = proxy_service.IronProxyService(
            SimpleNamespace(home=onedrive_home, iron_proxy_enabled=True),
            register=False,
        )
        svc._mask_logs()
    masked_log = od_log.read_text(encoding="utf-8")
    assert "wire-demo-token-12345" not in masked_log
    assert "Control API token: " + "*" * len("wire-demo-token-12345") in masked_log

    for bad_tag in (0xA0000003, 0x8000001B, 0):
        fake_bad = SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644,
            st_file_attributes=0x400,
            st_reparse_tag=bad_tag,
        )
        with monkeypatch.context() as mc:
            mc.setattr(os, "lstat", lambda _p, *a, **k: fake_bad)
            assert proxy_service._is_link_path(od_log) is True, hex(bad_tag)
            assert FS.is_link_or_junction(od_log) is True, hex(bad_tag)

    # PERF-2 speed + security preserved through core.safe_paths:
    # 25 skills scan with <20 lstat calls/skill while still blocking junctions & UNC.
    sk_home = tmp_path / "perf2_home"
    skills_dir = sk_home / "skills"
    n_skills = 25
    for i in range(n_skills):
        d = skills_dir / f"w2-skill-{i:02d}"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: w2-skill-{i:02d}\ndescription: Skill {i}\ncreated_by: user\n---\n\nBody.\n",
            encoding="utf-8",
        )
    outside = tmp_path / "outside_skill"
    outside.mkdir()
    (outside / "SKILL.md").write_text(
        "---\nname: evil-junc-skill\ndescription: blocked\n---\n\nLEAK\n",
        encoding="utf-8",
    )
    linked_skill = _make_dir_link(skills_dir / "evil-junc-skill", outside)

    lstat_count = 0

    def _counting_lstat(p: Any, *a: Any, **k: Any) -> Any:
        nonlocal lstat_count
        lstat_count += 1
        return real_lstat(p, *a, **k)

    with monkeypatch.context() as mc:
        mc.setattr(skill_fw, "external_skill_roots", lambda: [])
        mc.setattr(skill_fw, "marketplace_catalog_dirs", lambda *a, **k: [])
        mc.setattr(skill_fw, "claude_trash_dirs", lambda *a, **k: [])
        mc.setattr(os, "lstat", _counting_lstat)
        reg = skill_fw.SkillRegistry()
        reg.repopulate(sk_home, extra_paths=[r"\\attacker.invalid\share\skills"])

    if linked_skill:
        assert reg.get("evil-junc-skill") is None
    loaded = len(reg.list())
    assert loaded >= n_skills
    assert lstat_count / loaded < 20.0, f"PERF-2 regressed: {lstat_count}/{loaded} lstat/skill"


# --------------------------------------------------------------------------- #
# 3. Track W2-C paired-phone true default-deny end-to-end
# --------------------------------------------------------------------------- #


async def test_w2_wire_paired_phone_true_default_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ceilings & dynamic PHONE_PC_ONLY_KEYS invariants.
    assert len(phone_census.ALLOWED) <= 410
    assert len(settings_writer.PHONE_ALLOWED_SETTINGS) <= 30
    assert settings_writer.PHONE_ALLOWED_SETTINGS <= set(settings_schema.BY_KEY)
    assert settings_writer.PHONE_ALLOWED_SETTINGS.isdisjoint(settings_writer.PHONE_REFUSED_KEYS)
    assert settings_writer.PHONE_ALLOWED_SETTINGS.isdisjoint(settings_writer.PHONE_PC_ONLY_KEYS)
    assert settings_writer.PHONE_REFUSED_KEYS.isdisjoint(settings_writer.PHONE_PC_ONLY_KEYS)
    expected_pc_only = frozenset(
        d.key
        for d in settings_schema.SETTINGS
        if d.key not in settings_writer.PHONE_ALLOWED_SETTINGS
        and d.key not in settings_writer.PHONE_REFUSED_KEYS
        and d.key not in settings_writer._PHONE_MUTATION_ONLY_PC_KEYS
        and not d.destination
    )
    assert settings_writer.PHONE_PC_ONLY_KEYS == expected_pc_only

    # Live app check: 348 PC_ONLY_ROUTES + 10 FRESH_ROUTES + synthetic route & setting.
    monkeypatch.setenv("IRONJARVIS_TOKEN", WIRE_INSTALL_WORD)
    app = create_app(str(tmp_path / "w2_phone_app"))
    try:
        app_routes: set[tuple[str, str]] = set()
        for r in app.routes:
            if isinstance(r, WebSocketRoute):
                app_routes.add(("WS", r.path))
            elif isinstance(r, Route):
                app_routes |= {(m, r.path) for m in (r.methods or []) if m != "HEAD"}

        assert len(PC_ONLY_ROUTES) == 348
        for rt, want_cls in PC_ONLY_ROUTES.items():
            assert rt in app_routes, rt
            assert rt not in phone_census.ALLOWED, rt
            got = phone_allowed.refusal_for(*rt)
            assert got is not None and got.key == want_cls, (rt, got, want_cls)

        assert len(FRESH_ROUTES) == 10
        for rt in FRESH_ROUTES:
            assert rt in app_routes, rt
            assert rt in phone_census.ALLOWED, rt
            assert phone_allowed.refusal_for(*rt) is None, rt

        # Register synthetic FastAPI routes after app creation (neither in ALLOWED nor REFUSED).
        @app.get("/_w2_wire_synth_get")
        async def _w2_synth_get():
            return {"ok": True, "kind": "get"}

        @app.post("/_w2_wire_synth_post")
        async def _w2_synth_post():
            return {"ok": True, "kind": "post"}

        door = PhoneDoor(app.state.platform, app)
        app.state.platform.phone_door = door

        # PC control: synthetic routes return 200.
        pc_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51332))
        async with httpx.AsyncClient(
            transport=pc_transport,
            base_url="http://127.0.0.1:8787",
            headers={"Authorization": f"Bearer {WIRE_INSTALL_WORD}"},
        ) as pc:
            assert (await pc.get("/_w2_wire_synth_get")).status_code == 200
            assert (await pc.post("/_w2_wire_synth_post")).status_code == 200

        # Paired phone: synthetic routes default-deny with HTTP 403 NOT_YET.
        ph_transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51333))
        async with aclosing(
            httpx.AsyncClient(transport=ph_transport, base_url=ORIGIN, follow_redirects=False)
        ) as ph:
            code, _ = door.codes.make()
            pair = await ph.post("/pair", data={"code": code, "name": "W2WirePhone"}, headers=SAME_ORIGIN)
            assert pair.status_code == 303
            for method, path in (
                ("GET", "/api/_w2_wire_synth_get"),
                ("POST", "/api/_w2_wire_synth_post"),
            ):
                resp = await ph.request(
                    method, path, headers=SAME_ORIGIN, json={} if method == "POST" else None
                )
                assert resp.status_code == 403, (method, path, resp.status_code, resp.text)
                body = resp.json()
                assert body["code"] == phone_allowed.CODE
                assert body["detail"] == phone_allowed.NOT_YET

            # Falsifiability: adding only GET to census.ALLOWED opens GET while POST stays 403.
            monkeypatch.setattr(
                phone_census,
                "ALLOWED",
                phone_census.ALLOWED | {("GET", "/_w2_wire_synth_get")},
            )
            ok_resp = await ph.get("/api/_w2_wire_synth_get", headers=SAME_ORIGIN)
            assert ok_resp.status_code == 200 and ok_resp.json()["ok"] is True
            still_403 = await ph.post("/api/_w2_wire_synth_post", headers=SAME_ORIGIN, json={})
            assert still_403.status_code == 403 and still_403.json()["detail"] == phone_allowed.NOT_YET

        # Synthetic SettingDef defaults to refused from phone (even with tier="allow",
        # put=True, pc_only=False, destination="").
        syn_key = "w2_wire_synthetic_setting"
        syn_def = settings_schema.SettingDef(
            key=syn_key,
            label="W2 Wire Synthetic Setting",
            group="general",
            type="bool",
            tier="allow",
            put=True,
            pc_only=False,
            destination="",
        )
        cfg_stub = SimpleNamespace(w2_wire_synthetic_setting=False)
        assert settings_writer.phone_setting_refusal(syn_key, syn_def, True, cfg_stub) is None

        monkeypatch.setitem(settings_schema.BY_KEY, syn_key, syn_def)
        writer = app.state.platform.config_writer
        with as_phone("w2_wire_ph", "W2WirePhone", True):
            ref = settings_writer.phone_setting_refusal(syn_key, syn_def, True, cfg_stub)
            assert ref is not None and "on your PC, not from your phone" in ref
            with pytest.raises(settings_writer.SettingError, match="on your PC, not from your phone"):
                writer.apply({syn_key: True}, actor="phone", journal=False)

        # Falsifiability: explicit allowlist opt-in opens the synthetic setting.
        monkeypatch.setattr(
            settings_writer,
            "PHONE_ALLOWED_SETTINGS",
            settings_writer.PHONE_ALLOWED_SETTINGS | {syn_key},
        )
        with as_phone("w2_wire_ph", "W2WirePhone", True):
            assert settings_writer.phone_setting_refusal(syn_key, syn_def, True, cfg_stub) is None
    finally:
        app.state.platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 4. Cross-choke-point composition & DEPENDENCIES.md lockstep
# --------------------------------------------------------------------------- #


def test_w2_wire_cross_choke_composition_and_dep_graph_sync(tmp_path: Path) -> None:
    # kits/door.py enforces BOTH safe_paths (UNC + directory junction) and http control ports.
    with pytest.raises(KitLifecycleError) as unc_exc:
        kits_door._validate_memory_folder_target(Path(r"\\attacker.invalid\share\notes"), None)
    assert unc_exc.value.code == "unsafe_path"

    outside = tmp_path / "mem_outside"
    outside.mkdir()
    junc = tmp_path / "mem_junc"
    if _make_dir_link(junc, outside):
        with pytest.raises(KitLifecycleError) as junc_exc:
            kits_door._validate_memory_folder_target(junc, None)
        assert junc_exc.value.code == "symlink_refused"

    # docs/DEPENDENCIES.md matches scripts/gen_dep_graph.py and core stays base layer.
    spec = importlib.util.spec_from_file_location(
        "w2_gen_dep_graph", REPO_ROOT / "scripts" / "gen_dep_graph.py"
    )
    assert spec is not None and spec.loader is not None
    dep = importlib.util.module_from_spec(spec)
    sys.modules["w2_gen_dep_graph"] = dep
    spec.loader.exec_module(dep)

    graph = dep.Graph()
    committed = _read_lf(REPO_ROOT / "docs" / "DEPENDENCIES.md")
    assert committed == dep.render(graph)
    assert not graph.pkg_edges(eager=True).get("core")
    assert "iron_jarvis.core.safe_paths" in graph.modules
    assert "iron_jarvis.core.http" in graph.modules
    assert "iron_jarvis.core.http" in graph.mod_imports["iron_jarvis.kits.contract"]
    assert "iron_jarvis.core.http" in graph.mod_imports["iron_jarvis.kits.door"]
    assert "iron_jarvis.core.safe_paths" in graph.mod_imports["iron_jarvis.iron_proxy.service"]
    assert "iron_jarvis.core.safe_paths" in graph.mod_imports["iron_jarvis.core.fs_policy"]
