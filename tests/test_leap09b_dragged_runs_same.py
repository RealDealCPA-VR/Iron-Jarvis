"""Idea 09, phase 09-b: a workflow built only by dragging runs the same as
the one made from chat.

``tests/fixtures/leap09b_dragged_steps.json`` holds both: ``chat``, the steps
chat makes for "list the names; for each, read its total; if it is over
5,000 flag it, otherwise file it; then tell me", and ``dragged``, the steps
the canvas saves for the same workflow built only by adding boxes from the
add menu and dragging steps into, out of and along them
(``dashboard/__tests__/leap-09b-roundtrip.test.ts`` builds them through
``moves.moveNode`` and checks this file). Here both go through the save
check every door uses and through real runs of the real engine with the
real registry, and come out the same: the same tool calls in the same
order, the same record, the same message.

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
from iron_jarvis.workflows.engine import WorkflowEngine, load_workflow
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


async def _run(tmp_path, steps):
    calls: list = []
    platform = _platform(tmp_path, calls)
    assert problems(steps, platform) == []
    engine, told = _engine(platform)
    rec = await engine.run(load_workflow({"name": "same", "steps": steps}))
    return rec, json.loads(rec.outputs_json), calls, told


async def test_the_dragged_steps_are_the_chat_steps(tmp_path):
    fx = _fixture()
    assert fx["dragged"] == fx["chat"]


async def test_a_workflow_built_by_dragging_runs_the_same_as_the_one_from_chat(tmp_path):
    fx = _fixture()
    chat, chat_out, chat_calls, chat_told = await _run(tmp_path / "chat", fx["chat"])
    drag, drag_out, drag_calls, drag_told = await _run(tmp_path / "drag", fx["dragged"])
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
