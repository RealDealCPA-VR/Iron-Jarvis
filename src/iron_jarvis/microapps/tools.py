"""Built-in tools for rendering and updating sealed micro-apps in chat."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..core.events import EventType
from ..providers import egress
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from .store import (
    MicroAppError,
    create_microapp,
    get_microapp,
    rollback_microapp_version,
    update_microapp,
)


def _event_name(attr: str, fallback: str) -> str:
    return str(getattr(EventType, attr, fallback))


def _resolve_thread_id(ctx: ToolContext) -> str:
    """Resolve the real saved chat ``thread_id`` for both POST and stream lanes.

    Falls back to ``core.turn_ref.CURRENT`` when a brand-new chat was linked
    mid-turn before ``ctx.thread_id`` was populated, then ``ctx.session_id``.
    """
    tid = str(getattr(ctx, "thread_id", "") or "").strip()
    if tid:
        return tid
    turn_id = str(getattr(ctx, "turn_id", "") or "").strip()
    if turn_id:
        try:
            from ..core.turn_ref import CURRENT as _TURN_REF

            ref = _TURN_REF.get()
            if ref is not None and ref.turn_id == turn_id:
                live_tid = str(ref.thread_id() or "").strip()
                if live_tid:
                    return live_tid
        except Exception:  # noqa: BLE001
            pass
    return str(getattr(ctx, "session_id", "") or "").strip()


def _resolve_local_only_sync(ctx: ToolContext, thread_id: str) -> bool:
    """Fail-closed check of whether the active turn/thread is Local only."""
    if bool(getattr(ctx, "local_only", False)) or egress.local_only_now():
        return True
    if thread_id and getattr(ctx, "engine", None) is not None:
        try:
            return bool(egress.thread_local_only_or_unread(ctx.engine, thread_id))
        except Exception:  # noqa: BLE001 — fail closed
            return True
    return False


class MicroAppRenderTool(Tool):
    """Create a new sealed interactive micro-app in the chat side canvas."""

    name = "microapp_render"
    description = (
        "Render a self-contained sealed interactive HTML view (dashboard, interactive planner, "
        "sortable table, checklist, or review workflow) in the chat side canvas. "
        "The view runs offline with zero internet access, uses bundled --ij-* theme CSS "
        "variables, and can call window.jarvis.read(tool, args), "
        "window.jarvis.propose(tool, args, summary) (user-approved), "
        "window.jarvis.state.get/set, and window.jarvis.sendToChat(summary, data)."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Short human-readable title shown in the canvas header.",
            },
            "html": {
                "type": "string",
                "description": "Self-contained offline HTML/CSS/JS markup (max 256 KB, no external CDN URLs).",
            },
            "initial_state": {
                "type": "object",
                "description": "Optional initial JSON state object (max 64 KB) readable via window.jarvis.state.get().",
            },
        },
        "required": ["title", "html"],
    }
    permission_key = "microapp_render"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.LOCAL_UI

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        title = str(args.get("title") or "").strip()
        html = args.get("html")
        initial_state = args.get("initial_state")
        if not title:
            return ToolResult(ok=False, error="A title is required to render an interactive view.")
        if not isinstance(html, str) or not html.strip():
            return ToolResult(ok=False, error="HTML content is required to render an interactive view.")
        if initial_state is not None and not isinstance(initial_state, dict):
            return ToolResult(ok=False, error="initial_state must be a JSON object.")

        thread_id = _resolve_thread_id(ctx)
        project_id = getattr(ctx, "project_id", None)
        workspace = str(ctx.workspace) if getattr(ctx, "workspace", None) else ""

        def _create() -> Any:
            lo = _resolve_local_only_sync(ctx, thread_id)
            return create_microapp(
                ctx.engine,
                thread_id=thread_id,
                title=title,
                html=html,
                project_id=project_id,
                workspace=workspace,
                local_only=lo,
                initial_state=initial_state,
            )

        try:
            rec = await asyncio.to_thread(_create)
        except MicroAppError as exc:
            return ToolResult(ok=False, error=exc.message)

        canvas_path = f"microapp://{rec.id}"
        payload = {
            "microapp_id": rec.id,
            "thread_id": rec.thread_id,
            "title": rec.title,
            "version": int(rec.version),
            "canvas_path": canvas_path,
        }
        if getattr(ctx, "event_bus", None) is not None:
            await ctx.event_bus.publish(
                _event_name("MICROAPP_OPENED", "microapp.opened"),
                payload,
                session_id=ctx.session_id,
            )
        return ToolResult(
            ok=True,
            output=f"Opened interactive view '{rec.title}' ({rec.id}, v{rec.version}).",
            data={
                "microapp_id": rec.id,
                "title": rec.title,
                "version": int(rec.version),
                "canvas_path": canvas_path,
            },
        )


class MicroAppUpdateTool(Tool):
    """Update an existing sealed micro-app in the chat side canvas (saving a new version)."""

    name = "microapp_update"
    description = (
        "Update an existing interactive view's HTML, title, or state in place, "
        "saving a new version snapshot so the user can roll back at any time."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "microapp_id": {
                "type": "string",
                "description": "Identifier of the existing interactive view (ma_<12 hex>).",
            },
            "html": {
                "type": "string",
                "description": "Updated self-contained HTML/CSS/JS markup (max 256 KB).",
            },
            "title": {
                "type": "string",
                "description": "Optional updated title.",
            },
            "state_patch": {
                "type": "object",
                "description": "Optional JSON object merged into the view's persisted state.",
            },
        },
        "required": ["microapp_id"],
    }
    permission_key = "microapp_update"
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.LOCAL_UI

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> dict[str, Any] | None:
        mid = str(args.get("microapp_id") or "").strip()
        if not mid or getattr(ctx, "engine", None) is None:
            return None
        rec = await asyncio.to_thread(get_microapp, ctx.engine, mid)
        if rec is None:
            return None
        return {
            "kind": "microapp_rollback",
            "reversible": True,
            "pre_inline": json.dumps(
                {"microapp_id": rec.id, "prev_version": int(rec.version)}
            ),
        }

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            meta = json.loads(str(undo.get("pre_inline") or "{}"))
        except ValueError:
            return ToolResult(ok=False, error="Could not read saved view rollback data.")
        mid = str(meta.get("microapp_id") or "").strip()
        prev_ver = meta.get("prev_version")
        if not mid or not isinstance(prev_ver, int):
            return ToolResult(ok=False, error="Saved view rollback data is incomplete.")
        try:
            rec = await asyncio.to_thread(
                rollback_microapp_version, ctx.engine, mid, prev_ver
            )
        except MicroAppError as exc:
            return ToolResult(ok=False, error=exc.message)
        return ToolResult(
            ok=True,
            output=f"Restored '{rec.title}' to version {prev_ver} (now v{rec.version}).",
            data={
                "microapp_id": rec.id,
                "title": rec.title,
                "version": int(rec.version),
                "canvas_path": f"microapp://{rec.id}",
            },
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        microapp_id = str(args.get("microapp_id") or "").strip()
        html = args.get("html")
        title = args.get("title")
        state_patch = args.get("state_patch")

        if not microapp_id:
            return ToolResult(ok=False, error="microapp_id is required.")
        if html is None and title is None and state_patch is None:
            return ToolResult(
                ok=False,
                error="Provide at least one of html, title, or state_patch to update.",
            )
        if html is not None and not isinstance(html, str):
            return ToolResult(ok=False, error="html must be a string.")
        if title is not None and not isinstance(title, str):
            return ToolResult(ok=False, error="title must be a string.")
        if state_patch is not None and not isinstance(state_patch, dict):
            return ToolResult(ok=False, error="state_patch must be a JSON object.")

        def _check_and_update() -> Any:
            existing = get_microapp(ctx.engine, microapp_id)
            if existing is None:
                raise MicroAppError("not_found", f"Micro-app '{microapp_id}' was not found.")
            ctx_thread = _resolve_thread_id(ctx)
            if ctx_thread and ctx_thread != "chat" and existing.thread_id and existing.thread_id != ctx_thread:
                raise MicroAppError(
                    "forbidden",
                    "Cannot update an interactive view belonging to a different conversation.",
                )
            return update_microapp(
                ctx.engine,
                microapp_id,
                html=html,
                title=title,
                state_patch=state_patch,
            )

        try:
            rec = await asyncio.to_thread(_check_and_update)
        except MicroAppError as exc:
            return ToolResult(ok=False, error=exc.message)

        canvas_path = f"microapp://{rec.id}"
        payload = {
            "microapp_id": rec.id,
            "thread_id": rec.thread_id,
            "title": rec.title,
            "version": int(rec.version),
            "canvas_path": canvas_path,
        }
        if getattr(ctx, "event_bus", None) is not None:
            await ctx.event_bus.publish(
                _event_name("MICROAPP_UPDATED", "microapp.updated"),
                payload,
                session_id=ctx.session_id,
            )
        return ToolResult(
            ok=True,
            output=f"Updated interactive view '{rec.title}' ({rec.id}, v{rec.version}).",
            data={
                "microapp_id": rec.id,
                "title": rec.title,
                "version": int(rec.version),
                "canvas_path": canvas_path,
            },
        )


def microapp_tools() -> list[Tool]:
    """Return all built-in micro-app tools for registration on ``ToolRegistry``."""
    return [MicroAppRenderTool(), MicroAppUpdateTool()]


__all__ = [
    "MicroAppRenderTool",
    "MicroAppUpdateTool",
    "microapp_tools",
]
