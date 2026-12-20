"""The Plug-ins page's route (plug-in plan P1a, ``docs/PACKS-PLAN-2026-12-19.md``).

* ``GET /plugins`` → ``{plugins, kinds, skills_elsewhere, skills_place,
  unreadable}``: what the user added to Iron Jarvis from outside, from the
  ONE read (``kits/plugged.plugged_in`` over ``kits/inventory.collect``).

  - ``plugins``: ``[{kind, id, name, origin, on, switch, place}]``, kinds
    ``extension``, ``web_service``, ``memory_base``, ``program`` in that
    order. ``switch`` is true only where the kind already has an on/off door
    (an extension: ``PATCH /mcp/servers/{name}``; a web service: ``POST
    /integrations/{id}/enable``); the page presses that door and nothing
    else. ``place`` is the page where the thing is managed.
  - ``kinds``: ``[{kind, more}]`` for each store that WAS read; ``more`` when
    the read was cut.
  - ``skills_elsewhere``: how many skills came from another tool's folder
    (one line on the page, never a row each); ``skills_place`` is the Skills
    page.
  - ``unreadable``: ``[{kind, reason}]`` for a store that could not be read
    (``reason`` is the error's type). Never answered as "nothing added".

A read only: nothing is decided or written here. The inventory is BLOCKING
(SQLite), so it runs in a worker thread.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI


def register(app: FastAPI, d) -> None:
    """Attach the route to *app*; ``d`` is the create_app deps object."""

    @app.get("/plugins")
    async def plugins_list() -> dict[str, Any]:
        from ...kits.plugged import plugged_in

        return await asyncio.to_thread(plugged_in, d.platform)
