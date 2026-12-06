"""The answers to what Iron Jarvis learned from replies (intent-first release
6, ``capability_search/learned``).

* ``POST /capability/went-wrong/{id}/note`` — Keep as a note: the group is
  kept on this PC as a note. Nothing is sent anywhere.
* ``POST /capability/went-wrong/{id}/decline`` — Not needed: the group is not
  listed again; a later miss of the same kind joins it quietly.
* ``POST /capability/examples/{id}/forget`` — Forget ONE way the user asked
  for something: its words are deleted and the understanding step is never
  shown it again. No Undo (the note says so).
* ``POST /capability/examples/forget-all`` — Forget every one kept.

Each answers ``{..., note}`` (the sentence the page and chat say after the
press); 404 for a group or example that does not exist, 409 for a group
already answered. They save the answer and nothing else. The Improvements
items name these routes (``inbox/collect``), the page presses them
(``lib/improvements.DECISION_PATHS``) and chat's ``suggestion_answer``
presses the same ones. SQLite: plain ``def`` handlers (run off the loop).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

NOTED_NOTE = "Kept on this PC as a note for the next version of Iron Jarvis. Nothing was sent anywhere."
DECLINED_NOTE = "Iron Jarvis won't list this again."
FORGOT_NOTE = "Forgotten. Iron Jarvis won't use this way of asking again. This can't be undone."
FORGOT_ALL_NOTE = "Forgotten: {n}. Iron Jarvis keeps new ones as replies do the job. This can't be undone."


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    def _answer(group_id: str, status: str, note: str) -> dict[str, Any]:
        from ...capability_search import learned as L

        try:
            got = L.answer(d.platform.engine, group_id, status)
        except L.NotFound:
            raise HTTPException(404, "That request is not on the list any more.") from None
        except L.AlreadyAnswered:
            raise HTTPException(409, "That request was already answered.") from None
        return {**got, "note": note}

    @app.post("/capability/went-wrong/{group_id}/note")
    def went_wrong_note(group_id: str) -> dict[str, Any]:
        from ...capability_search.learned_models import NOTED

        return _answer(group_id, NOTED, NOTED_NOTE)

    @app.post("/capability/went-wrong/{group_id}/decline")
    def went_wrong_decline(group_id: str) -> dict[str, Any]:
        from ...capability_search.learned_models import DECLINED

        return _answer(group_id, DECLINED, DECLINED_NOTE)

    @app.post("/capability/examples/forget-all")
    def asked_examples_forget_all() -> dict[str, Any]:
        from ...capability_search import learned as L

        n = L.forget_all(d.platform.engine)
        return {"forgotten": n, "note": FORGOT_ALL_NOTE.format(n=n)}

    @app.post("/capability/examples/{example_id}/forget")
    def asked_example_forget(example_id: str) -> dict[str, Any]:
        from ...capability_search import learned as L

        try:
            n = L.forget(d.platform.engine, example_id)
        except L.NotFound:
            raise HTTPException(404, "That way of asking is not kept any more.") from None
        return {"id": example_id, "forgotten": n, "note": FORGOT_NOTE}
