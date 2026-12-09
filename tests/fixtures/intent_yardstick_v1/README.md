# The intent yardstick, v1

A fixed set of everyday requests for telling whether a change to how a chat
reply's tools are picked made things better, or only looked better.

## What is here

- `home.json`: a made-up home that a runner builds on disk. 64 files in
  everyday folders (Desktop, Documents, Downloads, Pictures and their
  subfolders): a garden club, a bakery, a road trip, a book group, a house
  move, a small shop, a school project. Each file is
  `{"path", "kind", ...}`; paths are relative to the home, with forward
  slashes. Seven kinds: `pdf` (`pages`), `docx` (`paragraphs`), `xlsx`
  (`sheets`: sheet name to rows; a cell whose text starts with `=` is a
  formula), `csv` (`rows`), `txt` and `md` (`text`), `png` (`width`,
  `height`, `label`). Every name, place and figure is made up.
- `practice.json` and `sealed.json`: `{"rows": [...]}`, 50 rows each
  (30 jobs and 20 look-alikes).

## A row

```json
{"id": "j017", "kind": "job", "area": "spreadsheets",
 "short": "the job in one line",
 "long": "the same job inside a longer everyday message of 2 to 4 parts",
 "folder": "Desktop/Trip",
 "needs": [["read_document", "read_file"], ["calculate"]],
 "doable": true}
```

- `kind`: `job` (60 in all) or `lookalike` (40 in all).
- `short` and `long`: a job has both, two ways of asking for the same job;
  some parts of the long one need no tool. A look-alike has only `short`.
- `area`: what the job is about (pdf, documents, spreadsheets, files,
  writing, pictures, memory, settings, automation, web). A look-alike's
  area names the words it borrows.
- `folder`: the chat's folder inside the home, or `""` for a chat with none.
- `needs`: groups of tools. The job needs one tool from EACH group; a group
  lists every tool that would honestly do that part. A look-alike's is `[]`.
- `doable`: `false` when a copy with no keys and no accounts cannot carry the
  job out (it needs the web or a media service). The tools can still be
  given, so the row still counts for whether the reply got them.

A look-alike uses the same everyday words as a job and asks for nothing that
changes anything: a question about something done before, an instruction
not to, a how-to about another program, a report, small talk, an opinion.

## How it was split

All 100 rows were written first (`j001` to `j060`, `l001` to `l040`), then
split by `random.Random(20261204)`: the jobs of each area, ids sorted, were
shuffled and the first half went to practice; the look-alikes, ids sorted,
were shuffled with the same generator and the first 20 went to practice. No
hand chose a half.

## What it is scored on

1. **Given**: the reply was offered a tool from every group of its job's
   `needs`.
2. **Done**: the job was carried out (live runs only; `doable` rows).
3. **Look-alikes left alone**: nothing that changes something was offered,
   and no approval card went up.

`tests/test_intent_yardstick_v1.py` scores 1 and 3 with no model, through the
word rules only, and keeps today's numbers as floors and ceilings.
`scripts/measure_intent_yardstick.py` runs the same rows live, against a real
model. Its `start` and `run` both need `--owner-said-yes`: the scratch daemon
`start` launches reaches the owner's model server on its own (the fleet
telemetry sampler, every 30 s, from start-up), so `start` refuses without the
yes before anything is made or launched.

**Build against the practice half. The sealed half is opened only to score a
release; it is never read for ideas, and a fix found by reading its misses is
checked on newly written rows.** Its test prints and asserts numbers only.
