"""Optional bearer-token auth for the daemon (public-deployment hardening).

Local-first by default: with no ``IRONJARVIS_TOKEN`` set, every request is
allowed (zero-config local dev). When ``IRONJARVIS_TOKEN`` is set to a
non-empty value, every request must present that token — either as an
``Authorization: Bearer <token>`` header or a ``?token=<token>`` query
parameter (the query form lets a browser open the OAuth callback / WebSocket
URL where setting a header is awkward).

Dependency-free: only Starlette (already pulled in by FastAPI) is used, so this
imports cleanly in the container even without git/docker on the PATH.

Wiring (done in ``daemon/app.py``, not here):

    from .auth import TokenAuthMiddleware
    app.add_middleware(TokenAuthMiddleware)   # after CORS

Note: ``BaseHTTPMiddleware`` only sees HTTP requests, so the ``/events``
WebSocket is NOT covered by this middleware — guard it separately if you expose
it publicly.
"""

from __future__ import annotations

import asyncio
import hmac
import inspect
import ipaddress
import os
import re
import uuid
from urllib.parse import urlparse

from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response

# --- Host / Origin guard (anti drive-by RCE + DNS rebinding) ----------------
# The local daemon is RCE-by-design (agents run tools/shell, /terminals spawns a
# PTY). A loopback bind is NOT enough: any website the user visits can fetch
# http://127.0.0.1:8787 (and open its WebSockets, which CORS does not cover). We
# reject (a) requests whose Host header is not loopback (defeats DNS rebinding,
# which uses an attacker hostname that resolves to 127.0.0.1) and (b) cross-
# origin BROWSER requests from untrusted Origins. Browsers cannot forge Origin,
# and only locally-served pages carry a loopback Origin, so loopback origins are
# trusted; CLI/server requests carry no Origin and pass. Covers HTTP + WebSocket.

# "testserver" is Starlette's TestClient default Host; a real browser/attacker
# can never send it (it sends the real loopback Host), so allowing it is safe.
_LOOPBACK_HOSTS = frozenset(
    {"127.0.0.1", "localhost", "::1", "[::1]", "testserver", ""}
)


_LIVE_PRIVATE_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)
_TS_DNS_HOST_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\.ts\.net$"
)


def _host_label(host: str) -> str:
    """Host header without the port: '127.0.0.1:8787' -> '127.0.0.1'.

    Strictly validates bracketed IPv6 literals and optional ports (1..65535),
    returning ``""`` on empty input or malformed headers (C12-C8).
    """
    h = (host or "").strip()
    if not h:
        return ""
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch in "@/\\?#" for ch in h):
        return ""
    if h.startswith("["):  # bracketed IPv6 literal, e.g. [::1]:8787
        end = h.find("]")
        if end <= 1:
            return ""
        inner = h[1:end]
        rest = h[end + 1 :]
        if "%" in inner:
            return ""
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return ""
        if rest:
            if not rest.startswith(":"):
                return ""
            port_s = rest[1:]
            if not port_s.isascii() or not port_s.isdigit():
                return ""
            port = int(port_s)
            if port < 1 or port > 65535:
                return ""
        return f"[{inner}]"
    if "]" in h:
        return ""
    if ":" in h:
        if h.count(":") == 1:
            name, port_s = h.split(":", 1)
            if not name or not port_s.isascii() or not port_s.isdigit():
                return ""
            port = int(port_s)
            if port < 1 or port > 65535:
                return ""
            return name
        if "%" in h:
            return ""
        try:
            ipaddress.IPv6Address(h)
        except ValueError:
            return ""
        return h
    return h


def _plausible_live_host(candidate: str, *, allow_ts_dns: bool) -> bool:
    """O(1) pre-filter before consulting live NIC / Tailscale addresses.

    Only private RFC1918 IPv4, Tailscale IPv4 CGNAT (100.64/10), Tailscale
    IPv6 ULA (fd7a:115c:a1e0::/48), or (for Host headers only) a syntactically
    valid ``*.ts.net`` MagicDNS name can ever match ``live_lan_and_tailscale_hosts()``.
    Public IPs and arbitrary hostnames are rejected immediately without touching
    psutil or the Tailscale CLI.
    """
    plain = _plain_address(candidate).rstrip(".")
    if not plain:
        return False
    try:
        ip = ipaddress.ip_address(plain)
    except ValueError:
        return bool(allow_ts_dns and _TS_DNS_HOST_RX.match(plain))
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    return any(ip.version == net.version and ip in net for net in _LIVE_PRIVATE_NETWORKS)


def _live_host_allowed(candidate: str, *, allow_ts_dns: bool) -> bool:
    """Resolve active private LAN + Tailscale hosts when ``IRONJARVIS_LAN_ACCESS=1``.

    Consults ``peers.store.live_lan_and_tailscale_hosts`` (short-TTL cached,
    single-flight locked with cooldown) and refreshes ONCE on miss so DHCP/Wi-Fi
    IP changes, late Tailscale startup, and verified ``*.ts.net`` MagicDNS names
    work without restarting the daemon. Skips ``tailscale status --json`` whenever
    ``allow_ts_dns=False`` or ``candidate`` is a literal IP address. BLOCKING on
    cache miss/refresh; fail-closed on any error.
    """
    if not _lan_opened():
        return False
    if not _plausible_live_host(candidate, allow_ts_dns=allow_ts_dns):
        return False
    plain = _plain_address(candidate).rstrip(".")
    try:
        ipaddress.ip_address(plain)
        candidate_is_ip = True
    except ValueError:
        candidate_is_ip = False
    need_ts_dns = bool(allow_ts_dns and not candidate_is_ip)
    try:
        from ..peers.store import live_lan_and_tailscale_hosts
    except Exception:  # noqa: BLE001 — fail closed if peers store cannot load
        return False
    for force in (False, True):
        try:
            hosts = live_lan_and_tailscale_hosts(
                force_refresh=force, include_ts_dns=need_ts_dns
            )
        except TypeError:
            try:
                hosts = live_lan_and_tailscale_hosts(force_refresh=force)
            except Exception:  # noqa: BLE001
                return False
        except Exception:  # noqa: BLE001
            return False
        for entry in hosts:
            normalized = _plain_address(entry).rstrip(".")
            if not allow_ts_dns:
                try:
                    ipaddress.ip_address(normalized)
                except ValueError:
                    continue
            if normalized == plain:
                return True
    return False


_LIVE_HOST_POOL: list = []
#: C2-05: bounded timeout + dedicated 2-worker pool so unauthenticated rejected
#: requests can never saturate the daemon's default asyncio threadpool.
LIVE_HOST_CHECK_TIMEOUT_S = 6.0


async def _live_host_allowed_async(candidate: str, *, allow_ts_dns: bool) -> bool:
    """Run :func:`_live_host_allowed` off the event loop on its own small pool."""
    from concurrent.futures import ThreadPoolExecutor

    if not _LIVE_HOST_POOL:
        _LIVE_HOST_POOL.append(
            ThreadPoolExecutor(max_workers=2, thread_name_prefix="ij-live-hosts")
        )
    loop = asyncio.get_running_loop()
    try:
        return bool(
            await asyncio.wait_for(
                loop.run_in_executor(
                    _LIVE_HOST_POOL[0],
                    lambda: _live_host_allowed(candidate, allow_ts_dns=allow_ts_dns),
                ),
                LIVE_HOST_CHECK_TIMEOUT_S,
            )
        )
    except Exception:  # noqa: BLE001 — fail closed on timeout or pool error
        return False


def _host_ok_static(host: str) -> bool:
    raw = (host or "").strip()
    if not raw:
        return True
    label = _host_label(raw).lower()
    if not label:
        return False
    if label in _LOOPBACK_HOSTS:
        return True
    allow = (os.environ.get("IRONJARVIS_HOST_ALLOWLIST") or "").strip()
    if not allow:  # default: loopback only (local daily driver)
        return False
    plain = _plain_address(label).rstrip(".")
    entries = {a.strip().lower() for a in allow.split(",") if a.strip()}
    if label in entries:
        return True
    return plain in {_plain_address(a).rstrip(".") for a in entries}


def _host_ok(host: str) -> bool:
    if _host_ok_static(host):
        return True
    return _live_host_allowed(_host_label(host), allow_ts_dns=True)


def _plain_address(text: str) -> str:
    """An address as one spelling: brackets and an IPv6 zone dropped, an
    IPv4-mapped IPv6 address as its IPv4, an IP in its compressed form.
    Anything that is not an IP comes back lower-cased as written."""
    h = (text or "").strip().strip("[]").split("%", 1)[0].lower()
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return h
    mapped = getattr(ip, "ipv4_mapped", None)
    return str(mapped or ip)


def _arrived_ok_static(scope) -> tuple[bool, str]:
    """Fast-path check for ``_arrived_ok``.

    Returns ``(True, "")`` when allowed statically, ``(False, "")`` when
    definitely rejected (unreadable or non-IP), or ``(False, plain_ip)`` when
    ``plain_ip`` missed the static allowlist and may be checked against live
    LAN/Tailscale interfaces.
    """
    if not _lan_opened():
        return True, ""
    try:
        server = scope.get("server")
        local = str(server[0] or "") if server else ""
    except Exception:  # noqa: BLE001 — unreadable: fail closed
        return False, ""
    plain = _plain_address(local)
    if not plain:
        return False, ""
    if plain == "testserver":
        return True, ""
    try:
        if ipaddress.ip_address(plain).is_loopback:
            return True, ""
    except ValueError:
        return False, ""  # not an IP: no socket of ours has that local address
    allow = (os.environ.get("IRONJARVIS_HOST_ALLOWLIST") or "").strip()
    if plain in {_plain_address(a) for a in allow.split(",") if a.strip()}:
        return True, ""
    return False, plain


def _arrived_ok(scope) -> bool:
    """Second review F10 + P0-11: did this request ARRIVE on an address this
    daemon serves? Asked only when the desktop opened the network on purpose
    (``IRONJARVIS_LAN_ACCESS=1``: listening on ``0.0.0.0`` with this PC's
    private addresses in ``IRONJARVIS_HOST_ALLOWLIST``, ``desktop/main.js``
    ``daemonNetwork``). The Host header is the caller's to write; the local
    address (ASGI ``scope["server"]``) is the socket's, so a computer on
    another network the PC joined later cannot reach it by naming an allowed
    host. Loopback, the static allowlist, and active private/Tailscale NICs
    (``live_lan_and_tailscale_hosts``, refreshed once on miss) pass; public
    IPs, missing or unreadable local addresses fail closed. With the network
    not opened the answer is always True: the loopback-only default is
    unchanged. ``testserver`` is Starlette's TestClient (the ``_LOOPBACK_HOSTS``
    rule: a real socket's local address is always an IP)."""
    ok, plain = _arrived_ok_static(scope)
    if ok:
        return True
    if not plain:
        return False
    return _live_host_allowed(plain, allow_ts_dns=False)


def _origin_ok(origin: str) -> bool:
    o = (origin or "").strip().rstrip("/")
    if not o:
        return True  # no Origin (CLI / server / top-level nav) -> not a CSRF vector
    try:
        host = (urlparse(o).hostname or "").lower()
    except Exception:
        return False
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True  # a browser can only send a loopback Origin from a local page
    cfg = (os.environ.get("IRONJARVIS_CORS_ORIGINS") or "").strip()
    allowed = {c.strip().rstrip("/") for c in cfg.split(",") if c.strip()}
    return o in allowed


# --- The ONE path-scoped origin exception: the browser add-on's socket (D07) --
# A Chrome add-on's Origin is ``chrome-extension://<id>``, whose hostname is the
# id itself: not loopback, so ``_origin_ok`` refuses it. The only existing way to
# admit it is ``IRONJARVIS_CORS_ORIGINS``, which would admit that origin on EVERY
# route — a browser extension the user installed for one purpose would gain the
# whole RCE-by-design daemon. So the exception is scoped to one path, decided
# HERE because ``__call__`` below is the only place in the process holding
# ``scope["path"]`` beside the Origin header.

#: The single path the extension origin is admitted on. Spelled once.
BROWSER_WS_PATH = "/browser/ws"


def _extension_origin_ok(path: str, origin: str) -> bool:
    """True only for the pinned add-on's exact Origin on exactly ``/browser/ws``.

    Two silent failures this shape avoids:

    * A ``startswith("chrome-extension://")`` test would admit every add-on the
      user has installed, which is the one thing a pinned id exists to prevent —
      and it would look identical in every log line. Whole strings are compared,
      built by :func:`iron_jarvis.browser.identity.extension_origin` so the id is
      spelled in one module.
    * A path test that used ``startswith`` would admit ``/browser/ws-anything``.
      The comparison is exact.

    The pinned id is read per call (``extension_origin`` consults
    ``IRONJARVIS_BROWSER_EXTENSION_ID`` itself), matching how the rest of this
    module reads its environment per request rather than at construction, so a
    reconfigured install needs no restart. The import is function-local so this
    middleware module keeps importing with nothing but Starlette present — it is
    imported by CLI paths that never build the browser package — and so a broken
    browser package degrades to "origin refused" instead of taking down the guard
    for every request in the app.
    """
    if (path or "") != BROWSER_WS_PATH:
        return False
    candidate = (origin or "").strip().rstrip("/").lower()
    if not candidate:
        return False
    try:
        from ..browser.identity import extension_origin
    except Exception:  # pragma: no cover - defensive; a broken import must not open the guard
        return False
    return candidate == extension_origin().strip().rstrip("/").lower()


async def browser_ws_token_ok(ws, verify) -> bool:
    """Pairing-token check for ``/browser/ws`` — the sibling of ``_ws_token_ok``.

    Deliberately NOT the same function, because it is not the same credential
    (D06). Four differences, each one a refusal that would otherwise be an
    accept:

    * **Query string only.** An extension cannot set a header on a WebSocket
      handshake, so the pairing token can only arrive as ``?token=``. Reading the
      ``Authorization`` header here would additionally hand the socket to the
      install bearer, which §12.3 says it must refuse.
    * **No "auth disabled" branch.** ``_ws_token_ok`` opens every socket when
      ``IRONJARVIS_TOKEN`` is unset, which is right for a local daily driver's own
      surfaces. Here it would mean that a fresh install — the common case — let
      any page-scoped attacker with a loopback origin drive the user's real,
      logged-in browser. Absent or unverifiable token, closed socket.
    * **Never raises.** ``verify`` reaches a store that can be missing, locked or
      mid-migration; an exception escaping a WebSocket handshake is not a 1008
      close but an unhandled error (FastAPI's exception handler is HTTP-only),
      which is exactly the trap ``token_matches`` above was rewritten for.

    * **Asynchronous.** ``_ws_token_ok`` compares a string from the environment
      and can be a plain ``def``; this one reaches a SQLite row, so its verifier
      (``BrowserRuntime.verify_token``) does its work in a thread and returns an
      awaitable. Making this function sync would have meant either a blocking
      database hop on the daemon's single event loop — the v1.153.1 outage the
      user experienced as "Daemon offline" — or a second verifier that skipped
      the store. A sync verifier still works, so a test can pass a lambda.

    ``verify`` is passed in rather than imported so this module stays free of the
    browser package and of daemon state: the caller (``routes/browser.py``) is
    the only place holding the ``PairingStore``.
    """
    try:
        candidate = (ws.query_params.get("token") or "").strip()
    except Exception:  # pragma: no cover - defensive; a malformed query string
        return False
    if not candidate:
        return False
    try:
        outcome = verify(candidate)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        # Truthiness, not ``is True``: the real verifier answers with the pairing
        # ROW it matched (so the caller could name the browser), and ``None`` for a
        # miss. An identity test against True would refuse every valid token.
        return bool(outcome)
    except Exception:
        return False


_FENCE_POOL: list = []
#: The longest the fence's question about one caller may take; past it the
#: caller is refused (it could not be told apart from a fenced one).
FENCE_CHECK_TIMEOUT_S = 5.0


async def _fenced_caller(scope) -> bool:
    """29-f: is this request's or socket's caller a fenced program? False
    at once off Windows and while no fenced program can exist (nothing is
    read); otherwise Windows' table of connections is read on a pool of its
    own (never the event loop, never behind the shared one). Fails closed."""
    import sys as _sys

    if _sys.platform != "win32":
        return False
    from ..core import procs as _procs

    if not _procs.fence_active():
        return False
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from ..core.fence_callers import scope_is_fenced_caller

    if not _FENCE_POOL:
        _FENCE_POOL.append(ThreadPoolExecutor(max_workers=2, thread_name_prefix="ij-fence-callers"))
    loop = asyncio.get_running_loop()
    try:
        return bool(await asyncio.wait_for(
            loop.run_in_executor(_FENCE_POOL[0], scope_is_fenced_caller, scope), FENCE_CHECK_TIMEOUT_S))
    except Exception:  # noqa: BLE001 — could not be told: refused while fenced programs run
        return True


class HostOriginGuardMiddleware:
    """Pure-ASGI guard covering HTTP AND WebSocket (BaseHTTPMiddleware can't see
    WS). Add it OUTERMOST (last add_middleware) so a bad Host/Origin is rejected
    before anything else runs."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") in ("http", "websocket"):
            # C14-C7: collect ALL Host/Origin headers rather than collapsing
            # into a last-wins dict (Starlette Headers returns the FIRST
            # occurrence, so duplicate headers could pass middleware while a
            # hostile first header reaches downstream handlers).
            hosts: list[str] = []
            origins: list[str] = []
            for k, v in scope.get("headers") or []:
                name = k.decode("latin-1").lower()
                if name == "host":
                    hosts.append(v.decode("latin-1"))
                elif name == "origin":
                    origins.append(v.decode("latin-1"))
            if len(hosts) > 1:
                return await self._reject(scope, receive, send, "host not allowed")
            if len(origins) > 1:
                return await self._reject(scope, receive, send, "origin not allowed")
            host_hdr = hosts[0] if hosts else ""
            host_allowed = _host_ok_static(host_hdr)
            if not host_allowed and _lan_opened():
                label = _host_label(host_hdr)
                if _plausible_live_host(label, allow_ts_dns=True):
                    host_allowed = await _live_host_allowed_async(label, allow_ts_dns=True)
            if not host_allowed:
                return await self._reject(scope, receive, send, "host not allowed")
            arrived_allowed, arrived_plain = _arrived_ok_static(scope)
            if not arrived_allowed and arrived_plain and _plausible_live_host(
                arrived_plain, allow_ts_dns=False
            ):
                arrived_allowed = await _live_host_allowed_async(
                    arrived_plain, allow_ts_dns=False
                )
            if not arrived_allowed:
                return await self._reject(scope, receive, send, "address not allowed")
            origin = origins[0] if origins else ""
            # The extension exception is checked ONLY after `_origin_ok` has
            # already refused, so the ordinary loopback rule is untouched and the
            # exception can only ever ADD the one pinned origin on the one path.
            if not _origin_ok(origin) and not _extension_origin_ok(
                scope.get("path", ""), origin
            ):
                return await self._reject(scope, receive, send, "origin not allowed")
            # 29-f: a FENCED program (Low, inside a fence Job) can read the
            # token and reach this port; whatever it carries, the daemon does
            # not act for it (``core/fence_callers``). Asked only while a
            # fenced program can exist, on the fence's own small pool.
            if await _fenced_caller(scope):
                from ..core.fence_callers import REFUSED as _FENCED_REFUSED

                return await self._reject(scope, receive, send, _FENCED_REFUSED)
        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send, detail: str) -> None:
        if scope.get("type") == "websocket":
            try:
                await receive()  # consume the connect before closing
            except Exception:
                pass
            await send({"type": "websocket.close", "code": 1008})
            return
        await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)


class NoStoreMiddleware:
    """``Cache-Control: no-store`` on EVERY HTTP response (v1.230.0, audit FP1).

    The dashboard used to send ``cache: "no-store"`` on every fetch, which made
    Chromium bypass its CORS *preflight* cache too — one OPTIONS per GET even
    though CORSMiddleware answers ``access-control-max-age: 600``. That option
    is gone client-side, and freshness moved HERE: without ``no-store`` on one
    side or the other, Chromium writes session JSON (client file names) into
    the Electron disk cache. Pure ASGI so streaming bodies and WebSockets pass
    untouched, and added INSIDE CORSMiddleware so the preflight it short-
    circuits keeps its max-age and stays cacheable.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        async def _send(message) -> None:  # noqa: ANN001
            if message.get("type") == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, _send)


# Paths that must work without a token even when auth is enabled:
#   - health/liveness probes (load balancers, `ironjarvis status`)
#   - the interactive API docs and their schema
#   - ``/mcp``, which carries its OWN credential (see MCP_PATH below)
# OAuth provider redirects hit /oauth/{provider}/callback and are matched
# dynamically in `_is_exempt` (the provider segment is variable).

#: The outward MCP server (v1.238.0). Spelled once, and EXEMPT — not because it
#: is public, but because the install bearer is the one credential it must
#: refuse. ``routes/mcpserver`` takes a PANE CAPABILITY token and nothing else
#: (``authorize_mcp``: no token, the install bearer and a browser pairing token
#: are each refused by their own explicit check, before anything else runs, on
#: GET, POST and DELETE alike). This middleware knows only about the install
#: bearer, so leaving ``/mcp`` covered meant a valid pane token was refused
#: BEFORE the route could look at it — and since ``desktop/main.js`` always
#: spawns the daemon with ``IRONJARVIS_TOKEN``, that is every packaged install:
#: the feature was dead in the product while 89 route tests (each on a bare
#: FastAPI with no middleware) stayed green. Measured on the real ``create_app``
#: with a token set: pane token -> 401 "missing or invalid token".
#:
#: EXACT MATCH ONLY, and that is a security property, not tidiness: ``/mcp`` is
#: a prefix of ``POST /mcp/servers``, ``PATCH /mcp/settings`` and
#: ``POST /mcp/servers/{name}/test`` in ``routes/agents.py``, which register and
#: run arbitrary commands for the daemon to execute. A ``startswith`` here would
#: hand those to any unauthenticated local caller. Same shape, same reason, as
#: the exact ``BROWSER_WS_PATH`` comparison above.
MCP_PATH = "/mcp"

#: Another computer running Iron Jarvis hands THIS one a task here (v1.357.0,
#: G61; ``agents/task_door.py``). Spelled once, EXEMPT for the same reason the
#: remote inbound leaf is: the sender holds the DOOR's own token (minted into
#: the vault, shown once), never the install bearer — and the handler verifies
#: it fail-closed (door off = 403, wrong or missing token = 401). EXACT MATCH
#: ONLY: the door's controls beside it (``/agents/task-door``, ``/enable``,
#: ``/disable``) stay guarded by the install bearer.
TASK_DOOR_PATH = "/agents/task-door/task"

#: Pairing two computers (v1.497.0; ``daemon/routes/peers.py``). The other
#: computer calls these two, and it never holds this one's install token:
#: ``/peers/pair`` is checked by the six-digit code this computer is showing
#: (one at a time, ten minutes, works once, five wrong tries end it, ten tries
#: a minute from anyone), ``/peers/unpair`` by the token this computer made
#: for that peer. EXACT MATCH ONLY: ``/peers``, ``/peers/code`` and
#: ``/peers/join`` beside them stay guarded by the install bearer.
PEER_PAIR_PATH = "/peers/pair"
PEER_UNPAIR_PATH = "/peers/unpair"

#: THE PEER DOOR (next leaps 41-a; ``peers/door.py``): the routes only a
#: paired computer's own token opens, each behind that computer's switch
#: (``peers/door.peer_for``, fail-closed: any other token is a 401 in words,
#: so the install bearer, a pane's token or a browser's never opens one).
#: Spelled once each, EXACT MATCH ONLY and for POST only (``_exempt_for``): a
#: later phase adds its route HERE. ``POST /peer/v1/allows``: the other
#: computer says what it now lets this one do (its card's switches changed).
PEER_ALLOWS_PATH = "/peer/v1/allows"
#: Next leaps 41-b: the answer to a question a task from the other computer
#: asked it (``agents/remote_ask``), behind "Send me tasks" for that computer
#: and only for a task it sent.
PEER_ANSWER_PATH = "/peer/v1/answer"
#: Next leaps 41-c: a whole chat handed over (its text parts), behind "Hand
#: me a whole chat" for that computer (``peers/hand_over_door``). Its files
#: follow in pieces: ``PUT /peer/v1/hand-over/<id>/files/<n>``, matched by
#: shape (:func:`is_peer_hand_over_piece`), PUT only.
PEER_HAND_OVER_PATH = "/peer/v1/hand-over"
PEER_DOOR_PATHS = frozenset({PEER_ALLOWS_PATH, PEER_ANSWER_PATH, PEER_HAND_OVER_PATH})
_HAND_OVER_ID = re.compile(r"^hin_[a-f0-9]{24}$")


def is_peer_hand_over_piece(path: str) -> bool:
    """``/peer/v1/hand-over/<id>/files/<n>`` with exactly one id segment in a
    hand-over id's shape and a file number of at most two digits (next leaps
    41-c)."""
    parts = str(path or "").split("/")
    return (
        len(parts) == 7
        and parts[0] == ""
        and parts[1] == "peer"
        and parts[2] == "v1"
        and parts[3] == "hand-over"
        and bool(_HAND_OVER_ID.match(parts[4]))
        and parts[5] == "files"
        and parts[6].isdigit()
        and len(parts[6]) <= 2
        and parts[6] == str(int(parts[6]))
    )


#: Next leaps 42-a ("Use my models", ``peers/model_relay``): the models this
#: computer shares with a paired one. A GET, and the only peer door that is:
#: EXACT MATCH, GET only (``_exempt_for``).
PEER_MODELS_PATH = "/peer/v1/models"
#: Next leaps 42-b: how busy this computer is, asked by a paired computer
#: with a queued task that may run here (``assignments/pool``), behind its
#: "Send me tasks" switch. A GET: EXACT MATCH, GET only (``_exempt_for``).
PEER_LOAD_PATH = "/peer/v1/load"
#: Next leaps 12-c ("Start coding work here", ``peers/code_door``): a paired
#: computer reads the folders this computer switched on for it (GET), and
#: asks for one card's facts or starts the work (POST). EXACT MATCH, each its
#: one method (``_exempt_for``).
PEER_CODE_FOLDERS_PATH = "/peer/v1/code/folders"
PEER_CODE_PATH = "/peer/v1/code"
#: Next leaps 43-c ("See and manage my models", ``peers/library_door``): a
#: paired computer reads this computer's servers and their room (GET), its
#: downloads (GET), and presses one server's library (POST). EXACT MATCH for
#: the two lists; the rest by shape (:func:`peer_library_method`).
PEER_HARDWARE_PATH = "/peer/v1/hardware"
PEER_LIBRARY_DOWNLOADS_PATH = "/peer/v1/library/downloads"
PEER_LIBRARY_PRESSES = frozenset({"size", "download", "load", "unload", "remove-card", "remove"})
_PEER_DOWNLOAD_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def peer_library_method(path: str) -> str:
    """The one method a peer-library path takes ("" = not one): the two
    lists (GET), ``/peer/v1/library/downloads/<id>/cancel`` (POST),
    ``/peer/v1/library/<server>`` (GET) and ``/peer/v1/library/<server>/<press>``
    (POST), each server id in a fleet node id's shape (next leaps 43-c)."""
    path = str(path or "")
    if path in (PEER_HARDWARE_PATH, PEER_LIBRARY_DOWNLOADS_PATH):
        return "GET"
    parts = path.split("/")
    if len(parts) < 5 or parts[:4] != ["", "peer", "v1", "library"]:
        return ""
    rest = parts[4:]
    if len(rest) == 3 and rest[0] == "downloads" and _PEER_DOWNLOAD_ID.match(rest[1]) and rest[2] == "cancel":
        return "POST"
    if not _PEER_NODE_SEGMENT.match(rest[0]) or rest[0] == "downloads":
        return ""
    if len(rest) == 1:
        return "GET"
    if len(rest) == 2 and rest[1] in PEER_LIBRARY_PRESSES:
        return "POST"
    return ""


#: Its relay: ``POST /peer/v1/models/<server>/v1/chat/completions``, one
#: server id segment (a fleet node id's shape), POST only. Matched by shape
#: (:func:`is_peer_model_relay`), never by prefix.
_PEER_NODE_SEGMENT = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")


def is_peer_model_relay(path: str) -> bool:
    """``/peer/v1/models/<server>/v1/chat/completions`` with exactly one
    server segment in a fleet node id's shape (next leaps 42-a)."""
    parts = str(path or "").split("/")
    return (
        len(parts) == 8
        and parts[0] == ""
        and parts[1] == "peer"
        and parts[2] == "v1"
        and parts[3] == "models"
        and bool(_PEER_NODE_SEGMENT.match(parts[4]))
        and parts[5] == "v1"
        and parts[6] == "chat"
        and parts[7] == "completions"
    )

_EXEMPT_EXACT = frozenset(
    {"/health", "/docs", "/openapi.json", "/redoc", MCP_PATH}
)

#: v1.358.0 (G61, lane 8E review): "Let other computers on my network reach
#: this Iron Jarvis" makes the DESKTOP spawn the daemon listening on the
#: network and marks the spawn with this variable (desktop/main.js
#: ``daemonNetwork``). The token-free reads above that carry no credential of
#: their own (``/health`` names the active project and its folder, the
#: providers and the default model; the API docs) then answer a request from
#: ANOTHER computer only with the install token — so the setting's promise,
#: "every request still needs its token", holds on the network too. A request
#: from THIS computer is unchanged (the desktop's start-up gate and the window
#: read ``/health`` without one), and a server deployment (no marker) keeps its
#: load-balancer probe exactly as before. The doors (``/mcp``, the OAuth
#: callback, Slack events, the inbound and task-door leaves) keep their own
#: credentials either way. The PEER address decides, never the Host header (a
#: client writes that).
LAN_ACCESS_ENV = "IRONJARVIS_LAN_ACCESS"
_LOCAL_ONLY_EXEMPT = frozenset({"/health", "/docs", "/openapi.json", "/redoc"})


def _lan_opened() -> bool:
    return (os.environ.get(LAN_ACCESS_ENV) or "").strip() == "1"


def _peer_is_this_computer(request: Request) -> bool:
    """True when the TCP peer is a loopback address. Starlette's TestClient
    names its peer ``testclient`` — a real socket peer is always an address,
    so no request from another machine can be named that (the ``testserver``
    rule above). Anything unreadable is NOT this computer (fail closed)."""
    client = getattr(request, "client", None)
    host = ((getattr(client, "host", "") if client else "") or "").strip().lower()
    if host == "testclient":
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


#: v1.502.0 (north-star 2.15): the answer to another computer when this Iron
#: Jarvis has no token. The words for whoever runs it; the caller sees 401.
NO_TOKEN_FROM_NETWORK = (
    "This Iron Jarvis has no token, so it only answers this PC. To let other "
    "computers reach it, set IRONJARVIS_TOKEN before starting it."
)


def _from_another_computer(request: Request) -> bool:
    """True when the TCP peer is an ADDRESS that is not this PC's loopback
    (v1.502.0). Unlike :func:`_peer_is_this_computer` this does not fail
    closed: a peer that is no address at all (``testclient``, a transport
    with no client) is not another computer's address. Only the no-token
    case reads it. Never raises."""
    client = getattr(request, "client", None)
    host = ((getattr(client, "host", "") if client else "") or "").strip().lower()
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return not bool((mapped or ip).is_loopback)


def _exempt_for(request: Request) -> bool:
    """``_is_exempt`` for THIS request: a local-only read asked from another
    computer while the desktop opened the network is not exempt."""
    path = request.url.path
    # Inbound webhooks (P0-8): external senders authenticate with HMAC
    # signatures rather than the install bearer token. Strictly exact
    # single-segment ``POST /webhooks/<slug>``; ``routes/comm_integrations.py``
    # fails closed with ``401 unsigned_rejected`` whenever ``auth_enabled()``
    # is True and no HMAC secret or valid master bearer token is presented.
    # Checked here rather than in ``_is_exempt(path)`` so bare path checks
    # never treat ``/webhooks/<slug>`` as method-independent exempt; DELETE
    # and management routes (``/webhooks``, ``/webhooks/<slug>/test``) stay
    # guarded by the install bearer token.
    if _is_inbound_webhook(path):
        return request.method == "POST"
    if not _is_exempt(path):
        return False
    # The pairing doors are POSTs. Any other method there falls through to the
    # guarded routes (DELETE /peers/{name} for a pairing called "pair").
    if path in (PEER_PAIR_PATH, PEER_UNPAIR_PATH) and request.method != "POST":
        return False
    # The peer door's routes (next leaps 41-a) are POSTs too.
    if path in PEER_DOOR_PATHS and request.method != "POST":
        return False
    # Next leaps 42-a: the shared models' list is a GET, its relay a POST.
    if path == PEER_MODELS_PATH and request.method != "GET":
        return False
    # Next leaps 42-b: how busy this computer is, a GET.
    if path == PEER_LOAD_PATH and request.method != "GET":
        return False
    # Next leaps 12-c: the folders are a GET, the card and the start a POST.
    if path == PEER_CODE_FOLDERS_PATH and request.method != "GET":
        return False
    if path == PEER_CODE_PATH and request.method != "POST":
        return False
    if is_peer_model_relay(path) and request.method != "POST":
        return False
    # Next leaps 43-c: each peer-library path takes its one method.
    wanted = peer_library_method(path)
    if wanted and request.method != wanted:
        return False
    # Next leaps 41-c: a hand-over's file pieces are PUTs.
    if is_peer_hand_over_piece(path) and request.method != "PUT":
        return False
    # The remote inbound door is a POST too (routes/agents.py); PATCH or
    # DELETE of a remote that happens to be named "inbound" stays guarded.
    if _is_remote_inbound(path) and request.method != "POST":
        return False
    if path in _LOCAL_ONLY_EXEMPT and _lan_opened() and not _peer_is_this_computer(request):
        return False
    return True


_TOKEN_ENV = "IRONJARVIS_TOKEN"


def _max_body_bytes() -> int:
    """Global request-body ceiling (default 256 MB); override IRONJARVIS_MAX_BODY_MB."""
    try:
        mb = int(os.environ.get("IRONJARVIS_MAX_BODY_MB", "256"))
    except ValueError:
        mb = 256
    return max(1, mb) * 1024 * 1024


class BodyLimitMiddleware:
    """Pure-ASGI guard: reject an HTTP request whose body exceeds the cap (413),
    so an oversized JSON/base64 body (e.g. to /documents/write or
    /documents/upload) can't OOM/fill-disk the daemon.

    TWO layers, because neither is sufficient alone:

    (a) the ``content-length`` pre-check refuses BEFORE a single byte is
        buffered — the cheapest possible refusal, and the property this class
        was written for, so it stays first;
    (b) a wrapper around ``receive`` counts bytes as they actually stream in.
        An HTTP/1.1 request using ``Transfer-Encoding: chunked`` carries NO
        content-length, so (a) found nothing, ``break``ed, and the body passed
        through UNLIMITED. Measured end to end against a real uvicorn with the
        cap at 1 MB — the SAME valid 2 MB JSON body: with ``Content-Length`` ->
        413, chunked -> **200 OK, accepted and written to disk** (v1.195.0).

    The counter never buffers: it adds ``len(body)`` and hands the message on
    unchanged, so the inner app still does its own reading and an under-cap
    request (including a multi-chunk one, and one with no body at all) is
    byte-for-byte unaffected.

    Only ``http`` scopes are wrapped — a websocket has no request body and
    lifespan carries no bytes, so both are passed straight through, the same
    scope-type discipline ``HostOriginGuardMiddleware`` above uses.
    """

    def __init__(self, app) -> None:
        self.app = app
        # Read ONCE at construction (unchanged): the cap is process-wide config,
        # and re-reading os.environ on every request is per-request work for a
        # value that cannot legitimately change mid-run.
        self.max_bytes = _max_body_bytes()

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        for k, v in scope.get("headers") or []:
            if k == b"content-length":
                try:
                    if int(v) > self.max_bytes:
                        await self._too_large(scope, send)
                        return
                except ValueError:
                    pass
                break

        seen = 0
        stop = False  # body cut short: stop pulling bytes off the wire
        refused = False  # WE answered 413; the inner app's response must not escape
        refusal_sent = False  # the 413 actually reached the transport
        started = False  # the inner app already sent http.response.start

        async def counting_receive():
            nonlocal seen, stop, refused, refusal_sent
            if stop:
                # Never touch the real receive again once we've cut the body off:
                # it would block waiting for bytes we just said we will not read.
                return {"type": "http.disconnect"}
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.max_bytes:
                    stop = True
                    if not started:
                        # `refused` must be set BEFORE the send: if _too_large
                        # gets the response START out and then fails, the inner
                        # app must still be barred from sending a second one.
                        # The cost of that ordering is that a failed refusal
                        # would look identical to a successful one, so
                        # _too_large REPORTS its own failure (see there) and
                        # tells us with `refusal_sent` whether the client was
                        # actually answered.
                        refused = True
                        refusal_sent = await self._too_large(scope, send)
                    else:
                        # A response was already in flight, so we cannot retract
                        # it with a 413 — but the truncation must not be silent
                        # (this codebase's central rule; see the _walk_files
                        # truncation note in CLAUDE.md).
                        import logging

                        logging.getLogger("iron_jarvis.daemon").warning(
                            "request body exceeded %s bytes after the response had "
                            "already started; body truncated on %s %s",
                            self.max_bytes,
                            scope.get("method", "?"),
                            scope.get("path", "?"),
                        )
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal started
            if refused:
                # We already sent the 413. A SECOND http.response.start on one
                # scope is an ASGI protocol error, so whatever the inner app
                # produces after the cut (usually a ClientDisconnect 500) is
                # dropped here rather than written to the wire.
                return
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception as exc:
            # Cutting the body short makes Starlette raise ClientDisconnect, and
            # a route parsing a truncated body can raise anything. Once we have
            # answered 413 that exception is OUR doing, so it must not reach
            # ServerErrorMiddleware and be logged/served as a 500.
            if not refused:
                raise
            import logging

            # The swallow is deliberate but never silent. The EXPECTED case (we
            # refused, the app then hit our http.disconnect) is DEBUG: it happens
            # on every single refusal, and a WARNING there would re-create the
            # log-amplification this class is supposed to prevent. The case that
            # actually costs the caller an answer — the 413 never made it out —
            # is already reported at WARNING inside _too_large, which is the only
            # place that sees it in the real stack (ErrorEnvelopeMiddleware sits
            # INSIDE us and catches such an exception before it can reach here).
            logging.getLogger("iron_jarvis.daemon").debug(
                "swallowed %s after refusing %s %s with 413 (refusal delivered: %s)",
                type(exc).__name__,
                scope.get("method", "?"),
                scope.get("path", "?"),
                refusal_sent,
            )

    async def _too_large(self, scope, send) -> bool:
        """Send the 413. Returns True iff it actually reached the transport.

        A failure here means the caller gets NO response at all, which is the
        one thing this codebase never lets happen quietly (same rule as the
        truncation note in ``_walk_files``), so it is logged with the method and
        path rather than raised: the exception would unwind through the inner
        app, where ``ErrorEnvelopeMiddleware`` would catch it and produce a 500
        that ``guarded_send`` then drops — reported nowhere.
        """

        async def _closed():  # Response.__call__ never reads it; ASGI wants one
            return {"type": "http.disconnect"}

        try:
            await JSONResponse(
                {"detail": f"request body too large (limit {self.max_bytes} bytes)"},
                status_code=413,
            )(scope, _closed, send)
        except Exception as exc:  # noqa: BLE001 — transport gone mid-refusal
            import logging

            logging.getLogger("iron_jarvis.daemon").warning(
                "could not deliver the 413 refusal on %s %s (%s: %s); the client "
                "received NO response",
                scope.get("method", "?"),
                scope.get("path", "?"),
                type(exc).__name__,
                exc,
            )
            return False
        return True


def _configured_token() -> str:
    """The active token, or ``""`` when auth is disabled."""
    return (os.environ.get(_TOKEN_ENV) or "").strip()


def auth_enabled() -> bool:
    """True when a non-empty ``IRONJARVIS_TOKEN`` is configured."""
    return bool(_configured_token())


def _is_remote_inbound(path: str) -> bool:
    """``/agents/remote/<name>/inbound`` with exactly one, non-empty name."""
    parts = path.split("/")
    return (
        len(parts) == 5
        and parts[0] == ""
        and parts[1] == "agents"
        and parts[2] == "remote"
        and bool(parts[3])
        and parts[4] == "inbound"
    )


def _is_inbound_webhook(path: str) -> bool:
    """Exact single-segment ``/webhooks/<slug>`` (strictly rejects ``/webhooks``,
    ``/webhooks/``, ``/webhooks/<slug>/test``, and traversal segments)."""
    parts = str(path or "").split("/")
    return (
        len(parts) == 3
        and parts[0] == ""
        and parts[1] == "webhooks"
        and bool(parts[2])
        and parts[2] not in (".", "..")
    )


def _is_exempt(path: str) -> bool:
    if path in _EXEMPT_EXACT:
        return True
    # The OAuth provider redirect comes from the provider's browser with no
    # Authorization header; allow /oauth/<provider>/callback through.
    if path.startswith("/oauth/") and path.endswith("/callback"):
        return True
    # Slack Events API receiver: Slack cannot carry our bearer token — its
    # REQUEST SIGNATURE is the auth (verified fail-closed in the handler with
    # the channel's signing secret; no secret configured = 403).
    if path.startswith("/comm/slack/events/"):
        return True
    # A remote agent messaging back (v1.285.0): the remote holds its OWN
    # inbound token, never the install bearer — the handler verifies it
    # fail-closed (inbound off or no vault entry = 403, wrong token = 401).
    # Exactly the ".../inbound" leaf: enable/disable beneath it stay guarded.
    # v1.499.3: EXACTLY ``/agents/remote/<name>/inbound`` (one name segment):
    # the bare ``/agents/remote/inbound`` is a remote CALLED "inbound"
    # (PATCH/DELETE beside it stay guarded), and a deeper path is no door.
    if _is_remote_inbound(path):
        return True
    # Another computer running Iron Jarvis sending a task (v1.357.0): its own
    # door token, verified fail-closed in the handler. Exactly this leaf.
    if path == TASK_DOOR_PATH:
        return True
    # Another computer pairing with this one, or ending a pairing (v1.497.0):
    # the code, or that peer's own token, verified fail-closed in the handler.
    if path in (PEER_PAIR_PATH, PEER_UNPAIR_PATH):
        return True
    # The peer door (next leaps 41-a): a paired computer's own token, checked
    # with its switch in the handler (``peers/door.peer_for``). Exactly each.
    if path in PEER_DOOR_PATHS:
        return True
    # Next leaps 42-a ("Use my models"): the shared models' list and their
    # relay, each checked by the pairing's token and its switch in the
    # handler (``peers/model_relay``). Exactly these shapes.
    if path == PEER_MODELS_PATH or is_peer_model_relay(path):
        return True
    # Next leaps 42-b: how busy this computer is, checked by the pairing's
    # token and its "Send me tasks" switch in the handler. Exactly this path.
    if path == PEER_LOAD_PATH:
        return True
    # Next leaps 12-c: a paired computer's coding work, checked by the
    # pairing's token and its "Start coding work here" switch in the handler
    # (``peers/code_door``). Exactly these two paths.
    if path in (PEER_CODE_FOLDERS_PATH, PEER_CODE_PATH):
        return True
    # Next leaps 43-c: a paired computer's library requests, checked by the
    # pairing's token and its "See and manage my models" switch in the
    # handler (``peers/library_door``). Exactly these shapes.
    if peer_library_method(path):
        return True
    # Next leaps 41-c: a hand-over's file pieces, checked by the pairing's
    # token and its "Hand me a whole chat" switch in the handler. Exactly
    # this shape.
    if is_peer_hand_over_piece(path):
        return True
    # An animated background (v1.410.0) drawn in a sandboxed <iframe>, which
    # cannot send the bearer header — and the token must never ride a URL the
    # sandboxed page can read. Exactly ``/backgrounds/<catalog id>/view``: the
    # saved, catalog-verified file under a no-network CSP; listing, download
    # and delete stay guarded.
    # DC-P0-2: avoid importing routes.backgrounds on every non-background request.
    if path.startswith("/backgrounds/"):
        from .routes.backgrounds import is_view_path

        if is_view_path(path):
            return True
    return False


def token_matches(candidate: str | None, token: str) -> bool:
    """Constant-time token compare that CANNOT RAISE on client input.

    ``hmac.compare_digest`` refuses non-ASCII ``str`` arguments with
    ``TypeError`` ("comparing strings with non-ASCII characters is not
    supported"), and ``candidate`` comes straight off the wire (an
    ``Authorization`` header or ``?token=``). Passing it in raw meant
    ``Authorization: Bearer café`` raised INSIDE the middleware, which sits
    inside CORSMiddleware — but CORS only wraps ``send`` and catches nothing, so
    the TypeError was served by Starlette's outermost ``ServerErrorMiddleware``:
    a 500 with NO ``access-control-allow-origin``, which ``lib/api.ts`` maps to
    status 0 and every page renders as "daemon offline". An attacker (or a
    mistyped accented token) could trigger that at will. Comparing BYTES makes
    every candidate comparable, so a wrong token is a plain 401 again.

    Both sides are UTF-8 encoded (not stripped/ASCII-filtered) so the comparison
    stays constant-time over the encoded forms and a legitimately non-ASCII
    configured token still matches itself.
    """
    if candidate is None:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), token.encode("utf-8"))


def _present_token(request: Request) -> str | None:
    """Extract a candidate token from the header or query string."""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    qp = request.query_params.get("token")
    if qp:
        return qp
    return None


async def _as_pc_started(request: Request, call_next) -> Response:
    """Next leaps 11-a, fourth review: a request this PC's own app made (the
    install token, or this PC with no token set) starts work a person at the
    PC started (``phone/context.PC_STARTED``), copied into every task it
    starts. Never for the phone's door (``scope["ij_phone"]``), whose
    in-process call also carries the token. A door that checks its own token
    (``_exempt_for``: a webhook, another computer) never sets it."""
    from ..phone.context import PC_STARTED

    if request.scope.get("ij_phone"):
        return await call_next(request)
    mark = PC_STARTED.set(True)
    try:
        return await call_next(request)
    finally:
        PC_STARTED.reset(mark)


async def _through_its_own_door(request: Request, call_next) -> Response:
    """Next leaps 11-a, fifth review: a request through a door that checks
    its own key (``_exempt_for``: another computer, an app's or a service's
    callback, a destination's events) is work no person at this PC started,
    and it says where it came from (``phone/context.STARTED_FROM``): a tool
    held for the PC is refused there in those words."""
    from ..phone.context import FROM_DOOR, STARTED_FROM

    mark = STARTED_FROM.set(FROM_DOOR)
    try:
        return await call_next(request)
    finally:
        STARTED_FROM.reset(mark)


class TokenAuthMiddleware:
    """Pure-ASGI middleware: require a bearer token on every HTTP request when
    one is configured (DC-P0-2 — eliminates Starlette ``BaseHTTPMiddleware``'s
    per-request task group & memory-stream wrapper on every request/SSE frame).

    The env var is read per-request (not at construction) so tests and live
    reconfiguration both work without rebuilding the app. Non-HTTP scopes
    (WebSocket, lifespan) pass straight through untouched.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        token = _configured_token()
        if not token:  # auth disabled -> open to THIS PC only (local dev)
            # v1.502.0 (north-star 2.15): with no token, a request from
            # another computer's address is refused — an Iron Jarvis served
            # on the network with no token was open to anyone on it. The
            # doors that check their own token stay reachable.
            exempt = _exempt_for(request)
            if _from_another_computer(request) and not exempt:
                await JSONResponse(
                    {"detail": NO_TOKEN_FROM_NETWORK}, status_code=401
                )(scope, receive, send)
                return
            if exempt:
                await _through_its_own_door(
                    request, lambda _req: self.app(scope, receive, send)
                )
                return
            await _as_pc_started(
                request, lambda _req: self.app(scope, receive, send)
            )
            return

        if _exempt_for(request):
            await _through_its_own_door(
                request, lambda _req: self.app(scope, receive, send)
            )
            return

        candidate = _present_token(request)
        if token_matches(candidate, token):
            await _as_pc_started(
                request, lambda _req: self.app(scope, receive, send)
            )
            return

        await JSONResponse(
            {"detail": "missing or invalid token"}, status_code=401
        )(scope, receive, send)

    async def dispatch(self, request: Request, call_next) -> Response:
        """Compatibility shim for tests invoking ``mw.dispatch(Request, call_next)``
        directly (e.g. ``test_leap11a_phone_on_its_own``)."""
        token = _configured_token()
        if not token:
            exempt = _exempt_for(request)
            if _from_another_computer(request) and not exempt:
                return JSONResponse({"detail": NO_TOKEN_FROM_NETWORK}, status_code=401)
            if exempt:
                return await _through_its_own_door(request, call_next)
            return await _as_pc_started(request, call_next)

        if _exempt_for(request):
            return await _through_its_own_door(request, call_next)

        candidate = _present_token(request)
        if token_matches(candidate, token):
            return await _as_pc_started(request, call_next)

        return JSONResponse({"detail": "missing or invalid token"}, status_code=401)


def unhandled_error_response(request: Request, exc: BaseException) -> JSONResponse:
    """The ONE 500 envelope (v1.229.0, audit Wave 3, OBS3), shared by
    ``ErrorEnvelopeMiddleware`` and app.py's backstop handler so clients see
    one contract. Mints ``err_<8 hex>``, logs the traceback under the
    configured ``ironjarvis.daemon`` tree with that id on the header line, and
    returns the same id in ``detail`` — the dashboard renders ``detail``, so
    the user can quote the id and it is greppable in the daemon log."""
    from ..core.logging import get_logger
    from ..core.trace import TRACE_HEADER, get_trace_id
    from ..detections.redact import MASK, mask

    err_id = "err_" + uuid.uuid4().hex[:8]
    trace_id = get_trace_id()
    get_logger("daemon").exception(
        "unhandled error on %s %s [%s]",
        request.method,
        request.url.path,
        err_id,
        extra={"trace_id": trace_id} if trace_id else None,
    )
    safe_msg = mask(str(exc))
    for env_key in ("IRONJARVIS_TOKEN", "IRONJARVIS_MCP_TOKEN"):
        tok = (os.environ.get(env_key) or "").strip()
        if tok and len(tok) >= 8 and tok in safe_msg:
            safe_msg = safe_msg.replace(tok, MASK)
    headers = {TRACE_HEADER: trace_id} if trace_id else None
    return JSONResponse(
        status_code=500,
        content={"detail": f"internal error [{err_id}]: {type(exc).__name__}: {safe_msg}"},
        headers=headers,
    )


_FAULT_POOL: list = []


async def record_unhandled_fault_async(request: Request, exc: BaseException) -> None:
    """Persist an unhandled HTTP exception to ``faultrecord`` off the event loop.

    Deduplicated per-request via ``request.state``, isolated onto a dedicated
    2-worker pool (never starving the default threadpool), skipped on SQLite
    lock storms, and strictly bounded so observability never masks the 500.
    """
    try:
        if "database is locked" in str(exc).lower():
            return
        state = getattr(request, "state", None)
        if state is not None and getattr(state, "_fault_recorded", False):
            return
        app = request.scope.get("app") if hasattr(request, "scope") else None
        platform = getattr(getattr(app, "state", None), "platform", None)
        engine = getattr(platform, "engine", None)
        if engine is None:
            return
        if state is not None:
            state._fault_recorded = True
        from concurrent.futures import ThreadPoolExecutor

        from ..core.faults import infer_subsystem, record_fault, top_app_frame
        from ..core.trace import get_trace_id

        if not _FAULT_POOL:
            _FAULT_POOL.append(
                ThreadPoolExecutor(max_workers=2, thread_name_prefix="ij-faults")
            )
        path = str(getattr(getattr(request, "url", None), "path", "") or "")
        method = str(getattr(request, "method", "") or "")
        frame = top_app_frame(exc)
        location = f"{method} {path}" + (f" ({frame})" if frame else "")
        tid = get_trace_id()
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(
            loop.run_in_executor(
                _FAULT_POOL[0],
                lambda: record_fault(
                    engine,
                    subsystem=infer_subsystem(path),
                    kind="unhandled_error",
                    summary=f"{type(exc).__name__}: {exc}",
                    location=location.strip(),
                    trace_id=tid,
                    severity="error",
                    details={"method": method, "path": path, "exc_type": type(exc).__name__},
                    platform=platform,
                ),
            ),
            timeout=2.0,
        )
    except Exception:  # noqa: BLE001 — fault recording never crashes error handling
        pass


class ErrorEnvelopeMiddleware:
    """Pure-ASGI middleware: turn an unhandled exception into a JSON 500
    *inside* the CORS layer (DC-P0-2 — zero ``BaseHTTPMiddleware`` task-group /
    stream-wrapping overhead on every request and SSE frame).

    THE BUG THIS FIXES (v1.151.3), which cost two rounds of the wrong
    diagnosis: FastAPI's ``@app.exception_handler(Exception)`` is served by
    Starlette's ``ServerErrorMiddleware``, which is the OUTERMOST middleware —
    outside ``CORSMiddleware``. So a 500 went back to the browser with NO
    ``access-control-allow-origin`` header. The browser then refuses to let the
    page read the response at all, ``fetch`` rejects, and ``lib/api.ts`` maps
    that to ``ApiError(status=0)`` — which every page renders as "daemon
    offline".

    Being ordinary middleware, this sits INSIDE the CORS layer (it is added
    FIRST, and ``add_middleware`` stacks outermost-last), so the response it
    produces gets decorated on the way out and the browser can read the real
    detail. ``ServerErrorMiddleware`` stays as the backstop for anything raised
    outside the middleware chain. Non-HTTP scopes pass straight through.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        from ..core.trace import (
            TRACE_HEADER,
            get_trace_id,
            reset_trace_id,
            set_trace_id,
        )

        incoming_tid = ""
        for k, v in scope.get("headers") or ():
            if k.lower() == b"x-ij-trace-id":
                if len(v) <= 128:
                    try:
                        incoming_tid = v.decode("ascii", errors="strict")
                    except UnicodeDecodeError:
                        incoming_tid = ""
                break
        trace_tok = set_trace_id(incoming_tid)
        active_tid = get_trace_id()
        response_started = False

        async def guarded_send(message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                if TRACE_HEADER not in headers:
                    headers[TRACE_HEADER] = active_tid
            await send(message)

        async def _closed():
            return {"type": "http.disconnect"}

        try:
            await self.app(scope, receive, guarded_send)
        except ClientDisconnect:
            # NOT a server error, so it must not be logged as one. The request
            # body stream ended early: either the peer really went away, or WE
            # ended it on purpose — BodyLimitMiddleware answers 413 and then
            # feeds the route an ``http.disconnect``, which is exactly what
            # Starlette raises this for. One INFO line, no traceback.
            import logging

            logging.getLogger("iron_jarvis.daemon").info(
                "client disconnected during %s %s (request body ended early)",
                scope.get("method", "?"),
                scope.get("path", "?"),
            )
            if not response_started:
                await JSONResponse(
                    status_code=499,  # nginx's "client closed request"; never a 5xx
                    content={"detail": "client disconnected"},
                    headers={TRACE_HEADER: active_tid},
                )(scope, _closed, send)
        except Exception as exc:  # noqa: BLE001 — this IS the catch-all
            # One envelope with app.py's backstop handler: an error id the
            # user can quote, logged with its traceback under the app tree.
            req = Request(scope)
            await record_unhandled_fault_async(req, exc)
            resp = unhandled_error_response(req, exc)
            if response_started:
                raise
            await resp(scope, _closed, send)
        finally:
            reset_trace_id(trace_tok)

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        """Compatibility shim for direct ``dispatch()`` callers."""
        try:
            return await call_next(request)
        except ClientDisconnect:
            import logging

            logging.getLogger("iron_jarvis.daemon").info(
                "client disconnected during %s %s (request body ended early)",
                request.method,
                request.url.path,
            )
            return JSONResponse(
                status_code=499,
                content={"detail": "client disconnected"},
            )
        except Exception as exc:  # noqa: BLE001
            await record_unhandled_fault_async(request, exc)
            return unhandled_error_response(request, exc)
