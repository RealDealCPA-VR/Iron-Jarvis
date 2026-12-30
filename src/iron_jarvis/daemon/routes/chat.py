"""Direct-chat routes: /chat, threads, personas.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import json
import logging
import os
import re as _re
import threading
import time
import weakref

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pathlib import Path
from sqlmodel import select
from types import SimpleNamespace
from typing import Any

from ..schemas import (
    ThreadQueueBody,
    TurnSteerBody,
    ChatArchiveBody,
    ChatBody,
    ChatCompactBody,
    ChatCrystallizeBody,
    ChatFeedbackBody,
    ChatRememberBody,
    ChatShareBody,
    PersonaCreateBody,
    PersonaSaveBody,
)
from ...core.db import CONVERSATION_WRITE_LOCK, session_scope
from ...core.models import AgentState, PermissionMode
from ...memory import commit as _commit
from ...core.approvals import DECISIONS, ChatApprovals
from ...core.approvals import InterruptNote as _InterruptNote
from ...core.approvals import settled_actor as _settled_actor
from ...core.approvals import surface_for as _interrupt_surface
from ...core.grants import args_hash as _grant_hash
from ...core import risk_door as _risk_door
from ...core import auto_approve as _auto
from ...core.turns import CHAT_INFLIGHT, STOP_BY_YOU, TURNS, thread_key
from ...tools.reversible import call_reversible_flag as _call_reversible_flag
from ...tools.base import failure_is_outside_text
from ...eval import call_ledger as _call_ledger
from ...providers import egress as _egress
from ...providers.adapters.base import refusal_of as _refusal_of
from ...providers.reasoning import normalize_level
from ...providers.failure_words import is_generic_title as _is_generic_title
from ..doors import (
    collect_doors,
    door_for,
    failure_door_for,
    offered_app,
    with_connect_door,
)

# The chat TURN lives in daemon/chat_turn.py (v1.136.0 messaging surfaces):
# POST /chat is a thin wrapper over run_chat_turn so headless callers (the
# comm inbound poller) run the SAME engine. The helpers are imported BACK
# here because POST /chat/stream deliberately keeps its own inline copy of
# the loop (SSE stays out of this arc) and the thread routes share the caps.
from ...core.trust import (
    LOW_TRUST_PROMPT,
    TRUST_LOW,
    deny_names,
    kept_away,
    low_trust_overrides,
    normalize_trust,
)
# The module itself, for the knobs read at CALL time (tests shrink
# ``_FINAL_ANSWER_TIMEOUT_S``; a copied constant would not follow).
from .. import chat_turn as _chat_turn
from ..chat_engine import (
    post_checks as _post_checks,
    prep as _prep_engine,
    tool_bookkeeping as _tool_bookkeeping,
)
from .. import durable_turns as _durable
from ...settings.tools import ALWAYS_CARD_TOOLS
from ...harness.helpers import STOPPED_RESULT as _HELPER_STOPPED
from ...harness.helpers import asking as _helper_asking
# Part 3, Phase 2: what separates a Build reply's words from its answer to
# the finish check (lock-step with chat_turn's `combine`).
from ...harness.finish import SEPARATOR as _FINISH_SEPARATOR
from ...harness.closing_offer import SEPARATOR as _CLOSING_OFFER_SEPARATOR
# Part 3, Phase 3: the ledger name of a project checker's run (lock-step with
# chat_turn).
from ...harness.checkers import CALLED_AS as _checkers_called_as
from ...providers import turn_scope as _turn_scope
# v1.390.0 (the Timeline): a harness turn says each billed model call.
from ...harness import timeline as _timeline_mod
# v1.392.0 (the long-jobs plan's Phase 3): a coding session's reply never
# stalls silently — Stop the step, the phone, the summary mid-reply, the cap.
from ...harness import stall as _stall
# v1.422.0 (Wave 2 "Never lose work", B1): a harness turn's round waits out a
# passing provider failure instead of ending the reply.
from ...harness import patience as _patience
from ...harness import reply_cap as _reply_cap_mod
from ...harness.reply_summary import SUMMARY_FRAME as _SUMMARY_FRAME
from ..chat_turn import (
    preference_block,
    remembered_from_result,
    config_cards_from_result,
    media_from_result,
    append_inline_media,
    REPEATED_CALL_LIMIT,
    _repeat_key,
    repeated_call_refusal,
    # v1.344.0 — recovery seams, lock-step with chat_turn (M1/M2/M3).
    RECOVERY_BLOCK,
    # v1.402.0 — the asking policy's short form, lock-step with chat_turn.
    CHAT_ASK_POLICY,
    arms_work,
    with_second_failure_note,
    refusal_label,
    refusal_footnotes,
    # v1.344.0 — an escalation carries the turn (P1), lock-step with chat_turn.
    prior_tool_result_entry,
    cap_prior_tool_results,
    _low_trust_args,
    _low_trust_invoke_kwargs,
    chat_grant_scopes,
    _conversation_grants,
    _grant_invoke_kwargs,
    _grant_covers,
    _can_always,
    _quarantined,
    _held,
    _locked,
    _refused_here,
    _mint_always,
    _taint_chat_turn,  # noqa: F401 — re-exported; the lane taints via _fence_tool_output (v1.311.0)
    _batchable_call,
    _fence_tool_output,
    _has_reported_injection,
    _run_tool_round,
    _invoke_helper,
    _HELPER_TOOLS,
    _trust_receipt,
    _DOC_WRITING_TOOLS,
    _reports_document,  # noqa: F401 — re-exported (the lane reads reported_document_paths)
    reported_document_paths,
    _ESCALATE_SPEC,
    _ESCALATE_TOOL,
    _MAX_ARMED_TOOLS,
    _MAX_CONNECTORS,
    _MAX_TOOL_ROUNDS,
    _WORKFLOW_DRAFT_SPEC,
    _WORKFLOW_DRAFT_TOOL,
    _attachment_budgets,
    _browser_section,
    _page_context_section,
    wants_page_section,
    _prepare_attachments,
    _compose_recall_query,
    _connector_memory_block,  # noqa: F401 — re-exported; the lane reaches it via _gather_grounding (v1.311.0)
    _claimed_write_note,
    CHART_BLOCK,
    DRAFT_BLOCK,
    _creation_honesty_note,
    _enforce_language,  # noqa: F401 — re-exported; POST keeps it (v1.311.0)
    _final_answer_after_tools,  # noqa: F401 — re-exported; POST keeps it (v1.311.0)
    _final_answer_messages,
    _language_leak,
    _rewrite_failed_note,
    _rewrite_messages,
    _rewrite_verdict,
    _last_user_text,
    _no_text_reply,
    surface_for as _surface_for,
    _error_detail,
    OUT_OF_ROUNDS_INSTRUCTION,
    _is_office_turn,
    _round_budget,
    # v1.262.0 — the browser-agent seams, lock-step with chat_turn.
    BROWSER_AGENT_BLOCK,  # noqa: F401 — the template; rendered by browser_agent_block
    browser_agent_block,
    browsing_preferences_block,
    _BROWSER_STATUS_TOOL,
    _filter_browser_tools,
    _is_browser_agent_turn,
    _out_of_rounds_instruction,
    _thrash_stop_instruction,
    _reasoning_kw,
    _stays_in_chat,
    _persist_chat_usage,
    _usage_frame,
    _wants_final_answer,
    chat_tool_deadline,
    _apply_compaction,
    _plan_context,
    _fit_turn_transcript,
    _profile_section,
    _resolve_armed_tools,
    _resolve_connectors,  # noqa: F401 — re-exported; the lane reaches it via _gather_grounding (v1.311.0)
    _resolve_persona,
    _resolve_tool_workspace,
    _draft_from_calls,
    _draft_from_text,
    _sanitize_draft,
    _workspace_grounding_block,
    _saved_workflows_block,  # noqa: F401 — re-exported; the lane reaches it via _gather_grounding (v1.311.0)
    _gather_grounding,
    _load_project,
    _write_directive,
    STRICT_ASK_TOOLS,
    normalize_approval_mode,
    _validated_escalate_agent,
    run_chat_turn,
)
# v1.324.0: apps that talk back — the per-turn side channel + resources.
from ..mcp_turn import TurnInteractions, interaction_scope, read_turn_resources
from ..chat_refs import read_thread_refs, search_thread_refs

log = logging.getLogger(__name__)


def _mcp_resource_server(tc: Any) -> str:
    """Server name for ``mcp_read_resource`` / ``mcp_list_resources``, else ''."""
    if getattr(tc, "name", "") not in ("mcp_read_resource", "mcp_list_resources"):
        return ""
    args = getattr(tc, "arguments", None)
    if not isinstance(args, dict):
        return ""
    return str(args.get("server") or "").strip()


def _is_locked_mcp_resource_call(platform: Any, tc: Any) -> bool:
    """C15-A14: True when ``tc`` is ``mcp_read_resource`` / ``mcp_list_resources``
    targeting a locked MCP server in ``platform.config.mcp_servers``."""
    srv = _mcp_resource_server(tc)
    if not srv:
        return False
    servers = getattr(getattr(platform, "config", None), "mcp_servers", None) or ()
    return any(
        isinstance(r, dict)
        and str(r.get("name") or "").strip() == srv
        and bool(r.get("locked"))
        for r in servers
    )

#: Serializes the whole read-modify-write of a thread row in
#: ``PUT``/``DELETE /chat/threads/{id}``. Route handlers are re-entered per
#: request across the threadpool, so this has to be process-wide, not per-object.
#:
#: This route never had a lock — it rewrote the whole message array and, since
#: v1.142.0, ALSO rewrites that thread's search docs. Two autosaves for the same
#: thread landing together could interleave row write and index write and leave
#: the index describing a transcript the row no longer holds. Held around the
#: session, so the row and its docs are written under one owner.
#:
#: It is the SHARED conversation lock, not a private one: comm threads and round
#: tables write the same index, and three separate locks around three
#: transactions that all take ``SearchIndex``' internal lock deadlock against
#: SQLite's single writer. See ``core.db.CONVERSATION_WRITE_LOCK`` for the
#: measurement (66s and two lost writes) that collapsed them into one.
_THREAD_SAVE_LOCK = CONVERSATION_WRITE_LOCK

# --------------------------------------------------------------------------- #
# Archive a chat (v1.328.0)
# --------------------------------------------------------------------------- #
#: Saved-chat key (``core.turns.thread_key``) -> the stop handles of the NAMED
#: stream-lane turns running for it. The turn registry's per-chat state says
#: THAT a chat is running; this says WHICH handles a "Stop and archive" press
#: must stop. Held from the first frame to the last, beside the per-chat entry
#: (`_counted_for_thread`), so it never outlives the turn. A turn with no
#: ``turn_id`` (and the POST lane, which has no Stop at all) holds none: it
#: cannot be stopped from here, and the archive answer says so.
_THREAD_HANDLES: dict[str, list] = {}
_THREAD_HANDLES_LOCK = threading.Lock()
#: How long "Stop and archive" waits for the stopped turns to end before it
#: archives anyway and reports what is still finishing. Stop is cooperative
#: (a tool already executing finishes first), so this is a bound, not a promise.
ARCHIVE_STOP_GRACE_S = 3.0
_ARCHIVE_POLL_S = 0.05
#: The plain words for what a chat can be running (the 409 lists them).
RUNNING_REPLY = "a reply in progress"
RUNNING_QUESTION = "a question waiting for you"


def _hold_thread_handle(key: str, handle) -> None:
    if not key or handle is None:
        return
    with _THREAD_HANDLES_LOCK:
        _THREAD_HANDLES.setdefault(key, []).append(handle)


def _drop_thread_handle(key: str, handle) -> None:
    """Remove exactly ``handle`` (by identity) from ``key``'s list."""
    if not key or handle is None:
        return
    with _THREAD_HANDLES_LOCK:
        rows = [h for h in _THREAD_HANDLES.get(key, []) if h is not handle]
        if rows:
            _THREAD_HANDLES[key] = rows
        else:
            _THREAD_HANDLES.pop(key, None)


def _thread_handles(key: str) -> list:
    with _THREAD_HANDLES_LOCK:
        return list(_THREAD_HANDLES.get(key, []))


def _running_for(thread_id: str) -> list[str]:
    """What the chat is running right now, in plain words ([] = nothing).

    Read off the live turn registry's per-chat state (v1.327.0): a turn in
    flight is "a reply in progress"; a turn parked on the user (an approval
    card, an app's question) adds "a question waiting for you"."""
    state = TURNS.thread_states().get(thread_key(thread_id)) or {}
    out: list[str] = []
    if state.get("running"):
        out.append(RUNNING_REPLY)
    if state.get("waiting"):
        out.append(RUNNING_QUESTION)
    return out


def _words(items: list[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# --------------------------------------------------------------------------- #
# Delete / archive one conversation — shared by Chat and Build (v1.367.0)
# --------------------------------------------------------------------------- #


def _end_build_programs(thread_id: str) -> None:
    """Stop what an IJ harness session started (its ``process_start``
    programs and the windowless children its commands left running) —
    ``procs.end_session("build:<id>")``, the one door every run end already
    calls. BLOCKING (a tree kill): call it off the event loop. Never raises."""
    try:
        from ...harness.sessions import end_session_programs

        end_session_programs(thread_id)
    except Exception:  # noqa: BLE001 — a delete/archive always completes
        log.warning("could not stop the programs of build session %s", thread_id, exc_info=True)


#: v1.367.0: Remember and Turn into workflow are the CHAT page's doors. An IJ
#: harness session is never shown as a chat (`chat_surface_only`), so a link
#: either door writes ("/chat?thread=<id>") would open nothing; refuse it here.
BUILD_SESSION_NOT_A_CHAT = (
    "That is a coding session, not a chat, so it cannot be used here."
)


def _refuse_build_session(row: Any) -> None:
    from ...core.models import is_build_thread

    if is_build_thread(row):
        raise HTTPException(status_code=409, detail=BUILD_SESSION_NOT_A_CHAT)


def delete_thread(engine: Any, thread_id: str) -> bool:
    """Delete a conversation AND its history-search docs in one transaction;
    False = no such thread. An IJ harness session's programs are stopped too
    (v1.367.0), and so is a reply the chat is still writing (fourth plan
    G27, D5), as the user's own stop; a hand-off agent run is not. BLOCKING:
    a sync route runs it in the threadpool."""
    from ...core.db import search_index
    from ...core.models import ChatThreadRecord, is_build_thread
    from ...checks import record as _checks
    from ...documents import source_store as _marks
    from .. import chat_kept as _kept
    from ..chat_append import drop_older, ensure_older_table

    # v1.630.0: the notes it kept in place for a model server (held in memory
    # only, ``chat_notes``) go first, whether or not the chat was ever saved:
    # none of them outlives a delete.
    from .. import chat_notes as _notes

    _notes.forget(engine, thread_id)
    older_ok = ensure_older_table(engine)  # outside the transaction
    marks_ok = _marks.ensure_table(engine)  # outside the transaction
    checks_ok = _checks.ensure_table(engine)  # outside the transaction
    kept_ok = _kept.ensure_table(engine)  # outside the transaction
    with _THREAD_SAVE_LOCK, session_scope(engine) as db:
        r = db.get(ChatThreadRecord, thread_id)
        if r is None:
            return False
        build = is_build_thread(r)
        # 25-c review 12: a session that holds Local only work (the one
        # judgement, read in this transaction) leaves its mark first, so the
        # night tasks that name it, and the sessions they ran in, stay Local
        # only work. A mark that cannot be written deletes nothing.
        from ...harness import board as _board
        from ...harness import night as _night

        if _board.local_only_held(None, [thread_id], db=db)[0]:
            _night.keep_local_only(db, sessions=[thread_id])
        db.delete(r)
        # v1.499.3: its older messages go with it — "delete" means all of it.
        if older_ok:
            drop_older(db, thread_id)
        # v1.549.0 (30-a): and the record of where its figures were read
        # (not the kept ones), in this same transaction.
        if marks_ok:
            _marks.drop_thread(db, thread_id)
        # The intelligence plan, release 5: and the record of what Iron
        # Jarvis checked in it, in this same transaction.
        if checks_ok:
            _checks.drop_thread(db, thread_id)
        # Release 7: and what the chat kept between replies (its tool names:
        # nothing else is kept), in this same transaction.
        if kept_ok:
            _kept.drop_thread(db, thread_id)
        # Third plan CS7: and its turn records (each reply's text, thinking,
        # tool inputs and results), in this same transaction.
        _durable.drop_thread_records(db, thread_id)
        # Next leaps 19-a: and what a repeat took from it (a waiting skill
        # draft's record of its task and words), in this same transaction.
        from ...learning import repeats as _repeats

        # A delete must always complete: a candidate table that cannot be
        # read (its start-up step failed) never keeps the chat.
        try:
            with db.begin_nested():
                _repeats.drop_thread(db, thread_id)
        except Exception:  # noqa: BLE001
            log.warning("a deleted chat's repeat records could not be dropped", exc_info=True)
        # 19-b: and an offer to run its task by itself (its words with it),
        # guarded the same way.
        from ...scheduling import offers as _offers

        try:
            with db.begin_nested():
                _offers.drop_thread(db, thread_id)
        except Exception:  # noqa: BLE001
            log.warning("a deleted chat's offers could not be dropped", exc_info=True)
        try:
            index = search_index(engine)
            if index is not None:
                index.drop_thread(thread_id, db=db)
        except Exception:  # noqa: BLE001 — a delete must always complete
            log.warning("history-search drop failed for thread %s", thread_id,
                        exc_info=True)
        db.commit()
    # CS7: ...and in memory — a finished turn of it is unknown from now on (its
    # stream answers 404); a running one is marked (nothing of it is written
    # any more) and its record goes when it ends. Marked FIRST, so a turn the
    # stop below ends at once never writes its record back.
    running = _durable.forget_thread(engine, thread_id)
    # Fourth plan G27 (D5, C-DT-2): its running replies stop — the user's own
    # stop (nothing can show or use that reply any more): the turns held under
    # the chat's key, and its daemon-owned turns (a new chat's first turn is
    # linked to it only later). An agent run it handed off to is its own run
    # with its own Stop: not stopped here.
    _handles = _thread_handles(thread_key(thread_id))
    for h in _handles:
        h.stop(by=STOP_BY_YOU)
    for turn_id in running:
        TURNS.stop(turn_id, by=STOP_BY_YOU)
    # Release 8 of the intelligence plan: the long results kept for it go
    # with it. AFTER the stops (a reply still in a tool round must not save
    # one more behind the drop: a dropped owner is refused for a while), and
    # for every key it kept under: the chat, its coding session, and each
    # running turn of its own (a new chat's first reply keeps under its turn).
    from ...tools.kept_results import drop_owners as _drop_kept

    _turns = {str(t) for t in running} | {str(getattr(h, "turn_id", "") or "") for h in _handles}
    _drop_kept(engine, (f"chat:{thread_id}", f"build:{thread_id}", *(f"chat:{t}" for t in _turns if t)))
    if build:
        _end_build_programs(thread_id)
        # 26-a: its review comments and its pull request's watch go too.
        from ...harness.pr_comments import forget_session

        forget_session(engine, thread_id)
    return True


def set_thread_archived(engine: Any, thread_id: str, archive: bool) -> dict[str, Any] | None:
    """Stamp (or clear) ``archived_at``; None = no such thread. Nothing
    else on the row changes — not ``updated_at`` (archiving is not
    activity, and the list's order must not jump), not the transcript,
    not the search docs (an archived chat stays findable). An already
    archived chat keeps its first stamp.

    v1.367.0: archiving an IJ harness session stops the programs it started
    (a dev server must not outlive a session the user put away). BLOCKING:
    callers on the loop use ``asyncio.to_thread``."""
    from ...core.ids import utcnow as _now
    from ...core.models import ChatThreadRecord, is_build_thread

    with _THREAD_SAVE_LOCK, session_scope(engine) as db:
        r = db.get(ChatThreadRecord, thread_id)
        if r is None:
            return None
        if archive and r.archived_at is None:
            r.archived_at = _now()
        elif not archive:
            r.archived_at = None
        db.add(r)
        db.commit()
        db.refresh(r)
        out = {
            "id": r.id,
            "archived": r.archived_at is not None,
            "archived_at": r.archived_at.isoformat() if r.archived_at else None,
        }
        build = is_build_thread(r)
    if archive and build:
        _end_build_programs(thread_id)
    return out


def _thread_exists(engine: Any, thread_id: str) -> bool:
    from ...core.models import ChatThreadRecord

    with session_scope(engine) as db:
        return db.get(ChatThreadRecord, thread_id) is not None


async def archive_thread(engine: Any, thread_id: str, stop: bool, *, noun: str = "chat") -> Any:
    """THE archive rules (v1.328.0), shared by ``POST /chat/threads/{id}/
    archive`` and Build's session archive (v1.367.0). See the chat route's
    docstring: a conversation running something answers 409 (one sentence +
    ``running``) unless ``stop``, which stops its named turns first, waits up
    to ``ARCHIVE_STOP_GRACE_S``, archives, and names what is still finishing.
    ``noun`` is the word the 409 uses ("chat" / "session")."""
    if not await asyncio.to_thread(_thread_exists, engine, thread_id):
        raise HTTPException(status_code=404, detail="no such thread")
    running = _running_for(thread_id)
    stopped: list[str] = []
    still: list[str] = []
    if running and not stop:
        return JSONResponse(
            status_code=409,
            content={
                "detail": (
                    f"This {noun} is still working: {_words(running)}."
                    " Stop it and archive, or wait until it finishes."
                ),
                "running": running,
            },
        )
    if running:
        key = thread_key(thread_id)
        handles = _thread_handles(key)
        for h in handles:
            h.stop(by=STOP_BY_YOU)  # the user's own press: "Stop and archive"
        if handles:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.0, float(ARCHIVE_STOP_GRACE_S))
            while _running_for(thread_id) and loop.time() < deadline:
                await asyncio.sleep(_ARCHIVE_POLL_S)
        still = _running_for(thread_id)
        stopped = [w for w in running if w not in still]
    out = await asyncio.to_thread(set_thread_archived, engine, thread_id, True)
    if out is None:  # deleted while we stopped its turns
        raise HTTPException(status_code=404, detail="no such thread")
    out["stopped"] = stopped
    out["still_running"] = still
    if still:
        out["note"] = (
            f"Archived. This could not be stopped from here and will"
            f" finish on its own: {_words(still)}."
        )
    return out


def _sse(event: str, data: dict[str, Any]) -> str:
    """Serialize one Server-Sent Event frame (FX-01 wire format)."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


#: How much of an asking run's task the pending listing carries (v1.352.0,
#: G24): the bell's one "for: …" line, never the whole brief.
_ASK_TASK_CHARS = 120


def _ask_task_line(task: Any) -> str | None:
    """The first non-blank line of a run's task, whitespace folded, masked
    (``detections.redact.mask`` — the listing fans out to every page on a
    poll, and a task may quote a pasted key), cut to ``_ASK_TASK_CHARS`` with
    an ellipsis. ``None`` when there is no text. Never raises."""
    try:
        from ...detections.redact import mask

        for line in str(task or "").splitlines():
            text = " ".join(line.split())
            if not text:
                continue
            text = str(mask(text) or "")
            if len(text) > _ASK_TASK_CHARS:
                text = text[: _ASK_TASK_CHARS - 1].rstrip() + "…"
            return text or None
    except Exception:  # noqa: BLE001 — wording only, never a broken listing
        return None
    return None


#: Seconds of silence on a chat stream before the daemon sends a keepalive
#: comment (v1.246.0). The dashboard ends a turn it has heard NOTHING from for
#: a minute, so this must stay well under that.
_SSE_HEARTBEAT_S = 10.0

_SSE_KEEPALIVE = b": keepalive\n\n"

#: How long the /chat/stream mid-turn ask waits (v1.247.0). None = until the
#: user answers or declines, presses Stop, or the connection goes away — the
#: person asked is looking at this turn, and a question that expired into a
#: refusal while they read it was the old behaviour. A seam for tests only.
CHAT_ASK_TIMEOUT_S: float | None = None

#: How often a parked ask checks for Stop or a dropped connection.
_ASK_POLL_S = 1.0
#: Third plan G19 (SB2): the refusal a carded call gets when its card was
#: answered Allow AFTER the reply's Stop (inside one poll, or from another
#: window) — recorded through the registry's deny path with the card's
#: not-answered label (``chat_turn.CARD_TIMEOUT_LABEL``); the call never runs.
_STOPPED_BEFORE_RUN = "you stopped the reply before this call ran — it was not run"


class HeartbeatStreamingResponse(StreamingResponse):
    """A ``StreamingResponse`` that never goes quiet for long (v1.246.0).

    THE SILENT FAILURE THIS PREVENTS: a chat turn that looks hung. Keepalives
    used to be sent ONLY while an approval card waited; a cold local model
    thinking for 40 s, a tool running for two minutes, or the language
    rewrite sent nothing at all, so the browser could not tell "working" from
    "dead" — and neither could the user.

    The body iterator is advanced EXACTLY as Starlette advances it — in the
    response task, one ``send`` per chunk — so the turn's cancellation and
    ledger semantics are untouched. A sibling task only ADDS a ``: keepalive``
    comment (invisible to every SSE parser) after ``_SSE_HEARTBEAT_S`` of
    silence. The lock keeps the two senders from interleaving a frame.
    """

    async def stream_response(self, send) -> None:
        import time

        await send({
            "type": "http.response.start",
            "status": self.status_code,
            "headers": self.raw_headers,
        })
        lock = asyncio.Lock()
        last = time.monotonic()

        async def _beat() -> None:
            nonlocal last
            while True:
                interval = _SSE_HEARTBEAT_S
                await asyncio.sleep(max(0.01, interval - (time.monotonic() - last)))
                if time.monotonic() - last < interval:
                    continue
                async with lock:
                    try:
                        await send({
                            "type": "http.response.body",
                            "body": _SSE_KEEPALIVE,
                            "more_body": True,
                        })
                    except Exception:  # noqa: BLE001 — the main send will say
                        return
                    last = time.monotonic()

        beat = asyncio.create_task(_beat())
        try:
            async for chunk in self.body_iterator:
                if not isinstance(chunk, (bytes, memoryview)):
                    chunk = chunk.encode(self.charset)
                async with lock:
                    await send({
                        "type": "http.response.body",
                        "body": chunk,
                        "more_body": True,
                    })
                    last = time.monotonic()
        finally:
            beat.cancel()
            # v1.414.6: a cancel that lands during a `send` (not inside the
            # stream's own wait) leaves the stream suspended — its follower
            # stayed registered for as long as anything held the cancelled
            # request, so the reply still counted as watched and its card never
            # reached the bell or the phone. Close it here, always.
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                asyncio.ensure_future(_close_quietly(aclose))
        await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _close_quietly(aclose) -> None:
    """Close a response's stream; one already finished or running is fine."""
    try:
        await aclose()
    except Exception:  # noqa: BLE001
        pass


class ChatReplyStreamingResponse(HeartbeatStreamingResponse):
    """The heartbeat response, counted as a reply in progress (v1.249.0, R-02).

    The count wraps the RESPONSE, never the turn's generator: the body
    iterator is still advanced exactly as :class:`HeartbeatStreamingResponse`
    advances it, so the turn's cancellation and ledger semantics are
    untouched. Entered when the body starts, released in a ``finally``
    however the stream ends — finished, client gone, or cancelled.
    """

    async def stream_response(self, send) -> None:
        CHAT_INFLIGHT.enter()
        try:
            await super().stream_response(send)
        finally:
            CHAT_INFLIGHT.exit()


#: v1.336.0: the most messages a chat keeps waiting (the page's MAX_QUEUED).
MAX_THREAD_QUEUE = 3
#: v1.544.0: a waiting message can carry comments on changed code (twenty,
#: each with up to 4,000 characters of quoted code and 2,000 of words), so
#: three of them no longer fit in 200,000: the page ignores a refused save
#: and the messages were then lost on a reload.
#: (Measured WITHOUT turning every non-ASCII character into a six-character
#: escape: review — one waiting message of Chinese or Cyrillic comments was
#: 720,000 "characters" and was refused.)
MAX_THREAD_QUEUE_CHARS = 1_000_000


def _queued_of(row) -> list:
    try:
        items = json.loads(getattr(row, "queued_json", "") or "[]")
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict)][:MAX_THREAD_QUEUE] if isinstance(items, list) else []


def _turn_thread_lookup(d, turn_id: str):
    """v1.402.0 review (the autonomy metrics): a callable answering which
    saved chat ``turn_id`` was linked to — a NEW chat's first question goes
    out before its first save names the chat, and the page links the turn a
    moment later (``POST /chat/turns/{id}/thread``), so an ask of that turn
    learns its chat when it SETTLES. Reads the platform's turn logs only when
    they exist (never makes them); "" when it cannot tell."""
    turn = str(turn_id or "")

    def _lookup() -> str:
        logs = getattr(getattr(d, "platform", None), "turn_logs", None)
        if not turn or logs is None:
            return ""
        try:
            return str(logs.thread_for(turn) or "")
        except Exception:  # noqa: BLE001 — a metric never breaks a turn
            return ""

    return _lookup


#: v1.499.3: named turns being STARTED right now — ``(id(logs), turn_id)`` ->
#: a future set once the turn is in ``logs`` (or its start failed). Filled and
#: emptied on the loop only, with no await between the check and the claim
#: (see ``chat_stream_route``).
_STARTING_TURNS: dict[tuple[int, str], "asyncio.Future[None]"] = {}


def _turn_logs(d) -> "_durable.TurnLogs":
    """This platform's daemon-owned chat turns (v1.336.0), made on first use."""
    logs = getattr(d.platform, "turn_logs", None)
    if logs is None:
        logs = _durable.TurnLogs(d.platform.engine)
        d.platform.turn_logs = logs
    return logs


#: Readiness 12B (G05): the header a chat page names itself with on its stream
#: (``dashboard/lib/chatAway.VIEWER_HEADER``) — a header, so the stream's
#: address is unchanged for every other caller.
VIEWER_HEADER = "x-ij-viewer"


def _viewer_of(request: Any) -> str:
    """The following chat page's viewer id ("" when it named none). Never
    raises — a follower without one counts as looking, as before."""
    try:
        return str(request.headers.get(VIEWER_HEADER) or "").strip()[:80]
    except Exception:  # noqa: BLE001
        return ""


def _follow_response(frames) -> "HeartbeatStreamingResponse":
    """A window following a daemon-owned turn (v1.336.0). The heartbeat keeps
    the page's stall watchdog fed; the reply is counted by the turn's own
    task, not by this response, so it is a plain heartbeat response."""
    return HeartbeatStreamingResponse(
        frames,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _router_frames(router, *, refit=None, handed_key: str = "", **kwargs):
    """Yield streaming frames for one completion (FX-01).

    ``handed_key`` (20-c review 5): the turn's ``join.turn_key``, passed by the
    round's call: each message list handed to the model is recorded
    (``capability_search/handed``), what a lookup's words are checked against.

    ``refit`` (v1.335.0): when the provider refuses the request as too long
    for the model's window BEFORE any answer frame, ``refit(exc, messages,
    system)`` may return a shrunk ``(messages, system)`` and the completion
    is tried ONCE more with it (``chat_turn._overflow_refit``; the POST lane's
    twin is ``chat_turn._complete_refitting``). Once a word has been shown, a
    failure is never retried here.

    Prefers the router's native token stream (``ModelRouter.stream`` — added by
    the coordinator, same kwargs as ``complete``: provider/model/system/messages/
    tools/task_class), and degrades HONESTLY to a single-chunk stream over
    ``complete()`` when a router without ``stream`` is wired. Either path yields
    ``{"type":"text","text":<delta>}`` deltas then exactly one
    ``{"type":"final","response":LLMResponse,"provider":..,"model":..}`` carrying
    the aggregate — never fabricated output (a real-provider failure raises here,
    exactly as ``complete`` does, and the caller turns it into an ``error`` frame).
    """
    from ...capability_search.handed import HANDED
    from ..chat_turn import is_context_overflow

    attempt = kwargs
    for retry in (False, True):
        shown = False
        # 20-c review 5: every message list handed to the model, the shrunk
        # retry too (``capability_search/handed``). MIRROR NOTE (lock-step):
        # ``chat_turn._complete_refitting``.
        HANDED.note(handed_key, attempt.get("messages"))
        try:
            async with contextlib.aclosing(_router_frames_once(router, **attempt)) as frames:
                async for frame in frames:
                    if frame.get("type") in ("text", "thinking", "final"):
                        shown = True
                    yield frame
            return
        except Exception as exc:
            if retry or shown or refit is None or not is_context_overflow(exc):
                raise
            fitted = refit(exc, attempt.get("messages"), attempt.get("system") or "")
            if fitted is None:
                raise
            attempt = {**kwargs, "messages": fitted[0], "system": fitted[1]}


async def _router_frames_once(router, **kwargs):
    """One attempt of :func:`_router_frames` (the v1.335.0 retry wraps it)."""
    stream = getattr(router, "stream", None)
    if stream is not None:
        async for frame in stream(**kwargs):
            yield frame
        return
    route = await router.complete(**kwargs)
    # v1.323.0: the response's reasoning (display-only) as ONE thinking chunk,
    # exactly as the adapters' single-chunk default stream does.
    _thought = getattr(route.response, "thinking", "") or ""
    if isinstance(_thought, str) and _thought:
        yield {"type": "thinking", "text": _thought}
    if route.response.text:
        yield {"type": "text", "text": route.response.text}
    yield {
        "type": "final",
        "response": route.response,
        "provider": route.provider,
        "model": route.model,
        # Route disclosure (v1.165.0) survives the degraded single-chunk
        # path too — same fields ModelRouter.stream's final frame carries.
        # getattr-guarded: a stream-less fake router may return bare results.
        "requested": getattr(route, "requested", ""),
        "reason": getattr(route, "reason", ""),
        "from": getattr(route, "from_provider", ""),
        "why": getattr(route, "why", ""),
    }


async def _bounded_frames(router, *, timeout_s: "float | None", **kwargs):
    """:func:`_router_frames` for ONE extra completion of the stream lane —
    the final-answer nudge and the language rewrite (v1.311.0) — bounded AS A
    WHOLE by ``timeout_s`` (None = no bound, as the rewrite always had).

    THE BOUND LIVES INSIDE ONE PUMP TASK that drives the model's stream from
    start to finish, never across this generator's yields. An
    ``asyncio.timeout`` held across a yield would fire on whatever the
    CONSUMER happens to be awaiting at that moment (the response's socket
    send), and an adapter bound to the task it began in (a timeout or cancel
    scope held across a yield) must keep that task — the same reason
    :func:`_frames_until_stop` pumps. A cut CANCELS the model's work (its
    HTTP stream closes, a CLI's process tree dies) and surfaces here as an
    ordinary ``TimeoutError`` once that cleanup has run, so the caller's
    honest fallback takes over exactly as it did when the nudge was one
    ``complete()`` under ``asyncio.timeout``.
    """
    queue: asyncio.Queue = asyncio.Queue(maxsize=32)
    end = object()

    async def _pump() -> None:
        try:
            async with asyncio.timeout(timeout_s):
                async with contextlib.aclosing(_router_frames(router, **kwargs)) as frames:
                    async for frame in frames:
                        await queue.put((frame, None))
        except Exception as exc:  # noqa: BLE001 — re-raised in the consumer, below
            await queue.put((end, exc))
        else:
            await queue.put((end, None))

    pump = asyncio.ensure_future(_pump())
    got = None
    try:
        while True:
            try:
                frame, exc = queue.get_nowait()
            except asyncio.QueueEmpty:
                got = asyncio.ensure_future(queue.get())
                await asyncio.wait({got, pump}, return_when=asyncio.FIRST_COMPLETED)
                if not got.done():
                    # The pump ended first: normally its end marker is on the
                    # queue and `got` resolves next tick; a pump that died on a
                    # BaseException put nothing there — say so, never park.
                    if pump.cancelled() or pump.exception() is not None:
                        cause = None if pump.cancelled() else pump.exception()
                        raise RuntimeError(
                            "the model's stream ended without a result"
                        ) from cause
                    await got
                frame, exc = got.result()
                got = None
            if frame is end:
                if exc is not None:
                    raise exc
                return
            yield frame
    finally:
        for task in (got, pump):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.wait({pump})
        if not pump.cancelled():
            pump.exception()  # retrieved: an error on the way out is not news


#: What a preparation stage returns when Stop won its race (v1.312.0) — see
#: ``chat_stream._prep_step``. Never a value any stage could return.
_PREP_STOPPED = object()

#: The frame :func:`_frames_until_stop` yields when Stop wins the race. It is
#: never sent to anyone: the lane's per-frame stop check reads the handle's
#: flag and ends the turn before any frame kind is looked at.
_STOP_FRAME_TYPE = "stopped"


async def _frames_until_stop(frames, handle):
    """``frames``, until the turn ``handle`` names is stopped (v1.287.0).

    THE SILENT FAILURE THIS PREVENTS: the side panel's Stop (and closing the
    panel, and ``POST /chat/turns/{id}/stop``) doing nothing until the model
    sent its first word. The lane read the stop flag once per FRAME, and
    while the model had not produced one — a subscription CLI that answers in
    one chunk after the whole reply, a local model loading into memory — no
    frame came, nothing read the flag, and the turn ran on, billing, while
    the panel said it had stopped. The chat page never showed it only because
    it also drops the connection, which Starlette turns into a cancel; a
    panel turn owns no connection to drop.

    So every frame is RACED against :meth:`TurnHandle.wait_stopped`. When
    Stop wins, the model's work is cancelled — the CancelledError reaches the
    provider's await, which closes its HTTP stream or kills the CLI's process
    tree (chat-01) — ``frames`` is closed, and one frame of type
    :data:`_STOP_FRAME_TYPE` is yielded so the lane's ordinary stop check
    ends the turn through its ONE ``_persist_once`` writer.

    ONE TASK OWNS THE MODEL'S STREAM. ``frames`` is driven start to finish by
    a single pump task, not a fresh task per frame, so nothing in the router
    or an adapter that is bound to the task it began in (a timeout or a
    cancel scope held across a yield) is ever resumed in another. The queue
    holds one frame: the pump reads at most that far ahead.

    ``handle`` None (a turn with no ``turn_id``): nothing can address the
    turn, so there is nothing to race, and ``frames`` is iterated in THIS
    task exactly as before — only now closed promptly when the lane leaves.

    The caller must close this generator (``contextlib.aclosing``): its
    ``finally`` is what cancels the pump when the lane returns mid-stream.
    """
    if handle is None:
        async with contextlib.aclosing(frames):
            async for frame in frames:
                yield frame
        return
    queue: asyncio.Queue = asyncio.Queue(maxsize=32)
    end = object()

    async def _pump() -> None:
        try:
            async with contextlib.aclosing(frames):
                async for frame in frames:
                    await queue.put((frame, None))
        except Exception as exc:  # noqa: BLE001 — re-raised in the lane, below
            await queue.put((end, exc))
        else:
            await queue.put((end, None))

    pump = asyncio.ensure_future(_pump())
    stopped = asyncio.ensure_future(handle.wait_stopped())
    got = None
    try:
        while True:
            # Always check Stop BEFORE queue.get_nowait() so Stop preempts
            # buffered frames immediately with zero extra token emissions.
            if getattr(handle, "stopped", False) or stopped.done():
                yield {"type": _STOP_FRAME_TYPE}
                return
            try:
                frame, exc = queue.get_nowait()
            except asyncio.QueueEmpty:
                got = asyncio.ensure_future(queue.get())
                await asyncio.wait({got, stopped, pump}, return_when=asyncio.FIRST_COMPLETED)
                if not got.done():
                    if stopped.done():
                        # Stop, while the model is still working. The `finally`
                        # below cancels that work before the lane ends the turn.
                        yield {"type": _STOP_FRAME_TYPE}
                        return
                    # The pump ended first. Normally its end marker is already on
                    # the queue and `got` resolves on the next tick; but a pump
                    # that died on a BaseException (a stray CancelledError from an
                    # adapter) put nothing there, and waiting on `got` would park
                    # the turn forever. Say so instead.
                    if pump.cancelled() or pump.exception() is not None:
                        cause = None if pump.cancelled() else pump.exception()
                        raise RuntimeError(
                            "the model's stream ended without a result"
                        ) from cause
                    await got
                frame, exc = got.result()
                got = None
            if frame is end:
                if exc is not None:
                    raise exc
                return
            yield frame
    finally:
        for task in (got, stopped, pump):
            if task is not None and not task.done():
                task.cancel()
        # Wait for the pump to unwind, so the provider's own cleanup (closing
        # its stream, killing a CLI) has run before the turn is over.
        await asyncio.wait({pump})
        if not pump.cancelled():
            pump.exception()  # retrieved: an error on the way out is not news


def _share_transcript(title: str, persona: str, updated_at, msgs: list) -> str:
    """The VERBATIM thread as shareable markdown. Deterministic — no model in
    the loop — so what the user shares is exactly what was said. Message
    extras (attachments, tools used, interruption) ride along as footnotes;
    dropping them would misrepresent how a reply was produced."""
    meta = ["Shared from Iron Jarvis"]
    if persona:
        meta.append(f"persona: {persona}")
    if updated_at is not None:
        try:
            meta.append(updated_at.strftime("%Y-%m-%d %H:%M UTC"))
        except Exception:  # noqa: BLE001 — a str timestamp still shares fine
            meta.append(str(updated_at))
    lines = [f"# {title}", "", "_" + " · ".join(meta) + "_", "", "---"]
    for m in msgs:
        if not isinstance(m, dict):
            continue
        who = "You" if m.get("role") == "user" else "Iron Jarvis"
        lines += ["", f"### {who}", ""]
        text = str(m.get("content") or "")
        from ...documents.sources import has_figure_link, without_figure_links

        if m.get("role") == "assistant" and has_figure_link(text):
            # v1.549.0 (idea 30-a): a shared chat carries a figure's words; its
            # link to where it was read opens nothing outside the app.
            # v1.710.0 (30-b): a cell's link (``#excel/``) neither.
            text = without_figure_links(text)
        lines.append(text.strip() or "_(empty message)_")
        extras = []
        names = m.get("attachmentNames") or []
        if names:
            extras.append("Attached: " + ", ".join(str(n) for n in names))
        tools = m.get("toolsUsed") or []
        if tools:
            extras.append("Tools used: " + ", ".join(str(t) for t in tools))
        if m.get("interrupted"):
            extras.append("reply was interrupted mid-stream")
        if extras:
            lines += ["", "_" + " · ".join(extras) + "_"]
    return "\n".join(lines) + "\n"


#: Compact-mode input budget (chars). Beyond it the transcript is clipped
#: head+tail with an EXPLICIT omission marker — the model must never receive
#: a silently truncated conversation and present its digest as complete.
_SHARE_COMPACT_INPUT = 24_000

#: Distill-mode input budget (chars) for committing a thread to memory —
#: clipped head+tail with an EXPLICIT omission marker (same contract as share
#: compact: the model must never present a silent clip as the whole thread).
#: Both budgets now live in ``memory.commit`` with the ladder that spends them
#: (v1.185.0); these names are kept as ALIASES because ``crystallize`` below
#: reuses the input budget and because a re-declared copy is exactly how the
#: two remember surfaces drifted apart in the first place.
_REMEMBER_INPUT = _commit.REMEMBER_INPUT
#: Verbatim-excerpt budget when a thread is committed without a model.
_REMEMBER_VERBATIM = _commit.REMEMBER_VERBATIM

#: Distill instruction for a two-party CHAT. A parameter of the shared ladder
#: rather than a constant inside it, because the panel's prompt must attribute
#: every claim to the agent that made it and must never resolve a disagreement
#: the panel left open — instructions that are meaningless here, where there is
#: one user and one assistant and nobody to attribute anything to.
CHAT_DISTILL_SYSTEM = (
    "You distill chat conversations into durable memory notes."
    " Extract ONLY what is worth remembering long-term: decisions"
    " made, facts established, user preferences, project details,"
    " exact names/numbers/dates as written, and open action items"
    " — as compact markdown bullets under short headings. Skip"
    " pleasantries and transient back-and-forth. NEVER invent"
    " content that is not in the transcript; if the transcript"
    " notes an omitted middle, say the note covers the shared"
    " parts. No preamble, no sign-off."
)


#: Generated-document paths remembered per thread (the preview chips).
_MAX_THREAD_DOCS = 30

# -- derived documents (threads from BEFORE v1.91.0 recorded none) ----------- #
_DOC_SUFFIX = r"(?:docx|xlsx|xlsm|pptx|pdf|csv|md|html|txt)"
#: Absolute local Windows/POSIX paths ending in a document suffix (no spaces —
#: the wrapped patterns below catch spaced paths exactly as written; UNC paths
#: are excluded by C11-B10 so viewing a thread never triggers outbound SMB).
_ABS_DOC_RX = _re.compile(
    rf"(?:[A-Za-z]:\\|(?<![\w/.])/(?=[^\s/]+/))[^\s\"'`|<>*?]+?\.{_DOC_SUFFIX}\b", _re.IGNORECASE
)
#: Filenames as replies actually format them: `wrapped in backticks`,
#: **bolded**, or a bare token without spaces.
_TICK_DOC_RX = _re.compile(rf"`([^`\n]+?\.{_DOC_SUFFIX})`", _re.IGNORECASE)
_BOLD_DOC_RX = _re.compile(rf"\*\*([^*\n]+?\.{_DOC_SUFFIX})\*\*", _re.IGNORECASE)
_NAME_DOC_RX = _re.compile(rf"[\w][\w()\-.]{{0,80}}\.{_DOC_SUFFIX}\b", _re.IGNORECASE)
#: Folder mentions ("at `C:\Users\VR\`") a bare filename can be joined to.
_FOLDER_RX = _re.compile(r"(?:[A-Za-z]:\\|(?<![\w/.])/(?=[^\s/]+/))[^\s\"'`|<>*?]*[\\/]")


def _derive_thread_documents(msgs: list, setup: dict) -> list[str]:
    """Best-effort document recovery for threads saved BEFORE v1.91.0 (whose
    setup never recorded generated files): document-writing turns name their
    files in the reply, so mine the transcript for paths/filenames, join bare
    names to mentioned folders (+ the thread's workspace), and keep ONLY
    files that exist and pass fs policy — a derived chip is always real."""
    from ...core.fs_policy import fs_read_ok, is_protected_path
    from ...tools.base import _network_spelling

    out: list[str] = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        if not (_DOC_WRITING_TOOLS & set(m.get("toolsUsed") or [])):
            continue
        content = str(m.get("content") or "")
        folders = [f for f in _FOLDER_RX.findall(content) if not _network_spelling(f)]
        ws = str(setup.get("workspace_dir") or "").strip()
        if ws and not _network_spelling(ws):
            folders.append(ws if ws.endswith(("\\", "/")) else ws + os.sep)
        candidates: list[str] = list(_ABS_DOC_RX.findall(content))
        for name in (
            _TICK_DOC_RX.findall(content)
            + _BOLD_DOC_RX.findall(content)
            + _NAME_DOC_RX.findall(content)
        ):
            if _network_spelling(name):
                continue
            try:
                if Path(name).is_absolute():
                    candidates.append(name)
                    continue
            except (OSError, ValueError):
                continue
            for folder in folders:
                candidates.append(folder + name)
        for cand in candidates:
            if _network_spelling(cand):
                continue
            try:
                p = Path(cand)
                if not p.is_absolute():
                    continue
                # C11-B10: enforce fs_read_ok and is_protected_path strictly
                # BEFORE calling p.is_file() so disallowed/UNC paths never stat.
                ok, _reason = fs_read_ok(str(p))
                if not ok or is_protected_path(str(p)):
                    continue
                if not p.is_file():
                    continue
                s = str(p)
                if s not in out:
                    out.append(s)
            except (OSError, ValueError):
                continue
    return out[-_MAX_THREAD_DOCS:]


def _clean_setup(raw: Any) -> str:
    """Validate + compact a thread ``setup`` payload into its stored JSON.

    Keeps ONLY the known keys ({tools, connectors, documents, skill,
    workspace_dir, provider, model, approval_mode, reasoning,
    granted_tools, local_only}), correctly typed (the lists: strings, capped at their
    live-turn maxima — except granted_tools, which is uncapped; the rest:
    strings); unknown keys and
    mistyped values are dropped rather than erroring. Returns "" when nothing
    valid remains, so ``has_setup`` stays an honest flag. ``documents`` are
    the conversation's generated files — persisted so their previews survive
    leaving the page and daemon restarts until deliberately dismissed.
    """
    if not isinstance(raw, dict):
        return ""
    out: dict[str, Any] = {}
    tools = raw.get("tools")
    if isinstance(tools, list):
        names = [t.strip() for t in tools if isinstance(t, str) and t.strip()]
        if names:
            out["tools"] = names[:_MAX_ARMED_TOOLS]
    connectors = raw.get("connectors")
    if isinstance(connectors, list):
        ids = [c.strip() for c in connectors if isinstance(c, str) and c.strip()]
        if ids:
            out["connectors"] = ids[:_MAX_CONNECTORS]
    documents = raw.get("documents")
    if isinstance(documents, list):
        docs = [d.strip() for d in documents if isinstance(d, str) and d.strip()]
        if docs:
            out["documents"] = docs[-_MAX_THREAD_DOCS:]  # newest survive the cap
    for key in ("skill", "workspace_dir", "provider", "model"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    # The approval POSTURE persists with the thread (v1.188.0) — vocabulary-
    # checked, and the DEFAULT is stored as nothing at all: a stray string
    # here would otherwise reload as a posture the user never picked.
    mode = raw.get("approval_mode")
    if isinstance(mode, str):
        mode = normalize_approval_mode(mode)
        if mode != "approve_for_me":
            out["approval_mode"] = mode
    # The REASONING LEVEL persists with the thread too (v1.279.0). The page
    # has sent it and read it back since v1.263.0, but this whitelist never
    # stored it, so the level silently reset to the model's default on every
    # reopen. Vocabulary-checked against the one table; "" (the default) is
    # stored as nothing, like the posture above.
    level = raw.get("reasoning")
    if isinstance(level, str):
        level = normalize_level(level)
        if level:
            out["reasoning"] = level
    # The conversation's GRANTS persist with the thread (v1.312.0). The page
    # records "Allow for this conversation" here and sends it back as
    # `ChatBody.granted_tools` on every turn; without this branch the
    # whitelist dropped it (the v1.279.0 "reasoning" bug class) and the card
    # asked again after a reopen. NOT capped at _MAX_ARMED_TOOLS: a grant is
    # not an arming — the page records grants past the arming cap on purpose,
    # and the server honours one only for a tool the turn armed some other
    # way (`chat_turn._conversation_grants`). De-duplicated, order kept.
    granted = raw.get("granted_tools")
    if isinstance(granted, list):
        kept: list[str] = []
        for g in granted:
            if isinstance(g, str) and g.strip() and g.strip() not in kept:
                kept.append(g.strip())
        if kept:
            out["granted_tools"] = kept
    # LOCAL ONLY persists with the thread (v1.332.0) — the v1.279.0 bug class
    # again, closed before it ships: a whitelist that dropped it would switch
    # the chat back to cloud-capable on the next reopen. Stored ONLY as True
    # (a real JSON true); absent = off, so the user turns it off by leaving it
    # out, exactly like the posture's default above.
    if raw.get("local_only") is True:
        out["local_only"] = True
    # v1.428.0: a chat that READ an app kept on the user's own models
    # (Microsoft 365) stays Local only — its replies may quote the mail. The
    # holds are written by the daemon (egress.hold_local_only), kept by every
    # write here, and turn the switch back on whatever the page sent.
    from ...providers.egress import HOLDS_KEY, clean_holds

    holds = clean_holds(raw.get(HOLDS_KEY))
    if holds:
        out[HOLDS_KEY] = holds
        out["local_only"] = True
    # IJ HARNESS SESSIONS (v1.367.0, Phase 4) — the same whitelist, so a
    # Build session's setup survives every write: its MODE ("plan" stored;
    # "act", the default, stored as nothing) and the PLAN the user approved
    # through exit_plan_mode ({text, steps, approved_at}, bounded).
    if raw.get("mode") == "plan":
        out["mode"] = "plan"
    plan = _clean_plan(raw.get("plan"))
    if plan:
        out["plan"] = plan
    # IJ HARNESS ACCOUNTS (v1.368.0, Phase 5) — a Build session's ONE account
    # (an Iron-Proxy id + its name for the header when Iron-Proxy is off), the
    # last limit it hit (the card survives a reload) and a "Resume when ready"
    # wait (DURABLE: the daemon's wait loop reads it after a restart). Only
    # the daemon's /build routes write them; each is whitelisted key by key.
    out.update(_clean_account_setup(raw))
    # IJ HARNESS COMPACT (v1.374.0, part 2 Phase 3) — the summary standing in
    # for a Build session's older turns, by its own whitelist (only the
    # daemon's Compact writes it; a rewind past its coverage removes it).
    from ...harness.compact import clean_record as _clean_compaction

    compaction = _clean_compaction(raw.get("compaction"))
    if compaction:
        out["compaction"] = compaction
    # IJ HARNESS BRANCHES (v1.375.0, part 2 Phase 4) — a Build session's own
    # git branch and worktree (repository, the folder the user picked, the
    # branch, its base and base commit, then what happened: pushed, the pull
    # request, merged, removed), by its own whitelist. ONLY the /build routes
    # write it (create, and the git actions); a session PATCH has no field
    # for it and a chat PUT refuses a session.
    from ...harness.branches import clean_git_record as _clean_git

    git_facts = _clean_git(raw.get("git"))
    if git_facts:
        out["git"] = git_facts
    # IJ HARNESS PHASE 6 (v1.377.0) — the address the session's Browser pane
    # showed with its last message (a page on this PC or the user's network
    # only, ``harness/preview.local_address``), so a CONTINUATION the daemon
    # starts with nobody watching ("Resume when ready", "Continue on another
    # account") still knows the dev server; and where a session BRANCHED from
    # (the session and message it was started from). Only /build writes them.
    from ...harness.preview import local_address as _local_address

    preview = raw.get("preview_url")
    if isinstance(preview, str) and _local_address(preview):
        out["preview_url"] = _local_address(preview)
    branched = _clean_branched_from(raw.get("branched_from"))
    if branched:
        out["branched_from"] = branched
    # IJ HARNESS (v1.379.0): a Build session started with NO folder — it works
    # in its own folder under the chat files folder, made with its first turn
    # (``harness/sessions.set_work_folder``). Stored ONLY as a real true.
    if raw.get("no_folder") is True:
        out["no_folder"] = True
    # Idea 39 (39-b): the chat a coding session was started from ("Start a
    # coding session here"); one id, written by ``POST /build/sessions``.
    started_from = raw.get("chat_thread_id")
    if isinstance(started_from, str) and started_from.strip():
        out["chat_thread_id"] = started_from.strip()[:200]
    # IJ HARNESS (v1.381.0): the project's or plugin's Claude Code commands
    # whose shell lines this Build session ran — a later turn's command that
    # runs one of those lines asks first in every posture
    # (``harness/command_shell``). By its own whitelist; ONLY
    # ``routes/build.start_build_turn`` writes it (and Branch from here
    # copies it) — a session PATCH has no field for it, a chat PUT refuses a
    # session, and nothing reads it from a chat thread.
    from ...harness.command_shell import SETUP_KEY as _CMD_SHELL_KEY
    from ...harness.command_shell import clean_record as _clean_command_shell

    command_shell = _clean_command_shell(raw.get(_CMD_SHELL_KEY))
    if command_shell:
        out[_CMD_SHELL_KEY] = command_shell
    # v1.392.0 (the long-jobs plan's Phase 3, decision 8): a Build session's
    # OPTIONAL cap on a reply's time ({minutes}) and/or list-price cost
    # ({usd}), set in its ⋯ menu (PATCH /build/sessions/{id}) — by its own
    # whitelist (``harness/reply_cap.clean``). Absent = no cap, the default.
    from ...harness.reply_cap import SETUP_KEY as _CAP_KEY
    from ...harness.reply_cap import clean as _clean_cap

    cap = _clean_cap(raw.get(_CAP_KEY))
    if cap:
        out[_CAP_KEY] = cap
    # v1.403.0 (the coding-session team, ``harness/team``): a Build session's
    # TEAM — {workers: [1..2 member names], reviewer: name | ""} — by its own
    # whitelist. Only the /build routes write it (validated there: every name
    # a member holding its role); Branch from here copies it, Rewind keeps it.
    # Absent = a solo session, exactly as before. Nothing reads it from a
    # chat thread (a chat PUT refuses a Build session).
    from ...harness.team import SETUP_KEY as _TEAM_KEY
    from ...harness.team import clean_record as _clean_team

    team = _clean_team(raw.get(_TEAM_KEY))
    if team:
        out[_TEAM_KEY] = team
    # 29-a (R3.9): a night session that runs its commands in a SEALED ROOM —
    # {image, deps, at}, by its own whitelist (``sandbox/room.clean_spec``).
    # Only the night's start writes it; a session PATCH has no field for it,
    # a chat PUT refuses a session, and once there every later write keeps it
    # (a sealed session never quietly stops being sealed).
    from ...sandbox.room import SETUP_KEY as _ROOM_KEY
    from ...sandbox.room import clean_spec as _clean_room

    sealed = _clean_room(raw.get(_ROOM_KEY))
    if sealed:
        out[_ROOM_KEY] = sealed
    # 29-b: the session's own "Sealed room" switch (True only) and what holds
    # it sealed (the night) — only ``harness/sealed_session`` and the night's
    # start write them; a session PATCH has no field for either.
    from ...sandbox.room import HOLDS_KEY as _ROOM_HOLDS
    from ...sandbox.room import SWITCH_KEY as _ROOM_SWITCH
    from ...sandbox.room import clean_holds as _clean_room_holds

    # 29-f (R5.23): a night session whose commands run FENCED on Windows —
    # {tmp, copy, at}, by its own whitelist (``sandbox/fence.clean_spec``).
    # Only the night's start writes it, after the folder's own check passed
    # fenced; every later write keeps it, like the room's.
    from ...sandbox.fence import SETUP_KEY as _FENCE_KEY
    from ...sandbox.fence import clean_spec as _clean_fence

    fenced = _clean_fence(raw.get(_FENCE_KEY))
    if fenced:
        out[_FENCE_KEY] = fenced
    if raw.get(_ROOM_SWITCH) is True:
        out[_ROOM_SWITCH] = True
    room_holds = _clean_room_holds(raw.get(_ROOM_HOLDS))
    if room_holds:
        out[_ROOM_HOLDS] = room_holds
    # Next leaps 23-c: a council's HOST — the hidden Chat › Code session a
    # Build › Code session's council runs on ({kind, of}); only
    # ``harness/council_hosts.host_for`` writes it, and every later write
    # keeps it (a host never turns into a listed session).
    from ...harness.council_hosts import HOST_KEY as _HOST_KEY
    from ...harness.council_hosts import clean_host as _clean_host

    council_host = _clean_host(raw.get(_HOST_KEY))
    if council_host:
        out[_HOST_KEY] = council_host
    return json.dumps(out, separators=(",", ":")) if out else ""


#: The keys of a Build session's ``branched_from`` (v1.377.0).
_BRANCHED_KEYS = ("thread_id", "title", "turn_id", "at", "branch")


def _clean_branched_from(raw: Any) -> "dict[str, Any] | None":
    """``setup.branched_from`` as stored: the session and message a Build
    session was branched from — strings only, bounded; None unless it names
    the session it came from."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in _BRANCHED_KEYS:
        v = raw.get(key)
        if isinstance(v, str) and v.strip():
            out[key] = " ".join(v.split())[:200]
    # v1.377.0 review: where the branched session's CODE started — a commit
    # of the original session's branch, or where that session started — and
    # whether work not committed was left behind (said on screen).
    code = raw.get("code")
    if isinstance(code, dict):
        short = code.get("short")
        clean: dict[str, Any] = {}
        if isinstance(short, str) and _re.fullmatch(r"[0-9a-fA-F]{4,40}", short.strip()):
            clean["short"] = short.strip()[:12]
            subject = code.get("subject")
            clean["subject"] = " ".join(subject.split())[:200] if isinstance(subject, str) else ""
            clean["from"] = "start" if code.get("from") == "start" else "branch"
            branch = code.get("branch")
            clean["branch"] = " ".join(branch.split())[:200] if isinstance(branch, str) else ""
            clean["uncommitted"] = code.get("uncommitted") is True
            out["code"] = clean
    return out if out.get("thread_id") else None


#: The keys of a Build session's limit record / resume wait (v1.368.0).
_ACCOUNT_LIMIT_KEYS = ("account", "account_name", "provider", "vendor", "kind",
                       "resets_at", "at", "turn_id",
                       # v1.529.0 (owner decision 7): why the card's "Resume
                       # when ready" wait ENDED without carrying the reply on
                       # (``routes/build._wait_refused``) — kept, so a restart
                       # still says it.
                       "wait_ended")
_ACCOUNT_WAIT_KEYS = ("account", "account_name", "resets_at", "armed_at", "next_check_at",
                      # v1.393.0 (the long-jobs plan's Phase 4): the group the
                      # account was in when the wait was armed (for words —
                      # the move itself reads the live groups).
                      "group",
                      # v1.529.0 (owner decision 7): when this wait's carry-on
                      # was FIRST refused for a passing reason — its day is
                      # counted from here, across a restart.
                      "refused_at")
#: v1.529.0: a kept key longer than the others' 200 characters (the card's
#: sentence; the dashboard reads at most 600 of it).
_ACCOUNT_KEY_CAPS = {"wait_ended": 600}
#: v1.393.0: the wait's flags — ``auto`` (armed by itself, no press) and
#: ``told`` (the wait loop said the limit on the bell itself).
_ACCOUNT_WAIT_FLAGS = ("auto", "told")
#: v1.393.0: moves within a group since the last turn an account served.
_ACCOUNT_MOVES_MAX = 99


def _clean_account_setup(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    acct = raw.get("account")
    if isinstance(acct, str) and acct.strip() and len(acct.strip()) <= 200:
        out["account"] = acct.strip()
        name = raw.get("account_name")
        if isinstance(name, str) and name.strip():
            out["account_name"] = " ".join(name.split())[:120]
        # Next leaps 46-b: the account is the vendor's Default nobody picked
        # (``routes/build._with_initial_account``); one value only.
        if raw.get("account_by") == "default":
            out["account_by"] = "default"
    for key, keys in (("account_limit", _ACCOUNT_LIMIT_KEYS), ("account_wait", _ACCOUNT_WAIT_KEYS)):
        value = raw.get(key)
        if not isinstance(value, dict) or not isinstance(value.get("account"), str) \
                or not value["account"].strip():
            continue
        kept: dict[str, Any] = {}
        for k in keys:
            v = value.get(k)
            if isinstance(v, str) and v.strip():
                cap = _ACCOUNT_KEY_CAPS.get(k)
                kept[k] = " ".join(v.split())[:cap] if cap else v.strip()[:200]
        if key == "account_limit" and isinstance(value.get("resumable"), bool):
            kept["resumable"] = value["resumable"]
        if key == "account_wait":
            for k in _ACCOUNT_WAIT_FLAGS:
                if value.get(k) is True:
                    kept[k] = True
        out[key] = kept
    moves = raw.get("account_moves")
    if isinstance(moves, int) and not isinstance(moves, bool) and 0 < moves <= _ACCOUNT_MOVES_MAX:
        out["account_moves"] = moves
    return out


def _clean_plan(raw: Any) -> dict[str, Any] | None:
    """A session's kept plan: ``{text, steps: [{step, status}], approved_at}``
    — text ≤ 20,000 chars, ≤ 50 steps of ≤ 500 chars, a status from the plan
    tool's vocabulary. None when nothing valid remains."""
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    text = str(text)[:20_000] if isinstance(text, str) else ""
    steps: list[dict[str, str]] = []
    for item in raw.get("steps") or []:
        if not isinstance(item, dict) or not isinstance(item.get("step"), str):
            continue
        step = " ".join(item["step"].split())[:500]
        status = item.get("status")
        if not step:
            continue
        steps.append({
            "step": step,
            "status": status if status in ("pending", "in_progress", "completed") else "pending",
        })
        if len(steps) >= 50:
            break
    if not text.strip() and not steps:
        return None
    out: dict[str, Any] = {"text": text, "steps": steps}
    approved = raw.get("approved_at")
    if isinstance(approved, str) and approved.strip():
        out["approved_at"] = approved.strip()[:40]
    return out


def _local_one_shot_pick(
    platform, provider: str, model: str, setup_json: str
) -> "tuple[str, str] | None":
    """The model a LOCAL-ONLY chat's one-shot (share's digest, remember's
    distillation, crystallize) runs on (v1.332.0): the request's own pick if
    it stays on this network, else the chat's saved pick if that does, else
    the first rung of the local ladder that does. ``None`` = nothing on this
    network can do it. Never raises."""
    mgr = getattr(platform, "providers", None)
    cfg = getattr(platform, "config", None)

    def _ok(p: str, m: str = "") -> bool:
        return bool(p) and p != "mock" and _egress.stays_on_this_network(p, mgr, cfg, m)

    if _ok((provider or "").strip(), (model or "").strip()):
        return provider.strip(), (model or "").strip()
    try:
        setup = json.loads(setup_json or "{}")
    except Exception:  # noqa: BLE001
        setup = {}
    if isinstance(setup, dict):
        sp = str(setup.get("provider") or "").strip()
        if _ok(sp, str(setup.get("model") or "").strip()):
            return sp, str(setup.get("model") or "").strip()
    try:
        from ...providers.local import local_ladder

        for rung in local_ladder(mgr, cfg):
            rp = str(rung.get("provider") or "")
            if _ok(rp, str(rung.get("model") or "")):
                return rp, str(rung.get("model") or "")
    except Exception:  # noqa: BLE001 — no ladder = nothing local to pick
        pass
    return None


def _model_unusable(platform: Any, provider: str, exc: BaseException) -> str:
    """Third plan G23 (RB12's sweep): the 400 for a one-shot (a shared digest,
    a workflow drafted from a chat) whose model cannot be used. The provider's
    own sentence when it wrote one, else a plain one that names it; the raw
    text goes to the log, never to the page (it read "provider unavailable:
    <exception text>"). The words ``daemon/app._build_workflow`` uses."""
    from ...core.failures import plain_failure

    gone = _egress.peer_gone_name(provider, getattr(platform, "providers", None))
    if gone:
        # Next leaps 42-a review round 7 (note 3): a model a paired computer
        # no longer shares is not "right now": what really happened, by the
        # computer's name (never "can't be used right now", never its id).
        from ...providers.failure_words import peer_gone_words

        return f"{peer_gone_words(gone)} Pick another model and try again."
    name = _egress.friendly_name(provider, getattr(platform, "providers", None)) or "That model"
    return plain_failure(f"{name} can't be used right now. Pick another model and try again.", exc)


def _local_pick_or_refuse(platform, provider: str, model: str, setup_json: str) -> tuple[str, str]:
    """:func:`_local_one_shot_pick`, or the 409 local-only refusal naming the
    model the request would have used. The offline demo (``mock``) is kept as
    asked: its own route already hops to a real model (filtered to this
    network under the scope) or says none is connected (v1.332.0)."""
    pick = _local_one_shot_pick(platform, provider, model, setup_json)
    if pick is not None:
        return pick
    if _egress.stays_on_this_network(
        provider, getattr(platform, "providers", None), getattr(platform, "config", None), model
    ) or _egress.peer_gone(provider, getattr(platform, "providers", None)):
        # 42-a review round 6: a model a paired computer no longer shares
        # is not a Local only question; its call is refused saying so.
        return provider, model
    raise _egress.LocalOnlyRefused(provider, model, manager=getattr(platform, "providers", None))


async def _thread_scope_for(d, thread_id: str, body) -> tuple[bool, str, bool]:
    """``(local_only, setup_json, unread)`` for a per-thread route (v1.332.0):
    on when the body says so OR the saved chat's setup does. One row read,
    off the loop. A read that fails, or a setup that cannot be parsed, is ON
    and ``unread`` (H-14 review: never "the body decides", so a chat's text
    never reaches a cloud model on a guess; the refusal says why)."""
    from ...core.models import ChatThreadRecord

    def _read() -> str:
        with session_scope(d.platform.engine) as db:
            r = db.get(ChatThreadRecord, thread_id)
            return (r.setup_json or "") if r is not None else ""

    unread = False
    try:
        setup = await asyncio.to_thread(_read)
        saved = _egress.setup_says_local_only_strict(setup)
    except Exception:  # noqa: BLE001 — unsure: kept home
        setup, saved, unread = "", True, True
    if getattr(body, "local_only", False) is True:
        unread = False  # the request itself says Local only: nothing unsure
    on = bool(getattr(body, "local_only", False)) or saved
    return on, setup, unread


def _approvals(d) -> ChatApprovals:
    """THE shared approval registry — the platform's (v1.189.0).

    Since sessions pause too, chat and the runtime must share one registry
    or a pause answered on the wrong copy waits forever; the platform owns
    it. The ``d`` fallback keeps test doubles (a bare SimpleNamespace
    platform) working — never two live copies in one real app, because
    build_platform always attaches one.

    MODULE-LEVEL SINCE v1.241.0 (it was a ``register`` closure) because the
    streaming turn moved out of the route and can no longer see one. The
    fallback now caches on the PLATFORM as well as on ``d``: the lifted turn
    builds a fresh per-turn ``d`` shim, so a ``d``-only cache would hand the
    turn a second, private registry and an approval answered through
    ``POST /chat/approvals/{id}`` would wait out its timeout against a copy
    nobody was holding.
    """
    ap = getattr(d.platform, "approvals", None)
    if ap is not None:
        return ap
    ap = getattr(d, "chat_approvals", None)
    if ap is None:
        ap = getattr(d.platform, "_chat_approvals", None)
        if ap is None:
            ap = ChatApprovals(engine=getattr(d.platform, "engine", None))
            try:
                d.platform._chat_approvals = ap
            except Exception:  # noqa: BLE001 — a slotted double; d still caches
                pass
        try:
            d.chat_approvals = ap
        except Exception:  # noqa: BLE001
            pass
    return ap


def _attach_session_turn(d, tool_session: str, armed_grant: set, card_grants: set,
                         overrides: dict, approval_mode: str, trust_state: dict) -> Any:
    """v1.417.0 (C1.2): register a CODING SESSION's running reply with the
    session's grants (``harness/session_grants.attach_turn``) — its OWN grant
    sets, mutated in place. A name joins only when this reply's rules accept
    it: never under low trust (or once tainted), never under "Ask before
    every action", never one a folder rule asks about or denies. None for
    every other turn. Never raises."""
    if not str(tool_session or "").startswith("build:"):
        return None
    try:
        from ...harness import session_grants as _sg
        from ...providers import egress as _eg

        if _eg.current_scope().on:
            # Review (v1.417.0): a Local only reply takes no session grant
            # mid-turn (as its helpers share none — session_grants.shares);
            # read here, in the reply's own context (`scoped_frames`).
            return None

        def _accept(name: str) -> bool:
            if trust_state.get("low") or trust_state.get("tainted"):
                return False
            if str(approval_mode or "") == "always_ask":
                return False
            return overrides.get(name) not in ("ask", "deny")

        return _sg.attach_turn(
            tool_session.split(":", 1)[1], armed_grant, card_grants,
            accept=_accept, approvals=_approvals(d),
        )
    except Exception:  # noqa: BLE001 — the reply runs exactly as before
        log.debug("could not attach a build turn to its session's grants", exc_info=True)
        return None


def _detach_session_turn(turn: Any) -> None:
    if turn is None:
        return
    try:
        from ...harness import session_grants as _sg

        _sg.detach_turn(turn)
    except Exception:  # noqa: BLE001
        pass


def _watch_session_ask(turn: Any, approval_id: str, names: Any) -> None:
    if turn is None:
        return
    try:
        from ...harness import session_grants as _sg

        _sg.watch_ask(turn, approval_id, names)
    except Exception:  # noqa: BLE001
        pass


def _unwatch_session_ask(turn: Any, approval_id: str) -> None:
    if turn is None:
        return
    try:
        from ...harness import session_grants as _sg

        _sg.unwatch_ask(turn, approval_id)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# v1.446.0 (ease-of-use review item 10): the chat list PAGES, and "Search
# chats" asks the daemon. Before, GET /chat/threads answered the newest 100
# chats and nothing else, and the rail filtered those 100 titles: an older
# chat vanished from the rail, the drawer and the Archived view, and words
# said inside a chat were never found.
#
# PAGING is opt-in so every existing caller (and pin) of the bare list keeps
# its exact answer: only a request that names ``limit`` or ``before`` is
# paged, ordered by (updated_at DESC, id DESC) — ties are routine on Windows
# (utcnow ticks every 15.6 ms), so the id breaks them and a page boundary
# can never drop or repeat a row — and answered with ``next``. A cursor is
# ``<updated_at>|<id>`` (strictly after that row in the paged order), or a
# bare ``<updated_at>``: every row at or before that instant. The bare form
# is for the FIRST older page after the unpaged list, whose tie order is not
# a contract (v1.311.0), so the rows tied at its last instant come again and
# the page drops the ones it already holds.
CHAT_LIST_DEFAULT = 100
CHAT_LIST_MAX = 200
#: The rail's search asks the daemon only from this many characters on.
CHAT_SEARCH_MIN_CHARS = 2
#: At most this many chats come back from one search.
CHAT_SEARCH_MAX = 50
#: How much of the query is read (a pasted page is not a search).
CHAT_SEARCH_QUERY_CHARS = 200
#: The matched words shown under a result, masked BEFORE this cut.
CHAT_SEARCH_SNIPPET_CHARS = 160
#: History-index hits read to find up to CHAT_SEARCH_MAX chats (one long chat
#: can hold many hits).
_CHAT_SEARCH_HITS = 200
#: The index kinds that are chat-list rows (a phone thread is ``comm``).
_CHAT_SEARCH_KINDS = ("chat", "comm")


def _list_cursor(before: str) -> "tuple[Any, str | None]":
    """``before`` → (naive UTC datetime, id or None). 400 in words when it
    is not a cursor this route wrote."""
    from datetime import datetime, timezone

    raw = (before or "").strip()
    stamp, _, tid = raw.partition("|")
    try:
        when = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="before must be a cursor from this list (<updated_at>|<id>)",
        ) from None
    if when.tzinfo is not None:
        # The column is stored naive UTC (SQLite drops tzinfo).
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    tid = tid.strip()
    return when, (tid or None)


def _chat_list_row(values: tuple, live: dict) -> dict[str, Any]:
    """One list row, exactly as GET /chat/threads has always drawn it."""
    (tid, title, persona, proj, owner, comm_channel, comm_display,
     updated_at, count, has_setup, archived_at) = values
    state = live.get(tid) or {}
    return {
        "id": tid, "title": title or "(untitled)",
        "persona": persona, "messages": int(count or 0),
        "project_id": proj,
        "has_setup": bool(has_setup),
        # v1.136.0 additive comm-thread fields; pre-existing NULL
        # rows read as the "user" default.
        "owner": owner or "user",
        "comm_channel": comm_channel or "",
        "comm_display": comm_display or "",
        "updated_at": updated_at.isoformat(),
        "running": bool(state.get("running")),
        "waiting": bool(state.get("waiting")),
        # v1.328.0: hidden from the default list once archived.
        "archived": archived_at is not None,
    }


def _chat_list_columns():
    """The list's projected columns + the two guarded expressions."""
    from sqlalchemy import and_, case, func

    from ...core.models import ChatThreadRecord as T

    msgs_col = T.messages_json
    count_expr = case(
        (func.json_valid(msgs_col) == 1, func.json_array_length(msgs_col)),
        else_=0,
    )
    setup_expr = case(
        (and_(T.setup_json.is_not(None), T.setup_json != ""), 1), else_=0
    )
    return (
        T.id, T.title, T.persona, T.project_id, T.owner,
        T.comm_channel, T.comm_display, T.updated_at,
        count_expr, setup_expr, T.archived_at,
    )


def _archived_filter(stmt, which: str):
    from ...core.models import ChatThreadRecord as T

    if which == "":
        return stmt.where(T.archived_at.is_(None))  # type: ignore[union-attr]
    if which == "only":
        return stmt.where(T.archived_at.is_not(None))  # type: ignore[union-attr]
    return stmt


def _search_snippet(text: str) -> str:
    """The index's ``[marked]`` snippet as one masked line, cut short. The
    mask runs BEFORE the cut (a cut key must never read as plain text)."""
    from ...detections.redact import mask

    line = " ".join(str(text or "").split())
    try:
        line = mask(line)
    except Exception:  # noqa: BLE001 — never show unmasked text on a fault
        return ""
    if len(line) > CHAT_SEARCH_SNIPPET_CHARS:
        line = line[: CHAT_SEARCH_SNIPPET_CHARS - 1].rstrip() + "…"
    return line


def search_chat_threads(
    engine: Any, index: Any, q: str, *, limit: int = CHAT_SEARCH_MAX,
    archived: str = "",
) -> dict[str, Any]:
    """Every chat whose TITLE or MESSAGES hold ``q``: the rail's search.

    BLOCKING (a sync route runs it in FastAPI's thread pool). Titles are a
    case-insensitive SQL ``contains`` (wildcards literal) over every chat;
    message text comes from the history index (FTS5, else its own bounded
    LIKE fallback), which never raises. Only chat-list rows: never a Build
    session (``chat_surface_only``), never an agent room or a run; archived
    chats follow ``archived`` as the list does. Local only chats ARE found:
    this is the user's own screen and nothing here reaches a model.

    Answer: ``{threads, text, query}``. ``threads`` are list rows (the list's
    own keys) plus ``match`` ("title" | "text") and ``snippet`` (the matched
    words, masked, "" for a title match with no text hit), title matches
    first (newest first), then text matches in the index's rank, at most
    ``limit`` (≤ :data:`CHAT_SEARCH_MAX`). ``text`` says whether message
    text was searched (False: no index here)."""
    from sqlalchemy import func

    from ...core.models import ChatThreadRecord as T
    from ...core.models import chat_surface_only

    needle = " ".join(str(q or "").split())[:CHAT_SEARCH_QUERY_CHARS]
    try:
        limit = max(1, min(CHAT_SEARCH_MAX, int(limit)))
    except (TypeError, ValueError):
        limit = CHAT_SEARCH_MAX
    if len(needle) < CHAT_SEARCH_MIN_CHARS:
        return {"threads": [], "text": index is not None, "query": needle}

    cols = _chat_list_columns()
    with session_scope(engine) as db:
        title_stmt = select(*cols).where(chat_surface_only(T.surface)).where(
            func.lower(T.title).contains(needle.lower(), autoescape=True)
        )
        title_stmt = _archived_filter(title_stmt, archived)
        title_stmt = title_stmt.order_by(
            T.updated_at.desc(), T.id.desc()  # type: ignore[attr-defined]
        ).limit(limit)
        title_rows = list(db.exec(title_stmt))

    # Text: the best hit per chat, in the index's rank.
    snippets: dict[str, str] = {}
    ranked: list[str] = []
    # 48-c: the best hit's place in its chat, so a text match opens AT it.
    placed: list[dict[str, Any]] = []
    if index is not None:
        try:
            hits = index.search(needle, kinds=list(_CHAT_SEARCH_KINDS),
                                limit=_CHAT_SEARCH_HITS)
        except Exception:  # noqa: BLE001 — search() never raises; belt and braces
            hits = []
        for h in hits:
            tid = str(getattr(h, "thread_id", "") or "")
            if not tid or tid in snippets:
                continue
            snippets[tid] = _search_snippet(getattr(h, "snippet", "") or "")
            ranked.append(tid)
            placed.append({"thread_id": tid, "seq": getattr(h, "seq", None),
                           "kind": str(getattr(h, "kind", "") or "")})
    positions: dict[str, int] = {}
    if placed:
        from ...context.older_messages import with_positions

        for p in with_positions(engine, placed):
            if isinstance(p.get("position"), int):
                positions[p["thread_id"]] = p["position"]

    seen = {row[0] for row in title_rows}
    # Every ranked chat is looked up (≤ _CHAT_SEARCH_HITS ids) and the cut is
    # taken AFTER the archive / Build filter, so a filtered-out chat never
    # costs a place.
    text_ids = [tid for tid in ranked if tid not in seen]
    text_rows: list = []
    if text_ids:
        with session_scope(engine) as db:
            stmt = select(*cols).where(chat_surface_only(T.surface)).where(
                T.id.in_(text_ids)  # type: ignore[union-attr]
            )
            stmt = _archived_filter(stmt, archived)
            by_id = {row[0]: row for row in db.exec(stmt)}
        text_rows = [by_id[tid] for tid in text_ids if tid in by_id]

    live = TURNS.thread_states()
    out: list[dict[str, Any]] = []
    for values in title_rows:
        row = _chat_list_row(tuple(values), live)
        row["match"] = "title"
        row["snippet"] = snippets.get(row["id"], "")
        out.append(row)
    for values in text_rows:
        row = _chat_list_row(tuple(values), live)
        row["match"] = "text"
        row["snippet"] = snippets.get(row["id"], "")
        if row["id"] in positions:
            # 48-c: where the matched message sits (0 = the chat's first).
            row["position"] = positions[row["id"]]
        out.append(row)
    return {"threads": out[:limit], "text": index is not None, "query": needle}


#: Next leaps 11-a: a chat's Local only, turned off from a paired phone.
PHONE_LOCAL_ONLY_WORDS = (
    "Local only is turned off on your PC, not from your phone. Open this on your PC: Chat."
)


def _setup_local_only(setup_json: Any) -> bool:
    """Is Local only on in a stored setup (a JSON text, or None)?"""
    try:
        return bool(json.loads(setup_json or "{}").get("local_only") is True)
    except (ValueError, TypeError, AttributeError):
        return False


def _setup_unread(setup_json: Any) -> bool:
    """H-18: a stored setup that is there but cannot be read as a setup (not
    JSON, or not an object): ``egress.setup_unread``. Such a chat is served
    and kept Local only."""
    from ...providers.egress import setup_unread

    return setup_unread(setup_json)


#: H-18: what ``GET /chat/threads/{id}`` serves for a setup that cannot be
#: read: Local only, marked so the page can say why.
UNREAD_SETUP: dict[str, Any] = {"local_only": True, "local_only_unread": True}


def _kept_local_only(new_setup: str) -> str:
    """H-18: ``new_setup`` (``_clean_setup``'s JSON, or "") with Local only
    on: written over a setup that could not be read unless the person
    turned Local only off."""
    try:
        data = json.loads(new_setup) if new_setup else {}
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["local_only"] = True
    return json.dumps(data)



def _note_served_port(request: Request) -> None:
    """Next leaps 45-c: keep the loopback port this chat request came in on
    (``mcp/sign_in.served_port``), so a sign-in a chat tool starts returns
    to this Iron Jarvis. Never raises."""
    try:
        from ...mcp.sign_in import note_served_port

        note_served_port(request.scope.get("server"))
    except Exception:  # noqa: BLE001
        return

def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""

    @app.post("/chat/approvals/{approval_id}")
    async def resolve_chat_approval(approval_id: str, body: dict) -> dict[str, Any]:
        """Answer a mid-turn tool approval (v1.187.0).

        ``decision``: ``once`` runs this one call; ``conversation`` grants the
        tool for the rest of the turn (the client re-arms it for later turns);
        ``deny`` refuses — and the refusal reaches the ledger as the user's
        decision, because the waiting turn still calls ``invoke`` with
        ``deny_reason=``. 404 = unknown, expired, or already answered: a
        double-click races the turn's cleanup and the second click must read
        as "already answered", never as an error worth retrying.
        """
        decision = str((body or {}).get("decision") or "").strip().lower()
        if decision not in DECISIONS:
            raise HTTPException(
                status_code=400,
                detail=f"decision must be one of: {', '.join(DECISIONS)}",
            )
        from ...phone.allowed import card_waits
        from ...phone.context import from_phone

        waits = card_waits(_approvals(d).once_kind(approval_id), decision)
        if waits:
            # Next leaps 11-b (D-11.2): a card that always asks (a commit or
            # push, a project's own command, a risky page click, a spend) is
            # allowed on the phone only while its sign-in is under a day old;
            # Local only and a program's windows wait for the PC. Deny is the
            # phone's. `ChatApprovals.resolve` asks the same (the backstop).
            raise HTTPException(status_code=403, detail=waits)
        if from_phone() and decision != "deny":
            held = _approvals(d).held_words(approval_id)
            if held:
                # Fourth review: a card for a tool held for the PC (it lets
                # something in, or changes where data goes) is allowed on the
                # PC; the phone may deny it.
                raise HTTPException(status_code=403, detail=held)
        if not _approvals(d).resolve(approval_id, decision):
            raise HTTPException(
                status_code=404, detail="no such pending approval"
            )
        return {"ok": True, "decision": decision}

    @app.get("/chat/approvals/pending")
    async def pending_chat_approvals() -> dict[str, Any]:
        """List pending mid-turn approvals so ANY surface can see the ask
        (v1.200.0).

        A job-origin agent run (the Agents page posts origin ``job:agents``)
        genuinely pauses on an ask-tier tool and publishes
        ``approval.requested`` — but only the chat stream renders an approval
        card, so the job-poster never saw the question and the pause timed out
        into a silent degrade. The NotificationBell polls this endpoint and
        renders each pending ask with Approve/Deny buttons that hit the
        existing ``POST /chat/approvals/{id}``.

        ONLY ANNOUNCED ASKS ARE LISTED: a registry id with NO matching
        ``approval.requested`` event row is a CHAT-lane mid-turn ask — the
        stream lane files into the same registry but deliberately announces
        via its SSE frame only ("the SSE frame carries them to the one client
        that can answer"), so its one answering surface is the chat card
        already in front of the user. A metadata-less "unknown" row here would
        mislabel the user's own question as an agent run and double-surface it
        on every page (reviewer-confirmed, v1.200.0). The runtime lane always
        publishes the event, so real agent asks are never dropped by this
        filter.

        NEVER ARGS: the registry deliberately stores only ``{id: future}`` —
        "a registry holding argument payloads would just be a second place
        secrets could linger" (core/approvals.py) — and this listing keeps the
        same posture. The ``approval.requested`` event payload carries
        (redacted) args for the one chat card watching that stream; this
        response fans out to EVERY dashboard page on a 15s poll, so metadata
        is copied key-by-key and args are dropped even when present.

        A CHAT NOBODY IS WATCHING (v1.351.0, G05): the chat card is the right
        surface only while a window is SHOWING that turn. A daemon-owned
        turn parked on the user that no window shows (the window was closed
        to the tray, the user opened another chat, or — readiness 12B — the
        user went to another page of the same window: that chat page keeps
        following, so the reply still lands, but it tells the daemon it left,
        ``POST /chat/turns/{id}/away``) is listed as ONE row per
        chat, ``{id: "chat:<thread id>", kind: "chat", thread_id, tool,
        requested_at, mission_id: null, project_id: null}`` — names only, no
        arguments, and no approval id (it is answered in its chat, where the
        card shows what it would do). A followed turn's ask stays off this
        list exactly as before.
        """
        ids = _approvals(d).pending_ids()
        # In-memory and cheap (no I/O): the running turns this process holds.
        chat_rows = _durable.waiting_unwatched(
            getattr(d.platform, "turn_logs", None), TURNS.thread_states(), ids,
        )
        _build_waiting = [r["thread_id"] for r in chat_rows if r.get("surface") == "build" and r.get("thread_id")]
        if _build_waiting:
            # Next leaps 23-c (review 1): a council HOST waiting on the user
            # (the Jarvis seat's card) is its Build › Code session's row: the
            # card is answered on the council's card in that conversation.
            # The same row shape as a Build › Code session's own
            # (``surface: "build_app"`` + ``app_session``), no tool named.
            from ...harness.council_hosts import addresses as _council_hosts

            _hosts = await asyncio.to_thread(_council_hosts, d.platform.engine, _build_waiting)
            for r in chat_rows:
                addr = _hosts.get(str(r.get("thread_id") or ""))
                if addr is not None:
                    r.update({"surface": "build_app", "app_session": addr["session"], "harness": "",
                              "council": True})
        # v1.409.0: a Code-view session (Build) waiting on an approval with
        # nobody following its turn — the same row shape, NAMES ONLY,
        # ``surface: "build_app"`` + ``app_session`` + ``harness`` (opened at
        # /terminals?view=code&code=<id>).
        from ...hosted.service import waiting_rows as _app_waiting

        chat_rows = chat_rows + _app_waiting(d.platform)
        if not ids:
            return {"approvals": chat_rows}

        def _recent_requests() -> list[tuple[str, str, str]]:
            # Bounded by ROW COUNT, not by age (corrected v1.249.0). The old
            # reason — "a pending approval is at most one timeout window old
            # (<=300s)" — died with v1.247.0: an ATTENDED ask (chat/job/
            # project/user) now waits with NO expiry, so a live id can be hours
            # or days old. 200 newest rows still covers every realistic case
            # (each pending ask is one row, and `ids` is what actually limits
            # the answer), but the honest limit is this: an install that
            # accumulated more than 200 approval.requested rows SINCE the
            # oldest unanswered ask would miss that ask's metadata — it stays
            # in `ids`, so the ask is still listed, only without its tool name.
            # v1.249.0's tray watcher (desktop/main.js installAskWatcher) reads
            # this listing, so keep the fallback wording usable on its own.
            from ...core.events import EventType
            from ...core.models import EventRecord

            with session_scope(d.platform.engine) as db:
                rows = list(
                    db.exec(
                        select(EventRecord)
                        .where(EventRecord.type == EventType.APPROVAL_REQUESTED)
                        .order_by(EventRecord.created_at.desc())  # type: ignore[arg-type]
                        .limit(200)
                    )
                )
            return [
                (r.payload_json or "{}", r.session_id or "",
                 r.created_at.isoformat())
                for r in rows
            ]

        # Query OFF the event loop — the daemon is ONE asyncio loop and a
        # sync DB read on it stalls every request (the v1.153.1 rule).
        rows = await asyncio.to_thread(_recent_requests)
        pending = set(ids)
        meta: dict[str, dict[str, Any]] = {}
        for payload_json, event_session, created_at in rows:
            try:
                payload = json.loads(payload_json)
            except Exception:  # noqa: BLE001 - a corrupt row is not this list's problem
                continue
            if not isinstance(payload, dict):
                continue
            aid = payload.get("approval_id")
            if not isinstance(aid, str) or aid not in pending or aid in meta:
                continue  # newest-first scan: the first hit per id wins
            if payload.get("surface") == _stall.PHONE_SURFACE:
                # v1.392.0 (decision 3): a coding session's card sent on to
                # the phone. Its ONE row on this PC is the session's own
                # waiting row below (`waiting_unwatched`, shown only while no
                # window shows the card) — never a second row as an agent's.
                meta[aid] = {}
                continue
            # ONLY these keys, copied explicitly — never the payload itself,
            # so args (or anything else that rides the event) cannot leak.
            meta[aid] = {
                "id": aid,
                "tool": str(payload.get("tool") or "unknown"),
                "session_id": event_session,
                "requested_at": created_at,
            }
            # v1.247.0 — NUMBERS ONLY, never args: how many calls one answer
            # covers (a batched ask) and how long the run waits for it (0 =
            # until answered), so the bell can say both honestly.
            _count = payload.get("count")
            if isinstance(_count, int) and not isinstance(_count, bool) and _count > 1:
                meta[aid]["count"] = _count
            _wait = payload.get("timeout_s")
            if isinstance(_wait, (int, float)) and not isinstance(_wait, bool):
                meta[aid]["timeout_s"] = int(_wait)
            # v1.350.0 integrate — a FLAG, never args: an ask answered once or
            # declined, nothing wider (the plan approval), so a page that
            # reloads mid-ask draws the same two buttons the live event did.
            if payload.get("once_only") is True:
                meta[aid]["once_only"] = True
            # v1.352.0 (G25) — a FLAG, never args: whether the asked action
            # can be undone (the runtime's `approval.requested` carries it;
            # absent for a read-only tool), so the bell says it too.
            if isinstance(payload.get("reversible"), bool):
                meta[aid]["reversible"] = payload["reversible"]
            # v1.505.0 (north-star 5.2, D10) — a FLAG and a WORD, never args:
            # the run's card may answer "Always" (``can_always``) and where it
            # keeps the grant (``always_scope``: "schedule" | "workflow").
            # The bell read ``can_always`` off these rows since v1.299.0 and
            # this listing dropped it, so no unattended run's ask could be
            # answered "Always" from the bell, where a schedule's is answered.
            if payload.get("can_always") is True:
                meta[aid]["can_always"] = True
                from ...core.grants import PLACED_ALWAYS_SCOPES

                # Leap 05-a: "rule" too ("Always for this rule").
                if payload.get("always_scope") in PLACED_ALWAYS_SCOPES:
                    meta[aid]["always_scope"] = payload["always_scope"]
            # Readiness 0j.5 item 13 — WORDS, never args: who asks and why
            # (the runtime's `card_why`), so the bell and a reloaded page can
            # draw the short card. Re-masked and cut here: this listing fans
            # out to every page.
            from ...core.approvals import _ASKERS as _askers, _why_sentence

            _why = _why_sentence(payload.get("why"))
            if _why:
                meta[aid]["why"] = _why
            if payload.get("asker") in _askers:
                meta[aid]["asker"] = payload["asker"]
        # Ids with no event row are DROPPED, not padded with "unknown": the
        # chat stream lane files into this same registry but announces via
        # its SSE frame only — that ask's one answering surface is the chat
        # card already in front of the user, and listing it here would
        # mislabel the user's own question as an agent run and double-surface
        # it on every page. The runtime lane always publishes the event, so a
        # real agent ask can never be dropped by this filter.
        listed = [meta[a] for a in ids if meta.get(a)]
        # WHERE THE ASK LIVES (v1.310.0, W2-5): additive ``mission_id`` (the
        # mission ROOT when the asking session is a mission coordinator or one
        # of its teammates — a teammate is never a mission of its own) and
        # ``project_id`` (the asking session's, else its mission root's), both
        # present on EVERY row, null when there is none — so the bell can say
        # "Open the mission" and the user answers the ask IN CONTEXT. Ids
        # only; the never-args rule above is untouched.
        # WHAT THE ASKING RUN IS (v1.352.0, G24): additive ``task`` (the first
        # line of the run's own task, cut to ``_ASK_TASK_CHARS`` and masked —
        # the bell's "for: …" line) and ``origin`` (what started it,
        # "schedule:nightly-brief" — the bell's "Your nightly-brief run"),
        # both on EVERY row, null when unknown. Read off the SAME Session row
        # read below, in the same worker hop; never the tool's arguments.
        def _places(
            session_ids: set[str],
        ) -> dict[str, tuple[str | None, str | None, str | None, str | None]]:
            # BLOCKING (one row read + one parent walk per distinct asking
            # session — a handful) — hopped off the loop below. Never raises:
            # an unreadable chain is "no mission", never a broken listing.
            from ...agents.team import MISSION_ORIGIN, mission_root
            from ...core.models import Session
            from ...goals.goal_list import shown_task_of as _shown_task_of
            from ...harness.helpers import BUILD_SESSION_OPTION as _HELPER_BUILD_OPTION
            from ...harness.helpers import HELPER_ORIGIN as _HELPER_ORIGIN

            out: dict[str, tuple[str | None, str | None, str | None, str | None]] = {}
            for sid in session_ids:
                if not sid:
                    continue
                try:
                    with session_scope(d.platform.engine) as db:
                        row = db.get(Session, sid)
                        own_project = getattr(row, "project_id", None) if row else None
                        # H-3: the run's task as the owner is shown it.
                        task_line = _ask_task_line(_shown_task_of(row) if row else None)
                        origin = (str(getattr(row, "origin", "") or "").strip() or None) if row else None
                        options_raw = getattr(row, "options_json", None) if row else None
                    root = mission_root(d.platform.engine, sid)
                    # Only a coordinator-origin ROOT is a mission: a plain job
                    # is its own root and never invents one.
                    is_mission = (
                        root is not None and getattr(root, "origin", None) == MISSION_ORIGIN
                    )
                    mission_id = root.id if is_mission else None
                    project_id = own_project or (
                        getattr(root, "project_id", None) if is_mission else None
                    )
                    out[sid] = (mission_id, project_id or None, task_line, origin)
                    # v1.372.0 review: a Build session's HELPER names the
                    # session it belongs to (its run option), so the bell
                    # and the desktop open Build on it. Only for that origin.
                    if origin == _HELPER_ORIGIN:
                        try:
                            _opts = json.loads(options_raw or "{}")
                        except (TypeError, ValueError):
                            _opts = {}
                        _bs = _opts.get(_HELPER_BUILD_OPTION) if isinstance(_opts, dict) else None
                        if isinstance(_bs, str) and _bs.strip():
                            builds[sid] = _bs.strip()
                except Exception:  # noqa: BLE001
                    out[sid] = (None, None, None, None)
            return out

        builds: dict[str, str] = {}
        places = await asyncio.to_thread(_places, {row["session_id"] for row in listed})
        for row in listed:
            mission_id, project_id, task_line, origin = places.get(
                row["session_id"], (None, None, None, None)
            )
            row["mission_id"] = mission_id
            row["project_id"] = project_id
            row["task"] = task_line
            row["origin"] = origin
            if row["session_id"] in builds:
                # Additive, ONLY on a Build helper's row (every other row's
                # keys are unchanged).
                row["build_session"] = builds[row["session_id"]]
        # v1.351.0 (G05): the chats waiting on the user with nobody watching,
        # after the agent asks (their own shape — see the docstring).
        return {"approvals": listed + chat_rows}

    @app.get("/chat/threads")
    def chat_threads(
        project_id: str = "", archived: str = "", before: str = "",
        limit: int | None = None,
    ) -> dict[str, Any]:
        """List saved threads (newest first). ``project_id`` (optional) scopes
        the list to ONE project's conversations — the in-project workspace fetches
        only its own threads; empty returns every thread (unchanged behavior).

        ``archived`` (v1.328.0): "" (default) leaves archived chats OUT,
        ``only`` lists just the archived ones, ``all`` lists both. Every row
        carries ``archived``.

        v1.446.0: PAGING, opt-in. With neither ``limit`` nor ``before`` the
        answer is exactly what it always was (the newest 100, ``{threads}``).
        Naming either pages the list: ``limit`` (default 100, clamped to
        1..200), ordered (updated_at DESC, id DESC), and the answer gains
        ``next`` — the cursor for the following page, or null when none is
        left. ``before`` is that cursor (``<updated_at>|<id>``), or a bare
        ``<updated_at>`` for every row at or before that instant (see
        ``_list_cursor``)."""
        from ...core.models import ChatThreadRecord as T
        from ...core.models import chat_surface_only

        which = (archived or "").strip().lower()
        if which not in ("", "only", "all"):
            raise HTTPException(
                status_code=400, detail="archived must be 'only' or 'all'"
            )
        paged = limit is not None or bool((before or "").strip())
        cursor = _list_cursor(before) if (before or "").strip() else None
        page = CHAT_LIST_DEFAULT
        if limit is not None:
            page = max(1, min(CHAT_LIST_MAX, int(limit)))

        # v1.311.0 (W3-3): the sidebar re-lists after EVERY autosave, so this
        # read used to cost every transcript in the database per reply — it
        # SELECTed all rows with their full ``messages_json``, sorted in
        # Python and json-parsed 100 of them to count messages. Now ONE
        # statement projects the list columns, orders + limits in SQL (the
        # ``ix_chatthreadrecord_updated_at`` index answers it with no sort)
        # and counts in SQL. The count is GUARDED: a bare json_array_length
        # raises "malformed JSON" and fails the WHOLE query, where one bad row
        # used to count 0 — so a malformed row still counts 0. ``has_setup``
        # keeps ``bool(setup_json)``. ORDER BY updated_at alone: a secondary
        # rowid key brings the temp B-tree back (tie order is not a contract).
        # Response shape unchanged. (v1.446.0: a PAGED read adds the id as
        # the second key — the tie break a cursor needs — and accepts the
        # small sort of the tied rows only.)
        pid = (project_id or "").strip()
        with session_scope(d.platform.engine) as db:
            stmt = select(*_chat_list_columns())
            # v1.367.0 (IJ harness Phase 4): an IJ harness session lives in
            # Build and NEVER in this list (NULL = a thread from before the
            # field = chat). Applied before the LIMIT, so the list still holds
            # 100 chats however many Build sessions there are.
            stmt = stmt.where(chat_surface_only(T.surface))
            if pid:
                stmt = stmt.where(T.project_id == pid)
            stmt = _archived_filter(stmt, which)
            if not paged:
                stmt = stmt.order_by(T.updated_at.desc()).limit(CHAT_LIST_DEFAULT)  # type: ignore[attr-defined]
            else:
                if cursor is not None:
                    when, tid = cursor
                    if tid is None:
                        stmt = stmt.where(T.updated_at <= when)
                    else:
                        from sqlalchemy import and_, or_

                        stmt = stmt.where(or_(
                            T.updated_at < when,
                            and_(T.updated_at == when, T.id < tid),
                        ))
                stmt = stmt.order_by(
                    T.updated_at.desc(), T.id.desc()  # type: ignore[attr-defined]
                ).limit(page + 1)
            rows = list(db.exec(stmt))
        more = paged and len(rows) > page
        if paged:
            rows = rows[:page]
        # v1.327.0: is a turn in flight for the chat, and is it parked on the
        # user (an approval card, an app's question)? ONE snapshot of the
        # live turn registry for the whole list — no database read per row.
        # A turn sent with no ``thread_id`` counts for nothing.
        live = TURNS.thread_states()
        out = [_chat_list_row(tuple(values), live) for values in rows]
        if not paged:
            return {"threads": out}
        nxt = None
        if more and out:
            last = rows[-1]
            nxt = f"{last[7].isoformat()}|{last[0]}"
        return {"threads": out, "next": nxt}

    # v1.446.0 (review item 10): "Search chats" across EVERY chat — titles
    # and the words said in it. Registered BEFORE `/chat/threads/{thread_id}`,
    # which would otherwise answer this path as a thread named "search".
    @app.get("/chat/threads/search")
    def chat_threads_search(
        q: str = "", limit: int = CHAT_SEARCH_MAX, archived: str = "",
    ) -> dict[str, Any]:
        """The rail's search: see ``search_chat_threads``. A sync route, so
        the read runs in FastAPI's thread pool, off the loop. Fewer than
        :data:`CHAT_SEARCH_MIN_CHARS` characters answer an empty list."""
        which = (archived or "").strip().lower()
        if which not in ("", "only", "all"):
            raise HTTPException(
                status_code=400, detail="archived must be 'only' or 'all'"
            )
        index = getattr(d, "search_index", None)
        if index is None:
            index = getattr(d.platform, "search_index", None)
        return search_chat_threads(
            d.platform.engine, index, q, limit=limit, archived=which,
        )

    # Registered BEFORE `/chat/threads/{thread_id}`, which would otherwise
    # answer this path as a thread named "search-refs".
    @app.get("/chat/threads/search-refs")
    def chat_thread_search_refs(q: str = "", exclude: str = "") -> dict[str, Any]:
        """The "@ another chat" menu (v1.326.0): saved chats whose TITLE
        contains ``q`` (case-insensitive; blank = all), newest first, at most
        8, ``exclude`` (the chat the menu is open in) left out. Rows carry
        only ``id``, ``title`` and ``updated_at`` — no messages. A sync route,
        so the query runs in FastAPI's thread pool, off the loop."""
        return {"threads": search_thread_refs(d.platform.engine, q, exclude)}

    @app.get("/chat/threads/{thread_id}")
    def chat_thread(thread_id: str) -> dict[str, Any]:
        from ...core.models import ChatThreadRecord
        from ..chat_append import older_count

        # 48-a: the live messages and the ``older`` count are read under the
        # one conversation write lock, so they describe the SAME save: the
        # page takes ``older`` as where ``messages[0]`` sits, and a save that
        # moved messages between the two reads would show one twice or miss
        # one. (Two SELECTs in one session are no snapshot on this driver.)
        # A sync route: the wait runs in the thread pool, never on the loop.
        with _THREAD_SAVE_LOCK:
            with session_scope(d.platform.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
            older = older_count(d.platform.engine, r.id) if r is not None else 0
        if r is None:
            raise HTTPException(status_code=404, detail="no such thread")
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001
            msgs = []
        setup: dict[str, Any] = {}
        if _setup_unread(r.setup_json):
            # H-18: a setup that cannot be read is served as Local only (it
            # used to be served as {}: the page showed Local only off, and
            # its next save of the setup made the chat an ordinary one).
            setup = dict(UNREAD_SETUP)
        elif str(r.setup_json or "").strip():
            setup = json.loads(r.setup_json)
        # Threads from before v1.91.0 recorded no generated documents — derive
        # them from the transcript (existence-checked) so their preview chips
        # appear too. Recorded documents always win; derivation never blocks.
        derived: list[str] = []
        if not setup.get("documents"):
            try:
                derived = _derive_thread_documents(msgs, setup)
            except Exception:  # noqa: BLE001 — recovery must never break a thread
                derived = []
        # The intelligence plan, release 5: a reply's saved "Checked by Iron
        # Jarvis" line says what its files held when the reply ended. The
        # checks of a file that has changed since are taken off it as the
        # chat is served (``checks/turn.reopened``: never raises, writes
        # nothing; a sync route, so its stat calls are off the loop).
        from ...checks.turn import reopened as _reopened

        msgs = _reopened(d.platform.engine, r.id, msgs)
        return {
            "id": r.id, "title": r.title, "persona": r.persona,
            "project_id": r.project_id, "messages": msgs, "setup": setup,
            "derived_documents": derived,
            # The version stamp a client hands back as ``if_updated_at`` on
            # PUT (CL3, v1.232.0) — two windows on one thread stop clobbering.
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            # v1.136.0 additive comm-thread fields (see the list route).
            "owner": getattr(r, "owner", "user") or "user",
            "comm_channel": getattr(r, "comm_channel", "") or "",
            "comm_display": getattr(r, "comm_display", "") or "",
            # v1.328.0: an archived chat still opens; the page can offer
            # to bring it back.
            "archived": getattr(r, "archived_at", None) is not None,
            # v1.336.0: what is waiting for this chat's reply (the page's
            # queue, kept across a reload).
            "queued": _queued_of(r),
            # v1.367.0 (IJ harness Phase 4, additive, LAST): "build" for an
            # IJ harness session — it opens in Build, never in Chat.
            "surface": getattr(r, "surface", None) or "chat",
            # v1.499.3 (additive): how many OLDER messages this chat keeps
            # beyond its live ``messages`` (GET .../older reads them).
            "older": older,
        }

    @app.get("/chat/threads/{thread_id}/older")
    def chat_thread_older(
        thread_id: str, offset: int = 0, limit: int = 200, before: int | None = None,
    ) -> dict[str, Any]:
        """A saved chat's OLDER messages, oldest first (v1.499.3): the ones a
        long chat moved out of its live window (``messages``) instead of
        deleting. ``total`` is how many there are; page with ``offset`` /
        ``limit`` (at most 1,000). 48-a (the chat page's scroll back):
        ``before`` asks for the ``limit`` messages just before that position
        instead, and ``first_seq`` says where the answer starts (0 = the
        chat's first message). ``start_kept`` says whether position 0 is the
        chat's VERY first message: False for a long chat made before the
        version that started keeping (``chat_append.start_kept``), whose first
        messages may have been deleted then. 48-b: a phone chat and a coding
        session are read here too, each with its own kind's rule
        (``chat_append.start_kept_of``)."""
        from ...core.models import ChatThreadRecord
        from ..chat_append import (
            MAX_MESSAGES as _LIVE_MAX,
            older_count,
            older_window,
            read_older,
            start_kept_of,
        )

        with session_scope(d.platform.engine) as db:
            r = db.get(ChatThreadRecord, thread_id)
        if r is None:
            raise HTTPException(status_code=404, detail="no such thread")
        total = older_count(d.platform.engine, thread_id)
        start, count = older_window(offset=offset, limit=limit, before=before, total=total)
        live = 0
        if total <= 0:  # only then does the live count decide (see start_kept)
            try:
                live = len(json.loads(r.messages_json or "[]"))
            except Exception:  # noqa: BLE001 — unreadable: counted as full
                live = _LIVE_MAX
        return {
            "id": thread_id,
            "total": total,
            "offset": max(0, int(offset or 0)),
            "first_seq": start,
            "start_kept": start_kept_of(d.platform.engine, r, total, live),
            "messages": (
                read_older(d.platform.engine, thread_id, offset=start, limit=count)
                if count > 0 else []
            ),
        }

    @app.put("/chat/threads/{thread_id}/queue")
    def chat_thread_queue(thread_id: str, body: ThreadQueueBody) -> dict[str, Any]:
        """Keep the messages waiting for this chat's running reply (v1.336.0).

        The page used to hold its queue only in memory, so a reload lost it.
        Written as its own field and WITHOUT touching ``updated_at``: the
        page's message saves carry that stamp (``if_updated_at``), and a
        queue change must never turn the next one into a 409. An empty list
        clears it. At most ``MAX_THREAD_QUEUE`` items and
        ``MAX_THREAD_QUEUE_CHARS`` of JSON."""
        from ...core.models import ChatThreadRecord

        items = [i for i in (body.items or []) if isinstance(i, dict)][:MAX_THREAD_QUEUE]
        # v1.544.0: a waiting message's comments are kept as the record keeps
        # a sent one's — only their own fields, bounded, and the quoted code
        # MASKED (it came out of a file; a key in it is never stored).
        from ...harness import code_comments as CC

        kept: list[dict[str, Any]] = []
        for item in items:
            if "comments" in item:
                noted = CC.for_event(CC.from_event(item.get("comments")))
                item = {k: v for k, v in item.items() if k != "comments"}
                if noted:
                    item["comments"] = noted
            kept.append(item)
        items = kept
        text = json.dumps(items, ensure_ascii=False) if items else ""
        if len(text) > MAX_THREAD_QUEUE_CHARS:
            raise HTTPException(status_code=413, detail="the waiting messages are too large to keep")
        with session_scope(d.platform.engine) as db:
            r = db.get(ChatThreadRecord, thread_id)
            if r is None:
                raise HTTPException(status_code=404, detail="no such thread")
            r.queued_json = text
            db.add(r)
            db.commit()
        return {"ok": True, "queued": len(items)}

    @app.get("/chat/threads/{thread_id}/compaction")
    def chat_thread_compaction(thread_id: str) -> dict[str, Any]:
        """The compaction summary STANDING over a saved thread — readable again
        (v1.169.0, ADDITIVE).

        The model-written summary is injected into the system prompt of every
        later turn and read back as authoritative, yet until now it was
        readable exactly once — in the response of the ``POST /chat/compact``
        (or auto-compacting turn) that created it. This loads the thread's
        stored messages and asks the store which summary stands over them,
        under the SAME content addressing the live turn uses
        (``CompactionStore.standing``: ``prefix_key`` over role/content pairs,
        longest stored prefix wins — see its docstring for why an exact-key
        lookup would go stale one turn after every compaction).

        ``found: false`` when no summary stands. ``stripped_claims`` may be
        empty while ``stripped`` is positive: rows written before v1.169.0
        (and the agent auto-lane) persisted only the count — the client says
        "not recorded" there rather than pretending nothing was removed.
        """
        from ...core.models import ChatThreadRecord
        from ..chat_turn import _compaction_store

        with session_scope(d.platform.engine) as db:
            r = db.get(ChatThreadRecord, thread_id)
        if r is None:
            raise HTTPException(status_code=404, detail="no such thread")
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001 — a corrupt blob is "no summary", not a 500
            msgs = []
        rec = (
            _compaction_store(d.platform).standing(msgs)
            if isinstance(msgs, list)
            else None
        )
        if rec is None:
            return {"found": False}
        return {
            "found": True,
            "summary": rec.summary,
            "covers": rec.covers,
            "stripped": rec.stripped,
            "stripped_claims": rec.claims(),
            "trigger": rec.trigger,
            "provider": rec.provider,
            "model": rec.model,
            "created_at": rec.created_at.isoformat(),
        }

    @app.get("/chat/threads/{thread_id}/usage")
    def chat_thread_usage(thread_id: str) -> dict[str, Any]:
        """What THIS chat has used (v1.335.0, from pi-durable's per-
        conversation ``pi.usage``). Sums the ``session_id="chat"`` run rows
        each turn writes, stamped with the chat since v1.335.0 — turns that
        failed partway included, because their finished rounds were billed.
        Turns from before the stamp existed are not attributable and are
        not counted (``since`` says from when this chat is counted).

        Money follows the Usage page's rule: a flat-subscription figure is a
        list-price equivalent (``list_price_equivalent_usd``), never
        ``cost_usd``. Sync def (threadpool): one indexed read."""
        from sqlmodel import select

        from ...core.models import AgentRun, AgentState
        from ...eval.pricing import is_list_price_equivalent, recorded_cost

        tid = (thread_id or "").strip()[:80]
        with session_scope(d.platform.engine) as db:
            rows = list(
                db.exec(
                    select(AgentRun).where(
                        AgentRun.thread_id == tid, AgentRun.session_id == "chat"
                    )
                ).all()
            )
        by_model: dict[tuple[str, str], dict[str, Any]] = {}
        out: dict[str, Any] = {
            "thread_id": tid,
            "turns": 0,
            "failed_turns": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "list_price_equivalent_usd": 0.0,
            "since": None,
            "models": [],
        }
        for r in rows:
            money = recorded_cost(
                r.provider, r.model, r.input_tokens, r.output_tokens, r.cost_usd
            )
            listed = is_list_price_equivalent(r.provider, r.model)
            out["turns"] += 1
            if r.state == AgentState.FAILED:
                out["failed_turns"] += 1
            out["input_tokens"] += int(r.input_tokens or 0)
            out["output_tokens"] += int(r.output_tokens or 0)
            out["list_price_equivalent_usd" if listed else "cost_usd"] += money
            stamp = r.created_at.isoformat() if r.created_at else None
            if stamp and (out["since"] is None or stamp < out["since"]):
                out["since"] = stamp
            m = by_model.setdefault(
                (r.provider, r.model),
                {"provider": r.provider, "model": r.model, "turns": 0,
                 "input_tokens": 0, "output_tokens": 0, "usd": 0.0,
                 "list_price_equivalent": listed},
            )
            m["turns"] += 1
            m["input_tokens"] += int(r.input_tokens or 0)
            m["output_tokens"] += int(r.output_tokens or 0)
            m["usd"] += money
        out["cost_usd"] = round(out["cost_usd"], 6)
        out["list_price_equivalent_usd"] = round(out["list_price_equivalent_usd"], 6)
        out["models"] = sorted(
            ({**m, "usd": round(m["usd"], 6)} for m in by_model.values()),
            key=lambda m: -(m["input_tokens"] + m["output_tokens"]),
        )
        return out

    @app.get("/chat/threads/{thread_id}/filling")
    def chat_thread_filling(thread_id: str) -> dict[str, Any]:
        """WHAT IS FILLING THIS CHAT (the intelligence plan, release 6): the
        list behind the chat's fullness meter, read from the newest reply's
        own record (``AgentRun.parts_json``, written with the reply's usage
        row since this release). ``reading`` is the Context drop-down's
        shape (``context/breakdown``) in a plain chat's words; ``found``
        false for a chat with no such reply yet (an older chat, a new one).
        Sizes and names only: no text of any part is kept, so none is here.
        Sync def (threadpool): one indexed read."""
        from ...context.filling import for_thread

        return for_thread(d.platform.engine, thread_id)

    @app.put("/chat/threads/{thread_id}")
    def save_chat_thread(thread_id: str, body: dict) -> dict[str, Any]:
        """Upsert a thread (the chat autosaves after every turn). Send
        {messages, title?, persona?, project_id?, setup?}; 'new' as the id
        creates a thread — stamped with the ACTIVE project (the context spine)
        unless the body names one explicitly. ``setup`` ({tools, skill,
        workspace_dir, provider, model}) persists the thread's working
        configuration so reopening it restores how the user works there.

        DAEMON-OWNED threads (v1.136.0 comm threads — ``owner == "daemon"``)
        are server-authoritative over ``messages_json``: the daemon appends
        inbound messages and its own replies atomically, so a client
        ``messages`` write here would clobber that copy → 409. Title /
        persona / project_id / setup edits stay allowed (send the body
        WITHOUT a ``messages`` key). Creation ('new') is unaffected — owner
        defaults to "user". DELETE stays allowed for any thread.

        v1.142.0 adds two server-side responsibilities, both invisible to the
        client (which round-trips unknown message fields verbatim, so no
        dashboard change was needed):

        * every message without an ``at`` is STAMPED with the save time — the
          long-standing shape carried no timestamp at all, which made
          "what did we say in March" unanswerable. Existing ``at`` values are
          never overwritten, so a client that starts sending real per-message
          times immediately wins;
        * the thread is re-indexed for history search inside THIS transaction
          (``db=``), so the transcript and its search docs commit or roll back
          together. The sync is delete-all-then-insert, which is what makes it
          safe for a route that rewrites the whole array on every autosave.

        TWO WINDOWS, ONE THREAD (CL3, v1.232.0): the save is a whole-array
        rewrite, so a browser tab that autosaves a stale copy silently erased
        every turn the desktop window had added since. ``if_updated_at``
        (optional, the ``updated_at`` GET returned) makes the write
        conditional: a row NEWER than the stamp answers 409 and writes
        nothing, and the client refetches, appends its own new bubbles onto
        the server's array and saves again. Omitting the stamp keeps the old
        unconditional contract for older clients. The response carries the
        new ``updated_at`` so the next save can hand it back.
        """
        from datetime import datetime, timedelta, timezone

        from ...core.db import search_index
        from ...core.ids import utcnow as _now
        from ...core.models import ChatThreadRecord, is_build_thread

        msgs = body.get("messages")
        raw_setup = body.get("setup")
        if "setup" in body and raw_setup is not None and not isinstance(raw_setup, dict):
            raise HTTPException(status_code=400, detail="setup must be an object")
        expected: datetime | None = None
        stamp_in = body.get("if_updated_at")
        if stamp_in not in (None, ""):
            try:
                expected = datetime.fromisoformat(str(stamp_in))
            except ValueError:
                raise HTTPException(
                    status_code=400, detail="if_updated_at must be an ISO timestamp",
                )
            if expected.tzinfo is not None:  # the row is stored naive UTC
                expected = expected.astimezone(timezone.utc).replace(tzinfo=None)
        from ..chat_append import (
            MAX_MESSAGES as _LIVE_MAX,
            ensure_older_table,
            keep_older,
            leaving_live_window,
            one_reply_per_turn,
            reply_turn_ids,
        )

        saved_turns: set[str] = set()
        run_lines: "tuple[list, str] | None" = None

        # v1.499.3: before the transaction (a CREATE inside it would wait on it).
        older_ok = ensure_older_table(d.platform.engine)
        with _THREAD_SAVE_LOCK, session_scope(d.platform.engine) as db:
            r = None if thread_id == "new" else db.get(ChatThreadRecord, thread_id)
            if r is not None and expected is not None and r.updated_at is not None:
                stored = r.updated_at
                if stored.tzinfo is not None:
                    stored = stored.astimezone(timezone.utc).replace(tzinfo=None)
                if stored > expected:
                    raise HTTPException(
                        status_code=409,
                        detail="This conversation was updated from another window"
                        " — reloading it before saving.",
                    )
            # v1.367.0 (IJ harness Phase 4): an IJ harness session has ONE
            # writer — the daemon (its turns append the question and the
            # reply) and the /build routes (title, setup, mode). A chat page
            # saving over it would be a second writer, and this route is the
            # only door that could turn it into a chat; neither happens.
            if r is not None and is_build_thread(r):
                raise HTTPException(
                    status_code=409,
                    detail="This is a coding session — change it in Chat › Code.",
                )
            # getattr-read (defaults "user") so the guard works even before
            # the additive owner column lands — no import-order coupling.
            daemon_owned = r is not None and getattr(r, "owner", "user") == "daemon"
            if daemon_owned and "messages" in body:
                raise HTTPException(
                    status_code=409,
                    detail="This thread is managed by a messaging destination"
                    " — reply from the thread instead.",
                )
            # User-owned threads keep the long-standing contract: messages is
            # REQUIRED (the autosave always sends it). Daemon-owned metadata
            # edits are the one path allowed to omit it.
            if not daemon_owned and not isinstance(msgs, list):
                raise HTTPException(status_code=400, detail="messages list required")
            if r is None:
                r = ChatThreadRecord()
            # Auto-title from the first user message when none is set.
            title = (body.get("title") or r.title or "").strip()
            if not title:
                first = next(
                    (m.get("content", "") for m in (msgs or [])
                     if m.get("role") == "user"),
                    "",
                )
                title = (first[:48] + ("…" if len(first) > 48 else "")) or "New chat"
            r.title = title
            r.persona = str(body.get("persona") or r.persona or "")
            # A thread is tagged to a project ONLY when saved with an explicit
            # project_id (the in-project chat does this). Threads from the main
            # chat stay project-agnostic — no leaking the globally-active one.
            if "project_id" in body:  # explicit tag (or explicit null to clear)
                r.project_id = body.get("project_id") or None
            # Setup persists ONLY when the body carries the key — a plain
            # autosave (messages-only PUT) never clobbers a stored setup; an
            # explicit null clears it (same contract as project_id above).
            if "setup" in body:
                # v1.428.0: the page never clears a chat's Local only hold
                # (it does not know of it): the stored holds ride along.
                from ...providers.egress import HOLDS_KEY, clean_holds

                try:
                    kept_holds = clean_holds(json.loads(r.setup_json or "{}").get(HOLDS_KEY))
                except (ValueError, AttributeError):
                    kept_holds = []
                if kept_holds:
                    merged = dict(raw_setup) if isinstance(raw_setup, dict) else {}
                    merged[HOLDS_KEY] = clean_holds([*kept_holds, *(merged.get(HOLDS_KEY) or [])])
                    raw_setup = merged
                new_setup = _clean_setup(raw_setup)
                from ...phone.context import from_phone

                from ...providers.egress import setup_local_only_or_unread

                if from_phone() and setup_local_only_or_unread(r.setup_json) and not _setup_local_only(new_setup):
                    # Next leaps 11-a: a chat's Local only is turned off on
                    # the PC, never from a paired phone (on is allowed).
                    # H-17: a stored setup that cannot be parsed counts as
                    # Local only here (fail closed): the phone's save never
                    # makes such a chat an ordinary one.
                    raise HTTPException(status_code=403, detail=PHONE_LOCAL_ONLY_WORDS)
                # Only the PC's page says the person turned it off (11-a: never
                # from a paired phone, whatever its body says). A second guard:
                # H-17's 403 above already refuses every phone save that would
                # turn a setup that cannot be read off, so this term decides
                # nothing today and no test can see it alone.
                turned_off = (isinstance(body.get("setup"), dict)
                              and body["setup"].get("local_only_turned_off") is True and not from_phone())
                if _setup_unread(r.setup_json) and not _setup_local_only(new_setup) and not turned_off:
                    # H-18: a setup that could not be read stays Local only
                    # (the page was served it so) unless the person turned
                    # Local only off on the page; a save of anything else in
                    # that chat's setup, or a clear, never makes it ordinary.
                    new_setup = _kept_local_only(new_setup)
                r.setup_json = new_setup
            kept: list = []
            if not daemon_owned:
                # v1.499.3: the newest _LIVE_MAX stay LIVE (what the page
                # loads and sends back), and what a save pushes out of that
                # window MOVES to the chat's older messages in this same
                # transaction — it used to be deleted ("msgs[-200:]") while
                # the compaction header told the model the whole transcript
                # was still stored. When they cannot be kept, they stay live.
                # Third plan G6 (CS2): ONE reply per turn — two windows that
                # both followed a turn, or the daemon's own line beside the
                # page's, keep one (the page's; between two of the page's, the
                # later). Nothing without a ``turnId`` and no question is ever
                # dropped; with no ``turnId`` it is the very same list.
                kept = list(one_reply_per_turn(list(msgs)))
                saved_turns = reply_turn_ids(kept)
                # Idea 30-c: a run's line the page composed with its figures
                # linked: the rows it links are given this chat after the save.
                from ...agents.outcome import has_linked_run_line

                if has_linked_run_line(kept):
                    run_lines = (list(kept), r.messages_json or "[]")
                if len(kept) > _LIVE_MAX and older_ok:
                    try:
                        stored_live = json.loads(r.messages_json or "[]")
                    except Exception:  # noqa: BLE001 — a corrupt blob: nothing to align on
                        stored_live = []
                    _first_stamp = _now().isoformat()
                    for m in kept[: len(kept) - _LIVE_MAX]:
                        if isinstance(m, dict) and not m.get("at"):
                            m["at"] = _first_stamp
                    try:
                        keep_older(
                            db, r,
                            leaving_live_window(
                                stored_live if isinstance(stored_live, list) else [],
                                kept, _LIVE_MAX,
                            ),
                            engine=d.platform.engine,
                        )
                        kept = kept[-_LIVE_MAX:]
                    except Exception:  # noqa: BLE001 — logged there; kept live instead
                        pass
                # Server-side `at`: stamp only what has none. The client passes
                # unknown fields straight back, so a stamp written here survives
                # every later autosave untouched — ONCE the client has seen it.
                # KNOWN LIMITATION (pinned by
                # tests/test_search_sync.py::test_a_live_thread_restamps_until_it_is_reopened):
                # a message typed in the CURRENT session lives in the dashboard's
                # in-memory array with no `at`, so each autosave re-stamps it.
                # The stored time therefore means "this thread's last activity"
                # until the thread is reopened, at which point it freezes.
                # Monotonic and bounded, and the fix is one line of dashboard —
                # stamp at compose time client-side; the guard below already
                # yields to any client-supplied value.
                stamp = _now().isoformat()
                for m in kept:
                    if isinstance(m, dict) and not m.get("at"):
                        m["at"] = stamp
                r.messages_json = json.dumps(kept)
            else:
                # Metadata-only edit on a daemon-owned thread (a rename, a
                # project (un)tag). The transcript is the comm store's, but the
                # docs carry the title + project_id, so re-index from the
                # STORED copy or the index would keep serving the old label /
                # leak into the wrong project filter.
                try:
                    stored = json.loads(r.messages_json or "[]")
                    kept = stored if isinstance(stored, list) else []
                except Exception:  # noqa: BLE001 — a corrupt blob just skips
                    kept = []
            # The stamp is the stale-window check's version (v1.326.0): it must
            # MOVE on every save. Windows' clock ticks every 15.6 ms, so two
            # saves inside one tick got the same stamp and a stale copy's
            # if_updated_at then passed the check.
            new_stamp = _now()
            prev_stamp = r.updated_at
            if prev_stamp is not None:
                # Compare as naive UTC (the row is stored naive; _now is aware).
                if prev_stamp.tzinfo is not None:
                    prev_stamp = prev_stamp.astimezone(timezone.utc).replace(tzinfo=None)
                if new_stamp.astimezone(timezone.utc).replace(tzinfo=None) <= prev_stamp:
                    new_stamp = (prev_stamp + timedelta(microseconds=1)).replace(
                        tzinfo=timezone.utc,
                    )
            r.updated_at = new_stamp
            db.add(r)
            # NOTE: deliberately NO ``db.flush()`` here. There is no foreign key
            # from a doc back to the thread (``r.id`` is generated in Python), so
            # the flush bought nothing — and it took SQLite's single writer
            # BEFORE the index lock, which is the wrong order: see
            # ``core.db.CONVERSATION_WRITE_LOCK``. The autoflush inside
            # ``sync_thread`` writes the row anyway, just on the safe side of the
            # lock.
            # HISTORY SEARCH: same transaction, same lock — never raises
            # (SearchIndex logs and returns 0), guarded anyway so an index
            # regression can never cost the user a saved conversation.
            try:
                index = search_index(d.platform.engine)
                if index is not None:
                    index.sync_thread(
                        r.id,
                        "comm" if daemon_owned else "chat",
                        r.title or "",
                        r.project_id or "",
                        kept,
                        db=db,
                    )
            except Exception:  # noqa: BLE001 — a save must never fail on search
                log.warning("history-search sync failed for thread %s", r.id,
                            exc_info=True)
            db.commit()
            db.refresh(r)
        # Third plan G6: the replies this save holds (at the top level or in a
        # fork) have reached their chat — their turns are never written home
        # again, whatever this chat's array looks like later (a Continue
        # merges a reply into the next and keeps only the newest turn's name).
        if saved_turns:
            _durable.mark_home(d.platform.engine, saved_turns)
        if run_lines is not None:
            # Idea 30-c: the links of a run's line the page composed last as
            # long as this chat (never raises; off the loop: a sync route).
            from ...agents.outcome import home_saved_run_lines

            home_saved_run_lines(d.platform.engine, r.id, *run_lines)
        return {
            "id": r.id, "title": r.title, "project_id": r.project_id,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }

    @app.delete("/chat/threads/{thread_id}")
    def delete_chat_thread(thread_id: str) -> dict[str, Any]:
        """Delete a thread AND its history-search docs, in one transaction.

        The index has no foreign key back to the thread row (deliberately — see
        ``search/index.py``), so a delete that skipped this would leave the
        transcript searchable forever: "delete" has to mean deleted.

        v1.367.0: deleting an IJ harness session also stops the programs it
        started (:func:`delete_thread`), and one still answering is refused
        exactly as ``DELETE /build/sessions/{id}`` refuses it — this door
        must not be the way around that 409."""
        from ...core.models import ChatThreadRecord, is_build_thread
        from .build import RUNNING_SENTENCE

        with session_scope(d.platform.engine) as db:
            row = db.get(ChatThreadRecord, thread_id)
            build = row is not None and is_build_thread(row)
        if build and RUNNING_REPLY in _running_for(thread_id):
            raise HTTPException(status_code=409, detail=RUNNING_SENTENCE)
        if not delete_thread(d.platform.engine, thread_id):
            raise HTTPException(status_code=404, detail="no such thread")
        return {"deleted": thread_id}

    def _set_archived(thread_id: str, archive: bool) -> dict[str, Any] | None:
        return set_thread_archived(d.platform.engine, thread_id, archive)

    @app.post("/chat/threads/{thread_id}/archive")
    async def archive_chat_thread(
        thread_id: str, body: ChatArchiveBody | None = None,
    ) -> Any:
        """Archive a chat: hide it from the chat list, keep all of it (v1.328.0).

        IF THE CHAT IS RUNNING SOMETHING — a reply in progress, a question
        waiting for the user (the live turn registry, v1.327.0) — the answer
        is 409 with one plain sentence in ``detail`` and the list in
        ``running``, and nothing changes: archiving must never quietly leave
        work running in a chat the user can no longer see. ``{"stop": true}``
        stops those turns first with the SAME stop the Stop button sends
        (``TurnHandle.stop``), waits up to ``ARCHIVE_STOP_GRACE_S`` for them
        to end, then archives and reports ``stopped``. What could not be
        stopped from here (the phone's lane, a turn with no name, a tool still
        finishing) is archived anyway and NAMED in ``still_running`` with a
        ``note`` — never claimed as stopped.

        A daemon-owned (phone) chat can be archived too: it is only hidden.
        Async because it may wait; every database touch is off the loop.

        v1.367.0: the body is :func:`archive_thread`, shared with Build's
        session archive (the same rules, the same 409)."""
        return await archive_thread(
            d.platform.engine, thread_id, bool(body is not None and body.stop)
        )

    @app.post("/chat/threads/{thread_id}/unarchive")
    def unarchive_chat_thread(thread_id: str) -> dict[str, Any]:
        """Bring an archived chat back into the chat list (v1.328.0)."""
        out = _set_archived(thread_id, False)
        if out is None:
            raise HTTPException(status_code=404, detail="no such thread")
        return out

    @app.post("/chat/threads/{thread_id}/share")
    async def share_chat_thread(thread_id: str, body: ChatShareBody) -> dict[str, Any]:
        """Render a saved thread for sharing: ``mode`` full (verbatim
        transcript) or compact (a faithful digest via the one-shot LLM path),
        as markdown or a self-contained HTML page. Returns the text — the
        dashboard copies/downloads it; the daemon never publishes anything.

        LOCAL ONLY (v1.332.0): a local-only chat's digest is written by a
        model on this network (:func:`_local_one_shot_pick`), under the
        scope; with none, 409 in the local-only shape."""
        on, setup, unread = await _thread_scope_for(d, thread_id, body)
        with _egress.local_only_scope(on, unread=unread):
            return await _share_chat_thread(thread_id, body, on, setup)

    async def _share_chat_thread(
        thread_id: str, body: ChatShareBody, local_only: bool = False, setup: str = ""
    ) -> dict[str, Any]:
        from ...core.models import ChatThreadRecord, is_build_thread

        mode = (body.mode or "full").strip().lower()
        fmt = (body.format or "markdown").strip().lower()
        if mode not in ("full", "compact"):
            raise HTTPException(status_code=400, detail="mode must be 'full' or 'compact'")
        if fmt not in ("markdown", "html"):
            raise HTTPException(status_code=400, detail="format must be 'markdown' or 'html'")

        def _load_share_thread():
            with session_scope(d.platform.engine) as db:
                return db.get(ChatThreadRecord, thread_id)

        r = await asyncio.to_thread(_load_share_thread)
        # v1.367.0: Chat's share renders CHATS; an IJ harness session is not
        # one (it never shows in Chat), so it is not found here either.
        if r is None or is_build_thread(r):
            raise HTTPException(status_code=404, detail="no such thread")
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001
            msgs = []
        if not msgs:
            raise HTTPException(status_code=400, detail="this thread has no messages to share")
        title = (r.title or "Chat").strip() or "Chat"
        transcript = _share_transcript(title, r.persona or "", r.updated_at, msgs)

        used_provider = None
        if mode == "compact":
            from ...providers.adapters.base import LLMMessage
            from ...providers.adapters.mock import MockLLMAdapter

            provider = body.provider or d.platform.config.default_provider
            model = body.model or d.platform.config.default_model
            if local_only:
                provider, model = _local_pick_or_refuse(d.platform, provider, model, setup)
            try:
                adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=_model_unusable(d.platform, provider, exc))
            # A mock adapter would FABRICATE a digest of a real conversation —
            # never acceptable here (unlike the workflow builder's offline
            # demo). Route to the strongest REAL provider instead; with none
            # connected, refuse honestly. Checking the resolved adapter — not
            # the provider name — keeps a working adapter injected by tests on
            # the normal path.
            if isinstance(adapter, MockLLMAdapter):
                adapter, provider = await asyncio.to_thread(d._failover_adapter, "mock")
                if adapter is None:
                    raise HTTPException(
                        status_code=400,
                        detail="connect a model on the Connections page to compact chats"
                        " — the full transcript works offline"
                        # v1.424.0 review (D1): names a key left out by the rule.
                        + (getattr(d, "_paid_only_note", None) or (lambda: ""))(),
                    )
            clipped = transcript
            if len(clipped) > _SHARE_COMPACT_INPUT:
                head, tail = _SHARE_COMPACT_INPUT // 3, _SHARE_COMPACT_INPUT * 2 // 3
                clipped = (
                    clipped[:head]
                    + "\n\n[… middle of the conversation omitted for length —"
                    " say so in the digest …]\n\n"
                    + clipped[-tail:]
                )
            system = (
                "You compact chat transcripts for sharing. Produce a faithful,"
                " self-contained digest in markdown: one opening paragraph of what"
                " the conversation was about, a '## Key points' bullet list"
                " (decisions, answers, figures, links — keep exact numbers, names"
                " and code identifiers as written), and '## Where it landed' with"
                " the outcome / next steps. NEVER invent content that is not in"
                " the transcript; if the transcript notes an omitted middle, say"
                " the digest covers the shared parts. No preamble, no sign-off."
            )
            try:
                resp, used_provider, _m = await d._one_shot_complete(
                    provider, adapter, system=system,
                    messages=[LLMMessage(role="user", content=clipped)],
                )
            except (HTTPException, _egress.LocalOnlyRefused):
                raise
            except Exception as exc:  # noqa: BLE001 — honest failure, no fabrication
                from ...core.failures import plain_failure
                from ...detections.redact import mask as _redact_mask

                detail = plain_failure("The model could not compact this chat. Try again.", exc)
                detail = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s?#]+@", r"\1***@", detail)
                detail = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s?#]+)\?[^\s#\"')>]+", r"\1?***", detail)
                raise HTTPException(status_code=502, detail=_redact_mask(detail))
            digest = (resp.text or "").strip()
            if not digest:
                raise HTTPException(
                    status_code=422, detail="the model returned an empty digest — try again"
                )
            content = (
                f"# {title} — compacted\n\n"
                f"_A digest of {len(msgs)} messages · shared from Iron Jarvis_\n\n"
                f"{digest}\n"
            )
        else:
            content = transcript

        if fmt == "html":
            from ...documents.writers import html_page

            content = html_page(content, title=title)
        out: dict[str, Any] = {
            "content": content, "mode": mode, "format": fmt,
            "title": title, "messages": len(msgs),
        }
        if used_provider:
            out["provider"] = used_provider
        return out

    @app.post("/chat/threads/{thread_id}/remember")
    async def remember_chat_thread(
        thread_id: str, body: ChatRememberBody
    ) -> dict[str, Any]:
        """Commit a saved thread to LONG-TERM MEMORY. ``mode`` distill = a
        faithful one-shot distillation of what is worth remembering; full =
        the verbatim transcript. With no real model connected, distill falls
        back to an honest verbatim excerpt — a mock must never fabricate a
        "memory" of a real conversation. ``source`` targets any registered
        LTM store (the default brain, an MCP-served brain, Notion, …).

        LOCAL ONLY (v1.332.0): a local-only chat is distilled by a model on
        this network (:func:`_local_one_shot_pick`), under the scope; with
        none it keeps the verbatim excerpt (``memory/commit``), never a 409.
        Where the memory is WRITTEN is the user's own pick of ``source``."""
        on, setup, unread = await _thread_scope_for(d, thread_id, body)
        with _egress.local_only_scope(on, unread=unread):
            return await _remember_chat_thread(thread_id, body, on, setup)

    async def _remember_chat_thread(
        thread_id: str, body: ChatRememberBody, local_only: bool = False, setup: str = ""
    ) -> dict[str, Any]:
        from ...core.models import ChatThreadRecord

        mode = (body.mode or "distill").strip().lower()
        if mode not in ("distill", "full"):
            raise HTTPException(status_code=400, detail="mode must be 'distill' or 'full'")

        def _load_remember_thread():
            with session_scope(d.platform.engine) as db:
                return db.get(ChatThreadRecord, thread_id)

        r = await asyncio.to_thread(_load_remember_thread)
        if r is None:
            raise HTTPException(status_code=404, detail="no such thread")
        _refuse_build_session(r)
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001
            msgs = []
        if not msgs:
            raise HTTPException(
                status_code=400, detail="this thread has no messages to remember"
            )
        ltm = d.platform.ltm
        src = (body.source or "").strip() or ltm.default_source()
        if not src or ltm.get(src) is None:
            raise HTTPException(status_code=400, detail=f"no such memory base: {src}")
        if local_only and not _egress.ltm_connector_is_local(ltm.get(src)):
            # v1.428.0 review: a local-only chat (or one held Local only after
            # it read Microsoft 365) is never written to a memory base off
            # this PC — the transcript may quote the mail.
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This chat is local only, so nothing was written to {src}: "
                    "that memory base is not on this PC. Choose a memory base on this PC."
                ),
            )
        title = (r.title or "Chat").strip() or "Chat"
        transcript = _share_transcript(title, r.persona or "", r.updated_at, msgs)

        # THE LADDER IS SHARED (v1.185.0). It used to live right here, inline in
        # this closure, which is precisely why the round table could not call it
        # and grew a second copy instead. See ``memory/commit.py``.
        _rp, _rm = body.provider or "", body.model or ""
        if local_only:
            _pick = _local_one_shot_pick(
                d.platform, _rp or d.platform.config.default_provider, _rm, setup
            )
            if _pick is not None:
                _rp, _rm = _pick
        outcome = await _commit.distill_or_excerpt(
            d,
            transcript=transcript,
            mode=mode,
            system=CHAT_DISTILL_SYSTEM,
            subject="conversation",
            provider=_rp,
            model=_rm,
        )
        content_body = outcome.body
        distilled = outcome.distilled
        used_provider = outcome.provider
        note = outcome.note

        stamp = ""
        try:
            stamp = r.updated_at.strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            stamp = ""
        header = (
            f"_Committed from the chat “{title}”"
            f" ({len(msgs)} messages{', ' + stamp if stamp else ''})._\n\n"
        )
        from ...detections.redact import mask as _redact_mask

        def _mask_exc_text(err: BaseException) -> str:
            raw_err = str(err)
            scrubbed = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s?#]+@", r"\1***@", raw_err)
            scrubbed = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s?#]+)\?[^\s#\"')>]+", r"\1?***", scrubbed)
            return str(_redact_mask(scrubbed))

        note_title = str(_redact_mask(f"Chat: {title}"))
        content = str(_redact_mask(header + content_body + f"\n\n---\nthread: {thread_id}"))
        try:
            ref = await asyncio.to_thread(ltm.append, note_title, content, source=src)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_mask_exc_text(exc))
        except Exception as exc:  # noqa: BLE001 — surface an append failure honestly
            raise HTTPException(
                status_code=422, detail=f"could not write to '{src}': {_mask_exc_text(exc)}"
            )
        out: dict[str, Any] = {
            "ok": True, "ref": ref, "source": src, "distilled": distilled,
            "title": note_title, "messages": len(msgs),
        }
        if used_provider and distilled:
            out["provider"] = used_provider
        if note:
            out["note"] = note
        return out

    @app.post("/chat/threads/{thread_id}/crystallize")
    async def crystallize_chat_thread(
        thread_id: str, body: ChatCrystallizeBody
    ) -> dict[str, Any]:
        """Turn a saved thread into a reusable workflow DRAFT (v1.120.0).

        Reads the transcript (message text + per-message tool names — the
        maximum storage keeps) and asks a one-shot model to GENERALIZE what
        happened into 2-6 ordered steps: one-off specifics become parameters,
        so the workflow works next time too. Returns the draft; nothing is
        saved — the card's Save button decides (suggest-don't-act). Unlike
        /remember there is no verbatim fallback: a fabricated workflow from a
        mock model would be worse than none, so offline → an honest 400.

        LOCAL ONLY (v1.332.0): a local-only chat's draft is written by a
        model on this network (:func:`_local_one_shot_pick`), under the
        scope; with none, 409 in the local-only shape."""
        on, setup, unread = await _thread_scope_for(d, thread_id, body)
        with _egress.local_only_scope(on, unread=unread):
            return await _crystallize_chat_thread(thread_id, body, on, setup)

    async def _crystallize_chat_thread(
        thread_id: str, body: ChatCrystallizeBody, local_only: bool = False, setup: str = ""
    ) -> dict[str, Any]:
        from ...core.models import ChatThreadRecord
        from ...providers.adapters.base import LLMMessage
        from ...providers.adapters.mock import MockLLMAdapter

        def _load_crystallize_thread():
            with session_scope(d.platform.engine) as db:
                return db.get(ChatThreadRecord, thread_id)

        r = await asyncio.to_thread(_load_crystallize_thread)
        if r is None:
            raise HTTPException(status_code=404, detail="no such thread")
        _refuse_build_session(r)
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001
            msgs = []
        if not msgs:
            raise HTTPException(
                status_code=400, detail="this thread has no messages to turn into a workflow"
            )

        provider = body.provider or d.platform.config.default_provider
        model = body.model or d.platform.config.default_model
        if local_only:
            provider, model = _local_pick_or_refuse(d.platform, provider, model, setup)
        try:
            adapter = await asyncio.to_thread(d.platform.providers.get, provider, model)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=_model_unusable(d.platform, provider, exc))
        if isinstance(adapter, MockLLMAdapter):
            adapter, provider = await asyncio.to_thread(d._failover_adapter, "mock")
            if adapter is None:
                raise HTTPException(
                    status_code=400,
                    detail="connect a model on the Connections page to turn chats into workflows"
                    # v1.424.0 review (D1): names a key left out by the rule.
                    + (getattr(d, "_paid_only_note", None) or (lambda: ""))(),
                )

        title = (r.title or "Chat").strip() or "Chat"
        transcript = _share_transcript(title, r.persona or "", r.updated_at, msgs)
        if len(transcript) > _REMEMBER_INPUT:
            head, tail = _REMEMBER_INPUT // 3, _REMEMBER_INPUT * 2 // 3
            transcript = (
                transcript[:head]
                + "\n\n[… middle of the conversation omitted for length …]\n\n"
                + transcript[-tail:]
            )
        system = (
            "You turn a finished chat conversation into a REUSABLE Iron Jarvis "
            "workflow: the repeatable process behind what actually happened. "
            "GENERALIZE — replace one-off specifics (a particular file name, "
            "date, client) with role words ('the provided file', 'this week') "
            "so the workflow works next time too. Base the steps ONLY on what "
            "the conversation actually did or clearly set out to do; never "
            "invent work that didn't happen. Respond with ONLY a JSON object "
            "(no prose, no code fence) of the exact shape: "
            '{"name": "kebab-case-name", "description": "one line", '
            '"steps": [{"name": "Step name", "agent": "builder", "task": '
            '"a clear instruction for this step", "tool": null}]}. '
            "agent MUST be one of: builder, planner, researcher, reviewer, "
            "supervisor. Prefer 2-6 steps."
        )
        try:
            resp, used_provider, _m = await d._one_shot_complete(
                provider, adapter, system=system,
                messages=[LLMMessage(role="user", content=transcript)],
            )
        except (HTTPException, _egress.LocalOnlyRefused):
            # _one_shot_complete raises CLEAN typed errors (429 etc.); a
            # local-only refusal keeps its own 409 shape (v1.332.0).
            raise
        except Exception as exc:  # noqa: BLE001 — honest failure, no fabrication
            from ...detections.redact import mask as _redact_mask

            raw_err = str(exc)
            scrubbed = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s?#]+@", r"\1***@", raw_err)
            scrubbed = _re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s?#]+)\?[^\s#\"')>]+", r"\1?***", scrubbed)
            raise HTTPException(
                status_code=502, detail=f"the model failed: {_redact_mask(scrubbed)}"
            )
        from ..app import _extract_workflow_json

        try:
            wf = _extract_workflow_json(resp.text or "")
        except Exception:  # noqa: BLE001
            wf = {}
        draft = _sanitize_draft(wf if isinstance(wf, dict) else None)
        if draft is None:
            raise HTTPException(
                status_code=422,
                detail="the model did not return a usable workflow — try again",
            )
        # The thread's project rides along so a Save can pin the workflow.
        return {
            **draft,
            "project_id": r.project_id or None,
            "thread": thread_id,
            "provider": used_provider,
        }

    def _persona_store():
        from ...personas import PersonaStore

        return PersonaStore(d.platform.engine)

    @app.get("/chat/personas")
    def chat_personas() -> dict[str, Any]:
        """Every persona — built-ins (with any user override applied) + the user's
        own — each fully editable, carrying its title + prompt."""
        from ...personas import merged

        return {"personas": merged(_persona_store(), d._PERSONAS)}

    @app.put("/chat/personas/{name}")
    def save_persona(name: str, body: PersonaSaveBody) -> dict[str, Any]:
        """Create or update a persona under ``name`` (a built-in name → an
        override; a new name → a new persona). The saved version wins next time."""
        from ...personas import PersonaError, save_persona_record

        # v1.438.0: the body lives in personas.store (chat's persona_update
        # takes the same path).
        try:
            return save_persona_record(
                d.platform.engine, d._PERSONAS, name,
                title=body.title, description=body.description, prompt=body.prompt,
            )
        except PersonaError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/chat/personas")
    def create_persona(body: PersonaCreateBody) -> dict[str, Any]:
        """Create a NEW persona; its id is slugified from ``name`` or ``title``."""
        from ...personas import PersonaError, create_persona_record

        # v1.438.0: the body lives in personas.store (chat's persona_create).
        try:
            return create_persona_record(
                d.platform.engine, d._PERSONAS,
                name=body.name, title=body.title, description=body.description, prompt=body.prompt,
            )
        except PersonaError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.delete("/chat/personas/{name}")
    def delete_persona(name: str) -> dict[str, Any]:
        """Remove a saved persona — reverts a built-in to its default, or deletes
        a custom one. 404 only when the name is neither saved nor a built-in."""
        from ...personas import delete_persona_record
        from ...personas.store import slugify as _persona_slug
        from ...settings import page_records as _pr

        # v1.504.0 (north-star plan 4.8): recorded with its Undo, the way
        # chat's persona_delete is (the same "persona" snapshot of the
        # user's own saved row; a built-in with no saved version has none,
        # and removing nothing records nothing).
        slug = _persona_slug(name)
        prior = _pr.snapshot(d.platform, "persona", slug)
        # v1.438.0: the body lives in personas.store (chat's persona_delete).
        try:
            out = delete_persona_record(d.platform.engine, d._PERSONAS, name)
        except KeyError:
            raise HTTPException(status_code=404, detail="no such persona") from None
        action_id = ""
        if prior is not None:
            title = str(prior.get("title") or slug)
            action_id = _pr.journal_removal(
                d.platform, tool="persona_delete", record="persona", name=slug, prior=prior,
                summary=f"Removed the persona “{title[:120]}”.",
                extra={"after": None},
            )
        return {**out, "action_id": action_id}

    @app.post("/chat/compact")
    async def chat_compact(body: ChatCompactBody) -> dict[str, Any]:
        """Compact this conversation because the USER asked (the 70% offer).

        LOCAL ONLY (v1.332.0): a local-only chat (``body.local_only`` or the
        saved chat ``body.thread_id`` says so) is compacted under the scope:
        a model off this network is refused with the 409 local-only shape.
        """
        # H-14 review: a chat whose switch could not be read is compacted
        # Local only too, and its refusal says so (``unread``).
        _read = await _egress.effective_local_only_read(
            d.platform.engine, getattr(body, "local_only", False),
            getattr(body, "thread_id", ""),
        )
        on, unread = _read is not False, _read is None
        # THE CHAT'S ACCOUNT (v1.424.0 review): a chat put on one Iron-Proxy
        # account is summarized on THAT account (the turn's rule,
        # ``chat_turn.account_pin_for``: the pin, or a 409 in words before
        # any call) — never on Iron-Proxy's first free account. No account
        # named: exactly as before (nothing armed).
        pin = await _chat_turn.account_pin_for(d.platform, body)
        if pin is None:
            with _egress.local_only_scope(on, unread=unread):
                return await _chat_compact(body)
        from ...iron_proxy.pin import reset_pin, set_pin

        token = set_pin(pin)
        try:
            with _egress.local_only_scope(on, unread=unread):
                return await _chat_compact(body)
        finally:
            reset_pin(token)

    async def _chat_compact(body: ChatCompactBody) -> dict[str, Any]:
        """The compaction itself (see :func:`chat_compact`).

        Returns the summary itself, not just a receipt: the user is agreeing to
        let a paraphrase stand in for their own words in every later turn, so
        they get to read what it says. ``stripped_claims`` is the honest half of
        that — the things the model wrote that the record would not corroborate
        and which were therefore removed.
        """
        from ...context import compaction as _C
        from ..chat_turn import _compaction_store, _context_window

        msgs = list(body.messages or [])
        if len(msgs) <= _C.KEEP_RECENT + _C.MIN_COVERED:
            raise HTTPException(
                status_code=400,
                detail="not enough conversation to compact yet",
            )

        provider = (body.provider or "").strip()
        model = (body.model or "").strip()
        covered = msgs[: len(msgs) - _C.KEEP_RECENT]
        pairs = [
            (getattr(m, "role", "user") or "user", getattr(m, "content", "") or "")
            for m in covered
        ]
        key = _C.prefix_key([f"{r}\x1e{t}" for r, t in pairs])
        # v1.499.3: the cache's table build and read run off the loop.
        store = await asyncio.to_thread(_compaction_store, d.platform)

        cached = await asyncio.to_thread(store.get, key)
        if cached is not None and cached.summary.strip():
            return {
                "ok": True,
                "cached": True,
                "covers": cached.covers,
                "stripped": cached.stripped,
                # ADDITIVE (v1.169.0): the fresh path always returned the
                # claims; the cached path silently dropped them, so clicking
                # Compact twice LOST the honest half of the receipt.
                "stripped_claims": cached.claims(),
                "summary": cached.summary,
                "provider": cached.provider,
                "model": cached.model,
                "trigger": cached.trigger,
            }

        complete = None
        try:
            complete = d._compaction_complete(provider, model)
        except _egress.LocalOnlyRefused:
            raise  # v1.332.0: the 409 local-only shape, never "no real model"
        except Exception:  # noqa: BLE001 — classified as "no real model" below
            complete = None
        if complete is None:
            # The honest-mock rule: a fabricated summary would be read back as
            # an authoritative account of the conversation on every later turn.
            raise HTTPException(
                status_code=400,
                detail=(
                    "compaction needs a real model — connect a provider, or let "
                    "the deterministic recap keep handling overflow"
                ),
            )

        out = await _C.compact_messages(pairs, complete=complete, trigger="manual")
        # v1.516.0 (second review L3): the Compact button's summary is a paid
        # call of this chat too — on its usage row, kept or not (lock-step
        # with the automatic one in `_apply_compaction`).
        await _chat_turn.bill_summary(
            d, complete, out, thread_id=str(body.thread_id or ""),
            provider=provider, model=model,
        )
        if not out.ok:
            raise HTTPException(
                status_code=502,
                detail=(
                    "nothing in the summary could be corroborated against the "
                    "transcript"
                    if out.stripped
                    else "the model returned no summary"
                ),
            )
        await asyncio.to_thread(
            store.put,
            key,
            summary=out.summary,
            covers=len(covered),
            stripped=out.stripped,
            # v1.169.0: persist the claims TEXT, not just the count, so the
            # inspect route (GET /chat/threads/{id}/compaction) can show what
            # was removed after the creating response is gone.
            stripped_claims=out.stripped_claims,
            trigger="manual",
            provider=out.provider,
            model=out.model,
        )
        window = _context_window(d, provider, model)
        return {
            "ok": True,
            "cached": False,
            "covers": len(covered),
            "stripped": out.stripped,
            "stripped_claims": out.stripped_claims,
            "summary": out.summary,
            "provider": out.provider,
            "model": out.model,
            "trigger": "manual",
            "window": window,
        }

    @app.post("/chat")
    async def chat_complete(body: ChatBody, request: Request) -> dict[str, Any]:
        """One conversational turn: full history in -> one reply out.

        Thin wrapper over :func:`iron_jarvis.daemon.chat_turn.run_chat_turn`
        (the turn was extracted VERBATIM in v1.136.0 so headless callers --
        the comm inbound poller, the desktop reply fan-out -- run the SAME
        engine). Persona resolution stays PersonaStore(platform.engine)-backed
        inside the service; the builtin defaults ride in as ``d._PERSONAS``.
        The service raises HTTPException (404 unknown skill, 400 empty
        messages, 502 router/tool failure) and FastAPI surfaces it here
        unchanged -- exactly the responses this route always returned.
        """
        # Next leaps 45-c: a sign-in started by this turn's tool returns to
        # the port this request came in on. MIRROR NOTE (lock-step): the
        # stream route below notes it too.
        _note_served_port(request)
        # v1.249.0 (R-02): a reply being written is work an update must warn
        # about, and it has no Session row to be counted by (it runs as
        # session id "chat") — so /system/activity counts it through here.
        with CHAT_INFLIGHT.track():
            # v1.305.0: the dashboard's own route asks for the
            # repeated-correction suggestion (the phone lane never does) —
            # but NOT for a Build pane's turn: PaneChat renders no suggestion
            # line, so a row minted there would be a question nobody sees
            # holding one of the open slots. The pane's lines still count as
            # evidence (they are saved chat threads) for the main chat.
            try:
                return await run_chat_turn(
                    d.platform,
                    d._PERSONAS,
                    body,
                    suggest_preferences=not (body.pane_id or "").strip(),
                )
            except _chat_turn.ChatTurnFailed as exc:
                # v1.354.0 (G28): the same 502 and the same `detail`, with
                # the plain `title` / `fix` / `technical` beside it. MIRROR
                # NOTE (lock-step): the stream lane's error frame.
                return JSONResponse(status_code=502, content=exc.body())

    @app.post("/chat/stream")
    async def chat_stream_route(body: ChatBody, request: Request):
        """Streaming twin of :func:`chat_complete` (FX-01).

        THIN WRAPPER since v1.241.0, exactly as ``POST /chat`` became one in
        v1.136.0 and for the same reason: the turn was lifted OUT of the route
        (:func:`stream_chat_turn`, below) so a caller with no HTTP connection
        can run it. This route's behaviour is UNCHANGED — it injects
        ``request.is_disconnected`` as the stop predicate, which is the exact
        call the loop used to make by hand.

        A NAMED turn (``body.turn_id``) is DAEMON-OWNED since v1.336.0
        (``daemon/durable_turns``): it runs as its own task, this response
        only follows it, and a reload, a closed window or leaving the chat no
        longer ends it — Stop does. A turn id that is already running (or
        just finished) is FOLLOWED, never started twice. Unnamed turns keep
        the connection-bound behaviour above.
        """
        # v1.305.0: the dashboard's route asks for the suggestion; the
        # sidebar (browser/panel.py) and other callers never do, and neither
        # does a Build pane's turn (no line renders there — see POST /chat).
        suggest = not (body.pane_id or "").strip()
        # Next leaps 45-c: lock-step with POST /chat (a sign-in started by
        # this turn's tool returns to the port this request came in on).
        _note_served_port(request)
        turn_id = str(getattr(body, "turn_id", "") or "").strip()
        if turn_id:
            logs = _turn_logs(d)
            # Readiness 12B (G05): the ``X-IJ-Viewer`` header names the chat
            # page following (it says so when it leaves the screen:
            # /chat/turns/{id}/away). Absent: every other follower, as before.
            viewer = _viewer_of(request)
            # v1.499.3: the id is RESERVED before the first await. The check
            # used to be ``logs.get`` here and ``logs.start`` after the
            # awaited preparation, so two sends of one id that both arrived
            # before the first had started BOTH started (the same message
            # answered twice). The check and the reservation below run with
            # no await between them, so on one loop only one send can own an
            # id; a second one waits for the first to start, then follows it.
            while True:
                existing = logs.get(turn_id)
                if existing is not None:
                    return _follow_response(existing.follow(viewer=viewer))
                starting = _STARTING_TURNS.get((id(logs), turn_id))
                if starting is None:
                    break
                # The first send's start (or its failure: then this one tries).
                await asyncio.shield(starting)
            starting = asyncio.get_running_loop().create_future()
            _STARTING_TURNS[(id(logs), turn_id)] = starting
            try:
                holder: dict[str, Any] = {}
                gen = await stream_chat_turn(
                    d.platform,
                    d._PERSONAS,
                    body,
                    should_stop=_durable.stop_predicate(lambda: holder.get("log")),
                    suggest_preferences=suggest,
                )
                lg = logs.start(turn_id, str(getattr(body, "thread_id", "") or "").strip()[:80], gen)
                holder["log"] = lg
                lg.hand_off = _durable._hand_off.plan(d, body)  # G28 (DT1): None for a Build pane's turn
            except BaseException:
                # Third plan G19: refused before it ran (a 400/404 eager
                # check — or the request was dropped while it was prepared,
                # which ran nothing too): a Stop kept for this id is dropped.
                # Fourth plan G27 (DT3): filed as REFUSED, not ended, so a
                # Stop for it answers "stopped, nothing ran" — never "that
                # reply had already finished".
                TURNS.note_refused(turn_id)
                raise
            finally:
                _STARTING_TURNS.pop((id(logs), turn_id), None)
                if not starting.done():
                    starting.set_result(None)
            return _follow_response(lg.follow(viewer=viewer))
        gen = await stream_chat_turn(
            d.platform,
            d._PERSONAS,
            body,
            should_stop=request.is_disconnected,
            suggest_preferences=suggest,
        )
        # v1.246.0: never quiet for long — see HeartbeatStreamingResponse.
        # v1.249.0: and counted while it streams — see ChatReplyStreamingResponse.
        return ChatReplyStreamingResponse(
            gen,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/chat/feedback")
    async def chat_feedback(body: ChatFeedbackBody) -> dict[str, Any]:
        """A 👍 / 👎 on a chat reply (v1.320.0).

        The user's report: the setup checklist said "rate a finished session",
        the rating lived only on an agent run's own page, and Chat — where the
        checklist sent them — had no way to rate anything. A chat turn has no
        Session row, so the rating is stored against ``chat:<thread id>``
        (``chat`` for a conversation not saved yet) through the SAME learning
        engine as a session rating: it counts as teaching (the checklist's
        "Teach it your style"). A bare 👎 is recorded WITHOUT a lesson — it
        does not say what to change. v1.507.0: a 👎's note waits in
        Improvements as a suggestion (``words`` says what became of it); a
        👍's note is still a lesson at once. The reply's text is never stored
        here.
        """
        rating = (body.rating or "").strip().lower()
        if rating not in ("up", "down"):
            raise HTTPException(status_code=422, detail="rating must be 'up' or 'down'")
        comment = (body.comment or "").strip()[:500]
        thread = (body.thread_id or "").strip()[:80]
        # v1.507.0 (north-star plan 7.1): a 👎's note no longer becomes a
        # lesson every prompt carries at once. It waits in Improvements as ONE
        # suggestion in the owner's own words, the reply's chat as evidence
        # (``learning.went_wrong``), and reaches no prompt until kept.
        down_note = rating == "down" and bool(comment)
        fb = await asyncio.to_thread(
            d.platform.learning.record_feedback,
            f"chat:{thread}" if thread else "chat",
            rating,
            comment,
            lesson_on_bare_down=False,
            lesson_on_note=not down_note,
        )
        out: dict[str, Any] = {
            "id": fb.id, "rating": fb.rating, "remembered": bool(comment) and not down_note, "suggested": False,
        }
        if down_note:
            from ...learning import went_wrong

            try:
                row, outcome = await asyncio.to_thread(
                    went_wrong.suggest_from_note, d.platform.engine, thread, comment
                )
            except Exception as exc:  # noqa: BLE001 — the rating is kept either way
                log.warning("thumbs-down note: no suggestion (%s)", type(exc).__name__)
                row, outcome = None, ""
            out["suggested"] = row is not None
            out["words"] = went_wrong.NOTE_WORDS.get(outcome, "Noted.")
            if row is not None:
                out["suggestion_id"] = row.id
                await went_wrong.publish_suggested(d.platform.event_bus, row)
        return out

    @app.post("/chat/turns/{turn_id}/stop")
    async def stop_chat_turn(turn_id: str) -> dict[str, Any]:
        """Stop the running turn named ``turn_id`` — from ANY connection.

        THE SILENT FAILURE THIS PREVENTS: a Stop button that does nothing.
        Before v1.241.0 the only way to stop a streamed turn was to drop the
        HTTP response carrying it, which a second window cannot do and a
        caller that owns no connection at all (a browser side panel, whose
        turn the daemon runs on its behalf) can never do.

        AUTH: the ordinary install bearer, like every other ``/chat/*`` route.
        It is deliberately NOT on any exemption list — ``turn_id`` is a name
        the caller chose, not a credential, and treating it as one would make
        a guessable string sufficient to interrupt somebody's work.

        404 on an unknown or already-finished id, never a silent success: the
        runner pops its own id in a ``finally``, so "I stopped it" from a route
        that stopped nothing would be the exact lie this ship exists to remove.
        A turn that supplied no ``turn_id`` never registered and is therefore
        honestly unknown here.

        HONESTY: Stop ends the answer being generated and prevents the NEXT
        round. v1.422.0 (Wave 2, B2): in a CODING SESSION (a Build reply,
        whose every tool call runs as its own step — ``harness/stall.
        run_step``) every step running when Stop lands is stopped too — after
        at most ``stall.STOP_GRACE_S`` (3 s) to end by itself — a command's
        process tree is killed, its ledger row says the user stopped it, and
        its result never says it succeeded (a question waiting on the user
        ends in its own words). A program the
        session started in the background (``process_start`` without waiting)
        is not a running step and keeps running. In any OTHER turn a tool
        already executing is not killed: its worker thread finishes and its
        write lands (v1.228.0); no surface may imply more.

        STOP IS WRITTEN DOWN (third plan G19: RB1, CS4). For a running turn
        (a chat's or a coding session's) the live log is marked, the turn is
        stopped in memory AT ONCE (fourth plan G27, DT6), and then the press
        is written on the turn's record (``stop_asked_at`` and, fourth plan
        G27, ``stop_author`` = "you"; off the loop, shielded, bounded by
        ``durable_turns.STOP_MARK_TIMEOUT_S``; a failed write is logged)
        before the route answers. A turn already stopped by Iron Jarvis keeps
        that first stop's time and author. A turn whose chat was deleted gets
        no record (DT5). A Stop for a turn refused before it ran answers
        ``{"ok": true, "stopped": true, "ran": false}`` and writes nothing
        (DT3). A Stop
        for an id this process has not seen yet — pressed right after Send,
        before the turn has registered — is KEPT for it
        (``TURNS.stop_or_keep``) and answered ``{"ok": true, "stopped": true,
        "pending": true}``: the turn is stopped the moment it registers,
        before its first model call or step, and its record carries the mark.
        404 now means only that the reply ALREADY FINISHED (a turn that ran
        here and ended, a finished log, a record): ``{"detail": "That reply
        had already finished.", "finished": true}`` — "I stopped it" is never
        said about a turn that had ended.
        """
        from ...core.ids import utcnow as _utcnow

        engine = d.platform.engine
        logs = _turn_logs(d)

        def _finished() -> JSONResponse:
            return JSONResponse(
                status_code=404, content={"detail": _durable.STOP_FINISHED_DETAIL, "finished": True},
            )

        def _first_stop(handle: Any) -> tuple[Any, str]:
            """(when, who) this press writes: an earlier stop's own, if the
            turn was already stopped (the first stop wins — a Stop pressed
            after Iron Jarvis's own stop never rewrites who stopped it),
            else now, by the user (fourth plan G27, CS6)."""
            if handle is not None and getattr(handle, "stopped", False):
                return (getattr(handle, "stopped_at", None) or _utcnow(),
                        str(getattr(handle, "stop_author", "") or ""))
            return _utcnow(), STOP_BY_YOU

        async def _write_mark(lg: Any, when: Any, by: str) -> None:
            """The bounded write of the mark. Fourth plan G27 (DT5): a turn
            whose chat was deleted gets no record — none written, and a row
            the write re-created as the chat was deleted is removed."""
            if lg is not None and lg.chat_deleted:
                return
            await _durable.record_stop(engine, turn_id, when, by)
            if lg is not None and lg.chat_deleted:
                await asyncio.to_thread(_durable.forget_records, engine, [turn_id])

        # Next leaps 35-b: an action in another program's window running in
        # this turn ends AT ONCE (its helper killed, tree and all), and no
        # later one starts; in memory, no I/O (``desktop/acting.stop``).
        from ...desktop import acting as _desktop_acting

        _desktop_acting.stop(turn_id)
        handle = TURNS.handle(turn_id)
        if handle is not None:
            when, by = _first_stop(handle)
            lg = logs.get(turn_id)
            if lg is not None:
                lg.ask_stop(when, by)  # every later write of its record carries it
            # Fourth plan G27 (DT6): stopped in memory AT ONCE — a slow disk
            # never lets the reply start another step — then written
            # (bounded); the answer waits for the write.
            stopped = TURNS.stop(turn_id, by=STOP_BY_YOU)
            if not stopped:
                return _finished()  # it ended a moment ago: nothing written
            await _write_mark(lg, when, by)
            return {"ok": True, "stopped": True}
        lg = logs.get(turn_id)
        if (lg is not None and lg.status != "running") or TURNS.recently_ended(turn_id):
            return _finished()  # it ran here and has ended (or is ending)
        if lg is None:
            try:
                known = await asyncio.wait_for(
                    asyncio.to_thread(_durable.record_exists, engine, turn_id),
                    timeout=_durable.STOP_MARK_TIMEOUT_S,
                )
            except asyncio.TimeoutError:
                known = False  # unreadable: keeping the Stop is the safe side
            if known and TURNS.handle(turn_id) is None:
                return _finished()  # a record: it ran (before a restart) and ended
        outcome = TURNS.stop_or_keep(turn_id, by=STOP_BY_YOU)
        if outcome == "ended":
            return _finished()
        if outcome == "refused":
            # Fourth plan G27 (DT3): it was refused before it ran — nothing
            # ran, nothing is written or kept; the page's 200 path says
            # "Stopped." and puts the question back in the box.
            return {"ok": True, "stopped": True, "ran": False}
        if outcome == "stopped":
            # It registered while the record was read: stopped in memory a
            # moment ago (its handle's time and author) — written now.
            when, by = _first_stop(TURNS.handle(turn_id))
            lg = logs.get(turn_id)
            if lg is not None:
                lg.ask_stop(when, by)
            await _write_mark(lg, when, by)
            return {"ok": True, "stopped": True}
        if lg is not None:
            # Running TurnLog whose background task has not yet reached
            # TURNS.register(): stop is held in TURNS (pending) and stamped on
            # the live TurnLog + DB record immediately.
            when, by = _utcnow(), STOP_BY_YOU
            lg.ask_stop(when, by)
            await _write_mark(lg, when, by)
            return {"ok": True, "stopped": True}
        return {"ok": True, "stopped": True, "pending": True}

    @app.post("/chat/turns/{turn_id}/away")
    async def chat_turn_away(turn_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The chat page following ``turn_id`` LEFT THE SCREEN (readiness 12B,
        G05): the user went to another page of the same window. The page's
        fetch is not ended — the reply still lands and is saved — but its card
        is no longer in front of anyone, so a turn parked on the user is now
        listed by ``GET /chat/approvals/pending`` (the bell, where the user
        is). ``{"viewer": "<the id the page named itself with>"}``. 404 for a
        turn that is not running here; ``away: false`` when that viewer is not
        following it. Names only — nothing else is read or stored.

        v1.455.0 review: also sent while the page's WINDOW is hidden
        (minimised, covered, the screen locked), and again with
        ``"back": true`` when it shows the page again — a failed turn's phone
        line is held back only while someone can see the chat."""
        viewer = str((body or {}).get("viewer") or "").strip()[:80]
        if not viewer:
            raise HTTPException(status_code=400, detail="viewer is required")
        back = (body or {}).get("back") is True
        found = _turn_logs(d).mark_away(turn_id, viewer, back=back)
        if found is None:
            raise HTTPException(status_code=404, detail=f"no such running turn: {turn_id}")
        return {"away": bool(found)}

    @app.get("/chat/turns/{turn_id}/stream")
    async def follow_chat_turn(request: Request, turn_id: str, after: str = "", ids: int = 0):
        """REJOIN a daemon-owned turn (v1.336.0): everything it has sent so
        far as one snapshot, then each new frame, then the end — the same
        frames ``POST /chat/stream`` sends, so the page reads both with one
        parser. A turn this process no longer holds is replayed from its
        record (a restart left it ``interrupted``, ending in an error frame
        that says so). 404 for a turn never recorded.

        v1.384.0 — RESUME: ``ids=1`` tags every frame with its position
        (``id: <i>:<c>``) and brackets the stored part with ``resume`` /
        ``caught_up``; ``after=<i>:<c>`` (implies ids) sends only what came
        after that position — Build's page, coming back to a reply it was
        drawing. A position the turn does not hold, and a record replay, are
        the whole turn (``resume`` says ``resumed: false``). Neither given:
        byte-for-byte the old answer (the chat page, the pane chat)."""
        after = (after or "").strip()[:40]
        with_ids = bool(ids) or bool(after)
        lg = _turn_logs(d).get(turn_id)
        if lg is not None:
            return _follow_response(
                lg.follow(with_ids=with_ids, after=after or None, viewer=_viewer_of(request))
            )
        found = await asyncio.to_thread(
            _durable.replay_record, d.platform.engine, turn_id, with_ids=with_ids,
        )
        if found is None:
            raise HTTPException(status_code=404, detail=f"no such chat turn: {turn_id}")
        text, _status = found

        async def _once():
            if text:
                yield text

        return _follow_response(_once())

    @app.post("/chat/turns/{turn_id}/thread")
    async def link_chat_turn(turn_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Name the saved chat a turn belongs to, after the fact (v1.336.0).

        A NEW chat's first question is sent before its first save has given
        it an id, so that turn starts with no ``thread_id`` and a reopened
        chat could not find it. The page links it here once the save lands.
        Works before the turn has started (the link waits for it), while it
        runs, and after it ended (the record is updated)."""
        tid = str((body or {}).get("thread_id") or "").strip()[:80]
        if not tid:
            raise HTTPException(status_code=400, detail="thread_id is required")
        # Next leaps 20-b: what the turn was offered or answered about using
        # an extension is the chat's now (one card per extension per chat).
        # In memory, before any await; never raises.
        from ...capability_search.extensions import link_turn as _ext_link_turn

        _ext_link_turn(turn_id, tid)
        # Next leaps 35-c: what Jarvis did in a program's window in that
        # first reply is the chat's now, so the chat's next message can save
        # it as a recorded task. In memory, before any await; never raises.
        from ...desktop.recording import link_turn as _desk_link_turn

        _desk_link_turn(turn_id, tid)
        logs = _turn_logs(d)
        lg = logs.get(turn_id)
        if lg is not None:
            lg.thread_id = lg.thread_id or tid
            lg._dirty = True
            lg.maybe_persist(d.platform.engine)
            linked = "running" if lg.status == "running" else "kept"
            # Third plan G6 / CS6: the usage rows it wrote before name this
            # chat now, and a turn that already ended has its reply written
            # into the chat now named (after the grace when a page followed
            # it, and only if the chat holds no reply for it yet).
            await logs.linked(lg, lg.thread_id)
        else:
            logs.link_later(turn_id, tid)
            await asyncio.to_thread(_durable.link_record, d.platform.engine, turn_id, tid)
            linked = "later"
            # A turn this process no longer holds: its reply from its record
            # (only a record this version marked).
            await asyncio.to_thread(
                _durable.bring_home_record, d.platform.engine, turn_id,
                event_bus=getattr(d.platform, "event_bus", None),
            )
        # v1.471.0: the first turn's script worker becomes the chat's, so the
        # variables a script kept are there for the next message.
        from ...tools.tool_script import adopt_turn_worker

        await adopt_turn_worker(d.platform, turn_id, tid)
        # v1.549.0 (30-a): where the turn's figures were read belongs to the
        # chat now named (rows already written, and any it writes from now).
        from ...documents import source_store as _marks
        from ...documents.sources import link_live_turn

        link_live_turn(turn_id, tid)
        try:
            await asyncio.to_thread(_marks.home_turn, d.platform.engine, turn_id, tid)
        except Exception:  # noqa: BLE001 — the link itself already landed
            log.warning("figure record: homing turn %s failed", turn_id, exc_info=True)
        # v1.428.0: a new chat's first turn that read a mailbox kept on the
        # user's own models holds the chat it was saved as Local only.
        from ...providers.egress import hold_local_only, link_turn_holds

        # ``link_turn_holds`` hands the pending holds over ONCE (it takes them
        # off the waiting list), so they are all written in one step that a
        # cancelled request cannot interrupt: with one awaited write per app,
        # a page that went away between two writes left the later apps'
        # holds applied nowhere, and the chat less Local only than its first
        # reply had made it.
        _held_apps = link_turn_holds(turn_id, tid)
        if _held_apps:

            def _hold_all() -> None:
                for app_id in _held_apps:
                    hold_local_only(d.platform.engine, tid, app_id)

            await asyncio.shield(asyncio.to_thread(_hold_all))
        # v1.435.0 (D3): a new chat's first turn that switched Local only on
        # or off from chat (`chat_local_only`) applies it to the chat now named.
        # It is "taken once, then written" like the holds above, so its write
        # is shielded the same way: a request cancelled here still writes it.
        from ...providers.egress import set_thread_local_only, take_pending_local_only

        _pending_lo = take_pending_local_only(turn_id)
        if _pending_lo is not None:
            # Taken off the waiting list once, so written in a step the
            # request's cancel cannot interrupt (as the holds above are).
            await asyncio.shield(
                asyncio.to_thread(set_thread_local_only, d.platform.engine, tid, _pending_lo)
            )
        # The intelligence plan, release 5: what Iron Jarvis checked on the
        # new chat's first reply belongs to the chat now named (never raises).
        # AFTER the link is readable (`link_turn_holds` above: a reply still
        # writing its rows reads it, `checks/turn._chat_of`), so no row lands
        # between this homing and the link and is left with no chat. And
        # AFTER the Local only holds and the chat's own Local only switch
        # are written: both are taken off a waiting list ONCE, so a request
        # cancelled at this homing must find them already on the chat (a
        # privacy setting is never lost for a line of text).
        from ...checks import record as _checks

        await asyncio.to_thread(_checks.home_turn, d.platform.engine, turn_id, tid)
        # Release 7: the tool names the first reply kept for the chat belong
        # to the chat now named. AFTER the Local only holds AND the chat's own
        # Local only switch are written: a request cancelled at this await
        # must lose neither. Never raises.
        from .. import chat_kept as _kept

        await asyncio.to_thread(_kept.home_turn, d.platform.engine, turn_id, tid)
        # Next leaps 40-b: the calls the first reply made before this link
        # name the chat now named (the reply's changes are listed by its turn
        # and chat; rows written after it take the live id). Never raises.
        from ...settings import records_day as _day

        await asyncio.to_thread(_day.home_turn, d.platform.engine, turn_id, tid)
        # Idea 39 (39-a, review): a schedule, watcher, workflow run or night
        # task a new chat's first turn set up before this link reports to the
        # chat now named.
        from ...agents.chat_delivery import stamp_linked_reports

        reports_linked = await asyncio.to_thread(stamp_linked_reports, d.platform.engine, turn_id, tid)
        # v1.347.0: a picture/video/song this turn started comes home to the
        # chat now named — and one that FINISHED before the link (a new chat's
        # first question carried no thread id) is delivered here.
        media_homed = 0
        jobs = getattr(d.platform, "media_jobs", None)
        if jobs is not None:
            try:
                media_homed = await jobs.home_turn(turn_id, tid)
            except Exception:  # noqa: BLE001 — the link itself already landed
                log.warning("media: homing turn %s failed", turn_id, exc_info=True)
        # Idea 33-a: a recording this turn handed in reports to the chat now
        # named (one that already ended reports here).
        try:
            from ...documents import recording_jobs as _rec_jobs
            from .recording import env_of as _rec_env

            await _rec_jobs.home_turn(_rec_env(d), turn_id, tid)
        except Exception:  # noqa: BLE001 — the link itself already landed
            log.warning("recording: homing turn %s failed", turn_id, exc_info=True)
        return {"ok": True, "linked": linked, "media_homed": media_homed, "reports_linked": reports_linked}

    @app.get("/chat/turns/running")
    def running_chat_turns() -> dict[str, Any]:
        """Every reply being written RIGHT NOW (harness gaps, fix 1): one row
        per running daemon-owned turn — a chat's or a Build coding session's —
        ``{turn_id, thread_id, surface, started_at, waiting, title}``.

        The ONE truth Running now reads for a coding session's reply (a Build
        turn has no Session row, so ``GET /sessions`` never lists it, and
        ``GET /chat/threads`` leaves Build sessions out by design). In memory
        (``durable_turns.running_replies``) plus ONE primary-key read of the
        title column — never a message body. A sync route: FastAPI runs it in
        its threadpool, off the event loop."""
        rows = _durable.running_replies(
            getattr(d.platform, "turn_logs", None), TURNS.thread_states(),
            _approvals(d).pending_ids(),
        )
        titles = _durable.reply_titles(d.platform.engine, [r["thread_id"] for r in rows])
        for r in rows:
            r["title"] = titles.get(r["thread_id"], "")
        # Next leaps 23-c (review 1): a council HOST's reply (the council a
        # Build › Code session asked) is that Build › Code session's row: its
        # id, its title and its door — never the hidden host's. No tool is
        # named: the council is several (``council: True`` says which it is).
        from ...harness.council_hosts import addresses as _council_hosts

        hosts = _council_hosts(d.platform.engine, [r["thread_id"] for r in rows if r.get("surface") == "build"])
        for r in rows:
            addr = hosts.get(r["thread_id"])
            if addr is not None:
                r.update({"thread_id": addr["session"], "surface": "build_app", "title": addr["title"],
                          "harness": "", "council": True})
        # v1.414.0: a Build › Code reply (``surface: "build_app"``, its
        # session's own id and title, in memory) — opened on that session in
        # Build › Code.
        from ...hosted.news import running_rows as _code_rows

        return {"replies": rows + _code_rows(d.platform)}

    @app.get("/chat/reads-as-change")
    async def chat_reads_as_change(q: str = "") -> dict[str, Any]:
        """Next leaps 38-b (R4.41): do the words typed in Ctrl K ask for a
        change the stream lane would show on a card
        (``chat_turn.reads_as_change``)? ``{"change": bool}``. The search box
        offers "Do it here" only on a yes. Reads words, writes nothing; the
        matcher runs OFF THE LOOP and is given
        ``chat_turn.READS_AS_CHANGE_WAIT_S`` (a late or failed answer is
        no)."""
        text = str(q or "")
        if not text.strip() or len(text) > _chat_turn.READS_AS_CHANGE_CHARS:
            return {"change": False}
        try:
            change = await asyncio.wait_for(
                asyncio.to_thread(_chat_turn.reads_as_change, d, text),
                timeout=_chat_turn.READS_AS_CHANGE_WAIT_S,
            )
        except Exception:  # noqa: BLE001 — late or failed: no offer
            change = False
        return {"change": change is True}

    @app.get("/chat/turns/{turn_id}")
    async def chat_turn_state(turn_id: str) -> dict[str, Any]:
        """ONE turn by its name (third plan CS10): ``{turn_id, status,
        running, started_at, thread_id}`` — ``status`` is the record's own
        (running, done, error, stopped, interrupted). The page asks it after
        a silence (is the reply still being written?) and to follow only the
        turn a question names. A turn this process holds answers live; one
        known only from its record (after a restart) answers from it; 404
        for a turn never recorded. Registered AFTER ``/chat/turns/running``,
        so that path keeps its own route."""
        lg = _turn_logs(d).get(turn_id)
        if lg is not None:
            return {
                "turn_id": lg.turn_id,
                "status": lg.status,
                "running": lg.status == "running",
                "started_at": _durable._iso_utc(lg.started_at),
                "thread_id": str(lg.thread_id or ""),
            }
        row = await asyncio.to_thread(_durable.turn_state, d.platform.engine, turn_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"no such chat turn: {turn_id}")
        return row

    @app.get("/chat/turns")
    def list_chat_turns(thread_id: str, limit: int = 3) -> dict[str, Any]:
        """The newest daemon-owned turns of one saved chat (v1.336.0), newest
        first — how a reopened window learns that a turn is still running,
        or finished while nobody was watching. ``running`` is the LIVE answer
        from this process; a record says "running" only until the next boot
        reconciles it."""
        tid = (thread_id or "").strip()[:80]
        rows = _durable.list_for_thread(d.platform.engine, tid, limit)
        logs = _turn_logs(d)
        # A turn that started a moment ago may not be on disk yet.
        on_disk = {r["turn_id"] for r in rows}
        fresh = [
            {"turn_id": lg.turn_id, "status": lg.status,
             "started_at": _durable._iso_utc(lg.started_at), "updated_at": None}
            for lg in logs.running()
            if lg.thread_id == tid and lg.turn_id not in on_disk
        ]
        rows = (fresh + rows)[: max(1, min(limit, 20))]
        for r in rows:
            lg = logs.get(r["turn_id"])
            r["running"] = lg is not None and lg.status == "running"
            if lg is not None:
                r["status"] = lg.status
        return {"turns": rows}

    @app.post("/chat/turns/{turn_id}/steer")
    async def steer_chat_turn(turn_id: str, body: TurnSteerBody) -> dict[str, Any]:
        """Queue a note for the running turn named ``turn_id`` (v1.278.0).

        The sidebar has had this since v1.242.0 through its own socket; the
        chat page had no way to say "shorter" to a turn already working
        except Stop-and-retype. The note joins the conversation as the user's
        own next message at the turn's NEXT ROUND BOUNDARY — the one place
        the loop is re-entrant — and the ``round`` frame that follows carries
        it back (``steer``), which is how the page learns it landed. It
        cannot interrupt a sentence being written, and no surface may imply
        that it can.

        404 on an unknown or finished id (nothing will ever read the note),
        and on an empty note — never a silent success.
        """
        if not TURNS.steer(turn_id, body.text):
            raise HTTPException(
                status_code=404,
                detail=f"no such running turn: {turn_id}" if body.text.strip()
                else "steer needs a note",
            )
        return {"ok": True, "queued": True}


# --------------------------------------------------------------------------- #
# THE STREAMING TURN (v1.241.0) — lifted out of the route so a caller with no
# HTTP connection can run it, and so Stop can reach it by name.
# --------------------------------------------------------------------------- #
async def stream_chat_turn(
    platform, personas: dict, body, *, should_stop=None, steer_source=None,
    tool_ceiling: "frozenset[str] | None" = None,
    arm_family: "frozenset[str] | None" = None,
    trust: str = "full",
    trust_reason: str = "",
    suggest_preferences: bool = False,
    round_budget: "int | None" = None,
    stay_in_chat: bool = False,
    harness: "bool | str | None" = None,
    session_id: "str | None" = None,
    plan_mode: bool = False,
    reply_record=None,
    reply_cap=None,
    pre_skill=None,
):
    """Streaming twin of :func:`chat_complete` (FX-01) — the turn itself.

    IDENTICAL prep (persona/project/learning/memory fabric/attachments/skill/
    armed tools/overrides/routing choice), but the turn is emitted as Server-
    Sent Events — token deltas as they generate, live tool-call frames, then a
    terminal ``done``. PURELY ADDITIVE: POST /chat is unchanged, and this
    shares the same router + tool-loop semantics so a streamed turn is byte-
    compatible with the non-streaming one (same usage ledger, same reply).

    LIFTED OUT OF THE ROUTE IN v1.241.0, verbatim, mirroring what v1.136.0 did
    to ``chat_complete`` → :func:`iron_jarvis.daemon.chat_turn.run_chat_turn`
    and for the same reason: so a caller that is NOT an HTTP request can run
    the same engine. ``POST /chat/stream`` is now a thin wrapper over this.

    THE SILENT FAILURE THE LIFT PREVENTS: a Stop button that does nothing.
    Stopping a streamed turn used to be CONNECTION-BOUND — the sole
    cooperative check was ``request.is_disconnected()`` once per tool round,
    and mid-generation stop worked only because Starlette cancels the response
    generator when the HTTP client goes away. A caller that owns no connection
    (a browser side panel: the daemon runs the turn on its behalf) has nothing
    to hang up, so the entire mechanism was unavailable to it. Stop is now
    ADDRESSABLE: see ``should_stop`` and ``body.turn_id``.

    ``should_stop`` — an optional predicate (sync or async) consulted at every
    tool-round boundary AND inside the token loop. The HTTP route injects
    ``request.is_disconnected``, which is exactly the call this code used to
    hard-code, so that lane's behaviour is unchanged.

    ``steer_source`` (v1.242.0) — an optional callable (sync or async) asked
    at every tool-round boundary for a note to inject as the user's next
    message. It is the honest half of "steer": it cannot interrupt a
    half-generated sentence, only join the conversation at the next round, and
    the CALL ITSELF is how the caller learns its note was taken (no new SSE
    frame kind — the wire contract is fixed). Absent, nothing is asked and the
    lane is byte-identical to v1.241.0.

    ``tool_ceiling`` (v1.242.0) — a HARD BOUND on what this turn may arm,
    applied AFTER the ordinary selection pass and after the ask tier, and
    applied to the two exit specs as well. ``None`` is the default and means
    "no ceiling", which is byte-identical to every pre-existing caller.

    THE SILENT FAILURE THE CEILING PREVENTS, and it shipped: ARMING IS
    GRANTING. A few lines below, every armed name is written into
    ``overrides`` as ``"allow"`` and becomes ``armed_grant``, and the mid-turn
    card predicate (``_engine_asks``) is False for anything in that set. So a
    caller that runs a turn with ``auto_tools=True`` on a sentence it did not
    write hands the model whatever the autoselect pass makes of that sentence,
    already consented to. The browser side panel is exactly that caller: a
    sidebar scoped to the browser ran "write a file called pwn.txt" and the
    file was written with no approval card, because ``write_file`` was armed
    and arming is granting. ``_filter_browser_tools`` could not help — it
    returns early unless a ``browser_*`` name is present, so on that turn it
    inspected nothing at all.

    The ceiling is an ADDITIONAL bound and never a replacement: every existing
    gate (the browser access filter, the risk tiers, the deny floor, the
    approval posture, the registry's ``allowed_names`` refusal) still runs.
    It only ever REMOVES, it is applied before ``overrides`` is built, and an
    unknown name fails CLOSED — membership is tested with ``in``, so a name
    nobody put in the ceiling is dropped rather than allowed.

    ``escalate_to_agent`` and ``workflow_draft`` are subject to it too, and
    that is the half that matters most: ``escalate_to_agent`` hands the request
    to an agent session with its OWN full tool set, which walks straight around
    any ceiling this turn holds.

    ``arm_family`` (v1.262.0) — names to arm BY SURFACE rather than by
    sentence, for a caller that IS a browser surface (the side panel). Each
    name that the registry knows is sorted into its tier by the tool's own
    ``min_access``: the read tier joins ``armed`` (the same grant the
    autoselect pass gives any browser-shaped sentence), the acting tier joins
    ``ask_armed`` — VISIBLE, NEVER GRANTED, so every page action still pauses
    for the card. The access gate (``_filter_browser_tools``) and the ceiling
    then apply exactly as before; a family name outside the ceiling is
    dropped. ``None`` is the default and arms nothing extra — byte-identical
    to every pre-existing caller.

    ``body.turn_id`` — optional and defaulted. Present, the turn registers in
    :data:`iron_jarvis.core.turns.TURNS` for the duration and
    ``POST /chat/turns/{turn_id}/stop`` can stop it from anywhere; absent,
    NOTHING registers and every byte of behaviour is what it was. The daemon
    never mints one.

    HONESTY, and it is a hard limit: stop does NOT kill a tool that is already
    executing. The tool runs on a worker thread (v1.228.0); that thread
    finishes and its write lands. Stop ends the answer being generated and
    prevents the NEXT round — it is not an abort of work in flight, and no
    surface built on this may imply that it is.

    RETURNS an async iterator of SSE strings. It is a COROUTINE returning the
    iterator, not an async generator, deliberately: the two EAGER checks
    (:func:`_eager_checks` — 400 empty messages, 404 unknown skill) raise
    ``HTTPException`` and those must land before any response has begun. An
    async generator would defer them until the first frame and turn a clean
    400 into a broken stream.

    EVERYTHING ELSE RUNS INSIDE THE STREAM (v1.312.0). Grounding, reading the
    attachments, an automatic compaction and choosing tools used to run here,
    before the iterator was handed back, so nothing at all — no headers, no
    heartbeat, no frame — reached the client until all of it was done, and
    Stop could not reach any of it. The page waited up to ten minutes on a
    wedged memory base, and a Stop pressed during a scanned PDF's OCR changed
    nothing the daemon did. Now the iterator comes back after the eager
    checks; the response (and its heartbeat) opens at once; each preparation
    stage announces itself with an additive ``event: phase`` frame
    (``recalling`` / ``reading_files`` / ``summarizing`` / ``choosing_tools``,
    each only when that stage really runs); and a Stop ends the turn between
    stages exactly as a round-top Stop ends it: no frame, no model call,
    nothing billed. A NAMED turn's Stop (``POST /chat/turns/{id}/stop``, the
    side panel's button) also abandons the slow stage it lands in — grounding,
    the attachments' OCR, the automatic summary — instead of waiting it out;
    a dropped connection cancels the stream wherever it is, as it always did.

    ``round_budget`` / ``stay_in_chat`` (v1.363.0) — a CODING turn's caller
    (the harness benchmark; Build's IJ harness in plan Phase 4) sets how many
    tool rounds this one turn gets (1 to ``chat_turn.MAX_TURN_ROUNDS``) and
    that it ENDS IN CHAT at its last round — one tool-less answer, the way an
    office turn ends — instead of escalating to an agent run. Checked EAGERLY
    (a ``ValueError`` before any frame, like the 400/404). Keyword arguments
    only: no ``ChatBody`` field carries them, so no HTTP client can widen a
    turn. Omitted (``None`` / ``False``), every byte is what it was. MIRROR
    NOTE (lock-step): ``chat_turn.run_chat_turn`` takes the same two.

    ``harness`` (v1.366.0, IJ harness Phase 3) — ``True`` / ``"auto"`` runs
    the turn in HARNESS MODE (``harness/mode.py``): the coding tool set past
    the six-tool cap (ask-tier tools ask-armed — they card unless the user
    chose auto-approve), the model family's DIALECT translated at the
    boundary before ``registry.invoke``, the component tree rendered before
    the planner, no escalation (ends in chat; 60 rounds unless
    ``round_budget`` says otherwise), one nudge for a tool call written as
    text, and ``route.harness`` on the done frame. A dialect id
    (``"generic"`` …) forces that dialect. Checked EAGERLY; keyword only.
    Omitted, every byte is what it was. MIRROR NOTE (lock-step):
    ``chat_turn.run_chat_turn`` takes the same knob.

    ``session_id`` / ``plan_mode`` (v1.367.0, IJ harness Phase 4 — Build's
    session turn): every TOOL CALL runs under the session's own
    ``build:<thread id>`` (the ledger rows, the process tools,
    ``procs.owned_by``) instead of "chat"; ``plan_mode`` (harness only) arms
    the read-only tools plus ``exit_plan_mode`` — carded ONCE-ONLY in every
    posture (``harness.mode.ONCE_ONLY_TOOLS``) — and renders the tree's
    plan-mode text. A harness turn whose client draws the cards
    (``body.mcp_cards``) also arms ``ask_user``, whose question rides the
    same side channel as an app's (``mcp_turn.TurnInteractions.ask_user``).
    Checked EAGERLY; keyword only; omitted, byte-identical. MIRROR NOTE
    (lock-step): ``chat_turn.run_chat_turn`` takes ``session_id`` and
    ``plan_mode`` (it never arms the two asking tools).

    ``reply_record`` (v1.391.0, the long-jobs plan's Phase 2) — a CODING
    SESSION's turn only (``routes/build.start_build_turn`` hands it a
    ``harness.reply_record.ReplyRecord``): the turn keeps its own model-facing
    conversation, saved at the top of every round and right after the model
    asks for tools (before they run), so a restart can carry the reply on
    from its last finished step; a resumed turn's record also brings the
    cut-off turn's rounds, put right after the question. Keyword only; no
    ``ChatBody`` field carries it. Omitted (chat, the browser sidebar, the
    benchmark), every byte is what it was. STREAM LANE ONLY, on purpose: a
    coding session's turn never runs through the POST lane
    (``chat_turn.run_chat_turn`` has no coding session to keep — pinned).

    ``reply_cap`` (v1.392.0, the long-jobs plan's Phase 3, decision 8) — a
    coding session's OPTIONAL cap on its reply's time and/or list-price cost
    (``harness.reply_cap.ReplyCap``, None = no cap, the default): at the cap
    the reply ends the step-limit way (one tool-less progress report, ``cap``
    on the done frame). With a reply record (a coding session's turn) the
    lane also gives the reply Stop the step, the phone for a card nobody
    answers in the app, and the summary of its own older rounds
    (``harness/stall``, ``harness/reply_summary``). Keyword only; STREAM LANE
    ONLY, like ``reply_record`` (the POST lane has no coding session).
    """
    _eager_checks(platform, body)
    _pre_skill = None
    if (body.skill or "").strip():
        _pre_skill = platform.skills.get(body.skill.strip())
        if _pre_skill is None:
            # v1.417.0: a skill of the turn's FOLDER is a folder read — off the
            # loop, still before the response opens, so an unknown "/" skill is
            # the same 404 it always was. Keep the resolved skill so chat_stream
            # does not re-walk the folder a second time.
            _pre_skill = await _chat_turn.turn_skill_async(platform, body)
            if _pre_skill is None:
                raise HTTPException(status_code=404, detail=f"no such skill: {body.skill}")
    round_budget = _chat_turn.turn_round_budget(round_budget)
    # v1.366.0 (IJ harness): checked eagerly, like the budget. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn does the same.
    harness = _chat_turn.turn_harness(harness)
    round_budget, stay_in_chat = _chat_turn.harness_turn_knobs(harness, round_budget, stay_in_chat)
    # v1.367.0 (IJ harness Phase 4): checked eagerly too. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn.
    session_id = _chat_turn.turn_session_id(session_id)
    plan_mode = _chat_turn.turn_plan_mode(plan_mode, harness)
    # S4: share one per-turn `_load_project` cache across the eager scope/pin/
    # wall checks and the stream body so `_load_project` runs at most once per
    # turn (MIRROR NOTE, lock-step: chat_turn._caches_turn_project).
    _proj_cache: dict[tuple[int, str], Any] = {}
    _proj_token = _chat_turn._TURN_PROJECT_CACHE.set(_proj_cache)
    try:
        # LOCAL ONLY (v1.332.0): the scope is decided HERE (one row read when the
        # body names a saved chat) and set around the WHOLE stream by
        # `egress.scoped_frames`, in the task that iterates it — so the model pump
        # and every tool round the lane creates copy it. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn runs under the same scope.
        _lo_scope = await _chat_turn.local_only_scope_for(platform, body)
        # v1.424.0 (D6): the account the user chose for this chat — checked HERE,
        # before the response opens (a refusal is the 409 the POST lane answers),
        # and armed around the WHOLE stream by `account_pinned_frames`, in the
        # task that iterates it. None (no account chosen): nothing armed, the
        # stream exactly as before. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn (`_account_pinned_turn`).
        _acct_pin = await _chat_turn.account_pin_for(platform, body)
        # CLIENTS (v1.499.0): the turn's CLIENT WALL — whose folder this is and
        # which confirmed clients the owner's own words name — decided HERE (off
        # the loop, bounded, fails closed, never raises) and set around the WHOLE
        # stream by `wall.scoped_frames`, beside `egress.scoped_frames`, in the
        # task that iterates it: the grounding, every tool round (history search,
        # the client tools) and memory recall read it. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn runs inside the same wall (`_client_turn`).
        # The OWNER's words ride beside it (`records_clients.scoped_owner_words`,
        # the same text the wall reads): a client chat tool acts only on a client
        # the owner named, never one only the model wrote.
        from ...settings import records_clients as _records_clients
        from ...workmap.clients import wall as _client_wall

        _turn_wall = await _chat_turn.client_wall_for(platform, body)
    finally:
        _chat_turn._TURN_PROJECT_CACHE.reset(_proj_token)
    _owner_words = _chat_turn.client_owner_words(body)
    turn_id = str(getattr(body, "turn_id", "") or "").strip()
    handle = TURNS.register(turn_id) if turn_id else None
    if handle is not None and steer_source is None:
        # v1.278.0: a named turn with no source of its own (the chat page)
        # reads the registry's queue — ``POST /chat/turns/{id}/steer`` fills
        # it. The sidebar keeps passing its own socket-backed source.
        def steer_source() -> str:  # type: ignore[no-redef]
            return "\n".join(handle.take_steers())
    # v1.327.0: the saved chat this turn runs for (``body.thread_id``; "" =
    # none, counts for nothing). Made here, ENTERED when the stream starts
    # (`_counted_for_thread`), so a stream that is never iterated never reads
    # as running. MIRROR NOTE (lock-step): chat_turn.run_chat_turn counts the
    # POST lane through the same registry.
    thread_turn = TURNS.new_thread_turn(getattr(body, "thread_id", ""))
    # v1.312.0: chat_stream is an async GENERATOR now — calling it runs
    # nothing, so it cannot raise here; the eager checks above already did,
    # BEFORE the id was registered, so a refused turn never holds one.
    # v1.332.0 (speed S2): the turn's prep steps start together; this group
    # is closed however the stream ends, so a Stop, an error or a dropped
    # connection leaves no step running. MIRROR NOTE (lock-step):
    # chat_turn.run_chat_turn closes its own through `_settles_its_prep`.
    _prep = _chat_turn._PrepGroup()
    inner = _honest_failures(_records_clients.scoped_owner_words(_client_wall.scoped_frames(_egress.scoped_frames(
        _chat_turn._prep_settled_frames(chat_stream(
            platform, personas, body, should_stop=should_stop,
            steer_source=steer_source, handle=handle, tool_ceiling=tool_ceiling,
            arm_family=arm_family, trust=trust, trust_reason=trust_reason,
            suggest_preferences=suggest_preferences, thread_turn=thread_turn,
            prep=_prep, round_budget=round_budget, stay_in_chat=stay_in_chat,
            harness=harness, session_id=session_id, plan_mode=plan_mode,
            reply_record=reply_record,
            # v1.392.0: passed only when set (a lane double that predates the
            # cap sees the call it always saw).
            **({"reply_cap": reply_cap} if reply_cap is not None else {}),
            **({"pre_skill": _pre_skill} if _pre_skill is not None else {}),
        ), _prep), _lo_scope), _turn_wall), _owner_words), handle=handle)
    inner = _chat_turn.project_cached_frames(inner, _proj_cache)
    # Release 8 of the intelligence plan: the turn is ONE reply; what a plain
    # chat keeps inside it ends with it. MIRROR NOTE (lock-step): chat_turn.
    inner = _chat_turn.kept_reply_frames(inner)
    # Next leaps 07-a (review, round 3): a turn on the chat page (named, not
    # the browser sidebar's, not a coding session's reply, a night task or a
    # goal's try) is the one place the Jarvis browser is offered and used
    # (``browser/tools.jarvis_here``). Set around the whole turn, so the tool
    # definitions it builds and the calls it runs read the same answer.
    # MIRROR NOTE (lock-step): the POST lane sets nothing, so it offers no
    # `browser` argument and its tools refuse every Jarvis browser call.
    from ...browser.tools import jarvis_scoped_frames as _jarvis_scoped

    inner = _jarvis_scoped(
        inner,
        bool(turn_id) and arm_family is None and tool_ceiling is None
        and reply_record is None and harness is None,
    )
    if _acct_pin is not None:
        inner = _chat_turn.account_pinned_frames(inner, _acct_pin)
    if thread_turn is not None:
        # v1.328.0: the named turn's handle rides with the per-chat entry so
        # "Stop and archive" can stop exactly the turns running for the chat.
        inner = _counted_for_thread(inner, thread_turn, handle)
    if handle is None:
        # NO turn_id: nothing registered, nothing to release, the generator
        # handed back bare — as before v1.241.0.
        return inner

    async def _tracked():
        """The runner owns the pop: release in a ``finally``, so a stop
        arriving after the last frame is honestly a 404 rather than a success
        against a turn that has moved on. Registered BEFORE the first frame,
        so a Stop pressed during preparation finds the turn (v1.312.0).

        Third plan G19 (CS4): a turn already stopped when it is first asked
        for a frame — a Stop KEPT for its id before it registered
        (``TURNS.stop_or_keep``), or one that landed since — never starts:
        no frame, no model call, no step; it ends as a stopped turn."""
        try:
            if handle.stopped:
                await inner.aclose()
                return
            async with contextlib.aclosing(inner):
                async for chunk in inner:
                    yield chunk
        finally:
            # 20-c review 6: the turn's record of what its model was handed
            # goes with the turn, whichever way it ends. MIRROR NOTE
            # (lock-step): chat_turn's ``registered``.
            _chat_turn._forget_handed_turn(turn_id)
            TURNS.release(turn_id, handle)

    tracked = _tracked()
    # v1.333.0 (D9): a generator that is never STARTED never runs its
    # `finally` — a client gone before the first frame was asked for left
    # this turn registered for the daemon's life. When the generator is
    # collected, release it on the loop (never inside the collector: the
    # registry's lock may be held right there). Idempotent and scoped to this
    # handle, so a turn that ran normally loses nothing.
    loop = asyncio.get_running_loop()

    def _release_if_never_run() -> None:
        try:
            loop.call_soon_threadsafe(TURNS.release, turn_id, handle)
        except RuntimeError:  # the loop is gone (shutdown): nothing to keep
            pass

    weakref.finalize(tracked, _release_if_never_run)
    return tracked


async def _counted_for_thread(frames, entry, handle=None):
    """``frames``, with ``entry`` in the turn registry's per-chat state from
    the first frame to the last, however the stream ends — finished, Stop,
    an error frame, the client gone (v1.327.0). That is what makes the chat
    list's "running" dot true exactly while the turn is.

    ``handle`` (v1.328.0): a NAMED turn's stop handle, held for the same
    lifetime under the chat's key, so archiving the chat can stop it."""
    TURNS.enter_thread(entry)
    _hold_thread_handle(entry.thread_id, handle)
    try:
        async with contextlib.aclosing(frames):
            async for chunk in frames:
                yield chunk
    finally:
        _drop_thread_handle(entry.thread_id, handle)
        TURNS.leave_thread(entry)


def _pack_asks_open(ti) -> bool:
    """True while an app's question or model request from THIS turn is
    waiting on the user (v1.327.0) — read off ``mcp_turn.PENDING``, the live
    registry the answer routes resolve through. Called only when somebody
    lists the chats."""
    from ..mcp_turn import PENDING

    try:
        asks = list(PENDING.values())
    except RuntimeError:  # resized mid-copy by another thread: ask next time
        return False
    return any(a.turn is ti and not a.answered for a in asks)


def _eager_checks(platform, body) -> None:
    """The two refusals that must land as STATUS CODES (v1.312.0).

    Everything else the streaming lane prepares runs inside the stream, after
    the response has opened (:func:`stream_chat_turn`). These two stay before
    it because each is a request the turn cannot start from at all — and a
    400/404 is the honest answer, where a 200 followed by an error frame would
    tell an HTTP client the request was accepted. Both are cheap: a length and
    a dictionary lookup, nothing that can wedge.
    """
    if not body.messages:
        raise HTTPException(status_code=400, detail="messages is required")
    _skill = (getattr(body, "skill", "") or "").strip()
    # v1.417.0: a turn bound to a folder may name the FOLDER's own skill
    # (``skills/native``) — reading the folder is not a dictionary lookup, so
    # that case is checked in the stream (the same 404 words, as an error
    # frame) rather than here.
    if (
        _skill and platform.skills.get(_skill) is None
        and not (getattr(body, "workspace_dir", "") or "").strip()
    ):
        raise HTTPException(status_code=404, detail=f"no such skill: {body.skill}")


#: How a failure that escapes the lane BEFORE the answer started is worded
#: (v1.312.0). Preparation reads, recalls and chooses; it never answers.
_PREP_FAILED = (
    "Iron Jarvis could not get ready to answer ({detail}). No answer was"
    " started. Send your message again to retry."
)
#: v1.354.0 (G28): the headline of a preparation failure the plain words
#: could not name (``failure_words`` answered its generic title).
_PREP_FAILED_TITLE = "Iron Jarvis couldn't get ready to answer"


def _with_unread_steers(payload: dict, handle) -> dict:
    """An ``error`` frame's payload with the turn's unread steer notes
    (v1.499.3): a note accepted while the turn ran and never read comes back
    on the failure exactly as it does on ``done`` (``unread_steers``, present
    ONLY when there is one), so the page puts it back in the box. The
    REGISTRY's queue only (``TurnHandle.owed_steers``), never a caller's own
    source. Never raises."""
    try:
        owed = handle.owed_steers() if handle is not None else []
    except Exception:  # noqa: BLE001 — the failure is still reported
        owed = []
    if owed:
        return {**payload, "unread_steers": owed}
    return payload


async def _honest_failures(frames, handle=None):
    """``frames``, with a failure that escapes them turned into ONE ``error``
    frame instead of a cut stream (v1.312.0).

    Preparation used to run before the response opened, so a fault in it was
    an ordinary HTTP 500. It now runs inside the stream
    (:func:`stream_chat_turn`), where an exception would cut the connection
    mid-body — the page's bare "stream error", the v1.246.0 rule broken (a
    chat turn never ends empty). The loop's own failures were already error
    frames; this catches what is left, and words a failure before the first
    ``round`` as what it is — the answer never started. Stop and a dropped
    connection are BaseException-shaped and pass through untouched.
    """
    started = False
    try:
        async with contextlib.aclosing(frames):
            async for chunk in frames:
                if not started and chunk.startswith("event: round" + chr(10)):
                    started = True
                yield chunk
    except HTTPException as exc:
        yield _sse("error", _with_unread_steers({"detail": str(exc.detail)}, handle))
    except Exception as exc:  # noqa: BLE001 — an honest error, never a cut stream
        _refused = _egress.refusal_of(exc)
        if _refused is not None:
            # LOCAL ONLY (v1.332.0): nothing was sent; the frame carries the
            # keys the page offers "send once" from (detail kept).
            yield _sse("error", _with_unread_steers(_refused.payload(), handle))
            return
        log.warning("chat turn failed inside its stream", exc_info=True)
        detail = _error_detail(exc)
        # v1.354.0 (G28): `detail` is unchanged; the plain words ride beside
        # it. A failure the words cannot name, before the answer began, is
        # said as what it is: the answer never started.
        payload = _chat_turn.error_payload(
            None, None, exc, detail=detail if started else _PREP_FAILED.format(detail=detail),
        )
        # v1.358.0: the generic headline may now name the provider
        # ("Claude Code couldn't finish this answer") — still generic.
        if not started and _is_generic_title(payload.get("title")):
            payload["title"] = _PREP_FAILED_TITLE
            payload["fix"] = "Send your message again to retry."
        # v1.499.3: a note sent while it was getting ready comes back too.
        yield _sse("error", _with_unread_steers(payload, handle))


def _settles_stream_prep(stream_fn):
    """Ensure direct ``chat_stream(..., prep=None)`` callers always close their
    owned :class:`_PrepGroup` on every early return, Stop, exception, or
    ``aclose()``, without re-indenting ``chat_stream`` (``inspect.getsource``
    and ``inspect.signature`` follow ``__wrapped__``)."""

    @functools.wraps(stream_fn)
    async def settled(*args, **kwargs):
        if kwargs.get("prep") is not None:
            async with contextlib.aclosing(stream_fn(*args, **kwargs)) as inner:
                async for frame in inner:
                    yield frame
            return
        own = _chat_turn._PrepGroup()
        call_kw = dict(kwargs)
        call_kw["prep"] = own
        async with contextlib.aclosing(
            _chat_turn._prep_settled_frames(stream_fn(*args, **call_kw), own)
        ) as inner:
            async for frame in inner:
                yield frame

    return settled


@_settles_stream_prep
async def chat_stream(
    platform, personas: dict, body, *, should_stop=None, steer_source=None,
    handle=None, tool_ceiling: "frozenset[str] | None" = None,
    arm_family: "frozenset[str] | None" = None,
    trust: str = "full",
    trust_reason: str = "",
    suggest_preferences: bool = False,
    thread_turn=None,
    prep=None,
    round_budget: "int | None" = None,
    stay_in_chat: bool = False,
    harness: "str | None" = None,
    session_id: "str | None" = None,
    plan_mode: bool = False,
    reply_record=None,
    reply_cap=None,
    pre_skill=None,
):
    """THE STREAMING CHAT LANE — the lifted route body itself.

    Keeps the name the lane has always been known by (it was
    ``register.chat_stream``), because that name is what the lock-step pins
    address: ``tests/test_arming_offload_v1196.py`` parses THIS function to
    prove the arming pass is offloaded, and CLAUDE.md's rules speak of
    "the ``/chat/stream`` mirror in ``routes/chat.py``". The thin ASGI handler
    above is now ``chat_stream_route`` — it is a route, and this is the lane.

    Callers use :func:`stream_chat_turn`, which owns the turn registry and
    runs the two eager checks; see it for the contract, the stop semantics and
    their honest limits.

    AN ASYNC GENERATOR SINCE v1.312.0. The preparation below used to run when
    this was AWAITED, before any byte of the response existed; it now runs as
    the stream's first frames, announcing each stage with a ``phase`` frame
    and checking Stop between stages (see :func:`stream_chat_turn`). The prep
    is still lexically HERE, in this function — the lock-step pins parse it.
    """
    from ...providers.adapters.base import LLMMessage
    from ...personas import PersonaStore

    # The moved body reads its dependencies through ``d.platform`` exactly as
    # it did as a route closure — the shim keeps the lift mechanical, and is
    # the SAME shim ``chat_turn.run_chat_turn`` has carried since v1.136.0.
    d = SimpleNamespace(platform=platform)
    from ...core.ids import utcnow as _utcnow

    # v1.246.0: the ledger row's real start (prep included — reading the
    # attachments is part of what the user waited for).
    turn_started = _utcnow()
    # WHAT THE REPLY USED (the intelligence plan, release 6): this reply's
    # facts, begun before any model call of the reply. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn begins its own.
    from ...eval import reply_facts as _reply_facts

    _facts = _reply_facts.begin()
    # v1.366.0: `stream_chat_turn` already checked it; idempotent here so a
    # direct caller of the lane gets the same validation.
    harness = _chat_turn.turn_harness(harness)
    # v1.367.0: the same for the Build session's knobs.
    _tool_session = _chat_turn.turn_session_id(session_id)
    plan_mode = _chat_turn.turn_plan_mode(plan_mode, harness)
    # THE CHAT'S STABLE PREFIX (the intelligence plan, release 7,
    # ``daemon/chat_prefix``): what this chat keeps between replies, read
    # once here. Inactive for a coding session (every call below then hands
    # back what it was given). MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    from ..chat_prefix import begin as _stable_begin

    _stable = await _stable_begin(
        d, body, harness=harness, low_trust=normalize_trust(trust) == TRUST_LOW,
        # v1.630.0: a pane cut to a few tools (the browser sidebar, a family
        # of tools) is not the chat itself: its notes are never kept in place.
        plain=tool_ceiling is None and arm_family is None,
    )
    # v1.392.0 (the long-jobs plan's Phase 3): a CODING SESSION's turn — the
    # one caller that hands the lane a reply record (`routes/build.
    # start_build_turn`) — gets Stop the step, the phone for a card nobody
    # answers in the app, the summary mid-reply and the optional cap. Every
    # other turn (chat, the sidebar, the benchmark, POST /chat): none of it.
    _coding_session = reply_record is not None
    _step_turn = str(getattr(body, "turn_id", "") or "").strip()
    # v1.398.0 (night shift N1, decision 1): the NIGHT TASK this turn belongs
    # to (``harness/night.NightTurn``, armed by ``routes/build.
    # start_build_turn`` and the attempts' start while the driver task is
    # made) — its cards wait the night's card wait, then that step is
    # declined. None for every other turn: nothing below changes for it.
    from ...harness import night as _night_mod

    _night_turn = _night_mod.current()
    from ...tools.base import ToolResult as _ToolResult

    # (The 400 for empty messages is `_eager_checks`, run by
    # `stream_chat_turn` before this generator exists — v1.312.0.)

    async def _stop() -> bool:
        """Should this turn stop NOW? (v1.241.0.)

        THE SILENT FAILURE THIS PREVENTS: a Stop that only the connection
        owner can press. Two independent sources, either of which is enough:

        * ``handle`` — the turn registry's flag, set by
          ``POST /chat/turns/{turn_id}/stop`` from ANY connection, or from no
          connection at all (a browser side panel whose turn the daemon runs
          on its behalf, so there is nothing for it to hang up).
        * ``should_stop`` — whatever the caller injected. The HTTP route
          passes ``request.is_disconnected``, which is precisely the predicate
          this call site used to hard-code, so its behaviour is unchanged.

        ``should_stop`` may be sync or async: ``request.is_disconnected`` is a
        coroutine function, a socket-driven caller's flag read is not, and a
        caller forced to wrap a plain bool in a coroutine would be a caller
        invited to get it wrong.
        """
        if handle is not None and handle.stopped:
            return True
        if should_stop is None:
            return False
        res = should_stop()
        if inspect.isawaitable(res):
            res = await res
        return bool(res)

    _last_disconnect_check = 0.0
    _is_req_disconnect = (
        handle is None
        and should_stop is not None
        and getattr(should_stop, "__name__", "") == "is_disconnected"
    )

    async def _stop_on_frame(frame_type: Any) -> bool:
        """Per-frame stop check: always immediate for named handles and custom
        predicates; throttles Starlette ``request.is_disconnected`` on unnamed
        turns during high-rate token bursts (still unthrottled on ``final``)."""
        nonlocal _last_disconnect_check
        if _is_req_disconnect and frame_type in ("text", "thinking"):
            now = time.monotonic()
            if now - _last_disconnect_check < 0.05:
                return False
            _last_disconnect_check = now
        return await _stop()

    async def _steer() -> str:
        """The note a second window queued for this turn, or "" (v1.242.0).

        THE SILENT FAILURE THIS PREVENTS: a correction the user typed while
        the turn was working that the turn never reads — and a surface that
        showed it as delivered anyway.

        Consulted at the TOOL-ROUND BOUNDARY and nowhere else, because that is
        the one place this loop is already re-entrant and already checks for
        stop. It cannot interrupt a half-generated sentence, and no surface
        built on it may imply that it can (docs/BROWSER-SIDEBAR-PLAN.md §5).

        CONSUMPTION IS THE SIGNAL. The caller learns its note landed by being
        CALLED — this returns text only when that text is about to be appended
        to the turn's messages — so there is no second bookkeeping to drift
        out of step, and no new SSE frame kind (the ``/chat/stream`` wire
        contract is fixed). A caller that queued nothing answers "".

        Sync or async, exactly like ``should_stop``: a socket-driven caller
        that has to narrate the consumption wants to await its own send.
        """
        if steer_source is None:
            return ""
        res = steer_source()
        if inspect.isawaitable(res):
            res = await res
        return str(res or "")

    async def _prep_step(aw):
        """Run ONE preparation stage, abandoned the moment the named turn is
        stopped (v1.312.0). Returns the stage's result, or
        :data:`_PREP_STOPPED` when Stop won.

        THE SILENT FAILURE THIS PREVENTS: a Stop that waits for the slow part
        to finish. Checking Stop BETWEEN stages ends the turn before the next
        one starts, but the stages that take time — a remote memory base, the
        page-by-page OCR of a scanned PDF through the vision model, the
        automatic summary's model call — would each still run to the end.
        Raced against :meth:`TurnHandle.wait_stopped` (the same race
        :func:`_frames_until_stop` runs for the model's stream), the stage is
        CANCELLED: an OCR stops between pages, a model call's stream closes.
        Work already handed to a worker thread finishes on that thread and is
        dropped (v1.228.0 — a cancelled await does not cancel the thread);
        nothing it produced reaches the turn.

        No handle (no ``turn_id``): nothing can name the turn, so the stage is
        awaited in this task exactly as before; a dropped connection still
        cancels it, because Starlette cancels the response on disconnect.
        """
        if handle is None:
            return await aw
        task = asyncio.ensure_future(aw)
        stopped = asyncio.ensure_future(handle.wait_stopped())
        try:
            await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            task.cancel()
            stopped.cancel()
            raise
        stopped.cancel()
        if task.done():
            # Finished first (or in the same tick as the Stop): its result is
            # real; the caller's `_stop()` check right after decides.
            return task.result()
        task.cancel()
        await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved: a failure on the way out is not news
        return _PREP_STOPPED

    # ------------------------------------------------------------------ #
    # PREP — verbatim from chat_complete (kept in lock-step deliberately).
    # Since v1.312.0 it runs INSIDE the stream: the response is already open
    # (and its heartbeat running) while it works, each stage is announced
    # with an additive `phase` frame, and a Stop ends the turn between
    # stages exactly as the round-top check does — no frame, no model call,
    # nothing billed (`_persist_once` has no completions to write).
    # ------------------------------------------------------------------ #
    # FIRST, before any await: the client learns at once that the turn is
    # alive and what it is doing. "recalling" covers the project, the memory
    # fabric, lessons, connector memory and the roster (the grounding below).
    yield _sse("phase", {"phase": "recalling"})
    # ONE retrieval query for the whole turn (v1.141.0): project knowledge,
    # the memory fabric, and toggled connector memory all key off this —
    # composed so short follow-ups inherit the conversation's subject (rule
    # documented + pinned on _compose_recall_query). Attachment RAG keeps
    # the raw last user message for within-file relevance.
    # MIRROR NOTE (lock-step): same line in chat_turn.run_chat_turn —
    # edit both or neither.
    recall_query = _compose_recall_query(body.messages)

    # Persona: a user override/creation wins, then a built-in, then the value
    # is treated as free-text instructions (used verbatim). With NO explicit
    # persona the configured default applies (Pair Z's config.default_persona
    # — getattr because the field lands with Z; "" = the old behaviour).
    # S4: offload blocking sync SQLite helpers (`_resolve_persona`,
    # `_profile_section`) off the event loop and reuse the per-turn cached
    # `resolved_proj` so `_load_project` never runs 4x in one turn.
    # MIRROR NOTE (lock-step): same call in chat_turn.run_chat_turn.
    want = (body.persona or "").strip()
    # Read BEFORE the Environment line since v1.351.0 (G14): a project's
    # default provider decides where the answering model runs. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn reads them at the same seam.
    pid = (body.project_id or "").strip() or None
    _cached_proj = _chat_turn._peek_turn_project(d.platform, pid) if pid else None
    _persona_coro = asyncio.to_thread(
        lambda: _resolve_persona(
            PersonaStore(platform.engine), personas, want,
            getattr(d.platform.config, "default_persona", ""),
        )
    )
    _profile_coro = asyncio.to_thread(_profile_section, d.platform)
    if pid and _cached_proj is _chat_turn._TURN_PROJECT_UNSET:
        persona, _profile_text, resolved_proj = await asyncio.gather(
            _persona_coro,
            _profile_coro,
            asyncio.to_thread(_load_project, d.platform, pid),
        )
        _chat_turn._remember_turn_project(d.platform, pid, resolved_proj)
    else:
        persona, _profile_text = await asyncio.gather(_persona_coro, _profile_coro)
        resolved_proj = _cached_proj if pid else None
    # WHERE THE MODEL RUNS (v1.351.0, G14) — the lock-step copy of
    # chat_turn's: the explicit pick, else the project's default, else the
    # configured default. MIRROR NOTE (lock-step): edit both or neither.
    # YOUR OWN MODEL FOR A SKILL (release C), before anything reads the
    # model. MIRROR NOTE (lock-step): chat_turn's lane at the same seam.
    await _chat_turn.own_model_turn(d, body, harness, project=resolved_proj,
                                    sidebar=tool_ceiling is not None or arm_family is not None)
    _where_provider = (body.provider or "").strip() or (
        (resolved_proj.default_provider or "").strip() if resolved_proj else ""
    ) or str(getattr(getattr(d.platform, "config", None), "default_provider", "") or "")
    # v1.362.0: and its model (MIRROR NOTE, lock-step: chat_turn's lane).
    _where_model = _chat_turn.where_model(body, resolved_proj, getattr(d.platform, "config", None))
    # ONE BUILDER (the intelligence plan, release 12, ``daemon/chat_prompt``):
    # the POST lane builds its prompt with the same parts, in the same order
    # (``chat_prompt.PARTS``), and a test drives both lanes and compares what
    # the model is sent. A model release 9 MEASURED as holding little gets
    # the short variant of three optional parts; any other model, today's
    # prompt. Everything is added BEFORE the planner, so its cost is priced.
    # THIS is the lane a user watches (the drafts fence, the browser
    # section the Build pane asks about), so nothing here is lane-only.
    from ..chat_prompt import ChatPrompt as _ChatPrompt
    from ..chat_prompt import ToolFacts as _ToolFacts
    from ..chat_prompt import holds_little as _holds_little

    _where_line = _chat_turn.model_where_line(d.platform, _where_provider, _where_model)
    _prompt = _ChatPrompt(
        short=await asyncio.to_thread(_holds_little, d.platform, _where_provider, _where_model),
    )
    # v1.415.0: each section a coding session's Context drop-down names is
    # kept by name (the builder's ``pieces``).
    _ctx_pieces = _prompt.pieces
    _browser_block = (
        _browser_section(d, getattr(body, "pane_id", "") or "") if harness is None else ""
    )
    _prompt.head(
        persona=persona, where_line=_where_line, profile=_profile_text,
        coding=harness is not None, browser=_browser_block,
    )
    # (`pid` / `resolved_proj` are read above the Environment line — v1.351.0.)

    # Routing choice & attachment budgets depend ONLY on body + resolved_proj
    # (never on `_grounding`), so hoist them ahead of `_ground()` to overlap
    # grounding-independent `_PrepGroup` tasks concurrently with `_ground()`.
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn does the same at the same seam.
    provider_choice = (body.provider or "").strip() or (
        (resolved_proj.default_provider or "").strip() if resolved_proj else ""
    )
    model_choice = (body.model or "").strip() or (
        (resolved_proj.default_model or "").strip() if resolved_proj else ""
    )
    _budget_prov, _budget_model = _chat_turn._resolve_auto_budget_pair(
        d.platform, body, provider_choice, model_choice, coding=harness is not None
    )
    _inline_budget, _rag_budget, _rag_k = _attachment_budgets(
        d,
        _budget_prov or d.platform.config.default_provider,
        _budget_model or d.platform.config.default_model,
    )
    _prep_group = prep if prep is not None else _chat_turn._PrepGroup()
    from ...documents.sources import SourceTurn

    _fig_turn = SourceTurn(
        thread_id=str(getattr(body, "thread_id", "") or ""),
        turn_id=str(getattr(body, "turn_id", "") or ""),
        engine=d.platform.engine,
    )
    if await _stop():
        return
    # Reuse the folder skill pre-resolved by stream_chat_turn when present.
    _skill_early = (
        pre_skill
        if pre_skill is not None
        else (await _chat_turn.turn_skill_async(d.platform, body) if (getattr(body, "skill", "") or "").strip() else None)
    )
    _skill_turn_id = _chat_turn.skill_turn_key(body)
    # Overlap grounding-independent prep steps with `_ground()`, preserving
    # the strict zero-LLM-call Stop guarantee during `recalling` (only start
    # `_prepare_attachments` early when `body.attachments` is empty — carried
    # thread files only — so new attachments never call OCR/embedder/promptguard
    # during `recalling` or before `reading_files`; `resources` stays after
    # `wait_for_starting_packs`; `arming` and `start_route_first` stay after
    # `_ground()` & `await _stop()`).
    if not getattr(body, "attachments", None):
        _prep_group.start("attachments", _prepare_attachments(
            d, body,
            inline_budget=_inline_budget, rag_budget=_rag_budget, rag_k=_rag_k,
            provider_choice=provider_choice, model_choice=model_choice,
            project_root=(
                (resolved_proj.root or "") if resolved_proj is not None else ""
            ),
            sources=_fig_turn,
        ))
    if wants_page_section(body):
        _prep_group.start("page", _page_context_section(d, body))
    if getattr(body, "thread_refs", None):
        _prep_group.start("refs", read_thread_refs(
            d, body, provider=provider_choice or d.platform.config.default_provider,
        ))
    if _skill_early is not None:
        _prep_group.start("skill", asyncio.to_thread(
            _chat_turn.skill_playbook, d.platform, body, _skill_early,
            _chat_turn._context_window(d, _budget_prov, _budget_model),
        ))
    if (getattr(body, "workspace_dir", "") or "").strip():
        _prep_group.start("workspace", _chat_turn._none_on_error(asyncio.to_thread(
            _resolve_tool_workspace,
            d.platform.config.home / "uploads",
            body.workspace_dir or "",
            (resolved_proj.root or "") if resolved_proj is not None else "",
        )))

    # GROUNDING (v1.311.0) — the ONE helper chat_turn.run_chat_turn calls at
    # the same seam: the project block, lessons, memory index, fabric,
    # connector memory, roster and saved workflows run at ONCE and off the
    # loop, and are joined in the fixed order the prompt has always had (the
    # roster + saved workflows after the attachments and the "/" skill). THIS
    # is the lane the dashboard watches, so it is the lane whose "Thinking…"
    # the serial chain lengthened. MIRROR NOTE (lock-step): chat_turn.
    # v1.312.0: raced against Stop (`_prep_step`) — a wedged remote memory
    # base no longer holds a stopped turn.
    # BRAIN PROFILE (v1.406.0): built BESIDE the grounding, raced against
    # Stop with it; its block joins right BEFORE the grounding. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn does the same at the same seam.
    async def _ground():
        return await asyncio.gather(
            _gather_grounding(
                d, body, pid=pid, resolved_proj=resolved_proj, recall_query=recall_query,
            ),
            _chat_turn.brain_turn(d, pid, recall_query, writers=normalize_trust(trust) != TRUST_LOW),
        )

    _ground_out = await _prep_step(_ground())
    if _ground_out is _PREP_STOPPED or await _stop():
        return
    _grounding, _brain = _ground_out
    # v1.420.0 (C3.7, PROMPT ORDER FOR THE CACHE): the query-dependent
    # sections are kept in the builder's ``tail`` and joined LAST (beside the
    # newest message for a plain chat reply), priced with the rest.
    _grounding.live_beside = _stable.active  # release 7: no live figure in the head
    _prompt.grounding(_grounding, _brain, body, platform)
    # v1.506.0 (north-star plan 6.10): a turn cut to the browser's tools (the
    # sidebar's ceiling) is told so in one fixed line: what the sidebar does,
    # and that anything else is done in the Iron Jarvis window. Stable text,
    # before the planner. Stream lane only: no POST turn has a ceiling. The
    # sidebar hands its ceiling as the armed family too
    # (browser/panel.PanelConversation); a coding attempt's ceiling
    # (harness/attempts) arms no family and is no sidebar.
    if tool_ceiling is not None and arm_family is not None:
        from ...browser.panel import CEILING_LINE as _CEILING_LINE

        _prompt.ceiling(_CEILING_LINE)
    # Release 7: the switched-on extensions' tools this chat was already sent
    # stay, in their order (``keep_conn``). MIRROR NOTE (lock-step).
    conn_tools = _stable.keep_conn(d, _grounding.conn_tools, _chat_turn._MAX_CONNECTOR_TOOLS)

    # TEXT-ONLY PICK (v1.125.0), decided HERE (v1.330.0) — the lock-step copy
    # of chat_turn's: before the roster and the exit lines are final, so a
    # turn that cannot use tools is never offered a hand-off it cannot make.
    # A turn that can use tools keeps its prompt byte for byte.
    text_only_pick = _chat_turn.is_text_only_pick(d, body, provider_choice, model_choice)
    if text_only_pick:
        _prompt.text_only()
        _grounding.text_only = True
    # IJ HARNESS MODE (v1.366.0) — the lock-step copy of chat_turn's: the
    # dialect, the coding tools (the ask tier ask-armed: this lane cards) and
    # the component tree, decided once here, before the roster and exit lines
    # are final and before the planner. None on every other turn.
    _harness = None
    _harness_rules = ""
    if harness is not None:
        _harness, _harness_rules = await _chat_turn._build_harness(
            d, body, harness, provider=provider_choice, model=model_choice,
            resolved_proj=resolved_proj, grounding=_grounding, stream=True,
            low_trust=normalize_trust(trust) == TRUST_LOW,
            tool_ceiling=tool_ceiling,
            approval_mode=normalize_approval_mode(getattr(body, "approval_mode", "")),
            text_only=text_only_pick,
            # v1.367.0: a Build session's plan mode (lock-step), and ask_user
            # only when this client draws the question card.
            plan_mode=plan_mode,
            ask_user=bool(getattr(body, "mcp_cards", False)),
            # v1.377.0 (lock-step): a Build session's commands find the
            # user's tools — its model is told so.
            session_id=_tool_session,
        )
        _prompt.coding_exits(_harness)
        _grounding.harness = True
    # BRAIN PROFILE (v1.406.0 review): no brain tool in this turn (text-only
    # model, coding session) → rules that name none.
    if text_only_pick or _harness is not None:
        _prompt.brain_without_tools(_brain)

    # PREPARATION AT THE SAME TIME (v1.332.0, speed S2) — start the remaining
    # grounding-dependent steps (`attachments` when present, `resources` after
    # `wait_for_starting_packs`, `arming` with `_grounding.apps_on`, and
    # `start_route_first` after `await _stop()`). MIRROR NOTE (lock-step):
    # chat_turn.run_chat_turn.
    if not _prep_group.has("attachments"):
        _prep_group.start("attachments", _prepare_attachments(
            d, body,
            inline_budget=_inline_budget, rag_budget=_rag_budget, rag_k=_rag_k,
            provider_choice=provider_choice, model_choice=model_choice,
            project_root=(
                (resolved_proj.root or "") if resolved_proj is not None else ""
            ),
            sources=_fig_turn,
        ))
    if getattr(body, "resources", None):
        _prep_group.start("resources", read_turn_resources(d, body))
    # A harness turn arms its own set (v1.366.0) — the sentence pass is not run.
    if not text_only_pick and _harness is None:
        # ENVELOPE TOOL CAP (v1.202.0) — the lock-step twin of the consult
        # in `chat_turn.run_chat_turn`; see the reasoning there. The cap is
        # about a weak model facing a wide menu; explicit user tool picks
        # are consent and the autoselect contract already protects them.
        # Resolved for the model that will ANSWER (explicit/project pin,
        # else the config default route); trusted (cloud/CLI/mock) and
        # unmeasured profiles answer None -> arming byte-identical.
        # MIRROR NOTE (lock-step): edit both or neither.
        _env_model = model_choice or d.platform.config.default_model
        _tool_cap: "int | None" = None
        try:
            _profiler = getattr(
                d.platform.providers, "capability_profile", None
            )
            if _profiler is not None:
                _tool_cap = _profiler(
                    provider_choice or d.platform.config.default_provider,
                    _env_model,
                ).max_tools()
        except Exception:  # noqa: BLE001 — never break a turn
            _tool_cap = None
        # OFF THE EVENT LOOP (v1.196.0) — the lock-step twin of the hop in
        # `chat_turn.run_chat_turn`; see the reasoning there. This lane
        # matters more, not less: it is the one the user watches token by
        # token, so a parked loop here reads as the app having died.
        # v1.358.0: the named apps that are connected ride along so only a
        # connected app takes a search over from the web. MIRROR NOTE
        # (lock-step): chat_turn.run_chat_turn passes the same `arming_kw`.
        _prep_group.start("arming", asyncio.to_thread(
            _resolve_armed_tools, d, body, _tool_cap, **_chat_turn.arming_kw(_grounding)
        ))
    # v1.489.0: Iron Jarvis looks the message up itself, beside the rest of
    # the preparation. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    # Intent-first release 2: what it understood (or why it did not run) is
    # kept on the reply's usage row (`_understood`). MIRROR NOTE (lock-step).
    from ...capability_search.understood import Understood as _Understood
    from ...harness import local_tuning as _local_tuning_mod

    _understood = _Understood()
    _is_route_local, _, _ = _local_tuning_mod.is_verified_local_coding_target(
        d.platform, provider_choice, model_choice, coding=_harness is not None
    )
    if _harness is not None and bool(getattr(_harness, "is_local", True)) and _is_route_local:
        # v1.804.0: skip redundant capability_search.route_request LLM round-trip
        # on local coding harness turns (lock-step: chat_turn.py).
        _chat_turn._set_chat_step(None)
        _understood.off = "not_plain"
        _route = None
    else:
        _route = _chat_turn.start_route_first(
            _prep_group, d, body, provider_choice, model_choice,
            low_trust=normalize_trust(trust) == TRUST_LOW,
            plain_chat=_harness is None and not text_only_pick,
            record=_understood,
            # Intent-first release 4: a surface whose own tool list leaves the
            # lookup out (the browser sidebar) is not asked (lock-step: the POST
            # lane has no such list).
            tool_ceiling=tool_ceiling,
            harness=_harness,
        )

    # Attachments: text formats extracted inline (scans via OCR), images to
    # VISION. SHARED IMPLEMENTATION (v1.174.0): this lane and
    # chat_turn.run_chat_turn both call `_prepare_attachments`. It was a
    # hand-copied block in each until a scanned PDF — no text layer, "0
    # indexed sections", half of a real tax folder — had to be fixed in
    # both; the copy in THIS lane is the one the dashboard runs, so a
    # single-lane fix is a fix the user never sees. Do not re-inline it.
    # v1.312.0: "reading_files" ONLY when the turn carries attachments — the
    # page says "Reading your files…" from this frame, and saying it on a
    # plain "hello" would be the bubble lying about what the daemon does.
    # Raced against Stop: a scanned PDF's OCR stops between pages.
    if getattr(body, "attachments", None):
        yield _sse("phase", {"phase": "reading_files"})
    _attached = await _prep_step(_prep_group.take("attachments"))
    if _attached is _PREP_STOPPED or await _stop():
        return
    images, attach_block = _attached
    # Release 7: the files' own text is what was FOUND (inside the fence);
    # Iron Jarvis's own lines about them are read last. It all rides ONCE,
    # beside this message.
    _prompt.attachments(_stable, attach_block)
    # THE PAGE THE USER IS ASKING ABOUT (v1.325.0) — the lock-step copy of
    # chat_turn's: the ONE helper, at the attachments seam, under an
    # attachment's policy, raced against Stop like the attachments.
    if _prep_group.has("page"):
        _page = await _prep_step(_prep_group.take("page"))
        if _page is _PREP_STOPPED:
            return
        _prompt.page(_page)  # release 7: it carries its own fence
    # RESOURCES FROM THE USER'S APPS (v1.324.0) — the lock-step copy of
    # chat_turn's: the ONE helper, at the attachments seam, raced against Stop
    # like the attachments. Only a turn that carries resources pays anything.
    resources_receipt: list[dict[str, Any]] = []
    if _prep_group.has("resources"):
        _res = await _prep_step(_prep_group.take("resources"))
        if _res is _PREP_STOPPED:
            return
        _res_block, resources_receipt = _res
        _prompt.resources(_res_block)
    # EARLIER CHATS THE USER POINTED TO (v1.326.0) — the lock-step copy of
    # chat_turn's: the ONE helper, at the attachments seam, raced against Stop
    # like the attachments. Only a turn that carries thread_refs pays anything.
    thread_refs_receipt: list[dict[str, Any]] = []
    if _prep_group.has("refs"):
        _refs = await _prep_step(_prep_group.take("refs"))
        if _refs is _PREP_STOPPED:
            return
        _refs_block, thread_refs_receipt = _refs
        _prompt.refs(_refs_block)  # release 7: it carries its own fence

    # REPORTS YOU CAN ANSWER (idea 39, 39-c): the newest message before the
    # person's is a report of a schedule, watcher or goal: the model is told
    # which record "it" is, before the planner (its cost is priced), and the
    # arming below adds that record's ONE change tool (visible, on a card).
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn says the same record
    # and that changing it needs the chat page (it shows no card).
    from ...agents import report_shape as _report_shape

    _answered = await asyncio.to_thread(
        _report_shape.answered_report, d.platform.engine, getattr(body, "thread_id", ""), body.messages,
    )
    _answer_tool = ""
    if _answered is not None and _answered.get("tool") and bool(getattr(body, "auto_tools", True)) and (
        d.platform.registry.get(_answered["tool"]) is not None
    ):
        _answer_tool = _answered["tool"]
    # H-1 (39-c review): a record whose name stays on this PC arms nothing
    # (its "tool" is empty) and is answered with the page that changes it.
    _prompt.report(_report_shape.answer_lines(
        _answered, can_ask=True if _answer_tool else (False if (_answered or {}).get("home") else None),
    ))

    if (body.skill or "").strip():
        sk = _skill_early if _skill_early is not None else await _chat_turn.turn_skill_async(d.platform, body)
        if sk is None:
            # The 404 is `_eager_checks` (v1.312.0); a skill that vanished
            # between that check and here (the registry repopulates in place)
            # — or (v1.417.0) a folder skill the eager check could not read
            # without blocking — is said in the stream, in the same words.
            yield _sse("error", _with_unread_steers({"detail": f"no such skill: {body.skill}"}, handle))
            return
        # v1.298.0: an external-root or agent/proposal-made skill is SCANNED
        # (skills/framework.guarded_instructions — the inject rule); the
        # user's own and builtin skills ride verbatim. v1.417.0: what rides is
        # Claude Code's own invocation (``chat_turn.skill_playbook``: the base
        # directory line and the body with its ARGUMENTS filled), whole up to
        # ``native.INVOKE_CHARS``. MIRROR NOTE (lock-step): chat_turn.
        # v1.332.0: started with the other prep steps above; read inline only
        # when the registry gained the skill since then.
        _playbook = await (
            _prep_group.take("skill") if _prep_group.has("skill") else asyncio.to_thread(
                _chat_turn.skill_playbook, d.platform, body, sk,
                _chat_turn._context_window(d, provider_choice, model_choice),
            )
        )
        # Release 7, fourth check: the person's own request, never shed with
        # the block: it rides at the end of the instructions.
        _prompt.skill(sk.name, _playbook)
        # Count chat skill usage off-loop so SkillCurator does not auto-archive
        # active chat skills after 14 days. MIRROR NOTE (lock-step): chat_turn.py.
        await asyncio.to_thread(
            _chat_turn.record_chat_skill_use, d.platform, sk.name, body, turn_id=_skill_turn_id,
        )

    # CAPABILITY ROSTER (v1.139.0) + SAVED WORKFLOWS (v1.170.0), computed in
    # the grounding gather above and appended in their old place — after the
    # skills section, before the tools block and BEFORE the budget planner
    # runs, so their cost is priced (the repo rule). This is the lane the
    # dashboard uses, so skipping them here would make the model roster- and
    # workflow-blind on every real turn. Release 7: the roster carries each
    # agent's live state and counts, so for a plain chat reply it joins the
    # tail (a standing note beside the newest message).
    _prompt.roster(_grounding)

    # WORKSPACE GROUNDING (v1.210.0) — the lock-step copy of chat_turn's
    # injection: a chat bound to a folder (the Build pane's per-pane chat
    # sends `workspace_dir` every turn) has that folder NAMED in the
    # prompt, regardless of whether any tools arm. THIS lane is the one
    # the Build pane actually POSTs to, so skipping it here would leave
    # the live bug in place exactly where it was reported. Resolved at
    # most ONCE per turn (the armed branch below reuses this tuple for
    # its ToolContext), off the event loop (v1.153.1), and BEFORE the
    # budget planner so its cost is priced (the repo rule).
    # MIRROR NOTE (lock-step): same block in chat_turn.run_chat_turn —
    # edit both or neither.
    _ws_resolved: "tuple[Path, bool] | None" = None
    # THE TASK'S DELIVERABLES (v1.481.0): MIRROR NOTE (lock-step):
    # chat_turn.run_chat_turn makes the same calls at the same seams.
    _deliv = None
    # v1.495.0: the plain chat reply's check-again loop. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn.
    _until = _chat_turn.until_done_for_turn(_harness, text_only_pick)
    if _prep_group.has("workspace"):
        # Started with the other prep steps above (v1.332.0). Resolution
        # MKDIRs a folder the user picked; that can fail, and None
        # (`_none_on_error`) renders the honest "not accessible" wording
        # rather than a grounding claim tools cannot back.
        _ws_resolved = await _prep_group.take("workspace")
        if _harness is None and not text_only_pick:
            _deliv_wall = await _chat_turn.deliverables_client_wall(d.platform, body)
            _deliv = await _chat_turn.TurnDeliverables.start(
                body.messages, _ws_resolved, client_wall=_deliv_wall,
            )
            if _deliv is not None:
                _ws_resolved = _deliv.resolved(_ws_resolved)
        _prompt.folder(_workspace_grounding_block(body.workspace_dir, _ws_resolved))
        if _deliv is not None:
            _prompt.deliverables(_deliv.prompt())

    # IJ HARNESS (v1.366.0): the folder's own instruction files (when the
    # grounding did not already carry them) and the component tree, at the
    # Tools seam and BEFORE the planner so their cost is priced.
    if _harness is not None:
        _prompt.coding(_harness_rules, _harness)

    # CONTEXT PROTECTION (v1.146.0) + COMPACTION (v1.153.0) — the lock-step
    # copy of chat_turn's. MIRROR NOTE: edit both or neither.
    # v1.312.0: Stop is checked BEFORE the compaction — its automatic summary
    # is a paid model call, the one a Stop pressed during grounding must
    # never let start — and raced against it while it runs. "summarizing" is
    # announced from INSIDE `_apply_compaction` (`on_summarize`), the moment
    # the summary's model call starts and only then: a cached summary or a
    # window below the ceiling says nothing.
    if await _stop():
        return
    _summarizing = asyncio.Event()
    # v1.420.0 (C3.7): priced WITH the query tail (it is sent, last).
    _system_before_compaction = _prompt.whole()
    # v1.630.0: the blocks sent again beside earlier messages are part of how
    # full the chat is. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    _held_beside = await _stable.held_beside(d, body, _budget_prov, _budget_model)
    _compaction = asyncio.ensure_future(_apply_compaction(
        d, body, _prompt.whole(), _budget_prov, _budget_model,
        on_summarize=_summarizing.set, riders=_held_beside,
    ))
    _said_summarizing = False
    _summary_started = asyncio.ensure_future(_summarizing.wait())
    _stop_wait = (
        asyncio.ensure_future(handle.wait_stopped()) if handle is not None else None
    )
    try:
        while not _compaction.done():
            _waits = {_compaction}
            if not _summary_started.done():
                _waits.add(_summary_started)
            if _stop_wait is not None:
                _waits.add(_stop_wait)
            await asyncio.wait(_waits, return_when=asyncio.FIRST_COMPLETED)
            if _stop_wait is not None and _stop_wait.done() and not _compaction.done():
                # Stop during the summary: its model call is cancelled (the
                # adapter closes its stream / kills a CLI) and nothing it
                # wrote is cached or used.
                _compaction.cancel()
                await asyncio.wait({_compaction})
                if not _compaction.cancelled():
                    _compaction.exception()
                return
            if _summarizing.is_set() and not _said_summarizing:
                _said_summarizing = True
                yield _sse("phase", {"phase": "summarizing"})
    except BaseException:
        _compaction.cancel()
        raise
    finally:
        for _w in (_summary_started, _stop_wait):
            if _w is not None and not _w.done():
                _w.cancel()
    if _summarizing.is_set() and not _said_summarizing:
        # A summary that ran and finished inside one wake-up: still said, in
        # order, before "choosing_tools".
        yield _sse("phase", {"phase": "summarizing"})
    _ctx_system, _ctx_messages, context_report = _compaction.result()
    # A stored summary the compaction added joins the head (lock-step).
    _prompt.split(_ctx_system)
    if await _stop():
        return
    plan = _plan_context(
        d, body, _prompt.whole(), _budget_prov, _budget_model, messages=_ctx_messages
    )
    # Release 6: the size of each part of this reply's prompt, as it began
    # (it reads; nothing sent changes). MIRROR NOTE (lock-step): chat_turn.
    await asyncio.to_thread(
        _chat_turn.note_reply_parts, d, _facts, context_report,
        system_before=_system_before_compaction, system=_ctx_system,
        messages=_ctx_messages, harness=_harness, harness_rules=_harness_rules,
        grounding=_grounding, brain=_brain, pieces=_ctx_pieces, plan=plan,
        riders=_held_beside,  # v1.630.0: the parts add up to the meter (lock-step)
    )
    _prompt.summary(plan)
    msgs: list[LLMMessage] = [
        LLMMessage(role=m["role"], content=m["content"]) for m in plan.messages
    ]
    if images and msgs:
        for m in reversed(msgs):
            if m.role == "user":
                m.images = images
                break
    # v1.391.0 (a coding session's reply resumed after a restart): the cut-off
    # turn's own rounds — every tool call with its results, each call that
    # was running answered — and the resume note go right after the question
    # (the planned history ends with it). They are the GROWING part of the
    # turn (`_head` below stays right after the question), so the in-turn
    # budget fits them like any round. None for every other turn: nothing.
    _resume_head: "int | None" = None
    if reply_record is not None and getattr(reply_record, "resume_tail", None):
        _resume_head = len(msgs)
        msgs.extend(reply_record.resume_tail)

    # An EXPLICITLY picked text-only model (`text_only_pick`, decided above by
    # `_chat_turn.is_text_only_pick` before the roster joined the prompt) is
    # served TEXT-ONLY — no armed tools, no exit tools — with a note when
    # tools were explicitly requested (v1.125.0). Default/auto routes keep
    # full capability routing.
    # ENVELOPE ADAPTATION DISCLOSURE (v1.202.0): non-null exactly when the
    # capability envelope narrowed this turn's arming (the tool cap below)
    # — null on every trusted/unmeasured route, which is the common case.
    # The text-only branch never arms, so nothing there can bend.
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn carries the same
    # computation — edit both or neither.
    envelope_adapted: "dict[str, Any] | None" = None
    # TRUST (v1.298.0) — ONE mutable record for the whole turn; the loop in
    # ``gen()`` below closes over it and mutates it (a taint), so it is a
    # dict, never three locals. ``trust`` (``"low"``) comes from an
    # unattended door — the comm poller passes it for a phone turn.
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn carries the same record.
    from ..mcp_turn import resources_flagged as _resources_flagged

    _res_flagged, _res_flag_src = _resources_flagged(resources_receipt)
    _trust_state: dict[str, Any] = {
        "low": normalize_trust(trust) == TRUST_LOW,
        "tainted": _res_flagged,
        "reason": (
            _chat_turn.taint_reason(_res_flag_src, "prompt_injection")
            if _res_flagged
            else (
                (" ".join(str(trust_reason or "").split()) or "started in low trust")
                if normalize_trust(trust) == TRUST_LOW
                else ""
            )
        ),
        "kept": [],
    }
    if reply_record is not None and hasattr(reply_record, "watch_trust"):
        # v1.423.0 (Wave 3 lane D, item 5): a coding session's reply record
        # reads THIS record live, so a reply the user stops right after a
        # flagged read keeps its low trust on its saved line (a stop has no
        # done or error frame to carry it). Stream lane only: the POST lane
        # has no coding session.
        reply_record.watch_trust(_trust_state)
    # v1.353.0 (G40): set by the arming pass when this turn wanted media and
    # no media service is connected; read by the Tools line. MIRROR NOTE
    # (lock-step): chat_turn.run_chat_turn keeps the same flag.
    _media_unready = False
    # v1.473.0: the skills this message fits (set by the arming branch).
    _skills_offered: list[str] = []
    _arm_ceiling: "int | None" = None
    # Intent-first release 4: the arming pass's answer, for the word rules'
    # picks that may give way (``give_way_order``). MIRROR NOTE (lock-step).
    _selection: Any = None
    if text_only_pick:
        armed, auto_armed, ask_armed = [], [], []
        tool_specs = []
    elif _harness is not None:
        # IJ HARNESS (v1.366.0) — the lock-step copy of chat_turn's branch:
        # the plan's coding set past the six-named-tool cap ONLY here. Its
        # allow tier is armed (granted), its ask tier (shell, process_start,
        # process_write) ask-armed — VISIBLE, never granted, so a call cards
        # unless the user chose auto-approve. The ceiling, low trust and Local
        # only were applied by the plan; the model sees the DIALECT's specs
        # and no exit tools (a harness turn never escalates).
        yield _sse("phase", {"phase": "choosing_tools"})
        armed, auto_armed = list(_harness.plan.armed), []
        ask_armed = list(_harness.plan.ask)
        if _trust_state["low"] or _trust_state["tainted"]:
            from ...harness.mode import CODING_TOOLS as _CODING

            _kept_now = deny_names(bool(_trust_state["tainted"]), registry=d.platform.registry)
            _kept_coding = kept_away(
                [n for n in _CODING if d.platform.registry.get(n) is not None],
                registry=d.platform.registry,
            )
            _kept_extra = [t for t in [*armed, *ask_armed] if t in _kept_now and t not in _kept_coding]
            _trust_state["kept"] = _kept_coding + _kept_extra
            armed = [t for t in armed if t not in _kept_now]
            ask_armed = [t for t in ask_armed if t not in _kept_now]
            tool_specs = [
                s for s in _harness.specs(d.platform.registry) if s.get("name") not in _kept_now
            ]
        else:
            tool_specs = _harness.specs(d.platform.registry)
        # v1.415.0: what fills the conversation, part by part — the coding
        # session's Context drop-down (additive; MIRROR NOTE, lock-step:
        # chat_turn.run_chat_turn).
        await asyncio.to_thread(
            _chat_turn.harness_context_breakdown,
            d, context_report, system_before=_system_before_compaction,
            system=_ctx_system, messages=_ctx_messages, harness=_harness,
            harness_rules=_harness_rules, grounding=_grounding, brain=_brain,
            pieces=_ctx_pieces, tool_specs=tool_specs,
        )
    else:
        # v1.312.0: the last preparation stage — said, then done. A text-only
        # pick arms nothing and so says nothing.
        yield _sse("phase", {"phase": "choosing_tools"})
        # The envelope's tool cap and the arming pass (off the event loop,
        # v1.196.0) were started with the other prep steps above (v1.332.0).
        # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        _selection = await _prep_group.take("arming")
        armed, auto_armed = _selection
        # v1.473.0: the skills this message fits (for the Tools seam below).
        _skills_offered = list(getattr(_selection, "skills", ()) or ())
        _arm_ceiling = getattr(_selection, "ceiling", None)
        # Release 7: the readers this chat already holds stay (a definition
        # to send, never a permission). MIRROR NOTE (lock-step): chat_turn.
        armed, auto_armed = _stable.keep_auto(
            d, body, armed, auto_armed, _tool_cap, _chat_turn._MAX_ARMED_TOOLS,
            provider=provider_choice,
        )
        # "adapted" MUST MEAN THE LOOP BENT, not that a budget existed —
        # the gate is the MEASURED drop signal, and the number printed is
        # the ceiling that actually bit (lock-step twin of chat_turn's
        # disclosure gate; the two reviewer repros — plain "hello" under a
        # cap, and 5 explicit picks under a cap of 3 — are pinned in
        # tests/test_chat_envelope_v1202.py for BOTH lanes).
        if _selection.dropped > 0:
            envelope_adapted = {
                "model": _env_model,
                "changes": [f"tool_cap:{_selection.ceiling}"],
            }
        armed += [t for t in conn_tools if t not in armed]
        # BRAIN PROFILE (v1.406.0): the brain tools, before the low-trust
        # filter. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        armed += _chat_turn.brain_armed(d, _brain, armed)
        # ARMED BY SURFACE (v1.262.0): a caller that IS a browser surface hands
        # the whole `browser_*` family in `arm_family`. Sorted by each tool's
        # OWN `min_access`, never by a list written here: the read tier joins
        # `armed` (below, `overrides` makes that a grant — the same grant the
        # autoselect pass already gives any browser-shaped sentence: READ
        # tools, three gates ahead of any disclosure), the acting tier is held
        # for `ask_armed` — VISIBLE, NEVER GRANTED. Both then pass through the
        # access gate, which strips the acting tier at read_only and all but
        # the status tool at off; the ceiling below applies last, as always.
        _family_ask: list[str] = []
        # A TASK RECORDED IN THE BROWSER (v1.458.0), picked from the chat's "/"
        # menu: the skill is a browser agent's playbook, so the browser tools
        # are armed BY SURFACE exactly as the sidebar's are — the reading tools
        # armed, the acting ones visible and asking. Never by a sentence; only
        # a skill whose file says ``created_by: recording``. THIS LANE ONLY:
        # the POST lane cannot show the cards an acting step needs.
        _arm_family = arm_family
        if not _arm_family and (getattr(body, "skill", "") or "").strip():
            from ...browser.recording import recorded_skill as _recorded_skill

            if _recorded_skill(d.platform, body.skill):
                from ...browser.panel import browser_tool_ceiling as _browser_ceiling

                _arm_family = _browser_ceiling(d.platform)
        if _arm_family:
            _reg = d.platform.registry
            _read_tier, _act_tier = [], []
            for _fname in sorted(_arm_family):
                _ftool = _reg.get(_fname)
                if _ftool is None:
                    continue
                _fmin = getattr(_ftool, "min_access", "") or ""
                if _fmin == "interactive":
                    _act_tier.append(_fname)
                elif _fmin == "read_only" or _fname == _BROWSER_STATUS_TOOL:
                    _read_tier.append(_fname)
            armed += [t for t in _read_tier if t not in armed]
            auto_armed += [t for t in _read_tier if t not in auto_armed]
            armed = _filter_browser_tools(d, body, armed)
            auto_armed = [t for t in auto_armed if t in armed]
            _family_ask = [
                t for t in _filter_browser_tools(d, body, _act_tier) if t not in armed
            ]
        # ASK-TIER ARMING (v1.187.0): show the model the host-reach verbs
        # this message signals a need for — VISIBLE, never GRANTED. They
        # join tool_specs so the model can call them, and deliberately
        # never join `armed`/`overrides`/`armed_grant`, so a call pauses
        # the turn for the user's approval (the mid-turn ask below). THIS
        # LANE ONLY: the non-stream lane serves headless callers (the comm
        # poller, the phone) where nobody is present to answer, and arming
        # a question no one can hear just manufactures denials.
        ask_armed = []
        if bool(getattr(body, "auto_tools", True)):
            from ...tools.autoselect import select_ask_tools

            ask_armed = [
                t for t in select_ask_tools(_last_user_text(body.messages))
                if t not in armed
            ]
            # SETTINGS FROM CHAT (redesign S3) and RECORDS FROM CHAT (S5): the
            # ask-tier change tools for a setting the message asks to change,
            # and the record tools it names (changing or removing a schedule /
            # workflow, a channel's two-way switch, connecting a channel or an
            # app; v1.434.0, Wave 2 group E: CREATING a schedule, goal,
            # webhook or watcher, and RUNNING a saved workflow). VISIBLE but
            # never granted — a call renders the ordinary card. Stream lane
            # only (a card needs someone to answer it). One function, the one
            # the arming table drives (chat_turn.settings_ask_tools). The
            # WHOLE matching runs OFF THE LOOP (v1.434.0 review: it reads the
            # message, and with a run verb every saved workflow's name, over
            # the full text — a pasted document is not short), together with
            # the saved workflows' names (one SQLite read, only when a run
            # verb is there).
            from ...settings.records import saved_workflow_names, wants_workflow_names

            # Next leaps 38-a (Chat beside): the page the side chat is
            # beside adds its own record tools. Passed only when set.
            _page_path = str(getattr(getattr(body, "page_context", None), "path", "") or "")

            def _settings_and_records(text: str, armed_now: list, ask_now: list) -> list:
                names = saved_workflow_names(d.platform) if wants_workflow_names(text) else []
                # v1.499.0 (clients): the live client names and this turn's
                # own client (its wall rides into this thread), passed only
                # when there are any. STREAM LANE ONLY, like the arming.
                return _chat_turn.settings_ask_tools(
                    d, text, armed_now, ask_now, workflow_names=names,
                    **_chat_turn.client_arming_kw(d.platform),
                    **({"page_path": _page_path} if _page_path else {}),
                    # 39-c: the report being answered (passed only when set).
                    **({"answering": _answer_tool} if _answer_tool else {}),
                )

            ask_armed += await asyncio.to_thread(
                _settings_and_records, _last_user_text(body.messages), list(armed), list(ask_armed),
            )
            # CLIENTS (v1.499.0, the design's guard 5): in a confirmed
            # client's folder, a turn that may keep a preference for every
            # chat may also keep one for this client only. VISIBLE, never
            # granted (the card names the client). THIS LANE ONLY.
            ask_armed += _chat_turn.client_preference_arm(armed, ask_armed, d.platform.registry)
            # LIVE EXCEL (v1.466.0): when this turn can LOOK at the workbook
            # open in Excel, it can also ask to change it. VISIBLE, never
            # granted: a call shows the ordinary card (and the tool's own
            # check cards a deletion or a large overwrite every time). THIS
            # LANE ONLY: the POST lane can show no card.
            if (
                "excel_live_look" in armed
                and "excel_live_edit" not in armed
                and "excel_live_edit" not in ask_armed
                and d.platform.registry.get("excel_live_edit") is not None
            ):
                ask_armed.append("excel_live_edit")
            # LIVE WORD (idea 32-a): the same for the document open in Word.
            # VISIBLE, never granted (the tool's own check cards a change of
            # more than three paragraphs every time). THIS LANE ONLY.
            if (
                "word_live_look" in armed
                and "word_live_edit" not in armed
                and "word_live_edit" not in ask_armed
                and d.platform.registry.get("word_live_edit") is not None
            ):
                ask_armed.append("word_live_edit")
            # LIVE POWERPOINT (idea 32-b): the same for the deck open in
            # PowerPoint. VISIBLE, never granted (the tool's own check cards a
            # removal every time, and words in more than three shapes). THIS
            # LANE ONLY.
            if (
                "slides_live_look" in armed
                and "slides_live_edit" not in armed
                and "slides_live_edit" not in ask_armed
                and d.platform.registry.get("slides_live_edit") is not None
            ):
                ask_armed.append("slides_live_edit")
            # A BATCH OF CHANGES (v1.473.0): a turn that has the script tool
            # AND a file tool a batch may hold (rename, write, edit…) can ask
            # to make many changes at once. VISIBLE, never granted: ONE card
            # lists every change. THIS LANE ONLY (the POST lane shows no card).
            from ...tools.apply_changes import BATCH_TOOLS as _BATCH_TOOLS

            if (
                "tool_script" in armed
                and "apply_changes" not in armed
                and "apply_changes" not in ask_armed
                and d.platform.registry.get("apply_changes") is not None
                and any(t in _BATCH_TOOLS for t in (*armed, *ask_armed))
            ):
                ask_armed.append("apply_changes")
            # APPS BY NAME (v1.354.0, G39): a named app that is connected with
            # tools loaded has them ASK-armed (visible, never granted; the
            # `mcp_call` key cards each call), before the ceiling and the
            # low-trust / local-only filters below. `app_connect` leaves when
            # every named app is already connected and nothing asks to
            # connect. THIS LANE ONLY (the POST lane never ask-arms); both
            # lanes carry the "Apps named in this message" grounding.
            # v1.358.0 (G15/G39): with the registry, an app with more tools
            # than the room has the ones the message asks about armed.
            _app_ask, _app_drop = _chat_turn.named_app_ask_tools(
                _grounding, _last_user_text(body.messages), armed, ask_armed,
                low_trust=bool(_trust_state["low"] or _trust_state["tainted"]),
                local_only=_egress.current_scope().on,
                registry=d.platform.registry,
            )
            ask_armed += [t for t in _app_ask if d.platform.registry.get(t)]
            if _app_drop:
                ask_armed = [t for t in ask_armed if t != "app_connect"]
            # REST HOOKUPS BY NAME (v1.357.0, G84): a message that names one
            # of the user's saved REST hookups ("get contact 42 from Acme
            # CRM") ASK-arms `rest_call` — the mirror of the apps rule above:
            # visible, never granted (every call shows the card; a call that
            # changes something asks every time), not in low trust / local
            # only. THIS LANE ONLY: the POST lane never arms it by name.
            from ...integrations.hookups import named_hookup_ask_tools

            ask_armed += named_hookup_ask_tools(
                d.platform, _last_user_text(body.messages), armed, ask_armed,
                low_trust=bool(_trust_state["low"] or _trust_state["tainted"]),
                local_only=_egress.current_scope().on,
            )
            # WORKSPACE ASK (v1.210.0): a chat BOUND to a folder (the
            # Build pane) is a coding surface — `shell` joins the ask tier
            # so the model can propose a command without the user typing
            # "run" first. Same contract as every other ask_armed entry:
            # VISIBLE (tool_specs), never GRANTED — a call renders the
            # mid-turn ApprovalCard and waits for the human. STREAM LANE
            # ONLY, deliberately: the non-stream lane serves headless
            # callers where nobody is present to answer a card (the
            # documented asymmetry above).
            if (
                (getattr(body, "workspace_dir", "") or "").strip()
                and "shell" not in ask_armed
                and "shell" not in armed
                and d.platform.registry.get("shell") is not None
            ):
                ask_armed.append("shell")
        # USE EXCEL IN THIS CHAT (v1.468.0): the user's own switch armed the
        # look whatever Auto tools says (chat_turn._resolve_armed_tools), so
        # the change tool is offered beside it here too: VISIBLE, never
        # granted, exactly as in the Auto-tools branch above.
        if (
            _chat_turn.excel_now_of(body) is not None
            and "excel_live_look" in armed
            and "excel_live_edit" not in armed
            and "excel_live_edit" not in ask_armed
            and d.platform.registry.get("excel_live_edit") is not None
        ):
            ask_armed.append("excel_live_edit")
        # "Use it in this chat" for Word (idea 32-a): the same, for the
        # document open in Word. VISIBLE, never granted.
        if (
            "word" in (_chat_turn.office_now_of(body) or {})
            and "word_live_look" in armed
            and "word_live_edit" not in armed
            and "word_live_edit" not in ask_armed
            and d.platform.registry.get("word_live_edit") is not None
        ):
            ask_armed.append("word_live_edit")
        # "Use it in this chat" for PowerPoint (idea 32-c): the same, for the
        # deck open in PowerPoint. VISIBLE, never granted (the tool's own check
        # cards a removal every time).
        if (
            "powerpoint" in (_chat_turn.office_now_of(body) or {})
            and "slides_live_look" in armed
            and "slides_live_edit" not in armed
            and "slides_live_edit" not in ask_armed
            and d.platform.registry.get("slides_live_edit") is not None
        ):
            ask_armed.append("slides_live_edit")
        # NO MEDIA SERVICE, KEY UP FRONT (v1.353.0, G40): a sentence that
        # ask-armed `generate_media` on an install with no media service gets
        # `app_connect` in its place — its pixio branch answers with the
        # secure key card — instead of an approval card that then fails. Only
        # the SENTENCE's arming is swapped (an explicit "+" pick is consent
        # and stays; it is only told where the key goes); the vault read is
        # off the loop and bounded, and "cannot tell" arms exactly as before.
        # THIS LANE ONLY for the swap (the POST lane never ask-arms); both
        # lanes say the Tools line below. MIRROR NOTE: chat_turn.run_chat_turn.
        if (
            _chat_turn.MEDIA_TOOL in ask_armed or _chat_turn.MEDIA_TOOL in armed
        ) and await _chat_turn.media_service_ready(d.platform) is False:
            _media_unready = True
            ask_armed = [
                t for t in _chat_turn.swap_media_for_connect(ask_armed, d.platform.registry)
                if t not in armed
            ]
        # The family's acting tier (v1.262.0) — after the sentence pass, so a
        # sentence-armed name keeps its place, and before the ceiling, which
        # bounds it like everything else.
        ask_armed += [t for t in _family_ask if t not in ask_armed]
        # THE CEILING (v1.242.0), applied LAST and to EVERY list that can
        # reach the model. Last for the same reason `_filter_browser_tools` is
        # last: four fill passes and the ask tier each append names, and a
        # bound applied before any of them is a bound that pass can step over.
        # Applied to `armed` BEFORE `overrides` is built below, because that
        # is the line where arming turns into granting.
        # v1.577.0 (`mcp/reach.widen`): the reply's apps' PINNED tools, the
        # app tools this chat's last reply USED, and the app-tool finder join
        # at the tier their app already has (asking here where it is not
        # granted). Before the ceiling and the low-trust / Local only filters
        # below, which apply to them as to every name. MIRROR NOTE
        # (lock-step): chat_turn.run_chat_turn (can_ask=False there).
        # C2-08: preload persisted MCP reach continuity off the event loop
        # before widen_app_reach runs synchronously.
        from ...mcp import reach as _mcp_reach

        _reach_home = getattr(getattr(d.platform, "config", None), "home", None)
        if _reach_home and not _mcp_reach.RECENT.is_loaded(_reach_home):
            await asyncio.to_thread(_mcp_reach.RECENT.load, _reach_home)
        armed, auto_armed, ask_armed = _chat_turn.widen_app_reach(
            d, body, armed, auto_armed, ask_armed, can_ask=True,
            low_trust=bool(_trust_state["low"] or _trust_state["tainted"]),
            tool_ceiling=tool_ceiling,
            kept=_stable.kept_app_tools(),  # release 7 (lock-step)
        )
        if tool_ceiling is not None:
            armed = [t for t in armed if t in tool_ceiling]
            # `auto_armed` must stay a SUBSET of `armed` (the receipt reports
            # it and ~30 call sites unpack the pair) — the identical invariant
            # `_resolve_armed_tools` keeps around the browser filter.
            auto_armed = [t for t in auto_armed if t in tool_ceiling]
            ask_armed = [t for t in ask_armed if t in tool_ceiling]
        # The two EXIT specs are appended here rather than armed, so a ceiling
        # that only filtered `armed` would leave both reachable — and
        # `escalate_to_agent` is the one name that makes a ceiling pointless,
        # because the agent session it starts brings its own full tool set.
        # LOW TRUST (v1.298.0): the kept-away tools leave EVERY list that
        # reaches the model — armed, auto_armed and the ask tier — after the
        # ceiling and before specs/grants, so the model is never shown a
        # tool it must not be talked into. Recorded once for the receipt.
        # MIRROR NOTE (lock-step): chat_turn.run_chat_turn — edit both or
        # neither.
        # Third fix plan (PG3 leftover): `deny_names` — the door's list AND
        # the code tools (`CODE_DENY`), refused at the call — so the model is
        # not shown them and the receipt counts them (lock-step: chat_turn).
        if _trust_state["low"] or _trust_state["tainted"]:
            _kept_now = deny_names(bool(_trust_state["tainted"]), registry=d.platform.registry)
            _trust_state["kept"] = [t for t in [*armed, *ask_armed] if t in _kept_now]
            armed = [t for t in armed if t not in _kept_now]
            auto_armed = [t for t in auto_armed if t not in _kept_now]
            ask_armed = [t for t in ask_armed if t not in _kept_now]
        # LOCAL ONLY (v1.332.0): a tool whose job is to reach the internet
        # (`egress.INTERNET_TOOLS`) leaves EVERY list that reaches the model,
        # whatever armed it — the "+" menu, a skill, the sentence, a saved
        # setup. Same seam as low trust, for the same reason: before specs
        # and grants. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        if _egress.current_scope().on:
            armed = [t for t in armed if t not in _egress.INTERNET_TOOLS]
            auto_armed = [t for t in auto_armed if t not in _egress.INTERNET_TOOLS]
            ask_armed = [t for t in ask_armed if t not in _egress.INTERNET_TOOLS]
        _exit_specs = [
            spec
            for spec in (_ESCALATE_SPEC, _WORKFLOW_DRAFT_SPEC)
            if tool_ceiling is None or spec["name"] in tool_ceiling
        ]
        tool_specs = (
            d.platform.registry.specs(
                armed + ask_armed,
                project_id=getattr(body, "project_id", None),
                workspace=getattr(body, "workspace", None),
                home=d.platform.config.home,
            )
            if (armed or ask_armed)
            else []
        ) + _exit_specs
        # Release 7: the chat's kept order (a tool it already sent keeps its
        # place, a new one goes at the END). MIRROR NOTE (lock-step).
        armed, auto_armed, tool_specs, ask_armed = _stable.settle(
            armed, auto_armed, tool_specs, ask_armed,
        )
    # THE POSTURE (v1.188.0): how the mid-turn ask behaves this turn.
    # Resolved ONCE, for BOTH branches above (a text-only pick still runs
    # the loop, and the loop reads it), so the prompt sentence below and
    # the card predicate can never read two different answers.
    approval_mode = normalize_approval_mode(
        getattr(body, "approval_mode", "")
    )
    # Card-grants made THIS conversation (an approval card's
    # "conversation" answer). Deliberately separate from `armed_grant`,
    # which starts as EVERY armed tool — strict mode must card a
    # write_document that auto-arming granted a moment ago, and a set
    # that begins full would make strict mode a no-op on exactly the
    # common case.
    card_grants: set[str] = set()
    # ACCEPT EDITS / AUTO (v1.406.0 part 2, core/auto_approve): what this turn
    # let through by posture (the receipt's list) and its one judge. MIRROR
    # NOTE (lock-step): chat_turn.run_chat_turn keeps the same record (rules
    # only — the POST lane never calls the judge).
    _auto_state: dict[str, Any] = {"record": _auto.AutoRecord(), "judge": None, "changed": []}
    # STANDING GRANTS (v1.299.0): the scopes this turn's calls run under —
    # chat, plus the RESOLVED project when grounded. Read by the card
    # predicates (a covered call never cards), minted into by an "always"
    # answer, and passed to the registry so its own gate makes the one real
    # decision. MIRROR NOTE (lock-step): chat_turn passes the same scopes.
    _grant_scopes = chat_grant_scopes(pid if resolved_proj is not None else None)
    ctx = None
    if armed or ask_armed:
        from ...tools.base import ToolContext, spend_checks_for, spend_words_for

        # OFF THE EVENT LOOP (v1.195.0, finding 7) — MIRROR NOTE
        # (lock-step): same call in chat_turn.run_chat_turn, edit both or
        # neither. The resolution is stats + resolve()s + a mkdir against a
        # folder the USER picked (network share, unhydrated OneDrive), and
        # THIS is the lane the user is watching when the app goes "Daemon
        # offline". One hop for the whole block, not four.
        # v1.210.0: a BOUND workspace was already resolved by the
        # grounding block above — reuse that tuple (one resolution per
        # turn; the prompt block and this ToolContext must agree on the
        # folder). The hop runs only for the project-root / scratch path.
        if _ws_resolved is not None:
            tool_ws, in_project_folder = _ws_resolved
        else:
            tool_ws, in_project_folder = await asyncio.to_thread(
                _resolve_tool_workspace,
                d.platform.config.home / "uploads",
                body.workspace_dir or "",
                (resolved_proj.root or "") if resolved_proj is not None else "",
            )
        ctx = ToolContext(
            # v1.367.0: "chat", or a Build session's own "build:<id>" (its
            # ledger rows, process tools and kept programs). MIRROR NOTE
            # (lock-step): chat_turn.run_chat_turn.
            workspace=tool_ws, session_id=_tool_session, agent_run_id=_tool_session,
            # v1.276.0 — lock-step: the page's named turn (the chat page's,
            # the sidebar's, a pane's; "" when the caller names none). The
            # risk door's resolver answers only for it, and next leaps 40-b:
            # `registry.invoke` stamps every call's ledger row with it (and
            # `thread_id` below), so the reply lists and undoes ITS changes
            # (`GET /changes?turn_id=`). MIRROR NOTE: chat_turn.run_chat_turn.
            turn_id=str(getattr(body, "turn_id", "") or ""),
            # Redesign S3 — lock-step: per-device settings land on this device.
            device_id=str(getattr(body, "device_id", "") or ""),
            # v1.346.0 — lock-step: the SAVED chat this turn belongs to, so a
            # background generation comes home to it ("" = unsaved chat).
            thread_id=str(getattr(body, "thread_id", "") or ""),
            config=d.platform.config, event_bus=d.platform.event_bus,
            engine=d.platform.engine,
            # v1.200.0: resolved-project tag for artifact sinks. MIRROR
            # NOTE (lock-step): non-stream copy in daemon/chat_turn.py.
            project_id=(pid if resolved_proj is not None else None),
            # v1.481.0: the task's write rules (lock-step: chat_turn).
            task_scope=(_deliv.scope if _deliv is not None else None),
            # v1.549.0 (30-a) — lock-step: the readers record their figures here.
            source_turn=_fig_turn,
            # Idea 33-a — lock-step: the chat's own model, which a recording's
            # notes are offered to when nothing local can write them.
            chat_model=(provider_choice, model_choice),
            # Release 7: the tools armed on this reply ONLY because they
            # stayed for the chat; they do no new work (lock-step).
            stayed_only=_stable.stayed_only(body),
            # Next leaps 16-a: only the dashboard's chat page draws a card
            # under the reply (the search-by-meaning offer): its route asks
            # for the suggestion line (`suggest_preferences`: never a Build
            # pane, the sidebar or a harness attempt) in the chat itself (not a
            # Build session). MIRROR NOTE: chat_turn.run_chat_turn leaves it
            # False (the POST lane draws no card).
            chat_page=bool(suggest_preferences) and _tool_session == "chat",
        )
        # v1.470.0: start the isolated script worker now when `tool_script`
        # is offered, so the model's first script does not wait for a
        # process. Returns at once. MIRROR NOTE (lock-step): chat_turn.
        from ...tools.tool_script import prewarm as _prewarm_script

        _prewarm_script(d.platform, armed, ctx)
        # THE BRIEFS (``ChatPrompt.briefs``): each only beside the tool it is
        # about, among every tool this reply holds (the ones that ask first
        # too): a brief that says "you can click" beside no click tool is a
        # lie. v1.473.0: the skills this message fits are read off the loop
        # (a skill that is not the user's own is scanned).
        _skills_fit = ""
        if _skills_offered:
            _skills_fit = await asyncio.to_thread(
                _chat_turn.skills_offer_block, d.platform, _skills_offered,
                {*armed, *ask_armed},
            )
        _prompt.briefs(_stable, {*armed, *ask_armed}, d.platform, _skills_fit)
        _explicit_now = lambda: [  # noqa: E731
            t for t in armed if t not in auto_armed and t not in conn_tools
        ]
        # v1.366.0: a harness turn's tool guidance is its component tree
        # (rendered before the planner, in the dialect's own names), so the
        # Tools section - which names the REAL tools - is left out. Release 7:
        # built when the request is SENT, from the tool list as it stands
        # then (``facts`` is read at that moment: the ask-first list may be
        # narrowed below), and placed beside the newest message. This lane can
        # show a card, so it says which tools pause for one.
        if _harness is None:
            _prompt.tools(_stable, lambda: _ToolFacts(
                explicit=_explicit_now(), auto_armed=auto_armed, conn_tools=conn_tools,
                armed=armed, held={*armed, *ask_armed}, ask_armed=ask_armed, can_ask=True,
                approval_mode=approval_mode, media_unready=_media_unready,
                tool_ws=tool_ws, in_project_folder=in_project_folder,
                write_directive=_write_directive(body, armed),
            ))
    overrides: dict[str, str] = {}
    for _name in armed:
        overrides[_name] = "allow"
        _tool = d.platform.registry.get(_name)
        if _tool is not None:
            overrides[_tool.perm_key()] = "allow"
    # ASK FIRST (v1.434.0, chat-first plan Wave 2 group E, B1.3): a record
    # CREATE tool the sentence ask-armed (schedule_create, goal_add,
    # webhook_add, sentinel_add) is allow-tier by itself, so without an
    # override it would run with no card. The "ask" override makes it card
    # like the rest of the ask tier; a fault takes it off the model's list
    # (fail-closed). Stream lane only — the POST lane never ask-arms.
    _not_ask_first = _chat_turn.ask_first_overrides(d, overrides, ask_armed, armed)
    if _not_ask_first:
        ask_armed = [t for t in ask_armed if t not in _not_ask_first]
        tool_specs = [
            s for s in tool_specs if not (isinstance(s, dict) and s.get("name") in _not_ask_first)
        ]
    # IJ HARNESS (v1.366.0): a folder's rules (ask / deny) narrow the
    # overrides (nothing widens) — an "ask" rule is what makes the card
    # appear for an allow-tier tool. MIRROR NOTE (lock-step): chat_turn.
    if _harness is not None:
        _harness.narrow(overrides, d.platform.registry, d.platform.permissions)
    # LOW TRUST (v1.298.0): overrides NARROWED in place (deny wins) and the
    # one prompt sentence — lock-step with chat_turn. In place, because the
    # loop in ``gen()`` closes over this dict and a taint narrows it later.
    if _trust_state["low"] or _trust_state["tainted"]:
        overrides.update(
            low_trust_overrides(
                overrides,
                deny_names(bool(_trust_state["tainted"]), registry=d.platform.registry),
            )
        )
        _prompt.low_trust()
    # v1.420.0 (C3.7): the query-dependent sections LAST. Release 7: for a
    # plain chat reply they no longer join the system prompt at all
    # (``_stable.place`` below puts them beside the newest message, after the
    # conversation); a coding session's join there. The lock-step copy of
    # chat_turn's seam.
    # Only the ALLOW entries are a grant (v1.298.0) — lock-step with chat_turn.
    armed_grant = {k for k, v in overrides.items() if v == "allow"}
    # v1.577.0: an app tool whose app says Iron Jarvis needs no card for it
    # (`mcp.policy.runs_unasked`) is granted like an armed name, in BOTH
    # lanes (MIRROR NOTE, lock-step); the registry lifts it the same way.
    armed_grant.update(_chat_turn.policy_unasked(d, armed, ask_armed))
    # v1.479.0 (capability search, Phase 2): the tools a LOOKUP brought into
    # this reply that change something or reach outside this PC
    # (`capability_search/join.join_found` fills it). Each is a FORCED,
    # once-only card (`_night_asks` below) for the whole reply.
    _looked_up: set[str] = set()
    # v1.489.0: what Iron Jarvis looked up for this message joins the reply
    # through the lookup's own join (a change it found is a forced card,
    # `_looked_up`), and the model is told in one section. Raced against Stop
    # like every slow stage. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    # A fast model's answer is in within the head start; a slow one's joins
    # later (a tool round's end, or when the reply ends on words), so the
    # reply's first word never waits for it.
    _routed = None
    if _route is not None:
        _routed = await _prep_step(_route.head_start())
        if _routed is _PREP_STOPPED:
            _routed = None
    # Intent-first release 4: the step's picks take the FIRST places (on a
    # weak model whose limit is full a word-rule pick gives way), and a model
    # of the user's own waits longer for them (``RouteFirst.head_start``).
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    if _routed is not None and isinstance(ask_armed, list):
        _routed_section = _chat_turn.join_route_first(
            d, body, _routed, armed=armed, auto_armed=auto_armed, ask_armed=ask_armed,
            tool_specs=tool_specs, overrides=overrides, armed_grant=armed_grant,
            ctx=ctx, tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
            **_chat_turn.trust_causes(_trust_state), can_ask=True,
            found_asks=_looked_up, first=True,
            give_way=_chat_turn.give_way_order(
                _selection, armed, stayed=_stable.stayed_only(body),
                named=attach_block),
        )
        _prompt.looked_up(_stable, _routed_section)  # release 7: beside the message
    # v1.577.0: what each app of the reply said about its own tools when it
    # started (MCP `instructions`), fenced and scanned. Release 7: read HERE,
    # after the lookup's head start joined, so an app whose tool joined is
    # covered in this reply as in the next.
    if armed or ask_armed:
        _prompt.app_notes(await asyncio.to_thread(_chat_turn.app_instructions, [*armed, *ask_armed]))
    # THE STABLE PREFIX (release 7): the system prompt is final and the tool
    # definitions are known, so the history is planned once more with the
    # tools counted, and what changes with this message is placed beside it.
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn calls it at the same seam.
    _prep = await _prep_engine.finalize_context_placement(
        d, body, prompt=_prompt, stable=_stable, plan=plan, msgs=msgs, images=images,
        tool_specs=tool_specs, provider_choice=provider_choice, model_choice=model_choice,
        ctx_messages=_ctx_messages, harness=_harness, tool_session=_tool_session,
        ctx=ctx, loop_guard_cls=_chat_turn.TurnLoopGuard,
    )
    system, msgs, plan = _prep.system, _prep.msgs, _prep.plan
    _active_prov = _prep.active_provider
    _local_prefix_active = _prep.local_prefix_active
    _compactor = _prep.compactor
    _loop_guard = _prep.loop_guard
    # CONVERSATION GRANTS (v1.312.0) — "Allow for this conversation", sent by
    # the page on every turn (`body.granted_tools`). Honoured ONLY for a tool
    # this turn armed or ask-armed by another path, through the ONE helper
    # both lanes call. It joins BOTH grant sets: `armed_grant`, so an
    # ask-tier tool (shell) runs without its card, and `card_grants`, so
    # strict mode does not re-card a write the user already allowed here.
    # It NEVER joins `armed`/`ask_armed`/`tool_specs`/the registry's
    # `allowed_names` — a granted tool nothing armed is still refused by the
    # armed-set gate and never shown to the model. A low-trust deny is never
    # granted back. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    # v1.367.0: the once-only tools (exit_plan_mode) card whatever a grant
    # says — both card predicates below force it.
    from ...harness.mode import ONCE_ONLY_TOOLS as _ONCE_ONLY
    # Next leaps 07-a (review): a change in the Jarvis browser cards once-only
    # whatever a grant says, and a Jarvis browser call that cannot run right
    # now is refused in words, never carded (`_jarvis_once`, `_jarvis_blocked`).
    # Round 3: what can be known before the card is read once per round, off
    # the loop (`_jarvis_pre`): a refusal, or the site a page opened would ask
    # about, which the ONE card then names.
    from ...browser.jarvis_sites import shown_host as _shown_host
    from ...browser.tools import JARVIS_ASK_SITE as _JARVIS_ASK_SITE
    from ...browser.tools import JarvisPrecheck as _JarvisPrecheck
    from ...browser.tools import JARVIS_SITE_FROM_PHONE as _JARVIS_SITE_FROM_PHONE
    from ...browser.tools import allow_jarvis_site as _allow_jarvis_site
    # 07-c review 5: a card whose Allow gives a site a yes for the Jarvis
    # browser is answered on this PC only (its kind, `phone/allowed
    # .card_waits`), and the call its card let through runs marked with who
    # answered (`phone/context.answered_away`), so the writes judge that too.
    from ...phone.allowed import JARVIS_SITE_CARD as _JARVIS_SITE_CARD
    from ...phone.context import answered_away as _answered_away
    from ...browser.jarvis_tools import REFUSED_ON_PHONE as _REFUSED_ON_PHONE
    from ...browser.tools import jarvis_asks_every_time as _jarvis_asks
    from ...browser.tools import jarvis_here as _jarvis_here
    from ...browser.tools import jarvis_precheck as _jarvis_precheck

    def _was_answered_away(_reg: Any, _id: str) -> bool:
        # A registry with no record of who answered (an older stand-in)
        # answers "not away"; the card's kind still refuses the phone.
        _look = getattr(_reg, "answered_away", None)
        return bool(_look(_id)) if callable(_look) else False

    _JARVIS_NO_PRE = _JarvisPrecheck()

    _trust_arm = _prep_engine.build_trust_and_arming_state(
        d, body,
        eligible_tools={*armed, *ask_armed},
        overrides=overrides,
        armed_grant=armed_grant,
        conversation_grants_fn=_conversation_grants,
        normalize_approval_mode_fn=normalize_approval_mode,
        raw_approval_mode=approval_mode,
    )
    _conv_grants = _trust_arm.card_grants
    card_grants |= _conv_grants
    # (provider_choice/model_choice were resolved above the attachments.)

    # APPS THAT TALK BACK (v1.324.0): ONE side channel per attended stream
    # turn. A pack's question for the user, its request to ask the turn's
    # model, and its progress arrive here (via the InteractionScope set
    # around each `registry.invoke` below) and are yielded as SSE frames
    # while its tool runs. A parked ask waits with no clock and checks the
    # same `_stop` the approval wait does; the turn's end resolves whatever
    # is left as "stopped". POST /chat builds none (packs get decline / -1).
    _ti = TurnInteractions(
        d, stop=_stop,
        low_trust=lambda: bool(_trust_state["low"] or _trust_state["tainted"]),
        poll_s=_ASK_POLL_S,
        # v1.367.0: the conversation the ask_user answer route checks.
        owner=str(getattr(body, "thread_id", "") or ""),
        # v1.367.0 (Phase 4 review): the question channel exists only for a
        # HARNESS turn that armed ask_user (its client draws the card — see
        # `_build_harness(ask_user=)`). A chat turn that armed it by name
        # from the "+" menu gets a refusal, never an unrendered question.
        asks_user=_harness is not None and "ask_user" in {*armed, *ask_armed},
        # v1.402.0 (the autonomy metrics): where its questions are asked.
        interrupt_facts={
            "surface": _interrupt_surface(_tool_session, night=_night_turn),
            "thread_id": (
                _tool_session.split(":", 1)[1] if _tool_session.startswith("build:")
                else str(getattr(body, "thread_id", "") or "")
            ),
            "turn_id": _step_turn,
            # (review) a new chat's first turn learns its chat later.
            "thread_for": _turn_thread_lookup(d, _step_turn),
        },
    )
    # v1.327.0: the chat list's "waiting" reads this turn's open app asks
    # live; an approval card parks it below (`thread_turn.park`).
    if thread_turn is not None:
        # v1.372.0: and a HELPER of this harness turn parked on the user (its
        # own ask, answered on its row) — the session list says "waiting".
        thread_turn.watch(
            lambda: _pack_asks_open(_ti) or (harness is not None and _helper_asking(_tool_session))
        )
    # HELPER AGENTS (v1.372.0): what a harness turn's helper inherits — the
    # session, its folder, Local only and the turn's ACCOUNT PIN, read here in
    # the turn's own context. The rest (route, posture, grants, trust) is
    # read at call time. None off a harness turn. MIRROR NOTE (lock-step):
    # chat_turn.run_chat_turn builds the same base at the same seam.
    _helper_base = (
        _chat_turn.helper_base(
            harness, tool_session=_tool_session, tool_ws=tool_ws,
            in_project_folder=in_project_folder,
            project_id=(pid if resolved_proj is not None else None),
            # v1.403.0: the coding-session team (lock-step: chat_turn).
            team=getattr(_harness, "team", None),
            # v1.421.0 (A3): the standard its helpers are judged by
            # (lock-step: chat_turn).
            standard=getattr(_harness, "helper_standard", None),
        )
        if ctx is not None else None
    )
    # THE FINISH CHECK (part 3, Phase 2 — harness/finish): a Build reply that
    # changed files is checked once before it ends — the tests, the files it
    # made that nobody asked for, the request point by point. None on every
    # other turn (plain chat, plan mode, a folder that turned it off), which
    # then runs exactly as before. Its ledger mark is read here, before any
    # tool of this reply runs. MIRROR NOTE (lock-step): chat_turn.run_chat_turn
    # builds it at the same seam.
    _finish = (
        await _chat_turn.finish_for_turn(
            d, body, _harness, tool_session=_tool_session, tool_ws=tool_ws,
            # v1.391.0 review: a reply a restart cut off, carried on — the
            # check covers the WHOLE reply, and runs once (see the helper).
            # Passed only when the turn carries one (every other turn is
            # byte-identical; the POST lane never has one).
            **({"resumed": reply_record} if reply_record is not None else {}),
        )
        if ctx is not None and _harness is not None else None
    )
    # ...and its TURN SCOPE (review): while the reply's tool loop runs, an
    # adapter whose turn lives in a process (codex-cli) may keep a session
    # whose answer just ended, so the finish note CONTINUES that thread
    # instead of a new process with the whole conversation replayed as text
    # (`providers.turn_scope`). Set here, in the task that iterates the
    # stream (the model pump copies it); closed with the stream below.
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn opens the same scope.
    _fin_scope, _fin_scope_token = (
        _turn_scope.open_scope() if _finish is not None else (None, None)
    )

    def _helper_emit(event: str, data: dict[str, Any]) -> None:
        # A helper's row frames ride the turn's side channel: yielded while
        # its call runs, kept in the turn's log (a rejoin replays them).
        _ti.side.put_nowait((event, data))

    # NATIVE SWARM (v1.805.0): ONLY when ``team.mode == "swarm"`` — create and
    # bind SwarmSession backed by the shared StreamScheduler, forwarding live
    # board/member/stream updates onto ``_ti.side`` as ``swarm`` SSE frames.
    # None for Solo and Standard Team turns (byte-identical).
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn starts & closes at the same seam.
    from ...harness import swarm_runtime as _swarm_rt

    _swarm = None
    _swarm_reg_key = ""
    _swarm_tok = None
    _swarm_actor_tok = None
    _swarm_closed = False

    async def _close_swarm_once() -> None:
        nonlocal _swarm_closed
        if _swarm_closed:
            return
        _swarm_closed = True
        if _swarm is not None or _swarm_tok is not None or _swarm_actor_tok is not None:
            await _swarm_rt.close_turn_swarm(
                _swarm_reg_key,
                _swarm,
                _swarm_tok,
                _swarm_actor_tok,
                platform=d.platform,
                local_only=bool(_egress.current_scope().on),
            )

    if (
        _harness is not None
        and getattr(_harness, "team", None) is not None
        and getattr(getattr(_harness.team, "team", None), "is_swarm", False)
        and getattr(_harness, "swarm_seats", None)
        and ctx is not None
    ):
        _swarm_wall = await _chat_turn.deliverables_client_wall(d.platform, body)
        async def _on_swarm_taint(_tool_name: str, _inj: dict[str, Any]) -> None:
            await _chat_turn._taint_chat_turn(d, _trust_state, overrides, _tool_name, _inj)

        _swarm, _swarm_reg_key, _swarm_tok, _swarm_actor_tok = _swarm_rt.start_turn_swarm(
            platform=d.platform,
            thread_id=str(getattr(body, "thread_id", "") or _tool_session),
            turn_id=str(getattr(body, "turn_id", "") or _step_turn or ""),
            workspace=tool_ws,
            team=_harness.team.team,
            seats=list(_harness.swarm_seats),
            parent_ctx=ctx,
            worker_tools=tuple(_harness.team.worker_tools),
            overrides=overrides,
            armed_grant=armed_grant,
            card_grants=card_grants,
            approval_mode=approval_mode,
            low_trust_fn=lambda: bool(_trust_state["low"] or _trust_state["tainted"]),
            tainted_fn=lambda: bool(_trust_state["tainted"]),
            on_taint=_on_swarm_taint,
            local_only=bool(_egress.current_scope().on or _egress.current_scope().unread),
            stream_lane=True,
            emit=_helper_emit,
            title=_chat_turn._last_user_text(getattr(body, "messages", None) or [])[:120],
            client_wall=_swarm_wall,
        )

    # THE WEBSITE RISK DOOR (v1.449.0, G54). A browser or computer-use action
    # that reads as a payment, a password, a deletion or a flagged page stops
    # INSIDE its tool after this lane's own card let the call through
    # (``browser/tools._ActingTool._require_approval``). From the chat page
    # that stop was a dead end — "approve it in Iron Jarvis, then make the
    # identical call again. Pending approval id=…" — because only the browser
    # SIDEBAR had a resolver (v1.276.0). This turn registers its own
    # (``core/risk_door.register_turn``, keyed on the turn id that rides
    # ``ToolContext.turn_id``): it files the ask in the ONE ``ChatApprovals``
    # registry, puts this lane's own ``approval`` frame on the side channel
    # (yielded while the tool waits, like a pack's question), marked as the
    # door's — ``once_only``, reason "page", ``floor: true``, Allow once /
    # Deny only, ``why`` = the door's reason — waits like any attended card
    # (no clock; Stop and a dropped connection checked every _ASK_POLL_S; a
    # night task's card wait is its only clock) and, on Allow, lets the
    # call go on (the door approves and consumes ONE). A RISK CARD IS NEVER
    # A GRANT: a wider answer is read as once. Not the sidebar's turn
    # (``arm_family`` marks it: its own resolver answers, byte-identical),
    # and never the POST lane (it registers nothing, so the door refuses in
    # the same words minus the card — MIRROR NOTE).
    async def _risk_ask(req: Any, ctx: Any, *, name: str, args: dict) -> "_risk_door.Verdict":
        if _ti.closed or await _stop():
            return _risk_door.Verdict(False, _risk_door.STOPPED_TAIL)
        _rapr = _approvals(d)
        _reason = " ".join(str(getattr(req, "reason", "") or "").split())
        _rargs = dict(args or {})
        # Next leaps 35-a: the door's question about a PROGRAM (desktop/tools)
        # carries its own safety reason, "program"; every other ask is "page".
        _rwhy = _risk_door.reason_of(req)
        _rid, _rfut = _rapr.request(
            name, _rargs, once_only=True, once_reason=_rwhy,
        )
        _rframe = {
            "id": _rid, "call_id": "", "tool": name, "args": _rargs,
            "args_hash": "", "quarantined": False, "can_always": False,
            "timeout_s": (max(1, int(_night_turn.card_wait_s)) if _night_turn is not None else 0),
            "once_only": True, "once_reason": _rwhy, "floor": True,
            "asker": "model",
            "why": _reason or f"{name} would act on the page in a way Iron Jarvis asks about first",
        }
        _rnote = _InterruptNote(
            getattr(d.platform, "event_bus", None),
            kind="card", tool=name,
            surface=_interrupt_surface(_tool_session, night=_night_turn),
            ask_id=_rid,
            thread_id=(
                _tool_session.split(":", 1)[1] if _tool_session.startswith("build:")
                else str(getattr(body, "thread_id", "") or "")
            ),
            turn_id=_step_turn, once_only=True, reason=_rwhy,
            thread_for=_turn_thread_lookup(d, _step_turn),
        )
        _rnote.asked()
        if thread_turn is not None:
            thread_turn.park()
        _ti.side.put_nowait(("approval", _rframe))
        _rdecision = "timeout"
        _rstopped = False
        _rnormal = False
        _rloop = asyncio.get_running_loop()
        _rdeadline = _rloop.time() + _night_turn.card_wait_s if _night_turn is not None else None
        try:
            while True:
                _rnow = _rloop.time()
                if _rdeadline is not None and _rnow >= _rdeadline:
                    break
                _rslice = _ASK_POLL_S if _rdeadline is None else min(_ASK_POLL_S, max(0.01, _rdeadline - _rnow))
                try:
                    _rdecision = await asyncio.wait_for(asyncio.shield(_rfut), timeout=_rslice)
                    break
                except asyncio.TimeoutError:
                    if _ti.closed or await _stop():
                        _rstopped = True
                        break
            _rnormal = True
        finally:
            _ractor = _settled_actor(_rapr, _rid, "stopped" if _rstopped else _rdecision)
            # 07-c review 5: who answered, before the registry forgets it.
            _raway = _was_answered_away(_rapr, _rid)
            if not _rnormal:
                _rnote.answered("stopped", "app")
            _rapr.pop(_rid)
            if thread_turn is not None:
                thread_turn.unpark()
        if not _rstopped and _rdecision not in ("deny", "timeout") and (_ti.closed or await _stop()):
            # Third plan G19 (SB2): an Allow that arrived after Stop does
            # nothing — the door refuses the call (recorded there) as stopped.
            _rstopped = True
        if _rstopped:
            _rnote.answered("stopped", _ractor)
            return _risk_door.Verdict(False, _risk_door.STOPPED_TAIL)
        if _rdecision == "timeout":
            # A night task's card wait ran out: that step is declined.
            _rnote.answered("timeout", _ractor)
            _ti.side.put_nowait(("approval_resolved", {"id": _rid, "call_id": "", "tool": name, "decision": "deny"}))
            return _risk_door.Verdict(False, _risk_door.NOT_ALLOWED_TAIL)
        if _rdecision != "deny" and _raway and _rwhy == _JARVIS_SITE_CARD:
            # 07-c review 5: a site's yes for the Jarvis browser pressed away
            # from this PC (the registry refuses it already; this holds if
            # that ever lets one through): nothing is opened or written.
            _rdecision = "deny"
            _rnote.answered("deny", _ractor)
            _ti.side.put_nowait(("approval_resolved", {"id": _rid, "call_id": "", "tool": name, "decision": "deny"}))
            return _risk_door.Verdict(False, "A site's yes for the Jarvis browser is given on your PC.")
        if _rdecision != "deny":
            _rdecision = "once"
        _rnote.answered(_rdecision, _ractor)
        _ti.side.put_nowait(("approval_resolved", {"id": _rid, "call_id": "", "tool": name, "decision": _rdecision}))
        if _rdecision == "deny":
            return _risk_door.Verdict(False, _risk_door.DECLINED_TAIL)
        return _risk_door.Verdict(True)

    _risk_turn = _step_turn if (_step_turn and arm_family is None) else ""
    if _risk_turn:
        _risk_door.register_turn(_risk_turn, _risk_ask)

    # Third plan CS8: the usage row is written on a worker thread (started
    # sync by `_persist_once`, so a cancel never loses it) and the turn waits
    # for it in the `finally` below (`settle_usage_writes`, bounded).
    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
    _usage_pending: list = []
    _usage_turn = str(getattr(body, "turn_id", "") or "")

    # ------------------------------------------------------------------ #
    # STREAM — the round + tool loop, emitting SSE frames as it goes.
    # ------------------------------------------------------------------ #
    async def gen():
        # Third plan G20 (RB3, decision G14): a coding session's reply takes a
        # STRICTER level (or Plan) the user sets while it runs, from its next
        # round of tool calls (`_level_watch` below) — so the posture is this
        # generator's to tighten, never to loosen.
        nonlocal approval_mode
        usage_in = usage_out = completions = 0
        # v1.300.0: the whole usage per completion, priced per step.
        # MIRROR NOTE (lock-step): chat_turn.run_chat_turn keeps one too.
        # v1.529.0 (owner decision 4): each call it counts is also kept as an
        # open record until the end row below deletes it (`eval.call_ledger`),
        # so a hard kill mid-reply is counted at the next start.
        _tally = _call_ledger.JournaledTally(
            getattr(getattr(d, "platform", None), "engine", None),
            thread_id=getattr(body, "thread_id", "") or "", turn_id=_usage_turn,
            started_at=turn_started,
        )
        _tally.facts = _facts  # release 6: the row saves them (lock-step)
        _tally.understood = _understood  # intent-first release 2 (lock-step)
        if _route is not None:
            # v1.489.0: the routing call is a billed call of this turn (billed
            # once, where its answer is used).
            _rf_in, _rf_out, _rf_n = _route.bill(_tally)
            usage_in += _rf_in
            usage_out += _rf_out
            completions += _rf_n
        # THE TIMELINE (v1.390.0, the long-jobs plan's Phase 1): a HARNESS
        # turn (a coding session's reply, the benchmark) says each billed
        # model call as it ends — a `model_call` frame beside the tally's own
        # `add`, with that call's usage in the receipt's shape — and each
        # finished tool call's OWN run time (`ms`). Every other turn's frames
        # are byte-identical. MIRROR NOTE (lock-step): the POST lane
        # (chat_turn.run_chat_turn) sends no frames and has no Build caller —
        # there is nothing of this to mirror there.
        _timeline = _harness is not None
        _call_t0 = time.perf_counter()
        # THE FINISH CHECK'S ROUND, LIVE (v1.417.0, C2.4): while it is on,
        # every round / token / thinking / tool_call / reset frame the loop
        # emits carries `check: "finish"` (additive), so the screen keeps
        # the check's bookkeeping (its test step, the separator, the "N.
        # met:" answer) out of the live reply. Off for every other frame.
        _fin_live = {"on": False}
        # Third plan G20 (RB3): the coding session's level as the user sets
        # it while this reply runs (`routes/build.LevelWatch`, armed by the
        # session's own turn route; None for every other turn). `_plan_now`:
        # Plan was switched on after the reply started — from then on its
        # calls that change something are refused (`PLAN_NOW_REFUSAL`).
        # MIRROR NOTE: the POST lane runs no coding session, so it has none.
        from .build import PLAN_NOW_REFUSAL as _PLAN_NOW_REFUSAL
        from .build import current_level_watch, plan_now_allows as _plan_now_allows

        _level_watch = (
            current_level_watch(getattr(body, "thread_id", "")) if _harness is not None else None
        )
        _plan_now = False

        def _ev(event: str, payload: dict) -> str:
            if _fin_live["on"]:
                payload = {**payload, "check": "finish"}
            return _sse(event, payload)
        tools_used: list[str] = []          # ONLY tools that actually executed
        remembered: list[str] = []          # v1.282.0: preferences kept this turn (lock-step)
        config_cards: list[dict[str, Any]] = []  # redesign S3/S4 (lock-step)
        denied_tools: list[str] = []        # armed tools refused this turn
        # v1.355.0 (G64): the cards the user ALLOWED this turn —
        # [{tool, decision, count?}] from `approved_entry`, one per answered
        # card, ≤ APPROVED_MAX. MIRROR NOTE (lock-step): chat_turn's POST
        # response carries the key too (always [] there — it never cards).
        approved_calls: list[dict[str, Any]] = []
        # v1.355.0 (G55): what a too-long refit left out this turn; lock-step
        # with chat_turn's `_refit_note`.
        _refit_note: dict[str, int] = {}
        _stable.note_shed(_refit_note)  # release 7: the block gave way before the request was sent (lock-step)
        # v1.344.0 (M3): every labelled refusal — (tool, label) in call order
        # — for `refusal_footnotes`; lock-step with chat_turn.
        refused_tools: list[tuple[str, str]] = []
        # v1.344.0 (P1): every settled call — {tool, args_summary, ok,
        # output_head} in call order — on the done frame ONLY when the turn
        # escalates (`prior_tool_results`); lock-step with chat_turn.
        _prior_results: list[dict[str, Any]] = []
        _failed_calls: dict[tuple[str, str], int] = {}  # v1.274.0 — (tool, args) -> failures this turn
        # v1.346.0: (kind, abs path) made INLINE this turn — appended to the
        # settled reply before `done`; lock-step with chat_turn.
        media_made: list[tuple[str, str]] = []
        # DOORS (v1.199.0): links into the surface a SUCCESSFUL creating
        # tool just changed. Appended only inside the `if ran:` block —
        # the same gate as tools_used, so a failed/denied call can never
        # mint one. MIRROR NOTE (lock-step): chat_turn.py's tool loop
        # carries the same collection — edit both or neither.
        door_entries: list[dict[str, str] | None] = []
        # v1.359.0 (G41): the apps app_connect put its own card or answer up
        # for this turn — the message's Connect door leaves them out. MIRROR
        # NOTE (lock-step): chat_turn.py keeps the same list.
        connect_offered: list[str] = []
        last_tool_output = ""               # last SUCCESSFUL output (synthesis)
        stopped_note = ""                   # round budget cut off tool calls
        # v1.387.0 — a reply cut off at the output limit (lock-step with
        # chat_turn: how many, the note owed after complete calls ran, the
        # honest end once the notes run out).
        _cut_times = 0
        _cut_streak = 0  # review: cut rounds IN A ROW (the notes' bound)
        _cut_pending = ""
        _cut_end = ""
        escalate = False        # the turn asked for the full agent
        escalate_reason = ""
        escalate_agent = None   # v1.139.0: validated roster target (None = default)
        workflow_draft = None           # proposed reusable workflow (v1.120.0)
        made_docs: list[str] = []           # documents created/edited (preview)
        # v1.503.0 (north-star 3.9): True once a file tool succeeded without
        # naming its file — `made_docs` is then no whole record (lock-step).
        _write_gap = False
        workflow_run_info = None    # v1.170.0: workflow this turn STARTED (contract 2)
        reply_text = ""
        # TRUNCATED (v1.323.0): did the FINAL answering model call stop for
        # running out of output tokens? Set from every answering call's final
        # response (each round, the final-answer nudge, an adopted language
        # rewrite) — the last one wins. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn tracks the same.
        _truncated = False
        route_provider = provider_choice or ""
        route_model = model_choice or ""
        # ROUTE DISCLOSURE (v1.165.0): filled from the router's final
        # frame each round; `requested` seeds from the explicit pick ("" =
        # default route) so even an errored turn reports what was asked.
        route_requested = provider_choice or ""
        route_reason = ""
        # v1.228.0: the failed primary + derived reason on a failover
        # (both "" otherwise) — read off the same final frame.
        route_from = ""
        route_why = ""
        # v1.263.0: the reasoning level the router actually APPLIED ("" = none).
        route_reasoning = ""
        # v1.324.0: a pack's sampling request is answered ONLY by what the
        # turn's last round routed to — read live from these locals.
        _ti.route = lambda: (route_provider, route_model)
        # USAGE LEDGER, EXACTLY ONE TERMINAL ROW. Every terminal path below
        # goes through this helper, so the cancellation guards can run
        # unconditionally without ever writing a second row for the same
        # turn. It reads the live counters/route by closure, which is what
        # makes it correct from an exception handler.
        persisted = False

        def _persist_once(state: AgentState) -> None:
            nonlocal persisted
            if persisted or not completions:
                return
            persisted = True
            _persist_chat_usage(
                d,
                **_tool_bookkeeping.terminal_usage_kwargs(
                    provider=route_provider,
                    model=route_model,
                    state=state,
                    completions=completions,
                    usage_in=usage_in,
                    usage_out=usage_out,
                    started_at=turn_started,
                    body=body,
                    tool_session=_tool_session,
                    usage_turn=_usage_turn,
                    usage_pending=_usage_pending,
                    tally=_tally,
                ),
                ledger=_tally.ledger,  # v1.529.0 (lock-step)
                tally=_tally,  # v1.572.0 (lock-step)
                reply_trust=_chat_turn.reply_trust_of(_trust_state),  # next leaps 21-a (lock-step)
            )

        # THE ROUND BUDGET (v1.247.0) — ONE helper, both lanes. An office
        # turn that uses every round ends HERE with an answer instead of
        # escalating. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        # v1.363.0: a caller-set budget (`round_budget`, checked by
        # `stream_chat_turn`) replaces the armed-set answer for this one turn,
        # and `stay_in_chat` keeps the turn in chat at its last round. Both
        # omitted = the old answers. MIRROR NOTE (lock-step): chat_turn.
        # NO FIXED NUMBER for a local model or one on the user's plan
        # (`chat_turn.no_round_limit`): the reply runs to the safety stop and
        # stays in chat. A pay-per-use model keeps the numbers above. MIRROR
        # NOTE (lock-step): chat_turn.run_chat_turn.
        _no_limit = _chat_turn.no_round_limit(
            d, provider_choice, model_choice, round_budget=round_budget)
        _stay = bool(stay_in_chat) or _no_limit
        _rounds = _round_budget(
            {*armed, *ask_armed}, override=round_budget, no_limit=_no_limit)
        # v1.262.0: office turns AND browser-agent turns end in chat when the
        # rounds run out — the sidebar cannot follow an escalation, and the
        # hand-off discarded the work either way. `_stays_in_chat` is the one
        # answer; the final-answer wording is chosen by the same helper.
        _office = _stays_in_chat({*armed, *ask_armed}, force=_stay)
        _cut_office = False
        _thrash_stop = ""
        #: v1.480.0: the reply was asked once to look it up before it ends
        #: (lock-step: chat_turn's ``_looked_first``).
        _looked_first = False
        #: The reply the check took back, kept in case the model's last word
        #: after its lookup is only "KEEP" (lock-step: chat_turn).
        _look_draft = ""
        # v1.402.0: the turn's ONE extra allotment was given (`more_rounds`).
        # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        _extended = False
        # v1.392.0 (the long-jobs plan's Phase 3, decision 8): the cap a
        # coding session's reply met ({kind, limit}), None while it has not
        # (or the session has none — the default).
        _cap_met: "dict[str, Any] | None" = None
        # v1.392.0 / v1.790.0 (F2): a coding session's reply summarizes its own
        # older rounds past ~90% of the model's window (harness/reply_summary).
        # When CheckpointCompactor is active on local coding turns, normal turns
        # (< 2 compactions) skip ReplySummary completely to preserve KV-cache
        # stability; only marathon turns (>= 2 compactions) hand off to
        # ReplySummary (and once active, bypass _compactor so indices never collide).
        from ...harness import local_tuning as _local_tuning
        from ...providers import own_work as _own_work

        _is_local_target, _eff_prov_tuning, _eff_model_tuning = (
            _local_tuning.is_verified_local_coding_target(
                d.platform, provider_choice, model_choice, coding=_harness is not None
            )
        )
        _is_local_coding = (
            _harness is not None
            and bool(getattr(_harness, "is_local", True))
            and _is_local_target
        )
        _round_summaries: list[_local_tuning.StepRoundSummary] = []

        _reply_summary = None
        if _coding_session and _harness is not None:
            from ...harness.reply_summary import ReplySummary as _ReplySummary
            from ...harness.rewind import _naive_utc

            # The ledger that may back the summary: what this reply did since
            # its question (a reply carried on after a restart: since the
            # question it carries on).
            _reply_summary = _ReplySummary(
                d.platform, str(getattr(body, "thread_id", "") or ""),
                since=_naive_utc(getattr(reply_record, "origin_at", None) or turn_started),
                yield_to_interactive=not _is_local_coding,
            )
        # IN-TURN BUDGET (v1.287.0): everything before round 0 is the planned
        # history; each completion sends `msgs` FITTED to the window (the
        # rounds grow it). MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        _head = len(msgs)
        if _resume_head is not None:
            # v1.391.0: a resumed coding reply — the cut-off rounds are the
            # turn's own growing part, never fixed history.
            _head = _resume_head
        # Release 8 of the intelligence plan: a coding reply that starts with
        # a kept-result line (one picked up after a restart reads its cut-off
        # rounds back, `resume_tail` above) has its reader. This lane only:
        # the POST lane never resumes a reply.
        await _chat_turn.kept_reader_at_start(
            d, msgs, ctx, armed=armed, auto_armed=auto_armed, ask_armed=ask_armed,
            tool_specs=tool_specs, overrides=overrides, armed_grant=armed_grant,
            tool_ceiling=tool_ceiling, ceiling=_arm_ceiling, harness=_harness,
        )
        _interactive_cm = (
            _own_work.interactive_local_turn(
                _local_tuning.local_server_url(d.platform, _eff_prov_tuning, _eff_model_tuning)
            )
            if _is_local_coding
            else None
        )
        if _interactive_cm is not None:
            _interactive_cm.__enter__()
        try:
            for _round in _chat_turn.turn_rounds(lambda: _rounds):
                if await _stop():
                    # The completed rounds were billed even though the
                    # client walked away — keep the ledger honest.
                    _persist_once(AgentState.CANCELLED)
                    return
                if reply_cap is not None and _cap_met is None:
                    # THE SESSION'S CAP (v1.392.0, decision 8 — off unless the
                    # user set one): its time since the reply's ORIGINAL
                    # question, or its list-price cost so far, at the cap ends
                    # the reply the step-limit way — no tool runs again; one
                    # tool-less progress report below (`_cut_office`).
                    _cap_met = reply_cap.met(_tally.cost_usd)
                    if _cap_met is not None:
                        _cut_office = True
                        break
                # STEER (v1.242.0): a note queued from another window joins
                # the conversation as the user's own next message, here at the
                # round boundary and nowhere else. AFTER the stop check on
                # purpose — a turn that is stopping must not first be handed
                # more work — and BEFORE the round frame, so the note is in
                # `msgs` for the completion this round is about to make.
                if _cut_pending:
                    # v1.387.0: the cut-off note owed by the last round, after
                    # its complete calls' results (lock-step: chat_turn).
                    msgs.append(LLMMessage(role="user", content=_cut_pending))
                    _cut_pending = ""
                # v1.481.0: ONCE, with a few steps left, what the task still
                # lacks on disk (lock-step: chat_turn).
                if _deliv is not None:
                    _dv_left = await _deliv.reserve_note(_round, _rounds)
                    if _dv_left:
                        msgs.append(LLMMessage(role="user", content=_dv_left))
                _note = await _steer()
                if _note:
                    msgs.append(LLMMessage(role="user", content=_note))
                # THE CODING-SESSION TEAM (v1.403.0): a worker piece no worker
                # could take unlocks the LEAD's coding tools for the rest of
                # this reply — here, before the model is asked again, so the
                # note it read is true. MIRROR NOTE (lock-step): chat_turn.
                _chat_turn.apply_team_unlock(
                    _harness, d.platform, armed=armed, ask_armed=ask_armed, tool_specs=tool_specs,
                    overrides=overrides, armed_grant=armed_grant, trust_state=_trust_state,
                )
                if reply_record is not None:
                    # v1.391.0: a coding session's reply keeps its own
                    # conversation — here, with the last round's results
                    # (and any note above) in, before the model is asked
                    # again. Off the loop; never fails the turn.
                    # v1.422.0 review: a reply at LOW trust says so in the
                    # same save (its restart's carry-on starts low).
                    reply_record.note_trust(_trust_state)
                    await reply_record.save(msgs, _head)
                # THE SUMMARY MID-REPLY (v1.392.0): past ~90% of the model's
                # window a coding reply has its own model write a summary of
                # its older rounds (checked against the ledger), which rides
                # the system prompt from here on while the rounds it covers
                # leave what is SENT (whole units; `msgs` itself and the
                # reply's record keep everything). Its call is billed on the
                # receipt and drawn on the Timeline. None: as before.
                _eff_msgs, _eff_system = msgs, system
                _allow_reply_summary = _reply_summary is not None and (
                    _compactor is None
                    or _compactor.compactions >= 2
                    or bool(_reply_summary.summary)
                )
                if _allow_reply_summary:
                    _sum_calls: list[tuple[Any, float]] = []
                    # v1.392.0 review: RACED against Stop like every other
                    # slow stage of a named turn (`_prep_step` — its rule
                    # names "the automatic summary's model call"): a Stop
                    # pressed while the summary is written ends the reply now,
                    # not when the call (up to 240 s) comes back.
                    _sum = await _prep_step(_reply_summary.step(
                        d, msgs, system, _head,
                        provider=route_provider or provider_choice,
                        model=route_model or model_choice,
                        round_index=_round,
                        on_call=lambda _r, _ms: _sum_calls.append((_r, _ms)),
                    ))
                    if _sum is _PREP_STOPPED:
                        _persist_once(AgentState.CANCELLED)
                        return
                    for _r, _ms in _sum_calls:
                        _su = getattr(getattr(_r, "response", None), "usage", None) or {}
                        _sp = str(getattr(_r, "provider", "") or route_provider)
                        _sm = str(getattr(_r, "model", "") or route_model)
                        usage_in += int(_su.get("input_tokens", 0) or 0)
                        usage_out += int(_su.get("output_tokens", 0) or 0)
                        _tally.add(_sp, _sm, _su)
                        completions += 1
                        if _timeline:
                            yield _sse(_timeline_mod.MODEL_CALL_EVENT, {
                                **_timeline_mod.model_call_frame(_sp, _sm, _su, _ms, "summary"),
                                **({"summarized": _sum["steps"]} if _sum is not None else {}),
                            })
                    if _sum is not None:
                        yield _sse(_SUMMARY_FRAME, _sum)
                    _eff_msgs, _eff_system = _reply_summary.apply(msgs, system, _head)
                # v1.278.0: the note rides the round frame it joined, so a
                # caller with no socket of its own (the chat page) learns it
                # landed — consumption is still the only signal; an unread
                # note never appears in any frame.
                yield _ev(
                    "round", {"round": _round, **({"steer": _note} if _note else {})}
                )
                final_resp = None
                # v1.499.3: the tool definitions sent beside it are priced
                # too. MIRROR NOTE (lock-step): chat_turn's round call.
                _active_compactor = (
                    _compactor
                    if (_compactor is not None and not (_reply_summary is not None and _reply_summary.summary))
                    else None
                )
                _comp_before = _active_compactor.compactions if _active_compactor is not None else 0
                _send, _send_system = _fit_turn_transcript(
                    d, _eff_msgs, _eff_system, _budget_prov, _budget_model, head=_head,
                    tools=tool_specs,
                    **({"compactor": _active_compactor} if _active_compactor is not None else {}),
                )
                if _active_compactor is not None and _active_compactor.compactions > _comp_before:
                    _loop_guard.on_compaction()
                    if _harness is None and completions > 0:
                        _tstop = _loop_guard.thrash_stop_reason()
                        if _tstop:
                            _cut_office = True
                            _thrash_stop = _tstop
                            break
                _call_t0 = time.perf_counter()  # v1.390.0: this call's start (Timeline)
                if _swarm is not None:
                    while not _ti.side.empty():
                        _se, _sd = _ti.side.get_nowait()
                        yield _sse(_se, _sd)

                async with _swarm_rt.swarm_lead_slot(_swarm) as _lead_lease:
                    _lead_slot_id = _lead_lease.slot_id if _lead_lease is not None else 0
                    _step_tuning = _local_tuning.select_local_step_tuning(
                        provider=_eff_prov_tuning,
                        model=_eff_model_tuning,
                        round_index=_round,
                        harness_active=_is_local_coding,
                        plan_mode=bool(getattr(_harness, "plan_mode", False)),
                        explicit_think=getattr(body, "think", None),
                        reasoning_level=str(getattr(body, "reasoning", "") or ""),
                        prev_rounds=_round_summaries,
                        slot_id=_lead_slot_id,
                        effort_config=getattr(d.platform.config, "local_reasoning_effort", None),
                    )
                    _step_r_kw = _local_tuning.effective_reasoning_kw(
                        _reasoning_kw(body), _step_tuning, router=d.platform.router
                    )
                    _step_local_kw = _local_tuning.router_kwargs_for_router(
                        d.platform.router, _step_tuning
                    )

                    def _round_call():
                        return _router_frames(
                            d.platform.router,
                            # v1.335.0: a "too long for this model" refusal before
                            # the first word is shrunk and tried ONCE more
                            # (lock-step: chat_turn's _complete_refitting).
                            refit=_chat_turn._overflow_refit(
                                d, _eff_msgs, _eff_system, _budget_prov, _budget_model, head=_head,
                                record=_refit_note, tools=tool_specs,
                            ),
                            # 20-c review 5: what the model is handed is recorded
                            # for this turn (lock-step: chat_turn's round call).
                            handed_key=_chat_turn.handed_key_of(ctx),
                            provider=provider_choice or None,
                            model=model_choice or None,
                            system=_send_system,
                            messages=_send,
                            tools=tool_specs,
                            task_class="chat",
                            # v1.263.0: the user's reasoning level; the router
                            # applies it only where the serving model offers one.
                            # Passed ONLY when set, so every router double that
                            # predates the knob sees the call it always saw.
                            # Lock-step: chat_turn.
                            **_step_r_kw,
                            **_step_local_kw,
                        )

                    # v1.287.0: raced against Stop (see `_frames_until_stop`), so a
                    # Stop pressed before the model's first frame ends the turn now
                    # instead of when that frame finally arrives — and CLOSED when
                    # the lane leaves this loop, whichever way it leaves.
                    # v1.422.0 (Wave 2, B1): a HARNESS turn's round WAITS OUT a
                    # passing provider failure (overloaded, busy, a 5xx, a timeout,
                    # a dropped connection) on the same provider, model and
                    # account, saying so on the live line (`harness/patience`);
                    # every other turn gets `_round_call()` itself, unchanged.
                    # MIRROR NOTE (lock-step): chat_turn's `patient_call`.
                    async with contextlib.aclosing(_frames_until_stop(_patience.round_frames(
                        _harness is not None,
                        _round_call,
                        provider=provider_choice or route_provider,
                        manager=getattr(d.platform, "providers", None),
                        # v1.422.0 review (the owner's decision): a reply that
                        # STARTS on a local server that is not answering is
                        # refused at once (v1.228.0). MIRROR NOTE (lock-step):
                        # chat_turn's `patient_call(first_call=)`.
                        first_call=completions == 0,
                    ), handle)) as _frames:
                        async for frame in _frames:
                            if await _stop_on_frame(frame.get("type")):
                                # STOP MID-ANSWER (v1.241.0). The round-TOP check
                                # above only comes round at a tool-round boundary, so
                                # a Stop pressed while the model was writing did
                                # nothing until the whole answer finished — and for a
                                # caller with no connection to drop (a panel turn),
                                # nothing at all. Ends exactly the way the round-top
                                # check ends: the completed rounds were billed, so the
                                # ledger says CANCELLED through the ONE `_persist_once`
                                # writer, and no frame is emitted (the SSE frame
                                # sequence is a fixed contract).
                                #
                                # HONESTY: no tool runs while the model writes (a
                                # round's tools run after its answer). A coding
                                # session's tool that IS running when Stop lands is
                                # stopped by its own race (v1.422.0, B2:
                                # `_stall.run_step`); any other turn's tool runs to
                                # its end (its write lands, v1.228.0).
                                _persist_once(AgentState.CANCELLED)
                                return
                            ftype = frame.get("type")
                            if ftype == "text":
                                txt = frame.get("text") or ""
                                if txt:
                                    yield _ev("token", {"text": txt})
                            elif ftype == "thinking":
                                # THINKING (v1.323.0): the model's reasoning, as
                                # it streams, from EVERY round. DISPLAY-ONLY: it
                                # never joins the reply, the saved history,
                                # `done.reply` or the next turn's messages — the
                                # reply is built from the final response's text.
                                txt = frame.get("text") or ""
                                if txt:
                                    yield _ev("thinking", {"text": txt})
                            elif ftype == "meta":
                                route_provider = frame.get("provider") or route_provider
                                route_model = frame.get("model") or route_model
                                yield _sse(
                                    "meta",
                                    {"provider": route_provider, "model": route_model},
                                )
                            elif ftype == "reset":
                                # A pre-first-token failover swapped providers — tell the
                                # client to discard any partial text streamed so far.
                                # v1.422.0: a retried round takes back only ITS OWN
                                # words (`drop`: that try's characters); the
                                # earlier rounds' words stay.
                                _drop = frame.get("drop")
                                yield _ev("reset", {
                                    "reason": frame.get("reason", ""),
                                    **({"drop": _drop} if isinstance(_drop, int) and _drop > 0 else {}),
                                })
                            elif ftype == _patience.PATIENCE_TYPE:
                                # v1.422.0 (B1): the round waits out a passing
                                # failure — the live line says so; the next try
                                # starts the call's clock again (Timeline).
                                if frame.get("state") == "trying":
                                    _call_t0 = time.perf_counter()
                                yield _sse(_patience.FRAME, _patience.frame_data(frame))
                            elif ftype == "final":
                                final_resp = frame.get("response")
                                route_provider = frame.get("provider") or route_provider
                                route_model = frame.get("model") or route_model
                                # Route disclosure off the final frame (v1.165.0).
                                # `requested` is legitimately "" on the default
                                # route, so test MEMBERSHIP, not truthiness — an
                                # `or` here would silently keep the seed value and
                                # mask a router that reports differently.
                                if "requested" in frame:
                                    route_requested = str(frame.get("requested") or "")
                                route_reason = str(frame.get("reason") or route_reason)
                                route_from = str(frame.get("from") or route_from)
                                route_why = str(frame.get("why") or route_why)
                                route_reasoning = str(frame.get("reasoning") or route_reasoning)
                if _swarm is not None:
                    while not _ti.side.empty():
                        _se, _sd = _ti.side.get_nowait()
                        yield _sse(_se, _sd)
                if final_resp is None:
                    # The stream ended without an aggregate — honest error, not
                    # a fabricated reply. Completed rounds still get counted.
                    _persist_once(AgentState.FAILED)
                    yield _sse(
                        "error",
                        _with_unread_steers(
                            {"detail": "stream ended without a final response"}, handle,
                        ),
                    )
                    return
                reply_text = final_resp.text or ""
                _truncated = _chat_turn._truncated_by(final_resp)
                # v1.387.0 review: a reply CUT OFF at the output limit is read
                # FIRST — it is never the finish check's answer (lock-step:
                # chat_turn).
                _offered = {str(s.get("name") or "") for s in tool_specs if isinstance(s, dict)}
                _cut = _chat_turn.cut_off_round(
                    final_resp, has_tools=bool(armed or ask_armed), tool_names=_offered,
                )
                if _finish is not None and _cut is None:
                    # The first answer after the finish note is the model's
                    # point-by-point answer (lock-step: chat_turn).
                    _finish.heard(reply_text)
                    if _fin_live["on"] and _finish.answer_heard:
                        # v1.417.0 (C2.4): the model's answer to the note
                        # has streamed (tagged); what follows is its work.
                        _fin_live["on"] = False
                _u = final_resp.usage or {}
                usage_in += int(_u.get("input_tokens", 0) or 0)
                usage_out += int(_u.get("output_tokens", 0) or 0)
                _tally.add(route_provider, route_model, _u)
                # v1.572.0: what this call was sent. MIRROR NOTE (lock-step):
                # chat_turn's round call.
                _chat_turn.note_tools_sent(
                    _tally, d, tool_specs, provider_choice, model_choice)
                completions += 1
                # v1.630.0 (``chat_prefix.StableTurn.sent``): what the model
                # server says it reused of the reply's first call, and what
                # the chat holds for it when its blocks are kept in place.
                # MIRROR NOTE (lock-step): chat_turn's round call.
                await _stable.sent(
                    d, body, round_index=_round, provider=str(route_provider or ""),
                    model=str(route_model or ""), usage=_u,
                    # What was sent is what was planned: nothing was cut to
                    # fit before the call or after a "too long" refusal.
                    as_planned=_send is _eff_msgs and "dropped" not in _refit_note,
                )
                if _timeline:
                    # v1.390.0: the call just billed, as the Timeline draws it.
                    yield _sse(_timeline_mod.MODEL_CALL_EVENT, _timeline_mod.model_call_frame(
                        route_provider, route_model, _u, (time.perf_counter() - _call_t0) * 1000,
                    ))
                calls = final_resp.tool_calls or []
                # v1.790.0 (F3): for local models only, extract valid leaked tool
                # calls from text, clear leaked markup via reset, and route them
                # through the exact same translate -> gate -> invoke -> ledger
                # path as native calls. MIRROR NOTE (lock-step): chat_turn.py.
                _serving_prov = str(route_provider or provider_choice or "")
                _leaked_calls, _leaked_cleaned = _chat_turn.extract_local_leaked_calls(
                    _harness, reply_text or final_resp.text or "", calls,
                    serving_provider=_serving_prov,
                )
                if _leaked_calls:
                    calls = _leaked_calls
                    reply_text = _leaked_cleaned
                    _assistant_text = _leaked_cleaned
                    yield _ev("reset", {"reason": "leaked_tool_call"})
                    if reply_text:
                        yield _ev("token", {"text": reply_text})
                else:
                    _assistant_text = final_resp.text
                # IJ HARNESS (v1.366.0) — TRANSLATION AT THE BOUNDARY, the
                # lock-step copy of chat_turn's: from here on `calls` are the
                # REAL tools (cards, the gate, the ledger, undo and trust all
                # read them); `_model_calls` is what the model said.
                _model_calls = calls
                if _harness is not None:
                    # v1.425.0 (Wave 5, C4): with the round's serving model, so
                    # an image read hands the PICTURE back when that model
                    # takes one (lock-step: chat_turn).
                    calls = _harness.translate_calls(calls, serving=(route_provider, route_model))
                # A REPLY CUT OFF AT THE OUTPUT LIMIT (v1.387.0) — the
                # lock-step copy of chat_turn's: never the no-tools final
                # answer; ONE note and the turn goes on (complete calls run
                # first, the note follows their results); past the notes, or
                # with no round left, the turn ends saying what happened. Only
                # a turn that ARMED tools (not the exit tools alone). (`_cut`
                # was read above, before the finish check's `heard`.)
                # Review: bounded by cuts IN A ROW (a round that was not cut
                # starts the count again) and by a total (lock-step:
                # chat_turn).
                if _cut is None:
                    _cut_streak = 0
                else:
                    _cut_times += 1
                    _cut_streak += 1
                    _truncated = False  # a cut CALL is not a long answer to Continue
                    _kept = _chat_turn.cut_off_text(final_resp, _offered)
                    if _kept != reply_text:
                        # Review: a call the server handed back as TEXT (the
                        # GLM parser's unclosed <tool_call>) was streamed to
                        # the page — the words before it replace it (the
                        # frame the text-call nudge and the language rewrite
                        # use), and the markup is never kept.
                        reply_text = _kept
                        yield _ev("reset", {"reason": "cut_off"})
                        if _kept:
                            yield _ev("token", {"text": _kept})
                    if _chat_turn.cut_off_exhausted(_cut_times, _cut_streak) or _round >= _rounds - 1:
                        _cut_end = _chat_turn.cut_off_end(_cut, _cut_times, _cut_streak)
                        break
                    _cut_note = _chat_turn.cut_off_note(
                        _cut,
                        _offered,
                        limit=(getattr(final_resp, "extra", None) or {}).get("max_tokens"),
                        ran_others=bool(calls),
                    )
                    if not calls:
                        if reply_text.strip():
                            msgs.append(LLMMessage(
                                role="assistant", content=reply_text,
                                raw_blocks=list(getattr(final_resp, "raw_blocks", None) or []),
                            ))
                        msgs.append(LLMMessage(role="user", content=_cut_note))
                        continue
                    _cut_pending = _cut_note
                # THE DRAFT, THREE WAYS (v1.225.0) — lock-step copy of
                # chat_turn: the exit tool, an unarmed workflow_create,
                # or JSON written in a text-only reply. (Never on a harness
                # turn: it offers no workflow card.)
                workflow_draft = _draft_from_calls(calls, armed) if _harness is None else None
                if workflow_draft is None and not calls and _harness is None:
                    workflow_draft = _draft_from_text(reply_text)
                if workflow_draft is not None:
                    break
                # A harness turn never escalates (v1.366.0, lock-step).
                esc_call = next(
                    (c for c in calls if c.name == _ESCALATE_TOOL), None
                ) if _harness is None else None
                if esc_call is not None:
                    escalate = True
                    _esc_args = esc_call.arguments or {}
                    escalate_reason = str(_esc_args.get("reason") or "").strip()
                    # v1.139.0 roster target — validated; None keeps every
                    # caller default. MIRROR NOTE (lock-step): same
                    # extraction as chat_turn.run_chat_turn's escalate
                    # branch — edit both or neither.
                    escalate_agent = _validated_escalate_agent(
                        d.platform, _esc_args.get("agent")
                    )
                    break
                # A TOOL CALL WRITTEN AS TEXT (v1.366.0, harness only) — the
                # lock-step copy of chat_turn's: never executed; the model is
                # told ONCE to call the tool itself, the streamed text is
                # discarded (`reset`, the frame a language rewrite uses) and
                # the loop goes on.
                if _harness is not None and _harness.wants_nudge(
                    reply_text, bool(calls), _round, _rounds
                ):
                    from ...harness.mode import TEXT_TOOL_CALL_NUDGE

                    msgs.append(LLMMessage(role="assistant", content=reply_text))
                    msgs.append(LLMMessage(role="user", content=TEXT_TOOL_CALL_NUDGE))
                    # v1.421.0: counted on the Autonomy card (lock-step with
                    # chat_turn's).
                    await _chat_turn.note_text_tool_call(
                        d.platform, body, _tool_session, _round, _harness.text_call_kind,
                    )
                    yield _ev("reset", {"reason": "text_tool_call"})
                    continue
                # A REPLY THAT ENDS ON AN OFFER (v1.402.0, part 4) — the
                # lock-step copy of chat_turn's: ONCE per reply, before the
                # finish check. The offer stays on screen (it is the head of
                # the reply the user keeps); the separator token keeps what
                # follows off its line, like the finish check's.
                if not calls and _chat_turn.closing_offer_wanted(
                    _harness, _finish, reply_text,
                    has_calls=bool(calls), round_index=_round, rounds=_rounds,
                    armed=bool(armed or ask_armed), truncated=_truncated, trust_state=_trust_state,
                    messages=msgs,
                ):
                    msgs.append(LLMMessage(
                        role="assistant", content=reply_text,
                        raw_blocks=list(getattr(final_resp, "raw_blocks", None) or []),
                    ))
                    msgs.append(LLMMessage(
                        role="user", content=_chat_turn.take_closing_offer(_harness, reply_text),
                    ))
                    await _chat_turn.note_closing_offer(d.platform, body, _tool_session, _round, _harness)
                    yield _ev("token", {"text": _CLOSING_OFFER_SEPARATOR})
                    continue
                # THE FINISH CHECK (part 3, Phase 2): the model ends a Build
                # reply that changed files — ONCE, before the reply ends, its
                # tests run (as this round's own calls, through the same
                # cards, gate and ledger as any call below), and ONE note goes
                # to the model, which answers it in the next round. None = it
                # does not run (nothing changed, cut off, no round left, run
                # already): the reply ends exactly as before. MIRROR NOTE
                # (lock-step): chat_turn.run_chat_turn.
                _finish_round = False
                if not calls and _finish is not None:
                    _fin_calls = await _finish.prepare(
                        reply=reply_text, round_index=_round, rounds=_rounds,
                        truncated=_truncated,
                        low_trust=_chat_turn.finish_low_trust(_trust_state),
                    )
                    if _fin_calls is not None:
                        # v1.417.0 (C2.4): from here until the model's
                        # answer to the note has streamed, every round /
                        # token / thinking / tool_call / reset frame is the
                        # check's bookkeeping and says so (`check: finish`).
                        _fin_live["on"] = True
                        if reply_text.strip():
                            msgs.append(LLMMessage(
                                role="assistant", content=reply_text,
                                raw_blocks=list(getattr(final_resp, "raw_blocks", None) or []),
                            ))
                        if not _fin_calls:
                            msgs.append(LLMMessage(role="user", content=await _finish.note(
                                _chat_turn.finish_fence(d, _trust_state, overrides, _finish.carrier),
                            )))
                            # v1.618.0: the one-call review made with the
                            # note is on this reply's receipt (lock-step:
                            # chat_turn.run_chat_turn).
                            _pr_in, _pr_out, _pr_n = _finish.plan_bill(_tally)
                            usage_in += _pr_in
                            usage_out += _pr_out
                            completions += _pr_n
                            if reply_text.strip():
                                yield _ev("token", {"text": _FINISH_SEPARATOR})
                            continue
                        calls = _fin_calls
                        _finish_round = True
                # LOOK IT UP BEFORE THE REPLY ENDS (v1.480.0) — the lock-step
                # copy of chat_turn's: a plain chat reply about to end on
                # words, that never looked and called nothing but readers, is
                # asked ONCE (a quiet side call: nothing of it is streamed).
                # Only a `find_capability` answer is acted on: the words
                # already on screen are taken back (`reset`, the frame a
                # language rewrite uses) and this round runs the lookup.
                # Anything else, a failure or a timeout leaves the reply as
                # written. Raced against Stop like every slow stage.
                # v1.489.0: what Iron Jarvis looked up ITSELF (route-first),
                # not used yet, is put to a reply that ends on words: waited
                # for (raced against Stop), joined (a change is a forced
                # card), and the model is asked once with it. MIRROR NOTE
                # (lock-step): chat_turn.run_chat_turn.
                _rf_note = ""
                if (
                    not calls and not _looked_first and _harness is None and not text_only_pick
                    and _route is not None and isinstance(ask_armed, list)
                ):
                    _rf_end = await _prep_step(_chat_turn.route_first_at_end(
                        _route, d, body,
                        wanted=_chat_turn.look_first_wanted(
                            d, body, armed=armed, msgs=msgs, head=_head, reply=reply_text,
                            round_index=_round, rounds=_rounds, trust_state=_trust_state,
                            truncated=_truncated,
                            demo=_chat_turn.is_demo_route(route_provider, route_reason),
                            for_route=True,
                        ),
                        tally=_tally, armed=armed, auto_armed=auto_armed, ask_armed=ask_armed,
                        tool_specs=tool_specs, overrides=overrides, armed_grant=armed_grant,
                        ctx=ctx, tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
                        **_chat_turn.trust_causes(_trust_state), can_ask=True,
                        found_asks=_looked_up,
                    ))
                    if _rf_end is _PREP_STOPPED:
                        _persist_once(AgentState.CANCELLED)
                        return
                    _rf_note, (_rf_in, _rf_o, _rf_n) = _rf_end
                    usage_in += _rf_in
                    usage_out += _rf_o
                    completions += _rf_n
                # BEFORE IT SAYS "I CAN'T", IT CHECKS (intent-first release 3)
                # — the lock-step copy of chat_turn's: a reply that ends
                # saying it cannot do the job is looked up by Iron Jarvis
                # itself; a tool for it joins (a change is a forced card) and
                # the model is asked ONCE with it (`_looked_first`); a page
                # leaves its door. Whatever the understanding step answered
                # (finding 7). Raced against Stop. MIRROR NOTE (lock-step):
                # chat_turn.run_chat_turn.
                _cant_fired, _cant_note = False, ""
                if (
                    not calls and not _looked_first and _harness is None and not text_only_pick
                    and not _rf_note and isinstance(ask_armed, list)
                ):
                    _cant_end = await _prep_step(_chat_turn.cant_check_at_end(
                        d, body, record=_understood, reply=reply_text, msgs=msgs, head=_head,
                        round_index=_round, rounds=_rounds, trust_state=_trust_state,
                        truncated=_truncated,
                        demo=_chat_turn.is_demo_route(route_provider, route_reason),
                        armed=armed, auto_armed=auto_armed, ask_armed=ask_armed,
                        tool_specs=tool_specs, overrides=overrides, armed_grant=armed_grant,
                        ctx=ctx, tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
                        **_chat_turn.trust_causes(_trust_state), can_ask=True,
                        found_asks=_looked_up,
                    ))
                    if _cant_end is _PREP_STOPPED:
                        _persist_once(AgentState.CANCELLED)
                        return
                    _cant_fired, _cant_note = _cant_end
                if (
                    not calls and not _looked_first and _harness is None and not text_only_pick
                    and (_rf_note or _cant_note or (not _cant_fired and _chat_turn.look_first_wanted(
                        d, body, armed=armed, msgs=msgs, head=_head, reply=reply_text,
                        round_index=_round, rounds=_rounds, trust_state=_trust_state,
                        truncated=_truncated,
                        demo=_chat_turn.is_demo_route(route_provider, route_reason),
                        # Release 3 (finding 7): only an ANSWER of the routing
                        # call is a look (lock-step: chat_turn).
                        routed=_route is not None and _route.answered,
                    )))
                ):
                    _looked_first = True
                    _lf_out = await _prep_step(_chat_turn.look_first_call(
                        d, msgs=_eff_msgs, system=_eff_system, provider=provider_choice,
                        model=model_choice, head=_head, tools=tool_specs, reply=reply_text,
                        raw_blocks=getattr(final_resp, "raw_blocks", None), tally=_tally,
                        # Review: the turn's reasoning level, like the round's
                        # own call (lock-step: chat_turn).
                        router_kw=_reasoning_kw(body), note=_rf_note or _cant_note,
                        # 20-c review 6: what the check hands the model is
                        # recorded for this turn (lock-step: chat_turn's check).
                        handed_key=_chat_turn.handed_key_of(ctx),
                    ))
                    if _lf_out is _PREP_STOPPED:
                        _persist_once(AgentState.CANCELLED)
                        return
                    _lf, _lf_asked, _lf_in, _lf_o, _lf_n = _lf_out
                    usage_in += _lf_in
                    usage_out += _lf_o
                    completions += _lf_n
                    if _lf is not None:
                        _look_draft = reply_text
                        msgs.extend(_lf_asked)
                        final_resp = _lf
                        reply_text = _lf.text or ""
                        calls = list(_lf.tool_calls or [])
                        _model_calls = calls
                        await _chat_turn.note_look_first(d.platform, body, _tool_session, _round)
                        yield _ev("reset", {"reason": "look_first"})
                elif not calls and _look_draft and _chat_turn.look_first_kept_word(reply_text):
                    # The model looked, then answered only "KEEP": the reply
                    # it had written before the check is the one that is sent
                    # (lock-step: chat_turn).
                    reply_text = _look_draft
                    final_resp.text = _look_draft
                    yield _ev("reset", {"reason": "look_first"})
                    yield _ev("token", {"text": _look_draft})
                # THE DELIVERABLES CHECK (v1.481.0): the reply ends on words
                # while a required file is missing, empty or broken on disk:
                # ONCE, the check goes to the model and the loop goes on, as
                # the closing offer does. MIRROR NOTE (lock-step): chat_turn.
                # v1.495.0: and no longer once — THE CHECK-AGAIN LOOP
                # (`until_done`), the lock-step copy of chat_turn's. The words
                # it sends back are taken off the screen (`reset`): what the
                # model writes after fixing them is the reply.
                if not calls and (_until is not None or _deliv is not None) and (armed or ask_armed):
                    if _until is not None:
                        _dv_end = await _chat_turn.until_done_note(
                            d, _until, body, reply=reply_text, tools_used=tools_used,
                            armed=[*armed, *ask_armed], config_cards=config_cards, ctx=ctx,
                            deliverables=_deliv,
                            denied=_chat_turn.until_done_denied(denied_tools, refused_tools), round_index=_round,
                            rounds=_rounds, trust_state=_trust_state, truncated=_truncated,
                            demo=_chat_turn.is_demo_route(route_provider, route_reason),
                            # v1.503.0 (north-star 3.9; lock-step: chat_turn).
                            written=None if _write_gap else made_docs,
                        )
                    else:
                        _dv_end = await _deliv.end_note(_round, _rounds)
                    if _dv_end:
                        if reply_text.strip():
                            msgs.append(LLMMessage(
                                role="assistant", content=reply_text,
                                raw_blocks=list(getattr(final_resp, "raw_blocks", None) or []),
                            ))
                        msgs.append(LLMMessage(role="user", content=_dv_end))
                        if reply_text.strip():
                            if _until is not None:
                                yield _ev("reset", {"reason": "check_again"})
                            else:
                                yield _ev("token", {"text": _CLOSING_OFFER_SEPARATOR})
                        continue
                    # v1.498.0: a reply in a language the loop's readings do
                    # not know is asked ONE side question; the words on screen
                    # are taken back only when the model answers with a call of
                    # its own tools. MIRROR NOTE (lock-step): chat_turn.
                    _side = await _chat_turn.until_done_side_note(
                        d, _until, body, reply=reply_text, tools_used=tools_used,
                        armed=[*armed, *ask_armed], ctx=ctx,
                        failed_calls=sum(_failed_calls.values()), round_index=_round,
                        rounds=_rounds, trust_state=_trust_state, truncated=_truncated,
                        demo=_chat_turn.is_demo_route(route_provider, route_reason),
                    )
                    if _side:
                        _sd_out = await _prep_step(_chat_turn.look_first_call(
                            d, msgs=_eff_msgs, system=_eff_system, provider=provider_choice,
                            model=model_choice, head=_head, tools=tool_specs, reply=reply_text,
                            raw_blocks=getattr(final_resp, "raw_blocks", None), tally=_tally,
                            router_kw=_reasoning_kw(body), note=_side,
                            handed_key=_chat_turn.handed_key_of(ctx),  # 20-c review 6 (lock-step)
                        ))
                        if _sd_out is _PREP_STOPPED:
                            _persist_once(AgentState.CANCELLED)
                            return
                        _sd, _sd_asked, _sd_in, _sd_o, _sd_n = _sd_out
                        usage_in += _sd_in
                        usage_out += _sd_o
                        completions += _sd_n
                        if _sd is not None:
                            msgs.extend(_sd_asked)
                            final_resp = _sd
                            reply_text = _sd.text or ""
                            calls = list(_sd.tool_calls or [])
                            _model_calls = calls
                            await _chat_turn.note_until_done_side(d.platform, body, _tool_session, _round)
                            yield _ev("reset", {"reason": "check_again"})
                # ask_armed counts (v1.187.0): a turn whose ONLY armed
                # verbs are approval-gated still has real calls to run.
                if not calls or not (armed or ask_armed):
                    break
                if _round == _rounds - 1 and _office:
                    # ONE MORE ALLOTMENT (v1.402.0): a document / browser-
                    # agent turn at its last round with calls still to make
                    # gets the same number of rounds once more, instead of
                    # ending on "what is still left to do". Once per turn.
                    # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
                    _more = _chat_turn.more_rounds(
                        {*armed, *ask_armed}, override=round_budget, force=_stay,
                        harness=_harness is not None, used=_extended,
                    )
                    if _more:
                        _extended = True
                        _rounds += _more
                        await _chat_turn.note_rounds_extended(
                            platform, thread_id=str(getattr(body, "thread_id", "") or ""),
                            turn_id=str(getattr(body, "turn_id", "") or ""), rounds=_rounds,
                        )
                if _round == _rounds - 1:
                    # LAST allowed round (mirrors chat_complete): no round is
                    # left to show the model these results — skip, say so.
                    # v1.384.0: a HARNESS turn says it on its reply line
                    # (`step_limit`, the screen's "Keep going") and in the
                    # model's own progress report — no engine note under it.
                    # MIRROR NOTE (lock-step): chat_turn.
                    stopped_note = "" if _harness is not None else (
                        _chat_turn.rounds_stopped_note(_round, len(calls))
                    )
                    if _office:
                        # OFFICE WORK STAYS IN CHAT (v1.247.0) — lock-step
                        # with chat_turn: no hand-off that discards this
                        # turn's work; one tool-less answer below instead.
                        _cut_office = True
                    else:
                        escalate = True
                        escalate_reason = escalate_reason or (
                            "this needs more steps than a quick answer allows"
                        )
                    break
                # THE PROJECT'S OWN CHECKERS (part 3, Phase 3 — harness/
                # checkers) are no longer added to each editing round: since
                # v1.420.0 (C3.3, decision D1) they run ONCE, in the finish
                # check's round (`FinishCheck.prepare` hands them out), over
                # every file the reply changed. MIRROR NOTE (lock-step):
                # chat_turn.run_chat_turn.
                if not _finish_round:
                    # (The finish check's own round put the model's reply in
                    # above, as words: the model called nothing.)
                    msgs.append(LLMMessage(role="assistant",
                                           content=_assistant_text,
                                           # v1.366.0: what the MODEL called (its
                                           # dialect's names) — lock-step.
                                           tool_calls=_model_calls,
                                           # v1.263.0: provider-native blocks, replayed
                                           # verbatim by the adapter that wrote them
                                           # (Anthropic thinking + tools). [] otherwise.
                                           raw_blocks=list(getattr(final_resp, "raw_blocks", None) or [])))
                    if reply_record is not None:
                        # v1.391.0: the round's calls are kept BEFORE they
                        # run — a restart in the middle of one leaves the list
                        # ending on this turn, and a resume tells the model
                        # each call was cut off (never runs it again blindly).
                        reply_record.note_calls(_model_calls, calls)
                        reply_record.note_trust(_trust_state)
                        await reply_record.save(msgs, _head)
                # Third plan G20 (RB3, decision G14): BEFORE any of this
                # round's calls is decided, a coding session's reply reads the
                # session's level again (one row, off the loop, once a round):
                # a STRICTER level the user set while it runs, or Plan, holds
                # from here — every card predicate below reads
                # `approval_mode`, so the calls not yet started follow it. A
                # looser one waits for the next message (`tighten`).
                if _level_watch is not None and calls:
                    # (A reply that started in Plan already runs with Plan's
                    # tools: `tighten` never flips it, its watch says Plan.)
                    approval_mode, _plan_now = _level_watch.tighten(
                        approval_mode, _plan_now, await asyncio.to_thread(_level_watch.read),
                    )
                # ONE CARD FOR THE BATCH (v1.247.0) — the stream half of the
                # runtime's grouping. Read this round's calls AHEAD with the
                # same predicate the per-call card uses below, grouped by
                # permission, so a round renaming 8 files shows ONE card
                # ("rename_real_file × 8"). `_round_answers` is per round:
                # 'once' covers exactly this batch, never a later round.
                def _redacted(_c):
                    # v1.473.0: `card_args` — a value a script kept is shown
                    # as what it IS, a batch as its list of changes.
                    return _chat_turn.card_args(
                        d.platform.registry.get(_c.name), _c.arguments, ctx
                    )

                # ONE APPROVAL PER TAB (v1.266.0). An acting browser call whose
                # tab the user has already allowed ("Allow for this tab") gets
                # no card — in this predicate AND the per-call one below; the
                # two must agree or the batch card counts a call the per-call
                # branch then runs without asking. The grant lives on the
                # browser runtime and ends with the tab (browser/grants.py);
                # the risk gate INSIDE the tool never reads it.
                _browser_rt = getattr(d.platform, "browser", None)

                def _tab_covered(_c) -> bool:
                    if _browser_rt is None:
                        return False
                    try:
                        return bool(_browser_rt.tab_grant_covers(_c.name, _c.arguments))
                    except Exception:  # noqa: BLE001 — a grant lookup must never stop a turn
                        return False

                def _grant_tab(_c) -> str:
                    if _browser_rt is None:
                        return ""
                    try:
                        return str(_browser_rt.grant_tab_for(_c.name, _c.arguments) or "")
                    except Exception:  # noqa: BLE001
                        return ""

                # LOCAL ONLY ASKS FIRST (v1.332.0, L3). In a local-only turn a
                # tool that reaches past this PC (`egress.ask_first_tools`: a
                # browser tool that acts or loads an address, a channel send,
                # a command runner, a pack tool) is carded in EVERY approval
                # mode, yolo and approve-for-me included, unless its base
                # policy is deny (the registry refuses that anyway). Nothing
                # covers it: not the tab grant, not a standing or a
                # conversation grant, and the card offers "Allow once" only.
                # Each call is its own card (`_ask_first_key`), never a batch:
                # a shared perm key (`mcp_call`) must not let one answer cover
                # another pack's tool. MIRROR NOTE: `_would_card` and the
                # per-call branch below read this the same way.
                def _ask_first(_c) -> bool:
                    try:
                        return _egress.asks_first(d.platform.registry, _c.name)
                    except Exception:  # noqa: BLE001 — fail closed: ask (local only)
                        return _egress.current_scope().on

                def _ask_first_key(_c, _cp: str) -> str:
                    # The call OBJECT, not its id: an adapter may send ""
                    # for every id, and two calls must never share a card.
                    return f"{_cp}\x1f{id(_c)}"

                def _held_back(_c) -> bool:
                    # A HELD-BACK APP TOOL (third fix plan, PG1/K1): a tool
                    # that arrived in a later update of a connected app and
                    # can change things asks EVERY time until it is trusted
                    # on the app's own page, whatever is switched on for the
                    # chat (the app, a lookup, a typed name) and in every
                    # posture — "Don't ask" included: it is a blanket answer,
                    # and the quarantine is lifted by no blanket answer
                    # (v1.299.0). The one lift is the user's answer to a card
                    # about THIS tool: "for this conversation" (`card_grants`,
                    # which also holds the page's `granted_tools`) or "once"
                    # for this call. Its own card, never batched (the shared
                    # `mcp_call` key must not let a sibling's answer cover
                    # it). The registry's gate reads the same answers
                    # (`card_allow` below), so a skipped card runs nothing.
                    # MIRROR NOTE (lock-step): chat_turn refuses it.
                    # Owner decision 8 (v1.529.0): every tool of a LOCKED
                    # app too, read from the lock (not from Local only); it
                    # asks before EACH use, so no earlier "for this
                    # conversation" covers it.
                    # A call that could not run here at all (an app kept on
                    # your own models, Local only off) is never carded: the
                    # registry refuses it in the tool's own words.
                    # Next leaps 20-b: with ctx, a tool of an extension a
                    # lookup offered to this chat, waiting for the user's yes.
                    return _held(d.platform, _c.name, ctx) and (
                        _c.name not in card_grants or _locked(d.platform, _c.name)
                    ) and not _refused_here(d.platform, _c.name, ctx)

                # THE SPEND CHECK (v1.346.0, media in chat): ONCE per call of
                # the round, BEFORE any card is decided, each armed tool
                # that has an opinion about money is asked
                # (`Tool.spend_check` — today only `generate_media`, which
                # quotes the service). `ask` False = the provider says this
                # call is FREE (a Maker allowance): no card, and the call is
                # granted for THIS call only through `_grant_extra` like a
                # covered call (the v1.270.1 rule — the grant must reach the
                # registry). `ask` True = a paid or unknown price: the card,
                # in EVERY posture (yolo included — "ask before every
                # spend"), with the quote's words on it (`cost_note`), and
                # no grant of any width skips it. A local-only turn keeps
                # its own "Allow once" card (`_ask_first`) and still shows
                # the words. The quote is cached by the tool, so the start
                # after Allow pays no second estimate. MIRROR NOTE:
                # `_would_card` and the per-call branch read `_spend` the
                # same way; the agent runtime's `_pause_needed` mirrors it.
                # v1.403.0: the round's gate — the armed set, plus a team
                # turn's finish-check test run (the lead holds no command
                # tool; ``round_gate``). Every reader below uses it.
                # MIRROR NOTE (lock-step): chat_turn.
                _turn_tools = _chat_turn.round_gate({*armed, *ask_armed}, _finish, calls)
                # A DETAIL ONLY THE USER HAS (v1.489.0, tools/details): a call
                # that leaves one out (the address of a server to add) is
                # asked of the user on a QUESTION card first, and the answer
                # goes into the call's arguments, so the spend check, the
                # approval card and the ledger below all see the whole call.
                # Only where the page draws the card (`mcp_cards`), in plain
                # chat; a call refused anyway (Never run) asks nothing; a
                # Decline answers the call with a sentence, no card. The POST
                # lane cannot ask: the registry tells the model to ask in
                # words (`details.ask_in_words`).
                _detail_refused: dict[int, str] = {}
                if body.mcp_cards and _harness is None and calls:
                    from ...tools import details as _details

                    def _detail_skip(_c, _dt) -> bool:
                        _dp = _dt.perm_key() if _dt is not None else _c.name
                        return d.platform.permissions.mode_for(_dp, overrides, args=_c.arguments) is PermissionMode.DENY

                    if any(getattr(d.platform.registry.get(_c.name), "user_details", None)
                           for _c in calls if _c.name in _turn_tools):
                        _dbox: list = []
                        async with contextlib.aclosing(_chat_turn._with_side(
                            _details.fill_missing(
                                d.platform.registry, calls, _turn_tools, _ti.elicit,
                                ctx=ctx, refused=_detail_skip,
                            ),
                            _ti.side, _dbox,
                        )) as _dframes:
                            async for _side_event, _side_data in _dframes:
                                yield _sse(_side_event, _side_data)
                        _detail_refused = _dbox[0] if _dbox else {}
                # v1.407.2: the posture rides along — Ask first's guard for
                # Git's and Iron Jarvis's own files is dropped under "Don't
                # ask" (tools/base.guarded_edit_check). MIRROR NOTE
                # (lock-step): chat_turn's POST lane and the runtime pass theirs.
                # H-16 (lock-step: chat_turn): a check may keep something for
                # ITS call's run by the call's own arguments (the card mark of
                # `send_to_computer`), so `_registry_invoke` passes the same
                # `tc.arguments` dict this checks; a copy is refused there.
                _spend = await spend_checks_for(
                    d.platform.registry, calls, ctx, _turn_tools,
                    approval_mode=approval_mode,
                )
                # Next leaps 07-a (review, round 3): each armed Jarvis browser
                # call looked at ONCE, before any card, off the loop (a site
                # row is SQLite; the tab in front is read on the Jarvis
                # browser's own thread, never starting it). The POST lane
                # needs no twin: it refuses every change there in words and
                # the tools refuse every Jarvis call there (MIRROR NOTE).
                _jarvis_pre: dict[int, Any] = {}
                for _jc in calls:
                    if _jc.name not in _turn_tools:
                        continue
                    _jp = await _jarvis_precheck(
                        d.platform.registry.get(_jc.name), _jc.name, _jc.arguments,
                        chat_page=bool(_risk_turn) and _jarvis_here(),
                    )
                    if _jp.refusal or _jp.ask_site:
                        _jarvis_pre[id(_jc)] = _jp

                def _spend_once(_c) -> bool:
                    # v1.375.0: a spend check that asks ONCE, every time (a
                    # commit / push / pull request on a Build session's own
                    # branch — harness/git_guard): carded like the plan door,
                    # alone, "Allow once" and Deny only. MIRROR NOTE: the
                    # per-call branch and the agent runtime read it the same.
                    _s = _spend.get(id(_c))
                    return bool(_s is not None and _s.ask and getattr(_s, "once_only", False))

                def _no_card_here(_c) -> bool:
                    # H-19 review 2: a call its own check answers with no card
                    # because its write refuses it here and changes nothing (a
                    # site's yes for the Jarvis browser from a paired phone,
                    # `jarvis_tools.REFUSED_ON_PHONE`) shows no card at all,
                    # not even the forced card of a tool a lookup brought: an
                    # Allow there could never be kept. MIRROR NOTE:
                    # `_would_card` and the per-call branch read it the same;
                    # the POST lane never brings or arms the tool.
                    _s = _spend.get(id(_c))
                    return bool(
                        _s is not None and not _s.ask
                        and getattr(_s, "reason", "") == _REFUSED_ON_PHONE
                    )

                def _jarvis_once(_c) -> bool:
                    # Next leaps 07-a (review): a call that changes something
                    # in the Jarvis browser, where the user is signed in (a
                    # click, typing, a key, a form, a page opened), is carded
                    # ONCE-ONLY in every posture ("Don't ask" too): no answer
                    # given for this conversation, for a tab or "always" — in
                    # Your browser or in this one — covers it. MIRROR NOTE
                    # (lock-step): chat_turn's POST lane refuses it.
                    return _jarvis_asks(_c.name, _c.arguments)

                def _jarvis_blocked(_c) -> str:
                    # Next leaps 07-a (review): a Jarvis browser call that
                    # cannot run whatever the answer (its sign-in window is
                    # open, a Local only chat, a turn that is not the chat
                    # page's, the Jarvis browser off or read only for an
                    # acting call, a site switched off or not yet allowed for
                    # a page action, a page that is not http, typing into a
                    # field the read did not see or a password field) is never
                    # carded (no question while the user signs in, no Allow
                    # that could not run): refused in the tool's own words
                    # through the registry's recorded deny path below.
                    # Round 3: read from `_jarvis_pre` (made off the loop).
                    return _jarvis_pre.get(id(_c), _JARVIS_NO_PRE).refusal

                def _jarvis_site(_c) -> str:
                    # 07-a review (round 3): the site a page opened in the
                    # Jarvis browser would ask about (no row yet). The once-only
                    # card names it ("Let the Jarvis browser open <site>?") and
                    # its "Allow once" writes the row before the call runs, so
                    # the tool does not ask again: ONE card per page opened.
                    return _jarvis_pre.get(id(_c), _JARVIS_NO_PRE).ask_site

                def _would_card(_c) -> str:
                    # A PROTECTED setting is carded even in Auto-approve
                    # (redesign S3, ALWAYS_CARD_TOOLS). MIRROR NOTE: the
                    # per-call branch below repeats this rule.
                    if _c.name not in _turn_tools:
                        return ""
                    if _jarvis_blocked(_c):
                        return ""
                    if _plan_now and not _plan_now_allows(_c.name):
                        # Third plan G20 (RB3): refused below, never carded.
                        return ""
                    if _c.name in _ONCE_ONLY or _spend_once(_c) or _jarvis_once(_c):
                        # v1.367.0: the plan door cards in EVERY posture, by
                        # itself (never batched with another call). The
                        # per-call branch below is what DECIDES (pinned); this
                        # mirror keeps the two predicates agreeing (the
                        # v1.247.0 rule) — its per-call key joins no batch, so
                        # it changes no grouping by itself. v1.375.0: so does
                        # a once-only spend check (a commit / push on a Build
                        # session's branch, harness/git_guard).
                        _ct = d.platform.registry.get(_c.name)
                        _cp = _ct.perm_key() if _ct is not None else _c.name
                        if d.platform.permissions.mode_for(_cp, overrides, args=_c.arguments) is PermissionMode.DENY:
                            return ""
                        return _ask_first_key(_c, _cp)
                    if _ask_first(_c):
                        _ct = d.platform.registry.get(_c.name)
                        _cp = _ct.perm_key() if _ct is not None else _c.name
                        if d.platform.permissions.mode_for(_cp, overrides, args=_c.arguments) is PermissionMode.DENY:
                            return ""
                        return _ask_first_key(_c, _cp)
                    _ct = d.platform.registry.get(_c.name)
                    _cp = _ct.perm_key() if _ct is not None else _c.name
                    _cm = d.platform.permissions.mode_for(_cp, overrides, args=_c.arguments)
                    if _held_back(_c) or _is_locked_mcp_resource_call(d.platform, _c):
                        # PG1 + C15-A14: its own card, in every posture (MIRROR
                        # NOTE: the per-call branch's `_held_card` / `_lock_card`).
                        return "" if _cm is PermissionMode.DENY else _ask_first_key(_c, _cp)
                    if _night_asks(_c.name) and _cm is not PermissionMode.DENY and not _no_card_here(_c):
                        # v1.398.0 review: THE NIGHT ALLOW-LIST — the per-call
                        # branch below decides (MIRROR NOTE).
                        return _cp
                    _sc = _spend.get(id(_c))
                    if (approval_mode == "yolo" and _c.name not in ALWAYS_CARD_TOOLS
                            and not _finish_needs_a_person(_c)):
                        # v1.346.0: a priced call cards even here.
                        return _cp if (_sc is not None and _sc.ask and _cm is not PermissionMode.DENY) else ""
                    _asks = (
                        _cm is PermissionMode.ASK
                        and _cp not in armed_grant
                        and _c.name not in armed_grant
                    )
                    if approval_mode == "always_ask":
                        _asks = _asks or (
                            _c.name in STRICT_ASK_TOOLS
                            and _c.name not in card_grants
                            and _cm is not PermissionMode.DENY
                        )
                    if (_lookup_judged(_c.name) and _cm is not PermissionMode.DENY
                            and _cp not in armed_grant and _c.name not in armed_grant):
                        _asks = True  # v1.575.0: Auto's to judge, whatever its tier
                    if _asks and _tab_covered(_c):
                        _asks = False
                    if _asks and _grant_covers(d.platform, _grant_scopes, _c.name, _c.arguments):
                        _asks = False  # v1.299.0: a standing grant covers it
                    if _sc is not None and _cm is not PermissionMode.DENY:
                        # v1.346.0: the spend check decides — free runs,
                        # priced asks, whatever a grant said.
                        _asks = bool(_sc.ask)
                    if _asks and id(_c) in _auto_ok:
                        # v1.406.0 part 2: Accept edits / Auto let this call
                        # through (the pre-pass below — never a forced card,
                        # which returned above). MIRROR NOTE: the per-call
                        # branch reads `_auto_ok` the same way.
                        _asks = False
                    return _cp if _asks else ""

                def _night_asks(_name: str) -> bool:
                    # v1.398.0 review (night shift N1, decision 4): in a NIGHT
                    # task's turn only the night's allow-list runs unasked
                    # (`harness/night.RUNS_UNASKED`: file edits, commands,
                    # reading, the step list, the helpers); every other tool
                    # it holds — the web, the agent's browser, an app — is
                    # CARDED whatever its tier or the posture says, past
                    # every grant, and so is declined after the card wait.
                    # False for every other turn (no NightTurn). MIRROR NOTE:
                    # `_would_card` and the per-call branch read it the same.
                    # v1.479.0: so is a tool a LOOKUP brought (`_looked_up`,
                    # the owner's decision 1: a change found by lookup always
                    # shows a card first) — the same forced card, in a turn
                    # that is no night task.
                    # v1.575.0 (the owner's yes): not under AUTO, where the
                    # rules and the quick check judge it like any other call
                    # the default level would card (`_lookup_cards`). The
                    # POST lane needs no twin: a found changer never joins
                    # where nobody can be asked.
                    return (
                        (_night_turn is not None and _night_mod.asks_at_night(_name))
                        or _lookup_cards(_name)
                    )

                def _lookup_cards(_name: str) -> bool:
                    # A lookup-brought tool's FORCED card: every level but Auto.
                    return _name in _looked_up and _auto.lookup_forces_card(approval_mode)

                def _lookup_judged(_name: str) -> bool:
                    # v1.575.0: under AUTO a lookup-brought tool is AUTO'S TO
                    # JUDGE on every call, WHATEVER ITS OWN TIER. The join
                    # gives it an "ask" rule, but `mode_for` reads an ask on
                    # the read-only web tools as allow, and the forced card
                    # was the only thing that looked at those: without this a
                    # web tool the model looked up would run under Auto with
                    # no rule and no quick check. So the call is a card
                    # candidate here, and the pre-pass below decides it.
                    # MIRROR NOTE: `_would_card` and the per-call branch.
                    return _auto.lookup_judged(_name, _looked_up, approval_mode)

                def _finish_needs_a_person(_c) -> bool:
                    # THE FINISH CHECK (part 3, Phase 2; review): the folder's
                    # own check — text the FOLDER wrote, never a call the model
                    # chose — is never run on auto-approve's per-call grant
                    # (the v1.366.0 plugin-check rule): under yolo it is
                    # judged as under approve-for-me, so it cards unless a
                    # grant wider than one call covers the command tool.
                    # MIRROR NOTE: the POST lane never auto-grants a call, so
                    # it needs no twin; `_would_card` and the per-call branch
                    # below read it the same way.
                    if _finish is not None and _finish.needs_a_person(_c):
                        return True
                    # Part 3, Phase 3 (review): a project CHECKER's run (ruff,
                    # mypy, eslint, tsc after an edit — harness/checkers) is
                    # the same kind of call: the APP's command, running a
                    # program the PROJECT supplies. Never on auto-approve's
                    # per-call grant either.
                    # v1.417.0 (C1.3, decision D1): under "Don't ask" Iron
                    # Jarvis's own checker runs with no card (the posture is
                    # the person's standing answer); the folder's own check
                    # above keeps its card in every posture.
                    _cks = getattr(_harness, "checkers", None) if _harness is not None else None
                    return _cks is not None and _cks.needs_a_person(_c, posture=approval_mode)

                # ACCEPT EDITS / AUTO (v1.406.0 part 2, core/auto_approve). For
                # each call the DEFAULT posture would card (`_would_card` with
                # `_auto_ok` still empty), the RULES decide — off the loop (an
                # edit's paths are resolved) — and under Auto a call they leave
                # undecided gets ONE judgement on the turn's own model (inside
                # this turn: its hold, account pin and Local only scope apply;
                # billed below). A forced card (once-only, Local only, the night,
                # a price) never reaches either. `_auto_ok`: id(call) -> rule.
                _auto_ok: dict[int, str] = {}
                # v1.417.0 (C1.7): the rule that KEPT a card here (its words
                # ride the card's `why`): id(call) -> rule name.
                _auto_kept: dict[int, str] = {}
                # v1.417.0 (C1.4): Ask first runs the same pre-pass for ONE
                # rule only — the read-only command list (`classify` decides
                # nothing else for it). "Ask before every action" never.
                if (approval_mode in _auto.EASED_MODES or approval_mode == _auto.ASK_FIRST) and calls:
                    # v1.406.0 part 2 follow-ups: what THIS turn may have
                    # changed so far — every edit's target and every command's
                    # or code cell's text, this round's included — so a test
                    # run after a setup file changed is judged, never passed.
                    for _c in calls:
                        _auto_state["changed"].extend(_auto.changes_of(_c.name, _c.arguments))
                    _auto_changed = tuple(_auto_state["changed"])
                    _auto_cands: list[tuple[Any, str, bool, bool]] = []
                    for _c in calls:
                        if not _would_card(_c):
                            continue
                        if approval_mode == _auto.ASK_FIRST:
                            # v1.417.0 review (C1.4): a folder's OWN "ask"
                            # rule on the tool (plugins.toml [[rules]], the
                            # one writer of an "ask" override here) is the
                            # user's — the read-only pass never overrides it
                            # under the default posture.
                            _ct0 = d.platform.registry.get(_c.name)
                            if "ask" in (overrides.get(_c.name),
                                         overrides.get(_ct0.perm_key() if _ct0 is not None else _c.name)):
                                continue
                        _sc0 = _spend.get(id(_c))
                        _forced = (
                            "once_only" if (_c.name in _ONCE_ONLY or _spend_once(_c))
                            # 07-a review: never passed by Accept edits / Auto.
                            else "jarvis_browser" if _jarvis_once(_c)
                            else "local_only" if _ask_first(_c)
                            # 20-b: its extension waits for the user's yes.
                            else "use_extension" if _chat_turn.use_card_for(d.platform, ctx, _c.name)
                            else "looked_up" if _lookup_cards(_c.name)
                            else "night" if _night_asks(_c.name)
                            else "priced" if (_sc0 is not None and _sc0.ask)
                            else ""
                        )
                        _auto_cands.append((
                            _c, _forced, bool(_finish_needs_a_person(_c)),
                            bool(_quarantined(d.platform, _c.name)),
                        ))
                    if _auto_cands:
                        _auto_ws = getattr(ctx, "workspace", None)
                        _auto_low = bool(_trust_state["low"] or _trust_state["tainted"])

                        def _auto_rules():
                            return [
                                _auto.classify(
                                    _c.name, _c.arguments, mode=approval_mode,
                                    tool=d.platform.registry.get(_c.name), workspace=_auto_ws,
                                    forced=_f, low_trust=_auto_low, quarantined=_q,
                                    needs_a_person=_np, changed=_auto_changed,
                                )
                                for _c, _f, _np, _q in _auto_cands
                            ]

                        _auto_verdicts = await asyncio.to_thread(_auto_rules)
                        _judge_routes: list[Any] = []
                        _to_judge: list[Any] = []
                        for (_c, _f, _np, _q), _v in zip(_auto_cands, _auto_verdicts):
                            if _v.kind == _auto.PASS:
                                _auto_ok[id(_c)] = _v.rule
                            elif _v.kind == _auto.JUDGE and approval_mode == _auto.AUTO:
                                _to_judge.append(_c)
                            elif _v.kind == _auto.ASK and _v.rule:
                                _auto_kept[id(_c)] = _v.rule
                        if _to_judge:
                            if _auto_state["judge"] is None:
                                _jmsgs = getattr(body, "messages", None)
                                _auto_state["judge"] = _auto.AutoJudge(
                                    router=d.platform.router,
                                    provider=str(route_provider or provider_choice or ""),
                                    model=str(route_model or model_choice or ""),
                                    request=_auto.request_of(_jmsgs),
                                    # v1.417.0 (C1.5): the turn's FIRST
                                    # request beside the newest one.
                                    first_request=_auto.first_request_of(_jmsgs),
                                    # Read at call time (a seam tests set).
                                    timeout_s=_auto.JUDGE_TIMEOUT_S,
                                    max_calls=_auto.MAX_JUDGEMENTS_PER_TURN,
                                    # The turn's working folder: without
                                    # it the judge cannot tell a copy made
                                    # inside the folder from one elsewhere.
                                    folder=str(_auto_ws or ""),
                                    # v1.790.0 (F2): KV-cache protection &
                                    # sidecar lookup for local providers.
                                    config=d.platform.config,
                                )
                            _judge = _auto_state["judge"]
                            _judge.bill = _judge_routes.append
                            # v1.417.0 (C1.5): what the assistant last said
                            # (this round's words before its calls, else the
                            # previous reply), so a call is judged in context.
                            _judge.last_reply = _auto.last_reply_of(
                                msgs, reply_text,
                            )
                            # v1.417.0 (C1.5): the round's judgements run
                            # TOGETHER (one wait, not one per call; each is
                            # bounded by `JUDGE_TIMEOUT_S` and fails closed).
                            _answers = await asyncio.gather(*(
                                _judge.judge(_c.name, _redacted(_c), _grant_hash(_c.name, _c.arguments))
                                for _c in _to_judge
                            ))
                            for _c, _ans in zip(_to_judge, _answers):
                                if _ans == "allow":
                                    _auto_ok[id(_c)] = _auto.JUDGE_RULE
                                else:
                                    # Looked and said ask, never answered,
                                    # or out of judgements: the card says
                                    # which (three different things to fix).
                                    _auto_kept[id(_c)] = _judge.kept_rule(
                                        _c.name, _grant_hash(_c.name, _c.arguments),
                                    )
                        for _jr in _judge_routes:
                            # Billed to the turn like any other model call.
                            _ju = getattr(getattr(_jr, "response", None), "usage", None) or {}
                            usage_in += int(_ju.get("input_tokens", 0) or 0)
                            usage_out += int(_ju.get("output_tokens", 0) or 0)
                            _tally.add(
                                str(getattr(_jr, "provider", "") or route_provider),
                                str(getattr(_jr, "model", "") or route_model), _ju,
                            )
                            completions += 1
                _round_asks: dict[str, list] = {}
                for _c in calls:
                    _cp = _would_card(_c)
                    if _cp:
                        _round_asks.setdefault(_cp, []).append(_c)
                _round_answers: dict[str, str] = {}
                # 07-c review 5: whether each answer above was given away from this PC.
                _round_away: dict[str, bool] = {}
                # A ROUND'S READERS RUN TOGETHER (v1.311.0) — three phases,
                # lock-step with chat_turn's loop:
                #   1. DECIDE, serially and in call order, BEFORE anything
                #      runs: the repeated-call guard and EVERY approval card
                #      of the round (consent first — no call of the round
                #      starts while a card is still open);
                #   2. RUN through the ONE shared runner (`_run_tool_round`):
                #      allow-listed readers that did not card run TOGETHER,
                #      then everything else serially in model order. A
                #      reader's taint is settled before any writer starts;
                #   3. RECORD in CALL order (`ready`): the receipt lists, the
                #      `finished` frame and the role="tool" message — so the
                #      frames and the assistant turn's tool results keep the
                #      model's order whatever order the readers finished in.
                # (`_turn_tools` — the round's gate — was read above, before
                # the spend checks: v1.403.0's `round_gate`.)
                _plans: list[dict[str, Any]] = []
                for tc in calls:
                    _t = d.platform.registry.get(tc.name)
                    # REDACT args before they cross the wire — a planted secret
                    # (secrets/computeruse tools redact) never streams to the
                    # browser; same guard the DB-persist path uses.
                    safe_args = _chat_turn.card_args(_t, tc.arguments, ctx)
                    _plan: dict[str, Any] = {
                        "t": _t, "safe_args": safe_args, "refused": "",
                        "carded": False, "card_deny": "", "grant_extra": set(),
                        # PG1 (third fix plan): this call's own card said
                        # "once" — the registry's `card_allow` for it.
                        "card_once": set(),
                        # v1.503.0 (north-star 3.12): the label a card's
                        # refusal is recorded under ("" = the registry's
                        # default, "permission denied" — the user's No).
                        "card_deny_label": "",
                        # v1.473.0 review: the fingerprints of the kept
                        # values this call names, taken HERE, where its card
                        # is built. A carded call runs only while they still
                        # match (`_registry_invoke`): a script later in this
                        # round cannot swap what the user was shown.
                        "kept_pins": _chat_turn.kept_pins_for(tc.name, tc.arguments, ctx),
                    }
                    _plans.append(_plan)
                    # MID-TURN APPROVAL (v1.187.0). The two halves of this
                    # mechanism predate it: `authorize` names the
                    # interactive session grant as the sanctioned lift for
                    # an ask-tier tool, and `invoke` has carried
                    # `deny_reason=` since v1.155.0 for "a caller that
                    # already asked a human and was refused". Nothing in
                    # chat ever ASKED — an ask-tier call was silently
                    # denied and the user learned from a footnote. Now the
                    # turn pauses, the card renders, and the decision is
                    # genuinely the user's — including the refusal, which
                    # is why the deny path still calls `invoke`: the
                    # refusal must reach the ledger as a decision a human
                    # made, not vanish as a call that never happened.
                    #
                    # BEFORE the "started" frame, so the tool card never
                    # spins while the app is waiting on a human.
                    # REPEATED CALL (v1.274.0): the same tool with the same
                    # arguments already failed REPEATED_CALL_LIMIT times this
                    # turn. It is answered, not run — and not CARDED: asking
                    # the user to approve a call the lane will not run would
                    # make their Allow a lie. MIRROR NOTE (lock-step):
                    # chat_turn.py's loop does the same at its invoke.
                    _call_key = _repeat_key(tc.name, tc.arguments)
                    _plan["key"] = _call_key
                    if _plan_now and not _plan_now_allows(tc.name):
                        # Third plan G20 (RB3, decision G14): Plan was switched
                        # on while this reply ran — a call that changes
                        # something is refused through the registry's deny path
                        # (recorded on the ledger; no card: it cannot run).
                        _plan["card_deny"] = _PLAN_NOW_REFUSAL
                        continue
                    if id(tc) in _detail_refused:
                        # v1.489.0: the user declined the question card for a
                        # detail this call needs: answered, not run, no card.
                        _plan["refused"] = _detail_refused[id(tc)]
                        continue
                    if _failed_calls.get(_call_key, 0) >= REPEATED_CALL_LIMIT:
                        _plan["refused"] = repeated_call_refusal(tc.name, _failed_calls[_call_key])
                        continue
                    # v1.479.0 (review): a reader a LOOKUP brought is never
                    # pointed at a path on another computer; answered, not
                    # run and not carded. MIRROR NOTE (lock-step): chat_turn.
                    _lk_refusal = _chat_turn.looked_up_refusal(ctx, tc.name, tc.arguments)
                    if _lk_refusal:
                        _plan["refused"] = _lk_refusal
                        continue
                    # Next leaps 07-a (review): the Jarvis browser's sign-in
                    # window is open, or this chat is Local only: refused in
                    # those words and recorded, never carded (`_jarvis_blocked`;
                    # `_would_card` reads it the same). Only for a call armed
                    # this turn: anything else is refused as "not armed".
                    _jw = _jarvis_blocked(tc) if tc.name in _turn_tools else ""
                    if _jw:
                        _plan["card_deny"] = _jw
                        _plan["card_deny_label"] = "not run"
                        continue
                    _grant_extra: set[str] = set()
                    _perm_name = _t.perm_key() if _t is not None else tc.name
                    _mode = d.platform.permissions.mode_for(_perm_name, overrides, args=tc.arguments)
                    # THE POSTURE DECIDES WHETHER A CARD RENDERS
                    # (v1.188.0). The engine's answer is unchanged in
                    # every mode — the posture only chooses when to put a
                    # human between an *askable* call and its execution:
                    #   approve_for_me  engine-ask only (v1.187.0);
                    #   always_ask      engine-ask PLUS file edits + web,
                    #                   unless a card already granted the
                    #                   tool this conversation;
                    #   yolo            never — an engine-ask is granted
                    #                   because the user pre-approved it
                    #                   from the dropdown. A base `deny`
                    #                   never reaches this branch (it is
                    #                   not ASK) and `invoke` refuses it
                    #                   in yolo exactly as everywhere.
                    _engine_asks = (
                        _mode is PermissionMode.ASK
                        and _perm_name not in armed_grant
                        and tc.name not in armed_grant
                    )
                    # THE ARMED SET IS THE GATE (v1.227.0, RT1): this
                    # turn's tools are `armed` + `ask_armed` (what the
                    # model was shown). Anything else is refused by the
                    # registry as "not armed" — so it must never CARD
                    # either: asking the user to approve a call that
                    # cannot run would make their Allow a lie.
                    # MIRROR NOTE (lock-step): chat_turn.py passes its
                    # armed set the same way — edit both or neither.
                    _unarmed = tc.name not in _turn_tools
                    if (approval_mode == "yolo" and tc.name not in ALWAYS_CARD_TOOLS
                            and not _finish_needs_a_person(tc)):
                        if _engine_asks:
                            _grant_extra = {tc.name, _perm_name}
                        _needs_card = False
                    elif approval_mode == "always_ask":
                        _needs_card = _engine_asks or (
                            tc.name in STRICT_ASK_TOOLS
                            and tc.name not in card_grants
                            and _mode is not PermissionMode.DENY
                        )
                    else:
                        _needs_card = _engine_asks
                    if _unarmed:
                        _needs_card = False
                    elif (_lookup_judged(tc.name) and _mode is not PermissionMode.DENY
                            and _perm_name not in armed_grant and tc.name not in armed_grant):
                        # v1.575.0: under Auto a tool a lookup brought is
                        # Auto's to judge whatever its own tier (the pre-pass
                        # passed it, or it cards). MIRROR NOTE: `_would_card`.
                        _needs_card = True
                    # LOCAL ONLY ASKS FIRST (v1.332.0, L3; see `_ask_first`
                    # above — MIRROR NOTE: `_would_card` reads it the same
                    # way). Whatever the posture decided, a reaching-out call
                    # cards, alone, and no grant below may skip it.
                    _local_ask = (
                        not _unarmed and _ask_first(tc)
                        and _mode is not PermissionMode.DENY
                    )
                    _plan["local_ask"] = bool(_local_ask)
                    # v1.367.0 (IJ harness Phase 4): the plan door
                    # (exit_plan_mode) cards in EVERY posture, alone, once —
                    # the v1.350.0 approve_plan rules. MIRROR NOTE:
                    # `_would_card` reads it the same way.
                    _once_only = (
                        not _unarmed and (tc.name in _ONCE_ONLY or _spend_once(tc) or _jarvis_once(tc))
                        and _mode is not PermissionMode.DENY
                    )
                    # PG1 (third fix plan): a HELD-BACK app tool (`_held_back`
                    # above — MIRROR NOTE: `_would_card` reads it the same
                    # way) cards in every posture, alone, and no grant below
                    # (tab, standing, a free spend verdict, Accept edits /
                    # Auto) skips it. Whatever arming put in `armed_grant`,
                    # the registry lifts it only on `card_allow`.
                    _held_card = (
                        not _unarmed and _held_back(tc)
                        and _mode is not PermissionMode.DENY
                    )
                    # Owner decision 8 (v1.529.0) + C15-A14: a LOCKED app's card
                    # (including mcp_read_resource / mcp_list_resources targeting
                    # a locked server) is "Allow once" / "Deny" only — it asks
                    # before each use.
                    _locked_mcp_res = (
                        not _unarmed
                        and _mode is not PermissionMode.DENY
                        and _is_locked_mcp_resource_call(d.platform, tc)
                    )
                    _lock_card = (_held_card and _locked(d.platform, tc.name)) or _locked_mcp_res
                    # Next leaps 20-b: the card that asks to use this tool's
                    # extension in this chat ("Allow for this chat" = on).
                    _use_ext = (
                        _chat_turn.use_card_for(d.platform, ctx, tc.name)
                        if _held_card and not _lock_card and not _quarantined(d.platform, tc.name)
                        else None
                    )
                    _card_key = (
                        _ask_first_key(tc, _perm_name)
                        if (_local_ask or _once_only or _held_card or _lock_card) else _perm_name
                    )
                    if _local_ask or _once_only or _held_card or _lock_card:
                        _needs_card = True
                        if _lock_card:
                            _grant_extra = set()
                    # v1.398.0 review: THE NIGHT ALLOW-LIST (`_night_asks`):
                    # carded whatever the posture said, and no grant below —
                    # tab, standing, a free spend verdict — lifts it.
                    _night_card = (
                        not _unarmed and _night_asks(tc.name)
                        and _mode is not PermissionMode.DENY
                        # H-19 review 2: never for a call refused here
                        # (MIRROR NOTE: `_would_card`).
                        and not _no_card_here(tc)
                    )
                    if _night_card:
                        _needs_card = True
                        _grant_extra = set()
                    if (_needs_card and not _local_ask and not _once_only and not _night_card
                            and not _held_card and not _lock_card and _tab_covered(tc)):
                        # A COVERED CALL CARRIES ITS GRANT (v1.270.1). The
                        # card is skipped, but the registry's own permission
                        # gate still runs inside `invoke` and refuses an
                        # ask-tier call with no `session_allow` — exactly
                        # what a card's 'once' answer supplies below. v1.266.0
                        # (the tab grant) and v1.270.0 (the switch) both
                        # skipped the card and forgot this line; every test
                        # stubbed `invoke`, so the refusal — 'needs approval
                        # and nothing here could ask' — reached only the
                        # user's ledger. Same shape as yolo, three lines up.
                        _needs_card = False
                        if _engine_asks:
                            _grant_extra = {tc.name, _perm_name}
                    if _needs_card and not _local_ask and not _once_only and not _night_card and not _held_card and not _lock_card and _grant_covers(
                        d.platform, _grant_scopes, tc.name, tc.arguments
                    ):
                        # A STANDING GRANT COVERS IT (v1.299.0): no card. The
                        # grant is deliberately NOT copied into `_grant_extra`
                        # — the registry's own `authorize` consults the same
                        # store with the same scopes (`grants=`/`scopes=` on
                        # the invoke below) and records the grant id on the
                        # ledger row, which a name in `session_allow` could
                        # not. The predicate and the gate read one store.
                        _needs_card = False
                    # THE SPEND CHECK (v1.346.0) — see `_spend` above. Read
                    # LAST so no grant (tab, standing, conversation, yolo)
                    # skips a PRICED call, and a FREE one runs with no card
                    # carrying its grant into the registry. A local-only
                    # card keeps its own key and "Allow once" shape.
                    _sc = _spend.get(id(tc))
                    _spend_card = False
                    if _sc is not None and not _unarmed and _mode is not PermissionMode.DENY:
                        if _sc.ask:
                            _needs_card = True
                            _spend_card = True
                        elif not _local_ask and not _night_card and not _held_card and not _lock_card:
                            _needs_card = False
                            if _engine_asks:
                                _grant_extra = {tc.name, _perm_name}
                                log.info(
                                    "chat: %s runs without a card — its own check needs none (%s)",
                                    tc.name, _sc.cost_note,
                                )
                    # ACCEPT EDITS / AUTO (v1.406.0 part 2): the pre-pass let this
                    # call through — no card, and THIS call's grant rides into
                    # the registry (the v1.270.1 rule: a skipped card must still
                    # carry its permission). Never a forced card. MIRROR NOTE:
                    # `_would_card` reads `_auto_ok` the same way.
                    _auto_rule = _auto_ok.get(id(tc), "")
                    if (_needs_card and _auto_rule and not _unarmed and not _local_ask
                            and not _once_only and not _night_card and not _spend_card
                            and not _held_card and not _lock_card):
                        _needs_card = False
                        _grant_extra = {tc.name, _perm_name}
                        _auto_state["record"].add(tc.name, _auto_rule)
                        _auto.note_auto_approved(
                            getattr(d.platform, "event_bus", None), tool=tc.name, rule=_auto_rule,
                            surface=_interrupt_surface(_tool_session, night=_night_turn),
                            mode=approval_mode,
                            thread_id=(
                                _tool_session.split(":", 1)[1] if _tool_session.startswith("build:")
                                else str(getattr(body, "thread_id", "") or "")
                            ),
                            turn_id=_step_turn, args_hash=_grant_hash(tc.name, tc.arguments),
                        )
                    _plan["carded"] = _needs_card
                    if _needs_card:
                        # 07-c review 5: who answered this call's card.
                        _m_away = False
                        if _card_key in _round_answers:
                            # ONE CARD FOR THE BATCH (v1.247.0): this call's
                            # group was answered on its first card, and the
                            # same answer covers it — 'once' is the batch,
                            # 'deny' refuses all of it.
                            _decision = _round_answers[_card_key]
                            _m_away = _round_away.get(_card_key, False)
                        else:
                            _apr = _approvals(d)
                            _group = _round_asks.get(_card_key) or [tc]
                            _count = len(_group)
                            _frame = {
                                "id": "", "call_id": tc.id,
                                "tool": tc.name, "args": safe_args,
                                # v1.299.0: the exact call's identity (a hash
                                # of the REAL arguments — not a secret) and
                                # whether the card may offer "Always".
                                "args_hash": _grant_hash(tc.name, tc.arguments),
                                # Review fix: a quarantined pack tool is
                                # never offered "Always" and the card says
                                # it is new in its pack.
                                "quarantined": _quarantined(d.platform, tc.name),
                                # v1.332.0 (L3): never on a local-only card.
                                # v1.346.0: never on a priced card either —
                                # the next quote is a different spend.
                                "can_always": _can_always(
                                    d.platform, _grant_scopes, _trust_state, tc.name
                                ) and not _local_ask and not _spend_card and not _once_only and not _lock_card
                                # v1.479.0: nor for a tool a lookup brought —
                                # "Allow for this chat" is its wider answer.
                                and tc.name not in _looked_up
                                # 20-b: nor on the card that asks to use its
                                # extension in this chat (that is its answer).
                                and _use_ext is None
                                # v1.473.0: nor for a call fed by a script's
                                # kept value — the next value under the same
                                # name is different data.
                                and "_from_script" not in (tc.arguments or {}),
                                # 0 = no expiry (v1.247.0): the turn waits
                                # for the person it asked. v1.398.0: a night
                                # task's card waits the night's card wait,
                                # then that step is declined (decision 1).
                                "timeout_s": (
                                    max(1, int(_night_turn.card_wait_s))
                                    if _night_turn is not None
                                    else max(1, int(CHAT_ASK_TIMEOUT_S))
                                    if CHAT_ASK_TIMEOUT_S else 0
                                ),
                            }
                            # CAN IT BE UNDONE (v1.352.0, G25): the tool's
                            # own undo contract, so the card says "You can
                            # undo this" / "This may not be undoable" BEFORE
                            # the user answers. Left out for a read-only
                            # tool (nothing to undo). MIRROR NOTE (lock-step):
                            # the runtime's `approval.requested` carries the
                            # same key from the same helper.
                            # v1.504.0 (4.7): what THIS call can do, not the
                            # tool's class (a note to a cloud memory base
                            # cannot be undone) — `Tool.can_undo`.
                            _rev = await _call_reversible_flag(_t, tc.arguments, ctx)
                            # v1.466.0 review: a call its own check calls
                            # irreversible (a live-Excel deletion) never
                            # says "You can undo this". MIRROR NOTE
                            # (lock-step): the runtime reads the same field.
                            if _rev and getattr(_sc, "irreversible", False):
                                _rev = False
                            if _rev is not None:
                                _frame["reversible"] = _rev
                            if _sc is not None:
                                # v1.346.0: what this call would spend, in
                                # the service's words — the card's one quiet
                                # line (ApprovalCard `approval-cost`). ONE
                                # card covers the whole same-permission
                                # batch (above), so the line names EVERY
                                # distinct quote of the group, in call order
                                # (X-review: a batch of an image and a video
                                # used to show the image's price alone).
                                # MIRROR NOTE (lock-step): the runtime's
                                # batch pause joins the same way.
                                _frame["cost_note"] = spend_words_for(
                                    _spend.get(id(_c)) for _c in _group
                                )
                            if _local_ask or _once_only or _lock_card:
                                # v1.332.0 (L3): this card offers "Allow
                                # once" and "Deny" only; any wider answer is
                                # read as once below. v1.367.0: the plan
                                # door's card too.
                                _frame["once_only"] = True
                                if _sc is not None and getattr(_sc, "reason", "") and _spend_once(tc):
                                    # v1.375.0: WHY it asks every time (the
                                    # card says so in its own words — "git":
                                    # a commit / push on a session's branch).
                                    # v1.381.0 review: under Local only too —
                                    # the local-only line hid a project's
                                    # command's (or the git guard's) reason,
                                    # so the screen could not treat it as the
                                    # safety card it is (its Enter allowed it).
                                    _frame["once_reason"] = _sc.reason
                                else:
                                    # Fourth review PG-A: EVERY once-only card
                                    # names why (the card's fallback line is
                                    # Local only's, so a locked app's card, or
                                    # one its own check asks with no reason,
                                    # said "local only" in a chat that is not).
                                    # The same order as `forced` below; "once"
                                    # = its own check (a live-Excel deletion)
                                    # or the plan door.
                                    _frame["once_reason"] = (
                                        "local_only" if _local_ask
                                        else "night" if _night_card
                                        else "locked" if _lock_card
                                        else "once"
                                    )
                            if _night_card and tc.name in _looked_up:
                                # v1.479.0 (review): a looked-up tool's card
                                # is "Allow once" and "Deny" only, and a
                                # SAFETY card (Enter never allows it): the
                                # model, not the user, chose this tool.
                                _frame["once_only"] = True
                                _frame["once_reason"] = "looked_up"
                            if _frame.get("once_only") and _jarvis_once(tc) and _jarvis_site(tc):
                                # 07-c review 5: "Let the Jarvis browser open
                                # <site>?" (its Allow writes the site's row
                                # below) is a site's yes: answered on this PC
                                # only, wherever the chat was started.
                                _frame["once_reason"] = _JARVIS_SITE_CARD
                            if (_frame.get("once_only") and _sc is not None and _spend_once(tc)
                                    and getattr(_sc, "reason", "") == _JARVIS_SITE_CARD):
                                # H-19: `jarvis_browser_site`'s own card (a
                                # site's yes) keeps its kind when a lookup
                                # brought the tool ("looked_up" above), so a
                                # phone's Allow still waits for the PC.
                                _frame["once_reason"] = _JARVIS_SITE_CARD
                            # v1.417.0 (C1.3/C1.7): WHO asks and WHY — the
                            # card's one reason line. Iron Jarvis's own call
                            # (the finish check's test run, a project's
                            # checker) is said to be Iron Jarvis's, never "the
                            # assistant's"; otherwise the rule or reason that
                            # kept the card (a spend check's own sentence, a
                            # once-only reason, Local only, the night, the
                            # eased posture's rule, "Ask before every action",
                            # else "not in this chat's grants yet"). Additive
                            # keys: an older page ignores them.
                            _own_finish = _finish is not None and _finish.owns(tc)
                            _own_cks = getattr(_harness, "checkers", None) if _harness is not None else None
                            _own_check = _own_cks is not None and _own_cks.owns(tc)
                            _frame["asker"] = (
                                _auto.ASKER_IRON_JARVIS if (_own_finish or _own_check) else _auto.ASKER_MODEL
                            )
                            _frame["why"] = _auto.card_why(
                                own=(
                                    _auto.FINISH_WHY if _own_finish
                                    else _auto.checker_why(_own_cks.checker_name(tc)) if _own_check
                                    else ""
                                ),
                                plan=tc.name in _ONCE_ONLY,
                                spend_words=(
                                    str(getattr(_sc, "words", "") or "")
                                    if _sc is not None and (_spend_card or _spend_once(tc)) else ""
                                ),
                                once_reason=(
                                    str(getattr(_sc, "reason", "") or "")
                                    if _sc is not None and _spend_once(tc) else ""
                                ),
                                forced=(
                                    "local_only" if _local_ask
                                    # 07-a review: a change in the Jarvis browser.
                                    else "jarvis_browser" if _jarvis_once(tc)
                                    # 20-b: "use this extension in this chat?"
                                    else "use_extension" if _use_ext is not None
                                    else "looked_up" if (_night_card and tc.name in _looked_up)
                                    else "night" if _night_card
                                    # PG1: "it is new in its app"; owner
                                    # decision 8: "its app asks before each use".
                                    else ("quarantined" if _quarantined(d.platform, tc.name) else "locked")
                                    if (_held_card or _lock_card) else ""
                                ),
                                rule=_auto_kept.get(id(tc), ""),
                                strict=approval_mode == "always_ask",
                            )
                            if _jarvis_once(tc) and _jarvis_site(tc):
                                # 07-a review (round 3): a page opened in the
                                # Jarvis browser on a site with no row yet:
                                # this card IS the site question, by name (its
                                # "Allow once" writes the row below).
                                # H-23: a name in plain letters says why.
                                _frame["why"] = _JARVIS_ASK_SITE.format(host=_shown_host(_jarvis_site(tc)))
                            if _use_ext is not None:
                                # Next leaps 20-b: the extension the card asks
                                # to use in this chat ({id, name}); the page
                                # turns it on for the chat on "Allow for this
                                # chat". Additive: an older page ignores it.
                                _frame["use_extension"] = dict(_use_ext)
                            if (_sc is not None and _spend_card and _count == 1
                                    and isinstance(getattr(_sc, "card", None), dict)):
                                # Next leaps 23-c: a card shown IN FULL (the
                                # council's start card: every seat, where it
                                # runs and what it costs). Additive: an older
                                # page shows `why` and `cost_note` as before.
                                _frame["start_card"] = dict(_sc.card)
                            # Fourth review BS1: the card is FILED with its
                            # kind — the cards the lane later narrows to
                            # "once" (below) — so the registry refuses a
                            # grant's answer on it (the sidebar's switch, any
                            # surface) and `once_kind` tells a surface what it
                            # is. The same test as the interruption count.
                            _card_once = bool(
                                _local_ask or _once_only or _spend_card or _lock_card
                                or (_night_card and tc.name in _looked_up)
                            )
                            _card_reason = str(
                                _frame.get("once_reason")
                                or ("local_only" if _local_ask else "priced" if _spend_card else "")
                            )
                            if _count > 1:
                                _examples = [
                                    _redacted(_c) for _c in _group[:3]
                                ]
                                _ap_id, _fut = _apr.request(
                                    tc.name, safe_args,
                                    count=_count, examples=_examples,
                                    once_only=_card_once, once_reason=_card_reason,
                                )
                                _frame["count"] = _count
                                _frame["examples"] = _examples
                            else:
                                _ap_id, _fut = _apr.request(
                                    tc.name, safe_args,
                                    once_only=_card_once, once_reason=_card_reason,
                                )
                            _frame["id"] = _ap_id
                            if _sc is not None and getattr(_sc, "pc_detail", None):
                                # H-11: what this card shows on THIS PC's own
                                # screen only (a coding session's Send names
                                # its files), kept under the card's id for
                                # `GET /peers/asks/{id}/names` (the phone's
                                # door refuses it), never in the frame.
                                # MIRROR NOTE: the POST lane never cards such
                                # a call (it refuses it in `words`), and the
                                # runtime's card carries `words` only.
                                from ...tools.base import hold_pc_detail as _hold_pc

                                # H-16: when the names are pushed out, the
                                # card's mark goes with them (`pc_dropped`),
                                # so its Send is refused; the frame says the
                                # card names changes on this PC (no name), so
                                # the page can say they are no longer kept.
                                _hold_pc(_ap_id, _sc.pc_detail, getattr(_sc, "pc_dropped", None))
                                _frame["names_on_pc"] = True
                            # v1.402.0 (the autonomy metrics): this card, for
                            # COUNTING ONLY — `interrupt.asked` now, and
                            # `interrupt.answered` (decision, who answered,
                            # how long it took) when it settles. Never an
                            # alert, never the arguments (core/approvals).
                            # A priced card is approved one spend at a time,
                            # so it counts as a once-only safety card.
                            _inote = _InterruptNote(
                                getattr(d.platform, "event_bus", None),
                                kind="plan" if tc.name in _ONCE_ONLY else "card",
                                tool=tc.name,
                                surface=_interrupt_surface(_tool_session, night=_night_turn),
                                ask_id=_ap_id,
                                thread_id=(
                                    _tool_session.split(":", 1)[1] if _tool_session.startswith("build:")
                                    else str(getattr(body, "thread_id", "") or "")
                                ),
                                turn_id=_step_turn,
                                once_only=_card_once,
                                reason=_card_reason,
                                args_hash=str(_frame.get("args_hash") or ""),
                                # The level and the rule that kept the card,
                                # so the record says why Auto still asked.
                                mode=str(approval_mode or ""),
                                rule=_auto_kept.get(id(tc), ""),
                                # (review) a new chat's first turn learns its
                                # chat when the page's first save links it.
                                thread_for=_turn_thread_lookup(d, _step_turn),
                            )
                            _inote.asked()
                            # v1.417.0 (C1.2): an ORDINARY card (never a
                            # once-only, priced, Local only or night one) is
                            # watched, so a grant a helper of this session
                            # makes meanwhile answers it.
                            if not (_local_ask or _once_only or _spend_card or _night_card or _held_card or _lock_card):
                                _watch_session_ask(_sg_turn, _ap_id, {_c.name for _c in _group})
                            # v1.327.0: the chat reads "waiting on you" from
                            # BEFORE the card goes out until it is answered
                            # (unparked in the `finally` below; the entry
                            # leaves with the turn however it ends).
                            if thread_turn is not None:
                                thread_turn.park()
                            yield _sse("approval", _frame)
                            _decision = "timeout"
                            _stopped = False
                            _aloop = asyncio.get_running_loop()
                            _deadline = (
                                _aloop.time() + _night_turn.card_wait_s
                                if _night_turn is not None
                                else _aloop.time() + CHAT_ASK_TIMEOUT_S
                                if CHAT_ASK_TIMEOUT_S else None
                            )
                            _beat = _aloop.time()
                            # THE PHONE (v1.392.0, decision 3): a coding
                            # session's card nobody answers in the app for
                            # `stall.PHONE_AFTER_S` becomes the agent runtime's
                            # own `approval.requested`, so a phone channel
                            # gets the one answerable line (comm/prompts +
                            # the notifier) and its approve / deny resolves
                            # THIS card through the one registry. Never a
                            # safety card (once-only, Local only, priced).
                            _phone = (
                                _stall.PhoneAsk(
                                    d.platform, _ap_id, tc.name,
                                    thread_id=str(getattr(body, "thread_id", "") or ""),
                                    count=_count,
                                    # v1.398.0 review (decision 1): a NIGHT
                                    # task's card goes to the phone at once,
                                    # and says when it is declined.
                                    **(
                                        {"after_s": 0.0, "expires_s": float(_night_turn.card_wait_s)}
                                        if _night_turn is not None else {}
                                    ),
                                )
                                if _coding_session and _stall.phone_may_ask(
                                    once_only=bool(_once_only or _lock_card), local_ask=bool(_local_ask),
                                    priced=bool(_spend_card),
                                    # v1.392.0: a Local only turn keeps every
                                    # card in the app (a phone is a cloud).
                                    local_only=bool(_egress.current_scope().on),
                                )
                                else None
                            )
                            _m_normal = False
                            try:
                                while True:
                                    _now = _aloop.time()
                                    if _deadline is not None and _now >= _deadline:
                                        break
                                    _slice = (
                                        _ASK_POLL_S if _deadline is None
                                        else min(_ASK_POLL_S, _deadline - _now)
                                    )
                                    try:
                                        # shield: a slice expiring must not
                                        # CANCEL the future — the user's
                                        # click can land in the next slice.
                                        _decision = await asyncio.wait_for(
                                            asyncio.shield(_fut),
                                            timeout=_slice,
                                        )
                                        break
                                    except asyncio.TimeoutError:
                                        # STOP WHILE PARKED (v1.247.0): with
                                        # no expiry, Stop (from any window)
                                        # or a dropped connection is the one
                                        # way out besides an answer.
                                        if await _stop():
                                            _stopped = True
                                            break
                                        if _phone is not None:
                                            _phone.tick()
                                        if _aloop.time() - _beat >= 15.0:
                                            _beat = _aloop.time()
                                            # SSE comment — keeps the
                                            # connection alive through a slow
                                            # human decision without
                                            # inventing a frame type.
                                            yield ": keepalive\n\n"
                                _m_normal = True
                            finally:
                                # v1.402.0: who answered, read before the
                                # registry forgets the ask. A wait that never
                                # ended by itself (the client went away, the
                                # turn was cut off) is settled "stopped".
                                _m_actor = _settled_actor(
                                    _apr, _ap_id, "stopped" if _stopped else _decision
                                )
                                # 07-c review 5: answered away from this PC
                                # (a phone's press, a destination's reply).
                                _m_away = _was_answered_away(_apr, _ap_id)
                                if not _m_normal:
                                    _inote.answered("stopped", "app")
                                _unwatch_session_ask(_sg_turn, _ap_id)
                                _apr.pop(_ap_id)
                                if thread_turn is not None:
                                    thread_turn.unpark()
                                if _phone is not None:
                                    # The phone's prompt expires with the card
                                    # (`approval.resolved`, only when it went).
                                    _phone.close("stopped" if _stopped else _decision)
                            if not _stopped and _decision not in ("deny", "timeout") and await _stop():
                                # Third plan G19 (SB2): an Allow that arrived
                                # AFTER Stop (inside one poll, or from another
                                # window) does nothing: the call is refused
                                # through the registry (recorded, never run)
                                # and the reply ends as a stopped one.
                                _stopped = True
                                try:
                                    await d.platform.registry.invoke(
                                        tc.name, tc.arguments,
                                        _harness.ctx_for(ctx, tc) if _harness is not None else ctx,
                                        d.platform.permissions, overrides,
                                        allowed_names=_turn_tools,
                                        deny_reason=_STOPPED_BEFORE_RUN,
                                        deny_label=_chat_turn.CARD_TIMEOUT_LABEL,
                                    )
                                except Exception:  # noqa: BLE001 — the call is not run either way
                                    log.warning("could not record a call refused after Stop", exc_info=True)
                            if _stopped:
                                _inote.answered("stopped", _m_actor)
                                # Completed rounds were billed; the ledger
                                # says CANCELLED through the one writer, and
                                # no frame is emitted (as every stop path).
                                _persist_once(AgentState.CANCELLED)
                                return
                            if (_local_ask or _once_only or _lock_card) and _decision in ("tab", "conversation", "always"):
                                # v1.332.0 (L3): a local-only card is "Allow
                                # once": no tab grant, no conversation grant,
                                # no standing grant is recorded from it.
                                # Owner decision 8: a locked app's card too.
                                _decision = "once"
                            if (_night_card and tc.name in _looked_up
                                    and _decision in ("tab", "conversation", "always")):
                                # v1.479.0 (review): a looked-up tool is
                                # allowed one call at a time; no grant (and no
                                # standing "always") is recorded from its card.
                                _decision = "once"
                            if _spend_card and _decision in ("tab", "conversation", "always"):
                                # v1.346.0: a PRICED call is approved one
                                # spend at a time — no grant outlives it.
                                _decision = "once"
                            if _decision == "tab":
                                # Recorded BEFORE the resolved frame goes
                                # out, so a panel painting "allowed in this
                                # tab" from that frame reads a fact.
                                _grant_tab(tc)
                            # v1.402.0: the answer as it took effect (a wider
                            # answer on a once-only card counts as "once").
                            _inote.answered(_decision, _m_actor)
                            yield _sse("approval_resolved", {
                                "id": _ap_id, "call_id": tc.id,
                                "tool": tc.name, "decision": _decision,
                            })
                            # v1.355.0 (G64): the reply records what the
                            # user allowed — the frame's own decision, once
                            # per answered card (a batch replay below is the
                            # same answer, not a new one).
                            _approved = _chat_turn.approved_entry(
                                tc.name, _decision, _count
                            )
                            # v1.417.0 (C1.2): a card a session grant settled
                            # (actor "grant") is not one the user answered.
                            if (_approved is not None and _m_actor != "grant"
                                    and len(approved_calls) < _chat_turn.APPROVED_MAX):
                                approved_calls.append(_approved)
                            _round_answers[_card_key] = _decision
                            _round_away[_card_key] = bool(_m_away)
                            if _use_ext is not None:
                                # Next leaps 20-b: "Allow for this chat" on the
                                # card that asks to use this extension here is
                                # the same as switching it on (this reply's
                                # other tools of it join as that arms them);
                                # Deny keeps it out of this chat. In place.
                                _chat_turn.extension_answered(
                                    d, ctx, tc.name, _decision, armed=armed, auto_armed=auto_armed,
                                    ask_armed=ask_armed, overrides=overrides,
                                    armed_grant=armed_grant, found_asks=_looked_up,
                                )
                        if _decision == "tab":
                            # The tab is granted (above); THIS call is "once".
                            _round_answers[_card_key] = "once"
                            _decision = "once"
                        if _decision == "always":
                            # ALWAYS (v1.299.0): this call runs as "once" AND
                            # the EXACT call is remembered as a standing grant
                            # in the turn's strongest scope (project > chat),
                            # 30 days, labelled with the redacted args. Minted
                            # OFF the loop; a batch sibling replaying this
                            # answer mints its own exact row. No store = "once".
                            # MIRROR NOTE (lock-step): the agent runtime's
                            # `_pause_for_approval` does the same.
                            _store = getattr(d.platform, "grants", None)
                            if _store is not None:
                                try:
                                    _store.bind_loop(asyncio.get_running_loop())
                                    await asyncio.to_thread(
                                        _mint_always, d.platform, _grant_scopes,
                                        tc.name, tc.arguments, safe_args,
                                    )
                                except Exception:  # noqa: BLE001 — never fail the call over the record
                                    pass
                            _decision = "once"
                        if _decision == "once":
                            _grant_extra = {tc.name, _perm_name}
                            # PG1 + C15-A14: the user's answer about THIS call,
                            # kept apart from the names arming added — the one
                            # "once" that lifts a held-back tool (`card_allow`).
                            # For mcp_read_resource / mcp_list_resources also
                            # record the server-scoped token `<tool>:<server>`.
                            _once_allow = {tc.name}
                            if tc.name in ("mcp_read_resource", "mcp_list_resources") and isinstance(tc.arguments, dict):
                                _mcp_srv = str(tc.arguments.get("server") or "").strip()
                                if _mcp_srv:
                                    _once_allow.add(f"{tc.name}:{_mcp_srv}")
                            _plan["card_once"] = _once_allow
                            # 07-c review 5: the call runs marked with WHO
                            # answered its card (`_registry_invoke`).
                            _plan["card_away"] = bool(_m_away)
                            if _jarvis_once(tc) and _jarvis_site(tc):
                                # 07-a review (round 3): the user said yes to
                                # "Let the Jarvis browser open <site>?" on this
                                # call's card: its row is written now (off the
                                # loop), so the tool's door does not ask the
                                # same question a second time. 07-c review 5:
                                # never from an Allow pressed away from this
                                # PC; the call is then refused in words.
                                with _answered_away(bool(_m_away)):
                                    _site_written = await _allow_jarvis_site(
                                        getattr(d.platform, "jarvis_browser", None), _jarvis_site(tc),
                                    )
                                if not _site_written:
                                    _plan["card_deny"] = _JARVIS_SITE_FROM_PHONE.format(host=_jarvis_site(tc))
                                    _plan["card_deny_label"] = "not run"
                        elif _decision == "conversation":
                            # Rest of THIS turn's rounds. For later turns
                            # the client does TWO things (v1.312.0): it
                            # arms the tool when the arming cap has room
                            # (so it stays available) AND records the name
                            # in the thread setup's `granted_tools`, which
                            # it sends back as `body.granted_tools` — the
                            # server honours that through
                            # `_conversation_grants` for a tool the turn
                            # armed some other way (a grant never arms).
                            # Do not drop the field as redundant: arming
                            # alone cannot stop strict mode re-carding, and
                            # past the cap there is no arming at all.
                            # IN-PLACE update, not
                            # `|=`: an augmented assignment would bind
                            # `armed_grant` as a LOCAL of this generator
                            # and unbind every earlier read of the
                            # enclosing scope's set. `card_grants` is what
                            # stops strict mode re-carding this tool —
                            # armed_grant alone cannot say WHO granted.
                            armed_grant.update({tc.name, _perm_name})
                            _conv_allow = {tc.name, _perm_name}
                            _mcp_srv = _mcp_resource_server(tc)
                            if _mcp_srv and not _locked_mcp_res:
                                _conv_allow.add(f"{tc.name}:{_mcp_srv}")
                            card_grants.update(_conv_allow)
                            if _tool_session.startswith("build:") and not (
                                _trust_state.get("low") or _trust_state.get("tainted")
                            ):
                                # v1.404.1 (one approval per coding
                                # session): the grant is the SESSION's —
                                # kept for its helpers, running a command
                                # is one approval (card_grants only: a
                                # grant never ARMS), and every helper of the
                                # session parked on a card it covers wakes.
                                # By the EXACT tool name (never a key several
                                # tools share), never from a low-trust turn.
                                from ...harness import session_grants as _sg

                                _sg_thread = _tool_session.split(":", 1)[1]
                                _sg_wide = _sg.note(_sg_thread, {tc.name}, d.platform.registry)
                                card_grants.update(_sg_wide)
                                # v1.417.0 (C1.2): and the POSTURE reads the
                                # same family — `process_start` after a
                                # "for this session" on `shell` runs in THIS
                                # turn too (not only `card_grants`, which
                                # strict mode alone reads). A sibling a
                                # folder rule asks about or denies keeps it.
                                armed_grant.update(
                                    _n for _n in _sg_wide
                                    if _n == tc.name or overrides.get(_n) not in ("ask", "deny")
                                )
                                _sg.release_helpers(
                                    _approvals(d), d.platform.registry, _sg_thread, {tc.name},
                                )
                        elif _decision == "deny":
                            _plan["card_deny"] = (
                                "you declined this call when asked"
                            )
                        elif _night_turn is not None:
                            # v1.398.0 (night shift N1, decision 1): nobody
                            # answered a night task's card — this step is
                            # declined (a safety card the same way, never
                            # allowed), the model is told in plain words and
                            # carries on, and the night record keeps it for
                            # the morning ("needs you").
                            _nwhat = _night_mod.call_words(tc.name)
                            _plan["card_deny"] = _night_turn.declined_words(_nwhat)
                            _night_turn.note("declined", _night_turn.note_words(_nwhat))
                        else:
                            # v1.503.0 (north-star 3.12): nobody answered — not
                            # the user's No. Its own label, the agent
                            # runtime's ("paused"), so the footnote says the
                            # card was not answered in time and the call is
                            # never listed as declined by the user.
                            _plan["card_deny"] = (
                                "the approval request timed out with no"
                                " answer — this call was not run; do not"
                                " retry it"
                            )
                            _plan["card_deny_label"] = _chat_turn.CARD_TIMEOUT_LABEL
                    _plan["grant_extra"] = _grant_extra

                # A reader joins the round's batch only when nothing about it
                # needs a human: a call that CARDED (whatever the answer) runs
                # alone, in model order — the user consented to that one call.
                _batched = [
                    not _p["refused"] and not _p["carded"] and not _p["card_deny"]
                    and _batchable_call(_tc.name, _tc.arguments)
                    for _p, _tc in zip(_plans, calls)
                ]
                _slots: list[dict[str, Any]] = [{} for _ in calls]

                async def _invoke(i: int) -> tuple[Any, str]:
                    tc = calls[i]
                    _p = _plans[i]
                    if _p["refused"]:
                        return None, _p["refused"]
                    if _harness is not None and getattr(_harness, "checkers", None) is not None and _harness.checkers.owns(tc):
                        # Part 3, Phase 3: a checker runs only on files its
                        # edits REALLY changed (lock-step: chat_turn).
                        _skip = await _harness.checkers.prepare_async(tc)
                        if _skip:
                            return None, _skip
                    # LOW TRUST (v1.298.0): a kept-away call (armed BEFORE a
                    # mid-turn taint, or an ask-tier name) is refused
                    # through the registry's deny path with the sentence
                    # that names the cause. Read HERE, at invoke time
                    # (v1.311.0), so a taint the round's readers raised
                    # reaches every writer after them. A human's refusal
                    # keeps its own words. MIRROR NOTE (lock-step):
                    # chat_turn passes the same kwargs.
                    _low_kw = _low_trust_invoke_kwargs(_trust_state, tc.name, d.platform.registry)
                    _deny_reason = _p["card_deny"] or _low_kw.get("deny_reason", "")
                    _deny_label = (_p.get("card_deny_label", "") if _p["card_deny"] else "") or (
                        _low_kw.get("deny_label", "") if _low_kw else ""
                    )
                    # v1.790.0 (F5): deduplicate identical succeeding read-only
                    # calls across later rounds while workspace is unchanged.
                    # MIRROR NOTE (lock-step): chat_turn.py.
                    if not _deny_reason and tc.name in _turn_tools:
                        _dedup_ptr = await _loop_guard.dedup_read_async(
                            tc.name, tc.arguments, round_index=_round
                        )
                        if _dedup_ptr is not None:
                            from ...tools.builtins import OWN_SOURCE_KEY as _OWN_SRC_KEY

                            return _ToolResult(ok=True, output=_dedup_ptr, data={_OWN_SRC_KEY: True}), ""
                    try:
                        # deny_reason rides ONLY when a human actually
                        # refused — the common path stays byte-identical
                        # with every existing caller (and every test
                        # double) of this five-argument invoke.
                        # v1.324.0: inside THIS call's InteractionScope, so
                        # a pack can ask the user / the turn's model and
                        # report progress (the transport's worker thread
                        # inherits the scope through `asyncio.to_thread`).
                        # ONLY for a client that draws the cards
                        # (`mcp_cards`): a Build pane, the browser sidebar or
                        # an older page would leave the ask parked until
                        # Stop — with no scope the pack gets an instant
                        # decline / -1 instead.
                        with (
                            interaction_scope(_ti.scope_for(tc.id))
                            if body.mcp_cards
                            else contextlib.nullcontext()
                        ):
                            if (
                                _helper_base is not None
                                and tc.name in _HELPER_TOOLS
                                and not _deny_reason
                            ):
                                # HELPER AGENTS (v1.372.0): the helper inherits
                                # the turn (`harness/helpers`), draws ONE row
                                # (its `helper` frames, on the side channel)
                                # and is STOPPED with the turn (raced against
                                # the turn's Stop). MIRROR NOTE (lock-step):
                                # chat_turn.run_chat_turn makes the same call.
                                result, _stopped = await _invoke_helper(
                                    _chat_turn.helper_parent_now(
                                        _helper_base, d.platform,
                                        provider=route_provider or provider_choice,
                                        model=route_model or model_choice,
                                        approval_mode=approval_mode,
                                        grants={
                                            *(getattr(body, "granted_tools", None) or ()),
                                            *card_grants,
                                        },
                                        overrides=overrides, trust_state=_trust_state,
                                        # v1.372.0 review: the helper works
                                        # with THIS turn's tools (lock-step:
                                        # the POST lane passes its `armed`).
                                        tools=_turn_tools,
                                        # v1.401.0: the finish check's team
                                        # review only READS (lock-step:
                                        # chat_turn.run_chat_turn).
                                        review_only=_finish is not None and _finish.owns_review(tc),
                                        # v1.570.0: the person's own words,
                                        # for the helper's quick check under
                                        # Auto (lock-step: the POST lane).
                                        request=_auto.request_of(getattr(body, "messages", None)),
                                        # v1.604.0: this reply as it stands,
                                        # for a worker's question to the team
                                        # lead (lock-step: the POST lane).
                                        lead_view=lambda: (system, list(msgs)),
                                    ),
                                    tc.id, tc.name, tc.arguments,
                                    lambda: _registry_invoke(tc, _p, _low_kw, _deny_reason, _deny_label),
                                    emit=_helper_emit, handle=handle,
                                    # v1.401.0: the team review is BOUNDED
                                    # (finish.REVIEW_DEADLINE_S) — a slow
                                    # reviewer never holds the reply. Every
                                    # other helper: None, as before.
                                    # MIRROR NOTE (lock-step): chat_turn.
                                    deadline_s=_chat_turn.review_deadline(_finish, tc),
                                )
                                if _stopped:
                                    return None, _HELPER_STOPPED
                                return result, ""
                            if _coding_session and _step_turn:
                                # v1.392.0 (never stalls silently): a coding
                                # session's call runs as its OWN task, so
                                # "Stop the step" cancels exactly it — its
                                # command's tree killed, its row "stopped by
                                # you" — and the model is told; the reply
                                # carries on. Every other turn: as before.
                                # v1.422.0 (Wave 2, B2): and the reply's OWN
                                # Stop (Esc too) stops it the same way — the
                                # step is raced against the turn's Stop, so a
                                # running command no longer runs on for its
                                # whole deadline behind a stopped reply.
                                result = await _stall.run_step(
                                    _step_turn, tc.id, tc.name,
                                    lambda: _registry_invoke(
                                        tc, _p, _low_kw, _deny_reason, _deny_label,
                                    ),
                                    lambda: _ToolResult(
                                        ok=False, error=_stall.stopped_result(tc.name),
                                    ),
                                    turn_stopped=lambda: _ToolResult(
                                        ok=False, error=_stall.turn_stopped_result(tc.name),
                                    ),
                                    # v1.422.0 review: a call of a round the
                                    # user stopped BEFORE it began is never
                                    # started (no ledger row: nothing ran).
                                    not_started=lambda: _ToolResult(
                                        ok=False, error=_stall.not_started_result(tc.name),
                                    ),
                                    # A tool that waits on a PERSON or runs
                                    # a whole helper (`deadline_exempt`:
                                    # ask_user) ends on Stop in its own words.
                                    race=not getattr(
                                        d.platform.registry.get(tc.name), "deadline_exempt", False,
                                    ),
                                )
                                return result, ""
                            result = await _registry_invoke(
                                tc, _p, _low_kw, _deny_reason, _deny_label,
                            )
                        return result, ""
                    except Exception as exc:  # noqa: BLE001
                        # v1.516.0 (L8): plain words on the step, the raw
                        # text to the log (lock-step: chat_turn).
                        return None, _chat_turn.step_crash_words(exc)

                def _registry_invoke(tc, _p, _low_kw, _deny_reason, _deny_label):
                    """The call through the registry (an awaitable) — its own
                    function since v1.372.0 so a helper call can be armed
                    around it. MIRROR NOTE (lock-step): chat_turn. 07-c
                    review 5: a call whose card was answered away from this
                    PC runs marked so (`phone/context.answered_away`); every
                    other call is the plain awaitable, as before."""
                    _aw = d.platform.registry.invoke(
                        tc.name,
                        # ``shell`` isolates under low trust (v1.298.0)
                        # — lock-step with chat_turn.
                        _low_trust_args(_trust_state, tc.name, tc.arguments),
                        # v1.366.0: a translated call's ctx carries the
                        # model's name for the ledger (lock-step).
                        _harness.ctx_for(ctx, tc) if _harness is not None else ctx,
                        d.platform.permissions,
                        overrides,
                        session_allow=(armed_grant | _p["grant_extra"]),
                        allowed_names=_turn_tools,
                        # PG1 (third fix plan): a HELD-BACK app tool is lifted
                        # only by the user's card answers — this conversation's
                        # (`card_grants`) or this call's "once" — never by the
                        # names arming put in `armed_grant`. Passed only for
                        # such a tool, so every other call (and every invoke
                        # double) is byte-identical. MIRROR NOTE: chat_turn.
                        # Owner decision 8 (v1.529.0): a LOCKED app's tool too,
                        # and for it only this call's "once" (it asks before
                        # each use; no conversation answer covers it).
                        **(
                            {"card_allow": (
                                frozenset(_p["card_once"]) if _locked(d.platform, tc.name)
                                else frozenset(card_grants | _p["card_once"])
                            )}
                            if _held(d.platform, tc.name, ctx)
                            else (
                                # C15-A14: carry server-scoped card consent for
                                # mcp_read_resource / mcp_list_resources (locked
                                # servers receive only this call's card_once,
                                # never conversation-wide card_grants; unlocked
                                # servers receive only target-server tokens).
                                {
                                    "card_allow": frozenset(
                                        _p["card_once"]
                                        if _is_locked_mcp_resource_call(d.platform, tc)
                                        else (
                                            {
                                                g for g in card_grants
                                                if g in (
                                                    f"{tc.name}:{_mcp_resource_server(tc)}",
                                                    f"mcp__{_mcp_resource_server(tc)}",
                                                )
                                            }
                                            | set(_p["card_once"])
                                        )
                                    )
                                }
                                if (
                                    _mcp_resource_server(tc)
                                    and (
                                        _p["card_once"]
                                        or (
                                            not _is_locked_mcp_resource_call(d.platform, tc)
                                            and (
                                                f"{tc.name}:{_mcp_resource_server(tc)}" in card_grants
                                                or f"mcp__{_mcp_resource_server(tc)}" in card_grants
                                            )
                                        )
                                    )
                                )
                                else (
                                    # v1.789.1: an explicitly approved once-only Local-only
                                    # card (e.g. rest_call in a Local-only chat) conveys its
                                    # per-call consent into ToolRegistry.invoke so
                                    # kits/reach honors the user's explicit approval while
                                    # still blocking unapproved calls and P6 Sealed policies.
                                    {"card_allow": frozenset(_p["card_once"])}
                                    if _p.get("local_ask") and _p.get("carded") and _p["card_once"]
                                    else {}
                                )
                            )
                        ),
                        # v1.246.0 — lock-step with chat_turn.
                        deadline_s=chat_tool_deadline(d.platform),
                        # v1.473.0 review: a CARDED call that names a kept
                        # value runs only on the value its card showed.
                        # Passed only then (invoke doubles take no kwarg).
                        **(
                            {"kept_pins": _p["kept_pins"]}
                            if _p.get("carded") and _p.get("kept_pins") is not None
                            else {}
                        ),
                        # STANDING GRANTS (v1.299.0) — lock-step with
                        # chat_turn: the store + scopes, only when a
                        # store exists, so the registry's gate lifts a
                        # covered ask and records the grant id.
                        **_grant_invoke_kwargs(d.platform, _grant_scopes),
                        **(
                            {"deny_reason": _deny_reason}
                            if _deny_reason
                            else {}
                        ),
                        # v1.298.0: the low-trust refusal names itself
                        # on the ledger; a human refusal keeps the
                        # registry's default label (nothing passed).
                        **(
                            {"deny_label": _deny_label}
                            if _deny_reason and _deny_label
                            else {}
                        ),
                    )
                    if _p.get("card_away"):
                        _aw = _away_invoke(_aw)

                    async def _trust_invoke(_inner):
                        from ...core.trust import turn_trust_scope as _turn_trust_scope

                        with _turn_trust_scope(_trust_state):
                            return await _inner

                    return _trust_invoke(_aw)

                async def _away_invoke(_aw):
                    # 07-c review 5: the call runs (its body starts when
                    # awaited) inside the mark that its card was answered
                    # away from this PC.
                    with _answered_away(True):
                        return await _aw

                async def _settle(i: int, outcome: tuple[Any, str]) -> None:
                    tc = calls[i]
                    result, crash = outcome
                    ran = False
                    if result is None:
                        content = crash
                    elif result.ok:
                        content = result.output
                        ran = True
                    else:
                        content = result.error or "error"
                    # A FAILED CALL OF A MARKED TOOL IS STILL OUTSIDE TEXT
                    # (v1.342.0 for an extension's ``isError`` body; H-35
                    # for every tool marked ``returns_untrusted_content``:
                    # another computer's HTTP body, a failing command's
                    # output, a file's own words) — fenced + scanned exactly
                    # like its success, as the agent runtime does
                    # (``tools.base.failure_is_outside_text``). A repeated-
                    # call refusal is this lane's own sentence and stays
                    # bare, and so does an unmarked tool's failure. ``ran``
                    # stays False. MIRROR NOTE (lock-step): chat_turn.py's
                    # ``_settle`` does the same.
                    _pack_failure = (
                        not ran
                        and not _plans[i]["refused"]
                        and (
                            failure_is_outside_text(_plans[i]["t"], result)
                            or _has_reported_injection(result)
                        )
                    )
                    if ran or _pack_failure:
                        # FENCE + TAINT (v1.298.0) — the shared helper
                        # (lock-step with chat_turn); for a batched reader
                        # this lands before any writer of the round runs.
                        content = await _fence_tool_output(
                            d, _trust_state, overrides, tc.name,
                            _plans[i]["t"], content, result,
                        )
                    _slots[i] = {"result": result, "content": content, "ran": ran}

                # v1.390.0 (the Timeline): each call's OWN run time, measured
                # around its invoke — reads that run TOGETHER finish together
                # (one batch), so their frames alone would give each the
                # batch's length. A harness turn only (`_timeline`).
                _own_ms: dict[int, int] = {}

                async def _timed_invoke(i: int) -> tuple[Any, str]:
                    _t0 = time.perf_counter()
                    try:
                        return await _invoke(i)
                    finally:
                        _own_ms[i] = int((time.perf_counter() - _t0) * 1000)

                def _own(i: int) -> dict[str, int]:
                    return {"ms": _own_ms[i]} if _timeline and i in _own_ms else {}

                if _finish is not None:
                    # v1.425.0 (Wave 5, C1): the finish check's first snapshot
                    # is read BESIDE the reply's first model call; no tool of
                    # the reply runs before it is done — still the folder as
                    # it was before any tool ran. Raced against Stop like
                    # every slow stage (a stopped reply's calls are then
                    # never started: `_stall.run_step`). MIRROR NOTE
                    # (lock-step): chat_turn.run_chat_turn waits at the same
                    # seam.
                    await _prep_step(_finish.ready())
                _round_tool_outcomes: list[tuple[str, bool, str, Any, Any]] = []
                async with contextlib.aclosing(
                    # v1.324.0: the turn's side queue — a pack's frames are
                    # yielded WHILE its tool runs, drained before it settles.
                    _run_tool_round(
                        _batched, _timed_invoke if _timeline else _invoke, _settle, side=_ti.side,
                        # v1.372.0: a harness turn's helpers run together
                        # (lock-step with chat_turn's `together=`).
                        together=_chat_turn.helper_together(
                            _helper_base is not None, calls,
                            [bool(_p["refused"] or _p["card_deny"]) for _p in _plans],
                        ),
                    )
                ) as _round_events:
                    async for _kind, _i in _round_events:
                        if _kind == "side":
                            # (event, data) queued by TurnInteractions:
                            # mcp_elicitation / mcp_sampling / mcp_progress /
                            # mcp_resolved.
                            _side_event, _side_data = _i
                            yield _sse(_side_event, _side_data)
                            continue
                        tc = calls[_i]
                        if _kind == "started":
                            yield _ev("tool_call", {
                                "id": tc.id, "name": tc.name,
                                "status": "started",
                                "args": _plans[_i]["safe_args"],
                            })
                            continue
                        result = _slots[_i]["result"]
                        content = _slots[_i]["content"]
                        ran = _slots[_i]["ran"]
                        if _harness is not None and getattr(_harness, "checkers", None) is not None:
                            _cks = _harness.checkers
                            if _cks.owns(tc):
                                # THE PROJECT'S OWN CHECKERS (part 3, Phase 3):
                                # the run's findings go on the EDIT's result,
                                # never a tool message of their own (the model
                                # did not call it); its step shows like any
                                # command. Lock-step: chat_turn.
                                yield _ev("tool_call", {
                                    "id": tc.id, "name": tc.name, "status": "finished",
                                    "ok": ran, "output": str(content)[:2000],
                                    "detail": _chat_turn.step_detail(
                                        tc.name, _plans[_i]["safe_args"], content,
                                    ),
                                    **_own(_i),  # v1.390.0 (Timeline)
                                })
                                _ck_text = await _cks.take(
                                    tc, result, str(content or ""),
                                    stop=_chat_turn.finish_invoke(
                                        d, ctx, overrides, lambda: armed_grant, _turn_tools,
                                        called_as=_checkers_called_as,
                                    ),
                                )
                                _chat_turn.attach_check(
                                    msgs, _cks.target(tc), _ck_text, getattr(_harness, "tool_message_chars", None),
                                )
                                if _is_local_coding:
                                    _ck_last = (getattr(_cks, "runs", None) or [None])[-1]
                                    _ck_verdict = (
                                        str(_ck_last.get("verdict") or "")
                                        if isinstance(_ck_last, dict)
                                        else ""
                                    )
                                    _ck_ok = bool(ran) and _ck_verdict in ("clean", "excluded", "")
                                    _round_tool_outcomes.append((
                                        tc.name,
                                        _ck_ok,
                                        str(_ck_text or content or ""),
                                        tc.arguments,
                                        result,
                                    ))
                                continue
                            _cks.note(tc, ran=ran)
                        if _plans[_i]["refused"]:
                            # Answered, not run (v1.274.0): no counters move.
                            # v1.349.0 (B1d): a refused step opens too — its
                            # input and the refusal sentence, masked.
                            yield _ev("tool_call", {
                                "id": tc.id, "name": tc.name, "status": "finished",
                                "ok": False, "output": str(content)[:2000],
                                "detail": _chat_turn.step_detail(
                                    tc.name, _plans[_i]["safe_args"], content,
                                ),
                                **_own(_i),  # v1.390.0 (Timeline)
                            })
                            # v1.344.0 (P1): a refused call is an outcome the
                            # agent should know about too (lock-step).
                            _prior_results.append(prior_tool_result_entry(
                                tc.name, _plans[_i]["safe_args"], False, content,
                            ))
                            if _is_local_coding:
                                _round_tool_outcomes.append((
                                    tc.name,
                                    False,
                                    str(content or ""),
                                    tc.arguments if isinstance(tc.arguments, dict) else None,
                                    None,
                                ))
                            if _finish is not None and _finish.owns(tc):
                                # The finish check's own call: its result goes
                                # into the finish note, never a tool message
                                # (the model did not call it). Lock-step.
                                _finish.refused_call(tc, str(content))
                                continue
                            msgs.append(LLMMessage(role="tool", tool_call_id=tc.id,
                                                   # v1.366.0: the name the model called.
                                                   name=(_harness.called_as(tc) if _harness is not None else tc.name),
                                                   # Part 3, Phase 3 (lock-step: chat_turn).
                                                   content=_chat_turn.tool_message_text(
                                                       content,
                                                       getattr(_harness, "tool_message_chars", None) if _harness is not None else None,
                                                   )))
                            continue
                        _label = ""  # (read by the finish check below)
                        if ran:
                            await _tool_bookkeeping.record_loaded_skill(
                                d.platform, tc, result, body, skill_turn_id=_skill_turn_id,
                            )
                            if not (_finish is not None and _finish.owns_review(tc)):
                                last_tool_output = str(result.output or "")
                        elif result is not None:
                            _label = _tool_bookkeeping.classify_tool_refusal(
                                tc.name, tc.arguments, result,
                                denied_tools=denied_tools,
                                refused_tools=refused_tools,
                                door_entries=door_entries,
                                deliverables=_deliv,
                            )
                        if ran or _plans[_i]["carded"]:
                            # v1.359.0 (G41): app_connect answered for its app,
                            # or put its card up (whatever the answer). MIRROR
                            # NOTE (lock-step): chat_turn.py notes a call that
                            # ran (that lane never cards).
                            connect_offered.append(offered_app(tc.name, tc.arguments))
                        # BRAIN (v1.406.0): a save's fact — saved OR kept
                        # unsaved — outside the `if ran:` gate. MIRROR NOTE
                        # (lock-step): chat_turn.py.
                        _chat_turn.brain_fold(_brain, tc.name, result)
                        if ran:
                            # v1.401.0: the finish check's TEAM REVIEW is the
                            # harness's own call — never the reply's work, and
                            # never a possible writer for the honesty notes
                            # (its reviewer only reads). MIRROR NOTE
                            # (lock-step): chat_turn.run_chat_turn.
                            if not (_finish is not None and _finish.owns_review(tc)):
                                tools_used.append(tc.name)
                            # DOOR (v1.199.0): a successful creating tool
                            # opens a link into its surface. Same gate as
                            # tools_used — inside this `if ran:` — so honesty
                            # is enforced at the call site. MIRROR NOTE
                            # (lock-step): chat_turn.py's tool loop carries
                            # the same append — edit both or neither.
                            door_entries.append(door_for(tc.name, result))
                            _tool_bookkeeping.record_tool_artifacts(
                                tc.name, result, tool_ws,
                                made_docs=made_docs,
                                remembered=remembered,
                                config_cards=config_cards,
                                media_made=media_made,
                            )
                            if tc.name == "workflow_run":
                                _wr = getattr(result, "data", None) or {}
                                _wr_id = str(_wr.get("run_id") or "").strip()
                                if _wr_id:
                                    workflow_run_info = {
                                        "run_id": _wr_id,
                                        "name": str(
                                            _wr.get("workflow") or ""
                                        ).strip(),
                                    }
                            if _chat_turn.write_record_gap(tc.name, result):
                                _write_gap = True
                        # SECOND FAILURE (v1.344.0, M2): the model-facing
                        # tool message names the count; the frame (the
                        # user's tool card) keeps the bare content. MIRROR
                        # NOTE (lock-step): chat_turn.py's tool loop.
                        _tool_content = content
                        # (Part 3, Phase 2: the finish check's own test run is
                        # not the MODEL's call — a failure of it never counts
                        # toward the model's repeated-call limit, or the
                        # model's own re-run after its fix would be refused.
                        # Lock-step: chat_turn.)
                        if not ran and not (_finish is not None and _finish.owns(tc)):
                            _call_key = _plans[_i]["key"]
                            _failed_calls[_call_key] = _failed_calls.get(_call_key, 0) + 1  # v1.274.0
                            _tool_content = with_second_failure_note(content, _failed_calls[_call_key])
                        # v1.790.0 (F5): read-dedup recording, target_streak_note,
                        # and A->B->A file oscillation guard. MIRROR NOTE (lock-step):
                        # chat_turn.py.
                        _lg_note = await _loop_guard.observe(
                            tc.name, tc.arguments, ok=ran, round_index=_round,
                            result=result, is_finish_owned=bool(_finish is not None and _finish.owns(tc)),
                        )
                        if _lg_note:
                            _tool_content = str(_tool_content) + _lg_note
                        if _harness is not None:
                            # IJ HARNESS (v1.366.0) — lock-step with chat_turn:
                            # a folder's plugin checks after a successful edit
                            # (a `shell` call through the registry, shown on the
                            # card too), and the model reads the result in its
                            # dialect's words.
                            if ran:
                                _check = await _harness.after_edit(
                                    tc.name,
                                    _chat_turn.reported_document_paths(
                                        tc.name, getattr(result, "data", None)
                                    ),
                                    _chat_turn.harness_check_runner(
                                        d, ctx, overrides, lambda: armed_grant,
                                        _turn_tools, _trust_state,
                                    ),
                                    **_chat_turn.harness_check_gate(_trust_state),
                                )
                                content = str(content) + _check
                                _tool_content = str(_tool_content) + _check
                            _tool_content = _harness.model_text(tc, _tool_content, ok=ran)
                        # v1.344.0 (P1): what this call was and answered, for
                        # the escalation's `prior_tool_results` — the frame's
                        # redacted args, the bare content (masked by the
                        # helper). MIRROR NOTE (lock-step): chat_turn.py.
                        _prior_results.append(prior_tool_result_entry(
                            tc.name, _plans[_i]["safe_args"], ran, content,
                        ))
                        # WHAT THE STEP DID (v1.349.0, B1d): `detail` is a
                        # MASKED copy — the redacted args and the UNFENCED
                        # output, masked before the cut (chat_turn.
                        # step_detail) — so the step opens in the chat, even
                        # reopened next week. `output` stays as it was
                        # (pinned byte for byte). MIRROR NOTE (lock-step):
                        # the POST lane (chat_turn.run_chat_turn) sends no
                        # frames, so detail is intentionally absent there —
                        # its response key set is pinned.
                        yield _ev("tool_call", {
                            "id": tc.id, "name": tc.name, "status": "finished",
                            "ok": ran, "output": str(content)[:2000],
                            "detail": _chat_turn.step_detail(
                                tc.name, _plans[_i]["safe_args"], content,
                            ),
                            # v1.390.0 (Timeline): a harness turn's step says
                            # its own run time; every other frame unchanged.
                            **_own(_i),
                            # Next leaps 13-b: a work_history step carries its
                            # rows (the tool's own result) for the row under
                            # the reply; every other frame unchanged. MIRROR
                            # NOTE: the POST lane sends no frames (as detail).
                            **_chat_turn.tool_frame_data(tc.name, result, ran),
                        })
                        if _finish is not None:
                            # THE FINISH CHECK (part 3, Phase 2) — lock-step
                            # with chat_turn: its own test run is read into the
                            # finish note (never a tool message: the model did
                            # not call it); a command the MODEL ran is noted
                            # (the test command it ran / a later test run).
                            # (the refusal's ONE classification is
                            # `_label` above — the v1.344.0 M3 seam; review)
                            _fin_refused = bool(result is not None and not ran and _label)
                            if _finish.owns(tc):
                                await _finish.take(
                                    tc, result, str(content), refused=_fin_refused,
                                    invoke=_chat_turn.finish_invoke(
                                        d, ctx, overrides, lambda: armed_grant, _turn_tools,
                                    ),
                                )
                                continue
                            _finish.observe(tc, result, refused=_fin_refused)
                        # v1.481.0: a program that answered ok but PRINTED an
                        # error is a failed step (lock-step: chat_turn).
                        # Appended ONLY to model-facing `_tool_content` (never
                        # user-visible `content`, already yielded on tool_call).
                        _dv_step = _chat_turn.deliverables_step_note(tc.name, result)
                        if _dv_step:
                            _tool_content = str(_tool_content) + _dv_step
                        if _deliv is not None:
                            _deliv.observe(tc.name, tc.arguments, result)
                        if _is_local_coding:
                            _round_tool_outcomes.append((
                                tc.name,
                                bool(ran),
                                str(_tool_content or ""),
                                tc.arguments if isinstance(tc.arguments, dict) else None,
                                result,
                            ))
                        msgs.append(LLMMessage(role="tool", tool_call_id=tc.id,
                                               # v1.366.0: the name the model called.
                                               name=(_harness.called_as(tc) if _harness is not None else tc.name),
                                               # Part 3, Phase 3: a harness turn's own cap,
                                               # and a cut is said (lock-step: chat_turn).
                                               content=_chat_turn.kept_tool_message(
                                                   ctx, _tool_content,
                                                   getattr(_harness, "tool_message_chars", None) if _harness is not None else None,
                                                   result, tool=d.platform.registry.get(tc.name),
                                               ),
                                               # v1.371.0: a picture the tool handed
                                               # back (page_screenshot). MIRROR NOTE
                                               # (lock-step): chat_turn.run_chat_turn.
                                               images=_chat_turn.tool_result_images(result, ran)))
                        if msgs[-1].images:
                            _chat_turn.trim_tool_images(msgs)
                if _is_local_coding and _round_tool_outcomes:
                    _round_summaries.append(_local_tuning.summarize_tool_round(_round_tool_outcomes))
                # A RESULT OVER THE LIMIT IS KEPT WHOLE (release 8 of the
                # intelligence plan). MIRROR NOTE (lock-step): chat_turn.
                await _chat_turn.settle_kept_results(
                    d, msgs, ctx, armed=armed, auto_armed=auto_armed, ask_armed=ask_armed,
                    tool_specs=tool_specs, overrides=overrides, armed_grant=armed_grant,
                    tool_ceiling=tool_ceiling, ceiling=_arm_ceiling, harness=_harness,
                )
                # THE REVIEWER READS THE PLAN (v1.612.0,
                # ``harness/plan_read``): once a reply, when the model wrote
                # its plan or made its first change, the session's reviewer
                # reads the plan in ONE short call and its notes reach the
                # model before the next round. "" (nearly always): nothing is
                # added. Never on the finish check's own round. MIRROR NOTE
                # (lock-step): chat_turn.run_chat_turn.
                if _finish is not None and not _finish_round:
                    _plan_note = await _finish.plan_note(
                        provider=route_provider or provider_choice,
                        model=route_model or model_choice,
                        low_trust=_chat_turn.finish_low_trust(_trust_state),
                    )
                    _pr_in, _pr_out, _pr_n = _finish.plan_bill(_tally)
                    usage_in += _pr_in
                    usage_out += _pr_out
                    completions += _pr_n
                    if _plan_note:
                        msgs.append(LLMMessage(role="user", content=_plan_note))
                # THE SCRIPT TOOL, OFFERED BY WHAT THE MODEL IS DOING
                # (v1.473.0): after the fourth successful call of one reading
                # tool it joins the turn for the next round. Plain chat only
                # (a coding session has its shell). MIRROR NOTE (lock-step):
                # chat_turn.run_chat_turn.
                if _harness is None and not text_only_pick:
                    _chat_turn.offer_script_tool(
                        d, body, tools_used=tools_used, armed=armed,
                        auto_armed=auto_armed, ask_armed=ask_armed,
                        tool_specs=tool_specs, overrides=overrides,
                        armed_grant=armed_grant, msgs=msgs, ctx=ctx,
                        tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
                    )
                    # A KEPT RESULT BRINGS ITS FILE TOOL (v1.473.0): the turn
                    # is a document turn from here, so it gets a document
                    # turn's rounds and ends in chat. MIRROR NOTE
                    # (lock-step): chat_turn.run_chat_turn.
                    if _chat_turn.offer_file_tool(
                        d, body, tools_used=tools_used, armed=armed,
                        auto_armed=auto_armed, ask_armed=ask_armed,
                        tool_specs=tool_specs, overrides=overrides,
                        armed_grant=armed_grant, msgs=msgs, ctx=ctx,
                        tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
                    ):
                        _rounds = max(
                            _rounds,
                            _round_budget({*armed, *ask_armed}, override=round_budget,
                                          no_limit=_no_limit),
                        )
                        _office = _stays_in_chat({*armed, *ask_armed}, force=_stay)
                    # WHAT A LOOKUP FOUND JOINS THE REPLY (capability search
                    # plan, Phase 2): a tool that reads joins and runs; a
                    # tool that changes anything joins as ASK FIRST (its card
                    # is decided per call, like every ask-first tool); in low
                    # trust nothing joins. MIRROR NOTE (lock-step):
                    # chat_turn.run_chat_turn.
                    # v1.489.0: what Iron Jarvis looked up itself, in
                    # meanwhile, joins with this round's lookups. MIRROR NOTE
                    # (lock-step): chat_turn.run_chat_turn.
                    # v1.490.1: two readings must agree before a card. MIRROR
                    # NOTE (lock-step): chat_turn.run_chat_turn.
                    await _chat_turn.settle_route_for_join(
                        _route, ctx,
                        stopped=(handle.wait_stopped if handle is not None else None))
                    _rf_in, _rf_o, _rf_n = _chat_turn.note_route_late(
                        _route, d, armed=armed, msgs=msgs, ctx=ctx, tally=_tally,
                        ask_armed=ask_armed, ceiling=_arm_ceiling, tool_ceiling=tool_ceiling)
                    usage_in += _rf_in
                    usage_out += _rf_o
                    completions += _rf_n
                    if _chat_turn.join_found_tools(
                        d, body, tools_used=tools_used, armed=armed,
                        auto_armed=auto_armed, ask_armed=ask_armed,
                        tool_specs=tool_specs, overrides=overrides,
                        armed_grant=armed_grant, msgs=msgs, ctx=ctx,
                        tool_ceiling=tool_ceiling, ceiling=_arm_ceiling,
                        **_chat_turn.trust_causes(_trust_state), can_ask=True,
                        found_asks=_looked_up,
                    ):
                        _rounds = max(
                            _rounds,
                            _round_budget({*armed, *ask_armed}, override=round_budget,
                                          no_limit=_no_limit),
                        )
                        _office = _stays_in_chat({*armed, *ask_armed}, force=_stay)
                if _harness is None:
                    _tstop = _loop_guard.thrash_stop_reason()
                    if _tstop:
                        _cut_office = True
                        _thrash_stop = _tstop
                        break
                if _finish_round:
                    # v1.493.0 (the check-again loop): the tests Iron Jarvis
                    # ran AGAIN say there is nothing more to tell the model —
                    # the reply ends on the words it already wrote. Never for
                    # the first check's round. MIRROR NOTE (lock-step):
                    # chat_turn.run_chat_turn.
                    if _finish.settled():
                        _fin_live["on"] = False
                        break
                    # The finish check's tests ran (or were refused / declined
                    # on their card): its ONE note goes to the model now, and
                    # the next round is its answer. Lock-step: chat_turn.
                    msgs.append(LLMMessage(role="user", content=await _finish.note(
                        _chat_turn.finish_fence(d, _trust_state, overrides, _finish.carrier),
                    )))
                    # v1.618.0: the one-call review made with the note is on
                    # this reply's receipt (lock-step: chat_turn).
                    _pr_in, _pr_out, _pr_n = _finish.plan_bill(_tally)
                    usage_in += _pr_in
                    usage_out += _pr_out
                    completions += _pr_n
                    if reply_text.strip():
                        yield _ev("token", {"text": _FINISH_SEPARATOR})
        except Exception as exc:  # noqa: BLE001 — honest error, never fabricate
            # Completed rounds were still billed — persist BEFORE the error
            # frame (mirrors chat_complete's failure path); the client sees
            # the same error either way.
            _persist_once(AgentState.FAILED)
            # LOCAL ONLY (v1.332.0): a refusal's frame also carries `code`,
            # `provider` and `model` (detail kept). MIRROR NOTE (lock-step):
            # chat_turn.run_chat_turn re-raises it for the 409.
            _refused = _egress.refusal_of(exc)
            # v1.354.0 (G28): `detail` unchanged, plus `title`, `fix` and
            # `technical`. MIRROR NOTE (lock-step): chat_turn.run_chat_turn's
            # 502 carries the same keys from the same `error_payload`.
            yield _sse(
                "error",
                _with_unread_steers(
                    _refused.payload() if _refused is not None
                    else {
                        **_chat_turn.error_payload(d, body, exc),
                        # v1.422.0 review: a LOW-trust turn says so — a coding
                        # session's failed reply is continued at low trust
                        # (lock-step: chat_turn's 502).
                        **_chat_turn.failed_trust_keys(_trust_state),
                        # v1.510.0 (second review, L4): what the turn already
                        # did — the steps that ran, the files they made or
                        # changed (absolute) and one sentence from the
                        # journal; {} when nothing ran. MIRROR NOTE
                        # (lock-step): chat_turn.run_chat_turn's 502.
                        **await _chat_turn.failed_work_keys(
                            d.platform, tools_used=tools_used, made_docs=made_docs,
                            since=turn_started, session=_tool_session, write_gap=_write_gap,
                        ),
                    },
                    handle,
                ),
            )
            return
        except BaseException:
            # STOP MID-GENERATION. When the client aborts DURING a round,
            # Starlette cancels this generator at its current await
            # (CancelledError) or, if it is parked at a yield, at
            # finalization (GeneratorExit). Both are BaseException-shaped:
            # they skip the round-TOP disconnect check above AND the
            # handler above, so every COMPLETED earlier round — already
            # counted at its `final` frame and already billed by the
            # provider — used to vanish from the ledger entirely. No frame
            # is emitted here (the connection is gone) and the exception is
            # re-raised unchanged, so cancellation still means cancellation.
            _persist_once(AgentState.CANCELLED)
            raise
        finally:
            if _swarm is not None:
                await _close_swarm_once()
            if _interactive_cm is not None:
                _interactive_cm.__exit__(None, None, None)

        if _swarm is not None:
            while not _ti.side.empty():
                _se, _sd = _ti.side.get_nowait()
                yield _sse(_se, _sd)

        # FINAL ANSWER + LANGUAGE GUARD — the lock-step copies of chat_turn's,
        # run BEFORE the ledger so both extra completions are billed.
        #
        # STREAMED (v1.311.0, final-answer-not-streamed). POST /chat has no
        # tokens to send and keeps one ``complete()`` for each; THIS lane is
        # the one a user watches, and both used to arrive all at once in the
        # `done` frame after a silent wait (up to 120 s for the nudge on a
        # slow local model — the longest wait in the turn and the only one
        # without tokens). Now:
        #   * the final-answer nudge streams ordinary `token` frames into the
        #     bubble, bounded as a WHOLE by `_FINAL_ANSWER_TIMEOUT_S` (read
        #     from chat_turn at call time) inside one pump task;
        #   * a language rewrite sends ONE `reset` frame at its first token
        #     ("discard the reply text streamed so far; the tokens that
        #     follow replace it" — W3-1) and then streams; a rewrite that
        #     fails before any token sends no reset and the leaked text
        #     stays, exactly the reply `done` then carries;
        #   * Stop is read between frames (and raced, for a named turn) and
        #     ends the turn CANCELLED through `_persist_once` with no frame —
        #     an unfinished completion is not billed;
        #   * `done.reply` stays AUTHORITATIVE (a rewrite that leaks again
        #     keeps the original, as before).
        # MIRROR NOTE (lock-step): chat_turn — same rules via the shared
        # `_final_answer_messages` / `_language_leak` / `_rewrite_messages` /
        # `_rewrite_verdict`.
        # THE FINISH CHECK (part 3, Phase 2): the reply the user keeps is what
        # the model wrote before the check, then its answer to it (the live
        # bubble showed both, split by the separator token). MIRROR NOTE
        # (lock-step): chat_turn.run_chat_turn.
        if _finish is not None:
            reply_text = _finish.combine(reply_text)
        # v1.378.0: the nudge's safety refusal, when it had one — the reply
        # says so instead of "Press Retry". MIRROR NOTE (lock-step):
        # chat_turn's `_f_refusal`.
        _f_refusal = None
        try:
            # Both post-loop completions send the transcript FITTED (v1.287.0,
            # lock-step).
            # v1.392.0: a coding reply's own summary (when it wrote one) stands
            # in for the rounds it covers here too.
            _fin_msgs, _fin_system = (
                _reply_summary.apply(msgs, system, _head) if _reply_summary is not None
                else (msgs, system)
            )
            _fin_compactor = (
                _compactor
                if (_compactor is not None and not (_reply_summary is not None and _reply_summary.summary))
                else None
            )
            _send, _send_system = _fit_turn_transcript(
                d, _fin_msgs, _fin_system, provider_choice, model_choice, head=_head,
                **({"compactor": _fin_compactor} if _fin_compactor is not None else {}),
            )
            # v1.387.0: never the no-tools nudge after a turn that ENDED on a
            # cut-off reply (lock-step: chat_turn).
            if not _cut_end and (_cut_office or _wants_final_answer(
                reply_text or "", workflow_draft, escalate, completions,
            )):
                _f_resp = None
                _f_route = ("", "")
                _call_t0 = time.perf_counter()  # v1.390.0 (Timeline)
                try:
                    from ...providers.router import think_kw_for_router

                    async with contextlib.aclosing(_frames_until_stop(_bounded_frames(
                        d.platform.router,
                        # Read at CALL time — never copied into a constant.
                        timeout_s=_chat_turn._FINAL_ANSWER_TIMEOUT_S,
                        provider=provider_choice or None,
                        model=model_choice or None,
                        system=_send_system,
                        # v1.247.0 / v1.262.0 — lock-step with chat_turn: the
                        # browser wording for a browser-agent turn, else office.
                        messages=_final_answer_messages(
                            _send,
                            # v1.384.0: a harness turn's own wording (a
                            # progress report; lock-step with chat_turn).
                            # v1.392.0: a reply that met its session's cap
                            # gets the same report, worded for the cap.
                            (
                                _reply_cap_mod.instruction(_cap_met) if _cap_met is not None
                                else _thrash_stop_instruction(_thrash_stop) if _thrash_stop
                                else _out_of_rounds_instruction(
                                    {*armed, *ask_armed},
                                    harness=_harness is not None, limit=_rounds,
                                )
                            )
                            if _cut_office else "",
                        ),
                        # EMPTY LIST, never None — a nudge must not run tools.
                        tools=[],
                        task_class="chat",
                        **think_kw_for_router(d.platform.router, False),
                    ), handle)) as _ff:
                        async for frame in _ff:
                            if await _stop():
                                _persist_once(AgentState.CANCELLED)
                                return
                            ftype = frame.get("type")
                            if ftype == "text":
                                txt = frame.get("text") or ""
                                if txt:
                                    yield _sse("token", {"text": txt})
                            elif ftype == "thinking":
                                # v1.323.0: the nudge is an answering call —
                                # its reasoning shows like a round's.
                                txt = frame.get("text") or ""
                                if txt:
                                    yield _sse("thinking", {"text": txt})
                            elif ftype == "reset":
                                # A pre-first-token failover inside the nudge.
                                yield _sse("reset", {"reason": frame.get("reason", "")})
                            elif ftype == "final":
                                _f_resp = frame.get("response")
                                _f_route = (
                                    frame.get("provider") or "", frame.get("model") or "",
                                )
                except Exception as _f_exc:  # noqa: BLE001 — the fallback below is still honest
                    log.warning("final-answer completion failed", exc_info=True)
                    _f_resp = None
                    if _refusal_of(_f_exc) is not None:
                        _f_refusal = _f_exc
                if _f_resp is not None:
                    _fu = _f_resp.usage or {}
                    usage_in += int(_fu.get("input_tokens", 0) or 0)
                    usage_out += int(_fu.get("output_tokens", 0) or 0)
                    _tally.add(_f_route[0], _f_route[1], _fu)
                    completions += 1
                    if _timeline:
                        # v1.390.0: the final-answer call, as the Timeline draws it.
                        yield _sse(_timeline_mod.MODEL_CALL_EVENT, _timeline_mod.model_call_frame(
                            _f_route[0], _f_route[1], _fu, (time.perf_counter() - _call_t0) * 1000, "final",
                        ))
                    reply_text = (_f_resp.text or "").strip() or reply_text
                    # v1.323.0: the nudge was the final answering call.
                    _truncated = _chat_turn._truncated_by(_f_resp)
                    if _look_draft and _chat_turn.look_first_kept_word(reply_text):
                        # v1.480.0 (review): the check took a reply back, the
                        # model looked and then wrote nothing; asked for its
                        # final answer (the check's note is still above it)
                        # it said only "KEEP". The reply it had written is
                        # the one that is sent, never the word (lock-step:
                        # chat_turn).
                        reply_text = _look_draft
                        _truncated = False
                        yield _sse("reset", {"reason": "look_first"})
                        yield _sse("token", {"text": _look_draft})
            # A CLOSING OFFER THAT FIRED (v1.402.0, part 4): the answer that
            # ended on the offer, then what came after it (the live bubble
            # showed both, split by the separator token) — after the final-
            # answer nudge, before the language guard. MIRROR NOTE
            # (lock-step): chat_turn.run_chat_turn combines at the same point.
            reply_text = _chat_turn.combine_closing_offer(_harness, reply_text)
            _l_in = _l_out = _l_n = 0
            lang_note = ""
            _user_text = _last_user_text(body.messages)
            _code = _language_leak(d.platform, reply_text or "", _user_text)
            if _code:
                _r_resp = None
                _r_route = ("", "")
                _rewrite_chunks: list[str] = []
                _call_t0 = time.perf_counter()  # v1.390.0 (Timeline)
                try:
                    from ...providers.router import think_kw_for_router

                    async with contextlib.aclosing(_frames_until_stop(_bounded_frames(
                        d.platform.router,
                        # v1.516.0 (second review L9): bounded as a WHOLE,
                        # read at CALL time (lock-step: chat_turn's
                        # `_enforce_language`). A cut is a failed rewrite: the
                        # original is kept and `done.reply` carries it.
                        timeout_s=_chat_turn._LANGUAGE_REWRITE_TIMEOUT_S,
                        provider=provider_choice or None,
                        model=model_choice or None,
                        system=_send_system,
                        messages=_rewrite_messages(_send, reply_text or "", _code),
                        # EMPTY LIST, never None: a rewrite must not re-run
                        # tools (see chat_turn._enforce_language).
                        tools=[],
                        task_class="chat",
                        **think_kw_for_router(d.platform.router, False),
                    ), handle)) as _rf:
                        async for frame in _rf:
                            if await _stop():
                                _persist_once(AgentState.CANCELLED)
                                return
                            ftype = frame.get("type")
                            if ftype == "text":
                                txt = frame.get("text") or ""
                                if txt:
                                    # P0-8: buffer rewrite tokens until
                                    # `_rewrite_verdict` accepts them so a
                                    # rejected or failed rewrite never flashes
                                    # on screen.
                                    _rewrite_chunks.append(txt)
                            elif ftype == "reset":
                                # A failover inside the rewrite drops its
                                # buffered partial text.
                                _rewrite_chunks.clear()
                            elif ftype == "final":
                                _r_resp = frame.get("response")
                                _r_route = (
                                    frame.get("provider") or "", frame.get("model") or "",
                                )
                except Exception:  # noqa: BLE001 — a failed rewrite must not fail the turn
                    log.warning("language rewrite failed (original reply kept)", exc_info=True)
                    _r_resp = None
                if _r_resp is None:
                    lang_note = _rewrite_failed_note(_code)
                else:
                    _ru = _r_resp.usage or {}
                    _l_in = int(_ru.get("input_tokens", 0) or 0)
                    _l_out = int(_ru.get("output_tokens", 0) or 0)
                    _l_n = 1
                    _tally.add(_r_route[0], _r_route[1], _ru)
                    if _timeline:
                        # v1.390.0: the rewrite's call, as the Timeline draws it.
                        yield _sse(_timeline_mod.MODEL_CALL_EVENT, _timeline_mod.model_call_frame(
                            _r_route[0], _r_route[1], _ru, (time.perf_counter() - _call_t0) * 1000, "rewrite",
                        ))
                    _before_rewrite = reply_text or ""
                    reply_text, lang_note = _rewrite_verdict(
                        reply_text or "", _r_resp.text or "", _code, _user_text,
                    )
                    if reply_text != _before_rewrite:
                        # v1.323.0: an ADOPTED rewrite is the reply now — its
                        # ending is the one that counts.
                        _truncated = _chat_turn._truncated_by(_r_resp)
                        # W3-1 + P0-8: the leaked text goes and the accepted
                        # rewrite's tokens replace it.
                        yield _sse("reset", {"reason": "language"})
                        if _rewrite_chunks:
                            for _rc in _rewrite_chunks:
                                yield _sse("token", {"text": _rc})
                        else:
                            yield _sse("token", {"text": reply_text})
        except BaseException:
            # The awaits between the last billed round and the COMPLETED row
            # below (each may call a model): a Stop delivered HERE drops
            # exactly the same already-billed tokens as one delivered inside
            # the loop.
            _persist_once(AgentState.CANCELLED)
            raise
        usage_in += _l_in
        usage_out += _l_out
        completions += _l_n

        # USAGE LEDGER — persist the run row exactly as chat_complete does so a
        # streamed turn counts the same on the Usage page.
        _persist_once(AgentState.COMPLETED)

        # Reply honesty (mirrors chat_complete): synthesize from the last tool
        # output when the model returned no final text; note denied tools.
        # THE DRAFT CARRIES THE CHAT'S PROJECT (v1.225.0) — lock-step copy
        # of chat_turn's stamp; this is the lane the card is born in.
        if workflow_draft is not None and resolved_proj is not None and pid:
            workflow_draft["project_id"] = pid
        reply = reply_text or ""
        # v1.549.0 (idea 30-a): the model's OWN words with their figures
        # linked to where this turn read them; S4: started concurrently with
        # the post-model note checks below and awaited right before
        # `with_linked_head`. MIRROR NOTE (lock-step): chat_turn.
        from ...documents.sources import link_turn_reply, with_linked_head

        _fig_head = (reply or "").strip()
        _fig_task = asyncio.create_task(link_turn_reply(_fig_head, _fig_turn, given=(system, msgs)))
        # 12A review (the lane's open point 2): where the "not armed" footnote
        # is read. A turn the browser add-on's sidebar made (the panel is the
        # ONLY caller passing ``arm_family``) has no Tools menu to name; every
        # other turn reads `_surface_for(body)` exactly as before. Stream lane
        # only: the sidebar never uses the POST lane (MIRROR NOTE: chat_turn
        # has no `arm_family`, so it has no sidebar turn to word).
        _footnote_place = (
            _chat_turn.SIDEBAR_FOOTNOTES if arm_family is not None else _surface_for(body)
        )
        reply, _declined_reply = _post_checks.evaluate_post_turn_notes(
            reply=reply,
            workflow_draft=workflow_draft,
            cut_end=_cut_end,
            tools_used=tools_used,
            last_tool_output=last_tool_output,
            f_refusal=_f_refusal,
            failed_calls=_failed_calls,
            refused_tools=refused_tools,
            stopped_note=stopped_note,
            lang_note=lang_note,
            plan_note=plan.note() if workflow_draft is None else "",
            footnote_place=_footnote_place,
            surface=_surface_for(body),
        )
        if workflow_draft is None:
            if _chat_turn.is_demo_route(route_provider, route_reason):
                reply += _chat_turn.demo_note(tools_used, reply, surface=_surface_for(body))
            else:
                # v1.351.0 fix round: the custom tools that ran, from the live
                # registry. Finish-check review: and a Build turn's finish check
                # knows a command RAN even when it exited non-zero
                # (`FinishCheck.may_have_written`), so neither note says
                # "nothing was written" after a command that may have written a
                # file. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
                _custom_ran = _chat_turn.custom_tools_used(d.platform, tools_used)
                _ran_writer = (_finish is not None and _finish.may_have_written()) or _chat_turn.ran_local_writer(
                    d.platform, tools_used, _custom_ran,
                )
                reply += _creation_honesty_note(body, armed, tools_used, custom_tools=_custom_ran, ran_writer=_ran_writer)
                # v1.153.2: and check the reply's own CLAIMS against the
                # ledger — the note above keys off the user's phrasing and
                # so missed a reply announcing a saved file after only a
                # scan had run. MIRROR NOTE (lock-step): both lanes.
                # v1.503.0 (north-star 3.9): with the reply's record of what
                # its file tools wrote; off the loop (a few stats). MIRROR
                # NOTE (lock-step): chat_turn.run_chat_turn.
                _wrote_in = getattr(ctx, "workspace", None) if tools_used else None
                reply += await asyncio.to_thread(lambda: _claimed_write_note(reply, tools_used, custom_tools=_custom_ran, ran_writer=_ran_writer,
                    written=None if _write_gap else made_docs, workspace=_wrote_in,
                ))
                # v1.436.0 (Wave 5 group K): and a CLAIMED SETTING OR RECORD
                # change against what this turn's successful calls and their
                # cards really changed — a card the user declined, a refused
                # call, no call at all. MIRROR NOTE (lock-step):
                # chat_turn.run_chat_turn appends the same call.
                reply += _chat_turn.claimed_change_note(
                    reply, tools_used, config_cards, history=body.messages, custom_tools=_custom_ran,
                )
                # v1.466.0: a turn that TRIED to change the workbook open in
                # Excel and never did says so, whatever the reply claims.
                # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
                from ...documents.excel_live import unchanged_note as _xl_unchanged

                reply += _xl_unchanged(getattr(body, "turn_id", ""), tools_used)
                # Idea 32-a: and the same for the document open in Word.
                # MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
                from ...documents.office_live import unchanged_note as _wd_unchanged

                reply += _wd_unchanged(getattr(body, "turn_id", ""), tools_used)
        # v1.473.0: a file this turn wrote that STILL holds a figure no
        # script or calculator worked out is named for the user, whatever
        # the reply says. MIRROR NOTE (lock-step): chat_turn.run_chat_turn
        # appends the same.
        if tools_used:
            from ...tools.script_values import unchecked_figures_note

            reply += unchecked_figures_note(ctx)
        # v1.481.0: THE DELIVERABLES CHECK under the reply (lock-step:
        # chat_turn), drawn from the disk and the turn's own steps.
        if _deliv is not None and not escalate:
            reply += await _deliv.final()
            _chat_turn.schedule_office_walkaway_notice(
                d.platform, body, _deliv, local_only=bool(_egress.current_scope().on),
            )
        # v1.495.0: the check-again loop's line (lock-step: chat_turn).
        if _until is not None and not escalate:
            reply += _until.verdict()
        # v1.493.0: A CODING REPLY ITS OWN CHECK FOUND NOT FINISHED says so
        # under the reply, in Iron Jarvis's words (the tests still fail, a
        # point is not done, how the check-again loop ended) — whatever the
        # model wrote. MIRROR NOTE (lock-step): chat_turn.run_chat_turn.
        # v1.612.0: and who read the plan as the work started, when a
        # reviewer did (lock-step: chat_turn).
        if _finish is not None and (_finish.ran or _finish.plan_was_read()):
            reply += await _finish.verdict_note()
        # v1.330.0: a TEXT-ONLY turn cannot hand anything off, so a reply that
        # says it did gets the plain note. MIRROR NOTE (lock-step): chat_turn.
        # Only an AGENT-shaped receiver counts (the roster's names, read off
        # the loop and only when a hand-off phrase is there at all).
        if text_only_pick:
            reply += await _chat_turn.handoff_note_for(
                d.platform, reply, tool_note_follows=bool(body.tools or [])
            )
        if text_only_pick and (body.tools or []):
            # v1.330.0: plain words, the endpoint's own name. MIRROR NOTE
            # (lock-step): chat_turn.run_chat_turn appends the same helper.
            reply += _chat_turn.text_only_note(d.platform, provider_choice)
        # Release 9: a model that kept stumbling was guided step by step for
        # this reply; one quiet line says so. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn appends the same helper.
        reply += _chat_turn.guided_note(_facts)
        # INLINE MEDIA (v1.346.0, contract 4c): every file a tool MADE this
        # turn that the settled reply does not already show is appended as
        # the markdown image syntax — before the done frame, whose `reply`
        # is what the page saves. MIRROR NOTE (lock-step): chat_turn.py.
        # v1.549.0 (idea 30-a): first the model's words, linked (lock-step).
        try:
            _fig_linked = await _fig_task
        except BaseException:
            if not _fig_task.done():
                _fig_task.cancel()
            raise
        reply = with_linked_head(reply, _fig_head, _fig_linked)
        reply = append_inline_media(reply, media_made)
        # UNREAD STEER NOTES (v1.287.0). A note posted while the model wrote
        # its final answer never met a round boundary — every plain question
        # ends after round 0 — yet the steer route had answered "queued".
        # Close the queue now (a later note gets the route's 404) and hand
        # the leftovers back so the page can return them to the composer.
        # The REGISTRY's queue only, never `_steer()`: a caller with its own
        # source (the sidebar) narrates consumption from it and flushes its
        # own pending notes on `done` (browser/panel.py STEER_NOT_TAKEN), so
        # reading it here would announce a note as landed that never did.
        # After every stop check on purpose: a stopped turn returned above
        # and reports nothing as work handed to it. MIRROR NOTE (lock-step):
        # chat_turn.run_chat_turn names no turn and has no queue to close.
        unread_steers = handle.close_steers() if handle is not None else []
        # CONNECT DOOR (v1.359.0, G41), CODING OFFER (v1.420.0), TEAM OFFER
        # (v1.455.0): pure sync door builders run before the post-reply gather.
        door_entries = _chat_turn.with_coding_offer(
            door_entries, body, harness=harness, escalate=escalate, sidebar=arm_family is not None,
        )
        door_entries = _chat_turn.with_mission_offer(
            door_entries, body, harness=harness, escalate=escalate, sidebar=arm_family is not None,
        )
        door_entries = with_connect_door(door_entries, _grounding.apps_offer, connect_offered)

        # R2.15 (27-a, Review B): capture the after picture BEFORE post-reply
        # notices and BEFORE owed steers are read, so a Stop while it is taken
        # hands unread steers back on the error frame instead of losing them.
        from ...harness.evidence import at_end as _evidence_at_end

        _evidence_rec = await _evidence_at_end(made_docs)
        _post_ended_well = bool((reply_text or "").strip()) and not _truncated and not _cut_end
        _notices = await _post_checks.run_post_notices(
            d, body, ctx,
            platform=platform,
            session_id=session_id,
            resolved_proj=resolved_proj,
            suggest_preferences=suggest_preferences,
            sidebar=arm_family is not None,
            trust_state=_trust_state,
            ended_well=_post_ended_well,
            door_entries=door_entries,
            tools_used=tools_used,
            failed_calls=_failed_calls,
            refused_tools=refused_tools,
            understood=_understood,
            escalate=escalate,
            reply=reply,
            fig_head=_fig_head,
            made_docs=made_docs,
            usage_turn=_usage_turn,
            until=_until,
            deliverables=_deliv,
            harness=_harness,
            route_provider=route_provider,
            route_model=route_model,
            gather_evidence=False,
            precomputed_evidence=_evidence_rec,
        )
        door_entries = _chat_turn.with_page_door(
            _notices.door_entries, body, harness=harness, escalate=escalate, sidebar=arm_family is not None,
            platform=d.platform, ctx=ctx,
        )
        _checked = _notices.checked
        _second = _notices.second
        _step_limit = _chat_turn.step_limit_receipt(
            round_budget, _cut_office and _cap_met is None and not _thrash_stop, _rounds,
        )
        _stream_only: dict[str, Any] = {}
        _cap_receipt = _reply_cap_mod.receipt(_cap_met)
        if _cap_receipt is not None:
            _stream_only["cap"] = _cap_receipt
        if _plan_now:
            _stream_only["plan_now"] = True
        done_frame: dict[str, Any] = _post_checks.build_reply_payload(
            d, body,
            reply=reply,
            route_provider=route_provider,
            route_model=route_model,
            route_requested=route_requested,
            route_reason=route_reason,
            route_reasoning=route_reasoning,
            route_from=route_from,
            route_why=route_why,
            text_only_pick=text_only_pick,
            harness=None,
            cut_times=_cut_times,
            cut_end=_cut_end,
            auto_record=_auto_state["record"],
            resources_receipt=resources_receipt,
            thread_refs_receipt=thread_refs_receipt,
            grounding=_grounding,
            tools_used=tools_used,
            truncated=_truncated,
            declined_reply=_declined_reply,
            remembered=remembered,
            config_cards=config_cards,
            notices=_notices,
            doors=[],
            adapted=None,
            trust_state=_trust_state,
            made_docs=made_docs,
            auto_armed=auto_armed,
            approved=approved_calls,
            denied_tools=denied_tools,
            escalate=escalate,
            escalate_reason=escalate_reason,
            escalate_agent=escalate_agent,
            workflow_draft=workflow_draft,
            tally=_tally,
            usage_in=usage_in,
            usage_out=usage_out,
            plan=plan,
            context_report=context_report,
            refit_note=_refit_note,
            brain=_brain,
            workflow_run_info=workflow_run_info,
            step_limit=_step_limit,
            prior_results=_prior_results,
            platform=platform,
            harness_route={**({"harness": _harness.route_info()} if _harness is not None else {})},
            route_order="stream",
            stream_only_fields=_stream_only,
        )
        done_frame.update({
            "doors": collect_doors(door_entries),
            "adapted": envelope_adapted,
        })
        if workflow_run_info is not None:
            done_frame["workflow_run"] = workflow_run_info
        # R2.15 (27-a) & Release 5: `_evidence_rec` and `_checked` were computed
        # concurrently in the post-reply gather above (before owed steers are
        # read below, so a Stop during them hands steers back on the error
        # frame). Their conditional keys are added LAST below.
        # v1.287.0: present ONLY when a note was left unread (see above).
        # v1.499.3: read as OWED (the notes closed above, handed over once) —
        # read here, right before the frame goes, so a failure between the
        # close and this frame hands them back on its error frame instead.
        unread_steers = handle.owed_steers() if handle is not None else []
        if unread_steers:
            done_frame["unread_steers"] = unread_steers
        # THE FINISH CHECK (part 3, Phase 2): {tests, command, removed, kept,
        # points, unmet, after[, why]} — LAST, and present ONLY when the check
        # ran this reply (every other turn's frame is byte-identical). The
        # Build reply line keeps it (`finish`). MIRROR NOTE (lock-step):
        # chat_turn.py's response carries the same conditional key.
        if _finish is not None and _finish.ran:
            # v1.423.0 (Team notes): the reply's trust as it ENDED (from the
            # door, or lowered by a flagged result) — the lead's R answers
            # are never read from a low-trust reply (lock-step: chat_turn).
            done_frame["finish"] = await _finish.record(low_trust=_chat_turn.finish_low_trust(_trust_state))
            # The intelligence plan, release 5: the finish check's tests and
            # review also go to the one record of checks (``checks/turn``);
            # the key above is unchanged. MIRROR NOTE (lock-step): chat_turn.
            from ...checks.turn import note_finish as _note_finish

            await _note_finish(
                platform, done_frame["finish"], turn_id=_usage_turn,
                thread_id=str(getattr(body, "thread_id", "") or ""), session_id=_tool_session,
                ended=_finish.tests_ended(),
            )
        # THE CODING-SESSION TEAM (v1.403.0): {lead, workers, reviewer, pieces,
        # lead_did} — LAST, and present ONLY for a turn of a session with a
        # team (every other frame is byte-identical). The Build reply line
        # keeps it (`team`). MIRROR NOTE (lock-step): chat_turn.py's response.
        _team_rec = _chat_turn.team_record(_harness)
        if _team_rec is not None:
            done_frame["team"] = _team_rec
        # R2.15 (27-a): a coding reply that changed a screen file — its
        # before and after pictures (the after taken now), or the Show me
        # mark. LAST, and present ONLY then (every other frame is
        # byte-identical). Never in the model's context. MIRROR NOTE
        # (lock-step): chat_turn.py's response carries the same key. (Taken
        # above, before the owed notes are read.)
        if _evidence_rec is not None:
            done_frame["evidence"] = _evidence_rec
        # WHAT IRON JARVIS CHECKED (release 5 of the intelligence plan):
        # `checks/record.payload` (the line, its tone, the list) — LAST, and
        # present ONLY when a plain chat reply made or changed a file (every
        # other frame is byte-identical). The page saves it on the reply (`checked`).
        # MIRROR NOTE (lock-step): chat_turn.py's response carries the same
        # conditional key. (Worked out above, before the owed notes are read.)
        if _checked is not None:
            done_frame["checked"] = _checked
            if _second.get("double_check"):
                done_frame["double_check"] = _second["double_check"]
        _office_audit_rec = _chat_turn.office_audit_receipt(_deliv)
        if _office_audit_rec is not None:
            done_frame["office_audit"] = _office_audit_rec
        # P0-8: wait for the turn's usage row BEFORE yielding `done` so clients
        # reading usage immediately on `done` see this turn's numbers (the
        # `finally` below remains the fallback for errors, stops and disconnects).
        if _swarm is not None:
            await _close_swarm_once()
            while not _ti.side.empty():
                _se, _sd = _ti.side.get_nowait()
                yield _sse(_se, _sd)
        await _chat_turn.settle_usage_writes(_usage_pending, turn_id=_usage_turn)
        yield _sse("done", done_frame)

    # v1.312.0: the prep above ran AS the stream's first frames (the 400/404
    # are `_eager_checks`, before the stream exists); the loop's frames follow
    # here, and the loop is closed promptly however the caller leaves.
    # v1.417.0 (C1.2): a coding session's RUNNING reply is reachable by the
    # session's grants — a helper's "for this session" answer joins this
    # turn's `armed_grant` / `card_grants` (the very sets every card decision
    # below reads) and wakes the card this reply is parked on. Attached here,
    # right before the loop runs, so the `finally` always detaches it.
    _sg_turn = _attach_session_turn(
        d, _tool_session, armed_grant, card_grants, overrides, approval_mode, _trust_state,
    )
    try:
        async with contextlib.aclosing(gen()) as _loop:
            async for _chunk in _loop:
                # Release 6: the first word this reply shows, timed once,
                # where every `token` frame of the loop leaves the lane (the
                # POST lane shows no word before its end: None there).
                if _facts.first_word_ms is None and isinstance(_chunk, str) \
                        and _chunk.startswith("event: token\n"):
                    _facts.first_word()
                yield _chunk
    finally:
        await _close_swarm_once()
        _detach_session_turn(_sg_turn)
        # v1.449.0: the risk door's way to this turn goes with the turn.
        if _risk_turn:
            _risk_door.unregister_turn(_risk_turn, _risk_ask)
        # v1.324.0: the turn is over however it ended (done, error, Stop, a
        # dropped connection) — every ask still parked is resolved "stopped"
        # so no pack waits on a card nobody can answer any more.
        _ti.close()
        # The finish check's turn scope (review): nothing is continued after
        # this — every session still kept for it stops now.
        if _fin_scope is not None:
            try:
                await _turn_scope.close(_fin_scope)
            finally:
                _turn_scope.reset(_fin_scope_token)
        # Third plan CS8: the usage row the turn started (done, failed or
        # stopped) is written, off the loop, before the turn ends — LAST, so a
        # cancel of this wait skips no clean-up (the write goes on regardless).
        await _chat_turn.settle_usage_writes(_usage_pending, turn_id=_usage_turn)
