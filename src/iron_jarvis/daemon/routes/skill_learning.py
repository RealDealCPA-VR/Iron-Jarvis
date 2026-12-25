"""Skill-learning routes (v1.135.0): the suggest-only skill loop's review UI.

Finished sessions mint candidates (orchestrator step 4); a distill sweep turns
them into reviewable draft skills (real provider only — never mock); nothing
lands in the skills directory until approve. These routes serve the Skills
page's "Suggested skills" section: the overview, the proposal lifecycle
(approve / reject), a manual "Distill now", and the two persisted settings.

REGISTRATION ORDER MATTERS: this module registers BEFORE routes/agents.py in
create_app, because agents.py's ``GET /skills/{name}`` catch-all would
otherwise swallow the literal ``/skills/learning`` path (pinned by a test).

Closure-local state is reached through ``d`` (the create_app deps object).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel
from fastapi import FastAPI, HTTPException

from ..schemas import SkillLearningSettingsPatch, SkillProposalApproveBody


def _evidence(text: Any) -> dict[str, Any]:
    """A chat draft's evidence (next leaps 19-a) as the views show it: when
    each task was asked for, the days, the tools and the file kinds. The
    owner's words and the chat ids stay in the record. {} for a run's."""
    from ...learning.repeats import load_evidence

    got = load_evidence(text)
    if not got:
        return {}
    units = [u for u in got.get("units") or [] if isinstance(u, dict)]
    return {
        "units": [{"at": u.get("at")} for u in units],
        "days": [str(d) for d in got.get("days") or []],
        "tools": [str(t) for t in got.get("tools") or []],
        "kinds_in": [str(k) for k in got.get("kinds_in") or []],
        "kinds_out": [str(k) for k in got.get("kinds_out") or []],
        # The intelligence plan, release 10: the draft's final text was
        # found clean when it was written (``skills/draft_check``).
        "checked": got.get("checked") is True,
        # Release D1: the one chat the owner taught (never its id or file).
        **({"taught": {k: str(got["taught"].get(k) or "") for k in ("tool", "title", "model")}}
           if isinstance(got.get("taught"), dict) else {}),
        # Next leaps 19-c: the ONE client a draft was made for (the card
        # says whose, by the client's name).
        **({"client": str(got["client"])} if _client_id(got.get("client")) else {}),
    }


def _client_id(value: Any) -> bool:
    from ...workmap.clients import CLIENT_ID_RE

    return isinstance(value, str) and bool(CLIENT_ID_RE.match(value))


def _tryout_view(text: Any) -> dict[str, Any]:
    """A draft's tryout as Improvements and the Skills page read it: its
    state, the counts and the ONE line built from them (``skills/tryout``).
    Never a session id or a file name."""
    from ...skills import tryout as T

    t = T.load(text)
    if not t:
        return {}
    matched, judged = T.counts(t)
    line = T.line(t)
    # Release C: how the owner's own model did, in the same line (never
    # without the line it follows).
    own = T.own_line(t) if line else ""
    return {"state": str(t.get("state") or ""), "matched": matched, "judged": judged,
            "line": f"{line} {own}" if own else line}


def _proposal_view(p) -> dict[str, Any]:
    """One proposal, FLAT (the POST /sessions convention) — always carries
    ``status`` so the UI can filter pending itself."""
    try:
        source_ids = json.loads(p.source_session_ids or "[]")
    except (TypeError, ValueError):
        source_ids = []
    return {
        "id": p.id,
        "kind": p.kind,
        "skill_name": p.skill_name,
        "description": p.description,
        "body_md": p.body_md,
        "prev_body_md": p.prev_body_md,
        "source_session_ids": source_ids,
        # 19-a: "run" or "chat" (an older row's NULL is a run's), and a chat
        # draft's evidence (its days and tools; never a file name).
        "source": str(getattr(p, "source", "") or "run"),
        "evidence": _evidence(getattr(p, "evidence_json", "")),
        # The skill tryouts plan, release A: the night review's tries of this
        # draft on a copy of the work ({} = not tried yet).
        "tryout": _tryout_view(getattr(p, "tryout_json", "")),
        "status": p.status,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "decided_at": p.decided_at.isoformat() if p.decided_at else None,
    }


def _proposal_views(engine: Any, rows: list) -> list[dict[str, Any]]:
    """The Skills page's list: each :func:`_proposal_view`, and for a draft
    made for ONE client (next leaps 19-c) ``client_line`` ("Used only in the
    folders of Hartleys.") with its SKILL.md shown without the ``client:``
    line (Approve keeps the client from the draft's evidence)."""
    from ...inbox.collect import _without_client_line, client_names, client_skill_words

    views = [_proposal_view(p) for p in rows]
    names = client_names(engine) if any(v["evidence"].get("client") for v in views) else {}
    for v in views:
        line, _note = client_skill_words(v["evidence"], names)
        if line:
            v["client_line"] = line
            v["body_md"] = _without_client_line(v["body_md"])
            if v.get("prev_body_md"):
                v["prev_body_md"] = _without_client_line(v["prev_body_md"])
    return views


def _decision_error(exc: ValueError) -> HTTPException:
    """Map the engine's ValueError: unknown proposal → 404, already-decided →
    409 (a double-click must not read as "it vanished")."""
    detail = str(exc)
    status = 404 if "no such proposal" in detail else 409
    return HTTPException(status_code=status, detail=detail)


class TeachBody(BaseModel):
    """Release D1: the chat to teach (``tool``: "claude-code", "codex" or
    "chat" for an Iron Jarvis chat; ``id``: its id)."""

    tool: str
    id: str


class CaptureSkillFromTurnBody(BaseModel):
    """v1.806.0: instant single-turn skill capture request body."""

    thread_id: str
    turn_id: str = ""
    title: str = ""
    save_directly: bool = False
    overwrite: bool = False


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""

    def _engine():
        engine = getattr(d.platform, "skill_learning", None)
        if engine is None:  # pragma: no cover — always built by build_platform
            raise HTTPException(status_code=503, detail="skill learning unavailable")
        return engine

    def _settings_view() -> dict[str, bool]:
        cfg = d.platform.config
        return {
            "enabled": bool(getattr(cfg, "skill_learning_enabled", True)),
            "auto_approve": bool(getattr(cfg, "skill_learning_auto_approve", False)),
        }

    @app.get("/skills/learning")
    def skill_learning_overview() -> dict[str, Any]:
        """Everything the Skills page's learning section reads in one call.
        The UI binds to enabled/auto_approve/proposals/stats/pending_candidates
        exactly (proposals include ``status``; it filters pending itself)."""
        engine = _engine()
        stats = engine.stats()
        return {
            **_settings_view(),
            "proposals": _proposal_views(d.platform.engine, engine.proposals()),
            "stats": stats.get("skills") or [],
            "pending_proposals": int(stats.get("pending_proposals") or 0),
            "pending_candidates": int(stats.get("pending_candidates") or 0),
        }

    @app.get("/skills/proposals")
    def skill_proposals() -> dict[str, Any]:
        """All proposals, pending first (the GET /sessions {…: [...]} shape)."""
        return {"proposals": _proposal_views(d.platform.engine, _engine().proposals())}

    @app.get("/skills/teach")
    def teach_state(tool: str, id: str) -> dict[str, Any]:  # noqa: A002 - the chat's id
        """Release D1: whether this chat was taught ("none" / "waiting" /
        "taught"), for the chat's Teach item."""
        from ...skills import teach as TT

        return {"state": TT.state(d.platform, tool, id)}

    @app.post("/skills/teach")
    def teach_this(body: TeachBody) -> dict[str, Any]:
        """Release D1: **Teach this to Iron Jarvis** on one chat (a Claude Code
        or Codex chat on this PC, or an Iron Jarvis chat: ``tool`` "chat").
        Keeps one skill candidate; the night review writes and tries the
        skill. Refused in words (400/404/409)."""
        from ...skills import teach as TT

        try:
            return TT.request(d.platform, body.tool, body.id)
        except TT.TeachRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from exc

    @app.post("/skills/teach/withdraw")
    def teach_withdraw(body: TeachBody) -> dict[str, Any]:
        """Release D1: take a teach request back while it waits."""
        from ...skills import teach as TT

        try:
            return TT.withdraw(d.platform, body.tool, body.id)
        except TT.TeachRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from exc

    @app.post("/skills/capture-from-turn")
    async def capture_skill_from_turn_route(
        body: CaptureSkillFromTurnBody,
    ) -> dict[str, Any]:
        """v1.806.0: distill a single chat/build turn into a validated
        ``agentskills.io`` ``SKILL.md`` draft proposal or saved skill.
        Refuses ``mock`` honestly, enforces ``Local only``, masks secrets
        before sending to the model, and runs all DB/disk I/O off-loop."""
        from ...skills import capture as SC

        try:
            return await SC.capture_skill_from_turn(
                d.platform,
                thread_id=body.thread_id,
                turn_id=body.turn_id,
                title=body.title,
                save_directly=body.save_directly,
                overwrite=body.overwrite,
            )
        except SC.CaptureRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from exc

    @app.post("/skills/proposals/{proposal_id}/own-model/accept")
    def accept_own_model(proposal_id: str) -> dict[str, Any]:
        """The skill tryouts plan, release C: "Yes, use it". The skill records
        the owner's own model (``skills/own_model.choose``), one change with
        Undo. Refused in words (404/409) when it cannot be done."""
        from ...skills import own_model as OM

        try:
            return OM.choose(d.platform, proposal_id)
        except OM.OwnModelRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from exc

    @app.post("/skills/proposals/{proposal_id}/own-model/decline")
    def decline_own_model(proposal_id: str) -> dict[str, Any]:
        """Release C: "Not now". The offer is not made again for this skill."""
        from ...skills import own_model as OM

        try:
            return OM.decline(d.platform, proposal_id)
        except OM.OwnModelRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.words) from exc

    @app.post("/skills/proposals/{proposal_id}/approve")
    def approve_skill_proposal(
        proposal_id: str, body: SkillProposalApproveBody
    ) -> dict[str, Any]:
        """Write the proposed skill to disk (an edited ``body_md`` wins) and
        return the decided proposal FLAT. Create never clobbers an existing
        slug; refine overwrites in place — that IS the update path."""
        try:
            record = _engine().approve(proposal_id, body_md=body.body_md)
        except ValueError as exc:
            raise _decision_error(exc)
        return _proposal_view(record)

    @app.post("/skills/proposals/{proposal_id}/reject")
    def reject_skill_proposal(proposal_id: str) -> dict[str, Any]:
        """Dismiss a proposal FLAT; its signature suppresses re-proposing the
        same procedure ("not this" should stick)."""
        try:
            record = _engine().reject(proposal_id)
        except ValueError as exc:
            raise _decision_error(exc)
        return _proposal_view(record)

    @app.post("/skills/learning/distill")
    async def distill_skills_now() -> dict[str, Any]:
        """Run a distill sweep NOW (the Skills page's "Distill now"). Rides the
        same real-provider-only ``complete`` as the automatic sweep — with only
        the offline mock available this is an honest 400, never a fabricated
        skill (crystallize's rule). The UI reads ``distilled`` exactly."""
        engine = _engine()
        complete = d._skill_distill_complete()
        if complete is None:
            raise HTTPException(
                status_code=400,
                detail="connect a model on the Connections page to distill "
                "skill drafts — finished sessions keep queueing offline",
            )
        result = await engine.distill_candidates(complete)
        out = {
            "distilled": len(result.get("proposals") or []),
            "reviewed": int(result.get("reviewed") or 0),
            "proposals": list(result.get("proposals") or []),
            "dismissed": int(result.get("dismissed") or 0),
        }
        if result.get("note"):
            out["note"] = result["note"]
        return out

    @app.patch("/skills/learning/settings")
    def patch_skill_learning_settings(
        body: SkillLearningSettingsPatch,
    ) -> dict[str, Any]:
        """The Skills page's two learning toggles — real persisted settings
        (the v1.127.0 MCP-auto-approve pattern): ``None`` reads without
        changing, writes persist to config.toml, and the response returns the
        effective state so the checkboxes bind to truth."""
        # Redesign S2: the one writer (ledger + Undo).
        from .settings import config_writer

        values: dict[str, Any] = {}
        if body.enabled is not None:
            values["skill_learning_enabled"] = bool(body.enabled)
        if body.auto_approve is not None:
            values["skill_learning_auto_approve"] = bool(body.auto_approve)
        if values:
            config_writer(d).apply(values, actor="skills_page")
        return _settings_view()
