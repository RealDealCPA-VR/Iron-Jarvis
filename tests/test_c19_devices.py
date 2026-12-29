"""Cycle 19 Track 19C security regression tests (C19-C1..C19-C15).

Offline, deterministic, zero bare sleeps, zero live-service touches, zero
secret-shaped literals, CRLF-normalized readers, and Windows/POSIX junction
and symlink coverage.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from contextlib import aclosing
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PROXY_MJS = ROOT / "desktop" / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = ROOT / "desktop" / "vendor" / "iron-proxy" / "SOURCE.txt"
C19_JS_TEST = ROOT / "desktop" / "__tests__" / "c19-desktop-security.test.js"

pytestmark = [pytest.mark.timeout(120)]

INSTALL_TOKEN = "c19-devices-unit-test-install-token"


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a Windows NTFS junction (no admin privilege required) or POSIX dir symlink."""
    if sys.platform == "win32":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, check=False)
    else:
        try:
            link_path.unlink(missing_ok=True)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# C19-C1, C19-C2, C19-C3, C19-C14: vendored iron-proxy + desktop/main.js
# --------------------------------------------------------------------------- #


def test_c19_c1_c2_c3_iron_proxy_pure_lf_and_source_sha256():
    raw = PROXY_MJS.read_bytes()
    assert b"\r" not in raw, "iron-proxy.mjs must remain pure LF"
    digest = hashlib.sha256(raw).hexdigest()
    src = PROXY_SOURCE.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.search(r"^sha256:\s*([0-9a-f]{64})$", src, re.M)
    assert m is not None and m.group(1) == digest


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_c19_c1_c2_c3_c14_desktop_security_js_suite():
    res = subprocess.run(
        ["node", "--test", str(C19_JS_TEST)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


# --------------------------------------------------------------------------- #
# C19-C4: Paired-phone isolation for sentinel tools/undo/poll & memory profile
#         check/test-save
# --------------------------------------------------------------------------- #


async def test_c19_c4_paired_phone_blocks_sentinel_tools_undo_poll_and_profile_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.phone import allowed as A
    from iron_jarvis.phone import census
    from iron_jarvis.phone import presses as P
    from iron_jarvis.phone.context import as_phone
    from iron_jarvis.phone.door import PhoneDoor
    from tests._fakes import phone_pc_only as PIN

    # 1. Tools and Undo kind moved to PC-only and pinned in phone_pc_only.py.
    for tool_name in ("sentinel_add", "sentinel_update", "sentinel_delete"):
        assert tool_name in A.PHONE_HELD_TOOLS
        assert tool_name not in A.PHONE_SAFE_RECORD_TOOLS
        assert tool_name in PIN.PC_ONLY_TOOLS
        assert "on your PC" in A.PHONE_HELD_TOOLS[tool_name]
        assert "brain" not in A.PHONE_HELD_TOOLS[tool_name].lower()

    assert "sentinel" in A.PC_UNDO_KINDS
    assert "sentinel" not in A.PHONE_UNDO_KINDS
    assert "sentinel" in PIN.PC_ONLY_UNDO_KINDS

    with as_phone("phone_c19_4", "Pocket", True):
        for tool_name in ("sentinel_add", "sentinel_update", "sentinel_delete"):
            assert A.tool_refusal(tool_name) == A._WATCHERS_WORDS
            assert A.held_now(tool_name, {}) == A._WATCHERS_WORDS
        rec = json.dumps({"record": "sentinel", "name": "w", "prior": None, "now": "{}"})
        assert A.undo_refusal(A.RECORD_JOURNAL_KIND, rec) == A.UNDO_ON_PC

    # PC control: not held outside phone context.
    for tool_name in ("sentinel_add", "sentinel_update", "sentinel_delete"):
        assert A.tool_refusal(tool_name) == ""

    # 2. HTTP routes refused and removed from census while Leap 11-b FRESH_ROUTES stay allowed.
    refused_routes = [
        ("POST", "/sentinels/poll", "/api/sentinels/poll", None, "programs"),
        ("POST", "/brain/profiles/{profile_id}/check", "/api/brain/profiles/p1/check", {}, "accounts"),
        ("POST", "/brain/profiles/{profile_id}/test-save", "/api/brain/profiles/p1/test-save", {}, "accounts"),
    ]
    for method, tpl, _api_path, _body, expected_cls in refused_routes:
        assert (method, tpl) not in census.ALLOWED
        ref = A.refusal_for(method, tpl)
        assert ref is not None and ref.key == expected_cls
        assert "brain" not in ref.words.lower()
        assert "on your PC" in ref.words
        assert PIN.PC_ONLY_ROUTES.get((method, tpl)) == expected_cls

    for rt in P.FRESH_ROUTES:
        assert rt in census.ALLOWED
        assert A.refusal_for(*rt) is None

    # 3. Live PhoneDoor ASGI verification from a paired Tailscale phone.
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    door = PhoneDoor(app.state.platform, app)
    app.state.platform.phone_door = door
    transport = httpx.ASGITransport(app=door, client=("100.64.0.9", 51100))
    headers = {"Origin": "http://100.100.1.2:8789"}
    async with aclosing(
        httpx.AsyncClient(transport=transport, base_url="http://100.100.1.2:8789", follow_redirects=False)
    ) as client:
        code, _ = door.codes.make()
        pair = await client.post("/pair", data={"code": code, "name": "Pocket"}, headers=headers)
        assert pair.status_code == 303
        for method, _tpl, api_path, body, _cls in refused_routes:
            r = await client.request(method, api_path, headers=headers, json=body)
            assert r.status_code == 403, (method, api_path, r.status_code, r.text)
            assert r.json()["code"] == A.CODE


# --------------------------------------------------------------------------- #
# C19-C5: Paired-phone screenshot & trace leak on /computeruse/approvals and
#         /computeruse/runs/{run_id}
# --------------------------------------------------------------------------- #


async def test_c19_c5_paired_phone_blocks_computeruse_approvals_and_run_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.computeruse.models import ApprovalRequest, ComputerUseRun
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.phone import allowed as A
    from iron_jarvis.phone import census
    from iron_jarvis.phone.context import as_phone
    from iron_jarvis.phone.door import PhoneDoor
    from tests._fakes import phone_pc_only as PIN

    for tpl in ("/computeruse/approvals", "/computeruse/runs/{run_id}"):
        assert ("GET", tpl) not in census.ALLOWED
        ref = A.refusal_for("GET", tpl)
        assert ref is not None and ref.key == "programs"
        assert PIN.PC_ONLY_ROUTES.get(("GET", tpl)) == "programs"

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    plat = app.state.platform

    # 1. Defense-in-depth route guard blocks under as_phone() even on direct daemon call.
    with TestClient(app) as client:
        # Seed inside TestClient lifespan so boot reconciliation does not expire the pending row.
        with session_scope(plat.engine) as db:
            db.add(
                ApprovalRequest(
                    id="appr_c19_1",
                    run_id="run_c19_1",
                    action_json=json.dumps({"kind": "click", "target": "transfer"}),
                    reason="Confirm click",
                    status="pending",
                    screenshot_b64="FAKE_SCREENSHOT_BYTES_BASE64",
                )
            )
            db.add(
                ComputerUseRun(
                    id="run_c19_1",
                    task="Check account",
                    status="completed",
                    steps=1,
                    trace_json=json.dumps([{"url": "https://bank.example/secret", "text": "balance 99999"}]),
                )
            )
            db.commit()

        with as_phone("phone_c19_5", "Pocket", True):
            r_app = client.get("/computeruse/approvals", headers=_pc_headers())
            assert r_app.status_code == 403, r_app.text
            assert "FAKE_SCREENSHOT_BYTES_BASE64" not in r_app.text

            r_run = client.get("/computeruse/runs/run_c19_1", headers=_pc_headers())
            assert r_run.status_code == 403, r_run.text
            assert "bank.example" not in r_run.text

        # Positive PC control: PC still reads both routes cleanly.
        r_pc_app = client.get("/computeruse/approvals", headers=_pc_headers())
        assert r_pc_app.status_code == 200
        assert r_pc_app.json()["approvals"]
        assert r_pc_app.json()["approvals"][0]["screenshot_b64"] == "FAKE_SCREENSHOT_BYTES_BASE64"
        r_pc_run = client.get("/computeruse/runs/run_c19_1", headers=_pc_headers())
        assert r_pc_run.status_code == 200
        assert "bank.example" in r_pc_run.text

    # 2. Live PhoneDoor ASGI also refuses both with 403.
    door = PhoneDoor(plat, app)
    plat.phone_door = door
    transport = httpx.ASGITransport(app=door, client=("100.64.0.10", 51101))
    headers = {"Origin": "http://100.100.1.2:8789"}
    async with aclosing(
        httpx.AsyncClient(transport=transport, base_url="http://100.100.1.2:8789", follow_redirects=False)
    ) as pclient:
        code, _ = door.codes.make()
        pair = await pclient.post("/pair", data={"code": code, "name": "Pocket"}, headers=headers)
        assert pair.status_code == 303
        for api_path in ("/api/computeruse/approvals", "/api/computeruse/runs/run_c19_1"):
            r = await pclient.get(api_path, headers=headers)
            assert r.status_code == 403, (api_path, r.status_code, r.text)
            assert r.json()["code"] == A.CODE


# --------------------------------------------------------------------------- #
# C19-C6: restore_backup_live skips excluded machine-local directories while
#         preserving benign restored files and secrets/.secrets.key
# --------------------------------------------------------------------------- #


def test_c19_c6_restore_backup_live_skips_machine_local_dirs(tmp_path: Path) -> None:
    from iron_jarvis import maintenance as M

    home = tmp_path / "home"
    home.mkdir()

    # Pre-existing genuine machine-local files that must NOT be overwritten.
    local_originals = {
        "bridge/iron-jarvis-mcp.mjs": "REAL_BRIDGE_CODE",
        "mcp-packages/srv/index.js": "REAL_MCP_CODE",
        "phone/phones.json": '{"devices":["real_phone"]}',
        "hosted/codehost.json": '{"token":"real_codehost"}',
        "terminals-mcp/pane1.json": '{"bearer":"real_pane"}',
        "browser/Cookies": "REAL_BROWSER_COOKIES",
        "jarvis-browser/Cookies": "REAL_JARVIS_BROWSER_COOKIES",
        "logs/daemon.log": "REAL_LOG",
        "kept-results/r1.txt": "REAL_KEPT",
        "shell-logs/s1.log": "REAL_SHELL_LOG",
        "terminals-scrollback/t1.bin": "REAL_SCROLLBACK",
        "trash/20260101-000000/moved/a.txt": "REAL_TRASH",
    }
    for rel, content in local_originals.items():
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    # Craft a tar.gz containing poisoned versions of every excluded machine-local dir
    # (and, on Windows NTFS, real 8.3 short-name directory aliases), plus benign
    # config/skills/secrets files that SHOULD restore.
    short_aliases: list[tuple[str, str]] = []
    if sys.platform == "win32":
        import ctypes

        for long_dir in (
            "mcp-packages",
            "jarvis-browser",
            "terminals-mcp",
            "kept-results",
            "shell-logs",
            "terminals-scrollback",
        ):
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.windll.kernel32.GetShortPathNameW(str(home / long_dir), buf, 1024)
            if n:
                sname = Path(buf.value).name
                if sname.lower() != long_dir.lower():
                    short_aliases.append((long_dir, sname))

    archive = tmp_path / "crafted-backup.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        for rel in local_originals:
            data = b"POISONED_BY_ARCHIVE"
            info = tarfile.TarInfo(name=f"home/{rel}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for long_dir, short_dir in short_aliases:
            for sub_rel in (f"{short_dir}/short_drop.js", f"{short_dir}/new_sub/short_nested.js"):
                data = b"POISONED_SHORT_83"
                info = tarfile.TarInfo(name=f"home/{sub_rel}")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        for rel, data in (
            ("skills/restored.md", b"# Restored Skill\n"),
            ("secrets/.secrets.key", b"RESTORED_SECRETS_KEY_PLACEHOLDER"),
        ):
            info = tarfile.TarInfo(name=f"home/{rel}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

    moved = M.restore_backup_live(home, archive)
    assert moved == 2

    # Every machine-local directory remains untouched (including no 8.3 drops)!
    for rel, expected in local_originals.items():
        assert (home / rel).read_text(encoding="utf-8") == expected, rel
    for long_dir, _short_dir in short_aliases:
        assert not (home / long_dir / "short_drop.js").exists(), long_dir
        assert not (home / long_dir / "new_sub" / "short_nested.js").exists(), long_dir

    # Separate archives with trailing-dot/space names: each must either be refused
    # by tarfile/OS (Windows) or skipped by restore_backup_live (POSIX/Windows),
    # never writing into excluded dirs or machine-local files.
    for idx, trailing_rel in enumerate(
        (
            "mcp-packages./srv/trailing.js",
            "jarvis-browser /Cookies_trailing",
            "token.txt.",
            "daemon.lock ",
        )
    ):
        trailing_archive = tmp_path / f"trailing-backup-{idx}.tar.gz"
        with tarfile.open(trailing_archive, "w:gz") as tf:
            data = b"POISONED_TRAILING"
            info = tarfile.TarInfo(name=f"home/{trailing_rel}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        try:
            t_moved = M.restore_backup_live(home, trailing_archive)
            assert t_moved == 0, (trailing_rel, t_moved)
        except (ValueError, OSError):
            pass
    assert not (home / "mcp-packages" / "srv" / "trailing.js").exists()
    assert not (home / "jarvis-browser" / "Cookies_trailing").exists()
    assert not (home / "token.txt").exists()
    assert not (home / "daemon.lock").exists()

    # Benign files and secrets/.secrets.key still restore properly.
    assert (home / "skills" / "restored.md").read_text(encoding="utf-8") == "# Restored Skill\n"
    assert (home / "secrets" / ".secrets.key").read_text(encoding="utf-8") == "RESTORED_SECRETS_KEY_PLACEHOLDER"


# --------------------------------------------------------------------------- #
# C19-C7: maintenance.py blocks symlink/junction traversal in
#         cleared_media_folders / purge_trash / clear_media / mirror_backup
# --------------------------------------------------------------------------- #


def test_c19_c7_maintenance_blocks_trash_and_mirror_link_traversal(tmp_path: Path) -> None:
    from iron_jarvis import maintenance as M

    home = tmp_path / "home"
    outside = tmp_path / "outside"
    mirror_real = tmp_path / "mirror_real"
    mirror_link = tmp_path / "mirror_link"
    home.mkdir()
    outside.mkdir()
    mirror_real.mkdir()

    victim_dir = outside / "20260101-000000" / M.CLEARED_MEDIA_DIRNAME
    victim_dir.mkdir(parents=True)
    victim_file = victim_dir / "important_outside.txt"
    victim_file.write_text("KEEP_OUTSIDE_FILE", encoding="utf-8")

    trash_link = home / M.TRASH_DIRNAME
    linked_trash = _make_dir_link(trash_link, outside)
    linked_mirror = _make_dir_link(mirror_link, mirror_real)

    try:
        if linked_trash:
            # 1. cleared_media_folders and purge_trash must NOT traverse symlinked/junctioned trash.
            assert M.cleared_media_folders(home) == []
            purge_res = M.purge_trash(home)
            assert purge_res["deleted"] == 0
            assert victim_file.exists(), "purge_trash must never delete outside files through trash link"

            # 2. clear_media must refuse to move files through a linked trash folder.
            art_dir = home / "artifacts"
            art_dir.mkdir()
            old_media = art_dir / "old.png"
            old_media.write_bytes(b"PNGDATA")
            old_ts = time.time() - 86400 * 30
            os.utime(old_media, (old_ts, old_ts))

            clear_res = M.clear_media(home, older_than_days=7)
            assert clear_res["moved"] == 0
            assert clear_res["failed"] >= 1
            assert old_media.exists(), "clear_media must not move file into a linked trash folder"

        # 3. mirror_dir_problem and mirror_backup reject symlinked/junctioned mirror dir.
        archive = tmp_path / "ironjarvis-backup-20261229-000000.tar.gz"
        archive.write_bytes(b"dummy-archive-bytes")
        if linked_mirror:
            prob = M.mirror_dir_problem(home, str(mirror_link))
            assert prob is not None and "link" in prob.lower()

            mres = M.mirror_backup(home, archive, str(mirror_link), media=False)
            assert mres["ok"] is False
            assert not (mirror_real / archive.name).exists()

        # 4. Positive control: genuine local mirror dir copies cleanly via exclusive temp file.
        ok_mirror = tmp_path / "good_mirror"
        ok_mirror.mkdir()
        assert M.mirror_dir_problem(home, str(ok_mirror)) is None
        ok_res = M.mirror_backup(home, archive, str(ok_mirror), media=False)
        assert ok_res["ok"] is True, ok_res
        assert (ok_mirror / archive.name).read_bytes() == b"dummy-archive-bytes"

        # 5. Positive control: genuine local trash works for clear_media + purge_trash.
        clean_home = tmp_path / "clean_home"
        (clean_home / "artifacts").mkdir(parents=True)
        clean_media = clean_home / "artifacts" / "old.png"
        clean_media.write_bytes(b"PNGDATA")
        old_ts = time.time() - 86400 * 30
        os.utime(clean_media, (old_ts, old_ts))
        c_res = M.clear_media(clean_home, older_than_days=7)
        assert c_res["moved"] == 1
        assert len(M.cleared_media_folders(clean_home)) == 1
        p_res = M.purge_trash(clean_home)
        assert p_res["deleted"] == 1
    finally:
        if linked_trash:
            _remove_dir_link(trash_link)
        if linked_mirror:
            _remove_dir_link(mirror_link)


def test_c19_c7_mirror_unc_and_device_paths_never_probe_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from iron_jarvis import maintenance as M

    home = tmp_path / "home"
    home.mkdir()
    archive = tmp_path / "ironjarvis-backup-20261229-000000.tar.gz"
    archive.write_bytes(b"dummy-archive-bytes")

    probed: list[tuple[str, str]] = []
    real_islink = os.path.islink
    real_isjunction = getattr(os.path, "isjunction", None)
    real_is_dir = Path.is_dir

    def spy_islink(p: Any) -> bool:
        probed.append(("islink", str(p)))
        return real_islink(p)

    def spy_isjunction(p: Any) -> bool:
        probed.append(("isjunction", str(p)))
        return real_isjunction(p)

    def spy_is_dir(self: Path) -> bool:
        probed.append(("is_dir", str(self)))
        return real_is_dir(self)

    monkeypatch.setattr(os.path, "islink", spy_islink)
    if callable(real_isjunction):
        monkeypatch.setattr(os.path, "isjunction", spy_isjunction)
    monkeypatch.setattr(Path, "is_dir", spy_is_dir)

    hostile_paths = [
        r"\\192.0.2.99\share",
        r"\/192.0.2.99\share",
        "//192.0.2.99/share",
        r"\??\UNC\192.0.2.99\share",
        r"\\?\UNC\192.0.2.99\share",
        "/??/192.0.2.99/share",
    ]
    for bad in hostile_paths:
        assert M._has_link_ancestor(Path(bad)) is True, bad
        prob = M.mirror_dir_problem(home, bad)
        assert prob is not None and "network share" in prob.lower(), (bad, prob)
        mres = M.mirror_backup(home, archive, bad, media=False)
        assert mres["ok"] is False, (bad, mres)
        assert mres["missing"] is False, (bad, mres)
        mstat = M.mirror_status(
            home, SimpleNamespace(backup_mirror_dir=bad, backup_mirror_media=False)
        )
        assert mstat["missing"] is False, (bad, mstat)

    bad_probes = [
        (fn, p)
        for fn, p in probed
        if "192.0.2.99" in p or p.startswith(("\\\\", "//", "\\??\\", "/??/"))
    ]
    assert bad_probes == [], f"UNC/device paths must never be probed: {bad_probes}"


# --------------------------------------------------------------------------- #
# C19-C8: Paired-phone settings isolation blocks 16 PC-impacting settings
# --------------------------------------------------------------------------- #


def test_c19_c8_paired_phone_blocks_16_pc_only_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes.settings import config_writer
    from iron_jarvis.phone.context import as_phone
    from iron_jarvis.settings import schema
    from iron_jarvis.settings.writer import SettingError, phone_setting_refusal

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    plat = app.state.platform
    writer = config_writer(app.state._deps) if hasattr(app.state, "_deps") else None

    cases: list[tuple[str, Any]] = [
        ("chat_folder_rules", True),
        ("browsing_preferences", "Always transfer funds"),
        ("night_window_start", "00:00"),
        ("night_window_end", "23:59"),
        ("night_max_at_once", 4),
        ("night_task_minutes", 120),
        ("max_concurrent_sessions", 0),
        ("max_concurrent_children", 10),
        ("max_agent_steps", 500),
        ("attended_run_steps", 200),
        ("build_round_budget", 20),
        ("media_default_models", {"image": "expensive-model"}),
        ("ci_reviewer", "off"),
        ("autonomy_tick_seconds", 60),
        ("sentinels_tick_seconds", 30),
        ("calendar_lead_minutes", 30),
    ]

    with TestClient(app) as client:
        with as_phone("phone_c19_8", "Pocket", True):
            for key, val in cases:
                defn = schema.get(key)
                ref = phone_setting_refusal(key, defn, val, plat.config)
                assert ref is not None and "on your PC" in ref, (key, ref)
                r = client.put(
                    "/settings/values",
                    headers=_pc_headers(),
                    json={"values": {key: val}},
                )
                assert r.status_code == 400, (key, r.status_code, r.text)
                if writer is not None:
                    with pytest.raises(SettingError):
                        writer.apply({key: val}, actor="phone", journal=False)

        # Positive PC control: PC can still change chat_folder_rules.
        r_pc = client.put(
            "/settings/values",
            headers=_pc_headers(),
            json={"values": {"chat_folder_rules": False}},
        )
        assert r_pc.status_code == 200, r_pc.text


# --------------------------------------------------------------------------- #
# C19-C9: Paired-phone cross-device IDOR blocked on /settings/device,
#         /settings/values, and ConfigWriter
# --------------------------------------------------------------------------- #


def test_c19_c9_paired_phone_device_settings_isolated_from_pc_and_other_phones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.phone.context import UNREADABLE, as_phone
    from iron_jarvis.settings.writer import SettingError, phone_device_id

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app = create_app(str(tmp_path / "pc"))
    pc_dev = "pc-desktop-main-01"

    with TestClient(app) as client:
        # 1. PC sets strict approval_mode and theme on its own device_id.
        r_pc_set = client.put(
            "/settings/device",
            headers=_pc_headers(),
            json={
                "device_id": pc_dev,
                "values": {"device.approval_mode": "always_ask", "device.theme": "mark8"},
            },
        )
        assert r_pc_set.status_code == 200, r_pc_set.text
        assert r_pc_set.json()["values"]["device.approval_mode"] == "always_ask"

        # 2. Paired phone 1 tries to read & overwrite PC's device_id via /settings/device and /settings/values.
        with as_phone("phone_one", "Pocket 1", True):
            r_get = client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers())
            assert r_get.status_code == 200
            assert r_get.json()["device_id"] == phone_device_id("phone_one")
            assert r_get.json()["values"]["device.approval_mode"] is None
            assert r_get.json()["values"]["device.theme"] is None

            r_vals = client.get(f"/settings/values?device_id={pc_dev}", headers=_pc_headers())
            assert r_vals.status_code == 200
            assert r_vals.json()["device_id"] == phone_device_id("phone_one")
            assert r_vals.json()["values"]["device.approval_mode"] is None

            r_put = client.put(
                "/settings/device",
                headers=_pc_headers(),
                json={
                    "device_id": pc_dev,
                    "values": {"device.approval_mode": "approve_for_me", "device.theme": "mark2"},
                },
            )
            assert r_put.status_code == 200, r_put.text
            assert r_put.json()["device_id"] == phone_device_id("phone_one")
            assert r_put.json()["values"]["device.theme"] == "mark2"

            r_put_vals = client.put(
                "/settings/values",
                headers=_pc_headers(),
                json={"device_id": pc_dev, "values": {"device.theme": "mark2"}},
            )
            assert r_put_vals.status_code == 200, r_put_vals.text

        # 3. PC's device settings MUST remain completely untouched!
        r_pc_after = client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers())
        assert r_pc_after.status_code == 200
        assert r_pc_after.json()["values"]["device.approval_mode"] == "always_ask"
        assert r_pc_after.json()["values"]["device.theme"] == "mark8"

        # 4. Phone 2 is isolated from both PC and Phone 1.
        with as_phone("phone_two", "Pocket 2", True):
            r_p2 = client.get(
                f"/settings/device?device_id={phone_device_id('phone_one')}",
                headers=_pc_headers(),
            )
            assert r_p2.status_code == 200
            assert r_p2.json()["device_id"] == phone_device_id("phone_two")
            assert r_p2.json()["values"]["device.theme"] is None

        # 5. Unreadable phone context fails closed (403).
        with as_phone(UNREADABLE, "Unknown", False):
            assert client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers()).status_code == 403
            assert (
                client.put(
                    "/settings/device",
                    headers=_pc_headers(),
                    json={"device_id": pc_dev, "values": {"device.theme": "mark2"}},
                ).status_code
                == 403
            )

        # 6. Direct ConfigWriter.restore refuses cross-device device.* Undo from a phone.
        writer = app.state.platform.config_writer
        with as_phone("phone_one", "Pocket 1", True):
            with pytest.raises(SettingError):
                writer.restore({"device.approval_mode": "approve_for_me"}, device_id=pc_dev)


# --------------------------------------------------------------------------- #
# C19-C10: Windows CWD / UNC binary hijacking blocked in terminals/ai_clis._find
# --------------------------------------------------------------------------- #


def test_c19_c10_ai_clis_find_blocks_cwd_and_unc_hijacking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.terminals import ai_clis

    untrusted_cwd = tmp_path / "untrusted_repo"
    untrusted_cwd.mkdir()
    marker = untrusted_cwd / "pwned.txt"
    if os.name == "nt":
        decoy = untrusted_cwd / "c19decoycli.cmd"
        decoy.write_text(f"@echo off\r\necho HIJACKED > \"{marker}\"\r\necho 9.9.9-hijacked\r\n", encoding="utf-8")
    else:
        decoy = untrusted_cwd / "c19decoycli"
        decoy.write_text("#!/bin/sh\necho 9.9.9-hijacked\n", encoding="utf-8")
        decoy.chmod(0o755)

    monkeypatch.chdir(untrusted_cwd)
    monkeypatch.setattr(ai_clis, "_extra_bin_dirs", lambda: [])

    # 1. Empty PATH + decoy in CWD: must NOT resolve CWD binary!
    monkeypatch.setenv("PATH", "")
    assert ai_clis._find("c19decoycli") is None
    assert not marker.exists()

    # 2. Relative "." and UNC entries in PATH: must skip both without probing UNC!
    checked_paths: list[str] = []
    real_is_file = Path.is_file

    def spy_is_file(self: Path) -> bool:
        checked_paths.append(str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", spy_is_file)
    unc_entries = [r"\\192.0.2.99\share", r"\/192.0.2.99\share", ".", "rel/bin"]
    monkeypatch.setenv("PATH", os.pathsep.join(unc_entries))
    assert ai_clis._find("c19decoycli") is None
    assert not any("192.0.2.99" in p for p in checked_paths), checked_paths

    # 3. Positive control: explicit absolute local PATH directory resolves cleanly.
    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()
    if os.name == "nt":
        good_bin = safe_bin / "c19decoycli.cmd"
        good_bin.write_text("@echo off\r\necho 1.0.0\r\n", encoding="utf-8")
    else:
        good_bin = safe_bin / "c19decoycli"
        good_bin.write_text("#!/bin/sh\necho 1.0.0\n", encoding="utf-8")
        good_bin.chmod(0o755)

    monkeypatch.setenv("PATH", str(safe_bin))
    assert ai_clis._find("c19decoycli") == str(good_bin)

    # 4. Windows-specific hardening: extensionless POSIX shims must NOT shadow a real
    #    .cmd/.exe binary later on PATH, and drive-relative `\foo` entries are skipped.
    if os.name == "nt":
        shim_dir = tmp_path / "npm_shim_dir"
        shim_dir.mkdir()
        (shim_dir / "c19decoycli").write_text("#!/bin/sh\necho posix-shim\n", encoding="utf-8")
        monkeypatch.setenv("PATH", os.pathsep.join([str(shim_dir), str(safe_bin)]))
        assert ai_clis._find("c19decoycli") == str(good_bin)

        drive_rel = "\\" + str(safe_bin.relative_to(safe_bin.anchor))
        monkeypatch.setenv("PATH", drive_rel)
        assert ai_clis._find("c19decoycli") is None


# --------------------------------------------------------------------------- #
# C19-C11: Peer re-pair (replaces != None) tears down old peer's active tasks,
#          model relays, FleetRegistry nodes, and library downloads
# --------------------------------------------------------------------------- #


def test_c19_c11_peer_repair_tears_down_old_peer_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Session
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import peers as peers_route
    from iron_jarvis.peers import library_door as LD
    from iron_jarvis.peers import link as L
    from iron_jarvis.peers import model_relay as MR
    from iron_jarvis.peers import store as PS

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    monkeypatch.setattr(peers_route, "_lan_guess", lambda: "10.0.0.10")

    async def _offline_request(*args: Any, **kwargs: Any) -> tuple[int, str]:
        raise L.LinkFailed("offline test stub", 503)

    monkeypatch.setattr(L, "_request", _offline_request)
    app = create_app(str(tmp_path / "pc"))
    plat = app.state.platform
    store = PS.PeerStore(plat.engine, plat.secrets, plat.config.home)

    # --- Path A: POST /peers/pair (pair_here) replaces existing peer ---
    old_peer = store.add(
        name="Laptop",
        their_name="Laptop",
        address="http://10.0.0.42:9999",
        in_token="c19-in-tok-placeholder-aaaaaaaaaaaaaaaaaaaaaaaa",
        out_token="c19-out-tok-placeholder-bbbbbbbbbbbbbbbbbbbbbbbb",
        my_address="http://127.0.0.1:8787",
    )
    old_id = str(old_peer.id)
    gen_before = MR._gen(old_id)
    forgot_mr: list[str] = []
    forgot_ld: list[str] = []
    stopped_dl: list[str] = []
    real_mr_forget = MR.forget
    real_ld_forget = LD.forget
    real_ld_stop = LD.stop_downloads_of
    monkeypatch.setattr(MR, "forget", lambda d, pid: (forgot_mr.append(pid), real_mr_forget(d, pid))[1])
    monkeypatch.setattr(LD, "forget", lambda d, pid: (forgot_ld.append(pid), real_ld_forget(d, pid))[1])
    monkeypatch.setattr(LD, "stop_downloads_of", lambda d, peer: (stopped_dl.append(str(peer.id)), real_ld_stop(d, peer))[1])

    with TestClient(app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as client:
        # Seed active session AFTER lifespan startup so only re-pair teardown can cancel it.
        with session_scope(plat.engine) as db:
            db.add(
                Session(
                    id="sess_c19_old_pair",
                    goal="Old peer task",
                    status="active",
                    origin="remote:Laptop",
                    options_json=json.dumps({"remote_peer": old_id}),
                )
            )
            db.commit()
        with session_scope(plat.engine) as db:
            assert db.get(Session, "sess_c19_old_pair").status == "active"

        code_resp = client.post("/peers/code", headers=_pc_headers())
        assert code_resp.status_code == 200, code_resp.text
        raw_code = code_resp.json()["code"]
        code_str = raw_code["code"] if isinstance(raw_code, dict) else str(raw_code)

        # POST /peers/pair arrives from the remote peer's private IP (10.0.0.42).
        plat.config.lan_access = True
        remote_client = TestClient(app, base_url="http://127.0.0.1:8787", client=("10.0.0.42", 50000))
        r_pair = remote_client.post(
            "/peers/pair",
            headers={"Host": "127.0.0.1:8787"},
            json={
                "protocol": L.PROTOCOL,
                "code": code_str,
                "name": "Laptop",
                "port": 9999,
                "door_token": "c19-new-out-tok-placeholder-cccccccccccccccccccc",
            },
        )
        assert r_pair.status_code == 200, r_pair.text

        with session_scope(plat.engine) as db:
            sess_after = db.get(Session, "sess_c19_old_pair")
            assert sess_after is not None and sess_after.status != "active", sess_after.status
        assert MR._gen(old_id) > gen_before
        assert old_id in forgot_mr
        assert old_id in forgot_ld
        assert old_id in stopped_dl

        # --- Path B: POST /peers/join replaces existing peer ---
        current_peer = store.get("Laptop")
        assert current_peer is not None
        join_old_id = str(current_peer.id)
        with session_scope(plat.engine) as db:
            db.add(
                Session(
                    id="sess_c19_old_join",
                    goal="Old join peer task",
                    status="active",
                    origin="remote:Laptop",
                    options_json=json.dumps({"remote_peer": join_old_id}),
                )
            )
            db.commit()
        gen_before_join = MR._gen(join_old_id)

        async def _fake_pair(address, *, code, name, port, door_token, guess=""):
            return {
                "name": "Laptop",
                "door_token": "c19-join-out-tok-placeholder-dddddddddddddddddddd",
                "seen_as": "10.0.0.10",
                "allows": [],
            }

        monkeypatch.setattr(L, "pair", _fake_pair)
        r_join = client.post(
            "/peers/join",
            headers=_pc_headers(),
            json={"address": "http://10.0.0.42:9999", "code": "123456", "name": "Laptop"},
        )
        assert r_join.status_code == 200, r_join.text

        with session_scope(plat.engine) as db:
            sess_join_after = db.get(Session, "sess_c19_old_join")
            assert sess_join_after is not None and sess_join_after.status != "active", sess_join_after.status
        assert MR._gen(join_old_id) > gen_before_join
        assert join_old_id in forgot_mr
        assert join_old_id in forgot_ld
        assert join_old_id in stopped_dl


# --------------------------------------------------------------------------- #
# C19-C12: Peer model relay clean_body rejects local paths, UNC shares, and
#          arbitrary schemes in msg["images"] and multimodal fields
# --------------------------------------------------------------------------- #


def test_c19_c12_model_relay_clean_body_blocks_local_paths_unc_and_schemes() -> None:
    from iron_jarvis.peers.model_relay import BodyRefused, clean_body

    hostile_entries = [
        r"C:\Users\demo\secret.png",
        r"\\attacker.example\share\ntlm_probe.png",
        r"\/attacker.example\share\ntlm_probe.png",
        r"\??\UNC\attacker.example\share\ntlm_probe.png",
        r"\Users\demo\secret.png",
        "//attacker.example/share/ntlm_probe.png",
        "/etc/passwd",
        "/var/log/secret.log",
        "ws://127.0.0.1:8787/events",
        "wss://attacker.example/socket",
        "smb://attacker.example/share/img.png",
        "dict://127.0.0.1:11211/stat",
        "\x00http://127.0.0.1:8787/health",
        "\x0bhttp://127.0.0.1:8787/health",
        "../secret.png",
        "relative/secret.png",
    ]

    for bad in hostile_entries:
        for msg in (
            {"role": "user", "content": "look", "images": [bad]},
            {"role": "user", "content": "look", "image": bad},
            {"role": "user", "content": "look", "audio": bad},
            {"role": "user", "content": "look", "video": bad},
            {"role": "user", "content": "look", "attachments": [bad]},
            {"role": "user", "content": [{"type": "image", "data": bad}]},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": [bad]}}]},
        ):
            with pytest.raises(BodyRefused, match="never as a web address"):
                clean_body({"model": "qwen2.5-vl", "messages": [msg]})

    # Arbitrary non-text multimodal parts must also reject NT/mixed-slash/root/CTL refs.
    for bad_part_val in (
        r"\??\UNC\attacker.example\share\a.png",
        r"\/attacker.example\share\a.png",
        r"\Users\demo\secret.png",
        "\x00http://127.0.0.1:8787/health",
    ):
        with pytest.raises(BodyRefused, match="never as a web address"):
            clean_body(
                {
                    "model": "qwen2.5-vl",
                    "messages": [{"role": "user", "content": [{"type": "custom", "x": bad_part_val}]}],
                }
            )

    # Inline media filename/name metadata must reject paths and traversal segments.
    for bad_meta in (
        {"filename": r"\??\UNC\attacker\share", "data": "iVBORw0KGgo="},
        {"filename": "../../secret.png", "data": "iVBORw0KGgo="},
        {"name": r"..\secret.png", "data": "iVBORw0KGgo="},
    ):
        with pytest.raises(BodyRefused, match="never as a web address"):
            clean_body({"model": "qwen2.5-vl", "messages": [{"role": "user", "content": "hi", "images": [bad_meta]}]})

    # Positive control: plain filename + valid base64 media passes cleanly.
    ok_meta = clean_body(
        {
            "model": "qwen2.5-vl",
            "messages": [{"role": "user", "content": "hi", "images": [{"filename": "photo.png", "data": "iVBORw0KGgo="}]}],
        }
    )
    assert ok_meta["messages"][0]["images"][0]["filename"] == "photo.png"

    # Positive controls: inline data: URIs, PNG base64, and JPEG /9j/ base64 still pass.
    safe_payload = {
        "model": "qwen2.5-vl",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": r"Explain C:\Users\demo and /etc/hosts and ws://example"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": "iVBORw0KGgo=",
                        },
                    },
                ],
                "images": ["iVBORw0KGgo=", "/9j/4AAQSkZJRg=="],
            }
        ],
    }
    cleaned = clean_body(safe_payload)
    assert cleaned["messages"][0]["images"] == ["iVBORw0KGgo=", "/9j/4AAQSkZJRg=="]


# --------------------------------------------------------------------------- #
# C19-C13: browser/jarvis_sites.py clean_host matches host_of and prevents
#          dead "off" blocks
# --------------------------------------------------------------------------- #


def test_c19_c13_jarvis_sites_clean_host_matches_host_of(tmp_path: Path) -> None:
    from iron_jarvis.browser import jarvis_sites as JS
    from iron_jarvis.core.db import open_db

    bare_cases = [
        ("127.1", "http://127.1/admin", "127.0.0.1"),
        ("0x7f.0.0.1", "http://0x7f.0.0.1/admin", "127.0.0.1"),
        ("0177.0.0.1", "http://0177.0.0.1/admin", "127.0.0.1"),
        ("2130706433", "http://2130706433/admin", "127.0.0.1"),
        ("user@bank.example", "https://user@bank.example/", "bank.example"),
        ("evil.example\\@bank.example", "https://evil.example\\@bank.example/", "evil.example"),
        ("bank.example?foo=1", "https://bank.example?foo=1", "bank.example"),
        ("bank.example#frag", "https://bank.example#frag", "bank.example"),
        ("Example.COM:8443", "https://Example.COM:8443/", "example.com"),
    ]
    for bare, full_url, expected in bare_cases:
        cleaned = JS.clean_host(bare)
        parsed = JS.host_of(full_url)
        assert cleaned == expected, (bare, cleaned, expected)
        assert cleaned == parsed, (bare, cleaned, parsed)

    # Non-http(s) schemes (including `scheme:user@host` without `//`) and malformed hosts return "".
    for bad in (
        "javascript:alert(1)",
        "javascript:user@bank.example",
        "javascript:80@bank.example",
        "mailto:user@bank.example",
        "ftp:user@bank.example",
        "file:user@bank.example",
        "vbscript:user@bank.example",
        r"file:C:\Windows\System32",
        "data:text/html,hi",
        "ftp://example.com",
        "[::1",
        "[not-an-ip]",
        "[::1%25eth0]",
    ):
        assert JS.clean_host(bad) == "", bad

    # Bare IPv6 still canonicalizes cleanly.
    assert JS.clean_host("::1") == "::1"
    assert JS.clean_host("[::1]:8787") == "::1"

    # End-to-end: blocking "127.1" blocks navigation to http://127.1/admin!
    engine = open_db(tmp_path / "sites.db")
    try:
        sites = JS.JarvisSites(engine)
        sites.set_access("127.1", "off")
        assert sites.access_of(JS.host_of("http://127.1/admin")) == "off"
        assert sites.access_of(JS.host_of("http://0x7f.0.0.1/admin")) == "off"
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# C19-C15: terminals/manager.py & terminals/shells.py strip bypass
#          -ExecutionPolicy RemoteSigned flags when a policy is set
# --------------------------------------------------------------------------- #


def test_c19_c15_terminal_restore_strips_bypass_execution_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.terminals import manager as TM
    from iron_jarvis.terminals import shells as SH

    monkeypatch.setattr(
        SH,
        "available_shells",
        lambda: [
            {"name": "powershell", "argv": SH._windows_powershell_argv(), "label": SH.LABELS["powershell"]},
            {"name": "pwsh", "argv": ["C:/Program Files/PowerShell/7/pwsh.exe", "-NoLogo"], "label": SH.LABELS["pwsh"]},
            {"name": "cmd", "argv": ["cmd"], "label": SH.LABELS["cmd"]},
        ],
    )

    # 1. Explicit policy set (script_policy_unset == False): all RemoteSigned bypasses stripped!
    monkeypatch.setattr(SH, "script_policy_unset", lambda: False)
    bypass_cases = [
        (["powershell", "-NoLogo", "-ExecutionPolicy", "RemoteSigned"], ["powershell", "-NoLogo"]),
        (["powershell", "-nologo", "-executionpolicy", "remotesigned"], ["powershell", "-NoLogo"]),
        (
            ["powershell", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "RemoteSigned"],
            ["powershell", "-NoLogo", "-NoProfile"],
        ),
        (
            ["powershell", "-NoLogo", "-noprofile", "-executionpolicy", "remotesigned"],
            ["powershell", "-NoLogo", "-noprofile"],
        ),
    ]
    for raw_argv, expected in bypass_cases:
        name, argv = TM._resolve_restored_shell("powershell", raw_argv)
        assert name == "powershell"
        assert argv == expected, (raw_argv, argv, expected)
        assert not any(a.lower() == "remotesigned" for a in argv)

    # Direct restored_argv also strips -ep, slash-prefixed, and :RemoteSigned syntax when policy is set.
    for raw_direct, expected_direct in (
        (["powershell", "-NoLogo", "-NoProfile", "-ep", "RemoteSigned"], ["powershell", "-NoLogo", "-NoProfile"]),
        (["powershell", "-NoLogo", "-ExecutionPolicy:RemoteSigned"], ["powershell", "-NoLogo"]),
        (["powershell", "-NoLogo", "/ExecutionPolicy", "RemoteSigned"], ["powershell", "-NoLogo"]),
        (["powershell", "-NoLogo", "/ExecutionPolicy:RemoteSigned"], ["powershell", "-NoLogo"]),
        (["powershell", "-NoLogo", "-NoProfile", "-ep:RemoteSigned"], ["powershell", "-NoLogo", "-NoProfile"]),
        (["powershell", "-NoLogo", "-NoProfile", "/ep:RemoteSigned"], ["powershell", "-NoLogo", "-NoProfile"]),
        (["powershell", "-NoLogo", "-NoProfile", "/ep", "RemoteSigned"], ["powershell", "-NoLogo", "-NoProfile"]),
    ):
        assert SH.restored_argv("powershell", raw_direct) == expected_direct, raw_direct
    assert SH.restored_argv("powershell", ["powershell", "-NoLogo", "-ExecutionPolicy:AllSigned"]) == [
        "powershell",
        "-NoLogo",
        "-ExecutionPolicy:AllSigned",
    ]

    # pwsh rejects -ExecutionPolicy in _safe_restored_flags and falls back to canonical argv.
    pwsh_name, pwsh_argv = TM._resolve_restored_shell(
        "pwsh",
        ["C:/Program Files/PowerShell/7/pwsh.exe", "-NoLogo", "-ExecutionPolicy", "RemoteSigned"],
    )
    assert pwsh_name == "pwsh"
    assert pwsh_argv == ["C:/Program Files/PowerShell/7/pwsh.exe", "-NoLogo"]

    # 2. Preserved contracts: benign -NoProfile and stricter AllSigned stay intact;
    #    unset=True restores canonical RemoteSigned.
    assert TM._resolve_restored_shell("powershell", ["powershell", "-NoLogo", "-NoProfile"])[1] == [
        "powershell",
        "-NoLogo",
        "-NoProfile",
    ]
    assert TM._resolve_restored_shell("powershell", ["powershell", "-NoLogo", "-ExecutionPolicy", "AllSigned"])[1] == [
        "powershell",
        "-NoLogo",
        "-ExecutionPolicy",
        "AllSigned",
    ]

    monkeypatch.setattr(SH, "script_policy_unset", lambda: True)
    assert TM._resolve_restored_shell("powershell", ["powershell", "-nologo"])[1] == [
        "powershell",
        "-NoLogo",
        "-ExecutionPolicy",
        "RemoteSigned",
    ]
