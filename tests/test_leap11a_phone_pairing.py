"""Your phone (next leaps 11-a): pairing a phone at its door.

Driven through the real door (``phone/door.PhoneDoor``) in front of a real
``create_app``, as in ``test_leap11a_phone_door_auth.py``; the one stand-in
is the network (an httpx ASGI transport from a Tailscale address).

  P1 the code: six digits, one use, ten minutes, five wrong tries end it
     (with a ``phone.code_ended`` event), ten tries a minute, and the paired
     computers' code is not the phone's.
  P2 the cookie: HttpOnly, SameSite=Lax, Path=/, kept 30 days; Secure
     only on https (strict origin_ok() defends mutating requests and sockets).
  P3 only the key's hash is stored, and no view of a phone carries the key
     or its hash.
  P4 the QR code holds only the address of the pairing page, never the code.
  P5 a phone unused for 30 days is asked to pair again; at most ten phones.
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import phone as PR
from iron_jarvis.peers.codes import PairingCodes
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import door as PD
from iron_jarvis.phone.door import PhoneDoor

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


def phone_client(door: PhoneDoor, *, scheme: str = "http") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"{scheme}://{PC}:8789", follow_redirects=False)


async def _try(c: httpx.AsyncClient, code: str, name: str = "Pocket", origin: str = ORIGIN) -> httpx.Response:
    return await c.post("/pair", data={"code": code, "name": name}, headers={"Origin": origin})


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _wrong(code: str) -> str:
    return "".join(str((int(ch) + 1) % 10) for ch in code)


async def test_a_code_works_once(setup):
    _app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        assert len(code) == 6 and code.isdigit()
        first = await _try(c, code)
        assert first.status_code == 303
        again = await _try(c, code)
        assert again.status_code == 403
        assert PD.NOT_SHOWING in again.text


async def test_a_wrong_code_is_refused_in_words_and_five_end_it(setup):
    app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        for _ in range(4):
            r = await _try(c, _wrong(code))
            assert r.status_code == 401 and PD.CODE_WRONG in r.text
        fifth = await _try(c, _wrong(code))
        assert fifth.status_code == 403 and PD.CODE_USED_UP in fifth.text
        # the right code no longer works once it ended
        assert (await _try(c, code)).status_code == 403
    kinds = [e.type for e in app.state.platform.event_bus.history]
    assert "phone.code_ended" in kinds
    assert D.store_for(app.state.platform).list() == []


async def test_a_code_ends_after_ten_minutes(setup):
    _app, door = setup
    clock = _Clock()
    door.codes = PairingCodes(clock=clock)
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        clock.t += 600
        r = await _try(c, code)
        assert r.status_code == 403 and PD.CODE_EXPIRED in r.text


async def test_ten_tries_a_minute_then_wait(setup):
    _app, door = setup
    clock = _Clock()
    door.codes = PairingCodes(clock=clock)
    async with phone_client(door) as c:
        for _ in range(10):
            fresh, _ = door.codes.make()  # a fresh code each time, so wrong tries never end it
            assert (await _try(c, _wrong(fresh))).status_code == 401
        code, _ = door.codes.make()
        late = await _try(c, code)
        assert late.status_code == 429 and PD.TOO_MANY in late.text
        clock.t += 61
        assert (await _try(c, code)).status_code == 303


async def test_the_paired_computers_code_is_not_the_phones(setup):
    app, door = setup
    computers = PairingCodes()
    app.state.platform._pairing_codes = computers
    async with phone_client(door) as c:
        theirs, _ = computers.make()
        r = await _try(c, theirs)
        assert r.status_code == 403 and PD.NOT_SHOWING in r.text


async def test_the_cookie_is_httponly_samesite_lax_and_kept_thirty_days(setup):
    _app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        r = await _try(c, code)
    raw = r.headers["set-cookie"]
    parts = [p.strip() for p in raw.split(";")]
    assert parts[0].startswith(f"{D.COOKIE}=")
    assert "HttpOnly" in parts and "SameSite=Lax" in parts and "Path=/" in parts
    assert f"Max-Age={30 * 86400}" in parts
    assert "Secure" not in parts  # plain http over Tailscale
    secure = PD.set_cookie_header({"scheme": "https"}, "x.y")[1].decode()
    assert "Secure" in secure


async def test_only_the_hash_of_the_key_is_stored(setup):
    app, door = setup
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        r = await _try(c, code)
    value = r.cookies.get(D.COOKIE)
    phone_id, key = value.split(".", 1)
    assert len(key) >= 40  # 32 random bytes
    from sqlmodel import Session, select

    from iron_jarvis.phone.models import PhoneDevice

    with Session(app.state.platform.engine) as db:
        rows = db.exec(select(PhoneDevice)).all()
    assert len(rows) == 1 and rows[0].id == phone_id
    stored = rows[0].model_dump()
    assert all(key not in str(v) for v in stored.values())
    assert stored["key_hash"] == D.key_hash(key) and len(stored["key_hash"]) == 64
    # no view of a phone carries the key or its hash
    view = D.store_for(app.state.platform).list()
    assert view and "key_hash" not in view[0]
    assert all(stored["key_hash"] not in str(v) and key not in str(v) for v in view[0].values())


def test_the_qr_code_holds_only_the_pairing_address(setup, monkeypatch):
    app, door = setup
    seen: list[str] = []
    monkeypatch.setattr(PR.N, "tailscale_addresses", lambda: [PC])
    monkeypatch.setattr(PR, "_qr_svg", lambda text: (seen.append(text), b"<svg/>")[1])
    code, _ = door.codes.make()
    tc = TestClient(app)
    h = {"Authorization": f"Bearer {INSTALL}"}
    r = tc.get("/phone/qr.svg", params={"address": PC}, headers=h)
    assert r.status_code == 200, r.text
    other = tc.get("/phone/qr.svg", params={"address": "100.64.9.9"}, headers=h)
    assert other.status_code == 400
    assert seen == [f"http://{PC}:8789/pair"]
    assert code not in seen[0]


async def test_a_phone_unused_for_thirty_days_pairs_again(setup, monkeypatch):
    app, door = setup
    now = [utcnow()]
    platform = app.state.platform
    monkeypatch.setitem(D._STORES, platform.engine, D.PhoneDevices(platform.engine, clock=lambda: now[0]))
    async with phone_client(door) as c:
        code, _ = door.codes.make()
        await _try(c, code)
        assert (await c.get("/api/health")).status_code == 200
        now[0] += timedelta(days=30, seconds=1)
        r = await c.get("/api/health")
        assert r.status_code == 401 and PD.IDLE_WORDS in r.json()["detail"]
        page = await c.get("/chat")
        assert page.headers["location"] == "/pair?why=idle"


async def test_at_most_ten_phones(setup):
    _app, door = setup
    async with phone_client(door) as c:
        for i in range(D.MAX_PHONES):
            code, _ = door.codes.make()
            assert (await _try(c, code, name=f"Phone {i}")).status_code == 303
            c.cookies.clear()
        door.codes = PairingCodes()
        code, _ = door.codes.make()
        r = await _try(c, code, name="One too many")
        assert r.status_code == 409 and "already has 10 paired phones" in r.text
