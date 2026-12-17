"""THE SEALED ROOM'S ROUTES (next leaps 29-a, master plan R3.9).

* ``GET /build/night/room`` — how the sealed room stands on this PC (ready or
  not, and why; the engine's name; the setting) and the folders whose room
  was set up or declined. Settings › Agents & automation › Night shift reads
  it (only while that section is open).
* ``POST /build/night/room {folder, answer, image?, prepare?, dep_paths?}`` —
  the folder's answer on the Tonight card: ``yes`` keeps EXACTLY the image,
  install step and package folders the card showed (the yes that names the
  download, D-29.3, and the one step with the network, D-29.2); ``no`` = its
  night tasks run as before ("not sealed"); ``forget`` = ask again (and its
  package volumes are removed).

* ``POST /build/night/room/setup {confirm: true}`` — 29-d (R5.21): set up
  the sealed room on a Windows PC with no Docker or Podman (Iron Jarvis's
  own small Linux, ``sandbox/room_wsl``). Refused without ``confirm``: the
  page's card names the download and where it comes from first (D-29.3).
  Runs in the background; the view's ``setup`` says its step, then its
  answer. It never turns a Windows feature on.

The Tonight list's own read (``GET /build/night``) carries ``room`` with ONE
card per folder of a queued task that has no answer yet (:func:`list_part`);
29-c: none when the room is bubblewrap's (nothing to download or set up).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


class RoomSetup(BaseModel):
    #: The card's yes (it named the download and where it comes from).
    confirm: bool = False


class RoomAnswer(BaseModel):
    folder: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=2, max_length=10)
    image: str = Field(default="", max_length=200)
    prepare: str = Field(default="", max_length=500)
    dep_paths: list[str] = Field(default_factory=list, max_length=6)
    #: 29-b: the ports a sealed session's page door leads to (the card's own).
    ports: list[int] = Field(default_factory=list, max_length=4)


def list_part(d: Any, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """``room`` on ``GET /build/night``: how the room stands, and one card
    per folder of a QUEUED task with no answer yet — only while the setting
    is on and a room works on this PC. The engine is asked only when a task
    is queued (remembered a minute). BLOCKING."""
    from ...harness import folder_defaults as FD
    from ...harness import night as N
    from ...harness import night_room as NR
    from ...sandbox import room as R

    config = d.platform.config
    on = bool(getattr(config, "night_sealed", True))
    queued = [t for t in tasks if t.get("state") == N.QUEUED and not t.get("try_on")]
    if not on or not queued:
        return {"on": on, "ready": None, "engine": "", "reason": "", "asks": []}
    st = R.status()
    asks: list[dict[str, Any]] = []
    # 29-c / 29-d: bubblewrap's room (on Linux, or in Iron Jarvis's own small
    # Linux) downloads nothing for a folder and has no setup step, so there
    # is nothing to ask a folder.
    if st.ready and not R.imageless(st.kind):
        seen: set[str] = set()
        from ...harness.sessions import folder_key

        for t in queued:
            folder = str(t.get("folder") or "")
            key = folder_key(folder)
            if not key or key in seen:
                continue
            seen.add(key)
            if FD.read_room(d.platform.engine, folder) is not None:
                continue
            # Review of 29-e (round 4): a folder (or its repository) that is
            # or holds a sign-in is never put in a room, so its task runs as
            # before, "Not sealed" and why (``NR.decide``): no card asks to
            # set one up.
            from ...harness.sealed_session import new_session_places

            if R.sign_in_misfit(("its folder", folder), *new_session_places(folder)):
                continue
            asks.append(NR.card(folder, st.engine.label if st.engine else ""))
    return {"on": on, **st.public(), "asks": asks}


def register(app: FastAPI, d: Any) -> None:
    @app.get("/build/night/room")
    async def night_room_view() -> dict[str, Any]:
        from ...harness import night_room as NR

        return await asyncio.to_thread(NR.view, d.platform.config, d.platform.engine)

    @app.post("/build/night/room/setup")
    async def night_room_setup(body: RoomSetup) -> dict[str, Any]:
        """29-d: set up Iron Jarvis's own small Linux as the sealed room (the
        card's yes). Answers with the view (its ``setup`` part)."""
        from ...harness import night_room as NR
        from ...sandbox import room_wsl as RW

        if not body.confirm:
            raise HTTPException(status_code=400, detail=RW.SETUP_WORDS)
        try:
            await asyncio.to_thread(RW.setup_for(d.platform.config.home).start)
        except RW.SetupRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return await asyncio.to_thread(NR.view, d.platform.config, d.platform.engine)

    @app.post("/build/night/room")
    async def night_room_answer(body: RoomAnswer) -> dict[str, Any]:
        from ...core.ids import utcnow
        from ...harness import folder_defaults as FD
        from ...harness import night_room as NR

        answer = body.answer.strip().lower()
        folder = body.folder.strip()
        engine = d.platform.engine
        if answer == "forget":
            await asyncio.to_thread(NR.forget, engine, folder, d.platform.config.home)
            return await asyncio.to_thread(NR.view, d.platform.config, engine)
        if answer not in FD.ROOM_ANSWERS:
            raise HTTPException(status_code=400, detail="Answer yes, no or forget.")
        value: dict[str, Any] = {"answer": answer, "at": utcnow().isoformat()}
        if answer == "yes":
            value.update(image=body.image, prepare=body.prepare, dep_paths=list(body.dep_paths),
                         ports=list(body.ports))
        try:
            await asyncio.to_thread(FD.save_room, engine, folder, value)
        except FD.DefaultsRefused as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return await asyncio.to_thread(NR.view, d.platform.config, engine)


__all__ = ["RoomAnswer", "RoomSetup", "list_part", "register"]
