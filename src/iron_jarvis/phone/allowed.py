"""What a paired phone may not do here, in words (next leaps 11-a).

Two lists decide every request the phone's door hands to the daemon:

* :data:`REFUSED`: the routes the phone is refused, each with its words and
  the PC page that does it. Secrets and keys, Terminals and every terminal
  socket, adding or removing destinations, apps, model servers, accounts,
  paired computers and phones, backup restore, app updates and quitting, the
  cards that always ask (they wait for the PC in this version), the doors
  that belong to other computers and services, and every route that lets
  another computer, app or service in (it mints or rotates a key: the task
  door, another app's connector) or sends a key or data to a new place (a
  webhook, a model server probe, a typed key, the calendar's private link).
  Body-dependent refusals live where the body is read, each reading
  :func:`phone.context.from_phone`: the ``lan_access`` / ``phone_access`` /
  ``phone_port`` settings and every setting that sets where data goes
  (``SettingDef.destination``, ``settings/writer``), turning Emergency stop
  off (``routes/autonomy``), turning a chat's Local only off
  (``routes/build`` and ``chat_local_only``), letting another app hand Jarvis
  tasks (``routes/work_map``; turning it off is allowed), and a chat card
  that is answered one action at a time (``routes/chat``).
* The route census (:mod:`phone.census`): every route the phone MAY use. A
  route that is in neither list is refused ("This is not on the phone yet"),
  so a route added later is unreachable from the phone until it is classed;
  ``tests/test_leap11a_phone_refusals.py`` fails until it is.

The pages work the same way: :data:`PHONE_PAGES` are the pages checked at
390 px; any other page answers "Open this on your PC".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: The pages a phone may open (checked at 390 px). Anything else answers
#: "Open this on your PC". ``/chat``'s coding view (``?view=code``) is not
#: one of them yet (next leaps 11-b).
PHONE_PAGES: frozenset[str] = frozenset({"/", "/chat"})
#: The query values that make one of those pages a page not checked yet.
NOT_YET_VIEWS: frozenset[str] = frozenset({"code"})

ON_YOUR_PC = "Open this on your PC"
CODE = "phone_refused"
NOT_YET = "This is not on your phone yet. Open this on your PC."

WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ANY = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "WS"})


@dataclass(frozen=True)
class Refusal:
    """One class of routes the phone may not use."""

    key: str
    methods: frozenset[str]
    pattern: "re.Pattern[str]"
    words: str
    href: str


def _r(key: str, methods: frozenset[str] | set[str], pattern: str, words: str, href: str) -> Refusal:
    return Refusal(key, frozenset(methods), re.compile(pattern), words, href)


_CONNECTIONS = "/settings?section=connections"
_SECRETS = (
    "Secrets and keys are typed on your PC only, on its secure card. Open this on your PC: "
    "Settings › Connections."
)

#: Matched against the route's TEMPLATE (``/comm/channels/{name}``), never a
#: path the phone typed. First match wins.
REFUSED: tuple[Refusal, ...] = (
    _r("secrets", ANY, r"^/(secrets|vault)(/|$)", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/config/secret$", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/connections/\{provider\}/key$", _SECRETS, _CONNECTIONS),
    _r("terminals", ANY, r"^/terminals(/|$)",
       "Terminals open on your PC only. Open this on your PC: Build.", "/terminals"),
    _r("destinations", {"POST"}, r"^/comm/channels$",
       "Destinations are added on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("destinations", {"DELETE"}, r"^/comm/channels/\{name\}$",
       "Destinations are removed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("destinations", {"POST"}, r"^/comm/telegram/detect-chat$",
       "Destinations are set up on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("apps", WRITES, r"^/mcp/(servers(/\{name\}(/(policy|sign-in|tools/\{tool\}/trust))?)?|settings|import/apply)$",
       "Apps are added, changed and removed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", {"GET"}, r"^/mcp/servers/\{name\}/sign-in$",
       "Signing in to an app happens on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", ANY, r"^/mcp$",
       "Other apps reach Iron Jarvis on your PC only.", "/connections"),
    _r("apps", WRITES, r"^/connectors/\{connector_id\}(/connect)?$",
       "Apps are connected and removed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("apps", WRITES, r"^/integrations(/\{iid\}/(enable|configure))?$",
       "Apps are connected and changed on your PC. Open this on your PC: Apps.", "/connections"),
    _r("model_servers", WRITES, r"^/fleet/nodes(/\{node_id\})?$",
       "Model servers are added, changed and removed on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("model_servers", {"POST"}, r"^/connections/local-servers/\{key\}/connect$",
       "Model servers are added on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("accounts", WRITES, r"^/iron-proxy/(enable|disable|accounts(/.*)?)$",
       "Accounts are added, signed in and removed on your PC. Open this on your PC: Settings › Connections.",
       _CONNECTIONS),
    _r("accounts", WRITES, r"^/build/accounts(/.*)?$",
       "Accounts are changed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("accounts", {"DELETE"}, r"^/connections/\{provider\}$",
       "Accounts are removed on your PC. Open this on your PC: Settings › Connections.", _CONNECTIONS),
    _r("accounts", ANY, r"^/oauth(/|$)",
       "Signing in to an account happens on your PC. Open this on your PC: Settings › Connections.",
       _CONNECTIONS),
    _r("accounts", WRITES, r"^/agents/remote(/\{name\}(/inbound(/(enable|disable))?)?)?$",
       "Remote agents are added, changed and removed on your PC. Open this on your PC: Agents.", "/agents"),
    # Second review (11-a): a route that lets another computer, app or service
    # in (it mints or rotates a key, or opens a door) or sends a key or data
    # to a new place is set up on the PC. ``tests/test_leap11a_phone_refusals
    # .py`` R2b sends each through the door.
    _r("computers", WRITES, r"^/agents/task-door/(enable|disable)$",
       "Letting another computer send tasks here is turned on and off on your PC. Open this on your PC: "
       "Agents.", "/agents"),
    _r("apps", WRITES, r"^/work-record/other-apps/\{name\}/(connect|disconnect)$",
       "Other apps are connected and disconnected on your PC. Open this on your PC: Other tools, at the foot "
       "of the chat list.", "/chat"),
    _r("destinations", {"POST"}, r"^/webhooks$",
       "Webhooks are added on your PC. Open this on your PC: Webhooks.", "/webhooks"),
    _r("destinations", {"DELETE"}, r"^/webhooks/\{slug\}$",
       "Webhooks are removed on your PC. Open this on your PC: Webhooks.", "/webhooks"),
    _r("other_doors", {"POST"}, r"^/webhooks/\{slug\}$",
       "That door is for another computer or service, not for your phone.", "/settings"),
    _r("secrets", {"POST"}, r"^/connections/endpoints/models$", _SECRETS, _CONNECTIONS),
    _r("secrets", {"POST"}, r"^/triggers/calendar$",
       "Your calendar's private link is set on your PC only. Open this on your PC: Rules.", "/reflex"),
    _r("secrets", {"DELETE"}, r"^/triggers/calendar/url$",
       "Your calendar's private link is removed on your PC. Open this on your PC: Rules.", "/reflex"),
    _r("model_servers", {"POST"}, r"^/fleet/probe$",
       "Model servers are added on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("computers", ANY, r"^/(peers|peer)(/|$)",
       "Paired computers are added and removed on your PC. Open this on your PC: Settings › Connections › "
       "Your other computers.", "/settings?section=connections-computers"),
    _r("phones", ANY, r"^/phone(/|$)",
       "Paired phones are added and switched off on your PC. Open this on your PC: Settings › Connections › "
       "Your phone.", "/settings?section=connections-phone"),
    _r("other_doors", ANY, r"^/(agents/task-door/task|comm/slack/events/\{name\}|browser/(ws|pair|forget|setup/.*))$",
       "That door is for another computer or service, not for your phone.", "/settings"),
    _r("restore", WRITES, r"^/maintenance/(restore|set-aside/(restore|keep))$",
       "A backup is restored on your PC. Open this on your PC: Settings › System.", "/settings?section=system"),
    _r("updates", WRITES, r"^/(update/(apply|stable-hold)|shutdown)$",
       "Updates and quitting are done on your PC. Open this on your PC: Updates.", "/updates"),
    _r("cards", WRITES, r"^/computeruse/(enable|approvals/\{approval_id\}/(approve|deny))$",
       "This card is answered on your PC: open Iron Jarvis there.", "/computeruse"),
    _r("cards", WRITES, r"^/browser/jarvis/(replays/\{schedule\}/allow|sites/\{host\})$",
       "This is answered on your PC: open Iron Jarvis there.", "/settings"),
    _r("cards", {"POST"}, r"^/build/(app/)?sessions/\{(thread_id|sid)\}/answer$",
       "A coding session's card is answered on your PC in this version. Open this on your PC: Chat › Code.",
       "/chat?view=code"),
    _r("developer", ANY, r"^/(docs|redoc|openapi\.json)(/|$)",
       "This page is not on your phone. Open this on your PC.", "/"),
)


def refusal_for(method: str, template: str) -> Refusal | None:
    """The refusal of ``method`` (or ``WS``) on the route ``template``, or
    None when it is not refused."""
    m = "GET" if method == "HEAD" else method
    for r in REFUSED:
        if m in r.methods and r.pattern.search(template or ""):
            return r
    return None


def answer(r: Refusal) -> dict[str, Any]:
    """The 403 body for a refused route: words, the code and the PC page."""
    return {"detail": r.words, "code": CODE, "href": r.href, "place": ON_YOUR_PC}


def not_yet() -> dict[str, Any]:
    return {"detail": NOT_YET, "code": CODE, "href": "/", "place": ON_YOUR_PC}


# --------------------------------------------------------------------------- #
# matching a path the phone asked for to a route of the app
# --------------------------------------------------------------------------- #


class RouteMatcher:
    """Finds the daemon route that would serve a path the phone asked for.

    Held by the door (never at module level: a cache there would keep the
    app, and so the platform, alive). Its answers are kept, at most
    :attr:`KEEP` of them."""

    KEEP = 4096

    def __init__(self, app: Any) -> None:
        self.app = app
        self._seen: dict[tuple[str, str, str], tuple[str, str] | None] = {}

    def template(self, kind: str, method: str, path: str) -> tuple[str, str] | None:
        """``(method, template)`` of the route that would serve ``method
        path`` (``kind`` "http" or "websocket"), or None when no route serves
        it in full. ``HEAD`` is classed as ``GET``; a socket's method is
        ``WS``."""
        method = "GET" if method == "HEAD" else method
        key = (kind, method, path)
        if key in self._seen:
            return self._seen[key]
        from starlette.routing import Match

        scope = {"type": kind, "path": path, "method": method, "root_path": ""}
        found: tuple[str, str] | None = None
        for route in getattr(self.app, "routes", []) or []:
            try:
                match, _child = route.matches(scope)
            except Exception:  # noqa: BLE001 — a route that cannot be asked: not this one
                continue
            if match == Match.FULL:
                found = ("WS" if kind == "websocket" else method), str(getattr(route, "path", "") or "")
                break
        if len(self._seen) >= self.KEEP:
            self._seen.clear()
        self._seen[key] = found
        return found


def verdict(matcher: RouteMatcher, kind: str, method: str, path: str) -> tuple[str, dict[str, Any] | None]:
    """``("ok", None)`` when the phone may use ``method path`` here, else
    ``("refused", body)``. A route that is not in the census, or no route at
    all, is refused (fail closed)."""
    from .census import ALLOWED

    found = matcher.template(kind, method, path)
    if found is None:
        return "refused", not_yet()
    m, template = found
    r = refusal_for(m, template)
    if r is not None:
        return "refused", answer(r)
    if (m, template) not in ALLOWED:
        return "refused", not_yet()
    return "ok", None


def page_allowed(path: str, query: dict[str, list[str]] | None = None) -> bool:
    """May the phone open the dashboard page ``path``? Only a page checked at
    390 px (:data:`PHONE_PAGES`), and not a view of it that is not checked
    yet (``/chat?view=code``)."""
    p = (path or "/").rstrip("/") or "/"
    if p not in PHONE_PAGES:
        return False
    views = [v.strip().lower() for v in (query or {}).get("view", [])]
    return not any(v in NOT_YET_VIEWS for v in views)


def is_asset(path: str) -> bool:
    """A file the pages load (scripts, styles, fonts, icons), not a page."""
    p = path or "/"
    if p.startswith("/_next/"):
        return True
    last = p.rsplit("/", 1)[-1]
    return "." in last
