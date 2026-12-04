"""Next leaps 07-a, in the REAL Microsoft Edge (skipped without Edge and
Playwright's driver, or off Windows).

A scratch home (its own kept profile under ``tmp_path``), a LOCAL test site
(``http.server`` on 127.0.0.1, never the network), no daemon port at all: the
platform is built in-process and its Jarvis browser drives Edge through the
shipped ``ManagedBackend`` (Playwright on its own thread, the page reader in
an isolated world). Through the real registry: the site is asked about once,
the page is read, a button is clicked, a password field is refused and
nothing is typed into it; then the idle close (an injected clock) ends every
process the Jarvis browser started.
"""

from __future__ import annotations

import asyncio
import http.server
import sys
import threading

import pytest

from iron_jarvis.browser import edge_host as EH
from iron_jarvis.browser.managed_backend import reader_path
from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import ToolContext

REAL = pytest.mark.skipif(
    sys.platform != "win32" or not EH.edge_executable() or EH.driver_status()[1] != EH.DRIVER_OK
    or reader_path() is None,
    reason="needs the installed Microsoft Edge, Playwright's driver and the built page reader (Windows)",
)

PAGE = b"""<html><head><title>Shop</title></head><body>
<h1>Shop</h1><p id=out>nothing yet</p>
<button onclick="document.getElementById('out').textContent='added to cart'">Add to cart</button>
<label>Password <input type=password id=pw oninput="document.title='typed '+this.value.length"></label>
</body></html>"""


class _Site:
    def __init__(self) -> None:
        self.hits: list[str] = []
        site = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                site.hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(PAGE)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _alive(pids: list[int]) -> list[int]:
    import psutil

    return [p for p in pids if psutil.pid_exists(p)]


@REAL
@pytest.mark.timeout(240)
def test_real_edge_asks_reads_clicks_refuses_a_password_and_closes_when_idle(tmp_path):
    site = _Site()
    platform = build_platform(str(tmp_path))
    runtime = platform.jarvis_browser
    backend = runtime.backend
    clock = Clock()
    backend._clock = clock
    platform.config.jarvis_browser_access = "interactive"
    asked: list = []

    def resolver(req):
        asked.append(req.reason)
        return True

    runtime.approval_resolver = resolver
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws, session_id="s-real", agent_run_id="r-real",
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )

    async def call(name, args):
        return await platform.registry.invoke(name, args, ctx, platform.permissions, session_allow=[name])

    async def go():
        nav = await call("browser_navigate", {"url": site.base, "browser": "jarvis"})
        assert nav.ok, nav.error
        pids = list(backend._host.pids()) if backend._host is not None else []
        read = await call("browser_read_page", {"browser": "jarvis"})
        assert read.ok, read.error
        add = next(
            e for e in (read.data or {}).get("elements", [])
            if "Add to cart" in str(e.get("name"))
        )
        pw = next(e for e in (read.data or {}).get("elements", []) if e.get("sensitive"))
        click = await call("browser_click", {"target": {"element_id": add["id"]}, "browser": "jarvis"})
        assert click.ok, click.error
        again = await call("browser_read_page", {"browser": "jarvis"})
        typed = await call(
            "browser_type", {"target": {"element_id": pw["id"]}, "text": "abc", "browser": "jarvis"}
        )
        title = await call("browser_get_active_tab", {"browser": "jarvis"})
        clock.now += backend.idle_s + 1
        closed = await backend.idle_check()
        return pids, again, typed, title, closed

    try:
        pids, again, typed, title, closed = asyncio.run(go())
    finally:
        backend.shutdown()
        site.close()
    assert len(asked) == 1 and asked[0].startswith("Let the Jarvis browser open 127.0.0.1?")
    assert "added to cart" in (again.output or "")
    assert typed.ok is False and "never types into one" in (typed.output or "")
    assert "typed 3" not in (title.output or "")
    assert pids, "no Edge process was seen"
    assert closed is True and backend.connected is False
    assert _alive(pids) == [], "the idle close left Edge processes running"
    assert (tmp_path / ".ironjarvis" / "jarvis-browser" / "profile").exists() or any(
        p.name == "profile" for p in tmp_path.rglob("jarvis-browser/profile")
    )
