"""Your phone, from chat (next leaps 11-a).

Chat reaches the paired phones two ways, the 41-a pattern (``records_peers``):

* ``phone_status`` (allow, reads only): whether a paired phone may reach this
  PC now (the setting, the door, Tailscale), and each paired phone with when
  and from where it was last used ("is my phone connected?").
* ``phone_switch_off`` (allow: it only narrows, like ``peer_allow_off``):
  switches one paired phone off, or every one, through THE body the card's
  press runs (``routes/phone.switch_off``), so its open sockets close at once
  and its next request is refused. Its Undo lets the phone in again only on a
  PERSON's Undo press on this PC (``perform_undo(pressed=True)``, never from a
  phone): a model's undo is refused in words.

Adding a phone is the card's press (Settings › Connections › Your phone), and
turning "Let a paired phone reach this PC" on asks every time
(``settings/schema``): the reader and the page door say so.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from ..phone import links as _LINKS
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from . import records as R

READER = "phone_status"
WRITER = "phone_switch_off"
#: The record kind this module's Undo serves (``records.restore``).
KIND = "phone"
TIERS: dict[str, str] = {WRITER: "allow"}
ALL_TIERS: dict[str, str] = {READER: "allow", WRITER: "allow"}
ALL = "all"

HREF = "/settings?section=connections-phone"
PLACE = "Settings › Connections › Your phone"
LABEL = "Open Your phone"
NO_PHONES = "No phone is paired with this PC."
NOT_HERE = "Your phone can only be changed while Iron Jarvis's window is running."
ADD_IS_A_PRESS = f"Adding a phone is your own press in {PLACE}, with the code it shows."
PRESS_TO_UNDO = (
    "Letting a switched-off phone in again takes your own press on this PC: press Undo under the change. "
    "Nothing was changed."
)
FROM_PHONE_UNDO = "A switched-off phone is let in again on your PC, not from a phone. Nothing was changed."
#: Next leaps 11-c: the secure address, and the alerts' links.
SECURE_ON = "Phones open it at its secure address, https://{name}."
#: Said only when the card shows that press (``dashboard/lib/yourPhone.
#: canOfferSecure``: the door is open with Tailscale and the tailscale
#: program is on this PC); the shared table is
#: ``dashboard/__tests__/fixtures/secure-offer-11c.json``.
SECURE_OFFER = (
    f"For an https address on your Tailscale network, press Use a secure address in {PLACE}: it asks first, "
    "because your PC's name then appears in public certificate records."
)
#: The record names an address given to the door before its port changed.
SECURE_MOVED = (
    f"The secure address was made for the door's old port, so phones cannot use it now. {PLACE} says what to "
    "press."
)
#: H-24: what is said of the links (``phone/links.LINKS_ON`` and
#: ``phone/links.NO_LINK``, one sentence per destination: which end with
#: the link, and why each other one does not) is ``phone/links.link_lines``,
#: the same lines the Your phone card shows.
LINKS_ON = _LINKS.LINKS_ON
NO_LINK = _LINKS.NO_LINK
SCAN_CHARS = 2000


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def _store(platform: Any) -> Any:
    from ..phone.devices import store_for

    return store_for(platform)


def snap(platform: Any, name: str) -> dict[str, Any] | None:
    """``{"on": [ids of the phones that were on]}`` for ``name`` (a phone's
    id, or "all"), or None when no phone has that id. BLOCKING."""
    phones = _store(platform).list()
    if name == ALL:
        return {"on": [p["id"] for p in phones if p["switched_off_at"] is None]}
    for p in phones:
        if p["id"] == name:
            return {"on": [p["id"]] if p["switched_off_at"] is None else []}
    return None


def restore_kind(platform: Any, name: str, prior: dict[str, Any] | None, desc: dict[str, Any]) -> str:
    """Undo of ``phone_switch_off``: let in again only the phones that change
    switched off, only on a person's Undo press on this PC. BLOCKING."""
    from ..phone.context import from_phone
    from ..phone.devices import PhoneError

    if from_phone():
        raise R.RecordError(FROM_PHONE_UNDO)
    if desc.get("pressed") is not True:
        raise R.RecordError(PRESS_TO_UNDO)
    prior = prior if isinstance(prior, dict) else {}
    try:
        turned = [str(x) for x in json.loads(desc.get("now") or "[]")]
    except (TypeError, ValueError):
        turned = []
    back = [p for p in turned if p in set(prior.get("on") or [])]
    if not back:
        return "undo: no phone to let in again"
    store = _store(platform)
    names: list[str] = []
    for pid in back:
        try:
            names.append(store.switch_on(pid)["name"])
        except PhoneError as exc:
            raise R.RecordError(str(exc)) from None
    return "undo: " + ", ".join(names) + " can open Iron Jarvis again"


def _status(platform: Any) -> dict[str, Any]:
    """The reader's facts. BLOCKING."""
    from ..phone import network as N

    from ..phone import links as L
    from ..phone import secure as S

    cfg = getattr(platform, "config", None)
    door = getattr(platform, "phone_door", None)
    state = door.view() if door is not None else {"running": False, "error": ""}
    running = bool(state.get("running"))
    port = getattr(door, "port", None) if door is not None else None
    on = bool(getattr(cfg, "phone_access", False))
    tailscale = bool(N.tailscale_addresses())
    # 11-c: the secure address (the record only: never a Tailscale call from
    # chat). ``secure_moved``: the record names the door's old port.
    rec = S.recorded(platform) if running and port else None
    secure = str(rec.get("name") or "") if rec and int(rec.get("port") or 0) == int(port or 0) else ""
    moved = bool(rec) and not secure
    # The card offers "Use a secure address" only while the door is open with
    # Tailscale and the tailscale program is on this PC (a look at PATH and a
    # few known places, never a call to Tailscale), so chat names that press
    # only then.
    can_offer = on and running and tailscale and not rec and bool(S.find_program())
    link_lines = L.link_lines(platform)
    return {
        "on": on,
        "running": running,
        "error": state.get("error") or "",
        "tailscale": tailscale,
        "phones": _store(platform).list(),
        "secure_address": secure,
        "secure_moved": moved,
        "secure_offer": can_offer,
        # H-24: alerts carry the link only where Iron Jarvis can tell the
        # destination reaches you alone; these lines say which do and why
        # each other phone destination does not, while a link would open.
        "link_lines": link_lines,
        "alert_links": bool(link_lines) and L.any_link_destination(getattr(platform, "notifier", None)),
    }


def _when(iso: Any) -> str:
    return str(iso or "")[:16].replace("T", " ") or "never"


def _line(p: dict[str, Any]) -> str:
    if p.get("switched_off_at"):
        return f"- {p['name']}: switched off."
    if p.get("idle"):
        return f"- {p['name']}: signed out (not used for 30 days)."
    where = f" from {p['last_address']}" if p.get("last_address") else ""
    # Next leaps 11-b (D-11.2): whether the cards that always ask may be
    # answered on it now (a day after it signed in), and until when.
    cards = (
        f" Cards that always ask can be answered on it until {_when(p.get('cards_until'))} (UTC)."
        if p.get("cards_here") else
        " Cards that always ask wait for this PC: it signed in more than a day ago. To answer them on the phone "
        "again, press Add your phone and type the new code on it."
    )
    return f"- {p['name']}: may open Iron Jarvis; last used {_when(p.get('last_seen_at'))} (UTC){where}.{cards}"


class PhoneStatusTool(Tool):
    name = READER
    description = (
        "Say whether a paired phone can reach Iron Jarvis on this PC now (the setting \"Let a paired phone "
        "reach this PC\", whether it is open now, Tailscale) and list each paired phone with when and from "
        "where it was last used and until when it may answer the cards that always ask (\"is my phone "
        "connected?\"), its secure address when it has one, and whether alerts carry a link to the phone. "
        "Reads only. Adding a phone, and the secure address, are the user's presses in Settings › "
        "Connections › Your phone; phone_switch_off switches one off."
    )
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            st = await asyncio.to_thread(_status, self.platform)
        except Exception:  # noqa: BLE001 — said in words, never a traceback
            return ToolResult(ok=False, error="Your paired phones could not be read just now.", data={"door": HREF})
        if not st["on"]:
            head = "“Let a paired phone reach this PC” is off, so no phone can open Iron Jarvis now."
        elif st["error"]:
            head = st["error"]
        elif not st["tailscale"]:
            head = "It is on, but Tailscale is not running on this PC, so no phone can reach it."
        elif st["running"]:
            head = "A paired phone can reach Iron Jarvis through Tailscale now."
        else:
            head = "It is on; the door for your phone is still opening."
        phones = st["phones"]
        lines = [head, *(_line(p) for p in phones)] if phones else [head, NO_PHONES]
        if st.get("secure_address"):
            lines.append(SECURE_ON.format(name=st["secure_address"]))
        elif st.get("secure_moved"):
            lines.append(SECURE_MOVED)
        elif st.get("secure_offer"):
            lines.append(SECURE_OFFER)
        lines.extend(st.get("link_lines") or [])
        lines.append(ADD_IS_A_PRESS)
        return ToolResult(ok=True, output="\n".join(lines), data={**st, "door": HREF})


class PhoneSwitchOffTool(R._RecordTool):
    name = WRITER
    RECORD = KIND
    description = (
        "Switch a paired phone off: it can no longer open Iron Jarvis, and anything it has open closes now. "
        "`phone`: the phone's name as listed by phone_status, or \"all\" for every paired phone. It only ever "
        "switches phones OFF; adding a phone is the user's press in Settings › Connections › Your phone. The "
        "change has an Undo the user presses on this PC."
    )
    input_schema = {
        "type": "object",
        "properties": {"phone": {"type": "string"}},
        "required": ["phone"],
    }

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("phone") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        typed = self._target(args)
        if typed.casefold() in (ALL, "every", "every phone", "all phones", "all of them"):
            return ALL
        found = _store(self.platform).find(typed)
        return found["id"] if found else ""

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        got = await super().capture_undo(args, ctx)
        if got is None:
            return None
        desc = json.loads(got["pre_inline"])
        desc.pop("pressed", None)  # only perform_undo says a person pressed
        target = desc.get("name")
        prior = desc.get("prior") if isinstance(desc.get("prior"), dict) else {}
        desc["now"] = json.dumps(list(prior.get("on") or []) if target else [])
        return {**got, "pre_inline": json.dumps(desc, default=str)}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from fastapi import HTTPException

        from ..daemon.routes.phone import switch_off

        which = await asyncio.to_thread(self._resolve, args)
        # Sixth review: the store is made and read off the loop (its first
        # making creates the tables).
        phones = await asyncio.to_thread(lambda: _store(self.platform).list())
        if not phones:
            return ToolResult(ok=False, error=NO_PHONES, data={"door": HREF})
        if not which:
            names = ", ".join(p["name"] for p in phones)
            return ToolResult(ok=False, error=f"Say which phone: {names}, or all.", data={"door": HREF})
        targets = [p for p in phones if (which == ALL or p["id"] == which) and p["switched_off_at"] is None]
        if not targets:
            return ToolResult(ok=False, error="That phone is already switched off, so nothing was changed.",
                              data={"door": HREF})
        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NOT_HERE, data={"door": HREF})
        done: list[str] = []
        for p in targets:
            try:
                got = await switch_off(d, p["id"])
            except HTTPException as exc:
                return ToolResult(ok=False, error=str(exc.detail), data={"door": HREF})
            done.append(got["name"])
        label = ", ".join(done)
        return ToolResult(
            ok=True,
            output=f"{label} {'is' if len(done) == 1 else 'are'} switched off: "
                   f"{'it' if len(done) == 1 else 'they'} can no longer open Iron Jarvis. {ADD_IS_A_PRESS}",
            data={
                "record_change": self._card("Switched off", label, "on", "off", f"phone.{which}"),
                "door": HREF,
            },
        )


def phone_tools(platform: Any) -> list[Tool]:
    return [PhoneStatusTool(platform), PhoneSwitchOffTool(platform)]


# --------------------------------------------------------------------------- #
# the words that bring them to a chat reply
# --------------------------------------------------------------------------- #
_PHONE = re.compile(r"\b(?:(?:my|the|your)\s+(?:\w+\s+)?phone|paired\s+phones?|phones?\s+(?:app|access))\b",
                    re.IGNORECASE)
_ABOUT = re.compile(
    r"\b(?:connected|paired|pair(?:ing)?|reach|open|use[ds]?|access|status|signed\s+in|last\s+used"
    r"|(?:switch|turn|cut)(?:ed)?\s+(?:[\w']+\s+){0,3}?off|disconnect|block|revoke|lost|stolen)\b",
    re.IGNORECASE,
)
_OFF = re.compile(
    r"\b(?:(?:switch|turn)(?:ed)?\s+(?:[\w']+\s+){0,3}?off|disconnect|block|revoke"
    r"|cut\s+(?:[\w']+\s+){0,3}?off|lost|stolen|(?:sign|kick|lock|shut)\s+(?:[\w']+\s+){0,2}?out)\b",
    re.IGNORECASE,
)


def tools_for(text: str) -> list[str]:
    """The phone tools a chat message asks for: the reader when it names the
    phone beside reaching or using Iron Jarvis; the writer too when it asks
    to switch a phone off. A question keeps the reader only. Pure; linear."""
    t = str(text or "")[:SCAN_CHARS]
    if not (_PHONE.search(t) and _ABOUT.search(t)):
        return []
    out = [READER]
    if _OFF.search(t) and not R.is_question(t):
        out.append(WRITER)
    return out



#: "pair my phone", "add my phone", "use Iron Jarvis on my phone", "turn on
#: phone access", and (11-c) "use a secure address", "add Iron Jarvis to my
#: home screen": the card's press (the page door ``pair_phone``), never a
#: tool. A phone DESTINATION ("send alerts to my phone") is not this.
_ADD = re.compile(
    r"\b(?:pair|add|connect|link|set\s+up|sign\s+in)\s+(?:my|a|the|this)?\s*(?:new\s+)?phone\b"
    r"|\b(?:use|open|run|reach|see|get)\s+(?:iron\s+jarvis|jarvis|the\s+app|you|this\s+app)\s+"
    r"(?:on|from)\s+(?:my|a|the)\s+phone\b"
    r"|\b(?:turn\s+on|enable|allow|let)\s+(?:the\s+)?(?:phone\s+(?:access|app)|(?:my|a)\s+(?:paired\s+)?phone\s+"
    r"(?:reach|open|use|in))\b"
    r"|\bphone\s+(?:access|app)\b"
    # Next leaps 11-c: the secure address, and the phone's home screen.
    r"|\bsecure\s+(?:https\s+)?address\b"
    r"|\b(?:add|put|pin|save)\s+(?:iron\s+jarvis|jarvis|it|the\s+app|this\s+app)\s+(?:to|on)\s+(?:my\s+|the\s+)?"
    r"(?:phone'?s\s+)?home\s*screen\b",
    re.IGNORECASE,
)


def add_asked(text: str) -> bool:
    """Does *text* ask to pair a phone or let one in? Pure; linear."""
    return _ADD.search(str(text or "")[:SCAN_CHARS]) is not None


ALL_PATTERNS = (_PHONE, _ABOUT, _OFF, _ADD)
