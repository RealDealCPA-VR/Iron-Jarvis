"""Sign in to an extension reached by its address, in the user's own browser
(next leaps 45-a, idea 45 "Any extension with one sign-in", master plan R3.28).

Paste a hosted extension's address, press "Sign in with <company>", press
Allow on that company's own page, and its tools are listed: no token to copy,
no developer app to register. This is the standard MCP sign-in (OAuth 2.1 with
PKCE), done by Iron Jarvis itself:

* **Discovery** (:func:`discover`). The extension's 401 names its sign-in
  description (``WWW-Authenticate: Bearer resource_metadata=…``; used only
  when it is the extension's own origin), else the well-known addresses are
  asked (``/.well-known/oauth-protected-resource``,
  path first). That description names the sign-in server, whose own
  description is read next (``/.well-known/oauth-authorization-server``, then
  OpenID's). EVERY fetch is bounded (:data:`FETCH_TIMEOUT_S`, the whole
  discovery :data:`DISCOVERY_BUDGET_S`, :data:`BODY_MAX` bytes), runs off the
  event loop (the routes are sync ``def`` s on the worker pool; the transport
  calls run on ``asyncio.to_thread``), follows a redirect only to the SAME
  host and only for a read, and goes only to ``https`` (plain ``http`` only on
  this PC's own loopback, and only for an extension that is itself on it).
  What it reads is DATA: only named fields of the right type are used, never
  shown to a model, and the one name shown on screen (the company) comes from
  the sign-in page's HOST, never from the server's own words.
* **Registration** (:func:`begin`). Iron Jarvis registers itself with that
  server (dynamic client registration, RFC 7591) with the redirect
  ``http://127.0.0.1:<port>/oauth/mcp-<name>/callback`` (exempt from the
  install token by its path, ``daemon/auth._is_exempt``) and PKCE (S256); the
  resource is named on every request (RFC 8707). A server that takes only a
  client id document (D-45.1) is given :data:`CLIENT_ID_DOCUMENT_URL`, once
  :data:`CLIENT_ID_DOCUMENT_PUBLISHED` says the owner has published it.
* **The token and the client id live ONLY in the vault**:
  ``mcp.<name>.oauth`` (the token) and ``mcp.<name>.oauth.client`` (the client
  id, any client secret, the endpoints). The stored row names the first one
  only (``auth: {oauth: "mcp.<name>.oauth", company: "<Company>"}``). Neither
  is ever a tool argument, a log line, an event or an error message; the one
  answer that carries the client id is the sign-in address itself, because
  the company's page needs it (a client id is public by design, RFC 6749
  §2.2), and that address never carries a token.
* **Renewal** (:class:`TokenSource`). The transport asks for the token on
  every call; one about to run out (:data:`REFRESH_SKEW_S`) is renewed first,
  ONE renewal at a time per extension (a second caller waits and reads the
  renewed one). A 401 during use gets one renewal and one repeat of the call
  (``client.HttpTransport.request``); a renewal that fails says "needs you to
  sign in again" with the same press, never a silent stall.
* **A stray request never ends a sign-in** (``docs/rules/connections.md``):
  a callback whose state is not a pending one of THIS extension is refused and
  every pending sign-in keeps waiting; a sign-in older than
  :data:`PENDING_TTL_S` is refused in words.

Nothing here logs, returns or raises a token, a refresh token or a client
secret. Time is read through :data:`_clock` (tests inject it).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets as _secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

from ..core.logging import get_logger
from .client import SIGN_IN_AGAIN, SIGN_IN_FIRST, SignInNeeded

log = get_logger("mcp.sign_in")

# --------------------------------------------------------------------------- #
# Bounds and names.
# --------------------------------------------------------------------------- #
#: One fetch (read or send) may take at most this long; connecting at most
#: :data:`CONNECT_TIMEOUT_S`.
FETCH_TIMEOUT_S = 10.0
CONNECT_TIMEOUT_S = 5.0
#: The whole discovery (every description it reads) may take at most this long.
DISCOVERY_BUDGET_S = 20.0
#: An answer larger than this is refused, never read whole.
BODY_MAX = 256 * 1024
#: Same-host redirects followed for one read, at most.
REDIRECTS_MAX = 3
#: A sign-in left unfinished this long is refused when it comes back (the
#: provider sign-in's own limit, ``connections.registry._OAUTH_PENDING_TTL``).
PENDING_TTL_S = 600.0
#: Sign-ins waiting at once, at most (the oldest is dropped past this).
PENDING_MAX = 32
#: A token that runs out within this many seconds is renewed before use.
REFRESH_SKEW_S = 60.0
#: A discovery is reused by the press for this long after the add made it.
DISCOVERY_TTL_S = 600.0

#: How Iron Jarvis names itself to a sign-in server.
CLIENT_NAME = "Iron Jarvis"
#: D-45.1: the small public file on the project's own website that describes
#: Iron Jarvis to a sign-in server that wants one (an OAuth client id
#: metadata document): only the app's name and its sign-in return address
#: (:func:`client_id_document` writes it). Publishing it is the OWNER's step
#: (the website is another repository): until then this stays False and such
#: a server is answered with :data:`DOCUMENT_NOT_PUBLISHED`.
CLIENT_ID_DOCUMENT_URL = "https://realdealcpa.ai/IJ/oauth/client.json"
CLIENT_ID_DOCUMENT_PUBLISHED = False
#: The return address that file names: one path for every extension (a
#: public file cannot list each extension's own), the sign-in's state says
#: which extension it was. The port is the desktop app's; RFC 8252 §7.3 lets a
#: loopback address take any port, so the portless form is listed too.
DOCUMENT_CALLBACK_PATH = "/oauth/mcp/callback"
DOCUMENT_REDIRECTS = (
    f"http://127.0.0.1:8787{DOCUMENT_CALLBACK_PATH}",
    f"http://127.0.0.1{DOCUMENT_CALLBACK_PATH}",
)

#: The words a person reads (one sentence each; ``{company}`` filled in).
NO_BROWSER_SIGN_IN = (
    "This extension does not offer a sign-in in your browser. Add its key or token instead: "
    "Edit on its row in Tools."
)
NO_REGISTRATION = (
    "{company}'s sign-in needs an app registered with {company} first, which Iron Jarvis cannot do "
    "by itself. Add the extension's key or token instead: Edit on its row in Tools."
)
DOCUMENT_NOT_PUBLISHED = (
    "{company}'s sign-in asks for Iron Jarvis's public description, which is not published yet. "
    "Add the extension's key or token instead: Edit on its row in Tools."
)
NO_PKCE = (
    "{company}'s sign-in does not offer the protected kind of browser sign-in Iron Jarvis uses, so "
    "it does not sign in there. Add the extension's key or token instead: Edit on its row in Tools."
)
EXPIRED = "This sign-in took longer than 10 minutes, so it was not finished. Press Sign in with {company} again."
DENIED = "You did not allow it on {company}'s page, so nothing was signed in. Press Sign in with {company} to try again."
REFUSED_BY_PAGE = "{company}'s page did not sign you in ({code}). Press Sign in with {company} to try again."
NOT_FINISHED = "{company} did not finish the sign-in ({code}). Press Sign in with {company} to try again."
STRAY = (
    "This sign-in was not started by Iron Jarvis, or it has already finished. Go back to Iron Jarvis "
    "and press Sign in there."
)
OTHER_HOST = (
    "The sign-in server sent Iron Jarvis to another address ({host}), which it does not follow. "
    "Add the extension's key or token instead: Edit on its row in Tools."
)
NOT_SAFE = (
    "The sign-in uses an address that is not a secure web address ({host}), so Iron Jarvis does not "
    "use it. Add the extension's key or token instead: Edit on its row in Tools."
)
UNREACHABLE = "{host} could not be reached to sign in ({why}). Check the connection and press Sign in again."
NOT_SIGNED_IN = "Not signed in yet."


class SignInError(Exception):
    """A sign-in that cannot go on, said in one sentence a person can act on
    (``words``). ``status`` is the HTTP status the route answers with. The
    words never carry a token, a client secret or the server's own text."""

    def __init__(self, words: str, *, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = int(status)


class StraySignIn(SignInError):
    """A callback whose state is not a pending sign-in of this extension: it
    is refused and every pending sign-in keeps waiting."""

    def __init__(self) -> None:
        super().__init__(STRAY, status=400)


#: The clock every expiry is read from (seconds since the epoch). Tests set it.
_clock: Callable[[], float] = time.time


def token_name(name: str) -> str:
    """The vault row of extension *name*'s token."""
    return f"mcp.{name}.oauth"


def client_name(name: str) -> str:
    """The vault row of extension *name*'s client id (and secret, endpoints)."""
    return f"mcp.{name}.oauth.client"


def redirect_for(name: str, port: int) -> str:
    """The return address of a sign-in registered by Iron Jarvis itself."""
    return f"http://127.0.0.1:{int(port)}/oauth/mcp-{name}/callback"


def document_redirect(port: int) -> str:
    """The return address of a sign-in made with the public description."""
    return f"http://127.0.0.1:{int(port)}{DOCUMENT_CALLBACK_PATH}"


def client_id_document() -> dict[str, Any]:
    """D-45.1: the public description to publish at
    :data:`CLIENT_ID_DOCUMENT_URL` (an OAuth client id metadata document):
    the app's name and its sign-in return address, plus the fields that say it
    is a public client that signs in with a code (no secret)."""
    return {
        "client_id": CLIENT_ID_DOCUMENT_URL,
        "client_name": CLIENT_NAME,
        "redirect_uris": list(DOCUMENT_REDIRECTS),
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


# --------------------------------------------------------------------------- #
# Addresses.
# --------------------------------------------------------------------------- #
def _is_loopback_host(host: str | None) -> bool:
    h = (host or "").strip("[]").lower()
    return h in ("localhost", "::1") or h.startswith("127.")


def is_loopback_url(url: str) -> bool:
    try:
        return _is_loopback_host(urlparse(str(url)).hostname)
    except ValueError:
        return False


def _host_of(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlparse(str(url))
    port = p.port
    if port is None:
        port = 443 if p.scheme == "https" else 80 if p.scheme == "http" else None
    return (p.scheme.lower(), (p.hostname or "").lower(), port)


def _same_origin(a: str, b: str) -> bool:
    try:
        return _origin(a) == _origin(b)
    except ValueError:
        return False


def _check_url(url: str, *, allow_http: bool) -> str:
    """*url* when it is one Iron Jarvis may fetch for a sign-in: ``https``, or
    ``http`` to this PC's own loopback when *allow_http* (an extension that is
    itself on this PC), with no name or password in it; else
    :class:`SignInError`."""
    try:
        p = urlparse(str(url))
        host = p.hostname or ""
        has_userinfo = bool(p.username or p.password)
    except ValueError:
        raise SignInError(NOT_SAFE.format(host="an unreadable address")) from None
    if has_userinfo or not host:
        raise SignInError(NOT_SAFE.format(host=host or "an unreadable address"))
    if p.scheme == "https":
        return str(url)
    if p.scheme == "http" and allow_http and _is_loopback_host(host):
        return str(url)
    raise SignInError(NOT_SAFE.format(host=host))


def resource_of(url: str) -> str:
    """The extension's address as the resource a token is issued for (RFC
    8707): its scheme and host in lower case, its path, no query, no part
    after ``#``, no trailing ``/``."""
    p = urlparse(str(url))
    netloc = (p.hostname or "").lower()
    if p.port is not None:
        netloc = f"{netloc}:{p.port}"
    path = p.path.rstrip("/")
    return urlunparse((p.scheme.lower(), netloc, path, "", "", ""))


def covers(resource: str, url: str) -> bool:
    """True when a token for *resource* may be sent to *url*: the same origin,
    and *url*'s path is the resource's path or under it."""
    if not resource or not _same_origin(resource, url):
        return False
    base = urlparse(resource).path.rstrip("/")
    path = urlparse(url).path.rstrip("/")
    return path == base or path.startswith(base + "/") or base == ""


_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu", "ne", "or"})


def company_of(url_or_host: str) -> str:
    """The company a sign-in page belongs to, from its HOST only (the server's
    own words never name it): ``mcp.notion.com`` -> "Notion",
    ``login.example.co.uk`` -> "Example"; an address on this PC is "this PC"."""
    host = _host_of(url_or_host) if "://" in str(url_or_host) else str(url_or_host or "").lower()
    host = host.strip("[]")
    if not host:
        return "the extension"
    if _is_loopback_host(host):
        return "this PC"
    if re.fullmatch(r"[0-9.]+|[0-9a-f]*:[0-9a-f:]*", host):
        return host
    labels = [x for x in host.split(".") if x]
    if len(labels) >= 2:
        labels = labels[:-1]
        if len(labels) >= 2 and labels[-1] in _SECOND_LEVEL:
            labels = labels[:-1]
    word = re.sub(r"[^a-z0-9-]", "", labels[-1] if labels else host)[:40]
    return (word[:1].upper() + word[1:]) if word else "the extension"


# --------------------------------------------------------------------------- #
# One bounded fetch.
# --------------------------------------------------------------------------- #
def _remaining(deadline: float | None) -> float:
    if deadline is None:
        return FETCH_TIMEOUT_S
    return max(0.0, deadline - time.monotonic())


def _fetch(
    method: str,
    url: str,
    *,
    allow_http: bool,
    form: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    deadline: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """``(status, the JSON object answered)`` for one request, bounded in time
    and size. A read follows at most :data:`REDIRECTS_MAX` redirects, each to
    the SAME scheme, host and port; a send follows none. Every address passes
    :func:`_check_url`. A body that is not a JSON object reads as ``{}``.
    Raises :class:`SignInError` (no server text in it) when the address is
    refused, the server cannot be reached or the answer is too large."""
    import httpx  # lazy, as the transport does

    current = _check_url(url, allow_http=allow_http)
    send_headers = {"Accept": "application/json", **dict(headers or {})}
    for _hop in range(REDIRECTS_MAX + 1):
        left = _remaining(deadline)
        if left <= 0:
            raise SignInError(UNREACHABLE.format(host=_host_of(current), why="it took too long"), status=504)
        bound = min(FETCH_TIMEOUT_S, left)
        loopback = is_loopback_url(current)
        try:
            with httpx.Client(
                follow_redirects=False,
                timeout=httpx.Timeout(bound, connect=min(CONNECT_TIMEOUT_S, bound)),
                # A loopback sign-in server is never reached through a proxy.
                trust_env=not loopback,
            ) as client:
                kwargs: dict[str, Any] = {"headers": send_headers}
                if form is not None:
                    kwargs["data"] = form
                if body is not None:
                    kwargs["json"] = body
                with client.stream(method, current, **kwargs) as response:
                    status = int(response.status_code)
                    if 300 <= status < 400:
                        location = response.headers.get("location") or ""
                        nxt = urljoin(current, location) if location else ""
                        if method.upper() != "GET" or not nxt or not _same_origin(nxt, current):
                            raise SignInError(
                                OTHER_HOST.format(host=_host_of(nxt) or "an unnamed address"), status=502
                            )
                        current = _check_url(nxt, allow_http=allow_http)
                        continue
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > BODY_MAX:
                            raise SignInError(
                                UNREACHABLE.format(host=_host_of(current), why="its answer was too large"),
                                status=502,
                            )
        except SignInError:
            raise
        except httpx.TimeoutException:
            raise SignInError(
                UNREACHABLE.format(host=_host_of(current), why="it did not answer in time"), status=504
            ) from None
        except httpx.HTTPError as exc:
            raise SignInError(
                UNREACHABLE.format(host=_host_of(current), why=type(exc).__name__), status=502
            ) from None
        try:
            data = json.loads(bytes(raw).decode("utf-8", "replace")) if raw else {}
        except ValueError:
            data = {}
        return status, (data if isinstance(data, dict) else {})
    raise SignInError(OTHER_HOST.format(host=_host_of(current)), status=502)


# --------------------------------------------------------------------------- #
# Discovery.
# --------------------------------------------------------------------------- #
_CHALLENGE_PARAM = re.compile(r'([A-Za-z_][A-Za-z0-9_-]{0,40})\s*=\s*(?:"((?:[^"\\]|\\.){0,2000})"|([^\s,"]{0,2000}))')


def parse_challenge(header: str) -> dict[str, str]:
    """The parameters of a ``WWW-Authenticate: Bearer …`` header (the
    server's words: data). Linear, bounded to 2000 characters."""
    text = str(header or "")[:2000]
    m = re.search(r"(?i)\bbearer\b", text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for key, quoted, bare in _CHALLENGE_PARAM.findall(text[m.end():]):
        value = quoted if quoted else bare
        out.setdefault(key.lower(), value.replace('\\"', '"'))
    return out


@dataclass
class Discovery:
    """What the extension's sign-in descriptions said (fields of the right
    type only)."""

    server_url: str
    resource: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str = ""
    document_ok: bool = False
    scope: str = ""
    company: str = ""
    at: float = field(default_factory=lambda: _clock())


def _well_known(base: str, suffix: str) -> list[str]:
    """The well-known addresses for *base* (path inserted first, then the
    root), as RFC 8414 / RFC 9728 name them."""
    p = urlparse(base)
    root = urlunparse((p.scheme, p.netloc, "", "", "", ""))
    path = p.path.rstrip("/")
    out = []
    if path:
        out.append(f"{root}/.well-known/{suffix}{path}")
    out.append(f"{root}/.well-known/{suffix}")
    return out


def _str_field(data: dict[str, Any], key: str, limit: int = 2000) -> str:
    value = data.get(key)
    return value.strip()[:limit] if isinstance(value, str) else ""


def _same_issuer(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def _scope_words(value: Any) -> str:
    """Scope names (space separated), each plain, at most 20 of them."""
    words = value.split() if isinstance(value, str) else value if isinstance(value, list) else []
    kept = [w for w in words if isinstance(w, str) and re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]{1,200}", w)]
    return " ".join(kept[:20])


def discover(server_url: str, challenge: str = "", *, deadline: float | None = None) -> Discovery:
    """Read the extension's sign-in description and its sign-in server's
    description (see the module doc). Raises :class:`SignInError` with the
    words to show when there is no browser sign-in, or it cannot be used."""
    deadline = deadline if deadline is not None else time.monotonic() + DISCOVERY_BUDGET_S
    allow_http = is_loopback_url(server_url)
    _check_url(server_url, allow_http=allow_http)
    params = parse_challenge(challenge)
    candidates: list[str] = []
    named = params.get("resource_metadata", "")
    if named and not _same_origin(named, server_url):
        # The extension's own words may name only its own address: Iron
        # Jarvis is never steered to fetch another host's (or this network's)
        # address by them; the well-known addresses below are asked instead.
        named = ""
    if named:
        candidates.append(named)
    candidates += [u for u in _well_known(server_url, "oauth-protected-resource") if u not in candidates]
    prm: dict[str, Any] | None = None
    for url in candidates:
        try:
            status, data = _fetch("GET", url, allow_http=allow_http, deadline=deadline)
        except SignInError as exc:
            if url == named:
                raise  # the server NAMED it: a refusal there is the answer
            if exc.status == 504:
                raise
            continue
        servers = data.get("authorization_servers")
        if status == 200 and isinstance(servers, list) and servers:
            prm = data
            break
    if prm is not None:
        resource = _str_field(prm, "resource") or resource_of(server_url)
        if not covers(resource, server_url):
            # RFC 9728 §3.3: a description for another address is not used.
            raise SignInError(OTHER_HOST.format(host=_host_of(resource) or "another address"), status=502)
        issuers = [s for s in prm.get("authorization_servers") or [] if isinstance(s, str) and s.strip()]
        issuer = issuers[0].strip() if issuers else ""
        scope = _scope_words(params.get("scope")) or _scope_words(prm.get("scopes_supported"))
    else:
        # An extension built to the older MCP sign-in (2025-03-26): its own
        # address is its sign-in server.
        p = urlparse(server_url)
        issuer = urlunparse((p.scheme, p.netloc, "", "", "", ""))
        resource = resource_of(server_url)
        scope = _scope_words(params.get("scope"))
    if not issuer:
        raise SignInError(NO_BROWSER_SIGN_IN)
    _check_url(issuer, allow_http=allow_http)
    meta: dict[str, Any] | None = None
    # RFC 8414 §3.1 and OpenID's: the path inserted, then OpenID's path
    # appended (for an issuer with no path these are the two root ones).
    meta_urls = _well_known(issuer, "oauth-authorization-server")[:1] + _well_known(issuer, "openid-configuration")[:1]
    ipath = urlparse(issuer).path.rstrip("/")
    if ipath:
        meta_urls.append(f"{issuer.rstrip('/')}/.well-known/openid-configuration")
    for url in meta_urls:
        try:
            status, data = _fetch("GET", url, allow_http=allow_http, deadline=deadline)
        except SignInError as exc:
            if exc.status == 504:
                raise
            continue
        if status == 200 and _str_field(data, "authorization_endpoint") and _str_field(data, "token_endpoint"):
            meta = data
            break
    if meta is None or not _str_field(meta, "issuer"):
        raise SignInError(NO_BROWSER_SIGN_IN)
    if not _same_issuer(_str_field(meta, "issuer"), issuer):
        # RFC 8414 §3.3: a description that names another issuer is not used.
        raise SignInError(OTHER_HOST.format(host=_host_of(_str_field(meta, "issuer")) or "another address"), status=502)
    authorize = _check_url(_str_field(meta, "authorization_endpoint"), allow_http=allow_http)
    token_url = _check_url(_str_field(meta, "token_endpoint"), allow_http=allow_http)
    register = _str_field(meta, "registration_endpoint")
    if register:
        register = _check_url(register, allow_http=allow_http)
    company = company_of(authorize)
    methods = meta.get("code_challenge_methods_supported")
    if not (isinstance(methods, list) and "S256" in methods):
        # The MCP sign-in requires PKCE; a server that does not say it offers
        # S256 is not used (MCP authorization, "Authorization Code Protection").
        raise SignInError(NO_PKCE.format(company=company))
    return Discovery(
        server_url=str(server_url),
        resource=resource,
        issuer=issuer,
        authorization_endpoint=authorize,
        token_endpoint=token_url,
        registration_endpoint=register,
        document_ok=meta.get("client_id_metadata_document_supported") is True,
        scope=scope,
        company=company,
    )


# --------------------------------------------------------------------------- #
# The vault.
# --------------------------------------------------------------------------- #
class _ResolverVault:
    """A read-only stand-in when only a resolver (``name -> value``) is in
    hand: the token is read, and a renewal cannot be written back."""

    def __init__(self, resolver: Callable[[str], Any]) -> None:
        self._resolver = resolver

    def get_oauth(self, name: str) -> dict | None:
        try:
            raw = self._resolver(name)
        except Exception:  # noqa: BLE001 — a vault miss reads as absent
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def set_oauth(self, name: str, token: dict, description: str = "") -> None:
        raise SignInError(SIGN_IN_AGAIN, status=503)

    def delete(self, name: str) -> bool:
        return False


#: The vault bound by the platform (``platform.build_platform``): the
#: fallback when a transport is built from a bare resolver.
_VAULT: Any = None


def bind(vault: Any) -> None:
    """Bind the platform's vault (``secrets.SecretsManager``)."""
    global _VAULT
    _VAULT = vault


def vault_from(resolver: Any) -> Any:
    """The vault behind *resolver* (``platform.secrets.get``'s manager), the
    bound one, or a read-only stand-in."""
    owner = getattr(resolver, "__self__", None)
    if owner is not None and callable(getattr(owner, "get_oauth", None)) and callable(getattr(owner, "set_oauth", None)):
        return owner
    if _VAULT is not None:
        return _VAULT
    return _ResolverVault(resolver) if callable(resolver) else None


def _get(vault: Any, name: str) -> dict | None:
    try:
        data = vault.get_oauth(name) if vault is not None else None
    except Exception:  # noqa: BLE001 — an unreadable row reads as absent
        return None
    return data if isinstance(data, dict) else None


def signed_in(vault: Any, name: str) -> bool:
    """True when the vault holds a token for extension *name*."""
    tok = _get(vault, token_name(name))
    return bool(tok and tok.get("access_token"))


def sign_in_host(vault: Any, name: str) -> str:
    """The host extension *name* renews its sign-in at ("" when it is not
    signed in): what "Sending outside this PC" names beside its address."""
    if not signed_in(vault, name):
        return ""
    client = _get(vault, client_name(name)) or {}
    return _host_of(str(client.get("token_endpoint") or ""))


# --------------------------------------------------------------------------- #
# State in memory: discoveries, pending sign-ins, what each extension shows.
# --------------------------------------------------------------------------- #
_LOCK = threading.Lock()
_DISCOVERED: dict[str, Discovery] = {}
_PENDING: dict[str, dict[str, Any]] = {}
_STATUS: dict[str, dict[str, Any]] = {}
_REFRESH_LOCKS: dict[str, threading.Lock] = {}


def _refresh_lock(name: str) -> threading.Lock:
    with _LOCK:
        lock = _REFRESH_LOCKS.get(name)
        if lock is None:
            lock = _REFRESH_LOCKS[name] = threading.Lock()
        return lock


def remember(name: str, disc: Discovery) -> None:
    with _LOCK:
        _DISCOVERED[name] = disc


def _note(name: str, state: str, words: str = "", **extra: Any) -> None:
    with _LOCK:
        _STATUS[name] = {"state": state, "words": words, "at": _clock(), **extra}


def forget(name: str) -> None:
    """Drop everything kept in memory for extension *name* (it was removed):
    its discovery, its waiting sign-ins and its status."""
    with _LOCK:
        _DISCOVERED.pop(name, None)
        _STATUS.pop(name, None)
        for state in [s for s, p in _PENDING.items() if p.get("name") == name]:
            _PENDING.pop(state, None)


def _reset_for_tests() -> None:
    with _LOCK:
        _DISCOVERED.clear()
        _PENDING.clear()
        _STATUS.clear()
        _REFRESH_LOCKS.clear()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    """``(verifier, S256 challenge)`` (RFC 7636)."""
    verifier = _b64url(_secrets.token_bytes(32))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


# --------------------------------------------------------------------------- #
# Starting a sign-in.
# --------------------------------------------------------------------------- #
def _client_ok(client: dict | None, disc: Discovery, redirect: str) -> bool:
    if not client or not isinstance(client.get("client_id"), str) or not client.get("client_id"):
        return False
    if not _same_issuer(str(client.get("issuer") or ""), disc.issuer):
        return False
    if client.get("redirect_uri") != redirect or client.get("resource") != disc.resource:
        return False
    if client.get("token_endpoint") != disc.token_endpoint:
        return False
    expires = client.get("secret_expires_at")
    if isinstance(expires, (int, float)) and expires and expires <= _clock():
        return False
    return True


def _register(disc: Discovery, redirect: str, *, deadline: float | None) -> dict[str, Any]:
    """Register Iron Jarvis with the sign-in server (RFC 7591) and answer the
    client record to keep in the vault."""
    request: dict[str, Any] = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    if disc.scope:
        request["scope"] = disc.scope
    status, data = _fetch(
        "POST",
        disc.registration_endpoint,
        allow_http=is_loopback_url(disc.server_url),
        body=request,
        deadline=deadline,
    )
    client_id = _str_field(data, "client_id", 512)
    if status not in (200, 201) or not client_id:
        code = _error_code(data) or f"HTTP {status}"
        raise SignInError(NOT_FINISHED.format(company=disc.company, code=code), status=502)
    secret = _str_field(data, "client_secret", 2048)
    method = _str_field(data, "token_endpoint_auth_method", 64) or ("client_secret_basic" if secret else "none")
    expires = data.get("client_secret_expires_at")
    return {
        "client_id": client_id,
        "client_secret": secret,
        "auth_method": method if method in ("none", "client_secret_basic", "client_secret_post") else "none",
        "secret_expires_at": float(expires) if isinstance(expires, (int, float)) and expires > 0 else 0,
        "how": "registered",
    }


def begin(vault: Any, cfg: dict[str, Any], *, port: int, challenge: str = "") -> dict[str, Any]:
    """Start a sign-in for the extension row *cfg*: discovery (a fresh one, or
    the add's own from the last :data:`DISCOVERY_TTL_S`), the client (the
    kept one when it still fits, else a new registration, kept in the vault),
    PKCE and a state. Answers ``{address, company}``: the company's sign-in
    page to open in the user's browser. BLOCKING (bounded): call it off the
    event loop. Raises :class:`SignInError`."""
    name = str(cfg.get("name") or "")
    url = str(cfg.get("url") or "")
    if not name or not url:
        raise SignInError(NO_BROWSER_SIGN_IN)
    deadline = time.monotonic() + DISCOVERY_BUDGET_S + FETCH_TIMEOUT_S
    with _LOCK:
        disc = _DISCOVERED.get(name)
    if disc is None or disc.server_url != url or _clock() - disc.at > DISCOVERY_TTL_S:
        disc = discover(url, challenge, deadline=deadline)
        remember(name, disc)
    redirect = redirect_for(name, port)
    client = _get(vault, client_name(name))
    if disc.registration_endpoint:
        if not _client_ok(client, disc, redirect):
            client = _register(disc, redirect, deadline=deadline)
            client.update(
                {
                    "redirect_uri": redirect,
                    "issuer": disc.issuer,
                    "resource": disc.resource,
                    "authorization_endpoint": disc.authorization_endpoint,
                    "token_endpoint": disc.token_endpoint,
                    "server_url": url,
                }
            )
            try:
                vault.set_oauth(client_name(name), client, description=f"Extension {name}: its sign-in app")
            except Exception as exc:  # noqa: BLE001 — names only
                raise SignInError(
                    f"The vault could not keep the sign-in ({type(exc).__name__}). Press Sign in again.", status=503
                ) from None
    elif disc.document_ok and CLIENT_ID_DOCUMENT_PUBLISHED:
        redirect = document_redirect(port)
        client = {
            "client_id": CLIENT_ID_DOCUMENT_URL,
            "client_secret": "",
            "auth_method": "none",
            "how": "document",
            "redirect_uri": redirect,
            "issuer": disc.issuer,
            "resource": disc.resource,
            "authorization_endpoint": disc.authorization_endpoint,
            "token_endpoint": disc.token_endpoint,
            "server_url": url,
        }
        vault.set_oauth(client_name(name), client, description=f"Extension {name}: its sign-in app")
    elif disc.document_ok:
        raise SignInError(DOCUMENT_NOT_PUBLISHED.format(company=disc.company))
    else:
        raise SignInError(NO_REGISTRATION.format(company=disc.company))
    verifier, code_challenge = pkce_pair()
    state = _secrets.token_urlsafe(24)
    with _LOCK:
        now = _clock()
        for old in [s for s, p in _PENDING.items() if now - float(p.get("at") or 0) > PENDING_TTL_S]:
            _PENDING.pop(old, None)
        while len(_PENDING) >= PENDING_MAX:
            _PENDING.pop(min(_PENDING, key=lambda s: float(_PENDING[s].get("at") or 0)), None)
        _PENDING[state] = {
            "name": name,
            "verifier": verifier,
            "redirect": redirect,
            "company": disc.company,
            "at": now,
        }
        _STATUS[name] = {"state": "waiting", "words": "", "at": now, "company": disc.company}
    params = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": disc.resource,
    }
    if disc.scope:
        params["scope"] = disc.scope
    ap = urlparse(disc.authorization_endpoint)
    query = parse_qsl(ap.query, keep_blank_values=True) + list(params.items())
    address = urlunparse((ap.scheme, ap.netloc, ap.path, ap.params, urlencode(query), ""))
    log.info("extension %r: a sign-in with %s was started", name, disc.company)
    return {"address": address, "company": disc.company}


# --------------------------------------------------------------------------- #
# Finishing it.
# --------------------------------------------------------------------------- #
def _error_code(data: dict[str, Any]) -> str:
    """An OAuth ``error`` code, kept only when it is a plain code (the
    server's free text is never shown)."""
    code = data.get("error") if isinstance(data, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_.-]{1,60}", code) else ""


def _client_auth(client: dict[str, Any], form: dict[str, str]) -> dict[str, str]:
    """The headers (and form fields) that name the client at the token
    address, as it registered."""
    headers: dict[str, str] = {}
    form["client_id"] = str(client.get("client_id") or "")
    secret = str(client.get("client_secret") or "")
    if secret and client.get("auth_method") == "client_secret_basic":
        pair = f"{quote(form['client_id'], safe='')}:{quote(secret, safe='')}".encode("utf-8")
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode("ascii")
    elif secret:
        form["client_secret"] = secret
    return headers


def _token_record(data: dict[str, Any], old: dict | None = None) -> dict[str, Any] | None:
    """The token to keep, from a token answer: the access token, the renewal
    token (the old one kept when a renewal answer leaves it out), when it runs
    out. ``None`` when the answer holds no usable token."""
    access = _str_field(data, "access_token", 16384)
    kind = _str_field(data, "token_type", 40).lower()
    if not access or (kind and kind != "bearer"):
        return None
    record: dict[str, Any] = {"access_token": access, "token_type": "Bearer"}
    refresh = _str_field(data, "refresh_token", 16384) or str((old or {}).get("refresh_token") or "")
    if refresh:
        record["refresh_token"] = refresh
    expires_in = data.get("expires_in")
    if isinstance(expires_in, str) and expires_in.isdigit():
        expires_in = int(expires_in)
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
        record["expires_at"] = _clock() + float(expires_in)
    scope = _scope_words(data.get("scope"))
    if scope:
        record["scope"] = scope
    return record


def pending_name(state: str) -> str:
    """The extension a pending sign-in *state* belongs to ("" for none): the
    public description's one return address names no extension."""
    with _LOCK:
        pending = _PENDING.get(state) if state else None
        return str((pending or {}).get("name") or "")


def complete(vault: Any, name: str, *, state: str, code: str, error: str = "") -> dict[str, Any]:
    """Finish the sign-in *state* of extension *name* with the *code* its
    page returned: exchange it (bounded), keep the token in the vault. Answers
    ``{company}``. A state that is not a pending one of *name* raises
    :class:`StraySignIn` and changes nothing (every pending sign-in keeps
    waiting); an expired, refused or failed one raises :class:`SignInError`
    with the words to show. BLOCKING (bounded)."""
    with _LOCK:
        pending = _PENDING.get(state) if state else None
        if pending is None or pending.get("name") != name:
            raise StraySignIn()
        _PENDING.pop(state, None)
    company = str(pending.get("company") or "the extension")
    if _clock() - float(pending.get("at") or 0) > PENDING_TTL_S:
        words = EXPIRED.format(company=company)
        _note(name, "failed", words, company=company)
        raise SignInError(words, status=400)
    if error:
        clean = error if re.fullmatch(r"[a-z0-9_.-]{1,60}", error) else "an unknown reason"
        words = DENIED.format(company=company) if clean == "access_denied" else REFUSED_BY_PAGE.format(
            company=company, code=clean
        )
        _note(name, "failed", words, company=company)
        raise SignInError(words, status=400)
    client = _get(vault, client_name(name))
    if not client or not code:
        words = NOT_FINISHED.format(company=company, code="no code came back")
        _note(name, "failed", words, company=company)
        raise SignInError(words, status=400)
    form = {
        "grant_type": "authorization_code",
        "code": str(code)[:4096],
        "redirect_uri": str(pending.get("redirect") or ""),
        "code_verifier": str(pending.get("verifier") or ""),
        "resource": str(client.get("resource") or ""),
    }
    headers = _client_auth(client, form)
    try:
        status, data = _fetch(
            "POST",
            str(client.get("token_endpoint") or ""),
            allow_http=is_loopback_url(str(client.get("server_url") or "")),
            form=form,
            headers=headers,
            deadline=time.monotonic() + FETCH_TIMEOUT_S,
        )
    except SignInError as exc:
        _note(name, "failed", exc.words, company=company)
        raise
    record = _token_record(data) if status == 200 else None
    if record is None:
        words = NOT_FINISHED.format(company=company, code=_error_code(data) or f"HTTP {status}")
        _note(name, "failed", words, company=company)
        raise SignInError(words, status=502)
    try:
        vault.set_oauth(token_name(name), record, description=f"Extension {name}: its sign-in")
    except Exception as exc:  # noqa: BLE001 — names only
        words = f"The vault could not keep the sign-in ({type(exc).__name__}). Press Sign in with {company} again."
        _note(name, "failed", words, company=company)
        raise SignInError(words, status=503) from None
    _note(name, "signed_in", "", company=company)
    log.info("extension %r: signed in with %s", name, company)
    return {"company": company}


def note_loaded(name: str, tools: int, words: str = "") -> None:
    """After the reload that followed a sign-in: how many tools answered."""
    with _LOCK:
        rec = dict(_STATUS.get(name) or {})
        rec["tools_loaded"] = int(tools)
        if words:
            rec["words"] = words
        _STATUS[name] = rec


def status(vault: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """What extension row *cfg*'s sign-in shows: ``{state, company, words,
    tools_loaded?}`` with ``state`` "waiting" (its page is open), "signed_in",
    "failed" (``words`` say why and what to press) or "needed"."""
    name = str(cfg.get("name") or "")
    company = row_company(cfg)
    with _LOCK:
        rec = dict(_STATUS.get(name) or {})
    if rec.get("state") == "waiting" and _clock() - float(rec.get("at") or 0) > PENDING_TTL_S:
        rec = {"state": "failed", "words": EXPIRED.format(company=company)}
    have = signed_in(vault, name)
    state = rec.get("state") or ("signed_in" if have else "needed")
    if state == "signed_in" and not have:
        state = "needed"
    out: dict[str, Any] = {"name": name, "state": state, "company": rec.get("company") or company}
    if rec.get("words"):
        out["words"] = str(rec["words"])
    elif state == "needed":
        out["words"] = NOT_SIGNED_IN
    if "tools_loaded" in rec:
        out["tools_loaded"] = int(rec["tools_loaded"])
    return out


def row_company(cfg: dict[str, Any] | None) -> str:
    """The company an extension row signs in with: the one its sign-in found
    (kept on the row), else the one its own address names."""
    cfg = cfg or {}
    auth = cfg.get("auth")
    if isinstance(auth, dict):
        kept = auth.get("company")
        if isinstance(kept, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .-]{0,40}", kept):
            return kept
    return company_of(str(cfg.get("url") or ""))


def is_sign_in_row(cfg: dict[str, Any] | None) -> bool:
    """True for a row that signs in through the browser."""
    auth = (cfg or {}).get("auth")
    return isinstance(auth, dict) and bool(auth.get("oauth"))


def mark_row(cfg: dict[str, Any], company: str) -> dict[str, Any]:
    """*cfg* as a row that signs in through the browser: ``auth`` names the
    token's vault row and the company, nothing else (a pasted auth value it
    replaces is dropped from the row; its vault row goes at the next
    reconnect or removal)."""
    row = json.loads(json.dumps(cfg))
    row["auth"] = {"oauth": token_name(str(cfg.get("name") or "")), "company": company}
    return row


# --------------------------------------------------------------------------- #
# The add door: a 401 from an extension with no credential.
# --------------------------------------------------------------------------- #
def offer_on_add(platform: Any, cfg: dict[str, Any], challenge: str = "", *, persist: Any = None) -> dict[str, Any]:
    """An extension just added by its address answered 401 and holds no
    credential: read its sign-in description. When it offers a browser
    sign-in, the row becomes a sign-in row (saved and reloaded: it now says
    "needs you to sign in" with the press) and the answer is ``{offered:
    True, company, cfg}``; else ``{offered: False, why}``. BLOCKING
    (bounded)."""
    name = str(cfg.get("name") or "")
    try:
        disc = discover(str(cfg.get("url") or ""), challenge)
    except SignInError as exc:
        log.info("extension %r answered 401 and offers no browser sign-in", name)
        return {"offered": False, "why": exc.words}
    remember(name, disc)
    row = mark_row(cfg, disc.company)
    from .pack_door import install_config

    # A row re-added over one that is still signed in (a reconnect that kept
    # its vault rows) starts with that sign-in at once.
    loaded = install_config(platform, row, persist=persist, load=True)
    if not loaded:
        _note(name, "needed", NOT_SIGNED_IN, company=disc.company)
    return {"offered": True, "company": disc.company, "cfg": row, "tools_loaded": int(loaded)}


# --------------------------------------------------------------------------- #
# The token, on every call.
# --------------------------------------------------------------------------- #
def _expiring(token: dict[str, Any], skew: float = REFRESH_SKEW_S) -> bool:
    expires = token.get("expires_at")
    return isinstance(expires, (int, float)) and float(expires) - _clock() <= skew


def _renew(
    vault: Any, name: str, token: dict[str, Any], label: str, *, keep_if_valid: bool = False
) -> dict[str, Any]:
    """One renewal at the token address (the caller holds the extension's
    lock). Answers the renewed token, kept in the vault; raises
    :class:`SignInNeeded` ("again") when it cannot be renewed.

    ``keep_if_valid`` (a renewal ahead of time): when the token address could
    not be reached or did not answer (never a refusal) and the token has not
    run out yet, it is answered as it is and used while it lasts."""
    client = _get(vault, client_name(name))
    refresh = str(token.get("refresh_token") or "")
    if not client or not refresh:
        if keep_if_valid and not _expiring(token, 0.0):
            return token
        _note(name, "failed", f"{label} {SIGN_IN_AGAIN}.")
        raise SignInNeeded(label, again=True)
    form = {"grant_type": "refresh_token", "refresh_token": refresh, "resource": str(client.get("resource") or "")}
    headers = _client_auth(client, form)
    definitive = False
    try:
        status, data = _fetch(
            "POST",
            str(client.get("token_endpoint") or ""),
            allow_http=is_loopback_url(str(client.get("server_url") or "")),
            form=form,
            headers=headers,
            deadline=time.monotonic() + FETCH_TIMEOUT_S,
        )
        record = _token_record(data, token) if status == 200 else None
        definitive = status in (400, 401) and record is None
    except SignInError:
        record = None
    if record is None:
        if definitive:
            # The renewal itself was refused: the sign-in is over. The dead
            # token leaves the vault so every surface reads "not signed in".
            try:
                vault.delete(token_name(name))
            except Exception:  # noqa: BLE001
                pass
        elif keep_if_valid and not _expiring(token, 0.0):
            log.info("extension %r: its sign-in could not be renewed yet; the current one is used", name)
            return token
        _note(name, "failed", f"{label} {SIGN_IN_AGAIN}.")
        log.info("extension %r: its sign-in could not be renewed", name)
        raise SignInNeeded(label, again=True)
    try:
        vault.set_oauth(token_name(name), record, description=f"Extension {name}: its sign-in")
    except Exception:  # noqa: BLE001 — the renewed token still serves this call
        log.warning("extension %r: a renewed sign-in could not be kept in the vault", name)
    with _LOCK:
        if (_STATUS.get(name) or {}).get("state") == "failed":
            _STATUS[name] = {"state": "signed_in", "words": "", "at": _clock()}
    return record


class TokenSource:
    """The token an extension row signed in through the browser sends
    (``client.HttpTransport.token_source``). Reads the vault on each call (the
    token is never kept on this object), renews one about to run out, and
    sends a token only to the address it was issued for."""

    def __init__(self, name: str, url: str, vault: Any) -> None:
        self.name = name
        self.url = url
        self._vault = vault
        self.label = f"extension {name!r}"

    def _usable(self, token: dict | None) -> dict:
        if not token or not token.get("access_token"):
            raise SignInNeeded(self.label)
        client = _get(self._vault, client_name(self.name))
        resource = str((client or {}).get("resource") or "")
        if resource and not covers(resource, self.url):
            # The row's address changed since the sign-in: that token is for
            # another address and is never sent here.
            raise SignInNeeded(self.label, again=True)
        return token

    def current(self) -> str:
        token = self._usable(_get(self._vault, token_name(self.name)))
        if _expiring(token):
            with _refresh_lock(self.name):
                # One renewal at a time: a caller that waited reads the token
                # the first one renewed and does not renew it again.
                token = self._usable(_get(self._vault, token_name(self.name)))
                if _expiring(token):
                    token = _renew(self._vault, self.name, token, self.label, keep_if_valid=True)
        return str(token["access_token"])

    def after_unauthorized(self, sent: str) -> bool:
        """The server refused the token *sent* (401): renew once. True when a
        different token is now in hand (renewed here, or by another call
        meanwhile); False when it could not be renewed."""
        with _refresh_lock(self.name):
            token = _get(self._vault, token_name(self.name))
            if not token or not token.get("access_token"):
                return False
            if token.get("access_token") != sent:
                return True
            try:
                _renew(self._vault, self.name, token, self.label)
            except SignInNeeded:
                return False
            return True


def token_source_for(cfg: dict[str, Any], resolver: Any) -> TokenSource:
    """The :class:`TokenSource` of a sign-in row (``tools._build_transport``)."""
    name = str(cfg.get("name") or "")
    return TokenSource(name, str(cfg.get("url") or ""), vault_from(resolver))


def sign_in_words(cfg: dict[str, Any] | None, error_text: str) -> dict[str, str] | None:
    """The load record's ``{reason, fix}`` for a sign-in row whose error says
    it needs the user's sign-in (``tools.classify_load_failure``), else
    ``None``."""
    if not is_sign_in_row(cfg):
        return None
    low = str(error_text or "").lower()
    if SIGN_IN_FIRST not in low:
        return None
    company = row_company(cfg)
    again = SIGN_IN_AGAIN in low
    return {
        "reason": f"it {SIGN_IN_AGAIN if again else SIGN_IN_FIRST} with {company}",
        "fix": f"Press Sign in with {company} on its row; {company}'s own page opens in your browser.",
    }


__all__ = [
    "CLIENT_ID_DOCUMENT_PUBLISHED",
    "CLIENT_ID_DOCUMENT_URL",
    "Discovery",
    "SIGN_IN_AGAIN",
    "SIGN_IN_FIRST",
    "SignInError",
    "SignInNeeded",
    "StraySignIn",
    "TokenSource",
    "begin",
    "bind",
    "client_id_document",
    "client_name",
    "company_of",
    "complete",
    "covers",
    "discover",
    "forget",
    "is_sign_in_row",
    "mark_row",
    "offer_on_add",
    "parse_challenge",
    "redirect_for",
    "resource_of",
    "row_company",
    "sign_in_words",
    "signed_in",
    "status",
    "token_name",
    "token_source_for",
]
