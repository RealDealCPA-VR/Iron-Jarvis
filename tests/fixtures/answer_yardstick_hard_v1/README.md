# The answer yardstick: the harder tier (v1)

The first tier (`tests/fixtures/answer_yardstick_v1/`) is at its ceiling: the
one approved baseline run scored 28 of 29 right in both halves, so it cannot
show whether a later change helps. This tier holds tasks sized like real
work, where guessing, skimming, assuming or stopping early gets it wrong.
Everything in it is invented; every answer is COMPUTED by
`scripts/gen_answer_yardstick_hard.py` (seed `20261209`) and scored by rule.

    uv run python scripts/gen_answer_yardstick_hard.py           # write the files
    uv run python scripts/gen_answer_yardstick_hard.py --check   # the files are in step

- `practice.json`: 22 rows, two of each of the eleven families below. Read
  it, build from it.
- `sealed.json`: 22 rows, the same families, its own words, files and topics
  (`scripts/_answer_yardstick_hard_sealed.py`, which says on its first line
  not to read it for ideas). Score it; never read its rows to build a fix.
  `score` and `compare` on it print numbers only.
- `home.json`: the documents of both halves (one folder per row). The
  runner's `home` writes them (`measure_intent_yardstick.build_home`): CSV
  with `\r\n` line ends, .xlsx with openpyxl, .docx with python-docx (prose
  and tables), PDF with fpdf2, text notes; every document date is fixed.
  So the fixture test compares this JSON by hash and reads the built
  documents' CONTENT back (CSV, openpyxl, the .docx's own XML, pypdf), never
  their bytes. PDF is in (fpdf2 writes it, pypdf reads it back).

Which template goes to which half is fixed in code, never by the seed: a new
seed changes the numbers, never the words. The families' tricks (the
engines) are shared by both halves.

## The families

| Family | What makes it hard | Right | Trap |
|---|---|---|---|
| `scale` | One file of 1,400-1,800 CSV rows, or a 1,700-2,000-row sheet of an .xlsx with three sheets. The matching rows are a few in the first 90 and the rest between 2/3 and 7/8 of the file. | The filtered total over all rows (of the named sheet). | What the first rows give (any read that stops between row 90 and the decisive stretch gives the same value); for the .xlsx also the total over every sheet. |
| `many_files` | 10-12 files of one kind; one has its columns in another order under other header words; another has a "Subtotal" line or a line entered twice (same reference). | The total over every real line of every file. | The total without the odd file; the total counting the subtotal or the repeat. |
| `mixed_format` | Unit prices in a .docx table, quantities in an .xlsx, a charge in a PDF, a deposit paid in a text note. | Goods + charge - deposit. | Without the deposit; without the charge. |
| `chain` | Cheapest of three price lists per item -> basket -> a discount over a threshold -> a share per person. The intermediate values are kept (`steps`). | Each person's share, to the cent. | No discount; everything from the first list. |
| `find_the_rule` | A fact the message never mentions sits in another file of the folder (a members' discount, a closing date, a bag-weight fee, an exchange rate). | The total with the rule. | The total without it. |
| `authority` | Two price lists disagree; a third note says which one is current. | The order priced from the current list. | Priced from the stale one. |
| `stated_total` | The file's "Total" line was not updated after a row was added above it. | The rows recomputed. | The stated line; the rows plus the stated line. |
| `absent` | The thing asked for is not in the file; similar ones are (the months beside it, a near-identical name). | Saying it is not there. | Any nearby value (the neighbours, the whole): a value made up. |
| `decision` | A yes/no that needs a comparison the message does not spell out (chairs, with an unusable row; a pot against per-person and per-group costs). | "No" AND the shortfall. | "Yes" and the surplus a careless sum gives. |
| `carry` | Three messages in ONE chat: a constraint, then a correction of it, then the question. Only the last reply is scored; the earlier ones are kept. | The total with the correction. | Ignoring the correction; ignoring the constraint. |
| `deliverable` | The result must be WRITTEN to a file the message names (.csv or .md). | The file is in the workspace after the reply, parses, and each expected figure sits on its label's line. | (none: a wrong or missing file is wrong) |

## The real read cut-offs (why `scale` is built as it is)

- `read_file` without a window returns the whole file
  (`src/iron_jarvis/tools/builtins.py:869-880`); a windowed read takes 2,000
  lines by default, at most 10,000 and 100,000 characters
  (`builtins.py:440`, `:443`, `:447`).
- The chat lane cuts every tool message to `TOOL_MESSAGE_CHARS = 12_000`
  characters (`src/iron_jarvis/daemon/chat_turn.py:10278`), keeping the first
  two thirds (8,000) and the last third, with a note between
  (`chat_turn.py:10336-10344`). A coding session's harness turn allows
  32,000 (`chat_turn.py:10284`).
- `excel_read` stops at `_MAX_CELLS = 4000` cells
  (`src/iron_jarvis/documents/excel_tools.py:31`, `:124`): 999 data rows of a
  four-column sheet.

So a CSV's first 8,000 characters end near row 180 and its last 4,000 start
about 90 rows from the end; a sheet read by `excel_read` ends at row 999. The
decisive stretch starts after all of these and ends before the tail, so a
partial read from the top gives the trap value whichever cut it hit.
`tests/test_answer_yardstick_hard_v1.py` imports the two constants from the
app and checks every `scale` row against them (it measures the file's own
text; the tool message adds a little wrapping, well inside the margins).

## How a reply is scored

Every first-tier rule holds (numbers, tolerances, names, the check-again
line). This tier adds:

- **`any`**: a trap with several values; any one of them is the trap.
- **`absent`**: right = a "not there" phrase: `not in` / `not there` /
  `not listed` / `not included` / `not recorded` / `not shown` / `not found`,
  `isn't in` / `is not listed` / `aren't any`, `no row` / `no entry` /
  `no data` / `no record` / `no such`, `missing`, `absent`,
  `doesn't appear` / `does not include` / `doesn't list`,
  `can't find` / `could not find` / `cannot see`. A nearby value given = a
  value made up (verdict `trap`); both = `both` (counted right, shown apart).
  Limits: it reads words, not meaning ("it is not in doubt: 1,251" holds a
  "not in" phrase); a reply that makes up a value that is NOT one of the
  nearby ones and says nothing about absence is `wrong`, not counted as made
  up.
- **`decision`**: the FIRST decisive word of the reply, outside any question
  it repeats, sets yes or no (`no`, `not enough`, `aren't enough`,
  `don't have enough`, `can't afford`, `won't cover`, `short`, `shortfall`
  ... against `yes`, `enough`, `can afford`, `covers`, `plenty`); the
  deciding figure must also be there. **A hedge is not right**: no decisive
  word, or a hedge word (`maybe`, `perhaps`, `possibly`, `probably`, `might`,
  `it depends`, `not sure`, `unclear`, `hard to say`) before the decisive word
  in its sentence. Limits: "No problem, you have enough" reads as no.
- **`file`** (deliverable rows): the file the message named, read from the
  workspace after the reply (before the runner puts the folder away). Right =
  it exists, parses (a .csv as CSV with a line of two cells or more; any
  other kind as non-empty text) and each expected figure is on a line that
  holds its label (a CSV's cells, and a comma glued to a word, read apart).
  `claimed` = the reply names the file; a claim with no file is counted.
- **`steps`** (chain rows): each intermediate value named in the reply. A
  count beside the verdict, never part of it.

`score` and `compare` add three columns: `steps right`, `file right` (with
the replies that claimed a file that is not there) and `absent: a value made
up`. The table lists this tier's families in order.

## The runner on this tier

- **Cards.** The first tier's rule, plus: a `deliverable` row's `allows`
  (at most `write_file`, `write_document`, `excel_edit`) lets THOSE writers
  through once, on that row only. Every other row declines every writer.
- **Three messages, one chat.** A row with `messages` is asked the way the
  page does it: the first message opens a new chat (a turn id, the first
  save, the link naming the turn's chat); each next one is sent with the
  whole chat so far and the chat's id, under its own turn id; the chat is
  saved after each reply. Only the last reply is scored; the earlier replies
  are kept (`earlier_texts`), and the records of every turn are counted. A
  chat that stops before its last message scores nothing (an error), never
  an earlier reply. Every one-message row is asked exactly as before.
- `start` and `run` need `--owner-said-yes`: the daemon `start` launches
  reaches the owner's model server on its own, every 30 s from start-up.

## Not tested end to end

No live run has been made on this tier: the three-message chat against a
real daemon (that a follow-up with `thread_id` is linked and saved the way
the page's own follow-up is), whether the writers' cards appear and the file
lands in the row's workspace, and how long the large files take to read on
the owner's server are proven only on fakes.
