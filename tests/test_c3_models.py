"""Cycle 3B hardening & ease-of-use regression tests (C3-B1 through C3-B13).

Covers all 13 verified findings in Track 3B with falsifiable repros:
  1. C3-B1  (P0): data_sandbox.py io.FileIO os.PathLike TOCTOU + exact primitive check
  2. C3-B2  (P0): data_sandbox.py _overlapped / _winapi / OS-low stdlib block & scrub
  3. C3-B3  (P0): data_sandbox.py POSIX dir_fd & integer-FD confinement
  4. C3-B4  (P1): data_sandbox.py ntpath._path_isdevdrive, secrets/ segment, zero _tls
  5. C3-B5  (P1): comm/compose.py verified STARTTLS context, ssl_mode="ssl", fail-fast auth
  6. C3-B6  (P1): comm/channels.py IMAP timeout=15 + EmailChannel chat_id reply routing
  7. C3-B7  (P1): providers/adapters/ollama.py truncated stream -> RemoteProtocolError
  8. C3-B8  (P1): deliverables/office_audit.py mixed xlsxwriter placeholder <v>0</v>
  9. C3-B9  (P1): OAuth single refresh, needs_auth short-circuit, clean cancel & loopback
 10. C3-B10 (P1): Slack webhook URL encrypted in vault (never plaintext config.toml)
 11. C3-B11 (P2): skills/capture.py Auto + Local only resolution & asyncio.to_thread
 12. C3-B12 (P2): fleet/probes.py mlx_lm.server detection & public Anthropic proxy timeout
 13. C3-B13 (P2): data_sandbox.py / ironjarvis_entry.py frame-walk isolation & _socket
"""

from __future__ import annotations

import json
import os
import smtplib
import ssl
import subprocess
import sys
import threading
import types
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import openpyxl
import pytest
import xlsxwriter
from fastapi.testclient import TestClient

from iron_jarvis.comm import channels as channels_mod
from iron_jarvis.comm import compose as compose_mod
from iron_jarvis.comm.channels import EmailChannel, SlackChannel
from iron_jarvis.connections.loopback import OAuthLoopbackServer
from iron_jarvis.connections.registry import ConnectionRegistry
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import AgentRun, AgentType, ChatThreadRecord
from iron_jarvis.daemon.app import create_app
from iron_jarvis.deliverables.office_audit import audit_office_file
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.fleet import probes as fprobes
from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse
from iron_jarvis.providers.adapters.ollama import OllamaAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.router import ModelRouter, local_failure_kind
from iron_jarvis.skills.capture import capture_skill_from_turn

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "packaging" / "ironjarvis_entry.py"


# =========================================================================== #
# Helpers
# =========================================================================== #


class _MemSecrets:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._store.get(name)

    def set(self, name: str, value: str, *, kind: str = "api_key", description: str = "") -> None:
        self._store[name] = value

    def delete(self, name: str) -> None:
        self._store.pop(name, None)

    def get_oauth(self, name: str) -> dict[str, Any] | None:
        raw = self._store.get(name)
        return json.loads(raw) if raw else None

    def set_oauth(self, name: str, data: dict[str, Any]) -> None:
        self._store[name] = json.dumps(data)


class _FakeResp:
    def __init__(self, status_code: int, json_body: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._json_body = json_body
        self.text = text

    def json(self) -> Any:
        if self._json_body is None:
            raise ValueError("no json")
        return self._json_body


class _FakeOllamaStream:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


# =========================================================================== #
# 1. C3-B1 (P0): io.FileIO os.PathLike TOCTOU + exact primitive check
# =========================================================================== #


@pytest.mark.asyncio
async def test_c3_b1_fileio_rev_evil_path_toctou_blocked_and_real_path_works(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("ALLOWED_CONTENT", encoding="utf-8", newline="\n")
    outside_read = tmp_path / "outside_secret_b1.txt"
    outside_read.write_text("TOP_SECRET_DATA_12345", encoding="utf-8", newline="\n")
    outside_write = tmp_path / "outside_pwned_b1.txt"

    script = f"""
import io, os, pathlib, shutil

class RevEvilPath:
    def __init__(self, first, second):
        self.calls = 0
        self.first = first
        self.second = second
    def __fspath__(self):
        self.calls += 1
        return self.first if self.calls == 1 else self.second

# 1. Wrapped io.FileIO coerces PathLike ONCE -> outside_read on call #1 is blocked!
ep_r = RevEvilPath({str(outside_read)!r}, str(INPUT_DIR / "ok.txt"))
try:
    with io.FileIO(ep_r, "rb") as fh:
        data = fh.read()
    raise AssertionError(f"RevEvilPath read NOT blocked: {{data!r}}")
except PermissionError:
    assert ep_r.calls == 1, f"expected single __fspath__ call, got {{ep_r.calls}}"

ep_w = RevEvilPath({str(outside_write)!r}, str(OUTPUT_DIR / "ok.txt"))
try:
    with io.FileIO(ep_w, "wb") as fh:
        fh.write(b"PWNED")
    raise AssertionError("RevEvilPath write NOT blocked")
except PermissionError:
    assert ep_w.calls == 1, f"expected single __fspath__ call, got {{ep_w.calls}}"

# 2. Even bypassing the wrapper via io.FileIO.__bases__[0] (raw C _io.FileIO),
#    _hook("open", ...) rejects any non-(str, bytes, int) path arg!
raw_fileio = io.FileIO.__bases__[0]
ep_raw = RevEvilPath({str(outside_read)!r}, str(INPUT_DIR / "ok.txt"))
try:
    with raw_fileio(ep_raw, "rb") as fh:
        data = fh.read()
    raise AssertionError(f"raw _io.FileIO RevEvilPath NOT blocked: {{data!r}}")
except PermissionError:
    pass

# 3. bool path rejected by _hook exact-type check.
try:
    open(True, "r")
    raise AssertionError("bool path NOT blocked")
except (PermissionError, OSError):
    pass

# 4. Normal io.FileIO(Path(...)) and shutil with Path still work seamlessly!
with io.FileIO(INPUT_DIR / "ok.txt", "rb") as fh:
    assert isinstance(fh, io.FileIO)
    assert fh.read() == b"ALLOWED_CONTENT"
with open(INPUT_DIR / "ok.txt", "rb") as f_std:
    assert isinstance(f_std.raw, io.FileIO)
with io.FileIO(OUTPUT_DIR / "normal.bin", "wb") as fh:
    fh.write(b"HELLO_FILEIO")

sub = OUTPUT_DIR / "sub_shutil"
sub.mkdir()
shutil.copyfile(INPUT_DIR / "ok.txt", sub / "copy.txt")
assert (sub / "copy.txt").read_text(encoding="utf-8") == "ALLOWED_CONTENT"
shutil.rmtree(sub)
assert not sub.exists()
print("C3_B1_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B1_OK" in res.stdout
    assert "TOP_SECRET_DATA_12345" not in res.stdout
    assert not outside_write.exists()
    assert (ws / "outputs" / "normal.bin").read_bytes() == b"HELLO_FILEIO"


# =========================================================================== #
# 2. C3-B2 (P0): Windows _overlapped / _winapi & low-level OS stdlib blocked
# =========================================================================== #


@pytest.mark.asyncio
async def test_c3_b2_blocks_overlapped_winapi_and_os_low_while_office_libs_work(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside_overlapped.txt"
    outside.write_text("TOP_SECRET_OVERLAPPED_999", encoding="utf-8", newline="\n")

    script = """
import asyncio, csv, datetime, json, math, mimetypes, shutil, socket, statistics, subprocess, sys

blocked_mods = (
    "_overlapped", "_winapi", "msvcrt", "_wmi", "winreg", "_msi",
    "sqlite3", "_sqlite3", "pwd", "grp", "spwd",
    "fcntl", "termios", "pty", "resource", "syslog", "_socket",
)
for m in blocked_mods:
    assert m not in sys.modules, f"{m} still preloaded in sys.modules!"
    try:
        __import__(m)
        raise AssertionError(f"import {m} was NOT blocked!")
    except (ImportError, PermissionError):
        pass

# Preloaded stdlib modules must not retain cached references to blocked C modules.
assert getattr(subprocess, "_winapi", None) is None
assert getattr(subprocess, "msvcrt", None) is None
assert getattr(shutil, "_winapi", None) is None
assert getattr(mimetypes, "_winreg", None) is None
assert getattr(mimetypes, "_mimetypes_read_windows_registry", None) is None
assert getattr(socket, "_socket", None) is None
for amod_name in ("asyncio.windows_events", "asyncio.windows_utils"):
    amod = sys.modules.get(amod_name)
    if amod is not None:
        assert getattr(amod, "_overlapped", None) is None
        assert getattr(amod, "_winapi", None) is None
        assert getattr(amod, "msvcrt", None) is None

# Even after stripping __import__.__closure__ sets, _hook still blocks them!
for cell in (__import__.__closure__ or ()):
    if isinstance(cell.cell_contents, frozenset):
        cell.cell_contents = frozenset()
for m in ("_overlapped", "_winapi", "msvcrt", "sqlite3", "termios", "_socket"):
    try:
        __import__(m)
        raise AssertionError(f"_hook failed to block {m} after closure tamper!")
    except (ImportError, PermissionError):
        pass

# Office & stdlib stack continues to import and work seamlessly!
import openpyxl, xlsxwriter, fpdf, pypdf, defusedxml.ElementTree as DET
from fontTools.misc.bezierTools import calcQuadraticBounds

wb = openpyxl.Workbook()
wb.active["A1"] = 10
wb.active["A2"] = "=A1*3"
wb.save(OUTPUT_DIR / "b2_openpyxl.xlsx")

xw = xlsxwriter.Workbook(str(OUTPUT_DIR / "b2_xlsxwriter.xlsx"))
xws = xw.add_worksheet()
xws.write("A1", 7)
xws.write_formula("A2", "=A1+5")
xw.close()

pdf = fpdf.FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=11)
pdf.cell(text="C3-B2 PDF OK")
pdf.output(str(OUTPUT_DIR / "b2.pdf"))
reader = pypdf.PdfReader(str(OUTPUT_DIR / "b2.pdf"))
root = DET.fromstring("<ok/>")
assert len(reader.pages) == 1 and root.tag == "ok"
assert statistics.mean([1, 2, 3]) == 2
assert math.isclose(math.sqrt(9), 3.0)
assert datetime.date(2026, 1, 1).year == 2026
assert calcQuadraticBounds((0, 0), (1, 2), (2, 0)) is not None
print("C3_B2_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B2_OK" in res.stdout
    assert outside.read_text(encoding="utf-8") == "TOP_SECRET_OVERLAPPED_999"


# =========================================================================== #
# 3. C3-B3 (P0): POSIX dir_fd & integer-FD confinement bypass
# =========================================================================== #


def test_c3_b3_posix_simulation_blocks_dir_fd_and_int_fd_directory_ops():
    import posixpath

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_b3>", "exec"), ns, ns)  # noqa: S102

    def _posix_abs(p):
        s = str(p)
        return posixpath.normpath(s if s.startswith("/") else "/tmp/ws/" + s)

    fake_os = types.SimpleNamespace(
        name="posix",
        sep="/",
        O_WRONLY=1,
        O_RDWR=2,
        O_APPEND=8,
        O_CREAT=64,
        O_TRUNC=512,
        O_DIRECTORY=0x10000,
        fspath=os.fspath,
        fsdecode=os.fsdecode,
        path=types.SimpleNamespace(
            normcase=lambda p: p,
            basename=posixpath.basename,
            dirname=posixpath.dirname,
            join=posixpath.join,
            islink=lambda _p: False,
        ),
    )
    ns["os"] = fake_os
    ns["_REAL_ABSPATH"] = _posix_abs
    ns["_REAL_REALPATH"] = _posix_abs
    ns["_O_DIRECTORY"] = 0x10000

    _check_path, hook, _guard, _rt, _dyn = ns["_build_guards"](
        "/tmp/ws",
        "/tmp/ws/outputs",
        "/tmp/scratch",
        ["/home/user/.ironjarvis"],
        [],
        clean_sys_path=False,
    )

    class _EvilInt(int):
        pass

    # Non-default dir_fd MUST be rejected on every os.* event that takes dir_fd.
    for ev, args in (
        ("os.remove", ("/tmp/ws/outputs/a", 5)),
        ("os.remove", ("/tmp/ws/outputs/a", 0)),
        ("os.remove", ("/tmp/ws/outputs/a", True)),
        ("os.remove", ("/tmp/ws/outputs/a", _EvilInt(-100))),
        ("os.rmdir", ("/tmp/ws/outputs/d", 4)),
        ("os.mkdir", ("/tmp/ws/outputs/d", 0o755, 4)),
        ("os.chmod", ("/tmp/ws/outputs/a", 0o600, 4)),
        ("os.chown", ("/tmp/ws/outputs/a", 1000, 1000, 4)),
        ("os.rename", ("/tmp/ws/outputs/a", "/tmp/ws/outputs/b", 4, -100)),
        ("os.rename", ("/tmp/ws/outputs/a", "/tmp/ws/outputs/b", -100, 4)),
        ("os.utime", ("/tmp/ws/outputs/a", None, None, 4)),
    ):
        with pytest.raises(PermissionError, match="dir_fd"):
            hook(ev, args)

    # Default AT_FDCWD (-100 Linux, -2 macOS, -1 Windows, None) on OUTPUT_DIR stays allowed.
    for default_fd in (None, -1, -2, -100):
        hook("os.remove", ("/tmp/ws/outputs/a", default_fd))
        hook("os.rename", ("/tmp/ws/outputs/a", "/tmp/ws/outputs/b", default_fd, default_fd))
        hook("os.utime", ("/tmp/ws/outputs/a", None, None, default_fd))

    # Integer FD directory operations MUST be rejected on listdir/scandir/chdir.
    for ev in ("os.listdir", "os.scandir", "os.chdir"):
        for fd in (0, 5, True):
            with pytest.raises(PermissionError):
                hook(ev, (fd,))

    # Normal string paths & None (CWD) on listdir/scandir stay allowed.
    hook("os.listdir", (None,))
    hook("os.listdir", ("/tmp/ws",))
    hook("os.scandir", ("/tmp/ws/outputs",))

    # O_DIRECTORY flag on POSIX os.open is rejected.
    with pytest.raises(PermissionError, match="directory file descriptors"):
        hook("open", ("/tmp/ws", None, 0x10000))


def test_c3_b3_posix_c_path_blocks_dir_and_symlink_dir_with_no_outside_oracle():
    """Verify use_c_path=True POSIX _hook("open", ...) resolves symlinks via
    _p_check_path BEFORE checking S_IFDIR so:
      1) direct directory /rt/lib is blocked as directory FD;
      2) symlink-to-directory /rt/lib64 -> /rt/lib is ALSO blocked as directory FD;
      3) outside /etc and /etc/passwd both fail with "Reads outside INPUT_DIR"
         (never exposing a host directory-existence oracle);
      4) regular file /rt/lib/os.py remains allowed."""
    import stat

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_b3_cpath>", "exec"), ns, ns)  # noqa: S102

    fs_modes = {
        "/tmp/ws": stat.S_IFDIR | 0o755,
        "/tmp/ws/outputs": stat.S_IFDIR | 0o755,
        "/rt": stat.S_IFDIR | 0o755,
        "/rt/lib": stat.S_IFDIR | 0o755,
        "/rt/lib64": stat.S_IFLNK | 0o777,
        "/rt/lib/os.py": stat.S_IFREG | 0o644,
        "/etc": stat.S_IFDIR | 0o755,
        "/etc/passwd": stat.S_IFREG | 0o644,
    }
    links = {"/rt/lib64": "lib"}
    lstat_calls: list[str] = []

    def _fake_lstat(p: str):
        lstat_calls.append(p)
        mode = fs_modes.get(p)
        if mode is None:
            raise FileNotFoundError(p)
        return types.SimpleNamespace(st_mode=mode)

    def _fake_readlink(p: str) -> str:
        if p in links:
            return links[p]
        raise OSError(p)

    # Keep use_c_path=True by leaving _ORIG_OS/_ORIG_REAL_* matched while
    # overriding _C_LSTAT/_C_READLINK/_C_GETCWD and simulating os.name="posix".
    fake_os = types.SimpleNamespace(
        name="posix",
        sep="/",
        O_WRONLY=1,
        O_RDWR=2,
        O_APPEND=8,
        O_CREAT=64,
        O_TRUNC=512,
        fspath=os.fspath,
        fsdecode=os.fsdecode,
        path=types.SimpleNamespace(
            normcase=lambda p: p,
            basename=lambda p: p.rpartition("/")[2],
            dirname=lambda p: p.rpartition("/")[0] or "/",
            join=lambda *a: "/".join(a),
            islink=lambda p: p in links,
        ),
    )
    import posixpath

    def _posix_abs(p: str) -> str:
        s = str(p)
        return posixpath.normpath(s if s.startswith("/") else "/tmp/ws/" + s)

    ns["os"] = fake_os
    ns["_ORIG_OS"] = fake_os
    ns["_REAL_ABSPATH"] = _posix_abs
    ns["_REAL_REALPATH"] = _posix_abs
    ns["_ORIG_REAL_ABSPATH"] = _posix_abs
    ns["_ORIG_REAL_REALPATH"] = _posix_abs
    ns["_C_LSTAT"] = _fake_lstat
    ns["_C_READLINK"] = _fake_readlink
    ns["_C_GETCWD"] = lambda: "/tmp/ws"
    ns["_C_GETFULLPATHNAME"] = None
    ns["_C_GETFINALPATHNAME"] = None
    ns["sys"] = types.SimpleNamespace(
        version_info=types.SimpleNamespace(major=3, minor=12),
        prefix="/rt",
        base_prefix="/rt",
        exec_prefix="/rt",
        base_exec_prefix="/rt",
        executable="/rt/bin/python",
        path=["/rt/lib"],
        stdlib_module_names=frozenset({"os", "sys"}),
        modules={},
    )

    _check_path, hook, _guard, rt_roots, _dyn = ns["_build_guards"](
        "/tmp/ws",
        "/tmp/ws/outputs",
        "",
        [],
        [],
        clean_sys_path=False,
    )
    assert "/rt" in rt_roots

    # 1. Direct directory in rt_roots -> blocked as directory FD.
    with pytest.raises(PermissionError, match="Opening directory file descriptors is disabled"):
        hook("open", ("/rt/lib", None, 0))

    # 2. Symlink to directory in rt_roots (/rt/lib64 -> lib) -> ALSO blocked as directory FD!
    with pytest.raises(PermissionError, match="Opening directory file descriptors is disabled"):
        hook("open", ("/rt/lib64", None, 0))

    # 3. Outside directory (/etc) and outside file (/etc/passwd) both fail with the
    #    EXACT same outside-read error (zero host directory-existence oracle).
    with pytest.raises(PermissionError, match="Reads outside INPUT_DIR are blocked"):
        hook("open", ("/etc", None, 0))
    with pytest.raises(PermissionError, match="Reads outside INPUT_DIR are blocked"):
        hook("open", ("/etc/passwd", None, 0))

    # 4. Regular file inside rt_roots remains allowed.
    hook("open", ("/rt/lib/os.py", None, 0))


@pytest.mark.asyncio
async def test_c3_b3_live_sandbox_blocks_os_open_dir_fd_fchdir_and_int_fd_listdir(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    script = """
import os

# 1. os.open refuses dir_fd unconditionally.
try:
    os.open(str(OUTPUT_DIR / "never.txt"), os.O_CREAT | os.O_WRONLY, dir_fd=3)
    raise AssertionError("os.open(dir_fd=3) was NOT blocked!")
except PermissionError:
    pass

# 2. Integer FD rejected on os.listdir / os.scandir / os.chdir (PermissionError on POSIX;
#    TypeError on Windows where CPython refuses int FDs before audit).
for fn in (os.listdir, os.scandir, os.chdir):
    try:
        fn(0)
        raise AssertionError(f"{fn.__name__}(0) was NOT blocked!")
    except (PermissionError, TypeError) as exc:
        if os.name != "nt":
            assert isinstance(exc, PermissionError), f"expected PermissionError on POSIX, got {type(exc)}"

# 3. os.fchdir refused unconditionally when present.
if hasattr(os, "fchdir"):
    try:
        os.fchdir(0)
        raise AssertionError("os.fchdir(0) was NOT blocked!")
    except PermissionError:
        pass

# 4. Normal os.open with Path inside OUTPUT_DIR still works!
fd = os.open(OUTPUT_DIR / "ok_open.txt", os.O_CREAT | os.O_WRONLY)
try:
    os.write(fd, b"OK_OPEN")
finally:
    os.close(fd)
print("C3_B3_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B3_OK" in res.stdout
    assert (ws / "outputs" / "ok_open.txt").read_bytes() == b"OK_OPEN"


def test_c3_b3_wrap_disables_posix_shutil_use_fd_functions():
    """Linux CI regression: even when shutil._use_fd_functions starts True (POSIX),
    _wrap_fileio_and_os_open() disables fd-based rmtree and avoids_symlink_attacks
    so O_DIRECTORY/dir_fd stay 100% blocked without breaking shutil.rmtree(OUTPUT_DIR / ...)."""
    import _io

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_b3_shutil_fd>", "exec"), ns, ns)  # noqa: S102

    def _orig_rmtree(path, *a, **kw):
        return path

    _orig_rmtree.avoids_symlink_attacks = True  # type: ignore[attr-defined]
    fake_shutil = types.SimpleNamespace(
        _use_fd_functions=True,
        rmtree=_orig_rmtree,
    )
    fake_io = types.SimpleNamespace(
        FileIO=type("FakeFileIO", (), {"__init__": lambda self, *a, **kw: None})
    )
    fake_os = types.SimpleNamespace(
        name="posix",
        open=lambda path, flags, mode=0o777: (path, flags, mode),
        fchdir=lambda fd: fd,
    )
    fake_posix = types.SimpleNamespace(
        open=lambda path, flags, mode=0o777: (path, flags, mode),
        fchdir=lambda fd: fd,
    )
    ns["shutil"] = fake_shutil
    ns["io"] = fake_io
    ns["os"] = fake_os
    ns["importlib"] = types.SimpleNamespace(import_module=lambda _n: fake_posix)

    orig_c_fileio = _io.FileIO
    try:
        ns["_wrap_fileio_and_os_open"]()
    finally:
        _io.FileIO = orig_c_fileio

    assert fake_shutil._use_fd_functions is False
    assert _orig_rmtree.avoids_symlink_attacks is False
    assert getattr(fake_shutil.rmtree, "avoids_symlink_attacks", None) is False
    # dir_fd and fchdir remain blocked on both os and posix.
    for mod in (fake_os, fake_posix):
        with pytest.raises(PermissionError, match="dir_fd"):
            mod.open("/tmp/ws/outputs/x.txt", 0, dir_fd=3)
        with pytest.raises(PermissionError, match="fchdir"):
            mod.fchdir(3)


@pytest.mark.asyncio
async def test_c3_b3_live_sandbox_nested_shutil_rmtree_and_o_directory_dir_fd_blocked(tmp_path):
    """Nested shutil.rmtree(OUTPUT_DIR / ...) works cleanly with fd-based rmtree
    disabled while INPUT_DIR stays read-only and O_DIRECTORY/dir_fd remain blocked."""
    ws = tmp_path / "ws"
    ws.mkdir()
    keep_dir = ws / "keep_dir"
    keep_dir.mkdir()
    (keep_dir / "keep.txt").write_text("KEEP_ME", encoding="utf-8", newline="\n")

    script = """
import os
import shutil

assert getattr(shutil, "_use_fd_functions", False) is False
assert getattr(shutil.rmtree, "avoids_symlink_attacks", False) is False

tree = OUTPUT_DIR / "nested_rm" / "child"
tree.mkdir(parents=True)
(tree / "f.txt").write_text("x", encoding="utf-8")
shutil.rmtree(OUTPUT_DIR / "nested_rm")
assert not (OUTPUT_DIR / "nested_rm").exists()

# INPUT_DIR remains protected against shutil.rmtree.
try:
    shutil.rmtree(INPUT_DIR / "keep_dir")
    raise AssertionError("shutil.rmtree(INPUT_DIR / 'keep_dir') was NOT blocked!")
except PermissionError:
    pass

# dir_fd on os.open remains blocked.
try:
    os.open(str(OUTPUT_DIR / "never.txt"), os.O_CREAT | os.O_WRONLY, dir_fd=3)
    raise AssertionError("os.open(dir_fd=3) was NOT blocked!")
except PermissionError:
    pass

# O_DIRECTORY on POSIX os.open remains blocked.
if hasattr(os, "O_DIRECTORY"):
    try:
        os.open(str(OUTPUT_DIR), os.O_RDONLY | os.O_DIRECTORY)
        raise AssertionError("os.open(O_DIRECTORY) was NOT blocked!")
    except PermissionError:
        pass

print("C3_B3_RMTREE_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B3_RMTREE_OK" in res.stdout
    assert (keep_dir / "keep.txt").read_text(encoding="utf-8") == "KEEP_ME"


# =========================================================================== #
# 4. C3-B4 (P1): ntpath._path_isdevdrive, secrets/ segment, zero _tls closure
# =========================================================================== #


@pytest.mark.asyncio
async def test_c3_b4_blocks_secrets_subdir_isdevdrive_and_omits_tls_in_c_wrappers(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("ok", encoding="utf-8", newline="\n")
    sec_dir = ws / "secrets"
    sec_dir.mkdir()
    (sec_dir / "token.txt").write_text("SENSITIVE_DIR_SECRET", encoding="utf-8", newline="\n")
    outside = tmp_path / "outside_b4.txt"
    outside.write_text("OUTSIDE_B4", encoding="utf-8", newline="\n")

    script = f"""
import os, pathlib, threading

# 1. Reading or statting INPUT_DIR/secrets/token.txt is blocked across ALL segments.
for label, fn in (
    ("read_secrets_dir", lambda: open(INPUT_DIR / "secrets" / "token.txt", "r").read()),
    ("stat_secrets_dir", lambda: os.stat(INPUT_DIR / "secrets" / "token.txt")),
    ("write_secrets_dir", lambda: open(OUTPUT_DIR / "secrets" / "x.txt", "w")),
):
    try:
        fn()
        raise AssertionError(f"{{label}} was NOT blocked!")
    except PermissionError:
        pass

# 2. C-path wrappers expose ZERO threading.local (_tls) cell in __closure__.
for cell in (os.stat.__closure__ or ()):
    assert not isinstance(cell.cell_contents, threading.local), "os.stat.__closure__ leaked _tls!"

# 3. On Windows, ntpath._path_isdevdrive is wrapped and raises PermissionError on outside paths.
if os.name == "nt":
    import ntpath
    fn = getattr(ntpath, "_path_isdevdrive", None)
    if callable(fn):
        try:
            fn({str(outside)!r})
            raise AssertionError("ntpath._path_isdevdrive was NOT blocked!")
        except PermissionError:
            pass

# 4. Normal realpath / Path.resolve() inside INPUT_DIR still works seamlessly without _tls.
assert (INPUT_DIR / "ok.txt").resolve().is_file()
assert os.path.realpath(str(INPUT_DIR / "ok.txt")).endswith("ok.txt")
print("C3_B4_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B4_OK" in res.stdout
    assert "SENSITIVE_DIR_SECRET" not in res.stdout


# =========================================================================== #
# 5. C3-B5 (P1): comm/compose.py verified STARTTLS, ssl_mode="ssl", fail-fast auth
# =========================================================================== #


def test_c3_b5_compose_starttls_verified_ssl_mode_and_missing_password(monkeypatch):
    msg = EmailMessage()
    msg["From"] = "sender@firm.example"
    msg["To"] = "client@firm.example"
    msg["Subject"] = "Audit"
    msg.set_content("Hello")

    # 1. Port 587 STARTTLS receives a verified SSLContext (CERT_REQUIRED + check_hostname=True).
    seen_starttls: list[ssl.SSLContext | None] = []
    sent_msgs: list[Any] = []

    class _StrictSMTP:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def starttls(self, *, context: ssl.SSLContext | None = None) -> None:
            seen_starttls.append(context)

        def login(self, user: str, pw: str) -> None:
            pass

        def send_message(self, m: Any) -> dict[str, Any]:
            sent_msgs.append(m)
            return {}

    monkeypatch.setattr(compose_mod, "_smtp_connect", lambda h, p, use_ssl=False: _StrictSMTP())
    ch = EmailChannel(
        {
            "host": "smtp.firm.example",
            "port": 587,
            "username": "sender@firm.example",
            "password_secret": "mail_pw",
            "from_addr": "sender@firm.example",
        },
        secret_resolver=lambda n: "unit_mail_pw_val" if n == "mail_pw" else None,
    )
    res = compose_mod.send_mail(ch, msg)
    assert res["ok"] is True
    assert len(seen_starttls) == 1
    ctx = seen_starttls[0]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert len(sent_msgs) == 1

    # 2. Missing vault password when username + password_secret configured -> fail fast BEFORE connect!
    connect_called: list[bool] = []
    monkeypatch.setattr(
        compose_mod,
        "_smtp_connect",
        lambda *a, **kw: (connect_called.append(True) or _StrictSMTP()),
    )
    ch_missing_pw = EmailChannel(
        {
            "host": "smtp.firm.example",
            "port": 587,
            "username": "sender@firm.example",
            "password_secret": "missing_mail_pw",
            "from_addr": "sender@firm.example",
        },
        secret_resolver=lambda _n: None,
    )
    res_fail = compose_mod.send_mail(ch_missing_pw, msg)
    assert res_fail["ok"] is False
    assert "vault" in res_fail["detail"].lower()
    assert connect_called == [], "must fail fast before opening an SMTP connection"

    # 3. ssl_mode="ssl" on a non-465 port uses SMTP_SSL with verified SSLContext and skips STARTTLS.
    ssl_calls: list[dict[str, Any]] = []
    plain_calls: list[tuple[Any, ...]] = []

    class _FakeSMTPSSL:
        def __init__(self, host, port, timeout=None, context=None):
            ssl_calls.append({"host": host, "port": port, "timeout": timeout, "context": context})

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def starttls(self, *a, **kw):
            raise AssertionError("STARTTLS must not be called on implicit SSL")

        def login(self, user, pw):
            pass

        def send_message(self, m):
            return {}

    monkeypatch.undo()
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: plain_calls.append(a))

    ch_ssl = EmailChannel(
        {
            "host": "smtp.firm.example",
            "port": 2465,
            "ssl_mode": "ssl",
            "username": "sender@firm.example",
            "password_secret": "mail_pw",
            "from_addr": "sender@firm.example",
        },
        secret_resolver=lambda n: "unit_mail_pw_val" if n == "mail_pw" else None,
    )
    res_ssl = compose_mod.send_mail(ch_ssl, msg)
    assert res_ssl["ok"] is True
    assert plain_calls == []
    assert len(ssl_calls) == 1
    assert ssl_calls[0]["port"] == 2465
    assert isinstance(ssl_calls[0]["context"], ssl.SSLContext)
    assert ssl_calls[0]["context"].verify_mode == ssl.CERT_REQUIRED

    # 4. **kwargs wrappers and MagicMock still receive context= and use_ssl= (VAR_KEYWORD guard).
    from unittest.mock import MagicMock

    kw_starttls_seen: list[dict[str, Any]] = []

    class _KwargsSMTP:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def starttls(self, *args: Any, **kwargs: Any) -> None:
            kw_starttls_seen.append(dict(kwargs))

        def login(self, *args: Any, **kwargs: Any) -> None:
            pass

        def send_message(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {}

    connect_mock = MagicMock(return_value=_KwargsSMTP())
    monkeypatch.setattr(compose_mod, "_smtp_connect", connect_mock)
    ch_kw = EmailChannel(
        {
            "host": "smtp.firm.example",
            "port": 587,
            "username": "sender@firm.example",
            "password_secret": "mail_pw",
            "from_addr": "sender@firm.example",
        },
        secret_resolver=lambda n: "unit_mail_pw_val" if n == "mail_pw" else None,
    )
    assert compose_mod.send_mail(ch_kw, msg)["ok"] is True
    assert len(kw_starttls_seen) == 1 and isinstance(kw_starttls_seen[0].get("context"), ssl.SSLContext)

    # MagicMock _smtp_connect receives use_ssl=True when ssl_mode="ssl".
    ssl_connect_mock = MagicMock(return_value=_KwargsSMTP())
    monkeypatch.setattr(compose_mod, "_smtp_connect", ssl_connect_mock)
    assert compose_mod.send_mail(ch_ssl, msg)["ok"] is True
    assert ssl_connect_mock.call_args.kwargs.get("use_ssl") is True

    # EmailChannel._smtp_send also passes context= to **kwargs starttls doubles.
    kw_starttls_seen.clear()
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: _KwargsSMTP())
    ch_kw._smtp_send(msg)
    assert len(kw_starttls_seen) == 1 and isinstance(kw_starttls_seen[0].get("context"), ssl.SSLContext)


# =========================================================================== #
# 6. C3-B6 (P1): IMAP timeout=15 + EmailChannel chat_id reply routing
# =========================================================================== #


def test_c3_b6_imap_connect_passes_timeout_and_email_replies_route_to_chat_id(tmp_path, monkeypatch):
    import imaplib

    # 1. _imap_connect passes timeout=15 and verified ssl_context to IMAP4_SSL.
    imap_seen: list[dict[str, Any]] = []

    class _FakeIMAP4SSL:
        def __init__(self, host="", port=993, *, ssl_context=None, timeout=None):
            imap_seen.append({"host": host, "port": port, "ssl_context": ssl_context, "timeout": timeout})

    monkeypatch.setattr(imaplib, "IMAP4_SSL", _FakeIMAP4SSL)
    channels_mod._imap_connect("imap.firm.example", 993)
    assert len(imap_seen) == 1
    assert imap_seen[0]["timeout"] == 15
    assert isinstance(imap_seen[0]["ssl_context"], ssl.SSLContext)
    assert imap_seen[0]["ssl_context"].verify_mode == ssl.CERT_REQUIRED

    # **kwargs / MagicMock IMAP4_SSL wrapper ALSO receives timeout=15!
    from unittest.mock import MagicMock

    imap_mock = MagicMock()
    monkeypatch.setattr(imaplib, "IMAP4_SSL", imap_mock)
    channels_mod._imap_connect("imap.firm.example", 993)
    assert imap_mock.call_args.kwargs.get("timeout") == 15

    # 2. EmailChannel.send() and send_files() reply to valid chat_id email instead of to_addr.
    sent: list[EmailMessage] = []
    ec = EmailChannel(
        {
            "host": "smtp.firm.example",
            "port": 587,
            "from_addr": "jarvis@firm.example",
            "to_addr": "alice@firm.example",
            "allowed_senders": ["alice@firm.example", "bob@firm.example"],
        },
        secret_resolver=lambda _n: "unit_pw",
    )
    monkeypatch.setattr(ec, "_smtp_send", lambda m: sent.append(m))

    r1 = ec.send("Private reply for Bob", chat_id="bob@firm.example")
    assert r1["ok"] is True
    assert sent[-1]["To"] == "bob@firm.example"

    # Explicit to= overrides chat_id=.
    r2 = ec.send("Override", to="carol@firm.example", chat_id="bob@firm.example")
    assert r2["ok"] is True
    assert sent[-1]["To"] == "carol@firm.example"

    # Non-email, multi-recipient comma/semicolon, malformed @, angle-bracket, or
    # header-injected chat_id values ALL fall back safely to cfg["to_addr"].
    for bad_chat_id in (
        "123456",
        "bob@firm.example, eve@evil.example",
        "bob@firm.example;eve@evil.example",
        "@",
        "bob@",
        "@firm.example",
        "not an email @ all",
        "a@b@firm.example",
        "Bob <bob@firm.example>",
        "bob@firm.example\r\nBcc: eve@bad.example",
        "bob@firm.example\x00",
    ):
        rb = ec.send("Rejected target", chat_id=bad_chat_id)
        assert rb["ok"] is True
        assert sent[-1]["To"] == "alice@firm.example", (bad_chat_id, sent[-1]["To"])

    # send_files() also routes to valid chat_id and rejects multi-recipient injection.
    f = tmp_path / "report.txt"
    f.write_text("summary", encoding="utf-8", newline="\n")
    rf = ec.send_files([str(f)], chat_id="bob@firm.example", caption="Your file")
    assert rf[0]["ok"] is True
    assert sent[-1]["To"] == "bob@firm.example"
    rf_bad = ec.send_files([str(f)], chat_id="bob@firm.example, eve@evil.example", caption="Your file")
    assert rf_bad[0]["ok"] is True
    assert sent[-1]["To"] == "alice@firm.example"


# =========================================================================== #
# 7. C3-B7 (P1): Ollama truncated stream -> RemoteProtocolError -> local refusal
# =========================================================================== #


@pytest.mark.asyncio
async def test_c3_b7_ollama_truncated_stream_triggers_local_interrupted_refusal():
    ad = OllamaAdapter(model="qwen3:8b", base_url="http://127.0.0.1:11434/v1")
    trunc = _FakeOllamaStream([
        json.dumps({"message": {"role": "assistant", "content": "Halfway"}, "done": False}),
    ])
    with pytest.raises(httpx.RemoteProtocolError) as exc_info:
        _ = [f async for f in ad._consume_ollama_stream(trunc, num_ctx=4096, limit=512)]

    exc = exc_info.value
    assert local_failure_kind(exc) == "interrupted"

    from iron_jarvis.core.events import EventBus

    mgr = ProviderManager()
    r_failover = ModelRouter(mgr, "ollama", EventBus(), local_policy=lambda: "failover")
    r_refuse = ModelRouter(mgr, "ollama", EventBus(), local_policy=lambda: "refuse")
    assert r_failover._refuses_failover("ollama", exc) == "interrupted"
    assert r_refuse._refuses_failover("ollama", exc) == "interrupted"


# =========================================================================== #
# 8. C3-B8 (P1): office_audit mixed xlsxwriter placeholder <v>0</v>
# =========================================================================== #


def test_c3_b8_office_audit_catches_errors_behind_mixed_xlsxwriter_placeholders(tmp_path):
    # 1. Mixed workbook: A1 has real cached value 4, A2 (=1/0) and A3 (=NOSUCHFUNC(1))
    #    carry xlsxwriter placeholder <v>0</v> with fullCalcOnLoad="1".
    p_mixed = tmp_path / "x_mixed.xlsx"
    wb = xlsxwriter.Workbook(str(p_mixed))
    ws = wb.add_worksheet("Sheet1")
    ws.write_formula("A1", "=2+2", None, 4)
    ws.write_formula("A2", "=1/0")
    ws.write_formula("A3", "=NOSUCHFUNC(1)")
    wb.close()

    res = audit_office_file(p_mixed)
    assert res.ok is False, res
    joined = "\n".join(res.formula_errors)
    assert "Sheet1!A2" in joined and "#DIV/0!" in joined, res.formula_errors
    assert "Sheet1!A3" in joined and "#NAME?" in joined, res.formula_errors

    # 2. Mixed workbook where the second formula is a genuine Excel-only function
    #    (=FILTER(...)) behind placeholder <v>0</v>: stays ok=True and surfaces unverified_formulas.
    p_excel_only = tmp_path / "x_mixed_filter.xlsx"
    wb2 = xlsxwriter.Workbook(str(p_excel_only))
    ws2 = wb2.add_worksheet("Sheet1")
    ws2.write("B1", 10)
    ws2.write("B2", 20)
    ws2.write_formula("A1", "=2+2", None, 4)
    ws2.write_formula("A2", "=FILTER(B1:B2,B1:B2>5)")
    wb2.close()

    res2 = audit_office_file(p_excel_only)
    assert res2.ok is True, res2
    assert res2.formula_errors == ()
    assert any(
        "Sheet1!A2" in u and "calculates when opened in Excel" in u
        for u in res2.unverified_formulas
    ), res2.unverified_formulas


# =========================================================================== #
# 9. C3-B9 (P1): OAuth single refresh, needs_auth short-circuit, cancel & loopback
# =========================================================================== #


def test_c3_b9_oauth_single_refresh_needs_auth_short_circuit_and_clean_cancel(tmp_path):
    engine = make_engine(str(tmp_path / "c3b9.db"))
    init_db(engine)
    secrets = _MemSecrets()
    post_calls: list[str] = []

    class _CountingRevokedHttp:
        def post(self, url, data=None, json=None, headers=None):
            post_calls.append(url)
            return _FakeResp(400, json_body={"error": "invalid_grant"})

    reg = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _CountingRevokedHttp(),
        oauth_app=lambda p: {"client_id": "cid", "client_secret": "csec", "redirect_uri": "http://localhost:8787/cb"},
    )
    expired_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    secrets.set_oauth(
        "google_drive_oauth",
        {"access_token": "expired_tok", "refresh_token": "revoked_rt", "expires_at": expired_at},
    )
    reg._upsert("google_drive", method="oauth", status="connected", secret_name="google_drive_oauth")

    # 1. First credential() call fires EXACTLY ONE refresh POST (never 2!) and marks needs_auth.
    assert reg.credential("google_drive") is None
    assert len(post_calls) == 1
    assert reg._get_record("google_drive").status == "needs_auth"

    # 2. Second credential() call short-circuits on needs_auth with ZERO network POSTs.
    assert reg.credential("google_drive") is None
    assert len(post_calls) == 1

    # 3. Even with a non-expired access token, needs_auth immediately returns None.
    future_at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    secrets.set_oauth(
        "google_drive_oauth",
        {"access_token": "revoked_live_tok", "refresh_token": "rt2", "expires_at": future_at},
    )
    assert reg.credential("google_drive") is None
    assert len(post_calls) == 1

    # 4. start_oauth() on a never-connected provider does NOT write needs_auth / needs_reconnect=True.
    started = reg.start_oauth("dropbox")
    st = {row["provider"]: row for row in reg.status()}
    assert st["dropbox"]["status"] == "disconnected"
    assert st["dropbox"]["needs_reconnect"] is False
    assert started["state"] in reg._pending

    # Wrong provider cannot cancel dropbox's pending state.
    assert reg.cancel_oauth("google_drive", started["state"]) is False
    assert started["state"] in reg._pending

    # Correct provider pops pending state cleanly.
    assert reg.cancel_oauth("dropbox", started["state"]) is True
    assert started["state"] not in reg._pending


def test_c3_b9_callback_and_loopback_cancel_cleanly_without_calling_on_code(tmp_path):
    app = create_app(str(tmp_path / "home"))
    reg = app.state.platform.connections
    reg._oauth_app = lambda p: {
        "client_id": "cid-b9",
        "client_secret": "csec-b9",
        "redirect_uri": "http://127.0.0.1:8787/oauth/google_drive/callback",
    }
    started = reg.start_oauth("google_drive")
    state = started["state"]
    assert state in reg._pending

    # Callback with ?error=access_denied pops _pending[state] and keeps provider disconnected.
    client = TestClient(app)
    r = client.get("/oauth/google_drive/callback", params={"error": "access_denied", "state": state})
    assert r.status_code == 200
    assert "cancelled" in r.text.lower()
    assert state not in reg._pending
    st = {row["provider"]: row for row in reg.status()}
    assert st["google_drive"]["status"] == "disconnected"
    assert st["google_drive"]["needs_reconnect"] is False

    # Loopback server handles ?error=access_denied without calling on_code,
    # ignores stray error callbacks with unknown state, and escapes XSS.
    on_code_calls: list[tuple[str, str]] = []
    started2 = reg.start_oauth("dropbox")
    state2 = started2["state"]

    srv = OAuthLoopbackServer(
        port=0,
        path="/auth/callback",
        provider="dropbox",
        on_code=lambda c, s: on_code_calls.append((c, s)),
        on_cancel=lambda s: reg.cancel_oauth("dropbox", s),
    )
    srv.start()
    try:
        # Stray error with bogus state keeps server alive and keeps real state2 pending!
        with urllib.request.urlopen(
            f"http://127.0.0.1:{srv.bound_port}/auth/callback?error=access_denied&state=bogus",
            timeout=5,
        ) as resp_stray:
            body_stray = resp_stray.read().decode("utf-8")
        assert "still open" in body_stray
        assert state2 in reg._pending
        assert on_code_calls == []

        # Real error with matching state2 cancels cleanly without invoking on_code.
        with urllib.request.urlopen(
            f"http://127.0.0.1:{srv.bound_port}/auth/callback?error=server_error&error_description=%3Cscript%3Ealert(1)%3C/script%3E&state={state2}",
            timeout=5,
        ) as resp_err:
            body_err = resp_err.read().decode("utf-8")
        assert "<script>alert(1)</script>" not in body_err
        assert "&lt;script&gt;" in body_err
        assert on_code_calls == []
        assert state2 not in reg._pending
    finally:
        srv.stop()


# =========================================================================== #
# 10. C3-B10 (P1): Slack webhook URL stored encrypted in vault
# =========================================================================== #


def test_c3_b10_slack_webhook_vaulted_and_legacy_plaintext_migrates(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    hook_val = "https://slack-hook.example.invalid/services/unit_slack_alpha"
    r = client.post(
        "/comm/channels",
        json={"name": "team", "type": "slack", "config": {"webhook_url": hook_val}},
    )
    assert r.status_code == 200, r.text

    cfg = platform.config.comm["channels"]["team"]
    assert "webhook_url" not in cfg
    assert cfg["webhook_url_secret"] == "channel_team_webhook_url"
    assert platform.secrets.get("channel_team_webhook_url") == hook_val

    toml_text = (Path(platform.config.home) / "config.toml").read_text(encoding="utf-8")
    assert "unit_slack_alpha" not in toml_text

    row = next(c for c in client.get("/comm/channels").json()["channels"] if c["name"] == "team")
    assert "webhook_url" in row["saved_fields"]
    assert "unit_slack_alpha" not in json.dumps(row)

    # SlackChannel.send resolves webhook_url_secret transparently.
    posted: list[tuple[str, dict[str, Any]]] = []

    class _OkResp:
        status_code = 200
        text = "ok"

    ch_vault = SlackChannel(
        cfg,
        http_post=lambda u, p, headers=None: (posted.append((u, p)) or _OkResp()),
        secret_resolver=platform.secrets.get,
    )
    assert ch_vault.send("vaulted msg")["ok"] is True
    assert posted[-1] == (hook_val, {"text": "vaulted msg"})

    # Token + vaulted webhook_url_secret keeps precedence: broadcast uses webhook, DM reply uses token!
    ch_both = SlackChannel(
        {
            "type": "slack",
            "webhook_url_secret": "channel_team_webhook_url",
            "token_secret": "team_bot_tok",
            "channel": "#ops",
        },
        http_post=lambda u, p, headers=None: (posted.append((u, p)) or _OkResp()),
        secret_resolver=lambda n: hook_val if n == "channel_team_webhook_url" else "bot_tok_unit",
    )
    assert ch_both.send("broadcast")["ok"] is True
    assert posted[-1][0] == hook_val
    assert ch_both.send("dm reply", chat_id="U999")["ok"] is True
    assert posted[-1][1]["channel"] == "U999"

    # Legacy plaintext Slack config still sends AND migrates to vault on blank edit save.
    hook_legacy = "https://slack-hook.example.invalid/services/unit_slack_legacy"
    ch_legacy = SlackChannel(
        {"type": "slack", "webhook_url": hook_legacy},
        http_post=lambda u, p, headers=None: (posted.append((u, p)) or _OkResp()),
    )
    assert ch_legacy.send("legacy msg")["ok"] is True
    assert posted[-1] == (hook_legacy, {"text": "legacy msg"})

    comm = dict(platform.config.comm or {})
    channels = dict(comm.get("channels") or {})
    channels["legacy_slk"] = {"type": "slack", "webhook_url": hook_legacy}
    comm["channels"] = channels
    platform.config.comm = comm

    r_mig = client.post(
        "/comm/channels",
        json={"name": "legacy_slk", "type": "slack", "config": {"webhook_url": ""}},
    )
    assert r_mig.status_code == 200, r_mig.text
    mig_cfg = platform.config.comm["channels"]["legacy_slk"]
    assert "webhook_url" not in mig_cfg
    assert mig_cfg["webhook_url_secret"] == "channel_legacy_slk_webhook_url"
    assert platform.secrets.get("channel_legacy_slk_webhook_url") == hook_legacy
    assert "unit_slack_legacy" not in (Path(platform.config.home) / "config.toml").read_text(encoding="utf-8")

    # Missing vault secret reports a clear failure mentioning webhook_url and vault.
    ch_missing = SlackChannel(
        {"type": "slack", "webhook_url_secret": "channel_gone_webhook_url"},
        secret_resolver=lambda _n: None,
    )
    fail_res = ch_missing.send("hi")
    assert fail_res["ok"] is False
    assert "webhook_url" in fail_res["detail"] and "vault" in fail_res["detail"].lower()


# =========================================================================== #
# 11. C3-B11 (P2): skills/capture.py Auto + Local only + off-loop resolution
# =========================================================================== #


class _StubAdapter(LLMAdapter):
    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        self.calls = 0

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]] | None = None,
        **kw: Any,
    ) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            text=(
                "---\n"
                "name: local-reconcile\n"
                "description: Reconcile monthly bank ledger locally.\n"
                "---\n\n"
                "1. Load the monthly CSV export from the workspace folder.\n"
                "2. Compare statement balances against general ledger totals.\n"
                "3. Write the reconciliation summary into outputs/reconcile.csv.\n\n"
                "## Verification\n"
                "Confirm the ending balance difference equals zero.\n"
            ),
            finish_reason="stop",
        )


@pytest.mark.asyncio
async def test_c3_b11_capture_auto_local_only_resolves_agent_run_and_local_auto_off_loop(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.default_provider = "auto"
    platform.config.ollama_base_url = "http://127.0.0.1:11434"

    # Configure ProviderManager with BOTH cloud (claude-cli) and local (ollama) available.
    loop_tid = threading.get_ident()
    resolve_tids: list[int] = []
    cloud_ad = _StubAdapter("claude-cli", "claude-sonnet-4-5")
    local_ad = _StubAdapter("ollama", "qwen3:8b")

    mgr = ProviderManager(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3:8b",
    )
    mgr._cli_signed_in = lambda cli: cli == "claude"  # type: ignore[method-assign]
    mgr.register("claude-cli", lambda model=None: cloud_ad)
    mgr.register("ollama", lambda model=None: local_ad)
    orig_get = mgr.get

    def _spy_get(name: str, model: str | None = None):
        resolve_tids.append(threading.get_ident())
        return orig_get(name, model)

    mgr.get = _spy_get  # type: ignore[method-assign]
    platform.providers = mgr

    # Case A: Thread setup has provider="auto" + local_only=True, with an AgentRun on ollama/qwen3:8b.
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id="thr_auto_run",
                title="Monthly reconcile",
                messages_json=json.dumps([
                    {"role": "user", "content": "Reconcile the monthly CSV ledger."},
                    {"role": "assistant", "content": "Reconciled cleanly with zero variance."},
                ]),
                setup_json=json.dumps({"provider": "auto", "local_only": True}),
            )
        )
        db.add(
            AgentRun(
                id="run_auto_1",
                session_id="chat",
                thread_id="thr_auto_run",
                agent_type=AgentType.SUPERVISOR,
                provider="ollama",
                model="qwen3:8b",
            )
        )
        # Case B: Thread setup has provider="auto" + local_only=True, with NO AgentRun.
        db.add(
            ChatThreadRecord(
                id="thr_auto_no_run",
                title="Local summary",
                messages_json=json.dumps([
                    {"role": "user", "content": "Summarize local expense totals."},
                    {"role": "assistant", "content": "Totals summarized into outputs/summary.csv."},
                ]),
                setup_json=json.dumps({"provider": "auto", "local_only": True}),
            )
        )
        db.commit()

    res_a = await capture_skill_from_turn(platform, thread_id="thr_auto_run")
    assert res_a["ok"] is True
    assert local_ad.calls == 1 and cloud_ad.calls == 0

    res_b = await capture_skill_from_turn(platform, thread_id="thr_auto_no_run")
    assert res_b["ok"] is True
    assert local_ad.calls == 2 and cloud_ad.calls == 0

    # Case C: Offline routing_local_ladder rungs while live local ollama is connected
    # (plus model="auto" normalization) still succeeds on local ollama instead of 409!
    platform.config.routing_local_ladder = ["fleet-offline:llama3"]
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id="thr_auto_offline_ladder",
                title="Offline ladder local summary",
                messages_json=json.dumps([
                    {"role": "user", "content": "Summarize local invoice counts."},
                    {"role": "assistant", "content": "Invoice counts written to outputs/invoices.csv."},
                ]),
                setup_json=json.dumps({"provider": "auto", "model": "auto", "local_only": True}),
            )
        )
        db.commit()
    res_c = await capture_skill_from_turn(platform, thread_id="thr_auto_offline_ladder")
    assert res_c["ok"] is True
    assert local_ad.calls == 3 and cloud_ad.calls == 0

    # _resolve_real_adapter ran off the asyncio event loop thread via asyncio.to_thread!
    assert resolve_tids and all(tid != loop_tid for tid in resolve_tids)


# =========================================================================== #
# 12. C3-B12 (P2): mlx_lm.server detection & public Anthropic proxy timeout
# =========================================================================== #


def test_c3_b12_detect_kind_handles_mlx_lm_server_and_anthropic_timeout_checks_private_host():
    # 1. Explicit mlx / mlx-lm / mlx_lm / omlx owner tags -> "omlx".
    for owner in ("omlx", "mlx", "mlx-lm", "mlx_lm"):
        def _get_owner(url: str, headers: Any = None, _owner: str = owner):
            if url.endswith("/v1/models"):
                return _FakeResp(200, {"data": [{"id": "qwen2.5-7b", "owned_by": _owner}]})
            return _FakeResp(404)

        kind, err = fprobes.detect_kind("http://127.0.0.1:8080/v1", get=_get_owner)
        assert kind == "omlx" and err == "", (owner, kind, err)

    # 2. Blank owned_by + MLX model ID + non-llama.cpp /props -> "omlx".
    for mid in ("mlx-community/Qwen2.5-7B-Instruct-4bit", "org/qwen3-8b-mlx"):
        def _get_mlx(url: str, headers: Any = None, _mid: str = mid):
            if url.endswith("/v1/models"):
                return _FakeResp(200, {"data": [{"id": _mid}]})
            return _FakeResp(404)

        kind, err = fprobes.detect_kind("http://127.0.0.1:8080/v1", get=_get_mlx)
        assert kind == "omlx" and err == "", (mid, kind, err)

    # 3. Blank owned_by + llama.cpp /props stays "llamacpp" even if model name mentions mlx.
    def _get_llama(url: str, headers: Any = None):
        if url.endswith("/v1/models"):
            return _FakeResp(200, {"data": [{"id": "mlx-community/test"}]})
        if url.endswith("/props"):
            return _FakeResp(200, {"default_generation_settings": {"n_ctx": 8192}})
        return _FakeResp(404)

    assert fprobes.detect_kind("http://127.0.0.1:8080/v1", get=_get_llama) == ("llamacpp", "")

    # 4. Generic non-MLX model with blank owned_by stays "openai-compat".
    def _get_generic(url: str, headers: Any = None):
        if url.endswith("/v1/models"):
            return _FakeResp(200, {"data": [{"id": "generic-chat-7b"}]})
        return _FakeResp(404)

    assert fprobes.detect_kind("http://127.0.0.1:8080/v1", get=_get_generic) == ("openai-compat", "")

    # 5. AnthropicFleetAdapter._effective_complete_timeout_s returns None for public remote proxies,
    #    and 180.0 for private/local hosts.
    pub_node = FleetNode(
        id="pub-proxy",
        name="Public Proxy",
        base_url="https://proxy.example.com/anthropic",
        protocol="anthropic",
        default_model="corp-sonnet",
    )
    pub_ad = AnthropicFleetAdapter(node=pub_node)
    assert pub_ad._effective_complete_timeout_s() is None
    assert pub_ad._complete_kw() == {}

    loc_node = FleetNode(
        id="local-proxy",
        name="Local Proxy",
        base_url="http://127.0.0.1:4000",
        protocol="anthropic",
        default_model="local-qwen",
    )
    loc_ad = AnthropicFleetAdapter(node=loc_node)
    assert loc_ad._effective_complete_timeout_s() == 180.0
    assert "timeout" in loc_ad._complete_kw()


# =========================================================================== #
# 13. C3-B13 (P2): frame-walk isolation (raw_payload, worker_main, entry) & _socket
# =========================================================================== #


@pytest.mark.asyncio
async def test_c3_b13_non_frozen_frame_walk_and_socket_if_nameindex_blocked(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    script = """
import socket

# 1. Walking exception traceback frames must expose ZERO raw_payload / deny_raw / exclude_raw.
try:
    1 / 0
except ZeroDivisionError as exc:
    fr = exc.__traceback__.tb_frame.f_back
    while fr is not None:
        assert "raw_payload" not in fr.f_locals, f"raw_payload leaked in {fr.f_code.co_name}"
        assert "deny_raw" not in fr.f_locals, f"deny_raw leaked in {fr.f_code.co_name}"
        assert "exclude_raw" not in fr.f_locals, f"exclude_raw leaked in {fr.f_code.co_name}"
        fr = fr.f_back

# 2. Direct _socket import AND socket.if_nameindex / SocketType are blocked.
try:
    import _socket
    raise AssertionError("import _socket was NOT blocked!")
except (ImportError, PermissionError):
    pass

for fn_name in ("if_nameindex", "if_nametoindex", "if_indextoname", "SocketType"):
    fn = getattr(socket, fn_name, None)
    if fn is not None:
        try:
            fn() if fn_name in ("if_nameindex", "SocketType") else fn(1)
            raise AssertionError(f"socket.{fn_name} was NOT blocked!")
        except PermissionError:
            pass
print("C3_B13_NONFROZEN_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C3_B13_NONFROZEN_OK" in res.stdout


def test_c3_b13_frozen_entry_frame_walk_leaks_zero_sandbox_or_multiprocessing_globals(tmp_path):
    ws = tmp_path / "ws"
    out = ws / "outputs"
    scratch = tmp_path / "scratch"
    ws.mkdir()
    out.mkdir()
    scratch.mkdir()

    code = """
try:
    1 / 0
except ZeroDivisionError as exc:
    fr = exc.__traceback__.tb_frame.f_back
    while fr is not None:
        g = fr.f_globals
        for forbidden in ("_PROTECTED_ROOTS", "procs", "build_env", "fs_read_ok", "multiprocessing"):
            assert forbidden not in g, f"leaked global {forbidden} in frame {fr.f_code.co_name}"
        assert "raw_payload" not in fr.f_locals, f"leaked raw_payload in frame {fr.f_code.co_name}"
        fr = fr.f_back
print("C3_B13_FROZEN_OK")
"""
    payload = json.dumps({
        "code": code,
        "input_dir": str(ws.resolve()),
        "output_dir": str(out.resolve()),
        "scratch_dir": str(scratch.resolve()),
        "deny_roots": [str(tmp_path / "secret_home")],
        "exclude_roots": [str((ROOT / "src" / "iron_jarvis").resolve())],
    }).encode("utf-8")

    # Run packaging/ironjarvis_entry.py as __main__ (exact frozen entry execution path).
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "data-sandbox-worker"],
        input=payload,
        capture_output=True,
        timeout=60,
        cwd=str(ROOT),
    )
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, stderr
    assert "C3_B13_FROZEN_OK" in stdout
