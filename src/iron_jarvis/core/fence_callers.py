"""A FENCED PROGRAM CANNOT USE IRON JARVIS (29-f, the fence's deputy rule).

A fenced program (``core/procs`` ``low_integrity``) can READ files, the
install token included, and it can use the network. Without this rule it
could hand that token to the daemon on ``127.0.0.1`` and have the daemon
(not fenced) write anywhere for it: a terminal, a tool, a chat. So the
daemon asks, for each request and socket that arrives on a real connection,
WHICH program on this PC holds the other end, and refuses it when that
program is inside a fence Job (``procs.fenced_pids``) — whatever token it
carries (``daemon/auth.HostOriginGuardMiddleware``, HTTP and WebSocket).

* Only while a fenced program can exist (``procs.fence_active``: one is
  running, or the last ended less than ``procs.FENCE_GRACE_S`` ago). A fenced
  program never outlives its Job and its Job never outlives this daemon, so
  at any other time there is nothing to ask and nothing is read.
* Only a real connection is asked about: a peer that is no IP, or port 0
  (Starlette's test client, a call handed in inside this process), is not a
  program on this PC.
* FAIL CLOSED: while fenced programs run, a connection from THIS PC (a
  loopback peer, or the PC's own address) whose holder cannot be told — no
  row in Windows' table, the holder 0 (the program closed it) or no longer
  running, or the table cannot be read — is refused too. Another computer's
  address that has no row here is another computer, decided by the other
  rules as before.

THE CODE HOST (review 2 of 29-f) is a listener of Iron Jarvis's own too:
its token sits in ``<home>/hosted/codehost.json``, which a fenced program can
read, and it starts any program it is told to at Medium. Only the daemon and
the desktop (both Medium) ever connect to it, so it asks a simpler question
before it reads a hello (:func:`below_medium_caller`): does the holder run
below Medium, or can that not be told? Then it is refused.

The holder is read from Windows' own table of connections
(``GetExtendedTcpTable``, IPv4 and IPv6, about a millisecond). Every
function here BLOCKS; the middleware runs it on its own small pool.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import sys
import threading
import time
from typing import Any

from . import procs

log = logging.getLogger(__name__)

#: The daemon's answer to a fenced caller (HTTP 403 ``detail``).
REFUSED = "a fenced program cannot use Iron Jarvis"

_AF_INET = 2
_AF_INET6 = 23
_TCP_TABLE_OWNER_PID_CONNECTIONS = 4
_NO_ERROR = 0
_ERROR_INSUFFICIENT_BUFFER = 122
_TCP_STATE_CLOSED = 1
_TCP_STATE_ESTAB = 5
_TCP_STATE_TIME_WAIT = 11

#: Short TTL for caching local interface IP addresses on this PC (C8-C5).
_LOCAL_IPS_TTL_S = 10.0
_LOCAL_IPS_LOCK = threading.Lock()
_LOCAL_IPS_CACHE: "tuple[float, frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]] | None" = None


class TableUnreadable(OSError):
    """Windows' table of connections could not be read."""


_API: "list[Any]" = []


def _api() -> Any:
    if _API:
        return _API[0]
    import ctypes
    from ctypes import wintypes as w

    ip = ctypes.WinDLL("iphlpapi", use_last_error=True)
    fn = ip.GetExtendedTcpTable
    fn.restype = w.DWORD
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD), w.BOOL, w.ULONG, ctypes.c_int, w.ULONG]

    class Row4(ctypes.Structure):
        _fields_ = [("state", w.DWORD), ("local_addr", w.DWORD), ("local_port", w.DWORD),
                    ("remote_addr", w.DWORD), ("remote_port", w.DWORD), ("pid", w.DWORD)]

    class Row6(ctypes.Structure):
        _fields_ = [("local_addr", ctypes.c_ubyte * 16), ("local_scope", w.DWORD), ("local_port", w.DWORD),
                    ("remote_addr", ctypes.c_ubyte * 16), ("remote_scope", w.DWORD), ("remote_port", w.DWORD),
                    ("state", w.DWORD), ("pid", w.DWORD)]

    _API.append((ctypes, w, fn, Row4, Row6))
    return _API[0]


def _rows(family: int) -> list[Any]:
    ctypes, w, fn, Row4, Row6 = _api()
    size = w.DWORD(0)
    for _ in range(4):
        buf = ctypes.create_string_buffer(max(int(size.value), 4) + 8192)
        size = w.DWORD(len(buf))
        rc = int(fn(buf, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_CONNECTIONS, 0))
        if rc == _ERROR_INSUFFICIENT_BUFFER:
            continue
        if rc != _NO_ERROR:
            raise TableUnreadable(f"GetExtendedTcpTable answered {rc}")
        n = int(w.DWORD.from_buffer(buf).value)
        row = Row4 if family == _AF_INET else Row6
        # MIB_TCP(6)TABLE_OWNER_PID: dwNumEntries, then the rows (DWORD aligned).
        offset = ctypes.sizeof(w.DWORD)
        if offset + n * ctypes.sizeof(row) > len(buf):
            raise TableUnreadable("the table is larger than its buffer")
        return list((row * n).from_buffer(buf, offset))
    raise TableUnreadable("the table kept growing")


def _port(raw: int) -> int:
    return socket.ntohs(int(raw) & 0xFFFF)


def _ip(text: Any) -> "ipaddress.IPv4Address | ipaddress.IPv6Address | None":
    h = str(text or "").strip().strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def _ip_from_row_addr(family: int, raw_addr: Any) -> "ipaddress.IPv4Address | ipaddress.IPv6Address":
    if family == _AF_INET:
        return ipaddress.ip_address(socket.inet_ntoa(int(raw_addr).to_bytes(4, "little")))
    addr6 = ipaddress.ip_address(bytes(raw_addr))
    return getattr(addr6, "ipv4_mapped", None) or addr6


def _windows_adapter_ipv4s() -> "set[ipaddress.IPv4Address]":
    """Best-effort enumeration of every IPv4 interface address on Windows via
    ``iphlpapi.GetIpAddrTable`` (covers Wi-Fi, Ethernet, Tailscale/VPN NICs)."""
    out: set[ipaddress.IPv4Address] = set()
    if sys.platform != "win32":
        return out
    try:
        import ctypes
        from ctypes import wintypes as w

        iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
        fn = iphlp.GetIpAddrTable
        fn.restype = w.DWORD
        fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.ULONG), w.BOOL]

        class _MibIpAddrRow(ctypes.Structure):
            _fields_ = [
                ("addr", w.DWORD),
                ("index", w.DWORD),
                ("mask", w.DWORD),
                ("bcast", w.DWORD),
                ("reasm", w.DWORD),
                ("unused1", w.USHORT),
                ("wtype", w.USHORT),
            ]

        size = w.ULONG(0)
        for _ in range(4):
            buf = ctypes.create_string_buffer(max(int(size.value), 4) + 1024)
            size = w.ULONG(len(buf))
            rc = int(fn(buf, ctypes.byref(size), False))
            if rc == _ERROR_INSUFFICIENT_BUFFER:
                continue
            if rc != _NO_ERROR:
                break
            n = int(w.DWORD.from_buffer(buf).value)
            offset = ctypes.sizeof(w.DWORD)
            if offset + n * ctypes.sizeof(_MibIpAddrRow) > len(buf):
                break
            for row in (_MibIpAddrRow * n).from_buffer(buf, offset):
                ip = ipaddress.ip_address(socket.inet_ntoa(int(row.addr).to_bytes(4, "little")))
                if not ip.is_unspecified:
                    out.add(ip)
            break
    except Exception:  # noqa: BLE001 — fall back to getaddrinfo results
        pass
    return out


def _local_ips() -> "frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]":
    """Briefly cached set of every IP address assigned to a local network
    interface on this PC (C8-C5). Never raises."""
    global _LOCAL_IPS_CACHE
    now = time.monotonic()
    with _LOCAL_IPS_LOCK:
        cached = _LOCAL_IPS_CACHE
        if cached is not None and now - cached[0] < _LOCAL_IPS_TTL_S:
            return cached[1]
    found: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set(_windows_adapter_ipv4s())
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ip = _ip(info[4][0])
            if ip is not None and not ip.is_unspecified:
                found.add(ip)
    except OSError:
        pass
    frozen = frozenset(found)
    with _LOCAL_IPS_LOCK:
        _LOCAL_IPS_CACHE = (now, frozen)
    return frozen


def holder_of(
    peer_host: Any,
    peer_port: int,
    server_port: int,
    server_host: Any = None,
) -> "int | None":
    """The id of the process on THIS PC that holds the client end of the
    connection ``peer_host:peer_port`` -> ``[server_host]:server_port``
    (0: Windows names no holder, the program closed it), or None when this PC
    has no such connection (another computer's). Raises :class:`TableUnreadable`.
    BLOCKING."""
    peer = _ip(peer_host)
    if peer is None or not peer_port:
        return None
    raw_host = str(peer_host or "").strip().strip("[]").split("%", 1)[0]
    target_remote = _ip(server_host)
    require_remote = target_remote is not None and not target_remote.is_unspecified
    families = [_AF_INET, _AF_INET6] if peer.version == 4 else [_AF_INET6]
    best_rank: tuple[int, int, int] | None = None
    best_pid: int | None = None
    for family in families:
        for r in _rows(family):
            if _port(r.local_port) != int(peer_port) or _port(r.remote_port) != int(server_port):
                continue
            local = _ip_from_row_addr(family, r.local_addr)
            if not (local == peer or str(local) == raw_host):
                continue
            # C8-C5: filter remote_addr when server_host is specific, when
            # server_host is a wildcard listener (0.0.0.0 / :: -> remote must
            # be a local address on this PC, never an unrelated external host),
            # or when peer is loopback (whose remote must also be loopback).
            remote = _ip_from_row_addr(family, r.remote_addr)
            if require_remote and remote != target_remote:
                continue
            if not require_remote:
                if target_remote is not None and target_remote.is_unspecified:
                    if not (remote.is_loopback or remote == peer or remote in _local_ips()):
                        continue
                elif peer.is_loopback and not remote.is_loopback:
                    continue
            pid = int(r.pid)
            state = int(getattr(r, "state", 0) or 0)
            rank = (
                1 if pid > 0 else 0,
                1 if state == _TCP_STATE_ESTAB else 0,
                1 if state not in (_TCP_STATE_TIME_WAIT, _TCP_STATE_CLOSED) else 0,
            )
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_pid = pid
                if rank == (1, 1, 1):
                    return best_pid
    return best_pid


def _this_pc(peer: Any, server_host: Any) -> bool:
    if peer is None:
        return False
    if peer.is_loopback or peer.is_unspecified:
        return True
    own = _ip(server_host)
    if own is not None and own == peer:
        return True
    # C8-C5: wildcard listeners (0.0.0.0 / ::) and multi-homed hosts (e.g.
    # Wi-Fi -> Tailscale NIC) must still recognize every local NIC IP on this PC.
    return peer in _local_ips()


def is_fenced_caller(peer_host: Any, peer_port: Any, server_host: Any, server_port: Any) -> bool:
    """True when the program on the other end of this connection must be
    refused as fenced (the module's rules). Off Windows, while no fenced
    program can exist, and for anything that is not a real connection:
    False. BLOCKING; never raises."""
    if sys.platform != "win32":
        return False
    try:
        pport, sport = int(peer_port or 0), int(server_port or 0)
    except (TypeError, ValueError):
        return False
    peer = _ip(peer_host)
    if peer is None or not pport or not sport:
        return False
    if not procs.fence_active():
        return False
    # The fenced programs FIRST: the connection was made before this call,
    # so its holder (if fenced and still running) is already a member now.
    fenced = procs.fenced_pids()
    this_pc = _this_pc(peer, server_host)
    try:
        pid = holder_of(peer_host, pport, sport, server_host)
    except Exception:  # noqa: BLE001 — cannot tell who: closed for this PC
        log.warning("who holds a connection could not be read", exc_info=True)
        return this_pc
    if pid is None:
        return this_pc
    if pid in fenced:
        return True
    if not pid:
        return this_pc
    if not procs.pid_running(pid):
        return this_pc
    return False


#: H-40 part B: why :func:`below_medium_why` refuses ("" = served).
BELOW_MEDIUM = "below"
HOLDER_UNKNOWN = "unknown"


def below_medium_why(peer_host: Any, peer_port: Any, server_port: Any) -> str:
    """:func:`below_medium_caller` with its reason: ``BELOW_MEDIUM`` when the
    holder's level was read and is below Medium, ``HOLDER_UNKNOWN`` when the
    holder or its level could not be told, "" when it is served. Off
    Windows: "". BLOCKING; never raises."""
    if sys.platform != "win32":
        return ""
    try:
        pport, sport = int(peer_port or 0), int(server_port or 0)
        pid = holder_of(peer_host, pport, sport)
    except Exception:  # noqa: BLE001 — cannot tell who: refused
        log.warning("who holds a connection could not be read", exc_info=True)
        return HOLDER_UNKNOWN
    if not pid:
        return HOLDER_UNKNOWN
    level = procs.integrity_of(pid)
    if level is None:
        return HOLDER_UNKNOWN
    return BELOW_MEDIUM if level < procs.MEDIUM_INTEGRITY_RID else ""


def below_medium_caller(peer_host: Any, peer_port: Any, server_port: Any) -> bool:
    """True when the program on THIS PC holding the other end of a loopback
    connection runs below Windows' Medium level (every fenced program is
    Low, and so is what it starts), or when that cannot be told: no row in
    Windows' table, the holder 0 or gone, its level unreadable, the table
    unreadable. For a listener that only Iron Jarvis's own Medium programs
    use (the code host: the daemon and the desktop), so it fails closed and
    needs no fence Job list. Off Windows: False. BLOCKING; never raises."""
    return bool(below_medium_why(peer_host, peer_port, server_port))


def scope_is_fenced_caller(scope: Any) -> bool:
    """:func:`is_fenced_caller` for an ASGI scope (HTTP or WebSocket).
    BLOCKING; never raises."""
    try:
        client = scope.get("client") or ("", 0)
        server = scope.get("server") or ("", 0)
        return is_fenced_caller(client[0], client[1], server[0], server[1])
    except Exception:  # noqa: BLE001 — cannot tell: closed while fenced programs run
        log.warning("a caller could not be checked for the fence", exc_info=True)
        return sys.platform == "win32" and procs.fence_active()


__all__ = ["BELOW_MEDIUM", "HOLDER_UNKNOWN", "REFUSED", "TableUnreadable", "below_medium_caller", "below_medium_why",
           "holder_of", "is_fenced_caller",
           "scope_is_fenced_caller"]
