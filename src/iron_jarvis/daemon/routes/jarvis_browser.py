"""The Jarvis browser's routes (next leaps 07-a), for its card on the Browser page.

* ``GET  /browser/jarvis``               what the card shows: the access word,
  running, the sign-in window, the sites. Never starts Edge.
* ``POST /browser/jarvis/open``          the sign-in window: a normal, visible
  Edge window on the kept profile, for the USER. Nothing is done in it.
* ``POST /browser/jarvis/close``         end that window.
* ``PATCH  /browser/jarvis/sites/{host}`` a site's switch (``off`` / ``act``;
  ``read`` kept for later phases). Running with nobody there is never turned on
  in 07-a: a body asking for it is refused.
* ``DELETE /browser/jarvis/sites/{host}`` forget a site: its row, and its
  cookies and saved data in the kept profile (on the site, its sub-domains and
  its parent domains). Answers ``{host, removed, cleared}``.
* ``GET  /browser/jarvis/view``          the latest picture of the tab in front
  and its SITE only (scheme and host). The card asks for it only while it is
  on screen; it never starts Edge and never counts as use.

Registered from ``routes/browser.register`` so the app factory is unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ...browser.errors import BrowserError
from ...browser.jarvis_sites import ACCESS_ACT, SITE_ACCESS, clean_host
from ...browser.jarvis_tools import jarvis_status

logger = logging.getLogger(__name__)

NO_BROWSER = "This install has no Jarvis browser."
NEVER_UNATTENDED = (
    "Running with nobody there is not part of this version of the Jarvis browser. "
    "Nothing was changed."
)


class JarvisSiteBody(BaseModel):
    """``PATCH /browser/jarvis/sites/{host}``."""

    access: str = ACCESS_ACT
    unattended: bool | None = None


def _jarvis(d: Any) -> Any:
    return getattr(getattr(d, "platform", None), "jarvis_browser", None)


def register(app: FastAPI, d: Any) -> None:
    @app.get("/browser/jarvis")
    async def jarvis_browser_state() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            return {"available": False, "access": "off", "running": False,
                    "window_open": False, "tab_count": 0, "sites": []}
        out = await jarvis_status(runtime)
        out["available"] = True
        return out

    @app.post("/browser/jarvis/open")
    async def jarvis_browser_open() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        try:
            return dict(await runtime.backend.open_window())
        except BrowserError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc

    @app.post("/browser/jarvis/close")
    async def jarvis_browser_close() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            return {"closed": False}
        return {"closed": bool(await runtime.backend.close_window())}

    @app.patch("/browser/jarvis/sites/{host}")
    async def jarvis_browser_site(host: str, body: JarvisSiteBody) -> dict[str, Any]:
        runtime = _jarvis(d)
        sites = getattr(runtime, "sites", None)
        if sites is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        if body.unattended:
            raise HTTPException(status_code=400, detail=NEVER_UNATTENDED)
        name = clean_host(host)
        if not name:
            raise HTTPException(status_code=400, detail="A site needs a name, like example.com.")
        if body.access not in SITE_ACCESS:
            raise HTTPException(status_code=400, detail="A site is switched on or off.")
        return await asyncio.to_thread(sites.set_access, name, body.access)

    @app.delete("/browser/jarvis/sites/{host}")
    async def jarvis_browser_forget_site(host: str) -> dict[str, Any]:
        runtime = _jarvis(d)
        sites = getattr(runtime, "sites", None)
        if sites is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        name = clean_host(host)
        if not name:
            raise HTTPException(status_code=400, detail="A site needs a name, like example.com.")
        # The site's cookies and saved data first (managed_backend.clear_site:
        # the site, its sub-domains and its parent domains): a row removed
        # while they stayed would read as forgotten when it is not.
        try:
            cleared = bool(await runtime.backend.clear_site(name))
        except BrowserError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc
        removed = await asyncio.to_thread(sites.delete, name)
        return {"host": name, "removed": bool(removed), "cleared": cleared}

    @app.get("/browser/jarvis/view")
    async def jarvis_browser_view() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            return {"running": False, "window_open": False, "site": "", "taken_at": None, "picture": ""}
        return dict(await runtime.backend.view())


__all__ = ["register"]
