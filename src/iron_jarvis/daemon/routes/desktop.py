"""The Programs section's routes (next leaps 35-a), under Settings ›
Permissions & ledger › Programs.

* ``GET   /desktop/programs``  the programs Jarvis asked about, with what it
  may do in each, and the never list: the fixed classes (words only) and the
  programs the user added. Starts no child, reads no window.
* ``PATCH /desktop/programs``  ``{path, access}``: a program's switch: ``off``
  (No), ``read`` (Read only) or ``act`` (Read and act, 35-b). Only a program
  that has a row (it was asked about); a program on the never list cannot be
  switched on. One transaction (``DesktopPrograms.switch``). 35-c:
  ``{path, unattended: false}`` takes back "may run with nobody there"; this
  route never turns it ON (only a schedule's Allow does, below).
* ``POST  /desktop/never``     ``{name}``: add a program to the list Jarvis
  never touches (its name or its program file). There is no route that takes
  one off (D-35.1): the press says so before it is made.
* ``POST  /desktop/stop``      ``{turn?}``: next leaps 35-b. Stops Jarvis acting
  in other programs' windows AT ONCE: every desktop action running (of that
  chat turn, or all of them) is cancelled, its helper killed, and every later
  desktop action of those turns is refused. The desktop app's Stop button and
  its hotkey call it; so does a chat's own Stop (``routes/chat.py``).
* ``GET   /desktop/replays/{schedule}`` 35-c: what running a schedule's saved
  desktop task with nobody there still needs: each program by name, and
  whether its standing OK for the task as it is now is live.
* ``POST  /desktop/replays/{schedule}/allow`` ``{programs, steps_hash}``:
  35-c. The person's yes, naming every program the task works in, for the
  version of the task the row showed (``steps_hash`` from the GET above;
  another version is refused: ``desktop/replay.allow_schedule``).
* ``POST  /desktop/precheck`` ``{task}``: 35-c. A saved task's pre-check: find
  its first window and the control its first step needs. Reads only.
* ``POST  /desktop/acting/shown`` ``{id}``: H-15. The desktop app's word that
  the Stop button and the Stop key are up for the action ``id`` (it sends it
  once it shows them for the action's start frame). Jarvis does nothing in
  a program's window until it comes (``desktop/acting.stop_shown``).
* ``GET   /desktop/acting/tasks``: 35-c. The steps of saved desktop tasks'
  runs under way (``steps``: each start frame and whether it still waits for
  the Stop control) and how many runs there are (``tasks``). The desktop app
  reads it every few seconds, with or without a window open, and shows the
  Stop button and key for each step itself: with the window closed to the
  tray, or not opened since sign-in, no page hears ``desktop.acting``. A
  chat's actions are never listed.

Registered from ``routes/browser.register`` so the app factory is unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ...desktop.never import listed_words
from ...desktop.programs import SETTABLE, NeverRefused

logger = logging.getLogger(__name__)

NO_STORE = "This install cannot keep which programs Jarvis may read."
NO_ROW = "Jarvis has not asked about that program yet. It asks once, by name, the first time it needs to read it."
NEVER_ON = "That program is on the list of programs Jarvis never touches, so it cannot be switched on."
NOT_YET = "A program's switch is No, Read only, or Read and act."
ONLY_OFF = (
    "“May run with nobody there” is given on a schedule's row (Allow), never here; it can only be turned "
    "off here."
)
ALLOW_FAILED = "That yes could not be kept. Nothing was changed."


class ProgramBody(BaseModel):
    """``PATCH /desktop/programs``."""

    path: str
    access: str | None = None
    #: 35-c: only False (take back "may run with nobody there").
    unattended: bool | None = None


class AllowBody(BaseModel):
    """``POST /desktop/replays/{schedule}/allow``: every program named, and
    the version of the task the row showed."""

    programs: list[str]
    steps_hash: str = ""


class PrecheckBody(BaseModel):
    """``POST /desktop/precheck``."""

    task: str


class StopBody(BaseModel):
    """``POST /desktop/stop``: one chat turn's desktop actions, or all."""

    turn: str = ""


class ShownBody(BaseModel):
    """``POST /desktop/acting/shown``: the action whose Stop control is up."""

    id: str


class NeverBody(BaseModel):
    """``POST /desktop/never``."""

    name: str


def _store(d: Any) -> Any:
    return getattr(getattr(d, "platform", None), "desktop_programs", None)


def state(store: Any) -> dict[str, Any]:
    """What the section shows. BLOCKING."""
    from ...desktop.client import available  # noqa: PLC0415

    return {
        "available": available(),
        "programs": store.all() if store is not None else [],
        "never": listed_words(),
        "never_yours": store.never_names() if store is not None else [],
    }


def register(app: FastAPI, d: Any) -> None:
    @app.get("/desktop/programs")
    async def desktop_programs() -> dict[str, Any]:
        return await asyncio.to_thread(state, _store(d))

    @app.patch("/desktop/programs")
    async def desktop_program_set(body: ProgramBody) -> dict[str, Any]:
        store = _store(d)
        if store is None:
            raise HTTPException(status_code=404, detail=NO_STORE)
        if body.unattended is True:
            raise HTTPException(status_code=400, detail=ONLY_OFF)
        if body.access is None and body.unattended is False:

            def off() -> dict[str, Any]:
                try:
                    return store.unattended_off(body.path)
                except KeyError:
                    raise HTTPException(status_code=404, detail=NO_ROW) from None

            return {"program": await asyncio.to_thread(off)}
        access = str(body.access or "").strip().lower()
        if access not in SETTABLE:
            raise HTTPException(status_code=400, detail=NOT_YET)

        def write() -> dict[str, Any]:
            # Checked and written in ONE transaction (DesktopPrograms.switch).
            # 35-b: a person's Read only / Read and act is an answer about
            # acting too, so Jarvis does not ask about acting afterwards.
            try:
                return store.switch(body.path, access, answers_act=True)
            except KeyError:
                raise HTTPException(status_code=404, detail=NO_ROW) from None
            except PermissionError:
                raise HTTPException(status_code=409, detail=NEVER_ON) from None

        after = await asyncio.to_thread(write)
        return {"program": after}

    @app.post("/desktop/stop")
    async def desktop_stop(body: StopBody | None = None) -> dict[str, Any]:
        from ...desktop import acting  # noqa: PLC0415

        turn = str(getattr(body, "turn", "") or "").strip()[:200]
        # On the loop, no I/O: each running action is cancelled at once.
        stopped = acting.stop(turn or None)
        return {"ok": True, "stopped": stopped}

    @app.post("/desktop/acting/shown")
    async def desktop_acting_shown(body: ShownBody) -> dict[str, Any]:
        from ...desktop import acting  # noqa: PLC0415

        # On the loop, no I/O: wakes the action waiting for its Stop control.
        return {"ok": acting.stop_shown(str(body.id or "").strip()[:64])}

    @app.get("/desktop/acting/tasks")
    async def desktop_acting_tasks() -> dict[str, Any]:
        from ...desktop import acting, replay  # noqa: PLC0415

        # On the loop, no I/O: the steps of saved tasks' runs under way.
        turns = replay.task_turns()
        return {"steps": acting.task_steps(turns), "tasks": len(turns)}

    @app.get("/desktop/replays/{schedule}")
    async def desktop_replay_state(schedule: str) -> dict[str, Any]:
        from ...desktop.replay import ReplayRefused, consent_state  # noqa: PLC0415

        try:
            return await asyncio.to_thread(consent_state, d.platform, schedule)
        except ReplayRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/desktop/replays/{schedule}/allow")
    async def desktop_replay_allow(schedule: str, body: AllowBody) -> dict[str, Any]:
        from ...desktop.replay import ReplayRefused, allow_schedule  # noqa: PLC0415

        try:
            return await asyncio.to_thread(allow_schedule, d.platform, schedule, body.programs, body.steps_hash)
        except ReplayRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError:
            # The standing OK could not be made (nothing was written).
            raise HTTPException(status_code=409, detail=ALLOW_FAILED) from None

    @app.post("/desktop/precheck")
    async def desktop_precheck(body: PrecheckBody) -> dict[str, Any]:
        from ...desktop.replay import precheck  # noqa: PLC0415

        return await precheck(d.platform, body.task)

    @app.post("/desktop/never")
    async def desktop_never_add(body: NeverBody) -> dict[str, Any]:
        store = _store(d)
        if store is None:
            raise HTTPException(status_code=404, detail=NO_STORE)
        try:
            name, added = await asyncio.to_thread(store.never_add, body.name)
        except NeverRefused as exc:
            # Our own class: its text is a sentence written for the user.
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"name": name, "added": added, **(await asyncio.to_thread(state, store))}


__all__ = ["register", "state"]
