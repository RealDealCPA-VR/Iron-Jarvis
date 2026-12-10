"""Next leaps 07-c: under Local only the Jarvis browser opens only this PC and
your own network.

* An address outside this PC and the network is refused in words BEFORE Edge
  starts, with no card and no site row (judged by name, ``egress``).
* An address on the network opens, in an Edge started behind the refusing
  proxy (``harness/page_browser.refusing_proxy``): its switches send
  everything else to a port that refuses every connection, and the bypass
  list is the agent browser's own.
* Edge restarts when the kind of work changes, and a page another kind of work
  left open is never read from Local only work.
* A schedule's Local only run that uses the Jarvis browser is held to the same.

Only Edge is a stand-in (``FakePageHost``), plus the real ``EdgePageHost``'s
switches, read without starting Edge.
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest

from iron_jarvis.browser.managed_backend import (
    EDGE_ARGS,
    LOCAL_ONLY,
    LOCAL_ONLY_OPEN_FIRST,
    EdgePageHost,
)
from iron_jarvis.harness.page_browser import local_only_bypass
from iron_jarvis.providers import egress
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, FakePageHost, button, close_chat_turn, install, open_chat_turn

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

PUBLIC = "https://mail.example/inbox"
NETWORK = "http://192.168.1.20/status"
PRINTER = "http://printer.lan/jobs"


@pytest.fixture
def jarvis(platform):
    runtime = platform.jarvis_browser
    host = FakePageHost({
        PUBLIC: ("Inbox", "Signed in.", [button("e1", "Archive")]),
        NETWORK: ("Status", "All good on the network.", [button("e2", "Refresh")]),
        PRINTER: ("Jobs", "Two jobs waiting.", []),
    })
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    asked: list = []

    def resolver(req):
        asked.append(req)
        return True

    runtime.approval_resolver = resolver
    open_chat_turn(resolver)
    yield platform, host, asked
    close_chat_turn()
    runtime.backend.shutdown()


def _ctx(platform, tmp_path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id="s-lo", agent_run_id="r-lo", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


async def _call(platform, tmp_path, name, args, *, local: bool):
    token = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=local))
    try:
        return await platform.registry.invoke(
            name, {**args, "browser": "jarvis"}, _ctx(platform, tmp_path), platform.permissions,
            session_allow=[name],
        )
    finally:
        egress.LOCAL_ONLY.reset(token)


def test_an_address_outside_this_pc_and_the_network_is_refused_before_edge_starts(jarvis, tmp_path):
    """MUTATION (red): return "" for an open in ``local_refusal`` -> the site
    is asked about and Edge starts."""
    platform, host, asked = jarvis
    for name in ("browser_navigate", "browser_create_tab"):
        res = asyncio.run(_call(platform, tmp_path, name, {"url": PUBLIC}, local=True))
        assert res.ok is False and res.output == LOCAL_ONLY, res.output
    assert host.started == 0 and host.calls == []
    assert asked == []
    assert platform.jarvis_browser.sites.get("mail.example") is None


def test_an_address_on_the_network_opens_behind_the_refusing_proxy(jarvis, tmp_path):
    """MUTATION (red): start Edge with ``local=False`` in ``_ensure_started``
    -> the host is not in Local only mode."""
    platform, host, asked = jarvis

    async def go():
        nav = await _call(platform, tmp_path, "browser_navigate", {"url": NETWORK}, local=True)
        read = await _call(platform, tmp_path, "browser_read_page", {}, local=True)
        other = await _call(platform, tmp_path, "browser_navigate", {"url": PRINTER}, local=True)
        return nav, read, other

    nav, read, other = asyncio.run(go())
    assert nav.ok, nav.error
    assert read.ok and "All good on the network" in read.output, read.output
    assert other.ok, other.error
    assert host.started == 1 and getattr(host, "local_only", None) is True
    # Asked once per site, by name, as everywhere (D-07.3).
    assert [r for r in asked if "192.168.1.20" in str(getattr(r, "reason", ""))]


def test_edge_restarts_when_the_kind_of_work_changes_and_never_reads_the_other_kinds_page(jarvis, tmp_path):
    """MUTATION (red): answer "" for a page read in ``local_refusal`` when
    Edge runs without the proxy -> the public page is read from Local only
    work."""
    platform, host, _asked = jarvis

    async def go():
        out = []
        out.append(await _call(platform, tmp_path, "browser_navigate", {"url": PUBLIC}, local=False))
        out.append(await _call(platform, tmp_path, "browser_read_page", {}, local=True))
        out.append(await _call(platform, tmp_path, "browser_click", {"target": {"element_id": "e1"}}, local=True))
        return out

    opened, read, click = asyncio.run(go())
    assert opened.ok, opened.error
    assert getattr(host, "local_only", None) is False and host.started == 1
    reads_before = [c for c in host.calls if c[0] == "read_page"]
    assert read.ok is False and read.output == LOCAL_ONLY_OPEN_FIRST, read.output
    assert click.ok is False and LOCAL_ONLY_OPEN_FIRST in (click.output or ""), click.output
    assert [c for c in host.calls if c[0] in ("read_page", "click")] == reads_before
    # Local only work opening a page on the network restarts Edge behind the
    # proxy (the other work's tabs go with it); then other work restarts it
    # without.
    nav = asyncio.run(_call(platform, tmp_path, "browser_navigate", {"url": NETWORK}, local=True))
    assert nav.ok, nav.error
    assert host.started == 2 and host.local_only is True
    back = asyncio.run(_call(platform, tmp_path, "browser_navigate", {"url": PUBLIC}, local=False))
    assert back.ok, back.error
    assert host.started == 3 and host.local_only is False


def test_the_status_still_answers_under_local_only(jarvis, tmp_path):
    platform, host, _asked = jarvis
    res = asyncio.run(_call(platform, tmp_path, "browser_get_status", {}, local=True))
    assert res.ok, res.error
    assert host.started == 0


def test_edges_switches_send_everything_else_to_a_port_that_refuses(tmp_path):
    """The real ``EdgePageHost``: under Local only its switches are the agent
    browser's refusing proxy; the port refuses a connection; the socket is let
    go when Edge is gone. Not under Local only, no proxy at all. MUTATION
    (red): drop ``refusing_proxy`` from ``launch_args``."""
    plain = EdgePageHost(edge="edge.exe", profile=Path(tmp_path / "p"), reader="")
    assert plain.launch_args() == list(EDGE_ARGS)
    local = EdgePageHost(edge="edge.exe", profile=Path(tmp_path / "p"), reader="", local_only=True)
    args = local.launch_args()
    proxy = [a for a in args if a.startswith("--proxy-server=http://127.0.0.1:")]
    assert len(proxy) == 1, args
    assert f"--proxy-bypass-list={local_only_bypass()}" in args
    port = int(proxy[0].rsplit(":", 1)[1])
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(2.0)
    try:
        with pytest.raises(OSError):
            probe.connect(("127.0.0.1", port))
    finally:
        probe.close()
    held = local._refuser
    assert held is not None
    local.kill()
    assert local._refuser is None and held.fileno() == -1


def test_a_schedules_local_only_run_is_held_to_the_same(tmp_path):
    """A schedule that uses the Jarvis browser and runs Local only: its
    agent's open of a public address is refused before Edge starts, even on
    a site that may run with nobody there."""
    from .test_leap07c_free_browsing import _call as call
    from .test_leap07c_free_browsing import ledger, run
    from iron_jarvis.daemon.app import create_app

    platform = create_app(str(tmp_path / "home")).state.platform
    host = FakePageHost({PUBLIC: ("Inbox", "Signed in.", [])})
    install(platform.jarvis_browser.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    try:
        platform.scheduler.add_task("lo", "0 7 * * *", kind="task", payload={
            "task": "Look at my inbox", "browser": "jarvis", "local_only": True,
        })
        row = run(platform, "lo", [[call("n1", "browser_navigate", url=PUBLIC)]])
        (nav,) = ledger(platform, row.id)
        assert nav.ok is False and nav.output.startswith(LOCAL_ONLY), nav.output
        assert host.started == 0 and host.calls == []
    finally:
        platform.jarvis_browser.backend.shutdown()
