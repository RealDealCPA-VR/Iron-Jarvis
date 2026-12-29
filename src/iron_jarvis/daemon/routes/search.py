"""History-search routes (v1.142.0): ``GET /search/history``.

One read-only endpoint over :class:`~iron_jarvis.search.index.SearchIndex`, so
the dashboard's command palette (and any other surface) can find a past
conversation by what was SAID in it rather than by thread title.

REGISTRATION ORDER: this module registers FIRST in ``create_app`` (before every
other domain module). Nothing else in ``routes/`` claims a ``/search`` prefix
today — the only path-converter catch-alls in the tree are
``/creative/items/{name:path}`` and ``/creative/file/{name:path}``, both under
their own prefix — but registering first makes shadowing structurally
impossible rather than merely currently-true (the ``/skills/learning`` lesson:
a later-added ``GET /search/{something}`` would silently swallow this path).

DEGRADATION CONTRACT (Pair S4 depends on this): on an OLDER daemon this route
does not exist, so FastAPI's default 404 handler answers
``404 {"detail": "Not Found"}``. There is no SPA/catch-all mount and no
route-level exception handler that could turn that into a 200, so the palette's
"404 → switch the lane off" detection is sound. On THIS daemon the route
answers 200 for every value of ``q`` / ``kind`` / ``project_id`` / ``after`` /
``before`` — 6000-char pastes, NUL bytes, FTS5 syntax errors, unparseable
dates, unknown kinds and SQL-injection attempts all come back
``{"hits": [], ...}`` rather than an error, and an unavailable index degrades to
``{"hits": [], "mode": "basic", "count": 0}``. Never a 404, never a 500
(``SearchIndex.search`` never raises).

The ONE non-200: ``limit`` is a typed ``int``, so a non-numeric ``limit`` is
rejected by FastAPI's own query validation with the app-wide 422 — deliberately
NOT coerced. A caller sending ``limit=abc`` has a bug, and every other route in
this daemon says so the same way; a 422 also cannot be mistaken for the 404 the
palette keys on. Out-of-range integers ARE accepted and clamped by the index
(``-1``/``0`` → 1, ``999999`` → 200), because those are a UI slider's problem,
not a type error. Pinned by ``test_route_limit_is_typed_but_out_of_range_is_clamped``.

Closure-local state is reached through ``d`` (the create_app deps object).

THE OWNER'S OWN SCREEN (v1.499.0): both routes run inside
``workmap.clients.wall.owner_screen()``. The client wall decides what a chat
TURN is told; the palette is the owner looking at their own history, so
nothing here is walled.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from ...workmap.clients import wall


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""

    @app.get("/search/history")
    def search_history(
        q: str = "",
        kind: str = "",
        project_id: str = "",
        after: str = "",
        before: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """Ranked hits from conversation history.

        ``q`` is required in spirit but not in status: an empty/whitespace query
        returns an empty result set rather than a 422, because the palette types
        into this endpoint character by character and a transient empty box must
        not paint an error. ``kind`` accepts one kind or a comma-separated list
        (``chat,comm``). ``after``/``before`` are inclusive ISO bounds. ``limit``
        is clamped by the index (max 200).
        """
        index = getattr(d, "search_index", None)
        if index is None:  # pragma: no cover — always built by build_platform
            return {"hits": [], "mode": "basic", "count": 0}
        kinds = [k.strip() for k in (kind or "").split(",") if k.strip()] or None
        # 16-c: a conversation is also found by what it was about, while
        # search by meaning is on (``memory/meaning_history.history_hits``:
        # the index's own hits, unchanged when meaning finds nothing).
        from ...memory.meaning_history import down_words, history_hits

        # H-21: the search model that did not answer is named, and the
        # answer said to be by words (``meaning_down``; "" when it answered,
        # or search by meaning is off).
        down: list[str] = []
        with wall.owner_screen():
            hits = history_hits(
                d.platform,
                index,
                q or "",
                kinds=kinds,
                project_id=(project_id or "").strip() or None,
                after=(after or "").strip() or None,
                before=(before or "").strip() or None,
                limit=limit,
                notes=down,
            )
        # 48-c: each conversation hit says where its message sits in its
        # chat (``position``; 0 = the first message), so the result opens
        # the chat AT it. One grouped count for the page; a sync route, so
        # the read is in the thread pool, off the loop.
        from ...context.older_messages import with_positions

        rows = with_positions(d.platform.engine, [h.as_dict() for h in hits]) if hits else []
        out: dict[str, Any] = {
            "hits": rows,
            "mode": index.mode,
            "count": len(hits),
        }
        if down:
            out["meaning_down"] = down_words(down)
        return out

    @app.get("/search/all")
    async def search_all(q: str = "", project_id: str = "") -> dict[str, Any]:
        """Files, memory and conversations in one answer (C-08).

        Three lanes run side by side off the event loop, each with its own
        deadline; a lane cut short is named in ``partial``. Same contract as
        ``/search/history``: every ``q`` answers 200, a too-short query answers
        empty lanes, and nothing here raises. See ``search/unified.py``.
        """
        from ...phone.context import from_phone
        from ...search.unified import search_all as _search_all

        # The palette is the owner's own screen: its lanes run in threads
        # that copy this context, so memory recall inside is not walled.
        # C16-C6: host file search stays disabled on a paired phone door.
        with wall.owner_screen():
            return await _search_all(
                d.platform,
                getattr(d, "search_index", None),
                q,
                project_id,
                include_files=not from_phone(),
            )
