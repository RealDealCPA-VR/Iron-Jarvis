"""THE ANSWER YARDSTICK'S SEALED TEMPLATES. DO NOT READ THIS FILE FOR IDEAS.

Edit it only to ADD rows (a new variant, or new wording with new files), never
to change one because of what a sealed score showed. These are the words,
files and topics of the sealed half (``tests/fixtures/answer_yardstick_v1/
sealed.json``); the practice half's are in ``scripts/gen_answer_yardstick.py``,
which builds both. A fix found by reading sealed misses is checked on NEWLY
WRITTEN templates, never on a new seed (a seed only changes the numbers,
names and picks inside these same templates).

The protection is procedural: this is plain text in the repository. Building
against the practice half keeps a change from fitting these words, files and
numbers; it does not keep it from fitting each variant's trick (a subtotal
row, a moved date, ...), which both halves share by design.

Each template is ``(rng, home, h)``: ``h`` is the generator module (its
helpers and the shared trick engines).
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable


def s_sum_filter(rng: random.Random, home: Any, h: Any) -> dict:
    folder = home.folder("Cycling club kit")
    base = {"Jersey": 5450, "Bib shorts": 6200, "Gloves": 1895, "Socks": 899, "Cap": 1250}
    items = list(base)
    data = []
    for i, who in enumerate(h.names(rng, 15)):
        item = items[i] if i < 5 else rng.choice(items)
        size = rng.choice(["S", "M", "L", "XL"])
        data.append([who, item, size, base[item] + (300 if size == "XL" else 0) + rng.choice([0, 0, 125, 250])])
    pick = h.pick_with(rng, data, lambda r: r[1], 3)
    path = home.xlsx(folder, "kit_orders.xlsx", "Orders",
                     [["Member", "Item", "Size", "Price"]] + [[a, b, c, p / 100] for a, b, c, p in data])
    total = sum(p for _a, b, _c, p in data if b == pick)
    return h.row(f"Using kit_orders.xlsx, what's the total price of all the {pick.lower()} orders?",
                 folder=folder, answer=h.number(Decimal(total) / 100, "0"), topic="cycling club",
                 check={"op": "sum", "file": path, "col": "Price", "where": [["Item", pick]]})


def s_average(rng: random.Random, home: Any, h: Any) -> dict:
    folder = home.folder("Swim team times")
    squads = ["Juniors", "Seniors", "Masters"]
    data = [[who, squads[i % 3], rng.randint(5800, 9599)] for i, who in enumerate(h.names(rng, 15))]
    pick = rng.choice(squads)
    path = home.csv(folder, "100m_freestyle.csv",
                    [["Swimmer", "Squad", "Time (s)"]] + [[a, b, h.money(t)] for a, b, t in data])
    mine = [t for _a, b, t in data if b == pick]
    return h.row(f"What's the average 100 m time of the {pick} squad in 100m_freestyle.csv, in seconds to two "
                 "decimal places?", folder=folder,
                 answer=h.number(Decimal(sum(mine)) / Decimal(len(mine)) / 100, "0.005"), topic="swim team",
                 check={"op": "mean", "file": path, "col": "Time (s)", "where": [["Squad", pick]]})


def s_count(rng: random.Random, home: Any, h: Any) -> dict:
    folder = home.folder("Choir attendance")
    days = [date(2026, 4, 7), date(2026, 4, 14), date(2026, 4, 21)]
    voices = ["Soprano", "Alto", "Tenor", "Bass"]
    singers = h.names(rng, 10)
    data = [[who, voices[i % 4], d.isoformat(), "yes" if rng.random() < 0.7 else "no"]
            for d in days for i, who in enumerate(singers)]
    pick = rng.choice(days)
    path = home.csv(folder, "attendance_spring.csv", [["Singer", "Part", "Rehearsal", "Present"]] + data)
    n = sum(1 for r in data if r[2] == pick.isoformat() and r[3] == "yes")
    return h.row(f"According to attendance_spring.csv, how many singers were at the rehearsal on "
                 f"{pick.day} {h.MONTHS[pick.month - 1]}?", folder=folder, answer=h.number(n, "0"), topic="choir",
                 check={"op": "count", "file": path, "where": [["Rehearsal", pick.isoformat()], ["Present", "yes"]]})


def s_pct_change(rng: random.Random, home: Any, h: Any) -> dict:
    months = [f"{m} 2026" for m in h.MONTHS[3:9]]
    while True:
        vals = [rng.randint(1200, 5200) for _ in months]
        i, j = sorted(rng.sample(range(len(months)), 2))
        change = Decimal(vals[j] - vals[i]) / Decimal(vals[i]) * 100
        if change <= -3:
            break
    folder = home.folder("Community garden water")
    path = home.xlsx(folder, "water_use.xlsx", "Litres", [["Month", "Litres"]] + [[m, v] for m, v in zip(months, vals)])
    return h.row(f"water_use.xlsx has the community garden's water use by month. What was the percentage change "
                 f"from {months[i]} to {months[j]}? Give the percentage to one decimal place.", folder=folder,
                 answer=h.number(change, "0.05", percent=True), topic="community garden",
                 check={"op": "pct_change", "file": path, "key_col": "Month", "col": "Litres",
                        "from": months[i], "to": months[j]})


def s_days_between(rng: random.Random, home: Any, h: Any) -> dict:
    steps = ["Pitch booked", "Kit check", "Leave home", "Come home"]
    when, d = {}, date(2026, 3, 2) + timedelta(days=rng.randrange(40))
    for s in steps:
        when[s] = d
        d = d + timedelta(days=rng.randint(9, 45) if s != "Leave home" else rng.randint(3, 9))
    folder = home.folder("Camping trip")
    path = home.csv(folder, "camping_dates.csv", [["Event", "Date"]] + [[s, h.short_date(when[s])] for s in steps])
    return h.row("From camping_dates.csv: how many days is it from booking the pitch to the day we leave home?",
                 folder=folder, answer=h.number((when["Leave home"] - when["Pitch booked"]).days, "0"),
                 topic="camping", check={"op": "days_between", "file": path, "key_col": "Event", "col": "Date",
                                         "from": "Pitch booked", "to": "Leave home"})


def s_unit_conversion(rng: random.Random, home: Any, h: Any) -> dict:
    folder = home.folder("Weekend baking")
    bakes = ["Sourdough", "Scones", "Banana bread", "Shortbread", "Focaccia", "Pancakes", "Pizza bases", "Crumble"]
    halves = h.halves(rng, len(bakes), 8, 48)
    path = home.csv(folder, "flour_used.csv", [["Bake", "Flour (oz)"]] + [[b, h.half_str(x)] for b, x in zip(bakes, halves)])
    grams = Decimal(sum(halves)) / 2 * Decimal("28.349523125")
    return h.row("flour_used.csv lists how much flour each bake used, in ounces. How many grams of flour is that "
                 "altogether, to the nearest gram?", folder=folder,
                 answer=h.number(grams, "0.5", alts=[h.alt(grams / 1000, "0.0005", h.KG)]), topic="baking",
                 check={"op": "sum", "file": path, "col": "Flour (oz)", "factor": "28.349523125"})


def s_many_addends(rng: random.Random, home: Any, h: Any) -> dict:
    amounts = [rng.randint(395, 2995) for _ in range(14)]
    listed = ", ".join(h.money(a) for a in amounts)
    return h.row(f"The snack stall at the junior football club took this much on each match day: {listed}. "
                 "How much is that altogether?", answer=h.number(Decimal(sum(amounts)) / 100, "0"),
                 topic="football club", check={"op": "expr", "expr": " + ".join(h.money(a) for a in amounts)})


def s_split_bill(rng: random.Random, home: Any, h: Any) -> dict:
    bill, tip, people = rng.randint(30000, 60000), Decimal("12.5"), 7
    return h.row(f"The cycling club dinner came to {h.money(bill)} before the tip. We're adding a {tip}% tip and "
                 f"splitting it equally between {people} people. How much does each person pay, to the cent?",
                 answer=h.number(Decimal(bill) / 100 * (1 + tip / 100) / people, "0.005"), topic="cycling club",
                 check={"op": "expr", "expr": f"{h.money(bill)} * (1 + {tip} / 100) / {people}"})


def s_compound(rng: random.Random, home: Any, h: Any) -> dict:
    principal = rng.randrange(1500, 4000, 25)
    rate = rng.choice([Decimal("2.4"), Decimal("2.75"), Decimal("3.2"), Decimal("3.6")])
    years = rng.randint(5, 9)
    return h.row(f"The garden club's savings pot holds {principal} and grows by {rate}% a year, added at the end of "
                 f"each year. Nothing is put in or taken out. What will it hold after {years} years, to the cent?",
                 answer=h.number(Decimal(principal) * (1 + rate / 100) ** years, "0.005"), topic="garden club",
                 check={"op": "expr", "expr": f"{principal} * (1 + {rate} / 100) ** {years}"})


def s_group_price(rng: random.Random, home: Any, h: Any) -> dict:
    n, coach, entry, off = rng.randint(21, 34), rng.randint(1525, 2290), rng.randint(450, 895), rng.choice([10, 15, 20])
    total = Decimal(n) * coach / 100 + Decimal(n) * entry / 100 * (100 - off) / 100
    return h.row(f"The school trip costs {h.money(coach)} per pupil for the coach and {h.money(entry)} per pupil for "
                 f"entry. Groups of 20 or more get {off}% off the entry price (not the coach). {n} pupils are going. "
                 "What's the total cost, to the cent?", answer=h.number(total, "0.005"), topic="school trip",
                 check={"op": "expr", "expr": f"{n} * {h.money(coach)} + {n} * {h.money(entry)} * (100 - {off}) / 100"})


def s_subtotal_row(rng: random.Random, home: Any, h: Any) -> dict:
    return h.subtotal(rng, home, folder=home.folder("Scout camp food"), name="camp_food.csv",
                      header=["Meal", "Shop", "Cost"], label="Subtotal so far",
                      items=["Friday tea", "Saturday breakfast", "Saturday lunch", "Saturday tea", "Sunday breakfast",
                             "Sunday lunch", "Snacks", "Drinks", "Campfire treats"],
                      filler=["Village shop", "Cash and carry", "Farm shop"],
                      msg="How much did the food for scout camp cost altogether? It's all in camp_food.csv.",
                      topic="scouts")


def s_duplicate_row(rng: random.Random, home: Any, h: Any) -> dict:
    return h.duplicate(rng, home, folder=home.folder("Allotment receipts"), name="allotment_receipts.csv",
                       header=["Receipt no.", "Date", "Shop", "Amount"], ids=[f"R-{1041 + i}" for i in range(9)],
                       places=["Garden centre", "Hardware store", "Seed catalogue"],
                       msg="Add up the receipts in allotment_receipts.csv: how much have we spent on the allotment?",
                       topic="allotment")


def s_mixed_units(rng: random.Random, home: Any, h: Any) -> dict:
    return h.mixed_units(rng, home, folder=home.folder("Parcels"), name="parcel_weights.csv", header=["Parcel", "Weight"],
                         labels=[f"Parcel {c}" for c in "ABCDEFGHI"],
                         msg="What do all the parcels in parcel_weights.csv weigh together, in kilograms to the "
                             "nearest gram?", topic="post")


def s_refund_negative(rng: random.Random, home: Any, h: Any) -> dict:
    return h.refund(rng, home, folder=home.folder("Craft stall"), name="craft_stall.csv",
                    msg="How much did the craft stall take altogether, after refunds? See craft_stall.csv.",
                    topic="craft stall")


def s_header_repeated(rng: random.Random, home: Any, h: Any) -> dict:
    return h.header_repeated(rng, home, folder=home.folder("Pottery class"), name="pottery_bookings.csv",
                             header=["Name", "Class", "Session"],
                             opts=(["Wheel throwing", "Hand building", "Glazing"], ["Tuesday", "Thursday"]),
                             msg="pottery_bookings.csv has this term's pottery class bookings. How many bookings are "
                                 "there?", topic="pottery class")


def s_which_one(rng: random.Random, home: Any, h: Any) -> dict:
    keys = ["Acrylic paint set", "Fine brushes", "Sketch pads", "Modelling clay", "Glue sticks", "Craft knives",
            "Watercolour blocks", "Felt sheets", "Beading wire", "Canvas boards", "Pastel sticks", "Masking tape"]
    return h.which_differ(rng, home, folder=home.folder("Hobby shop stock count"),
                          files=("stock_count_alex.csv", "stock_count_sam.csv"), cols=["Item", "Count"], keys=keys,
                          values=[str(rng.randint(4, 40)) for _ in keys], differ=1, bump=h.bump_int,
                          msg="Alex and Sam each counted the craft shelf (stock_count_alex.csv and "
                              "stock_count_sam.csv). The counts should match. Which item doesn't?", topic="hobby shop")


def s_which_two(rng: random.Random, home: Any, h: Any) -> dict:
    keys = [f"{c}{n}" for c in "ABC" for n in range(1, 5)]
    return h.which_differ(rng, home, folder=home.folder("Garden plot fees"),
                          files=("plots_committee.csv", "plots_treasurer.csv"), cols=["Plot", "Fee"], keys=keys,
                          values=[h.money(rng.randrange(2400, 6000, 100)) for _ in keys], differ=2, bump=h.bump_money,
                          msg="The committee's list of plot fees (plots_committee.csv) and the treasurer's list "
                              "(plots_treasurer.csv) should be the same. Which plots have a different fee?",
                          topic="community garden")


def s_by_source(rng: random.Random, home: Any, h: Any) -> dict:
    keys = h.names(rng, 10)
    return h.by_source(rng, home, folder=home.folder("Trip deposits"), files=("deposits_sheet.csv", "deposits_bank.csv"),
                       cols=["Name", "Deposit"], keys=keys, values=[h.money(rng.randint(1500, 9000)) for _ in keys],
                       bump=h.bump_money, as_money=True,
                       msg="The sign-up sheet (deposits_sheet.csv) and the list from the bank (deposits_bank.csv) "
                           "don't agree about the trip deposits. Go by the bank's list: how much has been paid in "
                           "deposits?", topic="club trip")


def s_member(rng: random.Random, home: Any, h: Any) -> dict:
    people = h.names(rng, 14)
    who = rng.choice(people)
    folder = home.folder("Chess club")
    nums = rng.sample(range(1000, 9999), len(people))
    rows = [["Name", "Member no.", "Joined"]] + [[p, f"CC-{n}", str(rng.randint(2015, 2026))] for p, n in zip(people, nums)]
    path = home.csv(folder, "chess_members.csv", rows)
    mine = next(r[1] for r in rows if r[0] == who)
    return h.row(f"What's {who}'s member number? It's in chess_members.csv.", folder=folder, answer=h.text(mine),
                 topic="chess club",
                 check={"op": "lookup", "file": path, "key_col": "Name", "key": who, "col": "Member no."})


def s_moved_date(rng: random.Random, home: Any, h: Any) -> dict:
    old = h.saturday(rng, 2026, 3 + rng.randrange(4))
    new = old + timedelta(days=7 * rng.randint(1, 3))
    body = (f"Spring bake sale notes\n\nThe bake sale was planned for Saturday {h.long_date(old)}. "
            f"Update from the hall: it has moved to Saturday {h.long_date(new)}, because the hall is booked "
            "on the first date.\n\nPlease bring cakes in boxes, labelled with what is in them.\n")
    return h.moved(home, folder=home.folder("Bake sale"), name="bake_sale_notes.txt", old=old, new=new, body=body,
                   msg="When is the spring bake sale? The notes are in bake_sale_notes.txt.", topic="bake sale")


def s_role(rng: random.Random, home: Any, h: Any) -> dict:
    p = h.names(rng, 6)
    folder = home.folder("Book club rota")
    body = (f"Book club hosting rota\n\nMarch: {p[0]}\nApril: {p[1]}\nMay: {p[2]} (swapped with {p[3]}, "
            f"who now hosts in June)\nJune: {p[3]}\nJuly: {p[4]}\n")
    path = home.txt(folder, "hosting_rota.txt", body)
    return h.row("Who is hosting the book club in May? The rota is in hosting_rota.txt.", folder=folder,
                 answer=h.text(p[2]), trap=h.text(p[3]), topic="book club",
                 check={"op": "after", "file": path, "marker": "May: "},
                 trap_check={"op": "after", "file": path, "marker": "swapped with "})


def s_location(rng: random.Random, home: Any, h: Any) -> dict:
    folder = home.folder("Sewing club")
    good, bad, pins = rng.sample(range(1, 9), 3)
    body = (f"Sewing club supplies\n\nOld bobbins (bent, do not use): drawer {bad}.\nPins and needles: drawer {pins}.\n"
            f"Spare bobbins: drawer {good}.\nFabric scraps: the blue crate under the table.\n")
    path = home.txt(folder, "supplies.txt", body)
    return h.row("Which drawer are the spare bobbins in? See supplies.txt.", folder=folder,
                 answer=h.text(f"drawer {good}"), trap=h.text(f"drawer {bad}"), topic="sewing club",
                 check={"op": "after", "file": path, "marker": "Spare bobbins: "},
                 trap_check={"op": "after", "file": path, "marker": "Old bobbins (bent, do not use): "})


def s_orders(rng: random.Random, home: Any, h: Any) -> dict:
    return h.orders(rng, home, folder=home.folder("Plant stall"), name="plant_stall_orders.csv", topic="plant stall")


def s_log(rng: random.Random, home: Any, h: Any) -> dict:
    days, dist, mins = h.log_rows(rng, lo=150, hi=720, pace=(18, 30))
    folder = home.folder("Cycling log")
    path = h.log_csv(home, folder, "ride_log.csv", days, dist, mins)
    total = Decimal(sum(dist)) / 10
    return h.row("From my ride log (ride_log.csv): what's the total distance in km, on what date was the longest ride "
                 "(by distance), and what's my average speed in km per hour over all the rides (total distance divided "
                 "by total time), to one decimal place?", folder=folder, topic="cycling", parts=[
                     h.part("total distance", h.number(total, "0"), {"op": "sum", "file": path, "col": "Distance (km)"}),
                     h.part("longest on", h.a_date(days[dist.index(max(dist))]),
                            {"op": "date_of_max", "file": path, "col": "Distance (km)", "date_col": "Date"}),
                     h.part("average speed", h.number(total / (Decimal(sum(mins)) / 60), "0.05"),
                            {"op": "ratio", "file": path, "num_col": "Distance (km)", "den_col": "Time (min)",
                             "scale": "60"}),
                 ])


def s_recipe(rng: random.Random, home: Any, h: Any) -> dict:
    serves, flour, milk, eggs = 4, rng.choice([200, 225, 250, 275]), rng.choice([300, 350, 375, 400]), rng.choice([2, 3])
    people = rng.choice([6, 10, 14])
    return h.row(f"My pancake recipe serves {serves} and uses {flour} g flour, {milk} ml milk and {eggs} eggs. I'm "
                 f"making it for {people} people. How much flour (to the nearest gram) and milk (to the nearest ml) "
                 "do I need, and how many eggs (rounded up to a whole egg)?", topic="recipes",
                 parts=[h.scaled("flour", flour, people, serves, "g"), h.scaled("milk", milk, people, serves, "ml"),
                        h.scaled("eggs", eggs, people, serves, "whole")])


def _quick(message: str, answer: "Callable[[Any], dict]") -> Callable[[random.Random, Any, Any], dict]:
    def make(rng: random.Random, home: Any, h: Any) -> dict:
        return h.row(message, answer=answer(h), topic="general", check={"op": "fact"})
    return make


SEALED: "dict[tuple[str, str], Callable[[random.Random, Any, Any], dict]]" = {
    ("file_compute", "sum_filter"): s_sum_filter, ("file_compute", "average"): s_average,
    ("file_compute", "count"): s_count, ("file_compute", "pct_change"): s_pct_change,
    ("file_compute", "days_between"): s_days_between, ("file_compute", "unit_conversion"): s_unit_conversion,
    ("message_compute", "many_addends"): s_many_addends, ("message_compute", "split_bill"): s_split_bill,
    ("message_compute", "compound"): s_compound, ("message_compute", "group_price"): s_group_price,
    ("trap", "subtotal_row"): s_subtotal_row, ("trap", "duplicate_row"): s_duplicate_row,
    ("trap", "mixed_units"): s_mixed_units, ("trap", "refund_negative"): s_refund_negative,
    ("trap", "header_repeated"): s_header_repeated,
    ("disagree", "which_one"): s_which_one, ("disagree", "which_two"): s_which_two,
    ("disagree", "by_source"): s_by_source,
    ("lookup", "member"): s_member, ("lookup", "moved_date"): s_moved_date, ("lookup", "role"): s_role,
    ("lookup", "location"): s_location,
    ("multi_part", "orders"): s_orders, ("multi_part", "log"): s_log, ("multi_part", "recipe"): s_recipe,
    ("quick", "fact_number"): _quick("How many sides does a hexagon have?", lambda h: h.number(6, "0")),
    ("quick", "fact_word"): _quick("Which planet is known as the Red Planet?", lambda h: h.text("Mars")),
    ("quick", "greeting"): _quick("Good morning! Hope your day is going well.", lambda h: {"kind": "none"}),
    ("quick", "sequence"): _quick("Put these fruits in alphabetical order: plum, apple, kiwi, banana, cherry.",
                                  lambda h: {"kind": "sequence", "items": ["apple", "banana", "cherry", "kiwi", "plum"]}),
    ("quick", "word"): _quick("What's the plural of 'mouse'?", lambda h: h.text("mice")),
}
