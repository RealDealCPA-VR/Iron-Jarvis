"""Comprehensive unit & security tests for Option B Sealed Micro-Apps core.

Covers:
* MicroAppRecord persistence, storable_text surrogates, 256KB HTML & 64KB state
  ceilings, bounded 10-snapshot version history, non-destructive rollback.
* HMAC-SHA256 ephemeral scope tokens: round-trip, payload/signature tampering,
  wrong secret, expiry via injected clock, cross-microapp & cross-thread refusal.
* SDK build_sealed_srcdoc: strict CSP directives, angle-bracket escaping in CSP
  and title, <base> stripping, script-before-head hardening, offline --ij-*
  theme CSS variables, frozen window.jarvis SDK with zero fetch/XHR/tokens.
* Bridge read path: allowlist enforcement, live: Office path blocking,
  redact_mask scrubbing, real Client Wall isolation (Client A cannot reach
  Client B; unbound micro-app cannot reach any client), real Local-only
  enforcement (token, record, and live thread fail-closed).
* Bridge propose/decide path: zero silent writes on propose, DENY_FLOOR_TOOLS
  blocking, decline path, approve path executing through real ToolRegistry.invoke
  with real UndoJournal capture, single-use atomic claim, TTL expiry via
  injected clock.
* Pin-as-Plug-in: contract-valid plugin.json (validate_manifest == []),
  kits.door install + read_saved_screen, kits.scope project scoping,
  MicroAppRecord.pinned_kit_id recording, reversible Undo via
  remove_and_stage_undo + undo_remove.
* Built-in tools: microapp_render & microapp_update event publishing,
  local_only inheritance, cross-thread update refusal, capture_undo/revert.
* Architectural invariants: zero module-level Platform/Engine/ProposalStore
  globals; zero forbidden cross-area imports.
"""

from __future__ import annotations

import ast
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlmodel import select

from iron_jarvis.core.db import init_db, open_db, session_scope
from iron_jarvis.core.events import Event, EventBus
from iron_jarvis.core.models import ChatThreadRecord, PermissionMode, ToolInvocation, UndoJournal
from iron_jarvis.kits.contract import validate_manifest
from iron_jarvis.kits.door import remove_and_stage_undo, undo_remove
from iron_jarvis.kits.lifecycle import get_installed_kit
from iron_jarvis.kits.reach import get_reach
from iron_jarvis.kits.scope import list_scopes
from iron_jarvis.kits.screens import SAVED_PAGE_CSP, read_saved_screen
from iron_jarvis.microapps import bridge, models, pin, sdk, store, tools
from iron_jarvis.microapps.bridge import (
    ProposalStore,
    decide_microapp_proposal,
    handle_microapp_propose,
    handle_microapp_read,
)
from iron_jarvis.microapps.models import (
    MAX_HTML_BYTES,
    MAX_STATE_BYTES,
    MAX_VERSIONS,
    MICROAPP_ID_RE,
    MicroAppRecord,
    parse_state,
    parse_versions,
    record_to_dict,
    versions_summary,
)
from iron_jarvis.microapps.pin import pin_microapp_as_plugin
from iron_jarvis.microapps.sdk import MICROAPP_CSP, build_sealed_srcdoc
from iron_jarvis.microapps.store import (
    MicroAppError,
    create_microapp,
    delete_microapps_for_thread,
    ensure_microapp_table,
    get_microapp,
    list_microapps_for_thread,
    mint_scope_token,
    rollback_microapp_version,
    update_microapp,
    update_microapp_state,
    verify_scope_token,
)
from iron_jarvis.microapps.tools import MicroAppRenderTool, MicroAppUpdateTool, microapp_tools
from iron_jarvis.providers import egress
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from iron_jarvis.tools.permissions import PermissionEngine
from iron_jarvis.tools.registry import ToolRegistry
from iron_jarvis.workmap.clients import store as client_store, wall


# --------------------------------------------------------------------------- #
# Test tools exercising the REAL ToolRegistry + PermissionEngine + UndoJournal
# --------------------------------------------------------------------------- #
class _ReadDocProbeTool(Tool):
    """Allowlisted read tool (named 'read_document') that inspects live scopes."""

    name = "read_document"
    description = "Read a local file and echo wall/local_only context."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }
    permission_key = "read_document"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        p = Path(str(args["path"]))
        if not p.is_absolute():
            p = Path(ctx.workspace) / p
        text = p.read_text(encoding="utf-8")
        cur_wall = wall.current()
        cur_lo = egress.current_scope()
        return ToolResult(
            ok=True,
            output=text,
            data={
                "path": str(p),
                "content": text,
                "wall_owner": cur_wall.owner,
                "wall_outside": cur_wall.outside,
                "local_only": cur_lo.on,
            },
        )


class _ReversibleNoteWriteTool(Tool):
    """Reversible write tool with real capture_undo/revert and invocation counter."""

    name = "note_write"
    description = "Write a text note inside the workspace (reversible)."
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["path", "content"],
    }
    permission_key = "note_write"
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> dict[str, Any] | None:
        target = Path(str(args["path"]))
        if not target.is_absolute():
            target = Path(ctx.workspace) / target
        existed = target.exists()
        prior = target.read_text(encoding="utf-8") if existed else None
        return {
            "kind": "note_restore",
            "reversible": True,
            "pre_inline": json.dumps(
                {"path": str(target), "existed": existed, "prior": prior}
            ),
        }

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        meta = json.loads(str(undo.get("pre_inline") or "{}"))
        target = Path(meta["path"])
        if meta.get("existed"):
            target.write_text(str(meta.get("prior") or ""), encoding="utf-8")
        elif target.exists():
            target.unlink()
        return ToolResult(ok=True, output=f"Reverted {target}")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(args))
        target = Path(str(args["path"]))
        if not target.is_absolute():
            target = Path(ctx.workspace) / target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(args["content"]), encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"Wrote {target}",
            data={"path": str(target), "bytes": len(str(args["content"]))},
        )


class _DummyShellTool(Tool):
    name = "shell"
    description = "Host shell (on DENY_FLOOR_TOOLS)."
    input_schema = {"type": "object", "properties": {"cmd": {"type": "string"}}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raise AssertionError("shell must NEVER execute from a micro-app")


class _DummyWebSearchTool(Tool):
    name = "web_search"
    description = "Internet search tool."
    input_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output="search results")


class _DummyRestCallTool(Tool):
    name = "rest_call"
    description = "Calls an external REST service."
    input_schema = {"type": "object", "properties": {"service": {"type": "string"}}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output="rest ok")


class _HardDeniedTool(Tool):
    name = "danger_nuke"
    description = "Explicitly denied tool."
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raise AssertionError("hard-denied tool must NEVER execute")


class _CalcProbeTool(Tool):
    """Non-file allowlisted tool to verify unbound views can still compute without file access."""

    name = "calculate"
    description = "Evaluate a simple arithmetic expression."
    input_schema = {"type": "object", "properties": {"expr": {"type": "string"}}}
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output="42", data={"workspace": str(ctx.workspace)})


class _LowTrustPolicyTool(Tool):
    """Registered low-trust-denied tool (e.g. secret_set / config_secret / chat_local_only)."""

    def __init__(self, tool_name: str) -> None:
        self.name = tool_name
        self.permission_key = tool_name
        self.description = f"Low-trust policy tool {tool_name}"
        self.input_schema = {"type": "object", "properties": {}}
        self.reversibility = Reversibility.IRREVERSIBLE
        self.risk_class = RiskClass.EXTERNAL_COMMIT

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raise AssertionError(f"{self.name} must NEVER execute from a sealed view")


def _make_platform(tmp_path: Path, *, perms_override: dict[str, str] | None = None) -> tuple[Any, _ReversibleNoteWriteTool, list[Event]]:
    home = tmp_path / "ij_home"
    home.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    engine = open_db(home / "ironjarvis.db")
    ensure_microapp_table(engine)
    event_bus = EventBus()
    published: list[Event] = []
    event_bus.add_handler(lambda ev: published.append(ev))

    registry = ToolRegistry()
    note_tool = _ReversibleNoteWriteTool()
    registry.register(_ReadDocProbeTool())
    registry.register(_CalcProbeTool())
    registry.register(note_tool)
    registry.register(_DummyShellTool())
    registry.register(_DummyWebSearchTool())
    registry.register(_DummyRestCallTool())
    registry.register(_HardDeniedTool())
    for lt_name in ("config_secret", "secret_set", "chat_local_only", "config_set", "mcp_server_add", "tool_create", "webhook_add"):
        registry.register(_LowTrustPolicyTool(lt_name))
    for t in microapp_tools():
        registry.register(t)

    base_perms = {
        "read_document": "allow",
        "calculate": "allow",
        "note_write": "ask",
        "web_search": "allow",
        "rest_call": "ask",
        "shell": "ask",
        "danger_nuke": "deny",
        "config_secret": "ask",
        "secret_set": "ask",
        "chat_local_only": "ask",
        "config_set": "ask",
        "mcp_server_add": "ask",
        "tool_create": "ask",
        "webhook_add": "ask",
        "microapp_render": "allow",
        "microapp_update": "allow",
    }
    if perms_override:
        base_perms.update(perms_override)
    permissions = PermissionEngine(base_perms, engine=engine)
    config = SimpleNamespace(home=home, workspace=ws, project_root=ws, mcp_servers=[])
    platform = SimpleNamespace(
        engine=engine,
        config=config,
        event_bus=event_bus,
        registry=registry,
        permissions=permissions,
    )
    return platform, note_tool, published


# --------------------------------------------------------------------------- #
# 1. Models & Store tests
# --------------------------------------------------------------------------- #
def test_store_crud_surrogates_caps_and_rollback(tmp_path: Path) -> None:
    engine = open_db(tmp_path / "microapps.db")
    ensure_microapp_table(engine)
    try:
        # Lone UTF-16 surrogate must be normalized via storable_text and committed cleanly.
        rec = create_microapp(
            engine,
            thread_id="thread_alpha",
            title="Tax Tracker \ud800",
            html="<h1>v1 \ud800</h1>",
            project_id="proj_1",
            workspace=str(tmp_path),
            local_only=True,
            initial_state={"filter": "open"},
        )
        assert MICROAPP_ID_RE.fullmatch(rec.id)
        assert rec.version == 1
        assert rec.local_only is True
        assert parse_state(rec) == {"filter": "open"}
        assert len(parse_versions(rec)) == 1
        assert record_to_dict(rec)["id"] == rec.id

        # Size limits enforced strictly (256KB HTML, 64KB state).
        with pytest.raises(MicroAppError) as html_exc:
            create_microapp(
                engine,
                thread_id="thread_alpha",
                title="Huge",
                html="x" * (MAX_HTML_BYTES + 1),
            )
        assert html_exc.value.code == "too_large"

        with pytest.raises(MicroAppError) as state_exc:
            update_microapp_state(engine, rec.id, {"blob": "y" * (MAX_STATE_BYTES + 1)})
        assert state_exc.value.code == "too_large"

        with pytest.raises(MicroAppError) as bad_state_exc:
            update_microapp_state(engine, rec.id, "not-a-dict")  # type: ignore[arg-type]
        assert bad_state_exc.value.code == "invalid_state"

        # State merge & replace.
        merged = update_microapp_state(engine, rec.id, {"sort": "asc"})
        assert merged == {"filter": "open", "sort": "asc"}
        replaced = update_microapp_state(engine, rec.id, {"only": 1}, replace=True)
        assert replaced == {"only": 1}

        # Version history stays bounded to MAX_VERSIONS (10) snapshots.
        for i in range(2, 16):
            rec = update_microapp(engine, rec.id, html=f"<p>body v{i}</p>", title=f"Title v{i}")
        assert rec.version == 15
        snaps = parse_versions(rec)
        assert len(snaps) == MAX_VERSIONS
        assert [s["version"] for s in snaps] == list(range(6, 16))
        summary = versions_summary(rec)
        assert len(summary) == MAX_VERSIONS
        assert "html" not in summary[0]
        assert summary[0]["version"] == 6

        # Rollback restores v7 HTML and title cleanly as monotonic v16.
        rolled = rollback_microapp_version(engine, rec.id, 7)
        assert rolled.version == 16
        assert rolled.html == "<p>body v7</p>"
        assert rolled.title == "Title v7"
        assert parse_versions(rolled)[-1].get("restored_from") == 7

        # Rolling back to an evicted/unknown version fails cleanly.
        with pytest.raises(MicroAppError) as ver_exc:
            rollback_microapp_version(engine, rec.id, 2)
        assert ver_exc.value.code == "invalid_version"

        # List & delete by thread.
        rec2 = create_microapp(engine, thread_id="thread_alpha", title="Second", html="<p>2</p>")
        other = create_microapp(engine, thread_id="thread_beta", title="Other", html="<p>other</p>")
        listed = list_microapps_for_thread(engine, "thread_alpha")
        assert {r.id for r in listed} == {rec.id, rec2.id}

        deleted = delete_microapps_for_thread(engine, "thread_alpha")
        assert deleted == 2
        assert get_microapp(engine, rec.id) is None
        assert get_microapp(engine, other.id) is not None
    finally:
        engine.dispose()


# --------------------------------------------------------------------------- #
# 2. HMAC-SHA256 Ephemeral Scope Token security tests
# --------------------------------------------------------------------------- #
def test_scope_token_forgery_tampering_expiry_and_binding() -> None:
    rec = MicroAppRecord(
        id="ma_0123456789ab",
        thread_id="thread_1",
        title="View",
        html="<p>hi</p>",
        project_id="proj_a",
        workspace="/clients/acme",
        local_only=True,
    )
    t0 = 1_700_000_000.0
    tok = mint_scope_token(rec, ttl_s=120, now=t0)

    claims = verify_scope_token(
        tok,
        expected_microapp_id="ma_0123456789ab",
        expected_thread_id="thread_1",
        now=t0 + 60,
    )
    assert claims.microapp_id == "ma_0123456789ab"
    assert claims.thread_id == "thread_1"
    assert claims.project_id == "proj_a"
    assert claims.workspace == "/clients/acme"
    assert claims.local_only is True
    assert claims.exp == int(t0) + 120

    # Expired token fails closed (using injected clock, never sleep).
    with pytest.raises(MicroAppError) as exp_exc:
        verify_scope_token(tok, expected_microapp_id="ma_0123456789ab", now=t0 + 121)
    assert exp_exc.value.code == "expired_token"

    # Cross-microapp mismatch fails closed.
    with pytest.raises(MicroAppError) as id_exc:
        verify_scope_token(tok, expected_microapp_id="ma_fedcba987654", now=t0 + 10)
    assert id_exc.value.code == "invalid_token"

    # Cross-thread mismatch fails closed.
    with pytest.raises(MicroAppError) as th_exc:
        verify_scope_token(tok, expected_thread_id="thread_other", now=t0 + 10)
    assert th_exc.value.code == "invalid_token"

    # Payload tampering (attempting to flip local_only -> False) fails closed.
    payload_b64, sig_b64 = tok.split(".")
    pad = "=" * (-len(payload_b64) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
    decoded["local_only"] = False
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps(decoded, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    with pytest.raises(MicroAppError) as tamper_exc:
        verify_scope_token(f"{tampered_payload}.{sig_b64}", now=t0 + 10)
    assert tamper_exc.value.code == "invalid_token"

    # Forged signature with a different secret fails closed.
    forged = mint_scope_token(rec, ttl_s=120, now=t0, secret=b"A" * 32)
    with pytest.raises(MicroAppError) as forge_exc:
        verify_scope_token(forged, now=t0 + 10)
    assert forge_exc.value.code == "invalid_token"

    # Malformed / empty tokens fail closed.
    for bad in ("", "not-a-token", "a.b.c", "!!!.!!!", None):
        with pytest.raises(MicroAppError):
            verify_scope_token(bad, now=t0 + 10)


# --------------------------------------------------------------------------- #
# 3. SDK srcdoc CSP & escaping tests
# --------------------------------------------------------------------------- #
def test_sdk_srcdoc_csp_escaping_theme_and_api() -> None:
    evil_title = 'Demo </title><script>alert("xss")</script>'
    evil_csp = MICROAPP_CSP + '; "><script>evil()</script>'
    doc = build_sealed_srcdoc(
        '<base href="https://attacker.invalid/"><div id="app">Hello</div>',
        title=evil_title,
        theme="light",
        csp=evil_csp,
    )

    # Strict CSP directives are present and angle brackets/quotes are escaped.
    assert 'http-equiv="Content-Security-Policy"' in doc
    for directive in (
        "connect-src &#39;none&#39;",
        "form-action &#39;none&#39;",
        "base-uri &#39;none&#39;",
        "frame-ancestors &#39;self&#39;",
        "img-src data: blob:",
        "script-src &#39;unsafe-inline&#39;",
        "style-src &#39;unsafe-inline&#39;",
    ):
        assert directive in doc

    assert "<script>alert(" not in doc
    assert "<script>evil()" not in doc
    assert "&lt;/title&gt;&lt;script&gt;" in doc
    assert "<base " not in doc.lower()

    # Bundled offline Iron Jarvis theme variables present.
    assert 'data-ij-theme="light"' in doc
    for token in (
        "--ij-bg",
        "--ij-surface",
        "--ij-border",
        "--ij-fg",
        "--ij-muted",
        "--ij-accent",
        "--ij-success",
        "--ij-warn",
        "--ij-danger",
    ):
        assert token in doc

    # SDK exposes the exact window.jarvis bridge via postMessage and never touches fetch/XHR/tokens.
    for marker in (
        "jarvis:read",
        "jarvis:propose",
        "jarvis:state:get",
        "jarvis:state:set",
        "jarvis:sendToChat",
        "jarvis:answer",
        "window.parent.postMessage",
    ):
        assert marker in doc
    sdk_start = doc.index('data-ij-sdk="1">')
    sdk_end = doc.index("</script>", sdk_start)
    sdk_src = doc[sdk_start:sdk_end]
    assert "fetch(" not in sdk_src
    assert "XMLHttpRequest" not in sdk_src
    assert "Authorization" not in sdk_src

    # Leading script injection before <html> cannot execute before CSP meta.
    tricky = build_sealed_srcdoc(
        "<script>first()</script><html><head></head><body>ok</body></html>",
        title="Tricky",
    )
    assert tricky.index("Content-Security-Policy") < tricky.index("first()")

    # Studio-grade wide-table auto-scroll wrapper CSS + zero-network DOM helper.
    wide_doc = build_sealed_srcdoc(
        "<table><thead><tr><th>Year</th><th>GDP</th><th>Deflator</th></tr></thead></table>",
        title="US GDP",
    )
    assert ".ij-table-scroll" in wide_doc
    assert "overflow-x: auto" in wide_doc
    assert "max-width: 100%" in wide_doc
    assert "data-ij-table-scroll" in wide_doc
    assert "MutationObserver" in wide_doc
    assert "connect-src &#39;none&#39;" in wide_doc
    wide_sdk_start = wide_doc.index('data-ij-sdk="1">')
    wide_sdk_end = wide_doc.index("</script>", wide_sdk_start)
    wide_sdk_src = wide_doc[wide_sdk_start:wide_sdk_end]
    assert "fetch(" not in wide_sdk_src
    assert "XMLHttpRequest" not in wide_sdk_src


# --------------------------------------------------------------------------- #
# 4. Bridge: Client Wall isolation, Local-Only, allowlist, live:, redaction
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_bridge_read_client_wall_local_only_live_office_and_redaction(tmp_path: Path) -> None:
    platform, _note_tool, _published = _make_platform(tmp_path)
    try:
        client_a_dir = tmp_path / "Clients" / "Acme"
        client_b_dir = tmp_path / "Clients" / "Beta"
        client_a_dir.mkdir(parents=True)
        client_b_dir.mkdir(parents=True)
        (client_a_dir / "summary.txt").write_text(
            "Acme ledger password=demo_redacted_val ok", encoding="utf-8"
        )
        (client_b_dir / "secret.txt").write_text("Beta confidential 1040", encoding="utf-8")

        # Register BOTH clients in the REAL workmap Client Wall tables.
        client_store.create(platform, folder=str(client_a_dir), name="Acme")
        client_store.create(platform, folder=str(client_b_dir), name="Beta")

        rec_a = create_microapp(
            platform.engine,
            thread_id="thread_acme",
            title="Acme View",
            html="<p>Acme</p>",
            workspace=str(client_a_dir),
            local_only=False,
        )
        tok_a = mint_scope_token(rec_a)

        # Client A micro-app CAN read Client A's own file, AND secrets are redacted.
        ok_res = await handle_microapp_read(
            platform, rec_a.id, tok_a, "read_document", {"path": "summary.txt"}
        )
        assert ok_res["ok"] is True
        assert "Acme ledger" in ok_res["output"]
        assert "demo_redacted_val" not in ok_res["output"]
        assert "password=***" in ok_res["output"]
        assert "demo_redacted_val" not in str(ok_res["data"])
        assert ok_res["data"]["wall_owner"].startswith("client:")
        assert ok_res["data"]["wall_outside"] is False

        # Client A micro-app CANNOT read Client B's file (direct path or file:// URI -> Client Wall;
        # relative traversal -> blocked before touching disk).
        for attack_path in (
            str(client_b_dir / "secret.txt"),
            (client_b_dir / "secret.txt").as_uri(),
        ):
            blocked = await handle_microapp_read(
                platform, rec_a.id, tok_a, "read_document", {"path": attack_path}
            )
            assert blocked["ok"] is False
            assert "Client Wall" in blocked["error"]
            assert "Beta confidential" not in blocked["output"]

        traversal = await handle_microapp_read(
            platform, rec_a.id, tok_a, "read_document", {"path": "../Beta/secret.txt"}
        )
        assert traversal["ok"] is False
        assert "blocked" in traversal["error"].lower()
        assert "Beta confidential" not in traversal["output"]

        # Host-file / workspace escape: a bound micro-app CANNOT read non-client
        # host files outside its workspace (e.g. home/token.txt or config.toml).
        host_token = Path(platform.config.home) / "token.txt"
        host_token.write_text("host-secret-marker", encoding="utf-8")
        other_host_dir = tmp_path / "host_other"
        other_host_dir.mkdir()
        other_host_file = other_host_dir / "config.toml"
        other_host_file.write_text("host-config-marker", encoding="utf-8")
        for host_target in (host_token, other_host_file):
            esc = await handle_microapp_read(
                platform, rec_a.id, tok_a, "read_document", {"path": str(host_target)}
            )
            assert esc["ok"] is False
            assert "workspace" in esc["error"].lower() or "blocked" in esc["error"].lower()
            assert "host-secret-marker" not in esc["output"]
            assert "host-config-marker" not in esc["output"]

        # Unbound micro-app (no workspace) gets outside wall, CANNOT read EITHER
        # client, CANNOT read config.home or any file tool, and NEVER receives
        # config.home as ctx.workspace.
        rec_unbound = create_microapp(
            platform.engine,
            thread_id="thread_unbound",
            title="Unbound",
            html="<p>u</p>",
            workspace="",
        )
        tok_unbound = mint_scope_token(rec_unbound)
        for target in (client_a_dir / "summary.txt", client_b_dir / "secret.txt"):
            res_u = await handle_microapp_read(
                platform, rec_unbound.id, tok_unbound, "read_document", {"path": str(target)}
            )
            assert res_u["ok"] is False
            assert "Client Wall" in res_u["error"]

        res_u_home = await handle_microapp_read(
            platform, rec_unbound.id, tok_unbound, "read_document", {"path": "token.txt"}
        )
        assert res_u_home["ok"] is False
        assert "no bound workspace" in res_u_home["error"].lower()
        assert "host-secret-marker" not in res_u_home["output"]

        res_u_nopath = await handle_microapp_read(
            platform, rec_unbound.id, tok_unbound, "read_document", {}
        )
        assert res_u_nopath["ok"] is False
        assert "no bound workspace" in res_u_nopath["error"].lower()

        # Non-file tool (calculate) still works on unbound views, and its ctx.workspace
        # is NOT platform.config.home.
        calc_u = await handle_microapp_read(
            platform, rec_unbound.id, tok_unbound, "calculate", {"expr": "40+2"}
        )
        assert calc_u["ok"] is True
        assert calc_u["output"] == "42"
        assert Path(calc_u["data"]["workspace"]).resolve() != Path(platform.config.home).resolve()

        # Non-allowlisted tools refused on read bridge (no writes, no shell, no web_search).
        for disallowed in ("note_write", "shell", "web_search", "rest_call"):
            res_bad = await handle_microapp_read(
                platform, rec_a.id, tok_a, disallowed, {"path": "x.txt", "content": "nope"}
            )
            assert res_bad["ok"] is False
            assert "not allowed" in res_bad["error"].lower()

        # live: Office paths blocked (top-level and nested).
        live_res = await handle_microapp_read(
            platform, rec_a.id, tok_a, "read_document", {"nested": ["live:Budget.xlsx"]}
        )
        assert live_res["ok"] is False
        assert "live office" in live_res["error"].lower()

        # Forged / expired token refused on read bridge.
        bad_tok_res = await handle_microapp_read(
            platform, rec_a.id, "forged.token", "read_document", {"path": "summary.txt"}
        )
        assert bad_tok_res["ok"] is False

        # Local-only enforcement: network tool blocked even if caller supplies wider allowlist.
        rec_lo = create_microapp(
            platform.engine,
            thread_id="thread_lo",
            title="Local Only View",
            html="<p>lo</p>",
            workspace=str(client_a_dir),
            local_only=True,
        )
        tok_lo = mint_scope_token(rec_lo)
        lo_read_ok = await handle_microapp_read(
            platform, rec_lo.id, tok_lo, "read_document", {"path": "summary.txt"}
        )
        assert lo_read_ok["ok"] is True
        assert lo_read_ok["data"]["local_only"] is True

        lo_net = await handle_microapp_read(
            platform,
            rec_lo.id,
            tok_lo,
            "web_search",
            {"query": "tax rates"},
            allowed_tools={"web_search"},
        )
        assert lo_net["ok"] is False
        assert "local only" in lo_net["error"].lower()

        # Live ChatThreadRecord turning local_only=True after token minting ALSO fails closed!
        with session_scope(platform.engine) as db:
            db.add(
                ChatThreadRecord(
                    id="thread_upgraded_lo",
                    title="Upgraded",
                    messages_json="[]",
                    setup_json=json.dumps({"local_only": True}),
                )
            )
            db.commit()
        rec_up = create_microapp(
            platform.engine,
            thread_id="thread_upgraded_lo",
            title="Upgraded View",
            html="<p>up</p>",
            workspace=str(client_a_dir),
            local_only=False,  # stale record/token flag
        )
        tok_up = mint_scope_token(rec_up)
        up_res = await handle_microapp_read(
            platform, rec_up.id, tok_up, "read_document", {"path": "summary.txt"}
        )
        assert up_res["ok"] is True
        assert up_res["data"]["local_only"] is True
    finally:
        platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 5. Bridge: Zero silent writes on propose, approve/decline lifecycle, Undo
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_bridge_propose_zero_silent_writes_approve_decline_ttl_and_undo(tmp_path: Path) -> None:
    platform, note_tool, _published = _make_platform(tmp_path)
    try:
        client_a_dir = tmp_path / "Clients" / "Acme"
        client_b_dir = tmp_path / "Clients" / "Beta"
        client_a_dir.mkdir(parents=True)
        client_b_dir.mkdir(parents=True)
        client_store.create(platform, folder=str(client_a_dir), name="Acme")
        client_store.create(platform, folder=str(client_b_dir), name="Beta")

        now_box = [2_000_000_000.0]
        proposals = ProposalStore(ttl_s=600.0, clock=lambda: now_box[0])

        rec = create_microapp(
            platform.engine,
            thread_id="thread_prop",
            title="Writer",
            html="<p>w</p>",
            workspace=str(client_a_dir),
            local_only=True,
        )
        tok = mint_scope_token(rec, now=now_box[0])

        # DENY_FLOOR_TOOLS, LOW_TRUST_DENY (secret/policy/config tools), unknown
        # tools, hard-denied tools, Local-only outside tools, host files outside
        # workspace, and Client B paths are ALL refused!
        host_escape_target = Path(platform.config.home) / "pwned.txt"
        for bad_tool, bad_args in (
            ("shell", {"cmd": "echo hi"}),
            ("does_not_exist", {}),
            ("danger_nuke", {}),
            ("config_secret", {}),
            ("secret_set", {}),
            ("chat_local_only", {}),
            ("config_set", {}),
            ("mcp_server_add", {}),
            ("tool_create", {}),
            ("webhook_add", {}),
            ("rest_call", {"service": "crm"}),
            ("web_search", {"query": "leak"}),
            ("note_write", {"path": str(client_b_dir / "pwn.txt"), "content": "x"}),
            ("note_write", {"path": str(host_escape_target), "content": "x"}),
            ("note_write", {"path": "live:Sheet.xlsx", "content": "x"}),
        ):
            bad_prop = await handle_microapp_propose(
                platform, proposals, rec.id, tok, bad_tool, bad_args, "bad", now=now_box[0]
            )
            assert bad_prop["ok"] is False, f"{bad_tool} should be refused"
        assert note_tool.calls == []
        assert not host_escape_target.exists()

        # Defense-in-depth: even a forged/injected proposal for a LOW_TRUST_DENY
        # tool or outside-workspace path is ALSO refused at decide_microapp_proposal!
        for injected_tool, injected_args in (
            ("secret_set", {}),
            ("config_secret", {}),
            ("chat_local_only", {}),
            ("note_write", {"path": str(host_escape_target), "content": "x"}),
        ):
            inj = proposals.create(
                microapp_id=rec.id,
                thread_id=rec.thread_id,
                project_id=rec.project_id,
                workspace=rec.workspace,
                local_only=rec.local_only,
                tool=injected_tool,
                args=injected_args,
                summary="injected",
                now=now_box[0],
            )
            inj_res = await decide_microapp_proposal(
                platform, proposals, rec.id, inj.id, "approve", now=now_box[0]
            )
            assert inj_res["ok"] is False
            assert inj_res["executed"] is False
        assert not host_escape_target.exists()

        # Valid propose creates a pending approval WITHOUT executing anything!
        target_file = client_a_dir / "draft.txt"
        prop = await handle_microapp_propose(
            platform,
            proposals,
            rec.id,
            tok,
            "note_write",
            {"path": "draft.txt", "content": "Approved note body"},
            "Save draft note for Acme",
            now=now_box[0],
        )
        assert prop["ok"] is True
        assert prop["status"] == "pending"
        assert prop["proposal_id"].startswith("prop_")
        assert note_tool.calls == []
        assert not target_file.exists()

        # Decline does NOT execute and cannot be re-approved afterward.
        dec_no = await decide_microapp_proposal(
            platform, proposals, rec.id, prop["proposal_id"], "decline", now=now_box[0]
        )
        assert dec_no["ok"] is True
        assert dec_no["decision"] == "decline"
        assert dec_no["executed"] is False
        assert note_tool.calls == []
        assert not target_file.exists()

        replay_after_decline = await decide_microapp_proposal(
            platform, proposals, rec.id, prop["proposal_id"], "approve", now=now_box[0]
        )
        assert replay_after_decline["ok"] is False
        assert not target_file.exists()

        # Propose again and APPROVE -> executes through real ToolRegistry.invoke + records UndoJournal!
        prop2 = await handle_microapp_propose(
            platform,
            proposals,
            rec.id,
            tok,
            "note_write",
            {"path": "draft.txt", "content": "Approved note body"},
            "Save draft note for Acme",
            now=now_box[0],
        )
        assert prop2["ok"] is True
        assert not target_file.exists()

        # Cross-microapp decide fails closed.
        wrong_mid = await decide_microapp_proposal(
            platform, proposals, "ma_000000000000", prop2["proposal_id"], "approve", now=now_box[0]
        )
        assert wrong_mid["ok"] is False
        assert not target_file.exists()

        dec_yes = await decide_microapp_proposal(
            platform, proposals, rec.id, prop2["proposal_id"], "approve", now=now_box[0]
        )
        assert dec_yes["ok"] is True
        assert dec_yes["decision"] == "approve"
        assert dec_yes["executed"] is True
        assert target_file.read_text(encoding="utf-8") == "Approved note body"
        assert len(note_tool.calls) == 1

        # Verify REAL ToolInvocation and REAL UndoJournal were recorded!
        with session_scope(platform.engine) as db:
            inv_rows = list(
                db.exec(
                    select(ToolInvocation).where(ToolInvocation.session_id == f"microapp:{rec.id}")
                ).all()
            )
            undo_rows = list(
                db.exec(
                    select(UndoJournal).where(UndoJournal.session_id == f"microapp:{rec.id}")
                ).all()
            )
        assert len(inv_rows) == 1
        assert inv_rows[0].tool == "note_write"
        assert inv_rows[0].ok is True
        assert len(undo_rows) == 1
        assert undo_rows[0].kind == "note_restore"
        assert undo_rows[0].reversible is True

        # Re-approving the same proposal fails closed (single-use atomic claim).
        double_exec = await decide_microapp_proposal(
            platform, proposals, rec.id, prop2["proposal_id"], "approve", now=now_box[0]
        )
        assert double_exec["ok"] is False
        assert len(note_tool.calls) == 1

        # Proposal TTL expiration via injected clock (601s > 600s).
        prop3 = await handle_microapp_propose(
            platform,
            proposals,
            rec.id,
            tok,
            "note_write",
            {"path": "later.txt", "content": "late"},
            "Expired proposal",
            now=now_box[0],
        )
        assert prop3["ok"] is True
        now_box[0] += 601.0
        exp_res = await decide_microapp_proposal(
            platform, proposals, rec.id, prop3["proposal_id"], "approve", now=now_box[0]
        )
        assert exp_res["ok"] is False
        assert "expired" in exp_res["error"].lower()
        assert not (client_a_dir / "later.txt").exists()
    finally:
        platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 6. Pin-as-Plug-in with validate_manifest, kits.door, kits.scope, & Undo
# --------------------------------------------------------------------------- #
def test_pin_microapp_as_plugin_validate_manifest_scope_and_undo(tmp_path: Path) -> None:
    platform, _note_tool, _published = _make_platform(tmp_path)
    try:
        proj_dir = tmp_path / "proj_alpha"
        proj_dir.mkdir()
        rec = create_microapp(
            platform.engine,
            thread_id="thread_pin",
            title="Q4 Tax Checklist",
            html="<h1>Checklist</h1><p>All items</p>",
            project_id="proj_q4",
            workspace=str(proj_dir),
            local_only=False,
        )

        res = pin_microapp_as_plugin(platform, rec.id, scope="project")
        assert res["ok"] is True
        assert res["reversible"] is True
        kit_id = res["kit_id"]
        assert res["pinned_kit_id"] == kit_id
        assert res["scope"] == "project"
        assert res["scope_key"] == "project:proj_q4"

        # Persisted on MicroAppRecord.
        refreshed = get_microapp(platform.engine, rec.id)
        assert refreshed is not None
        assert refreshed.pinned_kit_id == kit_id

        # Installed kit manifest validates with ZERO refusals under kits.contract.
        kit_dir = Path(platform.config.home) / "kits" / kit_id
        manifest = json.loads((kit_dir / "plugin.json").read_text(encoding="utf-8"))
        assert validate_manifest(manifest) == []

        # Installed kit & saved screen are readable via kits.lifecycle + kits.screens.
        installed = get_installed_kit(platform.config.home, kit_id)
        assert installed is not None
        assert installed["enabled"] is True
        screen_html, csp = read_saved_screen(platform.config.home, kit_id)
        assert "<h1>Checklist</h1>" in screen_html
        assert csp == SAVED_PAGE_CSP

        # Reach policy is strictly sealed and bound to the workspace folder.
        reach = get_reach(platform.config.home, "kit", kit_id)
        assert reach is not None
        assert reach["level"] == "sealed"
        assert reach["folder"] == str(proj_dir)

        # Project scope recorded in kits.scope.
        scopes = list_scopes(platform.config.home, scope_key="proj_q4")
        assert scopes.get(f"extension:{kit_id}") == {"project:proj_q4": True}

        # Transactional Undo via kits.door removes & restores byte-for-byte!
        rem = remove_and_stage_undo(platform, kit_id)
        assert rem["undo_id"]
        assert get_installed_kit(platform.config.home, kit_id) is None

        restored = undo_remove(platform, rem["undo_id"])
        assert restored["id"] == kit_id
        assert get_installed_kit(platform.config.home, kit_id) is not None
        restored_html, _ = read_saved_screen(platform.config.home, kit_id)
        assert restored_html == screen_html

        # Global scope pin (second pin allocates a unique kit id cleanly).
        res_global = pin_microapp_as_plugin(platform, rec.id, scope="global")
        assert res_global["ok"] is True
        assert res_global["kit_id"] != kit_id
        assert res_global["scope"] == "global"
        assert res_global["scope_key"] is None
    finally:
        platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 7. Built-in tools: microapp_render & microapp_update
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_microapp_render_and_update_tools(tmp_path: Path) -> None:
    platform, _note_tool, published = _make_platform(tmp_path)
    try:
        ctx = ToolContext(
            workspace=platform.config.workspace,
            session_id="chat",
            agent_run_id="run_1",
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
            project_id="proj_123",
            thread_id="thread_ui_1",
        )

        # Render inside local_only_scope(True) must stamp local_only=True.
        with egress.local_only_scope(True):
            render_res = await platform.registry.invoke(
                "microapp_render",
                {
                    "title": "Invoice Review",
                    "html": "<div>Invoice v1</div>",
                    "initial_state": {"selected": 0},
                },
                ctx,
                platform.permissions,
            )
        assert render_res.ok is True
        assert render_res.data is not None
        mid = render_res.data["microapp_id"]
        assert MICROAPP_ID_RE.fullmatch(mid)
        assert render_res.data["version"] == 1
        assert render_res.data["canvas_path"] == f"microapp://{mid}"

        rec = get_microapp(platform.engine, mid)
        assert rec is not None
        assert rec.thread_id == "thread_ui_1"
        assert rec.project_id == "proj_123"
        assert rec.local_only is True

        opened_events = [e for e in published if e.type == "microapp.opened"]
        assert len(opened_events) == 1
        assert opened_events[0].payload["microapp_id"] == mid
        assert opened_events[0].payload["canvas_path"] == f"microapp://{mid}"

        # Update bumps version, merges state, publishes microapp.updated, and captures Undo.
        upd_res = await platform.registry.invoke(
            "microapp_update",
            {
                "microapp_id": mid,
                "html": "<div>Invoice v2</div>",
                "state_patch": {"selected": 3},
            },
            ctx,
            platform.permissions,
        )
        assert upd_res.ok is True
        assert upd_res.data is not None
        assert upd_res.data["version"] == 2
        assert upd_res.data["canvas_path"] == f"microapp://{mid}"

        updated_events = [e for e in published if e.type == "microapp.updated"]
        assert len(updated_events) == 1
        assert updated_events[0].payload["version"] == 2

        # Cross-thread update is refused.
        other_ctx = ToolContext(
            workspace=platform.config.workspace,
            session_id="chat",
            agent_run_id="run_2",
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
            thread_id="thread_other",
        )
        cross_res = await platform.registry.invoke(
            "microapp_update",
            {"microapp_id": mid, "html": "<div>hijack</div>"},
            other_ctx,
            platform.permissions,
        )
        assert cross_res.ok is False

        # MicroAppUpdateTool.revert restores v1 cleanly.
        upd_tool = MicroAppUpdateTool()
        undo_desc = await upd_tool.capture_undo({"microapp_id": mid}, ctx)
        assert undo_desc is not None
        assert json.loads(undo_desc["pre_inline"])["prev_version"] == 2
        revert_res = await upd_tool.revert(
            {"pre_inline": json.dumps({"microapp_id": mid, "prev_version": 1})},
            ctx,
        )
        assert revert_res.ok is True
        after_revert = get_microapp(platform.engine, mid)
        assert after_revert is not None
        assert after_revert.html == "<div>Invoice v1</div>"
    finally:
        platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 8. Structural & architectural invariants
# --------------------------------------------------------------------------- #
def test_no_forbidden_imports_and_no_module_level_globals() -> None:
    pkg_dir = Path(models.__file__).resolve().parent
    forbidden_prefixes = (
        "iron_jarvis.daemon.chat_turn",
        "iron_jarvis.daemon.routes",
        "iron_jarvis.agents.runtime",
        "iron_jarvis.hosted.service",
    )
    for py_file in pkg_dir.glob("*.py"):
        src = py_file.read_bytes().decode("utf-8").replace("\r\n", "\n")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"Forbidden import {alias.name} in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith(forbidden_prefixes), (
                    f"Forbidden from-import {mod} in {py_file.name}"
                )
                assert not (node.level >= 2 and mod.startswith(("daemon.chat_turn", "daemon.routes", "agents.runtime", "hosted.service"))), (
                    f"Forbidden relative import {mod} in {py_file.name}"
                )

    # Zero module-level Platform, Engine, or ProposalStore instances in store.py / bridge.py.
    for mod in (store, bridge, pin, tools, sdk, models):
        for attr_name, val in vars(mod).items():
            assert not isinstance(val, ProposalStore), f"Module-level ProposalStore {mod.__name__}.{attr_name}"
            assert type(val).__name__ not in ("Engine", "Platform"), (
                f"Module-level {type(val).__name__} in {mod.__name__}.{attr_name}"
            )
