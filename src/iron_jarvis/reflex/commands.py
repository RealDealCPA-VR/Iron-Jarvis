"""The command grammar — operate Iron Jarvis from a phone.

Inbound comm normally turns a message into a free-form supervised session. But a
message that starts with ``/`` is a COMMAND: a fast, deterministic operation —
check status, list/run/cancel workflows, list/query remote agents, list recent
sessions — that replies immediately instead of spinning up an agent.

:meth:`CommandInterpreter.interpret` returns the reply text for a command, or
``None`` when the text is not a command (so the caller falls through to the
normal session path). It never raises — a broken command replies with the error.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..core.db import session_scope
from ..core.logging import get_logger

log = get_logger("reflex.commands")

_HELP = (
    "Iron Jarvis commands:\n"
    "/status — version, model, live work\n"
    "/workflows — list saved workflows\n"
    "/run <name> — start a workflow\n"
    "/runs — recent workflow runs\n"
    "/cancel <run_id> — stop a running workflow\n"
    "/answer <text> — answer a waiting workflow question\n"
    "/code <folder>: <what to do> — start coding work in a folder you have used (add tonight after the folder to queue it for tonight)\n"
    "/code — the coding work you started from your phone today, numbered; stop 1 stops it, /code 1: <what to do next> carries it on in the same session\n"
    "/agents — list remote agents\n"
    "/ask <agent> <task> — ask a remote agent\n"
    "/sessions — recent sessions\n"
    "/help — this list\n"
    "Any other message runs as a normal request."
)


class CommandInterpreter:
    def __init__(self, platform: Any, orchestrator: Any, router: Any) -> None:
        self.p = platform
        self.orch = orchestrator
        self.router = router

    async def interpret(self, text: str) -> str | None:
        text = (text or "").strip()
        if not text.startswith("/"):
            return None
        cmd, _, rest = text[1:].partition(" ")
        cmd = cmd.lower().strip()
        rest = rest.strip()
        try:
            handler = getattr(self, f"_cmd_{cmd}", None)
            if handler is None:
                return f"Unknown command '/{cmd}'. Send /help for the list."
            return await handler(rest)
        except Exception as exc:  # noqa: BLE001 — a command must never crash comm
            log.exception("command '/%s' failed", cmd)
            return f"'/{cmd}' failed: {type(exc).__name__}: {exc}"

    # -- commands ----------------------------------------------------------
    async def _cmd_help(self, _rest: str) -> str:
        return _HELP

    async def _cmd_status(self, _rest: str) -> str:
        from sqlalchemy import case, func
        from sqlmodel import select

        from .. import __version__
        from ..workflows.models import LIVE_RUN_STATUSES, WorkflowRunRecord, real_runs

        cfg = self.p.config

        def _query() -> tuple[int, int, int, int]:
            with session_scope(self.p.engine) as db:
                # DC-P0-6: SQL aggregate counts off the loop instead of loading
                # every WorkflowRunRecord (with steps_json/outputs_json blobs).
                row = db.exec(
                    select(
                        func.count(),
                        func.coalesce(
                            func.sum(
                                case(
                                    (WorkflowRunRecord.status.in_(list(LIVE_RUN_STATUSES)), 1),  # type: ignore[attr-defined]
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                case((WorkflowRunRecord.status == "waiting", 1), else_=0)
                            ),
                            0,
                        ),
                    ).where(real_runs())
                ).one()
            sess_count = len(self.orch.list_sessions(limit=200))
            return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), sess_count

        total, live, waiting, sess_count = await asyncio.to_thread(_query)
        wf_line = f"Workflows: {live} live, {total} total"
        if waiting:
            wf_line += f" ({waiting} waiting on you)"
        return (
            f"Iron Jarvis v{__version__}\n"
            f"Model: {cfg.default_provider}/{cfg.default_model}\n"
            f"{wf_line}\n"
            f"Sessions: {sess_count} recent"
        )

    async def _cmd_workflows(self, _rest: str) -> str:
        from ..workflows.store import WorkflowStore

        rows = await asyncio.to_thread(lambda: WorkflowStore(self.p.engine).list())
        if not rows:
            return "No saved workflows yet."
        return "Saved workflows:\n" + "\n".join(f"• {r.name}" for r in rows)

    async def _cmd_run(self, rest: str) -> str:
        name = rest.strip()
        if not name:
            return "Usage: /run <workflow name>"
        from ..workflows.store import WorkflowStore

        if await asyncio.to_thread(lambda: WorkflowStore(self.p.engine).get(name)) is None:
            return f"No saved workflow '{name}'. /workflows to list them."
        res = await self.router.start("workflow", target=name)
        if res.get("ok"):
            return f"Started '{name}' (run {res.get('run_id')}). /runs to track it."
        return f"Couldn't start '{name}': {res.get('error')}"

    async def _cmd_runs(self, _rest: str) -> str:
        from ..workflows.models import WorkflowRunRecord, real_runs
        from sqlmodel import select

        def _query():
            with session_scope(self.p.engine) as db:
                return list(
                    db.exec(
                        select(WorkflowRunRecord)
                        # Leap 06-b: a rehearsal's run is not a run of the workflow.
                        .where(real_runs())
                        .order_by(WorkflowRunRecord.started_at.desc())  # type: ignore[attr-defined]
                        .limit(8)
                    )
                )

        rows = await asyncio.to_thread(_query)
        if not rows:
            return "No workflow runs yet."
        return "Recent runs:\n" + "\n".join(
            f"• {r.workflow_name or r.id[:8]} — {r.status} ({r.id})" for r in rows
        )

    async def _cmd_cancel(self, rest: str) -> str:
        run_id = rest.strip()
        if not run_id:
            return "Usage: /cancel <run_id>"
        from ..workflows.models import WorkflowRunRecord

        def _flip():  # v1.226.0: the status write runs off the loop
            with session_scope(self.p.engine) as db:
                rec = db.get(WorkflowRunRecord, run_id)
                if rec is None:
                    return f"No run '{run_id}'.", None
                if rec.status in ("completed", "completed_with_failures", "failed", "cancelled", "interrupted"):
                    return f"Run '{run_id}' already {rec.status}.", None
                rec.status = "cancelling"
                db.add(rec)
                db.commit()
                return None, rec.current_session_id

        refused, current = await asyncio.to_thread(_flip)
        if refused is not None:
            return refused
        if current:
            try:
                self.orch.cancel_session(current)
            except Exception:  # noqa: BLE001 — the status flip is the real signal
                pass
        return f"Cancelling run '{run_id}'."

    async def _cmd_answer(self, _rest: str) -> str:
        # The REAL resolution lives upstream in the inbound poller (v1.137.0,
        # comm/inbound.py) — it intercepts "/answer" BEFORE this grammar
        # because answering is identity-bound (the poller knows the channel +
        # sender and holds the pending-prompt store; this interpreter sees
        # only text). Reaching this handler means no prompt machinery is
        # wired for the surface, so the honest reply is the same one the
        # poller gives when nothing is open.
        from ..comm.prompts import NOTHING_WAITING_REPLY

        return NOTHING_WAITING_REPLY

    async def _cmd_code(self, _rest: str) -> str:
        # Next leaps 12-a: the REAL "/code" lives in the inbound poller, which
        # knows who sent it (the card is theirs to answer). Reaching this
        # handler means no phone door is wired here, so nothing is started.
        from ..harness.phone_code import NOT_ON_PHONE

        return NOT_ON_PHONE

    async def _cmd_agents(self, _rest: str) -> str:
        from ..agents.remote import RemoteAgentRegistry

        rows = await asyncio.to_thread(lambda: RemoteAgentRegistry(self.p.engine).list())
        if not rows:
            return "No remote agents configured."
        return "Remote agents:\n" + "\n".join(
            f"• {r.name}{'' if r.enabled else ' (disabled)'}" for r in rows
        )

    async def _cmd_ask(self, rest: str) -> str:
        name, _, task = rest.partition(" ")
        name, task = name.strip(), task.strip()
        if not name or not task:
            return "Usage: /ask <agent> <task>"
        from ..agents.remote import RemoteAgentRegistry

        reg = RemoteAgentRegistry(self.p.engine)
        record = await asyncio.to_thread(reg.get, name)
        if record is None:
            return f"No remote agent '{name}'. /agents to list them."
        res = await reg.run(record, task, self.p.secrets.get)
        if res.get("ok"):
            return (res.get("result") or "(no reply)").strip()
        return f"{name} couldn't answer: {res.get('detail') or 'unknown error'}"

    async def _cmd_sessions(self, _rest: str) -> str:
        rows = await asyncio.to_thread(self.orch.list_sessions, limit=6)
        if not rows:
            return "No sessions yet."
        lines = []
        for s in rows:
            status = getattr(getattr(s, "status", None), "value", None) or str(
                getattr(s, "status", "")
            )
            # H-3: the phone is told a run's task as the owner is shown it.
            from ..goals.goal_list import shown_task_of

            lines.append(f"• {shown_task_of(s)[:50]} — {status}")
        return "Recent sessions:\n" + "\n".join(lines)
