"""THE COUNCIL FROM BUILD › CODE — the routes (next leaps 23-c, R4.13;
``harness/council_hosts``, ``harness/council``).

A Build › Code session's ⋯ menu has "Ask the council…": the SAME start card
and the SAME result card as Chat › Code's, inside the session's conversation.
The council runs on the session's hidden HOST (a Chat › Code session in the
same folder, ``council_hosts.host_for``), through the very functions Chat ›
Code's own routes use (``council.prepare``, ``build_attempts.maybe_start``,
``attempts.keep`` / ``discard``):

* ``POST /build/app/sessions/{sid}/council/plan {task, seats}`` — the START
  CARD, reads only ("" task = the session's last message).
* ``POST /build/app/sessions/{sid}/council/start {plan_id}`` — starts ONLY
  what that card showed (the plan id proves it was seen, a seat that changed
  since is refused), with the session HELD (``service._claim``: no message
  starts while the attempts' copies are made from its folder), never while
  its tool works; a session held by anything else is refused in that
  holder's words (``council_hosts.held_words``, Keep too); its row is read
  again once it is held (review 7: an archive that ended meanwhile refuses
  it). The copies are
  made under the folder's lock, the folder's busy rule read again inside it
  (``council_hosts.copy_locked``). The tools are
  handed a summary of THIS session so far. The
  session's log gets one ``council`` line ({thread, turn, task}); answers
  ``{thread, turn}``.
* ``GET /build/app/sessions/{sid}/council?thread=&turn=`` — the card: the
  reply line's saved card once it ended, else each attempt as its frames
  last said it. Read while the card is on screen only.
* ``POST /build/app/sessions/{sid}/council/keep {thread, turn_id, attempt}``
  — Keep, with the session HELD and its folder free (the folder rules of the
  Changes pane), under the host's git lock, the session's and the folder's:
  a session on its own branch gets the kept branch MERGED in; a session in
  its folder directly gets the result as changes NOT COMMITTED.
* ``POST /build/app/sessions/{sid}/council/discard {thread, turn_id}`` —
  Discard all (every copy to the trash, every branch kept); never while
  the session is being rewound (review 7, ``held_for_rewind``), and only
  through this route (``attempts.discard``'s ``hosted_held``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.failures import plain_failure
from ...harness import attempts as A
from ...harness import council_hosts as H
from ...harness import sessions as S

log = logging.getLogger(__name__)

#: What holds the Build › Code session while the council starts (the copies
#: are made from its folder) or Keep lands there (review 3 of 23-c: each
#: reads in every other door's ``hosted/words.CLAIMED``, "This session is
#: starting the council — try again in a moment.").
CLAIM_START = H.CLAIM_START
CLAIM_KEEP = H.CLAIM_KEEP


class PlanBody(BaseModel):
    task: str = Field(default="", max_length=20_000)
    seats: list[dict[str, str]] = Field(default_factory=list, max_length=10)


class StartBody(BaseModel):
    plan_id: str = Field(min_length=1, max_length=80)
    device_id: str = Field(default="", max_length=200)


class KeepBody(BaseModel):
    thread: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(min_length=1, max_length=80)
    attempt: str = Field(min_length=1, max_length=20)


class DiscardBody(BaseModel):
    thread: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(min_length=1, max_length=80)


def _no(words: str, status: int = 409) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": words})


def _host_row(engine: Any, sid: str, thread: str) -> Any:
    """The host ``thread`` when it is THIS session's, else None. BLOCKING."""
    row = S.get_row(engine, thread)
    if row is None or (H.host_of(row) or {}).get("of") != sid:
        return None
    return row


def live_attempts(frames: list[list[str]]) -> "tuple[list[dict[str, Any]], dict[str, Any] | None]":
    """Each attempt as its ``attempt`` frames last said it (their order
    kept), and the reviewer's newest ``council_review`` frame. Pure."""
    from ...harness.council import EV_REVIEW

    items: dict[str, dict[str, Any]] = {}
    review: "dict[str, Any] | None" = None
    for pair in frames or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        event, raw = pair
        if event not in (A.EVENT, EV_REVIEW):
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if event == EV_REVIEW:
            review = data
            continue
        aid = str(data.get("id") or "")
        if aid and (aid in items or len(items) < A.MAX_ATTEMPTS):
            items[aid] = {**items.get(aid, {}), **data}
    return [{k: v for k, v in it.items() if k != "card"} for it in items.values()], review


def card_view(engine: Any, row: Any, turn_id: str, lg: Any) -> dict[str, Any]:
    """The council card of ``turn_id`` on the host ``row``. BLOCKING."""
    line = next((m for m in reversed(S._messages(row))  # noqa: SLF001
                 if m.get("role") == "assistant" and m.get("turnId") == turn_id), None)
    card = A.saved_card(line.get(A.LINE_KEY)) if isinstance(line, dict) else None
    running = lg is not None and getattr(lg, "status", "") == "running"
    out: dict[str, Any] = {"thread": row.id, "turn": turn_id, "running": running, "card": card,
                           "attempts": [], "reviewing": None,
                           "archived": getattr(row, "archived_at", None) is not None}
    if lg is not None and card is None:
        items, review = live_attempts(list(getattr(lg, "frames", []) or []))
        out["attempts"] = items
        if isinstance(review, dict) and review.get("state") == "reading":
            out["reviewing"] = review
    return out


def register(app: FastAPI, d: Any) -> None:
    from ...harness import council as _C
    from ...hosted import checkpoints as CK
    from ...hosted import service as SV
    from .build import _COMPACTING, _DELETING, _STARTING, SessionBusy, _running_turn
    from .build_attempts import _archiver, maybe_start
    from .build_git import _GIT_ACTING, _locked
    from .chat import _turn_logs

    def svc() -> Any:
        return SV.service_for(d.platform)

    def host_busy(thread: str, *, turn_id: str = "", start: bool = False, keep: bool = True,
                  undo: bool = False) -> str:
        """REVIEW 2 OF 23-c: why the council's HOST is busy, in the
        council's own words ("" = it is not): never Chat › Code's "This
        session is still answering" — the Build › Code session is not (its
        tool may be idle). Keep or Discard all of a council that still
        works keeps the attempts' own sentence. Every refusal of a busy
        host in these routes is said by this one function."""
        nothing = H.NOTHING_STARTED_TAIL if start else H.NOTHING_CHANGED_TAIL
        if thread in _DELETING:
            # Review 5: the Build › Code session's delete holds its hosts.
            return H.HELD.format(what="being deleted", nothing=nothing)
        if thread in _GIT_ACTING:
            return H.COUNCIL_ACTING.format(nothing=nothing)
        if thread in _COMPACTING:
            return H.COUNCIL_HOST_BUSY.format(nothing=nothing)
        running = _running_turn(d, thread)
        if not start and running and running == turn_id:
            if undo:
                return A.UNDO_RUNNING
            return A.KEEP_RUNNING if keep else H.DISCARD_RUNNING
        if thread in _STARTING or running:
            return H.COUNCIL_WORKING.format(nothing=nothing)
        return ""

    async def _row(service: Any, sid: str) -> Any:
        try:
            return await service._row(sid)  # noqa: SLF001 — the service's own row read
        except SV.Refused:
            return None

    def held_for_rewind(sid: str) -> str:
        """Review 7 of 23-c: the claim of the Build › Code session ``sid``
        when it is a rewind's (``branching.CLAIM_REWIND``), else "". A read
        of the service that is already there (never starts one). Pure, on
        the loop."""
        from ...hosted.branching import CLAIM_REWIND

        live = getattr(getattr(d.platform, "hosted", None), "live", {}).get(sid)
        claim = str(getattr(live, "claim", "") or "")
        return claim if claim == CLAIM_REWIND else ""

    @app.post("/build/app/sessions/{sid}/council/plan")
    async def code_council_plan(sid: str, body: PlanBody) -> Any:
        """THE START CARD for a council asked from this Build › Code session
        (reads only; the host is found or made once)."""
        service = svc()
        row = await _row(service, sid)
        if row is None:
            return _no(H.GONE, 404)
        try:
            host = await asyncio.to_thread(H.host_for, d.platform.engine, row)
        except H.HostRefused as exc:
            return _no(str(exc), exc.status)
        events = await H.read_events(service, sid)
        task = (body.task or "").strip() or H.last_question(events)
        try:
            prep = await _C.prepare(d, host.id, task, list(body.seats or []))
        except _C.CouncilRefused as exc:
            return _no(str(exc), exc.status)
        # The tools are handed a summary of THIS session (its own log).
        prep.history = any(e.get("type") == "user" for e in events)
        _C.keep_plan(prep)
        return prep.card()

    @app.post("/build/app/sessions/{sid}/council/start")
    async def code_council_start(sid: str, body: StartBody) -> Any:
        """START what the card showed, the session held meanwhile; its log
        gets the ``council`` line the conversation draws the card from."""
        service = svc()
        row = await _row(service, sid)
        if row is None:
            return _no(H.GONE, 404)
        live = service._live(row)  # noqa: SLF001
        label = H.tool_label(row)
        try:
            service._claim(live, CLAIM_START)  # noqa: SLF001 — no message starts while the copies are made
        except SV.Refused:
            # Review 3 of 23-c: the one true reason (its reply, the council's
            # own Start or Keep, or whatever else holds it), never a reply
            # that does not run.
            return _no(H.held_words(live, label, keep=False))
        try:
            # Review 7 of 23-c: the session read AGAIN with it held. An archive,
            # a delete, a switch of coding tool or a move to another account
            # (each holds this same claim while it writes the row) that ended
            # between the first read and the claim is seen here, never acted
            # past with the row read before it.
            row = await _row(service, sid)
            if row is None:
                return _no(H.GONE, 404)
            if getattr(row, "archived_at", None) is not None:
                return _no(H.ARCHIVED)
            label = H.tool_label(row)
            # Anything still writing in its folder (its tool by itself, its
            # helpers, its check, a terminal, another Build › Code session's
            # reply there, a Chat › Code session working there): the copies
            # would catch the folder midway. Read with the session held, so
            # no message of its own starts meanwhile.
            busy = await asyncio.to_thread(H.folder_busy, service, row)
            if busy:
                return _no(f"{busy} {H.NOTHING_STARTED}")
            try:
                host = await asyncio.to_thread(H.host_for, d.platform.engine, row)
                shown = _C.take_plan(body.plan_id, host.id)
            except H.HostRefused as exc:
                return _no(str(exc), exc.status)
            except _C.CouncilRefused as exc:
                return _no(str(exc), exc.status)
            try:
                now = await _C.prepare(d, host.id, shown.task, shown.seats_in)
            except _C.CouncilRefused as exc:
                return _no(str(exc), exc.status)
            what = _C.changed(shown, now)
            if what:
                return _no(_C.PLAN_CHANGED.format(what=what))
            events = await H.read_events(service, sid)
            now.history = shown.history
            now.handoff = ""
            if any(s.kind == _C.KIND_TOOL for s in now.seats):
                now.handoff = await asyncio.to_thread(
                    H.hosted_handoff, events, folder=str(row.folder or ""), tool=label,
                    event_bus=getattr(d.platform, "event_bus", None),
                )
            turn_id = "bt_" + secrets.token_hex(8)
            busy = host_busy(host.id, start=True)
            if busy:
                # Review 2 of 23-c: the HOST is busy (a council still works, or
                # Keep lands): said in the council's words; the card stays good.
                _C.put_back(shown)
                return _no(busy)
            try:
                # Review 5 of 23-c: the copies are made under the folder's
                # lock, its busy rule read again inside it (``copy_locked``).
                lg = await maybe_start(d, host.id, shown.task, turn_id,
                                       SimpleNamespace(device_id=body.device_id or ""), council=now,
                                       hosted=True, copy_lock=lambda make: H.copy_locked(service, row, make))
            except H.CopyRefused as exc:
                # The folder became busy, or its lock stayed held: nothing was
                # copied, and the card stays good.
                _C.put_back(shown)
                return _no(str(exc))
            except SessionBusy:
                # (It became busy since the read above.)
                _C.put_back(shown)
                return _no(host_busy(host.id, start=True)
                           or H.COUNCIL_WORKING.format(nothing=H.NOTHING_STARTED_TAIL))
            if lg is None:  # never for a council (its request is never None)
                return _no("The council could not start.", 500)
            await H.write_event(service, sid, {"thread": host.id, "turn": turn_id,
                                               "task": " ".join(shown.task.split())[:600]})
            return {"thread": host.id, "turn": turn_id}
        except Exception as exc:  # noqa: BLE001 — said, never a bare 500
            from fastapi import HTTPException

            if isinstance(exc, HTTPException):
                return _no(str(exc.detail), exc.status_code)
            log.warning("a council from Build › Code could not start", exc_info=True)
            return _no(plain_failure("The council could not start.", exc), 500)
        finally:
            if live.claim == CLAIM_START:
                live.claim = ""

    @app.get("/build/app/sessions/{sid}/council")
    async def code_council_read(sid: str, thread: str = "", turn: str = "") -> Any:
        """The card of one council this session asked (while it is on screen)."""
        if not thread or not turn or len(thread) > 80 or len(turn) > 80:
            return _no(H.NOT_HOSTED, 404)
        row = await asyncio.to_thread(_host_row, d.platform.engine, sid, thread)
        if row is None:
            return _no(H.NOT_HOSTED, 404)
        lg = _turn_logs(d).get(turn)
        if lg is not None and getattr(lg, "thread_id", "") != thread:
            lg = None
        return await asyncio.to_thread(card_view, d.platform.engine, row, turn, lg)

    def _busy(thread: str, turn_id: str, *, keep: bool, undo: bool = False) -> "JSONResponse | None":
        said = host_busy(thread, turn_id=turn_id, keep=keep, undo=undo)
        return _no(said) if said else None

    def _git_answer(exc: Exception) -> JSONResponse:
        status = getattr(exc, "status", None)
        if isinstance(status, int):
            return _no(plain_failure("That could not be done right now. Try again in a moment.", exc), status)
        raise exc

    @app.post("/build/app/sessions/{sid}/council/keep")
    async def code_council_keep(sid: str, body: KeepBody) -> Any:
        """KEEP one attempt into THIS session's folder (or branch), the
        session held and its folder free while the files land."""
        service = svc()
        row = await _row(service, sid)
        if row is None:
            return _no(H.GONE, 404)
        host = await asyncio.to_thread(_host_row, d.platform.engine, sid, body.thread)
        if host is None:
            return _no(H.NOT_HOSTED, 404)
        refused = _busy(host.id, body.turn_id, keep=True)
        if refused is not None:
            return refused
        live = service._live(row)  # noqa: SLF001
        try:
            service._claim(live, CLAIM_KEEP)  # noqa: SLF001
        except SV.Refused:
            return _no(H.held_words(live, H.tool_label(row), keep=True))
        _STARTING.add(host.id)
        _GIT_ACTING.add(host.id)
        try:
            # The folder's busy rule (its check, its tool by itself, a helper,
            # a terminal, another session's reply or work there) is read INSIDE the
            # locks below, by ``attempts.keep`` (``council_hosts.
            # keep_refusal``): the check and the landing are one step.
            platform = d.platform
            archive = _archiver(d)
            folder = str(getattr(row, "folder", "") or "")

            def keep() -> dict[str, Any]:
                return A.keep(platform, host.id, body.turn_id, body.attempt, before_trash=archive,
                              hosted_held=True)

            return await asyncio.to_thread(
                _locked, host.id,
                lambda: _locked(f"app:{sid}", lambda: CK.folder_locked(folder, keep) if folder else keep()),
            )
        except A.AttemptsRefused as exc:
            return _no(str(exc), exc.status)
        except Exception as exc:  # noqa: BLE001 — GitRefused from a lock wait
            return _git_answer(exc)
        finally:
            _GIT_ACTING.discard(host.id)
            _STARTING.discard(host.id)
            if live.claim == CLAIM_KEEP:
                live.claim = ""

    @app.post("/build/app/sessions/{sid}/council/undo-keep")
    async def code_council_undo_keep(sid: str, body: DiscardBody) -> Any:
        """Next leaps 23-d: UNDO KEEP of a council on plain copies, asked
        from this session — held as Keep holds it, under the same locks
        (the host's git lock, the session's and the folder's)."""
        service = svc()
        row = await _row(service, sid)
        if row is None:
            return _no(H.GONE, 404)
        host = await asyncio.to_thread(_host_row, d.platform.engine, sid, body.thread)
        if host is None:
            return _no(H.NOT_HOSTED, 404)
        refused = _busy(host.id, body.turn_id, keep=True, undo=True)
        if refused is not None:
            return refused
        live = service._live(row)  # noqa: SLF001
        try:
            service._claim(live, CLAIM_KEEP)  # noqa: SLF001
        except SV.Refused:
            return _no(H.held_words(live, H.tool_label(row), keep=True, undo=True))
        _STARTING.add(host.id)
        _GIT_ACTING.add(host.id)
        try:
            platform = d.platform
            folder = str(getattr(row, "folder", "") or "")

            def undo() -> dict[str, Any]:
                return A.undo_keep(platform, host.id, body.turn_id, hosted_held=True)

            return await asyncio.to_thread(
                _locked, host.id,
                lambda: _locked(f"app:{sid}", lambda: CK.folder_locked(folder, undo) if folder else undo()),
            )
        except A.AttemptsRefused as exc:
            return _no(str(exc), exc.status)
        except Exception as exc:  # noqa: BLE001 — GitRefused from a lock wait
            return _git_answer(exc)
        finally:
            _GIT_ACTING.discard(host.id)
            _STARTING.discard(host.id)
            if live.claim == CLAIM_KEEP:
                live.claim = ""

    @app.post("/build/app/sessions/{sid}/council/discard")
    async def code_council_discard(sid: str, body: DiscardBody) -> Any:
        """DISCARD ALL of one council this session asked: every attempt's
        copy to the trash, every branch kept, its tool sessions archived."""
        host = await asyncio.to_thread(_host_row, d.platform.engine, sid, body.thread)
        if host is None:
            return _no(H.NOT_HOSTED, 404)
        refused = _busy(host.id, body.turn_id, keep=False)
        if refused is not None:
            return refused
        # Review 7 of 23-c: never while the session is being rewound. Its
        # rewind holds it from BEFORE it reads the council's line and card to
        # the cut, and this look and the hold below are one step on the loop
        # (nothing awaited between), so Discard all never lands inside that.
        held = held_for_rewind(sid)
        if held:
            return _no(H.HELD.format(what=held, nothing=H.NOTHING_CHANGED_TAIL))
        _STARTING.add(host.id)
        _GIT_ACTING.add(host.id)
        platform = d.platform
        try:
            archive = _archiver(d)
            return await asyncio.to_thread(
                _locked, host.id,
                lambda: A.discard(platform, host.id, body.turn_id, before_trash=archive, hosted_held=True),
            )
        except A.AttemptsRefused as exc:
            return _no(str(exc), exc.status)
        except Exception as exc:  # noqa: BLE001 — GitRefused from the lock wait
            return _git_answer(exc)
        finally:
            _GIT_ACTING.discard(host.id)
            _STARTING.discard(host.id)


__all__ = ["CLAIM_KEEP", "CLAIM_START", "DiscardBody", "KeepBody", "PlanBody", "StartBody", "card_view", "live_attempts", "register"]
