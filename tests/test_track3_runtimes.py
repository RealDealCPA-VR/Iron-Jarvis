"""Falsifiable unit & security tests for Track 3 M3.1 (Managed Portable Runtimes)."""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from iron_jarvis.kits import runtimes as RT
from iron_jarvis.kits.script_tools import _build_subprocess_argv
from iron_jarvis.mcp import tools as mcp_tools

pytestmark = pytest.mark.usefixtures("no_network")


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _make_targz_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def test_runtimes_root_isolates_test_homes_and_maps_packaged_appdata(tmp_path: Path) -> None:
    # Custom / test home keeps runtimes strictly inside home (never touches %APPDATA%).
    test_home = tmp_path / "custom_root"
    assert RT.runtimes_root(test_home) == test_home / "runtimes"

    # Packaged desktop home ends in .ironjarvis -> sibling runtimes folder.
    packaged_home = tmp_path / "Iron Jarvis" / ".ironjarvis"
    assert RT.runtimes_root(packaged_home) == tmp_path / "Iron Jarvis" / "runtimes"


def test_pinned_runtimes_manifest_has_valid_https_and_sha256_digests() -> None:
    assert set(RT.PINNED_RUNTIMES.keys()) == {"node", "python"}
    for rt_name, by_plat in RT.PINNED_RUNTIMES.items():
        assert ("windows", "amd64") in by_plat
        assert ("linux", "amd64") in by_plat
        for pk, spec in by_plat.items():
            assert spec.runtime == rt_name
            assert spec.platform_key == pk
            assert spec.url.startswith("https://")
            assert len(spec.sha256) == 64
            assert all(ch in "0123456789abcdef" for ch in spec.sha256)


def test_install_runtime_requires_explicit_approval(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(RT.RuntimeInstallError) as exc_info:
        RT.install_runtime(home, "node", approved=False)
    assert exc_info.value.code == "approval_required"
    assert not RT.runtimes_root(home).exists()


def test_install_runtime_verifies_sha256_and_never_mutates_system_path(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    path_before = os.environ.get("PATH", "")

    rel_bin = "node.exe" if os.name == "nt" else "bin/node"
    npx_rel = "npx.cmd" if os.name == "nt" else "bin/npx"
    archive_bytes = _make_zip_bytes(
        {
            f"node-v22.14.0-test/{rel_bin}": b"fake-node-binary",
            f"node-v22.14.0-test/{npx_rel}": b"fake-npx-binary",
        }
    )
    digest = hashlib.sha256(archive_bytes).hexdigest()
    spec = RT.RuntimeSpec(
        runtime="node",
        label="Node.js",
        version="22.14.0",
        platform_key=RT.current_platform_key(),
        url="https://nodejs.org/dist/v22.14.0/test.zip",
        archive_kind="zip",
        sha256=digest,
        rel_bin=rel_bin,
        extra_bins={"npx": npx_rel},
    )

    def _fake_download(url: str, dest: Path) -> None:
        dest.write_bytes(archive_bytes)

    res = RT.install_runtime(
        home,
        "node",
        approved=True,
        downloader=_fake_download,
        spec_override=spec,
        verify_exec=False,
    )

    assert os.environ.get("PATH", "") == path_before
    assert res["id"] == "node"
    assert res["label"] == "Node.js"
    assert res["status"] == "managed"
    assert res["version"] == "22.14.0"
    assert res["sha256_verified"] is True
    assert res["managed_path"] is not None
    assert Path(res["managed_path"]).is_file()
    assert not (RT.runtimes_root(home) / ".staging").exists()

    # Resolver returns managed node and npx without mutating PATH.
    assert RT.resolve_runtime_command(home, "node") == res["managed_path"]
    npx_path = RT.resolve_runtime_command(home, "npx")
    assert npx_path is not None and Path(npx_path).name == Path(npx_rel).name

    # script_tools._build_subprocess_argv prefers managed node over system PATH.
    js_script = tmp_path / "demo.js"
    js_script.write_text("console.log('hi');\n", encoding="utf-8")
    argv = _build_subprocess_argv(js_script, runtime="node", func_name="", home=home)
    assert argv[0] == res["managed_path"]

    # mcp.tools.resolve_launcher prefers managed npx over system PATH.
    assert mcp_tools.resolve_launcher("npx", home=home) == npx_path
    assert os.environ.get("PATH", "") == path_before


def test_install_runtime_sha256_mismatch_fails_closed_and_deletes_staging(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    rel_bin = "python.exe" if os.name == "nt" else "bin/python3"
    tampered_bytes = _make_targz_bytes({f"python/{rel_bin}": b"tampered-binary"})
    wrong_digest = "0" * 64
    spec = RT.RuntimeSpec(
        runtime="python",
        label="Python",
        version="3.12.9",
        platform_key=RT.current_platform_key(),
        url="https://github.com/astral-sh/python-build-standalone/releases/download/test/py.tar.gz",
        archive_kind="tar.gz",
        sha256=wrong_digest,
        rel_bin=rel_bin,
    )

    def _fake_download(url: str, dest: Path) -> None:
        dest.write_bytes(tampered_bytes)

    with pytest.raises(RT.RuntimeInstallError) as exc_info:
        RT.install_runtime(
            home,
            "python",
            approved=True,
            downloader=_fake_download,
            spec_override=spec,
            verify_exec=False,
        )
    assert exc_info.value.code == "sha256_mismatch"
    assert "sha-256" in exc_info.value.message.lower()

    # Staging directory and target directory MUST NOT remain on disk.
    root = RT.runtimes_root(home)
    assert not (root / ".staging").exists()
    assert not (root / "python-3.12.9").exists()
    assert RT.resolve_runtime_command(home, "python") is None


def test_install_runtime_rejects_zip_slip_and_cleans_staging(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    evil_bytes = _make_zip_bytes({"../../evil.txt": b"pwned"})
    spec = RT.RuntimeSpec(
        runtime="node",
        label="Node.js",
        version="22.14.0",
        platform_key=RT.current_platform_key(),
        url="https://nodejs.org/dist/v22.14.0/evil.zip",
        archive_kind="zip",
        sha256=hashlib.sha256(evil_bytes).hexdigest(),
        rel_bin="node.exe",
    )

    with pytest.raises(RT.RuntimeInstallError) as exc_info:
        RT.install_runtime(
            home,
            "node",
            approved=True,
            downloader=lambda _u, d: d.write_bytes(evil_bytes),
            spec_override=spec,
            verify_exec=False,
        )
    assert exc_info.value.code == "unsafe_archive"
    assert not (tmp_path / "evil.txt").exists()
    assert not (RT.runtimes_root(home) / ".staging").exists()


def test_install_runtime_targz_and_verify_exec_and_doctor_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()

    # Simulate missing system binaries so detect_runtime reports "missing" initially.
    monkeypatch.setattr(RT.shutil, "which", lambda _name: None)
    initial = RT.list_runtimes(home, probe_system_version=False)
    assert [r["id"] for r in initial] == ["node", "python"]
    assert all(r["status"] == "missing" for r in initial)

    doc_missing = RT.doctor_summary(home)
    assert doc_missing["ok"] is False
    assert "Node.js" in doc_missing["detail"] and "Python" in doc_missing["detail"]

    # Install a real Python tarball carrying a tiny wrapper / copy that answers --version,
    # or test verify_exec with a real Python shim.
    rel_bin = "python.exe" if os.name == "nt" else "bin/python3"
    real_py = Path(sys.executable)
    if os.name == "nt":
        # On Windows verify_exec=False is tested above; here verify tar.gz extraction + receipt.
        py_bytes = _make_targz_bytes({f"python/{rel_bin}": b"stub"})
        verify = False
    else:
        py_bytes = _make_targz_bytes(
            {f"python/{rel_bin}": f"#!/bin/sh\necho 'Python 3.12.9'\n".encode("utf-8")}
        )
        verify = True

    spec = RT.RuntimeSpec(
        runtime="python",
        label="Python",
        version="3.12.9",
        platform_key=RT.current_platform_key(),
        url="https://github.com/astral-sh/python-build-standalone/releases/download/test/py.tar.gz",
        archive_kind="tar.gz",
        sha256=hashlib.sha256(py_bytes).hexdigest(),
        rel_bin=rel_bin,
    )
    out = RT.install_runtime(
        home,
        "python",
        approved=True,
        downloader=lambda _u, d: d.write_bytes(py_bytes),
        spec_override=spec,
        verify_exec=verify,
    )
    assert out["status"] == "managed"
    assert out["sha256_verified"] is True
    assert real_py.exists()  # sanity: host interpreter untouched

    # Managed python is preferred by _build_subprocess_argv.
    py_script = tmp_path / "calc.py"
    py_script.write_text("def add(a=1, b=2):\n    return a + b\n", encoding="utf-8")
    argv = _build_subprocess_argv(py_script, runtime="python", func_name="add", home=home)
    assert argv[0] == out["managed_path"]


def _make_targz_with_symlinks(
    files: dict[str, bytes], symlinks: dict[str, str]
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(content))
        for name, target in symlinks.items():
            info = tarfile.TarInfo(name=name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tf.addfile(info)
    return buf.getvalue()


def test_install_runtime_preserves_safe_intratree_relative_symlinks(tmp_path: Path) -> None:
    """macOS/Linux tar.gz archives (e.g. python-build-standalone & Node.js) rely
    on intra-tree relative symlinks like ``bin/python3 -> python3.12`` and
    ``bin/npx -> ../lib/node_modules/npm/bin/npx-cli.js``."""
    home = tmp_path / "home"
    home.mkdir()

    py_bytes = _make_targz_with_symlinks(
        {"python/bin/python3.12": b"#!/bin/sh\necho Python 3.12.9\n"},
        {"python/bin/python3": "python3.12"},
    )
    py_spec = RT.RuntimeSpec(
        runtime="python",
        label="Python",
        version="3.12.9",
        platform_key=("darwin", "arm64"),
        url="https://github.com/astral-sh/python-build-standalone/releases/download/test/py.tar.gz",
        archive_kind="tar.gz",
        sha256=hashlib.sha256(py_bytes).hexdigest(),
        rel_bin="bin/python3",
        extra_bins={"python3": "bin/python3"},
    )
    out = RT.install_runtime(
        home,
        "python",
        approved=True,
        downloader=lambda _u, d: d.write_bytes(py_bytes),
        spec_override=py_spec,
        verify_exec=False,
        platform_key=("darwin", "arm64"),
    )
    assert out["status"] == "managed"
    assert out["sha256_verified"] is True
    assert out["managed_path"] is not None
    managed_bin = Path(out["managed_path"])
    assert managed_bin.exists()
    assert b"Python 3.12.9" in managed_bin.read_bytes()
    assert RT.resolve_runtime_command(home, "python", platform_key=("darwin", "arm64")) == str(managed_bin)

    # Also verify multi-level intra-tree relative symlink (`bin/npx -> ../lib/npx-cli.js`).
    node_bytes = _make_targz_with_symlinks(
        {
            "node-v22.14.0/bin/node": b"fake-node",
            "node-v22.14.0/lib/node_modules/npm/bin/npx-cli.js": b"fake-npx-cli",
        },
        {"node-v22.14.0/bin/npx": "../lib/node_modules/npm/bin/npx-cli.js"},
    )
    node_spec = RT.RuntimeSpec(
        runtime="node",
        label="Node.js",
        version="22.14.0",
        platform_key=("darwin", "arm64"),
        url="https://nodejs.org/dist/v22.14.0/node-v22.14.0-darwin-arm64.tar.gz",
        archive_kind="tar.gz",
        sha256=hashlib.sha256(node_bytes).hexdigest(),
        rel_bin="bin/node",
        extra_bins={"npx": "bin/npx"},
    )
    node_out = RT.install_runtime(
        home,
        "node",
        approved=True,
        downloader=lambda _u, d: d.write_bytes(node_bytes),
        spec_override=node_spec,
        verify_exec=False,
        platform_key=("darwin", "arm64"),
    )
    assert node_out["status"] == "managed"
    npx_path = RT.resolve_runtime_command(home, "npx", platform_key=("darwin", "arm64"))
    assert npx_path is not None and b"fake-npx-cli" in Path(npx_path).read_bytes()


@pytest.mark.parametrize("bad_target", ["../../../outside", "/etc/passwd"])
def test_install_runtime_rejects_escaping_and_absolute_tar_symlinks(
    tmp_path: Path, bad_target: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()

    evil_bytes = _make_targz_with_symlinks(
        {"python/bin/python3.12": b"ok"},
        {"python/bin/escape": bad_target},
    )
    spec = RT.RuntimeSpec(
        runtime="python",
        label="Python",
        version="3.12.9",
        platform_key=("darwin", "arm64"),
        url="https://github.com/astral-sh/python-build-standalone/releases/download/test/evil.tar.gz",
        archive_kind="tar.gz",
        sha256=hashlib.sha256(evil_bytes).hexdigest(),
        rel_bin="bin/python3.12",
    )
    with pytest.raises(RT.RuntimeInstallError) as exc_info:
        RT.install_runtime(
            home,
            "python",
            approved=True,
            downloader=lambda _u, d: d.write_bytes(evil_bytes),
            spec_override=spec,
            verify_exec=False,
            platform_key=("darwin", "arm64"),
        )
    assert exc_info.value.code == "unsafe_archive"
    assert not (RT.runtimes_root(home) / ".staging").exists()
    assert not (RT.runtimes_root(home) / "python-3.12.9").exists()

