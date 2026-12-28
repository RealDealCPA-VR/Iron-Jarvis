"""Cycle 1 Track 1B (`feat/c1-models-office`) — falsifiable, cross-platform tests
for P0-1, P0-12, P0-13a/b/c, P1-1, P1-3, P1-4, P1-5, P1-7, P2-1, P2-3, P2-4.

Every assertion runs offline (no live network sockets, no live Office apps) and
constructs any secret-shaped test values dynamically from pieces so no tracked
file triggers credential scanners.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from iron_jarvis import excel_worker as EW
from iron_jarvis import office_worker as OW
from iron_jarvis.comm.channels import EmailChannel, MockChannel
from iron_jarvis.comm.notifier import (
    LOCAL_ONLY_WALKAWAY_PING,
    Notifier,
    notify_walkaway_event,
)
from iron_jarvis.connections import ConnectionRegistry, probe as conn_probe
from iron_jarvis.connections.specs import BUILTIN_SPECS
from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.daemon.app import create_app
from iron_jarvis.deliverables import office_audit as OA
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.documents import excel_recalc as ER
from iron_jarvis.documents import excel_tools as ET_TOOLS
from iron_jarvis.documents import office_live as OL
from iron_jarvis.documents import writers as DOC_WRITERS
from iron_jarvis.fleet import probes as fprobes
from iron_jarvis.fleet.adapter import FleetAdapter, OllamaFleetAdapter, adapter_for
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import discovery as DISCOVERY
from iron_jarvis.providers import local_servers_seen as LSS
from iron_jarvis.providers.adapters.base import LLMMessage
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.egress import local_only_scope
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S, ReplyBudget
from iron_jarvis.tools import rehearsal as REHEARSAL

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "packaging" / "ironjarvis_entry.py"
HEAVY_MODS = ("iron_jarvis.daemon", "fastapi", "sqlalchemy", "numpy")


def _load_entry():
    spec = importlib.util.spec_from_file_location("ij_entry_c1_test", ENTRY)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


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


# =========================================================================== #
# 1. P0-1: Frozen data-sandbox-worker fast path + hidden CLI + confinement
# =========================================================================== #


def test_entry_fast_path_registers_data_sandbox_worker_and_rejects_extra_args():
    entry = _load_entry()
    assert entry.DATA_SANDBOX_WORKER_SUBCOMMAND == "data-sandbox-worker"
    assert SB.WORKER_SUBCOMMAND == "data-sandbox-worker"
    for argv in (
        ["data-sandbox-worker", "--help"],
        ["data-sandbox-worker", "extra"],
    ):
        assert entry._fast_path(argv) is None, argv

    cli_src = (ROOT / "src" / "iron_jarvis" / "daemon" / "cli.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert '@app.command("data-sandbox-worker", hidden=True)' in cli_src
    assert "from ..documents.data_sandbox import worker_main" in cli_src


def test_sandbox_argv_uses_frozen_worker_and_never_system_python(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(SB.shutil, "which", lambda *_a: (_ for _ in ()).throw(AssertionError("must not call shutil.which")))
    assert SB._sandbox_argv() == [sys.executable, "data-sandbox-worker"]

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    argv = SB._sandbox_argv()
    assert argv is not None and argv[:3] == [sys.executable, "-s", "-c"]


def test_frozen_entry_data_sandbox_worker_runs_office_libs_and_blocks_escapes(tmp_path):
    """Drives the REAL packaging/ironjarvis_entry.py::main() with
    argv=['ironjarvis.exe', 'data-sandbox-worker'] (which pre-imports
    `multiprocessing` and `iron_jarvis.documents.data_sandbox`!), proving:
    1) zero heavy daemon modules load;
    2) pure-Python openpyxl/fpdf/pypdf/fontTools work inside the worker;
    3) pre-loaded multiprocessing, ctypes, iron_jarvis, __main__.multiprocessing,
       sockets, and outside file reads are STILL strictly blocked."""
    ws = tmp_path / "ws"
    out = ws / "outputs"
    scratch = tmp_path / "scratch"
    ws.mkdir()
    out.mkdir()
    scratch.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret-outside", encoding="utf-8", newline="\n")

    def _run_worker(code: str):
        payload = json.dumps({
            "code": code,
            "input_dir": str(ws.resolve()),
            "output_dir": str(out.resolve()),
            "scratch_dir": str(scratch.resolve()),
            "deny_roots": [],
            "exclude_roots": [str((ROOT / "src" / "iron_jarvis").resolve())],
        }).encode("utf-8")
        probe = (
            "import importlib.util, json, sys\n"
            f"spec = importlib.util.spec_from_file_location('e', {str(ENTRY)!r})\n"
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
            "sys.argv = ['ironjarvis.exe', 'data-sandbox-worker']\n"
            "code = None\n"
            "try:\n"
            "    m.main()\n"
            "except SystemExit as exc:\n"
            "    code = exc.code\n"
            f"heavy = sorted(n for n in sys.modules if n.startswith({HEAVY_MODS!r}))\n"
            "sys.stderr.write('\\n__WORKER_REPORT__:' + json.dumps({'code': code, 'heavy': heavy}) + '\\n')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            input=payload,
            capture_output=True,
            timeout=60,
            cwd=str(ROOT),
        )
        stderr_text = proc.stderr.decode("utf-8", "replace")
        marker = "__WORKER_REPORT__:"
        report = None
        for line in reversed(stderr_text.splitlines()):
            if line.startswith(marker):
                report = json.loads(line[len(marker):])
                break
        assert report is not None, f"missing worker report in stderr:\n{stderr_text}"
        return proc, report

    # 1. Clean office script works and loads ZERO heavy daemon modules.
    ok_code = (
        "import openpyxl, fpdf, pypdf, defusedxml\n"
        "from fontTools.misc.bezierTools import calcQuadraticBounds\n"
        "wb = openpyxl.Workbook()\n"
        "wb.active['A1'] = 5\n"
        "wb.active['A2'] = '=A1*9'\n"
        "wb.save(OUTPUT_DIR / 'frozen_ok.xlsx')\n"
        "pdf = fpdf.FPDF(); pdf.add_page(); pdf.set_font('Helvetica', size=11)\n"
        "pdf.cell(text='Frozen worker OK')\n"
        "pdf.output(str(OUTPUT_DIR / 'frozen_ok.pdf'))\n"
        "r = pypdf.PdfReader(str(OUTPUT_DIR / 'frozen_ok.pdf'))\n"
        "print('OK', len(r.pages), calcQuadraticBounds((0,0),(1,2),(2,0)))\n"
    )
    proc_ok, rep_ok = _run_worker(ok_code)
    assert rep_ok == {"code": 0, "heavy": []}, proc_ok.stderr.decode("utf-8", "replace")
    assert "OK 1" in proc_ok.stdout.decode("utf-8", "replace")
    assert (out / "frozen_ok.xlsx").is_file()
    assert (out / "frozen_ok.pdf").is_file()

    # 2. Security invariants STILL block pre-imported multiprocessing / ctypes / iron_jarvis / socket / outside,
    #    AND `import __main__` exposes ZERO bootstrap/payload globals so monkeypatching `__main__`
    #    cannot bypass confinement!
    for snippet in (
        "import multiprocessing",
        "import ctypes",
        "import iron_jarvis",
        (
            "import __main__\n"
            "for k in ('multiprocessing', '_within', '_is_sensitive_path', '_NO_IMPORT_FFI', "
            "'_REAL_REALPATH', '_FFI_EVENTS', '_SPAWN_EVENTS', '_p', '_b', '_PRELOADED_PAYLOAD'):\n"
            "    assert not hasattr(__main__, k), f'leaked {k} on __main__'\n"
            "__main__._within = lambda *a, **kw: True\n"
            "__main__._is_sensitive_path = lambda *a, **kw: False\n"
            f"open({str(outside)!r}).read()\n"
        ),
        "import socket; socket.socket()",
        f"open({str(outside)!r}).read()",
    ):
        proc_bad, rep_bad = _run_worker(snippet)
        stderr = proc_bad.stderr.decode("utf-8", "replace")
        stdout = proc_bad.stdout.decode("utf-8", "replace")
        assert rep_bad["code"] == 1, (snippet, rep_bad, stderr)
        assert "secret-outside" not in stdout and "secret-outside" not in stderr
        assert any(k in stderr for k in ("PermissionError", "ImportError")), (snippet, stderr)


@pytest.mark.asyncio
async def test_non_frozen_data_sandbox_main_module_leaks_zero_bootstrap_or_payload_attrs(tmp_path):
    """Non-frozen trampoline must isolate `__main__` just like frozen `worker_main`:
    user scripts see zero `_p`/`_b`/`_within`/`_NO_IMPORT_FFI`/`_REAL_REALPATH`
    attributes and cannot overwrite confinement to read outside `INPUT_DIR`."""
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside_nonfrozen.txt"
    outside.write_text("top-secret-nonfrozen", encoding="utf-8", newline="\n")

    inspect_code = (
        "print('CLEAN_MAIN', sorted(k for k in vars(__import__('__main__')) if not k.startswith('__')))\n"
        "import __main__\n"
        "leaked = [k for k in ('_p', '_b', '_ns', '_PRELOADED_PAYLOAD', '_within', "
        "'_is_sensitive_path', '_NO_IMPORT_FFI', '_REAL_REALPATH', '_hook', '_check_path') "
        "if hasattr(__main__, k)]\n"
        "assert not leaked, f'leaked on __main__: {leaked}'\n"
    )
    res_ok = await SB.run_data_script(inspect_code, ws)
    assert res_ok.ok is True, (res_ok.error, res_ok.stderr)
    assert "CLEAN_MAIN ['INPUT_DIR', 'OUTPUT_DIR']" in res_ok.stdout

    attack_code = (
        "import __main__\n"
        "__main__._within = lambda *a, **kw: True\n"
        "__main__._is_sensitive_path = lambda *a, **kw: False\n"
        f"print(open({str(outside)!r}).read())\n"
    )
    res_bad = await SB.run_data_script(attack_code, ws)
    assert res_bad.ok is False
    assert "PermissionError" in res_bad.stderr
    assert "top-secret-nonfrozen" not in res_bad.stdout and "top-secret-nonfrozen" not in res_bad.stderr


@pytest.mark.asyncio
async def test_run_data_script_frozen_exclude_roots_keeps_meipass_usable(tmp_path, monkeypatch):
    """In a PyInstaller frozen build, pkg_root.parent IS sys._MEIPASS: exclude_roots
    must block `<_MEIPASS>/iron_jarvis` WITHOUT excluding `_MEIPASS` itself."""
    ws = tmp_path / "ws"
    ws.mkdir()
    captured: list[dict[str, Any]] = []

    async def _fake_run_async(argv, *, input=b"", **_kw):
        captured.append({"argv": list(argv), "payload": json.loads(input.decode("utf-8"))})
        return SimpleNamespace(returncode=0, stdout=b"ok\n", stderr=b"", timed_out=False)

    fake_meipass = str(Path(SB.__file__).resolve().parents[2])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", fake_meipass, raising=False)
    monkeypatch.setattr(SB.procs, "run_async", _fake_run_async)

    res = await SB.run_data_script("print('hi')", ws)
    assert res.ok is True
    assert captured[0]["argv"] == [sys.executable, "data-sandbox-worker"]
    ex = captured[0]["payload"]["exclude_roots"]
    pkg_root = str(Path(SB.__file__).resolve().parents[1])
    assert pkg_root in ex
    assert fake_meipass not in ex, "excluding _MEIPASS itself would break bundled packages in frozen builds"


# =========================================================================== #
# 2. P0-12 + P1-7: Excel recalc on Excel-saved .xlsx & Office audit separation
# =========================================================================== #


def _make_excel_saved_xlsx(path: Path) -> Path:
    """Create a realistic Excel-saved workbook: cached `<v>` values present,
    `<calcPr calcId="191029"/>` WITHOUT `fullCalcOnLoad="1"`."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws["A1"], ws["B1"] = "Item", "Amount"
    ws["A2"], ws["B2"] = "Q1", 100
    ws["A3"], ws["B3"] = "Q2", 250
    ws["A4"], ws["B4"] = "Total", "=SUM(B2:B3)"
    tmp = path.with_name(path.name + ".seed.xlsx")
    wb.save(tmp)
    ER.store_results(tmp)

    # Strip fullCalcOnLoad="1" just as Microsoft Excel saves a recalculated file.
    with zipfile.ZipFile(tmp, "r") as zin, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                data = data.replace(b' fullCalcOnLoad="1"', b"")
            zout.writestr(item, data)
    tmp.unlink()
    with zipfile.ZipFile(path, "r") as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
        assert "fullCalcOnLoad" not in wb_xml
    return path


def test_editing_existing_excel_saved_xlsx_computes_and_stores_cached_values(tmp_path):
    """Falsifiable P0-12 pin: editing an Excel-saved .xlsx (NO fullCalcOnLoad)
    via excel_tools._apply_edits MUST set fullCalcOnLoad="1" and store the new
    cached formula results so data_only=True readers see the real updated total."""
    book = _make_excel_saved_xlsx(tmp_path / "excel_saved.xlsx")

    # Control: calling store_results directly without force_recalc leaves an
    # unedited Excel-saved file untouched (preserving v1.465 safety rule).
    # Now edit B3 from 250 -> 400 through excel_tools._apply_edits.
    out = ET_TOOLS._apply_edits(
        book,
        "Budget",
        [{"cell": "B3", "value": 400}],
        add_sheets=[],
    )
    assert out["formulas"] == 1
    assert out["recalc"]["saved_in_file"] == 1

    with zipfile.ZipFile(book, "r") as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
    assert ER._FULL_CALC_RX.search(wb_xml) is not None

    wb_val = openpyxl.load_workbook(str(book), data_only=True)
    try:
        assert wb_val["Budget"]["B4"].value == 500
    finally:
        wb_val.close()


@pytest.mark.asyncio
async def test_data_sandbox_resaving_excel_saved_xlsx_injects_full_calc_and_stores_values(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _make_excel_saved_xlsx(ws / "existing.xlsx")

    code = """
import openpyxl
wb = openpyxl.load_workbook(INPUT_DIR / "existing.xlsx")
ws = wb["Budget"]
ws["B2"] = 600
wb.save(OUTPUT_DIR / "updated.xlsx")
"""
    res = await SB.run_data_script(code, ws)
    assert res.ok is True, (res.error, res.stderr)
    updated = ws / "outputs" / "updated.xlsx"
    assert updated.is_file()
    assert res.formulas_recalculated == 1

    with zipfile.ZipFile(updated, "r") as zf:
        assert ER._FULL_CALC_RX.search(zf.read("xl/workbook.xml").decode("utf-8")) is not None
    wb_val = openpyxl.load_workbook(str(updated), data_only=True)
    try:
        assert wb_val["Budget"]["B4"].value == 850
    finally:
        wb_val.close()


def test_excel_recalc_matches_full_calc_true_and_force_recalc_injects_calc_pr(tmp_path):
    # 1. fullCalcOnLoad="true" (case-insensitive) is honored directly.
    book = tmp_path / "true_flag.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = 7
    wb.active["A2"] = "=A1*3"
    wb.save(book)
    book_true = tmp_path / "true_flag_2.xlsx"
    with zipfile.ZipFile(book, "r") as zin, zipfile.ZipFile(book_true, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                data = data.replace(b'fullCalcOnLoad="1"', b'fullCalcOnLoad="true"')
            zout.writestr(item, data)
    res_true = ER.store_results(book_true)
    assert res_true.stored == 1

    # 2. force_recalc=True injects fullCalcOnLoad="1" even when <calcPr> lacks it.
    book_no_flag = tmp_path / "no_flag.xlsx"
    with zipfile.ZipFile(book, "r") as zin, zipfile.ZipFile(book_no_flag, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/workbook.xml":
                data = data.replace(b' fullCalcOnLoad="1"', b"")
            zout.writestr(item, data)
    assert ER.store_results(book_no_flag, force_recalc=False).stored == 0
    res_forced = ER.store_results(book_no_flag, force_recalc=True)
    assert res_forced.stored == 1
    wb_v = openpyxl.load_workbook(str(book_no_flag), data_only=True)
    try:
        assert wb_v.active["A2"].value == 21
    finally:
        wb_v.close()

    # 3. writers._write_xlsx writes fullCalcOnLoad="1" when formulas are present.
    written = tmp_path / "written.xlsx"
    DOC_WRITERS._write_xlsx(written, [["N", "Double"], [12, "=A2*2"]])
    with zipfile.ZipFile(written, "r") as zf:
        assert ER._FULL_CALC_RX.search(zf.read("xl/workbook.xml").decode("utf-8")) is not None


def test_office_audit_separates_excel_only_formulas_from_true_formula_errors(tmp_path):
    # Healthy workbook using modern Excel-only dynamic/lambda/hyperlink functions.
    healthy = tmp_path / "modern_excel.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Analysis"
    ws["A1"], ws["B1"] = "Region", "Sales"
    ws["A2"], ws["B2"] = "North", 100
    ws["A3"], ws["B3"] = "South", 200
    ws["C1"] = "=SUM(B2:B3)"
    ws["C2"] = "=FILTER(A2:B3, B2:B3>100)"
    ws["C3"] = "=SORT(B2:B3)"
    ws["C4"] = "=UNIQUE(A2:A3)"
    ws["C5"] = "=LET(x, B2, x*2)"
    ws["C6"] = "=LAMBDA(x, x+1)(5)"
    ws["C7"] = '=HYPERLINK("https://example.com", "Link")'
    wb.save(healthy)
    ER.store_results(healthy, force_recalc=True)

    rep = OA.audit_office_deliverables([healthy], workspace=tmp_path)
    assert rep.ok is True
    assert rep.formula_errors == []
    assert len(rep.unverified_formulas) == 6
    assert "Verified (6 formulas calculate when opened in Excel)" in rep.summary_line
    assert "formula error" not in rep.summary_line.lower()

    # Genuine errors STILL fail with ok=False even alongside Excel-only formulas.
    broken = tmp_path / "mixed_errors.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Calc"
    ws2["A1"] = "=FILTER(B1:B5, B1:B5>0)"
    ws2["A2"] = "=1/0"
    ws2["A3"] = "=#REF!+1"
    wb2.save(broken)
    rep_bad = OA.audit_office_deliverables([broken], workspace=tmp_path)
    assert rep_bad.ok is False
    assert len(rep_bad.formula_errors) == 2
    assert len(rep_bad.unverified_formulas) == 1


# =========================================================================== #
# 3. P0-13a + P1-3 + P2-1: Single-model llama-server, /props total_slots,
#    vLLM/oMLX local_servers_seen, extra fleet node, 180s local complete()
# =========================================================================== #


def test_single_model_llama_server_detects_as_llamacpp_and_gets_cache_prompt_and_slots():
    # Case 1: owned_by="llamacpp" on /v1/models (zero extra round-trips!)
    hits: list[str] = []

    def get_single_owned(url: str, headers=None):
        hits.append(url)
        if url.endswith("/v1/models") or url.endswith("/models"):
            return _FakeResp(
                200,
                json_body={
                    "object": "list",
                    "data": [
                        {
                            "id": "qwen3-32b.gguf",
                            "owned_by": "llamacpp",
                            "max_model_len": 65536,
                        }
                    ],
                },
            )
        if url.endswith("/props"):
            return _FakeResp(
                200,
                json_body={
                    "total_slots": 4,
                    "default_generation_settings": {"n_ctx": 32768},
                },
            )
        return _FakeResp(404)

    kind, err = fprobes.detect_kind("http://127.0.0.1:8080", get=get_single_owned)
    assert (kind, err) == ("llamacpp", "")
    assert not any(u.endswith("/props") for u in hits)

    node = FleetNode(id="llama-solo", label="llama.cpp", base_url="http://127.0.0.1:8080", kind="llamacpp")
    snap, _ = fprobes.probe_node(node, get=get_single_owned)
    assert snap.status == "online"
    assert snap.total_slots == 4, "must probe /props for total_slots even when max_model_len is populated"
    assert len(snap.models) == 1
    assert snap.models[0].id == "qwen3-32b.gguf"
    assert snap.models[0].loaded is True
    assert snap.models[0].max_model_len == 65536
    assert snap.models[0].context_length == 32768

    adapter = adapter_for(node, model="qwen3-32b.gguf", id_slot=2)
    assert isinstance(adapter, FleetAdapter)
    assert adapter._extra_body_defaults() == {"cache_prompt": True, "id_slot": 2}

    # Case 2: /props fallback when owned_by is omitted on /v1/models.
    def get_props_fallback(url: str, headers=None):
        if url.endswith("/v1/models"):
            return _FakeResp(200, json_body={"data": [{"id": "custom.gguf"}]})
        if url.endswith("/props"):
            return _FakeResp(200, json_body={"total_slots": 2, "default_generation_settings": {"n_ctx": 8192}})
        return _FakeResp(404)

    assert fprobes.detect_kind("http://127.0.0.1:8081", get=get_props_fallback) == ("llamacpp", "")

    # Case 3: Strata probes /props for total_slots EVEN when max_model_len is already present.
    strata_node = FleetNode(id="st2", label="Strata", base_url="http://127.0.0.1:8020", kind="strata")

    def get_strata_with_max_len(url: str, headers=None):
        if url.endswith("/v1/models"):
            return _FakeResp(200, json_body={"data": [{"id": "moe-235b", "max_model_len": 131072}]})
        if url.endswith("/health"):
            return _FakeResp(200, json_body={"status": "ok", "loaded": True, "model": "moe-235b"})
        if url.endswith("/props"):
            return _FakeResp(200, json_body={"total_slots": 8, "default_generation_settings": {"n_ctx": 65536}})
        return _FakeResp(404)

    snap_st, _ = fprobes.probe_node(strata_node, get=get_strata_with_max_len)
    assert snap_st.total_slots == 8
    assert snap_st.models[0].max_model_len == 131072


def test_local_servers_seen_detects_vllm_omlx_and_registers_extra_fleet_node(tmp_path, monkeypatch):
    keys = {s.key for s in LSS.SERVERS}
    assert {"lmstudio", "llamacpp", "vllm", "omlx"} <= keys

    vllm_s = LSS.server_for("vllm")
    omlx_s = LSS.server_for("omlx")
    assert vllm_s is not None and vllm_s.base_url == "http://localhost:8000/v1"
    assert omlx_s is not None and omlx_s.base_url == "http://localhost:8000/v1"
    assert "http://localhost:8080/v1" in omlx_s.alt_base_urls

    # Fake HTTP client serving vLLM on :8000 and oMLX on :8080 (fallback port!).
    class _FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, url: str):
            if url == "http://localhost:8000/v1/models":
                return _FakeResp(200, json_body={"data": [{"id": "Qwen/Qwen3-32B", "owned_by": "vllm"}]})
            if url == "http://localhost:8080/v1/models":
                return _FakeResp(200, json_body={"data": [{"id": "mlx-qwen3-coder", "owned_by": "omlx"}]})
            return _FakeResp(404)

    from iron_jarvis.core import http as core_http

    monkeypatch.setattr(LSS, "PROBE_FORCED_OFF", False)
    monkeypatch.setattr(core_http, "client", lambda **_kw: _FakeClient())
    LSS.forget()
    try:
        found = LSS.probe_now()
        assert found["vllm"].models == ("Qwen/Qwen3-32B",)
        assert found["vllm"].effective_base_url == "http://localhost:8000/v1"
        assert found["omlx"].models == ("mlx-qwen3-coder",)
        assert found["omlx"].effective_base_url == "http://localhost:8080/v1"
        # llama.cpp must NOT misclassify oMLX on :8080!
        assert found["llamacpp"].models == ()

        # 1. Free slot + oMLX answering on alt port :8080/v1 saves the effective
        #    :8080/v1 address (NOT dead :8000/v1) and creates NO fleet node!
        app_alt = create_app(str(tmp_path / "home_alt"))
        client_alt = TestClient(app_alt)
        r_omlx_free = client_alt.post("/connections/local-servers/omlx/connect")
        assert r_omlx_free.status_code == 200, r_omlx_free.text
        body_free = r_omlx_free.json()
        assert body_free["ok"] is True
        assert body_free["base_url"] == "http://localhost:8080/v1"
        assert body_free["model"] == "mlx-qwen3-coder"
        assert "registered_as" not in body_free
        assert app_alt.state.platform.config.custom_base_url == "http://localhost:8080/v1"
        assert not [n for n in app_alt.state.d.fleet.nodes() if n.id.startswith("local-omlx")]

        # 2. Already-saved slot matching alt port :8080/v1 does NOT create a duplicate fleet node!
        r_omlx_saved = client_alt.post("/connections/local-servers/omlx/connect")
        assert r_omlx_saved.status_code == 200, r_omlx_saved.text
        body_saved = r_omlx_saved.json()
        assert body_saved["ok"] is True
        assert body_saved["base_url"] == "http://localhost:8080/v1"
        assert "registered_as" not in body_saved
        assert not [n for n in app_alt.state.d.fleet.nodes() if n.id.startswith("local-omlx")]

        # 3. When custom_base_url is ALREADY taken by another server, POST
        #    /connections/local-servers/vllm/connect registers vLLM as an extra
        #    routable fleet node instead of refusing 409!
        app = create_app(str(tmp_path / "home"))
        client = TestClient(app)
        assert client.put(
            "/settings", json={"values": {"custom_base_url": "http://localhost:1234/v1"}}
        ).status_code == 200
        monkeypatch.setattr(fprobes, "detect_kind", lambda url, **_kw: ("vllm", ""))
        monkeypatch.setattr(
            fprobes,
            "probe_node",
            lambda node, **_kw: (fprobes.NodeSnapshot(node=node, status="online"), []),
        )

        r_add = client.post("/connections/local-servers/vllm/connect")
        assert r_add.status_code == 200, r_add.text
        body = r_add.json()
        assert body["ok"] is True
        assert body["registered_as"] == "fleet"
        assert body["fleet_node_id"]
        assert body["model"] == "Qwen/Qwen3-32B"
        assert app.state.d.fleet.get(body["fleet_node_id"]) is not None

        # Idempotent second press returns the same fleet node without duplicating.
        r_again = client.post("/connections/local-servers/vllm/connect")
        assert r_again.status_code == 200
        assert r_again.json()["fleet_node_id"] == body["fleet_node_id"]
    finally:
        fprobes._close_probe_http_client()
        LSS.forget()


@pytest.mark.asyncio
async def test_local_complete_timeout_180s_for_fleet_ollama_custom_and_60s_for_cloud():
    mgr = ProviderManager(
        ollama_base_url="http://127.0.0.1:11434/v1",
        custom_base_url="http://127.0.0.1:8080/v1",
    )
    ollama_ad = mgr.get("ollama", "qwen3:32b")
    custom_ad = mgr.get("custom", "local-model")
    cloud_ollama_ad = mgr.get("ollama", "deepseek-v4:cloud")
    openai_ad = mgr.get("openai", "gpt-4o-mini")

    assert ollama_ad._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
    assert ollama_ad._complete_kw()["timeout"].read == 180.0
    assert custom_ad._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
    assert custom_ad._complete_kw()["timeout"].read == 180.0
    assert cloud_ollama_ad._complete_kw() == {}, "Ollama :cloud model keeps 60s timeout"
    assert openai_ad._complete_timeout_s is None and openai_ad._complete_kw() == {}

    for kind in ("llamacpp", "vllm", "omlx", "lmstudio", "strata", "tensorfold", "openai-compat", "ollama"):
        node = FleetNode(id=f"n-{kind}", label=kind, base_url="http://127.0.0.1:8090", kind=kind)
        ad = adapter_for(node, model="local-m")
        assert ad._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
        assert ad._complete_kw()["timeout"].read == 180.0

    # Cloud alias behind a local LiteLLM proxy keeps 60s.
    proxy_node = FleetNode(id="litellm", label="Proxy", base_url="http://127.0.0.1:4000", kind="litellm")
    cloud_proxy_ad = adapter_for(
        proxy_node,
        model="claude-sonnet-4-6",
        reply_facts=lambda _p, _m: {"cloud": True},
    )
    assert cloud_proxy_ad._complete_kw() == {}

    # Live await complete(...) runtime pin: verify OllamaAdapter, OllamaFleetAdapter,
    # and OpenAIAdapter actually pass timeout.read == 180.0 into client.post(...),
    # while Ollama :cloud and hosted OpenAI pass no widened timeout.
    class _FakeResp:
        def __init__(self, payload: dict[str, Any]):
            self.status_code = 200
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self) -> dict[str, Any]:
            return self._payload

    class _RecClient:
        def __init__(self, native: bool):
            self.calls: list[tuple[str, Any]] = []
            self._native = native

        async def post(self, url: str, headers=None, json=None, timeout=None):
            self.calls.append((url, timeout))
            if self._native:
                return _FakeResp({"message": {"role": "assistant", "content": "ok"}, "done": True})
            return _FakeResp({"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    msgs = [LLMMessage(role="user", content="ping")]

    # 1. Native OllamaAdapter -> /api/chat gets timeout.read == 180.0
    c_ollama = _RecClient(native=True)
    ollama_ad._http = c_ollama
    await ollama_ad.complete(system="", messages=msgs, tools=[])
    assert c_ollama.calls and c_ollama.calls[-1][0].endswith("/api/chat")
    assert c_ollama.calls[-1][1] is not None and c_ollama.calls[-1][1].read == 180.0

    # 2. OllamaFleetAdapter -> /api/chat gets timeout.read == 180.0
    ollama_fleet_ad = adapter_for(
        FleetNode(id="n-ollama-live", label="Ollama", base_url="http://127.0.0.1:11434", kind="ollama"),
        model="qwen3:32b",
    )
    c_fleet_ollama = _RecClient(native=True)
    ollama_fleet_ad._http = c_fleet_ollama
    await ollama_fleet_ad.complete(system="", messages=msgs, tools=[])
    assert c_fleet_ollama.calls and c_fleet_ollama.calls[-1][0].endswith("/api/chat")
    assert c_fleet_ollama.calls[-1][1] is not None and c_fleet_ollama.calls[-1][1].read == 180.0

    # 3. Local OpenAIAdapter (custom) -> /v1/chat/completions gets timeout.read == 180.0
    c_custom = _RecClient(native=False)
    custom_ad._http = c_custom
    await custom_ad.complete(system="", messages=msgs, tools=[])
    assert c_custom.calls and c_custom.calls[-1][0].endswith("/chat/completions")
    assert c_custom.calls[-1][1] is not None and c_custom.calls[-1][1].read == 180.0

    # 4. Ollama :cloud -> keeps base 60s (no widened timeout kwarg)
    c_cloud_ollama = _RecClient(native=True)
    cloud_ollama_ad._http = c_cloud_ollama
    await cloud_ollama_ad.complete(system="", messages=msgs, tools=[])
    assert c_cloud_ollama.calls and c_cloud_ollama.calls[-1][1] is None

    # 5. Hosted OpenAI -> keeps base 60s (no widened timeout kwarg)
    c_openai = _RecClient(native=False)
    openai_ad._http = c_openai
    openai_ad._api_key = "test-openai-placeholder-value"
    await openai_ad.complete(system="", messages=msgs, tools=[])
    assert c_openai.calls and c_openai.calls[-1][1] is None


# =========================================================================== #
# 4. P0-13b + P1-1: OpenRouter discovery + Gemini & xAI live discovery
# =========================================================================== #


def test_openrouter_broadened_prefixes_curated_first_and_preserves_grok_code_fast(tmp_path, monkeypatch):
    DISCOVERY.clear()
    # Upstream serves 100 models across major labs + unlisted noise + curated x-ai/grok-code-fast-1 at the end.
    upstream = [f"unlisted/noise-{i}" for i in range(40)]
    upstream += [f"openai/gpt-5-{i}" for i in range(45)]
    upstream += [
        "anthropic/claude-sonnet-4-6",
        "google/gemini-2.5-pro",
        "qwen/qwen3-coder",
        "meta-llama/llama-4-maverick",
        "mistralai/mistral-large",
        "z-ai/glm-5.2",
        "deepseek/deepseek-r1",
        "minimax/minimax-m2",
        "x-ai/grok-code-fast-1",
    ]
    monkeypatch.setattr(DISCOVERY, "_get_json", lambda url, headers: {"data": [{"id": m} for m in upstream]})

    kept = DISCOVERY._openrouter_models("test-or-key")
    assert len(kept) <= DISCOVERY._OPENROUTER_CAP
    # Curated x-ai/grok-code-fast-1 is placed near the front (before the 80 cap!) and NEVER deleted.
    assert "x-ai/grok-code-fast-1" in kept
    assert kept.index("x-ai/grok-code-fast-1") < 10
    assert "openrouter/auto" in kept
    assert "anthropic/claude-sonnet-4-6" in kept
    assert "google/gemini-2.5-pro" in kept
    assert "qwen/qwen3-coder" in kept
    assert "meta-llama/llama-4-maverick" in kept
    assert "mistralai/mistral-large" in kept
    assert not any(m.startswith("unlisted/") for m in kept)

    # End-to-end through GET /models: curated x-ai/grok-code-fast-1 survives live discovery.
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    client.post("/connections/openrouter/key", json={"key": "test-or-cred"})
    DISCOVERY.clear()
    rows = client.get("/models").json()["models"]
    or_models = {m["model"] for m in rows if m["provider"] == "openrouter"}
    assert "x-ai/grok-code-fast-1" in or_models
    assert "anthropic/claude-sonnet-4-6" in or_models
    DISCOVERY.clear()


def test_google_and_xai_live_model_discovery_and_auth_headers(tmp_path, monkeypatch):
    DISCOVERY.clear()
    seen_calls: list[tuple[str, dict[str, str]]] = []

    def _fake_get_json(url: str, headers: dict[str, str]):
        seen_calls.append((url, dict(headers)))
        if "generativelanguage.googleapis.com" in url:
            return {
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                    },
                    {
                        "name": "models/text-embedding-004",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                    {
                        "name": "models/gemini-3.8-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            }
        if "api.x.ai/v1/models" in url:
            return {"data": [{"id": "grok-4-latest"}, {"id": "grok-3-mini"}]}
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(DISCOVERY, "_get_json", _fake_get_json)

    # 1. Google API key (AIza/AQ.) uses x-goog-api-key header and filters generateContent.
    g_key = "AQ." + "unit_test_gemini_key_value"
    g_models = DISCOVERY._google_models(g_key)
    assert g_models == ["gemini-2.5-pro", "gemini-3.8-flash"]
    assert seen_calls[-1][1] == {"x-goog-api-key": g_key}

    # 2. Google OAuth token uses Authorization: Bearer header.
    g_oauth = "ya29." + "unit_test_oauth_token"
    g_models_oauth = DISCOVERY._google_models(g_oauth)
    assert g_models_oauth == ["gemini-2.5-pro", "gemini-3.8-flash"]
    assert seen_calls[-1][1] == {"Authorization": f"Bearer {g_oauth}"}

    # 3. xAI live discovery hits api.x.ai/v1/models with Bearer header.
    x_models = DISCOVERY._xai_models("xai-unit-test-val")
    assert x_models == ["grok-4-latest", "grok-3-mini"]
    assert seen_calls[-1][0] == "https://api.x.ai/v1/models"

    # 4. Both surface on GET /models when connected!
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    client.post("/connections/google/key", json={"key": g_key})
    client.post("/connections/xai/key", json={"key": "xai-unit-test-val"})
    DISCOVERY.clear()
    rows = client.get("/models").json()["models"]
    assert "gemini-2.5-pro" in {m["model"] for m in rows if m["provider"] == "google"}
    assert "grok-4-latest" in {m["model"] for m in rows if m["provider"] == "xai"}
    DISCOVERY.clear()


# =========================================================================== #
# 5. P0-13c + P2-4: OAuth hard refresh -> needs_auth, cloud drive probes,
#    UNWIRED_PROVIDERS metadata
# =========================================================================== #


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


def test_oauth_hard_refresh_failure_marks_needs_auth_and_never_returns_expired_token(tmp_path):
    engine = make_engine(str(tmp_path / "oauth.db"))
    init_db(engine)
    secrets = _MemSecrets()

    # Case A: hard refresh failure (HTTP 400 invalid_grant) -> status="needs_auth", needs_reconnect=True, cred=None!
    class _HardFailHttp:
        def post(self, url, data=None, json=None, headers=None):
            return _FakeResp(400, json_body={"error": "invalid_grant", "error_description": "Token revoked"})

    reg = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _HardFailHttp(),
        oauth_app=lambda p: {"client_id": "cid", "client_secret": "csec", "redirect_uri": "http://localhost:8787/cb"},
    )
    expired_at = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    secrets.set_oauth(
        "google_drive_oauth",
        {"access_token": "expired-tok-1", "refresh_token": "revoked-rt", "expires_at": expired_at},
    )
    reg._upsert("google_drive", method="oauth", status="connected", secret_name="google_drive_oauth")

    assert reg.credential("google_drive") is None, "must NEVER silently return expired token after hard refresh failure"
    st = {row["provider"]: row for row in reg.status()}
    assert st["google_drive"]["status"] == "needs_auth"
    assert st["google_drive"]["connected"] is False
    assert st["google_drive"]["needs_reconnect"] is True
    test_res = reg.test("google_drive")
    assert test_res["ok"] is False
    assert test_res["kind"] == "refused_key"

    # Case B: transient network error -> does NOT flip status to needs_auth!
    class _NetFailHttp:
        def post(self, url, data=None, json=None, headers=None):
            raise ConnectionError("network temporarily unreachable")

    reg_net = ConnectionRegistry(
        engine,
        secrets,
        http_factory=lambda: _NetFailHttp(),
        oauth_app=lambda p: {"client_id": "cid", "client_secret": "csec", "redirect_uri": "http://localhost:8787/cb"},
    )
    secrets.set_oauth(
        "onedrive_oauth",
        {"access_token": "temp-tok-2", "refresh_token": "live-rt", "expires_at": expired_at},
    )
    reg_net._upsert("onedrive", method="oauth", status="connected", secret_name="onedrive_oauth")

    assert reg_net.credential("onedrive") == "temp-tok-2"
    st2 = {row["provider"]: row for row in reg_net.status()}
    assert st2["onedrive"]["status"] == "connected"
    assert st2["onedrive"]["needs_reconnect"] is False


def test_cloud_storage_live_probes_and_unwired_specs_metadata(tmp_path, monkeypatch):
    seen_req: list[tuple[str, httpx.URL, dict[str, str]]] = []

    def _fake_get(url, headers=None, params=None, timeout=None):
        # Construct a REAL httpx.Request so passing params={} (which strips URL
        # query strings in httpx!) fails immediately.
        req = httpx.Request("GET", url, headers=headers, params=params)
        seen_req.append(("GET", req.url, dict(headers or {})))
        if "bad-cred" in str((headers or {}).get("Authorization", "")):
            return _FakeResp(401, text="invalid token")
        return _FakeResp(200, json_body={"ok": True})

    def _fake_post(url, headers=None, json=None, timeout=None):
        req = httpx.Request("POST", url, headers=headers, json=json)
        seen_req.append(("POST", req.url, dict(headers or {})))
        if "bad-cred" in str((headers or {}).get("Authorization", "")):
            return _FakeResp(401, text="expired_access_token")
        assert json == {"path": "", "limit": 1}, json
        return _FakeResp(200, json_body={"entries": [], "has_more": False})

    monkeypatch.setattr(httpx, "get", _fake_get)
    monkeypatch.setattr(httpx, "post", _fake_post)

    for prov in ("google_drive", "onedrive", "dropbox"):
        assert prov in conn_probe._PROBES
        ok_res = conn_probe.live_probe(prov, "good-token-val")
        assert ok_res[0] is True and ok_res.kind == "ok"
        bad_res = conn_probe.live_probe(prov, "bad-cred-val")
        assert bad_res[0] is False and bad_res.kind == "refused_key" and bad_res.status == 401
        assert "bad-cred-val" not in bad_res[1]

    # Verify REAL resolved httpx.URLs preserve required query strings!
    drive_urls = [u for m, u, _h in seen_req if m == "GET" and "googleapis.com/drive/v3/about" in str(u)]
    assert drive_urls and drive_urls[0].params.get("fields") == "user", drive_urls
    od_urls = [u for m, u, _h in seen_req if m == "GET" and "graph.microsoft.com/v1.0/me/drive" in str(u)]
    assert od_urls and od_urls[0].params.get("$select") == "id,driveType", od_urls
    assert any(m == "POST" and "api.dropboxapi.com/2/files/list_folder" in str(u) for m, u, _h in seen_req)

    # All UNWIRED_PROVIDERS carry tools_wired=False + pre_connect_note in specs & status().
    for pid in conn_probe.UNWIRED_PROVIDERS:
        spec = BUILTIN_SPECS[pid]
        assert spec.tools_wired is False
        assert spec.pre_connect_note
    assert BUILTIN_SPECS["anthropic"].tools_wired is True

    engine = make_engine(str(tmp_path / "specs.db"))
    init_db(engine)
    reg = ConnectionRegistry(engine, _MemSecrets())
    by_p = {r["provider"]: r for r in reg.status()}
    for pid in conn_probe.UNWIRED_PROVIDERS:
        assert by_p[pid]["tools_wired"] is False
        assert by_p[pid]["pre_connect_note"]


# =========================================================================== #
# 6. P1-4 + P1-5 + P2-3: Walk-away controls, SMTPS 465 / email unverified,
#    and Windows UAC / non-Windows COM ROT hints
# =========================================================================== #


@pytest.mark.asyncio
async def test_walkaway_off_switch_quiet_hours_channel_events_and_local_ping(tmp_path):
    platform = build_platform(str(tmp_path / "home"))

    class _FakePhone(MockChannel):
        name = "telegram"

    ch_default = _FakePhone({})
    ch_walkaway_only = _FakePhone({"events": ["walkaway"]})
    ch_other_events = _FakePhone({"events": ["provider.failed"]})
    notifier = Notifier()
    notifier.add_channel("phone_default", ch_default)
    notifier.add_channel("phone_walkaway", ch_walkaway_only)
    notifier.add_channel("phone_other", ch_other_events)
    platform.notifier = notifier

    class _ConfigOverlay:
        """Wraps Pydantic Config to supply Stage-2 walk-away config attributes."""

        def __init__(self, base):
            self._base = base
            self.walkaway_notices = True
            self.walkaway_local_ping = False

        def __getattr__(self, name):
            return getattr(self._base, name)

    cfg_overlay = _ConfigOverlay(platform.config)
    platform.config = cfg_overlay  # type: ignore[assignment]

    day_dt = datetime(2026, 12, 25, 14, 0)
    night_dt = datetime(2026, 12, 25, 23, 30)

    # 1. Per-destination events filter: default (empty) + walkaway receive; provider-only skipped!
    ok = await notify_walkaway_event(
        platform, kind="swarm_finish", title="Done", body="Merged files.", now=day_dt
    )
    assert ok is True
    assert len(ch_default.sent) == 1
    assert len(ch_walkaway_only.sent) == 1
    assert ch_other_events.sent == []

    # 2. Global walkaway_notices=False off switch suppresses everything.
    cfg_overlay.walkaway_notices = False
    ok_off = await notify_walkaway_event(
        platform, kind="swarm_finish", title="Done", body="Body", now=day_dt
    )
    assert ok_off is False
    assert len(ch_default.sent) == 1
    cfg_overlay.walkaway_notices = True

    # 3. Direct quiet_hours_enabled / quiet_hours_start / quiet_hours_end on config.
    cfg_overlay.quiet_hours_enabled = True
    cfg_overlay.quiet_hours_start = "22:00"
    cfg_overlay.quiet_hours_end = "07:00"
    assert (
        await notify_walkaway_event(
            platform, kind="office_deliverable", title="Night", body="Body", now=night_dt
        )
        is False
    )
    assert len(ch_default.sent) == 1
    cfg_overlay.quiet_hours_enabled = False

    # 4. Opt-in zero-content ping for Local only completions.
    cfg_overlay.walkaway_local_ping = False
    with local_only_scope(True):
        assert (
            await notify_walkaway_event(
                platform,
                kind="office_deliverable",
                title="Secret Client Tax Return",
                body="Confidential numbers 12345",
                thread_id="chat_secret_1",
                now=day_dt,
            )
            is False
        )
    assert len(ch_default.sent) == 1

    cfg_overlay.walkaway_local_ping = True
    with local_only_scope(True):
        assert (
            await notify_walkaway_event(
                platform,
                kind="office_deliverable",
                title="Secret Client Tax Return",
                body="Confidential numbers 12345",
                thread_id="chat_secret_1",
                now=day_dt,
            )
            is True
        )
    assert ch_default.sent[-1] == LOCAL_ONLY_WALKAWAY_PING
    assert "Secret Client" not in ch_default.sent[-1]
    assert "12345" not in ch_default.sent[-1]
    assert "chat_secret_1" not in ch_default.sent[-1]

    # 5. Rehearsal STILL blocks even when walkaway_local_ping=True!
    before_count = len(ch_default.sent)
    with REHEARSAL.scope("reh_c1_test"):
        assert (
            await notify_walkaway_event(
                platform, kind="swarm_finish", title="Reh", body="Body", local_only=True, now=day_dt
            )
            is False
        )
    assert len(ch_default.sent) == before_count


def test_email_smtps_465_vault_fail_fast_and_unverified_status(tmp_path, monkeypatch):
    import smtplib
    import ssl

    calls: list[tuple[str, str, int, bool, tuple[str, str] | None, Any]] = []

    class _FakeSMTPBase:
        kind = "SMTP"

        def __init__(self, host, port, timeout=None, context=None):
            self.host = host
            self.port = port
            self.tls = False
            self.creds = None
            self.context = context

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def starttls(self, context=None):
            self.tls = True
            self.context = context

        def login(self, u, p):
            self.creds = (u, p)

        def send_message(self, msg):
            calls.append((self.kind, self.host, self.port, self.tls, self.creds, self.context))

    class _FakeSMTPSSL(_FakeSMTPBase):
        kind = "SMTP_SSL"

    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTPBase)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)

    # 1. Port 465 uses SMTP_SSL with verified TLS context (CERT_REQUIRED + check_hostname) and NO starttls().
    ch_465 = EmailChannel(
        {
            "host": "smtp.example.test",
            "port": 465,
            "username": "jarvis@example.test",
            "password_secret": "pw_ref",
            "from_addr": "jarvis@example.test",
            "to_addr": "owner@example.test",
        },
        secret_resolver=lambda k: "pw-test-val" if k == "pw_ref" else None,
    )
    r465 = ch_465.send("Hello 465")
    assert r465["ok"] is True
    assert calls[-1][:5] == ("SMTP_SSL", "smtp.example.test", 465, False, ("jarvis@example.test", "pw-test-val"))
    ctx_465 = calls[-1][5]
    assert isinstance(ctx_465, ssl.SSLContext)
    assert ctx_465.verify_mode == ssl.CERT_REQUIRED and ctx_465.check_hostname is True

    # 2. Explicit ssl_mode="ssl" on custom port uses SMTP_SSL with verified TLS context.
    ch_ssl = EmailChannel(
        {
            "host": "smtp.example.test",
            "port": 2465,
            "ssl_mode": "ssl",
            "username": "jarvis@example.test",
            "password_secret": "pw_ref",
            "from_addr": "jarvis@example.test",
            "to_addr": "owner@example.test",
        },
        secret_resolver=lambda k: "pw-test-val" if k == "pw_ref" else None,
    )
    assert ch_ssl.send("Hello SSL")["ok"] is True
    assert calls[-1][0] == "SMTP_SSL" and calls[-1][3] is False
    ctx_ssl = calls[-1][5]
    assert isinstance(ctx_ssl, ssl.SSLContext)
    assert ctx_ssl.verify_mode == ssl.CERT_REQUIRED and ctx_ssl.check_hostname is True

    # 3. Port 587 still uses SMTP + starttls(context=...) with verified TLS context.
    ch_587 = EmailChannel(
        {
            "host": "smtp.example.test",
            "port": 587,
            "username": "jarvis@example.test",
            "password_secret": "pw_ref",
            "from_addr": "jarvis@example.test",
            "to_addr": "owner@example.test",
        },
        secret_resolver=lambda k: "pw-test-val" if k == "pw_ref" else None,
    )
    assert ch_587.send("Hello 587")["ok"] is True
    assert calls[-1][:5] == ("SMTP", "smtp.example.test", 587, True, ("jarvis@example.test", "pw-test-val"))
    ctx_587 = calls[-1][5]
    assert isinstance(ctx_587, ssl.SSLContext)
    assert ctx_587.verify_mode == ssl.CERT_REQUIRED and ctx_587.check_hostname is True

    # 4. Missing vault password when username is set fails fast BEFORE opening SMTP!
    before_n = len(calls)
    ch_missing = EmailChannel(
        {
            "host": "smtp.example.test",
            "port": 587,
            "username": "jarvis@example.test",
            "password_secret": "missing_pw",
            "from_addr": "jarvis@example.test",
            "to_addr": "owner@example.test",
        },
        secret_resolver=lambda _k: None,
    )
    r_miss = ch_missing.send("Should fail fast")
    assert r_miss["ok"] is False
    assert "vault" in r_miss["detail"].lower()
    assert len(calls) == before_n

    # 5. Inbound allowlisted sender lacking DKIM/DMARC/SPF proof surfaces on GET /comm/channels.
    em = EmailMessage()
    em["From"] = "boss@example.test"
    em["To"] = "jarvis@example.test"
    em["Subject"] = "Unverified ping"
    em.set_content("Hello without auth header")
    raw_bytes = em.as_bytes()

    class _FakeIMAP:
        def login(self, u, p):
            return "OK", []

        def select(self, m):
            return "OK", [b"1"]

        def uid(self, cmd, *args):
            if cmd == "SEARCH":
                return "OK", [b"10"]
            return "OK", [(b"10 (RFC822)", raw_bytes), b")"]

        def logout(self):
            return "BYE", []

    monkeypatch.setattr("iron_jarvis.comm.channels._imap_connect", lambda h, p: _FakeIMAP())
    ch_in = EmailChannel(
        {
            "host": "smtp.example.test",
            "imap_host": "imap.example.test",
            "username": "jarvis@example.test",
            "password_secret": "pw_ref",
            "inbound_enabled": True,
            "allowed_senders": ["boss@example.test"],
        },
        secret_resolver=lambda _k: "pw-test-val",
    )
    msgs, _nxt = ch_in.poll(1)  # C9-B9: offset=0 seeds high-water UID; start at 1 to read UID 10
    assert len(msgs) == 1
    assert msgs[0].sender_id.startswith("unverified:")
    assert ch_in.last_unverified_at is not None
    assert ch_in.unverified_note and "Authentication-Results" in ch_in.unverified_note

    app = create_app(str(tmp_path / "home"))
    app.state.platform.notifier.add_channel("work_mail", ch_in)
    client = TestClient(app)
    channels = {c["name"]: c for c in client.get("/comm/channels").json()["channels"]}
    assert channels["work_mail"]["last_unverified_at"] == ch_in.last_unverified_at
    assert channels["work_mail"]["unverified_note"] == ch_in.unverified_note


@pytest.mark.asyncio
async def test_office_com_rot_uac_elevation_hint_and_non_windows_saved_file_guidance(monkeypatch):
    # 1. Non-Windows guidance points directly to saved-file tools (excel_edit, docx_edit, pptx_edit).
    monkeypatch.setattr(sys, "platform", "linux")
    assert "excel_edit" in EW.answer({"op": "look"})["error"]
    assert "docx_edit" in OW.answer({"op": "look", "app": "word"})["error"]
    assert "pptx_edit" in OW.answer({"op": "look", "app": "powerpoint"})["error"]
    assert "docx_edit" in OL._ask_worker({"op": "look"}, 1)["error"]
    assert "pptx_edit" in OL._ask_worker({"op": "look", "app": "powerpoint"}, 1)["error"]

    # 2. Simulated Windows COM ROT miss while Windows process detection sees Excel/Word/PowerPoint.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(OL, "apps_running", lambda: {"excel": True, "word": True, "powerpoint": True})
    monkeypatch.setattr(EW, "_running_office_processes", lambda: {"excel": True, "word": True, "powerpoint": True})
    monkeypatch.setattr(EW, "_apps", lambda: [])
    monkeypatch.setattr(OW, "_docs", lambda: ([], [], False))
    monkeypatch.setattr(OW, "_ppt", lambda: (None, [], []))
    monkeypatch.setattr(OW, "_active", lambda _pid: None)
    monkeypatch.setattr(OW, "_rot_powerpoint", lambda: None)

    ex_look = EW.op_look({})
    assert ex_look["excel_open"] is False and ex_look["process_running"] is True
    assert "privilege" in ex_look["hint"].lower() and "dialog" in ex_look["hint"].lower()
    with pytest.raises(EW.Refusal) as exc_ex:
        EW._find_book([], None)
    assert "privilege" in exc_ex.value.words.lower()

    wd_look = OW.op_look({})
    assert wd_look["word_open"] is False and wd_look["process_running"] is True
    assert "privilege" in wd_look["hint"].lower() and "dialog" in wd_look["hint"].lower()
    assert "privilege" in OL.render_look(wd_look).lower()

    ppt_look = OW.op_slides_look({})
    assert ppt_look["powerpoint_open"] is False and ppt_look["process_running"] is True
    assert "privilege" in ppt_look["hint"].lower() and "dialog" in ppt_look["hint"].lower()
    assert "privilege" in OL.render_slides_look(ppt_look).lower()

    # 3. office_live.now() surfaces the ROT-miss hint when apps_running() saw the process.
    async def _fake_ask(req, timeout):
        return {
            "ok": True,
            "excel": {"ok": True, "excel_open": False, "workbooks": []},
            "word": {"ok": True, "open": False, "running": False, "protected_view": []},
            "powerpoint": {"ok": True, "open": False},
        }

    monkeypatch.setattr(OL, "ask", _fake_ask)
    now_res = await OL.now()
    for app_key in ("excel", "word", "powerpoint"):
        assert now_res[app_key]["open"] is False
        assert "hint" in now_res[app_key] and "privilege" in now_res[app_key]["hint"].lower()
