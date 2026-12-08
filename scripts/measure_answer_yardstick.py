"""The answer yardstick, run LIVE: made-up everyday tasks with known right
answers sent to a scratch copy of the app on the owner's own keyless model
server; each reply's words are scored by fixed rules and what the reply did
is read from the app's own records. (It uses the owner's model server, so
``run`` needs their yes: ``--owner-said-yes``.)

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
        --server-url <SERVER> --model "<model>" --card <card.json>
    # 3. the replies (resumable: run it again to finish what is left)
    uv run python scripts/measure_answer_yardstick.py run --daemon http://127.0.0.1:8963 \\
        --token-file C:\\ijb\\...\\root\\token.txt --root C:\\ijb\\...\\root \\
        --home C:\\ijb\\...\\home\\Sam --provider fleet-<id> --model "<model>" \\
        --set tests/fixtures/answer_yardstick_v1/practice.json --out answers-practice.jsonl --owner-said-yes
    # 4. the numbers
    uv run python scripts/measure_answer_yardstick.py score --results answers-practice.jsonl --set <practice.json>
    uv run python scripts/measure_answer_yardstick.py compare a.jsonl b.jsonl --set <practice.json>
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
import importlib.util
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
#: Tools that compute (their registered names: ``documents/calculate_tool.py``,
#: ``tools/tool_script.py``, ``tools/runcode.py``, ``tools/repl_tool.py``,
#: ``documents/excel_tools.py``).
COMPUTE_TOOLS = ("calculate", "tool_script", "run_code", "repl", "excel_query", "excel_profile")
#: Tools that only read, allowed once if they ever ask (with ``capability_search.index.READS_ONLY``).
READ_TOOLS = ("read_file", "read_document", "excel_read", "list_files", "list_folder", "file_search")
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

#: A number: an optional minus glued to it, an optional currency sign,
#: digits (commas only as thousands groups of three), decimals, and an
#: optional percent mark. It is never read out of a longer run of digits,
#: a decimal, a comma group, or a date, time, range or code joined by
#: ``-``, ``/`` or ``:``.
_NUM_RX = re.compile(
    r"(?<![\w.,/:\-\u2212])(?P<sign>[-\u2212])?(?P<cur>[$\u20ac\u00a3])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?!\d|[.,/:\-]\d)(?P<pct>\s?(?:%|percent\b|per\s?cent\b))?",
    re.IGNORECASE,
)
_FALL_RX = re.compile(r"\b(?:down|drop|dropped|drops|fell|fall|falls|decrease|decreased|decreases|decline|"
                      r"declined|declines|lower|less|fewer|reduction|reduced|shrank|shrunk)\b", re.IGNORECASE)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september",
           "october", "november", "december")


@dataclass(frozen=True)
class Num:
    value: float  # its size; the sign is in ``negative``
    negative: bool
    percent: bool


def numbers_in(text: str) -> "list[Num]":
    out = []
    for m in _NUM_RX.finditer(str(text or "")):
        out.append(Num(float(m.group("num").replace(",", "")), bool(m.group("sign")), bool(m.group("pct"))))
    return out


def words(text: str) -> str:
    """Lower case, every run of characters that are not letters or digits one space, padded."""
    return " " + " ".join("".join(ch if ch.isalnum() else " " for ch in str(text or "").lower()).split()) + " "


def _number_hit(text: str, spec: dict) -> bool:
    want = float(spec["value"])
    tol = float(spec.get("tol") or 0) + 1e-9
    falls = bool(_FALL_RX.search(text))
    for n in numbers_in(text):
        if spec.get("percent") and not n.percent:
            continue
        if want < 0:
            if abs(n.value - abs(want)) <= tol and (n.negative or falls):
                return True
        elif not n.negative and abs(n.value - want) <= tol:
            return True
    return False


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


def set_named(text: str, spec: dict) -> "tuple[int, int]":
    """``(differing entries named, matching entries named)``."""
    w = words(text)
    return (sum(1 for x in spec.get("items") or [] if words(x) in w),
            sum(1 for x in spec.get("others") or [] if words(x) in w))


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
        return named == len(spec.get("items") or []) and extra <= len(spec.get("others") or []) // 2
    if kind == "sequence":
        return _sequence_hit(text, spec.get("items") or [])
    return False


def clean_reply(text: str) -> str:
    """The reply's own words: the check-again loop's "not finished" line under it is not part of the answer."""
    t = str(text or "")
    at = t.find(VERDICT_MARK)
    return t[:at] if at >= 0 else t


def grade_one(text: str, answer: "dict | None", trap: "dict | None" = None) -> str:
    """``right`` / ``wrong`` / ``trap`` (only the trap value is there) / ``both``
    (the right value AND the trap value are there: not right) / ``unscored``
    (the row has no answer to check)."""
    if not answer or answer.get("kind") == "none":
        return "unscored"
    right = hits(text, answer)
    taken = bool(trap) and hits(text, trap)
    if right and taken:
        return "both"
    if right:
        return "right"
    return "trap" if taken else "wrong"


def grade_row(text: str, row: dict) -> dict:
    """One reply, scored. A multi-part row is right only when every part is."""
    body = clean_reply(text)
    parts = row.get("parts")
    if parts:
        each = [grade_one(body, p.get("answer"), p.get("trap_answer")) for p in parts]
        good = sum(1 for v in each if v == "right")
        return {"verdict": "right" if good == len(each) else "wrong", "parts": each, "parts_right": good}
    out: dict[str, Any] = {"verdict": grade_one(body, row.get("answer"), row.get("trap_answer"))}
    ans = row.get("answer") or {}
    if ans.get("kind") == "set":
        out["named"], out["extra_named"] = set_named(body, ans)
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


def read_checked_again(conn: sqlite3.Connection, turn_id: str) -> dict:
    """How many times the check-again loop sent this reply back, from the
    ``autonomy.nudged`` events (``eventrecord``) that carry its turn id:
    ``sent_back`` (kind ``checked_again``, not the side question),
    ``sent_back_side`` (``side: true``), ``gave_up_nudges`` (kind ``gave_up``).
    None = not recorded: no turn id, the table could not be read, or an event
    of that kind with NO turn id fell inside this reply's turn (it cannot be
    told whose it was)."""
    none = {"sent_back": None, "sent_back_side": None, "gave_up_nudges": None, "sent_back_unattributed": None}
    if not turn_id:
        return none
    try:
        mine = conn.execute("SELECT payload_json FROM eventrecord WHERE type = 'autonomy.nudged' "
                            "AND payload_json LIKE ?", (f"%{turn_id}%",)).fetchall()
        turn = conn.execute("SELECT started_at, updated_at FROM chatturnrecord WHERE id = ?", (turn_id,)).fetchone()
        near: list = []
        if turn is not None:
            lo, hi = IY._dt(turn[0]), IY._dt(turn[1])
            if lo is not None and hi is not None:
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
        "sent_back": sum(1 for p in ours if p.get("kind") == CHECKED_AGAIN and not p.get("side")),
        "sent_back_side": sum(1 for p in ours if p.get("kind") == CHECKED_AGAIN and p.get("side")),
        "gave_up_nudges": sum(1 for p in ours if p.get("kind") == GAVE_UP),
        "sent_back_unattributed": loose,
    }
    if loose:
        out.update({"sent_back": None, "sent_back_side": None, "gave_up_nudges": None})
    return out


def answer_card_decision(row: dict, tool: str) -> str:
    """THE CARD RULE here: a card for a tool that computes or only reads is
    allowed ONCE (the tasks need nothing else); every other card is declined."""
    allowed = set(COMPUTE_TOOLS) | set(READ_TOOLS)
    try:
        from iron_jarvis.capability_search.index import READS_ONLY

        allowed |= set(READS_ONLY)
    except Exception:  # noqa: BLE001
        pass
    return "once" if str(tool) in allowed else "deny"


def plan_rows(rows: "list[dict]", *, only: "set[str] | None", limit: "int | None",
              done: "set[tuple[str, str]]") -> "list[tuple[dict, str]]":
    """What is left to ask: each row once, by its ``message``."""
    picked = [r for r in rows if not only or str(r["id"]) in only]
    if limit:
        picked = picked[:limit]
    return [(r, "message") for r in picked if (str(r["id"]), "message") not in done]


class AnswerRunner(IY.Runner):
    """The intent yardstick's runner (one new chat per row, its cards, its
    records) with this yardstick's card rule and what it adds to each line."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.decide = answer_card_decision
        self.sealed = IY.is_sealed(self.set_label)

    def _more(self, line: dict, row: dict, outcome: Any, rec: Any, full: str) -> None:
        kept = self.redact(full)
        line["family"] = row.get("family")
        line["text"] = kept[:TEXT_KEEP]
        line["text_cut"] = len(kept) > TEXT_KEEP
        line["grade"] = grade_row(full, row)
        line["compute_ran"] = computing_calls(rec.calls) if rec.calls_read else None
        line["tool_calls"] = len(rec.calls) if rec.calls_read else None
        line["check_again_end"] = check_again_end(full)
        got = dict.fromkeys(("sent_back", "sent_back_side", "gave_up_nudges", "sent_back_unattributed"))
        if self.db.is_file():
            try:
                conn = IY.open_read_only(str(self.db))
                try:
                    got = read_checked_again(conn, str(line.get("turn_id") or ""))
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
                      f"calls={line.get('tool_calls')} sent_back={line.get('sent_back')}", flush=True)


def run(args: argparse.Namespace, clock: Any = None) -> int:
    return IY.run(args, clock, runner_cls=AnswerRunner, plan=plan_rows)


# --------------------------------------------------------------------------- #
# score / compare
# --------------------------------------------------------------------------- #

RULES = (
    "a number is right when it is within the row's tolerance; thousands commas, a currency sign, trailing "
    "zeros and a percent mark are read; a number is never read out of a longer number, a date, a time or a code",
    "a row with a trap is 'both' (not right) when the reply holds the right value AND the trap value",
    "a name or code is right as whole words, any case; a date in the usual written forms",
    "counts read from the app's records; 'not recorded' is never counted as 0",
)


def judge(line: dict, row: dict) -> dict:
    """One results line, scored again from its kept text (the rules may have
    changed since the run). ``None`` = could not be told."""
    text = line.get("text")
    grade = grade_row(text, row) if isinstance(text, str) and not line.get("text_cut") else (line.get("grade") or {})
    calls = line.get("tool_calls")
    compute = line.get("compute_ran")
    return {
        "family": row.get("family"),
        "verdict": grade.get("verdict"),
        "parts": grade.get("parts"),
        "parts_right": grade.get("parts_right"),
        "has_trap": bool(row.get("trap_answer")),
        "transport": bool(line.get("transport_error")),
        "timeout": bool(line.get("timeout")),
        "error": bool(line.get("error")) and not line.get("transport_error"),
        "seconds": line.get("seconds") if isinstance(line.get("seconds"), (int, float)) else None,
        "model_calls": line.get("model_calls") if isinstance(line.get("model_calls"), int) else None,
        "tool_calls": calls if isinstance(calls, int) else None,
        "compute": None if compute is None else bool(compute),
        "sent_back": line.get("sent_back") if isinstance(line.get("sent_back"), int) else None,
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
    return {
        "replies": len(js),
        "right": (sum(1 for j in scored if j["verdict"] == "right"), len(scored)),
        "trap": (sum(1 for j in traps if j["verdict"] == "trap"), len(traps)),
        "both": (sum(1 for j in traps if j["verdict"] == "both"), len(traps)),
        "parts": (sum(j["parts_right"] or 0 for j in parts), sum(len(j["parts"]) for j in parts)),
        "compute": (sum(1 for v in known("compute") if v), len(known("compute"))),
        "compute_nr": len(live) - len(known("compute")),
        "sent_back": (sum(1 for v in known("sent_back") if v), len(known("sent_back"))),
        "sent_back_nr": len(live) - len(known("sent_back")),
        "model_calls": _avg([float(v) for v in known("model_calls")]),
        "model_calls_nr": len(live) - len(known("model_calls")),
        "seconds": _avg([float(v) for v in known("seconds")]),
        "tool_calls": _avg([float(v) for v in known("tool_calls")]),
        "failed": sum(1 for j in js if j["timeout"] or j["error"] or j["transport"]),
    }


def _of(pair: "tuple[int, int]") -> str:
    return f"{pair[0]} of {pair[1]}"


def _nr(value: Any, nr: int) -> str:
    return f"{value}" + (f" (n/r {nr})" if nr else "")


COLUMNS = (
    ("right", lambda s: _of(s["right"])),
    ("trap taken", lambda s: _of(s["trap"]) if s["trap"][1] else "-"),
    ("both", lambda s: _of(s["both"]) if s["both"][1] else "-"),
    ("parts right", lambda s: _of(s["parts"]) if s["parts"][1] else "-"),
    ("computing tool ran", lambda s: _nr(_of(s["compute"]), s["compute_nr"])),
    ("sent back", lambda s: _nr(_of(s["sent_back"]), s["sent_back_nr"])),
    ("avg model calls", lambda s: _nr(s["model_calls"], s["model_calls_nr"])),
    ("avg seconds", lambda s: str(s["seconds"])),
    ("avg tool calls", lambda s: str(s["tool_calls"])),
    ("failed", lambda s: str(s["failed"])),
)


def table(judged: "list[tuple[str, dict]]") -> "list[str]":
    """One line per family and one for all: numbers and the families' names only."""
    groups = [(f, [j for _r, j in judged if j["family"] == f]) for f in FAMILIES]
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
    """Rows scored on both sides whose verdict moved into or out of ``right``."""
    ja, jb = dict(a), dict(b)
    up, down = [], []
    for rid in sorted(set(ja) & set(jb)):
        x, y = ja[rid]["verdict"], jb[rid]["verdict"]
        if x in (None, "unscored") or y in (None, "unscored") or (x == "right") == (y == "right"):
            continue
        (up if y == "right" else down).append(rid)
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
