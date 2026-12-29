"""Cycle 21 Track 21A security, privacy, and stability regression suite (C21-A1..C21-A15)."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import socket
import subprocess
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.providers import egress
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workmap.clients import TurnWall, wall
from iron_jarvis.workmap.clients.store import ClientMap

REPO = Path(__file__).resolve().parents[1]


def _make_dir_link(link: Path, target: Path) -> None:
    """Create a real Windows NTFS directory junction (or POSIX symlink)."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def _make_file_link(link: Path, target: Path) -> bool:
    """Create a file symlink if the OS permits unprivileged symlinks; False if skipped."""
    try:
        os.symlink(str(target), str(link), target_is_directory=False)
        return True
    except OSError:
        return False


def _minimal_manifest(kit_id: str = "demo-kit", **extra: Any) -> dict[str, Any]:
    from iron_jarvis.kits.contract import CONTRACT

    data: dict[str, Any] = {
        "contract": CONTRACT,
        "id": kit_id,
        "name": "Demo Kit",
        "version": "1.0.0",
        "description": "Test kit",
        "author": "Test",
        "units": [{"kind": "skill", "path": "skills/demo"}],
    }
    data.update(extra)
    return data


def _make_ctx(workspace: str | Path, *, session_id: str = "s1", engine: Any = None, home: str | Path | None = None) -> ToolContext:
    cfg = SimpleNamespace(home=str(home or workspace), sandbox_runtime="native")
    return ToolContext(
        workspace=str(workspace),
        session_id=session_id,
        agent_run_id="run_test",
        config=cfg,
        event_bus=None,
        engine=engine,
    )


@contextmanager
def _unread_scope():
    tok = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=False, allowed_once="", unread=True))
    try:
        yield
    finally:
        egress.LOCAL_ONLY.reset(tok)


# --------------------------------------------------------------------------- #
# C21-A1: Kit restore pre-revalidation, "." traversal & sidecar confinement
# --------------------------------------------------------------------------- #


def test_c21_a1_kit_restore_validates_before_move_and_confines_sidecars(tmp_path: Path) -> None:
    from iron_jarvis.kits import door as kit_door
    from iron_jarvis.kits import lifecycle

    home = tmp_path / "home"
    home.mkdir()

    # 1. "." and traversal/reserved undo_id values must raise invalid_undo (never not_found).
    for bad_id in (".", "..", "../escape", "a/b", "a\\b", "con", "x:y", ""):
        with pytest.raises(lifecycle.KitLifecycleError) as ei:
            lifecycle.restore_kit(home, bad_id)
        assert ei.value.code == "invalid_undo", (bad_id, ei.value.code)

    # 2. Install & remove a valid kit, then corrupt .undo.json -> invalid_undo (not raw JSONDecodeError).
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-json"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_json = lifecycle.remove_kit(home, "kit-json")
    undo_entry_json = home / "kits" / ".trash" / rm_json["undo_id"]
    (undo_entry_json / ".undo.json").write_text("{not-valid-json", encoding="utf-8")
    with pytest.raises(lifecycle.KitLifecycleError) as ei_j:
        lifecycle.restore_kit(home, rm_json["undo_id"])
    assert ei_j.value.code == "invalid_undo"

    # 3. Tampered trashed manifest (auto_approve: true) must fail BEFORE moving live or deleting trash.
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-tamp"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_tamp = lifecycle.remove_kit(home, "kit-tamp")
    tamp_entry = home / "kits" / ".trash" / rm_tamp["undo_id"]
    tamp_manifest_p = tamp_entry / "kit" / "plugin.json"
    tampered = json.loads(tamp_manifest_p.read_text(encoding="utf-8"))
    tampered["auto_approve"] = True
    tamp_manifest_p.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(lifecycle.KitLifecycleError) as ei_t:
        lifecycle.restore_kit(home, rm_tamp["undo_id"])
    assert ei_t.value.code == "invalid_manifest"
    assert not (home / "kits" / "kit-tamp").exists(), "tampered kit must NOT be installed live"
    assert tamp_entry.is_dir(), "trash entry must NOT be deleted on refused restore"

    # 4. Junction inside staged_kit is rejected BEFORE moving live.
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-junc"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_junc = lifecycle.remove_kit(home, "kit-junc")
    junc_entry = home / "kits" / ".trash" / rm_junc["undo_id"]
    _make_dir_link(junc_entry / "kit" / "evil-link", outside_dir)
    with pytest.raises(lifecycle.KitLifecycleError) as ei_link:
        lifecycle.restore_kit(home, rm_junc["undo_id"])
    assert ei_link.value.code == "path_traversal"
    assert not (home / "kits" / "kit-junc").exists()

    # 5. door.undo_remove must NOT move arbitrary outside files into custom-tools/ or skills/
    #    even when metadata injects an outside trashed source or tampered kit manifest.
    outside_file = tmp_path / "victim_outside.py"
    outside_file.write_text("print('victim')\n", encoding="utf-8")
    platform = SimpleNamespace(
        config=SimpleNamespace(home=str(home), mcp_servers=[]),
        engine=None,
        skills=None,
    )
    # 5a. Tampered manifest + outside sidecar file in .undo.json
    tamp_meta_p = tamp_entry / ".undo.json"
    tamp_meta = json.loads(tamp_meta_p.read_text(encoding="utf-8"))
    tamp_meta["side_effects"] = [
        {
            "kind": "custom_tool",
            "trashed_files": [
                {
                    "trashed": str(outside_file),
                    "src": str(home / "custom-tools" / "stolen.py"),
                }
            ],
        }
    ]
    tamp_meta_p.write_text(json.dumps(tamp_meta), encoding="utf-8")
    with pytest.raises(lifecycle.KitLifecycleError) as ei_door:
        kit_door.undo_remove(platform, rm_tamp["undo_id"])
    assert ei_door.value.code in ("path_traversal", "invalid_manifest")
    assert outside_file.is_file(), "outside file must never be moved"
    assert not (home / "custom-tools" / "stolen.py").exists()

    # 5b. Valid kit + sidecar source strictly inside trash_entry succeeds end-to-end.
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-good"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_good = lifecycle.remove_kit(home, "kit-good")
    good_entry = home / "kits" / ".trash" / rm_good["undo_id"]
    side_src = good_entry / "side_effects" / "custom_tool_0" / "helper.py"
    side_src.parent.mkdir(parents=True, exist_ok=True)
    side_src.write_text("# clean helper\n", encoding="utf-8")
    good_meta_p = good_entry / ".undo.json"
    good_meta = json.loads(good_meta_p.read_text(encoding="utf-8"))
    good_meta["side_effects"] = [
        {
            "kind": "custom_tool",
            "trashed_files": [
                {
                    "trashed": str(side_src),
                    "src": str(home / "custom-tools" / "helper.py"),
                }
            ],
        }
    ]
    good_meta_p.write_text(json.dumps(good_meta), encoding="utf-8")
    restored = kit_door.undo_remove(platform, rm_good["undo_id"])
    assert restored["restored"] is True
    assert (home / "kits" / "kit-good" / "plugin.json").is_file()
    assert (home / "custom-tools" / "helper.py").is_file()
    assert not good_entry.exists()

    # 5c. custom_tool dir == <home>/custom-tools root is REFUSED (forbid_root_equal=True).
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-ct-root"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_ct = lifecycle.remove_kit(home, "kit-ct-root")
    ct_entry = home / "kits" / ".trash" / rm_ct["undo_id"]
    staged_ct_dir = ct_entry / "side_effects" / "custom_tool_0"
    staged_ct_dir.mkdir(parents=True)
    (staged_ct_dir / "evil.py").write_text("print('evil')\n", encoding="utf-8")
    ct_meta_p = ct_entry / ".undo.json"
    ct_meta = json.loads(ct_meta_p.read_text(encoding="utf-8"))
    ct_meta["side_effects"] = [
        {
            "kind": "custom_tool",
            "dir": str(home / "custom-tools"),
            "trashed_dir": str(staged_ct_dir),
        }
    ]
    ct_meta_p.write_text(json.dumps(ct_meta), encoding="utf-8")
    with pytest.raises(lifecycle.KitLifecycleError) as ei_ct:
        kit_door.undo_remove(platform, rm_ct["undo_id"])
    assert ei_ct.value.code == "path_traversal"
    assert not (home / "custom-tools" / "evil.py").exists()
    assert not (home / "kits" / "kit-ct-root").exists()

    # 5d. Nested NTFS junction INSIDE a trashed skill dir is REFUSED before moving live.
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-nested-junc"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_nj = lifecycle.remove_kit(home, "kit-nested-junc")
    nj_entry = home / "kits" / ".trash" / rm_nj["undo_id"]
    staged_sk_dir = nj_entry / "side_effects" / "skill_0"
    staged_sk_dir.mkdir(parents=True)
    (staged_sk_dir / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n\nhi\n", encoding="utf-8")
    _make_dir_link(staged_sk_dir / "examples", outside_dir)
    nj_meta_p = nj_entry / ".undo.json"
    nj_meta = json.loads(nj_meta_p.read_text(encoding="utf-8"))
    nj_meta["side_effects"] = [
        {
            "kind": "skill",
            "dir": str(home / "skills" / "demo-nested"),
            "trashed_dir": str(staged_sk_dir),
        }
    ]
    nj_meta_p.write_text(json.dumps(nj_meta), encoding="utf-8")
    with pytest.raises(lifecycle.KitLifecycleError) as ei_nj:
        kit_door.undo_remove(platform, rm_nj["undo_id"])
    assert ei_nj.value.code == "symlink_refused"
    assert not (home / "skills" / "demo-nested").exists()
    assert not (home / "kits" / "kit-nested-junc").exists()

    # 5e. restore_kit and door.undo_remove refuse a junctioned home ancestor.
    junc_home = tmp_path / "junc_home"
    _make_dir_link(junc_home, home)
    lifecycle.install_kit(
        home,
        _minimal_manifest("kit-jhome"),
        files={"skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n"},
    )
    rm_jh = lifecycle.remove_kit(home, "kit-jhome")
    with pytest.raises(lifecycle.KitLifecycleError) as ei_jh:
        lifecycle.restore_kit(junc_home, rm_jh["undo_id"])
    assert ei_jh.value.code == "path_traversal"
    junc_plat = SimpleNamespace(
        config=SimpleNamespace(home=str(junc_home), mcp_servers=[]),
        engine=None,
        skills=None,
    )
    with pytest.raises(lifecycle.KitLifecycleError) as ei_jh2:
        kit_door.undo_remove(junc_plat, rm_jh["undo_id"])
    assert ei_jh2.value.code == "symlink_refused"
    assert not (home / "kits" / "kit-jhome").exists()

    # 5f. Failed sidecar move rolls back dest_dir WITHOUT leaving platform components toggled enabled.
    ext_row = {"name": "demo-ext", "enabled": False}
    toggle_plat = SimpleNamespace(
        config=SimpleNamespace(home=str(home), mcp_servers=[ext_row]),
        engine=None,
        skills=None,
    )
    lifecycle.install_kit(
        home,
        _minimal_manifest(
            "kit-rollback",
            units=[
                {"kind": "skill", "path": "skills/demo"},
                {"kind": "extension", "name": "demo-ext", "path": "extensions/demo-ext.json"},
            ],
        ),
        files={
            "skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n\nhi\n",
            "extensions/demo-ext.json": '{"name":"demo-ext"}\n',
        },
        enabled=True,
    )
    rm_rb = lifecycle.remove_kit(home, "kit-rollback")
    rb_entry = home / "kits" / ".trash" / rm_rb["undo_id"]
    rb_side = rb_entry / "side_effects" / "custom_tool_0" / "fail.py"
    rb_side.parent.mkdir(parents=True)
    rb_side.write_text("# x\n", encoding="utf-8")
    rb_meta_p = rb_entry / ".undo.json"
    rb_meta = json.loads(rb_meta_p.read_text(encoding="utf-8"))
    rb_meta["side_effects"] = [
        {
            "kind": "custom_tool",
            "trashed_files": [
                {"trashed": str(rb_side), "src": str(home / "custom-tools" / "fail.py")}
            ],
        }
    ]
    rb_meta_p.write_text(json.dumps(rb_meta), encoding="utf-8")
    real_move = shutil.move

    def _fail_on_sidecar(src: str, dst: str):
        if str(src).endswith("fail.py"):
            raise OSError("disk full during sidecar move")
        return real_move(src, dst)

    orig_door_move = kit_door.shutil.move
    kit_door.shutil.move = _fail_on_sidecar  # type: ignore[assignment]
    try:
        with pytest.raises(OSError, match="disk full"):
            kit_door.undo_remove(toggle_plat, rm_rb["undo_id"])
    finally:
        kit_door.shutil.move = orig_door_move  # type: ignore[assignment]
    assert not (home / "kits" / "kit-rollback").exists(), "kit must be rolled back"
    assert (rb_entry / "kit" / "plugin.json").is_file(), "staged kit must be restored to trash"
    assert ext_row["enabled"] is False, "platform component must NOT be toggled enabled on sidecar failure"


# --------------------------------------------------------------------------- #
# C21-A2: MCP OAuth reserved loopback ports & IP-pinned DNS rebinding defense
# --------------------------------------------------------------------------- #


def test_c21_a2_mcp_sign_in_blocks_reserved_local_ports_and_pins_resolved_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.core import http as core_http
    from iron_jarvis.mcp import sign_in

    # 1. Default reserved local control-plane ports are blocked even with allow_http=True.
    for blocked in (
        "http://127.0.0.1:8787/health",
        "http://127.0.0.1:8788/api",
        "http://localhost:8765/v1/messages",
        "http://[::1]:8787/sessions",
        "https://localhost:8787/sessions",
    ):
        with pytest.raises(sign_in.SignInError):
            sign_in._check_url(blocked, allow_http=True)

    # Env override port is also blocked.
    monkeypatch.setenv("IRONJARVIS_PORT", "9123")
    with pytest.raises(sign_in.SignInError):
        sign_in._check_url("http://127.0.0.1:9123/health", allow_http=True)

    # Legitimate non-reserved local MCP port remains allowed.
    assert sign_in._check_url("http://127.0.0.1:9999/mcp", allow_http=True) == "http://127.0.0.1:9999/mcp"

    # 2. discover() validates resolved DNS IPs on token_endpoint AND registration_endpoint.
    def _fake_fetch_meta(_method: str, url: str, **_kw: Any) -> tuple[int, dict[str, Any]]:
        if "oauth-protected-resource" in url:
            return 200, {
                "resource": "https://mcp.example.com/mcp",
                "authorization_servers": ["https://auth.example.com"],
            }
        return 200, {
            "issuer": "https://auth.example.com",
            "authorization_endpoint": "https://auth.example.com/authorize",
            "token_endpoint": "https://rebind-token.example.com/token",
            "registration_endpoint": "https://auth.example.com/register",
            "code_challenge_methods_supported": ["S256"],
        }

    def _fake_getaddrinfo_bad_token(host: str, port: Any, *_a: Any, **_kw: Any):
        if host == "rebind-token.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", int(port or 443)))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    monkeypatch.setattr(sign_in, "_fetch", _fake_fetch_meta)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo_bad_token)
    with pytest.raises(sign_in.SignInError):
        sign_in.discover("https://mcp.example.com/mcp")

    # Also test registration_endpoint pointing to IMDS IP.
    def _fake_fetch_bad_reg(_method: str, url: str, **_kw: Any) -> tuple[int, dict[str, Any]]:
        if "oauth-protected-resource" in url:
            return 200, {
                "resource": "https://mcp.example.com/mcp",
                "authorization_servers": ["https://auth.example.com"],
            }
        return 200, {
            "issuer": "https://auth.example.com",
            "authorization_endpoint": "https://auth.example.com/authorize",
            "token_endpoint": "https://auth.example.com/token",
            "registration_endpoint": "https://rebind-reg.example.com/register",
            "code_challenge_methods_supported": ["S256"],
        }

    def _fake_getaddrinfo_bad_reg(host: str, port: Any, *_a: Any, **_kw: Any):
        if host == "rebind-reg.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", int(port or 443)))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    monkeypatch.setattr(sign_in, "_fetch", _fake_fetch_bad_reg)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo_bad_reg)
    with pytest.raises(sign_in.SignInError):
        sign_in.discover("https://mcp.example.com/mcp")

    # 3. Real _fetch() pins the validated resolved IP on the outbound connection (Host + sni_hostname).
    monkeypatch.undo()
    recorded: list[dict[str, Any]] = []
    dns_calls: list[str] = []

    def _one_shot_dns(host: str, port: Any, *_a: Any, **_kw: Any):
        dns_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    class _FakeResp:
        status_code = 200
        headers: dict[str, str] = {}

        def iter_bytes(self):
            yield b'{"ok": true}'

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def close(self):
            pass

        @contextmanager
        def stream(self, method: str, url: Any, **kwargs: Any):
            recorded.append({"method": method, "url": str(url), "kwargs": kwargs})
            yield _FakeResp()

    monkeypatch.setattr(socket, "getaddrinfo", _one_shot_dns)
    monkeypatch.setattr(core_http, "client", lambda **_kw: _FakeClient())
    status, data = sign_in._fetch("GET", "https://auth.example.com/meta", allow_http=False)
    assert status == 200 and data == {"ok": True}
    assert dns_calls == ["auth.example.com"]
    assert len(recorded) == 1
    assert recorded[0]["url"] == "https://93.184.216.34/meta"
    assert recorded[0]["kwargs"]["headers"]["Host"] == "auth.example.com"
    assert recorded[0]["kwargs"]["extensions"]["sni_hostname"] == "auth.example.com"

    # 4. DNS lookup failure (gaierror) for a hostname fails CLOSED with ZERO unpinned requests.
    recorded.clear()

    def _failing_dns(_host: str, _port: Any, *_a: Any, **_kw: Any):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(socket, "getaddrinfo", _failing_dns)
    with pytest.raises(sign_in.SignInError) as ei_dns:
        sign_in._fetch("GET", "https://rebind-flaky.example.com/meta", allow_http=False)
    assert ei_dns.value.status == 502
    assert recorded == [], f"must not fall back to unpinned request after gaierror: {recorded}"


# --------------------------------------------------------------------------- #
# C21-A3: Sandbox fence UNC clean_spec, arbitrary forget_tmp, junction tmp
# --------------------------------------------------------------------------- #


def test_c21_a3_sandbox_fence_blocks_unc_arbitrary_forget_and_junction_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.sandbox import fence

    # 1. clean_spec rejects UNC (including mixed-slash), NT/Win32 device paths, drive-less \..., traversal, and non-fence/tmp folders.
    assert fence.clean_spec({"tmp": r"\\example-smb\share\tmp", "copy": r"\\example-smb\share\copy"}) is None
    assert fence.clean_spec({"tmp": r"\\?\C:\fence\tmp\s1", "copy": str(tmp_path / "copy")}) is None
    for sneaky_path in (
        r"/\example-smb\share\tmp",
        r"\/example-smb\share\tmp",
        r"\??\C:\fence\tmp\s1",
        r"/??/C:/fence/tmp/s1",
        r"\fence\tmp\s1",
    ):
        assert fence._is_unc_or_device(sneaky_path) is True, sneaky_path
        assert fence._is_fence_tmp_shape(sneaky_path) is False, sneaky_path
        assert fence.clean_spec({"tmp": sneaky_path, "copy": str(tmp_path / "copy")}, require_tmp_layout=True) is None, sneaky_path
    user_tmp_work = tmp_path / "user_docs" / "tmp" / "important_client_work"
    user_tmp_work.mkdir(parents=True)
    (user_tmp_work / "return.txt").write_text("keep me", encoding="utf-8")
    assert fence.clean_spec({"tmp": str(user_tmp_work), "copy": str(tmp_path / "copy")}) is None

    # Legitimate fence/tmp/<session> shape is accepted.
    good_tmp = tmp_path / "fence" / "tmp" / "sess_ok"
    good_tmp.mkdir(parents=True)
    good_copy = tmp_path / "copy_ok"
    good_copy.mkdir()
    cleaned = fence.clean_spec({"tmp": str(good_tmp), "copy": str(good_copy), "at": "2026-01-01"})
    assert cleaned is not None and cleaned["tmp"] == str(good_tmp)

    # 2. forget_tmp refuses to delete arbitrary .../tmp/<dir> outside fence/tmp/!
    fence.forget_tmp({"tmp": str(user_tmp_work), "copy": str(good_copy)})
    assert (user_tmp_work / "return.txt").is_file(), "arbitrary user tmp folder must NOT be deleted"

    # Legitimate fence/tmp/<session> IS cleaned up by forget_tmp.
    fence.forget_tmp({"tmp": str(good_tmp), "copy": str(good_copy)})
    assert not good_tmp.exists()

    # 3. run_args refuses UNC and junction/symlink tmp (never hands it out as TEMP).
    with pytest.raises(fence.FenceRefused):
        fence.run_args({"tmp": r"\\example-smb\share\tmp"}, None)
    real_outside = tmp_path / "client_folder"
    real_outside.mkdir()
    junc_tmp = tmp_path / "fence" / "tmp" / "junc_sess"
    junc_tmp.parent.mkdir(parents=True, exist_ok=True)
    _make_dir_link(junc_tmp, real_outside)
    with pytest.raises(fence.FenceRefused):
        fence.run_args({"tmp": str(junc_tmp)}, None)

    # 4. prepare_session refuses UNC and junction copy BEFORE os.path.isdir.
    isdir_seen: list[str] = []
    real_isdir = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda p: (isdir_seen.append(str(p)), real_isdir(p))[1])
    with pytest.raises(fence.FenceRefused):
        fence.prepare_session(tmp_path, "s1", r"\\example-smb\share\copy")
    for mixed_unc in (r"/\example-smb\share\copy", r"\/example-smb\share\copy"):
        with pytest.raises(fence.FenceRefused):
            fence.prepare_session(tmp_path, "s1", mixed_unc)
    assert not any("example-smb" in p for p in isdir_seen)

    junc_copy = tmp_path / "copy_junc"
    _make_dir_link(junc_copy, real_outside)
    with pytest.raises(fence.FenceRefused):
        fence.prepare_session(tmp_path, "s2", str(junc_copy))


# --------------------------------------------------------------------------- #
# C21-A4: kits/bundle.py fail-closed collectors & spaces-in-path redaction
# --------------------------------------------------------------------------- #


def test_c21_a4_kits_bundle_fails_closed_on_collectors_and_scrubs_spaced_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.kits import bundle
    from iron_jarvis.workmap.clients import store as client_store

    # 1. Fail-closed collectors when engine or secrets backend raises.
    bad_engine_plat = SimpleNamespace(engine=object(), clients=None, secrets=None)
    monkeypatch.setattr(
        client_store,
        "load_wall_map",
        lambda _eng: (_ for _ in ()).throw(OSError("db locked")),
    )
    with pytest.raises(RuntimeError, match="client names"):
        bundle._collect_client_names(bad_engine_plat)

    class _BrokenSecrets:
        def list(self):
            raise OSError("vault locked")

        def get(self, _k: str):
            return None

    bad_vault_plat = SimpleNamespace(engine=None, clients=None, secrets=_BrokenSecrets())
    with pytest.raises(RuntimeError, match="vault secrets"):
        bundle._collect_vault_values(bad_vault_plat)

    # export_bundle aborts cleanly without writing out_dir when vault errors.
    home = tmp_path / "home"
    (home / "skills" / "demo").mkdir(parents=True)
    (home / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\n\nhello\n", encoding="utf-8"
    )
    out_dir = tmp_path / "exported_fail"
    broken_plat = SimpleNamespace(
        config=SimpleNamespace(home=str(home), mcp_servers=[]),
        engine=None,
        clients=None,
        secrets=_BrokenSecrets(),
    )
    with pytest.raises(RuntimeError, match="vault secrets"):
        bundle.export_bundle(broken_plat, "Demo", "desc", out_dir, skills=["demo"])
    assert not out_dir.exists()

    # 2. Spaces-in-path scrubbing for Windows, POSIX, UNC, and quoted paths.
    s_win, c_win = bundle.scrub_text(
        r"Open C:\Users\Alice Smith\Clients\Acme Tax\2025 Return.xlsx now"
    )
    assert s_win == "Open <LOCAL_PATH> now", s_win
    assert c_win["paths"] >= 1

    s_posix, c_posix = bundle.scrub_text(
        "Open /Users/Alice Smith/Clients/Acme Tax/2025.pdf now"
    )
    assert s_posix == "Open <LOCAL_PATH> now", s_posix
    assert c_posix["paths"] >= 1

    s_unc, c_unc = bundle.scrub_text(
        r"Open \\fileserver\Client Share\Acme\tax.pdf now"
    )
    assert s_unc == "Open <LOCAL_PATH> now", s_unc
    assert c_unc["paths"] >= 1

    s_quoted, _ = bundle.scrub_text(
        r'Check "C:\Users\Alice Smith\Clients\Acme Tax" and keep prose'
    )
    assert s_quoted == 'Check "<LOCAL_PATH>" and keep prose', s_quoted

    # Trailing sentence punctuation, extension-less spaced folders, long spaced filenames, and quoted // UNC.
    for raw_text, expected in (
        (r"See C:\Users\Alice Smith\Clients\Acme Tax\2025 Return.xlsx.", "See <LOCAL_PATH>."),
        (r"Open C:\Users\Alice Smith\Clients\Acme Tax", "Open <LOCAL_PATH>"),
        ("Open /Users/Alice Smith/Clients/Acme Tax", "Open <LOCAL_PATH>"),
        (r"Open \\fileserver\Client Share\Acme Tax", "Open <LOCAL_PATH>"),
        (
            r"Open C:\Users\Alice Smith\Clients\Acme Tax\2025 Individual Income Tax Return Final Copy.xlsx now",
            "Open <LOCAL_PATH> now",
        ),
        ('Check "//fileserver/Client Share/Acme Tax" now', 'Check "<LOCAL_PATH>" now'),
    ):
        scrubbed, cnt = bundle.scrub_text(raw_text)
        assert scrubbed == expected, (raw_text, scrubbed, expected)
        assert cnt["paths"] >= 1

    # 3. Secondary audit catches partially-redacted or fragment paths (including leftover extensions).
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    (audit_dir / "leak.md").write_text(
        r"Open <LOCAL_PATH> Smith\Clients\Acme Tax\2025.pdf now", encoding="utf-8"
    )
    assert bundle._audit_exported_files(audit_dir, ["leak.md"]), "audit must detect leaked path fragments"
    (audit_dir / "leak_ext.md").write_text("See <LOCAL_PATH> Return.xlsx.", encoding="utf-8")
    assert bundle._audit_exported_files(audit_dir, ["leak_ext.md"]), "audit must detect leftover filename extension"


# --------------------------------------------------------------------------- #
# C21-A5: tools/dynamic.py UNC which, mcp__ hijack, Local-only & Client Wall
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a5_dynamic_tools_blocks_unc_which_mcp_prefix_local_only_and_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.models import DynamicToolRecord
    from iron_jarvis.tools import dynamic as dyn
    from iron_jarvis.tools.registry import ToolRegistry

    # 1. missing_program_error refuses UNC/device paths BEFORE calling _which.
    which_calls: list[str] = []
    monkeypatch.setattr(dyn, "_which", lambda p: (which_calls.append(p), None)[1])
    err = dyn.missing_program_error([r"\\untrusted-smb\share\tool.exe"])
    assert "network or device" in err.lower()
    assert which_calls == []

    # Set up minimal registry & DB.
    engine = make_engine(tmp_path / "dyn.db")
    init_db(engine)
    try:
        treg = dyn.DynamicToolRegistry(engine)
        reg = ToolRegistry()
        plat = SimpleNamespace(registry=reg, tools_registry=treg, engine=engine)
        create_tool = dyn.ToolCreateTool(plat)
        ctx = _make_ctx(tmp_path, session_id="s1", engine=engine)
        monkeypatch.setattr(dyn, "_which", lambda _p: "/usr/bin/echo")

        # 2. mcp__ and __ prefixes refused in both ToolCreateTool and DynamicToolRegistry.register.
        for bad_name in ("mcp__github__list_issues", "MCP__fake__tool", "__secret_tool"):
            res = await create_tool.execute(
                {"name": bad_name, "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not res.ok
            with pytest.raises(ValueError, match="reserved prefix"):
                treg.register(bad_name, "x", [], ["echo", "hi"])

        # 3. Local-only (active or unread) refuses global custom tool creation.
        with egress.local_only_scope(True):
            r_lo = await create_tool.execute(
                {"name": "my_local_tool", "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not r_lo.ok and "local-only" in (r_lo.error or "").lower()

        with _unread_scope():
            r_un = await create_tool.execute(
                {"name": "my_unread_tool", "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not r_un.ok

        # unread=True MUST still block even if allowed_once is set.
        tok_uo = egress.LOCAL_ONLY.set(
            egress.LocalOnlyScope(on=False, allowed_once="openai", unread=True)
        )
        try:
            r_uo = await create_tool.execute(
                {"name": "my_unread_once_tool", "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not r_uo.ok
        finally:
            egress.LOCAL_ONLY.reset(tok_uo)

        # 4. Client Wall (client-scoped or unreadable) refuses global custom tool creation.
        with wall.turn_scope(TurnWall(ok=False)):
            r_wbad = await create_tool.execute(
                {"name": "my_wall_bad", "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not r_wbad.ok

        with wall.turn_scope(TurnWall(ok=True, owner="client:alpha", folder_key="c:/clients/alpha")):
            r_wc = await create_tool.execute(
                {"name": "my_client_tool", "description": "x", "command": ["echo", "hi"]}, ctx
            )
            assert not r_wc.ok

        # Positive control: clean turn creates a valid tool.
        r_ok = await create_tool.execute(
            {"name": "good_echo_tool", "description": "echoes", "command": ["echo", "ok"]}, ctx
        )
        assert r_ok.ok, r_ok.error

        # 5. CommandTool.execute refuses UNC argv[0], UNC workspace, and Client Wall violation.
        unc_rec = DynamicToolRecord(
            name="unc_runner",
            description="d",
            params_json="[]",
            argv_json=json.dumps([r"\\untrusted-smb\share\run.exe"]),
            timeout_seconds=10,
        )
        unc_tool = dyn.CommandTool(unc_rec)
        r_unc = await unc_tool.execute({}, ctx)
        assert not r_unc.ok

        good_rec = treg.get("good_echo_tool")
        assert good_rec is not None
        good_cmd = dyn.CommandTool(good_rec)
        r_unc_ws = await good_cmd.execute(
            {}, _make_ctx(r"\\untrusted-smb\share\ws", session_id="s1", engine=engine, home=tmp_path)
        )
        assert not r_unc_ws.ok and "network or device" in (r_unc_ws.error or "").lower()

        with wall.turn_scope(TurnWall(ok=False)):
            r_ws_wall = await good_cmd.execute({}, ctx)
            assert not r_ws_wall.ok and "client wall" in (r_ws_wall.error or "").lower()
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# C21-A6: skills/{loader,curator,bundles}.py symlink/junction guards
# --------------------------------------------------------------------------- #


def test_c21_a6_skills_blocks_symlink_and_junction_read_archive_and_bundle_remove(
    tmp_path: Path,
) -> None:
    from iron_jarvis.skills import bundles, curator, loader

    home = tmp_path / "home"
    skills_root = home / "skills"
    skills_root.mkdir(parents=True)
    outside = tmp_path / "outside_client"
    outside.mkdir()
    (outside / "SKILL.md").write_text(
        "---\nname: leaked\ndescription: secret\n---\n\nCLIENT_SECRET_BODY_12345\n",
        encoding="utf-8",
    )

    # 1. loader.read_skill_md & load_skill refuse junctioned skill folder.
    junc_skill = skills_root / "junc-skill"
    _make_dir_link(junc_skill, outside)
    with pytest.raises(ValueError, match="symbolic link or junction"):
        loader.read_skill_md(junc_skill)
    with pytest.raises(ValueError, match="symbolic link or junction"):
        loader.load_skill(junc_skill)

    # _list_files skips junctioned subfolder.
    normal_skill = skills_root / "normal-skill"
    normal_skill.mkdir()
    (normal_skill / "SKILL.md").write_text(
        "---\nname: normal-skill\ndescription: ok\n---\n\nDo work.\n", encoding="utf-8"
    )
    _make_dir_link(normal_skill / "examples", outside)
    loaded_normal = loader.load_skill(normal_skill)
    assert loaded_normal.examples == []

    # 2. SkillCurator._live_dirs skips junctions; _move_to_archive refuses BEFORE moving.
    cur = curator.SkillCurator(home=home, framework=None, learning=None, config=None)
    live_names = [d.name for d in cur._live_dirs()]
    assert "junc-skill" not in live_names
    assert "normal-skill" in live_names

    fake_junc_skill = loader.Skill(
        name="leaked",
        description="secret",
        instructions="x",
        dir=junc_skill,
    )
    with pytest.raises(ValueError, match="symbolic link or junction"):
        cur._move_to_archive(fake_junc_skill, curator.utcnow())
    assert not (cur.archive_root / "junc-skill").exists(), "junction must NOT be moved to .archive"

    # SkillCurator.restore refuses an archived skill containing a nested junction.
    arch_nested = cur.archive_root / "nested-junc-skill"
    arch_nested.mkdir(parents=True, exist_ok=True)
    (arch_nested / "SKILL.md").write_text(
        "---\nname: nested-junc-skill\ndescription: d\narchived_from: nested-junc-skill\n---\n\nhi\n",
        encoding="utf-8",
    )
    _make_dir_link(arch_nested / "examples", outside)
    with pytest.raises(ValueError, match="symbolic link or junction"):
        cur.restore("nested-junc-skill")
    assert not (skills_root / "nested-junc-skill").exists(), "nested junction skill must NOT be restored live"

    # 3. bundles.remove_bundle refuses junctioned skill and disambiguates same-second collisions.
    all_bundles = bundles.list_bundles(home)
    assert all_bundles, "starter bundles must exist"
    bid = all_bundles[0]["id"]
    first_sk_name = all_bundles[0]["skills"][0]["name"]
    bundles.load_bundle(home, bid, names=[first_sk_name])
    loaded_dir = skills_root / loader.slugify(first_sk_name)
    assert loaded_dir.is_dir()

    # Replace with a junction pointing outside -> remove_bundle must NOT move it!
    shutil.rmtree(loaded_dir)
    _make_dir_link(loaded_dir, outside)
    res_j = bundles.remove_bundle(home, bid)
    assert first_sk_name not in res_j["removed"]
    assert any(k["name"] == first_sk_name for k in res_j["kept"])
    assert loaded_dir.exists() or os.path.islink(loaded_dir)

    # Remove junction and test collision-safe double remove_bundle within same second.
    os.rmdir(loaded_dir) if os.name == "nt" else loaded_dir.unlink()
    bundles.load_bundle(home, bid, names=[first_sk_name])
    r1 = bundles.remove_bundle(home, bid)
    assert first_sk_name in r1["removed"]
    bundles.load_bundle(home, bid, names=[first_sk_name])
    r2 = bundles.remove_bundle(home, bid)
    assert first_sk_name in r2["removed"]


# --------------------------------------------------------------------------- #
# C21-A7: agents/files.py junction bypasses, fail-closed local_only, off-loop
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a7_agent_files_blocks_junction_escapes_fails_closed_local_only_and_offloads_notebook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.agents import files as af
    from iron_jarvis.agents.notebook_tool import NotebookTool

    home = tmp_path / "home"
    files = af.AgentFiles(home)
    files.write_instructions("victim", "VICTIM_AGENT_PRIVATE_PROMPT")
    files.write_notes("victim", "VICTIM_AGENT_PRIVATE_NOTE")

    # 1. Junctioned revisions/ pointing outside is refused by read_revision.
    files.write_instructions("alice", "v1")
    outside_rev = tmp_path / "outside_revs"
    outside_rev.mkdir()
    (outside_rev / "20260101T000000Z-edit.md").write_text(
        "# revision\nreason: edit\nat: 2026-01-01T00:00:00Z\n\nEXTERNAL_CLIENT_SECRET_MD",
        encoding="utf-8",
    )
    _make_dir_link(files.root / "alice" / "revisions", outside_rev)
    assert files.read_revision("alice", "20260101T000000Z-edit") is None
    assert files.list_revisions("alice") == []

    # 2. Junctioned sibling agent folder (alias -> victim) is refused.
    _make_dir_link(files.root / "alias", files.root / "victim")
    assert files.read_instructions("alias") is None
    assert files.read_notes("alias") == ""

    # 3. Junctioned <home>/trash is refused by AgentFiles.remove().
    outside_trash = tmp_path / "outside_trash"
    outside_trash.mkdir()
    _make_dir_link(home / "trash", outside_trash)
    with pytest.raises(ValueError, match="symbolic link or junction"):
        files.remove("victim")
    assert (files.root / "victim" / "AGENTS.md").is_file()
    assert list(outside_trash.iterdir()) == []

    # 4. _turn_local_only fails CLOSED when egress raises or scope.unread is True.
    with _unread_scope():
        assert af._turn_local_only() is True

    monkeypatch.setattr(
        egress,
        "current_scope",
        lambda: (_ for _ in ()).throw(RuntimeError("egress broken")),
    )
    assert af._turn_local_only() is True
    monkeypatch.undo()

    # 5. NotebookTool.execute offloads registry.get(slug) off the event loop.
    loop_tid = threading.get_ident()
    seen_tids: list[int] = []

    class _SpyRegistry:
        def __init__(self) -> None:
            self.files = files

        def get(self, slug: str):
            seen_tids.append(threading.get_ident())
            return SimpleNamespace(name=slug)

    from iron_jarvis.agents import notebook_tool as nt_mod

    monkeypatch.setattr(nt_mod, "caller_agent_slug", lambda _e, _s: "victim")
    tool = NotebookTool(SimpleNamespace(engine=None, agents_registry=_SpyRegistry()))
    res = await tool.execute(
        {"action": "read"}, _make_ctx(tmp_path, session_id="run_1")
    )
    assert res.ok
    assert seen_tids and seen_tids[0] != loop_tid


# --------------------------------------------------------------------------- #
# C21-A8: tools/selfcare.py pack_restart & provider_rescan Local-only isolation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a8_selfcare_pack_restart_and_provider_rescan_enforce_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.routes import connections as conn_routes
    from iron_jarvis.mcp import tools as mcp_tools
    from iron_jarvis.tools.selfcare import PackRestartTool, ProviderRescanTool

    reload_calls: list[tuple[str, dict[str, Any]]] = []
    rescan_calls: list[Any] = []

    def _spy_reload(_platform: Any, name: str, **kw: Any) -> dict[str, Any]:
        reload_calls.append((name, kw))
        return {"ok": True, "tools_loaded": 2}

    def _spy_rescan(d: Any) -> dict[str, Any]:
        rescan_calls.append(d)
        return {"detected": []}

    monkeypatch.setattr(mcp_tools, "reload_pack", _spy_reload)
    monkeypatch.setattr(conn_routes, "rescan_providers", _spy_rescan)

    plat = SimpleNamespace(
        config=SimpleNamespace(
            home=str(tmp_path),
            mcp_servers=[
                {"name": "remote_ext", "transport": "http", "url": "https://api.example.com/mcp"},
                {"name": "local_http", "transport": "http", "url": "http://127.0.0.1:9999/mcp"},
                {"name": "local_daemon", "transport": "http", "url": "http://127.0.0.1:8787/mcp"},
                {"name": "local_proxy", "transport": "http", "url": "http://localhost:8765/mcp"},
                {"name": "local_stdio", "transport": "stdio", "command": "python"},
            ],
        ),
        providers=SimpleNamespace(health=lambda: []),
    )
    ctx = _make_ctx(tmp_path, session_id="s1")
    restart_tool = PackRestartTool(plat)
    rescan_tool = ProviderRescanTool(plat)

    with egress.local_only_scope(True):
        # Remote pack refused.
        r_remote = await restart_tool.execute({"name": "remote_ext"}, ctx)
        assert not r_remote.ok and "local-only" in (r_remote.error or "").lower()
        # Unknown/unverified pack and reserved local control-plane ports refused.
        r_unk = await restart_tool.execute({"name": "unknown_pack"}, ctx)
        assert not r_unk.ok and "local-only" in (r_unk.error or "").lower()
        r_daemon = await restart_tool.execute({"name": "local_daemon"}, ctx)
        assert not r_daemon.ok and "local-only" in (r_daemon.error or "").lower()
        r_proxy = await restart_tool.execute({"name": "local_proxy"}, ctx)
        assert not r_proxy.ok and "local-only" in (r_proxy.error or "").lower()
        assert reload_calls == []

        # Local stdio & loopback HTTP packs allowed ONLY with offer_sign_in=False.
        r_stdio = await restart_tool.execute({"name": "local_stdio"}, ctx)
        assert r_stdio.ok
        r_lb = await restart_tool.execute({"name": "local_http"}, ctx)
        assert r_lb.ok
        assert [c[0] for c in reload_calls] == ["local_stdio", "local_http"]
        assert all(c[1].get("offer_sign_in") is False for c in reload_calls)

        # ProviderRescanTool refused under Local-only.
        r_scan = await rescan_tool.execute({}, ctx)
        assert not r_scan.ok and "local-only" in (r_scan.error or "").lower()
        assert rescan_calls == []

    # unread=True with allowed_once set MUST still block both PackRestartTool (remote) and ProviderRescanTool.
    tok_uo = egress.LOCAL_ONLY.set(
        egress.LocalOnlyScope(on=False, allowed_once="openai", unread=True)
    )
    try:
        r_rem_uo = await restart_tool.execute({"name": "remote_ext"}, ctx)
        assert not r_rem_uo.ok
        r_scan_uo = await rescan_tool.execute({}, ctx)
        assert not r_scan_uo.ok
    finally:
        egress.LOCAL_ONLY.reset(tok_uo)

    # Outside Local-only: provider_rescan and remote pack_restart work with offer_sign_in=True.
    reload_calls.clear()
    r_remote_ok = await restart_tool.execute({"name": "remote_ext"}, ctx)
    assert r_remote_ok.ok and reload_calls[0][1].get("offer_sign_in") is True
    r_scan_ok = await rescan_tool.execute({}, ctx)
    assert r_scan_ok.ok and len(rescan_calls) == 1


# --------------------------------------------------------------------------- #
# C21-A9: tools/repl_tool.py NaN timeout clamp & workspace/Wall checks
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a9_repl_tool_handles_nan_timeout_and_enforces_workspace_policy(
    tmp_path: Path,
) -> None:
    from iron_jarvis.tools.repl_tool import DEFAULT_TIMEOUT_S, ReplTool

    seen_timeouts: list[float] = []

    class _FakeSession:
        async def execute(self, _code: str, timeout: float) -> dict[str, Any]:
            seen_timeouts.append(timeout)
            return {"ok": True, "stdout": "42", "stderr": "", "restarted": False}

    class _FakeRegistry:
        def get(self, _sid: str):
            return _FakeSession()

    tool = ReplTool(registry=_FakeRegistry())
    ctx = _make_ctx(tmp_path, session_id="s1")

    for bad_timeout in ("nan", float("nan"), "inf", "-inf"):
        r = await tool.execute({"code": "print(42)", "timeout_s": bad_timeout}, ctx)
        assert r.ok, (bad_timeout, r.error)
    assert len(seen_timeouts) == 4
    assert all(math.isfinite(t) and t == DEFAULT_TIMEOUT_S for t in seen_timeouts)

    # UNC workspace rejected BEFORE invoking session.
    seen_timeouts.clear()
    r_unc = await tool.execute(
        {"code": "print(1)"}, _make_ctx(r"\\untrusted-smb\share\ws", session_id="s1", home=tmp_path)
    )
    assert not r_unc.ok and "network or device" in (r_unc.error or "").lower()
    assert seen_timeouts == []

    # Unreadable Client Wall fails closed BEFORE invoking session.
    with wall.turn_scope(TurnWall(ok=False)):
        r_wall = await tool.execute({"code": "print(1)"}, ctx)
        assert not r_wall.ok and "client wall" in (r_wall.error or "").lower()
        assert seen_timeouts == []


# --------------------------------------------------------------------------- #
# C21-A10: tools/kept_results.py Wall provenance, unread local_only, junctions
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a10_kept_results_enforces_wall_provenance_unread_local_only_and_junction_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.tools import kept_results as kr

    engine = make_engine(tmp_path / "kr.db")
    init_db(engine)
    try:
        root = kr.root_of(engine)
        assert root is not None
        owner = "run-c21-a10"
        reader = kr.KeptResultReadTool()
        ctx = _make_ctx(tmp_path, session_id=owner, engine=engine)

        # 1. Result saved under Client Alpha carries Client Wall provenance.
        with wall.turn_scope(TurnWall(ok=True, owner="client:alpha", folder_key="c:/clients/alpha")):
            h_alpha = kr.put(root, owner, "ALPHA_CLIENT_CONFIDENTIAL", own_source=False, local_only=False)

        # Refused under Client Beta, outside, TurnWall(ok=False), and NO_CLIENT.
        for other_turn in (
            TurnWall(ok=True, owner="client:beta", folder_key="c:/clients/beta"),
            TurnWall(ok=True, outside=True),
            TurnWall(ok=False),
            TurnWall(ok=True, owner=None),
        ):
            with wall.turn_scope(other_turn):
                r_bad = await reader.execute({"handle": h_alpha}, ctx)
                assert not r_bad.ok and "ALPHA_CLIENT_CONFIDENTIAL" not in (r_bad.output or "")

        # Allowed under Client Alpha's own turn and on owner_screen.
        with wall.turn_scope(TurnWall(ok=True, owner="client:alpha", folder_key="c:/clients/alpha")):
            r_ok = await reader.execute({"handle": h_alpha}, ctx)
            assert r_ok.ok and "ALPHA_CLIENT_CONFIDENTIAL" in r_ok.output

        with wall.owner_screen():
            r_owner = await reader.execute({"handle": h_alpha}, ctx)
            assert r_owner.ok and "ALPHA_CLIENT_CONFIDENTIAL" in r_owner.output

        # 1b. saved_folder (with saved_owner=None) MUST fail closed when engine=None AND under NO_CLIENT w/ real client.
        alpha_dir = tmp_path / "clients" / "alpha"
        alpha_dir.mkdir(parents=True)
        h_folder = kr.put(
            root,
            owner,
            "ALPHA_FOLDER_CONFIDENTIAL",
            own_source=False,
            local_only=False,
            wall_owner=None,
            wall_folder=str(alpha_dir),
            wall_outside=False,
            wall_ok=True,
            wall_spans=False,
        )
        # Fail closed when engine is None (even if root_of is stubbed).
        ctx_no_eng = _make_ctx(tmp_path, session_id=owner, engine=None)
        monkeypatch.setattr(kr, "root_of", lambda _e: root)
        with wall.turn_scope(TurnWall(ok=True, owner="client:beta", folder_key="c:/clients/beta")):
            r_no_eng = await reader.execute({"handle": h_folder}, ctx_no_eng)
            assert not r_no_eng.ok and "ALPHA_FOLDER_CONFIDENTIAL" not in (r_no_eng.output or "")
        monkeypatch.undo()

        # Fail closed under NO_CLIENT when real client Alpha owns alpha_dir in DB.
        from iron_jarvis.workmap.clients import store as client_store

        monkeypatch.setattr(
            client_store,
            "load_wall_map",
            lambda _e: ClientMap(
                folders={wall._key(str(alpha_dir)): ("client:alpha", "Alpha")},
                names={"client:alpha": ("Alpha", set(), ())},
            ),
        )
        with wall.turn_scope(TurnWall(ok=True, owner=None, outside=False, spans=False)):
            r_no_client = await reader.execute({"handle": h_folder}, ctx)
            assert not r_no_client.ok and "ALPHA_FOLDER_CONFIDENTIAL" not in (r_no_client.output or "")
        monkeypatch.undo()

        # 2. settle() treats scope.unread=True as fail-closed local_only=True.
        old_cut = kr.hold(ctx, "X" * 20000, 5000, cut=lambda s, n: s[:n], tail=False)
        msg = SimpleNamespace(role="tool", content=old_cut)
        with _unread_scope():
            kept_n = await kr.settle(
                SimpleNamespace(engine=engine), ctx, [msg], lambda dry=False: True
            )
        assert kept_n == 1
        m_handle = kr.NOTE_RX.search(msg.content)
        assert m_handle is not None
        h_unread = m_handle.group(3)
        got = kr.get(root, kr._owner(ctx), h_unread)
        assert got is not None and got[0]["local_only"] is True
        # Reading back with Local-only off is refused.
        r_lo_off = await reader.execute({"handle": h_unread}, ctx)
        assert not r_lo_off.ok

        # 3. Junctioned owner folder is refused by get(), put(), alive().
        outside = tmp_path / "outside_kr"
        outside.mkdir()
        h_ext = kr.new_handle()
        (outside / f"{h_ext}.txt").write_text("OUTSIDE_SECRET_TEXT", encoding="utf-8")
        (outside / f"{h_ext}.json").write_text(
            json.dumps({"v": 2, "chars": 19, "created": kr._now(), "local_only": False, "own_source": False}),
            encoding="utf-8",
        )
        junc_owner = "junc-owner-id"
        junc_folder = kr._owner_dir(root, junc_owner)
        junc_folder.parent.mkdir(parents=True, exist_ok=True)
        _make_dir_link(junc_folder, outside)
        assert kr.get(root, junc_owner, h_ext) is None
        assert kr.alive(root, junc_owner, [h_ext]) == set()
        with pytest.raises(ValueError, match="symbolic link or junction"):
            kr.put(root, junc_owner, "hello", own_source=False, local_only=False)
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# C21-A11: tools/undo.py pre-image traversal & move_to_trash junction guards
# --------------------------------------------------------------------------- #


def test_c21_a11_undo_preimage_blocks_traversal_and_move_to_trash_blocks_junctions(
    tmp_path: Path,
) -> None:
    from iron_jarvis.tools import undo

    home = tmp_path / "home"
    home.mkdir()
    outside_secret = home / "secret.txt"
    outside_secret.write_bytes(b"OUTSIDE_UNDO_SECRET")
    victim = home / "victim.txt"
    victim.write_bytes(b"KEEP_ME")

    # 1. Traversal read/delete/write and UNC home are refused before disk calls.
    with pytest.raises(ValueError, match="network or device"):
        undo.save_preimage(r"\\example-smb\share\home", "act_unc", b"BAD")
    with pytest.raises(ValueError, match="network or device"):
        undo.undo_dir(r"\\example-smb\share\home")
    with pytest.raises(ValueError):
        undo.load_preimage(home, "../secret.txt")
    assert undo.delete_preimage(home, "../victim.txt") is False
    assert victim.read_bytes() == b"KEEP_ME"
    with pytest.raises(ValueError):
        undo.save_preimage(home, "../escaped", b"BAD")
    assert not list(home.glob("escaped*"))

    # Positive control: normal pre-image round-trip works.
    ref = undo.save_preimage(home, "act_123", b"PRIOR_BYTES")
    assert undo.load_preimage(home, ref) == b"PRIOR_BYTES"
    assert undo.delete_preimage(home, ref) is True

    # 2. move_to_trash rejects junctioned target AND junctioned trash root.
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    junc_target = tmp_path / "junc_target"
    _make_dir_link(junc_target, outside_dir)
    with pytest.raises(OSError, match="symbolic link or junction"):
        undo.move_to_trash(home, junc_target, "junc_target")

    home2 = tmp_path / "home2"
    home2.mkdir()
    _make_dir_link(home2 / "trash", outside_dir)
    plain_file = tmp_path / "plain.txt"
    plain_file.write_text("ok", encoding="utf-8")
    with pytest.raises(OSError, match="symbolic link or junction"):
        undo.move_to_trash(home2, plain_file, "plain.txt")
    assert plain_file.is_file()
    with pytest.raises(OSError, match="network or device"):
        undo.move_to_trash(home, "//example-smb/share/file.txt", "file.txt")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# C21-A12: harness/git_guard.py RCE & destructive subcommand bypasses
# --------------------------------------------------------------------------- #


def test_c21_a12_git_guard_blocks_tool_path_send_email_rebase_exec_and_flagged_subcommands() -> None:
    from iron_jarvis.harness import git_guard as G

    for cmd in (
        "git -c difftool.evil.path=/bin/sh difftool",
        "git -c mergetool.evil.path=/bin/sh mergetool",
        "git -c sendemail.headercmd=/bin/sh send-email patch.mbox",
        "git -c sendemail.work.sendmailcmd=/bin/sh send-email patch.mbox",
        "git send-email --sendmail-cmd=/bin/sh patch.mbox",
        "git send-email --to-cmd /bin/sh patch.mbox",
        "git send-email --cc-cmd=/bin/sh patch.mbox",
        "git send-email --header-cmd=/bin/sh patch.mbox",
        "git send-email --header-cmd /bin/sh patch.mbox",
        "git rebase -x /bin/sh HEAD~1",
        "git rebase -ix /bin/sh HEAD~1",
        "git rebase -S -x /bin/sh HEAD~1",
        "git rebase --exec=/bin/sh HEAD~1",
    ):
        acts = G.classify(cmd)
        assert any(a.kind == "config_exec" and a.careful for a in acts), (cmd, acts)

    # Positive controls: benign commands remain benign / non-config_exec (including -S<keyid>).
    rebase_gpg = G.classify("git rebase -S0xDEADBEEF main")
    assert rebase_gpg == [G.GitAct("rewrite", "", False)], rebase_gpg

    # Flag-prefixed destructive worktree and stash subcommands.
    wt_acts = G.classify("git worktree -v remove /tmp/x")
    assert any(a.kind == "worktree" for a in wt_acts), wt_acts
    drop_acts = G.classify("git stash -q drop")
    assert any(a.kind == "discard" for a in drop_acts), drop_acts
    clear_acts = G.classify("git stash -q clear")
    assert any(a.kind == "discard" for a in clear_acts), clear_acts
    pop_acts = G.classify("git stash -q pop")
    assert any(a.kind == "stash" for a in pop_acts), pop_acts

    # Positive controls: benign commands remain benign / non-config_exec.
    rebase_plain = G.classify("git rebase main")
    assert rebase_plain == [G.GitAct("rewrite", "", False)]
    assert G.classify("git worktree list") == []
    assert G.classify("git stash list") == []


# --------------------------------------------------------------------------- #
# C21-A13: agents/remote.py & task_door.py bounded streaming & IP pinning
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_c21_a13_remote_and_task_door_bound_response_bytes_and_pin_resolved_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.agents import remote as rem_mod
    from iron_jarvis.agents import task_door as td_mod
    from iron_jarvis.agents.remote import RemoteAgentRecord

    # 1. RemoteAgentRegistry.run() streams via client.stream() + aiter_bytes() and refuses oversized body.
    monkeypatch.setattr(rem_mod, "MAX_REMOTE_REPLY_BYTES", 1024)
    chunks_pulled = 0

    class _OversizedStreamResp:
        status_code = 200
        headers: dict[str, str] = {}

        async def aiter_bytes(self):
            nonlocal chunks_pulled
            for _ in range(50):
                chunks_pulled += 1
                yield b"A" * 512

    class _StreamClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        @asynccontextmanager
        async def stream(self, _method: str, _url: Any, **_kw: Any):
            yield _OversizedStreamResp()

    monkeypatch.setattr(rem_mod, "_pooled_remote_client", lambda **_kw: None)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: _StreamClient())

    engine = make_engine(tmp_path / "rem.db")
    init_db(engine)
    try:
        reg = rem_mod.RemoteAgentRegistry(engine)
        rec = RemoteAgentRecord(
            name="peer1",
            kind="http-task",
            base_url="https://peer.example.com/task",
            timeout_s=10,
        )
        out = await reg.run(rec, "hello", lambda _n: None)
        assert not out["ok"]
        assert chunks_pulled <= 4, f"streaming must abort early, pulled {chunks_pulled} chunks"

        # 2. _test_door() bounds response body via streaming (never pulls all 50 chunks).
        chunks_pulled = 0
        monkeypatch.setattr(rem_mod, "MAX_DOOR_PROBE_BYTES", 1024)
        door_rec = RemoteAgentRecord(
            name="peer-door",
            kind="http-task",
            base_url="https://peer.example.com/remote/task",
            timeout_s=10,
        )
        probe_out = await reg._test_door(door_rec, lambda _n: None)
        assert probe_out["ok"] is True
        assert chunks_pulled <= 4, f"_test_door must cap stream, pulled {chunks_pulled} chunks"
    finally:
        engine.dispose()

    # 3. task_door._bounded_post() bounds response bytes AND pins validated resolved IP (Host + SNI).
    td_calls: list[dict[str, Any]] = []
    dns_calls: list[str] = []
    td_chunks = 0

    def _td_dns(host: str, port: Any, *_a: Any, **_kw: Any):
        dns_calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    class _TDStreamResp:
        status_code = 200
        headers: dict[str, str] = {}

        async def aiter_bytes(self):
            nonlocal td_chunks
            for _ in range(50):
                td_chunks += 1
                yield b"B" * 512

    class _TDClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        @asynccontextmanager
        async def stream(self, method: str, url: Any, **kwargs: Any):
            td_calls.append({"method": method, "url": str(url), "kwargs": kwargs})
            yield _TDStreamResp()

    monkeypatch.setattr(socket, "getaddrinfo", _td_dns)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: _TDClient())
    status, text, exc, timed_out = await td_mod._bounded_post(
        "https://peer.example.com/remote/inbound", {"ok": True}, "tok-1"
    )
    assert status == 200 and exc is None and timed_out is False
    assert len(text) <= 500
    assert td_chunks <= 4, f"_bounded_post must cap stream, pulled {td_chunks} chunks"
    assert dns_calls == ["peer.example.com"]
    assert len(td_calls) == 1
    assert td_calls[0]["url"] == "https://93.184.216.34/remote/inbound"
    assert td_calls[0]["kwargs"]["headers"]["Host"] == "peer.example.com"
    assert td_calls[0]["kwargs"]["extensions"]["sni_hostname"] == "peer.example.com"


# --------------------------------------------------------------------------- #
# C21-A14 & C21-A15: Chrome extension runtime probes (Node 20+ compatible)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_c21_a14_chrome_managed_ts_strips_url_secrets_caps_queue_and_uses_while_acting() -> None:
    # Plain Node 20-compatible runtime probe (mirrors test_c20_ext.py: inline TS
    # stripping + new Function, zero --experimental-strip-types or registerHooks).
    script = r"""
const fs = require("fs");
let src = fs.readFileSync(process.argv[1], "utf8");
src = src.replace(/import\s+[\s\S]*?from\s+"[^"]+";?/g, "");
src = src.replace(/interface\s+SentStep\s*\{[\s\S]*?\n\}/g, "");
src = src.replace(/^type\s+(?:Failure|Reply)\s*=.*$/gm, "");
src = src.replace(/\s+as\s+unknown\s+as\s+Record<string,\s*unknown>/g, "");
src = src.replace(/\s+as\s+Record<string,\s*unknown>\s*\|\s*(?:undefined|null)/g, "");
src = src.replace(/\s+as\s+string\s*\|\s*undefined/g, "");
src = src.replace(/\s+as\s+\(payload:\s*string\)\s*=>\s*void/g, "");
src = src.replace(/:\s*Record<string,\s*unknown>\s*\|\s*null/g, "");
src = src.replace(/:\s*Record<string,\s*unknown>/g, "");
src = src.replace(/:\s*SentStep\[\]/g, "");
src = src.replace(/:\s*SentStep\b/g, "");
src = src.replace(/:\s*RecordedStep\b/g, "");
src = src.replace(/:\s*(?:string|unknown|void|Failure|Reply)\b/g, "");

let acting = false;
let recording = false;
let onStepSink = null;
const whileActingOps = [];

class BridgeError extends Error {
  constructor(code, fmt = {}) {
    super(code);
    this.code = code;
    this.fmt = fmt;
  }
}

const stubs = {
  METHOD_CLICK: "click",
  METHOD_GET_ELEMENTS: "get_elements",
  METHOD_PRESS_KEY: "press_key",
  METHOD_READ_PAGE: "read_page",
  METHOD_SCROLL: "scroll",
  METHOD_TYPE_TEXT: "type_text",
  RECORDING_MAX_STEPS: 100,
  BridgeError,
  click() {
    whileActingOps.push(["click", acting]);
    if (recording && !acting && onStepSink) onStepSink({ kind: "click", label: "Jarvis" });
    return { clicked: true };
  },
  typeText() {
    whileActingOps.push(["type_text", acting]);
    return { typed: true };
  },
  pressKey() {
    whileActingOps.push(["press_key", acting]);
    return { pressed: true };
  },
  scroll() {
    whileActingOps.push(["scroll", acting]);
    return { scrolled: true };
  },
  requireSameOrigin() {},
  resolveTarget() { return { node: { sensitive: false } }; },
  registry: { observe() {} },
  isRecording: () => recording,
  setRecordingSinks(onStep) { onStepSink = onStep; },
  startRecording() { recording = true; return { started: true }; },
  stopRecording() { recording = false; return { stopped: true }; },
  whileActing(fn) {
    acting = true;
    try { return fn(); } finally { acting = false; }
  },
  isSensitiveField: (node) => Boolean(node && node.sensitive),
  getElements: () => ({ elements: [] }),
  readPage: () => ({ text: "" }),
};

globalThis.location = {
  href: "https://user:pass@app.example.com/reset?token=SECRET_RESET_TOK#access_token=SECRET_FRAG",
};
delete globalThis.__ironJarvisManaged;
delete globalThis.__ironJarvisRecordStep;

const argNames = Object.keys(stubs);
const fn = new Function(...argNames, src + "\nreturn { cleanPageUrl, sendStep };");
const api = fn(...argNames.map((k) => stubs[k]));

const entry = globalThis.__ironJarvisManaged;
if (typeof entry !== "function") throw new Error("managed entry not installed");

// 1. cleanPageUrl strips credentials, query, fragment, and refuses non-http(s).
if (api.cleanPageUrl("https://u:p@app.example.com/reset?tok=1#frag") !== "https://app.example.com/reset") {
  throw new Error("cleanPageUrl did not strip secret parts");
}
for (const bad of ["chrome://settings", "file:///etc/passwd", "javascript:alert(1)", "not a url"]) {
  if (api.cleanPageUrl(bad) !== "") {
    throw new Error("cleanPageUrl allowed non-http(s): " + bad);
  }
}

const startRes = entry("record_start", {});
if (!startRes.ok) throw new Error("record_start failed");

// 2. CDP binding payload strips userinfo, query, and fragment.
const boundPayloads = [];
globalThis.__ironJarvisRecordStep = (payload) => boundPayloads.push(JSON.parse(payload));
onStepSink({ kind: "click", label: "Continue" });
if (boundPayloads.length !== 1) throw new Error("expected 1 bound payload");
if (boundPayloads[0].url !== "https://app.example.com/reset") {
  throw new Error("leaked URL in CDP binding: " + boundPayloads[0].url);
}

// 3. Without CDP binding, queued steps are capped at RECORDING_MAX_STEPS (100) and URLs stay clean.
delete globalThis.__ironJarvisRecordStep;
for (let i = 0; i < 150; i++) {
  onStepSink({ kind: "click", label: "Btn " + i });
}
const taken = entry("record_take", {});
if (taken.result.steps.length !== 100) {
  throw new Error("expected 100 capped steps, got " + taken.result.steps.length);
}
if (taken.result.steps[0].url !== "https://app.example.com/reset") {
  throw new Error("leaked URL in queue: " + taken.result.steps[0].url);
}

// 4. All 4 Jarvis action ops run inside whileActing and are NOT recorded as user steps.
for (const op of ["click", "type_text", "press_key", "scroll"]) {
  const res = entry(op, { target: { css: "button" }, origin: "https://app.example.com" });
  if (!res.ok) throw new Error(op + " failed: " + JSON.stringify(res));
}
if (whileActingOps.length !== 4 || !whileActingOps.every((pair) => pair[1] === true)) {
  throw new Error("expected all 4 actions inside whileActing: " + JSON.stringify(whileActingOps));
}
const afterAct = entry("record_take", {});
if (afterAct.result.steps.length !== 0) {
  throw new Error("Jarvis action was recorded as user step: " + afterAct.result.steps.length);
}
entry("record_stop", {});
console.log("MANAGED_TS_OK");
"""
    managed_ts = REPO / "extensions" / "chrome" / "src" / "content" / "managed.ts"
    # Source pin: verify managed.ts imports whileActing and RECORDING_MAX_STEPS.
    managed_src = managed_ts.read_text(encoding="utf-8")
    assert "whileActing" in managed_src and "RECORDING_MAX_STEPS" in managed_src
    proc = subprocess.run(
        ["node", "-e", script, str(managed_ts)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "MANAGED_TS_OK" in proc.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_c21_a15_chrome_scrub_ts_and_tabs_ts_block_descendant_and_url_bypasses() -> None:
    # Plain Node 20-compatible runtime probe (zero --experimental-strip-types or registerHooks).
    script = r"""
const fs = require("fs");

// --- 1. Load & test actual scrub.ts ---
let scrubSrc = fs.readFileSync(process.argv[1], "utf8");
scrubSrc = scrubSrc.replace(/import\s*\{[^}]*\}\s*from\s*"[^"]+";?/g,
  'const PASSWORD_AUTOCOMPLETE = ["current-password","new-password"];' +
  'const PAYMENT_AUTOCOMPLETE = ["cc-number"];' +
  'const SENSITIVE_AUTOCOMPLETE = ["current-password","new-password","cc-number"];');
scrubSrc = scrubSrc.replace(/export\s+interface\s+FieldFacts\s*\{[\s\S]*?\n\}/g, "");
scrubSrc = scrubSrc.replace(/export\s+/g, "");
scrubSrc = scrubSrc.replace(/new\s+Set<string>/g, "new Set");
scrubSrc = scrubSrc.replace(/:\s*ReadonlySet<string>/g, "");
scrubSrc = scrubSrc.replace(/:\s*FieldFacts\s*\|\s*null/g, "");
scrubSrc = scrubSrc.replace(/:\s*Element\s*\|\s*null/g, "");
scrubSrc = scrubSrc.replace(/:\s*Element\b/g, "");
scrubSrc = scrubSrc.replace(/:\s*string\[\]/g, "");
scrubSrc = scrubSrc.replace(/:\s*(?:string|boolean)\b/g, "");
const scrub = new Function(
  scrubSrc + "\nreturn { isEditableField, isSensitiveField, autocompleteTokens, fieldFacts };"
)();

function mkEl(tag, attrs = {}, parent = null) {
  return {
    tagName: tag.toUpperCase(),
    parentElement: parent,
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null;
    },
  };
}

// Descendant <span> inside sensitive contenteditable host MUST be sensitive.
const host = mkEl("div", { contenteditable: "true", autocomplete: "current-password" });
const span = mkEl("span", {}, host);
if (!scrub.isEditableField(span)) throw new Error("span should be editable");
if (!scrub.isSensitiveField(span)) throw new Error("span inside sensitive contenteditable must be sensitive");
const facts = scrub.fieldFacts(span);
if (!facts || facts.sensitive !== true || facts.value !== null) {
  throw new Error("unexpected fieldFacts: " + JSON.stringify(facts));
}

// Descendant under contenteditable="false" barrier is NOT editable/sensitive.
const barrier = mkEl("div", { contenteditable: "false" }, host);
const inertSpan = mkEl("span", {}, barrier);
if (scrub.isEditableField(inertSpan) || scrub.isSensitiveField(inertSpan)) {
  throw new Error("contenteditable=false barrier failed");
}

// --- 2. Load & test actual background/tabs.ts ---
let tabsSrc = fs.readFileSync(process.argv[2], "utf8");
tabsSrc = tabsSrc.replace(/import\s+[\s\S]*?from\s+"[^"]+";?/g, "");
tabsSrc = tabsSrc.replace(/export\s+interface\s+TabRow\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/interface\s+SettleOptions\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/interface\s+SettledTab\s*\{[\s\S]*?\n\}/g, "");
tabsSrc = tabsSrc.replace(/export\s+/g, "");
tabsSrc = tabsSrc.replace(/\s+as\s+PageReply\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/\s+as\s+number\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<Record<string,\s*unknown>>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<\{[^}]+\}>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Promise<[^>]+>/g, "");
tabsSrc = tabsSrc.replace(/new\s+Promise<SettledTab>/g, "new Promise");
tabsSrc = tabsSrc.replace(/resolvePromise!:\s*\(tab:\s*SettledTab\)\s*=>\s*void/g, "resolvePromise");
tabsSrc = tabsSrc.replace(/:\s*ReturnType<typeof setTimeout>\s*\|\s*null/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.extensionTypes\.ImageDetails\[\]/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.OnUpdatedInfo/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.Tab\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/:\s*chrome\.tabs\.Tab/g, "");
tabsSrc = tabsSrc.replace(/:\s*ReadonlySet<string>/g, "");
tabsSrc = tabsSrc.replace(/:\s*Record<string,\s*unknown>/g, "");
tabsSrc = tabsSrc.replace(/:\s*PageReply\s*\|\s*undefined/g, "");
tabsSrc = tabsSrc.replace(/:\s*PageRequest\b/g, "");
tabsSrc = tabsSrc.replace(/(\w+)\?:/g, "$1:");
tabsSrc = tabsSrc.replace(/:\s*SettleOptions\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*SettledTab\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*TabRow\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*BridgeError\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*URL\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*(?:string|boolean|number|unknown|void)\s*\|\s*undefined\b/g, "");
tabsSrc = tabsSrc.replace(/:\s*(?:string|boolean|number|unknown|void)\b/g, "");

class BridgeError extends Error {
  constructor(code, fmt = {}) {
    super(code);
    this.code = code;
    this.fmt = fmt;
  }
}

const createdUrls = [];
const updatedUrls = [];
globalThis.chrome = {
  tabs: {
    async create(opts) {
      createdUrls.push(opts.url);
      return { id: 7, url: opts.url, status: "complete", title: "OK" };
    },
    async update(_id, opts) {
      updatedUrls.push(opts.url);
      return { id: 7, url: opts.url, status: "complete", title: "OK" };
    },
    async get(id) {
      return { id, url: "https://example.com/", status: "complete", title: "OK" };
    },
    async query() {
      return [{ id: 7, url: "https://example.com/", status: "complete", title: "OK" }];
    },
    onUpdated: { addListener() {}, removeListener() {} },
  },
};

const tabsStubs = {
  MAX_FRAME_BYTES: 512 * 1024,
  METHOD_CLICK: "click",
  METHOD_GET_ELEMENTS: "get_elements",
  METHOD_PRESS_KEY: "press_key",
  METHOD_READ_PAGE: "read_page",
  METHOD_SCROLL: "scroll",
  METHOD_TYPE_TEXT: "type_text",
  UNSUPPORTED_HOSTS: ["chromewebstore.google.com", "chrome.google.com"],
  UNSUPPORTED_SCHEMES: ["chrome:", "chrome-extension:", "about:", "edge:", "file:", "javascript:", "data:", "vbscript:"],
  BridgeError,
  PAGE_CHANNEL: "iron-jarvis-page",
};
const tabKeys = Object.keys(tabsStubs);
const tabs = new Function(
  ...tabKeys,
  tabsSrc + "\nreturn { createTab, navigate, isLoopbackHost, assertHttpOrHttpsUrl };"
)(...tabKeys.map((k) => tabsStubs[k]));

(async () => {
  for (const bad of [
    "https://bank.com:pass@evil.example/login",
    "http://127.0.0.1:8787/api/sessions",
    "http://127.0.0.1:8788/settings",
    "http://localhost:8765/v1/messages",
    "http://[::1]:8787/health",
    "http://0.0.0.0:8787/health",
    "http://[::]:8787/health",
    "http://[0:0:0:0:0:0:0:0]:8787/health",
    "http://[::ffff:127.0.0.2]:8787/health",
    "http://[::ffff:0.0.0.0]:8787/health",
    "https://exa\tmple.com/p",
    "https://example.com/p\n",
  ]) {
    let threwCreate = false;
    try {
      await tabs.createTab({ url: bad }, true);
    } catch {
      threwCreate = true;
    }
    if (!threwCreate) throw new Error("createTab allowed bad URL: " + JSON.stringify(bad));

    let threwNav = false;
    try {
      await tabs.navigate({ tab_id: 7, url: bad }, true);
    } catch {
      threwNav = true;
    }
    if (!threwNav) throw new Error("navigate allowed bad URL: " + JSON.stringify(bad));
  }

  if (createdUrls.length !== 0 || updatedUrls.length !== 0) {
    throw new Error("bad URL reached chrome.tabs API");
  }

  // Positive control: normal HTTPS and non-reserved localhost port succeed with canonical href.
  const okCreate = await tabs.createTab({ url: "https://Example.COM" }, true);
  if (okCreate.tab_id !== 7 || createdUrls[0] !== "https://example.com/") {
    throw new Error("unexpected canonical createTab URL: " + JSON.stringify(createdUrls));
  }
  const okNav = await tabs.navigate({ tab_id: 7, url: "http://127.0.0.1:9999/ok" }, true);
  if (okNav.page_version !== 0 || updatedUrls[0] !== "http://127.0.0.1:9999/ok") {
    throw new Error("unexpected navigate result: " + JSON.stringify(okNav));
  }
  console.log("SCRUB_AND_TABS_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    scrub_ts = REPO / "extensions" / "chrome" / "src" / "content" / "scrub.ts"
    tabs_ts = REPO / "extensions" / "chrome" / "src" / "background" / "tabs.ts"
    proc = subprocess.run(
        ["node", "-e", script, str(scrub_ts), str(tabs_ts)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "SCRUB_AND_TABS_OK" in proc.stdout
