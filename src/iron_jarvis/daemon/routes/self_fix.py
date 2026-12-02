"""The answers to a fix to Iron Jarvis itself (next leaps 21-a,
``improve/self_fix``).

* ``POST /self-fixes/{id}/queue`` — "Fix it tonight". In this version it is
  ALWAYS refused (409) with ONE sentence: the first gate of D-21.1 that holds
  (Self-development off; no source folder named; a folder that is not Iron
  Jarvis's source or cannot take a branch; the night review and its results
  have not run on this PC for two weeks), or, with every gate met, that this
  version cannot fix itself at night (copy the report). Nothing is queued,
  written or started: the night task is 21-b, not built. The Improvements
  item shows the same sentence before the press (its ``blocked``), so the
  page never presses it and chat says it instead.
* ``POST /self-fixes/{id}/decline`` — "Not now": ``{id, status, note}``; the
  same failures are not asked about again this week.
* ``GET /self-fixes/{id}/report`` — "Copy the report": ``{id, text, chars}``,
  the masked report (fenced as data, at most 16,000 characters). A read.

404 for an id that does not exist, 409 for one already answered. SQLite (and
for the queue a named folder's git check): plain ``def`` handlers, which
FastAPI runs off the event loop.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

GONE = "That fix is not on the list any more."
ANSWERED = "That fix was already answered."


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    @app.post("/self-fixes/{fix_id}/queue")
    def self_fix_queue(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            SF.queue(d.platform.engine, d.platform.config, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None
        except SF.Refused as no:
            raise HTTPException(409, str(no)) from None
        # ``queue`` never returns in 21-a; a later version that queues says so.
        raise HTTPException(409, SF.NOT_YET)

    @app.post("/self-fixes/{fix_id}/decline")
    def self_fix_decline(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            return SF.decline(d.platform.engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        except SF.Answered:
            raise HTTPException(409, ANSWERED) from None

    @app.get("/self-fixes/{fix_id}/report")
    def self_fix_report(fix_id: str) -> dict[str, Any]:
        from ...improve import self_fix as SF

        try:
            text = SF.report(d.platform.engine, fix_id)
        except SF.NotFound:
            raise HTTPException(404, GONE) from None
        return {"id": fix_id, "text": text, "chars": len(text)}
