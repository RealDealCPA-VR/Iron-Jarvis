"""Where a paired phone may reach this PC from (next leaps 11-a, D-11.1).

Only through Tailscale: it is encrypted and works away from home. The door
serves a request only when BOTH ends are on Tailscale's own addresses
(100.64.0.0/10): the socket's local address (the PC's Tailscale address the
phone dialled) and the caller's address. Home Wi-Fi addresses are never
served (D-11.1 settled "only through Tailscale").
"""

from __future__ import annotations

import ipaddress
from typing import Any

#: The networks the door serves. Tailscale gives every device an address in
#: 100.64.0.0/10. Tests replace this tuple to drive the door on loopback.
ALLOWED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("100.64.0.0/10"),
)


def plain_ip(text: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as an IP (brackets and a zone dropped, an IPv4-mapped
    IPv6 address as its IPv4), or None when it is not an IP."""
    h = str(text or "").strip().strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def allowed(text: object) -> bool:
    """Is ``text`` an address on the allowed network? Not an IP: no."""
    ip = plain_ip(text)
    if ip is None:
        return False
    return any(ip.version == net.version and ip in net for net in ALLOWED_NETWORKS)


def both_ends_allowed(scope: dict[str, Any]) -> bool:
    """Did this request arrive on an allowed address FROM an allowed address?
    Reads the socket's own ends (``scope["server"]`` and ``scope["client"]``),
    never a header. Anything missing or unreadable is refused."""
    try:
        server = scope.get("server")
        client = scope.get("client")
        local = server[0] if server else ""
        remote = client[0] if client else ""
    except Exception:  # noqa: BLE001 — unreadable: refused
        return False
    return allowed(local) and allowed(remote)


def tailscale_addresses() -> list[str]:
    """This PC's Tailscale addresses (IPv4, on the allowed network), read from
    the network cards. BLOCKING (``psutil``). Never raises (``[]``)."""
    out: list[str] = []
    try:
        import psutil

        cards = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001 — no psutil / no permission
        return out
    for _name, addrs in sorted(cards.items()):
        for a in addrs:
            text = str(getattr(a, "address", "") or "")
            ip = plain_ip(text)
            if ip is None or ip.version != 4 or ip.is_loopback:
                continue
            if allowed(ip) and str(ip) not in out:
                out.append(str(ip))
    return out


def pair_address(ip: str, port: int) -> str:
    """The address the phone opens to pair: ``http://<ip>:<port>/pair``."""
    return f"http://{ip}:{int(port)}/pair"
