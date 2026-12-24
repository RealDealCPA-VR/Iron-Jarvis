"""Build › Code Pi configuration and local-engine sync routes (v1.798.0).

Thin routes over :mod:`iron_jarvis.hosted.pi_config` and
:mod:`iron_jarvis.hosted.service`. All disk and local-engine reads/writes run
off the asyncio event loop via ``asyncio.to_thread``.

* ``GET  /build/app/pi/config`` — sanitized Pi ``models.json`` / ``settings.json``,
  resource overview, and Iron Jarvis's configured local engines.
* ``PUT  /build/app/pi/config`` — validate, preserve unknown keys & omitted API
  keys, atomically write with ``.bak`` backup, refresh Pi's catalog, and reload
  idle running Pi sessions.
* ``POST /build/app/pi/sync-local`` — idempotently merge configured local
  OpenAI-compatible engines (oMLX, vLLM, TensorFold, Strata, Ollama, etc.)
  into Pi's ``models.json``, refresh Pi's catalog, and reload idle Pi sessions.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ...hosted import pi_config as PCFG
from ...hosted import service as S


class PiConfigPutBody(BaseModel):
    providers: list[dict[str, Any]] | None = None
    settings: dict[str, Any] | None = None
    reload: bool = True


class PiSyncLocalBody(BaseModel):
    engineIds: list[str] | None = None


def register(app: FastAPI, d: Any) -> None:
    def svc() -> S.HostedService:
        return S.service_for(d.platform)

    @app.get("/build/app/pi/config")
    async def pi_config_get() -> dict[str, Any]:
        return await asyncio.to_thread(
            PCFG.read_config,
            d.platform,
            getattr(d, "fleet_sampler", None),
        )

    @app.put("/build/app/pi/config")
    async def pi_config_put(body: PiConfigPutBody) -> dict[str, Any]:
        try:
            await asyncio.to_thread(PCFG.write_config, body.providers, body.settings)
        except PCFG.PiConfigError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.sentence) from None

        service = svc()
        await asyncio.to_thread(service.refresh_pi_catalog)
        reloaded = await service.reload_running_pi() if body.reload else 0
        cfg = await asyncio.to_thread(
            PCFG.read_config,
            d.platform,
            getattr(d, "fleet_sampler", None),
            probe_missing=False,
        )
        return {"ok": True, "reloaded": reloaded, "config": cfg}

    @app.post("/build/app/pi/sync-local")
    async def pi_config_sync_local(body: PiSyncLocalBody | None = None) -> dict[str, Any]:
        engine_ids = body.engineIds if body is not None else None
        try:
            synced, engines = await asyncio.to_thread(
                PCFG.sync_local_engines_with_discovered,
                d.platform,
                getattr(d, "fleet_sampler", None),
                engine_ids=engine_ids,
            )
        except PCFG.PiConfigError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.sentence) from None

        service = svc()
        reloaded = 0
        if synced:
            await asyncio.to_thread(service.refresh_pi_catalog)
            reloaded = await service.reload_running_pi()
        cfg = await asyncio.to_thread(
            PCFG.read_config,
            d.platform,
            getattr(d, "fleet_sampler", None),
            local_engines=engines,
        )
        return {"ok": True, "synced": synced, "reloaded": reloaded, "config": cfg}
