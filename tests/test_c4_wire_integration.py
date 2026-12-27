"""Stage 2 cross-track wire integration tests (`feat/c4-v1810`).

Verifies all 5 Cycle 4 cross-track wire contracts end-to-end across merged
Track 4A (`feat/c4-ext`), Track 4B (`feat/c4-models`), Track 4C
(`feat/c4-devices`), and Track 4D (`feat/c4-ux`):

1. C4-D1 (`daemon/routes/agents.py` & `daemon/routes/agents_mcp.py` <->
   `mcp/tools.py` <-> `ToolsPage.tsx`, `DirectoryPage.tsx`, `PluginsList.tsx`):
   `POST /mcp/servers/{name}/reload` returns exact 3 keys
   `{"ok", "tools_loaded", "last_error"}` by default; `?detail=1` includes
   `reason`, `fix`, `sign_in`, and non-empty `stderr_tail` (verified both
   against a real failing stdio subprocess and across both route registrations);
   and static source verification confirms `ToolsPage.tsx`, `DirectoryPage.tsx`,
   and `PluginsList.tsx` all pass `?detail=1` with zero bare
   `/mcp/servers/.../reload` runtime callers left anywhere in `dashboard/`.
2. C4-D2 (`daemon/routes/mcpserver.py` + `mcpserver/external_tokens.py` <->
   `dashboard/lib/v1806Client.ts` + `dashboard/components/plugins/PluginsExtras.tsx`):
   Expired external token rotation via `POST /mcpserver/tokens/{id}/rotate`
   fails with HTTP 400 and the plain-English message when no expiry option is
   supplied, succeeds with `expires_in_days` or `clear_expiry=True` (restoring
   live `/mcp` authentication), and matches `v1806Client.ts`'s
   `rotateExternalToken` body fields (`expires_in_days`, `clear_expiry`).
3. C4-A12 (`daemon/routes/comm_integrations.py` + `webhooks/outbound.py` <->
   `dashboard/components/reflex/WebhooksPanel.tsx`):
   `POST /webhooks/{slug}/test` returns `ok=False, enabled=False` for disabled
   webhooks (and `ok=False, handler_active=False` for inactive listeners),
   refuses inbound/outbound direction collision in both directions with HTTP 409
   without clobbering existing rows or live handlers, and aligns cleanly with
   `WebhooksPanel.tsx`.
4. C4-B6 + C4-B10 (`daemon/routes/comm.py` + `comm/channels.py` +
   `comm/integrations.py` <-> `phone/links.py` & `comm/prompts.py`):
   Slack `webhook_url_secret` persisted via `POST /comm/channels` (matching the
   `/comm/channel-types` secret schema) resolves cleanly in `SlackChannel.send`,
   prevents paired-phone door links in `phone/links.py:reach_of`, and returns
   `""` in `comm/prompts.py:_default_address` even when a bot token + DM channel
   are also configured.
5. C4-D10 (`deliverables/office_audit.py`, `daemon/routes/plugins.py`,
   `kits/screens.py`, `PluginsExtras.tsx`, `ConnectorSetupModal.tsx`,
   `WebhooksPanel.tsx`, `SwarmPane.tsx`, `dashboard/app/fleet/page.tsx`):
   Zero spaced em-dashes (` — `) across all Cycle 4 touched user-visible strings
   (verified both at runtime and statically) and zero `"Context window"` tooltip
   in `dashboard/app/fleet/page.tsx`.
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select
from typer.testing import CliRunner

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.comm import integrations as comm_integrations
from iron_jarvis.comm import prompts as comm_prompts
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon import cli_ext
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import agents as agents_routes
from iron_jarvis.daemon.routes import agents_mcp as agents_mcp_routes
from iron_jarvis.daemon.routes import comm as comm_routes
from iron_jarvis.daemon.routes import plugins as plugins_routes
from iron_jarvis.deliverables import office_audit
from iron_jarvis.kits import screens as kit_screens
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.mcpserver import external_tokens
from iron_jarvis.phone import links as phone_links
from iron_jarvis.tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult
from iron_jarvis.webhooks.models import WebhookRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"

INSTALL_TOKEN = "unit-install-token-c4-wire"

pytestmark = [pytest.mark.timeout(120)]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _strip_ts_comments(source: str) -> str:
    """Remove `/* ... */` and `// ...` comments outside string literals."""
    out: list[str] = []
    i = 0
    n = len(source)
    in_quote: str | None = None
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "*":
            end = source.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "/" and nxt == "/":
            end = source.find("\n", i + 2)
            if end == -1:
                break
            out.append("\n")
            i = end + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# =========================================================================== #
# 1. C4-D1: POST /mcp/servers/{name}/reload (?detail=1, stderr_tail, UI pins)
# =========================================================================== #
def test_c4_d1_wire_mcp_reload_detail_stderr_tail_and_dashboard_callers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    d = app.state.d
    client = TestClient(app)

    # Part A: Real production reload_pack against an actual failing stdio pack
    # (no mock on reload_pack) proving real subprocess stderr is captured in
    # stderr_tail on ?detail=1 and withheld from the default 3-key shape.
    sentinel_err = "Error: DEMO_C4_STDERR_SENTINEL missing"
    platform.config.mcp_servers = [
        {
            "name": "c4-real-stderr",
            "transport": "stdio",
            "command": sys.executable,
            "args": [
                "-c",
                f"import sys; sys.stderr.write({sentinel_err!r} + '\\n'); sys.stderr.flush(); sys.exit(1)",
            ],
            "enabled": True,
        }
    ]

    try:
        r_default_real = client.post(
            "/mcp/servers/c4-real-stderr/reload", json={}, headers=_auth_headers()
        )
        assert r_default_real.status_code == 200, r_default_real.text
        b_default_real = r_default_real.json()
        assert set(b_default_real.keys()) == {"ok", "tools_loaded", "last_error"}
        assert b_default_real["ok"] is False
        assert b_default_real["tools_loaded"] == 0
        assert isinstance(b_default_real["last_error"], str) and b_default_real["last_error"].strip()

        r_detail_real = client.post(
            "/mcp/servers/c4-real-stderr/reload?detail=1", json={}, headers=_auth_headers()
        )
        assert r_detail_real.status_code == 200, r_detail_real.text
        b_detail_real = r_detail_real.json()
        assert b_detail_real["ok"] is False
        assert b_detail_real["tools_loaded"] == 0
        assert isinstance(b_detail_real.get("reason"), str)
        assert isinstance(b_detail_real.get("fix"), str)
        assert isinstance(b_detail_real.get("stderr_tail"), str)
        assert sentinel_err in b_detail_real["stderr_tail"]

        # Part B: Verify reason, fix, sign_in, and non-empty stderr_tail across
        # BOTH route registrations (agents.py live app & agents_mcp.py fallback)
        # AND cli_ext.mcp_reload against the live FastAPI route.
        sign_in_payload = {"needed": True, "company": "Northwind"}
        canned_full = {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
            "reason": "Northwind needs you to sign in again.",
            "fix": "Open Tools and press Sign in with Northwind.",
            "sign_in": sign_in_payload,
            "stderr_tail": "AuthError: session expired",
        }
        monkeypatch.setattr(mcp_tools, "reload_pack", lambda *a, **kw: dict(canned_full))

        r_compat = client.post("/mcp/servers/northwind/reload", json={}, headers=_auth_headers())
        assert r_compat.status_code == 200
        assert r_compat.json() == {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
        }

        r_full = client.post(
            "/mcp/servers/northwind/reload?detail=1", json={}, headers=_auth_headers()
        )
        assert r_full.status_code == 200
        expected_full = {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
            "reason": "Northwind needs you to sign in again.",
            "fix": "Open Tools and press Sign in with Northwind.",
            "sign_in": sign_in_payload,
            "stderr_tail": "AuthError: session expired",
        }
        assert r_full.json() == expected_full

        # Verify agents_mcp.py fallback (register_reload=None) matches byte-for-byte.
        fallback_app = FastAPI()
        agents_mcp_routes.register(fallback_app, d, register_reload=None)
        fb_client = TestClient(fallback_app)
        assert fb_client.post("/mcp/servers/northwind/reload", json={}).json() == r_compat.json()
        assert fb_client.post("/mcp/servers/northwind/reload?detail=1", json={}).json() == expected_full

        # Verify direct agents._register_reload_mcp_route matches byte-for-byte.
        direct_app = FastAPI()
        agents_routes._register_reload_mcp_route(direct_app, d)
        direct_client = TestClient(direct_app)
        assert direct_client.post("/mcp/servers/northwind/reload", json={}).json() == r_compat.json()
        assert direct_client.post("/mcp/servers/northwind/reload?detail=1", json={}).json() == expected_full

        # Empty stderr_tail must be omitted cleanly.
        monkeypatch.setattr(
            mcp_tools, "reload_pack", lambda *a, **kw: {**canned_full, "stderr_tail": ""}
        )
        r_no_tail = client.post(
            "/mcp/servers/northwind/reload?detail=1", json={}, headers=_auth_headers()
        )
        assert r_no_tail.status_code == 200
        assert "stderr_tail" not in r_no_tail.json()

        # Verify CLI consumer hits ?detail=1 against the live app and preserves stderr_tail in --json.
        monkeypatch.setattr(mcp_tools, "reload_pack", lambda *a, **kw: dict(canned_full))
        from iron_jarvis.daemon.client import DaemonClient

        seen_paths: list[str] = []

        def _bridge_call(_self: DaemonClient, method: str, path: str, **_kw: Any) -> dict[str, Any]:
            seen_paths.append(path)
            r = client.request(method, path, headers=_auth_headers())
            assert r.status_code == 200, r.text
            return r.json()

        monkeypatch.setattr(DaemonClient, "_call", _bridge_call)
        cli_res = CliRunner().invoke(cli_ext.mcp_app, ["reload", "northwind", "--json"])
        assert cli_res.exit_code == 1
        assert seen_paths[-1] == "/mcp/servers/northwind/reload?detail=1"
        assert json.loads(cli_res.output) == expected_full

        # Part C: Static source verification across ALL non-test dashboard TS/TSX files.
        required_callers = {
            DASHBOARD_DIR / "components" / "settings" / "pages" / "ToolsPage.tsx",
            DASHBOARD_DIR / "components" / "settings" / "pages" / "DirectoryPage.tsx",
            DASHBOARD_DIR / "components" / "plugins" / "PluginsList.tsx",
        }
        bare_callers: list[str] = []
        detail_callers: set[Path] = set()
        reload_url_rx = re.compile(r"/mcp/servers/[^\"'`\s]+/reload(\?detail=1)?")

        for path in sorted(DASHBOARD_DIR.rglob("*")):
            if path.suffix not in (".ts", ".tsx"):
                continue
            if any(part in ("node_modules", "__tests__", ".next") for part in path.parts):
                continue
            code = _strip_ts_comments(_read_lf(path))
            for m in reload_url_rx.finditer(code):
                if m.group(1) == "?detail=1":
                    detail_callers.add(path)
                else:
                    bare_callers.append(f"{path.relative_to(REPO_ROOT)}: {m.group(0)}")

        assert bare_callers == [], f"Found bare /mcp/servers/.../reload callers: {bare_callers}"
        assert required_callers.issubset(detail_callers), (
            f"Missing ?detail=1 reload callers: {required_callers - detail_callers}"
        )

        # Confirm each UI caller consumes the expanded diagnostic fields.
        tools_src = _read_lf(DASHBOARD_DIR / "components" / "settings" / "pages" / "ToolsPage.tsx")
        dir_src = _read_lf(DASHBOARD_DIR / "components" / "settings" / "pages" / "DirectoryPage.tsx")
        plugins_src = _read_lf(DASHBOARD_DIR / "components" / "plugins" / "PluginsList.tsx")
        assert "stderr_tail: res.stderr_tail ?? null" in tools_src
        assert "stderr_tail: res.stderr_tail ?? null" in dir_src
        assert "res.reason || res.last_error" in plugins_src
        assert "res.fix" in plugins_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 2. C4-D2: Expired external token rotation route <-> v1806Client & PluginsExtras
# =========================================================================== #
def test_c4_d2_wire_expired_external_token_rotate_route_and_dashboard_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    fake_now = [datetime(2026, 9, 1, 10, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(external_tokens, "_now_fn", lambda: fake_now[0])

    home = tmp_path / "home"
    app = create_app(str(home))
    platform = app.state.platform
    actual_home = Path(platform.config.home)
    client = TestClient(app)

    try:
        # 1. Mint a short-lived external API token via POST /mcpserver/tokens.
        create_resp = client.post(
            "/mcpserver/tokens",
            json={
                "label": "Cycle 4 CLI helper",
                "capabilities": ["memory", "skills"],
                "local_only": True,
                "expires_in_days": 2,
            },
            headers=_auth_headers(),
        )
        assert create_resp.status_code == 200, create_resp.text
        created = create_resp.json()
        token_id = created["id"]
        old_secret = created["token"]
        assert old_secret.startswith(external_tokens.TOKEN_PREFIX)
        assert created["expired"] is False
        assert created["expires_at"] is not None

        # Live token resolves and authenticates on POST /mcp initialize.
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "c4-wire", "version": "1.0"},
            },
        }
        mcp_ok = client.post(
            "/mcp",
            json=init_payload,
            headers={"Authorization": f"Bearer {old_secret}", "Accept": "application/json"},
        )
        assert mcp_ok.status_code == 200, mcp_ok.text

        # 2. Advance clock past expiry: token reports expired and fails /mcp auth (401).
        fake_now[0] += timedelta(days=5)
        listed = client.get("/mcpserver/tokens", headers=_auth_headers())
        assert listed.status_code == 200
        row = next(t for t in listed.json()["tokens"] if t["id"] == token_id)
        assert row["expired"] is True

        mcp_expired = client.post(
            "/mcp",
            json=init_payload,
            headers={"Authorization": f"Bearer {old_secret}", "Accept": "application/json"},
        )
        assert mcp_expired.status_code == 401

        # 3. Rotating an expired token with no expiry option returns HTTP 400
        #    with plain-English guidance (no internal field names leaked).
        expected_msg = (
            "This key has expired. Choose a new expiry or clear its expiry when rotating it."
        )
        for req_kwargs in ({"json": {}}, {}):
            rot_fail = client.post(
                f"/mcpserver/tokens/{token_id}/rotate",
                headers=_auth_headers(),
                **req_kwargs,
            )
            assert rot_fail.status_code == 400, rot_fail.text
            detail = rot_fail.json()["detail"]
            assert detail == expected_msg
            assert "expires_in_days" not in detail
            assert "clear_expiry" not in detail

        # 4. Rotating with expires_in_days succeeds, mints a fresh secret, and restores /mcp access.
        rot_days = client.post(
            f"/mcpserver/tokens/{token_id}/rotate",
            json={"expires_in_days": 30},
            headers=_auth_headers(),
        )
        assert rot_days.status_code == 200, rot_days.text
        body_days = rot_days.json()
        new_secret_1 = body_days["token"]
        assert new_secret_1 != old_secret
        assert body_days["expired"] is False
        assert body_days["expires_at"] is not None
        assert body_days.get("rotated_at")

        # Old secret remains invalid; new secret works immediately on /mcp and in store.
        assert external_tokens.resolve_external_token(actual_home, old_secret) is None
        assert external_tokens.resolve_external_token(actual_home, new_secret_1) is not None
        mcp_revived = client.post(
            "/mcp",
            json=init_payload,
            headers={"Authorization": f"Bearer {new_secret_1}", "Accept": "application/json"},
        )
        assert mcp_revived.status_code == 200, mcp_revived.text

        # 5. Expire again and rotate with clear_expiry=True -> permanent active key.
        fake_now[0] += timedelta(days=35)
        rot_again_fail = client.post(
            f"/mcpserver/tokens/{token_id}/rotate", json={}, headers=_auth_headers()
        )
        assert rot_again_fail.status_code == 400

        rot_clear = client.post(
            f"/mcpserver/tokens/{token_id}/rotate",
            json={"clear_expiry": True},
            headers=_auth_headers(),
        )
        assert rot_clear.status_code == 200, rot_clear.text
        body_clear = rot_clear.json()
        new_secret_2 = body_clear["token"]
        assert new_secret_2 != new_secret_1
        assert body_clear["expired"] is False
        assert body_clear["expires_at"] is None
        assert external_tokens.resolve_external_token(actual_home, new_secret_1) is None
        assert external_tokens.resolve_external_token(actual_home, new_secret_2) is not None
        mcp_perm = client.post(
            "/mcp",
            json=init_payload,
            headers={"Authorization": f"Bearer {new_secret_2}", "Accept": "application/json"},
        )
        assert mcp_perm.status_code == 200, mcp_perm.text

        # 6. Cross-check v1806Client.ts & PluginsExtras.tsx match route path and exact body keys.
        client_src = _read_lf(DASHBOARD_DIR / "lib" / "v1806Client.ts")
        assert "export interface RotateExternalTokenOptions" in client_src
        assert "expires_in_days?: number;" in client_src
        assert "clear_expiry?: boolean;" in client_src
        assert "body.clear_expiry = true;" in client_src
        assert "body.expires_in_days = opts.expires_in_days;" in client_src
        assert "`/mcpserver/tokens/${encodeURIComponent(tokenId)}/rotate`" in client_src

        extras_src = _read_lf(DASHBOARD_DIR / "components" / "plugins" / "PluginsExtras.tsx")
        assert "{ clear_expiry: true }" in extras_src
        assert "{ expires_in_days: Number(rotateExpiryChoice) }" in extras_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 3. C4-A12: Disabled webhook /test & HTTP 409 direction collision <-> UI
# =========================================================================== #
def test_c4_a12_wire_webhooks_disabled_test_and_409_direction_collision_align_with_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    try:
        # 1. Register an inbound webhook and verify healthy test state.
        reg_in = client.post(
            "/webhooks",
            json={"slug": "c4-wire-recv", "direction": "inbound"},
            headers=_auth_headers(),
        )
        assert reg_in.status_code == 200, reg_in.text

        ok_test = client.post("/webhooks/c4-wire-recv/test", json={}, headers=_auth_headers())
        assert ok_test.status_code == 200
        ok_body = ok_test.json()
        assert ok_body["ok"] is True
        assert ok_body["enabled"] is True
        assert ok_body["handler_active"] is True

        # 2. Disable the inbound webhook -> /test must honestly report ok=False, enabled=False + error.
        with session_scope(platform.engine) as db:
            row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "c4-wire-recv")).first()
            assert row is not None
            row.enabled = False
            db.add(row)
            db.commit()

        disabled_test = client.post(
            "/webhooks/c4-wire-recv/test", json={}, headers=_auth_headers()
        )
        assert disabled_test.status_code == 200
        dis_body = disabled_test.json()
        assert dis_body["ok"] is False
        assert dis_body["enabled"] is False
        assert dis_body["direction"] == "inbound"
        assert "disabled" in str(dis_body.get("error") or "").lower()

        # Re-enable and verify missing live handler also reports ok=False, handler_active=False.
        with session_scope(platform.engine) as db:
            row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "c4-wire-recv")).first()
            assert row is not None
            row.enabled = True
            db.add(row)
            db.commit()

        saved_handler = platform.inbound_webhooks._handlers.pop("c4-wire-recv")
        no_handler_test = client.post(
            "/webhooks/c4-wire-recv/test", json={}, headers=_auth_headers()
        )
        assert no_handler_test.status_code == 200
        nh_body = no_handler_test.json()
        assert nh_body["ok"] is False
        assert nh_body["enabled"] is True
        assert nh_body["handler_active"] is False
        assert "handler" in str(nh_body.get("error") or "").lower()
        platform.inbound_webhooks._handlers["c4-wire-recv"] = saved_handler

        # 3. Direction collision (inbound -> outbound) fails with HTTP 409 and preserves existing row + handler.
        col_out = client.post(
            "/webhooks",
            json={
                "slug": "c4-wire-recv",
                "direction": "outbound",
                "target_url": "https://93.184.216.34/hooks/c4-collision",
                "event_types": ["session.completed"],
            },
            headers=_auth_headers(),
        )
        assert col_out.status_code == 409, col_out.text
        assert "already exists" in col_out.json()["detail"].lower()
        assert "c4-wire-recv" in platform.inbound_webhooks._handlers
        with session_scope(platform.engine) as db:
            kept = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "c4-wire-recv")).first()
            assert kept is not None and kept.direction == "inbound"

        # 4. Reverse direction collision (outbound -> inbound) also fails with HTTP 409.
        reg_out = client.post(
            "/webhooks",
            json={
                "slug": "c4-wire-send",
                "direction": "outbound",
                "target_url": "https://93.184.216.34/hooks/c4-out",
                "event_types": ["session.completed"],
            },
            headers=_auth_headers(),
        )
        assert reg_out.status_code == 200, reg_out.text

        col_in = client.post(
            "/webhooks",
            json={"slug": "c4-wire-send", "direction": "inbound"},
            headers=_auth_headers(),
        )
        assert col_in.status_code == 409, col_in.text
        assert "already exists" in col_in.json()["detail"].lower()
        with session_scope(platform.engine) as db:
            kept_out = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == "c4-wire-send")
            ).first()
            assert kept_out is not None and kept_out.direction == "outbound"

        # 5. Cross-check WebhooksPanel.tsx surfaces !res?.ok errors and ApiError (409) messages.
        panel_src = _read_lf(DASHBOARD_DIR / "components" / "reflex" / "WebhooksPanel.tsx")
        assert "const failed = !res?.ok || secretMissing;" in panel_src
        assert "res?.error?.trim()" in panel_src
        assert "ok: Boolean(res?.ok) && ready && !secretMissing" in panel_src
        assert 'await post("/webhooks"' in panel_src
        assert "setFormError(err instanceof ApiError ? err.message : String(err));" in panel_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 4. C4-B6 + C4-B10: Slack webhook_url_secret across links, prompts & schema
# =========================================================================== #
def test_c4_b6_b10_wire_slack_vaulted_webhook_url_secret_across_links_prompts_and_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    home = tmp_path / "home"
    app = create_app(str(home))
    platform = app.state.platform
    actual_home = Path(platform.config.home)
    client = TestClient(app)

    webhook_url = "https://hooks.example.test/incoming/c4-b6-b10-vaulted"

    try:
        # 1. Verify /comm/channel-types marks Slack webhook_url as secret=True,
        #    and daemon/routes/comm._channel_config_problem accepts webhook_url_secret.
        types_resp = client.get("/comm/channel-types", headers=_auth_headers())
        assert types_resp.status_code == 200
        slack_schema = next(t for t in types_resp.json()["types"] if t["type"] == "slack")
        webhook_field = next(f for f in slack_schema["fields"] if f["key"] == "webhook_url")
        assert webhook_field["secret"] is True

        assert comm_routes._channel_config_problem(
            "slack", {"webhook_url_secret": "channel_demo_webhook_url"}
        ) is None
        # Also verify comm/integrations.py schema covers Discord webhook_url_secret
        # and Slack channel/token/webhook fields cleanly.
        specs = {s.name: s for s in comm_integrations.channel_integrations()}
        assert "webhook_url" in specs["slack"].config_fields
        assert "token_secret" in specs["slack"].secret_fields
        assert "webhook_url_secret" in specs["discord"].secret_fields

        # 2. Save a Slack channel that has BOTH a vaulted incoming webhook AND a bot
        #    token + DM channel id (D12345678). Because SlackChannel.send prefers the
        #    webhook for alerts, BOTH phone/links.py and comm/prompts.py MUST treat
        #    it as webhook-backed (never ALONE DM, never default address d12345678).
        add_combo = client.post(
            "/comm/channels",
            json={
                "name": "slack-vaulted-combo",
                "type": "slack",
                "config": {
                    "webhook_url": webhook_url,
                    "token": "unit-slack-bot-tok-c4",
                    "channel": "D12345678",
                    "new_destination": True,
                },
            },
            headers=_auth_headers(),
        )
        assert add_combo.status_code == 200, add_combo.text

        stored_combo = platform.config.comm["channels"]["slack-vaulted-combo"]
        assert stored_combo.get("webhook_url_secret") == "channel_slack-vaulted-combo_webhook_url"
        assert "webhook_url" not in stored_combo
        assert platform.secrets.get("channel_slack-vaulted-combo_webhook_url") == webhook_url

        # Zero plaintext webhook_url leaked into config.toml.
        toml_text = _read_lf(actual_home / "config.toml")
        assert webhook_url not in toml_text
        assert "channel_slack-vaulted-combo_webhook_url" in toml_text

        live_combo = platform.notifier.get("slack-vaulted-combo")
        assert live_combo is not None

        # C4-B6: phone/links.py refuses to emit paired-phone door links on vaulted webhook.
        reach_combo = phone_links.reach_of(live_combo)
        assert reach_combo.reach == phone_links.UNKNOWN
        assert reach_combo.why == phone_links.WHY_SLACK_WEBHOOK
        assert phone_links.link_names({"slack-vaulted-combo": live_combo}) == []

        # C4-B10: comm/prompts.py returns "" default address for vaulted webhook.
        assert comm_prompts._default_address(live_combo) == ""

        # Live SlackChannel.send resolves webhook_url_secret from Vault and posts to it.
        posted: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            live_combo,
            "_post",
            lambda url, payload, headers=None: (posted.append((url, payload)) or {"ok": True}),
        )
        send_res = live_combo.send("Cycle 4 Slack vault parity check")
        assert send_res["ok"] is True
        assert posted == [(webhook_url, {"text": "Cycle 4 Slack vault parity check"})]

        # 3. Control: a pure bot-token DM Slack channel (no webhook_url / webhook_url_secret)
        #    remains ALONE in phone/links.py and reports its DM id in comm/prompts.py.
        add_dm = client.post(
            "/comm/channels",
            json={
                "name": "slack-dm-only",
                "type": "slack",
                "config": {
                    "token": "unit-slack-bot-tok-dm",
                    "channel": "D12345678",
                    "new_destination": True,
                },
            },
            headers=_auth_headers(),
        )
        assert add_dm.status_code == 200, add_dm.text
        live_dm = platform.notifier.get("slack-dm-only")
        assert live_dm is not None
        assert phone_links.reach_of(live_dm).reach == phone_links.ALONE
        assert phone_links.link_names({"slack-dm-only": live_dm}) == ["slack-dm-only"]
        assert comm_prompts._default_address(live_dm) == "d12345678"
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 5. C4-D10: Zero spaced em-dashes across Cycle 4 copy & plain /fleet tooltip
# =========================================================================== #
def _python_non_docstring_em_dash_hits(path: Path) -> list[tuple[int, str]]:
    """Return `(lineno, literal)` for any non-docstring Python string containing ` — `."""
    src = _read_lf(path)
    tree = ast.parse(src)
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                docstring_lines.add(node.body[0].value.lineno)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.lineno in docstring_lines:
                continue
            if " \u2014 " in node.value:
                hits.append((node.lineno, node.value))
    return hits


def test_c4_d10_wire_zero_spaced_em_dashes_and_plain_fleet_context_tooltip(
    tmp_path: Path,
) -> None:
    # Part A: Live runtime verification of Python user-visible strings touched in Cycle 4.
    xlsx = tmp_path / "c4_excel_only.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = 7
    ws["A2"] = "=LET(v, A1, v*3)"
    wb.save(xlsx)

    rep = office_audit.audit_office_deliverables([xlsx], workspace=tmp_path)
    assert rep.ok is True
    assert len(rep.unverified_formulas) == 1
    assert " \u2014 " not in rep.summary_line
    assert "Verified (1 formula calculates when opened in Excel)" in rep.summary_line

    class _AskingTool(Tool):
        name = "c4_wire_spend_tool"
        description = "Always asks."
        risk_class = RiskClass.READ
        reversibility = Reversibility.READONLY
        input_schema = {"type": "object", "properties": {}}

        async def spend_check(self, args: dict, ctx: ToolContext) -> SpendCheck:
            return SpendCheck(ask=True, words="needs confirmation")

        async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
            return ToolResult(ok=True, output="ok")

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    try:
        platform.registry.register(_AskingTool())
        ctx = ToolContext(
            workspace=tmp_path,
            session_id="c4-wire",
            agent_run_id="c4-wire-run",
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
        )
        plugin_refusal = asyncio.run(
            plugins_routes._custom_tool_own_check_refusal(
                platform.registry, "c4_wire_spend_tool", {}, ctx
            )
        )
        assert " \u2014 " not in plugin_refusal
        assert "Not run from the test button." in plugin_refusal

        screen_refusal = asyncio.run(
            kit_screens._screen_own_check_refusal(
                platform,
                "c4_wire_spend_tool",
                {},
                ctx,
                allowed_names={"c4_wire_spend_tool"},
            )
        )
        assert " \u2014 " not in screen_refusal
        assert "Not run from a sealed screen." in screen_refusal
    finally:
        platform.outbound_webhooks.close()

    # Part B: Static AST verification across all 3 Cycle 4 Python files (zero non-docstring ` — `).
    for rel in (
        "src/iron_jarvis/deliverables/office_audit.py",
        "src/iron_jarvis/daemon/routes/plugins.py",
        "src/iron_jarvis/kits/screens.py",
    ):
        hits = _python_non_docstring_em_dash_hits(REPO_ROOT / rel)
        assert hits == [], f"Spaced em-dash found in {rel}: {hits}"

    # Part C: Static verification across Cycle 4 TSX files (non-comment code).
    for rel in (
        "dashboard/components/plugins/PluginsExtras.tsx",
        "dashboard/components/plugins/ConnectorSetupModal.tsx",
        "dashboard/components/reflex/WebhooksPanel.tsx",
    ):
        code = _strip_ts_comments(_read_lf(REPO_ROOT / rel))
        bad_lines = [
            f"{idx}: {ln.strip()}"
            for idx, ln in enumerate(code.splitlines(), 1)
            if " \u2014 " in ln
        ]
        assert bad_lines == [], f"Spaced em-dash found in {rel}: {bad_lines}"

    swarm_code = _strip_ts_comments(_read_lf(DASHBOARD_DIR / "components" / "buildCode" / "SwarmPane.tsx"))
    assert " \u2014 Swarm" not in swarm_code
    assert "${snapshot.title}: Swarm" in swarm_code

    # Part D: /fleet plain-English tooltip (zero "Context window").
    fleet_src = _read_lf(DASHBOARD_DIR / "app" / "fleet" / "page.tsx")
    assert "Context window" not in fleet_src
    assert 'title="How much this model can hold at once"' in fleet_src
