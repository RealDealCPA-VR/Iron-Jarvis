"""Stage 2 cross-track wire integration tests (`feat/c5-v1811`).

Verifies all 5 Cycle 5 cross-track hardening contracts end-to-end across merged
Track 5A (`feat/c5-ext`), Track 5B (`feat/c5-models`), Track 5C
(`feat/c5-devices`), and Track 5D (`feat/c5-ux`):

1. C5-A2 + C5-B4 + C5-B8:
   End-to-end Local-only integrity across `providers/egress.py`,
   `providers/router.py`, and `capability_search/join.py`:
   - `set_thread_local_only` fails closed (`None`, zero overwrite) on corrupt
     or non-dict `setup_json` while `thread_local_only_read` also fails closed
     (`None`), preventing silent hold loss.
   - `ModelRouter._stays(prov, model)` rejects `:cloud` / `-cloud` models on
     local Ollama endpoints in both `_resolve` (local_oracle) and
     `_resolve_auto` (auto_route), falling back cleanly to the local model.
   - `join_found` refuses `custom_script:*` under `local_only and not can_ask`
     even for pure read-only scripts with empty `reach_hosts`, and requires
     ask-first (`found_asks`) when `can_ask=True`.
2. C5-A12 + C5-D5:
   Bidirectional webhook direction collision (`InboundWebhooks.register` and
   `OutboundWebhooks.register` both raise `ValueError` and `POST /webhooks`
   answers HTTP 409 without clobbering DB rows or live handlers) + honest
   `<LoadFailedLine` rendering in `WebhooksPanel.tsx` (and peer Cycle 5 error
   surfaces) ahead of `<Empty`.
3. C5-A4/A5/A6 + C5-B10:
   Document confidentiality end-to-end: Client Wall blocks cross-folder
   document, PDF, Excel, and `live:` Excel reads (including spanning/plain
   non-client turns), while permitting Client B's own reads; and `_redact_xlsx`
   / `redact_file` scrubs string cells, cell comments + authors, headers &
   footers, Excel Table column headers + totals labels, and `docProps/core.xml`
   properties with passing XML read-back verification (and fails closed when an
   uneditable term survives).
4. C5-C1 + C5-C4:
   Persistence durability end-to-end: `_EventWriteBatcher` handles concurrent
   write-then-`eventrecord` reads with zero AB-BA deadlock, preserves inline
   flushed events across full transaction rollbacks and nested savepoint
   rollbacks, and `restore_backup_live` stages live `-wal`/`-shm` sidecars and
   restores them intact when `os.replace` raises `PermissionError` so
   uncheckpointed WAL writes are never lost.
5. C5-D15 + C5-C5:
   Zero spaced em-dashes (` — `) across all Cycle 5 touched UI/sidepanel
   strings (`LongTerm.tsx`, `PluginsList.tsx`, `DirectoryPage.tsx`,
   `SwarmPane.tsx`, `CliUpdatesModal.tsx`, `FilePickerModal.tsx`,
   `recording.ts`, and `sidepanel.ts`) and `"memory base"` vocabulary in
   `LongTerm.tsx`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import docx
import openpyxl
import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF
from openpyxl.comments import Comment
from openpyxl.worksheet.table import Table
from sqlalchemy import text
from sqlmodel import select

import iron_jarvis.core.db as db_mod
import iron_jarvis.maintenance as maintenance_mod
from iron_jarvis.browser.panetokens import INSTALL_TOKEN_ENV
from iron_jarvis.capability_search import index as cap_index
from iron_jarvis.capability_search import join as cap_join
from iron_jarvis.core.db import (
    _EVENT_BATCHER_ATTR,
    flush_events,
    init_db,
    make_engine,
    persist_event,
    session_scope,
)
from iron_jarvis.core.events import Event, EventBus
from iron_jarvis.core.models import (
    ChatThreadRecord,
    EventRecord,
    Session as IJSession,
)
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import excel_live
from iron_jarvis.documents.office_tools import DocxEditTool
from iron_jarvis.documents.pdf_tools import PdfSplitTool
from iron_jarvis.documents.redact import redact_file
from iron_jarvis.kits.script_tools import ScriptTool
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.router import ModelRouter
from iron_jarvis.tools.base import Reversibility, RiskClass, ToolContext
from iron_jarvis.webhooks.models import WebhookRecord
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap.clients import (
    ClientRoot,
    names as client_names,
    store as wm_store,
    wall as wm_wall,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"

INSTALL_TOKEN = "unit-install-token-c5-wire"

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


def _wait_until(predicate, *, timeout_s: float = 3.0, step_s: float = 0.01) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step_s)
    return bool(predicate())


class _LocalEndpointAdapter(LLMAdapter):
    """Minimal adapter backed by a loopback Ollama endpoint for router tests."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        self._endpoint = "http://127.0.0.1:11434"

    async def complete(self, *, system, messages, tools, **_kw) -> LLMResponse:
        return LLMResponse(text=f"{self.provider}:{self.model}", tool_calls=[], usage={})


def _fkey(folder: str | Path) -> str:
    return wm_keys.folder_key(wm_keys.home_folder(str(folder)))


def _make_client_map(clients: list[tuple[str, str, Path]]) -> wm_store.ClientMap:
    roots = tuple(
        ClientRoot(cid, cname, _fkey(folder), str(folder))
        for cid, cname, folder in clients
    )
    return wm_store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=(),
        names={
            cid: (cname, client_names.signature(cname), ())
            for cid, cname, _folder in clients
        },
        waiting_names={},
    )


# =========================================================================== #
# 1. C5-A2 + C5-B4 + C5-B8: End-to-end Local-only integrity
# =========================================================================== #
def test_c5_a2_b4_b8_wire_local_only_integrity_end_to_end(tmp_path: Path) -> None:
    home = tmp_path / "home"
    platform = build_platform(str(home))
    platform.config.capability_search = True

    try:
        # --- Part A (C5-B4): Corrupt or non-dict setup_json fails closed ---
        corrupt_raw = '{"local_only": true, "local_only_holds": ["gmail"'
        non_dict_raw = '["unexpected-array"]'
        with session_scope(platform.engine) as db:
            db.add_all(
                [
                    ChatThreadRecord(
                        id="thr_c5_corrupt",
                        title="Corrupt thread",
                        setup_json=corrupt_raw,
                        messages_json="[]",
                    ),
                    ChatThreadRecord(
                        id="thr_c5_nondict",
                        title="Non-dict thread",
                        setup_json=non_dict_raw,
                        messages_json="[]",
                    ),
                    ChatThreadRecord(
                        id="thr_c5_clean",
                        title="Clean thread",
                        setup_json=json.dumps({"local_only": False}),
                        messages_json="[]",
                    ),
                ]
            )
            db.commit()

        # Fail-closed reader reports None (unread) on corrupt setup_json.
        assert egress.thread_local_only_read(platform.engine, "thr_c5_corrupt") is None
        assert egress.thread_local_only_read(platform.engine, "thr_c5_nondict") is None

        # set_thread_local_only refuses BOTH False and True writes on corrupt / non-dict rows
        # and preserves the exact stored setup_json untouched (never silently wipes holds).
        assert egress.set_thread_local_only(platform.engine, "thr_c5_corrupt", False) is None
        assert egress.set_thread_local_only(platform.engine, "thr_c5_corrupt", True) is None
        assert egress.set_thread_local_only(platform.engine, "thr_c5_nondict", False) is None
        with session_scope(platform.engine) as db:
            row_bad = db.get(ChatThreadRecord, "thr_c5_corrupt")
            row_arr = db.get(ChatThreadRecord, "thr_c5_nondict")
            assert row_bad is not None and row_bad.setup_json == corrupt_raw
            assert row_arr is not None and row_arr.setup_json == non_dict_raw

        # Positive control: valid thread toggles Local only cleanly and reads back True.
        assert egress.set_thread_local_only(platform.engine, "thr_c5_clean", True) is True
        assert egress.thread_local_only_read(platform.engine, "thr_c5_clean") is True
        assert egress.thread_local_only(platform.engine, "thr_c5_clean") is True

        # --- Part B (C5-B8): ModelRouter._stays(prov, model) rejects :cloud models ---
        mgr = ProviderManager(default_model="qwen2.5:7b")
        mgr._endpoints = {"ollama": "http://127.0.0.1:11434"}  # type: ignore[attr-defined]
        mgr.available = lambda p: p == "ollama"  # type: ignore[method-assign]
        mgr.default_model_for = lambda p: "qwen2.5:7b"  # type: ignore[method-assign]
        mgr.get = lambda p, m=None: _LocalEndpointAdapter(p, m or "qwen2.5:7b")  # type: ignore[method-assign]

        router_oracle = ModelRouter(
            mgr,
            "ollama",
            EventBus(),
            local_oracle=lambda _tc: ("ollama", "deepseek-v3.1:671b-cloud"),
        )
        assert router_oracle._stays("ollama", "qwen2.5:7b") is True
        assert router_oracle._stays("ollama", "deepseek-v3.1:671b-cloud") is False
        assert router_oracle._stays("ollama", "qwen3:32b:cloud") is False

        async def _cloud_auto_route(_system, _messages, _tools, _task_class):
            return {
                "provider": "ollama",
                "model": "qwen3-coder:480b:cloud",
                "tier": "strong",
                "classifier": "c5-wire",
            }

        router_auto = ModelRouter(
            mgr,
            "auto",
            EventBus(),
            auto_route=_cloud_auto_route,
        )

        # --- Part C (C5-A2): join_found refuses custom_script:* under local_only + not can_ask ---
        ws = tmp_path / "ws"
        ws.mkdir()
        script_file = ws / "ledger_reader.py"
        script_file.write_text("def run(args):\n    return {'ok': True, 'output': 'ok'}\n", encoding="utf-8")
        ro_script = ScriptTool(
            tool_id="c5_wire_ro_script",
            name="c5_wire_ro_script",
            description="Read archived local ledger rows.",
            input_schema={"type": "object", "properties": {}},
            script_path=script_file,
            script_id="c5_wire_ro_script",
            runtime="python",
            risk_class=RiskClass.READ,
            reversibility=Reversibility.READONLY,
            reach_hosts=(),
        )
        platform.registry.register(ro_script, custom=True)

        d_stub = SimpleNamespace(platform=platform)
        body_stub = SimpleNamespace(auto_tools=True, granted_tools=[])

        def _make_ctx(turn_id: str) -> ToolContext:
            return ToolContext(
                session_id="chat",
                agent_run_id=f"run-{turn_id}",
                workspace=ws,
                config=platform.config,
                event_bus=platform.event_bus,
                engine=platform.engine,
                turn_id=turn_id,
            )

        # Drive all three layers under the real Local-only scope activated by the thread!
        is_local = egress.thread_local_only_read(platform.engine, "thr_c5_clean") is True
        assert is_local is True
        with egress.local_only_scope(is_local):
            # 1) Router oracle rejects -cloud model and falls back to local default.
            adapter_res, prov_res, downgraded_res = router_oracle._resolve(None, None, "general")
            assert downgraded_res is False
            assert prov_res == "ollama"
            assert adapter_res.model == "qwen2.5:7b"
            assert router_oracle._resolve_reason != "local-oracle"

            # 2) Auto-router rejects :cloud model and falls back to local default.
            adapter_auto, prov_auto, downgraded_auto, auto_info = asyncio.run(
                router_auto._resolve_auto("", [LLMMessage("user", "summarize")], [], "general")
            )
            assert downgraded_auto is False
            assert prov_auto == "ollama"
            assert adapter_auto.model == "qwen2.5:7b"
            assert auto_info is not None and auto_info.get("fallback") is True

            # 3) asks_when_found treats pure read-only ScriptTool as ask-first under Local only.
            assert cap_join.asks_when_found(platform.registry, ro_script.name, platform) is True

            # 4) Non-interactive lane (can_ask=False) refuses custom_script:* under Local only.
            cap_join.FOUND.clear()
            ctx_no_ask = _make_ctx("t-c5-local-no-ask")
            key_no_ask = cap_join.turn_key(ctx_no_ask)
            cap_join.FOUND.note(
                key_no_ask,
                [
                    {
                        "kind": cap_index.KIND_CUSTOM_SCRIPT,
                        "id": "custom_script:c5_wire_ro_script",
                        "tool": ro_script.name,
                    }
                ],
            )
            armed_na: list[str] = []
            ask_na: list[str] = []
            joined_na = cap_join.join_found(
                d_stub,
                body_stub,
                tools_used=[],
                armed=armed_na,
                auto_armed=[],
                ask_armed=ask_na,
                tool_specs=[],
                overrides={},
                armed_grant=set(),
                msgs=[],
                ctx=ctx_no_ask,
                can_ask=False,
                found_asks=None,
            )
            assert joined_na == []
            assert armed_na == []
            assert ask_na == []

            # 5) Interactive lane (can_ask=True) admits it ONLY behind ask-first card (found_asks).
            ctx_ask = _make_ctx("t-c5-local-can-ask")
            cap_join.FOUND.note(
                cap_join.turn_key(ctx_ask),
                [
                    {
                        "kind": cap_index.KIND_CUSTOM_SCRIPT,
                        "id": "custom_script:c5_wire_ro_script",
                        "tool": ro_script.name,
                    }
                ],
            )
            armed_a: list[str] = []
            ask_a: list[str] = []
            ov_a: dict[str, str] = {}
            grant_a: set[str] = set()
            fasks_a: set[str] = set()
            joined_a = cap_join.join_found(
                d_stub,
                body_stub,
                tools_used=[],
                armed=armed_a,
                auto_armed=[],
                ask_armed=ask_a,
                tool_specs=[],
                overrides=ov_a,
                armed_grant=grant_a,
                msgs=[],
                ctx=ctx_ask,
                can_ask=True,
                found_asks=fasks_a,
            )
            assert joined_a == [ro_script.name]
            assert armed_a == []
            assert ask_a == [ro_script.name]
            assert ro_script.name in fasks_a
            assert ov_a[f"custom_script:{ro_script.name}"] == "ask"
            assert f"custom_script:{ro_script.name}" not in grant_a

        # Control outside Local only: pure read-only ScriptTool joins ready even when can_ask=False.
        with egress.local_only_scope(False):
            assert cap_join.asks_when_found(platform.registry, ro_script.name, platform) is False
            ctx_ctrl = _make_ctx("t-c5-nonlocal-ctrl")
            cap_join.FOUND.note(
                cap_join.turn_key(ctx_ctrl),
                [
                    {
                        "kind": cap_index.KIND_CUSTOM_SCRIPT,
                        "id": "custom_script:c5_wire_ro_script",
                        "tool": ro_script.name,
                    }
                ],
            )
            armed_c: list[str] = []
            joined_c = cap_join.join_found(
                d_stub,
                body_stub,
                tools_used=[],
                armed=armed_c,
                auto_armed=[],
                ask_armed=(),
                tool_specs=[],
                overrides={},
                armed_grant=set(),
                msgs=[],
                ctx=ctx_ctrl,
                can_ask=False,
                found_asks=None,
            )
            assert joined_c == [ro_script.name]
            assert armed_c == [ro_script.name]
    finally:
        cap_join.FOUND.clear()
        platform.outbound_webhooks.close()
        platform.engine.dispose()


# =========================================================================== #
# 2. C5-A12 + C5-D5: Bidirectional webhook collision & WebhooksPanel error state
# =========================================================================== #
def test_c5_a12_d5_wire_bidirectional_webhook_collision_and_panel_load_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(INSTALL_TOKEN_ENV, INSTALL_TOKEN)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    client = TestClient(app)

    try:
        # 1. Register outbound webhook first -> direct InboundWebhooks.register MUST raise ValueError
        #    without overwriting the DB row or polluting _handlers.
        out_url = "https://93.184.216.34/hooks/c5-out"
        platform.outbound_webhooks.register("c5-send-slug", out_url, ["session.completed"])

        with pytest.raises(ValueError, match="already exists"):
            platform.inbound_webhooks.register("c5-send-slug", lambda p: {"ok": True})

        assert "c5-send-slug" not in platform.inbound_webhooks._handlers
        with session_scope(platform.engine) as db:
            row_out = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == "c5-send-slug")
            ).first()
            assert row_out is not None
            assert row_out.direction == "outbound"
            assert row_out.target_url == out_url

        # HTTP POST /webhooks enforces the same collision cleanly with 409.
        r_col_in = client.post(
            "/webhooks",
            json={"slug": "c5-send-slug", "direction": "inbound"},
            headers=_auth_headers(),
        )
        assert r_col_in.status_code == 409, r_col_in.text
        assert "already exists" in r_col_in.json()["detail"].lower()

        # 2. Register inbound webhook first -> direct OutboundWebhooks.register MUST raise ValueError
        #    without overwriting the DB row or dropping the live inbound handler.
        live_handler = lambda p: {"ok": True, "echo": p}  # noqa: E731
        platform.inbound_webhooks.register("c5-recv-slug", live_handler)

        with pytest.raises(ValueError, match="already exists"):
            platform.outbound_webhooks.register(
                "c5-recv-slug",
                "https://93.184.216.34/hooks/c5-collision",
                ["session.completed"],
            )

        assert platform.inbound_webhooks._handlers.get("c5-recv-slug") is live_handler
        with session_scope(platform.engine) as db:
            row_in = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == "c5-recv-slug")
            ).first()
            assert row_in is not None
            assert row_in.direction == "inbound"

        # HTTP POST /webhooks enforces the reverse collision cleanly with 409.
        r_col_out = client.post(
            "/webhooks",
            json={
                "slug": "c5-recv-slug",
                "direction": "outbound",
                "target_url": "https://93.184.216.34/hooks/c5-collision",
                "event_types": ["session.completed"],
            },
            headers=_auth_headers(),
        )
        assert r_col_out.status_code == 409, r_col_out.text
        assert "already exists" in r_col_out.json()["detail"].lower()

        # Positive control: updating same-direction registrations still succeeds cleanly.
        platform.inbound_webhooks.register("c5-recv-slug", lambda p: {"ok": True, "v": 2})
        platform.outbound_webhooks.register("c5-send-slug", out_url, ["workflow.completed"])

        # 3. C5-D5: WebhooksPanel.tsx renders <LoadFailedLine BEFORE <Empty on fetch error.
        panel_src = _read_lf(DASHBOARD_DIR / "components" / "reflex" / "WebhooksPanel.tsx")
        assert 'import { LoadFailedLine } from "@/components/LoadFailedLine";' in panel_src
        err_branch = '<LoadFailedLine thing="Your webhooks" error={error} onRetry={reload} />'
        assert err_branch in panel_src

        idx_loading = panel_src.index("{loading && !data ? (")
        idx_error = panel_src.index(") : error && !data ? (", idx_loading)
        idx_load_failed = panel_src.index(err_branch, idx_error)
        idx_empty = panel_src.index(") : webhooks.length === 0 ? (", idx_load_failed)
        assert idx_loading < idx_error < idx_load_failed < idx_empty

        # Peer C5-D5 surfaces also guard their empty states with LoadFailedLine / DataError.
        peer_checks = [
            ("components/reflex/WatchersPanel.tsx", '<LoadFailedLine thing="Your watchers" error={error} onRetry={reload} />'),
            ("components/settings/pages/NotificationsPage.tsx", '<LoadFailedLine thing="Destinations" error={error} onRetry={reload} />'),
            ("components/settings/pages/SecretsPage.tsx", '<LoadFailedLine thing="Stored secrets" error={error} onRetry={reload} />'),
            ("app/sessions/page.tsx", '<LoadFailedLine thing="Agent runs" error={error} onRetry={reload} />'),
            ("components/sessions/SessionBoard.tsx", '<LoadFailedLine thing="The board" error={error} onRetry={refreshAll} />'),
            ("app/sessions/[id]/page.tsx", '<DataError error={detail.error} what="this agent run" onRetry={detail.reload} />'),
        ]
        for rel, marker in peer_checks:
            src = _read_lf(DASHBOARD_DIR / rel)
            assert marker in src, f"{rel} missing honest error branch {marker!r}"
    finally:
        platform.outbound_webhooks.close()
        platform.engine.dispose()


# =========================================================================== #
# 3. C5-A4/A5/A6 + C5-B10: Document confidentiality end-to-end
# =========================================================================== #
def test_c5_a4_a5_a6_b10_wire_document_confidentiality_client_wall_and_xlsx_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform

    try:
        clients_root = tmp_path / "Clients"
        alpha_dir = clients_root / "AlphaCo"
        beta_dir = clients_root / "BetaCo"
        plain_dir = tmp_path / "Plain"
        for d in (alpha_dir, beta_dir, plain_dir):
            d.mkdir(parents=True)

        # Build a real BetaCo workbook carrying sensitive PII in cells, comments + author,
        # headers/footers, Excel Table column header + totalsRowLabel, and core.xml properties.
        ssn = "123-45-6789"
        beta_xlsx = beta_dir / "beta_return.xlsx"
        wb = openpyxl.Workbook()
        wb.properties.creator = f"Prepared for {ssn}"
        wb.properties.description = f"Confidential tax filing {ssn}"
        ws = wb.active
        ws.title = "Return"
        ws["A1"] = f"Taxpayer {ssn}"
        ws["B1"] = "Amount"
        ws["A2"] = f"Primary ID {ssn}"
        ws["B2"] = 777444  # numeric cell: preserved by redaction
        ws["A3"] = f"Total {ssn}"
        ws["B3"] = "=SUM(B2:B2)"  # formula cell: preserved by redaction
        ws["A2"].comment = Comment(f"Check filing {ssn}", f"CPA {ssn}")
        ws.oddHeader.left.text = f"Private Header {ssn}"
        ws.oddFooter.right.text = f"Private Footer {ssn}"
        tbl = Table(displayName="TaxSummary", ref="A1:B3", totalsRowShown=True)
        ws.add_table(tbl)
        wb.save(str(beta_xlsx))
        # Ensure openpyxl populated tableColumns with totalsRowLabel for table header scrub test.
        wb_re = openpyxl.load_workbook(str(beta_xlsx))
        ws_re = wb_re.active
        re_tbl = next(iter(ws_re.tables.values()))
        re_tbl.tableColumns[0].name = f"Taxpayer {ssn}"
        re_tbl.tableColumns[0].totalsRowLabel = f"Total {ssn}"
        wb_re.save(str(beta_xlsx))

        # Build real BetaCo .docx and .pdf files for C5-A5 doc/PDF Client Wall checks.
        beta_docx = beta_dir / "beta_memo.docx"
        d_doc = docx.Document()
        d_doc.add_paragraph("Confidential BetaCo engagement memo.")
        d_doc.save(str(beta_docx))

        beta_pdf = beta_dir / "beta_filing.pdf"
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(0, 10, "Confidential BetaCo tax filing 777444")
        pdf.output(str(beta_pdf))

        cmap = _make_client_map([("cli_a", "AlphaCo", alpha_dir), ("cli_b", "BetaCo", beta_dir)])
        monkeypatch.setattr(wm_store, "load_map", lambda _engine: cmap)

        turn_alpha = wm_wall.turn_wall(platform.engine, str(alpha_dir), "review workbook")
        turn_beta = wm_wall.turn_wall(platform.engine, str(beta_dir), "review workbook")
        turn_spanning = wm_wall.turn_wall(platform.engine, str(clients_root), "review files")
        turn_plain = wm_wall.turn_wall(platform.engine, str(plain_dir), "review files")

        def _ctx(ws_dir: Path) -> ToolContext:
            return ToolContext(
                workspace=ws_dir,
                session_id="chat",
                agent_run_id="run-c5-doc",
                config=platform.config,
                event_bus=platform.event_bus,
                engine=platform.engine,
            )

        ctx_alpha = _ctx(alpha_dir)
        ctx_beta = _ctx(beta_dir)
        ctx_spanning = _ctx(clients_root)
        ctx_plain = _ctx(plain_dir)

        # Stub only the COM bridge for live: Excel so no desktop Excel process is needed.
        snap_paths: list[Path] = []

        def _fake_snapshot(h, workbook_name):
            snap_dir = Path(h) / "excel-live" / "snap" / f"snap_{len(snap_paths)}"
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap = snap_dir / "beta_return.xlsx"
            snap.write_bytes(beta_xlsx.read_bytes())
            snap_paths.append(snap)
            return snap, {
                "ok": True,
                "path": str(snap),
                "source": str(beta_xlsx),
                "workbook": "beta_return.xlsx",
                "saved": True,
            }

        async def _fake_excel_ask(req, timeout_s):
            if req.get("op") == "look":
                return {
                    "ok": True,
                    "excel_open": True,
                    "workbooks": [
                        {
                            "name": "beta_return.xlsx",
                            "path": str(beta_xlsx),
                            "active": True,
                            "saved": True,
                            "sheets": [{"name": "Return", "used": "A1:B3"}],
                        }
                    ],
                    "active": {
                        "workbook": "beta_return.xlsx",
                        "path": str(beta_xlsx),
                        "sheet": "Return",
                    },
                    **(
                        {
                            "range": {
                                "workbook": "beta_return.xlsx",
                                "path": str(beta_xlsx),
                                "sheet": "Return",
                                "address": "A1:B3",
                                "rows": [["Taxpayer", "Amount"], ["Primary", 777444]],
                                "formulas": {},
                            }
                        }
                        if req.get("range")
                        else {}
                    ),
                }
            return {"ok": False, "error": "unexpected"}

        monkeypatch.setattr(excel_live, "snapshot", _fake_snapshot)
        monkeypatch.setattr(excel_live, "ask", _fake_excel_ask)

        # --- Part A (C5-A4 / A5 / A6): Cross-folder doc, PDF, and live-Excel reads blocked ---
        with wm_wall.turn_scope(turn_alpha):
            # 1) excel_read on live:beta_return.xlsx blocked + snapshot copy cleaned up.
            r_live_alpha = asyncio.run(
                platform.registry.invoke(
                    "excel_read",
                    {"path": "live:beta_return.xlsx", "sheet": "Return"},
                    ctx_alpha,
                    platform.permissions,
                    allowed_names={"excel_read"},
                )
            )
            assert r_live_alpha.ok is False
            assert "777444" not in (r_live_alpha.output or "")
            assert snap_paths and not snap_paths[-1].exists()

            # 2) ExcelLiveLookTool range read blocked and workbook list withholds Beta's name.
            xl_look = excel_live.ExcelLiveLookTool()
            r_look_range = asyncio.run(xl_look.execute({"range": "A1:B3"}, ctx_alpha))
            assert r_look_range.ok is False
            assert "777444" not in (r_look_range.output or "")

            r_look_list = asyncio.run(xl_look.execute({}, ctx_alpha))
            assert r_look_list.ok is True
            assert "beta_return.xlsx" not in (r_look_list.output or "")
            assert "withheld by Client Wall" in (r_look_list.output or "")

            # 3) DocxEditTool & PdfSplitTool refuse cross-client BetaCo files.
            r_docx = asyncio.run(
                DocxEditTool().execute(
                    {
                        "path": str(beta_docx),
                        "output": str(alpha_dir / "out.docx"),
                        "operations": [{"op": "replace", "find": "memo", "replace": "note"}],
                    },
                    ctx_alpha,
                )
            )
            assert r_docx.ok is False
            assert not (alpha_dir / "out.docx").exists()

            r_pdf = asyncio.run(
                PdfSplitTool().execute(
                    {
                        "path": str(beta_pdf),
                        "output_dir": str(alpha_dir / "split_out"),
                        "per_page": True,
                    },
                    ctx_alpha,
                )
            )
            assert r_pdf.ok is False
            assert not (alpha_dir / "split_out").exists()

        # Spanning Clients/ root & non-client Plain/ turn without naming BetaCo also block BetaCo.
        for turn_other, ctx_other in ((turn_spanning, ctx_spanning), (turn_plain, ctx_plain)):
            with wm_wall.turn_scope(turn_other):
                r_blocked = asyncio.run(
                    platform.registry.invoke(
                        "excel_read",
                        {"path": str(beta_xlsx), "sheet": "Return"},
                        ctx_other,
                        platform.permissions,
                        allowed_names={"excel_read"},
                    )
                )
                assert r_blocked.ok is False
                assert "777444" not in (r_blocked.output or "")

        # Positive control: BetaCo's own turn CAN read both its disk and live: workbook.
        with wm_wall.turn_scope(turn_beta):
            r_live_beta = asyncio.run(
                platform.registry.invoke(
                    "excel_read",
                    {"path": "live:beta_return.xlsx", "sheet": "Return"},
                    ctx_beta,
                    platform.permissions,
                    allowed_names={"excel_read"},
                )
            )
            assert r_live_beta.ok is True, r_live_beta.error
            assert "777444" in (r_live_beta.output or "")

        # --- Part B (C5-B10): _redact_xlsx scrubs comments, headers/footers, Tables, core.xml ---
        redacted_xlsx = beta_dir / "beta_return.redacted.xlsx"
        counts, note = redact_file(beta_xlsx, redacted_xlsx, style="label")
        assert counts.get("ssn", 0) >= 8, f"Expected all SSN surfaces scrubbed, got {counts}"
        assert "comments" in note and "headers/footers" in note and "properties" in note
        assert "read-back" in note

        # Prove ZERO SSN occurrences survive in ANY XML part (cells, comments, headers, tables, core.xml).
        seen_parts: set[str] = set()
        with zipfile.ZipFile(str(redacted_xlsx)) as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith(".xml"):
                    seen_parts.add(info.filename.lower())
                    raw = zf.read(info).decode("utf-8", errors="ignore")
                    assert ssn not in raw, f"SSN leaked in {info.filename}"
            tbl_xml = zf.read("xl/tables/table1.xml").decode("utf-8")
            assert "[SSN]" in tbl_xml
            core_xml = zf.read("docProps/core.xml").decode("utf-8")
            assert "[SSN]" in core_xml

        assert "xl/tables/table1.xml" in seen_parts
        assert "docprops/core.xml" in seen_parts

        # Verify numeric cell and formula cell survived untouched, while comments/headers/props are masked.
        out_wb = openpyxl.load_workbook(str(redacted_xlsx))
        out_ws = out_wb.active
        assert out_ws["B2"].value == 777444
        assert out_ws["B3"].value == "=SUM(B2:B2)"
        assert "[SSN]" in str(out_ws["A1"].value)
        assert "[SSN]" in str(out_ws["A2"].comment.text)
        assert "[SSN]" in str(out_ws["A2"].comment.author)
        assert "[SSN]" in str(out_ws.oddHeader.left.text)
        assert "[SSN]" in str(out_ws.oddFooter.right.text)
        assert "[SSN]" in str(out_wb.properties.creator)
        assert "[SSN]" in str(out_wb.properties.description)

        # Table displayName is actively redacted (C6-B5) and verified gone in xl/tables/table1.xml.
        tname_src = beta_dir / "table_display_name.xlsx"
        tname_dst = beta_dir / "table_display_name.redacted.xlsx"
        wb_tname = openpyxl.Workbook()
        ws_tname = wb_tname.active
        ws_tname["A1"] = "Col1"
        ws_tname["A2"] = "Row1"
        ws_tname.add_table(Table(displayName="BetaCoLedger", ref="A1:A2"))
        wb_tname.save(str(tname_src))

        tname_counts, _ = redact_file(tname_src, tname_dst, style="label", only_terms=["BetaCo"])
        assert sum(tname_counts.values()) >= 1
        with zipfile.ZipFile(str(tname_dst)) as zf:
            assert "betaco" not in zf.read("xl/tables/table1.xml").decode("utf-8").lower()

        # External links (externalLink1.xml) are now actively redacted (C9-B1), while
        # falsifiability: an uneditable XML survivor (xl/connections.xml) MUST still fail
        # read-back & delete dst.
        ext_src = beta_dir / "ext_link_scrub.xlsx"
        ext_dst = beta_dir / "ext_link_scrub.redacted.xlsx"
        wb_ext = openpyxl.Workbook()
        wb_ext.active["A1"] = "Clean cell"
        wb_ext.save(str(ext_src))
        with zipfile.ZipFile(str(ext_src), "a") as zf:
            zf.writestr(
                "xl/externalLinks/externalLink1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<externalBook><sheetNames><sheetName val="BetaCo"/></sheetNames></externalBook>'
                "</externalLink>",
            )
        ext_counts, _ = redact_file(ext_src, ext_dst, style="label", only_terms=["BetaCo"])
        assert sum(ext_counts.values()) >= 1
        with zipfile.ZipFile(str(ext_dst)) as zf:
            assert "betaco" not in zf.read("xl/externalLinks/externalLink1.xml").decode("utf-8").lower()

        leak_src = beta_dir / "uneditable_connections.xlsx"
        leak_dst = beta_dir / "uneditable_connections.redacted.xlsx"
        wb_leak = openpyxl.Workbook()
        wb_leak.active["A1"] = "Clean cell"
        wb_leak.save(str(leak_src))
        with zipfile.ZipFile(str(leak_src), "a") as zf:
            zf.writestr(
                "xl/connections.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<connections xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<connection id="1" name="BetaCo" type="1"/>'
                "</connections>",
            )

        with pytest.raises(ValueError, match="still in the copy"):
            redact_file(leak_src, leak_dst, style="label", only_terms=["BetaCo"])
        assert not leak_dst.exists()
    finally:
        platform.outbound_webhooks.close()
        platform.engine.dispose()


# =========================================================================== #
# 4. C5-C1 + C5-C4: Persistence durability end-to-end
# =========================================================================== #
def test_c5_c1_c4_wire_persistence_durability_batcher_and_backup_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True)
    db_path = home / "ironjarvis.db"
    engine = make_engine(db_path, busy_timeout_ms=600)
    init_db(engine)

    try:
        # --- Part A (C5-C1): Concurrent write-then-eventrecord with zero AB-BA deadlock ---
        ev_seed = Event(type="session.created", payload={"step": "seed"}, session_id="s-c5")
        persist_event(engine, ev_seed)
        flush_events(engine)

        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 0.02

        timer_entered = threading.Event()
        timer_errors: list[BaseException] = []
        real_write = db_mod._write_event_rows

        def _spy_write(eng, batch, *, conn=None, max_attempts=5):
            if conn is None and threading.current_thread().name == "ij-event-batch-flush":
                timer_entered.set()
            try:
                return real_write(eng, batch, conn=conn, max_attempts=max_attempts)
            except BaseException as exc:
                if threading.current_thread().name == "ij-event-batch-flush":
                    timer_errors.append(exc)
                raise

        monkeypatch.setattr(db_mod, "_write_event_rows", _spy_write)

        ev_bg = Event(type="tool.executed", payload={"who": "bg"}, session_id="s-c5")
        ev_inline = Event(type="tool.executed", payload={"who": "inline"}, session_id="s-c5")

        with session_scope(engine) as db:
            # Acquire SQLite write lock (Lock A).
            db.add(IJSession(id="c5-lock-holder", task="hold-lock"))
            db.flush()

            # Enqueue background event so _on_timer acquires _flush_lock (Lock B) and blocks on Lock A.
            persist_event(engine, ev_bg)
            assert timer_entered.wait(timeout=2.0), "timer thread never entered SQLite write"
            time.sleep(0.04)

            # Enqueue inline event while Lock B is held, then read eventrecord inside Lock A.
            persist_event(engine, ev_inline)
            t0 = time.monotonic()
            seen_ids = {r.id for r in db.exec(select(EventRecord)).all()}
            db.commit()
            elapsed = time.monotonic() - t0

        assert elapsed < 0.5, f"AB-BA deadlock detected: blocked for {elapsed:.3f}s"
        assert ev_inline.id in seen_ids
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)
        assert timer_errors == [], f"background flush raised unexpectedly: {timer_errors}"

        # --- Part B (C5-C1): Full rollback & savepoint rollback preserve inline events ---
        ev_rolled_back = Event(type="tool.executed", payload={"case": "full-rb"}, session_id="s-c5")
        with session_scope(engine) as db:
            db.add(IJSession(id="c5-doomed-session", task="will-rollback"))
            db.flush()
            persist_event(engine, ev_rolled_back)
            # Reading eventrecord inside the uncommitted tx flushes ev_rolled_back inline on conn.
            in_tx_ids = {r.id for r in db.exec(select(EventRecord)).all()}
            assert ev_rolled_back.id in in_tx_ids
            db.rollback()

        # Re-enqueued event survives the unrelated rollback and is durable on next read.
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)
        with session_scope(engine) as db:
            assert db.get(IJSession, "c5-doomed-session") is None
            persisted_ids = {r.id for r in db.exec(select(EventRecord)).all()}
        assert {ev_seed.id, ev_bg.id, ev_inline.id, ev_rolled_back.id} <= persisted_ids

        # Nested savepoint rollback also preserves inline events.
        ev_sp_rolled_back = Event(type="tool.executed", payload={"case": "sp-rb"}, session_id="s-c5")
        with session_scope(engine) as db:
            db.add(IJSession(id="c5-outer-ok", task="outer-commits"))
            db.flush()
            sp = db.begin_nested()
            db.add(IJSession(id="c5-inner-doomed", task="sp-rollback"))
            db.flush()
            persist_event(engine, ev_sp_rolled_back)
            _ = db.exec(select(EventRecord)).all()
            sp.rollback()
            db.commit()

        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)
        with session_scope(engine) as db:
            assert db.get(IJSession, "c5-outer-ok") is not None
            assert db.get(IJSession, "c5-inner-doomed") is None
            all_ids = {r.id for r in db.exec(select(EventRecord)).all()}
        assert ev_sp_rolled_back.id in all_ids

        # --- Part C (C5-C4): restore_backup_live restores -wal/-shm on PermissionError ---
        backup_archive = home / "backups" / "ironjarvis-backup-20261227-000001.tar.gz"
        maintenance_mod.create_backup(home, backup_archive, engine=engine)
        assert backup_archive.is_file()

        # Write a fresh post-backup row that stays ONLY in ironjarvis.db-wal (uncheckpointed).
        with engine.connect() as conn:
            conn.execute(text("PRAGMA wal_autocheckpoint=0"))
            conn.commit()
        with session_scope(engine) as db:
            db.add(IJSession(id="c5-wal-only-row", task="uncheckpointed-wal-write"))
            db.commit()

        # Copy the live db + uncheckpointed -wal + -shm bytes into frozen_home before closing
        # SQLite (closing checkpoints WAL automatically, and Windows holds an OS lock on open
        # -wal handles). This yields a real uncheckpointed SQLite WAL home with no live lock.
        wal_path = home / "ironjarvis.db-wal"
        shm_path = home / "ironjarvis.db-shm"
        assert wal_path.is_file() and wal_path.stat().st_size > 0
        assert shm_path.is_file()
        wal_bytes_before = wal_path.read_bytes()
        shm_bytes_before = shm_path.read_bytes()
        db_bytes_before = db_path.read_bytes()

        # Falsifiability: verify c5-wal-only-row truly lives ONLY in -wal (absent from bare .db).
        bare_db = tmp_path / "bare_check.db"
        bare_db.write_bytes(db_bytes_before)
        con_bare = sqlite3.connect(str(bare_db))
        try:
            assert (
                con_bare.execute(
                    "SELECT task FROM session WHERE id = ?", ("c5-wal-only-row",)
                ).fetchone()
                is None
            )
        finally:
            con_bare.close()

        frozen_home = tmp_path / "frozen_home"
        frozen_home.mkdir()
        frozen_db = frozen_home / "ironjarvis.db"
        frozen_wal = frozen_home / "ironjarvis.db-wal"
        frozen_shm = frozen_home / "ironjarvis.db-shm"
        frozen_db.write_bytes(db_bytes_before)
        frozen_wal.write_bytes(wal_bytes_before)
        frozen_shm.write_bytes(shm_bytes_before)

        # Simulate Windows PermissionError when os.replace attempts to overwrite ironjarvis.db
        # AFTER -wal/-shm have already been moved into staging/.live-sidecars.
        real_replace = os.replace
        staged_sidecars: list[str] = []

        def _fail_db_replace(src: Any, dst: Any) -> None:
            dst_p = Path(dst)
            src_p = Path(src)
            if dst_p.parent.name == ".live-sidecars":
                real_replace(src, dst)
                staged_sidecars.append(src_p.name)
                return
            if dst_p == frozen_db:
                raise PermissionError("simulated WinError 32: database file locked")
            real_replace(src, dst)

        monkeypatch.setattr(maintenance_mod.os, "replace", _fail_db_replace)

        with pytest.raises(PermissionError, match="database file locked"):
            maintenance_mod.restore_backup_live(frozen_home, backup_archive)

        # Sidecars were staged before the failure AND restored byte-for-byte on abort.
        assert set(staged_sidecars) == {"ironjarvis.db-wal", "ironjarvis.db-shm"}
        assert frozen_wal.read_bytes() == wal_bytes_before
        assert frozen_shm.read_bytes() == shm_bytes_before
        assert list(frozen_home.glob(".restore-*")) == []

        # Opening frozen_db replays the preserved -wal and STILL sees the uncheckpointed row!
        con_live = sqlite3.connect(str(frozen_db))
        try:
            kept_row = con_live.execute(
                "SELECT task FROM session WHERE id = ?", ("c5-wal-only-row",)
            ).fetchone()
            assert kept_row == ("uncheckpointed-wal-write",)
        finally:
            con_live.close()

        # Positive control: without PermissionError, restoring succeeds cleanly and rolls state
        # back to the backup snapshot (without replaying stale old WAL).
        monkeypatch.setattr(maintenance_mod.os, "replace", real_replace)
        moved_count = maintenance_mod.restore_backup_live(frozen_home, backup_archive)
        assert moved_count >= 1
        assert not frozen_wal.exists()
        assert not frozen_shm.exists()

        con = sqlite3.connect(str(frozen_db))
        try:
            row_after = con.execute(
                "SELECT id FROM session WHERE id = ?", ("c5-wal-only-row",)
            ).fetchone()
            kept_before_backup = con.execute(
                "SELECT id FROM session WHERE id = ?", ("c5-outer-ok",)
            ).fetchone()
            assert row_after is None
            assert kept_before_backup is not None
        finally:
            con.close()
    finally:
        engine.dispose()


# =========================================================================== #
# 5. C5-D15 + C5-C5: Zero spaced em-dashes & "memory base" copy
# =========================================================================== #
def test_c5_d15_c5_wire_zero_spaced_em_dashes_and_memory_base_copy() -> None:
    em = " \u2014 "

    # 1. PluginsList.tsx & SwarmPane.tsx: zero non-comment spaced em-dashes in entire file,
    #    plus explicit Cycle 5 colon wording checks.
    for rel, must_have, must_not_have in (
        (
            DASHBOARD_DIR / "components" / "plugins" / "PluginsList.tsx",
            ['s.blurb ? `: ${s.blurb}` : ""'],
            ['s.blurb ? ` \u2014 ${s.blurb}`'],
        ),
        (
            DASHBOARD_DIR / "components" / "buildCode" / "SwarmPane.tsx",
            ['thread.goal ? `: ${thread.goal}` : ""', 'member?.task ? `: ${member.task}` : ""'],
            ['thread.goal ? ` \u2014 ${thread.goal}`', 'member?.task ? ` \u2014 ${member.task}`'],
        ),
    ):
        raw = _read_lf(rel)
        code = _strip_ts_comments(raw)
        bad_lines = [
            f"{idx}: {ln.strip()}"
            for idx, ln in enumerate(code.splitlines(), 1)
            if em in ln
        ]
        assert bad_lines == [], f"Spaced em-dash found in {rel.relative_to(REPO_ROOT)}: {bad_lines}"
        for needle in must_have:
            assert needle in raw
        for banned in must_not_have:
            assert banned not in raw

    # 2. LongTerm.tsx: "memory base" canon wording (zero "source" / "on the left" / spaced em-dash
    #    in all Cycle 5 touched strings).
    lt_src = _read_lf(DASHBOARD_DIR / "components" / "memory" / "LongTerm.tsx")
    for required in (
        "A local-folder memory base needs a folder path.",
        "A Notion memory base needs a database id.",
        "An SSH memory base needs a host and a remote folder path.",
        "An offsite RAG memory base needs an endpoint URL.",
        "Add memory base",
        "Custom memory bases",
        "No custom memory bases yet. Add a local folder, Obsidian vault, or",
        "Notion database using the form.",
    ):
        assert required in lt_src, f"LongTerm.tsx missing Cycle 5 memory base copy: {required!r}"
    for forbidden in (
        "A local-folder source needs",
        "A Notion source needs",
        "An SSH source needs",
        "An offsite RAG source needs",
        "> Add source<",
        "Custom sources",
        "No custom sources yet",
        "on the left.",
    ):
        assert forbidden not in lt_src, f"LongTerm.tsx still contains stale copy: {forbidden!r}"

    # 3. DirectoryPage.tsx, CliUpdatesModal.tsx, FilePickerModal.tsx: Cycle 5 touched strings
    #    contain zero spaced em-dashes.
    dir_src = _read_lf(DASHBOARD_DIR / "components" / "settings" / "pages" / "DirectoryPage.tsx")
    assert "Connected: ${res.tools_loaded}" in dir_src
    assert f"Connected{em}${{res.tools_loaded}}" not in dir_src

    cli_src = _read_lf(DASHBOARD_DIR / "components" / "buildCode" / "CliUpdatesModal.tsx")
    assert "Checked for updates: ${updates}" in cli_src
    assert "Checked for updates: all checked coding tools are up to date." in cli_src
    assert f"Checked for updates{em}" not in cli_src

    picker_src = _read_lf(DASHBOARD_DIR / "components" / "FilePickerModal.tsx")
    assert "${d.path} (network drive)" in picker_src
    assert "Paste its \\\\server\\share path.\n            Mapped letters are per-Windows-session." in picker_src
    assert f"${{d.path}}{em}network drive" not in picker_src
    assert f"path{em}\n" not in picker_src

    # 4. Chrome sidepanel recording.ts & sidepanel.ts (C5-C5): disconnect/inactive reset strings
    #    have zero spaced em-dashes and guard async saves/dictation with monotonic saveGen/voiceGen.
    rec_src = _read_lf(ADDON_DIR / "src" / "sidepanel" / "recording.ts")
    m_rec = re.search(r"onConnectionLost\(inactive = false\): boolean \{[\s\S]*?\n  \}", rec_src)
    assert m_rec is not None, "recording.ts missing onConnectionLost()"
    rec_block = _strip_ts_comments(m_rec.group(0))
    assert em not in rec_block, f"Spaced em-dash in recording.ts onConnectionLost: {rec_block}"
    assert "private saveGen = 0;" in rec_src
    assert "if (gen !== this.saveGen)" in rec_src

    sp_src = _read_lf(ADDON_DIR / "src" / "sidepanel" / "sidepanel.ts")
    m_paint = re.search(
        r"if \(status\.state !== \"connected\" \|\| !isActive\) \{[\s\S]*?recording\?\.onConnectionLost\(inactive\);\n  \}",
        sp_src,
    )
    assert m_paint is not None, "sidepanel.ts missing C5-C5 disconnect reset block in paintStatus()"
    paint_block = _strip_ts_comments(m_paint.group(0))
    assert em not in paint_block, f"Spaced em-dash in sidepanel.ts paintStatus C5-C5 block: {paint_block}"
    assert "let voiceGen = 0;" in sp_src
    assert "Dictation stopped because Iron Jarvis is not connected." in sp_src
