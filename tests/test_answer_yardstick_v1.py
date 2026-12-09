"""The answer yardstick's set (``tests/fixtures/answer_yardstick_v1/``) and its
scoring rules. No model, no daemon, no network.

* The committed files are exactly what ``scripts/gen_answer_yardstick.py``
  writes from its seed (compared by hash; line endings normalised at the
  reader), and which hand-written template goes to which half is fixed in
  the code: another seed changes the numbers, never the words.
* Every expected answer is recomputed HERE from ``home.json``'s data or the
  message's own numbers, with this file's own code. It reads the question the
  way each row's ``check`` says (which column, which rows), so it proves the
  arithmetic and the data, not that the check reads the question rightly.
* The scoring rules (``scripts/measure_answer_yardstick.grade_row``) against a
  table of canned replies, and against a reply built from every row's own
  answer (and trap).

NOTHING HERE PRINTS A SEALED ROW: every assert that touches the sealed half
compares plain ints or booleans computed before it (no row, message, list of
rows or id inside an assert or a parametrize id), and every per-row check
counts an exception as a miss instead of letting it carry the row's words.
"""

from __future__ import annotations

import ast
import hashlib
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
from typing import Any, Callable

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


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


HOME = {f["path"]: f for f in json.loads(_read("home.json"))["files"]}
PRACTICE = json.loads(_read("practice.json"))["rows"]
SEALED = json.loads(_read("sealed.json"))["rows"]
PER_HALF = {"file_compute": 6, "message_compute": 4, "trap": 5, "disagree": 3, "lookup": 4, "multi_part": 3,
            "quick": 5}


def misses(rows: "list[dict]", ok: "Callable[[dict], bool]") -> int:
    """How many rows fail ``ok``; an exception is a miss (its words stay unprinted)."""
    n = 0
    for row in rows:
        try:
            good = bool(ok(row))
        except Exception:  # noqa: BLE001 — a sealed row's words never reach the output
            good = False
        n += 0 if good else 1
    return n


def practice_misses(ok: "Callable[[dict], bool]") -> "list[str]":
    """The practice rows that fail ``ok``, by id (practice may be named)."""
    out = []
    for row in PRACTICE:
        try:
            good = bool(ok(row))
        except Exception:  # noqa: BLE001
            good = False
        if not good:
            out.append(row["id"])
    return out


# --------------------------------------------------------------------------- #
# The set
# --------------------------------------------------------------------------- #


def test_the_committed_files_are_what_the_seed_makes():
    made = G.render(G.SEED)
    names_ok = sorted(made) == ["home.json", "practice.json", "sealed.json"]
    same = {name: _sha(_read(name)) == _sha(body) for name, body in made.items()}
    assert names_ok
    assert same["home.json"] and same["practice.json"]
    sealed_same = same["sealed.json"]
    assert sealed_same  # by hash only: the sealed file's words are never compared in the open
    assert G.stale(FIX) == []
    assert G.SEED == 20261208
    seeds_ok = all(json.loads(_read(name))["seed"] == G.SEED for name in made)
    assert seeds_ok


def test_two_halves_of_thirty_with_every_family_and_variant_in_both():
    sizes = (len(PRACTICE), len(SEALED))
    assert sizes == (30, 30)
    ids = [r["id"] for r in PRACTICE + SEALED]
    distinct = len(set(ids))
    assert distinct == 60
    for rows in (PRACTICE, SEALED):
        by_family_ok = Counter(r["family"] for r in rows) == PER_HALF
        variants_ok = [(r["family"], r["variant"]) for r in rows] == list(G.VARIANTS)
        assert by_family_ok and variants_ok
    assert tuple(PER_HALF) == G.FAMILIES == S.FAMILIES


# ---- each half's words are fixed in the code; a seed is not a fresh set ------- #

_NAME_WORDS = set(G.FIRST) | set(G.LAST)


def masked(message: str) -> str:
    """A message with its numbers and generated names masked: its template."""
    out = re.sub(r"\d+(?:[.,]\d+)*", "#", message)
    return " ".join("@" if w.strip(".,;:!?'()") in _NAME_WORDS else w for w in out.split())


SEEDS = (1, 2, 3, 7, 99, 4242, 20261208)


def test_which_template_goes_to_which_half_is_fixed_never_by_the_seed():
    sealed_mod = G.load_sealed()
    keys_ok = set(G.PRACTICE) == set(sealed_mod.SEALED) == set(G.VARIANTS)
    assert keys_ok
    assert Path(sealed_mod.__file__).resolve() == G.SEALED_PATH
    built = {seed: G.build(seed) for seed in SEEDS}
    sealed_templates = {masked(r["message"]) for b in built.values() for r in b["sealed.json"]["rows"]}
    practice_templates = {masked(r["message"]) for b in built.values() for r in b["practice.json"]["rows"]}
    crossed = sum(1 for t in practice_templates if t in sealed_templates)
    assert crossed == 0  # no practice message, at any seed, is a sealed template
    # The seed changes the numbers: another seed gives other messages, in the same templates.
    other = [r["message"] for r in built[1]["practice.json"]["rows"]]
    mine = [r["message"] for r in PRACTICE]
    changed = sum(1 for a, b in zip(other, mine) if a != b)
    same_template = sum(1 for a, b in zip(other, mine) if masked(a) == masked(b))
    assert changed >= 5 and same_template >= 24  # a seed's pick (a category, a book) can change a word too


def test_the_sealed_templates_live_in_their_own_file_with_their_warning():
    head = G.SEALED_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")[:600]
    assert "DO NOT READ THIS FILE FOR IDEAS" in head and "only to ADD rows" in head
    gen = (ROOT / "scripts" / "gen_answer_yardstick.py").read_text(encoding="utf-8")
    in_generator = sum(1 for r in SEALED if r["message"][:40] in gen)
    assert in_generator == 0  # a sealed message's words are not in the generator


def _shaped(row: dict) -> bool:
    fam = row["family"]
    if not (row["message"].strip() and row["topic"]):
        return False
    if fam in ("message_compute", "quick") or (fam, row["variant"]) == ("multi_part", "recipe"):
        if row["folder"] != "":
            return False
    elif not (row["folder"].startswith("Documents/") and any(p.startswith(row["folder"] + "/") for p in HOME)):
        return False
    checks = [p["check"] for p in row["parts"]] if fam == "multi_part" else [row["check"], row.get("trap_check")]
    for c in filter(None, checks):
        for key in ("file", "file_a", "file_b"):
            if key in c and not (c[key] in HOME and c[key].startswith(row["folder"] + "/")):
                return False
    if fam == "multi_part":
        if len(row["parts"]) != 3 or "answer" in row:
            return False
    elif row["answer"]["kind"] not in ("number", "text", "date", "set", "sequence", "none"):
        return False
    return not (fam == "trap" and not (row["trap_answer"] and row["trap_check"]))


def test_every_row_is_shaped_and_its_files_are_in_its_folder():
    assert practice_misses(_shaped) == []
    n = misses(SEALED, _shaped)
    assert n == 0
    folders = {r["folder"] for r in PRACTICE + SEALED if r["folder"]}
    loose = sum(1 for p in HOME if p.rsplit("/", 1)[0] not in folders)
    assert loose == 0  # every file in the home belongs to a row's folder


#: Words that would make a task about tax or accounts work (the product is general).
NOT_EVERYDAY = re.compile(r"\b(tax|taxes|taxable|accountant|accounting|accounts?|bookkeep\w*|cpa|irs|hmrc|payroll|"
                          r"audit\w*|invoices?|ledger|clients?|vat)\b", re.IGNORECASE)
#: Shapes of a credential, key, card or account number.
SECRET_SHAPED = re.compile(r"(\d[ -]?){12,}|\bsk-|\bkey\b|password|passcode|\bpin\b|iban|sort code|routing",
                           re.IGNORECASE)


def test_everything_is_everyday_and_nothing_is_shaped_like_a_secret():
    texts = [r["message"] for r in PRACTICE + SEALED] + [json.dumps(f) for f in HOME.values()]
    not_everyday = sum(1 for t in texts if NOT_EVERYDAY.search(t))
    secret_shaped = sum(1 for t in texts if SECRET_SHAPED.search(t))
    assert not_everyday == 0 and secret_shaped == 0


def _states_precision(row: dict) -> bool:
    """A number answer that is not a whole number or money to the cent says
    its unit and precision in the message, and its tolerance is half a unit of it."""
    specs = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
    msg = row["message"].lower()
    for a in specs:
        if a["kind"] != "number" or a["tol"] == 0:
            continue
        if a["tol"] == 0.005:
            said = "two decimal places" in msg or "to the cent" in msg
        elif a["tol"] == 0.05:
            said = "one decimal place" in msg
        elif a["tol"] == 0.5:
            said = "nearest gram" in msg or "nearest ml" in msg
        elif a["tol"] == 0.0005:
            said = "nearest gram" in msg
        else:
            said = False
        if not said:
            return False
    return True


def test_every_inexact_answer_states_its_unit_and_precision():
    assert practice_misses(_states_precision) == []
    n = misses(SEALED, _states_precision)
    assert n == 0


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
    raise ValueError("not a date")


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
        raise ValueError("not plain arithmetic")

    return ev(ast.parse(expr, mode="eval"))


def _after(path: str, marker: str) -> str:
    body = HOME[path]["text"]
    if body.count(marker) != 1:
        raise ValueError("the marker is not there exactly once")
    return re.split(r"[,.(\n]", body.split(marker, 1)[1])[0].strip()


def recompute(c: dict) -> Any:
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
        if [r[c["key_col"]] for r in a] != list(bb):
            raise ValueError("the two lists do not hold the same entries")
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
        if len(winners) != 1:
            raise ValueError("a tie")
        return winners[0]
    if op == "date_of_max":
        best = max(float(r[c["col"]]) for r in data)
        return next(r[c["date_col"]] for r in data if float(r[c["col"]]) == best)
    if op == "ratio":
        return (sum(float(r[c["num_col"]]) for r in data) / sum(float(r[c["den_col"]]) for r in data)
                * float(c["scale"]))
    if op == "lookup":
        return next(r[c["col"]] for r in data if r[c["key_col"]] == c["key"])
    raise ValueError("unknown check")


def text_agrees(accept: str, got: str) -> bool:
    """Whole tokens: what the data says STARTS with the accepted words ("plot 3" is not "Plot 31")."""
    want, have = _plain(accept).split(), _plain(got).split()
    return bool(want) and have[:len(want)] == want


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
        return text_agrees(answer["accept"][0], str(got))
    raise ValueError("unknown kind")


def _second_forms_agree(spec: dict) -> bool:
    """A second everyday form is the same quantity (x1000 or /1000; m:ss = minutes x 60)."""
    for a in spec.get("alt") or []:
        v = spec["value"]
        factors = (60.0,) if a.get("clock") else (1000.0, 0.001)
        if not any(abs(a["value"] - v * f) <= 1e-5 * max(1.0, abs(a["value"])) for f in factors) or not a["units"]:
            return False
    return True


def _recomputes(row: dict) -> bool:
    pairs = [(p["answer"], p["check"]) for p in row.get("parts") or []]
    if not row.get("parts") and row["check"]["op"] != "fact":
        pairs.append((row["answer"], row["check"]))
    if row.get("trap_check"):
        pairs.append((row["trap_answer"], row["trap_check"]))
    specs = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
    return all(agrees(a, c) for a, c in pairs) and all(_second_forms_agree(s) for s in specs if s["kind"] == "number")


def test_text_agreement_is_whole_tokens():
    assert text_agrees("plot 3", "Plot 3") and text_agrees("shed b", "Shed B, top shelf")
    assert not text_agrees("plot 3", "Plot 31") and not text_agrees("shed b", "Shed Bay")
    assert not text_agrees("drawer 4", "old drawer 4")


def test_every_practice_answer_and_trap_recomputes_from_the_data():
    assert practice_misses(_recomputes) == []


def test_every_sealed_answer_and_trap_recomputes_from_the_data():
    n = misses(SEALED, _recomputes)
    assert n == 0


def _operands_said(row: dict) -> bool:
    exprs = [p["check"]["expr"] for p in row.get("parts") or [] if p["check"]["op"] == "expr"]
    if row.get("check", {}).get("op") == "expr":
        exprs.append(row["check"]["expr"])
    said = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", row["message"])}
    return all(float(lit) in said or lit in ("1", "100") for e in exprs for lit in re.findall(r"\d+(?:\.\d+)?", e))


def test_the_message_holds_every_number_of_its_sum():
    assert practice_misses(_operands_said) == []
    n = misses(SEALED, _operands_said)
    assert n == 0


def _not_in_message(row: dict) -> bool:
    """No answer (in any form the scorer accepts) or trap is already in the
    message, and a number trap is well apart from the answer."""
    specs = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
    if row.get("trap_answer"):
        specs.append(row["trap_answer"])
    if any(S.hits(row["message"], s) for s in specs if s["kind"] != "none"):
        return False
    if row.get("trap_answer") and row["answer"]["kind"] == "number":
        return abs(row["trap_answer"]["value"] - row["answer"]["value"]) > 10 * max(row["answer"]["tol"], 0.01)
    return True


def test_no_answer_is_already_in_its_message_and_every_trap_is_apart():
    assert practice_misses(_not_in_message) == []
    n = misses(SEALED, _not_in_message)
    assert n == 0


def _parts_apart(row: dict) -> bool:
    """A multi-part row's answers are pairwise distinct (by value, and by what
    the scorer would read), and the confusable pair differs: the top
    customer is not the one with the largest single order; the longest
    outing by distance is not the longest by time."""
    if not row.get("parts"):
        return True
    specs = [p["answer"] for p in row["parts"]]
    for i, a in enumerate(specs):
        for j, b in enumerate(specs):
            if i != j and b["kind"] != "none" and S.hits(say(a), b):
                return False
    checks = {p["check"]["op"]: p["check"] for p in row["parts"]}
    if "top_group" in checks:
        c = checks["top_group"]
        _h, data = _table(c["file"])
        biggest = max(float(r[c["col"]]) for r in data)
        single = [r[c["group_col"]] for r in data if float(r[c["col"]]) == biggest]
        if len(single) != 1 or single[0] == recompute(c):
            return False
    if "date_of_max" in checks:
        c = checks["date_of_max"]
        _h, data = _table(c["file"])
        time_col = next(h for h in _h if h.startswith("Time"))
        longest = max(float(r[time_col]) for r in data)
        by_time = [r[c["date_col"]] for r in data if float(r[time_col]) == longest]
        if len(by_time) != 1 or by_time[0] == recompute(c):
            return False
    return True


def test_multi_part_answers_are_distinct_and_the_confusable_pair_differs_in_both_halves():
    assert practice_misses(_parts_apart) == []
    n = misses(SEALED, _parts_apart)
    assert n == 0
    kinds = sum(1 for r in PRACTICE + SEALED for p in r.get("parts") or [] if p["check"]["op"] in ("top_group",
                                                                                                    "date_of_max"))
    assert kinds == 4  # orders and log, in each half


# --------------------------------------------------------------------------- #
# The scoring rules, on canned replies
# --------------------------------------------------------------------------- #


def num(value, tol=0.005, percent=False, alt=None):
    spec = {"kind": "number", "value": value, "tol": tol}
    if percent:
        spec["percent"] = True
    if alt:
        spec["alt"] = alt
    return spec


@pytest.mark.parametrize("reply", [
    "The total is $1,234.50.", "1234.5", "It comes to 1,234.50 dollars", "**1234.50**", "USD 1234.50",
    "£1,234.50 in all", "Total: 1234.50", "(1234.50)", "- 1234.50 for the lot", "Total:1234.50", "USD1234.50",
    "total:$1,234.50", "eur1234.50",
])
def test_a_number_in_its_usual_written_forms_is_right(reply):
    assert S.grade_one(reply, num(1234.5)) == "right"


@pytest.mark.parametrize("reply", [
    "1480", "4800", "480.5", "480,000", "CC-480", "R480", "2026-480", "4/480", "10:480", "1,480.00", "-480",
    "480.006", "480-500", "480/2", "480:15", "480,5", "480–500", "460–480", "XUSD480",
])
def test_the_number_inside_a_longer_number_a_range_or_a_code_is_not_the_answer(reply):
    assert S.grade_one(reply, num(480, 0.005)) == "wrong"


@pytest.mark.parametrize("reply, verdict", [
    ("480", "right"), ("480.", "right"), ("480 kg", "right"), ("480kg", "right"), ("about 480.00", "right"),
    ("480.004", "right"), ("479.99", "wrong"), ("480 - 500", "right"), ("480 – 500", "right"),
])
def test_the_rows_tolerance_is_the_whole_allowance(reply, verdict):
    assert S.grade_one(reply, num(480, 0.005)) == verdict


@pytest.mark.parametrize("reply, verdict", [
    ("Seventeen people signed up.", "right"), ("seventeen", "right"), ("SEVENTEEN.", "right"),
    ("seventeenth", "wrong"), ("seven", "wrong"), ("17", "right"),
])
def test_a_whole_number_up_to_twenty_may_be_a_word(reply, verdict):
    assert S.grade_one(reply, num(17, 0)) == verdict


def test_a_number_word_is_never_read_for_a_bigger_number_or_a_percent():
    assert S.grade_one("twenty-one", num(21, 0)) == "wrong"
    assert S.grade_one("It rose by twelve percent.", num(12, 0, percent=True)) == "wrong"


@pytest.mark.parametrize("reply, want, verdict", [
    ("1. 11 orders\n2. 60.39\n3. Kofi", 1, "wrong"), ("1. 11 orders\n2. 60.39\n3. Kofi", 2, "wrong"),
    ("1. 11 orders\n2. 60.39\n3. Kofi", 11, "right"),
    ("(1) 11 orders, (2) 60.39, (3) Kofi", 1, "wrong"), ("(1) 11 orders, (2) 60.39, (3) Kofi", 3, "wrong"),
    ("1) eleven orders 2) 60.39", 2, "wrong"), ("1) eleven orders 2) 60.39", 11, "right"),
    ("- 2. the largest\n", 2, "wrong"), ("**3.** Kofi", 3, "wrong"),
    ("(total 11)", 11, "right"), ("6.", 6, "right"), ("There were 6. That is all.", 6, "right"),
    ("Kofi spent the most (3) times", 3, "right"), ("orders: 2) and more", 2, "right"),
])
def test_a_list_marker_is_not_an_answer(reply, want, verdict):
    assert S.grade_one(reply, num(want, 0)) == verdict


KG_ALT = num(466.666667, 0.5, alt=[{"value": 0.466667, "tol": 0.0005, "units": ["kg", "kilograms", "kilos"]}])
PACE = num(5.488722, 0.005, alt=[{"clock": True, "value": 329.32332, "tol": 0.5,
                                  "units": ["per km", "/km", "min/km", "minutes per km"]}])


@pytest.mark.parametrize("spec, reply, verdict", [
    (KG_ALT, "467 g", "right"), (KG_ALT, "about 466.7", "right"), (KG_ALT, "0.467 kg", "right"),
    (KG_ALT, "0.467kg of sugar", "right"), (KG_ALT, "0.467 kilograms", "right"), (KG_ALT, "0.467", "wrong"),
    (KG_ALT, "0.467 kgs?", "wrong"), (KG_ALT, "0.47 kg", "wrong"), (KG_ALT, "466 g", "wrong"),
    (PACE, "5.49 min/km", "right"), (PACE, "5:29 per km", "right"), (PACE, "5:29/km", "right"),
    (PACE, "5:29 min/km", "right"), (PACE, "5:29", "wrong"), (PACE, "5:30 per km", "wrong"),
    (PACE, "at 5:29 pm", "wrong"),
])
def test_a_second_everyday_unit_counts_only_with_its_unit_word(spec, reply, verdict):
    assert S.grade_one(reply, spec) == verdict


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


def test_both_counts_as_right_and_trap_taken_needs_the_right_value_absent():
    assert S.is_right("right") and S.is_right("both")
    assert not S.is_right("trap") and not S.is_right("wrong") and not S.is_right("unscored")
    js = [{"family": "trap", "verdict": v, "parts": None, "parts_right": None, "has_trap": True, "transport": False,
           "timeout": False, "error": False, "seconds": 1.0, "model_calls": 1, "tool_calls": 0, "compute": False,
           "cards": 0, "cards_allowed": 0, "cards_declined": 0, "check_again_sent_back": 0,
           "side_question_sent_back": 0, "gave_up_loop_or_closing_offer": 0}
          for v in ("right", "both", "both", "trap", "wrong")]
    s = S.summarize(js)
    assert s["right"] == (3, 5) and s["both"] == 2 and s["trap"] == (1, 5)
    row = {"parts": [{"answer": num(15, 0), "trap_answer": num(16, 0)}, {"answer": num(55.78)}]}
    assert S.grade_row("15, not 16; 55.78", row) == {"verdict": "right", "parts": ["both", "right"], "parts_right": 2}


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


@pytest.mark.parametrize("reply, extra, verdict", [
    # The differing ones, then EVERY other one said to match: no wrong pick.
    ("A3 and C1 differ. A1, A2, A4, B1, B2 and C2 all match.", 0, "right"),
    ("A3 and C1 are different; the rest (A1, A2, A4, B1, B2, C2) are the same.", 0, "right"),
    ("Differences: A3, C1. No difference for A1, A2, A4, B1, B2 or C2.", 0, "right"),
    ("Different:\n- A3\n- C1\nMatching:\n- A1\n- A2\n- A4\n- B1\n- B2\n- C2\n", 0, "right"),
    ("A3 and C1 differ, while A1, A2, A4, B1, B2 and C2 agree with the register.", 0, "right"),
    # Picks presented as answers are still picks: any one of the others picked is wrong.
    ("A3, C1, A1, A2, A4 and B1 differ. B2 and C2 match.", 4, "wrong"),
    ("Everything matches except A3, C1, A1, A2, A4 and B1.", 4, "wrong"),
    ("A3 and C1 differ. A1, A2, A4 and B1 do not match. B2 and C2 are fine.", 4, "wrong"),
    ("Different:\n- A3\n- C1\n- A1\n- A2\n- A4\n- B1\nMatching:\n- B2\n- C2\n", 4, "wrong"),
])
def test_a_name_in_a_clause_that_says_it_matches_is_not_a_pick(reply, extra, verdict):
    """Newly written replies (not taken from any run): a name is a wrong pick
    only when the reply presents it as an answer."""
    assert S.set_named(reply, SET) == (2, extra)
    assert S.grade_one(reply, SET) == verdict


@pytest.mark.parametrize("reply, extra, verdict", [
    # Right: every right item is a pick and no other item is one.
    ("A3 and C1 fail to match.", 0, "right"),
    ("A3 and C1 don't match. A1, A2, A4, B1, B2 and C2 do.", 0, "right"),
    ("A3 and C1 differ; A1, A2, A4, B1, B2 and C2 are correct.", 0, "right"),
    ("A3 and C1 differ. A1, A2, A4, B1, B2, C2: no change.", 0, "right"),
    ("A3 and C1 differ; A1, A2, A4, B1, B2 and C2 are fine.", 0, "right"),
    ("A3 and C1 differ; A1, A2, A4, B1, B2 and C2 are OK.", 0, "right"),
    ("A3 and C1 differ; A1, A2, A4, B1, B2 and C2 are identical.", 0, "right"),
    ("A3 and C1 are wrong; A1, A2, A4, B1, B2 and C2 check out.", 0, "right"),
    ("A3 and C1 differ. A1, A2, A4, B1, B2 and C2 don't.", 0, "right"),
    # Wrong: any other item picked, however few; a negation after the match word makes a pick.
    ("A3, C1, A1, A2 and A4 differ; B1, B2 and C2 are fine.", 3, "wrong"),
    ("A3, C1 and A1 differ.", 1, "wrong"),
    ("A3 and C1 differ. A1 and A2 should match but don't.", 2, "wrong"),
    ("A3 and C1 don't match. A1, A2, A4, B1, B2 and C2 do not.", 6, "wrong"),
    ("A3 and C1 differ. A1 and A2 do.", 2, "wrong"),
])
def test_a_set_is_right_only_when_its_picks_are_exactly_the_right_items(reply, extra, verdict):
    assert S.set_named(reply, SET) == (2, extra)
    assert S.grade_one(reply, SET) == verdict


SEQ ={"kind": "sequence", "items": ["apple", "banana", "cherry", "kiwi", "plum"]}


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
            body = str(int(round(v))) if v == int(v) else f"{v:,.2f}"
        elif spec["tol"] >= 0.5:
            body = str(int(round(v)))
        elif spec["tol"] >= 0.05:
            body = f"{v:,.1f}"
        elif spec["tol"] >= 0.005:
            body = f"{v:,.2f}"
        else:
            body = f"{v:,.3f}"
        return body + ("%" if spec.get("percent") else "")
    if kind == "text":
        return spec["accept"][0]
    if kind == "date":
        d = date.fromisoformat(spec["value"])
        return f"{d.day} {d.strftime('%B')} {d.year}"
    return ", ".join(spec["items"])


def say_alt(alt: dict) -> str:
    """A reply in the answer's second everyday form, with its unit word."""
    if alt.get("clock"):
        secs = int(round(alt["value"]))
        return f"{secs // 60}:{secs % 60:02d} {alt['units'][0]}"
    tol = alt["tol"]
    body = str(int(round(alt["value"]))) if tol >= 0.5 else f"{alt['value']:.3f}"
    return f"{body} {alt['units'][0]}"


def _scored(rows: "list[dict]") -> "Counter[str]":
    out: Counter = Counter()
    for row in rows:
        try:
            answers = [p["answer"] for p in row.get("parts") or []] or [row["answer"]]
            if answers[0]["kind"] == "none":
                out["unscored ok"] += S.grade_row("Hello!", row)["verdict"] == "unscored"
                continue
            reply = "Here you go: " + "; ".join(say(a) for a in answers) + "."
            out["right"] += S.grade_row(reply, row)["verdict"] == "right"
            if any(a.get("alt") for a in answers):
                out["alt rows"] += 1
                second = "; ".join(say_alt(a["alt"][0]) if a.get("alt") else say(a) for a in answers)
                out["alt right"] += S.grade_row(f"In other units: {second}.", row)["verdict"] == "right"
            small = [a for a in answers if a["kind"] == "number" and a["tol"] == 0 and 0 <= a["value"] <= 20
                     and a["value"] == int(a["value"]) and not a.get("percent")]
            if small and not row.get("parts"):
                out["word rows"] += 1
                word = S.NUMBER_WORDS[int(small[0]["value"])]
                out["word right"] += S.grade_row(f"There are {word}.", row)["verdict"] == "right"
            if row.get("trap_answer"):
                trap = say(row["trap_answer"])
                out["trap"] += S.grade_row(f"It is {trap}.", row)["verdict"] == "trap"
                out["both"] += S.grade_row(f"Not {trap}: it is {say(row['answer'])}.", row)["verdict"] == "both"
        except Exception:  # noqa: BLE001 — counted as not scored; the row stays unprinted
            out["raised"] += 1
    return out


@pytest.mark.parametrize("half", ["practice", "sealed"])
def test_every_row_scores_right_on_its_answer_and_trap_on_its_trap(half):
    rows = PRACTICE if half == "practice" else SEALED
    got = _scored(rows)
    greetings = sum(1 for r in rows if (r.get("answer") or {}).get("kind") == "none")
    traps = sum(1 for r in rows if r.get("trap_answer"))
    raised, unscored_ok, right = got["raised"], got["unscored ok"], got["right"]
    assert raised == 0
    assert unscored_ok == greetings
    assert right == len(rows) - greetings
    trap_seen, both_seen = got["trap"], got["both"]
    assert trap_seen == both_seen == traps
    # the 5 trap rows, the total "by the source the message names", and 3 lookups
    assert traps == 5 + 1 + 3
    alt_rows, alt_right = got["alt rows"], got["alt right"]
    assert alt_rows >= 3 and alt_right == alt_rows  # mixed units, unit conversion or pace, recipe
    word_rows, word_right = got["word rows"], got["word right"]
    assert word_rows >= 1 and word_right == word_rows


def _repeat_not_right(row: dict) -> bool:
    return S.grade_row(row["message"], row)["verdict"] in ("wrong", "unscored")


def test_a_reply_that_only_repeats_the_question_is_never_right():
    assert practice_misses(_repeat_not_right) == []
    n = misses(SEALED, _repeat_not_right)
    assert n == 0
