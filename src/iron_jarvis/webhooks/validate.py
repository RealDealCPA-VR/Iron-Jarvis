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
import socket  # noqa: F401 — monkeypatched via iron_jarvis.webhooks.validate.socket in tests

from ..core import http as _http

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


def _ip_candidates(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    return _http.ip_candidates(ip)


def _is_noncanonical_ipv4(host: str) -> bool:
    return _http.is_noncanonical_ipv4(host)


def _is_always_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return _http.is_always_blocked_ip(ip)


def _is_always_blocked_hostname(host: str) -> bool:
    return _http.is_always_blocked_hostname(host)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return _http.is_private_or_reserved_ip(ip)


def assert_safe_webhook_url(url: str, *, allow_internal: bool = False) -> None:
    """Raise ``ValueError`` if ``url`` is unsafe to POST to.

    Delegates all scheme, metadata, non-canonical IPv4, IPv6-transition,
    RFC 8215 NAT64, private/loopback, and DNS-rebinding validation to
    :func:`iron_jarvis.core.http.validate_outbound_url`.
    """
    _http.validate_outbound_url(
        url,
        policy="allow_private" if allow_internal else "public",
        block_control_ports=False,
        resolve_dns=True,
        allow_userinfo=True,
        respect_dns_guard=allow_internal,
    )
