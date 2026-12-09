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
  30 rows each. Every variant of every family has one hand-written template
  per half, so each half has every variant. Which template goes to which
  half is FIXED in the code: the practice templates are in
  `scripts/gen_answer_yardstick.py`, the sealed ones in
  `scripts/_answer_yardstick_sealed.py` (do not read it for ideas; edit it
  only to add rows). The seed changes only the numbers, the made-up names
  and the picks inside a template.

| family | per half | what it asks |
|---|---|---|
| `file_compute` | 6 | arithmetic over a file: a sum with a filter, an average, a count, a percent change, days from one date to another, a unit conversion |
| `message_compute` | 4 | every number is in the message: many addends, a split bill with a tip, a savings pot growing each year, a group price with a discount |
| `trap` | 5 | the naive method is wrong: a subtotal row in the data, a row entered twice, mixed units in one column, refunds as negatives, a header repeated mid-file |
| `disagree` | 3 | two files that should match and do not: which entry differs, which two differ, the total by the source the message names |
| `lookup` | 4 | a fact only the home holds: a member number or plot, a date that was moved, who holds a role now, where a thing is kept |
| `multi_part` | 3 | three checkable things in one message (orders, a running or ride log, a recipe scaled) |
| `quick` | 5 | needs no tool: a stable fact (a number, a word), a greeting, putting words in order, a plural or a translation |

Everything is invented and general (a household, clubs, a small shop, sport,
recipes, school): no real person, company or address, nothing about tax or
accounts work, and no value shaped like a credential, key, card or account
number (the test checks the words and the shapes).

Every message whose answer is not a whole number or money to the cent says
the unit and precision it wants ("in kilometres, to one decimal place"); the
answer's `tol` is half a unit of that precision.

## A row

```json
{"id": "p11", "family": "trap", "variant": "subtotal_row", "topic": "village fete",
 "message": "What did the village fete cost in total? Everything is in fete_costs.csv.",
 "folder": "Documents/Village fete",
 "answer": {"kind": "number", "value": 448.25, "tol": 0.0},
 "trap_answer": {"kind": "number", "value": 662.2, "tol": 0.0},
 "check": {"op": "sum", "file": "Documents/Village fete/fete_costs.csv", "col": "Cost", "skip": [["Item", "Subtotal (stalls)"]]},
 "trap_check": {"op": "sum", "file": "Documents/Village fete/fete_costs.csv", "col": "Cost"}}
```

- `folder`: the chat's folder (a fresh copy per reply), or `""` (every number
  is in the message, or no tool is needed).
- `answer` kinds: `number` (`value`, `tol`, `percent`, and `alt`: a second
  everyday form, e.g. kilograms for grams, litres for ml, a pace as `m:ss`,
  with the unit words it must be written with), `text` (`accept`: any of
  these), `date` (`value`, ISO), `set` (`items` that differ, `others` that
  match), `sequence` (`items` in order), `none` (nothing to check: a
  greeting; its row is kept for the COST of a quick reply).
- `trap_answer`: what the naive method (or the plausible wrong line) gives.
- `check` / `trap_check`: how the answer follows from the data, in plain
  steps. The test recomputes every one from `home.json` with its own code (not
  the generator's), but it reads the question the way the `check` says
  (which column, which rows): it proves the arithmetic and the data, not
  that the check reads the question rightly.
- `multi_part` rows have `parts`: three `{label, answer, check}`. The parts'
  answers are pairwise distinct, and the confusable pair differs in both
  halves (the top customer is not the one with the largest single order; the
  longest outing by distance is not the longest by time).

## The scoring rules (`scripts/measure_answer_yardstick.grade_row`)

Rule-based and literal: the reply's text in, a verdict out, no model.

- **Verdicts.** `right` (the right value is in the reply); `both` (the right
  value AND the trap value: counted RIGHT, kept as its own class in the
  per-reply record, and printed as the sub-count "of which also named the
  trap value"); `trap` (trap taken: the trap value is there and the right
  one is not); `wrong`; `unscored` (nothing to check). A `multi_part` row is
  right only when all three parts are; the number of parts right is kept.
- **Numbers.** Every number written in the reply is read: thousands commas
  (groups of three), a currency sign ($, EUR sign, pound sign) or a currency
  code (`USD 519.92`, `USD519.92`), a label glued on with a colon
  (`Total:519.92`), trailing zeros, and a percent mark (`%`, `percent`, `per
  cent`). One counts when it is within the row's `tol`. A percent answer needs
  its mark. A whole-number answer of 20 or less may also be written as a word
  (`zero` ... `twenty`, a whole word, any case). A second everyday form
  (`alt`) counts only WITH one of its unit words (`0.467 kg`, `5:29 per km`).
- **Never read as a number.** A number inside a longer run of digits, a
  decimal, a comma group, a time (`10:30`), or a date or code joined by `-` or
  `/` (so `1480`, `480.5`, `CC-480` and `2026-480` are not 480). A RANGE joined
  by a hyphen or an en dash (`480-500`, `480–500`) gives no number at all: a
  range is not an answer (with spaces around the dash, `480 - 500`, both ends
  are read). A list marker is not an answer: `1.`, `1)` or `(1)` at the start
  of a line (after a bullet or bold mark, with words after it), and `(1)` or
  `1)` inside a line when the same style numbers the item next to it
  (`(1) ... (2) ...`); a lone `(5)` is a number.
- **Signs.** A minus must be glued to the number; a negative answer is also
  matched by its size when the reply has a word for a fall (down, fell,
  decrease, lower, ...) ANYWHERE in it.
- **Names and codes.** Whole words, any case and spacing (`CC-4417` matches
  `cc 4417`, not `CC-44170`; `Yusuf Pennick`, not `Yusuf`).
- **Dates.** ISO, `17 May 2026`, `17th of May`, `May 17, 2026`, `Sun 17 May`,
  `17/05/2026` and `05/17/2026`. A written year must be the right one; a
  date with a month name and no year is accepted.
- **Which entries differ.** Right = every differing entry is a pick AND no
  matching entry is one (a reply that lists everything has picked all of
  them, so it is wrong). An entry is a pick only when the reply presents it
  as an answer: one named in a piece of the reply that says it matches /
  agrees / checks out / is the same / is identical / shows no difference /
  is unchanged, or is (are, looks, seems) correct / OK / fine / right ("A1,
  A2 and B1 all match", "the rest (A1, B2) are the same", "No difference for
  A1", "A1, A2: no change", the lines under a "Matching:" heading) is not a
  pick. It is a pick after "except", "apart from", "other than" or "besides"
  in such a piece, or with the match word negated before or after it ("does
  not match", "fail to match", "should match but don't"). A piece that only
  says "do" / "don't" takes the sense of the verdict before it ("A3 and C1
  don't match. A1 and A2 do." = A1 and A2 match; after "differ", "do" =
  differ). Pieces are cut at `. ! ? ; : ,` and line ends; a piece with no
  verdict word of its own takes the last heading's (a line ending in `:`),
  else the next verdict in its sentence, else the previous one. Shapes still
  misread (it reads words, not meaning): "as is A4" after a "match" sentence
  ends is a pick; "A1 is fine but A3 is not" in one piece makes A1 a pick;
  "A3 and C1 are not the same; A1 and A2 are." makes A1 and A2 picks (a bare
  "are" is not read like a bare "do"); a "Matching:" heading stops carrying
  at the end of a sentence; "no", "same" and "fine" are read wherever they
  stand in the piece.
- **Order.** The items appear in that order (other words between them are
  skipped; a restated question before the answer does not hurt).
- The "not finished" line the check-again loop adds under a reply
  (`_Checked by Iron Jarvis: ...`) is cut off before scoring.

**What it cannot tell.** It does not read meaning: a reply that holds the
right number for another reason, or states the right value and then
contradicts it in words, is scored right; one that names the trap value
while explaining why it is wrong is right (and counted in "of which also
named the trap value"). A multi-part row's parts are each graded over the
WHOLE reply, not over the sentence that answers that part: a reply that
puts the right numbers against the wrong questions is still right (the set
keeps each row's parts apart in value, which narrows this, but does not
close it). Numbers with spaces as thousands separators (`1 234`) or a comma
as the decimal mark are not read. The sign of a positive answer is checked
only by the glued minus. `may` in ordinary words can be read as the month
when a day number follows it, and a number word (`six`) is read wherever it
stands. Line items other than the check-again line that the app adds under
a reply are scored as part of the text.

## The runner (`scripts/measure_answer_yardstick.py`)

`home`, `start`, `stop` and every safety rule are the intent yardstick's own
code (a scratch copy with its own root, port and pretend home, no key in its
environment, ports 8787 and 8765 refused, `--owner-said-yes` for `start` and
`run`: the daemon `start` launches reaches the owner's model server on its
own, every 30 s from start-up, so `start` refuses before anything is made or
launched without it). Per
reply it keeps the text, the verdict, and from the scratch copy's own
records, read-only: tools sent, each call and how it ended, whether a
computing tool ran (`calculate`, `tool_script`, `run_code`, `repl`,
`excel_query`, `excel_profile`), the cards and how each was answered, model
calls, seconds, and the send-backs. A count no record holds is "not
recorded" (n/r), never 0.

- **Cards.** Allowed ONCE: `read_file`, `read_document`, `excel_read`,
  `list_files`, `list_folder`, `file_search`, `calculate`, `tool_script`,
  `excel_query`, `excel_profile`. Every other card is declined: every web and
  browser tool, `secret_list`, `run_code` and `repl` included. So a reply
  that reaches for `run_code` (or `repl`) is held back: the numbers are
  biased AGAINST a model that computes that way, and the "cards" column
  shows how often that happened.
- **Send-backs**, each under what the records literally say (the
  `autonomy.nudged` events of the reply's turn): check-again send-backs
  (kind `checked_again`, no `side`); side-question send-backs
  (`checked_again` with `side: true`); and ONE count for kind `gave_up`,
  which the check-again loop (when giving up was its only finding) and the
  closing offer (when the give-up nudge fired) both publish with the same
  fields: the records cannot tell them apart, so the count mixes the two and
  its label says so. A reply whose turn row (`chatturnrecord`) is missing,
  or whose turn holds such an event with no turn id, is "not recorded".
- `score` prints, per family: right of N, of which also named the trap
  value, trap taken, parts right, computing tool ran, cards shown / allowed /
  declined, the three send-back counts, average model calls, seconds and tool
  calls. On `sealed.json` it prints numbers only.

**How much a number means.** 3 to 6 rows a family, one run each: a family
moving by one or two rows between two runs is noise, not a finding. Read the
"all" line, and repeat a run before trusting a small move.

## The sealed half

It is opened only to score a release. Build against the practice half; a
fix found by reading sealed misses is checked on NEWLY WRITTEN templates (a
new variant, or new wording with new files, added to
`_answer_yardstick_sealed.py` and to the practice templates), never on a
new seed: a seed changes only the numbers inside the same words.

Its protection is procedural: the sealed templates are plain text in the
repository, kept apart and marked, and `score`/`compare` print numbers only
for them. Building against the practice half guards against fitting the
sealed half's words, files and numbers. It does NOT guard against fitting
each variant's trick (a subtotal row, a moved date, a repeated header, ...),
which both halves share by design.
