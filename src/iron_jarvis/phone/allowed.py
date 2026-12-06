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

What a TURN from the phone may run (:data:`PHONE_HELD_TOOLS`, read by the
tool registry and ``mode_for``) and what an UNDO pressed on the phone may put
back (:func:`undo_refusal`, read by ``routes/undo.perform_undo``) are classed
below, each with its census in ``tests/test_leap11a_phone_held.py``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import re
import threading
import time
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
    # v1.672.0's routes: a model removed from a model server's drive (and the
    # card that asks first), which programs Jarvis may read on this PC, and
    # the desktop app's report that this PC is idle (never the phone's).
    _r("model_servers", {"POST"}, r"^/fleet/nodes/\{node_id\}/models/remove(/card)?$",
       "A model is removed from a model server on your PC. Open this on your PC: Model servers.", "/fleet"),
    _r("programs", WRITES, r"^/desktop/(programs|never)$",
       "Which programs Jarvis may read is set on your PC. Open this on your PC: Settings › Permissions.",
       "/settings?section=permissions-programs"),
    _r("other_doors", {"POST"}, r"^/system/idle$",
       "That door is for this PC's own app, not for your phone.", "/settings"),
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
        it in full, or a route before it cannot be asked (H-6: refused, never
        skipped to a later route). ``HEAD`` is classed as ``GET``; a
        socket's method is ``WS``."""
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
            except Exception:  # noqa: BLE001 — H-6: a route that cannot be asked refuses (fail closed)
                found = None
                break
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


# --------------------------------------------------------------------------- #
# a turn that came from the phone: the tools held for the PC (third review)
# --------------------------------------------------------------------------- #
#
# A chat or agent turn typed on the phone runs with ``from_phone()`` set (the
# context is copied into every task it starts). The routes above refuse the
# phone's PAGES; these refuse the same changes made by a TOOL in such a turn,
# whatever the card, a tick or "for this conversation" said:
# ``tools/registry.invoke`` refuses them in these words (ledgered,
# :func:`held_for_pc`), and ``tools/permissions.mode_for`` asks the same
# question (:func:`held_now`, with the call's arguments where a lane cards one
# call) and answers ``deny`` so no lane shows a card an Allow could not keep
# (fifth review). Every record tool (``settings/records
# .RECORD_TOOL_TIERS`` and ``RECORD_CREATE_TOOLS``) is classed here or in
# :data:`PHONE_SAFE_RECORD_TOOLS`; ``tests/test_leap11a_phone_held.py`` fails
# on one that is in neither.

_WEBHOOKS_WORDS = "Webhooks are added, changed and removed on your PC. Open this on your PC: Webhooks."
_DESTINATIONS_WORDS = (
    "Destinations are added and removed on your PC. Open this on your PC: Settings › Connections."
)
_APPS_WORDS = "Apps are added, changed and removed on your PC. Open this on your PC: Apps."
_MODEL_SERVERS_WORDS = (
    "Model servers are added, changed and removed on your PC. Open this on your PC: Model servers."
)
_ACCOUNTS_WORDS = "Accounts are added on your PC. Open this on your PC: Settings › Connections."

#: Tool name → the words it is refused in when the turn came from a phone.
PHONE_HELD_TOOLS: dict[str, str] = {
    # a webhook receives from, or sends to, an address of its own
    "webhook_add": _WEBHOOKS_WORDS,
    "webhook_update": _WEBHOOKS_WORDS,
    "webhook_delete": _WEBHOOKS_WORDS,
    # a destination is a place your notices and replies go
    "channel_connect": _DESTINATIONS_WORDS,
    "channel_remove": _DESTINATIONS_WORDS,
    # an app, a tool server or a web service reaches this PC's tools
    "app_connect": _APPS_WORDS,
    "app_disconnect": _APPS_WORDS,
    "app_import": _APPS_WORDS,
    "app_switch": _APPS_WORDS,
    "mcp_server_add": _APPS_WORDS,
    "web_service_add": _APPS_WORDS,
    # where a model's words are sent
    "model_server_add": _MODEL_SERVERS_WORDS,
    "model_server_default": _MODEL_SERVERS_WORDS,
    "model_server_remove": _MODEL_SERVERS_WORDS,
    "account_add": _ACCOUNTS_WORDS,
    "memory_base_add": _ACCOUNTS_WORDS,
    # a key is typed on the PC's secure card only
    "config_secret": _SECRETS,
    "secret_set": _SECRETS,
}

#: The record tools a turn from the phone may run (each still asks on its
#: card as on the PC). Narrowing switches (``peer_allow_off``,
#: ``app_tasks_off``, ``phone_switch_off``, ``desktop_program_off``) are here; ``chat_local_only``'s
#: OFF is a card answered one action at a time, which waits for the PC.
PHONE_SAFE_RECORD_TOOLS: frozenset[str] = frozenset({
    "agent_create", "agent_delete", "agent_pause", "agent_update",
    "app_tasks_off",
    "build_checks_set", "build_defaults_clear", "build_defaults_set", "build_folder_show",
    "build_team_clear", "build_team_set",
    "channel_alerts", "channel_toggle",
    "chat_local_only",
    "client_answer", "client_preference_add", "client_preference_change", "client_preference_forget",
    "client_update",
    "code_start", "coding_board", "coding_reply_check",
    "desktop_program_off",
    "goal_add", "goal_delete", "goal_start", "goal_update",
    "grant_revoke",
    "lesson_add",
    "memory_fix",
    "night_issues_set", "night_room_set", "night_task_add", "night_task_answer", "night_task_cancel",
    "night_task_list", "night_task_move",
    "peer_allow_off",
    "persona_create", "persona_delete", "persona_update",
    "phone_switch_off",
    "pr_comments_list", "pr_comments_quiet",
    "preference_edit", "preference_forget",
    "project_archive", "project_create", "project_focus", "project_update",
    "reflex_create", "reflex_delete", "reflex_update",
    "schedule_create", "schedule_delete", "schedule_update",
    "sentinel_add", "sentinel_delete", "sentinel_update",
    "workflow_create", "workflow_delete", "workflow_put_back", "workflow_schedule", "workflow_update",
    "workflow_versions",
})


#: Fourth review: a phone-safe tool held for the PC only for some of its
#: arguments, the ones that let something in. ``channel_toggle``'s ``two_way``
#: and ``chat`` let the people on a destination's allowlist message and chat
#: with Iron Jarvis (turns run on this PC); ``off`` only narrows.
_LISTENING_WORDS = (
    "Two-way listening on a destination is turned on at your PC. Open this on your PC: Settings › Connections."
)
PHONE_HELD_WHEN: dict[str, tuple[str, frozenset[str], str]] = {
    "channel_toggle": ("mode", frozenset({"two_way", "chat"}), _LISTENING_WORDS),
}

#: Sixth review: what a destination is told when it answers Allow to a card
#: for a held tool (``comm/inbound``), before the tool's own words.
CARD_WAITS_FOR_PC = "Nothing was allowed: this card waits for your PC. "

#: Fourth review: what a held tool says in work that runs on its own.
ON_ITS_OWN = (
    "Work that runs on its own (a schedule, a rule, a webhook, a watcher, a goal or a queued task) does not "
    "do this once a phone has been paired with this PC. "
)
#: Fifth review: what it says in a turn from a destination's message.
FROM_A_DESTINATION = (
    "A message from a destination (Slack, email, Telegram and the like) does not do this once a phone has "
    "been paired with this PC. "
)
#: Fifth review: what it says in work another computer, app or service sent
#: through a door of its own.
FROM_ANOTHER_DOOR = (
    "Work sent here by another computer, app or service does not do this once a phone has been paired with "
    "this PC. "
)


def away_words() -> str:
    """The first sentence of a hold in work no person at this PC started:
    where that work came from (``phone/context.started_from``)."""
    from .context import FROM_DESTINATION, FROM_DOOR, started_from

    came = started_from()
    if came == FROM_DESTINATION:
        return FROM_A_DESTINATION
    if came == FROM_DOOR:
        return FROM_ANOTHER_DOOR
    return ON_ITS_OWN


#: H-6: what a tool is held in when Iron Jarvis could not tell whether it
#: may run from here (a check that raised). FAIL CLOSED: never "allowed".
CANNOT_TELL = (
    "Iron Jarvis could not tell whether this may run from here, so it waits for your PC. "
    "Open this on your PC."
)


def held_words(name: str, args: object = None) -> str:
    """The words tool ``name`` is held for the PC in, wherever the work came
    from ("" for a tool that is not held, or not with these ``args``).
    Never raises; a check that raises holds it (:data:`CANNOT_TELL`)."""
    try:
        key = str(name or "")
        if key in PHONE_HELD_TOOLS:
            return PHONE_HELD_TOOLS[key]
        when = PHONE_HELD_WHEN.get(key)
        if when is not None and isinstance(args, dict):
            field, values, words = when
            if str(args.get(field) or "") in values:
                return words
        return ""
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


def tool_refusal(name: str, args: object = None) -> str:
    """The words tool ``name`` is refused in, when the work came from a
    paired phone and the tool is held for the PC; else "". ``args`` matters
    only for :data:`PHONE_HELD_WHEN`. Never raises; a check that raises
    holds it (:data:`CANNOT_TELL`)."""
    from .context import from_phone

    try:
        if not from_phone():
            return ""
        return held_words(name, args)
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


def paired_here(engine: object) -> bool:
    """Has a phone ever been paired with this database's PC? BLOCKING the
    first time per database (``devices.PhoneDevices.paired_once``; the
    platform reads it once when it is built), then from memory. Fails
    closed: a record that cannot be read counts as paired (and is read
    again at the next ask: nothing is kept from a failed read)."""
    if engine is None:
        return False
    try:
        from .devices import store_for_engine

        return bool(store_for_engine(engine).paired_once())
    except Exception:  # noqa: BLE001 — unreadable: held (fails closed)
        return True


# Sixth review: THE EVENT LOOP NEVER WAITS HERE. ``tools/permissions.mode_for``
# (every lane's card question, the roster filters, Auto's candidates) runs
# synchronously on the loop, and the store's lock is held by threads across
# SQLite commits (busy timeout 30 s). On the loop the pairing answer is read
# from memory only (:func:`paired_cached`: no lock, no database); while it is
# unknown the tool is held (fails closed) and ONE read is started off the loop
# (:func:`read_pairing_later`). A failed read keeps nothing, so the next ask
# starts another (at most one at a time per database, and not sooner than
# :data:`RETRY_AFTER_S` after a failure). Off the loop (a worker thread) the
# read may wait, as before. ``tests/test_leap11a_phone_loop.py`` holds the
# lock in a thread for every loop caller.

#: How long after a failed read of the pairing record the next one starts.
RETRY_AFTER_S = 5.0
_READS_LOCK = threading.Lock()  # guards the two dicts below only (no I/O under it)
#: The newest read of each database (one entry per database, kept when done).
_READING: dict[int, "concurrent.futures.Future[bool]"] = {}
_FAILED_AT: dict[int, float] = {}
#: The clock the wait after a failed read is measured on (injected in tests).
_clock = time.monotonic


def paired_cached(engine: object) -> bool | None:
    """Has a phone ever been paired here, from memory only: None while it is
    not known yet. Never waits on a lock and never reads the database (the
    event loop's question). Never raises."""
    if engine is None:
        return False
    try:
        from .devices import peek_store

        store = peek_store(engine)
        return None if store is None else store.paired_known()
    except Exception:  # noqa: BLE001 — unknown
        return None


def _on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _read_now(engine: object) -> bool:
    """The read :func:`read_pairing_later` runs off the loop: the answer, or
    a failure noted so the next ask waits :data:`RETRY_AFTER_S` first."""
    from .devices import store_for_engine

    try:
        got = bool(store_for_engine(engine).paired_once())
    except Exception:  # noqa: BLE001 — unreadable: held, read again later
        with _READS_LOCK:
            _FAILED_AT[id(engine)] = _clock()
        return True
    with _READS_LOCK:
        _FAILED_AT.pop(id(engine), None)
    return got


def read_pairing_later(engine: object) -> "concurrent.futures.Future[bool] | None":
    """Start the one read of the pairing record of ``engine`` off the event
    loop, in a thread of its own, and return it (the read already running,
    when there is one). None for no database, or within
    :data:`RETRY_AFTER_S` of a failed read. Never waits on the store's lock
    and never raises."""
    if engine is None:
        return None
    key = id(engine)
    try:
        with _READS_LOCK:
            running = _READING.get(key)
            if running is not None and not running.done():
                return running
            failed = _FAILED_AT.get(key)
            if failed is not None and _clock() - failed < RETRY_AFTER_S:
                return None
            fut: concurrent.futures.Future[bool] = concurrent.futures.Future()
            _READING[key] = fut

        def _run() -> None:
            try:
                fut.set_result(_read_now(engine))
            except BaseException as exc:  # noqa: BLE001 — handed to whoever waits
                fut.set_exception(exc)

        threading.Thread(target=_run, name="phone-paired-read", daemon=True).start()
        return fut
    except Exception:  # noqa: BLE001 — never raises
        return None


def last_read(engine: object) -> "concurrent.futures.Future[bool] | None":
    """The newest read :func:`read_pairing_later` started for ``engine``
    (running or done), else None. Memory only."""
    with _READS_LOCK:
        return _READING.get(id(engine))


def paired_for_now(engine: object) -> bool:
    """Has a phone ever been paired here, for a caller that may be on the
    event loop: from memory when known; on the loop, while unknown, True
    (held: fails closed) with the read started off the loop; off the loop,
    the read itself (:func:`paired_here`, which may wait)."""
    known = paired_cached(engine)
    if known is not None:
        return known
    if not _on_the_loop():
        return paired_here(engine)
    read_pairing_later(engine)
    return True


def held_for_destinations(name: str, args: object, engine: object) -> str:
    """The words a card for ``name`` with ``args`` waits for the PC in for a
    destination (Slack, Telegram, email: its alert, its prompt and its
    Allow), else "" (seventh review): :func:`held_words` once a phone has
    ever been paired with ``engine``'s PC (:func:`paired_for_now`: memory on
    the event loop, held while unknown); "" before any phone was paired, so
    a PC that never turned phone access on answers every card from its
    destinations as before. No database: "". Never raises; fails closed."""
    words = held_words(name, args)
    if not words or engine is None:
        return ""
    try:
        return words if paired_for_now(engine) else ""
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return words


def _held(name: str, args: object, engine: object, paired) -> str:
    """The one decision both askers share (:func:`held_now`,
    :func:`held_for_pc`); ``paired`` is asked only when it matters."""
    from .context import from_phone, pc_started

    words = held_words(name, args)
    if not words:
        return ""
    if from_phone():
        return words
    if pc_started() or engine is None:
        return ""
    return away_words() + words if paired() else ""


def held_now(name: str, args: object = None, engine: object = None) -> str:
    """The words a call of ``name`` with ``args`` is held for the PC in,
    else "" (fifth review: the card's question, ``tools/permissions
    .mode_for``, the same as the registry's :func:`held_for_pc`).

    * from a paired phone: the tool's words;
    * in work no person at this PC started (``context.pc_started`` is
      False: a schedule, a rule, a watcher, a goal, a parked run, a
      destination's message, another computer) once a phone has ever been
      paired here: :func:`away_words` and the tool's words. Before any
      phone was paired nothing changes.
    Without ``args`` a tool held only for some of its arguments
    (:data:`PHONE_HELD_WHEN`) is not held. Never raises; a check that
    raises holds the call (:data:`CANNOT_TELL`, H-6: fails closed)."""
    try:
        return _held(name, args, engine, lambda: paired_for_now(engine))
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


async def held_for_pc(name: str, args: object, engine: object) -> str:
    """The registry's question (fourth review): :func:`held_now`, with the
    pairing record read off the event loop. Never raises; a check that
    raises holds the call (:data:`CANNOT_TELL`)."""
    from .context import from_phone, pc_started

    try:
        if not held_words(name, args) or from_phone() or pc_started() or engine is None:
            return held_now(name, args, engine)
        known = paired_cached(engine)
        paired = known if known is not None else await asyncio.to_thread(paired_here, engine)
        return _held(name, args, engine, lambda: paired)
    except Exception:  # noqa: BLE001 — cannot tell: held (fails closed)
        return CANNOT_TELL


# --------------------------------------------------------------------------- #
# an Undo pressed on the phone (third review)
# --------------------------------------------------------------------------- #
#
# Every Undo (``POST /undo/{id}``, ``/changes/undo``, ``/changes/results/{id}
# /undo``, chat's ``config_undo`` and ``change_undo``) runs
# ``routes/undo.perform_undo``, which asks :func:`undo_refusal` first. FAIL
# CLOSED: from a phone, a record's Undo runs only for a kind in
# :data:`PHONE_UNDO_KINDS`; every other kind, a kind added later included,
# and a key put back, waits for the PC. ``tests/test_leap11a_phone_held.py``
# lists every kind ``settings/records.restore`` serves and fails on one that
# is in neither set.

UNDO_ON_PC = (
    "An Undo that changes who or what can reach this PC, or where your data goes, is pressed on your PC. "
    "Nothing was changed. Open this on your PC: Activity › Your day."
)
#: Review 1 of H-6: what an Undo is refused in when Iron Jarvis could not
#: tell what it changes (a journal kind or record kind added later, a row or
#: record it cannot read, a check that raised). It claims nothing about the
#: change: UNDO_ON_PC is kept for kinds known to be put back on the PC only.
UNDO_CANNOT_TELL = (
    "Iron Jarvis could not tell what this Undo changes, so it is pressed on your PC. "
    "Nothing was changed. Open this on your PC: Activity › Your day."
)
UNDO_KEY_ON_PC = (
    "A key is put back on your PC only, on its secure card. Nothing was changed. Open this on your PC: "
    "Activity › Your day."
)

#: The record kinds whose Undo only puts back your own work here: it lets
#: nothing in and sends nothing to a new place.
PHONE_UNDO_KINDS: frozenset[str] = frozenset({
    "agent", "build_checks", "build_defaults", "build_team", "client", "destination_alerts", "goal",
    "goal_contract", "memory_fix", "night_answer", "night_issues", "night_order", "night_room",
    "night_task", "persona", "pr_comments_quiet", "preference", "project", "reflex", "schedule",
    "sentinel", "workflow",
})

#: The record kinds whose Undo is pressed on the PC: putting one back lets a
#: computer, app, service or account in again, sends data to a place, puts
#: back an "always allow", a tool's command or a chat's Local only.
PC_UNDO_KINDS: frozenset[str] = frozenset({
    "account", "app", "app_removed", "app_switched", "app_tasks", "channel", "channel_mode",
    "chat_local_only", "custom_tool", "destination_removed", "grant", "memory_base", "model_default",
    "model_server", "model_server_removed", "peer_allows", "phone", "tool_server", "web_service",
    "webhook",
    # v1.672.0: a program Jarvis may read again (it reads more of this PC).
    "desktop_program",
})


#: H-6: the undo journal's kinds (``UndoJournal.kind``) an Undo pressed on
#: the phone may run, beside ``record_restore`` (classed by its record's kind
#: above) and ``secret_restore`` (a key: never from the phone). Every other
#: kind, a kind added later and a row with no kind, waits for the PC (FAIL
#: CLOSED). ``tests/test_leap11a_phone_fail_closed.py`` reads every branch of
#: ``routes/undo.perform_undo`` and the file kinds of ``tools/undo`` and fails
#: on one that is not classed.
PHONE_UNDO_JOURNAL_KINDS: frozenset[str] = frozenset({
    # perform_undo's own branches that put back your own work (the settings
    # writer still refuses the phone's settings and every destination itself)
    "setting_restore", "skill_restore", "excel_live_restore", "office_live_restore",
    # a tool's own revert (the tool's permission, and a turn from the phone's
    # held tools, are still asked): files, notes, a download, a chat report,
    # an open item
    "file_restore", "file_delete", "files_delete", "files_patch", "file_rename",
    "memory_restore", "memory_delete_file", "pdf_split_delete", "download_change",
    "reported_chat", "open_item",
})
#: The journal kinds that are never put back from the phone.
PC_UNDO_JOURNAL_KINDS: frozenset[str] = frozenset({"secret_restore"})
RECORD_JOURNAL_KIND = "record_restore"


def undo_refusal(journal_kind: str, pre_inline: object) -> str:
    """The words an Undo of a ``journal_kind`` change is refused in when it
    was pressed on a paired phone, else "". ``pre_inline`` is the journal's
    captured inverse (a record's kind is read from it).

    FAIL CLOSED (H-6): from the phone only a journal kind in
    :data:`PHONE_UNDO_JOURNAL_KINDS`, or a record whose kind is in
    :data:`PHONE_UNDO_KINDS`, runs; a key is refused in its own words, a
    record kind in :data:`PC_UNDO_KINDS` in :data:`UNDO_ON_PC`; an unknown
    or empty journal kind, a record kind added later, an empty or unreadable
    record, and any check that raises are refused in
    :data:`UNDO_CANNOT_TELL`. Never raises."""
    from .context import from_phone

    try:
        if not from_phone():
            return ""
    except Exception:  # noqa: BLE001 — cannot tell where it came from: refused
        return UNDO_CANNOT_TELL
    try:
        kind_of_journal = str(journal_kind or "")
        if kind_of_journal in PC_UNDO_JOURNAL_KINDS:
            return UNDO_KEY_ON_PC
        if kind_of_journal in PHONE_UNDO_JOURNAL_KINDS:
            return ""
        if kind_of_journal != RECORD_JOURNAL_KIND:
            return UNDO_CANNOT_TELL
        import json

        rec = json.loads(str(pre_inline or "{}"))
        if not isinstance(rec, dict):
            return UNDO_CANNOT_TELL
        kind = rec.get("record")
        if isinstance(kind, str) and kind and kind in PHONE_UNDO_KINDS:
            return ""
        if isinstance(kind, str) and kind in PC_UNDO_KINDS:
            return UNDO_ON_PC
        return UNDO_CANNOT_TELL
    except Exception:  # noqa: BLE001 — unreadable: refused (fails closed)
        return UNDO_CANNOT_TELL
