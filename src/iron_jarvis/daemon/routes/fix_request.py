"""COPY AS A FIX REQUEST's route (v1.423.0, Wave 3 lane B).

``GET /team/fix-request?days=7&session=<thread id>`` → ``{"text",
"problems", "listed", "complete", "since", "until", "sessions",
"local_only_left_out"}`` (v1.423.0 review: ``listed`` — how many problems the
text holds; ``complete`` — False when a source could not be read; R0.2:
``local_only_left_out`` — Local only work left out, never handed on; a
Local only session asked for alone answers ``agents/fix_request.
SCOPE_LOCAL_ONLY`` with a 200): the Markdown report of the
problems Iron Jarvis's own coding sessions and model team ran into
(``agents/fix_request`` — what it reads, what it leaves out and why), for the
owner to paste to the coding agent that works on Iron Jarvis.

* ``days`` — 1 to 30 (anything else is a 422 before anything is read);
* ``session`` — optional: ONE coding session (its thread id, or
  ``build:<id>``), its helpers included. A session that is not a coding
  session answers 404 in words.

A sync ``def``: FastAPI runs it in its threadpool, so the SQLite reads never
run on the event loop. A source that cannot be read is NAMED in the report
(``Could not read: …``) and the answer is still a 200 — never a 500.

v1.656.0 (the owner's request: "a copy as fix request at the end of each chat
interaction"): ``GET /chat/threads/{thread_id}/fix-request?turn=<reply id>``
→ ``{"text", "complete", "local_only_left_out", "calls"}``: the Markdown
report about ONE reply of a plain chat (``agents/fix_request_reply``: how the
reply's rows are found, what is left out and why). A chat that is not there,
a reply the chat does not hold, and a coding session's row answer 404 in
words; a Local only chat answers 200 with ONE line and nothing else. A sync
``def`` too.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query

from ...agents import fix_request as FR
from ...agents import fix_request_reply as FRR

#: What the 404 says (a session that is not a coding session).
UNKNOWN_SESSION = "That coding session was not found. It may have been deleted."
#: v1.656.0: what the reply route's 404s say.
UNKNOWN_CHAT = "That chat was not found. It may have been deleted."
UNKNOWN_REPLY = "That reply was not found in this chat. It may have been replaced or deleted."
NOT_A_CHAT = (
    "That is a coding session, not a chat. Its own “Copy as a fix request” is on the session's Session tab."
)


def register(app: FastAPI, d) -> None:
    @app.get("/chat/threads/{thread_id}/fix-request")
    def chat_reply_fix_request(
        thread_id: str,
        turn: str = Query(..., min_length=1, max_length=200),
    ) -> dict[str, Any]:
        """The fix request about ONE chat reply (see the module docstring).
        Never a 500 for an unreadable record."""
        engine = getattr(getattr(d, "platform", None), "engine", None)
        tid, rid = thread_id.strip()[:200], turn.strip()

        def _kept(g: Any) -> None:
            # Intent-first release 6: pressing the bug icon under a reply is
            # a miss for Improvements, in the user's own words (never a Local
            # only or a phone chat: ``FRR.miss_of_report``). One per reply.
            found = FRR.miss_of_report(g)
            if found is None or engine is None:
                return
            from ...capability_search import learned as L
            from ...capability_search.task_step import own_words

            feature, why, words = found
            L.keep_went_wrong(engine, source=L.SOURCE_REPORT, feature=feature, why=why,
                              title=L.feature_title(d.platform, feature) if feature else "",
                              words=own_words(words), reply_key=f"{tid}:{rid}")

        try:
            return FRR.build_report(engine, thread_id=tid, turn_id=rid, on_gathered=_kept)
        except FRR.UnknownChat:
            raise HTTPException(status_code=404, detail=UNKNOWN_CHAT) from None
        except FRR.NotAChat:
            raise HTTPException(status_code=404, detail=NOT_A_CHAT) from None
        except FRR.UnknownReply:
            raise HTTPException(status_code=404, detail=UNKNOWN_REPLY) from None

    @app.get("/team/fix-request")
    def fix_request(
        days: int = Query(FR.DEFAULT_DAYS, ge=FR.MIN_DAYS, le=FR.MAX_DAYS),
        session: str = Query("", max_length=200),
    ) -> dict[str, Any]:
        """The fix request (see the module docstring). Never a 500 for an
        unreadable record; a 404 only for an unknown ``session``."""
        engine = getattr(getattr(d, "platform", None), "engine", None)
        try:
            return FR.build_report(engine, days=days, session=session.strip())
        except FR.UnknownSession:
            raise HTTPException(status_code=404, detail=UNKNOWN_SESSION) from None


__all__ = ["NOT_A_CHAT", "UNKNOWN_CHAT", "UNKNOWN_REPLY", "UNKNOWN_SESSION", "register"]
