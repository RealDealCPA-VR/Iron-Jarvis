"""Fast-path daemon ``serve`` runner — skips Typer/Rich/CLI imports at boot.

The packaged Electron shell always spawns::

    ironjarvis.exe serve --host <host> --port <port> --root <root>

Routing that through ``daemon/cli.py`` eagerly imported Typer, Rich (~230 ms),
``harness_bench``, and the entire CLI command graph before ``serve`` could
even check the port or import ``app.py``. This module holds the shared
preflight + uvicorn bootstrap used by both the frozen fast path in
``packaging/ironjarvis_entry.py`` and ``daemon/cli.py:serve``.
"""

from __future__ import annotations

import errno
import ipaddress
import json
import os
import socket
import sys
import urllib.request
from pathlib import Path


def _can_connect(family: int, addr: tuple) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex(addr) == 0
    except OSError:
        return False


def _port_in_use(host: str, port: int) -> bool:
    """True if something is already listening on host:port (a running daemon).

    C3-C1: probes both IPv4 and IPv6 when *host* is a wildcard/localhost or
    resolves to multiple address families, and uses ``AF_INET6`` for literal
    IPv6 hosts so an IPv6-only listener is detected reliably.
    """
    h = (host or "").strip().strip("[]")
    if h in ("", "0.0.0.0", "::", "localhost"):
        if _can_connect(socket.AF_INET, ("127.0.0.1", port)):
            return True
        if socket.has_ipv6 and _can_connect(socket.AF_INET6, ("::1", port)):
            return True
        return False
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        try:
            infos = socket.getaddrinfo(h, port, 0, socket.SOCK_STREAM)
        except OSError:
            return False
        seen: set[tuple[int, tuple]] = set()
        for family, _socktype, _proto, _canon, sockaddr in infos:
            if family not in (socket.AF_INET, socket.AF_INET6):
                continue
            key = (family, sockaddr)
            if key in seen:
                continue
            seen.add(key)
            if _can_connect(family, sockaddr):
                return True
        return False
    if ip.version == 6:
        return bool(socket.has_ipv6 and _can_connect(socket.AF_INET6, (h, port)))
    return _can_connect(socket.AF_INET, (h, port))


def _is_loopback_host(host: str) -> bool:
    """True when *host* is this PC's own loopback: ``localhost``, 127.0.0.0/8
    or ``::1`` (v1.502.0, north-star 2.15)."""
    h = (host or "").strip().lower().strip("[]")
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def _is_ironjarvis_daemon(host: str, port: int) -> bool:
    """True only if the listener on host:port is actually an Iron Jarvis daemon
    (probes the auth-exempt /health)."""
    h = (host or "").strip().strip("[]")
    url_host = f"[{h}]" if ":" in h else h
    try:
        req = urllib.request.Request(f"http://{url_host}:{port}/health")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return isinstance(data, dict) and data.get("status") == "ok" and "version" in data
    except Exception:  # noqa: BLE001 — any failure = not our daemon
        return False


def _bind_dual_stack(port: int) -> socket.socket:
    """C3-C1: open a dual-stack IPv6+IPv4 listening socket on ``[::]:port``
    (``IPV6_V6ONLY=0``), with graceful fallback to IPv4 ``0.0.0.0:port`` when
    IPv6 dual-stack is unavailable on this host. Mirrors ``PhoneDoor._bind()``."""
    v6_unsupported = {
        getattr(errno, name, None)
        for name in (
            "EAFNOSUPPORT", "EPROTONOSUPPORT", "EOPNOTSUPP", "ENOPROTOOPT", "EINVAL",
            "WSAEAFNOSUPPORT", "WSAEPROTONOSUPPORT", "WSAEOPNOTSUPP", "WSAENOPROTOOPT", "WSAEINVAL",
        )
    } - {None}

    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        sock6: socket.socket | None = None
        try:
            sock6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            if os.name == "nt":
                sock6.setsockopt(
                    socket.SOL_SOCKET,
                    getattr(socket, "SO_EXCLUSIVEADDRUSE", 0) or socket.SO_REUSEADDR,
                    1,
                )
            else:
                sock6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock6.bind(("::", int(port)))
            sock6.listen(128)
            sock6.setblocking(False)
            return sock6
        except OSError as exc:
            if sock6 is not None:
                try:
                    sock6.close()
                except OSError:
                    pass
            if exc.errno not in v6_unsupported:
                raise

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(
                socket.SOL_SOCKET,
                getattr(socket, "SO_EXCLUSIVEADDRUSE", 0) or socket.SO_REUSEADDR,
                1,
            )
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", int(port)))
        sock.listen(128)
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


def _home_for(root: str) -> Path:
    """The state home for a root — WITHOUT building the platform."""
    from ..core.config import resolve_home

    return resolve_home(root)


def run_serve(
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    root: str = ".",
    git_native: bool = False,
    port_in_use: object = None,
    is_loopback_host: object = None,
    is_ironjarvis_daemon: object = None,
    home_for: object = None,
) -> int:
    """Execute the daemon ``serve`` lifecycle and return the process exit code."""
    import uvicorn

    from .auth import auth_enabled

    # C4-4C-7: normalize bracketed IPv6 host literals (e.g. "[::]" -> "::",
    # "[::1]" -> "::1") once so wildcard preflight, dual-stack bind, and
    # uvicorn.run all behave identically.
    norm_host = (host or "").strip().strip("[]")
    _loopback = is_loopback_host if callable(is_loopback_host) else _is_loopback_host
    _in_use = port_in_use if callable(port_in_use) else _port_in_use
    _is_ours = is_ironjarvis_daemon if callable(is_ironjarvis_daemon) else _is_ironjarvis_daemon
    _resolve_home = home_for if callable(home_for) else _home_for

    if not _loopback(norm_host) and not auth_enabled():
        print(
            f"Iron Jarvis did not start: it would listen on {norm_host or 'every address'}, "
            "where other computers can reach it, and no token is set, so anyone "
            "there could use it. Set IRONJARVIS_TOKEN to a long random value "
            "first (PowerShell: $env:IRONJARVIS_TOKEN = \"<your value>\"), or "
            "start it on this PC only with --host 127.0.0.1.",
            file=sys.stderr,
            flush=True,
        )
        return 2

    if norm_host in ("0.0.0.0", "", "::"):
        probes = ["127.0.0.1", "::1"] if socket.has_ipv6 else ["127.0.0.1"]
    else:
        probes = [norm_host]
    for probe in probes:
        if _in_use(probe, port):
            if _is_ours(probe, port):
                url_host = f"[{probe.strip('[]')}]" if ":" in probe else probe
                print(
                    f"Iron Jarvis is already running on http://{url_host}:{port} "
                    "— not starting a second instance.",
                    flush=True,
                )
                return 75
            print(
                f"Port {port} on {norm_host} is in use by another program. Iron Jarvis "
                "needs this port — close the other program (or set IJ_DAEMON_PORT) and retry.",
                flush=True,
            )
            return 1

    resolved_root = str(Path(root).resolve())
    os.environ["IRONJARVIS_ROOT"] = resolved_root
    home = _resolve_home(resolved_root)
    fresh = not home.exists() or not any(home.iterdir())
    print(f"State home {home}" + ("  (new/empty)" if fresh else ""), flush=True)

    from ..core.home_lock import HomeLockHeld, acquire as _acquire_home

    try:
        _acquire_home(home, port=port)
    except HomeLockHeld as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1

    if git_native:
        os.environ["IRONJARVIS_GIT_NATIVE"] = "1"

    from ..core.logging import install_noise_filters, uvicorn_log_config
    from .app import create_app

    install_noise_filters()
    app = create_app(resolved_root)
    if norm_host in ("0.0.0.0", "::", ""):
        sock = _bind_dual_stack(port)
        try:
            config = uvicorn.Config(
                app,
                host=norm_host or "0.0.0.0",
                port=port,
                timeout_graceful_shutdown=1.0,
                log_config=uvicorn_log_config(),
                ws_per_message_deflate=False,
            )
            uvicorn.Server(config).run(sockets=[sock])
        finally:
            try:
                sock.close()
            except OSError:
                pass
    else:
        uvicorn.run(
            app,
            host=norm_host,
            port=port,
            timeout_graceful_shutdown=1.0,
            log_config=uvicorn_log_config(),
            ws_per_message_deflate=False,
        )
    return 0
