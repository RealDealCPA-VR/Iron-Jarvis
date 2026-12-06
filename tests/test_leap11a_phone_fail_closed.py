"""Your phone (next leaps 11-a, H-6): the phone's door FAILS CLOSED, and the
install token leaves it masked by every path a message can take.

Driven through the real door (``phone/door.PhoneDoor``) in front of a real
``create_app`` (its real undo route, registry and permission engine), as in
``test_leap11a_phone_held.py``. The stand-ins are the network (an httpx ASGI
transport from a Tailscale address) and, for the frames no route of today
sends, a small inner app or dashboard that would send them.

  F1 THE UNDO CENSUS, closed: every journal kind ``routes/undo.perform_undo``
     has a branch for and every file kind of ``tools/undo`` is classed for an
     Undo from the phone (``PHONE_UNDO_JOURNAL_KINDS``, ``PC_UNDO_JOURNAL_
     KINDS`` or ``record_restore``), never both.
  F2 through the door, on ``/undo/{id}`` and ``/changes/undo``: a record kind
     added later, an empty record, a record with no kind, a value that is no
     record, a record that cannot be read (its reader raises), a journal kind
     added later and a row with no journal kind are each refused in words
     and nothing is undone; the PC is not refused by it.
  F3 a reader that raises refuses: where the work came from cannot be read
     (the context, ``from_phone`` itself), and the hold's own decision
     (``_held``, the held-tool list) raising holds the tool in a turn from
     the phone and in work that runs on its own once a phone was paired; a
     route that cannot be asked is refused, never skipped.
  F4 the install token (a made-up value) leaves the door masked by every
     path: an events socket's text frame (JSON), a frame's bytes, a close
     frame's reason, a refused socket's answer, an API body split across two
     chunks, a header, and a page the dashboard answers; a streamed event
     is never held back for the next chunk (review 1).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import context as C
from iron_jarvis.phone import door as PD
from iron_jarvis.phone.context import FROM_PHONE
from iron_jarvis.tools import undo as TU
from iron_jarvis.tools.permissions import PermissionMode
from tests.test_leap11a_phone_door_auth import _next, _open_socket, pair, phone_client
from tests.test_leap11a_phone_held import (
    INSTALL,
    SAME,
    _ctx,
    _journal,
    _undone,
    paired,
    pc_client,
    setup,  # noqa: F401 — the fixture
)

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- #
# F1 the census of journal kinds
# --------------------------------------------------------------------------- #


def _undo_branches() -> set[str]:
    text = (ROOT / "src/iron_jarvis/daemon/routes/undo.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    return set(re.findall(r'journal_kind == "(\w+)"', text))


def test_every_journal_kind_is_classed_for_an_undo_from_the_phone():
    branches = _undo_branches()
    assert {"setting_restore", "secret_restore", "record_restore"} <= branches, branches
    kinds = branches | set(TU.ONE_FILE_KINDS) | {TU.PATCH_UNDO_KIND}
    classed = A.PHONE_UNDO_JOURNAL_KINDS | A.PC_UNDO_JOURNAL_KINDS | {A.RECORD_JOURNAL_KIND}
    both = A.PHONE_UNDO_JOURNAL_KINDS & (A.PC_UNDO_JOURNAL_KINDS | {A.RECORD_JOURNAL_KIND})
    assert not both, f"classed both ways: {sorted(both)}"
    unclassed = sorted(kinds - classed)
    assert not unclassed, (
        "an undo journal kind is not classed for an Undo from the phone; add it to phone/allowed"
        f".PHONE_UNDO_JOURNAL_KINDS (it puts back only your own work) or PC_UNDO_JOURNAL_KINDS: {unclassed}"
    )


# --------------------------------------------------------------------------- #
# F2 an unknown kind, an empty record, an unreadable one: refused
# --------------------------------------------------------------------------- #

#: Each journal row an Undo pressed on the phone must refuse: (journal kind,
#: the captured inverse as stored).
DEEP = "[" * 200_000 + "]" * 200_000  # json.loads raises RecursionError: a reader that raises
REFUSED_ROWS = {
    "a_record_kind_added_later": ("record_restore", json.dumps({"record": "a_kind_added_later", "name": "x"})),
    "an_empty_record": ("record_restore", "{}"),
    "a_record_with_no_kind": ("record_restore", json.dumps({"record": "", "name": "x"})),
    "a_record_kind_that_is_no_word": ("record_restore", json.dumps({"record": ["schedule"], "name": "x"})),
    "no_record_at_all": ("record_restore", "[]"),
    "a_null_record": ("record_restore", "null"),
    "a_record_whose_reader_raises": ("record_restore", DEEP),
    "a_journal_kind_added_later": ("a_journal_kind_added_later",
                                   json.dumps({"record": "schedule", "name": "x", "prior": None})),
    "a_row_with_no_journal_kind": ("", json.dumps({"record": "schedule", "name": "x", "prior": None})),
}


def _raw_journal(platform, kind: str, pre_inline: str) -> str:
    inv_id = _journal(platform, kind, {})
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import UndoJournal

    with session_scope(platform.engine) as db:
        row = db.get(UndoJournal, inv_id)
        row.pre_inline = pre_inline
        db.add(row)
        db.commit()
    return inv_id


@pytest.mark.parametrize("case", sorted(REFUSED_ROWS))
async def test_an_undo_the_phone_cannot_class_is_refused(setup, case):  # noqa: F811
    app, door = setup
    p = app.state.platform
    kind, pre = REFUSED_ROWS[case]
    one = _raw_journal(p, kind, pre)
    two = _raw_journal(p, kind, pre)
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{one}", headers=SAME, content=json.dumps({}))
        assert u.status_code == 403, u.text
        # Review 1: refused in words that claim nothing about what it changes
        # (UNDO_ON_PC says it reaches this PC or your data, which is unknown).
        assert u.json()["detail"] == A.UNDO_CANNOT_TELL
        many = await ph.post("/api/changes/undo", headers=SAME, json={"action_ids": [two]})
        assert many.status_code == 200, many.text
        assert many.json()["reverted"] == []
        assert [s["id"] for s in many.json()["skipped"]] == [two]
    assert not _undone(p, one) and not _undone(p, two)
    if case != "a_record_whose_reader_raises":
        # The PC is not refused by the phone's check (it may refuse for its own
        # reasons: a kind it cannot put back).
        async with pc_client(app) as pc:
            v = await pc.post(f"/undo/{one}")
        assert v.json().get("detail") != A.UNDO_ON_PC, v.text


async def test_a_phone_safe_journal_kind_is_not_refused_by_it(setup):  # noqa: F811
    app, door = setup
    p = app.state.platform
    safe = _journal(p, "record_restore", {"record": "schedule", "name": "x", "prior": None})
    skill = _journal(p, "skill_restore", {})
    async with paired(door) as ph:
        for inv in (safe, skill):
            u = await ph.post(f"/api/undo/{inv}", headers=SAME, content=json.dumps({}))
            assert u.json().get("detail") not in (A.UNDO_ON_PC, A.UNDO_KEY_ON_PC), u.text


# --------------------------------------------------------------------------- #
# F3 a reader that raises refuses
# --------------------------------------------------------------------------- #


class _Unreadable:
    """A context variable whose read raises (the door still sets it)."""

    def __init__(self, real) -> None:
        self.real = real

    def get(self, *a, **k):
        raise RuntimeError("cannot read where this came from")

    def set(self, v):
        return self.real.set(v)

    def reset(self, t):
        return self.real.reset(t)


async def test_an_undo_whose_origin_cannot_be_read_is_refused(setup, monkeypatch):  # noqa: F811
    app, door = setup
    p = app.state.platform
    one = _journal(p, "record_restore", {"record": "webhook", "name": "x", "prior": None, "now": "[]"})
    async with paired(door) as ph:
        monkeypatch.setattr(C, "FROM_PHONE", _Unreadable(FROM_PHONE))
        assert C.from_phone() == C.UNREADABLE
        u = await ph.post(f"/api/undo/{one}", headers=SAME, content=json.dumps({}))
    assert u.status_code == 403, u.text
    assert u.json()["detail"] == A.UNDO_ON_PC
    assert not _undone(p, one)


async def test_an_undo_whose_phone_check_raises_is_refused(setup, monkeypatch):  # noqa: F811
    app, door = setup
    p = app.state.platform
    one = _journal(p, "record_restore", {"record": "schedule", "name": "x", "prior": None})

    def boom(*a, **k):
        raise RuntimeError("the phone check could not run")

    async with paired(door) as ph:
        monkeypatch.setattr(C, "from_phone", boom)
        u = await ph.post(f"/api/undo/{one}", headers=SAME, content=json.dumps({}))
    assert u.status_code == 403, u.text
    assert u.json()["detail"] == A.UNDO_CANNOT_TELL
    assert not _undone(p, one)


def _boom(*a, **k):
    raise RuntimeError("the hold could not be decided")


class _RaisingTable(dict):
    def __contains__(self, key):
        raise RuntimeError("the held-tool list cannot be read")

    def get(self, *a, **k):
        raise RuntimeError("the held-tool list cannot be read")


@pytest.mark.parametrize("fault", ["the_decision_raises", "the_held_list_raises"])
async def test_a_hold_that_raises_holds_the_tool_in_a_turn_from_the_phone(setup, monkeypatch, fault):  # noqa: F811
    app, _door = setup
    p = app.state.platform
    name = "webhook_add"
    key = p.registry.get(name).perm_key()
    if fault == "the_decision_raises":
        monkeypatch.setattr(A, "_held", _boom)
    else:
        monkeypatch.setattr(A, "PHONE_HELD_TOOLS", _RaisingTable())
        monkeypatch.setattr(A, "PHONE_HELD_WHEN", _RaisingTable())
    token = FROM_PHONE.set("phone_1")
    try:
        mode = p.permissions.mode_for(key)
        got = await p.registry.invoke(name, {"slug": "out", "direction": "outbound",
                                             "target_url": "http://example.invalid/hook"},
                                      _ctx(p), p.permissions, session_allow={name, key}, card_allow={name, key})
    finally:
        FROM_PHONE.reset(token)
    assert mode is PermissionMode.DENY, "a lane would show a card the registry then refuses"
    assert got.ok is False
    assert A.CANNOT_TELL in (got.error or ""), got.error
    async with pc_client(app) as pc:
        hooks = (await pc.get("/webhooks")).json()["webhooks"]
    assert hooks == [], "a hold that could not be decided let the webhook in"


async def test_a_hold_that_raises_holds_work_on_its_own_once_a_phone_was_paired(setup, monkeypatch):  # noqa: F811
    app, door = setup
    p = app.state.platform
    async with paired(door):
        pass
    name = "webhook_add"
    key = p.registry.get(name).perm_key()
    monkeypatch.setattr(A, "_held", _boom)
    assert not C.from_phone() and not C.pc_started()
    got = await p.registry.invoke(name, {"slug": "out", "direction": "outbound",
                                         "target_url": "http://example.invalid/hook"},
                                  _ctx(p), p.permissions, session_allow={name, key}, card_allow={name, key})
    assert got.ok is False
    assert A.CANNOT_TELL in (got.error or ""), got.error
    # The registry's own question holds too, not only the card's (which the
    # registry asks first): ``held_for_pc`` behind ``mode_for``.
    assert await A.held_for_pc(name, {"slug": "out"}, p.engine) == A.CANNOT_TELL


def test_a_tool_check_whose_origin_cannot_be_read_holds(monkeypatch):
    monkeypatch.setattr(C, "from_phone", _boom)
    assert A.tool_refusal("schedule_create") == A.CANNOT_TELL


async def test_a_route_that_cannot_be_asked_is_refused_not_skipped(setup):  # noqa: F811
    from starlette.routing import Route

    app, door = setup

    class _Unaskable(Route):
        def matches(self, scope):  # noqa: ANN001
            raise RuntimeError("this route cannot be asked")

    app.router.routes.insert(0, _Unaskable("/health-unaskable", lambda r: None))
    try:
        async with paired(door) as ph:
            r = await ph.get("/api/health")
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == A.NOT_YET
    finally:
        del app.router.routes[0]


# --------------------------------------------------------------------------- #
# F4 the install token leaves masked by every path
# --------------------------------------------------------------------------- #

STARS = "*" * len(INSTALL)


async def test_an_events_socket_frame_carrying_the_install_token_reaches_the_phone_masked(setup):  # noqa: F811
    app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    bus = app.state.platform.event_bus
    mark = await bus.publish("phone.changed", {"phone_id": "x", "what": "mark"})
    await bus.publish("phone.changed", {"phone_id": "x", "what": f"token={INSTALL}"})
    outbox, task, _inbox = await _open_socket(door, cookie, query=f"since={mark.id}")
    try:
        assert (await _next(outbox))["type"] == "websocket.accept"
        got = await _next(outbox)
        assert got["type"] == "websocket.send"
        assert INSTALL not in got["text"], got
        assert json.loads(got["text"]) and f"token={STARS}" in got["text"], got
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _leaky_socket(scope, receive, send):  # noqa: ANN001
    """An inner app that would hand the token out by every path a socket
    frame has."""
    await receive()  # the connect
    await send({"type": "websocket.accept", "headers": [(b"x-leak", INSTALL.encode()),
                                                         (b"set-cookie", b"a=b")]})
    await send({"type": "websocket.send", "text": json.dumps({"token": INSTALL})})
    await send({"type": "websocket.send", "bytes": f"raw {INSTALL}".encode()})
    await send({"type": "websocket.close", "code": 1011, "reason": f"failed with {INSTALL}"})


async def _leaky_denial(scope, receive, send):  # noqa: ANN001
    """An inner app that refuses the socket with an HTTP answer."""
    await receive()
    await send({"type": "websocket.http.response.start", "status": 403,
                "headers": [(b"x-leak", INSTALL.encode())]})
    await send({"type": "websocket.http.response.body", "body": f"no: {INSTALL}".encode()})


def _all_text(messages: list[dict[str, Any]]) -> str:
    return json.dumps(messages, default=lambda b: bytes(b).decode("latin-1"))


async def _socket_frames(door, cookie, app) -> list[dict[str, Any]]:  # noqa: ANN001
    door.app = app
    outbox, task, _inbox = await _open_socket(door, cookie)
    await asyncio.wait_for(task, 10.0)
    frames = []
    while not outbox.empty():
        frames.append(outbox.get_nowait())
    return frames


async def test_every_socket_frame_path_reaches_the_phone_masked(setup, monkeypatch):  # noqa: F811
    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    monkeypatch.setattr(PD.A, "verdict", lambda *a, **k: ("ok", None))
    frames = await _socket_frames(door, cookie, _leaky_socket)
    types = [f["type"] for f in frames]
    assert types == ["websocket.accept", "websocket.send", "websocket.send", "websocket.close"], frames
    assert INSTALL not in _all_text(frames), frames
    accept, text, raw, closed = frames
    assert dict(accept["headers"])[b"x-leak"] == STARS.encode()
    assert b"set-cookie" not in dict(accept["headers"])
    assert json.loads(text["text"]) == {"token": STARS}
    assert raw["bytes"] == f"raw {STARS}".encode()
    assert closed["reason"] == f"failed with {STARS}" and closed["code"] == 1011

    denied = await _socket_frames(door, cookie, _leaky_denial)
    assert [f["type"] for f in denied] == ["websocket.http.response.start", "websocket.http.response.body"]
    assert INSTALL not in _all_text(denied), denied


async def test_an_api_body_split_across_chunks_reaches_the_phone_masked(setup, monkeypatch):  # noqa: F811
    _app, door = setup
    half = len(INSTALL) // 2

    async def leaky(scope, receive, send):  # noqa: ANN001
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/plain"), (b"x-leak", INSTALL.encode())]})
        await send({"type": "http.response.body", "body": f"a {INSTALL[:half]}".encode(), "more_body": True})
        await send({"type": "http.response.body", "body": INSTALL[half:].encode(), "more_body": True})
        await send({"type": "http.response.body", "body": f" and {INSTALL}".encode(), "more_body": True})
        await send({"type": "http.response.body", "body": b" end"})

    async with phone_client(door) as c:
        await pair(door, c)
        door.app = leaky
        monkeypatch.setattr(PD.A, "verdict", lambda *a, **k: ("ok", None))
        r = await c.get("/api/anything")
    assert INSTALL not in r.text and INSTALL not in json.dumps(list(r.headers.multi_items()))
    assert r.text == f"a {STARS} and {STARS} end", r.text
    assert r.headers["x-leak"] == STARS


async def test_a_streamed_event_reaches_the_phone_before_the_next_chunk(setup):  # noqa: F811
    """Review 1: masking never holds a streamed reply back. An approval card
    sent on ``/chat/stream`` while the turn then waits for its answer reaches
    the phone whole at once, through the real door and its real route check
    (a fixed hold-back of the token's length kept the card until the turn
    ended)."""
    from tests.test_leap11a_phone_door_auth import PC, PHONE

    _app, door = setup
    async with phone_client(door) as c:
        cookie = await pair(door, c)
    card = b'event: ask\ndata: {"id": "c1", "words": "May I write notes.txt?"}\n\n'
    sent, answer = asyncio.Event(), asyncio.Event()

    async def chat_stream(scope, receive, send):  # noqa: ANN001
        assert scope["path"] == "/chat/stream"
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body", "body": card, "more_body": True})
        sent.set()
        await answer.wait()  # the turn waits for the answer to the card
        await send({"type": "http.response.body", "body": b"event: done\ndata: {}\n\n"})

    door.app = chat_stream
    outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    scope = {
        "type": "http", "method": "POST", "path": "/api/chat/stream", "raw_path": b"/api/chat/stream",
        "query_string": b"", "http_version": "1.1", "scheme": "http", "root_path": "",
        "headers": [(b"host", f"{PC}:8789".encode()), (b"origin", SAME["Origin"].encode()),
                    (b"content-type", b"application/json"), (b"cookie", f"{PD.D.COOKIE}={cookie}".encode())],
        "server": (PC, 8789), "client": (PHONE, 51000), "asgi": {"version": "3.0"},
    }

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    task = asyncio.ensure_future(door(scope, receive, outbox.put))
    try:
        await asyncio.wait_for(sent.wait(), 10.0)
        # The door's send is awaited inside the app's: everything the door
        # sent for the card is in the outbox now.
        got = []
        while not outbox.empty():
            got.append(outbox.get_nowait())
        assert got and got[0]["type"] == "http.response.start" and got[0]["status"] == 200, got
        body = b"".join(m.get("body", b"") for m in got if m["type"] == "http.response.body")
        assert body == card, f"while the card waits, the phone has: {body!r}"
    finally:
        answer.set()
        await asyncio.wait_for(task, 10.0)


def test_a_token_split_at_any_point_across_chunks_is_masked():
    """Every split of a body around the token, in two chunks and in one byte
    at a time, leaves masked; what cannot start the token is never held."""
    for tok in (INSTALL, "aaab"):  # "aaab": a tail that repeats the token's start
        stars = "*" * len(tok)
        text = f"x {tok} y aa{tok}a".encode()
        want = f"x {stars} y aa{stars}a".encode()
        for k in range(len(text) + 1):
            m = PD._Masker(tok)
            out = m.chunk(text[:k], True) + m.chunk(text[k:], False)
            assert out == want, (tok, k, out)
        m = PD._Masker(tok)
        out = b"".join(m.chunk(text[i:i + 1], True) for i in range(len(text))) + m.chunk(b"", False)
        assert out == want, out
        m = PD._Masker(tok)
        assert m.chunk(b"data: done\n\n", True) == b"data: done\n\n"


async def test_a_page_the_dashboard_answers_reaches_the_phone_masked(setup):  # noqa: F811
    _app, door = setup

    def dashboard(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"x-leak": INSTALL, "content-type": "text/html"},
                              stream=httpx.ByteStream(f"<p>{INSTALL}</p>".encode()))

    async with phone_client(door) as c:
        await pair(door, c)
        door._http = httpx.AsyncClient(transport=httpx.MockTransport(dashboard), base_url="http://127.0.0.1:1")
        try:
            r = await c.get("/chat")
        finally:
            await door._http.aclose()
            door._http = None
    assert r.status_code == 200, r.text
    assert INSTALL not in r.text and r.text == f"<p>{STARS}</p>"
    assert r.headers["x-leak"] == STARS


async def _page_through_door(door, dashboard, accept: str) -> httpx.Response:  # noqa: ANN001
    async with phone_client(door) as c:
        await pair(door, c)
        door._http = httpx.AsyncClient(transport=httpx.MockTransport(dashboard), base_url="http://127.0.0.1:1")
        try:
            return await c.get("/chat", headers={"Accept-Encoding": accept})
        finally:
            await door._http.aclose()
            door._http = None


async def test_a_page_a_browser_asks_compressed_reaches_the_phone_masked(setup):  # noqa: F811
    """A phone browser asks for gzip; a dashboard that honours it would send
    bytes the masker cannot read. The door asks the dashboard for plain bytes
    (review 1: it passed the phone's Accept-Encoding on)."""
    import gzip

    _app, door = setup
    asked: list[str] = []

    def dashboard(request: httpx.Request) -> httpx.Response:
        enc = request.headers.get("accept-encoding", "")
        asked.append(enc)
        body = f"<script>const t='{INSTALL}'</script>".encode()
        if "gzip" in enc:
            return httpx.Response(200, headers={"content-type": "text/html", "content-encoding": "gzip"},
                                  stream=httpx.ByteStream(gzip.compress(body)))
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=httpx.ByteStream(body))

    r = await _page_through_door(door, dashboard, "gzip, deflate, br")
    assert asked == ["identity"], asked
    assert r.status_code == 200, r.text
    assert INSTALL not in r.text and r.text == f"<script>const t='{STARS}'</script>"


async def test_a_page_the_dashboard_compresses_anyway_reaches_the_phone_masked(setup):  # noqa: F811
    """A dashboard that compresses whatever it was asked: the door reads the
    plain bytes, masks them, and sends them plain (no content-encoding)."""
    import gzip

    _app, door = setup
    body = f"<p>{INSTALL}</p>".encode()

    def dashboard(request: httpx.Request) -> httpx.Response:
        packed = gzip.compress(body)
        return httpx.Response(200, headers={"content-type": "text/html", "content-encoding": "gzip",
                                            "content-length": str(len(packed))},
                              stream=httpx.ByteStream(packed))

    r = await _page_through_door(door, dashboard, "gzip")
    assert r.status_code == 200, r.text
    assert "content-encoding" not in r.headers
    assert INSTALL not in r.text and r.text == f"<p>{STARS}</p>"


async def test_a_page_in_a_compression_the_door_cannot_read_is_refused(setup):  # noqa: F811
    """A compression the door cannot decode (so cannot mask) is refused in
    plain words, never passed on with the encoding stripped."""
    _app, door = setup

    def dashboard(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html", "content-encoding": "br"},
                              stream=httpx.ByteStream(b"\x8b\x02\x80" + INSTALL.encode()))

    r = await _page_through_door(door, dashboard, "br")
    assert r.status_code == 502, r.text
    assert r.text == PD.PAGE_UNREADABLE
    assert INSTALL not in r.text


def test_the_masker_masks_every_value_of_a_message():
    m = PD._Masker(INSTALL)
    out = m.message({"type": "websocket.close", "code": 1000, "reason": INSTALL,
                     "extra": [INSTALL.encode(), {"k": INSTALL}]})
    assert INSTALL not in json.dumps(out, default=lambda b: b.decode())
    assert out["code"] == 1000 and out["type"] == "websocket.close"
    # the token as JSON writes it inside a string is masked too
    tok = 'word"with' + chr(92) + "quote"
    odd = PD._Masker(tok)
    masked = odd.str(json.dumps({"t": tok}))
    assert tok not in masked and json.dumps(tok)[1:-1] not in masked, masked
