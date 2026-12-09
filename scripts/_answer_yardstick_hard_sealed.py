"""THE ANSWER YARDSTICK'S HARDER TIER: ITS SEALED TEMPLATES. DO NOT READ THIS
FILE FOR IDEAS.

Edit it only to ADD rows (a new variant, or new wording with new files),
never to change one because of what a sealed score showed. These are the
words, files and topics of the hard tier's sealed half
(``tests/fixtures/answer_yardstick_hard_v1/sealed.json``); the practice
half's are in ``scripts/gen_answer_yardstick_hard.py``, whose engines (the
families' tricks, shared by both halves) turn these words into rows. A fix
found by reading sealed misses is checked on NEWLY WRITTEN templates, never
on a new seed.

The protection is procedural: this is plain text in the repository.
"""

from __future__ import annotations

SEALED: "dict[tuple[str, str], dict]" = {
    ("scale", "a"): {
        "folder": "Hobby shop sales", "name": "till_log_2026.csv", "kind": "csv", "first": "date",
        "cols": ["Date", "Range", "Till", "Amount"], "topic": "hobby shop",
        "cats": ["Model kits", "Paints", "Brushes", "Board games", "Jigsaws", "Knitting yarn", "Sketchbooks"],
        "places": ["Front till", "Back till", "Pop-up stand", "Phone orders"],
        "msg": "till_log_2026.csv is the hobby shop's sales log for 2026. What did {cat} take through the "
               "{place} in total?"},
    ("scale", "b"): {
        "folder": "League entries", "name": "league_entries.xlsx", "kind": "xlsx", "first": "id",
        "sheet": "Summer", "other_sheets": ["Spring", "Autumn"], "cols": ["Entry", "Division", "Venue", "Fee"],
        "topic": "sports league",
        "cats": ["Under 11s", "Under 13s", "Under 15s", "Seniors", "Veterans"],
        "places": ["Riverside", "Park Lane", "Hill Top", "Town Ground"],
        "msg": "league_entries.xlsx has one sheet per season. On the Summer sheet, what do the {cat} entry fees "
               "for games at {place} add up to?"},
    ("many_files", "a"): {
        "folder": "Festival food stalls", "names": [f"{s}_stall.csv" for s in (
            "pizza", "noodles", "burgers", "tacos", "curry", "crepes", "ice_cream", "coffee", "smoothies", "falafel",
            "waffles", "doughnuts")],
        "items": ["Small", "Regular", "Large", "Meal deal", "Kids portion", "Extra topping", "Drink", "Side",
                  "Dessert", "Sharing box"],
        "cols": ["Ref", "Item", "Qty", "Line total"], "odd_cols": ["Sale", "Product", "Count", "Money in"],
        "odd_order": [1, 3, 0, 2], "ref": "FS-", "measure": "amount", "trick": "duplicate", "topic": "festival",
        "msg": "The festival's food stalls each sent their sales as a file in this folder; every sale line has its "
               "own reference number. How much did the food "
               "stalls take between them over the weekend?"},
    ("many_files", "b"): {
        "folder": "Hobby shop deliveries", "names": [f"delivery_{m}.csv" for m in (
            "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")],
        "items": ["Paint pots", "Brush sets", "Model kits", "Glue", "Canvas", "Yarn", "Needles", "Beads", "Clay",
                  "Stencils"],
        "cols": ["Ref", "Item", "Qty", "Line total"], "odd_cols": ["Delivery ref", "Line", "Units", "Value"],
        "odd_order": [2, 1, 0, 3], "ref": "HD-", "measure": "qty", "trick": "subtotal", "topic": "hobby shop",
        "msg": "There is one delivery file per month in this folder. How many units did the hobby shop receive "
               "over the whole year?"},
    ("mixed_format", "a"): {
        "folder": "Garden shed build", "items": ["Timber frame kit", "Roof felt", "Door", "Window", "Floor panels",
                                                 "Paint tin"],
        "docx": "builder_quote.docx", "xlsx": "materials.xlsx", "pdf": "haulage.pdf", "txt": "paid_so_far.txt",
        "prose": ["Quote for the new garden shed.", "All prices are per piece, labour included."],
        "pdf_text": "Haulage\n\nOne trip with the flatbed.\nHaulage fee: {charge}\n",
        "delivery_label": "Haulage fee:", "deposit_label": "deposit of",
        "note": "We handed over a deposit of {deposit} in cash.\n", "topic": "home renovation",
        "msg": "What do we still owe the builder for the garden shed? The quote, the list of materials, the haulage "
               "sheet and a note of what's been paid are in this folder."},
    ("mixed_format", "b"): {
        "folder": "Choir tour coach", "items": ["Coach day", "Driver overnight", "Ferry crossing", "Toll pass",
                                                "Parking permit", "Luggage trailer"],
        "docx": "coach_quote.docx", "xlsx": "tour_days.xlsx", "pdf": "booking_fee.pdf", "txt": "choir_note.txt",
        "prose": ["Coach quote for the choir tour.", "Prices are per unit as listed."],
        "pdf_text": "Booking confirmation\n\nBooking fee: {charge}\nPayable with the balance.\n",
        "delivery_label": "Booking fee:", "deposit_label": "deposit of",
        "note": "The choir paid a deposit of {deposit} in January.\n", "topic": "travel",
        "msg": "How much is still to pay for the choir tour coach? Everything is in this folder: the coach quote, "
               "the tour days sheet, the booking PDF and the choir's note."},
    ("chain", "a"): {
        "folder": "Festival first aid", "shops": [("MediSupply", "medisupply.csv"), ("Pharma Direct", "pharma_direct.csv"),
                                                  ("Care Kit Co", "care_kit_co.csv")],
        "items": ["Plasters (box)", "Bandages", "Ice packs", "Sun cream", "Wipes", "Foil blankets"],
        "topic": "festival",
        "msg": "The first-aid tent needs {basket}. Take each item from the cheapest of the lists {files}. The "
               "festival pays {off}% of the whole order if the whole order comes to more than {over}, and the "
               "remainder is split equally "
               "between {people} volunteers. What does each volunteer put in, to the cent?"},
    ("chain", "b"): {
        "folder": "Team kit wash", "shops": [("Suds", "suds.csv"), ("Clean Co", "clean_co.csv"),
                                             ("Bright Wash", "bright_wash.csv")],
        "items": ["Detergent", "Stain remover", "Fabric softener", "Laundry bags", "Pegs", "Drying rack"],
        "topic": "sports league",
        "msg": "For the season's kit washing we're buying {basket}, each from whichever of {files} sells it for "
               "less. If the basket comes to more than {over} in total, the league refunds {off}% of the whole "
               "basket, and the rest is split between {people} "
               "parents. How much does each parent pay, to the cent?"},
    ("find_the_rule", "a"): {
        "folder": "Club flight", "kind": "limit", "file": "fares.csv", "rule_file": "airline_rules.txt",
        "rule_intro": "Baggage rules for the group booking",
        "rule": "Each bag may weigh up to {limit} kg; every bag heavier than that costs {fee} extra.",
        "rule_after": "One bag per person.", "topic": "travel",
        "msg": "What will the club's flights cost the group in all? The fares and bag weights are in fares.csv. To "
               "the cent, please."},
    ("find_the_rule", "b"): {
        "folder": "Cycling tour spending", "kind": "rate", "file": "spends.csv", "rule_file": "tour_notes.docx",
        "items": ["Hotel", "Bike hire", "Ferry", "Dinners", "Museum", "Repairs", "Picnics", "Train"],
        "rule_intro": "Tour notes",
        "rule": "When we share costs at home we convert at 1 EUR = {rate} GBP.",
        "rule_after": "Receipts are in the blue folder.", "topic": "cycling club",
        "msg": "How much did the cycling tour cost us in pounds? The spending is in spends.csv. To the cent, "
               "please."},
    ("authority", "a"): {
        "folder": "Craft fair pitches", "items": ["Small pitch", "Large pitch", "Corner pitch", "Table hire",
                                                  "Power point", "Gazebo spot", "Parking pass", "Banner space"],
        "current": "pitch_prices.csv", "stale": "pitch_prices_old.csv", "note_file": "organiser_message.txt",
        "note": "Quick note: pitch_prices_old.csv was last year's. This year we charge what is in pitch_prices.csv.\n",
        "note_names": "pitch_prices.csv", "topic": "craft fair",
        "msg": "Our craft group wants {order} at the craft fair. What will that come to?"},
    ("authority", "b"): {
        "folder": "Holiday cottage extras", "items": ["Late checkout", "Bike hire", "Linen pack", "Firewood",
                                                      "Breakfast hamper", "Dog stay", "Cot", "Parking"],
        "current": "extras_from_owner.csv", "stale": "extras_on_website.csv", "note_file": "owner_message.txt",
        "note": "Hi! The website hasn't been updated (extras_on_website.csv). The real prices are the ones I sent, "
                "extras_from_owner.csv.\n",
        "note_names": "extras_from_owner.csv", "topic": "travel",
        "msg": "For the cottage we'd like {order}. How much are the extras?"},
    ("stated_total", "a"): {
        "folder": "Kitchen refit", "file": "refit_costs.csv", "kind": "csv", "cols": ["Job", "Cost"],
        "items": ["Units", "Worktop", "Sink", "Tiling", "Electrics", "Plumbing", "Flooring", "Painting"],
        "total_label": "Total so far", "topic": "home renovation",
        "msg": "What has the kitchen refit cost us altogether? See refit_costs.csv."},
    ("stated_total", "b"): {
        "folder": "Festival stage costs", "file": "stage_costs.xlsx", "kind": "xlsx", "sheet": "Stage",
        "cols": ["Line", "Amount"],
        "items": ["Stage hire", "Lighting", "Sound", "Crew", "Security", "Generators", "Barriers", "Signs"],
        "total_label": "Grand total", "topic": "festival",
        "msg": "What did the main stage cost in total? The lines are in stage_costs.xlsx."},
    ("absent", "a"): {
        "folder": "Festival takings by day", "file": "takings_by_day.csv", "cols": ["Day", "Takings"],
        "value": "money", "keys": ["Thursday", "Friday", "Saturday", "Monday"], "missing": "Sunday",
        "near": ["Saturday", "Monday"], "topic": "festival",
        "msg": "What did the festival take on {missing}? The figures are in takings_by_day.csv."},
    ("absent", "b"): {
        "folder": "Paint stock", "file": "paint_stock.csv", "cols": ["Colour", "Tubes"], "value": "count",
        "range": [3, 48],
        "keys": ["Cobalt teal", "Ultramarine", "Burnt sienna", "Lemon yellow", "Titanium white", "Sap green",
                 "Cadmium red"],
        "missing": "Cobalt blue", "near": ["Cobalt teal"], "topic": "hobby shop",
        "msg": "How many tubes of {missing} do we have in stock? It's in paint_stock.csv."},
    ("decision", "a"): {
        "folder": "Camp tents", "kind": "enough", "have_file": "tents.csv", "have_cols": ["Store", "Places"],
        "places": ["Scout hut", "Church loft", "Garage", "Leader's shed", "School store"],
        "broken_label": "Torn tents (not usable)", "need_file": "campers.csv", "need_cols": ["Patrol", "Campers"],
        "groups": ["Kestrels", "Owls", "Otters", "Foxes", "Leaders"], "topic": "scout camp",
        "msg": "Have we got enough tent places for everyone going to camp? The tents are in tents.csv and the "
               "campers in campers.csv."},
    ("decision", "b"): {
        "folder": "Season dinner", "kind": "afford", "pot_file": "social_fund.txt",
        "pot_note": "The social fund holds {pot} at the end of the season.\n", "pot_label": "holds",
        "cost_file": "dinner_quote.csv", "each": ["Three courses", "Welcome drink", "Trophy"], "group": ["Room", "DJ"],
        "topic": "sports league",
        "msg": "{people} players are coming to the end-of-season dinner. Is the social fund enough to pay for it? "
               "The quote is dinner_quote.csv; the fund is in social_fund.txt."},
    ("carry", "a"): {
        "folder": "Festival volunteer shifts", "file": "shifts.csv", "cols": ["Date", "Team", "Shifts"],
        "value": "count", "who": ["Gate", "Bar", "Litter", "Info tent", "Car park"], "topic": "festival",
        "messages": ["I'll ask about shifts.csv in a moment. Leave out everything before March: that was the "
                     "planning period.",
                     "Hang on, February was real work too, so count it. Only January stays out.",
                     "How many volunteer shifts were worked, then?"]},
    ("carry", "b"): {
        "folder": "Hobby shop workshops", "file": "workshop_income.csv", "cols": ["Date", "Workshop", "Income"],
        "value": "money", "who": ["Watercolour", "Knitting", "Model making", "Calligraphy"], "topic": "hobby shop",
        "messages": ["Questions coming about workshop_income.csv. The workshops properly began in March, so skip "
                     "anything before that.",
                     "Correction: the February taster sessions count too. Not January.",
                     "What did the workshops bring in?"]},
    ("deliverable", "a"): {
        "folder": "Garden plot harvest", "file": "harvest_log.csv", "cols": ["Plot", "Value"],
        "groups": ["Plot A", "Plot B", "Plot C", "Plot D"], "out": "plot_totals.csv",
        "topic": "community garden",
        "msg": "Make a file plot_totals.csv in this folder with the total value of the harvest per plot: "
               "comma-separated, the first line exactly Plot,Value and then one line per plot with the plot's name "
               "and its total as plain digits with two decimals (no currency sign), and no total line. The log is "
               "harvest_log.csv."},
    ("deliverable", "b"): {
        "folder": "Darts league", "file": "match_points.csv", "cols": ["Pub team", "Points"],
        "groups": ["The Anchors", "Red Lions", "Bell Ringers", "Swan Squad"], "out": "standings.csv",
        "value": "count", "topic": "sports league",
        "msg": "Write the standings to a new file, standings.csv, in this folder: comma-separated, the first line "
               "exactly Team,Points and then one line per team with the team's name and its total points from "
               "match_points.csv as a plain whole number, and no total line."},
}
