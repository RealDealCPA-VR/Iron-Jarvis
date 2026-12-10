"""The answers to a fix to Iron Jarvis itself (next leaps 21-a and 21-b,
``improve/self_fix``).

* ``POST /self-fixes/{id}/queue`` — "Fix it tonight". Refused (409) with ONE
  sentence while a gate of D-21.1 holds (Self-development off; no source
  folder named; a folder that is not Iron Jarvis's source or cannot take a
  branch; the night review and its results have not run on this PC for two
  weeks). 21-b: with every gate met it queues ONE night task in the checked
  source folder (``self_fix.queue``), through the night list's own checks
  (``routes/night._check_folder``; the folder's default model, else the
  app's, checked against the model menu like any task's); ``pay_problem``
  applies when it starts. Answers ``{id, status, task_id, note}`` and wakes
  the night loop. The item shows the gate's sentence before the press (its
  ``blocked``), so the page never presses a refused one.
* ``POST /self-fixes/{id}/decline`` — "Not now": ``{id, status, note}``; the
  same failures are not asked about again this week.
* ``POST /self-fixes/{id}/keep`` — 21-b "Keep the branch": a fix whose night
  task ended with a commit is ``kept``; its branch stays. Never a merge.
* ``POST /self-fixes/{id}/throw-away`` — 21-b "Throw it away" (two presses on
  the page): the fix's coding session's OWN throw-away (``POST /build/
  sessions/{thread}/git/discard``, pressed through the app's router: its copy
  of the folder goes to the trash, its branch is kept, the session is
  archived), then the fix is ``thrown_away``. A copy already thrown away
  (from Last night) is not thrown again.
* ``GET /self-fixes/{id}/report`` — "Copy the report": ``{id, text, chars}``,
  the masked report (fenced as data, at most 16,000 characters). A read.

404 for an id that does not exist, 409 for one already answered. SQLite and
git run off the event loop (plain ``def`` handlers, or ``asyncio.to_thread``).
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException

GONE = "That fix is not on the list any more."
ANSWERED = "That fix was already answered."


def _folder_model(engine: Any, folder: str) -> tuple[str, str]:
    """The model the night shift would use in ``folder``: the folder's own
    default for new coding sessions (``harness/folder_defaults``), else ""
    (the app's, read when the task starts). BLOCKING; never raises."""
    from ...harness import folder_defaults as FD

    code = FD.read(engine, folder).get(FD.VIEW_CODE) or {}
    return str(code.get("provider") or ""), str(code.get("model") or "")


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    @app.post("/self-fixes/{fix_id}/queue")
    async def self_fix_queue(fix_id: str) -> dict[str, Any]:
        from ...harness import night as N
        from ...improve import self_fix as SF
        from . import night as night_routes

        engine, config = d.platform.engine, d.platform.config
        try:
            g = await asyncio.to_thread(SF.gate, config, engine)
            folder = str((g.folder or {}).get("path") or "") if g.code == SF.OPEN else ""
            provider = model = ""
            if folder:
                # The night list's own checks: a folder it can use, with a
                # branch of its own; the model on the model menu.
                folder = await night_routes._check_folder(folder)
                provider, model = await asyncio.to_thread(_folder_model, engine, folder)
                if provider:
                    await night_routes._check_models(d, provider, model, False, [])
            out = await asyncio.to_thread(functools.partial(
                SF.queue, engine, config, fix_id, folder=folder, provider=provider, model=model))
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None
        except SF.Refused as no:
            raise HTTPException(409, str(no)) from None
        except N.NightRefused as no:
            raise HTTPException(no.status, str(no)) from None
        night_routes.wake_night_loop()
        return out

    @app.post("/self-fixes/{fix_id}/decline")
    def self_fix_decline(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            return SF.decline(d.platform.engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None

    @app.post("/self-fixes/{fix_id}/keep")
    def self_fix_keep(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            return SF.keep(d.platform.engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None
        except SF.Refused as no:
            raise HTTPException(409, str(no)) from None

    @app.post("/self-fixes/{fix_id}/throw-away")
    async def self_fix_throw_away(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF
        from .improvements import answer_through_route

        engine = d.platform.engine
        try:
            # 21-b review: CLAIMED under the fix's lock before the discard, so
            # Keep the branch pressed meanwhile is refused (never "kept" over a
            # copy of the folder that went to the trash).
            row = await asyncio.to_thread(SF.claim_throw, engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None
        try:
            thread = str(row.thread_id or "")
            if not await asyncio.to_thread(SF.folder_gone, engine, thread):
                status, detail = await answer_through_route(
                    d, "POST", f"/build/sessions/{quote(thread, safe='')}/git/discard", {"confirm": True})
                # 404: its session is gone already, so there is nothing left to
                # throw away; the fix still leaves the list.
                if not 200 <= status < 300 and status != 404:
                    raise HTTPException(status if status in (400, 409) else 409,
                                        detail or "Its copy of the folder could not be thrown away.")
            return await asyncio.to_thread(SF.mark_thrown_away, engine, fix_id, thread)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None
        finally:
            await asyncio.to_thread(SF.release_throw, fix_id)

    @app.get("/self-fixes/{fix_id}/report")
    def self_fix_report(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            text = SF.report(d.platform.engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        return {"id": fix_id, "text": text, "chars": len(text)}
