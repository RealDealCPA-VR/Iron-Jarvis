"""THE BOARD'S CODING VIEW (24-a; R3.6 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``,
idea 24 of ``docs/next-leaps/06-coding-proof-council-board-landing.md``,
choices D-24.1 and D-24.2 as the master plan settled them).

The board you already have (the Board view of Agent runs) gets a second
view, Coding: every piece of coding work is ONE card in one of five lanes,
worked out here from Iron Jarvis's OWN records, never a tool's words:

* **Queued** — a night task waiting on Tonight's list. (A Build › Code
  message waiting behind a running reply, or a reply waiting for a free
  place, belongs to a running reply: that card is Working.)
* **Working** — a reply running (Chat › Code or Build › Code), a night task
  running, Iron Jarvis running a folder's tests after a reply, or fixing a
  pull request's checks.
* **Needs you** — a question or card open, an account limit card (or a wait
  armed on the account's reset), a night task that ended failed or needing
  you while its turn is still the session's newest work, and work whose
  newest check failed or whose newest reply did not finish (failed, stopped
  at its limit, points of the request still open), checks that still fail
  after the fix loop, and attempts of which none finished.
* **Ready to review** — changes not merged yet whose newest check passed or
  that had no check (the card says which), an open pull request whose checks
  pass, attempts waiting for the user to keep one.
* **Merged** — merged into its branch (``merged_at``, never one an Undo
  reversed), committed in the folder by the user, an attempt kept and
  merged, or its pull request merged on GitHub; shown
  :data:`MERGED_SHOWN_DAYS` days.

24-c (R5.16): a coding tool the user runs in a Build TERMINAL (Claude Code,
Codex, any tool the Launch catalog names) is a card too, from the terminal's
own ``agent_state`` (``terminals/agent_state.classify``) through
:func:`terminal_facts` and the same :func:`lane_of`: working is Working,
blocked (a question on screen) and an account limit on screen are Needs you,
and a state Iron Jarvis cannot read is Working with "Can't tell what it is
doing." — never Ready to review or Merged (an unknown state does not prove the
work ended). Quiet at its prompt, it is on the board only while 22-d's paced
folder read (``terminals/folder_check.row_for``) says its folder changed
(Ready to review, "Check this folder" on the card) or 22-d's check of it
stands (failed: Needs you). A plain shell, a closed or sign-in terminal, a
tool back at its shell's prompt (whatever its last screen above reads), a
terminal reopened by a restart until a tool is named again, a terminal a
set-up press opened (a model download, an installer, a Sign in:
``routes/terminals.set_up_press``) until Resume or the Launch menu names a
tool there, a chat with a model (:data:`NOT_CODING_TOOLS`: Ollama, llm), and
Creative Studio's terminal are no card; a paired phone never sees one
(:func:`terminal_source`). A tool is known to have exited ONLY by the shell's
prompt on the last line: a long command run after it keeps the card
("Can't tell") until the prompt is back. A terminal holding a Build › Code
session's conversation (Build › Code's own rule, ``hosted.service.held_row``:
the terminal Open in terminal started for it, or its tool running that
conversation; resumed by hand, a tool other than Claude Code holds it only
while the id is in the terminal's recent output, and Claude Code not at
all) is no card of its own: it is that SESSION's live state, folded
into the session's card (:func:`_fold_terminal`), which then opens the
terminal, carries "Check this folder" and offers no Merge until the tool
exits. Every terminal holding it is folded ("Continue on the next account"
opens a second one on the same conversation): :func:`_lead_terminal`.

A session that changed nothing and is not working is not on the board (it
stays in its own list). Night task, session, pull request and attempts are
ONE card per piece of work: a started night task is its session's card, a
pull request is a chip on its session's card (its own card only while its
session is archived), and attempts (and Build › Code helpers) nest under
their session through the ``parents`` map the board's team layout reads.

The records read: the coding sessions (Chat › Code's ``ChatThreadRecord``
rows, columns only; a candidate's transcript is read once per change, cached
by its ``updated_at``), Build › Code's rows and live state, Tonight's list,
the folder's coding record (``harness/scoreboard`` — which replies changed
files, Iron Jarvis's check of each, and whether the user kept or threw them
away) and the pull-request watch. Each kind is bounded at
:data:`MAX_PER_KIND`. :func:`lane_of` is the ONE pure rule; :func:`cards` is
BLOCKING (the route and the chat tool run it off the event loop).

Words name no engine part: "Merged", never landed or green; "Ready to
review"; a check's words are its own record's.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlmodel import col, select

from ..core.db import session_scope

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# lanes, words and bounds
# --------------------------------------------------------------------------- #

QUEUED = "queued"
WORKING = "working"
NEEDS_YOU = "needs_you"
READY = "ready"
MERGED = "merged"
#: The lanes, left to right.
LANES: tuple[str, ...] = (QUEUED, WORKING, NEEDS_YOU, READY, MERGED)
#: The lanes' names (VOCABULARY.md: Board, Ready to review, Merged; the rest
#: are the one status table's words).
LANE_WORDS: dict[str, str] = {
    QUEUED: "Queued", WORKING: "Working", NEEDS_YOU: "Needs you", READY: "Ready to review", MERGED: "Merged",
}

KIND_CODE = "code"  # a Chat › Code session
KIND_TOOL = "tool"  # a Build › Code session
KIND_NIGHT = "night"  # a night task with no session of its own (queued, or its session is gone)
KIND_PR = "pr"  # a pull request whose session is archived
KIND_ATTEMPT = "attempt"  # one attempt of several, nested under its session
KIND_TERMINAL = "terminal"  # 24-c: a coding tool in a Build terminal

#: Each kind of record is read at most this many rows (newest first).
MAX_PER_KIND = 200
#: How long a merged card stays in Merged.
MERGED_SHOWN_DAYS = 14
#: Transcripts kept read (thread id -> (updated_at, facts)).
_CACHE_MAX = 400

PR_PASSING = "passing"
PR_FAILING = "failing"
PR_WAITING = "waiting"
PR_FIXING = "fixing"

TOOL_JARVIS = "jarvis"

# The words a card says about why it is where it is.
W_ASKING = "Waiting for your answer."
W_RUNNING = "Working on a reply."
W_NIGHT_RUNNING = "Running as a night task."
W_CHECKING = "Iron Jarvis is running the folder's tests."
W_FIXING = "Iron Jarvis is fixing its pull request's checks."
W_QUEUED = "Queued for tonight."
W_QUEUED_NOW = "Starts as soon as there is room."
W_LIMIT = "Its account reached a limit."
W_NIGHT_FAILED = "The night task failed."
W_NIGHT_NEEDS = "The night task needs you."
W_REPLY_FAILED = "Its last reply failed."
W_AT_LIMIT = "Its last reply stopped at its limit."
W_TESTS_FAILED = "Its tests failed."
W_PR_FAILING = "Its pull request's checks still fail."
W_NO_ATTEMPT = "None of its attempts finished."
W_CHOOSE = "Its attempts are ready: keep the one you want."
W_PASSED = "Its tests passed. Not merged yet."
W_UNCHECKED = "Not merged yet. No tests ran for it."
W_PR_PASSING = "Its pull request's checks pass."
W_PR_OPEN = "Its pull request is open."
W_MERGED_INTO = "Merged into {into}."
W_COMMITTED = "Committed in your folder."
W_PR_MERGED = "Its pull request was merged."
W_ATTEMPT_MERGED = "An attempt was kept and merged."
# 24-c: a coding tool in a Build terminal.
W_CANT_TELL = "Can't tell what it is doing."
W_TERM_UNCHECKED = "Its folder changed. No tests ran for it."
W_TERM_PASSED = "Its tests passed. The changes are in your folder."
#: Chat's words when a paired phone asks: terminals are the PC's only
#: (``phone/allowed.TERMINALS_PC_ONLY``), so none is listed.
TERMINALS_ON_PC_WORDS = "Coding tools in Build terminals are not listed here: terminals open on your PC only."

CHECK_PASSED_WORDS = "Its tests passed."
CHECK_FAILED_WORDS = "Its tests failed."


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def count_words(ran: Any, passed: Any) -> str:
    """"14 of 14 passed" from a check's own counts; "" when it has none (a
    count is never guessed). Pure."""
    if not isinstance(ran, int) or isinstance(ran, bool) or ran <= 0:
        return ""
    if not isinstance(passed, int) or isinstance(passed, bool) or passed < 0:
        return ""
    return f"{min(passed, ran)} of {ran} passed"


# --------------------------------------------------------------------------- #
# the ONE rule
# --------------------------------------------------------------------------- #


def _aware(moment: Any) -> "datetime | None":
    if isinstance(moment, str) and moment.strip():
        try:
            moment = datetime.fromisoformat(moment.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(moment, datetime):
        return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _iso(moment: Any) -> str:
    m = _aware(moment)
    return m.isoformat().replace("+00:00", "Z") if m is not None else ""


def lane_of(f: dict[str, Any], now: "datetime | None" = None) -> str:
    """The lane of one piece of work from its facts, "" when it is not on the
    board. Pure; a missing fact reads as no.

    ``f``: ``asking`` (a question or card open), ``running``, ``checking``
    (the folder's tests run after a reply), ``fixing`` (a pull request's
    checks being fixed), ``queued``, ``limit`` (an account limit card),
    ``night_needs`` (a night task ended failed or needing you, not settled
    since and not carried on from in its session), ``not_done`` (the newest reply says the work is not done: its
    words), ``check`` ("passed" | "failed" | ""), ``attempts`` ({finished,
    total} of an undecided attempts card, or None), ``unsettled`` (changes
    not merged and not thrown away), ``pr_open``, ``pr_checks`` and
    ``merged_at`` (an ISO time, "" when not merged)."""
    if f.get("asking"):
        return NEEDS_YOU
    if f.get("running") or f.get("checking") or f.get("fixing"):
        return WORKING
    if f.get("queued"):
        return QUEUED
    if f.get("limit") or f.get("night_needs"):
        return NEEDS_YOU
    attempts = f.get("attempts") if isinstance(f.get("attempts"), dict) else None
    if f.get("unsettled") or f.get("pr_open") or attempts is not None:
        if f.get("not_done") or f.get("check") == "failed" or f.get("pr_checks") == PR_FAILING:
            return NEEDS_YOU
        if attempts is not None and not attempts.get("finished"):
            return NEEDS_YOU
        return READY
    merged = _aware(f.get("merged_at"))
    if merged is not None:
        moment = _aware(now) or datetime.now(timezone.utc)
        if moment - merged <= timedelta(days=MERGED_SHOWN_DAYS):
            return MERGED
    return ""


def why_of(f: dict[str, Any], lane: str) -> str:
    """Why a card is in its lane, in words (the first that holds, in the
    order :func:`lane_of` decides). Pure."""
    if lane == NEEDS_YOU:
        if f.get("asking"):
            return W_ASKING
        if f.get("limit"):
            return W_LIMIT
        if f.get("night_needs"):
            return str(f["night_needs"])
        if f.get("not_done"):
            return str(f["not_done"])
        if f.get("check") == "failed":
            return W_TESTS_FAILED
        if f.get("pr_checks") == PR_FAILING:
            return W_PR_FAILING
        return W_NO_ATTEMPT
    if lane == WORKING:
        if f.get("running") and not f.get("cant_tell"):
            return W_NIGHT_RUNNING if f.get("night") else W_RUNNING
        if f.get("checking"):
            return W_CHECKING
        if f.get("cant_tell"):
            # 24-c: a terminal Iron Jarvis cannot read is said to be so.
            return W_CANT_TELL
        return W_FIXING
    if lane == QUEUED:
        return W_QUEUED_NOW if f.get("start_now") else W_QUEUED
    if lane == READY:
        if f.get("terminal"):
            # 24-c: a terminal's coding tool works in the folder itself.
            return W_TERM_PASSED if f.get("check") == "passed" else W_TERM_UNCHECKED
        if isinstance(f.get("attempts"), dict):
            return W_CHOOSE
        if f.get("unsettled"):
            return W_PASSED if f.get("check") == "passed" else W_UNCHECKED
        return W_PR_PASSING if f.get("pr_checks") == PR_PASSING else W_PR_OPEN
    if lane == MERGED:
        return str(f.get("merged_words") or W_MERGED_INTO.format(into="its branch"))
    return ""


#: 24-c: the ``agent_state`` values that read as quiet at the tool's own
#: prompt (``terminals/folder_check.QUIET``).
TERMINAL_QUIET = ("idle", "done")


def terminal_facts(state: Any, *, limit: bool = False, check: "dict[str, Any] | None" = None) -> dict[str, Any]:
    """:func:`lane_of`'s facts for a coding tool in a Build terminal (24-c),
    from its ``agent_state`` (``working`` | ``blocked`` | ``idle`` | ``done``
    | ``unknown``), whether its account's limit is on screen, and 22-d's
    view of its folder (``terminals/folder_check.row_for``: ``offer``, or
    ``state`` checking | ask | done with ``tests``). Pure.

    * blocked is ``asking`` (Needs you); working is ``running`` (Working);
    * ANY other state than the four readable ones is ``running`` with
      ``cant_tell`` (Working, "Can't tell what it is doing."): it never
      reaches Ready to review or Merged, whatever the folder's check says;
    * a limit on screen is ``limit`` (Needs you); a tool that visibly asks
      or works stays so (``lane_of`` reads ``asking`` and ``running`` first),
      and a state that cannot be read is the limit's, not "Can't tell";
    * 22-d's check running is ``checking`` (Working);
    * quiet at its prompt, the folder changed (the offer), or a check's
      question or line standing is ``unsettled`` with that check's verdict
      (failed: Needs you; else Ready to review)."""
    st = str(getattr(state, "value", state) or "")
    c = check if isinstance(check, dict) else {}
    cstate = str(c.get("state") or "")
    blocked = st == "blocked"
    working = st == "working"
    quiet = st in TERMINAL_QUIET
    cant_tell = not (blocked or working or quiet)
    on_screen = bool(limit)
    tests = str(c.get("tests") or "") if cstate == "done" else ""
    return {
        "terminal": True,
        "asking": blocked,
        "limit": on_screen,
        "running": working or (cant_tell and not on_screen),
        "cant_tell": cant_tell and not on_screen,
        "checking": cstate == "checking",
        "unsettled": quiet and (c.get("offer") is True or cstate in ("ask", "done")),
        "check": tests if tests in ("passed", "failed") else "",
    }


# --------------------------------------------------------------------------- #
# the newest reply of a Chat › Code session (read once per change)
# --------------------------------------------------------------------------- #

_CACHE: "OrderedDict[str, tuple[str, dict[str, Any]]]" = OrderedDict()
_CACHE_LOCK = threading.Lock()


def line_facts(messages: Iterable[Any]) -> dict[str, Any]:
    """What a Chat › Code transcript's newest replies say for the board: the
    newest reply's ending (``not_done`` words), the newest reply
    WITH a finish record's check (``check``, the same reading as the night
    shift's: ``night.finish_tests`` / ``finish_needs_you``), and an undecided
    attempts card (``attempts``: {finished, total, items}), and the newest
    reply's ``turn``. Pure."""
    from .attempts import LINE_KEY, card_reading, saved_card
    from .finish import saved_record
    from .night import (
        NOT_FINISHED_WORDS, finish_loop_unfinished, finish_tests, finish_unmet, unmet_words,
    )

    lines = [m for m in messages if isinstance(m, dict) and m.get("role") == "assistant"]
    out: dict[str, Any] = {"not_done": "", "check": "", "attempts": None, "merged": None, "turn": ""}
    if not lines:
        return out
    newest = lines[-1]
    out["turn"] = str(newest.get("turnId") or "")
    if str(newest.get("error") or "").strip():
        out["not_done"] = W_REPLY_FAILED
    elif isinstance(newest.get("stepLimit"), dict) or newest.get("capMet"):
        out["not_done"] = W_AT_LIMIT
    work = next((m for m in reversed(lines)
                 if isinstance(m.get(LINE_KEY), dict) or saved_record(m.get("finish")) is not None), None)
    if work is None:
        return out
    card = saved_card(work.get(LINE_KEY)) if isinstance(work.get(LINE_KEY), dict) else None
    if card is not None:
        reading = card_reading(card) or {}
        if card.get("kept") and (card.get("merge_commit") or card.get("merged_into")):
            out["merged"] = {"at": str(card.get("kept_at") or ""), "into": str(card.get("merged_into") or "")}
        elif not card.get("kept") and not card.get("discarded_at"):
            items = [i for i in reading.get("items") or [] if isinstance(i, dict)]
            out["attempts"] = {
                "finished": sum(1 for i in items if i.get("finished")), "total": len(items),
                "items": [{"id": str(i.get("id") or ""), "label": str(i.get("label") or ""),
                           "finished": bool(i.get("finished")), "ended": str(i.get("ended") or "")}
                          for i in items if i.get("id")],
            }
        return out
    fin = saved_record(work.get("finish")) or {}
    tests = finish_tests(fin)
    out["check"] = tests
    if not out["not_done"]:
        unmet = finish_unmet(fin)
        if tests == "failed":
            out["not_done"] = W_TESTS_FAILED
        elif unmet:
            out["not_done"] = unmet_words(unmet)
        elif finish_loop_unfinished(fin):
            out["not_done"] = NOT_FINISHED_WORDS
    return out


def _chat_line_facts(engine: Any, wanted: dict[str, str]) -> dict[str, dict[str, Any]]:
    """:func:`line_facts` of each thread in ``wanted`` ({id: updated_at}),
    read from its transcript only when it changed since the last read.
    BLOCKING."""
    from ..core.models import ChatThreadRecord

    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    with _CACHE_LOCK:
        for tid, stamp in wanted.items():
            hit = _CACHE.get(tid)
            if hit is not None and hit[0] == stamp:
                _CACHE.move_to_end(tid)
                out[tid] = hit[1]
            else:
                missing.append(tid)
    if not missing:
        return out
    from .sessions import _messages

    T = ChatThreadRecord
    read: dict[str, dict[str, Any]] = {}
    for start in range(0, len(missing), 50):
        chunk = missing[start:start + 50]
        with session_scope(engine) as db:
            for tid, raw in db.exec(select(T.id, T.messages_json).where(col(T.id).in_(chunk))):
                try:
                    read[str(tid)] = line_facts(_messages(type("Row", (), {"messages_json": raw})()))
                except Exception:  # noqa: BLE001 — one odd transcript never empties the board
                    log.debug("the board could not read session %s", tid, exc_info=True)
                    read[str(tid)] = line_facts([])
    with _CACHE_LOCK:
        for tid, facts in read.items():
            _CACHE[tid] = (wanted.get(tid, ""), facts)
            _CACHE.move_to_end(tid)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    out.update(read)
    return out


def forget_cache() -> None:
    """Tests: read every transcript again."""
    with _CACHE_LOCK:
        _CACHE.clear()


# --------------------------------------------------------------------------- #
# a Build › Code check's counts (this process only; the record keeps the verdict)
# --------------------------------------------------------------------------- #

_COUNTS: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_COUNTS_LOCK = threading.Lock()
_LISTENING = False


def _remember_check(sid: str, turn_id: str, record: dict[str, Any], folder: str) -> None:
    """``hosted/proof.after_reply``'s listener: the counts of a session's
    newest finished check, for the card's "14 of 14 passed". Memory only."""
    rec = record if isinstance(record, dict) else {}
    with _COUNTS_LOCK:
        _COUNTS[str(sid)] = {"turn": str(turn_id), "tests": rec.get("tests"), "ran": rec.get("ran"),
                             "passed": rec.get("passed")}
        _COUNTS.move_to_end(str(sid))
        while len(_COUNTS) > _CACHE_MAX:
            _COUNTS.popitem(last=False)


def install() -> None:
    """Listen to Build › Code's checks (once per process)."""
    global _LISTENING
    if _LISTENING:
        return
    from ..hosted import proof as PROOF

    _LISTENING = True
    PROOF.after_reply(_remember_check)


def _counts_of(sid: str, turn_id: str) -> str:
    with _COUNTS_LOCK:
        got = _COUNTS.get(str(sid))
    if not got or got.get("turn") != str(turn_id):
        return ""
    return count_words(got.get("ran"), got.get("passed"))


# --------------------------------------------------------------------------- #
# reading the records (BLOCKING)
# --------------------------------------------------------------------------- #


def _outcomes(engine: Any, session_ids: list[str]) -> dict[str, list[Any]]:
    """The coding record's rows of each session (never the nightly test's),
    oldest first."""
    from .scoreboard import SOURCE_REPLAY, CodingOutcome

    out: dict[str, list[Any]] = {}
    if not session_ids:
        return out
    C = CodingOutcome
    for start in range(0, len(session_ids), 200):
        chunk = session_ids[start:start + 200]
        try:
            with session_scope(engine) as db:
                rows = db.exec(
                    select(C.session_id, C.ref, C.unit, C.checked, C.verdict, C.how, C.decided_at, C.created_at)
                    .where(col(C.session_id).in_(chunk), C.source != SOURCE_REPLAY)
                    .order_by(C.created_at)  # type: ignore[arg-type]
                ).all()
        except Exception:  # noqa: BLE001 — no record table yet: nothing on record
            log.debug("the board could not read the coding record", exc_info=True)
            return out
        for r in rows:
            out.setdefault(str(r[0]), []).append(r)
    return out


def _record_facts(rows: list[Any], *, branch: bool) -> dict[str, Any]:
    """What a session's coding-record rows say: ``undecided`` replies, the
    newest reply's ``check`` and turn, and when the user's own commit kept
    its work in the folder (``committed_at``, a session with no branch of its
    own: the work is then in the user's branch)."""
    from .scoreboard import HOW_COMMITTED, HOW_MERGED, HOW_PULL_REQUEST, KEPT, UNIT_ATTEMPT

    replies = [r for r in rows if r[2] != UNIT_ATTEMPT]
    undecided = sum(1 for r in replies if not r[4])
    newest = replies[-1] if replies else None
    out: dict[str, Any] = {
        "changed": bool(replies), "undecided": undecided,
        "check": str(newest[3] or "") if newest is not None else "",
        "turn": str(newest[1]).split(":", 1)[1] if newest is not None and ":" in str(newest[1]) else "",
        "committed_at": "", "branch_kept": False,
    }
    kept = [r for r in replies if r[4] == KEPT]
    if branch:
        # Commit / Open a pull request on a session's OWN branch keep the work
        # on that branch: it is not merged until its branch is.
        out["branch_kept"] = any(r[5] in (HOW_COMMITTED, HOW_PULL_REQUEST) for r in kept)
    else:
        done = [r for r in kept if r[5] in (HOW_COMMITTED, HOW_MERGED)]
        if done:
            out["committed_at"] = _iso(max((r[6] for r in done if r[6] is not None), default=None))
    return out


def _ci_rows(engine: Any) -> dict[str, Any]:
    from .ci_fix import CiWatchRecord

    try:
        with session_scope(engine) as db:
            rows = db.exec(select(CiWatchRecord).order_by(CiWatchRecord.updated_at.desc())  # type: ignore[union-attr]
                           .limit(MAX_PER_KIND)).all()
            for r in rows:
                db.expunge(r)
    except Exception:  # noqa: BLE001 — no watch table yet: no pull requests watched
        return {}
    return {str(r.thread_id): r for r in rows}


def _ci_facts(rec: Any) -> dict[str, Any]:
    """A watched pull request: open or not, its checks in one word, and
    whether GitHub merged it."""
    from . import ci_fix as CI

    state = str(getattr(rec, "state", "") or "")
    url = str(getattr(rec, "pr_url", "") or "")
    if state == CI.CLOSED:
        merged = str(getattr(rec, "comments_done", "") or "") == "merged"
        return {"url": url, "open": False, "checks": "", "merged_at": _iso(rec.updated_at) if merged else ""}
    checks = {
        CI.WATCHING: PR_WAITING, CI.FIX_DUE: PR_FIXING, CI.FIXING: PR_FIXING, CI.REVIEWING: PR_FIXING,
        CI.PASSING: PR_PASSING, CI.GAVE_UP: PR_FAILING, CI.ASKING: PR_FAILING, CI.HELD: PR_FAILING,
    }.get(state, "")
    return {"url": url, "number": str(getattr(rec, "pr_number", "") or ""), "open": bool(url),
            "checks": checks, "merged_at": ""}


def _first_line(text: str, cap: int = 120) -> str:
    from .night_morning import masked

    line = next((ln.strip() for ln in str(text or "").splitlines() if ln.strip()), "")
    return masked(line[:cap])


def _merged_words(into: str) -> str:
    return W_MERGED_INTO.format(into=into or "its branch")


def _pr_chip(url: str, number: str, checks: str) -> "dict[str, Any] | None":
    if not url:
        return None
    return {"url": url, "number": str(number or ""), "checks": checks}


# --------------------------------------------------------------------------- #
# H-1: Local only work, as chat's reader tells it (25-c review)
# --------------------------------------------------------------------------- #

#: What chat's ``coding_board`` says after the cards it named only as Local
#: only work (a turn that may not hear it: ``records_build.
#: _withhold_local_only``). Their names are on the board itself.
LOCAL_ONLY_SEE = ("Names of Local only work stay on this PC: they are on the board itself "
                  "(Agent runs › Board › Coding).")
#: A Local only card's why when the board's why is not one of its own fixed
#: words (a night task's notes, a reply's own words).
LOCAL_ONLY_WHY = "Why stays on this PC."
#: The board's own fixed words for why a card is where it is: they name no
#: work, so a Local only card keeps them.
_FIXED_WHY = frozenset({
    W_ASKING, W_RUNNING, W_NIGHT_RUNNING, W_CHECKING, W_FIXING, W_QUEUED, W_QUEUED_NOW, W_LIMIT,
    W_NIGHT_FAILED, W_NIGHT_NEEDS, W_REPLY_FAILED, W_AT_LIMIT, W_TESTS_FAILED, W_PR_FAILING, W_NO_ATTEMPT,
    W_CHOOSE, W_PASSED, W_UNCHECKED, W_PR_PASSING, W_PR_OPEN, W_COMMITTED, W_PR_MERGED, W_ATTEMPT_MERGED,
    W_CANT_TELL, W_TERM_UNCHECKED, W_TERM_PASSED,
})


def _task_local_only(task: Any) -> bool:
    """A night task queued inside Local only work (its own mark, or its
    morning's: ``records_merge._step_local_only`` reads the same two)."""
    if not isinstance(task, dict):
        return False
    morning = task.get("morning") if isinstance(task.get("morning"), dict) else {}
    return task.get("local_only") is True or morning.get("local_only") is True


#: How far back :func:`local_only_tasks` follows a task queued again from
#: another (``from_card`` "night:<id>").
_AGAIN_DEPTH = 5


def _named_sessions(task: dict[str, Any]) -> set[str]:
    """The Chat › Code sessions a night task names: its own (``thread_id``),
    the one it carries on (``continue_thread``) and the one whose board card
    it was queued from (``from_card`` "code:<id>", the only link a task
    that starts a new session has before it runs). Pure."""
    kind, _, rest = str(task.get("from_card") or "").partition(":")
    named = {str(task.get("thread_id") or ""), str(task.get("continue_thread") or ""),
             rest if kind == "code" else ""}
    return {t for t in named if t}


#: How many links :func:`local_only_held` follows from what it was asked: a
#: session to the night tasks that ran in it, a task to the sessions it names
#: and to the task it was queued again from. It covers :data:`_AGAIN_DEPTH`
#: tasks back and the sessions they name.
_LINK_DEPTH = 2 * _AGAIN_DEPTH
#: How many ids one ``IN (…)`` read holds (SQLite's own limit is far above).
_IDS_PER_READ = 300


def _ran_in(task: dict[str, Any]) -> set[str]:
    """The Chat › Code sessions a night task ran in or carries on
    (``thread_id``, ``continue_thread``): the work of those sessions is the
    task's work. Pure."""
    return {s for s in (str(task.get("thread_id") or ""), str(task.get("continue_thread") or "")) if s}


def _again_of(task: dict[str, Any]) -> str:
    """The night task this one was queued again from (``from_card``
    "night:<id>"), or "". Pure."""
    kind, _, rest = str(task.get("from_card") or "").partition(":")
    return rest if kind == "night" and rest else ""


def _reading(engine: Any, db: Any) -> Any:
    """The caller's own transaction (``db``) or a new one."""
    import contextlib

    return contextlib.nullcontext(db) if db is not None else session_scope(engine)


def _held_closure(engine: Any, sessions: "set[str]", listed: "list[dict[str, Any]]",
                  db: Any = None) -> "tuple[set[str], set[str]]":
    """:func:`local_only_held`'s reads and its fixed point. ``db``: read in
    the caller's transaction (``night.forget_tasks``). Raises when the
    records cannot be read (the caller fails closed). BLOCKING."""
    from ..core.models import ChatThreadRecord
    from ..providers.egress import setup_local_only_or_unread
    from . import night as N

    known: dict[str, dict[str, Any]] = {}
    for t in listed:
        tid = str(t.get("id") or "")
        if tid and tid not in known:
            known[tid] = t
    setups: dict[str, Any] = {}
    read_s: set[str] = set()
    asked_t: set[str] = set(known)
    want_s = set(sessions) | {s for t in listed for s in _named_sessions(t)}
    want_t = {_again_of(t) for t in listed} - {""}
    R, T = N.NightTaskRecord, ChatThreadRecord
    for _ in range(_LINK_DEPTH + 1):
        want_s, want_t = want_s - read_s, want_t - asked_t
        if not want_s and not want_t:
            break
        read_s |= want_s
        asked_t |= want_t
        found: list[Any] = []
        with _reading(engine, db) as rdb:
            ids = sorted(want_s)
            for i in range(0, len(ids), _IDS_PER_READ):
                chunk = ids[i:i + _IDS_PER_READ]
                for sid, raw in rdb.exec(select(T.id, T.setup_json).where(col(T.id).in_(chunk))).all():
                    setups[str(sid)] = raw
                found += rdb.exec(select(R).where(col(R.thread_id).in_(chunk) | col(R.continue_thread).in_(chunk))).all()
            ids = sorted(want_t)
            for i in range(0, len(ids), _IDS_PER_READ):
                found += rdb.exec(select(R).where(col(R.id).in_(ids[i:i + _IDS_PER_READ]))).all()
            fresh = [N.view(r) for r in found]
        want_s, want_t = set(), set()
        for t in fresh:
            tid = str(t.get("id") or "")
            if not tid or tid in known:
                continue
            known[tid] = t
            asked_t.add(tid)
            want_s |= _named_sessions(t)
            if _again_of(t):
                want_t.add(_again_of(t))
    # 25-c review 12: the marks kept apart from the rows (``night.
    # LocalOnlyWorkRecord``): a session where Local only work ran, and a
    # night task that held it, after its row or the session's row is gone.
    keys = sorted({f"session:{s}" for s in read_s} | {f"task:{t}" for t in asked_t})
    marked: set[str] = set()
    Mk = N.LocalOnlyWorkRecord
    with _reading(engine, db) as rdb:
        for i in range(0, len(keys), _IDS_PER_READ):
            marked |= {str(k) for k in rdb.exec(select(Mk.id).where(col(Mk.id).in_(keys[i:i + _IDS_PER_READ]))).all()}
    private_s = {s for s, raw in setups.items() if setup_local_only_or_unread(raw)}
    private_s |= {k.partition(":")[2] for k in marked if k.startswith("session:")}
    private_t = {tid for tid, t in known.items() if _task_local_only(t)}
    private_t |= {k.partition(":")[2] for k in marked if k.startswith("task:")}
    changed = True
    while changed:
        changed = False
        for tid, t in known.items():
            if tid not in private_t and (_named_sessions(t) & private_s or _again_of(t) in private_t):
                private_t.add(tid)
                changed = True
        for tid in list(private_t):
            grown = _ran_in(known.get(tid, {})) - private_s
            if grown:
                private_s |= grown
                changed = True
    held = {str(t.get("id") or "") for t in listed
            if str(t.get("id") or "") in private_t or _task_local_only(t)
            or _named_sessions(t) & private_s or _again_of(t) in private_t}
    return private_s & set(sessions), held


def local_only_held(engine: Any, sessions: "Iterable[Any]",
                    tasks: "Iterable[Any]" = (), *, db: Any = None) -> "tuple[set[str], set[str]]":
    """THE ONE judgement of which Chat › Code sessions and night tasks hold
    Local only work (H-1; reviews 9 and 11 of 25-c), read straight from the
    records, never from the board's newest rows: ``(the ids of ``sessions``
    that hold it, the ids of the night tasks in ``tasks`` that hold it)``.

    * A session holds it when its setup says Local only or cannot be read
      (H-17), OR a night task that ran in it or carries it on
      (:func:`_ran_in`: ``thread_id``, ``continue_thread``) holds it: a
      session where a task queued from a Local only card ran, before that
      task carried the mark or before its card's session was made Local only.
    * A night task holds it by its own mark or its morning's
      (:func:`_task_local_only`), by a session it names (:func:`_named_sessions`:
      its own, the one it carries on, the one whose card it was queued from)
      that holds it, or by the task it was queued again from.

    * Review 12: a session or a task whose mark is kept apart from the rows
      (``night.LocalOnlyWorkRecord``) holds it: a night task that held it
      leaves that mark, and the mark of every session it ran in, when it
      starts in a session and when its row leaves the store
      (``night.forget_tasks``: Remove, the prune, a door's drop); a session
      that held it leaves its own mark when it is deleted
      (``routes.chat.delete_thread``). So the judgement outlives the rows.

    Links are followed at most :data:`_LINK_DEPTH` from what was asked. A
    session that is gone and left no mark says nothing (a task's own mark
    decides, as ``records_merge._step_local_only``). ``db``: read in the
    caller's transaction. FAILS CLOSED: when the records cannot be read,
    every session and every task asked counts. BLOCKING."""
    asked = {str(s) for s in sessions if s}
    listed = [t for t in tasks if isinstance(t, dict)]
    if not asked and not listed:
        return set(), set()
    try:
        return _held_closure(engine, asked, listed, db=db)
    except Exception:  # noqa: BLE001 — unsure: everything asked kept home (fail closed)
        log.warning("which coding work holds Local only work could not be read", exc_info=True)
        return asked, {str(t.get("id") or "") for t in listed}


def local_only_sessions(engine: Any, sessions: "Iterable[Any]") -> set[str]:
    """The ids of the Chat › Code ``sessions`` that hold Local only work
    (:func:`local_only_held`, THE one judgement). FAILS CLOSED. BLOCKING."""
    return local_only_held(engine, sessions)[0]


def session_holds_local_only(engine: Any, row: Any) -> bool:
    """Does this ONE Chat › Code session (its row) hold Local only work? Its
    own setup as read here (Local only or unreadable, H-17), or
    :func:`local_only_sessions`. Every door that names a session's work to a
    turn that may leave this PC asks this (review 11 of 25-c). FAILS CLOSED.
    BLOCKING."""
    try:
        from ..providers.egress import setup_local_only_or_unread

        if setup_local_only_or_unread(getattr(row, "setup_json", None)):
            return True
        sid = str(getattr(row, "id", "") or "")
        return bool(sid) and sid in local_only_sessions(engine, [sid])
    except Exception:  # noqa: BLE001 — unsure: keep it home
        return True


def local_only_tasks(engine: Any, tasks: "Iterable[Any]") -> set[str]:
    """The ids of the night tasks in ``tasks`` that hold Local only work
    (H-1, review 9 of 25-c; :func:`local_only_held`, THE one judgement):
    queued inside it (:func:`_task_local_only`: its own mark or its
    morning's), OR a Chat › Code session it names holds it (its setup Local
    only or unreadable, H-17, or a night task that ran in it holds it), read
    straight from the records; a task queued again from another holds what
    that one held. Work queued from a Local only session's card before its
    task carried the mark is so kept home. A session that is gone says
    nothing (the task's own mark decides). FAILS CLOSED: when the records
    cannot be read, every task counts. BLOCKING."""
    return local_only_held(engine, (), tasks)[1]


def local_only_rows(engine: Any, rows: "Iterable[Any]") -> list[dict[str, Any]]:
    """A night summary's rows (each names its task by ``id``), each marked
    ``local_only`` when it was, or when its task holds Local only work NOW
    (:func:`local_only_tasks`, its task read again; a row whose task is gone
    is judged by its own session). FAILS CLOSED: a row that cannot be read
    is marked. BLOCKING."""
    from . import night as N

    out = [dict(r) for r in rows if isinstance(r, dict)]
    try:
        seen: list[dict[str, Any]] = []
        for r in out:
            rid = str(r.get("id") or "")
            task = (N.get_task(engine, rid) if rid else None) or {}
            seen.append({**task, "id": rid, "thread_id": str(task.get("thread_id") or r.get("thread_id") or "")})
        private = local_only_tasks(engine, seen)
    except Exception:  # noqa: BLE001 — unsure: kept home
        log.warning("the night's rows could not be read for Local only work", exc_info=True)
        private = {str(r.get("id") or "") for r in out}
    for r in out:
        if str(r.get("id") or "") in private:
            r["local_only"] = True
    return out


def told(card: dict[str, Any], *, hide: bool = False) -> dict[str, Any]:
    """ONE card as chat's ``coding_board`` tells it, in its words and its
    data: ``{id, lane, title, folder, folder_name, why, check}``. With
    ``hide`` (a turn that may not hear Local only work), a card marked
    ``local_only`` (:func:`cards`) is ``night_morning.LOCAL_ONLY_TITLE`` with
    its id, lane and check only: no title, branch, folder or folder name,
    and a why only from the board's own fixed words (:data:`LOCAL_ONLY_WHY`
    else; a merge's "Merged into its branch."). The card on the screen is
    not this: it shows the card whole. Pure."""
    keep = {"id": card.get("id"), "lane": card.get("lane"), "title": card.get("title"),
            "folder": card.get("folder"), "folder_name": card.get("folder_name"), "why": card.get("why"),
            "check": card.get("check")}
    if not (hide and card.get("local_only")):
        return keep
    from .night_morning import LOCAL_ONLY_TITLE

    why = str(card.get("why") or "")
    if why not in _FIXED_WHY:
        why = W_MERGED_INTO.format(into="its branch") if why.startswith("Merged into ") else LOCAL_ONLY_WHY
    return {**keep, "title": LOCAL_ONLY_TITLE, "folder": "", "folder_name": "", "why": why, "local_only": True}


# --------------------------------------------------------------------------- #
# 24-c: coding tools in Build terminals (BLOCKING)
# --------------------------------------------------------------------------- #

#: The keys of 22-d's side line a terminal's card carries (``folder_check._view``).
_TERM_CHECK_KEYS = ("state", "offer", "line", "detail", "command", "tests", "at")
#: The mark ``routes/creative.studio_start`` puts on Creative Studio's own
#: terminal (the CLI it drives there). Studio's work is media, not code, and
#: the Coding view holds coding work only: such a terminal is no card.
STUDIO_MARK = "_studio_cli"
#: The Launch catalog's programs that chat with a model and are not coding
#: tools (``terminals/ai_clis.AI_CLIS``: ``ollama run``, Datasette's
#: ``llm``). A terminal running one is no card, whether the Launch menu,
#: Resume or a set-up job named it. Every other catalog entry is a coding
#: tool; ``tests/test_board_terminals_v1.py`` holds the catalog sorted into
#: the two, so a new entry is decided, not let in by default.
NOT_CODING_TOOLS = frozenset({"ollama", "llm"})


def terminal_source(platform: Any, scope: Any = None) -> "tuple[Any, bool]":
    """THE one place the board's readers (``GET /board/coding`` and chat's
    ``coding_board``) get the Build terminals: ``(manager, hidden)``. A read
    from a paired phone (the request's scope, else the work's context) gets
    none and ``hidden`` True: terminals open on the PC only
    (``phone/allowed.TERMINALS_PC_ONLY``). A mark that cannot be read reads
    as a phone (``phone/context.from_phone``: fails closed). Never raises."""
    try:
        from ..phone import context as PC

        phone = bool(PC.from_phone(scope))
    except Exception:  # noqa: BLE001 — cannot tell: no terminal is shown
        phone = True
    if phone:
        return None, True
    return getattr(platform, "terminals", None), False


def _terminal_read(s: Any, labels: dict[str, str]) -> "dict[str, Any] | None":
    """What the board reads of one Build terminal: None when it is no coding
    work (each guard below), else ``{facts, cli, name, check}`` — the coding
    tool runs there (not back at the shell's prompt). BLOCKING (22-d's paced
    git read)."""
    from ..terminals import folder_check as FC

    if not bool(getattr(s, "alive", False)):
        return None  # closed: nothing runs there
    if getattr(s, "signin_for", None):
        return None  # a terminal opened to sign an account in, not coding work
    if getattr(s, STUDIO_MARK, None):
        return None  # Creative Studio's own terminal: media, not code
    if getattr(s, "setup_job", None):
        # Opened by a set-up press (``routes/terminals.set_up_press``): a
        # model download, an installer, a Sign in. Set-up, not coding work.
        return None
    if getattr(s, "restored", False) and not getattr(s, "agent_cli", None):
        # Reopened by a restart: the tool that ran here ended with the old
        # Iron Jarvis, and its last screen (still on the terminal) can read
        # as a question or as work. A card again once Resume or Launch names
        # a tool (``agent_cli``).
        return None
    act = s.activity()
    cli = str(getattr(act, "cli", None) or "")
    if not cli:
        return None  # a plain shell
    if cli in NOT_CODING_TOOLS:
        return None  # a chat with a model, not a coding tool
    # Back at the shell's OWN prompt (the reading Build's "Open in Code view"
    # uses): the tool exited, whatever its last screen above still reads.
    from ..hosted.service import pane_exited

    if pane_exited(s):
        return None
    state = str(getattr(getattr(act, "state", None), "value", "") or "")
    # 22-d's offer and line, by its own paced read (never a check started).
    check = FC.row_for(s, act)
    limit_info = getattr(s, "limit_info", None)
    limit = bool(limit_info()) if callable(limit_info) else False
    facts = terminal_facts(state, limit=limit, check=check)
    return {"facts": facts, "cli": cli, "name": labels.get(cli) or cli, "check": check}


def _term_check(check: Any) -> "dict[str, Any] | None":
    """22-d's side line as a card carries it (``term_check``)."""
    return {k: check[k] for k in _TERM_CHECK_KEYS if k in check} if isinstance(check, dict) else None


def _terminal_card(s: Any, read: dict[str, Any], moment: datetime) -> "dict[str, Any] | None":
    """One terminal's card from its reading (:func:`_terminal_read`), or None
    when it is in no lane. Pure."""
    facts = read["facts"]
    lane = lane_of(facts, moment)
    if not lane:
        return None
    name = str(read["name"])
    tid = str(getattr(s, "id", "") or "")
    return {
        "id": f"{KIND_TERMINAL}:{tid}", "kind": KIND_TERMINAL, "lane": lane,
        "title": _first_line(str(getattr(s, "pane_name", "") or "")) or name,
        "tool": str(read["cli"]), "tool_name": name, "folder": str(getattr(s, "cwd", "") or ""), "branch": "",
        "pr": None,
        # The check's own line rides in ``term_check`` (the card shows it whole).
        "check": "", "why": why_of(facts, lane), "at": _iso(getattr(s, "created_at", None)),
        "terminal_id": tid, "term_check": _term_check(read["check"]),
        **acts_of(KIND_TERMINAL, lane),
    }


def _terminal_readings(terminals: Any) -> "tuple[list[tuple[Any, dict[str, Any]]], bool]":
    """``[(terminal, reading)]`` of the Build terminals where a coding tool
    runs, newest terminal first, at most :data:`MAX_PER_KIND` terminals read
    (``truncated`` when more are open). One terminal that cannot be read is
    left out, never the board. BLOCKING."""
    try:
        sessions = list(terminals.sessions())
    except Exception:  # noqa: BLE001 — no terminals to read
        log.debug("the board could not list the terminals", exc_info=True)
        return [], False
    from ..terminals.ai_clis import AI_CLIS

    labels = {str(c.get("id") or ""): str(c.get("label") or "") for c in AI_CLIS}
    sessions.sort(key=lambda s: _iso(getattr(s, "created_at", None)), reverse=True)
    truncated = len(sessions) > MAX_PER_KIND
    out: list[tuple[Any, dict[str, Any]]] = []
    for s in sessions[:MAX_PER_KIND]:
        try:
            read = _terminal_read(s, labels)
        except Exception:  # noqa: BLE001 — one odd terminal never empties the board
            log.debug("the board could not read a terminal", exc_info=True)
            continue
        if read is not None:
            out.append((s, read))
    return out, truncated


def _held_rows(readings: "list[tuple[Any, dict[str, Any]]]", rows: list[Any]) -> "dict[str, list[tuple[Any, dict[str, Any]]]]":
    """``{Build › Code session id: [(terminal, reading), …]}``, newest
    terminal first: EVERY terminal with its coding tool running that holds a
    session's conversation, by Build › Code's own rule
    (``hosted.service.held_row``: the row Open in terminal started it for
    first, else the row whose conversation it runs). Each terminal holds at
    most one session; a session can be held by several (review 5: "Continue
    on the next account" opens a second terminal on the same conversation
    and leaves the first as it is, and Build › Code's own rule holds the
    session through both)."""
    if not readings or not rows:
        return {}
    from ..hosted.service import held_row

    out: dict[str, list[tuple[Any, dict[str, Any]]]] = {}
    for s, read in readings:
        r = held_row(s, rows)
        if r is not None:
            out.setdefault(str(r.id), []).append((s, read))
    return out


def _lead_rank(tf: dict[str, Any]) -> int:
    """Which holding terminal's state decides a session's card, in the order
    :func:`lane_of` and :func:`why_of` read the facts: asking, working,
    22-d's check running, "Can't tell", a limit on screen, its folder
    changed, then the rest."""
    if tf.get("asking"):
        return 0
    if tf.get("running") and not tf.get("cant_tell"):
        return 1
    if tf.get("checking"):
        return 2
    if tf.get("cant_tell"):
        return 3
    if tf.get("limit"):
        return 4
    if tf.get("unsettled"):
        return 5
    return 6


def _lead_terminal(holds: "list[tuple[Any, dict[str, Any]]]") -> "tuple[Any, dict[str, Any], dict[str, Any]]":
    """24-c review 5: ``(lead terminal, its reading, the facts of all)`` for
    the terminals holding ONE session (newest first, :func:`_held_rows`).
    The lead is the one whose state decides the card (:func:`_lead_rank`;
    the newest among equals): the card opens it, Answer answers there and
    its "Check this folder" rides on the card. The facts are every
    terminal's: any asking, any working, any check running, any limit on
    screen, "Can't tell" only while none visibly works; the folder's state
    (changed, a check standing) is the lead's, the terminal whose line the
    card carries. Pure."""
    i = min(range(len(holds)), key=lambda k: (_lead_rank(holds[k][1]["facts"]), k))
    lead, read = holds[i]
    tfs = [h[1]["facts"] for h in holds]
    works = any(f.get("running") and not f.get("cant_tell") for f in tfs)
    own = read["facts"]
    facts = {
        "terminal": True,
        "asking": any(f.get("asking") for f in tfs),
        "running": any(f.get("running") for f in tfs),
        "cant_tell": any(f.get("cant_tell") for f in tfs) and not works,
        "checking": any(f.get("checking") for f in tfs),
        "limit": any(f.get("limit") for f in tfs),
        "unsettled": bool(own.get("unsettled")),
        "check": str(own.get("check") or "") if own.get("unsettled") else "",
    }
    return lead, read, facts


def _fold_terminal(facts: dict[str, Any], tf: dict[str, Any], *, running: bool, in_picked: bool = True) -> None:
    """24-c: a Build › Code session whose conversation a Build terminal holds
    takes that terminal's live state into its OWN facts (ONE card per piece
    of work): its tool working, unreadable ("Can't tell"), at a limit or
    22-d's check running; and, quiet at its prompt, its folder changed or
    22-d's check standing (that check is the folder's newest). Its tool
    asking is folded before (:func:`cards` reads it before a council
    attempt is left off). ``running``: Build › Code's own reply runs (then it
    is no "Can't tell"). ``in_picked``: the terminal works in the folder the
    user picked (``session_git.checkout_of``); a session on its own branch
    works in its copy, so its changes are NOT in the user's folder and its
    card keeps the session's own words ("Not merged yet. …"). In place."""
    facts["running"] = bool(facts.get("running") or tf.get("running"))
    facts["cant_tell"] = bool(tf.get("cant_tell")) and not running
    facts["checking"] = bool(facts.get("checking") or tf.get("checking"))
    facts["limit"] = bool(facts.get("limit") or tf.get("limit"))
    if tf.get("unsettled"):
        if not facts.get("unsettled") and in_picked:
            facts["terminal"] = True  # the terminal's folder words: "… in your folder."
        facts["unsettled"] = True
        if tf.get("check"):
            facts["check"] = tf["check"]


def cards(engine: Any, svc: Any = None, *, folder: str = "", project_id: str = "",
          states: "dict[str, dict[str, bool]] | None" = None, now: "datetime | None" = None,
          turns: "dict[str, str] | None" = None, terminals: Any = None) -> dict[str, Any]:
    """The Coding view: ``{cards, parents, counts, truncated}``. Each card:
    ``{id, kind, lane, title, tool, folder, folder_name, branch, pr, check,
    why, at, thread_id | session_id | task_id}``; ``parents`` maps a nested
    card (an attempt, a Build › Code helper) to its session's card.
    ``folder`` / ``project_id`` keep only that folder's (or project's)
    cards. ``states``: the turn registry's ``thread_states()`` (the route
    passes it); ``svc``: the running Build › Code service, for its live
    state. BLOCKING.

    24-b: each card also says what can be done from it (:func:`acts_of`):
    ``tonight`` (a drop on Queued queues it), ``merge`` (a drop from Ready to
    review on Merged opens its merge card) and ``stop`` (``night`` | ``turn``
    | ``tool`` | ""), with ``turn_id`` for a running Chat › Code reply
    (``turns``: ``{thread id: running turn id}``, the route passes it).

    24-c: ``terminals`` (the app's ``TerminalManager``, from
    :func:`terminal_source`) adds a card for each coding tool in a Build
    terminal: ``kind`` "terminal", ``terminal_id``, ``tool`` (the CLI's id)
    and ``tool_name``, and ``term_check`` (22-d's offer or line) — except
    each terminal holding a Build › Code session's conversation, which is
    that session's card instead (its lane from the holding terminals' live
    state, with the lead terminal's ``terminal_id`` and ``term_check``, and
    ``merge`` False).

    H-1 (25-c review): a Chat › Code session's card, its attempts, its pull
    request's card and a night task's card carry ``local_only`` (its setup
    says Local only or cannot be read, or its night task holds Local only
    work by :func:`local_only_tasks`: its mark or a session it names); chat's
    reader tells such a card by :func:`told`."""
    from ..core.models import BUILD_SURFACE, ChatThreadRecord
    from . import branches as B
    from . import night as N
    from .landing import merge_reversed
    from .sessions import NEW_SESSION_TITLE, _setup, checkout_of, folder_key, folder_names, is_folderless

    moment = _aware(now) or datetime.now(timezone.utc)
    states = states or {}
    truncated = False
    pieces: list[dict[str, Any]] = []
    parents: dict[str, str] = {}

    # ---- Chat › Code sessions (columns only) and Tonight's list ----------
    T = ChatThreadRecord
    with session_scope(engine) as db:
        stmt = (select(T.id, T.title, T.updated_at, T.archived_at, T.setup_json)
                .where(T.surface == BUILD_SURFACE)
                .order_by(T.updated_at.desc())  # type: ignore[attr-defined]
                .limit(MAX_PER_KIND + 1))
        chat_rows = list(db.exec(stmt))
    # Next leaps 23-c: a council's HOST (hidden: its council is shown in the
    # Build › Code session it was asked from) is no card of its own.
    from .council_hosts import is_hidden

    chat_rows = [r for r in chat_rows if not is_hidden(r[4] or "")]
    if len(chat_rows) > MAX_PER_KIND:
        truncated, chat_rows = True, chat_rows[:MAX_PER_KIND]
    try:
        tasks = N.list_tasks(engine, now=moment)
    except Exception:  # noqa: BLE001 — no night table yet: nothing queued
        tasks = []
    if len(tasks) > MAX_PER_KIND:
        truncated, tasks = True, tasks[:MAX_PER_KIND]
    # H-1 (25-c reviews 9 and 11): THE one judgement (:func:`local_only_held`)
    # of the Chat › Code sessions that hold Local only work (a setup Local
    # only or unreadable, or a night task that ran in it holds it) and of the
    # night tasks that do (their own mark, or a session they name), read
    # past the newest rows above. Each card of that work carries
    # ``local_only``.
    private_threads, private_tasks = local_only_held(engine, [str(r[0]) for r in chat_rows], tasks)
    night_by_thread: dict[str, dict[str, Any]] = {}
    for t in tasks:
        # 24-b: a task queued from the board that carries on a session is that
        # session's card from the moment it is queued (ONE card per piece of
        # work), before its turn names the session.
        tid = str(t.get("thread_id") or t.get("continue_thread") or "")
        if tid and tid not in night_by_thread:  # newest-shown first: running, queued, newest ended
            night_by_thread[tid] = t
    # 24-b review: the board cards a queued or running night task was made
    # from (a Build › Code card's new task never names its session).
    cards_on_list = {str(t.get("from_card") or "") for t in tasks
                     if t.get("from_card") and str(t.get("state") or "") in (N.QUEUED, N.RUNNING)}
    ci = _ci_rows(engine)

    # ---- Build › Code sessions -------------------------------------------
    hosted_rows: list[Any] = []
    try:
        from ..hosted import store as HSTORE

        hosted_rows = HSTORE.list_rows(engine)
    except Exception:  # noqa: BLE001 — no Build › Code table yet
        log.debug("the board could not read Build › Code's sessions", exc_info=True)
    if len(hosted_rows) > MAX_PER_KIND:
        truncated, hosted_rows = True, hosted_rows[:MAX_PER_KIND]

    record = _outcomes(engine, [str(r[0]) for r in chat_rows] + [str(r.id) for r in hosted_rows])

    # A Chat › Code session's transcript is read only when it could be on
    # the board: it changed files, it has a pull request, or it is a night
    # task's session.
    wanted: dict[str, str] = {}
    for tid, _title, updated, _archived, setup_raw in chat_rows:
        tid = str(tid)
        if tid in record or tid in night_by_thread or tid in ci or '"pr_url"' in str(setup_raw or ""):
            wanted[tid] = _iso(updated)
    lines = _chat_line_facts(engine, wanted) if wanted else {}

    seen_threads: set[str] = set()
    for tid, title, updated, archived, setup_raw in chat_rows:
        tid = str(tid)
        row = type("Row", (), {"id": tid, "setup_json": setup_raw})()
        setup = _setup(row)
        git = B.facts_of(setup)
        task = night_by_thread.get(tid)
        watch = ci.get(tid)
        if archived is not None:
            # An archived session is off the board; its open pull request is
            # its own card (below).
            continue
        seen_threads.add(tid)
        st = states.get(tid) or {}
        rec = _record_facts(record.get(tid, []), branch=bool(git))
        lf = lines.get(tid) or {}
        pr = _ci_facts(watch) if watch is not None else None
        if pr is None and git and git.get("pr_url"):
            pr = {"url": git.get("pr_url", ""), "number": git.get("pr_number", ""), "open": True, "checks": "",
                  "merged_at": ""}
        merged_at, merged_words = "", ""
        reversed_ = bool(git) and merge_reversed(git)
        if git and git.get("merged_at") and not reversed_:
            merged_at, merged_words = git["merged_at"], _merged_words(git.get("merged_into", ""))
        elif isinstance(lf.get("merged"), dict) and lf["merged"].get("at"):
            merged_at, merged_words = lf["merged"]["at"], W_ATTEMPT_MERGED
        elif pr is not None and pr.get("merged_at"):
            merged_at, merged_words = pr["merged_at"], W_PR_MERGED
        elif rec["committed_at"]:
            merged_at, merged_words = rec["committed_at"], W_COMMITTED
        thrown = bool(git) and bool(git.get("removed_at"))
        unsettled = not thrown and not merged_at and (rec["undecided"] > 0 or rec["branch_kept"])
        if merged_at and rec["undecided"] > 0 and not thrown:
            # New work after the merge: it is the card's work now.
            unsettled, merged_at = True, ""
        night_state = str((task or {}).get("state") or "")
        night_needs = ""
        # A night task's ending is the card's story only while its turn is the
        # session's newest work: once the user carried on in that session (a
        # newer reply, on record or in the transcript), the newer work decides.
        night_turn = str((task or {}).get("turn_id") or "")
        carried_on = bool(night_turn) and any(
            t and t != night_turn for t in (str(rec.get("turn") or ""), str(lf.get("turn") or "")))
        if not night_turn and str((task or {}).get("continue_thread") or "") == tid:
            # 24-b: a carry-on that ended before its turn started (refused in
            # words): the session's own work after it decides.
            ended = _aware((task or {}).get("ended_at"))
            carried_on = ended is not None and (_aware(updated) or ended) > ended
        if night_state in (N.FAILED, N.NEEDS_YOU) and not merged_at and not thrown and not carried_on:
            from .night_morning import summary_row

            needs = summary_row(task or {}).get("needs") or []
            night_needs = str(needs[0]) if needs else (W_NIGHT_FAILED if night_state == N.FAILED else W_NIGHT_NEEDS)
        facts = {
            "asking": bool(st.get("waiting")),
            "running": bool(st.get("running")) or night_state == N.RUNNING,
            "night": bool(task),
            "fixing": bool(pr and pr.get("open") and pr.get("checks") == PR_FIXING),
            "queued": night_state == N.QUEUED,
            "start_now": bool((task or {}).get("start_now")),
            # The limit card stays on the session until an account serves its
            # next turn (``routes/build``): while it is there, the user is next.
            "limit": isinstance(setup.get("account_limit"), dict) or isinstance(setup.get("account_wait"), dict),
            "night_needs": night_needs,
            "not_done": str(lf.get("not_done") or "") if unsettled else "",
            "check": str(lf.get("check") or rec["check"] or ""),
            "attempts": lf.get("attempts") if isinstance(lf.get("attempts"), dict) else None,
            "unsettled": unsettled,
            "pr_open": bool(pr and pr.get("open") and not merged_at),
            "pr_checks": str((pr or {}).get("checks") or ""),
            "merged_at": merged_at,
            "merged_words": merged_words,
        }
        lane = lane_of(facts, moment)
        if not lane:
            continue
        shown = "" if is_folderless(row) else checkout_of(row)
        card = {
            "id": f"{KIND_CODE}:{tid}", "kind": KIND_CODE, "lane": lane,
            "title": _first_line(title or "") or NEW_SESSION_TITLE,
            "tool": TOOL_JARVIS, "folder": shown, "branch": (git or {}).get("branch", ""),
            "pr": _pr_chip(str((pr or {}).get("url") or ""), str((pr or {}).get("number") or ""),
                           facts["pr_checks"]) if facts["pr_open"] else None,
            "check": CHECK_PASSED_WORDS if facts["check"] == "passed"
            else CHECK_FAILED_WORDS if facts["check"] == "failed" else "",
            "why": why_of(facts, lane), "at": _iso(updated), "thread_id": tid,
            "night": bool(task),
            # H-1: its setup says Local only (or cannot be read), or a night
            # task that ran in it holds Local only work (:func:`local_only_held`).
            "local_only": tid in private_threads,
        }
        if task:
            card["task_id"] = str(task.get("id") or "")
        on_list = night_state in (N.QUEUED, N.RUNNING)
        card.update(acts_of(
            KIND_CODE, lane, own_branch=bool(git) and not thrown, base=str((git or {}).get("base") or ""),
            merged=bool(merged_at), on_list=on_list, folderless=is_folderless(row),
            stop=("night" if night_state == N.RUNNING else
                  "turn" if (turns or {}).get(tid) and facts["running"] else ""),
        ))
        if card["stop"] == "turn":
            card["turn_id"] = str((turns or {}).get(tid) or "")
        pieces.append(card)
        att = facts["attempts"]
        if att is not None:
            for item in att.get("items") or []:
                child = {
                    "id": f"{KIND_ATTEMPT}:{tid}:{item['id']}", "kind": KIND_ATTEMPT, "lane": lane,
                    "title": f"Attempt: {item.get('label') or 'a model'}", "tool": TOOL_JARVIS,
                    "folder": shown, "branch": "", "pr": None, "check": "",
                    "why": "It finished." if item.get("finished") else (item.get("ended") or "It did not finish."),
                    "at": _iso(updated), "thread_id": tid, "local_only": card["local_only"],
                    **acts_of(KIND_ATTEMPT, lane),
                }
                pieces.append(child)
                parents[child["id"]] = card["id"]

    # ---- night tasks with no session card --------------------------------
    archived_ids = {str(r[0]) for r in chat_rows if r[3] is not None}
    for t in tasks:
        tid = str(t.get("thread_id") or t.get("continue_thread") or "")
        if tid and tid in seen_threads:
            continue  # ONE card per piece of work: the session's
        if tid and tid in archived_ids:
            continue  # its session was archived: off the board with it
        state = str(t.get("state") or "")
        facts = {
            "queued": state == N.QUEUED, "start_now": bool(t.get("start_now")),
            "running": state == N.RUNNING, "night": True,
            "night_needs": (W_NIGHT_FAILED if state == N.FAILED else W_NIGHT_NEEDS)
            if state in (N.FAILED, N.NEEDS_YOU) else "",
        }
        lane = lane_of(facts, moment)
        if not lane:
            continue
        if facts["night_needs"]:
            from .night_morning import summary_row

            needs = summary_row(t).get("needs") or []
            if needs:
                facts["night_needs"] = str(needs[0])
        pieces.append({
            "id": f"{KIND_NIGHT}:{t.get('id')}", "kind": KIND_NIGHT, "lane": lane,
            "title": _first_line(t.get("words") or "") or "Night task", "tool": TOOL_JARVIS,
            "folder": str(t.get("folder") or ""), "branch": str(t.get("branch") or ""), "pr": None, "check": "",
            "why": why_of(facts, lane), "at": str(t.get("updated_at") or t.get("created_at") or ""),
            "task_id": str(t.get("id") or ""), "thread_id": tid, "night": True,
            "local_only": str(t.get("id") or "") in private_tasks or tid in private_threads,
            **acts_of(KIND_NIGHT, lane, on_list=state in (N.QUEUED, N.RUNNING),
                      from_issue=bool(t.get("source")), stop="night" if state == N.RUNNING else ""),
        })

    # ---- a pull request whose session is archived ------------------------
    for tid, watch in ci.items():
        if tid not in archived_ids:
            continue
        pr = _ci_facts(watch)
        if not pr.get("open"):
            continue
        facts = {"pr_open": True, "pr_checks": pr.get("checks", ""),
                 "fixing": pr.get("checks") == PR_FIXING}
        lane = lane_of(facts, moment)
        if not lane:
            continue
        title = next((r[1] for r in chat_rows if str(r[0]) == tid), "") or ""
        pieces.append({
            "id": f"{KIND_PR}:{tid}", "kind": KIND_PR, "lane": lane,
            "title": _first_line(title) or f"Pull request {pr.get('number') or ''}".strip(),
            "tool": TOOL_JARVIS, "folder": "", "branch": str(getattr(watch, "branch", "") or ""),
            "pr": _pr_chip(pr.get("url", ""), pr.get("number", ""), pr.get("checks", "")),
            "check": "", "why": why_of(facts, lane), "at": _iso(watch.updated_at), "thread_id": tid,
            "local_only": tid in private_threads,
            **acts_of(KIND_PR, lane),
        })

    # ---- Build › Code sessions -------------------------------------------
    from ..hosted import session_git as SG

    from ..hosted import carry_on as CO
    from ..hosted import news as NEWS
    from ..hosted import proof as PROOF

    # 24-c: the Build terminals, read once. A terminal holding a Build › Code
    # session's conversation (Open in terminal, or its tool running that
    # conversation: Build › Code's own rule) is that SESSION's live state:
    # ONE card, the session's, never a terminal card beside it.
    readings: list[tuple[Any, dict[str, Any]]] = []
    if terminals is not None:
        readings, term_cut = _terminal_readings(terminals)
        truncated = truncated or term_cut
    held = _held_rows(readings, hosted_rows)

    live_map = getattr(svc, "live", None) or {}
    home = getattr(svc, "home", None)
    helpers: dict[str, str] = {}
    for r in hosted_rows:
        sid = str(r.id)
        live = live_map.get(sid) if hasattr(live_map, "get") else None
        running = bool(live is not None and getattr(live, "turn", None) is not None
                       and getattr(live.turn, "running", False))
        asking = bool(live is not None and getattr(live, "asks", None))
        # Every terminal holding it, folded: (lead terminal, its reading, the facts of all).
        hold = _lead_terminal(held[sid]) if held.get(sid) else None
        tf = hold[2] if hold is not None else None
        if tf is not None and tf.get("asking"):
            asking = True  # its terminal's tool asks: the session asks
        if str(getattr(r, "council_of", "") or "") and not asking:
            # Next leaps 23-a: a council's tool attempt is one attempt of its
            # Chat › Code session's card (nested there, like a model attempt),
            # never a card of its own — unless it waits for the user's answer
            # (its own Needs you card, like a helper's).
            continue
        # The newest reply's own ending (this process's live state): its
        # account's limit card, or a reply that failed or stopped at its limit.
        turn = getattr(live, "turn", None) if live is not None else None
        ended = "" if turn is None or running else NEWS.outcome_of(str(getattr(turn, "status", "") or ""))
        limit = bool(turn is not None and not running and getattr(turn, "account_limit", False))
        if not limit and home is not None:
            # A wait armed on the account's reset (the page's ``account_wait``;
            # on disk, so it outlives a restart). BLOCKING, one small file.
            try:
                wait = CO.read_limits(home, sid).get("wait")
            except Exception:  # noqa: BLE001 — an unreadable wait is no wait
                wait = None
            limit = isinstance(wait, dict) and str(wait.get("account") or "") == str(getattr(r, "account", "") or "")
        checking = False
        if svc is not None:
            try:
                checking = bool(PROOF.checking(svc, sid))
            except Exception:  # noqa: BLE001
                checking = False
        git = SG.facts_of(r)
        direct = SG.direct_pr(r)
        rec = _record_facts(record.get(sid, []), branch=bool(git))
        merged_at, merged_words = "", ""
        if git and git.get("merged_at") and not merge_reversed(git):
            merged_at, merged_words = git["merged_at"], _merged_words(git.get("merged_into", ""))
        elif rec["committed_at"]:
            merged_at, merged_words = rec["committed_at"], W_COMMITTED
        thrown = bool(git) and bool(git.get("removed_at"))
        unsettled = not thrown and (rec["undecided"] > 0 or (not merged_at and rec["branch_kept"]))
        if unsettled:
            merged_at = ""
        pr_url = (git or {}).get("pr_url", "") or (direct or {}).get("url", "")
        pr_number = (git or {}).get("pr_number", "") or str((direct or {}).get("number") or "")
        # 22-c (R4.10): a Build › Code pull request is watched too; its checks
        # in one word, from the same watch record a Chat › Code card reads.
        watch = ci.get(sid)
        pr_checks = str(_ci_facts(watch).get("checks") or "") if watch is not None and pr_url else ""
        facts = {
            "asking": asking, "running": running, "checking": checking, "limit": limit,
            "not_done": (W_REPLY_FAILED if ended == "failed" else W_AT_LIMIT if ended == "limit" else "")
            if unsettled else "",
            "check": rec["check"], "unsettled": unsettled,
            "pr_open": bool(pr_url) and not merged_at, "pr_checks": pr_checks,
            "fixing": bool(pr_url) and not merged_at and pr_checks == PR_FIXING,
            "merged_at": merged_at, "merged_words": merged_words,
        }
        if tf is not None:
            in_picked = folder_key(str(getattr(hold[0], "cwd", "") or "")) == folder_key(SG.checkout_of(r))
            _fold_terminal(facts, tf, running=running, in_picked=in_picked)
        lane = lane_of(facts, moment)
        if not lane:
            continue
        counts = _counts_of(sid, rec["turn"]) if rec["check"] else ""
        card = {
            "id": f"{KIND_TOOL}:{sid}", "kind": KIND_TOOL, "lane": lane,
            "title": _first_line(getattr(r, "title", "") or "") or NEW_SESSION_TITLE,
            "tool": str(getattr(r, "harness", "") or ""), "folder": SG.checkout_of(r),
            "branch": (git or {}).get("branch", "") or str((direct or {}).get("branch") or ""),
            "pr": _pr_chip(pr_url, pr_number, pr_checks) if facts["pr_open"] else None,
            "check": counts or (CHECK_PASSED_WORDS if rec["check"] == "passed"
                                else CHECK_FAILED_WORDS if rec["check"] == "failed" else ""),
            "why": why_of(facts, lane), "at": _iso(getattr(r, "updated_at", None)), "session_id": sid,
            **acts_of(KIND_TOOL, lane, own_branch=bool(git) and not thrown, base=str((git or {}).get("base") or ""),
                      merged=bool(merged_at), on_list=f"{KIND_TOOL}:{sid}" in cards_on_list,
                      stop="tool" if running else ""),
        }
        if hold is not None:
            # It opens its lead terminal (Answer answers there) and carries
            # that terminal's "Check this folder". No Merge while a terminal's
            # tool runs: Build › Code's merge refuses then (``branching.IN_TERMINAL``).
            card["terminal_id"] = str(getattr(hold[0], "id", "") or "")
            card["term_check"] = _term_check(hold[1]["check"])
            card["merge"] = False
            if tf is not None and tf.get("unsettled") and tf.get("check"):
                card["check"] = ""  # the folder's newest check: its own line rides in term_check
        pieces.append(card)
        lead = str(getattr(r, "handed_from", "") or "")
        if lead:
            helpers[card["id"]] = f"{KIND_TOOL}:{lead}"
    # A helper nests under its lead only in the lead's own lane: one waiting
    # for the user's answer under a running lead is its own Needs you card,
    # counted and named (the screen draws a nested card in its parent's lane).
    lane_at = {p["id"]: p["lane"] for p in pieces}
    for child, lead_id in helpers.items():
        if lead_id in lane_at and lane_at[lead_id] == lane_at.get(child):
            parents[child] = lead_id

    # ---- 24-c: coding tools in Build terminals ---------------------------
    # A terminal holding a session is that session's card (above): EVERY one.
    holding = {id(s) for holds in held.values() for s, _read in holds}
    for s, read in readings:
        if id(s) in holding:
            continue
        card = _terminal_card(s, read, moment)
        if card is not None:
            pieces.append(card)

    # ---- the folder and project they belong to ---------------------------
    keys = {folder_key(p["folder"]): p["folder"] for p in pieces if p.get("folder")}
    names = folder_names(engine, list(keys.values())) if keys else {}
    for p in pieces:
        info = names.get(folder_key(p.get("folder") or "")) or {}
        p["folder_name"] = str(info.get("name") or os.path.basename(os.path.normpath(p["folder"])) if p.get("folder")
                               else "")
        p["project_id"] = info.get("project_id")
    if folder:
        want = folder_key(folder)
        pieces = [p for p in pieces if folder_key(p.get("folder") or "") == want]
    if project_id:
        pieces = [p for p in pieces if p.get("project_id") == project_id]
    kept_ids = {p["id"] for p in pieces}
    parents = {c: pa for c, pa in parents.items() if c in kept_ids and pa in kept_ids}
    order = {lane: i for i, lane in enumerate(LANES)}
    # Newest first inside a lane (a stable sort: the lane order wins).
    pieces.sort(key=lambda p: str(p.get("at") or ""), reverse=True)
    pieces.sort(key=lambda p: order.get(p["lane"], 9))
    counts = {lane: 0 for lane in LANES}
    for p in pieces:
        if p["id"] not in parents:
            counts[p["lane"]] = counts.get(p["lane"], 0) + 1
    return {"cards": pieces, "parents": parents, "counts": counts, "truncated": truncated}


def acts_of(kind: str, lane: str, *, own_branch: bool = False, base: str = "", merged: bool = False,
            on_list: bool = False, folderless: bool = False, from_issue: bool = False,
            stop: str = "") -> dict[str, Any]:
    """What a card can be moved to or have done from the board (24-b, R4.12),
    by ONE rule. Pure.

    * ``tonight`` — a drop on Queued queues it for tonight
      (``POST /build/night {from}``): a Chat › Code or Build › Code session
      not already on Tonight's list (a Chat › Code session with no folder of
      its own cannot), or a night task that ended (not one made from a GitHub
      issue: that one is queued again from the issue). Never a pull request
      of an archived session or one attempt of several.
    * ``merge`` — a drop from Ready to review on Merged opens the merge card:
      a session in Ready to review on its OWN branch (not thrown away, not
      merged, started from a branch).
    * ``stop`` — what Stop ends while it works: ``night`` (its night task),
      ``turn`` (a Chat › Code reply), ``tool`` (a Build › Code reply).

    24-c: a terminal's card (``KIND_TERMINAL``) allows none of the three:
    Iron Jarvis cannot carry on, merge or stop what a terminal's tool does
    (its doors refuse it in words: ``routes/board_act.TERMINAL_CARD``)."""
    tonight = False
    if kind == KIND_CODE:
        tonight = not on_list and lane != QUEUED and not folderless
    elif kind == KIND_TOOL:
        tonight = not on_list and lane != QUEUED
    elif kind == KIND_NIGHT:
        tonight = not on_list and lane != QUEUED and not from_issue
    merge = (kind in (KIND_CODE, KIND_TOOL) and lane == READY and own_branch and bool(base) and not merged)
    return {"tonight": bool(tonight), "merge": bool(merge),
            "stop": stop if lane == WORKING and stop in ("night", "turn", "tool") else ""}


def words(view: dict[str, Any], *, folder: str = "", hide: bool = False) -> str:
    """The board in a few sentences, by lane with counts (chat's
    ``coding_board``); a card that can go on Tonight's list names its id
    (24-b), and so does a card that can be merged (25-c). ``hide`` (a turn
    that may not hear Local only work): EVERY line names a Local only card
    only by :func:`told` ("A Local only task" and its card's id), and says
    where its name is (:data:`LOCAL_ONLY_SEE`). Pure."""
    counts = view.get("counts") or {}
    total = sum(int(counts.get(lane) or 0) for lane in LANES)
    where = f" in {folder}" if folder else ""
    # 24-c: a paired phone's board lists no terminal, and says so.
    hidden = f" {TERMINALS_ON_PC_WORDS}" if view.get("terminals_hidden") else ""
    if not total:
        return (f"Nothing is on the board's Coding view{where}: no coding work is queued, working, waiting "
                f"for you, ready to review or merged in the last two weeks.{hidden}")
    head = ", ".join(f"{LANE_WORDS[lane]} {counts.get(lane) or 0}" for lane in LANES)
    said = [f"The board's Coding view{where}: {head}."]
    parents = view.get("parents") or {}
    withheld = False

    def name(c: dict[str, Any], *, place: bool) -> str:
        # The ONE way a card is named in these words (``told``).
        nonlocal withheld
        t = told(c, hide=hide)
        if t.get("local_only"):
            withheld = True
            return f"{t['title']} (card {t.get('id')})" if place else str(t["title"])
        return f"\"{t.get('title')}\" ({t.get('folder_name') or 'no folder'})" if place else f"\"{t.get('title')}\""

    for lane in (NEEDS_YOU, WORKING, READY, QUEUED, MERGED):
        rows = [c for c in view.get("cards") or [] if c.get("lane") == lane and c.get("id") not in parents]
        if not rows:
            continue
        shown = "; ".join(
            f"{name(c, place=True)}: {str(told(c, hide=hide).get('why') or '').rstrip('.')}" for c in rows[:5])
        more = f" and {len(rows) - 5} more" if len(rows) > 5 else ""
        said.append(f"{LANE_WORDS[lane]}: {shown}{more}.")
    # 24-b: the ids of the cards that can go on Tonight's list, so a chat can
    # do one tonight (night_task_add's ``card``).
    able = [c for c in view.get("cards") or [] if c.get("tonight") and c.get("id") not in parents][:10]
    if able:
        said.append("Can go on Tonight's list: " + "; ".join(
            f"{name(c, place=False)} is card {c.get('id')}" for c in able) + ".")
    # 25-c: the ids of the cards that can be merged (``acts_of``'s ``merge``),
    # so a chat can merge one (``night_land``'s ``cards``).
    mergeable = [c for c in view.get("cards") or [] if c.get("merge") and c.get("id") not in parents][:10]
    if mergeable:
        said.append("Can be merged: " + "; ".join(
            f"{name(c, place=False)} is card {c.get('id')}" for c in mergeable) + ".")
    if withheld:
        said.append(LOCAL_ONLY_SEE)
    return " ".join(said) + hidden


__all__ = [
    "LANES", "LANE_WORDS", "MAX_PER_KIND", "MERGED_SHOWN_DAYS", "acts_of", "cards", "count_words", "install",
    "lane_of",
    "NOT_CODING_TOOLS", "line_facts", "local_only_rows", "local_only_tasks", "terminal_facts", "terminal_source", "told", "why_of",
    "words",
]
