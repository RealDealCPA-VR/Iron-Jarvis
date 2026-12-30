"""Step-aware role → model resolution (v1.135.0).

Multi-step local runs are not one workload: planning and synthesis deserve the
strongest local model, per-document extraction the cheap/fast one, image checks
the vision one — the user's DGX gateway serves exactly those as distinct model
names behind one provider. ``config.model_roles`` maps a step ROLE ("plan",
"synthesize", "extract", "judge", "vision") to ``"provider:model"`` or a bare
``"model"`` (same provider), and :func:`resolve_role` turns that mapping into
the ``(provider, model)`` pair a call site should request.

This is a RESOLUTION helper, not a router bypass: callers feed the resolved
pair into ``router.complete``/``router.stream`` exactly as they fed their old
pair, so the router's failover, health/circuit-breaker, strict-pin, and
v1.131.0 prompted-tools-wrap semantics all stay intact.

Fail-open by construction: an unmapped role, a blank value, an unknown or
unavailable provider, a probe error — ANY miss — returns the caller's own
fallbacks unchanged, so an empty/absent ``model_roles`` keeps every call site
byte-for-byte identical to before. :func:`resolve_role` never raises. Callers
resolve each role ONCE per run (not per call), so the mapped-but-unavailable
warning below logs once per run; the same text rides back on the result's
``note`` for callers that want to publish it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

_log = logging.getLogger("iron_jarvis.roles")

#: The roles the wired call sites resolve (documentation, not an enforced
#: enum — an unknown key in the mapping is simply never looked up).
KNOWN_ROLES = (
    "plan",
    "synthesize",
    "extract",
    "judge",
    "vision",
    "fast",
    "triage",
    "code",
    "review",
)

#: Canonical alias chain so users can configure either name in ``[model_roles]``
#: (e.g. ``fast`` or ``triage``, ``code`` or ``plan``, ``review`` or ``judge``).
_ROLE_ALIASES: dict[str, tuple[str, ...]] = {
    "fast": ("triage",),
    "triage": ("fast",),
    "code": ("plan",),
    "review": ("judge",),
    "judge": ("review",),
}


@dataclass(frozen=True)
class RoleResolution:
    """The outcome of one role lookup.

    ``applied`` is True only when the mapping ACTUALLY changed the
    ``(provider, model)`` pair — the flag call sites key their audit-event
    extras (and any extra kwargs to a fake-friendly router) on, so the dormant
    path stays byte-for-byte identical. ``note`` carries the once-per-run
    "role_fallback" (or "role_refused") message when a MAPPED role missed
    (unknown/unavailable provider); it is empty for the plain unmapped/dormant
    case.
    """

    role: str
    provider: "str | None"
    model: "str | None"
    applied: bool = False
    note: str = ""


def _lookup_role_value(roles: Any, role: str) -> str:
    if not isinstance(roles, dict):
        return ""
    for candidate in (role, *_ROLE_ALIASES.get(role, ())):
        raw = roles.get(candidate)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _refuses_role_fallback(config: Any, prov: str) -> bool:
    """True when an unavailable mapped provider must NOT silently fall back to
    another provider (preserving ``local_primary_policy = 'refuse'`` and
    explicit ``model_roles_strict = True``)."""
    if bool(getattr(config, "model_roles_strict", False)):
        return True
    from .local import is_local_provider

    if not is_local_provider(prov):
        return False
    policy = str(getattr(config, "local_primary_policy", "") or "").strip().lower()
    return policy == "refuse"


def infer_turn_role(
    messages: Any,
    tools: Any = None,
    task_class: "str | None" = None,
) -> str:
    """Classify an Auto/opt-in turn into ``vision``, ``code``, or ``fast``
    for ``config.model_roles`` lookup without any LLM call."""
    tc = str(task_class or "").strip().lower()
    if tc == "vision":
        return "vision"
    for m in messages or ():
        imgs = getattr(m, "images", None) if not isinstance(m, dict) else m.get("images")
        if imgs:
            return "vision"
    if tc in ("classify", "triage", "fast"):
        return "fast"
    if tc in ("review", "judge"):
        return "review"
    from .routing import _has_action_tools, heuristic_tier

    if _has_action_tools(tools) or tc in ("builder", "maintainer", "supervisor", "planner", "code"):
        return "code"
    tier = heuristic_tier(list(messages or ()), list(tools or ()) if tools else None, task_class)
    if tier == "light":
        return "fast"
    if tier == "heavy":
        return "code"
    return "fast"


def resolve_role(
    config: Any,
    providers: Any,
    role: str,
    *,
    fallback_provider: "str | None",
    fallback_model: "str | None",
) -> RoleResolution:
    """Resolve ``role`` through ``config.model_roles`` — or return the fallbacks.

    Mapping syntax: ``"provider:model"`` targets that provider (its default
    model when the part after ``:`` is empty); a bare ``"model"`` (no colon)
    keeps the caller's provider — including the router's default route when
    ``fallback_provider`` is ``None`` — and only swaps the model.

    Privacy & trust invariant: when a mapping targets a LOCAL provider and
    ``config.local_primary_policy == "refuse"`` (or ``config.model_roles_strict``
    is True), an unavailable target returns ``(prov, resolved_model)`` with
    ``applied=True`` so ``ModelRouter`` refuses it BY NAME instead of silently
    failing over to a cloud or unchosen fallback provider.

    Never raises; any unmapped key or malformed config returns fallbacks unchanged.
    """
    fallback = RoleResolution(role=role, provider=fallback_provider, model=fallback_model)
    try:
        roles = getattr(config, "model_roles", None)
        value = _lookup_role_value(roles, role)
        if not value:
            return fallback  # unmapped / blank → dormant
        if ":" in value:
            prov, _, model = value.partition(":")
            prov, model = prov.strip(), model.strip()
        else:
            prov, model = "", value
        if not prov:
            # Bare "model": same provider, new model. No probe (see docstring).
            if model == (fallback_model or ""):
                return fallback  # names the model already in use → no-op
            return RoleResolution(
                role=role, provider=fallback_provider, model=model, applied=True
            )
        resolved_model = model or None  # "prov:" → the provider's default model
        try:
            ok = bool(providers.available(prov)) if providers is not None else False
        except Exception:  # noqa: BLE001 — a probe failure just means "not available"
            ok = False
        if not ok:
            if _refuses_role_fallback(config, prov):
                note = (
                    f"role_refused: model_roles[{role!r}] = {value!r} targets "
                    f"unavailable provider {prov!r} under strict/local-refuse policy"
                )
                _log.warning(note)
                return RoleResolution(
                    role=role,
                    provider=prov,
                    model=resolved_model,
                    applied=True,
                    note=note,
                )
            note = (
                f"role_fallback: model_roles[{role!r}] = {value!r} skipped — "
                f"provider {prov!r} is unknown or unavailable; keeping "
                f"({fallback_provider!r}, {fallback_model!r})"
            )
            _log.warning(note)
            return RoleResolution(
                role=role,
                provider=fallback_provider,
                model=fallback_model,
                applied=False,
                note=note,
            )
        if prov == (fallback_provider or "") and resolved_model == fallback_model:
            return fallback  # names the pair already in use → no-op
        return RoleResolution(role=role, provider=prov, model=resolved_model, applied=True)
    except Exception:  # noqa: BLE001 — resolution must NEVER break a call site
        return fallback
