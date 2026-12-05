"""Idea 09, phase 09-b review: ONE step count, in chat and on the page.

09-b made the Workflows page count the steps inside an If or a For each
(``blocks.countSteps``: a For each holding four steps is "5 steps"). Every
door of the daemon that says how many steps a workflow has says the same
number, through ``validate.count_steps`` (its twin):

* ``workflow_create``: its reply ("with 7 step(s)"), its data and its card;
* ``workflow_list``: each workflow's "steps" and its line;
* the saved-workflows line in the chat's system prompt;
* ``workflow_run``: "started workflow … (7 step(s), …)";
* the earlier-versions route: "steps" and the version's words;
* the Undo card's description of a workflow (``records._describe_workflow``);
* the model's builder (``POST /workflows/generate``): its reply.

The workflow is the 09-b fixture's ``chat`` steps: List, a For each holding
Read and an If (Flag / File), then Tell: 3 at the top, 7 in all.
"""

from __future__ import annotations

# Register the workflow tables BEFORE any platform is built.
import iron_jarvis.workflows.models  # noqa: F401
import iron_jarvis.workflows.store  # noqa: F401

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import _saved_workflows_block
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.settings.records import _describe_workflow
from iron_jarvis.tools.base import Reversibility, Tool, ToolContext, ToolResult
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore, version_words
from iron_jarvis.workflows.validate import count_saved, count_steps

FIXTURE = Path(__file__).parent / "fixtures" / "leap09b_dragged_steps.json"
TOOLS = ("t_leap09b_list", "t_leap09b_read", "t_leap09b_flag", "t_leap09b_file")


class _Quiet(Tool):
    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {}}
    description = "test-only"

    def __init__(self, name: str) -> None:
        self.name = name

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        if self.name == "t_leap09b_list":
            return ToolResult(ok=True, output="none", data={"names": []})
        return ToolResult(ok=True, output="ok", data={"total": "0"})


def _chat_steps() -> list:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["chat"]


def _app(tmp_path):
    app = create_app(str(tmp_path))
    for name in TOOLS:
        app.state.platform.registry.register(_Quiet(name))
    return app


def _ctx(platform, tmp_path) -> ToolContext:
    return ToolContext(
        workspace=tmp_path,
        session_id="s",
        agent_run_id="r",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )


def test_the_count_counts_the_steps_inside_a_block():
    steps = _chat_steps()
    assert len(steps) == 3
    assert count_steps(steps) == 7
    assert count_saved(json.dumps(steps)) == 7
    assert count_saved("not json") == 0
    assert count_steps([{"name": "A", "kind": "notify", "steps": [{"name": "x"}]}]) == 1  # not a block


async def test_every_chat_door_says_the_same_count_as_the_page(tmp_path):
    app = _app(tmp_path)
    platform = app.state.platform
    ctx = _ctx(platform, tmp_path)
    steps = _chat_steps()

    # workflow_create: its reply, its data and its card.
    create = platform.registry.get("workflow_create")
    args = {"name": "intake", "steps": steps}
    await create.capture_undo(args, ctx)
    res = await create.execute(args, ctx)
    assert res.ok, res.error
    assert "with 7 step(s)" in res.output
    assert res.data["steps"] == 7
    assert res.data["record_change"]["new"] == "7 steps"

    # workflow_list.
    listed = await platform.registry.get("workflow_list").execute({}, ctx)
    assert [w["steps"] for w in listed.data["workflows"]] == [7]
    assert "intake — 7 step(s)" in listed.output

    # The chat's saved-workflows line.
    assert "intake (7 steps)" in _saved_workflows_block(platform)

    # The Undo card's description.
    assert _describe_workflow({"steps": steps}) == "7 steps"

    # workflow_run. Its run is awaited through the task it starts (no sleep
    # as a wait), and it must have ended before the next change.
    run_tool = platform.registry.get("workflow_run")
    started: list = []
    launch = run_tool._launch

    def _keep(coro, run_id):
        task = launch(coro, run_id)
        started.append(task)
        return task

    run_tool._launch = _keep
    try:
        run = await run_tool.execute({"name": "intake"}, ctx)
    finally:
        run_tool._launch = launch
    assert run.ok, run.error
    assert "(7 step(s)" in run.output
    assert len(started) == 1 and started[0] is not None
    await asyncio.wait_for(started[0], timeout=60)
    with session_scope(platform.engine) as db:
        status = db.get(WorkflowRunRecord, run.data["run_id"]).status
    assert status not in ("running", "resuming"), status

    # The earlier-versions route: a change keeps the old steps as a version.
    WorkflowStore(platform.engine).save("intake", steps, "changed")
    got = TestClient(app).get("/workflows/intake/versions")
    assert got.status_code == 200, got.text
    version = got.json()["versions"][0]
    assert version["steps"] == 7
    assert version["words"].startswith("7 steps: ")
    assert version_words(json.dumps(steps)).startswith("7 steps: ")


async def test_a_step_moved_into_a_box_says_the_steps_changed_on_its_card(tmp_path):
    """Moving a step into a box keeps the count (7 steps either way), so the
    change card and the put-back card say the steps changed instead of the
    same words on both sides (09-b review); a change of count reads as before."""
    app = _app(tmp_path)
    platform = app.state.platform
    ctx = _ctx(platform, tmp_path)
    steps = _chat_steps()
    assert (await platform.registry.get("workflow_create").execute({"name": "intake", "steps": steps}, ctx)).ok

    # Put Tell inside the For each: still 7 steps.
    moved = json.loads(json.dumps(steps))
    tell = moved.pop()
    moved[1]["steps"].append(tell)
    assert count_steps(moved) == 7
    got = await platform.registry.get("workflow_update").execute({"name": "intake", "steps": moved}, ctx)
    assert got.ok, got.error
    card = got.data["record_change"]
    assert (card["old"], card["new"]) == ("7 steps", "7 steps (steps changed)")

    # Putting the earlier version back is a change of the same kind.
    back = await platform.registry.get("workflow_put_back").execute({"name": "intake"}, ctx)
    assert back.ok, back.error
    card = back.data["record_change"]
    assert (card["old"], card["new"]) == ("7 steps", "7 steps (steps changed)")

    # A change of count says the counts only.
    fewer = await platform.registry.get("workflow_update").execute({"name": "intake", "steps": steps[:2]}, ctx)
    assert fewer.ok, fewer.error
    assert (fewer.data["record_change"]["old"], fewer.data["record_change"]["new"]) == ("7 steps", "6 steps")


class _Builder:
    def __init__(self, text: str):
        self.text = text

    async def complete(self, *, system, messages, tools):
        return LLMResponse(text=self.text)


def test_the_builders_reply_says_the_same_count(tmp_path):
    app = _app(tmp_path)
    builder = _Builder(json.dumps({"name": "Intake", "description": "names", "steps": _chat_steps()}))
    app.state.platform.providers.get = lambda *a, **k: builder
    r = TestClient(app).post("/workflows/generate", json={"description": "for each name …"})
    assert r.status_code == 200, r.text
    assert "with 7 step(s)" in r.json()["reply"]


def test_the_canvas_refuses_the_same_depth_the_save_check_does():
    """The canvas refuses a drop deeper than ``moves.MAX_NESTING`` before
    Save would; it is the daemon's ``validate.MAX_NESTING``, read from the
    source (line endings normalised: CI checks out with CRLF)."""
    import re

    from iron_jarvis.workflows.validate import MAX_NESTING

    src = (Path(__file__).resolve().parents[1] / "dashboard" / "components" / "workflow" / "moves.ts").read_bytes()
    text = src.decode("utf-8").replace("\r\n", "\n")
    found = re.findall(r"^export const MAX_NESTING = (\d+);$", text, re.M)
    assert found == [str(MAX_NESTING)]
