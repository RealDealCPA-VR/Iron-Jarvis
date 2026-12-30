"""The paired computers: their records, their tokens, their remote agents (v1.497.0).

Every method here is BLOCKING (the database and the vault): the routes call
them off the event loop. Nothing returns or logs a token except
:meth:`PeerStore.add`'s caller, which already holds both.

A pairing is three things kept together:

* a :class:`~iron_jarvis.peers.models.PeerRecord`;
* two vault entries, ``peer.<id>.in`` (the token this computer made for the
  other, checked at this computer's task door) and ``peer.<id>.out`` (the token
  the other computer made for this one);
* a remote agent of the same name whose address is the other computer's task
  door and whose credential is ``peer.<id>.out``, with message-back on (its own
  inbound token, which rides with each task as ``reply_token``) — so "@<name>"
  in chat, delegation and the answer coming home all use the code that already
  does them (``agents/remote.py``, ``agents/task_door.py``).

Removing a pairing removes all three.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import threading
import time
import weakref
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger
from .models import PeerRecord

log = get_logger(__name__)

#: The port Iron Jarvis listens on in the desktop app (the dashboard's address
#: is built for it), used when an address is typed without one.
DEFAULT_PORT = 8787

#: The state file under the home: this computer's own name. No secret in it.
STATE_FILE = "peers.json"
#: Next leaps 43-c: this computer's name is read on every call a paired
#: computer makes to its model library, while the pairing screen may rewrite
#: the file; on Windows a file being read cannot be replaced ("Access is
#: denied"), so the read and the write hold this one lock.
_STATE_LOCK = threading.Lock()

#: A name for a computer when none can be made from what was given.
FALLBACK_NAME = "computer"

#: The remote-agent name rule (``routes/agents.add_remote_agent``).
_REMOTE_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
_NOT_NAME = re.compile(r"[^A-Za-z0-9_-]+")

#: Tokens are ``secrets.token_urlsafe(32)``: these characters, this length.
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,200}$")

_LOCK = threading.Lock()


def peer_name(raw: object) -> str:
    """A name a person can write after "@": letters, digits, ``-`` and ``_``,
    starting with a letter, at most 40 characters. ``"Valentino's Laptop"``
    becomes ``"Valentino-s-Laptop"``."""
    text = _NOT_NAME.sub("-", str(raw or "").strip())
    text = text.lstrip("-_0123456789")[:40].rstrip("-_")
    return text if _REMOTE_NAME.match(text or "") else FALLBACK_NAME


_SUFFIX = re.compile(r"-([2-9]|[1-9][0-9]{1,3})$")


def _suffixed(name: str, base: str) -> bool:
    """Is ``name`` what :meth:`PeerStore.free_name` makes of ``base`` when
    the plain name is taken (``base`` cut to fit, then ``-2``, ``-3`` ...)?"""
    m = _SUFFIX.search(name or "")
    if not m:
        return False
    suffix = m.group(0)
    return name[: -len(suffix)] == base[: 40 - len(suffix)]


def valid_token(raw: object) -> bool:
    return isinstance(raw, str) and bool(_TOKEN.match(raw))


def in_secret_name(peer_id: str) -> str:
    """The vault key of the token THIS computer made for a peer. The "." can
    never be produced by a remote-agent name, so it never collides with one."""
    return f"peer.{peer_id}.in"


def out_secret_name(peer_id: str) -> str:
    """The vault key of the token a peer made for this computer."""
    return f"peer.{peer_id}.out"


# --------------------------------------------------------------------------- #
# addresses
# --------------------------------------------------------------------------- #


class AddressProblem(ValueError):
    """A typed address that cannot be a computer's address, in plain words."""


class NameTaken(RuntimeError):
    """A remote agent took the pairing's name between choosing it and keeping
    the pairing; nothing was written."""


class AllowsProblem(ValueError):
    """A change to what a paired computer may do that cannot be made, in
    plain words (next leaps 41-a). Nothing was changed."""


def _checked_folders(raw: object, *, writable: bool) -> list[str]:
    """A folder list for a switch: absolute folders on this PC that the app
    may read (``writable``: also work in), each once, at most
    ``allows.FOLDERS_MAX``. A network spelling is refused by its TEXT before
    anything is resolved. Raises :class:`AllowsProblem` in words. BLOCKING
    (``root_problem`` probes the folder)."""
    from ..core.fs_policy import root_problem
    from .allows import FOLDER_CHARS, FOLDERS_MAX

    if not isinstance(raw, list):
        raise AllowsProblem("Give the folders as a list.")
    out: list[str] = []
    for item in raw:
        folder = str(item or "").strip() if isinstance(item, str) else ""
        if not folder:
            continue
        if len(folder) > FOLDER_CHARS:
            raise AllowsProblem("That folder's path is too long.")
        norm_slashes = folder.replace("/", "\\")
        if norm_slashes.startswith(("\\\\", "\\??\\")):
            raise AllowsProblem(f"{folder} is on another computer. Choose a folder on this PC.")
        problem = root_problem(folder, for_reading=not writable)
        if problem:
            raise AllowsProblem(f"{folder} cannot be used: {problem}.")
        resolved = str(Path(folder).resolve())
        if resolved not in out:
            out.append(resolved)
    if len(out) > FOLDERS_MAX:
        raise AllowsProblem(f"At most {FOLDERS_MAX} folders.")
    return out


def normalize_address(typed: object) -> str:
    """``http://host:port`` from what a person typed: ``192.168.1.20``,
    ``192.168.1.20:8787``, ``http://desk:8787/``. A path, a query, a user name
    or another scheme is refused in words."""
    text = str(typed or "").strip()
    if not text:
        raise AddressProblem("Type the other computer's address, shown on its pairing screen.")
    if "\\" in text or any(ord(ch) < 32 for ch in text):
        raise AddressProblem("That is not a computer's address. Type it as it is shown, for example 192.168.1.20.")
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        raise AddressProblem("That address has a port that is not a number.") from None
    if parsed.scheme not in ("http", "https"):
        raise AddressProblem("The address must start with http:// or https://, or with the computer's number.")
    if parsed.username is not None or parsed.password is not None:
        raise AddressProblem("Type the address alone, with no name or password in it.")
    if (parsed.path or "/") != "/" or parsed.query or parsed.fragment:
        raise AddressProblem("Type the address alone, for example 192.168.1.20:8787, with nothing after it.")
    host = parsed.hostname or ""
    if not host:
        raise AddressProblem("Type the other computer's address, shown on its pairing screen.")
    # P2-6: Tailscale HTTPS Serve (https://<host>.ts.net) listens on standard
    # HTTPS port 443 by default unless the user typed an explicit port.
    if parsed.scheme == "https" and port is None and host.lower().rstrip(".").endswith(".ts.net"):
        return f"https://{_host_for_url(host)}"
    port = port or DEFAULT_PORT
    return f"{parsed.scheme}://{_host_for_url(host)}:{port}"


def _host_for_url(host: str) -> str:
    """A host as it goes in an address: an IPv6 address in brackets."""
    h = host.strip().strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return h.lower()
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return str(mapped)
    return f"[{ip}]" if ip.version == 6 else str(ip)


def address_from(host: str, port: int, scheme: str = "http") -> str:
    """``scheme://host:port`` for a host this computer saw (an IP)."""
    return f"{scheme}://{_host_for_url(host)}:{int(port)}"


def door_url(address: str) -> str:
    """The other computer's task door, from its address."""
    from ..daemon.auth import TASK_DOOR_PATH

    return address.rstrip("/") + TASK_DOOR_PATH


def inbound_url(address: str, remote_name: str) -> str:
    """Where the other computer posts its answers for ``remote_name`` here,
    from THIS computer's address as the other one reaches it."""
    return address.rstrip("/") + f"/agents/remote/{quote(remote_name, safe='')}/inbound"


#: P0-11: short-TTL cache for live LAN + Tailscale interface resolution.
LIVE_HOSTS_TTL_S = 15.0
#: C2-05: minimum interval between force-refreshes so unauthenticated rejected
#: requests cannot amplify psutil/tailscale subprocess execution.
MIN_FORCE_REFRESH_INTERVAL_S = 3.0
_LIVE_HOSTS_LOCK = threading.Lock()
_LIVE_HOSTS_REFRESH_LOCK = threading.Lock()
_LIVE_TS_DNS_REFRESH_LOCK = threading.Lock()
_LIVE_HOSTS_CACHE: tuple[float, frozenset[str], bool] | None = None
_LIVE_TS_DNS_CACHE: tuple[float, str] | None = None
_live_hosts_clock = time.monotonic

#: Strictly allowed local/private networks for peer & LAN access:
#: RFC1918 IPv4 + Tailscale IPv4 CGNAT (100.64.0.0/10) + Tailscale IPv6 ULA.
_LIVE_ALLOWED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)
_TS_NET_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)
_TS_DNS_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\.ts\.net$"
)
_PRIVATE_LAN_HOST_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.(?:local|lan|home\.arpa)$"
)
_OBFUSCATED_IP_RX = re.compile(
    r"^(?:0x[0-9a-f]+|0[0-7]+|\d+)(?:\.(?:0x[0-9a-f]+|0[0-7]+|\d+))*$"
)


def validate_peer_address_target(address: str) -> None:
    """P0-11 / C16-C1 security guard: verify that a normalized peer address
    targets ONLY this local network or Tailscale (never public IPs, loopback,
    link-local / cloud metadata, obfuscated numeric/octal/hex IPs, embedded
    userinfo, or public domains) BEFORE sending peer credentials in
    ``POST /peers/join`` or ``PATCH /peers/{name}/address``.

    Raises :class:`AddressProblem` in plain words on any disallowed target."""
    raw = str(address or "").strip()
    if not raw:
        raise AddressProblem("Type the other computer's address, shown on its pairing screen.")
    if "\\" in raw or any(ord(ch) < 32 for ch in raw):
        raise AddressProblem("That is not a valid computer address.")
    try:
        parsed = urlparse(raw)
        _ = parsed.port
    except ValueError:
        raise AddressProblem("That is not a valid computer address.") from None
    if parsed.scheme not in ("http", "https"):
        raise AddressProblem("The address must start with http:// or https://.")
    if parsed.username is not None or parsed.password is not None:
        raise AddressProblem("Type the address alone, with no name or password in it.")
    if (parsed.path or "/") != "/" or parsed.query or parsed.fragment:
        raise AddressProblem("Type the address alone, for example 192.168.1.20:8787, with nothing after it.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise AddressProblem("Type the other computer's address, shown on its pairing screen.")
    clean = host.rstrip(".")
    from ..core import http as _http

    if _http.is_loopback_host(clean):
        raise AddressProblem("Use the other computer's network or Tailscale address, not localhost.")
    ip = _plain_ip(host)
    if ip is not None:
        if _http.is_always_blocked_ip(ip) or _http.is_loopback_ip(ip):
            raise AddressProblem(
                "That address is loopback or link-local. Type the other computer's private network or Tailscale address."
            )
        if not any(ip.version == net.version and ip in net for net in _LIVE_ALLOWED_NETWORKS):
            raise AddressProblem(
                "Only private network addresses (10.x, 172.16-31.x, 192.168.x) and Tailscale addresses are allowed."
            )
        return
    if _http.is_noncanonical_ipv4(clean) or _OBFUSCATED_IP_RX.match(clean):
        raise AddressProblem(
            "Use a standard private network IP address (for example 192.168.1.20) or a Tailscale name."
        )
    if _TS_DNS_RX.match(clean) or _PRIVATE_LAN_HOST_RX.match(clean):
        return
    raise AddressProblem(
        "Only a private network IP, a Tailscale (.ts.net) name, or a local network name (.local, .lan, .home.arpa) is allowed."
    )


def _plain_ip(text: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    h = str(text or "").strip().split("%", 1)[0].strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _find_tailscale_program() -> str:
    """Locate the local ``tailscale`` CLI without introducing a ``peers -> phone``
    package cycle. BLOCKING; never raises."""
    import os
    import shutil

    try:
        found = shutil.which("tailscale")
        if found:
            return found
        for place in (
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tailscale", "tailscale.exe"),
            "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
            "/usr/bin/tailscale",
            "/usr/local/bin/tailscale",
        ):
            if place and os.path.isfile(place):
                return place
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _verified_tailscale_dns_name() -> str:
    """Return this PC's verified ``*.ts.net`` DNSName when Tailscale is
    running locally, else ``""``. Uses ``core/procs`` (bounded, tree-killed)
    with no cross-package dependency on ``phone``. BLOCKING; never raises."""
    try:
        from ..core import procs

        program = _find_tailscale_program()
        if not program:
            return ""
        res = procs.run([program, "status", "--json"], timeout=4.0, input=b"")
        if res.timed_out or res.returncode != 0:
            return ""
        data = json.loads(procs.text(res.stdout) or "{}")
        if not isinstance(data, dict) or str(data.get("BackendState") or "") != "Running":
            return ""
        me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
        name = str(me.get("DNSName") or "").strip().rstrip(".").lower()
        return name if _TS_DNS_RX.match(name) else ""
    except Exception:  # noqa: BLE001 — optional diagnostic/DNS lookup
        return ""


def forget_live_hosts_cache() -> None:
    """Tests: clear the cached result of :func:`live_lan_and_tailscale_hosts`."""
    global _LIVE_HOSTS_CACHE, _LIVE_TS_DNS_CACHE
    with _LIVE_HOSTS_LOCK:
        _LIVE_HOSTS_CACHE = None
        _LIVE_TS_DNS_CACHE = None


def _live_ip_hosts(*, force_refresh: bool) -> tuple[frozenset[str], bool]:
    """Single-flight, cooldown-bounded NIC scan returning ``(ip_hosts, has_tailscale_ip)``."""
    global _LIVE_HOSTS_CACHE
    ttl = MIN_FORCE_REFRESH_INTERVAL_S if force_refresh else LIVE_HOSTS_TTL_S
    now = _live_hosts_clock()
    with _LIVE_HOSTS_LOCK:
        cached = _LIVE_HOSTS_CACHE
        if cached is not None and 0.0 <= (now - cached[0]) < ttl:
            return cached[1], cached[2]

    with _LIVE_HOSTS_REFRESH_LOCK:
        now = _live_hosts_clock()
        with _LIVE_HOSTS_LOCK:
            cached = _LIVE_HOSTS_CACHE
            if cached is not None and 0.0 <= (now - cached[0]) < ttl:
                return cached[1], cached[2]

        hosts: set[str] = set()
        has_tailscale_ip = False
        try:
            import psutil

            cards = psutil.net_if_addrs()
        except Exception:  # noqa: BLE001 — no psutil / permission
            cards = {}
        for _iface, addrs in sorted(cards.items()):
            for a in addrs:
                ip = _plain_ip(getattr(a, "address", ""))
                if ip is None or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                    continue
                if not any(ip.version == net.version and ip in net for net in _LIVE_ALLOWED_NETWORKS):
                    continue
                hosts.add(str(ip))
                if any(ip.version == net.version and ip in net for net in _TS_NET_NETWORKS):
                    has_tailscale_ip = True
        result = frozenset(hosts)
        with _LIVE_HOSTS_LOCK:
            _LIVE_HOSTS_CACHE = (_live_hosts_clock(), result, has_tailscale_ip)
        return result, has_tailscale_ip


def _live_ts_dns_host(*, force_refresh: bool) -> str:
    """Single-flight, cooldown-bounded Tailscale ``*.ts.net`` DNSName lookup."""
    global _LIVE_TS_DNS_CACHE
    ttl = MIN_FORCE_REFRESH_INTERVAL_S if force_refresh else LIVE_HOSTS_TTL_S
    now = _live_hosts_clock()
    with _LIVE_HOSTS_LOCK:
        cached = _LIVE_TS_DNS_CACHE
        if cached is not None and 0.0 <= (now - cached[0]) < ttl:
            return cached[1]

    with _LIVE_TS_DNS_REFRESH_LOCK:
        now = _live_hosts_clock()
        with _LIVE_HOSTS_LOCK:
            cached = _LIVE_TS_DNS_CACHE
            if cached is not None and 0.0 <= (now - cached[0]) < ttl:
                return cached[1]

        ts_name = _verified_tailscale_dns_name()
        with _LIVE_HOSTS_LOCK:
            _LIVE_TS_DNS_CACHE = (_live_hosts_clock(), ts_name)
        return ts_name


def live_lan_and_tailscale_hosts(
    *, force_refresh: bool = False, include_ts_dns: bool = True
) -> frozenset[str]:
    """P0-11 / C2-05: short-TTL cached live private LAN + Tailscale hosts on this PC.

    Reads network cards via ``psutil.net_if_addrs()`` and keeps STRICTLY:
    - RFC1918 IPv4 (``10/8``, ``172.16/12``, ``192.168/16``)
    - Tailscale IPv4 CGNAT (``100.64/10``)
    - Tailscale IPv6 ULA (``fd7a:115c:a1e0::/48``)
    - Verified Tailscale ``*.ts.net`` DNSName (only when ``include_ts_dns=True``
      and Tailscale is live on this PC).

    Concurrent refreshes coalesce behind single-flight locks and enforce
    :data:`MIN_FORCE_REFRESH_INTERVAL_S` cooldown so unauthenticated rejected
    requests cannot amplify ``tailscale status --json`` subprocesses.

    Never returns loopback, link-local, unspecified, or public internet
    addresses. Exported for both :func:`this_computers_addresses` and
    ``daemon/auth.py``. BLOCKING on cache miss; never raises.
    """
    ip_hosts, has_tailscale_ip = _live_ip_hosts(force_refresh=force_refresh)
    if include_ts_dns and has_tailscale_ip:
        ts_name = _live_ts_dns_host(force_refresh=force_refresh)
        if ts_name:
            return ip_hosts | frozenset((ts_name,))
    return ip_hosts


def this_computers_addresses(port: int) -> list[str]:
    """The addresses another computer can type to reach this one: the private
    addresses from ``IRONJARVIS_HOST_ALLOWLIST`` plus (when
    ``IRONJARVIS_LAN_ACCESS=1``) live LAN and Tailscale addresses from
    :func:`live_lan_and_tailscale_hosts`, each with the port. Empty while other
    computers cannot reach it."""
    import os

    v4: list[str] = []
    v6: list[str] = []
    names: list[str] = []

    def _add_candidate(raw: str) -> None:
        item = raw.strip()
        if not item:
            return
        ip = _plain_ip(item)
        if ip is not None:
            if ip.is_loopback or ip.is_unspecified or ip.is_link_local:
                return
            addr = f"{_host_for_url(str(ip))}:{int(port)}"
            bucket = v4 if ip.version == 4 else v6
            if addr not in bucket:
                bucket.append(addr)
            return
        low = item.rstrip(".").lower()
        if _TS_DNS_RX.match(low):
            addr = f"{low}:{int(port)}"
            if addr not in names:
                names.append(addr)

    for entry in (os.environ.get("IRONJARVIS_HOST_ALLOWLIST") or "").split(","):
        _add_candidate(entry)
    if (os.environ.get("IRONJARVIS_LAN_ACCESS") or "").strip().lower() in ("1", "true", "yes", "on"):
        for host in sorted(live_lan_and_tailscale_hosts()):
            _add_candidate(host)
    return v4 + v6 + names


# --------------------------------------------------------------------------- #
# the store
# --------------------------------------------------------------------------- #


#: DC-P2-2: remember engines whose ``PeerRecord`` DDL check already ran
#: (weakly so no Engine/Platform is ever pinned at module level).
_ENSURED_PEER_ENGINES: "weakref.WeakSet[Any]" = weakref.WeakSet()
_ENSURED_PEER_LOCK = threading.Lock()


class PeerStore:
    """The paired computers of one Iron Jarvis (BLOCKING methods)."""

    def __init__(self, engine: Any, secrets: Any, home: str | Path) -> None:
        self.engine = engine
        self.secrets = secrets
        self.home = Path(home)
        if engine not in _ENSURED_PEER_ENGINES:
            with _ENSURED_PEER_LOCK:
                if engine not in _ENSURED_PEER_ENGINES:
                    try:
                        PeerRecord.__table__.create(engine, checkfirst=True)
                    except Exception:  # noqa: BLE001 — made concurrently / already there
                        pass
                    try:
                        _ENSURED_PEER_ENGINES.add(engine)
                    except TypeError:  # non-weakrefable test double
                        pass
        self.settle_older()

    # -- pairings made before the switches (next leaps 41-a, D-41.1) ---------

    def settle_older(self) -> int:
        """Fill the switches of every pairing made before this version (its
        new columns are empty: the reconciler adds them as nullable): "Send me
        tasks" ON, as before, and marked so the card says so once
        (``allows.KEPT_TASKS``); every other switch OFF and no folders. One
        transaction; idempotent (a settled row has no empty column). Returns
        how many pairings were settled. Never raises."""
        from sqlalchemy import text

        from .allows import KEPT_TASKS, KEYS, SEND_TASKS

        others = [k for k in KEYS if k != SEND_TASKS]
        try:
            with _LOCK, self.engine.begin() as conn:
                n = conn.execute(
                    text(
                        f"UPDATE peerrecord SET {SEND_TASKS} = 1, kept_note = :note "
                        f"WHERE {SEND_TASKS} IS NULL"
                    ),
                    {"note": KEPT_TASKS},
                ).rowcount
                for key in others:
                    conn.execute(text(f"UPDATE peerrecord SET {key} = 0 WHERE {key} IS NULL"))
                for col, empty in (
                    ("record_folders_json", "[]"),
                    ("code_folders_json", "[]"),
                    ("they_allow_json", "{}"),
                    ("kept_note", ""),
                ):
                    conn.execute(text(f"UPDATE peerrecord SET {col} = :v WHERE {col} IS NULL"), {"v": empty})
        except Exception:  # noqa: BLE001 — read tolerantly meanwhile (allows._flag)
            log.warning("paired computers: the switches of older pairings could not be settled", exc_info=True)
            return 0
        if n:
            log.info("paired computers: %d pairing(s) from before the switches keep Send me tasks on", n)
        return int(n or 0)

    # -- what a paired computer may do here (next leaps 41-a) ----------------

    def allows(self, peer: PeerRecord) -> dict[str, Any]:
        """Every switch of ``peer`` and its folder lists (``allows.allows_of``)."""
        from .allows import allows_of

        return allows_of(peer)

    def set_allows(self, peer_id: str, changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Change what the paired computer ``peer_id`` may do here: switches
        (``may_*``: bool), folder lists (``record_folders`` / ``code_folders``:
        absolute folders, each through ``core.fs_policy.root_problem``) and
        ``seen_note`` (the card's once-note was read). Returns ``(before,
        after)``. A switch whose thing is not in this version cannot be turned
        ON (:class:`AllowsProblem`); any switch can be turned off. Any change,
        and ``seen_note``, takes the once-note away. BLOCKING."""
        from .allows import BY_KEY, CODE_FOLDERS, FOLDER_FIELDS, RECORD_FOLDERS, allows_of, not_ready_words

        switches: dict[str, bool] = {}
        folders: dict[str, list[str]] = {}
        seen = False
        for key, value in (changes or {}).items():
            if key == "seen_note":
                seen = value is True
            elif key in BY_KEY:
                if not isinstance(value, bool):
                    raise AllowsProblem(f"{BY_KEY[key].label} is on or off.")
                if value and not BY_KEY[key].ready:
                    raise AllowsProblem(not_ready_words(key))
                switches[key] = value
            elif key in FOLDER_FIELDS:
                folders[key] = _checked_folders(value, writable=key == CODE_FOLDERS)
            else:
                raise AllowsProblem("That is not something a paired computer can be allowed to do.")
        with _LOCK:
            with session_scope(self.engine) as db:
                row = db.get(PeerRecord, peer_id)
                if row is None:
                    raise LookupError(peer_id)
                before = allows_of(row)
                for key, value in switches.items():
                    setattr(row, key, value)
                if RECORD_FOLDERS in folders:
                    row.record_folders_json = json.dumps(folders[RECORD_FOLDERS])
                if CODE_FOLDERS in folders:
                    row.code_folders_json = json.dumps(folders[CODE_FOLDERS])
                if switches or folders or seen:
                    row.kept_note = ""
                db.add(row)
                db.commit()
                db.refresh(row)
                after = allows_of(row)
        return before, after

    def set_send_queued(self, peer_id: str, on: bool) -> tuple[bool, bool]:
        """Next leaps 42-b: this computer's "Send it my queued tasks when it
        is free" for the pairing ``peer_id``. Checked and written under
        ``_LOCK`` in one session. Returns ``(before, after)``; LookupError
        for a pairing that is gone. BLOCKING."""
        if not isinstance(on, bool):
            raise AllowsProblem("“Send it my queued tasks when it is free” is on or off.")
        with _LOCK:
            with session_scope(self.engine) as db:
                row = db.get(PeerRecord, peer_id)
                if row is None:
                    raise LookupError(peer_id)
                before = bool(row.send_queued)
                if before != on:
                    row.send_queued = on
                    db.add(row)
                    db.commit()
        return before, on

    def note_they_allow(self, peer_id: str, allows: list[str], *, older: bool = False) -> None:
        """What the OTHER computer said it lets this one do (its probe's
        ``allows``, or its push): kept for the card only, never a permission
        here. Never raises."""
        from .allows import wire_allows

        self._touch(
            peer_id,
            they_allow_json=json.dumps(
                {"allows": wire_allows(allows), "older": bool(older), "at": utcnow().isoformat()}
            ),
        )

    # -- this computer's own name -------------------------------------------

    def this_name(self) -> str:
        """What this computer calls itself when it pairs: the name the user
        gave, else this PC's own name."""
        try:
            with _STATE_LOCK:
                text = (self.home / STATE_FILE).read_text(encoding="utf-8")
            raw = json.loads(text)
            name = raw.get("this_name") if isinstance(raw, dict) else ""
        except Exception:  # noqa: BLE001 — no file yet / junk
            name = ""
        if name and _REMOTE_NAME.match(str(name)):
            return str(name)
        try:
            return peer_name(socket.gethostname())
        except Exception:  # noqa: BLE001
            return FALLBACK_NAME

    def set_this_name(self, raw: object) -> str:
        name = peer_name(raw)
        self.home.mkdir(parents=True, exist_ok=True)
        path = self.home / STATE_FILE
        tmp = path.with_suffix(".json.tmp")
        with _STATE_LOCK:
            tmp.write_text(json.dumps({"this_name": name}, indent=2), encoding="utf-8")
            tmp.replace(path)
        return name

    # -- reading -------------------------------------------------------------

    def list(self) -> list[PeerRecord]:
        with session_scope(self.engine) as db:
            rows = list(db.exec(select(PeerRecord)))
            for r in rows:
                db.expunge(r)
        return sorted(rows, key=lambda r: r.name.lower())

    def get(self, name: str) -> PeerRecord | None:
        with session_scope(self.engine) as db:
            row = db.exec(select(PeerRecord).where(PeerRecord.name == name)).first()
            if row is not None:
                db.expunge(row)
            return row

    def get_by_id(self, peer_id: str) -> PeerRecord | None:
        """The pairing with this id (v1.509.0: a task's reply names the
        pairing it came from by id, never by name). None for "" or gone."""
        if not peer_id:
            return None
        with session_scope(self.engine) as db:
            row = db.get(PeerRecord, peer_id)
            if row is not None:
                db.expunge(row)
            return row

    def names(self) -> set[str]:
        return {r.name for r in self.list()}

    def out_token(self, peer: PeerRecord) -> str:
        """The token this computer shows at the peer's door ("" when gone)."""
        try:
            return str(self.secrets.get(peer.out_secret) or "")
        except Exception:  # noqa: BLE001
            return ""

    def verify(self, candidate: str | None) -> PeerRecord | None:
        """The peer whose token ``candidate`` is, or None. FAIL-CLOSED: an
        empty candidate, a vault error or no match is None. Every peer's token
        is compared (constant-time each), so the time does not say which."""
        if not candidate:
            return None
        from ..daemon.auth import token_matches

        found: PeerRecord | None = None
        for peer in self.list():
            try:
                expected = str(self.secrets.get(peer.in_secret) or "")
            except Exception:  # noqa: BLE001 — a vault miss is no match
                expected = ""
            if expected and token_matches(str(candidate), expected) and found is None:
                found = peer
        return found

    # -- names ---------------------------------------------------------------

    def taken_names(self) -> set[str]:
        """Every name, case-folded, that "@" in chat (or on the phone) already
        sends somewhere ELSE here: a built-in agent ("@builder"), a custom
        agent, the words that mean Iron Jarvis itself ("@jarvis",
        ``comm.inbound.JARVIS_MENTIONS``), and every remote agent and pairing.
        Chat resolves a mention case-insensitively and an agent here before a
        remote one (``agents/roster.resolve_target``), so a pairing named like
        any of these would be told "write @builder" and never be reached by it
        (review, v1.497.0)."""
        from ..agents.dynamic_models import DynamicAgentRecord
        from ..agents.remote import RemoteAgentRegistry
        from ..comm.inbound import JARVIS_MENTIONS
        from ..core.models import AgentType

        taken = {t.value.casefold() for t in AgentType}
        taken |= {m.casefold() for m in JARVIS_MENTIONS}
        taken |= {p.name.casefold() for p in self.list()}
        taken |= {r.name.casefold() for r in RemoteAgentRegistry(self.engine).list()}
        with session_scope(self.engine) as db:
            taken |= {str(n or "").casefold() for n in db.exec(select(DynamicAgentRecord.name))}
        taken.discard("")
        return taken

    def free_name(self, wanted: object, *, address: str = "") -> tuple[str, PeerRecord | None]:
        """A name for a new pairing, and the pairing it replaces.

        The same name AND the same address is the same computer pairing again:
        that pairing is replaced. A name anything here already answers to
        (:meth:`taken_names`: another pairing, a remote agent the user added by
        hand, an agent, Iron Jarvis itself), in any case, gets ``-2``, ``-3`` ...
        so nothing the user made is ever overwritten and "@<name>" always
        reaches the other computer."""
        base = peer_name(wanted)
        listed = self.list()
        if address:
            # The same computer pairing again: at the same address, under the
            # name it got last time — which may have been ``base-2`` (a name
            # here was taken then). Matching the plain name alone made such a
            # computer a NEW pairing each time and left the dead one listed.
            for p in listed:
                if p.address == address and (p.name == base or _suffixed(p.name, base)):
                    return p.name, p
        taken = self.taken_names()
        name = base
        n = 2
        while name.casefold() in taken:
            suffix = f"-{n}"
            name = base[: 40 - len(suffix)] + suffix
            n += 1
        return name, None

    # -- writing -------------------------------------------------------------

    def add(
        self,
        *,
        name: str,
        their_name: str,
        address: str,
        in_token: str,
        out_token: str,
        my_address: str,
        replaces: PeerRecord | None = None,
    ) -> PeerRecord:
        """Keep a new pairing: the record, both tokens in the vault, and its
        remote agent (task door address, ``out`` token, message-back on with
        answers posted to ``my_address``). ``replaces`` (the same computer
        pairing again) is removed first."""
        from ..agents.remote import RemoteAgentRegistry

        with _LOCK:
            if replaces is not None:
                self._remove_parts(replaces)
            reg = RemoteAgentRegistry(self.engine)
            # A remote agent made under this name since the name was chosen
            # (by hand, a moment ago) is never overwritten: ``upsert`` would
            # replace its address and its credential.
            if reg.get(name) is not None:
                raise NameTaken(name)
            row = PeerRecord(name=name, their_name=peer_name(their_name) if their_name else "",
                             address=address)
            row.in_secret = in_secret_name(row.id)
            row.out_secret = out_secret_name(row.id)
            row.last_ok_at = utcnow()
            try:
                self.secrets.set(row.in_secret, in_token, kind="token",
                                 description=f"Lets {name}, a paired computer, reach this one")
                self.secrets.set(row.out_secret, out_token, kind="token",
                                 description=f"Lets this computer reach {name}, a paired computer")
                reg.upsert(name, door_url(address), "http-task", secret_name=row.out_secret,
                           enabled=True, timeout_s=120)
                reg.enable_inbound(name, self.secrets.set, url=inbound_url(my_address, name))
                with session_scope(self.engine) as db:
                    db.add(row)
                    db.commit()
                    db.refresh(row)
                    db.expunge(row)
            except BaseException:
                # All or nothing (review, v1.497.0): a pairing half-written —
                # two tokens and a remote agent holding a working credential
                # with no record — is taken back before the failure goes on.
                self._undo_half(row, name)
                raise
            return row

    def _undo_half(self, row: PeerRecord, name: str) -> None:
        """Take back what :meth:`add` wrote before it failed. Never raises."""
        from ..agents.remote import RemoteAgentRegistry

        try:
            reg = RemoteAgentRegistry(self.engine)
            rec = reg.get(name)
            if rec is not None and rec.secret_name == row.out_secret:
                if rec.inbound_secret_name:
                    self._forget(rec.inbound_secret_name)
                reg.remove(name)
        except Exception:  # noqa: BLE001
            log.warning("paired computer: could not take back a half-made remote agent", exc_info=True)
        # The inbound key is named by the remote's name, never by the row, so
        # it is forgotten here too when the remote agent was not written.
        for key in (row.in_secret, row.out_secret, f"remote_agent.inbound.{name}"):
            self._forget(key)
        try:
            with session_scope(self.engine) as db:
                kept = db.get(PeerRecord, row.id)
                if kept is not None:
                    db.delete(kept)
                    db.commit()
        except Exception:  # noqa: BLE001
            log.warning("paired computer: could not take back a half-made record", exc_info=True)

    def update_address(
        self, name: str, new_address: str, *, my_address: str | None = None
    ) -> PeerRecord:
        """P0-11: update a paired computer's address and its paired remote
        agent's task-door URL WITHOUT wiping its tokens, switches, folders, or
        ``send_queued``. Raises ``LookupError`` when ``name`` does not exist.
        BLOCKING."""
        from ..agents.remote import RemoteAgentRegistry

        now = utcnow()
        with _LOCK:
            with session_scope(self.engine) as db:
                row = db.exec(select(PeerRecord).where(PeerRecord.name == name)).first()
                if row is None:
                    raise LookupError(name)
                row.address = new_address
                row.last_ok_at = now
                row.last_error = ""
                row.last_error_at = None
                row.heard_from = ""
                row.heard_from_at = None
                db.add(row)
                db.commit()
                db.refresh(row)
                db.expunge(row)
            reg = RemoteAgentRegistry(self.engine)
            rec = reg.get(name)
            if rec is not None:
                patch_kwargs: dict[str, Any] = {"base_url": door_url(new_address)}
                if my_address:
                    patch_kwargs["inbound_url"] = inbound_url(my_address, name)
                reg.update(name, **patch_kwargs)
            return row

    def remove(self, name: str) -> bool:
        """End a pairing here: its record, its tokens and its remote agent."""
        with _LOCK:
            peer = self.get(name)
            if peer is None:
                return False
            self._remove_parts(peer)
            return True

    def _remove_parts(self, peer: PeerRecord) -> None:
        from ..agents.remote import RemoteAgentRegistry

        reg = RemoteAgentRegistry(self.engine)
        rec = reg.get(peer.name)
        if rec is not None:
            for key in (rec.inbound_secret_name, rec.secret_name):
                if key:
                    self._forget(key)
            reg.remove(peer.name)
        for key in (peer.in_secret, peer.out_secret):
            if key:
                self._forget(key)
        with session_scope(self.engine) as db:
            row = db.get(PeerRecord, peer.id)
            if row is not None:
                db.delete(row)
                db.commit()

    def _forget(self, key: str) -> None:
        try:
            self.secrets.delete(key)
        except Exception:  # noqa: BLE001 — an absent secret is fine
            pass

    def _touch(self, peer_id: str, **fields: Any) -> None:
        try:
            with session_scope(self.engine) as db:
                row = db.get(PeerRecord, peer_id)
                if row is None:
                    return
                for key, value in fields.items():
                    setattr(row, key, value)
                db.add(row)
                db.commit()
        except Exception:  # noqa: BLE001 — bookkeeping only
            log.warning("paired computer: could not record what happened", exc_info=True)

    def note_heard(self, peer_id: str, source: str | None = None) -> None:
        """The peer reached this computer (a task, an answer). v1.509.0 (F6):
        with ``source`` (the TCP client's host), a request from another
        address than the one the pairing keeps is recorded as
        ``heard_from`` (and cleared once it comes from that address again);
        the pairing's address itself never changes here."""
        if source is None:
            self._touch(peer_id, last_heard_at=utcnow())
            return
        from ..agents.task_door import address_host, came_from_elsewhere, plain_address

        now = utcnow()
        try:
            peer = self.get_by_id(peer_id)
        except Exception:  # noqa: BLE001 — bookkeeping only
            peer = None
        if peer is None:
            return
        if came_from_elsewhere(source, peer.address):
            self._touch(peer_id, last_heard_at=now, heard_from=plain_address(source), heard_from_at=now)
        elif peer.heard_from and plain_address(source) == address_host(peer.address):
            self._touch(peer_id, last_heard_at=now, heard_from="", heard_from_at=None)
        else:
            self._touch(peer_id, last_heard_at=now)

    def note_ok(self, peer_id: str) -> None:
        """The peer answered this computer."""
        self._touch(peer_id, last_ok_at=utcnow(), last_error="", last_error_at=None)

    def note_error(self, peer_id: str, words: str) -> None:
        """The peer did not answer this computer, and why."""
        self._touch(peer_id, last_error=str(words or "")[:300], last_error_at=utcnow())

    def note_heard_by_remote(self, remote_name: str, source: str | None = None) -> None:
        """The remote agent ``remote_name`` messaged back: when it is a paired
        computer, it was heard from (from ``source``, see :meth:`note_heard`).
        Never raises."""
        try:
            peer = self.get(remote_name)
        except Exception:  # noqa: BLE001
            peer = None
        if peer is not None:
            self.note_heard(peer.id, source)


def iso(value: Any) -> str | None:
    """A stored time as an ISO string with its zone (SQLite drops it)."""
    if value is None:
        return None
    try:
        if value.tzinfo is None:
            from datetime import timezone

            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    except Exception:  # noqa: BLE001
        return None


def peer_view(peer: PeerRecord) -> dict[str, Any]:
    """What a screen may see of a pairing: never a token or a vault key."""
    return {
        "name": peer.name,
        "their_name": peer.their_name,
        "address": peer.address,
        "paired_at": iso(peer.paired_at),
        "last_ok_at": iso(peer.last_ok_at),
        "last_heard_at": iso(peer.last_heard_at),
        "last_error": peer.last_error or "",
        "last_error_at": iso(peer.last_error_at),
        # v1.509.0 (F6): where it last reached this computer from, when that
        # is not the address it was paired at ("" otherwise).
        "heard_from": peer.heard_from or "",
        "heard_from_at": iso(peer.heard_from_at) if peer.heard_from else None,
        # Next leaps 41-a: what it may do HERE (each switch, its folders), the
        # one line that says so, what IT lets THIS computer do (its last
        # answer, a cache only), and the once-note for a pairing from before
        # the switches (D-41.1).
        **_allows_view(peer),
        # Next leaps 42-b: this computer's own choice, "Send it my queued
        # tasks when it is free" (off until the card's press).
        "send_queued": bool(getattr(peer, "send_queued", False)),
    }


def _allows_view(peer: PeerRecord) -> dict[str, Any]:
    from .allows import KEPT_TASKS, KEPT_TASKS_WORDS, allows_of, may_line, they_allow_of, they_line

    allows = allows_of(peer)
    they = they_allow_of(getattr(peer, "they_allow_json", None))
    kept = (getattr(peer, "kept_note", "") or "") == KEPT_TASKS
    return {
        "allows": allows,
        "may_line": may_line(peer.name, allows),
        "they_allow": they,
        "they_line": they_line(peer.name, they),
        "kept_note": KEPT_TASKS_WORDS if kept else "",
    }


def store_for(platform: Any) -> PeerStore:
    """The platform's one :class:`PeerStore`."""
    store = getattr(platform, "_peer_store", None)
    if isinstance(store, PeerStore) and store.engine is platform.engine:
        return store
    store = PeerStore(platform.engine, platform.secrets, platform.config.home)
    try:
        setattr(platform, "_peer_store", store)
    except Exception:  # noqa: BLE001
        pass
    return store


def is_paired_remote(platform: Any, remote_name: str) -> bool:
    """Is ``remote_name`` the remote agent a pairing made? Never raises."""
    try:
        return store_for(platform).get(remote_name) is not None
    except Exception:  # noqa: BLE001
        return False


def is_paired_name(platform: Any, remote_name: str) -> bool:
    """Does a pairing hold ``remote_name`` in any case? A NEW remote agent
    under it would be the same "@name" in chat (mentions are read
    case-insensitively) or would overwrite the pairing's own. Never raises."""
    try:
        wanted = str(remote_name or "").casefold()
        return bool(wanted) and any(p.name.casefold() == wanted for p in store_for(platform).list())
    except Exception:  # noqa: BLE001
        return False
