"""Falsifiable CPA spreadsheet accuracy suite covering H1, H2, and H3.

* H1: ``SUMIFS``/``SUMIF``/``COUNTIF``/``COUNTIFS``/``AVERAGEIF`` on ISO & US
  date strings, currency, accounting negatives, and percents; ``DAYS``,
  ``EOMONTH``, ``EDATE``, ``YEAR``, ``MONTH``, ``DAY`` accepting date strings
  (including through ``calculate`` tool).
* H2: ``INDEX(range, 0, col)`` / ``INDEX(range, row, 0)`` / omitted slice;
  5- and 6-arg ``XLOOKUP`` with literal exact default (no wildcards for
  ``match_mode=0``); explicit 3D cross-sheet ranges (``Jan!B1:Mar!B1`` and
  ``Jan:Mar!B1``) — never silently dropping the second sheet.
* H3: ``writers.write_document`` currency/accounting/percent numeric coercion
  with Excel number formats (so ``=SUM(...)`` computes accurately instead of
  returning 0) while preserving leading-zero IDs, >15-digit accounts, and
  C20-B4 CSV safety; ``VALUE("($1,234.50)")``; merged-cell resolution in
  ``excel_query``, ``excel_read``, and ``readers.extract_text``; recalculated
  values in ``readers._read_xlsx`` with raw-formula fallback only when
  uncomputable.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
from pathlib import Path

import openpyxl
import pytest

from iron_jarvis.documents import calculate_tool, excel_formula as F
from iron_jarvis.documents import excel_tools, readers, writers
from iron_jarvis.tools.base import ToolContext


def _ctx(ws: Path) -> ToolContext:
    return ToolContext(
        workspace=ws,
        session_id="s-acc",
        agent_run_id="r-acc",
        config=None,
        event_bus=None,
        engine=None,
    )


# --------------------------------------------------------------------------- #
# H1: Date, currency, accounting & percent criteria + date functions on text
# --------------------------------------------------------------------------- #


def _make_h1_workbook(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tx"
    ws.append(["Date", "Client", "Category", "Amount", "Rate"])
    rows = [
        (dt.date(2025, 12, 15), "Alpha", "Consulting", 5000.0, 0.05),
        (dt.date(2026, 1, 10), "Bravo", "Consulting", 12000.0, 0.0725),
        (dt.date(2026, 2, 14), "Charlie", "Tax", 8000.75, 0.10),
        (dt.date(2026, 3, 20), "Delta", "Audit", 6600.0, 0.0725),
        (dt.date(2026, 3, 25), "Echo", "Refund", -2500.0, 0.0725),
        (dt.date(2026, 4, 5), "Foxtrot", "Consulting", 10000.0, 0.12),
    ]
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    wb.close()
    return path


def test_h1_criteria_dates_currency_accounting_and_percents(tmp_path: Path) -> None:
    p = _make_h1_workbook(tmp_path / "h1.xlsx")
    grid = F.Grid(p)
    try:
        # Q1 2026 (Jan 10 + Feb 14 + Mar 20 + Mar 25 = 12000 + 8000.75 + 6600 - 2500 = 24100.75)
        iso_q1 = F.evaluate_formula(
            '=SUMIFS(D2:D7, A2:A7, ">=2026-01-01", A2:A7, "<=2026-03-31")', grid, "Tx"
        )
        assert iso_q1 == pytest.approx(24100.75, abs=1e-9)

        us_q1 = F.evaluate_formula(
            '=SUMIFS(D2:D7, A2:A7, ">=1/1/2026", A2:A7, "<=3/31/2026")', grid, "Tx"
        )
        assert us_q1 == pytest.approx(24100.75, abs=1e-9)

        # COUNTIF excludes 2025-12-15 -> 5 rows in 2026
        cnt_2026 = F.evaluate_formula('=COUNTIF(A2:A7, ">=2026-01-01")', grid, "Tx")
        assert cnt_2026 == 5.0

        # Currency criteria: 12000 + 8000.75 + 10000 = 30000.75
        sum_ge_8k = F.evaluate_formula('=SUMIF(D2:D7, ">=$8,000")', grid, "Tx")
        assert sum_ge_8k == pytest.approx(30000.75, abs=1e-9)

        # Accounting negative criterion: matches -2500.0
        cnt_neg = F.evaluate_formula('=COUNTIF(D2:D7, "=($2,500.00)")', grid, "Tx")
        assert cnt_neg == 1.0
        sum_lt_neg1k = F.evaluate_formula('=SUMIF(D2:D7, "<(1,000)")', grid, "Tx")
        assert sum_lt_neg1k == pytest.approx(-2500.0, abs=1e-9)

        # Percent criteria: Rate >= 10% -> 8000.75 + 10000 = 18000.75
        sum_pct = F.evaluate_formula('=SUMIF(E2:E7, ">=10%", D2:D7)', grid, "Tx")
        assert sum_pct == pytest.approx(18000.75, abs=1e-9)
        cnt_rate = F.evaluate_formula('=COUNTIF(E2:E7, "=7.25%")', grid, "Tx")
        assert cnt_rate == 3.0
    finally:
        grid.close()


def test_h1_date_functions_accept_iso_and_us_date_strings(tmp_path: Path) -> None:
    assert F.calculate('=DAYS("2026-04-15", "2026-01-01")') == 104.0
    assert F.calculate('=DAYS("4/15/2026", "1/1/2026")') == 104.0
    assert F.calculate('=EOMONTH("2026-01-15", 1)') == 46081.0
    assert F.calculate('=EDATE("2026-01-15", 3)') == F.to_serial(dt.date(2026, 4, 15))
    assert F.calculate('=YEAR("2026-03-15")') == 2026.0
    assert F.calculate('=MONTH("3/15/2026")') == 3.0
    assert F.calculate('=DAY("2026-03-15")') == 15.0

    # Invalid calendar dates and non-date strings still raise #VALUE!
    for bad in ('=DAYS("2026-02-30", "2026-01-01")', '=EOMONTH("not-a-date", 1)', '=VALUE("nan")'):
        with pytest.raises(F.ExcelError) as exc_info:
            F.calculate(bad)
        assert exc_info.value.code == "#VALUE!"

    # Also works end-to-end inside CalculateTool.
    res = asyncio.run(
        calculate_tool.CalculateTool().execute(
            {"expression": '=DAYS("2026-04-15", "2026-01-01")'}, _ctx(tmp_path)
        )
    )
    assert res.ok, res.error
    assert "104" in res.output


# --------------------------------------------------------------------------- #
# H2: INDEX slices, 5/6-arg XLOOKUP exact-default, and 3D cross-sheet ranges
# --------------------------------------------------------------------------- #


def _make_h2_workbook(path: Path) -> Path:
    wb = openpyxl.Workbook()
    q = wb.active
    q.title = "Quarterly"
    q.append(["Line", "Q1", "Q2", "Q3", "Q4"])
    q.append(["Tax", 10000, 12000, 15000, 14000])
    q.append(["Audit", 20000, 22000, 25000, 30000])
    q.append(["Advisory", 8000, 7000, 9000, 11000])

    br = wb.create_sheet("Brackets")
    br.append(["Min", "Rate"])
    for row in [(0, 0.10), (40000, 0.12), (60000, 0.22), (100000, 0.24)]:
        br.append(list(row))

    tx = wb.create_sheet("Tx")
    tx.append(["Date", "Client", "Cat", "Amt"])
    for row in [
        ("2026-01-01", "A", "Consulting", 5000),
        ("2026-02-01", "B", "Tax", 8000),
        ("2026-03-01", "C", "Consulting", 12000),
        ("2026-04-01", "D", "Con*", 999),
    ]:
        tx.append(list(row))

    for name, val in [("Jan", 100), ("Feb", 200), ("Mar", 300)]:
        ms = wb.create_sheet(name)
        ms["B1"] = val
        ms["B2"] = val * 2

    wb.save(path)
    wb.close()
    return path


def test_h2_index_whole_row_col_and_omitted_slices(tmp_path: Path) -> None:
    grid = F.Grid(_make_h2_workbook(tmp_path / "h2.xlsx"))
    try:
        q3_sum = F.evaluate_formula(
            '=SUM(INDEX(Quarterly!B2:E4, 0, MATCH("Q3", Quarterly!B1:E1, 0)))',
            grid,
            "Quarterly",
        )
        assert q3_sum == 49000.0

        audit_sum = F.evaluate_formula(
            '=SUM(INDEX(Quarterly!B2:E4, MATCH("Audit", Quarterly!A2:A4, 0), 0))',
            grid,
            "Quarterly",
        )
        assert audit_sum == 97000.0

        q2_avg = F.evaluate_formula("=AVERAGE(INDEX(Quarterly!B2:E4, , 2))", grid, "Quarterly")
        assert math.isclose(q2_avg, (12000 + 22000 + 7000) / 3.0, rel_tol=1e-12)

        all_sum = F.evaluate_formula("=SUM(INDEX(Quarterly!B2:E4, 0, 0))", grid, "Quarterly")
        assert all_sum == 183000.0

        # Out of bounds -> #REF!, negative -> #VALUE!
        with pytest.raises(F.ExcelError) as e_ref:
            F.evaluate_formula("=SUM(INDEX(Quarterly!B2:E4, 0, 9))", grid, "Quarterly")
        assert e_ref.value.code == "#REF!"
        with pytest.raises(F.ExcelError) as e_val:
            F.evaluate_formula("=INDEX(Quarterly!B2:E4, -1, 1)", grid, "Quarterly")
        assert e_val.value.code == "#VALUE!"
    finally:
        grid.close()


def test_h2_xlookup_match_modes_search_modes_and_exact_no_wildcard_default(tmp_path: Path) -> None:
    grid = F.Grid(_make_h2_workbook(tmp_path / "h2.xlsx"))
    try:
        # 5th arg: match_mode=-1 (exact or next smaller) -> tax bracket lookup
        assert F.evaluate_formula(
            "=XLOOKUP(75000, Brackets!A2:A5, Brackets!B2:B5, 0, -1)", grid, "Quarterly"
        ) == pytest.approx(0.22)
        # match_mode=1 (exact or next larger)
        assert F.evaluate_formula(
            "=XLOOKUP(75000, Brackets!A2:A5, Brackets!B2:B5, 0, 1)", grid, "Quarterly"
        ) == pytest.approx(0.24)
        # 6th arg: search_mode=-1 (last-to-first)
        assert F.evaluate_formula(
            '=XLOOKUP("Consulting", Tx!C2:C4, Tx!D2:D4, 0, 0, -1)', grid, "Quarterly"
        ) == 12000.0
        # Default match_mode=0 does NOT apply wildcards!
        assert F.evaluate_formula(
            '=XLOOKUP("Con*", Tx!C2:C4, Tx!D2:D4, "NOT_FOUND")', grid, "Quarterly"
        ) == "NOT_FOUND"
        # Literal "Con*" matches literal "Con*" in default mode=0
        assert F.evaluate_formula(
            '=XLOOKUP("Con*", Tx!C2:C5, Tx!D2:D5, "NOT_FOUND")', grid, "Quarterly"
        ) == 999.0
        # Explicit match_mode=2 enables wildcards (and respects search_mode=-1)
        assert F.evaluate_formula(
            '=XLOOKUP("Con*", Tx!C2:C4, Tx!D2:D4, "NOT_FOUND", 2)', grid, "Quarterly"
        ) == 5000.0
        assert F.evaluate_formula(
            '=XLOOKUP("Con*", Tx!C2:C4, Tx!D2:D4, "NOT_FOUND", 2, -1)', grid, "Quarterly"
        ) == 12000.0
        # Binary ascending search_mode=2
        assert F.evaluate_formula(
            "=XLOOKUP(60000, Brackets!A2:A5, Brackets!B2:B5, 0, 0, 2)", grid, "Quarterly"
        ) == pytest.approx(0.22)
        # 2D return array returns matching row slice
        assert F.evaluate_formula(
            '=SUM(XLOOKUP("Audit", Quarterly!A2:A4, Quarterly!B2:E4))', grid, "Quarterly"
        ) == 97000.0
        # Invalid match_mode / wildcard+binary combination rejected cleanly
        with pytest.raises(F.ExcelError) as exc_bad:
            F.evaluate_formula('=XLOOKUP("Con*", Tx!C2:C4, Tx!D2:D4, 0, 2, 2)', grid, "Quarterly")
        assert exc_bad.value.code == "#VALUE!"
    finally:
        grid.close()


def test_h2_3d_cross_sheet_ranges_never_silently_drop_end_sheet(tmp_path: Path) -> None:
    grid = F.Grid(_make_h2_workbook(tmp_path / "h2.xlsx"))
    try:
        # Both Jan!B1:Mar!B1 and native Excel Jan:Mar!B1 sum across Jan, Feb, Mar
        assert F.evaluate_formula("=SUM(Jan!B1:Mar!B1)", grid, "Quarterly") == 600.0
        assert F.evaluate_formula("=SUM(Jan:Mar!B1)", grid, "Quarterly") == 600.0
        assert F.evaluate_formula("=SUM(Jan:Mar!B1:B2)", grid, "Quarterly") == 1800.0
        assert F.evaluate_formula("=AVERAGE(Jan!B1:Mar!B1)", grid, "Quarterly") == 200.0
        assert F.evaluate_formula("=COUNT(Jan!B1:Mar!B1)", grid, "Quarterly") == 3.0

        # Unknown sheet in 3D range raises explicit FormulaError (never silently 100.0)
        with pytest.raises(F.FormulaError, match="no sheet named"):
            F.evaluate_formula("=SUM(Jan!B1:Nope!B1)", grid, "Quarterly")

        # 3D range in non-3D function raises explicit FormulaError
        with pytest.raises(F.FormulaError, match="3D"):
            F.evaluate_formula("=INDEX(Jan!B1:Mar!B1, 1, 1)", grid, "Quarterly")
    finally:
        grid.close()


def test_h2_3d_ranges_with_cell_like_sheet_names_q1_to_q4(tmp_path: Path) -> None:
    """Bounce #2 [P0]: cell-like sheet names (Q1:Q4!B2, Q4:Q1!B2, Q1:Q4!B2:C2,
    FY1:FY4!A1) must resolve as 3D cross-sheet ranges, never as 2D ranges on
    the active sheet."""
    p = tmp_path / "q1_q4.xlsx"
    wb = openpyxl.Workbook()
    summ = wb.active
    summ.title = "Summary"
    summ["B2"] = 99999  # sentinel on active sheet that must NOT be summed
    for idx, (qname, fyname) in enumerate(
        [("Q1", "FY1"), ("Q2", "FY2"), ("Q3", "FY3"), ("Q4", "FY4")], start=1
    ):
        qs = wb.create_sheet(qname)
        qs["B2"] = idx * 100
        qs["C2"] = idx * 1000
        fys = wb.create_sheet(fyname)
        fys["A1"] = idx * 10
    wb.save(p)
    wb.close()

    grid = F.Grid(p)
    try:
        assert F.evaluate_formula("=SUM(Q1:Q4!B2)", grid, "Summary") == 1000.0
        assert F.evaluate_formula("=SUM(Q4:Q1!B2)", grid, "Summary") == 1000.0
        assert F.evaluate_formula("=SUM(Q1:Q4!B2:C2)", grid, "Summary") == 11000.0
        assert F.evaluate_formula("=SUM(FY1:FY4!A1)", grid, "Summary") == 100.0
        assert F.evaluate_formula("=AVERAGE(Q1:Q4!B2)", grid, "Summary") == 250.0
    finally:
        grid.close()


def test_h2_xlookup_binary_search_handles_blank_cells(tmp_path: Path) -> None:
    """Bounce #3 [P1]: XLOOKUP binary search (search_mode=2/-2, match_mode=0)
    must not fail with #N/A when the sorted lookup array contains blank cells."""
    p = tmp_path / "xlookup_blanks.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    for r, (asc_k, desc_k, val) in enumerate(
        [
            (10, 40, "v10"),
            (20, 30, "v20"),
            (None, None, "v_blank"),
            (30, 20, "v30"),
            (40, 10, "v40"),
        ],
        start=1,
    ):
        ws.cell(row=r, column=1, value=asc_k)
        ws.cell(row=r, column=2, value=desc_k)
        ws.cell(row=r, column=3, value=val)
    wb.save(p)
    wb.close()

    grid = F.Grid(p)
    try:
        assert F.evaluate_formula('=XLOOKUP(10, A1:A5, C1:C5, "NF", 0, 2)', grid, "Data") == "v10"
        assert F.evaluate_formula('=XLOOKUP(40, A1:A5, C1:C5, "NF", 0, 2)', grid, "Data") == "v40"
        assert F.evaluate_formula('=XLOOKUP(25, A1:A5, C1:C5, "NF", 0, 2)', grid, "Data") == "NF"
        assert F.evaluate_formula('=XLOOKUP(40, B1:B5, C1:C5, "NF", 0, -2)', grid, "Data") == "v10"
        assert F.evaluate_formula('=XLOOKUP(10, B1:B5, C1:C5, "NF", 0, -2)', grid, "Data") == "v40"
        assert F.evaluate_formula('=XLOOKUP(25, B1:B5, C1:C5, "NF", 0, -2)', grid, "Data") == "NF"
    finally:
        grid.close()


def test_h1_malformed_double_sign_and_currency_percent_rejected() -> None:
    """Bounce #5 [P1]: malformed double-sign and mixed currency+percent strings
    must raise Excel #VALUE! rather than parsing as numbers."""
    for bad in ("--100", "+-100", "-$ -100", "($-100)", "$100%", "$(100)%", "100%%", "$$100"):
        assert F._parse_numeric_text(bad) is None, bad
        with pytest.raises(F.ExcelError) as exc_info:
            F.calculate(f'=VALUE("{bad}")')
        assert exc_info.value.code == "#VALUE!", bad


def test_h3_zero_percent_coercion_and_positive_zero_normalization() -> None:
    """Bounce #4 [P1]: '0%' / '-0%' coerce to numeric 0.0 (not text), and
    '($0.00)' / '(0)' / '(0%)' / '-0%' emit positive 0.0 (never -0.0)."""
    for raw, expected_fmt in (
        ("0%", "0%"),
        ("-0%", "0%"),
        ("0.00%", "0.00%"),
        ("($0.00)", '$#,##0.00;($#,##0.00);"-"'),
        ("(0)", '#,##0;(#,##0);"-"'),
        ("(0%)", "0%;(0%)"),
    ):
        val, fmt = writers._xlsx_coerce(raw)
        assert isinstance(val, float) and val == 0.0, (raw, val, fmt)
        assert math.copysign(1.0, val) == 1.0, f"{raw!r} produced negative zero"
        assert fmt == expected_fmt, (raw, fmt)

    # Leading-zero identifiers still stay text.
    for keep_text in ("007", "012", "-0042", "00%", "-00%"):
        assert writers._xlsx_coerce(keep_text) == (keep_text, None), keep_text


def test_h3_clipped_excel_read_resolves_uncached_formula_merged_anchor(tmp_path: Path) -> None:
    """Bounce #6 [P2]: clipped excel_read(range='A3:C3') resolves merged anchor
    A2 even when A2 is an uncached formula cell outside the requested window."""
    p = tmp_path / "merged_formula_anchor.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "P&L"
    ws.append(["Category", "Subcategory", "Amount"])
    ws.append(['="Rev"&"enue"', "Advisory", 50000])
    ws.append([None, "Tax Prep", 75000])
    ws.merge_cells("A2:A3")
    wb.save(p)
    wb.close()

    res = asyncio.run(
        excel_tools.ExcelReadTool().execute(
            {"path": "merged_formula_anchor.xlsx", "sheet": "P&L", "range": "A3:C3"},
            _ctx(tmp_path),
        )
    )
    assert res.ok, res.error
    assert res.data["rows"] == [["Revenue", "Tax Prep", 75000]]
    assert "A2:A3" in res.data.get("merged_ranges", [])


# --------------------------------------------------------------------------- #
# H3: Currency/accounting coercion, VALUE accounting, merged cells, readers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("wrapped", [True, False])
def test_h3_writers_coerce_currency_accounting_and_percent_so_sum_works(
    tmp_path: Path, wrapped: bool
) -> None:
    rows = [
        ["Description", "Amount", "Tax Rate", "Tax"],
        ["Consulting", "$1,250.00", "7.25%", "=B2*C2"],
        ["Refund", "($250.00)", "7.25%", "=B3*C3"],
        ["Total", "=SUM(B2:B3)", "", "=SUM(D2:D3)"],
    ]
    payload = {"sheets": {"Inv": rows}} if wrapped else rows
    out = tmp_path / f"invoice_{'dict' if wrapped else 'list'}.xlsx"
    writers.write_document(out, payload)

    wb_v = openpyxl.load_workbook(out, data_only=True)
    ws_v = wb_v["Inv"] if wrapped else wb_v.active
    assert ws_v["B2"].value == pytest.approx(1250.0)
    assert ws_v["B3"].value == pytest.approx(-250.0)
    assert ws_v["C2"].value == pytest.approx(0.0725)
    assert ws_v["B4"].value == pytest.approx(1000.0)
    assert ws_v["D4"].value == pytest.approx(72.5)
    assert "$" in str(ws_v["B2"].number_format)
    assert "(" in str(ws_v["B3"].number_format)
    assert "%" in str(ws_v["C2"].number_format)
    wb_v.close()


def test_h3_coercion_preserves_ids_cards_phones_and_value_parses_accounting() -> None:
    assert F.calculate('=VALUE("($1,234.50)")') == pytest.approx(-1234.5)
    assert F.calculate('=VALUE("(500.00)")') == pytest.approx(-500.0)
    assert F.calculate('=VALUE("$1,250.00")') == pytest.approx(1250.0)
    assert F.calculate('=VALUE("7.25%")') == pytest.approx(0.0725)

    for keep_text in ("007", "-0042", "4111111111111111", "123456789012345678", "(555) 123-4567", "(007)"):
        assert writers._xlsx_coerce(keep_text) == (keep_text, None), keep_text


def test_h3_merged_cells_and_recalculated_values_in_query_read_and_readers(tmp_path: Path) -> None:
    p = tmp_path / "pnl_merged.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "P&L"
    ws.append(["Category", "Subcategory", "Amount", "Tax"])
    ws.append(["Revenue", "Advisory", 50000, "=C2*0.215"])
    ws.append([None, "Tax Prep", 75000, "=C3*0.215"])
    ws.merge_cells("A2:A3")
    ws.append(["Total Revenue", "", "=SUM(C2:C3)", "=C4*0.215"])
    ws.append(["Unsupported", "", "=UNKNOWN_CPA_FN(C2)", ""])
    wb.save(p)
    wb.close()

    ctx = _ctx(tmp_path)

    # 1. excel_query resolves merged Category="Revenue" across BOTH rows -> 125,000.00
    qres = asyncio.run(
        excel_tools.ExcelQueryTool().execute(
            {
                "path": "pnl_merged.xlsx",
                "op": "sum",
                "column": "Amount",
                "where": [{"column": "Category", "op": "eq", "value": "Revenue"}],
            },
            ctx,
        )
    )
    assert qres.ok, qres.error
    assert qres.data["value"] == pytest.approx(125000.0)
    assert qres.data["rows_considered"] == 2
    assert "125,000.00" in qres.output

    # 2. excel_read reports merged_ranges AND propagates top-left label even on clipped slice
    r_full = asyncio.run(
        excel_tools.ExcelReadTool().execute({"path": "pnl_merged.xlsx", "sheet": "P&L"}, ctx)
    )
    assert r_full.ok, r_full.error
    assert "A2:A3" in r_full.data.get("merged_ranges", [])
    assert r_full.data["rows"][2][0] == "Revenue"

    r_slice = asyncio.run(
        excel_tools.ExcelReadTool().execute(
            {"path": "pnl_merged.xlsx", "sheet": "P&L", "range": "A3:D3"}, ctx
        )
    )
    assert r_slice.ok, r_slice.error
    assert r_slice.data["rows"][0][0] == "Revenue"
    assert r_slice.data["rows"][0][3] == pytest.approx(16125.0)

    # 3. readers.extract_text outputs computed numbers + merged label + raw fallback for uncomputable
    txt = readers.extract_text(p)
    assert "Revenue\tTax Prep\t75000\t16125" in txt
    assert "Total Revenue\t\t125000\t26875" in txt
    assert "=SUM(C2:C3)" not in txt
    assert "=UNKNOWN_CPA_FN(C2)" in txt
