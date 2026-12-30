"""Shared turn-prep helpers for POST (``chat_turn``) and stream (``routes/chat``) lanes.

Accepts lane-owned hooks / callbacks so monkeypatches on either ``daemon.chat_turn``
or ``daemon.routes.chat`` continue to take effect transparently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ...core import auto_approve as _auto
from ...harness import compactor as _compactor_mod
from ...harness import hydrate as _hydrate_mod
from ...harness import local_tuning as _local_tuning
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
    window_tokens: "int | None" = None
    hydrated_files: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TrustArmingState:
    """Shared conversation-grant intersection and Auto-approve posture state."""

    auto_mode: str
    auto_record: _auto.AutoRecord
    auto_changed: list[str]
    card_grants: set[str]


def _latest_user_message(body: Any, fallback_msgs: list[Any]) -> str:
    """Extract the newest user message text from ``body.messages`` (or fallback
    ``LLMMessage`` list) for deterministic pre-turn hydration."""
    raw_msgs = getattr(body, "messages", None) or ()
    for item in reversed(list(raw_msgs)):
        role = item.get("role") if isinstance(item, dict) else getattr(item, "role", "")
        if role == "user":
            val = item.get("content") if isinstance(item, dict) else getattr(item, "content", "")
            text = str(val or "").strip()
            if text:
                return text
    for item in reversed(list(fallback_msgs or ())):
        if getattr(item, "role", "") == "user":
            text = str(getattr(item, "content", "") or "").strip()
            if text:
                return text
    return ""


def _resolve_turn_window(d: Any, provider: str, model: str, *, is_local: bool) -> "int | None":
    try:
        from .. import chat_turn as _ct

        win = _ct._context_window(d, provider, model)
        if not win and is_local:
            win = _ct._local_effective_window(d, provider, model)
        if isinstance(win, int) and not isinstance(win, bool) and win > 0:
            return win
    except Exception:  # noqa: BLE001
        pass
    return None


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
    window_tokens: "int | None" = None,
) -> TurnPrepState:
    """Run ``_stable.place`` + Turn-1 local pre-turn hydration + local-coding
    KV-prefix stabilization + window-scaled compactor & loop guard setup."""
    _has_imgs = bool(images)
    _is_coding_turn = harness is not None
    _platform = getattr(d, "platform", None)
    _verified_local, active_prov, active_model = _local_tuning.is_verified_local_coding_target(
        _platform,
        provider_choice,
        model_choice,
        has_images=_has_imgs,
        coding=_is_coding_turn,
    )
    _raw_prov = (provider_choice or "").strip() or str(
        getattr(getattr(_platform, "config", None), "default_provider", "") or ""
    ).strip()
    _place_prov = (
        active_prov
        if _raw_prov.lower() == "auto" and active_prov and active_prov.lower() != "auto"
        else provider_choice
    )
    _place_model = active_model if _place_prov != provider_choice else model_choice
    system, placed_msgs, placed_plan = await stable.place(
        d,
        body,
        system=prompt.system,
        tail=prompt.tail,
        plan=plan,
        msgs=msgs,
        images=images,
        tool_specs=tool_specs,
        provider=_place_prov,
        model=_place_model,
        ctx_messages=ctx_messages,
        outside=prompt.outside,
    )
    is_local = _verified_local
    is_local_coding = (
        harness is not None
        and bool(getattr(harness, "is_local", True))
        and _verified_local
    )
    eff_window = (
        int(window_tokens)
        if isinstance(window_tokens, int) and not isinstance(window_tokens, bool) and window_tokens > 0
        else _resolve_turn_window(d, active_prov, active_model, is_local=is_local)
    )

    # v1.804.0: Deterministic Turn-1 pre-turn context hydration (0 LLM calls,
    # off-loop, <=80ms budget) placed ONLY inside trailing user-message
    # TURN_CONTEXT_HEADER via `stabilize_local_coding_prompt` (never mutating `system`).
    hydrated_text = ""
    hydrated_files: list[str] = []
    if is_local_coding:
        ws = getattr(ctx, "workspace", None) or getattr(getattr(harness, "layer", None), "root", None)
        if ws is not None and str(ws).strip():
            user_msg = _latest_user_message(body, placed_msgs)
            if user_msg:
                bus = getattr(getattr(d, "platform", None), "event_bus", None)
                hydrated = await _hydrate_mod.hydrate_for_turn(
                    user_msg,
                    ws,
                    window_tokens=eff_window,
                    event_bus=bus,
                    session_id=str(tool_session or "chat"),
                )
                if hydrated.text:
                    hydrated_text = hydrated.text
                    hydrated_files = list(hydrated.files)

    system, placed_msgs, local_prefix_active = _prefix_cache.stabilize_local_coding_prompt(
        system=system,
        messages=placed_msgs,
        harness=harness if is_local_coding else None,
        provider=active_prov if is_local_coding else "",
        session_key=str(getattr(body, "thread_id", "") or tool_session or ""),
        query_tail=prompt.tail,
        hydrated_block=hydrated_text,
    )
    soft_ceiling = (
        _compactor_mod.SOFT_CEILING_DEFAULT_LARGE
        if (isinstance(eff_window, int) and eff_window >= 200_000)
        else None
    )
    compactor = (
        _compactor_mod.CheckpointCompactor(
            window_tokens=eff_window,
            soft_ceiling_tokens=soft_ceiling,
        )
        if is_local_coding
        else None
    )
    loop_guard = loop_guard_cls(
        workspace=getattr(ctx, "workspace", None),
        enable_read_dedup=is_local_coding if harness is not None else is_local,
    )
    return TurnPrepState(
        system=system,
        msgs=placed_msgs,
        plan=placed_plan,
        local_prefix_active=local_prefix_active,
        compactor=compactor,
        loop_guard=loop_guard,
        active_provider=active_prov,
        window_tokens=eff_window,
        hydrated_files=hydrated_files,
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
