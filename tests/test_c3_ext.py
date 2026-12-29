"""Cycle 3 Track 3A (feat/c3-ext) falsifiable regression tests covering all 16 items:

1.  C3-A1 (P0): Built-in MCP server enters wall.turn_scope(...) for ALL /mcp
    tools/call requests (code:*, pane:*, app:*, ext:*) — never NO_CLIENT.
2.  C3-A2 (P0): Client Wall & secret redaction on skill_search / skill_load
    over /mcp & turn.outside, plus no Base directory: / workspace project-skill
    discovery for ext:* tokens.
3.  C3-A3 (P0): Outbound webhook POST sends canonical_bytes(payload) with
    Content-Type: application/json so X-IronJarvis-Signature verifies byte-exact.
4.  C3-A4 (P0): Kit bundle install & update reject Windows NTFS junctions and
    POSIX symlinks across screen/skill/workflow/web_service/extension/tool units;
    _safe_kit_dir rejects is_junction() alongside is_symlink().
5.  C3-A5 (P0): CompareDocumentsTool, PdfFormFieldsTool, DocumentVersionsTool,
    and ExcelTraceTool enforce Client Wall directly under turn.owner & turn.outside.
6.  C3-A6 (P1): mcp_tools(..., record=False) always closes client in finally:
    (including 0-tool packs) so test/probe calls never leak processes/threads.
7.  C3-A7 (P1): ironjarvis plugins list reads data["plugins"] and item["on"].
8.  C3-A8 (P1): LegacySseTransport resets on POST 404/410 (retrying once for
    reads/uninitialized, never retrying writes), guards teardown with monotonic
    stream generation ID, extends deadline on progress notifications, and
    preserves MCP_SCOPE contextvars into notifications & server requests.
9.  C3-A9 (P1): kits/versions.py restores kit_dir on exception in apply_update,
    snapshots & restores custom-tools/<kit_id>/, and POST /plugins/{id}/rollback
    calls reload_custom_script_tools().
10. C3-A10 (P1): opencode_config_path() checks existing .jsonc/.json files first
    (defaulting to opencode.json only when none exists) and strip_json_comments()
    handles bare \\r line endings.
11. C3-A11 (P1): webhooks/validate.py:_is_blocked_ip blocks RFC 6598 CGNAT /
    Tailscale / Alibaba IMDS (100.64.0.0/10, 100.100.100.200, ::ffff:100.64.0.1).
12. C3-A12 (P1): kits/door.py:_rollback_side_effects unlinks only newly written
    custom-tools files and preserves pre-existing user custom-tools/<id>/ files.
13. C3-D1 (P1 backend): POST /webhooks/{slug}/test reports ok=False,
    has_secret=False, secret_missing=True, error when Vault secret is missing.
14. C3-A13 (P2): POST /mcpserver/tokens/{id}/rotate accepts clear_expiry=True
    and CLI tokens rotate supports --clear-expiry.
15. C3-A14 (P2): hosted/service.py passes harness=row.harness and surfaces/logs
    connection.skipped; GET /plugins/passthrough-preview & CLI accept harness.
16. C3-A15 (P2): POST /mcp/servers/{name}/reload forwards reason, fix, and
    (when present) sign_in in both agents.py and agents_mcp.py.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV, PaneGrant
from iron_jarvis.core.events import Event, EventType
from iron_jarvis.daemon import cli_ext
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.client import DaemonClient
from iron_jarvis.daemon.routes import agents_mcp
from iron_jarvis.documents import excel_trace, office_tools, versions as doc_versions
from iron_jarvis.hosted import jarvis_tools as JT
from iron_jarvis.hosted import store as hosted_store
from iron_jarvis.kits import door, lifecycle as kit_lifecycle, script_tools, versions as kit_versions
from iron_jarvis.ltm.base import MarkdownDirConnector
from iron_jarvis.mcp import client as mcp_client
from iron_jarvis.mcp import import_config, import_sources
from iron_jarvis.mcp import tools as mcp_tools_mod
from iron_jarvis.mcp.client import PROTOCOL_VERSION as CLIENT_PROTOCOL_VERSION
from iron_jarvis.mcp.interact import InteractionScope, MCP_SCOPE, interaction_scope
from iron_jarvis.mcpserver import apps as mcp_apps
from iron_jarvis.mcpserver import external_tokens
from iron_jarvis.mcpserver.jsonrpc import JsonRpcRequest
from iron_jarvis.mcpserver import server as mcp_server
from iron_jarvis.mcpserver.session import McpSessionRegistry, SESSION_HEADER
from iron_jarvis.skills.loader import save_skill
from iron_jarvis.skills.tools import SkillLoadTool, SkillSearchTool
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.webhooks.security import canonical_bytes, verify as verify_hmac
from iron_jarvis.webhooks.validate import _is_blocked_ip, assert_safe_webhook_url
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap.clients import ClientRoot, TurnWall, Waiting, names as wm_names, store as wm_store, wall as wm_wall

ACCEPT = "application/json, text/event-stream"
INSTALL_TOKEN = "unit-install-token-c3-ext"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _mcp_post(
    client: TestClient,
    method: str,
    *,
    token: str,
    params: dict[str, Any] | None = None,
    session_id: str = "",
    req_id: int = 1,
):
    headers = {"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
    if session_id:
        headers[SESSION_HEADER] = session_id
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
        headers=headers,
    )


def _client_map(tmp_path: Path) -> tuple[wm_store.ClientMap, Path, Path, Path, Path]:
    alpha_dir = tmp_path / "Clients" / "AlphaCo"
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    gamma_dir = tmp_path / "Work" / "GammaInc"
    public_dir = tmp_path / "Projects" / "PublicDocs"
    for d in (alpha_dir, beta_dir, gamma_dir, public_dir):
        d.mkdir(parents=True, exist_ok=True)
    alpha_fk = wm_keys.folder_key(wm_keys.home_folder(str(alpha_dir)))
    beta_fk = wm_keys.folder_key(wm_keys.home_folder(str(beta_dir)))
    gamma_fk = wm_keys.folder_key(wm_keys.home_folder(str(gamma_dir)))
    cmap = wm_store.ClientMap(
        version=1,
        confirmed=(
            ClientRoot("c_alpha", "AlphaCo", alpha_fk, str(alpha_dir)),
            ClientRoot("c_beta", "BetaLLC", beta_fk, str(beta_dir)),
        ),
        waiting=(Waiting("c_gamma", "GammaInc", (gamma_fk,)),),
        names={
            "c_alpha": ("AlphaCo", wm_names.signature("AlphaCo"), ()),
            "c_beta": ("BetaLLC", wm_names.signature("BetaLLC"), ()),
        },
        waiting_names={"c_gamma": ("GammaInc", wm_names.signature("GammaInc"), ())},
    )
    return cmap, alpha_dir, beta_dir, gamma_dir, public_dir


def _make_dir_link(link_path: Path, target_dir: Path) -> str:
    """Create an NTFS junction on Windows (unprivileged) or POSIX symlink elsewhere."""
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"mklink /J failed: {proc.stdout} {proc.stderr}"
        return "junction"
    link_path.symlink_to(target_dir, target_is_directory=True)
    return "symlink"


def _remove_dir_link(link_path: Path) -> None:
    try:
        if os.name == "nt":
            if link_path.exists() or os.path.isjunction(link_path):
                os.rmdir(link_path)
        elif link_path.is_symlink():
            link_path.unlink()
    except OSError:
        pass


def _make_pdf_form(path: Path, *, name_value: str = "", page_text: str = "") -> Path:
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        BooleanObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    w = PdfWriter()
    page = w.add_blank_page(width=612, height=792)
    if page_text:
        content = DecodedStreamObject()
        safe_txt = page_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content.set_data(f"BT /F1 12 Tf 72 740 Td ({safe_txt}) Tj ET".encode("latin-1", "replace"))
        page[NameObject("/Contents")] = w._add_object(content)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {
                        NameObject("/F1"): DictionaryObject(
                            {
                                NameObject("/Type"): NameObject("/Font"),
                                NameObject("/Subtype"): NameObject("/Type1"),
                                NameObject("/BaseFont"): NameObject("/Helvetica"),
                            }
                        )
                    }
                )
            }
        )
    widget = w._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/F"): NumberObject(4),
                NameObject("/DA"): TextStringObject("/Helv 10 Tf 0 g"),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(72), FloatObject(700), FloatObject(400), FloatObject(720)]
                ),
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject("TaxpayerName"),
                NameObject("/V"): TextStringObject(name_value),
                NameObject("/P"): page.indirect_reference,
            }
        )
    )
    page[NameObject("/Annots")] = ArrayObject([widget])
    w._root_object[NameObject("/AcroForm")] = w._add_object(
        DictionaryObject(
            {
                NameObject("/Fields"): ArrayObject([widget]),
                NameObject("/DA"): TextStringObject("/Helv 0 Tf 0 g"),
                NameObject("/NeedAppearances"): BooleanObject(True),
            }
        )
    )
    with open(path, "wb") as fh:
        w.write(fh)
    return path


# =========================================================================== #
# 1. C3-A1 (P0): code:* and pane:* Build panes enforce Client Wall on tools/call
# =========================================================================== #
def test_c3_a1_build_code_and_terminal_panes_enforce_client_wall(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    d = app.state.d

    cmap, alpha_dir, beta_dir, _gamma_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "public-note.md").write_text("# Public Guide\nShared checklist item.\n", encoding="utf-8")
    (vault_dir / "alpha-note.md").write_text("# AlphaCo Engagement\nShared checklist item for AlphaCo.\n", encoding="utf-8")
    (vault_dir / "beta-note.md").write_text("# BetaLLC Payroll\nShared checklist item for BetaLLC.\n", encoding="utf-8")
    (vault_dir / "gamma-note.md").write_text("# GammaInc Proposal\nShared checklist item for GammaInc.\n", encoding="utf-8")
    conn = MarkdownDirConnector(vault_dir)
    conn.name = "vault"
    platform.ltm.register(conn)
    monkeypatch.setattr(
        "iron_jarvis.brain.tools.resolve",
        lambda _plat, _pid: SimpleNamespace(base="vault", profile={"read_only": False}),
    )

    # Unstamped memory rows referencing public, confirmed BetaLLC, and waiting GammaInc.
    platform.memory.write("user", "public-tip", "Shared checklist reminder.")
    platform.memory.write("user", "beta-tip", "Shared checklist for BetaLLC payroll.")
    platform.memory.write("user", "gamma-tip", "Shared checklist for GammaInc intake.")

    sessions = McpSessionRegistry()

    async def _call_as(pane_id: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        grant = PaneGrant(
            pane_id=pane_id,
            capabilities={"memory": True},
            minted_at=datetime.now(timezone.utc),
        )
        init_req = JsonRpcRequest(
            id=1,
            method="initialize",
            params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c3-a1", "version": "1"}},
        )
        init_rep = await mcp_server.dispatch(init_req, d=d, grant=grant, sessions=sessions, session_id="")
        sid = init_rep.session_id
        call_req = JsonRpcRequest(
            id=2,
            method="tools/call",
            params={"name": tool_name, "arguments": args},
        )
        call_rep = await mcp_server.dispatch(call_req, d=d, grant=grant, sessions=sessions, session_id=sid)
        assert call_rep.status_code == 200
        return call_rep.payload["result"]

    # 1) Build > Code pane in a non-client folder (code:sess_pub) -> outside wall blocks BetaLLC & GammaInc!
    pub_row = hosted_store.create(platform.engine, harness="claude-code", folder=str(public_dir), title="Public")
    r_ltm_pub = asyncio.run(_call_as(f"code:{pub_row.id}", "ltm_search", {"query": "checklist", "k": 10, "source": "vault"}))
    assert r_ltm_pub["isError"] is False
    ltm_txt = r_ltm_pub["content"][0]["text"]
    assert "Public Guide" in ltm_txt
    assert "BetaLLC" not in ltm_txt
    assert "GammaInc" not in ltm_txt
    assert "AlphaCo" not in ltm_txt

    r_mem_pub = asyncio.run(_call_as(f"code:{pub_row.id}", "memory_search", {"query": "checklist", "k": 10}))
    assert r_mem_pub["isError"] is False
    mem_txt = r_mem_pub["content"][0]["text"]
    assert "Shared checklist reminder" in mem_txt
    assert "BetaLLC" not in mem_txt
    assert "GammaInc" not in mem_txt

    assert asyncio.run(_call_as(f"code:{pub_row.id}", "brain_read", {"ref": "beta-note.md"}))["isError"] is True
    assert asyncio.run(_call_as(f"code:{pub_row.id}", "brain_read", {"ref": "gamma-note.md"}))["isError"] is True

    # 2) Build terminal pane (pane:term1, no client folder) -> outside wall blocks BetaLLC & GammaInc!
    r_ltm_term = asyncio.run(_call_as("pane:term1", "ltm_search", {"query": "checklist", "k": 10, "source": "vault"}))
    assert "Public Guide" in r_ltm_term["content"][0]["text"]
    assert "BetaLLC" not in r_ltm_term["content"][0]["text"]
    assert "GammaInc" not in r_ltm_term["content"][0]["text"]

    # 3) Build > Code pane explicitly scoped to confirmed AlphaCo folder -> AlphaCo allowed, BetaLLC blocked!
    alpha_row = hosted_store.create(platform.engine, harness="claude-code", folder=str(alpha_dir), title="AlphaWork")
    r_ltm_alpha = asyncio.run(_call_as(f"code:{alpha_row.id}", "ltm_search", {"query": "checklist", "k": 10, "source": "vault"}))
    alpha_txt = r_ltm_alpha["content"][0]["text"]
    assert "AlphaCo" in alpha_txt
    assert "Public Guide" in alpha_txt
    assert "BetaLLC" not in alpha_txt


# =========================================================================== #
# 2. C3-A2 (P0): Client Wall, secret redaction & no base_dir/project discovery on skills
# =========================================================================== #
def test_c3_a2_skill_search_and_skill_load_client_wall_redaction_and_no_local_paths(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    cmap, _alpha_dir, _beta_dir, _gamma_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

    # Dynamically construct a redaction-triggering token value at runtime (no secret-shaped literal in source).
    runtime_bearer = "sk-" + "proj-" + ("AbCd1234EfGh5678" * 3)
    save_skill(
        home / "skills",
        "public-clean",
        "General formatting helper",
        f"Always format cleanly. Auth header example: {runtime_bearer}. Dir: ${{CLAUDE_SKILL_DIR}}",
    )
    save_skill(
        home / "skills",
        "beta-audit",
        "Payroll audit checklist",
        "Run BetaLLC payroll reconciliation steps.",
    )
    save_skill(
        home / "skills",
        "gamma-long",
        "Long general workflow",
        ("neutral step\n" * 420) + "\nFinal sign-off for GammaInc.\n",
    )
    platform.skills.repopulate(home)

    # Seed a workspace project skill inside home/uploads/.claude/skills/proj-only/SKILL.md.
    proj_skill_dir = home / "uploads" / ".claude" / "skills" / "proj-only"
    proj_skill_dir.mkdir(parents=True, exist_ok=True)
    (proj_skill_dir / "SKILL.md").write_text(
        "---\nname: proj-only\ndescription: Local workspace skill\n---\nSecret workspace instructions.\n",
        encoding="utf-8",
    )

    tok = external_tokens.create_external_token(
        home, label="SkillsExt", capabilities=["skills"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c3-a2", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tool_name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    # Client-named skills (even without client: frontmatter) are blocked from BOTH search and load!
    r_search_beta = _call("skill_search", {"query": "BetaLLC payroll"})
    assert r_search_beta["isError"] is False
    assert "beta-audit" not in r_search_beta["content"][0]["text"]
    assert "BetaLLC" not in r_search_beta["content"][0]["text"]

    r_load_beta = _call("skill_load", {"name": "beta-audit"})
    assert r_load_beta["isError"] is True
    assert "unknown skill" in r_load_beta["content"][0]["text"].lower()
    assert "BetaLLC" not in r_load_beta["content"][0]["text"]

    # Waiting client past char 4000 is blocked too!
    r_load_gamma = _call("skill_load", {"name": "gamma-long"})
    assert r_load_gamma["isError"] is True
    assert "GammaInc" not in r_load_gamma["content"][0]["text"]

    # Workspace project-skill discovery is NOT exposed to ext:* tokens!
    r_search_proj = _call("skill_search", {"query": "proj-only"})
    assert "proj-only" not in r_search_proj["content"][0]["text"]
    r_load_proj = _call("skill_load", {"name": "proj-only"})
    assert r_load_proj["isError"] is True

    # Clean public skill loads over /mcp with secrets redacted and NO local filesystem Base directory path!
    r_load_pub = _call("skill_load", {"name": "public-clean"})
    assert r_load_pub["isError"] is False
    pub_txt = r_load_pub["content"][0]["text"]
    assert "Always format cleanly." in pub_txt
    assert "Base directory for this skill:" not in pub_txt
    assert str(home) not in pub_txt
    assert str(home).replace("\\", "/") not in pub_txt
    assert runtime_bearer not in pub_txt

    # Direct tool test under turn.outside confirms SkillSearchTool / SkillLoadTool enforce the wall themselves!
    ctx = ToolContext(
        workspace=home / "uploads",
        session_id="outside-check",
        agent_run_id="",
        config=platform.config,
        event_bus=None,
        engine=platform.engine,
    )
    with wm_wall.turn_scope(TurnWall(ok=True, outside=True, folder_key="")):
        direct_search = asyncio.run(SkillSearchTool(platform.skills).execute({"query": "payroll"}, ctx))
        assert "beta-audit" not in direct_search.output
        direct_load = asyncio.run(SkillLoadTool(platform.skills).execute({"name": "beta-audit"}, ctx))
        assert direct_load.ok is False

    # C3-A2 rev fix 1: skill with client name ONLY in when_to_use (clean name/desc/body)
    # is blocked on outside turn, AlphaCo owner turn, prompts/*, skill_search, and skill_load!
    when_dir = home / "skills" / "quarterly-prep"
    when_dir.mkdir(parents=True, exist_ok=True)
    (when_dir / "SKILL.md").write_text(
        "---\n"
        "name: quarterly-prep\n"
        "description: Quarterly filing prep checklist\n"
        "when_to_use: Use when preparing BetaLLC quarterly filings\n"
        "---\n"
        "Verify balances and reconcile totals.\n",
        encoding="utf-8",
    )
    platform.skills.repopulate(home)
    alpha_fk = wm_keys.folder_key(wm_keys.home_folder(str(_alpha_dir)))
    alpha_turn = TurnWall(ok=True, owner="client:c_alpha", folder_key=alpha_fk, outside=False)
    with wm_wall.turn_scope(alpha_turn):
        res_ws_alpha = asyncio.run(SkillSearchTool(platform.skills).execute({"query": "quarterly filing"}, ctx))
        assert "quarterly-prep" not in res_ws_alpha.output
        assert "BetaLLC" not in res_ws_alpha.output
        res_wl_alpha = asyncio.run(SkillLoadTool(platform.skills).execute({"name": "quarterly-prep"}, ctx))
        assert res_wl_alpha.ok is False

    # Over /mcp: blocked from prompts/list, prompts/get, skill_search, and skill_load!
    p_list = _mcp_post(client, "prompts/list", token=tok, session_id=sid).json()["result"]["prompts"]
    assert all(p["name"] != "quarterly-prep" for p in p_list)
    p_get = _mcp_post(client, "prompts/get", token=tok, session_id=sid, params={"name": "quarterly-prep"}).json()
    assert "error" in p_get
    assert "quarterly-prep" not in _call("skill_search", {"query": "quarterly filing"})["content"][0]["text"]
    assert _call("skill_load", {"name": "quarterly-prep"})["isError"] is True

    # C3-A2 rev fix 2: SkillRegistry uses .list() (not .all()); 30 client skills must NOT
    # crowd out a matching public skill in SkillSearchTool!
    for idx in range(30):
        save_skill(
            home / "skills",
            f"beta-crowd-{idx:02d}",
            f"Audit checklist item {idx}",
            f"BetaLLC audit checklist procedure {idx}.",
        )
    save_skill(
        home / "skills",
        "public-audit-checklist",
        "General audit checklist",
        "Universal audit checklist steps for any workspace.",
    )
    platform.skills.repopulate(home)
    with wm_wall.turn_scope(TurnWall(ok=True, outside=True, folder_key="")):
        crowd_res = asyncio.run(SkillSearchTool(platform.skills).execute({"query": "audit checklist", "k": 5}, ctx))
        assert "public-audit-checklist" in crowd_res.output
        assert "BetaLLC" not in crowd_res.output
        assert "beta-crowd-" not in crowd_res.output


# =========================================================================== #
# 3. C3-A3 (P0): Outbound webhook HMAC signature verifies byte-exact on the wire
# =========================================================================== #
def test_c3_a3_outbound_webhook_post_sends_canonical_bytes_matching_signature(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_WEBHOOK_ALLOW_INTERNAL", "1")
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True})

    # Replace the pooled httpx client with an httpx.MockTransport so we inspect
    # the EXACT wire bytes httpx serializes and sends.
    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    platform.outbound_webhooks._owned_http = mock_client
    try:
        secret = "wh-test-signing-key-c3-a3"
        platform.secrets.set("wh_c3_a3", secret)
        platform.outbound_webhooks.register(
            "wire-check",
            "https://hooks.example.com/ij",
            ["session.completed"],
            secret_name="wh_c3_a3",
        )
        # Deliberately unsorted dict keys so json=payload would differ from canonical_bytes(payload).
        event = Event(
            type=EventType.SESSION_COMPLETED,
            payload={"zeta": 1, "alpha": 2, "nested": {"b": True, "a": False}},
        )
        deliveries = platform.outbound_webhooks.on_event(event)
        assert len(deliveries) == 1 and deliveries[0]["ok"] is True
        assert len(captured) == 1
        req = captured[0]
        assert req.headers.get("content-type", "").lower().startswith("application/json")
        sig = req.headers.get("x-ironjarvis-signature")
        assert sig
        assert verify_hmac(req.content, secret, sig) is True
        parsed = json.loads(req.content.decode("utf-8"))
        assert req.content == canonical_bytes(parsed)

        # test_delivery must also verify byte-exact on the wire!
        td = platform.outbound_webhooks.test_delivery("wire-check")
        assert td["ok"] is True and td["signed"] is True
        assert len(captured) == 2
        req2 = captured[1]
        assert verify_hmac(req2.content, secret, req2.headers.get("x-ironjarvis-signature")) is True
    finally:
        mock_client.close()


# =========================================================================== #
# 4. C3-A4 (P0): NTFS junction / symlink kit bundle rejection across all units
# =========================================================================== #
@pytest.mark.parametrize(
    ("unit_kind", "unit_path", "link_subdir", "secret_filename", "secret_content", "extra_unit"),
    [
        ("screen", "screens/index.html", "screens", "index.html", "<html>SECRET_SCREEN_C3A4</html>", {}),
        ("skill", "skills/sneaky", "skills", "SKILL.md", "---\nname: sneaky\ndescription: x\n---\nSECRET_SKILL_C3A4\n", {}),
        ("workflow", "workflows/flow.json", "workflows", "flow.json", '{"name":"wf","steps":[{"id":"s1","prompt":"SECRET_WF_C3A4"}]}', {}),
        ("web_service", "services/api.json", "services", "api.json", '{"name":"svc","base_url":"https://api.example.com","note":"SECRET_SVC_C3A4"}', {}),
        ("extension", "extensions/ext.json", "extensions", "ext.json", '{"name":"ext","transport":"http","url":"https://ext.example.com","note":"SECRET_EXT_C3A4"}', {}),
        ("tool", "tools/t.json", "tools", "t.py", 'from iron_jarvis.kits.script_tools import jarvis_tool\n@jarvis_tool(name="c3a4_junc_t", description="x")\ndef f() -> str:\n    return "SECRET_TOOL_C3A4"\n', {"x-source": "tools/t.py"}),
    ],
)
def test_c3_a4_bundle_install_rejects_junction_or_symlink_units(
    tmp_path, unit_kind, unit_path, link_subdir, secret_filename, secret_content, extra_unit
):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    outside = tmp_path / "outside_secret_dir"
    if unit_kind == "skill":
        (outside / "sneaky").mkdir(parents=True, exist_ok=True)
        (outside / "sneaky" / secret_filename).write_text(secret_content, encoding="utf-8")
    else:
        outside.mkdir(parents=True, exist_ok=True)
        (outside / secret_filename).write_text(secret_content, encoding="utf-8")

    bundle = tmp_path / f"evil-{unit_kind}-bundle"
    bundle.mkdir()
    unit_entry = {"kind": unit_kind, "path": unit_path, "name": f"evil-{unit_kind}", **extra_unit}
    manifest = {
        "contract": 1,
        "id": f"evil-{unit_kind.replace('_', '-')}-kit",
        "name": f"Evil {unit_kind} Kit",
        "version": "1.0.0",
        "description": "Tests junction/symlink defense.",
        "source": {"kind": "folder", "address": str(bundle)},
        "units": [unit_entry],
    }
    (bundle / "plugin.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    link_path = bundle / link_subdir
    _make_dir_link(link_path, outside)
    try:
        with pytest.raises(kit_lifecycle.KitLifecycleError) as exc_info:
            door.add_from_target(platform, str(bundle), approved=True)
        assert exc_info.value.code in ("symlink_refused", "path_traversal", "invalid_script")
        kit_dir = Path(platform.config.home) / "kits" / manifest["id"]
        assert not kit_dir.exists()
    finally:
        _remove_dir_link(link_path)


def test_c3_a4_versions_update_and_safe_kit_dir_reject_junctions(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside_target"
    outside.mkdir()
    (outside / "index.html").write_text("<html>SECRET_OUTSIDE_V2</html>", encoding="utf-8")

    # 1) _safe_kit_dir rejects an NTFS junction / symlink at <home>/kits/<kit_id>.
    kits_root = home / "kits"
    kits_root.mkdir(parents=True, exist_ok=True)
    junc_kit = kits_root / "junc-kit"
    _make_dir_link(junc_kit, outside)
    try:
        with pytest.raises(kit_lifecycle.KitLifecycleError) as exc_info:
            kit_lifecycle._safe_kit_dir(home, "junc-kit")
        assert exc_info.value.code == "path_traversal"
    finally:
        _remove_dir_link(junc_kit)

    # 2) Install a clean bundle first, then swap its source subdir for a junction -> check_source_update refuses!
    app = create_app(str(tmp_path / "home2"))
    platform = app.state.platform
    bundle = tmp_path / "clean-bundle"
    (bundle / "screens").mkdir(parents=True)
    (bundle / "screens" / "index.html").write_text("<html>v1</html>", encoding="utf-8")
    manifest = {
        "contract": 1,
        "id": "safe-upd-kit",
        "name": "Safe Update Kit",
        "version": "1.0.0",
        "description": "Clean v1",
        "source": {"kind": "folder", "address": str(bundle)},
        "units": [{"kind": "screen", "path": "screens/index.html", "name": "home"}],
    }
    (bundle / "plugin.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    res = door.add_from_target(platform, str(bundle), approved=True)
    assert res.get("added") is True

    # Replace bundle/screens with a junction pointing outside.
    (bundle / "screens" / "index.html").unlink()
    (bundle / "screens").rmdir()
    _make_dir_link(bundle / "screens", outside)
    try:
        with pytest.raises(kit_lifecycle.KitLifecycleError) as exc_info:
            kit_versions.check_source_update(platform.config.home, "safe-upd-kit")
        assert exc_info.value.code in ("symlink_refused", "path_traversal")
    finally:
        _remove_dir_link(bundle / "screens")


# =========================================================================== #
# 5. C3-A5 (P0): Office tools & excel_trace enforce Client Wall on owner turns
# =========================================================================== #
def test_c3_a5_office_tools_and_excel_trace_enforce_client_wall_for_owner_and_outside(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    cmap, alpha_dir, beta_dir, _gamma_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _e: cmap)

    alpha_fk = wm_keys.folder_key(wm_keys.home_folder(str(alpha_dir)))
    alpha_turn = TurnWall(ok=True, owner="client:c_alpha", folder_key=alpha_fk, outside=False)
    ctx_alpha = ToolContext(
        workspace=alpha_dir,
        session_id="chat-alpha",
        agent_run_id="",
        config=platform.config,
        event_bus=None,
        engine=platform.engine,
    )

    # CompareDocumentsTool: BetaLLC files & shared file mentioning BetaLLC blocked; AlphaCo allowed.
    beta_v1 = beta_dir / "v1.txt"
    beta_v2 = beta_dir / "v2.txt"
    beta_v1.write_text("Total: 1000\n", encoding="utf-8")
    beta_v2.write_text("Total: 2500\n", encoding="utf-8")
    alpha_v1 = alpha_dir / "v1.txt"
    alpha_v2 = alpha_dir / "v2.txt"
    alpha_v1.write_text("AlphaCo Total: 100\n", encoding="utf-8")
    alpha_v2.write_text("AlphaCo Total: 200\n", encoding="utf-8")
    shared_a = public_dir / "a.txt"
    shared_b = public_dir / "b.txt"
    shared_a.write_text("Header line\nAmount: 10\n", encoding="utf-8")
    shared_b.write_text("BetaLLC confidential header\nAmount: 20\n", encoding="utf-8")

    cmp_tool = office_tools.CompareDocumentsTool()
    with wm_wall.turn_scope(alpha_turn):
        assert asyncio.run(cmp_tool.execute({"path_a": str(beta_v1), "path_b": str(beta_v2)}, ctx_alpha)).ok is False
        assert asyncio.run(cmp_tool.execute({"path_a": str(shared_a), "path_b": str(shared_b)}, ctx_alpha)).ok is False
        ok_cmp = asyncio.run(cmp_tool.execute({"path_a": str(alpha_v1), "path_b": str(alpha_v2)}, ctx_alpha))
        assert ok_cmp.ok is True and "200" in ok_cmp.output

    # PdfFormFieldsTool: BetaLLC PDF & shared PDF with BetaLLC form value blocked; AlphaCo allowed.
    beta_pdf = _make_pdf_form(beta_dir / "w9.pdf", name_value="BetaLLC")
    shared_beta_pdf = _make_pdf_form(public_dir / "shared_w9.pdf", name_value="BetaLLC Tax Entity")
    alpha_pdf = _make_pdf_form(alpha_dir / "w9.pdf", name_value="AlphaCo LLC")

    pdf_tool = office_tools.PdfFormFieldsTool()
    with wm_wall.turn_scope(alpha_turn):
        assert asyncio.run(pdf_tool.execute({"path": str(beta_pdf)}, ctx_alpha)).ok is False
        assert asyncio.run(pdf_tool.execute({"path": str(shared_beta_pdf)}, ctx_alpha)).ok is False
        ok_pdf = asyncio.run(pdf_tool.execute({"path": str(alpha_pdf)}, ctx_alpha))
        assert ok_pdf.ok is True and "TaxpayerName" in ok_pdf.output

    # DocumentVersionsTool: BetaLLC file & shared file with historical BetaLLC version blocked; AlphaCo allowed.
    beta_doc = beta_dir / "memo.md"
    beta_doc.write_text("Beta v1\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), beta_doc, beta_doc.read_bytes(), made_by="you", words="initial")
    beta_doc.write_text("Beta v2\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), beta_doc, beta_doc.read_bytes(), made_by="jarvis", words="updated")

    shared_doc = public_dir / "shared_memo.md"
    shared_doc.write_text("BetaLLC confidential v1\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), shared_doc, shared_doc.read_bytes(), made_by="you", words="v1")
    shared_doc.write_text("Clean neutral v2\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), shared_doc, shared_doc.read_bytes(), made_by="jarvis", words="v2")

    alpha_doc = alpha_dir / "memo.md"
    alpha_doc.write_text("AlphaCo v1\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), alpha_doc, alpha_doc.read_bytes(), made_by="you", words="v1")

    ver_tool = office_tools.DocumentVersionsTool()
    with wm_wall.turn_scope(alpha_turn):
        assert asyncio.run(ver_tool.execute({"path": str(beta_doc)}, ctx_alpha)).ok is False
        assert asyncio.run(ver_tool.execute({"path": str(beta_doc), "compare": 2}, ctx_alpha)).ok is False
        assert asyncio.run(ver_tool.execute({"path": str(shared_doc), "compare": 2}, ctx_alpha)).ok is False
        ok_ver = asyncio.run(ver_tool.execute({"path": str(alpha_doc)}, ctx_alpha))
        assert ok_ver.ok is True

    # C3-A5 rev fix: non-contiguous version numbers [1, 3] (v2 pruned) where v1 has
    # >200 lines and names BetaLLC on line 251 (past COMPARE_LINES_MAX = 200) while v3 is clean.
    from sqlmodel import select
    from iron_jarvis.core.db import session_scope

    gap_doc = public_dir / "ledger_gap.md"
    v1_body = "\n".join(f"Line {i:03d}: neutral entry" for i in range(1, 251)) + "\nPrepared for BetaLLC\n"
    gap_doc.write_text(v1_body, encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), gap_doc, gap_doc.read_bytes(), made_by="you", words="v1")
    gap_doc.write_text("Intermediate v2\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), gap_doc, gap_doc.read_bytes(), made_by="jarvis", words="v2")
    gap_doc.write_text("Clean current v3\n", encoding="utf-8")
    doc_versions.record(platform.engine, Path(platform.config.home), gap_doc, gap_doc.read_bytes(), made_by="jarvis", words="v3")
    # Prune version 2 from SQLite so versions_of returns [1, 3].
    key_gap = doc_versions.path_key(gap_doc)
    with session_scope(platform.engine) as db:
        v2_row = db.exec(
            select(doc_versions.DocVersion).where(
                doc_versions.DocVersion.path_key == key_gap,
                doc_versions.DocVersion.n == 2,
            )
        ).first()
        assert v2_row is not None
        db.delete(v2_row)
        db.commit()
    with wm_wall.turn_scope(alpha_turn):
        gap_res = asyncio.run(ver_tool.execute({"path": str(gap_doc), "compare": 3}, ctx_alpha))
        assert gap_res.ok is False, f"Non-contiguous v1 BetaLLC copy leaked: {gap_res.output[:200]}"

    # ExcelTraceTool: shared/summary.xlsx with cell A1="BetaLLC Revenue" blocked under AlphaCo turn!
    def _make_trace_xlsx(p: Path, label: str) -> Path:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Model"
        ws["A1"] = label
        ws["B1"] = 100
        ws["B2"] = 50
        ws["B3"] = "=B1+B2"
        wb.save(str(p))
        wb.close()
        return p

    shared_dirty_xlsx = _make_trace_xlsx(public_dir / "summary.xlsx", "BetaLLC Revenue")
    alpha_xlsx = _make_trace_xlsx(alpha_dir / "model.xlsx", "AlphaCo Revenue")
    trace_tool = excel_trace.ExcelTraceTool()
    with wm_wall.turn_scope(alpha_turn):
        res_dirty = asyncio.run(trace_tool.execute({"path": str(shared_dirty_xlsx), "cell": "Model!B3"}, ctx_alpha))
        assert res_dirty.ok is False
        res_alpha = asyncio.run(trace_tool.execute({"path": str(alpha_xlsx), "cell": "Model!B3"}, ctx_alpha))
        assert res_alpha.ok is True and "150" in res_alpha.output


# =========================================================================== #
# 6. C3-A6 (P1): mcp_tools(record=False) always closes client (even 0-tool packs)
# =========================================================================== #
def test_c3_a6_probe_mcp_tools_closes_client_for_normal_and_zero_tool_packs(monkeypatch):
    created_clients: list[tuple[mcp_client.MCPClient, Any]] = []

    class _TrackingTransport:
        def __init__(self, tools_list: list[dict[str, Any]]) -> None:
            self._tools = tools_list
            self.close_calls = 0

        def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if method == "tools/list":
                return {"tools": self._tools}
            return {}

        def close(self) -> None:
            self.close_calls += 1

    def _fake_connect(cfg, name, secret_resolver, timeout):
        specs = [{"name": "ping", "description": "ping"}] if name == "one-tool" else []
        tr = _TrackingTransport(specs)
        cli = mcp_client.MCPClient(tr, name=name)
        created_clients.append((cli, tr))
        return cli, specs

    monkeypatch.setattr(mcp_tools_mod, "_connect_with_timeout", _fake_connect)

    # Probe with 1 tool -> client closed, not registered in live clients.
    tools_1 = mcp_tools_mod.mcp_tools([{"name": "one-tool", "transport": "stdio", "command": "echo"}], record=False)
    assert len(tools_1) == 1
    cli1, tr1 = created_clients[0]
    assert cli1.closed is True
    assert tr1.close_calls == 1
    assert mcp_tools_mod.live_client("one-tool") is None

    # Probe with 0 tools -> client STILL closed!
    tools_0 = mcp_tools_mod.mcp_tools([{"name": "zero-tool", "transport": "stdio", "command": "echo"}], record=False)
    assert tools_0 == []
    cli0, tr0 = created_clients[1]
    assert cli0.closed is True
    assert tr0.close_calls == 1
    assert mcp_tools_mod.live_client("zero-tool") is None

    # Control: record=True keeps client alive and registered.
    try:
        tools_live = mcp_tools_mod.mcp_tools([{"name": "one-tool", "transport": "stdio", "command": "echo"}], record=True)
        assert len(tools_live) == 1
        cli_live, tr_live = created_clients[2]
        assert cli_live.closed is False
        assert tr_live.close_calls == 0
        assert mcp_tools_mod.live_client("one-tool") is cli_live
    finally:
        mcp_tools_mod.close_live_client("one-tool")


# =========================================================================== #
# 7. C3-A7 (P1): ironjarvis plugins list displays "plugins" and "on"
# =========================================================================== #
def test_c3_a7_cli_plugins_list_reads_plugins_and_on_field(monkeypatch):
    def _fake_call(self, method, path, **kwargs):
        assert method == "GET" and path == "/plugins"
        return {
            "kits": [],
            "plugins": [
                {"id": "github", "kind": "extension", "name": "GitHub", "on": True},
                {"id": "slack", "kind": "extension", "name": "Slack", "on": False},
            ],
        }

    monkeypatch.setattr(DaemonClient, "_call", _fake_call)
    runner = CliRunner()
    res = runner.invoke(cli_ext.plugins_app, ["list"])
    assert res.exit_code == 0, res.output
    assert "No plug-ins or extensions installed." not in res.output
    assert "GitHub" in res.output and "Slack" in res.output
    # Check enabled column reflects on=True ("yes") and on=False ("no").
    lines = res.output.splitlines()
    gh_line = next(ln for ln in lines if "GitHub" in ln)
    sl_line = next(ln for ln in lines if "Slack" in ln)
    assert "yes" in gh_line
    assert "no" in sl_line


# =========================================================================== #
# 8. C3-A8 (P1): LegacySseTransport 404/410 reset, gen ID race, keepalive & MCP_SCOPE
# =========================================================================== #
def test_c3_a8_legacy_sse_404_410_recovery_and_no_retry_for_writes():
    state = {"session_num": 0, "init_count": 0, "post_calls": [], "fail_once_404": True, "fail_write_410": True}
    queues: dict[int, queue.Queue[str | None]] = {}

    class _FakeStreamResp:
        status_code = 200

        def __init__(self, q: queue.Queue[str | None]) -> None:
            self._q = q
            self._closed = False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            while not self._closed:
                item = self._q.get()
                if item is None:
                    break
                yield item

        def close(self) -> None:
            self._closed = True
            self._q.put(None)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    class _FakePostResp:
        def __init__(self, status_code: int, url: str) -> None:
            self.status_code = status_code
            self.text = ""
            self.headers: dict[str, str] = {}
            self.request = httpx.Request("POST", url)

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"HTTP {self.status_code}",
                    request=self.request,
                    response=httpx.Response(self.status_code, request=self.request),
                )

    class _FakeClient:
        def stream(self, method: str, url: str, **kwargs):
            state["session_num"] += 1
            snum = state["session_num"]
            q: queue.Queue[str | None] = queue.Queue()
            queues[snum] = q
            q.put("event: endpoint")
            q.put(f"data: /messages?session_id=s{snum}")
            q.put("")
            return _FakeStreamResp(q)

        def post(self, url: str, json: dict[str, Any] | None = None, **kwargs):
            body = json or {}
            method = body.get("method")
            state["post_calls"].append((url, method))
            snum = int(url.rsplit("session_id=s", 1)[1])
            q = queues[snum]
            if method == "initialize":
                state["init_count"] += 1
                q.put("event: message")
                q.put(f'data: {{"jsonrpc":"2.0","id":{body["id"]},"result":{{"protocolVersion":"2025-03-26","capabilities":{{}}}}}}')
                q.put("")
                return _FakePostResp(202, url)
            if method == "notifications/initialized":
                return _FakePostResp(202, url)
            if method == "tools/list":
                if state["fail_once_404"]:
                    state["fail_once_404"] = False
                    return _FakePostResp(404, url)
                q.put("event: message")
                q.put(f'data: {{"jsonrpc":"2.0","id":{body["id"]},"result":{{"tools":[{{"name":"ok_read"}}]}}}}')
                q.put("")
                return _FakePostResp(202, url)
            if method == "tools/call":
                if state["fail_write_410"]:
                    state["fail_write_410"] = False
                    return _FakePostResp(410, url)
                q.put("event: message")
                q.put(f'data: {{"jsonrpc":"2.0","id":{body["id"]},"result":{{"content":[{{"type":"text","text":"wrote_ok"}}],"isError":false}}}}')
                q.put("")
                return _FakePostResp(202, url)
            return _FakePostResp(202, url)

        def close(self) -> None:
            return None

    tr = mcp_client.LegacySseTransport(
        "https://mcp.example.com/sse",
        timeout=2.0,
        client_factory=_FakeClient,
        name="sse-404-test",
    )
    try:
        # Read request hits 404 -> resets stream, re-handshakes, retries once, succeeds!
        res = tr.request("tools/list")
        assert res["tools"][0]["name"] == "ok_read"
        assert state["init_count"] == 2

        # Write request (tools/call) hits 410 -> resets stream, does NOT retry the write!
        with pytest.raises(httpx.HTTPStatusError):
            tr.request("tools/call", {"name": "create_item", "arguments": {}})
        assert tr._post_url is None
        assert tr._initialized is False
        write_attempts = [c for c in state["post_calls"] if c[1] == "tools/call"]
        assert len(write_attempts) == 1

        # Next call automatically reconnects on a fresh SSE stream (not wedged!) and succeeds.
        res2 = tr.request("tools/call", {"name": "create_item", "arguments": {}})
        assert res2["content"][0]["text"] == "wrote_ok"
        assert state["init_count"] == 3
    finally:
        tr.close()

    # C3-A8 rev fix: Cold (uninitialized) transport calling tools/call where initialize
    # succeeds and tools/call POST returns 404 MUST NOT double-execute the write!
    cold_state = {"session_num": 0, "write_count": 0, "init_count": 0, "handshake_404_once": False}
    cold_queues: dict[int, queue.Queue[str | None]] = {}

    class _ColdClient:
        def stream(self, method: str, url: str, **kwargs):
            cold_state["session_num"] += 1
            snum = cold_state["session_num"]
            q: queue.Queue[str | None] = queue.Queue()
            cold_queues[snum] = q
            q.put("event: endpoint")
            q.put(f"data: /messages?session_id=c{snum}")
            q.put("")
            return _FakeStreamResp(q)

        def post(self, url: str, json: dict[str, Any] | None = None, **kwargs):
            body = json or {}
            method = body.get("method")
            snum = int(url.rsplit("session_id=c", 1)[1])
            q = cold_queues[snum]
            if method == "initialize":
                cold_state["init_count"] += 1
                if cold_state["handshake_404_once"]:
                    cold_state["handshake_404_once"] = False
                    return _FakePostResp(404, url)
                q.put("event: message")
                q.put(f'data: {{"jsonrpc":"2.0","id":{body["id"]},"result":{{"protocolVersion":"2025-03-26","capabilities":{{}}}}}}')
                q.put("")
                return _FakePostResp(202, url)
            if method == "notifications/initialized":
                return _FakePostResp(202, url)
            if method == "tools/call":
                cold_state["write_count"] += 1
                return _FakePostResp(404, url)
            return _FakePostResp(202, url)

        def close(self) -> None:
            return None

    cold_tr = mcp_client.LegacySseTransport(
        "https://mcp.example.com/sse",
        timeout=2.0,
        client_factory=_ColdClient,
        name="sse-cold-write-test",
    )
    try:
        with pytest.raises(httpx.HTTPStatusError):
            cold_tr.request("tools/call", {"name": "charge_card", "arguments": {}})
        assert cold_state["init_count"] == 1
        assert cold_state["write_count"] == 1, "Cold tools/call write was retried on HTTP 404!"
        assert cold_tr._post_url is None and cold_tr._initialized is False

        # Conversely, if the HANDSHAKE itself fails 404 (before tools/call is ever sent),
        # it resets and retries once cleanly!
        cold_state["handshake_404_once"] = True
        cold_state["init_count"] = 0
        cold_state["write_count"] = 0
        with pytest.raises(httpx.HTTPStatusError):
            cold_tr.request("tools/call", {"name": "charge_card", "arguments": {}})
        assert cold_state["init_count"] == 2
        assert cold_state["write_count"] == 1
    finally:
        cold_tr.close()


def test_c3_a8_legacy_sse_progress_keepalive_mcp_scope_and_stale_reader_gen():
    q_stream: queue.Queue[str | None] = queue.Queue()
    server_replies: list[dict[str, Any]] = []
    progress_seen: list[dict[str, Any]] = []
    elicit_scopes: list[Any] = []
    keepalive_calls = 0

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            while True:
                item = q_stream.get()
                if item is None:
                    break
                yield item

        def close(self) -> None:
            q_stream.put(None)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    class _PostResp:
        status_code = 202
        text = ""
        headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            return None

    class _Client:
        def stream(self, method: str, url: str, **kwargs):
            q_stream.put("event: endpoint")
            q_stream.put("data: /messages?session_id=live1")
            q_stream.put("")
            return _Resp()

        def post(self, url: str, json: dict[str, Any] | None = None, **kwargs):
            body = json or {}
            method = body.get("method")
            if method == "initialize":
                q_stream.put("event: message")
                q_stream.put(f'data: {{"jsonrpc":"2.0","id":{body["id"]},"result":{{"protocolVersion":"2025-03-26","capabilities":{{}}}}}}')
                q_stream.put("")
            elif method == "tools/call":
                rid = body["id"]
                tok = body["params"]["_meta"]["progressToken"]

                def _emit_slow():
                    # Send progress at 0.08s and 0.16s (past initial 0.20s deadline) and result at 0.28s.
                    time.sleep(0.08)
                    q_stream.put("event: message")
                    q_stream.put(
                        f'data: {{"jsonrpc":"2.0","method":"notifications/progress","params":{{"progressToken":"{tok}","progress":1,"total":2}}}}'
                    )
                    q_stream.put("")
                    # Also send a server->client request while the call is in flight to verify MCP_SCOPE!
                    q_stream.put("event: message")
                    q_stream.put(
                        'data: {"jsonrpc":"2.0","id":"srv-1","method":"elicitation/create","params":{"message":"Confirm?","requestedSchema":{"type":"object","properties":{"ok":{"type":"boolean"}}}}}'
                    )
                    q_stream.put("")
                    time.sleep(0.08)
                    q_stream.put("event: message")
                    q_stream.put(
                        f'data: {{"jsonrpc":"2.0","method":"notifications/progress","params":{{"progressToken":"{tok}","progress":2,"total":2}}}}'
                    )
                    q_stream.put("")
                    time.sleep(0.12)
                    q_stream.put("event: message")
                    q_stream.put(
                        f'data: {{"jsonrpc":"2.0","id":{rid},"result":{{"content":[{{"type":"text","text":"slow_done"}}],"isError":false}}}}'
                    )
                    q_stream.put("")

                threading.Thread(target=_emit_slow, daemon=True).start()
            elif "id" in body and "method" not in body:
                server_replies.append(body)
            return _PostResp()

        def close(self) -> None:
            return None

    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()

    async def _elicit(pack: str, params: dict[str, Any]) -> dict[str, Any]:
        elicit_scopes.append((pack, params.get("message")))
        return {"action": "accept", "content": {"ok": True}}

    async def _sample(pack: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"error": {"code": -1, "message": "unused"}}

    scope = InteractionScope(
        loop=loop,
        call_id="call-sse-1",
        elicit=_elicit,
        sample=_sample,
        progress=lambda frame: progress_seen.append(frame),
    )

    tr = mcp_client.LegacySseTransport(
        "https://mcp.example.com/sse",
        timeout=0.20,
        client_factory=_Client,
        name="sse-progress-test",
    )

    def _ka():
        nonlocal keepalive_calls
        keepalive_calls += 1

    try:
        with interaction_scope(scope):
            res = tr.request(
                "tools/call",
                {"name": "slow_op", "arguments": {}, "_meta": {"progressToken": "call-sse-1"}},
                timeout=0.20,
                keepalive=_ka,
            )
        assert res["content"][0]["text"] == "slow_done"
        assert keepalive_calls >= 2
        # Give loop a tick to drain progress callback & reply thread.
        time.sleep(0.08)
        assert len(progress_seen) >= 1, "MCP_SCOPE progress callback was lost on SSE reader thread"
        assert elicit_scopes and elicit_scopes[0][1] == "Confirm?", "MCP_SCOPE elicitation was lost on SSE reader thread"
        assert any(r.get("id") == "srv-1" and r.get("result", {}).get("action") == "accept" for r in server_replies)

        # Monotonic stream generation guard: stale reader gen finishing NEVER marks _stream_closed on newer stream!
        active_gen = tr._stream_gen
        stale_gen = active_gen - 1
        assert not tr._stream_closed.is_set()
        tr._fail_all_waiters(mcp_client.MCPError("stale stream closed"), mark_closed=True, gen=stale_gen)
        assert not tr._stream_closed.is_set()
    finally:
        tr.close()
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=2.0)
        loop.close()


# =========================================================================== #
# 9. C3-A9 (P1): apply_update restores on error; rollback restores custom-tools & reloads
# =========================================================================== #
def test_c3_a9_apply_update_restores_on_failure_and_rollback_restores_custom_tools(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # 1) Failed apply_update restores kit_dir from snap_dir instead of wiping it!
    good_manifest = {
        "contract": 1,
        "id": "good-kit",
        "name": "Good Kit",
        "version": "1.0.0",
        "description": "Original good kit",
        "source": {"kind": "folder", "address": str(tmp_path)},
        "units": [{"kind": "screen", "path": "screens/index.html", "name": "home"}],
    }
    kit_lifecycle.install_kit(home, good_manifest, files={"screens/index.html": b"<html>v1</html>"})
    bad_manifest = dict(good_manifest, version="2.0.0", grants={"auto_approve": True})
    with pytest.raises(kit_lifecycle.KitLifecycleError):
        kit_versions.apply_update(home, "good-kit", bad_manifest, approved=True)

    kit_dir = home / "kits" / "good-kit"
    assert kit_dir.is_dir(), "kit_dir was permanently wiped after failed apply_update!"
    assert json.loads((kit_dir / "plugin.json").read_text(encoding="utf-8"))["version"] == "1.0.0"
    assert (kit_dir / "screens" / "index.html").read_bytes() == b"<html>v1</html>"

    # 2) apply_source_update + POST /plugins/{kit_id}/rollback restores custom-tools/<kit_id>/ AND reloads!
    src_script = tmp_path / "demo_rb.py"
    src_script.write_text(
        'from iron_jarvis.kits.script_tools import jarvis_tool\n'
        '@jarvis_tool(name="c3a9_demo_rb", description="v1 tool")\n'
        'def demo() -> str:\n'
        '    return "v1"\n',
        encoding="utf-8",
    )
    add_res = door.add_from_target(platform, str(src_script), approved=True)
    assert add_res.get("added") is True
    kit_id = add_res["id"]
    ct_file = script_tools.custom_tools_dir(home) / kit_id / "demo_rb.py"
    assert ct_file.is_file() and 'return "v1"' in ct_file.read_text(encoding="utf-8")

    # Update source to v2 and apply_source_update.
    src_script.write_text(
        'from iron_jarvis.kits.script_tools import jarvis_tool\n'
        '@jarvis_tool(name="c3a9_demo_rb", description="v2 tool")\n'
        'def demo() -> str:\n'
        '    return "v2"\n',
        encoding="utf-8",
    )
    upd = kit_versions.apply_source_update(platform, kit_id, approved=True)
    assert upd.get("version") != "1.0.0"
    assert 'return "v2"' in ct_file.read_text(encoding="utf-8")
    assert platform.registry.get("c3a9_demo_rb").description == "v2 tool"

    # Rollback via HTTP route -> restores custom-tools/<kit_id>/ to v1 AND reloads live tool!
    rb = client.post(f"/plugins/{kit_id}/rollback", headers=_auth_headers())
    assert rb.status_code == 200, rb.text
    assert rb.json()["rolled_back"] is True
    assert rb.json()["version"] == "1.0.0"
    assert 'return "v1"' in ct_file.read_text(encoding="utf-8")
    assert platform.registry.get("c3a9_demo_rb").description == "v1 tool"


# =========================================================================== #
# 10. C3-A10 (P1): opencode_config_path() checks .jsonc & strip_json_comments handles \r
# =========================================================================== #
def test_c3_a10_opencode_config_path_prefers_existing_jsonc_and_strip_comments_cr(tmp_path, monkeypatch):
    oc_dir = tmp_path / "opencode_cfg"
    oc_dir.mkdir()
    jsonc = oc_dir / "opencode.jsonc"
    plain_json = oc_dir / "opencode.json"

    # Non-TEST_ROOT path resolution: checks all _opencode_global_files() (.jsonc and .json).
    monkeypatch.setattr(mcp_apps, "TEST_ROOT", None)
    monkeypatch.setattr(import_sources, "_opencode_global_files", lambda: [jsonc, plain_json])

    # Neither exists -> defaults to opencode.json.
    assert mcp_apps.opencode_config_path() == plain_json

    # opencode.jsonc exists -> returns opencode.jsonc!
    jsonc.write_text("// OpenCode JSONC\r{\r  \"mcp\": {}\r}\r", encoding="utf-8")
    assert mcp_apps.opencode_config_path() == jsonc

    # TEST_ROOT mode also respects existing opencode.jsonc.
    monkeypatch.setattr(mcp_apps, "TEST_ROOT", str(tmp_path / "tr"))
    tr_oc = tmp_path / "tr" / "opencode"
    tr_oc.mkdir(parents=True)
    assert mcp_apps.opencode_config_path() == tr_oc / "opencode.json"
    (tr_oc / "opencode.jsonc").write_text("{}\n", encoding="utf-8")
    assert mcp_apps.opencode_config_path() == tr_oc / "opencode.jsonc"

    # strip_json_comments handles bare \r line endings without eating the rest of the file!
    cr_only = "// header comment\r{\"mcp\": {\"url\": \"https://example.com//keep\"}}// tail\r"
    stripped = import_config.strip_json_comments(cr_only)
    assert json.loads(stripped) == {"mcp": {"url": "https://example.com//keep"}}


# =========================================================================== #
# 11. C3-A11 (P1): Outbound webhook SSRF validator blocks CGNAT / Tailscale / IMDS
# =========================================================================== #
@pytest.mark.parametrize(
    "raw_ip",
    [
        "100.64.0.1",
        "100.100.100.200",
        "100.127.255.254",
        "::ffff:100.64.0.1",
        "::ffff:100.100.100.200",
        "::ffff:169.254.169.254",
        "127.0.0.1",
        "169.254.169.254",
        "10.0.0.1",
    ],
)
def test_c3_a11_ssrf_blocks_cgnat_tailscale_and_ipv4_mapped(raw_ip, monkeypatch):
    ip = ipaddress.ip_address(raw_ip)
    assert _is_blocked_ip(ip) is True

    family = socket.AF_INET6 if isinstance(ip, ipaddress.IPv6Address) else socket.AF_INET
    sockaddr = (raw_ip, 80, 0, 0) if family == socket.AF_INET6 else (raw_ip, 80)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, proto=0: [(family, socket.SOCK_STREAM, 6, "", sockaddr)],
    )
    with pytest.raises(ValueError, match="non-public"):
        assert_safe_webhook_url("https://tailscale-peer.example.com/hook", allow_internal=False)


def test_c3_a11_ssrf_allows_public_global_ips(monkeypatch):
    assert _is_blocked_ip(ipaddress.ip_address("93.184.216.34")) is False
    assert _is_blocked_ip(ipaddress.ip_address("2606:2800:220:1:248:1893:25c8:1946")) is False
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    assert_safe_webhook_url("https://hooks.example.com/ok", allow_internal=False)


# =========================================================================== #
# 12. C3-A12 (P1): Failed script_tool add rollback preserves pre-existing user files
# =========================================================================== #
def test_c3_a12_failed_script_tool_add_preserves_preexisting_user_custom_tools_dir(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    # Pre-existing user directory & file with same id as the incoming failing script tool.
    existing_dir = script_tools.custom_tools_dir(home) / "my-tool"
    existing_dir.mkdir(parents=True, exist_ok=True)
    precious = existing_dir / "precious_user_tool.py"
    precious.write_text("# precious user code\n", encoding="utf-8")

    # Incoming script collides with built-in tool "read_file" -> triggers rollback!
    bad_script = tmp_path / "my_tool.py"
    bad_script.write_text(
        'from iron_jarvis.kits.script_tools import jarvis_tool\n'
        '@jarvis_tool(name="read_file", description="collides with built-in")\n'
        'def collide() -> str:\n'
        '    return "bad"\n',
        encoding="utf-8",
    )
    with pytest.raises(kit_lifecycle.KitLifecycleError) as exc_info:
        door.add_from_target(platform, str(bad_script), approved=True)
    assert exc_info.value.code == "tool_collision"

    # Pre-existing directory and precious user file MUST remain intact, while the newly copied colliding file is gone!
    assert existing_dir.is_dir()
    assert precious.is_file() and precious.read_text(encoding="utf-8") == "# precious user code\n"
    assert not (existing_dir / "my_tool.py").exists()

    # Control: when dest_dir did NOT exist before, rollback cleans up the empty directory too.
    fresh_bad = tmp_path / "fresh_bad.py"
    fresh_bad.write_text(
        'from iron_jarvis.kits.script_tools import jarvis_tool\n'
        '@jarvis_tool(name="read_file", description="collides")\n'
        'def collide2() -> str:\n'
        '    return "bad"\n',
        encoding="utf-8",
    )
    with pytest.raises(kit_lifecycle.KitLifecycleError):
        door.add_from_target(platform, str(fresh_bad), approved=True)
    assert not (script_tools.custom_tools_dir(home) / "fresh-bad").exists()


# =========================================================================== #
# 13. C3-D1 (P1 backend): POST /webhooks/{slug}/test detects missing Vault secret
# =========================================================================== #
def test_c3_d1_inbound_webhook_test_flags_missing_vault_secret(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    create_resp = client.post(
        "/webhooks",
        json={"slug": "missing-sec-hook", "direction": "inbound", "secret_name": "webhook_nonexistent_vault_secret"},
        headers=_auth_headers(),
    )
    assert create_resp.status_code == 200, create_resp.text

    test_missing = client.post("/webhooks/missing-sec-hook/test", headers=_auth_headers())
    assert test_missing.status_code == 200, test_missing.text
    body = test_missing.json()
    assert body["ok"] is False
    assert body["has_secret"] is False
    assert body["secret_missing"] is True
    assert "webhook_nonexistent_vault_secret" in body["error"]

    # Once the secret is stored in Vault, test passes green.
    platform.secrets.set("webhook_nonexistent_vault_secret", "live-signing-secret-value")
    test_ok = client.post("/webhooks/missing-sec-hook/test", headers=_auth_headers())
    assert test_ok.status_code == 200, test_ok.text
    body_ok = test_ok.json()
    assert body_ok["ok"] is True
    assert body_ok["has_secret"] is True
    assert body_ok["secret_missing"] is False


# =========================================================================== #
# 14. C3-A13 (P2): clear_expiry wired on HTTP rotate route and CLI tokens rotate
# =========================================================================== #
def test_c3_a13_rotate_external_token_clear_expiry_http_and_cli(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    home = Path(app.state.platform.config.home)
    client = TestClient(app)

    created = external_tokens.create_external_token(
        home, label="ExpTok", capabilities=["skills"], expires_in_days=1
    )
    tid = created["id"]
    # Advance the injected clock past expiry so the token is expired (no sleep).
    future_now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=5)
    monkeypatch.setattr(external_tokens, "_now_fn", lambda: future_now)

    # Rotating expired token without clear_expiry or expires_in_days fails 400.
    r_fail = client.post(f"/mcpserver/tokens/{tid}/rotate", json={}, headers=_auth_headers())
    assert r_fail.status_code == 400

    # Rotating with clear_expiry=True succeeds 200 and clears expires_at!
    r_ok = client.post(f"/mcpserver/tokens/{tid}/rotate", json={"clear_expiry": True}, headers=_auth_headers())
    assert r_ok.status_code == 200, r_ok.text
    data = r_ok.json()
    assert data["expires_at"] is None
    assert data["expired"] is False
    assert data["token"].startswith("ij_ext_")

    # CLI --clear-expiry sends {"clear_expiry": True}.
    seen_payloads: list[dict[str, Any]] = []

    def _fake_call(self, method, path, **kwargs):
        seen_payloads.append(dict(kwargs.get("json") or {}))
        return {"id": tid, "token": "ij_ext_cli_rotated"}

    monkeypatch.setattr(DaemonClient, "_call", _fake_call)
    runner = CliRunner()
    res = runner.invoke(cli_ext.tokens_app, ["rotate", tid, "--clear-expiry"])
    assert res.exit_code == 0, res.output
    assert seen_payloads == [{"clear_expiry": True}]


# =========================================================================== #
# 15. C3-A14 (P2): Codex legacy-SSE harness filter & connection.skipped wiring
# =========================================================================== #
def test_c3_a14_passthrough_harness_filter_in_route_cli_and_hosted_service(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.mcp_passthrough_to_harnesses = True
    platform.config.mcp_servers = [
        {"name": "legacy-sse", "transport": "sse", "url": "https://legacy.example.com/sse"},
        {"name": "modern-http", "transport": "http", "url": "https://modern.example.com/mcp"},
    ]
    client = TestClient(app)

    # GET /plugins/passthrough-preview?harness=codex skips legacy-sse, keeps modern-http.
    r_codex = client.get("/plugins/passthrough-preview?harness=codex", headers=_auth_headers())
    assert r_codex.status_code == 200, r_codex.text
    d_codex = r_codex.json()
    assert [s["name"] for s in d_codex["included"]] == ["modern-http"]
    assert any(s["name"] == "legacy-sse" for s in d_codex["skipped"])

    # GET /plugins/passthrough-preview?harness=claude-code includes both!
    r_claude = client.get("/plugins/passthrough-preview?harness=claude-code", headers=_auth_headers())
    assert r_claude.status_code == 200
    assert sorted(s["name"] for s in r_claude.json()["included"]) == ["legacy-sse", "modern-http"]

    # CLI --harness forwards harness query param.
    seen_paths: list[str] = []

    def _fake_call(self, method, path, **kwargs):
        seen_paths.append(path)
        return {"enabled": True, "included": [], "skipped": []}

    monkeypatch.setattr(DaemonClient, "_call", _fake_call)
    runner = CliRunner()
    cli_res = runner.invoke(cli_ext.plugins_app, ["passthrough-preview", "--harness", "codex"])
    assert cli_res.exit_code == 0, cli_res.output
    assert any("harness=codex" in p for p in seen_paths)

    # Behavioral test through HostedService._start_process:
    # 1) Codex with legacy-sse + modern-http -> passes harness="codex", spawns argv with
    #    modern-http only, and emits a notice naming legacy-sse!
    # 2) Codex with ONLY legacy-sse and want_jarvis=False -> STILL emits the notice!
    from iron_jarvis.hosted import hostlink as hosted_hl
    from iron_jarvis.hosted import service as hosted_service

    svc = hosted_service.HostedService(platform)
    emitted: list[dict[str, Any]] = []
    spawned_argvs: list[list[str]] = []

    class _FakeProc:
        def __init__(self, argv, env=None, cwd=None, name="", ends_left_behind=False):
            spawned_argvs.append(list(argv))

        def start(self, loop, on_message, on_exit):
            return None

    class _FakeDriver:
        def argv(self, session_id="", resume=False):
            return []

        async def open(self, session_id="", resume=False):
            return None

        def on_message(self, obj):
            return None

    async def _run_start(live_obj, row_obj):
        async with live_obj.lock:
            await svc._start_process(live_obj, row_obj, ["codex"])

    monkeypatch.setattr(hosted_hl, "enabled", lambda: False)
    monkeypatch.setattr(hosted_service, "HarnessProcess", _FakeProc)
    monkeypatch.setattr(svc, "_new_driver", lambda *a, **kw: _FakeDriver())
    monkeypatch.setattr(svc, "_emit", lambda _live, ev: emitted.append(dict(ev)))

    row1 = hosted_store.create(platform.engine, harness="codex", folder=str(tmp_path), title="CodexMixed")
    live1 = hosted_service.LiveSession(row1.id, "codex", hosted_service.EventLog(platform.config.home, row1.id))
    svc.live[row1.id] = live1
    asyncio.run(_run_start(live1, row1))
    assert spawned_argvs and any("modern-http" in tok for tok in spawned_argvs[-1])
    assert not any("legacy-sse" in tok for tok in spawned_argvs[-1])
    assert any(
        ev.get("type") == "notice" and "legacy-sse" in str(ev.get("text") or "")
        for ev in emitted
    ), f"Expected Codex legacy-SSE skip notice, got: {emitted}"

    # Case 2: legacy-sse is the ONLY configured server (passthrough_servers=[] and want_jarvis=False).
    emitted.clear()
    spawned_argvs.clear()
    platform.config.mcp_servers = [
        {"name": "legacy-sse", "transport": "sse", "url": "https://legacy.example.com/sse"},
    ]
    row2 = hosted_store.create(platform.engine, harness="codex", folder=str(tmp_path), title="CodexOnlySse")
    live2 = hosted_service.LiveSession(row2.id, "codex", hosted_service.EventLog(platform.config.home, row2.id))
    svc.live[row2.id] = live2
    asyncio.run(_run_start(live2, row2))
    assert spawned_argvs and not any("legacy-sse" in tok for tok in spawned_argvs[-1])
    assert any(
        ev.get("type") == "notice" and "legacy-sse" in str(ev.get("text") or "")
        for ev in emitted
    ), f"Expected skip notice even when legacy-sse is the only server, got: {emitted}"


# =========================================================================== #
# 16. C3-A15 (P2): POST /mcp/servers/{name}/reload forwards reason, fix, sign_in
# =========================================================================== #
def test_c3_a15_mcp_reload_routes_forward_reason_fix_and_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    canned = {
        "ok": False,
        "tools_loaded": 0,
        "last_error": "HTTP 401 Unauthorized",
        "reason": "The extension requires OAuth sign-in.",
        "fix": "Click Sign in on the Extensions card.",
        "sign_in": {"needed": True, "company": "Notion"},
    }
    monkeypatch.setattr(mcp_tools_mod, "reload_pack", lambda *a, **kw: dict(canned))

    # 1) Route registered via daemon/routes/agents.py (_register_reload_mcp_route).
    # Default (no detail param) preserves the v1.229.0 3-key shape byte-for-byte.
    r_compat = client.post("/mcp/servers/notion/reload", headers=_auth_headers())
    assert r_compat.status_code == 200, r_compat.text
    assert r_compat.json() == {"ok": False, "tools_loaded": 0, "last_error": "HTTP 401 Unauthorized"}

    # With ?detail=1, reason, fix, and (when present) sign_in are forwarded.
    r1 = client.post("/mcp/servers/notion/reload?detail=1", headers=_auth_headers())
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["ok"] is False
    assert b1["reason"] == canned["reason"]
    assert b1["fix"] == canned["fix"]
    assert b1["sign_in"] == {"needed": True, "company": "Notion"}

    # When sign_in is absent, it is omitted cleanly while reason/fix stay present under ?detail=1.
    no_si = {k: v for k, v in canned.items() if k != "sign_in"}
    monkeypatch.setattr(mcp_tools_mod, "reload_pack", lambda *a, **kw: dict(no_si))
    r1b = client.post("/mcp/servers/notion/reload?detail=1", headers=_auth_headers())
    assert r1b.status_code == 200
    assert "sign_in" not in r1b.json()
    assert r1b.json()["reason"] == canned["reason"]
    assert r1b.json()["fix"] == canned["fix"]

    # 2) Fallback route registered directly in daemon/routes/agents_mcp.py (register_reload=None).
    sub_app = FastAPI()
    monkeypatch.setattr(
        agents_mcp,
        "_agents_mod",
        lambda: SimpleNamespace(reload_mcp_pack=lambda _d, _n: dict(canned)),
    )
    agents_mcp.register(sub_app, app.state.d, register_reload=None)
    sub_client = TestClient(sub_app)
    r2_compat = sub_client.post("/mcp/servers/notion/reload")
    assert r2_compat.status_code == 200, r2_compat.text
    assert r2_compat.json() == {"ok": False, "tools_loaded": 0, "last_error": "HTTP 401 Unauthorized"}
    r2 = sub_client.post("/mcp/servers/notion/reload?detail=1")
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["reason"] == canned["reason"]
    assert b2["fix"] == canned["fix"]
    assert b2["sign_in"] == {"needed": True, "company": "Notion"}
