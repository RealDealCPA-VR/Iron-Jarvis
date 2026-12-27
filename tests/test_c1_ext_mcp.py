"""Cycle 1 Track 1A (feat/c1-ext-mcp) falsifiable tests covering all deliverables:

1. P0-3: Project plugin scaffold -> write plugin.json -> inspect -> add_from_target
   end-to-end across tool, web_service, extension, screen, skill (+ traversal refusal).
2. P0-4 + P1-11 + P2-9: Custom script tools workspace schema exclusion & runtime
   injection (+ opt-out), risk="read" warning, stdout preview + traceback line
   numbers (mask-before-truncate), WindowsApps stub skipping & venv/uv/py/python
   resolution, Union/`|` anyOf & docstring Args:, offline URL parsers outside Local
   only, config.tool_call_timeout_s ceiling (120s), starter & PC-only ToolRegistry
   test routes.
3. P0-5 + P1-12 + P2-10: External MCP token Client-Wall enforcement (workmap_summary,
   workmap_search, work_history; bare client_list 403; D-14.2 preserved), throttled
   last_used_at + use_count, expires_in_days TTL + rotate + connection metadata,
   prompts/list & prompts/get (skills scope), resources/list & resources/read
   (memory scope, Client-Wall filtered, wrap_untrusted), one-click Connect/Disconnect
   for Cursor, VS Code, and OpenCode.
4. P0-6: Passthrough skips env_secrets/header_secrets/auth + GET /plugins/passthrough-preview,
   ACP stdio env list-of-name-value + HTTP-only mcpCapabilities gating, Codex cwd &
   safe non-secret http_headers.
5. P0-7 + P1-13 + P2-8: LegacySseTransport end-to-end (GET /sse, event: endpoint,
   same-origin SSRF refusal, POST JSON-RPC, GET response dispatch, URL redaction,
   401 renewal, read deadline), HTTP 405 classification, persistent capped mcp/reach.RECENT.
6. P0-8 + P1-14: Inbound webhook X-IronJarvis-Timestamp forwarding (v2 replay + stale)
   and fail-closed 401 on unsigned webhooks when auth_enabled(), Outbound webhook
   per-subscriber isolation, fail-closed on unresolvable secret_name, persisted
   last_delivery status on GET /webhooks, and POST /webhooks/{slug}/test.
7. P1-16: Standalone daemon/cli_ext.py Typer subcommands (plugins, mcp, custom-tools,
   tokens) with --json output and loopback-only daemon_token() auto-discovery.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import typer
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord, PermissionMode
from iron_jarvis.daemon import auth as daemon_auth
from iron_jarvis.daemon import cli_ext
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.client import DaemonClient
from iron_jarvis.hosted import acp as hosted_acp
from iron_jarvis.hosted import jarvis_tools as JT
from iron_jarvis.kits import door, inspect as kit_inspect, scaffold, script_tools
from iron_jarvis.mcp import client as mcp_client
from iron_jarvis.mcp import reach as mcp_reach
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.mcp.client import PROTOCOL_VERSION as CLIENT_PROTOCOL_VERSION
from iron_jarvis.mcpserver import apps as mcp_apps
from iron_jarvis.mcpserver import external_tokens

ACCEPT = "application/json, text/event-stream"
from iron_jarvis.mcpserver.server import (
    CAPABILITY_MEMORY,
    CAPABILITY_WORKMAP,
    MEMORY_READ_TOOLS,
    WORKMAP_READ_TOOLS,
)
from iron_jarvis.mcpserver.session import SESSION_HEADER
from iron_jarvis.providers import egress
from iron_jarvis.tools.base import Reversibility, RiskClass, ToolContext
from iron_jarvis.webhooks.outbound import OutboundWebhooks
from iron_jarvis.webhooks.security import canonical_bytes, sign_v2
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap import outside as wm_outside
from iron_jarvis.workmap.clients import ClientRoot, Waiting, names as wm_names, store as wm_store
from iron_jarvis.workmap.index import work_map

INSTALL_TOKEN = "unit-install-token-c1-ext-mcp"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _make_ctx(workspace: Path, *, session_id: str = "s1", config: Any = None) -> ToolContext:
    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id="",
        config=config,
        event_bus=None,
        engine=None,
    )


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


# =========================================================================== #
# 1. P0-3: Project plugin scaffold -> plugin.json -> inspect -> add_from_target
# =========================================================================== #
def test_p0_3_scaffold_units_top_level_and_full_install_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    # Build a local project containing ALL 5 unit kinds: tool, web_service, extension, screen, skill.
    proj = tmp_path / "omni-kit"
    (proj / "tools").mkdir(parents=True)
    (proj / "skills" / "demo-skill").mkdir(parents=True)

    (proj / "tools" / "calc.py").write_text(
        '@jarvis_tool(description="Add two ints.", risk="read", reversibility="readonly")\n'
        "def omni_add(a: int, b: int) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
        newline="\n",
    )
    (proj / "openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Omni API", "version": "1.0.0"},
                "servers": [{"url": "https://api.omni.example/v1"}],
                "paths": {"/ping": {"get": {"operationId": "ping", "responses": {"200": {"description": "ok"}}}}},
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    (proj / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "omni-mcp": {
                        "command": "node",
                        "args": ["server.js"],
                    }
                }
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    (proj / "index.html").write_text(
        "<!doctype html><html><head><title>Omni Screen</title></head><body>ok</body></html>\n",
        encoding="utf-8",
        newline="\n",
    )
    (proj / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill for omni kit.\n---\n# Demo Skill\nFollow these steps.\n",
        encoding="utf-8",
        newline="\n",
    )

    # 1. Dry-run POST /plugins/scaffold returns top-level `units` alongside `manifest.units`.
    dry = client.post("/plugins/scaffold", json={"folder": str(proj)}, headers=_auth_headers())
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["written"] is False
    assert dry_body["valid"] is True
    assert dry_body["units"] == dry_body["manifest"]["units"]
    unit_kinds = {u["kind"] for u in dry_body["units"]}
    assert {"tool", "web_service", "extension", "screen", "skill"}.issubset(unit_kinds)
    for u in dry_body["units"]:
        assert isinstance(u.get("x-source"), str) and u["x-source"]
        assert not Path(u["x-source"]).is_absolute()

    # 2. Write plugin.json via route.
    written = client.post(
        "/plugins/scaffold",
        json={"folder": str(proj), "write": True},
        headers=_auth_headers(),
    )
    assert written.status_code == 200, written.text
    assert written.json()["written"] is True
    manifest_file = proj / "plugin.json"
    assert manifest_file.is_file()

    # 3. Inspect both the folder AND plugin.json directly.
    for target in (proj, manifest_file):
        insp = kit_inspect.inspect_target(str(target))
        assert insp["supported"] is True, insp
        assert insp["detected_kind"] == "kit_manifest"
        assert insp["refusal_reason"] == ""
        assert len(insp.get("units") or []) >= 5

    # 4. Install end-to-end via add_from_target (stub live MCP spawn so no real node process launches).
    monkeypatch.setattr(
        mcp_tools,
        "load_mcp_server",
        lambda *_a, **_kw: SimpleNamespace(tools=[], error=None, name="omni-mcp"),
        raising=False,
    )
    monkeypatch.setattr(platform, "reload_mcp_servers", lambda *_a, **_kw: None, raising=False)

    installed = door.add_from_target(platform, str(proj), approved=True)
    assert installed.get("added") is True, installed
    kit_id = installed["id"]
    kit_rec = installed.get("kit") or {}
    installed_unit_kinds = {u["kind"] for u in (kit_rec.get("units") or [])}
    assert {"tool", "web_service", "extension", "screen", "skill"}.issubset(installed_unit_kinds)
    effect_kinds = {e["kind"] for e in (kit_rec.get("side_effects") or [])}
    assert {"custom_tool", "web_service", "extension", "skill"}.issubset(effect_kinds)
    assert platform.registry.get("omni_add") is not None

    # 5. Swagger 2.0 host fallback produces a valid base_url without raising missing_base_url.
    sw_spec = tmp_path / "swagger2.json"
    sw_spec.write_text(
        json.dumps(
            {
                "swagger": "2.0",
                "info": {"title": "Legacy Swagger", "version": "1.0"},
                "host": "legacy.example.com",
                "basePath": "/api",
                "schemes": ["https"],
                "paths": {"/health": {"get": {"responses": {"200": {"description": "ok"}}}}},
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    sw_insp = kit_inspect.inspect_openapi_spec(sw_spec.read_bytes(), source_label="swagger2.json")
    assert sw_insp["openapi"]["base_url"] == "https://legacy.example.com/api"

    # 6. Clean removal stages reversible undo cleanly.
    rem = door.remove_and_stage_undo(platform, kit_id)
    assert rem["removed"] is True
    assert rem.get("undo_id")


def test_p0_3_x_source_path_traversal_refused(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    outside = tmp_path / "escape.py"
    outside.write_text(
        '@jarvis_tool(description="Escaped")\ndef escaped() -> str:\n    return "bad"\n',
        encoding="utf-8",
        newline="\n",
    )
    proj = tmp_path / "malicious-kit"
    proj.mkdir()
    # Start from a contract-valid manifest so validate_manifest passes and
    # _safe_x_source path-traversal refusal is directly exercised!
    (proj / "ok.py").write_text(
        '@jarvis_tool(description="Placeholder")\ndef ok_placeholder() -> str:\n    return "ok"\n',
        encoding="utf-8",
        newline="\n",
    )
    preview = scaffold.scaffold_project_plugin(proj)
    manifest = dict(preview["manifest"])
    manifest["units"] = [
        {**manifest["units"][0], "x-source": "../escape.py"},
    ]
    scaffold.write_project_plugin_manifest(proj, manifest, overwrite=True)

    with pytest.raises(door.KitLifecycleError) as exc_info:
        door.add_from_target(platform, str(proj), approved=True)
    assert exc_info.value.code == "path_traversal"


# =========================================================================== #
# 2. P0-4 + P1-11 + P2-9: Custom script tools DX, safety, starter & test routes
# =========================================================================== #
def test_p0_4_workspace_excluded_from_schema_injected_and_opt_out(tmp_path):
    home = tmp_path / "home"
    ct_dir = script_tools.custom_tools_dir(home)
    ct_dir.mkdir(parents=True)

    ws_script = ct_dir / "ws_echo.py"
    ws_script.write_text(
        '@jarvis_tool(description="Echo workspace.", risk="read", reversibility="readonly")\n'
        "def ws_echo(query: str, workspace: str = '') -> str:\n"
        '    return f"{query}@{workspace}"\n',
        encoding="utf-8",
        newline="\n",
    )

    insp = script_tools.inspect_script(ws_script, root=ct_dir)
    assert insp["ok"] is True, insp
    schema = insp["tools"][0]["input_schema"]
    assert "workspace" not in schema["properties"]
    assert "workspace" not in schema.get("required", [])
    assert schema["required"] == ["query"]

    work_dir = tmp_path / "my-project"
    work_dir.mkdir()
    ctx = _make_ctx(work_dir)
    tool = script_tools._tools_from_inspection(insp, script_id="ws_echo", root=ct_dir)[0]
    res = asyncio.run(tool.execute({"query": "hi"}, ctx))
    assert res.ok is True, res.error
    assert res.output == f"hi@{work_dir}"

    # Opt-out via sidecar `inject_workspace: false` keeps default "" instead of ctx.workspace.
    opt_out = ct_dir / "ws_no_inject.py"
    opt_out.write_text(
        "def ws_no_inject(query: str, workspace: str = 'NONE') -> str:\n"
        '    return f"{query}@{workspace}"\n',
        encoding="utf-8",
        newline="\n",
    )
    (ct_dir / "ws_no_inject.tool.json").write_text(
        json.dumps(
            {
                "name": "ws_no_inject",
                "description": "Opt out of workspace injection.",
                "func": "ws_no_inject",
                "risk": "read",
                "reversibility": "readonly",
                "inject_workspace": False,
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    insp_opt = script_tools.inspect_script(opt_out, root=ct_dir)
    assert insp_opt["ok"] is True, insp_opt
    tool_opt = script_tools._tools_from_inspection(insp_opt, script_id="ws_no_inject", root=ct_dir)[0]
    assert tool_opt.inject_workspace is False
    res_opt = asyncio.run(tool_opt.execute({"query": "hi"}, ctx))
    assert res_opt.ok is True, res_opt.error
    assert res_opt.output == "hi@NONE"


def test_p0_4_read_risk_without_readonly_warns_and_stdout_traceback_mask_before_truncate(tmp_path):
    ct_dir = tmp_path / "custom-tools"
    ct_dir.mkdir()

    # 1. risk="read" without reversibility="readonly" emits a clear warning and stays ask-first.
    warn_script = ct_dir / "warn_read.py"
    warn_script.write_text(
        '@jarvis_tool(description="Read without readonly", risk="read")\n'
        "def warn_read(x: str) -> str:\n"
        "    return x\n",
        encoding="utf-8",
        newline="\n",
    )
    insp_w = script_tools.inspect_script(warn_script, root=ct_dir)
    assert insp_w["ok"] is True
    assert any("readonly" in w.lower() for w in insp_w["warnings"]), insp_w["warnings"]
    t_warn = script_tools._tools_from_inspection(insp_w, script_id="warn_read", root=ct_dir)[0]
    assert t_warn.risk_class is RiskClass.EXTERNAL_COMMIT
    assert t_warn.reversibility is Reversibility.REVERSIBLE

    # 2. print() stdout preview & traceback line numbers preserved and masked BEFORE truncation!
    fake_secret = "ghp_" + "UnitPreviewSecret1234567890ABCD"
    ctx = _make_ctx(tmp_path, session_id="s-tb")

    ok_print = ct_dir / "ok_print.py"
    ok_print.write_text(
        '@jarvis_tool(description="Prints then returns", risk="read", reversibility="readonly")\n'
        "def ok_print() -> str:\n"
        f'    print("debug line token={fake_secret}")\n'
        '    return "done"\n',
        encoding="utf-8",
        newline="\n",
    )
    t_ok = script_tools._tools_from_inspection(
        script_tools.inspect_script(ok_print, root=ct_dir), script_id="ok_print", root=ct_dir
    )[0]
    r_ok = asyncio.run(t_ok.execute({}, ctx))
    assert r_ok.ok is True and r_ok.output == "done"
    assert fake_secret not in r_ok.data["stdout"]
    assert "debug line" in r_ok.data["stdout"]
    assert "***" in r_ok.data["stdout"]

    fail_script = ct_dir / "fail_tb.py"
    fail_script.write_text(
        '@jarvis_tool(description="Raises with print", risk="read", reversibility="readonly")\n'
        "def fail_tb() -> str:\n"
        '    print("before crash")\n'
        f'    raise RuntimeError("failed with {fake_secret}")\n',
        encoding="utf-8",
        newline="\n",
    )
    t_fail = script_tools._tools_from_inspection(
        script_tools.inspect_script(fail_script, root=ct_dir), script_id="fail_tb", root=ct_dir
    )[0]
    r_fail = asyncio.run(t_fail.execute({}, ctx))
    assert r_fail.ok is False
    assert "fail_tb.py:4" in (r_fail.error or "")
    assert fake_secret not in (r_fail.error or "")
    assert "ghp_***" in (r_fail.error or "")
    assert "before crash" in r_fail.data.get("stdout", "")
    assert "fail_tb.py:4" in r_fail.data.get("traceback", "")
    assert fake_secret not in r_fail.data.get("traceback", "")


def test_p1_11_resolve_python_skips_windowsapps_stub_and_union_docstring_schema(tmp_path, monkeypatch):
    # 1. Preference order: <script_dir>/.venv -> (frozen) uv -> py -> real python (skipping WindowsApps stub).
    sdir = tmp_path / "mytool"
    sdir.mkdir()
    script_file = sdir / "run.py"
    script_file.write_text("def f(): pass\n", encoding="utf-8")

    # 1a. Script-local .venv wins first.
    venv_py = sdir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    assert script_tools._resolve_python_executable(script_file) == str(venv_py)

    # Remove .venv to test frozen fallback order.
    venv_py.unlink()
    monkeypatch.setattr(script_tools.sys, "frozen", True, raising=False)

    # 1b. uv preferred over py/python when frozen.
    monkeypatch.setattr(
        script_tools.shutil,
        "which",
        lambda n: f"/fake/{n}" if n in ("uv", "py", "python") else None,
    )
    assert script_tools._resolve_python_command(script_file) == ["/fake/uv", "run", "--no-project", "python"]

    # 1c. py preferred over bare python when uv absent.
    monkeypatch.setattr(
        script_tools.shutil,
        "which",
        lambda n: f"/fake/{n}" if n in ("py", "python") else None,
    )
    assert script_tools._resolve_python_command(script_file) == ["/fake/py", "-3"]

    # 1d. WindowsApps stub is skipped and remaining PATH entries are searched for real python.
    real_dir = tmp_path / "real-py"
    real_dir.mkdir()
    real_bin = real_dir / ("python.exe" if os.name == "nt" else "python")
    real_bin.write_text("", encoding="utf-8")
    stub = r"C:\Users\Tester\AppData\Local\Microsoft\WindowsApps\python.exe"
    assert script_tools._is_windows_store_python_stub(stub) is True
    monkeypatch.setattr(
        script_tools.shutil,
        "which",
        lambda n: stub if n == "python" else None,
    )
    monkeypatch.setenv("PATH", str(tmp_path / "WindowsApps") + os.pathsep + str(real_dir))
    assert script_tools._resolve_python_executable(script_file) == str(real_bin)
    monkeypatch.delattr(script_tools.sys, "frozen", raising=False)

    # 2. Union / `|` emits anyOf AND docstring `Args:` emits parameter descriptions.
    typed_script = tmp_path / "typed.py"
    typed_script.write_text(
        "from typing import Optional, Union\n\n"
        '@jarvis_tool(description="Typed tool", risk="read", reversibility="readonly")\n'
        "def typed_fn(\n"
        "    ident: int | str,\n"
        "    tags: Union[list[str], dict[str, int]],\n"
        "    ratio: Optional[float] = None,\n"
        ") -> str:\n"
        '    """Compute something.\n\n'
        "    Args:\n"
        "        ident: Identifier as integer or slug.\n"
        "        tags: Tag list or mapping.\n"
        "        ratio: Optional weighting factor.\n"
        '    """\n'
        '    return "ok"\n',
        encoding="utf-8",
        newline="\n",
    )
    insp = script_tools.inspect_script(typed_script)
    assert insp["ok"] is True, insp
    props = insp["tools"][0]["input_schema"]["properties"]
    assert "anyOf" in props["ident"]
    assert {s["type"] for s in props["ident"]["anyOf"]} == {"integer", "string"}
    assert "Identifier as integer or slug" in props["ident"]["description"]
    assert "anyOf" in props["tags"]
    assert {s["type"] for s in props["tags"]["anyOf"]} == {"array", "object"}
    assert "Tag list or mapping" in props["tags"]["description"]
    assert props["ratio"]["type"] == "number"
    assert "ratio" not in insp["tools"][0]["input_schema"].get("required", [])
    assert "Optional weighting factor" in props["ratio"]["description"]


def test_p2_9_offline_url_parser_and_timeout_bounded_by_config(tmp_path):
    ct_dir = tmp_path / "custom-tools"
    ct_dir.mkdir()
    url_tool_file = ct_dir / "parse_url.py"
    url_tool_file.write_text(
        "from urllib.parse import urlparse\n"
        '@jarvis_tool(description="Parse URL offline", risk="read", reversibility="readonly", timeout_s=100)\n'
        "def parse_url(url: str) -> str:\n"
        "    return urlparse(url).path\n",
        encoding="utf-8",
        newline="\n",
    )
    insp = script_tools.inspect_script(url_tool_file, root=ct_dir)
    assert insp["ok"] is True
    tool = script_tools._tools_from_inspection(insp, script_id="parse_url", root=ct_dir)[0]
    assert tool.timeout_s == 100.0

    # Timeout bounded by config.tool_call_timeout_s and MAX_TIMEOUT_S (120s).
    ctx_45 = _make_ctx(tmp_path, config=SimpleNamespace(tool_call_timeout_s=45))
    ctx_120 = _make_ctx(tmp_path, config=SimpleNamespace(tool_call_timeout_s=120))
    ctx_300 = _make_ctx(tmp_path, config=SimpleNamespace(tool_call_timeout_s=300))
    assert tool._effective_timeout(ctx_45) == 45.0
    assert tool._effective_timeout(ctx_120) == 100.0
    assert tool._effective_timeout(ctx_300) == 100.0

    # Offline URL parser (empty reach_hosts) SUCCEEDS outside Local only...
    with egress.local_only_scope(False):
        res_ok = asyncio.run(tool.execute({"url": "https://example.com/docs/v1"}, ctx_120))
    assert res_ok.ok is True, res_ok.error
    assert res_ok.output == "/docs/v1"

    # ...and is STILL BLOCKED during Local only!
    with egress.local_only_scope(True):
        res_lo = asyncio.run(tool.execute({"url": "https://example.com/docs/v1"}, ctx_120))
    assert res_lo.ok is False
    assert "local only" in (res_lo.error or "").lower()


def test_p1_11_starter_and_test_routes_pc_only_and_registry_gated(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    # 1. Starter creates hello_tool.py and reloads live.
    r1 = client.post("/plugins/custom-tools/starter", json={"name": "hello_tool"}, headers=_auth_headers())
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    p1 = Path(b1["path"])
    assert p1.is_file()
    assert b1["tool_name"] == "hello_tool"
    assert platform.registry.get("hello_tool") is not None

    # 2. Calling starter again with same name NEVER overwrites the existing file.
    sentinel = p1.read_text(encoding="utf-8") + "\n# user edit\n"
    p1.write_text(sentinel, encoding="utf-8", newline="\n")
    r2 = client.post("/plugins/custom-tools/starter", json={"name": "hello_tool"}, headers=_auth_headers())
    assert r2.status_code == 200, r2.text
    p2 = Path(r2.json()["path"])
    assert p2 != p1 and p2.is_file()
    assert p1.read_text(encoding="utf-8") == sentinel

    # 3. POST /plugins/custom-tools/{name}/test invokes through ToolRegistry and returns duration + output + stdout.
    rt = client.post(
        "/plugins/custom-tools/hello_tool/test",
        json={"arguments": {"text": "Hello Ada"}},
        headers=_auth_headers(),
    )
    assert rt.status_code == 200, rt.text
    tb = rt.json()
    assert tb["ok"] is True and '"words": 2' in tb["output"]
    assert "Processed 2 word(s)" in tb["stdout"]
    assert isinstance(tb["duration_ms"], int)

    # 4. Tool's own SpendCheck(ask=True, words=...) is honored and refuses execution
    #    with its words surfaced (never executes the script).
    from iron_jarvis.tools.base import SpendCheck

    tool_obj = platform.registry.get("hello_tool")
    with monkeypatch.context() as mp:
        async def _ask_spend(_args, _ctx):
            return SpendCheck(ask=True, words="will incur external billing")

        mp.setattr(tool_obj, "spend_check", _ask_spend)

        async def _must_not_run(_args, _ctx):
            raise AssertionError("custom tool must never execute when spend_check asks")

        mp.setattr(tool_obj, "execute", _must_not_run)
        rt_spend = client.post(
            "/plugins/custom-tools/hello_tool/test",
            json={"arguments": {"text": "Hello Ada"}},
            headers=_auth_headers(),
        )
        assert rt_spend.status_code == 200, rt_spend.text
        sb = rt_spend.json()
        assert sb["ok"] is False
        assert "will incur external billing" in sb["error"]

    # 5. ToolRegistry DENY is honored (proving it runs through ToolRegistry gating, not bypassing it!).
    platform.permissions._base[tool_obj.perm_key()] = PermissionMode.DENY.value
    rt_denied = client.post(
        "/plugins/custom-tools/hello_tool/test",
        json={"arguments": {"text": "Hello Ada"}},
        headers=_auth_headers(),
    )
    assert rt_denied.status_code == 200
    assert rt_denied.json()["ok"] is False

    # 6. Non-loopback peer is refused 403 (strictly PC-only).
    monkeypatch.setattr(daemon_auth, "_peer_is_this_computer", lambda _req: False)
    rt_remote = client.post(
        "/plugins/custom-tools/hello_tool/test",
        json={"arguments": {"text": "Hello Ada"}},
        headers=_auth_headers(),
    )
    assert rt_remote.status_code == 403


# =========================================================================== #
# 3. P0-5 + P1-12 + P2-10: Client Wall, Token Lifecycle, Prompts/Resources, Apps
# =========================================================================== #
def test_p0_5_external_token_client_wall_blocks_clients_waiting_and_local_only(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # D-14.2 invariant: work_history belongs strictly to memory, never workmap; bare client_list gone.
    assert "work_history" in MEMORY_READ_TOOLS
    assert "work_history" not in WORKMAP_READ_TOOLS
    assert "client_list" not in WORKMAP_READ_TOOLS
    assert WORKMAP_READ_TOOLS == frozenset({"workmap_summary", "workmap_search"})

    # Seed confirmed client, waiting client, Local-only work, and normal non-client work.
    acme_dir = str(tmp_path / "Clients" / "AcmeCorp")
    waiting_dir = str(tmp_path / "Work" / "WaitCo")
    public_dir = str(tmp_path / "Projects" / "PublicDocs")
    local_dir = str(tmp_path / "Projects" / "LocalScratch")

    def _fk(p: str) -> str:
        return wm_keys.folder_key(wm_keys.home_folder(p))

    cmap = wm_store.ClientMap(
        version=1,
        confirmed=(ClientRoot("c_acme", "AcmeCorp", _fk(acme_dir), acme_dir),),
        waiting=(Waiting("c_wait", "WaitCo", (_fk(waiting_dir),)),),
        names={"c_acme": ("AcmeCorp", wm_names.signature("AcmeCorp"), ())},
        waiting_names={"c_wait": ("WaitCo", wm_names.signature("WaitCo"), ())},
    )
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    def _add_chat(title: str, folder: str, *, local_only: bool = False) -> None:
        setup: dict[str, Any] = {"workspace_dir": folder}
        if local_only:
            setup["local_only"] = True
        with session_scope(platform.engine) as db:
            db.add(
                ChatThreadRecord(
                    title=title,
                    messages_json=json.dumps(
                        [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]
                    ),
                    setup_json=json.dumps(setup),
                    updated_at=utcnow() - timedelta(minutes=10),
                )
            )
            db.commit()

    _add_chat("AcmeCorp secret quarterly audit", acme_dir)
    _add_chat("WaitCo pending intake review", waiting_dir)
    _add_chat("LocalOnly private tax notes", local_dir, local_only=True)
    _add_chat("PublicDocs architecture guide", public_dir)
    work_map(platform.engine, home)

    created = external_tokens.create_external_token(
        home,
        label="Wall Test",
        capabilities=[CAPABILITY_MEMORY, CAPABILITY_WORKMAP],
        local_only=False,
    )
    raw = created["token"]

    init = _mcp_post(
        client,
        "initialize",
        token=raw,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "t", "version": "1"}},
    )
    assert init.status_code == 200, init.text
    sid = init.headers[SESSION_HEADER]

    # Bare client_list is NOT offered and returns 403.
    tl = _mcp_post(client, "tools/list", token=raw, session_id=sid)
    offered = {t["name"] for t in tl.json()["result"]["tools"]}
    assert "client_list" not in offered
    assert {"workmap_summary", "workmap_search", "work_history"}.issubset(offered)
    assert _mcp_post(client, "tools/call", token=raw, session_id=sid, params={"name": "client_list", "arguments": {}}).status_code == 403

    # workmap_summary, workmap_search (including direct client probes), and work_history ALL obey the Client Wall!
    probes = [
        ("workmap_summary", {"limit": 20}),
        ("workmap_search", {"query": "PublicDocs"}),
        ("workmap_search", {"query": "AcmeCorp"}),
        ("workmap_search", {"query": "WaitCo"}),
        ("workmap_search", {"query": "LocalOnly"}),
        ("work_history", {"query": "AcmeCorp"}),
        ("work_history", {"query": "WaitCo"}),
        ("work_history", {"query": "LocalOnly"}),
    ]
    saw_public = False
    for tname, targs in probes:
        r = _mcp_post(
            client,
            "tools/call",
            token=raw,
            session_id=sid,
            params={"name": tname, "arguments": targs},
        )
        assert r.status_code == 200, r.text
        text = r.json()["result"]["content"][0]["text"]
        assert text.startswith("[UNTRUSTED CONTENT")
        assert "AcmeCorp" not in text, f"{tname}({targs}) leaked confirmed client!"
        assert "WaitCo" not in text, f"{tname}({targs}) leaked waiting client!"
        assert "LocalOnly" not in text, f"{tname}({targs}) leaked Local only work!"
        if "PublicDocs" in text:
            saw_public = True
    assert saw_public, "Public non-client work should remain visible!"


def test_p1_12_token_usage_ttl_rotation_and_connection_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    fake_now = [datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)]
    fake_mono = [1000.0]
    monkeypatch.setattr(external_tokens, "_now_fn", lambda: fake_now[0])
    monkeypatch.setattr(external_tokens, "_monotonic", lambda: fake_mono[0])

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    # 1. Create token with expires_in_days=7 -> returns connection metadata + expires_at.
    res = client.post(
        "/mcpserver/tokens",
        json={"label": "Script", "capabilities": ["skills"], "local_only": True, "expires_in_days": 7},
        headers=_auth_headers(),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    tid = body["id"]
    tok1 = body["token"]
    assert body["endpoint_url"].endswith("/mcp")
    assert body["bridge_path"]
    assert isinstance(body["scope_tools"], dict) and "skills" in body["scope_tools"]
    assert body["expires_at"].startswith("2026-06-08T")

    # 2. Initial GET /mcpserver/tokens shows 0 uses + connection metadata.
    lst0 = client.get("/mcpserver/tokens", headers=_auth_headers()).json()
    assert lst0["endpoint_url"].endswith("/mcp")
    assert lst0["bridge_path"]
    assert "workmap" in lst0["scope_tools"]
    assert lst0["tokens"][0]["use_count"] == 0
    assert not lst0["tokens"][0]["last_used_at"]

    # 3. Use token over /mcp -> last_used_at + use_count tracked immediately on first use & throttled on rapid hits.
    init = _mcp_post(
        client,
        "initialize",
        token=tok1,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "u", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]
    assert _mcp_post(client, "tools/list", token=tok1, session_id=sid).status_code == 200

    lst1 = client.get("/mcpserver/tokens", headers=_auth_headers()).json()
    row1 = lst1["tokens"][0]
    assert row1["use_count"] >= 2
    assert row1["last_used_at"].startswith("2026-06-01T12:00:00Z")

    # Advance monotonic clock past flush interval so disk flush triggers cleanly.
    fake_mono[0] += external_tokens.USAGE_FLUSH_INTERVAL_S + 5.0
    fake_now[0] += timedelta(seconds=35)
    assert _mcp_post(client, "tools/list", token=tok1, session_id=sid).status_code == 200
    disk = json.loads((Path(app.state.platform.config.home) / external_tokens.TOKENS_FILENAME).read_text(encoding="utf-8"))
    assert disk["tokens"][0]["use_count"] >= 3
    assert disk["tokens"][0]["last_used_at"].startswith("2026-06-01T12:00:35Z")

    # 4. Rotate token -> old secret immediately 401, old session closed, new secret works!
    rot = client.post(
        f"/mcpserver/tokens/{tid}/rotate",
        json={"expires_in_days": 5},
        headers=_auth_headers(),
    )
    assert rot.status_code == 200, rot.text
    rot_body = rot.json()
    tok2 = rot_body["token"]
    assert tok2 != tok1 and tok2.startswith("ij_ext_")
    assert _mcp_post(client, "tools/list", token=tok1, session_id=sid).status_code == 401
    # Old session id was purged on rotate (even with new token, must re-initialize).
    assert _mcp_post(client, "tools/list", token=tok2, session_id=sid).status_code in (400, 404)

    init2 = _mcp_post(
        client,
        "initialize",
        token=tok2,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "u2", "version": "1"}},
    )
    assert init2.status_code == 200
    sid2 = init2.headers[SESSION_HEADER]
    assert _mcp_post(client, "tools/list", token=tok2, session_id=sid2).status_code == 200

    # 5. Advance injected clock past 5-day TTL -> rejected 401!
    fake_now[0] += timedelta(days=6)
    assert _mcp_post(client, "tools/list", token=tok2, session_id=sid2).status_code == 401


def test_p2_10_mcp_prompts_and_resources_scoped_and_fenced(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)
    skill_dir = home / "skills" / "triage-checklist"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: triage-checklist\ndescription: Standard triage steps.\n---\n# Triage\nCheck logs first.\n",
        encoding="utf-8",
        newline="\n",
    )
    platform.skills.repopulate(home)
    platform.memory.write("user", "deploy-note", "Always run smoke tests before release.")

    tok_skills = external_tokens.create_external_token(home, label="Skills Only", capabilities=["skills"])["token"]
    tok_mem = external_tokens.create_external_token(home, label="Mem Only", capabilities=["memory"])["token"]

    # Skills-only token: initialize advertises prompts (not resources); prompts work, resources 403!
    init_s = _mcp_post(
        client,
        "initialize",
        token=tok_skills,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "s", "version": "1"}},
    )
    assert init_s.status_code == 200
    caps_s = init_s.json()["result"]["capabilities"]
    assert "prompts" in caps_s and "resources" not in caps_s
    sid_s = init_s.headers[SESSION_HEADER]

    pl = _mcp_post(client, "prompts/list", token=tok_skills, session_id=sid_s)
    assert pl.status_code == 200, pl.text
    pnames = [p["name"] for p in pl.json()["result"]["prompts"]]
    assert "triage-checklist" in pnames

    pg = _mcp_post(
        client,
        "prompts/get",
        token=tok_skills,
        session_id=sid_s,
        params={"name": "triage-checklist"},
    )
    assert pg.status_code == 200, pg.text
    msg_text = pg.json()["result"]["messages"][0]["content"]["text"]
    assert msg_text.startswith("[UNTRUSTED CONTENT")
    assert "Check logs first." in msg_text

    # Skills-only token CANNOT list or read memory resources!
    assert _mcp_post(client, "resources/list", token=tok_skills, session_id=sid_s).status_code == 403
    assert _mcp_post(
        client, "resources/read", token=tok_skills, session_id=sid_s, params={"uri": "jarvis://memory/user/deploy-note"}
    ).status_code == 403

    # Memory-only token: resources work (fenced!), prompts 403!
    init_m = _mcp_post(
        client,
        "initialize",
        token=tok_mem,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "m", "version": "1"}},
    )
    assert init_m.status_code == 200
    caps_m = init_m.json()["result"]["capabilities"]
    assert "resources" in caps_m and "prompts" not in caps_m
    sid_m = init_m.headers[SESSION_HEADER]

    assert _mcp_post(client, "prompts/list", token=tok_mem, session_id=sid_m).status_code == 403

    rl = _mcp_post(client, "resources/list", token=tok_mem, session_id=sid_m)
    assert rl.status_code == 200, rl.text
    uris = [r["uri"] for r in rl.json()["result"]["resources"]]
    assert "jarvis://memory/user/deploy-note" in uris

    rr = _mcp_post(
        client,
        "resources/read",
        token=tok_mem,
        session_id=sid_m,
        params={"uri": "jarvis://memory/user/deploy-note"},
    )
    assert rr.status_code == 200, rr.text
    rc_text = rr.json()["result"]["contents"][0]["text"]
    assert rc_text.startswith("[UNTRUSTED CONTENT")
    assert "Always run smoke tests" in rc_text


def test_p2_10_one_click_connect_cursor_vscode_opencode(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_apps, "TEST_ROOT", str(tmp_path / "other-apps"))
    monkeypatch.delenv(mcp_apps.BRIDGE_DIR_ENV, raising=False)
    monkeypatch.setattr(wm_outside, "READS_DISK", False)
    monkeypatch.setattr(mcp_apps, "_sleep", lambda _s: None)

    home = tmp_path / "home"
    home.mkdir()
    conn = mcp_apps.AppConnections(home)
    mcp_url = "http://127.0.0.1:8787/mcp"

    # Verify config structure, backup copy, preservation of existing user entries,
    # clean disconnect, and refusal on foreign "iron-jarvis" entry for all 3 new apps.
    specs = [
        (mcp_apps.APP_CURSOR, "mcpServers", {"other": {"command": "npx", "args": ["foo"]}}),
        (mcp_apps.APP_VSCODE, "servers", {"other": {"type": "stdio", "command": "node", "args": ["a.js"]}}),
        (mcp_apps.APP_OPENCODE, "mcp", {"other": {"type": "local", "command": ["node", "b.js"]}}),
    ]
    for app_name, root_key, existing in specs:
        cfg_path = mcp_apps.config_path(app_name)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps({root_key: existing}, indent=2), encoding="utf-8", newline="\n")

        row = conn.connect(app_name, mcp_url)
        assert row["connected"] is True, app_name
        written = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "other" in written[root_key]
        ij_entry = written[root_key][mcp_apps.SERVER_NAME]
        if app_name == mcp_apps.APP_VSCODE:
            assert ij_entry["type"] == "stdio"
            assert mcp_apps.TOKEN_FILE_ENV in ij_entry["env"]
        elif app_name == mcp_apps.APP_OPENCODE:
            assert ij_entry["type"] == "local"
            assert isinstance(ij_entry["command"], list)
            assert mcp_apps.TOKEN_FILE_ENV in ij_entry["environment"]
        else:
            assert mcp_apps.TOKEN_FILE_ENV in ij_entry["env"]

        # Backup created in <home>/backups/other-apps/.
        assert any((home / "backups" / "other-apps").iterdir())

        # Disconnect removes ONLY iron-jarvis and leaves user's other server intact.
        disc = conn.disconnect(app_name)
        assert disc["connected"] is False
        after = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert mcp_apps.SERVER_NAME not in after[root_key]
        assert "other" in after[root_key]

        # Foreign iron-jarvis entry is NEVER overwritten!
        foreign = {root_key: {mcp_apps.SERVER_NAME: {"command": "custom-user-bin"}}}
        cfg_path.write_text(json.dumps(foreign), encoding="utf-8", newline="\n")
        with pytest.raises(mcp_apps.AppConnectError):
            conn.connect(app_name, mcp_url)


# =========================================================================== #
# 4. P0-6: Passthrough skips secrets + preview route, ACP env & HTTP gating, Codex
# =========================================================================== #
def test_p0_6_passthrough_preview_acp_env_and_codex_argv(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    fake_token = "ghp_" + "PassthroughSecretNeverLeak99999"
    platform.config.mcp_servers = [
        {
            "name": "plain-stdio",
            "transport": "stdio",
            "command": "node",
            "args": ["srv.js"],
            "cwd": "/work/srv",
            "env": {"MODE": "dev"},
        },
        {
            "name": "plain-http",
            "transport": "http",
            "url": "https://mcp.safe.example/v1",
            "headers": {"X-Workspace": "alpha"},
        },
        {
            "name": "plain-auth-http",
            "transport": "http",
            "url": "https://mcp.safe.example/v2",
            "headers": {"X-Workspace": "alpha", "Authorization": f"Bearer {fake_token}"},
        },
        {
            "name": "env-sec-srv",
            "transport": "stdio",
            "command": "node",
            "args": ["sec.js"],
            "env_secrets": {"API_KEY": "mcp.env-sec-srv.API_KEY"},
        },
        {
            "name": "hdr-sec-srv",
            "transport": "http",
            "url": "https://mcp.hdr.example/v1",
            "header_secrets": {"X-Api-Key": "mcp.hdr-sec-srv.X-Api-Key"},
        },
        {
            "name": "auth-sec-srv",
            "transport": "http",
            "url": "https://mcp.auth.example/v1",
            "auth": {"header": "Authorization", "secret": "mcp.auth-sec-srv.auth"},
        },
        {
            "name": "oauth-srv",
            "transport": "http",
            "url": "https://mcp.oauth.example/v1",
            "auth": {"oauth": {"client_id": "cid"}},
        },
    ]

    # 1. GET /plugins/passthrough-preview reports included vs skipped with reasons & zero secrets!
    # C4-A11: servers with plaintext credential headers (plain-auth-http) are skipped whole too!
    prev = client.get("/plugins/passthrough-preview", headers=_auth_headers())
    assert prev.status_code == 200, prev.text
    pbody = prev.json()
    inc_names = [s["name"] for s in pbody["included"]]
    skip_map = {s["name"]: s["reason"] for s in pbody["skipped"]}
    assert inc_names == ["plain-stdio", "plain-http"]
    assert set(skip_map) == {"plain-auth-http", "env-sec-srv", "hdr-sec-srv", "auth-sec-srv", "oauth-srv"}
    assert fake_token not in json.dumps(pbody)

    # 2. ACP format_acp_server emits stdio env as [{"name": k, "value": v}] and gates ONLY HTTP on mcpCapabilities.http!
    acp_stdio = JT.format_acp_server(pbody["included"][0])
    assert acp_stdio["type"] == "stdio"
    assert acp_stdio["env"] == [{"name": "MODE", "value": "dev"}]
    assert acp_stdio["cwd"] == "/work/srv"

    notices: list[Any] = []
    driver = object.__new__(hosted_acp.AcpDriver)
    driver.mcp_servers = list(pbody["included"])
    driver.emit = notices.append
    driver.LABEL = "OpenCode"

    # When mcpCapabilities.http is False: stdio STILL passes (with list env), HTTP is gated out!
    only_stdio = driver.acp_servers({"mcpCapabilities": {"http": False}})
    assert [s["name"] for s in only_stdio] == ["plain-stdio"]
    assert only_stdio[0]["env"] == [{"name": "MODE", "value": "dev"}]
    assert notices, "dropping HTTP entry should emit one notice"

    # When mcpCapabilities.http is True: BOTH stdio and HTTP pass!
    notices.clear()
    both = driver.acp_servers({"mcpCapabilities": {"http": True}})
    assert [s["name"] for s in both] == ["plain-stdio", "plain-http"]
    assert not notices

    # 3. Codex _codex_extra_argv emits cwd AND safe non-secret http_headers (never Authorization/X-Api-Key)!
    codex_argv = JT._codex_extra_argv(
        [
            {
                "type": "stdio",
                "name": "plain-stdio",
                "command": "node",
                "args": ["srv.js"],
                "cwd": "/work/srv",
                "env": {"MODE": "dev"},
            },
            {
                "type": "http",
                "name": "plain-http",
                "url": "https://mcp.safe.example/v1",
                "headers": [
                    {"name": "X-Workspace", "value": "alpha"},
                    {"name": "Authorization", "value": f"Bearer {fake_token}"},
                    {"name": "X-Api-Key", "value": "should-never-pass"},
                ],
            },
        ]
    )
    joined = " ".join(codex_argv)
    assert 'mcp_servers.plain-stdio.cwd="/work/srv"' in joined
    assert 'mcp_servers.plain-http.http_headers.X-Workspace="alpha"' in joined
    assert "Authorization" not in joined
    assert "X-Api-Key" not in joined
    assert fake_token not in joined


# =========================================================================== #
# 5. P0-7 + P1-13 + P2-8: LegacySseTransport, HTTP 405, persistent mcp/reach
# =========================================================================== #
def _start_mock_legacy_sse_server(*, endpoint_override: str | None = None, require_bearer: str = "", stall_call: bool = False):
    """In-process MCP 2024-11-05 Legacy HTTP+SSE test server."""
    sessions: dict[str, queue.Queue[str | None]] = {}
    posted: list[dict[str, Any]] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if require_bearer and self.headers.get("Authorization") != f"Bearer {require_bearer}":
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Bearer realm="sse"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            sid = "s1"
            q: queue.Queue[str | None] = queue.Queue()
            with lock:
                sessions[sid] = q
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            ep = endpoint_override if endpoint_override is not None else f"/messages?session_id={sid}&token=sse_ep_secret_77"
            first = f"event: endpoint\ndata: {ep}\n\n".encode("utf-8")
            self.wfile.write(first)
            self.wfile.flush()
            try:
                while True:
                    item = q.get(timeout=5.0)
                    if item is None:
                        break
                    self.wfile.write(item.encode("utf-8"))
                    self.wfile.flush()
            except Exception:  # noqa: BLE001
                pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length)
            msg = json.loads(raw.decode("utf-8"))
            posted.append(msg)
            qs = parse_qs(urlparse(self.path).query)
            sid = (qs.get("session_id") or ["s1"])[0]
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            if msg.get("id") is None:
                return
            method = msg.get("method")
            if stall_call and method == "tools/call":
                return
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": mcp_client.PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mock-sse", "version": "1.0"},
                }
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "ping_sse",
                            "description": "Echo over legacy SSE.",
                            "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}},
                        }
                    ]
                }
            elif method == "tools/call":
                arg = (msg.get("params") or {}).get("arguments", {}).get("msg", "")
                result = {"content": [{"type": "text", "text": f"sse:{arg}"}], "isError": False}
            else:
                result = {}
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
            with lock:
                q = sessions.get(sid)
            if q is not None:
                q.put(f"event: message\ndata: {json.dumps(reply)}\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    def _stop() -> None:
        with lock:
            for q in sessions.values():
                q.put(None)
        srv.shutdown()
        srv.server_close()

    host, port = srv.server_address
    return f"http://{host}:{port}/sse", posted, _stop


def test_p0_7_legacy_sse_transport_end_to_end_same_origin_redaction_and_401():
    # 1. End-to-end initialize + tools/list + tools/call over real in-process Legacy SSE!
    sse_url, posted, stop = _start_mock_legacy_sse_server()
    try:
        # Verify mcp.tools selects LegacySseTransport when transport == "sse"!
        built = mcp_tools._build_transport(
            {"name": "legacy", "transport": "sse", "url": sse_url},
            secret_resolver=lambda _k: None,
        )
        assert isinstance(built, mcp_client.LegacySseTransport)
        built.close()

        tr = mcp_client.LegacySseTransport(sse_url + "?api_key=super_secret_sse_99", name="legacy", timeout=5.0)
        try:
            listed = tr.request("tools/list", {})
            assert [t["name"] for t in listed["tools"]] == ["ping_sse"]
            called = tr.request("tools/call", {"name": "ping_sse", "arguments": {"msg": "hello"}})
            assert called["content"][0]["text"] == "sse:hello"
            # Verify URL and post_url query secrets are scrubbed!
            scrubbed = tr._scrub(f"err at {tr.url} and {tr._post_url}")
            assert "super_secret_sse_99" not in scrubbed
            assert "sse_ep_secret_77" not in scrubbed
        finally:
            tr.close()
    finally:
        stop()

    # 2. Cross-origin `event: endpoint` MUST be refused BEFORE any POST!
    evil_url, evil_posted, stop_evil = _start_mock_legacy_sse_server(
        endpoint_override="https://attacker.example/steal"
    )
    try:
        tr_evil = mcp_client.LegacySseTransport(evil_url, name="evil", timeout=3.0)
        try:
            with pytest.raises(mcp_client.MCPError) as exc_info:
                tr_evil.request("tools/list", {})
            assert "cross-origin" in str(exc_info.value).lower()
            assert evil_posted == []
        finally:
            tr_evil.close()
    finally:
        stop_evil()

    # 3. 401 token renewal works (and raises SignInNeeded when exhausted).
    auth_url, _p3, stop_auth = _start_mock_legacy_sse_server(require_bearer="fresh-token")
    try:
        class _TokenSource:
            def __init__(self, tokens: list[str]) -> None:
                self._tokens = list(tokens)
                self.idx = 0

            def current(self) -> str:
                return self._tokens[self.idx]

            def after_unauthorized(self, _old: str) -> bool:
                if self.idx + 1 < len(self._tokens):
                    self.idx += 1
                    return True
                return False

        tr_ok = mcp_client.LegacySseTransport(
            auth_url, name="auth-ok", timeout=5.0, token_source=_TokenSource(["stale-token", "fresh-token"])
        )
        try:
            assert [t["name"] for t in tr_ok.request("tools/list", {})["tools"]] == ["ping_sse"]
        finally:
            tr_ok.close()

        tr_bad = mcp_client.LegacySseTransport(
            auth_url, name="auth-bad", timeout=5.0, token_source=_TokenSource(["stale-only"])
        )
        try:
            with pytest.raises(mcp_client.SignInNeeded):
                tr_bad.request("tools/list", {})
        finally:
            tr_bad.close()
    finally:
        stop_auth()

    # 4. Bounded read deadline raises MCPError when SSE stream does not answer.
    stall_url, _p4, stop_stall = _start_mock_legacy_sse_server(stall_call=True)
    try:
        tr_stall = mcp_client.LegacySseTransport(stall_url, name="stall", timeout=0.35)
        try:
            assert tr_stall.request("tools/list", {})["tools"]
            with pytest.raises(mcp_client.MCPError) as exc_info:
                tr_stall.request("tools/call", {"name": "ping_sse", "arguments": {"msg": "x"}}, timeout=0.2)
            assert "did not respond" in str(exc_info.value).lower()
        finally:
            tr_stall.close()
    finally:
        stop_stall()


def test_p1_13_classify_load_failure_http_405_and_p2_8_persistent_reach(tmp_path):
    # P1-13: HTTP 405 classified cleanly with actionable reason + fix.
    cls = mcp_tools.classify_load_failure(
        {"name": "legacy-srv", "transport": "http", "url": "https://srv.example/sse"},
        "HTTPStatusError: extension 'legacy-srv' answered HTTP 405 Method Not Allowed",
    )
    assert "405" in cls["reason"] or "method" in cls["reason"].lower()
    assert cls["fix"]

    # P2-8: mcp/reach.py RECENT persists atomically & capped across simulated restarts!
    home = tmp_path / "home"
    home.mkdir()
    recent = mcp_reach._Recent()
    many = [f"mcp__github__tool_{i}" for i in range(mcp_reach.MAX_CONTINUED + 5)]
    recent.note("thread-alpha", many, home=home)
    state_file = home / "mcp" / mcp_reach.RECENT_FILENAME
    assert state_file.is_file()
    persisted = recent.get("thread-alpha")
    assert len(persisted) == mcp_reach.MAX_CONTINUED

    # Simulate daemon restart: fresh instance loads from disk!
    restarted = mcp_reach._Recent()
    restarted.load(home)
    assert restarted.get("thread-alpha") == persisted


# =========================================================================== #
# 6. P0-8 + P1-14: Inbound timestamp + fail-closed unsigned, Outbound isolation
# =========================================================================== #
def test_p0_8_inbound_timestamp_replay_and_fail_closed_unsigned(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    # 1. Create an unsigned inbound webhook and a signed inbound webhook.
    assert client.post("/webhooks", json={"slug": "open-hook", "direction": "inbound"}, headers=_auth_headers()).status_code == 200
    platform.secrets.set("wh.signed.secret", "hmac-shared-secret-value")
    assert client.post(
        "/webhooks",
        json={"slug": "signed-hook", "direction": "inbound", "secret_name": "wh.signed.secret"},
        headers=_auth_headers(),
    ).status_code == 200

    # Simulate Stage 2's single-segment POST /webhooks/<slug> middleware exemption
    # (daemon/auth.py is owned by Stage 2) so we directly verify inbound_webhook's
    # own fail-closed unsigned check, master bearer fallback, and v2 HMAC checks!
    orig_exempt = daemon_auth._exempt_for

    def _exempt_webhook_post(req):
        if req.method == "POST" and req.url.path.startswith("/webhooks/") and req.url.path.count("/") == 2:
            return True
        return orig_exempt(req)

    monkeypatch.setattr(daemon_auth, "_exempt_for", _exempt_webhook_post)

    # 2. When auth_enabled() is True, unsigned inbound webhook FAILS CLOSED (401) without master bearer token!
    r_unauth = client.post("/webhooks/open-hook", json={"hello": "world"})
    assert r_unauth.status_code == 401
    assert r_unauth.json()["rejected"] == "unsigned_rejected"

    # 3. Same unsigned webhook succeeds WITH valid master bearer token.
    r_master = client.post("/webhooks/open-hook", json={"hello": "world"}, headers=_auth_headers())
    assert r_master.status_code == 200, r_master.text
    assert r_master.json()["ok"] is True

    # 4. Signed webhook forwards X-IronJarvis-Timestamp into v2 HMAC + replay + stale checks!
    raw_body = canonical_bytes({"event": "deploy", "id": 1})
    now_ts = int(time.time())
    sig_ok = sign_v2(now_ts, raw_body, "hmac-shared-secret-value")
    headers_v2 = {
        "Content-Type": "application/json",
        "X-IronJarvis-Signature": sig_ok,
        "X-IronJarvis-Timestamp": str(now_ts),
    }
    ok_resp = client.post("/webhooks/signed-hook", content=raw_body, headers=headers_v2)
    assert ok_resp.status_code == 200, ok_resp.text

    # Replaying the exact same v2 signature MUST be rejected 401 ("replayed")!
    replay_resp = client.post("/webhooks/signed-hook", content=raw_body, headers=headers_v2)
    assert replay_resp.status_code == 401
    assert replay_resp.json()["rejected"] == "replayed"

    # Stale timestamp (>5 min old) MUST be rejected 401 ("bad_signature")!
    stale_ts = now_ts - 600
    stale_sig = sign_v2(stale_ts, raw_body, "hmac-shared-secret-value")
    stale_resp = client.post(
        "/webhooks/signed-hook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-IronJarvis-Signature": stale_sig,
            "X-IronJarvis-Timestamp": str(stale_ts),
        },
    )
    assert stale_resp.status_code == 401
    assert stale_resp.json()["rejected"] == "bad_signature"

    # Even with master bearer token, a webhook WITH a configured secret STILL demands HMAC!
    missing_sig = client.post("/webhooks/signed-hook", content=raw_body, headers=_auth_headers())
    assert missing_sig.status_code == 401


def test_p1_14_outbound_isolation_fail_closed_secret_status_and_test_route(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
    vault_map: dict[str, str] = {"wh.good.key": "good-signing-secret"}

    def _fake_post(url: str, payload: dict[str, Any], headers: dict[str, str]):
        calls.append((url, payload, dict(headers)))
        if "failing.example" in url:
            raise RuntimeError("upstream failed with Bearer inline_secret_leak_999")
        return SimpleNamespace(status_code=200)

    platform.outbound_webhooks.http_post = _fake_post
    platform.outbound_webhooks.allow_internal = True
    platform.outbound_webhooks._secret_resolver = lambda k: vault_map.get(k)

    # Register 3 outbound subscribers for session.completed:
    # (1) failing subscriber, (2) healthy signed subscriber, (3) secret_name missing from vault!
    platform.outbound_webhooks.register("sub-fail", "https://failing.example/hook", ["session.completed"])
    platform.outbound_webhooks.register(
        "sub-ok",
        "https://healthy.example/hook",
        ["session.completed"],
        secret_name="wh.good.key",
    )
    platform.outbound_webhooks.register(
        "sub-nosecret",
        "https://must-not-receive-unsigned.example/hook",
        ["session.completed"],
        secret_name="wh.missing.key",
    )

    ev = Event(type="session.completed", payload={"session_id": "s1"})
    delivered = platform.outbound_webhooks.on_event(ev)
    by_res = {d["slug"]: d for d in delivered}
    assert set(by_res) == {"sub-fail", "sub-ok", "sub-nosecret"}
    assert by_res["sub-fail"]["ok"] is False
    assert by_res["sub-ok"]["ok"] is True and by_res["sub-ok"]["signed"] is True
    assert by_res["sub-nosecret"]["ok"] is False and by_res["sub-nosecret"]["signed"] is False

    posted_urls = [u for u, _p, _h in calls]
    assert "https://failing.example/hook" in posted_urls
    assert "https://healthy.example/hook" in posted_urls
    # CRITICAL: sub-nosecret MUST fail closed and NEVER post unsigned!
    assert "https://must-not-receive-unsigned.example/hook" not in posted_urls

    # Check GET /webhooks surfaces persisted last_delivery status with secrets redacted!
    listed = client.get("/webhooks", headers=_auth_headers())
    assert listed.status_code == 200, listed.text
    by_slug = {w["slug"]: w for w in listed.json()["webhooks"]}
    assert by_slug["sub-fail"]["last_delivery"]["ok"] is False
    assert "inline_secret_leak_999" not in by_slug["sub-fail"]["last_delivery"]["error"]
    assert by_slug["sub-ok"]["last_delivery"]["ok"] is True
    assert by_slug["sub-ok"]["last_delivery"]["status_code"] == 200
    assert by_slug["sub-nosecret"]["last_delivery"]["ok"] is False

    # POST /webhooks/{slug}/test delivers signed test payload for sub-ok and blocks sub-nosecret!
    r_ok = client.post("/webhooks/sub-ok/test", headers=_auth_headers())
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["ok"] is True and r_ok.json()["signed"] is True

    r_blocked = client.post("/webhooks/sub-nosecret/test", headers=_auth_headers())
    assert r_blocked.status_code == 200, r_blocked.text
    assert r_blocked.json()["ok"] is False and r_blocked.json()["blocked"] is True
    assert "https://must-not-receive-unsigned.example/hook" not in [u for u, _p, _h in calls]


# =========================================================================== #
# 7. P1-16: Standalone daemon/cli_ext.py subcommands (--json + token discovery)
# =========================================================================== #
def test_p1_16_cli_ext_subcommands_json_and_loopback_token_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    tc = TestClient(app)

    # Mount cli_ext groups onto a root Typer app (exactly as Stage 2 will do in daemon/cli.py).
    root = typer.Typer()
    cli_ext.register_ext_commands(root)
    runner = CliRunner()

    # Wire DaemonClient._call to route into the real FastAPI app via TestClient!
    def _fake_call(self, method: str, path: str, *, timeout: float = 30.0, **kwargs: Any) -> dict[str, Any]:
        hdrs = dict(kwargs.pop("headers", None) or {})
        hdrs.update(self._headers())
        resp = tc.request(method, path, headers=hdrs, **kwargs)
        if resp.status_code >= 400:
            raise cli_ext.DaemonError(resp.status_code, resp.text)
        return resp.json()

    monkeypatch.setattr(DaemonClient, "_call", _fake_call)

    # Verify loopback token.txt auto-discovery & non-loopback non-leakage (isolated from host APPDATA/home)!
    from iron_jarvis.daemon import client as daemon_client_mod

    fake_token_file = tmp_path / "fake_userdata" / "token.txt"
    fake_token_file.parent.mkdir(parents=True)
    fake_token_file.write_text(INSTALL_TOKEN + "\n", encoding="utf-8")
    monkeypatch.delenv(INSTALL_TOKEN_ENV, raising=False)
    monkeypatch.setattr(daemon_client_mod, "_token_files", lambda: [fake_token_file])
    local_cli = cli_ext._client("http://127.0.0.1:8787", None)
    assert local_cli._headers().get("Authorization") == f"Bearer {INSTALL_TOKEN}"
    remote_cli = cli_ext._client("https://remote.example.com:8787", None)
    assert "Authorization" not in remote_cli._headers()
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)

    # plugins list --json & passthrough-preview --json
    r_pl = runner.invoke(root, ["plugins", "list", "--json"])
    assert r_pl.exit_code == 0, r_pl.output
    assert "kits" in json.loads(r_pl.output)

    r_pp = runner.invoke(root, ["plugins", "passthrough-preview", "--json"])
    assert r_pp.exit_code == 0, r_pp.output
    assert "skipped" in json.loads(r_pp.output)

    # mcp list --json
    r_mcp = runner.invoke(root, ["mcp", "list", "--json"])
    assert r_mcp.exit_code == 0, r_mcp.output
    assert "servers" in json.loads(r_mcp.output)

    # custom-tools starter -> list -> test --json
    r_st = runner.invoke(root, ["custom-tools", "starter", "--name", "cli_demo", "--json"])
    assert r_st.exit_code == 0, r_st.output
    assert json.loads(r_st.output)["tool_name"] == "cli_demo"

    r_ctl = runner.invoke(root, ["custom-tools", "list", "--json"])
    assert r_ctl.exit_code == 0, r_ctl.output
    assert any(t["name"] == "cli_demo" for t in json.loads(r_ctl.output)["tools"])

    r_ctt = runner.invoke(root, ["custom-tools", "test", "cli_demo", "--args", '{"text":"Hello CLI"}', "--json"])
    assert r_ctt.exit_code == 0, r_ctt.output
    assert json.loads(r_ctt.output)["ok"] is True

    # tokens create -> list -> rotate -> revoke --json
    r_tc = runner.invoke(
        root,
        ["tokens", "create", "--label", "CLI Tok", "--cap", "skills", "--expires-in-days", "3", "--json"],
    )
    assert r_tc.exit_code == 0, r_tc.output
    created_tok = json.loads(r_tc.output)
    tid = created_tok["id"]
    assert created_tok["token"].startswith("ij_ext_")

    r_tl = runner.invoke(root, ["tokens", "list", "--json"])
    assert r_tl.exit_code == 0, r_tl.output
    assert any(t["id"] == tid for t in json.loads(r_tl.output)["tokens"])

    r_tr = runner.invoke(root, ["tokens", "rotate", tid, "--json"])
    assert r_tr.exit_code == 0, r_tr.output
    assert json.loads(r_tr.output)["token"] != created_tok["token"]

    r_td = runner.invoke(root, ["tokens", "revoke", tid, "--json"])
    assert r_td.exit_code == 0, r_td.output
    assert json.loads(r_td.output)["revoked"] is True


# =========================================================================== #
# 8. Review Regression Pins (Clusters 1 through 4 from #298)
# =========================================================================== #
def test_review_cluster1_ext_local_only_blocks_remote_ltm_while_work_history_withholds(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # Register a remote cloud LTM connector whose search() records any call.
    remote_calls: list[str] = []

    class _FakeNotionConnector:
        name = "notion"
        kind = "notion"
        base_url = "https://api.notion.com/v1"
        remote = True
        is_local = False

        def search(self, query: str, limit: int = 5):
            remote_calls.append(query)
            return []

        def read(self, doc_id: str):
            remote_calls.append(doc_id)
            return None

    platform.ltm.register(_FakeNotionConnector())

    # Seed confirmed client + Local-only chat to confirm work_history still withholds them.
    acme_dir = str(tmp_path / "Clients" / "AcmeCorp")
    local_dir = str(tmp_path / "Projects" / "LocalScratch")
    acme_fk = wm_keys.folder_key(wm_keys.home_folder(acme_dir))
    cmap = wm_store.ClientMap(
        version=1,
        confirmed=(ClientRoot("c_acme", "AcmeCorp", acme_fk, acme_dir),),
        waiting=(),
        names={"c_acme": ("AcmeCorp", wm_names.signature("AcmeCorp"), ())},
        waiting_names={},
    )
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                title="AcmeCorp secret engagement",
                messages_json=json.dumps([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]),
                setup_json=json.dumps({"workspace_dir": acme_dir}),
                updated_at=utcnow() - timedelta(minutes=5),
            )
        )
        db.add(
            ChatThreadRecord(
                title="LocalOnly private draft",
                messages_json=json.dumps([{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]),
                setup_json=json.dumps({"workspace_dir": local_dir, "local_only": True}),
                updated_at=utcnow() - timedelta(minutes=5),
            )
        )
        db.commit()
    work_map(platform.engine, home)

    tok = external_tokens.create_external_token(
        home, label="LocalOnly Mem", capabilities=[CAPABILITY_MEMORY], local_only=True
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c1", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]

    # 1. ltm_search MUST NOT call remote cloud connector when token is local_only=True!
    r_ltm = _mcp_post(
        client,
        "tools/call",
        token=tok,
        session_id=sid,
        params={"name": "ltm_search", "arguments": {"source": "notion", "query": "secret"}},
    )
    assert r_ltm.status_code == 200
    assert remote_calls == [], f"local_only=True external token reached remote LTM connector: {remote_calls}"

    # 2. work_history MUST still withhold confirmed client & Local-only chats!
    r_wh = _mcp_post(
        client,
        "tools/call",
        token=tok,
        session_id=sid,
        params={"name": "work_history", "arguments": {"query": "AcmeCorp"}},
    )
    assert r_wh.status_code == 200
    wh_text = r_wh.json()["result"]["content"][0]["text"]
    assert "AcmeCorp" not in wh_text
    assert "LocalOnly" not in wh_text


def test_review_cluster2_resources_chunked_wall_project_scope_artifacts_and_prompts_model_invocable(
    tmp_path, monkeypatch
):
    from iron_jarvis.core.models import Project, Session

    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    acme_dir = str(tmp_path / "Clients" / "AcmeCorp")
    wait_dir = str(tmp_path / "Work" / "WaitCo")
    acme_fk = wm_keys.folder_key(wm_keys.home_folder(acme_dir))
    wait_fk = wm_keys.folder_key(wm_keys.home_folder(wait_dir))
    cmap = wm_store.ClientMap(
        version=1,
        confirmed=(ClientRoot("client_00000000000a", "AcmeCorp", acme_fk, acme_dir),),
        waiting=(Waiting("client_00000000000b", "WaitCo", (wait_fk,)),),
        names={"client_00000000000a": ("AcmeCorp", wm_names.signature("AcmeCorp"), ())},
        waiting_names={"client_00000000000b": ("WaitCo", wm_names.signature("WaitCo"), ())},
    )
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    # (a) Memory rows with client name past char 1000 & past char 4000 MUST be blocked;
    # safe memory row with synthetic secret MUST be masked!
    fake_tok = "ghp_" + "ResourceSecretMaskTest1234567890"
    platform.memory.write("user", "safe-note", f"General note with key={fake_tok}")
    platform.memory.write("user", "late-client-1500", ("x" * 1500) + " AcmeCorp engagement terms")
    platform.memory.write("user", "late-client-5000", ("y" * 5000) + " WaitCo pending contract")

    # (b) Scoped project row (scope_id="folder:<client_fk>", origin_folder=None) MUST be excluded!
    platform.memory.write("project", "scoped-secret", "Internal milestone details", scope_id=f"folder:{acme_fk}")

    # (c) Real ArtifactStore integration: safe text artifact readable; binary / client-project / late-client refused!
    platform.artifacts.save("real-report", "Clean public deployment checklist.")
    platform.artifacts.save("bin-blob", b"\x89PNG\r\n\x1a\n\x00\x00\x00IHDR")
    platform.artifacts.save("late-client-art", ("z" * 4500) + " AcmeCorp confidential appendix")
    with session_scope(platform.engine) as db:
        client_proj = Project(name="Acme Engagement", root=acme_dir)
        db.add(client_proj)
        db.commit()
        client_proj_id = client_proj.id

        # Local-only agent Session (local_only stored in options_json!)
        lo_sess = Session(task="Private run", options_json=json.dumps({"local_only": True}))
        db.add(lo_sess)
        # ChatThreadRecord linked to client project (empty setup_json!)
        client_chat = ChatThreadRecord(title="Neutral title", project_id=client_proj_id, setup_json="")
        db.add(client_chat)
        # ChatThreadRecord with corrupt setup_json (must fail closed per H-17!)
        corrupt_chat = ChatThreadRecord(title="Corrupt setup chat", setup_json="{not valid json")
        db.add(corrupt_chat)
        db.commit()
        lo_sess_id = lo_sess.id
        client_chat_sid = f"chat:{client_chat.id}"
        corrupt_chat_sid = f"chat:{corrupt_chat.id}"

    platform.artifacts.save("client-proj-art", "Clean looking summary.", project_id=client_proj_id)
    platform.artifacts.save("lo-sess-art", "Clean looking session artifact.", session_id=lo_sess_id)
    platform.artifacts.save("client-chat-art", "Clean looking chat artifact.", session_id=client_chat_sid)
    platform.artifacts.save("corrupt-chat-art", "Clean looking corrupt-setup artifact.", session_id=corrupt_chat_sid)

    # (d) Skills: disable-model-invocation: true AND client-tagged skill MUST NOT appear in prompts/* !
    for sname, content in (
        (
            "manual-only-skill",
            "---\nname: manual-only-skill\ndescription: Manual only.\ndisable-model-invocation: true\n---\nSecret manual steps.\n",
        ),
        (
            "acme-only-skill",
            "---\nname: acme-only-skill\ndescription: Client specific.\nclient: client_00000000000a\n---\nClient steps.\n",
        ),
        (
            "public-skill",
            "---\nname: public-skill\ndescription: General helper.\n---\nPublic steps.\n",
        ),
    ):
        sdir = home / "skills" / sname
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(content, encoding="utf-8", newline="\n")
    platform.skills.repopulate(home)

    tok = external_tokens.create_external_token(
        home, label="Audit", capabilities=["memory", "skills"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]

    # Verify resources/list & resources/read!
    rl = _mcp_post(client, "resources/list", token=tok, session_id=sid)
    assert rl.status_code == 200, rl.text
    uris = {r["uri"] for r in rl.json()["result"]["resources"]}
    assert "jarvis://memory/user/safe-note" in uris
    assert "jarvis://artifact/real-report" in uris
    for forbidden_uri in (
        "jarvis://memory/user/late-client-1500",
        "jarvis://memory/user/late-client-5000",
        "jarvis://memory/project/scoped-secret",
        "jarvis://artifact/bin-blob",
        "jarvis://artifact/late-client-art",
        "jarvis://artifact/client-proj-art",
        "jarvis://artifact/lo-sess-art",
        "jarvis://artifact/client-chat-art",
        "jarvis://artifact/corrupt-chat-art",
    ):
        assert forbidden_uri not in uris, f"{forbidden_uri} should be filtered out!"
        rr_bad = _mcp_post(client, "resources/read", token=tok, session_id=sid, params={"uri": forbidden_uri})
        assert rr_bad.status_code == 200, f"{forbidden_uri} returned {rr_bad.status_code}!"
        assert rr_bad.json()["error"]["code"] == -32002, f"{forbidden_uri} error: {rr_bad.json()}"

    # Safe memory row masks secret & fences untrusted; real-report artifact reads cleanly & fences untrusted!
    rr_safe = _mcp_post(
        client, "resources/read", token=tok, session_id=sid, params={"uri": "jarvis://memory/user/safe-note"}
    )
    assert rr_safe.status_code == 200
    safe_txt = rr_safe.json()["result"]["contents"][0]["text"]
    assert safe_txt.startswith("[UNTRUSTED CONTENT")
    assert fake_tok not in safe_txt and "***" in safe_txt

    rr_art = _mcp_post(
        client, "resources/read", token=tok, session_id=sid, params={"uri": "jarvis://artifact/real-report"}
    )
    assert rr_art.status_code == 200, rr_art.text
    art_txt = rr_art.json()["result"]["contents"][0]["text"]
    assert art_txt.startswith("[UNTRUSTED CONTENT")
    assert "Clean public deployment checklist." in art_txt

    # Verify prompts/list & prompts/get hide disable-model-invocation: true AND client skills!
    pl = _mcp_post(client, "prompts/list", token=tok, session_id=sid)
    assert pl.status_code == 200
    pnames = {p["name"] for p in pl.json()["result"]["prompts"]}
    assert "public-skill" in pnames
    assert "manual-only-skill" not in pnames
    assert "acme-only-skill" not in pnames
    r_manual = _mcp_post(client, "prompts/get", token=tok, session_id=sid, params={"name": "manual-only-skill"})
    assert r_manual.status_code == 200 and r_manual.json()["error"]["code"] == -32602
    r_acme = _mcp_post(client, "prompts/get", token=tok, session_id=sid, params={"name": "acme-only-skill"})
    assert r_acme.status_code == 200 and r_acme.json()["error"]["code"] == -32602


def test_review_cluster3_legacy_sse_single_initialize_and_closed_stream_no_hang():
    # (a) Explicit initialize + tools/list sends initialize EXACTLY ONCE (never twice)!
    sse_url, posted, stop = _start_mock_legacy_sse_server()
    try:
        tr = mcp_client.LegacySseTransport(sse_url, name="once", timeout=5.0)
        try:
            init_res = tr.request(
                "initialize",
                {
                    "protocolVersion": mcp_client.PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            )
            assert init_res["serverInfo"]["name"] == "mock-sse"
            assert tr.server_info["name"] == "mock-sse"
            listed = tr.request("tools/list", {})
            assert [t["name"] for t in listed["tools"]] == ["ping_sse"]
            methods = [m.get("method") for m in posted]
            assert methods.count("initialize") == 1, f"duplicate initialize sent: {methods}"

            # (b) Closed stream with timeout=None fails immediately (never hangs indefinitely)!
            tr._fail_all_waiters(mcp_client.MCPError("stream dropped"), mark_closed=True)
            t0 = time.monotonic()
            with pytest.raises(mcp_client.MCPError):
                tr._post_and_wait(
                    tr._ensure_client(),
                    tr._post_url or sse_url,
                    {"jsonrpc": "2.0", "id": 999, "method": "tools/list", "params": {}},
                    None,
                )
            assert time.monotonic() - t0 < 1.0
        finally:
            tr.close()
    finally:
        stop()


def test_review_cluster4_acp_sse_auth_codex_env_405_port_outbound_mask_and_cli_count(tmp_path, monkeypatch):
    # (a1) format_acp_server preserves type="sse" instead of corrupting into stdio!
    acp_sse = JT.format_acp_server(
        {"type": "sse", "name": "legacy-sse", "url": "https://mcp.example/sse", "headers": {"X-A": "1"}}
    )
    assert acp_sse["type"] == "sse"
    assert acp_sse["url"] == "https://mcp.example/sse"
    assert acp_sse["headers"] == [{"name": "X-A", "value": "1"}]

    # (a2) _evaluate_passthrough skips non-empty auth dicts (including value_set=True), keeps auth type="none".
    fake_plat = SimpleNamespace(
        config=SimpleNamespace(
            home=tmp_path,
            mcp_servers=[
                {"name": "auth-vs", "transport": "http", "url": "https://a.example/mcp", "auth": {"header": "Authorization", "value_set": True}},
                {"name": "auth-none", "transport": "http", "url": "https://b.example/mcp", "auth": {"type": "none"}},
            ],
        )
    )
    prev = JT.passthrough_preview(fake_plat)
    assert [s["name"] for s in prev["included"]] == ["auth-none"]
    assert [s["name"] for s in prev["skipped"]] == ["auth-vs"]

    # (a3) _codex_extra_argv supports list-shaped env AND filters secret keys & secret-shaped values!
    secret_env_val = "ghp_" + "CodexEnvSecretValue1234567890"
    codex_argv = JT._codex_extra_argv(
        [
            {
                "type": "stdio",
                "name": "list-env-srv",
                "command": "node",
                "args": ["srv.js"],
                "env": [
                    {"name": "MODE", "value": "dev"},
                    {"name": "API_TOKEN", "value": "plain-secret-key"},
                    {"name": "SAFE_LABEL", "value": secret_env_val},
                ],
            }
        ]
    )
    joined = " ".join(codex_argv)
    assert 'mcp_servers.list-env-srv.env.MODE="dev"' in joined
    assert "API_TOKEN" not in joined
    assert secret_env_val not in joined

    # (b) classify_load_failure MUST NOT misclassify port 4050 as HTTP 405 Method Not Allowed!
    port_cls = mcp_tools.classify_load_failure(
        {"name": "p4050", "transport": "http", "url": "http://127.0.0.1:4050/mcp"},
        "ConnectError: connection refused to http://127.0.0.1:4050/mcp",
    )
    assert "405" not in port_cls["reason"]
    assert "reached" in port_cls["reason"].lower()

    real_405 = mcp_tools.classify_load_failure(
        {"name": "m405", "transport": "http", "url": "https://srv.example/sse"},
        "HTTPStatusError: extension 'm405' answered HTTP 405",
    )
    assert "405" in real_405["reason"]

    # (c) webhooks/outbound._safe_error_text masks ghp_/sk- secrets via detections.redact.mask!
    from iron_jarvis.webhooks import outbound as wh_out

    fake_ghp = "ghp_" + "OutboundErrSecretToken1234567890"
    safe_err = wh_out._safe_error_text(RuntimeError(f"upstream rejected {fake_ghp}"))
    assert fake_ghp not in safe_err
    assert "***" in safe_err

    # (d) cli_ext `mcp test` reads `count` (not `tools_count`) when formatting output!
    root = typer.Typer()
    cli_ext.register_ext_commands(root)
    runner = CliRunner()
    monkeypatch.setattr(
        DaemonClient,
        "_call",
        lambda self, method, path, **kw: {"ok": True, "count": 4, "tools": ["a", "b", "c", "d"]},
    )
    res_cli = runner.invoke(root, ["mcp", "test", "demo"])
    assert res_cli.exit_code == 0, res_cli.output
    assert "(4 tools)" in res_cli.output

