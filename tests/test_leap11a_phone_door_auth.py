"""Your phone (next leaps 11-a): the phone's door in front of the REAL app.

Driven through the real door (``phone/door.PhoneDoor``) in front of a real
``create_app``: its real middleware (Host guard, install bearer), its real
routes. The one stand-in is the network: an httpx ASGI transport that hands
each request to the door FROM a Tailscale address TO the PC's Tailscale
address (the door reads both ends off the socket, never a header).

  A1 no cookie is refused: ``/api`` in words (401), a page goes to ``/pair``.
  A2 a paired phone's cookie reaches ``/api/health``.
  A3 the install token is in no response body, header, cookie or redirect,
     and a response that did carry it is masked.
  A4 the real install token without a cookie is refused at the door, in a
     header and in a URL alike.
  A5 a switched-off phone is refused on its very next request, and its
     ``/events`` socket is closed at once.
  A6 a POST or a socket with another Origin is refused; a GET is not.
  A7 a signed-out phone is told why: the dashboard's 401 sends it to ``/``,
     the door sends it to ``/pair?why=...`` and that page says why.
  A8 the door answers only to its own names (an address on the allowed
     network, a Tailscale name, a one-word name): another site's name
     pointed at this PC (DNS rebinding) is refused, a socket too.
  A9 the door's own pages never set a no-referrer policy (under it a
     browser's form post carries ``Origin: null`` and pairing never works;
     the real browser proves it in ``test_leap11a_phone_real_browser.py``).
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import door as PD
from iron_jarvis.phone.door import PhoneDoor

#: A made-up install token for these tests (not shaped like any real key).
INSTALL = "install-word-for-the-phone-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
ORIGIN = f"http://{PC}:8789"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door


def phone_client(door: PhoneDoor, *, from_ip: str = PHONE, to_ip: str = PC) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(from_ip, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{to_ip}:8789", follow_redirects=False)


async def pair(door: PhoneDoor, client: httpx.AsyncClient, name: str = "Pocket") -> str:
    """Pair through the door's own form; returns the cookie value."""
    code, _ = door.codes.make()
    r = await client.post("/pair", data={"code": code, "name": name}, headers={"Origin": ORIGIN})
    assert r.status_code == 303, r.text
    assert r.headers["location"] == "/chat"
    value = r.cookies.get(D.COOKIE)
    assert value
    return value


def _everything(r: httpx.Response) -> str:
    return json.dumps(
        {"body": r.text, "headers": list(r.headers.multi_items()), "cookies": dict(r.cookies)}, default=str
    )


async def test_no_cookie_is_refused_in_words_and_a_page_goes_to_pair(setup):
    _app, door = setup
    async with phone_client(door) as c:
        r = await c.get("/api/health")
        assert r.status_code == 401
        assert "not paired" in r.json()["detail"]
        page = await c.get("/chat")
        assert page.status_code == 303 and page.headers["location"] == "/pair"
        form = await c.get("/pair")
        assert form.status_code == 200 and "Code from your PC" in form.text
        assert "<script" not in form.text.lower()


async def test_a_paired_phone_reaches_the_api_with_its_cookie_alone(setup):
    _app, door = setup
    async with phone_client(door) as c:
        await pair(door, c)
        r = await c.get("/api/health")
        assert r.status_code == 200, r.text
        assert r.json()


async def test_the_install_token_never_reaches_the_phone(setup):
    _app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        paired = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": ORIGIN})
        seen = [_everything(paired)]
        for path in ("/api/health", "/api/settings", "/api/chat/approvals/pending", "/pair", "/chat",
                     "/api/secrets", "/api/peers"):
            seen.append(_everything(await c.get(path)))
        assert all(INSTALL not in s for s in seen)


async def test_a_response_that_carries_the_install_token_is_masked(setup, monkeypatch):
    app, door = setup

    async def leaky(scope, receive, send):  # a route that would hand the token out
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"x-leak", INSTALL.encode()), (b"set-cookie", b"a=b")]})
        await send({"type": "http.response.body", "body": f"token={INSTALL}".encode()})

    async with phone_client(door) as c:
        await pair(door, c)
        door.app = leaky
        monkeypatch.setattr(PD.A, "verdict", lambda *a, **k: ("ok", None))
        r = await c.get("/api/anything")
        assert INSTALL not in _everything(r)
        assert r.text == "token=" + "*" * len(INSTALL)
        assert "a=b" not in r.headers.get("set-cookie", "")


async def test_the_real_install_token_without_a_cookie_is_refused(setup):
    _app, door = setup
    async with phone_client(door) as c:
        by_header = await c.get("/api/health", headers={"Authorization": f"Bearer {INSTALL}"})
        by_url = await c.get(f"/api/health?token={INSTALL}")
        assert by_header.status_code == 401 and by_url.status_code == 401
        # and a paired phone's ?token= is dropped before the app sees it
        await pair(door, c)
        wrong = await c.get("/api/health?token=not-the-token")
        assert wrong.status_code == 200


async def test_a_forged_key_for_a_real_phone_is_refused(setup):
    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
        phone_id, key = cookie.split(".", 1)
        forged = f"{phone_id}.{'x' * len(key)}"
        c.cookies.clear()
        r = await c.get("/api/health", headers={"Cookie": f"{D.COOKIE}={forged}"})
        assert r.status_code == 401
        ok = await c.get("/api/health", headers={"Cookie": f"{D.COOKIE}={cookie}"})
        assert ok.status_code == 200


async def test_a_switched_off_phone_is_refused_on_its_next_request(setup):
    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
        assert (await c.get("/api/health")).status_code == 200
        phone_id = cookie.split(".", 1)[0]
        await door.switch_off(phone_id)
        r = await c.get("/api/health")
        assert r.status_code == 401
        assert "switched off" in r.json()["detail"]
        page = await c.get("/chat")
        assert page.status_code == 303 and page.headers["location"] == "/pair?why=off"


async def _open_socket(door: PhoneDoor, cookie: str, *, origin: str = ORIGIN, path: str = "/api/events",
                       query: str = ""):
    """Drive the door's socket by hand (httpx has no sockets): returns the
    queue the phone's side reads, the task and the inbox the door reads."""
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await inbox.put({"type": "websocket.connect"})
    scope = {
        "type": "websocket", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
        "headers": [(b"host", f"{PC}:8789".encode()), (b"origin", origin.encode()),
                    (b"cookie", f"{D.COOKIE}={cookie}".encode())],
        "server": (PC, 8789), "client": (PHONE, 51000), "scheme": "ws", "subprotocols": [],
        "asgi": {"version": "3.0"}, "root_path": "",
    }
    task = asyncio.ensure_future(door(scope, inbox.get, outbox.put))
    return outbox, task, inbox


async def _next(outbox: asyncio.Queue[dict[str, Any]], timeout: float = 10.0) -> dict[str, Any]:
    return await asyncio.wait_for(outbox.get(), timeout)


async def test_switching_a_phone_off_closes_its_events_socket_at_once(setup):
    app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    # the socket is live: an event published since ``mark`` reaches the phone
    # (the socket's own replay, so no race with its subscribing)
    bus = app.state.platform.event_bus
    mark = await bus.publish("phone.changed", {"phone_id": "x", "what": "mark"})
    await bus.publish("phone.changed", {"phone_id": "x", "what": "renamed"})
    outbox, task, _inbox = await _open_socket(door, cookie, query=f"since={mark.id}")
    first = await _next(outbox)
    assert first["type"] == "websocket.accept", first
    got = await _next(outbox)
    assert got["type"] == "websocket.send" and "renamed" in got["text"]
    await door.switch_off(cookie.split(".", 1)[0])
    closed = await _next(outbox)
    assert closed == {"type": "websocket.close", "code": 1008}
    await asyncio.wait_for(task, 10.0)
    # and it cannot open again
    outbox2, task2, _ = await _open_socket(door, cookie)
    assert (await _next(outbox2))["type"] == "websocket.close"
    await asyncio.wait_for(task2, 10.0)


async def test_another_origin_is_refused_for_a_change_and_a_socket(setup):
    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
        evil = {"Origin": "http://elsewhere.example"}
        r = await c.post("/api/chat/approvals/x", json={"decision": "deny"}, headers=evil)
        assert r.status_code == 403 and "did not come from this page" in r.json()["detail"]
        none = await c.post("/api/chat/approvals/x", json={"decision": "deny"})
        assert none.status_code == 403
        same = await c.post("/api/chat/approvals/x", json={"decision": "deny"}, headers={"Origin": ORIGIN})
        assert same.status_code == 404  # reached the app: no such card
        assert (await c.get("/api/health", headers=evil)).status_code == 200
        # A RIGHT code from another page is refused for where it came from,
        # and pairs nothing.
        code, _ = door.codes.make()
        before = len(door.store().list())
        form = await c.post("/pair", data={"code": code, "name": "Elsewhere"}, headers=evil)
        assert form.status_code == 403 and "did not come from this page" in form.text
        assert D.COOKIE not in form.cookies
        assert len(door.store().list()) == before
    outbox, task, _ = await _open_socket(door, cookie, origin="http://elsewhere.example")
    assert (await _next(outbox)) == {"type": "websocket.close", "code": 1008}
    await asyncio.wait_for(task, 10.0)


# --------------------------------------------------------------------------- #
# A7 a signed-out phone is told why
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("why", "words"), [(D.OFF, PD.SWITCHED_OFF), (D.IDLE, PD.IDLE_WORDS)])
async def test_a_signed_out_phone_is_told_why_on_the_pairing_page(setup, monkeypatch, why, words):
    app, door = setup
    now = [utcnow()]
    platform = app.state.platform
    monkeypatch.setitem(D._STORES, platform.engine, D.PhoneDevices(platform.engine, clock=lambda: now[0]))
    async with phone_client(door) as c:
        cookie = await pair(door, c)
        phone_id = cookie.split(".", 1)[0]
        if why == D.OFF:
            await door.switch_off(phone_id)
        else:
            now[0] += timedelta(days=D.IDLE_DAYS, seconds=1)
        api = await c.get("/api/health")
        assert api.status_code == 401 and api.json()["code"] == "phone_signed_out"
        assert api.json()["detail"] == words
        # the dashboard goes to "/" (lib/api phoneSignedOut); the door sends it on
        home = await c.get("/")
        assert home.status_code == 303 and home.headers["location"] == f"/pair?why={why}"
        page = await c.get(home.headers["location"])
        assert page.status_code == 200 and words in page.text.replace("&#x27;", "'")
        assert "Code from your PC" in page.text  # and the form to pair again
        # H-24 (B3) / C2-50: an alert's link opened on a signed-out phone is told why
        # AND preserves `&next=` so re-pairing returns to the original chat/card.
        linked = await c.get("/chat?card=apr_1")
        assert linked.status_code == 303 and linked.headers["location"] == f"/pair?why={why}&next=%2Fchat%3Fcard%3Dapr_1", linked.headers
        page = await c.get(linked.headers["location"])
        text = page.text.replace("&#x27;", "'")
        assert words in text and "without this phone's sign-in" not in text and PD.OPEN_AGAIN not in text, text
    async with phone_client(door) as fresh:
        plain = await fresh.get("/pair")
        assert plain.status_code == 200 and words not in plain.text and 'role="alert"' not in plain.text
        other = await fresh.get("/pair?why=<script>")
        assert other.status_code == 200 and 'role="alert"' not in other.text


# --------------------------------------------------------------------------- #
# A8 the door's own names only
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("host", "ok"), [
    (f"{PC}:8789", True),
    (PC, True),
    ("my-pc.tail1234.ts.net:8789", True),
    ("my-pc:8789", True),
    ("rebind.example:8789", False),
    ("8.8.8.8:8789", False),
    ("127.0.0.1:8789", False),
    ("[::1]:8789", False),
    ("", False),
])
async def test_the_door_answers_only_to_its_own_names(setup, host, ok):
    _app, door = setup
    async with phone_client(door) as c:
        r = await c.get("/pair", headers={"Host": host})
        if ok:
            assert r.status_code == 200 and "Code from your PC" in r.text, (host, r.status_code)
        else:
            assert r.status_code == 403 and "only through Tailscale" in r.text, (host, r.status_code)
    assert PD.host_ok({"host": host}) is ok


async def test_a_socket_on_another_sites_name_is_refused(setup):
    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    outbox, task, _inbox = await _open_socket(door, cookie)
    assert (await _next(outbox))["type"] == "websocket.accept"
    task.cancel()
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    out: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await inbox.put({"type": "websocket.connect"})
    scope = {
        "type": "websocket", "path": "/api/events", "raw_path": b"/api/events", "query_string": b"",
        "headers": [(b"host", b"rebind.example:8789"), (b"origin", b"http://rebind.example:8789"),
                    (b"cookie", f"{D.COOKIE}={cookie}".encode())],
        "server": (PC, 8789), "client": (PHONE, 51000), "scheme": "ws", "subprotocols": [],
        "asgi": {"version": "3.0"}, "root_path": "",
    }
    await asyncio.wait_for(door(scope, inbox.get, out.put), 10.0)
    assert (await _next(out)) == {"type": "websocket.close", "code": 1008}


# --------------------------------------------------------------------------- #
# A9 the referrer policy
# --------------------------------------------------------------------------- #


async def test_the_doors_pages_keep_the_origin_on_their_own_form_posts(setup):
    _app, door = setup
    async with phone_client(door) as c:
        r = await c.get("/pair")
    policy = r.headers["referrer-policy"]
    assert policy == "same-origin", policy
    assert '<meta name="referrer" content="same-origin">' in r.text
    assert "no-referrer" not in r.text and "no-referrer" not in policy

