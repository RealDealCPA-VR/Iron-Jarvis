"""The Programs section's routes (next leaps 35-a), under Settings ›
Permissions & ledger › Programs.

* ``GET   /desktop/programs``  the programs Jarvis asked about, with what it
  may do in each, and the never list: the fixed classes (words only) and the
  programs the user added. Starts no child, reads no window.
* ``PATCH /desktop/programs``  ``{path, access}``: a program's switch (``off``
  or ``read``; acting is a later release's own answer). Only a program that
  has a row (it was asked about); a program on the never list cannot be
  switched on. One transaction (``DesktopPrograms.set_access``).
* ``POST  /desktop/never``     ``{name}``: add a program to the list Jarvis
  never touches (its name or its program file). There is no route that takes
  one off (D-35.1): the press says so before it is made.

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
NOT_YET = "Jarvis may read a program, or not. Acting in a program's window is its own answer, in a later version."


class ProgramBody(BaseModel):
    """``PATCH /desktop/programs``."""

    path: str
    access: str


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
        access = str(body.access or "").strip().lower()
        if access not in SETTABLE:
            raise HTTPException(status_code=400, detail=NOT_YET)

        def write() -> dict[str, Any]:
            # Checked and written in ONE transaction (DesktopPrograms.switch).
            try:
                return store.switch(body.path, access)
            except KeyError:
                raise HTTPException(status_code=404, detail=NO_ROW) from None
            except PermissionError:
                raise HTTPException(status_code=409, detail=NEVER_ON) from None

        after = await asyncio.to_thread(write)
        return {"program": after}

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
