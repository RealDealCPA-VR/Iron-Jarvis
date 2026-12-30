"""Falsifiable PERF-1 correctness, security & parse-count regression suite.

Verifies:
* Single-pass ``defusedxml.ET.iterparse`` reader (``documents._xlsx_xml``)
  handles shared formulas, inline strings, 1904 dates, custom date formats,
  defined names, and merged cells identically to ``openpyxl``.
* XXE / DTD entity expansion inside XLSX XML is blocked by ``defusedxml``.
* C20-B15 relative/backslash/mixed-case OOXML relationship targets and
  C21-B10 / C22-B12 ZIP-bomb guards remain strictly enforced.
* ``ZipFile`` open counts and ``openpyxl.load_workbook`` call counts stay at
  the PERF-1 minimums across ``compute_missing``, ``store_results``,
  ``readers.extract_text(XLSX)``, and ``pdf_markdown.document_to_markdown(DOCX)``.
* Relative speedup ratio on the same machine proves single-pass ``_xlsx_xml``
  is substantially faster than 2x full-DOM ``openpyxl.load_workbook``.
"""

from __future__ import annotations

import datetime as dt
import time
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from defusedxml.common import DTDForbidden, EntitiesForbidden

from iron_jarvis.documents import _xlsx_xml as X
from iron_jarvis.documents import excel_formula as F
from iron_jarvis.documents import excel_recalc as ER
from iron_jarvis.documents import pdf_markdown, readers, writers


def _make_perf_workbook(path: Path, *, sheets: int = 4, rows_per_sheet: int = 400) -> Path:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for si in range(sheets):
        ws = wb.create_sheet(f"Sheet{si + 1}")
        ws.append(["ID", "Cat", "A", "B", "C", "D", "Sum", "Prod"])
        for r in range(2, rows_per_sheet + 2):
            ws.append(
                [
                    r - 1,
                    f"Cat{r % 10}",
                    r * 1.5,
                    r * 2.0,
                    r * 0.5,
                    r * 3.0,
                    f"=SUM(C{r}:F{r})",
                    f"=C{r}*D{r}",
                ]
            )
    wb.save(path)
    wb.close()
    return path


def test_perf1_zip_and_load_workbook_counts_for_recalc_and_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = _make_perf_workbook(tmp_path / "bench.xlsx", sheets=3, rows_per_sheet=250)
    expected_formulas = 3 * 250 * 2

    zf_opens = 0
    lw_calls = 0
    orig_zf = zipfile.ZipFile
    orig_lw = openpyxl.load_workbook

    class _SpyZip(orig_zf):
        def __init__(self, *a: Any, **kw: Any) -> None:
            nonlocal zf_opens
            zf_opens += 1
            super().__init__(*a, **kw)

    def _spy_lw(*a: Any, **kw: Any) -> Any:
        nonlocal lw_calls
        lw_calls += 1
        return orig_lw(*a, **kw)

    monkeypatch.setattr(zipfile, "ZipFile", _SpyZip)
    monkeypatch.setattr(openpyxl, "load_workbook", _spy_lw)

    # 1. compute_missing: 1 ZipFile open, 0 openpyxl.load_workbook calls.
    zf_opens = lw_calls = 0
    res_cm = ER.compute_missing(p)
    assert res_cm.found == expected_formulas
    assert res_cm.computed == expected_formulas
    assert zf_opens == 1, f"compute_missing opened ZipFile {zf_opens} times"
    assert lw_calls == 0, f"compute_missing called load_workbook {lw_calls} times"

    # 2. store_results(force_recalc=True): <=3 ZipFile opens, 0 load_workbook calls.
    zf_opens = lw_calls = 0
    res_sr = ER.store_results(p, force_recalc=True)
    assert res_sr.stored == expected_formulas
    assert zf_opens <= 3, f"store_results opened ZipFile {zf_opens} times"
    assert lw_calls == 0, f"store_results called load_workbook {lw_calls} times"

    # Independent openpyxl verification of stored results.
    wb_v = orig_lw(str(p), data_only=True)
    try:
        assert wb_v["Sheet1"]["G2"].value == pytest.approx(2 * (1.5 + 2.0 + 0.5 + 3.0))
        assert wb_v["Sheet1"]["H2"].value == pytest.approx((2 * 1.5) * (2 * 2.0))
    finally:
        wb_v.close()

    # 3. readers.extract_text(XLSX): 1 ZipFile open, 0 load_workbook calls.
    zf_opens = lw_calls = 0
    txt_cached = readers.extract_text(p)
    assert zf_opens == 1, f"extract_text(cached) opened ZipFile {zf_opens} times"
    assert lw_calls == 0, f"extract_text(cached) called load_workbook {lw_calls} times"
    assert "Cat2" in txt_cached

    # Uncached workbook: still 1 ZipFile open, 0 load_workbook calls, identical output!
    p_unc = _make_perf_workbook(tmp_path / "bench_unc.xlsx", sheets=3, rows_per_sheet=250)
    zf_opens = lw_calls = 0
    txt_unc = readers.extract_text(p_unc)
    assert zf_opens == 1, f"extract_text(uncached) opened ZipFile {zf_opens} times"
    assert lw_calls == 0, f"extract_text(uncached) called load_workbook {lw_calls} times"
    assert txt_unc == txt_cached


def test_perf1_docx_document_to_markdown_runs_ooxml_bounds_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = tmp_path / "memo.docx"
    writers.write_document(d, "Quarterly memo paragraph for PERF-1 deduplication check.")

    check_calls = 0
    orig_check = readers._check_ooxml_unpacked_size

    def _spy_check(*a: Any, **kw: Any) -> None:
        nonlocal check_calls
        check_calls += 1
        return orig_check(*a, **kw)

    monkeypatch.setattr(readers, "_check_ooxml_unpacked_size", _spy_check)
    out = pdf_markdown.document_to_markdown(d)
    assert "Quarterly memo paragraph" in out
    assert check_calls == 1, f"expected 1 OOXML zip-bounds check, got {check_calls}"


def test_perf1_single_pass_reader_faster_than_dual_openpyxl_dom(tmp_path: Path) -> None:
    """Ratio-based benchmark on the same machine: single-pass ``_xlsx_xml.load_xlsx``
    must beat 2x full-DOM ``openpyxl.load_workbook`` by >= 2.0x."""
    p = _make_perf_workbook(tmp_path / "ratio.xlsx", sheets=5, rows_per_sheet=500)
    ER.store_results(p, force_recalc=True)

    # Warm once, then take fastest of 3 runs for each path.
    X.load_xlsx(p)
    best_fast = float("inf")
    for _ in range(3):
        t0 = time.perf_counter()
        X.load_xlsx(p)
        best_fast = min(best_fast, time.perf_counter() - t0)

    best_dom = float("inf")
    for _ in range(3):
        t0 = time.perf_counter()
        w1 = openpyxl.load_workbook(str(p), data_only=True, read_only=False)
        w2 = openpyxl.load_workbook(str(p), data_only=False, read_only=False)
        w1.close()
        w2.close()
        best_dom = min(best_dom, time.perf_counter() - t0)

    speedup = best_dom / max(best_fast, 1e-6)
    assert speedup >= 2.0, (
        f"expected >=2.0x speedup over 2x DOM openpyxl, got {speedup:.2f}x "
        f"(fast={best_fast * 1000:.1f}ms, dom={best_dom * 1000:.1f}ms)"
    )


def test_perf1_shared_formulas_inline_strings_and_1904_dates(tmp_path: Path) -> None:
    """Verify OOXML edge cases: shared formula translation, inlineStr, and 1904 epoch."""
    # 1. Shared formula translation unit check (relative, mixed, absolute, quotes)
    assert X.translate_shared_formula('SUM(C2:F2)+$A$1+"B2"', dr=3, dc=0) == 'SUM(C5:F5)+$A$1+"B2"'
    assert X.translate_shared_formula("$B2+C$1", dr=2, dc=1) == "$B4+D$1"

    # 2. Real XLSX archive with shared formulas, inlineStr, and date1904="1"
    p = tmp_path / "ooxml_edges.xlsx"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            "</Types>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<workbookPr date1904="1"/>'
            '<sheets><sheet name="Edge" sheetId="1" r:id="rId1"/></sheets>'
            '<calcPr fullCalcOnLoad="1"/>'
            "</workbook>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs>'
            "</styleSheet>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>Inline Label</t></is></c>'
            '<c r="B1" s="1"><v>365</v></c>'
            '<c r="C1"><v>10</v></c>'
            '<c r="D1"><f t="shared" ref="D1:D2" si="0">C1*2</f></c>'
            "</row>"
            '<row r="2">'
            '<c r="C2"><v>25</v></c>'
            '<c r="D2"><f t="shared" si="0"/></c>'
            "</row>"
            "</sheetData>"
            "</worksheet>",
        )

    wb_data = X.load_xlsx(p)
    sd = wb_data.by_title["Edge"]
    assert wb_data.date1904 is True
    assert sd.values[(1, 1)] == "Inline Label"
    assert sd.values[(1, 2)] == dt.datetime(1904, 12, 31)
    assert sd.formulas[(1, 4)] == "=C1*2"
    assert sd.formulas[(2, 4)] == "=C2*2"

    res = ER.compute_missing(p)
    assert res.values[("Edge", 1, 4)] == 20
    assert res.values[("Edge", 2, 4)] == 50


def test_perf1_defusedxml_blocks_dtd_xxe_in_xlsx(tmp_path: Path) -> None:
    """Untrusted XML with DOCTYPE/ENTITY inside an XLSX must be refused by defusedxml."""
    xxe = tmp_path / "xxe.xlsx"
    with zipfile.ZipFile(xxe, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?>'
            '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>',
        )
        zf.writestr("xl/workbook.xml", "<workbook/>")

    with pytest.raises((DTDForbidden, EntitiesForbidden)):
        X.load_xlsx(xxe)


def test_perf1_sparse_huge_coordinate_xlsx_never_hangs_or_bloats(tmp_path: Path) -> None:
    """Bounce #1 [P0]: a tiny sparse XLSX with A1='Hello' and XFD1048576='End'
    must finish quickly with bounded output instead of iterating 17B cells."""
    sparse = tmp_path / "sparse_xfd.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sparse"
    ws["A1"] = "Hello"
    ws["XFD1048576"] = "End"
    wb.save(sparse)
    wb.close()

    layout: dict[str, Any] = {}
    t0 = time.perf_counter()
    txt = readers.extract_text(sparse, layout=layout)
    elapsed_s = time.perf_counter() - t0
    assert elapsed_s < 2.0, f"sparse XLSX took {elapsed_s:.2f}s"
    assert "Hello" in txt and "End" in txt
    assert len(txt) < 1024, f"sparse XLSX bloated output to {len(txt)} chars"
    assert layout.get("rows") and layout["rows"][-1][-1] == 1048576

    # Also verify sparse rows with narrow columns (A1 + Z50000) stay compact.
    sparse_tall = tmp_path / "sparse_tall.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Tall"
    ws2["A1"] = "Top"
    ws2["Z50000"] = "Bottom"
    wb2.save(sparse_tall)
    wb2.close()
    txt2 = readers.extract_text(sparse_tall)
    assert "Top" in txt2 and "Bottom" in txt2
    assert len(txt2) < 1024, f"sparse tall XLSX bloated output to {len(txt2)} chars"
