"""Routes for On-Demand Sealed Micro-Apps in the chat side canvas.

* ``GET /microapps/thread/{thread_id}`` — list interactive views for a chat thread.
* ``GET /microapps/{microapp_id}`` — load one view, its sealed ``srcdoc``,
  ephemeral HMAC ``scope_token``, version history, and persisted state.
* ``POST /microapps/{microapp_id}/read`` — read-only tool call via
  ``microapps.bridge.handle_microapp_read`` (scope-token verified, Client Wall
  and Local-only enforced).
* ``POST /microapps/{microapp_id}/propose`` — stage a pending host-side
  approval request via ``microapps.bridge.handle_microapp_propose`` (NEVER
  executes writes directly).
* ``POST /microapps/{microapp_id}/proposals/{proposal_id}/decide`` — approve
  or decline a staged request on the host PC only.
* ``PUT /microapps/{microapp_id}/state`` — bounded JSON state patch
  (scope-token verified).
* ``POST /microapps/{microapp_id}/rollback`` — restore an earlier version
  non-destructively.
* ``POST /microapps/{microapp_id}/pin`` — pin the view as a reusable extension
  via ``microapps.pin.pin_microapp_as_plugin``.

All blocking SQLite/disk calls run off the event loop via ``asyncio.to_thread``.
All routes enforce PC-only defense in depth via ``phone.context.from_phone``.
``ProposalStore`` lives on ``app.state`` (never a module-level global).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ...core.events import EventType
from ...core.failures import plain_failure
from ...microapps.bridge import (
    ProposalStore,
    decide_microapp_proposal,
    handle_microapp_propose,
    handle_microapp_read,
)
from ...microapps.models import parse_state, record_to_dict, versions_summary
from ...microapps.pin import pin_microapp_as_plugin
from ...microapps.sdk import build_sealed_srcdoc
from ...microapps.store import (
    MicroAppError,
    get_microapp,
    list_microapps_for_thread,
    mint_scope_token,
    rollback_microapp_version,
    update_microapp_state,
    verify_scope_token,
)
from ...phone.context import from_phone
from ..auth import (
    _configured_token,
    _peer_is_this_computer,
    _present_token,
    auth_enabled,
    token_matches,
)

NOT_FROM_PHONE = "Interactive views run on your PC only. Open this on your PC: Chat."
HOST_PC_ONLY = "Approving an interactive view action is available on this computer only."
HOST_AUTH_REQUIRED = "Host sign-in is required to approve or decline an interactive view action."


class MicroAppReadBody(BaseModel):
    scope_token: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class MicroAppProposeBody(BaseModel):
    scope_token: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


class MicroAppDecideBody(BaseModel):
    decision: str


class MicroAppStateBody(BaseModel):
    scope_token: str
    patch: dict[str, Any] = Field(default_factory=dict)


class MicroAppRollbackBody(BaseModel):
    version: int
    theme: str = "dark"


class MicroAppPinBody(BaseModel):
    scope: str = "project"
    theme: str = "dark"


def _pc_only(request: Request) -> None:
    """Defense-in-depth refusal for requests arriving from a paired phone."""
    if from_phone(request.scope):
        raise HTTPException(status_code=403, detail=NOT_FROM_PHONE)


def _host_pc_only(request: Request) -> None:
    """Strict host-PC authorization check for approval decisions."""
    _pc_only(request)
    if not _peer_is_this_computer(request):
        raise HTTPException(status_code=403, detail=HOST_PC_ONLY)
    if auth_enabled() and not token_matches(_present_token(request), _configured_token()):
        raise HTTPException(status_code=401, detail=HOST_AUTH_REQUIRED)


def _norm_theme(theme: str | None) -> str:
    return "light" if str(theme or "").strip().lower() == "light" else "dark"


def _proposal_store(app: FastAPI) -> ProposalStore:
    store = getattr(app.state, "microapp_proposals", None)
    if not isinstance(store, ProposalStore):
        store = ProposalStore()
        app.state.microapp_proposals = store
    return store


def _view_envelope(rec: Any, *, theme: str = "dark") -> dict[str, Any]:
    norm = _norm_theme(theme)
    return {
        "microapp": record_to_dict(rec),
        "srcdoc": build_sealed_srcdoc(rec.html, title=rec.title, theme=norm),
        "scope_token": mint_scope_token(rec),
        "versions": versions_summary(rec),
        "state": parse_state(rec),
    }


def _http_for_error(exc: MicroAppError, fallback: str) -> HTTPException:
    if exc.code == "not_found":
        status = 404
    elif exc.code in ("invalid_token", "expired_token", "forbidden"):
        status = 403
    else:
        status = 400
    return HTTPException(status_code=status, detail=plain_failure(fallback, exc))


def register(app: FastAPI, d: Any) -> None:
    """Attach the ``/microapps`` routes and app-scoped ``ProposalStore`` to *app*."""
    app.state.microapp_proposals = ProposalStore()

    @app.get("/microapps/thread/{thread_id}")
    async def microapps_for_thread(
        thread_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        _pc_only(request)

        def _list() -> list[dict[str, Any]]:
            rows = list_microapps_for_thread(d.platform.engine, thread_id, limit=limit)
            return [record_to_dict(r) for r in rows]

        items = await asyncio.to_thread(_list)
        return {"microapps": items}

    @app.get("/microapps/{microapp_id}")
    async def microapp_get(
        microapp_id: str,
        request: Request,
        theme: str = Query(default="dark"),
    ) -> dict[str, Any]:
        _pc_only(request)

        def _load() -> dict[str, Any]:
            rec = get_microapp(d.platform.engine, microapp_id)
            if rec is None:
                raise MicroAppError("not_found", f"Interactive view '{microapp_id}' was not found.")
            return _view_envelope(rec, theme=theme)

        try:
            return await asyncio.to_thread(_load)
        except MicroAppError as exc:
            raise _http_for_error(exc, "That interactive view could not be found.") from exc

    @app.post("/microapps/{microapp_id}/read")
    async def microapp_read(
        microapp_id: str,
        body: MicroAppReadBody,
        request: Request,
    ) -> dict[str, Any]:
        _pc_only(request)
        return await handle_microapp_read(
            d.platform,
            microapp_id,
            body.scope_token,
            body.tool,
            body.args,
        )

    @app.post("/microapps/{microapp_id}/propose")
    async def microapp_propose(
        microapp_id: str,
        body: MicroAppProposeBody,
        request: Request,
    ) -> dict[str, Any]:
        _pc_only(request)
        store = _proposal_store(app)
        return await handle_microapp_propose(
            d.platform,
            store,
            microapp_id,
            body.scope_token,
            body.tool,
            body.args,
            body.summary,
        )

    @app.post("/microapps/{microapp_id}/proposals/{proposal_id}/decide")
    async def microapp_proposal_decide(
        microapp_id: str,
        proposal_id: str,
        body: MicroAppDecideBody,
        request: Request,
    ) -> dict[str, Any]:
        _host_pc_only(request)
        store = _proposal_store(app)
        return await decide_microapp_proposal(
            d.platform,
            store,
            microapp_id,
            proposal_id,
            body.decision,
        )

    @app.put("/microapps/{microapp_id}/state")
    async def microapp_update_state(
        microapp_id: str,
        body: MicroAppStateBody,
        request: Request,
    ) -> dict[str, Any]:
        _pc_only(request)

        def _save_state() -> dict[str, Any]:
            claims = verify_scope_token(body.scope_token, expected_microapp_id=microapp_id)
            rec = get_microapp(d.platform.engine, microapp_id)
            if rec is None:
                raise MicroAppError("not_found", f"Interactive view '{microapp_id}' was not found.")
            if rec.thread_id != claims.thread_id:
                raise MicroAppError("invalid_token", "Scope token does not match this conversation.")
            next_state = update_microapp_state(d.platform.engine, microapp_id, body.patch)
            return {"ok": True, "state": next_state}

        try:
            return await asyncio.to_thread(_save_state)
        except MicroAppError as exc:
            raise _http_for_error(exc, "That interactive view state could not be saved.") from exc

    @app.post("/microapps/{microapp_id}/rollback")
    async def microapp_rollback(
        microapp_id: str,
        body: MicroAppRollbackBody,
        request: Request,
    ) -> dict[str, Any]:
        _pc_only(request)

        def _do_rollback() -> tuple[Any, dict[str, Any]]:
            rec = rollback_microapp_version(d.platform.engine, microapp_id, body.version)
            return rec, _view_envelope(rec, theme=body.theme)

        try:
            rec, envelope = await asyncio.to_thread(_do_rollback)
        except MicroAppError as exc:
            raise _http_for_error(exc, "That earlier version could not be restored.") from exc

        bus = getattr(d.platform, "event_bus", None)
        if bus is not None:
            await bus.publish(
                EventType.MICROAPP_UPDATED,
                {
                    "microapp_id": rec.id,
                    "thread_id": rec.thread_id,
                    "title": rec.title,
                    "version": int(rec.version),
                    "canvas_path": f"microapp://{rec.id}",
                },
            )
        return envelope

    @app.post("/microapps/{microapp_id}/pin")
    async def microapp_pin(
        microapp_id: str,
        body: MicroAppPinBody,
        request: Request,
    ) -> dict[str, Any]:
        _pc_only(request)
        try:
            return await asyncio.to_thread(
                pin_microapp_as_plugin,
                d.platform,
                microapp_id,
                scope=body.scope,
                theme=_norm_theme(body.theme),
            )
        except MicroAppError as exc:
            raise _http_for_error(exc, "That interactive view could not be pinned.") from exc
