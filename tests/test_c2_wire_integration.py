"""Stage 2 cross-track wire integration tests (`feat/c2-v1808`).

Verifies all 6 Cycle 2 cross-track wire contracts end-to-end across merged
Track 2A (`feat/c2-ext`), Track 2B (`feat/c2-models`), Track 2C
(`feat/c2-devices`), and Track 2D (`feat/c2-ux`):

1. C2-49 (`daemon/routes/connections.py:list_models` <-> `peers/model_relay.py:maybe_resync_later`)
2. C2-30 (`kits/plugged.py` <-> `dashboard/components/plugins/PluginsList.tsx` + `POST /mcp/servers/{name}/reload`)
3. C2-31 (`daemon/routes/agents_panel.py` <-> `dashboard/lib/chatToolGroups.ts`)
4. C2-32 (`daemon/routes/phone.py` <-> `dashboard/app/chat/page.tsx` & `dashboard/lib/v1806Client.ts`)
5. C2-24 (`desktop/main.js:handlePowerResume` <-> `dashboard/lib/useEvents.ts:EventsProvider`)
6. C2-33 (`daemon/chat_turn.py:office_audit_receipt` <-> `dashboard/lib/v1806Client.ts:decodeOfficeAudit`)
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.deliverables.office_audit import audit_office_deliverables
from iron_jarvis.kits import script_tools
from iron_jarvis.mcp import sign_in as mcp_sign_in
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.peers import model_relay as MR

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = REPO_ROOT / "desktop" / "main.js"
DASHBOARD_DIR = REPO_ROOT / "dashboard"

INSTALL_TOKEN = "unit-install-token-c2-wire"
HAS_NODE = shutil.which("node") is not None

pytestmark = [pytest.mark.timeout(120)]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift_js_block(src: str, header: str) -> str:
    start = src.index(header)
    open_paren = src.find("(", start)
    scan_from = start
    if open_paren != -1:
        pdepth = 0
        for idx in range(open_paren, len(src)):
            if src[idx] == "(":
                pdepth += 1
            elif src[idx] == ")":
                pdepth -= 1
                if pdepth == 0:
                    scan_from = idx + 1
                    break
    brace = src.index("{", scan_from)
    depth = 0
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escaped = False
    i = brace
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start : i + 1]
        i += 1
    raise AssertionError(f"Unbalanced JS block starting with {header!r}")


# =========================================================================== #
# 1. C2-49: GET /models (sync threadpool) -> peers/model_relay.maybe_resync_later
# =========================================================================== #
def test_c2_49_wire_get_models_threadpool_triggers_maybe_resync_later_via_live_rearm_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    d = app.state.d

    # Controlled background event loop placed on d._live_rearm["loop"] just as
    # FastAPI lifespan does (daemon/app.py), so TestClient's sync threadpool
    # handler for GET /models exercises the real worker-thread -> loop hop.
    bg_loop = asyncio.new_event_loop()
    loop_ready = threading.Event()

    def _run_loop() -> None:
        asyncio.set_event_loop(bg_loop)
        loop_ready.set()
        bg_loop.run_forever()

    thread = threading.Thread(target=_run_loop, daemon=True)
    thread.start()
    assert loop_ready.wait(timeout=5.0)

    sync_called = threading.Event()
    sync_loops: list[asyncio.AbstractEventLoop] = []
    now_box = [1000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    async def _fake_sync(target_d: Any, peer_name: str | None = None) -> dict[str, str]:
        sync_loops.append(asyncio.get_running_loop())
        sync_called.set()
        return {}

    monkeypatch.setattr(MR, "sync", _fake_sync)

    try:
        client = TestClient(app)
        # Case A: without a running loop in d._live_rearm, GET /models succeeds
        # without raising RuntimeError and does NOT stamp _peer_models_last_sync_at.
        d._live_rearm.pop("loop", None)
        d._peer_models_last_sync_at = None
        r_no_loop = client.get("/models", headers=_auth_headers())
        assert r_no_loop.status_code == 200
        assert "models" in r_no_loop.json()
        assert getattr(d, "_peer_models_last_sync_at", None) is None
        assert not sync_called.is_set()

        # Case B: with a live loop in d._live_rearm["loop"], GET /models runs in
        # Starlette's sync threadpool and hops onto bg_loop cleanly without error.
        d._live_rearm["loop"] = bg_loop
        r_live = client.get("/models", headers=_auth_headers())
        assert r_live.status_code == 200
        assert "models" in r_live.json()
        assert sync_called.wait(timeout=5.0), "GET /models failed to schedule peer sync on d._live_rearm['loop']"
        assert sync_loops == [bg_loop]
        assert getattr(d, "_peer_models_last_sync_at", None) == pytest.approx(1000.0)

        # Case C: second call within LAZY_RESYNC_TTL_S (60s) is debounced (no second sync).
        sync_called.clear()
        now_box[0] = 1015.0
        r_debounced = client.get("/models", headers=_auth_headers())
        assert r_debounced.status_code == 200
        # Wait one loop turn to confirm nothing was scheduled.
        fut = asyncio.run_coroutine_threadsafe(asyncio.sleep(0), bg_loop)
        fut.result(timeout=5.0)
        assert not sync_called.is_set()
    finally:
        d._live_rearm.pop("loop", None)
        bg_loop.call_soon_threadsafe(bg_loop.stop)
        thread.join(timeout=5.0)
        bg_loop.close()


# =========================================================================== #
# 2. C2-30: GET /plugins extension status fields + POST /mcp/servers/{name}/reload
# =========================================================================== #
def test_c2_30_wire_plugins_extension_health_and_reload_route_match_plugins_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    platform.config.mcp_servers = [
        mcp_sign_in.mark_row(
            {
                "name": "acme-cloud",
                "transport": "http",
                "url": "https://mcp.example.test/v1",
                "enabled": True,
            },
            "Acme",
        ),
        {
            "name": "paused-ext",
            "transport": "stdio",
            "command": "echo",
            "args": ["hi"],
            "enabled": False,
        },
    ]

    orig_statuses = dict(mcp_tools._LOAD_STATUS)
    monkeypatch.setitem(
        mcp_tools._LOAD_STATUS,
        "acme-cloud",
        {
            "state": "failed",
            "reason": f"it {mcp_sign_in.SIGN_IN_FIRST} with Acme",
            "last_error": f"acme-cloud {mcp_sign_in.SIGN_IN_FIRST}",
            "tools_loaded": 0,
        },
    )
    monkeypatch.setitem(
        mcp_tools._LOAD_STATUS,
        "paused-ext",
        {
            "state": "failed",
            "reason": "Old error while previously enabled",
            "last_error": "Old error",
            "tools_loaded": 0,
        },
    )

    try:
        resp = client.get("/plugins", headers=_auth_headers())
        assert resp.status_code == 200
        rows = resp.json()["plugins"]
        by_id = {r["id"]: r for r in rows if r.get("kind") == "extension"}

        assert "acme-cloud" in by_id
        acme = by_id["acme-cloud"]
        assert acme["state"] == "failed"
        assert acme["reason"] == f"it {mcp_sign_in.SIGN_IN_FIRST} with Acme"
        assert acme["last_error"] == f"acme-cloud {mcp_sign_in.SIGN_IN_FIRST}"
        assert acme["needs_sign_in"] is True

        # Switched-off extension must report state="off" with cleared reason/last_error/needs_sign_in
        # so PluginsList.tsx does not render a stale error banner on an intentionally disabled row.
        assert "paused-ext" in by_id
        paused = by_id["paused-ext"]
        assert paused["state"] == "off"
        assert paused["reason"] is None
        assert paused["last_error"] is None
        assert paused["needs_sign_in"] is False

        # Stub reload_pack so POST /mcp/servers/{name}/reload exercises the real route
        # without spawning any network/subprocess call.
        def _fake_reload_pack(_plat: Any, name: str, **_kw: Any) -> dict[str, Any]:
            if name != "acme-cloud":
                raise KeyError(name)
            return {
                "ok": False,
                "tools_loaded": 0,
                "last_error": "Upstream returned 503",
            }

        monkeypatch.setattr(mcp_tools, "reload_pack", _fake_reload_pack)
        reload_resp = client.post("/mcp/servers/acme-cloud/reload", json={}, headers=_auth_headers())
        assert reload_resp.status_code == 200
        reload_body = reload_resp.json()
        assert reload_body["ok"] is False
        assert reload_body["tools_loaded"] == 0
        assert reload_body["last_error"] == "Upstream returned 503"

        # Cross-check PluginsList.tsx consumes the exact keys and reload route URL.
        ui_src = _read_lf(DASHBOARD_DIR / "components" / "plugins" / "PluginsList.tsx")
        for key in ("state?: string | null", "reason?: string | null", "last_error?: string | null", "needs_sign_in?: boolean"):
            assert key in ui_src, f"PluginsList.tsx missing PluginRow field {key}"
        assert "`/mcp/servers/${encodeURIComponent(row.id)}/reload?detail=1`" in ui_src
        assert "res.ok === false" in ui_src
        assert "res.reason || res.last_error" in ui_src
        assert "`/tools?server=${encodeURIComponent(r.id)}`" in ui_src
    finally:
        mcp_tools._LOAD_STATUS.clear()
        mcp_tools._LOAD_STATUS.update(orig_statuses)


# =========================================================================== #
# 3. C2-31: GET /tools custom_script metadata <-> chatToolGroups.ts
# =========================================================================== #
def test_c2_31_wire_get_tools_custom_script_metadata_matches_chat_tool_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    home = Path(platform.config.home)
    client = TestClient(app)

    created = script_tools.create_starter_script(home)
    assert created.get("created") is True
    reloaded = script_tools.reload_custom_script_tools(platform)
    assert reloaded.get("total", 0) >= 1

    resp = client.get("/tools", headers=_auth_headers())
    assert resp.status_code == 200
    tools = resp.json()["tools"]

    custom_rows = [t for t in tools if t.get("source") == "custom_script"]
    assert len(custom_rows) >= 1, "GET /tools did not tag registered custom script tool with source='custom_script'"
    starter = custom_rows[0]
    assert isinstance(starter.get("permission_key"), str)
    assert starter["permission_key"].startswith("custom_script:")
    # Verify custom script tool name itself does not rely on a "custom_script:" prefix,
    # proving the new wire fields (`source` + `permission_key`) are required end-to-end.
    assert not str(starter.get("name") or "").startswith("custom_script:")

    ts_src = _read_lf(DASHBOARD_DIR / "lib" / "chatToolGroups.ts")
    assert 't.source === "custom_script"' in ts_src
    assert 't.permission_key?.startsWith("custom_script:")' in ts_src
    assert "TOOL_LIST_CAP = 100" in ts_src
    assert "if (isCustomScriptTool(t)) customFirst.push(t)" in ts_src


# =========================================================================== #
# 4. C2-32: GET /phone/sessions/{id}/deliverables <-> chat/page.tsx & v1806Client.ts
# =========================================================================== #
def test_c2_32_wire_phone_session_deliverables_matches_v1806_client_and_chat_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    # Workspace 1: normal (non-local-only) with >50 files to trigger truncated=True,
    # string document paths, and `checked.checks` entries.
    ws_norm = tmp_path / "ws_norm"
    (ws_norm / "reports").mkdir(parents=True)
    q4_path = ws_norm / "reports" / "q4.xlsx"
    q4_bytes = b"xlsx-demo-payload-24byte"
    q4_path.write_bytes(q4_bytes)
    for idx in range(55):
        (ws_norm / f"item_{idx:02d}.txt").write_text(f"row {idx}\n", encoding="utf-8")

    tid_norm = "chat_wire_c2_32_norm"
    messages_norm = [
        {
            "role": "assistant",
            "content": "Prepared your Q4 report.",
            "turnId": "turn_1",
            "documents": [str(q4_path)],
            "checked": {
                "line": "Checked by Iron Jarvis: Q4 totals reconcile.",
                "tone": "quiet",
                "checks": [
                    {
                        "check": "sheet_totals",
                        "label": "reports/q4.xlsx",
                        "result": "passed",
                        "said": "All totals match source ledger",
                        "who": "by Iron Jarvis",
                    }
                ],
            },
        }
    ]

    # Workspace 2: local_only=True — files still listed with local_only=True,
    # while download endpoint fails closed with 403.
    ws_local = tmp_path / "ws_local"
    ws_local.mkdir()
    secret_tax = ws_local / "client_return.pdf"
    secret_tax.write_bytes(b"%PDF-1.4\nlocal-only")
    tid_local = "chat_wire_c2_32_local"

    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid_norm,
                title="Q4 Deliverables",
                setup_json=json.dumps({"workspace_dir": str(ws_norm), "local_only": False}),
                messages_json=json.dumps(messages_norm),
            )
        )
        db.add(
            ChatThreadRecord(
                id=tid_local,
                title="Private Tax Chat",
                setup_json=json.dumps({"workspace_dir": str(ws_local), "local_only": True}),
                messages_json=json.dumps([]),
            )
        )
        db.commit()

    r_norm = client.get(f"/phone/sessions/{tid_norm}/deliverables", headers=_auth_headers())
    assert r_norm.status_code == 200
    data = r_norm.json()
    assert data["thread_id"] == tid_norm
    assert data["local_only"] is False
    assert data["truncated"] is True
    assert any(d["name"] == "q4.xlsx" and d["rel_path"] == "reports/q4.xlsx" for d in data["deliverables"])
    assert any(
        c["check"] == "sheet_totals"
        and c["result"] == "passed"
        and "totals match" in c["detail"].lower()
        and c["by"] == "by Iron Jarvis"
        for c in data["checks"]
    )
    assert len(data["workspace_files"]) == 50
    for wf in data["workspace_files"]:
        assert isinstance(wf.get("size_bytes"), int)
        assert wf["size_bytes"] == wf["size"]
        assert wf["size_bytes"] > 0

    r_local = client.get(f"/phone/sessions/{tid_local}/deliverables", headers=_auth_headers())
    assert r_local.status_code == 200
    local_data = r_local.json()
    assert local_data["local_only"] is True
    assert local_data["truncated"] is False
    assert any(wf["rel_path"] == "client_return.pdf" and wf["size_bytes"] == len(b"%PDF-1.4\nlocal-only") for wf in local_data["workspace_files"])

    # Local-only file download must remain fail-closed 403.
    r_dl = client.get(
        f"/phone/sessions/{tid_local}/deliverables/file",
        params={"rel_path": "client_return.pdf", "download": "1"},
        headers=_auth_headers(),
    )
    assert r_dl.status_code == 403

    # Cross-check v1806Client.ts and chat/page.tsx consume these exact keys.
    client_ts = _read_lf(DASHBOARD_DIR / "lib" / "v1806Client.ts")
    chat_tsx = _read_lf(DASHBOARD_DIR / "app" / "chat" / "page.tsx")
    for field in ("local_only?: boolean", "truncated?: boolean", "size_bytes?: number", "workspace_files: PhoneWorkspaceFile[]"):
        assert field in client_ts
    assert "deliverablesData.local_only" in chat_tsx
    assert "!deliverablesData.local_only" in chat_tsx
    assert "deliverablesData.truncated" in chat_tsx
    assert "f.size_bytes ?? f.size" in chat_tsx


# =========================================================================== #
# 5. C2-24: desktop/main.js handlePowerResume() <-> dashboard/lib/useEvents.ts
# =========================================================================== #
@pytest.mark.skipif(not HAS_NODE, reason="node is required to execute JS wire pin")
def test_c2_24_wire_desktop_power_resume_event_matches_use_events_force_reconnect() -> None:
    main_src = _read_lf(MAIN_JS)
    notify_one = _lift_js_block(main_src, "function notifyWindowDaemonReady(")
    notify_all = _lift_js_block(main_src, "function notifyAllWindowsDaemonReady(")
    handle_resume = _lift_js_block(main_src, "function handlePowerResume(")

    # Execute the actual lifted desktop/main.js functions in Node, then run each
    # emitted executeJavaScript payload against a mock window with CustomEvent to
    # prove the exact event type & detail.reason wire contract.
    script = f"""
const RESUME_WATCHDOG_GRACE_MS = 15000;
const PEER_SYNC_RESUME_DELAY_MS = 3500;
let _systemSuspended = true;
let _resumeGraceUntil = 0;
let _dwMissed = 2;
const dispatched = [];
function desktopLog() {{}}
function reconnectDaemonEvents() {{}}
function kickPeerSyncOnResume() {{}}
function makeWin(name) {{
  return {{
    isDestroyed: () => false,
    webContents: {{
      executeJavaScript: (js) => {{
        const win = {{
          dispatchEvent: (ev) => dispatched.push({{ win: name, type: ev.type, detail: ev.detail }}),
        }};
        const fn = new Function("window", "CustomEvent", "Event", js);
        fn(win, CustomEvent, Event);
        return Promise.resolve();
      }},
    }},
  }};
}}
const mainWin = makeWin("main");
const popouts = new Map([["p1", makeWin("popout1")]]);
const quickAnswerWin = makeWin("quick");
{notify_one}
{notify_all}
{handle_resume}
handlePowerResume();
if (kickPeerSyncOnResume._resumeTimer) clearTimeout(kickPeerSyncOnResume._resumeTimer);
process.stdout.write(JSON.stringify(dispatched));
"""
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"node failed: {proc.stderr}"
    events = json.loads(proc.stdout)
    assert [e["win"] for e in events] == ["main", "popout1", "quick"]
    for ev in events:
        assert ev["type"] == "ij-service-ready"
        assert ev["detail"] == {"reason": "resume"}

    # Cross-check dashboard/lib/useEvents.ts dispatches forceReconnect() on that exact event + detail.
    use_events_src = _read_lf(DASHBOARD_DIR / "lib" / "useEvents.ts")
    assert 'window.addEventListener("ij-service-ready", onReady)' in use_events_src
    assert re.search(r"detail\?\.reason", use_events_src)
    assert 'if (reason === "resume")' in use_events_src
    assert "owned.forceReconnect();" in use_events_src


# =========================================================================== #
# 6. C2-33: chat_turn.office_audit_receipt <-> v1806Client.decodeOfficeAudit
# =========================================================================== #
def test_c2_33_wire_office_audit_receipt_unverified_formulas_matches_decode_office_audit(
    tmp_path: Path,
) -> None:
    # Build a real workbook with an Excel-only dynamic-array formula (UNIQUE)
    # so the real audit_office_deliverables() populates unverified_formulas end-to-end.
    wb_path = tmp_path / "lookup_model.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Model"
    ws["A1"] = "North"
    ws["A2"] = "South"
    ws["C1"] = "=UNIQUE(A1:A2)"
    wb.save(wb_path)

    report = audit_office_deliverables([wb_path], workspace=tmp_path)
    assert report.files_checked == 1
    assert len(report.unverified_formulas) >= 1, f"Expected UNIQUE in unverified_formulas, got {report}"
    assert report.formula_errors == []
    assert report.ok is True

    receipt = chat_turn.office_audit_receipt(SimpleNamespace(office_audit=report))
    assert receipt is not None
    expected_keys = {
        "ok",
        "files_checked",
        "formulas_checked",
        "formula_errors",
        "unverified_formulas",
        "structural_issues",
        "leak_warnings",
        "summary_line",
    }
    assert expected_keys.issubset(receipt.keys())
    assert receipt["ok"] is True
    assert receipt["files_checked"] == 1
    assert receipt["formula_errors"] == []
    assert len(receipt["unverified_formulas"]) >= 1
    assert any("UNIQUE" in item.upper() or "C1" in item for item in receipt["unverified_formulas"])

    # Verify BOTH chat lanes (POST chat_turn.py and streaming routes/chat.py) wire office_audit_receipt.
    chat_turn_src = _read_lf(REPO_ROOT / "src" / "iron_jarvis" / "daemon" / "chat_turn.py")
    chat_route_src = _read_lf(REPO_ROOT / "src" / "iron_jarvis" / "daemon" / "routes" / "chat.py")
    assert "office_audit_receipt(" in chat_turn_src
    assert "_chat_turn.office_audit_receipt(" in chat_route_src

    # Verify v1806Client.ts decodeOfficeAudit reads every snake_case key produced by office_audit_receipt.
    client_ts = _read_lf(DASHBOARD_DIR / "lib" / "v1806Client.ts")
    for wire_key in (
        "o.files_checked",
        "o.formulas_checked",
        "o.formula_errors",
        "o.unverified_formulas",
        "o.structural_issues",
        "o.leak_warnings",
        "o.summary_line",
        "o.ok",
    ):
        assert wire_key in client_ts, f"decodeOfficeAudit missing wire key {wire_key}"
