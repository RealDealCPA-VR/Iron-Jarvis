"""Review fix: a workflow that PAUSES keeps working in the same folder.

Release 11 lets a saved workflow work in a folder of its own
(``WorkflowRecord.folder``). The run record did not keep it, and every resume
rebuilt the workflow from the run record alone, so after an answer, a "Wait
until" or a restart the remaining steps quietly worked in a brand-new scratch
folder: files written before the pause were not found after it, and new ones
landed outside the user's folder. A run with no folder lost its scratch
folder the same way.

Pinned, each with the way it would fail:

* after an answer, after a wait ends and after a restart, the steps after the
  pause work in the folder the run started in and find the file written
  before it;
* a run with no folder of its own goes on in the same scratch folder;
* the run keeps the folder it STARTED with, even if the saved workflow's
  folder is changed while it waits;
* a run parked by an older version (no folder on its record) falls back to
  the saved workflow's folder;
* a folder that is gone when the run carries on fails the steps that work in
  it, in plain words, and nothing runs in a stand-in folder.

Time comes from the injected clock of ``workflows/waits``, never a sleep.
"""

from __future__ import annotations

# Register the workflow tables BEFORE any platform is built.
import iron_jarvis.workflows.models  # noqa: F401

import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from iron_jarvis.core.db import dumps, session_scope
from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import Reversibility, Tool, ToolContext, ToolResult
from iron_jarvis.workflows import waits
from iron_jarvis.workflows.engine import WorkflowEngine
from iron_jarvis.workflows.models import WAITING_UNTIL, WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore

pytestmark = pytest.mark.usefixtures("no_network")

T0 = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
NOTE = "made-before-the-pause.txt"


class Stamp(Tool):
    """Writes one file in the folder the step works in (test only)."""

    name = "t_rfwf_stamp"
    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {}}
    description = "test-only"

    def __init__(self) -> None:
        self.where: list[str] = []

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.where.append(str(ctx.workspace))
        (Path(ctx.workspace) / NOTE).write_text("hello", encoding="utf-8")
        return ToolResult(ok=True, output="wrote the note")


class Look(Tool):
    """Finds the file the first step wrote, in the folder it works in."""

    name = "t_rfwf_look"
    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {}}
    description = "test-only"

    def __init__(self) -> None:
        self.where: list[str] = []

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.where.append(str(ctx.workspace))
        if (Path(ctx.workspace) / NOTE).is_file():
            return ToolResult(ok=True, output="found the note")
        return ToolResult(ok=False, error=f"no {NOTE} in {ctx.workspace}")


@pytest.fixture
def clock():
    now = [T0]
    waits.set_clock(lambda: now[0])
    try:
        yield now
    finally:
        waits.set_clock(None)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """Scratch folders go under the test's own folder, never the PC's %TEMP%."""
    d = tmp_path / "scratch"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def _platform(home: Path, stamp: Stamp, look: Look):
    platform = build_platform(str(home))
    platform.registry.register(stamp)
    platform.registry.register(look)
    return platform


def _steps(pause: dict) -> list[dict]:
    return [
        {"name": "Stamp", "kind": "tool", "tool": "t_rfwf_stamp", "args": {}},
        pause,
        {"name": "Look", "kind": "tool", "tool": "t_rfwf_look", "args": {}},
    ]


ASK = {"name": "Approve", "kind": "ask", "message": "Go on?"}
WAIT = {"name": "Wait", "kind": "wait_until", "until": {"time": {"after_minutes": 30}}}


def _save(platform, steps, folder: "Path | None", name: str = "client job"):
    store = WorkflowStore(platform.engine)
    store.save(name, steps, "test", folder=str(folder) if folder is not None else None)
    return store.load_def(name)


def _row(platform, run_id) -> WorkflowRunRecord:
    with session_scope(platform.engine) as db:
        return db.get(WorkflowRunRecord, run_id)


def _outs(rec) -> dict:
    return json.loads(rec.outputs_json or "{}")


@pytest.fixture
def desk(tmp_path, scratch):
    stamp, look = Stamp(), Look()
    folder = tmp_path / "client"
    folder.mkdir()
    return tmp_path, folder, stamp, look


# --------------------------------------------------------------------------- #
# the three ways a run carries on
# --------------------------------------------------------------------------- #


async def test_after_an_answer_the_rest_works_in_the_run_s_folder(desk):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    rec = await engine.run(_save(platform, _steps(ASK), folder))
    assert rec.status == "waiting", rec.outputs_json
    assert stamp.where == [str(folder)]

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "completed", done.outputs_json
    assert look.where == [str(folder)], "the step after the answer worked in a scratch folder"
    assert _outs(done)["Look"]["status"] == "completed"


async def test_after_a_wait_ends_the_rest_works_in_the_run_s_folder(desk, clock):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    rec = await WorkflowEngine(platform).run(_save(platform, _steps(WAIT), folder))
    assert rec.status == WAITING_UNTIL, rec.outputs_json

    keeper = waits.WaitKeeper(platform)
    await keeper.arm_all()
    clock[0] = T0 + timedelta(minutes=30)
    assert await keeper.tick() == [rec.id]
    await keeper.settle()
    done = _row(platform, rec.id)
    assert done.status == "completed", done.outputs_json
    assert look.where == [str(folder)], "the step after the wait worked in a scratch folder"


async def test_after_a_restart_the_rest_works_in_the_run_s_folder(desk):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    rec = await WorkflowEngine(platform).run(_save(platform, _steps(ASK), folder))
    assert rec.status == "waiting"
    # The answer was folded in, then the daemon died before "Look" ran: the
    # start-up reconcile left the run interrupted.
    outs = _outs(rec)
    outs["Approve"] = {"status": "completed", "summary": "User answered: yes", "kind": "ask"}
    with session_scope(platform.engine) as db:
        row = db.get(WorkflowRunRecord, rec.id)
        row.status = "interrupted"
        row.waiting_json = ""
        row.outputs_json = dumps(outs)
        db.add(row)
        db.commit()

    # A restart: a NEW platform on the same home, everything from the database.
    platform2 = _platform(home / "home", stamp, look)
    done = await WorkflowEngine(platform2).resume_interrupted(_row(platform2, rec.id))
    assert done.status == "completed", done.outputs_json
    assert look.where == [str(folder)], "the step after the restart worked in a scratch folder"


async def test_a_run_with_no_folder_goes_on_in_the_same_scratch_folder(desk, scratch):
    home, _folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    rec = await engine.run(_save(platform, _steps(ASK), None))
    assert rec.status == "waiting"
    (first,) = stamp.where
    assert Path(first).parent == scratch

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "completed", done.outputs_json
    assert look.where == [first], "the resume made a second scratch folder"


# --------------------------------------------------------------------------- #
# which folder, and a folder that is gone
# --------------------------------------------------------------------------- #


async def test_the_run_keeps_the_folder_it_started_with_when_the_workflow_changes(desk, tmp_path):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    rec = await engine.run(_save(platform, _steps(ASK), folder))
    other = tmp_path / "elsewhere"
    other.mkdir()
    _save(platform, _steps(ASK), other)  # edited while the run waits

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "completed", done.outputs_json
    assert look.where == [str(folder)]
    assert not (other / NOTE).exists()


async def test_a_run_parked_by_an_older_version_uses_the_saved_workflow_s_folder(desk):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    rec = await engine.run(_save(platform, _steps(ASK), folder))
    # An older version's row: the column was added by the reconciler, NULL.
    with session_scope(platform.engine) as db:
        db.exec(text("UPDATE workflowrunrecord SET folder = NULL WHERE id = :i").bindparams(i=rec.id))
        db.commit()
    old = _row(platform, rec.id)
    assert old.folder is None

    done = await engine.resume_after_answer(old, "yes")
    assert done.status == "completed", done.outputs_json
    assert look.where == [str(folder)]


async def test_a_folder_gone_at_the_resume_fails_its_steps_and_nothing_runs_elsewhere(desk, scratch):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    rec = await engine.run(_save(platform, _steps(ASK), folder))
    shutil.rmtree(folder)

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "failed", done.outputs_json
    assert look.where == [], "the step ran in a stand-in folder"
    summary = _outs(done)["Look"]["summary"]
    assert str(folder) in summary and "not there any more" in summary
    assert "not there any more" in done.notes_json
    assert list(scratch.iterdir()) == [], "a stand-in scratch folder was made"


# --------------------------------------------------------------------------- #
# review round 2: the folder it ACTUALLY works in; only steps that need it
# --------------------------------------------------------------------------- #


async def test_a_run_that_started_without_its_folder_goes_on_in_its_scratch_folder(desk, scratch):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    wf = _save(platform, _steps(ASK), folder)
    shutil.rmtree(folder)  # gone before the run even starts
    rec = await engine.run(wf)
    assert rec.status == "waiting", rec.outputs_json
    assert "not there any more" in rec.notes_json  # release 11's note, as before
    (first,) = stamp.where
    assert Path(first).parent == scratch
    assert _row(platform, rec.id).folder == "", "the run kept a folder it never worked in"

    done = await engine.resume_after_answer(_row(platform, rec.id), "yes")
    assert done.status == "completed", done.outputs_json
    assert look.where == [first], "the resume failed or moved instead of going on in its scratch folder"


async def test_a_time_wait_needs_no_folder_and_still_waits_when_it_is_gone(desk):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    steps = [_steps(ASK)[0], ASK, WAIT]
    rec = await engine.run(_save(platform, steps, folder))
    shutil.rmtree(folder)

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == WAITING_UNTIL, done.outputs_json


async def test_a_file_wait_in_the_gone_folder_fails_in_plain_words(desk):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    inbox_wait = {"name": "Wait", "kind": "wait_until", "until": {"file": {"folder": "inbox", "glob": "*.pdf"}}}
    rec = await engine.run(_save(platform, [_steps(ASK)[0], ASK, inbox_wait], folder))
    assert rec.status == "waiting", rec.outputs_json
    shutil.rmtree(folder)

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "failed", done.outputs_json
    assert "not there any more" in _outs(done)["Wait"]["summary"]


async def test_a_for_each_over_the_gone_folder_lists_nothing_elsewhere(desk, scratch):
    home, folder, stamp, look = desk
    platform = _platform(home / "home", stamp, look)
    engine = WorkflowEngine(platform)
    each = {
        "name": "Each note",
        "kind": "for_each",
        "over": {"files": {"folder": "notes", "glob": "*.txt"}},
        "steps": [{"name": "Look", "kind": "tool", "tool": "t_rfwf_look", "args": {}}],
    }
    rec = await engine.run(_save(platform, [_steps(ASK)[0], ASK, each], folder))
    assert rec.status == "waiting", rec.outputs_json
    shutil.rmtree(folder)
    # A stand-in scratch folder holding a matching file: a listing that went
    # there would work through it as if it were the user's folder.
    (scratch / f"ijwf-{rec.id}" / "notes").mkdir(parents=True)
    (scratch / f"ijwf-{rec.id}" / "notes" / "decoy.txt").write_text("x", encoding="utf-8")

    done = await engine.resume_after_answer(rec, "yes")
    assert done.status == "failed", done.outputs_json
    outs = _outs(done)
    assert "not there any more" in outs["Each note"]["summary"]
    assert [k for k in outs if k.startswith("Each note/")] == [], "it worked through a stand-in folder's files"
    assert look.where == []
