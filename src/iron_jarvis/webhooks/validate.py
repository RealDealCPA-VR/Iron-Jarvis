"""URL safety validation for outbound webhooks (SSRF defense).

Outbound webhook targets are agent/user-supplied, so before we ever make a real
network call we resolve the host and refuse to talk to internal, loopback,
link-local, or otherwise non-public addresses (e.g. the cloud metadata endpoint
``169.254.169.254`` or RFC1918 ranges). Pass ``allow_internal=True`` to bypass
the check for trusted/offline deployments.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = {"http", "https"}

#: C16-B2 (P0): Restrict webhook vault secret bindings to webhook-scoped names
#: so webhooks cannot sign attacker-controlled payloads with unrelated vault
#: secrets (e.g. ``anthropic_api_key``) or probe vault key existence.
_WEBHOOK_SECRET_BODY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_WEBHOOK_SECRET_PREFIXES = (
    "webhook_",
    "webhook-",
    "webhook.",
    "wh_",
    "wh-",
    "wh.",
)
WEBHOOK_SECRET_NAME_REFUSED = (
    "That secret name is not allowed for a webhook. Use a webhook-scoped vault "
    "secret name starting with webhook_ or wh_ (for example webhook_github)."
)


def is_allowed_webhook_secret_name(name: object, *, existing: str = "") -> bool:
    """True only when *name* is empty/None, matches the webhook's already-
    persisted ``secret_name`` on update of the same slug, or uses a webhook-
    scoped prefix (``webhook_*``, ``webhook-*``, ``webhook.*``, ``wh_*``,
    ``wh-*``, ``wh.*``, optionally preceded by ``vault:``) with safe characters
    and no control characters or surrounding whitespace (C16-B2)."""
    if name is None:
        return True
    if not isinstance(name, str):
        return False
    if name == "":
        return True
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    s = name.strip()
    if not s or name != s:
        return False
    if existing and s == existing.strip():
        return True
    body = s[len("vault:"):] if s.startswith("vault:") else s
    if not body or not _WEBHOOK_SECRET_BODY_RE.match(body):
        return False
    low = body.lower()
    return any(low.startswith(p) and len(body) > len(p) for p in _WEBHOOK_SECRET_PREFIXES)

#: C16-B1 (P0): Cloud IMDS, metadata, and link-local addresses/hostnames that
#: are ALWAYS blocked even when ``allow_internal=True``.
_METADATA_HOSTNAMES = frozenset({
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "fd00:ec2::254",
})
_ALWAYS_BLOCKED_SUFFIXES = (
    ".metadata.google.internal",
    ".metadata.goog",
    ".metadata.azure.internal",
    ".ipv6-literal.net",
)
_IMDS_V6 = ipaddress.IPv6Address("fd00:ec2::254")
_ALIBABA_IMDS_V4 = ipaddress.IPv4Address("100.100.100.200")
_UNSPEC_V6 = ipaddress.IPv6Address("::")
_LOOPBACK_V6 = ipaddress.IPv6Address("::1")
_IPV4_COMPAT_NET = ipaddress.IPv6Network("::/96")
_SIIT_NET = ipaddress.IPv6Network("::ffff:0:0:0/96")
_NAT64_WK_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")
_THIS_NET_V4 = ipaddress.IPv4Network("0.0.0.0/8")
_CGNAT_NET_V4 = ipaddress.IPv4Network("100.64.0.0/10")


def _ip_candidates(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Return *ip* plus any embedded IPv4 address carried in IPv6-transition
    formats (mapped, 6to4, Teredo server/client, IPv4-compatible ``::/96``,
    SIIT ``::ffff:0:0:0/96``, NAT64 ``64:ff9b::/96``)."""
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
            or ip in _NAT64_LOCAL_NET
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return candidates


def _is_noncanonical_ipv4(host: str) -> bool:
    """True for hex, octal, integer, or shorthand IPv4 spellings like
    ``0x7f000001`` or ``2852039166`` that bypass dotted-quad parsing."""
    if not host or ":" in host:
        return False
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    for p in parts:
        if not p:
            return False
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", p):
            continue
        if p.isdigit():
            continue
        return False
    if len(parts) != 4:
        return True
    return any(
        p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0"))
        for p in parts
    )


def _is_always_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for addresses blocked even when ``allow_internal=True``: cloud IMDS,
    link-local (``169.254.0.0/16``, ``fe80::/10``), AWS IPv6 IMDS
    (``fd00:ec2::254``), ``0.0.0.0/8``, unspecified, multicast, and any
    IPv6-transition embedding of them."""
    for cand in _ip_candidates(ip):
        if (
            cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
            or (cand.is_reserved and not cand.is_loopback)
            or (isinstance(cand, ipaddress.IPv6Address) and cand in _NAT64_LOCAL_NET)
            or cand == _IMDS_V6
            or cand == _ALIBABA_IMDS_V4
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _THIS_NET_V4)
        ):
            return True
    return False


def _is_always_blocked_hostname(host: str) -> bool:
    """True for metadata hostnames, ``*.ipv6-literal.net``, or non-canonical
    IPv4 literals blocked even when ``allow_internal=True``."""
    h = (host or "").strip().rstrip(".").lower()
    if not h:
        return True
    if (
        h in _METADATA_HOSTNAMES
        or h == "ipv6-literal.net"
        or h.endswith(_ALWAYS_BLOCKED_SUFFIXES)
    ):
        return True
    return _is_noncanonical_ipv4(h)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for any address an outbound webhook must never reach."""
    if _is_always_blocked_ip(ip):
        return True
    for cand in _ip_candidates(ip):
        if (
            not cand.is_global
            or cand.is_private
            or cand.is_loopback
            or cand.is_link_local
            or cand.is_reserved
            or cand.is_multicast
            or cand.is_unspecified
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _CGNAT_NET_V4)
        ):
            return True
    return False


def assert_safe_webhook_url(url: str, *, allow_internal: bool = False) -> None:
    """Raise ``ValueError`` if ``url`` is unsafe to POST to.

    Always rejects non-http(s) schemes, control characters/backslashes, a
    missing host, cloud metadata hostnames, ``*.ipv6-literal.net``,
    non-canonical IPv4 literals, and IMDS / link-local / ``fd00:ec2::254`` /
    ``0.0.0.0/8`` / unspecified / multicast / IPv6-transition IMDS addresses —
    even when ``allow_internal=True``.

    When ``allow_internal=True``, literal RFC1918 / ULA / loopback addresses
    are allowed without consulting DNS, and hostnames are checked against
    always-blocked targets (blocking DNS rebinding to IMDS/link-local). When
    ``allow_internal=False`` (the default), every resolved A/AAAA record must
    be public and DNS errors fail closed.
    """
    if not isinstance(url, str):
        raise ValueError("webhook url must be a string")
    raw = url.strip()
    if not raw or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        raise ValueError("webhook url contains invalid characters")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"unsupported webhook url scheme: {scheme or '(none)'!r}"
        )

    try:
        host = parts.hostname
        port = parts.port
    except ValueError as exc:  # malformed host literal or out-of-range port
        raise ValueError(f"invalid webhook url host: {exc}") from exc
    if not host:
        raise ValueError("webhook url has no host")

    if _is_always_blocked_hostname(host):
        raise ValueError(
            f"webhook url host ({host}) is a blocked non-public metadata or non-canonical host; "
            "refusing to deliver"
        )

    # Check IP literals immediately without consulting DNS (strip trailing
    # FQDN dot so trailing-dot IPv4/IPv6 literals like "169.254.1.1." or
    # "0.0.0.0." cannot bypass literal parsing).
    h_norm = host.strip().rstrip(".")
    bare = h_norm.split("%", 1)[0] if ":" in h_norm else h_norm
    try:
        literal_ip = ipaddress.ip_address(bare)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_always_blocked_ip(literal_ip):
            raise ValueError(
                f"webhook url resolves to a blocked non-public metadata or link-local address ({literal_ip}); "
                "refusing to deliver"
            )
        if allow_internal:
            return
        if _is_blocked_ip(literal_ip):
            raise ValueError(
                f"webhook url resolves to a non-public address ({literal_ip}); "
                "refusing to deliver"
            )
        return

    if allow_internal and (getattr(socket.getaddrinfo, "__module__", "") or "").endswith(".no_network"):
        return

    try:
        infos = socket.getaddrinfo(
            host, port or None, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror as exc:
        if allow_internal:
            return
        # C8-B13: fail closed on DNS resolution failure rather than letting
        # transient/split-horizon DNS failures bypass SSRF checks.
        raise ValueError(
            "webhook host could not be resolved; refusing to deliver"
        ) from exc
    except ValueError as exc:  # e.g. out-of-range port
        raise ValueError(f"invalid webhook url: {exc}") from exc
    if not infos:
        if allow_internal:
            return
        raise ValueError(
            "webhook host could not be resolved; refusing to deliver"
        )

    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(
                f"webhook host resolved to a non-ip address: {raw_ip!r}"
            ) from exc
        if _is_always_blocked_ip(ip):
            raise ValueError(
                f"webhook url resolves to a blocked non-public metadata or link-local address ({ip}); "
                "refusing to deliver"
            )
        if not allow_internal and _is_blocked_ip(ip):
            raise ValueError(
                f"webhook url resolves to a non-public address ({ip}); "
                "refusing to deliver"
            )
