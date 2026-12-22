"""Phase 1 (v1.789.0) regression tests for confirmed live bugs B1–B7 (Python side).

Every test drives the real production modules (real ToolRegistry gate, real
FastAPI routes, real SecretsManager, real Dialect table, real PromptedToolsAdapter)
against an isolated scratch tmp_path home directory (zero network, zero live
services, zero credential-shaped test values).
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.comm.channels import DiscordChannel
from iron_jarvis.comm.integrations import channel_integrations
from iron_jarvis.connections.probe import UNWIRED_PROVIDERS, live_probe
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes.connections import probe_test_words
from iron_jarvis.harness import dialects as D
from iron_jarvis.harness import edit_memory as EM
from iron_jarvis.harness import mode as M
from iron_jarvis.harness.tools import MultiEditTool
from iron_jarvis.integrations.hookups import add_hookup
from iron_jarvis.kits import plugged, reach, scope
from iron_jarvis.phone.links import SHARED, WHY_DISCORD, reach_of
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.prompted_tools import (
    COMPACT_THRESHOLD,
    render_tools_section,
)
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.builtins import EditFileTool, ReadFileTool

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

ALL_CODING = frozenset(M.CODING_TOOLS) | {M.ASK_USER_TOOL, M.EXIT_PLAN_TOOL}


# --------------------------------------------------------------------------- #
# B1 — Per-project web-service scoping & reach on real `rest_call` tool
# --------------------------------------------------------------------------- #


def test_b1_rest_call_per_project_scope_enforces_by_id_and_display_name(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    iid = add_hookup(
        platform,
        name="Acme CRM",
        base_url="https://api.acme.example",
        description="Test CRM hookup",
    )
    assert iid == "acme_crm"

    rest_tool = platform.registry.get("rest_call")
    assert rest_tool is not None

    # Resolves rest_call + service by display name, "<name> (<id>)", id, and legacy aliases.
    assert scope.web_service_id_for_tool("rest_call", {"service": "Acme CRM"}, rest_tool) == "acme_crm"
    assert scope.web_service_id_for_tool("rest_call", {"service": "Acme CRM (acme_crm)"}) == "acme_crm"
    assert scope.web_service_id_for_tool("rest_call", {"service": "acme_crm"}) == "acme_crm"
    assert scope.web_service_id_for_tool("call_integration", {"integration_id": "acme_crm"}) == "acme_crm"

    folder_off = tmp_path / "client-off"
    folder_on = tmp_path / "client-on"
    folder_off.mkdir()
    folder_on.mkdir()

    client = TestClient(app)
    r = client.patch(
        "/plugins/scope",
        json={"kind": "web_service", "id": "acme_crm", "scope": str(folder_off), "enabled": False},
    )
    assert r.status_code == 200, r.text

    # Stub blocking HTTP execution so an allowed call returns cleanly offline.
    called: list[tuple[str, str, str]] = []

    def fake_call(service_id: str, method: str, path: str, body):
        called.append((service_id, method, path))
        return {"ok": True, "status": 200, "reason": "OK", "text": '{"ok":true}', "content_type": "application/json"}

    rest_tool._call_blocking = fake_call  # type: ignore[method-assign]

    ctx_off = ToolContext(
        workspace=folder_off,
        session_id="s-off",
        agent_run_id="r-off",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    res_off = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "Acme CRM", "path": "/contacts"},
            ctx_off,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_off.ok is False
    assert "switched off for this project" in (res_off.error or "").lower()
    assert "acme_crm" in (res_off.error or "")
    assert called == []

    # Same service in another folder passes the per-project scope gate.
    ctx_on = ToolContext(
        workspace=folder_on,
        session_id="s-on",
        agent_run_id="r-on",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    res_on = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "Acme CRM", "path": "/contacts"},
            ctx_on,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_on.ok is True, res_on.error
    assert called == [("acme_crm", "GET", "/contacts")]


def test_b1_rest_call_reach_enforces_local_only_sealed_and_may_reach_hosts(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    add_hookup(platform, name="Acme CRM", base_url="https://api.acme.example")
    rest_tool = platform.registry.get("rest_call")
    assert rest_tool is not None

    called: list[str] = []
    rest_tool._call_blocking = lambda sid, m, p, b: (  # type: ignore[method-assign]
        called.append(p)
        or {"ok": True, "status": 200, "reason": "OK", "text": "ok", "content_type": "text/plain"}
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        session_id="s1",
        agent_run_id="r1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    # 1. Local only scope blocks rest_call naming the resolved service id.
    with egress.local_only_scope(True):
        res_lo = asyncio.run(
            platform.registry.invoke(
                "rest_call",
                {"service": "Acme CRM", "path": "/deals"},
                ctx,
                platform.permissions,
                session_allow=["rest_call"],
            )
        )
    assert res_lo.ok is False
    assert "acme_crm" in (res_lo.error or "") and "local only" in (res_lo.error or "").lower()
    assert called == []

    # 2. Sealed reach blocks rest_call even when `path` has no explicit URL host.
    reach.set_reach(home, "web_service", "acme_crm", "sealed", approved=True)
    res_sealed = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "Acme CRM", "path": "/deals"},
            ctx,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_sealed.ok is False
    assert "sealed" in (res_sealed.error or "").lower()
    assert "api.acme.example" in (res_sealed.error or "")
    assert called == []

    # 3. May reach with a DIFFERENT host blocks rest_call; matching host allows it.
    reach.set_reach(home, "web_service", "acme_crm", "may_reach", hosts=["other.example"], approved=True)
    res_wrong_host = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "Acme CRM", "path": "/deals"},
            ctx,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_wrong_host.ok is False
    assert "api.acme.example" in (res_wrong_host.error or "")
    assert called == []

    reach.set_reach(home, "web_service", "acme_crm", "may_reach", hosts=["api.acme.example"], approved=True)
    res_ok = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "Acme CRM", "path": "/deals"},
            ctx,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_ok.ok is True, res_ok.error
    assert called == ["/deals"]


def test_b1_may_reach_fails_closed_on_unverifiable_url_handles_ports_and_offloads_db(
    tmp_path: Path,
) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        session_id="s-b1-edge",
        agent_run_id="r-b1-edge",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    rest_tool = platform.registry.get("rest_call")
    assert rest_tool is not None
    rest_tool._call_blocking = lambda sid, m, p, b: {  # type: ignore[method-assign]
        "ok": True,
        "status": 200,
        "reason": "OK",
        "text": "ok",
        "content_type": "text/plain",
    }

    # 1. URL with port + subdomain: only exact hostname (without port) matches.
    add_hookup(platform, name="Sub Port API", base_url="https://sub.acme.example:8443/v1")
    reach.set_reach(home, "web_service", "sub_port_api", "may_reach", hosts=["acme.example"], approved=True)
    res_sub_blocked = asyncio.run(
        platform.registry.invoke(
            "rest_call",
            {"service": "sub_port_api", "path": "/ping"},
            ctx,
            platform.permissions,
            session_allow=["rest_call"],
        )
    )
    assert res_sub_blocked.ok is False
    assert "sub.acme.example" in (res_sub_blocked.error or "")

    reach.set_reach(home, "web_service", "sub_port_api", "may_reach", hosts=["sub.acme.example"], approved=True)
    # Also verify DB lookup (stored_config) runs OFF the event loop thread!
    orig_stored = rest_tool._registry.stored_config
    lookup_threads: list[int] = []

    def spy_stored(iid: str) -> dict:
        lookup_threads.append(threading.get_ident())
        return orig_stored(iid)

    rest_tool._registry.stored_config = spy_stored  # type: ignore[method-assign]
    try:

        async def _run_on_loop():
            loop_tid = threading.get_ident()
            res = await platform.registry.invoke(
                "rest_call",
                {"service": "sub_port_api", "path": "/ping"},
                ctx,
                platform.permissions,
                session_allow=["rest_call"],
            )
            return loop_tid, res

        loop_tid, res_sub_ok = asyncio.run(_run_on_loop())
        assert res_sub_ok.ok is True, res_sub_ok.error
        assert lookup_threads, "expected stored_config to be consulted during reach check"
        assert all(tid != loop_tid for tid in lookup_threads), (
            "stored_config ran synchronously on the asyncio event loop thread"
        )
    finally:
        rest_tool._registry.stored_config = orig_stored  # type: ignore[method-assign]

    # 2. Blank / scheme-less / malformed base_url must FAIL CLOSED under may_reach.
    for bad_url in ("", "not-a-url/api", "://broken-url"):
        fake_tool = SimpleNamespace(
            _registry=SimpleNamespace(stored_config=lambda _iid, u=bad_url: {"base_url": u})
        )
        deny = reach.check_tool_reach(
            home,
            "rest_call",
            fake_tool,
            {"service": "sub_port_api", "path": "/ping"},
        )
        assert deny is not None, f"may_reach failed open for base_url={bad_url!r}"
        assert "sub.acme.example" in deny
        assert "could not be verified" in deny.lower()

    # Missing tool._registry also fails closed under may_reach.
    deny_no_reg = reach.check_tool_reach(
        home,
        "rest_call",
        SimpleNamespace(),
        {"service": "sub_port_api", "path": "/ping"},
    )
    assert deny_no_reg is not None
    assert "could not be verified" in deny_no_reg.lower()


def test_b1_local_only_rest_call_honors_card_approval_while_enforcing_unapproved_and_sealed(
    tmp_path: Path,
) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    add_hookup(platform, name="Acme CRM", base_url="https://api.acme.example")
    rest_tool = platform.registry.get("rest_call")
    assert rest_tool is not None

    called: list[str] = []
    rest_tool._call_blocking = lambda sid, m, p, b: (  # type: ignore[method-assign]
        called.append(p)
        or {"ok": True, "status": 200, "reason": "OK", "text": "ok", "content_type": "text/plain"}
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws,
        session_id="s-lo-card",
        agent_run_id="r-lo-card",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )

    with egress.local_only_scope(True):
        # (a) Unapproved rest_call in Local-only mode (card_allow=None) is blocked.
        res_unapproved = asyncio.run(
            platform.registry.invoke(
                "rest_call",
                {"service": "Acme CRM", "path": "/contacts"},
                ctx,
                platform.permissions,
                session_allow=["rest_call"],
            )
        )
        assert res_unapproved.ok is False
        assert "local only" in (res_unapproved.error or "").lower()
        assert called == []

        # (b) Explicitly card-approved rest_call (card_allow={"rest_call"}) is allowed when no Sealed policy exists.
        res_approved = asyncio.run(
            platform.registry.invoke(
                "rest_call",
                {"service": "Acme CRM", "path": "/contacts"},
                ctx,
                platform.permissions,
                session_allow=["rest_call"],
                card_allow={"rest_call"},
            )
        )
        assert res_approved.ok is True, res_approved.error
        assert called == ["/contacts"]

        # (c) Even with card_allow={"rest_call"}, an explicit P6 Sealed policy STILL blocks it!
        reach.set_reach(home, "web_service", "acme_crm", "sealed", approved=True)
        res_sealed = asyncio.run(
            platform.registry.invoke(
                "rest_call",
                {"service": "Acme CRM", "path": "/contacts"},
                ctx,
                platform.permissions,
                session_allow=["rest_call"],
                card_allow={"rest_call"},
            )
        )
        assert res_sealed.ok is False
        assert "sealed" in (res_sealed.error or "").lower()
        assert called == ["/contacts"]


# --------------------------------------------------------------------------- #
# B2 — /plugins reads ConnectionRegistry.status() (not missing list_all())
# --------------------------------------------------------------------------- #


def test_b2_plugins_popular_reflects_real_connected_and_oauth_client_status(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    # Connect an API-key provider and configure an OAuth client for Google Drive.
    platform.connections.set_api_key("taxdome", "unit-test-taxdome-value")
    platform.secrets.set("google_drive_oauth_client_id", "unit-test-client-id", kind="generic")

    res = TestClient(app).get("/plugins")
    assert res.status_code == 200, res.text
    by_id = {row["id"]: row for row in res.json()["popular"]}

    assert by_id["taxdome"]["connected"] is True
    assert by_id["karbon"]["connected"] is False
    # OAuth client configured clears the one-time setup "needs" notice on Google Drive.
    assert by_id["google_drive"]["needs"] == ""
    assert by_id["dropbox"]["needs"] != ""
    # Hosted Linear entry remains cleanly present in popular.
    assert by_id["linear"]["hosted"] is True

    # Compatibility control: a test double defining only list_all() still works.
    fake_platform = SimpleNamespace(
        config=SimpleNamespace(mcp_servers=[]),
        connections=SimpleNamespace(
            list_all=lambda: [{"provider": "karbon", "connected": True, "oauth_client_configured": False}]
        ),
    )
    pop_fake = {row["id"]: row for row in plugged._popular_entries(fake_platform)}
    assert pop_fake["karbon"]["connected"] is True


# --------------------------------------------------------------------------- #
# B3 — Unwired CPA practice connectors return honest probe status, never fake OK
# --------------------------------------------------------------------------- #


def test_b3_unwired_practice_connectors_are_honest_and_never_return_fake_ok(tmp_path: Path) -> None:
    expected = {"quickbooks_online", "taxdome", "karbon", "sharefile", "docusign"}
    assert UNWIRED_PROVIDERS == expected

    for pid in sorted(expected):
        res = live_probe(pid, "unit-test-cred")
        assert res[0] is False, pid
        assert res.kind == "not_wired", (pid, res.kind)
        words = probe_test_words({"ok": False, "kind": res.kind, "detail": res[1]}, pid)
        assert "not yet connected to tools" in words["title"].lower(), (pid, words)
        assert "a chat with it shows it works" not in words["fix"].lower(), (pid, words)
        assert words["technical"] == ""

    # Existing control: mock (and unknown providers) keep unchecked ok=True.
    ok_mock, detail_mock = live_probe("mock", "x")
    assert ok_mock is True and "no live probe available" in detail_mock

    # End-to-end through the real routes with live_probe wired: saving a TaxDome
    # key with ?check=1 stores it in the vault, returns honest not_wired test
    # status (ok=False), and never auto-promotes TaxDome as default LLM.
    app = create_app(str(tmp_path / "home"))
    app.state.platform.connections._prober = live_probe
    client = TestClient(app)

    save_r = client.post("/connections/taxdome/key?check=1", json={"key": "unit-test-taxdome-val"})
    assert save_r.status_code == 200, save_r.text
    save_body = save_r.json()
    assert save_body["saved"] is True
    assert save_body["promoted_default"] is False
    assert save_body["test"]["ok"] is False
    assert save_body["test"]["kind"] == "not_wired"
    assert save_body["test"]["title"] == "TaxDome is not yet connected to tools"

    test_r = client.post("/connections/taxdome/test")
    assert test_r.status_code == 200, test_r.text
    test_body = test_r.json()
    assert test_body["ok"] is False
    assert test_body["kind"] == "not_wired"
    assert test_body["title"] == "TaxDome is not yet connected to tools"

    # GET /connectors must NOT report TaxDome as status="failed" or "didn't accept this key".
    conns_r = client.get("/connectors")
    assert conns_r.status_code == 200, conns_r.text
    td_row = next(row for row in conns_r.json()["connectors"] if row["id"] == "taxdome")
    assert td_row["status"] != "failed"
    assert td_row["status"] == "not_wired"
    assert td_row.get("not_wired") is True
    assert "didn't accept this key" not in (td_row.get("detail") or "").lower()
    assert "didn't accept this key" not in (td_row.get("reason") or "").lower()

    # Offline default (prober=None): ConnectionRegistry.test() must STILL return ok=False, not_wired.
    app_offline = create_app(str(tmp_path / "home-offline"))
    app_offline.state.platform.connections._prober = None
    app_offline.state.platform.connections.set_api_key("taxdome", "unit-test-taxdome-offline")
    offline_res = app_offline.state.platform.connections.test("taxdome")
    assert offline_res["ok"] is False
    assert offline_res["kind"] == "not_wired"

    # OAuth unwired practice apps (e.g. QuickBooks Online) also report not_wired in GET /connectors.
    app.state.platform.secrets.set_oauth("quickbooks_online_oauth", {"access_token": "unit-qbo-val"})
    app.state.platform.connections._upsert(
        "quickbooks_online",
        method="oauth",
        status="connected",
        secret_name="quickbooks_online_oauth",
        account="cpa@firm.example",
    )
    qbo_row = next(row for row in client.get("/connectors").json()["connectors"] if row["id"] == "quickbooks_online")
    assert qbo_row["connected"] is True
    assert qbo_row["status"] == "not_wired"
    assert qbo_row.get("not_wired") is True
    assert "not yet wired" in (qbo_row.get("detail") or "").lower()


# --------------------------------------------------------------------------- #
# B5 — PromptedToolsAdapter keeps compact typed signatures past COMPACT_THRESHOLD
# --------------------------------------------------------------------------- #


def test_b5_prompted_tools_compact_mode_keeps_typed_parameter_signatures() -> None:
    tools = [
        {
            "name": "edit_file",
            "description": "Replace text or a line span in a file. Extra details clipped.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                    "replace_all": {"type": "boolean"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "near_line": {"type": "integer"},
                },
                "required": ["path", "new"],
            },
        },
        {
            "name": "ping",
            "description": "Check liveness.",
            "input_schema": {"type": "object", "properties": {}},
        },
    ]
    for i in range(COMPACT_THRESHOLD + 4):
        tools.append({
            "name": f"extra_{i}",
            "description": f"Tool number {i}.",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                "required": ["query"],
            },
        })

    assert len(tools) > COMPACT_THRESHOLD
    rendered = render_tools_section(tools)
    # Compact mode must NOT emit verbose JSON Schema dumps...
    assert "JSON Schema" not in rendered
    # ...yet MUST keep parameter names, types, and required-first ordering!
    assert (
        "- edit_file(path: str, new: str, old?: str, replace_all?: bool, "
        "start?: str, end?: str, near_line?: int) — Replace text or a line span in a file."
    ) in rendered
    assert "- extra_0(query: str, limit?: int) — Tool number 0." in rendered
    # Zero-arg tools stay clean without empty parens.
    assert "- ping — Check liveness." in rendered


def test_b5_prompted_tools_compact_renders_enums_arrays_unions_and_preserves_late_required() -> None:
    many_props: dict[str, dict] = {f"opt_{i}": {"type": "string"} for i in range(20)}
    many_props["target_id"] = {"type": "string"}
    many_props["payload"] = {"type": "object"}
    tools = [
        {
            "name": "http_request",
            "description": "Send an HTTP call.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE"]},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "items": {"type": "array", "items": {"type": "object"}},
                    "note": {"type": ["string", "null"]},
                    "retry": {"type": ["string", "integer"]},
                    "huge_enum": {
                        "type": "string",
                        "enum": [
                            "very_long_enumeration_value_alpha",
                            "very_long_enumeration_value_beta",
                            "very_long_enumeration_value_gamma",
                        ],
                    },
                },
                "required": ["method"],
            },
        },
        {
            "name": "late_required_tool",
            "description": "Has many optional args before late required args.",
            "input_schema": {
                "type": "object",
                "properties": many_props,
                "required": ["target_id", "payload"],
            },
        },
    ]
    for i in range(COMPACT_THRESHOLD + 2):
        tools.append({"name": f"pad_{i}", "description": "Pad.", "input_schema": {"type": "object", "properties": {}}})

    rendered = render_tools_section(tools)
    assert "method: GET|POST|PUT|DELETE" in rendered
    assert "tags?: list[str]" in rendered
    assert "items?: list[obj]" in rendered
    assert "note?: str" in rendered
    assert "retry?: str|int" in rendered
    assert "huge_enum?: str" in rendered
    # Late required keys appear FIRST and survive >16-param / char-clip truncation!
    late_line = next(line for line in rendered.splitlines() if line.startswith("- late_required_tool("))
    assert late_line.startswith("- late_required_tool(target_id: str, payload: obj,")
    assert "…" in late_line


# --------------------------------------------------------------------------- #
# B6 — Local dialects: gpt-oss -> generic, Qwen & Claude/DeepSeek span edits
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "provider, model, expected",
    [
        ("ollama", "gpt-oss:20b", "generic"),
        ("ollama", "gpt-oss:120b", "generic"),
        ("custom", "gpt-oss-20b", "generic"),
        ("fleet-workstation", "lmstudio-community/gpt-oss-20b-GGUF", "generic"),
        ("openrouter", "openai/gpt-oss-120b", "generic"),
        ("openai", "gpt-5.1", "gpt"),
        ("codex-cli", "gpt-5.6-terra", "gpt"),
        ("openrouter", "openai/gpt-4o", "gpt"),
        ("custom", "o3-mini", "gpt"),
    ],
)
def test_b6_gpt_oss_routes_to_generic_while_codex_gpt_stays_gpt(
    provider: str, model: str, expected: str
) -> None:
    assert D.family_for(provider, model) == expected
    if expected == "generic":
        _, dialect = D.resolve("auto", provider, model)
        assert dialect is D.GENERIC
        shown, passthrough = D.offered_tools(dialect, list(M.CODING_TOOLS))
        assert shown == []
        assert {"read_file", "write_file", "edit_file", "shell"} <= set(passthrough)


def test_b6_qwen_and_claude_dialects_expose_and_apply_span_edits(tmp_path: Path) -> None:
    EM.forget_all()
    try:
        # DeepSeek uses the CLAUDE dialect; Qwen uses QWEN.
        assert D.resolve("auto", "ollama", "deepseek-r1:14b")[1] is D.CLAUDE
        assert D.resolve("auto", "ollama", "qwen2.5-coder:14b")[1] is D.QWEN

        qwen_edit = D.QWEN.lookup("edit")
        claude_edit = D.CLAUDE.lookup("Edit")
        claude_multi = D.CLAUDE.lookup("MultiEdit")
        assert qwen_edit is not None and claude_edit is not None and claude_multi is not None

        for tool in (qwen_edit, claude_edit):
            props = set(tool.input_schema["properties"])
            assert {"start", "end", "near_line"} <= props, tool.name
            assert "old_string" not in tool.input_schema["required"], tool.name
            assert set(tool.input_schema["required"]) == {"file_path", "new_string"}, tool.name

        multi_items = claude_multi.input_schema["properties"]["edits"]["items"]
        assert {"start", "end", "near_line"} <= set(multi_items["properties"])
        assert "old_string" not in multi_items["required"]

        # Translations forward start, end, and near_line cleanly.
        t_qwen = D.translate(
            D.QWEN,
            "edit",
            {"file_path": "m.py", "start": "b = 2", "end": "return a + b", "near_line": 3, "new_string": "    return 9"},
            ALL_CODING,
        )
        assert (t_qwen.real, t_qwen.args) == (
            "edit_file",
            {"path": "m.py", "start": "b = 2", "end": "return a + b", "near_line": 3, "new": "    return 9"},
        )

        t_claude = D.translate(
            D.CLAUDE,
            "Edit",
            {"file_path": "m.py", "start": "a = 1", "end": "return a", "near_line": 7, "new_string": "    return 42"},
            ALL_CODING,
        )
        assert (t_claude.real, t_claude.args) == (
            "edit_file",
            {"path": "m.py", "start": "a = 1", "end": "return a", "near_line": 7, "new": "    return 42"},
        )

        t_multi = D.translate(
            D.CLAUDE,
            "MultiEdit",
            {
                "file_path": "m.py",
                "edits": [
                    {"start": "b = 2", "end": "return a + b", "new_string": "    return 9"},
                    {"start": "a = 1", "end": "return a", "near_line": 6, "new_string": "    return 42"},
                ],
            },
            ALL_CODING,
        )
        assert (t_multi.real, t_multi.args) == (
            "multi_edit",
            {
                "path": "m.py",
                "edits": [
                    {"start": "b = 2", "end": "return a + b", "new": "    return 9"},
                    {"start": "a = 1", "end": "return a", "near_line": 6, "new": "    return 42"},
                ],
            },
        )

        # End-to-end execution of translated span edits against a real workspace file.
        src = "def f():\n    a = 1\n    b = 2\n    return a + b\n\ndef g():\n    a = 1\n    return a\n"
        (tmp_path / "m.py").write_text(src, encoding="utf-8")
        ctx = ToolContext(
            workspace=tmp_path,
            session_id="s-span",
            agent_run_id="r-span",
            config=None,
            event_bus=None,
            engine=None,
        )
        asyncio.run(ReadFileTool().execute({"path": "m.py"}, ctx))
        res_edit = asyncio.run(EditFileTool().execute(t_qwen.args, ctx))
        assert res_edit.ok, res_edit.error
        assert "    return 9\n" in (tmp_path / "m.py").read_text(encoding="utf-8")

        # MultiEdit span edit also lands cleanly.
        (tmp_path / "m.py").write_text(src, encoding="utf-8")
        asyncio.run(ReadFileTool().execute({"path": "m.py"}, ctx))
        res_multi = asyncio.run(MultiEditTool().execute(t_multi.args, ctx))
        assert res_multi.ok, res_multi.error
        final_text = (tmp_path / "m.py").read_text(encoding="utf-8")
        assert "    return 9\n" in final_text and "    return 42\n" in final_text
    finally:
        EM.forget_all()


# --------------------------------------------------------------------------- #
# B7 — Secrets case-insensitive fallback + encrypted Discord webhook storage
# --------------------------------------------------------------------------- #


def test_b7_secrets_manager_case_insensitive_fallback_preserves_exact_match(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "home"))
    secrets = app.state.platform.secrets

    # User stored ALL-CAPS name; app looks up lowercase canonical name.
    secrets.set("OPENAI_API_KEY", "unit-val-upper", kind="api_key")
    assert secrets.get("openai_api_key") == "unit-val-upper"
    assert secrets.get("OPENAI_API_KEY") == "unit-val-upper"
    assert secrets.exists("openai_api_key") is True
    assert secrets.exists("OPENAI_API_KEY") is True

    # Disconnecting OpenAI must also purge the ALL-CAPS case variant (no ghost credential!).
    app.state.platform.connections.disconnect("openai")
    assert secrets.get("openai_api_key") is None
    assert secrets.get("OPENAI_API_KEY") is None
    assert secrets.exists("openai_api_key") is False
    assert secrets.exists("OPENAI_API_KEY") is False
    openai_row = next(r for r in app.state.platform.connections.status() if r["provider"] == "openai")
    assert openai_row["connected"] is False

    # Once an exact lowercase entry exists alongside uppercase, exact lookup always wins.
    secrets.set("OPENAI_API_KEY", "unit-val-upper", kind="api_key")
    secrets.set("openai_api_key", "unit-val-lower", kind="api_key")
    assert secrets.get("openai_api_key") == "unit-val-lower"
    assert secrets.get("OPENAI_API_KEY") == "unit-val-upper"

    # Internal backup keys (`__undo__*`) never match case-insensitively.
    secrets.set("__undo__abc", "backup-val", kind="password")
    assert secrets.get("__undo__abc") == "backup-val"
    assert secrets.exists("__undo__abc") is True
    assert secrets.get("__UNDO__ABC") is None
    assert secrets.exists("__UNDO__ABC") is False


def test_b7_discord_webhook_encrypted_at_rest_and_legacy_plaintext_fallback_works(tmp_path: Path) -> None:
    home = tmp_path / "home"
    app = create_app(str(home))
    platform = app.state.platform
    client = TestClient(app)

    hook_one = "https://discord.example.invalid/webhooks/100/unit_hook_alpha"
    r = client.post(
        "/comm/channels",
        json={"name": "alerts", "type": "discord", "config": {"webhook_url": hook_one}},
    )
    assert r.status_code == 200, r.text

    # Stored encrypted in vault; zero plaintext webhook_url in config.comm or config.toml!
    cfg = platform.config.comm["channels"]["alerts"]
    assert "webhook_url" not in cfg
    assert cfg["webhook_url_secret"] == "channel_alerts_webhook_url"
    assert platform.secrets.get("channel_alerts_webhook_url") == hook_one

    toml_path = Path(platform.config.home) / "config.toml"
    assert toml_path.exists()
    assert "unit_hook_alpha" not in toml_path.read_text(encoding="utf-8")

    # GET /comm/channels reports webhook_url as saved without leaking it.
    row = next(c for c in client.get("/comm/channels").json()["channels"] if c["name"] == "alerts")
    assert "webhook_url" in row["saved_fields"]
    assert "unit_hook_alpha" not in json.dumps(row)

    # Phone link reach classification still recognizes vaulted Discord destination as SHARED.
    live = platform.notifier.get("alerts")
    assert live is not None
    reach_verdict = reach_of(live)
    assert reach_verdict.reach == SHARED and reach_verdict.why == WHY_DISCORD

    # Live DiscordChannel resolves the encrypted secret transparently on send().
    sent: list[tuple[str, dict]] = []

    class _Resp:
        status_code = 204
        text = ""

    ch_vault = DiscordChannel(
        cfg,
        http_post=lambda u, p, headers=None: (sent.append((u, p)) or _Resp()),
        secret_resolver=platform.secrets.get,
    )
    assert ch_vault.send("hello vaulted")["ok"] is True
    assert sent[-1] == (hook_one, {"content": "hello vaulted"})

    # Legacy plaintext config continues to send without interruption...
    hook_legacy = "https://discord.example.invalid/webhooks/200/unit_hook_legacy"
    ch_legacy = DiscordChannel(
        {"type": "discord", "webhook_url": hook_legacy},
        http_post=lambda u, p, headers=None: (sent.append((u, p)) or _Resp()),
        secret_resolver=platform.secrets.get,
    )
    assert ch_legacy.send("hello legacy")["ok"] is True
    assert sent[-1] == (hook_legacy, {"content": "hello legacy"})

    # ...and re-saving a legacy plaintext Discord config with a blank box migrates
    # it into the encrypted vault and scrubs plaintext from config.toml!
    comm = dict(platform.config.comm or {})
    channels = dict(comm.get("channels") or {})
    channels["legacy_dc"] = {"type": "discord", "webhook_url": hook_legacy}
    comm["channels"] = channels
    platform.config.comm = comm

    r_mig = client.post(
        "/comm/channels",
        json={"name": "legacy_dc", "type": "discord", "config": {"webhook_url": ""}},
    )
    assert r_mig.status_code == 200, r_mig.text
    mig_cfg = platform.config.comm["channels"]["legacy_dc"]
    assert "webhook_url" not in mig_cfg
    assert mig_cfg["webhook_url_secret"] == "channel_legacy_dc_webhook_url"
    assert platform.secrets.get("channel_legacy_dc_webhook_url") == hook_legacy
    assert "unit_hook_legacy" not in toml_path.read_text(encoding="utf-8")

    # channel_integrations() declares webhook_url_secret for Discord.
    discord_spec = next(s for s in channel_integrations() if s.name == "discord")
    assert "webhook_url_secret" in discord_spec.secret_fields

    # Missing/unreadable vault secret returns a clear message that still mentions webhook_url.
    ch_missing = DiscordChannel(
        {"type": "discord", "webhook_url_secret": "channel_missing_webhook_url"},
        secret_resolver=lambda _name: None,
    )
    missing_res = ch_missing.send("hi")
    assert missing_res["ok"] is False
    assert "webhook_url" in missing_res["detail"]
    assert "vault" in missing_res["detail"].lower()
