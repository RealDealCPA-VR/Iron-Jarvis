"""Focused regression tests for Phase 1 Audit Connections C7 & C8.

C7:
  (a) 75 MiB file size limit in FileSearchService (with 8 KB NUL sniff for binaries)
  (b) FileSearch drive listing deduplicated onto fsbrowser.browser.drives
  (c) BatchDocumentsTool subfolder recursion (default recursive=True, opt-out recursive=False)
  (d) config.search_roots + confirmed Client folders in filesearch/defaults & search/unified
      (strictly respecting workmap.clients.wall.may_tell when a Client Wall applies)

C8:
  (a) providers/forecast.select_interactive_account (via forecast.assess) wired into
      unpinned multi-account interactive leasing in platform.py
  (b) _one_shot_complete (daemon/app.py) and _auto_route classifier (platform.py)
      routed through ModelRouter.complete for real token/cost accounting,
      circuit breakers, and PROVIDER_HOLD enforcement
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core import userdirs
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents.tools import document_tools
from iron_jarvis.eval import call_ledger
from iron_jarvis.filesearch.defaults import (
    KIND_ADDED,
    KIND_CLIENT,
    FolderPlan,
    search_folders,
)
from iron_jarvis.filesearch.service import (
    MAX_FILE_BYTES,
    FileSearchService,
    SearchNotes,
    list_drives,
)
from iron_jarvis.iron_proxy import pin as ip_pin
from iron_jarvis.iron_proxy.service import PICK_PROFILE_FEATURE
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import forecast as F
from iron_jarvis.providers import hold as provider_hold
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.search import unified
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workmap.clients import TurnWall, store as client_store, wall
from iron_jarvis.workmap.models import (
    CLIENT_CONFIRMED,
    CLIENT_FOLDER_ADDED,
    WorkClient,
    WorkClientFolder,
)


# --------------------------------------------------------------------------- #
# C7(a): 75 MiB file size limit + safe binary sniffing
# --------------------------------------------------------------------------- #


def test_c7_filesearch_75mb_limit_searches_large_docs_and_skips_huge_binaries(
    tmp_path: Path, monkeypatch
):
    assert MAX_FILE_BYTES == 75 * 1024 * 1024

    root = tmp_path / "tax_client"
    root.mkdir()

    # 1. >1 MB (2.1 MB) text/CSV file is NOW searched (was silently skipped at 1 MB).
    big_csv = root / "general_ledger_2025.csv"
    big_csv.write_text(
        "row,amount\n" + ("1,100.00\n" * 240_000) + "K1-PARTNER-1065,42500.00\n",
        encoding="utf-8",
    )
    assert big_csv.stat().st_size > 2 * 1024 * 1024

    # 2. >1 MB PDF document path is handed directly to documents.extract_text.
    big_pdf = root / "form_1065_packet.pdf"
    big_pdf.write_bytes(b"%PDF-1.7\n" + (b"0" * (2 * 1024 * 1024)))
    extracted_paths: list[Path] = []

    import iron_jarvis.documents as docs_pkg

    def fake_extract(p: Path) -> str:
        extracted_paths.append(Path(p))
        return "Schedule K-1 Ordinary Business Income K1-PARTNER-1065"

    monkeypatch.setattr(docs_pkg, "extract_text", fake_extract)

    # 3. >75 MB file is rejected and counted in notes.oversize with "75 MB".
    too_big = root / "huge_export.log"
    with open(too_big, "wb") as fh:
        fh.seek(MAX_FILE_BYTES)
        fh.write(b"K1-PARTNER-1065\n")
    assert too_big.stat().st_size > MAX_FILE_BYTES

    # 4. Large NUL-containing binary is silently skipped after opening sniff.
    big_bin = root / "scan_archive.bin"
    big_bin.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00" + (b"\x00" * (3 * 1024 * 1024)) + b"K1-PARTNER-1065")

    notes = SearchNotes()
    hits = FileSearchService([root]).search_content("K1-PARTNER-1065", notes=notes)
    hit_names = {Path(h["path"]).name for h in hits}

    assert hit_names == {"general_ledger_2025.csv", "form_1065_packet.pdf"}
    assert big_pdf in extracted_paths
    assert notes.oversize == 1
    assert notes.unreadable == 0
    assert "75 MB" in notes.note()


# --------------------------------------------------------------------------- #
# C7(b): list_drives deduplicated onto fsbrowser.browser.drives
# --------------------------------------------------------------------------- #


def test_c7_list_drives_reuses_fsbrowser_drives_unc_mappings_and_badges(
    tmp_path: Path, monkeypatch
):
    docs = tmp_path / "Documents"
    docs.mkdir()
    monkeypatch.setattr(userdirs, "documents_dir", lambda: docs)

    import iron_jarvis.fsbrowser.browser as browser_mod

    fake_drives = [
        {"path": str(tmp_path), "label": "C:", "kind": "local"},
        {"path": r"\\fileserver\tax-clients", "label": "S: (network)", "kind": "network"},
    ]
    monkeypatch.setattr(browser_mod, "drives", lambda: list(fake_drives))

    got = list_drives()
    assert {"path": r"\\fileserver\tax-clients", "label": "S: (network)", "kind": "network"} in got
    assert {"path": str(tmp_path), "label": "C:", "kind": "local"} in got
    assert {"path": str(docs), "label": "Documents"} in got


# --------------------------------------------------------------------------- #
# C7(c): BatchDocumentsTool subfolder recursion
# --------------------------------------------------------------------------- #


class _ScriptedRouter:
    def __init__(self, replies: list[str], provider: str = "anthropic"):
        self.replies = list(replies)
        self.provider = provider
        self.calls: list[tuple[str, str]] = []

    async def complete(self, *, system, messages, tools, task_class=None, **kw):
        self.calls.append((system, messages[0].content))
        item = self.replies.pop(0)
        return RouteResult(LLMResponse(text=item), self.provider, "test-model")


def _ext_json(summary: str) -> str:
    return json.dumps(
        {
            "summary": summary,
            "facts": [f"fact: {summary}"],
            "entities": {"people": [], "orgs": [], "dates": [], "amounts": []},
            "figures": [],
        }
    )


async def test_c7_batch_documents_recurses_nested_client_subfolders_and_opt_out(tmp_path: Path):
    client_dir = tmp_path / "Hartleys"
    (client_dir / "2025" / "K-1s").mkdir(parents=True)
    (client_dir / "2025" / "Bank Statements").mkdir(parents=True)
    (client_dir / ".git").mkdir()
    (client_dir / "node_modules").mkdir()

    (client_dir / "top_note.txt").write_text("Top level memo", encoding="utf-8")
    (client_dir / "2025" / "K-1s" / "acme_k1.txt").write_text("Acme K-1 income $50,000", encoding="utf-8")
    (client_dir / "2025" / "Bank Statements" / "chase_jan.txt").write_text("Ending balance $12,000", encoding="utf-8")
    # Ignored files / dirs
    (client_dir / ".git" / "config.txt").write_text("git internal", encoding="utf-8")
    (client_dir / "node_modules" / "pkg.txt").write_text("dep", encoding="utf-8")
    (client_dir / "2025" / "K-1s" / "~$temp_lock.txt").write_text("lock", encoding="utf-8")

    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(
        workspace=ws, session_id="s1", agent_run_id="r1", config=None, event_bus=None, engine=None
    )

    router = _ScriptedRouter(
        [
            _ext_json("Chase Jan statement"),
            _ext_json("Acme K-1"),
            _ext_json("Top memo"),
            "# Client 2025 Summary\n\n- All three documents processed",
        ]
    )
    tool = next(t for t in document_tools(router_resolver=lambda: router) if t.name == "batch_documents")

    # Default: recursive=True processes nested subfolders and ignores .git / node_modules / ~$
    res = await tool.execute({"folder": str(client_dir), "output": "docx"}, ctx)
    assert res.ok, res.error
    assert res.data["processed"] == 3
    assert res.data["cached"] == 0
    assert res.data["failed"] == []
    assert len(res.data["deliverables"]) == 1

    # Re-run resumes from content-hash cache (only synthesis call made).
    router2 = _ScriptedRouter(["# Client 2025 Summary\n\n- Resumed"])
    tool2 = next(t for t in document_tools(router_resolver=lambda: router2) if t.name == "batch_documents")
    res2 = await tool2.execute({"folder": str(client_dir), "output": "docx"}, ctx)
    assert res2.ok, res2.error
    assert res2.data["processed"] == 0
    assert res2.data["cached"] == 3
    assert len(router2.calls) == 1

    # Opt-out: recursive=False stays top-level only and reports the subfolder as skipped.
    ws_flat = tmp_path / "ws_flat"
    ws_flat.mkdir()
    ctx_flat = ToolContext(
        workspace=ws_flat, session_id="s2", agent_run_id="r2", config=None, event_bus=None, engine=None
    )
    router3 = _ScriptedRouter([_ext_json("Top only"), "# Flat Summary\n\n- Top only"])
    tool3 = next(t for t in document_tools(router_resolver=lambda: router3) if t.name == "batch_documents")
    res3 = await tool3.execute({"folder": str(client_dir), "output": "docx", "recursive": False}, ctx_flat)
    assert res3.ok, res3.error
    assert res3.data["processed"] == 1
    assert any("subfolder" in s["reason"] for s in res3.data["skipped"])


# --------------------------------------------------------------------------- #
# C7(d): search_roots + confirmed Client folders (with Client Wall)
# --------------------------------------------------------------------------- #


def _seed_confirmed_client(engine, cid: str, name: str, folder: Path) -> None:
    from iron_jarvis.workmap import keys

    with session_scope(engine) as db:
        db.add(
            WorkClient(
                id=cid,
                name=name,
                name_key=name.lower(),
                signature=name.lower(),
                status=CLIENT_CONFIRMED,
            )
        )
        db.add(
            WorkClientFolder(
                folder_key=keys.folder_key(str(folder)),
                client_id=cid,
                folder=str(folder),
                how=CLIENT_FOLDER_ADDED,
            )
        )
        db.commit()
    client_store.bump_version()


def test_c7_defaults_and_unified_include_search_roots_and_clients_with_wall(
    tmp_path: Path, monkeypatch
):
    docs = tmp_path / "Documents"
    docs.mkdir()
    monkeypatch.setattr(userdirs, "documents_dir", lambda: docs)

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    chat_dir = tmp_path / "chat-files"
    chat_dir.mkdir()
    platform.config.chat_files_root = str(chat_dir)

    extra_root = tmp_path / "TaxArchive"
    extra_root.mkdir()
    (extra_root / "archive_2025_summary.txt").write_text("archive", encoding="utf-8")
    platform.config.search_roots = [str(extra_root)]

    hartleys = tmp_path / "Clients" / "Hartleys"
    vance = tmp_path / "Clients" / "Vance"
    hartleys.mkdir(parents=True)
    vance.mkdir(parents=True)
    (hartleys / "hartleys_2025_return.txt").write_text("hartleys return", encoding="utf-8")
    (vance / "vance_2025_return.txt").write_text("vance return", encoding="utf-8")

    _seed_confirmed_client(platform.engine, "client_hartleys0001", "Hartleys", hartleys)
    _seed_confirmed_client(platform.engine, "client_vance0000002", "Vance", vance)

    # 1. Owner screen (Ctrl+K GET /search/all) sees search_roots AND all confirmed clients.
    client = TestClient(app)
    r_arch = client.get("/search/all", params={"q": "archive summary"}).json()
    assert [f["title"] for f in r_arch["files"]] == ["archive_2025_summary.txt"]

    r_hart = client.get("/search/all", params={"q": "hartleys return"}).json()
    assert [f["title"] for f in r_hart["files"]] == ["hartleys_2025_return.txt"]

    r_vance = client.get("/search/all", params={"q": "vance return"}).json()
    assert [f["title"] for f in r_vance["files"]] == ["vance_2025_return.txt"]

    # 2. filesearch/defaults.search_folders includes search_roots and confirmed clients.
    folders = search_folders(platform.config, platform.engine)
    by_kind = {(f.kind, f.path) for f in folders}
    assert (KIND_ADDED, extra_root.resolve()) in by_kind
    assert (KIND_CLIENT, hartleys.resolve()) in by_kind
    assert (KIND_CLIENT, vance.resolve()) in by_kind

    # 3. Under Hartleys' Client Wall, Vance's folder and files are strictly walled out
    #    in BOTH filesearch/defaults (including FolderPlan cache) AND search/unified!
    plan = FolderPlan(platform.config, platform.engine)
    with wall.owner_screen():
        owner_paths = set(plan.search())
    assert hartleys.resolve() in owner_paths and vance.resolve() in owner_paths

    hartleys_turn = wall.turn_wall(platform.engine, str(hartleys), "review 2025 return")
    with wall.turn_scope(hartleys_turn):
        walled_plan = set(plan.search())
        assert hartleys.resolve() in walled_plan
        assert extra_root.resolve() in walled_plan
        assert vance.resolve() not in walled_plan

        u_roots = {p for p, _ in unified.file_roots(platform)}
        assert hartleys.resolve() in u_roots
        assert extra_root.resolve() in u_roots
        assert vance.resolve() not in u_roots

        vance_hits, _ = unified.find_files(platform, ["vance", "return"])
        assert vance_hits == []
        hartleys_hits, _ = unified.find_files(platform, ["hartleys", "return"])
        assert [h["title"] for h in hartleys_hits] == ["hartleys_2025_return.txt"]

    # 4. Fail-closed wall (ok=False) excludes client folders.
    with wall.turn_scope(TurnWall(ok=False, folder_key="")):
        assert hartleys.resolve() not in {f.path for f in search_folders(platform.config, platform.engine)}
        assert hartleys.resolve() not in {p for p, _ in unified.file_roots(platform)}


# --------------------------------------------------------------------------- #
# C8(a): forecast.assess wired into unpinned interactive account selection
# --------------------------------------------------------------------------- #


TZ = timezone(timedelta(hours=-5))
NOW = datetime(2026, 12, 3, 13, 0, tzinfo=TZ)


def _at(minutes: float) -> str:
    return (NOW + timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class _FakeProxySvc:
    def __init__(self, profiles, states, *, has_pick_profile: bool = True):
        self.enabled = True
        self._profiles = profiles
        self._states = states
        self._has_pick_profile = has_pick_profile

    def cached_accounts(self):
        return self._profiles, self._states

    def has_feature(self, name: str) -> bool:
        return self._has_pick_profile and name == PICK_PROFILE_FEATURE


def _make_snapshot(a_used: float, b_used: float):
    profiles = [
        {"id": "acct-a", "title": "Account A", "provider": "anthropic", "lane": "cli", "order": 0, "enabled": True},
        {"id": "acct-b", "title": "Account B", "provider": "anthropic", "lane": "cli", "order": 1, "enabled": True},
    ]
    states = {
        "acct-a": {
            "status": "ready",
            "windows": [{"kind": "5h", "usedPercent": a_used, "windowMins": 300, "resetsAt": _at(120), "at": _at(-2)}],
        },
        "acct-b": {
            "status": "ready",
            "windows": [{"kind": "5h", "usedPercent": b_used, "windowMins": 300, "resetsAt": _at(180), "at": _at(-2)}],
        },
    }
    return profiles, states


def test_c8_forecast_steers_unpinned_interactive_pick_and_respects_pin_and_groups(tmp_path: Path):
    plat = build_platform(str(tmp_path / "home"))
    F.reset()
    F.bind(plat.engine)

    # Seed learned rates: 2.5 points per 1,000 tokens -> 10k default turn needs 25%.
    # Account A has 15% left (85% used -> SHORT), Account B has 80% left (20% used -> FITS).
    for _ in range(4):
        F.fold(plat.engine, "acct-a", "5h", 300, 2.5, now=NOW)
        F.fold(plat.engine, "acct-b", "5h", 300, 2.5, now=NOW)

    profiles, states = _make_snapshot(a_used=85.0, b_used=20.0)
    plat.config.account_groups = {"Work": ["acct-a", "acct-b"]}
    fake_svc = _FakeProxySvc(profiles, states)
    fake_plat = SimpleNamespace(engine=plat.engine, iron_proxy=fake_svc, config=plat.config)

    # 1. Unpinned interactive pick steers to acct-b via forecast.assess.
    assert F.select_interactive_account(fake_plat, "anthropic", now=NOW) == "acct-b"

    # 2. Never crosses outside configured account groups.
    plat.config.account_groups = {"Work": ["acct-a"], "Personal": ["acct-b"]}
    assert F.select_interactive_account(fake_plat, "anthropic", now=NOW) is None

    # 3. Ungrouped multi-account also steers to healthier acct-b (including without learned rate via high-water).
    plat.config.account_groups = {}
    assert F.select_interactive_account(fake_plat, "anthropic", now=NOW) == "acct-b"

    # 4. Never switches away from a user-pinned account!
    tok = ip_pin.set_pin(ip_pin.AccountPin(profile_id="acct-a", ij_provider="claude-cli", title="Account A"))
    try:
        assert F.select_interactive_account(fake_plat, "anthropic", now=NOW) is None
    finally:
        ip_pin.reset_pin(tok)

    # 5. End-to-end through platform.iron_proxy.lease_client wrapper!
    picked_calls: list[dict[str, Any]] = []

    class _InnerClient:
        features = [PICK_PROFILE_FEATURE]

        def pick(self, provider, *, lane="cli", profile_id=None, pinned=False):
            picked_calls.append({"provider": provider, "lane": lane, "profile_id": profile_id, "pinned": pinned})
            return {"profile": {"id": profile_id or "acct-a", "title": "Picked"}, "env": None}

    plat.config.account_groups = {"Work": ["acct-a", "acct-b"]}
    plat.iron_proxy.set_enabled(True)
    plat.iron_proxy._url = "http://127.0.0.1:1"
    plat.iron_proxy.note_accounts(profiles, states)
    inner = _InnerClient()
    plat.iron_proxy._client = inner
    plat.iron_proxy.has_feature = lambda name: name == PICK_PROFILE_FEATURE  # type: ignore[method-assign]
    wrapped = plat.iron_proxy.lease_client(timeout_s=1.0)
    assert wrapped is not None

    # Patch forecast.now_local to NOW so window resets haven't passed.
    orig_clock = F.CLOCK
    F.CLOCK = lambda: NOW
    try:
        # Unpinned pick -> steered to acct-b!
        wrapped.pick("anthropic", lane="cli")
        assert picked_calls[-1] == {
            "provider": "anthropic",
            "lane": "cli",
            "profile_id": "acct-b",
            "pinned": False,
        }
        # Pinned pick -> NEVER altered!
        wrapped.pick("anthropic", lane="cli", profile_id="acct-a", pinned=True)
        assert picked_calls[-1] == {
            "provider": "anthropic",
            "lane": "cli",
            "profile_id": "acct-a",
            "pinned": True,
        }
    finally:
        F.CLOCK = orig_clock
        F.reset()
        F.bind(None)


# --------------------------------------------------------------------------- #
# C8(b): _one_shot_complete & _auto_route classifier through ModelRouter
# --------------------------------------------------------------------------- #


class _MeteredAdapter(LLMAdapter):
    def __init__(self, provider: str, model: str, text: str, usage: dict[str, int]):
        self.provider = provider
        self.model = model
        self._text = text
        self._usage = dict(usage)
        self.calls = 0

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        self.calls += 1
        return LLMResponse(text=self._text, tool_calls=[], usage=dict(self._usage))


def test_c8_one_shot_complete_routes_through_router_tracks_usage_and_honors_hold_and_breaker(
    tmp_path: Path, monkeypatch
):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    d = app.state.d

    ad = _MeteredAdapter("claude-cli", "claude-sonnet-4-5", "workflow json", {"input_tokens": 420, "output_tokens": 55})
    p.providers.register("claude-cli", lambda m=None: ad)
    real_avail = p.providers.available
    monkeypatch.setattr(p.providers, "available", lambda n: n == "claude-cli" or real_avail(n))
    p.config.default_provider = "claude-cli"
    p.config.default_model = "claude-sonnet-4-5"

    router_calls: list[dict[str, Any]] = []
    real_complete = p.router.complete

    async def spy_complete(**kwargs):
        router_calls.append(kwargs)
        return await real_complete(**kwargs)

    monkeypatch.setattr(p.router, "complete", spy_complete)

    msgs = [LLMMessage(role="user", content="build a workflow")]
    resp, used_prov, used_model = asyncio.run(
        d._one_shot_complete("claude-cli", ad, system="sys", messages=msgs)
    )
    assert resp.text == "workflow json"
    assert used_prov == "claude-cli"
    assert len(router_calls) == 1
    assert ad.calls == 1

    # Usage/cost row was persisted via ModelRouter -> eval.call_ledger!
    assert call_ledger.drain()
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(AgentRun)).all())
    matching = [r for r in rows if r.provider == "claude-cli" and r.input_tokens == 420 and r.output_tokens == 55]
    assert len(matching) == 1

    # PROVIDER_HOLD for another provider refuses _one_shot_complete before calling adapter!
    tok = provider_hold.set_hold("codex-cli", "gpt-5")
    try:
        with pytest.raises(HTTPException):
            asyncio.run(d._one_shot_complete("claude-cli", ad, system="sys", messages=msgs))
    finally:
        provider_hold.reset_hold(tok)
    assert ad.calls == 1

    # Open circuit breaker refuses when pinned without invoking adapter!
    for _ in range(p.router.health.threshold):
        p.router.health.record_failure("claude-cli")
    p.config.strict_model_pin = True
    with pytest.raises(HTTPException):
        asyncio.run(d._one_shot_complete("claude-cli", ad, system="sys", messages=msgs, named=True))
    assert ad.calls == 1


def test_c8_auto_route_classifier_routes_through_router_tracks_usage_and_honors_hold(
    tmp_path: Path, monkeypatch
):
    p = build_platform(str(tmp_path / "home"))
    classifier_ad = _MeteredAdapter("openai", "gpt-4o-mini", "heavy", {"input_tokens": 150, "output_tokens": 5})
    heavy_ad = _MeteredAdapter("anthropic", "claude-opus-4-6", "deep answer", {"input_tokens": 500, "output_tokens": 40})

    p.providers.register("openai", lambda m=None: classifier_ad)
    p.providers.register("anthropic", lambda m=None: heavy_ad)
    monkeypatch.setattr(p.providers, "available", lambda n: n in ("openai", "anthropic"))
    p.config.default_provider = "auto"
    p.config.routing_model = "openai:gpt-4o-mini"
    p.config.routing_tiers_json = json.dumps(
        {
            "light": "openai:gpt-4o-mini",
            "standard": "anthropic:claude-opus-4-6",
            "heavy": "anthropic:claude-opus-4-6",
        }
    )

    seen_tasks: list[str | None] = []
    real_complete = p.router.complete

    async def spy_complete(**kwargs):
        seen_tasks.append(kwargs.get("task_class"))
        return await real_complete(**kwargs)

    monkeypatch.setattr(p.router, "complete", spy_complete)

    # Ambiguous message -> heuristic returns None -> classifier runs through ModelRouter.complete!
    ambiguous = [LLMMessage(role="user", content="Explain the tradeoffs of microservices in depth.")]
    route = asyncio.run(p.router.complete(system="s", messages=ambiguous, tools=[]))
    assert route.provider == "anthropic"
    assert route.response.text == "deep answer"
    assert "classify" in seen_tasks
    assert classifier_ad.calls == 1

    # Classifier token usage was recorded via ModelRouter -> call_ledger!
    assert call_ledger.drain()
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(AgentRun)).all())
    cls_rows = [r for r in rows if r.provider == "openai" and r.input_tokens == 150 and r.output_tokens == 5]
    assert len(cls_rows) == 1

    # Under PROVIDER_HOLD for anthropic, calling _auto_route directly refuses the
    # openai classifier via ModelRouter._bind_to_hold and falls back to standard.
    tok = provider_hold.set_hold("anthropic", "claude-opus-4-6")
    try:
        decision = asyncio.run(p.router._auto_route("s", ambiguous, [], None))
    finally:
        provider_hold.reset_hold(tok)
    assert decision is not None and decision["tier"] == "standard"
    assert classifier_ad.calls == 1  # never called under PROVIDER_HOLD!
