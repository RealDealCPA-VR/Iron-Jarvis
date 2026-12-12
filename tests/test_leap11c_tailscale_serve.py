"""Next leaps 11-c: a secure address for your phone, from your own Tailscale.

The card offers "Use a secure address"; it asks first, then runs
``tailscale serve`` so the door for your phone gets an https name inside
your tailnet, and says that the PC's name then appears in public certificate
records. Driven through the real routes of the real app (``create_app``)
and, for the https end, the real door. The stand-ins: the ``tailscale``
program (``secure.find_program`` and ``secure._run``: no test starts
Tailscale), this PC's Tailscale address, and the door's running state.

  S1 it asks first: without "Use it" nothing is run but Tailscale's own
     reads, and the ask names the address and the public certificate records.
  S2 it refuses in words, running nothing, when Tailscale is missing, not
     running, has no name for this PC or no HTTPS certificates, when the door
     is closed, and when port 443 already serves something else.
  S3 "Use it" runs ``tailscale serve --bg --https=443 http://<PC>:<port>``
     once, proves it by reading it back, keeps the record, says it on the
     card, in chat and in the activity record; a serve that does not show is
     not used; a serve that hangs is stopped in words.
  S4 Stop removes the door's own entry only, proves it, and forgets the
     record; with something else on 443 it runs nothing; a Tailscale it
     cannot read keeps the record and says so.
  S5 the card's read puts the record right both ways, and the card's main
     read (GET /phone) and chat (phone_status) never ask Tailscale.
  S6 one press at a time: two presses at once run ``tailscale serve`` once.
  S7 through the secure address the door is https: the phone's Origin is
     ``https://<name>``, the cookie is Secure, the phone's own Tailscale
     address is "last used from"; a phone that sends that Host itself is
     not https.
  S8 every secure-address route is refused to a paired phone.
  S9 (review round 1) chat names "Use a secure address" exactly when the card
     shows it, from ONE table both sides read
     (``dashboard/__tests__/fixtures/secure-offer-11c.json``); a door whose
     port moved keeps Iron Jarvis's own Tailscale entry on record, so Stop
     still removes it; the activity record is written only by the press that
     changed the record (decided under the press lock); the door reads the
     record while a press writes its file; no word on screen is Tailscale's
     own name for the network, nor a port number; alerts' links are said
     only when a phone destination is set up.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.comm.channels import MockChannel
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import network as N
from iron_jarvis.phone import secure as S
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.settings import records_phone as RP

INSTALL = "install-word-for-the-secure-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
NAME = "desk.tail1234.ts.net"
PROGRAM = "tailscale-stand-in"
TARGET = f"http://{PC}:8789"
SERVE = [PROGRAM, "serve", "--bg", "--https=443", TARGET]
OFF = [PROGRAM, "serve", "--https=443", "off"]


class PhoneKind(MockChannel):
    """A phone destination stand-in (Telegram's kind, a private chat: H-24
    links only a destination that reaches you alone); sends nothing anywhere."""

    name = "telegram"

    def __init__(self, config: dict[str, Any] | None = None, *a: Any, **k: Any) -> None:
        super().__init__({"chat_id": 4242} if config is None else config, *a, **k)


#: What chat and the card say of the stand-in's alerts (H-24).
POCKET_LINKS = RP.LINKS_ON.format(names="pocket (Telegram)")


class OpenDoor(PhoneDoor):
    """The real door, said to be running on 8789 (no server is started)."""

    running = True  # type: ignore[assignment]


class FakeTailscale:
    """What ``tailscale`` answers, and every call it was given."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.backend = "Running"
        self.dns = NAME + "."
        self.certs: list[str] = [NAME]
        self.web: dict[str, Any] = {}
        self.tcp: dict[str, Any] = {}
        self.serve_code = 0
        self.serve_err = ""
        self.serve_hangs = False
        self.serve_takes_effect = True
        self.serve_status_fails = False
        self.gate: threading.Event | None = None
        #: H-24 (B9): every call's time limit, as the runner was given it.
        self.timeouts: list[tuple[list[str], Any]] = []

    def serving_door(self, target: str = TARGET) -> None:
        self.tcp = {"443": {"HTTPS": True}}
        self.web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": target}}}}

    def run(self, argv: list[str], timeout: float) -> tuple[int, str, str, bool]:
        self.calls.append(list(argv))
        self.timeouts.append((list(argv), timeout))
        if argv[1:] == ["status", "--json"]:
            return 0, json.dumps({"BackendState": self.backend, "Self": {"DNSName": self.dns},
                                  "CertDomains": self.certs}), "", False
        if argv[1:] == ["serve", "status", "--json"]:
            if self.serve_status_fails:
                return 1, "", "not running", False
            return 0, json.dumps({"TCP": self.tcp, "Web": self.web}), "", False
        if argv[1:3] == ["serve", "--bg"]:
            if self.gate is not None:
                self.gate.wait(5)
            if self.serve_hangs:
                # A real hang ends only at the time limit it was given: with
                # none it would never end (H-24, B9).
                if not (isinstance(timeout, (int, float)) and 0 < timeout <= S.SERVE_TIMEOUT_S):
                    raise AssertionError(f"an unbounded tailscale call would hang for ever: {argv}")
                return -1, "", "", True
            if self.serve_code == 0 and self.serve_takes_effect:
                self.serving_door(argv[-1])
            return self.serve_code, "", self.serve_err, False
        if argv[1:] == ["serve", "--https=443", "off"]:
            self.tcp, self.web = {}, {}
            return 0, "", "", False
        raise AssertionError(f"an unexpected tailscale call: {argv}")

    def serves(self) -> list[list[str]]:
        return [c for c in self.calls if c[1:3] == ["serve", "--bg"] or c[-1] == "off"]


@pytest.fixture
def pc(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    monkeypatch.setattr(N, "tailscale_addresses", lambda: [PC])
    ts = FakeTailscale()
    monkeypatch.setattr(S, "_run", ts.run)
    monkeypatch.setattr(S, "find_program", lambda: PROGRAM)
    S.forget_cache()
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    seen: list[Any] = []
    platform.event_bus.add_handler(lambda ev: seen.append(ev) if ev.type == "phone.secure_address" else None)
    with TestClient(app, headers={"Authorization": f"Bearer {INSTALL}"}) as client:
        # Turned on only after the app started with it off, so its own door
        # never opens a port; the door here is said to run (none is started).
        platform.config.phone_access = True
        door = OpenDoor(platform, app)
        door.port = 8789
        platform.phone_door = door
        yield SimpleNamespace(app=app, platform=platform, client=client, ts=ts, door=door, events=seen)
    S.forget_cache()


def _detail(r: httpx.Response) -> str:
    return str(r.json().get("detail"))


# --------------------------------------------------------------------------- #
# S1 it asks first
# --------------------------------------------------------------------------- #


def test_it_asks_first_and_runs_nothing_without_use_it(pc):
    r = pc.client.post("/phone/secure", json={})
    assert r.status_code == 409, r.text
    words = _detail(r)
    assert words == S.ask_words(NAME)
    assert f"https://{NAME}" in words and "public certificate records" in words
    assert pc.ts.serves() == [], pc.ts.calls
    assert S.recorded(pc.platform) is None
    # The same with confirm false said out loud.
    r = pc.client.post("/phone/secure", json={"confirm": False})
    assert r.status_code == 409 and pc.ts.serves() == []
    # The card's read carries the same ask, and runs nothing either.
    view = pc.client.get("/phone/secure").json()
    assert view["ask"] == S.ask_words(NAME) and view["address"] == ""
    assert pc.ts.serves() == [] and pc.events == []


# --------------------------------------------------------------------------- #
# S2 refused in words, running nothing
# --------------------------------------------------------------------------- #


def test_without_tailscale_it_refuses_in_words_and_runs_nothing(pc, monkeypatch):
    monkeypatch.setattr(S, "find_program", lambda: "")
    for body in ({"confirm": True}, {}):
        r = pc.client.post("/phone/secure", json=body)
        assert r.status_code == 409 and _detail(r) == S.NO_PROGRAM, r.text
    assert pc.ts.calls == []
    view = pc.client.get("/phone/secure").json()
    assert view["program"] is False and view["ask"] == "" and pc.ts.calls == []


@pytest.mark.parametrize("why,words", [
    ("stopped", S.NOT_RUNNING), ("no name", S.NO_NAME), ("no https", S.NO_HTTPS),
    ("door closed", S.NO_DOOR), ("setting off", S.NO_DOOR), ("port taken", S.PORT_TAKEN),
    ("no address", S.NO_TAILSCALE_ADDRESS),
])
def test_each_thing_in_the_way_is_said_in_words_and_nothing_is_served(pc, monkeypatch, why, words):
    if why == "stopped":
        pc.ts.backend = "Stopped"
    elif why == "no name":
        pc.ts.dns = ""
    elif why == "no https":
        pc.ts.certs = []
    elif why == "door closed":
        pc.platform.phone_door = None
    elif why == "setting off":
        pc.platform.config.phone_access = False
    elif why == "port taken":
        pc.ts.tcp = {"443": {"HTTPS": True}}
        pc.ts.web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}
    elif why == "no address":
        monkeypatch.setattr(N, "tailscale_addresses", lambda: [])
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 409, r.text
    assert _detail(r) == words
    assert pc.ts.serves() == [], pc.ts.calls
    assert S.recorded(pc.platform) is None and pc.events == []


# --------------------------------------------------------------------------- #
# S3 Use it
# --------------------------------------------------------------------------- #


def test_use_it_serves_the_door_once_proves_it_and_says_it_everywhere(pc):
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert pc.ts.serves() == [SERVE], pc.ts.calls
    # Proven by reading it back after the serve.
    after = pc.ts.calls[pc.ts.calls.index(SERVE) + 1:]
    assert [PROGRAM, "serve", "status", "--json"] in after
    assert body["address"] == f"https://{NAME}" and body["said"] == S.ON_WORDS.format(name=NAME)
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}
    # The card: the code and its QR lead to the secure address.
    card = pc.client.get("/phone").json()
    assert card["secure_address"] == f"https://{NAME}"
    assert card["pair_urls"] == [f"https://{NAME}/pair"] and card["addresses"] == [NAME]
    qr = pc.client.get("/phone/qr.svg", params={"address": NAME})
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg")
    assert pc.client.get("/phone/qr.svg", params={"address": "other.example.net"}).status_code == 400
    # The activity record.
    assert [ev.payload for ev in pc.events] == [{"on": True}]
    # Chat (phone_status) says it, from the record.
    out = RP._status(pc.platform)
    assert out["secure_address"] == NAME


def test_a_serve_that_does_not_show_is_not_used(pc):
    pc.ts.serve_takes_effect = False
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 409 and _detail(r) == S.NOT_SERVED, r.text
    assert S.recorded(pc.platform) is None and pc.events == []


def test_a_serve_that_fails_says_tailscales_reason_on_one_line(pc):
    pc.ts.serve_code = 1
    pc.ts.serve_err = "serve config denied:\nAccess denied: serve config denied"
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 409, r.text
    words = _detail(r)
    assert words.startswith("Tailscale could not give the door for your phone a secure address: ")
    assert "\n" not in words and words.endswith("Nothing was changed.")
    assert S.recorded(pc.platform) is None


def test_a_serve_that_hangs_is_stopped_in_words(pc):
    pc.ts.serve_hangs = True
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 409 and _detail(r) == S.TIMED_OUT.format(s=int(S.SERVE_TIMEOUT_S)), r.text
    assert S.recorded(pc.platform) is None


def test_each_tailscale_call_the_presses_make_is_given_its_time_limit(pc):
    """H-24 (B9): Use it's ``tailscale serve`` gets SERVE_TIMEOUT_S, every read
    READ_TIMEOUT_S, and Stop's call SERVE_TIMEOUT_S: none goes unbounded."""
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    assert pc.client.post("/phone/secure/off").status_code == 200
    given = {(tuple(argv[1:3]) if argv[1:3] == ["serve", "--bg"] else tuple(argv[1:])): t
             for argv, t in pc.ts.timeouts}
    assert given[("serve", "--bg")] == S.SERVE_TIMEOUT_S, pc.ts.timeouts
    assert given[("serve", "--https=443", "off")] == S.SERVE_TIMEOUT_S, pc.ts.timeouts
    assert given[("status", "--json")] == S.READ_TIMEOUT_S, pc.ts.timeouts
    assert given[("serve", "status", "--json")] == S.READ_TIMEOUT_S, pc.ts.timeouts


@pytest.mark.parametrize("press,fn", [("/phone/secure", "turn_on"), ("/phone/secure/off", "turn_off"),
                                      ("GET /phone/secure", "offer")])
def test_each_press_and_read_waits_for_tailscale_off_the_event_loop(pc, monkeypatch, press, fn):
    """H-24 (B10): Use it, Stop and the card's read run Tailscale's calls on a
    worker thread, never on the event loop the whole daemon shares."""
    import asyncio

    real = getattr(S, fn)
    where: list[str] = []

    def watched(*a: Any, **k: Any) -> Any:
        try:
            asyncio.get_running_loop()
            where.append("on the event loop")
        except RuntimeError:
            where.append("off the event loop")
        return real(*a, **k)

    if fn == "turn_off":
        assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    monkeypatch.setattr(S, fn, watched)
    if press.startswith("GET "):
        r = pc.client.get(press[4:])
    else:
        r = pc.client.post(press, json={"confirm": True})
    assert r.status_code == 200, r.text
    assert where and set(where) == {"off the event loop"}, where


def test_every_tailscale_call_is_bounded_through_procs(monkeypatch):
    """The one runner goes through ``core/procs`` with a timeout (never a
    bare subprocess), and nothing reaches it with input from the page."""
    from iron_jarvis.core import procs

    got: list[tuple[list[str], float]] = []

    def fake_run(argv, *, timeout, input=None, **kw):  # noqa: A002
        got.append((list(argv), timeout))
        return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"", timed_out=False)

    monkeypatch.setattr(procs, "run", fake_run)
    assert S._run([PROGRAM, "status", "--json"], S.READ_TIMEOUT_S) == (0, "{}", "", False)
    assert got == [([PROGRAM, "status", "--json"], S.READ_TIMEOUT_S)]


# --------------------------------------------------------------------------- #
# S4 Stop
# --------------------------------------------------------------------------- #


def test_stop_removes_the_doors_own_entry_proves_it_and_forgets_the_record(pc):
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    pc.events.clear()
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 200, r.text
    assert r.json()["said"] == S.OFF_WORDS
    assert pc.ts.calls.count(OFF) == 1
    assert pc.ts.calls[-1] == [PROGRAM, "serve", "status", "--json"], "proved by reading it back"
    assert S.recorded(pc.platform) is None
    assert pc.client.get("/phone").json()["secure_address"] == ""
    assert [ev.payload for ev in pc.events] == [{"on": False}]


def test_turning_the_door_off_leaves_the_secure_address_until_stop(pc):
    """Review round 2 (the Handbook says so): turning "Let a paired phone
    reach this PC" off runs no tailscale call, so the record and Tailscale's
    entry stay; Stop still removes them."""
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    before = len(pc.ts.calls)
    r = pc.client.put("/settings/values", json={"values": {"phone_access": False}})
    assert r.status_code == 200, r.text
    assert pc.platform.config.phone_access is False
    assert pc.ts.calls[before:] == [], pc.ts.calls[before:]
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}
    assert pc.ts.web == {f"{NAME}:443": {"Handlers": {"/": {"Proxy": TARGET}}}}
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 200, r.text
    assert pc.ts.calls.count(OFF) == 1 and S.recorded(pc.platform) is None


def test_stop_leaves_anything_else_on_443_alone(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    pc.ts.tcp = {"443": {"HTTPS": True}}
    pc.ts.web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 200, r.text
    assert OFF not in pc.ts.calls
    assert S.recorded(pc.platform) is None


def test_stop_leaves_an_address_that_serves_more_than_the_door(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    pc.ts.serving_door()
    pc.ts.web[f"{NAME}:443"]["Handlers"]["/files"] = {"Path": "/srv/files"}
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 409 and _detail(r) == S.MORE_ON_443, r.text
    assert OFF not in pc.ts.calls
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}


def test_stop_keeps_the_record_when_tailscale_cannot_be_read(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    pc.ts.serving_door()
    pc.ts.serve_status_fails = True
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 409, r.text
    assert _detail(r) == S.OFF_FAILED.format(why=S.UNREAD)
    assert OFF not in pc.ts.calls
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}
    assert pc.events == []


# --------------------------------------------------------------------------- #
# S5 the record is put right; the main reads never ask Tailscale
# --------------------------------------------------------------------------- #


def test_the_cards_read_forgets_an_address_tailscale_no_longer_serves(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    view = pc.client.get("/phone/secure").json()
    assert view["address"] == "" and view["words"] == S.GONE
    assert S.recorded(pc.platform) is None
    assert pc.client.get("/phone").json()["secure_address"] == ""


def test_the_cards_read_adopts_an_address_tailscale_serves_to_the_door(pc):
    pc.ts.serving_door()
    view = pc.client.get("/phone/secure").json()
    assert view["address"] == f"https://{NAME}" and view["serving"] is True
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}


def test_the_record_survives_a_restart_and_a_moved_door_is_not_named(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    S.forget_cache()
    assert S.recorded_name(pc.platform, 8789) == NAME
    assert S.recorded_name(pc.platform, 8790) == ""


def test_the_cards_main_read_and_chat_never_ask_tailscale(pc, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("asked Tailscale")

    monkeypatch.setattr(S, "_run", boom)
    # Chat looks for the program (PATH and a few known places), which is no
    # call to Tailscale; GET /phone does not even look.
    looked: list[int] = []
    monkeypatch.setattr(S, "find_program", lambda: looked.append(1) or PROGRAM)
    assert pc.client.get("/phone").status_code == 200
    assert looked == []
    st = RP._status(pc.platform)
    assert st["secure_address"] == ""


def test_the_card_does_not_ask_tailscale_while_the_door_is_closed(pc):
    pc.platform.phone_door = None
    view = pc.client.get("/phone/secure").json()
    assert view["program"] is True and view["ask"] == ""
    assert pc.ts.calls == []


# --------------------------------------------------------------------------- #
# S6 one press at a time
# --------------------------------------------------------------------------- #


def test_two_presses_at_once_run_tailscale_serve_once(pc):
    pc.ts.gate = threading.Event()
    results: list[Any] = []

    def press() -> None:
        try:
            results.append(S.turn_on(pc.platform, confirmed=True))
        except S.SecureError as exc:  # pragma: no cover - would fail below
            results.append(exc)

    first = threading.Thread(target=press)
    second = threading.Thread(target=press)
    first.start()
    deadline = time.monotonic() + 5
    while SERVE not in pc.ts.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    second.start()
    second.join(0.3)
    assert second.is_alive(), "the second press waited for the first"
    pc.ts.gate.set()
    first.join(5)
    second.join(5)
    assert pc.ts.serves() == [SERVE], pc.ts.calls
    assert len(results) == 2 and all(isinstance(r, dict) and r["name"] == NAME for r in results), results


# --------------------------------------------------------------------------- #
# S7 the door, through the secure address
# --------------------------------------------------------------------------- #


def _via_secure(door: PhoneDoor, *, from_ip: str = PC) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(from_ip, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False,
                             headers={"Host": NAME})


async def test_through_the_secure_address_the_door_is_https(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    door = pc.door
    async with _via_secure(door) as c:
        code, _ = door.codes.make()
        # The http Origin is not this door's own through the secure address.
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": f"http://{NAME}"})
        assert r.status_code == 403, r.text
        r = await c.post("/pair", data={"code": code, "name": "Pocket"},
                         headers={"Origin": f"https://{NAME}", "X-Forwarded-For": PHONE})
        assert r.status_code == 303, r.text
        cookie = r.headers["set-cookie"]
        assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        [phone] = D.store_for(pc.platform).list()
        assert phone["last_address"] == PHONE
        # A change through the secure address needs the https Origin too.
        value = r.cookies.get(D.COOKIE)
        c.cookies.set(D.COOKIE, value)
        ok = await c.get("/api/health")
        assert ok.status_code == 200, ok.text


async def test_a_phone_that_sends_the_secure_name_itself_is_not_https(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    door = pc.door
    async with _via_secure(door, from_ip=PHONE) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": f"https://{NAME}"})
        assert r.status_code == 403, r.text
        r = await c.post("/pair", data={"code": code, "name": "Pocket"},
                         headers={"Origin": f"http://{NAME}", "X-Forwarded-For": "100.64.9.9"})
        assert r.status_code == 303, r.text
        assert "Secure" not in r.headers["set-cookie"]
        [phone] = D.store_for(pc.platform).list()
        assert phone["last_address"] == PHONE, "its own address, never a header it sent"


async def test_through_the_secure_address_a_forwarded_address_off_tailscale_is_not_used(pc):
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    door = pc.door
    async with _via_secure(door) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"},
                         headers={"Origin": f"https://{NAME}", "X-Forwarded-For": "203.0.113.7"})
        assert r.status_code == 303, r.text
    [phone] = D.store_for(pc.platform).list()
    assert phone["last_address"] == PC


async def test_through_the_secure_address_last_used_from_is_the_address_tailscale_wrote(pc):
    """H-24 (item 4): a phone can send its own X-Forwarded-For; Tailscale's
    proxy on this PC writes the phone's real address LAST. "Last used from"
    is that one, never the first a phone put in front of it."""
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    door = pc.door
    async with _via_secure(door) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"},
                         headers={"Origin": f"https://{NAME}", "X-Forwarded-For": f"100.64.9.9, {PHONE}"})
        assert r.status_code == 303, r.text
    [phone] = D.store_for(pc.platform).list()
    assert phone["last_address"] == PHONE


@pytest.mark.parametrize("server,client,forwarded,want", [
    # Through the secure address (both ends this PC's own address, its name):
    # the last address, Tailscale's own.
    ((PC, 8789), (PC, 50000), "100.64.9.9, 100.64.0.5", "100.64.0.5"),
    ((PC, 8789), (PC, 50000), "100.64.0.5", "100.64.0.5"),
    ((PC, 8789), (PC, 50000), "100.64.0.5, 203.0.113.7", PC),
    ((PC, 8789), (PC, 50000), "", PC),
    # A phone dialling the door itself: its own address, whatever it sends.
    ((PC, 8789), (PHONE, 50000), "100.64.9.9", PHONE),
    ((PC, 8789), (PHONE, 50000), "100.64.9.9, 100.64.0.7", PHONE),
])
def test_last_used_from_trusts_the_forwarded_address_only_from_this_pcs_own_proxy(pc, server, client, forwarded,
                                                                                   want):
    from iron_jarvis.phone import door as DOOR

    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    scope = {"server": server, "client": client}
    headers = {"host": NAME, "x-forwarded-for": forwarded} if forwarded else {"host": NAME}
    secure = pc.door._via_secure(scope, headers)
    assert secure is (client[0] == PC)
    assert DOOR._caller_address(scope, headers, secure) == want


def test_the_secure_address_is_one_address_at_both_ends_and_its_own_name():
    from iron_jarvis.phone.door import via_secure_address

    host = {"host": NAME}
    assert via_secure_address({"server": (PC, 8789), "client": (PC, 5)}, host, NAME)
    assert via_secure_address({"server": (PC, 8789), "client": (PC, 5)}, {"host": f"{NAME}:443"}, NAME)
    assert not via_secure_address({"server": (PC, 8789), "client": (PHONE, 5)}, host, NAME)
    assert not via_secure_address({"server": ("192.168.1.2", 8789), "client": ("192.168.1.2", 5)}, host, NAME)
    assert not via_secure_address({"server": (PC, 8789), "client": (PC, 5)}, {"host": "other.tail1.ts.net"}, NAME)
    assert not via_secure_address({"server": (PC, 8789), "client": (PC, 5)}, host, "")
    assert not via_secure_address({}, host, NAME)


async def test_a_phones_own_request_never_reads_the_secure_record(pc, monkeypatch):
    read: list[Any] = []
    real = S.recorded_name
    monkeypatch.setattr(S, "recorded_name", lambda *a, **k: read.append(a) or real(*a, **k))
    transport = httpx.ASGITransport(app=pc.door, client=(PHONE, 51000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False,
                                 headers={"Host": NAME}) as c:
        assert (await c.get("/api/health")).status_code == 401
        assert (await c.get("/pair")).status_code == 200
    assert read == []


async def test_the_routes_refuse_a_phones_request_themselves(pc):
    """Behind the door's own refusal of every ``/phone`` route, each route
    refuses a request the door handed in from a phone."""

    async def as_phone(scope, receive, send):  # noqa: ANN001
        if scope["type"] == "http":
            scope = {**scope, "ij_phone": "phone_1"}
        await pc.app(scope, receive, send)

    transport = httpx.ASGITransport(app=as_phone, client=("127.0.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                                 headers={"Authorization": f"Bearer {INSTALL}"}) as c:
        for method, path in (("GET", "/phone/secure"), ("POST", "/phone/secure"), ("POST", "/phone/secure/off")):
            got = await c.request(method, path, json={"confirm": True})
            assert got.status_code == 403, (path, got.text)
    assert pc.ts.calls == []


async def test_without_a_record_the_name_is_not_https(pc):
    door = pc.door
    async with _via_secure(door) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": f"https://{NAME}"})
        assert r.status_code == 403, r.text


# --------------------------------------------------------------------------- #
# S8 a paired phone is refused every secure-address route
# --------------------------------------------------------------------------- #


async def test_a_paired_phone_is_refused_every_secure_address_route(pc):
    door = pc.door
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    origin = f"http://{PC}:8789"
    async with httpx.AsyncClient(transport=transport, base_url=origin, follow_redirects=False) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": origin})
        assert r.status_code == 303, r.text
        for method, path in (("GET", "/api/phone/secure"), ("POST", "/api/phone/secure"),
                             ("POST", "/api/phone/secure/off")):
            got = await c.request(method, path, json={"confirm": True}, headers={"Origin": origin})
            assert got.status_code == 403, (path, got.text)
    assert pc.ts.calls == []


# --------------------------------------------------------------------------- #
# chat reaches it: phone_status says it, and the words bring the card's door
# --------------------------------------------------------------------------- #


async def test_phone_status_says_the_secure_address_and_the_alerts_links(pc):
    from iron_jarvis.tools.base import ToolContext

    D.store_for(pc.platform).add("Pocket", user_agent="test", address=PHONE)
    pc.platform.notifier.add_channel("pocket", PhoneKind())
    tool = RP.PhoneStatusTool(pc.platform)
    p = pc.platform
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    got = await tool.execute({}, ctx)
    assert got.ok, got.error
    assert RP.SECURE_OFFER in got.output and POCKET_LINKS in got.output, got.output
    assert pc.ts.calls == [], "chat never asks Tailscale"
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    got = await tool.execute({}, ctx)
    assert RP.SECURE_ON.format(name=NAME) in got.output and RP.SECURE_OFFER not in got.output, got.output
    pc.platform.phone_door = None
    got = await tool.execute({}, ctx)
    assert "Alerts on" not in got.output and NAME not in got.output, got.output


@pytest.mark.parametrize("text", [
    "give my phone a secure address", "use a secure https address for Iron Jarvis",
    "add Iron Jarvis to my home screen", "put the app on my phone's home screen",
])
def test_chat_words_about_the_secure_address_or_the_home_screen_bring_the_cards_door(text):
    from iron_jarvis.daemon import page_doors as P

    assert RP.add_asked(text), text
    step = P.page_step(text)
    assert step is not None and step.id == "pair_phone", (text, step)
    assert "Use a secure address" in step.line and "Add to Home Screen" in step.line


# --------------------------------------------------------------------------- #
# S9 review round 1
# --------------------------------------------------------------------------- #

OLD_PORT = 8790
OLD_TARGET = f"http://{PC}:{OLD_PORT}"
TABLE = json.loads(
    (Path(__file__).resolve().parent.parent / "dashboard" / "__tests__" / "fixtures" / "secure-offer-11c.json")
    .read_text(encoding="utf-8")
)["cases"]


def _phone_status_text(pc) -> str:  # noqa: ANN001
    import asyncio

    from iron_jarvis.tools.base import ToolContext

    p = pc.platform
    ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    got = asyncio.run(RP.PhoneStatusTool(p).execute({}, ctx))
    assert got.ok, got.error
    return got.output


def _chat_says(text: str) -> str:
    said = [k for k, words in (("offer", RP.SECURE_OFFER), ("on", RP.SECURE_ON.format(name=NAME)),
                               ("moved", RP.SECURE_MOVED)) if words in text]
    assert len(said) <= 1, text
    return said[0] if said else "none"


@pytest.mark.parametrize("case", TABLE, ids=[c["case"] for c in TABLE])
def test_chat_names_use_a_secure_address_exactly_when_the_card_shows_it(pc, monkeypatch, case):
    """One table for both sides: the dashboard's twin
    (``leap-11c-secure-address.test.tsx``) renders the card from the same
    ``card`` and ``secure`` this test proves the daemon answers."""
    s = case["setup"]
    pc.platform.config.phone_access = s["access"]
    if not s["door"]:
        pc.platform.phone_door = None
    if not s["addresses"]:
        monkeypatch.setattr(N, "tailscale_addresses", lambda: [])
    if not s["program"]:
        monkeypatch.setattr(S, "find_program", lambda: "")
    pc.ts.backend = s["backend"]
    pc.ts.dns = NAME + "." if s["dns"] else ""
    pc.ts.certs = [NAME] if s["certs"] else []
    if s["serving"] == "door":
        pc.ts.serving_door()
    elif s["serving"] == "old":
        pc.ts.tcp = {"443": {"HTTPS": True}}
        pc.ts.web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": OLD_TARGET}}}}
    if s["record"] == "door":
        S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    elif s["record"] == "old":
        S._save(S._home(pc.platform), {"name": NAME, "port": OLD_PORT, "target": OLD_TARGET})
    # Chat first (it reads the record only, before the card's read puts it right).
    assert _chat_says(_phone_status_text(pc)) == case["chat"], case["case"]
    card = pc.client.get("/phone").json()
    assert {k: card[k] for k in case["card"]} == case["card"], card
    view = pc.client.get("/phone/secure").json()
    assert {k: view[k] for k in case["secure"]} == case["secure"], view
    assert pc.ts.serves() == [], "the card's reads and chat never run a serve"


def test_a_door_whose_port_moved_keeps_its_record_and_stop_removes_tailscales_entry(pc):
    # Given at 8789, then the door's port moved to 8790.
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    pc.door.port = OLD_PORT
    view = pc.client.get("/phone/secure").json()
    assert view["stale"] is True and view["words"] == S.STALE and view["address"] == "", view
    assert view["taken"] is False
    assert S.recorded(pc.platform) == {"name": NAME, "port": 8789, "target": TARGET}, "kept, never forgotten"
    assert S.recorded_name(pc.platform, OLD_PORT) == "", "the moved door does not use it"
    assert RP.SECURE_MOVED in _phone_status_text(pc)
    # Use a secure address now says to Stop first, and runs nothing.
    before = len(pc.ts.serves())
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 409 and _detail(r) == S.STALE, r.text
    assert len(pc.ts.serves()) == before
    # Stop removes Iron Jarvis's own entry, proves it, and forgets the record.
    pc.events.clear()
    r = pc.client.post("/phone/secure/off")
    assert r.status_code == 200, r.text
    assert pc.ts.calls.count(OFF) == 1 and pc.ts.web == {}
    assert S.recorded(pc.platform) is None
    assert [ev.payload for ev in pc.events] == [{"on": False}]
    # Now Use a secure address gives the moved door its address.
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert S.recorded(pc.platform) == {"name": NAME, "port": OLD_PORT, "target": OLD_TARGET}


@pytest.mark.parametrize(
    "elsewhere",
    [
        f"http://{PC}:9999",
        # Another computer on the Tailscale network, at the old port's
        # number: it looks like a door, but the press never sent it there.
        f"http://100.100.1.2:{OLD_PORT}",
    ],
)
def test_someone_elses_entry_at_the_old_port_is_not_taken_for_iron_jarviss_own(pc, elsewhere):
    """The record names the target the press sent; an entry that leads
    elsewhere is not Iron Jarvis's, so the record is forgotten (GONE)."""
    S._save(S._home(pc.platform), {"name": NAME, "port": OLD_PORT, "target": OLD_TARGET})
    pc.ts.tcp = {"443": {"HTTPS": True}}
    pc.ts.web = {f"{NAME}:443": {"Handlers": {"/": {"Proxy": elsewhere}}}}
    view = pc.client.get("/phone/secure").json()
    assert view["stale"] is False and view["words"] == S.GONE and view["taken"] is True, view
    assert S.recorded(pc.platform) is None


def test_the_activity_record_is_written_only_by_the_press_that_changed_the_record(pc):
    # Tailscale already serves the door; the card's read adopts it.
    pc.ts.serving_door()
    assert pc.client.get("/phone/secure").json()["address"] == f"https://{NAME}"
    r = pc.client.post("/phone/secure", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert pc.events == [], "the press changed nothing: no row"
    assert S.turn_on(pc.platform, confirmed=True)["changed"] is False
    # Stop: one row; a second Stop finds nothing to stop and writes none.
    assert pc.client.post("/phone/secure/off").status_code == 200
    assert pc.client.post("/phone/secure/off").status_code == 200
    assert [ev.payload for ev in pc.events] == [{"on": False}]
    # A real Use it: one row.
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    assert [ev.payload for ev in pc.events] == [{"on": False}, {"on": True}]


def test_two_stops_at_once_write_one_row(pc, monkeypatch):
    """The second Stop reaches its route while the first is still removing
    Tailscale's entry: only the press that forgot the record writes a row."""
    assert pc.client.post("/phone/secure", json={"confirm": True}).status_code == 200
    pc.events.clear()
    in_off, release, second_in = threading.Event(), threading.Event(), threading.Event()
    real_run = pc.ts.run
    looks: list[int] = []

    def run(argv, timeout):  # noqa: ANN001
        if argv[-1] == "off":
            in_off.set()
            release.wait(10)
        return real_run(argv, timeout)

    def find() -> str:
        looks.append(1)
        if len(looks) == 2:
            second_in.set()  # the second press is in turn_off, past anything its route read before it
        return PROGRAM

    monkeypatch.setattr(S, "_run", run)
    monkeypatch.setattr(S, "find_program", find)
    codes: list[int] = []
    first = threading.Thread(target=lambda: codes.append(pc.client.post("/phone/secure/off").status_code))
    first.start()
    try:
        assert in_off.wait(10), "the first Stop did not reach Tailscale"
        second = threading.Thread(target=lambda: codes.append(pc.client.post("/phone/secure/off").status_code))
        second.start()
        assert second_in.wait(10), "the second Stop did not reach its press"
    finally:
        release.set()
    first.join(10)
    second.join(10)
    assert codes == [200, 200]
    assert [ev.payload for ev in pc.events] == [{"on": False}]


def test_the_door_reads_the_record_while_a_press_writes_its_file(pc, monkeypatch):
    """The record's file is written under the press lock alone: a reader (the
    door, on the event loop) never waits for the disk."""
    S._save(S._home(pc.platform), {"name": NAME, "port": 8789, "target": TARGET})
    entered, release = threading.Event(), threading.Event()
    real_replace = S.os.replace

    def slow_replace(a, b):  # noqa: ANN001
        if str(b).endswith(S.RECORD_FILE):
            entered.set()
            release.wait(10)
        return real_replace(a, b)

    monkeypatch.setattr(S.os, "replace", slow_replace)
    writer = threading.Thread(target=lambda: S._save(S._home(pc.platform),
                                                     {"name": NAME, "port": 8789, "target": TARGET + "/"}))
    writer.start()
    try:
        assert entered.wait(10), "the write did not start"
        got: list[str] = []
        reader = threading.Thread(target=lambda: got.append(S.recorded_name(pc.platform, 8789)))
        reader.start()
        reader.join(5)
        alive = reader.is_alive()
    finally:
        release.set()
        writer.join(10)
    assert not alive, "the reader waited for the press's write"
    assert got == [NAME]
    assert S.recorded(pc.platform)["target"] == TARGET + "/"


def _handbook_section() -> str:
    text = (Path(__file__).resolve().parent.parent / "docs" / "HANDBOOK.md").read_text(encoding="utf-8")
    text = text.replace("\r\n", "\n")
    start = text.index("\n## Iron Jarvis on your phone's home screen")
    end = text.index("\n---", start)
    return text[start:end]


def test_no_word_on_screen_is_tailscales_own_name_for_the_network_or_a_port():
    """G8: one plain name, "your Tailscale network". Every 11-c sentence a
    person reads: the secure address's words and its ask, chat's lines, the
    page door, the door's pairing page, and the Handbook section."""
    from iron_jarvis.daemon import page_doors as P
    from iron_jarvis.phone import door as DOOR

    words = [v for k, v in vars(S).items() if k.isupper() and isinstance(v, str) and " " in v]
    words += [S.ask_words(NAME), S.ask_words("")]
    words += [RP.SECURE_ON, RP.SECURE_OFFER, RP.SECURE_MOVED, RP.LINKS_ON, RP.NO_LINK]
    from iron_jarvis.phone import links as L

    words += [v for k, v in vars(L).items() if k.startswith("WHY_") and isinstance(v, str)]
    words += [P.page_step("give my phone a secure address").line, DOOR.LINKED, DOOR.OPEN_AGAIN]
    words += [_handbook_section()]
    assert len(words) > 20
    for w in words:
        assert "tailnet" not in w.lower(), w
        assert "443" not in w, w


def test_phone_status_says_alerts_carry_a_link_only_when_a_phone_destination_is_set_up(pc):
    D.store_for(pc.platform).add("Pocket", user_agent="test", address=PHONE)
    from iron_jarvis.phone import links as L

    assert not L.has_phone_destination(pc.platform)
    assert RP._status(pc.platform)["alert_links"] is False
    assert "Alerts on" not in _phone_status_text(pc)
    pc.platform.notifier.add_channel("pocket", PhoneKind())
    assert RP._status(pc.platform)["alert_links"] is True
    assert POCKET_LINKS in _phone_status_text(pc)
    # H-24: a Telegram group is a phone destination too, and is said with
    # why it has no link; the private chat keeps its link.
    pc.platform.notifier.add_channel("team", PhoneKind({"chat_id": -4242}))
    text = _phone_status_text(pc)
    assert POCKET_LINKS in text, text
    assert RP.NO_LINK.format(name="team (Telegram)", why=L.WHY_TELEGRAM_GROUP) in text, text
