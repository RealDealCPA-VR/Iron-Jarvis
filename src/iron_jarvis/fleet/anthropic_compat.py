"""Adapter for a fleet node that speaks the ANTHROPIC Messages API (v1.329.0).

A saved custom endpoint used to be an OpenAI-compatible adapter, always. The
"Fetch available models" button could already LIST an Anthropic-compatible
server's models (v1.329.0 S4), so a user could pick a model that then never
answered: the chat went out as ``POST /v1/chat/completions`` with a Bearer
key. A node now carries ``protocol`` (``openai`` | ``anthropic``) and
:func:`iron_jarvis.fleet.adapter.adapter_for` picks this class for
``anthropic``.

What it speaks: ``POST {base}/v1/messages`` with ``x-api-key`` +
``anthropic-version``, the system prompt in ``system``, tools as Anthropic
tool definitions, tool calls as ``tool_use`` blocks and their results as
``tool_result`` blocks, and real streaming over SSE (``content_block_delta``
text / tool-input / thinking deltas, ``message_delta`` usage and stop reason,
``message_stop``).

Deliberately written over plain httpx rather than on the vendor SDK used by
``providers/adapters/anthropic.py``, for three reasons that each matter here:

* that adapter falls back to ``ANTHROPIC_API_KEY`` from the environment, and
  a user's real Anthropic key must never be sent to a server they typed in;
* redirects are NOT followed (the probe's rule in routes/connections.py), so
  the key only ever travels to the host the user entered;
* the router's liveness pre-probe reads ``_endpoint`` and ``_client()`` off
  the adapter (``ModelRouter._local_liveness``), which this class provides
  in the same shape as the OpenAI adapter.

Errors are typed the OpenAI adapter's way: an HTTP error is a
:class:`ProviderError` with its status and ``Retry-After``; a transport
failure or timeout stays its native httpx type (the router classifies those
as unreachable / timeout / interrupted for a local node and REFUSES, naming
the node — it never moves the conversation to another provider); an answer
that is not JSON, or not the Messages shape, is a ``ProviderError`` that says
so. The key is never logged, and it is scrubbed from any error text the
server echoes back.

Capability honesty is the same as :class:`FleetAdapter`: tool use and vision
are whatever the node RECORD asserts (``POST /fleet/nodes/{id}/verify`` sets
them after a live probe), never assumed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import weakref
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlsplit

from ..core.jsonish import loads_object, unwrap_arguments
from ..providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ProviderRefusal,
    ToolCall,
    complete_arguments,
    provider_error_from_response,
)
from .models import FleetNode

#: The Messages API version header (the one stable value Anthropic documents;
#: the model listing in routes/connections.py sends the same one).
ANTHROPIC_VERSION = "2023-06-01"

#: Same request bound as the OpenAI adapter's client (60 s): a local box that
#: is cold-loading a big model gets the router's own retry ladder, not a hang.
_TIMEOUT_S = 60.0

#: Error text is cut here, like the OpenAI adapter's ``_error_detail``.
_DETAIL_MAX = 300

#: An Anthropic ACCOUNT sign-in token. The raw Messages API is key-only, and a
#: subscription is used through the logged-in CLI, never by sending its token
#: (the v1.46.0 compliance decision; the same refusal as AnthropicAdapter).
_OAUTH_TOKEN_PREFIX = "sk-ant-oat"

#: What an in-stream ``error`` event's type means, as an HTTP status, so the
#: router classifies it the same way as the matching HTTP answer.
_STREAM_ERROR_STATUS = {
    "overloaded_error": 529,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "authentication_error": 401,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "invalid_request_error": 400,
}


def _error_status(err: dict[str, Any], default: int | None) -> int | None:
    """The HTTP status an error OBJECT stands for. The Messages shape names a
    ``type`` (``overloaded_error`` …); a LiteLLM proxy's own shape
    (``{"message", "type": null, "param", "code": "500"}``, measured on the
    user's proxy, v1.330.0) carries the status as ``code``, often a string.
    The type wins, then a code that reads as an HTTP error status, else
    *default*."""
    by_type = _STREAM_ERROR_STATUS.get(str(err.get("type") or ""))
    if by_type is not None:
        return by_type
    code = err.get("code")
    try:
        n = int(str(code).strip()) if code is not None and not isinstance(code, bool) else 0
    except ValueError:
        n = 0
    return n if 400 <= n <= 599 else default


def _stream_error(event: dict[str, Any]) -> dict[str, Any] | None:
    """The error object of an in-stream error event, or None.

    Two shapes reach this adapter: the Messages API's ``{"type": "error",
    "error": {…}}``, and a LiteLLM proxy's ``data: {"error": {…}}`` with NO
    ``type`` and no ``event:`` line (litellm/proxy ``async_sse_data_generator``,
    v1.72-v1.77 stable: ``json.dumps({"error": proxy_exception.to_dict()})``).
    The second used to be skipped as an unknown event, so a proxy whose GPU
    box failed mid-answer read as a dropped connection and its own words were
    lost (v1.330.0)."""
    err = event.get("error")
    if event.get("type") == "error":
        return err if isinstance(err, dict) else {}
    if event.get("type") is None and isinstance(err, dict):
        return err
    return None


def _new_client() -> Any:
    """The HTTP client: 60 s, redirects NOT followed (the key stays with
    the host the user typed), and ``trust_env=False`` so local/LAN gateway
    requests and keys never route through ambient ``HTTP_PROXY``/``HTTPS_PROXY``
    env vars (C7-B1). A module function so a test can hand in a fake transport
    without touching the network."""
    import httpx

    return httpx.AsyncClient(
        timeout=_TIMEOUT_S, follow_redirects=False, trust_env=False
    )


def messages_base(base_url: str) -> str:
    """The ``.../v1`` base for a node URL: a bare host, a ``/v1`` base, or a
    pasted ``/v1/messages`` / ``/v1/models`` URL all land on the same base."""
    u = (base_url or "").strip().rstrip("/")
    for suffix in ("/messages", "/models"):
        if u.endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
            break
    return u if u.endswith("/v1") else f"{u}/v1"


def address_problem(
    base_url: str, *, keyed: bool = False, resolve_dns: bool = False
) -> str:
    """Why *base_url* cannot be called, in one sentence, or ``""``.

    C18-B5 (P1): Enforces scheme/host validity, rejects control characters,
    URL credentials, query/fragment components, IMDS/link-local/non-canonical
    IPv4 targets (plus optional DNS-rebinding check), and plaintext ``http://``
    on non-private hosts when a key would be sent.
    """
    from ..daemon.routes.fleet import (
        ADDRESS_HAS_A_NAME,
        ADDRESS_HAS_MORE,
        ADDRESS_IS_METADATA,
        ADDRESS_IS_RESERVED_PORT,
        KEY_WOULD_TRAVEL_UNENCRYPTED,
        _is_metadata_or_link_local_host,
        _resolves_to_metadata_or_link_local,
        key_would_travel_unencrypted,
    )
    from .probes import _is_reserved_control_target

    raw = (base_url or "").strip()
    if not raw:
        return "The endpoint address must start with http:// or https://."
    if "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in raw):
        return "That is not a web address this app can open."
    try:
        parts = urlsplit(raw)
        has_name = parts.username is not None or parts.password is not None
        _ = parts.port
        host = parts.hostname
    except ValueError:
        return "That is not a web address this app can open."
    if parts.scheme.lower() not in ("http", "https") or not host:
        return "The endpoint address must start with http:// or https://."
    if has_name or "@" in parts.netloc:
        return ADDRESS_HAS_A_NAME
    if parts.query or parts.fragment or "?" in raw or "#" in raw:
        return ADDRESS_HAS_MORE
    if _is_metadata_or_link_local_host(host) or (
        resolve_dns and _resolves_to_metadata_or_link_local(host)
    ):
        return ADDRESS_IS_METADATA
    if _is_reserved_control_target(raw, resolve_dns=resolve_dns):
        return ADDRESS_IS_RESERVED_PORT
    if keyed and key_would_travel_unencrypted(raw):
        return KEY_WOULD_TRAVEL_UNENCRYPTED
    return ""


#: C22-B13: Cap streaming HTTP error-body reads to 64 KiB.
_MAX_STREAM_ERROR_BYTES = 65_536


async def _read_bounded_error_body(resp: Any, limit: int = _MAX_STREAM_ERROR_BYTES) -> bytes:
    """Read at most *limit* bytes from a streaming HTTP error response so a
    hostile or misconfigured error body cannot OOM the daemon (C22-B13)."""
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
        data = bytes(buf)
        try:
            resp._content = data
        except Exception:  # noqa: BLE001
            pass
        return data
    aread = getattr(resp, "aread", None)
    if callable(aread):
        raw = await aread()
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw[:limit])
    return b""


def _finish(stop_reason: Any) -> str:
    """The provider-neutral finish reason (the same mapping as the Anthropic
    API adapter): ``tool_use``, ``max_tokens`` when the answer was cut for
    output tokens or the context window, else ``stop``."""
    if stop_reason == "tool_use":
        return "tool_use"
    if stop_reason in ("max_tokens", "model_context_window_exceeded"):
        return "max_tokens"
    return "stop"


def _refusal(
    provider: str, stop_details: Any, *, partial: bool
) -> ProviderRefusal:
    """The typed refusal for a Messages answer whose ``stop_reason`` is
    ``"refusal"`` (v1.378.0 review). A LiteLLM proxy passes Anthropic's own
    answer through for a Claude model, so the shape arrives here unchanged:
    ``stop_details`` (``{type, category, explanation}``, category may be null)
    is read as Anthropic sends it, never guessed. NOT claimed to judge the
    whole conversation: what stands behind a proxy is not known here, so the
    words say "may decline" (``whole_conversation`` False)."""
    details = stop_details if isinstance(stop_details, dict) else {}
    category = details.get("category") if isinstance(details.get("category"), str) else ""
    explanation = details.get("explanation") if isinstance(details.get("explanation"), str) else ""
    said = f"{provider}: the endpoint's safety check declined to answer (stop_reason refusal"
    said += f", category {category})" if category else ")"
    return ProviderRefusal(
        said, provider=provider, category=category, explanation=explanation, partial=partial,
    )


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _usage(raw: Any, into: dict[str, Any] | None = None) -> dict[str, Any]:
    """Map a Messages ``usage`` object onto the internal shape.

    ``input_tokens`` internally is the WHOLE prompt (base.py LLMResponse), and
    the Messages API counts cache reads and writes OUTSIDE its own
    ``input_tokens``, so they are added in and also kept as the optional
    keys. A later ``message_delta`` usage only ever updates what it carries."""
    out: dict[str, Any] = dict(into or {"input_tokens": 0, "output_tokens": 0})
    if not isinstance(raw, dict):
        return out
    base = out.get("_base_input", out.get("input_tokens", 0))
    if "input_tokens" in raw:
        base = _int(raw.get("input_tokens"))
    reads = out.get("cache_read_input_tokens", 0)
    writes = out.get("cache_creation_input_tokens", 0)
    if "cache_read_input_tokens" in raw and raw.get("cache_read_input_tokens") is not None:
        reads = _int(raw.get("cache_read_input_tokens"))
        out["cache_read_input_tokens"] = reads
    if "cache_creation_input_tokens" in raw and raw.get("cache_creation_input_tokens") is not None:
        writes = _int(raw.get("cache_creation_input_tokens"))
        out["cache_creation_input_tokens"] = writes
    out["_base_input"] = base
    out["input_tokens"] = base + reads + writes
    if "output_tokens" in raw:
        out["output_tokens"] = _int(raw.get("output_tokens"))
    return out


def _public_usage(usage: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in usage.items() if not k.startswith("_")}


def _tool_input(raw: Any) -> dict[str, Any]:
    """A tool call's arguments as a dict. A streamed ``input_json_delta`` is
    ALMOST JSON from a local model often enough that it goes through the one
    recovery ladder (core/jsonish), and the ``{"arguments": …}`` envelope is
    peeled as at the OpenAI adapter's parse sites."""
    if isinstance(raw, dict):
        obj: Any = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = loads_object(raw)
    else:
        obj = {}
    obj = unwrap_arguments(obj)
    return obj if isinstance(obj, dict) else {}


def _text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _push(out: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]) -> None:
    """Append a turn, MERGING it into the previous one when the role repeats
    (two tool results in a row, a user line right after them). Strict
    servers refuse two user turns in a row; the hosted API merges them, so
    merging here changes nothing there."""
    if not blocks:
        return
    if out and out[-1]["role"] == role:
        prev = out[-1]["content"]
        if isinstance(prev, str):
            prev = [_text_block(prev)] if prev else []
        out[-1]["content"] = prev + blocks
        return
    out.append({"role": role, "content": blocks})


def to_messages(messages: list[LLMMessage]) -> list[dict[str, Any]]:
    """Internal messages -> Messages API turns.

    Always REBUILT from text + tool calls: ``raw_blocks`` written by the hosted
    Anthropic adapter (thinking blocks with signatures) are never replayed to
    another server, which cannot verify them. Empty text blocks are dropped
    (the API refuses them), and an assistant turn with nothing in it is left
    out rather than sent empty."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            _push(
                out,
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": m.tool_call_id or "",
                        "content": m.content or "",
                    }
                ],
            )
        elif m.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.content:
                blocks.append(_text_block(m.content))
            for tc in m.tool_calls or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.id,
                        "name": tc.name,
                        "input": tc.arguments if isinstance(tc.arguments, dict) else {},
                    }
                )
            _push(out, "assistant", blocks)
        else:
            blocks = [_text_block(m.content)] if m.content else []
            for img in m.images or []:
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img.get("media_type", "image/png"),
                            "data": img.get("data_b64", ""),
                        },
                    }
                )
            _push(out, "user", blocks)
    return out


def to_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Internal tool specs are already Anthropic-shaped (name, description,
    input_schema); only those three keys go out."""
    out: list[dict[str, Any]] = []
    for t in tools or []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        out.append(
            {
                "name": t["name"],
                "description": t.get("description", "") or "",
                "input_schema": t.get("input_schema") or {"type": "object", "properties": {}},
            }
        )
    return out


class AnthropicFleetAdapter(LLMAdapter):
    """One fleet node over the Anthropic Messages API."""

    def __init__(
        self,
        *,
        node: FleetNode,
        model: str | None = None,
        credential: Callable[[], str | None] | None = None,
        http: Any = None,
        max_tokens: int = 4096,
        caps: Callable[[str], dict] | None = None,
        reply_facts: Any = None,
    ) -> None:
        from ..providers.reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S, ReplyBudget

        self.node = node
        self.model = model or node.default_model or "default"
        self.provider = f"fleet-{node.id}"
        self.max_tokens = max_tokens
        self._credential = credential
        self._http = http
        self._http_lock = threading.Lock()
        self._loop_clients: dict[int, tuple[Any, Any]] = {}
        self._sync_http: Any = None
        self._caps = caps
        self._base = messages_base(node.base_url)
        self._complete_timeout_s: float | None = (
            LOCAL_OFFLOAD_COMPLETE_READ_S
            if getattr(node, "source", "") != "peer"
            else None
        )
        #: v1.387.0: a node the user owns gets the LOCAL reply budget
        #: (providers/reply_budget.py) — the same rule as FleetAdapter.
        self._reply_budget = ReplyBudget(self.provider, self._base or "", facts=reply_facts)
        #: Read by the router's liveness pre-probe: ``{base}/models`` is what
        #: ``ModelRouter._models_url`` makes of it (any answer = alive).
        self._endpoint = self._base

    # -- capability honesty (same contract as FleetAdapter) ------------------
    def capabilities(self) -> dict[str, Any]:
        from .adapter import node_capabilities

        caps = super().capabilities()
        caps.update(node_capabilities(self.node, self.model, self._caps))
        return caps

    def probe_headers(self) -> dict[str, str]:
        """The headers a background read of this node carries (the router's
        liveness probe — the gateway-key fix): this adapter's OWN key, the one
        its chat calls send, spelt the Anthropic way. BLOCKING (a vault read):
        callers hop off the loop. Never attaches ``x-api-key`` for an unsafe,
        IMDS, credentialed, or plaintext-public address (C18-B5)."""
        from .endpoint_auth import auth_headers

        key = self._key()
        if key and address_problem(self.node.base_url, keyed=True, resolve_dns=True):
            key = ""
        return auth_headers(key, "anthropic")

    # -- transport ------------------------------------------------------------
    def _client(self) -> Any:
        """Return an ``httpx.AsyncClient`` scoped to the running event loop
        (matching ``LLMAdapter._loop_http_client``), while preserving injected
        ``self._http`` doubles and module-level ``_new_client`` monkeypatches."""
        if self._http is not None:
            return self._http
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with self._http_lock:
                if self._sync_http is None or getattr(self._sync_http, "is_closed", False):
                    self._sync_http = _new_client()
                return self._sync_http
        with self._http_lock:
            for lid, (ref, _c) in list(self._loop_clients.items()):
                held = ref()
                if held is None or held.is_closed():
                    del self._loop_clients[lid]
            hit = self._loop_clients.get(id(loop))
            if hit is not None and hit[0]() is loop and not getattr(hit[1], "is_closed", False):
                return hit[1]
            client = _new_client()
            self._loop_clients[id(loop)] = (weakref.ref(loop), client)
            return client

    def _effective_complete_timeout_s(self) -> float | None:
        """Resolved non-streaming read timeout for non-peer local Anthropic
        fleet nodes, or ``None`` for peer/cloud/public-host nodes and
        cloud-routed aliases (which keep ``_TIMEOUT_S`` = 60.0 s)."""
        if self._complete_timeout_s is None:
            return None
        try:
            from ..providers.egress import private_host

            if not private_host(self._base):
                return None
        except Exception:  # noqa: BLE001 — fail closed to standard 60s timeout
            return None
        try:
            from ..fleet.library import is_cloud_name

            if is_cloud_name(self.model):
                return None
            if bool((self._reply_budget.facts(self.model) or {}).get("cloud")):
                return None
        except Exception:  # noqa: BLE001 — unknown facts never break completion
            pass
        return float(self._complete_timeout_s)

    def _complete_kw(self) -> dict[str, Any]:
        """Extra per-request timeout kwarg for non-streaming ``complete()`` on
        non-peer local Anthropic fleet nodes (matches ``OpenAIAdapter._complete_kw``)."""
        eff = self._effective_complete_timeout_s()
        if eff is None:
            return {}
        import httpx

        return {"timeout": httpx.Timeout(_TIMEOUT_S, read=eff)}

    def _key(self) -> str:
        if self._credential is None:
            return ""
        try:
            return (self._credential() or "").strip()
        except Exception:  # noqa: BLE001 — a vault fault is "no key", never a crash
            return ""

    def _scrub(self, text: str, key: str) -> str:
        """Error text with the key taken out, in case the server echoes it."""
        out = text or ""
        if key and len(key) >= 4:
            out = out.replace(key, "[key hidden]")
        return out[:_DETAIL_MAX]

    def _headers(self, key: str) -> dict[str, str]:
        headers = {
            "content-type": "application/json",
            "accept": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
        }
        if key:
            headers["x-api-key"] = key
        return headers

    def _preflight(self, key: str, *, resolve_dns: bool = False) -> None:
        """Refusals that need no request: a bad/unsafe address, plaintext key
        on a public host, IMDS target, or an account sign-in token (C18-B5)."""
        problem = address_problem(
            self.node.base_url, keyed=bool(key), resolve_dns=resolve_dns
        )
        if problem:
            raise ProviderError(f"{self.provider}: {problem}", transient=False)
        if key.startswith(_OAUTH_TOKEN_PREFIX):
            raise ProviderError(
                f"{self.provider}: an Anthropic account sign-in token cannot be used "
                "as an endpoint key. Use an API key instead.",
                transient=False,
            )

    def _body(
        self,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        *,
        stream: bool,
    ) -> dict[str, Any]:
        return self._planned_body(system, messages, tools, stream=stream)[0]

    def _planned_body(
        self,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        *,
        stream: bool,
    ) -> tuple[dict[str, Any], int]:
        """``(body, raw_prompt_estimate)`` — the request, its ``max_tokens``
        the reply budget fitted to it (v1.387.0), and the estimate a refusal's
        one retry is measured against."""
        wire = to_messages(messages)
        tool_defs = to_tools(tools)
        limit, raw_prompt = self._reply_budget.plan(
            self.model, system=system or "", wire=wire, tools=tool_defs or None,
            # review: a not-streamed request asks at most the old 4,096
            # (`reply_budget.NON_STREAM_CAP`).
            stream=stream,
        )
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": limit,
            "messages": wire,
        }
        if system:
            body["system"] = system
        if tool_defs:
            body["tools"] = tool_defs
        if stream:
            body["stream"] = True
        return body, raw_prompt

    def reply_cap(self, stream: bool = True) -> int | None:
        """The reply budget's cap (v1.387.0; ``chat_turn._answer_reserve``)."""
        return self._reply_budget.cap(self.model, stream=stream)

    def _budget_retry_body(
        self, body: dict[str, Any], resp: Any, key: str, raw_prompt: int
    ) -> dict[str, Any] | None:
        """``body`` with the smaller budget a 400 says fits, or ``None``
        (v1.387.0; the OpenAI adapter's rule — ONE retry per request)."""
        if int(getattr(resp, "status_code", 0) or 0) != 400:
            return None
        smaller = self._reply_budget.retry_ask(
            self.model, self._error_detail(resp, key), int(body.get("max_tokens") or 0),
            raw_prompt,
        )
        return None if smaller is None else {**body, "max_tokens": smaller}

    def _error_detail(self, resp: Any, key: str) -> str:
        """The server's own words for an error answer: the Messages shape
        ``{"type": "error", "error": {"type", "message"}}`` or the OpenAI
        shape ``{"error": {"message"}}``, else the raw text."""
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            return self._scrub(getattr(resp, "text", "") or "", key)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err)
        else:
            text = str(err or data)
        return self._scrub(text, key)

    def _http_error(self, resp: Any, key: str) -> ProviderError:
        status = int(getattr(resp, "status_code", 0) or 0)
        if 300 <= status < 400:
            return ProviderError(
                f"{self.provider} answered with a redirect (http {status}). It was not "
                "followed, so the key stays with the address you entered. Use the "
                "address it redirects to.",
                status_code=status,
                transient=False,
            )
        return provider_error_from_response(self.provider, resp, self._error_detail(resp, key))

    def _shape_error(self, why: str, status: int | None = 200) -> ProviderError:
        return ProviderError(
            f"{self.provider} answered, but {why}. Check that the address is an "
            "Anthropic-compatible server.",
            status_code=status,
            transient=False,
        )

    def _parse(self, data: Any, status: int | None = 200, key: str = "") -> LLMResponse:
        if not isinstance(data, dict):
            raise self._shape_error("not with a Messages API reply", status)
        if data.get("type") == "error" or (
            "content" not in data and isinstance(data.get("error"), dict)
        ):
            err = data.get("error") if isinstance(data.get("error"), dict) else {}
            # A 200 that carries an error names its real status in the error
            # (LiteLLM's ``code``); "API error 200" would read as a success.
            code = _error_status(err, status if (status or 0) >= 400 else 500)
            raise ProviderError(
                f"{self.provider} API error {code}: "
                f"{self._scrub(str(err.get('message') or err.get('type') or err), key)}",
                status_code=code,
            )
        content = data.get("content")
        if not isinstance(content, list):
            raise self._shape_error("not with a Messages API reply", status)
        text: list[str] = []
        thinking: list[str] = []
        calls: list[ToolCall] = []
        # v1.387.0 review: a reply stopped at the OUTPUT LIMIT ends inside the
        # block it was writing. When that LAST block is a tool call, its input
        # is whatever the server managed to parse of a call the model never
        # finished — never run (a half write_file writes half a file), reported
        # by name (`cut_calls`) like the stream's cut call. An input that came
        # back as unclosed TEXT is cut wherever it sits. A call FOLLOWED by
        # another block was finished: it runs.
        length_cut = _finish(data.get("stop_reason")) == "max_tokens"
        cut_calls: list[str] = []
        blocks = [b for b in content if isinstance(b, dict)]
        for pos, block in enumerate(blocks):
            kind = block.get("type")
            if kind == "text" and isinstance(block.get("text"), str):
                text.append(block["text"])
            elif kind == "thinking" and isinstance(block.get("thinking"), str):
                thinking.append(block["thinking"])
            elif kind == "tool_use" and block.get("name"):
                raw_input = block.get("input")
                if length_cut and (
                    pos == len(blocks) - 1
                    or (isinstance(raw_input, str) and complete_arguments(raw_input) is None)
                ):
                    cut_calls.append(str(block["name"]))
                    continue
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"toolu_{len(calls)}"),
                        name=str(block["name"]),
                        arguments=_tool_input(block.get("input")),
                    )
                )
        if data.get("stop_reason") == "refusal":
            # v1.378.0 review: never an empty reply. MIRROR NOTE (lock-step):
            # stream() below.
            raise _refusal(self.provider, data.get("stop_details"), partial=bool("".join(text).strip()))
        finish = _finish(data.get("stop_reason"))
        if calls and finish == "stop":
            finish = "tool_use"
        return LLMResponse(
            text="".join(text),
            tool_calls=calls,
            finish_reason=finish,
            usage=_public_usage(_usage(data.get("usage"))),
            thinking="\n\n".join(thinking),
            cut_calls=cut_calls,
        )

    # -- the interface --------------------------------------------------------
    async def complete(
        self,
        *,
        system: str,
        messages: list[LLMMessage],
        tools: list[dict[str, Any]],
        # Guided-decoding knobs and the reasoning level are accepted so callers
        # can pass them uniformly; NOT sent (no Messages-API spelling is
        # offered for a custom server).
        response_format: dict | None = None,
        tool_choice: str | dict | None = None,
        extra_body: dict | None = None,
        reasoning: str = "",
    ) -> LLMResponse:
        key = await asyncio.to_thread(self._key)
        await asyncio.to_thread(self._preflight, key, resolve_dns=True)
        body, raw_prompt = self._planned_body(system, messages, tools, stream=False)
        complete_kw = self._complete_kw()
        resp = await self._client().post(
            f"{self._base}/messages", headers=self._headers(key), json=body, **complete_kw
        )
        status = int(getattr(resp, "status_code", 200) or 200)
        # v1.387.0: a budget the server says does not fit — retried ONCE.
        smaller = self._budget_retry_body(body, resp, key, raw_prompt)
        if smaller is not None:
            body = smaller
            resp = await self._client().post(
                f"{self._base}/messages", headers=self._headers(key), json=body, **complete_kw
            )
            status = int(getattr(resp, "status_code", 200) or 200)
        if status >= 300:
            raise self._http_error(resp, key)
        try:
            data = resp.json()
        except ValueError:
            raise self._shape_error("not with JSON", status) from None
        final = self._parse(data, status, key)
        final.extra["max_tokens"] = int(body.get("max_tokens") or 0)  # v1.387.0
        return final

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
    ) -> AsyncIterator[dict[str, Any]]:
        """Real streaming over SSE: ``text`` and ``thinking`` frames as they
        arrive, then one ``final`` frame whose response matches what
        :meth:`complete` returns for the same answer. A server that ignores
        ``stream: true`` and answers one JSON body is parsed and degraded to a
        single chunk, honestly. A stream that ends before the reply is
        finished raises (the router's "dropped mid-answer" wording), never a
        short reply that reads as complete."""
        import httpx

        # v1.455.0: a streamed reply waits out the silence of a buffered tool
        # call (vLLM sends a call's arguments only when it is complete) —
        # the read-idle bound, never connect/write/pool.
        # v1.455.0 review: only when the model stays on the user's network
        # (a cloud API added as an Anthropic-compatible node keeps 60 s).
        _read = self._reply_budget.stream_timeout(self.model, _TIMEOUT_S)
        _stream_kw = {} if _read is None else {"timeout": _read}

        key = await asyncio.to_thread(self._key)
        await asyncio.to_thread(self._preflight, key, resolve_dns=True)
        body, raw_prompt = self._planned_body(system, messages, tools, stream=True)
        headers = self._headers(key)
        headers["accept"] = "text/event-stream"
        async with contextlib.AsyncExitStack() as _stack:
            resp = await _stack.enter_async_context(self._client().stream(
                "POST", f"{self._base}/messages", headers=headers, json=body,
                **_stream_kw,
            ))
            status = int(getattr(resp, "status_code", 200) or 200)
            if status >= 300:
                await _read_bounded_error_body(resp)
                # v1.387.0: a budget the server says does not fit — the first
                # response is closed and the request sent ONCE more with the
                # budget it says fits (complete()'s rule).
                smaller = self._budget_retry_body(body, resp, key, raw_prompt)
                if smaller is None:
                    raise self._http_error(resp, key)
                await _stack.aclose()
                body = smaller
                resp = await _stack.enter_async_context(self._client().stream(
                    "POST", f"{self._base}/messages", headers=headers, json=body,
                    **_stream_kw,
                ))
                status = int(getattr(resp, "status_code", 200) or 200)
                if status >= 300:
                    await _read_bounded_error_body(resp)
                    raise self._http_error(resp, key)

            text: list[str] = []
            # Per block, so the final joins blocks the way complete() does.
            thinking_by_block: dict[int, list[str]] = {}
            blocks: dict[int, dict[str, Any]] = {}
            active_block_idx: int | None = None
            next_synthetic_idx = 0
            usage: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0}
            stop_reason: Any = None
            stop_details: Any = None
            saw_sse = False
            finished = False
            raw_tail: list[str] = []

            def _valid_block_idx(raw: Any) -> int | None:
                if isinstance(raw, bool) or raw is None:
                    return None
                if isinstance(raw, int):
                    return raw if raw >= 0 else None
                if isinstance(raw, str):
                    st = raw.strip()
                    if st.isdigit():
                        return int(st)
                return None
            async for line in resp.aiter_lines():
                s = line.strip()
                if not s.startswith("data:"):
                    if s and not saw_sse and not s.startswith(("event:", ":")) and len(raw_tail) < 4000:
                        raw_tail.append(line)
                    continue
                saw_sse = True
                payload = s[len("data:") :].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                err_obj = _stream_error(event)
                if err_obj is not None:
                    code = _error_status(err_obj, 500)
                    raise ProviderError(
                        f"{self.provider} API error {code}: "
                        f"{self._scrub(str(err_obj.get('message') or err_obj.get('type') or 'error'), key)}",
                        status_code=code,
                    )
                kind = event.get("type")
                if kind == "message_start":
                    msg = event.get("message") or {}
                    usage = _usage(msg.get("usage") if isinstance(msg, dict) else None, usage)
                elif kind == "content_block_start":
                    raw_idx = _valid_block_idx(event.get("index"))
                    if raw_idx is None:
                        idx = next_synthetic_idx
                        while idx in blocks:
                            idx += 1
                        next_synthetic_idx = idx + 1
                    else:
                        idx = raw_idx
                        if idx >= next_synthetic_idx:
                            next_synthetic_idx = idx + 1
                    active_block_idx = idx
                    blk = event.get("content_block") or {}
                    if not isinstance(blk, dict):
                        blk = {}
                    blocks[idx] = {
                        "type": blk.get("type"),
                        "id": blk.get("id") or "",
                        "name": blk.get("name") or "",
                        "input": blk.get("input") if isinstance(blk.get("input"), dict) else {},
                        "json": "",
                    }
                    first = blk.get("text") if blk.get("type") == "text" else None
                    if isinstance(first, str) and first:
                        text.append(first)
                        yield {"type": "text", "text": first}
                elif kind == "content_block_delta":
                    raw_idx = _valid_block_idx(event.get("index"))
                    if raw_idx is not None:
                        idx = raw_idx
                        active_block_idx = idx
                    elif active_block_idx is not None:
                        idx = active_block_idx
                    else:
                        idx = next_synthetic_idx
                        while idx in blocks:
                            idx += 1
                        next_synthetic_idx = idx + 1
                        active_block_idx = idx
                    delta = event.get("delta") or {}
                    if not isinstance(delta, dict):
                        continue
                    dkind = delta.get("type")
                    if dkind == "text_delta":
                        piece = delta.get("text")
                        if isinstance(piece, str) and piece:
                            text.append(piece)
                            yield {"type": "text", "text": piece}
                    elif dkind == "thinking_delta":
                        piece = delta.get("thinking")
                        if isinstance(piece, str) and piece:
                            thinking_by_block.setdefault(idx, []).append(piece)
                            yield {"type": "thinking", "text": piece}
                    elif dkind == "input_json_delta":
                        slot = blocks.setdefault(
                            idx,
                            {"type": "tool_use", "id": "", "name": "", "input": {}, "json": ""},
                        )
                        piece = delta.get("partial_json")
                        if isinstance(piece, str):
                            slot["json"] += piece
                elif kind == "content_block_stop":
                    active_block_idx = None
                elif kind == "message_delta":
                    delta = event.get("delta") or {}
                    if isinstance(delta, dict) and delta.get("stop_reason"):
                        stop_reason = delta.get("stop_reason")
                    if isinstance(delta, dict) and delta.get("stop_details") is not None:
                        stop_details = delta.get("stop_details")
                    usage = _usage(event.get("usage"), usage)
                elif kind == "message_stop":
                    finished = True

            if not saw_sse:
                # The server ignored stream:true and answered one body.
                if not raw_tail:
                    raise self._shape_error("with an empty reply", status)
                try:
                    data = json.loads("\n".join(raw_tail))
                except ValueError:
                    raise self._shape_error("not with JSON", status) from None
                final = self._parse(data, status, key)
                if final.thinking:
                    yield {"type": "thinking", "text": final.thinking}
                if final.text:
                    yield {"type": "text", "text": final.text}
                yield {"type": "final", "response": final}
                return

            if not finished and stop_reason is None:
                raise httpx.RemoteProtocolError(
                    f"{self.provider} stopped sending before the reply was finished"
                )

        if stop_reason == "refusal":
            # v1.378.0 review: the streamed words stay the user's (`partial`).
            # MIRROR NOTE (lock-step): _parse above.
            raise _refusal(self.provider, stop_details, partial=bool("".join(text).strip()))
        calls: list[ToolCall] = []
        # v1.387.0 / C10-B11: never execute a tool call whose streamed input
        # JSON is incomplete/truncated — whether stop_reason was max_tokens,
        # omitted before message_stop (None), or anything else. Report it by
        # name in `cut_calls` instead.
        length_cut = _finish(stop_reason) == "max_tokens"
        missing_stop = stop_reason is None
        cut_calls: list[str] = []
        for idx in sorted(blocks):
            slot = blocks[idx]
            if slot.get("type") != "tool_use" or not slot.get("name"):
                continue
            raw_json = slot["json"]
            has_json = bool(raw_json.strip())
            if has_json and complete_arguments(raw_json) is None:
                cut_calls.append(str(slot["name"]))
                continue
            if (
                not has_json
                and (length_cut or missing_stop)
                and idx == max(blocks)
                and not slot.get("input")
            ):
                cut_calls.append(str(slot["name"]))
                continue
            args = _tool_input(raw_json) if has_json else _tool_input(slot["input"])
            calls.append(
                ToolCall(id=str(slot.get("id") or f"toolu_{idx}"), name=str(slot["name"]), arguments=args)
            )
        finish = _finish(stop_reason)
        if cut_calls:
            finish = "max_tokens"
        elif calls and finish == "stop":
            finish = "tool_use"
        yield {
            "type": "final",
            "response": LLMResponse(
                text="".join(text),
                tool_calls=calls,
                finish_reason=finish,
                usage=_public_usage(usage),
                thinking="\n\n".join(
                    "".join(thinking_by_block[i]) for i in sorted(thinking_by_block)
                ),
                cut_calls=cut_calls,
                # v1.387.0: the output budget this answer was given.
                extra={"max_tokens": int(body.get("max_tokens") or 0)},
            ),
        }
