"""The two answers under the repeat line (next leaps 19-c,
``learning/repeat_line``): "This is the third time you've done this. I can
draft a skill for this in tonight's review."

* ``POST /repeats/{id}/not-for-this`` — "Not for this": final for that kind of
  task. The line's row is declined and a waiting draft request from the same
  tasks is dismissed, in one transaction; tonight's review skips that kind of
  task like a rejected draft. Answers ``{ok, note, dismissed}``; 404 for no
  such line, 409 for one already answered.
* ``POST /repeats/stop`` — "Stop noticing repeats": the setting
  ``repeat_notice`` off through the ONE settings writer (a ledger row, with
  Undo). It stops the line under replies, never the night review's drafts.
  Answers ``{ok, note, action_id}``.

Both are sync routes: the threadpool, where SQLite and the settings writer
belong. Nothing here runs on a clock.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    @app.post("/repeats/{line_id}/not-for-this")
    def repeat_not_for_this(line_id: str) -> dict[str, Any]:
        from ...learning import repeat_line as RL

        try:
            return RL.decline(d.platform.engine, line_id)
        except RL.RepeatRefused as exc:
            raise HTTPException(exc.status, exc.words) from None

    @app.post("/repeats/stop")
    def repeat_stop() -> dict[str, Any]:
        from ...learning import repeat_line as RL
        from ...settings.writer import SettingError
        from .settings import config_writer

        try:
            change = config_writer(d).apply({"repeat_notice": False}, actor="chat_page")
        except SettingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "note": RL.STOP_NOTE, "action_id": change.action_id}
