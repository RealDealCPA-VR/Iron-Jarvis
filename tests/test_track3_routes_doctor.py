"""Route, phone-refusal, passthrough-preview scope parity, and doctor tests for Track 3."""

from __future__ import annotations

from contextlib import aclosing
from pathlib import Path
from typing import Any

import httpx
import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Project
from iron_jarvis.daemon.app import create_app
from iron_jarvis.kits import runtimes as R
from iron_jarvis.kits.scope import set_project_scope
from iron_jarvis.onboarding.doctor import RECOMMENDED, check_managed_runtimes, doctor as run_doctor
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone.context import as_phone
from iron_jarvis.phone.door import PhoneDoor

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

INSTALL_TOKEN = "track3-routes-doctor-test-token"
PC_IP = "100.100.1.12"
PHONE_IP = "100.64.0.12"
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
    transport = httpx.ASGITransport(app=app, client=(client_host, 51401))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787", headers=headers)


async def _paired_phone_client(app) -> httpx.AsyncClient:
    door = PhoneDoor(app.state.platform, app)
    app.state.platform.phone_door = door
    transport = httpx.ASGITransport(app=door, client=(PHONE_IP, 51402))
    c = httpx.AsyncClient(transport=transport, base_url=PHONE_ORIGIN, follow_redirects=False)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers=PHONE_SAME)
    assert r.status_code == 303, r.text
    return c


# --------------------------------------------------------------------------- #
# 1. GET /plugins/runtimes and POST /plugins/runtimes/install
# --------------------------------------------------------------------------- #


async def test_plugins_runtimes_list_and_install_lifecycle(app_ctx, monkeypatch: pytest.MonkeyPatch):
    app, platform, _ws = app_ctx

    async with _pc_client(app) as client:
        r_list = await client.get("/plugins/runtimes")
        assert r_list.status_code == 200, r_list.text
        items = r_list.json()["runtimes"]
        ids = {item["id"] for item in items}
        assert ids == {"node", "python"}
        for item in items:
            assert item["status"] in ("managed", "system", "missing")
            assert "pinned_version" in item
            assert "sha256_verified" in item

        # Unapproved install -> 409 fail-closed
        r_no = await client.post("/plugins/runtimes/install", json={"runtime": "node", "approved": False})
        assert r_no.status_code == 409, r_no.text

        # Approved install calls install_runtime off-loop and returns normalized result
        captured: dict[str, Any] = {}

        def _fake_install(home, runtime: str, *, approved: bool = False):
            captured["home"] = Path(home)
            captured["runtime"] = runtime
            captured["approved"] = approved
            return {
                "id": runtime,
                "label": "Node.js",
                "status": "managed",
                "version": "22.14.0",
                "pinned_version": "22.14.0",
                "sha256_verified": True,
                "managed_path": str(Path(home) / "runtimes" / "node-22.14.0"),
                "detail": "Ready (managed).",
            }

        monkeypatch.setattr(R, "install_runtime", _fake_install)
        r_ok = await client.post("/plugins/runtimes/install", json={"runtime": "node", "approved": True})
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["ok"] is True
        assert body["version"] == "22.14.0"
        assert body["runtime"]["status"] == "managed"
        assert captured["home"] == Path(platform.config.home)
        assert captured["runtime"] == "node"
        assert captured["approved"] is True

        # SHA-256 mismatch surfaces honestly as 400
        def _fake_mismatch(_home, _runtime: str, *, approved: bool = False):
            raise R.RuntimeInstallError("sha256_mismatch", "Checksum did not match the pinned SHA-256.")

        monkeypatch.setattr(R, "install_runtime", _fake_mismatch)
        r_bad = await client.post("/plugins/runtimes/install", json={"runtime": "node", "approved": True})
        assert r_bad.status_code == 400, r_bad.text
        assert "SHA-256" in r_bad.json()["detail"] or "could not be installed" in r_bad.json()["detail"]

        # Non-loopback peer refused on install (403)
        async with _pc_client(app, client_host="10.0.0.88") as remote:
            r_remote = await remote.post("/plugins/runtimes/install", json={"runtime": "node", "approved": True})
            assert r_remote.status_code == 403


# --------------------------------------------------------------------------- #
# 2. Paired phone refusals (PhoneDoor + direct route defense-in-depth)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/plugins/runtimes", None),
        ("POST", "/plugins/runtimes/install", {"runtime": "node", "approved": True}),
    ],
)
async def test_paired_phone_refused_on_runtime_routes(app_ctx, method: str, path: str, payload):
    app, _platform, _ws = app_ctx

    phone_c = await _paired_phone_client(app)
    async with aclosing(phone_c):
        r_door = await phone_c.request(method, f"/api{path}", headers=PHONE_SAME, json=payload)
    assert r_door.status_code == 403, (method, path, r_door.status_code, r_door.text)
    assert r_door.json()["code"] == phone_allowed.CODE

    async with _pc_client(app) as direct:
        with as_phone("phone_rt_1", "Pocket", True):
            r_direct = await direct.request(method, path, json=payload)
    assert r_direct.status_code == 403, (method, path, r_direct.status_code, r_direct.text)
    assert "your PC" in r_direct.json()["detail"]


# --------------------------------------------------------------------------- #
# 3. GET /plugins/passthrough-preview resolves project from folder (M3.3 parity)
# --------------------------------------------------------------------------- #


async def test_passthrough_preview_resolves_project_scope_from_folder(app_ctx, tmp_path: Path):
    app, platform, _ws = app_ctx
    proj_x_dir = tmp_path / "client_x"
    proj_y_dir = tmp_path / "client_y"
    proj_x_dir.mkdir()
    proj_y_dir.mkdir()

    proj_x = Project(name="Client X", root=str(proj_x_dir))
    proj_y = Project(name="Client Y", root=str(proj_y_dir))
    with session_scope(platform.engine) as db:
        db.add(proj_x)
        db.add(proj_y)
        db.commit()
        db.refresh(proj_x)
        db.refresh(proj_y)

    # Active project is Y, and extension "docs_ext" is disabled ONLY for Project X.
    platform.config.active_project_id = proj_y.id
    platform.config.mcp_passthrough_to_harnesses = True
    platform.config.mcp_servers = [
        {"name": "docs_ext", "command": "echo", "args": ["ok"], "enabled": True},
    ]
    set_project_scope(platform.config.home, "extension", "docs_ext", proj_x.id, False)

    async with _pc_client(app) as client:
        rx = await client.get("/plugins/passthrough-preview", params={"folder": str(proj_x_dir)})
        assert rx.status_code == 200, rx.text
        bx = rx.json()
        included_x = {row.get("name") for row in (bx.get("included") or []) if isinstance(row, dict)}
        assert "docs_ext" not in included_x, bx

        ry = await client.get("/plugins/passthrough-preview", params={"folder": str(proj_y_dir)})
        assert ry.status_code == 200, ry.text
        by = ry.json()
        included_y = {row.get("name") for row in (by.get("included") or []) if isinstance(row, dict)}
        assert "docs_ext" in included_y, by

        # Explicit project override beats folder match.
        ro = await client.get(
            "/plugins/passthrough-preview",
            params={"folder": str(proj_y_dir), "project": proj_x.id},
        )
        assert ro.status_code == 200, ro.text
        bo = ro.json()
        included_o = {row.get("name") for row in (bo.get("included") or []) if isinstance(row, dict)}
        assert "docs_ext" not in included_o, bo


# --------------------------------------------------------------------------- #
# 4. Doctor check_managed_runtimes (zero network, RECOMMENDED)
# --------------------------------------------------------------------------- #


def test_doctor_check_managed_runtimes(app_ctx, monkeypatch: pytest.MonkeyPatch):
    _app, platform, _ws = app_ctx

    # When both system binaries are absent and nothing is managed -> ok=False, RECOMMENDED
    monkeypatch.setattr(R, "_find_system_binary", lambda _rt: None)
    row_missing = check_managed_runtimes(platform.config.home)
    assert row_missing["name"] == "managed_runtimes"
    assert row_missing["level"] == RECOMMENDED
    assert row_missing["ok"] is False
    assert "Node.js" in row_missing["detail"] and "Python" in row_missing["detail"]
    assert row_missing["fix"]

    # Wired into live doctor(platform) runtime checks
    full = run_doctor(platform)
    matches = [c for c in full["checks"] if c["name"] == "managed_runtimes"]
    assert len(matches) == 1
    assert matches[0]["level"] == RECOMMENDED
    assert matches[0]["ok"] is False

    # When both runtimes are available -> ok=True
    monkeypatch.setattr(R, "_find_system_binary", lambda rt: f"/usr/bin/{rt}")
    row_ready = check_managed_runtimes(platform.config.home)
    assert row_ready["ok"] is True
    assert "Node.js" in row_ready["detail"] and "Python" in row_ready["detail"]
