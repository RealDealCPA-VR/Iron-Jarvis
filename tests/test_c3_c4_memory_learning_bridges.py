"""Regression tests for Phase 1 connections C3 and C4:

C3:
  (a) Build > Code hosted sessions populate ``files_json``, ``files_total`` and
      ``outcome`` on ``KIND_TOOL_CODE`` ``WorkEntry`` rows from their bounded
      ``events.jsonl`` log (safely degrading when the log is missing).
  (b) Completed ``WorkflowRunRecord`` rows (with a folder or project root) and
      folder-resolved phone turns (``owner == "daemon"``) are ingested into
      ``WorkEntry``, while rehearsals, running workflows and non-folder phone
      turns stay excluded.
  (c) Already-computed monthly/yearly ``WorkRollup`` summaries are exposed by
      ``work_history`` strictly behind the Client Wall (``wall.may_tell``),
      Local-only rules, and never on the phone or for another app.
  (d) Accepted ``HarnessLibraryRecord`` lessons are exposed via
      ``profile/share.py`` (global share excludes client folders; folder-scoped
      share respects the Client Wall so Chat and Agents in that folder benefit).

C4:
  (a) Client-scoped corrections (naming a confirmed client like
      ``"for Hartleys, always use cash basis"`` or ``"for this client, ..."``
      inside a confirmed client's folder) propose a client-scoped preference
      instead of being discarded by ``_ONE_OFF``, and on Keep promote into the
      client store without leaking to global readers.
  (b) Built-in agents (``builder``, ``researcher``, etc.) with a repeated
      shortfall cluster emit a concrete reviewable proposal (folder-scoped
      ``HarnessLibraryRecord`` lesson or pattern-scoped ``reflected`` preference
      suggestion) in Improvements through ``coach/engine.py`` and
      ``improve/night_review.py``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.coach import engine as coach_engine
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.ids import new_id, utcnow
from iron_jarvis.core.models import (
    AgentRun,
    AgentType,
    ChatThreadRecord,
    Project,
    Session,
    SessionStatus,
    ToolInvocation,
    UndoJournal,
)
from iron_jarvis.harness import library as HLib
from iron_jarvis.harness.library_models import ACCEPTED, KIND_LESSON, PROPOSED, HarnessLibraryRecord
from iron_jarvis.hosted import events as hosted_events
from iron_jarvis.hosted import store as hosted_store
from iron_jarvis.improve import night_review as NR
from iron_jarvis.learning import corrections as corr
from iron_jarvis.learning import preferences as prefs
from iron_jarvis.learning.engine import LearningEngine
from iron_jarvis.learning.models import STATUS_DECLINED, STATUS_PROPOSED, LessonRecord
from iron_jarvis.profile import share
from iron_jarvis.providers import failure_words as FW
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import collect, keys, rollups
from iron_jarvis.workmap import tools as WT
from iron_jarvis.workmap.clients import block as client_block
from iron_jarvis.workmap.clients import store as cstore
from iron_jarvis.workmap.clients import wall
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkEntry, WorkRecap
from iron_jarvis.workflows.models import WorkflowRunRecord


def _platform(tmp_path: Path) -> SimpleNamespace:
    engine = make_engine(tmp_path / "c3c4.db")
    init_db(engine)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    cfg = SimpleNamespace(home=home, default_provider="mock", default_model="mock")
    p = SimpleNamespace(engine=engine, config=cfg, event_bus=None, providers=None, router=None)
    p.learning = LearningEngine(engine)
    p.coach = coach_engine.CoachEngine(p)
    return p


def _confirm_client(p: SimpleNamespace, name: str, folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    out = cstore.create(p, folder=str(folder), name=name)
    return str(out["client"]["id"])


# --------------------------------------------------------------------------- #
# C3(a): Build › Code files & outcome in WorkEntry
# --------------------------------------------------------------------------- #


def test_c3a_hosted_collects_files_and_outcome_and_handles_missing_log(tmp_path: Path):
    p = _platform(tmp_path)
    repo = tmp_path / "shop_repo"
    repo.mkdir()

    s1 = hosted_store.create(p.engine, harness="codex", folder=str(repo), title="Add checkout",
                             harness_session_id="hs-1")
    log_path = hosted_events.session_dir(p.config.home, s1.id) / "events.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {"type": "tool", "kind": "write", "status": "done", "path": "src/checkout.py"},
        {"type": "tool", "kind": "edit", "status": "done", "path": str(repo / "src" / "cart.py")},
        {"type": "tool", "kind": "edit", "status": "failed", "path": "src/broken.py"},
        {"type": "done", "stop": "completed"},
    ]
    log_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    s2 = hosted_store.create(p.engine, harness="claude-code", folder=str(repo), title="Missing log fail",
                             harness_session_id="hs-2", last_error="CLI exited with code 1")
    s3 = hosted_store.create(p.engine, harness="codex", folder=str(repo), title="Interrupted run",
                             harness_session_id="hs-3")
    log3 = hosted_events.session_dir(p.config.home, s3.id) / "events.jsonl"
    log3.parent.mkdir(parents=True, exist_ok=True)
    log3.write_text(json.dumps({"type": "done", "stop": "interrupted"}) + "\n", encoding="utf-8")

    wm = work_map(p.engine, p.config.home)
    wm.refresh(force=True)
    with session_scope(p.engine) as db:
        e1 = db.get(WorkEntry, f"tool_code:{s1.id}")
        e2 = db.get(WorkEntry, f"tool_code:{s2.id}")
        e3 = db.get(WorkEntry, f"tool_code:{s3.id}")

    assert e1 is not None
    assert e1.outcome == "completed"
    assert e1.files_total == 2
    files1 = [(keys.file_name(f["path"]), f["how"]) for f in json.loads(e1.files_json)]
    assert files1 == [("cart.py", "changed"), ("checkout.py", "made")]

    assert e2 is not None
    assert e2.files_total == 0
    assert e2.outcome == "failed"

    assert e3 is not None
    assert e3.outcome == "cancelled"

    # Appending another edit updates the log stamp and rebuilds the row.
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "tool", "kind": "write", "status": "done", "path": "tests/test_checkout.py"}) + "\n")
    wm.refresh(force=True)
    with session_scope(p.engine) as db:
        e1_updated = db.get(WorkEntry, f"tool_code:{s1.id}")
    assert e1_updated is not None and e1_updated.files_total == 3


# --------------------------------------------------------------------------- #
# C3(b): Completed Workflows & folder-resolved Phone turns in WorkEntry
# --------------------------------------------------------------------------- #


def test_c3b_completed_workflows_ingested_and_rehearsals_excluded(tmp_path: Path):
    p = _platform(tmp_path)
    wf_folder = tmp_path / "Quarterly"
    wf_folder.mkdir()
    proj_folder = tmp_path / "ProjRoot"
    proj_folder.mkdir()

    with session_scope(p.engine) as db:
        proj = Project(name="Proj", root=str(proj_folder))
        db.add(proj)
        db.commit()
        db.refresh(proj)
        pid = proj.id

        # Step session with a journalled file.
        step_sid = new_id("sess")
        inv = ToolInvocation(session_id=step_sid, agent_run_id="r1", tool="write_file", ok=True)
        db.add(inv)
        db.commit()
        db.refresh(inv)
        db.add(UndoJournal(
            action_id=inv.id, session_id=step_sid, tool="write_file", kind="file_delete",
            pre_inline=json.dumps({"path": "summary.md"}),
        ))

        wf_ok = WorkflowRunRecord(
            workflow_name="monthly_close", status="completed", folder=str(wf_folder),
            session_ids_json=json.dumps([step_sid]),
            outputs_json=json.dumps({"report": "Closed cleanly"}),
            finished_at=utcnow(),
        )
        wf_proj = WorkflowRunRecord(
            workflow_name="proj_sync", status="completed", project_id=pid, folder="",
            local_only=True, finished_at=utcnow(),
        )
        wf_running = WorkflowRunRecord(workflow_name="still_running", status="running", folder=str(wf_folder))
        wf_rehearsal = WorkflowRunRecord(
            workflow_name="dry_run", status="completed", folder=str(wf_folder), rehearsal_id="reh_1",
        )
        wf_nofolder = WorkflowRunRecord(workflow_name="scratch_only", status="completed", folder="")
        db.add_all([wf_ok, wf_proj, wf_running, wf_rehearsal, wf_nofolder])
        db.commit()
        ok_id, proj_wf_id = wf_ok.id, wf_proj.id

    wm = work_map(p.engine, p.config.home)
    wm.refresh(force=True)
    with session_scope(p.engine) as db:
        rows = {e.id: e for e in db.exec(select(WorkEntry))}
        live = collect.live_state(db, [("run", ok_id), ("run", proj_wf_id)])

    assert set(rows) == {f"run:{ok_id}", f"run:{proj_wf_id}"}
    e_ok = rows[f"run:{ok_id}"]
    assert e_ok.outcome == "completed"
    assert e_ok.origin == "workflow:monthly_close"
    assert e_ok.files_total == 1
    assert keys.file_name(json.loads(e_ok.files_json)[0]["path"]) == "summary.md"
    assert "Closed cleanly" in e_ok.note

    e_proj = rows[f"run:{proj_wf_id}"]
    assert e_proj.folder_key == keys.folder_key(proj_folder)
    assert e_proj.local_only is True

    assert live[("run", ok_id)]["local_only"] is False
    assert live[("run", proj_wf_id)]["local_only"] is True


def test_c3b_folder_resolved_phone_turns_collected_and_plain_phone_excluded(tmp_path: Path):
    p = _platform(tmp_path)
    website = tmp_path / "Website"
    website.mkdir()
    hartleys = tmp_path / "Clients" / "Hartleys"
    _confirm_client(p, "Hartleys", hartleys)

    # Seed Website and Hartleys folders on record via regular chats.
    with session_scope(p.engine) as db:
        seed_web = ChatThreadRecord(
            title="Deploy landing page",
            setup_json=json.dumps({"workspace_dir": str(website)}),
            messages_json=json.dumps([
                {"role": "user", "content": "deploy"},
                {"role": "assistant", "content": "done"},
            ]),
        )
        seed_hart = ChatThreadRecord(
            title="Hartleys Q1",
            setup_json=json.dumps({"workspace_dir": str(hartleys)}),
            messages_json=json.dumps([
                {"role": "user", "content": "q1"},
                {"role": "assistant", "content": "done"},
            ]),
        )
        # Phone turn naming the Website folder explicitly.
        phone_named = ChatThreadRecord(
            title="Phone check on Website", owner="daemon",
            messages_json=json.dumps([
                {"role": "user", "content": "in the website folder, what is left to do?"},
                {"role": "assistant", "content": "Just the footer link."},
            ]),
        )
        # Phone turn with explicit resolved phone_folder in setup_json.
        phone_explicit = ChatThreadRecord(
            title="Phone explicit folder", owner="daemon",
            setup_json=json.dumps({"phone_folder": str(website)}),
            messages_json=json.dumps([
                {"role": "user", "content": "check status"},
                {"role": "assistant", "content": "all green"},
            ]),
        )
        # Plain phone turn (workspace_dir only, generic message) -> MUST stay excluded.
        phone_plain = ChatThreadRecord(
            title="Plain phone chat", owner="daemon",
            setup_json=json.dumps({"workspace_dir": str(website)}),
            messages_json=json.dumps([
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ]),
        )
        db.add_all([seed_web, seed_hart, phone_named, phone_explicit, phone_plain])
        db.commit()
        ids = (seed_web.id, seed_hart.id, phone_named.id, phone_explicit.id, phone_plain.id)

    wm = work_map(p.engine, p.config.home)
    wm.refresh(force=True)
    with session_scope(p.engine) as db:
        rows = {e.id: e for e in db.exec(select(WorkEntry))}

    assert f"chat:{ids[2]}" in rows
    assert rows[f"chat:{ids[2]}"].folder_key == keys.folder_key(website)
    assert rows[f"chat:{ids[2]}"].origin == "phone"
    assert f"chat:{ids[3]}" in rows
    assert rows[f"chat:{ids[3]}"].origin == "phone"
    assert f"chat:{ids[4]}" not in rows


# --------------------------------------------------------------------------- #
# C3(c): WorkRollup exposed in work_history behind Client Wall
# --------------------------------------------------------------------------- #


async def test_c3c_work_history_exposes_rollups_behind_client_wall_and_blocks_phone(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(B, "_local_zone", lambda: timezone.utc)
    p = _platform(tmp_path)
    baker = tmp_path / "Clients" / "Baker"
    smith = tmp_path / "Clients" / "Smith"
    bid = _confirm_client(p, "Baker", baker)
    _confirm_client(p, "Smith", smith)

    when = datetime(2026, 3, 15, 12, 0)
    with session_scope(p.engine) as db:
        chat = ChatThreadRecord(
            title="Baker March close",
            setup_json=json.dumps({"workspace_dir": str(baker)}),
            messages_json=json.dumps([
                {"role": "user", "content": "close march"},
                {"role": "assistant", "content": "done", "documents": [str(baker / "march.xlsx")]},
            ]),
            updated_at=when,
        )
        db.add(chat)
        db.commit()
        db.refresh(chat)
        tid = chat.id
        db.add(WorkRecap(
            id=f"chat:{tid}", kind="chat", ref=tid, state=RECAP_KEPT,
            text="Done: Closed March.\nDecided: Use FIFO inventory method.",
            source_updated=when.isoformat(),
        ))
        db.commit()

    wm = work_map(p.engine, p.config.home)
    wm.refresh(force=True)
    cmap = cstore.load_wall_map(p.engine)
    assert rollups.refresh_client(p.engine, cmap, bid) is True

    tool = WT.WorkHistoryTool(p)
    ctx = SimpleNamespace(thread_id="", session_id="chat")

    # Owner names Baker -> rollups are returned and formatted.
    with wall.turn_scope(wall.turn_wall(p.engine, "", "what did we do for Baker in March?")):
        res = await tool.execute(
            {"client": "Baker", "after": "2026-03-01", "before": "2026-03-31"}, ctx,
        )
    assert res.ok
    assert "rollups" in res.data and len(res.data["rollups"]) >= 1
    assert any(r["key"] == "2026-03" and r["pieces"] == 1 for r in res.data["rollups"])
    assert "Monthly / yearly summary on record:" in res.output
    assert "Use FIFO inventory method." in res.output

    # Inside Smith's folder naming Baker -> Client Wall blocks Baker's rollups.
    with wall.turn_scope(wall.turn_wall(p.engine, str(smith), "what did we do for Baker in March?")):
        blocked = await tool.execute(
            {"client": "Baker", "after": "2026-03-01", "before": "2026-03-31"}, ctx,
        )
    assert blocked.ok
    assert "rollups" not in blocked.data
    assert "Use FIFO inventory method." not in blocked.output

    # On the phone -> rollups are NEVER returned.
    with FW.phone_surface(), wall.turn_scope(wall.turn_wall(p.engine, "", "what did we do for Baker in March?")):
        phone_res = await tool.execute(
            {"client": "Baker", "after": "2026-03-01", "before": "2026-03-31"}, ctx,
        )
    assert phone_res.ok
    assert "rollups" not in phone_res.data
    assert "Monthly / yearly summary on record:" not in phone_res.output
    assert "Use FIFO inventory method." not in phone_res.output


# --------------------------------------------------------------------------- #
# C3(d): Accepted harness/library folder lessons in profile/share
# --------------------------------------------------------------------------- #


def test_c3d_profile_share_exposes_accepted_library_lessons_respecting_client_wall(tmp_path: Path):
    p = _platform(tmp_path)
    shop = tmp_path / "Code" / "shop"
    shop.mkdir(parents=True)
    hart = tmp_path / "Clients" / "Hartleys"
    smith = tmp_path / "Clients" / "Smith"
    _confirm_client(p, "Hartleys", hart)
    _confirm_client(p, "Smith", smith)

    with session_scope(p.engine) as db:
        db.add_all([
            HarnessLibraryRecord(
                folder_key=HLib.folder_key(shop), folder=str(shop), kind=KIND_LESSON,
                status=ACCEPTED, text="Run pytest with -n 4 in shop.",
                signature=HLib.signature(HLib.folder_key(shop), KIND_LESSON, "", "Run pytest with -n 4 in shop."),
                decided_at=utcnow(),
            ),
            HarnessLibraryRecord(
                folder_key=HLib.folder_key(shop), folder=str(shop), kind=KIND_LESSON,
                status=PROPOSED, text="Unaccepted draft lesson.",
                signature=HLib.signature(HLib.folder_key(shop), KIND_LESSON, "", "Unaccepted draft lesson."),
            ),
            HarnessLibraryRecord(
                folder_key=HLib.folder_key(hart), folder=str(hart), kind=KIND_LESSON,
                status=ACCEPTED, text="Hartleys uses custom export schema v2.",
                signature=HLib.signature(HLib.folder_key(hart), KIND_LESSON, "", "Hartleys uses custom export schema v2."),
                decided_at=utcnow(),
            ),
        ])
        db.commit()

    # Global share: includes non-client accepted lesson, excludes proposed & client-folder lessons.
    global_share = share.render_content(p.engine)["text"]
    assert share.LESSONS_HEADER in global_share
    assert "Run pytest with -n 4 in shop." in global_share
    assert "Unaccepted draft lesson." not in global_share
    assert "Hartleys uses custom export schema v2." not in global_share

    # Folder-scoped share in Hartleys' own turn: includes Hartleys' accepted lesson.
    hart_turn = wall.turn_wall(p.engine, str(hart), "help with export")
    hart_block = share.render_folder_lessons(p.engine, str(hart), turn=hart_turn)
    assert "Hartleys uses custom export schema v2." in hart_block

    # Folder-scoped share in Smith's turn asking about Hartleys' folder: blocked by Client Wall.
    smith_turn = wall.turn_wall(p.engine, str(smith), "Hartleys")
    assert share.render_folder_lessons(p.engine, str(hart), turn=smith_turn) == ""


# --------------------------------------------------------------------------- #
# C4(a): Client-scoped corrections -> proposed client preference -> Keep
# --------------------------------------------------------------------------- #


async def test_c4a_client_scoped_correction_proposes_and_promotes_on_keep(tmp_path: Path):
    p = _platform(tmp_path)
    hart = tmp_path / "Clients" / "Hartleys"
    hid = _confirm_client(p, "Hartleys", hart)

    # Global style detector still rejects client-scoped one-offs.
    assert not corr.is_correction("answer in spanish for this client")
    assert not corr.is_correction("for Hartleys, always use cash basis")

    # Naming a confirmed client produces a client-scoped preference proposal (not silently kept).
    body = SimpleNamespace(
        messages=[SimpleNamespace(role="user", content="for Hartleys, always use cash basis")],
        workspace_dir="", project_id="", thread_id="t1", pane_id="",
    )
    sug = await prefs.suggest_for_turn(p, body)
    assert sug is not None
    assert sug["client_id"] == hid
    assert sug["client_name"] == "Hartleys"
    assert sug["text"] == "Always use cash basis."

    # Before Keep: waiting in suggested, NOT yet confirmed in client store or client_block.
    assert cstore.preferences(p.engine, hid) == []
    assert "cash basis" not in client_block.client_block(p, folder=str(hart), local=False)
    assert any(item["id"] == sug["id"] for item in prefs.list_preferences(p.engine)["suggested"])

    # After Keep: promoted to the client store, told in Hartleys' folder, absent from global readers.
    kept = prefs.keep(p.engine, sug["id"])
    assert kept.text == "Always use cash basis."
    assert [x["text"] for x in cstore.preferences(p.engine, hid)] == ["Always use cash basis."]
    assert "Always use cash basis." in client_block.client_block(p, folder=str(hart), local=False)
    assert not any("cash basis" in (r.text or "").lower() for r in p.learning.lessons(scope=None, limit=200))
    assert "cash basis" not in share.render_content(p.engine)["text"].lower()

    # Folder-scoped "for this client" inside Hartleys' folder also proposes for Hartleys.
    body_folder = SimpleNamespace(
        messages=[SimpleNamespace(role="user", content="answer in spanish for this client")],
        workspace_dir=str(hart), project_id="", thread_id="t2", pane_id="",
    )
    sug2 = await prefs.suggest_for_turn(p, body_folder)
    assert sug2 is not None and sug2["client_id"] == hid
    assert "spanish" in sug2["text"].lower()

    # Declining prevents re-proposing the same client preference.
    dec = prefs.decline(p.engine, sug2["id"])
    assert dec.status == STATUS_DECLINED
    assert await prefs.suggest_for_turn(p, body_folder) is None


# --------------------------------------------------------------------------- #
# C4(b): Built-in agent shortfall cluster -> reviewable proposal
# --------------------------------------------------------------------------- #


async def test_c4b_builtin_agent_folder_cluster_emits_library_lesson_and_refuses_prompt_edit(tmp_path: Path):
    p = _platform(tmp_path)
    repo = tmp_path / "billing_app"
    repo.mkdir()

    with session_scope(p.engine) as db:
        for i in range(3):
            s = Session(
                task=f"fix billing bug {i}", agent_type=AgentType.BUILDER, agent_name="builder",
                status=SessionStatus.FAILED, workspace_path=str(repo),
                provider="claude-cli", model="claude-sonnet-4-6",
                created_at=utcnow() - timedelta(hours=1),
                finished_at=utcnow() - timedelta(minutes=50),
            )
            db.add(s)
            db.commit()
            db.refresh(s)
            r = AgentRun(session_id=s.id, steps=4, agent_type=AgentType.BUILDER)
            db.add(r)
            db.commit()
            db.refresh(r)
            # Trigger retry-loop cluster (>= 2 failures of same tool per run).
            db.add(ToolInvocation(session_id=s.id, agent_run_id=r.id, tool="write_file", ok=False,
                                  output="PermissionError: file locked"))
            db.add(ToolInvocation(session_id=s.id, agent_run_id=r.id, tool="write_file", ok=False,
                                  output="PermissionError: file locked"))
        db.commit()

    # Editing built-in prompt directly stays refused.
    assert await p.coach.propose("builder") is None
    assert p.coach.last_reason == coach_engine.REASON_BUILTIN

    # Built-in lesson emits a folder-scoped HarnessLibraryRecord proposal.
    got = await p.coach.propose_builtin_lesson("builder", announce=False)
    assert got is not None
    assert got["kind"] == "lesson"
    assert got["folder"] == str(repo)
    row = HLib.get(p.engine, got["id"])
    assert row is not None and row.status == PROPOSED and row.kind == KIND_LESSON

    # Dedupe: calling again while pending emits nothing.
    assert await p.coach.propose_builtin_lesson("builder", announce=False) is None

    # Owner can accept it cleanly via the library door.
    accepted = HLib.accept(p.engine, got["id"])
    assert accepted.status == ACCEPTED


async def test_c4b_night_review_emits_reviewable_proposal_for_builtin_pattern_cluster(tmp_path: Path):
    p = _platform(tmp_path)
    p.config.night_review = True
    p.config.night_review_notice = True
    p.config.night_review_requests = 6
    p.config.autonomy_kill_switch = False
    p.config.self_dev_enabled = False
    p.config.build_reflect = False

    now = datetime(2026, 11, 20, 23, 30)
    yesterday = datetime(2026, 11, 20, 14, 0)
    with session_scope(p.engine) as db:
        for i in range(4):
            s = Session(
                task=f"audit invoices {i}", agent_type=AgentType.BUILDER, agent_name="builder",
                status=SessionStatus.FAILED, max_steps=10, summary="out of steps",
                provider="claude-cli", model="claude-sonnet-4-6",
                created_at=yesterday + timedelta(minutes=i),
                finished_at=yesterday + timedelta(minutes=i + 1),
            )
            db.add(s)
            db.commit()
            db.refresh(s)
            r = AgentRun(session_id=s.id, steps=10, agent_type=AgentType.BUILDER)
            db.add(r)
            db.commit()
            db.refresh(r)
            db.add(ToolInvocation(session_id=s.id, agent_run_id=r.id, tool="read_file", ok=True,
                                  output="ok", args_json=json.dumps({"path": f"inv-{i}.pdf"})))
        db.commit()

    # Run _run_coach directly through night_review's matcher and runner.
    start, end = yesterday - timedelta(hours=1), yesterday + timedelta(hours=2)
    jobs = NR._coach_jobs(p, start, end)
    (job,) = [j for j in jobs if j["target"] == "builder"]
    assert job["kind"] == "builtin"

    entry, made = await NR._run_coach(p, job, "2026-11-20")
    assert entry["result"] == NR.MADE
    assert entry.get("asked") is False
    assert len(made) == 1 and made[0]["kind"] == "preference"

    with session_scope(p.engine) as db:
        rec = db.get(LessonRecord, made[0]["ref"])
    assert rec is not None and rec.status == STATUS_PROPOSED and rec.source == prefs.SOURCE_REFLECTED
    assert NR._still_waiting(p.engine, made) == 1
