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
from dataclasses import dataclass, field, fields
from typing import Any, Callable

from ..core import http as _http
from .base import LTMConnector, _mask_ltm_text

log = logging.getLogger(__name__)

#: C11-A7 (P1): Hard cap on HTTP RAG response payloads (4 MiB).
MAX_RAG_RESPONSE_BYTES = 4 * 1024 * 1024
_METADATA_HOSTS = _http.METADATA_HOSTNAMES
_THIS_NET_V4 = _http.THIS_NET_V4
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
    return _http.reserved_control_ports()


def validate_rag_url(
    url: str,
    *,
    allow_local: bool = False,
    has_auth: bool = False,
    require_private: bool = False,
    resolve_dns: bool = True,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """C11-A7 (P1): Validate an ``http_rag`` endpoint or ingest URL."""
    try:
        ips = _http.validate_outbound_url(
            str(url or ""),
            policy="allow_private" if allow_local else "public",
            block_control_ports=True,
            resolve_dns=resolve_dns,
            allow_userinfo=True,
            resolver=resolver,
            fail_closed_dns=True,
            respect_dns_guard=False,
        )
    except ValueError as exc:
        if "reserved local control port" in str(exc):
            raise ValueError(
                f"HTTP RAG URL refused: local control loopback port is blocked ({exc})"
            ) from exc
        raise
    if has_auth and any(_http.is_loopback_ip(ipaddress.ip_address(a)) for a in ips):
        raise ValueError(
            "HTTP RAG URL refused: loopback address is blocked when authentication credentials are attached"
        )
    if require_private and any(
        not _http.is_private_or_reserved_ip(c)
        for a in ips
        for c in _http.ip_candidates(ipaddress.ip_address(a))
    ):
        raise ValueError("HTTP RAG URL refused: public IP is blocked while Local only is active")
    return str(url).strip()


def _uses_mock_or_double_client(client: Any) -> bool:
    return _http.is_mock_transport_or_double(client)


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
                    import httpx as _httpx

                    async with cm as resp:
                        status = int(getattr(resp, "status_code", 200) or 200)
                        resp_headers = getattr(resp, "headers", None) or {}
                        if 300 <= status < 400:
                            raise ValueError(
                                f"http_rag redirects are disabled (HTTP {status})"
                            )
                        try:
                            body, _, _ = await _http.aread_bounded_bytes(
                                resp,
                                MAX_RAG_RESPONSE_BYTES,
                                overflow_message=f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap",
                                allow_non_streaming=True,
                            )
                        except (_httpx.ReadError, _httpx.DecodingError) as exc:
                            raise ValueError(str(exc)) from exc
                        return _BoundedResponse(status, resp_headers, body)

                return self._drive(_read_async())
            if hasattr(cm, "__enter__"):
                import httpx as _httpx

                with cm as resp:
                    status = int(getattr(resp, "status_code", 200) or 200)
                    resp_headers = getattr(resp, "headers", None) or {}
                    if 300 <= status < 400:
                        raise ValueError(
                            f"http_rag redirects are disabled (HTTP {status})"
                        )
                    try:
                        body, _, _ = _http.read_bounded_bytes(
                            resp,
                            MAX_RAG_RESPONSE_BYTES,
                            overflow_message=f"http_rag response exceeded {MAX_RAG_RESPONSE_BYTES} byte cap",
                            allow_non_streaming=True,
                        )
                    except (_httpx.ReadError, _httpx.DecodingError) as exc:
                        raise ValueError(str(exc)) from exc
                    return _BoundedResponse(status, resp_headers, body)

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
