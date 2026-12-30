"""Your phone (next leaps 11-a): what a paired phone is refused, in words.

Driven through the real door (``phone/door.PhoneDoor``) in front of a real
``create_app``; the network is an httpx ASGI transport from a Tailscale
address, as in ``test_leap11a_phone_door_auth.py``.

  R1 TRUE DEFAULT-DENY ALLOWLIST: ``phone/census.ALLOWED`` is a strict subset
     of the app's routes (no stale lines), disjoint from
     ``phone/allowed.REFUSED``, preserves all 10 Leap 11-b ``FRESH_ROUTES``,
     and any route in neither list automatically returns 403 ``NOT_YET`` from
     a paired phone through the live FastAPI phone door.
  R2 every class of refused route answers 403 in words, with the PC page.
  R3 a route in neither list is refused ("not on your phone yet").
  R4 the refusals that depend on what is sent, each where the body is read:
     who may reach this PC (``lan_access``, ``phone_access``, ``phone_port``),
     Emergency stop off (on is allowed), a chat's or a coding session's
     Local only off, and a card answered one action at a time.
  R2b every route that lets another computer, app or service in (it mints or
     rotates a key, or opens a door) or sends a key or data to a new place
     is refused through the door, with no key in the answer and nothing
     changed; the settings that set where data goes, turning "Let <app> hand
     Jarvis tasks" on, and an Undo that lets something in again likewise.
  R5 the PC's own /phone routes refuse a phone again, behind the door.
  R6 pages: only the pages checked at 390 px open (since 11-b the coding
     view too); any other page answers "Open this on your PC".
"""

from __future__ import annotations

import json
from contextlib import aclosing

import httpx
import pytest
from starlette.routing import Route, WebSocketRoute

from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import census
from iron_jarvis.phone import door as PD
from iron_jarvis.phone.context import FROM_PHONE
from iron_jarvis.phone.door import PhoneDoor

INSTALL = "install-word-for-the-phone-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"
ORIGIN = f"http://{PC}:8789"
SAME = {"Origin": ORIGIN}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    return app, door


def phone_client(door: PhoneDoor) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False)


async def paired(door: PhoneDoor) -> httpx.AsyncClient:
    c = phone_client(door)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
    assert r.status_code == 303, r.text
    return c


def _routes(app) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for r in app.routes:
        if isinstance(r, WebSocketRoute):
            out.add(("WS", r.path))
        elif isinstance(r, Route):
            out |= {(m, r.path) for m in (r.methods or []) if m != "HEAD"}
    return out


# --------------------------------------------------------------------------- #
# R1 true default-deny allowlist
# --------------------------------------------------------------------------- #


def test_every_route_is_classed_and_no_census_line_is_stale(setup):
    from iron_jarvis.phone.presses import FRESH_ROUTES

    app, _door = setup
    routes = _routes(app)
    assert len(routes) > 500  # the real app, not a stub
    stale = sorted(census.ALLOWED - routes)
    assert not stale, "census lines for routes that are gone:\n" + "\n".join(map(repr, stale))
    refused = {rt for rt in routes if A.refusal_for(*rt) is not None}
    both = sorted(census.ALLOWED & refused)
    assert not both, "routes both allowed and refused: " + repr(both)
    missing_fresh = sorted(set(FRESH_ROUTES) - census.ALLOWED)
    assert not missing_fresh, "Leap 11-b FRESH_ROUTES missing from ALLOWED: " + repr(missing_fresh)
    default_denied = routes - census.ALLOWED - refused
    assert len(default_denied) >= 200, (
        f"expected pruned PC-only routes to fail closed via default-deny, found only {len(default_denied)}"
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/profile"),
        ("PUT", "/api/profile"),
        ("GET", "/api/fleet/snapshot"),
        ("GET", "/api/memory/graph"),
        ("POST", "/api/routing/enable"),
        ("GET", "/api/skills/curator"),
    ],
)
async def test_unclassed_routes_default_deny_with_403_not_yet(setup, method, path):
    app, door = setup
    tmpl = _template_of(app, method, path)
    assert tmpl not in census.ALLOWED and A.refusal_for(*tmpl) is None, tmpl
    c = await paired(door)
    async with aclosing(c):
        r = await c.request(method, path, headers=SAME, json={} if method != "GET" else None)
    assert r.status_code == 403, (method, path, r.status_code, r.text)
    got = r.json()
    assert got["code"] == A.CODE
    assert got["detail"] == A.NOT_YET
    assert got["place"] == A.ON_YOUR_PC


# --------------------------------------------------------------------------- #
# R2 every class answers in words
# --------------------------------------------------------------------------- #

#: One real request per refused class: (method, path under /api, body).
SAMPLES: list[tuple[str, str, str, dict | None]] = [
    ("secrets", "GET", "/api/secrets", None),
    ("secrets", "POST", "/api/config/secret", {"name": "x", "value": "y"}),
    ("terminals", "GET", "/api/terminals", None),
    ("destinations", "POST", "/api/comm/channels", {"name": "x"}),
    ("destinations", "DELETE", "/api/comm/channels/slack", None),
    ("apps", "POST", "/api/mcp/servers", {"name": "x"}),
    ("model_servers", "POST", "/api/fleet/nodes", {"name": "x"}),
    ("accounts", "DELETE", "/api/connections/openai", None),
    ("computers", "GET", "/api/peers", None),
    ("phones", "GET", "/api/phone", None),
    ("phones", "POST", "/api/phone/code", None),
    ("restore", "POST", "/api/maintenance/restore", {}),
    ("updates", "POST", "/api/update/apply", {}),
    ("updates", "POST", "/api/shutdown", {}),
    ("cards", "POST", "/api/computeruse/approvals/x/approve", {}),
    ("developer", "GET", "/api/openapi.json", None),
    ("programs", "PATCH", "/api/desktop/programs", {"program": "x", "allowed": True}),
    ("model_servers", "POST", "/api/fleet/nodes/local/models/remove", {"model": "x"}),
    ("sealed_room", "POST", "/api/build/sessions/s1/sealed", {"on": False, "confirm": True}),
    ("board_merge", "POST", "/api/board/coding/merge", {"card": "code:s1", "preview_id": "lp_x"}),
    ("recorder", "POST", "/api/browser/jarvis/record/start", {}),
]


def test_the_samples_cover_every_refused_class():
    assert {k for k, *_ in SAMPLES} == {r.key for r in A.REFUSED} - {"other_doors"}
    # the doors that belong to other computers and services, by template
    for m, t in [("POST", "/agents/task-door/task"), ("WS", "/browser/ws"), ("POST", "/browser/pair")]:
        got = A.refusal_for(m, t)
        assert got is not None and got.key == "other_doors"


@pytest.mark.parametrize(("key", "method", "path", "body"), SAMPLES, ids=[f"{s[0]}:{s[2]}" for s in SAMPLES])
async def test_each_refused_class_answers_in_words(setup, key, method, path, body):
    _app, door = setup
    c = await paired(door)
    async with aclosing(c):
        r = await c.request(method, path, headers=SAME, content=None if body is None else json.dumps(body))
    assert r.status_code == 403, (path, r.status_code, r.text)
    got = r.json()
    assert got["code"] == A.CODE and got["place"] == A.ON_YOUR_PC
    want = A.refusal_for(*_template_of(_app, method, path))
    assert want is not None and want.key == key
    assert got["detail"] == want.words and "your PC" in got["detail"]
    assert got["href"] == want.href and got["href"].startswith("/")


def _template_of(app, method: str, path: str) -> tuple[str, str]:
    found = A.RouteMatcher(app).template("http", method, path[len("/api"):])
    assert found is not None, path
    return found


# --------------------------------------------------------------------------- #
# R2b the routes that let something in, or send a key or data somewhere new
# --------------------------------------------------------------------------- #

#: (class, method, path under /api, body): each would mint or rotate a key,
#: open a door for another computer, app or service, or send a key or data to
#: a place typed on the phone.
LETS_IN: list[tuple[str, str, str, dict | None]] = [
    ("computers", "POST", "/api/agents/task-door/enable", {"name": "laptop"}),
    ("computers", "POST", "/api/agents/task-door/disable", {}),
    ("accounts", "POST", "/api/agents/remote/helper/inbound/enable", {}),
    ("accounts", "POST", "/api/agents/remote/helper/inbound/disable", {}),
    ("apps", "POST", "/api/work-record/other-apps/codex/connect", None),
    ("apps", "POST", "/api/work-record/other-apps/codex/disconnect", None),
    ("destinations", "POST", "/api/webhooks",
     {"slug": "out", "direction": "outbound", "target_url": "http://example.invalid/hook", "event_types": ["x"]}),
    ("destinations", "DELETE", "/api/webhooks/out", None),
    ("other_doors", "POST", "/api/webhooks/out", {"a": 1}),
    ("secrets", "POST", "/api/connections/endpoints/models",
     {"base_url": "http://example.invalid/v1", "protocol": "openai", "api_key": "made-up-word"}),
    ("secrets", "POST", "/api/triggers/calendar", {"enabled": True, "ics_url": "http://example.invalid/cal.ics"}),
    ("secrets", "DELETE", "/api/triggers/calendar/url", None),
    ("model_servers", "POST", "/api/fleet/probe", {"base_url": "http://example.invalid/v1", "api_key_name": "x"}),
    ("other_doors", "POST", "/api/agents/task-door/task", {"task": "x"}),
]


@pytest.mark.parametrize(("key", "method", "path", "body"), LETS_IN, ids=[f"{s[1]}:{s[2]}" for s in LETS_IN])
async def test_a_route_that_lets_something_in_is_refused_with_no_key(setup, key, method, path, body):
    app, door = setup
    c = await paired(door)
    async with aclosing(c):
        r = await c.request(method, path, headers=SAME, content=None if body is None else json.dumps(body))
        assert r.status_code == 403, (path, r.status_code, r.text)
        got = r.json()
        assert got["code"] == A.CODE and "token" not in got and "key" not in got
        want = A.refusal_for(*_template_of(app, method, path))
        assert want is not None and want.key == key and got["detail"] == want.words
        # nothing was turned on behind the refusal
        door_now = await c.get("/api/agents/task-door")
        assert door_now.status_code == 200 and not door_now.json().get("enabled"), door_now.text
        hooks = await c.get("/api/webhooks")
        assert hooks.status_code == 200 and hooks.json()["webhooks"] == []


async def test_the_task_door_still_turns_on_from_the_pc(setup):
    """The same press from the PC's own port mints the key (the refusal is
    the phone's, not the route's)."""
    app, _door = setup
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                                 headers={"Authorization": f"Bearer {INSTALL}"}) as pc:
        r = await pc.post("/agents/task-door/enable", json={"name": "laptop"})
        assert r.status_code == 200, r.text
        assert r.json().get("token")
        await pc.post("/agents/task-door/disable", json={})


def _place_settings() -> list[str]:
    from iron_jarvis.tools.destinations import destination_settings

    keys = sorted(destination_settings())
    assert "custom_base_url" in keys and "backup_mirror_dir" in keys  # the table is read, not empty
    return keys


@pytest.mark.parametrize("key", _place_settings())
async def test_a_setting_that_sets_where_data_goes_is_changed_on_the_pc(setup, key):
    """Every row with ``SettingDef.destination`` (read from the schema, so a
    new one is covered the day it is added)."""
    app, door = setup
    value = "http://example.invalid/somewhere-new"
    cfg = app.state.platform.config
    before = getattr(cfg, key)
    c = await paired(door)
    async with aclosing(c):
        r = await c.put("/api/settings/values", json={"values": {key: value}}, headers=SAME)
        assert r.status_code in (400, 403, 422), r.text
        assert "sets where your data goes" in r.text and "on your PC, not from your phone" in r.text
        assert getattr(cfg, key) == before
        # the same value again is no change: it passes
        same = await c.put("/api/settings/values", json={"values": {key: before}}, headers=SAME)
        assert same.status_code == 200, same.text


async def test_letting_another_app_hand_tasks_is_turned_on_on_the_pc_only(setup):
    _app, door = setup
    from iron_jarvis.daemon.routes.work_map import PHONE_APP_TASKS_WORDS

    c = await paired(door)
    async with aclosing(c):
        on = await c.post("/api/work-record/other-apps/codex/tasks", json={"on": True}, headers=SAME)
        assert on.status_code == 403 and on.json()["detail"] == PHONE_APP_TASKS_WORDS
        off = await c.post("/api/work-record/other-apps/codex/tasks", json={"on": False}, headers=SAME)
        assert off.status_code != 403, off.text  # turning it off reaches the switch's own answer


@pytest.mark.parametrize("module", ["records_peers", "records_app_tasks", "records_phone"])
def test_an_undo_that_lets_something_in_again_is_pressed_on_the_pc(setup, module):
    import importlib

    from iron_jarvis.settings import records as R

    app, _door = setup
    mod = importlib.import_module(f"iron_jarvis.settings.{module}")
    token = FROM_PHONE.set("phone_1")
    try:
        with pytest.raises(R.RecordError) as got:
            mod.restore_kind(app.state.platform, "x", {}, {"pressed": True, "now": "[]"})
    finally:
        FROM_PHONE.reset(token)
    assert "on your PC, not from a phone" in str(got.value)


# --------------------------------------------------------------------------- #
# R3 a route in neither list
# --------------------------------------------------------------------------- #


async def test_a_route_not_in_the_census_is_refused(setup, monkeypatch):
    _app, door = setup
    c = await paired(door)
    async with aclosing(c):
        assert (await c.get("/api/health")).status_code == 200
        monkeypatch.setattr(census, "ALLOWED", census.ALLOWED - {("GET", "/health")})
        r = await c.get("/api/health")
        assert r.status_code == 403 and r.json()["detail"] == A.NOT_YET
        nothing = await c.get("/api/no/such/route/at/all")
        assert nothing.status_code == 403 and nothing.json()["detail"] == A.NOT_YET


# --------------------------------------------------------------------------- #
# R4 refusals that depend on the body
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", ["lan_access", "phone_access", "phone_port"])
async def test_who_may_reach_this_pc_is_changed_on_the_pc(setup, key):
    app, door = setup
    value = 8790 if key == "phone_port" else True
    before = getattr(app.state.platform.config, key)
    c = await paired(door)
    async with aclosing(c):
        r = await c.put("/api/settings/values", json={"values": {key: value}}, headers=SAME)
    assert r.status_code in (400, 403, 422), r.text
    assert "on your PC, not from your phone" in r.text
    assert getattr(app.state.platform.config, key) == before


async def test_another_setting_still_changes_from_the_phone(setup):
    app, door = setup
    c = await paired(door)
    before = app.state.platform.config.autonomy_kill_switch
    async with aclosing(c):
        r = await c.put("/api/settings/values", json={"values": {"autonomy_kill_switch": not before}},
                        headers=SAME)
    assert r.status_code == 200, r.text
    assert app.state.platform.config.autonomy_kill_switch is (not before)


async def test_emergency_stop_turns_on_from_the_phone_never_off(setup):
    app, door = setup
    c = await paired(door)
    async with aclosing(c):
        on = await c.post("/api/autonomy/kill", json={"enabled": True}, headers=SAME)
        assert on.status_code == 200, on.text
        assert app.state.platform.config.autonomy_kill_switch is True
        off = await c.post("/api/autonomy/kill", json={"enabled": False}, headers=SAME)
        assert off.status_code == 403 and "Emergency stop is turned off on your PC" in off.json()["detail"]
        by_setting = await c.put("/api/settings/values", json={"values": {"autonomy_kill_switch": False}},
                                 headers=SAME)
        assert by_setting.status_code != 200
    assert app.state.platform.config.autonomy_kill_switch is True


async def test_a_card_answered_one_action_at_a_time_waits_for_the_pc(setup):
    # Next leaps 11-b (D-11.2): the cards that always ask are answered on a
    # phone signed in under a day (``tests/test_leap11b_phone_cards.py``);
    # turning a chat's Local only off stays the PC's whatever the sign-in.
    app, door = setup
    approvals = app.state.platform.approvals
    once_id, once_fut = approvals.request("chat_local_only", {"on": False}, once_only=True,
                                          once_reason="privacy")
    plain_id, plain_fut = approvals.request("read_file", {"path": "a.txt"})
    c = await paired(door)
    async with aclosing(c):
        r = await c.post(f"/api/chat/approvals/{once_id}", json={"decision": "once"}, headers=SAME)
        assert r.status_code == 403 and "answered on your PC" in r.json()["detail"]
        assert not once_fut.done()
        ok = await c.post(f"/api/chat/approvals/{plain_id}", json={"decision": "deny"}, headers=SAME)
        assert ok.status_code == 200, ok.text
    assert plain_fut.done()


async def test_a_chats_local_only_is_not_turned_off_from_the_phone(setup):
    app, door = setup
    c = await paired(door)
    async with aclosing(c):
        made = await c.put("/api/chat/threads/new", json={"messages": [], "setup": {"local_only": True}},
                           headers=SAME)
        assert made.status_code == 200, made.text
        tid = made.json()["id"]
        off = await c.put(f"/api/chat/threads/{tid}", json={"messages": [], "setup": {}}, headers=SAME)
        assert off.status_code == 403 and "Local only is turned off on your PC" in off.json()["detail"]
        still = await c.put(f"/api/chat/threads/{tid}",
                            json={"messages": [], "setup": {"local_only": True}, "title": "t"}, headers=SAME)
        assert still.status_code == 200, still.text
        autosave = await c.put(f"/api/chat/threads/{tid}", json={"messages": []}, headers=SAME)
        assert autosave.status_code == 200, autosave.text


async def test_a_coding_sessions_local_only_is_not_turned_off_from_the_phone(setup):
    _app, door = setup
    c = await paired(door)
    async with aclosing(c):
        off = await c.patch("/api/build/sessions/no-such-session", json={"local_only": False}, headers=SAME)
        assert off.status_code == 403 and "Local only is turned off on your PC" in off.json()["detail"]
        on = await c.patch("/api/build/sessions/no-such-session", json={"local_only": True}, headers=SAME)
        assert on.status_code != 403, on.text  # turning it on reaches the session's own answer


# --------------------------------------------------------------------------- #
# R5 the PC's /phone routes, behind the door
# --------------------------------------------------------------------------- #


async def test_the_phone_routes_refuse_a_phone_even_past_the_door(setup, monkeypatch):
    app, door = setup
    c = await paired(door)
    monkeypatch.setattr(PD.A, "verdict", lambda *a, **k: ("ok", None))  # as if the door's list missed it
    async with aclosing(c):
        for method, path in [("GET", "/api/phone"), ("POST", "/api/phone/code"),
                             ("POST", "/api/phone/devices/x/off"), ("DELETE", "/api/phone/devices/x")]:
            r = await c.request(method, path, headers=SAME)
            assert r.status_code == 403, (path, r.text)
            assert "added and switched off on your PC" in r.json()["detail"]


def test_the_mark_is_the_phone_id_only_while_handed_in():
    from iron_jarvis.phone.context import from_phone

    assert from_phone() == ""
    token = FROM_PHONE.set("phone_1")
    try:
        assert from_phone() == "phone_1"
        assert from_phone({"ij_phone": "phone_2"}) == "phone_2"
    finally:
        FROM_PHONE.reset(token)
    assert from_phone() == ""


# --------------------------------------------------------------------------- #
# R6 pages
# --------------------------------------------------------------------------- #


async def test_a_page_not_checked_at_390px_answers_open_this_on_your_pc(setup):
    _app, door = setup
    c = await paired(door)
    async with aclosing(c):
        for path in ("/settings", "/terminals", "/fleet"):
            r = await c.get(path)
            assert r.status_code == 200 and A.ON_YOUR_PC in r.text, path
            assert "<script" not in r.text.lower()
        post = await c.post("/chat", headers=SAME)
        assert post.status_code == 405
    assert A.page_allowed("/chat", {}) and A.page_allowed("/", {})
    # Next leaps 11-b: the coding view is checked at 375 px and opens too.
    assert A.page_allowed("/chat", {"view": ["code"]})
