"""The Improvements inbox from chat (v1.506.0, north-star plan 6.2).

The Improvements page (``GET /improvements``, ``inbox/collect.py``) lists every
suggestion Iron Jarvis is waiting on the user to answer, and each item names
its OWN accept and decline routes. Chat had no way in: "what suggestions are
waiting?" and "keep the one about my email tone" found no tool, no door and no
lookup line. Two tools close that:

* ``suggestion_list`` (allow, reads only): the same one read the page makes
  (``collect``), as numbered lines with each item's id. A suggestion's words
  can come from a model or an agent run, so the output is fenced as outside
  text (``returns_untrusted_content``).
* ``suggestion_answer`` (ASK: the approval card every time): answers ONE
  item, by its id, THROUGH THAT ITEM'S OWN ROUTE (the very path and body the
  page presses, dispatched in-process to the app's router by
  ``daemon/routes/improvements.answer_through_route``), so the inbox still
  decides nothing itself and every rule a route enforces holds here too. An
  accept the page takes in two presses (``confirm``: it starts a task, creates
  a tool, deletes or rewrites notes) is the card's question, and the card
  says what it will do. An item that cannot be answered here (an offer to stop
  asking, an accept the route would refuse right now) is refused in words and
  the reply's door opens the page.

Both tools' success opens the Improvements page (``daemon/doors``).

18-a (``improve/results``): the RESULTS of changes the owner already
accepted. ``suggestion_list`` lists them under their own heading after the
waiting ones, and ``change_results`` (allow, reads only) answers "did that
change help?": each result's words are built by code from the numbers, and a
table that cannot be read is said, never answered as "no results".
18-c: every chat reader of a result tells it through ``result_title`` and
``result_words``: each walled kind only where its own wall lets the turn be
told it (``wall_results``, ``RESULT_WALLS``: a lesson by its folder, a kept
preference from what went wrong or a reflection through
``preferences.told_lessons``), an extension's ask said only in Local only
chats only to a turn that stays home.

18-b: a result that may be making things worse is answered like a
suggestion: ``suggestion_answer`` with its result id (``coach:…``) and the
answer ``undo`` ("Undo this change") or ``keep`` ("Keep it"), on the card,
THROUGH THE RESULT'S OWN ROUTE (``POST /changes/results/{id}/undo|keep``):
the route is the only caller of the undo, so chat undoes nothing the page
could not. A result with no way back here is refused in words and opens
Improvements.

17-b (the night review, ``improve/night_review``): ``suggestion_list`` with
``from_last_night`` answers "what did you find last night?": only the waiting
suggestions LAST night's review made (``extra.night``), each with why it was
made. "Run the night review now" arms ``night_review_run``
(``improve/tools``), never on a question.

21-a (``improve/self_fix``): a fix to Iron Jarvis itself is listed with the
one sentence that says why Fix it tonight waits, and ``suggestion_list`` with
``report`` (its id) gives its masked problem report, the text the page's
"Copy the report" copies, so chat and the phone reach it too.

21-b review: a listed item that waits for nothing (a fix queued for tonight,
or running: :func:`waits_for_nothing`) is in no count of ``suggestion_list``,
as on the page and in the daemon's ``total``: the header is that total, "The
other N" counts only the waiting items not shown, ``from_last_night`` counts
the same way, and those items follow under :data:`STANDING_HEAD`.

20-c (``capability_search/misses.note_text``): the notes kept for the next
version are listed last, under :data:`NOTED_HEAD` (they wait for nothing);
``suggestion_list`` with ``note`` (its id) gives one's note for the makers,
the text the page's "Copy for the makers" copies (Local only ways only to a
turn that stays on this network). ``suggestion_answer`` accept on one is
Build it tonight, through the note's own route, on a card where someone
can be asked (:meth:`SuggestionAnswerTool._build_card`); a note has no
decline.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections import OrderedDict
from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

log = logging.getLogger(__name__)

LIST = "suggestion_list"
ANSWER = "suggestion_answer"
#: 18-a: the results of the changes the owner accepted.
RESULTS = "change_results"
#: The page every suggestion is answered on.
HREF = "/improvements"

#: Lines one list shows at most (the page has the rest).
LIST_MAX = 30
#: Results ``suggestion_list`` adds under their own heading at most.
LIST_RESULTS_MAX = 10
ANSWERS = ("accept", "decline")
#: 18-b: the two answers of a result that may be making things worse.
RESULT_ANSWERS = ("undo", "keep")

NOTHING_WAITING = "No suggestion is waiting for an answer."
#: 21-b review: the heading of the listed items that wait for no answer (a
#: fix queued for tonight or running), after those that do; never counted.
STANDING_HEAD = "Also on the list, with nothing to answer now:"
#: Intent-first release 6: the heading of the ways the user asked that did
#: the job (kept on this PC; each forgotten with suggestion_answer decline).
ASKED_HEAD = ("How the user asked for things, kept on this PC from replies that did the job (to forget one, or "
              "all with the \"asked:all\" line, answer it \"decline\" with suggestion_answer):")
NO_ROUTE = "Iron Jarvis can only answer a suggestion while its window is running."
RESULTS_HEAD = "Results of changes you accepted (counted from Iron Jarvis's own records):"
NO_RESULTS = (
    "No change you accepted in the last 60 days has a result yet. A change to an agent's instructions, a "
    "skill or a working habit gets one within a day of your accept, and its numbers once there is enough "
    "work on both sides."
)
RESULTS_UNREADABLE = "The results of changes you accepted could not be read just now."
#: 21-a: "Copy the report" of a fix to Iron Jarvis itself, from chat.
REPORT_LEAD = "The problem report of “{}”, the same text Copy the report gives on the Improvements page:"
REPORT_GONE = ("No fix to Iron Jarvis itself {!r} is waiting now (it may have been answered), so it has no report "
               "to copy. Call suggestion_list.")
REPORT_UNREADABLE = "The problem report could not be read just now."
#: 20-c: the kept notes for the next version, and "Copy for the makers".
NOTED_HEAD = ("Notes for the next version: things the user asked for that Iron Jarvis can't do yet, kept on this "
              "PC (nothing to answer; the user copies one for the makers and sends it themselves):")
NOTE_LEAD = ("The note for the makers, the same text Copy for the makers gives on the Improvements page. Show it "
             "to the user whole, in one block they can copy: the user sends it themselves, Iron Jarvis sends "
             "nothing.")
#: H-31: said instead of :data:`NOTE_LEAD` by a chat that is not Local only
#: when the note it is given leaves out ways said only in Local only chats
#: (the page's note keeps them, so it is not the same text).
NOTE_LEAD_LOCAL_LEFT_OUT = (
    "The note for the makers, without the ways this request was put only in Local only chats: this chat is not "
    "Local only, so those are not given here, and Copy for the makers on the Improvements page gives the note "
    "with them. Show it to the user whole, in one block they can copy: the user sends it themselves, Iron "
    "Jarvis sends nothing."
)
NOTE_GONE = "No note for the next version {!r} is on the list now, so there is nothing to copy."
#: H-28 review round 2: said only when the ways held back are Local only ones
#: (the same note, with Local only ways allowed, has something to copy);
#: any other reason gives ``misses.NOTHING_TO_COPY``, which names them all.
NOTE_HOME_ONLY = (
    "The ways this request was put that can be copied were said only in Local only chats, so they cannot be "
    "given here. Copy for the makers on the Improvements page gives it to the user."
)
NOTE_NO_DECLINE = ("{} is a note the user kept for the next version: it has no Not needed. Its one answer is "
                   "accept (Build it tonight).")
NOTE_NOTHING_TO_BUILD = "Nothing to build now."
#: 21-b review: a fix whose press is no longer the one its card named.
FIX_CHANGED = (
    "This fix changed while the card waited, so nothing was done: call suggestion_list to see what it offers now."
)
#: How many cards' presses are remembered (the newest; one message rarely
#: carries more than a few).
_CARDED_KEEP = 64
#: The route each press of a fix's item takes (``inbox/collect.self_fix_item``).
_FIX_PRESS_BY_PATH = (("/queue", "queue"), ("/decline", "not_now"), ("/keep", "keep"), ("/throw-away", "throw"))


def _fix_press(press: "dict[str, Any] | None") -> str:
    """Which press of a fix's item ``press`` is, read from its own route
    (``improve/self_fix.PRESS_*``); "" for none."""
    path = str((press or {}).get("path") or "") if isinstance(press, dict) else ""
    return next((name for tail, name in _FIX_PRESS_BY_PATH if path.endswith(tail)), "")


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def _read(platform: Any) -> "dict[str, Any] | None":
    """The inbox, as the page reads it. BLOCKING. None with no running app."""
    from .collect import collect

    d = _d(platform)
    if d is None:
        return None
    return collect(d)


def chat_title(it: dict[str, Any]) -> str:
    """The item's title as THIS turn's model may be told it. 20-a: a request
    whose words were said only in Local only chats (``extra.chat_title``) is
    named only to a turn that itself stays on this network
    (``egress.may_recall_local_only_chats``, the work record's rule); any
    other turn, and an unsure one, gets the neutral line."""
    title = str(it.get("title") or "")
    extra = it.get("extra") if isinstance(it.get("extra"), dict) else {}
    if extra.get("walled"):
        return WALLED_TITLE
    if not extra.get("local_only"):
        return title
    try:
        from ..providers.egress import may_recall_local_only_chats

        if may_recall_local_only_chats():
            return title
    except Exception:  # noqa: BLE001 — unsure: the words stay home (fail closed)
        pass
    return str(extra.get("chat_title") or "a request made in a Local only chat")


#: 03-a: what a turn the client wall keeps from a suggestion's folder is told.
WALLED_TITLE = "a suggestion about work in a client's folder (its words are on the Improvements page)"


def wall_noticed(platform: Any, items: list[dict[str, Any]]) -> None:
    """Next leaps 03-a: a suggestion Iron Jarvis noticed in the owner's work
    is told to THIS turn's model only where the client wall lets the turn be
    told about that folder (``wall.may_tell``, as the work block); any other
    is named neutrally (``extra.walled``). Unsure: neutral (fail closed)."""
    noticed = [it for it in items if it.get("kind") == "noticed"]
    if not noticed:
        return
    try:
        from ..workmap.clients import store, wall

        turn = wall.current()
        cmap = store.load_wall_map(platform.engine)
        verdicts = [
            wall.may_tell(turn, cmap, folder=str((it.get("extra") or {}).get("folder") or ""),
                          title=str(it.get("title") or ""))
            for it in noticed
        ]
    except Exception:  # noqa: BLE001 — unsure: told neutrally
        verdicts = [False] * len(noticed)
    for it, ok in zip(noticed, verdicts):
        if not ok:
            it["extra"] = {**(it.get("extra") or {}), "walled": True}


def waits_for_nothing(it: dict[str, Any]) -> bool:
    """21-b: a listed item that waits for no answer (``extra.
    waits_for_nothing``: a fix queued for tonight, or running). The daemon's
    ``total`` and the page leave it out of every count; so does chat."""
    extra = it.get("extra")
    return isinstance(extra, dict) and extra.get("waits_for_nothing") is True


def _line(n: int, it: dict[str, Any], label: str) -> str:
    bits = [f"{n}. [{it.get('id')}] {label}: {chat_title(it)}"]
    if it.get("about"):
        bits.append(f"(about {it['about']})")
    asked = (it.get("extra") or {}).get("asked") if it.get("kind") == "missing" else None
    if isinstance(asked, list) and asked:
        # 20-a: when it was asked for (the owner's own words stay on the
        # Improvements page, D-20.1).
        bits.append(f"(asked on {', '.join(str(a) for a in asked[-6:])})")
    exts = (it.get("extra") or {}).get("extensions") if it.get("kind") == "missing" else None
    names = [str(e.get("name") or e.get("id")) for e in exts or () if isinstance(e, dict) and e.get("id")]
    if names:
        # 20-b: the Directory extensions that can do it, as the Improvements
        # page names them (names from the built-in list); connecting one is
        # the Directory's own step, never chat's.
        bits.append(f"({'; '.join(names)} in the Directory can do it: each is connected there, not from chat)")
    acc, dec = it.get("accept"), it.get("decline")
    if it.get("kind") == "missing_note":
        return " ".join(bits + [_note_options(it)])
    fix_extra = (it.get("extra") or {}) if it.get("kind") == "self_fix" else {}
    if fix_extra.get("waits_for_nothing"):
        # 21-b: a fix queued for tonight (or running) waits for nothing.
        bits.append(f"— {str(it.get('why') or '').strip()} Nothing to answer now.".replace("—  ", "— "))
        return " ".join(bits)
    if fix_extra.get("review"):
        # 21-b: what its night task did, read from its record, and where to
        # read the change (its coding session).
        bits.append(f"({str(it.get('why') or '').strip()} Review the change in its coding session in Chat › Code.)")
    if acc is None and dec is None:
        bits.append("— answered only on its own page, not from chat.")
    else:
        opts = []
        if acc:
            word = acc.get("label") or "Accept"
            if acc.get("blocked"):
                word += f" (cannot right now: {acc['blocked']})"
            elif fix_extra and acc.get("note"):
                # 21-b: what Fix it tonight (or Keep the branch) does, before the card.
                word += f" ({acc['note']})"
            opts.append(f"accept = {word}")
        if dec:
            said = f" ({dec['note']})" if fix_extra.get("review") and dec.get("note") else ""
            opts.append(f"decline = {dec.get('label') or 'Decline'}{said}")
        if isinstance(it.get("stop"), dict):
            # 03-a: the third answer of a suggestion noticed in the work.
            opts.append(f"{it['stop'].get('label') or 'Stop suggesting this kind'} = decline with stop_kind true")
        if isinstance((it.get("extra") or {}).get("rehearse"), dict):
            # 19-b: an offered schedule can be rehearsed first (06-a).
            opts.append(f"rehearse first = the rehearse tool with kind offer and name {it.get('id')}")
        if (it.get("extra") or {}).get("report_path"):
            # 21-a: "Copy the report" of a fix to Iron Jarvis itself, in chat.
            opts.append(f"copy the report = suggestion_list with report {it.get('id')}")
        bits.append("— " + "; ".join(opts) + ".")
    return " ".join(bits)


def _note_options(it: dict[str, Any]) -> str:
    """20-c: a kept note's options in chat: Copy for the makers (the list's
    ``note``), and Build it tonight (accept), why it waits, or where its
    build stands."""
    extra = it.get("extra") if isinstance(it.get("extra"), dict) else {}
    opts = [f"copy for the makers = suggestion_list with note {it.get('id')}"]
    acc = it.get("accept")
    if isinstance(acc, dict):
        word = str(acc.get("label") or "Build it tonight")
        if acc.get("blocked"):
            word += f" (cannot right now: {acc['blocked']})"
        elif acc.get("note"):
            word += f" ({acc['note']})"
        opts.append(f"accept = {word}")
    tail = str(extra.get("build_words") or extra.get("no_build") or "").strip()
    return "— " + "; ".join(opts) + "." + (f" {tail}" if tail else "")


#: 03-d: the heading of the kinds of suggestion the user stopped.
STOPPED_HEAD = "Kinds you stopped"

#: 17-b: "what did you find last night?" when last night's review left
#: nothing that still waits, and when the review is not on.
LAST_NIGHT_NOTHING = "Last night's review has nothing waiting for you."
LAST_NIGHT_NOT_ON = (
    "The night review is not on, so nothing was reviewed last night. It can be turned on in Settings › "
    "Memory & you › Night review, or run once now (night_review_run)."
)


def _last_night_key(platform: Any) -> "tuple[str, str]":
    """``(night, skipped words)`` of LAST night's review (``night_review.
    last_night``), ``("", "")`` when it has no record. BLOCKING."""
    from ..improve import night_review as NR

    row = NR.last_night(platform.engine, platform.config, NR.now_local())
    if row is None:
        return "", ""
    skipped = f"Skipped: {row.skipped_why}." if row.state == NR.SKIPPED and row.skipped_why else ""
    return str(row.night), skipped


class SuggestionListTool(Tool):
    name = LIST
    description = (
        "List the suggestions Iron Jarvis is waiting on the user to accept or decline (the "
        "Improvements page): preferences it noticed, names that may be clients, skill drafts, "
        "changes to an agent's instructions, working habits, lessons from coding sessions, memory "
        "tidy-ups, requests for a tool, offers to run a repeated task by itself on a schedule, things the "
        "user asked for that Iron Jarvis can't do yet, fixes to Iron Jarvis's own code (each says why Fix it "
        "tonight waits), things it noticed in the user's work (an open item "
        "that has waited, work that did not finish, new files in a folder, mail waiting for a reply, a "
        "meeting coming up, and the offer to turn each of the last two on), and "
        "things it wants to do on its own, requests that went wrong though Iron Jarvis has what they needed, "
        "and the ways the user asked for things that a reply did (kept on this PC; answer one \"decline\" "
        "to forget it: \"forget how I asked for X\"). Each line has the "
        "suggestion's id in brackets; answer one with suggestion_answer. `from_last_night` true lists "
        "only what last night's review made, each with why it was made (\"what did you find last "
        "night?\"). `report` with the id of a fix to Iron Jarvis itself gives that fix's problem report "
        "instead (Copy the report: masked, for a coding agent; show it to the user whole, in one block they "
        "can copy). The notes the user kept for the next version (things Iron Jarvis can't do yet) are listed "
        "last; `note` with one's id gives its note for the makers (Copy for the makers: the request, how often "
        "it was asked and the words Iron Jarvis looked it up with; the user sends it, Iron Jarvis sends "
        "nothing). Reads only."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "from_last_night": {
                "type": "boolean",
                "description": "Only the suggestions last night's review made that still wait, each with why.",
            },
            "report": {
                "type": "string",
                "description": "The id of a fix to Iron Jarvis itself (\"self_fix:…\", as the list shows it): "
                               "give its problem report (Copy the report) instead of the list.",
            },
            "note": {
                "type": "string",
                "description": "The id of a note for the next version (\"missing_note:…\", as the list shows "
                               "it): give its note for the makers (Copy for the makers) instead of the list.",
            },
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True
    replay = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        got = await asyncio.to_thread(_read, self.platform)
        if got is None:
            return ToolResult(ok=False, error=NO_ROUTE)
        from .collect import LABELS

        from .collect import KIND_ASKED, KIND_NOTED, QUIET_KINDS

        everything = list(got.get("items") or [])
        # Intent-first release 6: the ways the user asked that did the job
        # wait for nothing; they are listed under their own heading below.
        # 20-c: so do the notes kept for the next version, under theirs.
        items = [i for i in everything if str(i.get("kind") or "") not in QUIET_KINDS]
        asked = [i for i in everything if str(i.get("kind") or "") == KIND_ASKED]
        notes = [i for i in everything if str(i.get("kind") or "") == KIND_NOTED]
        nid = str((args or {}).get("note") or "").strip()
        if nid:
            return await self._note(notes, nid)
        await asyncio.to_thread(wall_noticed, self.platform, items)
        unreadable = [str(u.get("label") or "") for u in got.get("unreadable") or [] if isinstance(u, dict)]
        rid = str((args or {}).get("report") or "").strip()
        if rid:
            return await self._report(items, rid)
        if (args or {}).get("from_last_night") is True:
            return await self._last_night(items, unreadable, LABELS)
        # 21-b review: a listed item that waits for nothing (a fix queued for
        # tonight, or running) is in no count: the header is the daemon's own
        # total of what waits for an answer (never len(items)), and those
        # items follow under their own heading.
        asks = [i for i in items if not waits_for_nothing(i)]
        standing = [i for i in items if waits_for_nothing(i)]
        lines: list[str] = []
        if not asks:
            lines.append(NOTHING_WAITING)
        else:
            total = max(int(got.get("total") or 0), len(asks))
            shown = min(len(asks), LIST_MAX)
            lines.append(f"{total} suggestion{'s' if total != 1 else ''} waiting for an answer:")
            for n, it in enumerate(asks[:LIST_MAX], 1):
                lines.append(_line(n, it, LABELS.get(str(it.get("kind") or ""), "Suggestion")))
            if total > shown:
                lines.append(f"(The other {total - shown} are on the Improvements page.)")
        if unreadable:
            # A store that could not be read is never "nothing waiting".
            lines.append("Could not be read just now, so there may be more: " + ", ".join(unreadable) + ".")
        if standing:
            lines.append(STANDING_HEAD)
            first = min(len(asks), LIST_MAX) + 1
            for n, it in enumerate(standing[:LIST_MAX], first):
                lines.append(_line(n, it, LABELS.get(str(it.get("kind") or ""), "Suggestion")))
        # 18-a: the results of changes already accepted, under their own
        # heading (they wait for nothing, so they are in no count above).
        results = [r for r in got.get("results") or [] if isinstance(r, dict)]
        if results:
            await asyncio.to_thread(wall_results, self.platform, results)
            lines.append("")
            lines.append(RESULTS_HEAD)
            lines += [result_line(n, r) for n, r in enumerate(results[:LIST_RESULTS_MAX], 1)]
            if len(results) > LIST_RESULTS_MAX:
                lines.append(f"(The other {len(results) - LIST_RESULTS_MAX} are on the Improvements page; "
                             f"{RESULTS} lists them all.)")
        # 03-d: the kinds of suggestion the user stopped (they wait for
        # nothing, so they are in no count above), each with its setting.
        stopped = [k for k in got.get("stopped_kinds") or [] if isinstance(k, dict) and k.get("setting")]
        if stopped:
            lines.append("")
            lines.append(STOPPED_HEAD + ": " + "; ".join(
                f"{k.get('about') or k.get('kind')} (Suggest again = turn the setting {k['setting']} on)"
                for k in stopped) + ".")
        if asked:
            lines.append("")
            lines.append(ASKED_HEAD)
            lines += [_line(n, it, "Kept") for n, it in enumerate(asked[:LIST_MAX], 1)]
        if notes:
            lines.append("")
            lines.append(NOTED_HEAD)
            lines += [_line(n, it, "Note") for n, it in enumerate(notes[:LIST_MAX], 1)]
        rows = [
            {"id": it.get("id"), "kind": it.get("kind"), "title": chat_title(it)}
            for it in (asks[:LIST_MAX] + standing[:LIST_MAX] + asked[:LIST_MAX] + notes[:LIST_MAX])
        ]
        return ToolResult(ok=True, output="\n".join(lines), data={"suggestions": rows, "total": got.get("total", 0)})

    async def _last_night(self, items: list[dict[str, Any]], unreadable: list[str],
                          labels: dict[str, str]) -> ToolResult:
        """17-b: "what did you find last night?" — the waiting suggestions
        LAST night's review made (each item's ``extra.night``, the inbox's
        read of the night's record), each with why it was made."""
        try:
            night, skipped = await asyncio.to_thread(_last_night_key, self.platform)
        except Exception:  # noqa: BLE001 — never "nothing" when it could not be read
            return ToolResult(ok=False, error="Last night's review could not be read just now.", data={"door": HREF})
        from ..improve.night_review import enabled

        mine = [
            it for it in items
            if night and isinstance((it.get("extra") or {}).get("night"), dict)
            and str(it["extra"]["night"].get("night") or "") == night
        ]
        # 21-b review: one it made that waits for nothing now (a fix queued
        # for tonight, or running) is not counted as still waiting.
        asks = [it for it in mine if not waits_for_nothing(it)]
        standing = [it for it in mine if waits_for_nothing(it)]

        def told(k: int, it: dict[str, Any]) -> str:
            line = _line(k, it, labels.get(str(it.get("kind") or ""), "Suggestion"))
            why = str((it.get("extra") or {}).get("night", {}).get("why") or "").strip()
            return f"{line} Why: {why}" if why else line

        lines: list[str] = []
        if asks:
            n = len(asks)
            lines.append(f"Last night's review made {n} suggestion{'s' if n != 1 else ''} that still "
                         f"wait{'s' if n == 1 else ''} for an answer ({night}):")
            lines += [told(k, it) for k, it in enumerate(asks[:LIST_MAX], 1)]
        elif not night and not enabled(getattr(self.platform, "config", None)):
            lines.append(LAST_NIGHT_NOT_ON)
        else:
            lines.append(LAST_NIGHT_NOTHING)
            if skipped:
                lines.append(skipped)
        if unreadable:
            lines.append("Could not be read just now, so there may be more: " + ", ".join(unreadable) + ".")
        if standing:
            lines.append(STANDING_HEAD)
            lines += [told(k, it) for k, it in enumerate(standing[:LIST_MAX], min(len(asks), LIST_MAX) + 1)]
        rows = [{"id": it.get("id"), "kind": it.get("kind"), "title": chat_title(it)}
                for it in asks[:LIST_MAX] + standing[:LIST_MAX]]
        return ToolResult(ok=True, output="\n".join(lines),
                          data={"suggestions": rows, "total": len(asks), "night": night})

    async def _note(self, notes: list[dict[str, Any]], nid: str) -> ToolResult:
        """20-c: "Copy for the makers" in chat (and so from the phone): ONE
        kept note's text (``misses.note_text``: the request, its count and the
        lookup's own words, not the user's messages; a way that may repeat
        their words or names a client on their list is left out, a secret
        is hidden, and a name written with a capital partway through is left
        out too).
        A way said only in Local only chats is given only to a turn that
        stays on this network (``egress.may_recall_local_only_chats``)."""
        it = next((i for i in notes if str(i.get("id") or "") == nid), None)
        if it is None:
            return ToolResult(ok=False, error=NOTE_GONE.format(nid), data={"door": HREF})
        from ..capability_search import misses as M

        try:
            from ..providers.egress import may_recall_local_only_chats

            home = bool(may_recall_local_only_chats())
        except Exception:  # noqa: BLE001 — unsure: the Local only ways stay home
            home = False
        try:
            text = await asyncio.to_thread(functools.partial(
                M.note_text, self.platform.engine, str(it.get("ref") or ""), local_only_ok=home))
        except M.NothingToCopy:
            if home:
                return ToolResult(ok=False, error=M.NOTHING_TO_COPY, data={"door": HREF})
            # H-28 review round 2: the page is named only when Local only ways
            # are what was held back (with them, the same note has something
            # to copy); the text read here is never handed on.
            try:
                await asyncio.to_thread(functools.partial(
                    M.note_text, self.platform.engine, str(it.get("ref") or ""), local_only_ok=True))
            except M.NothingToCopy:
                return ToolResult(ok=False, error=M.NOTHING_TO_COPY, data={"door": HREF})
            except (M.NotFound, M.NotNoted):
                return ToolResult(ok=False, error=NOTE_GONE.format(nid), data={"door": HREF})
            except Exception:  # noqa: BLE001 — never a reason given unchecked
                return ToolResult(ok=False, error=M.NOTE_NOT_CHECKED, data={"door": HREF})
            return ToolResult(ok=False, error=NOTE_HOME_ONLY, data={"door": HREF})
        except (M.NotFound, M.NotNoted):
            return ToolResult(ok=False, error=NOTE_GONE.format(nid), data={"door": HREF})
        except Exception:  # noqa: BLE001 — never a note given unchecked
            return ToolResult(ok=False, error=M.NOTE_NOT_CHECKED, data={"door": HREF})
        lead = NOTE_LEAD
        if not home:
            # H-31: "the same text" only when it is: the page's note keeps the
            # ways said only in Local only chats. The text read here is only
            # compared, never handed on.
            try:
                page = await asyncio.to_thread(functools.partial(
                    M.note_text, self.platform.engine, str(it.get("ref") or ""), local_only_ok=True))
            except Exception:  # noqa: BLE001 — unsure: never "the same text"
                page = None
            if page != text:
                lead = NOTE_LEAD_LOCAL_LEFT_OUT
        return ToolResult(ok=True, output=lead + "\n\n" + text, data={"suggestion": nid, "note_chars": len(text)})

    async def _report(self, items: list[dict[str, Any]], rid: str) -> ToolResult:
        """21-a: "Copy the report" in chat (and so from the phone): the masked
        problem report of ONE fix to Iron Jarvis itself that waits, the same
        text the page copies (``improve/self_fix.report``, what the item's own
        ``extra.report_path`` route answers). D-21.3: it may reach the chat's
        model (masked, scanned, no Local only or low-trust work, no client's
        name); it stays fenced as data (``returns_untrusted_content``)."""
        it = next((i for i in items if str(i.get("id") or "") == rid), None)
        if it is None or not (it.get("extra") or {}).get("report_path"):
            return ToolResult(ok=False, error=REPORT_GONE.format(rid), data={"door": HREF})
        from ..improve import self_fix as SF

        try:
            text = await asyncio.to_thread(SF.report, self.platform.engine, str(it.get("ref") or ""))
        except Exception:  # noqa: BLE001 — never an empty report over one that could not be read
            return ToolResult(ok=False, error=REPORT_UNREADABLE, data={"door": HREF})
        if not text.strip():
            return ToolResult(ok=False, error=REPORT_UNREADABLE, data={"door": HREF})
        out = REPORT_LEAD.format(chat_title(it)) + "\n\n" + text
        return ToolResult(ok=True, output=out, data={"suggestion": rid, "report_chars": len(text)})


#: 18-c review: what a turn the client wall keeps from a result is told of
#: it, by kind (a lesson's title names its folder and its words; a
#: preference's title is the owner's own correction, made in a client's
#: chat). The words say only whether it may be making things worse.
RESULT_WALLED_TITLE = "A lesson for coding in a client's folder"
RESULT_WALLED_PREFERENCE = "A preference from a chat in a client's folder"
RESULT_WALLED_ANY = "A change about work in a client's folder"
RESULT_WALLED_WORDS = "Its result is on the Improvements page."
RESULT_WALLED_WORSE = "This change may be making things worse; its numbers are on the Improvements page."
#: …and an extension result whose ask's words were said only in Local only
#: chats (``improve/results.page`` sends the neutral title as ``chat_title``).
RESULT_LOCAL_ONLY_TITLE = "An extension, for a request made in a Local only chat"


def _lessons_told(platform: Any, rows: list[dict[str, Any]]) -> list[bool]:
    """A lesson for coding sessions is about work in ONE folder (its
    ``target``): told only where ``wall.may_tell`` lets the turn be told
    about that folder (03-a's rule, as :func:`wall_noticed`). H-6: the wall
    reads EVERY field a reader tells of it (:data:`LESSON_TOLD_FIELDS`):
    the folder, the title (the lesson's own text) and the words (an undone
    lesson's words quote what its Undo did), so a lesson in a folder no
    client owns whose title or words name a client is told only inside that
    client's wall. RAISES when the client map cannot be read."""
    from ..workmap.clients import store, wall

    turn = wall.current()
    cmap = store.load_wall_map(platform.engine)
    return [wall.may_tell(turn, cmap, folder=str(r.get("target") or ""), title=str(r.get("title") or ""),
                          snippet=str(r.get("words") or ""))
            for r in rows]


#: H-6: the fields of a lesson's result a chat reader tells (``result_title``,
#: ``result_words``, ``_about``'s match on the folder), each read by
#: :func:`_lessons_told`.
LESSON_TOLD_FIELDS = ("target", "title", "words")


def _preferences_told(platform: Any, rows: list[dict[str, Any]]) -> list[bool]:
    """A kept preference whose source is walled (``preferences.
    WALLED_SOURCES``: what went wrong in a chat, a reflection on a run) is
    told only as a prompt is told it: through ``preferences.told_lessons``
    (every chat and run its evidence links must pass the wall). Its record
    is read live; one forgotten since is judged by the source and links its
    way back kept (``undo_change.way_of``); neither read: not told (fail
    closed). Any other source is told as it is. RAISES when the records
    cannot be read."""
    import json
    from types import SimpleNamespace

    from sqlmodel import select

    from ..core.db import session_scope
    from ..improve.models import ChangeResultRecord
    from ..improve.undo_change import loads
    from ..learning.models import LessonRecord
    from ..learning.preferences import told_lessons

    refs = [str(r.get("ref") or "") for r in rows]
    ids = [str(r.get("id") or "") for r in rows]
    with session_scope(platform.engine) as db:
        live = {
            str(pid): SimpleNamespace(source=str(src or ""), text=str(text or ""), evidence_json=ev)
            for pid, src, text, ev in db.exec(
                select(LessonRecord.id, LessonRecord.source, LessonRecord.text, LessonRecord.evidence_json)
                .where(LessonRecord.id.in_(refs))  # type: ignore[attr-defined]
            ).all()
        }
        missing = [i for i, ref in zip(ids, refs) if ref not in live]
        kept = dict(db.exec(
            select(ChangeResultRecord.id, ChangeResultRecord.undo_json)
            .where(ChangeResultRecord.id.in_(missing))  # type: ignore[attr-defined]
        ).all()) if missing else {}
    judged: list[Any] = []
    for rid, ref in zip(ids, refs):
        rec = live.get(ref)
        if rec is None:
            way = loads(kept.get(rid))
            if "source" in way:
                links = [str(x) for x in way.get("links") or [] if isinstance(x, str)]
                rec = SimpleNamespace(source=str(way.get("source") or ""), text=str(way.get("text") or ""),
                                      evidence_json=json.dumps([{"link": x} for x in links]))
        judged.append(rec)
    told = {id(x) for x in told_lessons(platform.engine, [x for x in judged if x is not None])}
    return [x is not None and id(x) in told for x in judged]


#: 18-c review 3: ``(kind, its wall)`` for every kind whose result carries
#: words a wall keeps from some turns (the rules entry lists the others and
#: why they have none).
RESULT_WALLS: tuple[tuple[str, Any], ...] = (
    ("lesson", _lessons_told),
    ("preference", _preferences_told),
)
#: The neutral title of each walled kind.
RESULT_WALLED_TITLES = {"lesson": RESULT_WALLED_TITLE, "preference": RESULT_WALLED_PREFERENCE}


def wall_results(platform: Any, results: list[dict[str, Any]]) -> None:
    """18-c review: a result is told to THIS turn's model only where its
    kind's own wall (:data:`RESULT_WALLS`) lets the turn be told it; any
    other is marked ``walled`` and named neutrally (:func:`result_title`,
    :func:`result_words`). A wall that raises or answers out of step: every
    result of that kind walled (fail closed). BLOCKING."""
    for kind, told in RESULT_WALLS:
        mine = [r for r in results if r.get("kind") == kind]
        if not mine:
            continue
        try:
            verdicts = list(told(platform, mine))
            if len(verdicts) != len(mine):
                raise ValueError("a wall answered out of step")
        except Exception:  # noqa: BLE001 — unsure: told neutrally
            log.warning("change results: the client wall could not judge the %s results; told neutrally", kind,
                        exc_info=True)
            verdicts = [False] * len(mine)
        for r, ok in zip(mine, verdicts):
            if not ok:
                r["walled"] = True


def result_title(r: dict[str, Any]) -> str:
    """A result's title as THIS turn's model may be told it: a walled
    result's neutrally, by its kind (:data:`RESULT_WALLED_TITLES`); an
    extension whose ask was said only in Local only chats (``local_only``)
    only to a turn that itself stays on this network
    (``egress.may_recall_local_only_chats``, 20-a's rule); unsure: neutral."""
    if r.get("walled"):
        return RESULT_WALLED_TITLES.get(str(r.get("kind") or ""), RESULT_WALLED_ANY)
    title = str(r.get("title") or "")
    if not r.get("local_only"):
        return title
    try:
        from ..providers.egress import may_recall_local_only_chats

        if may_recall_local_only_chats():
            return title
    except Exception:  # noqa: BLE001 — unsure: the words stay home (fail closed)
        pass
    return str(r.get("chat_title") or RESULT_LOCAL_ONLY_TITLE)


def result_words(r: dict[str, Any]) -> str:
    """A result's words as THIS turn's model may be told them: a walled
    result's say only whether it may be making things worse (an undone
    preference's words quote it)."""
    if r.get("walled"):
        return RESULT_WALLED_WORSE if r.get("warning") else RESULT_WALLED_WORDS
    return str(r.get("words") or "")


def result_line(n: int, r: dict[str, Any]) -> str:
    """"1. New instructions for research: Since you accepted this on 12
    March, research finished 9 of 10 tasks without help. Before, it was 6 of
    10." (the words are the result's own, built from its numbers). 18-b: a
    result that may be making things worse says how it is answered."""
    line = f"{n}. {result_title(r)}: {result_words(r)}"
    if not r.get("warning"):
        return line
    opts = []
    if isinstance(r.get("undo"), dict):
        opts.append(f"undo = {r['undo'].get('label') or 'Undo this change'}")
    if isinstance(r.get("keep"), dict):
        opts.append(f"keep = {r['keep'].get('label') or 'Keep it'}")
    cannot = r.get("cannot") if isinstance(r.get("cannot"), dict) else None
    tail = f" {cannot.get('words')}" if cannot else ""
    how = f" — [{r.get('id')}] " + "; ".join(opts) + " (suggestion_answer)." if opts else ""
    return line + how + tail


def _results(platform: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """``(results, what the last count could not read)``, as the page reads
    them, each walled kind walled for THIS turn (:func:`wall_results`). BLOCKING;
    RAISES when the results cannot be read."""
    from ..improve import results as R

    rows = R.page(platform.engine)
    wall_results(platform, rows)
    try:
        labels = R.unreadable_labels(R.last_check(platform.engine))
    except Exception:  # noqa: BLE001 — named, never "nothing went wrong"
        labels = [R.LABEL]
    return rows, labels


#: 18-a: the line that names what the last count could not read.
RESULTS_NOT_READ = "Could not be read when Iron Jarvis last counted, so some results are missing or older: {}."


def _about(r: dict[str, Any], about: str) -> bool:
    """``about`` is in the result's name or in its title AS THIS TURN IS
    TOLD IT: a walled lesson's folder, and words said only in Local only
    chats, are never matched (a match would say they are there)."""
    words = about.casefold().strip()
    title = result_title(r)
    if r.get("walled") or title != str(r.get("title") or ""):
        return words in title.casefold()
    target = str(r.get("target") or "").casefold()
    return words in target or words in title.casefold()


class ChangeResultsTool(Tool):
    """18-a: "did that change help?" — the result of each change the owner
    accepted, from Iron Jarvis's own records. Reads only; works without the
    window (it reads the results table, not the inbox)."""

    name = RESULTS
    description = (
        "Say whether a change the user ACCEPTED from the Improvements page helped: for each accepted change to "
        "an agent's instructions, each new or improved skill, each working habit of a team member, each lesson "
        "for coding sessions, each kept preference, each tool Iron Jarvis made, each extension added for "
        "something asked for, each memory tidy-up and each fix to Iron Jarvis (the last 60 days), its result "
        "counted from Iron Jarvis's own records, the tasks before and after the accept (a tidy-up or a fix says "
        "\"Not measured\" and why). `about` (optional) is a name or words from its title (an agent, skill, team "
        "member, tool, extension, coding folder or preference), to show only its changes. Repeat "
        "each result's words as they are: they say \"since\" and \"before\", never \"because\" (the work "
        "itself may have changed), and \"Not enough work yet\" means there is no answer yet. A result that reads "
        "\"This change may be making things worse\" is answered with suggestion_answer (its id, answer \"undo\" "
        "or \"keep\"); nothing is undone without the user's OK. Reads only."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "about": {"type": "string", "description": ("Only the changes to this agent, skill, team member, "
                                                         "tool, extension, coding folder or preference.")},
        },
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    # A habit's words and a skill's name were written by a model: data.
    returns_untrusted_content = True
    replay = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        about = str((args or {}).get("about") or "").strip()[:120]
        try:
            results, not_read = await asyncio.to_thread(_results, self.platform)
        except Exception:  # noqa: BLE001 — never "no results" when they could not be read
            return ToolResult(ok=False, error=RESULTS_UNREADABLE, data={"door": HREF})
        if about:
            results = [r for r in results if _about(r, about)]
        tail = [RESULTS_NOT_READ.format(", ".join(not_read))] if not_read else []
        if not results:
            head = f"No change you accepted about {about!r} has a result yet." if about else NO_RESULTS
            return ToolResult(ok=True, output="\n".join([head, *tail]),
                              data={"results": [], "total": 0, "unreadable": not_read})
        lines = [RESULTS_HEAD] + [result_line(n, r) for n, r in enumerate(results, 1)] + tail
        rows = [
            {"id": r.get("id"), "kind": r.get("kind"), "title": result_title(r), "state": r.get("state"),
             "verdict": r.get("verdict"), "before": r.get("before"), "after": r.get("after"),
             "warning": bool(r.get("warning"))}
            for r in results
        ]
        return ToolResult(ok=True, output="\n".join(lines),
                          data={"results": rows, "total": len(rows), "unreadable": not_read})


class SuggestionAnswerTool(Tool):
    name = ANSWER
    description = (
        "Answer ONE suggestion that waits on the Improvements page: `id` is the id suggestion_list "
        "shows in brackets (for example \"preference:abc123\"), `answer` is \"accept\" (keep, approve, "
        "yes) or \"decline\" (not this, reject, dismiss). It does exactly what the page's own button "
        "does, and the user approves on a card first. Call suggestion_list first when you do not "
        "have the id. For a suggestion Iron Jarvis noticed in the user's work, `stop_kind` true with "
        "answer \"decline\" is \"Stop suggesting this kind\": it also turns that kind of suggestion off. "
        "A result of a change the user accepted that reads \"This change may be making things worse\" "
        "(its id from change_results, for example \"coach:abc123\") is answered \"undo\" (Undo this change: "
        "puts back what was there and says what it did) or \"keep\" (Keep it: the warning goes, the counting "
        "goes on)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The suggestion's id, as suggestion_list shows it."},
            "answer": {"type": "string", "enum": [*ANSWERS, *RESULT_ANSWERS]},
            "stop_kind": {
                "type": "boolean",
                "description": "Only with answer decline, on a suggestion noticed in the user's work: "
                               "also stop suggesting that kind.",
            },
        },
        "required": ["id", "answer"],
    }
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    def __init__(self, platform: Any) -> None:
        self.platform = platform
        #: 21-b review: the press each fix's card was shown for, by (the
        #: message's ``ToolContext.own_id``, the id, the answer), so a fix
        #: that changed while its card waited is never pressed in another
        #: press's place (:data:`FIX_CHANGED`).
        self._carded: "OrderedDict[tuple[str, str, str], str]" = OrderedDict()

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """21-b review: on a fix to Iron Jarvis itself (``self_fix:<id>``) the
        card says what THIS press does, in the words its item shows beside
        it (``improve/self_fix.card_words``): Fix it tonight (a night task in
        the source folder, the night shift's model and plan usage, the masked
        report sent to it) cards every time and only where someone can be
        asked, like queuing any night task (``night_task_add``); Throw it away
        (its copy of the folder to the trash; the page asks twice) cards every
        time; Keep the branch and Not now carry their words and Auto decides
        them as before. "Don't ask" drops each, as it drops every card. A fix
        that cannot be read cards the widest press of that answer. Every
        other suggestion: no opinion (the ask tier's own card)."""
        args = args if isinstance(args, dict) else {}
        sid = str(args.get("id") or "").strip()
        answer = str(args.get("answer") or "").strip().lower()
        if sid.startswith("missing_note:") and answer == "accept" and args.get("stop_kind") is not True:
            return await self._build_card(sid)
        if not sid.startswith("self_fix:") or answer not in ANSWERS or args.get("stop_kind") is True:
            return None
        from ..improve import self_fix as SF

        try:
            row = await asyncio.to_thread(SF.get, self.platform.engine, sid.split(":", 1)[1])
        except SF.NotFound:
            return None  # execute refuses in words: nothing waits under that id
        except Exception:  # noqa: BLE001 — not read: the widest press's card
            log.warning("suggestion_answer: the fix %s could not be read for its card", sid, exc_info=True)
            row = None
        press = SF.press_of(row, answer)
        own = str(getattr(ctx, "own_id", "") or "")
        if own:
            self._carded[(own, sid, answer)] = press
            self._carded.move_to_end((own, sid, answer))
            while len(self._carded) > _CARDED_KEEP:
                self._carded.popitem(last=False)
        if not press:
            return None  # queued, running or answered: execute says so in words
        words = SF.card_words(row, answer)
        if press == SF.PRESS_QUEUE:
            return SpendCheck(ask=True, words=words, dont_ask_skips=True, attended_only=True)
        if press == SF.PRESS_THROW:
            return SpendCheck(ask=True, words=words, dont_ask_skips=True)
        return SpendCheck(ask=True, words=words, dont_ask_skips=True, auto_skips=True)

    async def _build_card(self, sid: str) -> "SpendCheck | None":
        """20-c: Build it tonight on a kept note (a night task in the source
        folder, the night shift's model and plan usage, the note sent to it)
        cards on every press, and only where someone can be asked, as Fix it
        tonight does; "Don't ask" drops it. No card where it would not be
        pressed (no folder named, its build on the list or kept, no such
        note): execute refuses in words."""
        from ..capability_search import misses as M
        from ..improve import self_fix as SF

        gid = sid.split(":", 1)[1]

        def read() -> "dict[str, Any] | None":
            view = M.noted_view(self.platform.engine, gid)
            config = getattr(self.platform, "config", None)
            if view is None or not str(getattr(config, "self_dev_root", "") or "").strip():
                return None
            if not SF.note_builds_again(SF.note_fixes(self.platform.engine, [gid]).get(gid)):
                return None
            # H-31 (review 9): the title is walled as on the Improvements
            # card and in suggestion_list (``collect._noted``): one that may
            # name someone, or that cannot be checked, is left out (the
            # card's words reach an agent run's approval and the phone's
            # one-line preview).
            try:
                walled = M.walled_title(view.get("title"), M._client_tables(self.platform.engine))
            except Exception:  # noqa: BLE001 — unsure: the title stays out (fail closed)
                log.warning("suggestion_answer: the client list could not be read for the note's card", exc_info=True)
                walled = True
            return {**view, "title": ""} if walled else view

        try:
            view = await asyncio.to_thread(read)
        except Exception:  # noqa: BLE001 — not read: the card still asks
            log.warning("suggestion_answer: the note %s could not be read for its card", sid, exc_info=True)
            view = {"title": "", "local_only": True}
        if view is None:
            return None
        title = " ".join(str(view.get("title") or "").split())[:120]
        if view.get("local_only") or not title:
            named = " on a note for the next version"
        else:
            named = f" on “{title}”"
        return SpendCheck(ask=True, words=f"{SF.BUILD_LABEL}{named}: {SF.BUILD_SAYS}", dont_ask_skips=True,
                          attended_only=True)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        sid = str(args.get("id") or "").strip()
        answer = str(args.get("answer") or "").strip().lower()
        own = str(getattr(ctx, "own_id", "") or "")
        carded = self._carded.pop((own, sid, answer), None) if own else None
        if answer in RESULT_ANSWERS:
            return await self._result(sid, answer)
        if answer not in ANSWERS:
            return ToolResult(ok=False, error='answer must be "accept" or "decline" (or, for a result that may '
                                              'be making things worse, "undo" or "keep")')
        if not sid:
            return ToolResult(ok=False, error="say which suggestion: its id from suggestion_list")
        d = _d(self.platform)
        if d is None or getattr(d, "suggestion_app", None) is None:
            return ToolResult(ok=False, error=NO_ROUTE)
        got = await asyncio.to_thread(_read, self.platform)
        items = list((got or {}).get("items") or [])
        it = next((i for i in items if str(i.get("id") or "") == sid), None)
        if it is None:
            return ToolResult(
                ok=False,
                error=f"No suggestion {sid!r} is waiting now (it may have been answered). Call suggestion_list.",
                data={"door": HREF},
            )
        press = it.get(answer)
        if args.get("stop_kind") is True:
            # Next leaps 03-a: "Stop suggesting this kind" (a No plus that
            # kind's switch off), only where the item offers it.
            if answer != "decline" or not isinstance(it.get("stop"), dict):
                return ToolResult(ok=False, error="Only a suggestion Iron Jarvis noticed in your work can "
                                                  "stop its kind, with the answer decline.", data={"door": HREF})
            press = it["stop"]
        if it.get("kind") == "missing_note" and not isinstance(press, dict):
            # 20-c: a kept note has no Not needed; with no Build it tonight it
            # says why (no source folder named) or where its build stands.
            note_extra = it.get("extra") if isinstance(it.get("extra"), dict) else {}
            if answer == "decline":
                return ToolResult(ok=False, error=NOTE_NO_DECLINE.format(sid), data={"door": HREF})
            if note_extra.get("no_build"):
                return ToolResult(ok=False, error=str(note_extra["no_build"]), data={"door": HREF})
            return ToolResult(ok=False, error=f"{NOTE_NOTHING_TO_BUILD} {note_extra.get('build_words') or ''}".strip(),
                              data={"door": HREF})
        fix_extra = (it.get("extra") or {}) if it.get("kind") == "self_fix" else {}
        if not isinstance(press, dict) and fix_extra.get("waits_for_nothing"):
            # 21-b: a fix queued for tonight or running has no answer: say
            # where it stands, never "answered only on its own page".
            return ToolResult(ok=False, error=f"Nothing to answer now. {str(it.get('why') or '').strip()}".strip(),
                              data={"door": HREF})
        if not isinstance(press, dict) and fix_extra.get("review"):
            # 21-b: a night task that committed nothing has no Keep.
            from ..improve import self_fix as SF

            return ToolResult(ok=False, error=f"{SF.NOTHING_TO_KEEP} Its one answer is decline (Throw it away).",
                              data={"door": HREF})
        if not isinstance(press, dict):
            return ToolResult(
                ok=False,
                error="This suggestion is answered only on its own page, not from chat: it widens what runs "
                      "without asking. Point the user to the Improvements page.",
                data={"door": HREF},
            )
        if press.get("blocked"):
            return ToolResult(ok=False, error=f"It cannot be {answer}ed right now: {press['blocked']}",
                              data={"door": HREF})
        if it.get("kind") == "self_fix" and carded is not None and carded != _fix_press(press):
            # 21-b review: the fix changed while its card waited (it ran, or
            # was answered elsewhere): never another press than the card said.
            return ToolResult(ok=False, error=FIX_CHANGED, data={"door": HREF})
        extra_in = it.get("extra") if isinstance(it.get("extra"), dict) else {}
        if answer == "accept" and extra_in.get("page_only_accept"):
            # Problem reports 2c: Send opens a page in the browser for the
            # user to read and submit; chat cannot open it, so it says so
            # and opens Improvements (never "sent" over nothing sent).
            return ToolResult(
                ok=False,
                error="Sending this to the Iron Jarvis team is done on the Improvements page: it opens a "
                      "ready-made report in the browser for the user to read and submit. Nothing was sent.",
                data={"door": HREF},
            )
        if answer == "accept" and it.get("kind") == "notice_offer":
            # 03-c review: turning the mail or the calendar on from chat is a
            # settings change through the tool that asks EVERY time (the
            # setting's floor), never this route, whose card a standing
            # grant could lift.
            key = str(extra_in.get("setting") or "")
            return ToolResult(
                ok=False,
                error=f"Turning this on from chat is a settings change: call config_change_protected with "
                      f"{key or 'the setting'} = true (the user approves on a card, every time). Nothing "
                      "was changed.",
                data={"door": HREF, "setting": key},
            )
        method = str(press.get("method") or "POST").upper()
        path = str(press.get("path") or "")
        if not _OWN_ROUTE.fullmatch(path):
            return ToolResult(ok=False, error="This suggestion's answer has no address chat can use.")
        from ..daemon.routes.improvements import answer_through_route, answer_through_route_full

        await asyncio.to_thread(wall_noticed, self.platform, [it])
        asked: dict[str, Any] = {}
        if it.get("kind") == "noticed" and press is it.get("decline"):
            # 03-d: a No to a suggestion from the record may carry "Stop
            # suggesting this kind?" (the third No in a row): the route's
            # own answer says so, once.
            status, detail, answer_body = await answer_through_route_full(d, method, path, press.get("body") or {})
            asked = answer_body.get("ask_stop") if isinstance(answer_body.get("ask_stop"), dict) else {}
        else:
            status, detail = await answer_through_route(d, method, path, press.get("body") or {})
        title = chat_title(it) or sid
        if not 200 <= status < 300:
            return ToolResult(ok=False, error=f"Not done: {detail or 'the answer was refused'}", data={"door": HREF})
        word = str(press.get("label") or answer.title())
        note = str(press.get("note") or "")
        extra = it.get("extra") if isinstance(it.get("extra"), dict) else {}
        if answer == "accept" and title != str(it.get("title") or "") and "chat_note" in extra:
            # 03-a review 3: told neutrally, so the note names no folder either.
            note = str(extra.get("chat_note") or "")
        out = f"{word}: {title}." + (f" {note}" if note else "")
        data: dict[str, Any] = {"suggestion": sid, "answer": answer, "title": title}
        kind = str(asked.get("kind") or "")
        if kind:
            from ..motivation import notice_learning, notices

            key = notices.SETTING_OF.get(kind, "")
            out += (f" {notice_learning.ask_words(kind)} Ask the user this once, in these words. If they say "
                    f"yes, turn the setting {key} off (a settings change, with Undo); if not, nothing changes.")
            data["ask_stop"] = {"kind": kind, "setting": key}
        door = str((it.get("extra") or {}).get("door") or "") if answer == "accept" else ""
        if door:
            # 03-a: a Yes that starts nothing; the reply's door opens the chat.
            data["door"] = door
        return ToolResult(ok=True, output=out, data=data)

    async def _result(self, rid: str, answer: str) -> ToolResult:
        """18-b: Undo this change or Keep it on a result that may be making
        things worse, THROUGH ITS OWN ROUTE (the press the result names; the
        route is the only caller of the undo). Only while its warning shows."""
        if not rid:
            return ToolResult(ok=False, error="say which result: its id from change_results")
        d = _d(self.platform)
        if d is None or getattr(d, "suggestion_app", None) is None:
            return ToolResult(ok=False, error=NO_ROUTE)
        try:
            results, _labels = await asyncio.to_thread(_results, self.platform)
        except Exception:  # noqa: BLE001 — never "nothing to answer" when it could not be read
            return ToolResult(ok=False, error=RESULTS_UNREADABLE, data={"door": HREF})
        r = next((x for x in results if str(x.get("id") or "") == rid), None)
        if r is None or not r.get("warning"):
            return ToolResult(
                ok=False,
                error=f"No result {rid!r} says the change may be making things worse now (it may have been "
                      "answered). Call change_results.",
                data={"door": HREF},
            )
        press = r.get(answer)
        if not isinstance(press, dict):
            from ..improve.undo_change import WAY_NOT_READ

            cannot = r.get("cannot") if isinstance(r.get("cannot"), dict) else {}
            # A way back merely not read yet is never "can't be undone".
            fallback = WAY_NOT_READ if answer == "undo" else "It cannot be answered that way here."
            return ToolResult(ok=False, error=str(cannot.get("words") or fallback), data={"door": HREF})
        path = str(press.get("path") or "")
        if not _OWN_ROUTE.fullmatch(path):
            return ToolResult(ok=False, error="This result's answer has no address chat can use.")
        from ..daemon.routes.improvements import answer_through_route

        status, detail = await answer_through_route(d, str(press.get("method") or "POST").upper(), path,
                                                    press.get("body") or {})
        title = result_title(r) or rid
        if not 200 <= status < 300:
            return ToolResult(ok=False, error=f"Not done: {detail or 'the answer was refused'}", data={"door": HREF})
        # What it did, in the result's own words now (the route wrote them:
        # "Undone on 3 April. Put back the instructions …").
        said = ""
        try:
            after, _labels = await asyncio.to_thread(_results, self.platform)
            now = next((x for x in after if str(x.get("id") or "") == rid), None)
            said = result_words(now or {}) if answer == "undo" else ""
        except Exception:  # noqa: BLE001 — done; only the words are missing
            said = ""
        if answer == "keep":
            from ..improve.undo_change import KEPT_WORDS

            said = KEPT_WORDS
        out = f"{press.get('label') or answer.title()}: {title}." + (f" {said}" if said else "")
        return ToolResult(ok=True, output=out, data={"result": rid, "answer": answer, "title": title})


#: An item's own route, as ``inbox/collect`` builds it: a path of plain
#: segments (each id is URL-quoted there), never a full address or a query.
_OWN_ROUTE = re.compile(r"/[A-Za-z0-9_\-/%.:]{1,300}")


def suggestion_tools(platform: Any) -> list[Tool]:
    return [SuggestionListTool(platform), SuggestionAnswerTool(platform), ChangeResultsTool(platform)]


# --------------------------------------------------------------------------- #
# the words that bring them to a chat reply
# --------------------------------------------------------------------------- #
#: "what suggestions are waiting?", "show me your suggestions", "the
#: Improvements page", "anything in my inbox from you?" — Iron Jarvis's own
#: suggestions, never "give me suggestions for dinner".
_SUGGESTION_WORDS = re.compile(
    r"\b(?:suggestions?|proposals?)\b[^.!?\n]{0,40}?\b(?:waiting|pending|open|left|to\s+answer|for\s+me"
    r"|you\s+(?:made|have|noticed|left))\b"
    r"|\b(?:your|jarvis['’]?s?|the\s+waiting|waiting|pending)\s+(?:suggestions?|proposals?)\b"
    r"|\bimprovements\s+(?:page|inbox|list)\b|\b(?:open|show|check)\s+(?:me\s+)?(?:the\s+)?improvements\b"
    r"|\bskill\s+drafts?\b"
    # Next leaps 03-a: "what have you noticed in my work?"
    r"|\bnoticed\s+(?:in|about)\s+(?:my|our)\s+work\b",
    re.IGNORECASE,
)
#: "keep the one about my email tone", "decline that one", "accept the
#: second one", "dismiss the suggestion about…": answering an item the reply
#: listed.
_ANSWER_WORDS = re.compile(
    r"\b(?:keep|accept|approve|decline|reject|dismiss|turn\s+down|say\s+(?:yes|no)\s+to)\b[^.!?\n]{0,24}?"
    r"\b(?:(?:the|that|this)\s+(?:one|suggestion|proposal)|the\s+(?:first|second|third|last|next|other)\s+one"
    r"|(?:those|these|them)\s+(?:suggestions?|ones?))\b",
    re.IGNORECASE,
)


#: 18-a: "did that change help?", "has the new skill made a difference?",
#: "the results of the changes I accepted", "is it better since I accepted
#: it": a change Iron Jarvis suggested and the owner accepted. A question
#: about a change TO a thing (an agent's instructions, a skill, a habit), or
#: the results of changes; never "did that help you understand?".
_RESULT_WORDS = re.compile(
    r"\b(?:did|has|have|is|are|was|were)\s+(?:that|the|this|my|those|these|your)\s+(?:[\w'’-]+\s+){0,3}?"
    r"(?:change|changes|edit|edits|skill|skills|habit|habits|instructions?|suggestion|suggestions|lessons?"
    r"|preferences?|extensions?|tools?|tidy[\s-]?ups?|fix|fixes)\b"
    r"[^.!?\n]{0,48}?\b(?:help(?:ed|ing|s)?|work(?:ed|ing|s)?|(?:make|made)\s+(?:a\s+|any\s+)?difference"
    r"|pa(?:y|id)\s+off|improve[ds]?|better|worse)\b"
    r"|\bresults?\s+of\s+(?:the\s+|my\s+|those\s+|these\s+)?(?:changes?|suggestions?)\b"
    r"|\b(?:since|after)\s+I\s+(?:accepted|approved|kept)\s+(?:it|that|this|the|them|those)\b"
    r"|\bchange\s+results?\b",
    re.IGNORECASE,
)


#: 18-b: "undo the change I accepted, it's making things worse", "take back
#: the instructions change you suggested", "keep that change anyway": the
#: answer to a result that may be making things worse (the results, and the
#: answer on a card). Never a bare "undo that" (Activity's own Undo).
_RESULT_ANSWER_WORDS = re.compile(
    r"\b(?:undo|take\s+back|roll\s+back|reverse)\b[^.!?\n]{0,30}?\b(?:change|changes|edit|instructions?|skill|habit"
    r"|lessons?|preferences?)"
    r"\b[^.!?\n]{0,48}?\b(?:I\s+(?:accepted|approved|kept)|you\s+suggested|(?:making|made)\s+(?:things\s+|it\s+)?"
    r"worse)\b"
    r"|\b(?:it['’]?s|that['’]?s|is|was)\s+(?:making|made)\s+(?:things|it)\s+worse\b[^.!?\n]{0,30}?"
    r"\b(?:undo|take\s+(?:it\s+)?back|roll\s+(?:it\s+)?back)\b"
    r"|\bkeep\s+(?:that|the|this)\s+change\b[^.!?\n]{0,30}?\b(?:anyway|even\s+(?:if|though)|worse)\b",
    re.IGNORECASE,
)


#: Next leaps 20-a: "what have I asked for that you couldn't do?", "the things
#: you can't do yet that I asked for": the owner's own asks Iron Jarvis had no
#: feature for (the Improvements kind ``missing``). Always a question: the
#: list only.
_CANT = (
    r"(?:can['’]?t|cannot|can\s+not|couldn['’]?t|could\s+not|weren['’]?t\s+able\s+to|were\s+not\s+able\s+to"
    r"|aren['’]?t\s+able\s+to|are\s+not\s+able\s+to|don['’]?t\s+have\s+a\s+(?:way|feature)|had\s+no\s+(?:way|feature))"
)
_WHO = r"(?:you|jarvis|iron\s+jarvis)"
_MISSING_WORDS = re.compile(
    r"\b(?:what|which|anything|things?|requests?)\b[^.!?\n]{0,24}?\b(?:I|we)\s+(?:have\s+|['’]ve\s+)?"
    r"(?:ask(?:ed)?|request(?:ed)?|want(?:ed)?)\b[^.!?\n]{0,40}?\b" + _WHO + r"\s+" + _CANT
    + r"|\b(?:things?|requests?)\s+(?:that\s+)?" + _WHO + r"\s+" + _CANT + r"\s+do\s+yet\b",
    re.IGNORECASE,
)


#: The intelligence plan, release 11: "Do this by itself from now on", "run
#: it on its own from now on", "can you do this by yourself every week?": the
#: offer Iron Jarvis made to run a job by itself (19-b's, or its fixed steps).
#: The list, the answer and the rehearsal (Accept on fixed steps waits for one).
_BY_ITSELF_WORDS = re.compile(
    r"\b(?:do|run|handle)\s+(?:this|that|it)\b[^.!?\n]{0,24}?\b(?:by\s+(?:itself|yourself)|on\s+(?:its|your)\s+own)\b",
    re.IGNORECASE,
)
REHEARSE = "rehearse"

#: 17-b: "what did you find last night?", "what did the night review find?",
#: "anything from last night's review?": the list, from last night only (its
#: ``from_last_night``). A reader.
_LAST_NIGHT_WORDS = re.compile(
    r"\b(?:what|anything|which)\b[^.!?\n]{0,40}?\b(?:find|found|notice[sd]?|suggest(?:ed|ions?)?"
    r"|come\s+up\s+with|turn(?:ed)?\s+up)\b[^.!?\n]{0,40}?\b(?:last\s+night|overnight|the\s+night(?:ly)?\s+review)\b"
    r"|\b(?:what|anything)\b[^.!?\n]{0,24}?\b(?:from\s+)?(?:last\s+night['’]?s|the\s+night(?:ly)?)\s+review\b"
    r"|\b(?:what|anything)\b[^.!?\n]{0,30}?\bthe\s+night(?:ly)?\s+review\s+(?:find|found|make|made|suggest(?:ed)?"
    r"|turn(?:ed)?\s+up)\b",
    re.IGNORECASE,
)
#: 17-b: "run the night review now", "do tonight's review now": the review
#: run now (``improve/tools.NightReviewRunTool``, a card every time). A
#: question about it ("did the night review run?") never arms it.
NIGHT_RUN = "night_review_run"
_RUN_REVIEW_WORDS = re.compile(
    r"\b(?:run|start|do|kick\s+off)\s+(?:the\s+|your\s+|a\s+|tonight['’]?s\s+|last\s+night['’]?s\s+)?"
    r"night(?:ly)?\s+review\b"
    r"|\b(?:run|start|do)\s+(?:tonight['’]?s|last\s+night['’]?s)\s+review\b",
    re.IGNORECASE,
)


#: Next leaps 21-a: "give me the problem report for that fix", "what fixes to
#: Iron Jarvis are waiting?", "the Iron Jarvis fix's report": the fixes to
#: Iron Jarvis itself and a fix's report (Copy the report). The list only (a
#: reader); never a bare "fix it" or "copy the report" about the user's work.
_SELF_FIX_WORDS = re.compile(
    r"\bfix(?:es)?\s+(?:to|for)\s+(?:iron\s+)?jarvis\b"
    r"|\b(?:iron\s+jarvis(?:['’]s)?|jarvis['’]s)\s+(?:own\s+)?fix(?:es)?\b"
    r"(?!\s+(?:my|the|this|that|it|a|an|our|your|these|those)\b)"
    r"|\bproblem\s+report\b[^.!?\n]{0,40}?\bfix(?:es)?\b"
    r"|\bfix(?:es)?\b[^.!?\n]{0,40}?\bproblem\s+report\b",
    re.IGNORECASE,
)


#: Intent-first release 6: "forget how I asked for the PDF merge", "forget the
#: way I ask for reports", "what have you learned about how I ask?": the ways
#: the user asked that did the job (the Improvements kind ``asked``). A
#: question keeps the list; a forget brings the answer too (asked on a card).
_FORGET_ASKED_WORDS = re.compile(
    r"\bforget\b[^.!?\n]{0,24}?\b(?:how|the\s+way|the\s+ways)\s+(?:I|we)\s+(?:ask(?:ed)?|request(?:ed)?|say|said)\b"
    r"|\bforget\b[^.!?\n]{0,24}?\b(?:my|the)\s+(?:kept\s+)?(?:examples?|ways?\s+of\s+asking)\b",
    re.IGNORECASE,
)
_ASKED_LIST_WORDS = re.compile(
    r"\b(?:learn(?:ed|t)?|kept|remember(?:ed)?|know)\b[^.!?\n]{0,30}?\bhow\s+I\s+(?:ask|usually\s+ask|word)\b",
    re.IGNORECASE,
)


#: Next leaps 20-c: "show me the notes for the next version", "copy the fax
#: one for the makers", "what's not in Iron Jarvis yet?": the kept notes and
#: one's note for the makers (the list only, a reader).
_NOTED_WORDS = re.compile(
    r"\bnotes?\s+(?:you\s+kept\s+)?for\s+(?:the\s+)?(?:next\s+version|makers)\b"
    r"|\bfor\s+the\s+makers\b"
    r"|\bnot\s+in\s+(?:iron\s+)?jarvis\s+yet\b"
    r"|\bnext\s+version\b[^.!?\n]{0,24}?\bnotes?\b",
    re.IGNORECASE,
)
#: 20-c: "build it tonight", "build that note tonight": Build it tonight on a
#: kept note (the list, then its answer, asked on a card).
_BUILD_NOTE_WORDS = re.compile(
    r"\bbuild\s+(?:it|that|this)(?:\s+(?:note|one|request))?\s+tonight\b"
    r"|\bbuild\s+(?:the|that|this)\s+(?:note|request)\b[^.!?\n]{0,30}?\btonight\b",
    re.IGNORECASE,
)


def suggestion_tools_for(text: str) -> list[str]:
    """The suggestion tools a chat message asks for (linear: each pattern's
    gaps are bounded). A question keeps the readers only."""
    t = str(text or "")[:4000]
    out: list[str] = []
    if _BY_ITSELF_WORDS.search(t):
        # Release 11: the waiting offer to run it by itself, its rehearsal
        # (it changes nothing) and its answer (asked on a card).
        out += [LIST, REHEARSE, ANSWER]
    if _SUGGESTION_WORDS.search(t):
        out += [LIST, ANSWER]
    if _MISSING_WORDS.search(t) and LIST not in out:
        out.append(LIST)
    if _SELF_FIX_WORDS.search(t) and LIST not in out:
        # 21-a: the fixes to Iron Jarvis itself, and a fix's report.
        out.append(LIST)
    if _NOTED_WORDS.search(t) and LIST not in out:
        # 20-c: the notes for the next version, and one's note for the makers.
        out.append(LIST)
    if _BUILD_NOTE_WORDS.search(t):
        # 20-c: Build it tonight on a kept note (asked on a card).
        out += [n for n in (LIST, ANSWER) if n not in out]
    if _ANSWER_WORDS.search(t):
        out += [n for n in (LIST, ANSWER) if n not in out]
    if _RESULT_WORDS.search(t):
        out.append(RESULTS)
    if _RESULT_ANSWER_WORDS.search(t):
        # 18-b: undo or keep a change that may be making things worse.
        out += [n for n in (RESULTS, ANSWER) if n not in out]
    # 17-b: what last night's review found (the list), and the review now.
    if _LAST_NIGHT_WORDS.search(t) and LIST not in out:
        out.append(LIST)
    if _RUN_REVIEW_WORDS.search(t):
        out.append(NIGHT_RUN)
    if _FORGET_ASKED_WORDS.search(t):
        # Release 6: forget a way of asking (the list, then its answer).
        out += [n for n in (LIST, ANSWER) if n not in out]
    elif _ASKED_LIST_WORDS.search(t) and LIST not in out:
        out.append(LIST)
    return out


#: The tools a QUESTION keeps (they only read).
READERS = (LIST, RESULTS)

ALL_PATTERNS = (_SUGGESTION_WORDS, _ANSWER_WORDS, _RESULT_WORDS, _MISSING_WORDS, _LAST_NIGHT_WORDS,
                _RUN_REVIEW_WORDS, _RESULT_ANSWER_WORDS, _SELF_FIX_WORDS, _FORGET_ASKED_WORDS, _ASKED_LIST_WORDS,
                _NOTED_WORDS, _BUILD_NOTE_WORDS)
