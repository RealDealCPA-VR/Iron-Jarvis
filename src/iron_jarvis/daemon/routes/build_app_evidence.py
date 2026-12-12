"""BEFORE AND AFTER PICTURES under a Build › Code reply — the routes (R5.18,
phase 27-c, ``harness/evidence_tools``).

* ``POST /build/app/sessions/{sid}/evidence {turn_id}`` — Show me: the after
  picture of the folder's page, taken now for that reply (its before, when
  one was taken, is kept), written into the session's log as the reply's
  newest ``pictures`` record. The same rules as Chat › Code's
  (``routes/build_evidence``): refused in words while a reply runs or its
  pictures are being taken, for an archived session, under Emergency stop,
  for a reply that is not in the session, and for a folder that names no
  page; the picture is of the page AS IT IS NOW, so only the session's NEWEST
  reply, only one that changed a screen file, and never over an after picture
  the reply already has (:func:`not_offered`; asked again once the picture is
  taken, before it is kept). A picture that cannot be taken is said (409),
  never invented. The answer carries ``offer``: True ONCE ever, while "Take
  before and after pictures by themselves" was never chosen (D-27.1).
* ``GET /build/app/sessions/{sid}/evidence/{turn_id}/{item}`` — a kept
  picture (``before`` | ``after``), to the user's screen only.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response

from ...harness import evidence as E
from ...harness import evidence_tools as ET
from .build_evidence import (
    NO_REPLY,
    NO_SCREEN,
    NOT_KEPT,
    NOT_NEWEST,
    STARTED_MEANWHILE,
    EvidenceBody,
)

ARCHIVED = "This session is archived. Bring it back to take pictures."
RUNNING = "A reply is still running in this session. Press Show me when it has finished."
DELETED = "This session was deleted, so the picture was not kept."

#: One Show me at a time per session (a second press waits for the first).
_LOCKS: dict[str, asyncio.Lock] = {}


def not_offered(events: list[dict[str, Any]], turn_id: str, *, after_too: bool = True) -> str:
    """Why Show me is NOT for reply ``turn_id`` ("" when it is): it must be
    the session's newest reply, its record must say it changed a screen
    file, and (``after_too``) it must not have its after picture yet. Pure."""
    from ...hosted.panes import turns_of

    turns = turns_of(events)
    if turn_id not in {t["id"] for t in turns}:
        return NO_REPLY
    if turns[-1]["id"] != turn_id:
        return NOT_NEWEST
    rec = ET.records_of(events).get(turn_id)
    if rec is None or not E.changed_screen(rec):
        return NO_SCREEN
    if after_too and E.has_after(rec):
        return E.HAS_AFTER_WORDS
    return ""


def register(app: FastAPI, d: Any) -> None:
    from ...hosted import service as S
    from ...hosted import store

    def svc() -> Any:
        return S.service_for(d.platform)

    def _busy(live: Any, sid: str) -> bool:
        turn = getattr(live, "turn", None)
        return (turn is not None and getattr(turn, "running", False)) or ET.picturing(sid)

    async def _events(live: Any) -> list[dict[str, Any]]:
        got, _total, _dropped = await asyncio.to_thread(live.log.read, 2000)
        return list(got)

    @app.post("/build/app/sessions/{sid}/evidence")
    async def app_show_me(sid: str, body: EvidenceBody) -> Any:
        """Show me: the after picture of the reply ``turn_id``, now."""
        service = svc()
        try:
            row = await service._row(sid)
        except S.Refused as r:
            return JSONResponse(status_code=r.status, content={"detail": r.sentence})
        if getattr(row, "archived_at", None) is not None:
            return JSONResponse(status_code=409, content={"detail": ARCHIVED})
        live = service._live(row)
        if _busy(live, sid):
            return JSONResponse(status_code=409, content={"detail": RUNNING})
        if ET._emergency(d.platform):  # noqa: SLF001 — nothing starts under it
            return JSONResponse(status_code=409, content={"detail": ET.SHOW_ME_EMERGENCY})
        if ET.own_copy(row):
            # 22-b: the folder's page shows the picked folder, never this
            # session's own copy (the screen offers no Show me here).
            return JSONResponse(status_code=409, content={"detail": ET.OWN_COPY_WORDS})
        why = not_offered(await _events(live), body.turn_id, after_too=False)
        if why:
            return JSONResponse(status_code=404 if why == NO_REPLY else 409, content={"detail": why})
        page = await asyncio.to_thread(ET.page_of, service.engine, ET._picked(row),  # noqa: SLF001
                                       config=getattr(d.platform, "config", None))
        address = str((page or {}).get("address") or "")
        if not address:
            return JSONResponse(status_code=409, content={"detail": ET.SHOW_ME_NO_PAGE})
        home = d.platform.config.home

        async def still() -> str:
            # Asked again once the picture is taken, before it is kept.
            if service.live.get(sid) is not live:
                return DELETED  # its pictures went to the trash meanwhile
            if _busy(live, sid):
                return STARTED_MEANWHILE
            if ET._emergency(d.platform):  # noqa: SLF001
                return ET.SHOW_ME_EMERGENCY
            return not_offered(await _events(live), body.turn_id)

        lock = _LOCKS.setdefault(sid, asyncio.Lock())
        async with lock:
            try:
                # The record as it is NOW (a press that waited on the lock
                # finds the after the first one kept).
                current = ET.records_of(await _events(live)).get(body.turn_id)
                if ET._emergency(d.platform):  # noqa: SLF001 — read again right before the browser starts
                    # (pressed while this press waited its turn or read the page).
                    return JSONResponse(status_code=409, content={"detail": ET.SHOW_ME_EMERGENCY})
                rec = await E.take_after_now(home, sid, body.turn_id, address, current, still=still)
            except E.Refused as exc:
                return JSONResponse(status_code=409, content={"detail": str(exc)})
            except E.PictureProblem as exc:
                return JSONResponse(status_code=409, content={"detail": f"No picture: {E._plain(str(exc))}"})  # noqa: SLF001
            except Exception:  # noqa: BLE001 — said, never a made-up picture
                E.log.warning("Show me failed for Build › Code session %s", sid, exc_info=True)
                return JSONResponse(status_code=409, content={
                    "detail": "No picture: it could not be taken. Try again in a moment.",
                })
            if service.live.get(sid) is not live or ET.gone(sid):
                # Deleted while the picture was being kept (after ``still``):
                # what was kept follows its pictures to the trash.
                await asyncio.to_thread(E.trash_session_evidence, home, sid)
                return JSONResponse(status_code=409, content={"detail": DELETED})
            if not ET.write_record(service, sid, body.turn_id, rec):
                return JSONResponse(status_code=409, content={
                    "detail": "The picture was taken but could not be kept on the reply. Try again.",
                })
        offer = E.offer_due(d.platform.config)
        if offer:
            await asyncio.to_thread(E.mark_offered, home)
        return {"evidence": rec, "offer": offer}

    @app.get("/build/app/sessions/{sid}/evidence/{turn_id}/{item}")
    async def app_evidence_picture(sid: str, turn_id: str, item: str) -> Any:
        """A kept picture of a reply (to the user's screen only)."""
        row = await asyncio.to_thread(store.get, d.platform.engine, sid)
        if row is None:
            return JSONResponse(status_code=404, content={"detail": "No such Code-view session."})
        if item not in E.ITEM_IDS:
            return JSONResponse(status_code=404, content={"detail": NOT_KEPT})
        path = await asyncio.to_thread(E.picture_file, d.platform.config.home, sid, turn_id, item)
        if path is None:
            return JSONResponse(status_code=404, content={"detail": NOT_KEPT})
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError:
            return JSONResponse(status_code=404, content={"detail": NOT_KEPT})
        return Response(content=data, media_type="image/png")
