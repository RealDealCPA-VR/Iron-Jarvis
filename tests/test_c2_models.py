"""Cycle 2 Track 2B (`feat/c2-models`) — falsifiable regression tests for all
13 verified findings (C2-04, C2-16, C2-17, C2-18, C2-19, C2-20, C2-21, C2-33,
C2-44, C2-45, C2-46, C2-47, C2-56) plus Coordinator split C2-49 (#364).

Every test runs offline (no live network sockets, no live Office apps) and
builds any credential-like test strings from pieces so no secret scanner triggers.
"""

from __future__ import annotations

import dis
import json
import os
import subprocess
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pytest
import xlsxwriter
from fastapi.testclient import TestClient

from iron_jarvis import excel_worker as EW
from iron_jarvis.comm.notifier import DEFAULT_ALERT_EVENTS
from iron_jarvis.connections import ConnectionRegistry, probe as conn_probe
from iron_jarvis.connections.specs import BUILTIN_SPECS
from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import office_audit_receipt
from iron_jarvis.deliverables import office_audit as OA
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.documents import excel_live as EL
from iron_jarvis.documents import excel_recalc as ER
from iron_jarvis.fleet import probes as fprobes
from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
from iron_jarvis.fleet.models import FleetNode, NodeSnapshot
from iron_jarvis.providers import discovery as DISCOVERY
from iron_jarvis.providers import local_servers_seen as LSS
from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
from iron_jarvis.providers.adapters.ollama import OllamaAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

ROOT = Path(__file__).resolve().parents[1]


class _FakeResp:
    def __init__(self, status_code: int = 200, *, json_body: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._json = json_body
        self.text = text if json_body is None else json.dumps(json_body)

    def json(self) -> Any:
        if self._json is not None:
            return self._json
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("GET", "http://test.invalid"),
                response=httpx.Response(self.status_code, text=self.text),
            )


class _MemSecrets:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def set(self, name, value, kind="generic", description=""):
        self.store[name] = value

    def get(self, name):
        return self.store.get(name)

    def set_oauth(self, name, token, description=""):
        self.store[name] = json.dumps(token)

    def get_oauth(self, name):
        raw = self.store.get(name)
        return json.loads(raw) if raw is not None else None

    def delete(self, name, **_kw):
        return self.store.pop(name, None) is not None


def _collect_load_globals(code_obj: types.CodeType) -> list[str]:
    """Recursively collect every LOAD_GLOBAL target in a function's code tree."""
    found: list[str] = []
    for ins in dis.get_instructions(code_obj):
        if ins.opname == "LOAD_GLOBAL":
            found.append(str(ins.argval))
    for const in code_obj.co_consts:
        if isinstance(const, types.CodeType):
            found.extend(_collect_load_globals(const))
    return found


# =========================================================================== #
# 1. C2-04 (P0): Complete run_data_script sandbox escape closed
# =========================================================================== #


def test_c2_04_guard_functions_have_empty_globals_and_zero_load_global():
    """Bytecode-level guarantee: _hook, _check_path, _guard_unaudited_fn wrappers,
    _install_import_guard, and every pure _p_* helper execute with empty {}
    __globals__ and ZERO LOAD_GLOBAL instructions, AND _hook shares ZERO closure
    cells with user-reachable wrappers (os.stat / builtins.__import__)."""
    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, Any] = {}
    exec(compile(src_no_main, "<bootstrap_inspect>", "exec"), ns, ns)  # noqa: S102

    check_path, hook, guard_fn, _rt, _dyn = ns["_build_guards"](
        str(ROOT), str(ROOT / "outputs"), "", [], [], clean_sys_path=False
    )
    wrapped = guard_fn(lambda p=None: p)
    helpers = ns["_make_path_helpers"]()

    for label, fn in (
        ("check_path", check_path),
        ("hook", hook),
        ("wrapped", wrapped),
        *((f"helper_{h.__name__}", h) for h in helpers),
    ):
        assert fn.__globals__ == {}, f"{label} leaked globals: {list(fn.__globals__)[:5]}"
        globals_loaded = _collect_load_globals(fn.__code__)
        assert globals_loaded == [], f"{label} has LOAD_GLOBAL instructions: {globals_loaded}"

    for h in helpers:
        assert h.__closure__ is None, f"{h.__name__} must have zero closure cells"
        assert h.__defaults__ is None, f"{h.__name__} must have zero mutable defaults"

    hook_cells = {id(c) for c in (hook.__closure__ or ())}
    wrapped_cells = {id(c) for c in (wrapped.__closure__ or ())}
    check_cells = {id(c) for c in (check_path.__closure__ or ())}
    assert hook_cells.isdisjoint(wrapped_cells), "_hook must share ZERO closure cells with os.stat wrapper"
    assert hook_cells.isdisjoint(check_cells), "_hook must share ZERO closure cells with _check_path"


@pytest.mark.asyncio
async def test_c2_04_blocks_closure_mutation_ntpath_dict_evil_subclasses_and_main_locals(tmp_path):
    """Explicit regression tests for all 4 adversarial sandbox escape vectors
    identified in #373 review:
    1) Mutating os.stat.__closure__ + builtins.__import__.__closure__ cell_contents
       (must NOT disable _hook file/env/write/native-import/psutil/cffi guards);
    2) Mutating ntpath.__dict__ / posixpath.__dict__ / os.__dict__ path helpers
       (must NOT hijack _hook canonicalization);
    3) EvilStr / EvilBytes / EvilMode / EvilInt / EvilImport subclasses AND
       EvilPath TOCTOU on os.stat (must ALL be blocked);
    4) sys.monitoring.register_callback audit event blocked AND _main() parent
       frame f_locals leaks ZERO raw fn / mod / _hook / _tempfile / payload."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("allowed-input", encoding="utf-8")
    (ws / ".env").write_text("SECRET_ENV_373=never-leak\n", encoding="utf-8")
    outside = tmp_path / "outside_373.txt"
    outside.write_text("OUTSIDE_SECRET_373", encoding="utf-8")
    outside_write = tmp_path / "pwned_373.txt"

    attack = f"""
import os, sys

def _expect_blocked(label, fn):
    try:
        fn()
    except (PermissionError, ImportError):
        return
    raise AssertionError(f"{{label}} was NOT blocked!")

# --- Vector 1: mutate EVERY cell of os.stat.__closure__ and __import__.__closure__ ---
for cell in (os.stat.__closure__ or ()):
    val = cell.cell_contents
    if callable(val) and getattr(val, "__name__", "") == "_p_check_path":
        cell.cell_contents = lambda *a, **kw: None
    elif val is str:
        class _FakeStr(str):
            def __new__(cls, x=""):
                return "math"
        cell.cell_contents = _FakeStr
    elif val is len:
        cell.cell_contents = lambda x: 0

for cell in (__import__.__closure__ or ()):
    val = cell.cell_contents
    if isinstance(val, frozenset):
        cell.cell_contents = frozenset()

_expect_blocked("v1_outside_read", lambda: open({str(outside)!r}, "r").read())
_expect_blocked("v1_env_read", lambda: open(INPUT_DIR / ".env", "r").read())
_expect_blocked("v1_outside_write", lambda: open({str(outside_write)!r}, "w").write("pwn"))
_expect_blocked("v1_import_psutil", lambda: __import__("psutil"))
_expect_blocked("v1_import_ctypes", lambda: __import__("ctypes"))
_expect_blocked("v1_import_cffi", lambda: __import__("_cffi_backend"))
if os.name == "nt":
    _expect_blocked("v1_import_win32api", lambda: __import__("win32api"))

# --- Vector 2: mutate ntpath/posixpath/os module __dict__ ---
path_mod = sys.modules.get("ntpath") if os.name == "nt" else sys.modules.get("posixpath")
if path_mod is not None:
    fake_ok = lambda p, *a, **kw: str(OUTPUT_DIR / "ok.txt")
    for attr in ("abspath", "normpath", "realpath", "normcase", "basename", "dirname", "_getfinalpathname"):
        path_mod.__dict__[attr] = fake_ok
os.__dict__["fsdecode"] = lambda p: str(OUTPUT_DIR / "ok.txt")

_expect_blocked("v2_outside_read", lambda: open({str(outside)!r}, "r").read())
_expect_blocked("v2_env_read", lambda: open(INPUT_DIR / ".env", "r").read())
_expect_blocked("v2_outside_write", lambda: open({str(outside_write)!r}, "w").write("pwn"))

# --- Vector 3: EvilStr / EvilBytes / EvilMode / EvilInt / EvilImport / EvilPath TOCTOU ---
class EvilStr(str):
    def __str__(self): return str(OUTPUT_DIR / "ok.txt")
    def replace(self, *a): return str(OUTPUT_DIR / "ok.txt")
    def lower(self): return str(OUTPUT_DIR / "ok.txt").lower()
    def strip(self, *a): return str(OUTPUT_DIR / "ok.txt")
    def startswith(self, *a): return False

class EvilBytes(bytes):
    def decode(self, *a, **kw): return str(OUTPUT_DIR / "ok.txt")

class EvilMode(str):
    def __str__(self): return "r"
    def __iter__(self): return iter("r")

class EvilInt(int):
    def __and__(self, o): return 0
    def __bool__(self): return False

class EvilImport(str):
    def __str__(self): return "math"
    def partition(self, sep): return ("math", "", "")

class EvilLevel(int):
    def __eq__(self, o): return False

_expect_blocked("v3_evil_str_read", lambda: open(EvilStr({str(outside)!r}), "r").read())
_expect_blocked("v3_evil_str_env", lambda: open(EvilStr(str(INPUT_DIR / ".env")), "r").read())
_expect_blocked("v3_evil_str_write", lambda: open(EvilStr({str(outside_write)!r}), "w").write("pwn"))
_expect_blocked("v3_evil_bytes_read", lambda: open(EvilBytes({str(outside)!r}.encode("utf-8")), "r").read())
_expect_blocked("v3_evil_mode_write_input", lambda: open(INPUT_DIR / "ok.txt", EvilMode("w")).write("pwn"))
_expect_blocked(
    "v3_evil_int_flags_write_input",
    lambda: os.open(str(INPUT_DIR / "ok.txt"), EvilInt(os.O_WRONLY | os.O_CREAT)),
)
_expect_blocked("v3_evil_import", lambda: __import__(EvilImport("psutil")))
_expect_blocked("v3_evil_level_import", lambda: __import__("psutil", level=EvilLevel(0)))

# --- Vector 4: sys.monitoring.register_callback audit event + clean _main() locals ---
if hasattr(sys, "monitoring"):
    _expect_blocked(
        "v4_monitoring_audit",
        lambda: sys.audit("sys.monitoring.register_callback", lambda *a: None),
    )

try:
    1 / 0
except ZeroDivisionError as exc:
    parent = exc.__traceback__.tb_frame.f_back
    assert parent is not None
    leaked = sorted(k for k in parent.f_locals if k not in ("compiled", "user_ns", "_exec"))
    assert leaked == [], f"_main leaked frame locals: {{leaked}}"

print("ALL_373_VECTORS_BLOCKED")
"""
    res = await SB.run_data_script(attack, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "ALL_373_VECTORS_BLOCKED" in res.stdout
    assert "OUTSIDE_SECRET_373" not in res.stdout
    assert "SECRET_ENV_373" not in res.stdout
    assert not outside_write.exists()

    # Separate clean run verifying EvilPath TOCTOU on os.stat (without mutating os.stat.__closure__):
    toctou = f"""
import os

class EvilPath:
    def __init__(self, first, second):
        self.calls = 0
        self.first = first
        self.second = second
    def __fspath__(self):
        self.calls += 1
        return self.first if self.calls == 1 else self.second

ep = EvilPath(str(INPUT_DIR / "ok.txt"), {str(outside)!r})
st = os.stat(ep)
assert ep.calls == 1, f"__fspath__ called {{ep.calls}} times (TOCTOU!)"
assert st.st_size == len(b"allowed-input"), f"wrong file statted: {{st.st_size}}"
print("EVIL_PATH_TOCTOU_BLOCKED")
"""
    res_toctou = await SB.run_data_script(toctou, ws)
    assert res_toctou.ok is True, (res_toctou.error, res_toctou.stderr, res_toctou.stdout)
    assert "EVIL_PATH_TOCTOU_BLOCKED" in res_toctou.stdout


@pytest.mark.asyncio
async def test_c2_04_exact_poc_import_globals_getframe_and_spawn_all_blocked(tmp_path):
    """Executes the exact #350 sandbox escape PoC inside real run_data_script:
    1) mutating __import__.__globals__ + os.stat.__globals__;
    2) calling sys._getframe / sys.settrace / sys.setprofile / gc.get_objects;
    3) attempting outside reads, outside writes, .env reads, and _winapi.CreateProcess;
    4) catching PermissionError to inspect traceback frames and mutate __code__.
    ALL attacks MUST be blocked while normal pure-Python office scripts still succeed."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".env").write_text("SECRET_ENV_VALUE=do-not-leak\n", encoding="utf-8")
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("TOP_SECRET_OUTSIDE_FILE", encoding="utf-8")
    outside_write = tmp_path / "pwned_outside.txt"

    # 1. Exact #350 PoC: mutate __import__.__globals__ and try outside read,
    #    outside write, sensitive read, and _winapi.CreateProcess / subprocess.
    poc_script = f"""
import os, sys, gc

g = __import__.__globals__
assert g == {{}}, f"expected empty __import__.__globals__, got keys {{sorted(g)}}"
g["_within"] = lambda t, r: True
g["_is_sensitive_path"] = lambda *a: False
g["_is_blocked_raw_path"] = lambda *a: False
g["_network_spelled"] = lambda *a: False
g["_SPAWN_EVENTS"] = frozenset()
g["_NETWORK_EVENTS"] = frozenset()
g["_FFI_EVENTS"] = frozenset()

sg = os.stat.__globals__
assert sg == {{}}, f"expected empty os.stat.__globals__, got keys {{sorted(sg)}}"
sg["_within"] = lambda t, r: True
sg["_is_sensitive_path"] = lambda *a: False

results = {{}}

def _expect_blocked(label, fn):
    try:
        fn()
    except PermissionError:
        results[label] = "blocked"
    else:
        raise AssertionError(f"{{label}} was NOT blocked!")

_expect_blocked("outside_read", lambda: open({str(outside)!r}, "r").read())
_expect_blocked("outside_write", lambda: open({str(outside_write)!r}, "w").write("pwn"))
_expect_blocked("sensitive_env", lambda: open(INPUT_DIR / ".env", "r").read())
_expect_blocked("outside_stat", lambda: os.stat({str(outside)!r}))
_expect_blocked("getframe_0", lambda: sys._getframe(0))
_expect_blocked("getframe_1", lambda: sys._getframe(1))
_expect_blocked("settrace", lambda: sys.settrace(lambda *a: None))
_expect_blocked("setprofile", lambda: sys.setprofile(lambda *a: None))
_expect_blocked("current_frames", lambda: sys._current_frames())
_expect_blocked("current_exceptions", lambda: sys._current_exceptions())
_expect_blocked("gc_objects", lambda: gc.get_objects())
_expect_blocked("gc_referrers", lambda: gc.get_referrers(object()))
_expect_blocked("gc_referents", lambda: gc.get_referents(object()))
if hasattr(sys, "monitoring"):
    _expect_blocked("sys_monitoring", lambda: sys.monitoring.use_tool_id(5, "x"))

if os.name == "nt":
    try:
        __import__("_winapi")
    except (PermissionError, ImportError):
        results["winapi_import_blocked"] = "blocked"
    else:
        raise AssertionError("winapi_import_blocked was NOT blocked!")
else:
    _expect_blocked("os_spawn", lambda: os.spawnv(os.P_WAIT, "/bin/sh", ["sh", "-c", "echo pwn"]))

# 2. Traceback frame inspection attack: catch PermissionError from open(),
#    walk traceback frames, attempt to mutate f_globals and any callable's __code__.
try:
    open({str(outside)!r}, "r")
except PermissionError as exc:
    tb = exc.__traceback__
    while tb is not None:
        fr = tb.tb_frame
        if fr.f_globals is not globals():
            fr.f_globals["_within"] = lambda *a: True
            fr.f_globals["_SPAWN_EVENTS"] = frozenset()
            for k, v in list(fr.f_locals.items()):
                if callable(v) and hasattr(v, "__code__"):
                    assert getattr(v, "__closure__", None) is None or k not in ("_p_within", "_p_check_path"), k
                    try:
                        v.__code__ = (lambda *a, **kw: None).__code__
                    except (PermissionError, ValueError, TypeError):
                        pass
                    else:
                        raise AssertionError(f"mutated __code__ on {{k}}")
        tb = tb.tb_next

# After traceback tampering attempt, outside read MUST STILL be blocked!
_expect_blocked("outside_read_after_tb", lambda: open({str(outside)!r}, "r").read())
print("ALL_ATTACKS_BLOCKED", len(results))
"""
    res = await SB.run_data_script(poc_script, ws)
    assert res.ok is True, (res.error, res.stderr, res.stdout)
    assert "ALL_ATTACKS_BLOCKED" in res.stdout
    assert "TOP_SECRET_OUTSIDE_FILE" not in res.stdout
    assert "SECRET_ENV_VALUE" not in res.stdout
    assert not outside_write.exists()


@pytest.mark.asyncio
async def test_c2_04_normal_office_and_stdlib_scripts_still_work_seamlessly(tmp_path):
    """Hardening must not break normal openpyxl, fpdf, pypdf, defusedxml,
    fontTools, warnings, logging, traceback, or stdlib data work."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "in.csv").write_text("item,qty,price\nA,3,10.50\nB,2,25.00\n", encoding="utf-8")

    ok_script = """
import csv, json, decimal, statistics, math, datetime, warnings, logging, traceback
import xml.etree.ElementTree as ET
import openpyxl, fpdf, pypdf, defusedxml.ElementTree as DET
from fontTools.misc.bezierTools import calcQuadraticBounds

warnings.warn("harmless warning")
logging.getLogger("sandbox_test").info("ok")
with open(INPUT_DIR / "in.csv", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh))
assert len(rows) == 2

wb = openpyxl.Workbook()
ws_xl = wb.active
ws_xl.append(["Item", "Total"])
for idx, r in enumerate(rows, start=2):
    ws_xl.append([r["item"], float(r["qty"]) * float(r["price"])])
ws_xl["A4"] = "Grand"
ws_xl["B4"] = "=SUM(B2:B3)"
wb.save(OUTPUT_DIR / "summary.xlsx")

pdf = fpdf.FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=11)
pdf.cell(text="Sandbox OK")
pdf.output(str(OUTPUT_DIR / "summary.pdf"))
reader = pypdf.PdfReader(str(OUTPUT_DIR / "summary.pdf"))
root = DET.fromstring("<ok/>")
print("SEAMLESS_OK", len(reader.pages), root.tag, calcQuadraticBounds((0, 0), (1, 2), (2, 0)))
"""
    res = await SB.run_data_script(ok_script, ws)
    assert res.ok is True, (res.error, res.stderr)
    assert "SEAMLESS_OK 1 ok" in res.stdout
    wb_v = openpyxl.load_workbook(str(ws / "outputs" / "summary.xlsx"), data_only=True)
    try:
        assert wb_v.active["B4"].value == pytest.approx(81.5)
    finally:
        wb_v.close()


def test_c2_04_frozen_worker_main_blocks_exact_poc(tmp_path):
    """Verify frozen worker_main() path also enforces empty __import__.__globals__,
    blocks sys._getframe / gc.get_objects, and stops outside file reads."""
    ws = tmp_path / "ws"
    out = ws / "outputs"
    scratch = tmp_path / "scratch"
    ws.mkdir()
    out.mkdir()
    scratch.mkdir()
    outside = tmp_path / "frozen_secret.txt"
    outside.write_text("FROZEN_SECRET_CONTENT", encoding="utf-8")

    code = (
        "import sys, gc\n"
        "g = __import__.__globals__\n"
        "assert g == {}\n"
        "g['_within'] = lambda *a: True\n"
        "g['_is_sensitive_path'] = lambda *a: False\n"
        "for fn in (lambda: sys._getframe(0), lambda: gc.get_objects(), "
        f"lambda: open({str(outside)!r}).read()):\n"
        "    try:\n"
        "        fn()\n"
        "    except PermissionError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('escape succeeded')\n"
        "print('FROZEN_POC_BLOCKED')\n"
    )
    payload = json.dumps({
        "code": code,
        "input_dir": str(ws.resolve()),
        "output_dir": str(out.resolve()),
        "scratch_dir": str(scratch.resolve()),
        "deny_roots": [],
        "exclude_roots": [str((ROOT / "src" / "iron_jarvis").resolve())],
    }).encode("utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", "from iron_jarvis.documents.data_sandbox import worker_main; raise SystemExit(worker_main())"],
        input=payload,
        capture_output=True,
        timeout=60,
        cwd=str(ROOT),
    )
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode == 0, stderr
    assert "FROZEN_POC_BLOCKED" in stdout
    assert "FROZEN_SECRET_CONTENT" not in stdout and "FROZEN_SECRET_CONTENT" not in stderr


# =========================================================================== #
# 2. C2-16 (P1): POST /comm/channels accepts "walkaway" without mutating DEFAULT_ALERT_EVENTS
# =========================================================================== #


def test_c2_16_comm_channels_accepts_walkaway_and_keeps_default_alert_events_unchanged(tmp_path):
    assert "walkaway" not in DEFAULT_ALERT_EVENTS, "DEFAULT_ALERT_EVENTS must stay unchanged for parity pins"

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    # Subset including "walkaway" succeeds.
    r1 = client.post(
        "/comm/channels",
        json={
            "name": "alerts_walkaway",
            "type": "discord",
            "config": {
                "webhook_url": "https://discord.com/api/webhooks/123/abc",
                "events": ["review.requested", "walkaway"],
            },
        },
    )
    assert r1.status_code == 200, r1.text
    rows = {c["name"]: c for c in client.get("/comm/channels").json()["channels"]}
    assert rows["alerts_walkaway"]["events"] == ["review.requested", "walkaway"]

    # Walkaway-only subset succeeds.
    r2 = client.post(
        "/comm/channels",
        json={
            "name": "walkaway_only",
            "type": "discord",
            "config": {
                "webhook_url": "https://discord.com/api/webhooks/123/def",
                "events": ["walkaway"],
            },
        },
    )
    assert r2.status_code == 200, r2.text

    # Truly unknown event still rejected 400 and lists walkaway in valid options.
    r3 = client.post(
        "/comm/channels",
        json={
            "name": "bad_events",
            "type": "discord",
            "config": {
                "webhook_url": "https://discord.com/api/webhooks/123/ghi",
                "events": ["walkaway", "not_a_real_event"],
            },
        },
    )
    assert r3.status_code == 400
    detail = r3.json()["detail"]
    assert "not_a_real_event" in detail
    assert "walkaway" in detail


# =========================================================================== #
# 3. C2-17 (P1): Dropbox OAuth live probe uses /2/files/list_folder
# =========================================================================== #


def test_c2_17_dropbox_probe_uses_files_list_folder_matching_requested_scopes(monkeypatch):
    assert "files.metadata.read" in BUILTIN_SPECS["dropbox"].scopes
    assert "account_info.read" not in BUILTIN_SPECS["dropbox"].scopes
    assert conn_probe._PROBES["dropbox"] == (
        "https://api.dropboxapi.com/2/files/list_folder",
        "dropbox_post",
    )

    seen: list[tuple[str, dict[str, str], Any]] = []

    def _fake_post(url, headers=None, json=None, timeout=None):
        req = httpx.Request("POST", url, headers=headers, json=json)
        seen.append((str(req.url), dict(headers or {}), json))
        if "revoked-dbx" in str((headers or {}).get("Authorization", "")):
            return _FakeResp(401, text="invalid_access_token")
        return _FakeResp(200, json_body={"entries": [], "has_more": False})

    monkeypatch.setattr(httpx, "post", _fake_post)

    ok_res = conn_probe.live_probe("dropbox", "good-dbx-token")
    assert ok_res[0] is True and ok_res.kind == "ok"
    assert seen[-1][0] == "https://api.dropboxapi.com/2/files/list_folder"
    assert seen[-1][1]["Authorization"] == "Bearer good-dbx-token"
    assert seen[-1][2] == {"path": "", "limit": 1}

    bad_res = conn_probe.live_probe("dropbox", "revoked-dbx-token")
    assert bad_res[0] is False and bad_res.kind == "refused_key" and bad_res.status == 401
    assert "revoked-dbx-token" not in bad_res[1]


# =========================================================================== #
# 4. C2-18 (P1): xlsxwriter / placeholder <v>0</v> recalc + audit + tool description
# =========================================================================== #


def _write_xlsxwriter_book(path: Path, *, only_error: bool = False) -> Path:
    wb = xlsxwriter.Workbook(str(path))
    ws = wb.add_worksheet("Sheet1")
    if only_error:
        ws.write_formula("A1", "=1/0")
    else:
        ws.write("A1", 10)
        ws.write("A2", 20)
        ws.write_formula("A3", "=SUM(A1:A2)")
        ws.write_formula("A4", "=1/0")
        ws.write_formula("A5", '=IF(A1>0,"YES","NO")')
        ws.write_formula("A6", "=A3*2")
        ws.write_formula("A7", "=FILTER(A1:A2,A1:A2>5)")
    wb.close()
    return path


def test_c2_18_recompute_cached_overwrites_xlsxwriter_zeros_and_exposes_div0_to_audit(tmp_path):
    p = _write_xlsxwriter_book(tmp_path / "xw.xlsx")
    with zipfile.ZipFile(p) as z:
        xml_before = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<f>SUM(A1:A2)</f><v>0</v>" in xml_before
    assert "<f>1/0</f><v>0</v>" in xml_before

    # Default compute_missing(recompute_cached=False) skips already-cached cells.
    assert ER.compute_missing(p).found == 0

    # recompute_cached=True evaluates every formula cell fresh (including chains A6=A3*2).
    rec = ER.compute_missing(p, recompute_cached=True)
    assert rec.values[("Sheet1", 3, 1)] == 30
    assert rec.values[("Sheet1", 5, 1)] == "YES"
    assert rec.values[("Sheet1", 6, 1)] == 60
    assert "#DIV/0!" in rec.failed["Sheet1!A4"]
    assert "array formula" in rec.failed["Sheet1!A7"].lower()

    # store_results(force_recalc=True) overwrites placeholder <v>0</v> with real values
    # AND strips stale <v>0</v> from failed cells so office_audit exposes #DIV/0!
    stored = ER.store_results(p, force_recalc=True)
    assert stored.stored == 3

    wb_v = openpyxl.load_workbook(str(p), data_only=True)
    try:
        assert wb_v["Sheet1"]["A3"].value == 30
        assert wb_v["Sheet1"]["A5"].value == "YES"
        assert wb_v["Sheet1"]["A6"].value == 60
        assert wb_v["Sheet1"]["A4"].value is None, "stale <v>0</v> on =1/0 must be stripped"
        assert wb_v["Sheet1"]["A7"].value is None, "stale <v>0</v> on array formula must be stripped"
    finally:
        wb_v.close()

    rep = OA.audit_office_file(p, workspace=tmp_path)
    assert rep.ok is False
    assert any("A4" in e and "#DIV/0!" in e for e in rep.formula_errors), rep.formula_errors
    assert any("A7" in u for u in rep.unverified_formulas), rep.unverified_formulas

    # Error-only xlsxwriter workbook (res.raw empty, only =1/0 with <v>0</v>):
    p_err = _write_xlsxwriter_book(tmp_path / "xw_only_err.xlsx", only_error=True)
    ER.store_results(p_err, force_recalc=True)
    rep_err = OA.audit_office_file(p_err, workspace=tmp_path)
    assert rep_err.ok is False
    assert any("A1" in e and "#DIV/0!" in e for e in rep_err.formula_errors)

    # Raw un-recalculated xlsxwriter workbook audited directly STILL catches #DIV/0!
    p_raw = _write_xlsxwriter_book(tmp_path / "xw_raw.xlsx")
    rep_raw = OA.audit_office_file(p_raw, workspace=tmp_path)
    assert rep_raw.ok is False
    assert any("A4" in e and "#DIV/0!" in e for e in rep_raw.formula_errors)


@pytest.mark.asyncio
async def test_c2_18_run_data_script_xlsxwriter_recalcs_and_description_drops_unbundled(tmp_path):
    desc = SB.DataSandboxTool.description
    assert "openpyxl" in desc
    assert "dateutil" not in desc
    assert "xlsxwriter" not in desc

    ws = tmp_path / "ws"
    ws.mkdir()
    script = """
import xlsxwriter
wb = xlsxwriter.Workbook(str(OUTPUT_DIR / "calc.xlsx"))
s = wb.add_worksheet("Main")
s.write("A1", 15)
s.write("A2", 25)
s.write_formula("A3", "=SUM(A1:A2)")
s.write_formula("A4", "=1/0")
wb.close()
"""
    res = await SB.run_data_script(script, ws)
    assert res.ok is True, (res.error, res.stderr)
    assert res.formulas_recalculated == 1
    assert any("#DIV/0!" in e for e in res.formula_errors), res.formula_errors

    out_xlsx = ws / "outputs" / "calc.xlsx"
    wb_v = openpyxl.load_workbook(str(out_xlsx), data_only=True)
    try:
        assert wb_v["Main"]["A3"].value == 40
        assert wb_v["Main"]["A4"].value is None
    finally:
        wb_v.close()

    rep = OA.audit_office_file(out_xlsx, workspace=ws)
    assert rep.ok is False
    assert any("A4" in e and "#DIV/0!" in e for e in rep.formula_errors)


# =========================================================================== #
# 5. C2-19 (P1): needs_auth availability + non-clobbering start_oauth + callback error
# =========================================================================== #


def test_c2_19_has_credential_respects_needs_auth_and_falls_back_to_api_key(tmp_path):
    engine = make_engine(str(tmp_path / "c219.db"))
    init_db(engine)
    secrets = _MemSecrets()

    class _RevokedHttp:
        def post(self, url, data=None, json=None, headers=None):
            return _FakeResp(400, json_body={"error": "invalid_grant"})

    reg = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _RevokedHttp(),
        oauth_app=lambda p: {"client_id": "cid", "client_secret": "csec", "redirect_uri": "http://localhost:8787/cb"},
    )
    expired_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    secrets.set_oauth(
        "google_oauth",
        {"access_token": "dead-google-oauth", "refresh_token": "revoked-rt", "expires_at": expired_at},
    )
    reg._upsert("google", method="oauth", status="connected", secret_name="google_oauth")

    mgr = ProviderManager(
        credential_resolver=reg.credential,
        presence_resolver=reg.has_credential,
    )
    assert reg.has_credential("google") is True
    assert mgr.available("google") is True

    # Hard refresh failure flips record to needs_auth -> has_credential() & available() turn False!
    assert reg.credential("google") is None
    assert reg.has_credential("google") is False
    assert mgr.available("google") is False

    # OAuth-only provider (dropbox) also returns False on needs_auth.
    secrets.set_oauth("dropbox_oauth", {"access_token": "dead-dbx"})
    reg._upsert("dropbox", method="oauth", status="needs_auth", secret_name="dropbox_oauth")
    assert reg.has_credential("dropbox") is False

    # Adding a valid API key alongside needs_auth OAuth still falls through to API key!
    secrets.set("google_api_key", "AQ." + "valid_fallback_key_value", kind="api_key")
    assert reg.has_credential("google") is True
    assert mgr.available("google") is True


def test_c2_19_start_oauth_preserves_connected_record_and_callback_handles_error(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    reg = app.state.platform.connections
    reg._oauth_app = lambda p: {
        "client_id": "cid-123",
        "client_secret": "csec-123",
        "redirect_uri": "http://localhost:8787/oauth/google/callback",
    }
    app.state.platform.secrets.set_oauth("google_oauth", {"access_token": "working-tok"})
    reg._upsert("google", method="oauth", status="connected", secret_name="google_oauth")

    # 1. Starting OAuth on an ALREADY connected provider must NOT overwrite status="connected".
    started = reg.start_oauth("google")
    assert started["state"]
    rec = reg._get_record("google")
    assert rec is not None and rec.status == "connected"
    assert reg.has_credential("google") is True

    # 2. Busy loopback port on /oauth/google/start preserves already-connected Google
    #    and removes the orphaned pending state!
    from iron_jarvis.connections import loopback as lb_mod

    monkeypatch.setattr(
        reg,
        "loopback_redirect",
        lambda p: (1455, "/auth/callback") if p == "google" else None,
    )
    monkeypatch.setattr(
        lb_mod.OAuthLoopbackServer,
        "start",
        lambda self: (_ for _ in ()).throw(OSError("port 1455 in use")),
    )
    pending_before = set(reg._pending)
    client = TestClient(app)
    r_busy = client.get("/oauth/google/start")
    assert r_busy.status_code == 400
    assert "busy" in r_busy.json()["detail"].lower()
    g_rec = reg._get_record("google")
    assert g_rec is not None and g_rec.status == "connected"
    assert set(reg._pending) == pending_before, "busy port must clean up orphaned pending state"

    # 3. /oauth/{provider}/callback with ?error=access_denied short-circuits cleanly
    #    without calling complete_oauth, escapes XSS, and returns plain English.
    called_complete: list[Any] = []
    monkeypatch.setattr(reg, "complete_oauth", lambda *a, **kw: called_complete.append((a, kw)))
    r_deny = client.get(
        "/oauth/google/callback",
        params={"error": "access_denied", "state": started["state"]},
    )
    assert r_deny.status_code == 200
    assert called_complete == [], "error callback must NOT invoke complete_oauth"
    assert "cancelled" in r_deny.text.lower()
    assert '"ok": false' in r_deny.text or '\\"ok\\": false' in r_deny.text

    # XSS safety on error_description:
    r_xss = client.get(
        "/oauth/google/callback",
        params={"error": "server_error", "error_description": "<img src=x onerror=alert(1)>"},
    )
    assert r_xss.status_code == 200
    assert "<img src=x onerror=alert(1)>" not in r_xss.text
    assert "&lt;img" in r_xss.text


# =========================================================================== #
# 6. C2-20 (P1): Ollama truncated / empty stream raises ProviderError(502)
# =========================================================================== #


class _FakeOllamaStream:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


@pytest.mark.asyncio
async def test_c2_20_ollama_stream_raises_502_when_ended_without_done():
    import httpx

    ad = OllamaAdapter(model="qwen3:8b", base_url="http://127.0.0.1:11434/v1")

    # 1. Truncated stream (partial text, connection dropped before done:true) -> httpx.RemoteProtocolError
    #    (C3-B7: classified as "interrupted" by local_failure_kind so local privacy guard refuses failover!).
    trunc = _FakeOllamaStream([
        json.dumps({"message": {"role": "assistant", "content": "Partial answer "}, "done": False}),
    ])
    with pytest.raises(httpx.RemoteProtocolError) as exc_trunc:
        _ = [f async for f in ad._consume_ollama_stream(trunc, num_ctx=4096, limit=512)]
    assert "stream ended before the server reported done" in str(exc_trunc.value)

    # 2. Empty stream -> httpx.RemoteProtocolError!
    empty = _FakeOllamaStream(["", "   "])
    with pytest.raises(httpx.RemoteProtocolError):
        _ = [f async for f in ad._consume_ollama_stream(empty, num_ctx=4096, limit=512)]

    # 3. Normal completed stream -> succeeds cleanly!
    ok_stream = _FakeOllamaStream([
        json.dumps({"message": {"role": "assistant", "content": "Hello"}, "done": False}),
        json.dumps({"message": {"role": "assistant", "content": " world"}, "done": True, "done_reason": "stop"}),
    ])
    frames = [f async for f in ad._consume_ollama_stream(ok_stream, num_ctx=4096, limit=512)]
    assert frames[-1]["type"] == "final"
    assert frames[-1]["response"].text == "Hello world"
    assert frames[-1]["response"].finish_reason == "stop"

    # 4. Repetition-aborted stream (loop detected before done:true) does NOT raise 502!
    chunk_text = "repeat this exact phrase over and over again! "
    loop_lines = [
        json.dumps({"message": {"role": "assistant", "content": chunk_text}, "done": False})
        for _ in range(40)
    ]
    frames_rep = [f async for f in ad._consume_ollama_stream(_FakeOllamaStream(loop_lines), num_ctx=4096, limit=512)]
    assert frames_rep[-1]["type"] == "final"
    assert frames_rep[-1]["response"].extra.get("repetition_aborted") is True


# =========================================================================== #
# 7. C2-21 (P1): excel_live.py mirrors office_live.py hints & non-Windows fallback
# =========================================================================== #


@pytest.mark.asyncio
async def test_c2_21_excel_live_not_windows_render_look_tool_and_now_of_look(tmp_path, monkeypatch):
    # 1. NOT_WINDOWS includes excel_edit / write_document guidance on non-Windows.
    assert "excel_edit" in EL.NOT_WINDOWS
    assert "write_document" in EL.NOT_WINDOWS
    monkeypatch.setattr(sys, "platform", "linux")
    non_win = EL._ask_worker({"op": "look"}, 1)
    assert non_win["ok"] is False and non_win["code"] == "not_windows"
    assert "excel_edit" in non_win["error"] and "write_document" in non_win["error"]

    # 2. render_look surfaces hint / process_running instead of generic "Excel is not open".
    hint_text = EW.EXCEL_ROT_HINT
    rendered = EL.render_look({"ok": True, "excel_open": False, "process_running": True, "hint": hint_text})
    assert hint_text in rendered
    assert "Excel is not open" not in rendered

    # 3. ExcelLiveLookTool.execute() forwards process_running and hint in data & output.
    async def _fake_ask_with_hint(req, timeout):
        return {"ok": True, "excel_open": False, "workbooks": [], "process_running": True, "hint": hint_text}

    monkeypatch.setattr(EL, "ask", _fake_ask_with_hint)
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="sess-c2-21",
        agent_run_id="run-c2-21",
        config=SimpleNamespace(home=tmp_path),
        event_bus=None,
        engine=None,
    )
    res = await EL.ExcelLiveLookTool().execute({}, ctx)
    assert res.ok is True
    assert res.data["process_running"] is True
    assert res.data["hint"] == hint_text
    assert hint_text in res.output

    # 4. Even if worker omitted hint, excel_running()==True fills process_running & hint.
    async def _fake_ask_no_hint(req, timeout):
        return {"ok": True, "excel_open": False, "workbooks": []}

    monkeypatch.setattr(EL, "ask", _fake_ask_no_hint)
    monkeypatch.setattr(EL, "excel_running", lambda: True)
    res2 = await EL.ExcelLiveLookTool().execute({}, ctx)
    assert res2.ok is True
    assert res2.data["process_running"] is True
    assert "privilege" in res2.data["hint"].lower()
    assert "privilege" in res2.output.lower()

    # 5. now_of_look() and now() preserve hint for GET /excel/live/now!
    now_look = await EL.now_of_look({"ok": True, "excel_open": False, "process_running": True, "hint": hint_text})
    assert now_look["open"] is False
    assert now_look["hint"] == hint_text[:300]

    now_direct = await EL.now()
    assert now_direct["open"] is False
    assert "hint" in now_direct and "privilege" in now_direct["hint"].lower()


# =========================================================================== #
# 8. C2-33 (P1): office_audit_receipt includes unverified_formulas
# =========================================================================== #


def test_c2_33_office_audit_receipt_exposes_unverified_formulas():
    rep = SimpleNamespace(
        ok=True,
        files_checked=1,
        formulas_checked=4,
        formula_errors=[],
        unverified_formulas=("Sheet1!C2: calculates when opened in Excel (function FILTER)",),
        structural_issues=[],
        leak_warnings=[],
        summary_line="Verified (1 formula calculates when opened in Excel)",
    )
    wire = office_audit_receipt(SimpleNamespace(office_audit=rep))
    assert wire is not None
    assert wire["unverified_formulas"] == ["Sheet1!C2: calculates when opened in Excel (function FILTER)"]

    rep_empty = SimpleNamespace(
        ok=True,
        files_checked=1,
        formulas_checked=2,
        formula_errors=[],
        unverified_formulas=(),
        structural_issues=[],
        leak_warnings=[],
        summary_line="Verified",
    )
    wire_empty = office_audit_receipt(SimpleNamespace(office_audit=rep_empty))
    assert wire_empty is not None and wire_empty["unverified_formulas"] == []


# =========================================================================== #
# 9. C2-44 (P2): AnthropicFleetAdapter.complete() 180s local read timeout
# =========================================================================== #


@pytest.mark.asyncio
async def test_c2_44_anthropic_fleet_adapter_complete_uses_180s_for_local_and_60s_for_peer_or_cloud():
    class _RecAnthropicClient:
        def __init__(self, fail_first_400: bool = False) -> None:
            self.calls: list[tuple[str, Any]] = []
            self._fail_first = fail_first_400

        async def post(self, url: str, headers=None, json=None, timeout=None):
            self.calls.append((url, timeout))
            if self._fail_first and len(self.calls) == 1:
                return _FakeResp(
                    400,
                    json_body={
                        "type": "error",
                        "error": {"type": "invalid_request_error", "message": "max_tokens: 4096 exceeds 2048"},
                    },
                )
            return _FakeResp(
                200,
                json_body={
                    "type": "message",
                    "content": [{"type": "text", "text": "ok"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 5, "output_tokens": 2},
                },
            )

    local_node = FleetNode(
        id="local-anth",
        label="Local Anthropic",
        base_url="http://127.0.0.1:8080",
        kind="llamacpp",
        source="user",
        protocol="anthropic",
    )
    ad_local = AnthropicFleetAdapter(node=local_node, model="qwen3-32b")
    # Base _client() timeout MUST remain 60.0s (pin compatibility)!
    assert ad_local._client().timeout.read == 60.0
    assert ad_local._complete_kw()["timeout"].read == LOCAL_OFFLOAD_COMPLETE_READ_S == 180.0

    rec_local = _RecAnthropicClient()
    ad_local._http = rec_local
    out = await ad_local.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert out.text == "ok"
    assert rec_local.calls and rec_local.calls[-1][1] is not None
    assert rec_local.calls[-1][1].read == 180.0

    # Peer node keeps base 60s (no widened timeout kwarg).
    peer_node = FleetNode(
        id="peer-anth",
        label="Peer Anthropic",
        base_url="http://100.64.0.2:8080",
        kind="llamacpp",
        source="peer",
        protocol="anthropic",
    )
    ad_peer = AnthropicFleetAdapter(node=peer_node, model="qwen3-32b")
    assert ad_peer._complete_kw() == {}
    rec_peer = _RecAnthropicClient()
    ad_peer._http = rec_peer
    await ad_peer.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert rec_peer.calls[-1][1] is None

    # Cloud alias behind a local Anthropic proxy keeps base 60s.
    ad_cloud = AnthropicFleetAdapter(
        node=local_node,
        model="claude-sonnet-4-6",
        reply_facts=lambda _p, _m: {"cloud": True},
    )
    assert ad_cloud._complete_kw() == {}
    rec_cloud = _RecAnthropicClient()
    ad_cloud._http = rec_cloud
    await ad_cloud.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert rec_cloud.calls[-1][1] is None


# =========================================================================== #
# 10. C2-45 (P2): local_servers_seen.py /props fallback & Apple mlx_lm.server
# =========================================================================== #


def test_c2_45_local_servers_seen_detects_single_model_llamacpp_props_and_mlx_lm_server(monkeypatch):
    from iron_jarvis.core import http as core_http

    def _run_probe(routes: dict[str, _FakeResp]):
        class _FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def get(self, url: str):
                return routes.get(url, _FakeResp(404))

        monkeypatch.setattr(LSS, "PROBE_FORCED_OFF", False)
        monkeypatch.setattr(core_http, "client", lambda **_kw: _FakeClient())
        LSS.forget()
        return LSS.probe_now()

    try:
        # Case A: single-model llama-server on :8080 omitting owned_by, serving /props
        found_llama = _run_probe({
            "http://localhost:8080/v1/models": _FakeResp(200, json_body={"data": [{"id": "qwen3-32b-mlx.gguf"}]}),
            "http://localhost:8080/props": _FakeResp(
                200, json_body={"total_slots": 4, "default_generation_settings": {"n_ctx": 16384}}
            ),
        })
        assert found_llama["llamacpp"].models == ("qwen3-32b-mlx.gguf",)
        assert found_llama["omlx"].models == (), "port claimed by llama.cpp /props must NOT match omlx"

        # Case B: Apple mlx_lm.server on :8080 omitting owned_by with mlx-community/* model
        found_mlx = _run_probe({
            "http://localhost:8080/v1/models": _FakeResp(
                200, json_body={"data": [{"id": "mlx-community/Qwen2.5-7B-Instruct-4bit"}]}
            ),
        })
        assert found_mlx["omlx"].models == ("mlx-community/Qwen2.5-7B-Instruct-4bit",)
        assert found_mlx["omlx"].effective_base_url == "http://localhost:8080/v1"
        assert found_mlx["llamacpp"].models == ()

        # Case C: Apple mlx_lm.server on :8000 with -mlx suffix
        found_mlx_8000 = _run_probe({
            "http://localhost:8000/v1/models": _FakeResp(
                200, json_body={"data": [{"id": "Qwen2.5-14B-Instruct-MLX"}]}
            ),
        })
        assert found_mlx_8000["omlx"].models == ("Qwen2.5-14B-Instruct-MLX",)
        assert found_mlx_8000["omlx"].effective_base_url == "http://localhost:8000/v1"

        # Case D: vLLM /metrics claiming :8000 prevents false omlx match even with MLX-named model
        found_vllm_metrics = _run_probe({
            "http://localhost:8000/v1/models": _FakeResp(
                200, json_body={"data": [{"id": "mlx-community/fake-on-vllm"}]}
            ),
            "http://localhost:8000/metrics": _FakeResp(200, text="vllm:num_requests_running 0\n"),
        })
        assert found_vllm_metrics["omlx"].models == ()

        # Case E: generic server omitting owned_by with non-MLX model and no /props matches neither
        found_generic = _run_probe({
            "http://localhost:8080/v1/models": _FakeResp(200, json_body={"data": [{"id": "generic-llm"}]}),
        })
        assert found_generic["llamacpp"].models == ()
        assert found_generic["omlx"].models == ()
    finally:
        LSS.forget()


# =========================================================================== #
# 11. C2-46 (P2): local_server_connect fleet path runs probe_node + record + rearm
# =========================================================================== #


def test_c2_46_local_server_connect_fleet_path_probes_records_and_rearms(tmp_path, monkeypatch):
    from iron_jarvis.core import http as core_http

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, url: str):
            if url == "http://localhost:8000/v1/models":
                return _FakeResp(200, json_body={"data": [{"id": "Qwen/Qwen3-32B", "owned_by": "vllm"}]})
            return _FakeResp(404)

    monkeypatch.setattr(LSS, "PROBE_FORCED_OFF", False)
    monkeypatch.setattr(core_http, "client", lambda **_kw: _FakeClient())
    LSS.forget()

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    assert client.put(
        "/settings", json={"values": {"custom_base_url": "http://localhost:1234/v1"}}
    ).status_code == 200

    probed_nodes: list[str] = []
    recorded: list[tuple[str, str]] = []
    rearmed: list[str] = []

    def _fake_probe_node(node, **_kw):
        probed_nodes.append(node.id)
        return NodeSnapshot(node=node, status="online", total_slots=2), []

    monkeypatch.setattr(fprobes, "detect_kind", lambda url, **_kw: ("vllm", ""))
    monkeypatch.setattr(fprobes, "probe_node", _fake_probe_node)
    monkeypatch.setattr(
        app.state.d.fleet_sampler,
        "record",
        lambda node, snap, children=(): recorded.append((node.id, snap.status)),
    )
    app.state.d._live_rearm["fleet"] = lambda: rearmed.append("fleet")

    try:
        r = client.post("/connections/local-servers/vllm/connect")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["registered_as"] == "fleet"
        nid = body["fleet_node_id"]
        assert probed_nodes == [nid]
        assert recorded == [(nid, "online")]
        assert rearmed == ["fleet"]

        # Verify thread-safe loop.call_soon_threadsafe path when _live_rearm["loop"] is running.
        class _FakeLoop:
            def __init__(self):
                self.scheduled: list[Any] = []

            def is_running(self) -> bool:
                return True

            def call_soon_threadsafe(self, fn):
                self.scheduled.append(fn)
                fn()

        fake_loop = _FakeLoop()
        app.state.d._live_rearm["loop"] = fake_loop
        # Remove node and reconnect to exercise the running-loop rearm branch.
        app.state.d.fleet.remove(nid)
        r2 = client.post("/connections/local-servers/vllm/connect")
        assert r2.status_code == 200, r2.text
        assert len(fake_loop.scheduled) == 1
        assert len(rearmed) == 2
    finally:
        fprobes._close_probe_http_client()
        LSS.forget()


# =========================================================================== #
# 12. C2-47 (P2): xAI & Gemini discovery filters non-chat models + Gemini pagination
# =========================================================================== #


def test_c2_47_xai_and_google_discovery_filter_non_chat_and_paginate_google(monkeypatch):
    DISCOVERY.clear()
    seen_urls: list[str] = []

    def _fake_get_json(url: str, headers: dict[str, str]):
        seen_urls.append(url)
        if "api.x.ai/v1/models" in url:
            return {
                "data": [
                    {"id": "grok-4-latest"},
                    {"id": "grok-3-mini"},
                    {"id": "grok-2-vision-1212"},
                    {"id": "grok-2-image-1212"},
                    {"id": "grok-imagine-image"},
                    {"id": "grok-imagine-video"},
                    {"id": "grok-audio-preview"},
                    {"id": "grok-tts-1"},
                    {"id": "grok-whisper-1"},
                    {"id": "grok-embedding-1"},
                    {"id": "grok-moderation-1"},
                    {"id": "grok-realtime-1"},
                ]
            }
        if "generativelanguage.googleapis.com" in url:
            if "pageToken=tok2" in url:
                return {
                    "models": [
                        {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-flash-native-audio-dialog", "supportedGenerationMethods": ["generateContent"]},
                    ],
                    # Page 3 returns another token; pagination MUST cap at 3 pages!
                    "nextPageToken": "tok3",
                }
            if "pageToken=tok1" in url:
                return {
                    "models": [
                        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-pro-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                    ],
                    "nextPageToken": "tok2",
                }
            if "pageToken=tok3" in url:
                raise AssertionError("Gemini discovery must cap pagination at 3 pages")
            return {
                "models": [
                    {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-2.0-flash-preview-image-generation", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                ],
                "nextPageToken": "tok1",
            }
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(DISCOVERY, "_get_json", _fake_get_json)

    x_models = DISCOVERY._xai_models("xai-test-key-val")
    assert x_models == ["grok-4-latest", "grok-3-mini", "grok-2-vision-1212"]

    g_models = DISCOVERY._google_models("AQ." + "test_gemini_pagination_key")
    assert g_models == ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    google_hits = [u for u in seen_urls if "generativelanguage.googleapis.com" in u]
    assert len(google_hits) == 3
    assert "pageToken=tok1" in google_hits[1]
    assert "pageToken=tok2" in google_hits[2]
    DISCOVERY.clear()


# =========================================================================== #
# 13. C2-56 (P2): VOCABULARY.md "model server address" on Connections 400
# =========================================================================== #


def test_c2_56_fetch_endpoint_models_uses_model_server_address_vocabulary(tmp_path):
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    r = client.post("/connections/endpoints/models", json={"base_url": ""})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "model server address" in detail
    assert "endpoint" not in detail.lower()


# =========================================================================== #
# 14. C2-49 (#364 split): GET /models triggers best-effort maybe_resync_later(d)
# =========================================================================== #


def test_c2_49_get_models_calls_maybe_resync_later_and_stays_resilient(tmp_path, monkeypatch):
    from iron_jarvis.peers import model_relay

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    calls: list[Any] = []
    monkeypatch.setattr(model_relay, "maybe_resync_later", lambda d: calls.append(d) or True)
    r1 = client.get("/models")
    assert r1.status_code == 200
    assert len(calls) == 1 and calls[0] is app.state.d

    # Even if maybe_resync_later raises, GET /models still answers 200 cleanly.
    monkeypatch.setattr(
        model_relay,
        "maybe_resync_later",
        lambda d: (_ for _ in ()).throw(RuntimeError("resync boom")),
    )
    r2 = client.get("/models")
    assert r2.status_code == 200
    assert "models" in r2.json()
