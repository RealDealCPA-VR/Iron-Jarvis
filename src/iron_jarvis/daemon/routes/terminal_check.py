"""22-d (R5.13): "Check this folder" on a Build terminal's header
(``terminals/folder_check``).

* ``POST /terminals/{id}/check`` ``{command?}``: the header's press (no
  ``command``) runs the folder's kept test command, or shows the command it
  would run on the terminal's side line; the side line's Run sends back
  EXACTLY the command it showed (409 in words when the folder now proposes
  another). Never more than one check per terminal at a time.
* ``POST /terminals/{id}/check/stop``: the side line's Stop.
* ``POST /terminals/{id}/check/dismiss``: Not now / ×.

Each answers ``{"check": <side line> | null}``; the offer and the result ride
on ``GET /terminals/activity`` (the terminal's row's ``check``). Nothing
blocking runs on the loop: the decision and the run go through
``asyncio.to_thread``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...terminals import folder_check as FC

NO_TERMINAL = "That terminal is not open."


class CheckPress(BaseModel):
    """The command the side line showed, sent by its Run (absent for the
    header's press)."""

    command: "str | None" = Field(default=None, max_length=600)


def register(app: FastAPI, d: Any) -> None:
    def _session(term_id: str) -> Any:
        session = d.platform.terminals.get(term_id)
        if session is None:
            raise HTTPException(status_code=404, detail=NO_TERMINAL)
        return session

    @app.post("/terminals/{term_id}/check")
    async def terminal_check(term_id: str, body: "CheckPress | None" = None) -> dict[str, Any]:
        session = _session(term_id)
        try:
            view = await FC.press(d.platform, session, body.command if body is not None else None)
        except FC.Refused as refused:
            raise HTTPException(status_code=409, detail=refused.sentence) from None
        return {"check": view}

    @app.post("/terminals/{term_id}/check/stop")
    async def terminal_check_stop(term_id: str) -> dict[str, Any]:
        _session(term_id)
        return {"stopped": FC.stop(term_id), "check": FC.state_of(term_id)}

    @app.post("/terminals/{term_id}/check/dismiss")
    async def terminal_check_dismiss(term_id: str) -> dict[str, Any]:
        _session(term_id)
        return {"check": FC.dismiss(term_id)}


__all__ = ["CheckPress", "register"]
