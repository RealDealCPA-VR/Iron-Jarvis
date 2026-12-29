"""An MCP-served brain as a long-term-memory source (kind ``mcp``).

The user's own memory server — an Obsidian brain behind ``mcp-remote``, a
hosted notes MCP, anything speaking the protocol — plugs into the SAME
LongTermMemory surface as the local brain/Obsidian/Notion connectors.

Tool names vary per server, so the connector DISCOVERS them: the first tool
whose name (then description) matches a search-ish pattern serves
:meth:`search` (never one whose name has a write-like word, and only one
taking a query-like string parameter — see
:meth:`McpBrainConnector._pick_search`), an append-ish one serves
:meth:`append`, and arguments are
mapped from the tool's OWN input schema (query/q/text…, title/name…,
content/body…). Results normalize to the uniform hit shape
``{title, snippet, ref, source}`` whether the server returns JSON lists or
plain text.

Connection is LAZY: registering the source does nothing over the network, so
boot can never hang on a remote brain and a dead server degrades to an honest
error at query time. The bearer token is resolved from the encrypted vault at
connect time — never stored on the record.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import json
import re
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from .base import LTMConnector, LTMWriteRefused, _mask_ltm_text
from .cloud_base import _is_noncanonical_ipv4_host
from .http_rag import (
    _ALIBABA_IMDS_V4,
    _AWS_IPV6_IMDS,
    _CGNAT_NET_V4,
    _ECS_IMDS_V4,
    _IPV4_COMPAT_NET,
    _LOOPBACK_V6,
    _METADATA_HOSTS,
    _NAT64_WK_NET,
    _SIIT_NET,
    _THIS_NET_V4,
    _UNSPEC_V6,
    _daemon_ports,
)


def _resolve_maybe_async(value: Any) -> Any:
    """The LTM contract is SYNC; the real MCPClient's methods are ASYNC (test
    fakes are sync). Run a coroutine to completion — from a worker thread
    (FastAPI sync routes, the graph builder) a private loop is safe; if a loop
    is already running (agent tool path) hop to a helper thread."""
    if not asyncio.iscoroutine(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, value).result()

_SEARCH_RX = re.compile(r"search|query|recall|retrieve|find|lookup", re.IGNORECASE)

_APPEND_RX = re.compile(
    r"append|add|create|write|save|store|note|ingest|upsert", re.IGNORECASE
)
_LIST_RX = re.compile(r"\b(list|all|recent|browse|index|enumerate)", re.IGNORECASE)
_QUERY_KEYS = ("query", "q", "text", "search", "keywords", "prompt", "input")
_TITLE_KEYS = ("title", "name", "subject", "summary", "heading", "filename", "path")
_CONTENT_KEYS = ("content", "text", "body", "note", "markdown", "data")
_LIMIT_KEYS = ("k", "limit", "top_k", "max_results", "count")
_RESULT_LIST_KEYS = ("results", "result", "hits", "items", "notes", "documents", "matches")

#: WORDS that make a tool unfit to serve search, whatever else its name says
#: (v1.290.0). A search is sent the caller's query text VERBATIM — from a chat
#: turn, an agent, and since v1.290.0 an external harness through the Build
#: pane's Memory capability — so a third-party server's ``find_and_replace``,
#: ``query_and_update`` or ``run_query`` (a SQL door) must never be the pick
#: just because "find"/"query" appears in its name. Matched against the name's
#: WORDS (split on ``_``/``-``/``.``/spaces and camelCase), not as substrings,
#: so ``search_assets`` is not refused for containing "set".
_WRITE_WORDS = frozenset({
    "write", "update", "delete", "remove", "replace", "insert", "create", "set",
    "put", "patch", "upsert", "drop", "exec", "execute", "run", "sql", "mutate",
    "append", "save",
})
#: Words that say a tool works on ONE note (v1.406.0 review): a note op
#: prefers ``delete_page`` over ``delete_tag`` among tools with the same verb.
_NOTE_NOUNS = frozenset({
    "page", "pages", "note", "notes", "doc", "docs", "document", "documents",
    "entry", "entries", "file", "files", "article", "articles", "memory", "memories",
})
#: Names that SAY search. Preferred over the bare ``query``/``find`` family,
#: which is where database verbs live.
_STRONG_SEARCH_RX = re.compile(r"search|recall|retrieve|lookup", re.IGNORECASE)
_NAME_WORD_RX = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _name_words(name: str) -> set[str]:
    """``find_and_replace`` -> {find, and, replace}; ``runQuery`` -> {run, query}."""
    return {w.lower() for w in _NAME_WORD_RX.findall(name or "")}


def _is_write_like(tool: dict[str, Any]) -> bool:
    return bool(_name_words(str(tool.get("name", ""))) & _WRITE_WORDS)


def _string_query_key(tool: dict[str, Any]) -> "str | None":
    """The query-like STRING parameter this tool takes, or ``None``.

    A property with no declared ``type`` accepts a string (JSON Schema: no
    constraint), so it counts; one declared as a non-string type does not. A
    tool with no query-like parameter at all is refused rather than handed the
    query under its first key — that fallback is how the text would land in a
    ``sql`` or ``id`` argument."""
    props = (tool.get("inputSchema") or {}).get("properties") or {}
    if not isinstance(props, dict):
        return None
    for key in _QUERY_KEYS:
        spec = props.get(key)
        if key not in props:
            continue
        declared = spec.get("type") if isinstance(spec, dict) else None
        if declared is None or declared == "string" or (
            isinstance(declared, list) and "string" in declared
        ):
            return key
    return None


#: Health probing (v1.173.0). v1.172.0 gave LOCAL bases a ``health()``; a remote
#: brain reported ``available: null`` — and an MCP-served brain is exactly the
#: kind that goes dark (its tools load once, at daemon boot), so the honest
#: unknown was least useful precisely where it mattered most.
#:
#: A page poll must never wait on a dead server, so the probe runs on a
#: THROWAWAY daemon thread with a deadline. Overrunning it reports
#: ``available: None`` — "the check timed out" is not proof the base is broken,
#: and a false red would send the user hunting a bug that isn't there.
_HEALTH_TIMEOUT = 4.0
#: How long a verdict is reused: the Memory page and Connections both poll on a
#: timer, and an uncached probe would open a socket every few seconds per base.
_HEALTH_TTL = 60.0
#: An unknown expires SOONER than a real verdict — it means "couldn't tell yet",
#: and a server that came back should not stay grey for a whole minute.
_HEALTH_UNKNOWN_TTL = 15.0
#: Substrings that make a connection failure a CREDENTIAL problem rather than a
#: reachability one — the two have different fixes, and saying "cannot reach"
#: for a 401 sends the user to restart a server that is running fine.
#:
#: These are WORDS, unambiguous wherever they appear. The status CODES are
#: handled separately (:func:`_is_auth_failure`): a bare "401"/"403" substring
#: matched the endpoint URL too, so a brain on ``http://host:4013/mcp`` that
#: was simply DOWN got diagnosed as "the server refused the credentials" —
#: the same mis-routing this split exists to prevent, in the other direction.
_AUTH_MARKERS = (
    "unauthorized",
    "unauthorised",
    "forbidden",
    "invalid token",
    "authentication",
    "api key",
)
#: Anything that can carry digits which are NOT a status code: the endpoint url
#: and any ``host:port``. Stripped before the status codes are looked for.
_LOCATION_RX = re.compile(r"\w+://\S+|:\d{2,5}\b")
#: A status code as its own number (never a slice of 4013 / 14031).
_AUTH_STATUS_RX = re.compile(r"(?<!\d)(?:401|403)(?!\d)")


def _is_auth_failure(text: str) -> bool:
    """Does this failure text mean "the credentials were refused"?"""
    low = text.lower()
    if any(m in low for m in _AUTH_MARKERS):
        return True
    return bool(_AUTH_STATUS_RX.search(_LOCATION_RX.sub(" ", low)))


def _content_text(res: dict[str, Any] | None) -> str:
    """Flatten an MCP tools/call result's text content blocks."""
    parts: list[str] = []
    for c in (res or {}).get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            parts.append(str(c.get("text", "")))
    return "\n".join(parts)


def _result_items(res: "dict[str, Any] | None") -> "list[Any] | None":
    """The list a tools/call answered with, when it answered with one
    (v1.408.0). Measured on the user's real wiki server (a Python MCP SDK
    server): a tool that returns a list arrives as ``structuredContent``
    ``{"result": [...]}`` and as ONE text block PER ITEM — joined, those
    blocks are not JSON, and the whole reply used to collapse into a single
    "hit" holding the first 80 characters."""
    res = res or {}
    sc = res.get("structuredContent")
    if isinstance(sc, list):
        return sc
    if isinstance(sc, dict):
        for key in _RESULT_LIST_KEYS:
            if isinstance(sc.get(key), list):
                return sc[key]
    blocks = [str(c.get("text", "")) for c in res.get("content") or []
              if isinstance(c, dict) and c.get("type") == "text"]
    if len(blocks) > 1:
        items = []
        for b in blocks:
            try:
                items.append(json.loads(b))
            except (ValueError, TypeError):
                return None
        if all(isinstance(i, dict) for i in items):
            return items
    return None


def _hits_from_res(res: "dict[str, Any] | None", source: str, k: int) -> list[dict[str, Any]]:
    items = _result_items(res)
    if items is not None:
        return _hits_from_text(json.dumps(items), source, k)
    return _hits_from_text(_content_text(res), source, k)


def note_text(res: "dict[str, Any] | None") -> str:
    """One note's TEXT out of a read reply (v1.408.0): a server that answers
    JSON (``{"path", "frontmatter", "content", ...}`` — the user's wiki)
    gives its ``content``/``body``/``text``; anything else is the text as
    sent. Read-back compared against the JSON used to fail on any quote."""
    res = res or {}
    candidates: list[Any] = []
    if isinstance(res.get("structuredContent"), dict):
        candidates.append(res["structuredContent"])
    text = _content_text(res)
    try:
        candidates.append(json.loads(text))
    except (ValueError, TypeError):
        pass
    for data in candidates:
        if isinstance(data, dict):
            for key in ("content", "body", "text", "markdown"):
                if isinstance(data.get(key), str):
                    return data[key]
    return text


def _hits_from_text(text: str, source: str, k: int) -> list[dict[str, Any]]:
    """Normalize a server's reply to uniform hits — JSON first, prose fallback."""
    data: Any = None
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        data = None
    items: list[Any] | None = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in _RESULT_LIST_KEYS:
            if isinstance(data.get(key), list):
                items = data[key]
                break
    hits: list[dict[str, Any]] = []
    if items is not None:
        for it in items[:k]:
            if isinstance(it, dict):
                title = str(
                    it.get("title") or it.get("name") or it.get("path")
                    or it.get("id") or "note"
                )
                snippet = str(
                    it.get("snippet") or it.get("content") or it.get("text")
                    or it.get("excerpt") or ""
                )[:500]
                ref = str(
                    it.get("ref") or it.get("path") or it.get("id")
                    or it.get("url") or title
                )
            else:
                s = str(it)
                title, snippet, ref = s[:80], s[:500], s[:200]
            hits.append({"title": title, "snippet": snippet, "ref": ref, "source": source})
        return hits
    # Plain text: paragraphs become hits (an honest degrade, never empty-silent
    # when the server DID answer).
    for block in [b.strip() for b in text.split("\n\n") if b.strip()][:k]:
        first = block.splitlines()[0][:80]
        hits.append({"title": first, "snippet": block[:500], "ref": first, "source": source})
    return hits


#: Iron Jarvis local proxy port (never a valid MCP brain target).
_MCP_BLOCKED_LOOPBACK_PORTS: frozenset[int] = frozenset({8765})


def _check_mcp_ip(
    ip: Any,
    *,
    port: int | None,
    allow_local: bool,
    require_private: bool = False,
) -> str | None:
    """Return a refusal reason if *ip* is disallowed for an HTTP MCP brain, else None."""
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
            why = _check_mcp_ip(
                inner,
                port=port,
                allow_local=allow_local,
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
    if ip.is_loopback:
        blocked_ports = _daemon_ports() | _MCP_BLOCKED_LOOPBACK_PORTS
        if port in blocked_ports:
            return "daemon/proxy loopback port is blocked"
        # Legitimate local non-daemon loopback MCP brain servers are permitted.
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


def validate_mcp_brain_url(
    url: str,
    *,
    allow_local: bool = False,
    require_private: bool = False,
    resolve_dns: bool = True,
    resolver: "Callable[[str], list[str]] | None" = None,
) -> str:
    """C12-A5 (P0): Validate an HTTP MCP brain endpoint URL.

    * Allows only ``http://`` and ``https://`` schemes.
    * Rejects control characters, backslashes in authority, and non-canonical
      IPv4 literals (hex/octal/shorthand/integer).
    * Always blocks cloud metadata / link-local (``169.254.0.0/16``,
      ``fe80::/10``, ``metadata.google.internal``), ``0.0.0.0/8``, ``::``,
      multicast, reserved, and Iron Jarvis daemon/dashboard/proxy loopback
      ports (``8787``, ``8788``, ``8765``, ``IRONJARVIS_PORT``).
    * Blocks RFC1918, ULA, and CGNAT (``100.64.0.0/10``) LAN addresses unless
      ``allow_local=True``, while permitting legitimate local non-daemon
      loopback MCP brain servers.
    * When ``require_private=True`` (Local only), rejects public IPs.
    * When ``resolve_dns=True``, resolves hostnames and enforces the same IP
      checks on every returned address to prevent DNS-rebinding SSRF.
    """
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("MCP memory base URL is required")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("MCP memory base URL contains control characters")
    if "://" not in raw:
        raise ValueError("MCP memory base URL must include http:// or https:// scheme")
    after_scheme = raw.split("://", 1)[1]
    authority = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
    if "\\" in authority:
        raise ValueError("MCP memory base URL authority contains backslash")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"MCP memory base URL scheme {parsed.scheme or '(none)'!r} is not allowed (http/https only)"
        )
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise ValueError("MCP memory base URL has no host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"MCP memory base URL has invalid port: {exc}") from exc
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
        raise ValueError(f"MCP memory base URL host {host!r} is a blocked metadata host")
    if _is_noncanonical_ipv4_host(host):
        raise ValueError(f"MCP memory base URL uses non-canonical IPv4 host {host!r}")

    if host == "localhost" or host.endswith(".localhost"):
        why = _check_mcp_ip(
            ipaddress.IPv4Address("127.0.0.1"),
            port=eff_port,
            allow_local=allow_local,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"MCP memory base URL host {host!r} refused: {why}")
        return raw

    bare_host = host.split("%", 1)[0] if ":" in host else host
    try:
        literal = ipaddress.ip_address(bare_host)
    except ValueError:
        literal = None
    if literal is not None:
        why = _check_mcp_ip(
            literal,
            port=eff_port,
            allow_local=allow_local,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"MCP memory base URL IP {host!r} refused: {why}")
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
        raise ValueError(f"could not resolve MCP memory base host {host!r}: {exc}") from exc
    if not addrs:
        raise ValueError(f"MCP memory base host {host!r} resolved to no addresses")
    for raw_addr in addrs:
        try:
            ip = ipaddress.ip_address(str(raw_addr).split("%")[0])
        except ValueError as exc:
            raise ValueError(
                f"MCP memory base host {host!r} resolved to invalid IP {raw_addr!r}"
            ) from exc
        why = _check_mcp_ip(
            ip,
            port=eff_port,
            allow_local=allow_local,
            require_private=require_private,
        )
        if why:
            raise ValueError(f"MCP memory base host {host!r} resolves to refused IP {ip}: {why}")
    return raw


class McpBrainConnector(LTMConnector):
    """Long-term memory over an MCP server (HTTP/SSE url or stdio command)."""

    def __init__(
        self,
        name: str,
        *,
        url: str = "",
        headers: "dict[str, str] | None" = None,
        token_resolver: "Callable[[], str | None] | None" = None,
        command: str = "",
        args: "list[str] | None" = None,
        env: "dict[str, str] | None" = None,
        client: Any = None,
        roles: "dict[str, dict[str, Any]] | None" = None,
        allow_local: bool = False,
    ) -> None:
        self.name = name
        #: The tools the USER confirmed per role (v1.408.0, ``mcp_roles``);
        #: None = never confirmed: search and read use the read-only safe
        #: pick, and nothing saves, adds to or changes a note through the
        #: brain tools.
        self.roles = roles
        self._url = url
        self._headers = dict(headers or {})
        self._token_resolver = token_resolver
        self._command = command
        self._args = list(args or [])
        self._env = dict(env or {})
        from .http_rag import parse_ltm_bool

        self._allow_local = parse_ltm_bool(allow_local, default=False)
        self._client = client  # injected in tests; built lazily otherwise
        self._tools: "list[dict[str, Any]] | None" = None
        # Health-probe state (v1.173.0): the cached verdict + its stamp, and a
        # flag so a poll that arrives while a probe is still hanging does not
        # pile a second thread onto the same dead server.
        self._health_lock = threading.Lock()
        self._health: "tuple[float, dict[str, Any]] | None" = None
        self._probing = False
        # The in-flight probe's answer box and its "done" signal. A caller that
        # loses the race WAITS for this instead of inventing an unknown — the
        # Memory page mounts two consumers of /ltm/sources in one commit, and
        # a coin-flip grey card on a healthy base is the opposite of the job.
        self._probe_box: "dict[str, dict[str, Any]]" = {}
        self._probe_done: "threading.Event | None" = None

    # -- lazy connection ----------------------------------------------------
    @staticmethod
    def _local_only_active() -> bool:
        """Fail-closed check for Local-only mode (including ``sc.unread``, C15-B5)."""
        from ..providers import egress as _egress

        try:
            sc = _egress.current_scope()
            return bool(sc.on or sc.unread)
        except Exception:  # noqa: BLE001 — fail closed
            return True

    def _build_client(self) -> Any:
        """The transport/client ONLY — no tools fetch. Split out of
        :meth:`_connect` so :meth:`health` can force a FRESH ``tools/list``:
        ``self._tools`` is cached for the life of the process, so answering the
        probe from it would report green for a server that has since gone
        dark — the precise lie this health check exists to stop."""
        local_only_on = self._local_only_active()

        # Re-check Local-only egress even when self._client is already cached
        # (e.g. from an earlier health() probe before local_only_scope(True)).
        if local_only_on:
            if self._url:
                validate_mcp_brain_url(
                    self._url,
                    allow_local=self._allow_local,
                    require_private=True,
                    resolve_dns=True,
                )
            elif self._command:
                raise LTMWriteRefused(
                    f"MCP memory base '{self.name}' runs an external command and is "
                    "blocked while Local only is active."
                )

        if self._client is None:
            from ..mcp.client import HTTP_CONNECT_TIMEOUT_S, HttpTransport, MCPClient
            from ..mcp.tools import _build_transport

            if self._url:
                validate_mcp_brain_url(
                    self._url,
                    allow_local=self._allow_local,
                    require_private=local_only_on,
                    resolve_dns=True,
                )
                headers = dict(self._headers)
                if self._token_resolver is not None:
                    tok = self._token_resolver()
                    if tok:
                        headers.setdefault("Authorization", f"Bearer {tok}")

                def _mcp_http_client_factory() -> Any:
                    import httpx

                    return httpx.Client(
                        timeout=httpx.Timeout(30.0, connect=HTTP_CONNECT_TIMEOUT_S),
                        trust_env=False,
                        follow_redirects=False,
                    )

                transport: Any = HttpTransport(
                    self._url,
                    headers=headers,
                    client_factory=_mcp_http_client_factory,
                )
            elif self._command:
                # C12-A5 (P0): Build stdio transport through mcp.tools._build_transport
                # so the child env is scrubbed via sandbox.native.build_env() and
                # merges self._env over that safe base instead of passing env=None.
                transport = _build_transport(
                    {
                        "name": self.name,
                        "command": self._command,
                        "args": list(self._args),
                        "env": dict(self._env),
                    },
                    None,
                )
            else:
                raise RuntimeError(f"{self.name}: no MCP url or command configured")
            self._client = MCPClient(transport, name=self.name)
        return self._client

    def _connect(self) -> Any:
        client = self._build_client()
        if self._tools is None:
            self._tools = _resolve_maybe_async(client.list_tools())
        return client

    def _relist(self, client: Any) -> None:
        """One fresh ``tools/list``, ADOPTED ONLY IF IT HAS TOOLS.

        The cache is repaired, never downgraded: an empty answer from a server
        that is restarting must not blank a known-good list, because
        :meth:`_connect` re-lists only when ``_tools is None`` and every later
        search would then raise "no search-like tool" for the life of the
        process — silent, permanent blindness dressed up as "no such note"."""
        fresh = _resolve_maybe_async(client.list_tools())
        if isinstance(fresh, list) and fresh:
            self._tools = list(fresh)

    def _pick(
        self,
        rx: re.Pattern[str],
        *,
        exclude: "re.Pattern[str] | None" = None,
        tools: "list[dict[str, Any]] | None" = None,
    ) -> "dict[str, Any] | None":
        """First tool whose NAME (then description) matches *rx* — skipping any
        whose name matches *exclude* (the append pick must never grab
        ``search_notes`` just because "note" appears in it).

        *tools* scans a caller-supplied list instead of the cache: the health
        probe judges the list it just fetched WITHOUT publishing it, so a
        transient bad answer stays a verdict and never becomes state."""

        def ok(t: dict[str, Any]) -> bool:
            return exclude is None or not exclude.search(str(t.get("name", "")))

        candidates = self._tools if tools is None else tools
        for t in candidates or []:
            if ok(t) and rx.search(str(t.get("name", ""))):
                return t
        for t in candidates or []:
            if ok(t) and rx.search(str(t.get("description", ""))):
                return t
        return None

    def _pick_search(
        self, *, tools: "list[dict[str, Any]] | None" = None
    ) -> "dict[str, Any] | None":
        """The tool that serves :meth:`search` — the SAFE one, or none (v1.290.0).

        Every candidate must (a) have no write-like word in its name
        (:data:`_WRITE_WORDS`) and (b) take a query-like string parameter
        (:func:`_string_query_key`). Among those, in order: a name that says
        search/recall/retrieve/lookup, then a name with the bare ``query``/
        ``find``, then a description that says search. List order decides only
        within a tier, so ``find_and_replace`` listed before ``search_notes``
        can never win. ``None`` means nothing is called at all.
        """
        candidates = [
            t
            for t in (self._tools if tools is None else tools) or []
            if isinstance(t, dict) and not _is_write_like(t) and _string_query_key(t)
        ]
        for test in (
            lambda t: _STRONG_SEARCH_RX.search(str(t.get("name", ""))),
            lambda t: _SEARCH_RX.search(str(t.get("name", ""))),
            lambda t: _SEARCH_RX.search(str(t.get("description", ""))),
        ):
            for t in candidates:
                if test(t):
                    return t
        return None

    def _pick_or_refresh(
        self, rx: re.Pattern[str], *, exclude: "re.Pattern[str] | None" = None
    ) -> "dict[str, Any] | None":
        """:meth:`_pick`, and when it finds nothing, ONE fresh ``tools/list``
        before giving up. Belt and braces for the cache: a base whose tools
        were empty or partial at boot (an `mcp-remote` bridge still starting)
        self-heals on the next call instead of staying dead until a restart."""
        tool = self._pick(rx, exclude=exclude)
        if tool is not None:
            return tool
        try:
            self._relist(self._build_client())
        except Exception:  # noqa: BLE001 — the caller's own error is the report
            return None
        return self._pick(rx, exclude=exclude)

    @staticmethod
    def _schema_keys(tool: dict[str, Any]) -> list[str]:
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        return list(props.keys())

    @staticmethod
    def _map_arg(keys: list[str], prefs: tuple[str, ...], value: str) -> dict[str, Any]:
        for k in prefs:
            if k in keys:
                return {k: value}
        return {keys[0]: value} if keys else {"query": value}

    # -- availability (v1.173.0) --------------------------------------------
    def _label(self) -> str:
        """What to SHOW as this base's location — the url, or the command line
        that starts the server. Never a secret: the bearer token lives in the
        vault and rides in a header, never in either of these."""
        if self._url:
            return self._url
        if self._command:
            return " ".join([self._command, *self._args]).strip()
        return ""

    def location(self) -> str:
        """The base's location, with NO network work — so a caller that skips
        the probe (a spent budget on ``/ltm/sources``) can still show the row
        the user is most likely to be confused about with something to check
        against reality."""
        return self._label()

    @staticmethod
    def _failure_detail(exc: BaseException) -> str:
        """What went wrong AND where to fix it.

        The surface named here must be the one that actually manages this base:
        MCP-kind LTM bases are added/removed on the MEMORY page's Long-term
        tab (``POST/DELETE /ltm/sources``). The Connections page manages MCP
        TOOL servers — a different registry, where this base does not appear —
        so sending the user there is an instruction that cannot work."""
        text = _mask_ltm_text(f"{type(exc).__name__}: {exc}")[:300]
        if _is_auth_failure(text):
            return (
                f"the server refused the credentials ({text}) — re-add this base "
                "on the Memory page with a fresh token"
            )
        return (
            f"cannot connect to the MCP server ({text}) — check it is running "
            "and the endpoint is right, then re-add this base on the Memory "
            "page's Long-term tab"
        )

    def _unknown(self, detail: str) -> dict[str, Any]:
        return {"available": None, "detail": detail, "path": self._label()}

    def _probe(self) -> dict[str, Any]:
        """One real check: connect, re-list the tools, and require a
        SEARCH-LIKE one. Probing what search actually NEEDS (the same
        ``_pick_search``) rather than "a socket opened" is the whole
        point — a server that answers but exposes no search tool is a base
        that silently returns nothing to every recall."""
        path = self._label()
        if self._client is None and not self._url and not self._command:
            return {
                "available": False,
                "path": path,
                "detail": (
                    "no MCP url or command is configured for this base — re-add "
                    "it with the server's endpoint URL (or the command that "
                    "starts it)"
                ),
            }
        try:
            client = self._build_client()
            tools = _resolve_maybe_async(client.list_tools())
        except Exception as exc:  # noqa: BLE001 — every failure is a verdict
            return {"available": False, "path": path, "detail": self._failure_detail(exc)}
        # The verdict is judged from a LOCAL list. A health check is a READER:
        # it must never be able to make the base worse. Publishing this answer
        # unconditionally meant one probe landing on a restarting server (empty
        # or non-list ``tools``) blanked ``_tools`` for the life of the
        # process — and since search re-lists only when the cache is None, every
        # later recall raised "no search-like tool", which `_merge_search`
        # swallows into an empty result. A transient outage became permanent,
        # silent blindness that looks exactly like "no such note".
        fresh = list(tools) if isinstance(tools, list) else []
        if fresh:
            # Adopt only a real list, and in ONE rebinding, so a concurrent
            # search sees the old list or the new one, never a half-built one.
            # Refreshing is a bonus: a server that gained tools since boot
            # starts working without a restart.
            self._tools = fresh
        # v1.408.0 review: a search tool the USER confirmed is what search
        # calls, so it is what health judges — a confirmed tool the safe pick
        # cannot use (a "term" parameter) read red on the listing and stopped
        # the profile Check at "could not be reached".
        confirmed = str(((self.roles or {}).get("search") or {}).get("tool") or "")
        if confirmed and any(isinstance(t, dict) and t.get("name") == confirmed for t in fresh):
            return {"available": True, "detail": "", "path": path, "tool": confirmed}
        tool = self._pick_search(tools=fresh)
        if tool is None:
            names = ", ".join(str(t.get("name", "?")) for t in fresh[:5]) or "none"
            return {
                "available": False,
                "path": path,
                "detail": (
                    f"connects, but exposes no search-like tool (tools: {names}) — "
                    "memory recall cannot reach this base; check it is the right "
                    "server, then re-add this base on the Memory page's "
                    "Long-term tab"
                ),
            }
        return {
            "available": True,
            "detail": "",
            "path": path,
            "tool": str(tool.get("name") or ""),
        }

    def _remember(self, verdict: dict[str, Any]) -> None:
        with self._health_lock:
            self._health = (time.monotonic(), dict(verdict))

    def cached_health(self) -> "dict[str, Any] | None":
        """The last verdict while it is still fresh, or None — lets a caller
        (the /ltm/sources listing) reuse a known answer without paying for a
        network probe, and skip probing entirely when its own budget is spent."""
        with self._health_lock:
            entry = self._health
        if entry is None:
            return None
        stamp, verdict = entry
        ttl = _HEALTH_UNKNOWN_TTL if verdict.get("available") is None else _HEALTH_TTL
        if (time.monotonic() - stamp) > ttl:
            return None
        return dict(verdict)

    def invalidate_health(self) -> None:
        """Drop the cached verdict — an explicit "re-check now" from the UI."""
        with self._health_lock:
            self._health = None

    def health(
        self, *, timeout: "float | None" = None, refresh: bool = False
    ) -> dict[str, Any]:
        """``{available, detail, path}`` in the v1.172.0 shape (plus ``tool``
        when it is available), CACHED and BOUNDED.

        ``available`` is True only when the server answers AND offers a
        search-like tool; False with a detail naming the fix when it does not;
        and None — never False — when the probe outran its deadline.

        Blocking work happens on a throwaway daemon thread that is ABANDONED on
        timeout: a hung MCP handshake has no cancel, and joining it would move
        the hang into whatever called us. Callers on the event loop must still
        hop to a thread (``asyncio.to_thread``); FastAPI's sync routes already
        run in the threadpool.

        Concurrent callers SHARE one probe: the second one waits for the first
        one's answer instead of inventing an unknown. Two consumers of
        ``/ltm/sources`` mount together on /memory, so "an earlier check is
        running" used to be a coin flip that painted a healthy base grey — and
        the card loads once, so the grey stuck.
        """
        local_only_now = self._local_only_active()
        if not refresh and not local_only_now:
            cached = self.cached_health()
            if cached is not None:
                return cached
        budget = _HEALTH_TIMEOUT if timeout is None else max(0.05, float(timeout))
        if local_only_now:
            # Do not ride along with a non-Local-only probe or overwrite normal health cache.
            box_lo: dict[str, dict[str, Any]] = {}
            ctx_lo = contextvars.copy_context()

            def _run_lo() -> None:
                box_lo["verdict"] = self._probe()

            worker_lo = threading.Thread(
                target=ctx_lo.run,
                args=(_run_lo,),
                name=f"ltm-health-{self.name}",
                daemon=True,
            )
            worker_lo.start()
            worker_lo.join(budget)
            verdict_lo = box_lo.get("verdict")
            if verdict_lo is None:
                return self._unknown(
                    f"could not check in time (waited {budget:g}s): the server may "
                    "be slow or unreachable, so its availability is unknown"
                )
            return verdict_lo
        with self._health_lock:
            if self._probing:
                # An earlier probe on this same server is still running. Ride
                # ALONG with it rather than piling on a second thread — and
                # rather than answering "unknown" while an answer is seconds
                # away. Note the ordering below: a refresh has NOT dropped the
                # cache at this point, so pressing Re-check during a hang can
                # never turn a known-good verdict grey.
                waiter, box = self._probe_done, self._probe_box
                joined = True
            else:
                if refresh:
                    # Only now, owning the probe, is the old verdict dropped
                    # (inlined: invalidate_health() takes this same lock).
                    self._health = None
                self._probing = True
                waiter = self._probe_done = threading.Event()
                box = self._probe_box = {}
                joined = False

        if joined:
            verdict = None
            if waiter is not None and waiter.wait(budget):
                verdict = box.get("verdict")
            if verdict is not None:
                # A real, fresh answer: cache it here too. The caller that
                # STARTED it may already have given up and stored an unknown.
                self._remember(verdict)
                return dict(verdict)
            # Still no answer. A cached verdict — the one a Re-check was asking
            # about — is more honest than a bare unknown.
            cached = self.cached_health()
            if cached is not None:
                return cached
            return self._unknown(
                "a check of this base is still running (the server has not "
                "answered yet) — its availability is unknown for now"
            )

        def run() -> None:
            try:
                box["verdict"] = self._probe()
            finally:
                with self._health_lock:
                    self._probing = False
                if waiter is not None:
                    waiter.set()  # after the box is filled, never before

        ctx = contextvars.copy_context()
        worker = threading.Thread(
            target=ctx.run, args=(run,), name=f"ltm-health-{self.name}", daemon=True
        )
        worker.start()
        worker.join(budget)
        verdict = box.get("verdict")
        if verdict is None:
            # Do NOT report False here: an unanswered check is not a broken base.
            verdict = self._unknown(
                f"could not check in time (waited {budget:g}s) — the server may "
                "be slow or unreachable, so its availability is unknown"
            )
        self._remember(verdict)
        return verdict

    # -- the LTMConnector contract ------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        client = self._connect()
        if self.roles and self.roles.get("search"):
            res = self._call_role("search", {"query": query})
            return _hits_from_res(res, self.name, k)
        tool = self._pick_search()
        if tool is None:
            try:
                self._relist(self._build_client())
            except Exception:  # noqa: BLE001 — the refusal below is the report
                pass
            tool = self._pick_search()
        if tool is None:
            # NOTHING is called. The plain reason reaches a named-source search
            # as the error and becomes "no results" in a merged one.
            raise RuntimeError(
                f"{self.name}: the MCP server exposes no search-like tool that is "
                "safe to send a query to (tools that write, replace, delete or run "
                "commands are never used for search), so nothing was searched"
            )
        keys = self._schema_keys(tool)
        args = {str(_string_query_key(tool)): query}
        for lk in _LIMIT_KEYS:
            if lk in keys:
                args[lk] = k
                break
        res = _resolve_maybe_async(client.call_tool(str(tool.get("name")), args))
        text = _content_text(res)
        if (res or {}).get("isError"):
            raise RuntimeError(f"{self.name}: {text[:300] or 'search failed'}")
        return _hits_from_res(res, self.name, k)

    def list_items(self, limit: int = 60) -> list[dict[str, Any]]:
        """OPTIONAL enumeration for the Memory list/graph views: when the
        server exposes a list-ish tool (list_notes / get_recent / browse…),
        return up to *limit* items in the uniform hit shape. Raises when the
        server has no such tool — the graph then honestly omits this source
        (exactly like Notion/RAG endpoints), rather than showing a fake
        sample. Search/append are unaffected either way."""
        client = self._connect()
        tool = self._pick_or_refresh(_LIST_RX, exclude=_SEARCH_RX)
        if tool is None:
            raise RuntimeError(
                f"{self.name}: the MCP server exposes no list/browse-style tool"
            )
        keys = self._schema_keys(tool)
        args: dict[str, Any] = {}
        for lk in _LIMIT_KEYS:
            if lk in keys:
                args[lk] = limit
                break
        res = _resolve_maybe_async(client.call_tool(str(tool.get("name")), args))
        text = _content_text(res)
        if (res or {}).get("isError"):
            raise RuntimeError(f"{self.name}: {text[:300] or 'list failed'}")
        return _hits_from_res(res, self.name, limit)

    def append(self, title: str, content: str) -> str:
        safe_title = _mask_ltm_text(str(title or ""))
        safe_content = _mask_ltm_text(str(content or ""))
        client = self._connect()
        if self.roles and self.roles.get("create"):
            res = self._call_role("create", {"title": safe_title, "content": safe_content})
            return _created_ref(res) or safe_title
        tool = self._pick_or_refresh(_APPEND_RX, exclude=_SEARCH_RX)
        if tool is None:
            raise RuntimeError(
                f"{self.name}: read-only — the MCP server exposes no "
                "append/create-style tool"
            )
        keys = self._schema_keys(tool)
        args = self._map_arg(keys, _TITLE_KEYS, safe_title)
        content_key = next(
            (c for c in _CONTENT_KEYS if c in keys and c not in args), None
        )
        if content_key is not None:
            args[content_key] = safe_content
        elif len(keys) >= 2:
            spare = next((k2 for k2 in keys if k2 not in args), None)
            if spare:
                args[spare] = safe_content
        else:
            # Single-argument tool: fold title + content into one payload.
            only = next(iter(args))
            args[only] = f"{safe_title}\n\n{safe_content}"
        res = _resolve_maybe_async(client.call_tool(str(tool.get("name")), args))
        text = _content_text(res)
        if (res or {}).get("isError"):
            raise RuntimeError(f"{self.name}: {text[:300] or 'append failed'}")
        return text.strip()[:200] or safe_title

    # -- note operations (v1.406.0, Brain Profiles) -------------------------
    # Picked from the server's OWN tool list by the words in each tool's
    # name, never by description alone: a read must never be a tool with a
    # write-like word, an update must name add/append/update, and a change
    # must name its own verb (archive_page for archive). A server without
    # such a tool raises NoteOpUnsupported and nothing is called.
    def _pick_op(self, verbs: "tuple[str, ...]", *, refuse: "frozenset[str]" = frozenset()) -> "dict[str, Any] | None":
        self._connect()
        for attempt in (0, 1):
            # v1.406.0 review: ranked by the VERB's own order (``append``
            # before ``update`` — an update tool may REPLACE the page; ``read``
            # before ``get`` — ``get_index`` is not one note), then by whether
            # the name says it works on a note (``delete_page`` before
            # ``delete_tag``), then by the server's order. The first cut took
            # the first tool in the server's list that had ANY of the verbs.
            best: "tuple[tuple[int, int, int], dict[str, Any]] | None" = None
            for i, t in enumerate(self._tools or []):
                if not isinstance(t, dict):
                    continue
                words = _name_words(str(t.get("name", "")))
                if words & refuse or not self._ref_key(t):
                    continue
                hit = next((n for n, v in enumerate(verbs) if v in words), None)
                if hit is None:
                    continue
                rank = (hit, 0 if words & _NOTE_NOUNS else 1, i)
                if best is None or rank < best[0]:
                    best = (rank, t)
            if best is not None:
                return best[1]
            if attempt == 0:
                try:
                    self._relist(self._build_client())
                except Exception:  # noqa: BLE001 — the caller's own error is the report
                    return None
        return None

    @staticmethod
    def _ref_key(tool: dict[str, Any]) -> "str | None":
        keys = McpBrainConnector._schema_keys(tool)
        for k in ("ref", "id", "page_id", "pageId", "note_id", "path", "slug", "url", "uri", "title", "name"):
            if k in keys:
                return k
        return None

    def _call_op(self, tool: dict[str, Any], args: dict[str, Any], what: str) -> str:
        client = self._connect()
        res = _resolve_maybe_async(client.call_tool(str(tool.get("name")), args))
        text = _content_text(res)
        if (res or {}).get("isError"):
            raise RuntimeError(f"{self.name}: {text[:300] or what + ' failed'}")
        return text

    def read(self, ref: str) -> str:
        from .base import NoteOpUnsupported

        if self.roles and self.roles.get("read"):
            return note_text(self._call_role("read", {"ref": ref}))
        tool = self._pick_op(("read", "get", "fetch", "open", "view"), refuse=_WRITE_WORDS)
        if tool is None:
            raise NoteOpUnsupported(f"{self.name}: the MCP server has no tool that reads one note")
        client = self._connect()
        res = _resolve_maybe_async(client.call_tool(str(tool.get("name")), {str(self._ref_key(tool)): ref}))
        if (res or {}).get("isError"):
            raise RuntimeError(f"{self.name}: {_content_text(res)[:300] or 'read failed'}")
        return note_text(res)

    def update(self, ref: str, content: str, title: str = "") -> str:
        """v1.408.0: only a tool the USER confirmed adds to a note — a name is
        a hint, and a wrong guess writes the text into the wrong field (the
        user's wiki: ``update_page``'s ``note`` is a log comment)."""
        from .base import NoteOpUnsupported

        if not (self.roles and self.roles.get("append")):
            raise NoteOpUnsupported(self.setup_sentence("append"))
        safe_content = _mask_ltm_text(str(content or ""))
        safe_title = _mask_ltm_text(str(title or ""))
        self._call_role("append", {"ref": ref, "content": safe_content, "title": safe_title})
        return ref

    def change(self, action: str, ref: str, to: str = "") -> str:
        """v1.408.0: only a tool the USER confirmed for that action."""
        from .base import CHANGE_ACTIONS, NoteOpUnsupported

        action = str(action or "").strip().lower()
        if action not in CHANGE_ACTIONS:
            raise NoteOpUnsupported(f"{self.name}: unknown change {action!r}")
        if not (self.roles and self.roles.get(action)):
            raise NoteOpUnsupported(self.setup_sentence(action))
        safe_to = _mask_ltm_text(str(to or ""))
        self._call_role(action, {"ref": ref, "to": safe_to})
        return ref

    # -- confirmed roles (v1.408.0, ``mcp_roles``) ----------------------------
    def tool_list(self, *, timeout: float = 20.0) -> list[dict[str, Any]]:
        """The server's CURRENT tools — what Set up tools shows and the PUT
        validates against. Raises when unreachable.

        v1.408.0 review: a FRESH ``tools/list`` (adopted into the cache only
        when it has tools, the ``_relist`` rule), never the list cached at the
        first connect — a tool the server gained since could not be chosen —
        and BOUNDED on a throwaway thread like :meth:`health`: a wedged stdio
        server's own request bound is two minutes, and both routes are sync."""
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                if self._tools is None:
                    self._connect()
                else:
                    self._relist(self._build_client())
                box["tools"] = list(self._tools or [])
            except BaseException as exc:  # noqa: BLE001 — handed to the caller
                box["error"] = exc

        ctx = contextvars.copy_context()
        worker = threading.Thread(
            target=ctx.run, args=(run,), name=f"ltm-tools-{self.name}", daemon=True
        )
        worker.start()
        worker.join(max(0.05, float(timeout)))
        if "error" in box:
            raise box["error"]
        if "tools" not in box:
            raise TimeoutError(f"{self.name}: the MCP server did not answer within {timeout:g} s")
        return box["tools"]

    def setup_sentence(self, role: str) -> str:
        from .mcp_roles import WORDS

        return (
            f"{self.name}: choose which of its tools to use to {WORDS.get(role, role).lower()} "
            f"(Memory › Long-term › {self.name} › Set up tools). Nothing was changed."
        )

    def setup_needed(self, op: str) -> str:
        """The sentence that says a write cannot happen until the user
        confirms a tool for it ("" = it can). ``op``: create | append |
        archive | delete | rename | move."""
        if self.roles and self.roles.get(op):
            return ""
        return self.setup_sentence(op)

    def _call_role(self, role: str, values: dict[str, str]) -> "dict[str, Any] | None":
        from .mcp_roles import build_args

        mapping = (self.roles or {})[role]
        client = self._connect()
        tool = next((t for t in self._tools or [] if isinstance(t, dict)
                     and t.get("name") == mapping.get("tool")), None)
        if tool is None:
            raise RuntimeError(
                f"{self.name}: the tool {mapping.get('tool')!r} chosen to {role} notes "
                "is not on the server any more; set up its tools again"
            )
        # v1.408.0 review: a REQUIRED setting whose value is empty (a rename
        # with no new name, "add to a note" with no heading) is refused here,
        # in words, with nothing sent — build_args leaves an empty value out,
        # and the server's own error said nothing the user could act on.
        from .base import NoteOpUnsupported
        from .mcp_roles import params

        required = {p["name"] for p in params(tool) if p["required"]}
        for param, src in (mapping.get("args") or {}).items():
            if param in required and isinstance(src, str) and not str(values.get(src) or "").strip():
                raise NoteOpUnsupported(
                    f"{self.name}: {mapping['tool']} needs a value for {param!r} "
                    f"(the note's {src}) and none was given, so nothing was sent"
                )
        args = build_args(mapping, tool, values)
        res = _resolve_maybe_async(client.call_tool(str(mapping["tool"]), args))
        if (res or {}).get("isError"):
            err = RuntimeError(f"{self.name}: {_content_text(res)[:300] or role + ' failed'}")
            # What was SENT rides along: a refusal that echoes its input must
            # not read as an outage (``brain.tools.unreachable``).
            err.sent = tuple(  # type: ignore[attr-defined]
                str(v) for v in args.values() if isinstance(v, (str, list))
            )
            raise err
        return res


def _created_ref(res: "dict[str, Any] | None") -> str:
    """The new note's reference out of a create reply: a JSON ``path``/
    ``id``/``url``/``ref`` when there is one, else the reply's first line."""
    res = res or {}
    candidates: list[Any] = [res.get("structuredContent")]
    text = _content_text(res)
    try:
        candidates.append(json.loads(text))
    except (ValueError, TypeError):
        pass
    for data in candidates:
        if isinstance(data, dict):
            for key in ("path", "id", "ref", "url", "uri", "slug"):
                if isinstance(data.get(key), str) and data[key].strip():
                    return data[key].strip()[:300]
    return text.strip().splitlines()[0][:200] if text.strip() else ""
