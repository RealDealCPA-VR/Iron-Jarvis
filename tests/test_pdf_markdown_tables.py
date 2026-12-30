"""Falsifiable CPA PDF structured table extraction suite covering M3.

Verifies that ``pdf_to_markdown`` / ``document_to_markdown`` detect structured
tables via ``pdfplumber`` (``>= 2`` rows and ``>= 2`` cols), normalize wrapped
multi-line cell text cleanly, interleave non-table prose in reading order
without duplication, and preserve prose-only & corrupt-PDF fallback behavior.
"""

from __future__ import annotations

from pathlib import Path

from iron_jarvis.documents import pdf_markdown, writers


def _gfm_rows(md: str) -> list[list[str]]:
    """Extract non-separator pipe-table rows from Markdown output."""
    rows: list[list[str]] = []
    for line in md.splitlines():
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")):
            continue
        cells = [c.strip() for c in s[1:-1].split("|")]
        if all(set(c) <= {"-", ":"} and c for c in cells):
            continue
        rows.append(cells)
    return rows


def test_m3_cpa_estimated_tax_schedule_renders_clean_5col_gfm_table(tmp_path: Path) -> None:
    pdf_path = tmp_path / "schedule.pdf"
    md_in = (
        "# 2026 Estimated Tax Schedule\n\n"
        "Prepared for quarterly CPA review.\n\n"
        "| Client | EIN | Q1 Est | Q2 Est | Annual Total |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| Acme Holdings LLC | 82-4193021 | $12,500.00 | $14,200.00 | $53,400.00 |\n"
        "| Harborview Dental PC | 47-8831204 | $24,200.00 | $24,200.00 | $96,800.00 |\n"
        "| Northstar Logistics | 91-3340912 | $8,750.50 | $9,125.00 | $35,751.00 |\n\n"
        "All estimates due April 15, 2026.\n"
    )
    writers.write_document(pdf_path, md_in)

    md_out = pdf_markdown.pdf_to_markdown(pdf_path)

    # Non-table prose above and below preserved in exact order.
    pos_title = md_out.find("2026 Estimated Tax Schedule")
    pos_intro = md_out.find("Prepared for quarterly CPA review.")
    pos_table = md_out.find("| Client | EIN | Q1 Est | Q2 Est | Annual Total |")
    pos_footer = md_out.find("All estimates due April 15, 2026.")
    assert 0 <= pos_title < pos_intro < pos_table < pos_footer, md_out

    # Every single data row is an intact 5-column GFM row (wrapped "Harborview Dental\nPC" normalized!).
    rows = _gfm_rows(md_out)
    assert rows == [
        ["Client", "EIN", "Q1 Est", "Q2 Est", "Annual Total"],
        ["Acme Holdings LLC", "82-4193021", "$12,500.00", "$14,200.00", "$53,400.00"],
        ["Harborview Dental PC", "47-8831204", "$24,200.00", "$24,200.00", "$96,800.00"],
        ["Northstar Logistics", "91-3340912", "$8,750.50", "$9,125.00", "$35,751.00"],
    ], md_out

    # Zero spurious dollar-amount header rows and zero duplicated table prose.
    assert md_out.count("82-4193021") == 1
    assert md_out.count("47-8831204") == 1
    assert md_out.count("Harborview Dental PC") == 1


def test_m3_multiple_tables_interleaved_with_prose(tmp_path: Path) -> None:
    pdf_path = tmp_path / "multi_table.pdf"
    md_in = (
        "# Tax Summary\n\n"
        "Section 1: Federal Estimates\n\n"
        "| Quarter | Due Date | Amount |\n"
        "| --- | --- | --- |\n"
        "| Q1 | 2026-04-15 | $10,000.00 |\n"
        "| Q2 | 2026-06-15 | $12,000.00 |\n\n"
        "Section 2: State Estimates\n\n"
        "| State | Filing ID | Amount |\n"
        "| --- | --- | --- |\n"
        "| CA | CA-9012 | $3,500.00 |\n"
        "| NY | NY-4410 | $2,100.00 |\n\n"
        "End of schedule.\n"
    )
    writers.write_document(pdf_path, md_in)

    md_out = pdf_markdown.pdf_to_markdown(pdf_path)
    p1 = md_out.find("Section 1: Federal Estimates")
    pt1 = md_out.find("| Quarter | Due Date | Amount |")
    p2 = md_out.find("Section 2: State Estimates")
    pt2 = md_out.find("| State | Filing ID | Amount |")
    p_end = md_out.find("End of schedule.")
    assert 0 <= p1 < pt1 < p2 < pt2 < p_end, md_out

    rows = _gfm_rows(md_out)
    assert ["Q1", "2026-04-15", "$10,000.00"] in rows
    assert ["Q2", "2026-06-15", "$12,000.00"] in rows
    assert ["CA", "CA-9012", "$3,500.00"] in rows
    assert ["NY", "NY-4410", "$2,100.00"] in rows


def test_m3_prose_only_pdf_and_corrupt_pdf_keep_existing_contracts(tmp_path: Path) -> None:
    prose_pdf = tmp_path / "prose.pdf"
    writers.write_document(
        prose_pdf,
        "# Engagement Letter\n\nThis letter confirms tax preparation services for 2026.\n",
    )
    assert pdf_markdown._pdf_to_markdown_with_tables(prose_pdf) is None
    md_prose = pdf_markdown.pdf_to_markdown(prose_pdf)
    assert "Engagement Letter" in md_prose
    assert "tax preparation services for 2026" in md_prose

    fake_pdf = tmp_path / "corrupt.pdf"
    fake_pdf.write_text("plain fallback text body", encoding="utf-8")
    assert "plain fallback text body" in pdf_markdown.pdf_to_markdown(fake_pdf)


def test_m3_gfm_cell_escaping_and_normalization() -> None:
    md = pdf_markdown._format_gfm_table(
        [
            ["Item", "Notes"],
            ["Widget A", "Line 1\nLine 2 | pipe"],
        ]
    )
    assert "| Item | Notes |" in md
    assert r"| Widget A | Line 1 Line 2 \| pipe |" in md
