"""Routes for the Plug-ins page (plug-in plan P1a–P10, ``docs/PACKS-PLAN-2026-12-19.md``).

* ``GET /plugins`` (optional ``?project=...``) — one read over everything
  added from outside, plus Popular discovery entries, installed kits, screens,
  housekeeping notices, and pending suggestions.
* ``PATCH /plugins/scope`` — P1b per-project / per-folder on/off override.
* ``POST /plugins/inspect`` — P1c/P2/P3/P4 read-only target inspection.
* ``POST /plugins/add`` — P1d transactional add after explicit approval.
* ``POST /plugins/{kit_id}/remove`` — P1d reversible move-to-trash remove.
* ``POST /plugins/undo/{undo_id}`` — P1d byte-for-byte Undo restore.
* ``GET /plugins/{kit_id}/screen`` — P5 sealed HTML screen served with strict CSP.
* ``POST /plugins/{kit_id}/screen-ask`` — P5 route screen ask through ToolRegistry.
* ``PATCH /plugins/{kind}/{item_id}/reach`` — P6 reach level control.
* ``POST /plugins/{kit_id}/rollback`` — P7 byte-for-byte previous version rollback.
* ``POST /plugins/export`` — P8 privacy-scrubbed portable bundle export.
* ``POST /plugins/notices/dismiss`` — P10 dismiss housekeeping notice.

All blocking disk/SQLite calls run off the event loop via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ...core.failures import plain_failure


class ScopeBody(BaseModel):
    kind: str
    id: str
    scope: str
    enabled: bool | None = None


class InspectBody(BaseModel):
    target: str = ""


class AddBody(BaseModel):
    target: str
    approved: bool = False


class ReachBody(BaseModel):
    level: str
    hosts: list[str] = Field(default_factory=list)
    folder: str = ""
    approved: bool = False


class ScreenAskBody(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class ExportBundleBody(BaseModel):
    name: str
    description: str = ""
    out_dir: str
    skills: list[str] = Field(default_factory=list)
    workflows: list[str] = Field(default_factory=list)
    extensions: list[str] = Field(default_factory=list)


class DismissNoticeBody(BaseModel):
    kind: str
    id: str


class DismissSuggestionBody(BaseModel):
    id: str


class UpdateKitBody(BaseModel):
    approved: bool = False


class MuteUpdatesBody(BaseModel):
    muted: bool = True


class ScaffoldBody(BaseModel):
    folder: str
    name: str = ""
    write: bool = False
    overwrite: bool = False


class StarterScriptBody(BaseModel):
    name: str = ""


class CustomToolTestBody(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    workspace: str = ""


class RuntimeInstallBody(BaseModel):
    runtime: str
    approved: bool = False


async def _custom_tool_own_check_refusal(
    registry: Any,
    tool_name: str,
    args: dict[str, Any],
    ctx: Any,
) -> str:
    """Honour a tool's own spend/file-guard check before the custom-tool test
    button invokes it: any call whose own check asks is refused, never run."""
    from types import SimpleNamespace

    from ...tools.base import spend_checks_for

    call = SimpleNamespace(name=tool_name, arguments=args)
    checks = await spend_checks_for(registry, [call], ctx, {tool_name})
    check = checks.get(id(call))
    if check is None or not getattr(check, "ask", False):
        return ""
    reason = str(
        getattr(check, "words", "")
        or getattr(check, "reason", "")
        or "needs your approval"
    ).strip()
    return f'"{tool_name}" requires approval in chat ({reason}). Not run from the test button.'


def register(app: FastAPI, d) -> None:
    """Attach the routes to *app*; ``d`` is the create_app deps object."""

    @app.get("/plugins")
    async def plugins_list(project: str | None = Query(default=None)) -> dict[str, Any]:
        from ...kits.plugged import plugged_in

        return await asyncio.to_thread(plugged_in, d.platform, project=project)

    @app.patch("/plugins/scope")
    async def plugins_set_scope(body: ScopeBody) -> dict[str, Any]:
        from ...kits.scope import set_project_scope

        try:
            return await asyncio.to_thread(
                set_project_scope,
                d.platform.config.home,
                body.kind,
                body.id,
                body.scope,
                body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That scope could not be saved.", exc))

    @app.post("/plugins/inspect")
    async def plugins_inspect(body: InspectBody) -> dict[str, Any]:
        from ...kits.inspect import inspect_target

        return await asyncio.to_thread(inspect_target, body.target, d.platform)

    @app.post("/plugins/add")
    async def plugins_add(body: AddBody) -> dict[str, Any]:
        from ...kits.door import add_from_target
        from ...kits.lifecycle import KitLifecycleError

        try:
            return await asyncio.to_thread(
                add_from_target,
                d.platform,
                body.target,
                approved=body.approved,
            )
        except KitLifecycleError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That item could not be added.", exc))

    @app.post("/plugins/{kit_id}/remove")
    async def plugins_remove(kit_id: str) -> dict[str, Any]:
        from ...kits.door import remove_and_stage_undo
        from ...kits.lifecycle import KitLifecycleError

        try:
            return await asyncio.to_thread(remove_and_stage_undo, d.platform, kit_id)
        except KitLifecycleError as exc:
            status = 404 if exc.code == "not_found" else 400
            raise HTTPException(status_code=status, detail=plain_failure("That item could not be removed.", exc))

    @app.post("/plugins/undo/{undo_id}")
    async def plugins_undo(undo_id: str) -> dict[str, Any]:
        from ...kits.door import undo_remove
        from ...kits.lifecycle import KitLifecycleError

        try:
            return await asyncio.to_thread(undo_remove, d.platform, undo_id)
        except KitLifecycleError as exc:
            status = 404 if exc.code == "not_found" else 400
            raise HTTPException(status_code=status, detail=plain_failure("That removal could not be undone.", exc))

    @app.get("/plugins/{kit_id}/screen")
    async def plugins_screen(
        kit_id: str,
        name: str | None = Query(default=None),
        format: str | None = Query(default=None),
    ) -> Any:
        from ...kits.screens import read_saved_screen

        try:
            html, csp = await asyncio.to_thread(read_saved_screen, d.platform.config.home, kit_id, name)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=plain_failure("That item is disabled.", exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=plain_failure("That screen was not found.", exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That screen address is not valid.", exc))
        if format == "json":
            return {"html": html, "csp": csp}
        return HTMLResponse(
            content=html,
            headers={
                "Content-Security-Policy": csp,
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/plugins/{kit_id}/screen-ask")
    async def plugins_screen_ask(kit_id: str, body: ScreenAskBody) -> dict[str, Any]:
        from ...kits.screens import handle_screen_ask

        return await handle_screen_ask(d.platform, kit_id, body.tool, body.args)

    @app.patch("/plugins/{kind}/{item_id}/reach")
    async def plugins_set_reach(kind: str, item_id: str, body: ReachBody) -> dict[str, Any]:
        from ...kits.reach import set_reach

        try:
            return await asyncio.to_thread(
                set_reach,
                d.platform.config.home,
                kind,
                item_id,
                body.level,
                hosts=body.hosts,
                folder=body.folder,
                approved=body.approved,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That reach setting is not valid.", exc))

    @app.post("/plugins/{kit_id}/check-update")
    async def plugins_check_update(kit_id: str) -> dict[str, Any]:
        from ...kits.lifecycle import KitLifecycleError
        from ...kits.versions import check_source_update

        try:
            return await asyncio.to_thread(check_source_update, d.platform.config.home, kit_id)
        except KitLifecycleError as exc:
            status = 404 if exc.code in ("not_found", "no_source", "source_missing") else 400
            raise HTTPException(
                status_code=status,
                detail=plain_failure("Updates could not be checked right now.", exc),
            )

    @app.post("/plugins/{kit_id}/update")
    async def plugins_update(kit_id: str, body: UpdateKitBody) -> dict[str, Any]:
        from ...kits.lifecycle import KitLifecycleError
        from ...kits.versions import apply_source_update

        try:
            return await asyncio.to_thread(
                apply_source_update,
                d.platform,
                kit_id,
                approved=body.approved,
            )
        except KitLifecycleError as exc:
            status = 404 if exc.code in ("not_found", "no_source", "source_missing") else 400
            raise HTTPException(
                status_code=status,
                detail=plain_failure("That update could not be applied.", exc),
            )

    @app.post("/plugins/{kit_id}/mute-updates")
    async def plugins_mute_updates(kit_id: str, body: MuteUpdatesBody) -> dict[str, Any]:
        from ...kits.lifecycle import KitLifecycleError
        from ...kits.versions import mute_update_notices

        try:
            return await asyncio.to_thread(mute_update_notices, d.platform.config.home, kit_id, body.muted)
        except KitLifecycleError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("Update notice preference could not be saved.", exc),
            )

    @app.post("/plugins/{kit_id}/rollback")
    async def plugins_rollback(kit_id: str) -> dict[str, Any]:
        from ...kits.lifecycle import KitLifecycleError
        from ...kits.script_tools import reload_custom_script_tools
        from ...kits.versions import rollback_version

        def _do_rollback() -> dict[str, Any]:
            res = rollback_version(d.platform.config.home, kit_id, platform=d.platform)
            reload_custom_script_tools(d.platform)
            return res

        try:
            return await asyncio.to_thread(_do_rollback)
        except KitLifecycleError as exc:
            status = 404 if exc.code in ("not_found", "no_previous_version") else 400
            raise HTTPException(
                status_code=status,
                detail=plain_failure("The previous version could not be restored.", exc),
            )

    @app.post("/plugins/export")
    async def plugins_export(body: ExportBundleBody) -> dict[str, Any]:
        from ...kits.bundle import export_bundle

        try:
            return await asyncio.to_thread(
                export_bundle,
                d.platform,
                body.name,
                body.description,
                body.out_dir,
                skills=body.skills,
                workflows=body.workflows,
                extensions=body.extensions,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That bundle could not be exported.", exc))

    @app.post("/plugins/notices/dismiss")
    async def plugins_dismiss_notice(body: DismissNoticeBody) -> dict[str, Any]:
        from ...kits.housekeeping import dismiss_notice

        removed = await asyncio.to_thread(dismiss_notice, d.platform.config.home, body.kind, body.id)
        return {"dismissed": removed}

    @app.post("/plugins/suggestions/dismiss")
    async def plugins_dismiss_suggestion(body: DismissSuggestionBody) -> dict[str, Any]:
        from ...kits.suggestions import dismiss_suggestion

        dismissed = await asyncio.to_thread(dismiss_suggestion, d.platform.config.home, body.id)
        return {"dismissed": bool(dismissed)}

    @app.get("/plugins/custom-tools")
    async def plugins_custom_tools_list() -> dict[str, Any]:
        from ...kits.script_tools import list_custom_script_tools

        data = await asyncio.to_thread(list_custom_script_tools, d.platform.config.home)
        registry = getattr(d.platform, "registry", None)
        reg_names = set(registry.names()) if registry is not None else set()
        for item in data.get("tools") or []:
            item["registered"] = item.get("name") in reg_names
        return data

    @app.post("/plugins/custom-tools/reload")
    async def plugins_custom_tools_reload() -> dict[str, Any]:
        from ...kits.script_tools import reload_custom_script_tools

        return await asyncio.to_thread(reload_custom_script_tools, d.platform)

    @app.post("/plugins/custom-tools/starter")
    async def plugins_custom_tools_starter(body: StarterScriptBody | None = None) -> dict[str, Any]:
        from ...kits.script_tools import ScriptToolError, create_starter_script, reload_custom_script_tools

        name = body.name if body is not None else ""

        def _make() -> dict[str, Any]:
            created = create_starter_script(d.platform.config.home, name=name)
            reload_res = reload_custom_script_tools(d.platform)
            return {**created, "reload": reload_res}

        try:
            return await asyncio.to_thread(_make)
        except ScriptToolError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("Could not create a starter custom tool script.", exc),
            )

    @app.post("/plugins/custom-tools/{name}/test")
    async def plugins_custom_tools_test(
        name: str,
        request: Request,
        body: CustomToolTestBody | None = None,
    ) -> dict[str, Any]:
        from ...detections.redact import mask as redact_mask
        from ...kits.script_tools import (
            ScriptTool,
            has_link_or_junction_ancestor,
            is_unsafe_path_spelling,
        )
        from ...tools.base import ToolContext
        from ..auth import _peer_is_this_computer

        if not _peer_is_this_computer(request):
            raise HTTPException(
                status_code=403,
                detail="Testing custom script tools is only available on this computer.",
            )
        registry = getattr(d.platform, "registry", None)
        tool = registry.get(name) if registry is not None else None
        if tool is None or not (
            isinstance(tool, ScriptTool)
            or str(getattr(tool, "permission_key", "")).startswith("custom_script:")
        ):
            raise HTTPException(status_code=404, detail=f"Custom script tool '{name}' was not found.")

        payload = body if body is not None else CustomToolTestBody()

        def _resolve_ws() -> Path:
            raw_ws = str(payload.workspace or "").strip()
            if raw_ws:
                why = is_unsafe_path_spelling(raw_ws)
                if why:
                    raise ValueError(why)
                ws_p = Path(raw_ws).expanduser()
                if has_link_or_junction_ancestor(ws_p):
                    raise ValueError("Symbolic link and junction folders are refused.")
                if not ws_p.is_dir():
                    raise ValueError(f"Workspace folder '{ws_p}' does not exist.")
                return ws_p.resolve()
            fallback = Path(d.platform.config.home) / "uploads"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

        try:
            workspace = await asyncio.to_thread(_resolve_ws)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("Invalid workspace folder.", exc))

        ctx = ToolContext(
            workspace=workspace,
            session_id="custom_tool_test",
            agent_run_id="",
            config=d.platform.config,
            event_bus=d.platform.event_bus,
            engine=d.platform.engine,
        )
        cfg_cap = getattr(d.platform.config, "tool_call_timeout_s", None)
        eff_deadline = min(float(getattr(tool, "timeout_s", 30.0)), 120.0)
        if isinstance(cfg_cap, (int, float)) and not isinstance(cfg_cap, bool) and cfg_cap > 0:
            eff_deadline = min(eff_deadline, float(cfg_cap))
        clean_args = dict(payload.arguments or {})
        own_refusal = await _custom_tool_own_check_refusal(
            registry, name, clean_args, ctx
        )
        started = time.monotonic()
        res = await registry.invoke(
            name,
            clean_args,
            ctx,
            d.platform.permissions,
            deny_reason=own_refusal,
            deny_label="needs approval" if own_refusal else "permission denied",
            allowed_names={name},
            session_allow={name, tool.perm_key()},
            card_allow=frozenset(),
            deadline_s=max(1.0, eff_deadline),
        )
        elapsed_ms = int((time.monotonic() - started) * 1000)
        data = res.data if isinstance(res.data, dict) else {}
        return {
            "ok": bool(res.ok),
            "name": name,
            "output": redact_mask(str(res.output or "")),
            "error": redact_mask(str(res.error or "")),
            "stdout": redact_mask(str(data.get("stdout") or "")),
            "traceback": redact_mask(str(data.get("traceback") or "")),
            "duration_ms": elapsed_ms,
        }

    @app.get("/plugins/runtimes")
    async def plugins_runtimes(request: Request) -> dict[str, Any]:
        from ...kits.runtimes import list_runtimes
        from ...phone.context import from_phone

        if from_phone(request.scope):
            raise HTTPException(
                status_code=403,
                detail="Managed runtimes are viewed and installed on your PC. Open this on your PC: Apps.",
            )
        items = await asyncio.to_thread(list_runtimes, d.platform.config.home)
        return {"runtimes": items}

    @app.post("/plugins/runtimes/install")
    async def plugins_runtimes_install(
        body: RuntimeInstallBody,
        request: Request,
    ) -> dict[str, Any]:
        from ...kits.runtimes import RuntimeInstallError, install_runtime
        from ...phone.context import from_phone
        from ..auth import _peer_is_this_computer

        if from_phone(request.scope) or not _peer_is_this_computer(request):
            raise HTTPException(
                status_code=403,
                detail="Managed runtimes are installed on your PC only. Open this on your PC: Apps.",
            )
        try:
            item = await asyncio.to_thread(
                install_runtime,
                d.platform.config.home,
                body.runtime,
                approved=body.approved,
            )
            return {
                "ok": True,
                "version": str(item.get("version") or item.get("pinned_version") or ""),
                "runtime": item,
            }
        except RuntimeInstallError as exc:
            status = 409 if exc.code == "approval_required" else 400
            raise HTTPException(
                status_code=status,
                detail=plain_failure("That runtime could not be installed.", exc),
            )

    @app.get("/plugins/passthrough-preview")
    async def plugins_passthrough_preview(
        folder: str = Query(default=""),
        project: str | None = Query(default=None),
        local_only: bool = Query(default=False),
        harness: str = Query(default=""),
    ) -> dict[str, Any]:
        from ...hosted.jarvis_tools import passthrough_preview
        from ...hosted.project_scope import resolve_session_project_scope

        def _preview() -> dict[str, Any]:
            resolved_project, canonical_folder = resolve_session_project_scope(
                d.platform,
                folder=folder,
                explicit_project_id=project,
            )
            return passthrough_preview(
                d.platform,
                folder=canonical_folder or folder,
                project_id=resolved_project,
                local_only=local_only,
                harness=harness,
            )

        return await asyncio.to_thread(_preview)

    @app.post("/plugins/scaffold")
    async def plugins_scaffold(body: ScaffoldBody) -> dict[str, Any]:
        from ...kits.scaffold import scaffold_project_plugin, write_project_plugin_manifest

        def _run() -> dict[str, Any]:
            preview = scaffold_project_plugin(body.folder, name=body.name)
            written = False
            manifest_path: str | None = None
            if body.write:
                written_path = write_project_plugin_manifest(
                    body.folder,
                    preview["manifest"],
                    overwrite=body.overwrite,
                )
                written = True
                manifest_path = str(written_path)
            return {
                **preview,
                "units": list(preview.get("units") or (preview.get("manifest") or {}).get("units") or []),
                "written": written,
                "manifest_path": manifest_path,
            }

        try:
            return await asyncio.to_thread(_run)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404,
                detail=plain_failure("That project folder was not found.", exc),
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("That project folder could not be scaffolded.", exc),
            )
