"""Your phone (next leaps 11-a, third review): what a turn or an Undo from a
paired phone may not do, whatever door it arrives through.

  H1 THE TOOL CENSUS: every record tool (``settings/records
     .RECORD_TOOL_TIERS`` and ``RECORD_CREATE_TOOLS``) is classed, held for
     the PC (``phone/allowed.PHONE_HELD_TOOLS``) or safe from the phone
     (``PHONE_SAFE_RECORD_TOOLS``), never both, and no line is stale.
  H2 each held tool is refused by the registry in a turn from the phone, in
     its words, ledgered; ``mode_for`` answers deny there (so no card is
     shown); the same tool is not refused from the PC.
  H3 THE UNDO CENSUS: every record kind ``settings/records.restore`` serves is
     classed for an Undo from the phone (``PHONE_UNDO_KINDS`` or
     ``PC_UNDO_KINDS``), never both, and no line is stale.
  H4 through the real door: an Undo pressed on the phone of a change made on
     the PC puts back none of the PC-only kinds (the webhook end to end, then
     every PC-only kind and a key), on ``/undo/{id}`` and ``/changes/undo``;
     a phone-safe kind is not refused by it; the same Undo on the PC is not.
"""

from __future__ import annotations

import inspect
import json
import re
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import new_id
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.context import FROM_PHONE
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.settings import records as R
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import PermissionMode
from tests._fakes import phone_pc_only as PINNED

INSTALL = "install-word-for-the-phone-held-tests"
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


@asynccontextmanager
async def paired(door: PhoneDoor):
    transport = httpx.ASGITransport(app=door, client=(PHONE, 51000))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789",
                                 follow_redirects=False) as c:
        code, _ = door.codes.make()
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=SAME)
        assert r.status_code == 303, r.text
        yield c


def pc_client(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787",
                             headers={"Authorization": f"Bearer {INSTALL}"})


# --------------------------------------------------------------------------- #
# H1 / H2 tools
# --------------------------------------------------------------------------- #


def test_every_record_tool_is_classed_for_the_phone():
    universe = set(R.RECORD_TOOL_TIERS) | set(R.RECORD_CREATE_TOOLS)
    held = set(A.PHONE_HELD_TOOLS) & universe
    safe = set(A.PHONE_SAFE_RECORD_TOOLS)
    assert not held & safe, f"classed both ways: {sorted(held & safe)}"
    unclassed = sorted(universe - held - safe)
    assert not unclassed, (
        "a record tool is not classed for a turn from the phone; add it to phone/allowed.PHONE_HELD_TOOLS "
        f"(it lets something in or changes where data goes) or PHONE_SAFE_RECORD_TOOLS: {unclassed}"
    )
    assert not safe - universe, f"stale PHONE_SAFE_RECORD_TOOLS lines: {sorted(safe - universe)}"


def _ctx(p) -> ToolContext:
    return ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id="chat_phone_held")


def _held_words(name: str) -> str:
    """H-8: a tool in the pinned table is held in ITS words, wherever
    ``phone/allowed`` classes it today (a reclass is red here, not skipped)."""
    if name in PINNED.PC_ONLY_TOOLS:
        return getattr(A, PINNED.PC_ONLY_TOOLS[name][0])
    return A.PHONE_HELD_TOOLS[name]


# H-8: the live set AND the pinned table, so a tool moved out of
# PHONE_HELD_TOOLS still runs here (and goes red) instead of dropping out.
@pytest.mark.parametrize("name", sorted(set(A.PHONE_HELD_TOOLS) | set(PINNED.PC_ONLY_TOOLS)))
async def test_a_held_tool_is_refused_in_a_turn_from_the_phone(setup, name):
    app, _door = setup
    p = app.state.platform
    assert p.registry.get(name) is not None, f"{name} is not a tool any more: take it off PHONE_HELD_TOOLS"
    key = p.registry.get(name).perm_key()
    token = FROM_PHONE.set("phone_1")
    try:
        mode = p.permissions.mode_for(key)
        got = await p.registry.invoke(name, {}, _ctx(p), p.permissions, session_allow={name, key},
                                      card_allow={name, key})
    finally:
        FROM_PHONE.reset(token)
    assert mode is PermissionMode.DENY, "a lane would show a card the registry then refuses"
    assert got.ok is False
    assert _held_words(name) in (got.error or ""), got.error
    assert "Open this on your PC" in got.error
    with session_scope(p.engine) as db:
        rows = db.exec(select(ToolInvocation).where(ToolInvocation.tool == name)).all()
    assert rows and rows[-1].ok is False, "the refusal is in the ledger"
    # From the PC the same tool is not held.
    assert p.permissions.mode_for(key) is not PermissionMode.DENY
    assert A.tool_refusal(name) == ""


async def test_a_phone_safe_tool_is_not_held(setup):
    app, _door = setup
    p = app.state.platform
    token = FROM_PHONE.set("phone_1")
    try:
        assert p.permissions.mode_for("schedule_create") is not PermissionMode.DENY
        got = await p.registry.invoke("schedule_create", {}, _ctx(p), p.permissions,
                                      session_allow={"schedule_create"}, card_allow={"schedule_create"})
    finally:
        FROM_PHONE.reset(token)
    assert "on your PC" not in (got.error or "")


# --------------------------------------------------------------------------- #
# H3 the Undo census
# --------------------------------------------------------------------------- #


def _restore_kinds() -> set[str]:
    src = inspect.getsource(R.restore)
    named = set(re.findall(r'record == "(\w+)"', src))
    for group in re.findall(r"record in \(([^)]*)\)", src):
        named |= set(re.findall(r'"(\w+)"', group))
    return set(R._SNAP) | named


def test_every_record_kind_is_classed_for_an_undo_from_the_phone():
    kinds = _restore_kinds()
    assert {"webhook", "destination_removed", "app_removed", "model_server_removed"} <= kinds
    both = A.PHONE_UNDO_KINDS & A.PC_UNDO_KINDS
    assert not both, f"classed both ways: {sorted(both)}"
    unclassed = sorted(kinds - A.PHONE_UNDO_KINDS - A.PC_UNDO_KINDS)
    assert not unclassed, (
        "a record kind is not classed for an Undo from the phone; add it to phone/allowed.PC_UNDO_KINDS "
        f"(it lets something in or changes where data goes) or PHONE_UNDO_KINDS: {unclassed}"
    )
    stale = sorted((A.PHONE_UNDO_KINDS | A.PC_UNDO_KINDS) - kinds)
    assert not stale, f"stale Undo kind lines: {stale}"


# --------------------------------------------------------------------------- #
# H4 through the door
# --------------------------------------------------------------------------- #


async def test_an_undo_on_the_phone_does_not_put_back_a_webhook_the_pc_removed(setup, monkeypatch):
    import socket

    real_gai = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: (
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 80))]
            if str(host).lower() == "example.invalid"
            else real_gai(host, port, *a, **kw)
        ),
    )
    app, door = setup
    async with pc_client(app) as pc:
        made = await pc.post("/webhooks", json={"slug": "out", "direction": "outbound",
                                                "target_url": "http://example.invalid/hook",
                                                "event_types": ["session.completed"]})
        assert made.status_code == 200, made.text
        gone = await pc.delete("/webhooks/out")
        assert gone.status_code == 200, gone.text
        action_id = gone.json()["action_id"]
        assert action_id
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{action_id}", headers=SAME, content=json.dumps({}))
        assert u.status_code == 403, u.text
        assert u.json()["detail"] == A.UNDO_ON_PC
        hooks = await ph.get("/api/webhooks")
        assert hooks.status_code == 200, hooks.text
        assert hooks.json()["webhooks"] == [], "the phone's Undo put the webhook back"
    # The same Undo pressed on the PC still works.
    async with pc_client(app) as pc:
        back = await pc.post(f"/undo/{action_id}")
        assert back.status_code == 200, back.text
        assert [h["slug"] for h in (await pc.get("/webhooks")).json()["webhooks"]] == ["out"]


def _journal(platform, kind: str, pre: dict) -> str:
    inv_id = new_id("inv")
    with session_scope(platform.engine) as db:
        db.add(ToolInvocation(id=inv_id, session_id="chat", agent_run_id="chat", tool="config_set",
                              args_json="{}", verdict=PermissionMode.ALLOW, ok=True, output="",
                              reversibility="reversible"))
        db.add(UndoJournal(action_id=inv_id, session_id="chat", agent_run_id="chat", tool="config_set",
                           kind=kind, reversible=True, pre_inline=json.dumps(pre)))
        db.commit()
    return inv_id


def _undone(platform, inv_id: str) -> bool:
    with session_scope(platform.engine) as db:
        return db.get(ToolInvocation, inv_id).undone_at is not None


# H-8: the live set AND the pinned table (a kind moved to PHONE_UNDO_KINDS
# still runs here, and goes red).
@pytest.mark.parametrize("kind", sorted(A.PC_UNDO_KINDS | set(PINNED.PC_ONLY_UNDO_KINDS)))
async def test_an_undo_of_a_pc_only_kind_is_refused_on_the_phone(setup, kind):
    app, door = setup
    p = app.state.platform
    one = _journal(p, "record_restore", {"record": kind, "name": "x", "prior": None, "now": "[]"})
    two = _journal(p, "record_restore", {"record": kind, "name": "x", "prior": None, "now": "[]"})
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{one}", headers=SAME, content=json.dumps({}))
        assert u.status_code == 403, u.text
        assert u.json()["detail"] == A.UNDO_ON_PC
        many = await ph.post("/api/changes/undo", headers=SAME, json={"action_ids": [two]})
        assert many.status_code == 200, many.text
        assert many.json()["reverted"] == []
        assert [s["id"] for s in many.json()["skipped"]] == [two]
    assert not _undone(p, one) and not _undone(p, two)


async def test_a_key_is_not_put_back_from_the_phone(setup):
    app, door = setup
    p = app.state.platform
    one = _journal(p, "secret_restore", {"names": {"x": None}})
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{one}", headers=SAME, content=json.dumps({}))
    assert u.status_code == 403, u.text
    assert u.json()["detail"] == A.UNDO_KEY_ON_PC
    assert not _undone(p, one)


async def test_an_unreadable_record_undo_is_refused_on_the_phone(setup):
    app, door = setup
    p = app.state.platform
    inv_id = new_id("inv")
    with session_scope(p.engine) as db:
        db.add(ToolInvocation(id=inv_id, session_id="chat", agent_run_id="chat", tool="config_set",
                              args_json="{}", verdict=PermissionMode.ALLOW, ok=True, output="",
                              reversibility="reversible"))
        db.add(UndoJournal(action_id=inv_id, session_id="chat", agent_run_id="chat", tool="config_set",
                           kind="record_restore", reversible=True, pre_inline="not json"))
        db.commit()
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{inv_id}", headers=SAME, content=json.dumps({}))
    assert u.status_code == 403, u.text
    assert u.json()["detail"] == A.UNDO_CANNOT_TELL


async def test_a_phone_safe_kind_and_the_pc_are_not_refused_by_it(setup):
    app, door = setup
    p = app.state.platform
    safe = _journal(p, "record_restore", {"record": "schedule", "name": "x", "prior": None})
    pc_only = _journal(p, "record_restore", {"record": "webhook", "name": "x", "prior": None})
    async with paired(door) as ph:
        u = await ph.post(f"/api/undo/{safe}", headers=SAME, content=json.dumps({}))
    assert u.status_code != 403 and u.json().get("detail") != A.UNDO_ON_PC, u.text
    async with pc_client(app) as pc:
        v = await pc.post(f"/undo/{pc_only}")
    assert v.status_code != 403 and v.json().get("detail") != A.UNDO_ON_PC, v.text
