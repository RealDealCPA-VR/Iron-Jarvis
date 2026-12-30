"""Generic offsite RAG endpoint connector (§21 extension).

Lets a user point Iron Jarvis at *their own* external RAG / semantic-search
service over plain HTTP. The remote service owns embeddings + ranking; this
connector is a thin, DECLARATIVE adapter that delegates the query and normalises
whatever JSON comes back into the uniform LTM hit shape
``{"title", "snippet", "ref", "source"}`` — so it auto-joins ``ltm_search`` and
the fused ``recall`` tool like every other connector.

Design notes:

* The HTTP client is INJECTED (an ``httpx`` client instance, *or* a zero-arg
  factory that builds one) so tests run fully offline. Both a sync
  (``httpx.Client``) and an async (``httpx.AsyncClient``) client work — an
  awaitable result from ``.request()`` is driven to completion so the connector
  still satisfies the *synchronous* :class:`LTMConnector` contract that the LTM
  manager calls.
* Auth is resolved lazily via ``token_resolver`` (token lives in the encrypted
  vault, never on the connector). The endpoint may be unauthenticated — a
  missing/absent token simply omits the auth header.
* Request/response shaping is a declarative :class:`HttpRagConfig` dataclass with
  sensible defaults, so arbitrary services fit with no code change and the
  integration layer can build one straight from a persisted source record's JSON
  fields. Common response shapes (``results`` / ``documents`` / ``data`` /
  Pinecone ``matches`` / a bare top-level array) are handled out of the box with
  tolerant field fallbacks.
* NEVER raises on a bad response: a non-200, a timeout, malformed JSON or an
  unexpected shape all degrade to ``[]`` with a logged warning. Most offsite RAG
  endpoints are query-only, so ``append`` is read-only unless an ``ingest_url``
  is configured.
"""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json as _json
import logging
import os
import re
import socket
from dataclasses import dataclass, field, fields
from typing import Any, Callable
from urllib.parse import urlparse

from .base import LTMConnector, _mask_ltm_text
from .cloud_base import _is_noncanonical_ipv4_host

log = logging.getLogger(__name__)

#: C11-A7 (P1): Hard cap on HTTP RAG response payloads (4 MiB).
MAX_RAG_RESPONSE_BYTES = 4 * 1024 * 1024
#: Loopback daemon/dashboard/proxy ports that an HTTP RAG source may never target (C22-B3).
_DAEMON_PORTS: frozenset[int] = frozenset({8787, 8788, 8765})
#: Cloud metadata hostnames always blocked regardless of configuration.
_METADATA_HOSTS: frozenset[str] = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "metadata",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})
#: Special IPv4/IPv6 ranges and cloud IMDS endpoints always/conditionally gated (C16-B5, C17-B4).
_THIS_NET_V4 = ipaddress.ip_network("0.0.0.0/8")
_CGNAT_NET_V4 = ipaddress.ip_network("100.64.0.0/10")
_AWS_IPV6_IMDS = ipaddress.IPv6Address("fd00:ec2::254")
_ECS_IMDS_V4 = ipaddress.IPv4Address("169.254.170.2")
_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
#: Auth-bearing header names checked in extra_headers and resolved request headers.
_AUTH_HEADER_NAMES: frozenset[str] = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
    "api-key",
})


def has_auth_headers(
    extra_headers: dict[str, Any] | None = None,
    *,
    auth_scheme: str = "bearer",
    auth_header: str = "Authorization",
    has_token: bool = False,
) -> bool:
    """Return True if request configuration carries any auth credential header
    (vaulted token OR auth-bearing keys inside ``extra_headers``)."""
    scheme = str(auth_scheme or "none").strip().lower()
    if has_token and scheme != "none":
        return True
    auth_names = set(_AUTH_HEADER_NAMES)
    custom = str(auth_header or "").strip().lower()
    if custom:
        auth_names.add(custom)
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            if str(k or "").strip().lower() in auth_names and str(v or "").strip():
                return True
    return False


def _daemon_ports() -> frozenset[int]:
    ports = set(_DAEMON_PORTS)
    for var in (
        "IRONJARVIS_PORT",
        "IRONJARVIS_DAEMON_PORT",
        "IRONJARVIS_DASHBOARD_PORT",
        "IRONJARVIS_PROXY_PORT",
        "IRON_PROXY_PORT",
    ):
        raw = os.environ.get(var, "").strip()
        if raw:
            try:
                p = int(raw)
                if 1 <= p <= 65535:
                    ports.add(p)
            except ValueError:
                pass
    return frozenset(ports)


def _check_rag_ip(
    ip: Any,
    *,
    port: int | None,
    allow_local: bool,
    has_auth: bool,
    require_private: bool = False,
) -> str | None:
    """Return a refusal reason if *ip* is disallowed for HTTP RAG, else None."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip == _AWS_IPV6_IMDS:
            return "cloud metadata address is blocked"
        embedded: list[ipaddress.IPv4Address] = []
        if ip.ipv4_mapped is not None:
            embedded.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            embedded.append(ip.sixtofour)
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        if (
            (ip in _IPV4_COMPAT_NET and ip not in (_UNSPEC_V6, _LOOPBACK_V6))
            or ip in _SIIT_NET
            or ip in _NAT64_WK_NET
        ):
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        for inner in embedded:
            why = _check_rag_ip(
                inner,
                port=port,
                allow_local=allow_local,
                has_auth=has_auth,
                require_private=require_private,
            )
            if why:
                return f"{why} (via {ip})"
    if ip == _ECS_IMDS_V4 or ip == _ALIBABA_IMDS_V4 or ip.is_link_local:
        return "link-local/cloud metadata address is blocked"
    if ip.is_unspecified or (isinstance(ip, ipaddress.IPv4Address) and ip in _THIS_NET_V4):
        return "unspecified/this-network address is blocked"
    if ip.is_multicast:
        return "multicast address is blocked"
    # C22-B3: Check loopback BEFORE is_reserved (Python 3.12 marks IPv6 ::1 as
    # both is_loopback and is_reserved, mirroring ltm/mcp_brain.py).
    if ip.is_loopback:
        if port in _daemon_ports():
            return "daemon loopback port is blocked"
        if not allow_local:
            return "loopback address requires explicit allow_local=True"
        if has_auth:
            return "loopback address is blocked when authentication credentials are attached"
        return None
    if ip.is_reserved:
        return "reserved address is blocked"
    is_cgnat = isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET_V4
    is_private_or_local = bool(ip.is_private or is_cgnat or not ip.is_global)
    if is_private_or_local:
        if not allow_local:
            return "private/LAN/CGNAT address requires explicit allow_local=True"
        return None
    if require_private:
        return "public IP is blocked while Local only is active"
    return None


def validate_rag_url(
    url: str,
    *,
    allow_local: bool = False,
    has_auth: bool = False,
    require_private: bool = False,
    resolve_dns: bool = True,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """C11-A7 (P1): Validate an ``http_rag`` endpoint or ingest URL.

    * Allows only ``http://`` and ``https://`` schemes.
    * Rejects backslashes in the authority, control characters, and
      non-canonical IPv4 literals (hex/octal/shorthand/integer).
    * Always blocks cloud metadata / link-local (``169.254.0.0/16``,
      ``fe80::/10``, ``metadata.google.internal``), ``0.0.0.0/8``, ``::``,
      multicast, reserved, and daemon loopback ports (``8787``, ``8788``).
    * Blocks loopback, RFC1918, ULA, and CGNAT (``100.64.0.0/10``) unless
      ``allow_local=True`` (and blocks loopback whenever auth credentials are
      attached).
    * When ``require_private=True`` (Local only), rejects any resolved public
      IP to prevent ``.local``/LAN DNS-rebinding egress.
    * When ``resolve_dns=True``, resolves hostnames and enforces the same IP
      checks on every returned address to prevent DNS-rebinding SSRF.
    """
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("HTTP RAG URL is required")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("HTTP RAG URL contains control characters")
    if "://" not in raw:
        raise ValueError("HTTP RAG URL must include http:// or https:// scheme")
    after_scheme = raw.split("://", 1)[1]
    authority = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
    if "\\" in authority:
        raise ValueError("HTTP RAG URL authority contains backslash")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"HTTP RAG URL scheme {parsed.scheme or '(none)'!r} is not allowed (http/https only)"
        )
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise ValueError("HTTP RAG URL has no host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"HTTP RAG URL has invalid port: {exc}") from exc
    eff_port = port if port is not None else (443 if scheme == "https" else 80)

    if (
        host in _METADATA_HOSTS
        or host == "ipv6-literal.net"
        or host.endswith(
            (
                ".metadata.google.internal",
                ".metadata.goog",
                ".metadata.azure.internal",
                ".ipv6-literal.net",
            )
        )
    ):
        raise ValueError(f"HTTP RAG URL host {host!r} is a blocked metadata host")
    if _is_noncanonical_ipv4_host(host):
        raise ValueError(f"HTTP RAG URL uses non-canonical IPv4 host {host!r}")

    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith(".localhost"):
        why = _check_rag_ip(
            ipaddress.IPv4Address("127.0.0.1"),
            port=eff_port,
            allow_local=allow_local,
            has_auth=has_auth,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"HTTP RAG URL host {host!r} refused: {why}")
        return raw

    bare_host = host.split("%", 1)[0] if ":" in host else host
    try:
        literal = ipaddress.ip_address(bare_host)
    except ValueError:
        literal = None
    if literal is not None:
        why = _check_rag_ip(
            literal,
            port=eff_port,
            allow_local=allow_local,
            has_auth=has_auth,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"HTTP RAG URL IP {host!r} refused: {why}")
        return raw

    if not resolve_dns:
        return raw

    try:
        if resolver is not None:
            addrs = list(resolver(host))
        else:
            infos = socket.getaddrinfo(host, eff_port, type=socket.SOCK_STREAM)
            addrs = list(dict.fromkeys(str(info[4][0]).split("%")[0] for info in infos))
    except OSError as exc:
        raise ValueError(f"could not resolve HTTP RAG host {host!r}: {exc}") from exc
    if not addrs:
        raise ValueError(f"HTTP RAG host {host!r} resolved to no addresses")
    for raw_addr in addrs:
        try:
            ip = ipaddress.ip_address(str(raw_addr).split("%")[0])
        except ValueError as exc:
            raise ValueError(
                f"HTTP RAG host {host!r} resolved to invalid IP {raw_addr!r}"
            ) from exc
        why = _check_rag_ip(
            ip,
            port=eff_port,
            allow_local=allow_local,
            has_auth=has_auth,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"HTTP RAG host {host!r} resolves to refused IP {ip}: {why}")
    return raw


def _uses_mock_or_double_client(client: Any) -> bool:
    """True only for offline ``httpx.MockTransport`` or non-httpx test doubles,
    NEVER for a real network ``httpx.Client`` or ``httpx.AsyncClient``."""
    try:
        import httpx

        transport = getattr(client, "_transport", None)
        if isinstance(transport, httpx.MockTransport):
            return True
        real_sync = getattr(getattr(httpx, "_client", None), "Client", None)
        real_async = getattr(getattr(httpx, "_client", None), "AsyncClient", None)
        real_types = tuple(t for t in (real_sync, real_async) if t is not None)
        if real_types and not isinstance(client, real_types):
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


class _BoundedResponse:
    """Lightweight response wrapper holding bounded, already-read body bytes."""

    def __init__(self, status_code: int, headers: Any, body: bytes) -> None:
        self.status_code = int(status_code)
        self.headers = headers or {}
        self.content = body

    def json(self) -> Any:
        return _json.loads(self.content.decode("utf-8"))

# Common keys to try when the config doesn't pin an exact path/field. Ordered by
# how canonical they are; the configured value is always tried first.
_RESULT_KEYS: tuple[str, ...] = (
    "results",
    "documents",
    "data",
    "matches",
    "hits",
    "items",
    "chunks",
)
_TITLE_KEYS: tuple[str, ...] = ("title", "name", "heading", "label")
_TEXT_KEYS: tuple[str, ...] = (
    "text",
    "snippet",
    "content",
    "chunk",
    "body",
    "passage",
    "page_content",
)
_REF_KEYS: tuple[str, ...] = ("url", "ref", "link", "uri", "source", "id", "_id")


def parse_ltm_bool(value: Any, *, default: bool = False) -> bool:
    """Strictly parse a boolean option such as ``allow_local`` (C18-B6).

    Rejects Python's truthy-string trap (``bool("false") == True``): only real
    booleans, integer ``1``, or explicit true strings (``"1"``, ``"true"``,
    ``"yes"``, ``"on"``) evaluate True.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("", "0", "false", "no", "off"):
            return False
        return default
    return default


@dataclass
class HttpRagConfig:
    """Declarative request/response mapping for an offsite RAG endpoint.

    Every field has a default, so ``HttpRagConfig()`` targets the most common
    shape (``POST {"query": ..., "k": ...}`` -> ``{"results": [{"text","title",
    "url"}]}``). All fields are plain JSON-friendly scalars/dicts so a caller can
    reconstruct one from a persisted source record via :meth:`from_dict`.
    """

    # -- request --------------------------------------------------------------
    method: str = "POST"  # "POST" | "GET"
    query_field: str = "query"  # JSON body / query-param name carrying the query
    top_k_field: str = "k"  # name carrying the result count; "" to omit it
    extra_headers: dict[str, str] = field(default_factory=dict)
    auth_scheme: str = "bearer"  # "bearer" | "header" | "none"
    auth_header: str = "Authorization"  # header name (custom for "header" scheme)
    timeout: float = 20.0  # per-request timeout, seconds

    # -- response mapping (the "field_map") -----------------------------------
    results_path: str = ""  # dotted path to the array; "" => try common keys
    title_field: str = "title"
    text_field: str = "text"  # source of the hit snippet
    ref_field: str = "url"
    score_field: str = "score"  # read for completeness; remote order is authoritative

    # -- optional write path --------------------------------------------------
    ingest_url: str = ""  # POST {title, content} here; "" => source is read-only
    # -- SSRF opt-in for local unauthenticated RAG endpoints ------------------
    allow_local: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "HttpRagConfig":
        """Build a config from a (possibly partial/dirty) persisted JSON dict.

        Unknown keys are ignored so old/new records both load cleanly.
        """
        data = data or {}
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in data.items() if k in known and v is not None}
        if "allow_local" in kwargs:
            kwargs["allow_local"] = parse_ltm_bool(kwargs["allow_local"], default=False)
        return cls(**kwargs)


def _coerce_str(value: Any) -> str:
    """Best-effort scalar -> str (join lists, stringify the rest)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(_coerce_str(v) for v in value if v not in (None, ""))
    return str(value)


def _dig(obj: Any, dotted: str) -> Any:
    """Walk ``obj`` following a dotted path (``a.b.c``); None on any miss."""
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


class HttpRagConnector(LTMConnector):
    """Delegate LTM search to an arbitrary external HTTP RAG endpoint."""

    name = "http_rag"

    def __init__(
        self,
        name: str,
        endpoint_url: str,
        http: Any,
        token_resolver: Callable[[], str | None] | None = None,
        config: HttpRagConfig | None = None,
    ) -> None:
        self.name = name or "http_rag"
        self.endpoint_url = endpoint_url
        # ``http`` is either a client instance (``.request``/``.post``/``.get``)
        # or a zero-arg factory producing one. Instances are caller-owned;
        # factory-built clients are closed after each use.
        self.http = http
        self.token_resolver = token_resolver or (lambda: None)
        self.config = config or HttpRagConfig()
        self.config.allow_local = parse_ltm_bool(self.config.allow_local, default=False)

    # -- LTMConnector ---------------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        method = (self.config.method or "POST").upper()
        payload: dict[str, Any] = {self.config.query_field: query}
        if self.config.top_k_field:
            payload[self.config.top_k_field] = k
        try:
            if method == "GET":
                resp = self._request(method, self.endpoint_url, params=payload)
            else:
                resp = self._request(method, self.endpoint_url, json=payload)
        except Exception as exc:  # noqa: BLE001 — network/timeout never crashes recall
            log.warning("http_rag '%s' request failed: %s", self.name, _mask_ltm_text(str(exc)))
            return []
        data = self._read_json(resp)
        if data is None:
            return []
        try:
            items = self._extract_results(data)
            hits = [self._to_hit(item) for item in items]
        except Exception as exc:  # noqa: BLE001 — a weird shape yields no hits, no crash
            log.warning(
                "http_rag '%s' response shape not understood: %s",
                self.name,
                _mask_ltm_text(str(exc)),
            )
            return []
        return hits[:k]

    def append(self, title: str, content: str) -> str:
        if not self.config.ingest_url:
            raise RuntimeError(
                f"LTM source '{self.name}' is a read-only offsite RAG endpoint; "
                "no ingest_url is configured, so it cannot store notes."
            )
        # C18-B4 (P0): Mask secrets before sending notes to an external RAG service.
        safe_title = _mask_ltm_text(str(title or ""))
        safe_content = _mask_ltm_text(str(content or ""))
        try:
            resp = self._request(
                "POST",
                self.config.ingest_url,
                json={"title": safe_title, "content": safe_content},
            )
        except Exception as exc:  # noqa: BLE001
            safe_err = _mask_ltm_text(str(exc))[:300]
            raise RuntimeError(
                f"LTM source '{self.name}' ingest request failed: {safe_err}"
            ) from exc
        status = int(getattr(resp, "status_code", 200) or 200)
        if status >= 400:
            raise RuntimeError(
                f"LTM source '{self.name}' ingest returned HTTP {status}"
            )
        data = self._read_json(resp) or {}
        if isinstance(data, dict):
            for key in ("ref", "id", "url", "_id"):
                if data.get(key):
                    return _coerce_str(data[key])
        return self.config.ingest_url

    # -- HTTP plumbing --------------------------------------------------------
    def _request(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        from ..providers import egress as _egress

        # C11-A7 (P1): Enforce Local-only egress guard BEFORE resolving tokens
        # or opening sockets.
        try:
            sc = _egress.current_scope()
            local_only_on = bool(sc.on or sc.unread)
        except Exception:  # noqa: BLE001 — fail closed
            local_only_on = True
        if local_only_on and not _egress.private_host(url):
            raise ValueError(
                f"HTTP RAG endpoint '{self.name}' is outside this network and blocked by Local only"
            )

        # Pre-validate syntactically BEFORE creating a client or calling
        # self._headers() so blocked SSRF URLs never read vaulted secrets.
        allow_local = parse_ltm_bool(self.config.allow_local, default=False)
        prelim_has_auth = has_auth_headers(
            self.config.extra_headers,
            auth_scheme=self.config.auth_scheme,
            auth_header=self.config.auth_header,
            has_token=False,
        )
        validate_rag_url(
            url,
            allow_local=allow_local,
            has_auth=prelim_has_auth,
            require_private=local_only_on,
            resolve_dns=False,
        )

        client, created = self._client()
        try:
            resolve_dns = not _uses_mock_or_double_client(client)
            if resolve_dns:
                # Resolve DNS BEFORE reading vaulted tokens so DNS-rebound URLs
                # (or .local -> public IP under Local only) never read secrets.
                validate_rag_url(
                    url,
                    allow_local=allow_local,
                    has_auth=prelim_has_auth,
                    require_private=local_only_on,
                    resolve_dns=True,
                )
            headers = self._headers()
            has_auth = has_auth_headers(
                headers,
                auth_scheme=self.config.auth_scheme,
                auth_header=self.config.auth_header,
                has_token=False,
            )
            if allow_local and has_auth and not prelim_has_auth:
                validate_rag_url(
                    url,
                    allow_local=allow_local,
                    has_auth=True,
                    require_private=local_only_on,
                    resolve_dns=resolve_dns,
                )
            return self._call_bounded(
                client, method.upper(), url, json=json, params=params, headers=headers
            )
        finally:
            if created:
                self._close(client)

    def _client(self) -> tuple[Any, bool]:
        """Resolve ``self.http`` to ``(client, created)``.

        A client instance is not callable; a factory is. Factory-built clients
        are ours to close (``created=True``); injected instances are not.
        """
        if callable(self.http):
            return self.http(), True
        return self.http, False

    def _call_bounded(
        self,
        client: Any,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None,
        params: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> Any:
        """Execute one non-redirecting request with a hard response byte cap."""
        is_mock_or_double = _uses_mock_or_double_client(client)
        stream_fn = getattr(client, "stream", None)
        if callable(stream_fn):
            stream_kw: dict[str, Any] = {
                "json": json,
                "params": params,
                "headers": headers,
                "timeout": self.config.timeout,
                "follow_redirects": False,
            }
            try:
                cm = stream_fn(method, url, **stream_kw)
            except TypeError:
                if not is_mock_or_double:
                    raise
                stream_kw.pop("follow_redirects", None)
                cm = stream_fn(method, url, **stream_kw)
            if hasattr(cm, "__aenter__"):
                async def _read_async() -> _BoundedResponse:
                    async with cm as resp:
                        status = int(getattr(resp, "status_code", 200) or 200)
                        resp_headers = getattr(resp, "headers", None) or {}
                        if 300 <= status < 400:
                            raise ValueError(
                                f"http_rag redirects are disabled (HTTP {status})"
                            )
                        self._check_content_length(resp_headers)
                        buf = bytearray()
                        async for chunk in resp.aiter_bytes():
                            if not chunk:
                                continue
                            if len(buf) + len(chunk) > MAX_RAG_RESPONSE_BYTES:
                                raise ValueError(
                                    f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap"
                                )
                            buf.extend(chunk)
                        return _BoundedResponse(status, resp_headers, bytes(buf))

                return self._drive(_read_async())
            if hasattr(cm, "__enter__"):
                with cm as resp:
                    status = int(getattr(resp, "status_code", 200) or 200)
                    resp_headers = getattr(resp, "headers", None) or {}
                    if 300 <= status < 400:
                        raise ValueError(
                            f"http_rag redirects are disabled (HTTP {status})"
                        )
                    self._check_content_length(resp_headers)
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        if len(buf) + len(chunk) > MAX_RAG_RESPONSE_BYTES:
                            raise ValueError(
                                f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap"
                            )
                        buf.extend(chunk)
                    return _BoundedResponse(status, resp_headers, bytes(buf))

        raw = self._call(client, method, url, json=json, params=params, headers=headers)
        resp = self._drive(raw)
        status = int(getattr(resp, "status_code", 200) or 200)
        if 300 <= status < 400:
            raise ValueError(f"http_rag redirects are disabled (HTTP {status})")
        resp_headers = getattr(resp, "headers", None) or {}
        self._check_content_length(resp_headers)
        body = getattr(resp, "content", None)
        if isinstance(body, (bytes, bytearray)) and len(body) > MAX_RAG_RESPONSE_BYTES:
            raise ValueError(
                f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap"
            )
        return resp

    @staticmethod
    def _check_content_length(headers: Any) -> None:
        if not headers or not hasattr(headers, "get"):
            return
        cl_raw = headers.get("content-length") or headers.get("Content-Length")
        if cl_raw is None:
            return
        try:
            cl_val = int(str(cl_raw).strip())
        except ValueError:
            return
        if cl_val > MAX_RAG_RESPONSE_BYTES:
            raise ValueError(
                f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap"
            )

    def _call(
        self,
        client: Any,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None,
        params: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> Any:
        is_mock_or_double = _uses_mock_or_double_client(client)
        request = getattr(client, "request", None)
        if callable(request):
            kw: dict[str, Any] = {
                "json": json,
                "params": params,
                "headers": headers,
                "timeout": self.config.timeout,
                "follow_redirects": False,
            }
            try:
                return request(method, url, **kw)
            except TypeError:
                if not is_mock_or_double:
                    raise
                kw.pop("follow_redirects", None)
                return request(method, url, **kw)
        # Minimal fake clients may only expose post/get (Notion-style).
        if method == "GET":
            return client.get(url, params=params, headers=headers)
        return client.post(url, json=json, headers=headers)

    @staticmethod
    def _drive(value: Any) -> Any:
        """Run an awaitable to completion so a sync ``search`` can use an async client."""
        if not inspect.isawaitable(value):
            return value
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(value)
        # Already inside a running loop: drive the coroutine on a private loop in
        # a worker thread (a coroutine isn't bound to a loop until it's run).
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, value).result()

    def _close(self, client: Any) -> None:
        for attr in ("aclose", "close"):
            fn = getattr(client, attr, None)
            if callable(fn):
                try:
                    self._drive(fn())
                except Exception:  # noqa: BLE001 — teardown must never surface
                    pass
                return

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.config.extra_headers:
            headers.update(self.config.extra_headers)
        scheme = (self.config.auth_scheme or "none").lower()
        if scheme != "none":
            token = self.token_resolver()
            if token:
                name = self.config.auth_header or "Authorization"
                headers[name] = f"Bearer {token}" if scheme == "bearer" else token
        return headers

    @staticmethod
    def _read_json(resp: Any) -> Any:
        """Parse a response body, tolerating non-200 and malformed JSON -> None."""
        if resp is None:
            return None
        status = int(getattr(resp, "status_code", 200) or 200)
        if status >= 400:
            log.warning("http_rag endpoint returned HTTP %s", status)
            return None
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001 — malformed body degrades to no hits
            log.warning("http_rag response was not valid JSON: %s", exc)
            return None

    # -- response normalisation ----------------------------------------------
    def _extract_results(self, data: Any) -> list[Any]:
        # 1) explicit configured path wins when it lands on a list
        if self.config.results_path:
            found = _dig(data, self.config.results_path)
            if isinstance(found, list):
                return found
        # 2) a bare top-level array
        if isinstance(data, list):
            return data
        # 3) the common wrapper keys
        if isinstance(data, dict):
            for key in _RESULT_KEYS:
                value = data.get(key)
                if isinstance(value, list):
                    return value
        return []

    def _to_hit(self, item: Any) -> dict[str, Any]:
        if not isinstance(item, dict):
            text = _coerce_str(item)
            return {
                "title": (text[:60].strip() or "result"),
                "snippet": text,
                "ref": "",
                "source": self.name,
            }
        title = self._field(item, self.config.title_field, _TITLE_KEYS)
        snippet = self._field(item, self.config.text_field, _TEXT_KEYS)
        ref = self._field(item, self.config.ref_field, _REF_KEYS)
        if not title:
            title = snippet[:60].strip() or ref or "result"
        return {"title": title, "snippet": snippet, "ref": ref, "source": self.name}

    @staticmethod
    def _field(item: dict[str, Any], primary: str, candidates: tuple[str, ...]) -> str:
        """First non-empty of the configured field then common candidates.

        Also digs into a nested ``metadata`` dict (Pinecone-style items keep the
        text/title there).
        """
        keys: list[str] = []
        if primary:
            keys.append(primary)
        keys.extend(c for c in candidates if c != primary)
        for key in keys:
            if item.get(key) not in (None, ""):
                return _coerce_str(item[key])
        meta = item.get("metadata")
        if isinstance(meta, dict):
            for key in keys:
                if meta.get(key) not in (None, ""):
                    return _coerce_str(meta[key])
        return ""
