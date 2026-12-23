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
from fastapi.responses import JSONResponse

from ...harness import evidence as E
from ...harness import evidence_tools as ET
from . import _coding_shared as CS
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

        async def _get_current() -> Any:
            return ET.records_of(await _events(live)).get(body.turn_id)

        async def _pre_capture() -> JSONResponse | None:
            if ET._emergency(d.platform):  # noqa: SLF001 — read again right before the browser starts
                return JSONResponse(status_code=409, content={"detail": ET.SHOW_ME_EMERGENCY})
            return None

        async def _post_capture() -> JSONResponse | None:
            if service.live.get(sid) is not live or ET.gone(sid):
                await asyncio.to_thread(E.trash_session_evidence, home, sid)
                return JSONResponse(status_code=409, content={"detail": DELETED})
            return None

        async def _save(rec: dict[str, Any]) -> bool:
            return bool(ET.write_record(service, sid, body.turn_id, rec))

        return await CS.run_show_me(
            home,
            d.platform.config,
            sid,
            body.turn_id,
            address,
            lock,
            get_current=_get_current,
            still=still,
            save_record=_save,
            pre_capture_check=_pre_capture,
            post_capture_check=_post_capture,
            log_label="Build › Code session",
        )

    @app.get("/build/app/sessions/{sid}/evidence/{turn_id}/{item}")
    async def app_evidence_picture(sid: str, turn_id: str, item: str) -> Any:
        """A kept picture of a reply (to the user's screen only)."""
        row = await asyncio.to_thread(store.get, d.platform.engine, sid)
        if row is None:
            return JSONResponse(status_code=404, content={"detail": "No such Code-view session."})
        if item not in E.ITEM_IDS:
            return JSONResponse(status_code=404, content={"detail": NOT_KEPT})
        return await CS.serve_evidence_picture(
            d.platform.config.home, sid, turn_id, item, allow_jpeg=False, not_kept_detail=NOT_KEPT
        )
