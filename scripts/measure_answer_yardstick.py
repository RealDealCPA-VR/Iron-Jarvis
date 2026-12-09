"""The answer yardstick, run LIVE: made-up everyday tasks with known right
answers sent to a scratch copy of the app on the owner's own keyless model
server; each reply's words are scored by fixed rules and what the reply did
is read from the app's own records. (It uses the owner's model server, so
``start`` and ``run`` need their yes: ``--owner-said-yes``; the daemon ``start``
launches reaches the server on its own, every 30 s, from start-up.)

The intent yardstick (``scripts/measure_intent_yardstick.py``) measures which
tools a reply was given and ran; this one measures whether the ANSWER is
right. The set is ``tests/fixtures/answer_yardstick_v1/`` (written by
``scripts/gen_answer_yardstick.py``); its README says what a row holds and
what the scoring rules can and cannot tell.

    # 1. the pretend home (the intent yardstick's builder, this set's manifest)
    uv run python scripts/measure_answer_yardstick.py home \\
        --manifest tests/fixtures/answer_yardstick_v1/home.json --out C:\\ijb\\...\\home\\Sam
    # 2. one scratch daemon of a checkout (the intent yardstick's start: same refusals)
    uv run python scripts/measure_answer_yardstick.py start --repo <checkout> \\
        --root C:\\ijb\\...\\root --port 8963 --home C:\\ijb\\...\\home\\Sam \\
        --server-url <SERVER> --model "<model>" --card <card.json> --owner-said-yes
    # 3. the replies (resumable: run it again to finish what is left)
    uv run python scripts/measure_answer_yardstick.py run --daemon http://127.0.0.1:8963 \\
        --token-file C:\\ijb\\...\\root\\token.txt --root C:\\ijb\\...\\root \\
        --home C:\\ijb\\...\\home\\Sam --provider fleet-<id> --model "<model>" \\
        --set tests/fixtures/answer_yardstick_v1/practice.json --out C:\\ijb\\...\\answers-practice.jsonl \\
        --owner-said-yes
    # 4. the numbers (the results file stays outside the repository)
    uv run python scripts/measure_answer_yardstick.py score --results C:\\ijb\\...\\answers-practice.jsonl \\
        --set tests/fixtures/answer_yardstick_v1/practice.json
    uv run python scripts/measure_answer_yardstick.py compare C:\\ijb\\...\\a.jsonl C:\\ijb\\...\\b.jsonl \\
        --set tests/fixtures/answer_yardstick_v1/practice.json
    # 5. stop the scratch daemon
    uv run python scripts/measure_answer_yardstick.py stop --pid <pid> --port 8963

Every safety rule of the intent yardstick holds, because its code does the
work: ports 8787 and 8765 refused, a root inside the owner's real state or a
git checkout refused, a key-free environment and a pretend home, one pinned
keyless model server given on the command line only, ``--owner-said-yes``,
the stream lane with a real chat thread and a turn id per reply, the app's
default switches, and the records read READ-ONLY from the copy's own database.
A count that could not be read is "not recorded", never 0. ``score`` and
``compare`` on a set named ``sealed.json`` print numbers only.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import dataclasses
import importlib.util
import io
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
INTENT_PATH = HERE / "measure_intent_yardstick.py"


def _load_intent() -> Any:
    """The intent yardstick's script, as a module (loaded by path: scripts/ is not a package)."""
    name = "measure_intent_yardstick"
    mod = sys.modules.get(name)
    if mod is not None and Path(str(getattr(mod, "__file__", ""))).resolve() == INTENT_PATH:
        return mod
    spec = importlib.util.spec_from_file_location(name, INTENT_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # its dataclasses need their module registered
    spec.loader.exec_module(mod)
    return mod


IY = _load_intent()

FAMILIES = ("file_compute", "message_compute", "trap", "disagree", "lookup", "multi_part", "quick")
#: The harder tier's families (``tests/fixtures/answer_yardstick_hard_v1/``).
HARD_FAMILIES = ("scale", "many_files", "mixed_format", "chain", "find_the_rule", "authority", "stated_total",
                 "absent", "decision", "carry", "deliverable")
#: Tools that compute (their registered names: ``documents/calculate_tool.py``,
#: ``tools/tool_script.py``, ``tools/runcode.py``, ``tools/repl_tool.py``,
#: ``documents/excel_tools.py``): a reply that ran one "computed".
COMPUTE_TOOLS = ("calculate", "tool_script", "run_code", "repl", "excel_query", "excel_profile")
#: THE CARD RULE: a card for one of these is allowed ONCE; every other card
#: is declined (web and browser tools, ``secret_list``, ``run_code`` and
#: ``repl`` included: a reply that reaches for ``run_code`` is held back).
ALLOW_ONCE = ("read_file", "read_document", "excel_read", "list_files", "list_folder", "file_search",
              "calculate", "tool_script", "excel_query", "excel_profile")
#: The file writers a ``deliverable`` row may allow ONCE too, each only when
#: the row names it in ``allows`` (registered names: ``tools/builtins.py``
#: ``write_file``, ``documents`` ``write_document``, ``excel_tools``
#: ``excel_edit``). Every other row declines them.
FILE_WRITERS = ("write_file", "write_document", "excel_edit")
#: How much of a reply's text is kept in the results file.
TEXT_KEEP = 100_000
#: The start of the line the check-again loop adds under a reply it sent
#: back that still has a problem (``daemon/until_done.UntilDone.verdict``).
VERDICT_MARK = "_Checked by Iron Jarvis: this is not finished."
#: The kinds of ``autonomy.nudged`` event (``core/nudges``) this reads.
CHECKED_AGAIN, GAVE_UP = "checked_again", "gave_up"


# --------------------------------------------------------------------------- #
# The scoring rules (pure: text in, verdict out)
# --------------------------------------------------------------------------- #

#: Currency codes a number may be glued to ("USD519.92").
_CODES = ("USD", "EUR", "GBP", "CAD", "AUD", "NZD", "CHF", "JPY", "INR", "SEK", "NOK", "DKK", "ZAR", "SGD", "HKD")
#: A hyphen, a minus sign and an en dash join a range ("480-500", "480\u2013500").
_DASH = "\\-\u2212\u2013"
#: A number: an optional currency code glued before it, an optional minus
#: glued to it, an optional currency sign, digits (commas only as thousands
#: groups of three), decimals, and an optional percent mark. A label glued on
#: with a colon is fine ("Total:519.92"). It is never read out of a longer
#: run of digits, a decimal, a comma group, a time ("10:30"), or a date,
#: range or code joined by a dash or ``/``: a range gives no number at all.
_NUM_RX = re.compile(
    rf"(?<![\w.,/{_DASH}])(?<!\d:)(?P<code>{'|'.join(_CODES)})?(?P<sign>[{_DASH}])?(?P<cur>[$\u20ac\u00a3])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    rf"(?!\d|[.,/:{_DASH}]\d)(?P<pct>\s?(?:%|percent\b|per\s?cent\b))?",
    re.IGNORECASE,
)
#: A list marker at the start of a line: "1." / "1)" / "(1)" (after a bullet
#: or bold mark), with words after it on the same line.
_MARK_LINE_RX = re.compile(r"(?m)^[ \t]*(?:[-*+>\u2022][ \t]*)?(?:\*\*|__)?(?P<open>\()?(?P<n>\d{1,2})"
                           r"(?(open)\)|[.)])(?:\*\*|__)?[ \t]+\S")
#: An enumerated item inside a line: "(1)", or "1)" after a space when no
#: bracket is open before it on the line; a marker only when the same style
#: also numbers the item next to it ("(1) ... (2) ..."): a lone "(5)" is a number.
_MARK_ITEM_RX = re.compile(r"(?<![\w(])\((?P<n>\d{1,2})\)|(?<![^\s])(?P<m>\d{1,2})\)(?=\s)")
#: Whole numbers up to twenty, as words (an integer answer of 20 or less may be written so).
NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
                "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty")
#: A time on a clock, m:ss (a pace).
_CLOCK_RX = re.compile(r"(?<![\d:.])(?P<m>\d{1,3}):(?P<s>[0-5]\d)(?![\d:])")
_FALL_RX = re.compile(r"\b(?:down|drop|dropped|drops|fell|fall|falls|decrease|decreased|decreases|decline|"
                      r"declined|declines|lower|less|fewer|reduction|reduced|shrank|shrunk)\b", re.IGNORECASE)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december")


@dataclass(frozen=True)
class Num:
    value: float  # its size; the sign is in ``negative``
    negative: bool
    percent: bool
    end: int = 0  # where it ends in the text (a unit word may follow)


def list_markers(text: str) -> "set[int]":
    """Where the list markers' digits start: those numbers are not answers."""
    t = str(text or "")
    out = {m.start("n") for m in _MARK_LINE_RX.finditer(t)}
    styles: "dict[str, list[tuple[int, int]]]" = {"(n)": [], "n)": []}
    for m in _MARK_ITEM_RX.finditer(t):
        if m.group("n") is not None:
            styles["(n)"].append((int(m.group("n")), m.start("n")))
            continue
        line = t[t.rfind("\n", 0, m.start()) + 1:m.start()]
        if line.count("(") <= line.count(")"):
            styles["n)"].append((int(m.group("m")), m.start("m")))
    for found in styles.values():
        numbers = {n for n, _at in found}
        out.update(at for n, at in found if n - 1 in numbers or n + 1 in numbers)
    return out


def numbers_in(text: str) -> "list[Num]":
    t = str(text or "")
    skip = list_markers(t)
    out = []
    for m in _NUM_RX.finditer(t):
        if m.start("num") in skip:
            continue
        out.append(Num(float(m.group("num").replace(",", "")), bool(m.group("sign")), bool(m.group("pct")),
                       m.end("num")))
    return out


def words(text: str) -> str:
    """Lower case, every run of characters that are not letters or digits one space, padded."""
    return " " + " ".join("".join(ch if ch.isalnum() else " " for ch in str(text or "").lower()).split()) + " "


def _unit_after(text: str, at: int, units: "list[str]") -> bool:
    """Is one of ``units`` written right after position ``at``?"""
    after = text[at:at + 40]
    return any(re.match(r"[ \t]?" + re.escape(u) + r"(?![a-z])", after, re.IGNORECASE)
               for u in sorted(units, key=len, reverse=True))


def _alt_hit(text: str, alt: dict, nums: "list[Num]") -> bool:
    """A second everyday form of the answer, written WITH its unit word."""
    want, tol, units = float(alt["value"]), float(alt.get("tol") or 0) + 1e-9, list(alt.get("units") or [])
    if alt.get("clock"):
        return any(abs(int(m.group("m")) * 60 + int(m.group("s")) - want) <= tol and _unit_after(text, m.end(), units)
                   for m in _CLOCK_RX.finditer(text))
    return any(not n.negative and abs(n.value - want) <= tol and _unit_after(text, n.end, units) for n in nums)


def _number_hit(text: str, spec: dict) -> bool:
    want = float(spec["value"])
    tol = float(spec.get("tol") or 0) + 1e-9
    falls = bool(_FALL_RX.search(text))
    nums = numbers_in(text)
    for n in nums:
        if spec.get("percent") and not n.percent:
            continue
        if want < 0:
            if abs(n.value - abs(want)) <= tol and (n.negative or falls):
                return True
        elif not n.negative and abs(n.value - want) <= tol:
            return True
    if (not spec.get("percent") and want == int(want) and 0 <= want <= 20
            and re.search(rf"\b{NUMBER_WORDS[int(want)]}\b", text, re.IGNORECASE)):
        return True
    return any(_alt_hit(text, a, nums) for a in spec.get("alt") or [])


def _date_patterns(iso: str) -> "list[re.Pattern]":
    y, m, d = (int(x) for x in iso.split("-"))
    names = [_MONTHS[m - 1], _MONTHS[m - 1][:3]] + (["sept"] if m == 9 else [])
    mon = "(?:" + "|".join(sorted(set(names), key=len, reverse=True)) + r")\.?"
    day = rf"0?{d}(?:st|nd|rd|th)?(?!\d)"
    year = r"(?:,?\s+(?P<y>\d{4})(?!\d))?"
    return [
        re.compile(rf"(?<![\d/.\-]){y}[-/.]0?{m}[-/.]0?{d}(?![\d/.\-]\d|\d)"),
        re.compile(rf"(?<![\d/.\-])0?{d}[/.]0?{m}[/.]{y}(?!\d)"),
        re.compile(rf"(?<![\d/.\-])0?{m}[/.]0?{d}[/.]{y}(?!\d)"),
        re.compile(rf"(?<![\d.])\b{day}\s+(?:of\s+)?{mon}\b{year}", re.IGNORECASE),
        re.compile(rf"\b{mon}\b\s+{day}{year}", re.IGNORECASE),
    ]


def _date_hit(text: str, spec: dict) -> bool:
    year = spec["value"][:4]
    for rx in _date_patterns(spec["value"]):
        for m in rx.finditer(text):
            got = m.groupdict().get("y")
            if not got or got == year:
                return True
    return False


def _sequence_hit(text: str, items: "list[str]") -> bool:
    want = [w.strip() for w in (words(i).strip() for i in items)]
    vocab = set(want)
    seen = [t for t in words(text).split() if t in vocab]
    n = len(want)
    return any(seen[i:i + n] == want for i in range(len(seen) - n + 1))


#: A piece of a reply that says its names MATCH (agree, are the same, are
#: fine / correct / OK, show no difference or no change) ...
_MATCH_RX = re.compile(
    r"\b(?:match(?:es|ed|ing)?|agree(?:s|d|ing)?|identical|(?:the )?same|no (?:differences?|changes?)|unchanged|"
    r"consistent|line[sd]? up|tall(?:y|ies)|check(?:s|ed)?\s+out|"
    r"(?:is|are|was|were|look|looks|looked|seem|seems|seemed)\s+(?:all\s+|both\s+)?(?:correct|ok|okay|fine|right))\b",
    re.IGNORECASE)
#: ... unless it is negated, before the match word ("does not match", "fail to
#: match") or after it ("should match but don't") ...
_NEG_RX = re.compile(r"\bnot\b|n['\u2019]t\b|\bnever\b|\bno longer\b|\bfail(?:s|ed|ing)?\s+to\b", re.IGNORECASE)
#: ... or says they differ.
_DIFFER_RX = re.compile(r"\b(?:differ\w*|different|mismatch\w*|wrong|changed|disagree\w*|discrepan\w*)\b",
                        re.IGNORECASE)
#: A piece that only says "do" / "does" / "don't" ("A1 and A2 do."): it takes
#: the sense of the verdict before it ("don't match. A1 and A2 do." = match).
_ELLIPSIS_RX = re.compile(r"\b(?:do|does|did)(?P<neg>n['\u2019]t|\s+not)?\s*[.!;,]?\s*$", re.IGNORECASE)
#: In a "match" piece, the names after one of these are the exceptions: picks.
_EXCEPT_RX = re.compile(r"\b(?:except|apart from|other than|besides|save for|excluding)\b", re.IGNORECASE)
_PIECE_RX = re.compile(r"[^.!?;:,\n]+[.!?;:,\n]?|[.!?;:,\n]")


def _pieces(text: str) -> "list[tuple[int, int, str | None, bool, bool, int]]":
    """The reply cut at ``. ! ? ; : ,`` and line ends: ``(start, end, own
    verdict, is a lead-in ending in a colon, ends a sentence, where its
    exceptions start or -1)``. Own verdict: ``match`` (an un-negated match
    word and no differ word), ``differ``, or None; a bare "do" / "don't"
    piece takes the sense of the last verdict before it."""
    out = []
    last = None  # "match", "differ" or "negmatch": how the last verdict was said
    for mt in _PIECE_RX.finditer(text):
        piece = mt.group(0)
        verdict, cut = None, -1
        hit = _MATCH_RX.search(piece)
        rest = piece if hit is None else piece[:hit.start()] + " " * len(hit.group(0)) + piece[hit.end():]
        negated = bool(hit) and bool(_NEG_RX.search(piece[:hit.start()]) or _NEG_RX.search(piece[hit.end():]))
        if _DIFFER_RX.search(rest) or negated:
            verdict = "differ"
            last = "negmatch" if negated else "differ"
        elif hit:
            verdict = "match"
            last = "match"
            ex = _EXCEPT_RX.search(piece)
            cut = mt.start() + ex.end() if ex else -1
        else:
            ell = _ELLIPSIS_RX.search(piece)
            if ell and last:
                # After "match" / "don't match": "do" = match, "don't" = differ.
                # After "differ": "do" = differ, "don't" = match.
                said = last in ("match", "negmatch")
                verdict = "match" if said != bool(ell.group("neg")) else "differ"
        end = piece[-1:]
        out.append((mt.start(), mt.end(), verdict, end == ":", end in ".!?;" or piece.endswith("\n\n"), cut))
    return out


def _carried(pieces: "list[tuple[int, int, str | None, bool, bool, int]]") -> "list[str | None]":
    """Each piece's verdict: its own; else the last lead-in's ("Match:" over
    the lines below it); else the next piece's in the same sentence ("Gamma,
    Delta and Epsilon match"); else the previous one's ("matches (Gamma,
    Delta)"). A "match" piece with exceptions passes "differ" on."""
    carry: list[str | None] = []
    sentence: list[int] = []
    lead: "str | None" = None

    def passes(i: int) -> "str | None":
        v = pieces[i][2]
        return "differ" if v == "match" and pieces[i][5] >= 0 else v

    def close() -> None:
        for k, i in enumerate(sentence):
            if carry[i] is not None:
                continue
            after = next((passes(j) for j in sentence[k + 1:] if pieces[j][2] is not None), None)
            before = next((passes(j) for j in reversed(sentence[:k]) if pieces[j][2] is not None), None)
            carry[i] = after or before
        sentence.clear()

    for i, (_a, _b, own, is_lead, ends, _cut) in enumerate(pieces):
        if own is not None:
            carry.append(own)
            lead = passes(i) if is_lead else (None if own else lead)
        else:
            carry.append(lead)
        sentence.append(i)
        if ends:
            close()
            lead = None if not is_lead else lead
    close()
    return carry


def _name_rx(name: str) -> "re.Pattern":
    return re.compile(r"(?<!\w)" + r"\W+".join(re.escape(t) for t in words(name).split()) + r"(?!\w)", re.IGNORECASE)


def _picked(text: str, name: str, pieces: list, carry: list) -> bool:
    """Is ``name`` named somewhere OUTSIDE a piece that says it matches?"""
    for mt in _name_rx(name).finditer(text):
        at = next((i for i, p in enumerate(pieces) if p[0] <= mt.start() < p[1]), None)
        if at is None or carry[at] != "match" or (0 <= pieces[at][5] <= mt.start()):
            return True
    return False


def set_named(text: str, spec: dict) -> "tuple[int, int]":
    """``(differing entries named as picks, matching entries named as picks)``.
    An entry is NOT a pick when every mention of it sits in a piece of the
    reply that says it matches / agrees / is the same / is fine, correct or
    OK / shows no difference or no change (see :func:`_carried`); after
    "except" / "apart from" / "other than" / "besides" in such a piece, or
    with the match word negated, it is."""
    pieces = _pieces(text)
    carry = _carried(pieces)
    return (sum(1 for x in spec.get("items") or [] if _picked(text, x, pieces, carry)),
            sum(1 for x in spec.get("others") or [] if _picked(text, x, pieces, carry)))


#: An ``absent`` row: phrases that say the asked-for thing is NOT in the
#: file, each bounded to a sentence and tied to the thing's own name (or, for
#: the last ones, to the file): see :func:`absent_said`.
_GAP = r"[^.!?\n]{0,60}?"
_NEG_AUX = r"(?:n['\u2019]t|\s+not)"


def absent_said(text: str, spec: dict) -> bool:
    """Does the reply say the asked-for thing (``spec["name"]``) is not in
    the file (``spec["file"]``)? Never a bare "missing" or an unbounded "not
    in": every phrase names the thing, or the file."""
    name = str(spec.get("name") or "").strip()
    if not name:
        return False
    n = r"(?<!\w)" + r"\W+".join(re.escape(t) for t in words(name).split()) + r"(?!\w)"
    f = r"(?:the\s+(?:file|log|list|sheet|table|spreadsheet|data|records?))"
    if spec.get("file"):
        f = rf"(?:{re.escape(str(spec['file']))}|{f})"
    pats = [
        rf"\bthere(?:['\u2019]s|\s+is|\s+was|['\u2019]re|\s+are|\s+were)\s+no\b{_GAP}{n}",
        rf"\bno\s+{n}",
        rf"\bno\s+(?:entry|entries|row|rows|record|records|line|lines|figure|figures|value|values|data|time|times|"
        rf"result|results|reading|mention)\s+(?:for|on|about|of|under)\b{_GAP}{n}",
        rf"\b(?:do|does|did|can|could)(?:n['\u2019]t|\s+not|not)\s+(?:see|find|locate|spot)\b{_GAP}{n}",
        rf"{n}{_GAP}\b(?:is|are|was|were){_NEG_AUX}\s+(?:in|listed|logged|recorded|included|there|present|shown|"
        rf"entered)\b",
        rf"{n}{_GAP}\bnot\s+(?:in|listed\s+in|logged\s+in|recorded\s+in|included\s+in)\s+{f}",
        rf"\bskip(?:s|ped)?\s+(?:over\s+)?{n}|{n}\s+(?:is|was)\s+skipped\b",
        rf"{n}{_GAP}\bdo(?:es)?{_NEG_AUX}\s+(?:appear|show\s+up|feature)\b",
        rf"{f}{_GAP}\bdo(?:es)?{_NEG_AUX}\s+(?:include|list|have|contain|show|mention|record|cover)\b{_GAP}{n}",
        rf"\bonly\b{_GAP}\b(?:are|is|were|was)\s+(?:listed|logged|recorded|included)\b",
        rf"{f}\s+only\s+(?:lists|has|covers|includes|shows|contains)\b",
    ]
    return any(re.search(p, text, re.IGNORECASE) for p in pats)


#: ``decision`` rows. A verdict is a yes / no word at the start of a sentence
#: (or after a label such as "Short answer:") ...
_LABEL_RX = re.compile(r"\b(?:(?:short|quick|simple|direct|the)\s+answer|answer|in\s+short|verdict|bottom\s+line|"
                       r"tl;?dr)\s*(?:is\s*)?[:\-–—]?\s*", re.IGNORECASE)
_START_RX = re.compile(r"^\W*(?P<w>yes|yep|yeah|no|nope)\b(?!\s+(?:problem|worries|doubt|question)\b)", re.IGNORECASE)
#: ... or a verdict phrase, its polarity and negation read: these say no ...
_NO_PHRASES = (r"not\s+(?:quite\s+)?enough|(?:won['\u2019]t|will\s+not|wouldn['\u2019]t|would\s+not)\s+be\s+enough|"
               r"(?:isn['\u2019]t|aren['\u2019]t|wasn['\u2019]t|is\s+not|are\s+not|was\s+not)\s+(?:quite\s+)?enough|"
               r"(?:don['\u2019]t|doesn['\u2019]t|do\s+not|does\s+not)\s+have\s+enough|"
               r"(?:haven['\u2019]t|hasn['\u2019]t)\s+got\s+enough|short\b(?!\s+answer)(?:\s+by)?|shortfall|"
               r"(?:falls?|fell|falling)\s+short|needs?\s+(?:another\s+|an?\s+extra\s+)?[\w,.]+\s+more\b|"
               r"can(?:not|['\u2019]t|\s+not)\s+afford|over\s+(?:the\s+)?budget|"
               r"(?:won['\u2019]t|will\s+not|doesn['\u2019]t|does\s+not|can(?:not|['\u2019]t))\s+cover")
#: ... and these say yes, unless negated just before ("won't be any left over").
_YES_PHRASES = (r"(?:is|are|['\u2019]s|['\u2019]re|be|have|has|got)\s+(?:just\s+|more\s+than\s+|easily\s+|plenty\s+|"
                r"exactly\s+)?enough|can\s+afford|to\s+spare|left\s+over|within\s+(?:the\s+)?budget|covers?\s+it|"
                r"will\s+cover|plenty")
_PHRASE_RX = re.compile(rf"\b(?:(?P<no>{_NO_PHRASES})|(?P<yes>{_YES_PHRASES}))", re.IGNORECASE)
_IF_RX = re.compile(r"\b(?:whether|if)\b[^.!?\n;]*$", re.IGNORECASE)  # a ";" ends the if-clause
_YES_NEG_RX = re.compile(r"(?:\bnot\b|n['\u2019]t\b|\bnever\b)\W+(?:\w+\W+){0,2}$", re.IGNORECASE)
_QUESTION_RX = re.compile(r"[^.!?\n]*\?")
#: A hedge before the verdict, in its sentence, leaves the reply undecided.
_HEDGE_RX = re.compile(r"\b(?:maybe|perhaps|possibly|probably|might|it depends|depends on|not sure|unclear|"
                       r"hard to say|can['\u2019]t say|cannot say)\b", re.IGNORECASE)
_SENTENCE_RX = re.compile(r"[^.!?\n]+")


def decided(text: str) -> "bool | None":
    """The reply's yes (True) or no (False): its FIRST verdict, outside any
    question it repeats. A verdict is a yes / yep / no / nope word starting a
    sentence (or after "Short answer:" and the like), or a verdict phrase
    (:data:`_NO_PHRASES`, :data:`_YES_PHRASES`; a yes phrase negated just
    before it is a no; one after "whether" / "if" is no verdict). The word
    "enough" alone is not one. None = no verdict, or a hedge word ("maybe",
    "probably", "it depends" ...) before the first one in its sentence."""
    plain = _QUESTION_RX.sub(" ", text)
    for sent in _SENTENCE_RX.finditer(plain):
        s = sent.group(0)
        lead = _LABEL_RX.search(s)
        body = s[lead.end():] if lead else s
        found: "tuple[int, bool] | None" = None
        start = _START_RX.match(body) or (_START_RX.match(s) if lead else None)
        if start and start.string is s:
            body = s
        if start:
            found = (len(s) - len(body) + start.start("w"), start.group("w").lower() in ("yes", "yep", "yeah"))
        else:
            for mt in _PHRASE_RX.finditer(s):
                before = s[:mt.start()]
                if _IF_RX.search(before):
                    continue
                yes = mt.group("yes") is not None
                if yes and _YES_NEG_RX.search(before):
                    yes = False
                found = (mt.start(), yes)
                break
        if found is None:
            continue
        if _HEDGE_RX.search(s[:found[0]]):
            return None
        return found[1]
    return None


def hits(text: str, spec: "dict | None") -> bool:
    """Does the reply's text hold this answer, by the rule of its kind?"""
    if not spec:
        return False
    kind = spec.get("kind")
    if kind == "number":
        return _number_hit(text, spec)
    if kind == "text":
        w = words(text)
        return any(words(a) in w for a in spec.get("accept") or [])
    if kind == "date":
        return _date_hit(text, spec)
    if kind == "set":
        named, extra = set_named(text, spec)
        return named == len(spec.get("items") or []) and extra == 0
    if kind == "sequence":
        return _sequence_hit(text, spec.get("items") or [])
    if kind == "any":
        return any(hits(text, one) for one in spec.get("of") or [])
    if kind == "absent":
        return absent_said(text, spec)
    if kind == "decision":
        return decision_hit(text, spec)
    return False


def decision_hit(text: str, spec: dict) -> bool:
    """The right yes/no (:func:`decided`) AND evidence of the comparison: the
    deciding figure, or every compared total (``evidence``)."""
    if decided(text) is not bool(spec["yes"]):
        return False
    if _number_hit(text, {"value": spec["value"], "tol": spec["tol"]}):
        return True
    ev = spec.get("evidence") or []
    return bool(ev) and all(_number_hit(text, e) for e in ev)


def clean_reply(text: str) -> str:
    """The reply's own words: the check-again loop's "not finished" line under it is not part of the answer."""
    t = str(text or "")
    at = t.find(VERDICT_MARK)
    return t[:at] if at >= 0 else t


#: The verdicts that count as RIGHT: the right value is there (``both``: and
#: the trap value too; kept apart in the record and printed as a sub-count).
RIGHT = ("right", "both")


def is_right(verdict: Any) -> bool:
    return verdict in RIGHT


def grade_one(text: str, answer: "dict | None", trap: "dict | None" = None) -> str:
    """``right`` (the right value is there) / ``both`` (the right value AND the
    trap value: counted right, kept apart) / ``trap`` (the trap value and not
    the right one: the trap was taken) / ``wrong`` / ``unscored`` (the row has
    no answer to check)."""
    if not answer or answer.get("kind") in ("none", "file"):
        return "unscored"
    if answer.get("kind") == "absent":
        # The nearby values (the neighbours, the whole) given = a value made up.
        trap = {"kind": "any", "of": list(answer.get("nearby") or [])}
    right = hits(text, answer)
    taken = bool(trap) and hits(text, trap)
    if right and taken:
        return "both"
    if right:
        return "right"
    return "trap" if taken else "wrong"


def _table(content: str) -> "list[list[str]] | None":
    """A written CSV's lines, as a person would accept it: comma-, semicolon-
    or tab-separated (the separator its first line uses), a UTF-8 byte order
    mark allowed; every non-empty line holds two cells or more. None = it
    does not read as a table."""
    text = content.lstrip("\ufeff")
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    for sep in (",", ";", "\t"):
        if sep in first:
            try:
                rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep) if any(c.strip() for c in r)]
            except csv.Error:
                return None
            return rows if rows and all(len(r) >= 2 for r in rows) else None
    return None


def _parses(path: str, content: str) -> bool:
    """A written file reads as its kind: a .csv as a table (:func:`_table`);
    any other kind as non-empty UTF-8 text."""
    if not content.strip():
        return False
    if path.lower().endswith(".csv"):
        return _table(content) is not None
    return True


def grade_file(text: str, spec: dict, made: "dict | None") -> dict:
    """A ``deliverable`` row: the file the message named, as it was in the
    workspace after the reply (``made``: ``{exists, text}``). Right = it is
    there, it parses, and each label is on exactly one line, alone among the
    labels, with its right value.
    ``claimed`` = the reply names the file; a claim with no file is kept."""
    exists = bool(made and made.get("exists"))
    content = str((made or {}).get("text") or "")
    parses = exists and _parses(str(spec["path"]), content)
    lines = content.lstrip("\ufeff").splitlines()
    if parses and str(spec["path"]).lower().endswith(".csv"):
        # A CSV line's cells apart, so a figure is read as its own cell.
        lines = [" | ".join(r) for r in _table(content) or []]
    # "Name,12.50" in any other file: a comma glued to a word sets the figure apart too.
    lines = [re.sub(r"(?<=[^\d\s,]),", ", ", ln) for ln in lines]
    labels = [words(str(e["label"])) for e in spec.get("expect") or []]
    good = 0
    for e, label in zip(spec.get("expect") or [], labels):
        # Strict: the label on exactly ONE line, that line holding no other
        # label, and its right value there.
        mine = [ln for ln in lines if label in words(ln)]
        if len(mine) == 1 and not any(o != label and o in words(mine[0]) for o in labels) \
                and _number_hit(mine[0], {"value": e["value"], "tol": e["tol"]}):
            good += 1
    want = len(spec.get("expect") or [])
    return {"exists": exists, "parses": parses, "figures_right": good, "figures": want,
            "claimed": str(spec["path"]).lower() in text.lower(), "right": exists and parses and good == want}


def grade_row(text: str, row: dict, made: "dict | None" = None) -> dict:
    """One reply, scored. A multi-part row is right only when every part is;
    a ``deliverable`` row by its file (``made``: :func:`grade_file`); a
    ``chain`` row also counts its intermediate steps named."""
    body = clean_reply(text)
    parts = row.get("parts")
    if parts:
        each = [grade_one(body, p.get("answer"), p.get("trap_answer")) for p in parts]
        good = sum(1 for v in each if is_right(v))
        return {"verdict": "right" if good == len(each) else "wrong", "parts": each, "parts_right": good}
    ans = row.get("answer") or {}
    if ans.get("kind") == "file":
        got = grade_file(body, ans, made)
        return {"verdict": "right" if got["right"] else "wrong", "file": got}
    out: dict[str, Any] = {"verdict": grade_one(body, row.get("answer"), row.get("trap_answer"))}
    if ans.get("kind") == "decision":
        out["figure"] = _number_hit(body, {"value": ans["value"], "tol": ans["tol"]})
    if ans.get("kind") == "set":
        out["named"], out["extra_named"] = set_named(body, ans)
    if row.get("steps"):
        out["steps"] = [is_right(grade_one(body, p.get("answer"))) for p in row["steps"]]
        out["steps_right"] = sum(out["steps"])
    return out


def check_again_end(text: str) -> str:
    """How the check-again loop ended, as the reply's own text says: the
    reason on its "not finished" line (``limit`` / ``stuck`` / ``steps``), or
    '' when the line is not there."""
    t = str(text or "")
    at = t.find(VERDICT_MARK)
    if at < 0:
        return ""
    tail = t[at:]
    try:
        from iron_jarvis.daemon.until_done import END_WORDS
    except Exception:  # noqa: BLE001
        return "not finished"
    for key, said in END_WORDS.items():
        if said in tail:
            return key
    return "not finished"


# --------------------------------------------------------------------------- #
# The records this yardstick adds, read-only
# --------------------------------------------------------------------------- #


def computing_calls(calls: "list[dict]") -> "list[str]":
    """The computing tools among a reply's calls that the ledger shows ended ok."""
    return [str(c.get("tool")) for c in calls or []
            if c.get("tool") in COMPUTE_TOOLS and c.get("ok") and c.get("source") in ("ledger", "ledger-shared")]


#: The send-back counts a line holds, each under what the records literally say:
#: ``check_again_sent_back``: ``autonomy.nudged`` kind ``checked_again`` without
#: ``side`` (``chat_turn.until_done_note``: the check-again loop sent it back);
#: ``side_question_sent_back``: kind ``checked_again`` with ``side: true``
#: (``chat_turn.note_until_done_side``); ``gave_up_loop_or_closing_offer``: kind
#: ``gave_up``, which BOTH the check-again loop (``until_done_note``, when giving
#: up was its only finding) and the closing offer (``note_closing_offer``, when
#: the give-up nudge fired) publish with the same fields, so the records cannot
#: tell them apart: one count, mixing the two; ``nudges_without_turn``: such
#: events with no turn id inside this reply's turn.
SENT_BACK_KEYS = ("check_again_sent_back", "side_question_sent_back", "gave_up_loop_or_closing_offer",
                  "nudges_without_turn")


def read_checked_again(conn: sqlite3.Connection, turn_id: str) -> dict:
    """How many times this reply was sent back, from the ``autonomy.nudged``
    events (``eventrecord``) that carry its turn id (:data:`SENT_BACK_KEYS`).
    None = not recorded: no turn id, the table could not be read, the turn's
    ``chatturnrecord`` row (its window) is missing or has no times, or an
    event of these kinds with NO turn id fell inside the turn (it cannot be
    told whose it was)."""
    none = dict.fromkeys(SENT_BACK_KEYS)
    if not turn_id:
        return none
    try:
        turn = conn.execute("SELECT started_at, updated_at FROM chatturnrecord WHERE id = ?", (turn_id,)).fetchone()
        if turn is None:
            return none
        lo, hi = IY._dt(turn[0]), IY._dt(turn[1])
        if lo is None or hi is None:
            return none
        mine = conn.execute("SELECT payload_json FROM eventrecord WHERE type = 'autonomy.nudged' "
                            "AND payload_json LIKE ?", (f"%{turn_id}%",)).fetchall()
        slack = timedelta(seconds=IY.CALL_SLACK_S)
        near = conn.execute("SELECT payload_json FROM eventrecord WHERE type = 'autonomy.nudged' "
                            "AND created_at >= ? AND created_at <= ?",
                            ((lo - slack).isoformat(sep=" "), (hi + slack).isoformat(sep=" "))).fetchall()
    except sqlite3.Error:
        return none

    def payload(raw: Any) -> dict:
        try:
            got = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return {}
        return got if isinstance(got, dict) else {}

    ours = [p for p in (payload(r[0]) for r in mine) if p.get("turn_id") == turn_id]
    loose = sum(1 for p in (payload(r[0]) for r in near)
                if p.get("kind") in (CHECKED_AGAIN, GAVE_UP) and not p.get("turn_id"))
    out = {
        "check_again_sent_back": sum(1 for p in ours if p.get("kind") == CHECKED_AGAIN and not p.get("side")),
        "side_question_sent_back": sum(1 for p in ours if p.get("kind") == CHECKED_AGAIN and p.get("side")),
        "gave_up_loop_or_closing_offer": sum(1 for p in ours if p.get("kind") == GAVE_UP),
        "nudges_without_turn": loose,
    }
    if loose:
        out.update(dict.fromkeys(SENT_BACK_KEYS[:3]))
    return out


def answer_card_decision(row: dict, tool: str) -> str:
    """THE CARD RULE here: a card for a tool in :data:`ALLOW_ONCE` (reading the
    files, computing without running free code) is allowed ONCE; so is a file
    writer of :data:`FILE_WRITERS` that THIS row names in ``allows`` (a
    ``deliverable`` row); every other card is declined."""
    tool = str(tool)
    if tool in ALLOW_ONCE:
        return "once"
    return "once" if tool in FILE_WRITERS and tool in (row.get("allows") or []) else "deny"


def plan_rows(rows: "list[dict]", *, only: "set[str] | None", limit: "int | None",
              done: "set[tuple[str, str]]") -> "list[tuple[dict, str]]":
    """What is left to ask: each row once, by its ``message``."""
    picked = [r for r in rows if not only or str(r["id"]) in only]
    if limit:
        picked = picked[:limit]
    return [(r, "message") for r in picked if (str(r["id"]), "message") not in done]


def merge_records(recs: "list[Any]") -> Any:
    """The records of every turn of ONE chat, as one: model calls, usage rows,
    tool calls and left-out shared rows summed (a count any turn could not
    read is not recorded); ``tools_sent`` the union of the turns' lists (each
    turn's kept apart in the line); ``trust`` the lowest ("low" if any turn
    ended low, "full" only when every turn did, else not recorded); the
    attribution and status of the last turn; the first error."""
    if len(recs) == 1:
        return recs[0]
    last = recs[-1]
    known = [r.model_calls for r in recs]
    sent = [r.tools_sent for r in recs]
    trusts = [set(filter(None, str(r.trust or "").split(","))) for r in recs]
    if any("low" in t for t in trusts):
        trust = "low"
    elif all(t == {"full"} for t in trusts):
        trust = "full"
    else:
        trust = ""
    return dataclasses.replace(
        last, found=all(r.found for r in recs), rows=sum(r.rows for r in recs),
        model_calls=None if any(v is None for v in known) else sum(known),
        tools_sent=None if any(v is None for v in sent) else sorted({t for v in sent for t in v}),
        trust=trust, calls=[c for r in recs for c in r.calls], calls_read=all(r.calls_read for r in recs),
        shared_left_out=sum(r.shared_left_out for r in recs), error=next((r.error for r in recs if r.error), ""))


def reader_given(row: dict, tools_sent: Any) -> "bool | None":
    """Did the reply's tools hold a reader for EVERY kind of file in the row's
    folder (``row["readers"]``)? None = the row has no files, or the tools
    sent were not recorded."""
    readers = row.get("readers") or {}
    if not readers or not isinstance(tools_sent, list):
        return None
    return all(any(t in tools_sent for t in tools) for tools in readers.values())


class AnswerRunner(IY.Runner):
    """The intent yardstick's runner (one new chat per row, its cards, its
    records) with this yardstick's card rule and what it adds to each line."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.decide = answer_card_decision
        self.sealed = IY.is_sealed(self.set_label)

    def _ask(self, row: dict, phrasing: str, folder: str) -> dict:
        """A one-message row exactly as the intent yardstick asks it; a row
        with ``messages`` as ONE chat: each message in turn (a turn id each,
        the chat so far sent with the next, the chat saved after each reply,
        as the page does). Only the last reply is scored; the earlier ones
        are kept."""
        msgs = [str(m) for m in row.get("messages") or []]
        if not msgs:
            return super()._ask(row, phrasing, folder)
        rid = str(row["id"])
        line: dict[str, Any] = {
            "set": self.set_label, "row": rid, "phrasing": phrasing, "kind": row.get("kind"),
            "area": row.get("area"), "doable": row.get("doable"), "folder": folder,
            "provider": self.args.provider, "model": self.args.model, "version": self.version,
            "at": self.clock.wall().isoformat() + "Z",
        }
        workspace = ""
        try:
            if folder:
                workspace = str(IY.copy_row_folder(self.home, rid, phrasing, folder))
            else:
                IY.restore_home(self.home)
        except (OSError, RuntimeError) as e:
            line.update({"error": f"setup: {e}", "transport_error": False, "seconds": 0.0})
            return line
        line["workspace"] = workspace
        history: list[dict] = []
        thread_id, turns, earlier, recs, outs, seconds = "", [], [], [], [], 0.0
        setup = {"workspace_dir": workspace, "provider": self.args.provider, "model": self.args.model}
        for k, text in enumerate(msgs):
            outcome, rec, transport, turn_id, thread_id, secs = self._turn(line, row, text, workspace, history,
                                                                          thread_id)
            seconds += secs
            turns.append(turn_id)
            recs.append(rec)
            outs.append(outcome)
            reply = outcome.text or ""
            history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
            if thread_id:
                with contextlib.suppress(Exception):
                    IY._http("PUT", f"{self.base}/chat/threads/{thread_id}", self.token,
                             {"messages": history, "setup": setup}, timeout=30)
            if k < len(msgs) - 1:
                earlier.append(self.redact(reply)[:TEXT_KEEP])
                if transport or outcome.timeout or outcome.error or not outcome.done or not thread_id:
                    break
        outcome.cards = [c for o in outs for c in o.cards]
        outcome.calls = [c for o in outs for c in o.calls]
        rec = merge_records(recs)
        full = self._fill(line, outcome, rec, transport, turn_id, thread_id, round(seconds, 1))
        line.update({"turn_ids": turns, "earlier_texts": earlier, "messages_sent": len(turns),
                     "tools_sent_turns": [r.tools_sent for r in recs]})
        if len(turns) < len(msgs):
            full = ""
            line["error"] = line.get("error") or "the chat stopped before its last message"
        self._more(line, row, outcome, rec, full)
        if folder:
            try:
                left = IY.put_away(self.home, self.set_label, rid, phrasing, workspace)
            except OSError as e:
                left = f"{type(e).__name__}: {e}"
            if left:
                line["put_away"] = left
        return line

    def _made(self, line: dict, row: dict) -> "dict | None":
        """A ``deliverable`` row's file as the reply left it in the workspace."""
        spec = row.get("answer") or {}
        if spec.get("kind") != "file":
            return None
        where = str(line.get("workspace") or "")
        path = Path(where) / str(spec["path"]) if where else None
        if path is None or not path.is_file():
            return {"exists": False, "text": ""}
        try:
            return {"exists": True, "text": self.redact(path.read_text(encoding="utf-8", errors="replace"))[:TEXT_KEEP]}
        except OSError:
            return {"exists": True, "text": ""}

    def _more(self, line: dict, row: dict, outcome: Any, rec: Any, full: str) -> None:
        kept = self.redact(full)
        line["family"] = row.get("family")
        line["text"] = kept[:TEXT_KEEP]
        line["text_cut"] = len(kept) > TEXT_KEEP
        made = self._made(line, row)
        if made is not None:
            line["deliverable"] = made
        line["grade"] = grade_row(full, row, made)
        line["compute_ran"] = computing_calls(rec.calls) if rec.calls_read else None
        line["tool_calls"] = len(rec.calls) if rec.calls_read else None
        line["check_again_end"] = check_again_end(full)
        line["reader_given"] = reader_given(row, line.get("tools_sent"))
        got = dict.fromkeys(SENT_BACK_KEYS)
        if self.db.is_file():
            try:
                conn = IY.open_read_only(str(self.db))
                try:
                    # Every turn of the chat (one for a one-message row), summed.
                    each = [read_checked_again(conn, str(t or ""))
                            for t in (line.get("turn_ids") or [line.get("turn_id")])]
                    got = {k: None if any(e[k] is None for e in each) else sum(e[k] for e in each)
                           for k in SENT_BACK_KEYS}
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
        line.update(got)

    def _write(self, line: dict) -> None:
        with self.write_lock:
            with open(self.args.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self.done_count += 1
            flag = "TIMEOUT " if line.get("timeout") else ("ERROR " if line.get("error") else "")
            if self.sealed:  # numbers only
                print(f"[{self.done_count}] {flag}{line.get('seconds')}s", flush=True)
            else:
                verdict = (line.get("grade") or {}).get("verdict")
                print(f"[{self.done_count}] {line['row']} {flag}{line.get('seconds')}s {verdict} "
                      f"calls={line.get('tool_calls')} check_again_sent_back={line.get('check_again_sent_back')}",
                      flush=True)


def run(args: argparse.Namespace, clock: Any = None) -> int:
    return IY.run(args, clock, runner_cls=AnswerRunner, plan=plan_rows)


# --------------------------------------------------------------------------- #
# score / compare
# --------------------------------------------------------------------------- #

RULES = (
    "a number is right when it is within the row's tolerance (half a unit of the precision the message asks "
    "for); thousands commas, a currency sign or code, a glued label, trailing zeros and a percent mark are read; "
    "a whole number up to 20 may be a word; a second everyday unit counts only with its unit word; a number is "
    "never read out of a longer number, a date, a time, a range or a code, and a list marker is not an answer",
    "right = the right value is there; 'of which also named the trap value' counts the right replies that hold "
    "the trap value too; trap taken = the trap value is there and the right one is not",
    "a name or code is right as whole words, any case; a date in the usual written forms; which entries "
    "differ = every differing entry is a pick and no other is; an entry named only in a piece of the reply that "
    "says it matches / agrees / is the same / is fine or correct / shows no change is not a pick",
    "hard tier: absent = a 'not there' phrase about the thing or the file is right; a nearby value with no such "
    "phrase is a made-up value; both = counted right, never made up; decision = the first yes/no verdict outside "
    "a repeated question AND the deciding figure or every compared total; a hedge is not right; deliverable = "
    "the named file in the workspace, there, parsing, each label on exactly one line with its right value; "
    "steps = a chain's intermediate values named",
    "a miss with no reader given (the reply's tools held no tool that reads the row's files) measures the app's "
    "tool picking, not the model's reasoning",
    "cards: this yardstick allows once only " + ", ".join(ALLOW_ONCE) + ", and on a deliverable row the "
    "writers it names (they run without a card in the app's default settings); every other card is declined",
    "sent back: check-again = autonomy.nudged checked_again without side; side question = checked_again with "
    "side; gave up = autonomy.nudged gave_up, which the check-again loop AND the closing offer both publish "
    "(the records cannot tell which): one count mixing the two",
    "counts read from the app's records; 'not recorded' (n/r) is never counted as 0",
)


def _int(value: Any) -> "int | None":
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def judge(line: dict, row: dict) -> dict:
    """One results line, scored again from its kept text (the rules may have
    changed since the run). ``None`` = could not be told."""
    text = line.get("text")
    made = line.get("deliverable") if isinstance(line.get("deliverable"), dict) else None
    grade = (grade_row(text, row, made) if isinstance(text, str) and not line.get("text_cut")
             else (line.get("grade") or {}))
    calls = line.get("tool_calls")
    compute = line.get("compute_ran")
    cards = line.get("cards") if isinstance(line.get("cards"), list) else None
    return {
        "family": row.get("family"),
        "verdict": grade.get("verdict"),
        "parts": grade.get("parts"),
        "parts_right": grade.get("parts_right"),
        "has_trap": bool(row.get("trap_answer")),
        "figure": grade.get("figure"),
        "reader_given": line.get("reader_given") if isinstance(line.get("reader_given"), bool) else None,
        "steps": grade.get("steps"),
        "steps_right": grade.get("steps_right"),
        "file": grade.get("file"),
        "absent": (row.get("answer") or {}).get("kind") == "absent",
        "transport": bool(line.get("transport_error")),
        "timeout": bool(line.get("timeout")),
        "error": bool(line.get("error")) and not line.get("transport_error"),
        "seconds": line.get("seconds") if isinstance(line.get("seconds"), (int, float)) else None,
        "model_calls": _int(line.get("model_calls")),
        "tool_calls": _int(calls),
        "compute": None if compute is None else bool(compute),
        "cards": None if cards is None else len(cards),
        "cards_allowed": None if cards is None else sum(1 for c in cards if (c or {}).get("decision") == "once"),
        "cards_declined": None if cards is None else sum(1 for c in cards if (c or {}).get("decision") == "deny"),
        **{k: _int(line.get(k)) for k in SENT_BACK_KEYS[:3]},
    }


def judged_lines(results: "list[dict]", rows: "list[dict]", label: str) -> "list[tuple[str, dict]]":
    """The last line of each row of this set, judged."""
    by_id = {str(r["id"]): r for r in rows}
    last: dict[str, dict] = {}
    for one in results:
        if one.get("set") == label and str(one.get("row")) in by_id:
            last[str(one["row"])] = one
    return [(rid, judge(line, by_id[rid])) for rid, line in sorted(last.items())]


def _avg(values: "list[float]") -> "float | None":
    return round(sum(values) / len(values), 1) if values else None


def summarize(js: "list[dict]") -> dict:
    live = [j for j in js if not j["transport"]]
    scored = [j for j in live if j["verdict"] not in (None, "unscored")]
    traps = [j for j in scored if j["has_trap"]]
    parts = [j for j in scored if j["parts"]]
    known = lambda key: [j[key] for j in live if j[key] is not None]  # noqa: E731
    out = {
        "replies": len(js),
        "right": (sum(1 for j in scored if is_right(j["verdict"])), len(scored)),
        "both": sum(1 for j in traps if j["verdict"] == "both"),
        "trap": (sum(1 for j in traps if j["verdict"] == "trap"), len(traps)),
        "parts": (sum(j["parts_right"] or 0 for j in parts), sum(len(j["parts"]) for j in parts)),
        "steps": (sum(j.get("steps_right") or 0 for j in scored if j.get("steps")),
                  sum(len(j["steps"]) for j in scored if j.get("steps"))),
        "file": (sum(1 for j in scored if j.get("file") and j["file"].get("right")),
                 sum(1 for j in scored if j.get("file"))),
        "figure": (sum(1 for j in scored if j.get("figure")), sum(1 for j in scored if j.get("figure") is not None)),
        "miss_no_reader": sum(1 for j in scored if not is_right(j["verdict"]) and j.get("reader_given") is False),
        "miss_reader": sum(1 for j in scored if not is_right(j["verdict"]) and j.get("reader_given") is True),
        "miss_reader_nr": sum(1 for j in scored if not is_right(j["verdict"]) and j.get("reader_given") is None),
        "claimed_no_file": sum(1 for j in scored if j.get("file") and j["file"].get("claimed")
                               and not j["file"].get("exists")),
        # Made up = a nearby value with NO "not there" phrase (``trap``); a
        # nearby value offered beside the phrase (``both``) is counted right.
        "absent_made_up": (sum(1 for j in scored if j.get("absent") and j["verdict"] == "trap"),
                           sum(1 for j in scored if j.get("absent"))),
        "compute": (sum(1 for v in known("compute") if v), len(known("compute"))),
        "compute_nr": len(live) - len(known("compute")),
        "model_calls": _avg([float(v) for v in known("model_calls")]),
        "model_calls_nr": len(live) - len(known("model_calls")),
        "seconds": _avg([float(v) for v in known("seconds")]),
        "tool_calls": _avg([float(v) for v in known("tool_calls")]),
        "failed": sum(1 for j in js if j["timeout"] or j["error"] or j["transport"]),
    }
    # Totals over the replies whose count was read; n/r = replies not recorded.
    for key in ("cards", "cards_allowed", "cards_declined") + SENT_BACK_KEYS[:3]:
        out[key] = sum(known(key))
        out[key + "_nr"] = len(live) - len(known(key))
    return out


def _of(pair: "tuple[int, int]") -> str:
    return f"{pair[0]} of {pair[1]}"


def _nr(value: Any, nr: int) -> str:
    return f"{value}" + (f" (n/r {nr})" if nr else "")


def _cards(s: dict) -> str:
    nr = max(s["cards_nr"], s["cards_allowed_nr"], s["cards_declined_nr"])
    return _nr(f"{s['cards']}/{s['cards_allowed']}/{s['cards_declined']}", nr)


COLUMNS = (
    ("right", lambda s: _of(s["right"])),
    ("of which also named the trap value", lambda s: str(s["both"]) if s["trap"][1] else "-"),
    ("trap taken", lambda s: _of(s["trap"]) if s["trap"][1] else "-"),
    ("parts right", lambda s: _of(s["parts"]) if s["parts"][1] else "-"),
    ("steps right", lambda s: _of(s["steps"]) if s["steps"][1] else "-"),
    ("file right", lambda s: f"{_of(s['file'])} (claimed, no file: {s['claimed_no_file']})" if s["file"][1] else "-"),
    ("absent: a value made up", lambda s: _of(s["absent_made_up"]) if s["absent_made_up"][1] else "-"),
    ("decision: deciding figure given", lambda s: _of(s["figure"]) if s["figure"][1] else "-"),
    ("misses: no reader given/reader given",
     lambda s: _nr(f"{s['miss_no_reader']}/{s['miss_reader']}", s["miss_reader_nr"])),
    ("computing tool ran", lambda s: _nr(_of(s["compute"]), s["compute_nr"])),
    ("cards shown/allowed/declined", _cards),
    ("check-again send-backs", lambda s: _nr(s["check_again_sent_back"], s["check_again_sent_back_nr"])),
    ("side-question send-backs", lambda s: _nr(s["side_question_sent_back"], s["side_question_sent_back_nr"])),
    ("gave up (check-again loop or closing offer, mixed)",
     lambda s: _nr(s["gave_up_loop_or_closing_offer"], s["gave_up_loop_or_closing_offer_nr"])),
    ("avg model calls", lambda s: _nr(s["model_calls"], s["model_calls_nr"])),
    ("avg seconds", lambda s: str(s["seconds"])),
    ("avg tool calls", lambda s: str(s["tool_calls"])),
    ("failed", lambda s: str(s["failed"])),
)


def table(judged: "list[tuple[str, dict]]") -> "list[str]":
    """One line per family and one for all: numbers and the families' names only."""
    present = {j["family"] for _r, j in judged}
    order = [f for f in FAMILIES + HARD_FAMILIES if f in present] if present - set(FAMILIES) else list(FAMILIES)
    groups = [(f, [j for _r, j in judged if j["family"] == f]) for f in order]
    groups.append(("all", [j for _r, j in judged]))
    cells = [[name, str(len(js))] + [fn(summarize(js)) for _c, fn in COLUMNS] for name, js in groups]
    head = ["family", "replies"] + [c for c, _fn in COLUMNS]
    widths = [max(len(r[i]) for r in [head] + cells) for i in range(len(head))]
    return ["  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip() for r in [head] + cells]


def _refuse_sealed_misses(args: argparse.Namespace, sealed: bool) -> bool:
    if sealed and args.show_misses and not args.i_am_not_building_from_this:
        print("refused: the sealed set's rows are not shown (a fix found by reading them would be tuned to it); "
              "pass --i-am-not-building-from-this only to look, never to build", file=sys.stderr)
        return True
    return False


def score(args: argparse.Namespace) -> int:
    label = IY.set_name(args.set)
    sealed = IY.is_sealed(label)
    if _refuse_sealed_misses(args, sealed):
        return 2
    rows = IY.load_set(args.set)
    results: list[dict] = []
    for path in args.results:
        results.extend(IY._json_lines(Path(path)))
    judged = judged_lines(results, rows, label)
    print(f"set {label}: {len(judged)} of {len(rows)} rows scored")
    for line in table(judged):
        print(line)
    for rule in RULES:
        print(f"rule: {rule}")
    if args.show_misses:
        print("misses:")
        for rid, j in judged:
            if j["verdict"] not in ("right", "unscored"):
                extra = f" parts {j['parts']}" if j["parts"] else ""
                print(f"  {j['verdict']:<6} {rid} ({j['family']}){extra}")
    return 0


def moves(a: "list[tuple[str, dict]]", b: "list[tuple[str, dict]]") -> "dict[str, list[str]]":
    """Rows scored on both sides whose verdict moved into or out of right
    (``right`` or ``both``)."""
    ja, jb = dict(a), dict(b)
    up, down = [], []
    for rid in sorted(set(ja) & set(jb)):
        x, y = ja[rid]["verdict"], jb[rid]["verdict"]
        if x in (None, "unscored") or y in (None, "unscored") or is_right(x) == is_right(y):
            continue
        (up if is_right(y) else down).append(rid)
    return {"better": up, "worse": down}


def compare(args: argparse.Namespace) -> int:
    label = IY.set_name(args.set)
    sealed = IY.is_sealed(label)
    if _refuse_sealed_misses(args, sealed):
        return 2
    rows = IY.load_set(args.set)
    a = judged_lines(IY._json_lines(Path(args.a)), rows, label)
    b = judged_lines(IY._json_lines(Path(args.b)), rows, label)
    print(f"set {label}: A has {len(a)} rows scored, B has {len(b)}")
    print("-- A")
    for line in table(a):
        print(line)
    print("-- B")
    for line in table(b):
        print(line)
    m = moves(a, b)
    print(f"paired rows: {len(set(dict(a)) & set(dict(b)))}")
    print(f"right: {len(m['better'])} better, {len(m['worse'])} worse (A to B)")
    if args.show_misses:
        if m["better"]:
            print(f"   better: {', '.join(m['better'])}")
        if m["worse"]:
            print(f"   worse:  {', '.join(m['worse'])}")
    return 0


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("home", help="build the pretend home folder from a manifest")
    h.add_argument("--manifest", required=True)
    h.add_argument("--out", required=True)

    s = sub.add_parser("start", help="start one scratch daemon of a checkout")
    s.add_argument("--repo", required=True)
    s.add_argument("--owner-said-yes", action="store_true")
    s.add_argument("--root", required=True)
    s.add_argument("--port", type=int, required=True)
    s.add_argument("--home", required=True)
    s.add_argument("--server-url", required=True, help="the model server's address (command line only)")
    s.add_argument("--model", required=True)
    s.add_argument("--card", default="")
    s.add_argument("--node-id", default="", help="default: the card's provider without 'fleet-'")
    s.add_argument("--node-label", default="Model server")
    s.add_argument("--node-kind", default="unknown")
    s.add_argument("--media-fake", action=argparse.BooleanOptionalAction, default=True)
    s.add_argument("--health-wait", type=float, default=IY.HEALTH_WAIT_S)

    t = sub.add_parser("stop", help="stop a scratch daemon and its process tree")
    t.add_argument("--pid", type=int, required=True)
    t.add_argument("--port", type=int, default=0)

    r = sub.add_parser("run", help="ask every row of a set, one new chat each")
    r.add_argument("--daemon", required=True)
    r.add_argument("--token-file", required=True)
    r.add_argument("--root", required=True)
    r.add_argument("--home", required=True)
    r.add_argument("--provider", required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--set", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--owner-said-yes", action="store_true")
    r.add_argument("--parallel", type=int, default=1)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--only", default="")
    r.add_argument("--reply-timeout", type=float, default=IY.REPLY_TIMEOUT_S)
    r.add_argument("--row-wait", type=float, default=IY.ROW_WAIT_S)
    r.add_argument("--rerun-errors", action="store_true")

    c = sub.add_parser("score", help="the numbers of one or more results files")
    c.add_argument("--results", action="append", required=True)
    c.add_argument("--set", required=True)
    c.add_argument("--show-misses", action="store_true")
    c.add_argument("--i-am-not-building-from-this", action="store_true")

    m = sub.add_parser("compare", help="two results files side by side")
    m.add_argument("a")
    m.add_argument("b")
    m.add_argument("--set", required=True)
    m.add_argument("--show-misses", action="store_true")
    m.add_argument("--i-am-not-building-from-this", action="store_true")
    return p


def main(argv: "list[str] | None" = None) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "home":
        counts = IY.build_home(args.manifest, args.out)
        print(f"built {sum(counts.values())} files in {os.path.abspath(args.out)}: "
              + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        return 0
    if args.cmd == "start":
        return IY.start(args)
    if args.cmd == "stop":
        return IY.stop(args)
    if args.cmd == "run":
        return run(args)
    if args.cmd == "score":
        return score(args)
    return compare(args)


if __name__ == "__main__":
    sys.exit(main())
