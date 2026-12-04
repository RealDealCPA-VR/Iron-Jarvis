"""Your phone (next leaps 11-a, D-11.1): where a paired phone may reach this PC.

  N1 off by default: the setting starts off and the door has no listener.
  N2 on: the door listens on its own port and serves a request over a real
     socket; turned off, the listener closes.
  N3 a port that is taken, or one of Iron Jarvis's own, is said in words.
  N4 an address outside the allowed network (Tailscale's 100.64.0.0/10) is
     refused, at either end of the socket, and a header cannot claim one.

The door here listens on 127.0.0.1 only (``_bind`` is swapped for a loopback
one, so no test opens a port to the network or raises a firewall prompt),
and loopback stands in for the allowed network in N2 only.
"""

from __future__ import annotations

import ipaddress
import socket

import httpx
import pytest

from iron_jarvis.core.config import Config
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import door as PD
from iron_jarvis.phone import network as N
from iron_jarvis.phone.door import PhoneDoor

INSTALL = "install-word-for-the-phone-tests"


def _loopback_bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", int(port)))
    sock.listen(8)
    sock.setblocking(False)
    return sock


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _listening(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    monkeypatch.setattr(PD, "_bind", _loopback_bind)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    ticks: list[tuple] = []
    door = PhoneDoor(platform, app, tick=lambda *a: ticks.append(a))
    platform.phone_door = door
    yield app, door, ticks


def test_the_setting_starts_off(setup):
    app, _door, _ticks = setup
    assert Config.model_fields["phone_access"].default is False
    assert Config.model_fields["phone_port"].default == 8789
    assert app.state.platform.config.phone_access is False  # a fresh install


async def test_off_means_no_listener(setup, monkeypatch):
    app, door, ticks = setup
    port = _free_port()
    monkeypatch.setattr(app.state.platform.config, "phone_port", port)
    await door.apply()
    assert not door.running and not _listening(port)
    assert ticks[-1] == ("phone_door", None)  # no health row while off


async def test_on_listens_and_serves_then_off_closes_it(setup, monkeypatch):
    app, door, ticks = setup
    cfg = app.state.platform.config
    port = _free_port()
    monkeypatch.setattr(cfg, "phone_port", port)
    monkeypatch.setattr(cfg, "phone_access", True)
    monkeypatch.setattr(N, "ALLOWED_NETWORKS", (ipaddress.ip_network("127.0.0.0/8"),))
    try:
        await door.apply()
        assert door.running and door.port == port and door.error == ""
        assert ticks[-1] == ("phone_door", True)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as c:
            r = await c.get("/pair")
            assert r.status_code == 200 and "Code from your PC" in r.text
            no = await c.get("/api/health")
            assert no.status_code == 401
        monkeypatch.setattr(cfg, "phone_access", False)
        await door.apply()
        assert not door.running and not _listening(port)
    finally:
        await door.stop()


async def test_a_taken_port_is_said_in_words(setup, monkeypatch):
    app, door, ticks = setup
    cfg = app.state.platform.config
    holder = _loopback_bind(0)
    port = holder.getsockname()[1]
    monkeypatch.setattr(cfg, "phone_port", port)
    monkeypatch.setattr(cfg, "phone_access", True)
    try:
        await door.apply()
        assert not door.running
        assert f"Another program is using port {port}" in door.error
        assert ticks[-1][0] == "phone_door" and ticks[-1][1] is False
        assert door.view()["error"] == door.error
    finally:
        holder.close()
        await door.stop()


@pytest.mark.parametrize("port", [8787, 8788, 8765, 80, "x"])
def test_iron_jarvis_own_ports_and_bad_ports_are_refused(port):
    assert PD.port_problem(port)
    assert PD.port_problem(8789) == ""


async def test_an_address_off_tailscale_is_refused_at_either_end(setup):
    _app, door, _ticks = setup
    cases = [
        ("192.168.1.20", "100.100.1.1"),  # a home Wi-Fi phone
        ("100.64.0.5", "192.168.1.10"),  # a Tailscale phone on the PC's home address
        ("127.0.0.1", "127.0.0.1"),  # this PC itself
        ("203.0.113.7", "100.100.1.1"),  # the internet
    ]
    for client, server in cases:
        transport = httpx.ASGITransport(app=door, client=(client, 51000))
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{server}:8789") as c:
            r = await c.get("/pair", headers={"X-Forwarded-For": "100.64.0.5", "Host": "100.100.1.1:8789"})
            assert r.status_code == 403, (client, server)
            assert "only through Tailscale" in r.text
            api = await c.get("/api/health")
            assert api.status_code == 403
    assert N.allowed("100.64.0.1") and N.allowed("100.127.255.254")
    assert not N.allowed("100.128.0.1") and not N.allowed("100.63.255.255") and not N.allowed("not-an-ip")
