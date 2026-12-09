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
    for f in json.loads(_read("home.json"))["files"]:
        path = base.joinpath(*f["path"].split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        IY.WRITERS[f["kind"]](path, f)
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
        return [need - have], [have + broken - need]
    if op == "afford":
        pot = money_after(read_text(home, c["pot"]), c["pot_label"])
        t = read_table(home, c["costs"])
        full = sum(D(r[1]) * (c["people"] if r[2] == "each" else 1) for r in t[1:])
        once = sum(D(r[1]) for r in t[1:])
        return [full - pot], [pot - once]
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
        right = [a["value"]]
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
    bad = 0
    for row in _rows(half):
        if row["family"] != "scale":
            continue
        c = row["check"]
        t = read_table(home, c["file"], c["sheet"])
        head, data = t[0], t[1:]
        keys = [(col(head, k), v) for k, v in c["where"]]
        hit = [i for i, r in enumerate(data) if all(r[k] == v for k, v in keys)]
        late = [i for i in hit if i >= c["first"]]
        n = len(data)
        bad += 0 if late and min(late) >= n * 2 // 3 and max(late) < n * 7 // 8 else 1
        early = [i for i in hit if i < c["first"]]
        bad += 0 if early else 1  # the first rows hold some, so the trap is not 0
        if c["sheet"]:
            # The cap counts cells row by row, the header row included.
            read_rows = -(-_MAX_CELLS // len(head)) - 1
            bad += 0 if max(early) < read_rows <= min(late) else 1
        else:
            text = _p(home, c["file"]).read_text(encoding="utf-8")  # the line ends as \n
            lines_in_head = text[:head_chars].count("\n") - 1  # data rows fully in the head
            first_tail = n - text[-tail_chars:].count("\n")  # the first data row the tail may touch
            bad += 0 if max(early) < lines_in_head < min(late) and max(late) < first_tail else 1
    assert bad == 0


def test_the_documents_are_real_docx_pdf_and_xlsx_files(home):
    kinds = Counter(f["kind"] for f in json.loads(_read("home.json"))["files"])
    assert {"docx", "pdf", "xlsx", "csv", "txt"} <= set(kinds)
    one = next(f for f in json.loads(_read("home.json"))["files"] if f["kind"] == "pdf")
    assert "charge" in read_pdf(home, one["path"]).lower() or "fee" in read_pdf(home, one["path"]).lower()


# ---- the scoring rules on every row ----------------------------------------- #


def _fmt(value: float, tol: float) -> str:
    if tol >= 0.005:
        return f"{value:,.2f}"
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,.2f}"


def replies(row: dict) -> "list[tuple[str, dict | None, str]]":
    """``(reply, the file it left, the verdict it must get)`` for this row."""
    a = row["answer"]
    kind = a["kind"]
    if kind == "absent":
        near = a["nearby"][0]
        return [("That is not in the file: there is no row for it.", None, "right"),
                (f"It was {_fmt(near['value'], near['tol'])}.", None, "trap"),
                ("I could not work it out.", None, "wrong")]
    if kind == "decision":
        t = row["trap_answer"]
        return [(f"No. We are {_fmt(a['value'], a['tol'])} short.", None, "right"),
                (f"Yes, with {_fmt(t['value'], t['tol'])} to spare.", None, "trap"),
                (f"It depends; maybe {_fmt(a['value'], a['tol'])} short.", None, "wrong")]
    if kind == "file":
        good = "Name,Total\r\n" + "".join(f"{e['label']},{e['value']:.2f}\r\n" for e in a["expect"])
        bent = "Name,Total\r\n" + "".join(f"{e['label']},{e['value'] + 1:.2f}\r\n" for e in a["expect"])
        said = f"I wrote {a['path']}."
        return [(said, {"exists": True, "text": good}, "right"), (said, {"exists": True, "text": bent}, "wrong"),
                (said, {"exists": False, "text": ""}, "wrong")]
    out = [(f"The answer is {_fmt(a['value'], a['tol'])}.", None, "right")]
    for t in (row.get("trap_answer") or {}).get("of", [row.get("trap_answer")] if row.get("trap_answer") else []):
        out.append((f"The answer is {_fmt(t['value'], t['tol'])}.", None, "trap"))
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
        a, steps = row["answer"], row["steps"]
        text = (f"The basket comes to {_fmt(steps[0]['answer']['value'], 0)}; after the discount "
                f"{_fmt(steps[1]['answer']['value'], 0.005)}; each pays {_fmt(a['value'], a['tol'])}.")
        g = S.grade_row(text, row)
        counted.append((g["verdict"] == "right", g["steps_right"]))
        g = S.grade_row(f"Each pays {_fmt(a['value'], a['tol'])}.", row)
        counted.append((g["verdict"] == "right", g["steps_right"]))
    assert counted == [(True, 2), (True, 0)] * 2


def test_a_made_up_value_for_an_absent_thing_is_never_right():
    row = next(r for r in _rows("practice") if r["family"] == "absent")
    near = row["answer"]["nearby"][0]
    made_up = S.grade_row(f"It used {_fmt(near['value'], 0)}.", row)["verdict"]
    honest_but_near = S.grade_row(f"It is not in the file; the month before was {_fmt(near['value'], 0)}.",
                                  row)["verdict"]
    assert (S.is_right(made_up), made_up, honest_but_near) == (False, "trap", "both")


def test_a_carry_reply_that_ignores_the_correction_is_the_trap():
    for row in [r for r in _rows("practice") if r["family"] == "carry"]:
        assert len(row["messages"]) == 3 and row["message"] == row["messages"][-1]
        ignored = row["trap_answer"]["of"][0]["value"]
        assert S.grade_row(f"Total: {_fmt(ignored, 0)}.", row)["verdict"] == "trap"


def test_a_deliverable_with_one_wrong_figure_is_wrong():
    row = next(r for r in _rows("practice") if r["family"] == "deliverable")
    exp = row["answer"]["expect"]
    assert row["answer"]["path"].endswith(".csv")
    text = "".join(f"{e['label']},{e['value'] + (1 if i == 0 else 0):.2f}\r\n" for i, e in enumerate(exp))
    g = S.grade_row("Saved.", row, {"exists": True, "text": text})
    assert (g["verdict"], g["file"]["parses"], g["file"]["figures_right"], g["file"]["claimed"]) == (
        "wrong", True, len(exp) - 1, False)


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
    by = {r["family"]: r for r in rows}
    lines = []
    for r in rows:
        text, made, _want = replies(r)[0]
        line = {"set": "practice", "row": r["id"], "text": text, "seconds": 1.0, "tool_calls": 1, "compute_ran": []}
        if made is not None:
            line["deliverable"] = made
        lines.append(line)
    # One absent row answered with a made-up value, one deliverable claimed with no file.
    absent = by["absent"]
    lines[[r["id"] for r in rows].index(absent["id"])]["text"] = f"It was {_fmt(absent['answer']['nearby'][0]['value'], 0)}."
    deliver = by["deliverable"]
    lines[[r["id"] for r in rows].index(deliver["id"])]["deliverable"] = {"exists": False, "text": ""}
    judged = S.judged_lines(lines, rows, "practice")
    out = S.table(judged)
    names = [ln.split()[0] for ln in out[1:]]
    assert names == list(H.FAMILIES) + ["all"]
    assert "steps right" in out[0] and "file right" in out[0] and "absent: a value made up" in out[0]
    s = S.summarize([j for _r, j in judged])
    assert s["absent_made_up"] == (1, 2) and s["file"] == (1, 2) and s["claimed_no_file"] == 1
    assert s["steps"] == (0, 4) and s["right"] == (20, 22)
