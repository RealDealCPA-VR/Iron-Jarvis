"""Unified diagnostics issues & UI fault reporting routes (Track 0).

All handlers are plain ``def`` (FastAPI runs them off the event loop in the
threadpool). Every route is refused from paired phones in
``phone/allowed.py`` and every response is scrubbed of secrets, local paths,
and confirmed client names by :mod:`iron_jarvis.core.faults`.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from ... import __version__
from ...core.faults import (
    build_repro_bundle,
    clear_faults,
    list_faults,
    record_fault,
    resolve_fault,
)
from ...core.trace import get_trace_id
from ...phone.context import from_phone

_PC_ONLY_WORDS = (
    "Diagnostics and problem reports are viewed on your PC only. "
    "Open this on your PC: Settings › System."
)


class UiFaultBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    component: str = Field(default="", max_length=120)
    route: str = Field(default="", max_length=200)
    trace_id: str = Field(default="", max_length=64)
    severity: str = Field(default="error", max_length=16)


def register(app: FastAPI, d) -> None:
    """Attach the diagnostics issue endpoints to *app*."""

    def _pc_only() -> None:
        if from_phone():
            raise HTTPException(status_code=403, detail=_PC_ONLY_WORDS)

    @app.get("/diagnostics/issues")
    def diagnostics_issues_list(
        status: str = "open",
        subsystem: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        _pc_only()
        return list_faults(
            d.platform.engine,
            status=status,
            subsystem=subsystem,
            limit=limit,
        )

    @app.get("/diagnostics/issues/{fingerprint}/bundle")
    def diagnostics_issue_bundle(fingerprint: str) -> dict[str, Any]:
        _pc_only()
        bundle = build_repro_bundle(
            d.platform.engine,
            fingerprint=fingerprint,
            platform=d.platform,
            app_version=__version__,
        )
        if not bundle["issues"]:
            raise HTTPException(
                status_code=404,
                detail="That problem is not on the list any more.",
            )
        return bundle

    @app.post("/diagnostics/issues/{fingerprint}/resolve")
    def diagnostics_issue_resolve(fingerprint: str) -> dict[str, Any]:
        _pc_only()
        updated = resolve_fault(d.platform.engine, fingerprint)
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="That problem is not on the list any more.",
            )
        return {"ok": True, "issue": updated}

    @app.delete("/diagnostics/issues")
    def diagnostics_issues_clear(
        include_all: bool = Query(False, alias="all"),
    ) -> dict[str, Any]:
        _pc_only()
        removed = clear_faults(d.platform.engine, include_open=bool(include_all))
        return {"ok": True, "removed": removed}

    @app.post("/diagnostics/ui-fault")
    def diagnostics_ui_fault(body: UiFaultBody) -> dict[str, Any]:
        _pc_only()
        loc_parts = [p for p in (body.route.strip(), body.component.strip()) if p]
        rec = record_fault(
            d.platform.engine,
            subsystem="ui",
            kind="ui_error",
            summary=body.message,
            location=" · ".join(loc_parts) or "dashboard",
            trace_id=body.trace_id or get_trace_id(),
            severity=body.severity,
            platform=d.platform,
        )
        return {"ok": rec is not None, "issue": rec}
