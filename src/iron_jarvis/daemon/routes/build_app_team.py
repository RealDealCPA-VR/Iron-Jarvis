"""Build › Code Multi-Harness Team routes (v1.800.0).

Thin HTTP layer over :mod:`iron_jarvis.hosted.multi_team`:

* ``GET /build/app/team-presets`` — list built-in + custom presets (optional ``?folder=``).
* ``PUT /build/app/team-presets/{preset_id}`` — create/update a custom preset
  (refuses overwriting built-in presets with 400; atomic ``.bak`` write;
  fail-closed on corrupt JSON).
* ``DELETE /build/app/team-presets/{preset_id}`` — delete a custom preset
  (refuses built-in presets with 400).
* ``GET /build/app/sessions/{sid}/team`` — current team run status for ``sid``
  (404 on unknown session).
* ``POST /build/app/sessions/{sid}/team/start`` — start a multi-harness team
  orchestration run (validates task, folder, roster, Emergency stop, active run
  conflict 409, installed harnesses).
* ``POST /build/app/sessions/{sid}/team/stop`` — cancel active team run and
  interrupt active helper turns cleanly.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...hosted import multi_team as MT
from ...hosted import service as S


class TeamPresetPutBody(BaseModel):
    name: str = Field(default="", max_length=200)
    folder: str = Field(default="", max_length=1200)
    lead: Any = None
    workers: Any = None
    reviewer: Any = None
    maxRounds: Any = MT.DEFAULT_ROUNDS


class TeamStartBody(BaseModel):
    task: str = Field(default="", max_length=25_000)
    lead: Any = None
    workers: Any = None
    reviewer: Any = None
    maxRounds: Any = MT.DEFAULT_ROUNDS
    presetId: str = Field(default="", max_length=80)


def register(app: FastAPI, d: Any) -> None:
    def svc() -> S.HostedService:
        return S.service_for(d.platform)

    def _raise_team_err(exc: MT.MultiTeamError) -> None:
        raise HTTPException(status_code=exc.status, detail=exc.sentence) from None

    @app.get("/build/app/team-presets")
    async def list_team_presets(folder: str = "") -> dict[str, Any]:
        service = svc()
        presets = await asyncio.to_thread(MT.list_presets, service.home, folder=folder)
        return {"presets": presets}

    @app.put("/build/app/team-presets/{preset_id}")
    async def put_team_preset(preset_id: str, body: TeamPresetPutBody, folder: str = "") -> dict[str, Any]:
        service = svc()
        try:
            preset, presets = await asyncio.to_thread(
                MT.save_preset,
                service.home,
                preset_id,
                body.model_dump(),
                filter_folder=folder,
            )
        except MT.MultiTeamError as exc:
            _raise_team_err(exc)
        return {"ok": True, "preset": preset, "presets": presets}

    @app.delete("/build/app/team-presets/{preset_id}")
    async def delete_team_preset(preset_id: str, folder: str = "") -> dict[str, Any]:
        service = svc()
        try:
            presets = await asyncio.to_thread(
                MT.delete_preset,
                service.home,
                preset_id,
                filter_folder=folder,
            )
        except MT.MultiTeamError as exc:
            _raise_team_err(exc)
        return {"ok": True, "presets": presets}

    @app.get("/build/app/sessions/{sid}/team")
    async def get_session_team(sid: str) -> dict[str, Any]:
        service = svc()
        try:
            await service._row(sid)
        except S.Refused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.sentence) from None
        return MT.manager_for(service).status_view(sid)

    @app.post("/build/app/sessions/{sid}/team/start")
    async def start_session_team(sid: str, body: TeamStartBody) -> dict[str, Any]:
        service = svc()
        mgr = MT.manager_for(service)
        try:
            run = await mgr.start(service, sid, body.model_dump())
        except MT.MultiTeamError as exc:
            _raise_team_err(exc)
        return {"ok": True, "run": run}

    @app.post("/build/app/sessions/{sid}/team/stop")
    async def stop_session_team(sid: str) -> dict[str, Any]:
        service = svc()
        mgr = MT.manager_for(service)
        try:
            run = await mgr.stop(service, sid)
        except MT.MultiTeamError as exc:
            _raise_team_err(exc)
        return {"ok": True, "run": run}


__all__ = ["TeamPresetPutBody", "TeamStartBody", "register"]
