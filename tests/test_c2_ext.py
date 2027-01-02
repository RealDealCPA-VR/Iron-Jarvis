"""Cycle 2 Track 2A (feat/c2-ext) falsifiable regression tests covering all 18 items:

1.  C2-01 (P0): Passthrough skips locked & local_only extensions (e.g. Microsoft 365).
2.  C2-02 (P0): External MCP token & owned-turn Client Wall enforcement across
    memory/origin.py, ltm/tools.py, brain/tools.py, documents/tools.py,
    documents/excel_tools.py, and mcpserver/server.py OFFICE_READ_TOOLS.
3.  C2-03 (P0): prompts/get & resources/read return HTTP 200 with JSON-RPC
    error (-32602 / -32002); HTTP 404 reserved strictly for invalid Mcp-Session-Id.
4.  C2-08 (P1): mcp/reach.py:widen() gates RECENT on active apps, partitions
    _Recent by resolved home, and avoids sync disk I/O on the asyncio event loop.
5.  C2-09 (P1): kits/door.py undo snapshots mcp_cfg & unit reach before remove_kit,
    validates trash/dest before moving files, and restores enabled state & reach.
6.  C2-10 (P1): kits/door.py project_plugin installs HTTP/SSE MCP servers from mcp.json.
7.  C2-11 (P1) + C2-29: script_tools cache-hit duplicate_name ownership preservation
    and starter script default parameter ("Hello Iron Jarvis").
8.  C2-12 (P1): close_live_client & close_all_live_clients close 0-tool packs on
    unload/switch-off/remove/reload and during daemon lifespan shutdown.
9.  C2-13 (P1): LegacySseTransport locks _reset_stream and fetches fresh bearer
    from token_source.current() on server->client replies.
10. C2-14 (P1): Inbound webhook v2 replay cache normalizes sha256= prefix & case.
11. C2-15 (P1): Legacy SSE passthrough emits type="sse", supported in Claude/Pi,
    skipped with reason on Codex, gated on mcpCapabilities.sse in ACP.
12. C2-38 (P2): WORKMAP_READ_TOOLS routed through ToolRegistry.invoke (permissions,
    ToolInvocation ledger rows, tool.executed events).
13. C2-39 (P2): _artifact_allowed_and_text fails closed on unrecorded & bare "chat" artifacts.
14. C2-40 (P2): kits/versions.py resolves x-source (bounded), detects & applies
    custom script tool updates, and reloads live tools.
15. C2-41 (P2): rotate_external_token refuses rotating expired token without new
    expires_in_days (or explicit clear_expiry=True) -> HTTP 400.
16. C2-42 (P2): mcpserver/apps.py parses JSONC comments & trailing commas.
17. C2-43 (P2): cli_ext surfaces mcp reload details and exits 1 when ok=False.
18. C2-30 & C2-31: GET /plugins extension cached status fields (state, reason,
    last_error, needs_sign_in) & GET /tools custom_script source field.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest
import typer
from fastapi.testclient import TestClient
from sqlmodel import select
from typer.testing import CliRunner

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import PermissionMode, ToolInvocation
from iron_jarvis.daemon import cli_ext
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.client import DaemonClient
from iron_jarvis.documents import excel_tools as doc_excel_tools
from iron_jarvis.documents import tools as doc_tools
from iron_jarvis.hosted import acp as hosted_acp
from iron_jarvis.hosted import jarvis_tools as JT
from iron_jarvis.kits import door, inspect as kit_inspect, lifecycle as kit_lifecycle, reach as kit_reach, scaffold, script_tools, versions
from iron_jarvis.ltm.base import MarkdownDirConnector
from iron_jarvis.ltm.tools import LTMSearchTool
from iron_jarvis.mcp import client as mcp_client
from iron_jarvis.mcp import pack_door
from iron_jarvis.mcp import reach as mcp_reach
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.mcp.client import PROTOCOL_VERSION as CLIENT_PROTOCOL_VERSION
from iron_jarvis.mcpserver import apps as mcp_apps
from iron_jarvis.mcpserver import external_tokens
from iron_jarvis.mcpserver.session import SESSION_HEADER
from iron_jarvis.memory import origin as mem_origin
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.webhooks.inbound import InboundWebhooks
from iron_jarvis.webhooks.security import canonical_bytes, normalize_signature, sign_v2
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap import outside as wm_outside
from iron_jarvis.workmap.clients import ClientRoot, TurnWall, Waiting, names as wm_names, store as wm_store, wall as wm_wall

ACCEPT = "application/json, text/event-stream"
INSTALL_TOKEN = "unit-install-token-c2-ext"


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


def _client_map(tmp_path: Path) -> tuple[wm_store.ClientMap, Path, Path, Path]:
    acme_dir = tmp_path / "Clients" / "AcmeCorp"
    wait_dir = tmp_path / "Work" / "WaitCo"
    public_dir = tmp_path / "Projects" / "PublicDocs"
    for d in (acme_dir, wait_dir, public_dir):
        d.mkdir(parents=True, exist_ok=True)
    acme_fk = wm_keys.folder_key(wm_keys.home_folder(str(acme_dir)))
    wait_fk = wm_keys.folder_key(wm_keys.home_folder(str(wait_dir)))
    cmap = wm_store.ClientMap(
        version=1,
        confirmed=(ClientRoot("c_acme", "AcmeCorp", acme_fk, str(acme_dir)),),
        waiting=(Waiting("c_wait", "WaitCo", (wait_fk,)),),
        names={"c_acme": ("AcmeCorp", wm_names.signature("AcmeCorp"), ())},
        waiting_names={"c_wait": ("WaitCo", wm_names.signature("WaitCo"), ())},
    )
    return cmap, acme_dir, wait_dir, public_dir


# =========================================================================== #
# 1. C2-01 (P0): Locked and local_only extensions never leak via passthrough
# =========================================================================== #
def test_c2_01_passthrough_skips_locked_and_local_only_extensions(tmp_path):
    fake_plat = SimpleNamespace(
        config=SimpleNamespace(
            home=tmp_path,
            mcp_passthrough_to_harnesses=True,
            mcp_servers=[
                {
                    "name": "microsoft-365",
                    "transport": "stdio",
                    "command": "npx",
                    "args": ["-y", "@softeria/ms-365-mcp-server"],
                    "env": {"MS365_MCP_TOKEN_CACHE_PATH": str(tmp_path / "cache.json")},
                    "locked": "microsoft_365",
                    "local_only": True,
                },
                {
                    "name": "private-local-ext",
                    "transport": "stdio",
                    "command": "node",
                    "args": ["local.js"],
                    "local_only": True,
                },
                {
                    "name": "safe-ext",
                    "transport": "stdio",
                    "command": "node",
                    "args": ["safe.js"],
                },
            ],
        )
    )
    prev = JT.passthrough_preview(fake_plat, local_only=False)
    assert [s["name"] for s in prev["included"]] == ["safe-ext"]
    skipped = {s["name"]: s["reason"] for s in prev["skipped"]}
    assert "microsoft-365" in skipped
    assert "locked" in skipped["microsoft-365"].lower()
    assert "private-local-ext" in skipped
    assert "local only" in skipped["private-local-ext"].lower()

    passed = JT.passthrough_mcp_servers(fake_plat, local_only=False, enabled=True)
    assert [s["name"] for s in passed] == ["safe-ext"]


# =========================================================================== #
# 2. C2-02 (P0): External MCP tokens & owned turns enforce Client Wall everywhere
# =========================================================================== #
def test_c2_02_memory_origin_blocks_unstamped_rows_for_outside_turns_and_fails_closed(tmp_path, monkeypatch):
    cmap, _acme, _wait, _pub = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    rows = [
        SimpleNamespace(origin_session=None, origin_folder=None, layer="user", scope_id=None, local_only=False, key="general-tip", text="Always test before deploy."),
        SimpleNamespace(origin_session=None, origin_folder=None, layer="user", scope_id=None, local_only=False, key="AcmeCorp-tax-key", text="Innocent body without client name."),
        SimpleNamespace(origin_session=None, origin_folder=None, layer="user", scope_id=None, local_only=False, key="long-note", text=("a" * 5200) + " WaitCo engagement memo."),
        SimpleNamespace(origin_session=None, origin_folder=None, layer="user", scope_id=None, local_only=True, key="local-note", text="Private local note."),
    ]
    outside_turn = TurnWall(ok=True, outside=True, folder_key="")
    with wm_wall.turn_scope(outside_turn):
        verdicts = mem_origin.told(object(), rows)
    assert verdicts == [True, False, False, False]

    # Fail closed on exception when turn.outside is True!
    def _boom(_engine):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(wm_store, "load_map", _boom)
    with wm_wall.turn_scope(outside_turn):
        fail_closed = mem_origin.told(object(), rows)
    assert fail_closed == [False, False, False, False]


def test_c2_02_ltm_brain_documents_excel_and_office_mcp_enforce_client_wall(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    cmap, acme_dir, wait_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    # Seed LTM/Brain Markdown connector with public note, title-client note, and late-in-body client note.
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    (vault_dir / "public-guide.md").write_text("# Public Guide\nGeneral engineering checklist.\n", encoding="utf-8")
    (vault_dir / "acme-engagement.md").write_text("# AcmeCorp Engagement\nQuarterly checklist.\n", encoding="utf-8")
    (vault_dir / "hidden-client.md").write_text(
        "# Innocuous Checklist\n" + ("checklist line\n" * 400) + "\nPrepared for WaitCo audit.\n",
        encoding="utf-8",
    )
    conn = MarkdownDirConnector(vault_dir)
    conn.name = "vault"
    platform.ltm.register(conn)

    # Wire active Brain Profile to point at "vault".
    monkeypatch.setattr(
        "iron_jarvis.brain.tools.resolve",
        lambda _plat, _pid: SimpleNamespace(base="vault", profile={"read_only": False}),
    )

    # Seed files on disk: client folder file, parent-listed client file, public clean file, public late-client file.
    acme_txt = acme_dir / "tax_return.txt"
    acme_txt.write_text("Clean looking numbers 12345.", encoding="utf-8")
    parent_clients = acme_dir.parent  # tmp_path / "Clients"
    (parent_clients / "public_readme.txt").write_text("General directory guide.", encoding="utf-8")
    (parent_clients / "AcmeCorp_summary.txt").write_text("Summary.", encoding="utf-8")
    public_clean = public_dir / "public_doc.txt"
    public_clean.write_text("Clean public documentation.", encoding="utf-8")
    public_late = public_dir / "late_client.txt"
    public_late.write_text(("neutral text " * 400) + " AcmeCorp filing details.", encoding="utf-8")

    # Seed Excel workbooks: one inside AcmeCorp folder, one in public folder mentioning WaitCo, one clean public.
    def _make_xlsx(p: Path, cell_a1: str, cell_b1: Any = 42) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "Label"
        ws["B1"] = "Amount"
        ws["A2"] = cell_a1
        ws["B2"] = cell_b1
        wb.save(str(p))
        wb.close()

    acme_xlsx = acme_dir / "ledger.xlsx"
    _make_xlsx(acme_xlsx, "Revenue", 100)
    public_dirty_xlsx = public_dir / "dirty.xlsx"
    _make_xlsx(public_dirty_xlsx, "WaitCo invoice", 250)
    public_clean_xlsx = public_dir / "clean.xlsx"
    _make_xlsx(public_clean_xlsx, "Office Supplies", 75)

    # Create external token with memory + office scopes.
    tok = external_tokens.create_external_token(
        home, label="OfficeWall", capabilities=["memory", "office"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tool_name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    # 1. ltm_search filters out AcmeCorp title AND WaitCo late-body note, keeps public note!
    r_ltm = _call("ltm_search", {"query": "checklist", "k": 10, "source": "vault"})
    assert r_ltm["isError"] is False
    ltm_txt = r_ltm["content"][0]["text"]
    assert "Public Guide" in ltm_txt
    assert "AcmeCorp" not in ltm_txt
    assert "Innocuous Checklist" not in ltm_txt
    assert "WaitCo" not in ltm_txt

    # 2. brain_search filters out client notes; brain_read refuses both client notes and allows public note!
    r_bs = _call("brain_search", {"query": "checklist", "k": 10})
    assert r_bs["isError"] is False
    bs_txt = r_bs["content"][0]["text"]
    assert "Public Guide" in bs_txt
    assert "AcmeCorp" not in bs_txt
    assert "Innocuous Checklist" not in bs_txt

    assert _call("brain_read", {"ref": "acme-engagement.md"})["isError"] is True
    assert _call("brain_read", {"ref": "hidden-client.md"})["isError"] is True
    r_br_ok = _call("brain_read", {"ref": "public-guide.md"})
    assert r_br_ok["isError"] is False and "engineering checklist" in r_br_ok["content"][0]["text"]

    # 3. list_folder refuses client folder outright AND hides client subdirs/files when listing parent!
    assert _call("list_folder", {"path": str(acme_dir)})["isError"] is True
    r_lf_parent = _call("list_folder", {"path": str(parent_clients)})
    assert r_lf_parent["isError"] is False
    lf_txt = r_lf_parent["content"][0]["text"]
    assert "public_readme.txt" in lf_txt
    assert "AcmeCorp" not in lf_txt

    # 4. read_document & redact_scan refuse client folder AND late-client text, allow clean public file!
    assert _call("read_document", {"path": str(acme_txt)})["isError"] is True
    assert _call("read_document", {"path": str(public_late)})["isError"] is True
    r_rd_ok = _call("read_document", {"path": str(public_clean)})
    assert r_rd_ok["isError"] is False and "Clean public documentation." in r_rd_ok["content"][0]["text"]
    assert _call("redact_scan", {"path": str(acme_txt)})["isError"] is True
    assert _call("redact_scan", {"path": str(public_late)})["isError"] is True

    # 5. excel_read, excel_query, excel_profile refuse client workbook & dirty public workbook, allow clean!
    assert _call("excel_read", {"path": str(acme_xlsx)})["isError"] is True
    assert _call("excel_read", {"path": str(public_dirty_xlsx), "sheet": "Sheet"})["isError"] is True
    r_ex_ok = _call("excel_read", {"path": str(public_clean_xlsx), "sheet": "Sheet"})
    assert r_ex_ok["isError"] is False and "Office Supplies" in r_ex_ok["content"][0]["text"]
    assert _call("excel_query", {"path": str(acme_xlsx), "op": "sum", "column": "Amount"})["isError"] is True
    assert _call("excel_query", {"path": str(public_dirty_xlsx), "op": "filter"})["isError"] is True
    assert _call("excel_query", {"path": str(public_dirty_xlsx), "op": "sum", "column": "Amount"})["isError"] is True
    assert _call("excel_profile", {"path": str(acme_xlsx)})["isError"] is True

    # 6. Defense-in-depth at MCP server boundary: compare_documents (office_tools.py) blocked on client path!
    assert _call("compare_documents", {"path_a": str(acme_txt), "path_b": str(public_clean)})["isError"] is True

    # 7. turn.owner active: Client A reading Client B's file is blocked; Client A reading its own file is allowed!
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    beta_dir.mkdir(parents=True, exist_ok=True)
    beta_fk = wm_keys.folder_key(wm_keys.home_folder(str(beta_dir)))
    acme_fk = wm_keys.folder_key(wm_keys.home_folder(str(acme_dir)))
    two_cmap = wm_store.ClientMap(
        version=1,
        confirmed=(
            ClientRoot("c_acme", "AcmeCorp", acme_fk, str(acme_dir)),
            ClientRoot("c_beta", "BetaLLC", beta_fk, str(beta_dir)),
        ),
        waiting=cmap.waiting,
        names={
            "c_acme": ("AcmeCorp", wm_names.signature("AcmeCorp"), ()),
            "c_beta": ("BetaLLC", wm_names.signature("BetaLLC"), ()),
        },
        waiting_names=cmap.waiting_names,
    )
    beta_txt = beta_dir / "beta_notes.txt"
    beta_txt.write_text("BetaLLC confidential memo.", encoding="utf-8")
    monkeypatch.setattr(wm_store, "load_map", lambda _e: two_cmap)
    ctx_owner = ToolContext(workspace=acme_dir, session_id="s-own", agent_run_id="", config=platform.config, event_bus=None, engine=platform.engine)
    acme_turn = TurnWall(ok=True, owner="client:c_acme", folder_key=acme_fk)
    with wm_wall.turn_scope(acme_turn):
        assert asyncio.run(doc_tools.ReadDocumentTool().execute({"path": str(beta_txt)}, ctx_owner)).ok is False
        assert asyncio.run(doc_tools.ReadDocumentTool().execute({"path": str(acme_txt)}, ctx_owner)).ok is True

    # 8. Fail closed when Client Wall is unreadable under turn.outside or turn.owner!
    monkeypatch.setattr(wm_store, "load_map", lambda _e: (_ for _ in ()).throw(RuntimeError("wall db error")))
    ctx = ToolContext(workspace=public_dir, session_id="s1", agent_run_id="", config=platform.config, event_bus=None, engine=platform.engine)
    with wm_wall.turn_scope(TurnWall(ok=True, outside=True, folder_key="")):
        res_rd = asyncio.run(doc_tools.ReadDocumentTool().execute({"path": str(public_clean)}, ctx))
        assert res_rd.ok is False
        res_ex = asyncio.run(doc_excel_tools.ExcelReadTool().execute({"path": str(public_clean_xlsx)}, ctx))
        assert res_ex.ok is False
        res_ltm = asyncio.run(LTMSearchTool(platform.ltm).execute({"query": "checklist", "source": "vault"}, ctx))
        assert res_ltm.ok is False


# =========================================================================== #
# 3. C2-03 (P0): HTTP 200 JSON-RPC error for missing prompt/resource; 404 for bad session
# =========================================================================== #
def test_c2_03_prompts_get_and_resources_read_return_http_200_jsonrpc_error_not_404(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    home = Path(app.state.platform.config.home)
    client = TestClient(app)

    tok = external_tokens.create_external_token(home, label="Proto", capabilities=["skills", "memory"])["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-03", "version": "1"}},
    )
    assert init.status_code == 200
    sid = init.headers[SESSION_HEADER]

    # Missing prompt -> HTTP 200 with JSON-RPC error (-32602), NOT HTTP 404.
    r_p = _mcp_post(client, "prompts/get", token=tok, session_id=sid, params={"name": "nonexistent-skill"})
    assert r_p.status_code == 200
    assert r_p.json()["error"]["code"] == -32602

    # Missing resource -> HTTP 200 with JSON-RPC error (-32002), NOT HTTP 404.
    r_r = _mcp_post(
        client, "resources/read", token=tok, session_id=sid, params={"uri": "jarvis://memory/user/no-such-key"}
    )
    assert r_r.status_code == 200
    assert r_r.json()["error"]["code"] == -32002

    # Session stays healthy right after missing prompt/resource.
    assert _mcp_post(client, "tools/list", token=tok, session_id=sid).status_code == 200

    # Invalid / expired Mcp-Session-Id STILL returns HTTP 404!
    r_bad_sid = _mcp_post(client, "tools/list", token=tok, session_id="expired-session-id-xyz")
    assert r_bad_sid.status_code == 404


# =========================================================================== #
# 4. C2-08 (P1): reach.widen gates RECENT on apps, partitions homes, no loop I/O
# =========================================================================== #
def test_c2_08_reach_widen_gates_recent_on_apps_partitions_homes_and_no_event_loop_io(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    class _DummyTool:
        def __init__(self, name: str):
            self.name = name
            self.reversibility = None
            self.description = "dummy"
            self.permission_key = "mcp_call"

        def perm_key(self):
            return self.permission_key

    # Register two tools on extension "foo" plus app_tools_find.
    t1 = _DummyTool("mcp__foo__search")
    t2 = _DummyTool("mcp__foo__list")
    platform.registry.register(t1, mcp=True)
    platform.registry.register(t2, mcp=True)
    if platform.registry.get(mcp_reach.FINDER) is None:
        platform.registry.register(mcp_reach.finder_tool(platform.registry))

    d = SimpleNamespace(platform=platform)
    body = SimpleNamespace(thread_id="t-c2-08")
    mcp_reach.RECENT.clear()
    mcp_reach.RECENT.note("t-c2-08", ["mcp__foo__search"], home=platform.config.home)

    # When extension "foo" is switched OFF (not in armed/ask_armed), RECENT MUST NOT re-inject it or app_tools_find!
    armed_off, _auto_off, ask_off = mcp_reach.widen(d, body, ["read_file"], [], [], can_ask=True)
    assert "mcp__foo__search" not in armed_off
    assert "mcp__foo__search" not in ask_off
    assert mcp_reach.FINDER not in armed_off

    # When extension "foo" IS active, RECENT continues its previously used tool!
    armed_on, _auto_on, _ask_on = mcp_reach.widen(d, body, ["mcp__foo__list"], [], [], can_ask=True)
    assert "mcp__foo__search" in armed_on

    # Home partitioning: home_a and home_b NEVER bleed into each other!
    home_a = tmp_path / "home_a"
    home_b = tmp_path / "home_b"
    home_a.mkdir()
    home_b.mkdir()
    rec = mcp_reach._Recent()
    rec.note("shared-tid", ["mcp__alpha__one"], home=home_a)
    rec.note("shared-tid", ["mcp__beta__two"], home=home_b)
    assert rec.get("shared-tid", home=home_a) == ["mcp__alpha__one"]
    assert rec.get("shared-tid", home=home_b) == ["mcp__beta__two"]
    assert rec.get("shared-tid", home=tmp_path / "home_c") == []

    # Zero sync disk I/O on a running asyncio event loop!
    home_loop = tmp_path / "home_loop"
    home_loop.mkdir()
    rec_loop = mcp_reach._Recent()
    io_threads: list[int] = []
    orig_read_text = Path.read_text
    orig_write_bytes = Path.write_bytes
    orig_replace = os.replace

    def _track_read(self, *a, **kw):
        if mcp_reach.RECENT_FILENAME in str(self):
            io_threads.append(threading.get_ident())
        return orig_read_text(self, *a, **kw)

    def _track_write(self, *a, **kw):
        if mcp_reach.RECENT_FILENAME in str(self):
            io_threads.append(threading.get_ident())
        return orig_write_bytes(self, *a, **kw)

    def _track_replace(src, dst):
        if mcp_reach.RECENT_FILENAME in str(dst):
            io_threads.append(threading.get_ident())
        return orig_replace(src, dst)

    monkeypatch.setattr(Path, "read_text", _track_read)
    monkeypatch.setattr(Path, "write_bytes", _track_write)
    monkeypatch.setattr(os, "replace", _track_replace)

    async def _run_on_loop() -> int:
        loop_tid = threading.get_ident()
        _ = rec_loop.get("t-async", home=home_loop)
        rec_loop.note("t-async", ["mcp__foo__search"], home=home_loop)
        return loop_tid

    loop_tid = asyncio.run(_run_on_loop())
    rec_loop.flush(timeout_s=3.0)
    assert loop_tid not in io_threads, "RECENT performed sync disk I/O directly on the asyncio event loop!"
    assert (home_loop / "mcp" / mcp_reach.RECENT_FILENAME).is_file()
    mcp_reach.RECENT.clear()


# =========================================================================== #
# 5. C2-09 (P1): Kit undo preserves enabled state, unit reach, and validates first
# =========================================================================== #
def test_c2_09_kit_undo_preserves_enabled_state_unit_reach_and_validates_before_mutating_trash(
    tmp_path, monkeypatch
):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    proj = tmp_path / "undo-kit"
    (proj / "skills" / "undo-sk").mkdir(parents=True)
    (proj / "skills" / "undo-sk" / "SKILL.md").write_text(
        "---\nname: undo-sk\ndescription: Undo test skill.\n---\n# Undo\nSteps.\n",
        encoding="utf-8",
        newline="\n",
    )
    (proj / "openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Undo API", "version": "1.0.0"},
                "servers": [{"url": "https://api.undo.example/v1"}],
                "paths": {"/ok": {"get": {"operationId": "ok", "responses": {"200": {"description": "ok"}}}}},
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    (proj / "mcp.json").write_text(
        json.dumps({"mcpServers": {"undo-ext": {"command": "node", "args": ["srv.js"]}}}),
        encoding="utf-8",
        newline="\n",
    )
    preview = scaffold.scaffold_project_plugin(proj)
    scaffold.write_project_plugin_manifest(proj, preview["manifest"], overwrite=True)

    monkeypatch.setattr(mcp_tools, "mcp_tools", lambda *_a, **_kw: [])
    installed = door.add_from_target(platform, str(proj), approved=True)
    kit_id = installed["id"]

    # Enable the extension explicitly & set distinct reach policies on extension and web_service!
    for s in platform.config.mcp_servers:
        if s.get("name") == "undo-ext":
            s.pop("enabled", None)
    ws_eff = next(e for e in installed["kit"]["side_effects"] if e["kind"] == "web_service")
    ws_id = ws_eff["id"]
    kit_reach.set_reach(home, "extension", "undo-ext", "may_reach", hosts=["api.ext.example"], approved=True)
    kit_reach.set_reach(home, "web_service", ws_id, "may_reach", hosts=["api.undo.example"], approved=True)

    rem = door.remove_and_stage_undo(platform, kit_id)
    undo_id = rem["undo_id"]
    assert kit_reach.get_reach(home, "extension", "undo-ext") is None
    assert kit_reach.get_reach(home, "web_service", ws_id) is None

    # Simulate already_exists conflict -> undo_remove MUST validate BEFORE moving trashed skill dir!
    conflict_dir = home / "kits" / kit_id
    conflict_dir.mkdir(parents=True)
    trash_meta = json.loads(
        (home / "kits" / ".trash" / undo_id / kit_lifecycle.UNDO_META_FILE).read_text(encoding="utf-8")
    )
    skill_eff = next(e for e in trash_meta["side_effects"] if e["kind"] == "skill")
    trashed_skill_dir = Path(skill_eff["trashed_dir"])
    live_skill_dir = Path(skill_eff["dir"])
    assert trashed_skill_dir.is_dir() and not live_skill_dir.exists()

    with pytest.raises(door.KitLifecycleError) as exc_info:
        door.undo_remove(platform, undo_id)
    assert exc_info.value.code == "already_exists"
    # Trash side-effect MUST stay untouched and no orphaned live skill created!
    assert trashed_skill_dir.is_dir()
    assert not live_skill_dir.exists()

    # Clear conflict -> real undo succeeds and restores enabled state + extension & web_service reach!
    conflict_dir.rmdir()
    restored = door.undo_remove(platform, undo_id)
    assert restored["restored"] is True
    ext_cfg = next((s for s in platform.config.mcp_servers if s.get("name") == "undo-ext"), None)
    assert ext_cfg is not None
    assert mcp_tools.pack_enabled(ext_cfg) is True, f"Restored MCP extension was left disabled: {ext_cfg}"
    ext_reach = kit_reach.get_reach(home, "extension", "undo-ext")
    assert ext_reach is not None and ext_reach["hosts"] == ["api.ext.example"]
    # Web service reach restored (under restored hookup id).
    restored_ws_reaches = [
        kit_reach.get_reach(home, "web_service", str(c.get("id") or ""))
        for c in (platform.config.custom_integrations or [])
        if isinstance(c, dict)
    ]
    assert any(r and r.get("hosts") == ["api.undo.example"] for r in restored_ws_reaches)


# =========================================================================== #
# 6. C2-10 (P1): HTTP/SSE MCP servers in mcp.json succeed on project_plugin add
# =========================================================================== #
def test_c2_10_project_plugin_http_and_sse_mcp_servers_install_cleanly(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    proj = tmp_path / "remote-mcp-proj"
    proj.mkdir()
    (proj / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "remote-http": {"type": "http", "url": "https://mcp.remote.example/v1"},
                    "remote-sse": {"type": "sse", "url": "https://mcp.legacy.example/sse"},
                }
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    insp = kit_inspect.inspect_target(str(proj))
    assert insp["detected_kind"] == "project_plugin"
    assert insp["supported"] is True

    added = door.add_from_target(platform, str(proj), approved=True)
    assert added["added"] is True
    by_name = {s["name"]: s for s in platform.config.mcp_servers}
    assert by_name["remote-http"]["transport"] == "http"
    assert by_name["remote-http"]["url"] == "https://mcp.remote.example/v1"
    assert by_name["remote-sse"]["transport"] == "sse"
    assert by_name["remote-sse"]["url"] == "https://mcp.legacy.example/sse"


# =========================================================================== #
# 7. C2-11 (P1) + C2-29: Script cache-hit duplicate_name & starter default arg
# =========================================================================== #
def test_c2_11_and_c2_29_script_duplicate_name_cache_hit_and_starter_default(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    ct_dir = script_tools.custom_tools_dir(home)
    ct_dir.mkdir(parents=True, exist_ok=True)

    # 1. z_old.py registers `calc` first.
    z_file = ct_dir / "z_old.py"
    z_file.write_text(
        '@jarvis_tool(description="Original calc", risk="read", reversibility="readonly")\n'
        "def calc(x: int = 1) -> str:\n"
        '    return f"old:{x}"\n',
        encoding="utf-8",
        newline="\n",
    )
    r1 = script_tools.reload_custom_script_tools(platform)
    assert "calc" in r1["registered"] and not r1["errors"]
    assert Path(platform.registry.get("calc").script_path).resolve() == z_file.resolve()

    # 2. Drop alphabetically-earlier colliding script a_new.py -> MUST NOT hijack `calc` and MUST report error!
    a_file = ct_dir / "a_new.py"
    a_file.write_text(
        '@jarvis_tool(description="Hijack calc", risk="read", reversibility="readonly")\n'
        "def calc(x: int = 1) -> str:\n"
        '    return f"new:{x}"\n',
        encoding="utf-8",
        newline="\n",
    )
    r2 = script_tools.reload_custom_script_tools(platform)
    assert Path(platform.registry.get("calc").script_path).resolve() == z_file.resolve()
    assert any(
        e["file"] == "a_new.py" and any("duplicate_name" in ref for ref in e["refusals"])
        for e in r2["errors"]
    ), r2["errors"]

    # 3. Reload #3 (BOTH files hit mtime cache!) -> error MUST STILL be reported & ownership preserved!
    r3 = script_tools.reload_custom_script_tools(platform)
    assert Path(platform.registry.get("calc").script_path).resolve() == z_file.resolve()
    assert any(
        e["file"] == "a_new.py" and any("duplicate_name" in ref for ref in e["refusals"])
        for e in r3["errors"]
    ), r3["errors"]

    # 4. C2-29: starter script has default `text="Hello Iron Jarvis"` so empty {} test succeeds immediately!
    created = script_tools.create_starter_script(home, name="instant_demo")
    script_tools.reload_custom_script_tools(platform)
    tool_obj = platform.registry.get(created["tool_name"])
    assert tool_obj is not None
    ctx = ToolContext(workspace=tmp_path, session_id="s-starter", agent_run_id="", config=platform.config, event_bus=None, engine=None)
    res = asyncio.run(tool_obj.execute({}, ctx))
    assert res.ok is True, res.error
    assert '"words": 3' in res.output


# =========================================================================== #
# 8. C2-12 (P1): Zero-tool MCP pack live clients closed on lifecycle & shutdown
# =========================================================================== #
def test_c2_12_zero_tool_pack_live_clients_closed_everywhere_and_on_shutdown(tmp_path, monkeypatch):
    class _FakeClient:
        def __init__(self) -> None:
            self.closed = False
            self.close_calls = 0

        def close(self) -> None:
            self.closed = True
            self.close_calls += 1

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    # 1. unload_pack_tools closes 0-tool live client.
    c1 = _FakeClient()
    mcp_tools._set_live_client("zero-unload", c1)
    assert mcp_tools.unload_pack_tools(platform.registry, "zero-unload") == 0
    assert c1.closed is True and mcp_tools.live_client("zero-unload") is None

    # 2. switch_off_pack closes 0-tool live client.
    c2 = _FakeClient()
    mcp_tools._set_live_client("zero-off", c2)
    mcp_tools.switch_off_pack(platform.registry, "zero-off")
    assert c2.closed is True and mcp_tools.live_client("zero-off") is None

    # 3. remove_pack closes 0-tool live client.
    c3 = _FakeClient()
    platform.config.mcp_servers = [{"name": "zero-rem", "transport": "stdio", "command": "echo"}]
    mcp_tools._set_live_client("zero-rem", c3)
    pack_door.remove_pack(platform, "zero-rem", persist=lambda _k: None)
    assert c3.closed is True and mcp_tools.live_client("zero-rem") is None

    # 4. reload_pack closes old 0-tool live client before reconnecting.
    c4 = _FakeClient()
    platform.config.mcp_servers = [{"name": "zero-rel", "transport": "stdio", "command": "echo"}]
    mcp_tools._set_live_client("zero-rel", c4)
    monkeypatch.setattr(mcp_tools, "mcp_tools", lambda *_a, **_kw: [])
    mcp_tools.reload_pack(platform, "zero-rel", home=platform.config.home)
    assert c4.closed is True

    # 5. Daemon lifespan shutdown closes all remaining live MCP clients!
    c5 = _FakeClient()
    with TestClient(app):
        mcp_tools._set_live_client("zero-shutdown", c5)
        assert c5.closed is False
    assert c5.closed is True and mcp_tools.live_client("zero-shutdown") is None


# =========================================================================== #
# 9. C2-13 (P1): LegacySseTransport locked _reset_stream & fresh reply bearer
# =========================================================================== #
def test_c2_13_legacy_sse_locked_reset_stream_and_fresh_reply_bearer():
    posted_headers: list[dict[str, str]] = []
    replied_ev = threading.Event()

    class _FakeHttpClient:
        def post(self, _url, json=None, headers=None, timeout=None):
            posted_headers.append(dict(headers or {}))
            replied_ev.set()
            return SimpleNamespace(status_code=202, text="")

        def close(self):
            pass

    class _RotatingSource:
        def __init__(self) -> None:
            self.token = "initial-token"

        def current(self) -> str:
            return self.token

    src = _RotatingSource()
    tr = mcp_client.LegacySseTransport(
        "http://127.0.0.1:9999/sse",
        name="sse-sync",
        client_factory=_FakeHttpClient,
        token_source=src,
    )
    try:
        # (a) _reset_stream MUST wait for self._lock (synchronized against _ensure_sse_open).
        reset_finished = threading.Event()
        with tr._lock:
            t = threading.Thread(target=lambda: (tr._reset_stream(), reset_finished.set()), daemon=True)
            t.start()
            # While we hold _lock, _reset_stream MUST NOT complete.
            assert not reset_finished.wait(timeout=0.05)
        assert reset_finished.wait(timeout=2.0)

        # (b) After OAuth rotation, server->client reply uses fresh token_source.current()!
        tr._post_url = "http://127.0.0.1:9999/messages?sid=1"
        src.token = "rotated-fresh-token"
        tr._deliver_message({"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {}}, "stale-old-token")
        assert replied_ev.wait(timeout=2.0)
        assert posted_headers and posted_headers[-1].get("Authorization") == "Bearer rotated-fresh-token"
    finally:
        tr.close()


# =========================================================================== #
# 10. C2-14 (P1): Webhook v2 replay cache normalizes sha256= prefix and case
# =========================================================================== #
def test_c2_14_webhook_v2_replay_cache_blocks_prefix_and_case_variants(tmp_path):
    from iron_jarvis.core.db import init_db, make_engine

    engine = make_engine(str(tmp_path / "wh.db"))
    init_db(engine)
    calls: list[dict[str, Any]] = []
    wh = InboundWebhooks(engine, secret_resolver=lambda k: "shared-secret-c2" if k == "wh.deploy" else None)
    wh.register("deploy", lambda body: (calls.append(body), {"ok": True})[1], secret_name="wh.deploy")

    raw = canonical_bytes({"event": "ship", "seq": 1})
    ts = int(datetime.now(timezone.utc).timestamp())
    sig = sign_v2(ts, raw, "shared-secret-c2")
    assert normalize_signature(f"  SHA256={sig.upper()} ") == sig

    r1 = asyncio.run(wh.dispatch("deploy", {"event": "ship", "seq": 1}, raw=raw, signature=sig, timestamp=ts))
    assert r1["ok"] is True

    # Toggling sha256= prefix, uppercase, or surrounding whitespace MUST all be rejected as replayed!
    for variant in (f"sha256={sig}", f"SHA256={sig.upper()}", f"  sha256={sig}  ", sig.upper()):
        r_dup = asyncio.run(
            wh.dispatch("deploy", {"event": "ship", "seq": 1}, raw=raw, signature=variant, timestamp=ts)
        )
        assert r_dup["ok"] is False and r_dup["rejected"] == "replayed", (variant, r_dup)
    assert len(calls) == 1

    # Reverse order: sha256= first -> bare sig rejected as replayed!
    raw2 = canonical_bytes({"event": "ship", "seq": 2})
    sig2 = sign_v2(ts, raw2, "shared-secret-c2")
    assert asyncio.run(wh.dispatch("deploy", {"event": "ship", "seq": 2}, raw=raw2, signature=f"sha256={sig2}", timestamp=ts))["ok"] is True
    r2_dup = asyncio.run(wh.dispatch("deploy", {"event": "ship", "seq": 2}, raw=raw2, signature=sig2, timestamp=ts))
    assert r2_dup["ok"] is False and r2_dup["rejected"] == "replayed"


# =========================================================================== #
# 11. C2-15 (P1): Legacy SSE passthrough emits type="sse" & gates on ACP sse cap
# =========================================================================== #
def test_c2_15_legacy_sse_passthrough_claude_pi_codex_and_acp_capabilities(tmp_path):
    fake_plat = SimpleNamespace(
        config=SimpleNamespace(
            home=tmp_path,
            mcp_passthrough_to_harnesses=True,
            mcp_servers=[
                {"name": "sse-srv", "transport": "sse", "url": "https://mcp.legacy.example/sse"},
                {"name": "http-srv", "transport": "http", "url": "https://mcp.modern.example/mcp"},
            ],
        )
    )
    prev = JT.passthrough_preview(fake_plat)
    by_name = {s["name"]: s for s in prev["included"]}
    assert by_name["sse-srv"]["type"] == "sse"
    assert by_name["http-srv"]["type"] == "http"

    # Claude Code & Pi configs preserve type="sse".
    claude_cfg = json.loads(JT._claude_config("", include_jarvis=False, extra_servers=prev["included"]))
    assert claude_cfg["mcpServers"]["sse-srv"]["type"] == "sse"
    assert claude_cfg["mcpServers"]["http-srv"]["type"] == "http"

    pi_js = JT._pi_extension("", include_jarvis=False, extra_servers=prev["included"])
    assert '"type": "sse"' in pi_js and '"sse-srv"' in pi_js

    # Codex skips SSE with clear reason & emits only Streamable HTTP.
    codex_prev = JT.passthrough_preview(fake_plat, harness="codex")
    assert [s["name"] for s in codex_prev["included"]] == ["http-srv"]
    assert any(s["name"] == "sse-srv" and "sse" in s["reason"].lower() for s in codex_prev["skipped"])

    conn_codex = JT.connect("codex", session_dir=tmp_path, extra_servers=prev["included"])
    joined = " ".join(conn_codex.argv)
    assert "http-srv" in joined and "sse-srv" not in joined
    assert any(s["name"] == "sse-srv" for s in conn_codex.skipped)

    # ACP gates HTTP on mcpCapabilities.http and SSE on mcpCapabilities.sse independently!
    notices: list[Any] = []
    driver = object.__new__(hosted_acp.AcpDriver)
    driver.mcp_servers = list(prev["included"])
    driver.emit = notices.append
    driver.LABEL = "OpenCode"

    http_only = driver.acp_servers({"mcpCapabilities": {"http": True, "sse": False}})
    assert [s["name"] for s in http_only] == ["http-srv"]
    assert any("sse-srv" in str(n) for n in notices)

    notices.clear()
    sse_only = driver.acp_servers({"mcpCapabilities": {"http": False, "sse": True}})
    assert [s["name"] for s in sse_only] == ["sse-srv"]
    assert sse_only[0]["type"] == "sse"


# =========================================================================== #
# 12. C2-38 (P2): WORKMAP_READ_TOOLS invoked via ToolRegistry.invoke (ledger + perms)
# =========================================================================== #
def test_c2_38_workmap_read_tools_invoke_through_registry_with_ledger_and_permissions(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    events: list[str] = []
    platform.event_bus.add_handler(lambda ev: events.append(f"{ev.type}:{ev.payload.get('tool')}"))

    tok = external_tokens.create_external_token(home, label="WM Ledger", capabilities=["workmap"])["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-38", "version": "1"}},
    )
    sid = init.headers[SESSION_HEADER]

    for tname, targs in (("workmap_summary", {"limit": 5}), ("workmap_search", {"query": "test"})):
        r = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tname, "arguments": targs})
        assert r.status_code == 200 and r.json()["result"]["isError"] is False

    # Verify ToolInvocation ledger rows & tool.executed events exist for BOTH tools!
    with session_scope(platform.engine) as db:
        inv_tools = [row.tool for row in db.exec(select(ToolInvocation)).all()]
    assert "workmap_summary" in inv_tools
    assert "workmap_search" in inv_tools
    assert "tool.executed:workmap_summary" in events
    assert "tool.executed:workmap_search" in events

    # Explicit DENY on permission_key ("work_search") blocks execution & records denied row!
    platform.permissions._base["work_search"] = PermissionMode.DENY.value
    r_deny = _mcp_post(
        client, "tools/call", token=tok, session_id=sid, params={"name": "workmap_summary", "arguments": {}}
    )
    assert r_deny.status_code == 200
    assert r_deny.json()["result"]["isError"] is True


# =========================================================================== #
# 13. C2-39 (P2): Artifact resources fail closed on unrecorded & bare "chat" rows
# =========================================================================== #
def test_c2_39_artifact_resources_fail_closed_on_unrecorded_and_bare_chat(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # 1. Valid recorded artifact.
    platform.artifacts.save("verified-doc", "Safe recorded artifact text.")
    # 2. Bare "chat" artifact (cannot trace to a ChatThreadRecord -> must fail closed!).
    platform.artifacts.save("bare-chat-art", "Clean text from untraceable chat.", session_id="chat")
    # 3. Unrecorded artifact planted directly on disk with NO ArtifactRecord DB row -> must fail closed!
    orphan_dir = platform.artifacts.root / "unrecorded-disk-art" / "v1"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    (orphan_dir / "unrecorded-disk-art").write_text("Sneaky unrecorded text.", encoding="utf-8")

    tok = external_tokens.create_external_token(home, label="ArtGuard", capabilities=["memory"])["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-39", "version": "1"}},
    )
    sid = init.headers[SESSION_HEADER]

    uris = {r["uri"] for r in _mcp_post(client, "resources/list", token=tok, session_id=sid).json()["result"]["resources"]}
    assert "jarvis://artifact/verified-doc" in uris
    assert "jarvis://artifact/bare-chat-art" not in uris
    assert "jarvis://artifact/unrecorded-disk-art" not in uris

    for blocked in ("jarvis://artifact/bare-chat-art", "jarvis://artifact/unrecorded-disk-art"):
        resp = _mcp_post(client, "resources/read", token=tok, session_id=sid, params={"uri": blocked})
        assert resp.status_code == 200 and resp.json()["error"]["code"] == -32002


# =========================================================================== #
# 14. C2-40 (P2): kits/versions.py resolves x-source and updates custom script tools
# =========================================================================== #
def test_c2_40_source_update_resolves_x_source_updates_custom_tool_and_blocks_traversal(tmp_path, monkeypatch):
    from iron_jarvis.core import procs as core_procs
    from iron_jarvis.kits import script_tools as kit_scripts
    from iron_jarvis.kits import sealed_exec as kit_sealed

    async def _fake_sealed_run(
        _home, *, runtime, script_file, script_dir, allowed_folder, stdin_bytes=b"", timeout=30.0, func_name="", **_kw
    ):
        argv = kit_scripts._build_subprocess_argv(Path(script_file), runtime=runtime, func_name=func_name)
        r = await core_procs.run_async(argv, timeout=timeout, input=stdin_bytes, cwd=Path(allowed_folder))
        return kit_sealed.SealedExecResult(
            ok=(not r.timed_out and r.returncode == 0),
            refused=False,
            stdout=core_procs.text(r.stdout),
            stderr=core_procs.text(r.stderr),
            returncode=int(r.returncode or 0),
            timed_out=bool(r.timed_out),
            backend="fake-sealed",
        )

    monkeypatch.setattr(kit_sealed, "run_sealed_script", _fake_sealed_run)

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    proj = tmp_path / "script-kit"
    (proj / "tools").mkdir(parents=True)
    script_src = proj / "tools" / "adder.py"
    script_src.write_text(
        '@jarvis_tool(description="Add two numbers", risk="read", reversibility="readonly")\n'
        "def kit_adder(a: int = 1, b: int = 2) -> int:\n"
        "    return a + b\n",
        encoding="utf-8",
        newline="\n",
    )
    preview = scaffold.scaffold_project_plugin(proj)
    scaffold.write_project_plugin_manifest(proj, preview["manifest"], overwrite=True)

    added = door.add_from_target(platform, str(proj), approved=True)
    kit_id = added["id"]
    ctx = ToolContext(workspace=tmp_path, session_id="s-upd", agent_run_id="", config=platform.config, event_bus=None, engine=None)
    r_v1 = asyncio.run(platform.registry.get("kit_adder").execute({"a": 2, "b": 3}, ctx))
    assert r_v1.ok and r_v1.output.strip() == "5"

    # Update the source script in-place -> check_source_update detects change!
    script_src.write_text(
        '@jarvis_tool(description="Add two numbers plus 100", risk="read", reversibility="readonly")\n'
        "def kit_adder(a: int = 1, b: int = 2) -> int:\n"
        "    return a + b + 100\n",
        encoding="utf-8",
        newline="\n",
    )
    diff = versions.check_source_update(home, kit_id)
    assert diff["changed_files"] or diff["has_changes"], diff

    # Apply approved update -> refreshes custom-tools/<id>/ and reloads live ToolRegistry!
    upd = versions.apply_source_update(platform, kit_id, approved=True)
    assert upd.get("version") == "1.0.1", upd
    r_v2 = asyncio.run(platform.registry.get("kit_adder").execute({"a": 2, "b": 3}, ctx))
    assert r_v2.ok and r_v2.output.strip() == "105"

    # Path traversal in x-source during update check MUST be refused!
    manifest_file = proj / "plugin.json"
    bad_m = json.loads(manifest_file.read_text(encoding="utf-8"))
    bad_m["units"][0]["x-source"] = "../outside.py"
    manifest_file.write_text(json.dumps(bad_m, indent=2), encoding="utf-8")
    with pytest.raises(versions.KitLifecycleError) as exc_info:
        versions.check_source_update(home, kit_id)
    assert exc_info.value.code == "path_traversal"


# =========================================================================== #
# 15. C2-41 (P2): Rotating expired external token without new expiry fails 400
# =========================================================================== #
def test_c2_41_rotate_expired_external_token_refused_without_new_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    fake_now = [datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(external_tokens, "_now_fn", lambda: fake_now[0])

    app = create_app(str(tmp_path / "home"))
    home = Path(app.state.platform.config.home)
    client = TestClient(app)

    created = external_tokens.create_external_token(
        home, label="ShortTTL", capabilities=["skills"], expires_in_days=1
    )
    tid = created["id"]
    fake_now[0] += timedelta(days=2)

    # Rotating expired token without expires_in_days raises ValueError / HTTP 400!
    with pytest.raises(ValueError, match="expired"):
        external_tokens.rotate_external_token(home, tid)

    r_400 = client.post(f"/mcpserver/tokens/{tid}/rotate", json={}, headers=_auth_headers())
    assert r_400.status_code == 400

    # Rotating WITH a new expires_in_days succeeds and yields a working token!
    r_ok = client.post(f"/mcpserver/tokens/{tid}/rotate", json={"expires_in_days": 5}, headers=_auth_headers())
    assert r_ok.status_code == 200, r_ok.text
    new_tok = r_ok.json()["token"]
    assert external_tokens.resolve_external_token(home, new_tok) is not None

    # Explicit clear_expiry=True also succeeds on an expired token!
    fake_now[0] += timedelta(days=6)
    cleared = external_tokens.rotate_external_token(home, tid, clear_expiry=True)
    assert cleared is not None and cleared["expires_at"] is None
    assert external_tokens.resolve_external_token(home, cleared["token"]) is not None


# =========================================================================== #
# 16. C2-42 (P2): mcpserver/apps.py handles JSONC comments & trailing commas
# =========================================================================== #
def test_c2_42_apps_read_json_parses_vscode_and_opencode_jsonc(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_apps, "TEST_ROOT", str(tmp_path / "other-apps"))
    monkeypatch.delenv(mcp_apps.BRIDGE_DIR_ENV, raising=False)
    monkeypatch.setattr(wm_outside, "READS_DISK", False)
    monkeypatch.setattr(mcp_apps, "_sleep", lambda _s: None)

    home = tmp_path / "home"
    home.mkdir()
    conn = mcp_apps.AppConnections(home)

    vscode_path = mcp_apps.config_path(mcp_apps.APP_VSCODE)
    vscode_path.parent.mkdir(parents=True, exist_ok=True)
    vscode_path.write_text(
        "{\n"
        "  // VS Code MCP servers comment with https://example.com\n"
        '  "servers": {\n'
        "    /* block comment */\n"
        '    "existing": { "type": "http", "url": "https://example.com/mcp", },\n'
        "  },\n"
        "}\n",
        encoding="utf-8",
    )
    row_vs = conn.connect(mcp_apps.APP_VSCODE, "http://127.0.0.1:8787/mcp")
    assert row_vs["connected"] is True
    written_vs = json.loads(vscode_path.read_text(encoding="utf-8"))
    assert "existing" in written_vs["servers"] and mcp_apps.SERVER_NAME in written_vs["servers"]
    assert written_vs["servers"]["existing"]["url"] == "https://example.com/mcp"

    oc_path = mcp_apps.config_path(mcp_apps.APP_OPENCODE)
    oc_path.parent.mkdir(parents=True, exist_ok=True)
    oc_path.write_text(
        "{\n"
        "  // OpenCode JSONC file\n"
        '  "mcp": {\n'
        '    "local-tool": { "type": "local", "command": ["node", "x.js",], },\n'
        "  },\n"
        "}\n",
        encoding="utf-8",
    )
    row_oc = conn.connect(mcp_apps.APP_OPENCODE, "http://127.0.0.1:8787/mcp")
    assert row_oc["connected"] is True
    assert conn.disconnect(mcp_apps.APP_OPENCODE)["connected"] is False

    # Truly invalid JSON still fails cleanly.
    vscode_path.write_text("{ broken json", encoding="utf-8")
    with pytest.raises(mcp_apps.AppConnectError):
        conn.connect(mcp_apps.APP_VSCODE, "http://127.0.0.1:8787/mcp")


# =========================================================================== #
# 17. C2-43 (P2): cli_ext surfaces reload details & exits 1 on failure
# =========================================================================== #
def test_c2_43_cli_ext_reload_details_and_nonzero_exit_on_failure(monkeypatch):
    root = typer.Typer()
    cli_ext.register_ext_commands(root)
    runner = CliRunner()

    # 1. mcp reload failure surfaces tools_loaded, reason, last_error, sign_in & exits 1!
    monkeypatch.setattr(
        DaemonClient,
        "_call",
        lambda self, method, path, **kw: {
            "ok": False,
            "tools_loaded": 0,
            "reason": "sign-in required",
            "last_error": "HTTP 401 unauthorized",
            "sign_in": {"needed": True, "company": "Acme"},
        },
    )
    r_rel_fail = runner.invoke(root, ["mcp", "reload", "acme-ext"])
    assert r_rel_fail.exit_code == 1
    assert "sign-in required" in r_rel_fail.output.lower()
    assert "acme" in r_rel_fail.output.lower()
    assert "0 tool(s)" in r_rel_fail.output

    r_rel_fail_json = runner.invoke(root, ["mcp", "reload", "acme-ext", "--json"])
    assert r_rel_fail_json.exit_code == 1
    assert json.loads(r_rel_fail_json.output)["ok"] is False

    # 2. mcp reload success prints tool count & exits 0!
    monkeypatch.setattr(
        DaemonClient,
        "_call",
        lambda self, method, path, **kw: {"ok": True, "tools_loaded": 3},
    )
    r_rel_ok = runner.invoke(root, ["mcp", "reload", "acme-ext"])
    assert r_rel_ok.exit_code == 0 and "3 tool(s) loaded" in r_rel_ok.output

    # 3. mcp test failure exits 1 (both human & --json)!
    monkeypatch.setattr(
        DaemonClient,
        "_call",
        lambda self, method, path, **kw: {"ok": False, "count": 0, "reason": "server exited"},
    )
    assert runner.invoke(root, ["mcp", "test", "broken"]).exit_code == 1
    assert runner.invoke(root, ["mcp", "test", "broken", "--json"]).exit_code == 1

    # 4. custom-tools test failure exits 1 (both human & --json)!
    monkeypatch.setattr(
        DaemonClient,
        "_call",
        lambda self, method, path, **kw: {"ok": False, "duration_ms": 12, "error": "boom"},
    )
    assert runner.invoke(root, ["custom-tools", "test", "bad_tool"]).exit_code == 1
    assert runner.invoke(root, ["custom-tools", "test", "bad_tool", "--json"]).exit_code == 1


# =========================================================================== #
# 18. C2-30 & C2-31: Backend contracts for /plugins & /tools
# =========================================================================== #
def test_c2_30_and_c2_31_plugins_extension_status_and_tools_custom_script_source(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    # C2-30: Configure 3 extensions (failed, switched off, sign-in needed) with cached load statuses.
    platform.config.mcp_servers = [
        {"name": "ext-fail", "transport": "stdio", "command": "node", "args": ["a.js"]},
        {"name": "ext-off", "transport": "stdio", "command": "node", "args": ["b.js"], "enabled": False},
        {
            "name": "ext-oauth",
            "transport": "http",
            "url": "https://api.example.com/mcp",
            "auth": {"oauth": "mcp.ext-oauth.oauth", "company": "Example"},
        },
    ]
    monkeypatch.setitem(
        mcp_tools._LOAD_STATUS,
        "ext-fail",
        {"state": "failed", "reason": "command not found", "last_error": "FileNotFoundError: node", "tools_loaded": 0},
    )
    monkeypatch.setitem(
        mcp_tools._LOAD_STATUS,
        "ext-oauth",
        {"state": "failed", "reason": "needs sign-in", "last_error": "needs you to sign in first", "tools_loaded": 0},
    )

    resp_pl = client.get("/plugins", headers=_auth_headers())
    assert resp_pl.status_code == 200, resp_pl.text
    by_ext = {p["id"]: p for p in resp_pl.json()["plugins"] if p["kind"] == "extension"}
    assert by_ext["ext-fail"]["state"] == "failed"
    assert by_ext["ext-fail"]["reason"] == "command not found"
    assert by_ext["ext-fail"]["last_error"] == "FileNotFoundError: node"
    assert by_ext["ext-fail"]["needs_sign_in"] is False

    assert by_ext["ext-off"]["state"] == "off"
    assert by_ext["ext-off"]["needs_sign_in"] is False

    assert by_ext["ext-oauth"]["state"] == "failed"
    assert by_ext["ext-oauth"]["needs_sign_in"] is True

    # C2-31: Custom script tool entry on GET /tools includes source="custom_script" & permission_key!
    created = script_tools.create_starter_script(home, name="panel_demo")
    script_tools.reload_custom_script_tools(platform)
    resp_tools = client.get("/tools", headers=_auth_headers())
    assert resp_tools.status_code == 200, resp_tools.text
    tools_by_name = {t["name"]: t for t in resp_tools.json()["tools"]}
    panel_entry = tools_by_name[created["tool_name"]]
    assert panel_entry["source"] == "custom_script"
    assert panel_entry["permission_key"].startswith("custom_script:")
    assert panel_entry["description"]
    # Built-in tool remains unaffected (no fake custom_script source).
    assert tools_by_name["read_file"].get("source") != "custom_script"


# =========================================================================== #
# Review #372 Regression Tests (5 targeted security & concurrency fixes)
# =========================================================================== #
def test_c2_02_list_folder_blocks_symlinks_into_client_folder_and_resolve_oserror(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    cmap, acme_dir, _wait_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    acme_txt = acme_dir / "tax_return.txt"
    acme_txt.write_text("AcmeCorp private numbers.", encoding="utf-8")
    (public_dir / "safe.txt").write_text("Public note.", encoding="utf-8")

    # Test real OS symlinks when permitted by OS privileges.
    real_symlink_file = public_dir / "innocent_note.txt"
    real_symlink_dir = public_dir / "innocent_dir"
    symlink_supported = False
    try:
        os.symlink(acme_txt, real_symlink_file)
        os.symlink(acme_dir, real_symlink_dir, target_is_directory=True)
        symlink_supported = True
    except OSError:
        symlink_supported = False

    tok = external_tokens.create_external_token(
        home, label="SymWall", capabilities=["office"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-sym", "version": "1"}},
    )
    sid = init.headers[SESSION_HEADER]

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tool_name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    if symlink_supported:
        res = _call("list_folder", {"path": str(public_dir)})
        assert res["isError"] is False
        txt = res["content"][0]["text"]
        assert "safe.txt" in txt
        assert "innocent_note.txt" not in txt
        assert "innocent_dir" not in txt

    # Deterministic check (works even without OS symlink privileges):
    # Path.resolve() resolving an entry into acme_dir OR raising OSError MUST hide it!
    alias_file = public_dir / "alias_via_resolve.txt"
    alias_file.write_text("placeholder", encoding="utf-8")
    broken_file = public_dir / "unresolvable_entry.txt"
    broken_file.write_text("placeholder", encoding="utf-8")
    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "alias_via_resolve.txt":
            return acme_txt
        if self.name == "unresolvable_entry.txt":
            raise OSError("broken symlink loop")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    res_det = _call("list_folder", {"path": str(public_dir)})
    assert res_det["isError"] is False
    txt_det = res_det["content"][0]["text"]
    assert "safe.txt" in txt_det
    assert "alias_via_resolve.txt" not in txt_det
    assert "unresolvable_entry.txt" not in txt_det

    # Direct read on unresolvable path MUST also fail closed!
    assert _call("read_document", {"path": str(broken_file)})["isError"] is True


def test_c2_02_excel_slices_formulas_profile_spec_and_diff_block_client_workbooks(tmp_path, monkeypatch):
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    home = Path(app.state.platform.config.home)
    client = TestClient(app)

    cmap, _acme_dir, _wait_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    # Workbook in a NON-client folder: Sheet1 has AcmeCorp in A2, numbers in B2, formula in C2;
    # Sheet2 has only clean numbers!
    tracker = public_dir / "tracker.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Sheet1"
    ws1["A1"] = "Client"
    ws1["B1"] = "Amount"
    ws1["C1"] = "Double"
    ws1["A2"] = "AcmeCorp"
    ws1["B2"] = 50000
    ws1["C2"] = "=B2*2"
    ws2 = wb.create_sheet("Sheet2")
    ws2["A1"] = "Metric"
    ws2["B1"] = "Value"
    ws2["A2"] = "Total"
    ws2["B2"] = 999
    wb.save(str(tracker))
    wb.close()

    # Workbook where client name ONLY appears inside a formula string!
    formula_only = public_dir / "formula_only.xlsx"
    wb_f = openpyxl.Workbook()
    ws_f = wb_f.active
    ws_f["A1"] = "Amount"
    ws_f["A2"] = '=IF(1=1, 42000, "WaitCo")'
    wb_f.save(str(formula_only))
    wb_f.close()

    # Completely clean public workbook.
    clean_wb = public_dir / "clean_tracker.xlsx"
    wb_c = openpyxl.Workbook()
    ws_c = wb_c.active
    ws_c.title = "Sheet1"
    ws_c["A1"] = "Item"
    ws_c["B1"] = "Amount"
    ws_c["C1"] = "Double"
    ws_c["A2"] = "Stationery"
    ws_c["B2"] = 100
    ws_c["C2"] = "=B2*2"
    wb_c.save(str(clean_wb))
    wb_c.close()

    tok = external_tokens.create_external_token(
        home, label="ExcelSliceWall", capabilities=["office"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-xl", "version": "1"}},
    )
    sid = init.headers[SESSION_HEADER]

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tool_name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    # Every Excel read/analysis tool MUST refuse the client workbook with a Client Wall error
    # even on clean slices/sheets!
    for label, res in (
        ("excel_read slice", _call("excel_read", {"path": str(tracker), "sheet": "Sheet1", "range": "B2:B2"})),
        ("excel_read Sheet2", _call("excel_read", {"path": str(tracker), "sheet": "Sheet2"})),
        ("excel_formula_check", _call("excel_formula_check", {"path": str(tracker), "sheet": "Sheet1", "cell": "C2"})),
        ("excel_profile", _call("excel_profile", {"path": str(tracker)})),
        ("excel_sheet_spec", _call("excel_sheet_spec", {"path": str(tracker), "sheet": "Sheet2"})),
        ("excel_accounts_diff", _call("excel_accounts_diff", {"path_a": str(tracker), "path_b": str(clean_wb)})),
        ("formula_only", _call("excel_read", {"path": str(formula_only), "sheet": "Sheet", "range": "A1:A2"})),
        ("read_document Sheet2", _call("read_document", {"path": str(tracker), "sheet": "Sheet2"})),
    ):
        assert res["isError"] is True, (label, res)
        err_txt = res["content"][0]["text"].lower()
        assert "client" in err_txt, f"{label} failed for wrong reason (not Client Wall): {err_txt}"

    # Clean workbook STILL works cleanly across all of those tools!
    r_clean_slice = _call("excel_read", {"path": str(clean_wb), "sheet": "Sheet1", "range": "B2:B2"})
    assert r_clean_slice["isError"] is False and "100" in r_clean_slice["content"][0]["text"]
    r_clean_fc = _call("excel_formula_check", {"path": str(clean_wb), "sheet": "Sheet1", "cell": "C2"})
    assert r_clean_fc["isError"] is False and "200" in r_clean_fc["content"][0]["text"]
    assert _call("excel_profile", {"path": str(clean_wb)})["isError"] is False
    assert _call("excel_sheet_spec", {"path": str(clean_wb), "sheet": "Sheet1"})["isError"] is False


def test_c2_02_compare_documents_unchanged_header_remap_and_live_excel_blocked(tmp_path, monkeypatch):
    from iron_jarvis.mcpserver import server as mcp_srv

    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    home = Path(app.state.platform.config.home)
    client = TestClient(app)

    cmap, acme_dir, _wait_dir, public_dir = _client_map(tmp_path)
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    # Non-client folder files with identical client header line and different tax figures!
    v1 = public_dir / "v1.txt"
    v2 = public_dir / "v2.txt"
    v1.write_text("AcmeCorp 2025 Tax Return\nIncome: 100000\nTax Due: 20000\n", encoding="utf-8")
    v2.write_text("AcmeCorp 2025 Tax Return\nIncome: 100000\nTax Due: 25000\n", encoding="utf-8")

    clean_a = public_dir / "clean_a.txt"
    clean_b = public_dir / "clean_b.txt"
    clean_a.write_text("Public Spec v1\nBudget: 100\n", encoding="utf-8")
    clean_b.write_text("Public Spec v2\nBudget: 120\n", encoding="utf-8")

    tok = external_tokens.create_external_token(
        home, label="CompareWall", capabilities=["office"], local_only=False
    )["token"]
    init = _mcp_post(
        client,
        "initialize",
        token=tok,
        params={"protocolVersion": CLIENT_PROTOCOL_VERSION, "clientInfo": {"name": "c2-cmp", "version": "1"}},
    )
    sid = init.headers[SESSION_HEADER]

    def _call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = _mcp_post(client, "tools/call", token=tok, session_id=sid, params={"name": tool_name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    # Unchanged client header MUST still cause compare_documents to refuse (no 20000 -> 25000 leak)!
    r_cmp_blocked = _call("compare_documents", {"path_a": str(v1), "path_b": str(v2)})
    assert r_cmp_blocked["isError"] is True
    assert "25000" not in r_cmp_blocked["content"][0]["text"]

    # Clean public files STILL compare cleanly!
    r_cmp_ok = _call("compare_documents", {"path_a": str(clean_a), "path_b": str(clean_b)})
    assert r_cmp_ok["isError"] is False

    # live: Excel paths are refused for external tokens!
    assert _call("excel_trace", {"path": "live:AcmeCorp.xlsx", "cell": "Sheet1!A1"})["isError"] is True
    assert _call("excel_trace", {"path": "live:", "cell": "Sheet1!A1"})["isError"] is True

    # _office_args_wall_refusal applies model_cwd.remap (ironjarvis-claude-cwd/...) and fails closed on OSError!
    import tempfile
    from iron_jarvis.core.model_cwd import SCRATCH_PREFIX

    outside_turn = TurnWall(ok=True, outside=True, folder_key="")
    acme_file = acme_dir / "return.txt"
    acme_file.write_text("Private.", encoding="utf-8")
    scratch_alias = str(Path(tempfile.gettempdir()) / SCRATCH_PREFIX / "return.txt")
    err_remap = mcp_srv._office_args_wall_refusal(
        outside_turn, cmap, {"path": scratch_alias}, str(acme_dir), tool_name="read_document"
    )
    assert err_remap, "Expected scratch-folder path remapped into AcmeCorp workspace to be refused!"

    orig_resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: (_ for _ in ()).throw(OSError("denied")))
    try:
        err_os = mcp_srv._office_args_wall_refusal(
            outside_turn, cmap, {"path": str(clean_a)}, str(public_dir), tool_name="read_document"
        )
        assert err_os, "Expected OSError on resolve() to fail closed!"
    finally:
        monkeypatch.setattr(Path, "resolve", orig_resolve)


def test_c2_13_legacy_sse_reply_handles_sign_in_needed_and_none_token(monkeypatch):
    SignInNeeded = mcp_client.SignInNeeded

    posted_headers: list[dict[str, str]] = []
    replied_ev = threading.Event()
    unhandled: list[Any] = []
    spawned_threads: list[threading.Thread] = []

    orig_thread_start = threading.Thread.start

    def _capture_start(self: threading.Thread) -> None:
        if self.name.startswith("mcp-sse-reply"):
            spawned_threads.append(self)
        orig_thread_start(self)

    orig_hook = threading.excepthook
    threading.excepthook = lambda args: unhandled.append(args.exc_value)
    monkeypatch.setattr(threading.Thread, "start", _capture_start)

    class _FakeHttpClient:
        def post(self, _url, json=None, headers=None, timeout=None):
            posted_headers.append(dict(headers or {}))
            replied_ev.set()
            return SimpleNamespace(status_code=202, text="")

        def close(self):
            pass

    class _FlakySource:
        def __init__(self) -> None:
            self.mode = "raise"

        def current(self) -> Any:
            if self.mode == "raise":
                raise SignInNeeded("oauth expired")
            return None

    src = _FlakySource()
    tr = mcp_client.LegacySseTransport(
        "http://127.0.0.1:9999/sse",
        name="sse-err",
        client_factory=_FakeHttpClient,
        token_source=src,
    )
    try:
        tr._post_url = "http://127.0.0.1:9999/messages?sid=1"

        # (a) SignInNeeded inside token_source.current() MUST be caught cleanly, no unhandled thread crash!
        tr._deliver_message({"jsonrpc": "2.0", "id": 11, "method": "ping", "params": {}}, "old-bearer")
        assert spawned_threads, "Expected reply thread to start"
        spawned_threads[-1].join(timeout=2.0)
        assert not unhandled, f"Reply thread raised unhandled exception: {unhandled}"
        assert not posted_headers, "Should not POST when token_source.current() raises SignInNeeded"

        # (b) token_source.current() returning None MUST NOT send "Authorization: Bearer None"!
        src.mode = "none"
        tr._deliver_message({"jsonrpc": "2.0", "id": 12, "method": "ping", "params": {}}, "old-bearer")
        assert replied_ev.wait(timeout=2.0)
        spawned_threads[-1].join(timeout=2.0)
        assert not unhandled
        assert posted_headers and "Authorization" not in posted_headers[-1], posted_headers[-1]
    finally:
        threading.excepthook = orig_hook
        tr.close()


def test_c2_08_recent_no_path_resolve_on_event_loop_and_locked_executor(tmp_path, monkeypatch):
    import concurrent.futures

    home_loop = tmp_path / "home_no_resolve"
    home_loop.mkdir()
    rec = mcp_reach._Recent()

    resolve_threads: list[int] = []
    io_threads: list[int] = []
    orig_resolve = Path.resolve
    orig_read_text = Path.read_text
    orig_write_bytes = Path.write_bytes
    orig_replace = os.replace

    def _track_resolve(self: Path, strict: bool = False) -> Path:
        if "home_no_resolve" in str(self):
            resolve_threads.append(threading.get_ident())
        return orig_resolve(self, strict=strict)

    def _track_read(self: Path, *a: Any, **kw: Any) -> str:
        if mcp_reach.RECENT_FILENAME in str(self):
            io_threads.append(threading.get_ident())
        return orig_read_text(self, *a, **kw)

    def _track_write(self: Path, *a: Any, **kw: Any) -> int:
        if mcp_reach.RECENT_FILENAME in str(self):
            io_threads.append(threading.get_ident())
        return orig_write_bytes(self, *a, **kw)

    def _track_replace(src: Any, dst: Any) -> None:
        if mcp_reach.RECENT_FILENAME in str(dst):
            io_threads.append(threading.get_ident())
        return orig_replace(src, dst)

    monkeypatch.setattr(Path, "resolve", _track_resolve)
    monkeypatch.setattr(Path, "read_text", _track_read)
    monkeypatch.setattr(Path, "write_bytes", _track_write)
    monkeypatch.setattr(os, "replace", _track_replace)

    async def _exercise_on_loop() -> int:
        loop_tid = threading.get_ident()
        rec.set_state_dir(home_loop)
        _ = rec.get("t-loop", home=home_loop)
        _ = rec.is_loaded(home_loop)
        rec.note("t-loop", ["mcp__foo__search"], home=home_loop)
        return loop_tid

    loop_tid = asyncio.run(_exercise_on_loop())
    rec.flush(timeout_s=3.0)
    assert loop_tid not in resolve_threads, "RECENT called sync Path.resolve() directly on the asyncio event loop!"
    assert loop_tid not in io_threads, "RECENT called sync disk I/O directly on the asyncio event loop!"
    assert rec.get("t-loop", home=home_loop) == ["mcp__foo__search"]
    assert (home_loop / "mcp" / mcp_reach.RECENT_FILENAME).is_file()

    # Concurrent _submit_bg calls from multiple threads MUST only instantiate ONE ThreadPoolExecutor!
    rec_race = mcp_reach._Recent()
    created_count = 0
    orig_tpe = concurrent.futures.ThreadPoolExecutor

    def _counting_tpe(*a: Any, **kw: Any) -> concurrent.futures.ThreadPoolExecutor:
        nonlocal created_count
        created_count += 1
        return orig_tpe(*a, **kw)

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", _counting_tpe)
    barrier = threading.Barrier(8)
    ran = threading.Event()
    counter = [0]
    counter_lock = threading.Lock()

    def _task() -> None:
        with counter_lock:
            counter[0] += 1
            if counter[0] == 8:
                ran.set()

    def _worker() -> None:
        barrier.wait()
        rec_race._submit_bg(_task)

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3.0)
    rec_race.flush(timeout_s=3.0)
    assert ran.is_set()
    assert created_count == 1, f"Expected single ThreadPoolExecutor under lock, got {created_count}"
