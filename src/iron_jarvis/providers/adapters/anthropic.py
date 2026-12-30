"""Anthropic adapter (§5 API-provider class).

Default model ``claude-opus-4-8``. Not exercised by the offline test suite; it
runs only when ANTHROPIC_API_KEY is set. When extending this, consult the
`claude-api` skill for current model ids, params, and tool-use shapes.
"""

from __future__ import annotations

import asyncio
import os
import threading
import weakref
from collections.abc import AsyncIterator
from typing import Any

from .base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ProviderRefusal,
    ToolCall,
    parse_retry_after,
    scrub_sent_credentials,
)
from ..reasoning import (
    ADAPTIVE,
    EXTRA,
    OFF,
    anthropic_thinking_mode,
    budget_tokens,
    normalize_level,
    reasoning_default,
    reasoning_levels,
)


_STREAM_PROTOCOL_ERROR_CLS: type[ProviderError] | None = None


def _interrupted_stream_error(message: str) -> ProviderError:
    """Typed transient ``ProviderError`` that also satisfies
    ``httpx.RemoteProtocolError`` callers/tests for truncated Anthropic SSE."""
    global _STREAM_PROTOCOL_ERROR_CLS
    if _STREAM_PROTOCOL_ERROR_CLS is None:
        import httpx

        class _AnthropicStreamProtocolError(ProviderError, httpx.RemoteProtocolError):
            def __init__(self, msg: str) -> None:
                httpx.RemoteProtocolError.__init__(self, msg)
                ProviderError.__init__(self, msg, transient=True)

        _STREAM_PROTOCOL_ERROR_CLS = _AnthropicStreamProtocolError
    return _STREAM_PROTOCOL_ERROR_CLS(message)


def _anthropic_provider_error(exc: Exception) -> ProviderError:
    """Convert an Anthropic SDK exception into a typed :class:`ProviderError`.

    The SDK raises ``APIStatusError`` (carrying ``.status_code`` + ``.response``)
    for HTTP errors and ``APITimeoutError`` / ``APIConnectionError`` for
    transport failures. We read the status + ``Retry-After`` where present and
    mark timeouts/connection drops transient by TYPE — so the router fails over
    on a 429/overload/timeout and raises honestly on a 400/401. Kept attribute-
    driven (no hard SDK import) since this path only runs with a real key.
    """
    if isinstance(exc, ProviderError):
        return exc
    status = getattr(exc, "status_code", None)
    retry_after = None
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            retry_after = parse_retry_after(headers.get("retry-after"))
        except Exception:  # noqa: BLE001
            retry_after = None
    transient: bool | None = None
    if status is None:
        # No HTTP status → a transport-layer failure. Anthropic names these
        # APITimeoutError / APIConnectionError; both are transient.
        name = type(exc).__name__
        if "Timeout" in name or "Connection" in name:
            transient = True
    raw_msg = str(exc) or f"anthropic error: {type(exc).__name__}"
    return ProviderError(
        scrub_sent_credentials(raw_msg, resp),
        status_code=status,
        retry_after=retry_after,
        transient=transient,
    )


def _raw_blocks(content: Any) -> list[dict[str, Any]]:
    """The response's content blocks as plain dicts, for verbatim replay
    (v1.263.0). ``exclude_none`` because the SDK models carry every optional
    field as ``None`` and the API refuses some of them echoed back."""
    out: list[dict[str, Any]] = []
    for block in content or []:
        if hasattr(block, "model_dump"):
            out.append(block.model_dump(exclude_none=True))
        elif isinstance(block, dict):
            out.append({k: v for k, v in block.items() if v is not None})
    return out


def _cut_last_call(content: Any, stop_reason: Any) -> int | None:
    """The index of the tool call a reply stopped at the OUTPUT LIMIT was
    writing — its LAST block, when that is a ``tool_use`` — or None (v1.387.0
    review). The SDK hands such a block back with a PARTIALLY PARSED input
    (``{"path": "calc.py", "content": "class Calc: ..."}``, cut short): run, it
    writes half a file. It is reported in ``cut_calls`` instead (never a
    call, never replayed), and the chat lanes and the agent runtime recover
    the turn (``providers/reply_budget.cut_off_round``). A call FOLLOWED by
    another block was finished. MIRROR NOTE (lock-step): complete() and
    stream()."""
    blocks = list(content or [])
    if _finish(stop_reason) != "max_tokens" or not blocks:
        return None
    return len(blocks) - 1 if getattr(blocks[-1], "type", None) == "tool_use" else None


def _pos_tok(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _anthropic_usage(usage: Any) -> dict[str, int]:
    """Canonical ``LLMResponse.usage`` from an Anthropic Messages ``usage``.

    Per ``base.py``: Anthropic's ``usage.input_tokens`` excludes cached tokens,
    so we sum ``cache_read_input_tokens`` and ``cache_creation_input_tokens``
    into ``input_tokens`` and emit each cache key ONLY when ``> 0``.
    """
    base_in = _pos_tok(getattr(usage, "input_tokens", 0))
    out = _pos_tok(getattr(usage, "output_tokens", 0))
    cache_read = _pos_tok(getattr(usage, "cache_read_input_tokens", 0))
    cache_create = _pos_tok(getattr(usage, "cache_creation_input_tokens", 0))
    result: dict[str, int] = {
        "input_tokens": base_in + cache_read + cache_create,
        "output_tokens": out,
    }
    if cache_read > 0:
        result["cache_read_input_tokens"] = cache_read
    if cache_create > 0:
        result["cache_creation_input_tokens"] = cache_create
    return result


def _system_param(system: Any) -> Any:
    """Build Anthropic's ``system`` parameter with a cache breakpoint on the
    stable prefix. When *system* carries a ``stable_chars`` split (e.g.
    ``CachedSystem`` on a coding session), emit 2 blocks so only the stable
    head is marked ``ephemeral`` and the volatile tail rides uncached after it."""
    if not system:
        return ""
    text = str(system)
    cut = getattr(system, "stable_chars", 0)
    if isinstance(cut, int) and 0 < cut < len(text):
        head, tail = text[:cut], text[cut:]
        if head.strip() and tail.strip():
            return [
                {"type": "text", "text": head, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": tail},
            ]
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def _finish(stop_reason: Any) -> str:
    """The provider-neutral finish reason (v1.323.0): ``tool_use``, ``max_tokens``
    when Anthropic stopped the answer for running out of output tokens (or of
    context window), else ``stop``. Shared by complete() and stream()."""
    if stop_reason == "tool_use":
        return "tool_use"
    if stop_reason in ("max_tokens", "model_context_window_exceeded"):
        return "max_tokens"
    return "stop"


def _refusal(message: Any, *, provider: str, emitted: bool = False) -> ProviderRefusal | None:
    """The typed refusal for a Messages API answer whose ``stop_reason`` is
    ``"refusal"`` (v1.378.0), else None. ``stop_details`` (``{type, category,
    explanation}``, ``category`` may be null) is read as the SDK hands it —
    an object or a dict. ``partial`` when text had already streamed or the
    declined message carries some. Shared by complete() and stream()."""
    if getattr(message, "stop_reason", None) != "refusal":
        return None
    details = getattr(message, "stop_details", None)

    def field(name: str) -> str:
        value = details.get(name) if isinstance(details, dict) else getattr(details, name, None)
        return value if isinstance(value, str) else ""

    category, explanation = field("category"), field("explanation")
    text = "".join(
        str(getattr(b, "text", "") or "")
        for b in (getattr(message, "content", None) or [])
        if getattr(b, "type", None) == "text"
    )
    said = f"{provider}: Anthropic's safety check declined to answer (stop_reason refusal"
    said += f", category {category})" if category else ")"
    if explanation:
        said += f": {explanation[:300]}"
    return ProviderRefusal(
        said,
        provider=provider,
        category=category,
        explanation=explanation,
        partial=bool(emitted or text.strip()),
        whole_conversation=True,
    )


def _thinking_text(content: Any) -> str:
    """The ``thinking`` blocks' text, joined (v1.323.0) — display-only. A
    ``redacted_thinking`` block carries no readable text and adds nothing."""
    parts: list[str] = []
    for block in content or []:
        if getattr(block, "type", None) == "thinking":
            text = getattr(block, "thinking", "")
            if isinstance(text, str) and text:
                parts.append(text)
    return "\n\n".join(parts)


#: The ``raw_blocks`` entry the claude-cli adapter writes (v1.300.0,
#: ``claude_native.CARRIER``). Spelled here, not imported, so this adapter
#: never loads the CLI transport.
_CLI_CARRIER = "claude_cli_native"
#: v1.355.0: the Gemini adapter's carrier (``google.GEMINI_CARRIER``), spelled
#: here for the same reason. Gemini parts are not Anthropic content blocks.
#: v1.820.0: OpenAI/DeepSeek tool-loop ``reasoning_content`` carrier is foreign
#: to Anthropic too.
_FOREIGN_CARRIERS = frozenset({_CLI_CARRIER, "gemini_native", "openai_reasoning_content"})


_UNCACHEABLE_BLOCK_TYPES = frozenset({"thinking", "redacted_thinking"})
_MAX_CACHE_BREAKPOINTS = 4


def _is_cacheable_block(block: Any) -> bool:
    """True when Anthropic's Messages API allows ``cache_control`` on *block*."""
    if not isinstance(block, dict):
        return False
    btype = block.get("type")
    if btype in _UNCACHEABLE_BLOCK_TYPES:
        return False
    if btype == "text" and not str(block.get("text") or "").strip():
        return False
    return True


def _count_marks_in_blocks(blocks: Any) -> int:
    if not isinstance(blocks, list):
        return 0
    total = 0
    for b in blocks:
        if isinstance(b, dict):
            if "cache_control" in b:
                total += 1
            inner = b.get("content")
            if isinstance(inner, list):
                total += _count_marks_in_blocks(inner)
    return total


def _count_request_marks(
    system_param: Any,
    tool_defs: list[dict[str, Any]],
    anthropic_messages: list[dict[str, Any]],
) -> int:
    total = _count_marks_in_blocks(system_param)
    total += sum(1 for t in tool_defs if isinstance(t, dict) and "cache_control" in t)
    for m in anthropic_messages:
        total += _count_marks_in_blocks(m.get("content"))
    return total


def _trim_excess_message_marks(
    anthropic_messages: list[dict[str, Any]], excess: int
) -> None:
    """Strip the earliest ``excess`` message-level ``cache_control`` marks
    without mutating caller-owned block dicts or lists."""
    remaining = excess
    for m in anthropic_messages:
        if remaining <= 0:
            break
        content = m.get("content")
        if not isinstance(content, list):
            continue
        changed = False
        new_content: list[Any] = []
        for b in content:
            if remaining > 0 and isinstance(b, dict) and "cache_control" in b:
                new_content.append({k: v for k, v in b.items() if k != "cache_control"})
                remaining -= 1
                changed = True
            else:
                new_content.append(b)
        if changed:
            m["content"] = new_content


def _mark_last_block(
    anthropic_messages: "list[dict[str, Any]]",
    *,
    budget: "int | None" = None,
) -> None:
    """The message-level cache breakpoint: the LAST cacheable content block of
    the last message of a real conversation (2+ messages) is marked, in place
    in *anthropic_messages* (the request being built).

    * Skips ``thinking``, ``redacted_thinking``, and blank ``text`` blocks
      (the Messages API rejects ``cache_control`` on all three).
    * A content LIST is copied before a block is marked so caller-owned block
      lists are never mutated across turns.
    * When *budget* is given (remaining marks out of the API's max 4), no mark
      is added if ``budget <= 0``."""
    if len(anthropic_messages) < 2:
        return
    if budget is not None and budget <= 0:
        return
    for msg in reversed(anthropic_messages):
        content = msg.get("content")
        if isinstance(content, str):
            if content.strip():
                msg["content"] = [
                    {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                ]
                return
            continue
        if isinstance(content, list) and content:
            for idx in range(len(content) - 1, -1, -1):
                blk = content[idx]
                if not _is_cacheable_block(blk):
                    continue
                if "cache_control" in blk:
                    return
                new_content = list(content)
                new_content[idx] = {**blk, "cache_control": {"type": "ephemeral"}}
                msg["content"] = new_content
                return


def _stable_text_blocks(m: LLMMessage) -> "list[dict[str, Any]] | None":
    """The intelligence plan, release 7 (``context/prefix``): the newest user
    message of a plain chat reply as TWO text blocks, cut where the chat's next
    reply stops sending it again (``LLMMessage.stable_chars``): the person's
    own words, with a cache breakpoint at their end, then the once-only
    block. The next reply sends the first part
    again as that message's whole text, so the provider reads the conversation
    up to there from its saved copy; with one block, the once-only part (which
    is never sent again) would make every later reply miss it. None for a
    message with no such cut, or one either side of which is blank (the
    Messages API refuses an empty text block)."""
    try:
        cut = int(getattr(m, "stable_chars", 0) or 0)
        text = m.content or ""
        if m.role != "user" or cut <= 0 or cut >= len(text):
            return None
        head, rest = text[:cut], text[cut:]
        if not head.strip() or not rest.strip():
            return None
        return [
            {"type": "text", "text": head, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": rest},
        ]
    except Exception:  # noqa: BLE001 — the message goes whole
        return None


def _own_blocks(m: LLMMessage) -> list[dict[str, Any]]:
    """The raw blocks THIS adapter may replay: everything except the
    claude-cli carrier (v1.300.0). A conversation that moves from claude-cli
    to the API must never replay ``mcp__ij__``-named native blocks or their
    signatures here; with only a carrier, the turn is rebuilt from text +
    tool_calls like any other provider's."""
    return [
        b for b in (getattr(m, "raw_blocks", None) or [])
        if not (isinstance(b, dict) and b.get("type") in _FOREIGN_CARRIERS)
    ]


class AnthropicAdapter(LLMAdapter):
    provider = "anthropic"
    #: v1.425.0 (C4): a tool's picture rides inside its ``tool_result``
    #: (``_to_anthropic_messages``, v1.371.0).
    takes_tool_pictures = True

    def __init__(
        self,
        model: str = "claude-opus-4-8",
        max_tokens: int = 4096,
        *,
        api_key: str | None = None,
        credential=None,
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self._api_key = api_key
        self._credential = credential  # Callable[[], str | None] | None
        #: v1.332.0: one SDK client per event loop, reused while the key is
        #: the same — id(loop) -> (weakref to the loop, key, client). See
        #: :meth:`_client_for_loop`.
        self._loop_clients: dict[int, tuple[Any, str, Any]] = {}
        self._loop_clients_lock = threading.Lock()

    def _key(self) -> str | None:
        if self._api_key:
            return self._api_key
        if self._credential is not None:
            key = self._credential()
            if key:
                return key
        return os.environ.get("ANTHROPIC_API_KEY")

    def _checked_key(self) -> str:
        """The key this call will use, refused when it must never reach the
        raw API. Blocking (the credential may refresh): call it off the loop."""
        key = self._key()
        if not key:
            raise RuntimeError(
                "No Anthropic credential — connect it on the Connections page."
            )
        # The raw Messages API is API-KEY-ONLY. A Claude Pro/Max subscription is
        # used the sanctioned way — inherited from the logged-in `claude` CLI
        # (providers/adapters/subprocess_cli.py), never by sending an account
        # OAuth token (`sk-ant-oat...`) to this endpoint. Reject one outright so a
        # stray token can never reach the raw API.
        if key.startswith("sk-ant-oat"):
            raise RuntimeError(
                "Anthropic OAuth account tokens are not used for the raw API. "
                "Connect an API key (sk-ant-…), or use your logged-in Claude CLI "
                "(inherited automatically)."
            )
        return key

    @staticmethod
    def _build(key: str):
        import httpx
        from anthropic import AsyncAnthropic  # lazy import

        from ...core import http as _http

        # A 60s request timeout (matching the OpenAI/Google adapters) so a slow or
        # half-open connection trips the router's PROVIDER_FAILED fallback promptly
        # instead of hanging a session on the SDK's ~600s default.
        # C8-B10: disable ambient proxy env vars and automatic redirects, sharing
        # the app TLS context so API keys never leak to HTTP_PROXY/HTTPS_PROXY.
        http_client = httpx.AsyncClient(
            timeout=60.0,
            follow_redirects=False,
            trust_env=False,
            verify=_http.ssl_context(),
        )
        return AsyncAnthropic(api_key=key, timeout=60.0, http_client=http_client)

    def _client(self):
        """A NEW client for the current key (no reuse). The calls themselves go
        through :meth:`_session_client`; tests replace this seam with
        ``adapter._client = lambda: fake``, and that replacement still wins."""
        return self._build(self._checked_key())

    def _client_for_loop(self, loop: asyncio.AbstractEventLoop):
        """The client for ``loop``, built once and reused (v1.332.0). Blocking —
        run it off the loop, as the old per-call build was.

        Every complete/stream call used to build a fresh ``AsyncAnthropic`` —
        a new httpx connection pool and a new TLS handshake on every tool round
        of a turn — and never closed it. The adapter lives as long as the
        manager's cache, so it now keeps one client per (event loop, key). A
        client is NEVER handed to a loop other than the one it was built on: an
        httpx pool's connections belong to their loop, and the daemon has more
        than one (a schedule fire runs under ``asyncio.run`` on the scheduler's
        thread). A new key builds a new client; the one it replaces is dropped,
        not closed, because a call still running on it must finish. A loop that
        has closed or been collected takes its client out of the table."""
        key = self._checked_key()
        with self._loop_clients_lock:
            for lid, (ref, _k, _c) in list(self._loop_clients.items()):
                held = ref()
                if held is None or held.is_closed():
                    del self._loop_clients[lid]
            hit = self._loop_clients.get(id(loop))
            if hit is not None and hit[0]() is loop and hit[1] == key:
                return hit[2]
            client = self._build(key)
            self._loop_clients[id(loop)] = (weakref.ref(loop), key, client)
            return client

    async def _session_client(self):
        """The client for this call, built off the loop (credential resolution
        may trigger a blocking OAuth token refresh). A replaced ``_client``
        (the tests' seam, or a subclass's) is called exactly as before."""
        seam = self._client
        # Compared with the function as DEFINED (``_DEFAULT_CLIENT``), not with
        # ``AnthropicAdapter._client`` read now: a seam patched onto the CLASS
        # would otherwise read as the default and be skipped.
        if getattr(seam, "__func__", None) is not _DEFAULT_CLIENT:
            return await asyncio.to_thread(seam)
        return await asyncio.to_thread(self._client_for_loop, asyncio.get_running_loop())

    @staticmethod
    def _to_anthropic_messages(messages: list[LLMMessage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        # Emit at most one stable_chars breakpoint (on the latest eligible user
        # turn) so earlier turns never consume the Messages API's 4-mark cap.
        last_stable_idx = -1
        for idx, m in enumerate(messages):
            if _stable_text_blocks(m) is not None:
                last_stable_idx = idx
        for idx, m in enumerate(messages):
            stable_blocks = _stable_text_blocks(m) if idx == last_stable_idx else None
            if m.role == "tool":
                # v1.371.0: a picture the tool handed back (page_screenshot)
                # rides inside the tool result, beside its text.
                pictures = [
                    {"type": "image", "source": {"type": "base64", "media_type": img["media_type"],
                                                 "data": img["data_b64"]}}
                    for img in (m.images or [])
                    if isinstance(img, dict) and str(img.get("media_type") or "").startswith("image/")
                    and img.get("data_b64")
                ]
                tool_block = {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id,
                    "content": ([{"type": "text", "text": m.content or "(no output)"}, *pictures]
                                if pictures else m.content),
                }
                if (
                    out
                    and out[-1].get("role") == "user"
                    and isinstance(out[-1].get("content"), list)
                    and out[-1]["content"]
                    and all(
                        isinstance(b, dict) and b.get("type") == "tool_result"
                        for b in out[-1]["content"]
                    )
                ):
                    out[-1]["content"].append(tool_block)
                else:
                    out.append({"role": "user", "content": [tool_block]})
            elif m.role == "assistant" and _own_blocks(m):
                # v1.263.0: an assistant turn produced with extended thinking
                # is replayed VERBATIM — thinking blocks (with signatures) ahead
                # of the tool_use they preceded — or the API refuses the
                # follow-up call of a tool loop. Written by this adapter only.
                out.append(
                    {"role": "assistant", "content": [dict(b) for b in _own_blocks(m)]}
                )
            elif m.role == "assistant" and m.tool_calls:
                blocks: list[dict[str, Any]] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                for tc in m.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": tc.arguments,
                        }
                    )
                out.append({"role": "assistant", "content": blocks})
            elif m.role == "user" and m.images:
                # Multimodal user turn: a text block followed by one image block
                # per attached image (base64 source).
                # v1.371.0 review: a picture sent ALONE (the chat page and the
                # IJ harness both allow it) has no words, and the Messages API
                # refuses an empty text block ("text content blocks must be
                # non-empty") — the picture goes by itself.
                img_blocks: list[dict[str, Any]] = stable_blocks or (
                    [{"type": "text", "text": m.content}] if (m.content or "").strip() else []
                )
                for img in m.images:
                    if not (isinstance(img, dict) and img.get("media_type") and img.get("data_b64")):
                        continue
                    img_blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": img["media_type"],
                                "data": img["data_b64"],
                            },
                        }
                    )
                if img_blocks:
                    out.append({"role": "user", "content": img_blocks})
                else:
                    out.append({"role": "user", "content": m.content or ""})
            elif stable_blocks is not None:
                # Release 7: the part of the newest message that comes back,
                # marked, then the once-only block (see the helper).
                out.append({"role": "user", "content": stable_blocks})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted so callers can pass them
        # uniformly across adapters; IGNORED — not wired into the Anthropic
        # Messages wire format this wave (openai-compat family only).
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        # Off the loop (credential resolution may refresh), reused per loop.
        client = await self._session_client()
        tool_defs: list[dict[str, Any]] = [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["input_schema"],
            }
            for t in tools
        ]
        # Prompt caching: mark the STABLE prefix (tool schemas + system prompt) with a
        # cache breakpoint so Anthropic bills it at the ~10% cache-read rate on every
        # step after the first, instead of re-billing the full ~5k-token prefix each
        # turn of a multi-step agent loop. Cache_control on a too-small prefix is a
        # silent no-op, so this is always safe.
        system_param = _system_param(system)
        if tool_defs:
            tool_defs[-1] = {**tool_defs[-1], "cache_control": {"type": "ephemeral"}}
        anthropic_messages = self._to_anthropic_messages(messages)
        # Message-level cache breakpoint: mark the LAST content block so the whole
        # growing conversation prefix (system + tools + all prior turns) bills at the
        # ~10% cache-read rate on the next step instead of re-billing in full. The
        # system/tools breakpoints above only cover the FIXED prefix; this is what
        # stops a multi-step loop re-paying for the entire history every step. Only
        # for a real conversation (2+ messages) — a lone first message has no prior
        # prefix to reuse, and adding it there would just alter the request shape.
        # (:func:`_mark_last_block`: one place for both entry points.)
        used_marks = _count_request_marks(system_param, tool_defs, anthropic_messages)
        if used_marks > _MAX_CACHE_BREAKPOINTS:
            _trim_excess_message_marks(anthropic_messages, used_marks - _MAX_CACHE_BREAKPOINTS)
            used_marks = _count_request_marks(system_param, tool_defs, anthropic_messages)
        _mark_last_block(anthropic_messages, budget=_MAX_CACHE_BREAKPOINTS - used_marks)
        thinking_kw, max_tokens = self._thinking(reasoning)
        try:
            resp = await client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system_param,
                messages=anthropic_messages,
                tools=tool_defs,
                **thinking_kw,
            )
        except Exception as exc:  # noqa: BLE001 — typed for the router's classifier
            raise _anthropic_provider_error(exc) from exc
        # v1.378.0: a safety refusal is a typed error, never an empty reply.
        # MIRROR NOTE (lock-step): stream() below.
        refused = _refusal(resp, provider=self.provider)
        if refused is not None:
            raise refused
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        # v1.387.0 review: the call the output limit stopped the model in is
        # never run (`_cut_last_call`). MIRROR NOTE (lock-step): stream().
        cut_at = _cut_last_call(resp.content, resp.stop_reason)
        cut_calls: list[str] = []
        for i, block in enumerate(resp.content):
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use" and i == cut_at:
                cut_calls.append(str(block.name or ""))
            elif block.type == "tool_use":
                raw_input = getattr(block, "input", None)
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(raw_input) if isinstance(raw_input, dict) else {},
                    )
                )
        finish = _finish(resp.stop_reason)
        usage_dict = _anthropic_usage(getattr(resp, "usage", None))
        kept_blocks = [b for i, b in enumerate(resp.content) if i != cut_at]
        has_thinking_blocks = any(
            getattr(b, "type", None) in ("thinking", "redacted_thinking")
            for b in kept_blocks
        )
        keep_raw_blocks = bool(thinking_kw) or (
            has_thinking_blocks and reasoning_default(self.provider, self.model) != OFF
        )
        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=finish,
            usage=usage_dict,
            # (review: a cut call is never replayed — a tool_use with no
            # tool_result makes the API refuse the whole conversation; C22-B14:
            # also preserve raw_blocks when default-on thinking models return
            # thinking/redacted_thinking blocks under reasoning="")
            raw_blocks=_raw_blocks(kept_blocks) if keep_raw_blocks else [],
            thinking=_thinking_text(resp.content),
            cut_calls=cut_calls,
        )

    def _thinking(self, reasoning: str) -> tuple[dict[str, Any], int]:
        """The extended-thinking kwargs for a level, and the max_tokens that
        makes room for them (v1.263.0). ``""`` → nothing, the old max_tokens:
        byte-identical to every call before the level existed."""
        level = normalize_level(reasoning)
        if not level:
            return {}, self.max_tokens
        supported = reasoning_levels(self.provider, self.model)
        if not supported:
            return {}, self.max_tokens
        if level not in supported:
            if level == EXTRA and "high" in supported:
                level = "high"
            else:
                return {}, self.max_tokens
        budget = budget_tokens(level)
        if budget <= 0:
            return {}, self.max_tokens
        # The budget must fit INSIDE max_tokens with room for the answer.
        room = max(self.max_tokens, budget + 4096)
        if anthropic_thinking_mode(self.model) == ADAPTIVE:
            # v1.330.0: Claude 4.6 and later (Fable, Mythos, Opus 4.7+, Sonnet
            # 5+, Haiku 5.5) take the level as `output_config.effort` beside
            # `thinking: {type: "adaptive"}`; 4.7 and later answer a budget
            # with a 400. Anthropic's docs, read 2026-10-10
            # (platform.claude.com/docs/en/build-with-claude/extended-thinking):
            # "Claude 4.7 and later models do not support it and reject
            # requests that use it, returning a 400 error." / "remove
            # `budget_tokens`, set `thinking: {type: "adaptive"}`, and control
            # reasoning depth with `output_config: {effort: ...}`". The three
            # words are the API's own (low / medium / high), so the receipt's
            # level is exactly what was sent. `display: "summarized"` keeps
            # the thinking text the chat shows: these models default to
            # "omitted" (.../thinking: "`display` works in both modes").
            # `max_tokens` keeps the same per-level room, because thinking
            # still counts toward it ("set it high enough to leave room for
            # both the reasoning and the answer"). No sampling parameter is
            # sent (they return a 400 on these models), and tool_choice is
            # never forced here.
            return (
                {
                    "thinking": {"type": "adaptive", "display": "summarized"},
                    "output_config": {"effort": level},
                },
                room,
            )
        return (
            {"thinking": {"type": "enabled", "budget_tokens": budget}},
            room,
        )

    async def stream(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs (v1.203.0): accepted-ignored, as in complete().
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Real token streaming (FX-01). Builds the SAME request as :meth:`complete`
        — verbatim tool/system/message construction + prompt-cache breakpoints — but
        calls ``client.messages.stream(...)``, yielding incremental ``{"type":"text",
        ...}`` deltas then a single ``{"type":"final","response": LLMResponse}`` whose
        ``response`` is byte-identical to what :meth:`complete` returns for the same
        call. Errors are wrapped in the same :func:`_anthropic_provider_error` so the
        router classifies transient/permanent exactly as on the non-streaming path.
        """
        # Off the loop (credential resolution may refresh), reused per loop.
        client = await self._session_client()
        tool_defs: list[dict[str, Any]] = [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["input_schema"],
            }
            for t in tools
        ]
        # Prompt caching: mark the STABLE prefix (tool schemas + system prompt) with a
        # cache breakpoint so Anthropic bills it at the ~10% cache-read rate on every
        # step after the first, instead of re-billing the full ~5k-token prefix each
        # turn of a multi-step agent loop. Cache_control on a too-small prefix is a
        # silent no-op, so this is always safe.
        system_param = _system_param(system)
        if tool_defs:
            tool_defs[-1] = {**tool_defs[-1], "cache_control": {"type": "ephemeral"}}
        anthropic_messages = self._to_anthropic_messages(messages)
        # Message-level cache breakpoint: mark the LAST content block so the whole
        # growing conversation prefix (system + tools + all prior turns) bills at the
        # ~10% cache-read rate on the next step instead of re-billing in full. The
        # system/tools breakpoints above only cover the FIXED prefix; this is what
        # stops a multi-step loop re-paying for the entire history every step. Only
        # for a real conversation (2+ messages) — a lone first message has no prior
        # prefix to reuse, and adding it there would just alter the request shape.
        # (:func:`_mark_last_block`: one place for both entry points.)
        used_marks = _count_request_marks(system_param, tool_defs, anthropic_messages)
        if used_marks > _MAX_CACHE_BREAKPOINTS:
            _trim_excess_message_marks(anthropic_messages, used_marks - _MAX_CACHE_BREAKPOINTS)
            used_marks = _count_request_marks(system_param, tool_defs, anthropic_messages)
        _mark_last_block(anthropic_messages, budget=_MAX_CACHE_BREAKPOINTS - used_marks)
        thinking_kw, max_tokens = self._thinking(reasoning)
        try:
            # The SDK's streaming helper accumulates state for us. The events
            # are read the way the SDK's own `text_stream` reads them (a
            # `content_block_delta` whose delta is `text_delta` -> answer text)
            # and, since v1.323.0, a `thinking_delta` becomes a `thinking`
            # frame — display-only, never answer text, so it still never
            # reaches the reply. `get_final_message()` returns the SAME Message
            # object messages.create() would have — so the aggregate below is
            # identical to complete().
            streamed = False
            async with client.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system=system_param,
                messages=anthropic_messages,
                tools=tool_defs,
                **thinking_kw,
            ) as s:
                async for event in s:
                    if getattr(event, "type", None) != "content_block_delta":
                        continue
                    delta = getattr(event, "delta", None)
                    kind = getattr(delta, "type", None)
                    if kind == "text_delta":
                        piece = getattr(delta, "text", "")
                        if piece:
                            streamed = True
                            yield {"type": "text", "text": piece}
                    elif kind == "thinking_delta":
                        piece = getattr(delta, "thinking", "")
                        if piece:
                            yield {"type": "thinking", "text": piece}
                final = await s.get_final_message()
        except Exception as exc:  # noqa: BLE001 — typed for the router's classifier
            raise _anthropic_provider_error(exc) from exc
        if getattr(final, "stop_reason", None) is None:
            raise _interrupted_stream_error(
                f"{self.provider}: stream ended before the server reported a finish reason"
            )
        # v1.378.0: a safety refusal is a typed error — after text streamed it
        # is `partial` (the text stays on the user's screen). MIRROR NOTE
        # (lock-step): complete() above.
        refused = _refusal(final, provider=self.provider, emitted=streamed)
        if refused is not None:
            raise refused
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        # v1.387.0 review — lock-step with complete(): the call the output
        # limit stopped the model in is never run.
        cut_at = _cut_last_call(final.content, final.stop_reason)
        cut_calls: list[str] = []
        for i, block in enumerate(final.content):
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use" and i == cut_at:
                cut_calls.append(str(block.name or ""))
            elif block.type == "tool_use":
                raw_input = getattr(block, "input", None)
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(raw_input) if isinstance(raw_input, dict) else {},
                    )
                )
        finish = _finish(final.stop_reason)
        usage_dict = _anthropic_usage(getattr(final, "usage", None))
        kept_blocks = [b for i, b in enumerate(final.content) if i != cut_at]
        has_thinking_blocks = any(
            getattr(b, "type", None) in ("thinking", "redacted_thinking")
            for b in kept_blocks
        )
        keep_raw_blocks = bool(thinking_kw) or (
            has_thinking_blocks and reasoning_default(self.provider, self.model) != OFF
        )
        yield {
            "type": "final",
            "response": LLMResponse(
                text="".join(text_parts),
                tool_calls=tool_calls,
                finish_reason=finish,
                usage=usage_dict,
                raw_blocks=_raw_blocks(kept_blocks) if keep_raw_blocks else [],
                thinking=_thinking_text(final.content),
                cut_calls=cut_calls,
            ),
        }


#: v1.332.0: ``_client`` as defined here. :meth:`AnthropicAdapter._session_client`
#: reuses a client per loop only while ``_client`` is still this function;
#: any replacement (on the instance, on the class, in a subclass) is called.
_DEFAULT_CLIENT = AnthropicAdapter._client
