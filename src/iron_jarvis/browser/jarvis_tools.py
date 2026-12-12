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

* ``jarvis_browser_site`` (next leaps 07-c): what the Jarvis browser may do
  on one site, said in chat: read it, or read and act on it, and whether it
  may run there with nobody there (a schedule, a rule or a goal). A yes is
  asked on its own card EVERY time, by the site's name, Allow once only, and
  only where the person is in front of it (``attended_only``; the tool itself
  refuses a yes from anything that is not a chat-page turn, and from a paired
  phone, where no card is shown for it: :data:`YES_ON_PC`). Its card has
  the kind "jarvis_site" (07-c review 5): a paired phone's Allow on the card
  of a chat started on the PC is refused (``phone/allowed.card_waits``), and
  a call whose card was answered away from the PC writes nothing. A change that
  only takes something back (off, read on a site that may act, "with nobody
  there" off) needs no card, from any work but a coding tool, another
  computer or a Jarvis browser run.

No tool here takes a password or any other secret. Both refuse a coding tool
over the outward connection (``mcp:`` sessions) and another computer's task
(``remote:`` origins); ``jarvis_browser_open`` also refuses anything that is
not a chat-page turn (``browser/tools._from_a_chat_page``: a phone message, an
agent run, a coding session), so no window opens on this PC that nobody there
asked for.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections import OrderedDict
from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult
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
        # 07-c: a task being recorded in it (its steps so far), or one that
        # ended by itself and waits for Stop to hand it over.
        "recording": bool(view.get("recording")),
        "recorded_steps": int(view.get("recorded_steps") or 0),
        "recording_ended": str(view.get("recording_ended") or ""),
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


SITE_MAY = ("off", "read", "act")

#: H-19: how much of a message :func:`site_tools_for` reads.
SITE_WORDS_CHARS = 2000

#: H-19 (07-c): the words that give or take back ONE site's yes, in the
#: shapes the Handbook and the stop words teach (``unattended.NO_YES``,
#: ``READ_ONLY_SITE``, ``NOT_NOBODY_THERE``): "let the Jarvis browser read
#: mail.example", "let the Jarvis browser act on mail.example with nobody
#: there", "stop letting the Jarvis browser act on mail.example with nobody
#: there". A site's name must follow ("let the Jarvis browser read pages" is
#: the setting's words, ``jarvis_browser_access``). Linear: every repeat is
#: bounded or ends at a literal dot.
_SITE_WORDS = re.compile(
    r"\b(?:let(?:ting)?|allow(?:ing)?|permit(?:ting)?)\s+(?:the\s+)?jarvis(?:['’]s)?\s+browser\s+"
    r"(?:to\s+)?(?:read|open|act|use|visit|click\s+and\s+type)(?:\s+and\s+(?:read|act))?\s+"
    r"(?:(?:on|in|at)\s+)?(?:https?://)?(?:[a-z0-9-]{1,63}\.){1,8}[a-z0-9-]{2,63}\b",
    re.IGNORECASE,
)


def site_tools_for(text: str) -> list[str]:
    """H-19: ``["jarvis_browser_site"]`` when *text* gives or takes back one
    site's yes in the words the app teaches, else ``[]``. Armed in the stream
    lane by ``daemon/chat_turn.settings_ask_tools`` (the tool's own tier is
    ask: a yes asks on its own card every time, a take-back asks nothing);
    the POST lane, which cannot show a card, arms no ask-tier tool
    (``chat_turn.post_record_tools``). Pure; linear; never raises."""
    try:
        return ["jarvis_browser_site"] if _SITE_WORDS.search(str(text or "")[:SITE_WORDS_CHARS]) else []
    except Exception:  # noqa: BLE001 — a matcher fault arms nothing
        return []


NO_SITE = "Name the site, like example.com. Nothing was changed."
NOT_A_RUN = (
    "What the Jarvis browser may do on a site is said by you, in a chat in Iron Jarvis on this "
    "PC. Nothing was changed."
)
#: 07-c review 4: a yes asked for from a paired phone (a chat opened on the
#: phone's page is a chat-page turn too). The site route refuses the phone
#: (``phone/allowed.REFUSED`` "cards"); this tool refuses it the same way, and
#: shows no card for it, so no Allow is offered that could not be kept.
YES_ON_PC = (
    "A site's yes for the Jarvis browser is given in a chat on your PC, not from your phone. Nothing was "
    "changed. Open this on your PC."
)
#: H-19 review 2: the ``reason`` of the no-card verdict for such a yes. The
#: stream lane reads it so that no card at all is shown for the call, not even
#: the forced card of a tool a lookup brought (``routes/chat._no_card_here``):
#: the write refuses it in :data:`YES_ON_PC` and changes nothing.
REFUSED_ON_PHONE = "jarvis_site_on_pc"


def _from_phone() -> bool:
    """Whether this work came from a paired phone, or (07-c review 5) this
    call's card was answered away from this PC (``phone/context
    .card_answered_away``: a phone's press on the card of a chat started on
    the PC). Never raises; a look that cannot tell counts as the phone
    (fails closed)."""
    try:
        from ..phone.context import card_answered_away, from_phone

        return bool(from_phone()) or card_answered_away()
    except Exception:  # noqa: BLE001 — cannot tell: the phone
        return True


#: Review 3: a chat's call whose site row changed between its check and the
#: write (the card it showed, or that it showed none, was for another row).
SITE_CHANGED = (
    "What the Jarvis browser may do on {host} changed while this was being asked, so nothing was "
    "changed. Ask again in this chat."
)


#: 07-c review 5: the kind of this tool's card (``phone/allowed
#: .JARVIS_SITE_CARD``): answered on this PC only, wherever the chat was
#: started.
_SITE_CARD = "jarvis_site"


def _named(host: str) -> str:
    """The site's name as a card or an answer says it (H-23: a name written
    in plain letters says why, ``jarvis_sites.shown_host``). Pure."""
    from .jarvis_sites import shown_host

    return shown_host(host)


def _site_card_words(host: str, after: "tuple[str, bool]") -> str:
    """The card's words for the row the change leaves (``after``)."""
    host = _named(host)
    access, nobody_there = after
    if access == "read":
        return f"Let the Jarvis browser open and read {host}"
    if nobody_there:
        return (
            f"Let the Jarvis browser read, click and type on {host}, and do it with nobody there "
            "when a schedule, a rule or a goal runs (paying, deleting and passwords still stop)"
        )
    return f"Let the Jarvis browser read, click and type on {host} (each action asks)"


#: 07-c review: what each call's own card named (the ``(access, unattended)``
#: row it said the site would be left with), or None when the call's spend
#: check showed no card (a take-back, judged on the row it read then). Keyed
#: by the call's work and arguments (an adapter may send "" for every call
#: id, and the registry may copy the arguments); taken by :meth:`execute`,
#: which may write a yes ONLY when the row under the lock leaves exactly what
#: this call's card named (``JarvisSites.change``). A call whose spend check
#: never ran has no entry: no yes.
_CARDS: "OrderedDict[tuple, tuple[str, bool] | None]" = OrderedDict()
_CARDS_LOCK = threading.Lock()
_CARDS_KEPT = 256


def _card_key(ctx: Any, host: str, may: str, nobody: "bool | None") -> tuple:
    return (
        str(getattr(ctx, "session_id", "") or ""), str(getattr(ctx, "agent_run_id", "") or ""),
        str(getattr(ctx, "thread_id", "") or ""), str(getattr(ctx, "turn_id", "") or ""),
        host, may, nobody,
    )


def _note_card(key: tuple, named: "tuple[str, bool] | None") -> None:
    with _CARDS_LOCK:
        _CARDS[key] = named
        _CARDS.move_to_end(key)
        while len(_CARDS) > _CARDS_KEPT:
            _CARDS.popitem(last=False)


def _take_card(key: tuple) -> "tuple[bool, tuple[str, bool] | None]":
    """``(asked, named)``: whether this call's own spend check ran, and the
    row its card named (None when it showed no card)."""
    with _CARDS_LOCK:
        if key not in _CARDS:
            return False, None
        return True, _CARDS.pop(key)


class JarvisBrowserSiteTool(Tool):
    """Next leaps 07-c: one site's yes, given (or taken back) in chat."""

    name = "jarvis_browser_site"
    description = (
        "Set what the Jarvis browser may do on ONE site, when the user says so: 'read' (open and "
        "read its pages), 'act' (read, click and type; each action asks), or 'off'. With "
        "nobody_there true (only with 'act') a schedule, a rule or a goal may act there with "
        "nobody there; paying, deleting and passwords still stop. Granting asks the user on a "
        "card every time; a change that only takes something back ('off', 'read' on a site that "
        "may act, nobody_there false) needs no card. Use it only when the user asked for that site."
    )
    permission_key = "jarvis_browser_site"
    input_schema = {
        "type": "object",
        "properties": {
            "site": {"type": "string", "description": "The site's name, like example.com (or an address on it)."},
            "may": {"type": "string", "enum": list(SITE_MAY)},
            "nobody_there": {
                "type": "boolean",
                "description": "With 'act': may a schedule, a rule or a goal act there with nobody there?",
            },
        },
        "required": ["site", "may"],
    }
    # A site row on this PC; the card's switch (or 'off' here) takes it back.
    risk_class = RiskClass.LOCAL_UI
    reversibility = Reversibility.IRREVERSIBLE

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime

    @staticmethod
    def _read(args: dict[str, Any]) -> "tuple[str, str, bool | None]":
        from .jarvis_sites import clean_host

        host = clean_host(str((args or {}).get("site") or ""))
        may = str((args or {}).get("may") or "").strip().lower()
        raw = (args or {}).get("nobody_there")
        nobody = raw if isinstance(raw, bool) and may == "act" else None
        return host, may, nobody

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A yes (a change that lets the Jarvis browser do MORE on the site
        than its row does now) asks on its own card EVERY time, by the site's
        name, in words for the row it leaves: Allow once only, never lifted
        by an earlier yes or by Auto, and refused in words where nobody can
        be asked (D-07.3). A change that only takes something back asks
        nothing."""
        host, may, nobody = self._read(args)
        sites = getattr(self.runtime, "sites", None)
        if not host or may not in SITE_MAY or sites is None:
            return None
        try:
            before = await asyncio.to_thread(sites.get, host)
        except Exception:  # noqa: BLE001 — unreadable: treat as a yes (it asks)
            before = None
        after = sites.resulting(before, may, nobody)
        key = _card_key(ctx, host, may, nobody)
        if not sites.widens(before, after):
            # No card: this call may only take something back (judged again
            # with the write; a yes there is refused). H-19: said as a
            # verdict that asks nothing (None is "no opinion", and the
            # tool's ask tier then showed an ordinary card in a chat).
            _note_card(key, None)
            return SpendCheck(ask=False, cost_note="takes something back")
        if _from_phone():
            # 07-c review 4: a yes is never given from a paired phone. No
            # card (an Allow pressed there could not be kept): the call runs
            # and :meth:`execute` refuses it in :data:`YES_ON_PC`, writing
            # nothing. H-19 review 2: said by :data:`REFUSED_ON_PHONE`, so
            # no card is forced for it where a lookup brought the tool.
            _note_card(key, None)
            return SpendCheck(ask=False, cost_note="a site's yes is given on your PC", reason=REFUSED_ON_PHONE)
        _note_card(key, after)
        return SpendCheck(
            # 07-c review 5: the kind a phone's Allow never answers
            # (``phone/allowed.JARVIS_SITE_CARD``; Deny is the phone's).
            ask=True, once_only=True, attended_only=True, reason=_SITE_CARD,
            words=_site_card_words(host, after), cost_note="asks every time",
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import unattended as _unattended

        host, may, nobody = self._read(args)
        # Never a coding tool's or another computer's, nor a Jarvis browser
        # run's. A yes is the person's, in a chat on this PC, on THIS call's
        # card (the row it named, :data:`_CARDS`): judged with the write,
        # under one lock (``JarvisSites.change``), and never from a paired
        # phone (07-c review 4). Taking something back is allowed from any
        # other work too (a phone message, an agent run).
        asked, card = _take_card(_card_key(ctx, host, may, nobody))
        phone = _from_phone()
        if _outside(ctx) or _unattended.in_run(ctx):
            return ToolResult(ok=False, error=NOT_A_RUN, output=NOT_A_RUN)
        sites = getattr(self.runtime, "sites", None)
        if sites is None:
            return ToolResult(ok=False, error=NO_BROWSER, output=NO_BROWSER)
        if not host:
            from .jarvis_sites import NAME_UNCLEAR, unclear_name

            # H-23 review 4: a name with no plain-letter form says so.
            text = (
                f"{NAME_UNCLEAR} Nothing was changed."
                if unclear_name(str((args or {}).get("site") or "")) else NO_SITE
            )
            return ToolResult(ok=False, error=text, output=text)
        if may not in SITE_MAY:
            text = "may must be off, read or act. Nothing was changed."
            return ToolResult(ok=False, error=text, output=text)
        try:
            row, _widened = await asyncio.to_thread(
                sites.change, host, may, nobody,
                may_widen=_from_a_chat_page(ctx) and not phone, card=card,
            )
        except PermissionError:
            if phone:
                # 07-c review 4: a yes asked for from a paired phone (a chat
                # on the phone's page is a chat-page turn too).
                return ToolResult(ok=False, error=YES_ON_PC, output=YES_ON_PC)
            if asked and _from_a_chat_page(ctx):
                # Review 3: this chat's own check ran, but the site's row
                # changed before the write (its card, or no card, was for
                # another row). Say that, not where a yes is given.
                text = SITE_CHANGED.format(host=host)
                return ToolResult(ok=False, error=text, output=text)
            return ToolResult(ok=False, error=NOT_A_RUN, output=NOT_A_RUN)
        host = _named(host)
        if row.get("access") == "off":
            text = f"The Jarvis browser will not open {host} now."
        elif row.get("access") == "read":
            text = f"The Jarvis browser may now open and read {host}; it does not click or type there."
        elif row.get("unattended"):
            text = (
                f"The Jarvis browser may now read and act on {host}, and may run there with nobody "
                "there when a schedule, a rule or a goal uses it (paying, deleting and passwords still stop)."
            )
        else:
            text = f"The Jarvis browser may now read and act on {host}; each action asks, and it does not run there with nobody there."
        text += " You can change it on the Jarvis browser card on the Browser page."
        return ToolResult(ok=True, output=text, data={"site": row})


def jarvis_browser_tools(runtime: Any) -> list[Tool]:
    return [JarvisBrowserStatusTool(runtime), JarvisBrowserOpenTool(runtime), JarvisBrowserSiteTool(runtime)]


__all__ = [
    "JarvisBrowserOpenTool",
    "JarvisBrowserSiteTool",
    "JarvisBrowserStatusTool",
    "jarvis_browser_tools",
    "jarvis_status",
]
