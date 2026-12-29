"""v1.806.0: Office Core — confined zero-network data sandbox (``run_data_script``),
deterministic Office Deliverable Audit Engine (``audit_office_deliverables``),
and ``TurnDeliverables`` Office audit integration.

Every assertion here drives the real sandbox child process (via ``core/procs``),
real Office files on disk (``openpyxl``, ``python-docx``, ``python-pptx``,
``pypdf`` / ``fpdf2``), the real ``ToolRegistry``, ``egress.reaches_outside``,
``rehearsal.holds``, and ``TurnDeliverables``. All secret-shaped test tokens
are assembled from pieces at run time so no tracked file triggers secret alerts.
"""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

import openpyxl
import pytest

from iron_jarvis.deliverables import check as DC
from iron_jarvis.deliverables import office_audit as OA
from iron_jarvis.deliverables import scope as DS
from iron_jarvis.deliverables.turn import TurnDeliverables
from iron_jarvis.documents import data_sandbox as SB
from iron_jarvis.documents.excel_recalc import store_results
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.tools import rehearsal
from iron_jarvis.tools.base import ToolContext, ToolResult
from iron_jarvis.tools.permissions import PermissionEngine
from iron_jarvis.workmap.clients import ClientRoot, TurnWall
from iron_jarvis.workmap.clients.store import ClientMap

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


def _make_ctx(platform, ws: Path, *, rehearsal_id: str = "") -> ToolContext:
    return ToolContext(
        workspace=ws,
        session_id="sess-office-core",
        agent_run_id="run-office-core",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        rehearsal_id=rehearsal_id,
    )


def _make_docx(path: Path, paragraphs: list[str]) -> Path:
    from docx import Document

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    doc.save(str(path))
    return path


def _make_pptx(path: Path, slides_text: list[str | None]) -> Path:
    from pptx import Presentation

    prs = Presentation()
    blank_layout = prs.slide_layouts[6]
    title_layout = prs.slide_layouts[0]
    for txt in slides_text:
        if txt is None:
            prs.slides.add_slide(blank_layout)
        else:
            slide = prs.slides.add_slide(title_layout)
            slide.shapes.title.text = txt
    prs.save(str(path))
    return path


def _make_pdf(path: Path, pages_text: list[str]) -> Path:
    from fpdf import FPDF

    pdf = FPDF()
    for txt in pages_text:
        pdf.add_page()
        if txt:
            pdf.set_font("Helvetica", size=12)
            pdf.multi_cell(0, 8, txt)
    pdf.output(str(path))
    return path


# --------------------------------------------------------------------------- #
# 1. run_data_script: CSV -> formatted .xlsx -> automatic formula recalc
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_run_data_script_csv_to_xlsx_auto_recalculates_cached_totals(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "sales.csv").write_text(
        "Item,Qty,Price\nWidgets,4,12.50\nGadgets,3,25.00\nServices,2,100.00\n",
        encoding="utf-8",
        newline="\n",
    )
    ctx = _make_ctx(platform, ws)
    perms = PermissionEngine(platform.config.permissions)

    code = """
import csv
import openpyxl
from openpyxl.styles import Font

with (INPUT_DIR / "sales.csv").open(encoding="utf-8", newline="") as fh:
    rows = list(csv.DictReader(fh))

wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Summary"
ws.append(["Item", "Qty", "Price", "Line Total"])
for cell in ws[1]:
    cell.font = Font(bold=True)
for idx, row in enumerate(rows, start=2):
    ws.append([row["Item"], int(row["Qty"]), float(row["Price"]), f"=B{idx}*C{idx}"])
ws.append(["Grand Total", None, None, "=SUM(D2:D4)"])
out = OUTPUT_DIR / "sales_summary.xlsx"
wb.save(out)
print(f"Processed {len(rows)} rows")
"""

    res = await platform.registry.invoke(
        "run_data_script",
        {"code": code, "output_subdir": "outputs", "timeout_s": 30},
        ctx,
        perms,
    )
    assert res.ok, (res.error, res.output)
    assert "Processed 3 rows" in res.output
    out_xlsx = (ws / "outputs" / "sales_summary.xlsx").resolve()
    assert out_xlsx.is_file()
    assert str(out_xlsx) in res.output, "tool must report absolute output path"
    assert res.created_paths and str(out_xlsx) in res.created_paths
    assert res.data is not None
    assert res.data["formulas_recalculated"] == 4
    assert res.data["formula_errors"] == []

    # Verify real cached formula values via openpyxl data_only=True.
    wb_val = openpyxl.load_workbook(str(out_xlsx), data_only=True)
    try:
        s = wb_val["Summary"]
        assert s["D2"].value == 50
        assert s["D3"].value == 75
        assert s["D4"].value == 200
        assert s["D5"].value == 325
    finally:
        wb_val.close()


@pytest.mark.asyncio
async def test_run_data_script_reports_formula_errors_and_custom_output_subdir(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    code = """
import openpyxl
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Calc"
ws["A1"] = 10
ws["A2"] = 0
ws["A3"] = "=A1/A2"
wb.save(OUTPUT_DIR / "broken.xlsx")
"""
    res = await SB.run_data_script(code, ws, output_subdir="reports/q4")
    assert res.ok is True
    assert (ws / "reports" / "q4" / "broken.xlsx").is_file()
    assert any("Calc!A3" in e and "#DIV/0!" in e for e in res.formula_errors), res.formula_errors


@pytest.mark.parametrize(
    "bad_subdir",
    ["../escape", "a/../../b", "/abs", "C:\\abs", "\\\\host\\share", ".git", ".env", "CON", "sub/NUL", "a:stream"],
)
def test_sanitize_output_subdir_rejects_unsafe_paths(bad_subdir):
    with pytest.raises(ValueError):
        SB.sanitize_output_subdir(bad_subdir)


# --------------------------------------------------------------------------- #
# 2. run_data_script: confinement, zero-network, zero-subproc, timeout, Local only
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "import socket; socket.socket()",
        "import socket; socket.create_connection(('127.0.0.1', 80))",
        "import urllib.request; urllib.request.urlopen('http://example.com')",
        "import http.client; http.client.HTTPConnection('example.com').request('GET', '/')",
    ],
)
async def test_run_data_script_blocks_network_access(tmp_path, code):
    ws = tmp_path / "ws"
    ws.mkdir()
    res = await SB.run_data_script(code, ws)
    assert res.ok is False
    combined = f"{res.error}\n{res.stderr}"
    assert "PermissionError" in combined
    assert SB.NETWORK_DISABLED_MSG in combined


@pytest.mark.asyncio
async def test_run_data_script_strips_proxy_cloud_and_api_key_env_vars(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_tok = "sk" + "-ant-" + "sandboxtestvalue012345"
    env_base = {
        **dict(os.environ),
        "HTTP_PROXY": "http://127.0.0.1:9999",
        "HTTPS_PROXY": "http://127.0.0.1:9999",
        "ALL_PROXY": "socks5://127.0.0.1:1080",
        "OPENAI_API_KEY": fake_tok,
        "ANTHROPIC_API_KEY": fake_tok,
        "AWS_PROFILE": "prod-admin",
        "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/creds.json",
        "IRONJARVIS_TOKEN": "install-secret-value-123456",
        "SAFE_DATA_LABEL": "quarter-4",
    }
    code = """
import json, os
print(json.dumps(sorted(os.environ.keys())))
"""
    res = await SB.run_data_script(code, ws, env_base=env_base)
    assert res.ok, res.stderr
    for forbidden in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_PROFILE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "IRONJARVIS_TOKEN",
    ):
        assert forbidden not in res.stdout, f"{forbidden} leaked into sandbox env"
    assert "SAFE_DATA_LABEL" in res.stdout


@pytest.mark.asyncio
async def test_run_data_script_blocks_writes_outside_output_dir(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    src = ws / "source.csv"
    src.write_text("k,v\n1,2\n", encoding="utf-8", newline="\n")
    git_dir = ws / ".git"
    git_dir.mkdir()
    git_cfg = git_dir / "config"
    git_cfg.write_text("[core]\n", encoding="utf-8", newline="\n")
    outside = tmp_path / "outside.txt"

    # Attempt 1: overwrite source file inside INPUT_DIR
    r1 = await SB.run_data_script("(INPUT_DIR / 'source.csv').write_text('pwned')", ws)
    assert r1.ok is False and "PermissionError" in (r1.stderr + r1.error)
    assert src.read_text(encoding="utf-8") == "k,v\n1,2\n"

    # Attempt 2: modify .git/config
    r2 = await SB.run_data_script("(INPUT_DIR / '.git' / 'config').write_text('pwned')", ws)
    assert r2.ok is False and "PermissionError" in (r2.stderr + r2.error)
    assert git_cfg.read_text(encoding="utf-8") == "[core]\n"

    # Attempt 3: write outside workspace
    r3 = await SB.run_data_script(f"open({str(outside)!r}, 'w').write('escape')", ws)
    assert r3.ok is False and "PermissionError" in (r3.stderr + r3.error)
    assert not outside.exists()


@pytest.mark.asyncio
async def test_run_data_script_blocks_sensitive_and_outside_reads(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "other.txt"
    outside.write_text("outside-secret", encoding="utf-8")
    (ws / ".env").write_text("DB_PASS=abc", encoding="utf-8")
    (ws / ".env.local").write_text("DB_PASS=def", encoding="utf-8")
    (ws / "server.pem").write_text("pem-body", encoding="utf-8")
    (ws / "signing.key").write_text("key-body", encoding="utf-8")
    (ws / "secrets.json").write_text('{"a": 1}', encoding="utf-8")
    (ws / "id_rsa").write_text("ssh-body", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    for rel in (".env", ".env.local", "server.pem", "signing.key", "secrets.json", "id_rsa", ".git/config"):
        res = await SB.run_data_script(f"print((INPUT_DIR / {rel!r}).read_text())", ws)
        assert res.ok is False, f"expected {rel} read to be blocked"
        assert "PermissionError" in (res.stderr + res.error), (rel, res.stderr)

    res_out = await SB.run_data_script(f"print(open({str(outside)!r}).read())", ws)
    assert res_out.ok is False and "PermissionError" in (res_out.stderr + res_out.error)
    assert "outside-secret" not in res_out.stdout

    # Windows reserved name blocked
    res_con = await SB.run_data_script("open(OUTPUT_DIR / 'CON.txt', 'w').write('x')", ws)
    assert res_con.ok is False and "PermissionError" in (res_con.stderr + res_con.error)


@pytest.mark.asyncio
async def test_run_data_script_blocks_symlink_or_junction_escape(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "secret.txt").write_text("top-secret", encoding="utf-8")
    link = ws / "escape_link"

    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside_dir), str(link))
    else:
        os.symlink(str(outside_dir), str(link))

    r_read = await SB.run_data_script("print((INPUT_DIR / 'escape_link' / 'secret.txt').read_text())", ws)
    assert r_read.ok is False and "PermissionError" in (r_read.stderr + r_read.error)
    assert "top-secret" not in r_read.stdout


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        f"import subprocess; subprocess.Popen([{sys.executable!r}, '-c', 'print(1)'])",
        "import os; os.system('echo hi')",
        "import os; os.popen('echo hi')",
        "import ctypes; ctypes.CDLL('kernel32.dll' if __import__('os').name == 'nt' else 'libc.so.6')",
    ],
)
async def test_run_data_script_blocks_subprocesses_and_ctypes(tmp_path, code):
    ws = tmp_path / "ws"
    ws.mkdir()
    res = await SB.run_data_script(code, ws)
    assert res.ok is False
    assert "PermissionError" in (res.stderr + res.error), (code, res.stderr, res.error)


@pytest.mark.asyncio
async def test_run_data_script_enforces_timeout_and_masks_stderr(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    res = await SB.run_data_script("import time\ntime.sleep(10)\n", ws, timeout_s=1)
    assert res.ok is False
    assert res.timed_out is True
    assert "timed out" in res.error.lower()

    # Masked stderr on failure (secret built from pieces)
    tok = "gh" + "p_" + "ABCDEF1234567890abcdef123456"
    res_err = await SB.run_data_script(f"raise RuntimeError('leak ' + {tok!r})", ws)
    assert res_err.ok is False
    assert tok not in res_err.stderr
    assert tok not in res_err.error
    assert "ghp_***" in res_err.stderr


@pytest.mark.asyncio
async def test_run_data_script_works_under_local_only_and_is_held_in_rehearsal(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    tool = platform.registry.get("run_data_script")
    assert tool is not None
    assert egress.reaches_outside(tool, platform.registry) is False
    assert rehearsal.holds(tool) is True

    ws = tmp_path / "ws"
    ws.mkdir()
    perms = PermissionEngine(platform.config.permissions)

    # Local only: does NOT ask first and runs cleanly.
    with egress.local_only_scope(True):
        assert egress.asks_first(platform.registry, "run_data_script") is False
        res = await platform.registry.invoke(
            "run_data_script",
            {"code": "(OUTPUT_DIR / 'local.txt').write_text('ok', encoding='utf-8')\nprint('local ok')"},
            _make_ctx(platform, ws),
            perms,
        )
        assert res.ok, res.error
        assert (ws / "outputs" / "local.txt").read_text(encoding="utf-8") == "ok"

    # Rehearsal: held, writes nothing.
    res_reh = await platform.registry.invoke(
        "run_data_script",
        {"code": "(OUTPUT_DIR / 'should_not_exist.txt').write_text('x')"},
        _make_ctx(platform, ws, rehearsal_id="reh_v1806"),
        perms,
    )
    assert res_reh.ok and res_reh.output.startswith("Rehearsal: not done.")
    assert not (ws / "outputs" / "should_not_exist.txt").exists()


# --------------------------------------------------------------------------- #
# 3. audit_office_deliverables: Excel errors, corrupt/empty docs, leaks, clean
# --------------------------------------------------------------------------- #


def test_audit_office_catches_all_excel_formula_errors_and_empty_workbook(tmp_path):
    err_book = tmp_path / "errors.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = 10
    ws["A2"] = "abc"
    ws["D14"] = "=#REF!+1"
    ws["B2"] = "=1/0"
    ws["B3"] = "=A2+1"
    ws["B4"] = "=UNKNOWN_NAME+1"
    ws["B5"] = "=VLOOKUP(999, A1:A2, 1, FALSE)"
    ws["B6"] = "=SQRT(-1)"
    ws["B7"] = '=INDIRECT("A1")'
    ws["B8"] = "=SUM(A1:A1)"
    wb.save(err_book)

    report = OA.audit_office_deliverables([err_book], workspace=tmp_path)
    assert report.ok is False
    assert report.files_checked == 1
    assert report.formulas_checked == 8
    joined = "\n".join(report.formula_errors)
    assert "Summary!D14: #REF!" in joined
    assert "Summary!B2: #DIV/0!" in joined
    assert "Summary!B3: #VALUE!" in joined
    assert "Summary!B4: #NAME?" in joined
    assert "Summary!B5: #N/A" in joined
    assert "Summary!B6: #NUM!" in joined
    # Excel-only functions (e.g. INDIRECT, FILTER, SORT, UNIQUE, LET, LAMBDA)
    # are separated into additive `unverified_formulas` rather than false formula errors.
    assert "Summary!B7:" not in joined
    assert any("Summary!B7:" in u and "INDIRECT" in u for u in report.unverified_formulas)
    assert report.summary_line.startswith("Office check found 6 formula errors: ")
    assert "Summary!B2 (#DIV/0!)" in report.summary_line

    # Single-error workbook produces exact plain-English summary with Summary!D14 (#REF!).
    one_err = tmp_path / "one_ref.xlsx"
    wb_one = openpyxl.Workbook()
    ws_one = wb_one.active
    ws_one.title = "Summary"
    ws_one["D14"] = "=#REF!+1"
    wb_one.save(one_err)
    rep_one = OA.audit_office_deliverables([one_err], workspace=tmp_path)
    assert rep_one.ok is False
    assert rep_one.summary_line == "Office check found 1 formula error: Summary!D14 (#REF!)."

    # Empty workbook caught
    empty_book = tmp_path / "empty.xlsx"
    openpyxl.Workbook().save(empty_book)
    rep_empty = OA.audit_office_deliverables([empty_book], workspace=tmp_path)
    assert rep_empty.ok is False
    assert any("empty" in s.lower() for s in rep_empty.structural_issues)


def test_audit_office_catches_corrupt_and_empty_docx_pptx_pdf(tmp_path):
    # Corrupt .docx (not a zip)
    bad_docx = tmp_path / "corrupt.docx"
    bad_docx.write_bytes(b"not a zip file")
    r_bad_docx = OA.audit_office_deliverables([bad_docx], workspace=tmp_path)
    assert r_bad_docx.ok is False
    assert r_bad_docx.structural_issues

    # Corrupt XML inside valid ZIP .docx
    bad_xml_docx = tmp_path / "corrupt_xml.docx"
    with zipfile.ZipFile(bad_xml_docx, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document><unclosed>")
    r_bad_xml = OA.audit_office_deliverables([bad_xml_docx], workspace=tmp_path)
    assert r_bad_xml.ok is False
    assert any("corrupt XML" in s for s in r_bad_xml.structural_issues)

    # Empty .docx
    empty_docx = _make_docx(tmp_path / "empty.docx", [])
    r_empty_docx = OA.audit_office_deliverables([empty_docx], workspace=tmp_path)
    assert r_empty_docx.ok is False
    assert any("empty" in s.lower() for s in r_empty_docx.structural_issues)

    # .pptx with an empty slide
    deck_empty_slide = _make_pptx(tmp_path / "deck.pptx", ["Quarterly Review", None])
    r_deck = OA.audit_office_deliverables([deck_empty_slide], workspace=tmp_path)
    assert r_deck.ok is False
    assert any("slide 2 is empty" in s for s in r_deck.structural_issues)

    # Empty .pptx (0 slides)
    deck_zero = _make_pptx(tmp_path / "zero.pptx", [])
    r_zero = OA.audit_office_deliverables([deck_zero], workspace=tmp_path)
    assert r_zero.ok is False
    assert any("no slides" in s for s in r_zero.structural_issues)

    # Corrupt .pdf (bad header) & empty-page .pdf
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"hello world")
    r_bad_pdf = OA.audit_office_deliverables([bad_pdf], workspace=tmp_path)
    assert r_bad_pdf.ok is False

    empty_pdf = _make_pdf(tmp_path / "blank.pdf", [""])
    r_empty_pdf = OA.audit_office_deliverables([empty_pdf], workspace=tmp_path)
    assert r_empty_pdf.ok is False
    assert any("page 1 is empty" in s for s in r_empty_pdf.structural_issues)


def test_audit_office_catches_leaked_secrets_and_cross_client_wall_leaks(tmp_path):
    # Secret token built from pieces at runtime (never literal in tracked source)
    fake_secret = "sk" + "-ant-" + "api03_testvalue1234567890"
    secret_docx = _make_docx(tmp_path / "memo.docx", [f"Internal token: {fake_secret}"])
    rep = OA.audit_office_deliverables([secret_docx], workspace=tmp_path)
    assert rep.ok is False
    assert len(rep.leak_warnings) == 1
    assert "secret or credential" in rep.leak_warnings[0].lower()
    # Raw secret must NEVER appear in warnings or summary_line
    assert fake_secret not in rep.leak_warnings[0]
    assert fake_secret not in rep.summary_line

    # Client-wall cross-client leak check
    cmap = ClientMap(
        confirmed=(
            ClientRoot(client_id="c_lark", name="Larkspur", key="lark", folder=str(tmp_path / "Larkspur")),
            ClientRoot(client_id="c_moss", name="Mossgiel", key="moss", folder=str(tmp_path / "Mossgiel")),
        ),
        names={
            "c_lark": ("Larkspur", "larkspur", ("larkspur holdings",)),
            "c_moss": ("Mossgiel", "mossgiel", ("mossgiel group",)),
        },
    )
    wall = TurnWall(owner="client:c_lark", client=cmap.confirmed[0], ok=True, folder_key="lark")

    leaked_doc = _make_docx(tmp_path / "lark_memo.docx", ["Summary for Larkspur — copied from Mossgiel tax file."])
    rep_leak = OA.audit_office_deliverables([leaked_doc], workspace=tmp_path, client_wall=(wall, cmap))
    assert rep_leak.ok is False
    assert len(rep_leak.leak_warnings) == 1
    assert "another client" in rep_leak.leak_warnings[0].lower()
    # Never echo the other client's name in the warning
    assert "Mossgiel" not in rep_leak.leak_warnings[0]

    clean_doc = _make_docx(tmp_path / "lark_clean.docx", ["Summary for Larkspur Q4 accounts."])
    rep_clean = OA.audit_office_deliverables([clean_doc], workspace=tmp_path, client_wall=(wall, cmap))
    assert rep_clean.ok is True
    assert rep_clean.leak_warnings == []


def test_audit_office_passes_clean_bundle_with_accurate_formula_count(tmp_path):
    clean_xlsx = tmp_path / "clean.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws["A1"], ws["B1"] = "Q1", 100
    ws["A2"], ws["B2"] = "Q2", 200
    ws["A3"], ws["B3"] = "Total", "=SUM(B1:B2)"
    ws["A4"], ws["B4"] = "Double", "=B3*2"
    wb.save(clean_xlsx)
    store_results(clean_xlsx)

    clean_docx = _make_docx(tmp_path / "report.docx", ["Executive Summary", "Revenue grew 15%."])
    clean_pptx = _make_pptx(tmp_path / "slides.pptx", ["Overview", "Financial Highlights"])
    clean_pdf = _make_pdf(tmp_path / "brief.pdf", ["Page 1 executive brief."])

    rep = OA.audit_office_deliverables(
        [clean_xlsx, clean_docx, clean_pptx, clean_pdf], workspace=tmp_path
    )
    assert rep.ok is True
    assert rep.files_checked == 4
    assert rep.formulas_checked == 2
    assert rep.formula_errors == []
    assert rep.structural_issues == []
    assert rep.leak_warnings == []
    assert rep.summary_line == "Office check: 4 files verified, 2 formulas clean."


# --------------------------------------------------------------------------- #
# 4. TurnDeliverables: Office audit hook vs non-office byte-identity
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_turn_deliverables_triggers_office_audit_on_xlsx_and_guides_fix(tmp_path):
    root = tmp_path / "OfficeTask"
    out = root / "OUTPUT"
    out.mkdir(parents=True)
    msg = (
        "Build the budget workbook.\n\n"
        "## Deliverables\n"
        "1. `OUTPUT/budget.xlsx`\n"
        "2. `OUTPUT/notes.md`\n\n"
        "## Permissions\n"
        "- CREATE files only in `OUTPUT/`.\n"
    )
    dv = await TurnDeliverables.start([{"role": "user", "content": msg}], (root, True))
    assert dv is not None

    # Write both required files, but plant a #DIV/0! in Summary!B2.
    (out / "notes.md").write_text("# Notes\nDone.\n", encoding="utf-8", newline="\n")
    xlsx = out / "budget.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"], ws["B1"] = "Value", 100
    ws["A2"], ws["B2"] = "Ratio", "=B1/0"
    wb.save(xlsx)

    # Before finishing: end_note and open_now catch Summary!B2 (#DIV/0!).
    nudge = await dv.end_note(1, 10)
    assert "Summary!B2 (#DIV/0!)" in nudge, nudge
    assert dv.office_audit is not None and dv.office_audit.ok is False

    words, sig_broken = dv.open_now()
    assert "Summary!B2 (#DIV/0!)" in words and sig_broken

    # Final turn note surfaces the exact formula error too.
    note_broken = await dv.final()
    assert "Summary!B2 (#DIV/0!)" in note_broken, note_broken
    assert dv.office_audit is not None and dv.office_audit.ok is False
    assert dv.office_audit.formula_errors == ["Summary!B2: #DIV/0!"]

    # Now fix the formula and recalculate -> open_now clears and final() passes clean.
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Summary"
    ws2["A1"], ws2["B1"] = "Value", 100
    ws2["A2"], ws2["B2"] = "Ratio", "=B1/2"
    wb2.save(xlsx)
    store_results(xlsx)

    words_clean, sig_clean = dv.open_now()
    assert (words_clean, sig_clean) == ("", "")
    note_clean = await dv.final()
    assert "Office check: 1 file verified, 1 formula clean." in note_clean, note_clean
    assert "All 2 required files are on disk and open." in note_clean
    assert dv.office_audit is not None and dv.office_audit.ok is True


@pytest.mark.asyncio
async def test_turn_deliverables_is_byte_identical_for_non_office_deliverables(tmp_path, monkeypatch):
    root = tmp_path / "TextTask"
    out = root / "OUTPUT"
    out.mkdir(parents=True)
    msg = (
        "Write the reports.\n\n"
        "## Deliverables\n"
        "1. `OUTPUT/summary.md`\n"
        "2. `OUTPUT/log.txt`\n\n"
        "## Permissions\n"
        "- CREATE files only in `OUTPUT/`.\n"
    )
    dv = await TurnDeliverables.start([{"role": "user", "content": msg}], (root, True))
    assert dv is not None
    (out / "summary.md").write_text("# Summary\nClean.\n", encoding="utf-8", newline="\n")
    (out / "log.txt").write_text("ok\n", encoding="utf-8", newline="\n")

    # Prove audit_office_deliverables is NEVER invoked on non-office turns.
    def _boom(*_a, **_kw):
        raise AssertionError("office audit must not run on non-office turns")

    monkeypatch.setattr(DC, "audit_office_deliverables", _boom)

    assert await dv.end_note(1, 10) == ""
    assert dv.open_now() == ("", "")
    actual = await dv.final()
    expected = DC.final_note(dv.scope, DC.check_deliverables(dv.scope))
    assert actual == expected
    assert dv.office_audit is None


# --------------------------------------------------------------------------- #
# 5. Adversarial regression tests (review findings 1-8)                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_run_data_script_blocks_native_and_non_allowlisted_imports(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "pwned_outside.txt"

    blocked_snippets = [
        ("win32process", f"import win32process; win32process.CreateProcess(None, r'cmd.exe /c echo x > {outside}', None, None, False, 0, None, None, win32process.STARTUPINFO())"),
        ("win32file", "import win32file"),
        ("win32api", "import win32api"),
        ("winpty", "import winpty"),
        ("psutil", "import psutil"),
        ("cffi", "import cffi"),
        ("PIL", "import PIL.ImageGrab"),
        ("playwright", "import playwright"),
        ("iron_jarvis", "import iron_jarvis"),
        ("multiprocessing", "import multiprocessing"),
        ("ctypes", "import ctypes"),
    ]
    for mod, snippet in blocked_snippets:
        res = await SB.run_data_script(snippet, ws)
        assert res.ok is False, f"{mod} must be blocked"
        assert not outside.exists(), f"{mod} wrote outside workspace!"
        assert (
            "ImportError" in res.stderr
            or "ModuleNotFoundError" in res.stderr
            or "PermissionError" in res.stderr
        ), (mod, res.stderr)

    # Allowed pure-Python data/office packages + stdlib secrets still work cleanly.
    ok_code = """
import secrets
import openpyxl
import pypdf
import fpdf

wb = openpyxl.Workbook()
ws_sheet = wb.active
ws_sheet["A1"] = 7
ws_sheet["A2"] = "=A1*6"
wb.save(OUTPUT_DIR / "calc.xlsx")

pdf = fpdf.FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=12)
pdf.cell(text="Generated in sandbox " + secrets.token_hex(4))
pdf.output(str(OUTPUT_DIR / "out.pdf"))

reader = pypdf.PdfReader(str(OUTPUT_DIR / "out.pdf"))
print("pdf_pages:", len(reader.pages))
"""
    ok_res = await SB.run_data_script(ok_code, ws)
    assert ok_res.ok is True, ok_res.stderr or ok_res.error
    assert "pdf_pages: 1" in ok_res.stdout
    wb_val = openpyxl.load_workbook(ws / "outputs" / "calc.xlsx", data_only=True)
    try:
        assert wb_val.active["A2"].value == 42
    finally:
        wb_val.close()


@pytest.mark.asyncio
async def test_run_data_script_blocks_lxml_docx_pptx_bypass(tmp_path):
    import http.server
    import threading

    hits: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<ok/>")

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
        outside = tmp_path / "lxml_out.xml"

        for code in (
            f"from lxml import etree; etree.parse('http://127.0.0.1:{port}/exfil')",
            f"from lxml import etree; etree.ElementTree(etree.Element('a')).write({str(outside)!r})",
            "import docx",
            "import pptx",
        ):
            res = await SB.run_data_script(code, ws)
            assert res.ok is False, code
            assert "ImportError" in res.stderr or "ModuleNotFoundError" in res.stderr, res.stderr
        assert hits == [], f"sandbox reached local HTTP server: {hits}"
        assert not outside.exists()
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_run_data_script_blocks_unaudited_path_probes_and_smb_realpath(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("top secret outside!", encoding="utf-8")
    (ws / ".env").write_text("TOKEN=abc\n", encoding="utf-8")

    probes = [
        r'import os; os.path.realpath(r"\\evil\share\x")',
        r'import os; os.path.realpath(filename=r"\\evil\share\x")',
        r'import os; os.path.abspath(r"\\evil\share\x")',
        r'from pathlib import Path; Path(r"\\evil\share\x").resolve()',
        r'import os; os.path.realpath("//evil/share/x")',
        r'import os; os.path.realpath(r"\\?\UNC\evil\share\x")',
        r'import os; os.path.realpath(r"\\?\C:\Windows\win.ini")',
        r'import os; os.path.realpath(r"\\.\pipe\evil")',
        r'import os; os.path.realpath(r"\Windows\System32\drivers\etc\hosts")',
        r'import os; os.path.abspath(r"\Windows\System32\drivers\etc\hosts")',
        r'open(r"\Windows\System32\drivers\etc\hosts")',
        f"import os; print(os.stat({str(outside)!r}).st_size)",
        f"import os; print(os.lstat({str(outside)!r}).st_size)",
        f"import os; print(os.path.exists({str(outside)!r}))",
        f"import os; print(os.path.abspath({str(outside)!r}))",
        f"from pathlib import Path; print(Path({str(outside)!r}).resolve())",
        "import os; print(os.stat(str(INPUT_DIR / '.env')).st_size)",
    ]
    for code in probes:
        res = await SB.run_data_script(code, ws)
        assert res.ok is False, (code, res.stdout)
        assert "PermissionError" in res.stderr, (code, res.stderr)

    # Control: legitimate realpath / abspath / Path.resolve inside OUTPUT_DIR still work.
    ok_res = await SB.run_data_script(
        "import os\n"
        "p = OUTPUT_DIR / 'ok.txt'\n"
        "p.write_text('hi', encoding='utf-8')\n"
        "print(os.path.realpath(p))\n"
        "print(os.path.abspath(p))\n"
        "print(p.resolve())\n",
        ws,
    )
    assert ok_res.ok is True, ok_res.stderr or ok_res.error


@pytest.mark.asyncio
async def test_run_data_script_blocks_asyncio_open_connection_with_permission_error(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    for code in (
        "import asyncio; asyncio.run(asyncio.open_connection('127.0.0.1', 80))",
        "import asyncio\nasync def f():\n    await asyncio.open_connection('127.0.0.1', 80)\nasyncio.run(f())",
        "import asyncio; asyncio.new_event_loop()",
        "import asyncio; asyncio.get_event_loop_policy().new_event_loop()",
        "import asyncio; asyncio.start_server(None, '127.0.0.1', 0)",
        "import asyncio; asyncio.SelectorEventLoop()",
    ):
        res = await SB.run_data_script(code, ws)
        assert res.ok is False, code
        assert "PermissionError" in res.stderr, res.stderr
        assert SB.NETWORK_DISABLED_MSG in res.stderr, res.stderr
        assert "AttributeError" not in res.stderr, res.stderr
        assert "AttributeError" not in res.error, res.error


def test_audit_office_blocks_zip_bombs_shared_strings_and_cumulative_size(tmp_path):
    # 1. Single huge xl/sharedStrings.xml (~55 MB uncompressed, tiny on disk).
    bomb_ss = tmp_path / "shared_strings_bomb.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "hello"
    wb.save(bomb_ss)

    huge_ss = b'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>' + (b" " * (55 * 1024 * 1024)) + b"</t></si></sst>"
    bomb_ss_2 = tmp_path / "shared_strings_bomb_2.xlsx"
    with zipfile.ZipFile(bomb_ss, "r") as zin, zipfile.ZipFile(bomb_ss_2, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "xl/sharedStrings.xml":
                continue
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/sharedStrings.xml", huge_ss)

    rep_ss = OA.audit_office_deliverables([bomb_ss_2], workspace=tmp_path)
    assert rep_ss.ok is False
    assert any("too large" in s.lower() or "exceeds" in s.lower() for s in rep_ss.structural_issues), rep_ss.structural_issues

    # 2. Cumulative uncompressed bomb: 6 members x 10 MB = 60 MB (> 50 MB limit),
    # each individually under MAX_AUDIT_BYTES.
    bomb_cum = tmp_path / "cumulative_bomb.xlsx"
    chunk_10mb = b'<?xml version="1.0" encoding="UTF-8"?><worksheet>' + (b" " * (10 * 1024 * 1024)) + b"</worksheet>"
    with zipfile.ZipFile(bomb_ss, "r") as zin, zipfile.ZipFile(bomb_cum, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        for i in range(6):
            zout.writestr(f"xl/worksheets/extra{i}.xml", chunk_10mb)

    rep_cum = OA.audit_office_deliverables([bomb_cum], workspace=tmp_path)
    assert rep_cum.ok is False
    assert any("exceeds" in s.lower() or "too large" in s.lower() for s in rep_cum.structural_issues), rep_cum.structural_issues


def test_audit_office_allows_quoted_error_strings_in_formulas(tmp_path):
    xlsx = tmp_path / "quoted_errors.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Calc"
    ws["A1"] = 10
    ws["A2"] = 2
    ws["A3"] = '=IFERROR(A1/A2, "#DIV/0!")'
    ws["A4"] = '=IF(A1>0, "ok", "#REF!")'
    wb.save(xlsx)
    store_results(xlsx)

    rep = OA.audit_office_deliverables([xlsx], workspace=tmp_path)
    assert rep.ok is True, (rep.formula_errors, rep.structural_issues)
    assert rep.formula_errors == []
    assert rep.formulas_checked == 2

    # Control: unquoted #REF! inside a formula still triggers an error.
    bad = tmp_path / "unquoted_ref.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Calc"
    ws2["A1"] = "=#REF!+1"
    wb2.save(bad)
    rep_bad = OA.audit_office_deliverables([bad], workspace=tmp_path)
    assert rep_bad.ok is False
    assert any("Calc!A1" in e and "#REF!" in e for e in rep_bad.formula_errors)


def test_audit_office_handles_sparse_sheet_fast_without_cell_blowup(tmp_path):
    # 1. Sparse sheet with formula at Z15000 (390,000 dense coords, only 2 real cells).
    xlsx = tmp_path / "sparse.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sparse"
    ws["Z15000"] = 21
    ws["Z14999"] = "=Z15000*2"
    wb.save(xlsx)
    store_results(xlsx)

    rep = OA.audit_office_deliverables([xlsx], workspace=tmp_path, deadline_s=5.0)
    assert rep.ok is True, (rep.formula_errors, rep.structural_issues)
    assert rep.formulas_checked == 1
    assert rep.formula_errors == []

    # 2. Extreme sparse sheet with value at Z20000 (520,000 dense coords, only 1 real cell).
    xlsx_far = tmp_path / "sparse_far.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Far"
    ws2["Z20000"] = "tail value"
    wb2.save(xlsx_far)

    rep_far = OA.audit_office_deliverables([xlsx_far], workspace=tmp_path, deadline_s=5.0)
    assert rep_far.ok is True, (rep_far.formula_errors, rep_far.structural_issues)
    assert rep_far.formulas_checked == 0


@pytest.mark.asyncio
async def test_turn_deliverables_observe_ignores_read_only_office_inputs(tmp_path, monkeypatch):
    root = tmp_path / "NonOfficeTask"
    inp = root / "INPUT"
    out = root / "OUTPUT"
    inp.mkdir(parents=True)
    out.mkdir(parents=True)

    # Plant a broken Excel input inside read-only INPUT/.
    broken_in = inp / "broken.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "=1/0"
    wb.save(broken_in)

    msg = (
        "Read INPUT/broken.xlsx and write a markdown summary.\n\n"
        "## Deliverables\n"
        "1. `OUTPUT/summary.md`\n\n"
        "## Permissions\n"
        "- Do NOT edit anything in `INPUT/`.\n"
        "- CREATE files only in `OUTPUT/`.\n"
    )
    dv = await TurnDeliverables.start([{"role": "user", "content": msg}], (root, True))
    assert dv is not None
    (out / "summary.md").write_text("# Summary\nDone.\n", encoding="utf-8", newline="\n")

    # 1. Read tool returning abs_path to read-only input .xlsx.
    dv.observe(
        "read_document",
        {"path": "INPUT/broken.xlsx"},
        ToolResult(ok=True, output="ok", data={"abs_path": str(broken_in.resolve())}),
    )
    # 2. Write tool whose args["path"] is the input file and args["output_path"] is .md.
    dv.observe(
        "redact_pii",
        {"path": "INPUT/broken.xlsx", "output_path": "OUTPUT/summary.md"},
        ToolResult(ok=True, output="ok", data={}),
    )
    # 3. Non-in-place docx_edit with input path in INPUT/ and output in OUTPUT/.
    dv.observe(
        "docx_edit",
        {"path": "INPUT/broken.xlsx", "output": "OUTPUT/summary.md"},
        ToolResult(ok=True, output="ok", data={}),
    )
    assert dv._changed_office == []

    def _boom(*_a, **_kw):
        raise AssertionError("office audit must not run when only read-only office inputs were touched")

    monkeypatch.setattr(DC, "audit_office_deliverables", _boom)
    assert await dv.end_note(1, 10) == ""
    assert dv.open_now() == ("", "")
    actual = await dv.final()
    expected = DC.final_note(dv.scope, DC.check_deliverables(dv.scope))
    assert actual == expected
    assert dv.office_audit is None


@pytest.mark.asyncio
async def test_run_data_script_blocks_stdlib_named_pyd_hijack_and_preserves_refusal_reasons(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")

    os_loader_errors = (
        "not a valid Win32 application",
        "invalid ELF header",
        "file too short",
        "cannot open shared object",
        "ModuleNotFoundError",
    )

    # 1. Writing a fake stdlib-named native extension using the platform's real
    #    EXTENSION_SUFFIXES[0] (.pyd on Windows, .cpython-*.so on Linux) in
    #    OUTPUT_DIR and prepending OUTPUT_DIR to sys.path must be blocked by the
    #    audit hook BEFORE LoadLibraryExW / dlopen runs.
    hijack_syspath = """
import importlib.machinery
import os
import sys

ext_suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
# C13-B4 blocks winsound outright and C14-B8 blocks mmap outright; pick an
# unblocked stdlib native extension so this test continues exercising the
# audit-hook native-path hijack guard on both Windows and Linux.
candidates = ("unicodedata", "_bz2", "_lzma") if os.name == "nt" else ("unicodedata", "cmath", "array", "_bz2", "_lzma")
target_mod = next((m for m in candidates if m in sys.stdlib_module_names and m not in sys.modules), None)
assert target_mod is not None, f"no unloaded stdlib native module found in {candidates}"
magic = b"MZ" if os.name == "nt" else b"\\x7fELF"
(OUTPUT_DIR / f"{target_mod}{ext_suffix}").write_bytes(magic + b"\\x00" * 64)
sys.path.insert(0, str(OUTPUT_DIR))
__import__(target_mod)
"""
    r1 = await SB.run_data_script(hijack_syspath, ws)
    assert r1.ok is False
    assert "PermissionError" in r1.stderr, r1.stderr
    assert "Native library loading" in r1.stderr, r1.stderr
    for bad_msg in os_loader_errors:
        assert bad_msg not in r1.stderr, (bad_msg, r1.stderr)

    # 2. Direct ExtensionFileLoader targeting a forged extension in OUTPUT_DIR
    #    must also fail with PermissionError BEFORE load on both Windows and Linux.
    hijack_loader = """
import importlib.machinery
import importlib.util
import os

ext_suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
magic = b"MZ" if os.name == "nt" else b"\\x7fELF"
p = OUTPUT_DIR / f"json{ext_suffix}"
p.write_bytes(magic + b"\\x00" * 64)
loader = importlib.machinery.ExtensionFileLoader("json", str(p))
spec = importlib.util.spec_from_loader("json", loader)
loader.create_module(spec)
"""
    r2 = await SB.run_data_script(hijack_loader, ws)
    assert r2.ok is False
    assert "PermissionError" in r2.stderr, r2.stderr
    assert "Native library loading" in r2.stderr, r2.stderr
    for bad_msg in os_loader_errors:
        assert bad_msg not in r2.stderr, (bad_msg, r2.stderr)

    # 3. Direct ExtensionFileLoader targeting fontTools allowed name from OUTPUT_DIR
    #    must also be blocked BEFORE load on both Windows and Linux.
    hijack_ft = """
import importlib.machinery
import importlib.util
import os

ext_suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
magic = b"MZ" if os.name == "nt" else b"\\x7fELF"
p = OUTPUT_DIR / f"bezierTools{ext_suffix}"
p.write_bytes(magic + b"\\x00" * 64)
loader = importlib.machinery.ExtensionFileLoader("fontTools.misc.bezierTools", str(p))
spec = importlib.util.spec_from_loader("fontTools.misc.bezierTools", loader)
loader.create_module(spec)
"""
    r3 = await SB.run_data_script(hijack_ft, ws)
    assert r3.ok is False
    assert "PermissionError" in r3.stderr, r3.stderr
    assert "Native library loading" in r3.stderr, r3.stderr
    for bad_msg in os_loader_errors:
        assert bad_msg not in r3.stderr, (bad_msg, r3.stderr)

    # 4. Control: legitimate stdlib native extension (unicodedata) and allowlisted
    #    fontTools pure-math helper still import cleanly.
    r_ok = await SB.run_data_script(
        "import unicodedata\n"
        "from fontTools.misc.bezierTools import calcQuadraticBounds\n"
        "print(unicodedata.name('A'), calcQuadraticBounds((0, 0), (1, 2), (2, 0)))\n",
        ws,
    )
    assert r_ok.ok is True, r_ok.stderr
    assert "LATIN CAPITAL LETTER A" in r_ok.stdout

    # 5. Re-entrancy polish: refusal errors preserve exact clear reasons rather than
    #    wrapping as "Path could not be resolved safely".
    r_out = await SB.run_data_script(f"open({str(outside)!r}).read()", ws)
    assert r_out.ok is False
    assert "Reads outside INPUT_DIR are blocked" in r_out.stderr, r_out.stderr
    assert "Path could not be resolved safely" not in r_out.stderr

    r_env = await SB.run_data_script("open(INPUT_DIR / '.env').read()", ws)
    assert r_env.ok is False
    assert "Reading sensitive path is blocked" in r_env.stderr, r_env.stderr
    assert "Path could not be resolved safely" not in r_env.stderr

    r_write = await SB.run_data_script("open(INPUT_DIR / 'src.txt', 'w').write('x')", ws)
    assert r_write.ok is False
    assert "Writes outside OUTPUT_DIR are blocked" in r_write.stderr, r_write.stderr
    assert "Path could not be resolved safely" not in r_write.stderr


@pytest.mark.asyncio
async def test_run_data_script_refusal_messages_guide_to_builtin_office_tools(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()

    expected_guidance = [
        ("import docx", ("docx_edit", "word_live_", "write_document")),
        ("import pptx", ("pptx_edit", "slides_live_", "write_document")),
        ("from lxml import etree", ("xml.etree.ElementTree", "defusedxml", "excel_*")),
        ("from PIL import Image", ("view_image", "image_resize", "fpdf")),
        ("import pandas as pd", ("csv", "statistics", "decimal", "openpyxl", "excel_*")),
        ("import numpy as np", ("math", "statistics", "decimal", "openpyxl", "excel_*")),
    ]
    for code, expected_tokens in expected_guidance:
        res = await SB.run_data_script(code, ws)
        assert res.ok is False, f"{code} must remain strictly blocked"
        assert "ImportError" in res.stderr, (code, res.stderr)
        for token in expected_tokens:
            assert token in res.stderr, f"missing guidance token {token!r} for {code!r}: {res.stderr}"

    # Tool description explicitly guides the model to built-in Office tools and pure-Python libs.
    desc = SB.DataSandboxTool.description
    for token in ("openpyxl", "fpdf", "pypdf", "docx_edit", "word_live_", "pptx_edit", "excel_*"):
        assert token in desc, f"tool description missing {token!r}"


def test_data_sandbox_posix_simulation_fonttools_case_unc_dynload_and_unix_loop_close():
    """Falsifiable POSIX simulation unit test directly invoking the REAL
    `_build_guards` (real `_hook`, `_check_path`, `_guard_unaudited_fn`,
    `_stdlib_dynload_roots`) and `_patch_network_and_subproc` from
    `SB._BOOTSTRAP_SOURCE` under simulated Linux Python 3.12.16 semantics."""
    import posixpath
    import types

    src_no_main = SB._BOOTSTRAP_SOURCE.rsplit("\n_main()", 1)[0]
    ns: dict[str, object] = {}
    exec(compile(src_no_main, "<bootstrap_sim>", "exec"), ns, ns)

    symlink_paths: set[str] = set()

    def _posix_abs(p):
        s = str(p)
        if s.startswith("/"):
            return posixpath.normpath(s)
        return posixpath.normpath("/tmp/ws/" + s)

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
            normcase=lambda p: p,  # Linux normcase preserves case!
            basename=posixpath.basename,
            dirname=posixpath.dirname,
            join=posixpath.join,
            islink=lambda p: str(p) in symlink_paths,
        ),
    )
    fake_sys = types.SimpleNamespace(
        version_info=types.SimpleNamespace(major=3, minor=12),
        prefix="/home/runner/work/ij/.venv",
        base_prefix="/opt/hostedtoolcache/Python/3.12.16/x64",
        exec_prefix="/home/runner/work/ij/.venv",
        base_exec_prefix="/opt/hostedtoolcache/Python/3.12.16/x64",
        executable="/home/runner/work/ij/.venv/bin/python",
        path=["/home/runner/work/ij/.venv/lib/python3.12/site-packages"],
        stdlib_module_names=frozenset({"termios", "syslog", "unicodedata", "json", "os", "sys"}),
        modules={
            "_socket": types.SimpleNamespace(
                __file__="/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/lib-dynload/_socket.cpython-312-x86_64-linux-gnu.so"
            ),
        },
    )
    fake_sysconfig = types.SimpleNamespace(
        get_config_var=lambda k: "/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/lib-dynload" if k == "DESTSHARED" else None,
        get_path=lambda k: "/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12" if k in ("platstdlib", "stdlib") else None,
    )
    ns["os"] = fake_os
    ns["sys"] = fake_sys
    ns["sysconfig"] = fake_sysconfig
    ns["_REAL_ABSPATH"] = _posix_abs
    ns["_REAL_REALPATH"] = _posix_abs
    ns["_EXT_SUFFIXES"] = (".cpython-312-x86_64-linux-gnu.so", ".abi3.so", ".so")
    ns["_STDLIB"] = fake_sys.stdlib_module_names

    _check_path, hook, guard_unaudited_fn, rt_roots, dyn_roots = ns["_build_guards"](
        "/tmp/ws",
        "/tmp/ws/outputs",
        "/tmp/scratch",
        ["/home/runner/.ironjarvis"],
        ["/home/runner/src"],
        clean_sys_path=False,
    )

    # 1. POSIX lib-dynload root is included; site-packages / dist-packages / workspace / scratch are excluded.
    expected_dyn = "/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/lib-dynload"
    assert expected_dyn in dyn_roots, dyn_roots
    assert not any(r.endswith(("site-packages", "dist-packages")) for r in dyn_roots)
    assert not any(r.startswith(("/tmp/ws", "/tmp/scratch", "/home/runner/src")) for r in dyn_roots)

    # 2. REAL _hook accepts case-preserved Linux fontTools.misc.bezierTools and safe stdlib lib-dynload!
    linux_ft = "/home/runner/work/ij/.venv/lib/python3.12/site-packages/fontTools/misc/bezierTools.cpython-312-x86_64-linux-gnu.so"
    hook("import", ("fontTools.misc.bezierTools", linux_ft, None, None, None))
    linux_uc = f"{expected_dyn}/unicodedata.cpython-312-x86_64-linux-gnu.so"
    hook("import", ("unicodedata", linux_uc, None, None, None))
    # Blocked low-level POSIX stdlib module (termios) is refused even from lib-dynload (C3-B2).
    with pytest.raises((ImportError, PermissionError)):
        hook("import", ("termios", f"{expected_dyn}/termios.cpython-312-x86_64-linux-gnu.so", None, None, None))

    # 3. REAL _hook blocks attacker-planted .so files in OUTPUT_DIR/INPUT_DIR/scratch,
    #    symlinked .so files, and UNC/reserved names BEFORE dlopen!
    for evil_name, evil_path in (
        ("unicodedata", "/tmp/ws/outputs/unicodedata.cpython-312-x86_64-linux-gnu.so"),
        ("unicodedata", "/tmp/ws/unicodedata.cpython-312-x86_64-linux-gnu.so"),
        ("unicodedata", "/tmp/scratch/unicodedata.cpython-312-x86_64-linux-gnu.so"),
        ("fontTools.misc.bezierTools", "/tmp/ws/outputs/fontTools/misc/bezierTools.cpython-312-x86_64-linux-gnu.so"),
        ("fontTools.misc.bezierTools", r"\\evil\share\bezierTools.cpython-312-x86_64-linux-gnu.so"),
        ("fontTools.misc.bezierTools", "/home/runner/work/ij/.venv/lib/python3.12/site-packages/fontTools/misc/CON.so"),
    ):
        with pytest.raises(PermissionError, match="Native library loading"):
            hook("import", (evil_name, evil_path, None, None, None))

    symlink_paths.add(linux_ft)
    try:
        with pytest.raises(PermissionError, match="Native library loading"):
            hook("import", ("fontTools.misc.bezierTools", linux_ft, None, None, None))
    finally:
        symlink_paths.discard(linux_ft)

    # 4. REAL _guard_unaudited_fn wraps posixpath.realpath and blocks UNC / leading-backslash
    #    BEFORE underlying realpath ever runs on POSIX!
    called_underlying: list[str] = []

    def _spy_realpath(filename, *, strict=False):
        called_underlying.append(str(filename))
        return _posix_abs(filename)

    guarded_realpath = guard_unaudited_fn(_spy_realpath)
    for bad in (
        r"\\evil\share\x",
        "//evil/share/x",
        r"\\?\UNC\evil\share\x",
        r"\\?\C:\Windows\win.ini",
        r"\\.\pipe\evil",
        r"\??\C:\Windows\win.ini",
        r"\Windows\System32\drivers\etc\hosts",
        r"/\evil\share",
        r"\/evil/share",
    ):
        with pytest.raises(PermissionError, match="Network or device path"):
            guarded_realpath(bad)
    assert called_underlying == [], f"underlying posix realpath called on blocked path: {called_underlying}"
    assert guarded_realpath("/tmp/ws/outputs/ok.xlsx") == "/tmp/ws/outputs/ok.xlsx"

    # 5. REAL _patch_network_and_subproc guards _UnixSelectorEventLoop.close so a
    #    half-initialized loop missing _signal_handlers NEVER raises AttributeError!
    class _FakeBaseLoop:
        def close(self):
            pass

    class _FakeUnixLoop(_FakeBaseLoop):
        def __init__(self):
            raise PermissionError(SB.NETWORK_DISABLED_MSG)

        def close(self):
            super().close()
            for _sig in list(self._signal_handlers):
                pass

    fake_unix_mod = types.SimpleNamespace(_UnixSelectorEventLoop=_FakeUnixLoop)
    fake_policy_cls = type("_FakePolicy", (), {"new_event_loop": lambda self: _FakeUnixLoop()})
    fake_policy = fake_policy_cls()
    fake_events_mod = types.SimpleNamespace(
        new_event_loop=lambda: _FakeUnixLoop(),
        BaseDefaultEventLoopPolicy=fake_policy_cls,
    )
    fake_runners_mod = types.SimpleNamespace(run=lambda coro: None)
    fake_asyncio = types.SimpleNamespace(
        run=lambda coro: None,
        open_connection=lambda *a, **kw: None,
        start_server=lambda *a, **kw: None,
        open_unix_connection=lambda *a, **kw: None,
        start_unix_server=lambda *a, **kw: None,
        new_event_loop=lambda: _FakeUnixLoop(),
        get_event_loop_policy=lambda: fake_policy,
        BaseEventLoop=type("_FakeBaseEventLoop", (), {"create_connection": lambda *a: None, "sock_connect": lambda *a: None}),
    )
    fake_mods = {
        "asyncio.events": fake_events_mod,
        "asyncio.runners": fake_runners_mod,
        "asyncio.unix_events": fake_unix_mod,
        "asyncio.proactor_events": types.SimpleNamespace(),
        "asyncio.selector_events": types.SimpleNamespace(),
    }
    ns["asyncio"] = fake_asyncio
    ns["socket"] = types.SimpleNamespace(socket=object, socketpair=lambda: None)
    ns["urllib"] = types.SimpleNamespace(request=types.SimpleNamespace(urlopen=None, urlretrieve=None, OpenerDirector=type("OD", (), {})))
    ns["http"] = types.SimpleNamespace(client=types.SimpleNamespace(HTTPConnection=type("HC", (), {}), HTTPSConnection=type("HSC", (), {})))
    ns["subprocess"] = types.SimpleNamespace(Popen=object)
    ns["shutil"] = types.SimpleNamespace(which=lambda *a: None)
    ns["importlib"] = types.SimpleNamespace(import_module=lambda name: fake_mods[name])

    ns["_patch_network_and_subproc"]()

    with pytest.raises(PermissionError, match=SB.NETWORK_DISABLED_MSG):
        fake_asyncio.new_event_loop()
    with pytest.raises(PermissionError, match=SB.NETWORK_DISABLED_MSG):
        fake_policy.new_event_loop()
    half_init = _FakeUnixLoop.__new__(_FakeUnixLoop)
    assert not hasattr(half_init, "_signal_handlers")
    half_init.close()  # MUST NOT raise AttributeError!
    assert half_init._signal_handlers == {}
