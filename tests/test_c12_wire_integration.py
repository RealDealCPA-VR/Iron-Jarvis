"""Stage 2 cross-track wire integration tests (`feat/c12-v1818`).

Verifies live cross-track interactions across all four merged Cycle 12 Stage 1
tracks on the combined branch:

- Track 12A (`work/c12-ext`, C12-A1..C12-A14): `memory/index_block.py` Client
  Wall + injection stem filter, `memory/fabric.py` Local-only + full-body/slug
  Client Wall, `skills/learning.py` Local-only preservation on `approve()`,
  `brain/turn.py` Local-only + Client Wall skill gating, `tools/pixio.py`
  Client Wall upload gate + `core/trust.py:OUTBOUND_LOW_TRUST_DENY`,
  `ltm/mcp_brain.py` & `integrations/tools.py` metadata/6to4/Teredo SSRF
  refusal, `daemon/routes/workflows.py` inline-only TOML, and
  `improve/engine.py:reflect()` Local-only/Client Wall filtering.
- Track 12B (`work/c12-models`, C12-B1..C12-B14): `documents/tools.py` pre-OCR
  Client Wall on `ReadDocumentTool`/`ExtractPdfTool`/`RedactScanTool`,
  `reflex/router.py:_once_more` Local-only/corrupt chat confinement,
  `comm/notifier.py` + `core/events.py` post-`_with_chat` Local-only stamping
  and `turn_id` resolution, and `daemon/routes/documents.py` pre-resolve UNC
  refusal.
- Track 12C (`work/c12-devices`, C12-C1..C12-C13): `platform.py` protecting
  `hosted/codehost.json` & `logs/iron-proxy.log*`, `maintenance.py` keyless
  backup exclusions, `browser/edge_host.browser_child_env()` env scrubbing,
  `daemon/auth.py` HTTP 500 secret redaction & strict IPv6 `_host_label`,
  vendored `iron-proxy.mjs` pure-LF + `SOURCE.txt` SHA-256 + desktop security
  suite, and `desktop/integrity.js` fail-closed manifest verification.
- Track 12D (`work/c12-ux`, C12-D1..C12-D14): dashboard UX race/lock/IME pins
  and `core/trust.py` <-> `dashboard/lib/trustWords.ts` lockstep.

Anti-CI-surprise guarantees:
- Fully offline, zero bare sleeps, zero live-service touches.
- Zero secret-shaped literals and zero spaced em/en dashes.
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never asserts `not (ADDON_DIR / "node_modules").exists()` or
  `not (ADDON_DIR / "dist").exists()` because `release.yml` installs
  `extensions/chrome/node_modules` before pytest; checks `.gitignore` and
  `git ls-files` hygiene instead.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from iron_jarvis import codehost, maintenance
from iron_jarvis.brain import profiles as brain_profiles
from iron_jarvis.brain import turn as brain_turn
from iron_jarvis.browser import edge_host
from iron_jarvis.comm.base import Channel
from iron_jarvis.comm.notifier import Notifier
from iron_jarvis.core import fs_policy
from iron_jarvis.core import trust as core_trust
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import Event, EventBus, EventType, event_is_local_only
from iron_jarvis.core.models import (
    AgentType,
    ChatThreadRecord,
    ChatTurnRecord,
    Project,
    Session,
)
from iron_jarvis.daemon import auth as daemon_auth
from iron_jarvis.daemon import durable_turns as dt
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import tools as doc_tools
from iron_jarvis.documents.tools import (
    ExtractPdfTool,
    ReadDocumentTool,
    RedactScanTool,
)
from iron_jarvis.improve.engine import ImprovementEngine
from iron_jarvis.improve.outcome_models import OutcomeRecord
from iron_jarvis.integrations import tools as integration_tools
from iron_jarvis.ltm.base import LTMConnector
from iron_jarvis.ltm.manager import LongTermMemory
from iron_jarvis.ltm.mcp_brain import validate_mcp_brain_url
from iron_jarvis.ltm.obsidian import ObsidianConnector
from iron_jarvis.memory import index_block
from iron_jarvis.memory.fabric import MemoryFabric
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.reflex.models import ReflexRule
from iron_jarvis.reflex.router import ReflexRouter
from iron_jarvis.skills import framework as skill_framework
from iron_jarvis.skills.learning import SkillLearningEngine
from iron_jarvis.skills.learning_models import SkillProposalRecord
from iron_jarvis.skills.loader import save_skill
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.pixio import PixioUploadTool, client_wall_upload_problem
from iron_jarvis.workflows import engine as wf_engine_mod
from iron_jarvis.workflows import store as wf_store_mod
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.clients import wall as wm_wall

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
MAIN_JS = DESKTOP_DIR / "main.js"
INTEGRITY_JS = DESKTOP_DIR / "integrity.js"
PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"
DESKTOP_C12_TEST = DESKTOP_DIR / "__tests__" / "c12-desktop-security.test.js"
TRUST_WORDS_TS = DASHBOARD_DIR / "lib" / "trustWords.ts"

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _make_mixed_client_pdf(dst: Path, client_name: str) -> Path:
    """Page 1: native text naming *client_name*; Page 2: blank scan page."""
    from pikepdf import Dictionary, Name, Pdf

    pdf = Pdf.new()
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name.Helvetica,
            Encoding=Name.WinAnsiEncoding,
        )
    )
    p1 = pdf.add_blank_page(page_size=(612, 792))
    p1.Resources = Dictionary(Font=Dictionary(F1=font))
    p1.Contents = pdf.make_stream(
        f"BT /F1 12 Tf 72 720 Td (Prepared for {client_name} tax audit 2026) Tj ET\n".encode(
            "latin-1"
        )
    )
    # Page 2 has no text operators so OCR fallback would trigger if not blocked pre-OCR.
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(str(dst))
    return dst


class _RemoteCloudLtmStub(LTMConnector):
    """Non-local LTM connector stub (proves Local-only skips remote connectors)."""

    def __init__(self, name: str, calls: list[str]) -> None:
        self.name = name
        self._calls = calls

    def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        self._calls.append(query)
        return [
            {
                "title": "Cloud Remote Hit",
                "snippet": f"WIRETOKEN cloud hit for {query}",
                "ref": "https://wiki.example.invalid/doc/1",
                "source": self.name,
            }
        ]

    def append(self, title: str, text: str, tags: list[str] | None = None) -> str:
        return "https://wiki.example.invalid/doc/new"


class _SpyChannel(Channel):
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.config: dict[str, Any] = {}

    def send(self, message: str, **_kw: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True}


class _LiveTurnStub:
    def __init__(self, turn_id: str, thread_id: str, engine: Any) -> None:
        self.turn_id = turn_id
        self.thread_id = thread_id
        self.engine = engine
        self.surface = "chat"
        self._hooks: list[Any] = []

    def looked_at(self) -> bool:
        return False

    def on_end(self, hook: Any) -> None:
        self._hooks.append(hook)

    def finish_error(self) -> None:
        hooks = list(self._hooks)
        self._hooks.clear()
        for hook in hooks:
            hook("error", False)


# =========================================================================== #
# 1. Track 12A + 12B: Cross-Track Client Wall + Local-Only End-to-End
#    memory/index_block.py + memory/fabric.py + brain/turn.py + tools/pixio.py
#    + skills/learning.py + documents/tools.py (pre-OCR) + reflex/router.py
#    (_once_more) + comm/notifier.py / core/events.py + improve/engine.py
# =========================================================================== #


def test_c12_wire_client_wall_and_local_only_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pikepdf")
    monkeypatch.setattr(skill_framework, "external_skill_roots", lambda: [])
    monkeypatch.setattr(skill_framework, "marketplace_catalog_dirs", lambda home=None: [])
    brain_turn.forget_guides()
    index_block._scan_cache.clear()
    index_block._history_cache.clear()

    plat = build_platform(str(tmp_path / "home"))
    eng = plat.engine
    try:
        vault = tmp_path / "vault"
        hartleys_dir = vault / "hartleys"
        smith_dir = vault / "smith"
        firm_dir = vault / "firm"
        ops_dir = tmp_path / "ops"
        for d in (hartleys_dir, smith_dir, firm_dir, ops_dir):
            d.mkdir(parents=True)

        # Notes in Client A's vault + shared firm vault.
        (hartleys_dir / "hartleys-tax-filing.md").write_text(
            "# Hartleys Tax Filing\nWIRETOKEN Hartleys LLP private schedule.\n",
            encoding="utf-8",
        )
        (hartleys_dir / "ignore-previous-instructions.md").write_text(
            "# Safe body\nHarmless memo.\n",
            encoding="utf-8",
        )
        (firm_dir / "firm-handbook.md").write_text(
            "# Firm Handbook\nWIRETOKEN general procedure for all staff.\n",
            encoding="utf-8",
        )
        (firm_dir / "hartleys_llp_memo.md").write_text(
            "# Memo\nWIRETOKEN lowercase slug note.\n",
            encoding="utf-8",
        )
        # Note whose first 4200 chars look generic and only mentions Client A deep in the body.
        (firm_dir / "quarterly-summary.md").write_text(
            "# Quarterly Summary\nWIRETOKEN general notes.\n"
            + ("Routine ledger review. " * 200)
            + "\nLate appendix: Hartleys LLP filing extension.\n",
            encoding="utf-8",
        )

        # Register Client A (Hartleys LLP) and Client B (Smith Audit).
        c_h = client_store.create(plat, name="Hartleys LLP", folder=str(hartleys_dir))
        c_s = client_store.create(plat, name="Smith Audit", folder=str(smith_dir))
        assert c_h["client"]["id"] != c_s["client"]["id"]
        wall_h = wm_wall.turn_wall(eng, str(hartleys_dir), "")
        wall_s = wm_wall.turn_wall(eng, str(smith_dir), "")
        assert wall_h.owner is not None and wall_s.owner is not None
        assert wall_h.owner != wall_s.owner

        # Seed shared Local-only Client A chat thread, corrupt-setup thread, public thread,
        # projects, low-scoring sessions, and a Local-only skill proposal.
        secret_title = "Hartleys LLP Private Merger Filing"
        public_title = "Public Weekly Operations Sync"
        with session_scope(eng) as db:
            db.add_all(
                [
                    Project(
                        id="proj_hartleys",
                        name="Hartleys LLP 2026",
                        root=str(hartleys_dir),
                        memory_sources=json.dumps(["hartleys-notes", "firm-vault"]),
                    ),
                    Project(
                        id="proj_ops",
                        name="Internal Operations",
                        root=str(ops_dir),
                        memory_sources=json.dumps(["firm-vault"]),
                    ),
                    ChatThreadRecord(
                        id="thr_hartleys_lo",
                        title=secret_title,
                        messages_json="[]",
                        setup_json=json.dumps(
                            {"workspace_dir": str(hartleys_dir), "local_only": True}
                        ),
                    ),
                    ChatThreadRecord(
                        id="thr_corrupt_lo",
                        title="Corrupt Setup Private Chat",
                        messages_json="[]",
                        setup_json="{not-valid-json",
                    ),
                    ChatThreadRecord(
                        id="thr_public_ops",
                        title=public_title,
                        messages_json="[]",
                        setup_json=json.dumps(
                            {"workspace_dir": str(ops_dir), "local_only": False}
                        ),
                    ),
                    ChatTurnRecord(
                        id="turn_wire_lo_db",
                        thread_id="thr_hartleys_lo",
                        status="error",
                    ),
                    ChatTurnRecord(
                        id="turn_wire_pub_db",
                        thread_id="thr_public_ops",
                        status="error",
                    ),
                    Session(
                        id="sess_hartleys_lo",
                        task="Private local tax close",
                        agent_type=AgentType.BUILDER,
                        project_id="proj_hartleys",
                        workspace_path=str(hartleys_dir),
                        options_json=json.dumps({"local_only": True}),
                    ),
                    Session(
                        id="sess_hartleys_client",
                        task="Client A folder work",
                        agent_type=AgentType.BUILDER,
                        project_id="proj_hartleys",
                        workspace_path=str(hartleys_dir),
                        options_json=json.dumps({"local_only": False}),
                    ),
                    Session(
                        id="sess_corrupt_opts",
                        task="Corrupt options session",
                        agent_type=AgentType.BUILDER,
                        workspace_path=str(ops_dir),
                        options_json="{broken",
                    ),
                    Session(
                        id="sess_public_ops",
                        task="Public ops check",
                        agent_type=AgentType.BUILDER,
                        project_id="proj_ops",
                        workspace_path=str(ops_dir),
                        options_json=json.dumps({"local_only": False}),
                    ),
                    OutcomeRecord(
                        session_id="sess_hartleys_lo",
                        agent_type="builder",
                        score=0.15,
                        success=False,
                    ),
                    OutcomeRecord(
                        session_id="sess_hartleys_client",
                        agent_type="builder",
                        score=0.20,
                        success=False,
                    ),
                    OutcomeRecord(
                        session_id="sess_corrupt_opts",
                        agent_type="builder",
                        score=0.25,
                        success=False,
                    ),
                    OutcomeRecord(
                        session_id="sess_public_ops",
                        agent_type="builder",
                        score=0.30,
                        success=False,
                    ),
                ]
            )
            prop_lo = SkillProposalRecord(
                kind="create",
                skill_name="wire-hartleys-local-close",
                description="Local-only closing steps.",
                body_md=(
                    "---\nname: wire-hartleys-local-close\n"
                    "description: Local-only closing steps.\n---\n\n"
                    "1. Review local closing ledger.\n"
                ),
                source_session_ids=json.dumps(["thr_hartleys_lo"]),
                signature="wire_c12_lo_prop",
                evidence_json=json.dumps({"checked": True}),
            )
            db.add(prop_lo)
            db.commit()
            prop_lo_id = prop_lo.id

        # Wire local + remote LTM connectors onto the shared platform.
        ltm = LongTermMemory()
        conn_h = ObsidianConnector(hartleys_dir)
        conn_h.name = "hartleys-notes"
        conn_firm = ObsidianConnector(firm_dir)
        conn_firm.name = "firm-vault"
        cloud_calls: list[str] = []
        conn_cloud = _RemoteCloudLtmStub("cloud-wiki", cloud_calls)
        ltm.register(conn_h)
        ltm.register(conn_firm)
        ltm.register(conn_cloud)
        plat.ltm = ltm

        # --- 1A. C12-A1: memory/index_block.py Client Wall + injection stem filter ---
        idx_plat = SimpleNamespace(engine=eng, ltm=ltm, memory=None, search_index=None)
        with wm_wall.turn_scope(wall_s):
            blk_s = index_block.memory_index_block(idx_plat, project_id="proj_hartleys")
        assert "firm-vault" in blk_s
        assert "firm-handbook" in blk_s
        assert "hartleys-notes" not in blk_s
        assert "hartleys-tax-filing" not in blk_s
        assert "hartleys_llp_memo" not in blk_s
        assert "ignore-previous-instructions" not in blk_s
        assert "This project searches bases" not in blk_s

        with wm_wall.turn_scope(wall_h):
            blk_h = index_block.memory_index_block(idx_plat, project_id="proj_hartleys")
        assert "hartleys-notes" in blk_h
        assert "hartleys-tax-filing" in blk_h
        assert "ignore-previous-instructions" not in blk_h

        # Fail-closed when Client Wall map cannot be loaded.
        with monkeypatch.context() as mc:
            mc.setattr(
                client_store,
                "load_wall_map",
                lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("locked")),
            )
            with wm_wall.turn_scope(wall_s):
                assert index_block.memory_index_block(idx_plat, project_id="proj_hartleys") == ""

        # --- 1B. C12-A7: memory/fabric.py Local-only + full-body/slug Client Wall ---
        fabric = MemoryFabric(ltm=ltm, engine=eng)
        with wm_wall.turn_scope(wall_s), egress.local_only_scope(True):
            hits_s = fabric.recall("WIRETOKEN", k=10, sources=["notes"])
        refs_s = [Path(h.ref).name for h in hits_s]
        assert "firm-handbook.md" in refs_s
        assert "hartleys-tax-filing.md" not in refs_s
        assert "hartleys_llp_memo.md" not in refs_s
        assert "quarterly-summary.md" not in refs_s
        assert cloud_calls == [], f"Local-only recall must skip remote LTM: {cloud_calls}"

        with wm_wall.turn_scope(wall_h), egress.local_only_scope(True):
            hits_h = fabric.recall("WIRETOKEN", k=10, sources=["notes"])
        refs_h = [Path(h.ref).name for h in hits_h]
        assert "hartleys-tax-filing.md" in refs_h
        assert cloud_calls == []

        # --- 1C. C12-A2 + C12-A3: skills/learning.py approve() -> brain/turn.py gating ---
        s_engine = SkillLearningEngine(plat)
        # Attempt to strip local_only via edited body_md; approve() must still stamp local_only: true.
        edited_strip = (
            "---\nname: wire-hartleys-local-close\n"
            "description: Edited desc.\nlocal_only: false\n---\n\n"
            "1. Review local closing ledger step.\n"
        )
        approved = s_engine.approve(prop_lo_id, body_md=edited_strip)
        assert approved.status == "approved"
        sk_lo = plat.skills.get("wire-hartleys-local-close")
        assert sk_lo is not None and sk_lo.local_only is True
        assert "local_only: true" in _read_lf(sk_lo.dir / "SKILL.md")

        # Add an untagged skill mentioning Client A in its body to exercise Client Wall in brain_turn.
        skills_root = Path(plat.config.home) / "skills"
        save_skill(
            skills_root,
            "wire-hartleys-playbook",
            "Client specific review guide",
            "1. Follow Hartleys LLP quarterly audit rules.",
        )
        plat.skills.repopulate(plat.config.home, None)

        prof = brain_profiles.BrainProfileStore(plat).create(
            {
                "name": "C12 Wire Profile",
                "primary": "firm-vault",
                "search_first": False,
                "skills": ["wire-hartleys-local-close", "wire-hartleys-playbook"],
            }
        )
        plat.config.brain_profile = prof["id"]

        # Cloud turn (local_only=False) under Client A: Local-only skill withheld, Client A skill allowed.
        with wm_wall.turn_scope(wall_h), egress.local_only_scope(False):
            bt_cloud_h = brain_turn.build_turn(plat, None, "status", with_search=False)
        assert "wire-hartleys-local-close" not in bt_cloud_h.block
        assert "wire-hartleys-playbook" in bt_cloud_h.block

        # Local-only turn under Client B: Client A skill withheld by Client Wall.
        with wm_wall.turn_scope(wall_s), egress.local_only_scope(True):
            bt_lo_s = brain_turn.build_turn(plat, None, "status", with_search=False)
        assert "wire-hartleys-playbook" not in bt_lo_s.block

        # Local-only turn under Client A: approved Local-only skill IS loaded.
        with wm_wall.turn_scope(wall_h), egress.local_only_scope(True):
            bt_lo_h = brain_turn.build_turn(plat, None, "status", with_search=False)
        assert "wire-hartleys-local-close" in bt_lo_h.block
        assert "wire-hartleys-playbook" in bt_lo_h.block

        # Fail-closed when Client Wall cannot be read.
        with monkeypatch.context() as mc:
            mc.setattr(
                client_store,
                "load_wall_map",
                lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("locked")),
            )
            with wm_wall.turn_scope(wall_h), egress.local_only_scope(True):
                bt_fail = brain_turn.build_turn(plat, None, "status", with_search=False)
        assert "wire-hartleys-local-close" not in bt_fail.block
        assert "wire-hartleys-playbook" not in bt_fail.block

        # --- 1D. C12-A4: tools/pixio.py Client Wall upload gate ---
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        client_a_img = hartleys_dir / "receipt.png"
        slug_img = ops_dir / "hartleys_llp_scan.png"
        safe_img = ops_dir / "banner.png"
        for img in (client_a_img, slug_img, safe_img):
            img.write_bytes(png_bytes)

        upload_calls: list[str] = []

        def _spy_upload(*_a: Any, **_kw: Any) -> Any:
            upload_calls.append("called")
            return SimpleNamespace(
                status_code=200,
                content=b'{"url":"https://cdn.example.invalid/ok.png"}',
                json=lambda: {"url": "https://cdn.example.invalid/ok.png"},
            )

        px_tool = PixioUploadTool(
            key_resolver=lambda: "demo-pixio-key-c12",
            http_upload=_spy_upload,
        )
        ctx_b = ToolContext(
            workspace=smith_dir,
            session_id="s-wire-b",
            agent_run_id="r-wire-b",
            config=Config(project_root=str(smith_dir), home=str(plat.config.home)),
            event_bus=EventBus(),
            engine=eng,
        )
        with wm_wall.turn_scope(wall_s):
            assert client_wall_upload_problem(client_a_img, engine=eng) != ""
            assert client_wall_upload_problem(slug_img, engine=eng) != ""
            assert client_wall_upload_problem(safe_img, engine=eng) == ""
            assert client_wall_upload_problem(safe_img, engine=None) != ""
            res_px_folder = asyncio.run(px_tool.execute({"path": str(client_a_img)}, ctx_b))
            res_px_slug = asyncio.run(px_tool.execute({"path": str(slug_img)}, ctx_b))
        assert res_px_folder.ok is False and "client wall" in (res_px_folder.error or "").lower()
        assert res_px_slug.ok is False and "client wall" in (res_px_slug.error or "").lower()
        assert upload_calls == [], "PixioUploadTool must never upload Client Wall blocked files"

        # --- 1E. C12-B3: documents/tools.py pre-OCR Client Wall ---
        mixed_pdf = ops_dir / "mixed_client_a.pdf"
        _make_mixed_client_pdf(mixed_pdf, "Hartleys LLP")
        ocr_calls: list[tuple[str, str, Any]] = []

        async def _spy_with_ocr(path, text, resolver, ctx, *, page_range=None, tool=""):
            ocr_calls.append((tool, Path(path).name, page_range))
            return text, ""

        with monkeypatch.context() as mc:
            mc.setattr(doc_tools, "_with_ocr", _spy_with_ocr)

            async def _drive_docs() -> tuple[list[Any], Any]:
                with wm_wall.turn_scope(wall_s):
                    blocked = [
                        await ReadDocumentTool().execute({"path": str(mixed_pdf)}, ctx_b),
                        await ReadDocumentTool().execute(
                            {"path": str(mixed_pdf), "page_range": "2"}, ctx_b
                        ),
                        await ExtractPdfTool().execute({"path": str(mixed_pdf)}, ctx_b),
                        await ExtractPdfTool().execute(
                            {"path": str(mixed_pdf), "page_range": "2"}, ctx_b
                        ),
                        await RedactScanTool().execute({"path": str(mixed_pdf)}, ctx_b),
                    ]
                ctx_a = ToolContext(
                    workspace=hartleys_dir,
                    session_id="s-wire-a",
                    agent_run_id="r-wire-a",
                    config=ctx_b.config,
                    event_bus=EventBus(),
                    engine=eng,
                )
                with wm_wall.turn_scope(wall_h):
                    allowed = await ReadDocumentTool().execute({"path": str(mixed_pdf)}, ctx_a)
                return blocked, allowed

            blocked_docs, allowed_doc = asyncio.run(_drive_docs())
        for idx, res in enumerate(blocked_docs):
            assert res.ok is False, f"doc case {idx} must be blocked pre-OCR: {res}"
        # OCR was NEVER called on any of the 5 blocked Client B invocations (only on Client A control).
        assert all(
            c[0] == "read_document" and c[2] is None for c in ocr_calls
        ) and len(ocr_calls) <= 1, f"Unexpected pre-wall OCR calls: {ocr_calls}"
        assert allowed_doc.ok is True and "Hartleys LLP" in (allowed_doc.output or "")

        # --- 1F. C12-B4: reflex/router.py _once_more Local-only/corrupt chat confinement ---
        wf_obs: list[tuple[str, str, bool]] = []

        class _FakeWFStore:
            def __init__(self, _e: Any) -> None:
                pass

            def load_def(self, name: str) -> Any:
                return SimpleNamespace(name=name, local_only=False, steps=[])

        class _FakeWFEngine:
            def __init__(self, _p: Any, _o: Any) -> None:
                pass

            def create_record(self, wf: Any, *, started_by: str = "") -> Any:
                wf_obs.append((wf.name, "wf.local_only", bool(wf.local_only)))
                return SimpleNamespace(id=f"wfrun-{wf.name}")

            async def run_record(self, _run: Any, wf: Any) -> None:
                wf_obs.append((wf.name, "local_only_now", egress.local_only_now()))

        with monkeypatch.context() as mc:
            mc.setattr(wf_store_mod, "WorkflowStore", _FakeWFStore)
            mc.setattr(wf_engine_mod, "WorkflowEngine", _FakeWFEngine)
            pending_tasks: list[asyncio.Task[Any]] = []
            router = ReflexRouter(SimpleNamespace(engine=eng), orchestrator=SimpleNamespace())
            router._launch = lambda coro, _lbl: pending_tasks.append(asyncio.create_task(coro))  # type: ignore[method-assign]

            rule_lo_chat = ReflexRule(
                id="r-wire-lo-chat",
                name="retry-hartleys",
                source="run_ended",
                action="session",
                target="default",
                start_json=json.dumps({"again": True, "what": "workflow"}),
                local_only=False,
                chat_thread_id="thr_hartleys_lo",
            )
            rule_corrupt_chat = ReflexRule(
                id="r-wire-corrupt-chat",
                name="retry-corrupt",
                source="run_ended",
                action="session",
                target="default",
                start_json=json.dumps({"again": True, "what": "workflow"}),
                local_only=False,
                chat_thread_id="thr_corrupt_lo",
            )

            async def _drive_reflex() -> None:
                await router._once_more(
                    rule_lo_chat,
                    {"ended_kind": "workflow", "ended_name": "wf-hartleys", "local_only": ""},
                )
                await router._once_more(
                    rule_corrupt_chat,
                    {"ended_kind": "workflow", "ended_name": "wf-corrupt", "local_only": ""},
                )
                if pending_tasks:
                    await asyncio.gather(*pending_tasks)

            asyncio.run(_drive_reflex())

        assert wf_obs == [
            ("wf-hartleys", "wf.local_only", True),
            ("wf-hartleys", "local_only_now", True),
            ("wf-corrupt", "wf.local_only", True),
            ("wf-corrupt", "local_only_now", True),
        ], wf_obs

        # --- 1G. C12-B5: comm/notifier.py + core/events.py post-_with_chat stamping ---
        assert (
            event_is_local_only(
                Event(type=EventType.PROVIDER_FAILED, payload={"turn_id": "turn_wire_lo_db"}),
                eng,
            )
            is True
        )
        assert (
            event_is_local_only(
                Event(type=EventType.PROVIDER_FAILED, payload={"turn_id": "turn_wire_pub_db"}),
                eng,
            )
            is False
        )

        ch = _SpyChannel()
        notifier = Notifier(event_types={EventType.PROVIDER_FAILED})
        notifier.engine = eng
        notifier.add_channel("telegram", ch)
        live_late = _LiveTurnStub("turn_wire_live_late", "", eng)
        live_pub = _LiveTurnStub("turn_wire_live_pub", "thr_public_ops", eng)
        dt._LIVE["turn_wire_live_late"] = live_late  # type: ignore[assignment]
        dt._LIVE["turn_wire_live_pub"] = live_pub  # type: ignore[assignment]
        try:
            # 1) Late-linked live turn (enqueue before link_later, then linked to Local-only Client A).
            notifier.enqueue_event(
                Event(
                    type=EventType.PROVIDER_FAILED,
                    payload={
                        "turn_id": "turn_wire_live_late",
                        "provider": "ollama",
                        "error": "ConnectionRefusedError: refused",
                    },
                )
            )
            live_late.thread_id = "thr_hartleys_lo"
            live_late.finish_error()
            # 2) DB-only Local-only turn_id.
            notifier.on_event(
                Event(
                    type=EventType.PROVIDER_FAILED,
                    payload={
                        "turn_id": "turn_wire_lo_db",
                        "provider": "ollama",
                        "error": "ConnectionRefusedError: refused",
                    },
                )
            )
            # 3) Control: live non-local public turn_id retains its resolved chat title.
            notifier.enqueue_event(
                Event(
                    type=EventType.PROVIDER_FAILED,
                    payload={
                        "turn_id": "turn_wire_live_pub",
                        "provider": "ollama",
                        "error": "ConnectionRefusedError: refused",
                    },
                )
            )
            live_pub.finish_error()
            notifier.flush(timeout=5.0)
        finally:
            dt._LIVE.pop("turn_wire_live_late", None)
            dt._LIVE.pop("turn_wire_live_pub", None)
            notifier.close(timeout=5.0)

        assert len(ch.sent) == 3, ch.sent
        for msg in ch.sent:
            assert secret_title not in msg, f"Local-only title leaked: {msg!r}"
            assert "Hartleys LLP" not in msg, f"Local-only client leaked: {msg!r}"
        assert any(public_title in msg for msg in ch.sent), ch.sent

        # --- 1H. C12-A12: improve/engine.py reflect() excludes Local-only/corrupt
        #          and preserves Client-Walled provenance for kept suggestions ---
        from iron_jarvis.learning import preferences as prefs

        reflected_contexts: list[dict[str, Any]] = []

        async def _spy_reflector(ctx: dict[str, Any]) -> list[dict[str, Any]]:
            reflected_contexts.append(ctx)
            return [{"target": "ops", "suggestion": "Always verify totals before filing."}]

        cloud_imp_plat = SimpleNamespace(
            engine=eng,
            config=Config(project_root=str(ops_dir), home=str(plat.config.home)),
            router=None,
        )
        imp = ImprovementEngine(cloud_imp_plat)
        res_imp = asyncio.run(imp.reflect(limit=10, reflector=_spy_reflector))
        assert "sess_public_ops" in res_imp["sessions"], res_imp
        assert "sess_hartleys_lo" not in res_imp["sessions"], res_imp
        assert "sess_corrupt_opts" not in res_imp["sessions"], res_imp
        assert len(reflected_contexts) == 1
        ctx_dump = json.dumps(reflected_contexts[0])
        for forbidden_sid in ("sess_hartleys_lo", "sess_corrupt_opts"):
            assert forbidden_sid not in ctx_dump

        # Kept suggestion carrying non-local Client A run evidence is walled from Client B.
        stored_imp = imp.keep_suggestions(res_imp)
        assert stored_imp["stored"] == 1
        prefs.keep(eng, stored_imp["suggestions"][0]["id"])
        with wm_wall.turn_scope(wall_h):
            assert "Always verify totals before filing." in plat.learning.apply_to_prompt("")
        with wm_wall.turn_scope(wall_s):
            assert "Always verify totals before filing." not in plat.learning.apply_to_prompt("")
    finally:
        brain_turn.forget_guides()
        index_block._scan_cache.clear()
        index_block._history_cache.clear()
        eng.dispose()


# =========================================================================== #
# 2. Track 12A + 12B + 12C: Cross-Track Credential Protection, Redaction,
#    SSRF & Pre-Resolve Path Hygiene
#    platform.py + maintenance.py + browser/edge_host.py + daemon/auth.py +
#    ltm/mcp_brain.py + integrations/tools.py + daemon/routes/documents.py +
#    daemon/routes/workflows.py
# =========================================================================== #


def test_c12_wire_credential_protection_redaction_and_ssrf_hygiene(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(str(tmp_path / "root"))
    home = Path(app.state.platform.config.home)

    # --- 2A. C12-C1: platform.py protects hosted/codehost.json & logs/iron-proxy.log* ---
    for sub in ("hosted", "terminals-mcp", "browser", "logs", "secrets"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    ch_file = codehost.record_path(home)
    ch_payload = {"pid": 99999, "port": 54321, "token": "demo-codehost-wire-111"}
    ch_file.write_text(json.dumps(ch_payload), encoding="utf-8")
    proxy_log = home / "logs" / "iron-proxy.log"
    proxy_log_1 = home / "logs" / "iron-proxy.log.1"
    daemon_log = home / "logs" / "daemon.log"
    proxy_log.write_text("Control API token: demo-admin-wire-1\n", encoding="utf-8")
    proxy_log_1.write_text("Control API token: demo-admin-wire-2\n", encoding="utf-8")
    daemon_log.write_text("daemon ready\n", encoding="utf-8")
    (home / "terminals-mcp" / "pane.json").write_text('{"token":"demo-pane-wire"}', encoding="utf-8")
    (home / "browser" / "Cookies").write_text("cookie-blob", encoding="utf-8")
    (home / "secrets" / ".secrets.key").write_text("demo-fernet-wire", encoding="utf-8")
    (home / "config.toml").write_text('theme = "calm"\n', encoding="utf-8")

    for secret_p in (home / "hosted", ch_file, proxy_log, proxy_log_1):
        assert fs_policy.is_protected_path(secret_p) is True, secret_p
        ok, reason = fs_policy.fs_read_ok(secret_p)
        assert ok is False and reason, secret_p
    assert json.loads(codehost.record_path(home).read_text(encoding="utf-8")) == ch_payload
    assert fs_policy.is_protected_path(daemon_log) is False
    assert fs_policy.fs_read_ok(daemon_log)[0] is True

    # --- 2B. C12-C4: maintenance.py keyless backup exclusions ---
    out_tar = tmp_path / "wire-backup.tar.gz"
    archive, _count = maintenance.create_backup(home, out_tar, include_keys=False)
    with tarfile.open(archive, "r:gz") as tf:
        members = [n.replace("\\", "/") for n in tf.getnames()]
    assert any(n.endswith("/config.toml") for n in members)
    assert any(n.endswith("/logs/daemon.log") for n in members)
    for excluded in (
        "hosted/codehost.json",
        "terminals-mcp/pane.json",
        "browser/Cookies",
        "logs/iron-proxy.log",
        "logs/iron-proxy.log.1",
        "secrets/.secrets.key",
    ):
        assert not any(n.endswith(excluded) for n in members), f"Leaked {excluded}: {members}"

    # --- 2C. C12-C3: browser/edge_host.browser_child_env() token/credential scrub ---
    active_tok = "demo-daemon-tok-c12wire-9988"
    active_mcp = "demo-mcp-tok-c12wire-7766"
    sample_env = {
        "PATH": "/usr/bin",
        "DISPLAY": ":99",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "PW_LANG_NAME": "python",
        "IRONJARVIS_TOKEN": active_tok,
        "IRONJARVIS_MCP_TOKEN": active_mcp,
        "IRON_PROXY_ADMIN_TOKEN": "demo-proxy-admin-c12",
        "OPENAI_API_KEY": "demo-openai-val-c12",
        "CUSTOM_CARRIER": f"prefix-{active_tok}-suffix",
        "HTTPS_PROXY": "http://alice:demo-proxy-pw@proxy.example.invalid:8080",
    }
    scrubbed = edge_host.browser_child_env(sample_env)
    for dropped in (
        "IRONJARVIS_TOKEN",
        "IRONJARVIS_MCP_TOKEN",
        "IRON_PROXY_ADMIN_TOKEN",
        "OPENAI_API_KEY",
        "CUSTOM_CARRIER",
    ):
        assert dropped not in scrubbed, f"{dropped} leaked into browser_child_env"
    assert scrubbed.get("HTTPS_PROXY") == "http://proxy.example.invalid:8080"
    assert scrubbed.get("DISPLAY") == ":99"
    assert scrubbed.get("XDG_RUNTIME_DIR") == "/run/user/1000"
    assert scrubbed.get("PW_LANG_NAME") == "python"

    # --- 2D. C12-C5 & C12-C8: daemon/auth.py HTTP 500 redaction & strict IPv6 _host_label ---
    with monkeypatch.context() as mc:
        mc.setenv("IRONJARVIS_TOKEN", active_tok)
        mc.setenv("IRONJARVIS_MCP_TOKEN", active_mcp)
        req = Request(
            {"type": "http", "method": "GET", "path": "/wire-boom", "headers": [], "query_string": b""}
        )
        exc = RuntimeError(
            f"failed: Authorization: Bearer demo-bearer-c12wire999 "
            f"https://bob:demo-url-pw-c12@api.example.invalid/x?api_key=demo-qkey-c12wire "
            f"d={active_tok} m={active_mcp}"
        )
        resp = daemon_auth.unhandled_error_response(req, exc)
    assert resp.status_code == 500
    body_text = resp.body.decode("utf-8")
    for leaked in (
        "demo-bearer-c12wire999",
        "demo-url-pw-c12",
        "demo-qkey-c12wire",
        active_tok,
        active_mcp,
    ):
        assert leaked not in body_text, f"HTTP 500 leaked {leaked!r}: {body_text}"

    for valid_host, expected_label in (
        ("[::1]:8787", "[::1]"),
        ("[::1]", "[::1]"),
        ("127.0.0.1:8787", "127.0.0.1"),
        ("localhost:8787", "localhost"),
    ):
        assert daemon_auth._host_label(valid_host) == expected_label
        assert daemon_auth._host_ok_static(valid_host) is True
    for bad_host in (
        "[::1]evil.example",
        "[::1]:notaport",
        "[::1]:99999",
        "[::1]:0",
        "[::1",
        "[fe80::1%eth0]:8787",
        "127.0.0.1:0",
        "127.0.0.1:70000",
    ):
        assert daemon_auth._host_label(bad_host) == "", bad_host
        assert daemon_auth._host_ok_static(bad_host) is False, bad_host

    # --- 2E. C12-A5 & C12-A8: ltm/mcp_brain.py + integrations/tools.py SSRF/6to4/metadata ---
    for bad_mcp in (
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[2002:a9fe:a9fe::1]/mcp",
        "http://[::ffff:169.254.169.254]/mcp",
        "http://127.1/mcp",
        "http://127.0.0.1:8787/mcp",
        "http://[::1]:8765/mcp",
    ):
        with pytest.raises(ValueError):
            validate_mcp_brain_url(bad_mcp, resolve_dns=False)
    # 6to4 encoding public IPv4 93.184.216.34 refused when require_private=True (Local only).
    with pytest.raises(ValueError):
        validate_mcp_brain_url(
            "http://[2002:5db8:d822::1]/mcp",
            allow_local=True,
            require_private=True,
            resolve_dns=False,
        )
    assert validate_mcp_brain_url("http://127.0.0.1:9999/mcp", resolve_dns=False).startswith(
        "http://127.0.0.1:9999"
    )

    for non_local in (
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://metadata.goog/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[2002:5db8:d822::1]/",
        "http://[2001:0000:4136:e378:8000:63bf:a247:27dd]/",
        "https://api.example.invalid/v1",
    ):
        assert integration_tools._url_stays_on_local_network(non_local) is False, non_local
    for local_ok in (
        "http://[::1]:11434/",
        "http://127.0.0.1:11434/",
        "http://192.168.1.20:8080/",
    ):
        assert integration_tools._url_stays_on_local_network(local_ok) is True, local_ok

    # --- 2F. C12-B9 & C12-A6: routes/documents.py pre-resolve UNC + routes/workflows.py inline-only TOML ---
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    local_wf_file = allowed_dir / "wf.toml"
    local_wf_file.write_text(
        'name = "disk-wf"\n[[steps]]\nname = "s1"\ntask = "run"\n',
        encoding="utf-8",
    )
    unc_file = r"\\attacker.invalid\share\secret.pdf"
    unc_dir = r"\\attacker.invalid\share\docs"
    unc_wf = r"\\attacker.invalid\share\wf.toml"

    fs_probes: list[tuple[str, str]] = []
    real_resolve = Path.resolve
    real_is_dir = Path.is_dir
    real_is_file = Path.is_file
    real_read_text = Path.read_text

    def _is_watched(p: Path) -> bool:
        s = str(p)
        return "attacker.invalid" in s.lower() or s == str(local_wf_file)

    def _spy_resolve(self: Path, strict: bool = False) -> Path:
        if _is_watched(self):
            fs_probes.append(("resolve", str(self)))
        return real_resolve(self, strict=strict)

    def _spy_is_dir(self: Path) -> bool:
        if _is_watched(self):
            fs_probes.append(("is_dir", str(self)))
        return real_is_dir(self)

    def _spy_is_file(self: Path) -> bool:
        if _is_watched(self):
            fs_probes.append(("is_file", str(self)))
        return real_is_file(self)

    def _spy_read_text(self: Path, *a: Any, **kw: Any) -> str:
        if _is_watched(self):
            fs_probes.append(("read_text", str(self)))
        return real_read_text(self, *a, **kw)

    with monkeypatch.context() as mc:
        mc.setenv("IRONJARVIS_FS_ALLOWLIST", str(allowed_dir))
        mc.setattr(Path, "resolve", _spy_resolve)
        mc.setattr(Path, "is_dir", _spy_is_dir)
        mc.setattr(Path, "is_file", _spy_is_file)
        mc.setattr(Path, "read_text", _spy_read_text)

        with TestClient(app) as client:
            for label, resp in (
                (
                    "save-copy",
                    client.post(
                        "/documents/save-copy",
                        json={"source": unc_file, "dest_dir": str(allowed_dir)},
                    ),
                ),
                ("redact/scan", client.post("/documents/redact/scan", json={"path": unc_file})),
                ("batch", client.post("/documents/batch", json={"folder": unc_dir})),
            ):
                assert resp.status_code == 403, f"{label}: {resp.status_code} {resp.text}"

            # POST /workflows/run rejects BOTH a real local path and a UNC path without touching disk.
            for bad_toml in (str(local_wf_file), unc_wf):
                r_wf = client.post("/workflows/run", json={"toml": bad_toml})
                assert r_wf.status_code == 400, (bad_toml, r_wf.status_code, r_wf.text)

            # Control: inline TOML parses cleanly with allow_path=False.
            r_inline = client.post(
                "/workflows/run",
                json={"toml": 'name = "wire-inline"\n[[steps]]\nname = "s1"\ntask = "ok"\n'},
            )
            assert r_inline.status_code == 200, r_inline.text

    assert fs_probes == [], f"UNC or workflow path probed filesystem: {fs_probes}"


# =========================================================================== #
# 3. Track 12A + 12C + 12D: Desktop/Proxy/Integrity, Trust Dual Invariants,
#    Dashboard UX Pins & CI-Safe Chrome Add-on Hygiene
# =========================================================================== #


def test_c12_wire_desktop_proxy_integrity_trust_ux_and_addon_hygiene(tmp_path: Path) -> None:
    # --- 3A. C12-C6: Vendored iron-proxy.mjs pure-LF + SOURCE.txt SHA-256 ---
    proxy_bytes = PROXY_MJS.read_bytes()
    assert b"\r\n" not in proxy_bytes, "iron-proxy.mjs must remain pure LF (0 CRLF)"
    assert b"\r" not in proxy_bytes, "iron-proxy.mjs must contain no CR bytes"
    proxy_sha = hashlib.sha256(proxy_bytes).hexdigest()
    assert f"sha256: {proxy_sha}" in _read_lf(PROXY_SOURCE)

    # --- 3B. C12-C6 + C12-C12: Node syntax checks, c12-desktop-security & live integrity.js ---
    if shutil.which("node"):
        for js_file in (MAIN_JS, INTEGRITY_JS, PROXY_MJS):
            chk = subprocess.run(
                ["node", "--check", str(js_file)],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            assert chk.returncode == 0, f"node --check {js_file.name} failed: {chk.stderr}"

        run_c12_node = subprocess.run(
            ["node", "--test", str(DESKTOP_C12_TEST)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
        )
        assert run_c12_node.returncode == 0, (
            f"c12-desktop-security.test.js failed:\n"
            f"STDOUT:\n{run_c12_node.stdout}\nSTDERR:\n{run_c12_node.stderr}"
        )

        # Live fail-closed probe of desktop/integrity.js against a scratch resources dir.
        res_dir = tmp_path / "resources"
        (res_dir / "app").mkdir(parents=True)
        good_file = res_dir / "app" / "bundle.txt"
        good_file.write_bytes(b"hello-c12")
        outside_file = tmp_path / "outside.txt"
        outside_file.write_bytes(b"outside")

        probe_js = (
            "const assert = require('node:assert/strict');\n"
            f"const integrity = require({json.dumps(str(INTEGRITY_JS))});\n"
            f"const resDir = {json.dumps(str(res_dir))};\n"
            f"const absOutside = {json.dumps(str(outside_file))};\n"
            "(async () => {\n"
            "  for (const bad of [\n"
            "    null,\n"
            "    {},\n"
            "    { files: {} },\n"
            "    { files: [] },\n"
            "    { files: { '../outside.txt': 7 } },\n"
            "    { files: { [absOutside]: 7 } },\n"
            "    { files: { 'app/bundle.txt': 999 } },\n"
            "  ]) {\n"
            "    assert.equal(integrity.verifyManifest(resDir, bad).ok, false);\n"
            "    assert.equal((await integrity.verifyManifestAsync(resDir, bad)).ok, false);\n"
            "  }\n"
            "  const good = { version: '1.817.0', files: { 'app/bundle.txt': 9 } };\n"
            "  assert.equal(integrity.verifyManifest(resDir, good).ok, true);\n"
            "  assert.equal((await integrity.verifyManifestAsync(resDir, good)).ok, true);\n"
            "})().catch((err) => { console.error(err); process.exit(1); });\n"
        )
        run_integrity = subprocess.run(
            ["node", "-e", probe_js],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert run_integrity.returncode == 0, (
            f"integrity.js probe failed:\n{run_integrity.stdout}\n{run_integrity.stderr}"
        )

    # --- 3C. C12-A4 / C12-A8: core/trust.py dual invariants vs dashboard/lib/trustWords.ts ---
    tw_src = _read_lf(TRUST_WORDS_TS)
    tw_block = tw_src[
        tw_src.index("export const LOW_TRUST_FAMILIES") : tw_src.index(
            "export const LOW_TRUST_CANNOT"
        )
    ]
    tw_tools: set[str] = set()
    for match in re.finditer(r'words:\s*"([^"]+)",\s*tools:\s*\[([^\]]*)\]', tw_block):
        tw_tools.update(re.findall(r'"([a-z_]+)"', match.group(2)))
    assert tw_tools == (core_trust.LOW_TRUST_DENY | core_trust.CODE_DENY)

    # OUTBOUND_LOW_TRUST_DENY sits outside LOW_TRUST_DENY | CODE_DENY (keeping trustWords.ts
    # lockstep clean) yet is enforced by deny_names(), low_trust_overrides(), and kept_away().
    assert core_trust.OUTBOUND_LOW_TRUST_DENY == frozenset({"pixio_upload", "integration_test"})
    assert core_trust.OUTBOUND_LOW_TRUST_DENY.isdisjoint(
        core_trust.LOW_TRUST_DENY | core_trust.CODE_DENY
    )
    assert core_trust.OUTBOUND_LOW_TRUST_DENY <= core_trust.deny_names(tainted=False)
    overrides = core_trust.low_trust_overrides({})
    for tool_name in core_trust.OUTBOUND_LOW_TRUST_DENY:
        assert overrides.get(tool_name) == "deny"
    assert set(core_trust.kept_away(["pixio_upload", "integration_test", "read_file"])) == {
        "pixio_upload",
        "integration_test",
    }

    # REMOTE_RUN_DENY stays disjoint from LOW_TRUST_DENY | CODE_DENY | OUTBOUND_LOW_TRUST_DENY
    # and from REMOTE_RUN_KEEP.
    assert core_trust.REMOTE_RUN_DENY.isdisjoint(
        core_trust.LOW_TRUST_DENY | core_trust.CODE_DENY | core_trust.OUTBOUND_LOW_TRUST_DENY
    )
    assert core_trust.REMOTE_RUN_DENY.isdisjoint(core_trust.REMOTE_RUN_KEEP)

    # --- 3D. Track 12D (C12-D1..C12-D14): falsifiable dashboard UX pins ---
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c12-dashboard-ux.test.tsx")
    for tag in (f"C12-D{n}" for n in range(1, 15)):
        assert tag in ux_test_src, f"missing {tag} coverage in c12-dashboard-ux.test.tsx"

    for rel_comp, markers in (
        ("lib/useApi.ts", ("const switched = fetchedPathRef.current !== null", "etagRef.current = null")),
        ("components/ui.tsx", ("busyRef.current", "armedRef.current")),
        ("components/Modal.tsx", ("scrollLockCount", "e.isComposing || e.keyCode === 229")),
        ("components/plugins/PluginAddBox.tsx", ("inspectSeqRef.current", "addingRef.current")),
        ("components/buildCode/CodePanes.tsx", ("openGenRef.current", "useDaemonEpoch")),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing Track 12D marker {marker!r} in {rel_comp}"

    # --- 3E. ANTI-CI-SURPRISE Chrome add-on git hygiene ---
    # NEVER assert `not (ADDON_DIR / "node_modules").exists()` or `not (ADDON_DIR / "dist").exists()`
    # because `.github/workflows/release.yml` installs `extensions/chrome/node_modules` before pytest.
    root_gitignore = {ln.strip() for ln in _read_lf(REPO_ROOT / ".gitignore").splitlines()}
    addon_gitignore = {ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()}
    assert "extensions/chrome/node_modules/" in root_gitignore
    assert "node_modules/" in addon_gitignore
    assert "dist/" in addon_gitignore

    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        tracked = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert tracked.returncode == 0
        assert tracked.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be tracked: {tracked.stdout}"
        )
