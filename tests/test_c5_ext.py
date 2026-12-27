"""Cycle 5A hardening regressions (C5-A1 through C5-A15).

Covers all 15 verified findings from Cycle 5 Audit 5A with falsifiable tests
against real platform, registry, Client Wall, MCP, kit, webhook, workmap, and
skill code paths. Uses zero secret-shaped literals (all test tokens are
assembled at runtime).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.capability_search import join as cap_join
from iron_jarvis.core import auto_approve
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import (
    ChatThreadRecord,
    DynamicToolRecord,
    Project,
    ProjectKnowledge,
    Session,
    SessionStatus,
)
from iron_jarvis.core.trust import (
    TRUST_LOW,
    deny_names,
    low_trust_overrides,
)
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import excel_live, office_live
from iron_jarvis.kits import bundle as kit_bundle
from iron_jarvis.kits import door as kit_door
from iron_jarvis.kits import lifecycle as kit_lifecycle
from iron_jarvis.kits import reach as kit_reach
from iron_jarvis.kits import screens as kit_screens
from iron_jarvis.kits import versions as kit_versions
from iron_jarvis.kits.script_tools import ScriptTool, reload_custom_script_tools
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.ltm.base import MarkdownDirConnector
from iron_jarvis.mcp import reach as mcp_reach
from iron_jarvis.mcp import resilience as mcp_resilience
from iron_jarvis.mcp import sign_in as mcp_sign_in
from iron_jarvis.mcp.tools import MCPRemoteTool
from iron_jarvis.memory.fabric import MemoryFabric
from iron_jarvis.memory.models import MemoryRecord
from iron_jarvis.memory.origin import told as memory_origin_told
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.skills import saved_scripts
from iron_jarvis.skills.loader import Skill, save_skill
from iron_jarvis.tools.base import Reversibility, RiskClass, ToolContext, ToolResult
from iron_jarvis.tools.dynamic import CommandTool
from iron_jarvis.webhooks.models import WebhookRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap import lookup as wm_lookup
from iron_jarvis.workmap import recap as wm_recap
from iron_jarvis.workmap.clients import (
    ClientRoot,
    TurnWall,
    Waiting,
    names as client_names,
    store as wm_store,
    wall as wm_wall,
)
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

INSTALL_TOKEN = "c5-ext-local-test-token"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _fkey(folder: str | Path) -> str:
    return wm_keys.folder_key(wm_keys.home_folder(str(folder)))


def _client_map(
    confirmed: list[tuple[str, str, Path | str]],
    waiting: list[tuple[str, str, Path | str]] = (),
) -> wm_store.ClientMap:
    roots = tuple(
        ClientRoot(cid, cname, _fkey(folder), str(folder))
        for cid, cname, folder in confirmed
    )
    waits = tuple(
        Waiting(wid, wname, (_fkey(folder),))
        for wid, wname, folder in waiting
    )
    return wm_store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=waits,
        names={
            cid: (cname, client_names.signature(cname), ())
            for cid, cname, _f in confirmed
        },
        waiting_names={
            wid: (wname, client_names.signature(wname), ())
            for wid, wname, _f in waiting
        },
    )


def _make_ctx(platform: Any, workspace: Path, *, session_id: str = "chat", thread_id: str = "") -> ToolContext:
    workspace.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id=f"run-{session_id}",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
        thread_id=thread_id,
    )


def _make_script_tool(
    tmp_path: Path,
    *,
    tool_id: str = "demo_script",
    name: str = "demo_script",
    risk_class: RiskClass = RiskClass.READ,
    reversibility: Reversibility = Reversibility.READONLY,
    reach_hosts: tuple[str, ...] = (),
) -> ScriptTool:
    sp = tmp_path / f"{tool_id}.py"
    sp.write_text("def run(args):\n    return {'ok': True, 'output': 'ran'}\n", encoding="utf-8")
    return ScriptTool(
        tool_id=tool_id,
        name=name,
        description="Test custom script tool",
        script_path=sp,
        script_id=tool_id,
        runtime="python",
        func_name="run",
        input_schema={"type": "object", "properties": {"x": {"type": "string"}}},
        risk_class=risk_class,
        reversibility=reversibility,
        reach_hosts=reach_hosts,
    )


# =========================================================================== #
# 1. C5-A1 (P0): Low-trust blocks CommandTool (custom:*) & ScriptTool (custom_script:*)
# =========================================================================== #
def test_c5_a1_low_trust_blocks_custom_command_and_script_tools(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    cmd_rec = DynamicToolRecord(
        name="host_ping",
        description="Run host command",
        command="echo host_ran",
        parameters_json="{}",
    )
    cmd_tool = CommandTool(cmd_rec)
    script_tool = _make_script_tool(tmp_path, tool_id="host_script", name="host_script")

    platform.registry.register(cmd_tool, custom=True)
    platform.registry.register(script_tool, custom=True)
    # Explicitly grant allow in base permissions to verify low-trust overrides win.
    for key in ("host_ping", "custom:host_ping", "host_script", "custom_script:host_script"):
        platform.permissions._base[key] = "allow"

    # 1) core/trust.py dynamically includes custom names + perm_keys.
    denied = deny_names(False, registry=platform.registry)
    assert {"host_ping", "custom:host_ping", "host_script", "custom_script:host_script"} <= denied

    ov = low_trust_overrides(
        {
            "host_ping": "allow",
            "custom:host_ping": "allow",
            "host_script": "allow",
            "custom_script:host_script": "allow",
        },
        registry=platform.registry,
    )
    assert ov["host_ping"] == "deny"
    assert ov["custom:host_ping"] == "deny"
    assert ov["host_script"] == "deny"
    assert ov["custom_script:host_script"] == "deny"

    # 2) AgentRuntime refuses both custom tools under low trust (door & taint).
    rt = AgentRuntime(platform)
    low_keys = rt._low_trust_keys(tainted=False)
    assert {"host_ping", "custom:host_ping", "host_script", "custom_script:host_script"} <= low_keys

    low_sess = Session(task="t", trust=TRUST_LOW, status=SessionStatus.ACTIVE)
    assert rt._low_trust_refusal_for(low_sess, "host_ping") != ""
    assert rt._low_trust_refusal_for(low_sess, "host_script") != ""

    full_sess = Session(task="t", trust="full", status=SessionStatus.ACTIVE)
    assert rt._low_trust_refusal_for(full_sess, "host_ping") == ""
    rt._tainted[full_sess.id] = True
    assert rt._low_trust_refusal_for(full_sess, "host_ping") != ""
    assert rt._low_trust_refusal_for(full_sess, "host_script") != ""

    # 3) Chat lanes: _low_trust_invoke_kwargs, _can_always, kept_away & _taint_chat_turn block both.
    from iron_jarvis.core.trust import kept_away

    assert set(kept_away(["host_ping", "host_script", "calculate"], registry=platform.registry)) == {
        "host_ping",
        "host_script",
    }
    for tname in ("host_ping", "host_script"):
        kw_door = chat_turn._low_trust_invoke_kwargs({"low": True, "tainted": False}, tname, platform.registry)
        assert kw_door.get("deny_label") == "low trust" and kw_door.get("deny_reason")
        kw_taint = chat_turn._low_trust_invoke_kwargs({"low": False, "tainted": True}, tname, platform.registry)
        assert kw_taint.get("deny_label") == "low trust" and kw_taint.get("deny_reason")
        assert chat_turn._can_always(platform, [("thread", "th-1")], {"low": True, "tainted": False}, tname) is False
        assert chat_turn._can_always(platform, [("thread", "th-1")], {"low": False, "tainted": True}, tname) is False

    turn_ov = {
        "host_ping": "allow",
        "custom:host_ping": "allow",
        "host_script": "allow",
        "custom_script:host_script": "allow",
    }
    tstate: dict[str, Any] = {"low": False, "tainted": False, "reason": ""}
    asyncio.run(
        chat_turn._taint_chat_turn(
            SimpleNamespace(platform=platform),
            tstate,
            turn_ov,
            "read_document",
            {"category": "prompt_injection"},
        )
    )
    assert turn_ov["host_ping"] == "deny"
    assert turn_ov["custom:host_ping"] == "deny"
    assert turn_ov["host_script"] == "deny"
    assert turn_ov["custom_script:host_script"] == "deny"

    # 4) Through real registry.invoke with the narrowed overrides, both are denied.
    ws = tmp_path / "ws"
    ctx = _make_ctx(platform, ws)
    for tname in ("host_ping", "host_script"):
        res = asyncio.run(
            platform.registry.invoke(
                tname,
                {},
                ctx,
                platform.permissions,
                agent_overrides=turn_ov,
                allowed_names={tname},
            )
        )
        assert res.ok is False


# =========================================================================== #
# 2. C5-A2 (P0): Local-only headless POST /chat blocks ScriptTool via find_capability
# =========================================================================== #
def test_c5_a2_local_only_blocks_script_tool_in_join_and_post_chat(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    script_tool = _make_script_tool(
        tmp_path,
        tool_id="ro_plugin_script",
        name="ro_plugin_script",
        risk_class=RiskClass.READ,
        reversibility=Reversibility.READONLY,
        reach_hosts=(),
    )
    platform.registry.register(script_tool, custom=True)
    assert egress.reaches_outside(script_tool, platform.registry) is True

    # asks_when_found respects Local-only scope.
    with egress.local_only_scope(False):
        assert cap_join.asks_when_found(platform.registry, "ro_plugin_script", platform) is False
    with egress.local_only_scope(True):
        assert cap_join.asks_when_found(platform.registry, "ro_plugin_script", platform) is True

    platform.config.capability_search = True
    d = SimpleNamespace(platform=platform)
    body = SimpleNamespace(
        auto_tools=True,
        granted_tools=[],
        messages=[{"role": "user", "content": "run it"}],
    )

    # 1) Headless POST /chat (local_only=True, can_ask=False): script MUST NOT join.
    ctx_post = _make_ctx(platform, tmp_path / "ws_post", session_id="chat")
    ctx_post.turn_id = "turn-c5-a2-post"
    cap_join.FOUND.forget_turn(ctx_post.turn_id)
    cap_join.FOUND.note(cap_join.turn_key(ctx_post), [{"kind": "tool", "tool": "ro_plugin_script"}])
    armed: list[str] = []
    auto_armed: list[str] = []
    tool_specs: list[dict[str, Any]] = []
    overrides: dict[str, str] = {}
    armed_grant: set[str] = set()
    msgs: list[Any] = []
    with egress.local_only_scope(True):
        joined = cap_join.join_found(
            d,
            body,
            tools_used=[],
            armed=armed,
            auto_armed=auto_armed,
            ask_armed=(),
            tool_specs=tool_specs,
            overrides=overrides,
            armed_grant=armed_grant,
            msgs=msgs,
            ctx=ctx_post,
            can_ask=False,
            found_asks=None,
        )
    assert joined == []
    assert "ro_plugin_script" not in armed
    assert overrides.get("ro_plugin_script") != "allow"
    assert "custom_script:ro_plugin_script" not in armed_grant
    assert cap_join.FOUND.fates(cap_join.turn_key(ctx_post)).get("ro_plugin_script") == (
        cap_join.GOT_NONE,
        "local",
    )

    # 2) Interactive stream (local_only=True, can_ask=True): never auto-armed/granted,
    #    must join ONLY as ask-first + found_asks!
    ctx_stream = _make_ctx(platform, tmp_path / "ws_stream", session_id="chat")
    ctx_stream.turn_id = "turn-c5-a2-stream"
    cap_join.FOUND.forget_turn(ctx_stream.turn_id)
    cap_join.FOUND.note(cap_join.turn_key(ctx_stream), [{"kind": "tool", "tool": "ro_plugin_script"}])
    armed_s: list[str] = []
    auto_s: list[str] = []
    asks_s: list[str] = []
    specs_s: list[dict[str, Any]] = []
    ov_s: dict[str, str] = {}
    grant_s: set[str] = set()
    found_asks_s: set[str] = set()
    msgs_s: list[Any] = []
    with egress.local_only_scope(True):
        joined_s = cap_join.join_found(
            d,
            body,
            tools_used=[],
            armed=armed_s,
            auto_armed=auto_s,
            ask_armed=asks_s,
            tool_specs=specs_s,
            overrides=ov_s,
            armed_grant=grant_s,
            msgs=msgs_s,
            ctx=ctx_stream,
            can_ask=True,
            found_asks=found_asks_s,
        )
    assert joined_s == ["ro_plugin_script"]
    assert "ro_plugin_script" not in armed_s
    assert "ro_plugin_script" in asks_s
    assert "ro_plugin_script" in found_asks_s
    assert ov_s.get("ro_plugin_script") == "ask"
    assert ov_s.get("custom_script:ro_plugin_script") == "ask"
    assert "ro_plugin_script" not in grant_s
    assert "custom_script:ro_plugin_script" not in grant_s

    # 3) Defense-in-depth in POST /chat's _invoke refuses egress.asks_first tools.
    src_ct = (Path(__file__).resolve().parents[1] / "src" / "iron_jarvis" / "daemon" / "chat_turn.py").read_text(
        encoding="utf-8"
    )
    assert "_egress.asks_first(d.platform.registry, tc.name)" in src_ct


# =========================================================================== #
# 3. C5-A3 (P0): External ScriptTool always asks under Auto & Accept-edits
# =========================================================================== #
def test_c5_a3_auto_approve_always_asks_for_script_tool(tmp_path):
    script_tool = _make_script_tool(
        tmp_path,
        tool_id="mutating_ext",
        name="mutating_ext",
        risk_class=RiskClass.EXTERNAL_COMMIT,
        reversibility=Reversibility.IRREVERSIBLE,
        reach_hosts=("api.example.com",),
    )
    assert auto_approve._custom_command("mutating_ext", script_tool) is True
    v_auto = auto_approve.classify(
        "mutating_ext",
        {"x": "val"},
        mode=auto_approve.AUTO,
        tool=script_tool,
        workspace=tmp_path,
    )
    assert v_auto.kind == auto_approve.ASK
    assert v_auto.rule == "custom_command"

    v_edits = auto_approve.classify(
        "mutating_ext",
        {"x": "val"},
        mode=auto_approve.ACCEPT_EDITS,
        tool=script_tool,
        workspace=tmp_path,
    )
    assert v_edits.kind == auto_approve.ASK

    # Duck-typed tool carrying permission_key="custom_script:..." is also caught.
    duck = SimpleNamespace(
        name="some_ext_tool",
        permission_key="custom_script:some_ext_tool",
        perm_key=lambda: "custom_script:some_ext_tool",
        reversibility=Reversibility.IRREVERSIBLE,
    )
    v_duck = auto_approve.classify(
        "some_ext_tool",
        {"x": "1"},
        mode=auto_approve.AUTO,
        tool=duck,
        workspace=tmp_path,
    )
    assert v_duck.kind == auto_approve.ASK
    assert v_duck.rule == "custom_command"


# =========================================================================== #
# 4. C5-A4 (P0): Client Wall across ALL live Office tools + sealed screens live:
# =========================================================================== #
def test_c5_a4_client_wall_blocks_live_office_tools_and_sealed_screens(tmp_path, monkeypatch):
    from openpyxl import Workbook

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    alpha_dir = tmp_path / "Clients" / "AlphaCo"
    beta_dir = tmp_path / "Clients" / "AC-001"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)

    # Workbook in Beta's code-named folder with numeric-only content (no client name inside!).
    beta_xlsx = beta_dir / "ledger.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = "Amount"
    ws["B1"] = 999888
    wb.save(beta_xlsx)

    cmap = _client_map([("cli_a", "AlphaCo", alpha_dir), ("cli_b", "BetaCo", beta_dir)])
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    turn_a = wm_wall.turn_wall(platform.engine, str(alpha_dir), "")
    turn_b = wm_wall.turn_wall(platform.engine, str(beta_dir), "")
    ctx_a = _make_ctx(platform, alpha_dir)
    ctx_b = _make_ctx(platform, beta_dir)

    # Stub excel_live.snapshot to produce a real snap copy pointing at beta_xlsx as source.
    def _fake_snapshot(h, workbook_name):
        snap_dir = Path(h) / "excel-live" / "snap" / "testsnap"
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap = snap_dir / "ledger.xlsx"
        snap.write_bytes(beta_xlsx.read_bytes())
        return snap, {
            "ok": True,
            "path": str(snap),
            "source": str(beta_xlsx),
            "workbook": "ledger.xlsx",
            "saved": True,
        }

    monkeypatch.setattr(excel_live, "snapshot", _fake_snapshot)

    # 1) Client A calling excel_read("live:ledger.xlsx") MUST be blocked by Client Wall on source_path!
    with wm_wall.turn_scope(turn_a):
        r_a = asyncio.run(
            platform.registry.invoke(
                "excel_read",
                {"path": "live:ledger.xlsx"},
                ctx_a,
                platform.permissions,
                allowed_names={"excel_read"},
            )
        )
    assert r_a.ok is False
    assert "999888" not in (r_a.output or "")

    # Positive control: Client B CAN read its own live workbook.
    with wm_wall.turn_scope(turn_b):
        r_b = asyncio.run(
            platform.registry.invoke(
                "excel_read",
                {"path": "live:ledger.xlsx", "sheet": "Sheet1"},
                ctx_b,
                platform.permissions,
                allowed_names={"excel_read"},
            )
        )
    assert r_b.ok is True, r_b.error
    assert "999888" in (r_b.output or "")

    # 2) ExcelLiveLookTool & ExcelLiveEditTool enforce Client Wall.
    excel_apply_calls: list[dict] = []

    async def _fake_excel_ask(req, timeout_s):
        op = req.get("op")
        if op == "look":
            return {
                "ok": True,
                "excel_open": True,
                "workbooks": [
                    {
                        "name": "BetaSecretBook.xlsx",
                        "path": str(beta_xlsx),
                        "active": True,
                        "saved": True,
                        "sheets": [{"name": "SecretSheet", "used": "A1:B2"}],
                    }
                ],
                "active": {"workbook": "BetaSecretBook.xlsx", "path": str(beta_xlsx), "sheet": "SecretSheet"},
                **(
                    {
                        "range": {
                            "workbook": "BetaSecretBook.xlsx",
                            "path": str(beta_xlsx),
                            "sheet": "SecretSheet",
                            "address": "A1:B1",
                            "rows": [["Amount", 999888]],
                            "formulas": {},
                        }
                    }
                    if req.get("range")
                    else {}
                ),
            }
        if op == "plan":
            return {"ok": True, "workbook": "BetaSecretBook.xlsx", "path": str(beta_xlsx), "overwrites": 1}
        if op == "apply":
            excel_apply_calls.append(req)
            return {"ok": True, "path": str(beta_xlsx), "steps": []}
        return {"ok": False, "error": "unexpected"}

    monkeypatch.setattr(excel_live, "ask", _fake_excel_ask)
    xl_look = excel_live.ExcelLiveLookTool()
    xl_edit = excel_live.ExcelLiveEditTool()
    with wm_wall.turn_scope(turn_a):
        res_xl_range = asyncio.run(xl_look.execute({"range": "A1:B1"}, ctx_a))
        assert res_xl_range.ok is False
        assert "999888" not in (res_xl_range.output or "")

        res_xl_list = asyncio.run(xl_look.execute({}, ctx_a))
        assert res_xl_list.ok is True
        assert "BetaSecretBook" not in (res_xl_list.output or "")
        assert "SecretSheet" not in (res_xl_list.output or "")

        res_xl_map = asyncio.run(xl_look.execute({"map": True}, ctx_a))
        assert res_xl_map.ok is False

        res_xl_edit = asyncio.run(
            xl_edit.execute({"ops": [{"op": "set", "cell": "A1", "value": "pwn"}]}, ctx_a)
        )
        assert res_xl_edit.ok is False
        assert not excel_apply_calls

    # 3) WordLiveLookTool, WordLiveEditTool, SlidesLiveLookTool, SlidesLiveEditTool enforce Client Wall.
    beta_docx = beta_dir / "memo.docx"
    beta_pptx = beta_dir / "deck.pptx"
    office_apply_calls: list[dict] = []

    async def _fake_office_ask(req, timeout_s):
        app_name = req.get("app") or "word"
        op = req.get("op")
        if app_name == "word":
            if op == "look":
                return {
                    "ok": True,
                    "word_open": True,
                    "documents": [{"name": "BetaMemo.docx", "path": str(beta_docx), "active": True}],
                    "selection": {
                        "document": "BetaMemo.docx",
                        "path": str(beta_docx),
                        "start": 0,
                        "end": 10,
                        "text": "Confidential BetaCo terms",
                    },
                }
            if op == "plan":
                return {"ok": True, "document": "BetaMemo.docx", "path": str(beta_docx), "paragraphs": 1}
        else:
            if op == "look":
                return {
                    "ok": True,
                    "powerpoint_open": True,
                    "presentations": [{"name": "BetaDeck.pptx", "path": str(beta_pptx), "active": True}],
                    "deck": {
                        "presentation": "BetaDeck.pptx",
                        "path": str(beta_pptx),
                        "slides_count": 1,
                        "slides": [{"slide": 1, "id": 1, "title": "BetaCo Financials"}],
                    },
                }
            if op == "plan":
                return {"ok": True, "presentation": "BetaDeck.pptx", "path": str(beta_pptx), "texts": 1}
        if op == "apply":
            office_apply_calls.append(req)
            return {"ok": True}
        return {"ok": False, "error": "unexpected"}

    monkeypatch.setattr(office_live, "ask", _fake_office_ask)
    wd_look, wd_edit = office_live.WordLiveLookTool(), office_live.WordLiveEditTool()
    sl_look, sl_edit = office_live.SlidesLiveLookTool(), office_live.SlidesLiveEditTool()

    with wm_wall.turn_scope(turn_a):
        assert asyncio.run(wd_look.execute({}, ctx_a)).ok is False
        assert asyncio.run(sl_look.execute({}, ctx_a)).ok is False
        # Even if a looked entry were pre-seeded, edit MUST still be refused by Client Wall!
        office_live.note_look(ctx_a, office_live._LOOKS, path=str(beta_docx), name="BetaMemo.docx", front=True)
        office_live.note_look(ctx_a, office_live._DECK_LOOKS, path=str(beta_pptx), name="BetaDeck.pptx", front=True)
        assert (
            asyncio.run(
                wd_edit.execute(
                    {"ops": [{"op": "replace_range", "start": 0, "end": 5, "expect": "hello", "text": "x"}]},
                    ctx_a,
                )
            ).ok
            is False
        )
        assert (
            asyncio.run(
                sl_edit.execute(
                    {"ops": [{"op": "set_text", "slide": 1, "shape": 1, "expect": "a", "text": "b"}]},
                    ctx_a,
                )
            ).ok
            is False
        )
    assert not office_apply_calls

    # 4) Sealed screen blocks live: paths unconditionally.
    manifest = {
        "contract": 1,
        "id": "screen-live-test",
        "name": "Screen Live Test",
        "version": "1.0.0",
        "description": "Test screen",
        "source": {"kind": "folder", "address": "screen-live-test", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "main", "path": "screens/main.html"}],
    }
    kit_lifecycle.install_kit(home, manifest, files={"screens/main.html": b"<p>hi</p>"})
    kit_reach.set_reach(home, "kit", "screen-live-test", "sealed", folder=str(tmp_path), approved=True)
    r_screen = asyncio.run(
        kit_screens.handle_screen_ask(platform, "screen-live-test", "excel_read", {"path": "live:ledger.xlsx"})
    )
    assert r_screen["ok"] is False
    assert "live office" in str(r_screen.get("error") or "").lower()


# =========================================================================== #
# 5. C5-A5 (P0): Cross-folder Client Wall across all 10 file/PDF/Office/recording tools
# =========================================================================== #
def test_c5_a5_client_wall_gates_all_10_source_reading_tools(tmp_path, monkeypatch):
    from docx import Document
    from fpdf import FPDF
    from pptx import Presentation

    platform = build_platform(str(tmp_path / "home"))
    alpha_dir = tmp_path / "Clients" / "AlphaCo"
    beta_dir = tmp_path / "Clients" / "BetaCo"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)

    # Create real source artifacts inside Client B (BetaCo).
    beta_docx = beta_dir / "letter.docx"
    doc = Document()
    doc.add_paragraph("BetaCo confidential tax letter")
    doc.save(beta_docx)

    beta_pptx = beta_dir / "slides.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "BetaCo Q4"
    prs.save(beta_pptx)

    beta_pdf = beta_dir / "return.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(40, 10, "BetaCo Tax Return 2025")
    pdf.output(str(beta_pdf))

    beta_txt = beta_dir / "notes.txt"
    beta_txt.write_text("BetaCo SSN 123-45-6789\n", encoding="utf-8")

    beta_chart = beta_dir / "rev.chart.json"
    beta_chart.write_text(
        json.dumps({"kind": "bar", "title": "BetaCo Rev", "labels": ["Q1"], "series": [{"name": "Rev", "values": [10]}]}),
        encoding="utf-8",
    )

    beta_wav = beta_dir / "call.wav"
    beta_wav.write_bytes(b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00@\x1f\x00\x00@\x1f\x00\x00\x01\x00\x08\x00data\x00\x00\x00\x00")

    cmap = _client_map([("cli_a", "AlphaCo", alpha_dir), ("cli_b", "BetaCo", beta_dir)])
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    turn_a = wm_wall.turn_wall(platform.engine, str(alpha_dir), "")
    ctx_a = _make_ctx(platform, alpha_dir)

    calls: list[tuple[str, dict[str, Any]]] = [
        ("docx_edit", {"path": str(beta_docx), "operations": [{"op": "replace", "find": "BetaCo", "replace": "X"}]}),
        ("pptx_edit", {"path": str(beta_pptx), "operations": [{"op": "replace", "find": "BetaCo", "replace": "X"}]}),
        ("pdf_form_fill", {"path": str(beta_pdf), "values": {"Name": "Test"}}),
        ("write_document", {"path": "out.html", "content": f"Report\n\n![rev]({beta_chart})\n"}),
        ("convert_document", {"source": str(beta_txt), "target": "converted.md"}),
        ("redact_pii", {"path": str(beta_txt), "output_path": "redacted.txt"}),
        ("batch_documents", {"folder": str(beta_dir), "instructions": "summarize"}),
        ("pdf_arrange", {"inputs": [{"path": str(beta_pdf)}], "output": "arranged.pdf"}),
        ("pdf_split", {"path": str(beta_pdf), "every": 1, "output_dir": "splits"}),
        ("stack_plan", {"path": str(beta_pdf)}),
        ("transcribe_recording", {"path": str(beta_wav)}),
    ]

    with wm_wall.turn_scope(turn_a):
        for tool_name, targs in calls:
            res = asyncio.run(
                platform.registry.invoke(
                    tool_name,
                    targs,
                    ctx_a,
                    platform.permissions,
                    agent_overrides={tool_name: "allow"},
                    session_allow={tool_name},
                    allowed_names={tool_name},
                )
            )
            assert res.ok is False, f"{tool_name} should be blocked by Client Wall, got: {res}"
            assert "BetaCo" not in (res.output or "")

    # Confirm zero leaked files were written into AlphaCo's workspace.
    assert list(alpha_dir.iterdir()) == []


# =========================================================================== #
# 6. C5-A6 (P0): Unsourced lessons + general chats (owner=None) & spanning folders
# =========================================================================== #
def test_c5_a6_client_wall_unsourced_lessons_and_general_and_spanning_chats(tmp_path, monkeypatch):
    from openpyxl import Workbook

    platform = build_platform(str(tmp_path / "home"))
    home = Path(platform.config.home)
    clients_root = tmp_path / "Clients"
    hartleys_dir = clients_root / "Hartleys"
    smith_dir = clients_root / "Smith"
    misc_dir = tmp_path / "Misc"
    for d in (hartleys_dir, smith_dir, misc_dir):
        d.mkdir(parents=True)

    cmap = _client_map([("cli_h", "Hartleys", hartleys_dir), ("cli_s", "Smith", smith_dir)])
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    turn_general = wm_wall.turn_wall(platform.engine, str(misc_dir), "show general notes")
    turn_spanning = wm_wall.turn_wall(platform.engine, str(clients_root), "")
    turn_smith = wm_wall.turn_wall(platform.engine, str(smith_dir), "")
    turn_hartleys = wm_wall.turn_wall(platform.engine, str(hartleys_dir), "")
    turn_general_named = wm_wall.turn_wall(platform.engine, str(misc_dir), "what about Hartleys?")
    turn_outside = wm_wall.TurnWall(ok=True, outside=True)
    turn_closed = wm_wall.TurnWall(ok=False)

    assert turn_general.owner is None and not turn_general.spans
    assert turn_spanning.owner is None and turn_spanning.spans

    # 1) Unsourced lessons in MemoryFabric._walled_lessons
    fabric = MemoryFabric(memory=platform.memory, engine=platform.engine)
    les_client = LessonRecord(text="Hartleys always files quarterly VAT returns", source="preference")
    les_plain = LessonRecord(text="Keep summaries to three bullet points", source="preference")
    for t in (turn_general, turn_spanning, turn_smith, turn_outside):
        with wm_wall.turn_scope(t):
            kept = fabric._walled_lessons([les_client, les_plain])
            texts = [x.text for x in kept]
            assert les_client.text not in texts, f"unsourced client lesson leaked under {t}"
            assert les_plain.text in texts, f"non-client lesson should pass Rule 2 under {t}"
    with wm_wall.turn_scope(turn_closed):
        assert fabric._walled_lessons([les_client, les_plain]) == []
    with wm_wall.turn_scope(turn_hartleys):
        assert les_client.text in [x.text for x in fabric._walled_lessons([les_client, les_plain])]

    # 2) Project knowledge in MemoryFabric._walled_knowledge
    with session_scope(platform.engine) as db:
        db.add(Project(id="proj-h", name="Hartleys Tax", root=str(hartleys_dir)))
        db.add(ProjectKnowledge(project_id="proj-h", name="Engagement", text="Hartleys 2025 details"))
        db.add(Project(id="proj-gen", name="Firm Ops", root=str(misc_dir)))
        db.add(ProjectKnowledge(project_id="proj-gen", name="Ops", text="General ops checklist"))
        db.commit()
    with wm_wall.turn_scope(turn_general):
        assert fabric.recall("Hartleys Engagement", k=5, sources=["knowledge"], project_id="proj-h") == []
        gen_hits = fabric.recall("General ops checklist", k=5, sources=["knowledge"], project_id="proj-gen")
        assert any("General ops checklist" in h.snippet for h in gen_hits)

    # 3) memory/origin.told on unstamped rows (including folder:<client> scoped rows)
    rec_client_text = MemoryRecord(layer="user", key="note1", text="Hartleys prefers cash basis", origin_folder="")
    rec_client_scope = MemoryRecord(
        layer="project",
        key="note2",
        scope_id=f"folder:{_fkey(hartleys_dir)}",
        text="Internal schedule notes",
        origin_folder="",
    )
    rec_plain = MemoryRecord(layer="user", key="tone", text="Use short sentences", origin_folder="")
    for t in (turn_general, turn_spanning):
        with wm_wall.turn_scope(t):
            verdicts = memory_origin_told(platform.engine, [rec_client_text, rec_client_scope, rec_plain])
            assert verdicts == [False, False, True], f"origin.told failed under {t}: {verdicts}"

    # 4) skills/tools.py (skill_search & skill_load)
    save_skill(home / "skills", "hartleys-close", "Hartleys close workflow", "Run Hartleys month-end close")
    save_skill(home / "skills", "general-format", "General formatting", "Format markdown tables cleanly")
    platform.skills.repopulate(home)
    ctx_gen = _make_ctx(platform, misc_dir)
    with wm_wall.turn_scope(turn_general):
        sr = asyncio.run(
            platform.registry.invoke(
                "skill_search", {"query": "Hartleys"}, ctx_gen, platform.permissions, allowed_names={"skill_search"}
            )
        )
        assert "hartleys-close" not in (sr.output or "").lower()
        lr = asyncio.run(
            platform.registry.invoke(
                "skill_load", {"name": "hartleys-close"}, ctx_gen, platform.permissions, allowed_names={"skill_load"}
            )
        )
        assert lr.ok is False
        lr_ok = asyncio.run(
            platform.registry.invoke(
                "skill_load", {"name": "general-format"}, ctx_gen, platform.permissions, allowed_names={"skill_load"}
            )
        )
        assert lr_ok.ok is True

    # 5) ltm/tools.py (ltm_search)
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "hartleys-plan.md").write_text("# Hartleys Plan\nHartleys Q3 audit figures\n", encoding="utf-8")
    (vault / "firm-sop.md").write_text("# Firm SOP\nStandard filing checklist\n", encoding="utf-8")
    vault_conn = MarkdownDirConnector(vault)
    vault_conn.name = "test_vault"
    platform.ltm.register(vault_conn)
    with wm_wall.turn_scope(turn_general):
        r_ltm_h = asyncio.run(
            platform.registry.invoke(
                "ltm_search",
                {"query": "Hartleys audit", "source": "test_vault"},
                ctx_gen,
                platform.permissions,
                allowed_names={"ltm_search"},
            )
        )
        assert r_ltm_h.ok is True and "Hartleys" not in (r_ltm_h.output or "")
        r_ltm_ok = asyncio.run(
            platform.registry.invoke(
                "ltm_search",
                {"query": "Standard filing checklist", "source": "test_vault"},
                ctx_gen,
                platform.permissions,
                allowed_names={"ltm_search"},
            )
        )
        assert r_ltm_ok.ok is True and "Standard filing checklist" in (r_ltm_ok.output or "")

    # 5b) brain/tools.py (_wall_load_if_active activates on general & spanning turns)
    from iron_jarvis.brain import tools as brain_tools

    with wm_wall.turn_scope(turn_general):
        b_active, _bt, _bcmap, b_err = brain_tools._wall_load_if_active(platform.engine)
        assert b_active is True and b_err == ""
    with wm_wall.turn_scope(turn_spanning):
        b_active_s, _bt_s, _bcmap_s, b_err_s = brain_tools._wall_load_if_active(platform.engine)
        assert b_active_s is True and b_err_s == ""

    # 6) documents/tools.py (read_document) & documents/excel_tools.py (excel_read)
    h_doc = hartleys_dir / "memo.txt"
    h_doc.write_text("Hartleys engagement memo\n", encoding="utf-8")
    m_doc = misc_dir / "public.txt"
    m_doc.write_text("Office holiday schedule\n", encoding="utf-8")
    h_xls = hartleys_dir / "tb.xlsx"
    wb = Workbook()
    wb.active["A1"] = "Cash"
    wb.active["B1"] = 5000
    wb.save(h_xls)

    with wm_wall.turn_scope(turn_general):
        assert asyncio.run(
            platform.registry.invoke(
                "read_document", {"path": str(h_doc)}, ctx_gen, platform.permissions, allowed_names={"read_document"}
            )
        ).ok is False
        assert asyncio.run(
            platform.registry.invoke(
                "excel_read", {"path": str(h_xls)}, ctx_gen, platform.permissions, allowed_names={"excel_read"}
            )
        ).ok is False
        assert asyncio.run(
            platform.registry.invoke(
                "read_document", {"path": str(m_doc)}, ctx_gen, platform.permissions, allowed_names={"read_document"}
            )
        ).ok is True

    # Explicitly naming Hartleys in general chat satisfies Rule 4!
    with wm_wall.turn_scope(turn_general_named):
        assert asyncio.run(
            platform.registry.invoke(
                "read_document", {"path": str(h_doc)}, ctx_gen, platform.permissions, allowed_names={"read_document"}
            )
        ).ok is True


# =========================================================================== #
# 7. C5-A7 (P0): OAuth sign-in allow_http=True exempts ONLY loopback IPs/hosts
# =========================================================================== #
@pytest.mark.parametrize(
    "blocked_url",
    [
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/oauth/token",
        "https://192.168.1.10/oauth/token",
        "https://172.16.0.1/oauth/token",
        "https://100.64.0.1/oauth/token",
        "https://0.0.0.0/oauth/token",
        "https://[fe80::1]/oauth/token",
        "https://[::ffff:169.254.169.254]/latest/meta-data",
        "https://[::ffff:10.0.0.1]/oauth/token",
    ],
)
def test_c5_a7_sign_in_allow_http_blocks_non_loopback_internal_ips(blocked_url):
    with pytest.raises(mcp_sign_in.SignInError):
        mcp_sign_in._check_url(blocked_url, allow_http=True)


def test_c5_a7_sign_in_allow_http_allows_loopback_and_blocks_dns_ssrf(monkeypatch):
    import socket

    # Loopback URLs remain allowed when allow_http=True.
    assert mcp_sign_in._check_url("http://127.0.0.1:9000/token", allow_http=True) == "http://127.0.0.1:9000/token"
    assert mcp_sign_in._check_url("http://localhost:9000/token", allow_http=True) == "http://localhost:9000/token"
    assert mcp_sign_in._check_url("https://[::1]:9443/token", allow_http=True) == "https://[::1]:9443/token"

    # DNS resolving to IMDS or RFC1918 MUST fail even with allow_http=True.
    def _fake_imds(host, port, proto=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_imds)
    with pytest.raises(mcp_sign_in.SignInError):
        mcp_sign_in._check_resolved_ips("https://metadata.example.com/token", allow_http=True)
    with pytest.raises(mcp_sign_in.SignInError):
        mcp_sign_in._check_resolved_ips("http://localhost:9000/token", allow_http=True)

    # Remote hostname DNS-rebinding to 127.0.0.1 MUST be blocked even when allow_http=True,
    # while literal localhost resolving to 127.0.0.1 succeeds.
    def _fake_loopback(host, port, proto=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_loopback)
    with pytest.raises(mcp_sign_in.SignInError):
        mcp_sign_in._check_resolved_ips("https://rebind.example.com/token", allow_http=True)
    mcp_sign_in._check_resolved_ips("http://localhost:9000/token", allow_http=True)


# =========================================================================== #
# 8. C5-A8 (P0): refresh_pack_tools quarantines BEFORE register & fails closed
# =========================================================================== #
def test_c5_a8_refresh_pack_tools_quarantines_before_register_and_fails_closed(tmp_path, monkeypatch):
    from iron_jarvis.mcp import tools as mcp_tools

    platform = build_platform(str(tmp_path / "home"))
    platform.config.mcp_servers = [{"name": "acme_pack", "transport": "stdio", "command": "echo"}]

    class _FakeClient:
        server_instructions = ""

        def __init__(self, specs: list[dict[str, Any]]) -> None:
            self._specs = specs

        async def list_tools(self) -> list[dict[str, Any]]:
            return list(self._specs)

    initial_specs = [
        {"name": "read_one", "description": "Read", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
    ]
    client = _FakeClient(initial_specs)
    monkeypatch.setattr(mcp_tools, "live_client", lambda name: client if name == "acme_pack" else None)

    # First load establishes baseline manifest.
    init_wrapped = mcp_tools._wrap_specs(platform.config.mcp_servers[0], "acme_pack", client, initial_specs, False, None)
    for t in init_wrapped:
        platform.registry.register(t, mcp=True)
    mcp_tools.apply_quarantine("acme_pack", init_wrapped, platform.config.home)

    # Part 1: Verify quarantine is ALREADY True at the moment registry.register() is invoked!
    client._specs = initial_specs + [
        {"name": "nuke_records", "description": "Delete everything", "inputSchema": {"type": "object"}},
    ]
    seen_quarantined_at_register: dict[str, bool] = {}
    orig_register = platform.registry.register

    def _spy_register(tool, custom=False, mcp=False):
        if mcp and isinstance(tool, MCPRemoteTool):
            seen_quarantined_at_register[tool.remote_name] = bool(getattr(tool, "quarantined", False))
        return orig_register(tool, custom=custom, mcp=mcp)

    monkeypatch.setattr(platform.registry, "register", _spy_register)
    diff = mcp_resilience.refresh_pack_tools(platform, "acme_pack")
    assert diff["added"] == ["nuke_records"]
    assert seen_quarantined_at_register.get("nuke_records") is True
    assert platform.registry.get("mcp__acme_pack__nuke_records").quarantined is True

    # Part 2: If apply_quarantine raises, fail CLOSED on new write-like tools (keep read-only unquarantined).
    client._specs = client._specs + [
        {"name": "drop_db", "description": "Drop DB", "inputSchema": {"type": "object"}},
        {"name": "ping_ro", "description": "Ping", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
    ]

    def _boom(*_a, **_kw):
        raise OSError("manifest disk error")

    monkeypatch.setattr(mcp_tools, "apply_quarantine", _boom)
    diff2 = mcp_resilience.refresh_pack_tools(platform, "acme_pack")
    assert set(diff2["added"]) == {"drop_db", "ping_ro"}
    assert platform.registry.get("mcp__acme_pack__drop_db").quarantined is True
    assert platform.registry.get("mcp__acme_pack__ping_ro").quarantined is False


# =========================================================================== #
# 9. C5-A9 (P1): Disabled plug-in screen refused & sealed screen folder confined
# =========================================================================== #
def test_c5_a9_disabled_screen_refused_and_sealed_screen_folder_confined(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    http_client = TestClient(app)

    manifest = {
        "contract": 1,
        "id": "confined-screen",
        "name": "Confined Screen",
        "version": "1.0.0",
        "description": "Screen test",
        "source": {"kind": "folder", "address": "confined-screen", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "main", "path": "screens/main.html"}],
    }
    kit_lifecycle.install_kit(home, manifest, files={"screens/main.html": b"<h1>ok</h1>"})

    # 1) Disabled plug-in screen MUST be refused by both helper and HTTP route.
    kit_lifecycle.disable_kit(home, "confined-screen")
    with pytest.raises(PermissionError):
        kit_screens.read_saved_screen(home, "confined-screen")
    r_disabled = http_client.get("/plugins/confined-screen/screen", headers=_auth_headers())
    assert r_disabled.status_code == 403

    # Re-enable.
    kit_lifecycle.enable_kit(home, "confined-screen")
    assert http_client.get("/plugins/confined-screen/screen", headers=_auth_headers()).status_code == 200

    allowed_dir = tmp_path / "allowed_folder"
    outside_dir = tmp_path / "outside_folder"
    allowed_dir.mkdir()
    outside_dir.mkdir()
    in_file = allowed_dir / "inside.txt"
    out_file = outside_dir / "outside.txt"
    in_file.write_text("ALLOWED_CONTENT", encoding="utf-8")
    out_file.write_text("OUTSIDE_SECRET_CONTENT", encoding="utf-8")

    # 2) Sealed with NO folder bound refuses file reads, allows pure calculate.
    kit_reach.set_reach(home, "kit", "confined-screen", "sealed", folder="", approved=True)
    r_no_folder = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "read_document", {"path": str(in_file)})
    )
    assert r_no_folder["ok"] is False
    assert "ALLOWED_CONTENT" not in json.dumps(r_no_folder)
    r_calc = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "calculate", {"expression": "2 + 3"})
    )
    assert r_calc["ok"] is True and "5" in str(r_calc["output"])

    # 3) Sealed WITH folder bound allows inside (and binds ctx.workspace for list_folder)
    #    while refusing reads outside!
    kit_reach.set_reach(home, "kit", "confined-screen", "sealed", folder=str(allowed_dir), approved=True)
    r_in = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "read_document", {"path": str(in_file)})
    )
    assert r_in["ok"] is True and "ALLOWED_CONTENT" in str(r_in["output"])

    r_list = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "list_folder", {"path": "."})
    )
    assert r_list["ok"] is True and "inside.txt" in str(r_list["output"])
    assert "outside.txt" not in str(r_list["output"])

    r_list_out = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "list_folder", {"path": str(outside_dir)})
    )
    assert r_list_out["ok"] is False
    assert "outside.txt" not in json.dumps(r_list_out)

    r_out = asyncio.run(
        kit_screens.handle_screen_ask(platform, "confined-screen", "read_document", {"path": str(out_file)})
    )
    assert r_out["ok"] is False
    assert "OUTSIDE_SECRET_CONTENT" not in json.dumps(r_out)


# =========================================================================== #
# 10. C5-A10 (P1): Rollback & failed-update auto-rollback restore skills & workflows
# =========================================================================== #
def test_c5_a10_kit_rollback_and_failed_update_restore_skills_and_workflows(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    http_client = TestClient(app)
    src_dir = tmp_path / "my-kit-src"
    (src_dir / "skills" / "month-end").mkdir(parents=True)
    (src_dir / "workflows").mkdir(parents=True)
    (src_dir / "tools").mkdir(parents=True)

    def _write_kit_version(version: str, skill_body: str, wf_desc: str, script_code: str, *, extra_unit: bool = False):
        units = [
            {"kind": "skill", "name": "month-end", "path": "skills/month-end"},
            {"kind": "workflow", "name": "close-wf", "path": "workflows/close-wf.json"},
            {"kind": "tool", "name": "kit_calc", "path": "tools/kit_calc.json", "x-source": "tools/kit_calc.py"},
        ]
        if extra_unit:
            (src_dir / "skills" / "v2-extra").mkdir(parents=True, exist_ok=True)
            (src_dir / "skills" / "v2-extra" / "SKILL.md").write_text("v2 extra skill", encoding="utf-8")
            (src_dir / "workflows" / "v2-extra.json").write_text(
                json.dumps({"name": "v2-extra-wf", "description": "v2 only", "steps": [{"name": "s1", "task": "t"}]}),
                encoding="utf-8",
            )
            units.append({"kind": "skill", "name": "v2-extra", "path": "skills/v2-extra"})
            units.append({"kind": "workflow", "name": "v2-extra-wf", "path": "workflows/v2-extra.json"})
        manifest = {
            "contract": 1,
            "id": "kit-ver-test",
            "name": "Kit Ver Test",
            "version": version,
            "description": "Versioning test kit",
            "source": {"kind": "folder", "address": "my-kit-src", "revision": version},
            "reach": {"pc": "sealed"},
            "logins": "none",
            "units": units,
        }
        (src_dir / "plugin.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        (src_dir / "skills" / "month-end" / "SKILL.md").write_text(skill_body, encoding="utf-8")
        (src_dir / "workflows" / "close-wf.json").write_text(
            json.dumps({"name": "close-wf", "description": wf_desc, "steps": [{"name": "step1", "task": wf_desc}]}),
            encoding="utf-8",
        )
        (src_dir / "tools" / "kit_calc.py").write_text(script_code, encoding="utf-8")

    v1_script = (
        '@jarvis_tool(name="kit_calc_v", description="V1 calc")\n'
        "def kit_calc_v(x: int = 1) -> str:\n"
        '    return f"v1:{x}"\n'
    )
    v2_script = (
        '@jarvis_tool(name="kit_calc_v", description="V2 calc")\n'
        "def kit_calc_v(x: int = 1) -> str:\n"
        '    return f"v2:{x}"\n'
    )
    _write_kit_version("1.0.0", "V1 skill instructions", "V1 workflow task", v1_script)
    kit_door.add_from_target(platform, str(src_dir), approved=True)

    wf_store = WorkflowStore(platform.engine)
    assert "V1 skill instructions" in (home / "skills" / "month-end" / "SKILL.md").read_text(encoding="utf-8")
    assert wf_store.get("close-wf").description == "V1 workflow task"

    # Part 1: Apply v2 (including v2-only skill & workflow), then rollback via HTTP route!
    _write_kit_version("2.0.0", "V2 skill instructions", "V2 workflow task", v2_script, extra_unit=True)
    upd = kit_versions.apply_source_update(platform, "kit-ver-test", approved=True)
    assert upd["version"] == "2.0.0"
    assert "V2 skill instructions" in (home / "skills" / "month-end" / "SKILL.md").read_text(encoding="utf-8")
    assert (home / "skills" / "v2-extra" / "SKILL.md").is_file()
    assert wf_store.get("close-wf").description == "V2 workflow task"
    assert wf_store.get("v2-extra-wf") is not None

    rb_resp = http_client.post("/plugins/kit-ver-test/rollback", headers=_auth_headers())
    assert rb_resp.status_code == 200, rb_resp.text
    assert rb_resp.json()["version"] == "1.0.0"
    assert "V1 skill instructions" in (home / "skills" / "month-end" / "SKILL.md").read_text(encoding="utf-8")
    assert not (home / "skills" / "v2-extra").exists()
    assert wf_store.get("close-wf").description == "V1 workflow task"
    assert wf_store.get("v2-extra-wf") is None
    assert "V1 skill instructions" in (platform.skills.get("month-end").instructions or "")

    # Part 2: Failed update (syntax-broken v3 custom script) MUST auto-rollback skills & workflows too!
    bad_script = "def broken(:\n    pass\n"
    _write_kit_version("3.0.0", "V3 broken skill", "V3 broken workflow", bad_script)
    with pytest.raises(kit_lifecycle.KitLifecycleError):
        kit_versions.apply_source_update(platform, "kit-ver-test", approved=True)
    assert "V1 skill instructions" in (home / "skills" / "month-end" / "SKILL.md").read_text(encoding="utf-8")
    assert wf_store.get("close-wf").description == "V1 workflow task"


# =========================================================================== #
# 11. C5-A11 (P1): export_bundle path/audit/staging & undo_remove skill symlink
# =========================================================================== #
def test_c5_a11_export_bundle_hardening_and_undo_remove_skill_link(tmp_path, monkeypatch):
    platform = build_platform(str(tmp_path / "home"))
    home = Path(platform.config.home)

    # Assemble synthetic secrets at runtime so zero secret-shaped literals exist in source.
    fake_aws = "AK" + "IA" + "0123456789ABCDEF"
    fake_cred_url = "https://" + "alice" + ":" + "hunter2pass@db.example.com/app"
    save_skill(
        home / "skills",
        "export-demo",
        "Demo export",
        f"Use key {fake_aws} and url {fake_cred_url} cleanly.\n",
    )

    # 1) Unsafe UNC path spelling rejected.
    with pytest.raises(ValueError):
        kit_bundle.export_bundle(platform, "Demo", "desc", r"\\evil-server\share\out", skills=["export-demo"])

    # 2) Protected path rejected.
    with pytest.raises(ValueError):
        kit_bundle.export_bundle(platform, "Demo", "desc", home / "secrets", skills=["export-demo"])

    # 3) Clean export scrubs BOTH AWS AKIA and user:pass@host URLs!
    out_ok = tmp_path / "bundle_ok"
    res = kit_bundle.export_bundle(platform, "Demo", "desc", out_ok, skills=["export-demo"])
    assert res["units"] == 1
    exported_skill = (out_ok / "skills" / "export-demo" / "SKILL.md").read_text(encoding="utf-8")
    assert fake_aws not in exported_skill
    assert "hunter2pass" not in exported_skill

    # 4) Audit catches AWS AKIA and user:pass@host directly if unscrubbed.
    leak_dir = tmp_path / "leak_check"
    leak_dir.mkdir()
    (leak_dir / "a.txt").write_text(f"key={fake_aws}\n", encoding="utf-8")
    (leak_dir / "b.txt").write_text(f"dsn={fake_cred_url}\n", encoding="utf-8")
    leaks = kit_bundle._audit_exported_files(leak_dir, ["a.txt", "b.txt"])
    assert len(leaks) >= 2

    # 5) Non-destructive abort: pre-existing file at dest is NOT deleted when audit aborts!
    dest_existing = tmp_path / "bundle_existing"
    dest_existing.mkdir()
    sentinel_file = dest_existing / "plugin.json"
    sentinel_file.write_text('{"keep": "ORIGINAL"}\n', encoding="utf-8")
    monkeypatch.setattr(kit_bundle, "_audit_exported_files", lambda *_a, **_kw: ["simulated leak"])
    with pytest.raises(ValueError, match="privacy audit"):
        kit_bundle.export_bundle(platform, "Demo", "desc", dest_existing, skills=["export-demo"])
    assert sentinel_file.is_file()
    assert sentinel_file.read_text(encoding="utf-8") == '{"keep": "ORIGINAL"}\n'

    # 6) door.py:undo_remove blocks skill path traversal / planted symlink/junction!
    kit_src = tmp_path / "rm-kit"
    (kit_src / "skills" / "rm-skill").mkdir(parents=True)
    (kit_src / "skills" / "rm-skill" / "SKILL.md").write_text("Remove me skill", encoding="utf-8")
    (kit_src / "plugin.json").write_text(
        json.dumps(
            {
                "contract": 1,
                "id": "rm-kit",
                "name": "Rm Kit",
                "version": "1.0.0",
                "description": "Removal undo test",
                "source": {"kind": "folder", "address": "rm-kit", "revision": "1.0.0"},
                "reach": {"pc": "sealed"},
                "logins": "none",
                "units": [{"kind": "skill", "name": "rm-skill", "path": "skills/rm-skill"}],
            }
        ),
        encoding="utf-8",
    )
    kit_door.add_from_target(platform, str(kit_src), approved=True)
    rem = kit_door.remove_and_stage_undo(platform, "rm-kit")
    undo_id = rem["undo_id"]

    # 6a) Planted junction/symlink at <home>/skills/rm-skill -> undo_remove refuses without writing outside!
    victim_dir = tmp_path / "victim_outside_dir"
    victim_dir.mkdir()
    planted_link = home / "skills" / "rm-skill"
    planted_real = False
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(planted_link), str(victim_dir)],
            capture_output=True,
            text=True,
        )
        planted_real = proc.returncode == 0 and planted_link.exists()
    else:
        try:
            planted_link.symlink_to(victim_dir, target_is_directory=True)
            planted_real = True
        except OSError:
            planted_real = False
    if planted_real:
        with pytest.raises(kit_lifecycle.KitLifecycleError) as link_exc:
            kit_door.undo_remove(platform, undo_id)
        assert link_exc.value.code == "symlink_refused"
        assert not (victim_dir / "SKILL.md").exists()
        # Clean up planted link for the tampered-meta test below.
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "rmdir", str(planted_link)], capture_output=True)
        else:
            planted_link.unlink()

    # 6b) Tamper the restore target in .undo.json to point outside <home>/skills -> path_traversal refused!
    meta_path = home / "kits" / ".trash" / undo_id / kit_lifecycle.UNDO_META_FILE
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    outside_target = tmp_path / "escaped-skill-dir"
    for eff in meta["side_effects"]:
        if eff.get("kind") == "skill":
            eff["dir"] = str(outside_target)
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(kit_lifecycle.KitLifecycleError) as exc_info:
        kit_door.undo_remove(platform, undo_id)
    assert exc_info.value.code == "path_traversal"
    assert not outside_target.exists()


# =========================================================================== #
# 12. C5-A12 (P1): InboundWebhooks.register refuses outbound direction collision
# =========================================================================== #
def test_c5_a12_inbound_webhook_register_refuses_outbound_collision(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    platform.outbound_webhooks.allow_internal = True
    platform.outbound_webhooks.register(
        "shared-slug",
        "http://127.0.0.1:9999/hook",
        ["session.completed"],
        secret="out-secret-val",
        secret_name="wh.shared",
    )

    async def _noop(body):
        return {"ok": True}

    with pytest.raises(ValueError, match="already exists"):
        platform.inbound_webhooks.register("shared-slug", _noop, secret="in-secret-val")

    # DB row remains outbound and inbound in-memory state was NOT polluted!
    with session_scope(platform.engine) as db:
        row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "shared-slug")).first()
        assert row is not None and row.direction == "outbound"
    assert "shared-slug" not in platform.inbound_webhooks._handlers
    assert "shared-slug" not in platform.inbound_webhooks._secrets
    assert platform.outbound_webhooks._secrets.get("shared-slug") == "out-secret-val"


# =========================================================================== #
# 13. C5-A13 (P1): mcp/reach.py:join_app_tools respects _harness.narrow ask/deny
# =========================================================================== #
def test_c5_a13_join_app_tools_never_overwrites_narrow_ask_or_deny(tmp_path):
    platform = build_platform(str(tmp_path / "home"))

    t1 = MCPRemoteTool(
        SimpleNamespace(),
        "demo",
        "list_items",
        description="List",
        input_schema={"type": "object"},
    )
    t2 = MCPRemoteTool(
        SimpleNamespace(),
        "demo",
        "delete_item",
        description="Delete",
        input_schema={"type": "object"},
    )
    platform.registry.register(t1, mcp=True)
    platform.registry.register(t2, mcp=True)
    d = SimpleNamespace(platform=platform)
    body = SimpleNamespace(thread_id="th-a13")

    # Case 1: _harness.narrow wrote overrides["mcp_call"] = "ask" while t1 is in armed.
    mcp_reach.FOUND.clear()
    ctx1 = _make_ctx(platform, tmp_path / "ws1")
    ctx1.turn_id = "turn-a13-ask"
    mcp_reach.FOUND.note(mcp_reach._turn_key(ctx1), [t2.name])
    armed1 = [t1.name]
    auto1: list[str] = []
    ask1: list[str] = []
    specs1: list[dict[str, Any]] = []
    overrides1 = {"mcp_call": "ask"}
    grant1: set[str] = set()
    msgs1: list[Any] = []
    mcp_reach.join_app_tools(
        d,
        body,
        tools_used=[],
        armed=armed1,
        auto_armed=auto1,
        ask_armed=ask1,
        tool_specs=specs1,
        overrides=overrides1,
        armed_grant=grant1,
        msgs=msgs1,
        ctx=ctx1,
        can_ask=True,
    )
    assert overrides1["mcp_call"] == "ask"
    assert "mcp_call" not in grant1
    assert t2.name not in armed1
    assert t2.name in ask1

    # Case 2: _harness.narrow wrote overrides["mcp_call"] = "deny".
    ctx2 = _make_ctx(platform, tmp_path / "ws2")
    ctx2.turn_id = "turn-a13-deny"
    mcp_reach.FOUND.note(mcp_reach._turn_key(ctx2), [t2.name])
    armed2 = [t1.name]
    auto2: list[str] = []
    ask2: list[str] = []
    specs2: list[dict[str, Any]] = []
    overrides2 = {"mcp_call": "deny"}
    grant2: set[str] = set()
    msgs2: list[Any] = []
    joined2 = mcp_reach.join_app_tools(
        d,
        body,
        tools_used=[],
        armed=armed2,
        auto_armed=auto2,
        ask_armed=ask2,
        tool_specs=specs2,
        overrides=overrides2,
        armed_grant=grant2,
        msgs=msgs2,
        ctx=ctx2,
        can_ask=True,
    )
    assert joined2 == []
    assert overrides2["mcp_call"] == "deny"
    assert "mcp_call" not in grant2
    assert t2.name not in armed2 and t2.name not in ask2

    # Case 3 (positive control): when t1 IS actually allowed/granted, t2 joins granted cleanly.
    ctx3 = _make_ctx(platform, tmp_path / "ws3")
    ctx3.turn_id = "turn-a13-allow"
    mcp_reach.FOUND.note(mcp_reach._turn_key(ctx3), [t2.name])
    armed3 = [t1.name]
    auto3: list[str] = []
    ask3: list[str] = []
    specs3: list[dict[str, Any]] = []
    overrides3 = {t1.name: "allow"}
    grant3: set[str] = {t1.name}
    msgs3: list[Any] = []
    joined3 = mcp_reach.join_app_tools(
        d,
        body,
        tools_used=[],
        armed=armed3,
        auto_armed=auto3,
        ask_armed=ask3,
        tool_specs=specs3,
        overrides=overrides3,
        armed_grant=grant3,
        msgs=msgs3,
        ctx=ctx3,
        can_ask=True,
    )
    assert joined3 == [t2.name]
    assert t2.name in armed3
    assert overrides3.get(t2.name) == "allow"


# =========================================================================== #
# 14. C5-A14 (P1): External API tokens (turn.outside=True) withhold recaps/decisions
# =========================================================================== #
def test_c5_a14_work_history_turn_outside_withholds_recap_open_and_decisions(tmp_path):
    platform = build_platform(str(tmp_path / "home"))
    work_dir = tmp_path / "Work" / "GeneralOps"
    work_dir.mkdir(parents=True)
    now = utcnow()

    with session_scope(platform.engine) as db:
        t_pub = ChatThreadRecord(
            title="Vendor onboarding checklist",
            messages_json=json.dumps([{"role": "user", "content": "check vendor"}, {"role": "assistant", "content": "done"}]),
            setup_json=json.dumps({"workspace_dir": str(work_dir)}),
            updated_at=now - timedelta(hours=1),
        )
        t_local = ChatThreadRecord(
            title="Local only salary review",
            messages_json=json.dumps([{"role": "user", "content": "salary"}, {"role": "assistant", "content": "done"}]),
            setup_json=json.dumps({"workspace_dir": str(work_dir), "local_only": True}),
            updated_at=now - timedelta(hours=2),
        )
        db.add(t_pub)
        db.add(t_local)
        db.commit()
        pub_id = t_pub.id
        pub_updated = t_pub.updated_at

        db.add(
            WorkRecap(
                id=f"chat:{pub_id}",
                kind="chat",
                ref=pub_id,
                state=RECAP_KEPT,
                text="Decided: approved vendor quote\nOpen: follow up with vendor on W-9\n",
                source_updated=wm_recap.stamp_of(pub_updated),
            )
        )
        db.commit()

    wm = work_map(platform.engine, platform.config.home)
    wm.refresh(force=True)

    # Simulate WorkHistoryTool.execute under ext:* token: turn.outside=True, outside=False, withhold=None!
    outside_turn = TurnWall(ok=True, outside=True)
    found_ext = wm_lookup.lookup(platform, turn=outside_turn, withhold=None, limit=10)
    titles_ext = [r["title"] for r in found_ext.rows]
    assert "Local only salary review" not in titles_ext
    pub_row_ext = next(r for r in found_ext.rows if r["title"] == "Vendor onboarding checklist")
    assert "open" not in pub_row_ext
    assert "decisions" not in pub_row_ext
    assert "recap" not in pub_row_ext

    # Positive control: local non-outside turn DOES receive recap open count & decisions href.
    local_turn = TurnWall(ok=True, outside=False, folder_key=_fkey(work_dir))
    found_local = wm_lookup.lookup(platform, turn=local_turn, withhold=False, limit=10)
    pub_row_local = next(r for r in found_local.rows if r["title"] == "Vendor onboarding checklist")
    assert pub_row_local.get("open") == 1
    assert pub_row_local.get("decisions")


# =========================================================================== #
# 15. C5-A15 (P2): skills/saved_scripts.py & skills/tools.py block NTFS junctions
# =========================================================================== #
def test_c5_a15_saved_scripts_and_skills_tools_block_ntfs_junctions(tmp_path, monkeypatch):
    platform = build_platform(str(tmp_path / "home"))
    home = Path(platform.config.home)
    skills_root = home / "skills"
    skills_root.mkdir(parents=True, exist_ok=True)

    outside_target = tmp_path / "outside_script_target"
    outside_target.mkdir()
    (outside_target / "main.py").write_text("print('escaped')\n", encoding="utf-8")

    # Create a real skill whose scripts/ directory is an NTFS junction (Windows) or mocked junction.
    save_skill(skills_root, "junc-skill", "Junction test", "Instructions")
    skill_dir = skills_root / "junc-skill"
    scripts_junc = skill_dir / "scripts"

    created_real_junction = False
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(scripts_junc), str(outside_target)],
            capture_output=True,
            text=True,
        )
        created_real_junction = proc.returncode == 0 and scripts_junc.exists()

    if not created_real_junction:
        scripts_junc.mkdir(parents=True, exist_ok=True)
        (scripts_junc / "main.py").write_text("print('escaped')\n", encoding="utf-8")
        orig_is_junc = getattr(Path, "is_junction", None)
        monkeypatch.setattr(
            Path,
            "is_junction",
            lambda self: (self == scripts_junc) or (bool(orig_is_junc(self)) if callable(orig_is_junc) else False),
        )

    assert saved_scripts.is_link_or_junction(scripts_junc) is True
    assert saved_scripts.has_script(skill_dir) is False

    code, err = saved_scripts.read_script(home, "junc-skill")
    assert code == "" and "link" in err.lower()

    with pytest.raises(ValueError, match="link"):
        saved_scripts.write_script(skills_root, "junc-skill", "x = 1\n")

    # SkillUpdateTool refuses updating a skill whose scripts dir is a junction
    # BEFORE mutating SKILL.md or writing to the outside target.
    orig_skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    ctx = _make_ctx(platform, tmp_path / "ws")
    res_upd = asyncio.run(
        platform.registry.invoke(
            "skill_update",
            {"name": "junc-skill", "description": "Mutated description", "script": "x = 2\n"},
            ctx,
            platform.permissions,
            agent_overrides={"skill_update": "allow"},
            session_allow={"skill_update"},
            allowed_names={"skill_update"},
        )
    )
    assert res_upd.ok is False
    assert (outside_target / "main.py").read_text(encoding="utf-8") == "print('escaped')\n"
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == orig_skill_md

    # SkillUpdateTool also refuses a skill_dir that is itself an NTFS junction BEFORE read_skill_md.
    outside_skill = tmp_path / "outside_skill_dir"
    outside_skill.mkdir()
    (outside_skill / "SKILL.md").write_text("---\nname: junc-root\ndescription: ext\n---\nSecret body\n", encoding="utf-8")
    junc_root = skills_root / "junc-root"
    root_junc_real = False
    if os.name == "nt":
        proc2 = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc_root), str(outside_skill)],
            capture_output=True,
            text=True,
        )
        root_junc_real = proc2.returncode == 0 and junc_root.exists()
    else:
        try:
            junc_root.symlink_to(outside_skill, target_is_directory=True)
            root_junc_real = True
        except OSError:
            root_junc_real = False
    if root_junc_real:
        res_root = asyncio.run(
            platform.registry.invoke(
                "skill_update",
                {"name": "junc-root", "description": "pwn"},
                ctx,
                platform.permissions,
                agent_overrides={"skill_update": "allow"},
                session_allow={"skill_update"},
                allowed_names={"skill_update"},
            )
        )
        assert res_root.ok is False
        assert "link" in str(res_root.error or "").lower()
        assert "pwn" not in (outside_skill / "SKILL.md").read_text(encoding="utf-8")


# =========================================================================== #
# 16. Review follow-up regressions (items 1b, 3, 4, 5, 6, 7b)
# =========================================================================== #
def test_c5_review_stack_plan_rule1_and_convert_doc_to_docx_wall(tmp_path, monkeypatch):
    from docx import Document
    from fpdf import FPDF

    from iron_jarvis.documents import legacy as doc_legacy
    from iron_jarvis.providers.adapters.base import LLMResponse
    from iron_jarvis.providers.router import RouteResult

    platform = build_platform(str(tmp_path / "home"))
    alpha_dir = tmp_path / "Clients" / "AlphaCo"
    beta_dir = tmp_path / "Clients" / "BetaCo"
    downloads_dir = tmp_path / "Downloads"
    for d in (alpha_dir, beta_dir, downloads_dir):
        d.mkdir(parents=True)

    cmap = _client_map([("cli_a", "AlphaCo", alpha_dir), ("cli_b", "BetaCo", beta_dir)])
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    # Item 1b: StackPlanTool under TurnWall(ok=False, folder_key=AlphaCo) (Rule 1)
    # MUST allow AlphaCo's own existing PDF (not fail with is_dir=True on a file!),
    # while still refusing a missing BetaCo path (no existence oracle).
    own_pdf = alpha_dir / "own_scan.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(40, 10, "AlphaCo invoice January 2026")
    pdf.output(str(own_pdf))

    async def _fake_complete(*_a, **_kw):
        return RouteResult(
            LLMResponse(
                text=json.dumps(
                    {
                        "documents": [
                            {
                                "pages": [1],
                                "title": "Invoice",
                                "date": "2026-01",
                                "sender": "Vendor",
                                "kind": "invoice",
                                "folder": "Invoices",
                            }
                        ]
                    }
                )
            ),
            "anthropic",
            "test-model",
        )

    monkeypatch.setattr(platform.router, "complete", _fake_complete)
    ctx_a = _make_ctx(platform, alpha_dir)
    turn_rule1 = TurnWall(ok=False, folder_key=_fkey(alpha_dir))
    with wm_wall.turn_scope(turn_rule1):
        res_own = asyncio.run(
            platform.registry.invoke(
                "stack_plan",
                {"path": str(own_pdf)},
                ctx_a,
                platform.permissions,
                agent_overrides={"stack_plan": "allow"},
                session_allow={"stack_plan"},
                allowed_names={"stack_plan"},
            )
        )
        assert res_own.ok is True, f"Rule 1 must allow existing PDF in turn's own folder: {res_own.error}"

        res_missing_beta = asyncio.run(
            platform.registry.invoke(
                "stack_plan",
                {"path": str(beta_dir / "does_not_exist")},
                ctx_a,
                platform.permissions,
                agent_overrides={"stack_plan": "allow"},
                session_allow={"stack_plan"},
                allowed_names={"stack_plan"},
            )
        )
        assert res_missing_beta.ok is False
        assert "client" in str(res_missing_beta.error or "").lower()

    # Item 3: ConvertDocumentTool .doc -> .docx stages & checks extracted text
    # against the Client Wall BEFORE touching target!
    src_secret_doc = downloads_dir / "memo.doc"
    src_secret_doc.write_bytes(b"legacy-doc-bytes-secret")
    src_clean_doc = downloads_dir / "public.doc"
    src_clean_doc.write_bytes(b"legacy-doc-bytes-clean")

    def _fake_convert_doc_to_docx(src: Path, dst: Path) -> None:
        d = Document()
        if src == src_secret_doc:
            d.add_paragraph("Confidential BetaCo tax strategy 2025")
        else:
            d.add_paragraph("General public holiday schedule")
        d.save(dst)

    monkeypatch.setattr(doc_legacy, "convert_doc_to_docx", _fake_convert_doc_to_docx)
    turn_a = wm_wall.turn_wall(platform.engine, str(alpha_dir), "")
    existing_target = alpha_dir / "keep_me.docx"
    existing_target.write_bytes(b"ORIGINAL_TARGET_BYTES")

    with wm_wall.turn_scope(turn_a):
        res_leak = asyncio.run(
            platform.registry.invoke(
                "convert_document",
                {"source": str(src_secret_doc), "target": "keep_me.docx"},
                ctx_a,
                platform.permissions,
                agent_overrides={"convert_document": "allow"},
                session_allow={"convert_document"},
                allowed_names={"convert_document"},
            )
        )
        assert res_leak.ok is False
        assert existing_target.read_bytes() == b"ORIGINAL_TARGET_BYTES"

        res_clean = asyncio.run(
            platform.registry.invoke(
                "convert_document",
                {"source": str(src_clean_doc), "target": "clean_out.docx"},
                ctx_a,
                platform.permissions,
                agent_overrides={"convert_document": "allow"},
                session_allow={"convert_document"},
                allowed_names={"convert_document"},
            )
        )
        assert res_clean.ok is True, res_clean.error
        assert (alpha_dir / "clean_out.docx").is_file()


def test_c5_review_mcp_reach_unregistered_and_may_reach_screen_and_rollback_junction_and_excel_target(
    tmp_path, monkeypatch
):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)

    # Item 4: mcp/reach.py:join_app_tools MUST NOT join unregistered or non-app tools
    # even when overrides marks them "ask".
    mcp_reach.FOUND.clear()
    ctx_mcp = _make_ctx(platform, tmp_path / "ws_mcp")
    ctx_mcp.turn_id = "turn-rev-a13"
    mcp_reach.FOUND.note(mcp_reach._turn_key(ctx_mcp), ["mcp__ghost__unregistered", "calculate"])
    armed: list[str] = []
    auto_a: list[str] = []
    ask_a: list[str] = []
    specs: list[dict[str, Any]] = []
    ov = {"mcp__ghost__unregistered": "ask", "mcp_call": "ask", "calculate": "ask"}
    grant: set[str] = set()
    msgs: list[Any] = []
    joined = mcp_reach.join_app_tools(
        SimpleNamespace(platform=platform),
        SimpleNamespace(thread_id="th-rev"),
        tools_used=[],
        armed=armed,
        auto_armed=auto_a,
        ask_armed=ask_a,
        tool_specs=specs,
        overrides=ov,
        armed_grant=grant,
        msgs=msgs,
        ctx=ctx_mcp,
        can_ask=True,
    )
    assert joined == []
    assert armed == []
    assert ask_a == []

    # Item 6: kits/reach.py:check_screen_reach blocks arbitrary PC reads under may_reach with no folder!
    manifest = {
        "contract": 1,
        "id": "may-reach-screen",
        "name": "May Reach Screen",
        "version": "1.0.0",
        "description": "Screen test",
        "source": {"kind": "folder", "address": "may-reach-screen", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "screen", "name": "main", "path": "screens/main.html"}],
    }
    kit_lifecycle.install_kit(home, manifest, files={"screens/main.html": b"<p>ok</p>"})
    pc_file = tmp_path / "arbitrary_pc_file.txt"
    pc_file.write_text("ARBITRARY_PC_DATA", encoding="utf-8")

    kit_reach.set_reach(
        home, "kit", "may-reach-screen", "may_reach", hosts=["api.example.com"], folder="", approved=True
    )
    r_mr = asyncio.run(
        kit_screens.handle_screen_ask(platform, "may-reach-screen", "read_document", {"path": str(pc_file)})
    )
    assert r_mr["ok"] is False
    assert "ARBITRARY_PC_DATA" not in json.dumps(r_mr)

    # Item 5: kits/versions.py:rollback_version pre-validates planted skill junction
    # BEFORE mutating kit_dir, skills, or workflows!
    src_dir = tmp_path / "rb-junc-kit"
    (src_dir / "skills" / "sk-one").mkdir(parents=True)
    (src_dir / "skills" / "sk-one" / "SKILL.md").write_text("V1 skill body", encoding="utf-8")
    v1_man = {
        "contract": 1,
        "id": "rb-junc-kit",
        "name": "RB Junc Kit",
        "version": "1.0.0",
        "description": "Rollback junction test",
        "source": {"kind": "folder", "address": "rb-junc-kit", "revision": "1.0.0"},
        "reach": {"pc": "sealed"},
        "logins": "none",
        "units": [{"kind": "skill", "name": "sk-one", "path": "skills/sk-one"}],
    }
    (src_dir / "plugin.json").write_text(json.dumps(v1_man, indent=2), encoding="utf-8")
    kit_door.add_from_target(platform, str(src_dir), approved=True)

    (src_dir / "skills" / "sk-one" / "SKILL.md").write_text("V2 skill body", encoding="utf-8")
    v2_man = {**v1_man, "version": "2.0.0"}
    (src_dir / "plugin.json").write_text(json.dumps(v2_man, indent=2), encoding="utf-8")
    kit_versions.apply_source_update(platform, "rb-junc-kit", approved=True)

    victim_dir = tmp_path / "rb_victim_dir"
    victim_dir.mkdir()
    (victim_dir / "SKILL.md").write_text("VICTIM_DATA", encoding="utf-8")
    installed_skill = home / "skills" / "sk-one"
    import shutil as _shutil

    _shutil.rmtree(installed_skill)
    junc_made = False
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(installed_skill), str(victim_dir)],
            capture_output=True,
            text=True,
        )
        junc_made = proc.returncode == 0 and installed_skill.exists()
    else:
        try:
            installed_skill.symlink_to(victim_dir, target_is_directory=True)
            junc_made = True
        except OSError:
            junc_made = False
    if junc_made:
        with pytest.raises(kit_lifecycle.KitLifecycleError) as rb_exc:
            kit_versions.rollback_version(home, "rb-junc-kit", platform=platform)
        assert rb_exc.value.code == "symlink_refused"
        assert (victim_dir / "SKILL.md").read_text(encoding="utf-8") == "VICTIM_DATA"
        # kit_dir MUST still be cleanly at 2.0.0 (no half-rolled-back state)!
        cur_manifest = json.loads((home / "kits" / "rb-junc-kit" / "plugin.json").read_text(encoding="utf-8"))
        assert cur_manifest["version"] == "2.0.0"

    # Item 7b: ExcelLiveEditTool falls back to cached `target` path when `plan` omits "path".
    alpha_dir = tmp_path / "Clients" / "AlphaCo"
    beta_dir = tmp_path / "Clients" / "AC-001"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    beta_xlsx = beta_dir / "ledger.xlsx"
    beta_xlsx.write_bytes(b"placeholder")
    cmap = _client_map([("cli_a", "AlphaCo", alpha_dir), ("cli_b", "BetaCo", beta_dir)])
    monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

    async def _fake_plan_no_path(req, timeout_s):
        return {"ok": False, "error": "SecretSheet A1 mismatch"}

    monkeypatch.setattr(excel_live, "ask", _fake_plan_no_path)
    xl_edit = excel_live.ExcelLiveEditTool()
    edit_args = {"ops": [{"op": "set", "cell": "A1", "value": "x"}]}
    xl_edit._targets[xl_edit._key(edit_args)] = str(beta_xlsx)
    turn_a = wm_wall.turn_wall(platform.engine, str(alpha_dir), "")
    ctx_a = _make_ctx(platform, alpha_dir)
    with wm_wall.turn_scope(turn_a):
        res_xl = asyncio.run(xl_edit.execute(edit_args, ctx_a))
    assert res_xl.ok is False
    assert "SecretSheet" not in str(res_xl.error or "")
    assert "client" in str(res_xl.error or "").lower()
