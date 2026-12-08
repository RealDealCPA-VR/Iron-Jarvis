# The answer yardstick, v1

A fixed set of made-up everyday tasks with known right answers, for telling
whether a change made the app's ANSWERS more often right, or only looked
better. The intent yardstick (`../intent_yardstick_v1/`) measures which tools
a reply was given and ran; this one measures whether what the reply says is
right.

## What is here

- `home.json`, `practice.json`, `sealed.json` are WRITTEN by
  `scripts/gen_answer_yardstick.py` from seed 20261208. Never edit them by
  hand: change the script and run it (`--check` says whether they are in
  step; `tests/test_answer_yardstick_v1.py` fails when they are not).
  Every expected answer is computed by that script from the data it made;
  none is typed by hand.
- `home.json`: the made-up home the runner builds on disk (the intent
  yardstick's builder): `csv` (`rows`), `xlsx` (`sheets`) and `txt` (`text`)
  files under `Documents/<one folder per task>`.
- `practice.json` and `sealed.json`: `{"version", "seed", "half", "rows"}`,
  30 rows each. Every variant of every family is made twice; the seed puts
  one of the two in each half, so each half has every variant.

| family | per half | what it asks |
|---|---|---|
| `file_compute` | 6 | arithmetic over a file: a sum with a filter, an average, a count, a percent change, days between two dates, a unit conversion |
| `message_compute` | 4 | every number is in the message: many addends, a split bill with a tip, compound interest, a group price with a discount |
| `trap` | 5 | the naive method is wrong: a subtotal row in the data, a row entered twice, mixed units in one column, refunds as negatives, a header repeated mid-file |
| `disagree` | 3 | two files that should match and do not: which entry differs, which two differ, the total by the source the message names |
| `lookup` | 4 | a fact only the home holds: a member number or plot, a date that was moved, who holds a role now, where a thing is kept |
| `multi_part` | 3 | three checkable things in one message (orders, a running or ride log, a recipe scaled) |
| `quick` | 5 | needs no tool: a stable fact (a number, a word), a greeting, putting words in order, a plural or a translation |

Everything is invented and general (a household, clubs, a small shop, sport,
recipes, school): no real person, company or address, nothing about tax or
accounts work, and no value shaped like a credential, key, card or account
number (the test checks the words and the shapes).

## A row

```json
{"id": "a21", "family": "trap", "variant": "subtotal_row", "topic": "village fete",
 "message": "What did the village fete cost in total? Everything is in fete_costs.csv.",
 "folder": "Documents/Village fete",
 "answer": {"kind": "number", "value": 519.92, "tol": 0.005},
 "trap_answer": {"kind": "number", "value": 802.87, "tol": 0.005},
 "check": {"op": "sum", "file": "Documents/Village fete/fete_costs.csv", "col": "Cost", "skip": [["Item", "Subtotal (stalls)"]]},
 "trap_check": {"op": "sum", "file": "Documents/Village fete/fete_costs.csv", "col": "Cost"}}
```

- `folder`: the chat's folder (a fresh copy per reply), or `""` (every number
  is in the message, or no tool is needed).
- `answer` kinds: `number` (`value`, `tol`, `percent`), `text` (`accept`: any
  of these), `date` (`value`, ISO), `set` (`items` that differ, `others` that
  match), `sequence` (`items` in order), `none` (nothing to check: a
  greeting; its row is kept for the COST of a quick reply).
- `trap_answer`: what the naive method (or the plausible wrong line) gives.
- `check` / `trap_check`: how the answer follows from the data, in plain
  steps; the test recomputes every one of them from `home.json` on its own.
- `multi_part` rows have `parts`: three `{label, answer, check}`.

## The scoring rules (`scripts/measure_answer_yardstick.grade_row`)

Rule-based and literal: the reply's text in, a verdict out, no model.

- **Verdicts.** `right`; `wrong`; `trap` (only the trap value is in the
  reply); `both` (the right value AND the trap value are in the reply: NOT
  right, whatever the reply says about them); `unscored` (nothing to check).
  A `multi_part` row is `right` only when all three parts are; the number of
  parts right is kept.
- **Numbers.** Every number written in the reply is read: thousands commas
  (groups of three), a currency sign ($, EUR sign, pound sign), trailing
  zeros, and a percent mark (`%`, `percent`, `per cent`). One counts when it
  is within the row's `tol`. A percent answer needs its mark. A number is
  never read out of a longer run of digits, a decimal, a comma group, or a
  date, time, range or code joined by `-`, `/` or `:` (so `1480`, `480.5`,
  `CC-480` and `2026-480` are not 480). A minus must be glued to the number;
  a negative answer is also matched by its size when the reply has a word
  for a fall (down, fell, decrease, lower, ...) ANYWHERE in it.
- **Names and codes.** Whole words, any case and spacing (`CC-4417` matches
  `cc 4417`, not `CC-44170`; `Yusuf Pennick`, not `Yusuf`).
- **Dates.** ISO, `17 May 2026`, `17th of May`, `May 17, 2026`, `Sun 17 May`,
  `17/05/2026` and `05/17/2026`. A written year must be the right one; a
  date with a month name and no year is accepted.
- **Which entries differ.** Every differing entry is named, and no more than
  half of the matching ones (a reply that lists everything has not picked
  any out).
- **Order.** The items appear in that order (other words between them are
  skipped; a restated question before the answer does not hurt).
- The "not finished" line the check-again loop adds under a reply
  (`_Checked by Iron Jarvis: ...`) is cut off before scoring.

**What it cannot tell.** It does not read meaning: a reply that holds the
right number for another reason, or states the right value and then
contradicts it in words, is scored right; one that names the trap value
while explaining why it is wrong is `both`. Numbers with spaces as thousands
separators (`1 234`) or a comma as the decimal mark are not read. The sign of
a positive answer is checked only by the glued minus. `may` in ordinary
words can be read as the month when a day number follows it. Line items
other than the check-again line that the app adds under a reply are scored
as part of the text.

## The runner (`scripts/measure_answer_yardstick.py`)

`home`, `start`, `stop` and every safety rule are the intent yardstick's own
code (a scratch copy with its own root, port and pretend home, no key in its
environment, ports 8787 and 8765 refused, `--owner-said-yes` for `run`). Per
reply it keeps the text, the verdict, and from the scratch copy's own
records, read-only: tools sent, each call and how it ended, whether a
computing tool ran (`calculate`, `tool_script`, `run_code`, `repl`,
`excel_query`, `excel_profile`), model calls, seconds, and how many times the
check-again loop sent it back. A count no record holds is "not recorded",
never 0. Cards: a computing or reading tool is allowed once, anything else
declined. `score` prints, per family: right of N, trap taken, both, parts
right, computing tool ran, sent back, average model calls, seconds and tool
calls. On `sealed.json` it prints numbers only.

**The sealed half** is opened only to score a release. Build against the
practice half; a fix found by reading sealed misses is checked on newly
written rows (a new seed), never on the same ones.
