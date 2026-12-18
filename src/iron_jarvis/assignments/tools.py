"""``assign_work`` — an agent hands a job to another agent's queue (v1.296.0).

Unlike ``spawn_agent``/``delegate`` (which RUN a child now and wait for it),
this QUEUES: the assignment waits until the named agent is free, and the
caller gets back an id and one sentence. The same targets are refused as at
``AssignmentStore.create`` (unknown, supervisor, a definition carrying
``delegate``, a remote); the nesting depth rides the caller's own
assignment (an assignment run queueing an assignment is depth 2, the cap),
so a chain of agents cannot queue work for each other without bound.

PERMISSION TIER: the same as ``spawn_agent`` — ``ask`` by default (seeded in
``platform.py`` beside the registration), never ``allow``: queueing a run
spends a whole session of someone's allowance. NOT on any builtin roster
(the supervisor and planner already delegate — ``_COLLAB_TOOLS`` sits on
both, so this is not added there); a custom agent opts in through its tool
list.
"""

from __future__ import annotations

import logging
from typing import Any

from ..tools.base import Tool, ToolContext, ToolResult

log = logging.getLogger("iron_jarvis.assignments.tools")

ASSIGNMENT_ORIGIN_PREFIX = "assignment:"


def caller_assignment_depth(engine, session_id: str) -> int:
    """0 when the calling session is not itself an assignment run; else that
    assignment's ``depth``. Never raises — an unreadable caller is depth 0."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import Session
        from .models import AssignmentRecord

        sid = str(session_id or "")
        if not sid or engine is None:
            return 0
        with session_scope(engine) as db:
            row = db.get(Session, sid)
            origin = str(getattr(row, "origin", "") or "") if row is not None else ""
            if not origin.startswith(ASSIGNMENT_ORIGIN_PREFIX):
                return 0
            asg = db.get(AssignmentRecord, origin[len(ASSIGNMENT_ORIGIN_PREFIX):])
            return int(getattr(asg, "depth", 0) or 0) if asg is not None else 0
    except Exception:  # noqa: BLE001
        log.debug("caller depth read failed", exc_info=True)
        return 0


def caller_is_remote(engine, session_id: str) -> bool:
    """Next leaps 42-b: is the calling run a task another computer sent here
    (origin ``remote:``)? BLOCKING. Unreadable is True (it queues here)."""
    sid = str(session_id or "")
    if not sid or sid == "chat" or engine is None:
        return False
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            row = db.get(Session, sid)
            return row is not None and str(getattr(row, "origin", "") or "").startswith("remote:")
    except Exception:  # noqa: BLE001
        return True



#: H-40 review: where a task was ASKED, for the client wall (never where it
#: runs: the dispatcher reads neither key). A chat's turn has no run the wall
#: can read (``session_id`` "chat"), so its chat and the folder it worked in
#: are kept on the task; ``records_build._agent_task_place`` reads them.
ASKED_IN_THREAD, ASKED_IN_FOLDER = "asked_in_thread", "asked_in_folder"


def _asked_payload(ctx: ToolContext, local_only: bool) -> dict[str, Any]:
    """The payload a queued task starts with: Local only (H-1 review 4, only
    ever ON) and where it was asked. Pure."""
    out: dict[str, Any] = {"local_only": True} if local_only else {}
    thread = str(getattr(ctx, "thread_id", "") or "").strip()
    folder = str(getattr(ctx, "workspace", "") or "").strip()
    if thread:
        out[ASKED_IN_THREAD] = thread
    if folder:
        out[ASKED_IN_FOLDER] = folder
    return out

class AssignWorkTool(Tool):
    name = "assign_work"
    description = (
        "Queue a task for another agent. It does NOT run now: the queued task waits "
        "until that agent is free, then runs as its own session. Use it for work "
        "that can happen later; use spawn_agent when you need the result in this "
        "run. Args: agent (a builtin type like 'builder' or a custom agent's "
        "name), task (self-contained instructions), reason (one line: why), "
        "priority (higher first, default 0), project_id (optional), where "
        "(where it may run: 'here' = this PC, the default; 'any' = any of the "
        "user's computers; or a paired computer's name = this PC or that one. "
        "Another computer takes it only while this PC is busy, that computer "
        "is free and the user turned on 'Send it my queued tasks when it is "
        "free' for it in Settings › Connections › Your other computers)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "agent": {"type": "string"},
            "task": {"type": "string"},
            "reason": {"type": "string"},
            "priority": {"type": "integer"},
            "project_id": {"type": "string"},
            "where": {"type": "string"},
        },
        "required": ["agent", "task"],
    }
    permission_key = "assign_work"

    def __init__(self, platform) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        import asyncio

        store = getattr(self.platform, "assignments", None)
        if store is None:
            return ToolResult(ok=False, output="", error="queued tasks are not available right now")
        agent = str(args.get("agent") or "").strip()
        task = str(args.get("task") or "")
        reason = str(args.get("reason") or "")
        try:
            priority = int(args.get("priority") or 0)
        except (TypeError, ValueError):
            priority = 0
        project_id = str(args.get("project_id") or "") or str(ctx.project_id or "")
        engine = getattr(self.platform, "engine", None)
        depth = await asyncio.to_thread(caller_assignment_depth, engine, ctx.session_id) + 1
        # Next leaps 42-b: where it may run. A run another computer sent here
        # queues only HERE (a task from another computer never goes back
        # into the pool: no ping-pong between two computers).
        from .pool import FROM_ANOTHER_COMPUTER, resolve_where

        try:
            where, where_name = await asyncio.to_thread(resolve_where, self.platform, args.get("where"))
        except ValueError as exc:
            return ToolResult(ok=False, output="", error=str(exc))
        if where != "here" and await asyncio.to_thread(caller_is_remote, engine, ctx.session_id):
            return ToolResult(ok=False, output="", error=FROM_ANOTHER_COMPUTER)
        from ..providers.egress import local_only_now

        try:
            record, created = await asyncio.to_thread(
                store.create,
                agent,
                task,
                project_id=project_id,
                source=f"agent:{ctx.session_id}",
                reason=reason,
                priority=priority,
                depth=depth,
                # H-1 review 4: a job queued inside Local only work (a Local
                # only chat's turn, whose ``session_id`` is "chat" and so no
                # run the dispatcher can read) carries Local only itself; the
                # dispatcher reads it, only ever ON (``payload_local_only``).
                payload=_asked_payload(ctx, local_only_now()),
                where=where,
                where_name=where_name,
            )
        except ValueError as exc:
            return ToolResult(ok=False, output="", error=str(exc))
        disp = getattr(self.platform, "assignment_dispatcher", None)
        if disp is not None:
            try:
                disp.wake()
            except Exception:  # noqa: BLE001
                pass
        who = record.assignee
        return ToolResult(
            ok=True,
            output=f"{record.id}: queued for {who} — it runs when {who} is free",
            data={
                "assignment_id": record.id,
                "assignee": who,
                "created": bool(created),
                "depth": int(record.depth or 0),
            },
        )
