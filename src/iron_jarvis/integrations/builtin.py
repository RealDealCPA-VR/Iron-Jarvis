"""Built-in example integrations.

Self-contained, dependency-light integrations that demonstrate the framework
and serve as offline test fixtures:

* :class:`MockIntegration` — always-healthy, no external calls.
* :class:`RestApiIntegration` — health-checks a REST endpoint via an *injected*
  ``http_get`` callable (defaulting to a thin ``httpx`` wrapper). Tests inject a
  fake so no real network is touched. Since v1.357.0 (G84) it also makes ONE
  call to a path under its own address (:meth:`RestApiIntegration.call`) —
  the engine of the ``rest_call`` tool.

``register_builtins(registry)`` wires both into an :class:`IntegrationRegistry`.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from typing import Any

from .base import Integration, IntegrationSpec
from .registry import IntegrationRegistry

#: ``http_get(url, headers=None) -> dict`` returning at least ``ok`` and,
#: optionally, ``status_code``.
HttpGet = Callable[..., dict]


# --- Mock --------------------------------------------------------------------

MOCK_SPEC = IntegrationSpec(
    id="mock",
    kind="mock",
    display_name="Mock Integration",
    description="A self-contained example integration for tests and demos.",
    required_secrets=[],
    config_schema={"type": "object", "properties": {}},
)


class MockIntegration(Integration):
    """An integration that is always reachable (no external calls)."""

    def test_connection(self) -> dict:
        return {"ok": True, "detail": "the example integration is always healthy"}

    def capabilities(self) -> list[str]:
        return ["mock.ping", "mock.echo"]


# --- Generic REST API --------------------------------------------------------

REST_SPEC = IntegrationSpec(
    id="rest_api",
    kind="rest",
    display_name="Generic REST API",
    description="Connect to an external REST API and health-check it with a GET.",
    # The auth secret is named per-instance via config.auth_secret, so it is not
    # a fixed required secret of the spec itself.
    required_secrets=[],
    config_schema={
        "type": "object",
        "properties": {
            "base_url": {"type": "string"},
            "auth_secret": {
                "type": "string",
                "description": "Name of the secret holding the bearer token.",
            },
        },
        "required": ["base_url"],
    },
)


#: C12-A8 (P1): Hard cap on integration health-check response bodies (64 KiB).
_HEALTH_GET_MAX_BYTES = 64 * 1024

#: C19-B2 (P0): Integration-scoped vault secret naming rules.
_INTEGRATION_SECRET_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
INTEGRATION_SECRET_REFUSED = (
    "That secret name does not belong to this web service. Save its key through "
    "the web service's own Key box instead."
)
_SENSITIVE_QUERY_KEYS = frozenset({
    "api_key", "apikey", "key", "token", "access_token", "refresh_token",
    "secret", "client_secret", "password", "passwd", "pwd", "auth",
    "authorization", "sig", "signature", "private_key",
})
_DAEMON_LOOPBACK_PORTS: frozenset[int] = frozenset({8787, 8788, 8765})


def _assert_safe_integration_url(url: str, *, allow_internal: bool) -> None:
    """Enforce ``assert_safe_webhook_url`` PLUS RFC 8215 NAT64 (``64:ff9b:1::/48``)
    and Iron Jarvis loopback control-port blocks ({8787, 8788, 8765}) even when
    ``allow_internal=True`` (C19-B2)."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    from ..webhooks.validate import assert_safe_webhook_url

    assert_safe_webhook_url(url, allow_internal=allow_internal)
    parts = urlsplit(str(url or "").strip())
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").strip().rstrip(".").lower()
    port = parts.port
    eff_port = port if port is not None else (443 if scheme == "https" else 80)

    nat64_local = ipaddress.IPv6Network("64:ff9b:1::/48")
    ipv4_compat = ipaddress.IPv6Network("::/96")
    siit_net = ipaddress.IPv6Network("::ffff:0:0:0/96")
    nat64_wk = ipaddress.IPv6Network("64:ff9b::/96")
    unspec_v6 = ipaddress.IPv6Address("::")
    loopback_v6 = ipaddress.IPv6Address("::1")

    def _check_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        cands: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip_obj]
        if isinstance(ip_obj, ipaddress.IPv6Address):
            if ip_obj in nat64_local:
                raise ValueError("integration url targets a blocked RFC 8215 NAT64 address")
            if ip_obj.ipv4_mapped is not None:
                cands.append(ip_obj.ipv4_mapped)
            if ip_obj.sixtofour is not None:
                cands.append(ip_obj.sixtofour)
            if ip_obj.teredo is not None:
                cands.extend(ip_obj.teredo)
            if (
                (ip_obj in ipv4_compat and ip_obj not in (unspec_v6, loopback_v6))
                or ip_obj in siit_net
                or ip_obj in nat64_wk
            ):
                cands.append(ipaddress.IPv4Address(int(ip_obj) & 0xFFFFFFFF))
        if eff_port in _DAEMON_LOOPBACK_PORTS and any(c.is_loopback for c in cands):
            raise ValueError(
                f"integration url targets a blocked local control port ({eff_port})"
            )

    if (host == "localhost" or host.endswith(".localhost")) and eff_port in _DAEMON_LOOPBACK_PORTS:
        raise ValueError(
            f"integration url targets a blocked local control port ({eff_port})"
        )
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        lit = ipaddress.ip_address(bare)
    except ValueError:
        lit = None
    if lit is not None:
        _check_ip(lit)
        return
    gai_mod = getattr(socket.getaddrinfo, "__module__", "") or ""
    if allow_internal and (gai_mod.endswith(".no_network") or gai_mod == "no_network"):
        return
    try:
        infos = socket.getaddrinfo(host, eff_port, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            _check_ip(ipaddress.ip_address(raw_ip))
        except ValueError as exc:
            if "blocked" in str(exc):
                raise
            raise ValueError("integration url resolved to an invalid IP address") from exc


def is_allowed_integration_secret_name(
    name: Any,
    *,
    integration_id: str = "",
    existing: str = "",
) -> bool:
    """True only when *name* is empty/None, matches an already-persisted
    secret name (*existing*), or uses an integration-scoped vault key
    (``integration_<integration_id>_*`` when *integration_id* is known, or
    ``integration_*`` otherwise) with safe characters (C19-B2)."""
    if name is None:
        return True
    if not isinstance(name, str):
        return False
    if name == "":
        return True
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return False
    s = name.strip()
    if not s or name != s:
        return False
    if existing and s == existing.strip():
        return True
    if not _INTEGRATION_SECRET_RE.match(s):
        return False
    iid = str(integration_id or "").strip()
    prefix = f"integration_{iid}_" if iid else "integration_"
    return s.startswith(prefix) and len(s) > len(prefix)


def _scrub_url_for_display(url: str) -> str:
    """Remove URL userinfo and redact secret-named query/fragment params for status/error text (C19-B2)."""
    from urllib.parse import urlsplit, urlunsplit

    from ..detections.redact import mask as redact_mask

    def _scrub_kv(segment: str) -> str:
        if not segment:
            return ""
        redacted_pairs: list[str] = []
        for seg in segment.split("&"):
            if "=" in seg:
                k, v = seg.split("=", 1)
                if k.strip().lower() in _SENSITIVE_QUERY_KEYS:
                    redacted_pairs.append(f"{k}=***")
                else:
                    redacted_pairs.append(f"{k}={redact_mask(v)}")
            else:
                redacted_pairs.append(redact_mask(seg))
        return "&".join(redacted_pairs)

    raw = str(url or "")
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        netloc = parts.netloc
        if "@" in netloc:
            netloc = "***@" + netloc.rsplit("@", 1)[1]
        query = _scrub_kv(parts.query)
        fragment = _scrub_kv(parts.fragment)
        rebuilt = urlunsplit((parts.scheme, netloc, parts.path, query, fragment))
        return redact_mask(rebuilt)
    except Exception:  # noqa: BLE001
        return redact_mask(raw)


def _parse_bool(val: Any) -> bool:
    """Strict boolean parser for persisted config flags (C16-B10).

    String ``"false"`` / ``"0"`` / ``"no"`` / ``"off"`` evaluate to ``False``
    instead of Python's truthy ``bool("false") == True``.
    """
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def _httpx_get(
    url: str,
    headers: dict[str, str] | None = None,
    *,
    max_bytes: int = _HEALTH_GET_MAX_BYTES,
) -> dict:
    """Default real HTTP GET wrapper (imported lazily to keep import cheap).

    C12-A8 (P1): Hardened with ``trust_env=False`` (ambient proxy cannot hijack
    vaulted auth headers), ``follow_redirects=False`` (redirects cannot bypass
    SSRF validation), and a bounded streaming read (``max_bytes``, default 64 KiB).
    Falls back ONLY for monkeypatched non-httpx test doubles that omit those kwargs.
    """
    import httpx

    target = httpx.Client
    is_real = getattr(target, "__module__", "").startswith("httpx")
    kw: dict[str, Any] = {
        "timeout": 10.0,
        "trust_env": False,
        "follow_redirects": False,
    }
    try:
        client_cm = target(**kw)
    except TypeError:
        if is_real:
            raise
        kw.pop("trust_env", None)
        kw.pop("follow_redirects", None)
        client_cm = target(**kw)
    with client_cm as client:
        stream_fn = getattr(client, "stream", None)
        if callable(stream_fn):
            with stream_fn("GET", url, headers=headers or {}) as resp:
                chunks: list[bytes] = []
                total = 0
                iter_bytes = getattr(resp, "iter_bytes", None)
                if callable(iter_bytes):
                    for chunk in iter_bytes():
                        if not chunk:
                            continue
                        room = max_bytes - total
                        if room <= 0:
                            break
                        piece = chunk[:room]
                        chunks.append(piece)
                        total += len(piece)
                        if total >= max_bytes:
                            break
                    body = b"".join(chunks).decode("utf-8", errors="replace")
                else:
                    body = str(getattr(resp, "text", "") or "")[:max_bytes]
                return {
                    "ok": bool(resp.is_success),
                    "status_code": resp.status_code,
                    "text": body,
                }
        resp = client.get(url, headers=headers or {})
        return {
            "ok": bool(resp.is_success),
            "status_code": resp.status_code,
            "text": str(getattr(resp, "text", "") or "")[:max_bytes],
        }


class RestApiIntegration(Integration):
    """Health-check an external REST API over an injected HTTP client."""

    def __init__(
        self,
        config: dict,
        secret_resolver: Any,
        *,
        integration_id: str = "",
    ) -> None:
        super().__init__(config, secret_resolver)
        self._integration_id: str = str(integration_id or "").strip()

    def _http_get(self) -> HttpGet:
        # Injected client wins; otherwise fall back to the real httpx wrapper.
        client = self.config.get("http_get")
        return client if callable(client) else _httpx_get

    def _auth_secret_problem(self) -> str:
        auth_secret = self.config.get("auth_secret")
        if auth_secret is None or auth_secret == "":
            return ""
        if not is_allowed_integration_secret_name(
            auth_secret, integration_id=self._integration_id
        ):
            return INTEGRATION_SECRET_REFUSED
        return ""

    def test_connection(self) -> dict:
        base_url = self.config.get("base_url")
        if not base_url:
            return {"ok": False, "detail": "missing 'base_url' in config"}

        # SSRF guard: the daemon issues this GET from its trusted loopback host, so
        # refuse private/loopback/link-local/metadata targets (169.254.169.254 etc.)
        # unless the config explicitly opts in — the same guard the webhooks use.
        from ..detections.redact import mask as redact_mask

        allow_internal = _parse_bool(self.config.get("allow_internal"))
        try:
            _assert_safe_integration_url(base_url, allow_internal=allow_internal)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "detail": redact_mask(f"refused unsafe base_url: {exc}"),
            }

        secret_problem = self._auth_secret_problem()
        if secret_problem:
            return {"ok": False, "detail": secret_problem}

        auth_secret = self.config.get("auth_secret")
        token = self.secret(auth_secret) if auth_secret else None
        headers, hidden = auth_headers(self.config, token)

        try:
            result = self._http_get()(base_url, headers=headers)
        except Exception as exc:
            return {
                "ok": False,
                "detail": redact_mask(
                    scrub_values(f"{type(exc).__name__}: {exc}", hidden)
                ),
            }

        ok = bool(result.get("ok"))
        status = result.get("status_code")
        detail = f"GET {_scrub_url_for_display(str(base_url))}"
        if status is not None:
            detail += f" -> {status}"
        if token:
            detail += " (authenticated)"
        return {"ok": ok, "detail": detail}

    def call(self, method: str, path: str, body: Any = None) -> dict:
        """ONE request to this hookup (v1.357.0, G84) — the ``rest_call``
        tool's engine. BLOCKING: the caller runs it off the event loop.

        The address is the hookup's own ``base_url`` plus *path*, and nothing
        else (:func:`build_call_url` refuses a web address, ``..`` and
        anything that is not a path under the base); the same SSRF guard as
        :meth:`test_connection` (``allow_internal`` from the hookup's config);
        the key through the injected secret resolver, sent as ``Authorization:
        Bearer`` exactly as the Test button sends it; redirects are NOT
        followed (the key never goes to another address); bounded per phase
        (:data:`CALL_CONNECT_S` / :data:`CALL_READ_S`), in total
        (:data:`CALL_TOTAL_S`) and in bytes read (:data:`CALL_MAX_BYTES`).

        Returns ``{ok, status, reason, content_type, text, truncated, url,
        error}``. The key's value is replaced in every string returned (an
        echoing service or an error naming the header can never hand it back);
        the caller still masks the text. Never raises."""
        out: dict[str, Any] = {
            "ok": False, "status": None, "reason": "", "content_type": "",
            "text": "", "truncated": False, "url": "", "error": "",
        }
        verb = str(method or "GET").strip().upper() or "GET"
        if verb not in CALL_METHODS:
            out["error"] = f"{verb} is not a method a call can send (use {', '.join(CALL_METHODS)})"
            return out
        base_url = str(self.config.get("base_url") or "").strip()
        if not base_url:
            out["error"] = "it has no web address saved"
            return out
        try:
            url = build_call_url(base_url, path)
        except PathRefused as exc:
            out["error"] = str(exc)
            return out
        out["url"] = _scrub_url_for_display(url)

        allow_internal = _parse_bool(self.config.get("allow_internal"))
        try:
            _assert_safe_integration_url(url, allow_internal=allow_internal)
        except Exception:  # noqa: BLE001 — the guard's own words name webhooks
            if allow_internal:
                out["error"] = (
                    "its address points to a blocked internal or cloud metadata host"
                )
            else:
                out["error"] = (
                    "its address points inside this network, which a call to a saved "
                    "web service does not reach unless the service allows it"
                )
            return out

        secret_problem = self._auth_secret_problem()
        if secret_problem:
            out["error"] = secret_problem
            return out

        auth_secret = self.config.get("auth_secret")
        token = self.secret(auth_secret) if auth_secret else None
        auth, hidden = auth_headers(self.config, token)
        headers: dict[str, str] = {"Accept": "application/json, text/plain;q=0.9, */*;q=0.5", **auth}

        def scrub(text: str) -> str:
            return scrub_values(text, hidden)

        import time

        import httpx

        from ..core import http as _http

        kwargs: dict[str, Any] = {"headers": headers}
        if body is not None and verb != "GET":
            kwargs["json"] = body
        started = time.monotonic()
        try:
            timeout = httpx.Timeout(CALL_READ_S, connect=CALL_CONNECT_S)
            with _http.client(
                timeout=timeout, follow_redirects=False, trust_env=False
            ) as client:
                with client.stream(verb, url, **kwargs) as resp:
                    out["status"] = resp.status_code
                    out["reason"] = str(resp.reason_phrase or "")
                    out["content_type"] = str(resp.headers.get("content-type", ""))[:120]
                    raw = bytearray()
                    for chunk in resp.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > CALL_MAX_BYTES:
                            del raw[CALL_MAX_BYTES:]
                            out["truncated"] = True
                            break
                        if time.monotonic() - started > CALL_TOTAL_S:
                            out["truncated"] = True
                            break
                    out["text"] = scrub(bytes(raw).decode(resp.encoding or "utf-8", errors="replace"))
        except httpx.TimeoutException:
            out["error"] = f"it did not answer within {int(CALL_READ_S)} seconds"
            return out
        except httpx.HTTPError as exc:
            out["error"] = scrub(f"could not reach it ({type(exc).__name__})")
            return out
        except Exception as exc:  # noqa: BLE001 — a call never crashes the turn
            out["error"] = scrub(f"the call failed ({type(exc).__name__})")
            return out
        status = int(out["status"] or 0)
        if 300 <= status < 400:
            out["error"] = (
                f"it answered with a redirect ({status}) to another address, which "
                "is not followed, so the key goes nowhere else"
            )
            return out
        out["ok"] = 200 <= status < 300
        return out

    def capabilities(self) -> list[str]:
        # v1.357.0 (G84): ``rest.call`` — :meth:`call`, the rest_call tool.
        return ["rest.get", "rest.call"]


# --- how a hookup's key is sent (v1.455.0, readiness Wave H item 31) --------

#: How a saved web service's key travels. ``bearer`` (the default, and every
#: hookup saved before v1.455.0): ``Authorization: Bearer <key>``. ``header``:
#: the key as the value of a header the service names (``X-API-Key: <key>``).
#: ``basic``: HTTP basic sign-in, ``Authorization: Basic base64(user:key)`` —
#: the username is stored in the hookup's config (it is not the secret), the
#: KEY (the password) only in the vault. A key never rides a tool argument,
#: the ledger or config.toml (the record tools' rule).
AUTH_KINDS: tuple[str, ...] = ("bearer", "header", "basic")

#: A header name a key may be sent in: a plain token, never one that changes
#: how the request itself is read (a key in the address header or the length
#: header would break or redirect the call).
_HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_RESERVED_HEADERS = frozenset({
    "host", "content-length", "content-type", "transfer-encoding", "connection",
    "accept", "accept-encoding", "cookie", "te", "upgrade", "expect", "proxy-authorization",
})


def auth_problem(kind: str, header: str = "", user: str = "") -> str:
    """One plain sentence when a key's way of travelling cannot be used, else
    ``""`` (the add door and the chat card both ask)."""
    k = str(kind or "bearer").strip().lower()
    if k not in AUTH_KINDS:
        return "Choose how the key is sent: as a bearer token, in a header, or as a username and password."
    if k == "header":
        name = str(header or "").strip()
        if not name:
            return "Name the header the service reads its key from (for example X-API-Key)."
        if not _HEADER_NAME.match(name) or name.lower() in _RESERVED_HEADERS:
            return (
                f"“{name[:40]}” can’t carry a key: use the header name the service’s own page gives "
                "(letters, digits and dashes, for example X-API-Key)."
            )
    if k == "basic":
        name = str(user or "")
        if not name.strip():
            return "Give the username the service signs in with (the password is pasted on its own)."
        if ":" in name or any(ord(ch) < 32 for ch in name) or len(name) > 200:
            return "That username can’t be used for a sign-in: it may not hold a colon or a line break."
    return ""


def auth_headers(config: dict[str, Any], token: str | None) -> tuple[dict[str, str], list[str]]:
    """``(headers, values to hide)`` for one request. No key = no header. The
    values to hide are every form of the key that could come back in an
    answer or an error (the key itself and a basic sign-in's encoded form)."""
    if not token:
        return {}, []
    kind = str((config or {}).get("auth_kind") or "bearer").strip().lower()
    hidden = [token]
    if kind == "header":
        name = str((config or {}).get("auth_header") or "").strip()
        if auth_problem("header", name):
            return {}, hidden  # a config the add door refused: no key sent
        return {name: token}, hidden
    if kind == "basic":
        user = str((config or {}).get("auth_user") or "")
        if auth_problem("basic", user=user):
            return {}, hidden
        encoded = base64.b64encode(f"{user}:{token}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {encoded}"}, hidden + [encoded]
    return {"Authorization": f"Bearer {token}"}, hidden


def scrub_values(text: str, hidden: list[str]) -> str:
    """``text`` with every hidden value replaced. A key is never shorter than
    six characters; a one-letter "key" replaced everywhere would scramble the
    answer instead of hiding anything."""
    out = str(text or "")
    for value in hidden:
        if value and len(value) >= 6:
            out = out.replace(value, "[hidden]")
    return out


# --- one call to a hookup (v1.357.0, G84) ------------------------------------

#: The methods :meth:`RestApiIntegration.call` sends. GET reads; every other
#: one changes something on the user's service, and the rest_call tool asks
#: before each of those (integrations/tools.py).
CALL_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE")
#: Seconds to connect / to wait between bytes, and for the whole answer.
CALL_CONNECT_S = 5.0
CALL_READ_S = 20.0
CALL_TOTAL_S = 30.0
#: The most of an answer that is read (bytes); the tool shows far less.
CALL_MAX_BYTES = 2_000_000


class PathRefused(ValueError):
    """A ``path`` that is not a path under the hookup's own address."""


def build_call_url(base_url: str, path: str) -> str:
    """The hookup's ``base_url`` with *path* under it — never another address.

    *path* is a PATH (``/contacts/42``, ``contacts?email=a@b.c``): a web
    address (``://``), a protocol-relative ``//host``, a backslash, a space or
    control character, and a ``.`` / ``..`` segment (plain or percent-encoded)
    are refused with one sentence. The two parts are joined by hand (never
    ``urljoin``, which lets a path replace the host), a query is added to the
    base's own, a fragment is dropped, and the result is checked to keep the
    base's scheme, host and path prefix. Raises :class:`PathRefused`."""
    from urllib.parse import unquote, urlsplit, urlunsplit

    raw = str(path or "").strip()
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise PathRefused("the path has a space or a control character in it (percent-encode it)")
    if "\\" in raw:
        raise PathRefused("the path has a backslash in it")
    if "://" in raw or raw.startswith("//"):
        raise PathRefused(
            "give a path on the service (like /contacts/42), not a web address; "
            "its own saved address is always used"
        )
    raw = raw.split("#", 1)[0]
    p, _, q = raw.partition("?")
    if any(seg in (".", "..") for seg in unquote(unquote(p)).split("/")):
        raise PathRefused("the path cannot step outside the service's address ('..')")
    base = urlsplit(str(base_url or "").strip())
    if base.scheme.lower() not in ("http", "https") or not base.netloc:
        raise PathRefused("the service's saved address is not a web address")
    base_path = base.path.rstrip("/")
    tail = p.lstrip("/")
    new_path = f"{base_path}/{tail}" if tail else (base.path or "/")
    query = "&".join(x for x in (base.query, q) if x)
    url = urlunsplit((base.scheme, base.netloc, new_path, query, ""))
    got = urlsplit(url)
    if got.netloc != base.netloc or got.scheme != base.scheme or not got.path.startswith(base_path):
        raise PathRefused("the path would leave the service's address")
    return url


# --- registration ------------------------------------------------------------

def register_builtins(registry: IntegrationRegistry) -> None:
    """Register the self-contained example integrations."""
    registry.register(
        MOCK_SPEC,
        lambda config, resolver: MockIntegration(config, resolver),
    )
    registry.register(
        REST_SPEC,
        lambda config, resolver: RestApiIntegration(
            config, resolver, integration_id=REST_SPEC.id
        ),
    )
