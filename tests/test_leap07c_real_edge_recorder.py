"""Next leaps 07-c, in the REAL Microsoft Edge (skipped without Edge and
Playwright's driver, or off Windows, or without the built page reader).

Record a task in the Jarvis browser itself: the add-on's recorder runs in the
page reader's isolated world (``content/managed.ts``) and sends each step
through the CDP binding ``ManagedBackend`` installs
(``EdgePageHost.record_pump``). Here the person's clicks and typing are REAL
input events (Playwright's mouse and keyboard, which the page sees as trusted),
on a LOCAL test site (``http.server`` on 127.0.0.1, never the network), in a
scratch home with its own profile. The window is kept headless for the test (a
real recording shows it to the person).

Proved: a click that leaves the page reaches Iron Jarvis (the binding, not the
document's queue, which goes with the page); the page it led to is "arrive";
a typed field is one "type" step naming the field, and the typed text is
nowhere in what comes back.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import sys
import threading

import pytest

from iron_jarvis.browser import edge_host as EH
from iron_jarvis.browser import managed_backend as MB
from iron_jarvis.browser.managed_backend import reader_path
from iron_jarvis.platform import build_platform

REAL = pytest.mark.skipif(
    sys.platform != "win32" or not EH.edge_executable() or EH.driver_status()[1] != EH.DRIVER_OK
    or reader_path() is None,
    reason="needs the installed Microsoft Edge, Playwright's driver and the built page reader (Windows)",
)

FIRST = b"""<html><head><title>Start</title></head><body>
<h1>Start</h1>
<button id=go onclick="location.href='/next'">Go on</button>
</body></html>"""
NEXT = b"""<html><head><title>Next</title></head><body>
<h1>Next</h1>
<label>Week <input id=week type=text></label>
<button id=export>Export</button>
</body></html>"""


class _Site:
    def __init__(self) -> None:
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(NEXT if self.path.startswith("/next") else FIRST)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://app.jarvis-test.localhost:{self.port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Headless(MB.EdgePageHost):
    """The shipped host, kept headless for the test."""

    def __init__(self, *a, **kw) -> None:
        kw["visible"] = False
        super().__init__(*a, **kw)


@REAL
@pytest.mark.timeout(300)
def test_real_edge_records_a_click_that_leaves_the_page_and_never_the_typed_text(tmp_path, monkeypatch):
    monkeypatch.setattr(MB, "EdgePageHost", _Headless)
    site = _Site()
    platform = build_platform(str(tmp_path))
    backend = platform.jarvis_browser.backend
    platform.config.jarvis_browser_access = "interactive"

    async def _never(_s):
        await asyncio.Event().wait()

    backend.record_wait = _never

    async def person(fn):
        return await backend._thread.run(fn(backend._host._ctx.pages[0]))

    async def goto(page):
        await page.goto(site.base, wait_until="load")

    async def click_go(page):
        box = await page.locator("#go").bounding_box()
        await page.mouse.click(box["x"] + 5, box["y"] + 5)
        await page.wait_for_url("**/next", timeout=15000)
        await page.wait_for_load_state("load")

    async def type_week(page):
        box = await page.locator("#week").bounding_box()
        await page.mouse.click(box["x"] + 5, box["y"] + 5)
        await page.keyboard.type("week 49 secret-ish")
        await page.keyboard.press("Tab")

    async def go():
        await backend.start_recording()
        assert backend.recording()
        await person(goto)
        await backend._thread.run(backend.pump_recording())
        await person(click_go)
        await backend._thread.run(backend.pump_recording())
        await person(type_week)
        # Wait for the thing asserted: the typed field's step (the binding's
        # message comes from Edge's own process), bounded.
        rec = backend._recording
        for _ in range(100):
            await backend._thread.run(backend.pump_recording())
            if any(s.get("kind") == "type" for s in rec.result()["steps"]):
                break
            await asyncio.sleep(0.1)
        return await backend.stop_recording()

    try:
        out = asyncio.run(go())
    finally:
        backend.shutdown()
        site.close()
    steps = out["steps"]
    kinds = [(s["kind"], s.get("url") or (s.get("target") or {}).get("name")) for s in steps]
    assert kinds == [
        ("navigate", site.base),
        ("click", "Go on"),
        ("arrive", site.base + "next"),
        ("type", "Week"),
    ], kinds
    assert "secret-ish" not in json.dumps(out)
    assert backend.recording() is False and backend.connected is False
