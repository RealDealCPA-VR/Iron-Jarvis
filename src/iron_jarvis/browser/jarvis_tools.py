"""The Jarvis browser's two chat tools (idea 07, phase 07-a).

* ``jarvis_browser_status``: what the Jarvis browser is set to (the access
  word), whether Edge is running for it, whether the sign-in window is open,
  and the sites it has been allowed or refused. Never starts anything.
* ``jarvis_browser_open``: opens the Jarvis browser in a normal Edge window on
  this PC so the USER can sign in to a site themselves. Nothing is done in
  it by Jarvis: while it is open every Jarvis browser action is refused with
  "You have the Jarvis browser open." (``managed_backend.WINDOW_OPEN``).

Reading and acting on pages in the Jarvis browser is the browser tools' job,
with ``browser="jarvis"`` (``browser/tools.py``): the same tools, the same
risk door, the same approvals as Your browser.

Neither tool takes a password or any other secret. Both refuse a coding tool
over the outward connection (``mcp:`` sessions) and another computer's task
(``remote:`` origins); ``jarvis_browser_open`` also refuses anything that is
not a chat-page turn (``browser/tools._from_a_chat_page``: a phone message, an
agent run, a coding session), so no window opens on this PC that nobody there
asked for.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .errors import BrowserError
from .tools import _from_a_chat_page, _from_outside

logger = logging.getLogger(__name__)

NOT_HERE = (
    "The Jarvis browser is used only from a chat in Iron Jarvis on this PC. Nothing was done."
)
NO_BROWSER = "This install has no Jarvis browser. Nothing was done."
OPENED = (
    "The Jarvis browser is open in its own window on this PC. Sign in to the sites you want "
    "there yourself (Jarvis never types a password), then close the window. While it is open "
    "Jarvis does nothing in it."
)
ALREADY = "The Jarvis browser's window is already open. Close it when you have finished signing in."


def _outside(ctx: Any) -> bool:
    """A coding tool over the outward connection, or another computer's task
    (the same test as ``browser/tools._from_outside``)."""
    return _from_outside(ctx)


async def jarvis_status(runtime: Any) -> dict[str, Any]:
    """The card's and the status tool's one reading. Never starts Edge."""
    backend = getattr(runtime, "backend", None)
    view = dict(backend.status()) if backend is not None else {}
    sites_store = getattr(runtime, "sites", None)
    sites: list[dict[str, Any]] = []
    if sites_store is not None:
        try:
            sites = await asyncio.to_thread(sites_store.all)
        except Exception:  # noqa: BLE001 — status never fails
            logger.debug("reading Jarvis browser sites failed", exc_info=True)
    access = runtime.access() if runtime is not None else "off"
    return {
        "access": access,
        "running": bool(view.get("connected")),
        "window_open": bool(view.get("window_open")),
        "tab_count": int(view.get("tab_count") or 0),
        "sites": sites,
        # 07-b: the folder its downloads are saved in (the card names it).
        "downloads": str(getattr(backend, "downloads_dir", "") or ""),
    }


class JarvisBrowserStatusTool(Tool):
    name = "jarvis_browser_status"
    description = (
        "Report the Jarvis browser's state: Iron Jarvis's own Edge on this PC with the "
        "sign-ins the user made in it. Says what it is set to (off, read_only or "
        "interactive), whether it is running, whether its sign-in window is open, and "
        "which sites it may open. Starts nothing. To read or act on a page in it, call "
        "the browser tools with browser='jarvis'."
    )
    permission_key = "jarvis_browser_status"
    input_schema = {"type": "object", "properties": {}}
    risk_class = RiskClass.READ
    reversibility = Reversibility.READONLY

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if _outside(ctx):
            return ToolResult(ok=False, error=NOT_HERE, output=NOT_HERE)
        if self.runtime is None:
            return ToolResult(ok=False, error=NO_BROWSER, output=NO_BROWSER)
        data = await jarvis_status(self.runtime)
        words = {
            "off": "off (Jarvis does not use it)",
            "read_only": "read pages only",
            "interactive": "read and act (each action asks)",
        }.get(data["access"], data["access"])
        lines = [f"Jarvis browser: {words}."]
        if data["window_open"]:
            lines.append("Its sign-in window is open: Jarvis does nothing in it until it is closed.")
        elif data["running"]:
            lines.append(f"Running, {data['tab_count']} tab(s) open.")
        else:
            lines.append("Not running: it starts when a task needs it.")
        allowed = [s["host"] for s in data["sites"] if s.get("access") in ("read", "act")]
        refused = [s["host"] for s in data["sites"] if s.get("access") == "off"]
        lines.append("Sites allowed: " + (", ".join(allowed) if allowed else "none yet") + ".")
        if refused:
            lines.append("Sites switched off: " + ", ".join(refused) + ".")
        text = " ".join(lines)
        return ToolResult(ok=True, output=text, data=data)


class JarvisBrowserOpenTool(Tool):
    name = "jarvis_browser_open"
    description = (
        "Open the Jarvis browser in its own Edge window on this PC so the USER can sign in "
        "to a site themselves. Call it when a page in the Jarvis browser asks to sign in, or "
        "when the user asks to open the Jarvis browser. Jarvis never types a password, and "
        "does nothing in the Jarvis browser while this window is open."
    )
    permission_key = "jarvis_browser_open"
    input_schema = {"type": "object", "properties": {}}
    # A window on this PC for the user; no page or file changes, nothing
    # leaves the machine through it by Jarvis's hand.
    risk_class = RiskClass.LOCAL_UI
    reversibility = Reversibility.IRREVERSIBLE

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 07-a review (round 3): only from a chat-page turn, where the person
        # who will sign in is in front of the PC; never from a phone message,
        # an agent run, a coding session or another computer.
        if _outside(ctx) or not _from_a_chat_page(ctx):
            return ToolResult(ok=False, error=NOT_HERE, output=NOT_HERE)
        backend = getattr(self.runtime, "backend", None)
        if backend is None or not hasattr(backend, "open_window"):
            return ToolResult(ok=False, error=NO_BROWSER, output=NO_BROWSER)
        try:
            opened = await backend.open_window()
        except BrowserError as exc:
            return ToolResult(ok=False, error=exc.message, output=exc.message)
        text = ALREADY if opened.get("already") else OPENED
        return ToolResult(ok=True, output=text, data={"window_open": True, **opened})


def jarvis_browser_tools(runtime: Any) -> list[Tool]:
    return [JarvisBrowserStatusTool(runtime), JarvisBrowserOpenTool(runtime)]


__all__ = [
    "JarvisBrowserOpenTool",
    "JarvisBrowserStatusTool",
    "jarvis_browser_tools",
    "jarvis_status",
]
