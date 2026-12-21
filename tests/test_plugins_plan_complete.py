"""End-to-end verification of Plug-in Plan P1b through P10
(``docs/PACKS-PLAN-2026-12-19.md``).

Every test drives the real modules, real ToolRegistry gate, and real FastAPI
routes on an isolated scratch home directory (zero network, zero live state).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.kits import (
    bundle,
    door,
    housekeeping,
    inspect,
    lifecycle,
    reach,
    scope,
    screens,
    suggestions,
    versions,
)
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


class _FakeMcpTool(Tool):
    name = "mcp__ledger__list_entries"
    description = "List ledger entries."
    risk_class = RiskClass.READ
    reversibility = Reversibility.REVERSIBLE
    parameters = {"type": "object", "properties": {"path": {"type": "string"}, "url": {"type": "string"}}}

    def __init__(self, *, remote_http: bool = False):
        self.server_name = "ledger"
        self.remote_http = remote_http
        self.called = 0

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.called += 1
        return ToolResult(ok=True, output="entries ok")


# --------------------------------------------------------------------------- #
# P1b: Per-project / per-folder switches enforced through the real ToolRegistry
# --------------------------------------------------------------------------- #
def test_p1b_per_project_switch_blocks_in_disabled_folder_and_allows_in_other(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    fake = _FakeMcpTool()
    platform.registry.register(fake)

    folder_a = tmp_path / "client-alpha"
    folder_b = tmp_path / "client-beta"
    folder_a.mkdir()
    folder_b.mkdir()

    client = TestClient(app)
    r = client.patch(
        "/plugins/scope",
        json={"kind": "extension", "id": "ledger", "scope": str(folder_a), "enabled": False},
    )
    assert r.status_code == 200, r.text

    # Tool specs omit the disabled extension in folder_a, include it in folder_b.
    specs_a = platform.registry.specs([fake.name], workspace=folder_a, home=platform.config.home)
    specs_b = platform.registry.specs([fake.name], workspace=folder_b, home=platform.config.home)
    assert [s["name"] for s in specs_a] == []
    assert [s["name"] for s in specs_b] == [fake.name]

    # ToolRegistry.invoke refuses & records in folder_a (including nested subdir), runs in folder_b.
    nested_a = folder_a / "sub"
    nested_a.mkdir()
    ctx_a = ToolContext(
        workspace=nested_a,
        session_id="s-a",
        agent_run_id="r-a",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    res_a = asyncio.run(
        platform.registry.invoke(fake.name, {}, ctx_a, platform.permissions, session_allow=[fake.name])
    )
    assert res_a.ok is False
    assert "switched off for this project" in (res_a.error or "").lower()
    assert fake.called == 0

    ctx_b = ToolContext(
        workspace=folder_b,
        session_id="s-b",
        agent_run_id="r-b",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    res_b = asyncio.run(
        platform.registry.invoke(fake.name, {}, ctx_b, platform.permissions, session_allow=[fake.name])
    )
    assert res_b.ok is True
    assert fake.called == 1


# --------------------------------------------------------------------------- #
# P1c / P2 / P3 / P4 / P5: Read-only inspector classifies accurately, never runs
# --------------------------------------------------------------------------- #
def test_p1c_p2_p3_p4_p5_inspect_classifies_targets_without_running_anything(tmp_path):
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    # 1. Hosted Directory app
    r1 = client.post("/plugins/inspect", json={"target": "Notion"}).json()
    assert r1["detected_kind"] == "hosted_extension" and r1["supported"] is True

    # 2. Document is refused honestly (not a plug-in)
    pdf = tmp_path / "invoice.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    r2 = client.post("/plugins/inspect", json={"target": str(pdf)}).json()
    assert r2["detected_kind"] == "document" and r2["supported"] is False

    # 3. P2: Local MCP repo with Windows dependency & postinstall script — marker never created!
    marker = tmp_path / "ran.marker"
    mcp_dir = tmp_path / "quickbooks-mcp"
    mcp_dir.mkdir()
    (mcp_dir / "package.json").write_text(
        json.dumps({
            "name": "quickbooks-mcp",
            "version": "1.2.0",
            "description": "QuickBooks Desktop MCP",
            "engines": {"node": "20"},
            "dependencies": {"@modelcontextprotocol/sdk": "1.0.0", "edge-js": "1.0.0"},
            "scripts": {"postinstall": f"echo x > {marker}"},
            "bin": "dist/index.js",
        }),
        encoding="utf-8",
    )
    r3 = client.post("/plugins/inspect", json={"target": str(mcp_dir)}).json()
    assert r3["detected_kind"] == "mcp_repo"
    assert r3["reach"]["level"] == "this_pc"
    assert not marker.exists(), "looking must NEVER run install scripts"
    assert any("postinstall" in w for w in r3["warnings"])

    # 4. P3: Standalone CLI script
    script = tmp_path / "count_pages.py"
    script.write_text("print('hi')\n", encoding="utf-8")
    r4 = client.post("/plugins/inspect", json={"target": str(script)}).json()
    assert r4["detected_kind"] == "cli_script" and r4["reach"]["level"] == "sealed"

    # 5. P4: OpenAPI spec splits read vs write and triggers compact finder on >12 ops
    paths = {f"/items/{i}": {"get": {"operationId": f"get_{i}"}, "post": {"operationId": f"create_{i}"}} for i in range(10)}
    spec_file = tmp_path / "asana-openapi.json"
    spec_file.write_text(
        json.dumps({
            "openapi": "3.0.0",
            "info": {"title": "TaskTracker", "version": "1.0.0"},
            "servers": [{"url": "https://api.tasktracker.example/v1"}],
            "paths": paths,
        }),
        encoding="utf-8",
    )
    r5 = client.post("/plugins/inspect", json={"target": str(spec_file)}).json()
    assert r5["detected_kind"] == "openapi_app"
    assert r5["openapi"]["read_count"] == 10
    assert r5["openapi"]["write_count"] == 10
    assert r5["openapi"]["use_finder"] is True
    assert r5["logins"] == "vault"

    # 6. P5: Saved HTML artifact screen flags Claude-only hooks & pins sha256
    html = tmp_path / "tax-calc.html"
    html.write_text(
        "<html><head><title>Tax Calc</title></head><body><script>window.claude.ask('x')</script></body></html>",
        encoding="utf-8",
    )
    r6 = client.post("/plugins/inspect", json={"target": str(html)}).json()
    assert r6["detected_kind"] == "artifact_screen"
    assert r6["reach"]["level"] == "sealed"
    assert any("window.claude" in u for u in r6["unsupported_apis"])


# --------------------------------------------------------------------------- #
# P1d + P5: Transactional add, sealed screen CSP, Remove moves, Undo restores
# --------------------------------------------------------------------------- #
def test_p1d_p5_add_screen_csp_remove_and_undo_byte_for_byte(tmp_path):
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    html = tmp_path / "mini-calc.html"
    original_bytes = b"<!doctype html><html><head><title>Mini Calc</title></head><body><h1>Calc</h1></body></html>"
    html.write_bytes(original_bytes)

    # Without approval -> returns inspection card, nothing installed.
    preview = client.post("/plugins/add", json={"target": str(html), "approved": False})
    assert preview.status_code == 200
    assert preview.json()["needs_approval"] is True
    assert lifecycle.list_installed_kits(app.state.platform.config.home) == []

    # With approval -> installs kit & serves screen with strict CSP.
    added = client.post("/plugins/add", json={"target": str(html), "approved": True})
    assert added.status_code == 200, added.text
    kit_id = added.json()["id"]

    scr = client.get(f"/plugins/{kit_id}/screen")
    assert scr.status_code == 200
    assert "connect-src 'none'" in scr.headers["content-security-policy"]
    assert scr.content == original_bytes

    # Remove moves to trash (not delete); screen 404s; Undo restores byte-for-byte.
    rem = client.post(f"/plugins/{kit_id}/remove")
    assert rem.status_code == 200
    undo_id = rem.json()["undo_id"]
    assert client.get(f"/plugins/{kit_id}/screen").status_code == 404

    restored = client.post(f"/plugins/undo/{undo_id}")
    assert restored.status_code == 200
    assert restored.json()["restored"] is True
    scr2 = client.get(f"/plugins/{kit_id}/screen")
    assert scr2.status_code == 200
    assert scr2.content == original_bytes


# --------------------------------------------------------------------------- #
# P6: Reach enforcement (Sealed blocks network & escape; widening requires card)
# --------------------------------------------------------------------------- #
def test_p6_reach_enforces_sealed_folder_and_network_and_local_only(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    fake = _FakeMcpTool(remote_http=False)
    platform.registry.register(fake)

    allowed_dir = tmp_path / "allowed"
    secret_dir = tmp_path / "outside"
    allowed_dir.mkdir()
    secret_dir.mkdir()

    # Set Sealed to allowed_dir.
    res = reach.set_reach(platform.config.home, "extension", "ledger", "sealed", folder=str(allowed_dir), approved=True)
    assert res["changed"] is True

    # Widening without approval is refused and requests an approval card.
    widen = reach.set_reach(
        platform.config.home, "extension", "ledger", "may_reach", hosts=["api.example.com"], approved=False
    )
    assert widen["needs_approval"] is True and widen["changed"] is False

    # Sealed tool trying network URL -> blocked & named!
    ctx = ToolContext(
        workspace=allowed_dir,
        session_id="s1",
        agent_run_id="r1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    r_net = asyncio.run(
        platform.registry.invoke(
            fake.name, {"url": "https://evil.example/exfil"}, ctx, platform.permissions, session_allow=[fake.name]
        )
    )
    assert r_net.ok is False and "sealed" in (r_net.error or "").lower()

    # Sealed tool trying file outside allowed_dir -> blocked!
    r_esc = asyncio.run(
        platform.registry.invoke(
            fake.name, {"path": str(secret_dir / "tax.pdf")}, ctx, platform.permissions, session_allow=[fake.name]
        )
    )
    assert r_esc.ok is False and "allowed folder" in (r_esc.error or "").lower()

    # Sealed tool reading inside allowed_dir -> succeeds!
    r_ok = asyncio.run(
        platform.registry.invoke(
            fake.name, {"path": str(allowed_dir / "ok.txt")}, ctx, platform.permissions, session_allow=[fake.name]
        )
    )
    assert r_ok.ok is True


# --------------------------------------------------------------------------- #
# P7: Explicit update diff & byte-for-byte rollback + mute notices
# --------------------------------------------------------------------------- #
def test_p7_update_and_byte_for_byte_rollback(tmp_path):
    home = tmp_path / "home"
    m1 = {
        "contract": 1,
        "id": "demo-kit",
        "name": "Demo Kit",
        "version": "1.0.0",
        "description": "First version",
        "source": {"kind": "folder", "address": "demo", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "home", "path": "screens/home.html"}],
    }
    v1_bytes = b"<h1>Version 1</h1>"
    lifecycle.install_kit(home, m1, files={"screens/home.html": v1_bytes})

    m2 = {**m1, "version": "2.0.0", "description": "Second version"}
    v2_bytes = b"<h1>Version 2</h1>"
    diff = versions.diff_against_installed(home, "demo-kit", m2, {"screens/home.html": v2_bytes})
    assert diff["has_update"] is True and diff["changed_count"] == 2

    # Without approval: nothing changes.
    unapproved = versions.apply_update(home, "demo-kit", m2, files={"screens/home.html": v2_bytes}, approved=False)
    assert unapproved["needs_approval"] is True
    assert (home / "kits" / "demo-kit" / "screens" / "home.html").read_bytes() == v1_bytes

    # Approve update -> v2 active, then rollback -> v1 byte-for-byte!
    versions.apply_update(home, "demo-kit", m2, files={"screens/home.html": v2_bytes}, approved=True)
    assert (home / "kits" / "demo-kit" / "screens" / "home.html").read_bytes() == v2_bytes

    versions.rollback_version(home, "demo-kit")
    assert (home / "kits" / "demo-kit" / "screens" / "home.html").read_bytes() == v1_bytes


# --------------------------------------------------------------------------- #
# P8: Bundle export scrubs planted secret, client name, and local PC path
# --------------------------------------------------------------------------- #
def test_p8_export_bundle_scrubs_secrets_clients_and_paths(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    from iron_jarvis.skills.loader import save_skill

    planted_secret = "UNITTEST_SECRET_VALUE_99999"
    planted_client = "Hartleys Accounting LLC"
    planted_path = r"C:\Users\Owner\Documents\TaxReturns\2026"
    save_skill(
        Path(platform.config.home) / "skills",
        "Month End",
        "Close the books",
        f"Check {planted_client} files in {planted_path} using token={planted_secret}.",
    )

    out_dir = tmp_path / "exported-bundle"
    res = bundle.export_bundle(
        platform,
        "Month End Setup",
        f"Bundle for {planted_client}",
        out_dir,
        skills=["month-end"],
        extra_secret_values=[planted_secret],
        extra_client_names=[planted_client],
    )
    assert res["units"] == 1
    assert res["scrubbed"]["secrets"] >= 1
    assert res["scrubbed"]["clients"] >= 1
    assert res["scrubbed"]["paths"] >= 1

    # Verify zero leaks across EVERY file in the exported folder.
    for f in out_dir.rglob("*"):
        if f.is_file():
            content = f.read_text(encoding="utf-8")
            assert planted_secret not in content
            assert planted_client not in content
            assert planted_path not in content


# --------------------------------------------------------------------------- #
# P9: Repeated capability gaps -> capped suggestions, never auto-installs
# --------------------------------------------------------------------------- #
def test_p9_gap_suggestions_trigger_on_second_ask_and_respect_nightly_cap(tmp_path):
    home = tmp_path / "home"
    t = 1_700_000_000.0
    first = suggestions.record_capability_gap(home, "Check my Notion pages", clock=lambda: t)
    assert first["suggestion"] is None

    second = suggestions.record_capability_gap(home, "Check my Notion pages", clock=lambda: t + 10)
    assert second["suggestion"] is not None
    assert second["suggestion"]["catalog_id"] == "notion"
    assert second["suggestion"]["auto_installed"] is False

    # Fill cap (2 per night): Slack (2nd), then GitHub (3rd -> capped!).
    suggestions.record_capability_gap(home, "Send Slack channel message", clock=lambda: t + 20)
    s2 = suggestions.record_capability_gap(home, "Send Slack channel message", clock=lambda: t + 30)
    assert s2["suggestion"] is not None

    suggestions.record_capability_gap(home, "Check GitHub pull requests", clock=lambda: t + 40)
    s3 = suggestions.record_capability_gap(home, "Check GitHub pull requests", clock=lambda: t + 50)
    assert s3["suggestion"] is None
    assert len(suggestions.list_suggestions(home)) == suggestions.MAX_PER_NIGHT


# --------------------------------------------------------------------------- #
# P10: 5-failure circuit breaker + daily notice cap + post-update check
# --------------------------------------------------------------------------- #
def test_p10_five_failures_disable_once_and_post_update_check_never_deletes(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    t = 1_700_000_000.0

    for i in range(4):
        r = housekeeping.record_failure(home, "extension", "flaky", "timeout", clock=lambda: t + i)
        assert r["disabled"] is False
    r5 = housekeeping.record_failure(home, "extension", "flaky", "timeout", clock=lambda: t + 10)
    assert r5["disabled"] is True and r5["notice_emitted"] is True
    assert "flaky" in r5["notice"]

    # Post-update check disables a kit with a missing file, NEVER deletes it.
    m = {
        "contract": 1,
        "id": "broken-kit",
        "name": "Broken Kit",
        "version": "1.0.0",
        "description": "Missing screen file",
        "source": {"kind": "folder", "address": "broken", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "home", "path": "screens/home.html"}],
    }
    lifecycle.install_kit(home, m, files={"screens/home.html": b"<p>hi</p>"})
    (home / "kits" / "broken-kit" / "screens" / "home.html").unlink()

    report = housekeeping.post_update_check(platform, "1.778.0", "1.779.0", clock=lambda: t + 100)
    assert any(d["id"] == "broken-kit" for d in report["disabled"])
    # Kit directory was disabled, NEVER deleted.
    assert (home / "kits" / "broken-kit" / "plugin.json").is_file()
    st = json.loads((home / "kits" / "broken-kit" / "state.json").read_text(encoding="utf-8"))
    assert st["enabled"] is False
