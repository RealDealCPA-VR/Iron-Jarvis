"""Phase 4 V3 regression tests — CPA Practice Superpowers:

1. Cloud Drive docs & locked Microsoft 365 scheduled Local-only triage:
   - Locked Microsoft 365 read-only triage tools run during scheduled/automated
     Local-only runs (persisted ``schedule:``/``rule:`` Local-only Session OR
     ``scheduled_local_triage_scope`` under ``run_surface`` + strict
     ``local_only_scope(True)``).
   - Writes/drafts (``create-draft-email``), sends, cloud egress
     (``local_only=False`` or ``allow_cloud_once``), phone delivery
     (``phone_surface`` / ``answers_the_phone``), coding sessions, and
     ordinary chat-handed-off runs stay strictly refused.
   - ``connections/specs.py`` reconciles ``onedrive`` vs ``microsoft_365``
     overlap and discovers local synced OneDrive / Google Drive / Dropbox
     folders cleanly and offline.

2. CPA Practice Connectors in Catalog:
   - QuickBooks Online, Xero, TaxDome, Karbon, ShareFile, and DocuSign are
     present in ``CATALOG`` under ``Practice & Accounting``, obey all catalog
     invariants, use real verified endpoints/packages, carry matching
     ``BUILTIN_SPECS`` where OAuth/API-key backed, and use VOCABULARY-compliant
     plain English (no retired words).

3. Network Save Dialogs (``desktop/acting.py``):
   - Unapproved / arbitrary network paths remain refused with
     ``ON_THE_NETWORK`` (and ``this_pc`` / ``linux`` remain refused even if
     listed).
   - An explicitly allowlisted firm network root (via
     ``ctx.approved_network_roots`` or ``config.approved_network_save_roots``)
     allows Save/Open/Export dialogs strictly inside the chat's folder behind
     an explicit once-only approval card naming the exact network path.
   - Traversal (``..``), sibling client folders on the same share, shortcuts
     (``.lnk``), and denied approval cards send nothing to the child.

4. Plug-in Kits Lifecycle P1b (``kits/lifecycle.py`` & ``kits/inventory.py``):
   - ``install_kit`` validates manifest schema, contract version, safe IDs,
     no ``GRANT_KEYS`` widening, no ``SECRET_KEYS``, pinned sources, narrow
     ``reach``, and safe unit paths; persists under ``<home>/kits/<id>/``.
   - ``enable_kit`` / ``disable_kit`` persist state cleanly, toggle declared
     platform components non-destructively, and fail closed if the stored
     manifest was tampered with.
   - ``remove_kit`` disables declared components and cleans up
     ``<home>/kits/<id>/``; path traversal and invalid IDs are refused.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.connections import specs as S
from iron_jarvis.connectors import catalog as C
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import Session
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools
from iron_jarvis.kits import contract as KC
from iron_jarvis.kits import inventory as KI
from iron_jarvis.kits import lifecycle as KL
from iron_jarvis.mcp import tools as mcp_tools
from iron_jarvis.providers import egress
from iron_jarvis.providers.failure_words import (
    phone_surface,
    reset_surface,
    run_surface,
    set_build_surface,
)
from iron_jarvis.tools.base import ToolContext
from tests._fakes import desktop_host as H
from tests._fakes.jarvis_page_host import close_chat_turn, open_chat_turn
from tests.test_leap35b_save_dialog_scope import _owned_nodes, _setup_owned


# =========================================================================== #
# 1(a). Locked Microsoft 365 scheduled Local-only triage
# =========================================================================== #
class _FakeM365Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, dict(args)))
        return {"content": [{"type": "text", "text": f"ok:{name}"}]}


def _locked_ms365_tool(
    client: _FakeM365Client,
    remote_name: str,
    *,
    read_only: bool = True,
    locked: bool = True,
    local_only: bool = True,
    server_name: str = "microsoft_365",
) -> mcp_tools.MCPRemoteTool:
    tool = mcp_tools.MCPRemoteTool.from_spec(
        client,
        server_name,
        {
            "name": remote_name,
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": read_only},
        },
    )
    tool.locked = locked
    tool.local_only = local_only
    return tool


def _triage_ctx(tmp_path: Path, engine: Any, session_id: str) -> ToolContext:
    return ToolContext(
        workspace=tmp_path,
        session_id=session_id,
        agent_run_id="run_triage_1",
        config=SimpleNamespace(),
        event_bus=None,
        engine=engine,
    )


def test_ms365_scheduled_local_only_triage_allows_readonly_inbox_reads(tmp_path: Path) -> None:
    engine = make_engine(str(tmp_path / "triage.db"))
    init_db(engine)
    sess = Session(
        task="Triage morning client inbox",
        origin="schedule:morning-inbox-triage",
        options_json=json.dumps({"local_only": True}),
    )
    with session_scope(engine) as db:
        db.add(sess)
        db.commit()
        sid = sess.id

    client = _FakeM365Client()
    read_tool = _locked_ms365_tool(client, "list-mail-messages", read_only=True)
    draft_tool = _locked_ms365_tool(client, "create-draft-email", read_only=False)
    send_tool = _locked_ms365_tool(client, "send-mail", read_only=False)
    ctx = _triage_ctx(tmp_path, engine, sid)

    async def run_all():
        with run_surface(), egress.local_only_scope(True):
            r_read = await read_tool.execute({"top": 10}, ctx)
            r_draft = await draft_tool.execute({"subject": "Re: K-1"}, ctx)
            r_send = await send_tool.execute({"subject": "Re: K-1"}, ctx)
            return r_read, r_draft, r_send

    r_read, r_draft, r_send = asyncio.run(run_all())
    assert r_read.ok is True and r_read.output == "ok:list-mail-messages"
    assert r_draft.ok is False and "only in Chat on this PC" in r_draft.error
    assert r_send.ok is False and "only in Chat on this PC" in r_send.error
    assert [c[0] for c in client.calls] == ["list-mail-messages"]


def test_ms365_scheduled_triage_blocks_cloud_egress_phone_build_and_chat_handoff(tmp_path: Path) -> None:
    engine = make_engine(str(tmp_path / "triage_sec.db"))
    init_db(engine)
    sched_local = Session(
        task="Triage inbox",
        origin="schedule:inbox",
        options_json=json.dumps({"local_only": True}),
    )
    sched_cloud = Session(
        task="Triage inbox",
        origin="schedule:inbox-cloud",
        options_json=json.dumps({"local_only": False}),
    )
    chat_handoff = Session(
        task="Check mail",
        origin="chat",
        options_json=json.dumps({"local_only": True}),
    )
    with session_scope(engine) as db:
        db.add(sched_local)
        db.add(sched_cloud)
        db.add(chat_handoff)
        db.commit()
        sid_local, sid_cloud, sid_chat = sched_local.id, sched_cloud.id, chat_handoff.id

    client = _FakeM365Client()
    read_tool = _locked_ms365_tool(client, "list-mail-messages", read_only=True)

    # 1. Cloud LLM egress (local_only off) -> refused
    async def run_cloud():
        with run_surface(), egress.local_only_scope(False):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, sid_local))

    res = asyncio.run(run_cloud())
    assert res.ok is False

    # 2. Cloud once override (allowed_once="anthropic") -> refused
    async def run_cloud_once():
        with run_surface(), egress.local_only_scope(True, allowed_once="anthropic"):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, sid_local))

    res = asyncio.run(run_cloud_once())
    assert res.ok is False

    # 3. Schedule whose own options are NOT local_only -> refused
    async def run_non_local_sched():
        with run_surface(), egress.local_only_scope(True):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, sid_cloud))

    res = asyncio.run(run_non_local_sched())
    assert res.ok is False

    # 4. Chat-handed-off agent run (origin="chat") -> refused
    async def run_chat_handoff():
        with run_surface(), egress.local_only_scope(True):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, sid_chat))

    res = asyncio.run(run_chat_handoff())
    assert res.ok is False

    # 5. Phone surface (even with scheduled_local_triage_scope!) -> refused
    async def run_phone():
        with phone_surface(), egress.local_only_scope(True), mcp_tools.scheduled_local_triage_scope(True):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, sid_local))

    res = asyncio.run(run_phone())
    assert res.ok is False

    # 6. Build/coding session -> refused
    async def run_build():
        tok = set_build_surface()
        try:
            with egress.local_only_scope(True), mcp_tools.scheduled_local_triage_scope(True):
                return await read_tool.execute({}, _triage_ctx(tmp_path, engine, "build:sess1"))
        finally:
            reset_surface(tok)

    res = asyncio.run(run_build())
    assert res.ok is False
    assert client.calls == []

    # 7. Explicit scheduled_local_triage_scope under run_surface + Local only -> allowed
    async def run_scoped():
        with run_surface(), egress.local_only_scope(True), mcp_tools.scheduled_local_triage_scope(True):
            return await read_tool.execute({}, _triage_ctx(tmp_path, engine, "sched_adhoc_1"))

    res = asyncio.run(run_scoped())
    assert res.ok is True
    assert len(client.calls) == 1


# =========================================================================== #
# 1(b). Cloud Drive overlap reconciliation & local sync folder discovery
# =========================================================================== #
def test_onedrive_spec_clarifies_microsoft_365_overlap_and_reconciles() -> None:
    od = S.BUILTIN_SPECS["onedrive"]
    assert od.related_connector == "microsoft_365"
    assert od.local_sync_provider == "onedrive"
    assert "Microsoft 365" in od.oauth_help and "memory base" in od.oauth_help
    assert S.BUILTIN_SPECS["google_drive"].local_sync_provider == "google_drive"
    assert S.BUILTIN_SPECS["dropbox"].local_sync_provider == "dropbox"

    both = S.reconcile_onedrive_overlap(["onedrive"], ["microsoft_365"])
    assert both["overlap"] is True and both["microsoft_365_connected"] is True and both["onedrive_oauth_connected"] is True
    assert "memory base" in both["note"]

    only_m365 = S.reconcile_onedrive_overlap([], ["microsoft_365"])
    assert only_m365["overlap"] is False and only_m365["microsoft_365_connected"] is True
    assert "already connected" in only_m365["note"]


def test_discover_synced_cloud_folders_finds_local_drives_offline(tmp_path: Path) -> None:
    home = tmp_path / "userhome"
    home.mkdir()
    od_work = home / "OneDrive - Acme CPA LLP"
    od_work.mkdir()
    gd_dir = home / "Google Drive"
    gd_dir.mkdir()
    db_biz = tmp_path / "FirmDropbox"
    db_biz.mkdir()
    localappdata = tmp_path / "LocalAppData"
    (localappdata / "Dropbox").mkdir(parents=True)
    (localappdata / "Dropbox" / "info.json").write_text(
        json.dumps({"business": {"path": str(db_biz)}}),
        encoding="utf-8",
    )

    env = {
        "OneDriveCommercial": str(od_work),
        "LOCALAPPDATA": str(localappdata),
    }
    found = S.discover_synced_cloud_folders(env=env, home=home)
    by_provider = {f.provider: f for f in found}
    assert set(by_provider) == {"onedrive", "google_drive", "dropbox"}
    assert Path(by_provider["onedrive"].path) == od_work.resolve()
    assert by_provider["onedrive"].source == "env"
    assert Path(by_provider["google_drive"].path) == gd_dir.resolve()
    assert Path(by_provider["dropbox"].path) == db_biz.resolve()
    assert by_provider["dropbox"].source == "config"
    # Deduplicated: OneDriveCommercial and "OneDrive - Acme CPA LLP" point to the same folder
    assert len([f for f in found if f.provider == "onedrive"]) == 1


# =========================================================================== #
# 2. CPA Practice Connectors in Catalog
# =========================================================================== #
CPA_CONNECTOR_IDS = (
    "quickbooks_online",
    "xero",
    "taxdome",
    "karbon",
    "sharefile",
    "docusign",
)


def test_cpa_practice_connectors_present_honest_and_vocabulary_clean() -> None:
    assert "Practice & Accounting" in C.CATEGORY_ORDER
    for cid in CPA_CONNECTOR_IDS:
        entry = C.get_connector(cid)
        assert entry is not None, f"missing CPA connector {cid}"
        assert entry.category == "Practice & Accounting"
        assert entry.connect_via in C.CONNECT_VIA
        assert entry.docs_url.startswith("https://")
        # Plain-English VOCABULARY.md compliance: no retired words or engine jargon in copy.
        copy = f"{entry.name} {entry.blurb} {entry.unlocks} {entry.needs} {' '.join(entry.scopes)}".lower()
        for retired in ("connector", "integration", "daemon", "ltm", "assignment", "mcp"):
            assert retired not in copy, (cid, retired, copy)
        if entry.connect_via in ("oauth", "api_key"):
            assert entry.provider in S.BUILTIN_SPECS, cid
            spec = S.BUILTIN_SPECS[entry.provider]
            assert spec.method == entry.connect_via, cid
        else:
            assert entry.id == "xero"
            assert entry.command == "npx"
            assert "@xeroapi/xero-mcp-server" in entry.args
            assert any(f.name == "XERO_CLIENT_SECRET" and f.kind == "secret" for f in entry.fields)


# =========================================================================== #
# 3. Network Save Dialogs (desktop/acting.py)
# =========================================================================== #
@pytest.fixture()
def _acting_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})
    monkeypatch.setattr(acting, "_shell_kind", lambda ext: "")
    monkeypatch.setattr(acting, "_this_pc_names", lambda: {"localhost", "::1", "0--1.ipv6-literal.net", "thispc"})


def test_network_save_path_blocks_unapproved_and_allows_approved_firm_root(
    _acting_fresh: None,
) -> None:
    firm_root = "\\\\firm-nas\\Clients"
    chat_ws = "\\\\firm-nas\\Clients\\Acme2026"
    target = "\\\\firm-nas\\Clients\\Acme2026\\1040_draft.pdf"

    # Without allowlist -> refused with ON_THE_NETWORK
    plain_ctx = SimpleNamespace(workspace=chat_ws, task_scope=None)
    path, why = acting.check_save_path(plain_ctx, target)
    assert path == "" and why == acting.ON_THE_NETWORK.format(folder=str(Path(chat_ws)))

    # With allowlist matching the firm root -> allowed for path inside chat_ws
    approved_ctx = SimpleNamespace(
        workspace=chat_ws,
        task_scope=None,
        approved_network_roots=[firm_root],
    )
    path, why = acting.check_save_path(approved_ctx, target)
    assert why == "" and path == target
    assert acting.check_save_path(approved_ctx, target, as_is=True) == (target, "")

    # Config-based allowlist also works
    cfg_ctx = SimpleNamespace(
        workspace=chat_ws,
        task_scope=None,
        config=SimpleNamespace(approved_network_save_roots=[firm_root]),
    )
    assert acting.check_save_path(cfg_ctx, target) == (target, "")

    # Sibling client folder on the SAME share -> refused OUTSIDE
    sibling = "\\\\firm-nas\\Clients\\OtherClient\\return.pdf"
    p2, w2 = acting.check_save_path(approved_ctx, sibling)
    assert p2 == "" and "is not in it" in w2

    # Traversal out of chat_ws -> refused
    trav = "\\\\firm-nas\\Clients\\Acme2026\\..\\OtherClient\\return.pdf"
    p3, w3 = acting.check_save_path(approved_ctx, trav)
    assert p3 == "" and "is not in it" in w3

    # Shortcut on network share -> refused
    lnk = "\\\\firm-nas\\Clients\\Acme2026\\escape.lnk"
    p4, w4 = acting.check_save_path(approved_ctx, lnk)
    assert p4 == "" and "shortcut" in w4.lower()

    # Different unapproved server -> refused ON_THE_NETWORK
    rogue_ctx = SimpleNamespace(
        workspace="\\\\rogue-nas\\Share\\Acme",
        task_scope=None,
        approved_network_roots=[firm_root],
    )
    p5, w5 = acting.check_save_path(rogue_ctx, "\\\\rogue-nas\\Share\\Acme\\x.pdf")
    assert p5 == "" and w5 == acting.ON_THE_NETWORK.format(folder=str(Path("\\\\rogue-nas\\Share\\Acme")))

    # Bare server root (\\firm-nas without share) is rejected as overly broad
    broad_ctx = SimpleNamespace(
        workspace=chat_ws,
        task_scope=None,
        approved_network_roots=["\\\\firm-nas"],
    )
    p6, w6 = acting.check_save_path(broad_ctx, target)
    assert p6 == "" and w6 == acting.ON_THE_NETWORK.format(folder=str(Path(chat_ws)))

    # Localhost/WSL shares are NEVER eligible even if placed in approved_network_roots
    wsl_ctx = SimpleNamespace(
        workspace="\\\\wsl$\\Ubuntu\\home\\me",
        task_scope=None,
        approved_network_roots=["\\\\wsl$\\Ubuntu"],
    )
    p7, w7 = acting.check_save_path(wsl_ctx, "\\\\wsl$\\Ubuntu\\home\\me\\x.pdf")
    assert p7 == "" and "Linux folder" in w7


async def test_approved_network_save_dialog_requires_explicit_approval_card_with_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _acting_fresh: None
) -> None:
    firm_root = "\\\\firm-nas\\Clients"
    chat_ws = "\\\\firm-nas\\Clients\\Acme2026"
    target = "\\\\firm-nas\\Clients\\Acme2026\\1040_final.pdf"
    (tmp_path / "db").mkdir()

    # 1. Denied on the network approval card -> child NEVER runs
    act, look, tools = _setup_owned(tmp_path, monkeypatch, nodes=_owned_nodes(target))
    answers_deny = H.Answers("deny")
    turn_deny = open_chat_turn(answers_deny, "turn-net-deny")
    try:
        ctx = H.ctx(Path(chat_ws), turn_deny)
        ctx.approved_network_roots = [firm_root]
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        res = await tools["desktop_type"].execute({"program": "Notes", "control": "42.1.7.1.1", "text": target}, ctx)
    finally:
        close_chat_turn(turn_deny)
    assert res.ok is False and res.data.get("status") == "denied" and res.data.get("code") == "network_approval"
    assert target in res.error
    assert act.requests == []
    assert any(target in item["reason"] for item in answers_deny.asked)

    # 2. Allowed on the network approval card -> proceeds to child with exact checked path
    act2, look2, tools2 = _setup_owned(tmp_path, monkeypatch, nodes=_owned_nodes(target))
    answers_allow = H.Answers("allow")
    turn_allow = open_chat_turn(answers_allow, "turn-net-allow")
    try:
        ctx2 = H.ctx(Path(chat_ws), turn_allow)
        ctx2.approved_network_roots = [firm_root]
        assert (await look2.execute({"program": "Notes"}, ctx2)).ok is True
        res2 = await tools2["desktop_type"].execute({"program": "Notes", "control": "42.1.7.1.1", "text": target}, ctx2)
    finally:
        close_chat_turn(turn_allow)
    assert res2.ok is True, res2.error
    assert len(act2.requests) == 1
    assert act2.requests[0]["dialog"]["checked"] == target
    assert any(target in item["reason"] for item in answers_allow.asked)

    # 3. Commit (pressing Save) on an approved network path ALSO asks with the exact path
    act3, look3, tools3 = _setup_owned(tmp_path, monkeypatch, nodes=_owned_nodes(target))
    answers_commit = H.Answers("allow")
    turn_commit = open_chat_turn(answers_commit, "turn-net-commit")
    try:
        ctx3 = H.ctx(Path(chat_ws), turn_commit)
        ctx3.approved_network_roots = [firm_root]
        assert (await look3.execute({"program": "Notes"}, ctx3)).ok is True
        res3 = await tools3["desktop_press"].execute({"program": "Notes", "control": "42.1.7.5"}, ctx3)
    finally:
        close_chat_turn(turn_commit)
    assert res3.ok is True, res3.error
    assert len(act3.requests) == 1
    assert any(target in item["reason"] for item in answers_commit.asked)


# =========================================================================== #
# 4. Plug-in Kits Lifecycle P1b
# =========================================================================== #
def _sample_manifest(**extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "contract": KC.CONTRACT,
        "id": "cpa-tax-kit",
        "name": "CPA Tax Kit",
        "version": "1.0.0",
        "description": "Practice checklists and tax workpaper helpers.",
        "author": "RealDeal CPA",
        "reach": {"pc": "sealed", "places": ["api.example.com"]},
        "logins": "vault",
        "units": [
            {"kind": "skill", "path": "skills/tax-checklist", "name": "tax-checklist"},
            {"kind": "extension", "path": "extensions/xero.json", "name": "xero"},
        ],
    }
    out.update(extra)
    return out


def test_kit_lifecycle_install_enable_disable_remove_and_platform_toggle(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    manifest = _sample_manifest()
    files = {
        "skills/tax-checklist/SKILL.md": "---\nname: tax-checklist\n---\nCheck W-2 and K-1.\n",
        "extensions/xero.json": json.dumps({"name": "xero"}),
    }

    # Install (via re-export on kits.inventory)
    installed = KI.install_kit(home, manifest, files=files, enabled=True)
    assert installed["id"] == "cpa-tax-kit"
    assert installed["enabled"] is True
    assert installed["reach"] == {"pc": "sealed", "places": ["api.example.com"]}
    kit_dir = home / "kits" / "cpa-tax-kit"
    assert (kit_dir / "plugin.json").is_file()
    assert (kit_dir / "state.json").is_file()
    assert (kit_dir / "skills" / "tax-checklist" / "SKILL.md").is_file()
    assert [k["id"] for k in KI.list_installed_kits(home)] == ["cpa-tax-kit"]

    # Duplicate install refused without replace=True
    with pytest.raises(KI.KitLifecycleError) as exc_dup:
        KI.install_kit(home, manifest)
    assert exc_dup.value.code == "already_installed"

    # Disable & enable toggle platform extension non-destructively (never touches locked rows)
    platform = SimpleNamespace(
        config=SimpleNamespace(
            home=home,
            mcp_servers=[
                {"name": "xero", "command": "npx", "enabled": True},
                {"name": "microsoft_365", "command": "node", "locked": True, "enabled": True},
            ],
        ),
        integrations=None,
    )
    disabled = KI.disable_kit(home, "cpa-tax-kit", platform=platform)
    assert disabled["enabled"] is False and disabled["changed"] is True
    assert platform.config.mcp_servers[0]["enabled"] is False
    assert platform.config.mcp_servers[1]["enabled"] is True
    # Files remain intact on disable
    assert (kit_dir / "plugin.json").is_file()
    assert KI.get_installed_kit(home, "cpa-tax-kit")["enabled"] is False

    # Re-enable
    enabled = KI.enable_kit(home, "cpa-tax-kit", platform=platform)
    assert enabled["enabled"] is True and enabled["changed"] is True
    assert platform.config.mcp_servers[0]["enabled"] is True
    # Idempotent re-enable
    again = KI.enable_kit(home, "cpa-tax-kit", platform=platform)
    assert again["enabled"] is True and again["changed"] is False

    # Remove cleans up directory and disables platform component
    removed = KI.remove_kit(home, "cpa-tax-kit", platform=platform)
    assert removed["removed"] is True and removed["id"] == "cpa-tax-kit"
    assert not kit_dir.exists()
    assert platform.config.mcp_servers[0]["enabled"] is False
    assert KI.get_installed_kit(home, "cpa-tax-kit") is None
    assert KI.list_installed_kits(home) == []


def test_kit_lifecycle_refuses_bad_manifests_widening_secrets_and_traversal(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    # Grant widening refused
    with pytest.raises(KL.KitLifecycleError) as exc_grant:
        KL.install_kit(home, _sample_manifest(auto_approve=True))
    assert exc_grant.value.code == "invalid_manifest"
    assert any(r.code == "grants_refused" for r in exc_grant.value.refusals)
    assert not (home / "kits" / "cpa-tax-kit").exists()

    # Secret key refused
    with pytest.raises(KL.KitLifecycleError) as exc_sec:
        KL.install_kit(home, _sample_manifest(api_key="nope"))
    assert exc_sec.value.code == "invalid_manifest"
    assert any(r.code == "secret_refused" for r in exc_sec.value.refusals)

    # Wildcard reach refused
    with pytest.raises(KL.KitLifecycleError) as exc_reach:
        KL.install_kit(home, _sample_manifest(reach={"pc": "sealed", "places": ["*.example.com"]}))
    assert exc_reach.value.code == "invalid_manifest"
    assert any(r.code == "bad_place" for r in exc_reach.value.refusals)

    # Unit path traversal refused
    with pytest.raises(KL.KitLifecycleError) as exc_unit:
        KL.install_kit(home, _sample_manifest(units=[{"kind": "extension", "path": "../escape.json"}]))
    assert exc_unit.value.code == "invalid_manifest"
    assert any(r.code == "bad_path" for r in exc_unit.value.refusals)

    # Undeclared / traversal file payload refused before writing anything
    with pytest.raises(KL.KitLifecycleError) as exc_file:
        KL.install_kit(home, _sample_manifest(), files={"../../evil.txt": "bad"})
    assert exc_file.value.code == "path_traversal"
    assert not (home / "kits" / "cpa-tax-kit").exists()

    # Invalid/traversal kit_id refused across all lifecycle functions
    for bad_id in ("../escape", "a/b", "UPPER", "ab", "con", ".."):
        for fn in (KL.enable_kit, KL.disable_kit, KL.remove_kit, KL.get_installed_kit):
            with pytest.raises(KL.KitLifecycleError) as exc_id:
                fn(home, bad_id)
            assert exc_id.value.code == "invalid_id", (fn.__name__, bad_id)

    # Tampered manifest on disk fails closed on enable_kit
    KL.install_kit(home, _sample_manifest(), enabled=False)
    tampered = _sample_manifest(trust_all=True)
    (home / "kits" / "cpa-tax-kit" / "plugin.json").write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(KL.KitLifecycleError) as exc_tamper:
        KL.enable_kit(home, "cpa-tax-kit")
    assert exc_tamper.value.code == "invalid_manifest"
    assert any(r.code == "grants_refused" for r in exc_tamper.value.refusals)
