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
from iron_jarvis.tools.base import ToolContext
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
    assert "Summary!B7:" in joined and "uncomputed formula blank" in joined
    assert report.summary_line.startswith("Office check found 7 formula errors: ")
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
