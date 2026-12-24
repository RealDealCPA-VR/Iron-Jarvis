"""Build › Code contextual Swarm / Hive visualizer route (v1.799.0).

Thin read-only route over :mod:`iron_jarvis.hosted.swarm_view`. All filesystem
reads run off the asyncio event loop via ``asyncio.to_thread``.

* ``GET /build/app/sessions/{sid}/swarm?after=<seq>`` — unified snapshot of an
  Antigravity ``/swarm`` or Iron Jarvis ``hosted/<sid>/swarm`` multi-harness
  team board (goal, threads, members, incremental messages, live indicator).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from ...hosted import service as S
from ...hosted import swarm_view as SW


def register(app: FastAPI, d: Any) -> None:
    def svc() -> S.HostedService:
        return S.service_for(d.platform)

    @app.get("/build/app/sessions/{sid}/swarm")
    async def app_session_swarm(sid: str, after: int = 0) -> dict[str, Any]:
        service = svc()
        try:
            row = await service._row(sid)
        except S.Refused as r:
            raise HTTPException(status_code=r.status, detail=r.sentence) from None
        return await asyncio.to_thread(SW.read_swarm, service.home, row, after=max(0, after))
