"""A SESSION'S "SEALED ROOM" SWITCH (next leaps 29-b, master plan R4.33).

* ``POST /build/sessions/{id}/sealed {on, confirm?}`` — the session's own
  switch (``harness/sealed_session``). ON answers at once with the session's
  ``sealed`` view (state ``getting_ready`` while the folder's setup step runs
  in the background; the page reads the view again until it is ``ready`` or
  ``not_ready``). OFF needs ``confirm: true`` (the page's ask) and is refused
  for a held session. A refusal is ``{detail, code, card?}``: ``confirm``,
  ``held``, ``room_setup`` (with the folder's card: the image, where it comes
  from, the install step — answered with ``POST /build/night/room``),
  ``not_available``, ``needs_copy``.

The Session tab's ``GET /build/sessions/{id}/programs`` carries ``room``
(``sealed_session.room_view``); a session's view carries ``sealed``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

#: The setup steps running now (kept so a task is not collected mid-way).
_TASKS: set[asyncio.Task] = set()


class SealedSwitch(BaseModel):
    on: bool
    confirm: bool = False


def refusal(exc: Any) -> JSONResponse:
    """A :class:`sealed_session.SealRefused` as the page reads it."""
    content: dict[str, Any] = {"detail": str(exc), "code": getattr(exc, "code", "")}
    card = getattr(exc, "card", None)
    if card:
        content["card"] = card
    return JSONResponse(status_code=int(getattr(exc, "status", 409) or 409), content=content)


def start_setup(d: Any, thread_id: str, plan: "dict[str, Any] | None") -> None:
    """Start a session's setup step in the background (nothing to wait on)."""
    from ...harness import sealed_session as SS

    if not plan:
        return
    task = asyncio.ensure_future(SS.run_setup(d.platform, thread_id, plan))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def register(app: FastAPI, d: Any) -> None:
    @app.post("/build/sessions/{thread_id}/sealed")
    async def build_session_sealed(thread_id: str, body: SealedSwitch) -> Any:
        from ...harness import sealed_session as SS
        from ...harness import sessions as S

        try:
            if body.on:
                plan = await asyncio.to_thread(SS.turn_on, d.platform, thread_id)
                start_setup(d, thread_id, plan)
            else:
                await asyncio.to_thread(SS.turn_off, d.platform, thread_id, confirm=body.confirm)
        except SS.SealRefused as exc:
            return refusal(exc)
        row = await asyncio.to_thread(S.get_row, d.platform.engine, thread_id)
        return {"sealed": SS.view(thread_id, S._setup(row)) if row is not None else None}


__all__ = ["SealedSwitch", "refusal", "register", "start_setup"]
