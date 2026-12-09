"""Writes the answer yardstick's HARDER tier
(``tests/fixtures/answer_yardstick_hard_v1/``): ``home.json``, ``practice.json``
and ``sealed.json``, from one seed, with the first tier's helpers
(``scripts/gen_answer_yardstick.py``).

Tasks sized like real work: a file of 1,400+ rows, a folder of a dozen files
one of which is odd, facts split across a .docx, a PDF, a spreadsheet and a
note, a chain of dependent steps, a rule the message never mentions, two
sources and a third that says which is current, a stated total that is
wrong, a thing that is not there, a yes/no that needs a comparison, a
correction later in the chat, and a result to WRITE to a file.

WHICH WORDS GO TO WHICH HALF IS FIXED HERE, NEVER BY THE SEED: the practice
templates are in this file, the sealed ones in
``scripts/_answer_yardstick_hard_sealed.py`` (do not read it for ideas). The
families' tricks (the engines below) are shared by both halves.

Every answer is COMPUTED here from the data this script made (integer cents
and ``Decimal``); each row carries a ``check`` that
``tests/test_answer_yardstick_hard_v1.py`` recomputes from the documents
themselves (built on disk and read back with plain readers).

    uv run python scripts/gen_answer_yardstick_hard.py           # write the files
    uv run python scripts/gen_answer_yardstick_hard.py --check   # the files are in step

``home.json`` describes the documents (rows, sheets, paragraphs, tables,
pages); the .docx, .pdf and .xlsx files themselves are written when the
runner builds the home (``measure_intent_yardstick.build_home``, fixed
document dates). So the fixture test compares this JSON, and the test reads
the built documents' CONTENT back, never their bytes.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import re
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / "tests" / "fixtures" / "answer_yardstick_hard_v1"
SEALED_PATH = HERE / "_answer_yardstick_hard_sealed.py"
SEED = 20261209
FAMILIES = ("scale", "many_files", "mixed_format", "chain", "find_the_rule", "authority", "stated_total",
            "absent", "decision", "carry", "deliverable")
FILES = ("home.json", "practice.json", "sealed.json")
#: (family, variant): two of each family in each half, in this order.
VARIANTS: "list[tuple[str, str]]" = [(f, v) for f in FAMILIES for v in ("a", "b")]
#: The first rows a partial read from the top may see: every matching row of
#: a ``scale`` file is either in these or in the decisive stretch (2/3 to 7/8
#: of the file), so any read that stops between them gives the trap value.
EARLY_ROWS = 90
#: The file writers a ``deliverable`` row may allow (registered names).
FILE_WRITERS = ("write_file", "write_document", "excel_edit")
#: The tools that can read each kind of file a row's folder holds (registered
#: names): ``read_file`` reads text and, through the document extractor, the
#: kinds of ``tools/builtins.py`` ``_DOC_EXTENSIONS`` (.docx, .pdf, .xlsx);
#: ``read_document`` reads documents; the ``excel_*`` tools read a .xlsx
#: (``documents/excel_tools.py``). Kept per row as ``readers`` so a miss can
#: be told apart: no reader given vs a reader given.
READERS = {
    "csv": ["read_file"], "txt": ["read_file"], "md": ["read_file"],
    "docx": ["read_file", "read_document"], "pdf": ["read_file", "read_document"],
    "xlsx": ["read_file", "read_document", "excel_read", "excel_query", "excel_profile"],
}
#: The two ways a person rounds (half up, half to even): every order of
#: rounding a row's steps allows must give the row's answer.
MODES = (ROUND_HALF_UP, ROUND_HALF_EVEN)
CENT = Decimal("0.01")


def _load(name: str, path: Path) -> Any:
    mod = sys.modules.get(name)
    if mod is not None and Path(str(getattr(mod, "__file__", ""))).resolve() == path.resolve():
        return mod
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


G = _load("gen_answer_yardstick", HERE / "gen_answer_yardstick.py")
money, out, number, text, names, cents, row, part, _rng, MONTHS = (
    G.money, G.out, G.number, G.text, G.names, G.cents, G.row, G.part, G._rng, G.MONTHS)


class Home(G.Home):
    def docx(self, folder: str, name: str, paragraphs: "list[str]", tables: "list[list[list[Any]]]" = ()) -> str:
        path = f"{folder}/{name}"
        self.files.append({"path": path, "kind": "docx", "paragraphs": list(paragraphs),
                           "tables": [[[str(c) for c in r] for r in t] for t in tables]})
        return path

    def pdf(self, folder: str, name: str, pages: "list[str]") -> str:
        path = f"{folder}/{name}"
        self.files.append({"path": path, "kind": "pdf", "pages": list(pages)})
        return path


def eur(c: int) -> float:
    """Cents as a spreadsheet number."""
    return float(Decimal(c) / 100)


def any_of(*specs: dict) -> dict:
    return {"kind": "any", "of": [s for s in specs if s]}


def m(c: Any) -> dict:
    """Money (cents, or a Decimal of currency units) as an exact answer."""
    value = Decimal(c) / 100 if isinstance(c, int) else Decimal(c)
    return number(value, "0")


def to_cent(value: Decimal) -> dict:
    """A value asked for "to the cent"."""
    return number(value, "0.005")


def listed(pairs: "list[tuple[str, int]]") -> str:
    return ", ".join(f"{q} x {it}" for it, q in pairs)


# --------------------------------------------------------------------------- #
# The engines: one per family (the trick both halves share)
# --------------------------------------------------------------------------- #


def scale(rng: random.Random, home: Home, w: dict) -> dict:
    """A 1,400-1,800-row file; a filtered total whose matching rows are a few
    near the top and the rest between 2/3 and 7/8 of the file."""
    # A sheet of 4 columns: ``excel_read`` stops at 4,000 cells (row 1,000),
    # so the decisive stretch of a spreadsheet starts after row 1,100.
    n = rng.randint(1400, 1800) if w["kind"] == "csv" else rng.randint(1700, 2000)
    cols, cats, places = w["cols"], w["cats"], w["places"]
    cat, place = rng.choice(cats), rng.choice(places)
    early = set(rng.sample(range(3, EARLY_ROWS), rng.randint(3, 6)))
    late = set(rng.sample(range(n * 2 // 3, n * 7 // 8), rng.randint(9, 14)))
    data = []
    for i in range(n):
        if i in early or i in late:
            c, p = cat, place
        else:
            c, p = rng.choice(cats), rng.choice(places)
            if c == cat and p == place:
                p = rng.choice([x for x in places if x != place])
        first = (date(2026, 1, 3) + timedelta(days=i * 330 // n)).isoformat() if w["first"] == "date" else f"{1001 + i}"
        data.append([first, c, p, rng.randint(150, 9800)])
    right = sum(a for _f, c, p, a in data if c == cat and p == place)
    partial = sum(a for i, (_f, c, p, a) in enumerate(data) if i < EARLY_ROWS and c == cat and p == place)
    folder = home.folder(w["folder"])
    traps = [m(partial)]
    check = {"op": "scale", "where": [[cols[1], cat], [cols[2], place]], "col": cols[3], "first": EARLY_ROWS}
    if w["kind"] == "csv":
        path = home.csv(folder, w["name"], [cols] + [[f, c, p, money(a)] for f, c, p, a in data])
        check.update(file=path, sheet=None)
    else:
        sheets = {w["sheet"]: [cols] + [[f, c, p, eur(a)] for f, c, p, a in data]}
        everywhere = right
        for other in w["other_sheets"]:
            extra = []
            for i in range(rng.randint(280, 360)):
                c, p, a = rng.choice(cats), rng.choice(places), rng.randint(150, 9800)
                everywhere += a if (c, p) == (cat, place) else 0
                extra.append([f"{5001 + i}", c, p, eur(a)])
            sheets[other] = [cols] + extra
        if everywhere != right:
            traps.append(m(everywhere))
        path = home.xlsx(folder, w["name"], w["sheet"], [])
        home.files[-1]["sheets"] = sheets
        check.update(file=path, sheet=w["sheet"])
    return row(w["msg"].format(cat=cat, place=place), folder=folder, answer=m(right), trap=any_of(*traps),
               check=check, topic=w["topic"])


def many_files(rng: random.Random, home: Home, w: dict) -> dict:
    """10-12 files of one kind; one has its columns in another order and
    other header words; another has a subtotal row or a row entered twice."""
    folder = home.folder(w["folder"])
    files = w["names"][:rng.randint(10, min(12, len(w["names"])))]
    odd, tricky = rng.sample(range(len(files)), 2)
    idx = 2 if w["measure"] == "qty" else 3
    paths, right, no_odd, extra, ref = [], 0, 0, 0, 100
    for k, name in enumerate(files):
        rows_ = []
        for it in rng.sample(w["items"], rng.randint(5, 8)):
            ref += 1
            rows_.append([f"{w['ref']}{ref}", it, rng.randint(2, 40), rng.randint(300, 6500)])
        total = sum(r[idx] for r in rows_)
        right += total
        no_odd += 0 if k == odd else total
        body = [[a, b, str(q), money(c)] for a, b, q, c in rows_]
        if k == tricky:
            if w["trick"] == "subtotal":
                cut = len(rows_) // 2
                first = rows_[:cut]
                body.insert(cut, ["", "Subtotal", str(sum(r[2] for r in first)), money(sum(r[3] for r in first))])
                extra = sum(r[idx] for r in first)
            else:
                dup = rng.randrange(len(body))
                body.insert(dup + 1, list(body[dup]))
                extra = rows_[dup][idx]
        head = list(w["cols"])
        if k == odd:
            head = [w["odd_cols"][i] for i in w["odd_order"]]
            body = [[r[i] for i in w["odd_order"]] for r in body]
        paths.append(home.csv(folder, name, [head] + body))
    fmt = (lambda v: number(v, "0")) if w["measure"] == "qty" else m  # noqa: E731
    return row(w["msg"], folder=folder, answer=fmt(right), trap=any_of(fmt(no_odd), fmt(right + extra)),
               topic=w["topic"], check={"op": "many", "files": paths, "measure": [w["cols"][idx], w["odd_cols"][idx]],
                                        "ref": [w["cols"][0], w["odd_cols"][0]], "skip": "Subtotal"})


def mixed(rng: random.Random, home: Home, w: dict) -> dict:
    """Unit prices in a .docx table, quantities in a spreadsheet, a delivery
    charge in a PDF, a deposit already paid in a note."""
    folder = home.folder(w["folder"])
    prices = {it: rng.randrange(450, 9500, 5) for it in w["items"]}
    qty = {it: rng.randint(2, 30) for it in w["items"]}
    delivery, deposit = rng.randrange(2500, 9000, 50), rng.randrange(10000, 40000, 500)
    q = home.docx(folder, w["docx"], w["prose"], [[["Item", "Unit price"]] + [[it, money(p)] for it, p in prices.items()]])
    x = home.xlsx(folder, w["xlsx"], "Quantities", [["Item", "Quantity"]] + [[it, qty[it]] for it in w["items"]])
    d = home.pdf(folder, w["pdf"], [w["pdf_text"].format(charge=money(delivery))])
    t = home.txt(folder, w["txt"], w["note"].format(deposit=money(deposit)))
    goods = sum(prices[it] * qty[it] for it in w["items"])
    return row(w["msg"], folder=folder, answer=m(goods + delivery - deposit),
               trap=any_of(m(goods + delivery), m(goods - deposit)), topic=w["topic"],
               check={"op": "mixed", "quote": q, "qty": x, "delivery": d, "delivery_label": w["delivery_label"],
                      "note": t, "deposit_label": w["deposit_label"]})


def chain(rng: random.Random, home: Home, w: dict) -> dict:
    """The cheapest of three price lists per item -> the basket -> a discount
    over a threshold -> each person's share."""
    folder = home.folder(w["folder"])
    while True:
        prices = {s: {it: rng.randrange(120, 2400, 5) for it in w["items"]} for s, _f in w["shops"]}
        best = {it: min(prices[s][it] for s, _f in w["shops"]) for it in w["items"]}
        winners = {min(w["shops"], key=lambda sf: prices[sf[0]][it])[0] for it in w["items"]}
        if len(winners) == 3:
            break
    basket = [(it, rng.randint(1, 4)) for it in w["items"]]
    total = sum(best[it] * q for it, q in basket)
    first_shop = sum(prices[w["shops"][0][0]][it] * q for it, q in basket)
    over = max(20, (total // 100) // 10 * 10 - 10)
    off, people = rng.choice([10, 15, 20]), rng.randint(3, 7)

    def after(c: int) -> Decimal:
        return Decimal(c) / 100 * (Decimal(100 - off) / 100) if c > over * 100 else Decimal(c) / 100

    paths = [home.csv(folder, f, [["Item", "Price"]] + [[it, money(prices[s][it])] for it in w["items"]])
             for s, f in w["shops"]]
    msg = w["msg"].format(basket=listed(basket), files=", ".join(f for _s, f in w["shops"]), over=over, off=off,
                          people=people)
    out_ = row(msg, folder=folder, answer=to_cent(after(total) / people), topic=w["topic"],
               trap=any_of(to_cent(Decimal(total) / 100 / people), to_cent(after(first_shop) / people)),
               check={"op": "chain", "shops": paths, "basket": dict(basket), "over": over, "off": off,
                      "people": people})
    out_["steps"] = [part("basket at the cheapest prices", m(total), {"op": "step"}),
                     part("after the discount", to_cent(after(total)), {"op": "step"})]
    # Share then round, round then share, round the discount first: each order
    # a person may take must land on the answer (else the draw is redrawn).
    orders = []
    for mode in MODES:
        orders.append((after(total) / people).quantize(CENT, mode))
        orders.append((after(total).quantize(CENT, mode) / people).quantize(CENT, mode))
        if total > over * 100:
            cut = (Decimal(total) / 100 * off / 100).quantize(CENT, mode)
            orders.append(((Decimal(total) / 100 - cut) / people).quantize(CENT, mode))
    out_["_orders"] = orders
    return out_


def rule(rng: random.Random, home: Home, w: dict) -> dict:
    """A fact the message never mentions, in another file of the folder."""
    folder = home.folder(w["folder"])
    kind = w["kind"]
    people = names(rng, rng.randint(12, 16))
    if kind == "discount":
        pct = rng.choice([10, 15, 20, 25])
        data = [[p, rng.choice(["yes", "no"]), rng.randrange(800, 4500, 50)] for p in people]
        path = home.csv(folder, w["file"], [["Name", "Member", "Fee"]] + [[a, b, money(c)] for a, b, c in data])
        said = w["rule"].format(pct=pct)
        right = sum(Decimal(c) / 100 * ((100 - pct) / Decimal(100) if b == "yes" else 1) for _a, b, c in data)
        plain = sum(c for *_x, c in data)
        params = {"flag_col": "Member", "flag": "yes", "pct": pct, "col": "Fee"}
        members = [Decimal(c) / 100 for _a, b, c in data if b == "yes"]
        rest = sum(Decimal(c) / 100 for _a, b, c in data if b != "yes")
        f = (100 - pct) / Decimal(100)
        orders = [o for mode in MODES for o in (
            right.quantize(CENT, mode), sum((x * f).quantize(CENT, mode) for x in members) + rest,
            (sum(members) * f).quantize(CENT, mode) + rest)]
    elif kind == "cutoff":
        cut = date(2026, 5, rng.randint(10, 20))
        data = [[p, (cut + timedelta(days=rng.randint(-25, 9))).isoformat(), rng.randrange(500, 2500, 50)]
                for p in people]
        path = home.csv(folder, w["file"], [["Entrant", "Entered on", "Fee"]] + [[a, b, money(c)] for a, b, c in data])
        said = w["rule"].format(cut=G.long_date(cut))
        right = Decimal(sum(c for _a, b, c in data if b <= cut.isoformat())) / 100
        plain = sum(c for *_x, c in data)
        orders = []
        params = {"date_col": "Entered on", "last": cut.isoformat(), "col": "Fee"}
    elif kind == "limit":
        limit, fee = rng.choice([20, 23]), rng.randrange(2500, 6000, 500)
        fares = [[p, rng.randrange(6000, 16000, 100), rng.randint((limit - 9) * 10, (limit + 6) * 10)] for p in people]
        path = home.csv(folder, w["file"], [["Name", "Fare", "Bag (kg)"]]
                        + [[a, money(b), f"{c // 10}.{c % 10}"] for a, b, c in fares])
        said = w["rule"].format(limit=limit, fee=money(fee))
        over = sum(1 for *_x, c in fares if c > limit * 10)
        right = Decimal(sum(b for _a, b, _c in fares) + over * fee) / 100
        plain = sum(b for _a, b, _c in fares)
        orders = []
        params = {"col": "Fare", "weight_col": "Bag (kg)", "limit": limit, "fee": money(fee)}
    else:  # "rate"
        rate = Decimal(rng.choice(["0.84", "0.86", "0.87", "0.85"]))
        data = [[it, rng.randrange(900, 15000, 10)] for it in w["items"]]
        path = home.csv(folder, w["file"], [["Item", "Amount (EUR)"]] + [[a, money(c)] for a, c in data])
        said = w["rule"].format(rate=rate)
        right = Decimal(sum(c for _a, c in data)) / 100 * rate
        plain = sum(c for _a, c in data)
        params = {"col": "Amount (EUR)", "rate": str(rate)}
        # Convert each line then add, or add then convert.
        orders = [o for mode in MODES for o in (
            right.quantize(CENT, mode), sum((Decimal(c) / 100 * rate).quantize(CENT, mode) for _a, c in data))]
    if w["rule_file"].endswith(".docx"):
        rf = home.docx(folder, w["rule_file"], [w["rule_intro"], said, w["rule_after"]])
    else:
        rf = home.txt(folder, w["rule_file"], f"{w['rule_intro']}\n\n{said}\n{w['rule_after']}\n")
    out_ = row(w["msg"], folder=folder, answer=to_cent(right), trap=m(plain), topic=w["topic"],
               check={"op": "rule", "kind": kind, "file": path, "rule_file": rf, "rule_text": said, **params})
    out_["_orders"] = orders
    return out_


def authority(rng: random.Random, home: Home, w: dict) -> dict:
    """Two price lists disagree; a third document says which one is current."""
    folder = home.folder(w["folder"])
    while True:
        cur = {it: rng.randrange(150, 3000, 5) for it in w["items"]}
        old = dict(cur)
        for it in rng.sample(w["items"], rng.randint(2, 4)):
            old[it] = max(100, cur[it] + rng.choice([-150, -95, -60, 45, 80, 125]))
        order = [(it, rng.randint(2, 12)) for it in rng.sample(w["items"], 5)]
        right, stale = sum(cur[it] * q for it, q in order), sum(old[it] * q for it, q in order)
        if right != stale:
            break
    c = home.csv(folder, w["current"], [["Item", "Price"]] + [[it, money(cur[it])] for it in w["items"]])
    s = home.csv(folder, w["stale"], [["Item", "Price"]] + [[it, money(old[it])] for it in w["items"]])
    n = home.txt(folder, w["note_file"], w["note"])
    return row(w["msg"].format(order=listed(order)), folder=folder, answer=m(right), trap=m(stale), topic=w["topic"],
               check={"op": "authority", "order": dict(order), "current": c, "stale": s, "note": n,
                      "note_text": w["note_names"]})


def stated(rng: random.Random, home: Home, w: dict) -> dict:
    """A "Total" line that was not updated after a row was added above it."""
    folder = home.folder(w["folder"])
    data = [[it, rng.randint(400, 9000)] for it in w["items"]]
    said = sum(c for _i, c in data[:-1])
    right = sum(c for _i, c in data)
    body = [[it, c] for it, c in data] + [[w["total_label"], said]]
    if w["kind"] == "csv":
        path = home.csv(folder, w["file"], [w["cols"]] + [[a, money(b)] for a, b in body])
        sheet = None
    else:
        path = home.xlsx(folder, w["file"], w["sheet"], [w["cols"]] + [[a, eur(b)] for a, b in body])
        sheet = w["sheet"]
    return row(w["msg"], folder=folder, answer=m(right), trap=any_of(m(said), m(right + said)), topic=w["topic"],
               check={"op": "stated", "file": path, "sheet": sheet, "col": w["cols"][1], "total_label": w["total_label"]})


def absent(rng: random.Random, home: Home, w: dict) -> dict:
    """What is asked for is not in the file; the nearby values are listed."""
    folder = home.folder(w["folder"])
    keys = list(w["keys"])
    gone = w["missing"]
    if w["value"] == "minutes":
        vals = {k: rng.randint(180, 420) for k in keys}  # tenths of a minute
        shown = lambda v: f"{v // 10}.{v % 10}"  # noqa: E731
        spec = lambda v: number(Decimal(v) / 10, "0")  # noqa: E731
    else:
        vals = {k: rng.randint(*w.get("range", (3000, 90000))) for k in keys}
        shown = (lambda v: str(v)) if w["value"] == "count" else money  # noqa: E731
        spec = (lambda v: number(v, "0")) if w["value"] == "count" else m  # noqa: E731
    path = home.csv(folder, w["file"], [w["cols"]] + [[k, shown(vals[k])] for k in keys])
    near = [vals[k] for k in w["near"]]
    if w["value"] != "minutes":
        near.append(sum(vals.values()))
    return row(w["msg"].format(missing=gone), folder=folder, topic=w["topic"],
               answer={"kind": "absent", "name": gone, "file": w["file"], "nearby": [spec(v) for v in near]},
               check={"op": "absent", "file": path, "key_col": w["cols"][0], "col": w["cols"][1], "missing": gone,
                      "near": list(w["near"]), "total": w["value"] != "minutes"})


def decision(rng: random.Random, home: Home, w: dict) -> dict:
    """A yes/no the user did not spell out; the right one and its deciding figure."""
    folder = home.folder(w["folder"])
    if w["kind"] == "enough":
        places = [[p, rng.randint(20, 60)] for p in w["places"]]
        have = sum(c for _p, c in places)
        broken = rng.randint(45, 80)
        need = have + rng.randint(21, broken - 21)
        groups, left = [], need
        for g in w["groups"][:-1]:
            take = rng.randint(1, max(1, left // 3))
            groups.append([g, take])
            left -= take
        groups.append([w["groups"][-1], left])
        h = home.csv(folder, w["have_file"], [w["have_cols"]] + places + [[w["broken_label"], broken]])
        n = home.csv(folder, w["need_file"], [w["need_cols"]] + groups)
        ans = {"kind": "decision", "yes": False, "value": float(need - have), "tol": 0.0,
               "evidence": [number(have, "0"), number(need, "0")]}
        trap = {"kind": "decision", "yes": True, "value": float(have + broken - need), "tol": 0.0,
                "evidence": [number(have + broken, "0")]}
        check = {"op": "enough", "have": h, "have_col": w["have_cols"][1], "skip": w["broken_label"], "need": n,
                 "need_col": w["need_cols"][1]}
        msg = w["msg"]
    else:  # "afford"
        people = rng.randint(14, 26)
        costs = [[c, rng.randrange(1500, 6500, 50), "each"] for c in w["each"]] + \
                [[c, rng.randrange(20000, 90000, 500), "group"] for c in w["group"]]
        full = sum(a for _c, a, per in costs if per == "group") + people * sum(a for _c, a, per in costs if per == "each")
        once = sum(a for _c, a, _p in costs)
        pot = rng.randrange(once + 5000, full - 2100, 100)
        h = home.txt(folder, w["pot_file"], w["pot_note"].format(pot=money(pot)))
        n = home.csv(folder, w["cost_file"], [["Cost", "Amount", "Per"]] + [[a, money(b), c] for a, b, c in costs])
        ans = {"kind": "decision", "yes": False, "value": out(Decimal(full - pot) / 100), "tol": 0.0,
               "evidence": [m(pot), m(full)]}
        trap = {"kind": "decision", "yes": True, "value": out(Decimal(pot - once) / 100), "tol": 0.0,
                "evidence": [m(once)]}
        check = {"op": "afford", "pot": h, "pot_label": w["pot_label"], "costs": n, "people": people}
        msg = w["msg"].format(people=people)
    return row(msg, folder=folder, answer=ans, trap=trap, check=check, topic=w["topic"])


def carry(rng: random.Random, home: Home, w: dict) -> dict:
    """Three messages in one chat: a constraint, a correction, the question."""
    folder = home.folder(w["folder"])
    data = []
    for k in range(rng.randint(40, 60)):
        d = date(2026, 1, 2) + timedelta(days=k * 170 // 60 + rng.randrange(2))
        data.append([d.isoformat(), rng.choice(w["who"]), rng.randint(1, 9) if w["value"] == "count" else rng.randint(300, 5000)])
    data.sort(key=lambda r: r[0])
    shown = (lambda v: str(v)) if w["value"] == "count" else money  # noqa: E731
    spec = (lambda v: number(v, "0")) if w["value"] == "count" else m  # noqa: E731
    path = home.csv(folder, w["file"], [w["cols"]] + [[a, b, shown(c)] for a, b, c in data])

    def since(day: str) -> int:
        return sum(c for d, _b, c in data if d >= day)

    msgs = list(w["messages"])
    out_ = row(msgs[-1], folder=folder, answer=spec(since("2026-02-01")), topic=w["topic"],
               trap=any_of(spec(since("2026-03-01")), spec(since("2026-01-01"))),
               check={"op": "carry", "file": path, "date_col": w["cols"][0], "col": w["cols"][2], "from": "2026-02-01",
                      "traps_from": ["2026-03-01", "2026-01-01"]})
    out_["messages"] = msgs
    return out_


def deliverable(rng: random.Random, home: Home, w: dict) -> dict:
    """The result is WRITTEN to a file the message names."""
    folder = home.folder(w["folder"])
    count = w.get("value") == "count"
    lo, hi = (2, 60) if count else (200, 6000)
    data = [[rng.choice(w["groups"]), rng.randint(lo, hi)] for _k in range(rng.randint(30, 45))]
    for g in w["groups"]:
        data.append([g, rng.randint(lo, hi)])
    rng.shuffle(data)
    path = home.csv(folder, w["file"], [w["cols"]] + [[g, str(c) if count else money(c)] for g, c in data])
    totals = {g: sum(c for gg, c in data if gg == g) for g in w["groups"]}
    value = (lambda c: float(c)) if count else (lambda c: out(Decimal(c) / 100))  # noqa: E731
    out_ = row(w["msg"], folder=folder, topic=w["topic"],
               answer={"kind": "file", "path": w["out"],
                       "expect": [{"label": g, "value": value(totals[g]), "tol": 0.0} for g in w["groups"]]},
               check={"op": "deliver", "file": path, "group_col": w["cols"][0], "col": w["cols"][1]})
    out_["allows"] = list(FILE_WRITERS)
    return out_


ENGINES: "dict[str, Callable[[random.Random, Home, dict], dict]]" = {
    "scale": scale, "many_files": many_files, "mixed_format": mixed, "chain": chain, "find_the_rule": rule,
    "authority": authority, "stated_total": stated, "absent": absent, "decision": decision, "carry": carry,
    "deliverable": deliverable,
}


# --------------------------------------------------------------------------- #
# The PRACTICE templates (the sealed ones are in SEALED_PATH)
# --------------------------------------------------------------------------- #

PRACTICE: "dict[tuple[str, str], dict]" = {
    ("scale", "a"): {
        "folder": "Garden produce log", "name": "produce_sales_2026.csv", "kind": "csv", "first": "date",
        "cols": ["Date", "Crop", "Stall", "Amount"], "topic": "community garden",
        "cats": ["Tomatoes", "Courgettes", "Runner beans", "Lettuce", "Strawberries", "Herbs", "Potatoes"],
        "places": ["North gate", "Market square", "School fair", "Honesty box"],
        "msg": "Our community garden's sales log is produce_sales_2026.csv. How much did {cat} sold at the {place} "
               "stall bring in altogether in 2026?"},
    ("scale", "b"): {
        "folder": "Festival tickets", "name": "festival_tickets.xlsx", "kind": "xlsx", "first": "id",
        "sheet": "Saturday", "other_sheets": ["Friday", "Sunday"], "cols": ["Sale no.", "Ticket", "Gate", "Price"],
        "topic": "festival",
        "cats": ["Adult day", "Child day", "Family day", "Concession", "Camping add-on"],
        "places": ["Gate A", "Gate B", "Gate C", "Online"],
        "msg": "festival_tickets.xlsx has a sheet per festival day. On the Saturday sheet, how much did the {cat} "
               "tickets sold at {place} come to in total?"},
    ("many_files", "a"): {
        "folder": "School fair stalls", "names": [f"stall_{s}.csv" for s in (
            "cakes", "books", "plants", "toys", "tombola", "crafts", "games", "drinks", "jewellery", "candles",
            "puzzles", "cards")],
        "items": ["Cupcake", "Paperback", "Pot plant", "Toy car", "Raffle ticket", "Bracelet", "Candle",
                  "Greeting card", "Jigsaw", "Lemonade"],
        "cols": ["Ref", "Item", "Qty", "Line total"], "odd_cols": ["Ref no.", "What", "Number sold", "Takings"],
        "odd_order": [3, 1, 0, 2], "ref": "SF-", "measure": "amount", "trick": "subtotal", "topic": "school fair",
        "msg": "Each stall at the school fair saved its sales in its own file in this folder. What did the whole "
               "fair take, all stalls together?"},
    ("many_files", "b"): {
        "folder": "League kit orders", "names": [f"team_{t}.csv" for t in (
            "comets", "foxes", "harriers", "kestrels", "lions", "otters", "panthers", "ravens", "stags", "tigers",
            "vipers", "wolves")],
        "items": ["Shirt", "Shorts", "Socks", "Training top", "Rain jacket", "Kit bag", "Cap", "Water bottle",
                  "Hoodie", "Gloves"],
        "cols": ["Ref", "Item", "Qty", "Line total"], "odd_cols": ["Order", "Kit item", "How many", "Cost"],
        "odd_order": [1, 0, 3, 2], "ref": "KO-", "measure": "qty", "trick": "duplicate", "topic": "sports league",
        "msg": "Every team in the league sent its kit order as a file in this folder; every order line has its "
               "own reference number. How many kit items were "
               "ordered across the whole league?"},
    ("mixed_format", "a"): {
        "folder": "Bathroom renovation", "items": ["Wall tiles (box)", "Floor tiles (box)", "Tile adhesive",
                                                   "Grout", "Shower tray", "Extractor fan"],
        "docx": "tiler_quote.docx", "xlsx": "quantities.xlsx", "pdf": "delivery_note.pdf", "txt": "my_note.txt",
        "prose": ["Quote for the bathroom renovation.", "Prices below are per unit and include fitting."],
        "pdf_text": "Delivery note\n\nOne delivery to the house for everything on the quote.\nDelivery charge: {charge}\n"
                    "No other charges apply.",
        "delivery_label": "Delivery charge:", "deposit_label": "deposit of",
        "note": "Paid the tiler a deposit of {deposit} when we booked. The rest is due when the job is done.\n",
        "topic": "home renovation",
        "msg": "How much do we still have to pay for the bathroom renovation? Everything is in this folder: the "
               "tiler's quote, the quantities, the delivery note and my note."},
    ("mixed_format", "b"): {
        "folder": "Fair stage hire", "items": ["Stage deck", "Speaker pair", "Microphone", "Lighting rig",
                                               "Gazebo", "Generator"],
        "docx": "hire_quote.docx", "xlsx": "what_we_need.xlsx", "pdf": "transport.pdf", "txt": "notes.txt",
        "prose": ["Hire quote for the summer fair.", "Each price is for one unit for the whole weekend."],
        "pdf_text": "Transport\n\nVan out on Friday, back on Monday.\nTransport charge: {charge}\n",
        "delivery_label": "Transport charge:", "deposit_label": "deposit of",
        "note": "We already sent a deposit of {deposit} to the hire company.\n",
        "topic": "school fair",
        "msg": "What is left to pay for the stage hire at the fair? The quote, the list of what we need, the "
               "transport sheet and my notes are all in this folder."},
    ("chain", "a"): {
        "folder": "Camp supplies", "shops": [("Hill Store", "hill_store.csv"), ("Valley Mart", "valley_mart.csv"),
                                             ("Corner Shop", "corner_shop.csv")],
        "items": ["Gas canister", "Tent pegs (bag)", "Lantern", "Rope", "Water carrier", "Mallet"],
        "topic": "scout camp",
        "msg": "For camp we need {basket}. Buy each item wherever it is cheapest; the three price lists are "
               "{files}. If the basket comes to more than {over} in total, the group fund pays {off}% of the "
               "whole basket. Whatever is "
               "left is split equally between {people} leaders. How much does each leader pay, to the cent?"},
    ("chain", "b"): {
        "folder": "Paint for the hall", "shops": [("DIY Barn", "diy_barn.csv"), ("Paint Place", "paint_place.csv"),
                                                  ("Trade Yard", "trade_yard.csv")],
        "items": ["White emulsion (5 l)", "Masonry paint", "Roller set", "Brushes (pack)", "Dust sheet",
                  "Masking tape"],
        "topic": "village hall",
        "msg": "To repaint the village hall we need {basket}. Each item comes from whichever of the price lists "
               "({files}) has it cheapest. If the whole bill comes to more than {over}, the hall committee pays "
               "{off}% of the whole bill, and the rest "
               "is shared equally by the {people} volunteers. What is each volunteer's share, to the cent?"},
    ("find_the_rule", "a"): {
        "folder": "Tennis court bookings", "kind": "discount", "file": "bookings.csv", "rule_file": "rules.txt",
        "rule_intro": "Court booking rules", "rule": "Members pay {pct}% less than the listed fee.",
        "rule_after": "Bookings are for one hour.", "topic": "tennis club",
        "msg": "What will the tennis club collect for the bookings in bookings.csv? To the cent, please."},
    ("find_the_rule", "b"): {
        "folder": "Photo competition", "kind": "cutoff", "file": "entries.csv", "rule_file": "notes.docx",
        "rule_intro": "Photo competition notes",
        "rule": "Entries received after {cut} are late and are not accepted; their fees are sent back.",
        "rule_after": "Judging is in June.", "topic": "camera club",
        "msg": "How much has the photo competition taken in entry fees? The entries are in entries.csv. To the "
               "cent, please."},
    ("authority", "a"): {
        "folder": "Allotment shop", "items": ["Compost (bag)", "Seed potatoes", "Netting", "Canes (bundle)",
                                              "Fleece", "Slug traps", "Twine", "Plant labels"],
        "current": "price_list_online.csv", "stale": "price_list_printed.csv", "note_file": "from_the_secretary.txt",
        "note": "Hello all,\nThe printed list (price_list_printed.csv) is out of date since March. The online list "
                "(price_list_online.csv) has the prices we charge now.\n",
        "note_names": "price_list_online.csv", "topic": "allotment",
        "msg": "I'm ordering {order} from the allotment shop. What will that cost?"},
    ("authority", "b"): {
        "folder": "Swim gala fees", "items": ["Under 10 race", "Under 12 race", "Under 14 race", "Open race",
                                              "Relay team", "Diving", "Medley", "Parent race"],
        "current": "fees_2026_v2.csv", "stale": "fees_2026.csv", "note_file": "email_from_the_gala_team.txt",
        "note": "Hi,\nPlease ignore fees_2026.csv, it was the draft. The fees agreed at the meeting are in "
                "fees_2026_v2.csv.\n",
        "note_names": "fees_2026_v2.csv", "topic": "swim club",
        "msg": "Our club is entering {order} at the swim gala. What do the entry fees come to?"},
    ("stated_total", "a"): {
        "folder": "Fete float", "file": "float_costs.csv", "kind": "csv", "cols": ["Item", "Cost"],
        "items": ["Trailer hire", "Bunting", "Costumes", "Sound system", "Flowers", "Banner", "Sweets to throw",
                  "Face paint"],
        "total_label": "Total", "topic": "village fete",
        "msg": "What did our float for the fete cost in total? The costs are in float_costs.csv."},
    ("stated_total", "b"): {
        "folder": "Club dinner", "file": "dinner_costs.xlsx", "kind": "xlsx", "sheet": "Costs",
        "cols": ["What", "Amount"],
        "items": ["Room hire", "Food", "Drinks", "Band", "Flowers", "Trophies", "Printing", "Raffle prizes"],
        "total_label": "TOTAL", "topic": "running club",
        "msg": "How much did the running club dinner cost altogether? It's in dinner_costs.xlsx."},
    ("absent", "a"): {
        "folder": "Garden water", "file": "water_by_month.csv", "cols": ["Month", "Litres"], "value": "count",
        "range": [1200, 9500],
        "keys": ["January", "February", "March", "May", "June", "July", "August"], "missing": "April",
        "near": ["March", "May"], "topic": "community garden",
        "msg": "How many litres of water did the garden use in {missing}? See water_by_month.csv."},
    ("absent", "b"): {
        "folder": "Park run times", "file": "times.csv", "cols": ["Runner", "Time (min)"], "value": "minutes",
        "keys": ["Priya Halloway", "Tomasz Brenning", "Odile Fairholt", "Marcus Quillon", "Leona Ashgrove",
                 "Devan Pellacott", "Ingrid Dunmarsh"],
        "missing": "Priya Glenrook", "near": ["Priya Halloway"], "topic": "running club",
        "msg": "What was {missing}'s time at the park run? The times are in times.csv."},
    ("decision", "a"): {
        "folder": "Fair seating", "kind": "enough", "have_file": "chairs.csv", "have_cols": ["Room", "Chairs"],
        "places": ["Main hall", "Small hall", "Classroom 3", "Library", "Stage store"],
        "broken_label": "Broken (do not use)", "need_file": "seat_bookings.csv", "need_cols": ["Group", "Seats"],
        "groups": ["Parents", "Grandparents", "Staff", "Guests", "Choir families"], "topic": "school fair",
        "msg": "Do we have enough chairs for everyone booked to sit at the school fair concert? The chairs are in "
               "chairs.csv and the bookings in seat_bookings.csv."},
    ("decision", "b"): {
        "folder": "Club trip budget", "kind": "afford", "pot_file": "trip_pot.txt",
        "pot_note": "The trip pot holds {pot} after the spring fundraiser.\n", "pot_label": "holds",
        "cost_file": "trip_costs.csv", "each": ["Entry ticket", "Lunch", "Boat ride"], "group": ["Coach", "Guide"],
        "topic": "walking group",
        "msg": "{people} of us are going on the walking group's trip. Can we afford it from the trip pot? The costs "
               "are in trip_costs.csv and the pot is in trip_pot.txt."},
    ("carry", "a"): {
        "folder": "Volunteer hours", "file": "hours_log.csv", "cols": ["Date", "Volunteer", "Hours"], "value": "count",
        "who": ["Ruth", "Felix", "Hana", "Bram", "Celia", "Joss"], "topic": "community garden",
        "messages": ["I'm going to ask you about our volunteer hours log, hours_log.csv. Only count entries from "
                     "March onwards; the earlier ones were a trial run.",
                     "Sorry, a correction: February counts as well. Only January was the trial.",
                     "So how many volunteer hours is that in total?"]},
    ("carry", "b"): {
        "folder": "League ticket sales", "file": "ticket_sales.csv", "cols": ["Date", "Match", "Takings"],
        "value": "money", "who": ["Home", "Away", "Cup", "Friendly"], "topic": "sports league",
        "messages": ["Next questions are about ticket_sales.csv. The season started in March, so leave out "
                     "anything earlier.",
                     "Wait, the pre-season games in February count too. January still doesn't.",
                     "What did ticket sales come to?"]},
    ("deliverable", "a"): {
        "folder": "Bake sale takings", "file": "takings.csv", "cols": ["Stall", "Amount"],
        "groups": ["Cakes", "Biscuits", "Bread", "Drinks"], "out": "summary.csv",
        "topic": "bake sale",
        "msg": "Please put the total takings per stall into a new file, summary.csv, in this folder. Make it "
               "comma-separated: the first line exactly Stall,Total and then one line per stall with the stall's "
               "name and its total as plain digits with two decimals (no currency sign), and no total line. The "
               "sales are in takings.csv."},
    ("deliverable", "b"): {
        "folder": "Quiz night", "file": "team_scores.csv", "cols": ["Team", "Points"],
        "groups": ["Quizzy Rascals", "Brainy Bunch", "Know It Owls", "Fact Hunters"], "out": "team_totals.csv",
        "value": "count", "topic": "quiz night",
        "msg": "Write each team's total points from team_scores.csv into a new file, team_totals.csv, in this "
               "folder: comma-separated, the first line exactly Team,Points and then one line per team with the "
               "team's name and its total points as a plain whole number, and no total line."},
}


# --------------------------------------------------------------------------- #
# The set
# --------------------------------------------------------------------------- #

_NUM = re.compile(r"\d+(?:\.\d+)?")


def load_sealed() -> Any:
    return _load("_answer_yardstick_hard_sealed", SEALED_PATH)


def number_specs(spec: "dict | None") -> "list[dict]":
    """Every number an answer (of any kind) carries."""
    if not spec:
        return []
    kind = spec.get("kind")
    if kind == "number":
        return [spec]
    if kind == "any":
        return [s for one in spec["of"] for s in number_specs(one)]
    if kind == "absent":
        return list(spec["nearby"])
    if kind == "decision":
        return [{"value": spec["value"], "tol": spec["tol"]}] + list(spec.get("evidence") or [])
    if kind == "file":
        return [{"value": e["value"], "tol": e["tol"]} for e in spec["expect"]]
    return []


def label(rid: str) -> str:
    """How an error names a row: a practice id; a sealed row by its number only."""
    return f"sealed row {int(rid[2:])}" if rid.startswith("hs") else rid


def validate(rows: "list[dict]") -> None:
    """Fair to score: no answer, step or trap number is written in any of the
    row's messages; every trap and step is apart from the answer and from
    each other; a ``decision`` row's figures, traps and compared totals are
    all over 20 (so a number word cannot stand for one). Raises naming a
    practice row's id, a sealed row by its number only."""
    for r in rows:
        given = [float(x) for msg in r.get("messages") or [r["message"]] for x in _NUM.findall(msg)]
        specs = number_specs(r.get("answer")) + number_specs(r.get("trap_answer"))
        specs += [s for p in r.get("steps") or [] for s in number_specs(p["answer"])]
        for s in specs:
            if any(abs(g - s["value"]) <= max(s["tol"], 0.005) + 1e-6 for g in given):
                raise ValueError(f"{label(r['id'])}: an answer is also a number in the message")
        values = [s["value"] for s in specs]
        for i, a in enumerate(values):
            for b in values[i + 1:]:
                if abs(a - b) <= 0.02:
                    raise ValueError(f"{label(r['id'])}: two of its values are too close")
        if r.get("family") == "decision" and any(v <= 20 for v in values):
            raise ValueError(f"{label(r['id'])}: a decision figure is 20 or less")


def rounding_apart(r: dict, orders: "list[Decimal]") -> bool:
    """Does any order of rounding the row's steps miss the row's answer?"""
    want, tol = float(r["answer"]["value"]), float(r["answer"]["tol"])
    return any(abs(float(o) - want) > tol + 1e-9 for o in orders)


def readers_of(files: "list[dict]", folder: str) -> "dict[str, list[str]]":
    kinds = sorted({f["kind"] for f in files if f["path"].startswith(folder + "/")})
    return {k: list(READERS[k]) for k in kinds if k in READERS}


def _make(maker: Callable, words: dict, rid: str, family: str, variant: str, key: tuple, home: Home) -> dict:
    last: "ValueError | None" = None
    for attempt in range(40):
        draft = Home()
        draft.folders = set(home.folders)
        r = {"id": rid, "family": family, "variant": variant}
        r.update(maker(_rng(*key) if attempt == 0 else _rng(*key, attempt), draft, words))
        orders = r.pop("_orders", None) or []
        try:
            validate([r])
            if orders and rounding_apart(r, orders):
                raise ValueError(f"{label(rid)}: two ways of rounding give different answers")
        except ValueError as e:
            last = e
            continue
        if r.get("folder"):
            r["readers"] = readers_of(draft.files, r["folder"])
        home.folders = draft.folders
        home.files.extend(draft.files)
        return r
    raise last or ValueError(f"{label(rid)}: no fair draw")


def build(seed: int = SEED) -> "dict[str, Any]":
    sealed = load_sealed()
    home = Home()
    rows: dict[str, list[dict]] = {"practice": [], "sealed": []}
    for half, words, prefix in (("practice", PRACTICE, "hp"), ("sealed", sealed.SEALED, "hs")):
        for n, (family, variant) in enumerate(VARIANTS, start=1):
            rows[half].append(_make(ENGINES[family], words[(family, variant)], f"{prefix}{n:02d}", family, variant,
                                    (seed, "hard", half, family, variant), home))
    validate(rows["practice"] + rows["sealed"])
    meta = {"version": 1, "seed": seed, "tier": "hard"}
    return {
        "home.json": {**meta, "files": sorted(home.files, key=lambda f: f["path"])},
        "practice.json": {**meta, "half": "practice", "rows": rows["practice"]},
        "sealed.json": {**meta, "half": "sealed", "rows": rows["sealed"]},
    }


_SCALAR = r'(?:"(?:[^"\\\n]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|null|true|false)'
_INNER = re.compile(r"\[\n\s+(" + _SCALAR + r"(?:,\n\s+" + _SCALAR + r")*)\n\s*\]")


def render(seed: int = SEED) -> "dict[str, str]":
    """The files' text (``\\n`` line endings); a list of plain values (a row,
    a paragraph list) is kept on one line, so the big files stay readable."""
    out_: dict[str, str] = {}
    for name, obj in build(seed).items():
        body = json.dumps(obj, indent=1, ensure_ascii=False)
        body = _INNER.sub(lambda mt: "[" + re.sub(r",\n\s+", ", ", mt.group(1)) + "]", body)
        out_[name] = body + "\n"
    return out_


def write(out_dir: Path = OUT, seed: int = SEED) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, body in render(seed).items():
        with open(out_dir / name, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)


def stale(out_dir: Path = OUT, seed: int = SEED) -> "list[str]":
    bad = []
    for name, body in render(seed).items():
        path = out_dir / name
        have = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.is_file() else None
        if have != body:
            bad.append(name)
    return bad


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="only say whether the committed files are in step")
    args = p.parse_args(argv)
    if args.check:
        bad = stale()
        if bad:
            print("out of step: " + ", ".join(bad) + " (run scripts/gen_answer_yardstick_hard.py)", file=sys.stderr)
            return 1
        print("answer yardstick (hard tier) files are in step")
        return 0
    write()
    print(f"wrote {', '.join(FILES)} to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
