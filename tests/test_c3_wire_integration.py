"""Stage 2 cross-track wire integration tests (`feat/c3-v1809`).

Verifies all 5 Cycle 3 cross-track wire contracts end-to-end across merged
Track 3A (`feat/c3-ext`), Track 3B (`feat/c3-models`), Track 3C
(`feat/c3-devices`), and Track 3D (`feat/c3-ux`):

1. C3-D1 (`daemon/routes/comm_integrations.py` <-> `dashboard/components/reflex/WebhooksPanel.tsx`):
   `POST /webhooks/{slug}/test` returns `{"ok": False, "secret_missing": True, "error": "..."}`
   when a configured inbound Vault secret is absent, matching `WebhooksPanel.tsx`
   (`!res?.ok || secretMissing`).
2. C3-A15 (`daemon/routes/agents.py` & `daemon/routes/agents_mcp.py` <->
   `daemon/cli_ext.py` & `dashboard/components/plugins/PluginsList.tsx`):
   `POST /mcp/servers/{name}/reload` preserves the v1.229.0 3-key shape by
   default and forwards `reason`, `fix`, and `sign_in` cleanly with `?detail=1`
   across both route registrations, consumed end-to-end by `cli_ext.mcp_reload`
   and `PluginsList.tsx`.
3. C3-B10 (`daemon/app.py` <-> `daemon/routes/comm.py` <-> `comm/channels.py`):
   Slack channel schema marks `webhook_url` as `secret: True`, `POST /comm/channels`
   stores it in Vault (`webhook_url_secret`) with zero plaintext in `config.toml`,
   and `SlackChannel.send` resolves `webhook_url_secret` end-to-end.
4. C3-D4 (`daemon/routes/plugins.py` / `kits/door.py` <-> `dashboard/components/plugins/PluginAddBox.tsx`):
   `POST /plugins/add` for a curated OAuth hosted extension returns
   `needs_sign_in: True` and its server `id`, matching `PluginAddBox.tsx`'s
   `/tools?server=...` sign-in guidance.
5. C3-A3 + C3-D2 (`platform.py` + `webhooks/outbound.py` <-> `dashboard/components/reflex/WebhooksPanel.tsx`):
   Outbound delivery posts `canonical_bytes(payload)` with `Content-Type: application/json`
   and HMAC-SHA256 `X-IronJarvis-Signature` (no `X-IronJarvis-Timestamp`), matching
   `WebhooksPanel.tsx`'s outbound signing hint.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.core.events import Event
from iron_jarvis.daemon import cli_ext
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import agents as agents_routes
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.webhooks.security import canonical_bytes, sign, verify

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"

INSTALL_TOKEN = "unit-install-token-c3-wire"

pytestmark = [pytest.mark.timeout(120)]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


# =========================================================================== #
# 1. C3-D1: POST /webhooks/{slug}/test missing Vault secret <-> WebhooksPanel
# =========================================================================== #
def test_c3_d1_wire_inbound_webhook_test_missing_vault_secret_matches_webhooks_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    secret_name = "webhook_signing_c3_d1"
    secret_val = "unit-inbound-hmac-secret-c3"
    platform.secrets.set(secret_name, secret_val, kind="token")

    try:
        # Register an inbound webhook referencing the Vault secret.
        reg = client.post(
            "/webhooks",
            json={
                "slug": "c3-inbound-check",
                "direction": "inbound",
                "secret_name": secret_name,
            },
            headers=_auth_headers(),
        )
        assert reg.status_code == 200
        assert reg.json() == {"slug": "c3-inbound-check", "direction": "inbound"}

        # With Vault secret present, /test reports ok=True, has_secret=True, secret_missing=False.
        ok_resp = client.post("/webhooks/c3-inbound-check/test", json={}, headers=_auth_headers())
        assert ok_resp.status_code == 200
        ok_body = ok_resp.json()
        assert ok_body["ok"] is True
        assert ok_body["direction"] == "inbound"
        assert ok_body["handler_active"] is True
        assert ok_body["has_secret"] is True
        assert ok_body["secret_missing"] is False
        assert ok_body["endpoint"] == "/webhooks/c3-inbound-check"

        # Remove the Vault secret (simulating vault loss / rotation mismatch).
        platform.secrets.delete(secret_name)
        assert platform.secrets.get(secret_name) is None

        # /test must fail honestly with ok=False, secret_missing=True, and a plain Vault error.
        missing_resp = client.post("/webhooks/c3-inbound-check/test", json={}, headers=_auth_headers())
        assert missing_resp.status_code == 200
        body = missing_resp.json()
        assert body["ok"] is False
        assert body["slug"] == "c3-inbound-check"
        assert body["direction"] == "inbound"
        assert body["has_secret"] is False
        assert body["secret_missing"] is True
        assert isinstance(body.get("error"), str) and body["error"].strip()
        assert secret_name in body["error"]
        assert "Vault" in body["error"]
        assert body["endpoint"] == "/webhooks/c3-inbound-check"

        # Cross-check WebhooksPanel.tsx handles this exact wire shape.
        panel_src = _read_lf(DASHBOARD_DIR / "components" / "reflex" / "WebhooksPanel.tsx")
        assert "secret_missing?: boolean;" in panel_src
        assert "const secretMissing = Boolean(res?.secret_missing);" in panel_src
        assert "const failed = !res?.ok || secretMissing;" in panel_src
        assert "ok: Boolean(res?.ok) && ready && !secretMissing" in panel_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 2. C3-A15: POST /mcp/servers/{name}/reload -> reason, fix, sign_in
# =========================================================================== #
def test_c3_a15_wire_mcp_reload_forwards_reason_fix_and_sign_in_to_cli_and_plugins_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    d = app.state.d
    client = TestClient(app)

    sign_in_payload = {"needed": True, "company": "Acme Cloud"}
    call_returns: dict[str, dict[str, Any]] = {
        "acme-oauth": {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
            "reason": "Acme Cloud needs you to sign in again.",
            "fix": "Open Tools and press Sign in with Acme Cloud.",
            "sign_in": sign_in_payload,
        },
        "plain-fail": {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "Connection refused",
            "reason": "The extension server did not answer.",
            "fix": "Start the extension server and retry.",
        },
    }

    def _fake_reload_pack(_plat: Any, name: str, **_kw: Any) -> dict[str, Any]:
        if name not in call_returns:
            raise KeyError(name)
        return dict(call_returns[name])

    monkeypatch.setattr(mcp_tools, "reload_pack", _fake_reload_pack)

    try:
        # Path A: Live app route (registered through agents_mcp -> agents._register_reload_mcp_route).
        # Default (no detail param) keeps the v1.229.0 3-key shape byte-for-byte.
        resp_compat = client.post("/mcp/servers/acme-oauth/reload", json={}, headers=_auth_headers())
        assert resp_compat.status_code == 200
        assert resp_compat.json() == {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
        }

        # Opt-in ?detail=1 forwards reason, fix, and sign_in.
        resp_oauth = client.post("/mcp/servers/acme-oauth/reload?detail=1", json={}, headers=_auth_headers())
        assert resp_oauth.status_code == 200
        body_oauth = resp_oauth.json()
        assert body_oauth == {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "HTTP 401 Unauthorized",
            "reason": "Acme Cloud needs you to sign in again.",
            "fix": "Open Tools and press Sign in with Acme Cloud.",
            "sign_in": sign_in_payload,
        }

        # When reload_pack omits sign_in, ?detail=1 omits sign_in while preserving reason and fix.
        resp_plain = client.post("/mcp/servers/plain-fail/reload?detail=1", json={}, headers=_auth_headers())
        assert resp_plain.status_code == 200
        body_plain = resp_plain.json()
        assert body_plain == {
            "ok": False,
            "tools_loaded": 0,
            "last_error": "Connection refused",
            "reason": "The extension server did not answer.",
            "fix": "Start the extension server and retry.",
        }
        assert "sign_in" not in body_plain

        # Path B: Verify the fallback route registration inside daemon/routes/agents_mcp.py
        # (register_reload=None) matches daemon/routes/agents.py for both default and ?detail=1.
        from iron_jarvis.daemon.routes import agents_mcp as agents_mcp_routes

        standalone_fallback = FastAPI()
        agents_mcp_routes.register(standalone_fallback, d, register_reload=None)
        fallback_client = TestClient(standalone_fallback)
        fb_compat = fallback_client.post("/mcp/servers/acme-oauth/reload", json={})
        assert fb_compat.status_code == 200
        assert fb_compat.json() == resp_compat.json()
        fb_resp = fallback_client.post("/mcp/servers/acme-oauth/reload?detail=1", json={})
        assert fb_resp.status_code == 200
        assert fb_resp.json() == body_oauth

        # Path C: Verify direct daemon/routes/agents.py:_register_reload_mcp_route registration.
        standalone_agents = FastAPI()
        agents_routes._register_reload_mcp_route(standalone_agents, d)
        agents_client = TestClient(standalone_agents)
        ag_compat = agents_client.post("/mcp/servers/acme-oauth/reload", json={})
        assert ag_compat.status_code == 200
        assert ag_compat.json() == resp_compat.json()
        ag_resp = agents_client.post("/mcp/servers/acme-oauth/reload?detail=1", json={})
        assert ag_resp.status_code == 200
        assert ag_resp.json() == body_oauth

        # Path D: Drive cli_ext.mcp_reload -> cli_ext._request -> DaemonClient._call
        # against the live FastAPI route via TestClient, verifying real query-string
        # serialization (?detail=1) through the actual FastAPI route parser.
        from iron_jarvis.daemon.client import DaemonClient

        seen_paths: list[str] = []

        def _bridge_call(
            _self: DaemonClient,
            method: str,
            path: str,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            seen_paths.append(path)
            r = client.request(method, path, headers=_auth_headers())
            assert r.status_code == 200, r.text
            return r.json()

        monkeypatch.setattr(DaemonClient, "_call", _bridge_call)
        runner = CliRunner()

        # Human output surfaces sign_in company, reason, fix, and error cleanly with exit code 1.
        cli_human = runner.invoke(cli_ext.mcp_app, ["reload", "acme-oauth"])
        assert cli_human.exit_code == 1
        assert seen_paths[-1] == "/mcp/servers/acme-oauth/reload?detail=1"
        out_text = cli_human.output
        assert "Sign-in needed: sign in with Acme Cloud" in out_text
        assert "Reason: Acme Cloud needs you to sign in again." in out_text
        assert "Fix: Open Tools and press Sign in with Acme Cloud." in out_text
        assert "Error: HTTP 401 Unauthorized" in out_text

        # JSON output forwards reason, fix, and sign_in verbatim.
        cli_json = runner.invoke(cli_ext.mcp_app, ["reload", "acme-oauth", "--json"])
        assert cli_json.exit_code == 1
        assert seen_paths[-1] == "/mcp/servers/acme-oauth/reload?detail=1"
        parsed_json = json.loads(cli_json.output)
        assert parsed_json == body_oauth

        # Path E: Cross-check PluginsList.tsx requests ?detail=1 and reads reason and last_error on reload.
        ui_src = _read_lf(DASHBOARD_DIR / "components" / "plugins" / "PluginsList.tsx")
        assert "`/mcp/servers/${encodeURIComponent(row.id)}/reload?detail=1`" in ui_src
        assert "reason?: string" in ui_src
        assert "res.reason || res.last_error" in ui_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 3. C3-B10: Slack vaulted webhook_url_secret end-to-end
# =========================================================================== #
def test_c3_b10_wire_slack_vaulted_webhook_url_secret_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    home = tmp_path / "home"
    app = create_app(str(home))
    platform = app.state.platform
    client = TestClient(app)

    # Example-domain placeholder URL (never shaped like a real credential).
    webhook_url = "https://hooks.example.test/incoming/unit-c3-b10-channel"

    try:
        # 1. Schema advertised by daemon/app.py marks Slack webhook_url as secret=True.
        types_resp = client.get("/comm/channel-types", headers=_auth_headers())
        assert types_resp.status_code == 200
        slack_type = next(t for t in types_resp.json()["types"] if t["type"] == "slack")
        webhook_field = next(f for f in slack_type["fields"] if f["key"] == "webhook_url")
        assert webhook_field["secret"] is True

        # 2. Save Slack channel through POST /comm/channels.
        add_resp = client.post(
            "/comm/channels",
            json={
                "name": "team-alerts",
                "type": "slack",
                "config": {"webhook_url": webhook_url, "new_destination": True},
            },
            headers=_auth_headers(),
        )
        assert add_resp.status_code == 200, add_resp.text
        assert add_resp.json()["added"] is True

        # 3. Verify vault reference in config, zero plaintext in config.toml, secret in Vault.
        stored_spec = platform.config.comm["channels"]["team-alerts"]
        secret_ref = stored_spec.get("webhook_url_secret")
        assert secret_ref == "channel_team-alerts_webhook_url"
        assert "webhook_url" not in stored_spec
        assert platform.secrets.get(secret_ref) == webhook_url

        config_toml = Path(platform.config.home) / "config.toml"
        assert config_toml.is_file()
        toml_text = _read_lf(config_toml)
        assert webhook_url not in toml_text, "Plaintext Slack webhook URL leaked into config.toml"
        assert secret_ref in toml_text

        # 4. GET /comm/channels reports webhook_url in saved_fields without leaking its value.
        list_resp = client.get("/comm/channels", headers=_auth_headers())
        assert list_resp.status_code == 200
        row = next(c for c in list_resp.json()["channels"] if c["name"] == "team-alerts")
        assert "webhook_url" in row["saved_fields"]
        assert "webhook_url" not in row["values"]
        assert webhook_url not in json.dumps(row)

        # 5. Live SlackChannel resolves webhook_url_secret from Vault and POSTs to it.
        live_channel = platform.notifier.get("team-alerts")
        assert live_channel is not None
        posted: list[tuple[str, dict[str, Any], dict[str, str] | None]] = []

        def _capture_post(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
            posted.append((url, payload, headers))
            return {"ok": True}

        monkeypatch.setattr(live_channel, "_post", _capture_post)
        res = live_channel.send("Cycle 3 wire test")
        assert res["ok"] is True
        assert posted == [(webhook_url, {"text": "Cycle 3 wire test"}, None)]

        # 6. Blank-box edit keeps the vaulted secret intact without writing plaintext.
        edit_resp = client.post(
            "/comm/channels",
            json={
                "name": "team-alerts",
                "type": "slack",
                "config": {"webhook_url": "", "channel": "#ops"},
            },
            headers=_auth_headers(),
        )
        assert edit_resp.status_code == 200, edit_resp.text
        assert platform.config.comm["channels"]["team-alerts"]["webhook_url_secret"] == secret_ref
        assert platform.secrets.get(secret_ref) == webhook_url
        assert webhook_url not in _read_lf(config_toml)

        # 7. If the vault secret disappears, SlackChannel.send fails clearly (no silent crash).
        platform.secrets.delete(secret_ref)
        live_after_edit = platform.notifier.get("team-alerts")
        assert live_after_edit is not None
        monkeypatch.setattr(live_after_edit, "_post", _capture_post)
        fail_res = live_after_edit.send("Should fail without vault secret")
        assert fail_res["ok"] is False
        assert "vault" in str(fail_res.get("error") or fail_res.get("detail") or "").lower()
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 4. C3-D4: POST /plugins/add curated OAuth extension -> needs_sign_in
# =========================================================================== #
def test_c3_d4_wire_curated_oauth_plugin_add_returns_needs_sign_in_matching_plugin_add_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    # Keep MCP network connection offline while letting routes/plugins.py ->
    # kits/door.py -> mcp/pack_door.py run their full real add & persistence flow.
    monkeypatch.setattr(mcp_tools, "mcp_tools", lambda *a, **kw: [])

    try:
        inspect_resp = client.post(
            "/plugins/inspect",
            json={"target": "sentry"},
            headers=_auth_headers(),
        )
        assert inspect_resp.status_code == 200
        insp = inspect_resp.json()
        assert insp["detected_kind"] == "hosted_extension"
        assert insp["supported"] is True
        assert insp["catalog_id"] == "sentry"

        add_resp = client.post(
            "/plugins/add",
            json={"target": "sentry", "approved": True},
            headers=_auth_headers(),
        )
        assert add_resp.status_code == 200, add_resp.text
        added = add_resp.json()
        assert added["added"] is True
        assert added["kind"] == "extension"
        assert added["id"] == "sentry"
        assert added["name"] == "Sentry"
        assert added["needs_sign_in"] is True

        # Confirm the server row was persisted in platform.config.mcp_servers.
        saved = [s for s in (platform.config.mcp_servers or []) if s.get("name") == "sentry"]
        assert len(saved) == 1
        assert saved[0]["transport"] == "http"
        assert saved[0]["url"] == "https://mcp.sentry.dev/mcp"

        # Cross-check PluginAddBox.tsx handles needs_sign_in and links to /tools?server=<id>.
        ui_src = _read_lf(DASHBOARD_DIR / "components" / "plugins" / "PluginAddBox.tsx")
        assert "needs_sign_in?: boolean;" in ui_src
        assert "else if (res?.needs_sign_in)" in ui_src
        assert 'setSignInServerId(res.id ?? "")' in ui_src
        assert "`/tools?server=${encodeURIComponent(signInServerId)}`" in ui_src
        assert 'data-testid="plugin-added-signin-link"' in ui_src
        assert "notifyCustomToolsReloaded();" in ui_src
    finally:
        platform.outbound_webhooks.close()


# =========================================================================== #
# 5. C3-A3 + C3-D2: Outbound webhook canonical bytes + signature <-> UI hint
# =========================================================================== #
def test_c3_a3_d2_wire_outbound_webhook_signs_canonical_bytes_matching_webhooks_panel_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    secret_name = "webhook_c3_outbound_hmac_key"
    secret_val = "unit-outbound-signing-key-c3"
    platform.secrets.set(secret_name, secret_val, kind="token")

    captured: list[dict[str, Any]] = []

    class _CaptureHttpClient:
        is_closed = False

        def post(
            self,
            url: str,
            *,
            content: bytes | None = None,
            json: Any = None,  # noqa: A002 — matches httpx.Client.post signature
            headers: dict[str, str] | None = None,
        ) -> Any:
            captured.append(
                {
                    "url": url,
                    "content": content,
                    "json": json,
                    "headers": dict(headers or {}),
                }
            )
            return SimpleNamespace(status_code=200)

        def close(self) -> None:
            self.is_closed = True

    # Inject the transport capture beneath platform.py's real _outbound_webhook_post closure.
    platform.outbound_webhooks._owned_http = _CaptureHttpClient()

    try:
        # Use a public IP literal so SSRF validation succeeds offline with zero DNS lookup.
        target_url = "https://93.184.216.34/hooks/c3-out"
        reg = client.post(
            "/webhooks",
            json={
                "slug": "c3-out-signed",
                "direction": "outbound",
                "target_url": target_url,
                "event_types": ["session.completed"],
                "secret_name": secret_name,
            },
            headers=_auth_headers(),
        )
        assert reg.status_code == 200, reg.text

        # Case A: Trigger via POST /webhooks/{slug}/test.
        test_resp = client.post("/webhooks/c3-out-signed/test", json={}, headers=_auth_headers())
        assert test_resp.status_code == 200, test_resp.text
        test_body = test_resp.json()
        assert test_body["ok"] is True
        assert test_body["direction"] == "outbound"
        assert test_body["signed"] is True
        assert test_body["status_code"] == 200
        assert len(captured) == 1

        req_a = captured[0]
        assert req_a["url"] == target_url
        assert req_a["json"] is None, "_outbound_webhook_post must send raw canonical content bytes, not json=payload"
        raw_bytes_a = req_a["content"]
        assert isinstance(raw_bytes_a, bytes)
        parsed_a = json.loads(raw_bytes_a.decode("utf-8"))
        assert raw_bytes_a == canonical_bytes(parsed_a)

        headers_a = req_a["headers"]
        lower_keys_a = {k.lower() for k in headers_a}
        assert headers_a.get("Content-Type") == "application/json"
        assert "X-IronJarvis-Signature" in headers_a
        assert "x-ironjarvis-timestamp" not in lower_keys_a
        sig_a = headers_a["X-IronJarvis-Signature"]
        assert sig_a == sign(raw_bytes_a, secret_val)
        assert verify(raw_bytes_a, secret_val, sig_a) is True

        # Falsifiability check: standard Python/httpx spaced JSON encoding MUST NOT verify
        # against the canonical signature — proving raw canonical_bytes wiring is essential.
        spaced_bytes = json.dumps(parsed_a, sort_keys=True).encode("utf-8")
        assert spaced_bytes != raw_bytes_a
        assert verify(spaced_bytes, secret_val, sig_a) is False

        # Case B: Trigger via OutboundWebhooks.on_event with unsorted nested keys.
        evt = Event(
            type="session.completed",
            payload={"z_field": 2, "a_field": {"y": "hello", "b": [3, 1]}},
        )
        deliveries = platform.outbound_webhooks.on_event(evt)
        assert len(deliveries) == 1
        assert deliveries[0]["ok"] is True
        assert deliveries[0]["signed"] is True
        assert len(captured) == 2

        req_b = captured[1]
        raw_bytes_b = req_b["content"]
        assert isinstance(raw_bytes_b, bytes)
        assert raw_bytes_b == canonical_bytes(evt.to_dict())
        headers_b = req_b["headers"]
        assert "x-ironjarvis-timestamp" not in {k.lower() for k in headers_b}
        assert verify(raw_bytes_b, secret_val, headers_b["X-IronJarvis-Signature"]) is True

        # Cross-check WebhooksPanel.tsx outbound signing hint matches the actual wire contract:
        # body-only X-IronJarvis-Signature (canonical JSON HMAC-SHA256) with no X-IronJarvis-Timestamp.
        panel_src = _read_lf(DASHBOARD_DIR / "components" / "reflex" / "WebhooksPanel.tsx")
        hint_match = re.search(
            r'data-testid="webhooks-signing-hint"[\s\S]*?direction === "inbound" \? \(([\s\S]*?)\) : \(([\s\S]*?)\)',
            panel_src,
        )
        assert hint_match is not None, "Could not locate inbound/outbound webhooks-signing-hint block"
        inbound_hint, outbound_hint = hint_match.group(1), hint_match.group(2)
        assert "X-IronJarvis-Signature" in inbound_hint
        assert "X-IronJarvis-Timestamp" in inbound_hint
        assert "X-IronJarvis-Signature" in outbound_hint
        assert "canonical JSON" in outbound_hint
        assert "X-IronJarvis-Timestamp" not in outbound_hint
    finally:
        platform.outbound_webhooks.close()
