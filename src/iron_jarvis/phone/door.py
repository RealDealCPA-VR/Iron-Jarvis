"""The phone's door (next leaps 11-a): a paired phone opens the real app.

A second ``uvicorn.Server`` inside the daemon, on its own port (setting
``phone_port``, 8789 by default; never 8787 or 8788), started only while the
setting ``phone_access`` is on (off by default) and stopped when it goes off.
It binds every address and serves a request only when the socket's own local
address AND the caller are on Tailscale (``phone/network.both_ends_allowed``,
D-11.1). In order:

* ``/pair``: the door's own small page (no scripts at all) and its form post,
  checked by a pairing code of its own (``PairingCodes``: six digits, ten
  minutes, one use, five wrong tries, ten tries a minute, memory only). On
  success a ``phonedevice`` row and the cookie ``ij_phone=<id>.<key>``:
  HttpOnly, SameSite=Strict, Path=/, Secure on https, kept
  :data:`devices.IDLE_DAYS` days from its last use.
* Every other request needs that cookie, checked on every request (the key's
  hash, not switched off, not idle). No cookie: a page goes to ``/pair``,
  ``/api`` is a 401 in words, a socket is closed.
* Every request that changes something, and every socket, must carry an
  ``Origin`` equal to the door's own origin (no other site can use the
  cookie).
* ``/api/<path>`` is handed to the daemon's own app in this process, after
  ``phone/allowed.verdict`` (refused routes and the route census). The door
  drops the phone's ``Authorization``, ``Cookie``, ``Origin``, ``Host`` and
  ``Referer`` headers and any ``token`` query value, adds the install token
  inside the process and a loopback Host, and marks the request as the
  phone's (``scope["ij_phone"]`` and ``context.FROM_PHONE``). The install
  token never leaves the PC: it is never in a response (masked if a route
  ever put it in one) and never in a URL. Sockets go the same way, so
  ``/api/events`` works with the cookie alone; switching the phone off
  closes them at once.
* Everything else is a page or a file of the dashboard (127.0.0.1:8788),
  GET and HEAD only, streamed; the cookie is never forwarded. A page not yet
  checked at 390 px answers "Open this on your PC" (``allowed.page_allowed``).
* Next leaps 11-c: the files "Add to Home Screen" reads (the manifest and the
  icons, ``allowed.HOME_SCREEN_FILES``) are served without the cookie, GET
  and HEAD only; nothing else is. A request Tailscale's ``serve`` hands in
  from the secure address (``phone/secure``: both ends of the socket are
  this PC's one Tailscale address, and the Host is the recorded name,
  :func:`via_secure_address`) is https for the Origin check and the cookie.
  A page named with a query (an alert's link) asked for with no sign-in goes
  to ``/pair?why=link&next=<that page>``: the pairing page says why and
  offers "Open the page" (:func:`linked_page`: a page this door lets a phone
  open, never another site), which a browser holding the sign-in opens.
  (Review round 2) the door's own pages name the manifest, the icons and the
  app's name (:data:`APP_HEAD`), so "Add to Home Screen" on the pairing page
  gives Iron Jarvis; ``GET /pair`` from a phone this PC has signed in goes on
  to the page a link named, or to "/" while the PC shows no code.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import os
import re
import socket
from http.cookies import SimpleCookie
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, parse_qsl, quote, urlencode

from . import allowed as A
from . import devices as D
from . import network as N
from .context import as_phone

log = logging.getLogger("iron_jarvis.phone")

DEFAULT_PORT = 8789
from ..core.http import CONTROL_PORTS as RESERVED_PORTS
#: The largest pairing form read.
PAIR_MAX_BODY = 4096
#: Seconds the door waits for its server to start or stop.
START_MAX_S = 10.0
STOP_MAX_S = 5.0

Send = Callable[[dict[str, Any]], Awaitable[None]]
Receive = Callable[[], Awaitable[dict[str, Any]]]

# ----------------------------------------------------------------- the words
NOT_ON_TAILSCALE = (
    "Iron Jarvis answers your phone only through Tailscale. Turn Tailscale on on this phone, signed in "
    "to the same account as your PC, and open the address shown on your PC."
)
NO_COOKIE = "This phone is not paired with this PC. Open the pairing page and type the code shown on your PC."
SWITCHED_OFF = "This phone was switched off on your PC. To use it again, add it again on your PC."
IDLE_WORDS = (
    f"This phone has not been used for {D.IDLE_DAYS} days, so it was signed out. Add it again on your PC."
)
OTHER_ORIGIN = "That request did not come from this page, so it was refused."
NOT_SHOWING = (
    "Your PC is not showing a code. On your PC open Settings › Connections › Your phone and press Add your "
    "phone, then type the code shown there."
)
CODE_EXPIRED = "That code has run out (a code works for 10 minutes). Press Add your phone on your PC again."
CODE_WRONG = "That code is not right. Check the six digits shown on your PC."
CODE_USED_UP = "That code was typed wrong too many times and no longer works. Press Add your phone on your PC again."
TOO_MANY = "Too many tries. Wait a minute and try again."
ONLY_READS = "Your phone can only open pages here."


#: Next leaps 11-c: a link (an alert's, which always names its page with a
#: query) opened where this phone's sign-in is not: a browser of Telegram's
#: or Slack's own, or a web mail page whose link the browser opens without
#: the sign-in (it is sent only from the door's own pages). "Open the page"
#: opens the same page again from here, so a browser that holds the sign-in
#: sends it.
LINKED = (
    "This browser opened the link without this phone's sign-in. If you added the phone in this browser, "
    "press Open the page. If not, open the link in the browser you added it in (Telegram and Slack can open "
    "links in a browser of their own; their menu opens it in yours), or type a new code below."
)
OPEN_AGAIN = "Open the page"
#: ``?why=`` of a link opened without the sign-in, and the page it named.
WHY_LINK = "link"
NEXT_MAX = 600

#: What the pairing page says to a phone the door signed out.
PAIR_WHY = {D.OFF: SWITCHED_OFF, D.IDLE: IDLE_WORDS, WHY_LINK: LINKED}

#: Next leaps 11-c (review round 2): a phone this PC has signed in that opens
#: the pairing page while the PC shows a code (to sign in again, D-11.2).
#: With no code showing it goes on to Iron Jarvis instead (``PhoneDoor._pair``).
SIGNED_IN = "This phone is paired already. To sign it in again, type the new code shown on your PC."
OPEN_APP = "Open Iron Jarvis"


def linked_page(target: str) -> str:
    """``target`` when it is a page on this door a phone opens (a path with
    its query, never another site), else "". Read on both ends: the
    redirect that names it and the pairing page that links to it."""
    t = str(target or "")
    if not t or len(t) > NEXT_MAX or not t.startswith("/") or t.startswith("//") or "\\" in t:
        return ""
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in t):
        return ""
    path, _, query = t.partition("?")
    if path == "/pair" or A.is_asset(path) or path == "/api" or path.startswith("/api/"):
        return ""
    return t if A.page_allowed(path, parse_qs(query)) else ""


def why_words(why: str) -> str:
    return {D.OFF: SWITCHED_OFF, D.IDLE: IDLE_WORDS}.get(why, NO_COOKIE)


def port_problem(port: Any) -> str:
    """Words when ``port`` cannot be the door's port, else ""."""
    try:
        p = int(port)
    except (TypeError, ValueError):
        return "The phone's port must be a number."
    if isinstance(port, bool) or not 1024 <= p <= 65535:
        return "The phone's port must be between 1024 and 65535."
    if p in RESERVED_PORTS:
        return f"Port {p} is Iron Jarvis's own. Choose another port for your phone (8789 is the usual one)."
    return ""


def _install_token() -> str:
    return (os.environ.get("IRONJARVIS_TOKEN") or "").strip()


def _daemon_port() -> int:
    for name in ("IRONJARVIS_PORT", "IJ_DAEMON_PORT"):
        try:
            return int(os.environ.get(name) or "")
        except ValueError:
            continue
    return 8787


def _dashboard_port() -> int:
    try:
        return int(os.environ.get("IJ_DASHBOARD_PORT") or "8788")
    except ValueError:
        return 8788


def _header_values(scope: dict[str, Any], target: str) -> list[str]:
    """Return ALL values for *target* header in ``scope['headers']`` (C14-C7)."""
    want = target.lower()
    vals: list[str] = []
    for k, v in scope.get("headers") or []:
        try:
            name = k.decode("latin-1").lower()
            if name == want:
                vals.append(v.decode("latin-1"))
        except Exception:  # noqa: BLE001 — unreadable header still counts as malformed
            vals.append("")
    return vals


def _headers(scope: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers") or []:
        try:
            name = k.decode("latin-1").lower()
            val = v.decode("latin-1")
            if name == "cookie" and name in out:
                out[name] = f"{out[name]}; {val}"
            elif name not in out:
                # First-wins matches Starlette's Headers; duplicate Host/Origin
                # are also rejected explicitly in PhoneDoor.__call__ / origin_ok.
                out[name] = val
        except Exception:  # noqa: BLE001 — a header that cannot be read is dropped
            continue
    return out


def _cookie_value(headers: dict[str, str]) -> str:
    raw = headers.get("cookie", "")
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:  # noqa: BLE001 — an unreadable cookie is no cookie
        return ""
    morsel = jar.get(D.COOKIE)
    return morsel.value if morsel is not None else ""


def via_secure_address(scope: dict[str, Any], headers: dict[str, str], name: str) -> bool:
    """Next leaps 11-c: did this request come through the door's secure
    address (``phone/secure``)? Tailscale's ``serve`` holds the https end and
    hands each request to the door from this PC's own Tailscale address to
    that same address: both ends of the socket are ONE address on the
    allowed network (read off the socket, never a header), and the Host is
    the secure address's recorded name. A phone that dials the door itself
    comes from its own address, so a Host it sends never makes its request
    count as https."""
    want = str(name or "").strip().lower().rstrip(".")
    if not want:
        return False
    try:
        local = N.plain_ip((scope.get("server") or ("",))[0])
        remote = N.plain_ip((scope.get("client") or ("",))[0])
    except Exception:  # noqa: BLE001 — unreadable: not the secure address
        return False
    if local is None or remote is None or local != remote or not N.allowed(local):
        return False
    host = headers.get("host", "").strip().lower()
    if host.endswith(f":{443}"):
        host = host[: -len(":443")]
    return host.rstrip(".") == want


def _scheme(scope: dict[str, Any], secure: bool = False) -> str:
    return "https" if secure or scope.get("scheme") in ("https", "wss") else "http"


#: RFC 1123 hostname label (used to reject `@`, `/`, spaces, and control chars
#: in Tailscale short names and `*.ts.net` Host headers, C11-C7).
_DNS_LABEL_RX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _parse_host_header(raw_host: str) -> tuple[str, int | None, bool] | None:
    """Strictly parse an HTTP ``Host`` header into ``(host, port, is_ipv6)``.

    Returns ``None`` on malformed IPv6 brackets/trailing garbage, invalid or
    out-of-range ports (must be 1..65535), embedded ``@``/``/``/whitespace/
    control characters, or non-RFC-1123 hostname labels (C11-C7).
    """
    if not isinstance(raw_host, str):
        return None
    host = raw_host.strip().lower()
    if not host:
        return None
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch in "@/\\?#" for ch in host):
        return None

    if host.startswith("["):
        end = host.find("]")
        if end <= 1:
            return None
        inner = host[1:end]
        rest = host[end + 1 :]
        port: int | None = None
        if rest:
            if not rest.startswith(":"):
                return None
            port_str = rest[1:]
            if not (port_str.isascii() and port_str.isdigit()):
                return None
            port = int(port_str)
            if not 1 <= port <= 65535:
                return None
        if "%" in inner:
            return None
        try:
            ipaddress.IPv6Address(inner)
        except ValueError:
            return None
        return inner, port, True

    if "[" in host or "]" in host:
        return None

    port = None
    if ":" in host:
        if host.count(":") != 1:
            return None
        name, port_str = host.rsplit(":", 1)
        if not (port_str.isascii() and port_str.isdigit()):
            return None
        port = int(port_str)
        if not 1 <= port <= 65535:
            return None
    else:
        name = host

    if not name:
        return None

    # Literal IPv4 address (no trailing dot).
    if N.plain_ip(name) is not None:
        return name, port, False

    # Hostname: allow at most one optional trailing DNS root dot.
    if name.endswith("."):
        name = name[:-1]
    if not name or len(name) > 253:
        return None
    labels = name.split(".")
    if not all(_DNS_LABEL_RX.match(lbl) for lbl in labels):
        return None
    return name, port, False


def own_origin(scope: dict[str, Any], headers: dict[str, str], *, secure: bool = False) -> str:
    """The door's own origin as the phone reached it: scheme and Host
    (https when the request came through the secure address, ``secure``).
    C3-C9: strips trailing DNS dot and default port (``:443`` for https,
    ``:80`` for http) so ``origin_ok`` matches what browsers send in ``Origin``.
    C11-C7: returns ``""`` for syntactically invalid Host headers instead of
    reflecting malformed authorities."""
    parsed = _parse_host_header(headers.get("host", ""))
    if parsed is None:
        return ""
    name, port, is_ipv6 = parsed
    scheme = _scheme(scope, secure)
    default_port = 443 if scheme == "https" else 80
    authority = f"[{name}]" if is_ipv6 else name
    if port is not None and port != default_port:
        authority = f"{authority}:{port}"
    return f"{scheme}://{authority}"


def origin_ok(scope: dict[str, Any], headers: dict[str, str], *, secure: bool = False) -> bool:
    """Does this request carry the door's own Origin? Asked of every request
    that changes something and of every socket; a missing or duplicate Origin
    or Host fails (C14-C7)."""
    if len(_header_values(scope, "host")) > 1 or len(_header_values(scope, "origin")) > 1:
        return False
    origin = headers.get("origin", "").strip().rstrip("/").lower()
    mine = own_origin(scope, headers, secure=secure)
    return bool(origin) and bool(mine) and origin == mine


def host_ok(headers: dict[str, str]) -> bool:
    """Is the Host the phone dialled one of this PC's own names on the
    allowed network? An address on it (``phone/network.allowed``), a
    Tailscale name (``*.ts.net``) or a one-word name (Tailscale's short
    names). Anything else, such as another site's name pointed at this PC's
    address, is refused."""
    parsed = _parse_host_header(headers.get("host", ""))
    if parsed is None:
        return False
    name, _port, is_ipv6 = parsed
    if is_ipv6 or N.plain_ip(name) is not None:
        return N.allowed(name)
    if name.endswith(".ts.net"):
        return len(name) > len(".ts.net")
    return "." not in name


def set_cookie_header(scope: dict[str, Any], value: str, *, secure: bool = False) -> tuple[bytes, bytes]:
    # P1-2: SameSite=Lax lets top-level alert/deep-link navigations from
    # Telegram/Slack/email carry the session cookie without forcing a re-pair,
    # while strict origin_ok() enforces CSRF defense on every mutating method
    # (POST/PUT/PATCH/DELETE) and every WebSocket.
    parts = [f"{D.COOKIE}={value}", "HttpOnly", "SameSite=Lax", "Path=/",
             f"Max-Age={D.IDLE_DAYS * 86400}"]
    if _scheme(scope, secure) == "https":
        parts.append("Secure")
    return b"set-cookie", "; ".join(parts).encode("latin-1")


def clear_cookie_header() -> tuple[bytes, bytes]:
    return b"set-cookie", f"{D.COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0".encode("latin-1")


class _Masker:
    """Replaces the install token with stars, same length, wherever a
    message leaving the door would carry it (H-6: EVERY string and bytes
    value of the message, so a header, a body chunk, a socket frame's text
    or bytes, a close frame's reason and a refused socket's answer alike;
    the token as written and as JSON writes it inside a string).

    A response body arrives in chunks: :meth:`chunk` holds back only the
    tail of a chunk that could be the start of the token (the longest tail
    that is a proper prefix of one of its forms) until the next chunk, so a
    token split across two chunks is masked too, and a chunk that ends in
    anything else (a streamed event's blank line) leaves at once; the last
    chunk lets everything go."""

    #: The ASGI keys that are the protocol's own, never data.
    _PROTOCOL = frozenset({"type"})
    #: Message types whose headers never carry a cookie to the phone.
    _HEADED = frozenset({"http.response.start", "websocket.accept", "websocket.http.response.start"})

    def __init__(self, token: str) -> None:
        import json

        self.text = token or ""
        forms = {self.text}
        if self.text:
            forms.add(json.dumps(self.text)[1:-1])
            forms.add(json.dumps(self.text, ensure_ascii=False)[1:-1])
        self.texts = sorted((f for f in forms if f), key=len, reverse=True)
        self.raws = [f.encode("utf-8") for f in self.texts]
        self.raw = self.raws[0] if self.raws else b""
        self._held = b""

    def bytes(self, data: bytes) -> bytes:
        for raw in self.raws:
            if raw in data:
                data = data.replace(raw, b"*" * len(raw))
        return data

    def str(self, data: str) -> str:
        for text in self.texts:
            if text in data:
                data = data.replace(text, "*" * len(text))
        return data

    def value(self, v: Any) -> Any:
        """``v`` masked: a string, bytes, or a list, tuple or dict of them
        (a header list), deep; anything else as it is."""
        if isinstance(v, str):
            return self.str(v)
        if isinstance(v, (bytes, bytearray, memoryview)):
            return self.bytes(bytes(v))
        if isinstance(v, tuple):
            return tuple(self.value(x) for x in v)
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        return v

    def _start_of_token(self, data: bytes) -> int:
        """How many bytes at the end of ``data`` could be the start of the
        token: the longest tail that is a proper prefix of one of its forms
        (0 when none is)."""
        best = 0
        for raw in self.raws:
            for k in range(min(len(raw) - 1, len(data)), best, -1):
                if data.endswith(raw[:k]):
                    best = k
                    break
        return best

    def chunk(self, data: bytes, more: bool) -> bytes:
        """One body chunk, masked, with only the tail a token could start in
        held back until the next chunk (nothing when ``more`` is False). A
        chunk whose end cannot start the token leaves whole and at once, so
        a streamed reply or an approval card is never held for the next
        chunk (review 1: a fixed hold-back of the token's length held every
        streamed event until the next one)."""
        data = self.bytes(self._held + bytes(data or b""))
        self._held = b""
        if more:
            keep = self._start_of_token(data)
            if keep:
                data, self._held = data[:-keep], data[-keep:]
        return data

    def message(self, message: dict[str, Any]) -> dict[str, Any]:
        """A whole ASGI message leaving the door, masked: a set-cookie of
        the app's is dropped from its headers; a response body goes through
        :meth:`chunk`; every other string or bytes value is masked."""
        t = message.get("type")
        out: dict[str, Any] = {}
        for k, v in message.items():
            if k in self._PROTOCOL:
                out[k] = v
            elif k == "headers" and t in self._HEADED:
                out[k] = [(hk, self.bytes(bytes(hv))) for hk, hv in (v or [])
                          if bytes(hk).lower() != b"set-cookie"]
            elif k == "body" and t in ("http.response.body", "websocket.http.response.body"):
                out[k] = self.chunk(v or b"", bool(message.get("more_body")))
            else:
                out[k] = self.value(v)
        return out


#: H-6: ASGI extensions the door never offers the app inside: a response
#: sent as a path or a file handle would leave without passing the masker.
_UNMASKED_EXTENSIONS = frozenset({"http.response.pathsend", "http.response.zerocopysend"})


# ----------------------------------------------------------------- the pages
#: The door's own pages send a Referer to the door only, never off-site. Not
#: ``no-referrer``: under it a browser's form post carries ``Origin: null``,
#: and the pairing form (which must carry the door's own Origin) could never
#: be sent from a real phone (second review; ``tests/test_leap11a_phone_real
#: _browser.py`` submits the real form in a real browser).
REFERRER_POLICY = b"same-origin"

_STYLE = (
    "body{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:#070809;color:#e8eaed}"
    "main{max-width:26rem;margin:0 auto;padding:2rem 1.25rem}h1{font-size:1.35rem;margin:0 0 1rem}"
    "label{display:block;margin:1rem 0 .35rem;font-size:.95rem}"
    "input{box-sizing:border-box;width:100%;font:inherit;padding:.7rem .8rem;border-radius:.6rem;"
    "border:1px solid #3a3f47;background:#111317;color:inherit}"
    "button,a.b{display:inline-block;margin-top:1.25rem;font:inherit;padding:.7rem 1.1rem;border-radius:.6rem;"
    "border:0;background:#e8eaed;color:#070809;text-decoration:none}"
    "p.w{color:#f4b4b4}p.q{color:#a9aeb6;font-size:.95rem}"
)


#: Next leaps 11-c (review round 2): the door's own pages name the app for
#: "Add to Home Screen" as the dashboard's pages do (``dashboard/app/
#: layout.tsx``): the manifest (its start page is "/"), the icons and the
#: app's name. An iPhone opens every site added to its home screen as an
#: app, starting where the manifest says (without one: the page it was added
#: from), so a phone that adds the pairing page gets "Iron Jarvis" with its
#: icon, opening Iron Jarvis; a phone this PC has signed in that reaches
#: ``/pair`` anyway goes on to the app (``PhoneDoor._pair``). Each file named
#: here is one the door serves without the cookie
#: (``allowed.HOME_SCREEN_FILES``; ``tests/test_leap11c_home_screen.py``).
APP_NAME = "Iron Jarvis"
APP_HEAD = (
    "<link rel=\"manifest\" href=\"/manifest.webmanifest\">"
    "<link rel=\"icon\" href=\"/icon.svg\" type=\"image/svg+xml\">"
    "<link rel=\"apple-touch-icon\" href=\"/apple-touch-icon.png\" sizes=\"180x180\">"
    f"<meta name=\"application-name\" content=\"{APP_NAME}\">"
    f"<meta name=\"apple-mobile-web-app-title\" content=\"{APP_NAME}\">"
    "<meta name=\"apple-mobile-web-app-capable\" content=\"yes\">"
    "<meta name=\"mobile-web-app-capable\" content=\"yes\">"
    "<meta name=\"theme-color\" content=\"#070809\">"
)
#: The door's own pages run no script and load only the app's manifest and
#: icons from the door itself (a manifest a CSP blocks is never read).
PAGE_CSP = (
    b"default-src 'none'; style-src 'unsafe-inline'; manifest-src 'self'; img-src 'self'; "
    b"form-action 'self'; frame-ancestors 'none'"
)


def _page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<meta name=\"referrer\" content=\"same-origin\"><title>{html.escape(title)}</title>{APP_HEAD}"
        f"<style>{_STYLE}</style></head><body><main>{body}</main></body></html>"
    ).encode("utf-8")


def pair_page(words: str = "", again: str = "", signed_in: bool = False, next_path: str = "") -> bytes:
    """The pairing page: the six digits and a name for the phone. No script.
    ``again`` (11-c): the page a link named, offered as "Open the page" (a
    plain link from the door's own page, so a browser that holds the sign-in
    sends it). ``next_path`` (P1-2): validated destination carried across
    ``POST /pair`` as a hidden field so deep links survive pairing.
    ``signed_in`` (11-c review round 2): a phone this PC has
    signed in reached it while the PC shows a code: it may type the code to
    sign in again (D-11.2), or open Iron Jarvis."""
    warn = f"<p class=\"w\" role=\"alert\">{html.escape(words)}</p>" if words else ""
    target = linked_page(again)
    carry_next = linked_page(next_path) or target
    hidden_next = (
        f"<input type=\"hidden\" name=\"next\" value=\"{html.escape(carry_next, quote=True)}\">"
        if carry_next
        else ""
    )
    back = (f"<p><a class=\"b\" href=\"{html.escape(target, quote=True)}\">{html.escape(OPEN_AGAIN)}</a></p>"
            if target else "")
    if signed_in:
        back += (f"<p class=\"q\">{html.escape(SIGNED_IN)}</p>"
                 f"<p><a class=\"b\" href=\"/\">{html.escape(OPEN_APP)}</a></p>")
    return _page(
        "Pair this phone with Iron Jarvis",
        "<h1>Pair this phone with Iron Jarvis</h1>"
        "<p class=\"q\">Type the six digits shown on your PC, in Settings › Connections › Your phone.</p>"
        f"{warn}{back}<form method=\"post\" action=\"/pair\">"
        f"{hidden_next}"
        "<label for=\"code\">Code from your PC</label>"
        "<input id=\"code\" name=\"code\" inputmode=\"numeric\" autocomplete=\"one-time-code\" maxlength=\"9\" required>"
        "<label for=\"name\">Name this phone</label>"
        f"<input id=\"name\" name=\"name\" maxlength=\"{D.NAME_MAX}\" placeholder=\"Phone\">"
        "<button type=\"submit\">Pair</button></form>",
    )


#: A dashboard page sent in a compression the door cannot read (and so
#: cannot mask): refused, never passed on.
PAGE_UNREADABLE = "Iron Jarvis could not check that page for your phone. Open it on your PC."


def on_your_pc_page() -> bytes:
    """A page that has not been checked at 390 px yet."""
    return _page(
        A.ON_YOUR_PC,
        f"<h1>{A.ON_YOUR_PC}</h1>"
        "<p class=\"q\">This page has not been checked on a phone yet, so it opens on your PC only.</p>"
        "<a class=\"b\" href=\"/chat\">Back to chat</a>",
    )


# ----------------------------------------------------------------- the server
def _quiet_server_class() -> Any:
    import uvicorn

    class _Server(uvicorn.Server):
        """The door's server: it never takes the process's signals (the
        daemon's own server does) and never reconfigures logging."""

        def capture_signals(self):  # type: ignore[override]
            import contextlib

            return contextlib.nullcontext()

    return _Server


class PhoneDoor:
    """The phone's door and its server. One per daemon (``platform.phone_door``)."""

    def __init__(self, platform: Any, app: Any, *, tick: Callable[..., None] | None = None) -> None:
        from ..peers.codes import PairingCodes

        self.platform = platform
        self.app = app
        self.matcher = A.RouteMatcher(app)
        #: The phone's own pairing code (separate from the paired computers').
        self.codes = PairingCodes()
        self._tick = tick
        self._apply_lock = asyncio.Lock()
        self._server: Any = None
        self._task: asyncio.Task[Any] | None = None
        self._sock: socket.socket | None = None
        self._http: Any = None
        self.port: int | None = None
        #: Why the door could not start, in words ("" = it is fine).
        self.error = ""

    # -------------------------------------------------------------- state
    def store(self) -> D.PhoneDevices:
        return D.store_for(self.platform)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done() and self._server is not None

    def wanted(self) -> tuple[bool, int]:
        cfg = getattr(self.platform, "config", None)
        on = bool(getattr(cfg, "phone_access", False))
        try:
            port = int(getattr(cfg, "phone_port", DEFAULT_PORT) or DEFAULT_PORT)
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        return on, port

    def view(self) -> dict[str, Any]:
        on, port = self.wanted()
        return {"on": on, "running": self.running, "port": self.port or port, "error": self.error}

    # -------------------------------------------------------------- start/stop
    async def apply(self) -> None:
        """Bring the door in line with the settings: start it when
        ``phone_access`` is on, stop it when off, restart it on a new port.
        One at a time. Never raises."""
        async with self._apply_lock:
            try:
                on, port = self.wanted()
                if self.running and (not on or port != self.port):
                    await self._stop()
                if on and not self.running:
                    await self._start(port)
                if not on:
                    self.error = ""
                    self._report(None)
            except Exception as exc:  # noqa: BLE001 — a door that fails says so on its card
                log.warning("the phone's door could not be changed", exc_info=True)
                self.error = "The door for your phone could not start. Restart Iron Jarvis and try again."
                self._report(exc)

    def _report(self, exc: BaseException | None) -> None:
        tick = self._tick
        if tick is None:
            return
        try:
            on, _port = self.wanted()
            if not on:
                tick("phone_door", None)
            elif exc is None and self.running:
                tick("phone_door", True)
            else:
                tick("phone_door", False, exc or RuntimeError(self.error or "not running"))
        except Exception:  # noqa: BLE001 — reporting never breaks the door
            pass

    async def _start(self, port: int) -> None:
        problem = port_problem(port)
        if problem:
            self.error = problem
            self._report(RuntimeError(problem))
            return
        try:
            sock = await asyncio.to_thread(_bind, port)
        except OSError:
            self.error = (
                f"Another program is using port {port}, so your phone cannot reach Iron Jarvis. Choose another "
                "port for your phone in Settings › Connections › Your phone."
            )
            self._report(RuntimeError(self.error))
            return
        # The paired phones are read into memory before the first request
        # (the store itself is built in the thread too: it creates its table).
        await asyncio.to_thread(lambda: self.store().list())
        # 11-c: the secure address's record too, so a request read on the
        # loop never waits for its file (``_via_secure``), and P2-5: re-validate
        # the target IP against live Tailscale addresses on start.
        from . import secure as S

        await asyncio.to_thread(S.recorded, self.platform)
        await asyncio.to_thread(S.revalidate_target, self.platform)
        import httpx
        import uvicorn

        bind_host = "::" if sock.family == socket.AF_INET6 else "0.0.0.0"
        config = uvicorn.Config(
            self, host=bind_host, port=port, lifespan="off", log_config=None, access_log=False,
            proxy_headers=False, server_header=False, date_header=False, ws_max_size=16 * 1024 * 1024,
        )
        server = _quiet_server_class()(config)
        from ..core import http as _http

        self._http = _http.async_client(
            base_url=f"http://127.0.0.1:{_dashboard_port()}",
            timeout=httpx.Timeout(30.0),
            follow_redirects=False,
            trust_env=False,
        )

        async def _serve() -> None:
            try:
                await server.serve(sockets=[sock])
            except (SystemExit, KeyboardInterrupt):  # uvicorn exits on a failed start
                log.warning("the phone's door stopped while starting")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("the phone's door stopped", exc_info=True)

        self._server, self._sock, self.port = server, sock, port
        self._task = asyncio.create_task(_serve(), name="phone-door")
        waited = 0.0
        while not server.started and not self._task.done() and waited < START_MAX_S:
            await asyncio.sleep(0.05)
            waited += 0.05
        if not server.started:
            await self._stop()
            self.error = "The door for your phone could not start. Restart Iron Jarvis and try again."
            self._report(RuntimeError(self.error))
            return
        self.error = ""
        self._report(None)
        log.info("the phone's door is open on port %s (Tailscale only)", port)

    async def _stop(self) -> None:
        server, task, sock, http = self._server, self._task, self._sock, self._http
        self._server = self._task = self._sock = self._http = None
        self.port = None
        # Every phone socket is closed first: uvicorn waits for them otherwise.
        try:
            store = await asyncio.to_thread(self.store)
            closers: list[Callable[[], None]] = []
            for phone in await asyncio.to_thread(store.list):
                closers += await asyncio.to_thread(_take_sockets, store, phone["id"])
            D.close_all(closers)
        except Exception:  # noqa: BLE001
            log.debug("closing the phone sockets failed", exc_info=True)
        if server is not None:
            server.should_exit = True
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=STOP_MAX_S)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                if server is not None:
                    server.force_exit = True
                task.cancel()
                try:
                    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=STOP_MAX_S)
                except Exception:  # noqa: BLE001
                    pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if http is not None:
            try:
                await http.aclose()
            except Exception:  # noqa: BLE001
                pass

    async def stop(self) -> None:
        """Close the door (the daemon is going down). Never raises."""
        async with self._apply_lock:
            try:
                await self._stop()
            except Exception:  # noqa: BLE001
                log.debug("stopping the phone's door failed", exc_info=True)

    async def revalidate_secure(self) -> dict[str, Any]:
        """P2-5: re-validate ``phone_secure_address.json`` target IP against
        live Tailscale addresses (called on wake/sync). Off-loop, never raises."""
        from . import secure as S

        return await asyncio.to_thread(S.revalidate_target, self.platform)

    async def switch_off(self, phone_id: str) -> dict[str, Any] | None:
        """Switch one phone off and close its open sockets at once."""
        view, closers = await asyncio.to_thread(lambda: self.store().switch_off(phone_id))
        D.close_all(closers)
        return view

    async def remove(self, phone_id: str) -> dict[str, Any] | None:
        view, closers = await asyncio.to_thread(lambda: self.store().remove(phone_id))
        D.close_all(closers)
        return view

    # -------------------------------------------------------------- ASGI
    async def __call__(self, scope: dict[str, Any], receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return
        if not N.both_ends_allowed(scope):
            await _refuse(scope, receive, send, 403, NOT_ON_TAILSCALE)
            return
        # C14-C7: reject duplicate Host or Origin headers unconditionally before
        # any validation or forwarding (RFC 9110 §7.2 / Fetch standard).
        if len(_header_values(scope, "host")) != 1:
            await _refuse(scope, receive, send, 403, NOT_ON_TAILSCALE)
            return
        if len(_header_values(scope, "origin")) > 1:
            await _refuse(scope, receive, send, 403, OTHER_ORIGIN)
            return
        headers = _headers(scope)
        if not host_ok(headers):
            # A page of another site that points its own name at this PC's
            # address (DNS rebinding) is refused before anything is read.
            await _refuse(scope, receive, send, 403, NOT_ON_TAILSCALE)
            return
        path = scope.get("path") or "/"
        method = scope.get("method", "GET") if kind == "http" else "WS"
        # 11-c: a request Tailscale's ``serve`` handed in from the secure
        # address is https for the Origin check and the cookie.
        secure = self._via_secure(scope, headers)
        if kind == "websocket":
            # C7-C10: route every WebSocket scope through `_socket()` before
            # HTTP-only routes like `/pair` so WS `/pair` closes cleanly with
            # `websocket.close(1008)` instead of emitting `http.response.*`.
            cookie = _cookie_value(headers)
            await self._socket(scope, receive, send, headers, cookie, path, secure)
            return
        if path == "/pair":
            await self._pair(scope, receive, send, headers, method, secure)
            return
        if method in ("GET", "HEAD") and path in A.HOME_SCREEN_FILES:
            # 11-c: the icon and the app's name, for "Add to Home Screen":
            # served without the cookie (a phone asks for them without it),
            # and nothing else is (``allowed.HOME_SCREEN_FILES``).
            await self._page(scope, receive, send, headers, method, path, [])
            return
        cookie = _cookie_value(headers)
        address = _caller_address(scope, headers, secure)
        seen, renew = await asyncio.to_thread(lambda: _check_and_touch(self.store(), cookie, address))
        phone_id, why = seen.id, seen.why
        if not phone_id:
            # A cookie this PC does not know is cleared; a switched-off or idle
            # phone keeps its cookie, so each later visit still says why.
            await self._no_cookie(scope, receive, send, path, why, bool(cookie) and why == D.NONE)
            return
        if method not in ("GET", "HEAD", "OPTIONS") and not origin_ok(scope, headers, secure=secure):
            await _json(send, 403, {"detail": OTHER_ORIGIN, "code": A.CODE})
            return
        extra = [set_cookie_header(scope, cookie, secure=secure)] if renew else []
        if path == "/api" or path.startswith("/api/"):
            await self._api(scope, receive, send, path[4:] or "/", seen, extra)
            return
        await self._page(scope, receive, send, headers, method, path, extra)

    def _via_secure(self, scope: dict[str, Any], headers: dict[str, str]) -> bool:
        """11-c: did this request come through the secure address? Asked
        only when both ends of the socket are one address (Tailscale's own
        hand-in), so the record is not read for a phone's own requests."""
        try:
            local = N.plain_ip((scope.get("server") or ("",))[0])
            remote = N.plain_ip((scope.get("client") or ("",))[0])
        except Exception:  # noqa: BLE001
            return False
        if local is None or local != remote:
            return False
        from . import secure as S

        return via_secure_address(scope, headers, S.recorded_name(self.platform, self.port))

    # -------------------------------------------------------------- /pair
    async def _pair(self, scope, receive, send, headers, method, secure=False) -> None:  # noqa: ANN001
        query = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
        if method in ("GET", "HEAD"):
            # A phone the door signed out comes back here as ``?why=off`` or
            # ``?why=idle`` (``_no_cookie``) and is told why.
            why = (query.get("why") or [""])[-1]
            # 11-c: a link opened without the sign-in (``?why=link``) is
            # offered again as "Open the page" (only a page this door lets
            # a phone open, ``linked_page``).
            raw_next = (query.get("next") or [""])[-1]
            again = raw_next if why == WHY_LINK else ""
            next_target = linked_page(raw_next)
            # 11-c review round 2: a phone this PC has signed in goes on to
            # Iron Jarvis (a home-screen entry that starts at /pair opens the
            # app): to the page a link named, else to "/" while the PC shows
            # no code. While it shows one, the form stays, so a paired phone
            # can type it to sign in again (D-11.2), with "Open Iron Jarvis".
            signed_in = False
            cookie = _cookie_value(headers)
            if cookie:
                address = _caller_address(scope, headers, secure)
                seen, renew = await asyncio.to_thread(lambda: _check_and_touch(self.store(), cookie, address))
                if seen.id:
                    target = linked_page(again) or next_target
                    if target or self.codes.active() is None:
                        extra = [set_cookie_header(scope, cookie, secure=secure)] if renew else []
                        await _see_other(send, target or "/", extra)
                        return
                    signed_in = True
            # Why a phone was signed out is never said to one that is signed in.
            words = "" if signed_in else PAIR_WHY.get(why, "")
            await _html(send, 200, pair_page(words, again=again, signed_in=signed_in, next_path=next_target))
            return
        if method != "POST":
            await _html(send, 405, pair_page(ONLY_READS))
            return
        if not origin_ok(scope, headers, secure=secure):
            await _html(send, 403, pair_page(OTHER_ORIGIN))
            return
        if not self.codes.take_try():
            await _html(send, 429, pair_page(TOO_MANY))
            return
        raw = await _read_body(receive, PAIR_MAX_BODY)
        if raw is None:
            await _html(send, 413, pair_page("That was too long."))
            return
        try:
            form = {k: v[-1] for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items()}
        except Exception:  # noqa: BLE001
            form = {}
        # P1-2: carry a validated deep-link destination through POST /pair.
        dest_next = linked_page(form.get("next") or (query.get("next") or [""])[-1])
        from ..peers import codes as C

        verdict = self.codes.check(form.get("code"))
        if verdict != C.OK:
            if verdict == C.USED_UP:
                await self._publish("phone.code_ended", {"why": "wrong_tries"})
            words = {C.NO_CODE: NOT_SHOWING, C.EXPIRED: CODE_EXPIRED, C.USED_UP: CODE_USED_UP}.get(verdict, CODE_WRONG)
            await _html(send, 401 if verdict == C.WRONG else 403, pair_page(words, next_path=dest_next))
            return
        address = _caller_address(scope, headers, secure)
        held = _cookie_value(headers)
        agent = headers.get("user-agent", "")

        def _sign_in() -> tuple[dict[str, Any], str, bool, list[Callable[[], None]]]:
            # 11-b (D-11.2): a phone that is still paired and types a new code
            # SIGNS IN AGAIN (its row, its name, a new key, its sign-in now);
            # any other phone is paired as a new one. One step each, under
            # the store's lock.
            # C6-C8: sign_in_again returns closers for sockets opened under the
            # rotated cookie so they are revoked immediately.
            again = self.store().sign_in_again(held, user_agent=agent, address=address) if held else None
            if again is not None:
                return again[0], again[1], True, again[2]
            made = self.store().add(form.get("name"), user_agent=agent, address=address)
            return made[0], made[1], False, []

        try:
            view, value, again, closers = await asyncio.to_thread(_sign_in)
        except D.PhoneError as exc:
            await _html(send, 409, pair_page(str(exc), next_path=dest_next))
            return
        if closers:
            D.close_all(closers)
        if again:
            await self._publish("phone.changed", {"phone_id": view["id"], "what": "signed_in"})
        else:
            await self._publish("phone.paired", {"phone_id": view["id"], "name": view["name"]})
        await _see_other(send, dest_next or "/chat", extra=[set_cookie_header(scope, value, secure=secure)])

    async def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            await self.platform.event_bus.publish(kind, payload)
        except Exception:  # noqa: BLE001 — the pairing stands either way
            log.debug("could not publish %s", kind, exc_info=True)

    async def _no_cookie(self, scope, receive, send, path, why, clear) -> None:  # noqa: ANN001
        words = why_words(why)
        if path == "/api" or path.startswith("/api/"):
            await _json(send, 401, {"detail": words, "code": "phone_signed_out"},
                        extra=[clear_cookie_header()] if clear else [])
            return
        if A.is_asset(path):
            await _plain(send, 401, words)
            return
        query = (scope.get("query_string") or b"").decode("latin-1")
        target = linked_page(f"{path}?{query}") if query else ""
        if why in (D.OFF, D.IDLE):
            # C2-50: preserve alert deep-link destination alongside why=idle/off.
            next_qs = f"&next={quote(target, safe='')}" if target else ""
            where = f"/pair?why={why}{next_qs}".encode("latin-1")
        elif target:
            # 11-c: a page named with a query (an alert's link) opened with
            # no sign-in: the pairing page says why and offers it again.
            where = f"/pair?why={WHY_LINK}&next={quote(target, safe='')}".encode("latin-1")
        else:
            where = b"/pair"
        await send({
            "type": "http.response.start", "status": 303,
            "headers": [(b"location", where),
                        (b"cache-control", b"no-store"), (b"content-length", b"0"),
                        *([clear_cookie_header()] if clear else [])],
        })
        await send({"type": "http.response.body", "body": b""})

    # -------------------------------------------------------------- /api
    def _inner_scope(self, scope: dict[str, Any], inner: str, phone_id: str) -> dict[str, Any]:
        drop = {b"authorization", b"cookie", b"origin", b"host", b"referer", b"forwarded",
                b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto", b"x-real-ip"}
        headers = [(k, v) for k, v in (scope.get("headers") or []) if k.lower() not in drop]
        headers.append((b"host", f"127.0.0.1:{_daemon_port()}".encode("latin-1")))
        token = _install_token()
        if token:
            headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
        try:
            pairs = parse_qsl((scope.get("query_string") or b"").decode("latin-1"), keep_blank_values=True)
        except Exception:  # noqa: BLE001
            pairs = []
        query = urlencode([(k, v) for k, v in pairs if k.lower() != "token"]).encode("latin-1")
        out = {k: v for k, v in scope.items() if k not in ("app", "router", "endpoint", "route", "path_params")}
        ext = scope.get("extensions")
        if isinstance(ext, dict):
            out["extensions"] = {k: v for k, v in ext.items() if k not in _UNMASKED_EXTENSIONS}
        out.update({
            "path": inner, "raw_path": inner.encode("utf-8"), "root_path": "", "query_string": query,
            "headers": headers, "server": ("127.0.0.1", _daemon_port()), "client": ("127.0.0.1", 0),
            "scheme": "ws" if scope.get("type") == "websocket" else "http", "state": {}, "ij_phone": phone_id,
        })
        return out

    async def _api(self, scope, receive, send, inner, seen, extra) -> None:  # noqa: ANN001
        phone_id = seen.id
        verdict, body = A.verdict(self.matcher, "http", scope.get("method", "GET"), inner)
        if verdict != "ok":
            await _json(send, 403, body or A.not_yet())
            return
        mask = _Masker(_install_token())

        async def _send(message: dict[str, Any]) -> None:
            message = mask.message(message)
            if message.get("type") == "http.response.start":
                message = {**message, "headers": list(message.get("headers") or []) + list(extra)}
            await send(message)

        # 11-b: the phone's name and whether its sign-in is under a day old
        # (D-11.2) ride beside its id, read with the cookie in one step.
        with as_phone(phone_id, seen.name, seen.fresh):
            await self.app(self._inner_scope(scope, inner, phone_id), receive, _send)

    # -------------------------------------------------------------- sockets
    async def _socket(self, scope, receive, send, headers, cookie, path, secure=False) -> None:  # noqa: ANN001
        if not (path == "/api" or path.startswith("/api/")):
            await _refuse(scope, receive, send, 403, ONLY_READS)
            return
        if not origin_ok(scope, headers, secure=secure):
            await _refuse(scope, receive, send, 403, OTHER_ORIGIN)
            return
        inner = path[4:] or "/"
        verdict, _body = A.verdict(self.matcher, "websocket", "WS", inner)
        if verdict != "ok":
            await _refuse(scope, receive, send, 403, A.NOT_YET)
            return
        mask = _Masker(_install_token())
        loop = asyncio.get_running_loop()
        killed = asyncio.Event()
        send_lock = asyncio.Lock()
        state = {"accepted": False, "closed": False}

        async def _send(message: dict[str, Any]) -> None:
            async with send_lock:
                if state["closed"]:
                    if message.get("type") == "websocket.close":
                        return
                    raise OSError("this phone was switched off")
                t = message.get("type")
                # Every frame leaves masked: text, bytes, a close's reason,
                # a refused socket's answer (H-6).
                message = mask.message(message)
                if t == "websocket.accept":
                    state["accepted"] = True
                elif t == "websocket.close":
                    state["closed"] = True
                await send(message)

        async def _close_now() -> None:
            killed.set()
            async with send_lock:
                if state["closed"]:
                    return
                state["closed"] = True
                try:
                    await send({"type": "websocket.close", "code": 1008})
                except Exception:  # noqa: BLE001 — already gone
                    pass

        def closer() -> None:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_close_now()))

        address = _caller_address(scope, headers, secure)
        phone_id, why, number = await asyncio.to_thread(lambda: self.store().admit_socket(cookie, closer))
        if not phone_id:
            await _refuse(scope, receive, send, 403, why_words(why))
            return
        # C4-4C-8: guard touch(), who(), and self.app(...) under the same
        # try/finally so any error or cancellation after admit_socket drops
        # the registered closer from row.sockets.
        try:
            await asyncio.to_thread(lambda: self.store().touch(phone_id, address))
            # 11-b: the phone's name for the socket's own work. Its sign-in is
            # never "under a day old" here: a socket can stay open for hours, past
            # the phone's day (D-11.2), and no card is answered on one (a card is
            # answered by a POST, which reads the sign-in with its own cookie
            # check). Fails closed.
            seen = await asyncio.to_thread(lambda: self.store().who(cookie))

            async def _receive() -> dict[str, Any]:
                if killed.is_set():
                    return {"type": "websocket.disconnect", "code": 1008}
                got = asyncio.ensure_future(receive())
                stop = asyncio.ensure_future(killed.wait())
                try:
                    done, _ = await asyncio.wait({got, stop}, return_when=asyncio.FIRST_COMPLETED)
                except asyncio.CancelledError:
                    got.cancel()
                    stop.cancel()
                    raise
                if got in done:
                    stop.cancel()
                    return got.result()
                got.cancel()
                return {"type": "websocket.disconnect", "code": 1008}

            with as_phone(phone_id, seen.name if seen.id == phone_id else "", False):
                await self.app(self._inner_scope(scope, inner, phone_id), _receive, _send)
        finally:
            await asyncio.to_thread(lambda: self.store().drop_socket(phone_id, number))

    # -------------------------------------------------------------- pages
    async def _page(self, scope, receive, send, headers, method, path, extra) -> None:  # noqa: ANN001
        if method not in ("GET", "HEAD"):
            await _plain(send, 405, ONLY_READS)
            return
        # C6-C6: reject non-canonical paths (dot-segments, backslashes, double
        # slashes, percent-encoded traversal) BEFORE allowlist checks and
        # proxying so httpx RFC-3986 normalization cannot bypass PHONE_PAGES.
        if not A.is_canonical_path(path):
            await _html(send, 400, on_your_pc_page(), extra=extra)
            return
        query = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
        if not A.is_asset(path) and not A.page_allowed(path, query):
            await _html(send, 200, on_your_pc_page(), extra=extra)
            return
        http = self._http
        if http is None:
            await _plain(send, 503, "Iron Jarvis is starting. Try again in a moment.")
            return
        drop = {"cookie", "authorization", "host", "origin", "referer", "connection", "keep-alive",
                "proxy-authorization", "te", "upgrade", "forwarded", "x-forwarded-for", "x-forwarded-host",
                "x-forwarded-proto", "accept-encoding"}
        fwd = {k: v for k, v in headers.items() if k not in drop}
        # Plain bytes only: the masker cannot read a compressed body (H-6
        # review 1: the phone's Accept-Encoding was passed on, so a gzip page
        # left unmasked).
        fwd["accept-encoding"] = "identity"
        qs = (scope.get("query_string") or b"").decode("latin-1")
        url = path + (f"?{qs}" if qs else "")
        try:
            req = http.build_request(method, url, headers=fwd)
            resp = await http.send(req, stream=True)
        except Exception:  # noqa: BLE001 — the dashboard is down or starting
            await _plain(send, 502, "Iron Jarvis's pages are not answering yet. Try again in a moment.")
            return
        try:
            hop = {b"connection", b"keep-alive", b"transfer-encoding", b"te", b"trailer", b"upgrade",
                   b"set-cookie", b"proxy-authenticate"}
            # A dashboard that compresses anyway: read it decoded and send it
            # plain, so the masker sees every byte; a compression the door
            # cannot read is refused, never passed on (fail closed).
            codings = [c.strip().lower() for c in resp.headers.get("content-encoding", "").split(",")]
            codings = [c for c in codings if c and c != "identity"]
            if any(c not in ("gzip", "deflate") for c in codings):
                await _plain(send, 502, PAGE_UNREADABLE)
                return
            encoded = bool(codings)
            if encoded:
                hop = hop | {b"content-encoding", b"content-length"}
            out: list[tuple[bytes, bytes]] = []
            for k, v in resp.headers.raw:
                kl = k.lower()
                if kl in hop:
                    continue
                if kl == b"location":
                    v = _local_location(v)
                out.append((kl, v))
            # The dashboard's answer is masked too (H-6: no page carries the
            # install token today; if one ever did, it would not leave: the
            # door asks for plain bytes, decodes a gzip or deflate answer and
            # refuses any other compression).
            mask = _Masker(_install_token())
            started = mask.message({"type": "http.response.start", "status": resp.status_code, "headers": out})
            await send({**started, "headers": list(started["headers"]) + list(extra)})
            if method == "HEAD":
                await send({"type": "http.response.body", "body": b""})
                return
            async for chunk in (resp.aiter_bytes() if encoded else resp.aiter_raw()):
                await send(mask.message({"type": "http.response.body", "body": chunk, "more_body": True}))
            await send(mask.message({"type": "http.response.body", "body": b""}))
        finally:
            await resp.aclose()


# --------------------------------------------------------------------- helpers
def _bind(port: int) -> socket.socket:
    """The door's listening socket on every address (BLOCKING): prefers
    dual-stack IPv6 (``::`` with ``IPV6_V6ONLY=0``, serving both Tailscale
    IPv4 and ``fd7a:115c:a1e0::/48`` IPv6), with graceful fallback to IPv4
    ``0.0.0.0`` when IPv6 dual-stack is unavailable. Raises OSError when the
    port is taken."""
    import errno as _errno

    v6_unsupported = {
        getattr(_errno, name, None)
        for name in (
            "EAFNOSUPPORT", "EPROTONOSUPPORT", "EOPNOTSUPP", "ENOPROTOOPT", "EINVAL",
            "WSAEAFNOSUPPORT", "WSAEPROTONOSUPPORT", "WSAEOPNOTSUPP", "WSAENOPROTOOPT", "WSAEINVAL",
        )
    } - {None}

    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        sock6: socket.socket | None = None
        try:
            sock6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            if os.name == "nt":
                sock6.setsockopt(
                    socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", 0) or socket.SO_REUSEADDR, 1
                )
            else:
                sock6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock6.bind(("::", int(port)))
            sock6.listen(64)
            sock6.setblocking(False)
            return sock6
        except OSError as exc:
            if sock6 is not None:
                try:
                    sock6.close()
                except OSError:
                    pass
            if exc.errno not in v6_unsupported:
                raise

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", 0) or socket.SO_REUSEADDR, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", int(port)))
        sock.listen(64)
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


def _caller_address(scope: dict[str, Any], headers: dict[str, str], secure: bool) -> str:
    """The phone's address for "last used from": the caller's own (read off
    the socket). 11-c: through the secure address (``secure``: the request
    came from this PC's own Tailscale proxy, both ends of the socket one
    address, ``via_secure_address``) the caller is this PC itself, so the
    phone's Tailscale address Tailscale names in ``X-Forwarded-For`` is used,
    only when it is on the allowed network. H-24: the LAST address there,
    the one that proxy wrote; anything before it the phone may have sent."""
    own = str((scope.get("client") or ("",))[0] or "")
    if not secure:
        return own
    last = headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return last if last and N.allowed(last) else own


def _check_and_touch(store: D.PhoneDevices, cookie: str, address: str) -> tuple[D.Seen, bool]:
    """BLOCKING: ``(who the cookie is, cookie renewed)``. 11-b: the phone's
    name and whether its sign-in is under a day old are read with the cookie
    in one step (``PhoneDevices.who``)."""
    seen = store.who(cookie)
    if not seen.id:
        return seen, False
    return seen, store.touch(seen.id, address)


def _take_sockets(store: D.PhoneDevices, phone_id: str) -> list[Callable[[], None]]:
    with store._lock:  # noqa: SLF001 — the store's own lock, the same step as a switch-off
        row = (store._rows or {}).get(phone_id)  # noqa: SLF001
        if row is None:
            return []
        closers = list(row.sockets.values())
        row.sockets.clear()
        return closers


def _local_location(value: bytes) -> bytes:
    """A redirect the dashboard sent with its own loopback address is made
    relative, so the phone stays on the door."""
    text = value.decode("latin-1")
    for prefix in (f"http://127.0.0.1:{_dashboard_port()}", f"http://localhost:{_dashboard_port()}"):
        if text.startswith(prefix):
            text = text[len(prefix):] or "/"
            break
    return text.encode("latin-1")


async def _read_body(receive: Receive, cap: int) -> bytes | None:
    data = bytearray()
    while True:
        message = await receive()
        if message.get("type") == "http.disconnect":
            break
        data += message.get("body") or b""
        if len(data) > cap:
            return None
        if not message.get("more_body"):
            break
    return bytes(data)


async def _json(send: Send, status: int, body: dict[str, Any], extra: list[tuple[bytes, bytes]] | None = None) -> None:
    import json

    raw = json.dumps(body).encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode()),
                            (b"cache-control", b"no-store"), *(extra or [])]})
    await send({"type": "http.response.body", "body": raw})


async def _html(send: Send, status: int, raw: bytes, extra: list[tuple[bytes, bytes]] | None = None) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/html; charset=utf-8"),
                            (b"content-length", str(len(raw)).encode()), (b"cache-control", b"no-store"),
                            (b"x-frame-options", b"DENY"), (b"referrer-policy", REFERRER_POLICY),
                            (b"content-security-policy", PAGE_CSP),
                            *(extra or [])]})
    await send({"type": "http.response.body", "body": raw})


#: Every printable ASCII letter: kept as it is in a Location header.
_URL_SAFE = "".join(chr(c) for c in range(0x21, 0x7F))


async def _see_other(send: Send, where: str, extra: list[tuple[bytes, bytes]] | None = None) -> None:
    """A 303 to ``where``: a path on this door (the caller checks it), any
    letter outside plain ASCII percent-encoded."""
    loc = quote(where, safe=_URL_SAFE).encode("ascii")
    await send({"type": "http.response.start", "status": 303,
                "headers": [(b"location", loc), (b"cache-control", b"no-store"),
                            (b"content-length", b"0"), *(extra or [])]})
    await send({"type": "http.response.body", "body": b""})


async def _plain(send: Send, status: int, words: str) -> None:
    raw = words.encode("utf-8")
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(raw)).encode()), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": raw})


async def _refuse(scope: dict[str, Any], receive: Receive, send: Send, status: int, words: str) -> None:
    if scope.get("type") == "websocket":
        try:
            await receive()  # the connect, before the close
        except Exception:  # noqa: BLE001
            pass
        await send({"type": "websocket.close", "code": 1008})
        return
    if (scope.get("path") or "").startswith("/api"):
        await _json(send, status, {"detail": words, "code": A.CODE})
        return
    await _plain(send, status, words)
