"""Regression tests for P0-3: Client Wall enforcement across 3 bypasses.

Covers:
1. ``filesearch.tools.FileSearchTool`` — filters search hits through
   ``workmap.clients.wall.may_tell`` (content and name modes), respecting
   owner_screen and failing closed on unreadable maps / failed turns.
2. ``memory.fabric.MemoryFabric._notes`` and ``_knowledge`` — gates LTM notes
   and project knowledge through ``wall.may_tell`` so Client B's data never
   leaks into Client A's grounding, while keeping un-walled non-client turns
   and owner screens working.
3. ``projects.recent_activity.recent_lines`` / ``extra_entries`` — gates runs,
   chats, and coding sessions through ``wall.may_tell`` so Client B's recent
   activity never bleeds into Client A's project activity.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import EventBus
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import (
    BUILD_SURFACE,
    ChatThreadRecord,
    Project,
    ProjectKnowledge,
    Session,
    SessionStatus,
)
from iron_jarvis.filesearch.service import FileSearchService
from iron_jarvis.filesearch.tools import FileSearchTool
from iron_jarvis.memory.fabric import MemoryFabric
from iron_jarvis.projects import recent_activity as RA
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workmap import keys
from iron_jarvis.workmap.clients import ClientRoot, TurnWall, names, store, wall
from iron_jarvis.workmap.models import KIND_CHAT, KIND_CODE, KIND_RUN, WorkEntry

HARTLEYS_ID = "client_p03_hartleys"
SMITH_ID = "client_p03_smith"


def _k(folder: str | Path) -> str:
    return keys.folder_key(keys.home_folder(str(folder)))


def _make_map(hartleys_dir: Path, smith_dir: Path) -> store.ClientMap:
    roots = (
        ClientRoot(HARTLEYS_ID, "Hartleys", _k(hartleys_dir), str(hartleys_dir)),
        ClientRoot(SMITH_ID, "Smith", _k(smith_dir), str(smith_dir)),
    )
    return store.ClientMap(
        version=1,
        confirmed=roots,
        waiting=(),
        names={
            HARTLEYS_ID: ("Hartleys", names.signature("Hartleys"), ()),
            SMITH_ID: ("Smith", names.signature("Smith"), ()),
        },
        waiting_names={},
    )


@pytest.fixture()
def wall_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = make_engine(tmp_path / "p03.db")
    init_db(engine)
    hartleys = tmp_path / "Clients" / "Hartleys"
    smith = tmp_path / "Clients" / "Smith"
    plain = tmp_path / "Plain"
    for d in (hartleys, smith, plain):
        d.mkdir(parents=True)
    cmap = _make_map(hartleys, smith)
    monkeypatch.setattr(store, "load_map", lambda eng: cmap)

    turn_hartleys = wall.turn_wall(engine, str(hartleys), "check files")
    turn_smith = wall.turn_wall(engine, str(smith), "check files")
    turn_plain = wall.turn_wall(engine, str(plain), "check files")
    turn_plain_named_smith = wall.turn_wall(engine, str(plain), "check Smith files")
    turn_spanning = wall.turn_wall(engine, str(tmp_path / "Clients"), "check files")

    assert turn_hartleys.owner == f"client:{HARTLEYS_ID}"
    assert turn_smith.owner == f"client:{SMITH_ID}"
    assert turn_plain.owner is None and not turn_plain.spans
    assert SMITH_ID in turn_plain_named_smith.named
    assert turn_spanning.spans is True

    yield {
        "tmp": tmp_path,
        "engine": engine,
        "hartleys": hartleys,
        "smith": smith,
        "plain": plain,
        "cmap": cmap,
        "turn_hartleys": turn_hartleys,
        "turn_smith": turn_smith,
        "turn_plain": turn_plain,
        "turn_plain_named_smith": turn_plain_named_smith,
        "turn_spanning": turn_spanning,
    }
    engine.dispose()


# --------------------------------------------------------------------------- #
# 1. FileSearchTool
# --------------------------------------------------------------------------- #


def _fs_ctx(workspace: Path, engine) -> ToolContext:
    return ToolContext(
        workspace=workspace,
        session_id="s1",
        agent_run_id="r1",
        config=None,
        event_bus=EventBus(),
        engine=engine,
    )


def test_file_search_enforces_client_wall_across_content_and_name_modes(wall_env):
    hartleys: Path = wall_env["hartleys"]
    smith: Path = wall_env["smith"]
    plain: Path = wall_env["plain"]
    engine = wall_env["engine"]

    (hartleys / "hartleys_retainer.txt").write_text("Retainer fee schedule 2026\n", encoding="utf-8")
    (smith / "smith_retainer.txt").write_text("Retainer fee secret 9999\n", encoding="utf-8")
    (plain / "shared_retainer.txt").write_text("General Retainer template\n", encoding="utf-8")
    (plain / "about_smith.txt").write_text("Retainer notes for Smith account\n", encoding="utf-8")

    tool = FileSearchTool(FileSearchService([hartleys, smith, plain]))
    ctx = _fs_ctx(hartleys, engine)

    # Scoped to Client A (Hartleys): sees Hartleys + unowned plain, NEVER Smith
    # (neither Smith's folder nor an unowned file mentioning Smith).
    with wall.turn_scope(wall_env["turn_hartleys"]):
        res = asyncio.run(tool.execute({"query": "Retainer", "mode": "content"}, ctx))
        assert res.ok
        found_names = {Path(r["path"]).name for r in res.data["results"]}
        assert found_names == {"hartleys_retainer.txt", "shared_retainer.txt"}
        assert "smith_retainer" not in res.output
        assert "9999" not in res.output

        # Name mode is walled too.
        res_name = asyncio.run(tool.execute({"query": "*retainer*", "mode": "name"}, ctx))
        assert res_name.ok
        assert {Path(r["path"]).name for r in res_name.data["results"]} == {
            "hartleys_retainer.txt",
            "shared_retainer.txt",
        }

    # Non-client chat that did NOT name Smith blocks both clients' files.
    with wall.turn_scope(wall_env["turn_plain"]):
        res_plain = asyncio.run(tool.execute({"query": "Retainer", "mode": "content"}, ctx))
        assert res_plain.ok
        assert {Path(r["path"]).name for r in res_plain.data["results"]} == {"shared_retainer.txt"}

    # Non-client chat where the owner named Smith sees Smith + plain, NEVER Hartleys.
    with wall.turn_scope(wall_env["turn_plain_named_smith"]):
        res_named = asyncio.run(tool.execute({"query": "Retainer", "mode": "content"}, ctx))
        assert res_named.ok
        assert {Path(r["path"]).name for r in res_named.data["results"]} == {
            "smith_retainer.txt",
            "about_smith.txt",
            "shared_retainer.txt",
        }

    # Owner's own screen sees everything.
    with wall.turn_scope(wall_env["turn_hartleys"]), wall.owner_screen():
        res_owner = asyncio.run(tool.execute({"query": "Retainer", "mode": "content"}, ctx))
        assert res_owner.ok
        assert len(res_owner.data["results"]) == 4


def test_file_search_fails_closed_when_wall_unreadable_or_closed(wall_env, monkeypatch):
    hartleys: Path = wall_env["hartleys"]
    (hartleys / "note.txt").write_text("needle here\n", encoding="utf-8")
    tool = FileSearchTool(FileSearchService([hartleys]))
    ctx = _fs_ctx(hartleys, wall_env["engine"])

    # Turn wall failed closed (ok=False) -> empty.
    with wall.turn_scope(TurnWall(ok=False)):
        res = asyncio.run(tool.execute({"query": "needle", "mode": "content"}, ctx))
        assert res.ok and res.data["count"] == 0 and res.output == ""

    # Client store raises -> fail closed (empty).
    monkeypatch.setattr(store, "load_wall_map", lambda eng: (_ for _ in ()).throw(RuntimeError("locked")))
    with wall.turn_scope(wall_env["turn_hartleys"]):
        res2 = asyncio.run(tool.execute({"query": "needle", "mode": "content"}, ctx))
        assert res2.ok and res2.data["count"] == 0


# --------------------------------------------------------------------------- #
# 2. MemoryFabric._notes & MemoryFabric._knowledge
# --------------------------------------------------------------------------- #


class _FakeLTM:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def search(self, query: str, k: int = 5, source=None, **kw):
        return list(self._rows)[:k]


def test_memory_fabric_notes_enforces_client_wall(wall_env, monkeypatch):
    hartleys: Path = wall_env["hartleys"]
    smith: Path = wall_env["smith"]
    plain: Path = wall_env["plain"]
    engine = wall_env["engine"]

    ltm = _FakeLTM([
        {
            "title": "Hartleys Q1 Tax",
            "snippet": "Quarterly estimate filed.",
            "ref": str(hartleys / "q1.md"),
            "source": "obsidian",
        },
        {
            "title": "Smith Q1 Tax",
            "snippet": "Confidential Smith filing.",
            "ref": str(smith / "q1.md"),
            "source": "obsidian",
        },
        {
            "title": "Tax Notes",
            "snippet": "Call Smith about depreciation.",
            "ref": "notion-page-42",
            "source": "notion",
        },
        {
            "title": "General Tax Checklist",
            "snippet": "Verify 1099 totals before filing.",
            "ref": str(plain / "checklist.md"),
            "source": "obsidian",
        },
    ])
    fabric = MemoryFabric(ltm=ltm, engine=engine)

    # Client A (Hartleys) turn: sees Hartleys + plain, never Smith (path or name).
    with wall.turn_scope(wall_env["turn_hartleys"]):
        hits = fabric.recall("tax", k=10, sources=["notes"])
        titles = {h.title for h in hits}
        assert titles == {"Hartleys Q1 Tax", "General Tax Checklist"}

    # Non-client chat naming Smith: sees Smith notes + plain, never Hartleys.
    with wall.turn_scope(wall_env["turn_plain_named_smith"]):
        hits = fabric.recall("tax", k=10, sources=["notes"])
        titles = {h.title for h in hits}
        assert titles == {"Smith Q1 Tax", "Tax Notes", "General Tax Checklist"}

    # Owner screen sees all 4.
    with wall.turn_scope(wall_env["turn_hartleys"]), wall.owner_screen():
        hits = fabric.recall("tax", k=10, sources=["notes"])
        assert len(hits) == 4

    # Fail closed on TurnWall(ok=False) or unreadable client store.
    with wall.turn_scope(TurnWall(ok=False)):
        assert fabric.recall("tax", k=10, sources=["notes"]) == []

    monkeypatch.setattr(store, "load_wall_map", lambda eng: (_ for _ in ()).throw(RuntimeError("locked")))
    with wall.turn_scope(wall_env["turn_hartleys"]):
        assert fabric.recall("tax", k=10, sources=["notes"]) == []


def test_memory_fabric_knowledge_enforces_client_wall(wall_env, monkeypatch):
    hartleys: Path = wall_env["hartleys"]
    smith: Path = wall_env["smith"]
    plain: Path = wall_env["plain"]
    engine = wall_env["engine"]

    with session_scope(engine) as db:
        proj_smith = Project(name="Smith Audit", root=str(smith))
        proj_shared = Project(name="Office Procedures", root=str(plain))
        db.add_all([proj_smith, proj_shared])
        db.commit()
        db.refresh(proj_smith)
        db.refresh(proj_shared)
        db.add_all([
            ProjectKnowledge(
                project_id=proj_smith.id,
                kind="note",
                name="Audit Notes",
                text="Secret balance sheet details.",
            ),
            ProjectKnowledge(
                project_id=proj_shared.id,
                kind="note",
                name="Hartleys Preferences",
                text="Hartleys prefers PDF summaries.",
            ),
            ProjectKnowledge(
                project_id=proj_shared.id,
                kind="note",
                name="Smith Preferences",
                text="Smith prefers Excel workbooks.",
            ),
            ProjectKnowledge(
                project_id=proj_shared.id,
                kind="note",
                name="General Style",
                text="Use concise headings.",
            ),
        ])
        db.commit()
        pid_smith, pid_shared = proj_smith.id, proj_shared.id

    fabric = MemoryFabric(engine=engine)

    # In Client A (Hartleys) turn: Client B's project knowledge is completely blocked.
    with wall.turn_scope(wall_env["turn_hartleys"]):
        assert fabric.recall("audit", k=10, project_id=pid_smith, sources=["knowledge"]) == []
        # In a shared/plain project, items naming Smith are dropped; Hartleys + plain stay.
        shared_hits = fabric.recall("preferences style", k=10, project_id=pid_shared, sources=["knowledge"])
        assert {h.title for h in shared_hits} == {"Hartleys Preferences", "General Style"}

    # Spanning folder (Clients) blocks client-named items, keeps plain.
    with wall.turn_scope(wall_env["turn_spanning"]):
        span_hits = fabric.recall("preferences style", k=10, project_id=pid_shared, sources=["knowledge"])
        assert {h.title for h in span_hits} == {"General Style"}

    # Non-client turn without naming a client (C5-A6): withholds client-named items, keeps plain.
    with wall.turn_scope(wall_env["turn_plain"]):
        plain_hits = fabric.recall("preferences style", k=10, project_id=pid_shared, sources=["knowledge"])
        assert {h.title for h in plain_hits} == {"General Style"}

    # Non-client turn naming Smith: sees Smith + plain, never Hartleys.
    with wall.turn_scope(wall_env["turn_plain_named_smith"]):
        smith_named_hits = fabric.recall("preferences style", k=10, project_id=pid_shared, sources=["knowledge"])
        assert {h.title for h in smith_named_hits} == {"Smith Preferences", "General Style"}

    # Owner screen sees all 3 items.
    with wall.turn_scope(wall_env["turn_plain"]), wall.owner_screen():
        owner_hits = fabric.recall("preferences style", k=10, project_id=pid_shared, sources=["knowledge"])
        assert len(owner_hits) == 3

    # Fail closed on TurnWall(ok=False) or unreadable client store under a client turn.
    with wall.turn_scope(TurnWall(ok=False)):
        assert fabric.recall("style", k=10, project_id=pid_shared, sources=["knowledge"]) == []

    monkeypatch.setattr(store, "load_wall_map", lambda eng: (_ for _ in ()).throw(RuntimeError("locked")))
    with wall.turn_scope(wall_env["turn_hartleys"]):
        assert fabric.recall("style", k=10, project_id=pid_shared, sources=["knowledge"]) == []


# --------------------------------------------------------------------------- #
# 3. projects/recent_activity.recent_lines
# --------------------------------------------------------------------------- #


def test_recent_activity_enforces_client_wall(wall_env, monkeypatch):
    hartleys: Path = wall_env["hartleys"]
    smith: Path = wall_env["smith"]
    plain: Path = wall_env["plain"]
    engine = wall_env["engine"]
    now = utcnow()

    with session_scope(engine) as db:
        proj = Project(name="Shared Ops", root=str(plain))
        db.add(proj)
        db.commit()
        db.refresh(proj)
        pid = proj.id

        # Runs: one in Hartleys' folder, one in Smith's folder, one in plain touching
        # a Smith file via WorkEntry, one plain mentioning Smith, and one plain neutral.
        r_hartleys = Session(
            task="Prepare Hartleys brief",
            summary="Done for Hartleys.",
            workspace_path=str(hartleys),
            project_id=pid,
            status=SessionStatus.COMPLETED,
            created_at=now - timedelta(hours=1),
        )
        r_smith_folder = Session(
            task="Reconcile accounts",
            summary="Balanced ledger.",
            workspace_path=str(smith),
            project_id=pid,
            status=SessionStatus.COMPLETED,
            created_at=now - timedelta(hours=2),
        )
        r_smith_file = Session(
            task="Export PDF",
            summary="Exported quarterly report.",
            workspace_path=str(plain),
            project_id=pid,
            status=SessionStatus.COMPLETED,
            created_at=now - timedelta(hours=3),
        )
        r_smith_named = Session(
            task="Call Smith team",
            summary="Follow up scheduled.",
            workspace_path=str(plain),
            project_id=pid,
            status=SessionStatus.COMPLETED,
            created_at=now - timedelta(hours=4),
        )
        r_plain = Session(
            task="Update internal handbook",
            summary="Formatting fixed.",
            workspace_path=str(plain),
            project_id=pid,
            status=SessionStatus.COMPLETED,
            created_at=now - timedelta(hours=5),
        )
        db.add_all([r_hartleys, r_smith_folder, r_smith_file, r_smith_named, r_plain])

        # Chats in this project.
        c_hartleys = ChatThreadRecord(
            title="Hartleys Q2 review",
            project_id=pid,
            setup_json=json.dumps({"workspace_dir": str(hartleys)}),
            updated_at=now - timedelta(minutes=20),
        )
        c_smith_folder = ChatThreadRecord(
            title="Private payroll chat",
            project_id=pid,
            setup_json=json.dumps({"workspace_dir": str(smith)}),
            updated_at=now - timedelta(minutes=15),
        )
        c_smith_title = ChatThreadRecord(
            title="Smith onboarding checklist",
            project_id=pid,
            setup_json=json.dumps({"workspace_dir": str(plain)}),
            updated_at=now - timedelta(minutes=10),
        )
        c_plain = ChatThreadRecord(
            title="Weekly office standup",
            project_id=pid,
            setup_json=json.dumps({"workspace_dir": str(plain)}),
            updated_at=now - timedelta(minutes=5),
        )
        db.add_all([c_hartleys, c_smith_folder, c_smith_title, c_plain])

        # Coding sessions under plain (one whose WorkEntry touched a Smith file).
        code_smith = ChatThreadRecord(
            title="Parse exported sheet",
            surface=BUILD_SURFACE,
            setup_json=json.dumps({"workspace_dir": str(plain)}),
            updated_at=now - timedelta(minutes=30),
        )
        code_plain = ChatThreadRecord(
            title="Tidy CSS tokens",
            surface=BUILD_SURFACE,
            setup_json=json.dumps({"workspace_dir": str(plain)}),
            updated_at=now - timedelta(minutes=25),
        )
        db.add_all([code_smith, code_plain])
        db.commit()

        db.add_all([
            WorkEntry(
                id="we_p03_run",
                kind=KIND_RUN,
                ref=r_smith_file.id,
                folder=str(plain),
                project_id=pid,
                files_json=json.dumps([str(smith / "report.pdf")]),
                files_total=1,
            ),
            WorkEntry(
                id="we_p03_code",
                kind=KIND_CODE,
                ref=code_smith.id,
                folder=str(plain),
                project_id=pid,
                files_json=json.dumps([str(smith / "sheet.xlsx")]),
                files_total=1,
            ),
        ])
        db.commit()
        runs = [r_hartleys, r_smith_folder, r_smith_file, r_smith_named, r_plain]
        for r in runs:
            db.refresh(r)
            db.expunge(r)

    # In Client A (Hartleys) turn: every Smith run/chat/coding session is blocked.
    with wall.turn_scope(wall_env["turn_hartleys"]):
        joined = "\n".join(RA.recent_lines(engine, pid, runs))
        assert "Prepare Hartleys brief" in joined
        assert "Update internal handbook" in joined
        assert "Hartleys Q2 review" in joined
        assert "Weekly office standup" in joined
        assert "Tidy CSS tokens" in joined
        # All 5 Smith leaks must be absent!
        for forbidden in (
            "Reconcile accounts",
            "Export PDF",
            "Call Smith team",
            "Private payroll chat",
            "Smith onboarding checklist",
            "Parse exported sheet",
        ):
            assert forbidden not in joined, (forbidden, joined)

    # Un-walled non-client turn sees unowned activity without leaking confirmed client Smith (C13-A3).
    with wall.turn_scope(wall_env["turn_plain"]):
        plain_lines = "\n".join(RA.recent_lines(engine, pid, runs))
        assert "Weekly office standup" in plain_lines
        assert "Smith onboarding checklist" not in plain_lines

    # Client Smith's own turn and owner screens see Smith's activity.
    with wall.turn_scope(wall_env["turn_smith"]):
        smith_lines = "\n".join(RA.recent_lines(engine, pid, runs))
        assert "Smith onboarding checklist" in smith_lines
    with wall.owner_screen():
        owner_lines = "\n".join(RA.recent_lines(engine, pid, runs))
        assert "Smith onboarding checklist" in owner_lines

    # Fail closed on TurnWall(ok=False) or unreadable client store under a client turn.
    with wall.turn_scope(TurnWall(ok=False)):
        assert RA.recent_lines(engine, pid, runs) == []

    monkeypatch.setattr(store, "load_wall_map", lambda eng: (_ for _ in ()).throw(RuntimeError("locked")))
    with wall.turn_scope(wall_env["turn_hartleys"]):
        assert RA.recent_lines(engine, pid, runs) == []
