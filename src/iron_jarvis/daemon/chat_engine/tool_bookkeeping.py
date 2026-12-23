"""Shared per-tool-result bookkeeping and terminal usage-row assembly for both chat lanes.

Keeps ``_registry_invoke``, ``await _fence_tool_output(``, ``door_entries.append(door_for(...))``,
``workflow_run`` capture, ``write_record_gap``, and repeated-call breaker counters in the
calling lanes to satisfy AST and lock-step source-pin contracts.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any


async def record_loaded_skill(
    platform: Any,
    tc: Any,
    result: Any,
    body: Any,
    *,
    skill_turn_id: str,
) -> None:
    """Record a ``skill_load`` tool execution off the event loop when a skill name is present."""
    from .. import chat_turn as _ct

    if getattr(tc, "name", "") != "skill_load":
        return
    loaded_skill = str(
        (getattr(result, "data", None) or {}).get("name")
        or (getattr(tc, "arguments", None) or {}).get("name")
        or ""
    ).strip()
    if loaded_skill:
        await asyncio.to_thread(
            _ct.record_chat_skill_use,
            platform,
            loaded_skill,
            body,
            turn_id=skill_turn_id,
        )


def classify_tool_refusal(
    tc_name: str,
    tc_args: Any,
    result: Any,
    *,
    denied_tools: list[str],
    refused_tools: list[tuple[str, str]],
    door_entries: list[Any],
    deliverables: Any,
) -> str:
    """Classify a non-executed tool call as a refusal or fix-door failure; returns refusal label."""
    from .. import chat_turn as _ct

    label = _ct.refusal_label(getattr(result, "error", None) or "")
    if label == "permission denied":
        denied_tools.append(tc_name)
    if label in ("permission denied", _ct.CARD_TIMEOUT_LABEL) and deliverables is not None:
        deliverables.declined = True
    if label:
        refused_tools.append((tc_name, label))
    else:
        door_entries.append(_ct.failure_door_for(tc_name, tc_args, result))
    return label


def record_tool_artifacts(
    tc_name: str,
    result: Any,
    tool_ws: Path,
    *,
    made_docs: list[str],
    remembered: list[Any],
    config_cards: list[Any],
    media_made: list[str],
) -> None:
    """Collect remembered prefs, config cards, inline media, reported docs, and absolute created paths."""
    from .. import chat_turn as _ct

    kept = _ct.remembered_from_result(tc_name, result)
    if kept:
        remembered.append(kept)
    config_cards.extend(_ct.config_cards_from_result(tc_name, result))
    for mk in _ct.media_from_result(tc_name, result):
        if mk not in media_made:
            media_made.append(mk)
    for rel in _ct.reported_document_paths(tc_name, getattr(result, "data", None)):
        try:
            abs_path = str((tool_ws / rel).resolve())
            if abs_path not in made_docs:
                made_docs.append(abs_path)
        except Exception:  # noqa: BLE001
            pass
    for cp in getattr(result, "created_paths", None) or []:
        cp_str = str(cp)
        try:
            if not Path(cp_str).is_absolute():
                continue
        except (OSError, ValueError):
            continue
        if cp_str not in made_docs:
            made_docs.append(cp_str)


def terminal_usage_kwargs(
    *,
    provider: str,
    model: str,
    state: Any,
    completions: int,
    usage_in: int,
    usage_out: int,
    started_at: Any,
    body: Any,
    tool_session: str,
    usage_turn: str,
    usage_pending: Any,
    tally: Any,
    trust_state: Any,
) -> dict[str, Any]:
    """Assemble the canonical keyword dict for ``_persist_chat_usage`` (excluding ``ledger`` and ``tally``)."""
    from .. import chat_turn as _ct

    return {
        "provider": provider,
        "model": model,
        "state": state,
        "completions": completions,
        "usage_in": usage_in,
        "usage_out": usage_out,
        "started_at": started_at,
        "cost_usd": tally.cost_usd,
        "thread_id": getattr(body, "thread_id", ""),
        "tool_session": tool_session,
        "turn_id": usage_turn,
        "pending": usage_pending,
        "cost_source": tally.cost_source,
        "reply_trust": _ct.reply_trust_of(trust_state),
    }


__all__ = [
    "classify_tool_refusal",
    "record_loaded_skill",
    "record_tool_artifacts",
    "terminal_usage_kwargs",
]
