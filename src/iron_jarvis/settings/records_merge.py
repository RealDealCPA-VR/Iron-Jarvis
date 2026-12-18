"""MERGE FROM CHAT (25-c, R5.17 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``;
idea 25 of ``docs/next-leaps/06-coding-proof-council-board-landing.md``,
choices D-25.1, D-25.2 and D-25.3): ``night_land_preview``, ``night_land``
and ``night_land_undo``.

"Merge last night's work" shows the SAME preview Coding sessions › Last
night shows (``routes/merge_any.look``: one landing per folder, each step
with its commits, files and lines, a clash said before any press, every task
left out with why), and the person's yes on that card merges EXACTLY the
listed heads: the card keeps each landing's id (a hash of every ready step's
task and head), the yes reads the preview again, and anything that changed
since refuses in words with nothing merged. A coding session's own branch
merges the same way, by its board card (``code:<thread>``,
``tool:<session>``; ``coding_board`` names them).

* ``night_land_preview`` (allow, a reader): the preview in words; merges
  nothing.
* ``night_land`` (ask, every time in every level, from an attended chat only
  — never Don't ask, never Auto): its approval card IS the preview
  (``SpendCheck.card``; the stream lane shows it whole, the POST lane, which
  cannot ask, says "NOT RUN" with the same words). The merge is 25-a's own
  (``night_land.start_landing``: in a copy of the folder, the tests after
  each, the base moved once); a fix to Iron Jarvis itself is "not merged
  with the others" (D-21.2). Nothing is ever pushed (D-25.3).
* ``night_land_undo`` (ask, the same way): its card says which Undo the
  merge gets (D-25.1: put the base back exactly when nothing came after and
  it was not pushed, else reverse commits), and the yes runs exactly that.

D-25.2: chat on a paired phone, a destination's message and work nobody at
this PC started never merge (``phone/allowed.PHONE_HELD_TOOLS``,
``attended_only``): the phone tells you what passed; you merge in the app.

Local only (H-1): in a turn that may not hear Local only work, EVERY answer
of the three tools names it only as one (:data:`LOCAL_ONLY_NAME`): the list,
the card's words, the yes's answer, a refusal (25-a's name a busy task by its
title and a checkout by its folder: :data:`LOCAL_ONLY_NOT_STARTED`,
:data:`LOCAL_ONLY_NOT_UNDONE`) and a fault (:func:`_kept_home`), each with
where to look (:func:`where`).

Both chat lanes arm these through ``records_build.build_tools_for``
(:func:`merge_tools_for`). Git reads run off the event loop; every git call
is 25-a's (``core/procs``, bounded, under the session locks).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from typing import Any

from ..tools.base import Reversibility, SpendCheck, Tool, ToolContext, ToolResult

log = logging.getLogger("ironjarvis.settings")

PREVIEW = "night_land_preview"
MERGE = "night_land"
UNDO = "night_land_undo"
NAMES: tuple[str, ...] = (PREVIEW, MERGE, UNDO)

NEEDS_THE_APP = "This can only be done while the Iron Jarvis app is running."
#: The place the person merges a night's work from, in the app.
PLACE = "Coding sessions › Last night"
#: Where a merge of coding sessions' own branches only (no night) is shown,
#: with its result and its Undo: each session's Branch view (its record is
#: kept under ``landing.BOARD_NIGHT``, which Last night does not list).
BRANCH_PLACE = "the session's Changes pane, under Branch"


def where(night: Any) -> str:
    """Where the person sees a merge, its result and its Undo, as words that
    follow "look" or "see why": ``on Coding sessions › Last night`` for a
    night's merge, ``in the session's Changes pane, under Branch`` for coding
    sessions' own branches only (no night, or the board's key). Pure."""
    from ..harness.landing import BOARD_NIGHT

    n = str(night or "").strip()
    return f"on {PLACE}" if n and n != BOARD_NIGHT else f"in {BRANCH_PLACE}"


def night_label(night: Any) -> str:
    """A night's key as its heading on Last night ("Saturday, November
    21"); "" for none or the board's key. Pure."""
    from ..harness.landing import BOARD_NIGHT
    from ..harness.night_morning import night_label as label

    n = str(night or "").strip()
    return label(n) if n and n != BOARD_NIGHT else ""


def night_line(night: Any) -> str:
    """"From the night of Saturday, November 21." — which night a merge
    reads ("last night" is the newest night with a summary, however old).
    Pure."""
    label = night_label(night)
    return f"From the night of {label}." if label else ""
NO_CARD = (
    "Nothing was merged: a merge from chat runs only from its card. Ask again, and say yes on the card that "
    "shows what would be merged."
)
CHANGED = (
    "Nothing was merged: what would be merged changed since the card was shown ({what}). Ask again to see "
    "what would be merged now."
)
NOTHING_TO_MERGE = "Nothing can be merged right now."
STILL_MERGING = (
    "It is still merging (the tests run after each branch). It carries on by itself: its result and its Undo "
    "are {where}."
)
NO_MERGE_YET = "There is no merge to undo."
NO_UNDO_CARD = "Nothing was undone: an Undo from chat runs only from its card. Ask again, and say yes on its card."
UNDO_CHANGED = "Nothing was undone: {words}"
#: How long a yes waits for its merge to end before it says it carries on.
WAIT_S = 90.0
#: What the approval card says why it asks (the dashboard's twin is
#: ``lib/mergeAny.ts``).
PUSH_LINE = "Nothing is pushed. Undo puts it back."

_CARDS_MAX = 64
_MERGE_CARDS: dict[str, list[str]] = {}
_UNDO_CARDS: dict[str, tuple[str, str]] = {}
_LOCK = threading.Lock()


def _d(platform: Any) -> Any:
    from . import records as R

    return R._d(platform)  # noqa: SLF001 — the records module's own deps lookup


def _ask_of(args: Any) -> "tuple[list[str], str]":
    """``(cards, night)`` asked: the cards cleaned; a night ("last" when
    nothing at all is named: "merge last night's work"). Pure."""
    from ..daemon.routes.merge_any import LAST_NIGHT, clean_cards

    a = args if isinstance(args, dict) else {}
    cards = clean_cards(a.get("cards"))
    night = " ".join(str(a.get("night") or "").split())[:40]
    if not cards and not night:
        night = LAST_NIGHT
    return cards, night


def _key(ctx: Any, args: Any) -> str:
    cards, night = _ask_of(args)
    return json.dumps([str(getattr(ctx, "thread_id", "") or ""), night.lower(), cards])


def _keep(store: dict[str, Any], key: str, value: Any) -> None:
    with _LOCK:
        store.pop(key, None)
        store[key] = value
        while len(store) > _CARDS_MAX:
            store.pop(next(iter(store)))


async def _look(platform: Any, args: Any, *, put_back: bool = False) -> "tuple[dict[str, Any] | None, str]":
    """The preview asked for (fixes to Iron Jarvis itself left out), or
    ``(None, why)``. A settle a closed Iron Jarvis left running is put back
    only by a yes (``put_back``; ``merge_any.start`` does it too): the reader
    and the card move no branch. Off the loop."""
    from ..daemon.routes import merge_any as MA

    d = _d(platform)
    if d is None:
        return None, NEEDS_THE_APP
    cards, night = _ask_of(args)
    try:
        return await MA.look_now(d, cards, night, leave_fixes=True, put_back=put_back), ""
    except MA._Refusal as r:  # noqa: SLF001 — the route's own refusal, in words
        return None, r.words


def _ready(out: dict[str, Any]) -> list[str]:
    """The ids of the landings a yes would merge (ready, not blocked)."""
    return [str(x["id"]) for x in out.get("landings") or [] if x.get("id") and not x.get("blocked")]


def _q(title: Any) -> str:
    t = " ".join(str(title or "").split())
    return f"'{t[:79]}…'" if len(t) > 80 else f"'{t}'"


#: Emergency stop is on: nothing merges, and no card is shown for a merge.
EMERGENCY_LOOK = "Emergency stop is on, so nothing can be merged now. Turn it off first."


#: H-1 / v1.399.0 ("Local only stays absolute"): how a Local only night
#: task or Chat › Code session is named in words a model reads, when the
#: turn itself does not stay on this network (``records_build.
#: _withhold_local_only``, the work record's rule). Its title, branch, folder
#: and why stay on this PC; the card on screen shows them.
LOCAL_ONLY_NAME = "A Local only task"
LOCAL_ONLY_FOLDER = "a folder with Local only work"
LOCAL_ONLY_SEE = "Names of Local only work stay on this PC: they are on the card, and {where}."
#: After the yes (no card any more).
LOCAL_ONLY_SEE_AFTER = "Names of Local only work stay on this PC: they are {where}."
#: A REFUSAL (or a fault) of work that holds Local only work, in such a turn:
#: 25-a's refusals name a task by its title ("'Add c' is still answering"), a
#: checkout by its folder, and git's own words name paths, so the model hears
#: a count and where to look, never the refusal's words (review 4 of 25-c:
#: every answer of the three tools, a refusal included, keeps them home).
LOCAL_ONLY_NOT_STARTED = "{n} with Local only work could not start. Why stays on this PC: look {where}."
LOCAL_ONLY_NOT_UNDONE = (
    "Nothing was undone: this merge holds Local only work, so why stays on this PC. Look {where}."
)
UNDONE_ALREADY = "That merge was undone already."
#: A fault (an exception) of any of the three tools in such a turn: its words
#: may name a task or a folder (git's error, a path), so only its kind is said.
LOCAL_ONLY_FAULT = "It failed ({kind}). Its words may name Local only work, so they stay on this PC."


def _withhold() -> bool:
    """True when this turn may NOT hear a Local only task's words (unsure:
    True, fail closed)."""
    try:
        from .records_build import _withhold_local_only

        return bool(_withhold_local_only())
    except Exception:  # noqa: BLE001 — unsure: keep it home
        return True


def _private(land: dict[str, Any]) -> bool:
    """The landing holds Local only work: its own mark (``landing.
    holds_local_only``: a folder that could not be read has nothing else to
    say it; review 5), a step, one left out or one already merged."""
    return bool(land.get("local_only")) or any(isinstance(x, dict) and x.get("local_only")
                                               for k in ("steps", "left", "merged") for x in land.get(k) or [])


def preview_words(out: dict[str, Any], *, hide: bool = False) -> str:
    """The preview in words, one line each (the card's words, the POST
    lane's refusal and the reader's answer). Names are data. ``hide``: a
    Local only task's title, branch and why, and its folder, are left out
    (:data:`LOCAL_ONLY_NAME`). Pure."""
    lines: list[str] = []
    if out.get("emergency_stop"):
        lines.append(EMERGENCY_LOOK)
    night = str(out.get("night") or "")
    look = where(night)
    if night_line(night):
        # Which night "last night" is (the newest night with a summary,
        # however old): said, so an older night is never read as last night.
        lines.append(night_line(night))
    withheld = False
    for land in out.get("landings") or []:
        private = hide and _private(land)
        withheld = withheld or private
        into = str(land.get("into") or land.get("folder") or "")
        if private:
            base = str(land.get("base") or "")
            into = f"{base} in {LOCAL_ONLY_FOLDER}" if base else LOCAL_ONLY_FOLDER
        head = str(land.get("words") or "").strip()
        lines.append(f"Into {into}: {head}" if head and into else (f"Into {into}:" if into else head))
        if land.get("blocked"):
            lines.append("  It cannot merge now" + (f": see why {look}." if private else f": {land['blocked']}"))

        def name(x: dict[str, Any]) -> str:
            return LOCAL_ONLY_NAME if hide and x.get("local_only") else _q(x.get("title"))

        n = 0
        for s in land.get("steps") or []:
            mine = hide and s.get("local_only")
            if s.get("ready"):
                n += 1
                commits = int(s.get("commit_count") or 0)
                files = int(s.get("file_count") or 0)
                lines.append(
                    f"  {n}. {name(s)}" + ("" if mine else f" ({s.get('branch') or 'its branch'})") + ": "
                    f"{commits} commit{'s' if commits != 1 else ''}, {files} file{'s' if files != 1 else ''}, "
                    f"+{int(s.get('added') or 0)} -{int(s.get('removed') or 0)}")
            else:
                why = "it cannot merge now." if mine else (s.get("clash_words") or "it cannot merge now.")
                lines.append(f"  Not merged: {name(s)}: {why}")
        for x in land.get("left") or []:
            why = "it is left out." if hide and x.get("local_only") else (x.get("why") or "")
            lines.append(f"  Left out: {name(x)}: {why}".rstrip())
        for x in land.get("merged") or []:
            lines.append(f"  Already merged: {name(x)} into {x.get('into') or 'its branch'}.")
        if n and land.get("command_words"):
            lines.append(f"  After each merge: {land['command_words']}")
    for r in out.get("refused") or []:
        lines.append(f"Not merged: {r.get('card')}: {r.get('why')}")
    if withheld:
        lines.append(LOCAL_ONLY_SEE.format(where=look))
    if not [x for x in lines if x != night_line(night)]:
        lines.append(NOTHING_TO_MERGE)
    return "\n".join(lines)


def card_of(out: dict[str, Any]) -> dict[str, Any]:
    """The approval card (``SpendCheck.card``): the landings as the preview
    route reads them, ``kind: merge``. The dashboard decodes it
    (``lib/mergeAny.ts``); the words say the same."""
    keep = ("id", "night", "folder", "folder_name", "into", "base", "base_short", "words", "blocked", "steps",
            "left", "merged", "ready", "green", "total", "command", "command_words")
    return {"kind": "merge", "night": str(out.get("night") or ""),
            "night_label": night_label(out.get("night")),
            "landings": [{k: land.get(k) for k in keep if k in land} for land in out.get("landings") or []],
            "refused": list(out.get("refused") or []), "push_line": PUSH_LINE}


# --------------------------------------------------------------------------- #
# the tools
# --------------------------------------------------------------------------- #

_ARGS_SCHEMA = {
    "type": "object",
    "properties": {
        "night": {"type": "string"},
        "cards": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
    },
}

_ARGS_WORDS = (
    "`night`: \"last\" (the newest night with a summary) or a night's date (YYYY-MM-DD); `cards`: board "
    "card ids of coding sessions on their own branch (code:<id> for Chat › Code, tool:<id> for Build › "
    "Code; coding_board names them). Nothing named = last night."
)


async def _kept_home(run: Any, what: str) -> ToolResult:
    """Run one of the three tools' bodies. In a turn that may not hear Local
    only work, a FAULT's words (git's error, a path, a title) stay on this
    PC: the model hears its kind only (:data:`LOCAL_ONLY_FAULT`), and the
    log keeps the rest. In a Local only turn it raises as before (the
    registry says it). A fault is still a failed step."""
    try:
        return await run
    except Exception as exc:
        if not _withhold():
            raise
        log.warning("%s failed", what, exc_info=True)
        return ToolResult(ok=False, error=LOCAL_ONLY_FAULT.format(kind=type(exc).__name__))


def _landing(out: Any, pid: str) -> dict[str, Any]:
    """The landing ``pid`` of a preview (``{}`` when it is not there). Pure."""
    for x in (out.get("landings") or []) if isinstance(out, dict) else []:
        if isinstance(x, dict) and str(x.get("id") or "") == pid:
            return x
    return {}


class NightLandPreviewTool(Tool):
    """25-c: what a merge would do, in words (read only)."""

    name = PREVIEW
    description = (
        "Say what would be merged, without merging anything: last night's coding tasks that passed their "
        "tests, and/or coding sessions' own branches, into the branch each started from, in the order they "
        "would merge, each with its commits and files, what would clash, and what is left out with why. "
        + _ARGS_WORDS
    )
    input_schema = _ARGS_SCHEMA
    reversibility = Reversibility.READONLY

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await _kept_home(self._run(args), "the merge's list")

    async def _run(self, args: dict[str, Any]) -> ToolResult:
        from .records_build import _turn_wall

        turn_wall = _turn_wall()
        out, why = await _look(self.platform, args)
        if out is None:
            return ToolResult(ok=False, error=why)
        # H-38 part A: each landing passes the TURN's client wall (the folder
        # it merges into, and its steps' titles for named attribution); what
        # it refuses is left out of the words and the ids, and counted.
        out, left, n_left = await asyncio.to_thread(_landings_told, self.platform, turn_wall, out)
        ids = _ready(out)
        tail = (" To merge exactly this, call night_land with the same night and cards: the user says yes on "
                "its card." if ids and not out.get("emergency_stop") else "")
        said = preview_words(out, hide=_withhold()) + ("\n" + PUSH_LINE + tail if ids else "")
        return ToolResult(ok=True, output=f"{said}\n{left}" if left else said,
                          data={"night": out.get("night") or "", "landings": len(out.get("landings") or []),
                                "ids": ids, "left_out": n_left,
                                "ready": sum(int(x.get("ready") or 0) for x in out.get("landings") or []
                                             if x.get("id") and not x.get("blocked"))})


def _landings_told(platform: Any, turn_wall: "tuple[Any, bool]",
                   out: dict[str, Any]) -> "tuple[dict[str, Any], str, int]":
    """H-38 part A: the preview with only the landings the turn's client wall
    allows (``records_day_wall.DayWall``: the folder each merges into, and
    the titles of its steps, left-out and merged pieces for named
    attribution), the one sentence that counts the rest ("" for none) and how
    many. BLOCKING (the client map); never raises (unsure: none told)."""
    from . import records_day_wall as DW
    from .records_build import _engine

    lands = [x for x in out.get("landings") or [] if isinstance(x, dict)]
    if not lands:
        return out, "", 0
    turn, phone = turn_wall

    def text(land: dict[str, Any]) -> str:
        return " \n ".join(str(x.get("title") or "") for k in ("steps", "left", "merged")
                           for x in land.get(k) or [] if isinstance(x, dict))

    try:
        walled = DW.DayWall.of(_engine(platform), turn, phone=phone)
        verdicts = walled.told([DW.Place(folders=(str(x.get("folder") or ""),), text=text(x)) for x in lands])
        kept = [x for x, ok in zip(lands, verdicts) if ok]
        n = len(lands) - len(kept)
        left = walled.left(n, "merge")
    except Exception:  # noqa: BLE001 — unsure: not told
        log.warning("the merge's list could not be checked against the client wall", exc_info=True)
        kept, n = [], len(lands)
        left = DW.left_out_words(n, "merge", in_client=False, wall_ok=False)
    return {**out, "landings": kept}, left, n


async def _look_told(platform: Any, args: Any, *,
                     put_back: bool = False) -> "tuple[dict[str, Any] | None, str, str]":
    """H-38 review 2: :func:`_look` THROUGH the turn's client wall
    (:func:`_landings_told`): ``(out, why, left)``, ``out`` holding only the
    landings the turn may be told about, ``left`` the one sentence that counts
    the rest ("" for none). The card, the refusal with no card and the ids a
    yes merges all come from it. The wall is read in the turn's own context."""
    from .records_build import _turn_wall

    turn_wall = _turn_wall()
    out, why = await _look(platform, args, put_back=put_back)
    if out is None:
        return None, why, ""
    out, left, _n = await asyncio.to_thread(_landings_told, platform, turn_wall, out)
    return out, why, left


def _with(words: str, left: str) -> str:
    return f"{words}\n{left}" if left else words


class NightLandTool(Tool):
    """25-c: merge exactly what its card showed (asks every time)."""

    name = MERGE
    description = (
        "Merge: last night's coding tasks that passed, and/or coding sessions' own branches, into the branch "
        "each started from, exactly as Coding sessions › Last night's Merge all that passed does (in a copy of "
        "the folder, the tests after each, the branch moved once at the end). The user sees what would be "
        "merged on the card and says yes before anything merges; nothing is pushed. " + _ARGS_WORDS
        + " Only when the user asked to merge."
    )
    input_schema = _ARGS_SCHEMA

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """The preview IS the card, every time (never skipped by Don't ask or
        Auto; an unattended run refuses). EVERY check replaces what was kept
        under its key: the ids of the card it shows, or nothing (23-c review
        4: a card the user denied is never left for a later call)."""
        key = _key(ctx, args)
        left = ""
        try:
            out, _why, left = await _look_told(self.platform, args)
        except Exception:  # noqa: BLE001 — no card: nothing kept, and execute says why
            log.warning("the merge card could not be read", exc_info=True)
            out = None
        ids = _ready(out) if out is not None else []
        if out is None or not ids or out.get("emergency_stop"):
            # No card: nothing ready, or Emergency stop is on (execute says so).
            with _LOCK:
                _MERGE_CARDS.pop(key, None)
            return SpendCheck(ask=False)
        _keep(_MERGE_CARDS, key, ids)
        return SpendCheck(ask=True, words=_with(preview_words(out, hide=_withhold()) + "\n" + PUSH_LINE, left),
                          cost_note="", once_only=True, attended_only=True, card=card_of(out))

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        with _LOCK:
            shown = _MERGE_CARDS.pop(_key(ctx, args), None)
        return await _kept_home(self._run(args, shown), "the merge from chat")

    async def _run(self, args: dict[str, Any], shown: "list[str] | None") -> ToolResult:
        from ..daemon.routes import merge_any as MA

        # H-38 review 2: only the landings the turn's client wall allows are
        # said, compared with the card and merged; the rest are counted.
        out, why, left = await _look_told(self.platform, args, put_back=bool(shown))
        if out is not None and out.get("emergency_stop"):
            from ..harness.landing import EMERGENCY_ON

            return ToolResult(ok=False, error=EMERGENCY_ON)
        if not shown:
            if out is None:
                return ToolResult(ok=False, error=why)
            return ToolResult(ok=False, error=NO_CARD if _ready(out) else _with(preview_words(out, hide=_withhold()),
                                                                                left))
        if out is None:
            return ToolResult(ok=False, error=why)
        now = _ready(out)
        if sorted(now) != sorted(shown):
            what = "a branch moved, merged or clashes now" if now else "nothing can be merged now"
            return ToolResult(ok=False, error=CHANGED.format(what=what))
        d = _d(self.platform)
        cards, night = _ask_of(args)
        hide = _withhold()
        look = where(out.get("night"))
        started: list[str] = []
        refused: list[str] = []
        kept_home = 0
        for pid in shown:
            resp = await MA.start(d, cards, night, pid, leave_fixes=True)
            body = _body(resp)
            if getattr(resp, "status_code", 0) == 202 and isinstance(body.get("merge"), dict):
                started.append(str(body["merge"].get("id") or ""))
            elif hide and (_private(_landing(out, pid)) or _private(_landing(body.get("preview"), pid))):
                # 25-a's refusal names a busy task by its title, a checkout
                # by its folder: a Local only landing's stays on this PC.
                kept_home += 1
            else:
                refused.append(str(body.get("detail") or "It could not start."))
        if kept_home:
            from ..harness.landing import _plural

            refused.append(LOCAL_ONLY_NOT_STARTED.format(n=_plural(kept_home, "merge"), where=look))
        if not started:
            return ToolResult(ok=False, error="Nothing was merged: " + " ".join(refused))
        recs = await _wait(self.platform, started)
        lines = [result_line(r, hide=hide) for r in recs]
        lines += [f"Undo: {r['undo']['words']}" for r in recs if (r.get("undo") or {}).get("words")
                  and not (hide and _record_private(r) and r["undo"].get("how") not in ("put_back", "reverse"))]
        if any(r.get("state") in ("running", "moving") for r in recs):
            lines.append(STILL_MERGING.format(where=look))
        lines += [f"Not started: {w}" for w in refused]
        if hide and any(_record_private(r) for r in recs):
            lines.append(LOCAL_ONLY_SEE_AFTER.format(where=look))
        lines.append("Nothing was pushed.")
        keep = ("id", "state", "merged", "base") if hide else ("id", "state", "merged", "base", "folder")
        return ToolResult(ok=True, output="\n".join(x for x in lines if x),
                          data={"merges": [{k: r.get(k) for k in keep} for r in recs],
                                "night": str(out.get("night") or "")})


def _record_private(rec: dict[str, Any]) -> bool:
    """The merge record holds Local only work. A step with no mark at all
    counts (unsure: kept home); :func:`_read_record` marks every step from
    its work before this reads it."""
    return any(isinstance(s, dict) and s.get("local_only") is not False for s in rec.get("steps") or [])


def _step_local_only(engine: Any, step: dict[str, Any]) -> bool:
    """Does this merge step hold Local only work (H-1)? Its own mark (25-c's
    three doors write it), OR what its work says now, because a record made
    before 25-c (25-a's Merge all, 24-b's board) has no mark and a False one
    may be a door that never looked (review 5 of 25-c): its night task
    holding Local only work (``board.local_only_tasks``: its mark, its
    morning's, or a session it names, review 9), or its Chat › Code session
    holding it (its setup says Local only or cannot be read, H-17, or a
    night task that ran in it holds it: review 11). A Build › Code session
    (``app:``) has no Local only switch. A step whose task and session are
    both gone, or that cannot be read, counts (fail closed). BLOCKING."""
    if step.get("local_only") is True:
        return True
    task_id = str(step.get("task_id") or "")
    thread_id = str(step.get("thread_id") or "")
    try:
        from ..core.db import session_scope
        from ..core.models import ChatThreadRecord
        from ..daemon.routes.night_land import HOSTED_PREFIX
        from ..harness import night as N
        from ..providers.egress import setup_local_only_or_unread

        task = N.get_task(engine, task_id) if task_id else None
        if task is not None:
            # Review 9 of 25-c: its mark, its morning's, or a session it
            # names (the Local only session whose card it was queued from).
            from ..harness.board import local_only_tasks

            if str(task.get("id") or "") in local_only_tasks(engine, [task]):
                return True
        if thread_id.startswith(HOSTED_PREFIX):
            return False
        found, setup = False, None
        if thread_id:
            with session_scope(engine) as db:
                row = db.get(ChatThreadRecord, thread_id)
                found, setup = row is not None, getattr(row, "setup_json", None)
        if found:
            # Review 11 of 25-c: THE one judgement of a session
            # (``board.local_only_sessions``): its setup, or a night task that
            # ran in it holding Local only work.
            from ..harness.board import local_only_sessions

            return setup_local_only_or_unread(setup) or thread_id in local_only_sessions(engine, [thread_id])
        return task is None
    except Exception:  # noqa: BLE001 — unsure: kept home
        log.debug("a merge step's Local only mark could not be read", exc_info=True)
        return True


def _read_record(engine: Any, record_id: str) -> "dict[str, Any] | None":
    """A merge's record with its Undo plan (``night_land.record_view``), every
    step marked ``local_only`` by :func:`_step_local_only`. BLOCKING."""
    from ..daemon.routes import night_land as NL

    rec = NL.record_view(engine, record_id)
    if rec is not None:
        rec["steps"] = [{**s, "local_only": _step_local_only(engine, s)}
                        for s in rec.get("steps") or [] if isinstance(s, dict)]
    return rec


def result_line(rec: dict[str, Any], *, hide: bool = False) -> str:
    """A merge record's result line for a model's words: 25-a's own words,
    or, with ``hide`` and Local only work among its steps, counts only (the
    stopped task's title and why stay on this PC). Pure."""
    from ..harness import landing as L

    if not (hide and _record_private(rec)):
        return str(rec.get("words") or "")
    n = int(rec.get("merged") or 0)
    base = str(rec.get("base") or "its branch")
    state = rec.get("state")
    if state == L.MERGED and not rec.get("stopped"):
        return f"Merged {n} into {base}. {L.PUSH_WORDS.format(base=base)}"
    if state in ("running", "moving"):
        return ""
    look = where(rec.get("night"))
    if n:
        return f"Merged {n} into {base}, then it stopped: see why {look}."
    return f"Nothing was merged into {base}: see why {look}."


def _body(resp: Any) -> dict[str, Any]:
    try:
        raw = getattr(resp, "body", b"")
        got = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw or "{}"))
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _wait(platform: Any, record_ids: list[str]) -> list[dict[str, Any]]:
    """Wait (at most :data:`WAIT_S`) for these merges to end, on their own
    tasks (no polling), then read their records with their Undo plans."""
    from ..daemon.routes import night_land as NL

    names = {f"ij-merge-all-{rid}" for rid in record_ids}
    tasks = [t for t in list(NL._TASKS) if t.get_name() in names]  # noqa: SLF001 — the merges' own tasks
    if tasks:
        await asyncio.wait(tasks, timeout=WAIT_S)
    engine = platform.engine
    out: list[dict[str, Any]] = []
    for rid in record_ids:
        rec = await asyncio.to_thread(_read_record, engine, rid)
        if rec is not None:
            out.append(rec)
    return out


#: How many of the newest merges "undo the merge" looks through for one the
#: turn's client wall allows.
_NEWEST_MAX = 50


def _newest_merge(engine: Any, told: Any = None) -> "tuple[str, int]":
    """``(id, passed)``: the newest merge that can still be undone (any night
    or session) that ``told`` allows (a record -> bool; none: any), and how
    many newer ones it passed over. BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..harness import landing as L

    with session_scope(engine) as db:
        rows = list(db.exec(
            select(L.LandRecord).where(L.LandRecord.state == L.MERGED).where(
                L.LandRecord.undone_at.is_(None))  # type: ignore[union-attr]
            .order_by(L.LandRecord.created_at.desc()).limit(1 if told is None else _NEWEST_MAX)  # type: ignore[attr-defined]
        ).all())
        for row in rows:
            db.expunge(row)
    passed = 0
    for row in rows:
        if told is None or told(row):
            return str(row.id), passed
        passed += 1
    return "", passed


def _merge_place(row: Any) -> Any:
    """What the client wall reads of one merge record: the folder it merged
    in, and its steps' titles (and the stopped one's) for named attribution.
    Pure."""
    from . import records_day_wall as DW
    from ..harness import landing as L

    steps = [s for s in L._loads(getattr(row, "steps_json", ""), []) if isinstance(s, dict)]  # noqa: SLF001
    stopped = L._loads(getattr(row, "stopped_json", ""), {})  # noqa: SLF001
    titles = [str(s.get("title") or "") for s in steps] + [str(stopped.get("title") or "")]
    return DW.Place(folders=(str(getattr(row, "folder", "") or ""),),
                    text=" \n ".join(t for t in titles if t))


def _merge_wall(platform: Any, turn_wall: "tuple[Any, bool]") -> Any:
    """The turn's ``records_day_wall.DayWall`` (BLOCKING: the client map);
    ``None`` when it could not be made (unsure: nothing told)."""
    from . import records_day_wall as DW
    from .records_build import _engine

    turn, phone = turn_wall
    try:
        return DW.DayWall.of(_engine(platform), turn, phone=phone)
    except Exception:  # noqa: BLE001 — unsure: not told
        log.warning("a merge could not be checked against the client wall", exc_info=True)
        return None


def _merge_left(walled: Any, n: int) -> str:
    from . import records_day_wall as DW

    if walled is None:
        return DW.left_out_words(n, "merge", in_client=False, wall_ok=False)
    return walled.left(n, "merge")


def _pick_merge(platform: Any, turn_wall: "tuple[Any, bool]", rid: str) -> "tuple[str, str]":
    """H-38 review 2: ``(id, held)`` of the merge an Undo acts on, through
    the turn's client wall. Named by its id: itself, or ``("", <the count>)``
    when the wall refuses it. None named: the newest merge the turn may be
    told about, or ``("", <the count>)`` when it passed over only refused
    ones (``("", "")``: no merge at all). Never names whose work it was.
    BLOCKING; never raises (unsure: held)."""
    from ..harness import landing as L

    walled = _merge_wall(platform, turn_wall)
    engine = platform.engine

    def told(row: Any) -> bool:
        if walled is None:
            return False
        return bool(walled.told([_merge_place(row)])[0])

    try:
        if rid:
            row = L.get_record(engine, rid)
            if row is None:
                return rid, ""  # the plan says there is no such merge
            return (rid, "") if told(row) else ("", _merge_left(walled, 1))
        got, passed = _newest_merge(engine, told)
    except Exception:  # noqa: BLE001 — unsure: held
        log.warning("the merge to undo could not be checked against the client wall", exc_info=True)
        return "", _merge_left(None, 1)
    if not got and passed:
        return "", _merge_left(walled, passed)
    return got, ""


class NightLandUndoTool(Tool):
    """25-c: Undo a merge the way its plan says (asks every time)."""

    name = UNDO
    description = (
        "Undo a merge Iron Jarvis made (Merge all that passed, the board's or chat's): `merge_id` the merge "
        "(night_land's answer names it; empty = the newest merge that can be undone). The user sees which Undo "
        "it gets on the card (put the branch back exactly, or add commits that reverse it) and says yes first. "
        "Only when the user asked to undo a merge."
    )
    input_schema = {"type": "object", "properties": {"merge_id": {"type": "string"}}}

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def _plan(self, args: Any) -> "tuple[dict[str, Any] | None, str]":
        from ..daemon.routes import night_land as NL
        from .records_build import _turn_wall

        if _d(self.platform) is None:
            return None, NEEDS_THE_APP
        engine = self.platform.engine
        rid = str((args or {}).get("merge_id") or "").strip()[:80] if isinstance(args, dict) else ""
        # H-38 review 2: the merge passes the TURN's client wall (its folder,
        # and its steps' titles); "the newest" is the newest it may be told
        # about. A refused one is never read, named nor undone: counted.
        rid, held = await asyncio.to_thread(_pick_merge, self.platform, _turn_wall(), rid)
        if held:
            return None, f"{held} Nothing was undone."
        if not rid:
            return None, NO_MERGE_YET
        rec = await asyncio.to_thread(_read_record, engine, rid)
        if rec is None:
            return None, NL.NO_SUCH_MERGE
        undo = rec.get("undo") or {}
        # The plan's refusal names the repository or the checkout by its
        # folder ("Your checkout of main at <folder> has changes…"): a merge
        # of Local only work keeps it home in such a turn.
        home = _record_private(rec) and _withhold()
        if rec.get("undone"):
            return None, (UNDONE_ALREADY if home else rec.get("undo_words") or UNDONE_ALREADY)
        if not undo.get("how") or undo.get("how") == "refused":
            if home:
                return None, LOCAL_ONLY_NOT_UNDONE.format(where=where(rec.get("night")))
            return None, str(undo.get("words") or "That merge cannot be undone.")
        return rec, ""

    @staticmethod
    def _words(rec: dict[str, Any]) -> str:
        n = int(rec.get("merged") or 0)
        into = rec.get("into") or rec.get("base")
        if _record_private(rec) and _withhold():
            into = f"{rec.get('base') or 'its branch'} in {LOCAL_ONLY_FOLDER}"
        return (f"Undo the merge of {n} branch{'es' if n != 1 else ''} into {into}: "
                f"{(rec.get('undo') or {}).get('words') or ''}")

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        key = json.dumps([str(getattr(ctx, "thread_id", "") or ""),
                          str((args or {}).get("merge_id") or "").strip() if isinstance(args, dict) else ""])
        try:
            rec, _why = await self._plan(args)
        except Exception:  # noqa: BLE001
            log.warning("the merge's Undo card could not be read", exc_info=True)
            rec = None
        if rec is None:
            with _LOCK:
                _UNDO_CARDS.pop(key, None)
            return SpendCheck(ask=False)
        _keep(_UNDO_CARDS, key, (str(rec["id"]), str(rec["undo"]["how"])))
        return SpendCheck(ask=True, words=self._words(rec), once_only=True, attended_only=True)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        key = json.dumps([str(getattr(ctx, "thread_id", "") or ""),
                          str((args or {}).get("merge_id") or "").strip() if isinstance(args, dict) else ""])
        with _LOCK:
            shown = _UNDO_CARDS.pop(key, None)
        return await _kept_home(self._run(args, shown), "the Undo of a merge from chat")

    async def _run(self, args: dict[str, Any], shown: "tuple[str, str] | None") -> ToolResult:
        from ..daemon.routes import night_land as NL

        rec, why = await self._plan(args)
        if shown is None:
            return ToolResult(ok=False, error=why or NO_UNDO_CARD)
        if rec is None:
            return ToolResult(ok=False, error=why)
        if (str(rec["id"]), str(rec["undo"]["how"])) != shown:
            return ToolResult(ok=False, error=UNDO_CHANGED.format(words=self._words(rec)))
        done = await NL.undo(_d(self.platform), shown[0], shown[1])
        if not isinstance(done, dict):
            # 25-a's refusal names a busy task by its title ("'Add c' is
            # still answering"), a clash by the task's title, the plan by a
            # folder: a merge of Local only work keeps it home in such a turn.
            if _record_private(rec) and _withhold():
                return ToolResult(ok=False, error=LOCAL_ONLY_NOT_UNDONE.format(where=where(rec.get("night"))))
            return ToolResult(ok=False, error=str(_body(done).get("detail") or "Nothing was undone."))
        return ToolResult(ok=True, output=str(done.get("undo_words") or "Undone."),
                          data={"merge_id": shown[0], "how": shown[1], "night": str(done.get("night") or "")})


def merge_tools(platform: Any) -> list[Tool]:
    return [NightLandPreviewTool(platform), NightLandTool(platform), NightLandUndoTool(platform)]


# --------------------------------------------------------------------------- #
# the words that arm them (pure, linear: bounded repeats)
# --------------------------------------------------------------------------- #

#: "merge last night's work", "merge what passed", "land last night's work",
#: "merge the coding session's branch", "merge my branches into main". Never
#: "merge these PDFs", "merge cells", "merge two spreadsheets", "we land at
#: nine", "the branch office".
_MERGE_ASK = re.compile(
    r"\b(?:merge|land)\b[^\n.?!]{0,60}?"
    r"\b(?:last\s+night|overnight|night['’]?s\s+(?:work|tasks?|branch(?:es)?)|night\s+(?:tasks?|work|shift)"
    r"|branch(?:es)?(?!\s+offices?)|coding\s+(?:sessions?|work|tasks?)|(?:what|that|which|tasks?)\s+passed"
    r"|passing\s+(?:tasks?|branch(?:es)?|work)|ready\s+to\s+review)\b"
    r"|\bmerge\b[^\n.?!]{0,60}?\binto\s+(?:main|master|develop|dev|trunk)\b"
    r"|\bmerge\s+all\s+that\s+passed\b",
    re.IGNORECASE,
)
#: "undo the merge", "undo last night's merge", "reverse that merge".
_UNDO_ASK = re.compile(
    r"\b(?:undo|revert|reverse|roll\s+back|take\s+back|put\s+back)\b[^\n.?!]{0,40}?\bmerge\b",
    re.IGNORECASE,
)
#: "what would be merged", "what can I merge" — a question about a merge.
_MERGE_LOOK = re.compile(
    r"\b(?:what|which|anything)\b[^\n.?!]{0,40}?\b(?:merge|merged|merging)\b",
    re.IGNORECASE,
)
#: A merge that names a coding session or a branch (not only a night): the
#: board's reader comes too, because it names each card that can be merged
#: (``harness/board.words``), and a session is merged by its card.
_NAMES_A_SESSION = re.compile(r"\b(?:sessions?|branch(?:es)?|build|ready\s+to\s+review)\b", re.IGNORECASE)
#: The board's reader (``records_build.CodingBoardTool``).
BOARD = "coding_board"


def merge_tools_for(text: str) -> list[str]:
    """The merge tools a chat message asks for. An order to merge arms the
    preview and the merge; an order to undo a merge arms the Undo; a QUESTION
    keeps only the preview ("what would last night's merge do?"). A merge
    that names a session or a branch also arms the board's reader
    (``coding_board``), which names the card of each one that can be merged.
    Never raises; a message with no merge word arms nothing. Pure."""
    from . import records as R

    try:
        t = str(text or "")[:4000]
        if "merg" not in t.lower() and "land" not in t.lower():
            return []
        out: list[str] = []
        question = R.is_question(t)
        if _UNDO_ASK.search(t) is not None and not question:
            out.append(UNDO)
        if _MERGE_ASK.search(t) is not None:
            out += [PREVIEW] if question else [PREVIEW, MERGE]
        elif question and _MERGE_LOOK.search(t) is not None and (
                "night" in t.lower() or "branch" in t.lower() or "coding" in t.lower()):
            out.append(PREVIEW)
        if PREVIEW in out and _NAMES_A_SESSION.search(t) is not None:
            out.append(BOARD)
        return list(dict.fromkeys(out))
    except Exception:  # noqa: BLE001 — a matcher fault arms nothing
        log.debug("merge arming failed", exc_info=True)
        return []


__all__ = [
    "MERGE", "NAMES", "PREVIEW", "UNDO", "NightLandPreviewTool", "NightLandTool", "NightLandUndoTool", "card_of",
    "merge_tools", "merge_tools_for", "night_line", "preview_words", "where",
]
