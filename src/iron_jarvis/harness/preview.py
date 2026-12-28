"""The page the user's Browser pane is showing, for the turn being answered
(v1.371.0).

The IJ harness screen sends the address its Browser pane shows with every
message (``POST /build/sessions/{id}/turn`` ``preview_url``). The build route
validates it and sets :data:`PREVIEW_ADDRESS` while the turn's driver task is
created (the task copies the context, like the account pin), so:

* the harness prompt names that page (:func:`prompt_line`), and
* ``page_screenshot`` looks at it WITHOUT asking — the user chose that page
  by opening it — while any other address on this PC or the user's network
  asks first, because a screenshot goes to the turn's model and a local page
  can hold anything (another app's admin page, client names).

Only an address on this PC or the user's own network is ever accepted
(:func:`local_address`, the egress module's one definition of "private").
"""

from __future__ import annotations

import ipaddress
import os
from contextvars import ContextVar, Token
from urllib.parse import urlsplit

from ..providers.egress import current_scope, private_host

#: The Browser pane's address for this turn; "" = none was sent.
PREVIEW_ADDRESS: ContextVar[str] = ContextVar("ij_preview_address", default="")

#: Longest address accepted from the screen.
MAX_ADDRESS_CHARS = 2000


#: C14-A13: Cloud metadata hostnames and Iron Jarvis's own control-plane ports
#: that neither the Browser pane nor the agent browser may ever target.
_IMDS_HOSTS: frozenset[str] = frozenset({
    "metadata.google.internal",
    "metadata",
    "instance-data",
    "169.254.169.254",
    "100.100.100.200",
    "fd00:ec2::254",
})
_CONTROL_PLANE_PORTS: frozenset[int] = frozenset({8787, 8788, 8765})


def _reserved_control_ports() -> frozenset[int]:
    ports = set(_CONTROL_PLANE_PORTS)
    for key in ("IRONJARVIS_PORT", "IRONJARVIS_DASHBOARD_PORT", "IRON_PROXY_PORT"):
        raw = str(os.environ.get(key) or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def _is_blocked_local_target(parts: Any, *, allow_ipv6_zone_link_local: bool = True) -> bool:
    """True when ``parts`` (from ``urlsplit``) targets cloud metadata IMDS,
    link-local/multicast/unspecified addresses, or Iron Jarvis's own loopback
    control-plane ports (C14-A13)."""
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return True
    has_zone = "%" in host
    bare_host = host.split("%", 1)[0]
    if bare_host in _IMDS_HOSTS:
        return True
    try:
        port = parts.port
    except ValueError:
        return True
    eff_port = port or (443 if parts.scheme == "https" else 80)
    try:
        ip = ipaddress.ip_address(bare_host)
    except ValueError:
        ip = None
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_multicast or ip.is_unspecified or str(ip) in _IMDS_HOSTS:
            return True
        if isinstance(ip, ipaddress.IPv4Address) and ip.is_link_local:
            return True
        if isinstance(ip, ipaddress.IPv6Address) and ip.is_link_local:
            if not allow_ipv6_zone_link_local or not has_zone:
                return True
        if ip.is_loopback and eff_port in _reserved_control_ports():
            return True
    elif (bare_host == "localhost" or bare_host.endswith(".localhost")) and eff_port in _reserved_control_ports():
        return True
    return False


def local_address(url: str, *, allow_ipv6_zone_link_local: bool = True) -> str:
    """``url`` cleaned, when it is an http(s) address on this PC or the user's
    own network; "" for anything else (a public site, cloud metadata IMDS,
    Iron Jarvis's own control-plane ports, another scheme, an address with a
    user name or password in it, garbage). Never raises."""
    try:
        raw = str(url or "").strip()
        if not raw or len(raw) > MAX_ADDRESS_CHARS:
            return ""
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        if parts.username or parts.password:
            return ""
        if parts.hostname == "0.0.0.0":
            # A dev server that listens on every address prints
            # "http://0.0.0.0:3000": a browser opens that as this PC (the
            # Browser pane does the same, lib/buildSessions.addressesIn).
            # Bare 0.0.0.0 without an explicit port is rejected.
            if not parts.port:
                return ""
            raw = parts._replace(netloc=f"localhost:{parts.port}").geturl()
            parts = urlsplit(raw)
        if _is_blocked_local_target(parts, allow_ipv6_zone_link_local=allow_ipv6_zone_link_local):
            return ""
        if not private_host(raw):
            return ""
        return raw
    except Exception:  # noqa: BLE001 — unreadable is not local
        return ""


def origin(url: str) -> str:
    """``scheme://host:port`` of a local address ("" when it is not one): the
    dev server, whatever page of it is open."""
    clean = local_address(url)
    if not clean:
        return ""
    parts = urlsplit(clean)
    host = (parts.hostname or "").lower()
    if host in ("0.0.0.0", "127.0.0.1", "::1"):
        host = "localhost"
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return ""
    return f"{parts.scheme}://{host}:{port}"


def set_preview(url: str) -> Token[str]:
    """Arm this turn's preview address (a cleaned local address or "")."""
    return PREVIEW_ADDRESS.set(local_address(url))


def reset_preview(token: Token[str]) -> None:
    PREVIEW_ADDRESS.reset(token)


def current_preview() -> str:
    return PREVIEW_ADDRESS.get()


def is_preview_page(url: str) -> bool:
    """True when ``url`` is on the same dev server the Browser pane shows."""
    shown = origin(current_preview())
    return bool(shown) and origin(url) == shown


#: The longest the look at which program listens on a port may take; past it
#: the answer is "not this session's" and the card stays.
OWN_PAGE_TIMEOUT_S = 3.0


async def own_program_page(ctx: object, url: str) -> bool:
    """True when ``url`` is a page on THIS PC served by a program this
    session started itself with ``process_start`` (its dev server): the
    session's own work, like the page the Browser pane shows, so opening it
    asks nobody. Read from the operating system (who LISTENS on the port),
    never from what a program printed. A helper of a coding session counts
    its session's programs. Off the event loop, bounded; never raises (cannot
    tell = False: the card stays)."""
    try:
        import asyncio

        from . import page_browser as PB
        from . import process as P

        ids = {str(getattr(ctx, "session_id", "") or ""), PB.browser_key(ctx)} - {""}
        if not any(P.TABLE.sessions(sid) for sid in ids):
            return False  # nothing started: no thread, no system call
        return bool(await asyncio.wait_for(
            asyncio.to_thread(P.serves_address, ids, url), OWN_PAGE_TIMEOUT_S,
        ))
    except Exception:  # noqa: BLE001
        return False


def prompt_line(armed: "set[str] | frozenset[str]") -> str:
    """One sentence for the harness prompt naming the page the user is
    looking at — only when there is one AND the tool that can look at it is
    armed (a brief that promises a tool the turn does not have is a lie)."""
    shown = current_preview()
    if not shown or "page_screenshot" not in armed:
        return ""
    try:
        local_only = bool(current_scope().on)
    except Exception:  # noqa: BLE001 — unknown reads as the stricter words
        local_only = True
    if "page_open" in armed:
        # v1.376.0: the agent's own browser (harness/page_act).
        ask = (
            "in this session every page opened, click and typed entry asks the user first."
            if local_only else
            "you can work on that dev server without asking. Any other address on this PC or "
            "network asks the user first."
        )
        return (
            f"\n\nThe user's Browser pane is showing {shown}. To check your work there, open it in "
            "your own browser with page_open, then use page_click, page_type and page_read (the "
            "visible text, console errors and failed requests) and page_screenshot to look; "
            + ask
        )
    if local_only:
        # v1.371.0 review: a local-only turn cards EVERY page_screenshot
        # (egress.OPENS_PAGES_TOOLS) — the line must not promise otherwise.
        return (
            f"\n\nThe user's Browser pane is showing {shown}. To see how a page there "
            "looks (after a change, or when the user asks about it), call page_screenshot; "
            "in this session every screenshot asks the user first."
        )
    return (
        f"\n\nThe user's Browser pane is showing {shown}. To see how a page there "
        "looks (after a change, or when the user asks about it), call page_screenshot; "
        "you can look at that dev server without asking. Any other address on this "
        "PC or network asks the user first."
    )
