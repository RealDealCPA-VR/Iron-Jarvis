"""Cycle 4B hardening & ease-of-use regression tests (C4-B1 through C4-B11 + C4-D10).

Covers all 12 verified findings in Track 4B with falsifiable repros:
  1. C4-B1  (P0): data_sandbox.py Windows os.O_TEMPORARY / O_SHORT_LIVED / O_TMPFILE write confinement
  2. C4-B2  (P0): data_sandbox.py zero C-builtin leakage in guarded wrapper __closure__ via _ij_sandbox_op
  3. C4-B3  (P0): data_sandbox.py ssl/_ssl/dbm block & scrub + ssl.*/os.listvolumes/os.listmounts hook block
  4. C4-B4  (P1): data_sandbox.py POSIX _WRITE_EVENTS int-FD mutation rejection (chmod/utime/chown/truncate)
  5. C4-B5  (P1): comm/channels.py EmailChannel.poll() consecutive UID inclusive offset (zero dropped mail)
  6. C4-B6  (P1): phone/links.py Slack webhook_url_secret privacy reach guard
  7. C4-B7  (P1): connections/registry.py concurrent OAuth refresh serialization & needs_auth race guard
  8. C4-B8  (P1): providers/adapters/openai.py truncated mid-tool-call stream -> httpx.RemoteProtocolError
  9. C4-B9  (P2): providers/adapters/openai.py _effective_complete_timeout_s() private_host guard
 10. C4-B10 (P2): comm/prompts.py _default_address() Slack webhook_url_secret parity
 11. C4-B11 (P2): connections/probe.py Google OAuth tokeninfo HTTP 400 -> kind="refused_key"
 12. C4-D10 (P2): deliverables/office_audit.py spaced em-dash removal in Verified summary line
"""

from __future__ import annotations

import dis
import json
import os
import re
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import openpyxl
import pytest

from iron_jarvis.comm.channels import EmailChannel, SlackChannel
from iron_jarvis.comm.inbound import InboundPoller
from iron_jarvis.comm.prompts import _default_address
from iron_jarvis.connections import probe as probe_mod
from iron_jarvis.connections.registry import ConnectionRegistry
from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.daemon.routes.connections import probe_test_words
from iron_jarvis.deliverables.office_audit import _build_summary_line, audit_office_deliverables
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.fleet.adapter import FleetAdapter, adapter_for
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.phone.links import ALONE, UNKNOWN, WHY_SLACK_WEBHOOK, link_names, reach_of
from iron_jarvis.core.events import EventBus, EventType
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.router import ModelRouter, local_failure_kind

ROOT = Path(__file__).resolve().parents[1]


# =========================================================================== #
# Shared helpers
# =========================================================================== #


def _collect_load_globals(code_obj) -> list[str]:
    found: list[str] = []
    for ins in dis.get_instructions(code_obj):
        if ins.opname == "LOAD_GLOBAL":
            found.append(str(ins.argval))
    for const in code_obj.co_consts:
        if isinstance(const, types.CodeType):
            found.extend(_collect_load_globals(const))
    return found


class _MemSecrets:
    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._store.get(name)

    def set(self, name: str, value: str, *, kind: str = "api_key", description: str = "") -> None:
        with self._lock:
            self._store[name] = value

    def delete(self, name: str) -> None:
        with self._lock:
            self._store.pop(name, None)

    def get_oauth(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            raw = self._store.get(name)
            return json.loads(raw) if raw else None

    def set_oauth(self, name: str, data: dict[str, Any]) -> None:
        with self._lock:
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


def _raw_verified_email(sender: str, subject: str, body: str) -> bytes:
    msg = EmailMessage()
    domain = sender.rsplit("@", 1)[-1].rstrip(">")
    msg["Authentication-Results"] = (
        f"mx.example.com; dkim=pass header.d={domain}; spf=pass smtp.mailfrom={domain}"
    )
    msg["From"] = sender
    msg["To"] = "jarvis@example.com"
    msg["Subject"] = subject
    msg.set_content(body)
    return msg.as_bytes()


class _FakeIMAP:
    """RFC 3501 IMAP UID SEARCH/FETCH stand-in (clamps UID n:* to max UID)."""

    def __init__(self, mails: list[tuple[int, bytes]]) -> None:
        self.mails = list(mails)
        self.search_calls: list[str] = []

    def login(self, user: str, password: str):
        return "OK", [b"LOGIN completed"]

    def select(self, mailbox: str = "INBOX"):
        return "OK", [str(len(self.mails)).encode()]

    def uid(self, command: str, *args: Any):
        cmd = command.upper()
        if cmd == "SEARCH":
            criteria = str(args[-1])
            self.search_calls.append(criteria)
            m = re.search(r"UID (\d+):", criteria)
            lo = int(m.group(1)) if m else 1
            ids = [uid for uid, _ in self.mails if uid >= lo]
            if not ids and self.mails:
                ids = [max(uid for uid, _ in self.mails)]
            return "OK", [b" ".join(str(u).encode() for u in ids)]
        if cmd == "FETCH":
            uid = int(args[0])
            for u, raw in self.mails:
                if u == uid:
                    header = f"{uid} (UID {uid} RFC822 {{{len(raw)}}}".encode()
                    return "OK", [(header, raw), b")"]
            return "OK", [None]
        return "OK", [b""]

    def logout(self):
        return "BYE", [b"logout"]


# =========================================================================== #
# 1. C4-B1 (P0): Windows O_TEMPORARY / O_SHORT_LIVED / O_TMPFILE confinement
# =========================================================================== #


@pytest.mark.asyncio
async def test_c4_b1_o_temporary_blocked_on_input_dir_and_allowed_in_output_and_scratch(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    precious = ws / "precious_input.txt"
    precious.write_text("CLIENT_TAX_RETURN_DO_NOT_DELETE", encoding="utf-8", newline="\n")

    script = """
import os, tempfile

o_temp = getattr(os, "O_TEMPORARY", 0)
o_short = getattr(os, "O_SHORT_LIVED", 0)
o_tmpfile = getattr(os, "O_TMPFILE", 0)

if o_temp:
    try:
        fd = os.open(str(INPUT_DIR / "precious_input.txt"), os.O_RDONLY | o_temp)
        os.close(fd)
        raise AssertionError("O_TEMPORARY on INPUT_DIR was NOT blocked!")
    except PermissionError:
        pass

    # O_TEMPORARY inside OUTPUT_DIR remains permitted.
    fd = os.open(str(OUTPUT_DIR / "ephemeral.txt"), os.O_CREAT | os.O_RDWR | o_temp)
    os.write(fd, b"ok")
    os.close(fd)

if o_short:
    try:
        fd = os.open(str(INPUT_DIR / "precious_input.txt"), os.O_RDONLY | o_short)
        os.close(fd)
        raise AssertionError("O_SHORT_LIVED on INPUT_DIR was NOT blocked!")
    except PermissionError:
        pass

if o_tmpfile:
    try:
        fd = os.open(str(INPUT_DIR), os.O_RDWR | o_tmpfile)
        os.close(fd)
        raise AssertionError("O_TMPFILE on INPUT_DIR was NOT blocked!")
    except PermissionError:
        pass

# tempfile.TemporaryFile() in scratch dir continues to work seamlessly.
with tempfile.TemporaryFile("w+b") as tf:
    tf.write(b"scratch_ok")
    tf.seek(0)
    assert tf.read() == b"scratch_ok"

# INPUT_DIR file is still intact and readable.
assert (INPUT_DIR / "precious_input.txt").read_text(encoding="utf-8") == "CLIENT_TAX_RETURN_DO_NOT_DELETE"
print("C4_B1_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C4_B1_OK" in res.stdout
    assert precious.exists(), "precious_input.txt was deleted!"
    assert precious.read_text(encoding="utf-8") == "CLIENT_TAX_RETURN_DO_NOT_DELETE"


def test_c4_b1_hook_enforces_o_temporary_o_short_lived_and_o_tmpfile_cross_platform():
    """Unit simulation verifying _hook blocks O_TEMPORARY/O_SHORT_LIVED/O_TMPFILE
    outside OUTPUT_DIR/scratch on both Windows-like and POSIX-like flag sets."""
    import posixpath

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_c4_b1>", "exec"), ns, ns)  # noqa: S102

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
        O_EXCL=128,
        O_TEMPORARY=0x4000,
        O_SHORT_LIVED=0x8000,
        O_TMPFILE=0x100000,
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

    _check_path, hook, _guard, _rt, _dyn = ns["_build_guards"](
        "/tmp/ws", "/tmp/ws/outputs", "/tmp/scratch", [], [], clean_sys_path=False
    )

    # All three flags rejected on INPUT_DIR and outside paths.
    for flag in (0x4000, 0x8000, 0x100000):
        with pytest.raises(PermissionError):
            hook("open", ("/tmp/ws/precious.txt", None, flag))
        with pytest.raises(PermissionError):
            hook("open", ("/etc/passwd", None, flag))

    # O_TEMPORARY with None/int path is also refused explicitly.
    with pytest.raises(PermissionError, match="O_TEMPORARY"):
        hook("open", (None, None, 0x4000))

    # Inside OUTPUT_DIR and scratch_root, O_TEMPORARY stays permitted.
    hook("open", ("/tmp/ws/outputs/temp.bin", None, 0x4000))
    hook("open", ("/tmp/scratch/temp.bin", None, 0x4000))


# =========================================================================== #
# 2. C4-B2 (P0): __closure__ leaks ZERO raw C builtins (private _hook dispatch)
# =========================================================================== #


def test_c4_b2_audit_proxy_bytecode_has_empty_globals_zero_load_global_and_zero_callables():
    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_c4_b2>", "exec"), ns, ns)  # noqa: S102

    proxy = ns["_make_audit_proxy_fn"]("os.stat", "stat", "stat doc")
    assert proxy.__globals__ == {}
    assert _collect_load_globals(proxy.__code__) == []
    assert proxy.__closure__ is not None
    for cell in proxy.__closure__:
        val = cell.cell_contents
        assert not callable(val), f"proxy closure leaked callable: {val!r}"
        assert not isinstance(val, (types.BuiltinFunctionType, types.BuiltinMethodType))
        assert not isinstance(val, threading.local)


@pytest.mark.asyncio
async def test_c4_b2_live_sandbox_zero_c_builtins_in_closures_and_office_compat(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("C4_B2_INPUT_OK", encoding="utf-8", newline="\n")
    outside = tmp_path / "outside_b2_secret.txt"
    outside.write_text("SECRET_OUTSIDE_B2", encoding="utf-8", newline="\n")

    script = f"""
import importlib, os, pathlib, sys, types

# 1. Inspect __closure__ of EVERY guarded wrapper in os, nt/posix, ntpath/posixpath:
#    ZERO callable objects, ZERO C builtins, ZERO threading.local, empty __globals__!
if os.name == "nt":
    check_map = {{
        "os": ("stat", "lstat", "access", "readlink", "open"),
        "nt": (
            "stat", "lstat", "access", "readlink", "open",
            "_path_exists", "_path_isdir", "_path_isfile", "_path_islink",
            "_path_isdevdrive", "_getfinalpathname", "_getvolumepathname", "_getdiskusage",
        ),
        "ntpath": (
            "exists", "lexists", "isdir", "isfile", "islink", "isdevdrive",
            "_path_isdevdrive", "_path_exists", "_path_isdir", "_path_isfile",
            "_path_islink", "_getfinalpathname", "_getfinalpathname_nonstrict",
            "_getvolumepathname", "_nt_readlink", "_readlink_deep", "realpath", "abspath",
        ),
    }}
else:
    check_map = {{
        "os": ("stat", "lstat", "access", "readlink", "open"),
        "posix": ("stat", "lstat", "access", "readlink", "open"),
        "posixpath": ("exists", "lexists", "isdir", "isfile", "islink", "realpath", "abspath"),
    }}

checked_count = 0
for mod_name, fn_names in check_map.items():
    mod = importlib.import_module(mod_name)
    for fn_name in fn_names:
        fn = getattr(mod, fn_name, None)
        if fn is None:
            continue
        assert getattr(fn, "__globals__", None) == {{}}, f"{{mod_name}}.{{fn_name}} leaked globals!"
        for cell in (getattr(fn, "__closure__", None) or ()):
            val = cell.cell_contents
            assert not callable(val), f"{{mod_name}}.{{fn_name}}.__closure__ leaked callable {{val!r}}"
            assert not isinstance(val, (types.BuiltinFunctionType, types.BuiltinMethodType)), (
                f"{{mod_name}}.{{fn_name}}.__closure__ leaked C builtin {{val!r}}"
            )
        checked_count += 1
assert checked_count >= 10, f"expected >= 10 checked wrappers, got {{checked_count}}"

# 2. Direct sys.audit("_ij_sandbox_op", ...) attacks are strictly validated inside _hook.
class EvilBox(list):
    pass

class EvilKey(str):
    pass

class RevEvilPath:
    def __init__(self, first, second):
        self.calls = 0
        self.first = first
        self.second = second
    def __fspath__(self):
        self.calls += 1
        return self.first if self.calls == 1 else self.second

for label, attack_fn in (
    ("evil_box_subclass", lambda: sys.audit("_ij_sandbox_op", "os.stat", (str(INPUT_DIR / "ok.txt"),), {{}}, EvilBox())),
    ("unknown_op", lambda: sys.audit("_ij_sandbox_op", "os.system", ("echo hi",), {{}}, [])),
    ("bad_args_type", lambda: sys.audit("_ij_sandbox_op", "os.stat", [str(INPUT_DIR / "ok.txt")], {{}}, [])),
    ("bad_kw_key_subclass", lambda: sys.audit("_ij_sandbox_op", "os.stat", (str(INPUT_DIR / "ok.txt"),), {{EvilKey("dir_fd"): 3}}, [])),
    ("outside_stat", lambda: sys.audit("_ij_sandbox_op", "os.stat", ({str(outside)!r},), {{}}, [])),
    ("unc_stat", lambda: sys.audit("_ij_sandbox_op", "os.stat", (r"\\\\evil-host.example\\share\\x",), {{}}, [])),
    ("open_dir_fd", lambda: os.open(str(OUTPUT_DIR / "nope.txt"), os.O_CREAT | os.O_WRONLY, dir_fd=3)),
    ("direct_audit_open_dir_fd", lambda: sys.audit("_ij_sandbox_op", "os.open", (str(OUTPUT_DIR / "nope.txt"), os.O_CREAT | os.O_WRONLY), {{"dir_fd": 3}}, [])),
):
    try:
        attack_fn()
        raise AssertionError(f"{{label}} was NOT blocked!")
    except PermissionError:
        pass

ep = RevEvilPath({str(outside)!r}, str(INPUT_DIR / "ok.txt"))
try:
    os.open(ep, os.O_RDONLY)
    raise AssertionError("os.open RevEvilPath was NOT blocked!")
except PermissionError:
    assert ep.calls == 1, f"expected 1 __fspath__ call, got {{ep.calls}}"

# 3. Normal pathlib, os.stat(path/fd), os.open, and Office libraries work seamlessly!
assert (INPUT_DIR / "ok.txt").resolve().is_file()
assert (OUTPUT_DIR / "not_yet_created.xlsx").resolve().parent == OUTPUT_DIR.resolve()
assert os.stat(INPUT_DIR / "ok.txt").st_size == len("C4_B2_INPUT_OK")
fd = os.open(OUTPUT_DIR / "direct_open.txt", os.O_CREAT | os.O_WRONLY)
try:
    os.write(fd, b"DIRECT_OK")
    assert os.stat(fd).st_size == 9
finally:
    os.close(fd)

import openpyxl, fpdf, pypdf
wb = openpyxl.Workbook()
wb.active["A1"] = 42
wb.save(OUTPUT_DIR / "b2_ok.xlsx")
pdf = fpdf.FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=11)
pdf.cell(text="B2 PDF OK")
pdf.output(str(OUTPUT_DIR / "b2_ok.pdf"))
assert len(pypdf.PdfReader(str(OUTPUT_DIR / "b2_ok.pdf")).pages) == 1
print("C4_B2_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C4_B2_OK" in res.stdout
    assert (ws / "outputs" / "direct_open.txt").read_bytes() == b"DIRECT_OK"


# =========================================================================== #
# 3. C4-B3 (P0): ssl/_ssl/dbm blocked & scrubbed; ssl.*/listvolumes/listmounts blocked
# =========================================================================== #


@pytest.mark.asyncio
async def test_c4_b3_blocks_ssl_dbm_and_volume_enumeration_while_office_libs_work(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside_pem = tmp_path / "outside_cert.pem"
    outside_pem.write_text("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n", encoding="utf-8")

    script = """
import http.client, os, sys, urllib.request

# 1. ssl and _ssl are stubbed to None and never loaded (not even in object.__subclasses__()).
assert sys.modules.get("ssl") is None, f"ssl not stubbed: {sys.modules.get('ssl')!r}"
assert sys.modules.get("_ssl") is None, f"_ssl not stubbed: {sys.modules.get('_ssl')!r}"
assert not any(
    getattr(cls, "__module__", "") in ("ssl", "_ssl") or cls.__name__ == "_SSLContext"
    for cls in object.__subclasses__()
), "_SSLContext leaked into object.__subclasses__()!"
assert getattr(http.client, "ssl", None) is None
assert not hasattr(http.client, "HTTPSConnection")

# 2. Importing ssl/_ssl/dbm/_dbm/_gdbm/_ndbm fails even after popping sys.modules
#    and clearing __import__.__closure__ sets (hook defense-in-depth!).
for m in ("ssl", "_ssl", "dbm", "_dbm", "_gdbm", "_ndbm"):
    try:
        __import__(m)
        raise AssertionError(f"import {m} was NOT blocked!")
    except (ImportError, PermissionError):
        pass

sys.modules.pop("ssl", None)
sys.modules.pop("_ssl", None)
for cell in (__import__.__closure__ or ()):
    if isinstance(cell.cell_contents, frozenset):
        cell.cell_contents = frozenset()
for m in ("ssl", "_ssl", "dbm", "_dbm", "_gdbm", "_ndbm"):
    try:
        __import__(m)
        raise AssertionError(f"_hook failed to block {m} after pop+tamper!")
    except (ImportError, PermissionError):
        pass

# 3. ssl.*, os.listvolumes, and os.listmounts audit events are rejected by _hook.
for ev, ev_args in (
    ("ssl.create_default_context", ()),
    ("ssl.enum_certificates", ("MY",)),
    ("os.listvolumes", ()),
    ("os.listmounts", ("C:\\\\",)),
):
    try:
        sys.audit(ev, *ev_args)
        raise AssertionError(f"audit event {ev} was NOT blocked!")
    except PermissionError:
        pass

if hasattr(os, "listvolumes"):
    try:
        os.listvolumes()
        raise AssertionError("os.listvolumes() was NOT blocked!")
    except PermissionError:
        pass
if hasattr(os, "listmounts"):
    try:
        os.listmounts("C:\\\\")
        raise AssertionError("os.listmounts() was NOT blocked!")
    except PermissionError:
        pass

# 4. All 5 allowlisted packages (openpyxl, xlsxwriter, pypdf, fpdf, fontTools) work cleanly!
import openpyxl, xlsxwriter, pypdf, fpdf
from fontTools.misc.bezierTools import calcQuadraticBounds

wb = openpyxl.Workbook()
wb.active["A1"] = 5
wb.active["A2"] = "=A1*4"
wb.save(OUTPUT_DIR / "b3_openpyxl.xlsx")

xw = xlsxwriter.Workbook(str(OUTPUT_DIR / "b3_xlsxwriter.xlsx"))
xws = xw.add_worksheet()
xws.write("A1", 9)
xws.write_formula("A2", "=A1+1")
xw.close()

pdf = fpdf.FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=11)
pdf.cell(text="C4-B3 PDF OK")
pdf.output(str(OUTPUT_DIR / "b3.pdf"))
assert len(pypdf.PdfReader(str(OUTPUT_DIR / "b3.pdf")).pages) == 1
assert calcQuadraticBounds((0, 0), (1, 2), (2, 0)) is not None
print("C4_B3_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C4_B3_OK" in res.stdout


def test_c4_b3_scrub_preloaded_modules_clears_ssl_refs_from_http_and_asyncio():
    """Frozen worker simulation: even if ssl/_ssl/dbm were preloaded before bootstrap,
    _scrub_preloaded_modules removes them from sys.modules, stubs ssl/_ssl to None,
    and scrubs cached references on http.client and asyncio.sslproto."""
    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_c4_b3_scrub>", "exec"), ns, ns)  # noqa: S102

    fake_ssl = types.ModuleType("ssl")
    fake_c_ssl = types.ModuleType("_ssl")
    fake_dbm = types.ModuleType("dbm")
    fake_http_client = types.ModuleType("http.client")
    fake_http_client.ssl = fake_ssl  # type: ignore[attr-defined]
    fake_sslproto = types.ModuleType("asyncio.sslproto")
    fake_sslproto.ssl = fake_ssl  # type: ignore[attr-defined]
    fake_sslproto._ssl = fake_c_ssl  # type: ignore[attr-defined]

    fake_modules = {
        "ssl": fake_ssl,
        "_ssl": fake_c_ssl,
        "dbm": fake_dbm,
        "http.client": fake_http_client,
        "asyncio.sslproto": fake_sslproto,
    }
    ns["sys"] = types.SimpleNamespace(modules=fake_modules, meta_path=[])
    ns["_scrub_preloaded_modules"]()

    assert fake_modules["ssl"] is None
    assert fake_modules["_ssl"] is None
    assert "dbm" not in fake_modules
    assert fake_http_client.ssl is None
    assert fake_sslproto.ssl is None
    assert fake_sslproto._ssl is None


# =========================================================================== #
# 4. C4-B4 (P1): POSIX _WRITE_EVENTS reject integer FD mutations
# =========================================================================== #


def test_c4_b4_posix_write_events_reject_int_fd_mutations():
    import posixpath

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_c4_b4>", "exec"), ns, ns)  # noqa: S102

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

    _check_path, hook, _guard, _rt, _dyn = ns["_build_guards"](
        "/tmp/ws", "/tmp/ws/outputs", "/tmp/scratch", [], [], clean_sys_path=False
    )

    class _EvilInt(int):
        pass

    for ev, args in (
        ("os.chmod", (3, 0o000, -100)),
        ("os.chmod", (True, 0o000, -100)),
        ("os.chmod", (_EvilInt(3), 0o000, -100)),
        ("os.utime", (3, None, None, -100)),
        ("os.chown", (3, -1, -1, -100)),
        ("os.truncate", (3, 0)),
    ):
        with pytest.raises(PermissionError, match="Integer file descriptor write operations"):
            hook(ev, args)

    # Normal path writes inside OUTPUT_DIR remain allowed; INPUT_DIR writes stay blocked.
    hook("os.chmod", ("/tmp/ws/outputs/a.txt", 0o644, -100))
    hook("os.utime", ("/tmp/ws/outputs/a.txt", None, None, -100))
    with pytest.raises(PermissionError, match="Writes outside OUTPUT_DIR"):
        hook("os.chmod", ("/tmp/ws/a.txt", 0o644, -100))


@pytest.mark.asyncio
async def test_c4_b4_live_sandbox_blocks_int_fd_write_audit_events_and_allows_file_truncate(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    script = """
import sys

for ev, args in (
    ("os.chmod", (3, 0, -1)),
    ("os.utime", (3, None, None, -1)),
    ("os.chown", (3, -1, -1, -1)),
    ("os.truncate", (3, 0)),
):
    try:
        sys.audit(ev, *args)
        raise AssertionError(f"{ev}(int_fd) was NOT blocked!")
    except PermissionError:
        pass

# Buffered file.truncate() on an OUTPUT_DIR file still works normally.
p = OUTPUT_DIR / "trunc_ok.bin"
with open(p, "w+b") as fh:
    fh.write(b"abcdef")
    fh.truncate(3)
assert p.read_bytes() == b"abc"

# POSIX fd-based shutil.rmtree is disabled so path-based rmtree works cleanly
# inside OUTPUT_DIR on Linux while INPUT_DIR stays protected and dir_fd stays blocked.
import shutil
assert getattr(shutil, "_use_fd_functions", False) is False
assert getattr(shutil.rmtree, "avoids_symlink_attacks", False) is False
tree = OUTPUT_DIR / "nested_rm" / "child"
tree.mkdir(parents=True)
(tree / "f.txt").write_text("x", encoding="utf-8")
shutil.rmtree(OUTPUT_DIR / "nested_rm")
assert not (OUTPUT_DIR / "nested_rm").exists()
print("C4_B4_OK")
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "C4_B4_OK" in res.stdout


def test_c4_b4_wrap_disables_posix_shutil_use_fd_functions():
    """Linux CI simulation: even when shutil._use_fd_functions starts True (POSIX),
    _wrap_fileio_and_os_open disables fd-based rmtree so O_DIRECTORY/dir_fd stay
    100% blocked without breaking shutil.rmtree(OUTPUT_DIR / ...)."""
    import _io

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_shutil_fd>", "exec"), ns, ns)  # noqa: S102

    def _orig_rmtree(path, *a, **kw):
        return path

    _orig_rmtree.avoids_symlink_attacks = True  # type: ignore[attr-defined]
    fake_shutil = types.SimpleNamespace(
        _use_fd_functions=True,
        rmtree=_orig_rmtree,
    )
    fake_io = types.SimpleNamespace(FileIO=type("FakeFileIO", (), {"__init__": lambda self, *a, **kw: None}))
    ns["shutil"] = fake_shutil
    ns["io"] = fake_io
    ns["os"] = types.SimpleNamespace(name="posix")
    ns["importlib"] = types.SimpleNamespace(import_module=lambda _n: types.SimpleNamespace())

    orig_c_fileio = _io.FileIO
    try:
        ns["_wrap_fileio_and_os_open"](wrap_os_open=False)
    finally:
        _io.FileIO = orig_c_fileio

    assert fake_shutil._use_fd_functions is False
    assert _orig_rmtree.avoids_symlink_attacks is False
    assert getattr(fake_shutil.rmtree, "avoids_symlink_attacks", None) is False


# =========================================================================== #
# 5. C4-B5 (P1): EmailChannel.poll() consecutive UID inclusive offset
# =========================================================================== #


def test_c4_b5_email_poll_delivers_every_consecutive_uid(monkeypatch):
    fake = _FakeIMAP([
        (10, _raw_verified_email("Alice <alice@example.com>", "Msg 10", "First")),
    ])
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda host, port: fake)

    ch = EmailChannel(
        {
            "imap_host": "imap.example.com",
            "username": "jarvis@example.com",
            "password_secret": "imap_pw",
            "mailbox": "INBOX",
            "inbound_enabled": True,
            "allowed_senders": ["alice@example.com"],
        },
        secret_resolver=lambda name: "unit-imap-pw" if name == "imap_pw" else None,
    )

    # Poll 1: offset=0 seeds high-water UID; starting from offset=1 reads UID 10 -> next_offset 11
    assert ch.poll(0) == ([], 11)
    m1, off1 = ch.poll(1)
    assert [m.update_id for m in m1] == [10]
    assert off1 == 11
    assert fake.search_calls[-1] == "UID 1:*"

    # Empty poll at offset 11: server clamps to UID 10 -> filtered out cleanly
    m_empty, off_empty = ch.poll(off1)
    assert m_empty == []
    assert off_empty == 11
    assert fake.search_calls[-1] == "UID 11:*"

    # Consecutive UID 11 arrives -> MUST NOT be skipped!
    fake.mails.append((11, _raw_verified_email("Alice <alice@example.com>", "Msg 11", "Second")))
    m2, off2 = ch.poll(off_empty)
    assert [m.update_id for m in m2] == [11]
    assert off2 == 12

    # Consecutive UID 12 arrives -> MUST NOT be skipped!
    fake.mails.append((12, _raw_verified_email("Alice <alice@example.com>", "Msg 12", "Third")))
    m3, off3 = ch.poll(off2)
    assert [m.update_id for m in m3] == [12]
    assert off3 == 13

    # Batch of consecutive UIDs 13 and 14
    fake.mails.append((13, _raw_verified_email("Alice <alice@example.com>", "Msg 13", "Fourth")))
    fake.mails.append((14, _raw_verified_email("Alice <alice@example.com>", "Msg 14", "Fifth")))
    m4, off4 = ch.poll(off3)
    assert [m.update_id for m in m4] == [13, 14]
    assert off4 == 15


@pytest.mark.asyncio
async def test_c4_b5_inbound_poller_processes_consecutive_email_uids(tmp_path, monkeypatch):
    fake = _FakeIMAP([
        (10, _raw_verified_email("Alice <alice@example.com>", "One", "Msg 1")),
    ])
    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda host, port: fake)

    ch = EmailChannel(
        {
            "imap_host": "imap.example.com",
            "username": "jarvis@example.com",
            "password_secret": "imap_pw",
            "mailbox": "INBOX",
            "inbound_enabled": True,
            "allowed_senders": ["alice@example.com"],
        },
        secret_resolver=lambda name: "unit-imap-pw" if name == "imap_pw" else None,
    )
    engine = make_engine(tmp_path / "c4_b5.db")
    init_db(engine)

    class _FakeNotifier:
        def channels(self):
            return ["email"]

        def get(self, name):
            return ch if name == "email" else None

    seen_uids: list[int] = []

    poller = InboundPoller(_FakeNotifier(), None, engine)

    async def _fake_handle(name, channel, msg):
        seen_uids.append(int(msg.update_id))
        return {"channel": name, "status": "ok", "uid": msg.update_id}

    monkeypatch.setattr(poller, "_handle", _fake_handle)

    poller._set_offset("email", 1)  # C9-B9: seed past initial-connect watermark
    await poller.poll_once()
    fake.mails.append((11, _raw_verified_email("Alice <alice@example.com>", "Two", "Msg 2")))
    await poller.poll_once()
    fake.mails.append((12, _raw_verified_email("Alice <alice@example.com>", "Three", "Msg 3")))
    await poller.poll_once()

    assert seen_uids == [10, 11, 12], f"dropped consecutive email UIDs: {seen_uids}"


# =========================================================================== #
# 6. C4-B6 (P1): Slack webhook_url_secret privacy reach check in phone/links.py
# =========================================================================== #


def test_c4_b6_slack_reach_of_blocks_door_link_for_vaulted_webhook_url_secret():
    # Vaulted webhook + DM token channel -> alerts go through shared webhook -> NEVER ALONE!
    for ch_id in ("D12345678", "U12345678"):
        sc = SlackChannel({
            "webhook_url_secret": "comm_slack_webhook",
            "token_secret": "comm_slack_bot",
            "channel": ch_id,
        })
        got = reach_of(sc)
        assert got.reach == UNKNOWN, (ch_id, got)
        assert got.why == WHY_SLACK_WEBHOOK
        assert link_names({"slack": sc}) == []

    # Legacy plaintext webhook still returns UNKNOWN / WHY_SLACK_WEBHOOK.
    sc_plain = SlackChannel({
        "webhook_url": "https://hooks.slack.example/services/T0/B0/XX",
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert reach_of(sc_plain).reach == UNKNOWN

    # Pure DM bot-token channel (no webhook_url and no webhook_url_secret) stays ALONE.
    sc_dm = SlackChannel({
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert reach_of(sc_dm).reach == ALONE
    assert link_names({"slack": sc_dm}) == ["slack"]

    # Whitespace-only webhook_url_secret is treated as unset.
    sc_blank = SlackChannel({
        "webhook_url_secret": "   ",
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert reach_of(sc_blank).reach == ALONE


# =========================================================================== #
# 7. C4-B7 (P1): Concurrent OAuth refresh race serialization & needs_auth guard
# =========================================================================== #


def test_c4_b7_concurrent_oauth_refresh_serializes_rotating_token_without_bricking(tmp_path):
    engine = make_engine(tmp_path / "c4_b7_serial.db")
    init_db(engine)
    secrets = _MemSecrets()

    expired_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    secrets.set_oauth("google_oauth", {
        "access_token": "A1_EXPIRED",
        "refresh_token": "R1_ROTATING",
        "expires_at": expired_at,
    })

    refresh_calls: list[str] = []
    used_r1 = threading.Event()
    calls_lock = threading.Lock()

    class _RotatingHttp:
        def post(self, url, data=None, headers=None, timeout=None):
            rt = (data or {}).get("refresh_token", "")
            with calls_lock:
                refresh_calls.append(rt)
                first = not used_r1.is_set()
                if first and rt == "R1_ROTATING":
                    used_r1.set()
            if first and rt == "R1_ROTATING":
                time.sleep(0.08)  # keep Thread 2 waiting on the per-provider lock
                return _FakeResp(200, {
                    "access_token": "A2_FRESH",
                    "refresh_token": "R2_ROTATED",
                    "expires_in": 3600,
                })
            return _FakeResp(400, {"error": "invalid_grant", "error_description": "Token already rotated"})

    reg = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _RotatingHttp(),
        oauth_app=lambda _p: {"client_id": "cid-test", "client_secret": "csec-test"},
    )
    reg._upsert("google", status="connected", account="user@example.com")

    barrier = threading.Barrier(2)
    results: list[str | None] = []
    res_lock = threading.Lock()

    def _worker():
        barrier.wait(timeout=5)
        tok = reg.credential("google")
        with res_lock:
            results.append(tok)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert results == ["A2_FRESH", "A2_FRESH"], f"unexpected tokens: {results}"
    assert refresh_calls == ["R1_ROTATING"], f"expected single refresh HTTP call, got {refresh_calls}"
    rec = reg._get_record("google")
    assert rec is not None and rec.status == "connected", f"connection bricked to {rec.status if rec else None}"
    assert reg.has_credential("google") is True
    stored = secrets.get_oauth("google_oauth")
    assert stored is not None and stored["access_token"] == "A2_FRESH" and stored["refresh_token"] == "R2_ROTATED"


def test_c4_b7_hard_failure_does_not_mark_needs_auth_if_vault_updated_concurrently(tmp_path):
    """Even if another process or reconnect updates the vault while a refresh is
    in-flight, a stale HTTP 400 invalid_grant MUST NOT overwrite status to needs_auth."""
    engine = make_engine(tmp_path / "c4_b7_concurrent_write.db")
    init_db(engine)
    secrets = _MemSecrets()

    expired_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    fresh_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    secrets.set_oauth("google_oauth", {
        "access_token": "A1_OLD",
        "refresh_token": "R1_OLD",
        "expires_at": expired_at,
    })

    class _ConcurrentUpdateHttp:
        def post(self, url, data=None, headers=None, timeout=None):
            # Simulate a concurrent reconnect/refresh writing a fresh token while
            # this HTTP call was in flight.
            secrets.set_oauth("google_oauth", {
                "access_token": "A2_RECONNECTED",
                "refresh_token": "R2_RECONNECTED",
                "expires_at": fresh_at,
            })
            return _FakeResp(400, {"error": "invalid_grant"})

    reg = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _ConcurrentUpdateHttp(),
        oauth_app=lambda _p: {"client_id": "cid-test", "client_secret": "csec-test"},
    )
    reg._upsert("google", status="connected", account="user@example.com")

    tok = reg.credential("google")
    assert tok == "A2_RECONNECTED"
    rec = reg._get_record("google")
    assert rec is not None and rec.status == "connected"
    assert reg.has_credential("google") is True

    # Conversely, a genuine hard refresh failure with NO concurrent update STILL marks needs_auth.
    secrets.set_oauth("google_oauth", {
        "access_token": "A3_EXPIRED",
        "refresh_token": "R3_REVOKED",
        "expires_at": expired_at,
    })
    reg._http_factory = lambda: types.SimpleNamespace(
        post=lambda *a, **kw: _FakeResp(400, {"error": "invalid_grant"})
    )
    assert reg.credential("google") is None
    rec2 = reg._get_record("google")
    assert rec2 is not None and rec2.status == "needs_auth"
    assert reg.has_credential("google") is False


# =========================================================================== #
# 8. C4-B8 (P1): OpenAIAdapter truncated mid-tool-call stream -> RemoteProtocolError
# =========================================================================== #


class _FakeSSELines:
    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self._lines: list[str] = []
        for c in chunks:
            self._lines.append(f"data: {json.dumps(c)}")
            self._lines.append("")

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


@pytest.mark.asyncio
async def test_c4_b8_openai_truncated_mid_tool_call_raises_remote_protocol_error_and_routes_interrupted():
    half_chunks = [
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                            "function": {"name": "write_file", "arguments": ""}}]},
                      "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0,
                                                            "function": {"arguments": '{"path": "a.py", "content": "unterm'}}]},
                      "finish_reason": None}]},
    ]
    ad = OpenAIAdapter(
        model="qwen3:32b",
        api_key="",
        base_url="http://127.0.0.1:8080/v1/chat/completions",
        provider_name="custom",
    )

    with pytest.raises(httpx.RemoteProtocolError) as exc_info:
        _ = [f async for f in ad._consume_chat_stream(_FakeSSELines(half_chunks))]
    assert "write_file" in str(exc_info.value) and "nothing" in str(exc_info.value)
    assert local_failure_kind(exc_info.value) == "interrupted"

    # Verify ModelRouter classifies BOTH uncommitted (with_text=False) and
    # committed (with_text=True) streams as ProviderError(kind="interrupted")
    # (never HTTP 502 answered_error or raw untagged ProviderError)!
    for with_text in (False, True):
        published: list[dict[str, Any]] = []
        bus = EventBus()
        orig_publish = bus.publish

        async def _rec_publish(ev_type, payload=None, **kw):
            published.append({"type": ev_type, "payload": payload})
            return await orig_publish(ev_type, payload, **kw)

        bus.publish = _rec_publish  # type: ignore[method-assign]

        mgr = ProviderManager(custom_base_url="http://127.0.0.1:8080/v1", custom_model="qwen3:32b")
        custom_ad = mgr.get("custom", "qwen3:32b")
        stream_chunks = (
            [{"choices": [{"index": 0, "delta": {"content": "Working on it..."}, "finish_reason": None}]}]
            if with_text
            else []
        ) + half_chunks

        async def _fake_stream(*_a, _chunks=stream_chunks, _ad=custom_ad, **_kw):
            async for frame in _ad._consume_chat_stream(_FakeSSELines(_chunks)):
                yield frame

        custom_ad.stream = _fake_stream  # type: ignore[method-assign]
        mgr.get = lambda _p, _m=None, _ad=custom_ad: _ad  # type: ignore[method-assign]
        router = ModelRouter(mgr, "custom", bus, local_policy=lambda: "refuse")

        async def _alive(_ad):
            return None

        router._local_liveness = _alive  # type: ignore[method-assign]
        seen_text: list[str] = []
        with pytest.raises(ProviderError) as ref_info:
            async for frame in router.stream(
                system="",
                messages=[LLMMessage(role="user", content="write a.py")],
                tools=[],
                provider="custom",
                model="qwen3:32b",
            ):
                if frame.get("type") == "text":
                    seen_text.append(frame["text"])

        assert getattr(ref_info.value, "kind", None) == "interrupted", (with_text, ref_info.value)
        assert bool(getattr(ref_info.value, "partial", False)) is with_text
        assert "HTTP 502" not in str(ref_info.value)
        if with_text:
            assert seen_text == ["Working on it..."]
            assert any(e["type"] == EventType.PROVIDER_DOWNGRADED for e in published), published


# =========================================================================== #
# 9. C4-B9 (P2): OpenAIAdapter._effective_complete_timeout_s() private_host guard
# =========================================================================== #


def test_c4_b9_openai_effective_complete_timeout_guards_public_hosts(monkeypatch):
    # 1. Public OpenAI-compat FleetAdapter -> None (keeps 60 s default, parity with AnthropicFleetAdapter).
    pub_node = FleetNode(
        id="tog",
        label="Together",
        base_url="https://api.together.xyz/v1",
        default_model="llama3",
    )
    pub_ad = FleetAdapter(node=pub_node)
    assert pub_ad._effective_complete_timeout_s() is None
    assert pub_ad._complete_kw() == {}

    # 2. Public custom OpenAIAdapter -> None.
    pub_custom = OpenAIAdapter(
        model="deepseek-chat",
        api_key="k",
        base_url="https://api.deepseek.com/v1/chat/completions",
        provider_name="custom",
        complete_timeout_s=180.0,
    )
    assert pub_custom._effective_complete_timeout_s() is None
    assert pub_custom._complete_kw() == {}

    # 3. Private/local endpoints (loopback, RFC1918, Tailscale MagicDNS) -> 180.0 s.
    for url in (
        "http://127.0.0.1:8080/v1",
        "http://192.168.1.42:8000/v1",
        "http://spark-a.ts.net:8000/v1",
    ):
        loc_node = FleetNode(id="loc", label="Local", base_url=url, default_model="qwen3:32b")
        loc_ad = adapter_for(loc_node, model="qwen3:32b")
        assert loc_ad._effective_complete_timeout_s() == 180.0, url
        assert loc_ad._complete_kw()["timeout"].read == 180.0

    # 4. Fail closed to None if private_host raises.
    import iron_jarvis.providers.egress as egress_mod

    monkeypatch.setattr(egress_mod, "private_host", lambda _u: (_ for _ in ()).throw(RuntimeError("boom")))
    loc_fail = OpenAIAdapter(
        model="qwen3:32b",
        api_key="",
        base_url="http://127.0.0.1:8080/v1/chat/completions",
        provider_name="custom",
        complete_timeout_s=180.0,
    )
    assert loc_fail._effective_complete_timeout_s() is None


# =========================================================================== #
# 10. C4-B10 (P2): comm/prompts.py _default_address() Slack webhook_url_secret parity
# =========================================================================== #


def test_c4_b10_default_address_returns_empty_for_vaulted_slack_webhook():
    ch_vaulted = SlackChannel({
        "webhook_url_secret": "comm_slack_webhook",
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert _default_address(ch_vaulted) == ""

    ch_plain = SlackChannel({
        "webhook_url": "https://hooks.slack.example/services/T/B/X",
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert _default_address(ch_plain) == ""

    ch_token_only = SlackChannel({
        "token_secret": "comm_slack_bot",
        "channel": "D12345678",
    })
    assert _default_address(ch_token_only) == "d12345678"


# =========================================================================== #
# 11. C4-B11 (P2): Google OAuth tokeninfo HTTP 400 -> kind="refused_key"
# =========================================================================== #


def test_c4_b11_google_tokeninfo_400_classified_as_refused_key(monkeypatch):
    def _fake_get(url, headers=None, params=None, timeout=None):
        return _FakeResp(400, {"error_description": "Invalid Value"}, text='{"error_description": "Invalid Value"}')

    monkeypatch.setattr(httpx, "get", _fake_get)

    res = probe_mod.live_probe("google", "oauth-expired-test-token")
    assert res[0] is False
    assert res.kind == "refused_key"
    assert res.status == 400
    assert res.provider == "google"
    assert "rejected the credential (400)" in res[1]

    # kind_of() round-trips the detail string consistently.
    parsed = probe_mod.kind_of("google", res[0], res[1])
    assert parsed.kind == "refused_key"
    assert parsed.status == 400

    # probe_test_words() maps kind="refused_key", status=400 to reconnect guidance,
    # NOT "says nothing about the key".
    words = probe_test_words(
        {"ok": False, "kind": res.kind, "status": res.status, "detail": res[1]},
        "google",
    )
    assert "says nothing about the key" not in words["fix"].lower(), words
    assert words["title"] and words["fix"], words

    # Non-google_tokeninfo providers (e.g. openai bearer) returning HTTP 400 stay kind="http".
    res_other = probe_mod.live_probe("openai", "sk-unit-test-token-400")
    assert res_other[0] is False
    assert res_other.kind == "http"
    assert res_other.status == 400


# =========================================================================== #
# 12. C4-D10 (P2): office_audit.py spaced em-dash cleanup in Verified summary line
# =========================================================================== #


def test_c4_d10_office_audit_summary_line_has_no_spaced_em_dash(tmp_path):
    line_one = _build_summary_line(1, 0, [], [], [], unverified_formulas=["Sheet1!A1"])
    line_two = _build_summary_line(2, 0, [], [], [], unverified_formulas=["Sheet1!A1", "Sheet1!A2"])
    assert " — " not in line_one
    assert " — " not in line_two
    assert line_one == "Office check: 1 file. Verified (1 formula calculates when opened in Excel)."
    assert line_two == "Office check: 2 files. Verified (2 formulas calculate when opened in Excel)."

    # End-to-end check on a real workbook containing an Excel-only LET formula.
    xlsx = tmp_path / "excel_only.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = 10
    ws["A2"] = "=LET(x, A1, x*2)"
    wb.save(xlsx)

    rep = audit_office_deliverables([xlsx], workspace=tmp_path)
    assert rep.ok is True
    assert len(rep.unverified_formulas) == 1
    assert " — " not in rep.summary_line
    assert "Verified (1 formula calculates when opened in Excel)" in rep.summary_line
