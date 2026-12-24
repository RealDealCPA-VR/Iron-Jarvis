"""Build › Code CLI status, refresh & visible terminal update routes (v1.801.0).

Thin HTTP layer over :mod:`iron_jarvis.hosted.cli_updates`. All binary stats,
bounded subprocess probes, opt-in registry lookups, and terminal launches run
off the asyncio event loop via ``asyncio.to_thread``.

* ``GET  /build/app/cli-status`` (optional ``?check_latest=1``) — fingerprint,
  auto-attach, version, compatibility check, and optional latest version for
  all 6 coding tools.
* ``POST /build/app/cli-status/refresh`` — force fingerprint check, catalog
  invalidation/refresh, and compatibility check for one or all coding tools.
* ``POST /build/app/cli-status/{tool_id}/update`` — open a visible Build
  terminal running the vendor's official update command (honors Emergency stop;
  never installs silently).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...hosted import cli_updates as CU
from ...hosted import service as S


class CliRefreshBody(BaseModel):
    tool: str | None = Field(default=None, max_length=40)
    checkLatest: bool = False


def register(app: FastAPI, d: Any) -> None:
    def svc() -> S.HostedService:
        return S.service_for(d.platform)

    def _raise_err(exc: CU.CliUpdateError) -> None:
        raise HTTPException(status_code=exc.status, detail=exc.sentence) from None

    @app.get("/build/app/cli-status")
    async def get_cli_status(check_latest: str = "") -> dict[str, Any]:
        want_latest = str(check_latest or "").strip().lower() in ("1", "true", "yes")
        try:
            return await asyncio.to_thread(CU.cli_status, svc(), check_latest=want_latest)
        except CU.CliUpdateError as exc:
            _raise_err(exc)

    @app.post("/build/app/cli-status/refresh")
    async def refresh_cli_status(body: CliRefreshBody | None = None) -> dict[str, Any]:
        tool_id = (body.tool if body is not None else None) or None
        want_latest = bool(body.checkLatest) if body is not None else False
        try:
            return await asyncio.to_thread(
                CU.refresh_cli_status,
                svc(),
                tool_id=tool_id,
                check_latest=want_latest,
            )
        except CU.CliUpdateError as exc:
            _raise_err(exc)

    @app.post("/build/app/cli-status/{tool_id}/update")
    async def update_cli_tool(tool_id: str) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(CU.spawn_update_terminal, d.platform, svc(), tool_id)
        except CU.CliUpdateError as exc:
            _raise_err(exc)


__all__ = ["CliRefreshBody", "register"]
