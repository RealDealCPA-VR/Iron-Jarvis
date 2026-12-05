"""A scratch daemon for ``e2e/phone-door.spec.ts`` (next leaps 11-a).

The real ``ironjarvis serve``, with three test-only changes made in this
process before it starts, so a browser on this PC can stand in for a phone:

* loopback counts as the allowed network (``phone/network.ALLOWED_NETWORKS``),
  so the door serves a request from 127.0.0.1 to 127.0.0.1;
* this PC's "Tailscale addresses" are 127.0.0.1 (``POST /phone/code`` needs
  one);
* the door listens on 127.0.0.1 only (``phone/door._bind``), so the run never
  opens a port to the network or raises a firewall prompt.

Usage: ``python e2e/phone-door-daemon.py <root> <port>``. The spec starts it
with its own root and ports, its own token and no provider or media keys.
"""

from __future__ import annotations

import ipaddress
import socket
import sys


def _loopback_bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", int(port)))
        sock.listen(64)
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


def main() -> None:
    root, port = sys.argv[1], sys.argv[2]
    from iron_jarvis.phone import door as PD
    from iron_jarvis.phone import network as N

    N.ALLOWED_NETWORKS = (*N.ALLOWED_NETWORKS, ipaddress.ip_network("127.0.0.0/8"))
    N.tailscale_addresses = lambda: ["127.0.0.1"]
    PD._bind = _loopback_bind

    from iron_jarvis.daemon.cli import app

    app(args=["serve", "--root", root, "--port", port], prog_name="ironjarvis")


if __name__ == "__main__":
    main()
