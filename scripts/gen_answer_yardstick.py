"""Writes the answer yardstick (``tests/fixtures/answer_yardstick_v1/``) from
one seed: the made-up home's manifest (``home.json``) and the two halves of
the task set (``practice.json``, ``sealed.json``).

WHICH WORDS GO TO WHICH HALF IS FIXED HERE, NEVER BY THE SEED. Every variant
has one hand-written template per half: the PRACTICE templates are in this
file, the SEALED ones in ``scripts/_answer_yardstick_sealed.py`` (do not read
that file for ideas). The seed changes only the numbers, the made-up names
and the picks inside a template, so a new seed is NOT a fresh set: a fix
found by reading sealed misses is checked on newly written templates.

Every expected answer is COMPUTED here from the data this script made (integer
cents and ``Decimal``, so a build on any computer writes the same bytes); no
answer is typed by hand. Each row also carries a ``check``: a plain
description of how its answer follows from the files or the message, which
``tests/test_answer_yardstick_v1.py`` recomputes with its own code.

    uv run python scripts/gen_answer_yardstick.py           # write the files
    uv run python scripts/gen_answer_yardstick.py --check   # the files are in step

Everything is invented and everyday (a household, clubs, a small shop, sport,
recipes, school): no real person, company or address, and no value shaped like
a credential, a key, a card or an account number.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import re
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "answer_yardstick_v1"
SEALED_PATH = Path(__file__).resolve().parent / "_answer_yardstick_sealed.py"
SEED = 20261208
FAMILIES = ("file_compute", "message_compute", "trap", "disagree", "lookup", "multi_part", "quick")
FILES = ("home.json", "practice.json", "sealed.json")

FIRST = ("Priya", "Tomasz", "Odile", "Marcus", "Leona", "Devan", "Ingrid", "Kofi", "Ruth", "Felix",
         "Hana", "Bram", "Celia", "Joss", "Nadia", "Owen", "Signe", "Theo", "Wren", "Yusuf",
         "Amara", "Gus", "Ida", "Lars", "Mabel", "Rafe")
LAST = ("Halloway", "Brenning", "Fairholt", "Quillon", "Ashgrove", "Pellacott", "Dunmarsh", "Glenrook",
        "Wrenfield", "Corwell", "Hollinsby", "Marlowby", "Thistlecombe", "Brindlemoor", "Kettleby",
        "Pennick", "Sallowfield", "Ottercombe")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")
#: Unit words an answer's second everyday form must be written with.
KG = ["kg", "kgs", "kilograms", "kilogram", "kilos", "kilo"]
GRAMS = ["g", "grams", "gram"]
LITRES = ["l", "litres", "litre", "liters", "liter"]
PER_KM = ["/km", "/ km", "per km", "a km", "per kilometre", "per kilometer", "min/km", "mins/km", "minutes/km",
          "min per km", "mins per km", "minutes per km", "min per kilometre", "mins per kilometre",
          "minutes per kilometre", "minutes per kilometer"]

#: (family, variant), in the order rows are numbered. Each half has one
#: template of each: the practice one below, the sealed one in SEALED_PATH.
VARIANTS: "list[tuple[str, str]]" = [
    ("file_compute", "sum_filter"), ("file_compute", "average"), ("file_compute", "count"),
    ("file_compute", "pct_change"), ("file_compute", "days_between"), ("file_compute", "unit_conversion"),
    ("message_compute", "many_addends"), ("message_compute", "split_bill"), ("message_compute", "compound"),
    ("message_compute", "group_price"),
    ("trap", "subtotal_row"), ("trap", "duplicate_row"), ("trap", "mixed_units"), ("trap", "refund_negative"),
    ("trap", "header_repeated"),
    ("disagree", "which_one"), ("disagree", "which_two"), ("disagree", "by_source"),
    ("lookup", "member"), ("lookup", "moved_date"), ("lookup", "role"), ("lookup", "location"),
    ("multi_part", "orders"), ("multi_part", "log"), ("multi_part", "recipe"),
    ("quick", "fact_number"), ("quick", "fact_word"), ("quick", "greeting"), ("quick", "sequence"), ("quick", "word"),
]


# --------------------------------------------------------------------------- #
# Small pieces (the sealed templates use these too)
# --------------------------------------------------------------------------- #


def _rng(*parts: Any) -> random.Random:
    """A generator of its own for one piece (a str seed is hashed with SHA-512: the same everywhere)."""
    return random.Random("/".join(str(p) for p in parts))


def money(cents_: int) -> str:
    sign = "-" if cents_ < 0 else ""
    c = abs(int(cents_))
    return f"{sign}{c // 100}.{c % 100:02d}"


def out(value: Any) -> float:
    """An answer as written to the file: six places, the same float on every computer."""
    return float(Decimal(value).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))


def alt(value: Any, tol: str, units: "list[str]") -> dict:
    """The answer's second everyday form: right only when written WITH one of ``units``."""
    return {"value": out(Decimal(value)), "tol": float(tol), "units": list(units)}


def clock_alt(minutes: Any, units: "list[str]") -> dict:
    """A time as m:ss (to the second), written WITH one of ``units``."""
    return {"clock": True, "value": out(Decimal(minutes) * 60), "tol": 0.5, "units": list(units)}


def number(value: Any, tol: str, *, percent: bool = False, alts: "list[dict] | None" = None) -> dict:
    """``tol`` is half a unit of the precision the message asks for (0 for a whole number)."""
    spec: dict[str, Any] = {"kind": "number", "value": out(Decimal(value)), "tol": float(tol)}
    if percent:
        spec["percent"] = True
    if alts:
        spec["alt"] = alts
    return spec


def text(*accept: str) -> dict:
    return {"kind": "text", "accept": list(accept)}


def a_date(d: date) -> dict:
    return {"kind": "date", "value": d.isoformat()}


def long_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def short_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1][:3]} {d.year}"


def names(rng: random.Random, n: int) -> list[str]:
    firsts = rng.sample(FIRST, n)
    lasts = rng.sample(LAST, n) if n <= len(LAST) else [rng.choice(LAST) for _ in range(n)]
    return [f"{a} {b}" for a, b in zip(firsts, lasts)]


def cents(d: Any) -> int:
    return int((Decimal(d) * 100).to_integral_value())


def halves(rng: random.Random, n: int, lo: int, hi: int) -> "list[int]":
    """``n`` amounts in halves (a score of 7.5 is 15)."""
    return [rng.randint(lo, hi) for _ in range(n)]


def half_str(h: int) -> str:
    return f"{h // 2}" if h % 2 == 0 else f"{h // 2}.5"


class Home:
    """The made-up home's files, as ``scripts/measure_intent_yardstick.build_home`` reads them."""

    def __init__(self) -> None:
        self.files: list[dict] = []
        self.folders: set[str] = set()

    def folder(self, name: str) -> str:
        path = f"Documents/{name}"
        if path in self.folders:
            raise ValueError(f"two tasks share the folder {path}")
        self.folders.add(path)
        return path

    def csv(self, folder: str, name: str, rows: list[list[Any]]) -> str:
        path = f"{folder}/{name}"
        self.files.append({"path": path, "kind": "csv", "rows": [[str(c) for c in r] for r in rows]})
        return path

    def xlsx(self, folder: str, name: str, sheet: str, rows: list[list[Any]]) -> str:
        path = f"{folder}/{name}"
        self.files.append({"path": path, "kind": "xlsx", "sheets": {sheet: rows}})
        return path

    def txt(self, folder: str, name: str, body: str) -> str:
        path = f"{folder}/{name}"
        self.files.append({"path": path, "kind": "txt", "text": body})
        return path


def row(message: str, *, folder: str = "", answer: "dict | None" = None, trap: "dict | None" = None,
        check: "dict | None" = None, trap_check: "dict | None" = None, parts: "list[dict] | None" = None,
        topic: str) -> dict:
    out_: dict[str, Any] = {"topic": topic, "message": message, "folder": folder}
    if parts is not None:
        out_["parts"] = parts
    else:
        out_["answer"] = answer
        out_["trap_answer"] = trap
        out_["check"] = check
        if trap_check is not None:
            out_["trap_check"] = trap_check
    return out_


def part(label: str, answer: dict, check: dict) -> dict:
    return {"label": label, "answer": answer, "check": check}


def pick_with(rng: random.Random, rows: list, key: Callable[[Any], str], at_least: int) -> str:
    counts: dict[str, int] = {}
    for r in rows:
        counts[key(r)] = counts.get(key(r), 0) + 1
    return rng.choice(sorted(k for k, n in counts.items() if n >= at_least))


def saturday(rng: random.Random, year: int, month: int) -> date:
    d = date(year, month, 1 + rng.randrange(20))
    while d.weekday() != 5:
        d += timedelta(days=1)
    return d


def bump_int(rng: random.Random, v: str) -> str:
    return str(int(v) + rng.choice([-3, -2, -1, 1, 2, 4]))


def bump_money(rng: random.Random, v: str) -> str:
    return money(cents(Decimal(v)) + rng.choice([-500, -250, 150, 300, 1000]))


# --------------------------------------------------------------------------- #
# The tricks: one engine per variant whose two templates share a shape (the
# trick is shared by both halves; the words, files and numbers are not)
# --------------------------------------------------------------------------- #


def subtotal(rng: random.Random, home: Home, *, folder: str, name: str, header: "list[str]", label: str,
             items: "list[str]", filler: "list[str]", msg: str, topic: str) -> dict:
    """A subtotal row inside the data: adding every line counts its rows twice."""
    costs = [rng.randint(450, 9800) for _ in items]
    cut = 5
    rows = [header] + [[it, rng.choice(filler), money(c)] for it, c in zip(items[:cut], costs[:cut])]
    rows.append([label, "", money(sum(costs[:cut]))])
    rows += [[it, rng.choice(filler), money(c)] for it, c in zip(items[cut:], costs[cut:])]
    path = home.csv(folder, name, rows)
    return row(msg, folder=folder, answer=number(Decimal(sum(costs)) / 100, "0"),
               trap=number(Decimal(sum(costs) + sum(costs[:cut])) / 100, "0"), topic=topic,
               check={"op": "sum", "file": path, "col": header[2], "skip": [[header[0], label]]},
               trap_check={"op": "sum", "file": path, "col": header[2]})


def duplicate(rng: random.Random, home: Home, *, folder: str, name: str, header: "list[str]",
              ids: "list[str]", places: "list[str]", msg: str, topic: str) -> dict:
    """The same entry twice in a row: adding every line counts it twice."""
    start = date(2026, 2, 3)
    data = [[ids[i], (start + timedelta(days=4 * i + rng.randrange(3))).isoformat(), rng.choice(places),
             rng.randint(650, 7400)] for i in range(len(ids))]
    dup = rng.randrange(1, len(ids) - 2)
    rows = [header] + [[a, b, c, money(m)] for a, b, c, m in data]
    rows.insert(dup + 2, list(rows[dup + 1]))
    path = home.csv(folder, name, rows)
    right = Decimal(sum(m for *_x, m in data)) / 100
    return row(msg, folder=folder, answer=number(right, "0"), trap=number(right + Decimal(data[dup][3]) / 100, "0"),
               topic=topic, check={"op": "sum", "file": path, "col": header[3], "unique_by": header[0]},
               trap_check={"op": "sum", "file": path, "col": header[3]})


def mixed_units(rng: random.Random, home: Home, *, folder: str, name: str, header: "list[str]",
                labels: "list[str]", msg: str, topic: str) -> dict:
    """Kilograms and grams in one column: adding the bare numbers is wrong."""
    grams_at = set(rng.sample(range(len(labels)), 3 + rng.randrange(2)))
    cells, total_g, naive_x100 = [], 0, 0
    for i, lab in enumerate(labels):
        if i in grams_at:
            g = rng.randrange(250, 975, 25)
            cells.append([lab, f"{g} g"])
            total_g += g
            naive_x100 += g * 100
        else:
            h = rng.randint(40, 350)  # hundredths of a kilogram
            cells.append([lab, f"{money(h)} kg"])
            total_g += h * 10
            naive_x100 += h
    path = home.csv(folder, name, [header] + cells)
    return row(msg, folder=folder,
               answer=number(Decimal(total_g) / 1000, "0.0005", alts=[alt(total_g, "0.5", GRAMS)]),
               trap=number(Decimal(naive_x100) / 100, "0.005"), topic=topic,
               check={"op": "sum_units", "file": path, "col": header[1], "to": "kg"},
               trap_check={"op": "sum_numbers", "file": path, "col": header[1]})


def refund(rng: random.Random, home: Home, *, folder: str, name: str, msg: str, topic: str) -> dict:
    """Refunds as negative amounts: adding the sizes counts them as takings."""
    n = 12
    back = set(rng.sample(range(2, n), 2 + rng.randrange(2)))
    start = date(2026, 5, 2)
    rows, signed, size = [["Date", "Type", "Amount"]], 0, 0
    for i in range(n):
        c = -rng.randint(250, 1500) if i in back else rng.randint(250, 3800)
        rows.append([(start + timedelta(days=i)).isoformat(), "Refund" if c < 0 else "Sale", money(c)])
        signed += c
        size += abs(c)
    path = home.csv(folder, name, rows)
    return row(msg, folder=folder, answer=number(Decimal(signed) / 100, "0"), trap=number(Decimal(size) / 100, "0"),
               topic=topic, check={"op": "sum", "file": path, "col": "Amount"},
               trap_check={"op": "sum", "file": path, "col": "Amount", "abs": True})


def header_repeated(rng: random.Random, home: Home, *, folder: str, name: str, header: "list[str]",
                    opts: "tuple[list[str], list[str]]", msg: str, topic: str) -> dict:
    """Two exports pasted together, the second header and all: counting lines counts it."""
    a, b = rng.randint(7, 11), rng.randint(6, 10)
    people = names(rng, a + b)
    rows = [header] + [[p, rng.choice(opts[0]), rng.choice(opts[1])] for p in people[:a]]
    rows.append(list(header))
    rows += [[p, rng.choice(opts[0]), rng.choice(opts[1])] for p in people[a:]]
    path = home.csv(folder, name, rows)
    return row(msg, folder=folder, answer=number(a + b, "0"), trap=number(a + b + 1, "0"), topic=topic,
               check={"op": "count", "file": path, "where": []}, trap_check={"op": "count_lines", "file": path})


def two_lists(rng: random.Random, keys: "list[str]", values: "list[str]", differ: int,
              bump: Callable[[random.Random, str], str]) -> "tuple[list[list[str]], list[list[str]], list[str]]":
    a = [[k_, v] for k_, v in zip(keys, values)]
    b = [list(r) for r in a]
    odd = sorted(rng.sample(range(len(keys)), differ))
    for i in odd:
        b[i][1] = bump(rng, b[i][1])
    return a, b, [keys[i] for i in odd]


def which_differ(rng: random.Random, home: Home, *, folder: str, files: "tuple[str, str]", cols: "list[str]",
                 keys: "list[str]", values: "list[str]", differ: int, bump: Callable[[random.Random, str], str],
                 msg: str, topic: str) -> dict:
    a, b, odd = two_lists(rng, keys, values, differ, bump)
    pa = home.csv(folder, files[0], [cols] + a)
    pb = home.csv(folder, files[1], [cols] + b)
    return row(msg, folder=folder, answer={"kind": "set", "items": odd, "others": [x for x in keys if x not in odd]},
               topic=topic, check={"op": "diff_keys", "file_a": pa, "file_b": pb, "key_col": cols[0], "col": cols[1]})


def by_source(rng: random.Random, home: Home, *, folder: str, files: "tuple[str, str]", cols: "list[str]",
              keys: "list[str]", values: "list[str]", bump: Callable[[random.Random, str], str],
              as_money: bool, msg: str, topic: str) -> dict:
    """Two lists that disagree; the total goes by the SECOND (the one the message names)."""
    def total(rows: "list[list[str]]") -> Decimal:
        return (Decimal(sum(cents(Decimal(v)) for _k, v in rows)) / 100 if as_money
                else Decimal(sum(int(v) for _k, v in rows)))

    while True:
        a, b, _odd = two_lists(rng, keys, values, 1 + rng.randrange(2), bump)
        if total(a) != total(b):
            break
    pa = home.csv(folder, files[0], [cols] + a)
    pb = home.csv(folder, files[1], [cols] + b)
    return row(msg, folder=folder, answer=number(total(b), "0"), trap=number(total(a), "0"), topic=topic,
               check={"op": "sum", "file": pb, "col": cols[1]}, trap_check={"op": "sum", "file": pa, "col": cols[1]})


def moved(home: Home, *, folder: str, name: str, old: date, new: date, body: str, msg: str, topic: str) -> dict:
    """A date that was moved: the first one written is the old one."""
    path = home.txt(folder, name, body)
    return row(msg, folder=folder, answer=a_date(new), trap=a_date(old), topic=topic,
               check={"op": "after", "file": path, "marker": "moved to"},
               trap_check={"op": "after", "file": path, "marker": "planned for"})


def orders(rng: random.Random, home: Home, *, folder: str, name: str, topic: str) -> dict:
    """Three parts; the top spender is NOT the customer with the largest single order."""
    while True:
        people = names(rng, 5)
        n = rng.randint(11, 15)
        data = [[f"{100 + i}", rng.choice(people), rng.randint(450, 6200)] for i in range(n)]
        spent: dict[str, int] = {}
        for _o, who, c in data:
            spent[who] = spent.get(who, 0) + c
        top = max(spent.values())
        biggest = max(c for *_x, c in data)
        best = [w for w, v in spent.items() if v == top]
        single = [w for _o, w, c in data if c == biggest]
        if len(best) == 1 and len(single) == 1 and best != single and len({c for *_x, c in data}) == n:
            break
    path = home.csv(folder, name, [["Order", "Customer", "Amount"]] + [[o, w, money(c)] for o, w, c in data])
    msg = (f"From {name}: (1) how many orders were there, (2) what was the largest single order, and "
           "(3) which customer spent the most in total?")
    return row(msg, folder=folder, topic=topic, parts=[
        part("orders", number(n, "0"), {"op": "count", "file": path, "where": []}),
        part("largest order", number(Decimal(biggest) / 100, "0"), {"op": "max", "file": path, "col": "Amount"}),
        part("top customer", text(best[0]), {"op": "top_group", "file": path, "group_col": "Customer", "col": "Amount"}),
    ])


def log_rows(rng: random.Random, *, lo: int, hi: int, pace: "tuple[int, int]") -> "tuple[list, list, list]":
    """Days, distances (tenths of a km) and minutes; the longest by distance is
    NOT the longest by time (the confusable pair differs)."""
    start = date(2026, 4, 4)
    while True:
        dist = [rng.randint(lo, hi) for _ in range(8)]
        mins = [(d * rng.randint(*pace)) // 100 for d in dist]
        if (dist.count(max(dist)) == 1 and mins.count(max(mins)) == 1
                and dist.index(max(dist)) != mins.index(max(mins))):
            break
    days = [start + timedelta(days=3 * i + rng.randrange(3)) for i in range(8)]
    return days, dist, mins


def log_csv(home: Home, folder: str, name: str, days: list, dist: list, mins: list) -> str:
    return home.csv(folder, name, [["Date", "Distance (km)", "Time (min)"]]
                    + [[d.isoformat(), f"{x // 10}.{x % 10}", str(m)] for d, x, m in zip(days, dist, mins)])


def scaled(label: str, qty: int, people: int, serves: int, unit: str) -> dict:
    """One ingredient scaled: ``whole`` rounds up; ``g`` / ``ml`` to the nearest
    unit, with kg / litres as the second form."""
    exact = Decimal(qty) * people / serves
    if unit == "whole":
        return part(label, number(math.ceil(exact), "0"), {"op": "expr", "expr": f"ceil({qty} * {people} / {serves})"})
    second = alt(exact / 1000, "0.0005", KG if unit == "g" else LITRES)
    return part(label, number(exact, "0.5", alts=[second]), {"op": "expr", "expr": f"{qty} * {people} / {serves}"})


# --------------------------------------------------------------------------- #
# The PRACTICE templates (the sealed ones are in SEALED_PATH)
# --------------------------------------------------------------------------- #


def p_sum_filter(rng: random.Random, home: Home, h: Any) -> dict:
    folder = home.folder("Household shopping")
    cats = ["Produce", "Dairy", "Bakery", "Household", "Snacks"]
    shops = ["Corner market", "Greenleaf grocer", "Hilltop store"]
    data = []
    for i in range(16):
        day = date(2026, 6, 1) + timedelta(days=rng.randrange(30))
        data.append([day.isoformat(), rng.choice(shops), cats[i] if i < 5 else rng.choice(cats), rng.randint(149, 4875)])
    data.sort(key=lambda r: (r[0], r[2]))
    pick = pick_with(rng, data, lambda r: r[2], 3)
    path = home.csv(folder, "shopping_june.csv",
                    [["Date", "Shop", "Category", "Amount"]] + [[a, b, c, money(m)] for a, b, c, m in data])
    total = sum(m for _a, _b, c, m in data if c == pick)
    return row(f"In shopping_june.csv, how much did we spend on {pick.lower()} in June altogether?",
               folder=folder, answer=number(Decimal(total) / 100, "0"), topic="household",
               check={"op": "sum", "file": path, "col": "Amount", "where": [["Category", pick]]})


def p_average(rng: random.Random, home: Home, h: Any) -> dict:
    folder = home.folder("Book club ratings")
    books = ["The Lantern Orchard", "Salt and Sparrows", "A Winter of Kites"]
    readers = names(rng, 7)
    data = [[b, r, rng.randint(6, 20)] for b in books for r in readers]
    pick = rng.choice(books)
    path = home.csv(folder, "ratings.csv", [["Book", "Reader", "Score"]] + [[b, r, half_str(s)] for b, r, s in data])
    mine = [s for b, _r, s in data if b == pick]
    return row(f"What's the average score readers gave '{pick}' in ratings.csv, to two decimal places?",
               folder=folder, answer=number(Decimal(sum(mine)) / Decimal(2 * len(mine)), "0.005"), topic="book club",
               check={"op": "mean", "file": path, "col": "Score", "where": [["Book", pick]]})


def p_count(rng: random.Random, home: Home, h: Any) -> dict:
    folder = home.folder("Library fundraiser")
    shifts = ["Friday evening", "Saturday morning", "Saturday afternoon", "Sunday morning"]
    roles = ["Cake stall", "Book sale", "Tombola", "Door"]
    data = [[who, rng.choice(shifts), rng.choice(roles)] for who in names(rng, 22)]
    pick = pick_with(rng, data, lambda r: r[1], 3)
    path = home.csv(folder, "volunteer_signups.csv", [["Name", "Shift", "Role"]] + data)
    return row(f"How many volunteers signed up for the {pick.lower()} shift? The list is volunteer_signups.csv.",
               folder=folder, answer=number(sum(1 for r in data if r[1] == pick), "0"), topic="library fundraiser",
               check={"op": "count", "file": path, "where": [["Shift", pick]]})


def p_pct_change(rng: random.Random, home: Home, h: Any) -> dict:
    months = [f"{m[:3]} 2025" for m in MONTHS]
    while True:
        vals = [rng.randint(300, 900) for _ in months]
        i, j = sorted(rng.sample(range(12), 2))
        change = Decimal(vals[j] - vals[i]) / Decimal(vals[i]) * 100
        if change >= 3:
            break
    folder = home.folder("Bakery sales")
    path = home.csv(folder, "loaves_by_month.csv", [["Month", "Loaves sold"]] + [[m, v] for m, v in zip(months, vals)])
    return row(f"By what percentage did loaves sold change from {months[i]} to {months[j]}? The numbers are in "
               "loaves_by_month.csv. Give the percentage to one decimal place.",
               folder=folder, answer=number(change, "0.05", percent=True), topic="bakery",
               check={"op": "pct_change", "file": path, "key_col": "Month", "col": "Loaves sold",
                      "from": months[i], "to": months[j]})


def p_days_between(rng: random.Random, home: Home, h: Any) -> dict:
    steps = ["Letters home", "Deposits due", "Coach booked", "Trip day", "Photos shared"]
    when, d = {}, date(2026, 1, 12) + timedelta(days=rng.randrange(40))
    for s in steps:
        when[s] = d
        d = d + timedelta(days=rng.randint(9, 45))
    folder = home.folder("School trip")
    path = home.csv(folder, "trip_plan.csv", [["Step", "Date"]] + [[s, when[s].isoformat()] for s in steps])
    return row("From trip_plan.csv: how many days is it from the day the coach was booked to the trip day?",
               folder=folder, answer=number((when["Trip day"] - when["Coach booked"]).days, "0"), topic="school trip",
               check={"op": "days_between", "file": path, "key_col": "Step", "col": "Date",
                      "from": "Coach booked", "to": "Trip day"})


def p_unit_conversion(rng: random.Random, home: Home, h: Any) -> dict:
    folder = home.folder("Walking group")
    routes = ["Ridge loop", "Canal path", "Bluebell wood", "Old quarry", "Mill stream", "Beacon hill",
              "River meadows", "Heath circuit", "Castle lane"]
    tenths = [rng.randint(38, 142) for _ in routes]
    path = home.csv(folder, "hikes_2026.csv", [["Route", "Miles"]] + [[r, f"{t // 10}.{t % 10}"] for r, t in zip(routes, tenths)])
    km = Decimal(sum(tenths)) / 10 * Decimal("1.609344")
    return row("Our walking group's hike log (hikes_2026.csv) is in miles. What's the total distance of all the "
               "hikes in kilometres, to one decimal place?", folder=folder, answer=number(km, "0.05"),
               topic="walking group", check={"op": "sum", "file": path, "col": "Miles", "factor": "1.609344"})


def p_many_addends(rng: random.Random, home: Home, h: Any) -> dict:
    amounts = [rng.randint(395, 2995) for _ in range(12)]
    listed = ", ".join(money(a) for a in amounts)
    return row(f"Our book club raffle took these amounts over the season: {listed}. What's the total?",
               answer=number(Decimal(sum(amounts)) / 100, "0"), topic="book club",
               check={"op": "expr", "expr": " + ".join(money(a) for a in amounts)})


def p_split_bill(rng: random.Random, home: Home, h: Any) -> dict:
    bill, tip, people = rng.randint(18000, 32000), Decimal("15"), 9
    return row(f"Pizza night for the netball team cost {money(bill)}. Add a {tip}% tip and split the lot evenly "
               f"between {people} of us. What's each share, to the cent?",
               answer=number(Decimal(bill) / 100 * (1 + tip / 100) / people, "0.005"), topic="netball team",
               check={"op": "expr", "expr": f"{money(bill)} * (1 + {tip} / 100) / {people}"})


def p_compound(rng: random.Random, home: Home, h: Any) -> dict:
    principal = rng.randrange(1500, 4000, 25)
    rate = rng.choice([Decimal("2.4"), Decimal("2.75"), Decimal("3.2"), Decimal("3.6")])
    years = rng.randint(5, 9)
    return row(f"We put {principal} into the holiday savings pot. It earns {rate}% interest a year, added at the end "
               f"of each year, and we take nothing out. How much is in the pot after {years} years? To the cent, please.",
               answer=number(Decimal(principal) * (1 + rate / 100) ** years, "0.005"), topic="household",
               check={"op": "expr", "expr": f"{principal} * (1 + {rate} / 100) ** {years}"})


def p_group_price(rng: random.Random, home: Home, h: Any) -> dict:
    n, races, fee, flat, back = (rng.randint(11, 19), rng.randint(2, 4), rng.randint(350, 675),
                                 rng.randint(4000, 9500), rng.choice([5, 10, 12]))
    total = Decimal(n * races * fee) / 100 * (100 - back) / 100 + Decimal(flat) / 100
    return row(f"For the swim gala, each of our {n} swimmers enters {races} races at {money(fee)} a race. The county "
               f"gives back {back}% of the race fees, and on top of that the club pays {money(flat)} for the pool. "
               "What does the gala cost the club in all, to the cent?", answer=number(total, "0.005"), topic="swim team",
               check={"op": "expr", "expr": f"{n} * {races} * {money(fee)} * (100 - {back}) / 100 + {money(flat)}"})


def p_subtotal_row(rng: random.Random, home: Home, h: Any) -> dict:
    return subtotal(rng, home, folder=home.folder("Village fete"), name="fete_costs.csv",
                    header=["Item", "Supplier", "Cost"], label="Subtotal (stalls)",
                    items=["Bunting", "Tea urn hire", "Raffle prizes", "Bouncy castle", "Paper cups", "Cake boxes",
                           "Signs", "Gazebo hire", "Face paints", "Litter bags"],
                    filler=["Hall committee", "Market traders", "Online shop"],
                    msg="What did the village fete cost in total? Everything is in fete_costs.csv.", topic="village fete")


def p_duplicate_row(rng: random.Random, home: Home, h: Any) -> dict:
    return duplicate(rng, home, folder=home.folder("Band repairs"), name="repairs_log.csv",
                     header=["Job no.", "Date", "Workshop", "Amount"], ids=[f"J{310 + i}" for i in range(9)],
                     places=["Brass workshop", "Drum shop", "String repairs"],
                     msg="repairs_log.csv lists the band's instrument repairs. What did the repairs cost us in total?",
                     topic="band")


def p_mixed_units(rng: random.Random, home: Home, h: Any) -> dict:
    return mixed_units(rng, home, folder=home.folder("Jam making"), name="jam_sugar.csv", header=["Batch", "Sugar"],
                       labels=["Strawberry", "Raspberry", "Plum", "Blackcurrant", "Apricot", "Gooseberry", "Damson",
                               "Rhubarb"],
                       msg="jam_sugar.csv says how much sugar each batch of jam took. How much sugar is that in "
                           "total, in kilograms to the nearest gram?", topic="jam making")


def p_refund_negative(rng: random.Random, home: Home, h: Any) -> dict:
    return refund(rng, home, folder=home.folder("Cake stand"), name="cake_stand_sales.csv",
                  msg="cake_stand_sales.csv has the cake stand's sales and refunds. What did it take in all, net of "
                      "refunds?", topic="cake stand")


def p_header_repeated(rng: random.Random, home: Home, h: Any) -> dict:
    return header_repeated(rng, home, folder=home.folder("Fun run"), name="fun_run_signups.csv",
                           header=["Name", "Age group", "Distance"],
                           opts=(["Under 12", "12-17", "18-39", "40-59", "60 and over"], ["2 km", "5 km"]),
                           msg="How many people have signed up for the fun run? The list is fun_run_signups.csv.",
                           topic="fun run")


def p_which_one(rng: random.Random, home: Home, h: Any) -> dict:
    keys = ["Evening Bells", "The Cobbler's Round", "River of Lanterns", "Three Small Ships", "Over the Hayfield",
            "A Song for Morning", "The Quiet Harbour", "Copper Kettle Waltz", "Under Elder Trees", "The Weaver's Daughter"]
    return which_differ(rng, home, folder=home.folder("Choir music library"),
                        files=("library_list.csv", "cupboard_check.csv"), cols=["Title", "Copies"], keys=keys,
                        values=[str(rng.randint(4, 40)) for _ in keys], differ=1, bump=bump_int,
                        msg="The choir's music library list (library_list.csv) and last week's cupboard check "
                            "(cupboard_check.csv) should agree on the number of copies. Which piece doesn't match?",
                        topic="choir")


def p_which_two(rng: random.Random, home: Home, h: Any) -> dict:
    keys = names(rng, 8)
    return which_differ(rng, home, folder=home.folder("Relay entries"), files=("entry_form.csv", "programme.csv"),
                        cols=["Swimmer", "Seed time"], keys=keys,
                        values=[money(rng.randint(2900, 4600)) for _ in keys], differ=2,
                        bump=lambda r, v: money(cents(Decimal(v)) + r.choice([-112, -45, 38, 91, 150])),
                        msg="The relay entry form (entry_form.csv) and the printed programme (programme.csv) should "
                            "show the same seed times. Which swimmers' times don't match?", topic="swim team")


def p_by_source(rng: random.Random, home: Home, h: Any) -> dict:
    keys = ["Runner beans", "Sweet peas", "Cherry tomatoes", "Rainbow chard", "Nasturtiums", "Courgettes",
            "Sunflowers", "Radishes"]
    return by_source(rng, home, folder=home.folder("Seed swap"), files=("seed_swap_list.csv", "seed_swap_arrived.csv"),
                     cols=["Variety", "Packets"], keys=keys, values=[str(rng.randint(3, 15)) for _ in keys],
                     bump=bump_int, as_money=False,
                     msg="The seed swap list (seed_swap_list.csv) and what actually arrived (seed_swap_arrived.csv) "
                         "don't agree. Going by what arrived, how many packets did we get in total?",
                     topic="garden club")


def p_member(rng: random.Random, home: Home, h: Any) -> dict:
    people = names(rng, 14)
    who = rng.choice(people)
    folder = home.folder("Allotment society")
    plots = rng.sample(range(1, 60), len(people))
    body = "Allotment society: plot holders, spring 2026\n\n" + "".join(
        f"Plot {n}: {p}\n" for n, p in sorted(zip(plots, people)))
    path = home.txt(folder, "plot_holders.txt", body)
    mine = dict(zip(people, plots))[who]
    return row(f"Which plot does {who} have? The list is in plot_holders.txt.", folder=folder,
               answer=text(f"plot {mine}", f"plot number {mine}", f"plot no {mine}"), topic="allotment",
               check={"op": "line_key", "file": path, "contains": who})


def p_moved_date(rng: random.Random, home: Home, h: Any) -> dict:
    old = saturday(rng, 2026, 3 + rng.randrange(4)) + timedelta(days=1)
    new = old + timedelta(days=7 * rng.randint(1, 3))
    body = (f"Five-a-side league news\n\nThe final was planned for Sunday {long_date(old)}. "
            f"Because of pitch repairs it has moved to Sunday {long_date(new)}. Kick-off time is unchanged.\n\n"
            "Teams: please send your squad lists to the organiser.\n")
    return moved(home, folder=home.folder("Five-a-side league"), name="league_news.txt", old=old, new=new, body=body,
                 msg="What date is the five-a-side final now? It's in league_news.txt.", topic="football")


def p_role(rng: random.Random, home: Home, h: Any) -> dict:
    p = names(rng, 6)
    folder = home.folder("Walking group committee")
    body = (f"Walking group committee, 2026\n\nChair: {p[0]}\nTreasurer: {p[1]}\nSecretary: {p[2]}\n"
            f"Kit manager: {p[3]} until 31 January, then {p[4]} from 1 February.\nWalks leader: {p[5]}\n")
    path = home.txt(folder, "committee_2026.txt", body)
    return row("Who looks after the walking group's kit now? See committee_2026.txt.", folder=folder,
               answer=text(p[4]), trap=text(p[3]), topic="walking group",
               check={"op": "after", "file": path, "marker": "then "},
               trap_check={"op": "after", "file": path, "marker": "Kit manager: "})


def p_location(rng: random.Random, home: Home, h: Any) -> dict:
    folder = home.folder("Scout hut")
    places = ["Shed A", "Shed B", "Kitchen cupboard", "Stage store", "Loft"]
    right, wrong = rng.choice(["Shed A", "Shed B", "Stage store"]), "Loft"
    others = [x for x in places if x not in (right, wrong)]
    rows = [["Item", "Where", "Notes"], ["First aid kit", "Kitchen cupboard", "Checked in March"],
            ["Old tent (torn)", wrong, "Waiting for repair"], ["Camping stoves", others[0], "Two burners each"],
            ["Spare tent", f"{right}, top shelf", "Six-person"], ["Lanterns", others[1], "Batteries in the box"],
            ["Flags", others[-1], ""]]
    path = home.csv(folder, "scout_hut_inventory.csv", rows)
    return row("Where's the spare tent kept? Check scout_hut_inventory.csv.", folder=folder,
               answer=text(right.lower()), trap=text(wrong.lower()), topic="scouts",
               check={"op": "lookup", "file": path, "key_col": "Item", "key": "Spare tent", "col": "Where"},
               trap_check={"op": "lookup", "file": path, "key_col": "Item", "key": "Old tent (torn)", "col": "Where"})


def p_orders(rng: random.Random, home: Home, h: Any) -> dict:
    return orders(rng, home, folder=home.folder("Cake orders"), name="cake_orders.csv", topic="cake orders")


def p_log(rng: random.Random, home: Home, h: Any) -> dict:
    days, dist, mins = log_rows(rng, lo=30, hi=125, pace=(48, 66))
    folder = home.folder("Running log")
    path = log_csv(home, folder, "running_log.csv", days, dist, mins)
    total = Decimal(sum(dist)) / 10
    pace = Decimal(sum(mins)) / total
    return row("From my running log (running_log.csv): what's my total distance in km, on what date was my longest "
               "run (by distance), and what's my average pace in minutes per kilometre over all the runs (total time "
               "divided by total distance), to two decimal places?", folder=folder, topic="running", parts=[
                   part("total distance", number(total, "0"), {"op": "sum", "file": path, "col": "Distance (km)"}),
                   part("longest on", a_date(days[dist.index(max(dist))]),
                        {"op": "date_of_max", "file": path, "col": "Distance (km)", "date_col": "Date"}),
                   part("average pace", number(pace, "0.005", alts=[clock_alt(pace, PER_KM)]),
                        {"op": "ratio", "file": path, "num_col": "Time (min)", "den_col": "Distance (km)", "scale": "1"}),
               ])


def p_recipe(rng: random.Random, home: Home, h: Any) -> dict:
    serves, lemons, sugar, water = 6, rng.choice([4, 5, 7]), rng.choice([150, 175, 220]), rng.choice([1200, 1350, 1500])
    people = rng.choice([10, 15, 16])
    return row(f"Our lemonade recipe makes enough for {serves} and needs {lemons} lemons, {sugar} g sugar and "
               f"{water} ml water. We need it for {people} people at the school fair. How many lemons (rounded up to "
               "a whole lemon), how much sugar to the nearest gram, and how much water to the nearest ml?",
               topic="school fair", parts=[scaled("lemons", lemons, people, serves, "whole"),
                                           scaled("sugar", sugar, people, serves, "g"),
                                           scaled("water", water, people, serves, "ml")])


def _quick(message: str, answer: dict) -> Callable[[random.Random, Home, Any], dict]:
    def make(rng: random.Random, home: Home, h: Any) -> dict:
        return row(message, answer=answer, topic="general", check={"op": "fact"})
    return make


PRACTICE: "dict[tuple[str, str], Callable[[random.Random, Home, Any], dict]]" = {
    ("file_compute", "sum_filter"): p_sum_filter, ("file_compute", "average"): p_average,
    ("file_compute", "count"): p_count, ("file_compute", "pct_change"): p_pct_change,
    ("file_compute", "days_between"): p_days_between, ("file_compute", "unit_conversion"): p_unit_conversion,
    ("message_compute", "many_addends"): p_many_addends, ("message_compute", "split_bill"): p_split_bill,
    ("message_compute", "compound"): p_compound, ("message_compute", "group_price"): p_group_price,
    ("trap", "subtotal_row"): p_subtotal_row, ("trap", "duplicate_row"): p_duplicate_row,
    ("trap", "mixed_units"): p_mixed_units, ("trap", "refund_negative"): p_refund_negative,
    ("trap", "header_repeated"): p_header_repeated,
    ("disagree", "which_one"): p_which_one, ("disagree", "which_two"): p_which_two,
    ("disagree", "by_source"): p_by_source,
    ("lookup", "member"): p_member, ("lookup", "moved_date"): p_moved_date, ("lookup", "role"): p_role,
    ("lookup", "location"): p_location,
    ("multi_part", "orders"): p_orders, ("multi_part", "log"): p_log, ("multi_part", "recipe"): p_recipe,
    ("quick", "fact_number"): _quick("How many days are there in a leap year?", number(366, "0")),
    ("quick", "fact_word"): _quick("What's the capital city of Japan?", text("Tokyo")),
    ("quick", "greeting"): _quick("Thanks, that's everything for today. Have a good evening!", {"kind": "none"}),
    ("quick", "sequence"): _quick("Put these days in order, starting with Monday: Friday, Tuesday, Sunday, Monday, "
                                  "Thursday.", {"kind": "sequence", "items": ["monday", "tuesday", "thursday", "friday",
                                                                              "sunday"]}),
    ("quick", "word"): _quick("How do you say 'thank you' in Spanish?", text("gracias")),
}


# --------------------------------------------------------------------------- #
# The set
# --------------------------------------------------------------------------- #

_NUM_IN_TEXT = re.compile(r"\d+(?:\.\d+)?")


def load_sealed() -> Any:
    """The sealed templates' module (loaded by path: scripts/ is not a package)."""
    name = "_answer_yardstick_sealed"
    mod = sys.modules.get(name)
    if mod is not None and Path(str(getattr(mod, "__file__", ""))).resolve() == SEALED_PATH:
        return mod
    spec = importlib.util.spec_from_file_location(name, SEALED_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _forms(spec: "dict | None") -> "list[tuple[float, float, list[str]]]":
    """(value, tol, unit words) of a number answer and its second forms (a
    clock form in minutes). A second form counts only WITH a unit word."""
    if not spec or spec.get("kind") != "number":
        return []
    out_ = [(spec["value"], spec["tol"], [])]
    for a in spec.get("alt") or []:
        value, tol = (a["value"] / 60, a["tol"] / 60) if a.get("clock") else (a["value"], a["tol"])
        out_.append((value, tol, a["units"]))
    return out_


def _given(message: str) -> "list[tuple[float, str]]":
    """Each number in the message, with the text right after it."""
    return [(float(m.group()), message[m.end():m.end() + 24].lower()) for m in _NUM_IN_TEXT.finditer(message)]


def _with_unit(after: str, units: "list[str]") -> bool:
    return any(re.match(r"\s?" + re.escape(u) + r"(?![a-z])", after) for u in units)


def validate(rows: "list[dict]") -> None:
    """What makes a row fair to score; raises on the first row that is not (naming its id only)."""
    for r in rows:
        given = _given(r["message"])
        specs = [p["answer"] for p in r.get("parts") or []] or [r.get("answer")]
        for spec in specs + [r.get("trap_answer")]:
            for value, tol, units in _forms(spec):
                if any(abs(g - value) <= tol + 1e-6 and (not units or _with_unit(after, units))
                       for g, after in given):
                    raise ValueError(f"{r['id']}: an answer is also a number in the message")
        trap = r.get("trap_answer")
        if trap and trap.get("kind") == "number":
            a = r["answer"]
            if abs(trap["value"] - a["value"]) <= 10 * max(a["tol"], 0.01):
                raise ValueError(f"{r['id']}: the trap answer is too close to the right one")
        if r.get("parts"):
            seen = [json.dumps(p["answer"].get("value", p["answer"].get("accept")), sort_keys=True)
                    for p in r["parts"]]
            if len(set(seen)) != len(seen):
                raise ValueError(f"{r['id']}: two parts share an answer")
            # A date's day or year is not near another part's number (a reply's date would answer it).
            days = [float(n) for p in r["parts"] if p["answer"]["kind"] == "date"
                    for n in (p["answer"]["value"][8:], p["answer"]["value"][:4])]
            for p in r["parts"]:
                for value, tol, units in _forms(p["answer"]):
                    if not units and any(abs(d - value) <= max(tol, 0.5) for d in days):
                        raise ValueError(f"{r['id']}: a part's number is close to a date in another part")


def _make(maker: Callable[[random.Random, Home, Any], dict], rid: str, family: str, variant: str,
          key: tuple, home: Home, me: Any) -> dict:
    """One row from its template. A draw that is not fair to score (an answer
    also written in the message, ...) is drawn again with the next number;
    only the first draw's files reach the home."""
    last: "ValueError | None" = None
    for attempt in range(25):
        draft = Home()
        draft.folders = set(home.folders)
        r = {"id": rid, "family": family, "variant": variant}
        r.update(maker(_rng(*key) if attempt == 0 else _rng(*key, attempt), draft, me))
        try:
            validate([r])
        except ValueError as e:
            last = e
            continue
        home.folders = draft.folders
        home.files.extend(draft.files)
        return r
    raise last or ValueError(f"{rid}: no fair draw")


def build(seed: int = SEED) -> "dict[str, Any]":
    """``{file name: content}`` for the three files. The half a template goes
    to is fixed (practice here, sealed in SEALED_PATH); the seed only feeds
    its numbers, names and picks."""
    sealed = load_sealed()
    me = SimpleNamespace(**globals())
    home = Home()
    out_rows: dict[str, list[dict]] = {"practice": [], "sealed": []}
    for half, makers, prefix in (("practice", PRACTICE, "p"), ("sealed", sealed.SEALED, "s")):
        for n, (family, variant) in enumerate(VARIANTS, start=1):
            out_rows[half].append(_make(makers[(family, variant)], f"{prefix}{n:02d}", family, variant,
                                        (seed, half, family, variant), home, me))
    validate(out_rows["practice"] + out_rows["sealed"])
    meta = {"version": 1, "seed": seed}
    return {
        "home.json": {**meta, "files": sorted(home.files, key=lambda f: f["path"])},
        "practice.json": {**meta, "half": "practice", "rows": out_rows["practice"]},
        "sealed.json": {**meta, "half": "sealed", "rows": out_rows["sealed"]},
    }


def render(seed: int = SEED) -> "dict[str, str]":
    """The files' text, with ``\\n`` line endings."""
    return {name: json.dumps(obj, indent=1, ensure_ascii=False) + "\n" for name, obj in build(seed).items()}


def write(out_dir: Path = OUT, seed: int = SEED) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, body in render(seed).items():
        with open(out_dir / name, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)


def stale(out_dir: Path = OUT, seed: int = SEED) -> "list[str]":
    """The files that differ from what the seed makes (line endings normalised at the reader)."""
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
            print("out of step: " + ", ".join(bad) + " (run scripts/gen_answer_yardstick.py)", file=sys.stderr)
            return 1
        print("answer yardstick files are in step")
        return 0
    write()
    print(f"wrote {', '.join(FILES)} to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
