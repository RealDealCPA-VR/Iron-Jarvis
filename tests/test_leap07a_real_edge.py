"""Next leaps 07-a, in the REAL Microsoft Edge (skipped without Edge and
Playwright's driver, or off Windows).

A scratch home (its own kept profile under ``tmp_path``), a LOCAL test site
(``http.server`` on 127.0.0.1, never the network), no daemon port at all: the
platform is built in-process and its Jarvis browser drives Edge through the
shipped ``ManagedBackend`` (Playwright on its own thread, the page reader in
an isolated world). Through the real registry, from a chat-page turn: the site
is asked about once, the page is read, a button is clicked, a password field
is refused and nothing is typed into it, by element and by css (07-a review
B1), and the page reader refuses the css one by itself too. Forget clears the
site's cookies on it and on its parent domain, and its saved data, and keeps a
sibling site's cookie (07-a review S5); then the idle close (an injected clock)
ends every process the Jarvis browser started. A page action with no page open
(before the first page, and after the idle close) is refused in words and
starts no Edge (07-a review, round 4).

The site is ``app.jarvis-test.localhost``: Edge sends every ``*.localhost``
name to this PC (127.0.0.1), and a name with a parent domain is what a parent
domain cookie needs.
"""

from __future__ import annotations

import asyncio
import http.server
import sys
import threading

import pytest

from iron_jarvis.browser import edge_host as EH
from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.browser.errors import BrowserError
from iron_jarvis.browser.managed_backend import NO_PASSWORDS, reader_path
from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn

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
        self.host = "app.jarvis-test.localhost"
        self.base = f"http://{self.host}:{self.port}/"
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


COOKIES = [
    {"name": "on_parent", "value": "1", "domain": ".jarvis-test.localhost", "path": "/"},
    {"name": "on_site", "value": "1", "domain": "app.jarvis-test.localhost", "path": "/"},
    {"name": "on_sibling", "value": "1", "domain": "other.jarvis-test.localhost", "path": "/"},
]


@REAL
@pytest.mark.timeout(300)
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
    open_chat_turn(resolver)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws, session_id="s-real", agent_run_id="r-real", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )

    async def call(name, args):
        return await platform.registry.invoke(name, args, ctx, platform.permissions, session_allow=[name])

    async def go():
        # 07-a review, round 4: a page action with no page open is refused in
        # words and starts no Edge.
        early = await call("browser_click", {"target": {"role": "button", "name": "Add to cart"}, "browser": "jarvis"})
        started_early = backend.connected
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
        by_css = await call("browser_type", {"target": {"css": "#pw"}, "text": "abc", "browser": "jarvis"})
        tab = (await backend.command(P.METHOD_ACTIVE_TAB))["id"]
        try:
            # Past the tools, straight to the page reader: it refuses by itself.
            await backend.command(P.METHOD_TYPE_TEXT, {"tab_id": tab, "target": {"css": "#pw"}, "text": "abc"})
            reader = None
        except BrowserError as exc:
            reader = exc
        title = await call("browser_get_active_tab", {"browser": "jarvis"})
        forgot = await forget()
        clock.now += backend.idle_s + 1
        closed = await backend.idle_check()
        # Round 4: after the idle close, the same: no card, no Edge started.
        late = await call("browser_click", {"target": {"element_id": add["id"]}, "browser": "jarvis"})
        return pids, again, typed, by_css, reader, title, forgot, closed, (early, started_early, late, backend.connected)

    async def _seed_and_read(page):
        await backend._host._ctx.add_cookies([dict(c) for c in COOKIES])
        await page.evaluate("localStorage.setItem('kept', 'yes')")
        return await page.evaluate("localStorage.getItem('kept')")

    async def _after(page):
        names = sorted(c["name"] for c in await backend._host._ctx.cookies())
        await page.reload()
        return names, await page.evaluate("localStorage.getItem('kept')")

    async def forget():
        page = backend._host.pages()[-1]
        before = await backend._thread.run(_seed_and_read(page))
        cleared = await backend.clear_site(site.host)
        page = backend._host.pages()[-1]
        names, stored = await backend._thread.run(_after(page))
        return before, cleared, names, stored

    try:
        pids, again, typed, by_css, reader, title, forgot, closed, no_page = asyncio.run(go())
    finally:
        close_chat_turn()
        backend.shutdown()
        site.close()
    assert len(asked) == 1 and asked[0].startswith(f"Let the Jarvis browser open {site.host}?"), asked
    assert "added to cart" in (again.output or "")
    assert typed.ok is False and "never types into one" in (typed.output or "")
    assert by_css.ok is False and by_css.output == T.JARVIS_TYPE_UNREAD, by_css.output
    assert reader is not None and reader.message == NO_PASSWORDS, reader
    assert "typed 3" not in (title.output or "")
    before, cleared, names, stored = forgot
    assert before == "yes" and cleared is True
    # Only this test's cookies: Edge's own pages may set some of their own.
    assert [n for n in names if n.startswith("on_")] == ["on_sibling"], names
    assert stored is None, "Forget left the site's saved data"
    assert pids, "no Edge process was seen"
    assert closed is True and backend.connected is False
    early, started_early, late, started_late = no_page
    assert early.output == T.JARVIS_NO_PAGE and started_early is False, (early.output, started_early)
    assert late.output == T.JARVIS_NO_PAGE and started_late is False, (late.output, started_late)
    assert _alive(pids) == [], "the idle close left Edge processes running"
    assert (tmp_path / ".ironjarvis" / "jarvis-browser" / "profile").exists() or any(
        p.name == "profile" for p in tmp_path.rglob("jarvis-browser/profile")
    )
