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
* ``POST /browser/jarvis/precheck``      07-b: a recorded task's pre-check:
  open its first page, say whether it is signed in and whether that page's
  recorded elements are there. Changes nothing on the page.
* ``GET  /browser/jarvis/replays/{schedule}`` 07-b: what running a schedule's
  recorded task with nobody there still needs: each site by name, and whether
  its standing OK for the recording as it is now is live.
* ``POST /browser/jarvis/replays/{schedule}/allow`` 07-b: the person's yes,
  naming every site (``browser/replay.allow_schedule``).
* ``POST /browser/jarvis/record/start``  07-c: record a task in the Jarvis
  browser itself: its window opens for the person, with the recorder in every
  page; nothing else is done in it until Stop.
* ``POST /browser/jarvis/record/stop``   07-c: end it; answers ``{steps,
  dropped, ended}`` for the review on the card. Saved through
  ``POST /browser/recordings``, as a recording made in the sidebar is.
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
from ...browser.jarvis_sites import SITE_ACCESS, clean_host
from ...browser.jarvis_tools import jarvis_status

logger = logging.getLogger(__name__)

NO_BROWSER = "This install has no Jarvis browser."
NEVER_UNATTENDED = (
    "Running with nobody there is allowed from a schedule's row, once per site, by name. "
    "Nothing was changed."
)


#: 07-c: recording needs the Jarvis browser switched on.
RECORD_OFF = (
    "The Jarvis browser is off. Switch it to Read pages only or Read and act on its card first."
)

#: 07-b: the yes could not be written; nothing of it was kept.
ALLOW_FAILED = "Running with nobody there could not be allowed just now. Nothing was changed."


class PrecheckBody(BaseModel):
    """``POST /browser/jarvis/precheck``."""

    skill: str


class AllowBody(BaseModel):
    """``POST /browser/jarvis/replays/{schedule}/allow``: every site named."""

    sites: list[str]


class JarvisSiteBody(BaseModel):
    """``PATCH /browser/jarvis/sites/{host}``."""

    access: str | None = None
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
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="The Jarvis browser opens on your PC only. Open this on your PC: Browser.",
            )
        runtime = _jarvis(d)
        if runtime is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        try:
            return dict(await runtime.backend.open_window())
        except BrowserError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc

    @app.post("/browser/jarvis/record/start")
    async def jarvis_browser_record_start() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        if runtime.access() == "off":
            raise HTTPException(status_code=409, detail=RECORD_OFF)
        try:
            return dict(await runtime.backend.start_recording())
        except BrowserError as exc:
            raise HTTPException(status_code=409, detail=exc.message) from exc

    @app.post("/browser/jarvis/record/stop")
    async def jarvis_browser_record_stop() -> dict[str, Any]:
        runtime = _jarvis(d)
        if runtime is None:
            raise HTTPException(status_code=404, detail=NO_BROWSER)
        try:
            return dict(await runtime.backend.stop_recording())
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
        if body.access is None and body.unattended is None:
            raise HTTPException(status_code=400, detail="Say what to change on this site.")
        name = clean_host(host)
        if not name:
            raise HTTPException(status_code=400, detail="A site needs a name, like example.com.")
        if body.access is not None:
            if body.access not in SITE_ACCESS:
                raise HTTPException(status_code=400, detail="A site is switched on or off.")
            row = await asyncio.to_thread(sites.set_access, name, body.access)
            if body.unattended is False:
                # 07-b: the card turns running with nobody there OFF, never on.
                row = await asyncio.to_thread(sites.set_unattended, name, False)
            return row
        # Only `unattended=False` was sent: never create a row or elevate access.
        existing = await asyncio.to_thread(sites.get, name)
        if existing is None:
            raise HTTPException(status_code=404, detail="That site is not on the list.")
        return await asyncio.to_thread(sites.set_unattended, name, False)

    @app.post("/browser/jarvis/precheck")
    async def jarvis_browser_precheck(body: PrecheckBody) -> dict[str, Any]:
        from ...browser.replay import precheck
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="A recorded task in the Jarvis browser is checked on your PC, where its window opens. Open this on your PC: Schedules.",
            )
        return await precheck(d.platform, body.skill)

    @app.get("/browser/jarvis/replays/{schedule}")
    async def jarvis_browser_replay_state(schedule: str) -> dict[str, Any]:
        from ...browser.recording import RecordingRefused
        from ...browser.replay import ReplayRefused, consent_state

        try:
            return await asyncio.to_thread(consent_state, d.platform, schedule)
        except (ReplayRefused, RecordingRefused) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/browser/jarvis/replays/{schedule}/allow")
    async def jarvis_browser_replay_allow(schedule: str, body: AllowBody) -> dict[str, Any]:
        from ...browser.recording import RecordingRefused
        from ...browser.replay import ReplayRefused, allow_schedule

        try:
            return await asyncio.to_thread(allow_schedule, d.platform, schedule, body.sites)
        except (ReplayRefused, RecordingRefused) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError:
            # A site's row could not be written (both writes were taken back).
            raise HTTPException(status_code=409, detail=ALLOW_FAILED) from None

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
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Live browser screens are viewed on your PC only. Open this on your PC: Browser.",
            )
        runtime = _jarvis(d)
        if runtime is None:
            return {"running": False, "window_open": False, "site": "", "taken_at": None, "picture": ""}
        return dict(await runtime.backend.view())


__all__ = ["register"]
