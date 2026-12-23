"""Shared post-loop notices, reply-prefix evaluation, and reply-envelope builder.

Single source of truth for:
* :func:`evaluate_post_turn_notes` — empty-reply / cut-end / refusal-footnote / note prefix assembly
* :func:`run_post_notices` — concurrent 5-way under-reply notice gather + error handling
* :func:`build_reply_payload` — canonical ~40-key response / SSE ``done`` frame assembly
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from ...checks import turn as _checks_turn
from ...harness import evidence as _harness_evidence
from ...learning import preferences as _prefs
from ...providers import egress as _egress

log = logging.getLogger("iron_jarvis.daemon.chat_engine")


def evaluate_post_turn_notes(
    *,
    reply: str,
    workflow_draft: Any,
    cut_end: str,
    tools_used: list[str],
    last_tool_output: str,
    f_refusal: Any,
    failed_calls: dict[Any, Any],
    refused_tools: list[tuple[str, str]],
    stopped_note: str,
    lang_note: str,
    plan_note: str,
    footnote_place: Any,
    surface: Any,
) -> tuple[str, bool]:
    """Assemble the base reply text, cut-end note, refusal footnotes, and system notes.

    Returns ``(reply, declined_reply)``. Honesty checks that are source-pinned
    per lane run immediately after this helper returns when ``workflow_draft is None``.
    """
    from .. import chat_turn as _ct

    declined_reply = False
    if workflow_draft is not None:
        out = reply.strip()
        out += _ct.refusal_footnotes(refused_tools, surface=footnote_place)
        return out, declined_reply
    out = reply
    if cut_end:
        out = f"{out.rstrip()}\n\n{cut_end}" if out.strip() else cut_end
    if not out.strip():
        out = _ct._no_text_reply(  # noqa: SLF001
            tools_used,
            last_tool_output,
            f_refusal,
            surface=surface,
            failed=[k[0] for k in failed_calls],
        )
        declined_reply = f_refusal is not None
    out += _ct.refusal_footnotes(refused_tools, surface=footnote_place)
    if stopped_note:
        out += f"\n\n_Note: {stopped_note}._"
    if lang_note:
        out += f"\n\n_Note: {lang_note}._"
    if plan_note:
        out += f"\n\n_Note: {plan_note}._"
    return out, declined_reply


@dataclass(slots=True)
class PostNoticeBundle:
    """Resolved outputs of the concurrent post-reply notice & check gather."""

    suggestion: Any
    client_question: Any
    review_line: Any
    repeat_line: Any
    work_notice: Any
    door_entries: list[Any]
    evidence_rec: Any
    checked: Any
    second: dict[str, Any]


async def run_post_notices(
    d: Any,
    body: Any,
    ctx: Any,
    *,
    platform: Any,
    session_id: str,
    resolved_proj: Any,
    suggest_preferences: bool,
    sidebar: bool,
    trust_state: Any,
    ended_well: bool,
    door_entries: list[Any],
    tools_used: list[str],
    failed_calls: dict[Any, Any],
    refused_tools: list[tuple[str, str]],
    understood: Any,
    escalate: bool,
    reply: str,
    fig_head: str,
    made_docs: list[str],
    usage_turn: str,
    until: Any,
    deliverables: Any,
    harness: Any,
    route_provider: str,
    route_model: str,
    gather_evidence: bool = True,
    precomputed_evidence: Any = None,
) -> PostNoticeBundle:
    """Run the 5-way under-reply notice chain concurrently with doors, miss-keep, learning, and checks.

    Preserves the strict claim-once ordering among ``(suggestion, review_line)``,
    ``client_question``, ``repeat_line``, and ``work_notice``, re-raises
    ``asyncio.CancelledError``, and degrades any other exception cleanly.
    """
    from .. import chat_turn as _ct

    turn_folder = _ct.turn_work_folder(body, resolved_proj)
    low_trust = _ct.finish_low_trust(trust_state)

    async def _post_notices() -> tuple[Any, Any, Any, Any, Any]:
        async def _sugg_coro() -> Any:
            return (
                await _prefs.suggest_for_turn(platform, body, session_id=session_id)
                if suggest_preferences
                else None
            )

        rev_coro = _ct.review_line_for(
            platform, body, dashboard=suggest_preferences, sidebar=sidebar,
        )
        sugg, rev = await asyncio.gather(_sugg_coro(), rev_coro)
        cq = await _ct.client_question_for(
            platform,
            body,
            folder=turn_folder,
            suggest_preferences=suggest_preferences,
            suggestion=sugg,
        )
        rep = await _ct.repeat_line_for(
            platform,
            body,
            folder=turn_folder,
            dashboard=suggest_preferences,
            sidebar=sidebar,
            low_trust=low_trust,
            ended_well=ended_well,
            taken=(sugg, cq, rev),
        )
        wn = await _ct.work_notice_for(
            platform,
            body,
            folder=turn_folder,
            dashboard=suggest_preferences,
            sidebar=sidebar,
            taken=(sugg, cq, rev, rep),
        )
        return sugg, cq, rev, rep, wn

    second: dict[str, Any] = {}
    coros: list[Any] = [
        _post_notices(),
        _ct.with_client_door(door_entries, platform, dashboard=suggest_preferences),
        _ct.keep_lookup_miss(
            d,
            body,
            ctx,
            tools_used=tools_used,
            trust_state=trust_state,
            escalate=escalate,
            reply=reply,
        ),
        _ct.learn_from_reply(
            d,
            body,
            ctx,
            understood=understood,
            tools_used=tools_used,
            failed=[k[0] for k in failed_calls],
            refused=refused_tools,
            trust_state=trust_state,
            escalate=escalate,
            provider=route_provider,
            model=route_model,
            project=resolved_proj,
        ),
    ]
    if gather_evidence:
        coros.append(_harness_evidence.at_end(made_docs))
    coros.append(
        _checks_turn.checked_for_turn(
            platform,
            turn_id=usage_turn,
            thread_id=str(getattr(body, "thread_id", "") or ""),
            made_docs=made_docs,
            reply=fig_head,
            until=until,
            deliverables=deliverables,
            coding=harness is not None,
            escalate=bool(escalate),
            request=_ct._last_user_text(getattr(body, "messages", None) or []),  # noqa: SLF001
            second=None if str(getattr(body, "pane_id", "") or "").strip() else second,
            answered_by=(route_provider, route_model),
        )
    )
    results = await asyncio.gather(*coros, return_exceptions=True)
    for pr in results:
        if isinstance(pr, asyncio.CancelledError):
            raise pr
    if isinstance(results[0], BaseException):
        log.debug("post-reply notices failed", exc_info=results[0])
        suggestion = client_question = review_line = repeat_line = work_notice = None
    else:
        suggestion, client_question, review_line, repeat_line, work_notice = results[0]
    if isinstance(results[1], BaseException):
        log.debug("the client door failed", exc_info=results[1])
        out_doors = door_entries
    else:
        out_doors = results[1]
    if isinstance(results[2], BaseException):
        log.debug("keep_lookup_miss failed", exc_info=results[2])
    if isinstance(results[3], BaseException):
        log.debug("learn_from_reply failed", exc_info=results[3])
    if gather_evidence:
        evidence_rec = None if isinstance(results[4], BaseException) else results[4]
        checked = None if isinstance(results[5], BaseException) else results[5]
    else:
        evidence_rec = precomputed_evidence
        checked = None if isinstance(results[4], BaseException) else results[4]
    return PostNoticeBundle(
        suggestion=suggestion,
        client_question=client_question,
        review_line=review_line,
        repeat_line=repeat_line,
        work_notice=work_notice,
        door_entries=out_doors,
        evidence_rec=evidence_rec,
        checked=checked,
        second=second,
    )


def build_reply_payload(
    d: Any,
    body: Any,
    *,
    reply: str,
    route_provider: str,
    route_model: str,
    route_requested: str,
    route_reason: str,
    route_reasoning: str,
    route_from: str,
    route_why: str,
    text_only_pick: bool,
    harness: Any,
    cut_times: int,
    cut_end: str,
    auto_record: Any,
    resources_receipt: list[Any],
    thread_refs_receipt: list[Any],
    grounding: Any,
    tools_used: list[str],
    truncated: bool,
    declined_reply: bool,
    remembered: list[Any],
    config_cards: list[Any],
    notices: PostNoticeBundle,
    doors: list[Any],
    adapted: Any,
    trust_state: Any,
    made_docs: list[str],
    auto_armed: list[str],
    approved: list[Any],
    denied_tools: list[str],
    escalate: bool,
    escalate_reason: str,
    escalate_agent: Any,
    workflow_draft: Any,
    tally: Any,
    usage_in: int,
    usage_out: int,
    plan: Any,
    context_report: dict[str, Any],
    refit_note: Any,
    brain: Any,
    workflow_run_info: Any,
    step_limit: Any,
    prior_results: list[Any],
    platform: Any,
    harness_route: dict[str, Any] | None = None,
    route_order: str = "post",
    post_only_fields: dict[str, Any] | None = None,
    stream_only_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single source of truth for the reply / SSE ``done_frame`` dictionary.

    ``finish`` (and ``team`` / ``evidence`` / ``checked`` / ``double_check``) are
    attached by the caller right after so finish-check source pins remain lexical.
    """
    from ...core import auto_approve as _auto
    from .. import chat_turn as _ct

    harness_entry = (
        harness_route
        if harness_route is not None
        else ({"harness": harness.route_info()} if harness is not None else {})
    )
    if route_order == "stream":
        route_head: dict[str, Any] = {
            "requested": route_requested,
            "provider": route_provider,
            "model": route_model,
            "reason": route_reason,
            "from": route_from,
            "why": route_why,
            "reasoning": route_reasoning,
        }
    else:
        route_head = {
            "requested": route_requested,
            "provider": route_provider,
            "model": route_model,
            "reason": route_reason,
            "reasoning": route_reasoning,
            "from": route_from,
            "why": route_why,
        }
    route_obj: dict[str, Any] = {
        **route_head,
        "label": _ct.route_label(d.platform, route_provider),
        "text_only": bool(text_only_pick),
        **_egress.route_flags(
            route_provider, getattr(d.platform, "providers", None), str(route_model or "")
        ),
        **harness_entry,
        **_ct.cut_off_receipt(cut_times, bool(cut_end)),
        **_auto.route_receipt(auto_record),
    }
    payload: dict[str, Any] = {
        "reply": reply,
        "provider": route_provider,
        "model": route_model,
        "route": route_obj,
        **(post_only_fields or {}),
        "resources": resources_receipt,
        "thread_refs": thread_refs_receipt,
        "folder_rules": list(grounding.folder_rules_used),
        "tools_used": tools_used,
        "truncated": bool(truncated),
        **({"refused": True} if declined_reply else {}),
        "remembered": remembered,
        "config_cards": config_cards,
        "suggestion": notices.suggestion,
        "client_question": notices.client_question,
        "review_line": notices.review_line,
        "repeat_line": notices.repeat_line,
        "work_notice": notices.work_notice,
        "used": _ct.memory_used_receipt(grounding, reply, body),
        "used_more": _ct.memory_used_more(grounding),
        "doors": doors,
        "adapted": adapted,
        **_ct._trust_receipt(trust_state),  # noqa: SLF001
        "documents": made_docs,
        "auto_armed": auto_armed,
        "approved": approved,
        "denied_tools": list(denied_tools),
        "escalate": escalate,
        "escalate_reason": escalate_reason,
        "escalate_agent": escalate_agent,
        "workflow_draft": workflow_draft,
        "usage": _ct._usage_frame(tally, usage_in, usage_out),  # noqa: SLF001
        "context": {**plan.as_dict(), **context_report, **grounding.late_receipt()},
        "refit": _ct.refit_receipt(refit_note),
        "brain": getattr(brain, "receipt", None),
    }
    if workflow_run_info is not None:
        payload["workflow_run"] = workflow_run_info
    if step_limit is not None:
        payload["step_limit"] = step_limit
    if stream_only_fields:
        payload.update(stream_only_fields)
    if escalate:
        payload["prior_tool_results"] = _ct.cap_prior_tool_results(prior_results, platform)
    return payload


__all__ = [
    "PostNoticeBundle",
    "build_reply_payload",
    "evaluate_post_turn_notes",
    "run_post_notices",
]
