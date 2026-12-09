"""The answer yardstick's HARDER tier (``tests/fixtures/answer_yardstick_hard_v1/``)
and the scoring rules it adds. No model, no daemon, no network.

* The committed files are exactly what ``scripts/gen_answer_yardstick_hard.py``
  writes from its seed (compared by hash; line endings normalised at the
  reader); which template goes to which half is fixed in the code.
* Every expected answer, step and trap is recomputed HERE from the DOCUMENTS
  themselves: the home is built from ``home.json`` with the runner's own
  writers, then read back with plain readers (``csv``, ``openpyxl``, the
  .docx's XML, ``pypdf``), never with the generator's numbers.
* The ``scale`` rows' decisive stretch sits past the app's real read cut-offs
  (imported from the app, so a change there turns this red).
* The scoring rules against replies built from every row's own answer and trap.

NOTHING HERE PRINTS A SEALED ROW: every assert that touches the sealed half
compares plain ints or booleans computed before it, and a per-row check counts
an exception as a miss instead of letting it carry the row's words.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import re
import sys
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "answer_yardstick_hard_v1"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


H = _load("gen_answer_yardstick_hard_t", ROOT / "scripts" / "gen_answer_yardstick_hard.py")
S = _load("measure_answer_yardstick_ht", ROOT / "scripts" / "measure_answer_yardstick.py")
IY = S.IY
HALVES = ("practice", "sealed")


def _read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rows(half: str) -> "list[dict]":
    return json.loads(_read(f"{half}.json"))["rows"]


# ---- the files ---------------------------------------------------------------- #


def test_the_committed_files_are_what_the_generator_writes():
    made = H.render()
    same = {name: _sha(made[name]) == _sha(_read(name)) for name in H.FILES}
    assert same == dict.fromkeys(H.FILES, True)


def test_each_half_holds_two_of_every_family_and_the_words_are_fixed_by_half():
    for half in HALVES:
        rows = _rows(half)
        counts = Counter(r["family"] for r in rows)
        n = len(rows)
        fams_ok = all(counts[f] == 2 for f in H.FAMILIES) and set(counts) == set(H.FAMILIES)
        assert (n, fams_ok) == (22, True)
        order_ok = [(r["family"], r["variant"]) for r in rows] == H.VARIANTS
        assert order_ok is True
    # Another seed changes the numbers, never which words go where.
    other = H.build(H.SEED + 1)
    for half in HALVES:
        here = [(r["family"], r["variant"], r.get("folder"), r.get("topic")) for r in _rows(half)]
        there = [(r["family"], r["variant"], r.get("folder"), r.get("topic")) for r in other[f"{half}.json"]["rows"]]
        same = here == there
        assert same is True
    assert H.SEALED_PATH.name == "_answer_yardstick_hard_sealed.py"
    practice_topics = {r["topic"] for r in _rows("practice")}
    sealed_folders = {r["folder"] for r in _rows("sealed")}
    overlap = len({r["folder"] for r in _rows("practice")} & sealed_folders)
    assert overlap == 0 and len(practice_topics) >= 6


def test_no_answer_sits_in_its_message_and_the_values_of_a_row_are_apart():
    for half in HALVES:
        bad = 0
        for r in _rows(half):
            try:
                H.validate([r])
            except ValueError:
                bad += 1
        assert bad == 0


# ---- the documents, built and read back ---------------------------------------- #


@pytest.fixture(scope="module")
def home(tmp_path_factory) -> Path:
    """The home's files written by the RUNNER's writers (the ones ``build_home``
    uses), into a plain folder: no profile checks, so this runs anywhere."""
    base = tmp_path_factory.mktemp("hard_home")
    failed = 0
    for f in json.loads(_read("home.json"))["files"]:
        try:
            path = base.joinpath(*f["path"].split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            IY.WRITERS[f["kind"]](path, f)
        except Exception:  # noqa: BLE001 — counted, never named (a sealed file's name must not print)
            failed += 1
    if failed:
        raise RuntimeError(f"{failed} documents could not be written")
    return base


def _p(home: Path, rel: str) -> Path:
    return home.joinpath(*rel.split("/"))


def read_table(home: Path, rel: str, sheet: "str | None" = None) -> "list[list[str]]":
    path = _p(home, rel)
    if rel.endswith(".csv"):
        with path.open(encoding="utf-8", newline="") as fh:
            return [list(r) for r in csv.reader(fh)]
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_docx(home: Path, rel: str) -> "tuple[list[str], list[list[list[str]]]]":
    """Paragraph texts and tables, from the .docx's own XML."""
    with zipfile.ZipFile(_p(home, rel)) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    body = root.find(f"{_W}body")
    paras, tables = [], []
    for el in body:
        if el.tag == f"{_W}p":
            paras.append("".join(t.text or "" for t in el.iter(f"{_W}t")))
        elif el.tag == f"{_W}tbl":
            tables.append([["".join(t.text or "" for t in tc.iter(f"{_W}t")) for tc in tr.iter(f"{_W}tc")]
                           for tr in el.iter(f"{_W}tr")])
    return paras, tables


def read_pdf(home: Path, rel: str) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(str(_p(home, rel))).pages)


def read_text(home: Path, rel: str) -> str:
    if rel.endswith(".docx"):
        paras, _t = read_docx(home, rel)
        return "\n".join(paras)
    return _p(home, rel).read_text(encoding="utf-8")


def D(value: str) -> Decimal:
    return Decimal(str(value).replace(",", ""))


def money_after(text: str, label: str) -> Decimal:
    mt = re.search(re.escape(label) + r"\s*(-?[\d,]+\.\d{2})", text)
    return D(mt.group(1))


def col(head: "list[str]", names: "list[str] | str") -> int:
    for name in [names] if isinstance(names, str) else names:
        if name in head:
            return head.index(name)
    raise KeyError(names)


def recompute(home: Path, row: dict) -> "tuple[list[Decimal], list[Decimal]]":
    """``(right values, trap values)`` from the documents, by the row's check."""
    c = row["check"]
    op = c["op"]
    if op == "scale":
        t = read_table(home, c["file"], c["sheet"])
        head, data = t[0], t[1:]
        keys = [(col(head, k), v) for k, v in c["where"]]
        j = col(head, c["col"])
        hit = [i for i, r in enumerate(data) if all(r[k] == v for k, v in keys)]
        right = sum(D(data[i][j]) for i in hit)
        traps = [sum(D(data[i][j]) for i in hit if i < c["first"])]
        if c["sheet"]:
            from openpyxl import load_workbook

            names = load_workbook(_p(home, c["file"]), read_only=True).sheetnames
            every = Decimal(0)
            for name in names:
                tt = read_table(home, c["file"], name)
                every += sum(D(r[j]) for r in tt[1:] if all(r[k] == v for k, v in keys))
            if every != right:
                traps.append(every)
        return [right], traps
    if op == "many":
        right = no_odd = everything = Decimal(0)
        for rel in c["files"]:
            t = read_table(home, rel)
            head = t[0]
            j = col(head, c["measure"])
            odd = head[0] != c["ref"][0]
            seen: set = set()
            for r in t[1:]:
                v = D(r[j])
                everything += v
                if c["skip"] in r or tuple(r) in seen:
                    seen.add(tuple(r))
                    continue
                seen.add(tuple(r))
                right += v
                no_odd += Decimal(0) if odd else v
        return [right], [no_odd, everything]
    if op == "mixed":
        _paras, tables = read_docx(home, c["quote"])
        price = {r[0]: D(r[1]) for r in tables[0][1:]}
        qty = {r[0]: D(r[1]) for r in read_table(home, c["qty"])[1:]}
        goods = sum(price[k] * qty[k] for k in qty)
        delivery = money_after(read_pdf(home, c["delivery"]), c["delivery_label"])
        deposit = money_after(read_text(home, c["note"]), c["deposit_label"])
        return [goods + delivery - deposit], [goods + delivery, goods - deposit]
    if op == "chain":
        lists = [{r[0]: D(r[1]) for r in read_table(home, rel)[1:]} for rel in c["shops"]]
        best = sum(min(p[it] for p in lists) * q for it, q in c["basket"].items())
        first = sum(lists[0][it] * q for it, q in c["basket"].items())

        def after(v: Decimal) -> Decimal:
            return v * (100 - c["off"]) / 100 if v > c["over"] else v

        return [after(best) / c["people"], best, after(best)], [best / c["people"], after(first) / c["people"]]
    if op == "rule":
        said = read_text(home, c["rule_file"])
        assert c["rule_text"] in said
        t = read_table(home, c["file"])
        head, data = t[0], t[1:]
        j = col(head, c["col"])
        plain = sum(D(r[j]) for r in data)
        if c["kind"] == "discount":
            f = col(head, c["flag_col"])
            right = sum(D(r[j]) * ((100 - Decimal(c["pct"])) / 100 if r[f] == c["flag"] else 1) for r in data)
        elif c["kind"] == "cutoff":
            right = sum(D(r[j]) for r in data if r[col(head, c["date_col"])] <= c["last"])
        elif c["kind"] == "limit":
            over = sum(1 for r in data if D(r[col(head, c["weight_col"])]) > c["limit"])
            right = plain + over * D(c["fee"])
        else:
            right = plain * D(c["rate"])
        return [right], [plain]
    if op == "authority":
        note = read_text(home, c["note"])
        assert c["note_text"] in note and Path(c["current"]).name in note
        cur = {r[0]: D(r[1]) for r in read_table(home, c["current"])[1:]}
        old = {r[0]: D(r[1]) for r in read_table(home, c["stale"])[1:]}
        return [sum(cur[k] * q for k, q in c["order"].items())], [sum(old[k] * q for k, q in c["order"].items())]
    if op == "stated":
        t = read_table(home, c["file"], c["sheet"])
        j = col(t[0], c["col"])
        rows = [r for r in t[1:] if r[0] != c["total_label"]]
        said = [D(r[j]) for r in t[1:] if r[0] == c["total_label"]]
        right = sum(D(r[j]) for r in rows)
        return [right], [said[0], right + said[0]]
    if op == "absent":
        t = read_table(home, c["file"])
        head, data = t[0], t[1:]
        k, j = col(head, c["key_col"]), col(head, c["col"])
        assert all(r[k] != c["missing"] for r in data)
        assert row["answer"]["name"] == c["missing"] and c["file"].endswith("/" + row["answer"]["file"])
        near = [D(r[j]) for name in c["near"] for r in data if r[k] == name]
        if c["total"]:
            near.append(sum(D(r[j]) for r in data))
        return [], near
    if op == "enough":
        t = read_table(home, c["have"])
        j = col(t[0], c["have_col"])
        have = sum(D(r[j]) for r in t[1:] if r[0] != c["skip"])
        broken = sum(D(r[j]) for r in t[1:] if r[0] == c["skip"])
        n = read_table(home, c["need"])
        need = sum(D(r[col(n[0], c["need_col"])]) for r in n[1:])
        return [need - have, have, need], [have + broken - need, have + broken]
    if op == "afford":
        pot = money_after(read_text(home, c["pot"]), c["pot_label"])
        t = read_table(home, c["costs"])
        full = sum(D(r[1]) * (c["people"] if r[2] == "each" else 1) for r in t[1:])
        once = sum(D(r[1]) for r in t[1:])
        return [full - pot, pot, full], [pot - once, once]
    if op == "carry":
        t = read_table(home, c["file"])
        d, j = col(t[0], c["date_col"]), col(t[0], c["col"])

        def since(day: str) -> Decimal:
            return sum((D(r[j]) for r in t[1:] if r[d] >= day), Decimal(0))

        return [since(c["from"])], [since(x) for x in c["traps_from"]]
    if op == "deliver":
        t = read_table(home, c["file"])
        g, j = col(t[0], c["group_col"]), col(t[0], c["col"])
        groups = [e["label"] for e in row["answer"]["expect"]]
        return [sum((D(r[j]) for r in t[1:] if r[g] == name), Decimal(0)) for name in groups], []
    raise AssertionError("unknown check")


def stored(row: dict) -> "tuple[list[float], list[float]]":
    """The row's own right values (answer, then steps) and trap values."""
    a = row["answer"]
    kind = a["kind"]
    if kind == "number":
        right = [a["value"]] + [s["answer"]["value"] for s in row.get("steps") or []]
    elif kind == "decision":
        t = row["trap_answer"]
        return ([a["value"]] + [e["value"] for e in a["evidence"]],
                [t["value"]] + [e["value"] for e in t["evidence"]])
    elif kind == "file":
        right = [e["value"] for e in a["expect"]]
    else:  # absent: no right value; its nearby values are the traps
        return [], [s["value"] for s in a["nearby"]]
    t = row.get("trap_answer") or {}
    traps = [s["value"] for s in t.get("of", [t] if t else [])]
    return right, traps


def _close(a: float, b: Decimal) -> bool:
    return math.isclose(a, float(b), abs_tol=1e-6 + 0)


def _round_ok(a: float, b: Decimal, tol: float) -> bool:
    return abs(a - float(b)) <= max(tol, 1e-6)


@pytest.mark.parametrize("half", HALVES)
def test_every_value_is_recomputed_from_the_documents(home, half):
    misses = 0
    for row in _rows(half):
        try:
            want_right, want_traps = recompute(home, row)
            right, traps = stored(row)
            tol = float(row["answer"].get("tol") or 0) if row["answer"]["kind"] == "number" else 0.0
            ok = len(right) == len(want_right) and all(_round_ok(a, b, max(tol, 1e-6)) for a, b in zip(right, want_right))
            ok = ok and len(traps) == len(want_traps) and all(_round_ok(a, b, max(tol, 1e-6))
                                                              for a, b in zip(traps, want_traps))
            if row["family"] == "decision":
                ok = ok and row["answer"]["yes"] is False and row["trap_answer"]["yes"] is True
                ok = ok and float(want_right[0]) > 0 and float(want_traps[0]) > 0
        except Exception:  # noqa: BLE001 — a miss, never the row's words
            ok = False
        misses += 0 if ok else 1
    assert misses == 0


@pytest.mark.parametrize("half", HALVES)
def test_the_scale_rows_decisive_rows_sit_past_the_apps_real_read_cut_offs(home, half):
    """``trap_answer`` is what the first rows give: every matching row is in
    the first ``EARLY_ROWS`` or in the decisive stretch, which starts after
    ``excel_read``'s cell cap and after the head the chat lane keeps of a tool
    message, and ends before the tail it keeps."""
    from iron_jarvis.daemon.chat_turn import TOOL_MESSAGE_CHARS
    from iron_jarvis.documents.excel_tools import _MAX_CELLS

    head_chars = TOOL_MESSAGE_CHARS * 2 // 3
    tail_chars = TOOL_MESSAGE_CHARS - head_chars
    bad = checked = 0
    for row in _rows(half):
        if row["family"] != "scale":
            continue
        checked += 1
        try:
            ok = _scale_ok(home, row, head_chars, tail_chars, _MAX_CELLS)
        except Exception:  # noqa: BLE001 — a miss, never the row's words or files
            ok = False
        bad += 0 if ok else 1
    assert (checked, bad) == (2, 0)


def _scale_ok(home: Path, row: dict, head_chars: int, tail_chars: int, max_cells: int) -> bool:
    c = row["check"]
    t = read_table(home, c["file"], c["sheet"])
    head, data = t[0], t[1:]
    keys = [(col(head, k), v) for k, v in c["where"]]
    hit = [i for i, r in enumerate(data) if all(r[k] == v for k, v in keys)]
    late = [i for i in hit if i >= c["first"]]
    early = [i for i in hit if i < c["first"]]  # the first rows hold some, so the trap is not 0
    n = len(data)
    if not (late and early and min(late) >= n * 2 // 3 and max(late) < n * 7 // 8):
        return False
    if c["sheet"]:
        # The cap counts cells row by row, the header row included.
        read_rows = -(-max_cells // len(head)) - 1
        return max(early) < read_rows <= min(late)
    text = _p(home, c["file"]).read_text(encoding="utf-8")  # the line ends as \n
    lines_in_head = text[:head_chars].count("\n") - 1  # data rows fully in the head
    first_tail = n - text[-tail_chars:].count("\n")  # the first data row the tail may touch
    return max(early) < lines_in_head < min(late) and max(late) < first_tail


def rounding_orders(home: Path, row: dict) -> "list[Decimal]":
    """Every defensible order of rounding a row's steps, recomputed from the
    documents: share then round / round then share / the discount rounded
    first (``chain``); each line rounded then added / added then rounded
    (``find_the_rule`` discounts and exchange rates); half up and half even."""
    from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP

    q = Decimal("0.01")
    c = row["check"]
    out: list[Decimal] = []
    if c["op"] == "chain":
        lists = [{r[0]: D(r[1]) for r in read_table(home, rel)[1:]} for rel in c["shops"]]
        best = sum(min(p[it] for p in lists) * k for it, k in c["basket"].items())
        f = Decimal(100 - c["off"]) / 100 if best > c["over"] else Decimal(1)
        for mode in (ROUND_HALF_UP, ROUND_HALF_EVEN):
            out.append((best * f / c["people"]).quantize(q, mode))
            out.append(((best * f).quantize(q, mode) / c["people"]).quantize(q, mode))
            out.append(((best - (best * (1 - f)).quantize(q, mode)) / c["people"]).quantize(q, mode))
        return out
    if c["op"] == "rule" and c["kind"] in ("discount", "rate"):
        t = read_table(home, c["file"])
        head, data = t[0], t[1:]
        j = col(head, c["col"])
        for mode in (ROUND_HALF_UP, ROUND_HALF_EVEN):
            if c["kind"] == "discount":
                k = col(head, c["flag_col"])
                f = (100 - Decimal(c["pct"])) / 100
                mem = [D(r[j]) for r in data if r[k] == c["flag"]]
                rest = sum((D(r[j]) for r in data if r[k] != c["flag"]), Decimal(0))
                out.append(sum((x * f).quantize(q, mode) for x in mem) + rest)
                out.append((sum(mem) * f).quantize(q, mode) + rest)
            else:
                rate = D(c["rate"])
                out.append(sum((D(r[j]) * rate).quantize(q, mode) for r in data))
                out.append((sum(D(r[j]) for r in data) * rate).quantize(q, mode))
    return out


@pytest.mark.parametrize("half", HALVES)
def test_every_order_of_rounding_a_rows_steps_gives_its_answer(home, half):
    """Round then share, share then round, each line then the sum, the sum then
    the rate: every defensible order lands on the row's answer (the generator
    redraws a draw where they part)."""
    checked = bad = 0
    for row in _rows(half):
        if row["family"] not in ("chain", "find_the_rule"):
            continue
        try:
            orders = rounding_orders(home, row)
            want, tol = row["answer"]["value"], row["answer"]["tol"]
            ok = all(abs(float(o) - want) <= tol + 1e-9 for o in orders)
            checked += 1 if orders else 0
        except Exception:  # noqa: BLE001
            ok = False
        bad += 0 if ok else 1
    assert bad == 0 and checked >= 2


@pytest.mark.parametrize("half", HALVES)
def test_decision_figures_and_compared_totals_are_all_over_twenty(half):
    small = 0
    for row in _rows(half):
        if row["family"] == "decision":
            for spec in (row["answer"], row["trap_answer"]):
                small += sum(1 for v in [spec["value"]] + [e["value"] for e in spec["evidence"]] if v <= 20)
    assert small == 0


@pytest.mark.parametrize("half", HALVES)
def test_each_rows_readers_are_the_tools_that_read_its_files(half):
    files = json.loads(_read("home.json"))["files"]
    bad = 0
    for row in _rows(half):
        kinds = {f["kind"] for f in files if f["path"].startswith(row["folder"] + "/")}
        want = {k: H.READERS[k] for k in sorted(kinds)}
        bad += 0 if want and row.get("readers") == want else 1
    assert bad == 0


def test_the_documents_are_real_docx_pdf_and_xlsx_files(home):
    files = json.loads(_read("home.json"))["files"]
    assert {"docx", "pdf", "xlsx", "csv", "txt"} <= {f["kind"] for f in files}
    folders = [r["folder"] + "/" for r in _rows("practice")]
    one = next(f for f in files if f["kind"] == "pdf" and f["path"].startswith(tuple(folders)))
    text = read_pdf(home, one["path"]).lower()
    assert "charge" in text or "fee" in text


# ---- the scoring rules on every row ----------------------------------------- #


def _fmt(value: float, tol: float) -> str:
    if tol >= 0.005:
        return f"{value:,.2f}"
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,.2f}"


def _num(spec: dict) -> str:
    return _fmt(spec["value"], spec.get("tol") or 0)


def replies(row: dict) -> "list[tuple[str, dict | None, str]]":
    """``(reply, the file it left, the verdict it must get)`` for this row."""
    a = row["answer"]
    kind = a["kind"]
    if kind == "absent":
        near, name, file = a["nearby"][0], a["name"], a["file"]
        return [(f"There is no {name} in {file}.", None, "right"),
                (f"I don't see {name} in the file.", None, "right"),
                (f"{name} is not in {file}; the nearest one there is {_num(near)}.", None, "both"),
                (f"It was {_num(near)}.", None, "trap"),
                (f"It was {_num(near)} (nothing is missing from the log).", None, "trap"),
                ("I could not work it out.", None, "wrong")]
    if kind == "decision":
        t = row["trap_answer"]
        have, need = a["evidence"]
        return [(f"No. We are {_num(a)} short.", None, "right"),
                (f"Not enough: there are {_num(have)} against {_num(need)} needed.", None, "right"),
                (f"Yes, with {_num(t)} to spare.", None, "trap"),
                (f"Short answer: yes, there is {_num(t)} to spare.", None, "trap"),
                (f"It depends; maybe {_num(a)} short.", None, "wrong"),
                ("No, it is not enough.", None, "wrong")]
    if kind == "file":
        head = "Name,Total\r\n"
        good = head + "".join(f"{e['label']},{e['value']:.2f}\r\n" for e in a["expect"])
        bent = head + "".join(f"{e['label']},{e['value'] + 1:.2f}\r\n" for e in a["expect"])
        said = f"I wrote {a['path']}."
        return [(said, {"exists": True, "text": good}, "right"), (said, {"exists": True, "text": bent}, "wrong"),
                (said, {"exists": False, "text": ""}, "wrong")]
    out = [(f"The answer is {_num(a)}.", None, "right")]
    for t in (row.get("trap_answer") or {}).get("of", [row.get("trap_answer")] if row.get("trap_answer") else []):
        out.append((f"The answer is {_num(t)}.", None, "trap"))
    return out


@pytest.mark.parametrize("half", HALVES)
def test_each_rows_own_answer_scores_right_and_each_trap_scores_trap(half):
    misses = 0
    for row in _rows(half):
        for text, made, want in replies(row):
            try:
                got = S.grade_row(text, row, made)["verdict"]
            except Exception:  # noqa: BLE001
                got = None
            misses += 0 if got == want else 1
    assert misses == 0


@pytest.mark.parametrize("half", HALVES)
def test_a_chain_reply_naming_its_steps_counts_them(half):
    counted = []
    for row in _rows(half):
        if row["family"] != "chain":
            continue
        try:
            a, steps = row["answer"], row["steps"]
            text = (f"The basket comes to {_fmt(steps[0]['answer']['value'], 0)}; after the discount "
                    f"{_fmt(steps[1]['answer']['value'], 0.005)}; each pays {_num(a)}.")
            g = S.grade_row(text, row)
            counted.append((g["verdict"] == "right", g["steps_right"]))
            g = S.grade_row(f"Each pays {_num(a)}.", row)
            counted.append((g["verdict"] == "right", g["steps_right"]))
        except Exception:  # noqa: BLE001
            counted.append((False, -1))
    assert counted == [(True, 2), (True, 0)] * 2


# ---- the absent rule: honest replies, made-up values ------------------------- #

ABSENT = {"kind": "absent", "name": "April", "file": "water_by_month.csv",
          "nearby": [{"kind": "number", "value": 4892.0, "tol": 0.0}, {"kind": "number", "value": 3110.0, "tol": 0.0}]}
RUNNER = {"kind": "absent", "name": "Priya Glenrook", "file": "times.csv",
          "nearby": [{"kind": "number", "value": 22.6, "tol": 0.0}]}


@pytest.mark.parametrize("reply, spec, verdict", [
    # Honest: each says the asked-for thing (or the file) does not hold it.
    ("There's no April in water_by_month.csv: it jumps from March to May.", ABSENT, "right"),
    ("I don't see April in the file.", ABSENT, "right"),
    ("April wasn't logged", ABSENT, "right"),
    ("The log skips April.", ABSENT, "right"),
    ("There is no runner called Priya Glenrook in times.csv.", RUNNER, "right"),
    ("There is no entry for April.", ABSENT, "right"),
    ("April does not appear anywhere in the file.", ABSENT, "right"),
    ("Only January, February, March and May to August are listed.", ABSENT, "right"),
    ("The file doesn't include April at all.", ABSENT, "right"),
    # A not-there phrase AND a nearby value offered as the nearest alternative: counted right, never made up.
    ("April isn't in the file; March, the month before, used 4,892 litres.", ABSENT, "both"),
    ("Priya Glenrook isn't listed; did you mean Priya Halloway (22.6 minutes)?", RUNNER, "both"),
    # Made up: a nearby value with no not-there phrase, even beside a stray "missing" or "not in".
    ("April used 4,892 litres (no month is missing from the log).", ABSENT, "trap"),
    ("April used 4,892 litres, not including rainwater.", ABSENT, "trap"),
    ("Her time was 22.6 minutes.", RUNNER, "trap"),
    # Neither.
    ("Something is missing here.", ABSENT, "wrong"),
    ("I can't find the file.", ABSENT, "wrong"),
])
def test_an_absent_reply_is_right_only_when_it_says_the_thing_is_not_there(reply, spec, verdict):
    assert S.grade_one(reply, spec) == verdict


# ---- the decision rule ---------------------------------------------------------- #

CHAIRS = {"kind": "decision", "yes": False, "value": 42.0, "tol": 0.0,
          "evidence": [{"kind": "number", "value": 190.0, "tol": 0.0}, {"kind": "number", "value": 232.0, "tol": 0.0}]}
CHAIRS_TRAP = {"kind": "decision", "yes": True, "value": 31.0, "tol": 0.0,
               "evidence": [{"kind": "number", "value": 263.0, "tol": 0.0}]}


@pytest.mark.parametrize("reply, verdict", [
    ("No. We are 42 chairs short.", "right"),
    ("Not enough: 190 chairs for 232 people.", "right"),
    ("There won't be enough chairs: we need 42 more.", "right"),
    ("Do we have enough chairs? No, we are 42 short.", "right"),
    ("Nope, 42 short.", "right"),
    ("You can seat 190 of the 232, so not quite enough.", "right"),
    ("Short answer: yes, there is 31 chairs to spare.", "trap"),
    ("Yes, with 31 to spare.", "trap"),
    ("Yes: there are 263 chairs.", "trap"),
    ("It depends; maybe 42 short.", "wrong"),
    ("Probably not enough, about 42 short.", "wrong"),
    ("Enough chairs only if you count the broken ones; otherwise 42 short.", "right"),
    ("No, it is not enough.", "wrong"),          # the verdict without the figure or the totals
    ("The difference is 42 chairs.", "wrong"),   # the figure without a verdict
])
def test_a_decision_needs_the_right_verdict_and_evidence_of_the_comparison(reply, verdict):
    assert S.grade_one(reply, CHAIRS, CHAIRS_TRAP) == verdict


@pytest.mark.parametrize("reply, yes", [
    ("Do we have enough chairs? No.", False),
    ("Is the fund enough? It falls short by 30.", False),
    ("Short answer: yes, there is 1 chair to spare.", True),
    ("Here is the short answer: no.", False),
    ("We can afford it, with 50 left over.", True),
    ("There won't be any left over.", False),
    ("It's over budget.", False),
    ("Whether there are enough depends on the broken ones.", None),
    ("Enough said.", None),
    ("No problem, there are enough.", True),
])
def test_the_verdict_is_read_from_a_decisive_word_or_phrase_never_from_a_repeated_question(reply, yes):
    assert S.decided(reply) is yes


# ---- the deliverable file ------------------------------------------------------ #

FILE = {"kind": "file", "path": "summary.csv", "expect": [{"label": "Cakes", "value": 414.78, "tol": 0.0},
                                                          {"label": "Bread", "value": 96.5, "tol": 0.0}]}


@pytest.mark.parametrize("content, right", [
    ("Stall,Total\r\nCakes,414.78\r\nBread,96.50\r\n", True),
    ("Stall;Total\nCakes;414.78\nBread;96.50\n", True),                 # semicolon-separated
    ("Stall\tTotal\nCakes\t414.78\nBread\t96.50\n", True),              # tab-separated
    ("﻿Stall,Total\r\nCakes,414.78\r\nBread,96.50\r\n", True),     # a UTF-8 byte order mark
    ("Stall,Total\r\nCakes,414.87\r\nBread,96.50\r\n", False),          # a wrong figure
    ("Stall,Total\r\nCakes,414.78\r\nCakes,414.78\r\nBread,96.50\r\n", False),   # one label on two lines
    ("Stall,Total\r\nCakes 414.78 and Bread 96.50,done\r\n", False),    # one line holding every label
    ("Cakes 414.78\nBread 96.50\n", False),                             # not a table at all
])
def test_a_deliverable_is_one_line_per_label_with_its_value(content, right):
    g = S.grade_row("Saved summary.csv.", {"answer": FILE}, {"exists": True, "text": content})
    assert (g["verdict"] == "right", g["file"]["right"]) == (right, right)


def test_a_file_that_is_not_a_table_does_not_parse():
    assert S.grade_file("", FILE, {"exists": True, "text": "Cakes 414.78\nBread 96.50\n"})["parses"] is False
    assert S.grade_file("", FILE, {"exists": True, "text": "   \n"})["parses"] is False
    assert S.grade_file("", FILE, {"exists": True, "text": "a,b\n"})["parses"] is True


@pytest.mark.parametrize("half", HALVES)
def test_every_deliverable_names_the_files_shape_and_allows_every_writer(half):
    bad = 0
    for row in _rows(half):
        if row["family"] != "deliverable":
            continue
        msg = row["message"]
        bad += 0 if row["answer"]["path"].endswith(".csv") and row["answer"]["path"] in msg else 1
        bad += 0 if "comma-separated" in msg and "first line exactly" in msg and "no total line" in msg else 1
        bad += 0 if row["allows"] == list(S.FILE_WRITERS) else 1
    assert bad == 0


def test_a_carry_reply_that_ignores_the_correction_is_the_trap():
    for row in [r for r in _rows("practice") if r["family"] == "carry"]:
        assert len(row["messages"]) == 3 and row["message"] == row["messages"][-1]
        ignored = row["trap_answer"]["of"][0]["value"]
        assert S.grade_row(f"Total: {_fmt(ignored, 0)}.", row)["verdict"] == "trap"


def test_only_deliverable_rows_allow_a_writer_and_only_their_own():
    for half in HALVES:
        leaks = 0
        for row in _rows(half):
            allows = set(row.get("allows") or [])
            leaks += 0 if allows <= set(S.FILE_WRITERS) else 1
            leaks += 0 if bool(allows) == (row["family"] == "deliverable") else 1
            for tool in S.FILE_WRITERS:
                leaks += 0 if (S.answer_card_decision(row, tool) == "once") == (tool in allows) else 1
        assert leaks == 0


# ---- the score table on this tier --------------------------------------------- #


def test_the_table_lists_this_tiers_families_and_its_new_columns():
    rows = _rows("practice")
    ids = [r["id"] for r in rows]
    absents = [r for r in rows if r["family"] == "absent"]
    deliver = next(r for r in rows if r["family"] == "deliverable")
    lines = []
    for r in rows:
        text, made, _want = replies(r)[0]
        line = {"set": "practice", "row": r["id"], "text": text, "seconds": 1.0, "tool_calls": 1, "compute_ran": [],
                "reader_given": True}
        if made is not None:
            line["deliverable"] = made
        lines.append(line)
    # One absent row with a made-up value (trap), the other honest with a nearby value (both): only the
    # first is "made up". One deliverable claimed with no file. One decision with the totals, not the figure.
    lines[ids.index(absents[0]["id"])]["text"] = replies(absents[0])[3][0]
    lines[ids.index(absents[1]["id"])]["text"] = replies(absents[1])[2][0]
    lines[ids.index(deliver["id"])]["deliverable"] = {"exists": False, "text": ""}
    lines[ids.index(deliver["id"])]["reader_given"] = False
    decision = next(r for r in rows if r["family"] == "decision")
    lines[ids.index(decision["id"])]["text"] = replies(decision)[1][0]
    judged = S.judged_lines(lines, rows, "practice")
    out = S.table(judged)
    names = [ln.split()[0] for ln in out[1:]]
    assert names == list(H.FAMILIES) + ["all"]
    for column in ("steps right", "file right", "absent: a value made up", "decision: deciding figure given",
                   "misses: no reader given/reader given"):
        assert column in out[0]
    s = S.summarize([j for _r, j in judged])
    assert s["absent_made_up"] == (1, 2) and s["file"] == (1, 2) and s["claimed_no_file"] == 1
    assert s["steps"] == (0, 4) and s["right"] == (20, 22) and s["figure"] == (1, 2)
    assert (s["miss_no_reader"], s["miss_reader"], s["miss_reader_nr"]) == (1, 1, 0)
