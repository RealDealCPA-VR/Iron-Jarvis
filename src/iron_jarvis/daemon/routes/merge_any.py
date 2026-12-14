"""MERGE FROM ANYWHERE (25-c; R5.17 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``,
idea 25 of ``docs/next-leaps/06-coding-proof-council-board-landing.md``,
choices D-25.1, D-25.2 and D-25.3 as the master plan settled them).

25-a's preview and merge (in a copy of the folder, the tests after each, the
base moved once, its record and its Undo) for ANY set of coding branches,
not only a night's: a Chat › Code session's branch, a Build › Code session on
its own branch, a session holding a council's kept attempt, and a night's
passing tasks, together in ONE preview (``harness/landing.preview_for``).

* ``GET /build/merge?card=code:<thread>&card=tool:<session>&night=<night>`` —
  the PREVIEW: one landing per folder, every step with its commits, its files
  with lines added and removed and its clash said before any press, every
  entry left out with why, the tests run after each, what blocks it now,
  each landing's id. ``night`` adds that night's passing tasks (``last``:
  the newest night with a summary). Git reads only, off the loop. The
  session's Branch view reads it for its own card (``Merge into <base>…``);
  chat's ``night_land_preview`` / ``night_land`` read it too.
  ``&records=1``: only the sessions' merge records (no git call), which the
  Branch view shows with their Undo in every state (review 6).
* ``POST /build/merge {cards, night, preview_id}`` — MERGE exactly the
  landing with that id: the preview is read again and must still have it
  ("changed since you looked" otherwise, nothing changed); then 25-a's own
  ``night_land.start_landing`` (refused while Emergency stop is on, while a
  session of it is busy, while another merge runs in that repository). A
  Build › Code session is HELD first (``board_act._hold_tool``), and that
  hold is the press's own (``own_holds``). Answers 202 with the record, whose
  Undo is ``/build/night/land/{id}/undo``.

The record is kept under the night's key when a night is named, else under
``landing.BOARD_NIGHT`` with the board's own merges. Nothing is pushed
(D-25.3). Words: merge, Merged, clash; never land or green.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...harness import landing as L

log = logging.getLogger(__name__)

#: At most this many cards in one preview.
MAX_CARDS = 20

NO_WORK = "Say what to merge: a night (for example last night), or a coding session's card."
NOT_A_SESSION = "Only a coding session's own branch is merged by its card, and {card} is not one."
NIGHT_CARD = "A night task is merged with the rest of its night: name the night (for example last night) instead."
ATTEMPT_MERGE = "One attempt of several is not merged on its own: keep the one you want, then merge its session."
NO_SUMMARY = "There is no summary of that night."
NO_NIGHT_YET = "There is no night with a summary yet, so there is no night's work to merge."
LAST_NIGHT = "last"
NO_SESSION = "That coding session is not there any more."
COUNCIL_HOST = "That is a council's own copy: merge the Build › Code session the council was asked from."
LOOK_FIRST = "Read what would be merged first (its preview), then merge it by its id."


class _Refusal(Exception):
    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


def clean_cards(raw: Any) -> list[str]:
    """The cards asked for: strings, trimmed, at most :data:`MAX_CARDS`,
    each once, in order. Pure."""
    out: list[str] = []
    for c in raw if isinstance(raw, (list, tuple)) else ([raw] if isinstance(raw, str) else []):
        text = str(c or "").strip()[:320]
        if text and text not in out:
            out.append(text)
    return out[:MAX_CARDS]


def night_of(engine: Any, raw: Any) -> str:
    """The night asked for: "" (none), ``last`` (the newest night with a
    summary) or a night's key. Raises :class:`_Refusal` for a night with no
    summary. BLOCKING."""
    from ...harness import night_morning as M

    text = str(raw or "").strip()[:40]
    if not text:
        return ""
    nights = sorted(M.summary_nights(engine), reverse=True)
    if text.lower() in (LAST_NIGHT, "last night", "latest", "newest"):
        if not nights:
            raise _Refusal(NO_NIGHT_YET, 404)
        return nights[0]
    if text not in nights:
        raise _Refusal(NO_SUMMARY, 404)
    return text


def entries_for(d: Any, cards: list[str], *, leave_fixes: bool) -> "tuple[list[dict[str, Any]], list[dict[str, str]]]":
    """Each card's session as a preview entry (``landing.session_entry``),
    and the cards that are not one, with why (``[{card, why}]``). A card is
    a Chat › Code session (``code:<thread>``) or a Build › Code session
    (``tool:<session>``) on its own branch; its title, its folder and its git
    facts come from Iron Jarvis's OWN records. ``leave_fixes``: a session of
    a fix to Iron Jarvis itself is listed and left out (D-21.2: the owner
    merges it after reading it, in its own Branch view). BLOCKING."""
    from ...harness import branches as B
    from ...harness import sessions as S
    from ...harness.council_hosts import is_hidden
    from ...hosted import session_git as SG
    from ...hosted import store as HSTORE
    from . import board_act as BA
    from . import night_land as NL

    engine = d.platform.engine
    fixes: set[str] = set()
    if leave_fixes:
        from ...improve.self_fix import fix_threads

        fixes = fix_threads(engine)
    entries: list[dict[str, Any]] = []
    refused: list[dict[str, str]] = []
    for card in cards:
        kind, cid = BA.parse_card(card)
        if kind == "night":
            refused.append({"card": card, "why": NIGHT_CARD})
            continue
        if kind == "attempt":
            refused.append({"card": card, "why": ATTEMPT_MERGE})
            continue
        if kind not in ("code", "tool"):
            refused.append({"card": card, "why": NOT_A_SESSION.format(card=card)})
            continue
        if kind == "code":
            row = S.get_row(engine, cid)
            if row is None:
                refused.append({"card": card, "why": NO_SESSION})
                continue
            if is_hidden(row):
                refused.append({"card": card, "why": COUNCIL_HOST})
                continue
            facts = B.facts_of(S._setup(row))  # noqa: SLF001 — the session's stored setup
            key = cid
        else:
            row = HSTORE.get(engine, cid)
            if row is None:
                refused.append({"card": card, "why": NO_SESSION})
                continue
            if str(getattr(row, "council_of", "") or ""):
                refused.append({"card": card, "why": ATTEMPT_MERGE})
                continue
            facts = SG.facts_of(row)
            key = NL.HOSTED_PREFIX + cid
        if getattr(row, "archived_at", None) is not None:
            refused.append({"card": card, "why": BA.ARCHIVED_WORK})
            continue
        if not facts:
            refused.append({"card": card, "why": BA.MERGE_NO_BRANCH})
            continue
        entries.append(L.session_entry(f"{kind}:{cid}", key, BA._title(row.title), facts,  # noqa: SLF001
                                       self_fix=kind == "code" and cid in fixes,
                                       local_only=kind == "code" and _local_only_setup(row)))
    return entries, refused


def _local_only_setup(row: Any) -> bool:
    """A Chat › Code session that runs Local only (a setup that cannot be
    read counts as Local only: H-17, fail closed). A Build › Code session
    has no Local only switch."""
    try:
        from ...providers.egress import setup_local_only_or_unread

        return setup_local_only_or_unread(getattr(row, "setup_json", None))
    except Exception:  # noqa: BLE001 — unsure: keep it home
        return True


def _night_part(engine: Any, night: str) -> "tuple[list[dict[str, Any]], dict[str, Any]]":
    """A night's rows as preview entries (marked for fixes to Iron Jarvis
    itself), and the night's settles. BLOCKING."""
    from . import night_land as NL

    rows = NL._rows(engine, night)  # noqa: SLF001
    if rows is None:
        raise _Refusal(NO_SUMMARY, 404)
    rows = NL._fixes_marked(engine, rows)  # noqa: SLF001
    # Review 9 of 25-c (H-1): each row is Local only by what its task holds
    # NOW (``board.local_only_rows``: its mark, its session turned Local
    # only since, or the Local only session whose card it was queued from).
    from ...harness.board import local_only_rows

    rows = local_only_rows(engine, rows)
    facts = NL.facts_by_thread(engine, [str(r.get("thread_id") or "") for r in rows])
    positions = NL._positions(engine, [str(r.get("id") or "") for r in rows])  # noqa: SLF001
    settles = L.newest_settles(L.settles_for_night(engine, night))
    return L.night_entries(rows, facts, positions), settles


def look(d: Any, cards: list[str], night_raw: Any, *, leave_fixes: bool = False) -> dict[str, Any]:
    """THE PREVIEW of ``cards`` and (``night_raw``) a night's passing tasks:
    ``{night, key, cards, landings, refused, merges}``. Each landing carries
    its head words and its button (none while it is blocked). Raises
    :class:`_Refusal` when nothing was asked or the night has no summary.
    BLOCKING (git reads)."""
    from . import night_land as NL

    engine = d.platform.engine
    cards = clean_cards(cards)
    night = night_of(engine, night_raw)
    if not cards and not night:
        raise _Refusal(NO_WORK, 400)
    entries: list[dict[str, Any]] = []
    settles: dict[str, Any] = {}
    if night:
        entries, settles = _night_part(engine, night)
    # 21-b (D-21.2): a fix to Iron Jarvis itself is "not merged with the
    # others": with anything else asked (a night, another card) it is left
    # out with why; alone, in its own Branch view, it is merged by the person
    # who read it.
    more, refused = entries_for(d, cards, leave_fixes=leave_fixes or bool(night) or len(cards) > 1)
    entries += more
    key = night or L.BOARD_NIGHT
    records = L.records_for_night(engine, key)
    active = NL._active_ids()  # noqa: SLF001
    records = [L.settle_stale(engine, r, active) for r in records]
    landings = L.preview_for(engine, key, entries, records, settles)
    for land in landings:
        land["words"] = L.head_words(int(land.get("green") or 0), int(land.get("total") or 0))
        ready = int(land.get("ready") or 0)
        # One session's own branch reads "Merge it" (the board's card says the
        # same); a list reads "Merge all 3".
        land["button"] = ("Merge it" if ready == 1 and not night and len(cards) == 1 else L.button_words(ready)
                          ) if ready else ""
        if land.get("blocked"):
            land["button"] = ""
    mine = {str(e.get("task_id") or "") for e in entries}
    merges = [L.view(r) for r in records
              if night or any(isinstance(s, dict) and str(s.get("task_id") or "") in mine
                              for s in L._loads(r.steps_json, []))]  # noqa: SLF001
    return {"night": night, "key": key, "cards": cards, "landings": landings, "refused": refused,
            "merges": merges[:5]}


#: At most this many merge records in one answer.
MAX_RECORDS = 5


def records_of(d: Any, cards: list[str]) -> dict[str, Any]:
    """THE MERGES of coding sessions' own branches (review 6 of 25-c):
    ``{merges}``, the records kept under ``landing.BOARD_NIGHT`` (the Branch
    view's, the board's and chat's merges of sessions only) that hold a step
    of one of ``cards`` (``code:<thread>``, ``tool:<session>``), newest
    first, at most :data:`MAX_RECORDS`. The session's Branch view shows the
    newest one (its result, its Undo, why an Undo is refused) in every state
    chat's words send the person there in: running, merged, stopped, undone,
    and after its copy of the folder was removed. No git call; a card that
    is not a session's matches nothing. BLOCKING (a database read)."""
    from . import board_act as BA
    from . import night_land as NL

    mine: set[str] = set()
    for card in clean_cards(cards):
        kind, cid = BA.parse_card(card)
        if kind in ("code", "tool") and cid:
            mine.add(f"{kind}:{cid}")
    if not mine:
        return {"merges": []}
    engine = d.platform.engine
    active = NL._active_ids()  # noqa: SLF001
    out: list[dict[str, Any]] = []
    for rec in L.records_for_night(engine, L.BOARD_NIGHT):
        steps = L._loads(rec.steps_json, [])  # noqa: SLF001
        if any(isinstance(s, dict) and str(s.get("task_id") or "") in mine for s in steps):
            out.append(L.view(L.settle_stale(engine, rec, active)))
            if len(out) >= MAX_RECORDS:
                break
    return {"merges": out}


async def look_now(d: Any, cards: list[str], night_raw: Any, *, leave_fixes: bool = False,
                   put_back: bool = True) -> dict[str, Any]:
    """:func:`look` off the loop; a night's settle a closed Iron Jarvis left
    running is put back first (25-b, as Last night's own preview does) unless
    ``put_back`` is False (chat's reader, which moves no branch)."""
    from .night_land import _emergency
    from .night_settle import settle_stale

    night = await asyncio.to_thread(night_of, d.platform.engine, night_raw)
    if night and put_back:
        await settle_stale(d, night)
    out = await asyncio.to_thread(look, d, cards, night, leave_fixes=leave_fixes)
    out["emergency_stop"] = _emergency(d)
    return out


async def start(d: Any, cards: list[str], night_raw: Any, preview_id: str, *,
                leave_fixes: bool = False) -> Any:
    """MERGE exactly the landing whose id is ``preview_id`` (read again now).
    Build › Code sessions of it are held first; that hold is given back when
    the merge ends or when it does not start. Answers 202 with the record,
    or a refusal in words with nothing changed."""
    from . import board_act as BA
    from . import night_land as NL

    pid = str(preview_id or "").strip()
    if not pid:
        return JSONResponse(status_code=400, content={"detail": LOOK_FIRST})
    try:
        fresh = await look_now(d, cards, night_raw, leave_fixes=leave_fixes)
    except _Refusal as r:
        return JSONResponse(status_code=r.status, content={"detail": r.words})
    target = next((x for x in fresh["landings"] if x.get("id") == pid), None)
    if target is None:
        base = next((x.get("base") for x in fresh["landings"] if x.get("base")), "") or "your branch"
        return JSONResponse(status_code=409, content={"detail": L.CHANGED_SINCE.format(base=base),
                                                      "preview": fresh})
    if target.get("blocked"):
        return JSONResponse(status_code=409, content={"detail": target["blocked"], "preview": fresh})
    held: list[Any] = []
    own: dict[str, str] = {}
    for step in target.get("steps") or []:
        tid = str(step.get("thread_id") or "")
        if not step.get("ready") or not tid.startswith(NL.HOSTED_PREFIX):
            continue
        sid = tid[len(NL.HOSTED_PREFIX):]
        release, why = await BA._hold_tool(d, sid)  # noqa: SLF001 — the board's own hold of a Build › Code session
        if release is None:
            for r in held:
                r()
            return JSONResponse(status_code=409, content={"detail": why})
        held.append(release)
        own[sid] = BA.CLAIM_MERGE

    def release_all() -> None:
        for r in held:
            try:
                r()
            except Exception:  # noqa: BLE001 — every hold is given back
                log.warning("a merge's hold could not be given back", exc_info=True)

    try:
        resp = await NL.start_landing(d, fresh["key"], target, pid, on_end=release_all if held else None,
                                      own_holds=own or None)
    except BaseException:
        release_all()
        raise
    if held and getattr(resp, "status_code", 0) != 202:
        release_all()
    return resp


class MergeAnyBody(BaseModel):
    cards: list[str] = Field(default_factory=list, max_length=MAX_CARDS)
    night: str = Field(default="", max_length=40)
    preview_id: str = Field(default="", max_length=80)


def register(app: FastAPI, d: Any) -> None:
    @app.get("/build/merge")
    async def merge_look(card: list[str] = Query(default=[]), night: str = "",  # noqa: B008
                         records: bool = False) -> Any:
        """25-c: the preview of any coding branches (and a night's passing
        tasks) — git reads only. ``records``: only the sessions' merge
        records (:func:`records_of`, no git call) — the Branch view's."""
        if records:
            return await asyncio.to_thread(records_of, d, clean_cards(card))
        try:
            return await look_now(d, clean_cards(card), night)
        except _Refusal as r:
            return JSONResponse(status_code=r.status, content={"detail": r.words})

    @app.post("/build/merge")
    async def merge_start(body: MergeAnyBody) -> Any:
        """25-c: merge exactly what the preview showed (its id). Next leaps
        11-b: pressed on a paired phone, only within a day of its sign-in
        (``presses.waits``), and its activity row names the phone."""
        from ...phone.presses import note, refusal

        if (no := refusal("merge")) is not None:
            return no
        done = await start(d, clean_cards(body.cards), body.night, body.preview_id)
        if getattr(done, "status_code", 0) == 202:
            await note(d.platform, "merge", where="merge")
        return done


__all__ = ["MAX_CARDS", "MAX_RECORDS", "clean_cards", "entries_for", "look", "look_now", "night_of", "records_of",
           "register", "start"]
