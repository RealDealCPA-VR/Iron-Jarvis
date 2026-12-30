"""OpenAI adapter (§5 API-provider class).

Talks to the Chat Completions API (``/v1/chat/completions``) over raw ``httpx``
— no ``openai`` SDK dependency. The credential is resolved lazily at call time
from an explicit ``api_key`` or a ``credential()`` callable (so the Provider
Manager can hand it a closure over the Secrets Manager). The async HTTP client
is injectable so the test suite stays fully offline.

CHATGPT-BACKEND MODE: a ChatGPT-account OAuth token (a JWT, not an ``sk-`` key)
is NOT accepted by api.openai.com. When the resolved credential is such a
token, requests route to the Codex backend instead —
``https://chatgpt.com/backend-api/codex/responses`` (Responses API shape, SSE
stream, ``chatgpt-account-id`` header from the token's JWT claim) — so a
subscription-only account (no API organization) still runs real inference,
billed to the ChatGPT plan. Only codex-capable models are served there;
incompatible models are mapped to a codex default.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import math
import os
import re
import threading
import time
from collections.abc import AsyncIterator
from typing import Any, Callable
from urllib.parse import urlsplit

from .base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ProviderRefusal,
    StreamRepetitionDetector,
    ToolCall,
    complete_arguments,
    provider_error_from_response,
    scrub_sent_credentials,
    unterminated_arguments,
)

_ENDPOINT = "https://api.openai.com/v1/chat/completions"

#: The Codex backend serving ChatGPT-subscription inference (Responses API).
_CHATGPT_ENDPOINT = "https://chatgpt.com/backend-api/codex/responses"

#: Models the Codex backend serves; anything else maps to the default below.
_CHATGPT_MODEL_PREFIXES = ("gpt-5", "codex")
#: OpenAI PROGRESSIVELY RETIRES model ids from the ChatGPT-account backend
#: (gpt-5-codex, gpt-5.1*, codex-mini-latest… all now 400 "not supported").
#: Verified live 2026-07: "gpt-5.5" is served. On a "model is not supported"
#: 400 we ladder through the candidates below and CACHE the winner, so the next
#: retirement degrades gracefully instead of bricking the provider.
_CHATGPT_DEFAULT_MODEL = "gpt-5.5"
_CHATGPT_FALLBACK_MODELS = ("gpt-5.5", "gpt-5.5-codex", "gpt-5.6", "gpt-5.4")
#: Cross-instance cache: model ids the backend has REJECTED this process-life,
#: and the last id that actually worked (adapters are rebuilt per request).
_CHATGPT_REJECTED: set[str] = set()
_CHATGPT_KNOWN_GOOD: list[str] = []

#: The chat-completions token-limit field. api.openai.com REJECTS ``max_tokens``
#: for the reasoning families (o-series, gpt-5…) with a permanent 400
#: ("Unsupported parameter: 'max_tokens' … use 'max_completion_tokens' instead"),
#: while OpenAI-compatible LOCAL servers accept (or ignore) ``max_tokens`` and
#: often do NOT know the newer name. A hardcoded model list would rot exactly
#: like the retired ChatGPT ids above, so the swap is ERROR-DRIVEN: send
#: ``max_tokens``, and if THAT server says it wants the other name, retry once
#: with the field renamed and remember the endpoint+model for the process life
#: (adapters are rebuilt per request).
_MAX_TOKENS_FIELD = "max_tokens"
_COMPLETION_TOKENS_FIELD = "max_completion_tokens"
#: v1.263.0: the chat-completions spelling of the reasoning level (OpenAI's
#: o-series / gpt-5, and the OpenAI-compatible servers that adopted it).
_REASONING_FIELD = "reasoning_effort"
#: v1.795.0: local OpenAI-compatible engines (vLLM, oMLX, TensorFold, Strata,
#: llama.cpp, LM Studio) disable per-request chain-of-thought on utility calls
#: via ``chat_template_kwargs: {"enable_thinking": false}``.
_CHAT_TEMPLATE_KWARGS_FIELD = "chat_template_kwargs"


def _rejects_reasoning(detail: str) -> bool:
    """True when a 400 body is the server refusing the reasoning parameter."""
    low = (detail or "").lower()
    return _REASONING_FIELD in low or ("reasoning" in low and "unsupported" in low)


def _rejects_chat_template_kwargs(detail: str) -> bool:
    """True when a 400 body is the server refusing ``chat_template_kwargs``
    or ``enable_thinking`` (e.g. an older server or strict Pydantic schema)."""
    low = (detail or "").lower()
    if _CHAT_TEMPLATE_KWARGS_FIELD in low or "enable_thinking" in low:
        return True
    if "chat_template" in low and any(
        w in low
        for w in (
            "unknown",
            "unsupported",
            "extra",
            "forbidden",
            "not permitted",
            "unexpected",
            "unrecognized",
            "invalid",
        )
    ):
        return True
    return False


def _strip_enable_thinking(body: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``body`` with our injected ``enable_thinking`` removed.

    Preserves any other caller-supplied keys inside ``chat_template_kwargs``;
    drops the ``chat_template_kwargs`` key entirely when nothing else remains.
    """
    out = dict(body)
    ctk = out.get(_CHAT_TEMPLATE_KWARGS_FIELD)
    if isinstance(ctk, dict):
        rest = {k: v for k, v in ctk.items() if k != "enable_thinking"}
        if rest:
            out[_CHAT_TEMPLATE_KWARGS_FIELD] = rest
        else:
            out.pop(_CHAT_TEMPLATE_KWARGS_FIELD, None)
    return out


_TIMING_KEYS = (
    "prompt_per_second",
    "predicted_per_second",
    "cache_n",
    "prompt_n",
    "predicted_n",
    "prompt_ms",
    "predicted_ms",
)
_STATS_KEYS = (
    "tokens_per_second",
    "time_to_first_token",
    "generation_time",
    "prompt_tokens_per_second",
    "decode_tokens_per_second",
)


def _finite_number(val: Any) -> int | float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    return val


def _extract_engine_timings(data: Any) -> dict[str, Any] | None:
    """Capture optional local-engine throughput/cache timings from llama.cpp
    (top-level ``timings``) or LM Studio / OpenAI-compat (top-level ``stats``)
    into ``response.extra["timings"]``, without modifying ``usage`` or
    fabricating zeros."""
    if not isinstance(data, dict):
        return None
    out: dict[str, Any] = {}
    timings = data.get("timings")
    if isinstance(timings, dict):
        for k in _TIMING_KEYS:
            v = _finite_number(timings.get(k))
            if v is not None:
                out[k] = v
    stats = data.get("stats")
    if isinstance(stats, dict):
        for k in _STATS_KEYS:
            v = _finite_number(stats.get(k))
            if v is not None:
                out.setdefault(k, v)
    return out or None


_COMPLETION_TOKENS_MODELS: set[tuple[str, str]] = set()
#: Process-level memos for non-hosted OpenAI-compatible servers that reject
#: ``stream_options``, ``reasoning_effort``, or ``chat_template_kwargs`` with
#: 400, avoiding a wasted 400 round-trip on every subsequent turn.
_NO_STREAM_OPTIONS_ENDPOINTS: set[str] = set()
_NO_REASONING_MODELS: set[tuple[str, str]] = set()
_NO_CHAT_TEMPLATE_KWARGS_MODELS: set[tuple[str, str]] = set()
#: Process-level memos for strict OpenAI-compat gateways that 400 on ``min_p``,
#: llama.cpp ``id_slot``/``cache_prompt``, or ``response_format``.
_NO_MIN_P_MODELS: set[tuple[str, str]] = set()
_NO_SLOT_MODELS: set[tuple[str, str]] = set()
_NO_RESPONSE_FORMAT_MODELS: set[tuple[str, str]] = set()
_NO_REPLAY_REASONING_MODELS: set[tuple[str, str]] = set()

#: Raw-block marker carrying interleaved ``reasoning_content`` across rounds of
#: the SAME tool-calling turn (matching Anthropic's ``raw_blocks`` contract:
#: replayed only inside an active tool loop, never persisted to chat history).
_OPENAI_REASONING_BLOCK = "openai_reasoning_content"

_REPLAY_REASONING_RE = re.compile(
    r"deepseek|glm[-_]?4\.[567]|glm[-_]?5|qwen[-_]?[34]|qwq|kimi-k2|gemma[-_]?4|gpt[-_]?oss|[-_]thinking",
    re.I,
)


def _is_deepseek_model(model: str) -> bool:
    return "deepseek" in str(model or "").lower()


def _replays_reasoning_content(model: str) -> bool:
    """True for reasoning/agentic families whose tool-call chat templates expect
    (or benefit from KV-cache-preserving) ``reasoning_content`` replayed on
    assistant ``tool_calls`` turns within an active tool loop (DeepSeek V3/V4/R1,
    GLM-4.5+/GLM-5 Preserved Thinking, Qwen3/Qwen4/QwQ, Kimi-K2, Gemma 4,
    gpt-oss)."""
    return bool(_REPLAY_REASONING_RE.search(str(model or "")))


def _rejects_reasoning_content(detail: str) -> bool:
    """True only when a 400 body explicitly rejects ``reasoning_content`` as an
    unknown/unsupported/extra field — NEVER when the server (e.g. DeepSeek)
    reports ``reasoning_content`` as *missing* or *required* (C16-B6)."""
    low = (detail or "").lower()
    if "reasoning_content" not in low:
        return False
    if any(
        w in low
        for w in (
            "missing",
            "required",
            "must provide",
            "must include",
            "must contain",
        )
    ):
        return False
    return any(
        w in low
        for w in (
            "unknown",
            "unexpected",
            "extra",
            "unrecognized",
            "unsupported",
            "not allowed",
            "not permitted",
            "forbidden",
            "additional properties",
            "invalid field",
            "invalid parameter",
            "does not support",
            "disallowed",
        )
    )


def _strip_message_reasoning_content(body: dict[str, Any]) -> dict[str, Any]:
    msgs = body.get("messages")
    if not isinstance(msgs, list):
        return body
    cleaned = [
        {k: v for k, v in m.items() if k != "reasoning_content"}
        if isinstance(m, dict) and "reasoning_content" in m
        else m
        for m in msgs
    ]
    return {**body, "messages": cleaned}

#: Sampling parameters forwarded when a caller supplies ``sampling={...}``.
_SAMPLING_KEYS: frozenset[str] = frozenset({
    "temperature",
    "top_p",
    "min_p",
    "top_k",
    "presence_penalty",
    "frequency_penalty",
    "seed",
})
#: Engine kinds known NOT to speak llama.cpp's ``id_slot`` / ``cache_prompt``.
_NON_LLAMACPP_SLOT_KINDS: frozenset[str] = frozenset({
    "vllm",
    "omlx",
    "tensorfold",
    "strata",
    "ollama",
    "lmstudio",
    "litellm",
})

#: Pre-warm cooldown per ``(endpoint, model, prefix_hash, slot_id)`` and hard
#: request timeout so speculative KV warm-ups stay bounded and idempotent.
PREWARM_COOLDOWN_S = 60.0
PREWARM_TIMEOUT_S = 10.0
_PREWARM_MAX_ENTRIES = 256
_PREWARM_LOCK = threading.Lock()
_PREWARM_LAST: dict[tuple[str, str, str, int | None], float] = {}
_PREWARM_INFLIGHT: set[tuple[str, str, str, int | None]] = set()
_PREWARM_CLOCK: Callable[[], float] = time.monotonic


def reset_prewarm_for_tests() -> None:
    """Forget pre-warm cooldown and in-flight state (tests only)."""
    with _PREWARM_LOCK:
        _PREWARM_LAST.clear()
        _PREWARM_INFLIGHT.clear()


def _prewarm_hash(
    system: str, tools: list[dict[str, Any]] | None, prefix_hash: str
) -> str:
    given = str(prefix_hash or "").strip()
    if given:
        return given
    h = hashlib.sha256()
    h.update((system or "").encode("utf-8", errors="replace"))
    h.update(b"\x00")
    if tools:
        h.update(
            json.dumps(tools, sort_keys=True, separators=(",", ":"), default=str).encode(
                "utf-8", errors="replace"
            )
        )
    return h.hexdigest()[:24]


def _claim_prewarm(key: tuple[str, str, str, int | None]) -> bool:
    """Single-flight + cooldown gate for :meth:`OpenAIAdapter.prewarm_prefix`."""
    now = _PREWARM_CLOCK()
    with _PREWARM_LOCK:
        if key in _PREWARM_INFLIGHT:
            return False
        last = _PREWARM_LAST.get(key)
        if last is not None and (now - last) < PREWARM_COOLDOWN_S:
            return False
        _PREWARM_INFLIGHT.add(key)
        return True


def _finish_prewarm(key: tuple[str, str, str, int | None], succeeded: bool) -> None:
    now = _PREWARM_CLOCK()
    with _PREWARM_LOCK:
        _PREWARM_INFLIGHT.discard(key)
        if succeeded:
            if len(_PREWARM_LAST) >= _PREWARM_MAX_ENTRIES:
                _PREWARM_LAST.clear()
            _PREWARM_LAST[key] = now


def _rejects_min_p(detail: str) -> bool:
    """True when a 400 body is the server refusing ``min_p``."""
    low = (detail or "").lower()
    if "min_p" not in low:
        return False
    return any(
        w in low
        for w in (
            "unknown",
            "unsupported",
            "extra",
            "forbidden",
            "not permitted",
            "unexpected",
            "unrecognized",
            "invalid",
            "not allowed",
            "additional properties",
            "parameter",
            "field",
            "argument",
        )
    )


def _rejects_slot_fields(detail: str) -> bool:
    """True when a 400 body is the server refusing ``id_slot`` or ``cache_prompt``."""
    low = (detail or "").lower()
    return "id_slot" in low or "cache_prompt" in low


def _rejects_response_format(detail: str) -> bool:
    """True when a 400 body is a local server refusing ``response_format``."""
    low = (detail or "").lower()
    if not any(k in low for k in ("response_format", "json_object", "json_schema")):
        return False
    return any(
        w in low
        for w in (
            "unknown",
            "unsupported",
            "extra",
            "forbidden",
            "not permitted",
            "unexpected",
            "unrecognized",
            "invalid",
            "not supported",
            "does not support",
            "cannot",
            "grammar",
            "schema",
        )
    )


def _strip_slot_fields(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in ("id_slot", "cache_prompt")}


def _downgrade_response_format(body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Step down ``response_format`` on a local 400: ``json_schema`` ->
    ``json_object``, ``json_object`` -> removed. Returns ``(new_body, removed)``."""
    out = dict(body)
    rf = out.get("response_format")
    if isinstance(rf, dict) and rf.get("type") == "json_schema":
        out["response_format"] = {"type": "json_object"}
        return out, False
    out.pop("response_format", None)
    return out, True


def _wants_completion_tokens(detail: str) -> bool:
    """True when a 400 body is the 'use max_completion_tokens instead' error.

    v1.387.0: NOT a length refusal that merely names both fields — newer vLLM
    words "the budget does not fit" as "'max_tokens' or
    'max_completion_tokens' is too large: … maximum context length is …". Read
    as a field-name error, it renamed the field (remembered for the process)
    and resent the SAME oversized budget; it is the reply budget's retry
    (``providers.reply_budget``) that answers it."""
    low = (detail or "").lower()
    if _COMPLETION_TOKENS_FIELD not in low:
        return False
    return "maximum context length" not in low and "too large" not in low


def _swap_token_limit(body: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``body`` with ``max_tokens`` renamed to ``max_completion_tokens``."""
    out = dict(body)
    if _MAX_TOKENS_FIELD in out:
        out[_COMPLETION_TOKENS_FIELD] = out.pop(_MAX_TOKENS_FIELD)
    return out


def _is_chatgpt_token(credential: str) -> bool:
    """True when the credential is a ChatGPT OAuth JWT (not an sk- API key)."""
    return not credential.startswith("sk-") and credential.count(".") == 2


def _jwt_claims(token: str) -> dict:
    """Decode a JWT payload WITHOUT verification (transport-trusted, local)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — a malformed token just yields no claims
        return {}


def _chatgpt_account_id(token: str) -> str:
    """The ``chatgpt_account_id`` claim the Codex backend requires as a header."""
    claim = _jwt_claims(token).get("https://api.openai.com/auth")
    if isinstance(claim, dict):
        return str(claim.get("chatgpt_account_id") or "")
    return ""


def _responses_sse_error(
    provider: str, err: Any, resp: Any = None
) -> ProviderError:
    """Map a Responses-API ``response.failed`` or top-level ``error`` SSE
    payload to a typed :class:`ProviderError` with accurate HTTP status and
    transient classification so router retry/failover and ``failure_words``
    handle mid-stream failures cleanly (C12-B12)."""
    code_str = ""
    err_type = ""
    msg = ""
    status: int | None = None
    if isinstance(err, dict):
        inner = err.get("error") if isinstance(err.get("error"), dict) else err
        code_raw = inner.get("code")
        type_raw = inner.get("type")
        msg_raw = inner.get("message")
        code_str = str(code_raw or "").strip()
        err_type = str(type_raw or "").strip()
        msg = str(msg_raw or "").strip()
        for candidate in (inner.get("status"), inner.get("status_code"), code_raw):
            try:
                num = int(str(candidate or "").strip())
            except (TypeError, ValueError):
                num = 0
            if 400 <= num <= 599:
                status = num
                break
        if not msg and isinstance(err.get("error"), str):
            msg = err["error"].strip()
    elif isinstance(err, str):
        msg = err.strip()
    tag = f"{code_str} {err_type}".lower()
    if status is None:
        if any(k in tag for k in ("rate_limit", "too_many_requests")):
            status = 429
        elif any(
            k in tag
            for k in (
                "server_error",
                "overloaded",
                "service_unavailable",
                "unavailable",
                "internal_error",
                "internal_server_error",
                "timeout",
                "bad_gateway",
                "gateway_timeout",
            )
        ):
            status = 503
        elif any(k in tag for k in ("invalid_api_key", "authentication", "unauthorized", "token_expired")):
            status = 401
        elif any(k in tag for k in ("permission", "forbidden")):
            status = 403
        elif any(k in tag for k in ("insufficient_quota", "billing_hard_limit")):
            status = 402
        elif any(k in tag for k in ("not_found", "model_not_found")):
            status = 404
        elif code_str or (err_type and err_type.lower() != "error"):
            status = 400
        else:
            status = 502
    label = code_str or (err_type if err_type.lower() != "error" else "")
    detail = f"{label}: {msg}" if (label and msg and label.lower() not in msg.lower()) else (msg or label or "stream failed")
    if resp is not None:
        detail = scrub_sent_credentials(detail[:500], resp)
    else:
        detail = detail[:500]
    return ProviderError(f"{provider} API error {status}: {detail}", status_code=status)


def _stream_error(provider: str, err: Any, resp: Any) -> ProviderError:
    """A ProviderError for an ``{"error": ...}`` object a server sent INSIDE a
    stream (v1.387.0 review): its message (credentials the request carried
    taken out), its status when it names one (LiteLLM's ``code``: "408",
    500…), else 502. Never raises anything else."""
    status = 502
    message = err
    if isinstance(err, dict):
        message = err.get("message") or err.get("type") or err
        try:
            code = int(str(err.get("code") or err.get("status") or "").strip())
        except (TypeError, ValueError):
            code = 0
        if 400 <= code <= 599:
            status = code
    detail = scrub_sent_credentials(str(message)[:500], resp)
    return ProviderError(
        f"{provider} API error {status}: the server failed mid-answer: {detail}",
        status_code=status,
    )


def _error_detail(resp: Any, limit: int = 300) -> str:
    """Best-effort human-readable message from an HTTP error response body.

    ``limit``: 300 characters for what is SHOWN; the reply budget's retry
    reads the refusal with a larger one (v1.387.0 review) — a proxy's
    prefixes ("litellm.ContextWindowExceededError: litellm.BadRequestError:
    Hosted_vllmException - Error code: 400 - {…") can push the numbers it
    needs past the display cut, and an unreadable refusal is answered with
    the old 4,096 for the rest of the process."""
    try:
        data = resp.json()
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)[:limit]
        if err is None and isinstance(data.get("detail"), str):
            # A FastAPI server's own sentence (next leaps 42-a review round
            # 3: a paired computer's), never its dict.
            return data["detail"][:limit]
        return str(err or data)[:limit]
    except Exception:
        return (getattr(resp, "text", "") or "")[:limit]


#: How much of a 400's words the reply budget's retry reads (v1.387.0 review).
_BUDGET_DETAIL_CHARS = 4_000


#: v1.323.0: the field names an OpenAI-compatible server uses for the model's
#: REASONING text — `reasoning_content` (DeepSeek, vLLM, LiteLLM) and
#: `reasoning` (Ollama, OpenRouter, newer vLLM). Read from a message or a
#: stream delta; only a STRING counts (a structured value is not display text).
_REASONING_KEYS = ("reasoning_content", "reasoning")


def _charge(price: Any, key: str) -> float:
    """A price row's figure for ``key`` as a number; anything else is 0."""
    try:
        return max(0.0, float(price.get(key, 0.0) or 0.0))
    except (AttributeError, TypeError, ValueError):
        return 0.0


def _reasoning_of(part: Any) -> str:
    """The reasoning text a chat-completions ``message`` / ``delta`` carries,
    or ``""`` — display-only, never answer text."""
    if not isinstance(part, dict):
        return ""
    for key in _REASONING_KEYS:
        value = part.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


#: v1.323.0: the Responses-API stream events that carry reasoning text.
_RESPONSES_REASONING_DELTAS = frozenset(
    {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}
)


def _content_refusal(
    *, finish: Any = None, refusal: Any = None, text: str = "", calls: bool = False,
    incomplete_reason: Any = None,
) -> ProviderRefusal | None:
    """The typed refusal for an OpenAI-shaped answer the provider declined
    (v1.378.0), read off the fields OpenAI documents — never guessed:

    * Chat Completions ``finish_reason == "content_filter"`` ("content was
      omitted due to a flag from our content filters") — any text that came
      first is kept (``partial``);
    * a ``refusal`` string on the message (Chat Completions) or a
      ``{"type": "refusal"}`` output part (Responses) with NO answer text and
      no tool call — the model declined; its words ride ``explanation`` (the
      technical fold only);
    * Responses ``incomplete_details.reason == "content_filter"``.

    No category: OpenAI sends none on these fields. Never the whole
    conversation (``whole_conversation`` False — it declined THIS answer).
    None otherwise. Never raises."""
    try:
        words = refusal.strip() if isinstance(refusal, str) else ""
        if finish == "content_filter" or incomplete_reason == "content_filter":
            why = (
                "finish_reason content_filter" if finish == "content_filter"
                else "incomplete_details.reason content_filter"
            )
        elif words and not (text or "").strip() and not calls:
            why = "the message carries a refusal"
        else:
            return None
        return ProviderRefusal(
            f"the provider's safety check declined to answer ({why})",
            explanation=words,
            partial=bool((text or "").strip()),
        )
    except Exception:  # noqa: BLE001 — a malformed field is read as no refusal
        return None


def _incomplete_for_tokens(response: Any) -> bool:
    """True when a Responses-API ``response`` object is ``incomplete`` because
    it ran out of output tokens (v1.323.0)."""
    if not isinstance(response, dict) or response.get("status") != "incomplete":
        return False
    details = response.get("incomplete_details") or {}
    return isinstance(details, dict) and details.get("reason") == "max_output_tokens"


def _safe_nonneg_int(val: Any) -> int:
    """Coerce a usage token count to a non-negative int; invalid/bool/NaN -> 0."""
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, float) and not math.isfinite(val):
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError, OverflowError):
        return 0


#: C22-B13: Cap streaming HTTP error-body reads to 64 KiB.
_MAX_STREAM_ERROR_BYTES = 65_536


async def _read_bounded_error_body(resp: Any, limit: int = _MAX_STREAM_ERROR_BYTES) -> bytes:
    """Read at most *limit* bytes from a streaming HTTP error response without
    unbounded ``await resp.aread()`` OR unbounded gzip/deflate decompression
    buffering (C22-B13). Uses ``aiter_raw`` + incremental ``zlib.decompressobj``
    with ``max_length`` whenever available so a compressed bomb cannot inflate
    in RAM."""
    import zlib

    headers_raw = getattr(resp, "headers", None) or {}

    def _hdr(name: str) -> str:
        low = name.lower()
        if hasattr(headers_raw, "get"):
            val = headers_raw.get(name)
            if val is None:
                val = headers_raw.get(low)
            if val is not None:
                return str(val)
        try:
            for k, v in dict(headers_raw).items():
                if str(k).lower() == low:
                    return str(v)
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _store(data: bytes) -> bytes:
        try:
            resp._content = data
        except Exception:  # noqa: BLE001
            pass
        return data

    if getattr(resp, "is_stream_consumed", False):
        raw_content = getattr(resp, "_content", None)
        if not isinstance(raw_content, (bytes, bytearray)):
            raw_content = getattr(resp, "content", b"")
        if isinstance(raw_content, (bytes, bytearray)):
            return _store(bytes(raw_content[:limit]))
        return _store(b"")

    ce_raw = _hdr("content-encoding").strip().lower()
    encodings = [
        p.strip() for p in ce_raw.split(",") if p.strip() and p.strip() != "identity"
    ]
    aiter_raw = getattr(resp, "aiter_raw", None)
    if callable(aiter_raw):
        try:
            raw_iter = aiter_raw(chunk_size=16_384)
        except TypeError:
            raw_iter = aiter_raw()
        buf = bytearray()
        if not encodings:
            async for chunk in raw_iter:
                if not chunk:
                    continue
                rem = limit - len(buf)
                if rem <= 0:
                    break
                buf.extend(chunk[:rem])
                if len(buf) >= limit:
                    break
            return _store(bytes(buf))
        if len(encodings) == 1 and encodings[0] in ("gzip", "x-gzip", "deflate"):
            enc = encodings[0]
            is_gzip = enc in ("gzip", "x-gzip")
            wbits = (16 + zlib.MAX_WBITS) if is_gzip else zlib.MAX_WBITS
            decomp = zlib.decompressobj(wbits)
            raw_fallback_tried = False
            raw_total = 0
            async for chunk in raw_iter:
                if not chunk:
                    continue
                raw_total += len(chunk)
                pending = chunk
                while pending and len(buf) < limit:
                    remaining = limit - len(buf)
                    try:
                        out = decomp.decompress(pending, remaining)
                    except zlib.error:
                        if not is_gzip and not raw_fallback_tried and not buf:
                            raw_fallback_tried = True
                            decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                            try:
                                out = decomp.decompress(pending, remaining)
                            except zlib.error:
                                return _store(bytes(buf))
                        else:
                            return _store(bytes(buf))
                    if out:
                        buf.extend(out[:remaining])
                    if len(buf) >= limit or decomp.unconsumed_tail:
                        return _store(bytes(buf[:limit]))
                    if is_gzip and decomp.eof and decomp.unused_data:
                        pending = decomp.unused_data
                        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    else:
                        pending = b""
                if len(buf) >= limit or raw_total >= limit:
                    break
            if len(buf) < limit:
                try:
                    tail = decomp.flush(limit - len(buf))
                    if tail:
                        buf.extend(tail[: limit - len(buf)])
                except zlib.error:
                    pass
            return _store(bytes(buf[:limit]))
        # Stacked or unsupported encoding (e.g. "gzip, gzip", br, zstd): do NOT
        # hand to httpx's unbounded decoder.
        return _store(b"")

    aiter = getattr(resp, "aiter_bytes", None)
    if callable(aiter):
        buf = bytearray()
        try:
            stream_iter = aiter(chunk_size=16_384)
        except TypeError:
            stream_iter = aiter()
        async for chunk in stream_iter:
            if not chunk:
                continue
            rem = limit - len(buf)
            if rem <= 0:
                break
            buf.extend(chunk[:rem])
            if len(buf) >= limit:
                break
        return _store(bytes(buf))
    aread = getattr(resp, "aread", None)
    if callable(aread):
        raw = await aread()
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw[:limit])
    return b""


_RESERVED_LOOPBACK_PORTS = frozenset({8787, 8788, 8765})


def _reserved_loopback_ports() -> frozenset[int]:
    ports = set(_RESERVED_LOOPBACK_PORTS)
    for var in (
        "IRONJARVIS_PORT",
        "IRONJARVIS_DAEMON_PORT",
        "IRONJARVIS_DASHBOARD_PORT",
        "IRONJARVIS_PROXY_PORT",
        "IRON_PROXY_PORT",
    ):
        raw = str(os.environ.get(var, "") or "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def _is_loopback_literal(url: str) -> bool:
    import ipaddress

    try:
        host = (urlsplit(str(url or "").strip()).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "ip6-localhost", "ip6-loopback") or host.endswith(".localhost"):
        return True
    bare = host.split("%", 1)[0] if ":" in host else host
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(ip.is_loopback or (mapped is not None and mapped.is_loopback))


def _should_resolve_endpoint_dns(url: str, owns_http: bool) -> bool:
    from ...core import http as _core_http
    from ...fleet.probes import _probe_dns_guard_active, _probe_dns_is_custom_stub

    if _is_loopback_literal(url):
        return False
    if _probe_dns_is_custom_stub():
        return True
    if not owns_http or _probe_dns_guard_active():
        return False
    import httpx

    if not str(getattr(httpx.AsyncClient, "__module__", "") or "").startswith("httpx"):
        return False
    ac_mod = str(getattr(_core_http.async_client, "__module__", "") or "")
    if not (ac_mod.endswith(".http") or ac_mod == "http"):
        return False
    return True


def _openai_endpoint_problem(
    url: str, *, keyed: bool = False, resolve_dns: bool = False
) -> str:
    """Validate an OpenAI/Ollama adapter endpoint against IMDS, link-local,
    DNS-rebinding, reserved control-plane loopback ports, and plaintext keys
    over non-local HTTP (C21-B7)."""
    import ipaddress
    import socket

    from ...fleet.anthropic_compat import address_problem
    from ...fleet.probes import _probe_dns_guard_active

    problem = address_problem(url, keyed=keyed, resolve_dns=resolve_dns)
    if problem:
        return problem
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").strip().lower().rstrip(".")
        port = parts.port
    except ValueError:
        return "That is not a web address this app can open."
    if port is not None and port in _reserved_loopback_ports():
        if _is_loopback_literal(url):
            return "That local port is reserved by Iron Jarvis and cannot be used as a model endpoint."
        if resolve_dns and not _probe_dns_guard_active():
            bare = host.split("%", 1)[0] if ":" in host else host
            is_lit = False
            try:
                ipaddress.ip_address(bare)
                is_lit = True
            except ValueError:
                pass
            if not is_lit and host:
                try:
                    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
                except OSError:
                    infos = []
                for info in infos:
                    raw_ip = str(info[4][0]).split("%", 1)[0]
                    try:
                        ip = ipaddress.ip_address(raw_ip)
                    except ValueError:
                        continue
                    mapped = getattr(ip, "ipv4_mapped", None)
                    if ip.is_loopback or (mapped is not None and mapped.is_loopback):
                        return "That local port is reserved by Iron Jarvis and cannot be used as a model endpoint."
    return ""


class OpenAIAdapter(LLMAdapter):
    provider = "openai"

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        *,
        api_key: str | None = None,
        credential: Callable[[], str | None] | None = None,
        http: Any = None,
        max_tokens: int = 4096,
        base_url: str | None = None,
        provider_name: str | None = None,
        reply_budget: Any = None,
        complete_timeout_s: float | None = None,
        slot_id: int | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._credential = credential
        self._http = http
        self._owns_http = http is None
        self.max_tokens = max_tokens
        #: v1.387.0: a LOCAL endpoint's reply budget
        #: (``providers.reply_budget.ReplyBudget``) — the provider manager and
        #: the fleet registry hand one to ``custom``, ``ollama`` and every
        #: ``fleet-*`` node. ``None`` (every hosted provider: OpenAI, xAI,
        #: OpenRouter) keeps the fixed ``max_tokens`` byte for byte.
        self._reply_budget = reply_budget
        #: v1.795.0: optional per-request read timeout override for
        #: non-streaming ``complete()`` on MoE-offloaded local engines (e.g.
        #: Strata). ``None`` leaves every existing adapter at httpx's 60.0 s.
        self._complete_timeout_s: float | None = (
            float(complete_timeout_s)
            if isinstance(complete_timeout_s, (int, float))
            and not isinstance(complete_timeout_s, bool)
            and math.isfinite(float(complete_timeout_s))
            and float(complete_timeout_s) > 0
            else None
        )
        #: Optional llama.cpp KV-cache slot pin (``id_slot`` + ``cache_prompt``),
        #: strictly gated to llama.cpp-compatible local servers.
        self._slot_id: int | None = (
            slot_id
            if isinstance(slot_id, int) and not isinstance(slot_id, bool) and slot_id >= 0
            else None
        )
        #: Chat-completions endpoint — defaults to OpenAI's hosted API, but can be
        #: pointed at any OpenAI-compatible server (e.g. a local Ollama instance).
        self._endpoint = base_url or _ENDPOINT
        if provider_name:
            self.provider = provider_name

    # -- credential / transport --------------------------------------------
    def _resolve_key(self) -> str | None:
        """Resolve the API key, or None when none is configured.

        No longer raises: a custom ``base_url`` (e.g. a local Ollama server)
        needs no key. The hosted-OpenAI no-key case is enforced in ``complete``.
        """
        return self._api_key or (self._credential() if self._credential else None)

    def _token_limit_field(self) -> str:
        """Which token-limit field this endpoint+model has proven it accepts."""
        if (self._endpoint, self.model) in _COMPLETION_TOKENS_MODELS:
            return _COMPLETION_TOKENS_FIELD
        return _MAX_TOKENS_FIELD

    def _remember_completion_tokens(self) -> None:
        _COMPLETION_TOKENS_MODELS.add((self._endpoint, self.model))

    def _should_memo_compat(self) -> bool:
        """Only memoize server capability quirks for real managed HTTP clients
        so injected unit-test doubles stay isolated across test cases."""
        return self._owns_http and "_client" not in self.__dict__

    def _extra_body_defaults(self) -> dict[str, Any]:
        """Optional server-specific body defaults (e.g. llama.cpp ``cache_prompt``).

        Empty for OpenAIAdapter and all hosted / generic OpenAI-compatible
        endpoints so their wire payloads stay byte-identical."""
        return {}

    # -- the reply budget (v1.387.0) ------------------------------------------
    def reply_cap(self, stream: bool = True) -> int | None:
        """The most one reply from this endpoint may ask for, or ``None`` for
        a hosted provider (its fixed ``max_tokens`` is not this budget). Read
        by the history planner (``chat_turn._answer_reserve``) so the room it
        holds back for the answer is THIS adapter's number — for a streamed
        request, or (``stream=False``, review) a not-streamed one."""
        if self._reply_budget is None:
            return None
        return self._reply_budget.cap(self.model, stream=stream)

    def _reply_limit(
        self, wire: list[dict[str, Any]], tools_wire: Any, *, stream: bool = True
    ) -> tuple[int, int]:
        """``(max_tokens, raw_prompt_estimate)`` for one request: the fixed
        ``max_tokens`` (estimate 0) without a budget; else the budget fitted
        to the window and THIS request's size (a not-streamed request: at
        most ``reply_budget.NON_STREAM_CAP``)."""
        if self._reply_budget is None:
            return self.max_tokens, 0
        return self._reply_budget.plan(
            self.model, system="", wire=wire, tools=tools_wire, stream=stream,
        )

    def _budget_retry_body(
        self, body: dict[str, Any], detail: str, raw_prompt: int
    ) -> dict[str, Any] | None:
        """A copy of ``body`` with the SMALLER budget the server says fits,
        or ``None`` (no budget, not a budget refusal, or no room worth asking
        for — the error is then raised as before and the lanes' too-long
        refit takes over). The callers ask ONCE per request."""
        if self._reply_budget is None:
            return None
        field = next(
            (f for f in (_MAX_TOKENS_FIELD, _COMPLETION_TOKENS_FIELD) if f in body), None
        )
        if field is None:
            return None
        smaller = self._reply_budget.retry_ask(
            self.model, detail, int(body[field]), raw_prompt
        )
        if smaller is None:
            return None
        return {**body, field: smaller}

    def _is_local_non_cloud(self) -> bool:
        """True when this adapter targets a local-network non-cloud budgeted
        endpoint (never hosted OpenAI, public custom URLs, Ollama ``:cloud``
        models, or cloud aliases behind a local proxy)."""
        if self._endpoint == _ENDPOINT or self._reply_budget is None:
            return False
        try:
            from ...fleet.library import is_cloud_name
            from .. import egress as _egress
            from ..local import is_local_provider

            if not is_local_provider(self.provider):
                return False
            if not _egress.private_host(self._endpoint):
                return False
            if is_cloud_name(self.model):
                return False
            if bool((self._reply_budget.facts(self.model) or {}).get("cloud")):
                return False
        except Exception:  # noqa: BLE001 — fail closed on unreadable facts
            return False
        return True

    def _apply_sampling(
        self, body: dict[str, Any], sampling: dict[str, Any] | None
    ) -> bool:
        """Merge optional sampling knobs into ``body`` without overriding
        explicit caller keys. Strips ``min_p`` when targeting hosted OpenAI or
        memoized unsupported. Returns True iff this call injected ``min_p``."""
        if not isinstance(sampling, dict) or not sampling:
            return False
        injected_min_p = False
        for k, raw_v in sampling.items():
            if k not in _SAMPLING_KEYS or k in body:
                continue
            val = _finite_number(raw_v)
            if val is None:
                continue
            if k == "min_p":
                if (
                    self._endpoint == _ENDPOINT
                    or (self._endpoint, self.model) in _NO_MIN_P_MODELS
                ):
                    continue
                body[k] = val
                injected_min_p = True
            else:
                body[k] = val
        return injected_min_p

    def _is_local_server(self) -> bool:
        """True when this adapter targets a local-network non-cloud model
        server (budgeted or standalone), rejecting public URLs, hosted APIs,
        and Ollama ``:cloud`` models."""
        if self._endpoint == _ENDPOINT:
            return False
        if self._reply_budget is not None:
            return self._is_local_non_cloud()
        try:
            from ...fleet.library import is_cloud_name
            from .. import egress as _egress
            from ..local import is_local_provider

            return (
                is_local_provider(self.provider)
                and _egress.private_host(self._endpoint)
                and not is_cloud_name(self.model)
            )
        except Exception:  # noqa: BLE001
            return False

    def _supports_llamacpp_slot(self) -> bool:
        """True when ``id_slot`` + ``cache_prompt`` may be sent to this server.

        Strictly gated to this computer/network's own non-cloud servers that
        are NOT Ollama, NOT paired-computer peers, and NOT known non-llama.cpp
        engines (vLLM, oMLX, TensorFold, Strata, LM Studio, LiteLLM)."""
        if not self._is_local_server():
            return False
        if "_native_endpoint" in self.__dict__:
            return False
        if str(self.provider or "").strip().lower() == "ollama":
            return False
        try:
            from ...fleet.registry import may_pick_by_itself

            if not may_pick_by_itself(self.provider):
                return False
        except Exception:  # noqa: BLE001 — fail closed
            return False
        node = getattr(self, "node", None)
        if node is not None:
            if getattr(node, "source", "") == "peer":
                return False
            if getattr(node, "kind", "") in _NON_LLAMACPP_SLOT_KINDS:
                return False
        if (self._endpoint, self.model) in _NO_SLOT_MODELS:
            return False
        return True

    def _apply_slot_id(
        self,
        body: dict[str, Any],
        slot_id: int | None,
        *,
        explicit_extra_keys: frozenset[str] = frozenset(),
    ) -> bool:
        """Inject ``cache_prompt: True`` + ``id_slot`` when explicitly
        requested on a llama.cpp-compatible local server. An explicit per-call
        ``slot_id`` overrides the constructor default (unless ``id_slot`` was
        explicitly passed in ``extra_body``). Returns True if ``id_slot`` or
        ``cache_prompt`` is present in ``body`` so a 400 rejection can strip
        and memoize."""
        has_slot = "id_slot" in body or "cache_prompt" in body
        has_call_slot = (
            isinstance(slot_id, int) and not isinstance(slot_id, bool) and slot_id >= 0
        )
        eff_slot = slot_id if has_call_slot else self._slot_id
        if eff_slot is None:
            return has_slot
        if not self._supports_llamacpp_slot():
            return has_slot
        body.setdefault("cache_prompt", True)
        if has_call_slot and "id_slot" not in explicit_extra_keys:
            body["id_slot"] = eff_slot
        else:
            body.setdefault("id_slot", eff_slot)
        return True

    def _can_prewarm(self, target_url: str) -> bool:
        """Strictly fail-closed gate for :meth:`prewarm_prefix`.

        Returns True ONLY for idle local-network non-cloud models owned by this
        daemon (never hosted APIs, public URLs, Ollama ``:cloud``, paired
        computers' shared servers, unverified LiteLLM proxies, or busy GPUs)."""
        if not target_url or self._endpoint == _ENDPOINT:
            return False
        try:
            from ...fleet.library import is_cloud_name
            from ...fleet.registry import may_pick_by_itself
            from .. import egress as _egress
            from .. import own_work as _own_work
            from ..local import is_local_provider

            if not is_local_provider(self.provider):
                return False
            if not may_pick_by_itself(self.provider):
                return False
            node = getattr(self, "node", None)
            if node is not None and getattr(node, "source", "") == "peer":
                return False
            is_litellm = node is not None and getattr(node, "kind", "") == "litellm"
            if not _egress.private_host(target_url):
                return False
            if is_cloud_name(self.model):
                return False
            if self._reply_budget is not None:
                facts = self._reply_budget.facts(self.model) or {}
                if bool(facts.get("cloud")):
                    return False
                if is_litellm and facts.get("cloud") is not False:
                    return False
            elif is_litellm:
                return False
            if _own_work.own_calls(target_url) > 0 or _own_work.interactive_local_busy(target_url):
                return False
            return True
        except Exception:  # noqa: BLE001 — fail closed
            return False

    async def prewarm_prefix(
        self,
        *,
        system: str,
        tools: list[dict[str, Any]] | None = None,
        prefix_hash: str = "",
        slot_id: int | None = None,
    ) -> bool:
        """Speculatively warm the server's KV cache for ``system`` + ``tools``.

        Bounded, single-flight, idempotent (60 s cooldown per
        ``(endpoint, model, prefix_hash, slot_id)``), strictly no-op returning
        ``False`` for cloud/mock/non-local endpoints or while an active local
        turn holds the GPU. Never raises."""
        if not system and not tools:
            return False
        if not self._can_prewarm(self._endpoint):
            return False
        has_call_slot = (
            isinstance(slot_id, int) and not isinstance(slot_id, bool) and slot_id >= 0
        )
        eff_slot = slot_id if has_call_slot else self._slot_id
        key_slot = eff_slot if self._supports_llamacpp_slot() else None
        key = (self._endpoint, self.model, _prewarm_hash(system, tools, prefix_hash), key_slot)
        if not _claim_prewarm(key):
            return False
        succeeded = False
        try:
            # Re-check active GPU work after claiming single-flight.
            if not self._can_prewarm(self._endpoint):
                return False
            key_val = await asyncio.to_thread(self._resolve_key)
            if await asyncio.to_thread(
                _openai_endpoint_problem,
                self._endpoint,
                keyed=bool(key_val),
                resolve_dns=_should_resolve_endpoint_dns(self._endpoint, self._owns_http),
            ):
                return False
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if key_val:
                headers["Authorization"] = f"Bearer {key_val}"
            wire: list[dict[str, Any]] = []
            if system:
                wire.append({"role": "system", "content": system})
            wire.append({"role": "user", "content": " "})
            body: dict[str, Any] = {
                "model": self.model,
                self._token_limit_field(): 1,
                "messages": wire,
                "stream": False,
            }
            if tools:
                body["tools"] = self._to_openai_tools(tools)
            defaults = self._extra_body_defaults()
            if defaults:
                body.update(defaults)
            injected_slot = self._apply_slot_id(body, eff_slot)
            injected_ctk = self._apply_think_kw(body, False)
            swapped_tokens = False
            stripped_ctk = False
            stripped_slot = False
            status = 0
            for _ in range(4):
                resp = await asyncio.wait_for(
                    self._client().post(self._endpoint, headers=headers, json=body),
                    timeout=PREWARM_TIMEOUT_S,
                )
                status = getattr(resp, "status_code", 200)
                if status != 400:
                    break
                detail_short = _error_detail(resp)
                if (
                    not swapped_tokens
                    and _MAX_TOKENS_FIELD in body
                    and _wants_completion_tokens(detail_short)
                ):
                    self._remember_completion_tokens()
                    body = _swap_token_limit(body)
                    swapped_tokens = True
                    continue
                if (
                    not stripped_ctk
                    and injected_ctk
                    and _rejects_chat_template_kwargs(detail_short)
                ):
                    if self._should_memo_compat():
                        _NO_CHAT_TEMPLATE_KWARGS_MODELS.add((self._endpoint, self.model))
                    body = _strip_enable_thinking(body)
                    stripped_ctk = True
                    continue
                if (
                    not stripped_slot
                    and injected_slot
                    and _rejects_slot_fields(detail_short)
                ):
                    if self._should_memo_compat():
                        _NO_SLOT_MODELS.add((self._endpoint, self.model))
                    body = _strip_slot_fields(body)
                    stripped_slot = True
                    continue
                break
            succeeded = 200 <= int(status or 0) < 300
            return succeeded
        except Exception:  # noqa: BLE001 — speculative warm-up never raises
            return False
        finally:
            _finish_prewarm(key, succeeded)

    def _apply_think_kw(self, body: dict[str, Any], think: bool | str | None) -> bool:
        """Inject ``chat_template_kwargs: {"enable_thinking": <bool>}`` on
        local budgeted endpoints when ``think`` is explicitly a bool.

        Adds NOTHING for hosted/non-local endpoints (``_ENDPOINT`` or
        ``self._reply_budget is None``), when ``think is None`` (or not a
        bool), when memoized unsupported, or when the caller already set
        ``enable_thinking``. Returns True iff this call injected
        ``enable_thinking``.
        """
        if not isinstance(think, bool):
            return False
        if self._endpoint == _ENDPOINT or self._reply_budget is None:
            return False
        try:
            if bool((self._reply_budget.facts(self.model) or {}).get("cloud")):
                return False
        except Exception:  # noqa: BLE001 — unknown facts never block injection
            pass
        if (self._endpoint, self.model) in _NO_CHAT_TEMPLATE_KWARGS_MODELS:
            return False
        if _CHAT_TEMPLATE_KWARGS_FIELD not in body:
            body[_CHAT_TEMPLATE_KWARGS_FIELD] = {"enable_thinking": think}
            return True
        existing = body.get(_CHAT_TEMPLATE_KWARGS_FIELD)
        if isinstance(existing, dict) and "enable_thinking" not in existing:
            body[_CHAT_TEMPLATE_KWARGS_FIELD] = {**existing, "enable_thinking": think}
            return True
        return False

    def _effective_complete_timeout_s(self) -> float | None:
        """Resolved non-streaming read timeout when widened for local model
        servers, or ``None`` for hosted/cloud/public-host endpoints and
        cloud-routed aliases (which keep 60.0 s)."""
        if self._complete_timeout_s is None or self._endpoint == _ENDPOINT:
            return None
        try:
            from ..egress import private_host

            if not private_host(self._endpoint):
                return None
        except Exception:  # noqa: BLE001 — fail closed to standard 60s timeout
            return None
        try:
            from ...fleet.library import is_cloud_name

            if is_cloud_name(self.model):
                return None
            if self._reply_budget is not None and bool(
                (self._reply_budget.facts(self.model) or {}).get("cloud")
            ):
                return None
        except Exception:  # noqa: BLE001 — unknown facts never break completion
            pass
        return float(self._complete_timeout_s)

    def _complete_kw(self) -> dict[str, Any]:
        """Extra keywords for non-streaming ``client.post(...)`` when the
        adapter opts into a wider read timeout (e.g. cold-loaded local fleet /
        Ollama / custom models). Empty ``{}`` by default so hosted adapters and
        mocked HTTP clients without a ``timeout`` parameter stay untouched."""
        eff = self._effective_complete_timeout_s()
        if eff is None:
            return {}
        import httpx  # lazy: keep import cost off the offline path

        return {"timeout": httpx.Timeout(60.0, read=eff)}

    def _stream_kw(self) -> dict[str, Any]:
        """Extra keywords for ``client.stream(...)``: a budgeted (local)
        endpoint's long read-idle timeout
        (``reply_budget.local_stream_timeout``, v1.455.0 — vLLM buffers a big
        tool call's arguments and sends nothing meanwhile), and NOTHING for a
        hosted provider, whose request stays byte for byte what it was (and
        whose test doubles take no ``timeout`` keyword)."""
        if self._reply_budget is None:
            return {}
        # v1.455.0 review: a cloud model behind the user's model server (or a
        # cloud API added as one) keeps the 60 seconds.
        timeout = self._reply_budget.stream_timeout(self.model, 60.0)
        return {} if timeout is None else {"timeout": timeout}

    def _client(self) -> Any:
        # Base client keeps the 60.0 s read timeout (pinned by
        # test_output_budget_review_v1387); local non-streaming calls widen
        # their per-request read timeout to 180.0 s via ``_complete_kw()``.
        return self._loop_http_client(timeout=60.0, follow_redirects=False)

    async def _preflight_endpoint(
        self, key: str | None, *, url: str | None = None
    ) -> None:
        """Refuse IMDS, link-local, DNS-rebound, reserved control-plane loopback
        ports, and plaintext keys over non-local HTTP before opening any socket
        or attaching Bearer tokens (C21-B7)."""
        target = url or self._endpoint
        problem = await asyncio.to_thread(
            _openai_endpoint_problem,
            target,
            keyed=bool(key),
            resolve_dns=_should_resolve_endpoint_dns(target, self._owns_http),
        )
        if problem:
            err = ProviderError(f"{self.provider}: {problem}", transient=False)
            err.no_failover = True  # type: ignore[attr-defined]
            raise err

    def probe_headers(self) -> dict[str, str]:
        """The headers a background read of this endpoint carries — the
        router's liveness probe (the gateway-key fix). This adapter's OWN key
        (``_resolve_key``: the very credential its chat calls send), as a
        Bearer token; ``{}`` for a keyless or unsafe endpoint (C21-B7).
        BLOCKING (the credential may read the vault): callers hop off the loop.
        Never raises."""
        from ...fleet.endpoint_auth import auth_headers

        try:
            key = self._resolve_key() or ""
        except Exception:  # noqa: BLE001 — no key, never a crash
            key = ""
        if _openai_endpoint_problem(self._endpoint, keyed=bool(key), resolve_dns=False):
            return {}
        native = str(getattr(self, "_native_endpoint", "") or "")
        if native and _openai_endpoint_problem(native, keyed=bool(key), resolve_dns=False):
            return {}
        return auth_headers(key, "openai")

    # -- request shaping ----------------------------------------------------
    @staticmethod
    def _to_openai_messages(
        system: str,
        messages: list[LLMMessage],
        *,
        replay_reasoning: bool = False,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            if m.role == "tool":
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": m.tool_call_id,
                        "content": m.content,
                    }
                )
            elif m.role == "assistant" and m.tool_calls:
                entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in m.tool_calls
                    ],
                }
                if replay_reasoning and getattr(m, "raw_blocks", None):
                    for blk in m.raw_blocks:
                        if (
                            isinstance(blk, dict)
                            and blk.get("type") == _OPENAI_REASONING_BLOCK
                            and isinstance(blk.get("reasoning_content"), str)
                            and blk["reasoning_content"]
                        ):
                            entry["reasoning_content"] = blk["reasoning_content"]
                            break
                out.append(entry)
            elif m.role == "user" and m.images:
                # Multimodal user turn: a text part followed by one image_url
                # part per attached image (base64 data: URL).
                content: list[dict[str, Any]] = [
                    {"type": "text", "text": m.content}
                ]
                for img in m.images:
                    content.append(
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": (
                                    f"data:{img['media_type']};base64,"
                                    f"{img['data_b64']}"
                                )
                            },
                        }
                    )
                out.append({"role": "user", "content": content})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    @staticmethod
    def _sanitize_tool_schema(schema: Any) -> Any:
        """Ensure every ``{"type": "array"}`` schema carries an ``items``
        declaration so strict OpenAI/vLLM gateways never reject a tool schema
        with HTTP 400 (M2 defense-in-depth; valid schemas stay unchanged)."""
        if not isinstance(schema, dict):
            return schema
        changed = False
        out: dict[str, Any] = dict(schema)
        if out.get("type") == "array" and (
            "items" not in out or not isinstance(out.get("items"), dict) or not out.get("items")
        ):
            out["items"] = {"type": "string"}
            changed = True
        elif isinstance(out.get("items"), dict):
            new_items = OpenAIAdapter._sanitize_tool_schema(out["items"])
            if new_items is not out["items"]:
                out["items"] = new_items
                changed = True
        props = out.get("properties")
        if isinstance(props, dict):
            new_props: dict[str, Any] = {}
            props_changed = False
            for k, v in props.items():
                nv = OpenAIAdapter._sanitize_tool_schema(v)
                new_props[k] = nv
                if nv is not v:
                    props_changed = True
            if props_changed:
                out["properties"] = new_props
                changed = True
        return out if changed else schema

    @staticmethod
    def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": OpenAIAdapter._sanitize_tool_schema(
                        t.get("input_schema", {})
                    ),
                },
            }
            for t in tools
        ]

    # -- response parsing ---------------------------------------------------
    @staticmethod
    def _parse(data: dict[str, Any], *, model: str = "") -> LLMResponse:
        if not isinstance(data, dict):
            data = {}
        raw_choices = data.get("choices")
        raw_choice = (
            raw_choices[0]
            if isinstance(raw_choices, list) and raw_choices
            else {}
        )
        choice = raw_choice if isinstance(raw_choice, dict) else {}
        raw_message = choice.get("message")
        message = raw_message if isinstance(raw_message, dict) else {}
        raw_content = message.get("content")
        text = (
            raw_content
            if isinstance(raw_content, str)
            else ("" if raw_content is None else str(raw_content))
        )
        tool_calls: list[ToolCall] = []
        # v1.387.0: a reply the server stopped for running out of output
        # tokens may end INSIDE a tool call's arguments. Such a call is never
        # run (a half-parsed write_file writes half a file — the lenient
        # recovery below can even pull an object out of the half-written
        # content); it is reported by name in `cut_calls` instead, so the
        # lanes continue the turn honestly.
        length_cut = choice.get("finish_reason") == "length"
        cut_calls: list[str] = []
        # Release 9: a call whose arguments had to be recovered from broken
        # JSON was not answered in a usable form (router._note_form).
        repaired = False
        raw_tool_calls = message.get("tool_calls")
        for raw in raw_tool_calls if isinstance(raw_tool_calls, list) else []:
            if not isinstance(raw, dict):
                continue
            raw_fn = raw.get("function")
            fn = raw_fn if isinstance(raw_fn, dict) else {}
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                # C21-B14: local gateways/Ollama shims may return already-decoded dict args.
                args: Any = dict(raw_args)
            elif raw_args is None or raw_args == "":
                args = {}
            elif isinstance(raw_args, str):
                if length_cut and complete_arguments(raw_args) is None:
                    cut_calls.append(str(fn.get("name") or ""))
                    continue
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    # v1.225.0: a local model behind an OpenAI-compatible endpoint
                    # emits slightly broken argument JSON (a trailing comma, a
                    # fence, prose) often enough that `{}` here was the single
                    # most common way a workflow_draft call arrived EMPTY and the
                    # card never rendered. Recover what is recoverable; `{}` only
                    # when nothing parses.
                    from ...core.jsonish import loads_object

                    args = loads_object(raw_args) or {}
                    repaired = True
            else:
                if length_cut:
                    cut_calls.append(str(fn.get("name") or ""))
                    continue
                args = {}
                repaired = True
            # v1.228.0 (T2): a local model may wrap the real arguments in an
            # ``{"arguments": "<json>"}`` envelope — valid JSON, so the
            # fallback above never fires and the tool crashed on KeyError.
            from ...core.jsonish import unwrap_arguments

            args = unwrap_arguments(args)
            if not isinstance(args, dict):
                args = {}
            tool_calls.append(
                ToolCall(
                    id=str(raw.get("id") or ""),
                    name=str(fn.get("name") or ""),
                    arguments=args,
                )
            )
        # v1.323.0: "length" is the server stopping the answer for running out
        # of output tokens — `max_tokens`, so the chat lanes can say so.
        raw_finish = choice.get("finish_reason")
        # v1.378.0: a content filter / a refusal is a typed error, never an
        # empty (or silently cut) reply. Shared by complete() and the stream
        # (which rebuilds its message through here).
        refused = _content_refusal(
            finish=raw_finish, refusal=message.get("refusal"),
            text=text if isinstance(text, str) else "",
            calls=bool(tool_calls or cut_calls),
        )
        if refused is not None:
            raise refused
        if raw_finish == "error" or choice.get("error"):
            err_obj = choice.get("error") or data.get("error")
            if isinstance(err_obj, dict):
                msg = str(err_obj.get("message") or err_obj.get("type") or err_obj)[:500]
                try:
                    code = int(str(err_obj.get("code") or err_obj.get("status") or "").strip())
                except (TypeError, ValueError):
                    code = 502
                status_code = code if 400 <= code <= 599 else 502
            else:
                msg = str(err_obj or "provider reported an error")[:500]
                status_code = 502
            raise ProviderError(
                f"API error {status_code}: {msg}",
                status_code=status_code,
            )
        if raw_finish == "tool_calls":
            finish = "tool_use"
        elif raw_finish == "length":
            finish = "max_tokens"
        else:
            finish = "stop"
        raw_usage = data.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        usage_dict = {
            "input_tokens": _safe_nonneg_int(usage.get("prompt_tokens", 0)),
            "output_tokens": _safe_nonneg_int(usage.get("completion_tokens", 0)),
        }
        extra: dict[str, Any] = {}
        engine_timings = _extract_engine_timings(data)
        if engine_timings:
            extra["timings"] = engine_timings
        thinking = _reasoning_of(message)
        raw_blocks: list[dict[str, Any]] = (
            [{"type": _OPENAI_REASONING_BLOCK, "reasoning_content": thinking}]
            if (thinking and tool_calls and _replays_reasoning_content(model))
            else []
        )
        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage_dict,
            raw_blocks=raw_blocks,
            thinking=thinking,
            cut_calls=cut_calls,
            form_repaired=repaired,
            extra=extra,
        )

    # -- ChatGPT (Codex) backend shaping -------------------------------------

    @staticmethod
    def _to_responses_input(messages: list[LLMMessage]) -> list[dict[str, Any]]:
        """Map the message history to Responses-API input items.

        Tool results become ``function_call_output`` items; an assistant turn
        that called tools is replayed as its ``function_call`` items (the
        backend is stateless with ``store: false`` — the full exchange must be
        re-sent each step).
        """
        items: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": m.tool_call_id,
                        "output": m.content,
                    }
                )
            elif m.role == "assistant" and m.tool_calls:
                if m.content:
                    items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": m.content}],
                        }
                    )
                for tc in m.tool_calls:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": tc.id,
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        }
                    )
            elif m.role == "assistant":
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": m.content}],
                    }
                )
            else:  # user (optionally multimodal)
                content: list[dict[str, Any]] = [
                    {"type": "input_text", "text": m.content}
                ]
                for img in m.images or []:
                    content.append(
                        {
                            "type": "input_image",
                            "image_url": (
                                f"data:{img['media_type']};base64,{img['data_b64']}"
                            ),
                        }
                    )
                items.append({"type": "message", "role": "user", "content": content})
        return items

    @staticmethod
    def _to_responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Responses API uses a FLAT function-tool shape (no nested "function")."""
        return [
            {
                "type": "function",
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": OpenAIAdapter._sanitize_tool_schema(
                    t.get("input_schema", {})
                ),
            }
            for t in tools
        ]

    @staticmethod
    def _incomplete_text_from(resp_obj: dict[str, Any]) -> str:
        return "".join(
            str(part.get("text") or "")
            for item in (resp_obj.get("output") or []) if isinstance(item, dict)
            for part in (item.get("content") or [])
            if isinstance(part, dict) and part.get("type") == "output_text"
        )

    @staticmethod
    def _parse_completed_response(
        completed: dict[str, Any] | None,
        incomplete_reason: Any,
        incomplete_text: str,
        raw_preview: str,
        *,
        failed_error: ProviderError | None = None,
    ) -> LLMResponse:
        if completed is None and failed_error is not None:
            raise failed_error
        if completed is None and incomplete_reason == "content_filter":
            # v1.378.0: the backend's content filter stopped the answer (any
            # text it had written first stays the user's: `partial`).
            refused = _content_refusal(incomplete_reason=incomplete_reason, text=incomplete_text)
            if refused is not None:
                raise refused
        if completed is None:
            raise RuntimeError(
                "openai (ChatGPT backend): stream ended without response.completed: "
                + raw_preview[:300]
            )
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        refusal_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        # C11-B6: mirror Chat Completions / Anthropic / Ollama cut-call guard so
        # a Responses stream stopped at max_output_tokens never executes a
        # truncated/incomplete function_call item.
        at_limit = _incomplete_for_tokens(completed)
        cut_calls: list[str] = []
        repaired = False
        for item in completed.get("output") or []:
            kind = item.get("type")
            if kind == "reasoning":
                # v1.323.0: a reasoning SUMMARY (or reasoning text) the backend
                # chose to return — display-only. The encrypted content the
                # request includes is opaque and never shown.
                for part in (item.get("summary") or []) + (item.get("content") or []):
                    if isinstance(part, dict) and part.get("type") in (
                        "summary_text", "reasoning_text"
                    ):
                        piece = part.get("text")
                        if isinstance(piece, str) and piece:
                            thinking_parts.append(piece)
            elif kind == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "output_text":
                        text_parts.append(part.get("text") or "")
                    elif part.get("type") == "refusal" and isinstance(part.get("refusal"), str):
                        # v1.378.0: the model declined (read below).
                        refusal_parts.append(part["refusal"])
            elif kind == "function_call":
                args_str = item.get("arguments") or ""
                item_status = str(item.get("status") or "").strip().lower()
                if item_status in ("incomplete", "in_progress") or (
                    at_limit and complete_arguments(args_str) is None
                ):
                    cut_calls.append(str(item.get("name") or ""))
                    continue
                try:
                    args = json.loads(args_str) if args_str else {}
                except json.JSONDecodeError:
                    # v1.228.0 (T2b): same recovery ladder as `_parse` — a
                    # bare `{}` here silently emptied a near-miss call.
                    from ...core.jsonish import loads_object

                    args = loads_object(args_str) or {}
                    repaired = True
                from ...core.jsonish import unwrap_arguments

                args = unwrap_arguments(args)
                if not isinstance(args, dict):
                    args = {}
                tool_calls.append(
                    ToolCall(
                        id=item.get("call_id") or item.get("id") or "",
                        name=item.get("name", ""),
                        arguments=args,
                    )
                )
        refused = _content_refusal(
            refusal="\n".join(refusal_parts),
            text="".join(text_parts),
            calls=bool(tool_calls or cut_calls),
        )
        if refused is not None:
            raise refused
        def _pos_int(v: Any) -> int:
            if isinstance(v, bool) or v is None:
                return 0
            try:
                return max(0, int(v))
            except (TypeError, ValueError):
                return 0

        usage = completed.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        in_tok = _pos_int(usage.get("input_tokens"))
        out_tok = _pos_int(usage.get("output_tokens"))
        usage_dict: dict[str, int] = {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
        }
        in_details = usage.get("input_tokens_details")
        raw_cached = (
            _pos_int(in_details.get("cached_tokens"))
            if isinstance(in_details, dict)
            else 0
        )
        clamped = min(raw_cached, in_tok)
        if clamped > 0:
            usage_dict["cache_read_input_tokens"] = clamped
        if cut_calls or at_limit:
            finish = "max_tokens"
        elif tool_calls:
            finish = "tool_use"
        else:
            finish = "stop"
        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage_dict,
            thinking="\n\n".join(thinking_parts),
            cut_calls=cut_calls,
            form_repaired=repaired,
        )

    @staticmethod
    def _parse_sse(raw: str) -> LLMResponse:
        """Extract the final response from a Codex-backend SSE stream.

        The stream ends with a ``response.completed`` event whose ``response``
        object carries the full output array + usage — collecting that single
        event is equivalent to accumulating every delta.
        """
        completed: dict[str, Any] | None = None
        #: v1.378.0: why a `response.incomplete` that is not about tokens
        #: ended (a content filter is a typed refusal below).
        incomplete_reason: Any = None
        incomplete_text = ""
        failed_error: ProviderError | None = None
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "response.completed":
                resp_cand = event.get("response")
                completed = resp_cand if isinstance(resp_cand, dict) else {}
            elif etype == "response.failed":
                resp_obj = event.get("response") or {}
                err_obj = (
                    resp_obj.get("error")
                    if isinstance(resp_obj, dict) and resp_obj.get("error") is not None
                    else event.get("error") or event
                )
                failed_error = _responses_sse_error("openai (ChatGPT backend)", err_obj)
            elif etype == "error":
                failed_error = _responses_sse_error(
                    "openai (ChatGPT backend)", event.get("error") or event
                )
            elif etype == "response.incomplete":
                # v1.323.0: a response the backend stopped for running out of
                # output tokens ends with `response.incomplete`, not
                # `.completed` — that is a (truncated) answer, said as
                # `max_tokens` below. Any OTHER incomplete reason (a content
                # filter…) still ends in the honest "ended without" error.
                resp_obj = event.get("response") or {}
                if _incomplete_for_tokens(resp_obj):
                    completed = resp_obj
                elif isinstance(resp_obj, dict):
                    details = resp_obj.get("incomplete_details") or {}
                    if isinstance(details, dict):
                        incomplete_reason = details.get("reason")
                    incomplete_text = OpenAIAdapter._incomplete_text_from(resp_obj)
        return OpenAIAdapter._parse_completed_response(
            completed, incomplete_reason, incomplete_text, raw, failed_error=failed_error
        )

    async def _complete_chatgpt(
        self,
        *,
        token: str,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        reasoning: str = "",
    ) -> LLMResponse:
        account_id = _chatgpt_account_id(token)
        if not account_id:
            raise RuntimeError(
                "openai (ChatGPT backend): the OAuth token carries no "
                "chatgpt_account_id claim — reconnect on the Connections page, "
                "or use an API key."
            )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "chatgpt-account-id": account_id,
            "OpenAI-Beta": "responses=experimental",
            "Accept": "text/event-stream",
        }
        # Only codex-capable models are served by this backend — and OpenAI
        # retires ids over time, so build a LADDER: the requested model (if
        # plausibly served + not already known-rejected), the last known-good,
        # then the fallback candidates. First non-rejected 200 wins.
        ladder: list[str] = []
        if self.model.startswith(_CHATGPT_MODEL_PREFIXES):
            ladder.append(self.model)
        ladder.extend(_CHATGPT_KNOWN_GOOD)
        ladder.extend(_CHATGPT_FALLBACK_MODELS)
        seen: set[str] = set()
        candidates = [
            m for m in ladder
            if not (m in seen or seen.add(m)) and m not in _CHATGPT_REJECTED
        ] or [_CHATGPT_DEFAULT_MODEL]

        resp: Any = None
        status = 200
        last_err = ""
        for model in candidates:
            body: dict[str, Any] = {
                "model": model,
                "instructions": system or "",
                "input": self._to_responses_input(messages),
                "tools": self._to_responses_tools(tools),
                "tool_choice": "auto",
                "parallel_tool_calls": False,
                "store": False,  # required: the backend keeps no server-side state
                "stream": True,  # the endpoint is SSE-only
                "include": ["reasoning.encrypted_content"],
                # v1.263.0: the Responses spelling of the reasoning level.
                **({"reasoning": {"effort": reasoning}} if reasoning else {}),
            }
            resp = await self._client().post(
                _CHATGPT_ENDPOINT, headers=headers, json=body
            )
            status = getattr(resp, "status_code", 200)
            detail = _error_detail(resp).lower() if status == 400 else ""
            if status == 400 and "instruction" in detail:
                # Some backend revisions validate the instructions field against
                # the official Codex prompt. Self-heal: retry once with empty
                # instructions and the system prompt as a developer message.
                body["instructions"] = ""
                body["input"] = [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": system}],
                    },
                    *self._to_responses_input(messages),
                ]
                resp = await self._client().post(
                    _CHATGPT_ENDPOINT, headers=headers, json=body
                )
                status = getattr(resp, "status_code", 200)
                detail = _error_detail(resp).lower() if status == 400 else ""
            if status == 400 and "model is not supported" in detail:
                # This id has been retired for ChatGPT accounts — remember and
                # try the next rung.
                _CHATGPT_REJECTED.add(model)
                last_err = _error_detail(resp)
                continue
            break  # success, or a non-model error worth surfacing as-is
        if status >= 400:
            # Typed error so the router classifies transient (429/5xx) vs
            # permanent (400/401) by STATUS, and honours any Retry-After.
            detail = _error_detail(resp) if resp is not None else last_err
            if resp is not None:
                raise provider_error_from_response("openai (ChatGPT backend)", resp, detail)
            raise ProviderError(
                f"openai (ChatGPT backend) API error {status}: {detail}",
                status_code=status,
            )
        if model not in _CHATGPT_KNOWN_GOOD:
            _CHATGPT_KNOWN_GOOD.insert(0, model)  # remember what works
        return self._parse_sse(getattr(resp, "text", "") or "")

    # -- the interface ------------------------------------------------------
    def _own_work(self) -> Any:
        """Next leaps 42-a (D-42.1): a call to one of the user's OWN model
        servers (a budgeted adapter: ``custom``, ``ollama``, every
        ``fleet-*`` node) is this computer's own work while it runs, so a
        paired computer's request through the relay waits for it
        (``providers/own_work``). A hosted provider holds nothing."""
        if self._reply_budget is None:
            return contextlib.nullcontext()
        from ..own_work import own_call

        return own_call(self._endpoint)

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
    ) -> LLMResponse:
        with self._own_work():
            return await self._complete_once(
                system=system, messages=messages, tools=tools, response_format=response_format,
                tool_choice=tool_choice, extra_body=extra_body, reasoning=reasoning, think=think,
                sampling=sampling, slot_id=slot_id,
            )

    async def _complete_once(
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
    ) -> LLMResponse:
        # Resolve the credential off the loop — for an OAuth provider this may
        # trigger a blocking token refresh that must not stall the event loop.
        key = await asyncio.to_thread(self._resolve_key)
        # A ChatGPT-account OAuth token can't call api.openai.com — route it to
        # the Codex backend (subscription-billed inference). Only for the real
        # OpenAI provider on the hosted endpoint (never Ollama/xAI base_urls).
        if (
            key
            and self.provider == "openai"
            and self._endpoint == _ENDPOINT
            and _is_chatgpt_token(key)
        ):
            # ChatGPT-account (subscription) backend: guided-decoding knobs are
            # out of scope for the Responses ladder this wave — accepted, DROPPED.
            return await self._complete_chatgpt(
                token=key, system=system, messages=messages, tools=tools,
                reasoning=reasoning,
            )
        await self._preflight_endpoint(key)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif self._endpoint == _ENDPOINT:
            # The hosted OpenAI endpoint requires a key; a custom base_url
            # (e.g. a local Ollama server) authenticates without one, so we
            # only fail closed when targeting OpenAI itself.
            raise RuntimeError(
                "OpenAIAdapter: no API key (set api_key= or wire a credential())"
            )
        replay_rc = (
            _replays_reasoning_content(self.model)
            and (self._endpoint, self.model) not in _NO_REPLAY_REASONING_MODELS
        )
        wire = self._to_openai_messages(system, messages, replay_reasoning=replay_rc)
        has_msg_rc = replay_rc and any(
            isinstance(m, dict) and "reasoning_content" in m for m in wire
        )
        tools_wire = self._to_openai_tools(tools) if tools else None
        # v1.387.0: a local endpoint's reply budget (the fixed max_tokens for
        # a hosted provider — byte-identical); `raw_prompt` is what a
        # refusal's one retry below is measured against. Review: NOT streamed
        # — at most the old 4,096 (`reply_budget.NON_STREAM_CAP`).
        limit, raw_prompt = self._reply_limit(wire, tools_wire, stream=False)
        body: dict[str, Any] = {
            "model": self.model,
            self._token_limit_field(): limit,
            "messages": wire,
        }
        if tools:
            body["tools"] = tools_wire
        # Guided-decoding knobs (v1.203.0): response_format is the portable
        # OpenAI form; extra_body carries server-specific keys (vLLM
        # guided_json/guided_grammar, llama.cpp grammar) and is applied last,
        # so it wins any key clash. Defaults (None) add NOTHING — the wire
        # payload stays byte-identical (pinned).
        local_non_cloud = self._is_local_server()
        if response_format is not None:
            if not (local_non_cloud and (self._endpoint, self.model) in _NO_RESPONSE_FORMAT_MODELS):
                body["response_format"] = response_format
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
        defaults = self._extra_body_defaults()
        if defaults:
            body.update(defaults)
        if extra_body:
            body.update(extra_body)
        explicit_extra = frozenset(extra_body.keys()) if isinstance(extra_body, dict) else frozenset()
        injected_min_p = self._apply_sampling(body, sampling)
        injected_slot = self._apply_slot_id(body, slot_id, explicit_extra_keys=explicit_extra)
        # THE REASONING LEVEL (v1.263.0): the chat-completions spelling. Only
        # when the user picked one and this (endpoint, model) has not already
        # rejected it (matching _stream_once); a server that refuses it gets
        # ONE retry without it (below) — the answer beats the knob.
        if reasoning and (self._endpoint, self.model) not in _NO_REASONING_MODELS:
            body[_REASONING_FIELD] = reasoning
        injected_ctk = self._apply_think_kw(body, think)
        complete_kw = self._complete_kw()
        swapped_tokens = False
        stripped_reasoning = False
        stripped_ctk = False
        stripped_min_p = False
        stripped_slot = False
        stripped_msg_rc = False
        rf_retries = 0
        budget_retried = False
        resp: Any = None
        status = 200
        # Order-independent bounded 400 compatibility retry loop (mirrors
        # _stream_once) so servers validating injected fields in any order
        # recover cleanly without wasting retries or looping.
        for _ in range(8):
            resp = await self._client().post(
                self._endpoint,
                headers=headers,
                json=body,
                **complete_kw,
            )
            status = getattr(resp, "status_code", 200)
            if status != 400:
                break
            detail_short = _error_detail(resp)
            if (
                not swapped_tokens
                and _MAX_TOKENS_FIELD in body
                and _wants_completion_tokens(detail_short)
            ):
                self._remember_completion_tokens()
                body = _swap_token_limit(body)
                swapped_tokens = True
                continue
            if (
                not stripped_reasoning
                and _REASONING_FIELD in body
                and _rejects_reasoning(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_REASONING_MODELS.add((self._endpoint, self.model))
                body = {k: v for k, v in body.items() if k != _REASONING_FIELD}
                stripped_reasoning = True
                continue
            if (
                not stripped_ctk
                and injected_ctk
                and _rejects_chat_template_kwargs(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_CHAT_TEMPLATE_KWARGS_MODELS.add((self._endpoint, self.model))
                body = _strip_enable_thinking(body)
                stripped_ctk = True
                continue
            if (
                not stripped_min_p
                and injected_min_p
                and _rejects_min_p(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_MIN_P_MODELS.add((self._endpoint, self.model))
                body = {k: v for k, v in body.items() if k != "min_p"}
                stripped_min_p = True
                continue
            if (
                not stripped_slot
                and injected_slot
                and _rejects_slot_fields(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_SLOT_MODELS.add((self._endpoint, self.model))
                body = _strip_slot_fields(body)
                stripped_slot = True
                continue
            if (
                rf_retries < 2
                and local_non_cloud
                and "response_format" in body
                and _rejects_response_format(detail_short)
            ):
                rf_retries += 1
                body, removed = _downgrade_response_format(body)
                if removed and self._should_memo_compat():
                    _NO_RESPONSE_FORMAT_MODELS.add((self._endpoint, self.model))
                continue
            if (
                not stripped_msg_rc
                and has_msg_rc
                and _rejects_reasoning_content(detail_short)
            ):
                if self._should_memo_compat():
                    _NO_REPLAY_REASONING_MODELS.add((self._endpoint, self.model))
                body = _strip_message_reasoning_content(body)
                stripped_msg_rc = True
                continue
            if not budget_retried:
                smaller = self._budget_retry_body(
                    body, _error_detail(resp, _BUDGET_DETAIL_CHARS), raw_prompt
                )
                if smaller is not None:
                    body = smaller
                    budget_retried = True
                    continue
            break
        if status >= 400:
            # Typed error (status + Retry-After) so the router fails over on a
            # transient 429/5xx and raises honestly on a permanent 4xx — never a
            # blank successful reply. Transport/timeout errors propagate as their
            # native httpx types, which the router also classifies as transient.
            raise provider_error_from_response(self.provider, resp, _error_detail(resp))
        try:
            _data = resp.json()
        except ValueError as exc:
            raise ProviderError(
                f"{self.provider}: invalid JSON in HTTP 200 response",
                status_code=502,
                transient=True,
            ) from exc
        if not isinstance(_data, dict):
            raise ProviderError(
                f"{self.provider}: invalid JSON in HTTP 200 response",
                status_code=502,
                transient=True,
            )
        if _data.get("error"):
            raise _stream_error(self.provider, _data["error"], resp)
        return self._stamp_budget(
            self._note_reuse(self._parse(_data, model=self.model), _data), body
        )

    def _note_reuse(self, response: LLMResponse, data: Any) -> LLMResponse:
        """How much of the prompt the server read from its saved copy, when
        the server says so (``usage.prompt_tokens_details.cached_tokens``:
        vLLM, LiteLLM and OpenAI all report it there, a PART of
        ``prompt_tokens``). Recorded as ``cache_read_input_tokens`` ONLY for a
        model that costs nothing here (no price row, or a row that charges
        nothing for input: a model server of the user's own): a reuse count
        changes what a priced reply costs, and the price table holds no reuse
        price for these vendors, so a priced model's usage is left as it was. A count the server did not send is never written (a reply's
        record then reads "not reported", never 0). Never raises."""
        try:
            usage = data.get("usage") if isinstance(data, dict) else None
            details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            if cached is None and isinstance(data, dict):
                # llama.cpp / llama-server reports prompt KV-cache reuse in timings.cache_n.
                timings = data.get("timings")
                if isinstance(timings, dict):
                    cached = timings.get("cache_n")
            if isinstance(cached, bool) or not isinstance(cached, int) or cached < 0:
                return response
            from ...eval import pricing as _pricing

            price = _pricing._match(self.provider, self.model)
            if price is not None and (_charge(price, "input") > 0 or _charge(price, "cache_read") > 0):
                return response
            response.usage["cache_read_input_tokens"] = min(cached, int(response.usage.get("input_tokens", 0) or 0))
        except Exception:  # noqa: BLE001 - a count that cannot be read is not recorded
            pass
        return response

    def _stamp_budget(self, response: LLMResponse, body: dict[str, Any]) -> LLMResponse:
        """v1.387.0: a budgeted reply carries the output budget it was given
        (``extra["max_tokens"]``) so a cut-off note can name the limit. Hosted
        providers' responses are untouched."""
        if self._reply_budget is not None:
            limit = body.get(_MAX_TOKENS_FIELD, body.get(_COMPLETION_TOKENS_FIELD))
            if isinstance(limit, int):
                response.extra["max_tokens"] = limit
        return response

    # -- token streaming (FX-01) --------------------------------------------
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
    ) -> AsyncIterator[dict[str, Any]]:
        """:meth:`_stream_once`, held as this computer's own work while it
        runs (next leaps 42-a, D-42.1: :meth:`_own_work`)."""
        with self._own_work():
            async with contextlib.aclosing(self._stream_once(
                system=system, messages=messages, tools=tools, response_format=response_format,
                tool_choice=tool_choice, extra_body=extra_body, reasoning=reasoning, think=think,
                sampling=sampling, slot_id=slot_id,
            )) as frames:
                async for frame in frames:
                    yield frame

    async def _stream_once(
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
    ) -> AsyncIterator[dict[str, Any]]:
        """Real token streaming for every backend this adapter serves.

        Chat Completions (hosted OpenAI, Ollama, xAI, OpenRouter, any
        OpenAI-compatible ``base_url``) streams via ``client.stream`` with
        ``stream: true`` + ``stream_options.include_usage``; a ChatGPT-account
        OAuth token routes to the Codex Responses backend (:meth:`_stream_chatgpt`,
        keeping the model ladder). Yields ``{"type":"text", ...}`` deltas then one
        ``{"type":"final","response": LLMResponse}`` byte-identical to what
        :meth:`complete` returns for the same call. A real failure raises a typed
        error (as complete() does) — a stream NEVER fabricates output.
        """
        # Resolve off the loop — an OAuth provider may block on a token refresh.
        key = await asyncio.to_thread(self._resolve_key)
        # A ChatGPT-account OAuth token can't call api.openai.com — route it to
        # the Codex backend, exactly as complete() does (real OpenAI provider on
        # the hosted endpoint only, never an Ollama/xAI base_url).
        if (
            key
            and self.provider == "openai"
            and self._endpoint == _ENDPOINT
            and _is_chatgpt_token(key)
        ):
            # ChatGPT-account (subscription) backend: guided-decoding knobs are
            # out of scope for the Responses ladder this wave — accepted, DROPPED.
            async for frame in self._stream_chatgpt(
                token=key, system=system, messages=messages, tools=tools,
                reasoning=reasoning,
            ):
                yield frame
            return
        await self._preflight_endpoint(key)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif self._endpoint == _ENDPOINT:
            raise RuntimeError(
                "OpenAIAdapter: no API key (set api_key= or wire a credential())"
            )
        replay_rc = (
            _replays_reasoning_content(self.model)
            and (self._endpoint, self.model) not in _NO_REPLAY_REASONING_MODELS
        )
        wire = self._to_openai_messages(system, messages, replay_reasoning=replay_rc)
        has_msg_rc = replay_rc and any(
            isinstance(m, dict) and "reasoning_content" in m for m in wire
        )
        tools_wire = self._to_openai_tools(tools) if tools else None
        # v1.387.0 — the same budget complete() asks for (fixed for a hosted
        # provider, byte-identical).
        limit, raw_prompt = self._reply_limit(wire, tools_wire)
        body: dict[str, Any] = {
            "model": self.model,
            self._token_limit_field(): limit,
            "messages": wire,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = tools_wire
        # Guided-decoding knobs (v1.203.0) — same contract as complete():
        # response_format is the portable OpenAI form; extra_body carries
        # server-specific keys (vLLM guided_json/guided_grammar, llama.cpp
        # grammar) and is applied last, so it wins any key clash. None adds
        # nothing (byte-identical wire payload, pinned).
        local_non_cloud = self._is_local_server()
        if response_format is not None:
            if not (local_non_cloud and (self._endpoint, self.model) in _NO_RESPONSE_FORMAT_MODELS):
                body["response_format"] = response_format
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
        defaults = self._extra_body_defaults()
        if defaults:
            body.update(defaults)
        if extra_body:
            body.update(extra_body)
        explicit_extra = frozenset(extra_body.keys()) if isinstance(extra_body, dict) else frozenset()
        injected_min_p = self._apply_sampling(body, sampling)
        injected_slot = self._apply_slot_id(body, slot_id, explicit_extra_keys=explicit_extra)
        # THE REASONING LEVEL (v1.263.0) — same contract as complete().
        if reasoning and (self._endpoint, self.model) not in _NO_REASONING_MODELS:
            body[_REASONING_FIELD] = reasoning
        injected_ctk = self._apply_think_kw(body, think)
        if self._endpoint in _NO_STREAM_OPTIONS_ENDPOINTS:
            body.pop("stream_options", None)
        # Some local OpenAI-compat servers reject `stream_options` outright
        # (older Ollama builds, some llama.cpp gateways 400 on it). Attempt
        # WITH it first (usage accounting), and on a 400 from a NON-hosted
        # endpoint retry once WITHOUT — real streaming beats usage numbers.
        attempts: list[dict[str, Any]] = [body]
        if self._endpoint != _ENDPOINT and "stream_options" in body:
            slim = dict(body)
            slim.pop("stream_options", None)
            attempts.append(slim)
        # And every attempt again WITHOUT the reasoning parameter, last: a
        # server that refuses it 400s, the ladder walks on, the answer arrives.
        if _REASONING_FIELD in body:
            attempts += [
                {k: v for k, v in a.items() if k != _REASONING_FIELD} for a in list(attempts)
            ]
        # `attempts` GROWS: a "use max_completion_tokens" 400 splices a swapped
        # retry in ahead of any remaining attempt (which is swapped too — the
        # server has told us which name it speaks).
        i = 0
        budget_retried = False  # v1.387.0: the budget retry happens ONCE
        ctk_retried = False  # v1.795.0: chat_template_kwargs strip happens ONCE
        min_p_retried = False
        slot_retried = False
        msg_rc_retried = False
        rf_retries = 0
        while i < len(attempts):
            attempt_body = attempts[i]
            async with self._client().stream(
                "POST", self._endpoint, headers=headers, json=attempt_body,
                **self._stream_kw(),
            ) as resp:
                status = getattr(resp, "status_code", 200)
                if status >= 400:
                    # A streamed response body isn't auto-read: load a bounded
                    # prefix (C22-B13), then raise a typed error so the router
                    # fails over on a transient 429/5xx and raises honestly on
                    # a permanent 4xx — never a blank reply.
                    await _read_bounded_error_body(resp)
                    detail_short = _error_detail(resp)
                    if (
                        status == 400
                        and _MAX_TOKENS_FIELD in attempt_body
                        and _wants_completion_tokens(detail_short)
                    ):
                        self._remember_completion_tokens()
                        attempts[i + 1 :] = [
                            _swap_token_limit(b)
                            for b in (attempt_body, *attempts[i + 1 :])
                        ]
                    elif (
                        status == 400
                        and injected_ctk
                        and not ctk_retried
                        and _rejects_chat_template_kwargs(detail_short)
                    ):
                        if self._should_memo_compat():
                            _NO_CHAT_TEMPLATE_KWARGS_MODELS.add((self._endpoint, self.model))
                        ctk_retried = True
                        attempts[i + 1 :] = [
                            _strip_enable_thinking(b)
                            for b in (attempt_body, *attempts[i + 1 :])
                        ]
                    elif (
                        status == 400
                        and injected_min_p
                        and not min_p_retried
                        and _rejects_min_p(detail_short)
                    ):
                        if self._should_memo_compat():
                            _NO_MIN_P_MODELS.add((self._endpoint, self.model))
                        min_p_retried = True
                        attempts[i + 1 :] = [
                            {k: v for k, v in b.items() if k != "min_p"}
                            for b in (attempt_body, *attempts[i + 1 :])
                        ]
                    elif (
                        status == 400
                        and injected_slot
                        and not slot_retried
                        and _rejects_slot_fields(detail_short)
                    ):
                        if self._should_memo_compat():
                            _NO_SLOT_MODELS.add((self._endpoint, self.model))
                        slot_retried = True
                        attempts[i + 1 :] = [
                            _strip_slot_fields(b)
                            for b in (attempt_body, *attempts[i + 1 :])
                        ]
                    elif (
                        status == 400
                        and local_non_cloud
                        and "response_format" in attempt_body
                        and rf_retries < 2
                        and _rejects_response_format(detail_short)
                    ):
                        rf_retries += 1
                        next_body, removed = _downgrade_response_format(attempt_body)
                        if removed and self._should_memo_compat():
                            _NO_RESPONSE_FORMAT_MODELS.add((self._endpoint, self.model))
                        attempts[i + 1 :] = [next_body] + [
                            _downgrade_response_format(b)[0] for b in attempts[i + 1 :]
                        ]
                    elif (
                        status == 400
                        and has_msg_rc
                        and not msg_rc_retried
                        and _rejects_reasoning_content(detail_short)
                    ):
                        if self._should_memo_compat():
                            _NO_REPLAY_REASONING_MODELS.add((self._endpoint, self.model))
                        msg_rc_retried = True
                        attempts[i + 1 :] = [
                            _strip_message_reasoning_content(b)
                            for b in (attempt_body, *attempts[i + 1 :])
                        ]
                    elif status == 400 and not budget_retried:
                        # v1.387.0 — the stream half of complete()'s retry:
                        # the budget the server says fits, spliced in ahead of
                        # every remaining attempt (each of which takes it).
                        smaller = self._budget_retry_body(
                            attempt_body, _error_detail(resp, _BUDGET_DETAIL_CHARS), raw_prompt
                        )
                        if smaller is not None:
                            budget_retried = True
                            field = next(
                                f for f in (_MAX_TOKENS_FIELD, _COMPLETION_TOKENS_FIELD)
                                if f in smaller
                            )
                            attempts[i + 1 :] = [smaller] + [
                                {**b, field: smaller[field]} if field in b else b
                                for b in attempts[i + 1 :]
                            ]
                    if status == 400 and i + 1 < len(attempts):
                        i += 1
                        continue  # retry (swapped field / without stream_options)
                    raise provider_error_from_response(
                        self.provider, resp, detail_short
                    )
                if i > 0 and self._endpoint != _ENDPOINT and self._should_memo_compat():
                    if "stream_options" not in attempt_body and "stream_options" in body:
                        _NO_STREAM_OPTIONS_ENDPOINTS.add(self._endpoint)
                    if _REASONING_FIELD not in attempt_body and _REASONING_FIELD in body:
                        _NO_REASONING_MODELS.add((self._endpoint, self.model))
                async for frame in self._consume_chat_stream(resp):
                    if frame.get("type") == "final":
                        # v1.387.0 — the budget this answer was given.
                        self._stamp_budget(frame["response"], attempt_body)
                    yield frame
                return

    async def _consume_chat_stream(
        self, resp: Any
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield text deltas from a chat/completions SSE response, then the final.

        Accumulates ``choices[0].delta.content`` (text) and
        ``choices[0].delta.tool_calls[]`` (by index) plus the trailing
        ``include_usage`` chunk, then rebuilds the non-streaming message shape and
        reuses :meth:`_parse` so the final ``LLMResponse`` is byte-identical to the
        non-streaming path.
        """
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        #: v1.378.0: a streamed `refusal` (the model declined) — rebuilt onto
        #: the message so _parse raises the typed refusal like complete().
        refusal_parts: list[str] = []
        tool_accum: dict[int, dict[str, str]] = {}
        last_tool_idx: int | None = None
        id_to_idx: dict[str, int] = {}
        index_remap: dict[int, int] = {}
        finish_reason: str | None = None
        usage: dict[str, Any] = {}
        timings: dict[str, Any] | None = None
        stats: dict[str, Any] | None = None
        saw_sse = False
        saw_done = False
        raw_tail: list[str] = []  # non-SSE body lines (the fallback below)
        text_loop = StreamRepetitionDetector()
        think_loop = StreamRepetitionDetector(
            min_total_chars=StreamRepetitionDetector.THINKING_LOOP_MIN_CHARS
        )
        repetition_aborted = False
        async for line in resp.aiter_lines():
            s = line.strip()
            if not s.startswith("data:"):
                # A server that IGNORES `stream:true` returns one plain JSON
                # body with no data: framing — keep it for the fallback parse.
                if s and not saw_sse and len(raw_tail) < 4000:
                    raw_tail.append(line)
                continue
            saw_sse = True
            payload = s[len("data:") :].strip()
            if payload == "[DONE]":
                saw_done = True
                continue
            if not payload:
                continue
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            u = chunk.get("usage")
            if isinstance(u, dict) and u:
                usage = u  # the include_usage chunk (choices == [])
            t = chunk.get("timings")
            if isinstance(t, dict):
                timings = t
            st = chunk.get("stats")
            if isinstance(st, dict):
                stats = st
            # C17-B7 (P1) / v1.387.0 review: a server (a LiteLLM proxy or
            # OpenRouter upstream that failed mid-stream) can send
            # `data: {"error": {...}}` EITHER with empty choices OR alongside
            # a final choice (`finish_reason: "error"`). Check chunk["error"]
            # BEFORE branching on choices so a partial answer is never returned
            # as a finished success.
            err = chunk.get("error")
            if err:
                raise _stream_error(self.provider, err, resp)
            raw_choices = chunk.get("choices")
            choices = raw_choices if isinstance(raw_choices, list) else []
            if not choices:
                continue
            choice0 = choices[0]
            if not isinstance(choice0, dict):
                continue
            if choice0.get("error"):
                raise _stream_error(self.provider, choice0["error"], resp)
            raw_delta = choice0.get("delta")
            delta = raw_delta if isinstance(raw_delta, dict) else {}
            # v1.323.0: reasoning text streams as `thinking` frames —
            # display-only, never part of the answer.
            reasoning_piece = _reasoning_of(delta)
            if reasoning_piece:
                if think_loop.feed(reasoning_piece):
                    repetition_aborted = True
                    finish_reason = "stop"
                    break
                thinking_parts.append(reasoning_piece)
                yield {"type": "thinking", "text": reasoning_piece}
            content = delta.get("content")
            if isinstance(content, str) and content:
                if text_loop.feed(content):
                    repetition_aborted = True
                    finish_reason = "stop"
                    break
                text_parts.append(content)
                yield {"type": "text", "text": content}
            if isinstance(delta.get("refusal"), str) and delta["refusal"]:
                refusal_parts.append(delta["refusal"])
            raw_tcs = delta.get("tool_calls")
            for tc in (raw_tcs if isinstance(raw_tcs, list) else []):
                if not isinstance(tc, dict):
                    continue
                # C12-B8: normalize missing/null/colliding tool-call indices so
                # distinct calls never cross-wire arguments or crash sorted().
                tc_id = str(tc.get("id") or "")
                raw_idx = tc.get("index")
                fn = tc.get("function") or {}
                fn_name = (
                    fn.get("name")
                    if isinstance(fn, dict) and isinstance(fn.get("name"), str)
                    else ""
                )
                if isinstance(raw_idx, int) and not isinstance(raw_idx, bool):
                    if tc_id and tc_id in id_to_idx:
                        idx = id_to_idx[tc_id]
                    else:
                        mapped = index_remap.get(raw_idx, raw_idx)
                        existing = tool_accum.get(mapped)
                        if existing is not None and (
                            (
                                tc_id
                                and (
                                    (existing["id"] and existing["id"] != tc_id)
                                    or (not existing["id"] and (existing["name"] or existing["args"]))
                                )
                            )
                            or (fn_name and existing["name"] and existing["name"] != fn_name)
                        ):
                            idx = max(tool_accum, default=-1) + 1
                            index_remap[raw_idx] = idx
                        else:
                            idx = mapped
                            index_remap[raw_idx] = idx
                else:
                    if tc_id and tc_id in id_to_idx:
                        idx = id_to_idx[tc_id]
                    elif tc_id:
                        if (
                            last_tool_idx is not None
                            and last_tool_idx in tool_accum
                            and not tool_accum[last_tool_idx]["id"]
                            and not tool_accum[last_tool_idx]["name"]
                            and not tool_accum[last_tool_idx]["args"]
                        ):
                            idx = last_tool_idx
                        else:
                            idx = max(tool_accum, default=-1) + 1
                    elif last_tool_idx is not None and last_tool_idx in tool_accum:
                        if fn_name and tool_accum[last_tool_idx]["name"]:
                            idx = max(tool_accum, default=-1) + 1
                        else:
                            idx = last_tool_idx
                    else:
                        idx = 0
                slot = tool_accum.setdefault(idx, {"id": "", "name": "", "args": ""})
                if tc_id and not slot["id"]:
                    slot["id"] = tc_id
                    id_to_idx[tc_id] = idx
                if isinstance(fn, dict):
                    fn_n = fn.get("name")
                    if isinstance(fn_n, str) and fn_n and not slot["name"]:
                        slot["name"] = fn_n
                    fn_a = fn.get("arguments")
                    if isinstance(fn_a, str) and fn_a:
                        slot["args"] += fn_a
                last_tool_idx = idx
            if choice0.get("finish_reason"):
                finish_reason = choice0["finish_reason"]
                if finish_reason == "error":
                    raise _stream_error(
                        self.provider,
                        choice0.get("error")
                        or chunk.get("error")
                        or {"message": "provider reported stream error"},
                        resp,
                    )
        # NON-SSE FALLBACK: the server ignored `stream:true` and answered with
        # one plain JSON body. Before this, that yielded zero text frames and
        # an empty final — a silent degrade that read as a dead model. Parse
        # the body and degrade to single-chunk HONESTLY.
        if not saw_sse and raw_tail:
            try:
                data = json.loads("\n".join(raw_tail))
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                if data.get("error"):
                    raise _stream_error(self.provider, data["error"], resp)
                if data.get("choices"):
                    final = self._note_reuse(self._parse(data, model=self.model), data)
                    if final.thinking:
                        yield {"type": "thinking", "text": final.thinking}
                    if final.text:
                        yield {"type": "text", "text": final.text}
                    yield {"type": "final", "response": final}
                    return
        # Reconstruct the aggregate message and route it through _parse so text,
        # tool calls, usage, and the finish-reason mapping match complete().
        message: dict[str, Any] = {"content": "".join(text_parts)}
        if refusal_parts:
            message["refusal"] = "".join(refusal_parts)
        if thinking_parts:
            message["reasoning_content"] = "".join(thinking_parts)
        if tool_accum:
            message["tool_calls"] = [
                {
                    "id": slot["id"],
                    "type": "function",
                    "function": {"name": slot["name"], "arguments": slot["args"]},
                }
                for _, slot in sorted(tool_accum.items())
            ]
        if finish_reason is None:
            # v1.387.0 review & C7-B4: the stream ENDED without the server
            # saying why (a dropped connection). A call whose arguments stop
            # before their JSON closes was being WRITTEN when it ended: never
            # run (the lenient ladder could otherwise run part of it). Likewise,
            # when no `[DONE]` sentinel arrived either, a tool-call header whose
            # argument payload never arrived (`""` or empty `{}`) or lacks a
            # complete JSON object is a premature SSE EOF — raise instead of
            # silently executing the aborted call with empty `{}` arguments.
            # (Servers that omit finish_reason/[DONE] but deliver complete,
            # non-empty closed JSON arguments still arrive unchanged.)
            open_calls = [
                slot["name"] or "tool" for _, slot in sorted(tool_accum.items())
                if unterminated_arguments(slot["args"])
            ]
            if open_calls:
                import httpx

                raise httpx.RemoteProtocolError(
                    f"{self.provider}: the answer stopped in the middle of its "
                    f"{', '.join(dict.fromkeys(open_calls))} call before the server said it "
                    "was done, so nothing from that call was run"
                )
            if not saw_done:
                if not tool_accum:
                    import httpx

                    raise httpx.RemoteProtocolError(
                        f"{self.provider}: stream ended before the server reported done"
                    )
                from ...core.jsonish import loads_object

                incomplete_calls: list[str] = []
                for _, slot in sorted(tool_accum.items()):
                    raw_args = (slot["args"] or "").strip()
                    name = (slot["name"] or "").strip()
                    parsed_args = loads_object(raw_args) if raw_args else None
                    if (
                        not name
                        or not raw_args
                        or not (raw_args.startswith("{") and raw_args.endswith("}"))
                        or not isinstance(parsed_args, dict)
                        or not parsed_args
                    ):
                        incomplete_calls.append(name or "tool")
                if incomplete_calls:
                    import httpx

                    raise httpx.RemoteProtocolError(
                        f"{self.provider}: stream ended before the server reported done "
                        f"for {', '.join(dict.fromkeys(incomplete_calls))} call, "
                        "so nothing from that call was run"
                    )
            finish_reason = "tool_calls" if tool_accum else "stop"
        data: dict[str, Any] = {
            "choices": [{"message": message, "finish_reason": finish_reason}],
            "usage": usage,
        }
        if timings is not None:
            data["timings"] = timings
        if stats is not None:
            data["stats"] = stats
        final = self._note_reuse(self._parse(data, model=self.model), data)
        if repetition_aborted:
            final.extra["repetition_aborted"] = True
        yield {"type": "final", "response": final}

    async def _stream_chatgpt(
        self,
        *,
        token: str,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Token-stream the Codex (ChatGPT-subscription) backend.

        Uses the SAME model ladder + instructions self-heal as
        :meth:`_complete_chatgpt`, but streaming begins only AFTER a ladder rung
        returns 200. Text deltas come from ``response.output_text.delta`` events;
        the final ``LLMResponse`` is rebuilt from the trailing
        ``response.completed`` via :meth:`_parse_sse`, so it is identical to
        the non-streaming path.
        """
        account_id = _chatgpt_account_id(token)
        if not account_id:
            raise RuntimeError(
                "openai (ChatGPT backend): the OAuth token carries no "
                "chatgpt_account_id claim — reconnect on the Connections page, "
                "or use an API key."
            )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "chatgpt-account-id": account_id,
            "OpenAI-Beta": "responses=experimental",
            "Accept": "text/event-stream",
        }
        ladder: list[str] = []
        if self.model.startswith(_CHATGPT_MODEL_PREFIXES):
            ladder.append(self.model)
        ladder.extend(_CHATGPT_KNOWN_GOOD)
        ladder.extend(_CHATGPT_FALLBACK_MODELS)
        seen: set[str] = set()
        candidates = [
            m for m in ladder
            if not (m in seen or seen.add(m)) and m not in _CHATGPT_REJECTED
        ] or [_CHATGPT_DEFAULT_MODEL]

        base_input = self._to_responses_input(messages)
        tools_shaped = self._to_responses_tools(tools)
        last_err = ""
        for model in candidates:
            instructions: str = system or ""
            input_items: list[dict[str, Any]] = base_input
            healed = False
            while True:
                body: dict[str, Any] = {
                    "model": model,
                    "instructions": instructions,
                    "input": input_items,
                    "tools": tools_shaped,
                    "tool_choice": "auto",
                    "parallel_tool_calls": False,
                    "store": False,  # the backend keeps no server-side state
                    "stream": True,  # the endpoint is SSE-only
                    "include": ["reasoning.encrypted_content"],
                    # v1.263.0: the Responses spelling of the reasoning level.
                    **({"reasoning": {"effort": reasoning}} if reasoning else {}),
                }
                async with self._client().stream(
                    "POST", _CHATGPT_ENDPOINT, headers=headers, json=body
                ) as resp:
                    status = getattr(resp, "status_code", 200)
                    if status >= 400:
                        await _read_bounded_error_body(resp)  # bounded streamed error read
                        detail = _error_detail(resp)
                        detail_l = detail.lower()
                        if (
                            status == 400
                            and "instruction" in detail_l
                            and not healed
                        ):
                            # The backend rejected the custom instructions field —
                            # retry this SAME rung once with the system prompt
                            # demoted to a developer message (mirrors complete()).
                            healed = True
                            instructions = ""
                            input_items = [
                                {
                                    "type": "message",
                                    "role": "developer",
                                    "content": [
                                        {"type": "input_text", "text": system}
                                    ],
                                },
                                *base_input,
                            ]
                            continue
                        if status == 400 and "model is not supported" in detail_l:
                            _CHATGPT_REJECTED.add(model)
                            last_err = detail
                            break  # advance to the next ladder rung
                        # Any other error surfaces honestly (typed for the router).
                        raise provider_error_from_response(
                            "openai (ChatGPT backend)", resp, detail
                        )
                    # 200 — this rung works; remember it, then stream it.
                    if model not in _CHATGPT_KNOWN_GOOD:
                        _CHATGPT_KNOWN_GOOD.insert(0, model)
                    async for frame in self._consume_responses_stream(resp):
                        yield frame
                    return
        # Every candidate was retired — raise a permanent (400) error honestly.
        raise ProviderError(
            "openai (ChatGPT backend) API error 400: "
            + (last_err or "all candidate models were rejected"),
            status_code=400,
        )

    async def _consume_responses_stream(
        self, resp: Any
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield text deltas from a Codex Responses SSE stream, then the final.

        ``response.output_text.delta`` events stream incremental text; the
        trailing ``response.completed`` / ``response.incomplete`` object is
        captured inline in the SAME single JSON parse pass and finalized via
        :meth:`_parse_completed_response` (matching :meth:`_parse_sse` byte for
        byte without re-parsing the entire SSE stream).
        """
        completed: dict[str, Any] | None = None
        incomplete_reason: Any = None
        incomplete_text = ""
        failed_error: ProviderError | None = None
        preview_chunks: list[str] = []
        preview_len = 0
        async for line in resp.aiter_lines():
            if preview_len < 320:
                preview_chunks.append(line)
                preview_len += len(line) + 1
            s = line.strip()
            if not s.startswith("data:"):
                continue
            payload = s[len("data:") :].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "response.output_text.delta":
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    yield {"type": "text", "text": delta}
            elif etype in _RESPONSES_REASONING_DELTAS:
                # v1.323.0: reasoning (summary) text, display-only. This
                # adapter does not ASK for summaries (no `reasoning.summary`
                # in the request — a new parameter could 400 a backend that
                # works today), so these arrive only when the backend sends
                # them on its own.
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    yield {"type": "thinking", "text": delta}
            elif etype == "response.completed":
                resp_cand = event.get("response")
                completed = resp_cand if isinstance(resp_cand, dict) else {}
            elif etype == "response.failed":
                resp_obj = event.get("response") or {}
                err_obj = (
                    resp_obj.get("error")
                    if isinstance(resp_obj, dict) and resp_obj.get("error") is not None
                    else event.get("error") or event
                )
                failed_error = _responses_sse_error("openai (ChatGPT backend)", err_obj, resp)
            elif etype == "error":
                failed_error = _responses_sse_error(
                    "openai (ChatGPT backend)", event.get("error") or event, resp
                )
            elif etype == "response.incomplete":
                resp_obj = event.get("response") or {}
                if _incomplete_for_tokens(resp_obj):
                    completed = resp_obj
                elif isinstance(resp_obj, dict):
                    details = resp_obj.get("incomplete_details") or {}
                    if isinstance(details, dict):
                        incomplete_reason = details.get("reason")
                    incomplete_text = self._incomplete_text_from(resp_obj)
        final = self._parse_completed_response(
            completed,
            incomplete_reason,
            incomplete_text,
            "\n".join(preview_chunks),
            failed_error=failed_error,
        )
        yield {"type": "final", "response": final}
