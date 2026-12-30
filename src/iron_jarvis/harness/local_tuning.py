"""Adaptive per-step thinking effort, coding sampling, and local GPU coordination
for local coding harness turns (v1.804.0).

Pure, deterministic, testable helpers used by both chat lanes
(``daemon/chat_turn.py`` and ``daemon/routes/chat.py``), the agent runtime
(``agents/runtime.py``), and background local utility callers.

Hard invariants:
* **Local-only**: NEVER modifies cloud providers, subscription CLIs, ``mock``,
  or Ollama ``:cloud`` aliases.
* **Respects explicit user control**: NEVER overrides explicit ``think=False``
  and NEVER switches models or providers.
* **No network I/O**: endpoint URL lookups read cached fleet/adapter state only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Sequence

from ..fleet.library import is_cloud_name
from ..providers import own_work as _own_work
from ..providers.local import coding_sampling_defaults, is_local_provider
from ..providers.reasoning import normalize_level, reasoning_levels, supports
from ..providers.router import sampling_kw_for, slot_kw_for, think_kw_for

#: Local model-id substrings that indicate native reasoning/thinking support
#: (mirrors ``providers/adapters/ollama._THINKING_MODEL_HINTS`` and
#: ``providers/reasoning._LOCAL_REASONING``).
_LOCAL_THINKING_HINTS = (
    "qwen3",
    "qwen-3",
    "qwen_3",
    "qwen4",
    "qwen-4",
    "qwen_4",
    "qwq",
    "deepseek-r1",
    "deepseek_r1",
    "deepseek-reasoner",
    "deepseek-v3.1",
    "deepseek-v3.2",
    "deepseek-v4",
    "deepseek_v4",
    "gpt-oss",
    "gpt_oss",
    "glm-4.5",
    "glm-4.6",
    "glm-4.7",
    "glm4.5",
    "glm4.6",
    "glm4.7",
    "glm-5",
    "glm5",
    "gemma4",
    "gemma-4",
    "kimi-k2-thinking",
    "kimi-k2.5",
    "magistral",
    "-thinking",
    "_thinking",
)
_GPT_OSS_RE = re.compile(r"gpt[-_]oss", re.I)

_EDIT_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "multi_edit",
    "apply_patch",
    "notebook_edit",
    "Write",
    "Edit",
    "MultiEdit",
    "edit",
    "write",
})
_READ_INSPECT_TOOLS = frozenset({
    "read_file",
    "Read",
    "read",
    "read_files",
    "file_outline",
    "symbol_info",
    "grep",
    "Grep",
    "glob",
    "Glob",
    "list_files",
})
_COMMAND_TOOLS = frozenset({
    "shell",
    "Bash",
    "exec_command",
    "run_shell_command",
    "process_start",
    "process_read",
})
_VERIFY_CMD_RE = re.compile(
    r"\b(?:pytest|vitest|jest|tsc|mypy|pyright|basedpyright|ruff|eslint|"
    r"flake8|pylint|cargo\s+(?:test|check|clippy)|go\s+(?:test|vet|build)|"
    r"pnpm\s+(?:test|build|lint|typecheck)|npm\s+(?:test|run\s+(?:test|build|lint))|"
    r"python(?:3)?\s+-m\s+(?:pytest|unittest|py_compile))\b",
    re.I,
)
_SHELL_FAIL_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|SyntaxError:|FAILED\s|"
    r"AssertionError|\berror TS\d{4}:|error\[E\d+\]|exit=[1-9]\d*|exit code [1-9]\d*)",
    re.I,
)

#: Coding agent types eligible for adaptive local thinking in ``agents/runtime``.
LOCAL_CODING_AGENT_TYPES = frozenset({"builder", "maintainer", "reviewer"})


def resolve_effective_provider_model(
    platform: Any,
    provider: str = "",
    model: str = "",
    *,
    has_images: bool = False,
    coding: bool = False,
) -> tuple[str, str]:
    """Resolve the effective ``(provider, model)`` for a call, including
    ``provider="auto"`` / ``default_provider="auto"`` via ``config.model_roles``
    (``"vision"`` when images are attached, ``"code"`` on coding/harness turns,
    ``"fast"`` otherwise), without ever borrowing ``config.default_model`` when
    an explicit provider was named with ``model=""``.

    Honors Local-only scope (never resolves ``auto`` to an off-network role
    target while Local only is active unless allowed once) and respects
    availability/strict-refuse semantics from :func:`providers.roles.resolve_role`.
    Pure cached lookup; never makes network calls; never raises."""
    cfg = getattr(platform, "config", None)
    providers = getattr(platform, "providers", None)
    explicit_prov = str(provider or "").strip()
    prov = explicit_prov or str(getattr(cfg, "default_provider", "") or "").strip()
    mod = str(model or "").strip()

    if prov.lower() == "auto" and cfg is not None:
        roles = getattr(cfg, "model_roles", None)
        if isinstance(roles, dict) and roles:
            primary = "vision" if has_images else ("code" if coding else "fast")
            try:
                from ..providers import egress as _egress
                from ..providers import roles as _roles

                # Only fall back to "fast" when the primary role is UNMAPPED
                # in model_roles — never override a mapped-but-unavailable role
                # under local_primary_policy="refuse" / model_roles_strict.
                lookup_role = primary
                if primary != "fast" and not _roles._lookup_role_value(roles, primary):
                    if _roles._lookup_role_value(roles, "fast"):
                        lookup_role = "fast"
                res = _roles.resolve_role(
                    cfg,
                    providers,
                    lookup_role,
                    fallback_provider=None,
                    fallback_model=None,
                )
                if res.applied and res.provider and str(res.provider).strip().lower() != "auto":
                    cand_prov = str(res.provider).strip()
                    cand_mod = str(res.model or "").strip()
                    sc = _egress.current_scope()
                    blocked_by_local = (
                        bool(sc.on)
                        and not _egress.is_allowed_once(sc, "auto")
                        and not _egress.stays_on_this_network(cand_prov, providers, cfg, cand_mod)
                    )
                    if not blocked_by_local:
                        prov = cand_prov
                        mod = cand_mod
                        explicit_prov = cand_prov
            except Exception:  # noqa: BLE001 — fail open to ("auto", mod)
                pass

    if not mod and prov and prov.lower() != "auto":
        prov_attr = f"{prov.replace('-', '_')}_model"
        if explicit_prov:
            mod = str(getattr(cfg, prov_attr, "") or "").strip()
        else:
            mod = (
                str(getattr(cfg, "default_model", "") or "").strip()
                or str(getattr(cfg, prov_attr, "") or "").strip()
            )
        if not mod:
            default_fn = getattr(providers, "default_model", None) if providers is not None else None
            if callable(default_fn):
                try:
                    mod = str(default_fn(prov) or "").strip()
                except Exception:  # noqa: BLE001
                    mod = ""
    return prov, mod


def resolve_effective_pair(
    platform: Any,
    provider: str = "",
    model: str = "",
    *,
    has_images: bool = False,
    coding: bool = False,
) -> tuple[str, str]:
    """Alias for :func:`resolve_effective_provider_model`."""
    return resolve_effective_provider_model(
        platform, provider, model, has_images=has_images, coding=coding
    )


def is_local_coding_model(provider: str, model: str = "") -> bool:
    """True iff ``(provider, model)`` targets genuine local hardware (never
    cloud providers, subscription CLIs, ``mock``, or Ollama ``:cloud`` aliases)."""
    prov = str(provider or "").strip().lower()
    if not prov or prov in ("mock", "auto"):
        return False
    if not is_local_provider(prov):
        return False
    if model and is_cloud_name(model):
        return False
    return True


def is_verified_local_coding_target(
    platform: Any,
    provider: str = "",
    model: str = "",
    *,
    has_images: bool = False,
    coding: bool = True,
) -> tuple[bool, str, str]:
    """Resolve ``(provider, model)`` and return ``(ok, resolved_prov, resolved_mod)``
    where ``ok`` is True iff the resolved target is genuine local hardware:
    not cloud/CLI/mock/Ollama-``:cloud``, not routed to cloud by a model proxy
    (``egress.proxy_routes_to_cloud``), and not targeting a public host when
    an endpoint URL is known. Never raises; zero network I/O."""
    prov, mod = resolve_effective_provider_model(
        platform, provider, model, has_images=has_images, coding=coding
    )
    if not is_local_coding_model(prov, mod):
        return False, prov, mod
    try:
        from ..providers import egress as _egress

        providers = getattr(platform, "providers", None)
        if providers is not None and _egress.proxy_routes_to_cloud(prov, mod, providers):
            return False, prov, mod
        ep = local_server_url(platform, prov, mod)
        if ep and not _egress.private_host(ep):
            return False, prov, mod
    except Exception:  # noqa: BLE001 — fail closed on egress error
        return False, prov, mod
    return True, prov, mod


def is_thinking_capable_local_model(provider: str, model: str) -> bool:
    """True when ``(provider, model)`` is a local thinking-capable model."""
    if not is_local_coding_model(provider, model):
        return False
    mid = str(model or "").strip().lower()
    if not mid:
        return False
    if reasoning_levels(provider, mid):
        return True
    return any(hint in mid for hint in _LOCAL_THINKING_HINTS)


def local_server_url(platform: Any, provider: str, model: str = "") -> str:
    """Cached local endpoint URL for ``(provider, model)`` (``""`` if unknown).
    Pure in-memory lookup; never makes network calls; never raises."""
    try:
        prov = str(provider or "").strip()
        if not prov or not is_local_provider(prov):
            return ""
        fleet = getattr(platform, "fleet", None)
        if fleet is not None:
            from ..fleet.registry import FleetRegistry

            node_id = FleetRegistry._node_id_for(prov)
            if node_id:
                node = fleet.get(node_id)
                url = str(getattr(node, "base_url", "") or "").strip()
                if url:
                    return url
        providers = getattr(platform, "providers", None)
        cfg = getattr(platform, "config", None)
        p_low = prov.lower()
        if p_low == "ollama":
            slot_url = str(
                getattr(providers, "_ollama_base_url", None)
                or getattr(cfg, "ollama_base_url", None)
                or ""
            ).strip()
            if slot_url:
                return slot_url
        elif p_low == "custom":
            slot_url = str(
                getattr(providers, "_custom_base_url", None)
                or getattr(cfg, "custom_base_url", None)
                or ""
            ).strip()
            if slot_url:
                return slot_url
        if providers is not None and callable(getattr(providers, "get", None)):
            adapter = providers.get(prov, model or None)
            from ..providers import egress as _egress

            inner = _egress._innermost(adapter)
            for attr in ("_native_endpoint", "base_url", "_endpoint"):
                val = str(getattr(inner, attr, "") or "").strip()
                if not val:
                    continue
                # An unconfigured OllamaAdapter/CustomAdapter inherits
                # OpenAIAdapter's hosted fallback endpoint when base_url=None;
                # never mistake that placeholder for a configured public URL.
                if (
                    attr == "_endpoint"
                    and p_low in ("ollama", "custom")
                    and val == "https://api.openai.com/v1/chat/completions"
                ):
                    continue
                return val
            node = getattr(inner, "node", None)
            val = str(getattr(node, "base_url", "") or "").strip()
            if val:
                return val
    except Exception:  # noqa: BLE001 — lookup never breaks a call
        pass
    return ""


async def yield_if_local_background(
    platform: Any,
    provider: str,
    model: str = "",
    *,
    timeout_s: float = 2.0,
) -> bool:
    """Gracefully yield to an active interactive local coding turn when the
    resolved ``(provider, model)`` targets a genuine local model server.
    Returns ``True`` immediately when idle, cloud, Ollama ``:cloud``,
    cloud-proxied, or public. Never raises."""
    ok, eff_prov, eff_mod = is_verified_local_coding_target(
        platform, provider, model, coding=False
    )
    if not ok:
        return True
    try:
        url = local_server_url(platform, eff_prov, eff_mod)
        return await _own_work.yield_to_interactive(url, timeout_s=timeout_s)
    except Exception:  # noqa: BLE001
        return True


def background_slot_kw(
    fn: Any,
    provider: str,
    model: str = "",
    *,
    slot_id: int = 1,
    platform: Any = None,
) -> dict[str, Any]:
    """Return ``{"slot_id": 1}`` for background local utility calls when ``fn``
    accepts ``slot_id`` and the resolved target is genuinely local; empty dict
    for cloud/mock/Ollama-``:cloud``/cloud-proxied/public or legacy router doubles."""
    if platform is not None:
        ok, _eff_prov, _eff_mod = is_verified_local_coding_target(
            platform, provider, model, coding=False
        )
    else:
        ok = is_local_coding_model(provider, model)
    if not ok:
        return {}
    return slot_kw_for(fn, slot_id)


@dataclass(frozen=True)
class StepRoundSummary:
    """Deterministic summary of one completed tool round."""

    tool_names: tuple[str, ...] = ()
    had_error: bool = False
    had_edit: bool = False
    had_read: bool = False
    had_clean_verify: bool = False
    edit_check_clean: bool = False


@dataclass(frozen=True)
class LocalStepTuning:
    """Per-step thinking + sampling + slot decision for a local coding turn."""

    active: bool = False
    think: bool | str | None = None
    thinking_enabled: bool = False
    sampling: dict[str, Any] | None = None
    slot_id: int | None = None
    reason: str = "inactive"
    reasoning_effort: str = ""


def _content_has_edit_check_error(content: str) -> bool:
    text = str(content or "")
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Check:") and s != "Check: the file parses.":
            return True
        if s.startswith("Check `") and "(failed)" in s:
            return True
    return False


def _content_has_command_error(content: str, result: Any = None) -> bool:
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        rc = data.get("returncode")
        if isinstance(rc, int) and not isinstance(rc, bool) and rc != 0:
            return True
        if data.get("timed_out"):
            return True
    text = str(content or "")
    if text.lstrip().startswith(("ERROR:", "Error:", "not armed:", "Refused:")):
        return True
    return bool(_SHELL_FAIL_RE.search(text))


def summarize_tool_round(
    entries: Sequence[tuple[str, bool, str, dict[str, Any] | None, Any]],
) -> StepRoundSummary:
    """Summarize one completed tool round from ``(tool_name, ok, content, args, result)`` tuples.

    Pure and never raises. Detects tool errors, failed edits, post-edit syntax/lint
    check errors, non-zero shell exits, clean edits, reads/inspections, and clean
    verification runs.
    """
    names: list[str] = []
    had_error = False
    had_edit = False
    had_read = False
    had_clean_verify = False
    edit_check_error = False

    for raw_name, ok, content, args, result in entries:
        name = str(raw_name or "").strip()
        if name:
            names.append(name)
        if not ok:
            had_error = True
            continue
        if name in _EDIT_TOOLS:
            had_edit = True
            if _content_has_edit_check_error(content):
                had_error = True
                edit_check_error = True
        elif name in _READ_INSPECT_TOOLS:
            had_read = True
        elif name in _COMMAND_TOOLS:
            if _content_has_command_error(content, result):
                had_error = True
            else:
                cmd = str((args or {}).get("command") or "") if isinstance(args, dict) else ""
                if _VERIFY_CMD_RE.search(cmd) or "[distilled " in str(content or ""):
                    had_clean_verify = True

    return StepRoundSummary(
        tool_names=tuple(names),
        had_error=had_error,
        had_edit=had_edit,
        had_read=had_read,
        had_clean_verify=had_clean_verify,
        edit_check_clean=bool(had_edit and not had_error and not edit_check_error),
    )


def _is_explicit_think_off(explicit_think: bool | str | None) -> bool:
    if explicit_think is False:
        return True
    if isinstance(explicit_think, str) and explicit_think.strip().lower() in ("false", "off", "none"):
        return True
    return False


def _low_think_knob(model: str) -> bool | str:
    """Adapter-appropriate dialed-down thinking knob for ``model``: ``"low"``
    for ``gpt-oss`` (Ollama rejects boolean ``false``), ``False`` for
    Qwen3/Qwen4 / DeepSeek-R1/V4 / QwQ / GLM / Gemma4 / general thinking models."""
    if _GPT_OSS_RE.search(str(model or "")):
        return "low"
    return False


def _normalize_local_effort(raw: Any) -> str:
    """Normalize a configured local reasoning effort level into Iron Jarvis's
    canonical vocabulary (``low`` / ``medium`` / ``high``), mapping ``max`` or
    ``xhigh`` to ``high`` for local OpenAI-compatible servers."""
    text = str(raw or "").strip().lower()
    if text in ("max", "xhigh"):
        return "high"
    return normalize_level(text)


def _supports_wire_reasoning_effort(provider: str, model: str) -> bool:
    """True when ``(provider, model)`` speaks discrete ``reasoning_effort``
    levels on the wire without fighting Ollama's boolean ``think`` flag.

    OpenAI-compatible local gateways (``custom``, ``fleet-*``) and Ollama
    ``gpt-oss`` take ``low`` / ``medium`` / ``high`` directly; non-``gpt-oss``
    Ollama models use boolean ``think`` (where ``OllamaAdapter`` maps any
    non-empty ``reasoning`` string to ``think=True``)."""
    prov = str(provider or "").strip().lower()
    if not supports(prov, model, "high"):
        return False
    if prov == "ollama" and not _GPT_OSS_RE.search(str(model or "")):
        return False
    return True


def _effort_for_phase(
    provider: str,
    model: str,
    phase: str,
    effort_config: dict[str, str] | None = None,
) -> str:
    """Resolve dynamic ``reasoning_effort`` for ``phase`` on a local reasoning
    endpoint, honoring optional ``config.local_reasoning_effort`` overrides."""
    if not _supports_wire_reasoning_effort(provider, model):
        return ""
    cfg = effort_config if isinstance(effort_config, dict) else {}
    if phase == "planning":
        return _normalize_local_effort(cfg.get("planning")) or "high"
    if phase == "recovery":
        return _normalize_local_effort(cfg.get("recovery")) or "high"
    if phase == "routine":
        return _normalize_local_effort(cfg.get("routine")) or "low"
    if phase == "initial":
        return _normalize_local_effort(cfg.get("planning"))
    return ""


def select_local_step_tuning(
    *,
    provider: str,
    model: str,
    round_index: int,
    harness_active: bool,
    plan_mode: bool = False,
    explicit_think: bool | str | None = None,
    reasoning_level: str = "",
    prev_rounds: Sequence[StepRoundSummary] = (),
    slot_id: int = 0,
    effort_config: dict[str, str] | None = None,
    platform: Any = None,
) -> LocalStepTuning:
    """Choose adaptive thinking effort, family coding sampling, and KV ``slot_id``
    for one step of a local coding harness turn. Pure and never raises.

    Rules:
    1. Cloud, non-local, ``mock``, Ollama ``:cloud``, or non-coding-harness turns
       return ``active=False`` with ``think=None, sampling=None, slot_id=None``
       so their wire payloads stay 100% byte-identical.
    2. Explicit ``explicit_think=False`` is NEVER overridden (always keeps
       thinking off + non-thinking coding sampling).
    3. Non-thinking local models keep ``think=None`` + precision coding sampling
       (``thinking=False``) + ``slot_id=0``.
    4. Thinking-capable local models:
       - Step 1 (``round_index == 0`` or no previous tool rounds), Plan mode,
         post-error recovery (``prev.had_error``), and initial read/inspect-to-edit
         planning (``prev.had_read`` without edit/verify) keep full/configured
         thinking (``think=explicit_think`` / ``None`` so user ``reasoning``
         rides untouched) + ``coding_sampling_defaults(model, thinking=True)``.
       - Clean mechanical follow-up rounds (e.g. after a clean edit with 0 lint
         errors, or after a clean verification pass wrap-up) dial thinking down
         (``think=False`` or ``"low"`` for ``gpt-oss``) +
         ``coding_sampling_defaults(model, thinking=False)``.
    """
    if platform is not None and (not provider or str(provider).strip().lower() == "auto"):
        provider, model = resolve_effective_provider_model(
            platform, provider, model, coding=harness_active
        )
    if not harness_active or not is_local_coding_model(provider, model):
        return LocalStepTuning()

    if _is_explicit_think_off(explicit_think):
        return LocalStepTuning(
            active=True,
            think=_low_think_knob(model) if _GPT_OSS_RE.search(str(model or "")) else False,
            thinking_enabled=False,
            sampling=coding_sampling_defaults(model, thinking=False),
            slot_id=slot_id,
            reason="explicit_off",
        )

    if not is_thinking_capable_local_model(provider, model):
        return LocalStepTuning(
            active=True,
            think=None,
            thinking_enabled=False,
            sampling=coding_sampling_defaults(model, thinking=False),
            slot_id=slot_id,
            reason="non_thinking_model",
        )

    # Thinking-capable local model on an active local coding harness turn.
    keep_think_val = explicit_think if explicit_think is not None else None
    if plan_mode:
        return LocalStepTuning(
            active=True,
            think=keep_think_val,
            thinking_enabled=True,
            sampling=coding_sampling_defaults(model, thinking=True),
            slot_id=slot_id,
            reason="plan_mode",
            reasoning_effort=_effort_for_phase(provider, model, "planning", effort_config),
        )

    if round_index <= 0 or not prev_rounds:
        return LocalStepTuning(
            active=True,
            think=keep_think_val,
            thinking_enabled=True,
            sampling=coding_sampling_defaults(model, thinking=True),
            slot_id=slot_id,
            reason="step_1",
            reasoning_effort=_effort_for_phase(provider, model, "initial", effort_config),
        )

    prev = prev_rounds[-1]
    if prev.had_error:
        return LocalStepTuning(
            active=True,
            think=keep_think_val,
            thinking_enabled=True,
            sampling=coding_sampling_defaults(model, thinking=True),
            slot_id=slot_id,
            reason="error_recovery",
            reasoning_effort=_effort_for_phase(provider, model, "recovery", effort_config),
        )

    # Clean edit (+ 0 syntax/lint errors) or clean verification pass wrap-up:
    # dial thinking down for fast mechanical follow-up / final summary.
    if prev.edit_check_clean or prev.had_clean_verify:
        return LocalStepTuning(
            active=True,
            think=_low_think_knob(model),
            thinking_enabled=False,
            sampling=coding_sampling_defaults(model, thinking=False),
            slot_id=slot_id,
            reason="clean_verify_wrapup" if prev.had_clean_verify else "clean_edit_followup",
            reasoning_effort=_effort_for_phase(provider, model, "routine", effort_config),
        )

    # Initial code-inspection-to-edit planning (read/search with no edit yet):
    # keep full thinking so the model plans its edit carefully.
    if prev.had_read:
        return LocalStepTuning(
            active=True,
            think=keep_think_val,
            thinking_enabled=True,
            sampling=coding_sampling_defaults(model, thinking=True),
            slot_id=slot_id,
            reason="inspect_to_edit",
            reasoning_effort=_effort_for_phase(provider, model, "initial", effort_config),
        )

    # Other clean mechanical follow-up rounds (e.g. plan_update, clean shell
    # housekeeping) when no error occurred and earlier edits/work already landed.
    if any(r.had_edit or r.had_clean_verify for r in prev_rounds):
        return LocalStepTuning(
            active=True,
            think=_low_think_knob(model),
            thinking_enabled=False,
            sampling=coding_sampling_defaults(model, thinking=False),
            slot_id=slot_id,
            reason="mechanical_followup",
            reasoning_effort=_effort_for_phase(provider, model, "routine", effort_config),
        )

    # Default conservatively to keeping full thinking on unfamiliar early rounds.
    _ = reasoning_level
    return LocalStepTuning(
        active=True,
        think=keep_think_val,
        thinking_enabled=True,
        sampling=coding_sampling_defaults(model, thinking=True),
        slot_id=slot_id,
        reason="default_think",
        reasoning_effort=_effort_for_phase(provider, model, "initial", effort_config),
    )


def router_kwargs_for_fn(fn: Any, tuning: LocalStepTuning) -> dict[str, Any]:
    """Build ``think`` / ``sampling`` / ``slot_id`` kwargs for a concrete
    callable (e.g. ``router.complete``) when ``tuning.active`` is True.
    Returns ``{}`` for cloud, mock, plain chat, or legacy test doubles."""
    if not tuning.active or fn is None:
        return {}
    kw: dict[str, Any] = {}
    if tuning.think is not None:
        kw.update(think_kw_for(fn, tuning.think))
    if tuning.sampling:
        kw.update(sampling_kw_for(fn, tuning.sampling))
    if tuning.slot_id is not None:
        kw.update(slot_kw_for(fn, tuning.slot_id))
    return kw


def router_kwargs_for_router(
    router: Any,
    tuning: LocalStepTuning,
    *,
    method: str = "",
) -> dict[str, Any]:
    """Resolve ``router.stream`` or ``router.complete`` (or explicit
    ``method``) and build kwargs via :func:`router_kwargs_for_fn`."""
    if not tuning.active or router is None:
        return {}
    if method:
        target = getattr(router, method, None)
    else:
        target = getattr(router, "stream", None) or getattr(router, "complete", None)
    return router_kwargs_for_fn(target, tuning)


def _accepts_reasoning(fn: Any) -> bool:
    if fn is None:
        return False
    try:
        import inspect

        sig = inspect.signature(fn)
        return "reasoning" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except Exception:  # noqa: BLE001
        return False


def effective_reasoning_kw(
    base_reasoning_kw: dict[str, Any],
    tuning: LocalStepTuning,
    *,
    router: Any = None,
    method: str = "",
) -> dict[str, Any]:
    """Keep explicit user ``reasoning`` unchanged when full thinking is enabled
    or inactive; apply adaptive ``tuning.reasoning_effort`` (e.g. ``"high"`` on
    planning / failure recovery, ``"low"`` on routine mechanical follow-ups)
    when the user left Reasoning on Default and the serving local endpoint
    supports discrete effort levels."""
    if not tuning.active:
        return dict(base_reasoning_kw)
    if tuning.reason == "explicit_off":
        return {}
    chosen = ""
    if tuning.thinking_enabled:
        if base_reasoning_kw:
            return dict(base_reasoning_kw)
        chosen = tuning.reasoning_effort
    else:
        if tuning.reasoning_effort:
            chosen = tuning.reasoning_effort
        elif tuning.think == "low" and base_reasoning_kw:
            chosen = "low"
    if not chosen:
        return {}
    if router is not None:
        target = (
            getattr(router, method, None)
            if method
            else (getattr(router, "stream", None) or getattr(router, "complete", None))
        )
        if not _accepts_reasoning(target):
            return {}
    return {"reasoning": chosen}


__all__ = [
    "LOCAL_CODING_AGENT_TYPES",
    "LocalStepTuning",
    "StepRoundSummary",
    "background_slot_kw",
    "effective_reasoning_kw",
    "is_local_coding_model",
    "is_thinking_capable_local_model",
    "is_verified_local_coding_target",
    "local_server_url",
    "resolve_effective_pair",
    "resolve_effective_provider_model",
    "router_kwargs_for_fn",
    "router_kwargs_for_router",
    "select_local_step_tuning",
    "summarize_tool_round",
    "yield_if_local_background",
]
