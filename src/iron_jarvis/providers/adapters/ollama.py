"""Native Ollama ``/api/chat`` adapter (v1.790.0).

Subclasses :class:`~iron_jarvis.providers.adapters.openai.OpenAIAdapter` so
existing ``isinstance(..., OpenAIAdapter)`` contracts and ``_endpoint`` stay
intact while speaking Ollama's native ``/api/chat`` protocol:

* ``options.num_ctx`` — honors loaded ``/api/ps`` ``context_length`` or a user
  pin first; when cold/unknown or stuck at Ollama's silent 4,096 default,
  requests a safe local context budget (clamped to probed ``/api/show``
  ``max_model_len`` when known) so long coding turns are never silently
  truncated from the front;
* ``keep_alive`` — keeps the model resident in VRAM during diff/approval
  pauses (default ``"30m"``);
* ``think`` — explicit reasoning control (``False`` on utility/summary/judge
  calls; mapped from ``reasoning`` effort on thinking models such as Qwen3,
  DeepSeek-R1, QwQ, and gpt-oss; retries once without ``think`` if an older
  Ollama server rejects it with HTTP 400);
* native NDJSON streaming (``message.content``, ``message.thinking``,
  ``message.tool_calls``, ``done: true``) with incremental
  :class:`StreamRepetitionDetector` protection and exact nanosecond prefill /
  decode throughput telemetry (``prompt_eval_count``, ``eval_count``,
  ``prompt_eval_duration``, ``eval_duration``);
* clean 404/405 fallback to ``OpenAIAdapter`` (``/v1/chat/completions``) when
  an OpenAI-compatible proxy sits behind an ``ollama`` slot — never fake or
  demo output.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from typing import Any, Callable

from .base import (
    LLMMessage,
    LLMResponse,
    ProviderError,
    StreamRepetitionDetector,
    ToolCall,
    complete_arguments,
    provider_error_from_response,
    scrub_sent_credentials,
)
from .openai import (
    PREWARM_TIMEOUT_S,
    OpenAIAdapter,
    _claim_prewarm,
    _error_detail,
    _finite_number,
    _finish_prewarm,
    _prewarm_hash,
)
from .prompted_tools import repair_args_schema_format as repair_args_schema_format

#: Safe default ``options.num_ctx`` requested when Ollama is cold/unknown or
#: its model max is ``<= 65_536``. Clamped to probed ``/api/show``
#: ``max_model_len`` when smaller.
DEFAULT_OLLAMA_NUM_CTX = 32_768
#: VRAM-safe cold auto ``options.num_ctx`` for 128K-class Ollama models
#: (``max_model_len >= 131_072``) when no VRAM spill or refusal is recorded.
AUTO_MEDIUM_OLLAMA_NUM_CTX = 65_536
#: VRAM-safe cold auto ``options.num_ctx`` for 256K–1M Ollama models
#: (``max_model_len >= 262_144``) when no VRAM spill or refusal is recorded.
AUTO_LARGE_OLLAMA_NUM_CTX = 131_072
#: Ollama's well-known silent default context size that truncates coding prompts.
OLLAMA_SILENT_DEFAULT_CTX = 4_096
#: Never request smaller than this floor.
OLLAMA_MIN_NUM_CTX = 4_096
#: Keep the model loaded in VRAM across approval cards and diff reviews.
DEFAULT_OLLAMA_KEEP_ALIVE = "30m"

#: Endpoints confirmed NOT to expose native ``/api/chat`` (e.g. an OpenAI-only
#: proxy configured in the ollama slot) — fall straight through to ``super()``.
_NO_NATIVE_CHAT_ENDPOINTS: set[str] = set()
#: ``(native_endpoint, model)`` pairs where Ollama returned 400 rejecting ``think``.
_NO_THINK_MODELS: set[tuple[str, str]] = set()
#: ``(native_endpoint, model)`` pairs where Ollama returned 400 rejecting ``format``.
_NO_FORMAT_MODELS: set[tuple[str, str]] = set()
#: ``(native_endpoint, model)`` pairs where Ollama returned 400 rejecting
#: replayed ``message.thinking`` fields on assistant tool-call turns.
_NO_REPLAY_THINKING_MODELS: set[tuple[str, str]] = set()

#: Raw-block marker carrying interleaved native Ollama ``thinking`` across
#: rounds of the SAME tool-calling turn (replayed only inside an active tool
#: loop, stripped on user-turn rollover, never persisted to chat history).
_OLLAMA_THINKING_BLOCK = "ollama_thinking"
_OPENAI_REASONING_BLOCK = "openai_reasoning_content"

#: Sampling options forwarded into Ollama ``options`` when ``sampling`` is given.
_OLLAMA_SAMPLING_KEYS: frozenset[str] = frozenset({
    "temperature",
    "top_p",
    "min_p",
    "top_k",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "seed",
})

#: Model name fragments that support Ollama's native ``think`` flag.
_THINKING_MODEL_HINTS = (
    "qwen3",
    "qwen-3",
    "qwen_3",
    "qwen4",
    "qwen-4",
    "qwen_4",
    "qwq",
    "deepseek-r1",
    "deepseek_r1",
    "deepseek-v3.2",
    "deepseek-v4",
    "deepseek_v4",
    "r1",
    "gpt-oss",
    "gpt_oss",
    "cogito",
    "magistral",
    "thinking",
    "glm-4",
    "glm4",
    "glm-5",
    "glm5",
    "gemma4",
    "gemma-4",
)


def _positive_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _native_chat_url(base_url: str | None) -> str:
    """Derive ``<root>/api/chat`` from any Ollama host / ``/v1`` / chat URL."""
    from ...fleet.probes import normalize_root

    root = normalize_root(str(base_url or ""))
    return f"{root}/api/chat" if root else ""


def _rejects_message_thinking(detail: str) -> bool:
    """True when an Ollama 400 body explicitly rejects replayed ``thinking``
    fields inside ``messages`` (distinct from the top-level ``think`` flag)."""
    low = (detail or "").lower()
    if "thinking" not in low:
        return False
    return any(
        w in low
        for w in (
            "unknown",
            "unexpected",
            "unsupported",
            "invalid",
            "extra",
            "unrecognized",
            "not allowed",
            "cannot unmarshal",
        )
    )


def _strip_message_thinking(body: dict[str, Any]) -> dict[str, Any]:
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return body
    cleaned = [
        {k: v for k, v in m.items() if k != "thinking"}
        if isinstance(m, dict) and "thinking" in m
        else m
        for m in msgs
    ]
    return {**body, "messages": cleaned}


def _extract_replayed_thinking(msg: LLMMessage) -> str:
    """Read preserved interleaved thinking from ``msg.raw_blocks``, if any."""
    blocks = getattr(msg, "raw_blocks", None)
    if not blocks:
        return ""
    for blk in blocks:
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type")
        if btype == _OLLAMA_THINKING_BLOCK and isinstance(blk.get("thinking"), str) and blk["thinking"]:
            return blk["thinking"]
        if btype == _OPENAI_REASONING_BLOCK and isinstance(blk.get("reasoning_content"), str) and blk["reasoning_content"]:
            return blk["reasoning_content"]
        if isinstance(blk.get("_ollama_thinking"), str) and blk["_ollama_thinking"]:
            return blk["_ollama_thinking"]
    return ""


def _is_missing_model_404(resp: Any, detail: str) -> bool:
    """True when an Ollama HTTP 404 means the requested model is not pulled,
    rather than the server lacking ``/api/chat`` (C10-B9)."""
    pieces: list[str] = [str(detail or "")]
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, str):
                pieces.append(err)
            elif isinstance(err, dict):
                pieces.append(str(err.get("message") or ""))
    except Exception:  # noqa: BLE001
        pass
    combined = " ".join(pieces).lower()
    return "model" in combined and (
        "not found" in combined
        or "does not exist" in combined
        or "try pulling" in combined
    )


_THINK_WORD_RX = re.compile(r"\bthink\b")


def _rejects_think(detail: str) -> bool:
    d = str(detail or "").lower()
    if _THINK_WORD_RX.search(d):
        return (
            "unknown" in d
            or "unsupported" in d
            or "not supported" in d
            or "does not support" in d
            or "invalid" in d
            or "unrecognized" in d
            or "cannot" in d
        )
    # Upstream Ollama v0.9+ returns e.g. '"llama3.1" does not support thinking'
    # when top-level "think": true/false is sent to a non-thinking model.
    return (
        "thinking" in d
        and "field" not in d
        and "message" not in d
        and (
            "does not support" in d
            or "not supported" in d
            or "unsupported" in d
        )
    )


def _map_think_value(
    model: str,
    *,
    think: bool | str | None = None,
    reasoning: str = "",
) -> bool | str | None:
    """Resolve the native Ollama ``think`` field, or ``None`` to omit it.

    Explicit ``think`` always wins (e.g. ``think=False`` for utility/summary/
    judge calls). ``gpt-oss`` accepts only effort strings
    (``"low"``/``"medium"``/``"high"`` — Ollama rejects boolean ``false``),
    while Qwen3 / DeepSeek-R1 / QwQ / etc. take boolean ``True``/``False``.
    """
    m = str(model or "").lower()
    is_gpt_oss = "gpt-oss" in m or "gpt_oss" in m
    if isinstance(think, bool):
        if is_gpt_oss:
            return "low" if think is False else "medium"
        return think
    if isinstance(think, str) and think.strip():
        return think.strip().lower()
    level = str(reasoning or "").strip().lower()
    if not level:
        return None
    if is_gpt_oss:
        if level in ("none", "off", "false"):
            return "low"
        if level in ("minimal", "low"):
            return "low"
        if level == "medium":
            return "medium"
        if level in ("high", "xhigh", "max"):
            return "high"
        return "medium"
    if any(hint in m for hint in _THINKING_MODEL_HINTS):
        if level in ("none", "off", "false"):
            return False
        return True
    return None


def _rejects_format(detail: str) -> bool:
    d = str(detail or "").lower()
    if "format" not in d and "schema" not in d:
        return False
    return any(
        w in d
        for w in (
            "unknown",
            "unsupported",
            "not supported",
            "does not support",
            "invalid",
            "unrecognized",
            "cannot",
            "json",
            "schema",
        )
    )


def _format_to_openai_response_format(fmt: Any) -> dict[str, Any] | None:
    """Translate native Ollama ``format`` to OpenAI ``response_format`` when
    falling back from ``/api/chat`` to ``/v1/chat/completions``."""
    if fmt == "json":
        return {"type": "json_object"}
    if isinstance(fmt, dict) and fmt:
        return {
            "type": "json_schema",
            "json_schema": {"name": "ollama_format", "strict": False, "schema": fmt},
        }
    return None


def _downgrade_ollama_format(body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Step down native Ollama ``format`` on a 400 rejection: schema dict ->
    ``"json"``, ``"json"`` -> removed. Returns ``(new_body, removed)``."""
    out = dict(body)
    fmt = out.get("format")
    if isinstance(fmt, dict):
        out["format"] = "json"
        return out, False
    out.pop("format", None)
    return out, True


def _is_vram_spilled(facts: dict[str, Any]) -> bool:
    """True when probe/reply facts indicate Ollama spilled off VRAM to RAM."""
    if facts.get("vram_spilled") is True:
        return True
    ratio = facts.get("vram_ratio")
    if (
        isinstance(ratio, (int, float))
        and not isinstance(ratio, bool)
        and 0.0 <= float(ratio) < 1.0
    ):
        return True
    size_b = _positive_int(facts.get("size_bytes", facts.get("size")))
    raw_vram = facts.get("vram_bytes", facts.get("size_vram"))
    if size_b is not None and raw_vram is not None and not isinstance(raw_vram, bool):
        try:
            vb = int(raw_vram)
        except (TypeError, ValueError):
            vb = None
        if vb is not None and 0 <= vb < size_b:
            return True
    return False


def auto_ollama_num_ctx(
    *,
    show_max: int | None = None,
    window: int | None = None,
    loaded_ctx: int | None = None,
    window_source: str = "",
    vram_spilled: bool = False,
    vram_safe_ctx: int | None = None,
    learned_ctx: int | None = None,
) -> int:
    """Compute the VRAM-safe ``options.num_ctx`` for Ollama.

    Priority:
      1. User-pinned or measured window (``window_source`` in ``"pin"``,
         ``"measured"``);
      2. VRAM-spill guard (``size_vram < size``): NEVER ask for more than
         ``loaded_ctx`` (or :data:`DEFAULT_OLLAMA_NUM_CTX` when ``loaded_ctx``
         is unknown) to prevent 60->4 tok/s CPU offload cliffs;
      3. Active loaded ``/api/ps`` ``loaded_ctx`` (> 4,096) — preserves warm
         KV cache without forcing a reload;
      4. Cold / unloaded (or stuck at Ollama's silent 4,096 default): scale
         cleanly by model max (:data:`AUTO_LARGE_OLLAMA_NUM_CTX` = 131,072
         when ``>= 262_144``, :data:`AUTO_MEDIUM_OLLAMA_NUM_CTX` = 65,536
         when ``>= 131_072``, else :data:`DEFAULT_OLLAMA_NUM_CTX` = 32,768),
         clamped by ``show_max``, ``vram_safe_ctx`` if known, and
         ``learned_ctx``, floored at :data:`OLLAMA_MIN_NUM_CTX`.
    """
    source = str(window_source or "").strip().lower()
    win = _positive_int(window)
    loaded = _positive_int(loaded_ctx)
    s_max = _positive_int(show_max)
    v_safe = _positive_int(vram_safe_ctx)
    l_ctx = _positive_int(learned_ctx)

    if source in ("pin", "measured") and win is not None:
        chosen = win
    elif vram_spilled:
        if loaded is not None:
            chosen = loaded
        else:
            chosen = DEFAULT_OLLAMA_NUM_CTX
            if s_max is not None:
                chosen = min(chosen, s_max)
            elif win is not None and win > OLLAMA_SILENT_DEFAULT_CTX:
                chosen = min(chosen, win)
        if v_safe is not None:
            chosen = min(chosen, v_safe)
    elif loaded is not None and loaded > OLLAMA_SILENT_DEFAULT_CTX:
        chosen = loaded
    else:
        # Cold / unloaded or stuck at Ollama's silent 4,096 default.
        if s_max is not None:
            if (
                loaded is None
                and win is not None
                and win > OLLAMA_SILENT_DEFAULT_CTX
                and source in ("endpoint", "envelope", "proxy")
            ):
                model_max: int | None = min(win, s_max)
            else:
                model_max = s_max
        elif win is not None and win > OLLAMA_SILENT_DEFAULT_CTX:
            model_max = win
        else:
            model_max = None

        if model_max is None:
            chosen = DEFAULT_OLLAMA_NUM_CTX
        elif model_max >= 262_144:
            chosen = AUTO_LARGE_OLLAMA_NUM_CTX
        elif model_max >= 131_072:
            chosen = AUTO_MEDIUM_OLLAMA_NUM_CTX
        else:
            chosen = min(DEFAULT_OLLAMA_NUM_CTX, model_max)

        if s_max is not None:
            chosen = min(chosen, s_max)
        if v_safe is not None:
            chosen = min(chosen, v_safe)

    if source == "learned" and win is not None and win < chosen:
        chosen = win
    if l_ctx is not None and l_ctx < chosen:
        chosen = l_ctx
    return max(OLLAMA_MIN_NUM_CTX, chosen)


def _ollama_format(response_format: dict[str, Any] | None) -> Any:
    """Translate OpenAI ``response_format`` to Ollama's native ``format`` key."""
    if not isinstance(response_format, dict):
        return None
    kind = response_format.get("type")
    if kind == "json_object":
        return "json"
    if kind == "json_schema":
        js = response_format.get("json_schema")
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            return js["schema"]
        return "json"
    return None


def _ollama_telemetry(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract ``(usage, extra_telemetry)`` from an Ollama response payload."""
    prompt_tokens = _positive_int(data.get("prompt_eval_count")) or 0
    output_tokens = _positive_int(data.get("eval_count")) or 0
    prompt_ns = _positive_int(data.get("prompt_eval_duration"))
    eval_ns = _positive_int(data.get("eval_duration"))
    usage: dict[str, Any] = {
        "input_tokens": prompt_tokens,
        "output_tokens": output_tokens,
    }
    extra: dict[str, Any] = {}
    if prompt_ns:
        usage["prompt_eval_duration_ns"] = prompt_ns
        if prompt_tokens:
            extra["prefill_tok_s"] = round(prompt_tokens / (prompt_ns / 1e9), 2)
    if eval_ns:
        usage["eval_duration_ns"] = eval_ns
        if output_tokens:
            extra["decode_tok_s"] = round(output_tokens / (eval_ns / 1e9), 2)
    return usage, extra


def _parse_ollama_tool_calls_checked(
    raw_calls: Any, *, length_cut: bool = False
) -> tuple[list[ToolCall], bool, list[str]]:
    """Parse native Ollama ``message.tool_calls`` into
    ``(calls, form_repaired, cut_calls)`` (C10-B9). When *length_cut* is True
    (``done_reason == "length"``), any tool call whose arguments are missing or
    fail strict :func:`complete_arguments` is recorded in ``cut_calls`` rather
    than executed with truncated/empty arguments."""
    if not isinstance(raw_calls, list) or not raw_calls:
        return [], False, []
    from ...core.jsonish import loads_object, unwrap_arguments

    calls: list[ToolCall] = []
    cut_calls: list[str] = []
    repaired = False
    for idx, tc in enumerate(raw_calls):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw_args = fn.get("arguments")
        if length_cut and not isinstance(raw_args, dict):
            strict = complete_arguments(raw_args)
            if strict is None:
                cut_calls.append(name)
                continue
        args: dict[str, Any]
        if isinstance(raw_args, dict):
            args = unwrap_arguments(raw_args)
            if not isinstance(args, dict):
                args = {}
        elif isinstance(raw_args, str) and raw_args.strip():
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError:
                parsed = loads_object(raw_args)
                repaired = True
            if isinstance(parsed, dict):
                args = unwrap_arguments(parsed)
                if not isinstance(args, dict):
                    args = {}
            else:
                args = {}
                repaired = True
        else:
            args = {}
        call_id = str(tc.get("id") or f"ollama_call_{idx}")
        calls.append(ToolCall(id=call_id, name=name, arguments=args))
    return calls, repaired, cut_calls


def _parse_ollama_tool_calls(raw_calls: Any) -> tuple[list[ToolCall], bool]:
    """Parse native Ollama ``message.tool_calls`` into ``(calls, form_repaired)``."""
    calls, repaired, _cut = _parse_ollama_tool_calls_checked(raw_calls, length_cut=False)
    return calls, repaired


class OllamaAdapter(OpenAIAdapter):
    """Native Ollama ``/api/chat`` adapter with clean OpenAI-compat fallback."""

    provider = "ollama"

    def __init__(
        self,
        model: str = "llama3.1",
        *,
        api_key: str | None = None,
        credential: Callable[[], str | None] | None = None,
        http: Any = None,
        max_tokens: int = 4096,
        base_url: str | None = None,
        provider_name: str | None = None,
        reply_budget: Any = None,
        keep_alive: str | int = DEFAULT_OLLAMA_KEEP_ALIVE,
        num_ctx: int | None = None,
    ) -> None:
        OpenAIAdapter.__init__(
            self,
            model=model,
            api_key=api_key,
            credential=credential,
            http=http,
            max_tokens=max_tokens,
            base_url=base_url,
            provider_name=provider_name or "ollama",
            reply_budget=reply_budget,
        )
        self._keep_alive: str | int = keep_alive
        self._explicit_num_ctx: int | None = _positive_int(num_ctx)
        self._native_endpoint = _native_chat_url(base_url) if base_url else ""

    # -- context window planning --------------------------------------------
    def requested_num_ctx(self, *, facts: dict[str, Any] | None = None) -> int:
        """The ``options.num_ctx`` this adapter will ask Ollama for.

        Priority:
          1. Explicit ``num_ctx`` passed to the adapter constructor;
          2. User-pinned or measured window (``window_source`` in ``"pin"``,
             ``"measured"``);
          3. Active loaded ``/api/ps`` ``context_length`` when larger than
             Ollama's 4,096 silent default (preserves loaded KV cache without
             forcing a VRAM reload);
          4. Safe coding context budget (:data:`DEFAULT_OLLAMA_NUM_CTX`),
             clamped to probed ``/api/show`` ``max_model_len`` (or a known
             smaller window) so we never ask for more than the model supports.
        Narrowed by any server-taught refusal limit, floored at
        :data:`OLLAMA_MIN_NUM_CTX`. Never raises.
        """
        if self._explicit_num_ctx is not None:
            return max(OLLAMA_MIN_NUM_CTX, self._explicit_num_ctx)
        resolved_facts: dict[str, Any] = {}
        learned_ctx: int | None = None
        if isinstance(facts, dict):
            resolved_facts = dict(facts)
        elif self._reply_budget is not None:
            try:
                resolved_facts = self._reply_budget.facts(self.model) or {}
            except Exception:  # noqa: BLE001
                resolved_facts = {}
        if self._reply_budget is not None:
            try:
                from ..reply_budget import learned

                learned_ctx = _positive_int(learned(self._endpoint, self.model).get("context"))
            except Exception:  # noqa: BLE001
                learned_ctx = None

        source = str(resolved_facts.get("window_source") or "").strip().lower()
        win = _positive_int(resolved_facts.get("window"))
        loaded_ctx = _positive_int(resolved_facts.get("loaded_ctx"))
        show_max = _positive_int(resolved_facts.get("max_model_len"))
        vram_safe_ctx = _positive_int(resolved_facts.get("vram_safe_ctx"))
        spilled = _is_vram_spilled(resolved_facts)
        return auto_ollama_num_ctx(
            show_max=show_max,
            window=win,
            loaded_ctx=loaded_ctx,
            window_source=source,
            vram_spilled=spilled,
            vram_safe_ctx=vram_safe_ctx,
            learned_ctx=learned_ctx,
        )

    def _use_native(self) -> bool:
        if not self._native_endpoint:
            return False
        if self._should_memo_compat() and self._native_endpoint in _NO_NATIVE_CHAT_ENDPOINTS:
            return False
        return True

    # -- wire shaping -------------------------------------------------------
    @staticmethod
    def _to_ollama_messages(
        system: str,
        messages: list[LLMMessage],
        *,
        replay_thinking: bool = True,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})
        # Replay interleaved `thinking` ONLY on assistant tool-calling turns
        # within the active user turn (after the final `role="user"` message)
        # so prior-turn thinking is stripped on user-turn rollover to save KV.
        last_user_idx = -1
        for idx, m in enumerate(messages):
            if m.role == "user":
                last_user_idx = idx
        for idx, m in enumerate(messages):
            if m.role == "tool":
                entry: dict[str, Any] = {"role": "tool", "content": m.content}
                if m.name:
                    entry["tool_name"] = m.name
                out.append(entry)
            elif m.role == "assistant" and m.tool_calls:
                asst_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": m.content or "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": tc.name,
                                "arguments": (
                                    tc.arguments
                                    if isinstance(tc.arguments, dict)
                                    else {}
                                ),
                            }
                        }
                        for tc in m.tool_calls
                    ],
                }
                if replay_thinking and idx > last_user_idx:
                    replayed = _extract_replayed_thinking(m)
                    if replayed:
                        asst_entry["thinking"] = replayed
                out.append(asst_entry)
            elif m.role == "user" and m.images:
                imgs = [
                    str(img["data_b64"])
                    for img in m.images
                    if isinstance(img, dict) and img.get("data_b64")
                ]
                msg: dict[str, Any] = {"role": "user", "content": m.content}
                if imgs:
                    msg["images"] = imgs
                out.append(msg)
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    def _build_native_body(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        stream: bool,
        response_format: dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        replay_thinking = (self._native_endpoint, self.model) not in _NO_REPLAY_THINKING_MODELS
        wire = self._to_ollama_messages(
            system, messages, replay_thinking=replay_thinking
        )
        tools_wire = self._to_openai_tools(tools) if tools else None
        num_ctx = self.requested_num_ctx()
        limit, _raw = self._reply_limit(wire, tools_wire, stream=stream)
        # Never ask num_predict >= num_ctx (leaves zero room for prompt).
        if limit >= num_ctx:
            limit = max(256, num_ctx // 2)
        options: dict[str, Any] = {
            "num_ctx": num_ctx,
            "num_predict": limit,
        }
        if isinstance(sampling, dict) and sampling:
            for k, raw_v in sampling.items():
                if k not in _OLLAMA_SAMPLING_KEYS:
                    continue
                val = _finite_number(raw_v)
                if val is not None:
                    options[k] = val
        body: dict[str, Any] = {
            "model": self.model,
            "messages": wire,
            "stream": stream,
            "keep_alive": self._keep_alive,
            "options": options,
        }
        if tools_wire:
            body["tools"] = tools_wire
        fmt = format if format is not None else _ollama_format(response_format)
        if fmt is not None and (self._native_endpoint, self.model) not in _NO_FORMAT_MODELS:
            body["format"] = fmt
        think_val = _map_think_value(self.model, think=think, reasoning=reasoning)
        if think_val is not None and (self._native_endpoint, self.model) not in _NO_THINK_MODELS:
            body["think"] = think_val
        if extra_body:
            for k, v in extra_body.items():
                if k == "options" and isinstance(v, dict):
                    body["options"] = {**body["options"], **v}
                else:
                    body[k] = v
        return body, num_ctx, limit

    async def prewarm_prefix(
        self,
        *,
        system: str,
        tools: list[dict[str, Any]] | None = None,
        prefix_hash: str = "",
        slot_id: int | None = None,
    ) -> bool:
        """Speculatively warm Ollama's VRAM + KV cache for ``system`` + ``tools``
        via native ``/api/chat`` (1-token prefill with ``keep_alive`` and
        ``requested_num_ctx()``), falling back to OpenAI-compat on 404/405.

        Bounded, single-flight, idempotent (60 s cooldown), strictly no-op
        returning ``False`` for cloud/mock endpoints or while an active local
        turn holds the GPU. Never raises."""
        if not system and not tools:
            return False
        if not self._use_native():
            return await super().prewarm_prefix(
                system=system, tools=tools, prefix_hash=prefix_hash, slot_id=slot_id
            )
        if not self._can_prewarm(self._native_endpoint):
            return False
        key = (self._native_endpoint, self.model, _prewarm_hash(system, tools, prefix_hash), None)
        if not _claim_prewarm(key):
            return False
        succeeded = False
        fallback_compat = False
        try:
            if not self._can_prewarm(self._native_endpoint):
                return False
            key_val = await asyncio.to_thread(self._resolve_key)
            await self._preflight_endpoint(key_val, url=self._native_endpoint)
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if key_val:
                headers["Authorization"] = f"Bearer {key_val}"
            wire: list[dict[str, Any]] = []
            if system:
                wire.append({"role": "system", "content": system})
            else:
                wire.append({"role": "user", "content": " "})
            body: dict[str, Any] = {
                "model": self.model,
                "messages": wire,
                "stream": False,
                "keep_alive": self._keep_alive,
                "options": {
                    "num_ctx": self.requested_num_ctx(),
                    "num_predict": 1,
                },
            }
            if tools:
                body["tools"] = self._to_openai_tools(tools)
            think_val = _map_think_value(self.model, think=False)
            if think_val is not None and (self._native_endpoint, self.model) not in _NO_THINK_MODELS:
                body["think"] = think_val
            resp = await asyncio.wait_for(
                self._client().post(self._native_endpoint, headers=headers, json=body),
                timeout=PREWARM_TIMEOUT_S,
            )
            status = getattr(resp, "status_code", 200)
            if status == 404 and _is_missing_model_404(resp, _error_detail(resp)):
                # Model-not-found on native /api/chat: never poison endpoint compat.
                succeeded = False
            elif status in (404, 405):
                if self._should_memo_compat():
                    _NO_NATIVE_CHAT_ENDPOINTS.add(self._native_endpoint)
                fallback_compat = True
            elif status == 400 and "think" in body and _rejects_think(_error_detail(resp)):
                if self._should_memo_compat():
                    _NO_THINK_MODELS.add((self._native_endpoint, self.model))
                body = {k: v for k, v in body.items() if k != "think"}
                resp = await asyncio.wait_for(
                    self._client().post(self._native_endpoint, headers=headers, json=body),
                    timeout=PREWARM_TIMEOUT_S,
                )
                status = getattr(resp, "status_code", 200)
                succeeded = 200 <= int(status or 0) < 300
            else:
                succeeded = 200 <= int(status or 0) < 300
        except Exception:  # noqa: BLE001 — speculative warm-up never raises
            return False
        finally:
            _finish_prewarm(key, succeeded)
        if fallback_compat:
            return await super().prewarm_prefix(
                system=system, tools=tools, prefix_hash=prefix_hash, slot_id=slot_id
            )
        return succeeded

    def _parse_ollama(
        self, data: dict[str, Any], *, num_ctx: int, limit: int, repetition_aborted: bool = False
    ) -> LLMResponse:
        msg = data.get("message") if isinstance(data.get("message"), dict) else {}
        text = str(msg.get("content") or "")
        thinking = str(msg.get("thinking") or "")
        done_reason = str(data.get("done_reason") or "").strip().lower()
        length_cut = done_reason == "length"
        calls, repaired, cut_calls = _parse_ollama_tool_calls_checked(
            msg.get("tool_calls"), length_cut=length_cut
        )
        if cut_calls or length_cut:
            finish = "max_tokens"
        elif calls:
            finish = "tool_use"
        else:
            finish = "stop"
        usage, telemetry = _ollama_telemetry(data)
        extra: dict[str, Any] = {**telemetry, "num_ctx": num_ctx, "max_tokens": limit}
        if repetition_aborted:
            extra["repetition_aborted"] = True
        raw_blocks: list[dict[str, Any]] = (
            [{"type": _OLLAMA_THINKING_BLOCK, "thinking": thinking}]
            if (thinking and calls)
            else []
        )
        return LLMResponse(
            text=text,
            tool_calls=calls,
            finish_reason=finish,
            usage=usage,
            raw_blocks=raw_blocks,
            thinking=thinking,
            cut_calls=cut_calls,
            extra=extra,
            form_repaired=repaired,
        )

    # -- complete -----------------------------------------------------------
    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        with self._own_work():
            if not self._use_native():
                compat_rf = (
                    response_format
                    if response_format is not None
                    else _format_to_openai_response_format(format)
                )
                return await super()._complete_once(
                    system=system,
                    messages=messages,
                    tools=tools,
                    response_format=compat_rf,
                    tool_choice=tool_choice,
                    extra_body=extra_body,
                    reasoning=reasoning,
                    think=think,
                    sampling=sampling,
                    slot_id=slot_id,
                )
            return await self._complete_native(
                system=system,
                messages=messages,
                tools=tools,
                response_format=response_format,
                tool_choice=tool_choice,
                extra_body=extra_body,
                reasoning=reasoning,
                think=think,
                sampling=sampling,
                slot_id=slot_id,
                format=format,
            )

    async def _complete_native(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        key = await asyncio.to_thread(self._resolve_key)
        await self._preflight_endpoint(key, url=self._native_endpoint)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        body, num_ctx, limit = self._build_native_body(
            system=system,
            messages=messages,
            tools=tools,
            stream=False,
            response_format=response_format,
            extra_body=extra_body,
            reasoning=reasoning,
            think=think,
            sampling=sampling,
            format=format,
        )
        complete_kw = self._complete_kw()
        think_retried = False
        replay_retried = False
        fmt_retries = 0
        resp: Any = None
        status = 200
        for _ in range(5):
            resp = await self._client().post(
                self._native_endpoint,
                headers=headers,
                json=body,
                **complete_kw,
            )
            status = getattr(resp, "status_code", 200)
            if status in (404, 405):
                detail_404 = _error_detail(resp)
                if status == 404 and _is_missing_model_404(resp, detail_404):
                    raise provider_error_from_response(self.provider, resp, detail_404)
                if self._should_memo_compat():
                    _NO_NATIVE_CHAT_ENDPOINTS.add(self._native_endpoint)
                compat_rf = (
                    response_format
                    if response_format is not None
                    else _format_to_openai_response_format(format)
                )
                return await super()._complete_once(
                    system=system,
                    messages=messages,
                    tools=tools,
                    response_format=compat_rf,
                    tool_choice=tool_choice,
                    extra_body=extra_body,
                    reasoning=reasoning,
                    think=think,
                    sampling=sampling,
                    slot_id=slot_id,
                )
            if status != 400:
                break
            detail_short = _error_detail(resp)
            if (
                not replay_retried
                and any(isinstance(m, dict) and "thinking" in m for m in body.get("messages") or ())
                and _rejects_message_thinking(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_REPLAY_THINKING_MODELS.add((self._native_endpoint, self.model))
                body = _strip_message_thinking(body)
                replay_retried = True
                continue
            if not think_retried and "think" in body and _rejects_think(detail_short):
                if self._should_memo_compat():
                    _NO_THINK_MODELS.add((self._native_endpoint, self.model))
                body = {k: v for k, v in body.items() if k != "think"}
                think_retried = True
                continue
            if fmt_retries < 2 and "format" in body and _rejects_format(detail_short):
                fmt_retries += 1
                body, removed = _downgrade_ollama_format(body)
                if removed and self._should_memo_compat():
                    _NO_FORMAT_MODELS.add((self._native_endpoint, self.model))
                continue
            break
        if status >= 400:
            raise provider_error_from_response(self.provider, resp, _error_detail(resp))
        try:
            data = resp.json()
        except ValueError as exc:
            from ...detections.redact import mask as redact_mask

            raw_snippet = (getattr(resp, "text", "") or "").strip().replace("\n", " ")[:200]
            snippet = redact_mask(scrub_sent_credentials(raw_snippet, resp))
            raise ProviderError(
                f"{self.provider}: non-JSON HTTP {status} response"
                + (f": {snippet}" if snippet else ""),
                status_code=502,
                transient=True,
            ) from exc
        if isinstance(data, dict) and data.get("error"):
            detail = scrub_sent_credentials(str(data["error"])[:500], resp)
            raise ProviderError(
                f"{self.provider}: {detail}",
                status_code=502,
            )
        return self._parse_ollama(data if isinstance(data, dict) else {}, num_ctx=num_ctx, limit=limit)

    # -- stream -------------------------------------------------------------
    async def stream(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        with self._own_work():
            if not self._use_native():
                compat_rf = (
                    response_format
                    if response_format is not None
                    else _format_to_openai_response_format(format)
                )
                async with contextlib.aclosing(
                    super()._stream_once(
                        system=system,
                        messages=messages,
                        tools=tools,
                        response_format=compat_rf,
                        tool_choice=tool_choice,
                        extra_body=extra_body,
                        reasoning=reasoning,
                        think=think,
                        sampling=sampling,
                        slot_id=slot_id,
                    )
                ) as frames:
                    async for frame in frames:
                        yield frame
                return
            async with contextlib.aclosing(
                self._stream_native(
                    system=system,
                    messages=messages,
                    tools=tools,
                    response_format=response_format,
                    tool_choice=tool_choice,
                    extra_body=extra_body,
                    reasoning=reasoning,
                    think=think,
                    sampling=sampling,
                    slot_id=slot_id,
                    format=format,
                )
            ) as frames:
                async for frame in frames:
                    yield frame

    async def _stream_native(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
        format: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        key = await asyncio.to_thread(self._resolve_key)
        await self._preflight_endpoint(key, url=self._native_endpoint)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        body, num_ctx, limit = self._build_native_body(
            system=system,
            messages=messages,
            tools=tools,
            stream=True,
            response_format=response_format,
            extra_body=extra_body,
            reasoning=reasoning,
            think=think,
            sampling=sampling,
            format=format,
        )
        attempts: list[dict[str, Any]] = [body]
        fallback_compat = False
        think_retried = False
        replay_retried = False
        fmt_retries = 0
        idx = 0
        while idx < len(attempts):
            attempt_body = attempts[idx]
            async with self._client().stream(
                "POST",
                self._native_endpoint,
                headers=headers,
                json=attempt_body,
                **self._stream_kw(),
            ) as resp:
                status = getattr(resp, "status_code", 200)
                if status in (404, 405):
                    from .openai import _read_bounded_error_body

                    await _read_bounded_error_body(resp)
                    detail_404 = _error_detail(resp)
                    if status == 404 and _is_missing_model_404(resp, detail_404):
                        raise provider_error_from_response(self.provider, resp, detail_404)
                    if self._should_memo_compat():
                        _NO_NATIVE_CHAT_ENDPOINTS.add(self._native_endpoint)
                    fallback_compat = True
                    break
                if status >= 400:
                    from .openai import _read_bounded_error_body

                    await _read_bounded_error_body(resp)
                    detail = _error_detail(resp)
                    if (
                        status == 400
                        and not replay_retried
                        and any(
                            isinstance(m, dict) and "thinking" in m
                            for m in attempt_body.get("messages") or ()
                        )
                        and _rejects_message_thinking(detail)
                    ):
                        if self._should_memo_compat():
                            _NO_REPLAY_THINKING_MODELS.add((self._native_endpoint, self.model))
                        replay_retried = True
                        attempts.append(_strip_message_thinking(attempt_body))
                        idx += 1
                        continue
                    if (
                        status == 400
                        and "think" in attempt_body
                        and not think_retried
                        and _rejects_think(detail)
                    ):
                        if self._should_memo_compat():
                            _NO_THINK_MODELS.add((self._native_endpoint, self.model))
                        think_retried = True
                        attempts.append({k: v for k, v in attempt_body.items() if k != "think"})
                        idx += 1
                        continue
                    if (
                        status == 400
                        and "format" in attempt_body
                        and fmt_retries < 2
                        and _rejects_format(detail)
                    ):
                        fmt_retries += 1
                        next_body, removed = _downgrade_ollama_format(attempt_body)
                        if removed and self._should_memo_compat():
                            _NO_FORMAT_MODELS.add((self._native_endpoint, self.model))
                        attempts.append(next_body)
                        idx += 1
                        continue
                    raise provider_error_from_response(self.provider, resp, detail)
                async for frame in self._consume_ollama_stream(resp, num_ctx=num_ctx, limit=limit):
                    yield frame
                return
        if fallback_compat:
            compat_rf = (
                response_format
                if response_format is not None
                else _format_to_openai_response_format(format)
            )
            async for frame in super()._stream_once(
                system=system,
                messages=messages,
                tools=tools,
                response_format=compat_rf,
                tool_choice=tool_choice,
                extra_body=extra_body,
                reasoning=reasoning,
                think=think,
                sampling=sampling,
                slot_id=slot_id,
            ):
                yield frame

    async def _consume_ollama_stream(
        self, resp: Any, *, num_ctx: int, limit: int
    ) -> AsyncIterator[dict[str, Any]]:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        raw_tool_calls: list[dict[str, Any]] = []
        final_meta: dict[str, Any] = {}
        text_loop = StreamRepetitionDetector()
        think_loop = StreamRepetitionDetector(
            min_total_chars=StreamRepetitionDetector.THINKING_LOOP_MIN_CHARS
        )
        repetition_aborted = False
        saw_done = False

        async for line in resp.aiter_lines():
            s = line.strip()
            if not s:
                continue
            try:
                chunk = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                detail = scrub_sent_credentials(str(chunk["error"])[:500], resp)
                raise ProviderError(
                    f"{self.provider}: {detail}",
                    status_code=502,
                )
            msg = chunk.get("message") if isinstance(chunk.get("message"), dict) else {}
            thinking_piece = msg.get("thinking")
            if isinstance(thinking_piece, str) and thinking_piece:
                if think_loop.feed(thinking_piece):
                    repetition_aborted = True
                    break
                thinking_parts.append(thinking_piece)
                yield {"type": "thinking", "text": thinking_piece}
            content_piece = msg.get("content")
            if isinstance(content_piece, str) and content_piece:
                if text_loop.feed(content_piece):
                    repetition_aborted = True
                    break
                text_parts.append(content_piece)
                yield {"type": "text", "text": content_piece}
            tc_list = msg.get("tool_calls")
            if isinstance(tc_list, list) and tc_list:
                raw_tool_calls.extend(tc for tc in tc_list if isinstance(tc, dict))
            if chunk.get("done"):
                saw_done = True
                final_meta = chunk

        if not saw_done and not repetition_aborted:
            import httpx

            raise httpx.RemoteProtocolError(
                f"{self.provider}: stream ended before the server reported done"
            )

        aggregate: dict[str, Any] = {
            **final_meta,
            "message": {
                "role": "assistant",
                "content": "".join(text_parts),
                "thinking": "".join(thinking_parts),
                "tool_calls": raw_tool_calls,
            },
        }
        if repetition_aborted:
            aggregate["done_reason"] = "stop"
        final = self._parse_ollama(
            aggregate, num_ctx=num_ctx, limit=limit, repetition_aborted=repetition_aborted
        )
        yield {"type": "final", "response": final}
