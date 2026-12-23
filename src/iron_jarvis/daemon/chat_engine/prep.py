"""Shared turn-prep helpers for POST (``chat_turn``) and stream (``routes/chat``) lanes.

Accepts lane-owned hooks / callbacks so monkeypatches on either ``daemon.chat_turn``
or ``daemon.routes.chat`` continue to take effect transparently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ...core import auto_approve as _auto
from ...harness import compactor as _compactor_mod
from ...harness import prefix_cache as _prefix_cache
from ...providers import local as _local_mod


@dataclass(slots=True)
class TurnPrepState:
    """Result of shared context-placement & local coding prefix stabilization."""

    system: str
    msgs: list[Any]
    plan: Any
    local_prefix_active: bool
    compactor: Any
    loop_guard: Any
    active_provider: str


@dataclass(slots=True)
class TrustArmingState:
    """Shared conversation-grant intersection and Auto-approve posture state."""

    auto_mode: str
    auto_record: _auto.AutoRecord
    auto_changed: list[str]
    card_grants: set[str]


async def finalize_context_placement(
    d: Any,
    body: Any,
    *,
    prompt: Any,
    stable: Any,
    plan: Any,
    msgs: list[Any],
    images: Any,
    tool_specs: list[dict[str, Any]],
    provider_choice: str,
    model_choice: str,
    ctx_messages: Any,
    harness: Any,
    tool_session: str,
    ctx: Any,
    loop_guard_cls: Any,
) -> TurnPrepState:
    """Run ``_stable.place`` + local-coding KV-prefix stabilization + compactor & loop guard setup."""
    system, placed_msgs, placed_plan = await stable.place(
        d,
        body,
        system=prompt.system,
        tail=prompt.tail,
        plan=plan,
        msgs=msgs,
        images=images,
        tool_specs=tool_specs,
        provider=provider_choice,
        model=model_choice,
        ctx_messages=ctx_messages,
        outside=prompt.outside,
    )
    active_prov = provider_choice or d.platform.config.default_provider
    system, placed_msgs, local_prefix_active = _prefix_cache.stabilize_local_coding_prompt(
        system=system,
        messages=placed_msgs,
        harness=harness,
        provider=active_prov,
        session_key=str(getattr(body, "thread_id", "") or tool_session or ""),
        query_tail=prompt.tail,
    )
    is_local = _local_mod.is_local_provider(active_prov)
    compactor = _compactor_mod.CheckpointCompactor() if (harness is not None and is_local) else None
    loop_guard = loop_guard_cls(
        workspace=getattr(ctx, "workspace", None),
        enable_read_dedup=is_local,
    )
    return TurnPrepState(
        system=system,
        msgs=placed_msgs,
        plan=placed_plan,
        local_prefix_active=local_prefix_active,
        compactor=compactor,
        loop_guard=loop_guard,
        active_provider=active_prov,
    )


def build_trust_and_arming_state(
    d: Any,
    body: Any,
    *,
    eligible_tools: set[str],
    overrides: dict[str, str],
    armed_grant: set[str],
    conversation_grants_fn: Callable[[Any, Any, set[str]], set[str]],
    normalize_approval_mode_fn: Callable[[Any], str],
    raw_approval_mode: Any = None,
) -> TrustArmingState:
    """Compute conversation grants (honoring deny overrides) and AutoRecord state."""
    mode_input = getattr(body, "approval_mode", "") if raw_approval_mode is None else raw_approval_mode
    auto_mode = normalize_approval_mode_fn(mode_input)
    card_grants = {
        g
        for g in conversation_grants_fn(
            d.platform.registry, getattr(body, "granted_tools", None), eligible_tools
        )
        if overrides.get(g) != "deny"
    }
    armed_grant |= card_grants
    return TrustArmingState(
        auto_mode=auto_mode,
        auto_record=_auto.AutoRecord(),
        auto_changed=[],
        card_grants=card_grants,
    )


__all__ = [
    "TrustArmingState",
    "TurnPrepState",
    "build_trust_and_arming_state",
    "finalize_context_placement",
]
