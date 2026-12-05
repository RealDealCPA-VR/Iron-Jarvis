"""Idea 09, phase 09-b: a workflow built only by dragging runs the same as
the one made from chat.

``tests/fixtures/leap09b_dragged_steps.json`` holds both: ``chat``, the steps
a model sends to ``workflow_create`` for "list the names; for each, read its
total; if it is over 5,000 flag it, otherwise file it; then tell me" (only
the fields the tool's schema names, none of the canvas's), and ``dragged``,
the steps the canvas saves for the same workflow built only by adding boxes
from the add menu and dragging steps into, out of and along them
(``dashboard/__tests__/leap-09b-roundtrip.test.ts`` builds them through
``moves.moveNode`` and checks this file).

The chat side goes through the CHAT DOOR: the real ``workflow_create`` tool
saves it on a scratch platform, and what it stored (``steps_json``) is what
runs. The dragged side goes through the save check every door uses. Both run
in the real engine with the real registry, and come out the same: the engine
reads the same steps from both, the same tool calls in the same order, the
same record, the same message.

``starter`` is the canvas's new starter with each block ("Look at every file
in a folder"): it can be saved, and over an empty folder (an unpinned run's
workspace) it runs and says so.
"""

from __future__ import annotations

# Register the workflow tables BEFORE any platform is built.
import iron_jarvis.workflows.models  # noqa: F401

import json
from pathlib import Path

from iron_jarvis.platform import build_platform
from iron_jarvis.tools.base import Reversibility, Tool, ToolContext, ToolResult
from iron_jarvis.workflows.engine import WorkflowEngine, load_workflow, step_to_dict
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workflows.tools import WorkflowCreateTool
from iron_jarvis.workflows.validate import problems

FIXTURE = Path(__file__).parent / "fixtures" / "leap09b_dragged_steps.json"
NAMES = ["alpha", "bravo", "charlie", "delta"]
TOTALS = {"alpha": "120.00", "bravo": "7,500.00", "charlie": "5,000", "delta": "5,000.01"}


class Call(Tool):
    """Records every call, in one list shared by all the test tools."""

    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {}}
    description = "test-only"

    def __init__(self, name: str, calls: list) -> None:
        self.name = name
        self.calls = calls

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        self.calls.append((self.name, dict(args)))
        if self.name == "t_leap09b_list":
            return ToolResult(ok=True, output=f"{len(NAMES)} names", data={"names": list(NAMES)})
        who = str(args.get("name") or "")
        if self.name == "t_leap09b_read":
            return ToolResult(ok=True, output=f"{who}: {TOTALS[who]}", data={"total": TOTALS[who]})
        return ToolResult(ok=True, output=f"{self.name[10:]} {who}")


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _platform(tmp_path, calls: list):
    platform = build_platform(str(tmp_path / "home"))
    for name in ("t_leap09b_list", "t_leap09b_read", "t_leap09b_flag", "t_leap09b_file"):
        platform.registry.register(Call(name, calls))
    return platform


def _engine(platform):
    engine = WorkflowEngine(platform)
    told: list[str] = []
    engine._deliver = lambda message, **kw: (told.append(message) or True, "sent")  # type: ignore[method-assign]
    return engine, told


def _shape(outputs: dict) -> dict:
    """A run's record without what differs from one run to the next."""
    keep = ("status", "summary", "kind", "took", "done", "failed", "skipped", "total")
    return {
        key: {k: v for k, v in out.items() if k in keep}
        for key, out in outputs.items()
        if isinstance(out, dict)
    }


def _ctx(platform, tmp_path) -> ToolContext:
    return ToolContext(
        workspace=tmp_path,
        session_id="s",
        agent_run_id="r",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )


async def _run(platform, steps):
    engine, told = _engine(platform)
    rec = await engine.run(load_workflow({"name": "same", "steps": steps}))
    return rec, json.loads(rec.outputs_json), told


async def _saved_by_chat(tmp_path, calls: list):
    """The chat door: the model's steps through the real workflow_create,
    read back as it stored them."""
    platform = _platform(tmp_path, calls)
    res = await WorkflowCreateTool(platform).execute(
        {"name": "from chat", "steps": _fixture()["chat"]}, _ctx(platform, tmp_path)
    )
    assert res.ok, res.error
    row = WorkflowStore(platform.engine).get("from chat")
    return platform, json.loads(row.steps_json)


async def test_the_chat_steps_are_what_a_model_sends_not_the_canvas_shape(tmp_path):
    fx = _fixture()
    assert fx["chat"] != fx["dragged"]
    canvas_only = {"agent", "task", "group", "on_failure"}

    def fields(steps):
        for st in steps:
            yield from st.keys()
            yield from fields(st.get("steps") or [])
            yield from fields(st.get("else_steps") or [])

    assert not canvas_only & set(fields(fx["chat"]))
    schema = WorkflowCreateTool.input_schema["properties"]["steps"]["items"]["properties"]
    assert set(fields(fx["chat"])) <= set(schema)


async def test_the_engine_reads_the_same_steps_from_both(tmp_path):
    _, stored = await _saved_by_chat(tmp_path / "chat", [])
    dragged = _fixture()["dragged"]
    platform = _platform(tmp_path / "drag", [])
    assert problems(dragged, platform) == []
    read = lambda steps: [step_to_dict(x) for x in load_workflow({"name": "same", "steps": steps}).steps]  # noqa: E731
    assert read(stored) == read(dragged)


async def test_a_workflow_built_by_dragging_runs_the_same_as_the_one_from_chat(tmp_path):
    fx = _fixture()
    chat_calls: list = []
    chat_platform, stored = await _saved_by_chat(tmp_path / "chat", chat_calls)
    chat, chat_out, chat_told = await _run(chat_platform, stored)
    drag_calls: list = []
    drag_platform = _platform(tmp_path / "drag", drag_calls)
    assert problems(fx["dragged"], drag_platform) == []
    drag, drag_out, drag_told = await _run(drag_platform, fx["dragged"])
    assert chat.status == drag.status == "completed", (chat_out, drag_out)
    assert drag_calls == chat_calls
    assert _shape(drag_out) == _shape(chat_out)
    assert drag_told == chat_told == ["Done: 4 of 4 done"]
    # What ran: the list, then per name a read and the lane its total chose.
    assert [c[0][10:] for c in drag_calls] == [
        "list", "read", "file", "read", "flag", "read", "file", "read", "flag",
    ]
    assert drag_out["Each name/2/Big?"]["took"] == "then"
    assert drag_out["Each name/3/Big?"]["took"] == "else"


async def test_the_starter_with_each_block_can_be_saved_and_runs_over_an_empty_folder(tmp_path):
    fx = _fixture()
    platform = build_platform(str(tmp_path / "home"))
    assert problems(fx["starter"], platform) == []
    engine, told = _engine(platform)
    rec = await engine.run(load_workflow({"name": "look-at-every-file", "steps": fx["starter"]}))
    outs = json.loads(rec.outputs_json)
    assert rec.status == "completed", outs
    assert outs["Each file"]["status"] == "completed"
    assert told == [f"Looked at every file in the folder: {outs['Each file']['summary']}."]
