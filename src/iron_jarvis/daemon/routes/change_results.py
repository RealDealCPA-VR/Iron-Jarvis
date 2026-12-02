"""The two answers to a result that may be making things worse (18-b,
build-out plan R3.24, idea 18; ``improve/undo_change``).

* ``POST /changes/results/{id}/undo`` → ``{ok, id, words, journal}``: undo
  ONE change the owner accepted, by its result's way back (an agent's
  instructions put back through the agents registry and recorded as an
  agent change; a new skill moved into the skills' archive; an improved
  skill's version before put back through its own change record and THE one
  Undo; a working habit taken back as its own screen does). ``words`` says
  exactly what it did; ``journal`` is the change record it is in ("" when
  its kind has none: the archive is a new skill's way back, Remove a
  habit's). Refused in one plain sentence: 404 (no such result), 409 (the
  target changed since, it was already undone, it is gone), 422 (this kind
  can't be undone here: ``detail`` is that sentence, and the page links
  the thing's own page), 503 (not available right now).
* ``POST /changes/results/{id}/keep`` → ``{ok, id, words}``: hide the
  warning; the counting goes on. 409 when the result has no warning.

THIS ROUTE IS THE ONLY CALLER of ``undo_change.undo_accepted_change``: the
page presses it, and chat presses it in-process through
``routes/improvements.answer_through_route`` after the owner's card. Nothing
undoes itself (``tests/test_next_leaps_18b_undo.py`` pins it by a source
scan). The undo hops off the event loop inside ``undo_change``; Keep is a
plain ``def`` (FastAPI runs it off the loop).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    @app.post("/changes/results/{result_id}/undo")
    async def undo_change_result(result_id: str) -> dict[str, Any]:
        from ...improve import undo_change as UC

        try:
            return await UC.undo_accepted_change(d, result_id)
        except UC.Refused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.words) from None

    @app.post("/changes/results/{result_id}/keep")
    def keep_change_result(result_id: str) -> dict[str, Any]:
        from ...improve import undo_change as UC

        try:
            return UC.keep_accepted_change(d.platform.engine, result_id)
        except UC.Refused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.words) from None
