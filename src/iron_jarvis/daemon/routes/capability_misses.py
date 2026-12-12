"""The answers to a thing you asked for that Iron Jarvis can't do yet (next
leaps 20-a, ``capability_search/misses``).

* ``POST /capability/misses/{id}/note`` — "Keep as a note for the next
  version": the group is kept on this PC as a note (20-c lists the notes and
  copies one for the makers). Nothing is sent anywhere (D-20.2).
* ``POST /capability/misses/{id}/decline`` — "Not needed": the group is not
  listed again, and a later ask for the same thing joins it quietly.

Both answer ``{id, status, note}`` (``note`` is the sentence the page and
chat say after the press), 404 for a group that does not exist, 409 for one
already answered. They save the answer and nothing else.

20-c, on a KEPT note ("Asked for, not in Iron Jarvis yet"):

* ``GET /capability/misses/{id}/note-text`` — "Copy for the makers":
  ``{id, text, chars}``, ``misses.note_text`` (the request, its count and the
  lookup's own words only). A read; the owner sends it themselves. 404 for
  no such group, 409 for one that is not a kept note or has nothing left to
  copy, 503 when the client list or the mask could not run (nothing is
  given unchecked).
* ``POST /capability/misses/{id}/build`` — "Build it tonight": with a source
  folder named, ONE fix to Iron Jarvis itself queued with ONE night task
  through 21-b's checks (``self_fix.build_from_note``: the same gate, the
  night list's own folder and model checks); refused (409) in one sentence
  otherwise. Answers ``{id, fix_id, status, task_id, note}`` and wakes the
  night loop. The Improvements
item names these routes (``inbox/collect.missing_item``), the page presses
them (``lib/improvements.DECISION_PATHS``), and chat's ``suggestion_answer``
presses the same ones through the app's router. SQLite: plain ``def``
handlers (FastAPI runs them off the loop).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from fastapi import FastAPI, HTTPException

log = logging.getLogger("ironjarvis.routes.capability_misses")

NOTED_NOTE = (
    "Kept on this PC as a note for the next version of Iron Jarvis. Nothing was sent anywhere. It is now under "
    "\"Asked for, not in Iron Jarvis yet\" at the foot of Improvements."
)
DECLINED_NOTE = "Iron Jarvis won't list this again."
NOT_A_NOTE = "That request is not a note for the next version."


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    def _answer(group_id: str, status: str, note: str) -> dict[str, Any]:
        from ...capability_search import misses as M

        try:
            got = M.answer(d.platform.engine, group_id, status)
        except M.NotFound:
            raise HTTPException(404, "That request is not on the list any more.") from None
        except M.AlreadyAnswered:
            raise HTTPException(409, "That request was already answered.") from None
        return {**got, "note": note}

    @app.post("/capability/misses/{group_id}/note")
    def capability_miss_note(group_id: str) -> dict[str, Any]:
        from ...capability_search.miss_models import NOTED

        return _answer(group_id, NOTED, NOTED_NOTE)

    @app.get("/capability/misses/{group_id}/note-text")
    def capability_miss_note_text(group_id: str) -> dict[str, Any]:
        from ...capability_search import misses as M

        try:
            text = M.note_text(d.platform.engine, group_id)
        except M.NotFound:
            raise HTTPException(404, "That request is not on the list any more.") from None
        except M.NotNoted:
            raise HTTPException(409, NOT_A_NOTE) from None
        except M.NothingToCopy:
            raise HTTPException(409, M.NOTHING_TO_COPY) from None
        except Exception:  # noqa: BLE001 — never a note given unchecked
            log.warning("a note for the makers could not be checked", exc_info=True)
            raise HTTPException(503, M.NOTE_NOT_CHECKED) from None
        return {"id": group_id, "text": text, "chars": len(text)}

    @app.post("/capability/misses/{group_id}/build")
    async def capability_miss_build(group_id: str) -> dict[str, Any]:
        from ...capability_search import misses as M
        from ...harness import night as N
        from ...improve import self_fix as SF
        from . import night as night_routes
        from .self_fix import _folder_model

        engine, config = d.platform.engine, d.platform.config
        try:
            g = await asyncio.to_thread(SF.build_gate, config, engine)
            folder = str((g.folder or {}).get("path") or "") if g.code == SF.OPEN else ""
            provider = model = ""
            if folder:
                # The night list's own checks, as Fix it tonight's.
                folder = await night_routes._check_folder(folder)
                provider, model = await asyncio.to_thread(_folder_model, engine, folder)
                if provider:
                    await night_routes._check_models(d, provider, model, False, [])
            out = await asyncio.to_thread(functools.partial(
                SF.build_from_note, engine, config, group_id, folder=folder, provider=provider, model=model))
        except SF.NotFound:
            raise HTTPException(409, NOT_A_NOTE) from None
        except SF.Answered as no:
            raise HTTPException(409, str(no) or SF.BUILD_ON_ITS_WAY) from None
        except SF.Refused as no:
            raise HTTPException(409, str(no)) from None
        except N.NightRefused as no:
            raise HTTPException(no.status, str(no)) from None
        except (M.NotNoted, M.NothingToCopy):
            raise HTTPException(409, SF.BUILD_NOTHING) from None
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 — never queued unchecked
            log.warning("Build it tonight could not check its note", exc_info=True)
            raise HTTPException(503, SF.BUILD_NOT_CHECKED) from None
        night_routes.wake_night_loop()
        return out

    @app.post("/capability/misses/{group_id}/decline")
    def capability_miss_decline(group_id: str) -> dict[str, Any]:
        from ...capability_search.miss_models import DECLINED

        return _answer(group_id, DECLINED, DECLINED_NOTE)
