"""Agent-facing Motivation Layer tools (§19 tool interface).

``goal_add`` lets an agent (or the user via the agent loop) record a *standing
goal* Iron Jarvis should carry forward; ``goal_list`` reads them back. Recording
a goal NEVER acts on it — whether a goal ever turns into a self-initiated session
is governed entirely by the goal's autonomy dial + budget and the global
``config.autonomy_enabled`` flag, which are OFF / suggest-only by default. Both
tools are constructed with the assembled ``platform`` (like the scheduling tool)
and operate on ``platform.intent``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..tools.base import Reversibility, Tool, ToolContext, ToolResult


class GoalAddTool(Tool):
    """Record a standing goal for Iron Jarvis to deliberate toward later."""

    name = "goal_add"
    description = (
        "Record a STANDING GOAL Iron Jarvis should keep working toward over time "
        "(e.g. 'keep my inbox under 20 unread', 'ship the v2 docs'). This only "
        "records the intent — it never acts on its own. Whether a goal ever leads "
        "to a self-initiated action is gated by its autonomy dial (default "
        "'suggest', i.e. propose-only) and the global autonomy switch (off by "
        "default). Use this for an intent Iron Jarvis should keep in mind, not one-off "
        "tasks. Work the user wants KEPT AT UNTIL IT IS DONE ('keep chasing the "
        "suppliers until every quote is in, don't stop after one go') is goal_start: "
        "an agent works on it in tries until its check passes or its budget is reached. "
        "A schedule only repeats at set times and never knows when the work is finished."
    )
    permission_key = "goal_add"
    # Calm UI redesign (AUDIT §6.3): a goal recorded from chat has an Undo (it
    # removes the goal) — settings.records holds the snapshot/restore. The
    # engine mints the id, so the capture is named after the write.
    reversibility = Reversibility.REVERSIBLE
    input_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "category": {"type": "string"},
            "priority": {"type": "integer", "minimum": 1, "maximum": 5},
        },
        "required": ["text"],
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        from ..settings.records import capture_create_undo

        return await capture_create_undo(self.platform, "goal", "", pending=True)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # H-1: recorded inside Local only work, its words reach a model only
        # inside a Local only scope (``IntentEngine.deliberate`` / ``_execute``).
        from ..providers.egress import local_only_now

        try:
            rec = self.platform.intent.add_goal(
                args.get("text") or "",
                source="inferred",  # an agent recorded it on the user's behalf
                category=args.get("category", "general"),
                priority=int(args.get("priority", 3)),
                **({"local_only": True} if local_only_now() else {}),
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        data: dict[str, Any] = {"id": rec.id, "autonomy_level": rec.autonomy_level, "status": rec.status}
        try:
            from ..settings.records import bind_created, create_card

            bind_created(rec.id)
            card = create_card("goal", rec.id, f"{rec.status}, {rec.autonomy_level}", label=f"Goal “{rec.text}”")
        except Exception:  # noqa: BLE001 — a card never fails the tool
            card = None
        if card:
            data["record_change"] = card
        return ToolResult(
            ok=True,
            output=f"recorded standing goal: {rec.text}",
            data=data,
        )


class GoalListTool(Tool):
    """List the standing goals Iron Jarvis is holding."""

    name = "goal_list"
    description = (
        "List the standing goals Iron Jarvis is currently holding (and their status/dial), and "
        "the goals from chat (each runs as agent work; listed apart, by id, each with its list: "
        "what is done and still to do, kept from one try to the next)."
    )
    permission_key = "goal_list"
    input_schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["active", "paused", "done", "abandoned"]}
        },
    }

    def __init__(self, platform) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # v1.435.0 (chat-first plan, Wave 3 group I): the GOALS FROM CHAT
        # (goal contracts, goals/) are listed too — chat could not see them.
        # Both reads are SQLite: off the event loop.
        from ..providers.failure_words import answers_the_phone
        from ..settings.records_history import contract_lines, contract_rows
        from ..workmap.clients import wall as _wall

        status = args.get("status")
        # H-36 part F: the TURN's client wall (read in the turn's own
        # context), as work_history's rows and Your day's entries pass it.
        turn, phone = _wall.current(), answers_the_phone()

        def _read():
            goals_ = self.platform.intent.list_goals(status=status)
            contracts_ = contract_rows(self.platform, status)
            return (*_walled_goals(self.platform, turn, phone, goals_, contracts_),)

        goals, contracts, left, left_words = await asyncio.to_thread(_read)
        results = [
            {
                "id": g.id, "text": g.text, "category": g.category,
                "priority": g.priority, "autonomy_level": g.autonomy_level,
                "status": g.status,
            }
            for g in goals
        ]
        lines = [
            f"- [{r['status']} p{r['priority']} {r['autonomy_level']}] {r['text']}"
            for r in results
        ]
        # Additive ONLY when there is one: without goals from chat the output
        # and the data are exactly what they were.
        lines += contract_lines(contracts)
        data: dict[str, Any] = {"goals": results, "count": len(results)}
        if contracts:
            data["contracts"] = contracts
            data["contract_count"] = len(contracts)
        if left:
            lines.append(left_words)
            data["left_out"] = left
        return ToolResult(ok=True, output="\n".join(lines), data=data)


def _walled_goals(platform: Any, turn: Any, phone: bool, goals: list[Any],
                  contracts: list[dict[str, Any]]) -> "tuple[list[Any], list[dict[str, Any]], int, str]":
    """H-36 part F: the goals and the goals from chat the turn's client wall
    lets through (``settings/records_day_wall.DayWall``): a standing goal by
    its words (named attribution: it has no folder), a goal from chat by the
    chat it was set up from (its folder) and its name and contract. What is
    refused is left out and counted in one sentence that names nobody.
    BLOCKING (the client map, the goal store); never raises (unsure: nothing
    named is told)."""
    from ..settings import records_day_wall as DW

    try:
        walled = DW.DayWall.of(getattr(platform, "engine", None), turn, phone=phone)
        if walled.open:
            return goals, contracts, 0, ""
        chats = _contract_chats(platform, [str(c.get("id") or "") for c in contracts])
        places = [DW.Place(text=str(getattr(g, "text", "") or "")) for g in goals]
        for c in contracts:
            cid = str(c.get("id") or "")
            if chats is None:
                places.append(DW.Place(unknown=True))
                continue
            chat = chats.get(cid, "")
            places.append(DW.Place(chats=(chat,) if chat else (),
                                   text=" ".join(str(c.get(k) or "") for k in ("name", "contract", "done_when"))))
        told = walled.told(places)
        kept_goals = [g for g, ok in zip(goals, told[:len(goals)]) if ok]
        kept_contracts = [c for c, ok in zip(contracts, told[len(goals):]) if ok]
        left = len(goals) + len(contracts) - len(kept_goals) - len(kept_contracts)
        return kept_goals, kept_contracts, left, walled.left(left, "goal")
    except Exception:  # noqa: BLE001 — unsure: nothing named is told
        import logging

        logging.getLogger("ironjarvis.motivation").warning("goals could not be checked against the client wall",
                                                           exc_info=True)
        n = len(goals) + len(contracts)
        return [], [], n, DW.left_out_words(n, "goal", in_client=False, wall_ok=False) if n else ""


def _contract_chats(platform: Any, ids: list[str]) -> "dict[str, str] | None":
    """Each goal from chat's own chat (``chat_thread_id``, where it was set
    up), by id; None when the store cannot be read. BLOCKING."""
    from ..settings.records_history import contract_store

    if not ids:
        return {}
    store = contract_store(platform)
    if store is None:
        return None
    try:
        out: dict[str, str] = {}
        for rec in store.list():
            rid = str(getattr(rec, "id", "") or "")
            if rid in ids:
                out[rid] = str(getattr(rec, "chat_thread_id", "") or "")
        return out
    except Exception:  # noqa: BLE001 — unreadable: refused by the caller
        return None


def goal_tools(platform) -> list[Tool]:
    """Build the Motivation Layer agent tools bound to the assembled ``platform``."""
    return [GoalAddTool(platform), GoalListTool(platform)]
