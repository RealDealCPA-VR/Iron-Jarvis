"""The answers to a problem Iron Jarvis could send to its team (problem
reports, Phase 2c, ``improve/problem_cards``).

* ``POST /problem-reports/{id}/send`` — "Send to the Iron Jarvis team": looks
  for an open issue about the same problem (GitHub's public search: the
  feature's only network call, made only on this press) and answers the page
  to open: that issue, or the repository's new-issue page filled from the
  report. The user reads it and presses Submit there with their own account;
  Iron Jarvis posts nothing and holds no token.
* ``POST /problem-reports/{id}/dismiss`` — "Not now": the card is not shown
  again unless the problem keeps happening (its count doubles, or a newer
  version still has it).
* ``POST /problem-reports/fixed/seen`` ``{fingerprints}`` — Phase 3: the page
  showed "The problem you sent … is fixed in vX"; those lines are never shown
  again. Answers ``{told}``.

Both answer ``{id, status, note}`` (Send adds ``open_url`` and ``existing``),
404 for a card that does not exist, 409 for one already answered. The
Improvements item names these routes (``inbox/collect.report_item``) and the
page presses them (``lib/improvements.DECISION_PATHS``). SQLite and the
search: plain ``def`` handlers (FastAPI runs them off the loop).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

SENT_NOTE = (
    "A ready-made report opened in your browser. Read it and press Submit there; nothing is sent "
    "until you do."
)
EXISTING_NOTE = (
    "Someone already sent this one. Its page opened in your browser; a thumbs-up there helps it get "
    "fixed sooner."
)
DISMISSED_NOTE = "Iron Jarvis won't show this again unless it keeps happening."
GONE = "That problem is not on the list any more."
ANSWERED = "That problem was already answered."


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    def _card(fp: str):
        from ...improve import problem_cards as C

        try:
            row = C.get(d.platform.engine, fp)
        except C.NotFound:
            raise HTTPException(404, GONE) from None
        if row.status != C.WAITING:
            raise HTTPException(409, ANSWERED)
        return row

    def _save(fp: str, status: str, issue_url: str = "") -> dict[str, Any]:
        from ...improve import problem_cards as C

        try:
            return C.answer(d.platform.engine, fp, status, issue_url=issue_url)
        except C.NotFound:
            raise HTTPException(404, GONE) from None
        except C.AlreadyAnswered:
            raise HTTPException(409, ANSWERED) from None

    @app.post("/problem-reports/fixed/seen")
    def problem_reports_fixed_seen(body: dict[str, Any] | None = None) -> dict[str, Any]:
        from ...improve import problem_cards as C

        fps = (body or {}).get("fingerprints") if isinstance(body, dict) else None
        if not isinstance(fps, list) or len(fps) > 200:
            raise HTTPException(422, "Say which lines were shown: a list of fingerprints.")
        return {"told": C.mark_told(d.platform.engine, [f for f in fps if isinstance(f, str)])}

    @app.post("/problem-reports/{fp}/send")
    def problem_report_send(fp: str) -> dict[str, Any]:
        from ...improve import problem_cards as C
        from ...improve import problem_report as PR

        row = _card(fp)
        try:
            report = C.report_of(row)
        except ValueError:
            raise HTTPException(409, "This report could not be made from what was recorded.") from None
        existing = C.search_existing(report)
        url = existing or PR.github_new_issue_url(report)
        got = _save(fp, C.OPENED, url)
        return {**got, "open_url": url, "existing": bool(existing),
                "note": EXISTING_NOTE if existing else SENT_NOTE}

    @app.post("/problem-reports/{fp}/dismiss")
    def problem_report_dismiss(fp: str) -> dict[str, Any]:
        from ...improve import problem_cards as C

        _card(fp)
        return {**_save(fp, C.DISMISSED), "note": DISMISSED_NOTE}
