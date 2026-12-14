"""Autonomy routes: intent goals, proposals, autonomy status, sentinels.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).

v1.208.0: the three INTENT-goal endpoints (the Motivation Layer's lightweight
``GoalRecord`` rows — ``d.platform.intent``) relocated from ``/goals`` to
``/autonomy/goals`` HANDLERS VERBATIM, paths only: the public ``/goals``
surface now belongs to goal CONTRACTS (``routes/goals.py`` over the ``goals/``
package), and one user-facing "Goals" concept must not answer with two
different record shapes depending on which module registered first. The
handler names gained an ``intent_`` infix only so the two modules' OpenAPI
operation ids cannot collide — bodies untouched.
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, HTTPException
from typing import Any

from ...core.failures import plain_failure
from ..schemas import (
    GoalBody, GoalPatch, KillBody, ProposalApproveBody, ProposalRejectBody, SentinelAdd, SentinelPatch,
)


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    @app.get("/autonomy/goals")
    def list_intent_goals(status: str | None = None) -> dict[str, Any]:
        return {"goals": [d._goal_view(g) for g in d.platform.intent.list_goals(status)]}

    @app.post("/autonomy/goals")
    def create_intent_goal(body: GoalBody) -> dict[str, Any]:
        try:
            rec = d.platform.intent.add_goal(
                body.text,
                source=body.source,
                category=body.category,
                priority=body.priority,
                autonomy_level=body.autonomy_level,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That goal could not be saved.", exc))
        return d._goal_view(rec)

    @app.patch("/autonomy/goals/{goal_id}")
    def patch_intent_goal(goal_id: str, body: GoalPatch) -> dict[str, Any]:
        rec = d.platform.intent.update_goal(
            goal_id, **{k: v for k, v in body.model_dump().items() if v is not None}
        )
        if rec is None:
            raise HTTPException(status_code=404, detail="goal not found")
        return d._goal_view(rec)

    @app.get("/autonomy/metrics")
    async def autonomy_metrics(days: int = 30) -> dict[str, Any]:
        """How hands-off Jarvis is (v1.402.0): the user's three numbers —
        interruptions per task (and how many could have been avoided), human
        nudges per successful task, and the share of tasks finished with no
        help — over the last ``days`` (1–365, default 30). Counted by
        ``eval.autonomy`` (its docstring is the definition of a task, of
        success and of "avoidable"); every read is off the loop and bounded.
        No data answers zeros; a read that fails answers zeros with ``error``
        (one plain sentence), never a 500."""
        import asyncio
        import logging

        from ...eval import autonomy as _autonomy

        from ...motivation import notice_learning

        days = max(1, min(int(days or 30), 365))
        try:
            out = await asyncio.to_thread(_autonomy.read_metrics, d.platform.engine, days)
        except Exception:  # noqa: BLE001 — a metric page never 500s
            logging.getLogger(__name__).warning("autonomy metrics could not be read", exc_info=True)
            out = _autonomy.empty(days)
            out["error"] = "The numbers could not be read right now."
        # Next leaps 03-d: the suggestions from the record, kind by kind
        # (made, Yes, No, the share of Yes): a dull kind shows here. Read on
        # its own: one that cannot be read is None, never the page's 500.
        try:
            out["suggestions"] = await asyncio.to_thread(notice_learning.metrics, d.platform, days)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("suggestion counts could not be read", exc_info=True)
            out["suggestions"] = None
        return out

    @app.get("/proposals")
    def list_proposals(status: str | None = None) -> dict[str, Any]:
        return {
            "proposals": [d._proposal_view(p) for p in d.platform.intent.list_proposals(status)]
        }

    @app.post("/proposals/{proposal_id}/approve")
    async def approve_proposal(proposal_id: str, body: ProposalApproveBody | None = None) -> dict[str, Any]:
        # Next leaps 03-b: a Yes pressed on the line under a chat reply names
        # that chat, so the run it starts writes its last line home there. A
        # chat that cannot take reports (not saved, a coding session, a phone
        # conversation) is dropped: the run reports nowhere, as before.
        chat = ""
        if body is not None and body.chat_thread_id.strip():
            import asyncio

            from ...agents.chat_delivery import stampable_chat

            chat = await asyncio.to_thread(stampable_chat, d.platform.engine, body.chat_thread_id)
        try:
            session = await d.platform.intent.approve(
                proposal_id, wait=False, **({"chat_thread_id": chat} if chat else {}),
            )
        except KeyError:
            from ...motivation.notice_learning import NOT_THERE

            raise HTTPException(status_code=404, detail=NOT_THERE)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=plain_failure("That suggestion could not be approved.", exc))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=plain_failure("Iron Jarvis is not allowed to run that suggestion.", exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That suggestion could not be run.", exc))
        door = getattr(session, "door", None)
        if isinstance(door, str):
            # Next leaps 03-a: a Yes that starts nothing opens a new chat in
            # the suggestion's folder (the page goes there; nothing is sent).
            from ...motivation.notices import CHAT_ASK_DOOR

            note = ("A new chat opens with the request in the box. Nothing is sent until you send it."
                    if door.startswith(CHAT_ASK_DOOR)
                    else "A new chat opens in that folder. Nothing starts until you send.")
            return {"status": "opened", "door": door, "session_id": None, "note": note}
        return {"status": "executed", "session_id": session.id if session else None}

    def _stop_kind(kind: str) -> str:
        """Next leaps 03-a: that kind's switch off (the ONE writer: ledger
        + Undo) and what else of that kind waits taken off the list. Its
        note ("" for a kind with no switch). Called from sync routes: the
        threadpool, where the writer and the row writes belong."""
        from ...motivation import notice_learning, notices
        from .settings import config_writer

        key = notices.SETTING_OF.get(kind or "")
        if not key:
            return ""
        config_writer(d).apply({key: False}, actor="improvements")
        notices.withdraw_kind(d.platform, kind)
        return notice_learning.STOP_NOTE.format(words=notices.kind_words(kind))

    @app.post("/proposals/{proposal_id}/reject")
    def reject_proposal(proposal_id: str, body: ProposalRejectBody | None = None) -> dict[str, Any]:
        from ...motivation import notice_learning

        stop = bool(body is not None and body.stop_kind)
        # Next leaps 03-d: a No to a suggestion from the record goes through
        # ITS one writer: it lands only on a row that waits (or was
        # withdrawn), and the No that makes three in a row for its kind
        # carries "Stop suggesting this kind?" (``ask_stop``), once.
        got = notice_learning.answer_no(d.platform, proposal_id, stop=stop)
        if got is None:
            rec = d.platform.intent.reject(proposal_id)
            if rec is None:
                raise HTTPException(status_code=404, detail=notice_learning.NOT_THERE)
            return {"status": rec.status}
        if not got.changed and not stop:
            # Answered already (Yes or No, here or on another door): nothing
            # is written over, and the press hears so (as a second Yes does).
            # In plain words, never the row's status (CLAUDE.md: no engine
            # words on screen): Improvements, the Autonomy page and chat's
            # "Not done: ..." show this detail as it is.
            raise HTTPException(status_code=409, detail=notice_learning.ALREADY_ANSWERED)
        out: dict[str, Any] = {"status": got.status}
        if stop:
            # "Stop suggesting this kind" = this No and that kind off.
            note = _stop_kind(got.kind)
            if note:
                out["stopped_kind"] = got.kind
                out["note"] = note
        elif got.ask:
            out["ask_stop"] = notice_learning.ask_view(got.ask)
        return out

    @app.post("/notices/kinds/{kind}/stop")
    def notice_kind_stop(kind: str) -> dict[str, Any]:
        """03-d: Stop suggesting this kind, answered on the question the
        third No in a row carries (the suggestion is already answered)."""
        note = _stop_kind(kind)
        if not note:
            raise HTTPException(status_code=404, detail="There is no such kind of suggestion.")
        return {"ok": True, "stopped_kind": kind, "note": note}

    @app.post("/notices/kinds/{kind}/on")
    def notice_kind_on(kind: str) -> dict[str, Any]:
        """03-d: Suggest again, on a kind you stopped (Improvements' "Kinds
        you stopped"): its switch on through the ONE settings writer (a
        ledger row, with Undo)."""
        from ...motivation import notice_learning, notices
        from ...settings.writer import SettingError
        from .settings import config_writer

        key = notices.SETTING_OF.get(kind or "")
        if not key:
            raise HTTPException(status_code=404, detail="There is no such kind of suggestion.")
        try:
            change = config_writer(d).apply({key: True}, actor="improvements")
        except SettingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        note = notice_learning.AGAIN_NOTE.format(words=notices.kind_words(kind))
        if not notices.master_on(d.platform):
            note = f"{note} {notice_learning.MASTER_OFF_NOTE}"
        return {"ok": True, "kind": kind, "action_id": change.action_id, "note": note}

    def _notice_offer_answer(which: str, value: bool) -> dict[str, Any]:
        """Next leaps 03-c (D-03.4): the mail's or the calendar's switch,
        answered on its offer: through the ONE settings writer (a ledger row,
        with Undo). A sync route: the threadpool, where the writer belongs."""
        from ...motivation import notices
        from ...settings.writer import SettingError
        from .settings import config_writer

        key = notices.OFFER_SETTING.get(which)
        if key is None:
            raise HTTPException(status_code=404, detail="There is no such offer.")
        try:
            change = config_writer(d).apply({key: value}, actor="improvements")
        except SettingError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        words = notices.OFFER_WORDS[which]
        return {"ok": True, "note": words["on_note"] if value else words["no_note"],
                "action_id": change.action_id}

    @app.post("/notices/{which}/on")
    def notice_offer_on(which: str) -> dict[str, Any]:
        """03-c: Turn it on (the offer's Yes)."""
        return _notice_offer_answer(which, True)

    @app.post("/notices/{which}/decline")
    def notice_offer_decline(which: str) -> dict[str, Any]:
        """03-c: Not now: answered (off), never offered again."""
        return _notice_offer_answer(which, False)

    @app.get("/autonomy")
    def autonomy_status() -> dict[str, Any]:
        cfg = d.platform.config
        used_actions, used_tokens = d.platform.intent._global_window_usage()
        return {
            "enabled": getattr(cfg, "autonomy_enabled", False),
            "level": getattr(cfg, "autonomy_level", "suggest"),
            "dry_run": getattr(cfg, "autonomy_dry_run", False),
            "kill_switch": getattr(cfg, "autonomy_kill_switch", False),
            "tick_seconds": getattr(cfg, "autonomy_tick_seconds", 900),
            "max_actions_per_day": getattr(cfg, "autonomy_max_actions_per_day", 5),
            "max_tokens_per_day": getattr(cfg, "autonomy_max_tokens_per_day", 50000),
            "used_actions_24h": used_actions,
            "used_tokens_24h": used_tokens,
            "active_goals": len(d.platform.intent.list_goals(status="active")),
            "pending_proposals": len(d.platform.intent.list_proposals(status="pending")),
            # H-33: what each paired computer holding coding work this
            # computer sent said to the stop Emergency stop sent it (a sync
            # route: the row read belongs in the threadpool).
            "other_computers": _other_computers(getattr(cfg, "autonomy_kill_switch", False)),
        }

    def _other_computers(on: Any) -> list[dict[str, Any]]:
        if not bool(on):
            return []
        from ...harness.peer_code import stop_answers

        return stop_answers(d.platform.engine)

    @app.post("/autonomy/kill")
    async def autonomy_kill(body: KillBody) -> dict[str, Any]:
        """Global kill switch: engage (default) or release. Persisted to config.

        v1.351.0 (readiness audit G13): engaging it is real. New unattended
        work is refused at ``Orchestrator.create_session`` (a due schedule
        records a skip on its row), and what unattended doors already have
        RUNNING is cancelled here, before the answer — ``stopped`` counts it
        so the page can say so. Chat and work a person started keep going.
        (The platform's ``config.changed`` watcher does the same for every
        other door that flips the switch; by the time it runs these rows are
        already stopped, so it finds nothing twice.) A sync route: FastAPI's
        threadpool, where the row read and the cross-thread cancel belong.

        H-33: the write and the stop run on a worker thread (as before), and
        then, turned ON, each paired computer that holds coding work this
        computer sent is sent the stop the phone's "stop N" sends
        (``harness/peer_code.stop_sent_work``: on its own tracked task, each
        request bounded); ``other_computers`` (only when one was asked) says
        each one's line as it stands now ("asking"), and ``GET /autonomy``
        says what they answered. Turned OFF, those answers are forgotten:
        each turn-on's lines are its own."""
        # Redesign S2: the one writer (ledger + Undo, loop re-armed).
        from .settings import config_writer

        from ...settings.writer import SettingError

        def engage() -> int:
            try:
                config_writer(d).apply({"autonomy_kill_switch": bool(body.enabled)}, actor="autonomy_page")
            except SettingError as exc:
                # Next leaps 11-a: a paired phone may turn Emergency stop on,
                # never off (settings/writer says so in words).
                raise HTTPException(status_code=403, detail=str(exc)) from None
            stopped: list[str] = []
            if bool(d.platform.config.autonomy_kill_switch):
                orch = getattr(d, "orchestrator", None) or getattr(d.platform, "orchestrator", None)
                stop = getattr(orch, "stop_unattended", None)
                if callable(stop):
                    stopped = list(stop() or [])
            else:
                # H-33: turned off, what the stops came to is forgotten, so a
                # later turn-on never shows it as its own (unless a turn-on
                # came between).
                from ...harness.peer_code import forget_stop_answers

                forget_stop_answers(d.platform.engine,
                                    still_off=lambda: not bool(d.platform.config.autonomy_kill_switch))
            return len(stopped)

        stopped = await asyncio.to_thread(engage)
        others: list[dict[str, Any]] = []
        if bool(d.platform.config.autonomy_kill_switch):
            from ...harness.peer_code import stop_sent_work

            others = await stop_sent_work(d.platform)
        out: dict[str, Any] = {"kill_switch": d.platform.config.autonomy_kill_switch, "stopped": stopped}
        if others:
            # Only when some computer was asked: the answer keeps its shape
            # for everyone with no paired computer holding work.
            out["other_computers"] = others
        return out

    @app.post("/autonomy/tick")
    async def autonomy_tick(wait: bool = False) -> dict[str, Any]:
        """Run a single deliberation pulse now (no-ops when autonomy is disabled)."""
        return await d.platform.intent.deliberate(wait=wait)

    @app.get("/autonomy/briefing")
    def autonomy_briefing() -> dict[str, Any]:
        """Read-only briefing summary. Pushing it (a side effect) is POST-only so
        the Origin/CSRF guard (which only gates non-GET) actually protects it."""
        return d.platform.intent.briefing(notify=False)

    @app.post("/autonomy/briefing")
    def autonomy_briefing_push() -> dict[str, Any]:
        """Summarise + PUSH the briefing to the configured comm channel(s)."""
        return d.platform.intent.briefing(notify=True)

    @app.get("/sentinels")
    def list_sentinels() -> dict[str, Any]:
        # Idea 39 (39-a): each row says which chat it reports to, one read.
        from ...agents import chat_delivery as _cd

        rows = d.platform.sentinels.list()
        titles = _cd.chat_titles(d.platform.engine, [getattr(s, "chat_thread_id", "") for s in rows])
        # Leap 05-a: a watcher that starts a rule names its rule.
        rule_names: dict[str, str] = {}
        if any(getattr(s, "mode", "") == "rule" for s in rows):
            rule_names = {r.id: r.name for r in d.platform.reflex.list()}
        out = []
        for s in rows:
            view = d._sentinel_view(s)
            view["reports_to"] = _cd.reports_to_view(view.get("chat_thread_id"), titles)
            if view.get("mode") == "rule":
                view["rule_name"] = rule_names.get(view.get("rule_id") or "", "")
            out.append(view)
        return {
            "enabled": getattr(d.platform.config, "sentinels_enabled", False),
            "sentinels": out,
        }

    @app.post("/sentinels")
    def create_sentinel(body: SentinelAdd) -> dict[str, Any]:
        try:
            rec = d.platform.sentinels.add(
                body.name,
                path=body.path,
                glob=body.glob,
                task=body.task,
                kind=body.kind,
                agent_type=body.agent_type,
                risk=body.risk,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That watcher could not be saved.", exc))
        return d._sentinel_view(rec)

    def _refuse_a_rules_watcher(name: str) -> None:
        """Leap 05-a (review): a file rule's own watcher is changed and
        removed with its rule (Rules), never here: 409 in words."""
        from ...triggers.starts import rule_owns_words

        words = rule_owns_words(d.platform, d.platform.sentinels.get(name))
        if words:
            raise HTTPException(status_code=409, detail=words)

    @app.patch("/sentinels/{name}")
    def edit_sentinel(name: str, body: SentinelPatch) -> dict[str, Any]:
        """PARTIAL edit (v1.449.0, Wave D item 34): the fields given replace
        the stored ones, the rest are kept; a changed watch spec passes the
        add-time rules first (400 in words) and starts a new baseline. 404
        for an unknown watcher."""
        fields = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "glob"}
        _refuse_a_rules_watcher(name)
        try:
            rec = d.platform.sentinels.update(name, **fields)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That watcher could not be changed.", exc))
        if rec is None:
            raise HTTPException(status_code=404, detail="sentinel not found")
        return d._sentinel_view(rec)

    @app.delete("/sentinels/{name}")
    def delete_sentinel(name: str) -> dict[str, Any]:
        # v1.504.0 (north-star plan 4.8): recorded with its Undo, the way
        # chat's sentinel_delete is (settings/page_records).
        from ...settings import page_records as _pr

        _refuse_a_rules_watcher(name)
        prior = _pr.snapshot(d.platform, "sentinel", name)
        if not d.platform.sentinels.remove(name):
            raise HTTPException(status_code=404, detail="sentinel not found")
        action_id = ""
        if prior is not None:
            action_id = _pr.journal_removal(
                d.platform, tool="sentinel_delete", record="sentinel", name=name, prior=prior,
                summary=f"Removed the watcher '{name}'.",
            )
        return {"deleted": name, "action_id": action_id}

    @app.post("/sentinels/poll")
    def poll_sentinels() -> dict[str, Any]:
        """Run one polling sweep now (suggest-only; no-ops when sentinels disabled).

        Mints SUGGEST-ONLY proposals for any noticed changes — never a session.
        Guarded by config.sentinels_enabled so a manual poke can't bypass opt-in.
        Review (05-a): only the watchers that suggest — a rule's own watcher
        is checked by the loop, which starts its rule; this answer (and the
        page's sentence) is about suggestions only.
        """
        if not getattr(d.platform.config, "sentinels_enabled", False):
            return {"ran": False, "reason": "sentinels_disabled", "proposals": []}
        created = d.platform.sentinels.poll_once(d.platform.intent, suggest_only=True)
        return {"ran": True, "proposals": [p.id for p in created]}
