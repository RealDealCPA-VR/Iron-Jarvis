"""Route, auth, phone-refusal, and wiring tests for On-Demand Sealed Micro-Apps."""

from __future__ import annotations

from contextlib import aclosing
import html as html_lib
from pathlib import Path

import httpx
import pytest
from sqlmodel import SQLModel

from iron_jarvis.core.events import EventType
from iron_jarvis.daemon.app import create_app
from iron_jarvis.microapps.bridge import ProposalStore
from iron_jarvis.microapps.store import create_microapp, update_microapp
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

INSTALL_TOKEN = "microapp-route-test-token"
PC_IP = "100.100.1.7"
PHONE_IP = "100.64.0.7"
PHONE_ORIGIN = f"http://{PC_IP}:8789"
PHONE_SAME = {"Origin": PHONE_ORIGIN}


@pytest.fixture
def app_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    app = create_app(str(workspace))
    platform = app.state.platform
    try:
        yield app, platform, workspace
    finally:
        platform.engine.dispose()


def _pc_client(app, *, token: str | None = INSTALL_TOKEN, client_host: str = "127.0.0.1") -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    transport = httpx.ASGITransport(app=app, client=(client_host, 51234))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787", headers=headers)


async def _paired_phone_client(app) -> httpx.AsyncClient:
    door = PhoneDoor(app.state.platform, app)
    app.state.platform.phone_door = door
    transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51235))
    c = httpx.AsyncClient(transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_SAME)
    assert r.status_code == 303, r.text
    return c


# --------------------------------------------------------------------------- #
# 1. Wiring, model registration, events, and app.state isolation
# --------------------------------------------------------------------------- #


def test_microapp_wiring_hooks_and_app_state_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app_a = create_app(str(tmp_path / "root_a"))
    app_b = create_app(str(tmp_path / "root_b"))
    try:
        assert EventType.MICROAPP_OPENED == "microapp.opened"
        assert EventType.MICROAPP_UPDATED == "microapp.updated"
        assert "microapprecord" in SQLModel.metadata.tables

        reg = app_a.state.platform.registry
        assert reg.get("microapp_render") is not None
        assert reg.get("microapp_update") is not None
        assert app_a.state.platform.permissions._base.get("microapp_render") == "allow"
        assert app_a.state.platform.permissions._base.get("microapp_update") == "allow"

        assert isinstance(app_a.state.microapp_proposals, ProposalStore)
        assert isinstance(app_b.state.microapp_proposals, ProposalStore)
        assert app_a.state.microapp_proposals is not app_b.state.microapp_proposals
    finally:
        app_a.state.platform.engine.dispose()
        app_b.state.platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 2. Thread list, view load, read bridge, and state persistence
# --------------------------------------------------------------------------- #


async def test_list_get_read_and_state_routes(app_ctx):
    app, platform, workspace = app_ctx
    rec_a = create_microapp(
        platform.engine,
        thread_id="thr_alpha",
        title="Budget Board",
        html="<div id='app'>v1</div>",
        workspace=str(workspace),
        initial_state={"step": 1},
    )
    rec_b = create_microapp(
        platform.engine,
        thread_id="thr_other",
        title="Other Thread",
        html="<div>other</div>",
        workspace=str(workspace),
    )

    async with _pc_client(app) as client:
        # List scoped to thread
        r_list = await client.get("/microapps/thread/thr_alpha")
        assert r_list.status_code == 200, r_list.text
        items = r_list.json()["microapps"]
        assert [i["id"] for i in items] == [rec_a.id]
        assert items[0]["title"] == "Budget Board"

        # 404 on unknown id
        r_missing = await client.get("/microapps/ma_000000000000")
        assert r_missing.status_code == 404

        # Get view envelope with srcdoc + HMAC scope_token
        r_get = await client.get(f"/microapps/{rec_a.id}?theme=light")
        assert r_get.status_code == 200, r_get.text
        body = r_get.json()
        assert body["microapp"]["id"] == rec_a.id
        assert "Content-Security-Policy" in body["srcdoc"]
        assert "connect-src 'none'" in html_lib.unescape(body["srcdoc"])
        assert '"jarvis"' in body["srcdoc"] and "jarvis:propose" in body["srcdoc"]
        assert body["state"] == {"step": 1}
        assert len(body["versions"]) == 1
        token_a = body["scope_token"]
        assert isinstance(token_a, str) and "." in token_a

        # Read bridge: valid allowlisted read succeeds
        r_read = await client.post(
            f"/microapps/{rec_a.id}/read",
            json={"scope_token": token_a, "tool": "calculate", "args": {"expression": "6 * 7"}},
        )
        assert r_read.status_code == 200, r_read.text
        read_data = r_read.json()
        assert read_data["ok"] is True
        assert "42" in read_data["output"]

        # Read bridge: forged token fails closed
        r_bad_tok = await client.post(
            f"/microapps/{rec_a.id}/read",
            json={"scope_token": "forged.signature", "tool": "calculate", "args": {"expression": "1+1"}},
        )
        assert r_bad_tok.status_code == 200
        assert r_bad_tok.json()["ok"] is False

        # Read bridge: cross-microapp token fails closed
        r_other_view = await client.get(f"/microapps/{rec_b.id}")
        token_b = r_other_view.json()["scope_token"]
        r_cross = await client.post(
            f"/microapps/{rec_a.id}/read",
            json={"scope_token": token_b, "tool": "calculate", "args": {"expression": "1+1"}},
        )
        assert r_cross.status_code == 200
        assert r_cross.json()["ok"] is False

        # Read bridge: write tool blocked
        r_write = await client.post(
            f"/microapps/{rec_a.id}/read",
            json={"scope_token": token_a, "tool": "write_file", "args": {"path": "x.txt", "content": "nope"}},
        )
        assert r_write.status_code == 200
        assert r_write.json()["ok"] is False
        assert not (workspace / "x.txt").exists()

        # State update: valid token merges state
        r_state = await client.put(
            f"/microapps/{rec_a.id}/state",
            json={"scope_token": token_a, "patch": {"selected": "Q2"}},
        )
        assert r_state.status_code == 200, r_state.text
        assert r_state.json() == {"ok": True, "state": {"step": 1, "selected": "Q2"}}

        # State update: wrong token refused with 403 and leaves state intact
        r_state_bad = await client.put(
            f"/microapps/{rec_a.id}/state",
            json={"scope_token": token_b, "patch": {"selected": "hijacked"}},
        )
        assert r_state_bad.status_code == 403

        r_after = await client.get(f"/microapps/{rec_a.id}")
        assert r_after.json()["state"] == {"step": 1, "selected": "Q2"}


# --------------------------------------------------------------------------- #
# 3. Propose + Decide (zero silent writes, host auth required, single-use)
# --------------------------------------------------------------------------- #


async def test_propose_and_decide_lifecycle_and_host_auth(app_ctx):
    app, platform, workspace = app_ctx
    rec = create_microapp(
        platform.engine,
        thread_id="thr_prop",
        title="Action Board",
        html="<div>actions</div>",
        workspace=str(workspace),
    )
    target_decline = workspace / "declined.txt"
    target_approve = workspace / "approved.txt"

    async with _pc_client(app) as client:
        token = (await client.get(f"/microapps/{rec.id}")).json()["scope_token"]

        # Propose #1 -> NEVER writes before decision
        r_p1 = await client.post(
            f"/microapps/{rec.id}/propose",
            json={
                "scope_token": token,
                "tool": "write_file",
                "args": {"path": str(target_decline), "content": "should not exist"},
                "summary": "Write declined note",
            },
        )
        assert r_p1.status_code == 200, r_p1.text
        p1 = r_p1.json()
        assert p1["ok"] is True
        assert p1["status"] == "pending"
        assert not target_decline.exists()

        # Decline -> still does NOT write
        r_dec = await client.post(
            f"/microapps/{rec.id}/proposals/{p1['proposal_id']}/decide",
            json={"decision": "decline"},
        )
        assert r_dec.status_code == 200, r_dec.text
        assert r_dec.json()["executed"] is False
        assert r_dec.json()["status"] == "declined"
        assert not target_decline.exists()

        # Propose #2 -> approve executes through ToolRegistry
        r_p2 = await client.post(
            f"/microapps/{rec.id}/propose",
            json={
                "scope_token": token,
                "tool": "write_file",
                "args": {"path": str(target_approve), "content": "approved by host"},
                "summary": "Write approved note",
            },
        )
        assert r_p2.status_code == 200, r_p2.text
        pid2 = r_p2.json()["proposal_id"]
        assert not target_approve.exists()

        # Missing host bearer token -> 401 and nothing executed
        async with _pc_client(app, token=None) as unauth:
            r_unauth = await unauth.post(
                f"/microapps/{rec.id}/proposals/{pid2}/decide",
                json={"decision": "approve"},
            )
            assert r_unauth.status_code == 401
        assert not target_approve.exists()

        # Non-loopback peer -> 403 and nothing executed
        async with _pc_client(app, token=INSTALL_TOKEN, client_host="10.0.0.55") as remote:
            r_remote = await remote.post(
                f"/microapps/{rec.id}/proposals/{pid2}/decide",
                json={"decision": "approve"},
            )
            assert r_remote.status_code == 403
        assert not target_approve.exists()

        # Host PC approve -> executes and writes file
        r_app = await client.post(
            f"/microapps/{rec.id}/proposals/{pid2}/decide",
            json={"decision": "approve"},
        )
        assert r_app.status_code == 200, r_app.text
        app_body = r_app.json()
        assert app_body["ok"] is True
        assert app_body["executed"] is True
        assert app_body["status"] == "approved"
        assert target_approve.read_text(encoding="utf-8") == "approved by host"

        # Replay of already-decided proposal -> fails closed
        r_replay = await client.post(
            f"/microapps/{rec.id}/proposals/{pid2}/decide",
            json={"decision": "approve"},
        )
        assert r_replay.status_code == 200
        assert r_replay.json()["ok"] is False
        assert r_replay.json()["executed"] is False


# --------------------------------------------------------------------------- #
# 4. Rollback & Pin routes
# --------------------------------------------------------------------------- #


async def test_rollback_and_pin_routes(app_ctx):
    app, platform, workspace = app_ctx
    rec = create_microapp(
        platform.engine,
        thread_id="thr_ver",
        title="Tax Checklist",
        html="<main>version one</main>",
        workspace=str(workspace),
    )
    update_microapp(platform.engine, rec.id, html="<main>version two</main>", title="Tax Checklist v2")

    events: list[tuple[str, dict]] = []
    platform.event_bus.add_handler(lambda ev: events.append((ev.type, dict(ev.payload))))

    async with _pc_client(app) as client:
        # Rollback to v1
        r_rb = await client.post(f"/microapps/{rec.id}/rollback", json={"version": 1})
        assert r_rb.status_code == 200, r_rb.text
        rb = r_rb.json()
        assert rb["microapp"]["version"] == 3
        assert "version one" in rb["srcdoc"]
        assert rb["versions"][-1].get("restored_from") == 1
        assert any(t == EventType.MICROAPP_UPDATED and p["microapp_id"] == rec.id for t, p in events)

        # Rollback to non-existent version -> 400
        r_rb_bad = await client.post(f"/microapps/{rec.id}/rollback", json={"version": 99})
        assert r_rb_bad.status_code == 400

        # Pin to project
        r_pin = await client.post(f"/microapps/{rec.id}/pin", json={"scope": "project"})
        assert r_pin.status_code == 200, r_pin.text
        pin_body = r_pin.json()
        assert pin_body["ok"] is True
        assert pin_body["kit_id"]
        assert pin_body["pinned_kit_id"] == pin_body["kit_id"]
        assert pin_body["reversible"] is True

        # View now carries pinned_kit_id
        r_view = await client.get(f"/microapps/{rec.id}")
        assert r_view.json()["microapp"]["pinned_kit_id"] == pin_body["kit_id"]

        # Invalid pin scope -> 400
        r_pin_bad = await client.post(f"/microapps/{rec.id}/pin", json={"scope": "planet"})
        assert r_pin_bad.status_code == 400


# --------------------------------------------------------------------------- #
# 5. Paired phone refusals (PhoneDoor + route-level _pc_only defense in depth)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "suffix", "payload"),
    [
        ("GET", "/thread/thr_phone", None),
        ("GET", "/{mid}", None),
        ("POST", "/{mid}/read", {"scope_token": "x", "tool": "calculate", "args": {}}),
        ("POST", "/{mid}/propose", {"scope_token": "x", "tool": "write_file", "args": {}, "summary": "s"}),
        ("POST", "/{mid}/proposals/prop_1/decide", {"decision": "approve"}),
        ("PUT", "/{mid}/state", {"scope_token": "x", "patch": {"a": 1}}),
        ("POST", "/{mid}/rollback", {"version": 1}),
        ("POST", "/{mid}/pin", {"scope": "project"}),
    ],
)
async def test_paired_phone_refused_on_all_microapp_routes(app_ctx, method: str, suffix: str, payload):
    app, platform, workspace = app_ctx
    rec = create_microapp(
        platform.engine,
        thread_id="thr_phone",
        title="Phone Test",
        html="<div>pc only</div>",
        workspace=str(workspace),
    )
    path = f"/microapps{suffix.format(mid=rec.id)}"

    # 1. Through PhoneDoor -> 403 phone_refused with explicit REFUSED entry
    phone_c = await _paired_phone_client(app)
    async with aclosing(phone_c):
        r_door = await phone_c.request(
            method,
            f"/api{path}",
            headers=PHONE_SAME,
            json=payload if payload is not None else None,
        )
    assert r_door.status_code == 403, (method, path, r_door.status_code, r_door.text)
    door_body = r_door.json()
    assert door_body["code"] == phone_allowed.CODE
    assert "your PC" in door_body["detail"]

    # 2. Direct call with FROM_PHONE context (defense in depth bypassing PhoneDoor) -> 403
    async with _pc_client(app) as direct:
        with as_phone("phone_direct_1", "Pocket", True):
            r_direct = await direct.request(
                method,
                path,
                json=payload if payload is not None else None,
            )
    assert r_direct.status_code == 403, (method, path, r_direct.status_code, r_direct.text)
    assert "your PC" in r_direct.json()["detail"]
