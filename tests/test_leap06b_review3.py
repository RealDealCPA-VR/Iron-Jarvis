"""Leap 06-b final check: a rehearsal's pre-check never refuses a step that
only works after an earlier HELD change.

A tool's rehearsal pre-check has two kinds of test: WHERE a path points
(always: a refusal is what the real run would say), and the DISK'S STATE
(a file, folder or download is there, a hunk applies, a plan is unwritten),
made only while the rehearsal has held no change yet. After one, the disk
is not what the real run would see: the call is held as it would run, and
the report says "Steps after the first change were worked out without it,
so the real run may differ." Each case is a pair: the rehearsal, and the
real run (or, where a real run needs a model, the converse: nothing held,
the thing really missing, still refused, which is true).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Project, ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.tools import rehearsal_runs as RR
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workflows.engine import WorkflowEngine
from iron_jarvis.workflows.store import WorkflowStore

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

GUESS = "Steps after the first change were worked out without it, so the real run may differ."
PATCH = "*** Begin Patch\n*** Update File: new.txt\n@@\n-a\n+b\n*** End Patch"


def _no_model():
    async def never(**kw):
        raise AssertionError("a model was called")
        yield  # pragma: no cover

    return never


@pytest.fixture
def daemon(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.router.stream = _no_model()
    p.notifier.notify = lambda *a, **k: {"mock": {"ok": True}}  # type: ignore[method-assign]
    folder = tmp_path / "work"
    folder.mkdir()
    with session_scope(p.engine) as db:
        proj = Project(name="Acme", root=str(folder))
        db.add(proj)
        db.commit()
        pid = proj.id
    return p, folder, pid


async def _rehearse(p, name: str) -> dict:
    started = await RR.start(p, "workflow", name)
    driver = RR._DRIVERS.get(started["id"])
    if driver is not None:
        await driver
    return await asyncio.to_thread(RR.report, p, started["id"])


async def test_wp_a_patch_of_a_file_a_held_write_made_is_held_not_refused(daemon):
    p, folder, pid = daemon
    WorkflowStore(p.engine).save("Write then patch", [
        {"name": "W", "kind": "tool", "tool": "write_file", "args": {"path": "new.txt", "content": "a\n"}},
        {"name": "P", "kind": "tool", "tool": "apply_patch", "args": {"patch": PATCH}},
    ], project_id=pid)
    view = await _rehearse(p, "Write then patch")
    assert view["status"] == "ready", view
    assert view["refused"] == [], view["refused"]
    assert len(view["would"]) == 2 and view["would"][0]["words"] == "write new.txt", view["would"]
    assert view["guessed_after"] is True and view["guessed_words"] == GUESS
    assert not (folder / "new.txt").exists()
    # The real run completes, and the file holds "b".
    wf = WorkflowStore(p.engine).load_def("Write then patch")
    engine = WorkflowEngine(p)
    run = await engine.run_record(engine.create_record(wf), wf)
    assert run.status == "completed", run.outputs_json
    assert (folder / "new.txt").read_text(encoding="utf-8").strip() == "b"


async def test_wp_converse_nothing_held_and_no_file_the_patch_is_still_refused(daemon):
    p, folder, pid = daemon
    WorkflowStore(p.engine).save("Patch only", [
        {"name": "P", "kind": "tool", "tool": "apply_patch", "args": {"patch": PATCH}},
    ], project_id=pid)
    view = await _rehearse(p, "Patch only")
    assert view["would"] == [] and len(view["refused"]) == 1, view
    assert "apply_patch verification failed" in view["refused"][0]["why"], view["refused"]


async def test_a_patch_outside_the_folder_is_refused_even_after_a_hold(daemon):
    p, folder, pid = daemon
    WorkflowStore(p.engine).save("Patch out", [
        {"name": "W", "kind": "tool", "tool": "write_file", "args": {"path": "new.txt", "content": "a\n"}},
        {"name": "P", "kind": "tool", "tool": "apply_patch",
         "args": {"patch": "*** Begin Patch\n*** Add File: ../out.txt\n+x\n*** End Patch"}},
    ], project_id=pid)
    view = await _rehearse(p, "Patch out")
    assert [r["words"] for r in view["refused"]], view
    assert "outside the session's folder" in view["refused"][0]["why"], view["refused"]


# --------------------------------------------------------------------------- #
# Through the registry, a rehearsal's own run (its id is the session's)
# --------------------------------------------------------------------------- #


def _ctx(p, folder, rid: str) -> ToolContext:
    return ToolContext(workspace=folder, session_id=rid, agent_run_id=rid, config=p.config,
                       event_bus=p.event_bus, engine=p.engine, rehearsal_id=rid)


async def _call(p, ctx, name: str, args: dict[str, Any]):
    tool = p.registry.get(name)
    await p.registry.invoke(name, args, ctx, p.permissions, None, session_allow=[tool.perm_key()])
    with session_scope(p.engine) as db:
        return list(db.exec(select(ToolInvocation).where(
            ToolInvocation.session_id == ctx.session_id, ToolInvocation.tool == name)))[-1].would


CASES = {
    # A step that makes the folder / file (held), then the one that needs it.
    "process_start": ({"path": "sub/keep.txt", "content": "x"}, {"command": "echo hi", "cwd": "sub"}),
    "batch_documents": ({"path": "docs/a.txt", "content": "x"}, {"folder": "docs"}),
    "download_manage": ({"path": "x.txt", "content": "x"},
                        {"download": "dl_9", "action": "move", "to": "Elsewhere"}),
}


@pytest.mark.parametrize("name", sorted(CASES))
async def test_after_a_held_write_a_state_test_is_skipped(daemon, name):
    p, folder, pid = daemon
    write, args = CASES[name]
    ctx = _ctx(p, folder, f"reh_{name}")
    assert await _call(p, ctx, "write_file", write) == "run"
    assert await _call(p, ctx, name, args) in ("run", "ask")


@pytest.mark.parametrize("name", sorted(CASES))
async def test_converse_nothing_held_a_missing_thing_is_still_refused(daemon, name):
    p, folder, pid = daemon
    _write, args = CASES[name]
    ctx = _ctx(p, folder, f"reh_alone_{name}")
    assert await _call(p, ctx, name, args) == "refuse"


async def test_process_start_real_run_starts_in_a_folder_an_earlier_step_made(daemon):
    """The real side of the process_start pair: the write makes ``sub``, and
    the start in it is not refused."""
    p, folder, pid = daemon
    ctx = ToolContext(workspace=folder, session_id="real", agent_run_id="real", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    await p.registry.invoke("write_file", {"path": "sub/keep.txt", "content": "x"}, ctx, p.permissions, None)
    tool = p.registry.get("process_start")
    res = await p.registry.invoke("process_start", {"command": "echo hi", "cwd": "sub"}, ctx, p.permissions,
                                  None, session_allow=[tool.perm_key()])
    assert "not a folder" not in str(res.error or ""), res.error
    stop = p.registry.get("process_stop")
    if res.ok and stop is not None and isinstance(res.data, dict) and res.data.get("id"):
        await p.registry.invoke("process_stop", {"id": res.data["id"]}, ctx, p.permissions, None,
                                session_allow=[stop.perm_key()])


async def test_a_path_test_still_runs_after_a_hold(daemon):
    p, folder, pid = daemon
    ctx = _ctx(p, folder, "reh_where")
    assert await _call(p, ctx, "write_file", {"path": "a.txt", "content": "x"}) == "run"
    assert await _call(p, ctx, "process_start", {"command": "echo hi", "cwd": ".."}) == "refuse"
    assert await _call(p, ctx, "write_file", {"path": "../out.txt", "content": "x"}) == "refuse"


async def test_keep_it_on_a_rules_rehearsal_makes_an_ok_for_the_patch_step(tmp_path):
    """05-c: a refused row gets no OK, so a patch refused on a guess would
    leave the hands-off rule stopping at "Needs you" for work it can do.
    Held as it would ask, it gets its OK."""
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
    from iron_jarvis.reflex import limits as L

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    intake = tmp_path / "Intake"
    intake.mkdir()
    p.permissions._base["apply_patch"] = "ask"
    # An agent whose roster has the patch tool (a builder's run is not armed
    # with it from these words).
    p.agents_registry.register("patcher", "You write and patch files.", ["write_file", "apply_patch"])
    rule = p.reflex.add(name="Patch it", source="webhook", match="patch-it", action="session",
                        task_template="Patch {text}", workspace_root=str(intake), agent_name="patcher")
    state = {"n": 0}
    rounds = [[ToolCall(id="w", name="write_file", arguments={"path": "new.txt", "content": "a\n"})],
              [ToolCall(id="p", name="apply_patch", arguments={"patch": PATCH})]]

    async def scripted(**kw):
        i = state["n"]
        state["n"] += 1
        if i < len(rounds):
            resp = LLMResponse(text="", tool_calls=rounds[i])
        else:
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    p.router.stream = scripted
    started = await RR.start(p, "rule", "Patch it")
    view = await asyncio.to_thread(RR.report, p, started["id"])
    for _ in range(600):  # the rule's run settles the report (polled on the loop)
        if view["status"] != "running":
            break
        await asyncio.sleep(0.05)
        view = await asyncio.to_thread(RR.report, p, started["id"])
    assert view["status"] == "ready", view
    assert view["refused"] == [], [(r["words"], r.get("why")) for r in view["refused"]]
    # The patch is held as the real run would meet it: it asks first.
    assert [(w["kind"], w["would"]) for w in view["would"]] == [("write", "run"), ("change", "ask")], view["would"]
    await RR.keep(p, view["id"])
    kept = L.decoded(p.reflex.get(rule.id))
    assert any(p.grants.get(g).tool == "apply_patch" for g in kept["grants"]), kept
    assert not (intake / "new.txt").exists()
