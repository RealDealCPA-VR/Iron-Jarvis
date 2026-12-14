"""Your phone (next leaps 11-a): pairing in a REAL browser, at 375 px.

The other phone tests post ``/pair`` with an ``Origin`` header they set by
hand. A browser decides that header itself, from the page's own referrer
policy: under ``no-referrer`` a form post carries ``Origin: null`` and the
door (rightly) refuses it, so no phone could ever pair. Here the real Edge,
through Playwright, opens the door's own ``/pair`` page at 375 px, types the
code into the real form and sends it with Enter (the browser submits the form
as a press of Pair would: H-33, see the test), and then:

  B1 the page does not pan sideways at 375 px;
  B2 the form post pairs: the browser lands on ``/chat`` holding the cookie
     (HttpOnly, SameSite=Strict), with no token anywhere in the page;
  B3 the page's own script reaches the daemon through ``/api`` with the
     cookie alone, a read AND a change (a change needs the door's Origin,
     which the browser sends itself);
  B4 switched off on the PC, the next request is refused, and the door's
     page says why.

The door listens on 127.0.0.1 only (``_bind`` swapped, no firewall prompt),
loopback stands in for Tailscale, and a small stand-in serves the dashboard's
``/chat`` (the door proxies pages to ``IJ_DASHBOARD_PORT``). The real
dashboard at 375 px is ``dashboard/e2e/phone-door.spec.ts``.
"""

from __future__ import annotations

import http.server
import ipaddress
import socket
import sys
import threading
from typing import Any

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import page_browser as PB
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import door as PD
from iron_jarvis.phone import network as N
from iron_jarvis.phone.door import PhoneDoor

INSTALL = "install-word-for-the-phone-tests"

EDGE = PB.edge_executable()
REAL = pytest.mark.skipif(
    not EDGE or bool(PB.playwright_problem()) or sys.platform != "win32",
    reason="needs the installed Microsoft Edge and Playwright's driver (Windows)",
)

#: The stand-in for the dashboard's /chat: its script asks the daemon through
#: the door's /api, a read and a change, as the real dashboard does.
CHAT_PAGE = b"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chat</title></head>
<body><main>Chat</main><script>
(async () => {
  const read = await fetch('/api/health');
  const change = await fetch('/api/chat/approvals/no-such-card', {
    method: 'POST', headers: {'content-type': 'application/json'}, body: '{"decision":"deny"}'});
  document.body.dataset.read = String(read.status);
  document.body.dataset.change = String(change.status);
  document.body.dataset.changeText = await change.text();
  document.body.dataset.done = '1';
})();
</script></body></html>"""


def _loopback_bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", int(port)))
    sock.listen(16)
    sock.setblocking(False)
    return sock


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Dashboard:
    """Serves ``/chat`` (and nothing else) on a free loopback port."""

    def __init__(self) -> None:
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path.split("?", 1)[0] != "/chat":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(CHAT_PAGE)))
                self.end_headers()
                self.wfile.write(CHAT_PAGE)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


#: H-33: a Pair button that never holds still, for the case below.
NEVER_STILL = (
    "button{animation:ij-never-still .3s linear infinite alternate}"
    "@keyframes ij-never-still{from{transform:translateX(0)}to{transform:translateX(12px)}}"
)


@REAL
@pytest.mark.timeout(180)
@pytest.mark.parametrize("button", ["still", "never_still"])
async def test_real_edge_pairs_through_the_real_form_at_375px(tmp_path, monkeypatch, button):
    from playwright.async_api import async_playwright

    dash = _Dashboard()
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    monkeypatch.setenv("IJ_DASHBOARD_PORT", str(dash.port))
    monkeypatch.setattr(PD, "_bind", _loopback_bind)
    monkeypatch.setattr(N, "ALLOWED_NETWORKS", (ipaddress.ip_network("127.0.0.0/8"),))
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    port = _free_port()
    monkeypatch.setattr(platform.config, "phone_port", port)
    monkeypatch.setattr(platform.config, "phone_access", True)
    base = f"http://127.0.0.1:{port}"
    browser = None
    try:
        await door.apply()
        assert door.running, door.error
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=EDGE, headless=True)
            context = await browser.new_context(viewport={"width": 375, "height": 812})
            page = await context.new_page()
            await page.goto(f"{base}/pair")
            # B1 no sideways pan at 375 px
            width = await page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
            assert width[0] <= width[1], width
            # B2 the real form, pressed: the browser sends its own Origin
            code, _ = door.codes.make()
            await page.fill("#code", code)
            await page.fill("#name", "Pocket")
            # Review 2 of H-33: the button the person presses is still pinned
            # (a DOM read, which waits for no frame): Pair is the form's own
            # submit button, enabled, so Enter and a press send the same form.
            pair = await page.evaluate(
                "(() => { const f = document.querySelector('#name').form;"
                " const b = f && f.querySelector('button');"
                " return b ? [b.type, b.form === f, b.disabled, b.textContent.trim()] : null; })()")
            assert pair == ["submit", True, False, "Pair"], pair
            if button == "never_still":
                await page.add_style_tag(content=NEVER_STILL)
            async with page.expect_navigation():
                # H-33: Enter in the form, never a click on Pair. Playwright
                # clicks only once the button is "visible, enabled and
                # stable", and stable is two animation frames alike: in
                # Release 49129827829 (attempt 1, 12% busy) Edge drew no
                # frame for 30 s and the click timed out on that wait, though
                # both fields had just been filled. Enter submits the same
                # real form (the browser still sends its own Origin) and
                # waits for no frame; the "never_still" case keeps the button
                # moving, where a click waits forever.
                await page.press("#name", "Enter")
            assert page.url == f"{base}/chat", (page.url, await page.content())
            cookies = {c["name"]: c for c in await context.cookies()}
            jar = cookies.get(D.COOKIE)
            assert jar is not None, cookies
            assert jar["httpOnly"] is True and jar["sameSite"] == "Strict"
            # B3 a read and a change through /api, with the cookie alone
            await page.wait_for_selector("body[data-done='1']", timeout=30_000)
            got = await page.evaluate("({...document.body.dataset})")
            assert got["read"] == "200", got
            assert got["change"] == "404", got  # reached the app: no such card
            assert INSTALL not in await page.content() and INSTALL not in got["changeText"]
            # B4 switched off on the PC: refused at the next request, and told why
            await door.switch_off(jar["value"].split(".", 1)[0])
            status = await page.evaluate("fetch('/api/health').then(r => r.status)")
            assert status == 401
            await page.goto(f"{base}/")
            assert page.url == f"{base}/pair?why=off", page.url
            assert PD.SWITCHED_OFF in await page.inner_text("body")
            await context.close()
    finally:
        if browser is not None:
            try:
                await browser.close()
            except Exception:  # noqa: BLE001 — already gone
                pass
        await door.stop()
        dash.close()
