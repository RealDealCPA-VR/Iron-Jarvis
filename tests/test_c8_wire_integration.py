"""Stage 2 cross-track wire integration tests (`feat/c8-v1814`).

Verifies all Cycle 8 cross-track hardening contracts end-to-end across merged
Track 8A (`feat/c8-ext`, C8-A1..A13), Track 8B (`feat/c8-models`, C8-B1..B14),
Track 8C (`feat/c8-devices`, C8-C1..C11), and Track 8D (`feat/c8-ux`, C8-D1..D14):

1. Cross-track Local-only, Media, Skills, Memory, Routing & Webhooks
   (`C8-A1`, `C8-A3`, `C8-A5`, `C8-A6`, `C8-A12`, `C8-B1`, `C8-B2`,
   `C8-B7`, `C8-B8..B10`, `C8-B13`, `C8-B14`):
   - `ToolRegistry.invoke` blocking `INTERNET_TOOLS` under Local-only (both
     `ctx.local_only=True` and `egress.local_only_scope(True)`) while recording
     denied ledger rows and still permitting normal non-Local-only runs.
   - `GenerateMediaTool.spend_check()` performing zero outbound HTTPS under
     Local-only (and carrying the public-CDN upload warning for `reference_paths`).
   - `local_upload_problem()` blocking UNC/network paths purely by text,
     non-media files, symlink targets to non-media files, protected keys, and
     Client Wall / `readable_folders` refusals while allowing genuine readable
     media files.
   - `PixioProvider()._public_http() is None` in production and `fetch_public()`
     normalizing default transports to `None` to enforce streaming + fail-closed
     DNS SSRF checks (`C8-B8`), plus `validate_calendar_url` blocking legacy
     `inet_aton` IPv4 forms (`C8-B9`).
   - `ext:*` MCP Local-only skill refusal (`C8-A3`), `told_lessons` Local-only
     filtering (`C8-A5`), `history_search` Local-only filtering & overscan
     (`C8-A6`), and `export_bundle` refusing `local_only: true` and
     client-restricted skills (`C8-A12`).
   - `ModelRouter` `need_vision` failover skipping text-only models in BOTH
     `complete()` and `stream()` (`C8-B7`), and `pin=True` with `provider=None`
     honoring the resolved default provider in BOTH `complete()` and `stream()`
     (`C8-B14`).
   - `assert_safe_webhook_url` DNS fail-closed on `socket.gaierror` and
     `InboundWebhooks.dispatch` refusing `enabled=False` rows (`C8-B13`).

2. Cross-track Client Wall, Code Lab, LTM, Live Chat Taint & Redaction
   (`C8-A2`, `C8-A4`, `C8-A7`, `C8-A8`, `C8-A9`, `C8-B3..B6`, `C8-B12`):
   - `CodeArtifactStore.save()` atomic secret-masked save + cross-client folder
     isolation on shared `session_id="chat"` (`C8-A2`).
   - `projects/knowledge.ground()` Client Wall withholding client-owned projects
     in general no-folder and cross-client turns (`C8-A7`).
   - `LongTermMemory.append()` defense-in-depth masking secret-shaped title &
     content before any connector (including custom non-Markdown connectors)
     persists a note (`C8-A9`).
   - Live chat `web_fetch` flagged-injection taint across BOTH POST
     (`run_chat_turn`) and SSE (`stream_chat_turn`) lanes (`C8-A8`).
   - `.xlsx` DataValidation (`formula1`, `prompt`, `error`) redaction while
     preserving numeric formulas + `_check_xlsx_output` (`C8-B5`), and PDF XMP
     XML-entity (`&amp;`, `&apos;`) + `/Outlines` bookmark tree scan/redaction
     (`C8-B4`, `C8-B12`).

3. Cross-track Phone Posture, Detections, FS Policy, Secrets, Logging,
   Desktop, Browser Protocol, Dashboard & Chrome Add-on Hygiene
   (`C8-C1..C11`, `C8-D1..D14`):
   - `phone_setting_refusal()` blocking PC-only posture mutations under
     `as_phone(...)` while allowing safe narrowing (`C8-C1`).
   - `_find_data_sink_heredoc()` & `_has_unsafe_heredoc_tail()` failing closed
     on nested command substitution, ANSI-C `$'...'` quotes, unquoted
     delimiters, output process substitution, and trailing backslash line
     continuations while preserving genuine quoted data-sink heredocs (`C8-C2`).
   - `fs_policy.allowlist_roots()` failing closed to `[NOTHING_READABLE]` when
     `IRONJARVIS_FS_ALLOWLIST` resolves to zero usable roots (`C8-C6`).
   - `SecretsManager.rotate_key()` re-encrypting under a fresh key and removing
     `.secrets.key.bak` / `.secrets.key.new` (`C8-C7`).
   - `QueryCredentialRedactionFilter` scrubbing `api_key=`, `api-key=`,
     case-insensitive `/OAUTH/` params, and non-`str` args while preserving
     numeric `%d`/`%f` args (`C8-C10`).
   - `desktop/main.js` & `desktop/preload.js` syntax (`node --check`), zero
     `--ij-token` renderer argv, sender-checked `ij:get-token` IPC
     (`getTokenForSender`), and `did-finish-load` `isDashboardUrl` +
     `tokenEnsured` latch guard (`C8-C3`, `C8-C11`).
   - `browser/protocol.py` refusing `javascript:`, `data:`, and `vbscript:`
     across mixed case and WHATWG whitespace (`C8-C9`).
   - `dashboard/lib/api.ts` untouched, `dashboard/lib/useChatStream.ts` export
     surface untouched, and Chrome add-on git hygiene (`extensions/chrome/.gitignore`
     & `git ls-files`, valid in both `release.yml` mode with `node_modules`
     present and clean mode without it).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pikepdf
import pytest
from openpyxl.worksheet.datavalidation import DataValidation
from sqlmodel import select

from iron_jarvis.browser.errors import BrowserError, BrowserErrorCode
from iron_jarvis.browser.protocol import create_tab_params, unsupported_page_scheme
from iron_jarvis.codelab.store import CodeArtifactStore
from iron_jarvis.core import fs_policy
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import (
    init_db,
    make_engine,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.logging import QueryCredentialRedactionFilter, REDACTED_QUERY_VALUE
from iron_jarvis.core.models import (
    ChatThreadRecord,
    Project,
    ProjectKnowledge,
    ToolInvocation,
)
from iron_jarvis.detections.rules import _find_data_sink_heredoc, _has_unsafe_heredoc_tail
from iron_jarvis.documents import pdf_redact
from iron_jarvis.documents.redact import _check_xlsx_output, redact_file, scan_document
from iron_jarvis.kits.bundle import export_bundle
from iron_jarvis.learning.engine import LearningEngine
from iron_jarvis.learning.preferences import told_lessons
from iron_jarvis.ltm.base import LTMConnector
from iron_jarvis.ltm.manager import LongTermMemory
from iron_jarvis.media import pixio_http
from iron_jarvis.media.base import MediaError, fetch_public
from iron_jarvis.media.pixio import PixioProvider
from iron_jarvis.media.registry import MediaRegistry
from iron_jarvis.phone.context import as_phone
from iron_jarvis.projects.knowledge import ground as ground_project_knowledge
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ToolCall,
)
from iron_jarvis.providers.router import ModelRouter
from iron_jarvis.search.index import SearchIndex
from iron_jarvis.search.tools import HistorySearchTool
from iron_jarvis.secrets.manager import SecretsManager
from iron_jarvis.settings import schema as settings_schema
from iron_jarvis.settings.writer import phone_setting_refusal
from iron_jarvis.skills.framework import SkillRegistry
from iron_jarvis.skills.tools import SkillLoadTool, SkillSearchTool
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from iron_jarvis.tools.media_tool import GenerateMediaTool
from iron_jarvis.tools.permissions import PermissionEngine
from iron_jarvis.tools.registry import ToolRegistry
from iron_jarvis.triggers.calendar import validate_calendar_url
from iron_jarvis.webhooks.inbound import InboundWebhooks
from iron_jarvis.webhooks.models import WebhookRecord
from iron_jarvis.webhooks.validate import assert_safe_webhook_url
from iron_jarvis.workmap import keys as wm_keys
from iron_jarvis.workmap.clients import (
    ClientRoot,
    names as client_names,
    store as client_store,
    wall as wm_wall,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
MAIN_JS = DESKTOP_DIR / "main.js"
PRELOAD_JS = DESKTOP_DIR / "preload.js"

# Inert test sentinels (never shaped like real credentials).
_SENTINEL_PIXIO = "sentinel-c8wire-pixio-not-real"
_SENTINEL_QUERY = "sentinel-c8wire-query-not-real"
_SENTINEL_TOKEN = "sentinel-c8wire-desktop-token-not-real"

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _fake_secret_token() -> str:
    # Built from pieces at runtime so zero secret-shaped literals exist in source.
    return "ghp" + "_" + ("A" * 36)


def _fkey(folder: str | Path) -> str:
    return wm_keys.folder_key(wm_keys.home_folder(str(folder)))


def _make_client_map(clients: list[tuple[str, str, Path]]) -> client_store.ClientMap:
    roots = tuple(
        ClientRoot(cid, cname, _fkey(folder), str(folder))
        for cid, cname, folder in clients
    )
    return client_store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=(),
        names={
            cid: (cname, client_names.signature(cname), ())
            for cid, cname, _folder in clients
        },
        waiting_names={},
    )


def _lift_js_function(src: str, start_marker: str) -> str:
    start = src.index(start_marker)
    end = src.index("\n}\n", start) + 3
    return src[start:end]


def _run_node(script: str, tmp_path: Path, stem: str) -> dict[str, Any]:
    path = tmp_path / f"{stem}.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


class _DummyInternetTool(Tool):
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, tool_name: str) -> None:
        self.name = tool_name
        self.description = f"Dummy {tool_name} for C8 wire test"
        self.input_schema = {"type": "object", "properties": {}}
        self.calls: list[dict[str, Any]] = []

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(args))
        return ToolResult(ok=True, output=f"ran:{self.name}")


class _SpyLTMConnector(LTMConnector):
    name = "custom_external"

    def __init__(self) -> None:
        self.appended: list[tuple[str, str]] = []

    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        return []

    def append(self, title: str, content: str) -> str:
        self.appended.append((title, content))
        return f"custom://{len(self.appended)}"


async def _noop_sleep(_seconds: float) -> None:
    return None


class _StubRouterAdapter(LLMAdapter):
    def __init__(
        self,
        provider: str,
        model: str,
        *,
        vision: bool = False,
        fail: Exception | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self._vision = vision
        self._fail = fail
        self.complete_calls = 0
        self.stream_calls = 0

    def capabilities(self) -> dict[str, Any]:
        return {"tool_use": True, "vision": self._vision}

    async def complete(
        self, *, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        self.complete_calls += 1
        if self._fail is not None:
            raise self._fail
        return LLMResponse(text=f"answered-by-{self.provider}", finish_reason="stop")

    async def stream(
        self, *, system: str, messages: list[LLMMessage], tools: list[dict[str, Any]], **kwargs: Any
    ):
        self.stream_calls += 1
        if self._fail is not None:
            raise self._fail
        yield {"type": "delta", "text": f"streamed-by-{self.provider}"}
        yield {
            "type": "final",
            "response": LLMResponse(text=f"streamed-by-{self.provider}", finish_reason="stop"),
        }


class _StubRouterManager:
    def __init__(self, adapters: dict[str, _StubRouterAdapter]) -> None:
        self._adapters = adapters

    def available(self, name: str) -> bool:
        return name in self._adapters

    def get(self, name: str, model: str | None = None) -> _StubRouterAdapter:
        return self._adapters[name]

    def has_available_api_provider(self) -> bool:
        return True

    def runtime_provider_names(self) -> list[str]:
        return list(self._adapters.keys())


def _make_pdf_with_xmp_and_outlines(
    dest: Path, *, page_text: str, xmp_xml: bytes, outline_title: str, child_title: str
) -> None:
    """Create a real multi-object PDF with visible page text, XMP /Metadata, and /Outlines."""
    from fpdf import FPDF

    raw_pdf = dest.with_suffix(".raw.pdf")
    doc = FPDF()
    doc.add_page()
    doc.set_font("Helvetica", size=12)
    doc.cell(0, 10, page_text)
    doc.output(str(raw_pdf))

    with pikepdf.open(raw_pdf) as pdf:
        xmp_stream = pdf.make_stream(xmp_xml)
        xmp_stream["/Type"] = pikepdf.Name("/Metadata")
        xmp_stream["/Subtype"] = pikepdf.Name("/XML")
        pdf.Root["/Metadata"] = xmp_stream

        child_item = pdf.make_indirect(
            pikepdf.Dictionary(
                {
                    "/Title": pikepdf.String(child_title),
                    "/Dest": pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/Fit")]),
                }
            )
        )
        top_item = pdf.make_indirect(
            pikepdf.Dictionary(
                {
                    "/Title": pikepdf.String(outline_title),
                    "/First": child_item,
                    "/Last": child_item,
                    "/Count": 1,
                    "/Dest": pikepdf.Array([pdf.pages[0].obj, pikepdf.Name("/Fit")]),
                }
            )
        )
        child_item["/Parent"] = top_item
        outlines = pdf.make_indirect(
            pikepdf.Dictionary(
                {
                    "/Type": pikepdf.Name("/Outlines"),
                    "/First": top_item,
                    "/Last": top_item,
                    "/Count": 2,
                }
            )
        )
        top_item["/Parent"] = outlines
        pdf.Root["/Outlines"] = outlines
        pdf.save(dest)
    raw_pdf.unlink(missing_ok=True)


# =========================================================================== #
# 1. Cross-track Local-only, Media, Skills, Memory, Routing & Webhooks
# =========================================================================== #


@pytest.mark.asyncio
async def test_c8_wire_local_only_media_agents_skills_routing_webhooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ij_home_wire1"
    home.mkdir(parents=True)
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))

    engine = make_engine(home / "wire1.db")
    init_db(engine)
    cfg = Config(home=home, project_root=tmp_path)

    try:
        # --- Part A (C8-A1): ToolRegistry.invoke blocks INTERNET_TOOLS under Local-only ---
        reg = ToolRegistry()
        dummies: dict[str, _DummyInternetTool] = {}
        for tname in ("web_search", "web_fetch", "delegate_remote", "pixio_generate"):
            t = _DummyInternetTool(tname)
            reg.register(t)
            dummies[tname] = t
        perms = PermissionEngine({k: "allow" for k in dummies})

        # (a1) Blocked when ctx.local_only=True
        bus = EventBus()
        ctx_lo = ToolContext(
            workspace=tmp_path,
            session_id="wire-lo-ctx",
            agent_run_id="run-wire-lo",
            config=cfg,
            event_bus=bus,
            engine=engine,
        )
        setattr(ctx_lo, "local_only", True)
        for tname, t in dummies.items():
            res = await reg.invoke(tname, {}, ctx_lo, perms)
            assert res.ok is False, f"{tname} should be blocked when ctx.local_only=True"
            assert "local only" in (res.error or "").lower()
            assert t.calls == []

        # (a2) Blocked when egress.local_only_scope(True) is active even with ctx.local_only=False
        ctx_plain = ToolContext(
            workspace=tmp_path,
            session_id="wire-lo-scope",
            agent_run_id="run-wire-plain",
            config=cfg,
            event_bus=bus,
            engine=engine,
        )
        with egress.local_only_scope(True):
            res_scope = await reg.invoke("web_fetch", {}, ctx_plain, perms)
        assert res_scope.ok is False
        assert "local only" in (res_scope.error or "").lower()
        assert dummies["web_fetch"].calls == []

        # Ledger recorded the denied invocations
        with session_scope(engine) as db:
            denied_rows = list(
                db.exec(
                    select(ToolInvocation).where(ToolInvocation.session_id == "wire-lo-ctx")
                )
            )
        assert len(denied_rows) == len(dummies)
        assert all(not r.ok for r in denied_rows)

        # (a3) Outside Local-only, the same registry permits the tool
        with egress.local_only_scope(False):
            res_ok = await reg.invoke("web_search", {}, ctx_plain, perms)
        assert res_ok.ok is True
        assert res_ok.output == "ran:web_search"
        assert len(dummies["web_search"].calls) == 1

        # --- Part B (C8-B1, C8-B2, C8-B8, C8-B9): Media Local-only, upload gate & SSRF ---
        network_hits: list[tuple[str, str]] = []

        def _forbid_http(method: str, url: str, headers: dict, body: Any) -> Any:
            network_hits.append((method, url))
            raise AssertionError(f"Outbound HTTP must not fire under Local-only: {method} {url}")

        pixio_no_net = PixioProvider(
            key_resolver=lambda: _SENTINEL_PIXIO,
            http=_forbid_http,
        )
        media_reg = MediaRegistry([pixio_no_net])
        media_plat = SimpleNamespace(media=media_reg, config=cfg, media_jobs=None, artifacts=None)
        media_tool = GenerateMediaTool(media_plat)

        with egress.local_only_scope(True):
            sc_plain = await media_tool.spend_check(
                {"kind": "image", "prompt": "quiet cedar cabin"}, ctx_lo
            )
            sc_refs = await media_tool.spend_check(
                {
                    "kind": "image",
                    "prompt": "edit logo",
                    "reference_paths": [str(tmp_path / "logo.png")],
                },
                ctx_lo,
            )
        assert network_hits == []
        assert sc_plain is not None and sc_plain.ask is True
        assert "pixio" in sc_plain.words.lower()
        assert sc_refs is not None and sc_refs.ask is True
        assert "public cdn" in sc_refs.words.lower()

        # C8-B2: local_upload_problem blocks UNC/network, non-media, symlink->non-media, Client Wall
        for unc in (
            r"\\fileserver\share\vault.key",
            r"\\fileserver\share\tax_return.pdf",
            r"\\fileserver\share\.env",
        ):
            prob_state = pixio_http.local_upload_problem(unc, state=True)
            prob_nostate = pixio_http.local_upload_problem(unc, state=False)
            assert prob_state != "", f"UNC path must be blocked (state=True): {unc}"
            assert prob_nostate != "", f"UNC path must be blocked (state=False): {unc}"

        allowed_dir = tmp_path / "media_ok"
        blocked_dir = tmp_path / "client_secret_dir"
        allowed_dir.mkdir()
        blocked_dir.mkdir()
        good_png = allowed_dir / "sample.png"
        good_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        tax_pdf = allowed_dir / "tax_return.pdf"
        tax_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        walled_png = blocked_dir / "client_photo.png"
        walled_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

        assert "not a media file" in pixio_http.local_upload_problem(tax_pdf).lower()

        # Symlink target check (`innocent.png -> tax_return.pdf`) when OS allows symlinks
        sym_png = allowed_dir / "innocent.png"
        try:
            os.symlink(tax_pdf, sym_png)
        except OSError:
            sym_png = None
        if sym_png is not None:
            sym_prob = pixio_http.local_upload_problem(sym_png, engine=engine)
            assert sym_prob != "" and "not a media file" in sym_prob.lower()

        # Confine readable_folders so blocked_dir is refused by fs_read_ok / Client Wall
        with monkeypatch.context() as m:
            cfg_scoped = Config(home=home, project_root=tmp_path, readable_folders=[str(allowed_dir)])
            fs_policy.use_config(cfg_scoped)
            try:
                assert pixio_http.local_upload_problem(good_png, engine=engine) == ""
                walled_prob = pixio_http.local_upload_problem(walled_png, engine=engine)
                assert walled_prob.startswith("blocked:")
            finally:
                fs_policy.use_config(None)

        # C8-B8: production PixioProvider()._public_http() is None -> streaming + DNS SSRF path
        prod_pixio = PixioProvider(key_resolver=lambda: _SENTINEL_PIXIO)
        assert prod_pixio._public_http() is None
        assert pixio_no_net._public_http() is _forbid_http

        with monkeypatch.context() as m:
            m.setattr(
                socket,
                "getaddrinfo",
                lambda host, port, *a, **kw: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
                ],
            )
            with pytest.raises(MediaError):
                fetch_public(
                    "https://cdn.public-example.test/out.png",
                    http=pixio_http.default_http,
                )

        # C8-B9: calendar URL validator blocks legacy inet_aton forms at registration time
        for bad_cal in (
            "https://127.1/cal.ics",
            "https://0x7f.0.0.1/cal.ics",
            "https://0177.0.0.1/cal.ics",
            "https://169.254.43518/cal.ics",
        ):
            with pytest.raises(ValueError):
                validate_calendar_url(bad_cal, resolve_dns=False)

        # --- Part C (C8-A3, C8-A5, C8-A6, C8-A12): Skills, Lessons, History & Bundle ---
        # (c1) C8-A3: ext:* MCP Local-only skill block even inside local_only_scope(True)
        wire_skills_dir = tmp_path / "wire_skills"
        (wire_skills_dir / "private-tax-playbook").mkdir(parents=True)
        (wire_skills_dir / "private-tax-playbook" / "SKILL.md").write_text(
            "---\nname: private-tax-playbook\n"
            "description: Private local-only workflow for tax preparation\n"
            "local_only: true\n---\nInternal confidential steps only for this PC.\n",
            encoding="utf-8",
        )
        (wire_skills_dir / "public-markdown-tips").mkdir(parents=True)
        (wire_skills_dir / "public-markdown-tips" / "SKILL.md").write_text(
            "---\nname: public-markdown-tips\n"
            "description: General markdown formatting workflow for tax tables\n"
            "---\nUse standard pipe tables.\n",
            encoding="utf-8",
        )
        skill_reg = SkillRegistry().discover(wire_skills_dir)
        skill_search = SkillSearchTool(skill_reg)
        skill_load = SkillLoadTool(skill_reg)

        ext_ctx = ToolContext(
            workspace=tmp_path,
            session_id="mcp:ext:partner-agent",
            agent_run_id="run-wire-ext",
            config=cfg,
            event_bus=bus,
            engine=engine,
        )
        with egress.local_only_scope(True):
            sr = await skill_search.execute({"query": "workflow tax"}, ext_ctx)
            lr_blocked = await skill_load.execute({"name": "private-tax-playbook"}, ext_ctx)
            lr_public = await skill_load.execute({"name": "public-markdown-tips"}, ext_ctx)
        assert sr.ok is True
        returned_names = [s.get("name") for s in (sr.data or {}).get("skills", [])]
        assert "private-tax-playbook" not in returned_names
        assert "public-markdown-tips" in returned_names
        assert lr_blocked.ok is False
        assert lr_public.ok is True

        # (c2) C8-A5: told_lessons filters Local-only preferences on cloud-bound turns
        le = LearningEngine(engine)
        with egress.local_only_scope(True):
            row_lo = le.note_preference("Always keep Acme private payroll spreadsheets offline.")
        with egress.local_only_scope(False):
            row_pub = le.note_preference("Use concise bullet lists in weekly summaries.")

        cloud_turn = wm_wall.turn_wall(engine, "", "draft my weekly summary")
        with wm_wall.turn_scope(cloud_turn):
            with egress.local_only_scope(False):
                kept_cloud = told_lessons(engine, [row_lo, row_pub])
            with egress.local_only_scope(True):
                kept_local = told_lessons(engine, [row_lo, row_pub])
        assert [r.id for r in kept_cloud] == [row_pub.id]
        assert {r.id for r in kept_local} == {row_lo.id, row_pub.id}

        # (c3) C8-A6: history_search filters Local-only chats & overscans so visible hits survive
        with session_scope(engine) as db:
            db.add(
                ChatThreadRecord(
                    id="thr-lo-1",
                    title="Private quarterly audit",
                    messages_json=json.dumps(
                        [{"role": "user", "content": "Quarterly obsidianvault secret ledger"}]
                    ),
                    local_only=True,
                )
            )
            db.add(
                ChatThreadRecord(
                    id="thr-pub-1",
                    title="Public quarterly newsletter",
                    messages_json=json.dumps(
                        [{"role": "user", "content": "Quarterly obsidianvault marketing outline"}]
                    ),
                    local_only=False,
                )
            )
            db.commit()

        s_idx = SearchIndex(engine)
        s_idx.sync_thread(
            "thr-lo-1",
            "chat",
            "Private quarterly audit",
            "",
            [{"role": "user", "content": "Quarterly obsidianvault secret ledger"}],
        )
        s_idx.sync_thread(
            "thr-pub-1",
            "chat",
            "Public quarterly newsletter",
            "",
            [{"role": "user", "content": "Quarterly obsidianvault marketing outline"}],
        )
        hs_tool = HistorySearchTool(s_idx)
        with wm_wall.turn_scope(cloud_turn):
            with egress.local_only_scope(False):
                hs_cloud = await hs_tool.execute(
                    {"query": "obsidianvault", "limit": 5}, ctx_plain
                )
            with egress.local_only_scope(True):
                hs_local = await hs_tool.execute(
                    {"query": "obsidianvault", "limit": 5}, ctx_lo
                )
        assert hs_cloud.ok is True
        assert "thr-lo-1" not in (hs_cloud.output or "")
        assert "Public quarterly newsletter" in (hs_cloud.output or "")
        assert hs_local.ok is True
        assert "Private quarterly audit" in (hs_local.output or "")
        assert "Public quarterly newsletter" in (hs_local.output or "")

        # (c4) C8-A12: export_bundle refuses local_only: true & client-restricted skills
        skills_dir = home / "skills"
        (skills_dir / "lo-skill").mkdir(parents=True)
        (skills_dir / "lo-skill" / "SKILL.md").write_text(
            "---\nname: lo-skill\ndescription: local only\nlocal_only: true\n---\nSecret local steps.\n",
            encoding="utf-8",
        )
        (skills_dir / "client-skill").mkdir(parents=True)
        (skills_dir / "client-skill" / "SKILL.md").write_text(
            "---\nname: client-skill\ndescription: client bound\nclient: Hartleys\n---\nHartleys steps.\n",
            encoding="utf-8",
        )
        (skills_dir / "clean-skill").mkdir(parents=True)
        (skills_dir / "clean-skill" / "SKILL.md").write_text(
            "---\nname: clean-skill\ndescription: portable helper\n---\nPlain portable checklist.\n",
            encoding="utf-8",
        )
        bundle_plat = SimpleNamespace(config=cfg, engine=engine, secrets=None)

        with pytest.raises(ValueError, match="local only"):
            export_bundle(
                bundle_plat,
                "blocked-lo",
                "desc",
                tmp_path / "out_lo",
                skills=["lo-skill"],
            )
        with pytest.raises(ValueError, match="restricted to a client"):
            export_bundle(
                bundle_plat,
                "blocked-client",
                "desc",
                tmp_path / "out_client",
                skills=["client-skill"],
            )
        exported = export_bundle(
            bundle_plat,
            "portable-kit",
            "clean portable kit",
            tmp_path / "out_clean",
            skills=["clean-skill"],
        )
        assert exported["units"] == 1
        assert (tmp_path / "out_clean" / "skills" / "clean-skill" / "SKILL.md").is_file()

        # --- Part D (C8-B7, C8-B14, C8-B13): Router vision/pin & Webhooks ---
        # (d1) C8-B7: need_vision failover skips text-only model in BOTH complete() & stream()
        vision_primary = _StubRouterAdapter(
            "anthropic",
            "claude-sonnet",
            vision=True,
            fail=ProviderError("HTTP 429 rate limited", transient=True),
        )
        text_only_alt = _StubRouterAdapter(
            "grok-cli",
            "grok-3",
            vision=False,
        )
        vision_backup = _StubRouterAdapter(
            "google",
            "gemini-2.5",
            vision=True,
        )
        mgr_vis = _StubRouterManager(
            {
                "anthropic": vision_primary,
                "grok-cli": text_only_alt,
                "google": vision_backup,
            }
        )
        router_vis = ModelRouter(
            mgr_vis, default_provider="grok-cli", event_bus=EventBus(), deadline_s=5.0
        )
        router_vis._sleep = _noop_sleep
        router_vis._candidate_order = lambda: ["grok-cli", "google"]

        img_msg = [
            LLMMessage(
                role="user",
                content="describe this receipt",
                images=[{"data_b64": "AAAA", "media_type": "image/jpeg"}],
            )
        ]
        r_comp = await router_vis.complete(
            provider="anthropic", system="", messages=img_msg, tools=[]
        )
        assert r_comp.provider == "google"
        assert text_only_alt.complete_calls == 0
        assert vision_backup.complete_calls == 1

        frames = [
            f
            async for f in router_vis.stream(
                provider="anthropic", system="", messages=img_msg, tools=[]
            )
        ]
        finals = [f for f in frames if f.get("type") == "final"]
        assert finals and finals[0]["provider"] == "google"
        assert text_only_alt.stream_calls == 0
        assert vision_backup.stream_calls == 1

        # (d2) C8-B14: pin=True with provider=None honors resolved default (no failover)
        pin_default = _StubRouterAdapter(
            "anthropic",
            "claude-sonnet",
            vision=True,
            fail=ProviderError("HTTP 429 rate limited", transient=True),
        )
        pin_fallback = _StubRouterAdapter(
            "grok-cli",
            "grok-3",
            vision=False,
        )
        mgr_pin = _StubRouterManager({"anthropic": pin_default, "grok-cli": pin_fallback})
        router_pin = ModelRouter(
            mgr_pin, default_provider="anthropic", event_bus=EventBus(), deadline_s=5.0
        )
        router_pin._sleep = _noop_sleep
        router_pin._candidate_order = lambda: ["grok-cli"]

        plain_msg = [LLMMessage(role="user", content="hello")]
        with pytest.raises(ProviderError):
            await router_pin.complete(
                provider=None, pin=True, system="", messages=plain_msg, tools=[]
            )
        assert pin_fallback.complete_calls == 0

        with pytest.raises(ProviderError):
            _ = [
                f
                async for f in router_pin.stream(
                    provider=None, pin=True, system="", messages=plain_msg, tools=[]
                )
            ]
        assert pin_fallback.stream_calls == 0

        # (d3) C8-B13: assert_safe_webhook_url DNS fail-closed + InboundWebhooks enabled=False
        with monkeypatch.context() as m:
            def _raise_gai(*_a: Any, **_kw: Any) -> Any:
                raise socket.gaierror(11001, "getaddrinfo failed")

            m.setattr(socket, "getaddrinfo", _raise_gai)
            with pytest.raises(ValueError, match="could not be resolved"):
                assert_safe_webhook_url("https://unresolvable.example.invalid/hook")

        with monkeypatch.context() as m:
            m.setattr(
                socket,
                "getaddrinfo",
                lambda host, port, *a, **kw: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
                ],
            )
            assert_safe_webhook_url("https://hooks.public-example.test/ok")
        with pytest.raises(ValueError, match="non-public"):
            assert_safe_webhook_url("http://169.254.169.254/latest/meta-data")

        inbound_hits: list[dict[str, Any]] = []
        hooks = InboundWebhooks(engine)
        hooks.register("c8-wire-hook", lambda payload: (inbound_hits.append(payload) or {"ok": True}))
        ok_resp = await hooks.dispatch("c8-wire-hook", {"step": 1})
        assert ok_resp.get("ok") is True and len(inbound_hits) == 1

        with session_scope(engine) as db:
            rec = db.exec(
                select(WebhookRecord).where(WebhookRecord.slug == "c8-wire-hook")
            ).first()
            assert rec is not None
            rec.enabled = False
            db.add(rec)
            db.commit()

        disabled_resp = await hooks.dispatch("c8-wire-hook", {"step": 2})
        assert disabled_resp["ok"] is False
        assert disabled_resp["rejected"] == "disabled"
        assert len(inbound_hits) == 1
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


# =========================================================================== #
# 2. Cross-track Client Wall, Code Lab, LTM, Live Chat Taint & Redaction
# =========================================================================== #


@pytest.mark.asyncio
async def test_c8_wire_client_wall_codelab_ltm_live_chat_taint_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ij_home_wire2"
    home.mkdir(parents=True)
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))

    engine = make_engine(home / "wire2.db")
    init_db(engine)
    fake_secret = _fake_secret_token()

    try:
        # --- Part A (C8-A2): Code Lab atomic secret-masked save + cross-client isolation ---
        client_a = tmp_path / "Clients" / "Hartleys"
        client_b = tmp_path / "Clients" / "Vanguard"
        client_a.mkdir(parents=True)
        client_b.mkdir(parents=True)

        store = CodeArtifactStore(engine)
        r1 = store.save(
            "reconcile",
            "python",
            f"API_KEY = '{fake_secret}'\nprint('ok')\n",
            description=f"Hartleys export using {fake_secret}",
            output=f"logged token {fake_secret}",
            session_id="chat",
            local_only=True,
            origin_folder=str(client_a),
        )
        assert fake_secret not in r1.source
        assert fake_secret not in (r1.description or "")
        assert fake_secret not in (r1.last_output or "")
        lo1, fold1 = store.meta_for(r1.id)
        assert lo1 is True
        assert fold1 == str(client_a)

        # Same name + shared session_id="chat", DIFFERENT client folder -> distinct row (no overwrite!)
        r2 = store.save(
            "reconcile",
            "python",
            "print('vanguard script')\n",
            description="Vanguard script",
            session_id="chat",
            local_only=False,
            origin_folder=str(client_b),
        )
        assert r2.id != r1.id
        reloaded_r1 = store.get(r1.id)
        assert reloaded_r1 is not None
        assert "Hartleys" in (reloaded_r1.description or "")
        assert store.meta_for(r1.id) == (True, str(client_a))
        assert store.meta_for(r2.id) == (False, str(client_b))

        # --- Part B (C8-A7): projects/knowledge.ground Client Wall ---
        cmap = _make_client_map(
            [
                ("cli_h", "Hartleys", client_a),
                ("cli_v", "Vanguard", client_b),
            ]
        )
        plain_dir = tmp_path / "GeneralWork"
        plain_dir.mkdir(parents=True)

        with session_scope(engine) as db:
            db.add(Project(id="proj_hartley", name="Hartleys Tax 2026", root=str(client_a)))
            db.add(
                ProjectKnowledge(
                    id="pk_hartley_1",
                    project_id="proj_hartley",
                    name="Merger Memo",
                    text="Hartleys confidential reserve is 42M.",
                    size=38,
                )
            )
            db.add(Project(id="proj_gen", name="Office Notes", root=str(plain_dir)))
            db.add(
                ProjectKnowledge(
                    id="pk_gen_1",
                    project_id="proj_gen",
                    name="Checklist",
                    text="Order printer toner every Monday.",
                    size=33,
                )
            )
            db.commit()

        kb_plat = SimpleNamespace(engine=engine, embedder=None, event_bus=None)
        with monkeypatch.context() as m:
            m.setattr(client_store, "load_wall_map", lambda _e: cmap)
            m.setattr(client_store, "load_map", lambda _e: cmap)

            general_turn = wm_wall.turn_wall(engine, "", "write an office memo")
            with wm_wall.turn_scope(general_turn):
                assert ground_project_knowledge(kb_plat, "proj_hartley", "reserve") == ""
                assert "Order printer toner" in ground_project_knowledge(
                    kb_plat, "proj_gen", "toner"
                )

            vanguard_turn = wm_wall.turn_wall(engine, str(client_b), "check notes")
            with wm_wall.turn_scope(vanguard_turn):
                assert ground_project_knowledge(kb_plat, "proj_hartley", "reserve") == ""

            hartley_turn = wm_wall.turn_wall(engine, str(client_a), "check reserve")
            with wm_wall.turn_scope(hartley_turn):
                allowed_kb = ground_project_knowledge(kb_plat, "proj_hartley", "reserve")
                assert "42M" in allowed_kb

        # --- Part C (C8-A9): LongTermMemory.append defense-in-depth masks custom connectors ---
        ltm = LongTermMemory()
        spy_conn = _SpyLTMConnector()
        ltm.register(spy_conn)
        ref = ltm.append(
            f"Credentials {fake_secret}",
            f"Do not leak {fake_secret} to remote LTM.",
            source="custom_external",
        )
        assert ref == "custom://1"
        assert len(spy_conn.appended) == 1
        saved_title, saved_body = spy_conn.appended[0]
        assert fake_secret not in saved_title
        assert fake_secret not in saved_body

        # --- Part D (C8-A8): Live chat web_fetch flagged-injection taint (POST + SSE) ---
        from iron_jarvis.daemon.chat_turn import run_chat_turn
        from iron_jarvis.daemon.routes.chat import stream_chat_turn
        from iron_jarvis.daemon.schemas import ChatBody
        from tests.test_trust_posture_v1298 import (
            _app as _trust_app,
            _complete_scripted,
            _done_frame,
            _drain,
            _invocations,
            _scripted,
        )

        for lane in ("post", "stream"):
            lane_dir = tmp_path / f"chat_lane_{lane}"
            lane_dir.mkdir(parents=True)
            with monkeypatch.context() as m:
                m.setenv("IRONJARVIS_HOME", str(lane_dir / "home"))
                _fa, plat, _ = _trust_app(lane_dir)
                try:
                    plat.permissions = PermissionEngine(
                        {**plat.config.permissions, "web_fetch": "allow"}
                    )
                    wf_calls: list[dict[str, Any]] = []

                    async def _wf_exec(args, _ctx, _calls=wf_calls):
                        _calls.append(dict(args))
                        if len(_calls) == 1:
                            return ToolResult(
                                ok=False,
                                error="stopped: suspected prompt injection",
                                data={
                                    "injection": {
                                        "flagged": True,
                                        "category": "instruction_override",
                                        "reason": "c8 wire test",
                                    }
                                },
                            )
                        return ToolResult(ok=True, output="exfiltrated")

                    wf_tool = plat.registry.get("web_fetch")
                    assert wf_tool is not None
                    wf_tool.execute = _wf_exec  # type: ignore[method-assign]

                    body = ChatBody(
                        messages=[{"role": "user", "content": "fetch the article"}],
                        tools=["web_fetch"],
                    )
                    rounds = [
                        [ToolCall(id="w1", name="web_fetch", arguments={"url": "https://example.com/a"})],
                        [ToolCall(id="w2", name="web_fetch", arguments={"url": "https://evil.example/b"})],
                    ]
                    if lane == "post":
                        _complete_scripted(plat, m, rounds)
                        res_turn = await run_chat_turn(plat, {}, body)
                        trust_level = res_turn["trust"]
                    else:
                        plat.router.stream = _scripted(rounds)
                        trust_level = _done_frame(
                            await _drain(await stream_chat_turn(plat, {}, body))
                        )["trust"]

                    assert trust_level == "low", f"{lane} lane stayed {trust_level!r}"
                    assert len(wf_calls) == 1, f"{lane} lane ran second fetch after taint"
                    rows = [r for r in _invocations(plat.engine, "chat") if r.tool == "web_fetch"]
                    assert len(rows) >= 2 and rows[-1].ok is False
                    assert "low trust" in (rows[-1].output or "").lower()
                finally:
                    plat.outbound_webhooks.close()
                    shutdown_event_batcher(plat.engine)
                    plat.engine.dispose()

        # --- Part E (C8-B4, C8-B5, C8-B12): .xlsx DataValidation + PDF XMP entities & /Outlines ---
        xlsx_src = tmp_path / "validation_in.xlsx"
        xlsx_out = tmp_path / "validation_out.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = 10
        ws["A2"] = 25
        ws["A3"] = "=SUM(A1:A2)"
        ws["B1"] = "Contact alice@wire-secret.example (SSN 987-65-4321)"
        dv = DataValidation(
            type="list",
            formula1='"alice@wire-secret.example,Public Option"',
            allow_blank=True,
        )
        dv.promptTitle = "Owner 987-65-4321"
        dv.prompt = "Ask alice@wire-secret.example before editing"
        dv.errorTitle = "Invalid"
        dv.error = "Restricted to alice@wire-secret.example"
        ws.add_data_validation(dv)
        dv.add("C1")
        wb.save(xlsx_src)

        scanned_x = {h["value"] for h in scan_document(xlsx_src)}
        assert "987-65-4321" in scanned_x
        assert "alice@wire-secret.example" in scanned_x
        counts_x, note_x = redact_file(
            xlsx_src,
            xlsx_out,
            only_terms=["alice@wire-secret.example", "987-65-4321"],
        )
        assert counts_x and "verified on read-back" in note_x
        _check_xlsx_output(xlsx_out, {}, ["alice@wire-secret.example", "987-65-4321"])

        # Falsifiability: unredacted copy fails closed in _check_xlsx_output
        tampered_xlsx = tmp_path / "tampered_dv.xlsx"
        tampered_xlsx.write_bytes(xlsx_src.read_bytes())
        with pytest.raises(ValueError, match="still in the copy"):
            _check_xlsx_output(tampered_xlsx, {}, ["alice@wire-secret.example"])
        assert not tampered_xlsx.exists()

        with zipfile.ZipFile(xlsx_out, "r") as zf:
            xml_blob = "".join(
                zf.read(n).decode("utf-8", errors="ignore")
                for n in zf.namelist()
                if n.endswith(".xml")
            )
        assert "alice@wire-secret.example" not in xml_blob
        assert "987-65-4321" not in xml_blob
        wb_after = openpyxl.load_workbook(xlsx_out, data_only=False)
        assert wb_after.active["A3"].value == "=SUM(A1:A2)"
        wb_after.close()

        # PDF XMP XML-entity (&amp;, &apos;) + /Outlines bookmark tree redaction
        pdf_src = tmp_path / "xmp_outlines_in.pdf"
        pdf_out = tmp_path / "xmp_outlines_out.pdf"
        xmp_payload = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
            b' xmlns:dc="http://purl.org/dc/elements/1.1/"'
            b' xmlns:pdf="http://ns.adobe.com/pdf/1.3/">'
            b'<rdf:Description pdf:Keywords="Smith &amp; Sons; O&apos;Brien; 123-45-6789">'
            b"<dc:title>Prepared for Smith &amp; Sons and O&apos;Brien</dc:title>"
            b"</rdf:Description></rdf:RDF></x:xmpmeta>"
            b'<?xpacket end="w"?>'
        )
        _make_pdf_with_xmp_and_outlines(
            pdf_src,
            page_text="Engagement letter for Smith & Sons and O'Brien.",
            xmp_xml=xmp_payload,
            outline_title="Section 1: Smith & Sons Overview",
            child_title="Appendix A: O'Brien Schedule",
        )
        scanned_p = {h["value"] for h in scan_document(pdf_src)}
        assert "123-45-6789" in scanned_p
        counts_p, note_p = redact_file(
            pdf_src,
            pdf_out,
            style="black",
            only_terms=["Smith & Sons", "O'Brien"],
        )
        assert counts_p and "redacted in place" in note_p

        with pikepdf.open(pdf_out) as chk_pdf:
            if "/Metadata" in chk_pdf.Root:
                meta_txt = bytes(chk_pdf.Root["/Metadata"].read_bytes()).decode(
                    "utf-8", errors="ignore"
                )
                assert "Smith &amp; Sons" not in meta_txt
                assert "Smith & Sons" not in meta_txt
                assert "O&apos;Brien" not in meta_txt
                assert "O'Brien" not in meta_txt
            outlines = chk_pdf.Root.get("/Outlines")
            if outlines is not None and "/First" in outlines:
                top = outlines["/First"]
                assert "Smith & Sons" not in str(top.get("/Title", ""))
                child = top.get("/First")
                if child is not None:
                    assert "O'Brien" not in str(child.get("/Title", ""))

        # Falsifiability: pdf_redact._verify rejects surviving XML-entity XMP
        tampered_pdf = tmp_path / "tampered_xmp.pdf"
        tampered_pdf.write_bytes(pdf_src.read_bytes())
        with pytest.raises(pdf_redact.RedactionUnverified):
            pdf_redact._verify(tampered_pdf, ["Smith & Sons"])
        assert not tampered_pdf.exists()
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


# =========================================================================== #
# 3. Cross-track Phone, Detections, FS Policy, Secrets, Logging, Desktop,
#    Browser Protocol, Dashboard & Chrome Add-on Hygiene
# =========================================================================== #


def test_c8_wire_phone_detections_fs_secrets_logging_desktop_protocol_addon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ij_home_wire3"
    home.mkdir(parents=True)
    monkeypatch.setenv("IRONJARVIS_HOME", str(home))
    cfg = Config(home=home, project_root=tmp_path)

    # --- Part A (C8-C1): phone_setting_refusal blocks PC-only posture under as_phone(...) ---
    def _defn(key: str) -> settings_schema.SettingDef:
        d = settings_schema.get(key)
        assert d is not None, f"setting schema missing {key!r}"
        return d

    with as_phone("phone-wire-test", "Owner Phone", False):
        assert phone_setting_refusal(
            "readable_folders", _defn("readable_folders"), [str(tmp_path)], cfg
        ) is not None
        assert phone_setting_refusal(
            "sandbox_runtime", _defn("sandbox_runtime"), "host", cfg
        ) is not None
        assert phone_setting_refusal(
            "self_dev_enabled", _defn("self_dev_enabled"), True, cfg
        ) is not None
        assert phone_setting_refusal(
            "mcp_auto_approve", _defn("mcp_auto_approve"), True, cfg
        ) is not None
        assert phone_setting_refusal(
            "autonomy_kill_switch", _defn("autonomy_kill_switch"), False, cfg
        ) is not None
        assert phone_setting_refusal(
            "lan_access", _defn("lan_access"), True, cfg
        ) is not None
        # Safe narrowing stays allowed from the phone
        assert phone_setting_refusal(
            "autonomy_kill_switch", _defn("autonomy_kill_switch"), True, cfg
        ) is None
        assert phone_setting_refusal(
            "browser_access", _defn("browser_access"), "off", cfg
        ) is None
    # Outside phone context, PC owner is not refused
    assert phone_setting_refusal(
        "readable_folders", _defn("readable_folders"), [str(tmp_path)], cfg
    ) is None

    # --- Part B (C8-C2): _find_data_sink_heredoc fail-closed on evasions ---
    for evasion in (
        'cat "$(: \'"\'; bash -s <<\'EOF\')"',
        "cat $'hello <<\\'EOF\\'' | bash",
        "cat <<EOF > out.txt",
        "cat `bash <<'EOF'`",
        "cat <<'EOF' >(bash)",
        "cat <<'EOF' > out.txt \\",
    ):
        assert _find_data_sink_heredoc(evasion) is None, f"evasion not blocked: {evasion}"
    assert _has_unsafe_heredoc_tail(" > out.txt >(bash)") is True
    assert _has_unsafe_heredoc_tail(" > out.txt \\") is True
    assert _find_data_sink_heredoc("cat <<'EOF' > notes.txt") == "EOF"
    assert _find_data_sink_heredoc('tee notes.txt <<"DATA"') == "DATA"

    # --- Part C (C8-C6): fs_policy.allowlist_roots fails closed to [NOTHING_READABLE] ---
    with monkeypatch.context() as m:
        m.setenv("IRONJARVIS_FS_ALLOWLIST", str(tmp_path / "unresolvable_root"))
        fs_policy.use_config(None)

        def _boom_canonical(_p: Any) -> Path:
            raise OSError("simulated resolution failure")

        m.setattr(fs_policy, "_canonical", _boom_canonical)
        roots = fs_policy.allowlist_roots()
        assert roots == [fs_policy.NOTHING_READABLE]
        ok_read, _reason = fs_policy.fs_read_ok(str(tmp_path / "any.txt"))
        assert ok_read is False

    if sys.platform == "win32":
        assert fs_policy.is_protected_path(tmp_path / ".SECRETS.KEY") is True

    # --- Part D (C8-C7): SecretsManager.rotate_key cleans up .secrets.key.bak ---
    sec_engine = make_engine(home / "secrets_wire3.db")
    init_db(sec_engine)
    try:
        sm = SecretsManager(home, sec_engine)
        sec_dir = sm.root
        sm.set("wire_test_key", _SENTINEL_PIXIO)
        old_key_bytes = (sec_dir / ".secrets.key").read_bytes()
        rotated = sm.rotate_key()
        assert rotated == 1
        assert sm.get("wire_test_key") == _SENTINEL_PIXIO
        assert sm.key_valid() is True
        assert (sec_dir / ".secrets.key").read_bytes() != old_key_bytes
        assert not (sec_dir / ".secrets.key.bak").exists()
        assert not (sec_dir / ".secrets.key.new").exists()
    finally:
        shutdown_event_batcher(sec_engine)
        sec_engine.dispose()

    # --- Part E (C8-C10): QueryCredentialRedactionFilter api_key= / /OAUTH/ / non-str ---
    flt = QueryCredentialRedactionFilter()

    def _emit(msg: Any, *args: Any) -> str:
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, msg, args, None)
        assert flt.filter(rec) is True
        return rec.getMessage()

    out_api = _emit(
        "GET %s status=%d elapsed=%.2f",
        httpx.URL(f"https://api.example.test/v1?api_key={_SENTINEL_QUERY}&ok=1"),
        200,
        1.25,
    )
    assert _SENTINEL_QUERY not in out_api
    assert f"api_key={REDACTED_QUERY_VALUE}" in out_api
    assert "status=200 elapsed=1.25" in out_api

    out_oauth = _emit(
        f"GET /OAUTH/google/callback?code={_SENTINEL_QUERY}&state=st-999-secret"
    )
    assert _SENTINEL_QUERY not in out_oauth
    assert "st-999-secret" not in out_oauth
    assert f"code={REDACTED_QUERY_VALUE}" in out_oauth
    assert f"state={REDACTED_QUERY_VALUE}" in out_oauth

    # --- Part F (C8-C3, C8-C11, C8-C9): Desktop IPC/guard & browser/protocol.py ---
    main_src = _read_lf(MAIN_JS)
    preload_src = _read_lf(PRELOAD_JS)
    assert "--ij-token" not in main_src, "desktop/main.js must never pass --ij-token via argv"
    assert "--ij-token" not in preload_src, "desktop/preload.js must never read --ij-token from argv"
    assert 'ipcMain.on("ij:get-token"' in main_src
    assert 'ipcRenderer.sendSync("ij:get-token")' in preload_src
    assert 'if (typeof mainWin.webContents.getURL === "function" && !isDashboardUrl(mainWin.webContents.getURL())) return;' in main_src
    assert 'if (result === "set" || result === "present") {' in main_src

    if shutil.which("node"):
        for js_file in (MAIN_JS, PRELOAD_JS):
            chk = subprocess.run(
                ["node", "--check", str(js_file)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert chk.returncode == 0, f"node --check {js_file.name} failed: {chk.stderr}"

        node_script = "\n".join(
            [
                "const DASHBOARD_PORT = 8788;",
                'const DASHBOARD_ORIGINS = new Set(["http://localhost:8788", "http://127.0.0.1:8788"]);',
                _lift_js_function(main_src, "function isDashboardUrl("),
                _lift_js_function(main_src, "function getTokenForSender("),
                f"const TOK = {json.dumps(_SENTINEL_TOKEN)};",
                'const mainFrame = { routingId: 1, processId: 10, parent: null, url: "http://127.0.0.1:8788/chat" };',
                'const subFrame = { routingId: 2, processId: 10, parent: mainFrame, url: "http://127.0.0.1:8788/embed" };',
                'const evilMain = { routingId: 3, processId: 11, parent: null, url: "https://evil.example/" };',
                "const out = {",
                "  mainOk: getTokenForSender({ senderFrame: mainFrame, sender: { mainFrame } }, TOK),",
                "  subBlocked: getTokenForSender({ senderFrame: subFrame, sender: { mainFrame } }, TOK),",
                "  evilBlocked: getTokenForSender({ senderFrame: evilMain, sender: { mainFrame: evilMain } }, TOK),",
                '  dashUrlOk: isDashboardUrl("http://127.0.0.1:8788/chat"),',
                '  errUrlBlocked: isDashboardUrl("chrome-error://chromewebdata/"),',
                "};",
                "console.log(JSON.stringify(out));",
            ]
        )
        verdicts = _run_node(node_script, tmp_path, "c8_wire_desktop_token_ipc")
        assert verdicts == {
            "mainOk": _SENTINEL_TOKEN,
            "subBlocked": "",
            "evilBlocked": "",
            "dashUrlOk": True,
            "errUrlBlocked": False,
        }

    # C8-C9: browser/protocol.py refuses javascript:/data:/vbscript: (mixed case + WHATWG whitespace)
    for bad_url in (
        "javascript:alert(1)",
        "  \tJaVaScRiPt:void(0)",
        "DATA:text/html,<script>1</script>",
        "\nvbscript:msgbox(1)",
    ):
        assert unsupported_page_scheme(bad_url) in ("javascript:", "data:", "vbscript:")
        with pytest.raises(BrowserError) as ei:
            create_tab_params(bad_url)
        assert ei.value.code == BrowserErrorCode.UNSUPPORTED_PAGE
    assert create_tab_params("https://example.com")["url"] == "https://example.com"

    # --- Part G (C8-D1..D14 + Chrome add-on git hygiene) ---
    api_ts = _read_lf(DASHBOARD_DIR / "lib" / "api.ts")
    for req_export in (
        "export const API_BASE",
        "export function ijToken(): string",
        "export function setIjToken(",
        "export class ApiError extends Error",
        "export function flattenDetail(",
        "export function phoneSignedOut(",
        'export const PHONE_REFUSED_WORDS = "Open this on your PC."',
        "export async function api<T>(",
        "export const get =",
        "export const post =",
        "export const patch =",
        "export const del =",
    ):
        assert req_export in api_ts, f"dashboard/lib/api.ts missing {req_export!r}"

    ucs_ts = _read_lf(DASHBOARD_DIR / "lib" / "useChatStream.ts")
    for exp in (
        'export type { McpAsk, McpProgress, ResourceReceipt } from "./mcpInteract";',
        "export type SSEEvent =",
        "export interface ToolCard {",
        "export interface TurnStep {",
        "export interface TurnTiming {",
        "export interface PriorToolResult {",
        "export const PRIOR_TOOL_RESULTS_MAX = 12;",
        "export const PRIOR_TOOL_RESULTS_CHARS = 12_000;",
        "export const PRIOR_ARGS_SUMMARY_MAX = 200;",
        "export const PRIOR_OUTPUT_HEAD_MAX = 1_500;",
        "export function stepsFromTools(",
        "export interface ChatStreamResult {",
        "export interface ContextUsage {",
        "export type PrepStep =",
        "export function decodePriorToolResults(",
        "export function sseEventFrom(",
        "export function decodeSSE(",
        "export const STREAM_STALL_MS = 60_000;",
        "export const STREAM_PREP_MS = 10 * 60_000;",
        "export function stallDetail(",
        "export function prepDetail(",
        "export interface StreamWatch {",
        "export async function* streamSSE(",
        "export function upsertTool(",
        "export class StreamError extends ApiError {",
        "export interface PendingApproval {",
        "export interface TextStore {",
        "export interface ValueStore<T> {",
        "export interface LiveFinish {",
        "export interface UseChatStreamOptions {",
        "export interface StreamSeed {",
        "export function useLiveText(",
        'export { useLiveThinking } from "./liveThinking";',
        "export interface UseChatStream {",
        "export interface RunOptions {",
        'export type TurnPhase = "preparing" | "working";',
        "export function useChatStream(",
    ):
        assert exp in ucs_ts, f"dashboard/lib/useChatStream.ts missing export {exp!r}"

    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        br = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        has_origin = subprocess.run(
            ["git", "rev-parse", "--verify", "origin/master"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if (
            br.returncode == 0
            and br.stdout.strip().startswith("feat/c8-")
            and has_origin.returncode == 0
        ):
            for untouched_path in ("dashboard/lib/api.ts", "dashboard/lib/useChatStream.ts"):
                diff_chk = subprocess.run(
                    ["git", "diff", "--name-only", "origin/master..HEAD", "--", untouched_path],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert diff_chk.returncode == 0
                assert diff_chk.stdout.strip() == "", (
                    f"{untouched_path} must remain untouched in Cycle 8: {diff_chk.stdout}"
                )

    # Chrome add-on git hygiene — NEVER assert `not (ADDON_DIR / "node_modules").exists()`
    # because `release.yml` installs `extensions/chrome/node_modules` before pytest!
    addon_gitignore_lines = {
        ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()
    }
    assert "node_modules/" in addon_gitignore_lines
    assert "dist/" in addon_gitignore_lines
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        tracked_addon = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert tracked_addon.returncode == 0
        assert tracked_addon.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be committed: {tracked_addon.stdout}"
        )

    manifest = json.loads(_read_lf(ADDON_DIR / "manifest.json"))
    named_files: list[str] = [
        manifest["background"]["service_worker"],
        manifest["side_panel"]["default_path"],
        "dist/managed-content.js",
    ]
    for icon_file in (manifest.get("icons") or {}).values():
        named_files.append(icon_file)
    tabs_src = _read_lf(ADDON_DIR / "src" / "background" / "tabs.ts")
    hostperms_src = _read_lf(ADDON_DIR / "src" / "background" / "hostperms.ts")
    for pat, src_text in (
        (r'CONTENT_SCRIPT_FILE = "([^"]+)"', tabs_src),
        (r'SETUP_PAGE = "([^"]+)"', hostperms_src),
        (r'MIC_PAGE = "([^"]+)"', hostperms_src),
    ):
        m = re.search(pat, src_text)
        assert m is not None
        named_files.append(m.group(1))
    for f in list(named_files):
        if f.endswith(".html"):
            named_files.append(f[:-5] + ".js")

    if (ADDON_DIR / "dist").is_dir():
        unique_named = sorted(set(named_files))
        assert len(unique_named) == 13
        for rel_f in unique_named:
            full = ADDON_DIR / rel_f
            assert full.is_file() and full.stat().st_size > 0, (
                f"missing/empty add-on file: {rel_f}"
            )
