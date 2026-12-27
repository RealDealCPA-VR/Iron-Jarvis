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
* :func:`is_phone_destination`: which destinations are of a phone kind. Every
  kind of destination is classed here (:data:`PHONE_KINDS` or
  :data:`NOT_PHONE_KINDS`); ``tests/test_leap11c_alert_links.py`` fails on a
  destination kind that is in neither.
* H-24, FAIL CLOSED: :func:`reach_of` says, from what a destination itself is
  (its own settings, never a call to the service), whether an alert there
  reaches you ALONE: a Slack direct message, a Telegram private chat, an
  email to the address your email account signs in with. Only those get the
  link (:func:`link_names`); a channel, a group, a webhook, another person's
  address or several, and anything Iron Jarvis cannot tell, get the alert as
  before with no link, and chat and the Your phone card say why
  (:func:`link_lines`). The table is in ``docs/rules/messaging.md`` (H-24),
  each row pinned by ``tests/test_h24_link_destinations.py``.
* H-24: :func:`defang`: an alert's own text is data. Text that imitates
  the link's words (any case, any spacing, a known look-alike letter, up
  to five letters stood for by any other script's letter or digit, a link
  in markup the destination draws) and holds anything a phone would open is
  made harmless: the words become :data:`NOT_OURS` and no address in that
  text can be tapped; the line Iron Jarvis adds is always last
  (``comm/notifier.Notifier.notify``).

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

import itertools
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Mapping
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
        return N.http_origin(ips[0], port)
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
    """Is ``channel`` of a phone destination's kind (in :data:`PHONE_KINDS`)?
    H-24: being of that kind is not enough for the link; :func:`reach_of`
    decides that."""
    if channel is None:
        return False
    return str(getattr(channel, "name", "") or "") in PHONE_KINDS


def has_phone_destination(platform: Any) -> bool:
    """Is any destination set up on this PC of a phone destination's kind?
    Never raises. (Whether one gets the link: :func:`link_lines`.)"""
    try:
        notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return False
        return any(is_phone_destination(notifier.get(n)) for n in notifier.channels())
    except Exception:  # noqa: BLE001 — cannot tell: say nothing of links
        return False


# --------------------------------------------------------------------------- #
# H-24: which destinations reach you alone (the only ones that get the link)
# --------------------------------------------------------------------------- #

#: An alert there reaches the owner alone: it gets the link.
ALONE = "alone"
#: Others can read it: never a link.
SHARED = "shared"
#: Iron Jarvis cannot tell from the destination's own settings: no link.
UNKNOWN = "unknown"
#: Not a phone destination ("This PC", the stand-ins): no link, nothing said.
THIS_PC = "this_pc"

#: Each phone kind as the user reads it.
KIND_WORDS: dict[str, str] = {"slack": "Slack", "telegram": "Telegram", "discord": "Discord", "email": "email"}

#: Why an alert on a destination has no link (after "Alerts on X have no
#: link: "). Read from the destination's own settings only.
WHY_SLACK_CHANNEL = "this destination is a Slack channel others can read."
WHY_SLACK_WEBHOOK = "this destination posts through a Slack webhook, so Iron Jarvis cannot tell who reads it."
WHY_TELEGRAM_GROUP = "this destination is a Telegram group or channel others can read."
WHY_DISCORD = "this destination posts through a Discord webhook to a Discord server channel others can read."
WHY_EMAIL_SEVERAL = "this destination emails more than one address."
WHY_EMAIL_OTHER = (
    "this destination emails an address other than the one your email account signs in with, so Iron Jarvis "
    "cannot tell it is yours alone."
)
WHY_CANNOT_TELL = "Iron Jarvis cannot tell from this destination's settings that it reaches only you."

#: What chat and the Your phone card say, while a link would open now.
LINKS_ON = "Alerts on {names} end with a link that opens their page on a paired phone."
NO_LINK = "Alerts on {name} have no link: {why}"

#: Slack's own id shape for a direct message (``D``) or a person (``U``,
#: ``W``): the letter, then 8 to 11 capitals or digits with a digit among
#: them. Capitals that only start with the letter ("DESIGNTEAM") are no id:
#: cannot tell (H-24 review 2).
_SLACK_DM = re.compile(r"D(?=[A-Z]*[0-9])[A-Z0-9]{8,11}")
_SLACK_PERSON = re.compile(r"[UW](?=[A-Z]*[0-9])[A-Z0-9]{8,11}")
_SLACK_CHANNEL_ID = re.compile(r"[CG][A-Z0-9]{6,}")
_SLACK_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")


@dataclass(frozen=True)
class Reach:
    """How far an alert on one destination reaches, and why it gets no link
    ("" for :data:`ALONE` and :data:`THIS_PC`)."""

    reach: str
    why: str = ""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _addresses(value: Any) -> tuple[list[str], int]:
    """The addresses an email header value names (lower case), and how many
    "@" it holds at all (a name that hides a second address still counts)."""
    from email.utils import getaddresses

    raw = ", ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else _text(value)
    if not raw:
        return [], 0
    got = [a.strip().lower() for _n, a in getaddresses([raw]) if "@" in (a or "")]
    return got, raw.count("@")


def own_addresses(channels: Iterable[Any]) -> frozenset[str]:
    """The owner's own email addresses Iron Jarvis knows without asking
    anyone: the address each email destination on this PC signs in with (its
    ``username``, when that is an address). The profile holds no address."""
    out: set[str] = set()
    for ch in channels:
        try:
            if str(getattr(ch, "name", "") or "") != "email":
                continue
            got, ats = _addresses((getattr(ch, "config", None) or {}).get("username"))
            if len(got) == 1 and ats == 1:
                out.add(got[0])
        except Exception:  # noqa: BLE001 — an unreadable one adds nothing
            continue
    return frozenset(out)


def _slack(cfg: dict[str, Any]) -> Reach:
    # Alerts go the way ``SlackChannel.send`` sends a line with no reply
    # address: the webhook when one is set, else the bot token's channel.
    if _text(cfg.get("webhook_url_secret")) or _text(cfg.get("webhook_url")):
        return Reach(UNKNOWN, WHY_SLACK_WEBHOOK)
    if not cfg.get("token_secret"):
        return Reach(UNKNOWN, WHY_CANNOT_TELL)
    where = _text(cfg.get("channel")).partition("|")[0].strip()
    if _SLACK_DM.fullmatch(where) or _SLACK_PERSON.fullmatch(where):
        return Reach(ALONE)
    if where.startswith("#") or _SLACK_CHANNEL_ID.fullmatch(where) or _SLACK_NAME.fullmatch(where):
        return Reach(SHARED, WHY_SLACK_CHANNEL)
    return Reach(UNKNOWN, WHY_CANNOT_TELL)


def _telegram(cfg: dict[str, Any]) -> Reach:
    chat = cfg.get("chat_id")
    if isinstance(chat, bool) or chat is None:
        return Reach(UNKNOWN, WHY_CANNOT_TELL)
    text = str(chat).strip()
    if text.startswith("@"):
        return Reach(SHARED, WHY_TELEGRAM_GROUP)  # a public group's or channel's name
    if re.fullmatch(r"-?[0-9]{1,20}", text):
        number = int(text)
        if number > 0:
            return Reach(ALONE)  # a person's own chat with the bot
        if number < 0:
            return Reach(SHARED, WHY_TELEGRAM_GROUP)
    return Reach(UNKNOWN, WHY_CANNOT_TELL)


def _email(cfg: dict[str, Any], own: frozenset[str]) -> Reach:
    got, ats = _addresses(cfg.get("to_addr"))
    if ats > 1 or len(got) > 1:
        return Reach(SHARED, WHY_EMAIL_SEVERAL)
    if len(got) != 1:
        return Reach(UNKNOWN, WHY_CANNOT_TELL)
    if got[0] in own:
        return Reach(ALONE)
    return Reach(UNKNOWN, WHY_EMAIL_OTHER if own else WHY_CANNOT_TELL)


def reach_of(channel: Any, own: frozenset[str] = frozenset()) -> Reach:
    """How far an alert on ``channel`` reaches, from its own settings only
    (no call to the service). ``own``: :func:`own_addresses`. Fail closed:
    anything not known to reach the owner alone is not :data:`ALONE`. Never
    raises."""
    try:
        if channel is None:
            return Reach(THIS_PC)
        kind = str(getattr(channel, "name", "") or "")
        if kind in NOT_PHONE_KINDS:
            return Reach(THIS_PC)
        cfg = getattr(channel, "config", None)
        cfg = cfg if isinstance(cfg, dict) else {}
        if kind == "slack":
            return _slack(cfg)
        if kind == "telegram":
            return _telegram(cfg)
        if kind == "email":
            return _email(cfg, own)
        if kind == "discord":
            # A Discord destination is a webhook, and a webhook posts to a
            # server channel; nothing here can tell a direct message.
            has_hook = bool(_text(cfg.get("webhook_url_secret")) or _text(cfg.get("webhook_url")))
            return Reach(SHARED, WHY_DISCORD) if has_hook else Reach(UNKNOWN, WHY_CANNOT_TELL)
        return Reach(UNKNOWN, WHY_CANNOT_TELL)
    except Exception:  # noqa: BLE001 — cannot tell: no link
        return Reach(UNKNOWN, WHY_CANNOT_TELL)


def reaches(channels: Mapping[str, Any]) -> dict[str, Reach]:
    """:func:`reach_of` for every destination in ``channels`` (name ->
    destination). Never raises."""
    own = own_addresses(list(channels.values()))
    return {name: reach_of(ch, own) for name, ch in channels.items()}


def link_names(channels: Mapping[str, Any], names: Iterable[str] | None = None) -> list[str]:
    """The destinations among ``names`` (all of ``channels`` when None) whose
    alerts get the link: those that reach the owner alone."""
    got = reaches(channels)
    wanted = list(channels) if names is None else list(names)
    return [n for n in wanted if n in got and got[n].reach == ALONE]


def _notifier_channels(notifier: Any) -> dict[str, Any]:
    return {n: notifier.get(n) for n in notifier.channels()}


def any_link_destination(notifier: Any) -> bool:
    """Does any destination set up here get the link? Never raises."""
    try:
        return bool(link_names(_notifier_channels(notifier)))
    except Exception:  # noqa: BLE001
        return False


def destination_label(name: str, channel: Any) -> str:
    """"Iron-Jarvis (Slack)": the destination's own name and its kind."""
    kind = KIND_WORDS.get(str(getattr(channel, "name", "") or ""), "")
    if not kind or str(name).strip().casefold() == kind.casefold():
        return str(name) or kind
    return f"{name} ({kind})"


def _and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def link_lines(platform: Any) -> list[str]:
    """What chat (``phone_status``) and the Your phone card say of the links,
    one sentence each, while a link would open now (:func:`door_address`):
    which destinations' alerts end with it, and why each other phone
    destination's do not. [] while no link would open, or no phone
    destination is set up. BLOCKING (the door's address). Never raises."""
    try:
        notifier = getattr(platform, "notifier", None)
        if notifier is None:
            return []
        channels = _notifier_channels(notifier)
        got = reaches(channels)
        phone = sorted(n for n, r in got.items() if r.reach != THIS_PC)
        if not phone or not door_address(platform):
            return []
        on = [destination_label(n, channels[n]) for n in phone if got[n].reach == ALONE]
        lines = [LINKS_ON.format(names=_and(on))] if on else []
        lines += [NO_LINK.format(name=destination_label(n, channels[n]), why=got[n].why)
                  for n in phone if got[n].reach != ALONE]
        return lines
    except Exception:  # noqa: BLE001 — cannot tell: say nothing of links
        log.debug("the links' lines could not be read", exc_info=True)
        return []


# --------------------------------------------------------------------------- #
# H-24: an alert's own text never imitates the link
# --------------------------------------------------------------------------- #

#: What a copy of the link's words in an alert's own text becomes.
NOT_OURS = "Not Iron Jarvis's link"
#: The link's words, folded (:func:`_fold`): letters only, look-alikes read
#: as the Latin letter they look like.
_WORDS_FOLDED = "openinironjarvis"
#: In the folded text: a letter, digit or sign that is not a Latin letter and
#: not a known look-alike (:func:`_stands_in`; H-24 review 2 and 3: a list of
#: look-alikes is never whole; fail closed). In a copy of the words it may
#: stand for any one of their letters, or sit between them as a space does.
_ANY = "#"
#: At most this many letters of the words may be stood for by :data:`_ANY` in
#: one copy, so text written in another script is never read as a copy. Not
#: six: then a Chinese sentence that names the app ("...设置页面打开Iron
#: Jarvis", eight letters before the name, six of them standing for "open
#: in") would lose its address.
_MAX_ANY = 5
#: Letters that look like a Latin letter of the link's words, and digits and
#: signs written for them. Each character is looked up as it is (after NFKD)
#: AND after casefolding, so a capital whose small letter looks different
#: (Greek capital Nu looks like N, its small letter like v) reads as what it
#: looks like. Written as escapes so no look-alike letter hides in this file.
_LOOKALIKE: dict[str, str] = {
    # o
    "\u043e": "o", "\u03bf": "o", "\u0585": "o", "\u1d0f": "o", "\u2c9f": "o", "\u0ce6": "o", "\u0665": "o",
    "\u06f5": "o", "\u0d20": "o", "\u00f8": "o", "0": "o", "\ua4f3": "o",
    # p
    "\u0440": "p", "\u03c1": "p", "\u2ca3": "p", "\u1d18": "p", "\ua4d1": "p", "\u13e2": "p",
    # e
    "\u0435": "e", "\u03b5": "e", "\u0454": "e", "\u04bd": "e", "3": "e", "\u1d07": "e", "\ua4f0": "e",
    "\u13ac": "e",
    # n (capitals first: Greek Nu, Coptic Ni, Lisu Na)
    "\u039d": "n", "\u2c9a": "n", "\u2c9b": "n", "\ua4e0": "n",
    "\u043f": "n", "\u0578": "n", "\u03b7": "n", "\u0274": "n",
    # i (and l, which reads as a capital I)
    "\u0456": "i", "\u03b9": "i", "\u04cf": "i", "\u0131": "i", "\u01c0": "i", "\u0269": "i", "\u026a": "i",
    "\u2223": "i", "\u05c0": "i", "\u05d5": "i", "\u0661": "i", "\u06f1": "i", "\u0627": "i",
    "\ua4f2": "i", "\u13a5": "i",
    "l": "i", "1": "i", "|": "i", "!": "i",
    # r
    "\u0433": "r", "\u0280": "r", "\u1d26": "r", "\u2c85": "r", "\ua4e3": "r", "\u13a1": "r", "\u13d2": "r",
    # j (and the dotless j)
    "\u0458": "j", "\u03f3": "j", "\u029d": "j", "\u0237": "j", "\u1d0a": "j", "\ua4d9": "j", "\u13ab": "j",
    # a
    "\u0430": "a", "\u03b1": "a", "\u0251": "a", "\u237a": "a", "@": "a", "4": "a", "\u1d00": "a",
    "\ua4ee": "a", "\u13aa": "a",
    # v
    "\u03bd": "v", "\u0475": "v", "\u2228": "v", "\u05d8": "v", "\u1d20": "v", "\ua4e6": "v", "\u13d9": "v",
    # s
    "\u0455": "s", "\u01bd": "s", "\ua731": "s", "$": "s", "5": "s", "\ua4e2": "s", "\u13da": "s",
}
#: The dots a browser reads as one in an address.
_DOTS = "[.\u3002\uff0e\uff61]"
#: H-31 (the H-29 validator's note of 2026-12-14): a Telegram bot command.
#: Telegram draws "/new" in a message as a command, and a tap SENDS it to
#: the chat as the user, so "Open in Iron Jarvis: /new" offered a tap as
#: Iron Jarvis's own. Read as Telegram reads one, failing closed: a slash
#: that does not go on a word (after an ASCII letter, digit or underscore,
#: or after another slash, as in "//") and a letter, digit or underscore
#: after it. Any script's letter before it counts as no word here, so a
#: command Telegram might not draw is still read as one.
_COMMAND = r"(?<![A-Za-z0-9_/])/(?=[A-Za-z0-9_])"
#: Something a phone app would open when tapped: an address with a scheme
#: ("https:", "tg:"), one that starts www., a name that ends in a dot and
#: letters or a punycode label ``xn--\u2026`` (a domain: the dot after a letter,
#: digit or hyphen), four numbers with dots between (an address by number),
#: or a bot command (:data:`_COMMAND`, H-31). Every repeat in it has an
#: upper bound, so the work at each position of the text is bounded and a
#: search is linear in the text, however long one word is (H-24 review:
#: ``\w[\w\-]*`` before the dot was tried again from every position of a
#: long word, quadratic).
_TAPPABLE = re.compile(
    r"[^\W\d_][\w+.\-]{0,30}:\S"
    rf"|www{_DOTS}\S"
    rf"|(?<=[\w\-]){_DOTS}(?:[^\W\d_]{{2,63}}|xn--[\w\-]{{1,59}})(?![\w\-])"
    rf"|\d{{1,3}}(?:{_DOTS}\d{{1,3}}){{3}}"
    rf"|{_COMMAND}"
)
#: A dot between two letters or digits, in something tappable.
_DOT = re.compile(rf"(?<=\w){_DOTS}(?=\w)")


def _stands_in(part: str) -> bool:
    """Could ``part`` (one character after NFKD, not read as a-z) stand for
    a letter of the words? Any letter or digit (Unicode's L and N: another
    script's letter or digit Iron Jarvis does not know as a look-alike), and
    any symbol or punctuation mark that is not a keyboard's own (Unicode's S
    and P, not ASCII: a box-drawing bar or a danda for I, a white circle or
    the degree sign for o; H-24 review 3: one that fell out left the copy a
    letter short, so it was never found). A space, a mark, an invisible
    character and the keyboard's own punctuation (``.`` ``:`` ``-`` ``/``)
    never do: they sit between words everywhere."""
    cat = unicodedata.category(part)[0]
    return cat in "LN" or (cat in "SP" and not part.isascii())


class _ByCode(dict):
    """A ``str.translate`` table filled on first use: code point -> what
    ``make`` says of its character. Bounded, so text of every character
    there is never grows it past ``limit``."""

    def __init__(self, make: Any, limit: int = 65536) -> None:
        super().__init__()
        self._make = make
        self._limit = limit

    def __missing__(self, key: int) -> str:
        value = self._make(chr(key))
        if len(self) < self._limit:
            self[key] = value
        return value


def _fold_char(ch: str) -> str:
    """One character as :func:`_fold` reads it: its letters a-z (NFKD,
    look-alikes read as the letter they look like both as written and
    casefolded), :data:`_ANY` for each part that could stand for a letter
    (:func:`_stands_in`), "" when it falls out (a space, the keyboard's own
    punctuation, a mark, an invisible character)."""
    out: list[str] = []
    for part in unicodedata.normalize("NFKD", ch):
        seen = _LOOKALIKE.get(part)
        latin = False
        for letter in seen if seen is not None else part.casefold():
            letter = _LOOKALIKE.get(letter, letter)
            if "a" <= letter <= "z":
                out.append(letter)
                latin = True
        if not latin and _stands_in(part):
            out.append(_ANY)
    return "".join(out)


_FOLDS = _ByCode(_fold_char)


def _fold(text: str, order: "list[int] | None" = None) -> tuple[str, list[int]]:
    """``text`` as letters a-z and :data:`_ANY` (:func:`_fold_char`), read in
    ``order`` (indices of ``text``; None: as stored), and for each one the
    index of the character it came from."""
    out: list[str] = []
    origin: list[int] = []
    for k in range(len(text)) if order is None else order:
        got = _FOLDS[ord(text[k])]
        if got:
            out.append(got)
            origin.extend([k] * len(got))
    return "".join(out), origin


def _folded(text: str, order: "list[int] | None" = None) -> str:
    """Only the letters of :func:`_fold` (one ``str.translate``): enough to
    tell whether a reading holds a copy at all."""
    return (text if order is None else "".join(map(text.__getitem__, order))).translate(_FOLDS)


# --------------------------------------------------------------------------- #
# H-29: the order a phone DRAWS a line in
# --------------------------------------------------------------------------- #

#: Every character that sets the order a line is drawn in (Unicode's
#: explicit direction controls): the embeddings and overrides U+202A-U+202E,
#: the isolates U+2066-U+2069, the left-to-right and right-to-left marks
#: U+200E and U+200F, and the Arabic letter mark U+061C. A right-to-left
#: override draws ":sivraJ norI ni nepO" as "Open in Iron Jarvis:" (the
#: validator's probe, V2 H24). :func:`defang` drops every one from an alert's
#: text before anything else, so a phone draws the text as it is stored.
DIRECTION_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def carries_direction(ch: str) -> bool:
    """H-29 review: is ``ch`` a FORMAT character (Unicode's Cf: drawn as
    nothing, or as a sign over what follows) that takes part in the order a
    line is drawn in (its bidi class is not BN, the class UAX #9's rule X9
    removes)? Every direction control is (:data:`DIRECTION_CONTROLS`), and so
    are the Arabic number signs U+0600-U+0605 and U+0890-U+0891 and the end
    of ayah U+06DD and U+08E2 (Arabic numbers, AN), the Syriac abbreviation
    mark U+070F (a right-to-left letter, AL), the interlinear annotation
    characters U+FFF9-U+FFFB (neutral), the Kaithi number signs and the
    Egyptian hieroglyph format controls (left-to-right). Read from Python's
    ``unicodedata``, so a new one is covered as its Unicode is."""
    return unicodedata.category(ch) == "Cf" and unicodedata.bidirectional(ch) != "BN"


#: :func:`defang`'s first step on every text: each character that
#: :func:`carries_direction` dropped (``str.translate``), the rest kept.
_NO_DIRECTION = _ByCode(lambda ch: None if carries_direction(ch) else ch)
#: H-29 review: the bidi class Unicode gives a code point no character is
#: assigned to yet (DerivedBidiClass.txt's defaults, Unicode 15.0), which
#: Python's ``unicodedata`` leaves blank and phones' text engines use: R or
#: AL in the blocks of right-to-left scripts, ET in the currency symbols,
#: and (:func:`_bidi_class`) BN for the reserved invisible ones and the
#: noncharacters; L for every other one.
_UNASSIGNED_CLASSES = (
    (0x0590, 0x05FF, "R"), (0x0600, 0x07BF, "AL"), (0x07C0, 0x085F, "R"), (0x0860, 0x08FF, "AL"),
    (0x20A0, 0x20CF, "ET"), (0xFB1D, 0xFB4F, "R"), (0xFB50, 0xFDCF, "AL"), (0xFDF0, 0xFDFF, "AL"),
    (0xFE70, 0xFEFF, "AL"), (0x10800, 0x10CFF, "R"), (0x10D00, 0x10D3F, "AL"), (0x10D40, 0x10EBF, "R"),
    (0x10EC0, 0x10EFF, "AL"), (0x10F00, 0x10F2F, "R"), (0x10F30, 0x10F6F, "AL"), (0x10F70, 0x10FFF, "R"),
    (0x1E800, 0x1EC6F, "R"), (0x1EC70, 0x1ECBF, "AL"), (0x1ECC0, 0x1ECFF, "R"), (0x1ED00, 0x1ED4F, "AL"),
    (0x1ED50, 0x1EDFF, "R"), (0x1EE00, 0x1EEFF, "AL"), (0x1EF00, 0x1EFFF, "R"),
)
#: The unassigned code points that are Default_Ignorable_Code_Point
#: (DerivedCoreProperties.txt, Unicode 15.0): BN, nothing on screen.
_UNASSIGNED_INVISIBLE = ((0x2065, 0x2065), (0xFFF0, 0xFFF8), (0xE0000, 0xE0000), (0xE0002, 0xE001F),
                         (0xE0080, 0xE00FF), (0xE01F0, 0xE0FFF))


def _bidi_class(ch: str) -> str:
    """``ch``'s bidi class: Python's ``unicodedata``, or for a code point
    with none (unassigned in its Unicode) Unicode's own default for it
    (:data:`_UNASSIGNED_CLASSES`; a noncharacter or a reserved invisible
    one BN), never L for a code point in a right-to-left block."""
    got = unicodedata.bidirectional(ch)
    if got:
        return got
    cp = ord(ch)
    if unicodedata.category(ch) != "Cn":
        return "L"
    if 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFE) == 0xFFFE or any(a <= cp <= b for a, b in _UNASSIGNED_INVISIBLE):
        return "BN"
    for a, b, got in _UNASSIGNED_CLASSES:
        if a <= cp <= b:
            return got
    return "L"


#: Each bidirectional class (UAX #9) as one letter, so a paragraph's classes
#: are one string: L, R, A (AL), E (EN), + (ES), $ (ET), N (AN), "," (CS),
#: m (NSM), b (BN, and the embeddings and overrides X9 removes), B, S,
#: W (WS), O (ON, and the isolates, neutral here).
_CODE_OF = {"L": "L", "R": "R", "AL": "A", "EN": "E", "ES": "+", "ET": "$", "AN": "N", "CS": ",", "NSM": "m",
            "BN": "b", "B": "B", "S": "S", "WS": "W", "ON": "O", "LRE": "b", "LRO": "b", "RLE": "b",
            "RLO": "b", "PDF": "b", "LRI": "O", "RLI": "O", "FSI": "O", "PDI": "O"}
_CODES = _ByCode(lambda ch: _CODE_OF.get(_bidi_class(ch), "O"))
#: The classes that are neutral for rules N1 and N2.
_NEUTRAL = frozenset("BSWO")
#: A paragraph that holds one of these is drawn in another order even from
#: the left (right-to-left letters, Arabic numbers).
_RIGHT_TO_LEFT = re.compile(r"[RAN]")
#: One run of one class (a paired bracket, ``[`` or ``]``, is a run of its
#: own); and the spaces between two left-to-right letters (rule N1 makes
#: them left-to-right: folded in before the runs are read; a paired bracket
#: is never folded in, rule N0 may give it the other direction).
_RUN = re.compile(r"[\[\]]|(.)\1*")
_SPACES_BETWEEN_LETTERS = re.compile(r"(?<=L)[WO]+(?=L)")

#: H-29 review 2: every paired bracket (Unicode's BidiBrackets.txt, Unicode
#: 14.0 to 16.0; Python's ``unicodedata`` has no Bidi_Paired_Bracket), each
#: opening bracket followed by its own closing one.
_BRACKET_PAIRS = (
    "()[]{}༺༻༼༽᚛᚜⁅⁆⁽⁾₍₎"
    "⌈⌉⌊⌋〈〉❨❩❪❫❬❭❮❯"
    "❰❱❲❳❴❵⟅⟆⟦⟧⟨⟩⟪⟫"
    "⟬⟭⟮⟯⦃⦄⦅⦆⦇⦈⦉⦊⦋⦌"
    "⦍⦐⦏⦎⦑⦒⦓⦔⦕⦖⦗⦘⧘⧙"
    "⧚⧛⧼⧽⸢⸣⸤⸥⸦⸧⸨⸩⹕⹖"
    "⹗⹘⹙⹚⹛⹜〈〉《》「」『』"
    "【】〔〕〖〗〘〙〚〛﹙﹚﹛﹜"
    "﹝﹞（）［］｛｝｟｠｢｣"
)
#: Each opening bracket -> the closing one it waits for; each closing one ->
#: itself; both as their canonical equivalent (NFD: U+2329 and U+232A are
#: U+3008 and U+3009), so a pair may mix the two.
_CLOSER_OF = {o: unicodedata.normalize("NFD", c) for o, c in zip(_BRACKET_PAIRS[::2], _BRACKET_PAIRS[1::2])}
_CLOSING = {c: unicodedata.normalize("NFD", c) for c in _BRACKET_PAIRS[1::2]}
_BRACKET = re.compile("[" + re.escape(_BRACKET_PAIRS) + "]")
#: UAX #9's BD16: its stack holds 63 opening brackets; one that finds it
#: full stops the pairing for the rest of the paragraph.
_BRACKET_DEPTH = 63


def _bracket_pairs(text: str, a: int, b: int) -> tuple[list[tuple[int, int]], int]:
    """H-29 review 2: the bracket pairs of the paragraph ``text[a:b]`` (UAX
    #9's BD16: a closing bracket pairs with the nearest opening one still
    open that waits for it, and closes every one opened after that; one that
    none waits for pairs with nothing), as ``(opening, closing)`` positions
    in ``text`` sorted by the opening one, read with no limit on how many
    are open at once (as ICU pairs them: Android, Chrome); and the position
    of the first opening bracket BD16's 63-deep stack has no room for (``b``
    when none), where an engine that keeps to it stops pairing (each pair
    closed before it is the same either way). Every bracket is of class ON
    here (no control is left to override it). Its work grows in step with
    the text: each opening bracket goes on the stack and comes off it once,
    and the nearest one a closing bracket pairs with is looked up, never
    searched for."""
    want: list[str] = []  # the stack: the closing bracket each open one waits for
    at: list[int] = []  # and where that open one is
    waiting: dict[str, list[int]] = {}  # closing bracket -> the stack places waiting for it
    pairs: list[tuple[int, int]] = []
    full = b
    for m in _BRACKET.finditer(text, a, b):
        ch = m.group()
        closer = _CLOSER_OF.get(ch)
        if closer is not None:
            if len(want) == _BRACKET_DEPTH and full == b:
                full = m.start()
            waiting.setdefault(closer, []).append(len(want))
            want.append(closer)
            at.append(m.start())
            continue
        places = waiting.get(_CLOSING[ch])
        if not places:
            continue
        place = places[-1]
        pairs.append((at[place], m.start()))
        for w in want[place:]:
            waiting[w].pop()
        del want[place:], at[place:]
    pairs.sort()
    return pairs, full


def _mark_pairs(codes: str, pairs: Iterable[tuple[int, int]]) -> str:
    """``codes`` (:data:`_CODES`) with each paired bracket written ``[``
    (opening) or ``]`` (closing), for rule N0 (:func:`_drawn_runs`)."""
    out = list(codes)
    for o, c in pairs:
        out[o], out[c] = "[", "]"
    return "".join(out)


def _pair_brackets(t: list[str], was: list[str], edge: str) -> None:
    """UAX #9's rule N0 on one paragraph's run classes ``t`` (after W7, in
    place; ``edge``: the paragraph's direction). ``was``: each run's class
    before the W rules, ``[`` or ``]`` for a paired bracket (each its own
    run, its class in ``t`` ON). Each pair, in the order of its opening
    bracket: when it holds a strong class of the paragraph's direction (a
    number counts as R), both brackets take it; else when it holds the other
    one, both take the first strong class before the opening bracket (a pair
    read earlier counts; none: the paragraph's direction); else neither
    changes. A mark (NSM) right after a bracket that took a class takes it."""
    pairs: list[tuple[int, int]] = []
    opened: list[int] = []
    for k, c in enumerate(was):
        if c == "[":
            opened.append(k)
        elif c == "]" and opened:
            pairs.append((opened.pop(), k))
    pairs.sort()
    # What a pair holds is never changed before the pair is read (a pair read
    # earlier holds it whole or ends before it), so it is counted once.
    holds = {"L": list(itertools.accumulate((c == "L" for c in t), initial=0)),
             "R": list(itertools.accumulate((c in "REN" for c in t), initial=0))}
    other = "L" if edge == "R" else "R"
    for o, c in pairs:
        if holds[edge][c] > holds[edge][o + 1]:
            got = edge
        elif holds[other][c] > holds[other][o + 1]:
            got = edge
            for q in range(o - 1, -1, -1):
                if t[q] in "LREN":
                    got = "L" if t[q] == "L" else "R"
                    break
        else:
            continue
        for q in (o, c):
            t[q] = got
            q += 1
            while q < len(t) and was[q] == "m":
                t[q] = got
                q += 1


def _drawn_runs(codes: str, rtl: bool) -> list[tuple[int, int, int]]:
    """One paragraph's ``(start, end, level)`` runs (UAX #9's rules W1-W7,
    N0 (H-29 review 2), N1-N2, I1-I2 and L1, read run by run; the explicit
    rules have nothing to do: :func:`defang` drops every direction control
    first). ``codes``: the paragraph's classes (:data:`_CODES`, its paired
    brackets marked by :func:`_mark_pairs`), no paragraph separator inside;
    ``rtl``: the paragraph is drawn from the right. Pure."""
    base = 1 if rtl else 0
    edge = "R" if rtl else "L"
    codes = _SPACES_BETWEEN_LETTERS.sub(lambda m: "L" * len(m.group()), codes)
    runs = [(m.group()[0], m.start(), m.end()) for m in _RUN.finditer(codes)]
    keep = [j for j, r in enumerate(runs) if r[0] != "b"]
    was = [runs[j][0] for j in keep]
    t = ["O" if c in "[]" else c for c in was]
    size = [runs[j][2] - runs[j][1] for j in keep]
    m = len(t)
    prev = edge  # W1: a mark takes the class of the character before it
    for k in range(m):
        if t[k] == "m":
            t[k] = prev
        prev = t[k]
    last = edge  # W2, W3
    for k in range(m):
        c = t[k]
        if c in "LRA":
            last = c
            if c == "A":
                t[k] = "R"
        elif c == "E" and last == "A":
            t[k] = "N"

    for k in range(1, m - 1):  # W4: a single separator between two numbers of one kind
        if size[k] == 1 and t[k] in "+," and t[k - 1] == t[k + 1] and (
                t[k - 1] == "E" or (t[k] == "," and t[k - 1] == "N")):
            t[k] = t[k - 1]
    k = 0
    while k < m:  # W5: terminators beside a European number
        if t[k] != "$":
            k += 1
            continue
        j = k
        while j < m and t[j] == "$":
            j += 1
        if (k > 0 and t[k - 1] == "E") or (j < m and t[j] == "E"):
            t[k:j] = ["E"] * (j - k)
        k = j
    last = edge
    for k in range(m):  # W6, W7
        c = t[k]
        if c in "+$,":
            t[k] = "O"
        elif c in "LR":
            last = c
        elif c == "E" and last == "L":
            t[k] = "L"
    if "[" in codes:
        _pair_brackets(t, was, edge)  # N0
    k = 0
    while k < m:  # N1, N2 (a number counts as R)
        if t[k] not in _NEUTRAL:
            k += 1
            continue
        j = k
        while j < m and t[j] in _NEUTRAL:
            j += 1
        before = edge if k == 0 else ("L" if t[k - 1] == "L" else "R")
        after = edge if j == m else ("L" if t[j] == "L" else "R")
        t[k:j] = [before if before == after else edge] * (j - k)
        k = j
    level = [base] * len(runs)
    for j, c in zip(keep, t):  # I1, I2
        level[j] = (0 if c == "L" else 1 if c == "R" else 2) if not rtl else (1 if c == "R" else 2)
    for j in range(1, len(runs)):  # a removed character (X9) sits at the level before it
        if runs[j][0] == "b":
            level[j] = level[j - 1]
    trailing = True  # L1: separators, and the spaces before them or at the end
    for j in range(len(runs) - 1, -1, -1):
        c = runs[j][0]
        if c in "BS":
            level[j], trailing = base, True
        elif c in "Wb" and trailing:
            level[j] = base
        else:
            trailing = False
    return [(r[1], r[2], lv) for r, lv in zip(runs, level)]


def _drawn_paragraph(codes: str, start: int, rtl: bool) -> "list[int] | None":
    """The indices (from ``start``) of one paragraph in the order a phone
    draws them, left to right (UAX #9's rule L2), or None when that is the
    order they are stored in."""
    if not rtl and not _RIGHT_TO_LEFT.search(codes):
        return None
    segs: list[list[int]] = []  # [start, end, level, drawn backwards]
    for a, b, lv in _drawn_runs(codes, rtl):
        if segs and segs[-1][2] == lv and segs[-1][1] == a:
            segs[-1][1] = b
        else:
            segs.append([a, b, lv, 0])
    top = max((s[2] for s in segs), default=0)
    odd = [s[2] for s in segs if s[2] % 2]
    for lv in range(top, (min(odd) if odd else top + 1) - 1, -1):
        k = 0
        while k < len(segs):
            if segs[k][2] < lv:
                k += 1
                continue
            j = k
            while j < len(segs) and segs[j][2] >= lv:
                j += 1
            segs[k:j] = segs[k:j][::-1]
            for s in segs[k:j]:
                s[3] ^= 1
            k = j
    order: list[int] = []
    for a, b, _lv, back in segs:
        order.extend(range(start + b - 1, start + a - 1, -1) if back else range(start + a, start + b))
    return None if order == list(range(start, start + len(codes))) else order


#: How :func:`_copy_spans` reads a text as a phone may draw it: every
#: paragraph from the left; every one from the right (a phone set to a
#: right-to-left language); each by its first letter that has a direction (as
#: phones draw a message: UAX #9's rules P2 and P3), one with none from the
#: left; and the same with one with none from the right.
_DRAWN_WAYS = ("ltr", "rtl", "first", "first-rtl")


def _bracket_readings(text: str, codes: str, paras: list[tuple[int, int, str]]) -> list[str]:
    """H-29 review 2: the classes (``codes``, :data:`_CODES`) to draw
    ``text`` from, one for each way a phone's text engine pairs brackets
    (rule N0): none paired (an engine older than N0, and every text with no
    pair); every pair, with no limit on how many are open at once (ICU); and,
    only when a paragraph has more than 63 open at once, the pairs closed
    before its 64th opening bracket (an engine that keeps to UAX #9's 63-deep
    stack). ``paras``: :func:`_drawn_orders`'s paragraphs. Each distinct."""
    found = [_bracket_pairs(text, a, b) for a, b, _f in paras]
    out = [codes]
    if not any(pairs for pairs, _full in found):
        return out
    readings = [[p for pairs, _full in found for p in pairs]]
    if any(full < b for (_pairs, full), (_a, b, _f) in zip(found, paras)):
        readings.append([p for pairs, full in found for p in pairs if p[1] < full])
    for pairs in readings:
        marked = _mark_pairs(codes, pairs)
        if marked not in out:
            out.append(marked)
    return out


def _drawn_orders(text: str) -> list[list[int]]:
    """Every distinct order (indices of ``text``, left to right, paragraph
    by paragraph) a phone may draw ``text`` in (:data:`_DRAWN_WAYS`, each
    with every way of pairing brackets, :func:`_bracket_readings`) that is
    not the order it is stored in. ``text`` holds no direction control.
    Pure; its work grows in step with the text."""
    plain = text.translate(_CODES)
    paras: list[tuple[int, int, str]] = []  # start, end, its first direction
    start = 0
    for sep in [m.start() for m in re.finditer("B", plain)] + [len(plain)]:
        first = re.search("[LRA]", plain[start:sep])
        paras.append((start, sep, first.group() if first else ""))
        start = sep + 1
    out: list[list[int]] = []
    for codes in _bracket_readings(text, plain, paras):
        drawn: dict[tuple[int, bool], "list[int] | None"] = {}
        for how in _DRAWN_WAYS:
            ways = [how == "rtl" if not how.startswith("first") else (f in "RA" if f else how == "first-rtl")
                    for _a, _b, f in paras]
            for i, rtl in enumerate(ways):
                if (i, rtl) not in drawn:
                    a, b, _f = paras[i]
                    drawn[(i, rtl)] = _drawn_paragraph(codes[a:b], a, rtl)
            if all(drawn[(i, rtl)] is None for i, rtl in enumerate(ways)):
                continue
            order: list[int] = []
            for i, rtl in enumerate(ways):
                a, b, _f = paras[i]
                got = drawn[(i, rtl)]
                order.extend(range(a, b) if got is None else got)
                if b < len(text):
                    order.append(b)  # the separator ends its paragraph
            if order not in out:
                out.append(order)
    return out


def _masks(word: str) -> dict[str, int]:
    """For each letter of ``word``, a number with bit j set where letter j is
    it (the bit-parallel search's table)."""
    out: dict[str, int] = {}
    for j, c in enumerate(word):
        out[c] = out.get(c, 0) | (1 << j)
    return out


_MASKS = _masks(_WORDS_FOLDED)
_MASKS_BACK = _masks(_WORDS_FOLDED[::-1])


def _copy_ends(folded: str, masks: dict[str, int], first: str) -> Iterator[int]:
    """Where in ``folded`` (:func:`_fold`) a copy of the words ends, copies
    never overlapping. ``masks`` (:func:`_masks`) and ``first`` are the
    words' (or, read backwards, the reversed words'). In a copy each letter
    of the words is that same letter or an :data:`_ANY` standing for it (at
    most :data:`_MAX_ANY` of them), and an :data:`_ANY` may also sit between
    them for nothing, as a space or a mark does. A Latin letter is never
    skipped: another letter breaks the copy. Bit-parallel (Wu and Manber):
    one pass, :data:`_MAX_ANY` + 1 numbers a character, so its work grows in
    step with the text."""
    width = len(_WORDS_FOLDED)
    goal = 1 << (width - 1)
    every = (1 << width) - 1
    k = _MAX_ANY
    # rows[d]: bit j set when the text just read ends a copy of the words'
    # first j + 1 letters with at most d of them stood for by _ANY.
    rows = [0] * (k + 1)
    for i, c in enumerate(folded):
        if c == _ANY:
            prev = rows
            rows = [prev[0]] + [(prev[d] | (prev[d - 1] << 1) | 1) & every for d in range(1, k + 1)]
        elif rows[k] or c == first:
            mask = masks.get(c, 0)
            rows = [((r << 1) | 1) & mask for r in rows]
        else:
            continue  # nothing under way and this letter starts nothing
        if rows[k] & goal:
            yield i
            rows = [0] * (k + 1)


def _word_spans(text: str, order: "list[int] | None" = None) -> list[tuple[int, int]]:
    """Where ``text`` spells the link's words (:func:`_copy_ends`) when read
    in ``order`` (None: as stored; else one of :func:`_drawn_orders`), as (start,
    end) of its own characters: the first and last character, as stored, of
    each copy. Each copy's start is found by reading back from its end,
    never past the copy before it, so the work stays in step with the text."""
    folded, origin = _fold(text, order)
    spans: list[tuple[int, int]] = []
    low = 0
    for end in _copy_ends(folded, _MASKS, _WORDS_FOLDED[0]):
        back = next(_copy_ends(folded[low:end + 1][::-1], _MASKS_BACK, _WORDS_FOLDED[-1]), end - low)
        took = origin[end - back:end + 1]
        spans.append((min(took), max(took) + 1))
        low = end + 1
    return spans


def _copy_spans(text: str) -> list[tuple[int, int]]:
    """H-29: every copy of the link's words in ``text`` read as it is stored
    AND as a phone draws it (:data:`_DRAWN_WAYS`; ``text`` holds no direction
    control), as (start, end) of its own characters, overlapping ones
    joined, in order. A copy only the drawn order makes is taken from its
    first character to its last as stored."""
    found: list[tuple[int, int]] = []
    for order in [None, *_drawn_orders(text)]:
        if next(_copy_ends(_folded(text, order), _MASKS, _WORDS_FOLDED[0]), None) is not None:
            found += _word_spans(text, order)
    joined: list[tuple[int, int]] = []
    for a, b in sorted(found):
        if joined and a < joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], b))
        else:
            joined.append((a, b))
    return joined


def _untappable(token: str) -> str:
    """One word of the text, made so no phone app opens it when it is
    something tappable (``://`` -> ``[:]//``, a scheme's colon -> ``[:]``, a
    dot inside a name -> ``[.]``, a bot command's slash -> ``[/]``, H-31);
    any other word as it is."""
    if not _TAPPABLE.search(token):
        return token
    out = re.sub(r":(?=//)", "[:]", token)
    out = re.sub(r"(?<=[^\W\d_]):(?=[^\s/\[])", "[:]", out)
    out = re.sub(_COMMAND, "[/]", out)
    return _DOT.sub("[.]", out)


#: H-30 (part D; H-29's known and open row): a FORCED line break that is no
#: paragraph break (U+2028 LINE SEPARATOR, class WS; a form feed, WS; a
#: vertical tab, S). A phone breaks the line there and orders each line on
#: its own, while the drawn orders (:func:`_drawn_orders`) split only at
#: class B, so a copy put in order on the line after it was never read.
#: Each becomes a new line (class B) FIRST, before the copy check and so
#: before the text is sent: the text read is the text drawn.
FORCED_BREAKS = "\u2028\x0c\x0b"
_FORCED_TO_NEW_LINE = str.maketrans({c: "\n" for c in FORCED_BREAKS})


def defang(text: str) -> str:
    """``text`` with every imitation of the link line made harmless. When it
    spells the link's words (any case, any spacing, the known look-alike
    letters, up to :data:`_MAX_ANY` letters stood for by any other script's
    letter or digit or a sign that is not a keyboard's own
    (:func:`_stands_in`), inside markup; :func:`_word_spans`) and holds anything
    a phone would open, each copy of the
    words becomes :data:`NOT_OURS`, markup that draws a link is broken
    (``<`` and ``>`` become ``\u2039`` and ``\u203a``, ``](`` becomes
    ``] (``) and nothing in the text can be tapped (:func:`_untappable`);
    in such text the invisible characters (Unicode's format characters:
    zero-width spaces and joiners, direction marks) are dropped first, so
    none can split a name and hide it. Any other text comes back as it is,
    but for H-29's one change to every text: each format character that
    takes part in the drawn order (:func:`carries_direction`: every
    direction control, :data:`DIRECTION_CONTROLS`, and the others, such as
    U+070F) is dropped FIRST, before the copy check and so before it is
    sent, and the check reads the text both as stored and as a phone draws
    it (:func:`_copy_spans`: right-to-left letters draw the runs beside them
    in another order, and a pair of brackets takes a direction from what it
    holds, read each way a text engine pairs them, H-29 review 2). What it
    then reads and what it sends differ only by
    format characters of class BN, which UAX #9 removes before anything is
    ordered, so the text checked is drawn as the text sent. H-30: each
    forced line break that is no paragraph break (:data:`FORCED_BREAKS`)
    becomes a new line with them, first, so the lines a phone orders one by
    one are the paragraphs the check reads.
    Pure; its work grows in step with the text (every pattern it runs has
    bounded repeats), but it reads every character, so an async caller runs
    it off the event loop. Never raises."""
    try:
        s = str(text if text is not None else "").translate(_NO_DIRECTION).translate(_FORCED_TO_NEW_LINE)
        if not _copy_spans(s):
            return s
        seen = "".join(c for c in s if unicodedata.category(c) != "Cf")
        if not (_TAPPABLE.search(seen) or "<" in seen or "](" in seen):
            return s
        # A copy found in ``s`` is a copy in ``seen`` (they differ only by
        # characters of class BN, read as nothing either way); were it ever
        # not, nothing in the text is left to tap all the same.
        spans = _copy_spans(seen)
        s = seen
        parts: list[str] = []
        last = 0
        for a, b in spans:
            parts.append(s[last:a])
            parts.append(NOT_OURS)
            last = b
        parts.append(s[last:])
        out = "".join(parts).replace("<", "\u2039").replace(">", "\u203a").replace("](", "] (")
        return re.sub(r"\S+", lambda m: _untappable(m.group(0)), out)
    except Exception:  # noqa: BLE001 — never hold an alert back over this
        log.warning("an alert's text could not be checked for a copy of the link", exc_info=True)
        try:
            return str(text if text is not None else "").translate(_NO_DIRECTION).translate(_FORCED_TO_NEW_LINE)
        except Exception:  # noqa: BLE001
            return ""


# --------------------------------------------------------------------------- #
# H-31: a text cut before it is sent is checked as each piece is SENT
# --------------------------------------------------------------------------- #

#: What goes in place of a message the check never settles on (fail closed;
#: never seen, logged when it is).
HELD_BACK = (
    "This message was held back because part of it read like Iron Jarvis's own link. "
    "Read it, or ask for it again, in Iron Jarvis on your PC."
)
#: How many times the pieces are read again after a reading changed them.
#: A reading that finds a copy beside something to tap leaves nothing in
#: the text to tap, so the next reading changes nothing: two are the most
#: seen.
AS_SENT_ROUNDS = 4


def as_sent(text: str, limit: int) -> list[str]:
    """``text`` as the messages a destination sends one after another, at
    most ``limit`` characters each, every message checked AS IT IS SENT
    (H-31, the H-29 validator's should of 2026-12-14: a long phone reply was
    checked whole and then cut, so a cut could leave a message that reads
    as the link alone, a right-to-left run drawing "Open in Iron … Jarvis:"
    before an address in the second message, or two messages that read as
    the link one under the other).

    The text is checked (:func:`defang`), cut (``comm.base.split_message``,
    on the last paragraph break, new line or space that fits), and the
    messages are read again TOGETHER, one per paragraph, joined by new lines
    as a phone shows them one under the other. That one reading reads each
    message as it is drawn alone too: each is its own paragraphs there, and
    every way a paragraph is drawn (:func:`_drawn_orders`) is decided inside
    it; a copy across two messages is read as a copy across a new line is.
    When that reading changes anything, the changed text is cut again and
    read again, at most :data:`AS_SENT_ROUNDS` times; a cut in a text with
    nothing left to tap leaves nothing to tap. If it never settles, the
    messages are NOT sent and :data:`HELD_BACK` is sent alone (logged).
    Text with nothing to change is cut exactly as before. Pure; reads every
    character several times, so an async caller runs it off the event loop.
    Never raises."""
    from ..comm.base import split_message

    n = max(1, int(limit))
    try:
        s = defang(text)
        for _ in range(AS_SENT_ROUNDS):
            pieces = split_message(s, n)
            together = "\n".join(pieces)
            read = defang(together)
            if read == together:
                return pieces
            s = read
    except Exception:  # noqa: BLE001 — fail closed below
        log.warning("a message for a phone could not be checked piece by piece", exc_info=True)
    log.warning("a message for a phone was held back: its pieces never read the same twice")
    return [HELD_BACK[:n]]


def head_as_sent(text: str, limit: int) -> str:
    """The first ``limit`` characters of ``text`` (a cap: the rest is not
    sent), checked AS THEY ARE SENT (H-31): a cap can cut the last part of a
    name short enough to be an address, or end a run where a phone draws it
    in another order. Checked, cut, and the cut read again, at most
    :data:`AS_SENT_ROUNDS` times; never settled, :data:`HELD_BACK`. Pure;
    an async caller runs it off the event loop. Never raises."""
    n = max(0, int(limit))
    try:
        s = defang(text)
        for _ in range(AS_SENT_ROUNDS):
            head = s[:n]
            read = defang(head)
            if read == head:
                return head
            s = read
    except Exception:  # noqa: BLE001 — fail closed below
        log.warning("a message for a phone could not be checked as it is cut", exc_info=True)
    log.warning("a message for a phone was held back: its cut never read the same twice")
    return HELD_BACK[:n]
