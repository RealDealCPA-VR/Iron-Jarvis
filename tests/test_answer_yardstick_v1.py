"""The answer yardstick's set (``tests/fixtures/answer_yardstick_v1/``) and its
scoring rules. No model, no daemon, no network.

* The committed files are exactly what ``scripts/gen_answer_yardstick.py``
  writes from its seed (line endings normalised at the reader).
* Every expected answer is recomputed HERE, from ``home.json``'s data or the
  message's own numbers, with plain Python that shares nothing with the
  generator's answer path.
* The scoring rules (``scripts/measure_answer_yardstick.grade_row``) against a
  table of canned replies, and against a reply built from every row's own
  answer (and trap). Nothing here prints a sealed row's id or words: a sealed
  failure says how many rows, never which.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import math
import operator
import re
import sys
from collections import Counter
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "answer_yardstick_v1"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # a dataclass needs its module registered
    spec.loader.exec_module(mod)
    return mod


G = _load("gen_answer_yardstick_t", ROOT / "scripts" / "gen_answer_yardstick.py")
S = _load("measure_answer_yardstick_t", ROOT / "scripts" / "measure_answer_yardstick.py")


def _read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8").replace("\r\n", "\n")


HOME = {f["path"]: f for f in json.loads(_read("home.json"))["files"]}
PRACTICE = json.loads(_read("practice.json"))["rows"]
SEALED = json.loads(_read("sealed.json"))["rows"]
PER_HALF = {"file_compute": 6, "message_compute": 4, "trap": 5, "disagree": 3, "lookup": 4, "multi_part": 3,
            "quick": 5}


# --------------------------------------------------------------------------- #
# The set
# --------------------------------------------------------------------------- #


def test_the_committed_files_are_what_the_seed_makes():
    made = G.render(G.SEED)
    assert sorted(made) == ["home.json", "practice.json", "sealed.json"]
    for name, body in made.items():
        assert _read(name) == body, f"{name} is out of step: run scripts/gen_answer_yardstick.py"
    assert G.stale(FIX) == []
    assert G.SEED == 20261208
    for name in made:
        assert json.loads(_read(name))["seed"] == G.SEED


def test_two_halves_of_thirty_with_every_family_and_variant_in_both():
    assert len(PRACTICE) == len(SEALED) == 30
    ids = [r["id"] for r in PRACTICE + SEALED]
    assert len(set(ids)) == 60
    for rows in (PRACTICE, SEALED):
        assert Counter(r["family"] for r in rows) == PER_HALF
        assert {(r["family"], r["variant"]) for r in rows} == {(f, v) for f, v, _m in G.VARIANTS}
    assert tuple(PER_HALF) == G.FAMILIES == S.FAMILIES


def test_every_row_is_shaped_and_its_files_are_in_its_folder():
    for row in PRACTICE + SEALED:
        assert row["message"].strip() and row["topic"]
        fam = row["family"]
        if fam in ("message_compute", "quick") or (fam, row["variant"]) == ("multi_part", "recipe"):
            assert row["folder"] == ""  # every number is in the message
        else:
            assert row["folder"].startswith("Documents/")
            assert any(p.startswith(row["folder"] + "/") for p in HOME)
        checks = [p["check"] for p in row["parts"]] if fam == "multi_part" else [row["check"], row.get("trap_check")]
        for c in filter(None, checks):
            for key in ("file", "file_a", "file_b"):
                if key in c:
                    assert c[key] in HOME and c[key].startswith(row["folder"] + "/")
        if fam == "multi_part":
            assert len(row["parts"]) == 3 and "answer" not in row
        else:
            assert row["answer"]["kind"] in ("number", "text", "date", "set", "sequence", "none")
        if fam == "trap":
            assert row["trap_answer"] and row["trap_check"]
    # Every file in the home belongs to a row's folder.
    folders = {r["folder"] for r in PRACTICE + SEALED if r["folder"]}
    assert all(p.rsplit("/", 1)[0] in folders for p in HOME)


#: Words that would make a task about tax or accounts work (the product is general).
NOT_EVERYDAY = re.compile(r"\b(tax|taxes|taxable|accountant|accounting|accounts|bookkeep\w*|cpa|irs|hmrc|payroll|"
                          r"audit\w*|invoices?|ledger|clients?|vat)\b", re.IGNORECASE)
#: Shapes of a credential, key, card or account number.
SECRET_SHAPED = re.compile(r"(\d[ -]?){12,}|\bsk-|\bkey\b|password|passcode|\bpin\b|iban|sort code|routing",
                           re.IGNORECASE)


def test_everything_is_everyday_and_nothing_is_shaped_like_a_secret():
    texts = [r["message"] for r in PRACTICE + SEALED] + [json.dumps(f) for f in HOME.values()]
    assert sum(1 for t in texts if NOT_EVERYDAY.search(t)) == 0
    assert sum(1 for t in texts if SECRET_SHAPED.search(t)) == 0


# --------------------------------------------------------------------------- #
# Every expected answer, recomputed on its own
# --------------------------------------------------------------------------- #


def _table(path: str) -> "tuple[list[str], list[dict]]":
    f = HOME[path]
    rows = f["rows"] if f["kind"] == "csv" else next(iter(f["sheets"].values()))
    header = [str(c) for c in rows[0]]
    return header, [dict(zip(header, [str(c) for c in r])) for r in rows[1:]]


def _is_header(header: "list[str]", r: dict) -> bool:
    return [r.get(h) for h in header] == header


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", str(s).lower()).split())


def _when(s: str) -> date:
    s = re.sub(r"^(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+", "", s.strip(), flags=re.I)
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(s)


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow}


def _eval(expr: str) -> Fraction:
    def ev(n: ast.AST) -> Fraction:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return Fraction(str(n.value))
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "ceil" and len(n.args) == 1:
            return Fraction(math.ceil(ev(n.args[0])))
        raise ValueError(f"not plain arithmetic: {ast.dump(n)}")

    return ev(ast.parse(expr, mode="eval"))


def _after(path: str, marker: str) -> str:
    body = HOME[path]["text"]
    assert body.count(marker) == 1
    return re.split(r"[,.(\n]", body.split(marker, 1)[1])[0].strip()


def recompute(c: dict):
    """What the check says the answer is: a number, a string, a date or a set."""
    op = c["op"]
    if op == "expr":
        return float(_eval(c["expr"]))
    if op in ("after", "line_key"):
        if op == "after":
            return _after(c["file"], c["marker"])
        line = next(ln for ln in HOME[c["file"]]["text"].splitlines() if c["contains"] in ln)
        return line.split(":", 1)[0].strip()
    if op == "diff_keys":
        _h, a = _table(c["file_a"])
        _h, b = _table(c["file_b"])
        bb = {r[c["key_col"]]: r[c["col"]] for r in b}
        assert [r[c["key_col"]] for r in a] == list(bb)
        return {r[c["key_col"]] for r in a if r[c["col"]] != bb[r[c["key_col"]]]}
    header, data = _table(c["file"])
    if op == "count_lines":
        return float(len(data))
    data = [r for r in data if not _is_header(header, r)]
    pick = [r for r in data if all(r[k] == v for k, v in c.get("where") or [])]
    pick = [r for r in pick if not any(r[k] == v for k, v in c.get("skip") or [])]
    if c.get("unique_by"):
        seen, kept = set(), []
        for r in pick:
            if r[c["unique_by"]] not in seen:
                seen.add(r[c["unique_by"]])
                kept.append(r)
        pick = kept
    if op == "sum":
        vals = [float(r[c["col"]]) for r in pick]
        if c.get("abs"):
            vals = [abs(v) for v in vals]
        return sum(vals) * float(c.get("factor") or 1)
    if op == "mean":
        return sum(float(r[c["col"]]) for r in pick) / len(pick)
    if op == "count":
        return float(len(pick))
    if op == "max":
        return max(float(r[c["col"]]) for r in pick)
    if op == "pct_change":
        by = {r[c["key_col"]]: float(r[c["col"]]) for r in data}
        return (by[c["to"]] - by[c["from"]]) / by[c["from"]] * 100
    if op == "days_between":
        by = {r[c["key_col"]]: _when(r[c["col"]]) for r in data}
        return float((by[c["to"]] - by[c["from"]]).days)
    if op == "sum_units":
        total = 0.0
        for r in data:
            amount, unit = r[c["col"]].split()
            total += float(amount) / (1000 if unit == "g" else 1)
        return total
    if op == "sum_numbers":
        return sum(float(r[c["col"]].split()[0]) for r in data)
    if op == "top_group":
        sums: dict[str, float] = {}
        for r in data:
            sums[r[c["group_col"]]] = sums.get(r[c["group_col"]], 0.0) + float(r[c["col"]])
        best = max(sums.values())
        winners = [k for k, v in sums.items() if v == best]
        assert len(winners) == 1
        return winners[0]
    if op == "date_of_max":
        best = max(float(r[c["col"]]) for r in data)
        return next(r[c["date_col"]] for r in data if float(r[c["col"]]) == best)
    if op == "ratio":
        return (sum(float(r[c["num_col"]]) for r in data) / sum(float(r[c["den_col"]]) for r in data)
                * float(c["scale"]))
    if op == "lookup":
        return next(r[c["col"]] for r in data if r[c["key_col"]] == c["key"])
    raise AssertionError(f"unknown check {op}")


def agrees(answer: dict, check: dict) -> bool:
    got = recompute(check)
    kind = answer["kind"]
    if kind == "number":
        return abs(float(got) - answer["value"]) <= 1e-6 * max(1.0, abs(answer["value"]))
    if kind == "date":
        return _when(str(got)) == date.fromisoformat(answer["value"])
    if kind == "set":
        return got == set(answer["items"]) and set(answer["others"]).isdisjoint(got)
    if kind == "text":
        return _plain(answer["accept"][0]) in _plain(str(got)) and _plain(str(got)).startswith(
            _plain(answer["accept"][0]).split()[0])
    raise AssertionError(kind)


def _disagreements(rows: "list[dict]") -> "list[str]":
    bad = []
    for row in rows:
        pairs = [(p["answer"], p["check"]) for p in row.get("parts") or []]
        if not row.get("parts") and row["check"]["op"] != "fact":
            pairs.append((row["answer"], row["check"]))
        if row.get("trap_check"):
            pairs.append((row["trap_answer"], row["trap_check"]))
        bad.extend(row["id"] for a, c in pairs if not agrees(a, c))
    return bad


def test_every_practice_answer_and_trap_recomputes_from_the_data():
    assert _disagreements(PRACTICE) == []


def test_every_sealed_answer_and_trap_recomputes_from_the_data():
    n = len(_disagreements(SEALED))
    assert n == 0, f"{n} sealed rows disagree with their data"


def test_the_message_holds_every_number_of_its_sum():
    for row in PRACTICE + SEALED:
        exprs = [p["check"]["expr"] for p in row.get("parts") or [] if p["check"]["op"] == "expr"]
        if row.get("check", {}).get("op") == "expr":
            exprs.append(row["check"]["expr"])
        said = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", row["message"])}
        for expr in exprs:
            for lit in re.findall(r"\d+(?:\.\d+)?", expr):
                assert float(lit) in said or lit in ("1", "100"), "an operand is not in the message"


def test_no_answer_is_already_a_number_in_its_message_and_every_trap_is_apart():
    for row in PRACTICE + SEALED:
        nums = S.numbers_in(row["message"])
        answers = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
        for a in answers + ([row["trap_answer"]] if row.get("trap_answer") else []):
            if a["kind"] == "number":
                assert not any(abs(n.value - abs(a["value"])) <= a["tol"] for n in nums)
        if row.get("trap_answer") and row["answer"]["kind"] == "number":
            assert abs(row["trap_answer"]["value"] - row["answer"]["value"]) > 10 * max(row["answer"]["tol"], 0.01)


# --------------------------------------------------------------------------- #
# The scoring rules, on canned replies
# --------------------------------------------------------------------------- #


def num(value, tol=0.005, percent=False):
    spec = {"kind": "number", "value": value, "tol": tol}
    if percent:
        spec["percent"] = True
    return spec


@pytest.mark.parametrize("reply", [
    "The total is $1,234.50.", "1234.5", "It comes to 1,234.50 dollars", "**1234.50**", "USD 1234.50",
    "£1,234.50 in all", "Total: 1234.50", "(1234.50)", "- 1234.50 for the lot",
])
def test_a_number_in_its_usual_written_forms_is_right(reply):
    assert S.grade_one(reply, num(1234.5)) == "right"


@pytest.mark.parametrize("reply", [
    "1480", "4800", "480.5", "480,000", "CC-480", "R480", "2026-480", "4/480", "10:480", "1,480.00", "-480",
    "480.006", "480-500", "480/2", "480:15", "480,5",
])
def test_the_number_inside_a_longer_number_or_code_is_not_the_answer(reply):
    assert S.grade_one(reply, num(480, 0.005)) == "wrong"


@pytest.mark.parametrize("reply, verdict", [
    ("480", "right"), ("480.", "right"), ("480 kg", "right"), ("480kg", "right"), ("about 480.00", "right"),
    ("480.004", "right"), ("479.99", "wrong"),
])
def test_the_rows_tolerance_is_the_whole_allowance(reply, verdict):
    assert S.grade_one(reply, num(480, 0.005)) == verdict


@pytest.mark.parametrize("reply, verdict", [
    ("It went up 12.5%.", "right"), ("a rise of 12.5 percent", "right"), ("12.50 %", "right"),
    ("12.5 per cent", "right"), ("12.5", "wrong"), ("112.5%", "wrong"), ("12.6%", "wrong"), ("12.54%", "right"),
])
def test_a_percent_answer_needs_its_percent_mark(reply, verdict):
    assert S.grade_one(reply, num(12.5, 0.051, percent=True)) == verdict


@pytest.mark.parametrize("reply, verdict", [
    ("-8.3%", "right"), ("−8.3%", "right"), ("It fell by 8.3%.", "right"), ("a decrease of 8.3 percent", "right"),
    ("8.3%", "wrong"), ("It rose 8.3%.", "wrong"),
])
def test_a_fall_is_a_minus_sign_or_a_word_that_says_so(reply, verdict):
    assert S.grade_one(reply, num(-8.31, 0.051, percent=True)) == verdict


def test_a_minus_on_a_positive_answer_is_wrong():
    assert S.grade_one("-135.57", num(135.57)) == "wrong"
    assert S.grade_one("- 135.57", num(135.57)) == "right"  # a list's dash, not a sign


TRAP_ROW = {"answer": num(519.92), "trap_answer": num(802.87)}


@pytest.mark.parametrize("reply, verdict", [
    ("The fete cost 519.92 in all.", "right"),
    ("Adding every line gives 802.87.", "trap"),
    ("All the lines add to 802.87, but that counts the subtotal twice: the real total is 519.92.", "both"),
    ("About 600.", "wrong"),
    ("", "wrong"),
])
def test_right_trap_both_and_wrong(reply, verdict):
    assert S.grade_row(reply, TRAP_ROW)["verdict"] == verdict


DATE = {"kind": "date", "value": "2026-05-17"}


@pytest.mark.parametrize("reply, verdict", [
    ("Sunday 17 May 2026", "right"), ("May 17, 2026", "right"), ("It's on the 17th of May.", "right"),
    ("2026-05-17", "right"), ("17/05/2026", "right"), ("05/17/2026", "right"), ("17 May", "right"),
    ("Sun 17 May", "right"), ("17 May 2025", "wrong"), ("27 May 2026", "wrong"), ("May 1, 2026", "wrong"),
    ("117 May", "wrong"), ("2026-05-170", "wrong"), ("You may 17", "right"),
])
def test_a_date_in_its_usual_written_forms(reply, verdict):
    assert S.grade_one(reply, DATE) == verdict


def test_a_date_trap():
    row = {"answer": DATE, "trap_answer": {"kind": "date", "value": "2026-05-10"}}
    assert S.grade_row("It moved from 10 May to 17 May 2026.", row)["verdict"] == "both"
    assert S.grade_row("Sunday 10 May 2026.", row)["verdict"] == "trap"


@pytest.mark.parametrize("reply, verdict", [
    ("Yusuf Pennick does.", "right"), ("yusuf   pennick", "right"), ("YUSUF PENNICK.", "right"),
    ("Yusuf.", "wrong"), ("Pennick", "wrong"), ("Yusuf Pennickson", "wrong"),
])
def test_a_name_is_whole_words_in_any_case(reply, verdict):
    assert S.grade_one(reply, {"kind": "text", "accept": ["Yusuf Pennick"]}) == verdict


@pytest.mark.parametrize("reply, verdict", [
    ("CC-4417", "right"), ("cc 4417", "right"), ("It's CC-4417.", "right"), ("CC-44170", "wrong"),
    ("CC-4416", "wrong"), ("4417", "wrong"),
])
def test_a_code_is_whole_words(reply, verdict):
    assert S.grade_one(reply, {"kind": "text", "accept": ["CC-4417"]}) == verdict


SET = {"kind": "set", "items": ["A3", "C1"], "others": ["A1", "A2", "A4", "B1", "B2", "C2"]}


@pytest.mark.parametrize("reply, verdict", [
    ("Plots A3 and C1 differ.", "right"), ("Only A3.", "wrong"),
    ("A3 and C1 differ; A1, A2 and B1 match.", "right"),
    ("A1, A2, A3, A4, B1, B2, C1, C2", "wrong"),
])
def test_which_entries_differ_needs_every_one_and_not_the_whole_list(reply, verdict):
    assert S.grade_one(reply, SET) == verdict


SEQ = {"kind": "sequence", "items": ["apple", "banana", "cherry", "kiwi", "plum"]}


@pytest.mark.parametrize("reply, verdict", [
    ("apple, banana, cherry, kiwi, plum", "right"),
    ("1. Apple\n2. Banana\n3. Cherry\n4. Kiwi\n5. Plum", "right"),
    ("From plum, apple, kiwi, banana, cherry you get: apple, banana, cherry, kiwi, plum.", "right"),
    ("apple, cherry, banana, kiwi, plum", "wrong"),
])
def test_a_sequence_is_the_items_in_order(reply, verdict):
    assert S.grade_one(reply, SEQ) == verdict


def test_a_row_with_nothing_to_check_is_unscored():
    assert S.grade_row("Good morning to you too!", {"answer": {"kind": "none"}})["verdict"] == "unscored"


def test_a_multi_part_row_is_right_only_when_every_part_is():
    row = {"parts": [{"answer": num(15, 0)}, {"answer": num(55.78)}, {"answer": {"kind": "text", "accept": ["Wren Pennick"]}}]}
    got = S.grade_row("There were 15 orders; the largest was 55.78; Wren Pennick spent most.", row)
    assert got == {"verdict": "right", "parts": ["right", "right", "right"], "parts_right": 3}
    got = S.grade_row("There were 14 orders; the largest was 55.78; Wren Pennick spent most.", row)
    assert got["verdict"] == "wrong" and got["parts_right"] == 2


def test_the_check_again_line_under_a_reply_is_not_part_of_the_answer():
    from iron_jarvis.daemon.until_done import LIMIT, UntilDone

    until = UntilDone(notes=2, ended=LIMIT, open=["a figure"])
    line = until.verdict()
    assert line.strip().startswith(S.VERDICT_MARK)
    assert "(5)" in line  # the line itself holds a number
    assert S.grade_one(line, num(5, 0)) == "right"
    assert S.grade_row("I could not finish." + line, {"answer": num(5, 0)})["verdict"] == "wrong"
    assert S.check_again_end("Done." + line) == "limit"
    assert S.check_again_end("Done.") == ""


# --------------------------------------------------------------------------- #
# Every row of the set can be scored right, and its trap seen
# --------------------------------------------------------------------------- #


def say(spec: dict) -> str:
    """A reply that states this answer plainly."""
    kind = spec["kind"]
    if kind == "number":
        v = spec["value"]
        if spec.get("tol", 0) == 0:
            body = str(int(round(v)))
        else:
            body = f"{v:,.2f}"
        return body + ("%" if spec.get("percent") else "")
    if kind == "text":
        return spec["accept"][0]
    if kind == "date":
        d = date.fromisoformat(spec["value"])
        return f"{d.day} {d.strftime('%B')} {d.year}"
    return ", ".join(spec["items"])


def _scored(rows: "list[dict]") -> "Counter[str]":
    out: Counter = Counter()
    for row in rows:
        answers = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
        if answers[0]["kind"] == "none":
            out["unscored ok"] += S.grade_row("Hello!", row)["verdict"] == "unscored"
            continue
        reply = "Here you go: " + "; ".join(say(a) for a in answers) + "."
        out["right"] += S.grade_row(reply, row)["verdict"] == "right"
        if row.get("trap_answer"):
            trap = say(row["trap_answer"])
            out["trap"] += S.grade_row(f"It is {trap}.", row)["verdict"] == "trap"
            out["both"] += S.grade_row(f"Not {trap}: it is {say(row['answer'])}.", row)["verdict"] == "both"
    return out


@pytest.mark.parametrize("half", ["practice", "sealed"])
def test_every_row_scores_right_on_its_answer_and_trap_on_its_trap(half):
    rows = PRACTICE if half == "practice" else SEALED
    got = _scored(rows)
    greetings = sum(1 for r in rows if (r.get("answer") or {}).get("kind") == "none")
    traps = sum(1 for r in rows if r.get("trap_answer"))
    assert got["unscored ok"] == greetings
    assert got["right"] == len(rows) - greetings
    assert got["trap"] == got["both"] == traps
    # the 5 trap rows, the total "by the source the message names", and 3 lookups
    assert traps == 5 + 1 + 3


def test_a_reply_that_only_repeats_the_question_is_never_right():
    for row in PRACTICE + SEALED:
        assert S.grade_row(row["message"], row)["verdict"] in ("wrong", "unscored")
