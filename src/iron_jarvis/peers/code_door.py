"""Next leaps 12-c: the door another of your computers starts coding work through.

Two routes, each behind the pairing's own token AND its "Start coding work
here" switch, read every time (``door.peer_for``):

* ``GET /peer/v1/code/folders`` — the folders this computer switched on for
  that computer, by name, the last two parts of the path, and an id (never
  the path itself). Nothing else is offered.
* ``POST /peer/v1/code`` — one folder of that list (by its id, resolved
  against the list as it is NOW: a folder that is not on it is refused here),
  the words, ``now`` or ``tonight``, and Local only. ``check`` answers the
  card's facts after every check 12-a runs (``phone_code.problem``: the
  words, Emergency stop, the folder, the model's limit, Local only) and keeps
  nothing. Otherwise ONE night task is added with exactly those words
  (started now inside the night shift's limits, or queued for tonight:
  D-12.1), its answer key kept in the vault, and the switch read again once
  the task exists. It runs under this computer's own night rules: its own
  branch, committed, never pushed or merged (D-12.2). Its ending goes home
  through ``harness/peer_code.send_ending``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from ..core.logging import get_logger
from . import allows as A

log = get_logger(__name__)

#: The most of one request read.
BODY_BYTES = 64 * 1024

BAD_BODY = "That is not a coding-work request this computer understands."
TOO_LARGE = "That request is too large."
NO_ANSWER_WAY = (
    "It sent no way to tell it how the work ends, so nothing was started. Update Iron Jarvis on the computer "
    "that asked."
)
NOT_KEPT = "This computer could not keep the task. Try again."


def not_listed_words(this_name: str) -> str:
    here = this_name or "this computer"
    return (f"That folder is not one {here} lets this computer start coding work in. On {here}, add it under "
            "“Start coding work here” in Settings › Connections › Your other computers.")


def _text(value: Any, cap: int) -> str:
    return str(value)[:cap] if isinstance(value, str) else ""


def validate(raw: Any) -> "tuple[dict[str, Any] | None, str]":
    """The request's fields, or ``(None, why)``. Pure."""
    from ..harness import phone_code as PC

    if not isinstance(raw, dict):
        return None, BAD_BODY
    folder = _text(raw.get("folder"), 40)
    words = " ".join(_text(raw.get("words"), PC.MAX_PHONE_WORDS + 1).split())
    when = _text(raw.get("when"), 20).strip().lower() or PC.WHEN_NOW
    if not re.fullmatch(r"[0-9a-f]{8,40}", folder) or when not in (PC.WHEN_NOW, PC.WHEN_TONIGHT):
        return None, BAD_BODY
    for key in ("check", "local_only"):
        if key in raw and not isinstance(raw[key], bool):
            return None, BAD_BODY
    return {
        "folder": folder,
        "words": words,
        "when": when,
        "check": raw.get("check") is True,
        "local_only": raw.get("local_only") is True,
        "conversation_id": _text(raw.get("conversation_id"), 200).strip(),
        "reply_to": _text(raw.get("reply_to"), 500).strip(),
        "reply_token": _text(raw.get("reply_token"), 512).strip(),
    }, ""


def _drop(engine: Any, task_id: str) -> bool:
    """Remove a task this door just added, while it is still queued (the
    switch went off between). The check and the delete are one transaction,
    through the one way a night task leaves the store (``night.forget_tasks``,
    25-c review 12). BLOCKING."""
    from ..core.db import session_scope
    from ..harness import night as N

    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, str(task_id))
        if row is None or row.state != N.QUEUED:
            return False
        if not N.forget_tasks(db, [row], only_state=N.QUEUED):
            db.rollback()
            return False
        db.commit()
        return True


def _stop_one(d: Any, task_id: str) -> None:
    """Stop ONE task this door added that the night loop already started
    (the Tonight list's own Cancel). BLOCKING; never raises."""
    from ..daemon.routes.night import cancel_night_task
    from ..harness import night as N

    try:
        cancel_night_task(d, str(task_id))
    except N.NightRefused:
        pass
    except Exception:  # noqa: BLE001
        log.warning("night task %s could not be stopped", task_id, exc_info=True)


def _task_to_stop(engine: Any, peer_id: str, their_id: str, conversation_id: str) -> "dict[str, Any] | None":
    """H-30: the night task THIS pairing started here that a stop names: by
    its id, or (a Start whose answer was lost) by the conversation its ending
    goes home to. Never another computer's work, never this computer's own.
    BLOCKING."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..harness import night as N

    asked = f"{N.ASKED_FROM_PEER}{peer_id}"
    with session_scope(engine) as db:
        if their_id:
            row = db.get(N.NightTaskRecord, their_id)
            if row is not None and str(row.asked_from or "") == asked:
                return N.view(row)
        if not conversation_id:
            return None
        rows = db.exec(select(N.NightTaskRecord).where(N.NightTaskRecord.asked_from == asked)).all()
        for row in rows:
            try:
                report = json.loads(str(row.report_json or "") or "{}")
            except ValueError:
                continue
            reply = report.get("reply") if isinstance(report, dict) else None
            if isinstance(reply, dict) and str(reply.get("conversation_id") or "") == conversation_id:
                return N.view(row)
    return None


def register(app: FastAPI, d: Any) -> None:
    """Install the two routes (called from ``daemon/routes/peers.register``)."""
    from ..agents import task_door as td
    from ..daemon.auth import PEER_CODE_FOLDERS_PATH, PEER_CODE_PATH
    from ..harness import night as N
    from ..harness import peer_code as PCD
    from ..harness import phone_code as PC
    from .door import _source, peer_for
    from .store import store_for

    async def _heard(peer: Any, request: Request) -> None:
        """That computer was just heard from: noted, and the endings this
        computer still owes it are tried now (``task_door.retry_owed_soon``,
        at most once a minute; its v1.509.0 rule: a request from another
        address than the pairing's starts nothing)."""
        source = _source(request)
        try:
            await asyncio.to_thread(lambda: store_for(d.platform).note_heard(peer.id, source))
            if not td.came_from_elsewhere(source, getattr(peer, "address", "")):
                td.retry_owed_soon(d.platform, peer_id=str(peer.id))
        except Exception:  # noqa: BLE001 — bookkeeping only
            pass

    async def _this_name() -> str:
        try:
            return str(await asyncio.to_thread(lambda: store_for(d.platform).this_name()) or "")
        except Exception:  # noqa: BLE001
            return ""

    async def _stop(peer: Any, raw: dict[str, Any]) -> Any:
        """``{stopped: queued | running | ended | none, state}``: what the
        stop did to the work this pairing started here."""
        from ..daemon.routes.night import cancel_night_task
        from ..harness import night as N

        their = _text(raw.get("stop"), 80).strip()
        conversation = _text(raw.get("conversation_id"), 200).strip()
        engine = d.platform.engine
        task = await asyncio.to_thread(_task_to_stop, engine, str(peer.id), their, conversation)
        if task is None:
            return {"ok": True, "stopped": "none"}
        if task.get("state") in N.ENDED:
            return {"ok": True, "stopped": "ended", "state": task.get("state")}
        try:
            out = await asyncio.to_thread(cancel_night_task, d, str(task["id"]))
        except N.NightRefused as exc:
            now = await asyncio.to_thread(N.get_task, engine, str(task["id"]))
            if now is not None and now.get("state") in N.ENDED:
                return {"ok": True, "stopped": "ended", "state": now.get("state")}
            return JSONResponse(status_code=409, content={"detail": str(exc)})
        after = (out or {}).get("task") or {}
        log.info("coding work from %s stopped at its request (%s)", peer.name, task["id"])
        return {"ok": True, "stopped": "queued" if after.get("state") == N.STOPPED else "running",
                "state": str(after.get("state") or "")}

    @app.get(PEER_CODE_FOLDERS_PATH)
    async def peer_code_folders(request: Request) -> dict[str, Any]:
        """The folders this computer lets that computer start coding work
        in: names, the last two parts of each path, ids. Its token and its
        switch first."""
        peer = await peer_for(d.platform, request, A.CODE)
        folders = await asyncio.to_thread(PCD.listed_folders, d.platform, peer)
        await _heard(peer, request)
        return {"folders": [{"id": f["id"], "name": f["name"], "where": f["where"]} for f in folders]}

    @app.post(PEER_CODE_PATH)
    async def peer_code(request: Request) -> Any:
        """One card's facts (``check``), or ONE night task with exactly the
        words sent. Its token and its switch first, then the folder against
        the list as it is now, then every check the night task runs."""
        from .hand_over_door import _read_capped

        platform = d.platform
        peer = await peer_for(platform, request, A.CODE)
        raw = await _read_capped(request, BODY_BYTES, TOO_LARGE)
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            raise HTTPException(status_code=400, detail=BAD_BODY) from None
        if isinstance(parsed, dict) and "stop" in parsed:
            # H-30: "stop 1" on that computer's phone. Stopping only narrows:
            # the token and the switch above, and only work THIS pairing
            # started here (the Tonight list's own Cancel).
            await _heard(peer, request)
            return await _stop(peer, parsed)
        body, why = validate(parsed)
        if body is None:
            raise HTTPException(status_code=400, detail=why)
        folders = await asyncio.to_thread(PCD.listed_folders, platform, peer)
        folder = next((f for f in folders if f["id"] == body["folder"]), None)
        if folder is None:
            raise HTTPException(status_code=403, detail=not_listed_words(await _this_name()))
        await _heard(peer, request)

        def _wire(words: str) -> str:
            # Only the folder's last two parts leave this computer, whatever
            # a check's words name (a folder moved away names its whole path).
            return PCD.off_the_wire(words, folder["path"], str(getattr(platform.config, "home", "") or ""))

        why = await PC.problem(platform, folder["path"], body["words"], local_only=body["local_only"])
        if why:
            return JSONResponse(status_code=409, content={"detail": _wire(why)})
        if body["check"]:
            card = await asyncio.to_thread(
                PC.card_words, platform, folder["name"], folder["path"], body["words"], body["when"])
            return {"ok": True, "card": card, "name": folder["name"], "where": folder["where"]}
        if not (body["conversation_id"] and body["reply_token"] and td.valid_reply_to(body["reply_to"])):
            raise HTTPException(status_code=400, detail=NO_ANSWER_WAY)
        spec = td.reply_spec(
            reply_to=body["reply_to"], conversation_id=body["conversation_id"], caller=str(peer.name),
            peer_id=str(peer.id), address=str(peer.address or ""), came_from=_source(request),
        )
        report = {"caller": td.clean_caller(peer.name), "peer_id": str(peer.id), "name": folder["name"],
                  "reply": spec}
        tonight = body["when"] == PC.WHEN_TONIGHT
        wait = "" if tonight else await asyncio.to_thread(PC._wait_words, platform, folder["path"])  # noqa: SLF001
        try:
            task = await asyncio.to_thread(functools.partial(
                N.add_task, platform.engine, folder=folder["path"], words=body["words"], start_now=not tonight,
                asked_from=f"{N.ASKED_FROM_PEER}{peer.id}", report_json=json.dumps(report),
                local_only=body["local_only"],
            ))
        except N.NightRefused as exc:
            return JSONResponse(status_code=409, content={"detail": _wire(str(exc))})
        tid = str(task["id"])
        try:
            await asyncio.to_thread(td.store_reply_token, platform.secrets, tid, body["reply_token"], peer.name)
        except Exception:  # noqa: BLE001 — a task whose ending cannot go home is not kept
            log.warning("coding work from %s: its answer key could not be kept", peer.name, exc_info=True)
            await asyncio.to_thread(_drop, platform.engine, tid)
            return JSONResponse(status_code=503, content={"detail": NOT_KEPT})
        # The switch and the list read AGAIN now the task exists: turned off
        # in between, the task goes and the request is refused; if the night
        # loop already started it, THIS task stops (never that computer's
        # other work: only this folder may have left the list) and it is
        # answered as started, so its "Stopped" goes home like any ending.
        fresh = await asyncio.to_thread(lambda: store_for(platform).get_by_id(str(peer.id)))
        still = fresh is not None and A.may(fresh, A.CODE) and any(
            f["id"] == folder["id"] for f in await asyncio.to_thread(PCD.listed_folders, platform, fresh))
        if not still:
            if await asyncio.to_thread(_drop, platform.engine, tid):
                await asyncio.to_thread(td._forget_reply_token, platform.secrets, tid)  # noqa: SLF001
                raise HTTPException(status_code=403,
                                    detail=A.switch_off_words(A.CODE, await _this_name(), peer.name))
            await asyncio.to_thread(_stop_one, d, tid)
        from ..daemon.routes.night import wake_night_loop

        wake_night_loop()
        window = ""
        if tonight:
            from ..harness.night_window import clock_words

            start, end = N.window_of(platform.config)
            window = f"between {clock_words(start)} and {clock_words(end)}"
        log.info("coding work from %s kept as night task %s", peer.name, tid)
        return JSONResponse(status_code=202, content={
            "ok": True, "id": tid, "started": "queued" if (tonight or wait) else "started",
            "wait": _wire(wait.strip()), "window": window,
        })
