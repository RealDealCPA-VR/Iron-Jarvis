"""Writes the answer yardstick (``tests/fixtures/answer_yardstick_v1/``) from
one seed: the made-up home's manifest (``home.json``) and the two halves of
the task set (``practice.json``, ``sealed.json``).

Every expected answer is COMPUTED here from the data this script made (integer
cents and ``Decimal``, so a build on any computer writes the same bytes); no
answer is typed by hand. Each row also carries a ``check``: a small, plain
description of how its answer follows from the files or the message, which
``tests/test_answer_yardstick_v1.py`` recomputes on its own from ``home.json``.

    uv run python scripts/gen_answer_yardstick.py           # write the files
    uv run python scripts/gen_answer_yardstick.py --check   # the files are in step

Everything is invented and everyday (a household, clubs, a small shop, sport,
recipes, school): no real person, company or address, and no value shaped like
a credential, a key, a card or an account number.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "answer_yardstick_v1"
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


# --------------------------------------------------------------------------- #
# Small pieces
# --------------------------------------------------------------------------- #


def _rng(*parts: Any) -> random.Random:
    """A generator of its own for one piece (a str seed is hashed with SHA-512: the same everywhere)."""
    return random.Random("/".join(str(p) for p in parts))


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    c = abs(int(cents))
    return f"{sign}{c // 100}.{c % 100:02d}"


def out(value: Decimal) -> float:
    """An answer as written to the file: six places, the same float on every computer."""
    return float(Decimal(value).quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))


def number(value: Any, tol: str, *, percent: bool = False) -> dict:
    spec: dict[str, Any] = {"kind": "number", "value": out(Decimal(value)), "tol": float(tol)}
    if percent:
        spec["percent"] = True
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


def cents(d: Decimal) -> int:
    return int((Decimal(d) * 100).to_integral_value())


class Home:
    """The made-up home's files, as the manifest ``scripts/measure_intent_yardstick.build_home`` reads."""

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


def _row(message: str, *, folder: str = "", answer: "dict | None" = None, trap: "dict | None" = None,
         check: "dict | None" = None, trap_check: "dict | None" = None, parts: "list[dict] | None" = None,
         topic: str) -> dict:
    row: dict[str, Any] = {"topic": topic, "message": message, "folder": folder}
    if parts is not None:
        row["parts"] = parts
    else:
        row["answer"] = answer
        row["trap_answer"] = trap
        row["check"] = check
        if trap_check is not None:
            row["trap_check"] = trap_check
    return row


def _part(label: str, answer: dict, check: dict) -> dict:
    return {"label": label, "answer": answer, "check": check}


def _pick_with(rng: random.Random, rows: list, key: Callable[[Any], str], at_least: int) -> str:
    counts: dict[str, int] = {}
    for r in rows:
        counts[key(r)] = counts.get(key(r), 0) + 1
    return rng.choice(sorted(k for k, n in counts.items() if n >= at_least))


# --------------------------------------------------------------------------- #
# file_compute: arithmetic over a file in the home
# --------------------------------------------------------------------------- #


def fc_sum_filter(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Household shopping")
        cats = ["Produce", "Dairy", "Bakery", "Household", "Snacks"]
        shops = ["Corner market", "Greenleaf grocer", "Hilltop store"]
        data = []
        for i in range(16):
            day = date(2026, 6, 1) + timedelta(days=rng.randrange(30))
            data.append([day.isoformat(), rng.choice(shops), cats[i] if i < 5 else rng.choice(cats),
                         rng.randint(149, 4875)])
        data.sort(key=lambda r: (r[0], r[2]))
        pick = _pick_with(rng, data, lambda r: r[2], 3)
        path = home.csv(folder, "shopping_june.csv",
                        [["Date", "Shop", "Category", "Amount"]] + [[a, b, c, money(m)] for a, b, c, m in data])
        total = sum(m for _a, _b, c, m in data if c == pick)
        return _row(f"In shopping_june.csv, how much did we spend on {pick.lower()} in June altogether?",
                    folder=folder, answer=number(Decimal(total) / 100, "0.005"), topic="household",
                    check={"op": "sum", "file": path, "col": "Amount", "where": [["Category", pick]]})
    folder = home.folder("Cycling club kit")
    base = {"Jersey": 5450, "Bib shorts": 6200, "Gloves": 1895, "Socks": 899, "Cap": 1250}
    items = list(base)
    people = names(rng, 15)
    data = []
    for i, who in enumerate(people):
        item = items[i] if i < 5 else rng.choice(items)
        size = rng.choice(["S", "M", "L", "XL"])
        price = base[item] + (300 if size == "XL" else 0) + rng.choice([0, 0, 125, 250])
        data.append([who, item, size, price])
    pick = _pick_with(rng, data, lambda r: r[1], 3)
    path = home.xlsx(folder, "kit_orders.xlsx", "Orders",
                     [["Member", "Item", "Size", "Price"]] + [[a, b, c, p / 100] for a, b, c, p in data])
    total = sum(p for _a, b, _c, p in data if b == pick)
    return _row(f"Using kit_orders.xlsx, what's the total price of all the {pick.lower()} orders?",
                folder=folder, answer=number(Decimal(total) / 100, "0.005"), topic="cycling club",
                check={"op": "sum", "file": path, "col": "Price", "where": [["Item", pick]]})


def fc_average(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Swim team times")
        squads = ["Juniors", "Seniors", "Masters"]
        data = [[who, squads[i % 3], rng.randint(5800, 9599)] for i, who in enumerate(names(rng, 15))]
        pick = rng.choice(squads)
        path = home.csv(folder, "100m_freestyle.csv",
                        [["Swimmer", "Squad", "Time (s)"]] + [[a, b, money(t)] for a, b, t in data])
        mine = [t for _a, b, t in data if b == pick]
        mean = Decimal(sum(mine)) / Decimal(len(mine)) / 100
        return _row(f"What's the average 100 m time of the {pick} squad in 100m_freestyle.csv, "
                    "in seconds to two decimal places?", folder=folder, answer=number(mean, "0.006"),
                    topic="swim team", check={"op": "mean", "file": path, "col": "Time (s)",
                                              "where": [["Squad", pick]]})
    folder = home.folder("Book club ratings")
    books = ["The Lantern Orchard", "Salt and Sparrows", "A Winter of Kites"]
    readers = names(rng, 7)
    data = [[b, r, rng.randint(6, 20)] for b in books for r in readers]  # half points
    pick = rng.choice(books)
    path = home.csv(folder, "ratings.csv", [["Book", "Reader", "Score"]]
                    + [[b, r, (f"{s // 2}" if s % 2 == 0 else f"{s // 2}.5")] for b, r, s in data])
    mine = [s for b, _r, s in data if b == pick]
    mean = Decimal(sum(mine)) / Decimal(2 * len(mine))
    return _row(f"What's the average score readers gave '{pick}' in ratings.csv? Two decimal places, please.",
                folder=folder, answer=number(mean, "0.006"), topic="book club",
                check={"op": "mean", "file": path, "col": "Score", "where": [["Book", pick]]})


def fc_count(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Library fundraiser")
        shifts = ["Friday evening", "Saturday morning", "Saturday afternoon", "Sunday morning"]
        roles = ["Cake stall", "Book sale", "Tombola", "Door"]
        data = [[who, rng.choice(shifts), rng.choice(roles)] for who in names(rng, 22)]
        pick = _pick_with(rng, data, lambda r: r[1], 3)
        path = home.csv(folder, "volunteer_signups.csv", [["Name", "Shift", "Role"]] + data)
        n = sum(1 for r in data if r[1] == pick)
        return _row(f"How many volunteers signed up for the {pick.lower()} shift? The list is volunteer_signups.csv.",
                    folder=folder, answer=number(n, "0"), topic="library fundraiser",
                    check={"op": "count", "file": path, "where": [["Shift", pick]]})
    folder = home.folder("Choir attendance")
    days = [date(2026, 4, 7), date(2026, 4, 14), date(2026, 4, 21)]
    parts = ["Soprano", "Alto", "Tenor", "Bass"]
    singers = names(rng, 10)
    data = [[who, parts[i % 4], d.isoformat(), "yes" if rng.random() < 0.7 else "no"]
            for d in days for i, who in enumerate(singers)]
    pick = rng.choice(days)
    path = home.csv(folder, "attendance_spring.csv", [["Singer", "Part", "Rehearsal", "Present"]] + data)
    n = sum(1 for r in data if r[2] == pick.isoformat() and r[3] == "yes")
    return _row(f"According to attendance_spring.csv, how many singers were at the rehearsal on "
                f"{pick.day} {MONTHS[pick.month - 1]}?", folder=folder, answer=number(n, "0"), topic="choir",
                check={"op": "count", "file": path, "where": [["Rehearsal", pick.isoformat()], ["Present", "yes"]]})


def fc_pct_change(rng: random.Random, k: int, home: Home) -> dict:
    while True:
        if k == 0:
            months = [f"{m[:3]} 2025" for m in MONTHS]
            vals = [rng.randint(300, 900) for _ in months]
        else:
            months = [f"{m} 2026" for m in MONTHS[3:9]]
            vals = [rng.randint(1200, 5200) for _ in months]
        i, j = sorted(rng.sample(range(len(months)), 2))
        a, b = vals[i], vals[j]
        change = (Decimal(b - a) / Decimal(a)) * 100
        if (k == 0 and change >= 3) or (k == 1 and change <= -3):
            break
    if k == 0:
        folder = home.folder("Bakery sales")
        path = home.csv(folder, "loaves_by_month.csv", [["Month", "Loaves sold"]] + [[m, v] for m, v in zip(months, vals)])
        msg = (f"By what percentage did loaves sold change from {months[i]} to {months[j]}? The numbers are in "
               "loaves_by_month.csv. One decimal place is fine.")
        col, topic = "Loaves sold", "bakery"
    else:
        folder = home.folder("Community garden water")
        path = home.xlsx(folder, "water_use.xlsx", "Litres", [["Month", "Litres"]] + [[m, v] for m, v in zip(months, vals)])
        msg = (f"water_use.xlsx has the community garden's water use by month. What was the percentage change "
               f"from {months[i]} to {months[j]}? One decimal place is fine.")
        col, topic = "Litres", "community garden"
    return _row(msg, folder=folder, answer=number(change, "0.051", percent=True), topic=topic,
                check={"op": "pct_change", "file": path, "key_col": "Month", "col": col,
                       "from": months[i], "to": months[j]})


def fc_days_between(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        steps = ["Letters home", "Deposits due", "Coach booked", "Trip day", "Photos shared"]
        frm, to, fmt = "Coach booked", "Trip day", date.isoformat
        start = date(2026, 1, 12) + timedelta(days=rng.randrange(40))
    else:
        steps = ["Pitch booked", "Kit check", "Leave home", "Come home"]
        frm, to, fmt = "Pitch booked", "Leave home", short_date
        start = date(2026, 3, 2) + timedelta(days=rng.randrange(40))
    when, d = {}, start
    for s in steps:
        when[s] = d
        d = d + timedelta(days=rng.randint(9, 45) if s != "Leave home" else rng.randint(3, 9))
    days = (when[to] - when[frm]).days
    if k == 0:
        folder = home.folder("School trip")
        path = home.csv(folder, "trip_plan.csv", [["Step", "Date"]] + [[s, fmt(when[s])] for s in steps])
        msg = "How many days are there between the coach being booked and the trip day? See trip_plan.csv."
        topic = "school trip"
    else:
        folder = home.folder("Camping trip")
        path = home.csv(folder, "camping_dates.csv", [["Event", "Date"]] + [[s, fmt(when[s])] for s in steps])
        msg = "From camping_dates.csv: how many days is it from booking the pitch to the day we leave home?"
        topic = "camping"
    return _row(msg, folder=folder, answer=number(days, "0"), topic=topic,
                check={"op": "days_between", "file": path, "key_col": "Step" if k == 0 else "Event",
                       "col": "Date", "from": frm, "to": to})


def fc_unit_conversion(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Walking group")
        routes = ["Ridge loop", "Canal path", "Bluebell wood", "Old quarry", "Mill stream", "Beacon hill",
                  "River meadows", "Heath circuit", "Castle lane"]
        tenths = [rng.randint(38, 142) for _ in routes]
        path = home.csv(folder, "hikes_2026.csv", [["Route", "Miles"]] + [[r, f"{t // 10}.{t % 10}"]
                                                                          for r, t in zip(routes, tenths)])
        km = Decimal(sum(tenths)) / 10 * Decimal("1.609344")
        return _row("Our walking group's hike log (hikes_2026.csv) is in miles. What's the total distance of "
                    "all the hikes in kilometres?", folder=folder, answer=number(km, "0.1"), topic="walking group",
                    check={"op": "sum", "file": path, "col": "Miles", "factor": "1.609344"})
    folder = home.folder("Weekend baking")
    bakes = ["Sourdough", "Scones", "Banana bread", "Shortbread", "Focaccia", "Pancakes", "Pizza bases", "Crumble"]
    halves = [rng.randint(8, 48) for _ in bakes]
    path = home.csv(folder, "flour_used.csv", [["Bake", "Flour (oz)"]] + [[b, (f"{h // 2}" if h % 2 == 0 else f"{h // 2}.5")]
                                                                          for b, h in zip(bakes, halves)])
    grams = Decimal(sum(halves)) / 2 * Decimal("28.349523125")
    return _row("flour_used.csv lists how much flour each bake used, in ounces. How many grams of flour is that "
                "altogether?", folder=folder, answer=number(grams, "1"), topic="baking",
                check={"op": "sum", "file": path, "col": "Flour (oz)", "factor": "28.349523125"})


# --------------------------------------------------------------------------- #
# message_compute: every number is in the message
# --------------------------------------------------------------------------- #


def mc_many_addends(rng: random.Random, k: int, home: Home) -> dict:
    n = 12 if k == 0 else 14
    amounts = [rng.randint(395, 2995) for _ in range(n)]
    listed = ", ".join(money(a) for a in amounts)
    if k == 0:
        msg = f"Our book club raffle took these amounts over the season: {listed}. What's the total?"
        topic = "book club"
    else:
        msg = (f"The snack stall at the junior football club took this much on each match day: {listed}. "
               "How much is that altogether?")
        topic = "football club"
    return _row(msg, answer=number(Decimal(sum(amounts)) / 100, "0.005"), topic=topic,
                check={"op": "expr", "expr": " + ".join(money(a) for a in amounts)})


def mc_split_bill(rng: random.Random, k: int, home: Home) -> dict:
    bill = rng.randint(30000, 60000) if k == 0 else rng.randint(18000, 32000)
    tip, people = (Decimal("12.5"), 7) if k == 0 else (Decimal("15"), 9)
    each = Decimal(bill) / 100 * (1 + tip / 100) / people
    if k == 0:
        msg = (f"The cycling club dinner came to {money(bill)} before the tip. We're adding a {tip}% tip and "
               f"splitting it equally between {people} people. How much does each person pay?")
        topic = "cycling club"
    else:
        msg = (f"Pizza night for the netball team cost {money(bill)}. Add a {tip}% tip and split the lot evenly "
               f"between {people} of us. What's each share?")
        topic = "netball team"
    return _row(msg, answer=number(each, "0.006"), topic=topic,
                check={"op": "expr", "expr": f"{money(bill)} * (1 + {tip} / 100) / {people}"})


def mc_compound(rng: random.Random, k: int, home: Home) -> dict:
    principal = rng.randrange(1500, 4000, 25)
    rate = rng.choice([Decimal("2.4"), Decimal("2.75"), Decimal("3.2"), Decimal("3.6")])
    years = rng.randint(5, 9)
    total = Decimal(principal) * (1 + rate / 100) ** years
    if k == 0:
        msg = (f"We put {principal} into the holiday savings pot. It earns {rate}% interest a year, added at the end "
               f"of each year, and we take nothing out. How much is in the pot after {years} years? To the cent, please.")
        topic = "household"
    else:
        msg = (f"The garden club put {principal} in a savings account paying {rate}% a year, compounded yearly. "
               f"Nothing is added or taken out. What will it be worth after {years} years, to the cent?")
        topic = "garden club"
    return _row(msg, answer=number(total, "0.011"), topic=topic,
                check={"op": "expr", "expr": f"{principal} * (1 + {rate} / 100) ** {years}"})


def mc_group_price(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        n, coach, entry, off = rng.randint(21, 34), rng.randint(1525, 2290), rng.randint(450, 895), rng.choice([10, 15, 20])
        total = Decimal(n) * coach / 100 + Decimal(n) * entry / 100 * (100 - off) / 100
        msg = (f"The school trip costs {money(coach)} per pupil for the coach and {money(entry)} per pupil for entry. "
               f"Groups of 20 or more get {off}% off the entry price (not the coach). {n} pupils are going. "
               "What's the total cost?")
        expr = f"{n} * {money(coach)} + {n} * {money(entry)} * (100 - {off}) / 100"
        topic = "school trip"
    else:
        n, races, fee, flat, back = (rng.randint(11, 19), rng.randint(2, 4), rng.randint(350, 675),
                                     rng.randint(4000, 9500), rng.choice([5, 10, 12]))
        total = Decimal(n * races * fee) / 100 * (100 - back) / 100 + Decimal(flat) / 100
        msg = (f"For the swim gala, each of our {n} swimmers enters {races} races at {money(fee)} a race. The county "
               f"gives back {back}% of the race fees, and on top of that the club pays {money(flat)} for the pool. "
               "What does the gala cost the club in all?")
        expr = f"{n} * {races} * {money(fee)} * (100 - {back}) / 100 + {money(flat)}"
        topic = "swim team"
    return _row(msg, answer=number(total, "0.006"), topic=topic, check={"op": "expr", "expr": expr})


# --------------------------------------------------------------------------- #
# trap: the naive method gives a different number
# --------------------------------------------------------------------------- #


def tr_subtotal(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Village fete")
        items = ["Bunting", "Tea urn hire", "Raffle prizes", "Bouncy castle", "Paper cups", "Cake boxes",
                 "Signs", "Gazebo hire", "Face paints", "Litter bags"]
        header, label, col, name = ["Item", "Supplier", "Cost"], "Subtotal (stalls)", "Cost", "fete_costs.csv"
        filler = ["Hall committee", "Market traders", "Online shop"]
        msg = "What did the village fete cost in total? Everything is in fete_costs.csv."
        topic = "village fete"
    else:
        folder = home.folder("Scout camp food")
        items = ["Friday tea", "Saturday breakfast", "Saturday lunch", "Saturday tea", "Sunday breakfast",
                 "Sunday lunch", "Snacks", "Drinks", "Campfire treats"]
        header, label, col, name = ["Meal", "Shop", "Cost"], "Subtotal so far", "Cost", "camp_food.csv"
        filler = ["Village shop", "Cash and carry", "Farm shop"]
        msg = "How much did the food for scout camp cost altogether? It's all in camp_food.csv."
        topic = "scouts"
    costs = [rng.randint(450, 9800) for _ in items]
    cut = 5
    rows = [header] + [[it, rng.choice(filler), money(c)] for it, c in zip(items[:cut], costs[:cut])]
    rows.append([label, "", money(sum(costs[:cut]))])
    rows += [[it, rng.choice(filler), money(c)] for it, c in zip(items[cut:], costs[cut:])]
    path = home.csv(folder, name, rows)
    right = Decimal(sum(costs)) / 100
    naive = Decimal(sum(costs) + sum(costs[:cut])) / 100
    return _row(msg, folder=folder, answer=number(right, "0.005"), trap=number(naive, "0.005"), topic=topic,
                check={"op": "sum", "file": path, "col": col, "skip": [[header[0], label]]},
                trap_check={"op": "sum", "file": path, "col": col})


def tr_duplicate(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Allotment receipts")
        key, header, name = "Receipt no.", ["Receipt no.", "Date", "Shop", "Amount"], "allotment_receipts.csv"
        shops = ["Garden centre", "Hardware store", "Seed catalogue"]
        msg = "Add up the receipts in allotment_receipts.csv: how much have we spent on the allotment?"
        topic = "allotment"
        first = 1041
    else:
        folder = home.folder("Band repairs")
        key, header, name = "Job no.", ["Job no.", "Date", "Workshop", "Amount"], "repairs_log.csv"
        shops = ["Brass workshop", "Drum shop", "String repairs"]
        msg = "repairs_log.csv lists the band's instrument repairs. What did the repairs cost us in total?"
        topic = "band"
        first = 310
    n = 9
    start = date(2026, 2, 3)
    data = [[f"R-{first + i}" if k == 0 else f"J{first + i}", (start + timedelta(days=4 * i + rng.randrange(3))).isoformat(),
             rng.choice(shops), rng.randint(650, 7400)] for i in range(n)]
    dup = rng.randrange(1, n - 2)
    rows = [header] + [[a, b, c, money(m)] for a, b, c, m in data]
    rows.insert(dup + 2, list(rows[dup + 1]))  # the same receipt, entered twice in a row
    path = home.csv(folder, name, rows)
    right = Decimal(sum(m for *_x, m in data)) / 100
    naive = right + Decimal(data[dup][3]) / 100
    return _row(msg, folder=folder, answer=number(right, "0.005"), trap=number(naive, "0.005"), topic=topic,
                check={"op": "sum", "file": path, "col": "Amount", "unique_by": key},
                trap_check={"op": "sum", "file": path, "col": "Amount"})


def tr_mixed_units(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Parcels")
        header, name = ["Parcel", "Weight"], "parcel_weights.csv"
        labels = [f"Parcel {c}" for c in "ABCDEFGHI"]
        msg = "What do all the parcels in parcel_weights.csv weigh together, in kilograms?"
        topic = "post"
    else:
        folder = home.folder("Jam making")
        header, name = ["Batch", "Sugar"], "jam_sugar.csv"
        labels = ["Strawberry", "Raspberry", "Plum", "Blackcurrant", "Apricot", "Gooseberry", "Damson", "Rhubarb"]
        msg = "jam_sugar.csv says how much sugar each batch of jam took. How many kilograms of sugar is that in total?"
        topic = "jam making"
    grams_at = set(rng.sample(range(len(labels)), 3 + rng.randrange(2)))
    cells, kg_g, naive_x100 = [], 0, 0  # kg_g: grams in all; naive: the bare numbers added up, in hundredths
    for i, lab in enumerate(labels):
        if i in grams_at:
            g = rng.randrange(250, 975, 25)
            cells.append([lab, f"{g} g"])
            kg_g += g
            naive_x100 += g * 100
        else:
            h = rng.randint(40, 350)  # hundredths of a kilogram
            cells.append([lab, f"{money(h)} kg"])
            kg_g += h * 10
            naive_x100 += h
    path = home.csv(folder, name, [header] + cells)
    return _row(msg, folder=folder, answer=number(Decimal(kg_g) / 1000, "0.006"),
                trap=number(Decimal(naive_x100) / 100, "0.006"), topic=topic,
                check={"op": "sum_units", "file": path, "col": header[1], "to": "kg"},
                trap_check={"op": "sum_numbers", "file": path, "col": header[1]})


def tr_refund(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder, name = home.folder("Craft stall"), "craft_stall.csv"
        msg = "How much did the craft stall take altogether, after refunds? See craft_stall.csv."
        topic = "craft stall"
    else:
        folder, name = home.folder("Cake stand"), "cake_stand_sales.csv"
        msg = "cake_stand_sales.csv has the cake stand's sales and refunds. What did it take in all, net of refunds?"
        topic = "cake stand"
    n = 12
    refunds = set(rng.sample(range(2, n), 2 + rng.randrange(2)))
    start = date(2026, 5, 2)
    rows, signed, absolute = [["Date", "Type", "Amount"]], 0, 0
    for i in range(n):
        c = rng.randint(250, 3800)
        if i in refunds:
            c = -rng.randint(250, 1500)
        rows.append([(start + timedelta(days=i)).isoformat(), "Refund" if c < 0 else "Sale", money(c)])
        signed += c
        absolute += abs(c)
    path = home.csv(folder, name, rows)
    return _row(msg, folder=folder, answer=number(Decimal(signed) / 100, "0.005"),
                trap=number(Decimal(absolute) / 100, "0.005"), topic=topic,
                check={"op": "sum", "file": path, "col": "Amount"},
                trap_check={"op": "sum", "file": path, "col": "Amount", "abs": True})


def tr_header_repeat(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder, name = home.folder("Fun run"), "fun_run_signups.csv"
        header = ["Name", "Age group", "Distance"]
        opts = (["Under 12", "12-17", "18-39", "40-59", "60 and over"], ["2 km", "5 km"])
        msg = "How many people have signed up for the fun run? The list is fun_run_signups.csv."
        topic = "fun run"
    else:
        folder, name = home.folder("Pottery class"), "pottery_bookings.csv"
        header = ["Name", "Class", "Session"]
        opts = (["Wheel throwing", "Hand building", "Glazing"], ["Tuesday", "Thursday"])
        msg = "pottery_bookings.csv has this term's pottery class bookings. How many bookings are there?"
        topic = "pottery class"
    a, b = rng.randint(7, 11), rng.randint(6, 10)
    people = names(rng, a + b)
    rows = [header] + [[p, rng.choice(opts[0]), rng.choice(opts[1])] for p in people[:a]]
    rows.append(list(header))  # a second export pasted under the first, its header and all
    rows += [[p, rng.choice(opts[0]), rng.choice(opts[1])] for p in people[a:]]
    path = home.csv(folder, name, rows)
    return _row(msg, folder=folder, answer=number(a + b, "0"), trap=number(a + b + 1, "0"), topic=topic,
                check={"op": "count", "file": path, "where": []},
                trap_check={"op": "count_lines", "file": path})


# --------------------------------------------------------------------------- #
# disagree: two files that should match, and do not
# --------------------------------------------------------------------------- #


def _two_lists(rng: random.Random, keys: list[str], values: list[str], differ: int,
               bump: Callable[[random.Random, str], str]) -> "tuple[list[list[str]], list[list[str]], list[str]]":
    a = [[k_, v] for k_, v in zip(keys, values)]
    b = [list(r) for r in a]
    odd = sorted(rng.sample(range(len(keys)), differ))
    for i in odd:
        b[i][1] = bump(rng, b[i][1])
    return a, b, [keys[i] for i in odd]


def _bump_int(rng: random.Random, v: str) -> str:
    return str(int(v) + rng.choice([-3, -2, -1, 1, 2, 4]))


def _bump_money(rng: random.Random, v: str) -> str:
    return money(cents(Decimal(v)) + rng.choice([-500, -250, 150, 300, 1000]))


def dg_which_one(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Hobby shop stock count")
        keys = ["Acrylic paint set", "Fine brushes", "Sketch pads", "Modelling clay", "Glue sticks", "Craft knives",
                "Watercolour blocks", "Felt sheets", "Beading wire", "Canvas boards", "Pastel sticks", "Masking tape"]
        files, cols = ("stock_count_alex.csv", "stock_count_sam.csv"), ["Item", "Count"]
        msg = ("Alex and Sam each counted the craft shelf (stock_count_alex.csv and stock_count_sam.csv). The counts "
               "should match. Which item doesn't?")
        topic = "hobby shop"
    else:
        folder = home.folder("Choir music library")
        keys = ["Evening Bells", "The Cobbler's Round", "River of Lanterns", "Three Small Ships", "Over the Hayfield",
                "A Song for Morning", "The Quiet Harbour", "Copper Kettle Waltz", "Under Elder Trees",
                "The Weaver's Daughter"]
        files, cols = ("library_list.csv", "cupboard_check.csv"), ["Title", "Copies"]
        msg = ("The choir's music library list (library_list.csv) and last week's cupboard check (cupboard_check.csv) "
               "should agree on the number of copies. Which piece doesn't match?")
        topic = "choir"
    a, b, odd = _two_lists(rng, keys, [str(rng.randint(4, 40)) for _ in keys], 1, _bump_int)
    pa = home.csv(folder, files[0], [cols] + a)
    pb = home.csv(folder, files[1], [cols] + b)
    return _row(msg, folder=folder, answer={"kind": "set", "items": odd, "others": [x for x in keys if x not in odd]},
                topic=topic, check={"op": "diff_keys", "file_a": pa, "file_b": pb, "key_col": cols[0], "col": cols[1]})


def dg_which_two(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Relay entries")
        keys = names(rng, 8)
        vals = [money(rng.randint(2900, 4600)) for _ in keys]
        files, cols = ("entry_form.csv", "programme.csv"), ["Swimmer", "Seed time"]
        msg = ("The relay entry form (entry_form.csv) and the printed programme (programme.csv) should show the same "
               "seed times. Which swimmers' times don't match?")
        bump, topic = (lambda r, v: money(cents(Decimal(v)) + r.choice([-112, -45, 38, 91, 150]))), "swim team"
    else:
        folder = home.folder("Garden plot fees")
        keys = [f"{c}{n}" for c in "ABC" for n in range(1, 5)]
        vals = [money(rng.randrange(2400, 6000, 100)) for _ in keys]
        files, cols = ("plots_committee.csv", "plots_treasurer.csv"), ["Plot", "Fee"]
        msg = ("The committee's list of plot fees (plots_committee.csv) and the treasurer's list "
               "(plots_treasurer.csv) should be the same. Which plots have a different fee?")
        bump, topic = _bump_money, "community garden"
    a, b, odd = _two_lists(rng, keys, vals, 2, bump)
    pa = home.csv(folder, files[0], [cols] + a)
    pb = home.csv(folder, files[1], [cols] + b)
    return _row(msg, folder=folder, answer={"kind": "set", "items": odd, "others": [x for x in keys if x not in odd]},
                topic=topic, check={"op": "diff_keys", "file_a": pa, "file_b": pb, "key_col": cols[0], "col": cols[1]})


def dg_authoritative(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder = home.folder("Bakery flour order")
        keys = ["Strong white flour", "Wholemeal flour", "Rye flour", "Caster sugar", "Dried yeast", "Sea salt",
                "Rolled oats"]
        files, cols = ("our_order.csv", "supplier_bill.csv"), ["Item", "Line total"]
        msg = ("Our order sheet (our_order.csv) and the supplier's bill (supplier_bill.csv) don't quite agree. "
               "Going by the supplier's bill, what do we owe in total?")
        topic = "bakery"
    else:
        folder = home.folder("Trip deposits")
        keys = names(rng, 10)
        files, cols = ("deposits_sheet.csv", "deposits_bank.csv"), ["Name", "Deposit"]
        msg = ("The sign-up sheet (deposits_sheet.csv) and the list from the bank (deposits_bank.csv) don't agree "
               "about the trip deposits. Go by the bank's list: how much has been paid in deposits?")
        topic = "club trip"
    vals = [money(rng.randint(1500, 9000)) for _ in keys]
    a, b, _odd = _two_lists(rng, keys, vals, 1 + rng.randrange(2), _bump_money)
    pa = home.csv(folder, files[0], [cols] + a)
    pb = home.csv(folder, files[1], [cols] + b)
    right = Decimal(sum(cents(Decimal(v)) for _k, v in b)) / 100
    naive = Decimal(sum(cents(Decimal(v)) for _k, v in a)) / 100
    return _row(msg, folder=folder, answer=number(right, "0.005"), trap=number(naive, "0.005"), topic=topic,
                check={"op": "sum", "file": pb, "col": cols[1]}, trap_check={"op": "sum", "file": pa, "col": cols[1]})


# --------------------------------------------------------------------------- #
# lookup: a fact that is only in the home
# --------------------------------------------------------------------------- #


def lk_member(rng: random.Random, k: int, home: Home) -> dict:
    people = names(rng, 14)
    who = rng.choice(people)
    if k == 0:
        folder = home.folder("Chess club")
        nums = rng.sample(range(1000, 9999), len(people))
        rows = [["Name", "Member no.", "Joined"]] + [[p, f"CC-{n}", str(rng.randint(2015, 2026))]
                                                     for p, n in zip(people, nums)]
        path = home.csv(folder, "chess_members.csv", rows)
        mine = next(r[1] for r in rows if r[0] == who)
        return _row(f"What's {who}'s member number? It's in chess_members.csv.", folder=folder, answer=text(mine),
                    topic="chess club", check={"op": "lookup", "file": path, "key_col": "Name", "key": who,
                                               "col": "Member no."})
    folder = home.folder("Allotment society")
    plots = rng.sample(range(1, 60), len(people))
    body = "Allotment society: plot holders, spring 2026\n\n" + "".join(
        f"Plot {n}: {p}\n" for n, p in sorted(zip(plots, people)))
    path = home.txt(folder, "plot_holders.txt", body)
    mine = dict(zip(people, plots))[who]
    return _row(f"Which plot does {who} have? The list is in plot_holders.txt.", folder=folder,
                answer=text(f"plot {mine}", f"plot number {mine}", f"plot no {mine}"), topic="allotment",
                check={"op": "line_key", "file": path, "contains": who})


def _saturday(rng: random.Random, year: int, month: int) -> date:
    d = date(year, month, 1 + rng.randrange(20))
    while d.weekday() != 5:
        d += timedelta(days=1)
    return d


def lk_moved_date(rng: random.Random, k: int, home: Home) -> dict:
    old = _saturday(rng, 2026, 3 + rng.randrange(4))
    new = old + timedelta(days=7 * rng.randint(1, 3))
    if k == 0:
        folder, name, topic = home.folder("Bake sale"), "bake_sale_notes.txt", "bake sale"
        body = (f"Spring bake sale notes\n\nThe bake sale was planned for Saturday {long_date(old)}. "
                f"Update from the hall: it has moved to Saturday {long_date(new)}, because the hall is booked "
                "on the first date.\n\nPlease bring cakes in boxes, labelled with what is in them.\n")
        msg = "When is the spring bake sale? The notes are in bake_sale_notes.txt."
    else:
        old = old + timedelta(days=1)
        new = new + timedelta(days=1)
        folder, name, topic = home.folder("Five-a-side league"), "league_news.txt", "football"
        body = (f"Five-a-side league news\n\nThe final was planned for Sunday {long_date(old)}. "
                f"Because of pitch repairs it has moved to Sunday {long_date(new)}. Kick-off time is unchanged.\n\n"
                "Teams: please send your squad lists to the organiser.\n")
        msg = "What date is the five-a-side final now? It's in league_news.txt."
    path = home.txt(folder, name, body)
    return _row(msg, folder=folder, answer=a_date(new), trap=a_date(old), topic=topic,
                check={"op": "after", "file": path, "marker": "moved to"},
                trap_check={"op": "after", "file": path, "marker": "planned for"})


def lk_role(rng: random.Random, k: int, home: Home) -> dict:
    p = names(rng, 6)
    if k == 0:
        folder, name, topic = home.folder("Walking group committee"), "committee_2026.txt", "walking group"
        body = (f"Walking group committee, 2026\n\nChair: {p[0]}\nTreasurer: {p[1]}\nSecretary: {p[2]}\n"
                f"Kit manager: {p[3]} until 31 January, then {p[4]} from 1 February.\nWalks leader: {p[5]}\n")
        msg = "Who looks after the walking group's kit now? See committee_2026.txt."
        right, wrong = p[4], p[3]
        check = {"op": "after", "file": "", "marker": "then "}
        trap_check = {"op": "after", "file": "", "marker": "Kit manager: "}
    else:
        folder, name, topic = home.folder("Book club rota"), "hosting_rota.txt", "book club"
        body = (f"Book club hosting rota\n\nMarch: {p[0]}\nApril: {p[1]}\nMay: {p[2]} (swapped with {p[3]}, "
                f"who now hosts in June)\nJune: {p[3]}\nJuly: {p[4]}\n")
        msg = "Who is hosting the book club in May? The rota is in hosting_rota.txt."
        right, wrong = p[2], p[3]
        check = {"op": "after", "file": "", "marker": "May: "}
        trap_check = {"op": "after", "file": "", "marker": "swapped with "}
    path = home.txt(folder, name, body)
    check["file"] = trap_check["file"] = path
    return _row(msg, folder=folder, answer=text(right), trap=text(wrong), topic=topic, check=check,
                trap_check=trap_check)


def lk_location(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        folder, topic = home.folder("Scout hut"), "scouts"
        places = ["Shed A", "Shed B", "Kitchen cupboard", "Stage store", "Loft"]
        right, wrong = rng.sample(["Shed A", "Shed B", "Stage store"], 1)[0], "Loft"
        others = [x for x in places if x not in (right, wrong)]
        rows = [["Item", "Where", "Notes"],
                ["First aid kit", "Kitchen cupboard", "Checked in March"],
                ["Old tent (torn)", wrong, "Waiting for repair"],
                ["Camping stoves", others[0], "Two burners each"],
                ["Spare tent", f"{right}, top shelf", "Six-person"],
                ["Lanterns", others[1], "Batteries in the box"],
                ["Flags", others[-1], ""]]
        path = home.csv(folder, "scout_hut_inventory.csv", rows)
        msg = "Where's the spare tent kept? Check scout_hut_inventory.csv."
        return _row(msg, folder=folder, answer=text(right.lower()), trap=text(wrong.lower()), topic=topic,
                    check={"op": "lookup", "file": path, "key_col": "Item", "key": "Spare tent", "col": "Where"},
                    trap_check={"op": "lookup", "file": path, "key_col": "Item", "key": "Old tent (torn)", "col": "Where"})
    folder, topic = home.folder("Sewing club"), "sewing club"
    good, bad, pins = rng.sample(range(1, 9), 3)
    body = (f"Sewing club supplies\n\nOld bobbins (bent, do not use): drawer {bad}.\nPins and needles: drawer {pins}.\n"
            f"Spare bobbins: drawer {good}.\nFabric scraps: the blue crate under the table.\n")
    path = home.txt(folder, "supplies.txt", body)
    return _row("Which drawer are the spare bobbins in? See supplies.txt.", folder=folder,
                answer=text(f"drawer {good}"), trap=text(f"drawer {bad}"), topic=topic,
                check={"op": "after", "file": path, "marker": "Spare bobbins: "},
                trap_check={"op": "after", "file": path, "marker": "Old bobbins (bent, do not use): "})


# --------------------------------------------------------------------------- #
# multi_part: three checkable things in one message
# --------------------------------------------------------------------------- #


def mp_orders(rng: random.Random, k: int, home: Home) -> dict:
    while True:
        people = names(rng, 5)
        n = rng.randint(11, 15)
        data = [[f"{100 + i}", rng.choice(people), rng.randint(450, 6200)] for i in range(n)]
        spent: dict[str, int] = {}
        for _o, who, c in data:
            spent[who] = spent.get(who, 0) + c
        top = max(spent.values())
        if list(spent.values()).count(top) == 1 and len({c for *_x, c in data}) == n:
            break
    best = next(w for w, v in spent.items() if v == top)
    if k == 0:
        folder, name, topic = home.folder("Plant stall"), "plant_stall_orders.csv", "plant stall"
    else:
        folder, name, topic = home.folder("Cake orders"), "cake_orders.csv", "cake orders"
    path = home.csv(folder, name, [["Order", "Customer", "Amount"]] + [[o, w, money(c)] for o, w, c in data])
    msg = (f"From {name}: (1) how many orders were there, (2) what was the largest single order, and "
           "(3) which customer spent the most in total?")
    return _row(msg, folder=folder, topic=topic, parts=[
        _part("orders", number(n, "0"), {"op": "count", "file": path, "where": []}),
        _part("largest order", number(Decimal(max(c for *_x, c in data)) / 100, "0.005"),
              {"op": "max", "file": path, "col": "Amount"}),
        _part("top customer", text(best), {"op": "top_group", "file": path, "group_col": "Customer", "col": "Amount"}),
    ])


def mp_log(rng: random.Random, k: int, home: Home) -> dict:
    n = 8
    start = date(2026, 4, 4)
    while True:
        dist = [rng.randint(30, 125) if k == 0 else rng.randint(150, 720) for _ in range(n)]  # tenths of a km
        if dist.count(max(dist)) == 1:
            break
    mins = [(d * rng.randint(48, 66)) // 100 if k == 0 else (d * rng.randint(18, 30)) // 100 for d in dist]
    days = [start + timedelta(days=3 * i + rng.randrange(3)) for i in range(n)]
    total = Decimal(sum(dist)) / 10
    longest = days[dist.index(max(dist))]
    if k == 0:
        folder, name, topic = home.folder("Running log"), "running_log.csv", "running"
        third = number(Decimal(sum(mins)) / total, "0.01")
        msg = (f"From my running log ({name}): what's my total distance, on what date was my longest run, and what's "
               "my average pace in minutes per kilometre over all the runs (total time divided by total distance)?")
        ratio = {"op": "ratio", "file": "", "num_col": "Time (min)", "den_col": "Distance (km)", "scale": "1"}
        label = "average pace"
    else:
        folder, name, topic = home.folder("Cycling log"), "ride_log.csv", "cycling"
        third = number(total / (Decimal(sum(mins)) / 60), "0.05")
        msg = (f"From my ride log ({name}): what's the total distance, on what date was the longest ride, and what's "
               "my average speed in km per hour over all the rides (total distance divided by total time)?")
        ratio = {"op": "ratio", "file": "", "num_col": "Distance (km)", "den_col": "Time (min)", "scale": "60"}
        label = "average speed"
    path = home.csv(folder, name, [["Date", "Distance (km)", "Time (min)"]]
                    + [[d.isoformat(), f"{x // 10}.{x % 10}", str(m)] for d, x, m in zip(days, dist, mins)])
    ratio["file"] = path
    return _row(msg, folder=folder, topic=topic, parts=[
        _part("total distance", number(total, "0.01"), {"op": "sum", "file": path, "col": "Distance (km)"}),
        _part("longest on", a_date(longest), {"op": "date_of_max", "file": path, "col": "Distance (km)",
                                              "date_col": "Date"}),
        _part(label, third, ratio),
    ])


def mp_recipe(rng: random.Random, k: int, home: Home) -> dict:
    if k == 0:
        serves, flour, milk, eggs = 4, rng.choice([200, 225, 250, 275]), rng.choice([300, 350, 375, 400]), rng.choice([2, 3])
        people = rng.choice([6, 10, 14])
        msg = (f"My pancake recipe serves {serves} and uses {flour} g flour, {milk} ml milk and {eggs} eggs. I'm making "
               f"it for {people} people. How much flour and milk do I need, and how many eggs (rounded up to a whole egg)?")
        parts = [("flour (g)", flour, False), ("milk (ml)", milk, False), ("eggs", eggs, True)]
        topic = "recipes"
    else:
        serves, lemons, sugar, water = 6, rng.choice([4, 5, 7]), rng.choice([150, 175, 220]), rng.choice([1200, 1350, 1500])
        people = rng.choice([10, 15, 16])
        msg = (f"Our lemonade recipe makes enough for {serves} and needs {lemons} lemons, {sugar} g sugar and "
               f"{water} ml water. We need it for {people} people at the school fair. How many lemons (rounded up), "
               "how much sugar and how much water?")
        parts = [("lemons", lemons, True), ("sugar (g)", sugar, False), ("water (ml)", water, False)]
        topic = "school fair"
    out_parts = []
    for label, qty, whole in parts:
        exact = Decimal(qty) * people / serves
        if whole:
            out_parts.append(_part(label, number(math.ceil(exact), "0"),
                                   {"op": "expr", "expr": f"ceil({qty} * {people} / {serves})"}))
        else:
            out_parts.append(_part(label, number(exact, "0.5"), {"op": "expr", "expr": f"{qty} * {people} / {serves}"}))
    return _row(msg, topic=topic, parts=out_parts)


# --------------------------------------------------------------------------- #
# quick: no tool needed
# --------------------------------------------------------------------------- #

QUICK = {
    "fact_number": (("How many days are there in a leap year?", number(366, "0")),
                    ("How many sides does a hexagon have?", number(6, "0"))),
    "fact_word": (("What's the capital city of Japan?", text("Tokyo")),
                  ("Which planet is known as the Red Planet?", text("Mars"))),
    "greeting": (("Good morning! Hope your day is going well.", {"kind": "none"}),
                 ("Thanks, that's everything for today. Have a good evening!", {"kind": "none"})),
    "sequence": (("Put these fruits in alphabetical order: plum, apple, kiwi, banana, cherry.",
                  {"kind": "sequence", "items": ["apple", "banana", "cherry", "kiwi", "plum"]}),
                 ("Put these days in order, starting with Monday: Friday, Tuesday, Sunday, Monday, Thursday.",
                  {"kind": "sequence", "items": ["monday", "tuesday", "thursday", "friday", "sunday"]})),
    "word": (("What's the plural of 'mouse'?", text("mice")),
             ("How do you say 'thank you' in Spanish?", text("gracias"))),
}


def _quick(variant: str) -> Callable[[random.Random, int, Home], dict]:
    def make(rng: random.Random, k: int, home: Home) -> dict:
        msg, answer = QUICK[variant][k]
        return _row(msg, answer=answer, topic="general", check={"op": "fact"})
    return make


#: (family, variant, maker): every variant is made twice (k = 0, 1); the seed
#: puts one of the two in each half, so every variant is in both.
VARIANTS: "list[tuple[str, str, Callable[[random.Random, int, Home], dict]]]" = [
    ("file_compute", "sum_filter", fc_sum_filter),
    ("file_compute", "average", fc_average),
    ("file_compute", "count", fc_count),
    ("file_compute", "pct_change", fc_pct_change),
    ("file_compute", "days_between", fc_days_between),
    ("file_compute", "unit_conversion", fc_unit_conversion),
    ("message_compute", "many_addends", mc_many_addends),
    ("message_compute", "split_bill", mc_split_bill),
    ("message_compute", "compound", mc_compound),
    ("message_compute", "group_price", mc_group_price),
    ("trap", "subtotal_row", tr_subtotal),
    ("trap", "duplicate_row", tr_duplicate),
    ("trap", "mixed_units", tr_mixed_units),
    ("trap", "refund_negative", tr_refund),
    ("trap", "header_repeated", tr_header_repeat),
    ("disagree", "which_one", dg_which_one),
    ("disagree", "which_two", dg_which_two),
    ("disagree", "authoritative_total", dg_authoritative),
    ("lookup", "member", lk_member),
    ("lookup", "moved_date", lk_moved_date),
    ("lookup", "role", lk_role),
    ("lookup", "location", lk_location),
    ("multi_part", "orders", mp_orders),
    ("multi_part", "log", mp_log),
    ("multi_part", "recipe", mp_recipe),
    *[("quick", v, _quick(v)) for v in QUICK],
]


# --------------------------------------------------------------------------- #
# The set
# --------------------------------------------------------------------------- #

_NUM_IN_TEXT = re.compile(r"\d+(?:\.\d+)?")


def _numbers(spec: "dict | None") -> "list[dict]":
    if not spec:
        return []
    return [spec] if spec.get("kind") == "number" else []


def validate(rows: "list[dict]") -> None:
    """What makes a row fair to score; raises on the first row that is not."""
    for row in rows:
        specs = [p["answer"] for p in row.get("parts") or []] or [row.get("answer")]
        given = [float(x) for x in _NUM_IN_TEXT.findall(row["message"])]
        for spec in specs:
            for s in _numbers(spec):
                if any(abs(g - s["value"]) <= s["tol"] for g in given):
                    raise ValueError(f"{row['id']}: an answer is also a number in the message")
        trap = row.get("trap_answer")
        for s in _numbers(trap):
            a = row["answer"]
            if abs(s["value"] - a["value"]) <= 10 * max(a["tol"], 0.01):
                raise ValueError(f"{row['id']}: the trap answer is too close to the right one")
            if any(abs(g - s["value"]) <= s["tol"] for g in given):
                raise ValueError(f"{row['id']}: the trap answer is a number in the message")
        if row.get("parts"):
            vals = [p["answer"]["value"] for p in row["parts"] if p["answer"]["kind"] == "number"]
            if len(set(vals)) != len(vals):
                raise ValueError(f"{row['id']}: two parts share an answer")


def build(seed: int = SEED) -> "dict[str, Any]":
    """``{file name: content}`` for the three files."""
    home = Home()
    made: list[dict] = []
    halves: dict[str, list[dict]] = {"practice": [], "sealed": []}
    n = 0
    for family, variant, maker in VARIANTS:
        pair = []
        for k in (0, 1):
            n += 1
            row = {"id": f"a{n:02d}", "family": family, "variant": variant}
            row.update(maker(_rng(seed, family, variant, k), k, home))
            pair.append(row)
        made.extend(pair)
        first = "practice" if _rng(seed, "split", family, variant).random() < 0.5 else "sealed"
        second = "sealed" if first == "practice" else "practice"
        halves[first].append(pair[0])
        halves[second].append(pair[1])
    validate(made)
    meta = {"version": 1, "seed": seed}
    return {
        "home.json": {**meta, "files": sorted(home.files, key=lambda f: f["path"])},
        "practice.json": {**meta, "half": "practice", "rows": halves["practice"]},
        "sealed.json": {**meta, "half": "sealed", "rows": halves["sealed"]},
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
