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
from collections.abc import AsyncIterator
from typing import Any, Callable

from .base import (
    LLMMessage,
    LLMResponse,
    ProviderError,
    StreamRepetitionDetector,
    ToolCall,
    provider_error_from_response,
    scrub_sent_credentials,
)
from .openai import OpenAIAdapter, _error_detail

#: Safe default ``options.num_ctx`` requested when Ollama is cold/unknown or
#: stuck at its 4,096 default. Large enough for real coding turns without
#: blowing up KV-cache VRAM on consumer GPUs (clamped to probed ``/api/show``
#: context length when smaller).
DEFAULT_OLLAMA_NUM_CTX = 32_768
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

#: Model name fragments that support Ollama's native ``think`` flag.
_THINKING_MODEL_HINTS = (
    "qwen3",
    "qwq",
    "deepseek-r1",
    "deepseek_r1",
    "r1",
    "gpt-oss",
    "gpt_oss",
    "cogito",
    "magistral",
    "thinking",
    "glm-4",
    "glm4",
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


def _rejects_think(detail: str) -> bool:
    d = str(detail or "").lower()
    return "think" in d and (
        "unknown" in d
        or "unsupported" in d
        or "not supported" in d
        or "does not support" in d
        or "invalid" in d
        or "unrecognized" in d
        or "cannot" in d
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


def _parse_ollama_tool_calls(raw_calls: Any) -> tuple[list[ToolCall], bool]:
    """Parse native Ollama ``message.tool_calls`` into ``(calls, form_repaired)``."""
    if not isinstance(raw_calls, list) or not raw_calls:
        return [], False
    from ...core.jsonish import loads_object, unwrap_arguments

    calls: list[ToolCall] = []
    repaired = False
    for idx, tc in enumerate(raw_calls):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw_args = fn.get("arguments")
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

        if source in ("pin", "measured") and win is not None:
            chosen = win
        elif loaded_ctx is not None and loaded_ctx > OLLAMA_SILENT_DEFAULT_CTX:
            chosen = loaded_ctx
        elif loaded_ctx is None and win is not None and win > OLLAMA_SILENT_DEFAULT_CTX and source in ("endpoint", "envelope", "proxy"):
            # If the server/proxy already reported a loaded/active window > 4k,
            # clamp to our safe default unless show_max says smaller.
            chosen = min(win, DEFAULT_OLLAMA_NUM_CTX) if show_max is None else min(win, show_max, DEFAULT_OLLAMA_NUM_CTX)
        else:
            chosen = DEFAULT_OLLAMA_NUM_CTX
            if show_max is not None:
                chosen = min(chosen, show_max)
            elif win is not None and win > OLLAMA_SILENT_DEFAULT_CTX:
                chosen = min(chosen, win)

        if learned_ctx is not None and learned_ctx < chosen:
            chosen = learned_ctx
        return max(OLLAMA_MIN_NUM_CTX, chosen)

    def _use_native(self) -> bool:
        if not self._native_endpoint:
            return False
        if self._should_memo_compat() and self._native_endpoint in _NO_NATIVE_CHAT_ENDPOINTS:
            return False
        return True

    # -- wire shaping -------------------------------------------------------
    @staticmethod
    def _to_ollama_messages(system: str, messages: list[LLMMessage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if system:
            out.append({"role": "system", "content": system})
        for m in messages:
            if m.role == "tool":
                entry: dict[str, Any] = {"role": "tool", "content": m.content}
                if m.name:
                    entry["tool_name"] = m.name
                out.append(entry)
            elif m.role == "assistant" and m.tool_calls:
                out.append(
                    {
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
                )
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
    ) -> tuple[dict[str, Any], int, int]:
        wire = self._to_ollama_messages(system, messages)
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
        body: dict[str, Any] = {
            "model": self.model,
            "messages": wire,
            "stream": stream,
            "keep_alive": self._keep_alive,
            "options": options,
        }
        if tools_wire:
            body["tools"] = tools_wire
        fmt = _ollama_format(response_format)
        if fmt is not None:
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

    def _parse_ollama(
        self, data: dict[str, Any], *, num_ctx: int, limit: int, repetition_aborted: bool = False
    ) -> LLMResponse:
        msg = data.get("message") if isinstance(data.get("message"), dict) else {}
        text = str(msg.get("content") or "")
        thinking = str(msg.get("thinking") or "")
        calls, repaired = _parse_ollama_tool_calls(msg.get("tool_calls"))
        done_reason = str(data.get("done_reason") or "").strip().lower()
        if calls:
            finish = "tool_use"
        elif done_reason == "length":
            finish = "max_tokens"
        else:
            finish = "stop"
        usage, telemetry = _ollama_telemetry(data)
        extra: dict[str, Any] = {**telemetry, "num_ctx": num_ctx, "max_tokens": limit}
        if repetition_aborted:
            extra["repetition_aborted"] = True
        return LLMResponse(
            text=text,
            tool_calls=calls,
            finish_reason=finish,
            usage=usage,
            thinking=thinking,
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
    ) -> LLMResponse:
        with self._own_work():
            if not self._use_native():
                return await super()._complete_once(
                    system=system,
                    messages=messages,
                    tools=tools,
                    response_format=response_format,
                    tool_choice=tool_choice,
                    extra_body=extra_body,
                    reasoning=reasoning,
                    think=think,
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
    ) -> LLMResponse:
        key = await asyncio.to_thread(self._resolve_key)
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
        )
        resp = await self._client().post(
            self._native_endpoint,
            headers=headers,
            json=body,
        )
        status = getattr(resp, "status_code", 200)
        if status in (404, 405):
            if self._should_memo_compat():
                _NO_NATIVE_CHAT_ENDPOINTS.add(self._native_endpoint)
            return await super()._complete_once(
                system=system,
                messages=messages,
                tools=tools,
                response_format=response_format,
                tool_choice=tool_choice,
                extra_body=extra_body,
                reasoning=reasoning,
                think=think,
            )
        if status == 400 and "think" in body and _rejects_think(_error_detail(resp)):
            if self._should_memo_compat():
                _NO_THINK_MODELS.add((self._native_endpoint, self.model))
            body = {k: v for k, v in body.items() if k != "think"}
            resp = await self._client().post(
                self._native_endpoint,
                headers=headers,
                json=body,
            )
            status = getattr(resp, "status_code", 200)
        if status >= 400:
            raise provider_error_from_response(self.provider, resp, _error_detail(resp))
        data = resp.json()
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
    ) -> AsyncIterator[dict[str, Any]]:
        with self._own_work():
            if not self._use_native():
                async with contextlib.aclosing(
                    super()._stream_once(
                        system=system,
                        messages=messages,
                        tools=tools,
                        response_format=response_format,
                        tool_choice=tool_choice,
                        extra_body=extra_body,
                        reasoning=reasoning,
                        think=think,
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
    ) -> AsyncIterator[dict[str, Any]]:
        key = await asyncio.to_thread(self._resolve_key)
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
        )
        attempts: list[dict[str, Any]] = [body]
        if "think" in body:
            attempts.append({k: v for k, v in body.items() if k != "think"})
        fallback_compat = False
        for idx, attempt_body in enumerate(attempts):
            async with self._client().stream(
                "POST",
                self._native_endpoint,
                headers=headers,
                json=attempt_body,
                **self._stream_kw(),
            ) as resp:
                status = getattr(resp, "status_code", 200)
                if status in (404, 405):
                    await resp.aread()
                    if self._should_memo_compat():
                        _NO_NATIVE_CHAT_ENDPOINTS.add(self._native_endpoint)
                    fallback_compat = True
                    break
                if status >= 400:
                    await resp.aread()
                    detail = _error_detail(resp)
                    if (
                        status == 400
                        and "think" in attempt_body
                        and idx + 1 < len(attempts)
                        and _rejects_think(detail)
                    ):
                        if self._should_memo_compat():
                            _NO_THINK_MODELS.add((self._native_endpoint, self.model))
                        continue
                    raise provider_error_from_response(self.provider, resp, detail)
                async for frame in self._consume_ollama_stream(resp, num_ctx=num_ctx, limit=limit):
                    yield frame
                return
        if fallback_compat:
            async for frame in super()._stream_once(
                system=system,
                messages=messages,
                tools=tools,
                response_format=response_format,
                tool_choice=tool_choice,
                extra_body=extra_body,
                reasoning=reasoning,
                think=think,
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
                final_meta = chunk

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
