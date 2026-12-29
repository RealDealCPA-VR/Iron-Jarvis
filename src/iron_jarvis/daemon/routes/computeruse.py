"""Computer-use routes: enablement, approvals, runs.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from typing import Any

from ..schemas import ComputerUseEnable
from ...core.db import session_scope


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/computeruse/screen")
    def computeruse_screen() -> dict[str, Any]:
        """The LIVE VIEW: the most recent browser screenshot (b64 + url + time),
        refreshed after every page-changing action — lets the dashboard show
        what the agent's browser sees in near-real-time."""
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Live browser screens are viewed on your PC only. Open this on your PC: Browser.",
            )
        screen = getattr(d.platform.computeruse, "last_screen", None)
        return {"screen": screen, "enabled": d.platform.computeruse.policy.enabled}

    @app.get("/computeruse")
    def computeruse_status() -> dict[str, Any]:
        return d._cu_status()

    @app.post("/computeruse/enable")
    def computeruse_enable(body: ComputerUseEnable) -> dict[str, Any]:
        from ...computeruse import ComputerUsePolicy, PlaywrightBrowser
        from ...phone.context import from_phone
        from ...settings.writer import SettingError
        from .settings import config_writer

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Computer use settings are changed on your PC only. Open this on your PC: Browser.",
            )

        cu = d.platform.computeruse
        # Build the proposed policy without mutating live state yet (C16-C11).
        fresh = ComputerUsePolicy.from_config(
            {
                "enabled": body.enabled,
                "domain_allowlist": body.domain_allowlist
                if body.domain_allowlist is not None
                else list(cu.policy.domain_allowlist),
                "action_allowlist": body.action_allowlist
                if body.action_allowlist is not None
                else list(cu.policy.action_allowlist),
                "isolation": getattr(cu.policy, "isolation", "isolated"),
                "max_steps": cu.policy.max_steps,
                "max_retries": cu.policy.max_retries,
            }
        )
        writer = config_writer(d)
        try:
            writer._validate({"agent_browser_enabled": bool(body.enabled)})
        except SettingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

        cfg = d.platform.config
        # C16-C11: stage allowlists under the writer lock and persist enabled +
        # allowlists atomically in ONE persist_config_values call via
        # writer.apply(), rolling back cfg.computer_use on any error so neither
        # memory nor config.toml diverges.
        with writer._lock:
            old_cu_cfg = dict(getattr(cfg, "computer_use", {}) or {})
            staged_cu_cfg = dict(old_cu_cfg)
            staged_cu_cfg["domain_allowlist"] = list(fresh.domain_allowlist)
            staged_cu_cfg["action_allowlist"] = list(fresh.action_allowlist)
            cfg.computer_use = staged_cu_cfg
            try:
                writer.apply({"agent_browser_enabled": bool(body.enabled)}, actor="browser_page")
            except SettingError as exc:
                cfg.computer_use = old_cu_cfg
                raise HTTPException(status_code=400, detail=str(exc)) from None
            except BaseException:
                cfg.computer_use = old_cu_cfg
                raise

            # UPDATED IN PLACE, NEVER REBOUND (v1.235.0): Browser capability holds
            # the same ComputerUsePolicy instance as computeruse.
            for field in (
                "enabled",
                "domain_allowlist",
                "action_allowlist",
                "isolation",
                "max_steps",
                "max_retries",
            ):
                setattr(cu.policy, field, getattr(fresh, field))
            # Switch to a real isolated browser when enabling (needs `playwright install`).
            if body.enabled and type(cu.browser).__name__ == "FakeBrowser":
                cu.browser = PlaywrightBrowser()
        return d._cu_status()

    @app.get("/computeruse/approvals")
    def computeruse_approvals() -> dict[str, Any]:
        # v1.515.0 (second review B5): no typed text leaves here. New rows keep
        # none (``computeruse.approvals.stored_action``); a row kept by an
        # older version is masked on the way out, never shown.
        # C19-C5: pending approval rows carry live PC browser screenshots.
        from ...computeruse.approvals import masked_action_json
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Live browser screens are viewed on your PC only. Open this on your PC: Browser.",
            )

        rows = []
        for a in d.platform.computeruse.approvals.pending():
            row = a.model_dump()
            row["action_json"] = masked_action_json(str(row.get("action_json") or ""))
            rows.append(row)
        return {"approvals": rows}

    @app.post("/computeruse/approvals/{approval_id}/approve")
    def computeruse_approve(approval_id: str) -> dict[str, Any]:
        from ...computeruse.approvals import ApprovalStateError
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="This card is answered on your PC: open Iron Jarvis there.",
            )
        # 404 on an unknown/stale id instead of faking success — for a
        # human-gated capability, a "approved" reply that recorded nothing is a
        # trust lie (mirrors every other id-based mutation). C17-C4: 409 when
        # already decided/consumed so spent or denied approvals cannot be replayed.
        try:
            updated = d.platform.computeruse.approvals.approve(approval_id)
        except ApprovalStateError:
            raise HTTPException(
                status_code=409,
                detail="That approval has already been decided.",
            ) from None
        if updated is None:
            raise HTTPException(status_code=404, detail="no such approval")
        return {"id": approval_id, "status": "approved"}

    @app.post("/computeruse/approvals/{approval_id}/deny")
    def computeruse_deny(approval_id: str) -> dict[str, Any]:
        from ...computeruse.approvals import ApprovalStateError
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="This card is answered on your PC: open Iron Jarvis there.",
            )
        try:
            updated = d.platform.computeruse.approvals.deny(approval_id)
        except ApprovalStateError:
            raise HTTPException(
                status_code=409,
                detail="That approval has already been decided.",
            ) from None
        if updated is None:
            raise HTTPException(status_code=404, detail="no such approval")
        return {"id": approval_id, "status": "denied"}

    @app.get("/computeruse/runs")
    def computeruse_runs(limit: int = 20) -> dict[str, Any]:
        """Recent run HISTORY (newest first) — finished runs stay inspectable
        instead of vanishing when the live status card moves on."""
        from sqlmodel import select

        from ...computeruse.models import ComputerUseRun

        limit = max(1, min(int(limit), 200))
        with session_scope(d.platform.engine) as db:
            rows = db.exec(
                select(ComputerUseRun)
                .order_by(ComputerUseRun.created_at.desc())  # type: ignore[attr-defined]
                .limit(limit)
            ).all()
            runs = [
                {
                    "id": r.id,
                    "task": r.task,
                    "status": r.status,
                    "ok": (
                        True
                        if r.status == "completed"
                        else False
                        if r.status in ("failed", "blocked")
                        else None
                    ),
                    "steps": r.steps,
                    "started_at": r.created_at.isoformat() if r.created_at else None,
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                }
                for r in rows
            ]
        return {"runs": runs}

    @app.get("/computeruse/runs/{run_id}")
    def computeruse_run(run_id: str) -> dict[str, Any]:
        # C19-C5: run detail includes full PC browser trace URLs and page text.
        from ...computeruse.models import ComputerUseRun
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Live browser screens are viewed on your PC only. Open this on your PC: Browser.",
            )

        with session_scope(d.platform.engine) as db:
            run = db.get(ComputerUseRun, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="no such run")
        return run.model_dump()
