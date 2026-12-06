"""The answers to what Iron Jarvis learned from replies (intent-first release
6, ``capability_search/learned``).

* ``POST /capability/went-wrong/{id}/note`` — Keep as a note: the group is
  kept on this PC as a note. Nothing is sent anywhere.
* ``POST /capability/went-wrong/{id}/decline`` — Not needed: the group is not
  listed again; a later miss of the same kind joins it quietly.
* ``POST /capability/examples/{id}/forget`` — Forget ONE way the user asked
  for something: the understanding step is never shown it again. Recorded
  with a copy of it (``settings/page_records.journal_removal``, record
  ``asked_example``), so Activity › Your day's Undo puts it back.
* ``POST /capability/examples/forget-all`` — Forget every one kept: ONE
  recorded change, so one Undo puts them all back.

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
FORGOT_NOTE = "Forgotten. Iron Jarvis won't use this way of asking again. Undo is in Activity › Your day."
FORGOT_ALL_NOTE = "Forgotten: {n}. Iron Jarvis keeps new ones as replies do what you asked. Undo is in Activity › Your day."
#: Review 2: when the forget could not be recorded there is no Undo to offer.
FORGOT_NOTE_UNRECORDED = "Forgotten. Iron Jarvis won't use this way of asking again. This one can't be undone here."
FORGOT_ALL_NOTE_UNRECORDED = ("Forgotten: {n}. Iron Jarvis keeps new ones as replies do what you asked. "
                              "This can't be undone here.")
#: The line Activity › Your day shows for the recorded change.
FORGOT_SUMMARY = "Forgot a way you asked for something."
FORGOT_ALL_SUMMARY = "Forgot every way you asked for things ({n})."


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

    def _journal(gone: list[dict[str, Any]], name: str, summary: str) -> str:
        """Record the forget with a copy of what went, so Activity's Undo puts
        it back (``learned.restore``). "" when it could not be recorded."""
        from ...capability_search import learned as L
        from ...settings import page_records as _pr

        if not gone:
            return ""
        return _pr.journal_removal(d.platform, tool="suggestion_answer", record=L.RECORD, name=name,
                                   prior=gone, summary=summary)

    @app.post("/capability/examples/forget-all")
    def asked_examples_forget_all() -> dict[str, Any]:
        from ...capability_search import learned as L

        gone = L.forget_all(d.platform.engine)
        n = len(gone)
        action_id = _journal(gone, "all", FORGOT_ALL_SUMMARY.format(n=n))
        note = FORGOT_ALL_NOTE if action_id or not n else FORGOT_ALL_NOTE_UNRECORDED
        return {"forgotten": n, "action_id": action_id, "note": note.format(n=n)}

    @app.post("/capability/examples/{example_id}/forget")
    def asked_example_forget(example_id: str) -> dict[str, Any]:
        from ...capability_search import learned as L

        try:
            gone = L.forget(d.platform.engine, example_id)
        except L.NotFound:
            raise HTTPException(404, "That way of asking is not kept any more.") from None
        action_id = _journal(gone, example_id, FORGOT_SUMMARY)
        return {"id": example_id, "forgotten": len(gone), "action_id": action_id,
                "note": FORGOT_NOTE if action_id else FORGOT_NOTE_UNRECORDED}
