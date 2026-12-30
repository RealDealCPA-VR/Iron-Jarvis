"""Centralized outbound HTTP, SSRF, control-port, and bounded-read choke point.

All outbound HTTP clients and requests in Iron Jarvis flow through this module:
- Shared verifying ``ssl.SSLContext`` (:func:`ssl_context`) and dynamic lazy
  ``httpx`` factories (:func:`client`, :func:`async_client`, :func:`get`,
  :func:`post`, :func:`request`) defaulting ``trust_env=False`` (except
  :func:`async_client` whose default ``None`` preserves C7-B1 cloud proxies).
  Top-level imports are strictly stdlib-only so ``core`` has zero eager
  third-party or cross-package imports.
- Unified reserved loopback control-plane ports (:func:`reserved_control_ports`).
- SSRF, IPv6-transition (IPv4-mapped, 6to4, Teredo, IPv4-compat, SIIT, RFC 6052
  & RFC 8215 NAT64), non-canonical IPv4, and DNS-rebinding guards
  (:func:`validate_outbound_url` and IP/DNS primitives).
- Bounded sync/async response readers (:func:`read_bounded_bytes`,
  :func:`aread_bounded_bytes`, :func:`read_bounded_response`,
  :func:`aread_bounded_response`) enforcing ``Content-Length``, wire caps,
  incremental ``zlib.decompressobj`` gzip/deflate caps, stacked-encoding
  refusal, ``MockTransport`` compatibility, and total deadlines.
"""

from __future__ import annotations

import inspect
import ipaddress
import os
import re
import socket
import ssl
import threading
import time
import zlib
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

_ctx: ssl.SSLContext | None = None
_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# Shared TLS context & httpx factories (lazy, dynamically looked up)
# --------------------------------------------------------------------------- #


def ssl_context() -> ssl.SSLContext:
    """The shared verifying context, built on first use. Never rebuilt."""
    global _ctx
    if _ctx is not None:
        return _ctx
    with _lock:
        if _ctx is None:
            import httpx

            _ctx = httpx.create_ssl_context()
        return _ctx


def _is_real_httpx(target: Any) -> bool:
    return getattr(target, "__module__", "").startswith("httpx")


def is_real_httpx_client() -> bool:
    """True when ``httpx.Client`` is the real httpx class (not a test stub)."""
    import httpx

    real_cls = getattr(getattr(httpx, "_client", None), "Client", None)
    return (real_cls is None or httpx.Client is real_cls) and _is_real_httpx(httpx.Client)


def is_real_httpx_async_client() -> bool:
    """True when ``httpx.AsyncClient`` (and its ``__init__``) are real httpx."""
    import httpx

    real_cls = getattr(getattr(httpx, "_client", None), "AsyncClient", None)
    if (real_cls is not None and httpx.AsyncClient is not real_cls) or not _is_real_httpx(httpx.AsyncClient):
        return False
    return str(getattr(httpx.AsyncClient.__init__, "__module__", "") or "") in ("httpx._client", "httpx")


def is_mock_transport_or_double(client_obj: Any) -> bool:
    """True only for offline ``httpx.MockTransport`` or non-httpx test doubles."""
    try:
        import httpx

        if isinstance(getattr(client_obj, "_transport", None), httpx.MockTransport):
            return True
        cmod = getattr(httpx, "_client", None)
        real_types = tuple(t for t in (getattr(cmod, "Client", None), getattr(cmod, "AsyncClient", None)) if t)
        return bool(real_types) and not isinstance(client_obj, real_types)
    except Exception:  # noqa: BLE001
        return False


def _with_context(kw: dict[str, Any], *, trust_env: bool | None = False) -> dict[str, Any]:
    if "verify" not in kw:
        kw["verify"] = ssl_context()
    if trust_env is not None and "trust_env" not in kw:
        kw["trust_env"] = bool(trust_env)
    return kw


_OPTIONAL_DOUBLE_KWARGS = ("verify", "trust_env", "follow_redirects")


def _call_httpx(target: Any, args: tuple[Any, ...], kw: dict[str, Any], *, trust_env: bool | None = False) -> Any:
    """Invoke an ``httpx`` factory/function with shared TLS context and safe
    defaults, falling back ONLY for non-httpx test doubles omitting optional kwargs."""
    call_kw = _with_context(dict(kw), trust_env=trust_env)
    try:
        return target(*args, **call_kw)
    except TypeError as exc:
        if _is_real_httpx(target) or not any(k in call_kw for k in _OPTIONAL_DOUBLE_KWARGS):
            raise
        try:
            params = inspect.signature(target).parameters
        except (TypeError, ValueError):
            params = None
        if params is None:
            fallback = {k: v for k, v in call_kw.items() if k not in _OPTIONAL_DOUBLE_KWARGS}
            return target(*args, **fallback)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            # Forwarding **kw test doubles (e.g. wrappers around Starlette TestClient.request)
            # may reject injected optional kwargs on the inner call; strip ONLY optional kwargs
            # explicitly named as unexpected keyword arguments while still re-raising real bugs.
            fallback = dict(call_kw)
            cur_exc: TypeError = exc
            while True:
                msg = str(cur_exc)
                rejected = next(
                    (
                        k
                        for k in _OPTIONAL_DOUBLE_KWARGS
                        if k in fallback and f"unexpected keyword argument '{k}'" in msg
                    ),
                    None,
                )
                if rejected is None:
                    raise cur_exc
                fallback.pop(rejected)
                try:
                    return target(*args, **fallback)
                except TypeError as next_exc:
                    cur_exc = next_exc
        filtered = {k: v for k, v in call_kw.items() if k not in _OPTIONAL_DOUBLE_KWARGS or k in params}
        if filtered == call_kw:
            raise
        return target(*args, **filtered)


def client(*, trust_env: bool | None = False, **kw: Any) -> Any:
    """``httpx.Client(**kw)`` on the shared TLS context (``trust_env=False`` by default)."""
    import httpx

    return _call_httpx(httpx.Client, (), kw, trust_env=trust_env)


def async_client(*, trust_env: bool | None = None, **kw: Any) -> Any:
    """``httpx.AsyncClient(**kw)`` on the shared TLS context (``trust_env=None`` by default for C7-B1)."""
    import httpx

    return _call_httpx(httpx.AsyncClient, (), kw, trust_env=trust_env)


def get(url: str, *, trust_env: bool | None = False, **kw: Any) -> Any:
    """``httpx.get`` on the shared TLS context (``trust_env=False`` by default)."""
    import httpx

    return _call_httpx(httpx.get, (url,), kw, trust_env=trust_env)


def post(url: str, *, trust_env: bool | None = False, **kw: Any) -> Any:
    """``httpx.post`` on the shared TLS context (``trust_env=False`` by default)."""
    import httpx

    return _call_httpx(httpx.post, (url,), kw, trust_env=trust_env)


def request(method: str, url: str, *, trust_env: bool | None = False, **kw: Any) -> Any:
    """``httpx.request`` on the shared TLS context (``trust_env=False`` by default)."""
    import httpx

    return _call_httpx(httpx.request, (method, url), kw, trust_env=trust_env)


# --------------------------------------------------------------------------- #
# Reserved Iron Jarvis loopback control-plane ports
# --------------------------------------------------------------------------- #

CONTROL_PORTS: frozenset[int] = frozenset({8787, 8788, 8765})

CONTROL_PORT_ENV_VARS: tuple[str, ...] = (
    "IRONJARVIS_PORT",
    "IRONJARVIS_DAEMON_PORT",
    "IJ_DAEMON_PORT",
    "IRONJARVIS_DASHBOARD_PORT",
    "IJ_DASHBOARD_PORT",
    "IRON_PROXY_PORT",
    "IRONJARVIS_PROXY_PORT",
)


def reserved_control_ports(
    *, extra_ports: Iterable[int] = (), extra_env_vars: Iterable[str] = ()
) -> frozenset[int]:
    """Return Iron Jarvis's reserved loopback control-plane ports plus env overrides."""
    ports = set(CONTROL_PORTS)
    for p in extra_ports:
        if isinstance(p, int) and not isinstance(p, bool) and 1 <= p <= 65535:
            ports.add(p)
    for var in (*CONTROL_PORT_ENV_VARS, *extra_env_vars):
        raw = str(os.environ.get(var, "") or "").strip()
        if raw.isdigit() and 1 <= int(raw) <= 65535:
            ports.add(int(raw))
    return frozenset(ports)


# --------------------------------------------------------------------------- #
# IP / hostname / SSRF / DNS-guard primitives
# --------------------------------------------------------------------------- #

METADATA_HOSTNAMES: frozenset[str] = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "metadata.local",
    "metadata.internal",
    "instance-data",
    "instance-data.local",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})

ALWAYS_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".metadata.google.internal",
    ".metadata.goog",
    ".metadata.azure.internal",
    ".ipv6-literal.net",
)

LOOPBACK_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})

INTERNAL_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".lan",
    ".internal",
    ".home.arpa",
    ".home",
)

IMDS_V6 = ipaddress.IPv6Address("fd00:ec2::254")
ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
ECS_IMDS_V4 = ipaddress.IPv4Address("169.254.170.2")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")
CGNAT_NET_V4 = ipaddress.IPv4Network("100.64.0.0/10")

_HEX_PART_RX = re.compile(r"0[xX][0-9a-fA-F]+")
_IPV4_PART_RX = re.compile(r"0[xX][0-9a-fA-F]+|[0-9]+")


def is_noncanonical_ipv4(host: str) -> bool:
    """True for hex, octal, integer, or shorthand IPv4 spellings."""
    h = (host or "").strip().rstrip(".")
    if not h or ":" in h or not h.isascii():
        return False
    parts = h.split(".")
    if not (1 <= len(parts) <= 4) or not all(p and (_HEX_PART_RX.fullmatch(p) or p.isdigit()) for p in parts):
        return False
    if len(parts) != 4:
        return True
    return any(p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts)


def parse_lenient_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Parse 1-to-4-part BSD ``inet_aton`` / WHATWG IPv4 spellings (decimal, hex, octal)."""
    h = (host or "").strip().rstrip(".")
    if not h or ":" in h or not h.isascii():
        return None
    parts = h.split(".")
    if not (1 <= len(parts) <= 4):
        return None
    vals: list[int] = []
    for part in parts:
        if not part or not _IPV4_PART_RX.fullmatch(part):
            return None
        low = part.lower()
        try:
            if low.startswith("0x"):
                v = int(low, 16)
            elif len(low) > 1 and low.startswith("0"):
                if any(ch not in "01234567" for ch in low):
                    return None
                v = int(low, 8)
            else:
                v = int(low, 10)
        except ValueError:
            return None
        vals.append(v)
    last_bits = 8 * (5 - len(vals))
    if any(not (0 <= v <= 0xFF) for v in vals[:-1]) or not (0 <= vals[-1] < (1 << last_bits)):
        return None
    acc = 0
    for v in vals[:-1]:
        acc = (acc << 8) | v
    try:
        return ipaddress.IPv4Address((acc << last_bits) | vals[-1])
    except (ValueError, ipaddress.AddressValueError):
        return None


def ip_candidates(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return *ip* plus embedded IPv4 from IPv4-mapped, 6to4, Teredo,
    IPv4-compat (excl. ``::``/``::1``), SIIT, and RFC 6052/8215 NAT64."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if (
            (ip in _IPV4_COMPAT_NET and ip not in (_UNSPEC_V6, _LOOPBACK_V6))
            or ip in _SIIT_NET
            or ip in _NAT64_WK_NET
            or ip in NAT64_LOCAL_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return candidates


def is_loopback_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for IPv4/IPv6 loopback and any IPv6-transition embedding of loopback."""
    return any(cand.is_loopback for cand in ip_candidates(ip))


def is_loopback_host(host: str) -> bool:
    """True for loopback hostnames or literal loopback IP addresses."""
    h = (host or "").strip().strip("[]").rstrip(".").lower()
    if not h:
        return False
    if h in LOOPBACK_HOSTNAMES or h.endswith(".localhost"):
        return True
    try:
        return is_loopback_ip(ipaddress.ip_address(h.split("%", 1)[0] if ":" in h else h))
    except ValueError:
        return False


def is_always_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for addresses blocked even under ``policy='allow_private'``:
    IMDS, link-local, ``0.0.0.0/8``, unspecified, multicast, non-loopback
    reserved, RFC 8215 NAT64, and IPv6-transition embeddings thereof."""
    for cand in ip_candidates(ip):
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or (cand.is_reserved and not cand.is_loopback)
            or (isinstance(cand, ipaddress.IPv6Address) and cand in NAT64_LOCAL_NET)
            or cand in (IMDS_V6, ALIBABA_IMDS_V4, ECS_IMDS_V4)
            or (isinstance(cand, ipaddress.IPv4Address) and cand in THIS_NET_V4)
        ):
            return True
    return False


def is_always_blocked_hostname(host: str) -> bool:
    """True for cloud metadata hosts, ``*.ipv6-literal.net``, or non-canonical IPv4."""
    h = (host or "").strip().strip("[]").rstrip(".").lower()
    if not h:
        return True
    if h in METADATA_HOSTNAMES or h == "ipv6-literal.net" or h.endswith(ALWAYS_BLOCKED_HOST_SUFFIXES):
        return True
    return is_noncanonical_ipv4(h)


def is_private_or_reserved_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for any non-globally-routable IP (always-blocked, RFC1918, ULA,
    loopback, CGNAT/Tailscale, reserved, or IPv6-transition embeddings)."""
    if is_always_blocked_ip(ip):
        return True
    return any(
        not c.is_global
        or c.is_private
        or c.is_loopback
        or c.is_link_local
        or c.is_reserved
        or c.is_multicast
        or c.is_unspecified
        or (isinstance(c, ipaddress.IPv4Address) and c in CGNAT_NET_V4)
        for c in ip_candidates(ip)
    )


def dns_guard_active() -> bool:
    """True when pytest's ``no_network`` DNS guard is installed on ``socket.getaddrinfo``."""
    fn = socket.getaddrinfo
    mod = str(getattr(fn, "__module__", "") or "")
    name = str(getattr(fn, "__name__", "") or "")
    return (
        mod.endswith(".no_network")
        or mod == "no_network"
        or (name == "loopback_only" and (mod.startswith("tests.") or mod.startswith("test_")))
    )


def dns_is_custom_stub() -> bool:
    """True when ``socket.getaddrinfo`` is monkeypatched with a custom test stub."""
    mod = str(getattr(socket.getaddrinfo, "__module__", "") or "")
    return mod not in ("socket", "_socket") and not dns_guard_active()


def should_resolve_dns(*, owns_http: bool = True, is_async: bool = False) -> bool:
    """True when DNS validation should run (production or custom DNS stub)."""
    if dns_is_custom_stub():
        return True
    if not owns_http or dns_guard_active():
        return False
    if is_async:
        if not is_real_httpx_async_client():
            return False
        fn_mod = str(getattr(async_client, "__module__", "") or "")
    else:
        if not is_real_httpx_client():
            return False
        fn_mod = str(getattr(client, "__module__", "") or "")
    return fn_mod.endswith(".http") or fn_mod == "http"


def validate_outbound_url(
    url: str,
    *,
    policy: str = "public",
    block_control_ports: bool = True,
    resolve_dns: bool = True,
    allowed_schemes: tuple[str, ...] = ("http", "https"),
    allow_userinfo: bool = False,
    allow_query_or_fragment: bool = True,
    control_ports: frozenset[int] | None = None,
    resolver: Callable[[str], Iterable[str]] | None = None,
    fail_closed_dns: bool | None = None,
    respect_dns_guard: bool | None = None,
) -> list[str]:
    """Validate an outbound URL against SSRF, IMDS, IPv6-transition embeddings,
    non-canonical IPv4, reserved control ports, and DNS rebinding.

    ``policy`` is ``"public"``, ``"loopback_ok"``, or ``"allow_private"``.
    Returns a deduplicated list of validated IP strings (``[]`` if DNS was
    skipped). Raises :class:`ValueError` on any refusal.
    """
    if policy not in ("public", "allow_private", "loopback_ok"):
        raise ValueError(f"unknown outbound URL policy: {policy!r}")
    if not isinstance(url, str):
        raise ValueError("outbound url must be a string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("outbound url contains invalid characters")
    raw = url.strip()
    if not raw or "\\" in raw or any(ch.isspace() for ch in raw):
        raise ValueError("outbound url contains invalid characters")

    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError as exc:
        raise ValueError(f"invalid outbound url host or port: {exc}") from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in allowed_schemes:
        raise ValueError(f"unsupported outbound url scheme: {scheme or '(none)'!r}")
    if not allow_userinfo and (parts.username is not None or parts.password is not None or "@" in (parts.netloc or "")):
        raise ValueError("outbound url must not contain embedded credentials")
    if not allow_query_or_fragment and (parts.query or parts.fragment or "?" in raw or "#" in raw):
        raise ValueError("outbound url must not contain query or fragment")
    if not host:
        raise ValueError("outbound url has no host")

    h_norm = host.strip().rstrip(".").lower()
    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    ports = (
        (control_ports if control_ports is not None else reserved_control_ports())
        if block_control_ports
        else frozenset()
    )

    if is_always_blocked_hostname(h_norm):
        raise ValueError(f"outbound url host ({host}) is a blocked non-public metadata or non-canonical host")

    def _check_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
        if is_always_blocked_ip(ip):
            raise ValueError(f"outbound url resolves to a blocked non-public metadata or link-local address ({ip})")
        if block_control_ports and is_loopback_ip(ip) and eff_port in ports:
            raise ValueError(f"outbound url targets a reserved local control port ({eff_port})")
        if policy == "public" and is_private_or_reserved_ip(ip):
            raise ValueError(f"outbound url resolves to a non-public address ({ip})")
        if policy == "loopback_ok" and not is_loopback_ip(ip) and is_private_or_reserved_ip(ip):
            raise ValueError(f"outbound url resolves to a non-public address ({ip})")

    # Literal IP addresses: checked directly with zero DNS queries.
    try:
        literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(
            h_norm.split("%", 1)[0] if ":" in h_norm else h_norm
        )
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        _check_ip(literal_ip)
        return [str(literal_ip)]

    # Loopback hostnames: checked without consulting DNS.
    if h_norm in LOOPBACK_HOSTNAMES or h_norm.endswith(".localhost"):
        if block_control_ports and eff_port in ports:
            raise ValueError(f"outbound url targets a reserved local control port ({eff_port})")
        if policy == "public":
            raise ValueError(f"outbound url host ({host}) is a non-public loopback host")
        return ["127.0.0.1"]

    if policy in ("public", "loopback_ok") and h_norm.endswith(INTERNAL_HOST_SUFFIXES):
        raise ValueError(f"outbound url host ({host}) is a non-public internal host")
    if not resolve_dns:
        return []

    eff_guard = (policy == "allow_private") if respect_dns_guard is None else respect_dns_guard
    if resolver is None and eff_guard and dns_guard_active():
        return []
    eff_fail_closed = (policy != "allow_private") if fail_closed_dns is None else fail_closed_dns

    try:
        if resolver is not None:
            raw_addrs = list(resolver(h_norm))
        else:
            raw_addrs = [str(info[4][0]) for info in socket.getaddrinfo(host, port or None, proto=socket.IPPROTO_TCP)]
    except OSError as exc:
        if resolver is None and dns_guard_active() and not isinstance(exc, socket.gaierror):
            raise
        if eff_fail_closed:
            raise ValueError("outbound url host could not be resolved") from exc
        return []
    except ValueError as exc:
        raise ValueError(f"invalid outbound url: {exc}") from exc

    if not raw_addrs:
        if eff_fail_closed:
            raise ValueError("outbound url host could not be resolved")
        return []

    validated: list[str] = []
    seen: set[str] = set()
    for raw_addr in raw_addrs:
        clean_ip = str(raw_addr).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(clean_ip)
        except ValueError as exc:
            raise ValueError(f"outbound url host resolved to a non-ip address: {clean_ip!r}") from exc
        _check_ip(ip)
        ip_str = str(ip)
        if ip_str not in seen:
            seen.add(ip_str)
            validated.append(ip_str)
    return validated


# --------------------------------------------------------------------------- #
# Bounded HTTP response reading (wire + incremental zlib bomb cap + deadline)
# --------------------------------------------------------------------------- #


def header_value(headers: Any, name: str) -> str:
    """Case-insensitive header lookup across httpx.Headers and plain dicts."""
    if not headers:
        return ""
    low = name.lower()
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is None:
            val = headers.get(low)
        if val is not None:
            return str(val)
    try:
        for k, v in (headers.items() if hasattr(headers, "items") else dict(headers).items()):
            if str(k).lower() == low:
                return str(v)
    except Exception:  # noqa: BLE001
        pass
    return ""


def bounded_accept_encoding_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Copy *headers* and default ``Accept-Encoding: gzip, deflate`` if unset."""
    merged = dict(headers or {})
    if not any(str(k).lower() == "accept-encoding" for k in merged):
        merged["Accept-Encoding"] = "gzip, deflate"
    return merged


def _parse_encodings(headers: Any) -> tuple[str, list[str]]:
    ce_raw = header_value(headers, "content-encoding").strip().lower()
    return ce_raw, [p.strip() for p in ce_raw.split(",") if p.strip() and p.strip() != "identity"]


class _BoundedZlibDecoder:
    """Incremental gzip/deflate decoder capping both wire and expanded bytes."""

    __slots__ = (
        "max_bytes", "wire_cap", "truncate", "stop_at_limit", "is_gzip", "decomp",
        "raw_fallback_tried", "raw_total", "body", "truncated", "stopped",
        "_too_large", "_decode_err",
    )

    def __init__(
        self,
        encoding: str,
        max_bytes: int,
        *,
        truncate: bool,
        stop_at_limit: bool = False,
        too_large: Callable[[], BaseException],
        decode_err: Callable[[Exception], BaseException],
    ) -> None:
        self.max_bytes = max_bytes
        self.wire_cap = (max_bytes + max(256, max_bytes // 8)) if truncate else max_bytes
        self.truncate = truncate
        self.stop_at_limit = stop_at_limit
        self.is_gzip = encoding in ("gzip", "x-gzip")
        self.decomp = zlib.decompressobj((16 + zlib.MAX_WBITS) if self.is_gzip else zlib.MAX_WBITS)
        self.raw_fallback_tried = False
        self.raw_total = 0
        self.body = bytearray()
        self.truncated = False
        self.stopped = False
        self._too_large = too_large
        self._decode_err = decode_err

    def _decompress_chunk(self, pending: bytes, max_len: int) -> bytes | None:
        try:
            return self.decomp.decompress(pending, max_len)
        except zlib.error as exc:
            err: Exception = exc
            if not self.is_gzip and not self.raw_fallback_tried and not self.body:
                self.raw_fallback_tried = True
                self.decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                try:
                    return self.decomp.decompress(pending, max_len)
                except zlib.error as exc2:
                    err = exc2
            if self.truncate:
                self.stopped = True
                return None
            raise self._decode_err(err) from err

    def feed(self, chunk: bytes) -> bool:
        """Feed one raw wire chunk. Returns False when caller should stop early."""
        if not chunk or self.stopped:
            return not self.stopped
        self.raw_total += len(chunk)
        if not self.truncate and self.raw_total > self.max_bytes:
            raise self._too_large()
        pending = chunk
        while pending:
            remaining = self.max_bytes - len(self.body)
            if remaining <= 0:
                if not self.truncate:
                    raise self._too_large()
                # Probe with max_len=1 so a gzip trailer (0 output bytes) ends cleanly
                # with truncated=False while any extra decompressed byte sets truncated=True.
                probe = self._decompress_chunk(pending, 1)
                if probe is None:
                    return False
                if probe or self.decomp.unconsumed_tail:
                    self.truncated = self.stopped = True
                    return False
                if self.is_gzip and self.decomp.eof and self.decomp.unused_data:
                    pending = self.decomp.unused_data
                    self.decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                else:
                    pending = b""
                continue
            out = self._decompress_chunk(pending, remaining + 1)
            if out is None:
                return False
            if self.truncate:
                if len(out) > remaining:
                    self.body.extend(out[:remaining])
                    self.truncated = self.stopped = True
                    return False
                if out:
                    self.body.extend(out)
                if self.stop_at_limit and len(self.body) >= self.max_bytes:
                    if self.decomp.unconsumed_tail:
                        self.truncated = True
                    self.stopped = True
                    return False
                if self.decomp.unconsumed_tail:
                    pending = self.decomp.unconsumed_tail
                    continue
            else:
                if len(self.body) + len(out) > self.max_bytes or self.decomp.unconsumed_tail:
                    raise self._too_large()
                self.body.extend(out)
            if self.is_gzip and self.decomp.eof and self.decomp.unused_data:
                pending = self.decomp.unused_data
                self.decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            else:
                pending = b""
        if self.truncate and self.raw_total > self.wire_cap:
            if not self.decomp.eof:
                self.truncated = True
            self.stopped = True
            return False
        return True

    def finish(self) -> bytes:
        if not self.stopped:
            remaining = self.max_bytes - len(self.body)
            if self.truncate:
                try:
                    tail = self.decomp.flush(max(1, remaining + 1))
                except zlib.error:
                    tail = b""
                if len(tail) > remaining:
                    if remaining > 0:
                        self.body.extend(tail[:remaining])
                    self.truncated = True
                elif tail:
                    self.body.extend(tail)
            else:
                try:
                    tail = self.decomp.flush(max(1, remaining + 1))
                except zlib.error as exc:
                    raise self._decode_err(exc) from exc
                if len(self.body) + len(tail) > self.max_bytes:
                    raise self._too_large()
                self.body.extend(tail)
        return bytes(self.body[: self.max_bytes] if self.truncate else self.body)


def _safe_request(resp: Any) -> Any:
    """Return ``resp.request`` or ``None`` (``httpx.Response.request`` raises ``RuntimeError`` when unset)."""
    try:
        return getattr(resp, "request", None)
    except RuntimeError:
        return None


def _build_bounded_response(resp: Any, body: bytes, decoded_here: bool, truncated: bool) -> Any:
    import httpx

    hdrs = getattr(resp, "headers", None) or {}
    if decoded_here:
        raw_items = hdrs.multi_items() if hasattr(hdrs, "multi_items") else dict(hdrs).items()
        out_headers: Any = [(k, v) for k, v in raw_items if str(k).lower() not in ("content-encoding", "content-length")]
    else:
        out_headers = hdrs
    out = httpx.Response(int(getattr(resp, "status_code", 200)), headers=out_headers, content=body, request=_safe_request(resp))
    out._ij_truncated = truncated  # type: ignore[attr-defined]
    return out


def _bound_blob(
    raw_content: Any, max_bytes: int, *, truncate: bool, too_large: Callable[[], BaseException]
) -> tuple[bytes, bool, bool]:
    if not isinstance(raw_content, (bytes, bytearray)):
        return b"", False, False
    if len(raw_content) > max_bytes:
        if truncate:
            return bytes(raw_content[:max_bytes]), False, True
        raise too_large()
    return bytes(raw_content), False, False


def _prepare_bounded_read(
    resp: Any, max_bytes: int, *, overflow_message: str | None, truncate: bool
) -> tuple[Any, list[str], tuple[bytes, bool, bool] | None]:
    """Validate Content-Length, Content-Encoding, and pre-consumed stream state."""
    import httpx

    hdrs = getattr(resp, "headers", None) or {}
    req = _safe_request(resp)
    too_large = lambda: httpx.ReadError(overflow_message or f"response exceeded {max_bytes} bytes", request=req)  # noqa: E731

    declared = header_value(hdrs, "content-length").strip()
    if not truncate and declared.isdigit() and int(declared) > max_bytes:
        raise too_large()

    ce_raw, encodings = _parse_encodings(hdrs)
    if encodings and not (len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate")):
        if truncate:
            return req, encodings, (b"", False, False)
        raise httpx.ReadError(f"unsupported or stacked Content-Encoding: {ce_raw}", request=req)

    if getattr(resp, "is_stream_consumed", False):
        cached = getattr(resp, "_content", None)
        if not isinstance(cached, (bytes, bytearray)):
            cached = getattr(resp, "content", None)
        if isinstance(cached, (bytes, bytearray)):
            body, _, trunc = _bound_blob(cached, max_bytes, truncate=truncate, too_large=too_large)
            return req, encodings, (body, bool(encodings), trunc)

    return req, encodings, None


def _bounded_guards(
    req: Any, max_bytes: int, deadline: float | None, timeout_message: str | None, overflow_message: str | None
) -> tuple[Callable[[], Any], Callable[[], None]]:
    import httpx

    def _too_large() -> Any:
        return httpx.ReadError(overflow_message or f"response exceeded {max_bytes} bytes", request=req)

    def _check_deadline() -> None:
        if deadline is not None and time.monotonic() > deadline:
            raise httpx.ReadTimeout(timeout_message or "the answer took too long", request=req)

    return _too_large, _check_deadline


def _open_chunk_iter(fn: Any, chunk_size: int) -> Any:
    try:
        return fn(chunk_size=chunk_size)
    except TypeError:
        return fn()


def _append_plain_chunk(
    body: bytearray,
    chunk: bytes,
    max_bytes: int,
    *,
    truncate: bool,
    stop_at_limit: bool = False,
    too_large: Callable[[], BaseException],
) -> tuple[bool, bool]:
    """Append *chunk* into *body*. Returns ``(should_continue, truncated)``."""
    if chunk:
        if len(body) + len(chunk) > max_bytes:
            if truncate:
                need = max_bytes - len(body)
                if need > 0:
                    body.extend(chunk[:need])
                return False, True
            raise too_large()
        body.extend(chunk)
    return not (truncate and stop_at_limit and len(body) >= max_bytes), False


def read_bounded_bytes(
    resp: Any,
    max_bytes: int,
    *,
    deadline: float | None = None,
    timeout_message: str | None = None,
    overflow_message: str | None = None,
    truncate: bool = False,
    stop_at_limit: bool = False,
    chunk_size: int = 65_536,
    allow_non_streaming: bool = False,
) -> tuple[bytes, bool, bool]:
    """Read a sync HTTP response up to *max_bytes*, returning ``(body, decoded_here, truncated)``."""
    import httpx

    req, encodings, immediate = _prepare_bounded_read(
        resp, max_bytes, overflow_message=overflow_message, truncate=truncate
    )
    if immediate is not None:
        return immediate
    too_large, check_deadline = _bounded_guards(req, max_bytes, deadline, timeout_message, overflow_message)
    iter_raw, iter_bytes = getattr(resp, "iter_raw", None), getattr(resp, "iter_bytes", None)

    if not encodings:
        src_fn = iter_raw if callable(iter_raw) else iter_bytes
        if not callable(src_fn):
            if allow_non_streaming:
                return _bound_blob(getattr(resp, "content", None), max_bytes, truncate=truncate, too_large=too_large)
            raise AttributeError("response lacks streaming iterator")
        body = bytearray()
        truncated = False
        for chunk in _open_chunk_iter(src_fn, chunk_size):
            cont, trunc = _append_plain_chunk(
                body, chunk, max_bytes, truncate=truncate, stop_at_limit=stop_at_limit, too_large=too_large
            )
            if trunc:
                truncated = True
                break
            check_deadline()
            if not cont:
                break
        return bytes(body), False, truncated

    if not callable(iter_raw):
        if truncate:
            return b"", False, False
        raise httpx.ReadError("cannot safely bound compressed response without iter_raw", request=req)

    decoder = _BoundedZlibDecoder(
        encodings[0], max_bytes, truncate=truncate, stop_at_limit=stop_at_limit, too_large=too_large,
        decode_err=lambda exc: httpx.DecodingError(str(exc), request=req),
    )
    for chunk in _open_chunk_iter(iter_raw, chunk_size):
        cont = decoder.feed(chunk)
        check_deadline()
        if not cont:
            break
    return decoder.finish(), True, decoder.truncated


async def aread_bounded_bytes(
    resp: Any,
    max_bytes: int,
    *,
    deadline: float | None = None,
    timeout_message: str | None = None,
    overflow_message: str | None = None,
    truncate: bool = False,
    stop_at_limit: bool = False,
    chunk_size: int = 65_536,
    allow_non_streaming: bool = False,
) -> tuple[bytes, bool, bool]:
    """Async counterpart to :func:`read_bounded_bytes`."""
    import httpx

    req, encodings, immediate = _prepare_bounded_read(
        resp, max_bytes, overflow_message=overflow_message, truncate=truncate
    )
    if immediate is not None:
        return immediate
    too_large, check_deadline = _bounded_guards(req, max_bytes, deadline, timeout_message, overflow_message)
    aiter_raw, aiter_bytes = getattr(resp, "aiter_raw", None), getattr(resp, "aiter_bytes", None)

    if not encodings:
        src_fn = aiter_raw if callable(aiter_raw) else aiter_bytes
        if not callable(src_fn):
            if allow_non_streaming:
                aread = getattr(resp, "aread", None)
                raw = await aread() if callable(aread) else getattr(resp, "content", None)
                return _bound_blob(raw, max_bytes, truncate=truncate, too_large=too_large)
            raise AttributeError("response lacks async stream iterator")
        body = bytearray()
        truncated = False
        async for chunk in _open_chunk_iter(src_fn, chunk_size):
            cont, trunc = _append_plain_chunk(
                body, chunk, max_bytes, truncate=truncate, stop_at_limit=stop_at_limit, too_large=too_large
            )
            if trunc:
                truncated = True
                break
            check_deadline()
            if not cont:
                break
        return bytes(body), False, truncated

    if not callable(aiter_raw):
        if truncate:
            return b"", False, False
        raise httpx.ReadError("cannot safely bound compressed response without aiter_raw", request=req)

    decoder = _BoundedZlibDecoder(
        encodings[0], max_bytes, truncate=truncate, stop_at_limit=stop_at_limit, too_large=too_large,
        decode_err=lambda exc: httpx.DecodingError(str(exc), request=req),
    )
    async for chunk in _open_chunk_iter(aiter_raw, chunk_size):
        cont = decoder.feed(chunk)
        check_deadline()
        if not cont:
            break
    return decoder.finish(), True, decoder.truncated


def read_bounded_response(
    resp: Any,
    max_bytes: int,
    *,
    deadline: float | None = None,
    timeout_message: str | None = None,
    overflow_message: str | None = None,
    truncate: bool = False,
    stop_at_limit: bool = False,
    chunk_size: int = 65_536,
    allow_non_streaming: bool = False,
) -> Any:
    """Materialise a bounded sync streaming ``httpx.Response`` up to *max_bytes*."""
    body, decoded_here, truncated = read_bounded_bytes(
        resp, max_bytes, deadline=deadline, timeout_message=timeout_message,
        overflow_message=overflow_message, truncate=truncate, stop_at_limit=stop_at_limit,
        chunk_size=chunk_size, allow_non_streaming=allow_non_streaming,
    )
    return _build_bounded_response(resp, body, decoded_here, truncated)


async def aread_bounded_response(
    resp: Any,
    max_bytes: int,
    *,
    deadline: float | None = None,
    timeout_message: str | None = None,
    overflow_message: str | None = None,
    truncate: bool = False,
    stop_at_limit: bool = False,
    chunk_size: int = 65_536,
    allow_non_streaming: bool = False,
) -> Any:
    """Materialise a bounded async streaming ``httpx.Response`` up to *max_bytes*."""
    body, decoded_here, truncated = await aread_bounded_bytes(
        resp, max_bytes, deadline=deadline, timeout_message=timeout_message,
        overflow_message=overflow_message, truncate=truncate, stop_at_limit=stop_at_limit,
        chunk_size=chunk_size, allow_non_streaming=allow_non_streaming,
    )
    return _build_bounded_response(resp, body, decoded_here, truncated)
