"""The board's Coding view (24-a, R3.6): ``GET /board/coding``.

One read of every piece of coding work as a card in its lane
(``harness/board``): Chat › Code and Build › Code sessions, Tonight's list,
their pull requests and attempts, and (24-c) the coding tools in Build
terminals. This read only reads; acting from the
board (24-b: a drop on Queued or on Merged) is ``routes/board_act``, and
Stop calls the routes each session already has.

The handler is a plain ``def``, so FastAPI runs it in the thread pool (the
read is BLOCKING: SQLite, a transcript read once per change). Answered with
the ``/sessions`` weak ETag: the page reads it only while the Coding view is
on screen, and an unchanged board is a bodiless 304.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response

from ...core.turns import TURNS
from ...harness import board as BD
from .sessions import _etagged_json


def coding_view(d: Any, *, folder: str = "", project_id: str = "", scope: Any = None) -> dict[str, Any]:
    """BLOCKING: the Coding view for the running app. Build › Code's live
    state is read only when its service exists (it is never started for
    this). 24-c: the Build terminals' coding tools come through
    ``board.terminal_source`` (``scope``: the request, so a paired phone's
    read lists none and says ``terminals_hidden``)."""
    platform = d.platform
    svc = getattr(platform, "hosted", None)
    terminals, hidden = BD.terminal_source(platform, scope)
    view = BD.cards(platform.engine, svc, folder=str(folder or "").strip()[:4096],
                    project_id=str(project_id or "").strip()[:200], states=TURNS.thread_states(),
                    turns=running_turns(d), terminals=terminals)
    if hidden:
        view["terminals_hidden"] = True
    return view


def running_turns(d: Any) -> dict[str, str]:
    """24-b: ``{thread id: running turn id}`` of every Chat › Code reply this
    Iron Jarvis runs (a card's Stop names its turn). Never raises."""
    try:
        from .chat import _turn_logs

        return {str(lg.thread_id): str(lg.turn_id) for lg in _turn_logs(d).running() if lg.thread_id}
    except Exception:  # noqa: BLE001 — no Stop on the card is the honest fallback
        return {}


def register(app: FastAPI, d: Any) -> None:
    BD.install()
    # 24-b (R4.12): acting from the board (its merge card, what a drop on
    # Queued would do).
    from . import board_act

    board_act.register(app, d)

    @app.get("/board/coding")
    def board_coding(request: Request, folder: str = "", project_id: str = "") -> Response:
        """``{cards, parents, counts, truncated}``: each card's lane is
        Queued, Working, Needs you, Ready to review or Merged (``lane``), with
        why in words (``why``). ``folder`` / ``project_id`` keep only that
        folder's or project's cards. Each kind of record is read at most
        ``harness/board.MAX_PER_KIND`` rows (``truncated`` says when more
        exist). 24-c: a coding tool in a Build terminal is a card too
        (``kind`` "terminal"), never for a paired phone."""
        return _etagged_json(coding_view(d, folder=folder, project_id=project_id, scope=request), request)
