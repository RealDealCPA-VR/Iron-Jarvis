"""That's wrong for every kind of memory — the routes (next leaps 15-b, R3.20).

* ``POST /memory/used/fix {turn_id, kind, item_id, action, text?, thread_id?, line?, session_id?}``
  → ``{ok, state, summary, action_id, kept}``: one item of a reply's ``used``
  list fixed where it is kept (``memory/fix.apply``). The item must be in THAT
  reply's list (the list this process kept for ``turn_id``, else the reply
  saved in chat ``thread_id`` with that ``turnId``; 15-c: with
  ``session_id``, the list agent run ``session_id`` kept on its row) and offer ``action``;
  anything else is refused and nothing changes. On a recap, ``line`` is the
  ONE line that is wrong (``memory/fix.pick_line``). ``action_id`` is the ledger
  row whose ``POST /undo/{id}`` puts it back ("" when there was nothing to
  record or it could not be: the box then says it can't be undone here).
* ``GET /memory/excluded`` → ``{count, items}``: what the owner said not to
  bring up again, for the Memory page (every one listed, with its count).
* ``POST /memory/excluded/{id}/use-again`` → ``{ok, item, action_id}``.

Refusals are plain sentences: 400 a fix that does not fit or an empty or
refused sentence, 404 a reply or item not on record, 409 a source changed
under it. Every read and write runs off the loop.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


class FixBody(BaseModel):
    turn_id: str = ""
    kind: str = ""
    item_id: str = ""
    action: str = ""
    text: str | None = None
    thread_id: str = ""
    #: A recap: the one line that is wrong, as the reply carried it.
    line: str | None = None
    #: Next leaps 15-c: an agent run's item: the run (its session id) whose
    #: own kept list must hold it, in place of a chat reply's turn.
    session_id: str = ""


def register(app: FastAPI, d) -> None:
    """Attach the That's wrong routes; ``d`` is the create_app deps object."""

    @app.post("/memory/used/fix")
    async def memory_used_fix(body: FixBody) -> dict[str, Any]:
        """Fix one thing a reply was given from memory (That's wrong)."""
        from ...memory import fix as F

        def _do() -> dict[str, Any]:
            of_run = bool(body.session_id.strip())
            if of_run:
                # 15-c: an agent run's From memory line: ITS kept list.
                items = F.run_items(d.platform, body.session_id[:200])
            else:
                items = F.turn_list(d.platform, body.turn_id[:200], body.thread_id[:200])
            if items is None:
                raise F.FixRefused(F.RUN_GONE if of_run else F.REPLY_GONE, 404)
            item = F.find_item(items, body.kind[:40], body.item_id[:200])
            if item is None:
                raise F.FixRefused(F.NOT_IN_RUN if of_run else F.NOT_IN_REPLY, 404)
            fixed = F.apply(d.platform, item, body.action[:20], body.text, (body.line or "")[:800])
            action_id = F.journal(d.platform, item, fixed)
            return {"ok": True, "state": fixed.state, "summary": fixed.summary, "action_id": action_id,
                    "kept": fixed.kept}

        try:
            return await asyncio.to_thread(_do)
        except F.FixRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.sentence) from None

    @app.get("/memory/excluded")
    async def memory_excluded() -> dict[str, Any]:
        """What the owner said not to bring up again (the Memory page)."""
        from ...memory import excluded as X

        return await asyncio.to_thread(X.listing, d.platform.engine)

    @app.post("/memory/excluded/{row_id}/use-again")
    async def memory_excluded_use_again(row_id: str) -> dict[str, Any]:
        """Bring an excluded item up again, with its Undo."""
        from ...memory import fix as F

        try:
            row, action_id = await asyncio.to_thread(F.use_again, d.platform, str(row_id or "")[:80])
        except F.FixRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.sentence) from None
        return {"ok": True, "item": row, "action_id": action_id}


__all__ = ["FixBody", "register"]
