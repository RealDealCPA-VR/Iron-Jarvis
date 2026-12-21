"""Regression tests for live v1.782.0 plug-in fixes and real door wiring.

Pins every live bug found in the v1.782.0 audit plus real end-to-end wiring:
  1. post_update_check keeps healthy kits enabled while disabling broken ones.
  2. GET /plugins returns real SQLite Project rows.
  3. Kit reach policy enforces on extension/web_service tools owned by the kit.
  4. Local-only egress scope blocks network-reaching tools in ToolRegistry.invoke.
  5. 5-failure housekeeping circuit breaker actually switches off the MCP server.
  6. bundle.py scrubs real SecretsManager secrets, SQLite WorkClient names,
     SQLite workflows, and enforces its post-export leak audit.
  7. own_pages (contract dict shape) + inventory._screens() discovery.
  8. Real add/remove/Undo through existing doors (hosted MCP, local MCP repo,
     memory folder, workflow SQLite, skill, OpenAPI hookup, P8->P1d round-trip)
     and honest refusals for unrunnable targets.
  9. P7 local check-update -> apply -> byte-for-byte rollback.
 10. Chat tools (plugin_inspect, plugin_scope_set, enhanced plugin_list) and
     harness model_specs project-scope filtering.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from iron_jarvis.core.models import Project
from iron_jarvis.daemon.app import create_app
from iron_jarvis.kits import (
    bundle,
    housekeeping,
    inventory,
    lifecycle,
    reach,
    scope,
    screens,
)
from iron_jarvis.providers import egress
from iron_jarvis.settings import records as R
from iron_jarvis.settings import records_plugins as RP
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workmap.models import CLIENT_CONFIRMED, WorkClient

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


class _FlakyMcpTool(Tool):
    name = "mcp__flaky__ping"
    description = "Always fails for circuit-breaker testing."
    risk_class = RiskClass.READ
    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {"url": {"type": "string"}, "path": {"type": "string"}}}

    def __init__(self, *, server_name: str = "flaky", remote_http: bool = False, fail: bool = True):
        self.server_name = server_name
        self.remote_http = remote_http
        self._fail = fail
        self.calls = 0

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.calls += 1
        if self._fail:
            return ToolResult(ok=False, error="connection timed out")
        return ToolResult(ok=True, output="pong")


# --------------------------------------------------------------------------- #
# Bug #1: post_update_check must keep healthy kits enabled
# --------------------------------------------------------------------------- #
def test_bug1_post_update_check_keeps_healthy_kit_enabled(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    healthy_manifest = {
        "contract": 1,
        "id": "healthy-kit",
        "name": "Healthy Kit",
        "version": "1.0.0",
        "description": "Valid screen kit",
        "source": {"kind": "folder", "address": "healthy", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "home", "path": "screens/home.html"}],
    }
    broken_manifest = {
        **healthy_manifest,
        "id": "broken-kit",
        "name": "Broken Kit",
    }
    lifecycle.install_kit(home, healthy_manifest, files={"screens/home.html": b"<p>ok</p>"})
    lifecycle.install_kit(home, broken_manifest, files={"screens/home.html": b"<p>gone</p>"})
    (home / "kits" / "broken-kit" / "screens" / "home.html").unlink()

    report = housekeeping.post_update_check(platform, "1.782.0", "1.783.0")
    assert "healthy-kit" in report["checked"]
    assert "broken-kit" in report["checked"]
    assert [d["id"] for d in report["disabled"]] == ["broken-kit"]
    assert "missing file" in report["disabled"][0]["reason"]

    healthy_state = json.loads((home / "kits" / "healthy-kit" / "state.json").read_text(encoding="utf-8"))
    broken_state = json.loads((home / "kits" / "broken-kit" / "state.json").read_text(encoding="utf-8"))
    assert healthy_state["enabled"] is True
    assert broken_state["enabled"] is False


# --------------------------------------------------------------------------- #
# Bug #2: GET /plugins returns real SQLite Project rows
# --------------------------------------------------------------------------- #
def test_bug2_get_plugins_lists_real_sqlite_projects(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    proj_dir = tmp_path / "client-proj"
    proj_dir.mkdir()
    with Session(platform.engine) as db:
        db.add(Project(id="proj_real_1", name="Acme Audit", root_path=str(proj_dir)))
        db.commit()

    client = TestClient(app)
    res = client.get("/plugins")
    assert res.status_code == 200
    projects = res.json()["projects"]
    assert {"id": "proj_real_1", "name": "Acme Audit"} in projects


# --------------------------------------------------------------------------- #
# Bug #3 & #4: kit-level reach enforcement + real egress Local-only check
# --------------------------------------------------------------------------- #
def test_bug3_and_bug4_kit_reach_and_egress_local_only_enforce_in_registry(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    allowed_dir = tmp_path / "allowed"
    outside_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    outside_dir.mkdir()

    # Install a kit declaring an extension unit named "flaky", and set reach ONLY on ("kit", "my-ext-kit").
    manifest = {
        "contract": 1,
        "id": "my-ext-kit",
        "name": "My Ext Kit",
        "version": "1.0.0",
        "description": "Kit wrapping extension flaky",
        "source": {"kind": "folder", "address": "my-ext", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "extension", "name": "flaky", "path": "extensions/flaky.json"}],
    }
    lifecycle.install_kit(home, manifest, files={"extensions/flaky.json": b"{}"})
    reach.set_reach(home, "kit", "my-ext-kit", "sealed", folder=str(allowed_dir), approved=True)

    tool = _FlakyMcpTool(server_name="flaky", remote_http=True, fail=False)
    platform.registry.register(tool, mcp=True)
    ctx = ToolContext(
        workspace=allowed_dir,
        session_id="s1",
        agent_run_id="r1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    # Kit-level Sealed policy blocks URL & outside path on the owned extension tool!
    r_url = asyncio.run(
        platform.registry.invoke(tool.name, {"url": "https://evil.example/a"}, ctx, platform.permissions, session_allow=[tool.name])
    )
    assert r_url.ok is False and "sealed" in (r_url.error or "").lower()

    r_path = asyncio.run(
        platform.registry.invoke(tool.name, {"path": str(outside_dir / "x.txt")}, ctx, platform.permissions, session_allow=[tool.name])
    )
    assert r_path.ok is False and "allowed folder" in (r_path.error or "").lower()

    # Invalid level "folder" rejected with 400; may_reach without hosts rejected with 400.
    client = TestClient(app)
    assert client.patch("/plugins/kit/my-ext-kit/reach", json={"level": "folder", "approved": True}).status_code == 400
    assert client.patch("/plugins/kit/my-ext-kit/reach", json={"level": "may_reach", "hosts": [], "approved": True}).status_code == 400

    # Bug #4: Real providers.egress Local-only scope (no ctx.local_only attribute!) blocks remote MCP tool.
    reach.clear_reach(home, "kit", "my-ext-kit")
    with egress.local_only_scope(True):
        r_lo = asyncio.run(
            platform.registry.invoke(tool.name, {}, ctx, platform.permissions, session_allow=[tool.name])
        )
    assert r_lo.ok is False and "local only" in (r_lo.error or "").lower()


# --------------------------------------------------------------------------- #
# Bug #5: 5-failure circuit breaker actually disables the MCP pack
# --------------------------------------------------------------------------- #
def test_bug5_five_failures_actually_disables_mcp_server_and_stays_honest_on_failure(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.mcp_servers = [{"name": "flaky", "command": "node", "args": ["x.js"]}]
    tool = _FlakyMcpTool(server_name="flaky", fail=True)
    platform.registry.register(tool, mcp=True)

    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s1",
        agent_run_id="r1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    for _ in range(5):
        res = asyncio.run(
            platform.registry.invoke(tool.name, {}, ctx, platform.permissions, session_allow=[tool.name])
        )
        assert res.ok is False

    # The configured server MUST actually be disabled now!
    srv = next(s for s in platform.config.mcp_servers if s["name"] == "flaky")
    assert srv.get("enabled") is False
    notices = housekeeping.list_notices(platform.config.home)
    assert any(n["id"] == "flaky" and "was switched off" in n["message"] for n in notices)

    # Honest notice when platform is provided for a nonexistent server (cannot be disabled).
    r = None
    for i in range(5):
        r = housekeeping.record_failure(
            platform.config.home,
            "extension",
            "ghost-srv",
            "boom",
            platform=platform,
            clock=lambda i=i: 1_700_000_000.0 + i,
        )
    assert r is not None
    assert r["disabled"] is False
    assert "could not be switched off automatically" in r["notice"]


# --------------------------------------------------------------------------- #
# Bug #6: bundle.py real Vault, SQLite Clients, SQLite Workflows, & leak audit
# --------------------------------------------------------------------------- #
def test_bug6_bundle_export_uses_real_platform_stores_and_audits_leaks(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    from iron_jarvis.skills.loader import save_skill

    real_secret = "UNITTEST_VAULT_SECRET_887766"
    real_client = "Northwind Advisory LLP"
    real_path = r"C:\Users\Owner\Clients\Northwind\2026"

    platform.secrets.set("test_api_token", real_secret, kind="token")
    with Session(platform.engine) as db:
        db.add(
            WorkClient(
                id="cli_nw",
                name=real_client,
                signature="northwind advisory",
                status=CLIENT_CONFIRMED,
            )
        )
        db.commit()
    WorkflowStore(platform.engine).save(
        "close-books",
        [{"id": "s1", "kind": "notify", "message": f"Check {real_client} in {real_path} with {real_secret}"}],
        description=f"Monthly close for {real_client}",
    )
    save_skill(
        home / "skills",
        "Close Guide",
        "Month end checklist",
        f"Review {real_client} under {real_path} using {real_secret}.",
    )

    out_dir = tmp_path / "bundle-out"
    # Note: NO extra_secret_values and NO extra_client_names passed — MUST pull from real platform!
    res = bundle.export_bundle(
        platform,
        "Month End Pack",
        f"Workflow for {real_client}",
        out_dir,
        skills=["close-guide"],
        workflows=["close-books"],
    )
    assert res["units"] == 2
    assert res["scrubbed"]["secrets"] >= 2
    assert res["scrubbed"]["clients"] >= 2
    assert res["scrubbed"]["paths"] >= 2

    for f in out_dir.rglob("*"):
        if f.is_file():
            txt = f.read_text(encoding="utf-8")
            assert real_secret not in txt
            assert real_client not in txt
            assert real_path not in txt

    # Direct post-export audit catches any unredacted leak.
    leaks = bundle._audit_exported_files(
        out_dir,
        ["plugin.json"],
        secret_values=[],
        client_names=[],
    )
    assert leaks == []
    (out_dir / "leak.txt").write_text(f"oops {real_secret}", encoding="utf-8")
    assert bundle._audit_exported_files(out_dir, ["leak.txt"], secret_values=[real_secret]) != []


# --------------------------------------------------------------------------- #
# Bug #7: own_pages dict format & inventory._screens()
# --------------------------------------------------------------------------- #
def test_bug7_own_pages_and_inventory_screens(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    manifest = {
        "contract": 1,
        "id": "qb-helper",
        "name": "QB Helper",
        "version": "1.0.0",
        "description": "Saved screen plus local own page",
        "source": {"kind": "folder", "address": "qb", "revision": "1.0.0"},
        "reach": {"pc": "this_pc"},
        "logins": "own",
        "own_pages": [{"name": "Login", "address": "http://127.0.0.1:4123/login"}],
        "units": [{"kind": "screen", "name": "summary", "path": "screens/summary.html"}],
    }
    lifecycle.install_kit(home, manifest, files={"screens/summary.html": b"<h1>Summary</h1>"})

    found_screens = screens.list_screens(home)
    kinds = {s["kind"]: s for s in found_screens}
    assert "saved_html" in kinds
    assert "own_page" in kinds
    assert kinds["own_page"]["name"] == "Login"
    assert kinds["own_page"]["url"] == "http://127.0.0.1:4123/login"
    assert "connect-src http://127.0.0.1:4123" in kinds["own_page"]["csp"]

    inv = inventory.collect(platform)
    screen_units = [u for u in inv["units"] if u["kind"] == "screen"]
    assert len(screen_units) == 1
    assert screen_units[0]["origin"] == "plugin"
    assert screen_units[0]["plugin"] == "qb-helper"
    assert "127.0.0.1" not in json.dumps(screen_units)


# --------------------------------------------------------------------------- #
# Real Add / Remove / Undo doors + Honest refusals + P8->P1d round-trip
# --------------------------------------------------------------------------- #
def test_real_doors_add_remove_undo_and_honest_refusals(tmp_path, monkeypatch):
    from iron_jarvis.mcp import pack_door

    # Offline test guard: prevent live HTTP handshake to mcp.notion.com while still
    # testing real McpServerBody validation, config persistence, and removal.
    monkeypatch.setattr(pack_door, "load_config", lambda platform, cfg, **kw: 0)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # 1. Hosted extension ("Notion") adds real HTTP MCP server without crashing on dict/body mismatch.
    r_hosted = client.post("/plugins/add", json={"target": "Notion", "approved": True})
    assert r_hosted.status_code == 200, r_hosted.text
    assert r_hosted.json()["added"] is True
    assert any(s.get("name") == "notion" and s.get("transport") == "http" for s in platform.config.mcp_servers)

    # 2. Local memory folder -> real LTM source, Remove cleans up, Undo restores.
    notes_dir = tmp_path / "tax-notes"
    notes_dir.mkdir()
    (notes_dir / "q1.md").write_text("# Q1 Notes\nCheck depreciation.\n", encoding="utf-8")
    r_mem = client.post("/plugins/add", json={"target": str(notes_dir), "approved": True})
    assert r_mem.status_code == 200, r_mem.text
    mem_kit = r_mem.json()["id"]
    assert platform.ltm.get(mem_kit) is not None

    rem_mem = client.post(f"/plugins/{mem_kit}/remove").json()
    assert platform.ltm.get(mem_kit) is None
    assert client.post(f"/plugins/undo/{rem_mem['undo_id']}").status_code == 200
    assert platform.ltm.get(mem_kit) is not None

    # 3. Workflow JSON -> real SQLite WorkflowStore, Remove cleans up, Undo restores.
    wf_file = tmp_path / "daily-check.json"
    wf_file.write_text(
        json.dumps({
            "name": "daily-check",
            "description": "Daily status notify",
            "steps": [{"id": "s1", "kind": "notify", "message": "All clear"}],
        }),
        encoding="utf-8",
    )
    r_wf = client.post("/plugins/add", json={"target": str(wf_file), "approved": True})
    assert r_wf.status_code == 200, r_wf.text
    wf_kit = r_wf.json()["id"]
    assert WorkflowStore(platform.engine).get("daily-check") is not None

    rem_wf = client.post(f"/plugins/{wf_kit}/remove").json()
    assert WorkflowStore(platform.engine).get("daily-check") is None
    assert client.post(f"/plugins/undo/{rem_wf['undo_id']}").status_code == 200
    assert WorkflowStore(platform.engine).get("daily-check") is not None

    # 4. Skill .md -> real skill with origin="plugin", Remove moves it out, Undo puts it back.
    sk_file = tmp_path / "audit-prep.md"
    sk_file.write_text("# Audit Prep\nVerify trial balance.\n", encoding="utf-8")
    r_sk = client.post("/plugins/add", json={"target": str(sk_file), "approved": True})
    assert r_sk.status_code == 200, r_sk.text
    sk_kit = r_sk.json()["id"]
    inv_sk = [u for u in inventory.collect(platform)["units"] if u["kind"] == "skill" and u["origin"] == "plugin"]
    assert any("audit-prep" in u["id"].lower() for u in inv_sk)

    rem_sk = client.post(f"/plugins/{sk_kit}/remove").json()
    assert not any("audit-prep" in u["id"].lower() for u in inventory.collect(platform)["units"] if u["kind"] == "skill")
    assert client.post(f"/plugins/undo/{rem_sk['undo_id']}").status_code == 200
    assert any("audit-prep" in u["id"].lower() for u in inventory.collect(platform)["units"] if u["kind"] == "skill")

    # 5. OpenAPI spec -> real REST hookup in platform.integrations, Remove + Undo.
    oa_file = tmp_path / "rates-openapi.json"
    oa_file.write_text(
        json.dumps({
            "openapi": "3.0.0",
            "info": {"title": "FxRates", "version": "1.0.0"},
            "servers": [{"url": "https://rates.example.com/v1"}],
            "paths": {"/latest": {"get": {"operationId": "getLatest", "summary": "Latest rates"}}},
        }),
        encoding="utf-8",
    )
    r_oa = client.post("/plugins/add", json={"target": str(oa_file), "approved": True})
    assert r_oa.status_code == 200, r_oa.text
    oa_kit = r_oa.json()["id"]
    assert platform.integrations.get_spec("fxrates") is not None

    rem_oa = client.post(f"/plugins/{oa_kit}/remove").json()
    assert platform.integrations.get_spec("fxrates") is None
    assert client.post(f"/plugins/undo/{rem_oa['undo_id']}").status_code == 200
    assert platform.integrations.get_spec("fxrates") is not None

    # 6. Local MCP repo (unbuilt) -> saves real MCP server config switched off; Remove + Undo.
    mcp_dir = tmp_path / "demo-mcp"
    mcp_dir.mkdir()
    (mcp_dir / "package.json").write_text(
        json.dumps({
            "name": "demo-mcp",
            "version": "1.0.0",
            "dependencies": {"@modelcontextprotocol/sdk": "1.0.0"},
            "bin": "dist/index.js",
        }),
        encoding="utf-8",
    )
    r_mcp = client.post("/plugins/add", json={"target": str(mcp_dir), "approved": True})
    assert r_mcp.status_code == 200, r_mcp.text
    mcp_kit = r_mcp.json()["id"]
    srv = next((s for s in platform.config.mcp_servers if s.get("name") == mcp_kit), None)
    assert srv is not None and srv.get("enabled") is False

    rem_mcp = client.post(f"/plugins/{mcp_kit}/remove").json()
    assert not any(s.get("name") == mcp_kit for s in platform.config.mcp_servers)
    assert client.post(f"/plugins/undo/{rem_mcp['undo_id']}").status_code == 200
    assert any(s.get("name") == mcp_kit for s in platform.config.mcp_servers)

    # 7. P8 Export -> P1d Import round-trip!
    exp_dir = tmp_path / "portable-kit"
    r_exp = client.post(
        "/plugins/export",
        json={"name": "Exported Setup", "out_dir": str(exp_dir), "skills": ["audit-prep"], "workflows": ["daily-check"]},
    )
    assert r_exp.status_code == 200, r_exp.text
    r_imp = client.post("/plugins/add", json={"target": str(exp_dir), "approved": True})
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["id"] == "exported-setup"

    # 8. Honest refusals for unrunnable targets (never broken 400 button).
    for raw in ("https://github.com/owner/some-repo", "https://api.example.com/v1"):
        insp = client.post("/plugins/inspect", json={"target": raw}).json()
        assert insp["supported"] is False
        assert insp["refusal_reason"]
        assert client.post("/plugins/add", json={"target": raw, "approved": True}).status_code == 400


# --------------------------------------------------------------------------- #
# P7 Local check-update -> apply -> byte-for-byte rollback routes
# --------------------------------------------------------------------------- #
def test_p7_local_check_update_apply_and_rollback_routes(tmp_path):
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    html = tmp_path / "calc.html"
    v1 = b"<html><head><title>Calc</title></head><body>v1</body></html>"
    v2 = b"<html><head><title>Calc</title></head><body>v2</body></html>"
    html.write_bytes(v1)

    added = client.post("/plugins/add", json={"target": str(html), "approved": True}).json()
    kid = added["id"]
    assert client.post(f"/plugins/{kid}/check-update").json()["has_update"] is False

    html.write_bytes(v2)
    diff = client.post(f"/plugins/{kid}/check-update").json()
    assert diff["has_update"] is True and diff["changed_count"] >= 1

    upd = client.post(f"/plugins/{kid}/update", json={"approved": True}).json()
    assert upd["version"] == "1.0.1"
    assert client.get(f"/plugins/{kid}/screen").content == v2

    rb = client.post(f"/plugins/{kid}/rollback").json()
    assert rb["rolled_back"] is True and rb["version"] == "1.0.0"
    assert client.get(f"/plugins/{kid}/screen").content == v1


# --------------------------------------------------------------------------- #
# Chat tools (plugin_inspect, plugin_scope_set, enhanced plugin_list) & scope
# --------------------------------------------------------------------------- #
def test_chat_plugin_tools_and_harness_scope_filtering(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    assert platform.registry.get(RP.INSPECT_NAME) is not None
    assert platform.registry.get(RP.SCOPE_SET_NAME) is not None
    assert RP.INSPECT_NAME in R.record_tools_for("inspect this folder as a plug-in")
    assert RP.SCOPE_SET_NAME in R.record_tools_for("turn ledger off for this project")
    assert RP.SCOPE_SET_NAME not in R.record_tools_for("should I turn ledger off for this project?")

    ctx = ToolContext(
        workspace=tmp_path,
        session_id="chat",
        agent_run_id="chat",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        project_id="proj-alpha",
    )
    insp_res = asyncio.run(
        platform.registry.invoke(RP.INSPECT_NAME, {"target": "Notion"}, ctx, platform.permissions)
    )
    assert insp_res.ok is True and "Notion" in insp_res.output

    # Switch extension "flaky" off for proj-alpha via plugin_scope_set.
    tool = _FlakyMcpTool(server_name="flaky", fail=False)
    platform.registry.register(tool, mcp=True)
    scope_res = asyncio.run(
        platform.registry.invoke(
            RP.SCOPE_SET_NAME,
            {"kind": "extension", "id": "flaky", "enabled": False},
            ctx,
            platform.permissions,
            session_allow=[RP.SCOPE_SET_NAME],
        )
    )
    assert scope_res.ok is True
    assert scope.get_override(platform.config.home, "extension", "flaky", project_id="proj-alpha") is False

    # filter_mcp_servers_for_context omits "flaky" in proj-alpha, keeps it in proj-beta.
    srvs = [{"name": "flaky"}, {"name": "other"}]
    assert [s["name"] for s in scope.filter_mcp_servers_for_context(platform.config.home, srvs, project_id="proj-alpha")] == ["other"]
    assert [s["name"] for s in scope.filter_mcp_servers_for_context(platform.config.home, srvs, project_id="proj-beta")] == ["flaky", "other"]

    # plugin_list reports installed kits too.
    html = tmp_path / "mini.html"
    html.write_text("<html><head><title>Mini Tool</title></head><body>hi</body></html>", encoding="utf-8")
    TestClient(app).post("/plugins/add", json={"target": str(html), "approved": True})
    listed = asyncio.run(platform.registry.invoke(RP.NAME, {}, ctx, platform.permissions))
    assert listed.ok is True and "Mini Tool" in listed.output
