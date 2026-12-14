"""ACT FROM THE BOARD (24-b; R4.12 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``,
idea 24 of ``docs/next-leaps/06-coding-proof-council-board-landing.md``).

The board's Coding view (24-a) only showed. Now two drops act, and nothing
else does (``harness/board.acts_of`` says which a card allows; the screen's
``lib/kanban.codingDropAction`` is the same rule):

* **A drop on Queued** ("Do this tonight?"): ``GET /board/coding/tonight
  ?card=`` says, before anything is queued, what tonight would do — carry a
  Chat › Code session on in that session (it is on its own branch), or a new
  night task in the card's folder with Release C's written hand-off of the
  session (``hosted/tool_switch.build``, fenced as data) — and why not when it
  cannot. Nothing is written. The press is ``POST /build/night {from: {kind,
  id}}`` (``routes/night._add_from_card``): the daemon works everything out
  again from its own records; ONE not-ended task per card (``night.add_task``,
  the check and the write in one transaction under the record lock).
* **A drop from Ready to review on Merged** (the merge card):
  ``GET /board/coding/merge?card=`` is 25-a's preview in its ONE-BRANCH form
  (``landing.preview_branch``: the branch's commits, files and lines, a clash
  said before any press, the command run after the merge, what blocks it),
  with its id; ``POST /board/coding/merge {card, preview_id}`` reads it again
  and must find exactly that id ("changed since you looked" otherwise, nothing
  changed), then starts 25-a's own merge (``night_land.start_landing``: in a
  copy, the tests after it, the base moved once, its record and its Undo at
  ``/build/night/land/{id}``). No id, no merge.

Words: Merged, never landed (``VOCABULARY.md``); "Carry on with: <title>" is
the task's words in Iron Jarvis's own form.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...harness import night as N

log = logging.getLogger(__name__)

#: The task's words, in Iron Jarvis's own form.
CARRY_ON = "Carry on with: {title}"

UNKNOWN_CARD = "That is not a card of the board."
NO_SUCH_WORK = "That work is not on the board any more."
ARCHIVED_WORK = "That session is archived. Unarchive it first."
NO_FOLDER_WORK = "This session has no folder of its own, so a night task has nowhere to work."
PR_CARD = "This pull request's session is archived, so it is not carried on tonight. Unarchive the session first."
ATTEMPT_CARD = "One attempt of several is not queued on its own: keep the one you want, then queue its session."
#: 24-c: a coding tool in a Build terminal is a card the board only SHOWS.
TERMINAL_CARD = (
    "A coding tool in a Build terminal is not carried on tonight: Iron Jarvis cannot see what it did there. "
    "Add a task for its folder on Tonight's list instead."
)
ISSUE_AGAIN = "A task made from a GitHub issue is queued again from the issue: queue issue #{n} for tonight."
#: Next leaps 21-b review: a fix to Iron Jarvis itself's night task (source
#: ``self_fix``) is never "a GitHub issue #0": its own item queues it again.
SELF_FIX_AGAIN = "A fix to Iron Jarvis itself is queued again from its item on Improvements, with Fix it tonight."
CONTINUE_SEALED = (
    "This folder's night tasks run in a sealed room, and this session is not sealed, so it is not carried on "
    "tonight. Turn on Sealed room in the session's ⋯ menu first, or add a new task for this folder on "
    "Tonight's list."
)

S_CONTINUE = "It carries on in this session tonight, on its own branch {branch}."
S_SEALED = " Its commands run in the session's sealed room."
S_NEW_FOLDER = (
    "A new night task in {name}, on a branch of its own from the folder's current branch, with a summary of this "
    "session. Changes that are not committed are not in it."
)
S_NEW_BRANCH = (
    "A new night task in {name}, on a branch of its own that starts from {branch}, with a summary of this "
    "session. Changes in its copy of the folder that are not committed are not in it."
)
S_AGAIN = "It goes on Tonight's list again, with its own words."
S_WHEN = "It runs on its own {when}, and nothing is merged."
S_OPEN_NOW = " The night window is open now, so it may start within a minute."

MERGE_SESSIONS_ONLY = "Only a coding session's own branch can be merged from the board."
MERGE_NO_BRANCH = (
    "This session works in your folder directly, so there is no branch to merge: its changes are already in "
    "your folder."
)
MERGE_ONLY_READY = (
    "Only work that is ready to review is merged from the board. Open it to see why it is where it is."
)
LOOK_FIRST = "Look at what would be merged first: press Merge, then Merge it on its card."
#: A Build › Code session held while the board merges its branch (no message
#: starts meanwhile; ``service._claim``).
CLAIM_MERGE = "merging its branch"


class _Refusal(Exception):
    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


def parse_card(card: Any) -> "tuple[str, str]":
    """``("code", "<thread>")`` from a card's id (``code:<thread>``); the
    attempt's id keeps its item (``attempt:<thread>:<item>``); 24-c: a
    terminal's card is ``terminal:<id>`` (each door then refuses it in
    words). ("", "") for anything else. Pure."""
    text = str(card or "").strip()
    kind, _, rest = text.partition(":")
    if kind not in ("code", "tool", "night", "pr", "attempt", "terminal") or not rest or len(rest) > 300:
        return "", ""
    return kind, rest


def _title(raw: Any) -> str:
    from ...harness.board import _first_line
    from ...harness.sessions import NEW_SESSION_TITLE

    return _first_line(str(raw or "")) or NEW_SESSION_TITLE


def _name(folder: str) -> str:
    return os.path.basename(os.path.normpath(folder)) or folder


async def plan_from_card(d: Any, kind: str, cid: str, *, handoff: bool = True) -> dict[str, Any]:
    """What doing card ``kind:cid`` tonight is, worked out from Iron Jarvis's
    OWN records (never the screen's): ``{kind: continue | new | again,
    folder, words, from_card, continue_thread, branch, start_from,
    start_base, model_note, provider, model, team, account, local_only,
    sentence}``. ``handoff`` False skips writing the hand-off (the look before
    the press). Raises ``NightRefused`` in words. Off the loop for every read."""
    from ...harness import branches as B
    from ...harness import night_room as NR
    from ...harness import sessions as S
    from .night import _check_folder

    platform = d.platform
    engine = platform.engine
    kind = str(kind or "").strip()
    cid = str(cid or "").strip()
    if not cid or len(cid) > 300:
        raise N.NightRefused(UNKNOWN_CARD)
    if kind == "pr":
        raise N.NightRefused(PR_CARD, 409)
    if kind == "attempt":
        raise N.NightRefused(ATTEMPT_CARD, 409)
    if kind == "terminal":
        raise N.NightRefused(TERMINAL_CARD, 409)
    from_card = f"{kind}:{cid}"
    base: dict[str, Any] = {"from_card": from_card, "continue_thread": "", "branch": "", "start_from": "",
                            "start_base": "", "model_note": "", "provider": "", "model": "", "team": False,
                            "account": "", "local_only": False}
    if kind == "code":
        from ...core.models import BUILD_SURFACE

        row = await asyncio.to_thread(S.get_row, engine, cid)
        if row is None or str(getattr(row, "surface", "") or "") != BUILD_SURFACE:
            raise N.NightRefused(NO_SUCH_WORK, 404)
        if getattr(row, "archived_at", None) is not None:
            raise N.NightRefused(ARCHIVED_WORK, 409)
        words = CARRY_ON.format(title=_title(row.title))
        # Reviews 9 and 11 of 25-c (H-1): work queued from the card of a
        # session that holds Local only work (THE one judgement,
        # ``board.session_holds_local_only``: its setup Local only or
        # unreadable, H-17, or a night task that ran in it holds it) is Local
        # only work: its task carries the mark, so its session runs Local only
        # and its hand-off never reaches a model off this PC, and every reader
        # names it only as one in a turn that may leave this PC.
        from ...harness.board import session_holds_local_only

        base["local_only"] = await asyncio.to_thread(session_holds_local_only, engine, row)
        setup = S._setup(row)  # noqa: SLF001 — the session's stored setup
        git = B.facts_of(setup)
        if git and not git.get("removed_at"):
            from ...sandbox import room as R

            checkout = S.checkout_of(row)
            problem = await asyncio.to_thread(S.folder_problem, S.folder_of(row))
            if problem:
                raise N.NightRefused(f"This folder cannot be used: {problem}", 409)
            # 29-b: a session the user sealed carries on in its own room.
            sealed = R.spec_of_setup(setup) is not None
            # Review of 29-c: its copy and repository too, as the night's own
            # choice reads them (one bubblewrap's room cannot hold runs as before).
            recipe, _why = await asyncio.to_thread(NR.decide, platform.config, engine, {"folder": checkout},
                                                   NR.session_places(git))
            if recipe is not None and not sealed:
                raise N.NightRefused(CONTINUE_SEALED, 409)
            branch = str(git.get("branch") or "")
            sentence = S_CONTINUE.format(branch=branch or "its branch") + (S_SEALED if sealed else "")
            return {**base, "kind": "continue", "folder": checkout, "words": words, "continue_thread": cid,
                    "branch": branch, "sentence": sentence}
        if S.is_folderless(row):
            raise N.NightRefused(NO_FOLDER_WORK, 409)
        folder = await _check_folder(S.checkout_of(row) or S.folder_of(row))
        note = ""
        if handoff:
            from ...harness.council import handoff_text

            note = await asyncio.to_thread(handoff_text, row, event_bus=getattr(platform, "event_bus", None))
        return {**base, "kind": "new", "folder": folder, "words": words, "model_note": note,
                "sentence": S_NEW_FOLDER.format(name=_name(folder))}
    if kind == "tool":
        from ...harness.landing import merge_reversed
        from ...hosted import session_git as SG
        from ...hosted import store as HSTORE

        row = await asyncio.to_thread(HSTORE.get, engine, cid)
        if row is None:
            raise N.NightRefused(NO_SUCH_WORK, 404)
        if getattr(row, "archived_at", None) is not None:
            raise N.NightRefused(ARCHIVED_WORK, 409)
        if str(getattr(row, "council_of", "") or ""):
            raise N.NightRefused(ATTEMPT_CARD, 409)
        folder = await _check_folder(SG.checkout_of(row))
        facts = SG.facts_of(row)
        start_from = start_base = ""
        if (facts and not facts.get("removed_at") and facts.get("base") and facts.get("branch")
                and not (facts.get("merged_at") and not merge_reversed(facts))):
            start_from, start_base = str(facts["branch"]), str(facts["base"])
        note = ""
        if handoff:
            note = await _tool_handoff(d, row, folder)
        sentence = (S_NEW_BRANCH.format(name=_name(folder), branch=start_from) if start_from
                    else S_NEW_FOLDER.format(name=_name(folder)))
        return {**base, "kind": "new", "folder": folder, "words": CARRY_ON.format(title=_title(row.title)),
                "start_from": start_from, "start_base": start_base, "model_note": note, "sentence": sentence}
    if kind == "night":
        task = await asyncio.to_thread(N.get_task, engine, cid)
        if task is None:
            raise N.NightRefused(NO_SUCH_WORK, 404)
        if task["state"] in (N.QUEUED, N.RUNNING):
            raise N.NightRefused(N.CARD_ON_LIST, 409)
        if task.get("source") == "self_fix":
            raise N.NightRefused(SELF_FIX_AGAIN, 409)
        if task.get("source"):
            raise N.NightRefused(ISSUE_AGAIN.format(n=int(task.get("issue") or 0)), 409)
        folder = await _check_folder(str(task.get("folder") or ""))
        # Review 9 of 25-c: again, it holds what the task held (its mark, or
        # a session it names: ``board.local_only_tasks``).
        from ...harness.board import local_only_tasks

        private = str(task.get("id") or "") in await asyncio.to_thread(local_only_tasks, engine, [task])
        return {**base, "kind": "again", "folder": folder, "words": str(task.get("words") or ""),
                "provider": str(task.get("provider") or ""), "model": str(task.get("model") or ""),
                "team": bool(task.get("team")), "account": str(task.get("account") or ""),
                "local_only": private, "sentence": S_AGAIN}
    raise N.NightRefused(UNKNOWN_CARD)


async def _tool_handoff(d: Any, row: Any, folder: str) -> str:
    """Release C's written hand-off of a Build › Code session (its own
    record, masked, scanned and fenced as data), "" when it has none or it
    cannot be written (the task's own words still go)."""
    from ...hosted import service as HS
    from ...hosted import tool_switch as TS

    try:
        svc = HS.service_for(d.platform)
        got = await svc._view_events(row.id, svc.live.get(row.id), 4000)  # noqa: SLF001 — the record's reader
        events = list(got.get("events") or [])
        if not events:
            return ""
        return await asyncio.to_thread(
            lambda: TS.build(events, to_tool="", folder=folder, fallback_tool=str(row.harness or ""),
                             event_bus=getattr(d.platform, "event_bus", None)))
    except Exception:  # noqa: BLE001 — the task's own words still go
        log.warning("the hand-off of a Build › Code session could not be written", exc_info=True)
        return ""


def _already_on_list(engine: Any, from_card: str, thread: str) -> bool:
    """Is this card's work (or the session it carries on) on Tonight's list
    now? A read for the look before the press; the press checks again under
    the record lock. BLOCKING."""
    from sqlmodel import select

    from ...core.db import session_scope

    T = N.NightTaskRecord
    with session_scope(engine) as db:
        q = select(T.id).where(T.state.in_((N.QUEUED, N.RUNNING)))  # type: ignore[attr-defined]
        if db.exec(q.where(T.from_card == from_card)).first() is not None:
            return True
        if thread and db.exec(q.where((T.continue_thread == thread) | (T.thread_id == thread))).first() is not None:
            return True
    return False


async def tonight_view(d: Any, card: str) -> dict[str, Any]:
    """``GET /board/coding/tonight``: the "Do this tonight?" card's words
    (``sentence``, ``when``), or ``refused`` in words. Writes nothing."""
    kind, cid = parse_card(card)
    if not kind:
        return {"card": card, "refused": UNKNOWN_CARD}
    try:
        plan = await plan_from_card(d, kind, cid, handoff=False)
    except N.NightRefused as exc:
        return {"card": card, "refused": str(exc)}
    if await asyncio.to_thread(_already_on_list, d.platform.engine, plan["from_card"],
                               str(plan.get("continue_thread") or "")):
        return {"card": card, "refused": N.CARD_ON_LIST}
    from ...settings.records_build import _night_words

    start, end, open_now = await asyncio.to_thread(_night_words, d.platform)
    when = f"between {start} and {end}" if start and end else "inside the night window"
    return {
        "card": card, "refused": "", "kind": plan["kind"], "folder": plan["folder"],
        "folder_name": _name(plan["folder"]), "words": plan["words"], "branch": plan.get("branch") or "",
        "start_from": plan.get("start_from") or "", "continues": plan["kind"] == "continue",
        "sentence": plan["sentence"], "when": S_WHEN.format(when=when) + (S_OPEN_NOW if open_now else ""),
        "from": {"kind": kind, "id": cid},
    }


# --------------------------------------------------------------------------- #
# the merge card (25-a's preview and merge, one branch)
# --------------------------------------------------------------------------- #


def merge_view(d: Any, card: str) -> dict[str, Any]:
    """The merge card of ``card`` (a board card in Ready to review on its own
    branch): ``{card, title, landing, merges}``. Raises :class:`_Refusal`.
    BLOCKING (git reads, the board read)."""
    from ...core.turns import TURNS
    from ...harness import board as BD
    from ...harness import landing as L
    from ...harness import sessions as S
    from . import night_land as NL
    from .board import running_turns

    kind, cid = parse_card(card)
    if not kind:
        raise _Refusal(UNKNOWN_CARD, 400)
    if kind not in ("code", "tool"):
        raise _Refusal(MERGE_SESSIONS_ONLY)
    engine = d.platform.engine
    if kind == "code":
        from ...harness import branches as B

        row = S.get_row(engine, cid)
        if row is None:
            raise _Refusal(NO_SUCH_WORK, 404)
        facts = B.facts_of(S._setup(row))  # noqa: SLF001
        key, folder = cid, S.checkout_of(row)
    else:
        from ...hosted import session_git as SG
        from ...hosted import store as HSTORE

        row = HSTORE.get(engine, cid)
        if row is None:
            raise _Refusal(NO_SUCH_WORK, 404)
        facts = SG.facts_of(row)
        key, folder = NL.HOSTED_PREFIX + cid, SG.checkout_of(row)
    if getattr(row, "archived_at", None) is not None:
        raise _Refusal(ARCHIVED_WORK)
    if not facts:
        raise _Refusal(MERGE_NO_BRANCH)
    # The card's own lane NOW, by the board's one rule (never the screen's).
    view = BD.cards(engine, getattr(d.platform, "hosted", None), folder=folder, states=TURNS.thread_states(),
                    turns=running_turns(d))
    shown = next((c for c in view.get("cards") or [] if c.get("id") == f"{kind}:{cid}"), None)
    if shown is None or shown.get("lane") != BD.READY or not shown.get("merge"):
        raise _Refusal(MERGE_ONLY_READY)
    records = L.records_for_night(engine, L.BOARD_NIGHT)
    active = NL._active_ids()  # noqa: SLF001
    records = [L.settle_stale(engine, r, active) for r in records]
    # Reviews 5 and 11 of 25-c: the step of a Chat › Code session that holds
    # Local only work (THE one judgement, ``board.session_holds_local_only``)
    # says so on the merge's record, as chat's and the Branch view's do; a
    # Build › Code session has no Local only switch.
    from ...harness.board import session_holds_local_only

    item = {"task_id": f"{kind}:{cid}", "thread_id": key, "title": str(shown.get("title") or ""),
            "local_only": kind == "code" and session_holds_local_only(engine, row)}
    try:
        land = L.preview_branch(engine, L.BOARD_NIGHT, item, facts, records)
    except Exception as exc:  # noqa: BLE001 — said, never a crash
        from ...harness import branches as B

        if isinstance(exc, B.GitRefused):
            raise _Refusal(str(exc)) from None
        log.warning("the board's merge card could not be read", exc_info=True)
        raise _Refusal(f"This branch could not be read ({type(exc).__name__}).") from None
    land["button"] = "Merge it" if land.get("ready") and not land.get("blocked") else ""
    mine = [L.view(r) for r in records if any(
        isinstance(s, dict) and s.get("task_id") == item["task_id"] for s in L._loads(r.steps_json, []))]  # noqa: SLF001
    return {"card": f"{kind}:{cid}", "title": item["title"], "landing": land, "merges": mine[:3]}


async def _hold_tool(d: Any, sid: str) -> "tuple[Any, str]":
    """Hold a Build › Code session while the board merges its branch: the
    checks of its own git presses (``build_app_git._held``: Iron Jarvis
    checking its tests, a reply, another press, its tool still writing), then
    ``service._claim``. ``(release, "")`` or ``(None, words)``."""
    from ...hosted import branching as BR
    from ...hosted import proof as PROOF
    from ...hosted import service as HS
    from ...hosted import session_git as SG

    service = HS.service_for(d.platform)
    try:
        row = await service._row(sid)  # noqa: SLF001
    except HS.Refused as r:
        return None, r.sentence
    live = service._live(row)  # noqa: SLF001
    if PROOF.checking(service, sid):
        return None, SG.CHECKING_NOW
    try:
        service._claim(live, CLAIM_MERGE)  # noqa: SLF001
    except HS.Refused as r:
        return None, r.sentence

    def release() -> None:
        if live.claim == CLAIM_MERGE:
            live.claim = ""

    try:
        await BR._files_free(service, row, live)  # noqa: SLF001 — the folder's one busy rule
    except HS.Refused as r:
        release()
        return None, r.sentence
    return release, ""


class MergeBody(BaseModel):
    card: str = Field(default="", max_length=320)
    preview_id: str = Field(default="", max_length=80)


async def merge(d: Any, card: str, preview_id: str) -> Any:
    """``POST /board/coding/merge``: exactly the merge card's preview (its
    id), else refused in words with nothing changed."""
    from ...harness import landing as L
    from . import night_land as NL

    if not str(preview_id or "").strip():
        return JSONResponse(status_code=400, content={"detail": LOOK_FIRST})
    try:
        fresh = await asyncio.to_thread(merge_view, d, card)
    except _Refusal as r:
        return JSONResponse(status_code=r.status, content={"detail": r.words})
    target = fresh["landing"]
    if not target.get("id") or target["id"] != preview_id:
        base = str(target.get("base") or "") or "your branch"
        return JSONResponse(status_code=409, content={"detail": L.CHANGED_SINCE.format(base=base),
                                                      "preview": fresh})
    if target.get("blocked"):
        return JSONResponse(status_code=409, content={"detail": target["blocked"], "preview": fresh})
    kind, cid = parse_card(card)
    release = None
    if kind == "tool":
        release, why = await _hold_tool(d, cid)
        if release is None:
            return JSONResponse(status_code=409, content={"detail": why})
    try:
        resp = await NL.start_landing(d, L.BOARD_NIGHT, target, preview_id, on_end=release,
                                      own_holds={cid: CLAIM_MERGE} if release is not None else None)
    except BaseException:
        if release is not None:
            release()
        raise
    if release is not None and getattr(resp, "status_code", 0) != 202:
        release()
    return resp


def register(app: FastAPI, d: Any) -> None:
    @app.get("/board/coding/tonight")
    async def board_tonight(card: str = "") -> dict[str, Any]:
        """24-b: what a drop on Queued would do, in words, before anything is
        queued (``refused`` says why it cannot). Writes nothing."""
        return await tonight_view(d, str(card or "")[:320])

    @app.get("/board/coding/merge")
    async def board_merge_card(card: str = "") -> Any:
        """24-b: the merge card — 25-a's preview of ONE branch, with its id."""
        try:
            out = await asyncio.to_thread(merge_view, d, str(card or "")[:320])
        except _Refusal as r:
            return JSONResponse(status_code=r.status, content={"detail": r.words})
        from .night_land import _emergency

        out["emergency_stop"] = _emergency(d)
        return out

    @app.post("/board/coding/merge")
    async def board_merge(body: MergeBody) -> Any:
        """24-b: merge exactly what the merge card showed (its ``preview_id``)."""
        return await merge(d, body.card.strip(), body.preview_id.strip())


__all__ = [
    "CARRY_ON", "CONTINUE_SEALED", "LOOK_FIRST", "MERGE_ONLY_READY", "TERMINAL_CARD", "merge", "merge_view",
    "parse_card",
    "plan_from_card", "register", "tonight_view",
]
