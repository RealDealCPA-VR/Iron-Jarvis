"""Native Swarm built-in tools (v1.805.0).

Seven tools gated strictly through ``tools/registry.py`` and armed ONLY when a
coding session runs with ``team.mode == "swarm"``:

* Lead tools (:data:`SWARM_LEAD_TOOLS`):
  ``swarm_plan``, ``swarm_spawn``, ``swarm_post``, ``swarm_read``,
  ``swarm_wait``, ``swarm_merge``, ``swarm_retire``.
* Worker tools (:data:`SWARM_WORKER_TOOLS`):
  ``swarm_post``, ``swarm_read``, ``swarm_wait``.

Defaulting to NOT armed in ``CODING_TOOLS``, ``LOCAL_CODING_TOOLS``, plain chat,
or any agent roster keeps Solo and Standard Team sessions and every prompt
golden 100% byte-identical. Every tool also refuses cleanly when invoked
outside an active :class:`~iron_jarvis.harness.swarm.SwarmSession`
(``ACTIVE_SWARM is None``), and Lead-only tools refuse calls from workers.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .swarm import (
    SPAWNABLE_ROLES,
    SwarmRefused,
    SwarmSession,
    current_actor,
    current_swarm,
)

SWARM_PLAN = "swarm_plan"
SWARM_SPAWN = "swarm_spawn"
SWARM_POST = "swarm_post"
SWARM_READ = "swarm_read"
SWARM_WAIT = "swarm_wait"
SWARM_MERGE = "swarm_merge"
SWARM_RETIRE = "swarm_retire"

#: Tools armed for the Swarm Lead (``coordinator``) only when ``team.mode == "swarm"``.
SWARM_LEAD_TOOLS: tuple[str, ...] = (
    SWARM_PLAN,
    SWARM_SPAWN,
    SWARM_POST,
    SWARM_READ,
    SWARM_WAIT,
    SWARM_MERGE,
    SWARM_RETIRE,
)
#: Tools armed for persistent Swarm workers.
SWARM_WORKER_TOOLS: tuple[str, ...] = (
    SWARM_POST,
    SWARM_READ,
    SWARM_WAIT,
)
#: All Swarm built-in tool names.
SWARM_ALL_TOOLS: tuple[str, ...] = SWARM_LEAD_TOOLS

NO_ACTIVE_SWARM = (
    "This tool can only be used during an active Swarm coding session."
)
LEAD_ONLY_REFUSAL = (
    "Only the team lead can use {tool}; workers can only use swarm_post, swarm_read, and swarm_wait."
)


def _require_swarm(*, lead_only: bool, tool_name: str) -> tuple[SwarmSession | None, str, ToolResult | None]:
    swarm = current_swarm()
    if swarm is None or swarm.is_closed:
        return None, "", ToolResult(ok=False, error=NO_ACTIVE_SWARM)
    actor = current_actor()
    if lead_only and actor != "coordinator":
        return None, actor, ToolResult(ok=False, error=LEAD_ONLY_REFUSAL.format(tool=tool_name))
    return swarm, actor, None


def _format_messages(messages: list[dict[str, Any]]) -> str:
    if not messages:
        return "(no messages)"
    lines = []
    for m in messages:
        lines.append(f"#{m['seq']} [{m.get('time', '')}] {m.get('agent', '')}: {m.get('text', '')}")
    return "\n".join(lines)


#: C16-A15 (P2): Sane upper bound for `swarm_wait` timeout_s.
MAX_WAIT_TIMEOUT_S = 300.0


def _use_direct_board_offload(swarm: Any, method_name: str) -> bool:
    """True when *swarm* is a live SwarmSession without an instance-level
    monkeypatch on *method_name*, so blocking board disk I/O runs in
    ``asyncio.to_thread`` while ``_emit`` still runs on the event loop."""
    return (
        isinstance(swarm, SwarmSession)
        and method_name not in getattr(swarm, "__dict__", {})
    )


class SwarmPlanTool(Tool):
    name = SWARM_PLAN
    description = (
        "Publish or update the shared Swarm plan (goal, threads, and per-worker task summaries) "
        "on the Swarm board so every worker and the user see the structure of the work. Lead only."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short swarm title."},
            "goal_title": {"type": "string", "description": "Goal heading."},
            "goal_line": {"type": "string", "description": "One-sentence definition of done."},
            "threads": {
                "type": "array",
                "description": "List of work threads ({id, title, goal, tasks}).",
                "items": {"type": "object"},
            },
            "tasks": {
                "type": "object",
                "description": "Map of worker name -> short task summary.",
            },
        },
        "required": ["goal_title"],
    }
    permission_key = SWARM_PLAN
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, _actor, err = _require_swarm(lead_only=True, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        goal_title = str(a.get("goal_title") or "").strip()
        goal_line = str(a.get("goal_line") or "").strip()
        if not goal_title and not goal_line:
            return ToolResult(ok=False, error="Provide a goal_title for the Swarm plan.")
        threads = a.get("threads") if isinstance(a.get("threads"), list) else None
        tasks = a.get("tasks") if isinstance(a.get("tasks"), dict) else None
        title = str(a.get("title") or "").strip() or None
        try:
            if _use_direct_board_offload(swarm, "set_plan"):
                if swarm.is_closed:
                    raise SwarmRefused("This Swarm session is already closed.")
                plan = await asyncio.to_thread(
                    swarm.board.set_plan,
                    goal={"title": goal_title, "line": goal_line},
                    threads=threads,
                    tasks=tasks,
                    title=title,
                )
                swarm._emit("swarm_plan", plan)
            else:
                plan = await asyncio.to_thread(
                    swarm.set_plan,
                    goal={"title": goal_title, "line": goal_line},
                    threads=threads,
                    tasks=tasks,
                    title=title,
                )
        except SwarmRefused as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(
            ok=True,
            output=f"Updated the swarm plan: {plan.get('title') or goal_title}.",
            data=plan,
        )


class SwarmSpawnTool(Tool):
    name = SWARM_SPAWN
    description = (
        "Start a persistent named worker (or a sharded group <name>-1..N when `tasks` is given) "
        "on one of the user's chosen team models. Lead only. Use workspace='worktree' for parallel "
        "authors editing files at the same time, or workspace='inherit' for readers and reviewers."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Lowercase worker name (or base name when tasks is set)."},
            "role": {
                "type": "string",
                "enum": list(SPAWNABLE_ROLES),
                "description": "Worker role: doer, reviewer, researcher, or integrator.",
            },
            "brief": {"type": "string", "description": "Self-contained assignment brief and definition of done."},
            "model_seat": {
                "type": "string",
                "description": "Optional team seat id or member name from the user's chosen team.",
            },
            "workspace": {
                "type": "string",
                "enum": ["inherit", "worktree"],
                "description": "'inherit' shares the session folder; 'worktree' gives an isolated branch copy.",
            },
            "tasks": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of per-worker slice targets creating <name>-1..N in parallel.",
            },
        },
        "required": ["name", "role", "brief"],
    }
    permission_key = SWARM_SPAWN
    # C10-A9 (P1): Spawns persistent workers and git worktrees with no Undo
    # journal inverse; marked IRREVERSIBLE so coding-session Rewind lists it
    # honestly in commands instead of refusing rewind.
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, _actor, err = _require_swarm(lead_only=True, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        tasks_raw = a.get("tasks")
        tasks = [str(t) for t in tasks_raw] if isinstance(tasks_raw, list) else None
        ws = str(a.get("workspace") or "inherit").strip().lower()
        try:
            spawned = await swarm.spawn_worker(
                name=str(a.get("name") or ""),
                role=str(a.get("role") or ""),
                brief=str(a.get("brief") or ""),
                model_seat=str(a.get("model_seat") or ""),
                workspace=ws,  # type: ignore[arg-type]
                tasks=tasks,
            )
        except Exception as exc:  # noqa: BLE001 — SwarmRefused / GitRefused in plain words
            return ToolResult(ok=False, error=str(exc))
        names = ", ".join(item["name"] for item in spawned)
        return ToolResult(
            ok=True,
            output=f"Started {len(spawned)} swarm worker{'s' if len(spawned) != 1 else ''}: {names}.",
            data={"workers": spawned, "head": swarm.board.head},
        )


class SwarmPostTool(Tool):
    name = SWARM_POST
    description = (
        "Post a message to the shared Swarm board. Use @name, @prefix, or @all to wake specific "
        "teammates; include [done] when your assigned work is complete."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Message text to post to the shared board."},
        },
        "required": ["text"],
    }
    permission_key = SWARM_POST
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, actor, err = _require_swarm(lead_only=False, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        text = str((args or {}).get("text") or "").strip()
        if not text:
            return ToolResult(ok=False, error="Write a non-empty message to post to the swarm board.")
        try:
            if _use_direct_board_offload(swarm, "post_as"):
                if swarm.is_closed:
                    raise SwarmRefused("This Swarm session is already closed.")
                msg = await asyncio.to_thread(swarm.board.post, actor, text)
                w = swarm._workers.get(actor)
                if w is not None:
                    w.posts_made += 1
                    if msg.get("done"):
                        w.step_posted_done = True
                swarm._emit("swarm_message", msg)
            else:
                msg = await asyncio.to_thread(swarm.post_as, actor, text)
        except (SwarmRefused, ValueError) as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(
            ok=True,
            output=f"Posted #{msg['seq']} as {actor}.",
            data=msg,
        )


class SwarmReadTool(Tool):
    name = SWARM_READ
    description = (
        "Read messages from the shared Swarm board (oldest first), or read the live roster status "
        "when status=true."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "since": {"type": "integer", "description": "Return messages after this sequence number."},
            "limit": {"type": "integer", "description": "Maximum messages to return (default 20)."},
            "seqs": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Exact message sequence numbers to read.",
            },
            "status": {"type": "boolean", "description": "When true, return the live roster instead of messages."},
        },
    }
    permission_key = SWARM_READ
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: C6-A3 (P0): Board messages posted by workers can carry attacker-controlled
    #: external content — scan and fence before feeding back into the Lead turn.
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, actor, err = _require_swarm(lead_only=False, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        if bool(a.get("status")):
            snap = await asyncio.to_thread(swarm.board.read_snapshot, after=0)
            members = snap.get("members") or []
            lines = [
                f"- {m['name']} ({m.get('swarm_role', m['role'])}) [{m['state']}] "
                f"stream={m.get('stream_state', 'idle')} model={m.get('model', '')} last_post=#{m.get('last_post_seq', 0)}"
                for m in members
            ]
            return ToolResult(
                ok=True,
                output="\n".join(lines) or "(no members)",
                data={"members": members, "head": snap["head"], "streams": snap.get("streams", [])},
            )
        raw_since = a.get("since")
        if raw_since is None:
            since = 0
        elif isinstance(raw_since, bool):
            return ToolResult(ok=False, error="Pass an integer sequence number for `since`.")
        else:
            try:
                since = max(0, int(raw_since))
            except (TypeError, ValueError):
                return ToolResult(ok=False, error="Pass an integer sequence number for `since`.")

        raw_limit = a.get("limit")
        if raw_limit is None:
            limit = 20
        elif isinstance(raw_limit, bool):
            return ToolResult(ok=False, error="Pass a positive integer for `limit`.")
        else:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                return ToolResult(ok=False, error="Pass a positive integer for `limit`.")

        seqs_raw = a.get("seqs")
        seqs: list[int] | None = None
        if seqs_raw is not None:
            if not isinstance(seqs_raw, list):
                return ToolResult(ok=False, error="`seqs` must be a list of integer sequence numbers.")
            seqs = []
            for item in seqs_raw:
                if isinstance(item, bool):
                    return ToolResult(ok=False, error="`seqs` must contain integer sequence numbers.")
                try:
                    seqs.append(int(item))
                except (TypeError, ValueError):
                    return ToolResult(ok=False, error="`seqs` must contain integer sequence numbers.")

        msgs = await asyncio.to_thread(
            swarm.board.read_messages, since=since, limit=limit, seqs=seqs
        )
        if msgs and not getattr(ctx, "rehearsal_id", ""):
            await asyncio.to_thread(swarm.board.mark_read, actor, msgs[-1]["seq"])
        return ToolResult(
            ok=True,
            output=_format_messages(msgs),
            data={"messages": msgs, "head": swarm.board.head},
        )


class SwarmWaitTool(Tool):
    name = SWARM_WAIT
    description = (
        "Park at zero tokens until another swarm member posts a message mentioning you (or @all), "
        "or any message when mentions_only=false. Pass the highest sequence number you have read as `since`."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "since": {"type": "integer", "description": "Highest message sequence number already read."},
            "mentions_only": {
                "type": "boolean",
                "description": "True (default) wakes only on @your-name, @prefix, or @all; false wakes on any post.",
            },
            "timeout_s": {
                "type": "number",
                "description": "Optional maximum wait time in seconds.",
            },
        },
        "required": ["since"],
    }
    permission_key = SWARM_WAIT
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: C6-A3 (P0): Board messages returned from swarm_wait can carry untrusted
    #: worker content — scan and fence before feeding back into the Lead turn.
    returns_untrusted_content = True

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, actor, err = _require_swarm(lead_only=False, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        raw_since = a.get("since")
        if isinstance(raw_since, bool) or raw_since is None:
            return ToolResult(ok=False, error="Pass an integer sequence number for `since`.")
        try:
            since = max(0, int(raw_since))
        except (TypeError, ValueError):
            return ToolResult(ok=False, error="Pass an integer sequence number for `since`.")
        mentions_only = True if a.get("mentions_only") is None else bool(a.get("mentions_only"))
        timeout_raw = a.get("timeout_s")
        timeout_s: float | None = None
        if timeout_raw is not None:
            if isinstance(timeout_raw, bool):
                return ToolResult(
                    ok=False,
                    error=f"timeout_s must be a finite number of seconds between 0 and {int(MAX_WAIT_TIMEOUT_S)}.",
                )
            try:
                parsed_timeout = float(timeout_raw)
            except (TypeError, ValueError):
                return ToolResult(
                    ok=False,
                    error=f"timeout_s must be a finite number of seconds between 0 and {int(MAX_WAIT_TIMEOUT_S)}.",
                )
            if not math.isfinite(parsed_timeout) or parsed_timeout < 0.0 or parsed_timeout > MAX_WAIT_TIMEOUT_S:
                return ToolResult(
                    ok=False,
                    error=f"timeout_s must be a finite number of seconds between 0 and {int(MAX_WAIT_TIMEOUT_S)}.",
                )
            timeout_s = parsed_timeout

        msgs = await swarm.board.wait_for_mention(
            actor,
            since,
            mentions_only=mentions_only,
            timeout_s=timeout_s,
        )
        if not msgs:
            reason = "Swarm closed while waiting." if swarm.is_closed else "No matching messages arrived before timeout."
            return ToolResult(
                ok=True,
                output=reason,
                data={"messages": [], "head": swarm.board.head, "timed_out": not swarm.is_closed},
            )
        return ToolResult(
            ok=True,
            output=_format_messages(msgs),
            data={"messages": msgs, "head": swarm.board.head, "timed_out": False},
        )


class SwarmMergeTool(Tool):
    name = SWARM_MERGE
    description = (
        "Commit clean changes from a worker's isolated copy (refusing secret files) and merge them "
        "into the coding session's folder. Aborts cleanly on any clash. Lead only."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "worker": {"type": "string", "description": "Name of the worker whose branch to merge."},
            "message": {"type": "string", "description": "Optional commit / merge message."},
        },
        "required": ["worker"],
    }
    permission_key = SWARM_MERGE
    # C10-A9 (P1): Commits and merges worktree branches into git history with
    # no Undo journal inverse; marked IRREVERSIBLE so Rewind stays truthful.
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, _actor, err = _require_swarm(lead_only=True, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        worker = str(a.get("worker") or "").strip()
        if not worker:
            return ToolResult(ok=False, error="Name the worker to merge.")
        message = str(a.get("message") or "").strip()
        try:
            res = await swarm.merge_worker(worker, message=message)
        except SwarmRefused as exc:
            return ToolResult(ok=False, error=str(exc))
        if res.get("ok"):
            return ToolResult(ok=True, output=str(res.get("summary") or "Merged."), data=res)
        return ToolResult(
            ok=False,
            error=str(res.get("summary") or "Merge did not go through."),
            data=res,
        )


class SwarmRetireTool(Tool):
    name = SWARM_RETIRE
    description = (
        "Permanently stop a finished swarm worker and clean up its temporary copy of the folder. "
        "Merge any work you want to keep before retiring. Lead only."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "worker": {"type": "string", "description": "Name of the worker to retire."},
            "cleanup_worktree": {
                "type": "boolean",
                "description": "True (default) removes the worker's temporary folder copy and ij/swarm/ branch.",
            },
        },
        "required": ["worker"],
    }
    permission_key = SWARM_RETIRE
    # C10-A9 (P1): Permanently removes a worker's worktree and ij/swarm/*
    # branch with no Undo journal inverse; marked IRREVERSIBLE so Rewind lists
    # it in commands instead of bricking Rewind.
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        swarm, _actor, err = _require_swarm(lead_only=True, tool_name=self.name)
        if err is not None or swarm is None:
            return err or ToolResult(ok=False, error=NO_ACTIVE_SWARM)
        a = args or {}
        worker = str(a.get("worker") or "").strip()
        if not worker:
            return ToolResult(ok=False, error="Name the worker to retire.")
        cleanup = True if a.get("cleanup_worktree") is None else bool(a.get("cleanup_worktree"))
        try:
            res = await swarm.retire_worker(worker, cleanup_worktree=cleanup)
        except SwarmRefused as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(
            ok=True,
            output=f"Retired swarm worker {res['worker']}.",
            data=res,
        )


def swarm_tools() -> list[Tool]:
    """Construct all seven Native Swarm built-in tools."""
    return [
        SwarmPlanTool(),
        SwarmSpawnTool(),
        SwarmPostTool(),
        SwarmReadTool(),
        SwarmWaitTool(),
        SwarmMergeTool(),
        SwarmRetireTool(),
    ]


__all__ = [
    "LEAD_ONLY_REFUSAL",
    "NO_ACTIVE_SWARM",
    "SWARM_ALL_TOOLS",
    "SWARM_LEAD_TOOLS",
    "SWARM_MERGE",
    "SWARM_PLAN",
    "SWARM_POST",
    "SWARM_READ",
    "SWARM_RETIRE",
    "SWARM_SPAWN",
    "SWARM_WAIT",
    "SWARM_WORKER_TOOLS",
    "SwarmMergeTool",
    "SwarmPlanTool",
    "SwarmPostTool",
    "SwarmReadTool",
    "SwarmRetireTool",
    "SwarmSpawnTool",
    "SwarmWaitTool",
    "swarm_tools",
]
