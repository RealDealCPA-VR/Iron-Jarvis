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

import ipaddress
import json
import os
import socket
import sys
import urllib.request
from pathlib import Path


def _port_in_use(host: str, port: int) -> bool:
    """True if something is already listening on host:port (a running daemon)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            return s.connect_ex((host, port)) == 0
        except OSError:
            return False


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
    try:
        req = urllib.request.Request(f"http://{host}:{port}/health")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return isinstance(data, dict) and data.get("status") == "ok" and "version" in data
    except Exception:  # noqa: BLE001 — any failure = not our daemon
        return False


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
) -> int:
    """Execute the daemon ``serve`` lifecycle and return the process exit code."""
    import uvicorn

    from .auth import auth_enabled

    if not _is_loopback_host(host) and not auth_enabled():
        print(
            f"Iron Jarvis did not start: it would listen on {host or 'every address'}, "
            "where other computers can reach it, and no token is set, so anyone "
            "there could use it. Set IRONJARVIS_TOKEN to a long random value "
            "first (PowerShell: $env:IRONJARVIS_TOKEN = \"<your value>\"), or "
            "start it on this PC only with --host 127.0.0.1.",
            file=sys.stderr,
            flush=True,
        )
        return 2

    probe = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    if _port_in_use(probe, port):
        if _is_ironjarvis_daemon(probe, port):
            print(
                f"Iron Jarvis is already running on http://{probe}:{port} "
                "— not starting a second instance.",
                flush=True,
            )
            return 75
        print(
            f"Port {port} on {host} is in use by another program. Iron Jarvis "
            "needs this port — close the other program (or set IJ_DAEMON_PORT) and retry.",
            flush=True,
        )
        return 1

    resolved_root = str(Path(root).resolve())
    os.environ["IRONJARVIS_ROOT"] = resolved_root
    home = _home_for(resolved_root)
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
    uvicorn.run(
        create_app(resolved_root),
        host=host,
        port=port,
        timeout_graceful_shutdown=1.0,
        log_config=uvicorn_log_config(),
        ws_per_message_deflate=False,
    )
    return 0
