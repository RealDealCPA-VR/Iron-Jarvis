"""The tool a schedule runs a saved desktop task through (next leaps 35-c):
``desktop_replay``.

It is never offered in a chat, never over the outward connection
(``mcpserver/server.py``) and never in a lookup
(``capability_search/index.NOT_FOR_CHAT``): it runs only for a schedule's run
that ``desktop/replay.fire`` started itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult


class DesktopReplayTool(Tool):
    """35-c: a SAVED desktop task, run in the programs' windows step by step
    by code (``desktop/replay.run_steps``), never by a model choosing a press.

    * **Its schedule's door only.** It runs for a run ``desktop/replay.fire``
      started (the ledger's session ``dreplay:<run id>``, registered while it
      runs, with nobody to ask). Any other caller is refused in words
      (:data:`replay.NOT_FROM_HERE`).
    * **Both yeses, every run.** Every program the task works in must let
      Jarvis act in it AND "may run with nobody there", from the same
      publisher; the registry lifts this tool's ask only by the schedule's
      standing OK for these EXACT arguments, the task's name and the hash of
      its ``steps.json`` (``steps``), and the hash is read again here, so an
      edited task asks again.
    * **A denied step tool denies the run** (:attr:`acts_through`).
    """

    name = "desktop_replay"
    description = (
        "Run a recorded task in another program's window (saved from a chat), step by step by code, and check what "
        "shows it worked. Used by a schedule; it asks before it runs."
    )
    permission_key = "desktop_replay"
    input_schema = {
        "type": "object",
        "properties": {
            "task": {"type": "string", "description": "The recorded task's name."},
            "steps": {"type": "string", "description": "The hash of its steps.json."},
        },
        "required": ["task", "steps"],
    }
    risk_class = RiskClass.PAGE_ACTION
    reversibility = Reversibility.IRREVERSIBLE
    returns_untrusted_content = False
    #: Each step runs as one of these; a Deny on any refuses the whole run.
    acts_through: tuple[str, ...] = ("desktop_press", "desktop_type", "desktop_choose", "desktop_key")

    def __init__(self, *, home: Any, programs: Any, registry: Any, artifacts: Any = None) -> None:
        self.home = home
        self.programs = programs
        self.registry = registry
        self.artifacts = artifacts

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only the name and the hash are kept."""
        if not isinstance(args, Mapping):
            return {}
        return {k: str(args.get(k) or "")[:200] for k in ("task", "steps") if k in args}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..browser.replay import DONE, NEEDS_YOU
        from . import replay as R
        from .recording import TaskRefused, load_task

        def refused(words: str, status: str = "refused") -> ToolResult:
            return ToolResult(ok=False, error=words, output=words, data={"status": status})

        args = dict(args or {})
        if not R.with_nobody_there(ctx):
            return refused(R.NOT_FROM_HERE)
        live = R._live_of(ctx)
        if live is not None and live.emergency():
            return refused(
                "Emergency stop is on, so the recorded task did not run. Nothing was done.", status=R.CANCELLED
            )
        try:
            task = await asyncio.to_thread(load_task, self.home, str(args.get("task") or ""))
        except TaskRefused as exc:
            return refused(str(exc))
        if str(args.get("steps") or "") != task.sha:
            return refused(R.CHANGED.format(name=task.name), status=NEEDS_YOU)
        store = self.programs
        if store is None:
            return refused("This install cannot keep which programs Jarvis may act in. Nothing was done.")
        for path, prog in task.programs.items():
            try:
                row = await asyncio.to_thread(store.get, path)
            except Exception:  # noqa: BLE001 — unreadable: not allowed
                row = None
            ok = (
                row is not None and str(row.get("publisher") or "") == prog["publisher"]
                and row.get("access") == "act" and bool(row.get("unattended"))
            )
            if not ok:
                return refused(R.NOBODY_THERE.format(name=prog["name"]), status=NEEDS_YOU)
        result = await R.run_steps(
            task, R.tools_of(self.registry), ctx, stopped=live.stopped if live is not None else None,
            artifacts=self.artifacts, programs=store,
        )
        data = result.data()
        data["status"] = result.status
        text = result.words
        if result.picture_path:
            text += f" Picture: {result.picture_path}"
        return ToolResult(ok=result.status == DONE, output=text, error="" if result.status == DONE else text, data=data)


__all__ = ["DesktopReplayTool"]
