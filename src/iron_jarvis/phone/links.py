"""Alerts that open the right page on your paired phone (next leaps 11-c, D-11.3).

An alert that reaches a phone destination (Telegram, Slack, Discord, email)
ends with a link to the page it is about, at the door for your phone, so a
press on the phone opens that chat, that coding session, that card or that
night in Iron Jarvis. Nothing new leaves the PC beyond that link: the alert
goes where it always went, and the link carries the page's address only (an
id, never a title or the work's words). Local only work's alert keeps its
title line only, and gets the link too.

* :func:`page_path`: the page an event is about, on the door, or "" when no
  page the phone opens shows it. Every path it gives is one the door lets a
  phone open (``allowed.page_allowed``); :func:`page_link` refuses any other
  (fail closed), so a page the phone cannot open is never linked.
* :func:`door_address`: the door's address as a phone reaches it, or "" when
  no link would work: the door is closed, no paired phone is on, or this PC
  has no Tailscale address. The secure address when the door has one
  (``phone/secure``), else ``http://<this PC's Tailscale address>:<port>``.
* :func:`with_link`: the alert's line with the link as its last line.
* :func:`is_phone_destination`: which destinations get the link. Every kind
  of destination is classed here (:data:`PHONE_KINDS` or
  :data:`NOT_PHONE_KINDS`); ``tests/test_leap11c_alert_links.py`` fails on a
  destination kind that is in neither.

The doors that send such an alert, each reached by a test there: the
notifier's alerts (``comm/notifier.Notifier._fan_out``, the approval card's
line with its buttons included, and a chat turn's failure held until the turn
ends) and a schedule's outcome line when the schedule reports to a chat
(``platform._deliver_outcome``). The other lines a destination gets name no
page a phone opens (a workflow's question, the night review, a suggestion),
or are part of a conversation on the destination itself (a reply, a report
into a phone chat, a file and its follow-up line), so they carry no link.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from . import allowed as A
from . import network as N

log = logging.getLogger("iron_jarvis.phone")

#: The words before the link, on the alert's last line.
LINK_WORDS = "Open in Iron Jarvis:"
#: The query value that opens the bell on one card (the dashboard's twin is
#: ``lib/phoneLinks.CARD_PARAM``; the bell reads it, NotificationBell.tsx).
CARD_PARAM = "card"

#: Destination kinds (``Channel.name``) that are a phone destination.
PHONE_KINDS: frozenset[str] = frozenset({"telegram", "slack", "discord", "email"})
#: Destination kinds that are not: this PC's own notices, and the stand-ins.
NOT_PHONE_KINDS: frozenset[str] = frozenset({"desktop", "mock", "console"})

#: The coding session's page (Chat › Code), ``&session=<id>`` after it.
CODE_SESSION = "/chat?view=code&session="
#: A night's tasks in Chat › Code, ``&night=<date>`` after it.
CODE_NIGHT = "/chat?view=code&night="
#: A chat.
CHAT = "/chat?thread="
#: The bell, open on one card.
CARD = f"/chat?{CARD_PARAM}="

#: Events about a coding session in Chat › Code (``thread_id``, or a session
#: id ``build:<id>``). A Build › Code session (``surface`` "build_app", a
#: session id ``build_app:<id>``) opens in Build, which the phone does not.
CODING_EVENTS: frozenset[str] = frozenset({
    "build.turn_finished", "build.turn_stalled", "build.ci_done", "build.ci_step", "build.account_limit",
    "build.resumed", "build.rewound", "build.pr_comments",
})
#: Events about a chat (``thread_id``). A failure inside a chat turn names
#: its chat once the notifier has read it (``chat_surface`` "build": the
#: turn was a coding session's).
CHAT_EVENTS: frozenset[str] = frozenset({
    "chat.turn_finished", "provider.failed", "report.arrived", "rehearsal.ready",
})
#: Events whose ``chat_thread_id`` names the chat the work reports to (idea
#: 39): a run, a workflow, a goal's news, a remote agent's message.
REPORTS_TO_CHAT: frozenset[str] = frozenset({
    "session.completed", "workflow.completed", "goal.satisfied", "goal.tripped", "goal.iteration_refused",
    "remote.message", "reflex.failed",
})
NIGHT_EVENT = "build.night_summary"
APPROVAL_EVENT = "approval.requested"
#: The ``surface`` of a coding session's own card (``harness/stall.PHONE_SURFACE``).
CODE_CARD_SURFACE = "build"
#: The ``surface`` of a Build › Code session (``build_app``).
BUILD_APP_SURFACE = "build_app"

_ID_MAX = 200


def _field(event: Any, attr: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(attr, default)
    return getattr(event, attr, default)


def _clean(value: Any) -> str:
    """An id for a link: a plain string, trimmed, no longer than
    :data:`_ID_MAX`; "" for anything else."""
    if not isinstance(value, str):
        return ""
    v = value.strip()
    if not v or len(v) > _ID_MAX or any(c.isspace() for c in v):
        return ""
    return v


def _q(value: str) -> str:
    return quote(value, safe="")


def _coding_thread(payload: dict[str, Any], session_id: str) -> str:
    """The Chat › Code session an event names, or "" (none, or Build › Code)."""
    if payload.get("surface") == BUILD_APP_SURFACE or session_id.startswith("build_app:"):
        return ""
    thread = _clean(payload.get("thread_id"))
    if thread:
        return thread
    if session_id.startswith("build:"):
        return _clean(session_id[len("build:"):])
    return ""


def page_path(event: Any) -> str:
    """The page ``event`` is about, as a path on the door, or "" when no page
    a paired phone opens shows it. Pure. Never raises."""
    try:
        etype = str(_field(event, "type") or "")
        payload = _field(event, "payload", {}) or {}
        if not isinstance(payload, dict):
            return ""
        session_id = str(_field(event, "session_id") or "")
        if etype == APPROVAL_EVENT:
            if payload.get("surface") == BUILD_APP_SURFACE:
                return ""
            if payload.get("surface") == CODE_CARD_SURFACE:
                thread = _coding_thread(payload, session_id)
                return CODE_SESSION + _q(thread) if thread else ""
            ask = _clean(payload.get("approval_id"))
            return CARD + _q(ask) if ask else ""
        if etype in CODING_EVENTS:
            thread = _coding_thread(payload, session_id)
            return CODE_SESSION + _q(thread) if thread else ""
        if etype == NIGHT_EVENT:
            night = _clean(payload.get("night"))
            return CODE_NIGHT + _q(night) if night else ""
        if etype in CHAT_EVENTS:
            thread = _clean(payload.get("thread_id"))
            if not thread:
                return ""
            if payload.get("chat_surface") == "build":
                return CODE_SESSION + _q(thread)
            return CHAT + _q(thread)
        if etype in REPORTS_TO_CHAT:
            chat = _clean(payload.get("chat_thread_id"))
            return CHAT + _q(chat) if chat else ""
        return ""
    except Exception:  # noqa: BLE001 — an alert never fails over its link
        return ""


def opens_on_phone(path: str) -> bool:
    """Does the door let a paired phone open ``path`` (its page and view)?"""
    try:
        parts = urlsplit(path)
    except ValueError:
        return False
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
        return False
    return A.page_allowed(parts.path, parse_qs(parts.query))


def _phones_on(platform: Any) -> bool:
    from .devices import store_for

    return any(p.get("on") for p in store_for(platform).list())


def door_address(platform: Any) -> str:
    """The door's address as a paired phone reaches it, or "" when a link
    would not open: the door is closed (or not running), no paired phone is
    on, or this PC has no Tailscale address. BLOCKING (the paired phones,
    the network cards, the secure address's record). Never raises."""
    try:
        door = getattr(platform, "phone_door", None)
        if door is None or not getattr(door, "running", False):
            return ""
        on, _port = door.wanted()
        port = door.port
        if not on or not port:
            return ""
        if not _phones_on(platform):
            return ""
        from . import secure as S

        name = S.recorded_name(platform, port)
        if name:
            return f"https://{name}"
        ips = N.tailscale_addresses()
        if not ips:
            return ""
        return f"http://{ips[0]}:{int(port)}"
    except Exception:  # noqa: BLE001
        log.debug("the door's address could not be read for a link", exc_info=True)
        return ""


def page_link(platform: Any, event: Any) -> str:
    """The link an alert about ``event`` ends with on a phone destination, or
    "" (no page the phone opens, or no door a phone can reach now). BLOCKING
    (:func:`door_address`). Never raises."""
    path = page_path(event)
    if not path or not opens_on_phone(path):
        return ""
    base = door_address(platform)
    return base + path if base else ""


def chat_link(platform: Any, thread_id: Any) -> str:
    """The link to one chat (a schedule that reports to it), or ""."""
    thread = _clean(thread_id)
    if not thread:
        return ""
    path = CHAT + _q(thread)
    if not opens_on_phone(path):
        return ""
    base = door_address(platform)
    return base + path if base else ""


def with_link(line: str, link: str) -> str:
    """``line`` with ``link`` as its last line ("" link: the line as it is)."""
    if not link:
        return line
    return f"{line}\n{LINK_WORDS} {link}"


def is_phone_destination(channel: Any) -> bool:
    """Is ``channel`` a phone destination (its kind in :data:`PHONE_KINDS`)?"""
    if channel is None:
        return False
    return str(getattr(channel, "name", "") or "") in PHONE_KINDS


def has_phone_destination(platform: Any) -> bool:
    """Is any destination set up on this PC a phone destination (so an alert
    could carry the link at all)? Never raises."""
    try:
        notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return False
        return any(is_phone_destination(notifier.get(n)) for n in notifier.channels())
    except Exception:  # noqa: BLE001 — cannot tell: say nothing of links
        return False
